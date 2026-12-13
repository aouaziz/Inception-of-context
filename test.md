# test.md — Part 1 for Caveman

This file explains the whole Part 1 in caveman words: what it does, which file
does each thing, and how to test it. Read this before the code so the code feels
small when Part 2 and Part 3 make it bigger.

---

## 1. Caveman big picture

Caveman have big cave full of code. Caveman want find thing later. Caveman cannot
remember whole cave. So caveman do this:

1. **Walk cave** and find code rocks (files). -> `p1/scan.py`
2. **Break each rock** into small rocks (chunks): one function, one class, one
   paragraph. -> `p1/chunk.py`
3. **Stamp each small rock** with a fingerprint (sha256 hash). -> `p1/chunk.py`
4. **Turn each small rock into magic numbers** (a vector) with a small brain
   (the model). -> `p1/embed.py`
5. **Put rock + numbers in big box** (ChromaDB), plus a little list of what was
   done (manifest). -> `p1/store.py`
6. **Do steps 1–5 in order** in one command. -> `p1/index.py`
7. **Ask box** "where is the thing?" and get closest rocks back. -> `p1/search.py`
8. **Watch cave** so when rock changes, only that rock is re-stamped and
   re-numbered. -> `p1/watch.py` and `p1/serve.py`
9. **Show cave wall** (web page) with counts and a live feed. -> `p1/serve.py`
10. **Pack everything in a box** so other caveman can run it. -> `Dockerfile`,
    `docker-compose.yml`, `Makefile`

Important caveman rule: the box (database) never go inside the cave it watches.
If box inside cave, watching cave sees box change, watches again, forever. Bad.
We keep box in `/data` (Docker volume) and cave in `/repo` (`./target`).

---

## 2. Cast of files (who does what)

| File | Caveman job |
|---|---|
| `p1/scan.py` | Walk cave, decide which rocks worth reading (skip `.git`, `__pycache__`, binary, hidden). |
| `p1/chunk.py` | Break one rock into small logical rocks. Give each a name, line range, text, and sha256. |
| `p1/embed.py` | Small brain: turn text into 384 numbers (vector). Two brains: ONNX (light) and sentence-transformers (heavy). |
| `p1/store.py` | Big box: save/update/delete rows in ChromaDB. Also the Manifest (little memory list). |
| `p1/index.py` | Boss of indexing: scan -> chunk -> compare -> embed changed -> store. One safe command. |
| `p1/search.py` | Turn a question into numbers, ask box for closest rocks, print `path:line`. |
| `p1/watch.py` | Standalone cave watcher (optional; can run alone). |
| `p1/serve.py` | Server + watcher in one process. Web page, `/status`, `/files`, `/events` live feed. |
| `p1/requirements.txt` | List of Python packages to install. |
| `Dockerfile` | Build the box (image) and bake the model inside so it works offline. |
| `docker-compose.yml` | Tell Docker how to run `page`, `index`, `search` with the cave and box mounted. |
| `Makefile` | Short commands: `make build`, `make up`, `make index`, `make search`, ... |
| `target/` | Tiny demo cave (the app that gets indexed). Mounted as `/repo` in Docker. |
| `data/` or volume `chroma_data` | Where the box lives. Never in git. Never inside the cave. |

---

## 3. Each concept, caveman style

### 3.1 Scan — "which rocks?"

File: `p1/scan.py` (main function `scan()`, helper `is_indexable()`).

Caveman walk the cave. Caveman ignore boring rocks: hidden folders, `.git`,
`node_modules`, `__pycache__`, the box folder, binary rocks, temp rocks like
`*.ioc.tmp`. Caveman compare real absolute paths, not typed strings, so the
exclusion really works.

Why: if caveman reads wrong rock (like the box), loop and waste happen.

### 3.2 Chunk — "break rock into small rocks"

File: `p1/chunk.py` (`chunk_file()`, `chunk_text()`, `_make_chunks()`).

Caveman do not chop rock into equal-size pieces. That loses meaning. Instead:

- Python rock: ask Python's own brain (`ast`) for exact `def` and `class` lines.
  A class becomes a header rock plus one rock per method. Loose top-level code
  (imports, `if __name__`) become "module" rocks.
