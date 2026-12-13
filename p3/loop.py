"""Part 3, step 5: the patch loop.

    intent ──► retrieve (Part 2) ──► coder model ──► JSON patch
                                          ▲              │ parse_patch + sanity_check
                                          │              ▼
                              error log ──┤        snapshot + apply (tmp + os.replace)
                                          │              ▼
                                          └── fail ── validate (ioc.config.yml)
                                                         │ ok
                                                         ▼
                                              re-index the touched files: KEPT

At most ``max_attempts`` tries. A failed try is undone before the next one;
after the last failure, or after any crash, everything goes back to the exact
state before the loop: ROLLED_BACK.

Two locks:

``RUN_LOCK``    one loop at a time. A second /patch while one runs gets 409.
``store_lock``  Part 1's lock (the watcher holds it while it indexes). The loop
                holds it from the first write until the files are either kept
                and re-indexed, or restored. So the watcher never indexes an
                attempt that is later undone: it waits, then sees the files
                back with the same size and mtime, and does nothing.
                The LLM call happens OUTSIDE this lock: /context and /ask keep
                working while the model thinks.
"""

from __future__ import annotations

import json
import os
import threading
import time

import explore  # Part 2: safe_path()
import index as indexer  # Part 1: the incremental indexer (file + chunk diff)
import llm  # Part 2: local Ollama only (check_local)
import retrieve  # Part 2: vector search + BM25 re-rank
import symbols  # Part 2: facts about the names in the intent

import apply
import patch
import validate

MAX_ATTEMPTS = int(os.environ.get("IOC_PATCH_ATTEMPTS", "3"))
MAX_PREVIOUS = 6000  # characters of the previous patch shown to the model on a retry
RUN_LOCK = threading.Lock()

H = patch.HEADERS
SYSTEM_PROMPT = f"""You change a code project to do what the INTENT asks.
Answer with ONE JSON object and nothing else:
{{"summary": "<one line>", "files": [{{"path": "<path>", "op": "create|modify|delete", "content": "<file>"}}]}}

Rules:
- "content" is the COMPLETE file after your change, never a diff or a fragment.
  It is the raw text of the file: no ``` fences, no markdown.
- For "modify": copy the file under {H["files"]} and change only what the
  intent asks. Every other line stays EXACTLY as it is: same docstrings,
  comments, quotes, indentation and order. Do not move, rename or reformat code.
- Use the paths exactly as written under {H["files"]}. "create" only for a new
  file, "delete" with "content": "". At most {patch.MAX_FILES} files.
- Write real, working code. Never leave a function body as pass, ... or return None.
- Only use functions and names that exist in the code you were shown, or that
  you define in the patch.
- Never copy the section headers of this message into a file."""


class LoopBusy(RuntimeError):
    """Another patch loop is running."""


# -- the prompt -----------------------------------------------------------------


def files_to_show(intent: str, sources: list[dict], indexed_paths: set[str], target_dir: str) -> list[str]:
    """The files the model may modify, read in full for the prompt.

    If the intent names files ("... to notes/service.py"), only those: a short,
    focused prompt. Otherwise the files of the best chunks, by rank. At most
    ``patch.MAX_FILES``, since a patch may not touch more.
    """
    named = [path for path in sorted(indexed_paths) if path in intent]
    candidates = named or [source["path"] for source in sources]
    chosen: list[str] = []
    for path in candidates:
        full = explore.safe_path(target_dir, path)
        if path not in chosen and full and os.path.isfile(full):
            chosen.append(path)
    return chosen[: patch.MAX_FILES]


def read_files(target_dir: str, paths: list[str]) -> dict[str, str]:
    files = {}
    for path in paths:
        with open(explore.safe_path(target_dir, path), encoding="utf-8", errors="replace") as handle:
            files[path] = handle.read()
    return files


def build_prompt(intent: str, sources: list[dict], facts: list[str], files: dict[str, str],
                 previous: str | None = None, error: str | None = None) -> str:
    """INTENT, FACTS, CONTEXT (the chunks), CURRENT FILES, and on a retry the failure."""
    parts = [f"{H['intent']}\n{intent}"]
    if facts:
        parts.append(H["facts"] + "\n" + "\n".join(f"- {fact}" for fact in facts))
    chunks = [  # framed like the files below, no ``` fences: the model copies fences into code
        f"[{number}] {s['path']}:{s['start_line']}-{s['end_line']}  {s['name']}\n{s['text']}\n{patch.FILE_END}"
        for number, s in enumerate(sources, start=1)
    ]
    parts.append(H["context"] + "\n" + ("\n\n".join(chunks) or "(nothing found)"))
    shown = [
        f"{patch.FILE_START.format(path=path)}\n{text}\n{patch.FILE_END}" for path, text in files.items()
    ]
    parts.append(H["files"] + "\n" + ("\n\n".join(shown) or "(none: create a new file)"))
    if previous is not None:
        parts.append(f"{H['previous']}\n{previous[:MAX_PREVIOUS]}")
        parts.append(f"{H['error']}\n{error}\nFix this and answer with the corrected JSON patch.")
    return "\n\n".join(parts)


