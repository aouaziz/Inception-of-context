# Inception-of-Context (IoC): Project Overview

A plain-text replacement for the subject PDF (version 1.1). It covers the idea, every rule, every requirement, and the traps the subject warns about. Read it once end to end before writing code, as the subject itself asks.

---

## 1. What this project is

A System Administration and AI exercise. You build a small **AI-native engineering assistant** that runs entirely on your own machine:

1. It **indexes** a codebase into a local vector database and keeps that index in sync with the disk.
2. It **answers questions** about the codebase using retrieval and a small local language model.
3. It **writes patches** from a plain-text intent, applies them, validates them, and **rolls back** if anything breaks.

The motto from the foreword: most engineers use an AI coding assistant, almost nobody has built one. The point is to prove the whole stack fits on a laptop with no vendor and no token bill.

Core ideas you practice:

- **RAG** (Retrieval-Augmented Generation) applied to source code
- Orchestration of a **local** language model
- **Automated code modification under validation**

---

## 2. The big picture

```
1 INDEX
  codebase -> chunker -> embedder -> vector DB -> watcher
  (target)    (AST /     (all-MiniLM  (ChromaDB    (incremental,
               regex)     -L6-v2,      persistent)  content-hashed)
                          local)

2 ASK
  user question -> retriever -> instruct LLM -> grounded answer
                   (top-k +      (qwen2.5:3b    (snippets + facts,
                    BM25 rerank)  via Ollama)    no hallucination)

3 PATCH
  user intent -> retriever -> coder LLM -> JSON patch
                 (top-k +      (qwen2.5-coder:3b   {summary, files:[
                  symbol facts) via Ollama)         {path, op, content}]}

4 APPLY AND VALIDATE
  sanity checks -> atomic apply -> validate -> silent reindex
  (refuse stubs,    (*.ioc.tmp      (py_compile    (touched files
   shrink, >3        then            or configured  re-embedded)
   files)            os.replace)     command)

  On validation failure: retry up to 3 times with the error log, then ROLLBACK
  (snapshot restored byte for byte).
```

How the parts depend on each other: the index of Part 1 feeds the retrieval of Part 2, and the API of Part 2 carries the patch loop of Part 3. The three parts **must be done in order**.

---

## 3. Hard rules (break these and you lose points or fail)

| Rule | Detail |
|---|---|
| Everything runs **locally** | Any call to a remote LLM service is forbidden and gives a grade of **zero**. |
| **Isolated environment** | A virtual machine or a container. Docker is the easy choice. |
| Repository layout | All config and source files at the repo root, in folders `p1`, `p2`, `p3`, and optionally `bonus`. |
| Language is free | Orchestrator, indexer and frontend can be in any language your peer can read and run. The subject's snippets are Python, but they are examples. |
| LLM runs locally | Through **Ollama** or an equivalent. |
| Model size | Any local model in the **3-billion-parameter class or smaller**. `qwen2.5-coder:3b` (about 1.9 GB) is the suggested sweet spot. |
| Vector DB runs locally | **ChromaDB in `PersistentClient` mode** is the reference for this subject. |
| One model is enough to pass, two often do better | Suggested pair: `qwen2.5:3b` for `/ask`, `qwen2.5-coder:3b` for the patch loop. |
| Never commit heavy files | No downloaded LLM weights, no embedding model archives, no populated ChromaDB directory. Put them in `.gitignore`. A submission that pushes them is **rejected on sight**. |
| README and Makefile | `README.md` at the root explaining how to start the system. A root `Makefile` with entry points to bring it up and tear it down (for example `make up` backed by `docker compose up`). A peer must be able to run it without reading the source. |
| Bonus is conditional | Graded **only if the mandatory part is perfect**, meaning fully complete and working even when the user pushes the system in weird directions. |

---

## 4. The demo application (the "target project")

Your repository ships its own small demo app. Everywhere the subject says "target project" or "target directory", it means this app:

- the indexer points at it,
- the retriever pulls chunks out of it,
- the patch loop writes new code into it.

Guidance from the subject:

- Its language, structure and content are your choice. Its quality is graded only indirectly.
- **Start small.** A few files, one class carrying four or five methods, plus an entry point. Three or four cooperating files are enough.
- Grow it later (second class, cross-file imports, richer validation command) to stress-test your system.
- **Do not** point the system at a big open-source codebase or the Linux kernel. A 3B model has a few thousand tokens of context. A 50,000-line codebase will not retrieve well, will not produce clean patches, and will not validate inside three iterations. Pick something you can read in two minutes.

The subject's screenshots use a "notes" app: `README.md`, `ioc.config.yml`, `main.py`, a `notes/` package (`__init__.py`, `cli.py`, `service.py`, `storage.py`) and `tests/test_service.py`. That is a good size reference.

