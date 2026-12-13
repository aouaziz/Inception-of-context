"""Part 3, step 2: read the model's JSON patch, and refuse the bad ones.

A patch is JSON, never a diff and never free text:

    {"summary": "add word_count()",
     "files": [{"path": "notes/service.py", "op": "modify", "content": "<complete file>"}]}

``op`` is ``create``, ``modify`` or ``delete``. ``content`` is the COMPLETE file
after the change: applying it is "replace the file", nothing to merge.

Two gates, both before anything touches the disk:

``parse_patch()``   is it JSON of the right shape? If not: a failed attempt.
``sanity_check()``  the hard refusals from the subject, plus two of ours:

    1. leaks our prompt's markers (INTENT:, CONTEXT:, [1] path:1-9, ...) into a file
    2. creates a file that already exists
    3. replaces a non-empty file with "", "None" or "null"
    4. adds a function whose body is only pass, ... or return None (checked with ast)
    5. shrinks an existing file by more than 60 %
    6. touches more than 3 files
    +  a path outside target/ (p2's safe_path)
    +  .py content that Python cannot parse
"""

from __future__ import annotations

import ast
import json
import os
import re
from dataclasses import asdict, dataclass

import explore  # Part 2: safe_path()

OPS = ("create", "modify", "delete")
MAX_FILES = 3
MAX_SHRINK = 0.60  # a modify may remove at most 60 % of a file's bytes
EMPTY_CONTENTS = {"", "None", "null"}

# The headers of the prompt we send to the model (loop.build_prompt uses these
# same constants). If one of them shows up anywhere in a file (also inside a
# comment or a string), the model copied our prompt into the code: refused.
# They are exact uppercase phrases that real code does not contain.
HEADERS = {
    "intent": "INTENT:",
    "facts": "FACTS (checked against the index):",
    "context": "CONTEXT:",
    "files": "CURRENT FILES:",
    "previous": "PREVIOUS PATCH:",
    "error": "WHY THE PREVIOUS PATCH FAILED:",
}
FILE_START = "=== FILE: {path} ==="
FILE_END = "=== END FILE ==="
MARKERS = [
    re.compile(r"\b(" + "|".join(re.escape(h) for h in HEADERS.values()) + r")"),
    re.compile(r"\[\d+\] [\w./-]+:\d+-\d+"),  # a chunk header: [1] notes/service.py:7-8
    re.compile(r"=== (FILE: .+|END FILE) ==="),
]

# Ollama's JSON output mode gets this schema: the model can only answer with
# this shape. parse_patch() still checks everything, the schema only helps.
SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "files": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "op": {"type": "string", "enum": list(OPS)},
                    "content": {"type": "string"},
                },
                "required": ["path", "op", "content"],
            },
        },
    },
    "required": ["summary", "files"],
}


class PatchError(ValueError):
    """The model's answer is not a patch of the right shape."""


@dataclass
class FileChange:
    path: str  # relative to the target, "/" separators
    op: str  # create | modify | delete
    content: str  # the complete file after the change ("" for delete)


@dataclass
class Patch:
    summary: str
    files: list[FileChange]

    @property
    def paths(self) -> list[str]:
        return [change.path for change in self.files]

    @property
    def py_files(self) -> list[str]:
        """The .py files that exist after the patch: what the validator checks."""
        return [c.path for c in self.files if c.op != "delete" and c.path.endswith(".py")]

    def to_dict(self) -> dict:
        return asdict(self)


# -- gate 1: the shape ---------------------------------------------------------