- Markdown rock: split on headings.
- Other rocks or broken Python: fall back to simple line rules/paragraphs.
- If a rock too big (> ~1200 chars): cut again on line borders.

Caveman never lose a line and never duplicate a line: every non-empty line lands
in exactly one small rock.

### 3.3 Hash — "fingerprint each rock"

File: `p1/chunk.py` (field `Chunk.hash`, set in `_make_chunks()`).

Every small rock gets `sha256(text)`. Only the **body** is hashed, not the line
numbers and not the path. Why: if caveman add blank line at top, line numbers
move but the code did not change. Fingerprint stays same -> no re-embed. Good.

Chunk id is `path::name` (plus `#2`, `#3` if two rocks share a name). No line
number in the id, for the same reason.

### 3.4 Embed — "turn text into magic numbers"

File: `p1/embed.py` (`get_embedder()`, `ChromaOnnxEmbedder`,
`SentenceTransformerEmbedder`, `HashEmbedder` for tests only).

A vector is a list of 384 numbers that stands for meaning. Two rocks about the
same thing get numbers close together. Caveman ask box "what is near this
number?" to find things.

- Default in Docker and `make local-*`: ONNX (`IOC_EMBED_BACKEND=onnx`), ~80 MB,
  no PyTorch.
- Other option: `st` (sentence-transformers, needs PyTorch, ~2 GB).
- Same model must make index numbers and question numbers. Mixing models = bad;
  the manifest remembers the model name and warns/rebuilds.
- Model loads on first use, not at startup. Must work with network off after
  first download.

### 3.5 Store — "the big box"

File: `p1/store.py` (`ChromaStore`, `MemoryStore`, `Manifest`).

One row in the box:

| Field | What |
|---|---|
| id | `path::name` |
| document | the chunk text |
| embedding | the 384 numbers |
| metadata | `path`, `name`, `kind`, `start_line`, `end_line`, `hash` |

Caveman-needed box moves:

- `upsert(chunks, vectors)` — add or replace rows.
- `delete_path(rel)` — remove every row of a file (file deleted).
- `get_file_hashes(rel)` — read stored fingerprints of one file.
- `delete_ids(ids)` — remove exact rows (removed chunks).
- `update_metadata(chunks)` — refresh line numbers only, **keep old vectors**
  (no re-embed).
- `counts_by_path()` — for the web page.
- `query(vector, k)` — the closest rows (for search).

`MemoryStore` is the same promise but a plain dictionary. Tests use it so they
do not need a real database. Same methods, so the rest of the code does not care.

### 3.6 Manifest — "little memory list"

File: `p1/store.py` (`Manifest`).

Small JSON file (`manifest.json`) next to the box. It remembers per file: size,
mtime, chunk count, model name. It is a fast shortcut so a run where nothing
changed does almost no work. It is not the truth; deleting it only makes the
next run slower, never wrong.

### 3.7 Index — "the boss"

File: `p1/index.py` (`index()`). This is the heart.

Order:

1. Load manifest.
2. If model changed or `--rebuild`: treat every file as changed.
3. Scan cave (exclude the box folder).
4. Files that disappeared from cave -> delete their rows, forget them.
5. For each new/changed file:
   - chunk it
   - read old fingerprints of that file from the box
   - split into **new**, **changed**, **unchanged**, **removed**
   - embed only **new + changed**
   - delete **removed** rows
   - `update_metadata` for **unchanged** (line numbers move, no re-embed)
6. Save manifest.

That per-chunk step is the whole "incremental" promise. One function edit =
one chunk re-embedded, not the whole file.

`Report` at the end tells the story: files seen/indexed/unchanged/removed/failed,
chunks written/deleted, seconds.

### 3.8 Search — "ask the box"

File: `p1/search.py` (`search()`, `format_hits()`, `Hit`).

Question -> same model -> one vector -> box returns `k` closest rows -> print
`path:start-end` and a short preview. Part 1 only **finds** text; it never writes
an answer. Score = `1 - distance` (1.0 = close, 0 = unrelated).

### 3.9 Watch — "notice change"

Files: `p1/watch.py` (standalone) and `p1/serve.py` (combined).

Caveman watch for: created, modified, deleted, moved. Editor often saves by
writing temp file then renaming, so one save fires many events. We **debounce**
(wait ~0.4 s of quiet) so one save means one index run. Apply same skip rules to
event paths. Move: destination path is handled (old path gets removed by the
reconcile/diff). Every handled change can publish a feed event.

