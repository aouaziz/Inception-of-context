# Part 2: the Architect API and RAG, what was built and why

A log of Part 2, step by step, kept up to date as the work goes. Each step says
**what** was built, **why**, **which function does what**, and **how it was
tested** (the real commands and outputs). Use it to make the cheat sheet.

Status: all steps done (0 to 6), plus Makefile and README.

Since Part 3: `make up` runs `uvicorn app:app --app-dir p3`. `p3/app.py`
imports this Part 2 server and adds `POST /patch`; everything below still
works the same way. `/llm` also reports the coder model. See `p3/part3.md`.

---

## The big picture in 6 lines

1. Part 1 cuts the code into chunks and stores them in ChromaDB (vectors + text + metadata).
2. Part 2 **reads** those chunks back (`/file`, `/chunks`).
3. It **retrieves** the chunks that match a question: vectors first, BM25 re-rank (`/context`).
4. It answers **symbol questions** ("is there a function X?") straight from the metadata, no LLM (Step 3).
5. It asks a **local LLM** (qwen2.5:3b in Ollama) to answer using only those chunks, then a code **guard** refuses any answer that names code not in the index (`/ask`, Steps 4-5).
6. A **dashboard** at `/` shows all of it: Overview, Ask & Retrieve, ChromaDB Explorer, Files (Step 6).

Nothing leaves the machine: the embedding model and the LLM both run locally.

---

## The one rule that shaped the design: one Chroma client per process

Two processes writing the same Chroma folder with two clients can break it. So
Part 2 is **not** a second server. It runs **inside** the Part 1 server process:

```
                 one process: uvicorn server:app --app-dir p2
 ┌──────────────────────────────────────────────────────────────────┐
 │ p1/serve.py (imported, not changed)                              │
 │   store  = ChromaStore(DATA_DIR)   <- THE one Chroma client      │
 │   embedder, store_lock, watcher thread, reconcile thread         │
 │   routes: /  /status  /files  /events                            │
 │                                                                  │
 │ p2/server.py                                                     │
 │   imports serve, reuses serve.store / serve.store_lock           │
 │   wraps serve.lifespan (so the watcher still starts)             │
 │   adds routes: / (dashboard) /file /chunks /context /facts       │
 │                /llm /ask                                         │
 └──────────────────────────────────────────────────────────────────┘
```

**How:** `p2/server.py` does `import serve`. Importing it builds the store, the
embedder and the Part 1 routes. Then:

- `lifespan()` runs `serve.lifespan(app)` inside its own, so the startup
  reconcile, the watcher and the 45 s safety loop start exactly as in Part 1.
- `app.include_router(serve.app.router)` copies the Part 1 routes into the
  Part 2 app. It is called **last**, so a Part 2 route with the same path wins.
- Every Chroma read takes `serve.store_lock`, the same lock the watcher holds
  while it writes. A read never sees a file half written.

**Defense line:** "Part 2 does not open Chroma. It imports the Part 1 server
module and uses its `store` object, so there is exactly one PersistentClient in
the process, shared with the watcher."

---

## Files

| File | Job |
|---|---|
| `p2/server.py` | the FastAPI app: Part 1 + Part 2 routes in one process |
| `p2/explore.py` | Step 1: read rows back (`/file`, `/chunks`) |
| `p2/retrieve.py` | Step 2: vector search + BM25 re-rank (`/context`) |
| `p2/symbols.py` | Step 3: symbol facts from the metadata + the anti-invention check |
| `p2/llm.py` | Step 4: the Ollama client (stdlib `urllib`, local hosts only) |
| `p2/ask.py` | Step 5: the RAG pipeline (`/ask`) |
| `p2/dashboard.html` | Step 6: the dashboard (one static file, no CDN) |
| `p2/cli.py` | `make ask` / `make context`: one HTTP call, readable output |
| `p2/requirements.txt` | `rank_bm25` (only new package) |
| `Dockerfile` | rewritten in two stages: installs both requirements files, copies `p1/` and `p2/` (see "The Docker image") |
| `docker-compose.yml` | new services `api` (Part 2 server) and `ollama` (the LLM), new volume `ollama_models` |
| `Makefile` | `make up` = the whole system; new targets `up-p1`, `model`, `ask`, `context`, `local-serve-p2` |
| `README.md` | a Part 2 section: run, dashboard, API, how an answer is made |
| `.gitignore` | model weights, model caches, Chroma folders |

Changes outside `p2/`: `Dockerfile` (rewritten, two stages), `docker-compose.yml`,
`Makefile`, `README.md`, `.gitignore`, `.dockerignore`. No Part 1 Python file
changed except the bug fixes (3 at Step 0, plus the delete counter).

The `api` service uses the same port (8000) and the same `chroma_data` volume
as `page`. **Never run both:** that would be two Chroma clients on one folder.

Run it:

```
docker compose up -d --build api
curl localhost:8000/status
```

---

## Step 0: three Part 1 bugs fixed

| # | File | Bug | Fix |
|---|---|---|---|
| 1 | `p1/index.py` | `store` was created **after** the loop that handles removed files. With `make index` (store = None) the loop skipped `delete_path`, forgot the file in the manifest, and the rows stayed in Chroma forever. | Create the store **before** the removal loop. |
| 2 | `p1/watch.py` | Events mode called `scan.is_indexable(raw, root, exclude_paths=[data_dir])` where `data_dir` was already the list `self.excludes`: a list inside a list. The exclude check broke, so no event was ever accepted. | Pass `exclude_paths=excludes` (the list itself). |
| 3 | `p1/index.py` + `p1/serve.py` | A file deleted between scan and read made `chunk_file` raise `FileNotFoundError`. That killed the reconcile thread for good. | `try/except OSError` around `chunk_file` (count it as `failed`, keep its old rows, carry on). And `reconcile_loop` catches any error so one bad pass never ends the safety net. |

