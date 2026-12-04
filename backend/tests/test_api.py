import asyncio

import pytest
from fastapi.testclient import TestClient

from app import main
from app.search import Hit


def hit(n: int) -> Hit:
    return Hit(article_id=n, title=f"Title {n}", section="", text=f"Passage {n}.", passage=0,
               url=f"https://en.wikipedia.org/wiki/Title_{n}", bm25=1.0, score=1.0)


class FakeSearcher:
    ready = True
    manifest = {"articles": 2}

    def load(self):
        pass

    def search(self, question, k=None):
        return [hit(1), hit(2)]


class FakeLLM:
    async def warm_up(self):
        pass

    async def close(self):
        pass

    async def model_available(self):
        return True

    async def stream_answer(self, question, hits):
        for token in ["Paris ", "is the capital [1]."]:
            yield {"token": token}
        yield {"done": True, "stats": {"model": "fake"}}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(main, "searcher", FakeSearcher())
    monkeypatch.setattr(main, "llm", FakeLLM())
    monkeypatch.setattr(main, "limiter", main.RateLimiter())
    monkeypatch.setattr(main, "gate", main.FifoGate(2))
    with TestClient(main.app) as c:
        yield c


def events(body: str) -> list[str]:
    return [line[7:] for line in body.splitlines() if line.startswith("event: ")]


def test_ask_streams_sources_tokens_done_and_frees_the_gate(client):
    r = client.post("/api/ask", json={"question": "What is the capital of France?"})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    assert events(r.text) == ["sources", "token", "token", "done"]
    assert '"Title 1"' in r.text and "is the capital [1]." in r.text
    assert main.gate.busy is False and not main.gate.waiting


def test_question_validation(client):
    assert client.post("/api/ask", json={"question": "   "}).status_code == 422
    assert client.post("/api/ask", json={"question": "x" * 401}).status_code == 422
    assert client.post("/api/search", json={}).status_code == 422


def test_ask_rate_limit_per_ip(client):
    ok = {"question": "q"}
    headers = {"X-Real-IP": "203.0.113.5"}
    for _ in range(main.settings.ask_per_minute):
        assert client.post("/api/ask", json=ok, headers=headers).status_code == 200
    r = client.post("/api/ask", json=ok, headers=headers)
    assert r.status_code == 429 and "Retry-After" in r.headers
    # Another client is not affected
    assert client.post("/api/ask", json=ok, headers={"X-Real-IP": "203.0.113.6"}).status_code == 200


def test_search_returns_passages(client):
    r = client.post("/api/search", json={"question": "capital"})
    assert r.status_code == 200 and [p["title"] for p in r.json()["passages"]] == ["Title 1", "Title 2"]


def test_fifo_gate_order_and_limits():
    gate = main.FifoGate(max_waiting=2)
    a, b, c = gate.try_join(), gate.try_join(), gate.try_join()
    assert a.is_set() and not b.is_set() and gate.position(c) == 2
    assert gate.try_join() is None  # queue full
    gate.leave(b)  # b gives up while waiting
    assert gate.position(c) == 1
    gate.leave(a)  # a finishes: c runs next
    assert c.is_set() and gate.busy
    gate.leave(c)
    assert not gate.busy


def test_with_heartbeat_pings_while_source_is_silent():
    async def slow():
        await asyncio.sleep(0.25)
        yield "x"

    async def collect():
        return [item async for item in main.with_heartbeat(slow(), 0.1)]

    out = asyncio.run(collect())
    assert out[-1] == "x" and out.count(None) >= 1
