"""Part 1, Step 7: the Overview page (a small local web page for the index).

Why a page? The project asks for a view of the index that a person can read:
how many files, how many chunks, which model, when it ran last, and a search
box. A page is easier to show in the demo than a wall of console text.

No framework: ``http.server`` is part of Python. That keeps the container
small and gives us one less thing to explain. It is also local only: the
default address is ``127.0.0.1``, so no other machine can open it. Inside a
container you pass ``--host 0.0.0.0`` and publish the port.

Three routes:

``/``              counts, the file table, the search box
``/search?q=...``  the closest chunks (same code as ``search.py``)
``/status.json``   the same numbers as JSON, for a script or a check

What "healthy" means here: the manifest says a file has N chunks, and the store
has M rows for it. When N is not M, a run stopped in the middle. The page shows
that in red instead of hiding it. It never scans the whole tree: a page load
must stay fast, and the manifest plus the store already know the answer.
"""

from __future__ import annotations

import argparse
import html
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import NamedTuple
from urllib.parse import parse_qs, urlparse

import search as search_module
from embed import EmbedderUnavailable, get_embedder
from store import DEFAULT_DATA_DIR, ChromaStore, Manifest


class FileRow(NamedTuple):
    """One file, as the page shows it."""

    path: str
    rows: int  # rows the store has for this path
    expected: int  # chunks the manifest recorded
    size: int
    model: str

    @property
    def healthy(self) -> bool:
        return self.rows == self.expected


class State(NamedTuple):
    """Everything the page needs, collected in one place."""

    data_dir: str
    model: str
    updated: str
    rows: list[FileRow]
    chunks: int

    @property
    def files(self) -> int:
        return len(self.rows)

    @property
    def healthy(self) -> bool:
        return all(row.healthy for row in self.rows)


def collect_state(data_dir: str, store) -> State:
    """Read the manifest and the store, and join them by relative path."""
    manifest = Manifest(data_dir).load()
    counts = store.counts_by_path()

    rows = [
        FileRow(
            path=rel,
            rows=counts.get(rel, 0),
            expected=int(record.get("chunks", 0)),
            size=int(record.get("size", 0)),
            model=str(record.get("model", "")),
        )
        for rel, record in sorted(manifest.files.items())
    ]
    # Rows the manifest does not know: a deleted manifest, or an old run. Show
    # them, do not hide them.
    for rel, count in sorted(counts.items()):
        if rel not in manifest.files:
            rows.append(FileRow(path=rel, rows=count, expected=0, size=0, model=""))

    return State(
        data_dir=data_dir,
        model=manifest.model,
        updated=manifest.updated,
        rows=rows,
        chunks=sum(counts.values()),
    )


