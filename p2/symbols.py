"""Part 2, Step 3: symbol facts, straight from the index metadata (no LLM).

A small LLM will happily say "yes, ``save_all()`` is in storage.py" when no
such function exists. Prompt wording ("do not invent") lowers the risk but does
not remove it. So symbol questions are answered by **code**, from the
metadata Part 1 already stores on every chunk: ``name``, ``kind``, ``path``,
``start_line``, ``end_line``.

Three jobs, all used by ``/ask`` (Step 5):

``detect()``          Recognise a symbol question and answer it from the
                      metadata. The LLM is not called at all.
                        "is there a function called X?"   "does X exist?"
                        "where is X defined?"             "what functions exist in file Y?"
``question_facts()``  For any other question: check every code name the
                      question mentions ("how does ``save_all`` work?") and
                      write one fact line per name for the prompt.
``unverified()``      After the LLM answered: list the code names in the
                      answer that are neither in the index nor in the given
                      context. If there is one, ``/ask`` refuses the draft.

What the index knows as a symbol: top-level functions, classes and methods
(``Class.method``), the kinds ``chunk.py`` gives through Python's ``ast``.
Nested functions are inside their parent's chunk and have no row of their own.
"""

from __future__ import annotations

import builtins
import difflib
import keyword
import re
from typing import NamedTuple

import explore

SYMBOL_KINDS = ("function", "method", "class")
# The word in the question -> the chunk kinds it means. A "function" question
# also finds methods: people say "function" for both.
KIND_WORDS = {
    "function": {"function", "method"},
    "functions": {"function", "method"},
    "method": {"method"},
    "methods": {"method"},
    "class": {"class"},
    "classes": {"class"},
    "symbol": set(SYMBOL_KINDS),
    "symbols": set(SYMBOL_KINDS),
    None: set(SYMBOL_KINDS),
}

# A code name: letters, digits, _ and dots, maybe in `backticks`, maybe with ().
_NAME = r"`?(?P<name>[A-Za-z_][\w.]*?)`?(?:\(\))?"
EXISTS_PATTERNS = [
    # is there a function called X / do we have a class named X
    re.compile(
        r"\b(?:is there|are there|do we have|does \w+ have)\s+(?:a|an|any)?\s*"
        rf"(?P<kind>function|method|class|symbol)s?\s+(?:called|named)\s+{_NAME}\s*\??\s*$",
        re.I,
    ),
    # does X exist / does the function X exist
    re.compile(rf"\bdoes\s+(?:the\s+)?(?:(?P<kind>function|method|class)\s+)?{_NAME}\s+exist", re.I),
    # where is X defined
    re.compile(rf"\bwhere\s+is\s+(?:the\s+)?(?:(?P<kind>function|method|class)\s+)?{_NAME}\s+defined", re.I),
]
# what functions exist in file Y / list the methods of JsonStorage
LIST_PATTERN = re.compile(
    r"\b(?:what|which|list|show)\b.*?\b(?P<kind>functions|methods|classes|symbols)\b"
    r".*?\b(?:in|inside|of)\s+(?:the\s+)?(?:file\s+|class\s+)?`?(?P<target>[\w./-]+?)`?\s*\??\s*$",
    re.I,
)


class Symbol(NamedTuple):
    name: str  # "JsonStorage.write"
    kind: str  # "function" | "method" | "class"
    path: str
    start_line: int
    end_line: int

    @property
    def short(self) -> str:
        """``write`` for ``JsonStorage.write``: people rarely type the class."""
        return self.name.rsplit(".", 1)[-1]

    @property
    def where(self) -> str:
        return f"{self.path}:{self.start_line}-{self.end_line}"


def load_symbols(store) -> list[Symbol]:
    """Every function, method and class in the index, read from the metadata.

    Read fresh on every call (only metadata, no text, no vectors), so it can
    never be out of date after the watcher writes. A long function cut in two
    chunks (``name#2``) is one symbol: lines from the first to the last part.
    """
    found: dict[tuple[str, str, str], Symbol] = {}
    offset = 0
    while True:
        page = explore.collection(store).get(include=["metadatas"], offset=offset, limit=500)
        metas = page.get("metadatas") or []
        if not metas:
            break
        for meta in metas:
            if meta.get("kind") not in SYMBOL_KINDS:
                continue
            key = (meta["path"], meta["name"], meta["kind"])
            start, end = int(meta["start_line"]), int(meta["end_line"])
            old = found.get(key)
            if old:
                start, end = min(start, old.start_line), max(end, old.end_line)
            found[key] = Symbol(meta["name"], meta["kind"], meta["path"], start, end)
        offset += len(metas)
    return sorted(found.values(), key=lambda s: (s.path, s.start_line))


def find(symbols: list[Symbol], name: str) -> list[Symbol]:
    """Symbols whose full name (``A.b``) or short name (``b``) is exactly ``name``."""
    return [s for s in symbols if name in (s.name, s.short)]


def similar(symbols: list[Symbol], name: str) -> list[str]:
    """Up to 3 real names that look like ``name`` (``slugify`` -> ``_slugify``)."""
    names = sorted({s.name for s in symbols} | {s.short for s in symbols})
    return difflib.get_close_matches(name, names, n=3, cutoff=0.6)


def _line(s: Symbol) -> str:
    return f"- `{s.name}` ({s.kind}) in {s.where}"


# -- job 1: answer a symbol question without the LLM ------------------------


