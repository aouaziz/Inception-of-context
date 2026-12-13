Inception-of-Context — Part 1

A local code indexer. It reads a repository, cuts each file into logical pieces,
turns the pieces into vectors with a small model on this machine, and stores
them in ChromaDB. A search then returns the places in the code that match a
question. Nothing is sent to the internet.

This repository holds Part 1. Part 1 only finds text: it never writes an answer
of its own.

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
    ├── Dockerfile               1 image: Python + chromadb + ONNX model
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
    ├── p2/                      Part 2 (later)
    ├── p3/                      Part 3 (later)
    │
    └── target/                  the demo app that gets indexed (mounted /repo)

Inside the container:

    /app     the code of p1, copied at build time
    /repo    ./target mounted read-only (the demo app to index)
    /data    the index, a named Docker volume (chroma_data)

Quick start with Docker

    make build      # one time, about 800 MB (ONNX model included)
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
One image, three services, one data volume:

    service  life       job
    page     always up  server + watcher + Overview page on port 8000
    index    one shot   build or update the index
    search   one shot   ask a question

Parts 2 and 3 add a service to the same file. They get their own Dockerfile only
if they need packages that Part 1 does not have (an LLM runtime, for example).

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
