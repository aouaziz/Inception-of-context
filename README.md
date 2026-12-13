Inception-of-Context — Parts 1 and 2

A local code indexer. It reads a repository, cuts each file into logical pieces,
turns the pieces into vectors with a small model on this machine, and stores
them in ChromaDB. A search then returns the places in the code that match a
question. Nothing is sent to the internet.

This repository holds Part 1 and Part 2. Part 1 only finds text. Part 2 (the
Architect API) answers questions about the code with a small local LLM
(qwen2.5:3b in Ollama), using only the chunks Part 1 indexed. Jump to
"Part 2" below to run it.

The rules this follows
- The model runs locally. all-MiniLM-L6-v2 has about 22 million parameters
  (0.022B), far below the 3B limit.
- The database is a persistent ChromaDB folder, not memory.
- The index folder is never indexed, never watched and never in git.
- The model weights live in the image or in ~/.cache, never in git.
- Updates are chunk-level: a one-line edit re-embeds only the chunks whose
  sha256 body hash changed. Unchanged chunks keep their vectors; line numbers
  are refreshed without re-embedding.

Folder picture

    inception-of-context/
    ├── README.md
    ├── Makefile                 build, up, down, index, rebuild, search, ...
    ├── Dockerfile               1 image, 2 stages: Python + chromadb + ONNX model + our code
    ├── docker-compose.yml       page + index + search, one named volume
    ├── .dockerignore
    ├── .gitignore
    │
    ├── p1/                      Part 1: the local indexer
    │   ├── scan.py              1. which files to read
    │   ├── chunk.py             2. cut a file into pieces (+ sha256 per chunk)
    │   ├── embed.py             3. text to vector, local model
    │   ├── store.py             3. Chroma rows + the manifest
    │   ├── index.py             4. the incremental index command (chunk diff)
    │   ├── search.py            5. question to closest chunks
    │   ├── watch.py             6. standalone re-index on change (optional)
    │   ├── serve.py             7. server + watcher + Overview page (FastAPI)
    │   └── requirements.txt
    │
    ├── p2/                      Part 2: the Architect API + RAG (runs inside the p1 server)
    │   ├── server.py            the FastAPI app: Part 1 routes + Part 2 routes, one process
    │   ├── explore.py           1. /file and /chunks (read the index back)
    │   ├── retrieve.py          2. /context: Chroma top-k, re-ranked with BM25
    │   ├── symbols.py           3. symbol facts from the metadata + anti-invention check
    │   ├── llm.py               4. the Ollama client (local hosts only)
    │   ├── ask.py               5. /ask: retrieval + facts + LLM + guard
    │   ├── dashboard.html       6. the dashboard served at /
    │   ├── cli.py               make ask / make context
    │   └── requirements.txt     rank_bm25
    ├── p3/                      Part 3 (later)
    │
    └── target/                  the demo app that gets indexed (mounted /repo)

Inside the container:

    /app     the code of p1, copied at build time
    /repo    ./target mounted read-only (the demo app to index)
    /data    the index, a named Docker volume (chroma_data)

Quick start with Docker

    make build      # about 570 MB (ONNX model included); a code edit rebuilds in ~2 s
    make index      # index ./target into the chroma_data volume
    make up         # Overview page at http://localhost:8000
    make search Q="where is the retry logic?"
    make down

`make up` starts one process that does everything: it reconciles the index on
start, watches for file events (create, modify, delete, move), re-runs a full
reconcile every 45 seconds as a safety net, and serves the page. There is no
separate watch service: the watcher and the server share one Chroma client.

The model is downloaded during `make build`, so after the build the container
needs no network at all.

Force polling (for network mounts / demo):

    IOC_WATCH_MODE=polling make up

Quick start without Docker

    pip install -r p1/requirements.txt
    make local-index
    make local-search Q="where is the retry logic?"
    make local-serve

How many containers
One image for our code, plus the Ollama image. Five services, two volumes:

    service  life       job
    page     always up  Part 1: server + watcher + Overview page on port 8000
    api      always up  Part 2: the same server + watcher + Architect API and dashboard, port 8000
    ollama   always up  Part 2: the local LLM (qwen2.5:3b), reachable only from api
    index    one shot   build or update the index
    search   one shot   ask a question (Part 1 search, no LLM)

    volume         holds
    chroma_data    the index (Chroma + manifest)
    ollama_models  the LLM weights, pulled once by `make model`

`page` and `api` both use port 8000 and the same Chroma folder: run one or the
other, never both (that would be two Chroma clients on one folder). `make up-p2`
stops `page` for you; run `make down` before going back to `make up`.

Part 2 needs one more Python package (rank_bm25), so the same Dockerfile
installs p2/requirements.txt too. The LLM runtime is the official Ollama image,
not our image.

Part 1 steps

    step  file               what it does
    1     p1/scan.py         list the files worth reading
    2     p1/chunk.py        cut each file at functions, classes and headings
    3     p1/embed.py, p1/store.py   make vectors, keep them in ChromaDB
    4     p1/index.py        index, and re-index only the chunks that changed
    5     p1/search.py       question to path:line results
    6     p1/watch.py        optional: standalone keep-fresh loop
    7     p1/serve.py        FastAPI: /, /status, /files, /events (SSE)

Overview page
- `/`        counts, file table, live activity feed (Server-Sent Events)
- `/status`  the same numbers as JSON
- `/files`   one row per indexed file, with chunk counts
- `/events`  live feed of index changes

Two backends
IOC_EMBED_BACKEND selects the model code: onnx (default, about 80 MB, no
PyTorch) or st (sentence-transformers, needs PyTorch, about 2 GB). Both give 384
numbers for the same text. Vectors from two backends cannot be mixed, so a
change of backend needs `make rebuild`. Only the onnx backend is installed by
default; install sentence-transformers by hand if you want `st`.

