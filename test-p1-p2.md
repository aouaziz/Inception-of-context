# Test Part 1 and Part 2 yourself

Every check below is a requirement from the subject PDF (v1.1). For each one:
**what it must do**, **how to check it**, **what you should see**. The outputs
are real, taken from a run on this repo (8 files, 42 chunks).

Run the checks from the repo root. Open a second terminal for `make logs` if
you want to watch the server while you test.

---

## 0. Start

```sh
make up        # first time: builds the image and pulls qwen2.5:3b + qwen2.5-coder:3b (about 1.9 GB each)
```

You should see, at the end: `dashboard: http://localhost:8000`.

```sh
curl -s localhost:8000/status
```

```json
{"target_path":"/repo","chroma_path":"/data/chroma","embed_model":"chromadb/onnx-all-MiniLM-L6-v2",
 "llm_model":"qwen2.5:3b","watch_mode":"auto","files":8,"chunks":42}
```

---

## Part 1: indexing and synchronization

**What Part 1 does:** walks `./target`, cuts every file into logical chunks
(one per function, method, class, config block or Markdown section), turns each
chunk into 384 numbers with all-MiniLM-L6-v2, stores them in ChromaDB, and keeps
that in sync with the disk while you edit.

### 1.1 Chunks follow the code's structure (not a fixed size)

```sh
curl -s "localhost:8000/file?path=notes/storage.py" | python3 -m json.tool | grep -E '"(name|start_line|end_line)"'
```

You should see one chunk per method: `module` 1-6, `JsonStorage` 7-9,
`JsonStorage.__init__` 10-11, `JsonStorage._load` 13-17, ... `JsonStorage.delete` 34-37.

In the dashboard: **Files** tab, click `notes/storage.py`. Each `▶ name` in the
gutter sits on a `def` or `class` line.

### 1.2 The model runs locally and works offline

```sh
docker run --rm --network none -v inception-of-context_chroma_data:/data ioc \
  python p1/search.py "delete a note" -k 2 --data-dir /data
```

`--network none` = no network at all. You should see:

```
2 result(s) for: delete a note
1. 0.672  notes/service.py:25-28  [method] NotesService.remove_note
2. 0.526  tests/test_service.py:35-38  [method] TestNotesService.test_remove
```

### 1.3 Skipped folders and binary files

```sh
mkdir -p target/node_modules target/.hidden target/build target/__pycache__
echo 'def a(): pass' > target/node_modules/x.py
echo 'def b(): pass' > target/.hidden/y.py
echo 'def c(): pass' > target/build/z.py
echo 'def d(): pass' > target/__pycache__/w.py
printf 'def e():\n    return 1\x00\x00\n' > target/zz_binary.py      # a "binary" file
sleep 3; curl -s localhost:8000/files
rm -rf target/node_modules target/.hidden target/build target/__pycache__ target/zz_binary.py
```

You should see the same 8 files as before, none of the new ones.

The Chroma folder is never indexed: it lives in the `chroma_data` volume at
`/data`, outside `/repo` (the target), and it is excluded anyway.

### 1.4 Incremental update: only the changed chunk is re-embedded

Watch the live feed: dashboard, **Overview** tab (or `curl -s -m 2 localhost:8000/events`).

```sh
printf 'def alpha():\n    return 1\n\n\ndef beta():\n    return 2\n' > target/zz_inc.py    # new file
sleep 3
printf 'def alpha():\n    return 1\n\n\ndef beta():\n    return 22\n' > target/zz_inc.py   # change beta only
```

Feed:

```
[17:32:21] modified: 1 changed, 0 removed (+2 / -0 chunks)    <- new file: 2 chunks written
[17:32:24] modified: 1 changed, 0 removed (+1 / -0 chunks)    <- only beta re-embedded, alpha kept
```

### 1.5 Deleting a file removes its chunks (the watcher survives deletions)

```sh
rm target/zz_inc.py
sleep 3; curl -s localhost:8000/files | grep -c zz_inc     # 0
```

Feed: `deleted: 0 changed, 1 removed (+0 / -2 chunks)`: the file's two chunks
are gone. The server keeps running; add another file after it and it is
indexed as usual.

### 1.6 Polling fallback (for filesystems that drop events)

```sh
IOC_WATCH_MODE=polling make up
curl -s localhost:8000/status          # "watch_mode":"polling"
printf 'def polled():\n    return 1\n' > target/zz_poll.py
sleep 5                                # feed: created ... (+1 / -0 chunks)
rm target/zz_poll.py
make up                                # back to normal mode
```

### 1.7 Overview tab

Open http://localhost:8000 (Overview tab). The subject asks for:

- indexed chunk count, target path, embedding model and LLM model: the line under the title
- per-file chunk count: the table
- a live activity feed: the box at the bottom, which updates when you save a file in `target/`

### 1.8 Part 1 alone still works

```sh
make up-p1                  # stops the full server, starts the Part 1 server
curl -s localhost:8000/     # <title>IoC Overview
make search Q="delete a note"
make up                     # back to the full system
```

---

## Part 2: Architect API and RAG

**What Part 2 does:** an HTTP server, in the **same process** as the watcher
(one Chroma client), that reads the index (`/file`, `/chunks`), finds the
chunks that match a question (`/context`: vectors, re-ranked with BM25), and
answers questions with the local LLM using only those chunks (`/ask`), without
inventing function names.

