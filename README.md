Inception-of-Context — Parts 1, 2 and 3

A local code indexer. It reads a repository, cuts each file into logical pieces,
turns the pieces into vectors with a small model on this machine, and stores
them in ChromaDB. A search then returns the places in the code that match a
question. Nothing is sent to the internet.

This repository holds Parts 1, 2 and 3. Part 1 only finds text. Part 2 (the
Architect API) answers questions about the code with a small local LLM
(qwen2.5:3b in Ollama), using only the chunks Part 1 indexed. Part 3 (the patch
loop) changes the code: a local coder model (qwen2.5-coder:3b) writes a JSON
patch, which is checked, applied atomically, validated, and kept or rolled
back. Jump to "Part 2" or "Part 3" below to run them.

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
    ├── p3/                      Part 3: the patch loop (runs inside the same server)
    │   ├── app.py               the FastAPI app: Parts 1 + 2 routes + POST /patch, one process
    │   ├── patch.py             1. the JSON patch: parse it, the sanity refusals
    │   ├── apply.py             2. snapshot, atomic write (.ioc.tmp + os.replace), exact restore
    │   ├── validate.py          3. run the validation command from ioc.config.yml
    │   ├── loop.py              4. the loop: retrieve, generate, check, apply, validate, retry, roll back
    │   ├── cli.py               make patch
    │   ├── test_loop.py         make test-p3 (fake model, temp copy of target/)
    │   ├── part3.md             the build log: what, why, test outputs, defense questions
    │   └── requirements.txt     PyYAML
    │
    └── target/                  the demo app that gets indexed (mounted /repo)

Inside the container:

    /app     the code of p1, p2 and p3, copied at build time
    /repo    ./target (the demo app): read-write for the server (Part 3 patches it), read-only for the rest
    /data    the index, a named Docker volume (chroma_data)

Quick start with Docker

    make up         # everything; dashboard at http://localhost:8000
                    # (first run: builds the image, about 570 MB, and pulls the two LLMs, about 1.9 GB each)
    make search Q="where is the retry logic?"
    make down

    make up-p1      # Part 1 alone (no LLM), same port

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
    api      always up  Parts 1+2+3: the same server + watcher + Architect API + patch loop + dashboard, port 8000
    ollama   always up  the local LLMs (qwen2.5:3b for /ask, qwen2.5-coder:3b for /patch), reachable only from api
    index    one shot   build or update the index
    search   one shot   ask a question (Part 1 search, no LLM)

    volume         holds
    chroma_data    the index (Chroma + manifest)
    ollama_models  the LLM weights (both models), pulled once by `make model`

`page` and `api` both use port 8000 and the same Chroma folder: run one or the
other, never both (that would be two Chroma clients on one folder). `make up`
stops `page`, `make up-p1` stops `api`.

Who the container runs as: the Makefile passes UID/GID to the build, so files the
server writes in ./target belong to you on the host. With normal Docker that is
your own id (`id -u`). With rootless Docker (common on school machines) it is 0,
because there container root *is* your host user, with no extra rights. Use the
Makefile rather than plain `docker compose build`, which would default to 1000.

Part 2 needs one more Python package (rank_bm25) and Part 3 one more
(PyYAML), so the same Dockerfile installs p2/ and p3/requirements.txt too. The LLM runtime is the official Ollama image,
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
make up-p1                       # Part 1 alone: server + watcher + Overview page
                                 # (the server indexes ./target on start; `make index` does it by hand)
curl -s localhost:8000/status    # expect files/chunks > 0
make search Q="where is the retry logic?"
make down
```

Live sync + feed (edit the demo while the page is up):

```sh
# terminal 1
make up && make logs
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
make up                          # build, pull qwen2.5:3b once (about 1.9 GB), start ollama + api
                                 # dashboard at http://localhost:8000
make ask Q="how are notes saved to disk?"        # answer + ranked sources
make ask Q="is there a function called slugify?" # answered from the index metadata, no LLM
make context Q="delete a note" K=5               # only the ranked chunks, no LLM
make logs                        # server log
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
| Patch Loop | Part 3: intent, k, max attempts, **Run loop**; every attempt and the final patch JSON |

### The API