Tested inside the image on a temporary copy of `target/`:

```
== bug 1: deleted file loses its rows after a fresh `make index` ==
rows for zz_probe.py after index : 1
report removed = 1
rows for zz_probe.py after delete: 0
== bug 2: watch.py events mode reacts to a save ==
flushes: 2 | second flush indexed = 1
== bug 3: a file vanishing mid-run does not crash index() ==
cannot read zz_new.py: /tmp/tmpu1t7lked/zz_new.py
index() returned normally: failed = 1 indexed = 0
```

---

## Step 1: `GET /file` and `GET /chunks`

**What:** two read-only routes to see what is in the index.

- `GET /file?path=notes/storage.py` returns the file text (read from disk) plus
  every chunk of that file with its line range. The Files tab will draw the
  ranges in the gutter.
- `GET /chunks?offset=0&limit=50` returns one page of rows (id, metadata, text)
  plus `total`. The ChromaDB Explorer tab will page through it.

**Functions (`p2/explore.py`):**

| Function | Does |
|---|---|
| `collection(store)` | returns `store._collection`. The **only** place Part 2 reaches inside the Part 1 store, because Part 1 has no method for "rows by path with metadata" or "a page of rows". |
| `safe_path(target_dir, rel)` | `realpath` the path, refuse it if it is outside the target. Stops `../../etc/passwd` and symlinks pointing out. |
| `chunk_ranges(store, rel)` | `collection.get(where={"path": rel})`: the chunks of one file, sorted by start line. |
| `file_view(store, target_dir, rel)` | file text + line count + `chunk_ranges`. `None` if the file does not exist, which gives a 404. |
| `list_chunks(store, offset, limit)` | `collection.get(offset=, limit=)`: one page. `limit` is capped at `MAX_PAGE = 200`. |

**Why the content comes from disk and not from Chroma:** Chroma only holds the
non-empty chunks. The disk file is the full text with blank lines, which is
what you want to show with line numbers.

**Tests:**

```
$ curl "localhost:8000/file?path=notes/storage.py"
{"path": "notes/storage.py", "lines": 37, "content": "...",
 "chunks": [{"id":"notes/storage.py::module","kind":"module","start_line":1,"end_line":6},
            {"id":"notes/storage.py::JsonStorage","kind":"class","start_line":7,"end_line":9},
            {"id":"notes/storage.py::JsonStorage.__init__","kind":"method","start_line":10,"end_line":11},
            ... 9 chunks in total ...]}

$ curl "localhost:8000/chunks?offset=0&limit=3"
{"total": 42, "offset": 0, "limit": 3, "items": [{"id": "README.md::Notes Demo App", ...}, ...]}

$ curl "localhost:8000/chunks?offset=40&limit=5"      -> total 42, the last 2 rows
$ curl -i "localhost:8000/file?path=../../etc/passwd"  -> 404
$ curl -i "localhost:8000/chunks?limit=999"            -> 422 (limit max is 200)
```

---

## Step 2: `POST /context {intent, k}`, vector search + BM25 re-rank

**What:** give a question (the "intent"), get the `k` best chunks back, each
with its scores.

```
curl -X POST localhost:8000/context -H 'content-type: application/json' \
     -d '{"intent": "delete a note", "k": 4}'
```

### The two scores

| Score | Measures | Good at | Weak at |
|---|---|---|---|
| **vector** (`1 - cosine distance`, from Chroma) | meaning | "where do we save notes?" finds `write` even without the word "save" | exact names: a small model can blur `slugify` with other helpers |
| **BM25** (`rank_bm25.BM25Okapi`) | shared words, rare words count more | exact names and keywords | synonyms: it knows nothing about meaning |

### The algorithm (`retrieve.retrieve`)

1. **Vector first.** Embed the intent with MiniLM (same model as the index) and
   ask Chroma for the `CANDIDATES = 20` closest chunks (`store.query`, Part 1).
2. **BM25 on those candidates only.** Score them with BM25, then divide by the
   best candidate's score so BM25 is between 0 and 1, like the vector score.
3. **Mix:** `score = 0.7 * vector + 0.3 * bm25` (`BM25_WEIGHT = 0.3`). Sort by
   `score`, keep `k`.

**Why BM25 is a re-ranker and not a replacement:** only chunks that Chroma found
can come out. BM25 can change their **order**, never add a chunk. Chroma stays
the source of truth for what is relevant; BM25 only sharpens the order on exact
words.

Every result keeps `vector_score`, `bm25_score`, `score`, `vector_rank` (its
place before re-ranking) and `rank` (its place after), so you can see what BM25
changed.

### The tokenizer (`retrieve.tokenize`)

BM25 compares words, so question and code must be cut into words the same way:

1. Split camelCase: `readAll` -> `read All`.
2. Lowercase and keep runs of letters/digits: `_save(self)` -> `save`, `self`.
3. Drop `STOPWORDS` (`how`, `are`, `to`, `the`...): question words that match everything.
4. `stem()`: cut one ending from `ing, ed, es, s, e`. `saved` -> `sav`, `save` -> `sav`.

**Why steps 3 and 4 exist (found while testing):** the first version had
neither. On "how are notes saved to disk?" BM25 could only match the word
"notes" (everywhere in this app), not "saved" against `_save`. That pushed the
best vector hit `JsonStorage.write` out of the top 4. With stopwords + stemming
it is back at rank 1 (see the test below).

### Keeping BM25 in sync with the watcher

The BM25 table lives in memory (`Bm25Index` in `p2/retrieve.py`). It must change
when the index changes.

