"""Splits article sections into passages: the unit that is indexed, ranked and given to the LLM.

Passages follow paragraph boundaries and are packed up to TARGET_WORDS; a paragraph longer than
MAX_WORDS is split at sentence ends. Short passages give precise retrieval and keep the LLM
prompt small, which matters on a CPU-only server where every prompt token costs time.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

TARGET_WORDS = 150
MAX_WORDS = 230
MIN_WORDS = 12

_SENTENCE_END_RE = re.compile(r"(?<=[.!?])[\"')\]]?\s+(?=[A-Z0-9\"'(\[])")


@dataclass
class Passage:
    section: str
    text: str


def _split_long(paragraph: str) -> list[str]:
    words = paragraph.split()
    if len(words) <= MAX_WORDS:
        return [paragraph]
    pieces, current, count = [], [], 0
    for sentence in _SENTENCE_END_RE.split(paragraph):
        n = len(sentence.split())
        if n > MAX_WORDS:
            # A "sentence" this long is a list flattened into one line: cut it by words.
            if current:
                pieces.append(" ".join(current))
                current, count = [], 0
            sw = sentence.split()
            pieces.extend(" ".join(sw[i:i + TARGET_WORDS]) for i in range(0, len(sw), TARGET_WORDS))
            continue
        if count + n > TARGET_WORDS and current:
            pieces.append(" ".join(current))
            current, count = [], 0
        current.append(sentence)
        count += n
    if current:
        pieces.append(" ".join(current))
    return pieces


def chunk_section(heading: str, text: str) -> list[Passage]:
    paragraphs: list[str] = []
    for para in re.split(r"\n\s*\n|\n", text):
        para = para.strip()
        if para:
            paragraphs.extend(_split_long(para))

    passages: list[Passage] = []
    current: list[str] = []
    count = 0
    for para in paragraphs:
        n = len(para.split())
        if current and count + n > TARGET_WORDS:
            passages.append(Passage(heading, "\n".join(current)))
            current, count = [], 0
        current.append(para)
        count += n
    if current:
        if passages and count < MIN_WORDS:
            # Attach a short tail (often a one-line list item) to the previous passage.
            prev = passages[-1]
            passages[-1] = Passage(prev.section, prev.text + "\n" + "\n".join(current))
        else:
            passages.append(Passage(heading, "\n".join(current)))
    return passages


def chunk_article(sections: list[dict]) -> list[Passage]:
    out: list[Passage] = []
    for s in sections:
        out.extend(chunk_section(s.get("heading", ""), s.get("text", "")))
    return [p for p in out if len(p.text.split()) >= 3]
