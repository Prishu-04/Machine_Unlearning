"""Embedding backends.

``HashingTestEmbedder`` is a **test backend, not a semantic model**: it hashes
word tokens into a fixed number of buckets, so it only measures shared words.
It exists so tests and demos are deterministic and need no network or download.

``SentenceTransformerEmbedder`` loads a model from the local Hugging Face cache
only; it never downloads and never calls a hosted API.
"""

from __future__ import annotations

import hashlib
import math
import re
from array import array
from collections.abc import Sequence
from typing import Protocol

from pgmu.core.config import Settings

_TOKEN_RE = re.compile(r"[a-z0-9]+")


class EmbeddingUnavailableError(Exception):
    """The requested embedding backend cannot be loaded on this machine."""


class Embedder(Protocol):
    model_name: str
    dim: int

    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class HashingTestEmbedder:
    """Deterministic bag-of-words TEST backend (not semantic)."""

    model_name = "pgmu-test-hashing-v1"
    dim = 256

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._embed_one(text) for text in texts]

    def _embed_one(self, text: str) -> list[float]:
        vector = [0.0] * self.dim
        for token in _TOKEN_RE.findall(text.lower()):
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            vector[int.from_bytes(digest[:4], "big") % self.dim] += 1.0
        return normalize(vector)


class SentenceTransformerEmbedder:
    """Local sentence-transformers model. Requires the optional ``model`` extra."""

    def __init__(self, model_id: str) -> None:
        try:
            from sentence_transformers import SentenceTransformer

            self._model = SentenceTransformer(model_id, local_files_only=True, device="cpu")
        except Exception as exc:  # missing package or model files
            raise EmbeddingUnavailableError(f"cannot load embedding model locally ({type(exc).__name__})") from None
        self.model_name = model_id
        self.dim = len(self._model.encode(["probe"])[0])

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [normalize([float(x) for x in row]) for row in self._model.encode(list(texts))]


def normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vector))
    return [x / norm for x in vector] if norm else vector


def pack_vector(vector: Sequence[float]) -> bytes:
    return array("f", vector).tobytes()


def unpack_vector(blob: bytes) -> array:
    values = array("f")
    values.frombytes(blob)
    return values


def build_embedder(settings: Settings) -> Embedder:
    if settings.retrieval.backend == "sentence_transformers":
        assert settings.models.embedding_model_id is not None  # enforced by Settings
        return SentenceTransformerEmbedder(settings.models.embedding_model_id)
    return HashingTestEmbedder()
