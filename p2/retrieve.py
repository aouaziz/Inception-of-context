"""Part 2, Step 2: find the chunks that answer an intent (vectors, then BM25).

Two ways to say "this chunk matches the question":

vector score   Chroma compares the *meaning* of the question with the meaning
               of each chunk (cosine similarity of the MiniLM vectors). Good at
               "where do we save notes?" even if the code says ``write``.
BM25 score     counts the question's *words* in the chunk, giving more weight
               to rare words. Good at exact names like ``slugify``, which a
               small embedding model can blur.

How they are combined (BM25 is a re-ranker, not a replacement):

1. Chroma returns the ``CANDIDATES`` closest chunks. Only these can be returned.
2. BM25 scores those candidates. The scores are divided by the best one, so
   they land between 0 and 1, like the vector score.
3. final = (1 - BM25_WEIGHT) * vector + BM25_WEIGHT * bm25. Sort, keep ``k``.

A chunk that Chroma did not find never shows up, whatever its BM25 score.

Keeping BM25 in sync: the BM25 table lives in memory and is built from the
Chroma documents. Every time the watcher changes the index, Part 1 publishes an
event (the same feed the Overview page listens to). The server forwards each
event to ``Bm25Index.mark_dirty()``, and the next search rebuilds the table.
"""

from __future__ import annotations

import re
import threading

from rank_bm25 import BM25Okapi

import explore

CANDIDATES = 20  # how many chunks Chroma hands to the re-ranker (at least k)
BM25_WEIGHT = 0.3  # share of BM25 in the final score; the vector keeps 70 %


# Question words that say nothing about the code. Without this list, "how are
# notes saved" would match every chunk that contains "are" or "to".
STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "do", "does", "for", "from",
    "how", "i", "in", "is", "it", "of", "on", "or", "the", "there", "this", "to",
    "what", "when", "where", "which", "who", "why", "with",
}
SUFFIXES = ("ing", "ed", "es", "s", "e")  # tried in this order, at most one is cut


def stem(word: str) -> str:
    """Cut one common English ending so ``saved``, ``save`` and ``saves`` match.

    Rough on purpose (no library): it only has to give the same root to the
    question word and the code word. ``saved`` -> ``sav``, ``_save`` -> ``sav``.
    """
    for suffix in SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)]
    return word


def tokenize(text: str) -> list[str]:
    """Words for BM25. ``read_all``, ``readAll`` and ``read all`` give the same words.

    camelCase is split first, then everything that is not a letter or a digit
    (``_``, ``.``, spaces, brackets) separates words. Stopwords are dropped and
    every word is stemmed.
    """
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    words = re.findall(r"[a-z0-9]+", text.lower())
    return [stem(word) for word in words if word not in STOPWORDS]


class Bm25Index:
    """An in-memory BM25 table over every document in the Chroma collection."""

    def __init__(self) -> None:
        self.ids: list[str] = []
        self.bm25: BM25Okapi | None = None
        # Every identifier written anywhere in the indexed code (``json``,
        # ``dump``, ``_save``...). Built with the table; the /ask guard uses it.
        self.vocabulary: set[str] = set()
        self.dirty = True  # nothing built yet
        self.lock = threading.Lock()

    def mark_dirty(self) -> None:
        """The index changed: rebuild before the next search."""
        self.dirty = True

    def rebuild(self, store) -> None:
        """Read every document from Chroma and build the BM25 table again."""
        ids: list[str] = []
        tokens: list[list[str]] = []
        vocabulary: set[str] = set()
        offset = 0
        while True:
            page = explore.collection(store).get(include=["documents"], offset=offset, limit=500)
            page_ids = page.get("ids") or []
            if not page_ids:
                break
            for row_id, text in zip(page_ids, page.get("documents") or []):
                ids.append(row_id)
                tokens.append(tokenize(text or ""))
                vocabulary.update(re.findall(r"[A-Za-z_]\w*", text or ""))
            offset += len(page_ids)
        self.ids = ids
        self.vocabulary = vocabulary
        # BM25Okapi cannot be built on an empty list.
        self.bm25 = BM25Okapi(tokens) if tokens else None
        self.dirty = False

    def fresh_vocabulary(self, store) -> set[str]:
        """The identifiers of the indexed code (rebuilds first if dirty)."""
        with self.lock:
            if self.dirty:
                self.rebuild(store)
            return self.vocabulary

    def scores(self, store, query: str, ids: list[str]) -> dict[str, float]:
        """BM25 score of ``query`` for each id in ``ids`` (rebuilds first if dirty)."""
        with self.lock:
            if self.dirty:
                self.rebuild(store)
            if self.bm25 is None:
                return {row_id: 0.0 for row_id in ids}
            all_scores = self.bm25.get_scores(tokenize(query))
            by_id = dict(zip(self.ids, all_scores))
        return {row_id: float(by_id.get(row_id, 0.0)) for row_id in ids}


def retrieve(store, embedder, bm25: Bm25Index, intent: str, k: int = 5) -> list[dict]:
    """Top ``k`` chunks for ``intent``: Chroma candidates re-ranked with BM25.

    Every result keeps the three numbers so the re-ranking can be checked:
    ``vector_score`` (1 - cosine distance), ``bm25_score`` (0..1, relative to
    the best candidate) and ``score`` (the mix used for the order).
    """
    intent = intent.strip()
    if not intent or k <= 0:
        return []

    # 1. Meaning: the closest chunks in Chroma (Part 1's store.query).
    vector = embedder.encode([intent])[0]
    matches = store.query(vector, max(k, CANDIDATES))
    if not matches:
        return []

    # 2. Words: BM25 on the same candidates, scaled to 0..1.
    raw = bm25.scores(store, intent, [match.id for match in matches])
    best = max(raw.values())

    results = []
    for vector_rank, match in enumerate(matches, start=1):
        vector_score = 1.0 - match.distance
        bm25_score = raw[match.id] / best if best > 0 else 0.0
        meta = match.metadata
        results.append(
            {
                "id": match.id,
                "path": meta.get("path", ""),
                "name": meta.get("name", ""),
                "kind": meta.get("kind", ""),
                "start_line": int(meta.get("start_line", 0)),
                "end_line": int(meta.get("end_line", 0)),
                "score": round((1 - BM25_WEIGHT) * vector_score + BM25_WEIGHT * bm25_score, 4),
                "vector_score": round(vector_score, 4),
                "bm25_score": round(bm25_score, 4),
                "vector_rank": vector_rank,
                "text": match.text,
            }
        )

    # 3. The mix decides the order. Keep k.
    results.sort(key=lambda row: row["score"], reverse=True)
    for rank, row in enumerate(results[:k], start=1):
        row["rank"] = rank
    return results[:k]
