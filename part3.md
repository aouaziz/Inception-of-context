# Part 3: the patch loop, what was built and why

A log of Part 3, step by step, in the same style as `part2.md`. Each step says
**what** was built, **why**, **which function does what**, and **how it was
tested** (the real commands and outputs). Use it to make the cheat sheet.

Status: all steps done (1 to 7), plus Makefile, README, .gitignore, and a
stronger validation command for the demo (Step 8).

---

## The big picture in 7 lines

1. You type an **intent**: "add a function word_count(text) to notes/service.py".
2. Part 2 **retrieves** the top-k chunks and the **symbol facts** for it.
3. A **local coder model** (qwen2.5-coder:3b in Ollama) writes a **JSON patch**: complete files, never a diff.
4. **Sanity checks** refuse a bad patch **before any write** (6 rules from the subject + 2 of ours).
5. A good patch is **applied atomically** (`.ioc.tmp` then `os.replace`), after a **snapshot**.
6. The **validation command** from `target/ioc.config.yml` runs. Failed: restore, send the error log to the model, try again (3 attempts).
7. In the end: **kept** (and re-indexed at once), or **rolled back** byte for byte to the state before the loop.

Nothing leaves the machine: the coder model runs in the same Ollama container as Part 2's model.

---

## The design in one picture

```
                 one process: uvicorn app:app --app-dir p3
 ┌───────────────────────────────────────────────────────────────────────┐
 │ p1/serve.py   store (THE one Chroma client), store_lock, embedder,    │
 │               watcher thread, reconcile thread, /status /files ...   │
 │ p2/server.py  bm25, /file /chunks /context /facts /ask /llm, dashboard│
 │ p3/app.py     imports both, adds POST /patch                          │
 │                                                                       │
 │ POST /patch ─► loop.run_loop ─► retrieve + facts (Part 2)             │
 │                    │            llm.chat(CODER_MODEL, JSON schema)    │
 │                    │            patch.parse_patch + sanity_check      │
 │                    │   ┌── with store_lock ─────────────────────┐     │
 │                    │   │ apply.snapshot → apply.apply           │     │
 │                    │   │ validate.run                           │     │
 │                    │   │ ok:   index.index (re-embed)  → KEPT   │     │
 │                    │   │ fail: apply.restore → retry with error │     │
 │                    │   └────────────────────────────────────────┘     │
 │                    └── finally: not kept → restore all → ROLLED_BACK  │
 └───────────────────────────────────────────────────────────────────────┘
```

Same rule as Part 2: **one Chroma client per process**. Part 3 is not a new
server: `p3/app.py` imports Part 2's `server` (which imported Part 1's `serve`)
and adds one route. `make up` now starts `app:app` from `p3/`; every Part 1 and
Part 2 route still answers, the dashboard too.

---

## Files

| File | What it does |
|---|---|
| `p3/app.py` | the FastAPI app: `server.app.router` (Parts 1+2) + `POST /patch`; reuses `serve.store`, `serve.store_lock`, `serve.embedder`, `server.bm25`, `server.lifespan` |
| `p3/patch.py` | the patch: `SCHEMA` (for Ollama), `parse_patch()` (shape), `sanity_check()` (refusals), `stub_functions()` (ast), the prompt `HEADERS` and `MARKERS` |
| `p3/apply.py` | `snapshot()`, `apply()` (tmp + `os.replace`), `restore()` (exact), `Snapshot.add()` |
| `p3/validate.py` | `load_command()` (ioc.config.yml), `build_argv()`, `run()` (subprocess, no shell, timeout) |
| `p3/loop.py` | `run_loop()` (the lock + the loop), `files_to_show()`, `read_files()`, `build_prompt()`, `SYSTEM_PROMPT` |
| `p3/cli.py` | `make patch I="..."`: one POST, readable output |
| `p3/test_loop.py` | `make test-p3`: 6 test groups with a fake model, on a temp copy |
| `p3/requirements.txt` | PyYAML (to read `ioc.config.yml`) |

Changed outside `p3/` (only what Part 3 needs):

