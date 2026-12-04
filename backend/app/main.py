"""Wikipedia RAG API.

    GET  /api/health   liveness (used by the Docker healthcheck)
    GET  /api/status   index size, model, queue length
    POST /api/search   {"question": "..."} -> best passages (no LLM, fast)
    POST /api/ask      {"question": "..."} -> text/event-stream:
                         event: sources  {"passages": [...]}
                         event: queue    {"position": n}      (while waiting for the model)
                         event: token    {"text": "..."}
                         event: done     {"stats": {...}}
                         event: error    {"message": "..."}
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import TypeVar

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator

from .config import settings
from .llm import OllamaClient
from .search import Searcher, hit_to_dict

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("wikirag")
T = TypeVar("T")


class RateLimiter:
    """Sliding-window limits per client IP, in memory (one backend process)."""

    def __init__(self) -> None:
        self._hits: dict[tuple[str, str], deque[float]] = {}

    def check(self, key: str, ip: str, limit: int, window_s: float) -> float:
        """Records a hit and returns 0, or the seconds to wait if the limit is reached."""
        now = time.monotonic()
        q = self._hits.setdefault((key, ip), deque())
        while q and q[0] <= now - window_s:
            q.popleft()
        if len(q) >= limit:
            return q[0] + window_s - now
        q.append(now)
        if len(self._hits) > 50_000:  # drop idle clients so memory stays bounded
            self._hits = {k: v for k, v in self._hits.items() if v and v[-1] > now - 86_400}
        return 0.0


class FifoGate:
    """Lets one generation run at a time; the rest wait in arrival order."""

    def __init__(self, max_waiting: int) -> None:
        self.max_waiting = max_waiting
        self.busy = False
        self.waiting: deque[asyncio.Event] = deque()

    def position(self, ticket: asyncio.Event) -> int:
        return self.waiting.index(ticket) + 1 if ticket in self.waiting else 0

    def full(self) -> bool:
        return len(self.waiting) >= self.max_waiting

    def try_join(self) -> asyncio.Event | None:
        if self.full():
            return None
        ticket = asyncio.Event()
        if not self.busy:
            self.busy = True
            ticket.set()
        else:
            self.waiting.append(ticket)
        return ticket

    def leave(self, ticket: asyncio.Event) -> None:
        if ticket in self.waiting:  # gave up while waiting
            self.waiting.remove(ticket)
            return
        if ticket.is_set():  # was running: hand over to the next in line
            if self.waiting:
                self.waiting.popleft().set()
            else:
                self.busy = False


searcher = Searcher(settings)
llm = OllamaClient(settings)
limiter = RateLimiter()
gate = FifoGate(settings.max_queue)


@asynccontextmanager
async def lifespan(_: FastAPI):
    await asyncio.to_thread(searcher.load)
    asyncio.create_task(llm.warm_up())
    yield
    await llm.close()


app = FastAPI(title="Wikipedia RAG", lifespan=lifespan, docs_url=None, redoc_url=None,
              openapi_url=None)


class Question(BaseModel):
    question: str = Field(min_length=1)

    @field_validator("question")
    @classmethod
    def clean(cls, v: str) -> str:
        v = " ".join(v.split())
        if not v:
            raise ValueError("question is empty")
        if len(v) > settings.max_question_chars:
            raise ValueError(f"question is longer than {settings.max_question_chars} characters")
        return v


def client_ip(request: Request) -> str:
    # nginx sets X-Real-IP from Cloudflare's CF-Connecting-IP. The backend is reachable only
    # through nginx (no tunnel-net, host port on 127.0.0.1), so the header can be trusted.
    return request.headers.get("x-real-ip") or (request.client.host if request.client else "?")


def enforce(key: str, ip: str, limit: int, window_s: float, what: str) -> None:
    wait = limiter.check(key, ip, limit, window_s)
    if wait:
        raise HTTPException(429, f"Too many {what}. Try again in {int(wait) + 1} seconds.",
                            headers={"Retry-After": str(int(wait) + 1)})


def require_index() -> None:
    if not searcher.ready:
        raise HTTPException(503, "The Wikipedia index is not built yet.")


@app.get("/api/health")
async def health() -> dict:
    return {"ok": True}


@app.get("/api/status")
async def status() -> dict:
    return {
        "index_ready": searcher.ready,
        "index": searcher.manifest,
        "model": settings.ollama_model,
        "model_ready": await llm.model_available(),
        "generating": gate.busy,
        "queued": len(gate.waiting),
        "limits": {"ask_per_minute": settings.ask_per_minute, "ask_per_day": settings.ask_per_day},
    }


@app.post("/api/search")
async def search(q: Question, request: Request) -> dict:
    require_index()
    enforce("search", client_ip(request), settings.search_per_minute, 60, "searches")
    hits = await asyncio.to_thread(searcher.search, q.question, 10)
    return {"passages": [hit_to_dict(h) for h in hits]}


# Cloudflare drops a proxied response that sends nothing for ~100 s. Prompt processing on the
# CPU and waiting in the queue can be that quiet, so an SSE comment goes out every 15 s.
HEARTBEAT_S = 15
PING = b": ping\n\n"


async def with_heartbeat(source: AsyncIterator[T], interval: float) -> AsyncIterator[T | None]:
    """Yields the items of source, and None whenever it has been silent for interval seconds."""
    it = source.__aiter__()
    pending = asyncio.ensure_future(it.__anext__())
    try:
        while True:
            done, _ = await asyncio.wait({pending}, timeout=interval)
            if not done:
                yield None
                continue
            try:
                item = pending.result()
            except StopAsyncIteration:
                return
            yield item
            pending = asyncio.ensure_future(it.__anext__())
    finally:
        if not pending.done():
            pending.cancel()
            with suppress(BaseException):
                await pending
        aclose = getattr(it, "aclose", None)
        if aclose:
            with suppress(Exception):
                await aclose()


def sse(event: str, data: dict) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode()


@app.post("/api/ask")
async def ask(q: Question, request: Request) -> StreamingResponse:
    require_index()
    ip = client_ip(request)
    enforce("ask-min", ip, settings.ask_per_minute, 60, "questions")
    enforce("ask-day", ip, settings.ask_per_day, 86_400, "questions today")
    busy_msg = "The server is busy answering other questions. Try again in a minute."
    if gate.full():
        raise HTTPException(503, busy_msg, headers={"Retry-After": "60"})

    async def events():
        started = time.monotonic()
        # Joined inside the generator, so the finally below always frees the slot: a
        # generator that never starts (client gone before the first byte) holds nothing.
        ticket = gate.try_join()
        if ticket is None:
            yield sse("error", {"message": busy_msg})
            return
        try:
            hits = await asyncio.to_thread(searcher.search, q.question)
            yield sse("sources", {"passages": [hit_to_dict(h) for h in hits],
                                  "seconds": round(time.monotonic() - started, 2)})
            if not hits:
                yield sse("token", {"text": "I couldn't find any Wikipedia passages matching that question."})
                yield sse("done", {"stats": {}})
                return
            # Wait for our turn, reporting the queue position when it changes.
            last, quiet_since = -1, time.monotonic()
            while not ticket.is_set():
                pos = gate.position(ticket)
                if pos != last:
                    yield sse("queue", {"position": pos})
                    last, quiet_since = pos, time.monotonic()
                elif time.monotonic() - quiet_since >= HEARTBEAT_S:
                    yield PING
                    quiet_since = time.monotonic()
                try:
                    await asyncio.wait_for(asyncio.shield(ticket.wait()), 2)
                except asyncio.TimeoutError:
                    pass
            if last != -1:
                yield sse("queue", {"position": 0})
            async for item in with_heartbeat(llm.stream_answer(q.question, hits), HEARTBEAT_S):
                if item is None:
                    yield PING  # the model is still reading the prompt
                elif "token" in item:
                    yield sse("token", {"text": item["token"]})
                else:
                    stats = item["stats"] | {"total_seconds": round(time.monotonic() - started, 1)}
                    log.info("answered ip=%s q=%r %s", ip, q.question[:80], stats)
                    yield sse("done", {"stats": stats})
        except asyncio.CancelledError:
            raise  # client went away; the finally block frees the slot
        except Exception as e:  # noqa: BLE001 - report to the client instead of a broken stream
            log.exception("ask failed")
            msg = "The language model timed out." if "Timeout" in type(e).__name__ else \
                "Something went wrong while generating the answer."
            yield sse("error", {"message": msg})
        finally:
            gate.leave(ticket)

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
