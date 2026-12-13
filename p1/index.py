"""Part 1, Step 4: build the index, and keep it correct on the next run.

The four pieces come together here:

    scan.py   -> which files
    chunk.py  -> which pieces of each file
    embed.py  -> the numbers for each piece
    store.py  -> where the numbers live

The command is safe to run again. Second run on an unchanged tree does almost no
work: it lists the files, finds the same size and modification time in the
manifest, and stops. That is what the project calls an incremental index.

What it does, in order:

1. Read the manifest (what we did last time). If the manifest was made with a
   different model, every file counts as changed, because old and new vectors
   cannot be compared.
2. Scan the target, with the data folder excluded (the database is never part of
   the index, and it is never watched).
3. Files that left the tree: delete their rows, forget them.
4. Files that are new or changed: chunk them and diff against the store at
   chunk level (content hashes). New or changed chunks are embedded and
   upserted; unchanged chunks keep their vectors, only their line numbers are
   refreshed; chunks that no longer exist are deleted by id.
5. Save the manifest.

The same function is the only writer of the index. The watcher (``watch.py``)
and the first ``make index`` call both come through here, so there is one way to
write a row and one place where a bug can hide.

Order matters: delete first, then write. If the program stops in the middle, the
file is simply re-indexed next time (the manifest is still the old one). The
other order could leave a delete of new rows.

Errors on one file do not stop the run. A file that cannot be read is reported
and skipped, and its old rows stay untouched, so the index never becomes half a
file.

Usage::

    python index.py /path/to/repo                 # update the index
    python index.py /path/to/repo --dry-run       # say what would change
    python index.py /path/to/repo --rebuild       # throw the index away
    python index.py /path/to/repo -x /repo/data   # also skip another folder
    python index.py --json                        # machine-readable summary
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from typing import NamedTuple, Sequence

import chunk
import scan
from embed import Embedder, EmbedderUnavailable, get_embedder
from store import DEFAULT_DATA_DIR, ChromaStore, Manifest, MemoryStore

logger = logging.getLogger("ioc.index")
# DEFAULT_DATA_DIR ("data") lives in store.py, next to the folder names it
# controls. It is imported here so ``index.DEFAULT_DATA_DIR`` still works.


class Report(NamedTuple):
    """The numbers printed at the end. One field per question a user can ask."""

    seen: int  # files found by the scanner
    indexed: int  # files read, chunked and written in this run
    unchanged: int  # files that the manifest says are still the same
    removed: int  # files that are gone from the tree, rows deleted
    failed: int  # files that could not be read
    chunks_written: int  # rows written in this run
    chunks_deleted: int  # rows deleted in this run
    seconds: float
    dry_run: bool = False

    def as_dict(self) -> dict:
        return self._asdict()


def _read_vectors(
    embedder: Embedder, chunks: Sequence[chunk.Chunk], rel: str
) -> list[list[float]] | None:
    """Embed one file's chunks, or None if the text is empty."""
    texts = [item.text for item in chunks]
    if not texts:
        return []
    try:
        return embedder.encode(texts)
    except EmbedderUnavailable:
        # No model at all: every other file would fail the same way.
        raise
    except Exception as exc:  # out of memory, bad text, ...
        logger.error("cannot embed %s: %s", rel, exc)
        return None


