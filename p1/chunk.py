"""Part 1, Step 2: cut a file into small "chunks" (pieces) that can be searched.

Why chunks at all? A search engine cannot answer "where is the retry logic?"
from a whole 2000-line file. So we cut each file into logical pieces, save one
piece per database row, and search those rows. A good piece is one function, one
method, or one section of a document: big enough to make sense, small enough to
be specific.

The rules, in plain words:

1. For Python files we ask Python itself to read the file (``ast`` = the module
   Python uses to parse code). Python gives us exact start and end lines for
   every ``def`` and ``class``. That is correct for any formatting, comments,
   decorators and nested code.
2. If the file is not Python, or Python cannot parse it (broken syntax), we use
   a simple line rule (``regex`` = a text pattern). It is weaker, but it never
   crashes and it still gives usable pieces.
3. Nothing is lost. Lines that belong to no function (imports, constants,
   ``if __name__ == "__main__"``) become a "module" piece, and empty gaps are
   closed. Every non-empty line lands in exactly one piece.
4. A piece that is too long is cut again at line borders. Chroma (the database)
   and the model work better with short text.
5. Every piece has a stable, readable id: ``path/to/file.py::function_name``.
   We use the same "path" text as the scanner (``scan.rel_path``), so the file
   record and its pieces always agree.

The id does not hold a line number on purpose: when you add a blank line at the
top of a file, the id stays the same and only the stored text changes. Re-index
(Step 9) then tells us "this id changed" instead of "one id died, one was born".

Run it alone to see what it does::

    python chunk.py p1/scan.py
    python chunk.py notes.md --json
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path
from typing import Iterator, NamedTuple, Sequence
import hashlib

# Soft limit for one piece, in characters. A function longer than this is cut
# into parts. The value is tied to the embedding model (Step 3): it reads about
# 256 tokens, which is about 1000-1200 characters of code. Text past that point
# is dropped by the model, so a chunk bigger than this would lose its tail.
MAX_CHUNK_CHARS = 1200

# Line rules used when ``ast`` is not possible.
PYTHON_BLOCK = re.compile(r"^(?P<indent>\s*)(?:async\s+)?(?P<kind>def|class)\s+(?P<name>\w+)")
MARKDOWN_HEADING = re.compile(r"^#{1,6}\s+(?P<name>.+?)\s*$")


class Chunk(NamedTuple):
    """One piece of a file, ready to be stored in Chroma.

    ``id``       unique text, used as the Chroma row id
    ``path``     file path relative to the project root, with "/" separators
    ``name``     function, class, method or section name, for humans
    ``kind``     "function", "method", "class", "module" or "block"
    ``start_line`` / ``end_line``  1-based, inclusive, for "jump to line"
    ``text``     the piece itself, exactly as it is in the file
    """

    id: str
    path: str
    name: str
    kind: str
    start_line: int
    end_line: int
    text: str
    hash: str


# A range is "first line, last line, name, kind". Ranges are what we calculate
# first; text and ids come later. This keeps the two halves easy to test.
Range = tuple[int, int, str, str]


def _node_start(node: ast.AST) -> int:
    """First line of a def/class, including decorators (``@app.route``).

    ``node.lineno`` points at the ``def`` line, not at the ``@`` line, so we
    look at the decorators too and take the smallest number.
    """
    start = node.lineno
    for decorator in getattr(node, "decorator_list", ()):
        start = min(start, decorator.lineno)
    return start


def _class_ranges(node: ast.ClassDef) -> list[Range]:
    """A class becomes one piece per method, plus one piece for its own header.

    The header holds the docstring and the class attributes, the part before the
    first method. Methods are not repeated inside the class piece: each line
    lives in exactly one piece.
    """
    methods = [
        item
        for item in node.body
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    if not methods:
        return [(_node_start(node), node.end_lineno, node.name, "class")]

    first_method = _node_start(methods[0])
    pieces: list[Range] = []
    if first_method > node.lineno:  # there is a header to keep
        pieces.append((_node_start(node), first_method - 1, node.name, "class"))
    for method in methods:
        pieces.append(
            (_node_start(method), method.end_lineno, f"{node.name}.{method.name}", "method")
        )
    return pieces


def _python_ranges(tree: ast.Module) -> list[Range]:
    """Walk the top level of a parsed Python file and list its pieces.

    We look only at the top level (``tree.body``) because a nested function is
    already inside its parent's piece. One line, one piece, no duplicates.
    """
    pieces: list[Range] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            pieces.append((_node_start(node), node.end_lineno, node.name, "function"))
        elif isinstance(node, ast.ClassDef):
            pieces.extend(_class_ranges(node))
    return pieces


def _fill_gaps(lines: Sequence[str], pieces: list[Range], name: str) -> list[Range]:
    """Add a piece for every run of lines that no other piece covers.

    Imports, constants, ``try/except`` around an import and ``if __name__``
    blocks are not functions, so without this step their text would never be
    indexed. Empty lines do not need a piece, so gaps with only spaces are
    dropped.
    """
    pieces = sorted(pieces, key=lambda piece: piece[0])
    result: list[Range] = []
    cursor = 1  # first line that is not covered yet
    for start, end, piece_name, kind in pieces:
        if start > cursor:
            _add_gap(result, lines, cursor, start - 1, name)
        result.append((start, end, piece_name, kind))
        cursor = max(cursor, end + 1)
    if cursor <= len(lines):
        _add_gap(result, lines, cursor, len(lines), name)
    return result


def _add_gap(result: list[Range], lines: Sequence[str], start: int, end: int, name: str) -> None:
    text = "\n".join(lines[start - 1 : end])
    if text.strip():
        result.append((start, end, name, "module"))


def _regex_ranges(
    lines: Sequence[str], pattern, default_kind: str
) -> list[Range]:
    """Line-rule fallback, used for other languages and for broken Python.

    If the pattern matches lines, each match starts a piece that runs until the
    line before the next match. If nothing matches, blank lines separate the
    pieces instead: that works for prose (``.md``, ``.txt``) and for config.
    """
    starts: list[tuple[int, str]] = []
    for number, line in enumerate(lines, start=1):
        match = pattern.match(line) if pattern else None
        if match:
            starts.append((number, match.groupdict().get("name") or f"line{number}"))

    if not starts:
        return _blank_line_ranges(lines)

    pieces: list[Range] = []
    for index, (start, name) in enumerate(starts):
        end = starts[index + 1][0] - 1 if index + 1 < len(starts) else len(lines)
        pieces.append((start, end, name.strip()[:60], default_kind))
    return pieces


def _blank_line_ranges(lines: Sequence[str]) -> list[Range]:
    """Split text on empty lines: one paragraph = one piece (start of fallback)."""
    pieces: list[Range] = []
    start = None
    for number, line in enumerate(lines, start=1):
        if line.strip():
            if start is None:
                start = number
        elif start is not None:
            pieces.append((start, number - 1, f"lines {start}-{number - 1}", "block"))
            start = None
    if start is not None:
        pieces.append((start, len(lines), f"lines {start}-{len(lines)}", "block"))
    return pieces


def _split_long(
    lines: Sequence[str], start: int, end: int, max_chars: int
) -> list[tuple[int, int]]:
    """Cut one range into parts of at most ``max_chars``, always on line borders."""
    parts: list[tuple[int, int]] = []
    part_start = start
    used = 0
    for number in range(start, end + 1):
        width = len(lines[number - 1]) + 1  # +1 for the newline
        if used + width > max_chars and number > part_start:
            parts.append((part_start, number - 1))
            part_start = number
            used = 0
        used += width
    parts.append((part_start, end))
    return parts


def _make_chunks(rel: str, lines: Sequence[str], pieces: list[Range], max_chars: int) -> list[Chunk]:
    """Turn ranges into ``Chunk`` objects with text and a unique id."""
    chunks: list[Chunk] = []
    for start, end, name, kind in pieces:
        for part_start, part_end in _split_long(lines, start, end, max_chars):
            text = "\n".join(lines[part_start - 1 : part_end])
            if not text.strip():
                continue
            chunks.append(
                Chunk(
                    id="",  # filled in below, all ids must be unique
                    path=rel,
                    name=name,
                    kind=kind,
                    start_line=part_start,
                    end_line=part_end,
                    text=text,
                    # Content hash of the body only: line numbers may move when
                    # the text does not change, so the diff must not look at them.
                    hash=hashlib.sha256(text.encode("utf-8")).hexdigest(),
                )
            )
    return _with_ids(chunks)


def _with_ids(chunks: list[Chunk]) -> list[Chunk]:
    """Give every chunk ``path::name`` as id, and ``#2``, ``#3`` if repeated.

    A long function that was cut in two has one name, so the second part gets
    ``#2``. The same happens for two functions with the same name in one file.
    """
    counts: dict[str, int] = {}
    result: list[Chunk] = []
    for chunk in chunks:
        base = f"{chunk.path}::{chunk.name}"
        counts[base] = counts.get(base, 0) + 1
        number = counts[base]
        result.append(chunk._replace(id=base if number == 1 else f"{base}#{number}"))
    return result


def chunk_text(rel: str, text: str, *, max_chars: int = MAX_CHUNK_CHARS) -> list[Chunk]:
    """Cut ``text`` into chunks. ``rel`` is the file path used in every id.

    Order of attempts: Python parser, then line rule, then paragraphs. The first
    one that works is used, so this function always returns something.
    """
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    if not text.strip():
        return []

    if rel.lower().endswith(".py"):
        try:
            tree = ast.parse(text, filename=rel)
        except (SyntaxError, ValueError):
            # Broken Python (unfinished edit, wrong Python version). Do not
            # fail the whole index because of one file.
            pieces = _regex_ranges(lines, PYTHON_BLOCK, "block")
            pieces = _fill_gaps(lines, pieces, "module")
        else:
            pieces = _fill_gaps(lines, _python_ranges(tree), "module")
    elif rel.lower().endswith((".md", ".markdown")):
        pieces = _fill_gaps(lines, _regex_ranges(lines, MARKDOWN_HEADING, "section"), "intro")
    else:
        pieces = _regex_ranges(lines, None, "block")

    return _make_chunks(rel, lines, pieces, max_chars)


def chunk_file(rel: str, path: str | Path, *, max_chars: int = MAX_CHUNK_CHARS) -> list[Chunk]:
    """Read one file from disk and cut it. Undecodable bytes are replaced, not fatal."""
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    return chunk_text(rel, text, max_chars=max_chars)


def iter_chunks(entries, *, max_chars: int = MAX_CHUNK_CHARS) -> Iterator[Chunk]:
    """Cut every scanner result, one file at a time.

    ``entries`` is anything with ``.path`` and ``.rel``: that is exactly what
    ``scan.scan()`` returns, so no import is needed between the two files.
    A file that disappears between scan and read is skipped, not fatal.
    """
    for entry in entries:
        try:
            yield from chunk_file(entry.rel, entry.path, max_chars=max_chars)
        except OSError as exc:
            print(f"warning: cannot read {entry.rel}: {exc}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Show the chunks of one file.")
    parser.add_argument("file")
    parser.add_argument("--rel", help="path to use in chunk ids (default: the given path)")
    parser.add_argument("--max-chars", type=int, default=MAX_CHUNK_CHARS)
    parser.add_argument("--json", action="store_true", help="print full chunk text as JSON")
    args = parser.parse_args(argv)

    rel = args.rel or Path(args.file).as_posix()
    try:
        chunks = chunk_file(rel, args.file, max_chars=args.max_chars)
    except OSError as exc:
        print(f"cannot read {args.file}: {exc}", file=sys.stderr)
        return 2

    if args.json:
        json.dump([chunk._asdict() for chunk in chunks], sys.stdout, indent=2)
        sys.stdout.write("\n")
        return 0

    for chunk in chunks:
        preview = chunk.text.strip().splitlines()[0][:70]
        print(f"{chunk.id}  [{chunk.kind} L{chunk.start_line}-{chunk.end_line}]  {preview}")
    print(f"-- {len(chunks)} chunks --")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
