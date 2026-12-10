"""Scanner for Part 1, Step 1: the files of a target directory worth indexing.

Same contract as the first draft, with the fixes that came out of the review:

- ``skip_reason()`` is the one place the skip rules live and it works on a
  **single path**, so the watcher (Step 7) can call the exact same rules on a
  filesystem event instead of re-implementing them. That is the difference
  between "the watcher never touches the Chroma dir" and the classic trap.
- One ``os.lstat`` per file yields symlink / regular-file / size / mtime in a
  single syscall, and only regular files are ever opened. A FIFO, socket or
  device node inside the target used to block the scanner forever in ``open()``.
- Files above ``max_bytes`` are skipped instead of being read and chunked.
- ``FileEntry`` carries ``size`` and ``mtime_ns`` so reconcile (Step 9) can do
  its cheap first pass without re-reading or re-hashing every file.
- The null-byte sniff still runs on **every** file that passes the extension
  gate (Step 1: "a second safety net even with a known extension"), so a binary
  behind a .py name is still caught. ``sniff_skip_extensions`` is an explicit
  opt-in speed knob, not the default, and ``sniff_binary=False`` disables it.
- Excluded directories are matched on normalised absolute paths without a
  ``realpath`` call per directory: the walk root is already resolved and
  ``followlinks=False`` keeps every visited dir real.
- ``rel`` is POSIX-style (forward slashes) so chunk IDs built from it are
  identical on Windows and Linux.
- A directory that cannot be listed is logged and skipped, never fatal.

Usage::

    python scan.py <target> [-x DIR ...] [--max-bytes N] [--no-sniff]
                     [--trust-text-ext] [--json] [-v]
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import stat as _stat
import sys
from typing import Iterable, Iterator, NamedTuple

logger = logging.getLogger(__name__)

# Directory names that are never walked. Hidden directories (leading dot) are
# skipped by the same rule as .git / .venv, but they are listed to be explicit.
SKIP_DIRS = frozenset(
    {
        "node_modules",
        "dist",
        "build",
        "venv",
        "__pycache__",
        "site-packages",
        "htmlcov",
        "coverage",
        ".git",
        ".venv",
        ".next",
        ".nuxt",
        ".tox",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".ipynb_checkpoints",
    }
)

TEMP_SUFFIX = ".ioc.tmp"

TEXT_EXTENSIONS = frozenset(
    {
        ".py",
        ".md",
        ".yml",
        ".yaml",
        ".json",
        ".txt",
        ".toml",
        ".cfg",
        ".ini",
        ".sh",
        ".js",
        ".ts",
        ".css",
        ".html",
        ".c",
        ".h",
        ".rs",
        ".go",
        ".sql",
        ".xml",
    }
)

# Optional speed knob only: pass this as sniff_skip_extensions to skip the
# null-byte probe for these extensions. The default is to sniff everything.
TRUSTED_TEXT_EXTENSIONS = frozenset(
    {".py", ".md", ".yml", ".yaml", ".json", ".txt", ".toml", ".cfg", ".ini", ".sh"}
)

BINARY_SNIFF_BYTES = 8192
MAX_FILE_BYTES = 2 * 1024 * 1024


class FileEntry(NamedTuple):
    """One indexable file, with the metadata reconcile needs.

    A NamedTuple rather than a dataclass: same attribute access, far cheaper to
    build, and it still unpacks like the plain tuple the first draft returned.
    """

    path: str  # absolute path
    rel: str  # POSIX-style path relative to the target root
    size: int
    mtime_ns: int


def _norm(path: str) -> str:
    """Absolute, case-normalised, no symlink resolution (cheap)."""
    return os.path.normcase(os.path.abspath(path))


def _under(path: str, parent: str) -> bool:
    return path == parent or path.startswith(parent + os.sep)


def _excluded_reason(path: str, excludes: Iterable[str]) -> str | None:
    norm = _norm(path)
    for excluded in excludes:
        if _under(norm, excluded):
            return "excluded path"
    return None


def _ext(name: str) -> str:
    return os.path.splitext(name)[1].lower()


def _name_reason(name: str, ext: str) -> str | None:
    if not name:
        return "no name"
    if name.endswith(TEMP_SUFFIX):
        return "temp file"
    if name.startswith("."):
        return "hidden file"
    if ext and ext not in TEXT_EXTENSIONS:
        return f"extension {ext}"
    return None


def _dirs_reason(path: str, root: str | None) -> str | None:
    if not root:
        return None
    try:
        rel = os.path.relpath(path, root)
    except ValueError:  # different drive on Windows
        return "outside target"
    parts = rel.split(os.sep)
    if parts[0] == os.pardir:
        return "outside target"
    for part in parts[:-1]:
        if part.startswith(".") or part in SKIP_DIRS:
            return f"skipped directory {part}"
    return None


def skip_reason(path: str, root: str | None = None, excludes: Iterable[str] = ()) -> str | None:
    """Why ``path`` must not be indexed, or ``None``. Pure path rules, no I/O.

    This is what the watcher calls for every event path (Step 7) and what the
    scanner calls for every file; there is only one copy of the rules.
    """
    name = os.path.basename(path)
    reason = _name_reason(name, _ext(name))
    if reason:
        return reason
    reason = _dirs_reason(path, root)
    if reason:
        return reason
    return _excluded_reason(path, excludes)


def is_indexable(path: str, root: str | None = None, exclude_paths: Iterable[str] = ()) -> tuple[bool, str | None]:
    """Convenience wrapper for watcher callbacks: ``(ok, reason)``."""
    excludes = [_norm(p) for p in exclude_paths]
    root_norm = os.path.realpath(root) if root else None
    reason = skip_reason(path, root_norm, excludes)
    return (reason is None, reason)


# Oversized files are skipped once per process, not on every reconcile pass.
_warned_large: set[str] = set()


def rel_path(path: str, root: str) -> str:
    """POSIX-style relative path, the one form used in chunk IDs and metadata."""
    rel = os.path.relpath(path, root)
    return rel.replace(os.sep, "/")


def _has_null_byte(path: str, size: int) -> bool:
    try:
        with open(path, "rb") as handle:
            chunk = handle.read(min(size, BINARY_SNIFF_BYTES) + 1)
    except OSError as exc:
        logger.debug("Cannot read %s: %s", path, exc)
        return True
    return b"\0" in chunk


def iter_scan(
    target: str,
    exclude_paths: Iterable[str] | None = None,
    *,
    max_bytes: int = MAX_FILE_BYTES,
    sniff_binary: bool = True,
    sniff_skip_extensions: Iterable[str] = (),
) -> Iterator[FileEntry]:
    """Yield a ``FileEntry`` for every file under ``target`` that should be indexed.

    ``exclude_paths`` must list directories that are never indexed even when they
    live inside the target (the Chroma persist dir). They are resolved once.

    ``sniff_skip_extensions`` lists extensions to trust without the null-byte
    probe (see ``TRUSTED_TEXT_EXTENSIONS``). Empty means: sniff everything that
    passed the extension gate, which is the safe default.
    """
    root = os.path.realpath(target)
    if not os.path.isdir(root):
        logger.error("Scan target is not a directory: %s", target)
        return
    excludes = tuple(_norm(p) for p in (exclude_paths or ()))
    trusted = frozenset(e.lower() for e in sniff_skip_extensions)
    root_norm = _norm(root)
    for excluded in excludes:
        if _under(root_norm, excluded):
            logger.error("Target %s is inside the excluded path %s; nothing to index", root, excluded)
            return

    def on_error(exc: OSError) -> None:
        logger.warning("Cannot list directory: %s", exc)

    for dirpath, dirnames, filenames in os.walk(
        root, topdown=True, followlinks=False, onerror=on_error
    ):
        kept = []
        for name in sorted(dirnames):
            if name.startswith(".") or name in SKIP_DIRS:
                continue
            if excludes and _excluded_reason(os.path.join(dirpath, name), excludes):
                continue
            kept.append(name)
        dirnames[:] = kept

        for name in sorted(filenames):
            path = os.path.join(dirpath, name)
            ext = _ext(name)
            reason = _name_reason(name, ext)
            if reason is None:
                reason = _excluded_reason(path, excludes) if excludes else None
            if reason is not None:
                logger.debug("Skipping %s (%s)", path, reason)
                continue

            try:
                st = os.lstat(path)
            except OSError as exc:
                logger.debug("Skipping %s: %s", path, exc)
                continue
            if _stat.S_ISLNK(st.st_mode):
                logger.debug("Skipping symlink %s", path)
                continue
            if not _stat.S_ISREG(st.st_mode):
                logger.debug("Skipping non-regular file %s", path)
                continue
            if st.st_size > max_bytes:
                if path not in _warned_large:
                    _warned_large.add(path)
                    logger.warning("Skipping %s: %d bytes exceeds limit %d", path, st.st_size, max_bytes)
                continue
            if sniff_binary and st.st_size:
                if ext not in trusted and _has_null_byte(path, st.st_size):
                    logger.debug("Skipping binary file %s", path)
                    continue

            yield FileEntry(
                path=path,
                rel=rel_path(path, root),
                size=st.st_size,
                mtime_ns=st.st_mtime_ns,
            )


def scan(
    target: str,
    exclude_paths: Iterable[str] | None = None,
    *,
    max_bytes: int = MAX_FILE_BYTES,
    sniff_binary: bool = True,
    sniff_skip_extensions: Iterable[str] = (),
) -> list[FileEntry]:
    """Eager version of :func:`iter_scan`, for callers that want the whole list."""
    return list(
        iter_scan(
            target,
            exclude_paths,
            max_bytes=max_bytes,
            sniff_binary=sniff_binary,
            sniff_skip_extensions=sniff_skip_extensions,
        )
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="List the files Part 1 should index.")
    parser.add_argument("target")
    parser.add_argument("-x", "--exclude", action="append", default=[], metavar="DIR")
    parser.add_argument("--max-bytes", type=int, default=MAX_FILE_BYTES)
    parser.add_argument("--no-sniff", dest="sniff", action="store_false")
    parser.add_argument(
        "--trust-text-ext",
        action="store_true",
        help="skip the null-byte probe for common text extensions (faster, slightly less safe)",
    )
    parser.add_argument("--json", action="store_true")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(message)s",
    )
    if not os.path.isdir(args.target):
        print(f"not a directory: {args.target}", file=sys.stderr)
        return 2
    entries = scan(
        args.target,
        args.exclude,
        max_bytes=args.max_bytes,
        sniff_binary=args.sniff,
        sniff_skip_extensions=TRUSTED_TEXT_EXTENSIONS if args.trust_text_ext else (),
    )
    if args.json:
        json.dump(
            [{"path": e.rel, "size": e.size, "mtime_ns": e.mtime_ns} for e in entries],
            sys.stdout,
            indent=2,
        )
        sys.stdout.write("\n")
    else:
        for entry in entries:
            print(entry.rel)
        print(f"-- {len(entries)} files --")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