---

## 5. Part 1: Indexing and synchronization

**Goal:** a vector database that mirrors the target project and stays in sync with the disk.

The indexer walks a target directory, splits each source file into logical blocks, embeds them, and persists everything. Reference layout: a `p1/index.py` script that takes the target path as an argument and produces a persisted ChromaDB collection, plus a watcher that reacts to filesystem events. In this repository the indexer (`p1/index.py`) stays a one-shot command, the watcher lives in `p1/watch.py` (standalone) and in `p1/serve.py` (combined), and the FastAPI server runs the watcher in the **same process** so both share one Chroma client. Part 1 exposes `/`, `/status`, `/files` and `/events` (SSE).

Hard constraints:

- **Chunking follows logical structure**: one chunk per function, class, or configuration block. A fixed-size chunker does **not** pass.
- **Embeddings computed locally** with a lightweight model such as `all-MiniLM-L6-v2`. Downloaded once, then the indexer must work **fully offline**.
- **Reindex is incremental.** Modifying one file touches only that file's chunks. Deleting a file removes its chunks.
- **Skip list:** `node_modules`, `.git`, `dist`, `build`, `venv`, `.venv`, `__pycache__`, hidden directories, binary files.
- The **persisted vector store must never be indexed or watched.** Keep it outside the target or exclude its folder explicitly, otherwise the watcher reacts to its own writes.

Dashboard deliverable (Overview tab, first page):

- indexed chunk count
- target path
- embedding model and LLM model in use
- per-file chunk count
- a **live activity feed** that fires when the watcher picks up a change

No Q&A and no generation yet.

Subject hints and warnings:

- A full reindex on every modification does **not** pass. The watcher must be incremental and **must survive deletions**.
- Hash each chunk to detect real changes.
- On some filesystems (Docker bind mounts on btrfs or overlay), inotify silently drops events. Have a **polling fallback** ready.
- Python's `ast` gives exact line ranges for functions, async functions and classes, decorators included, and catches methods nested in classes, which a regex on `^def` misses. Keep a **regex fallback** for non-Python files and for Python that fails to parse.

---

## 6. Part 2: Architect API and RAG

**Goal:** an HTTP server (FastAPI is the suggested default) that exposes the collection and adds retrieval and retrieval-augmented generation.

- The server lives next to the watcher and shares its ChromaDB collection through a **single client per process**.
- The local model runs through Ollama. An instruct model fits Q&A, a coder model is kept for Part 3. A single model for both is still acceptable.

Suggested HTTP surface (your carving is free, but a peer needs concrete handles to grade you):

| Endpoint | Purpose |
|---|---|
| `GET /status` | Index state |
| `GET /files` | Indexed files |
| `GET /file?path=...` | One file's content with chunk info |
| `GET /chunks` | Chunks, with pagination |
| `POST /context` | Top-k chunks for an intent, with similarity score |
| `POST /ask` | Retrieve, then generate a grounded answer |
| `GET /events` | File events stream over Server-Sent Events |

Dashboard: a new **Ask & Retrieve** tab where the user types an intent, picks **k** (number of chunks), and either runs retrieval alone or hands the result to the model. The answer is shown with the source chunks ranked by similarity.

Truthfulness is what is graded on `/ask`, not cleverness:

- Two question shapes small models get wrong: **"is there a function called X?"** and **"what functions exist in this file?"**. `/ask` must **not invent symbols** that are not in the index.
- Hint from the subject: do not try to fix this inside the prompt. Think about what your index already knows for sure and how to **pre-resolve that knowledge before the model speaks**. There is more than one way to do it.
- Embedding similarity is strong on paraphrased intent and weak on exact identifiers ("where is authenticate used?"). A small in-memory **BM25** index over the Chroma documents (`rank_bm25` is enough) works well as a **re-ranker**. ChromaDB stays the canonical store, BM25 is not a replacement.

---

## 7. Part 3: Generation, application and validation loop

**Goal:** the system writes code. The user types an intent ("add a healthcheck route", "rename foo to bar"). The system produces a patch, checks it, applies it, validates it, and either commits to the result or **rolls back to the exact pre-call state**.

The deliverable is a **loop**, not a list of endpoints. Expose it however you like (one run-everything route, or one per stage), as long as a peer can drive a full iteration from the dashboard's **Patch Loop** tab. The behavior is non-negotiable.

### Patch format

Structured JSON, **never a diff, never free-form text**:

```json
{
  "summary": "add whisper() to main.py",
  "files": [
    { "path": "main.py", "op": "modify", "content": "<complete post-change file>" }
  ]
}
```

