"""Part 3 tests: the patch loop with a FAKE model that returns a chosen draft.

Run:  make test-p3      (in a one-shot container, no server, no Ollama needed)

Everything happens on a temporary COPY of target/ with its own temporary
Chroma folder: one Chroma client in this process, the real index and the real
files are never touched.

    1. a good patch is kept, and the index gets the new chunk
    2. a retry: attempt 1 is broken, attempt 2 sees the error log and is kept
    3. each of the 6 sanity checks (+ invalid JSON, a path outside the
       target, .py that does not parse) refuses a hand-made bad patch
    4. validation fails 3 times: rolled back, sha256 of every file identical
    5. a crash between two os.replace calls: still rolled back
    6. only one loop at a time: a second one is refused (409 in the API)
    7. a patch that compiles but breaks a unit test: rolled back
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
import threading

import index as indexer  # Part 1
import llm  # Part 2
import retrieve  # Part 2
from embed import get_embedder  # Part 1
from store import ChromaStore  # Part 1

import loop

SOURCE = os.environ.get("IOC_TARGET", "/repo")
WORK = tempfile.mkdtemp(prefix="ioc-test-")
TARGET = os.path.join(WORK, "target")
DATA = os.path.join(WORK, "data")
shutil.copytree(SOURCE, TARGET)

embedder = get_embedder()
store = ChromaStore(DATA)  # the one client of this test process
store_lock = threading.Lock()
bm25 = retrieve.Bm25Index()
indexer.index(TARGET, data_dir=DATA, embedder=embedder, store=store)

SERVICE = open(os.path.join(TARGET, "notes/service.py")).read()
README = open(os.path.join(TARGET, "README.md")).read()
WORD_COUNT = "\n\ndef word_count(text):\n    return len(text.split())\n"
BROKEN = "\n\ndef word_count(text):\n    words = text.split()\nreturn len(words)\n"  # parses, does not compile
failures = 0


# -- helpers ------------------------------------------------------------------


def fake_model(*drafts: dict | str):
    """Replace llm.chat: answer each call with the next draft (the last one repeats)."""
    prompts = []

    def chat(system, user, model=None, json_schema=None):
        prompts.append(user)
        draft = drafts[min(len(prompts), len(drafts)) - 1]
        return draft if isinstance(draft, str) else json.dumps(draft)

    llm.chat = chat
    return prompts


def change(path, op, content=""):
    return {"path": path, "op": op, "content": content}


def draft(*files, summary="test patch"):
    return {"summary": summary, "files": list(files)}


def run(intent="add word_count", attempts=1):
    return loop.run_loop(store, store_lock, embedder, bm25, TARGET, DATA, intent, k=3, max_attempts=attempts)


def tree() -> dict[str, str]:
    """sha256 of every file in the target copy."""
    hashes = {}
    for folder, _, names in os.walk(TARGET):
        for name in names:
            full = os.path.join(folder, name)
            with open(full, "rb") as handle:
                hashes[os.path.relpath(full, TARGET)] = hashlib.sha256(handle.read()).hexdigest()
    return dict(sorted(hashes.items()))


def check(what: str, ok: bool) -> None:
    global failures
    failures += not ok
    print(f"   [{'PASS' if ok else 'FAIL'}] {what}")


def title(text: str) -> None:
    print(f"\n== {text}")


# -- 1. a good patch is kept --------------------------------------------------


def test_kept():
    title("1. a good patch is kept, and the index gets the new chunk")
    fake_model(draft(change("notes/service.py", "modify", SERVICE + WORD_COUNT), summary="add word_count()"))
    result = run()
    attempt = result["attempts"][0]
    print(f"   status={result['status']}  sanity={attempt['sanity']}  validation={attempt['validation']['command']!r} ok={attempt['validation']['ok']}")
    print(f"   reindex: indexed={result['reindex']['indexed']} written={result['reindex']['chunks_written']}")
    ids = store.get_file_hashes("notes/service.py")
    check("status is kept", result["status"] == "kept")
    check("the file on disk has word_count", "def word_count" in open(os.path.join(TARGET, "notes/service.py")).read())
    check("the index has notes/service.py::word_count", "notes/service.py::word_count" in ids)
    check("only the new chunk was embedded", result["reindex"]["chunks_written"] == 1)
    check("BM25 marked dirty", bm25.dirty)
    with open(os.path.join(TARGET, "notes/service.py"), "w") as handle:  # back to the original for the next tests
        handle.write(SERVICE)
    indexer.index(TARGET, data_dir=DATA, embedder=embedder, store=store)


# -- 2. retry with the error log ----------------------------------------------


def test_retry():
    title("2. attempt 1 fails validation, attempt 2 gets the error log and is kept")
    before = tree()
    prompts = fake_model(
        draft(change("notes/service.py", "modify", SERVICE + BROKEN)),
        draft(change("notes/service.py", "modify", SERVICE + WORD_COUNT)),
    )
    result = run(attempts=3)
    for attempt in result["attempts"]:
        validation = attempt.get("validation", {})
        print(f"   attempt {attempt['number']}: validation ok={validation.get('ok')}  {validation.get('output', '').splitlines()[-1:]}")
    check("kept on attempt 2", result["status"] == "kept" and len(result["attempts"]) == 2)
    check("prompt 2 has the previous patch", "PREVIOUS PATCH:" in prompts[1])
    check("prompt 2 has the error log", "'return' outside function" in prompts[1])
    with open(os.path.join(TARGET, "notes/service.py"), "w") as handle:
        handle.write(SERVICE)
    indexer.index(TARGET, data_dir=DATA, embedder=embedder, store=store)
    check("back to the original tree", tree() == before)


# -- 3. sanity checks ---------------------------------------------------------


SANITY = [
    ("1 leaks a prompt marker", draft(change("notes/service.py", "modify", SERVICE + "\n# CONTEXT:\n# [1] notes/service.py:7-8\n" + WORD_COUNT)), "prompt marker"),
    ("2 creates an existing file", draft(change("main.py", "create", "print('hi')\n")), "already exists"),
    ("3 empties a file", draft(change("README.md", "modify", "None")), "non-empty file"),
    ("4 stub body", draft(change("notes/service.py", "modify", SERVICE + "\n\ndef healthcheck():\n    pass\n")), "stub body"),
    ("5 shrinks > 60 %", draft(change("notes/service.py", "modify", '"""Business logic."""\n\nX = 1\n')), "shrinks the file"),
    ("6 touches 4 files", draft(*(change(f"new_{n}.py", "create", f"X = {n}\n") for n in range(4))), "touches 4 files"),
    ("+ invalid JSON", '{"summary": "x", "files": [', "not valid JSON"),
    ("+ outside target", draft(change("../../etc/passwd", "modify", "x")), "outside the target"),
    ("+ does not parse", draft(change("notes/service.py", "modify", SERVICE + "\ndef broken(:\n")), "cannot parse"),
]


def test_sanity():
    title("3. sanity checks: each bad draft is refused before any write")
    before = tree()
    for name, bad, expected in SANITY:
        fake_model(bad)
        result = run()
        attempt = result["attempts"][0]
        reason = " | ".join(attempt.get("sanity", {}).get("refusals", [])) or attempt.get("error", "")
        print(f"   {name:26} -> {result['status']}: {reason[:110]}")
        check(f"{name}: refused ({expected!r}), nothing applied",
              expected in reason and "apply" not in attempt and result["status"] == "rolled_back")
    check("the tree did not change", tree() == before)


# -- 4. validation fails 3 times: exact rollback ------------------------------


def test_rollback():
    title("4. validation fails 3 times -> rolled back, byte for byte")
    before = tree()
    rows_before = store.count()
    print("   sha256 before:")
    for path, digest in before.items():
        print(f"     {digest[:16]}  {path}")
    fake_model(draft(
        change("notes/service.py", "modify", SERVICE + BROKEN),  # does not compile
        change("notes/health.py", "create", "def healthcheck():\n    return {'status': 'ok'}\n"),  # created
        change("README.md", "delete"),  # deleted
    ))
    result = run(attempts=3)
    for attempt in result["attempts"]:
        validation = attempt["validation"]
        print(f"   attempt {attempt['number']}: applied {attempt['apply']['files']}, "
              f"validation exit {validation['returncode']}: {validation['output'].splitlines()[-1]}, restored={attempt['apply'].get('restored')}")
    after = tree()
    print("   sha256 after:")
    for path, digest in after.items():
        print(f"     {digest[:16]}  {path}  {'same' if before.get(path) == digest else 'DIFFERENT'}")
    leftovers = [p for p in after if p.endswith(".ioc.tmp")]
    check("status is rolled_back after 3 attempts", result["status"] == "rolled_back" and len(result["attempts"]) == 3)
    check("every sha256 identical, same file list", after == before)
    check("created notes/health.py removed, README.md restored",
          not os.path.exists(os.path.join(TARGET, "notes/health.py")) and open(os.path.join(TARGET, "README.md")).read() == README)
    check("no .ioc.tmp left", not leftovers)
    check("index unchanged (the broken code was never indexed)", store.count() == rows_before)


# -- 5. crash between two os.replace calls ------------------------------------


def test_crash():
    title("5. crash between two os.replace calls -> still rolled back")
    before = tree()
    real_replace = os.replace
    calls = []

    def crashing_replace(src, dst):
        calls.append(os.path.relpath(dst, TARGET))
        if len(calls) == 2:  # the 1st file is already swapped in, the 2nd is not
            raise OSError("injected crash between two os.replace calls")
        return real_replace(src, dst)

    fake_model(draft(
        change("notes/service.py", "modify", SERVICE + WORD_COUNT),
        change("notes/storage.py", "modify", open(os.path.join(TARGET, "notes/storage.py")).read() + "\nLIMIT = 100\n"),
    ))
    os.replace = crashing_replace
    try:
        run()
        crashed = None
    except OSError as exc:
        crashed = exc
    finally:
        os.replace = real_replace
    print(f"   os.replace calls: {calls[:2]} -> {crashed}")
    after = tree()
    check("the crash reached the caller", crashed is not None)
    check("every sha256 identical (service.py was swapped in, then restored)", after == before)
    check("no .ioc.tmp left", not [p for p in after if p.endswith(".ioc.tmp")])
    check("the run lock was released", not loop.RUN_LOCK.locked())


# -- 6. one loop at a time ----------------------------------------------------


def test_one_at_a_time():
    title("6. only one loop at a time")
    inside, release = threading.Event(), threading.Event()

    def slow_chat(system, user, model=None, json_schema=None):
        inside.set()  # loop 1 is now "waiting for the model"
        release.wait(10)
        return json.dumps(draft(change("main.py", "create", "X = 1\n")))  # refused: exists

    llm.chat = slow_chat
    first = threading.Thread(target=run)
    first.start()
    inside.wait(10)
    try:
        run()
        second = "ran"
    except loop.LoopBusy as exc:
        second = f"LoopBusy: {exc}"
    release.set()
    first.join()
    print(f"   second loop while the first runs -> {second}")
    check("the second loop is refused", second.startswith("LoopBusy"))
    check("the lock is free again after the first loop", not loop.RUN_LOCK.locked())


# -- 7. compiles, but breaks a test ------------------------------------------


def test_breaks_a_test():
    title("7. compiles, but breaks a unit test (validate_command is a list) -> rolled back")
    before = tree()
    lazy = SERVICE.replace('.strip("-")', "")  # _slugify("Hello World!") -> "hello-world-"
    fake_model(draft(change("notes/service.py", "modify", lazy)))
    result = run()
    validation = result["attempts"][0]["validation"]
    print(f"   validation: {validation['command']}  (exit {validation['returncode']})")
    for line in validation["output"].splitlines():
        if line.startswith(("$ ", "FAIL", "AssertionError", "Ran ")):
            print(f"     {line}")
    check("py_compile passed, then the unit tests failed",
          "py_compile" in validation["command"] and "unittest" in validation["command"] and validation["returncode"] != 0)
    check("rolled back, every sha256 identical", result["status"] == "rolled_back" and tree() == before)


if __name__ == "__main__":
    print(f"target copy: {TARGET}  (from {SOURCE})")
    try:
        test_kept()
        test_retry()
        test_sanity()
        test_rollback()
        test_crash()
        test_one_at_a_time()
        test_breaks_a_test()
    finally:
        shutil.rmtree(WORK, ignore_errors=True)
    print(f"\n{'ALL PASSED' if not failures else f'{failures} FAILED'}")
    sys.exit(1 if failures else 0)