- Part 1's watcher calls `serve.publish_event(...)` after every write. That
  pushes the event into each queue in `serve.subscribers` (the live feed of the
  Overview page uses the same list).
- `server.forward_index_events()` adds **one more queue** to that list. For every
  event it calls `bm25.mark_dirty()`.
- The next `/context` sees `dirty = True` and calls `Bm25Index.rebuild()`: read
  every document from Chroma (500 per page), tokenize, build a new `BM25Okapi`.

**Why "dirty + rebuild later" and not "rebuild now":** ten saves in a row cost
one rebuild, on the next question. With a few hundred chunks a rebuild is a few
milliseconds.

### Functions

| Function / object | Does |
|---|---|
| `tokenize(text)` / `stem(word)` | text -> list of BM25 words (see above) |
| `Bm25Index.mark_dirty()` | sets `dirty = True` (called on every index event) |
| `Bm25Index.rebuild(store)` | reads all Chroma documents, builds `BM25Okapi` |
| `Bm25Index.scores(store, query, ids)` | rebuild if dirty, then BM25 score of each candidate id |
| `retrieve(store, embedder, bm25, intent, k)` | the 3 steps: Chroma top 20 -> BM25 -> mix, sort, keep k |
| `server.forward_index_events()` | listens to Part 1's events, marks BM25 dirty |
| `server.post_context()` | the route: validates `{intent, k}` (k from 1 to 20), takes `store_lock`, calls `retrieve` |

### Tests

Columns: final `score`, `vector` score, `bm25` score (0..1), `vrank` = rank
before re-ranking.

```
$ curl -X POST localhost:8000/context -d '{"intent":"how are notes saved to disk?","k":4}'
rank  score vector   bm25 vrank  id
   1 0.6947 0.5638    1.0     1  notes/storage.py::JsonStorage.write  L29-32
   2 0.4755 0.5402 0.3244     2  ioc.config.yml::lines 1-3  L1-3
   3 0.4699 0.5148 0.3651     3  notes/service.py::NotesService.list_notes  L30-34
   4 0.4469 0.5027 0.3165     4  tests/test_service.py::InMemoryStorage.write  L19-20

$ curl -X POST localhost:8000/context -d '{"intent":"slugify a title","k":4}'
   1 0.8302 0.7575    1.0     1  notes/service.py::_slugify  L7-8
   2 0.5924 0.4255 0.9818     3  notes/service.py::NotesService.add_note  L18-23
   3 0.5759 0.4043 0.9762     4  notes/service.py::NotesService.remove_note  L25-28
   4 0.5682 0.5014  0.724     2  tests/test_service.py::TestNotesService.test_slugify  L45-46

$ curl -X POST localhost:8000/context -d '{"intent":"delete a note","k":4}'
   1  0.768 0.6719 0.9921     1  notes/service.py::NotesService.remove_note  L25-28
   2 0.6101  0.443    1.0    12  tests/test_service.py::InMemoryStorage.delete  L22-23
   3 0.5714 0.4532 0.8471    10  notes/storage.py::JsonStorage.delete  L34-37
   4 0.4702 0.5256 0.3409     2  tests/test_service.py::TestNotesService.test_remove  L35-38

$ curl -X POST localhost:8000/context -d '{"intent":"","k":4}'   -> 422
```

The "delete a note" case is the re-ranker at work: the two `delete` methods were
only 12th and 10th by vector, BM25 lifts them to 2nd and 3rd.

Sync test (file created then deleted in `target/` while the server runs):

```
before:                                  bm25_rows = 42
   1 0.4735 0.2479 1.0 notes/service.py::digest_note
after creating target/zz_sync_probe.py:  bm25_rows = 43
   1 0.9019 0.8599 1.0 zz_sync_probe.py::zebracornify
after deleting it:                       bm25_rows = 42
   1 0.4735 0.2479 1.0 notes/service.py::digest_note
activity feed:
"action": "modified", "path": "1 changed, 0 removed"
"action": "deleted", "path": "0 changed, 1 removed"
```

### Known limits (say them before you are asked)

- BM25 is divided by the **best candidate**, so the top candidate always gets
  1.0, even when the match is weak (see `digest_note` above: it matches only
  "payload"). That is fine for **ordering**, which is all a re-ranker does. It
  is why the final score still has 70 % vector.
- The stemmer is crude (`notes` and `not` both become `not`). It only has to
  give the same root to the question word and the code word.

---

## Step 3: symbol facts (answered from metadata, never by the LLM)

**The problem:** ask a 3B model "is there a function called `slugify`?" and it
may say "yes" because the word looks plausible. Writing "do not invent" in the
prompt makes it rarer, never impossible. So symbol questions are answered by
**code**, from metadata that Part 1 already stores on every chunk: `name`,
`kind`, `path`, `start_line`, `end_line`.

**What counts as a symbol:** the chunks with `kind` = `function`, `method` or
`class`, which `p1/chunk.py` produces with Python's `ast`. Methods are named
`Class.method`. Nested functions (like `handle` inside `run` in `notes/cli.py`)
live inside their parent's chunk and are not symbols of their own: that is a
known limit.

**Questions recognised (regular expressions in `p2/symbols.py`):**

| Pattern | Example | Answer type |
|---|---|---|
| `is there / do we have a <kind> called/named X` | "is there a function called slugify?" | `exists` |
| `does [the <kind>] X exist` | "does JsonStorage.write exist?" | `exists` |
| `where is [the <kind>] X defined` | "where is NotesService defined?" | `exists` |
| `what/which/list/show ... <kinds> ... in/of Y` | "what functions exist in file notes/service.py?", "list the methods of JsonStorage" | `list` |

