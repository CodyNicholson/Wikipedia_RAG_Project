#!/bin/bash
# Builds everything the app reads from the Wikipedia dump, in ./data (git-ignored):
#   1. data/raw/       the pages-articles-multistream dump + index    (~27 GB, download_dump.sh)
#   2. data/articles/  plain-text articles, zstd JSON Lines shards     (~15 GB, ~2 h on 4 cores)
#   3. data/index/     Tantivy BM25 index of ~150-word passages        (~20 GB, ~1.5 h)
#
#   ./data-pipeline/build_data.sh              newest dump, all steps (finished steps are skipped)
#   ./data-pipeline/build_data.sh 20261101     a specific dump date
#   FORCE=1 ./data-pipeline/build_data.sh      re-extract and re-index even if output exists
#
# Steps 2 and 3 run in the backend image (docker compose --profile pipeline) with no network.
# The live site keeps serving the old index while a new one is built; restart the backend
# (or run pipeline-run.sh) afterwards to switch to it.
set -euo pipefail

cd "$(dirname "$0")/.."

./data-pipeline/download_dump.sh "${1:-}"
DATE="$(cat data/raw/DUMP_DATE)"
DUMP="/data/raw/enwiki-${DATE}-pages-articles-multistream.xml.bz2"
INDEX="/data/raw/enwiki-${DATE}-pages-articles-multistream-index.txt.bz2"

export PIPELINE_UID="$(id -u)" PIPELINE_GID="$(id -g)"
run() { docker compose --profile pipeline run --rm --build pipeline "$@"; }

# Articles from another dump date would be mixed into the new shards: start over.
if [ -f data/articles/manifest.json ] && ! grep -q "enwiki-${DATE}-" data/articles/manifest.json; then
  echo "data/articles is from another dump: removing it."
  rm -rf data/articles
fi
if [ "${FORCE:-0}" = 1 ]; then
  rm -rf data/articles
fi

if [ -f data/articles/manifest.json ]; then
  echo "=== Articles already extracted from ${DATE} (FORCE=1 to redo) ==="
else
  echo "=== Extracting articles (resumable: rerun to continue) ==="
  run python -m pipeline.extract --dump "$DUMP" --index "$INDEX" --out /data/articles
fi

if [ -f data/index/wikirag_manifest.json ] && [ "${FORCE:-0}" != 1 ] \
   && [ data/index/wikirag_manifest.json -nt data/articles/manifest.json ]; then
  echo "=== Index is newer than the articles (FORCE=1 to rebuild) ==="
else
  echo "=== Building search index ==="
  run python -m pipeline.build_index --articles /data/articles --out /data/index
fi

du -sh data/raw data/articles data/index
echo "Data ready. Deploy (or restart the backend) to use it: ./pipeline-run.sh"