# -- the loop -----------------------------------------------------------------


def run_loop(store, store_lock, embedder, bm25, target_dir: str, data_dir: str,
             intent: str, k: int = 5, max_attempts: int = MAX_ATTEMPTS) -> dict:
    """Run the patch loop once. Returns every attempt and ``status``.

    Raises ``LoopBusy`` if a loop is already running, ``llm.LlmUnavailable`` if
    Ollama cannot answer (the files are rolled back first, like any crash).
    """
    if not RUN_LOCK.acquire(blocking=False):
        raise LoopBusy("a patch loop is already running")
    try:
        return _run(store, store_lock, embedder, bm25, target_dir, data_dir, intent, k, max_attempts)
    finally:
        RUN_LOCK.release()


def _run(store, store_lock, embedder, bm25, target_dir, data_dir, intent, k, max_attempts) -> dict:
    started = time.monotonic()
    result = {
        "intent": intent, "k": k, "max_attempts": max_attempts, "model": llm.CODER_MODEL,
        "status": "", "attempts": [], "final_patch": None, "reindex": None,
        "files_shown": [], "sources": [],
    }
    before_loop = apply.Snapshot()  # grows with every attempt; undone if not kept
    kept = False
    try:
        # 1. Context, read once: the files are restored after each failed try.
        with store_lock:
            table = symbols.load_symbols(store)
            sources = retrieve.retrieve(store, embedder, bm25, intent, k)
            indexed_paths = set(store.counts_by_path())
        facts = symbols.question_facts(intent, table)
        shown = files_to_show(intent, sources, indexed_paths, target_dir)
        files = read_files(target_dir, shown)
        result.update(files_shown=shown, sources=[
            {key: s[key] for key in ("path", "name", "start_line", "end_line", "score")} for s in sources
        ])

        previous = error = None
        for number in range(1, max_attempts + 1):
            attempt = {"number": number, "ok": False}
            result["attempts"].append(attempt)

            # 2. Generate: JSON mode, the schema of a patch.
            tick = time.monotonic()
            raw = llm.chat(SYSTEM_PROMPT, build_prompt(intent, sources, facts, files, previous, error),
                           model=llm.CODER_MODEL, json_schema=patch.SCHEMA)
            attempt["generation"] = {"seconds": round(time.monotonic() - tick, 1), "chars": len(raw)}
            previous = raw

            # 3. Parse + sanity check: refusals happen before any disk write.
            try:
                proposed = patch.parse_patch(raw)
            except patch.PatchError as exc:
                error = f"Your answer is not a valid patch: {exc}"
                attempt.update(raw=raw[:2000], error=error)
                continue
            attempt["patch"] = proposed.to_dict()
            result["final_patch"] = proposed.to_dict()
            refusals = patch.sanity_check(proposed, target_dir)
            attempt["sanity"] = {"ok": not refusals, "refusals": refusals}
            if refusals:
                error = "The patch was refused before writing:\n" + "\n".join(f"- {r}" for r in refusals)
                attempt["error"] = error
                continue

            # 4. Apply + validate, under the index lock (see the module doc).
            with store_lock:
                snap = apply.snapshot(target_dir, proposed.paths)
                before_loop.add(snap)  # before the first write: a crash can undo it
                apply.apply(proposed, target_dir)
                attempt["apply"] = {"ok": True, "files": proposed.paths}
                check = validate.run(target_dir, proposed.py_files)
                attempt["validation"] = check
                if check["ok"]:
                    # 5. Kept: re-embed the touched files now (Part 1's indexer
                    # skips every file whose size and mtime did not change).
                    report = indexer.index(target_dir, data_dir=data_dir, embedder=embedder,
                                           store=store, exclude=[data_dir])
                    result["reindex"] = report.as_dict()
                    kept = True
                else:
                    apply.restore(snap, target_dir)
                    attempt["apply"]["restored"] = True
            if kept:
                attempt["ok"] = True
                bm25.mark_dirty()  # the BM25 table is rebuilt before the next search
                break
            error = f"Validation failed ({check['command']}, exit {check['returncode']}):\n{check['output']}"
            attempt["error"] = error
    finally:
        # 6. Not kept (all attempts failed, or a crash): back to the exact
        # state before the loop. Runs even when an exception is on its way up.
        if not kept:
            with store_lock:
                apply.restore(before_loop, target_dir)
    result["status"] = "kept" if kept else "rolled_back"
    result["seconds"] = round(time.monotonic() - started, 1)
    return result
