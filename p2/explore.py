"""Part 2, Step 1: read the index back out (one file, or every chunk page by page).

Part 1 writes rows into Chroma. This file only reads them. It is used by:

``GET /file?path=...``   the file text from disk plus the line range of each of
                         its chunks (the Files tab draws these in the gutter)
``GET /chunks``          every row of the collection, one page at a time (the
                         ChromaDB Explorer tab)

Every function takes the Part 1 ``ChromaStore`` as an argument: Part 2 never
opens its own Chroma client. The server passes in the one that the watcher
uses.
"""

from __future__ import annotations

import os

MAX_PAGE = 200  # biggest page /chunks returns in one call


def collection(store):
    """The Chroma collection behind Part 1's ``ChromaStore``.

    Part 1 keeps it in ``store._collection``. Part 2 needs reads that Part 1
    does not offer (rows by path with metadata, pages of rows, all documents),
    so this is the one place that reaches inside.
    """
    return store._collection


def chunk_ranges(store, rel: str) -> list[dict]:
    """Every chunk of one file: id, name, kind and line range, top to bottom."""
    found = collection(store).get(where={"path": rel}, include=["metadatas"])
    rows = [
        {
            "id": row_id,
            "name": meta.get("name", ""),
            "kind": meta.get("kind", ""),
            "start_line": int(meta.get("start_line", 0)),
            "end_line": int(meta.get("end_line", 0)),
        }
        for row_id, meta in zip(found.get("ids") or [], found.get("metadatas") or [])
    ]
    return sorted(rows, key=lambda row: row["start_line"])


def safe_path(target_dir: str, rel: str) -> str | None:
    """Absolute path of ``rel`` inside the target, or None if it points outside.

    ``realpath`` resolves ``..`` and symlinks first, so ``../../etc/passwd`` or a
    link out of the tree is refused. The API only shows files of the target.
    """
    root = os.path.realpath(target_dir)
    full = os.path.realpath(os.path.join(root, rel))
    if full != root and full.startswith(root + os.sep):
        return full
    return None


def file_view(store, target_dir: str, rel: str) -> dict | None:
    """The file text plus its chunk ranges. None when the file does not exist."""
    full = safe_path(target_dir, rel)
    if full is None or not os.path.isfile(full):
        return None
    with open(full, encoding="utf-8", errors="replace") as handle:
        content = handle.read()
    return {
        "path": rel,
        "lines": len(content.splitlines()),
        "content": content,
        "chunks": chunk_ranges(store, rel),
    }


def list_chunks(store, offset: int = 0, limit: int = 50) -> dict:
    """One page of rows: id, metadata and text. ``total`` says how many exist."""
    offset = max(0, offset)
    limit = max(1, min(limit, MAX_PAGE))
    page = collection(store).get(
        include=["documents", "metadatas"], offset=offset, limit=limit
    )
    items = [
        {"id": row_id, **(meta or {}), "text": text or ""}
        for row_id, meta, text in zip(
            page.get("ids") or [], page.get("metadatas") or [], page.get("documents") or []
        )
    ]
    return {"total": store.count(), "offset": offset, "limit": limit, "items": items}