`X` matches the full name (`JsonStorage.write`) or the short name (`write`).
`Y` is a file (exact path, or path ending in `/Y`) or, if no file matches, a class.
A "function" question also finds methods (people say "function" for both).

### Functions (`p2/symbols.py`)

| Function | Does |
|---|---|
| `load_symbols(store)` | reads **only metadata** from Chroma, keeps function/method/class rows, merges a split chunk (`name#2`) into one symbol. Read fresh on every call, so it can never be stale after the watcher writes. |
| `find(symbols, name)` | exact match on full or short name |
| `similar(symbols, name)` | up to 3 real names that look alike (`difflib`): `slugify` -> `_slugify` |
| `detect(question, symbols)` | tries the patterns; returns `{type, subject, matches, answer}` or `None` |
| `code_words(text)` | names that *look like code*: in backticks, followed by `(`, `snake_case`, `dotted.name`, `camelCase`/`PascalCase`. File names (`storage.py`) are removed first. |
| `question_facts(question, symbols)` | for a normal question: one checked line per code name it mentions ("`save_all` is NOT in the index") |
| `unverified(answer, symbols, vocabulary)` | the guard of Step 5 (see there) |

`POST /facts {question}` shows what Step 3 knows about a question, without the
LLM. It exists to test Step 3 with curl; `/ask` uses the same functions.

### Tests

```
$ curl -X POST localhost:8000/facts -d '{"question": "is there a function called _slugify?"}'
  answer: [exists] Yes. `_slugify` is in the index:
          - `_slugify` (function) in notes/service.py:7-8
$ ... "is there a function called slugify?"
  answer: [exists] No. There is no function named `slugify` in the index. Similar names that do exist: `_slugify`, `test_slugify`.
$ ... "Is there a class named save_all?"
  answer: [exists] No. There is no class named `save_all` in the index. Similar names that do exist: `read_all`, `_save`.
$ ... "does JsonStorage.write exist?"
  answer: [exists] Yes. `JsonStorage.write` is in the index:
          - `JsonStorage.write` (method) in notes/storage.py:29-32
$ ... "where is NotesService defined?"
  answer: [exists] Yes. `NotesService` is in the index:
          - `NotesService` (class) in notes/service.py:11-13
$ ... "what functions exist in file notes/service.py?"
  answer: [list] 8 functions in notes/service.py:
          - `_slugify` (function) in notes/service.py:7-8
          - `NotesService.__init__` (method) in notes/service.py:14-16
          ... add_note, remove_note, list_notes, search, export_async ...
          - `digest_note` (function) in notes/service.py:49-56
$ ... "list the methods of JsonStorage"
  answer: [list] 7 methods in class `JsonStorage`: __init__, _load, _save, read_all, read, write, delete
$ ... "which classes are in storage.py?"
  answer: [list] 1 classes in notes/storage.py:
          - `JsonStorage` (class) in notes/storage.py:7-9
$ ... "how does save_all work with add_note()?"
  answer: None   (not a symbol question: it goes to the LLM, with these facts)
  question_facts: ['`add_note` exists: method `NotesService.add_note` in notes/service.py:18-23.',
                   '`save_all` is NOT in the index. Do not describe it as existing.']
```

(The class line ranges like `NotesService 11-13` are the class *header* chunk:
Part 1 puts each method in its own chunk.)

---

## Step 4: Ollama in docker compose

**What:** a new compose service `ollama` (image `ollama/ollama:0.40.21`,
pinned). The model `qwen2.5:3b` (3 billion parameters, about 1.9 GB) is
pulled **once** with `make model`.

```yaml
ollama:
  image: ollama/ollama:0.40.21
  volumes:
    - ollama_models:/root/.ollama     # the weights: a named Docker volume
  environment:
    OLLAMA_KEEP_ALIVE: 30m            # keep the model in RAM between questions
  # no "ports:" -> not reachable from the host, only from the compose network
```

The `api` service gets `IOC_OLLAMA_URL=http://ollama:11434` and
`IOC_LLM_MODEL=qwen2.5:3b`, and `depends_on: ollama`. Inside the compose
network the service name `ollama` is a hostname.

**Where the weights live:** in the named volume `ollama_models` (under Docker's
data folder, never inside the repo). `.gitignore` also lists `ollama/`,
`.ollama/`, `models/`, `*.gguf`, `*.safetensors`, `*.bin`, `.cache/`, `chroma/`,
`*.sqlite3` so a local copy can never be committed by mistake.

**"Pulled once":** `make model` starts `ollama` and runs
`ollama list | grep -q "^qwen2.5:3b " || ollama pull qwen2.5:3b`: it downloads
only if the model is not in the volume yet. After that, no network is needed.

### `p2/llm.py`

| Function | Does |
|---|---|
| `check_local(url)` | refuses any host that is not `ollama`, `localhost`, `127.0.0.1` or `::1`. A wrong env var can never send code to a remote API. |
| `status()` | `GET /api/tags`: is Ollama up, is the model pulled? Never raises. |
| `chat(system, user)` | `POST /api/chat`, `stream: false`, `temperature: 0` (same question, same answer), `num_ctx: 8192` (prompt + chunks + answer must fit) |
| `LlmUnavailable` | raised when Ollama is down or answers an error; `/ask` turns it into HTTP 503 |

Only `urllib` from the standard library: two JSON calls do not need a package.
`GET /llm` returns `status()`.

### Tests

