"""Retrieval: BM25 over passages (Tantivy), then a cross-encoder rerank of the candidates."""

from __future__ import annotations

import json
import logging
import re
import threading
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import quote

import tantivy

from .config import Settings

log = logging.getLogger(__name__)

# Question words and function words: they match millions of passages, cost the most to score
# and carry almost no signal for BM25.
STOPWORDS = frozenset("""
a about above after again against all am an and any are aren't as at be because been before
being below between both but by can can't cannot could couldn't did didn't do does doesn't doing
don't down during each few for from further had hadn't has hasn't have haven't having he he'd
he'll he's her here here's hers herself him himself his how how's i i'd i'll i'm i've if in into
is isn't it it's its itself let's me more most mustn't my myself no nor not of off on once only
or other ought our ours ourselves out over own same shan't she she'd she'll she's should
shouldn't so some such than that that's the their theirs them themselves then there there's
these they they'd they'll they're they've this those through to too under until up very was
wasn't we we'd we'll we're we've were weren't what what's when when's where where's which while
who who's whom why why's with won't would wouldn't you you'd you'll you're you've your yours
yourself yourselves tell explain describe please wikipedia know many much name named
don doesn didn isn aren wasn weren wouldn couldn shouldn hasn haven hadn mustn shan ll ve re
""".split())

# Apostrophes split words ("Newton's" -> "newton", "s"), as the index tokenizer does.
# Cross-encoder logit below which a passage is treated as unrelated to the question.
MIN_RERANK_SCORE = -3.0

_WORD_RE = re.compile(r"\w+", re.UNICODE)


def article_url(title: str) -> str:
    return "https://en.wikipedia.org/wiki/" + quote(title.replace(" ", "_"), safe="()_,'-.!:/")


@dataclass
class Hit:
    article_id: int
    title: str
    section: str
    text: str
    passage: int
    url: str
    bm25: float
    score: float


def keywords(question: str) -> list[str]:
    words = [w.lower() for w in _WORD_RE.findall(question)]
    words = [w for w in words if len(w) > 1 or w.isdigit()]
    kept = [w for w in words if w not in STOPWORDS]
    # A question made only of stopwords ("Who is The Who?") still needs some terms.
    return kept or [w for w in words if w]


class Searcher:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.index_dir = Path(settings.index_dir)
        self.index: tantivy.Index | None = None
        self.manifest: dict = {}
        self._reranker = None
        self._rerank_lock = threading.Lock()

    @property
    def ready(self) -> bool:
        return self.index is not None

    def load(self) -> None:
        if not (self.index_dir / "meta.json").exists():
            log.error("No search index at %s: build it with data-pipeline/build_data.sh", self.index_dir)
            return
        self.index = tantivy.Index.open(str(self.index_dir))
        manifest = self.index_dir / "wikirag_manifest.json"
        if manifest.exists():
            self.manifest = json.loads(manifest.read_text())
        log.info("Search index loaded: %s", self.manifest)
        if self.settings.rerank:
            from fastembed.rerank.cross_encoder import TextCrossEncoder
            self._reranker = TextCrossEncoder("Xenova/ms-marco-MiniLM-L-6-v2")
            log.info("Reranker loaded")

    def _run(self, query, limit: int) -> list[Hit]:
        searcher = self.index.searcher()
        hits = []
        for score, address in searcher.search(query, limit).hits:
            doc = searcher.doc(address)
            title = doc["title"][0]
            hits.append(Hit(
                article_id=doc["article_id"][0], title=title, section=doc["section"][0],
                text=doc["body"][0], passage=doc["passage"][0], url=article_url(title),
                bm25=float(score), score=float(score)))
        return hits

    def _candidates(self, question: str) -> list[Hit]:
        """Two BM25 queries, merged: one over all fields, and one that only takes passages of
        articles whose title matches a question word (ranked by their text). The second keeps
        the subject's own article in the pool when other articles mention the words more."""
        assert self.index is not None
        terms = keywords(question)
        if not terms:
            return []
        # Only plain lowercase words reach the query parser, so no user input is read as
        # query syntax (field:, AND, quotes, ranges, ...).
        text = " ".join(terms)
        broad = self.index.parse_query(text, ["title", "section", "body"],
                                       field_boosts={"title": 2.5, "section": 0.8, "body": 1.0})
        in_titled = tantivy.Query.boolean_query([
            (tantivy.Occur.Must, self.index.parse_query(text, ["title"])),
            (tantivy.Occur.Should, self.index.parse_query(text, ["section", "body"])),
        ])
        seen: set[tuple[int, int]] = set()
        merged: list[Hit] = []
        for h in self._run(broad, self.settings.bm25_candidates) + \
                self._run(in_titled, self.settings.bm25_candidates // 2):
            if (h.article_id, h.passage) not in seen:
                seen.add((h.article_id, h.passage))
                merged.append(h)
        return merged

    def _rerank(self, question: str, hits: list[Hit]) -> list[Hit]:
        if not self._reranker or not hits:
            return hits
        docs = [f"{h.title}. {h.section + '. ' if h.section else ''}{h.text}" for h in hits]
        # The ONNX session is not safe to call from several threads at once.
        with self._rerank_lock:
            scores = list(self._reranker.rerank(question, docs, batch_size=16))
        for h, s in zip(hits, scores):
            # Small bonus for the lead section: it summarises the article.
            h.score = float(s) + (0.5 if h.passage == 0 else 0.0)
        return sorted(hits, key=lambda h: h.score, reverse=True)

    def search(self, question: str, k: int | None = None) -> list[Hit]:
        k = k or self.settings.context_passages
        hits = self._rerank(question, self._candidates(question))
        picked: list[Hit] = []
        per_article: dict[int, int] = {}
        for h in hits:
            # Clearly irrelevant passages only slow the CPU model down; keep at least two.
            if self._reranker and h.score < MIN_RERANK_SCORE and len(picked) >= 2:
                break
            if per_article.get(h.article_id, 0) >= self.settings.max_passages_per_article:
                continue
            per_article[h.article_id] = per_article.get(h.article_id, 0) + 1
            picked.append(h)
            if len(picked) == k:
                break
        return picked


def hit_to_dict(h: Hit) -> dict:
    d = asdict(h)
    d["bm25"] = round(d["bm25"], 3)
    d["score"] = round(d["score"], 3)
    return d