def index(
    target: str = ".",
    *,
    data_dir: str = DEFAULT_DATA_DIR,
    rebuild: bool = False,
    dry_run: bool = False,
    embedder: Embedder | None = None,
    store=None,
    max_chars: int = chunk.MAX_CHUNK_CHARS,
    exclude: Sequence[str] = (),
) -> Report:
    """Index ``target`` into ``data_dir``. Returns a ``Report``; raises only on setup.

    ``embedder`` and ``store`` can be passed in by tests. In normal use both are
    created here, and ``dry_run`` creates neither.
    """
    started = time.monotonic()
    root = os.path.realpath(target)
    if not os.path.isdir(root):
        raise NotADirectoryError(f"not a directory: {target}")

    data_path = os.path.realpath(data_dir)
    manifest = Manifest(data_path).load()

    # A model change invalidates every vector. One flag, no per-file checks.
    if embedder is None and not dry_run:
        embedder = get_embedder()
    model_name = embedder.name if embedder is not None else manifest.model
    if rebuild or (manifest.model and model_name and manifest.model != model_name):
        rebuild = True

    entries = list(
        scan.scan(
            root,
            # The data folder is always excluded. Extra paths come from -x, so
            # a folder that holds the index (``/repo/data`` in a container) is
            # never read, even when it sits inside the target.
            exclude_paths=[data_path, *(os.path.realpath(path) for path in exclude)],
        )
    )
    present = {entry.rel: entry for entry in entries}

    # The store must exist before the removal loop, or a deleted file's rows
    # would be forgotten by the manifest but stay in the database for good.
    if not dry_run and store is None:
        store = ChromaStore(data_path)

    removed = chunks_deleted = 0
    for rel in sorted(manifest.paths() - set(present)):
        if not dry_run:
            # Count the rows too, so the report (and the live feed) shows how
            # many chunks a deleted file took with it.
            chunks_deleted += store.delete_path(rel)
        manifest.remove(rel)
        removed += 1
        logger.info("removed %s", rel)

    indexed = unchanged = failed = chunks_written = 0
    for entry in sorted(entries, key=lambda item: item.rel):
        if not rebuild and manifest.unchanged(
            entry.rel, entry.size, entry.mtime_ns, model_name
        ):
            unchanged += 1
            continue
        if dry_run:
            indexed += 1
            continue

        try:
            pieces = chunk.chunk_file(entry.rel, entry.path, max_chars=max_chars)
        except OSError as exc:
            # Deleted or made unreadable between scan and read. Old rows stay;
            # the next run sees the file gone and removes them.
            logger.error("cannot read %s: %s", entry.rel, exc)
            failed += 1
            continue
        # Chunk-level diff: compare content hashes instead of deleting the
        # whole file and re-embedding it. Unchanged chunks are only re-embedded
        # never; their line numbers are refreshed without touching the vectors.
        existing = store.get_file_hashes(entry.rel)  # {chunk_id: sha256}
        new_ids = {c.id for c in pieces}

        removed_ids = [cid for cid in existing if cid not in new_ids]
        to_embed = [c for c in pieces if existing.get(c.id) != c.hash]
        unchanged_chunks = [c for c in pieces if existing.get(c.id) == c.hash]

        if to_embed:
            vectors = _read_vectors(embedder, to_embed, entry.rel)
            if vectors is None:
                # Old rows stay as they are: a search may be out of date for one
                # file, but it never returns half of it.
                failed += 1
                continue
            store.upsert(to_embed, vectors)
            chunks_written += len(to_embed)

        if unchanged_chunks:
            store.update_metadata(unchanged_chunks)  # line numbers without re-embedding

        if removed_ids:
            chunks_deleted += store.delete_ids(removed_ids)

        manifest.set(entry.rel, entry.size, entry.mtime_ns, len(pieces), model_name)
        indexed += 1
        logger.info(
            "indexed %s (%d new/changed, %d unchanged, %d removed chunks)",
            entry.rel, len(to_embed), len(unchanged_chunks), len(removed_ids),
        )

    if not dry_run:
        manifest.model = model_name
        manifest.save()

    return Report(
        seen=len(entries),
        indexed=indexed,
        unchanged=unchanged,
        removed=removed,
        failed=failed,
        chunks_written=chunks_written,
        chunks_deleted=chunks_deleted,
        seconds=round(time.monotonic() - started, 3),
        dry_run=dry_run,
    )


def _print_report(report: Report) -> None:
    verb = "would index" if report.dry_run else "indexed"
    print(
        f"{report.seen} files seen, {verb} {report.indexed}, "
        f"{report.unchanged} unchanged, {report.removed} removed, "
        f"{report.failed} failed"
    )
    if not report.dry_run:
        print(
            f"{report.chunks_written} chunks written, "
            f"{report.chunks_deleted} old chunks deleted, "
            f"{report.seconds}s"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build or update the Part 1 index.")
    parser.add_argument("target", nargs="?", default=".", help="folder to index (default: .)")
    parser.add_argument("--data-dir", default=DEFAULT_DATA_DIR, help="where the database lives")
    parser.add_argument("--rebuild", action="store_true", help="re-index every file")
    parser.add_argument("--dry-run", action="store_true", help="change nothing, only report")
    parser.add_argument("--max-chars", type=int, default=chunk.MAX_CHUNK_CHARS)
    parser.add_argument(
        "-x",
        "--exclude",
        action="append",
        default=[],
        metavar="PATH",
        help="also skip this path (can be repeated)",
    )
    parser.add_argument("--json", action="store_true")
    parser.add_argument("-q", "--quiet", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.WARNING if args.quiet else logging.INFO,
        format="%(levelname)s %(message)s",
    )
    try:
        report = index(
            args.target,
            data_dir=args.data_dir,
            rebuild=args.rebuild,
            dry_run=args.dry_run,
            max_chars=args.max_chars,
            exclude=args.exclude,
        )
    except NotADirectoryError as exc:
        print(exc, file=sys.stderr)
        return 2
    except (EmbedderUnavailable, RuntimeError) as exc:  # missing library or model
        print(exc, file=sys.stderr)
        return 2

    if args.json:
        json.dump(report.as_dict(), sys.stdout, indent=2)
        sys.stdout.write("\n")
    else:
        _print_report(report)
    return 1 if report.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