```
$ curl localhost:8000/llm
{"url":"http://ollama:11434","model":"qwen2.5:3b","reachable":true,"model_pulled":true}

$ curl localhost:8000/status            (Part 1 route, now shows the LLM)
{..., "embed_model":"chromadb/onnx-all-MiniLM-L6-v2","llm_model":"qwen2.5:3b", ...}

$ docker compose port ollama 11434       (empty = not published on the host)
:0

$ docker compose exec api python -c "llm.chat(...)"   (server -> ollama over the compose network)
"Hello, I'm the IoC project, how can I assist you?" (5.2s)

$ docker compose exec api python -c "llm.check_local('https://api.openai.com/v1')"
refused: refusing non-local LLM host 'api.openai.com': everything must run locally

$ make model          (second time: no download, 0.19 s)
$ docker volume ls
local     inception-of-context_chroma_data
local     inception-of-context_ollama_models
$ docker compose exec ollama ollama list
qwen2.5:3b    357c53fb659c    1.9 GB
```

---

## Step 5: `POST /ask {question, k}`, the RAG pipeline

**RAG** = Retrieval-Augmented Generation: *retrieve* the right chunks first,
then let the LLM *generate* an answer that may only use them.

### `ask.ask()` in 5 steps

```
question
   │
   ├─1─ retrieve top k (Step 2) + load_symbols (Step 3)      [under store_lock]
   │
   ├─2─ symbols.detect() ── symbol question? ──yes──> answer from metadata, STOP
   │                                                   answered_by = "symbol-facts"
   ├─3─ prompt = rules + FACTS (question_facts) + numbered chunks + question
   │
   ├─4─ llm.chat()  (qwen2.5:3b, temperature 0)              [lock released]
   │
   └─5─ guard: symbols.unverified(draft) ── any unknown name? ──yes──> refusal
                                            │                         answered_by = "guard"
                                            no ──> the draft           answered_by = "llm"
```

The lock is held only for the Chroma reads, never during the LLM call: the
watcher can keep writing while the model thinks.

### The prompt

System message (`SYSTEM_PROMPT`):

```
You are the Architect, an assistant for ONE codebase.
Answer ONLY from the CONTEXT chunks and the FACTS in the user message.
Rules:
- If the CONTEXT does not contain the answer, reply exactly: "I don't know from the indexed code."
- Only name functions, classes, methods and files that appear in the CONTEXT or the FACTS. Never guess a name. Write every code name in `backticks`.
- The FACTS were checked against the index. They are always true.
- Cite the chunks you used with their number, like [1] or [2].
- Be short: at most 8 sentences.
```

User message (`build_prompt`):

~~~
FACTS (checked against the index):
- `save_all` is NOT in the index. Do not describe it as existing.

CONTEXT:
[1] notes/storage.py:29-32  JsonStorage.write (method)
```
<chunk text>
```

[2] ...

QUESTION: how does save_all work?
~~~

### The guard (why "never invent a symbol" is a guarantee)

The prompt asks nicely; the guard **checks**. `symbols.unverified(draft,
symbols, vocabulary)` takes every code-looking name in the draft and accepts it
only if:

- it is a symbol of the index (`JsonStorage.write`, `_save`), or
- it is a Python built-in or keyword (`len`, `dict`, `None`), or
- every part of it is written somewhere in the indexed code (`json.dump`:
  `json` and `dump` both appear in `storage.py`).

Exception: `Class.something` on a class of the index must be an exact symbol,
so `NotesService.write` is refused even though both words exist.

`vocabulary` = every identifier in every Chroma document. It is built together
with the BM25 table (`Bm25Index.rebuild`), so it follows the watcher the same
way (dirty -> rebuild).

If one name fails, the draft is **thrown away** and `refusal()` returns which
names do not exist and which similar ones do. That includes a wrong name the
user typed: the model may not describe `save_all` as if it existed.

**Why the whole index and not only the k chunks?** The first version checked
only the chunks given to the model. Test: a correct draft "`_save` calls
`json.dump`" was refused because `_save` was not in the top 4. The rule is
"not in the index", so the check is against the index.

### The response

```json
{
  "question": "...", "k": 4, "model": "qwen2.5:3b",
  "answer": "...",
  "answered_by": "llm | symbol-facts | guard | empty-index",
  "facts": ["`save_all` is NOT in the index. ..."],
  "unverified": [],
  "sources": [ {"rank": 1, "score": 0.695, "vector_score": 0.564, "bm25_score": 1.0,
                "vector_rank": 1, "path": "notes/storage.py", "start_line": 29, "end_line": 32,
                "name": "JsonStorage.write", "kind": "method", "id": "...", "text": "..."} ],
  "seconds": 7.86
}
```

`k` is 1 to 10 for `/ask` (20 for `/context`): more chunks would not fit well
in the model's context window and would make a CPU answer slow.
Ollama down -> HTTP 503 with "Start it with: make model".

### Tests (real model)

```
$ curl -X POST localhost:8000/ask -d '{"question": "how are notes saved to disk?", "k": 4}'
  answered_by: llm | seconds: 7.86
  answer: [1] JsonStorage.write method is used to save notes to disk. It first loads existing data,
          updates the specified key with the new note, and then saves the updated data back to disk.
  sources:
    1. 0.695 (vec 0.564, bm25 1.000)  notes/storage.py:29-32  JsonStorage.write
    2. 0.475 (vec 0.540, bm25 0.324)  ioc.config.yml:1-3  lines 1-3
    3. 0.470 (vec 0.515, bm25 0.365)  notes/service.py:30-34  NotesService.list_notes
    4. 0.447 (vec 0.503, bm25 0.317)  tests/test_service.py:19-20  InMemoryStorage.write

$ ... "is there a function called slugify?"
  answered_by: symbol-facts | seconds: 0.06          (no LLM call)
  answer: No. There is no function named `slugify` in the index. Similar names that do exist: `_slugify`, `test_slugify`.

$ ... "how does save_all work?"
  answered_by: llm | seconds: 1.55
  facts: ['`save_all` is NOT in the index. Do not describe it as existing.']
  answer: I don't know from the indexed code.

$ ... "what happens when I run the add command in the CLI?"
  answered_by: llm | seconds: 5.57
  answer: When the "add" command is run, the `add_note` method of the service is called, passing
          the first argument as the title and the rest as the content of the note.

$ ... "how does searching notes work?", k=3  -> "I don't know from the indexed code."
$ ... same question, k=5                     -> correct answer (NotesService.search is rank 4)

$ curl -X POST localhost:8000/ask -d '{"question":"x","k":50}'   -> 422
```

