"""Part 1, Step 6: keep the index fresh while you edit (watch, with polling).

Two ways to notice that a file changed:

``events``  the operating system tells us "this file was written". It needs the
            ``watchdog`` library, which is optional. It is fast and exact.
``poll``    we look at the tree every few seconds and compare size and
            modification time with the last look. It needs nothing and works in
            every container. It is the fallback, and the default.

Both modes end in the same place: a debounced call to ``index.index()``. One
writer, one code path, so the watcher and the command line can never disagree.
``index`` is already incremental, so a call where nothing changed costs one walk
of the tree and no model work.

Two traps this file avoids on purpose:

1. The data folder is passed as an excluded path, so writing a row into Chroma
   never triggers another index run. That loop would never stop.
2. Editors save a file three or four times in one second (write temp file,
   rename it, write again). We wait ``debounce`` seconds of quiet before we
   index, so one save means one run.

Polling reads only ``size`` and ``mtime`` (``sniff_binary=False``), never the
file body: a look every 2 seconds must stay cheap. The real index run does the
full safety check on the files it decides to read.

Usage::

    python watch.py /path/to/repo                 # events if watchdog, else poll
    python watch.py /path/to/repo --poll          # force the fallback
    python watch.py /path/to/repo --interval 5    # slower looks
"""

from __future__ import annotations

import argparse
import logging
import os
import queue
import sys
import time
from typing import Sequence

import index as indexer
import scan

logger = logging.getLogger("ioc.watch")

POLL_INTERVAL = 2.0  # seconds between two looks at the tree
DEBOUNCE = 0.5  # seconds of quiet before we index a burst of writes


