"""Part 1, Step 3 (second half): keep chunks and their vectors in ChromaDB.

Chroma is a database made for vectors. One row holds:

    id        text:  "p1/scan.py::skip_reason"
    document  the chunk text itself
    embedding the list of numbers from ``embed.py``
    metadata  path, name, kind, start_line, end_line  (for the Overview page
              and for showing "file:line" in an answer)

Two more things live here:

``ChromaStore``  the only file that calls the Chroma library. If Chroma changes
                 its function names tomorrow, only this file changes.
``Manifest``     a small JSON file that says "this file was indexed with this
                 size, this modification time, this model". It is not a vector
                 store, it is a cheap memory of what we already did. Without it,
                 every start would re-embed every file. It is also what makes
                 ``--dry-run`` possible: we can say what will change without
                 touching the database.

Both stores also have ``query()``: give one vector, get the closest rows back.
That is the only read a search needs, and it is the only place where the Chroma
query call lives.

Both are behind the same small set of methods, so tests can use ``MemoryStore``
instead of a real database, and the index code does not care which one it gets.
``MemoryStore`` also proves the rule "the store is never indexed": the tests mix
a fake store inside the target directory and the scanner must not see it.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from datetime import datetime, timezone
from typing import Iterable, NamedTuple, Sequence

from chunk import Chunk

# Where the database and the manifest go by default, relative to the current
# directory. One constant, used by every command, so they all agree.
DEFAULT_DATA_DIR = "data"
COLLECTION_NAME = "ioc"
MANIFEST_NAME = "manifest.json"
CHROMA_DIRNAME = "chroma"
# Chroma likes small writes. 100 rows per call is fast and keeps memory flat.
UPSERT_BATCH = 100


def _metadata(chunk: Chunk) -> dict:
    """The fields we want back from a search hit. Keep it small."""
    return {
        "path": chunk.path,
        "name": chunk.name,
        "kind": chunk.kind,
        "start_line": int(chunk.start_line),
        "end_line": int(chunk.end_line),
        "hash": chunk.hash,
    }


class Match(NamedTuple):
    """One row that a store found. ``search.py`` turns it into a ``Hit``.

    ``distance`` is a cosine distance: 0 means "same direction", 1 means
    "unrelated text". Smaller is better.
    """

    id: str
    text: str
    metadata: dict
    distance: float


class MemoryStore:
    """A dictionary that behaves like the Chroma collection. Used by the tests.

    It also shows, in ten lines, what the store promises: add or replace rows,
    delete every row of one file, count rows, count rows per file.
    """

    def __init__(self) -> None:
        self.rows: dict[str, dict] = {}

    def upsert(self, chunks: Sequence[Chunk], vectors: Sequence[Sequence[float]]) -> None:
        for chunk, vector in zip(chunks, vectors):
            self.rows[chunk.id] = {"text": chunk.text, "vector": list(vector), "metadata": _metadata(chunk)}

    def delete_path(self, rel: str) -> int:
        gone = [row_id for row_id, row in self.rows.items() if row["metadata"]["path"] == rel]
        for row_id in gone:
            del self.rows[row_id]
        return len(gone)

    def get_file_hashes(self, rel: str) -> dict[str, str]:
        return {
            row_id: str(row["metadata"].get("hash", ""))
            for row_id, row in self.rows.items()
            if row["metadata"]["path"] == rel
        }

    def delete_ids(self, ids: Sequence[str]) -> int:
        gone = 0
        for row_id in ids:
            if row_id in self.rows:
                del self.rows[row_id]
                gone += 1
        return gone

    def update_metadata(self, chunks: Sequence[Chunk]) -> None:
        for chunk in chunks:
            row = self.rows.get(chunk.id)
            if row is not None:
                row["metadata"] = _metadata(chunk)

    def count(self) -> int:
        return len(self.rows)

    def counts_by_path(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for row in self.rows.values():
            path = row["metadata"]["path"]
            counts[path] = counts.get(path, 0) + 1
        return counts

    def query(self, vector: Sequence[float], k: int = 5) -> list[Match]:
        """Brute force: compare with every row. Fine for a few thousand rows.

        Both sides are length 1, so the cosine distance is ``1 - dot product``.
        """
        matches: list[Match] = []
        for row_id, row in self.rows.items():
            distance = 1.0 - sum(a * b for a, b in zip(vector, row["vector"]))
            matches.append(Match(row_id, row["text"], dict(row["metadata"]), distance))
        matches.sort(key=lambda item: item.distance)
        return matches[: max(0, k)]


class ChromaStore:
    """The real store: a persistent Chroma collection on disk."""

    def __init__(self, data_dir: str | Path, collection_name: str = COLLECTION_NAME) -> None:
        self.data_dir = Path(data_dir)
        self.path = self.data_dir / CHROMA_DIRNAME
        self.collection_name = collection_name
        try:
            import chromadb
        except ImportError as exc:
            raise RuntimeError(
                "chromadb is not installed. Run: pip install -r requirements.txt "
                "(or: pip install chromadb)"
            ) from exc
        try:
            self.path.mkdir(parents=True, exist_ok=True)
        except PermissionError as exc:
            # The folder belongs to another user (common when the container
            # runs as a different user than the host folder). Say why, once,
            # instead of a long Python traceback.
            raise RuntimeError(
                f"cannot write {self.path}: the folder belongs to another user "
                f"(this process is uid {os.getuid()}). With Docker, run: make up "
                "(the Makefile gives the container your own user id)."
            ) from exc
        # PersistentClient = the data stays in this folder after the program
        # exits. An in-memory client would lose the index on every restart.
        self._client = chromadb.PersistentClient(path=str(self.path))
        self._collection = self._client.get_or_create_collection(
            name=collection_name,
            # cosine distance: good for text vectors that are normalized to
            # length 1 by the embedder.
            metadata={"hnsw:space": "cosine"},
        )

    def upsert(self, chunks: Sequence[Chunk], vectors: Sequence[Sequence[float]]) -> None:
        if not chunks:
            return
        for start in range(0, len(chunks), UPSERT_BATCH):
            part = list(chunks[start : start + UPSERT_BATCH])
            self._collection.upsert(
                ids=[chunk.id for chunk in part],
                embeddings=[list(vector) for vector in vectors[start : start + UPSERT_BATCH]],
                documents=[chunk.text for chunk in part],
                metadatas=[_metadata(chunk) for chunk in part],
            )

    def delete_path(self, rel: str) -> int:
        """Delete the rows of one file, so a changed file cannot leave old rows."""
        found = self._collection.get(where={"path": rel}, include=[])
        ids = list(found.get("ids") or [])
        if ids:
            self._collection.delete(ids=ids)
        return len(ids)

    def count(self) -> int:
        return self._collection.count()

    def counts_by_path(self) -> dict[str, int]:
        # Used by the Overview page and by the consistency check. page_size is
        # the Chroma name for "how many rows per request".
        counts: dict[str, int] = {}
        offset = 0
        while True:
            page = self._collection.get(include=["metadatas"], limit=500, offset=offset)
            metadatas = page.get("metadatas") or []
            if not metadatas:
                break
            for metadata in metadatas:
                path = metadata.get("path", "")
                counts[path] = counts.get(path, 0) + 1
            offset += len(metadatas)
        return counts

    def query(self, vector: Sequence[float], k: int = 5) -> list[Match]:
        """The one read a search needs: the ``k`` closest rows to ``vector``."""
        total = self.count()
        if k <= 0 or total == 0:
            return []
        result = self._collection.query(
            query_embeddings=[list(vector)],
            # Chroma warns when k is bigger than the collection, so cap it.
            n_results=min(k, total),
            include=["documents", "metadatas", "distances"],
        )
        # Chroma answers "one row of results per query vector". We sent one
        # vector, so we take the first row of each list.
        ids = (result.get("ids") or [[]])[0]
        documents = (result.get("documents") or [[]])[0]
        metadatas = (result.get("metadatas") or [[]])[0]
        distances = (result.get("distances") or [[]])[0]
        return [
            Match(row_id, text or "", dict(metadata or {}), float(distance))
            for row_id, text, metadata, distance in zip(ids, documents, metadatas, distances)
        ]
        
    def get_file_hashes(self, rel: str) -> dict[str, str]:
        """The stored hash of every row of one file, keyed by row id."""
        found = self._collection.get(where={"path": rel}, include=["metadatas"])
        ids = found.get("ids") or []
        metas = found.get("metadatas") or []
        return {cid: str(meta.get("hash", "")) for cid, meta in zip(ids, metas)}

    def delete_ids(self, ids: Sequence[str]) -> int:
        """Delete exact rows by id; returns how many were removed."""
        if not ids:
            return 0
        self._collection.delete(ids=list(ids))
        return len(ids)

    def update_metadata(self, chunks: Sequence[Chunk]) -> None:
        """Refresh metadata (line numbers) without re-embedding the text."""
        if not chunks:
            return
        self._collection.update(
            ids=[c.id for c in chunks],
            metadatas=[_metadata(c) for c in chunks],
        )


class Manifest:
    """What we already indexed: one record per file, keyed by relative path.

    The record is only four numbers and a name, so the file stays small even for
    thousands of files. It is a cache, not the truth: if it is deleted, the next
    run re-reads every file and the result is the same, only slower.
    """

    def __init__(self, data_dir: str | Path) -> None:
        self.path = Path(data_dir) / MANIFEST_NAME
        self.model = ""
        self.updated = ""  # ISO time of the last save, shown on the Overview page
        self.files: dict[str, dict] = {}

    def load(self) -> "Manifest":
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except FileNotFoundError:
            return self
        except (OSError, ValueError):
            # A broken manifest only costs time, never data: start from empty.
            return self
        self.model = data.get("model", "")
        self.updated = data.get("updated", "")
        self.files = data.get("files", {})
        return self

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "model": self.model,
            "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "files": self.files,
        }
        self.updated = payload["updated"]
        # Write a temp file, then swap it in: if the program dies in the middle,
        # the old manifest is still complete. A half-written JSON is worse than
        # no file at all.
        temporary = self.path.with_suffix(".tmp")
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=1, sort_keys=True)
        os.replace(temporary, self.path)

    def unchanged(self, rel: str, size: int, mtime_ns: int, model: str) -> bool:
        """True when the file and the model are the same as last time.

        We compare size and modification time instead of the content: it is one
        number from the filesystem, no read, no hash. The one blind spot is a
        file edited twice inside the same clock tick with the same length; that
        is rare, and ``--rebuild`` always fixes it.
        """
        record = self.files.get(rel)
        return bool(record) and (
            record.get("size") == size
            and record.get("mtime_ns") == mtime_ns
            and record.get("model") == model
        )

    def set(self, rel: str, size: int, mtime_ns: int, chunks: int, model: str) -> None:
        self.files[rel] = {
            "size": int(size),
            "mtime_ns": int(mtime_ns),
            "chunks": int(chunks),
            "model": model,
        }

    def remove(self, rel: str) -> None:
        self.files.pop(rel, None)

    def paths(self) -> set[str]:
        return set(self.files)
