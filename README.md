# Wikipedia RAG ("Sidenote")

Ask a question in plain English; the app finds the most relevant passages in **all of English
Wikipedia** and a small local language model writes an answer from them, citing each passage.
It runs entirely on one CPU-only home server: no paid APIs, no GPU.

```
Browser (React)  ──>  nginx (rixus-frontend:80)  ──>  FastAPI backend  ──>  Ollama (local LLM)
                       static UI, /api proxy,           │  1. BM25 search (Tantivy) over ~40M passages
                       per-IP rate limits               │  2. cross-encoder rerank (ONNX, CPU)
                                                        │  3. prompt with the top passages
                                                        └─ streams sources + answer (SSE)
```

## How it works

1. **Data** (`data-pipeline/`, `backend/pipeline/`): the official
   `enwiki-*-pages-articles-multistream.xml.bz2` dump (current revision of every page, wikitext
   only: no images or history) is downloaded from dumps.wikimedia.org and checksum-verified.
   Its independent bz2 streams are parsed in parallel; wikitext becomes plain text section by
   section (templates, references, tables, files and end-matter dropped; dates, units and
   language templates kept). Output: `data/articles/part-NNNNN.jsonl.zst`, one article per line:
   `{"id", "title", "url", "sections": [{"heading", "text"}]}`.
2. **Index**: articles are split into ~150-word passages along paragraph and sentence
   boundaries and indexed with [Tantivy](https://github.com/quickwit-oss/tantivy) (BM25, English
   stemming) in `data/index/`.
3. **Retrieval**: two BM25 queries (all fields, and passages of articles whose title matches a
   question word) give ~60 candidates; `ms-marco-MiniLM-L-6-v2` reranks them; the top passages
   (at most 2 per article, clearly irrelevant ones dropped) go to the model.
4. **Generation**: Ollama runs a small instruct model (`OLLAMA_MODEL` in `.env`). The answer
   streams token by token with `[n]` citations that the UI links to margin notes. One answer
   is generated at a time; others wait in a short queue, and each visitor has per-minute and
   per-day limits.

Dense embeddings of all ~7M articles were ruled out: on this 4-core, 11 GB RAM, GPU-less server
they would take days to compute and not fit in memory. BM25 + a reranker answers in ~2 s.

## Build the data (once, several hours)

```bash
./data-pipeline/build_data.sh            # newest dump; or pass a date, e.g. 20261101
```

| Step | Output | Size | Time (4 cores) |
|---|---|---|---|
| Download + verify | `data/raw/` | ~27 GB | ~1.5 h at 5 MB/s |
| Extract plain text | `data/articles/` | ~15 GB | ~2 h |
| Build index | `data/index/` | ~20 GB | ~1.5 h |

Every step resumes or skips finished work when rerun. `data/` is git-ignored. To refresh to a
newer dump, rerun the script (it detects the new date) and then redeploy.

## Deploy

`pipeline-run.sh` (git-ignored, like the other projects) pulls the latest code, builds the
images while the current site stays up, removes **all** containers on the host, starts the
Cloudflare tunnel and this stack, waits for it to be healthy and checks `rixus-frontend:80` on
`tunnel-net`. It needs `TUNNEL_TOKEN` set globally on the server and stops early if
`data/index` hasn't been built.

```bash
./pipeline-run.sh
```

The first deploy also downloads the model into the `ollama-models` volume.

## Test without touching the live site

```bash
docker compose -p wikirag-test -f docker-compose.yml -f docker-compose.test.yml up -d --build
# UI on http://127.0.0.1:3901
docker compose -p wikirag-test -f docker-compose.yml -f docker-compose.test.yml down
```

Unit tests:

```bash
docker build -t wikirag-backend:dev backend
docker run --rm -v "$PWD/backend":/src:ro -w /src wikirag-backend:dev \
  sh -c 'pip install -q --user pytest==9.2.0 && python -m pytest -q -p no:cacheprovider tests'
docker build --target test frontend
```

## Configuration (`.env`)

| Variable | Default | Meaning |
|---|---|---|
| `OLLAMA_MODEL` | `qwen2.5:3b` | Ollama model that writes answers |
| `OLLAMA_THINK` | (unset) | `0` turns off "thinking" for reasoning models |
| `ASK_PER_MINUTE` / `ASK_PER_DAY` | 3 / 60 | per-visitor question limits |
| `MAX_QUEUE` | 6 | questions allowed to wait for the model |

## API

| Endpoint | |
|---|---|
| `GET /api/status` | index size, model, queue |
| `POST /api/search` `{"question"}` | best passages, no LLM (~2 s) |
| `POST /api/ask` `{"question"}` | `text/event-stream`: `sources`, `queue`, `token`…, `done` / `error` |

Wikipedia text is available under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).
This project is not affiliated with the Wikimedia Foundation.
