#!/bin/bash
# Downloads the English Wikipedia "pages-articles-multistream" dump (current revision of every
# page, wikitext only: no images, no edit history) and its index from dumps.wikimedia.org,
# then verifies both against the dump's published SHA-1 sums.
#
#   ./download_dump.sh            # newest complete dump (the one "latest/" points to)
#   ./download_dump.sh 20261101   # a specific dump date
#
# Files land in ../data/raw/. Downloads resume if interrupted (curl -C -). Wikimedia allows
# only 2 parallel connections per IP, so the two files download one after the other.
set -euo pipefail

cd "$(dirname "$0")/.."
RAW=data/raw
mkdir -p "$RAW"
BASE=https://dumps.wikimedia.org/enwiki

if [ -n "${1:-}" ]; then
  DATE="$1"
else
  # latest/ holds files named enwiki-latest-*; the sha1sums file there names the real date.
  DATE="$(curl -fsS "$BASE/latest/enwiki-latest-sha1sums.txt" \
    | grep -oE 'enwiki-[0-9]{8}-pages-articles-multistream\.xml\.bz2' | head -1 | cut -d- -f2)"
fi
echo "Dump date: $DATE"

if [ "$(cat "$RAW/DUMP_DATE" 2>/dev/null)" = "$DATE" ]; then
  echo "The $DATE dump is already downloaded and verified."
  exit 0
fi

curl -fsS -o "$RAW/enwiki-$DATE-sha1sums.txt" "$BASE/$DATE/enwiki-$DATE-sha1sums.txt"

for f in "enwiki-$DATE-pages-articles-multistream-index.txt.bz2" \
         "enwiki-$DATE-pages-articles-multistream.xml.bz2"; do
  echo "Downloading $f"
  curl -fL --retry 20 --retry-delay 10 --retry-all-errors -C - -o "$RAW/$f" "$BASE/$DATE/$f"
done

echo "Verifying checksums"
cd "$RAW"
grep -E "pages-articles-multistream(-index\.txt|\.xml)\.bz2$" "enwiki-$DATE-sha1sums.txt" | sha1sum -c -
# Written only after verification: build_data.sh and reruns of this script rely on it.
echo "$DATE" > DUMP_DATE
echo "Download complete."