Thread safety: watcher runs on another thread, so a lock protects the box.

### 3.10 Polling fallback — "look with own eyes"

Files: `p1/serve.py`, `p1/watch.py`.

Some filesystems (Docker bind mounts on some FS) drop events silently. Then
caveman look at the cave every 2 seconds and compare size + mtime. Switch with
`IOC_WATCH_MODE=polling` (`auto` uses OS events). Same index code either way.

### 3.11 Reconcile — "heal drift"

File: `p1/serve.py` (`run_reconcile`, `reconcile_loop`).

At startup, and every `IOC_RECONCILE_SEC` seconds (default 45), caveman compare
disk with box and fix differences. This is the safety net for missed events.
Reconcile does **not** have its own logic; it calls the same `index.index()`.

### 3.12 Server + feed + page — "show cave wall"

File: `p1/serve.py` (FastAPI app, lifespan).

One process holds one Chroma client and runs the watcher, so page and watcher
always agree.

| Route | What caveman see |
|---|---|
| `/` | Overview: counts, file table, live activity feed |
| `/status` | same numbers as JSON (`target_path`, `chroma_path`, `embed_model`, `llm_model`, `watch_mode`, `files`, `chunks`) |
| `/files` | one row per file with chunk count |
| `/events` | Server-Sent Events: recent events first, then live |

Feed uses SSE: watcher pushes event to memory, `/events` streams it to the
browser. Late browser still sees recent events (we keep last 50).

### 3.13 Packaging — "box for other caveman"

- `Dockerfile`: Python image, install `p1/requirements.txt` (chromadb, fastapi,
  uvicorn, watchdog), copy `p1/`, download ONNX model into the image once (works
  offline after), run `uvicorn serve:app` by default.
- `docker-compose.yml`: `page` (server+watcher), `index` (one-shot),
  `search` (one-shot). Cave `./target` -> `/repo:ro`. Box `chroma_data` -> `/data`.
  Env: `IOC_TARGET=/repo`, `IOC_DATA_DIR=/data`, `IOC_WATCH_MODE`.
- `Makefile`: short commands, so peer does not read source.
- `.dockerignore`: keep cave/box/`.git` out of the image build.
- `.gitignore`: keep `data/`, weights, caches out of git.

---

## 4. One full index, step by step (caveman timeline)

```
make index
  -> scan.py walks /repo, skips box + junk
  -> for each file:
       chunk.py breaks rock, stamps sha256
       store.py get_file_hashes(file)         # what box already has
       index.py computes: new / changed / unchanged / removed
       embed.py makes numbers for new+changed only
       store.py upsert(new+changed)
       store.py delete_ids(removed)
       store.py update_metadata(unchanged)    # line numbers only
  -> store.py Manifest saves size/mtime/chunks/model
```

First run: box empty, so everything is "new" and gets embedded.
Second run, nothing changed: everything "unchanged", zero embeds.
One function edited: exactly one changed chunk re-embedded.

---

## 5. One edit while server runs

```
edit target/main.py
  -> watchdog sees "modified"
  -> debounce 0.4s
  -> run_reconcile("modified")  (same index.index())
  -> only changed chunks rewritten
  -> publish_event -> /events -> browser feed shows line
  -> /status and /files reflect new counts
```

Also every 45 s the reconcile loop runs even if no event arrived (safety net).

---

## 6. How to test (from zero, Docker)

### 6.1 Build and index

```sh
make build          # one time, ~800 MB image (ONNX model baked in)
make index          # index ./target into the chroma_data volume
```

Expected (your target): something like:

```
8 files seen, indexed 8, 0 unchanged, 0 removed, 0 failed
42 chunks written, 0 old chunks deleted, ...
```

Run `make index` again. Expect `indexed 0`, `unchanged 8`, `0 chunks written`.
That proves upsert + manifest + hashes work (count does not double).

### 6.2 Start the page

```sh
make up             # http://localhost:8000
curl -s localhost:8000/status
```

Expect JSON with `"files": 8`, `"chunks": 42`, `"watch_mode": "auto"`, and the
embedding model name. Open the page: counts, file table, empty feed at first.

### 6.3 Search