class Watcher:
    """Index on start, then re-index after every burst of changes."""

    def __init__(
        self,
        target: str = ".",
        *,
        data_dir: str = indexer.DEFAULT_DATA_DIR,
        interval: float = POLL_INTERVAL,
        debounce: float = DEBOUNCE,
        embedder=None,
        store=None,
        exclude: Sequence[str] = (),
    ) -> None:
        self.root = os.path.realpath(target)
        if not os.path.isdir(self.root):
            raise NotADirectoryError(f"not a directory: {target}")
        self.data_dir = os.path.realpath(data_dir)
        self.interval = interval
        self.debounce = debounce
        self.embedder = embedder
        self.store = store
        # The data folder first, then any extra folder from -x. Both lists are
        # resolved once, because a poll runs often.
        self.excludes = [self.data_dir, *(os.path.realpath(path) for path in exclude)]
        self.snapshot = self._snapshot()

    # -- polling ---------------------------------------------------------

    def _snapshot(self) -> dict[str, tuple[int, int]]:
        """``{rel path: (size, mtime_ns)}`` for every file we would index.

        Same rules as the index run (``scan.iter_scan``): skip dirs, hidden
        files, the data folder, symlinks, big files. Only the null-byte probe is
        off, because that reads the file and a poll must stay cheap.
        """
        return {
            entry.rel: (entry.size, entry.mtime_ns)
            for entry in scan.iter_scan(
                self.root, exclude_paths=self.excludes, sniff_binary=False
            )
        }

    def poll_round(self) -> list[str]:
        """Compare the tree with the last look. Return what changed or left."""
        current = self._snapshot()
        changed = sorted(
            rel for rel, stamp in current.items() if self.snapshot.get(rel) != stamp
        )
        removed = sorted(set(self.snapshot) - set(current))
        self.snapshot = current
        return changed + removed

    # -- the one write path ----------------------------------------------

    def flush(self) -> indexer.Report:
        """Run the incremental index once and report what it did."""
        report = indexer.index(
            self.root,
            data_dir=self.data_dir,
            embedder=self.embedder,
            store=self.store,
            exclude=self.excludes,
        )
        logger.info(
            "indexed %d, removed %d, unchanged %d, %d chunks (%.2fs)",
            report.indexed,
            report.removed,
            report.unchanged,
            report.chunks_written,
            report.seconds,
        )
        return report

    # -- events (optional) -----------------------------------------------

    def _start_observer(self, changes: "queue.Queue[str]"):
        """Start a watchdog observer, or return None when watchdog is absent."""
        try:
            from watchdog.events import FileSystemEventHandler
            from watchdog.observers import Observer
        except ImportError:
            logger.info("watchdog is not installed; using polling")
            return None

        root, data_dir = self.root, self.excludes

        class Handler(FileSystemEventHandler):
            def on_any_event(self, event) -> None:
                # "opened" and "closed_no_write" are not edits.
                if event.event_type in {"opened", "closed_no_write"}:
                    return
                for raw in (getattr(event, "dest_path", None), event.src_path):
                    if not raw:
                        continue
                    # Same rules as the scanner. This is the line that keeps the
                    # Chroma folder out of the index.
                    ok, _reason = scan.is_indexable(raw, root, exclude_paths=[data_dir])
                    if ok:
                        changes.put(raw)
                        return

        observer = Observer()
        observer.schedule(Handler(), root, recursive=True)
        observer.start()
        return observer

    # -- main loop -------------------------------------------------------

    def run(self, rounds: int | None = None, events: bool | None = None) -> list[indexer.Report]:
        """Index, then wait for changes and index again.

        ``rounds`` limits how many waits happen (``None`` = forever). It only
        exists so a test can stop the loop. ``events`` forces one mode.
        """
        reports = [self.flush()]
        if rounds is not None and rounds <= 0:
            return reports

        changes: "queue.Queue[str]" = queue.Queue()
        observer = None if events is False else self._start_observer(changes)
        if events is True and observer is None:
            raise RuntimeError("watchdog is not installed, so --events cannot run")

        waits = 0
        try:
            while rounds is None or waits < rounds:
                if observer is not None:
                    try:
                        changes.get(timeout=self.interval)
                    except queue.Empty:
                        continue
                    # Keep taking events until the writer is quiet.
                    while True:
                        try:
                            changes.get(timeout=self.debounce)
                        except queue.Empty:
                            break
                else:
                    time.sleep(self.interval)
                    if not self.poll_round():
                        waits += 1
                        continue
                    time.sleep(self.debounce)  # let the write finish
                    self.poll_round()  # fresh baseline after the write
                waits += 1
                reports.append(self.flush())
        except KeyboardInterrupt:
            print()  # a clean new line after ^C
        finally:
            if observer is not None:
                observer.stop()
                observer.join(timeout=5)
        return reports


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Re-index a folder when its files change.")
    parser.add_argument("target", nargs="?", default=".", help="folder to watch (default: .)")
    parser.add_argument("--data-dir", default=indexer.DEFAULT_DATA_DIR, help="where the database lives")
    parser.add_argument("--interval", type=float, default=POLL_INTERVAL, help="seconds between looks")
    parser.add_argument("--debounce", type=float, default=DEBOUNCE, help="quiet seconds before indexing")
    parser.add_argument(
        "-x",
        "--exclude",
        action="append",
        default=[],
        metavar="PATH",
        help="also ignore this path (can be repeated)",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--poll", dest="events", action="store_false", help="force polling")
    mode.add_argument("--events", dest="events", action="store_true", help="force OS events")
    parser.set_defaults(events=None)
    parser.add_argument("--rounds", type=int, default=None, help="stop after N waits (testing)")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        watcher = Watcher(
            args.target,
            data_dir=args.data_dir,
            interval=args.interval,
            debounce=args.debounce,
            exclude=args.exclude,
        )
    except NotADirectoryError as exc:
        print(exc, file=sys.stderr)
        return 2

    try:
        reports = watcher.run(rounds=args.rounds, events=args.events)
    except (indexer.EmbedderUnavailable, RuntimeError) as exc:
        print(exc, file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print()
        return 0
    return 1 if any(report.failed for report in reports) else 0


if __name__ == "__main__":
    raise SystemExit(main())
