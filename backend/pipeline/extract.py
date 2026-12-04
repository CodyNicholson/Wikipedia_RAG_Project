"""Extracts plain-text articles from a Wikipedia pages-articles-multistream dump.

The multistream dump is a concatenation of independent bz2 streams of 100 pages each, and the
index file gives the byte offset of every stream. Workers decompress and parse groups of streams
in parallel and each group is written to its own shard:

    data/articles/part-00000.jsonl.zst   one JSON object per line:
        {"id": 12, "title": "Anarchism", "url": "https://en.wikipedia.org/wiki/Anarchism",
         "sections": [{"heading": "", "text": "Anarchism is ..."}, {"heading": "History", ...}]}

Only articles are kept: namespace 0, not redirects, not disambiguation pages, at least a few
words of text. A shard is written to a temporary name and renamed when complete, so an
interrupted run resumes by skipping finished shards.

    python -m pipeline.extract --dump data/raw/enwiki-...-multistream.xml.bz2 \
        --index data/raw/enwiki-...-multistream-index.txt.bz2 --out data/articles
"""

from __future__ import annotations

import argparse
import bz2
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import quote

import orjson
import zstandard
from lxml import etree

from .wikitext import is_disambiguation, wikitext_to_sections

STREAMS_PER_SHARD = 500  # 500 streams x 100 pages = ~50k pages (~13k articles) per shard
MIN_WORDS = 20


def read_stream_offsets(index_path: Path, dump_size: int) -> list[tuple[int, int]]:
    """(start, end) byte ranges of every bz2 stream in the dump, in file order."""
    offsets: list[int] = []
    last = -1
    with bz2.open(index_path, "rt", encoding="utf-8") as f:
        for line in f:
            off = int(line.split(":", 1)[0])
            if off != last:
                offsets.append(off)
                last = off
    ranges = [(offsets[i], offsets[i + 1]) for i in range(len(offsets) - 1)]
    ranges.append((offsets[-1], dump_size))
    # The first stream is the <mediawiki><siteinfo> header and holds no pages.
    return ranges


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_pages(xml_bytes: bytes):
    """Yields (id, ns, title, is_redirect, wikitext) for each <page> in a stream."""
    parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True,
                             recover=True)
    root = etree.fromstring(b"<pages>" + xml_bytes + b"</pages>", parser)
    if root is None:
        return
    for page in root:
        if _local(page.tag) != "page":
            continue
        title = ns = pid = text = None
        redirect = False
        for child in page:
            name = _local(child.tag)
            if name == "title":
                title = child.text
            elif name == "ns":
                ns = int(child.text or -1)
            elif name == "id":
                pid = int(child.text)
            elif name == "redirect":
                redirect = True
            elif name == "revision":
                for rc in child:
                    if _local(rc.tag) == "text":
                        text = rc.text or ""
        yield pid, ns, title, redirect, text or ""


def article_url(title: str) -> str:
    return "https://en.wikipedia.org/wiki/" + quote(title.replace(" ", "_"), safe="()_,'-.!:/")


def process_shard(dump_path: str, ranges: list[tuple[int, int]], out_path: str) -> dict:
    stats = {"pages": 0, "articles": 0, "redirects": 0, "other_ns": 0, "disambiguation": 0,
             "too_short": 0, "errors": 0, "chars": 0}
    tmp = out_path + ".tmp"
    cctx = zstandard.ZstdCompressor(level=6)
    with open(dump_path, "rb") as dump, open(tmp, "wb") as raw_out, \
            cctx.stream_writer(raw_out) as out:
        for start, end in ranges:
            dump.seek(start)
            try:
                xml_bytes = bz2.decompress(dump.read(end - start))
            except (OSError, ValueError, EOFError):
                stats["errors"] += 1
                continue
            for pid, ns, title, redirect, wikitext in parse_pages(xml_bytes):
                stats["pages"] += 1
                if ns != 0:
                    stats["other_ns"] += 1
                    continue
                if redirect or wikitext.lstrip()[:9].lower() == "#redirect":
                    stats["redirects"] += 1
                    continue
                if is_disambiguation(wikitext):
                    stats["disambiguation"] += 1
                    continue
                try:
                    sections = wikitext_to_sections(wikitext)
                except Exception:  # noqa: BLE001 - one malformed page must not stop a shard
                    stats["errors"] += 1
                    continue
                words = sum(len(s.text.split()) for s in sections)
                if words < MIN_WORDS:
                    stats["too_short"] += 1
                    continue
                stats["articles"] += 1
                stats["chars"] += sum(len(s.text) for s in sections)
                out.write(orjson.dumps({
                    "id": pid,
                    "title": title,
                    "url": article_url(title),
                    "sections": [{"heading": s.heading, "text": s.text} for s in sections],
                }) + b"\n")
    os.replace(tmp, out_path)
    return stats


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dump", required=True, type=Path)
    ap.add_argument("--index", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--workers", type=int, default=os.cpu_count() or 1)
    ap.add_argument("--max-shards", type=int, default=0,
                    help="only process the first N shards (for testing)")
    ap.add_argument("--max-bytes", type=int, default=0,
                    help="only use streams that end before this byte offset (partial download)")
    args = ap.parse_args(argv)

    args.out.mkdir(parents=True, exist_ok=True)
    dump_size = args.dump.stat().st_size
    print(f"Reading stream offsets from {args.index.name} ...", flush=True)
    ranges = read_stream_offsets(args.index, dump_size)
    if args.max_bytes:
        ranges = [r for r in ranges if r[1] <= args.max_bytes]
    shards = [ranges[i:i + STREAMS_PER_SHARD] for i in range(0, len(ranges), STREAMS_PER_SHARD)]
    if args.max_shards:
        shards = shards[:args.max_shards]
    todo = [(i, s) for i, s in enumerate(shards)
            if not (args.out / f"part-{i:05d}.jsonl.zst").exists()]
    print(f"{len(ranges)} streams in {len(shards)} shards; {len(shards) - len(todo)} already done, "
          f"{len(todo)} to do with {args.workers} workers.", flush=True)

    totals: dict[str, int] = {}
    started = time.time()
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(process_shard, str(args.dump), s,
                               str(args.out / f"part-{i:05d}.jsonl.zst")): i for i, s in todo}
        for n, fut in enumerate(as_completed(futures), 1):
            stats = fut.result()
            for k, v in stats.items():
                totals[k] = totals.get(k, 0) + v
            elapsed = time.time() - started
            eta = elapsed / n * (len(todo) - n)
            print(f"[{n}/{len(todo)}] shard {futures[fut]:05d}: {stats['articles']} articles "
                  f"| total {totals['articles']:,} articles | {elapsed / 60:.1f} min elapsed, "
                  f"~{eta / 60:.0f} min left", flush=True)

    if not args.max_shards and not args.max_bytes:
        manifest = {"shards": len(shards), "streams": len(ranges), "dump": args.dump.name,
                    "this_run": totals, "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
        (args.out / "manifest.json").write_text(json.dumps(manifest, indent=2))
    print("Done:", json.dumps(totals), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
