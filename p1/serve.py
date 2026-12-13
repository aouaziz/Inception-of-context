"""Part 1, Step 7 (revised): one process that indexes, watches and serves.

The server and the watcher share one Chroma client in one process, so the
Overview page always reads the same database the watcher writes to. On start
it runs one reconcile (catch the index up with the tree), then keeps it fresh
two ways: file events (inotify or polling) and a slow safety loop that
re-reconciles every IOC_RECONCILE_SEC seconds.

Routes:

``/``        the Overview page: counts, file table, live activity feed
``/status``  the same numbers as JSON
``/files``   one row per indexed file, with chunk counts
``/events``  Server-Sent Events: every index change, for the live feed

Run: uvicorn serve:app --app-dir p1 --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, StreamingResponse

import index as indexer
import scan
from embed import get_embedder
from store import ChromaStore, DEFAULT_DATA_DIR

TARGET_DIR = os.environ.get("IOC_TARGET", "/repo")
DATA_DIR = os.environ.get("IOC_DATA_DIR", DEFAULT_DATA_DIR)
WATCH_MODE = os.environ.get("IOC_WATCH_MODE", "auto")  # "auto" or "polling"
RECONCILE_SEC = int(os.environ.get("IOC_RECONCILE_SEC", "45"))

store = ChromaStore(DATA_DIR)
embedder = get_embedder()
store_lock = threading.Lock()
recent_events: deque[dict] = deque(maxlen=50)
subscribers: list[asyncio.Queue] = []
loop_ref: asyncio.AbstractEventLoop | None = None


def publish_event(action: str, path: str, written: int = 0, deleted: int = 0) -> None:
    """Record one activity line and push it to every /events subscriber."""
    evt = {
        "time": datetime.now(timezone.utc).strftime("%H:%M:%S"),
        "action": action,
        "path": path,
        "written": written,
        "deleted": deleted,
    }
    recent_events.append(evt)
    if loop_ref:
        for q in list(subscribers):
            loop_ref.call_soon_threadsafe(q.put_nowait, evt)


def run_reconcile(reason: str = "reconcile") -> None:
    """Index the whole tree once; only the diffs actually touch the store."""
    with store_lock:
        report = indexer.index(
            TARGET_DIR,
            data_dir=DATA_DIR,
            embedder=embedder,
            store=store,
            exclude=[DATA_DIR],
        )
    if report.indexed or report.removed:
        publish_event(
            reason,
            f"{report.indexed} changed, {report.removed} removed",
            written=report.chunks_written,
            deleted=report.chunks_deleted,
        )


def start_watcher() -> None:
    from watchdog.events import FileSystemEventHandler
    from watchdog.observers import Observer
    from watchdog.observers.polling import PollingObserver

    timer: threading.Timer | None = None
    timer_lock = threading.Lock()

    def trigger(action: str, src_path: str) -> None:
        ok, _ = scan.is_indexable(src_path, TARGET_DIR, [DATA_DIR])
        if not ok and action != "deleted":
            return
        # Debounce: editors fire many events per save; wait for a quiet moment.
        nonlocal timer
        with timer_lock:
            if timer:
                timer.cancel()
            timer = threading.Timer(0.4, lambda: run_reconcile(action))
            timer.start()

    class Handler(FileSystemEventHandler):
        def on_created(self, e):
            if not e.is_directory:
                trigger("created", e.src_path)

        def on_modified(self, e):
            if not e.is_directory:
                trigger("modified", e.src_path)

        def on_deleted(self, e):
            trigger("deleted", e.src_path)

        def on_moved(self, e):
            trigger("moved", e.dest_path)

    obs = PollingObserver(timeout=2.0) if WATCH_MODE == "polling" else Observer()
    obs.schedule(Handler(), TARGET_DIR, recursive=True)
    obs.daemon = True
    obs.start()


def reconcile_loop() -> None:
    """Safety net: catch anything the events missed (e.g. polling blind spots)."""
    while True:
        time.sleep(RECONCILE_SEC)
        try:
            run_reconcile("reconcile")
        except Exception as exc:  # one bad pass must not end the safety net
            publish_event("error", f"reconcile failed: {exc}")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global loop_ref
    loop_ref = asyncio.get_running_loop()
    threading.Thread(target=run_reconcile, args=("startup",), daemon=True).start()
    start_watcher()
    threading.Thread(target=reconcile_loop, daemon=True).start()
    yield


app = FastAPI(title="Inception-of-Context", lifespan=lifespan)


@app.get("/status")
def get_status():
    with store_lock:
        counts = store.counts_by_path()
    return {
        "target_path": TARGET_DIR,
        "chroma_path": str(store.path),
        "embed_model": embedder.name,
        "llm_model": os.environ.get("IOC_LLM_MODEL", "none (Part 1)"),
        "watch_mode": WATCH_MODE,
        "files": len(counts),
        "chunks": sum(counts.values()),
    }


@app.get("/files")
def get_files():
    with store_lock:
        counts = store.counts_by_path()
    return [{"path": p, "chunks": c} for p, c in sorted(counts.items())]


@app.get("/events")
async def stream_events():
    q: asyncio.Queue = asyncio.Queue()
    subscribers.append(q)

    async def gen():
        try:
            # Replay the recent history first, then stream live.
            for old in list(recent_events):
                yield f"data: {json.dumps(old)}\n\n"
            while True:
                evt = await q.get()
                yield f"data: {json.dumps(evt)}\n\n"
        finally:
            subscribers.remove(q)

    return StreamingResponse(gen(), media_type="text/event-stream")


@app.get("/", response_class=HTMLResponse)
def overview():
    return """<!doctype html>
<html><head><meta charset="utf-8"><title>IoC Overview</title>
<style>
body{font:15px/1.5 system-ui,sans-serif;max-width:60rem;margin:2rem auto;padding:0 1rem}
table{border-collapse:collapse;width:100%;margin:1rem 0}
th,td{text-align:left;padding:.4rem;border-bottom:1px solid #ddd}
#feed{background:#f7f7f7;padding:.8rem;border-radius:6px;max-height:14rem;overflow:auto;font-family:monospace;font-size:.88rem}
</style></head><body>
<h1>Inception-of-Context · Overview</h1>
<p id="meta">Loading...</p>
<table><thead><tr><th>File</th><th>Chunks</th></tr></thead><tbody id="files"></tbody></table>
<h2>Live Activity Feed</h2>
<div id="feed"></div>
<script>
async function refresh(){
  const s = await (await fetch('/status')).json();
  document.getElementById('meta').textContent =
    `${s.chunks} chunks · ${s.files} files · target: ${s.target_path} · embed: ${s.embed_model} · llm: ${s.llm_model} · watch: ${s.watch_mode}`;
  const files = await (await fetch('/files')).json();
  document.getElementById('files').innerHTML =
    files.map(f => `<tr><td><code>${f.path}</code></td><td>${f.chunks}</td></tr>`).join('');
}
const feed = document.getElementById('feed');
const es = new EventSource('/events');
es.onmessage = (e) => {
  const d = JSON.parse(e.data);
  const line = document.createElement('div');
  line.textContent = `[${d.time}] ${d.action}: ${d.path} (+${d.written} / -${d.deleted} chunks)`;
  feed.prepend(line);
  refresh();
};
refresh();
</script></body></html>"""