| File | Change |
|---|---|
| `p2/llm.py` | `CODER_MODEL` (env `IOC_CODER_MODEL`, default `qwen2.5-coder:3b`); `chat()` takes `model=` and `json_schema=` (Ollama's `format`); `status()` also reports `coder_model_pulled`. `check_local` untouched. |
| `p2/dashboard.html` | the **Patch Loop** tab; the header shows both models |
| `p2/cli.py` | the "start it with" hint said `make up-p2` (a target that no longer exists): now `make up` |
| `Dockerfile` | installs `p3/requirements.txt`, copies `p3/` |
| `docker-compose.yml` | `api` runs `app:app --app-dir p3`, `PYTHONPATH=/app/p1:/app/p2`, `IOC_CODER_MODEL` |
| `Makefile` | `make model` pulls both models; `patch`, `test-p3`, `local-serve-p3`; `N ?= 3` |
| `.gitignore` | `*.ioc.tmp` |
| `.dockerignore` | `p3/part3.md` |
| `target/ioc.config.yml` | `validate_command` is now a list: py_compile, then the demo's unit tests (Step 8) |

No Part 1 file was changed for Part 3.

---

## Step 1: the coder model in the existing Ollama

**What:** `qwen2.5-coder:3b` next to `qwen2.5:3b`, in the same `ollama`
service and the same `ollama_models` volume. `make model` (called by `make up`)
pulls each one only if `ollama list` does not have it yet:

```make
model:
	$(COMPOSE) up -d ollama
	$(COMPOSE) exec ollama sh -c 'ollama list | grep -q "^$(LLM_MODEL) " || ollama pull $(LLM_MODEL)'
	$(COMPOSE) exec ollama sh -c 'ollama list | grep -q "^$(CODER_MODEL) " || ollama pull $(CODER_MODEL)'
```

**Why a second model:** the subject suggests a coder model for patches. It is
the same size class (3B), trained on code: better at writing complete files.

**`p2/llm.py`, two small additions:**

- `chat(system, user, model=None, json_schema=None)`: `model` defaults to the
  Part 2 model, so `/ask` is unchanged. `json_schema` becomes Ollama's
  `"format"`: the model can only produce JSON of that shape (Ollama's JSON
  output mode).
- `status()` reports both models.

Still only `urllib` to `http://ollama:11434`, still through `check_local`.

**Tests:**

```
$ curl localhost:8000/llm
{"url":"http://ollama:11434","model":"qwen2.5:3b","coder_model":"qwen2.5-coder:3b",
 "reachable":true,"model_pulled":true,"coder_model_pulled":true}

$ docker compose exec ollama ollama list
NAME                ID              SIZE      MODIFIED
qwen2.5-coder:3b    f72c60cabf62    1.9 GB    31 seconds ago
qwen2.5:3b          357c53fb659c    1.9 GB    41 minutes ago
```

JSON mode, through our own `llm.chat`:

```
coder JSON mode: {"summary": "Add a new function `hello()` to the codebase."} (4.1s)
parses: {'summary': 'Add a new function `hello()` to the codebase.'}
```

---

## Step 2: the patch format and the sanity checks (`p3/patch.py`)

**The format (JSON only):**

```json
{"summary": "add word_count()",
 "files": [{"path": "notes/service.py", "op": "modify", "content": "<the complete file after the change>"}]}
```

`content` is the **complete file**: applying a patch is "replace the file",
nothing to merge. That is why a 3B model can do it at all (diffs with line
numbers are much harder for small models), and why "shrinks by 60 %" and
"empties a file" can be detected.

**Two gates, both before any disk write:**

1. `parse_patch(text) -> Patch` checks the **shape**: valid JSON, an object,
   `summary` a non-empty string, `files` a non-empty list, each item with a
   `path`, an `op` in `create|modify|delete`, a string `content`. Anything else
   raises `PatchError`, and the attempt fails. `SCHEMA` is the same shape, given
   to Ollama: it helps the model, but we never trust it, we check again.
2. `sanity_check(patch, target_dir) -> list[str]` returns **every reason to
   refuse**. An empty list means "safe to apply".

| # | Refuses | How |
|---|---|---|
| 1 | retrieval markers in the content | `MARKERS`: our prompt's headers (`INTENT:`, `CONTEXT:`, `CURRENT FILES:`, ...), a chunk header `[1] path:1-9`, a file frame `=== FILE: ... ===`. The prompt (`loop.build_prompt`) is built from the **same constants**, so the check can never drift from the prompt. |
| 2 | `create` on a file that exists | `os.path.exists` |
| 3 | a non-empty file replaced by `""`, `None`, `null` | `content.strip() in EMPTY_CONTENTS`, only if the old file had text |
| 4 | a function whose body is only `pass`, `...`, `return`, `return None` | `stub_functions()` walks the `ast`; a docstring alone does not count as a body either. Only **new** stubs are refused (`new - old`), so an existing stub in the project does not block every patch to that file. |
| 5 | a file shrunk by more than 60 % | bytes after < 40 % of bytes before |
| 6 | more than 3 files | `len(patch.files) > MAX_FILES` |
| + | a path outside the target | Part 2's `explore.safe_path` (realpath confinement) |
| + | `.py` content that does not parse | `ast.parse`; the reason quotes the bad line |
| + | `modify`/`delete` on a missing file, the same path twice | plain checks |

**Tests** (hand-made patches against the real demo, nothing written):

```
good patch         -> OK, safe to apply
1 marker leak      -> REFUSED: notes/service.py (modify): leaks a prompt marker: 'CONTEXT:'
2 create existing  -> REFUSED: main.py (create): create a file that already exists
3 empty replace    -> REFUSED: notes/storage.py (modify): replaces a non-empty file with 'null'
4 stub body        -> REFUSED: notes/service.py (modify): function healthcheck() has only a stub body (pass, ..., return None)
5 shrink > 60%     -> REFUSED: notes/service.py (modify): shrinks the file by 96 % (at most 60%)
6 four files       -> REFUSED: touches 4 files (at most 3)
+ outside target   -> REFUSED: ../../etc/passwd (modify): path is outside the target project
+ does not parse   -> REFUSED: notes/service.py (modify): Python cannot parse it (line 62: invalid syntax)

parse_patch('not json at all') -> PatchError: not valid JSON (Expecting value: line 1 column 1 (char 0))
parse_patch('{"summary": "x"}') -> PatchError: "files" must be a non-empty list
parse_patch('{"summary": "x", "files": [{"path": "a.p') -> PatchError: files[1].op must be one of create, modify, delete
```

A first version only looked for markers **at the start of a line**; the test
put `# CONTEXT:` in a comment and it passed. Now a marker anywhere is refused.
They are exact uppercase phrases (`CONTEXT:`, `[1] notes/x.py:7-8`) that real
code does not contain.

---

## Step 3: snapshot, atomic apply, exact restore (`p3/apply.py`)

**`snapshot(target_dir, rels) -> Snapshot`**: for each path, BEFORE any write:
its bytes, its mode and its access/modify times (`Saved`), or `data=None` for
"did not exist". It also lists the folders a `create` will make
(`new_dirs`), so undo can remove them.

**`apply(patch, target_dir)`**, two phases:

1. **prepare**: write each new content to `<file>.ioc.tmp` (and copy the old
   file's mode onto it). Nothing the project can see has changed yet.
2. **commit**: only when every tmp is ready, `os.replace(tmp, file)` for each,
   then `os.remove` for the deletes.

`os.replace` is atomic on one filesystem: a reader sees the old file or the new
one, never half of one. A `finally` deletes every `.ioc.tmp` that is still
there, whatever happened. Part 1's scanner already skips `*.ioc.tmp`
(`scan.TEMP_SUFFIX`): the watcher never indexes a tmp.

**`restore(snapshot, target_dir)`**: every saved file goes back with the same
tmp + `os.replace` swap, the same mode, and **the same times** (`os.utime`).
Files that did not exist are removed; empty folders a create made are removed.

**Why restore the times too?** Part 1's manifest decides "unchanged" from size
+ mtime. Same bytes and same mtime: the watcher sees nothing to do after a
rollback, and nothing is re-embedded.

**`Snapshot.add(other)`** merges two snapshots and keeps the **oldest** state
of each file: the loop keeps one "before the loop" snapshot that grows with
each attempt (attempt 2 may touch a file attempt 1 did not).

**Test** (on a temp copy: modify + create in a new folder + delete):

```
snapshot: {'notes/service.py': '1576 bytes', 'notes/extra/health.py': 'did not exist', 'README.md': '244 bytes'} new dirs: ['notes/extra']
after apply: changed ['notes/service.py'] | new ['notes/extra/health.py'] | gone ['README.md']
validate: {'ok': True, 'command': 'python -m py_compile notes/service.py notes/extra/health.py', 'returncode': 0, ...}
any __pycache__ or .ioc.tmp in target? []
after restore: identical to before (bytes AND mtime): True | notes/extra exists: False
```

---

## Step 4: the validation command (`p3/validate.py`)

`target/ioc.config.yml`:

```yaml
index:
  validate_command: "python -m py_compile {files}"
```

- `load_commands()` reads `index.validate_command` with `yaml.safe_load`:
  one string, or a list of strings (Step 8). Missing file, bad YAML or missing
  key: the default, the same py_compile line.
- `run()` runs the commands in order and stops at the first failure (what
  `a && b` does in a shell, without a shell). `run_one()` runs one command.
- `build_argv(command, files)`: `shlex.split` cuts the string **once**, then
  `{files}` becomes the touched `.py` files, each one **its own argument**. No
  `.py` file in the patch (only a README change): nothing to compile, ok.
- `run(target_dir, files)`: `subprocess.run(argv, cwd=target_dir,
  capture_output=True, text=True, timeout=60, stdin=DEVNULL)`.
  - **argument list, no shell**: a file name like `x.py; rm -rf /` is just a
    strange file name, never a command:
    `['python', '-m', 'py_compile', 'a b.py', 'x.py; rm -rf /']`
  - **timeout**: a hanging test cannot block the loop forever (exit -1, "timed out").
  - **captured output**: stdout + stderr, the last 4000 characters, become
    the error log the model sees on the next attempt.
  - `PYTHONPYCACHEPREFIX` points to a temp folder: py_compile would otherwise
    write `__pycache__/*.pyc` into the target, and the tree after a rollback
    would not be the tree before.

---

## Step 5: the loop (`p3/loop.py`)

### `run_loop()` step by step

0. `RUN_LOCK.acquire(blocking=False)`: one loop at a time. Busy:
   `LoopBusy` (409 in the API). Released in a `finally`.
1. **Context, once** (under `store_lock`, reads only): `symbols.load_symbols`,
   `retrieve.retrieve(intent, k)` (Part 2: vectors + BM25), the indexed paths.
   Then `question_facts(intent)` and the **full text** of the files the model
   may modify (`files_to_show`).
2. **Generate** (NOT under the lock: `/context` and `/ask` keep working while
   the model thinks): `llm.chat(SYSTEM_PROMPT, build_prompt(...),
   model=CODER_MODEL, json_schema=patch.SCHEMA)`.
3. **Parse + sanity check.** A failure is a failed attempt: the reason becomes
   the error for the next prompt. Nothing was written.
4. **Apply + validate**, under `store_lock`: `snapshot` → add it to
   `before_loop` (BEFORE the first write, so a crash can undo it) → `apply` →
   `validate.run`.
   - ok: `index.index(...)` re-embeds the touched files now → **kept**, then
     `bm25.mark_dirty()`.
   - failed: `restore(snap)`; the validation output is the error for the next
     prompt.
5. `finally`: **not kept** (3 failures, or an exception on its way up):
   `restore(before_loop)` under `store_lock`. Exact state before the loop.

### Why hold `store_lock` from the first write to the end of the attempt

The watcher (Part 1) re-indexes when a file changes, under the same lock. While
the loop holds it, the watcher waits. When it gets the lock, the files are
either **kept and already indexed** (manifest up to date: nothing to do), or
**restored with the same size and mtime** (manifest says unchanged: nothing to
do). So the index **never** contains an attempt that was undone, and a kept
patch is indexed once, silently: no duplicate work, no feed line.

### "Part 1's per-file update functions"

Part 1 has no separate "update one file" function: the per-file work lives
inside `index.index()`. It is incremental twice: a file whose size + mtime did
not change is skipped (manifest), and in a changed file only the chunks whose
sha256 changed are embedded. So calling `index.index()` after a patch
re-embeds **exactly the touched files**, with Part 1's own code, unchanged.
The real modify run below shows `indexed: 1, unchanged: 7`.

### The prompt (`build_prompt`)

```
INTENT:
add a function word_count(text) to notes/service.py that returns the number of words in text

FACTS (checked against the index):            <- Part 2's question_facts, only if the intent names code
- `word_count` is NOT in the index. Do not describe it as existing.

CONTEXT:                                       <- the top-k chunks (Part 2 retrieve), no ``` fences
[1] tests/test_service.py:30-33  TestNotesService.test_add_and_list
    def test_add_and_list(self):
        self.service.add_note("Hello", "world")
        ...
=== END FILE ===

CURRENT FILES:                                 <- the COMPLETE text of the files it may modify
=== FILE: notes/service.py ===
"""Business logic for the notes app."""
...
=== END FILE ===

PREVIOUS PATCH:                                <- on a retry only
{"summary": ..., "files": [...]}

WHY THE PREVIOUS PATCH FAILED:
Validation failed (python -m py_compile notes/service.py, exit 1):
  File "notes/service.py", line 60
SyntaxError: 'return' outside function
Fix this and answer with the corrected JSON patch.
```

`files_to_show`: if the intent names indexed files, only those (short, focused
prompt); otherwise the files of the best chunks, by rank. At most 3 (a patch
cannot touch more).

The system prompt says: JSON only, `content` is the complete raw file (no
fences), for `modify` copy every other line exactly, real code (no stubs), only
names that exist or that the patch defines, never copy the section headers.

### What the real model taught us (3 runs, kept for honesty)

| Run | What happened | Fix |
|---|---|---|
| 1 | kept, but the model also dropped the module docstring, moved `digest_note` into the class and changed `f"{n['title']}"` to `f"{n["title"]}"` (valid in Python 3.12, so py_compile passed) | restored the file from a backup; stricter prompt ("every other line stays EXACTLY as it is"); show only the named file |
| 2 | 3 x refused: the content started with ```` ```python ```` | the chunks were in ``` fences in our prompt and the model copied them: chunks now use the same `=== END FILE ===` frame, the rule "no fences" was added, and the parse error now **quotes the bad line** so the retry knows what to fix |
| 3 | attempt 1 refused (fence), attempt 2 **kept**: the error log worked | (still drops the docstring and rewrites the quotes) |

A side experiment (same prompt, 3 output modes) showed the mode does not
matter: JSON schema and plain `"json"` both lost the same 5 lines, free text
produced broken JSON. That is the limit of a 3B model copying a whole file
inside a JSON string. The loop is still safe: what the model breaks, the
checks and the validation catch; what they do not catch (a lost docstring) is
a quality limit, see "Known limits".

---

## Step 6: `POST /patch`, `make patch`

```
POST /patch {"intent": "...", "k": 5, "max_attempts": 3}
  k 1-10, max_attempts 1-5 (default IOC_PATCH_ATTEMPTS = 3)
  200 {status: kept | rolled_back, attempts: [...], final_patch, reindex, files_shown, sources, seconds}
  409 a loop is already running
  422 bad body (empty intent, k = 0, max_attempts = 9)
  503 Ollama down (the files were rolled back first)
```

Each attempt: `generation` (seconds, chars), `patch` (when it parsed), `sanity`
(ok + refusals), `apply` (files, `restored`), `validation` (command, exit code,
seconds, output), `error` (what the next prompt is told), `raw` (only when it
was not valid JSON). `final_patch` is the last patch that parsed: on disk if
`kept`, not on disk if `rolled_back`.

The route is a plain `def` (not `async`): FastAPI runs it in a worker thread,
so the server keeps answering `/status`, `/events`, `/context` during the
minute the model needs.

### Real run: a create intent, kept, and the index has the new chunk

```
$ make patch I="create a new file notes/stats.py with a function word_count(text) that returns the number of words in text"
files shown to the model: notes/service.py, notes/cli.py

attempt 1  (14.6 s)
  patch:      Create a new file notes/stats.py with a function word_count(text) that returns the number of words in text
              create notes/stats.py
  sanity:     ok
  validation: ok  (python -m py_compile notes/stats.py)

status: KEPT  (14.9 s)
re-indexed: 1 file(s), 1 chunk(s) embedded, 0 removed

$ cat target/notes/stats.py
def word_count(text):
    return len(text.split())

$ curl -s "localhost:8000/file?path=notes/stats.py"      (chunks)
  {'id': 'notes/stats.py::word_count', 'name': 'word_count', 'kind': 'function', 'start_line': 1, 'end_line': 2}

$ curl /status
{..., "files":9, "chunks":43}                            (was 8 files, 42 chunks)

$ make context Q="count the words in a text" K=2
  1. 0.805  (vector 0.722, bm25 1.000, vector rank 1)  notes/stats.py:1-2  word_count
  2. 0.202  (vector 0.289, bm25 0.000, vector rank 2)  notes/service.py:36-38  NotesService.search
```

### Real run: a modify intent, retried with the error log, kept on attempt 2

```
kept ['notes/service.py'] 117.0 s  reindex: indexed 1, unchanged 7, chunks_written 6
attempt 1  58.4 s  sanity REFUSED: notes/service.py (modify): Python cannot parse it (line 1: invalid syntax: '```python')
attempt 2  58.2 s  sanity ok, applied, validation ok (python -m py_compile notes/service.py)
```

(6 chunks written, not 1: the model also rewrote the f-string quotes in 3
methods, and changed lines move the chunks after them. The file was restored
from a backup after the test.)

### Input checks

```
$ curl -X POST /patch -d '{"intent":"x","max_attempts":9}'   -> HTTP 422
$ curl -X POST /patch -d '{"intent":""}'                     -> HTTP 422
$ curl -X POST /patch -d '{"intent":"x","k":0}'              -> HTTP 422
```

---

## Step 7: the Patch Loop tab

Fifth tab of the dashboard (`p2/dashboard.html`, still one offline file):

- intent box, **k** (1-10), **max attempts** (1-5), **Run loop**; a seconds
  counter while the model works (Ctrl+Enter also runs it)
- **Attempts**: a badge `kept` (green) or `rolled_back` (red), the model, how
  many attempts, the files shown to the model, the re-index counts; then one
  card per attempt: patch summary and files (click a path to open it in
  Files), sanity passed or the refusals, "applied atomically ... → restored",
  validation passed/failed with the command and its output
- **Final patch (JSON)**: `JSON.stringify(final_patch, null, 2)`, with a note
  "applied, validated, kept" or "NOT applied: every file is back..."
- after a kept patch: the header counts, the Explorer and the open file reload
  (the re-index is silent, so the SSE feed does not tell them)

Everything from the server is shown through `esc()` or `textContent`.

**Tests** (headless Chrome over CDP, rendering the real result of run 3):

```
header: 42 chunks · 8 files · ... · llm qwen2.5:3b ready, qwen2.5-coder:3b ready · watch auto
active tab: Patch Loop
XSS check (a <img onerror> in the summary is shown as text): True
page wider than viewport at 390px: False
console errors: none
```

---

## The tests with a fake model (`make test-p3`)

`p3/test_loop.py` replaces `llm.chat` with a function that returns a chosen
draft (like the Part 2 guard tests). It works on a **temporary copy** of
`target/` with its **own temporary Chroma folder**: one client in that process,
the real index and files are never touched, Ollama is not needed. It runs in
the one-shot `index` container, where `target/` is even mounted read-only.

`make test-p3`, real output:

```
== 1. a good patch is kept, and the index gets the new chunk
   status=kept  sanity={'ok': True, 'refusals': []}  validation='python -m py_compile notes/service.py && python -m unittest discover -s tests' ok=True
   reindex: indexed=1 written=1
   [PASS] status is kept
   [PASS] the file on disk has word_count
   [PASS] the index has notes/service.py::word_count
   [PASS] only the new chunk was embedded
   [PASS] BM25 marked dirty

== 2. attempt 1 fails validation, attempt 2 gets the error log and is kept
   attempt 1: validation ok=False  ["SyntaxError: 'return' outside function"]
   attempt 2: validation ok=True  ['OK']
   [PASS] kept on attempt 2
   [PASS] prompt 2 has the previous patch
   [PASS] prompt 2 has the error log
   [PASS] back to the original tree

== 3. sanity checks: each bad draft is refused before any write
   1 leaks a prompt marker    -> rolled_back: notes/service.py (modify): leaks a prompt marker: 'CONTEXT:'
   2 creates an existing file -> rolled_back: main.py (create): create a file that already exists
   3 empties a file           -> rolled_back: README.md (modify): replaces a non-empty file with 'None'
   4 stub body                -> rolled_back: notes/service.py (modify): function healthcheck() has only a stub body (pass, ..., return None)
   5 shrinks > 60 %           -> rolled_back: notes/service.py (modify): shrinks the file by 98 % (at most 60%)
   6 touches 4 files          -> rolled_back: touches 4 files (at most 3)
   + invalid JSON             -> rolled_back: Your answer is not a valid patch: not valid JSON (Expecting value: line 1 column 28 (char 27))
   + outside target           -> rolled_back: ../../etc/passwd (modify): path is outside the target project
   + does not parse           -> rolled_back: notes/service.py (modify): Python cannot parse it (line 58: invalid syntax: 'def broken(:')
   [PASS] (one line per case: refused, nothing applied)
   [PASS] the tree did not change

== 4. validation fails 3 times -> rolled back, byte for byte
   sha256 before:
     b19c957cd41c36e1  README.md
     be8162d59fc9c63a  ioc.config.yml
     9baf2f472d4f3fbd  main.py
     ad5fc3684eaae141  notes/__init__.py
     15b8d9201c0909ce  notes/cli.py
     ab357eab50a92a05  notes/service.py
     8e9e1f757db489f7  notes/storage.py
     51e289206b7d3f8e  tests/test_service.py
   attempt 1: applied ['notes/service.py', 'notes/health.py', 'README.md'], validation exit 1: SyntaxError: 'return' outside function, restored=True
   attempt 2: applied ['notes/service.py', 'notes/health.py', 'README.md'], validation exit 1: SyntaxError: 'return' outside function, restored=True
   attempt 3: applied ['notes/service.py', 'notes/health.py', 'README.md'], validation exit 1: SyntaxError: 'return' outside function, restored=True
   sha256 after:
     b19c957cd41c36e1  README.md  same
     be8162d59fc9c63a  ioc.config.yml  same
     9baf2f472d4f3fbd  main.py  same
     ad5fc3684eaae141  notes/__init__.py  same
     15b8d9201c0909ce  notes/cli.py  same
     ab357eab50a92a05  notes/service.py  same
     8e9e1f757db489f7  notes/storage.py  same
     51e289206b7d3f8e  tests/test_service.py  same
   [PASS] status is rolled_back after 3 attempts
   [PASS] every sha256 identical, same file list
   [PASS] created notes/health.py removed, README.md restored
   [PASS] no .ioc.tmp left
   [PASS] index unchanged (the broken code was never indexed)

== 5. crash between two os.replace calls -> still rolled back
   os.replace calls: ['notes/service.py', 'notes/storage.py'] -> injected crash between two os.replace calls
   [PASS] the crash reached the caller
   [PASS] every sha256 identical (service.py was swapped in, then restored)
   [PASS] no .ioc.tmp left
   [PASS] the run lock was released

== 6. only one loop at a time
   second loop while the first runs -> LoopBusy: a patch loop is already running
   [PASS] the second loop is refused
   [PASS] the lock is free again after the first loop

== 7. compiles, but breaks a unit test (validate_command is a list) -> rolled back
   validation: python -m py_compile notes/service.py && python -m unittest discover -s tests  (exit 1)
     $ python -m py_compile notes/service.py
     $ python -m unittest discover -s tests
     FAIL: test_slugify (test_service.TestNotesService.test_slugify)
     AssertionError: 'hello-world-' != 'hello-world'
     Ran 4 tests in 0.000s
     FAILED (failures=1)
   [PASS] py_compile passed, then the unit tests failed
   [PASS] rolled back, every sha256 identical

ALL PASSED
```

How the hard cases are made:

- **Validation failure** (test 4): `def word_count(text):\n    words = ...\nreturn len(words)`.
  `ast.parse` accepts it (the sanity check passes), but `py_compile` refuses
  it: `'return' outside function` is found by the compiler, not the parser. A
  realistic indentation mistake. The same patch also creates
  `notes/health.py` and deletes `README.md`, so the rollback has to undo all
  three kinds of change.
- **Crash** (test 5): `os.replace` is swapped for a function that raises on
  its 2nd call. The 1st file is already replaced, the 2nd is not: the worst
  moment. `apply`'s `finally` removes the tmp, the loop's `finally` restores.
- **One loop at a time** (test 6): the fake model of loop 1 waits on an
  `Event`; loop 2 starts meanwhile and gets `LoopBusy`.
- **Compiles but wrong** (test 7): `_slugify` loses its `.strip("-")`.
  `py_compile` is happy; `test_slugify` is not.

---

## Step 8: a stronger validation command for the demo

**Why:** the real runs showed that py_compile alone keeps any patch that
compiles. So the demo's `target/ioc.config.yml` now runs its unit tests too:

```yaml
index:
  # Run in order by the Part 3 patch loop; the first failure stops.
  validate_command:
    - "python -m py_compile {files}"
    - "python -m unittest discover -s tests"
```

`validate.py` accepts a string (the subject's form, still the default) or a
list. The tests use an in-memory storage: they write no file, so the rollback
stays exact (checked: same file list before and after a run).

**On the real target** (`validate.run('/repo', ['notes/service.py'])`):

```
True | python -m py_compile notes/service.py && python -m unittest discover -s tests
$ python -m py_compile notes/service.py
(no output)

$ python -m unittest discover -s tests
[Hello] world
....
Ran 4 tests in 0.000s
OK
```

**What it catches, honestly:** a patch that breaks `add_note`, `remove_note`,
`list_notes`, `search` or `_slugify` (test 7). It does **not** catch what the
model actually did in the real runs (lost docstring, `'` to `"` in f-strings,
`digest_note` moved into the class): no demo test covers them. More tests in
the demo would catch more; the loop needs no change for that.

`target/notes/stats.py` (from the real create run) was deleted afterwards: the
demo is back to its 8 files, 42 chunks.

---

## Known limits (say them before you are asked)

- **A 3B model copies a whole file imperfectly.** In our runs it dropped the
  module docstring and rewrote `'` to `"` inside f-strings. Both compile, so
  `py_compile` keeps them, and the demo's unit tests (Step 8) do not test
  them either; the subject's six refusals do not cover "lost a docstring".
  A create is clean (nothing to copy): see the stats.py run.
- **Slow on CPU:** about 15 s for a small create, about 60 s per attempt for a
  modify of a 60-line file. Three failed attempts: about 3 minutes.
- **Validation is per patch, not per project:** `{files}` is the touched `.py`
  files only.
- **The index lock is held during validation:** a slow validation command
  (60 s max) delays `/context` and the watcher for that time. That is the price
  of "the index never sees an undone attempt".
- **Rollback covers the files the patch touched.** A validation command that
  writes elsewhere in the target (a test that creates a cache file) is not
  undone; py_compile writes nothing (`PYTHONPYCACHEPREFIX`).

---

## Defense questions

- **Why is Part 3 not its own server?** One Chroma client per process, shared
  with the watcher. `p3/app.py` imports Part 2's `server` (which imports
  Part 1's `serve`) and adds one route.
- **Where does the coder model run?** In the same `ollama` container, weights in
  the `ollama_models` volume, reached only through `llm.chat` → `check_local`.
- **Why JSON and complete files, not a diff?** The subject asks for it, and a
  small model gets line numbers wrong; a complete file is easy to check
  (parse, shrink, stubs) and to apply (one `os.replace`).
- **What does Ollama's JSON mode guarantee?** That the answer has the schema's
  shape, nothing about its content. `parse_patch` checks the shape again anyway.
- **Why refuse before writing instead of writing and validating?** A refused
  patch costs nothing: no write, no restore, no watcher event.
- **How is the apply atomic?** All contents go to `.ioc.tmp` files first;
  only when all exist, `os.replace` (atomic on one filesystem) swaps them in.
  A crash in the middle: `finally` removes the tmps and the loop restores.
- **How do you prove the rollback is exact?** `make test-p3`, test 4: sha256 of
  every file before and after three failed attempts, same list, same hashes;
  the created file is gone, the deleted file is back.
- **Why save the mtime?** Part 1's manifest uses size + mtime: with the same
  mtime back, the indexer sees no change after a rollback.
- **Can the watcher index a failed attempt?** No: the loop holds `store_lock`
  from the first write until the files are kept and indexed, or restored. The
  watcher waits for the lock, then finds nothing to do.
- **Why not hold the lock during the LLM call?** It takes up to a minute;
  `/context`, `/ask` and the watcher would freeze. Generating writes nothing.
- **Why `subprocess` with a list and no shell?** A file name can never become a
  command; `shlex.split` cuts the config string once.
- **What if the validation hangs?** 60 s timeout, counted as a failure.
- **How do you run two validation commands without a shell?** A YAML list:
  each command is its own `subprocess.run`, in order, the first failure stops.
- **What if two people click Run loop?** `RUN_LOCK.acquire(blocking=False)`:
  the second gets 409.
- **What if Ollama dies in the middle?** `LlmUnavailable` goes up, the
  `finally` restores, the API answers 503.
- **How does the model learn from its mistake?** The next prompt has
  `PREVIOUS PATCH:` and `WHY THE PREVIOUS PATCH FAILED:` with the refusal
  reasons or the validation output (it quotes the bad line).
- **Why is the marker check reliable?** The prompt is built from the same
  `HEADERS` constants the check looks for.
- **How is the index updated after a kept patch?** Part 1's `index.index()`,
  incremental by file (size + mtime) and by chunk (sha256): only the touched
  files are read, only their changed chunks are embedded. Then
  `bm25.mark_dirty()`.
