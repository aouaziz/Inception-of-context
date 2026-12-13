"""Part 3, step 3: write a patch to disk atomically, and undo it exactly.

Three functions:

``snapshot()``  BEFORE writing: for every file the patch touches, keep its bytes,
                mode and times, or "did not exist". Also note the folders that a
                create will make, so undo can remove them.
``apply()``     two phases:
                  1. prepare: write each new content to ``<file>.ioc.tmp``
                  2. commit:  only when every tmp is ready, ``os.replace`` each
                     tmp onto its file, then delete the files to delete
                ``os.replace`` is atomic on one filesystem: a file is either the
                old one or the new one, never half written. Whatever happens, no
                ``.ioc.tmp`` is left behind (``finally``).
``restore()``   put every snapshotted file back: same bytes, same mode, same
                times; remove what did not exist; remove the folders a create
                made. Byte-for-byte the state before ``apply()``.

Why restore the times too: Part 1's manifest remembers size + mtime. With the
same mtime back, the indexer sees "unchanged" and does no work after a rollback.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

import explore  # Part 2: safe_path()
from scan import TEMP_SUFFIX  # Part 1: ".ioc.tmp", which the indexer already skips


@dataclass
class Saved:
    """One file as it was before the patch. ``data`` is None: it did not exist."""

    full: str
    data: bytes | None
    mode: int = 0
    atime_ns: int = 0
    mtime_ns: int = 0


@dataclass
class Snapshot:
    files: dict[str, Saved] = field(default_factory=dict)  # rel path -> Saved
    new_dirs: list[str] = field(default_factory=list)  # folders a create will make

    def add(self, other: "Snapshot") -> None:
        """Merge ``other`` in, keeping the OLDEST state of each file.

        The loop keeps one Snapshot for "the state before the loop started":
        attempt 2 may touch a file attempt 1 did not, so the snapshots add up.
        """
        for rel, saved in other.files.items():
            self.files.setdefault(rel, saved)
        for folder in other.new_dirs:
            if folder not in self.new_dirs:
                self.new_dirs.append(folder)


def _full(target_dir: str, rel: str) -> str:
    full = explore.safe_path(target_dir, rel)
    if full is None:  # sanity_check refuses this first; this is a second lock
        raise ValueError(f"path outside the target: {rel}")
    return full


def snapshot(target_dir: str, rels: list[str]) -> Snapshot:
    """The current state of every path in ``rels``, before any write."""
    snap = Snapshot()
    root = os.path.realpath(target_dir)
    for rel in rels:
        full = _full(target_dir, rel)
        if os.path.isfile(full):
            info = os.stat(full)
            with open(full, "rb") as handle:
                snap.files[rel] = Saved(full, handle.read(), info.st_mode, info.st_atime_ns, info.st_mtime_ns)
        else:
            snap.files[rel] = Saved(full, None)
            folder = os.path.dirname(full)
            while folder != root and not os.path.exists(folder):
                if folder not in snap.new_dirs:
                    snap.new_dirs.append(folder)  # deepest first
                folder = os.path.dirname(folder)
    return snap


def apply(patch, target_dir: str) -> None:
    """Write ``patch``: every tmp first, then all the renames and deletes."""
    ready: list[tuple[str, str]] = []  # (tmp, final)
    try:
        # Phase 1: prepare. Nothing the project can see has changed yet.
        for change in patch.files:
            if change.op == "delete":
                continue
            full = _full(target_dir, change.path)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            tmp = full + TEMP_SUFFIX
            ready.append((tmp, full))
            with open(tmp, "w", encoding="utf-8") as handle:
                handle.write(change.content)
            if os.path.isfile(full):
                os.chmod(tmp, os.stat(full).st_mode)  # keep the file's mode (e.g. +x)

        # Phase 2: commit. Every tmp is ready: swap them in, then delete.
        for tmp, full in ready:
            os.replace(tmp, full)
        for change in patch.files:
            if change.op == "delete":
                os.remove(_full(target_dir, change.path))
    finally:
        for tmp, _ in ready:  # a crash in phase 1 or 2 leaves no .ioc.tmp
            if os.path.exists(tmp):
                os.remove(tmp)


def restore(snap: Snapshot, target_dir: str) -> None:
    """Put every file of ``snap`` back exactly as it was."""
    for saved in snap.files.values():
        tmp = saved.full + TEMP_SUFFIX
        if os.path.exists(tmp):
            os.remove(tmp)
        if saved.data is None:  # it did not exist: remove it
            if os.path.isfile(saved.full):
                os.remove(saved.full)
            continue
        os.makedirs(os.path.dirname(saved.full), exist_ok=True)
        with open(tmp, "wb") as handle:  # same atomic swap as apply()
            handle.write(saved.data)
        os.chmod(tmp, saved.mode)
        os.replace(tmp, saved.full)
        os.utime(saved.full, ns=(saved.atime_ns, saved.mtime_ns))
    for folder in snap.new_dirs:  # deepest first; only if a create left it empty
        if os.path.isdir(folder) and not os.listdir(folder):
            os.rmdir(folder)