def parse_patch(text: str) -> Patch:
    """JSON text -> Patch. Raises PatchError with a short reason."""
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError) as exc:
        raise PatchError(f"not valid JSON ({exc})") from exc
    if not isinstance(data, dict):
        raise PatchError("the patch must be a JSON object")
    summary, files = data.get("summary"), data.get("files")
    if not isinstance(summary, str) or not summary.strip():
        raise PatchError('"summary" must be a non-empty string')
    if not isinstance(files, list) or not files:
        raise PatchError('"files" must be a non-empty list')
    changes = []
    for number, item in enumerate(files, start=1):
        if not isinstance(item, dict):
            raise PatchError(f"files[{number}] must be an object")
        path, op, content = item.get("path"), item.get("op"), item.get("content", "")
        if not isinstance(path, str) or not path.strip():
            raise PatchError(f'files[{number}].path must be a non-empty string')
        if op not in OPS:
            raise PatchError(f'files[{number}].op must be one of {", ".join(OPS)}')
        if not isinstance(content, str):
            raise PatchError(f"files[{number}].content must be a string")
        path = path.strip().replace("\\", "/")
        if path.startswith("./"):
            path = path[2:]
        changes.append(FileChange(path, op, content if op != "delete" else ""))
    return Patch(summary.strip(), changes)


# -- gate 2: the hard refusals -------------------------------------------------


def _is_stub_statement(node: ast.stmt) -> bool:
    """pass   /   ...   /   return   /   return None"""
    if isinstance(node, ast.Pass):
        return True
    if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and node.value.value is Ellipsis:
        return True
    if isinstance(node, ast.Return):
        return node.value is None or (isinstance(node.value, ast.Constant) and node.value.value is None)
    return False


def stub_functions(source: str) -> set[str]:
    """Names of the functions whose body is only a stub (a docstring is allowed)."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return set()
    stubs = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            body = list(node.body)
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                body = body[1:]  # the docstring does not count
            if not body or (len(body) == 1 and _is_stub_statement(body[0])):
                stubs.add(node.name)
    return stubs


def sanity_check(patch: Patch, target_dir: str) -> list[str]:
    """Every reason to refuse ``patch``. An empty list means: safe to apply."""
    refusals = []
    if len(patch.files) > MAX_FILES:  # check 6
        refusals.append(f"touches {len(patch.files)} files (at most {MAX_FILES})")
    if len(set(patch.paths)) != len(patch.paths):
        refusals.append("the same path appears twice")

    for change in patch.files:
        where = f"{change.path} ({change.op})"
        full = explore.safe_path(target_dir, change.path)
        if full is None:  # ours: never write outside target/
            refusals.append(f"{where}: path is outside the target project")
            continue
        exists = os.path.isfile(full)
        if change.op == "create" and os.path.exists(full):  # check 2
            refusals.append(f"{where}: create a file that already exists")
            continue
        if change.op in ("modify", "delete") and not exists:
            refusals.append(f"{where}: the file does not exist")
            continue
        if change.op == "delete":
            continue

        for marker in MARKERS:  # check 1
            found = marker.search(change.content)
            if found:
                refusals.append(f"{where}: leaks a prompt marker: {found.group(0).strip()!r}")
                break

        old = ""
        if exists:
            with open(full, encoding="utf-8", errors="replace") as handle:
                old = handle.read()
        if change.op == "modify" and old.strip() and change.content.strip() in EMPTY_CONTENTS:  # check 3
            refusals.append(f"{where}: replaces a non-empty file with {change.content.strip()!r}")
            continue
        old_size, new_size = len(old.encode()), len(change.content.encode())
        if change.op == "modify" and old_size and new_size < (1 - MAX_SHRINK) * old_size:  # check 5
            shrink = 100 * (old_size - new_size) / old_size
            refusals.append(f"{where}: shrinks the file by {shrink:.0f} % (at most {MAX_SHRINK:.0%})")

        if change.path.endswith(".py"):
            try:  # ours: .py content must parse
                ast.parse(change.content)
            except SyntaxError as exc:
                bad_line = (exc.text or "").strip()
                refusals.append(f"{where}: Python cannot parse it (line {exc.lineno}: {exc.msg}: {bad_line!r})")
                continue
            new_stubs = stub_functions(change.content) - stub_functions(old)  # check 4
            for name in sorted(new_stubs):
                refusals.append(f"{where}: function {name}() has only a stub body (pass, ..., return None)")
    return refusals