### 2.1 The endpoints a peer will grade

```sh
curl -s localhost:8000/status
curl -s localhost:8000/files
curl -s "localhost:8000/file?path=notes/storage.py"        # content + chunk line ranges
curl -s "localhost:8000/chunks?offset=0&limit=5"           # paginated, "total": 42
curl -s -m 2 localhost:8000/events                         # Server-Sent Events
```

Errors are handled:

```sh
curl -si "localhost:8000/file?path=../../etc/passwd" | head -1     # 404 (outside the target)
curl -si "localhost:8000/chunks?limit=999" | head -1               # 422 (max 200)
```

### 2.2 `/context`: top-k chunks with a similarity score, BM25 re-rank

```sh
make context Q="delete a note" K=4
```

```
1. 0.768  (vector 0.672, bm25 0.992, vector rank 1)   notes/service.py:25-28  NotesService.remove_note
2. 0.610  (vector 0.443, bm25 1.000, vector rank 12)  tests/test_service.py:22-23  InMemoryStorage.delete
3. 0.571  (vector 0.453, bm25 0.847, vector rank 10)  notes/storage.py:34-37  JsonStorage.delete
...
```

What to point out: the two `delete` methods were only 12th and 10th by vectors;
BM25 (exact words) lifts them to 2nd and 3rd. BM25 only re-orders the chunks
Chroma found, it never adds one.

BM25 follows the watcher:

```sh
curl -s -X POST localhost:8000/context -H 'content-type: application/json' -d '{"intent":"zebracornify","k":1}'   # "bm25_rows":42
printf 'def zebracornify(payload):\n    return {"zebra": payload}\n' > target/zz_sync_probe.py; sleep 3
curl -s -X POST localhost:8000/context -H 'content-type: application/json' -d '{"intent":"zebracornify","k":1}'   # "bm25_rows":43, zz_sync_probe.py::zebracornify first
rm target/zz_sync_probe.py
```

### 2.3 `/ask`: grounded answer + ranked sources

```sh
make ask Q="how are notes saved to disk?"
```

You should see `answered by: llm`, an answer that names only real code
(`JsonStorage.write`, `_save`, `json.dump`), and the ranked sources with their
scores. It takes about 5 to 12 s on CPU.

A question the code cannot answer:

```sh
make ask Q="which function encrypts the notes before saving?"     # "I don't know from the indexed code."
```

### 2.4 No invented symbols (the part the subject grades hardest)

The two question shapes from the subject:

```sh
make ask Q="is there a function called slugify?"
```

```
answered by: symbol-facts  (0.02s)
No. There is no function named `slugify` in the index. Similar names that do exist: `_slugify`, `test_slugify`.
```

```sh
make ask Q="what functions exist in file notes/service.py?"
```

```
answered by: symbol-facts
8 functions in notes/service.py:
- `_slugify` (function) in notes/service.py:7-8
- `NotesService.__init__` (method) ...  add_note, remove_note, list_notes, search, export_async
- `digest_note` (function) in notes/service.py:49-56
```

`symbol-facts` = answered from the index metadata; the LLM was **not** called,
so it cannot invent a name.

More shapes to try: `is there a class named JsonStorage?`,
`does JsonStorage.write exist?`, `where is NotesService defined?`,
`list the methods of JsonStorage`, `how does save_all work?` (a name that does
not exist: you should get "I don't know" or a `guard` refusal, never a
description of `save_all`).

If the model ever names code that is not in the index, the answer is replaced:
`answered by: guard` + "No safe answer: the model's draft named code that is
not in the index." That check is code, not prompt wording.

### 2.5 The LLM is local

```sh
curl -s localhost:8000/llm                    # "url":"http://ollama:11434","reachable":true,"model_pulled":true,"coder_model_pulled":true
docker compose port ollama 11434              # empty / ":0": not published on the host
docker compose exec ollama ollama list        # qwen2.5:3b and qwen2.5-coder:3b, 1.9 GB each
docker volume ls | grep ollama_models         # the weights are in a Docker volume, not in the repo
```

### 2.6 Dashboard (http://localhost:8000)

| Tab | Try | You should see |
|---|---|---|
| Overview | save a file in `target/` | the feed gets a new line, the counts update |
| Ask & Retrieve | type "delete a note", k = 5, **Retrieve** | 5 ranked sources: score bar, `vec`, `bm25`, `vrank`; click one to see its code, click its `path:lines` to open it in Files |
| Ask & Retrieve | same question, **Ask** | an answer with a green `llm` badge, then the sources |
| Ask & Retrieve | "is there a function called slugify?", **Ask** | orange `symbol-facts` badge, answer in 0.0x s |
| ChromaDB Explorer | Next / Prev, rows per page, click a row | "rows 1-42 of 42"; the row opens with path, name, sha256, text |
| Files | click `notes/service.py` | line numbers, a coloured band per chunk, `▶ name` on each chunk's first line |

---

## Nothing heavy in git

```sh
git ls-files | grep -E "\.gguf|\.onnx|chroma|\.sqlite3|data/"    # nothing
git check-ignore -v ollama/x.gguf models/a data/chroma/x.sqlite3  # each one is ignored
```

---

## Stop

```sh
make down       # stops everything; the index and the LLM weights stay for next time
```

`make clean` also deletes the volumes (index **and** LLM weights): the next
`make up` pulls the two models (1.9 GB each) again.