```sh
make search Q="where is the retry logic?"
```

Expect numbered hits like `notes/service.py:20-34 [method] ...` with a score.

### 6.4 Live sync + feed

Terminal 1:

```sh
make up && docker compose logs -f page
```

Terminal 2 (edit the demo cave, then undo):

```sh
echo "# probe" >> target/main.py
# page feed should show: modified ... +N chunks
# /status chunks goes up by the new function/chunk
git checkout -- target/main.py 2>/dev/null || true
# feed shows another modified, chunks drops back
```

### 6.5 Delete a file (ghost test)

```sh
cp target/notes/cli.py /tmp/cli.py.bak
rm target/notes/cli.py
# page: file disappears, total chunk count drops
cp /tmp/cli.py.bak target/notes/cli.py
# page: file comes back, count rises
```

### 6.6 Polling fallback (defense)

```sh
IOC_WATCH_MODE=polling make up
# repeat one edit; behavior must be the same
```

### 6.7 One-file edit touches only its chunks

```sh
# add a function body change in one file, watch make index output:
make index
# expect: 1 changed in that file, other files "unchanged"
```

### 6.8 Offline proof

```sh
make build          # model baked here, while network is up
make down
# disable network, then:
make index          # must still work
```

---

## 7. How to test without Docker

```sh
pip install -r p1/requirements.txt
make local-index                                   # indexes ./target into ./data
make local-search Q="where is the retry logic?"
make local-serve                                   # server+watcher at 127.0.0.1:8000
```

(`local-*` targets set `IOC_EMBED_BACKEND=onnx` and `PYTHONPATH=p1`.)

---

## 8. Defense checklist (caveman version)

| Peer asks | Caveman shows | Where |
|---|---|---|
| Start it | `make up`, open page | `Makefile`, `docker-compose.yml` |
| Counts/models/target | `/status` and page header | `p1/serve.py` |
| Per-file counts | file table | `p1/serve.py`, `p1/store.py` counts_by_path |
| Edit updates feed | edit file, feed line appears | `p1/serve.py`, `p1/index.py` |
| Only one chunk re-embedded | `make index` log "1 changed" | `p1/index.py` |
| Delete removes chunks | delete file, count drops | `p1/index.py`, `p1/store.py` |
| Rename works | rename file, old gone new present | `p1/serve.py` on_moved, diff |
| Stop/change/start catches up | startup reconcile | `p1/serve.py` lifespan |
| Polling works | `IOC_WATCH_MODE=polling make up` | `p1/serve.py` |
| Box outside cave | `/data` volume vs `./target` `/repo` | `docker-compose.yml` |
| Works offline | network off, index again | `Dockerfile` model bake |
| Why incremental | id has no line number; hash is body-only | `p1/chunk.py` |

---

## 9. Suggested reading order (to understand code before it grows)

1. `p1/scan.py` — start easy: what files.
2. `p1/chunk.py` — how a file becomes rocks + ids + hashes.
3. `p1/embed.py` — how text becomes numbers.
4. `p1/store.py` — how rows are saved and queried; the Manifest.
5. `p1/index.py` — the boss that ties 1–4 and does the chunk diff.
6. `p1/search.py` — how a question comes back as `path:line`.
7. `p1/watch.py` — simplest watcher (standalone).
8. `p1/serve.py` — watcher + FastAPI + SSE + overview (the full app).
9. `Dockerfile`, `docker-compose.yml`, `Makefile` — how it runs as a box.

---

## 10. Caveman glossary

- **chunk**: one small logical rock of a file (function, class, section).
- **id**: `path::name` name of a rock in the box. No line number.
- **hash**: sha256 fingerprint of rock body. Same body = same hash = no re-embed.
- **vector / embedding**: 384 numbers meaning a text. Close numbers = close meaning.
- **upsert**: add row or replace if id already there.
- **manifest**: little JSON memory of what was indexed (size, mtime, chunks, model).
- **incremental**: only changed rocks get new numbers.
- **debounce**: wait a moment so many save-events become one action.
- **polling**: look with own eyes every 2 s instead of trusting OS events.
- **reconcile**: compare cave and box, fix differences (safety net).
- **SSE**: browser keeps a line open; server pushes live events on it.
- **named volume**: Docker-managed box that survives `down` and avoids host
  permission problems.
