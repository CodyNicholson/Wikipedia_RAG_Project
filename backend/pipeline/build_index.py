"""Builds the Tantivy (BM25) search index of passages from the extracted article shards.

    python -m pipeline.build_index --articles data/articles --out data/index

The index is built in a sibling directory (<out>.building) and swapped into place when it is
complete, so a running API keeps a usable index until the new one is ready (restart the backend
to pick it up). Worker processes read and chunk the shards; the main process feeds the writer.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import sys
import time
from multiprocessing import Pool
from pathlib import Path

import orjson
import tantivy
import zstandard

from app.index_schema import build_schema

from .chunking import chunk_article


def chunk_shard(path: str) -> tuple[list[tuple], int]:
    rows: list[tuple] = []
    articles = 0
    with open(path, "rb") as f, zstandard.ZstdDecompressor().stream_reader(f) as reader:
        for line in io.TextIOWrapper(reader, encoding="utf-8"):
            art = orjson.loads(line)
            articles += 1
            for i, p in enumerate(chunk_article(art["sections"])):
                rows.append((art["id"], art["title"], i, p.section, p.text))
    return rows, articles


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--articles", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument("--heap-mb", type=int, default=1500, help="tantivy writer memory budget")
    ap.add_argument("--max-shards", type=int, default=0, help="index only N shards (testing)")
    args = ap.parse_args(argv)

    shards = sorted(str(p) for p in args.articles.glob("part-*.jsonl.zst"))
    if args.max_shards:
        shards = shards[:args.max_shards]
    if not shards:
        print(f"No part-*.jsonl.zst shards in {args.articles}", file=sys.stderr)
        return 1

    building = args.out.with_name(args.out.name + ".building")
    shutil.rmtree(building, ignore_errors=True)
    building.mkdir(parents=True)
    index = tantivy.Index(build_schema(), path=str(building))
    writer = index.writer(heap_size=args.heap_mb * 1024 * 1024, num_threads=2)

    started = time.time()
    total_passages = total_articles = 0
    with Pool(args.workers) as pool:
        for n, (rows, articles) in enumerate(pool.imap_unordered(chunk_shard, shards), 1):
            for article_id, title, idx, section, text in rows:
                writer.add_document(tantivy.Document(
                    title=title, section=section, body=text, article_id=article_id, passage=idx))
            total_passages += len(rows)
            total_articles += articles
            if n % 10 == 0 or n == len(shards):
                elapsed = time.time() - started
                print(f"[{n}/{len(shards)} shards] {total_articles:,} articles, "
                      f"{total_passages:,} passages | {elapsed / 60:.1f} min elapsed, "
                      f"~{elapsed / n * (len(shards) - n) / 60:.0f} min left", flush=True)

    print("Committing and merging segments ...", flush=True)
    writer.commit()
    writer.wait_merging_threads()

    (building / "wikirag_manifest.json").write_text(json.dumps({
        "articles": total_articles,
        "passages": total_passages,
        "shards": len(shards),
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "source": json.loads((args.articles / "manifest.json").read_text()).get("dump")
        if (args.articles / "manifest.json").exists() else None,
    }, indent=2))

    # Tantivy creates files owner-only; the API container reads them as another user.
    for root, dirs, files in os.walk(building):
        for name in dirs:
            os.chmod(os.path.join(root, name), 0o755)
        for name in files:
            os.chmod(os.path.join(root, name), 0o644)
    os.chmod(building, 0o755)
    # Tantivy opens its meta lock file for writing even to read the index. The files exist,
    # so the API (another uid) only needs write permission on them, not on the directory.
    for lock in (".tantivy-meta.lock", ".tantivy-writer.lock"):
        (building / lock).touch()
        os.chmod(building / lock, 0o666)

    old = args.out.with_name(args.out.name + ".old")
    shutil.rmtree(old, ignore_errors=True)
    if args.out.exists():
        args.out.rename(old)
    building.rename(args.out)
    shutil.rmtree(old, ignore_errors=True)
    print(f"Index ready at {args.out}: {total_articles:,} articles, {total_passages:,} passages "
          f"in {(time.time() - started) / 60:.1f} min.", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
