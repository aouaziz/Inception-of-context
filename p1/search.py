"""Part 1, Step 5: search the index (question in, places in the code out).

The index (Step 4) turned every chunk into a vector. A search does three steps:

1. Turn the question into a vector with the **same** model. This is a hard
   rule: vectors from two different models cannot be compared.
2. Ask the store for the ``k`` closest vectors. "Closest" is the smallest
   cosine distance: 0 means "same direction", 1 means "unrelated".
3. Show the chunks with ``path:start-end`` and the first line of text.

There is no AI answer here, and that is on purpose. Part 1 only *finds* text.
The person (or a later part) reads the places we return. We never write a
sentence that is not in the file.

The model loads on the first search, not at start-up, so a search in a big
process does not pay for the load twice.

Usage::

    python search.py "how do I add two numbers"
    python search.py "retry a failing call" -k 3 --json
    python search.py "config" --data-dir /tmp/mydata
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from typing import NamedTuple, Sequence

from embed import Embedder, EmbedderUnavailable, get_embedder
from store import DEFAULT_DATA_DIR, ChromaStore, Manifest

logger = logging.getLogger("ioc.search")

# How many places a search returns when the caller does not say.
DEFAULT_K = 5


class Hit(NamedTuple):
    """One place in the code that looks like the answer.

    ``distance``  cosine distance from the question. Smaller is better.
    ``score``     1 - distance, so 1.0 means "very close" and 0 means
                  "unrelated". Easier to read than the raw distance.
    """

    path: str
    name: str
    kind: str
    start_line: int
    end_line: int
    distance: float
    text: str

    @property
    def location(self) -> str:
        """``p1/scan.py:118-126``: the text you paste into an editor."""
        return f"{self.path}:{self.start_line}-{self.end_line}"

    @property
    def score(self) -> float:
        return round(1.0 - self.distance, 4)

    @property
    def preview(self) -> str:
        """First line of the chunk, trimmed. Printed under the location."""
        for line in self.text.splitlines():
            if line.strip():
                return line.strip()[:110]
        return ""


def search(
    query: str,
    *,
    k: int = DEFAULT_K,
    max_distance: float | None = None,
    data_dir: str = DEFAULT_DATA_DIR,
    embedder: Embedder | None = None,
    store=None,
) -> list[Hit]:
    """Return the ``k`` closest chunks to ``query``. Never raises on no match.

    ``embedder`` and ``store`` are here so tests can pass a fake model and a
    dictionary. In normal use both are built from ``data_dir``.
    """
    query = query.strip()
    if not query:
        return []

    if embedder is None:
        embedder = get_embedder()
    if store is None:
        store = ChromaStore(data_dir)

    # A model change would compare new vectors with old ones. Say it out loud
    # rather than return nonsense.
    manifest = Manifest(data_dir).load()
    if manifest.model and manifest.model != embedder.name:
        logger.warning(
            "the index was built with %s but this search uses %s; "
            "run: python index.py --rebuild",
            manifest.model,
            embedder.name,
        )

    vectors = embedder.encode([query])
    if not vectors:
        return []

    hits: list[Hit] = []
    for match in store.query(vectors[0], k):
        metadata = match.metadata
        hit = Hit(
            path=str(metadata.get("path", "")),
            name=str(metadata.get("name", "")),
            kind=str(metadata.get("kind", "")),
            start_line=int(metadata.get("start_line", 0)),
            end_line=int(metadata.get("end_line", 0)),
            distance=float(match.distance),
            text=match.text,
        )
        if max_distance is not None and hit.distance > max_distance:
            continue
        hits.append(hit)
    return hits


def format_hits(query: str, hits: Sequence[Hit]) -> str:
    """Human-readable answer: a numbered list, best first."""
    if not hits:
        return f"no result for: {query}"
    lines = [f'{len(hits)} result(s) for: {query}']
    for number, hit in enumerate(hits, start=1):
        lines.append(
            f"{number}. {hit.score:.3f}  {hit.location}  "
            f"[{hit.kind}] {hit.name}"
        )
        if hit.preview:
            lines.append(f"   {hit.preview}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Search the Part 1 index.")
    parser.add_argument("query", nargs="+", help="the question or words to look for")
    parser.add_argument("-k", "--top", type=int, default=DEFAULT_K, help="how many results")
    parser.add_argument(
        "--max-distance",
        type=float,
        default=None,
        help="drop results further than this (0.4 is strict, 0.8 is loose)",
    )
    parser.add_argument("--data-dir", default=DEFAULT_DATA_DIR, help="where the database lives")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("-q", "--quiet", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.WARNING if args.quiet else logging.INFO,
        format="%(levelname)s %(message)s",
    )
    query = " ".join(args.query)
    try:
        hits = search(
            query,
            k=args.top,
            max_distance=args.max_distance,
            data_dir=args.data_dir,
        )
    except (EmbedderUnavailable, RuntimeError) as exc:  # missing library or model
        print(exc, file=sys.stderr)
        return 2
    except NotADirectoryError as exc:
        print(exc, file=sys.stderr)
        return 2

    if args.json:
        json.dump([hit._asdict() for hit in hits], sys.stdout, indent=2)
        sys.stdout.write("\n")
    else:
        print(format_hits(query, hits))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