def _page(title: str, body: str) -> str:
    """One HTML shell for every page. CSS stays tiny on purpose."""
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<style>
 body {{ font: 15px/1.5 system-ui, sans-serif; margin: 2rem auto; max-width: 64rem; padding: 0 1rem; color: #1b1b1b; }}
 h1 {{ font-size: 1.3rem; margin-bottom: .2rem; }}
 p.note {{ color: #666; margin-top: 0; }}
 table {{ border-collapse: collapse; width: 100%; font-size: .92rem; }}
 th, td {{ text-align: left; padding: .35rem .5rem; border-bottom: 1px solid #e5e5e5; }}
 td.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
 code {{ background: #f4f4f4; padding: .1rem .3rem; border-radius: 3px; }}
 .ok {{ color: #2e7d32; }} .bad {{ color: #c62828; font-weight: 600; }}
 form {{ display: flex; gap: .5rem; margin: 1.2rem 0; }}
 input[type=text] {{ flex: 1; padding: .5rem; font-size: 1rem; border: 1px solid #ccc; border-radius: 4px; }}
 button {{ padding: .5rem 1rem; font-size: 1rem; border: 0; border-radius: 4px; background: #1b1b1b; color: #fff; cursor: pointer; }}
 ol {{ padding-left: 1.2rem; }} li {{ margin-bottom: .8rem; }}
 pre {{ white-space: pre-wrap; margin: .2rem 0 0; color: #555; font-size: .86rem; }}
</style>
</head>
<body>
{body}
</body>
</html>
"""


def render_index(state: State, query: str = "", note: str = "") -> str:
    """The Overview page: counts first, then one row per file."""
    status = "all files match the manifest" if state.healthy else "some files do not match"
    css = "ok" if state.healthy else "bad"
    body = [
        "<h1>Inception-of-Context &middot; index overview</h1>",
        f'<p class="note">{html.escape(state.model or "no model yet")} &middot; '
        f"{state.chunks} chunks &middot; {state.files} files &middot; "
        f'last run {html.escape(state.updated or "never")} &middot; '
        f'<span class="{css}">{status}</span></p>',
        '<form action="/search" method="get">',
        f'<input type="text" name="q" value="{html.escape(query)}" '
        'placeholder="where is the retry logic?">',
        '<button type="submit">Search</button>',
        "</form>",
    ]
    if note:
        body.append(f"<p>{html.escape(note)}</p>")
    if not state.rows:
        body.append("<p>No files indexed yet. Run <code>python index.py .</code> first.</p>")
        return _page("IoC index", "\n".join(body))

    body.append("<table><tr><th>file</th><th>chunks</th><th>rows</th><th>size</th><th></th></tr>")
    for row in state.rows:
        mark = '<span class="ok">ok</span>' if row.healthy else '<span class="bad">mismatch</span>'
        body.append(
            f"<tr><td><code>{html.escape(row.path)}</code></td>"
            f'<td class="num">{row.expected}</td>'
            f'<td class="num">{row.rows}</td>'
            f'<td class="num">{row.size}</td>'
            f"<td>{mark}</td></tr>"
        )
    body.append("</table>")
    return _page("IoC index", "\n".join(body))


def render_search(query: str, hits: list) -> str:
    """The result page: one block per hit, best first, with path and lines."""
    body = [
        "<h1>Search</h1>",
        f'<p class="note">{html.escape(query)} &middot; {len(hits)} result(s) '
        '&middot; <a href="/">back to the overview</a></p>',
        '<form action="/search" method="get">',
        f'<input type="text" name="q" value="{html.escape(query)}">',
        '<button type="submit">Search</button>',
        "</form>",
    ]
    if not hits:
        body.append("<p>No chunk is close to that question.</p>")
    else:
        body.append("<ol>")
        for hit in hits:
            body.append(
                f"<li><code>{html.escape(hit.location)}</code> "
                f"&middot; score {hit.score:.3f} &middot; {html.escape(hit.kind)} "
                f"{html.escape(hit.name)}"
                f"<pre>{html.escape(hit.text[:600])}</pre></li>"
            )
        body.append("</ol>")
    return _page("IoC search", "\n".join(body))


def status_payload(state: State) -> dict:
    """The JSON version of the page, for scripts and for the final check."""
    return {
        "data_dir": state.data_dir,
        "model": state.model,
        "updated": state.updated,
        "files": state.files,
        "chunks": state.chunks,
        "healthy": state.healthy,
        "rows": [
            {
                "path": row.path,
                "chunks": row.expected,
                "rows": row.rows,
                "size": row.size,
                "healthy": row.healthy,
            }
            for row in state.rows
        ],
    }


def make_server(
    data_dir: str,
    store,
    *,
    host: str = "127.0.0.1",
    port: int = 8000,
    embedder=None,
    top: int = 8,
) -> ThreadingHTTPServer:
    """Build (not start) the server. Tests use port 0 to get a free port."""
    lookup = {"embedder": embedder}  # filled on the first search, then reused

    class Handler(BaseHTTPRequestHandler):
        server_version = "IoC/1.0"

        def do_GET(self) -> None:  # noqa: N802 (name comes from http.server)
            parsed = urlparse(self.path)
            try:
                if parsed.path == "/":
                    state = collect_state(data_dir, store)
                    self._send(render_index(state))
                elif parsed.path == "/status.json":
                    self._send_json(status_payload(collect_state(data_dir, store)))
                elif parsed.path == "/search":
                    self._search(parsed.query)
                else:
                    self._send("<p>not found</p>", status=404)
            except EmbedderUnavailable as exc:
                self._send(f"<p>the model is not available: {html.escape(str(exc))}</p>", status=503)
            except Exception as exc:  # a broken page must not kill the server
                self._send(f"<p>error: {html.escape(str(exc))}</p>", status=500)

        def _search(self, query_string: str) -> None:
            query = (parse_qs(query_string).get("q") or [""])[0].strip()
            if not query:
                self._send(render_index(collect_state(data_dir, store), note="Type a question first."))
                return
            if lookup["embedder"] is None:
                lookup["embedder"] = get_embedder()
            hits = search_module.search(
                query, k=top, data_dir=data_dir, embedder=lookup["embedder"], store=store
            )
            self._send(render_search(query, hits))

        def _send(self, body: str, status: int = 200) -> None:
            payload = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _send_json(self, data: dict) -> None:
            payload = json.dumps(data, indent=2).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args) -> None:
            """Silence the one line per request; we log real errors instead."""

    return ThreadingHTTPServer((host, port), Handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Show the Part 1 index in a browser.")
    parser.add_argument("--data-dir", default=DEFAULT_DATA_DIR, help="where the database lives")
    parser.add_argument("--host", default="127.0.0.1", help="address to listen on")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--top", type=int, default=8, help="results per search")
    args = parser.parse_args(argv)

    try:
        store = ChromaStore(args.data_dir)
    except RuntimeError as exc:
        print(exc, file=sys.stderr)
        return 2

    state = collect_state(args.data_dir, store)
    if not state.rows:
        print("the index is empty; run: python index.py .", file=sys.stderr)

    server = make_server(
        args.data_dir, store, host=args.host, port=args.port, top=args.top
    )
    host, port = server.server_address[0], server.server_address[1]
    print(f"overview: http://{host}:{port}/  ({state.chunks} chunks, {state.files} files)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