| Route | Body / query | Returns |
|---|---|---|
| `GET /file` | `?path=notes/storage.py` | file content + each chunk's line range |
| `GET /chunks` | `?offset=0&limit=50` (max 200) | one page of rows + `total` |
| `POST /context` | `{"intent": "...", "k": 5}` (k 1-20) | top-k chunks: `score`, `vector_score`, `bm25_score`, `vector_rank` |
| `POST /facts` | `{"question": "..."}` | what the index metadata alone says (no LLM) |
| `POST /ask` | `{"question": "...", "k": 5}` (k 1-10) | `answer`, `answered_by`, `facts`, `unverified`, ranked `sources` |
| `GET /llm` | | is Ollama reachable, are both models pulled |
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

## Part 3: the patch loop

You type an intent ("add a function word_count(text) to notes/service.py").
The server retrieves context (Part 2), asks a local coder model for a JSON
patch, refuses a bad patch before any write, applies a good one atomically,
runs the validation command, retries with the error log, and in the end either
**keeps** the result or **rolls back** to the exact state before the loop. It
runs in the same server process (one Chroma client). Full explanation, step by
step, with test outputs: `p3/part3.md`.

### Run it

```sh
make up                                         # also pulls qwen2.5-coder:3b once (about 1.9 GB)
make patch I="add a function word_count(text) to notes/service.py that returns the number of words in text"
make patch I="..." K=5 N=3                      # k chunks in the prompt, N attempts before rollback
make test-p3                                    # the loop tests, with a fake model (no Ollama, temp copy)
```

Or the **Patch Loop** tab of the dashboard, or:

```sh
curl -X POST localhost:8000/patch -H 'content-type: application/json' \
     -d '{"intent":"create a new file notes/stats.py with a function word_count(text)","k":5,"max_attempts":3}'
```

`POST /patch {intent, k (1-10), max_attempts (1-5)}` returns every attempt
(generation, sanity check, apply, validation output), the final patch and
`status`: `kept` or `rolled_back`. 409 if a loop is already running, 503 if
Ollama is down (the files are rolled back first).

### The patch format (JSON only)

```json
{"summary": "add word_count()",
 "files": [{"path": "notes/service.py", "op": "modify", "content": "<the complete file after the change>"}]}
```

`op` is `create`, `modify` or `delete`. Ollama's JSON output mode gets this
schema; the server still checks the shape, and invalid JSON is a failed attempt.

### Refused before any write

1. content that leaks our prompt's markers (`INTENT:`, `CONTEXT:`, `[1] path:1-9`, ...)
2. `create` on a file that exists
3. a non-empty file replaced by `""`, `None` or `null`
4. a function whose body is only `pass`, `...` or `return None` (checked with `ast`)
5. a file shrunk by more than 60 %
6. more than 3 files

Also: a path outside `target/`, and `.py` content that does not parse.

### Apply, validate, retry, roll back

1. Snapshot every touched file (bytes, mode, times), or "did not exist".
2. Write every new content to `<file>.ioc.tmp`; only when all are ready,
   `os.replace` them in, then delete. No `.ioc.tmp` is ever left behind.
3. Validate with `index.validate_command` from `target/ioc.config.yml`
   (default `python -m py_compile {files}`): an argument list, no shell,
   `cwd=target/`, 60 s timeout, output captured. It may be a list of commands,
   run in order until the first failure; the demo runs py_compile, then its
   unit tests (`python -m unittest discover -s tests`).
4. Failed: restore the snapshot, send the error log back to the model.
5. After the last failed attempt, or any crash: everything goes back byte for
   byte (created files removed, deleted files restored, same mtimes).
6. Kept: the touched files are re-embedded at once (Part 1's incremental
   indexer, under the index lock), and BM25 is rebuilt before the next search.

The index never sees an attempt that is not kept: the loop holds the index
lock from the first write until the files are kept or restored.

### Settings (environment of the `api` service)

| Variable | Default | Meaning |
|---|---|---|
| `IOC_CODER_MODEL` | `qwen2.5-coder:3b` | the model that writes patches |
| `IOC_PATCH_ATTEMPTS` | `3` | default `max_attempts` |

Without Docker: `make local-serve-p3` (after `pip install -r p3/requirements.txt`
and `ollama pull qwen2.5-coder:3b`).
