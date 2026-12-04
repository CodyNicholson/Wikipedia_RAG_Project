"""Settings, read from environment variables (set in docker-compose.yml / .env)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def _int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


def _float(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


@dataclass(frozen=True)
class Settings:
    index_dir: str = field(default_factory=lambda: os.environ.get("INDEX_DIR", "/data/index"))
    ollama_url: str = field(default_factory=lambda: os.environ.get("OLLAMA_URL", "http://ollama:11434"))
    ollama_model: str = field(default_factory=lambda: os.environ.get("OLLAMA_MODEL", "qwen2.5:3b"))
    # Context window given to the model. Retrieved passages + question fit in ~2k tokens.
    ollama_num_ctx: int = field(default_factory=lambda: _int("OLLAMA_NUM_CTX", 4096))
    max_answer_tokens: int = field(default_factory=lambda: _int("MAX_ANSWER_TOKENS", 450))
    # Retrieval: BM25 candidates -> cross-encoder rerank -> passages sent to the LLM.
    bm25_candidates: int = field(default_factory=lambda: _int("BM25_CANDIDATES", 40))
    context_passages: int = field(default_factory=lambda: _int("CONTEXT_PASSAGES", 5))
    max_passages_per_article: int = field(default_factory=lambda: _int("MAX_PASSAGES_PER_ARTICLE", 2))
    rerank: bool = field(default_factory=lambda: os.environ.get("RERANK", "1") == "1")
    # Abuse limits for the public site. One answer is generated at a time (CPU-only server);
    # others wait in a queue of at most max_queue.
    max_question_chars: int = field(default_factory=lambda: _int("MAX_QUESTION_CHARS", 400))
    max_queue: int = field(default_factory=lambda: _int("MAX_QUEUE", 6))
    generation_timeout_s: float = field(default_factory=lambda: _float("GENERATION_TIMEOUT_S", 240))
    ask_per_minute: int = field(default_factory=lambda: _int("ASK_PER_MINUTE", 3))
    ask_per_day: int = field(default_factory=lambda: _int("ASK_PER_DAY", 60))
    search_per_minute: int = field(default_factory=lambda: _int("SEARCH_PER_MINUTE", 30))


settings = Settings()