- `op` is one of `create`, `modify`, `delete`.
- `content` holds the **complete file after the change**. Per-file replacement keeps apply deterministic.

### Sanity checks (hard refusals, not warnings, before any disk write)

Reject a patch that:

1. leaks retrieval markers into its content,
2. tries to `create` a file that already exists,
3. replaces a non-empty file with `""`, `"None"`, or `"null"`,
4. defines a function whose body is only a stub (`pass`, `...`, `return None` in Python, or the equivalent in your language),
5. would shrink an existing file by more than **60 %**,
6. touches more than **three files** at once.

### Apply, validate, retry, roll back

1. **Snapshot every touched file** before writing.
2. Write each modification to a temporary file named `*.ioc.tmp`. Rename them to their final targets only when **every** temporary is ready (`os.replace` is atomic on the same volume).
3. Run the **validation command**, configured in `ioc.config.yml` at the target project root. Python baseline: `python -m py_compile {files}` on the modified files. Any compile, test or lint command works.
4. If validation fails, feed the **error log back to the model** for another attempt.
5. After **three iterations** without a green validation, give up and **roll back**.
6. On success, touched files are silently re-embedded.

Rollback must restore the project to the **exact state before the loop started**. A partial rollback does **not** pass this part.

Patch Loop tab: shows the intent, k, max attempts, each attempt (generation, sanity check, application, validation) and the final patch as JSON.

---

## 8. Dashboard summary

| Tab | Introduced in | Content |
|---|---|---|
| Overview | Part 1 | Status (chunks, target path, Chroma path, models, Ollama backend), indexed files with per-file chunk bars, live activity feed |
| Files | Part 1 to 2 | File content from disk with chunk boundaries marked in the gutter |
| ChromaDB Explorer | Part 2 | Browse stored chunks |
| Ask & Retrieve | Part 2 | Question box, k selector, Retrieve / Ask LLM, grounded answer, ranked sources |
| Patch Loop | Part 3 | Intent, k, max attempts, Run loop, attempts log, final patch JSON |

The tab names come from the subject's screenshots. Your layout is free as long as a peer can verify each behavior.

---

## 9. Bonus ideas (only if the mandatory part is perfect)

- `POST /reindex` for an on-demand full reindex, useful when the watcher misses an event
- Automatic Git commit of a validated patch, with an LLM-generated commit message from the patch summary
- Docker SDK integration: watch a target service's logs and trigger the patch loop on crash
- Dry-run mode that produces a diff without touching the disk
- Richer dashboard: per-chunk relevance score, visual diff of the proposed patch, live validation status over SSE

---

## 10. Submission checklist

- [ ] Work is on the assigned Git repository (only that code is graded in the defense)
- [ ] Root contains `p1`, `p2`, `p3` (and `bonus` only if mandatory is fully done)
- [ ] `README.md` explains how to start the system
- [ ] `Makefile` with up and down entry points (for example `make up` using `docker compose up`)
- [ ] Runs in a container or VM
- [ ] No remote LLM call anywhere
- [ ] `.gitignore` covers LLM weights, embedding model archives and the ChromaDB data directory
- [ ] Peer can run it without reading the source

---

## 11. Quick risk list (what usually goes wrong)

| Risk | Where it comes from |
|---|---|
| Fixed-size chunking | Part 1 fails outright |
| Full reindex on every change | Part 1 fails outright |
| Watcher indexing its own Chroma writes | Store inside the target without an exclusion |
| Dropped filesystem events in Docker | No polling fallback |
| Model needs internet at startup | Embedding model not cached or baked in |
| `/ask` inventing functions | Relying on the prompt instead of index facts |
| Partial rollback | Not snapshotting every touched file before writing |
| Patch that empties or stubs a file | Missing sanity checks |
| Big target project | Retrieval and patch quality collapse with a 3B model |
| Committed weights or Chroma folder | Missing `.gitignore` entries |

---

## 12. Reference stack at a glance

| Concern | Reference choice |
|---|---|
| Orchestrator, indexer | Python (any language is valid) |
| Chunking | `ast` for Python, regex fallback for the rest |
| Embeddings | `all-MiniLM-L6-v2`, local, offline after first download |
| Vector DB | ChromaDB `PersistentClient` |
| File watching | `watchdog` plus a polling fallback |
| API | FastAPI |
| Re-ranking | `rank_bm25` over Chroma documents |
| LLM runtime | Ollama |
| Instruct model | `qwen2.5:3b` |
| Coder model | `qwen2.5-coder:3b` |
| Apply | `*.ioc.tmp` then `os.replace`, with snapshots |
| Validation | `python -m py_compile {files}` or a command from `ioc.config.yml` |
| Packaging | Docker, `docker compose`, root `Makefile` |