The k=3 vs k=5 case is worth showing in the defense: the model is honest when
the right chunk is not in its context, and `k` is the knob.

Guard test (in a separate test container on a temporary index, with
`llm.chat` replaced by a fake that returns a chosen draft):

```
fake draft : Notes are saved by `JsonStorage.write`, which calls `_save` and `json.dump` [1].
answered_by: llm     (every name is real)

fake draft : Notes are saved by `persist_notes()` which calls `FileWriter.flush` [1].
answered_by: guard   unverified: ['persist_notes', 'FileWriter.flush']
answer     : No safe answer: the model's draft named code that is not in the index.
             - `persist_notes` is not in the index. Similar names that do exist: `list_notes`, `digest_note`, ...
             - `FileWriter.flush` is not in the index.

fake draft : `NotesService.add_note` calls `_slugify` then `NotesService.write` [1].
answered_by: guard   unverified: ['NotesService.write']     (real words, but no such method)

fake draft : `save_all` loops over the notes and calls `JsonStorage.write` for each [1].
answered_by: guard   unverified: ['save_all']
```

### Known limits

- The guard sees only names that **look like code** (backticks, `name(`,
  `snake_case`, `dotted.name`, `camelCase`). A made-up single plain word
  written without backticks ("the `helper`" is caught, "the helper" is not)
  passes. That is why the prompt asks for every code name in backticks.
- The vocabulary includes words from Markdown and comments, so a dotted name
  made only of words that appear somewhere in the repo text passes.
- On CPU an answer takes about 2 to 12 seconds.

---

## Step 6: the dashboard

**What:** one static file, `p2/dashboard.html`, served at `/`. Plain HTML, CSS
and JavaScript: no framework, no CDN, no web font, so it works offline (the
page contains no `http://` or `https://` URL at all). It follows the system
light/dark setting and works at phone width.

**Why it replaces the Part 1 page at `/` without changing Part 1:**
`server.py` registers its `/` route **before** `app.include_router(serve.app.router)`.
FastAPI takes the first route that matches, so the Part 2 dashboard wins. The
Part 1 Overview content (counts, file table, live feed) is the first tab, built
from the same Part 1 routes (`/status`, `/files`, `/events`).

### The four tabs

| Tab | Calls | Shows |
|---|---|---|
| **Overview** | `/status`, `/llm`, `/files`, `/events` (SSE) | header line (chunks, files, target, embed model, LLM ready or not, watch mode), file table (click opens it in Files), live activity feed |
| **Ask & Retrieve** | `POST /context`, `POST /ask` | question box, **k selector** (1-10, default 5), **Retrieve** (chunks only, no LLM), **Ask** (LLM answer). The answer has a badge `llm` / `symbol-facts` / `guard`, the time, the facts given to the model, any name refused. **Ranked sources**: rank, score bar, `vec`, `bm25`, `vrank`, `path:lines` (click opens Files at that line), name, kind; click a source to see its code. Ctrl+Enter = Ask. |
| **ChromaDB Explorer** | `GET /chunks?offset=&limit=` | the collection page by page (25/50/100 rows): id, kind, lines, first line. Click a row: path, name, sha256, full text. |
| **Files** | `GET /files`, `GET /file?path=` | file list with chunk counts; the file with line numbers and a **gutter** that shows chunk boundaries |

### How the gutter is drawn (`openFile()` in the page)

1. `/file` returns the content and every chunk's `start_line` / `end_line`.
2. `owner[line] = chunk index` for every line of every chunk.
3. Each line becomes a table row: line number, gutter cell, code.
4. Gutter cell: a coloured left border that alternates between two colours per
   chunk (so two chunks next to each other are easy to tell apart), and the
   chunk name on its first line, under a thin line that marks the boundary.
   Hover shows the chunk id, kind and range. A line that no chunk owns (a blank
   line between two functions) has an empty gutter.

### Live updates

The page listens to `/events`. On every index change it refreshes the header
and the file table, reloads the open file (so the gutter follows an edit), and
marks the Explorer for reload on its next visit.

### Small helpers in the page

| Function | Does |
|---|---|
| `getJSON(url, body)` | `fetch` GET or POST JSON; turns an HTTP error into an `Error` with the server's `detail` |
| `esc(s)` | escapes `& < > " '`: every value from the index is escaped before it goes into HTML (code can contain `<`) |
| `richText(s)` | escaped text with `` `name` `` turned into `<code>` (for answers) |
| `showTab(name)` | switches tab, keeps it in the URL hash (`/#ask`, `/#files`) |
| `runQuery("ask" or "retrieve")` | calls `/ask` or `/context`, then `showAnswer` / `showSources` |
| `loadChunks()` | one Explorer page |
| `openFile(path, line)` | Files tab: draw the file and its gutter, scroll to `line` |

### Tests

```
$ curl -s localhost:8000/ | grep -o '<title>.*</title>\|data-tab="[a-z]*">[^<]*'
<title>IoC Dashboard</title>
data-tab="overview">Overview
data-tab="ask">Ask &amp; Retrieve
data-tab="explorer">ChromaDB Explorer
data-tab="files">Files

$ curl -s localhost:8000/ | grep -c 'https\?://'      (external URLs: must be 0)
0
```

