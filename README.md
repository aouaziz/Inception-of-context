
Inception-of-Context

A local code indexer. It reads a repository, cuts each file into small pieces, turns the pieces into vectors with a small model on this machine, and stores them in ChromaDB. A search then returns the places in the code that match a question. Nothing is sent to the internet.


Auto (Plain text)
Copy
Write code…
This repository holds Part 1. Part 1 only finds text: it never writes an answer of its own.

The rules this follows
The model runs locally. all-MiniLM-L6-v2 has about 22 million parameters (0.022B), far below the 3B limit.
The database is a persistent ChromaDB folder, not memory.
The index folder (data/) is never indexed, never watched and never in git.
The model weights live in the image or in ~/.cache, never in git.
Folder picture

Auto (Plain text)
Copy
inception-of-context/
├── README.md
├── Makefile                  build, up, index, search, watch, clean
├── Dockerfile                1 image: Python + chromadb + ONNX model
├── docker-compose.yml        1 file, 4 services, 1 data folder
├── .dockerignore
├── .gitignore
│
├── p1/                       Part 1: the local indexer
│   ├── scan.py               1. which files to read
│   ├── chunk.py              2. cut a file into pieces
│   ├── embed.py              3. text to vector, local model
│   ├── store.py              3. Chroma rows + the manifest
│   ├── index.py              4. the incremental index command
│   ├── search.py             5. question to closest chunks
│   ├── watch.py              6. re-index on change (polling fallback)
│   ├── serve.py              7. Overview page at / and /status.json
│   └── requirements.txt
│
├── p2/                       Part 2 (later)
├── p3/                       Part 3 (later)
│
└── data/                     not in git, a volume in compose
    ├── chroma/               the vectors
    └── manifest.json         size, mtime, chunks and model, per file
Inside the container:


Auto (Plain text)
Copy
/app     the code of p1, copied at build time
/repo    your repository, mounted read-only
/data    the index, mounted from ./data on the host
Quick start with Docker

Shell
Copy
make build      # one time, about 300 MB (model included)
make index      # read /repo and write /data
make up         # Overview page at http://localhost:8000
make search Q="where is the retry logic?"
make watch      # optional: re-index while you edit
make down
The model is downloaded during make build, so after the build the container needs no network at all.

Quick start without Docker

Shell
Copy
pip install -r p1/requirements.txt
make local-index
make local-search Q="where is the retry logic?"
make local-page
How many containers
One image, four services, one data folder:

service	life	job
page	always up	the Overview page on port 8000
index	one shot	build or update the index
search	one shot	ask a question
watch	long run	re-index after a change (profile watch)


Parts 2 and 3 add a service to the same file. They get their own Dockerfile only if they need packages that Part 1 does not have (an LLM runtime, for example).

Part 1 steps
step	file	what it does
1	p1/scan.py	list the files worth reading
2	p1/chunk.py	cut each file at functions, classes and headings
3	p1/embed.py, p1/store.py	make vectors, keep them in ChromaDB
4	p1/index.py	index, and re-index only what changed
5	p1/search.py	question to path:line results
6	p1/watch.py	keep the index fresh while you edit
7	p1/serve.py	the Overview page and /status.json


Two backends
IOC_EMBED_BACKEND selects the model code: onnx (default, about 80 MB, no PyTorch) or st (sentence-transformers, needs PyTorch, about 2 GB). Both give 384 numbers for the same text. Vectors from two backends cannot be mixed, so a change of backend needs make rebuild.

Add a block (type / for options)
