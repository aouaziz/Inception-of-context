"""Part 1, Step 3 (first half): turn text into vectors with a local model.

A "vector" (or "embedding") is a long list of numbers that stands for the
meaning of a text. Two texts about the same subject get vectors that are close
together. That is the whole trick: to find "where is the retry logic?", we turn
the question into a vector and ask the database for the closest chunk vectors.

The model runs on this machine. Nothing goes to the internet. It downloads its
weights once, into the normal model cache (``~/.cache/huggingface``). Those
weights must never go into the git repo, because they are big binary files.

Model choice: ``all-MiniLM-L6-v2`` has about 22 million parameters (0.022B), far
below the 3B limit of the project. It is small, fast on a CPU, and good enough
for code and English. Change it only with ``IOC_EMBED_MODEL``, and remember: the
vectors of an old model and a new model cannot be mixed, so change of model
means a full re-index (``index.py --rebuild``).

Two backends, same model, both fully local and both far below 3B:

``st``    sentence-transformers. Easy to read, but it needs PyTorch (about 2 GB
          of downloads).
``onnx``  the ONNX copy of the same MiniLM model, shipped with ChromaDB. The
          file is about 80 MB and needs no PyTorch. On a slow connection, or in
a small container, this is the one that saves the day.

Pick with ``IOC_EMBED_BACKEND=onnx``. Whichever you pick, keep it: vectors from
two different backends or models cannot be mixed, and the manifest remembers
which model made the index.

The one number to remember: this model reads about 256 tokens (roughly 1000 to
1200 characters). Text after that point is cut off silently. That is why
``chunk.MAX_CHUNK_CHARS`` is 1200.
"""

from __future__ import annotations

import hashlib
import os
from typing import Protocol, Sequence

# Change with the environment variable, not by editing the file.
DEFAULT_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
MODEL_ENV = "IOC_EMBED_MODEL"
BACKEND_ENV = "IOC_EMBED_BACKEND"  # "st" (default) or "onnx"

# How many texts to send to the model at once. 32 fits in a few hundred MB of
# RAM and keeps a CPU busy. Lower it if the container runs out of memory.
BATCH_SIZE = 32


class EmbedderUnavailable(RuntimeError):
    """The model cannot be used at all (library missing, bad model name).

    The index command stops on this error. A normal error on one text is NOT
    this: that one is reported for its file and the run continues.
    """


class Embedder(Protocol):
    """The only two things the rest of the code needs from a model.

    ``name``   is written in the manifest, so a model change forces a rebuild.
    ``encode`` turns a list of texts into a list of vectors (same order).
    """

    name: str

    def encode(self, texts: Sequence[str]) -> list[list[float]]:
        ...


class SentenceTransformerEmbedder:
    """The real embedder: a local sentence-transformers model on the CPU."""

    def __init__(self, model_name: str | None = None, batch_size: int = BATCH_SIZE) -> None:
        self.name = model_name or os.environ.get(MODEL_ENV) or DEFAULT_MODEL
        self.batch_size = batch_size
        self._model = None

    def _engine(self):
        """Load the model on first use, not at startup.

        Loading takes one or two seconds. A run where no file changed must not
        pay that price, so the object is cheap and the model is loaded only
        when the first text arrives.
        """
        if self._model is None:
            try:
                from sentence_transformers import SentenceTransformer
            except ImportError as exc:  # clear message instead of a traceback
                raise EmbedderUnavailable(
                    "sentence-transformers is not installed. Run: "
                    "pip install -r requirements.txt  (or: pip install sentence-transformers)"
                ) from exc
            try:
                # device="cpu": no GPU is assumed in the container, and a GPU is
                # not needed for a 22M model.
                self._model = SentenceTransformer(self.name, device="cpu")
            except Exception as exc:
                raise EmbedderUnavailable(f"cannot load model {self.name}: {exc}") from exc
        return self._model

    def encode(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        model = self._engine()
        # normalize_embeddings=True makes every vector length 1. Then Chroma's
        # "cosine" distance is just a dot product and scores are comparable.
        vectors = model.encode(
            list(texts),
            batch_size=self.batch_size,
            normalize_embeddings=True,
            show_progress_bar=False,
        )
        return [[float(number) for number in vector] for vector in vectors]


class ChromaOnnxEmbedder:
    """The real model without PyTorch: ChromaDB's ONNX copy of MiniLM.

    Same 384 numbers per text as the sentence-transformers model. ChromaDB
    downloads the model file once into ``~/.cache/chroma`` and then works
    offline. Use it when PyTorch is too heavy for the container.
    """

    name = "chromadb/onnx-all-MiniLM-L6-v2"

    def __init__(self) -> None:
        self._function = None

    def _engine(self):
        """Load the model (and download its file once) at first use."""
        if self._function is None:
            try:
                from chromadb.utils.embedding_functions import ONNXMiniLM_L6_V2
            except ImportError as exc:
                raise EmbedderUnavailable(
                    "the onnx backend needs chromadb. Run: pip install -r requirements.txt"
                ) from exc
            self._function = ONNXMiniLM_L6_V2()
        return self._function

    def encode(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors = self._engine()(list(texts))
        # Length 1, same as the sentence-transformers backend, so both produce
        # comparable cosine scores.
        result: list[list[float]] = []
        for vector in vectors:
            values = [float(number) for number in vector]
            length = sum(value * value for value in values) ** 0.5 or 1.0
            result.append([value / length for value in values])
        return result


class HashEmbedder:
    """Fake embedder for tests only. Never use it for the real index.

    It makes a fixed vector from the words of the text, so it is fast and needs
    no download. It finds nothing useful: it only proves that the plumbing
    (chunk -> vector -> database) works. The real index must use a real model,
    or the project fails its own rule.
    """

    name = "test/hash-384"
    dim = 384

    def encode(self, texts: Sequence[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            vector = [0.0] * self.dim
            for word in text.lower().split():
                digest = hashlib.blake2b(word.encode("utf-8"), digest_size=8).digest()
                bucket = int.from_bytes(digest[:4], "big") % self.dim
                vector[bucket] += 1.0 if digest[4] % 2 else -1.0
            length = sum(value * value for value in vector) ** 0.5 or 1.0
            vectors.append([value / length for value in vector])
        return vectors


def get_embedder(model_name: str | None = None) -> Embedder:
    """The embedder the index command should use. One place to change it.

    ``IOC_EMBED_BACKEND=onnx`` selects the light backend. Any other value keeps
    the default, so a typo never silently changes the model.
    """
    if os.environ.get(BACKEND_ENV, "").lower() in {"onnx", "chroma-onnx"}:
        return ChromaOnnxEmbedder()
    return SentenceTransformerEmbedder(model_name)