And a real browser run: headless Chrome, driven through the DevTools protocol,
clicked through the four tabs (Ask with "how are notes saved to disk?", an
Explorer row opened, `notes/storage.py` opened in Files), then the Ask tab at
phone width (390 px). Results: no JavaScript error, no horizontal scrolling on
the phone, and the screenshots showed:

- Ask: answer badge `llm`, the answer naming `JsonStorage._save`, `self.path`,
  `json.dump` (all real, so the guard let it through), 5 ranked sources with
  `vec`, `bm25` and `vrank` (`JsonStorage._save` came up from vector rank 16).
- Files: `notes/storage.py`, 37 lines, 9 chunks, each method with its own band
  and name in the gutter (`module` 1-6, `JsonStorage` 7-9, `JsonStorage.__init__`
  10-11, ...).
- Explorer: "rows 1-42 of 42 · collection "ioc"", row 1 opened with path, name,
  sha256 and text.

---

## Makefile and README

New Makefile targets (all listed by `make help`):

| Target | Does |
|---|---|
| `make up` | stops `page`, runs `make model`, builds and starts `api`: the whole system |
| `make up-p1` | Part 1 alone: stops `api`, starts `page` |
| `make model` | starts `ollama`, pulls `qwen2.5:3b` only if it is not in the volume yet |
| `make ask Q="..." K=5` | `p2/cli.py ask` inside the api container: answer + ranked sources |
| `make context Q="..." K=5` | `p2/cli.py context`: ranked chunks only, no LLM |
| `make local-serve-p2` | the same server without Docker (Ollama on localhost) |

Two small changes to existing Makefile lines: the `make help` pattern now allows
digits (it hid `up-p2`), and the `clean` help text says it also deletes the LLM
weights (`down -v` removes every volume).

`p2/cli.py` only sends one HTTP request to the server and prints the result:
it opens no Chroma client and does not call Ollama.

README: the title, the folder picture (p2 files), the container table (5
services, 2 volumes, "never run page and api together") and a new "Part 2"
section: run commands, dashboard tabs, API table with curl examples, how an
answer is made, settings, running without Docker, what is never committed.

```
$ make ask Q="what does the delete command do?" K=4
answered by: llm  (qwen2.5:3b, 6.55s)

The `delete` command removes a note by its title. It uses the `remove_note` method from the
`NotesService` which in turn calls the `delete` method on the `storage` object.

sources (score = 0.7 x vector + 0.3 x bm25):
  1. 0.621  (vector 0.459, bm25 1.000, vector rank 2)  tests/test_service.py:22-23  InMemoryStorage.delete
  2. 0.576  (vector 0.460, bm25 0.847, vector rank 1)  notes/storage.py:34-37  JsonStorage.delete
  3. 0.480  (vector 0.353, bm25 0.776, vector rank 3)  notes/service.py:25-28  NotesService.remove_note
  4. 0.451  (vector 0.234, bm25 0.956, vector rank 5)  notes/cli.py:11-24  run

$ make context Q="slugify a title" K=3
  1. 0.830  (vector 0.757, bm25 1.000, vector rank 1)  notes/service.py:7-8  _slugify
  2. 0.592  (vector 0.425, bm25 0.982, vector rank 3)  notes/service.py:18-23  NotesService.add_note
  3. 0.576  (vector 0.404, bm25 0.976, vector rank 4)  notes/service.py:25-28  NotesService.remove_note
```

---

## The Docker image: smaller and faster to rebuild

After Part 2 the image was 774 MB, every code edit downloaded the embedding
model again, and 16 old untagged images (771-774 MB each) had piled up from
rebuilds.

**What was wrong (found with `docker history` and `du`):**

| Problem | Cost |
|---|---|
| The model download ran **after** `COPY p1/ p2/`, so any code change invalidated it | 80 MB download on every rebuild |
| The model layer kept the extracted model (88 MB) **and** its `.tar.gz` (80 MB) | 80 MB |
| `kubernetes` is installed by chromadb but only its cluster mode imports it (`chromadb/segment/impl/distributed/`) | 119 MB |
| `pip` stays in the image but never runs there | 12 MB |
| Each rebuild leaves the previous image untagged | about 770 MB of disk per rebuild |

**The new `Dockerfile` has two stages:**

1. `build`: `python -m venv /venv`, `pip install` both requirements files
   (with a BuildKit cache mount, so wheels are not downloaded again when a
   requirements file changes), `pip uninstall -y kubernetes pip`, download the
   model, delete its `.tar.gz`. Chroma only downloads again if the
   *extracted* files are missing, so the archive is not needed.
2. `final`: a clean `python:3.12-slim`, the `ioc` user, then
   `COPY --from=build /venv`, the model folder, and **our code last**.

`LABEL project=inception-of-context` on the final image lets `make build` and
`make up` run `docker image prune -f --filter label=project=inception-of-context`:
old untagged images of **this project only** are deleted after each build,
never another project's.

**Results:**

```
image size              774 MB  ->  566 MB
rebuild after a .py edit           1.9 s  (every layer CACHED except the code COPY)
old untagged images     16 (about 770 MB each) deleted
```

```
$ docker run --rm --network none ioc python -c "...get_embedder().encode(['hello'])..."
chromadb/onnx-all-MiniLM-L6-v2 384 numbers           <- the model loads with no network
kubernetes installed: False | pip installed: False
model files: ['onnx']                                <- no archive
```

All the earlier tests were run again on the new image and gave the same
results: Step 0 bug tests, guard tests, `make search`, `/context`, `/ask`
(symbol facts and LLM), and the live sync (42 -> 43 -> 42 BM25 rows).

