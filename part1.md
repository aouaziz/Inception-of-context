# Part 1: Indexing and Synchronization, Step by Step

A working guide for finishing Part 1 of Inception-of-Context. It tells you **what to build, in which order, what to think about, and how to check each step** before moving on. It deliberately does not hand you the code.

**Rule of this guide:** do not start a step until the check of the previous step passes. Complexity gets layered on only after the simple version is proven.

---

## 0. What "done" means for Part 1

By the end you have:

- an indexer (`p1/index.py` or equivalent) that takes the target path as an argument and builds a persisted ChromaDB collection,
- a **watch mode** that keeps the collection in sync (create, modify, delete, move),
- **logical chunking** (never fixed-size),
- **incremental** updates (a one-file edit touches only that file's chunks),
- a **polling fallback** for filesystems that drop events,
- an **Overview** page showing chunk count, target path, models, per-file chunk counts and a live activity feed,
- everything working **offline** after the embedding model has been downloaded once.

---

## 1. Decisions already made

| Step | Choice |
|---|---|
| Scan | `os.walk(topdown=True, followlinks=False)` with in-place pruning of `dirnames` |
| Chunk | Python `ast`, with fallbacks for non-Python files and parse errors |
| Identity | Chunk ID = `relpath::qualname`, hash = `sha256` of the chunk body |
| Embed | `all-MiniLM-L6-v2` (Chroma's default ONNX embedder), baked into the Docker image |
| Store | `chromadb.PersistentClient`, path **outside** the target, on a volume |
| Watch | `watchdog` Observer, `PollingObserver` as fallback, debounce, move handling |
| Reconcile | Periodic comparison of disk versus index |
| Status | Small FastAPI app: `/status`, `/files`, `/events` (SSE) |

---

## 2. Suggested layout

```
repo/
  p1/
    index.py          entry point: index once (incremental)
    watch.py          standalone watcher (optional; serve.py also watches)
    serve.py          FastAPI server + watcher in one process
    (other modules you split out: scan, chunk, embed, store, search)
  p2/
  p3/
  target/             the demo app (small!)
    README.md
    ioc.config.yml
    main.py
    notes/ ...
    tests/ ...
  Makefile
  README.md
  docker-compose.yml
  .gitignore          weights, model cache, chroma data
```

Keep the Chroma data directory **outside** `target/` (for example `/data/chroma` in the container on a named volume).

---

## Step 0: Skeleton and demo target

**Goal:** an environment where you can run the indexer and a target worth indexing.

Do:

1. Create the repo layout above and an isolated environment (Docker is the easy choice).
2. Write the demo app. Aim for 4 to 6 files: one entry point, one class with 4 or 5 methods, a second small module, a test file, a `README.md`, an `ioc.config.yml`.
3. Add `.gitignore` entries for the Chroma data dir, the model cache and any weights.

Think about:

- Does your demo have at least one decorated function, one async function, one nested function and one class with methods? These are the cases your chunker must handle, so give it something to chew on.

Check:

- You can start your container and see the target files from inside it.
- `git status` does not show any Chroma or model files.

---

## Step 1: Scan only

**Goal:** a function that yields the files that should be indexed, and nothing else.

Think about:

- How do you prune a directory so `os.walk` never descends into it? (Look at what `topdown=True` allows you to do to `dirnames`.)
- The skip list: `node_modules`, `.git`, `dist`, `build`, `venv`, `.venv`, `__pycache__`, any hidden directory.
- How do you also exclude the Chroma directory? Compare **resolved absolute paths**, not strings you typed.
- Binary files: an extension allowlist is fast. A second safety net is checking for a null byte in the first few KB.
- Temporary files such as `*.ioc.tmp` will appear in Part 3. Exclude them now so you do not forget.
- What happens with symlinks and unreadable files? Decide and write it down.

Check:

- Print the list of files for your demo target. It contains exactly what you expect.
- Temporarily create a `node_modules/x.js`, a `.hidden/y.py`, a `.png` and a fake `*.ioc.tmp`. None of them appear.
- Move the Chroma dir inside the target as an experiment. Confirm your exclusion rule catches it, then move it back out.

---

## Step 2: Chunk Python with ast

**Goal:** turn one `.py` file into a list of logical chunks, printed to the console, with no database involved yet.

Think about:

- Which node types matter: functions, async functions, classes.
- Where a chunk starts when a function has decorators. (Check which attribute lists them, and remember the chunk should begin at the first decorator, not at `def`.)
- Where it ends. Recent Python versions give you an end line on nodes.
- The **class** is two things: a header chunk (class line, docstring, class-level attributes) and one chunk per method. The header should stop where the first method begins.
- **Loose top-level code** (imports, constants, `if __name__ == "__main__":`) should not be lost. Pack it into one or more module-level chunks.
- Nested functions: do they get their own chunk, or stay inside their parent? Pick one rule and apply it consistently.
- What does each chunk carry? At minimum: path, kind, name (qualified), start line, end line, text.

Check:

- Run it on your demo's biggest Python file. Compare each chunk's line range with your editor. Every method boundary lines up.
- No line of the file is missing from the union of chunks, and none appears twice.
- A decorated function's chunk includes its decorator.

---

## Step 3: Fallback chunking

**Goal:** every non-Python file and every unparseable Python file still yields sensible chunks.

Think about:

- A Python file that raises `SyntaxError`: catch it and fall back instead of crashing the whole index run.
- Markdown: split on headings.
- YAML: split on top-level keys. Or, as a first pass, keep the whole file as one chunk (the subject's own screenshot shows `README.md` and `ioc.config.yml` as 1 chunk each).
- Other source files (JS, C, and so on): a regex for function or class starts is acceptable as a fallback.
- An empty file: what should it produce? (Zero chunks is a valid answer, but then it must not break counts.)
- A very large file with no structure: define a sane behavior so it does not produce one giant chunk.

Check:

- Feed a deliberately broken `.py` file. The indexer logs it and continues.
- `README.md` and `ioc.config.yml` produce chunks with the right path and kind.

---

## Step 4: Chunk identity and hashing

**Goal:** every chunk has a stable ID and a content hash, so incremental updates are possible.

Think about:

- If the ID contains the line number, inserting one line at the top of a file changes every ID. What should be in the ID instead?
- Two chunks with the same qualified name in one file (conditional definitions, redefinitions). How do you keep IDs unique?
- What exactly is hashed: the body only, or body plus metadata? If the line number changes but the code does not, should the chunk be re-embedded?
- If you prepend a metadata header to the text you embed, make sure that header is **not** part of what you hash for change detection.

Check:

- Run the chunker twice on the same file. IDs and hashes are identical.
- Add a blank line at the top of a file. IDs do not change. Only line numbers do.
- Edit one function body. Exactly one hash changes.

---

## Step 5: Embed and store (first full index)

**Goal:** `python index.py <target>` builds a persisted collection you can inspect.

Think about:

- One persistent client and one collection, created once per process.
- Which distance metric the collection uses, and why cosine is a natural fit for sentence embeddings.
- Chroma metadata values must be simple types (string, int, float, bool). Plan your metadata fields accordingly: `path`, `kind`, `name`, `start_line`, `end_line`, `hash`.
- Batch your writes instead of one chunk at a time.
- What text do you embed? Think about whether a small header (path, kind, name) before the code helps retrieval of exact identifiers later.
- **Offline:** where does the embedding model get cached? In Docker, make sure it is baked into the image or stored on a volume, so a second start does not need the network.

Check:

- After a run, open a Python shell, connect to the same path and print the collection count. It equals the number of chunks your chunker produced.
- Fetch the chunks for one file by metadata filter and confirm the fields.
- Run the indexer **a second time**. The count does not double. (If it does, revisit IDs and the upsert behavior.)
- Disconnect the network (or block it in the container) and run again. It still works.

---

## Step 6: Incremental update functions (no watcher yet)

**Goal:** two functions you can call by hand: one for "this file changed or appeared", one for "this file is gone".

Think about:

- For a changed file: re-chunk, fetch the file's existing chunk IDs and hashes from the collection, then compute three sets: **new**, **changed**, **removed**.
- Only embed new and changed chunks. Delete removed ones. Update line numbers on unchanged ones without re-embedding (is that possible with your Chroma calls? check).
- For a deleted file: remove every chunk whose `path` matches.
- For a file that became ignorable (for example it is now empty or binary): treat like a delete.

Check (manual, from a shell or a tiny script):

1. Edit one function in the demo. Call the update function. Log shows exactly one chunk re-embedded and the count is unchanged.
2. Add a new function. Count goes up by one.
3. Remove a function. Count goes down by one.
4. Delete a file. All its chunks disappear, and the other files are untouched.

Do not move on until all four behave. The watcher is only a trigger for these functions.

---

## Step 7: Watcher

**Goal:** file events call the functions from Step 6 automatically.

Think about:

- Which event types matter: created, modified, deleted, **moved**. For a move, one path disappears and another appears.
- Editors often save by writing a temp file and renaming it, so one save can fire several events. A short **debounce per path** (a fraction of a second) collapses them.
- Apply the **same skip rules** as the scanner to every event path. The Chroma directory and `*.ioc.tmp` files must never trigger anything.
- Directory events: deleting a whole folder should remove every chunk under it.
- Thread safety: watchdog callbacks run on another thread. How do you avoid two updates racing on the same collection?
- Every handled event should also publish an entry to your activity feed (path, action, how many chunks changed).

Check:

- With the watcher running, edit, create, rename and delete files in the demo. After each action the collection reflects reality within a second or so.
- Save the same file five times quickly. You see one update, not five.
- Touch a file inside the Chroma directory (as an experiment). Nothing is logged.

---

## Step 8: Polling fallback

**Goal:** sync still works when the OS drops filesystem events.

Think about:

- The subject warns that in Docker bind mounts on some filesystems, inotify silently drops events.
- `watchdog` provides a polling observer. How do you choose between native and polling? An environment variable is a simple, explicit switch.
- Polling costs CPU. What interval is acceptable for a small target?

Check:

- Force polling mode and repeat the Step 7 checks. Behavior is the same.
- Run inside Docker with the target bind-mounted from your host and edit from the host side. Verify the container sees it.

---

## Step 9: Reconcile

**Goal:** a safety net that heals any drift between disk and index.

Think about:

- At startup, before the watcher begins, compare what is on disk with what is in the index: files not indexed yet, indexed files that no longer exist, files whose content changed while you were away.
- Cheap comparison first (modification time or size), hash only when needed.
- Run the same reconcile periodically (every 30 to 60 seconds is plenty for a small target).
- Reuse the Step 6 functions. Reconcile should not have its own indexing logic.

Check:

1. Stop the watcher. Edit one file, delete another, add a third. Start again. The index matches disk with no manual reindex.
2. With the watcher running in a mode where you disabled events, wait one reconcile cycle. The index catches up.

---

## Step 10: Status, feed and the Overview page

**Goal:** a page where a human confirms at a glance that the index reflects reality.

Needed on the page (from the subject):

- indexed **chunk count**
- **target path**
- **embedding model** and **LLM model** in use
- **per-file chunk count**
- a **live activity feed** that fires when the watcher picks up a change

Think about:

- Where do the numbers come from? Compute them from the collection, not from counters you maintain separately (counters drift).
- How does the browser receive live events? Server-Sent Events is a simple fit: the watcher pushes to an in-memory queue, an endpoint streams it.
- Keep the server in the **same process** as the watcher so both share one Chroma client. Part 2 will build on this server.
- Handle a browser that connects late: should it see recent events or only new ones?

Check:

- Page loads and shows the same counts you saw in your shell in Step 5.
- Edit a file in the target and watch the feed update within a second or two. The per-file chunk bars change.
- Delete a file. It disappears from the list and the total drops.

---

## Step 11: Final pass

**Goal:** the project starts cleanly for someone who has never seen it.

- [ ] `make up` starts everything, `make down` stops it.
- [ ] `README.md` explains how to start Part 1 and what to expect on the Overview page.
- [ ] First start downloads the embedding model, second start works with the network disabled.
- [ ] `.gitignore` covers Chroma data, model cache, and weights. `git status` is clean of heavy files.
- [ ] No call to any remote LLM or API anywhere in the code.
- [ ] A broken or binary file in the target does not crash the indexer.

---

## 11b. Implementation as built (this repository)

The spec above is the goal; this is how the current code meets it, so the docs,
the Makefile and the code agree.

| Concern | As built |
|---|---|
| Entry point | `p1/index.py <target> --data-dir <dir>` (incremental, chunk-level) |
| Chunk identity | id = `relpath::qualname` (no line numbers); `hash` = sha256 of the chunk body only |
| Incremental update | per file, diff stored hashes vs new chunks: embed **new + changed**, delete **removed**, `update_metadata` for **unchanged** (line numbers move without re-embedding) |
| Watcher | `p1/watch.py` (standalone) and inside `p1/serve.py`; `watchdog` Observer, `PollingObserver` fallback, 0.4 s debounce, move handling (`on_moved` -> dest path) |
| Polling switch | `IOC_WATCH_MODE=auto` (OS events) or `IOC_WATCH_MODE=polling` |
| Reconcile | startup reconcile + periodic loop every `IOC_RECONCILE_SEC` (default 45 s), reusing the same index path |
| Server (one process, one Chroma client) | `p1/serve.py`, FastAPI: `/`, `/status`, `/files`, `/events` (SSE) |
| Overview data | `/status` and `/files` read counts straight from the collection |
| Docker | `page` (server + watcher), `index` (one-shot), `search` (one-shot); `./target` mounted at `/repo:ro`; index in the named volume `chroma_data` at `/data` |
| Makefile | `make build up down index rebuild search logs shell clean` + `local-index local-search local-serve` |
| Exclusion | the data dir is passed as `exclude_paths`, so Chroma writes never trigger the watcher |

Verified end-to-end in Docker: `make index` -> 8 files, 42 chunks; editing
`target/main.py` raised the feed (`modified`) and the chunk count, restoring it
brought the count back; `/events` replayed recent events then streamed live;
`make search` returned ranked `path:line` hits.

Run the peer checks with:

```sh
make build && make index && make up
curl -s localhost:8000/status
make search Q="where is the retry logic?"
IOC_WATCH_MODE=polling make up   # polling fallback demo
make down
```

## 12. Defense rehearsal (what a peer may ask you to do)

Practice this sequence until it is boring:

1. `make up`, open the Overview. Show chunk count, models and per-file counts.
2. Edit one function. Show the feed event and that only that file's chunk count moved.
3. Add a new file with two functions. Show the new entry and the total going up.
4. Delete a file. Show its chunks vanish.
5. Rename a file. Show old path gone, new path present.
6. Stop the watcher, change things on disk, start again. Show reconcile catching up.
7. Switch to polling mode and repeat one edit.
8. Show that the Chroma directory is outside the target (or excluded) and that nothing reacts to it.
9. Show that the embedding model works with the network off.
10. Explain, in two sentences, how your hash and ID scheme makes updates incremental.

---

## 13. Common traps in Part 1

| Trap | Symptom | Where to look |
|---|---|---|
| Line numbers inside IDs | Every chunk re-embedded after a one-line insert | Step 4 |
| Hash includes the metadata header | Hash changes when path or header changes | Step 4 |
| Count doubles on second run | Insert instead of upsert, or unstable IDs | Step 5 |
| Watcher loops forever | Chroma dir or `*.ioc.tmp` not excluded | Steps 1 and 7 |
| Several updates per save | No debounce, editor writes temp then renames | Step 7 |
| Moves leave ghosts | Only the destination handled, source chunks remain | Step 7 |
| Silent sync loss in Docker | Native events dropped on bind mounts | Step 8 |
| Works only with network | Embedding model downloaded at runtime | Step 5 |
| Crash on one weird file | Parse error or encoding error not caught | Step 3 |
| Overview numbers disagree with the shell | Separate counters instead of reading the collection | Step 10 |
| Methods missing from the index | Regex-only chunking of Python | Step 2 |