## Verify Part 1 (what a peer will test)

```sh
make build                       # one time; bakes the ONNX model into the image
make index                       # index ./target into the chroma_data volume
make up                          # server + watcher + Overview page
curl -s localhost:8000/status    # expect files/chunks > 0
make search Q="where is the retry logic?"
make down
```

Live sync + feed (edit the demo while the page is up):

```sh
# terminal 1
make up && docker compose logs -f page
# terminal 2 — every change re-indexes only the chunks whose sha256 changed
echo "# probe" >> target/main.py                       # feed: modified, +N chunks
git checkout -- target/main.py 2>/dev/null || true     # feed: modified, count drops back
```

Polling fallback (filesystems that drop inotify events):

```sh
IOC_WATCH_MODE=polling make up
```

What "done" looks like: chunk count, target path, embedding model and per-file
chunk counts on `/`; the feed fires within a second or two of an edit; a
one-function edit re-embeds only that chunk; a deleted file's chunks disappear;
the model works with the network off after the first build.

## Part 2: the Architect API and RAG

Part 2 answers questions about the indexed code. It runs **inside the same
process** as the Part 1 server (one Chroma client, shared with the watcher), and
talks to a local LLM in the `ollama` container. Nothing goes to the internet:
after `make build` and `make model` the whole stack works offline.

Full explanation, step by step, with test outputs: `part2.md`.

### Run it

```sh
make build                       # the image (Part 1 + Part 2 code)
make model                       # one time: pull qwen2.5:3b (about 1.9 GB) into the ollama_models volume
make up-p2                       # ollama + api; dashboard at http://localhost:8000
make ask Q="how are notes saved to disk?"        # answer + ranked sources
make ask Q="is there a function called slugify?" # answered from the index metadata, no LLM
make context Q="delete a note" K=5               # only the ranked chunks, no LLM
make logs-p2                     # server log
make down                        # stop; volumes (index, weights) stay
```

`make clean` deletes both volumes: the index **and** the LLM weights (run
`make model` again after it). While the server runs, `make index` is not needed:
the watcher keeps the index up to date.

### The dashboard (http://localhost:8000)

| Tab | Shows |
|---|---|
| Overview | counts, files, live activity feed (the Part 1 page) |
| Ask & Retrieve | question box, k selector, **Retrieve** (chunks only) and **Ask** (LLM answer), ranked sources with their scores |
| ChromaDB Explorer | every row of the collection, page by page; click a row for its text and metadata |
| Files | a file with line numbers; the gutter shows each chunk's boundaries and name |

### The API

| Route | Body / query | Returns |
|---|---|---|
| `GET /file` | `?path=notes/storage.py` | file content + each chunk's line range |
| `GET /chunks` | `?offset=0&limit=50` (max 200) | one page of rows + `total` |
| `POST /context` | `{"intent": "...", "k": 5}` (k 1-20) | top-k chunks: `score`, `vector_score`, `bm25_score`, `vector_rank` |
| `POST /facts` | `{"question": "..."}` | what the index metadata alone says (no LLM) |
| `POST /ask` | `{"question": "...", "k": 5}` (k 1-10) | `answer`, `answered_by`, `facts`, `unverified`, ranked `sources` |
| `GET /llm` | | is Ollama reachable, is the model pulled |
| `GET /status`, `/files`, `/events` | | Part 1 routes, unchanged |

```sh
curl "localhost:8000/file?path=notes/storage.py"
curl "localhost:8000/chunks?offset=0&limit=5"
curl -X POST localhost:8000/context -H 'content-type: application/json' -d '{"intent":"delete a note","k":4}'
curl -X POST localhost:8000/ask     -H 'content-type: application/json' -d '{"question":"how are notes saved to disk?","k":5}'
```

### How an answer is made

1. **Retrieve:** Chroma returns the 20 closest chunks (MiniLM vectors). BM25
   (`rank_bm25`, in memory) re-ranks them: `score = 0.7 x vector + 0.3 x BM25`.
   BM25 only re-orders, it never adds a chunk. It is rebuilt after every index
   change (it listens to the same event feed as the live page).
2. **Symbol questions** ("is there a function called X?", "what functions exist
   in file Y?") are answered from the chunk metadata (name, kind, path). The LLM
   is not called.
3. **Other questions:** the prompt holds the rules, checked facts about every
   code name in the question, and the k chunks. qwen2.5:3b answers at
   temperature 0.
4. **Guard:** every code name in the answer must exist in the index. If one
   does not, the answer is refused and replaced by a message that says which
   names are not in the index. So `/ask` never invents a symbol, even if the
   model tries.

### Settings (environment of the `api` service)

| Variable | Default | Meaning |
|---|---|---|
| `IOC_OLLAMA_URL` | `http://ollama:11434` | where Ollama is; only `ollama`, `localhost`, `127.0.0.1` are accepted |
| `IOC_LLM_MODEL` | `qwen2.5:3b` | the model (keep it in the 3B class) |

### Without Docker

```sh
pip install -r p1/requirements.txt -r p2/requirements.txt
ollama pull qwen2.5:3b            # needs Ollama installed and running on localhost:11434
make local-index
make local-serve-p2               # dashboard at http://127.0.0.1:8000
```

### What is never committed

`.gitignore` keeps out the index (`data/`, `chroma/`, `*.sqlite3`), the model
weights and caches (`ollama/`, `.ollama/`, `models/`, `*.gguf`,
`*.safetensors`, `*.bin`, `*.onnx`, `.cache/`). In Docker the weights live in
the `ollama_models` volume and the index in `chroma_data`, outside the repo.