**What is left in the 566 MB:** about 120 MB is the Python base image, about
350 MB is the packages (onnxruntime 78 MB, chromadb's Rust core 57 MB, numpy
66 MB, grpc, uvloop, tokenizers, ...), and 88 MB is the model. Going lower would
mean removing packages that chromadb really imports.

The `ollama/ollama` image is 5.1 GB because it ships GPU libraries. There is
no official CPU-only tag, so it is used as is. It is pulled once and is not
rebuilt.

**Defense line:** "Slow things first, code last: a code change only rebuilds
the last layer. Two stages: the final image gets the installed packages and the
model, not the tools that installed them or the archive the model came in."

---

## Getting ready for Part 3: `make up`, write access, user ids

Three changes after checking the subject PDF:

**1. `make up` starts the whole system.** A peer types `make up` and gets
everything: it stops `page`, runs `make model` (pulls qwen2.5:3b only the first
time), builds the image and starts `api` + `ollama`. `make up-p1` still starts
Part 1 alone. `make down` stops everything; the volumes stay. (`up-p2` and
`logs-p2` are gone: `up` and `logs` do their job.)

**2. The server can write in `./target`.** Part 3 applies patches there. Only
the `api` service mounts it read-write; `page`, `index` and `search` keep `:ro`.

**3. The container user owns what it writes.** A file the server creates in
`./target` must belong to you on the host, or you cannot edit or delete it. The
Dockerfile takes `UID`/`GID` build args (`groupadd -o -g $GID`, `useradd -o -u
$UID`) and the Makefile picks them:

| Docker mode | How the Makefile knows | UID/GID | Why |
|---|---|---|---|
| normal (rootful) | default | `id -u` / `id -g` | the container user has your id, so files are yours |
| rootless (this school machine) | `docker info` lists `rootless` | `0` / `0` | in rootless mode container root **is** your host user (no extra rights on the host); any other id inside maps to an unrelated host id |

Found by testing: with uid 4736 inside, the write failed (`Permission denied`)
because rootless Docker mapped it to a different host id; inside the container
your files showed as owner `0`. With 0 inside:

```
-- container writes into target/:
-rw-r--r-- 1 4736 4219 8 Dec 13 17:31 target/zz_write_probe.txt     <- yours on the host
host user can delete it: ok
-- Part 1 still read-only:
touch: cannot touch '/repo/x': Read-only file system
```

The image is now called `ioc` (it holds every part), not `ioc-part1`. The
existing index volume was kept: its owner was changed with one `chown`, no data
was deleted.

Also: the Files tab gutter now shows a `▶` before each chunk name, like the
subject's screenshot.

**A fourth Part 1 fix (`p1/index.py`).** When a file was deleted, the live feed
said `-0 chunks` although its rows really were removed: the removal loop
called `store.delete_path(rel)` but threw away the number it returns. Now it
adds it to `chunks_deleted`. Deleting a file with two functions shows:

```
{"action": "deleted", "path": "0 changed, 1 removed", "written": 0, "deleted": 2}
```

The Step 0 tests still pass on the new code.

---

## Defense questions

- **Why is Part 2 not its own server/container?** One Chroma client per process,
  shared with the watcher. Two servers = two clients on one folder.
- **How does Part 2 get the client?** `import serve` and use `serve.store`.
- **Where does BM25 live?** In memory, in `server.bm25`. It is rebuilt from the
  Chroma documents, so Chroma stays the canonical store.
- **How does BM25 stay fresh?** It listens to the same event feed as the live
  page (`serve.subscribers`), marks itself dirty, and rebuilds on the next query.
- **Why re-rank instead of a hybrid "union" of both lists?** The subject says BM25
  is a re-ranker. It also keeps one source of candidates (Chroma), so a chunk
  can never appear only because it shares a common word.
- **Why can `/file` not read `/etc/passwd`?** `safe_path` resolves the real path
  and refuses anything outside the target.
- **How do you stop the LLM from inventing a function?** Two code steps, not
  prompt wording: (1) symbol questions never reach the LLM, they are answered
  from the Chroma metadata; (2) every answer goes through `symbols.unverified`;
  one unknown name and the draft is refused.
- **Where are the model weights?** In the Docker volume `ollama_models`, not in
  the repo. `.gitignore` blocks weights, caches and Chroma folders anyway.
- **How is the LLM reached?** Over the compose network, `http://ollama:11434`.
  The port is not published on the host. `llm.check_local` refuses any
  non-local host.
- **Why temperature 0?** Same question, same answer: good for a code assistant
  and for a demo.
- **What if Ollama is down?** `/ask` returns 503; `/context`, `/facts` and the
  rest still work (they do not need the LLM).
- **Is qwen2.5:3b within the limit?** Yes: 3 billion parameters, the limit is
  the 3B class.
- **Why is the dashboard one HTML file with no framework?** It must work
  offline (no CDN), and every line can be explained. It only calls the JSON
  routes; all the logic stays in Python.
- **How does the dashboard replace the Part 1 page without changing Part 1?**
  Route order: Part 2's `/` is registered before the Part 1 routes are
  included, and FastAPI uses the first match.
- **Why escape everything in the page?** Indexed code contains `<` and `>`;
  without `esc()` a chunk could break the page or inject HTML.
- **Why does the container run as uid 0 on this machine?** Rootless Docker:
  container root is your own host user, with no extra rights on the host. On
  normal Docker the Makefile uses your own id instead.
- **Why two stages in the Dockerfile?** The final image gets what runs (the
  venv, the model, our code), not what was needed to install it (pip, the
  model archive). Code is copied last, so an edit rebuilds in about 2 s.
- **Can I run `make up` and `make up-p1` together?** No: same port, and two
  processes would each open a Chroma client on the same folder. Each one stops
  the other first.