def detect(question: str, symbols: list[Symbol]) -> dict | None:
    """Answer a symbol question from the metadata, or None if it is not one."""
    text = question.strip()
    for pattern in EXISTS_PATTERNS:
        match = pattern.search(text)
        if match:
            return _answer_exists(match.group("name"), match.group("kind"), symbols)
    match = LIST_PATTERN.search(text)
    if match:
        return _answer_list(match.group("target"), match.group("kind"), symbols)
    return None


def _answer_exists(name: str, kind_word: str | None, symbols: list[Symbol]) -> dict:
    kinds = KIND_WORDS[kind_word.lower() if kind_word else None]
    asked = kind_word.lower() if kind_word else "symbol"
    every = find(symbols, name)
    wanted = [s for s in every if s.kind in kinds]
    if wanted:
        answer = f"Yes. `{name}` is in the index:\n" + "\n".join(_line(s) for s in wanted)
    elif every:
        answer = (
            f"No {asked} named `{name}` in the index, but this has that name:\n"
            + "\n".join(_line(s) for s in every)
        )
    else:
        answer = f"No. There is no {asked} named `{name}` in the index."
        close = similar(symbols, name)
        if close:
            answer += " Similar names that do exist: " + ", ".join(f"`{n}`" for n in close) + "."
    return {
        "type": "exists",
        "subject": name,
        "matches": [s._asdict() for s in (wanted or every)],
        "answer": answer,
    }


def _answer_list(target: str, kind_word: str, symbols: list[Symbol]) -> dict:
    kinds = KIND_WORDS[kind_word.lower()]
    # Y is a file: exact path, a path ending in "/Y", or the same base name.
    paths = sorted(
        {s.path for s in symbols if s.path == target or s.path.endswith("/" + target)}
    )
    if paths:
        rows = [s for s in symbols if s.path in paths and s.kind in kinds]
        where = ", ".join(paths)
    else:
        # Y is a class: "list the methods of JsonStorage".
        rows = [s for s in symbols if s.name.startswith(target + ".") and s.kind in kinds]
        where = f"class `{target}`" if rows else ""
    if rows:
        answer = f"{len(rows)} {kind_word.lower()} in {where}:\n" + "\n".join(_line(s) for s in rows)
    elif paths:
        answer = f"The index has no {kind_word.lower()} in {where}."
    else:
        answer = f"No indexed file or class matches `{target}`."
    return {"type": "list", "subject": target, "matches": [s._asdict() for s in rows], "answer": answer}


# -- job 2: facts about the names a normal question mentions ----------------

# A word "looks like code" when it is in `backticks`, is followed by "(", has
# an underscore, a dot between names, or a capital letter inside (camelCase).
_CODE_WORD = re.compile(r"`([A-Za-z_][\w.]*)(?:\(\))?`|\b([A-Za-z_][\w.]*)\(")
_IDENT = re.compile(
    r"\b[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+\b"  # dotted: JsonStorage.write
    r"|\b\w*_\w*\b"  # snake_case: read_all, _save
    r"|\b[A-Za-z][a-z0-9]+[A-Z]\w*\b"  # camelCase / PascalCase: readAll, NotesService
)
# File names are not symbols: "storage.py" or "notes/cli.py:7-9" must not be
# read as the dotted name ``storage.py``. They are removed before the search.
_FILE_NAME = re.compile(r"[\w./-]+\.(?:py|md|txt|ya?ml|json|toml|cfg|ini|js|ts|sh)\b")
_PROSE = {"e.g", "i.e"}


def code_words(text: str) -> list[str]:
    """Names in ``text`` that look like code, in order, without repeats."""
    text = _FILE_NAME.sub(" ", text)
    words = [a or b for a, b in _CODE_WORD.findall(text)]
    words += _IDENT.findall(text)
    seen: list[str] = []
    for word in words:
        word = word.strip(".")
        if word and word.strip("_") and word not in _PROSE and word not in seen:
            seen.append(word)
    return seen


def question_facts(question: str, symbols: list[Symbol]) -> list[str]:
    """One checked line per code name in the question, for the LLM prompt."""
    facts = []
    for word in code_words(question):
        hits = find(symbols, word)
        if hits:
            facts += [f"`{word}` exists: {s.kind} `{s.name}` in {s.where}." for s in hits]
        else:
            facts.append(f"`{word}` is NOT in the index. Do not describe it as existing.")
    return facts


# -- job 3: check the LLM's answer -------------------------------------------

_ALWAYS_OK = set(dir(builtins)) | set(keyword.kwlist) | {"self", "cls"}


def unverified(answer: str, symbols: list[Symbol], vocabulary: set[str]) -> list[str]:
    """Code names in ``answer`` that are not in the index.

    ``vocabulary`` is every identifier written in the indexed code. A name is
    fine when:

    - it is a symbol of the index (``JsonStorage.write``, ``_save``), or
    - it is a Python built-in or keyword (``len``, ``dict``, ``None``), or
    - every part of it is written in the indexed code
      (``json.dump`` -> ``json`` and ``dump`` both appear in storage.py).

    One exception: ``Class.thing`` on a class of the index must be an exact
    symbol. ``NotesService.write`` is refused even though both words exist,
    because that class has no ``write`` method.
    """
    known = {s.name for s in symbols} | {s.short for s in symbols}
    classes = {s.name for s in symbols if s.kind == "class"}
    bad = []
    for word in code_words(answer):
        if word in known or word in _ALWAYS_OK:
            continue
        parts = word.split(".")
        if len(parts) > 1 and parts[0] in classes:
            bad.append(word)  # a method that this class does not have
        elif not all(part in vocabulary or part in _ALWAYS_OK for part in parts):
            bad.append(word)
    return bad
