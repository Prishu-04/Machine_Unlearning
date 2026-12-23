"""Synthetic retrieval demonstration in a temporary database. Prints no fact values."""

from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path
from typing import Any

from pgmu.cache.responses import answer_query
from pgmu.core.config import Settings
from pgmu.db.connection import connect
from pgmu.db.migrations import migrate
from pgmu.generation.synthetic import generate_dataset
from pgmu.ingestion.documents import ingest_document
from pgmu.retrieval.embeddings import Embedder, build_embedder
from pgmu.retrieval.search import retrieve
from pgmu.storage.dataset import store_dataset
from pgmu.storage.repositories import list_facts


def ingest_all(conn: sqlite3.Connection, embedder: Embedder, facts_per_chunk: int) -> int:
    """One document per user holding all of that user's facts. Returns the chunk count."""
    chunks = 0
    for row in conn.execute("SELECT user_id FROM users ORDER BY created_at, user_id").fetchall():
        ids = [fact.fact_id for fact in list_facts(conn, row[0])]
        chunks += len(ingest_document(conn, row[0], ids, embedder, facts_per_chunk).chunk_ids)
    return chunks


def run_demo(settings: Settings) -> dict[str, Any]:
    embedder = build_embedder(settings)
    with tempfile.TemporaryDirectory() as directory:
        conn = connect(Path(directory) / "demo.sqlite3")
        try:
            migrate(conn)
            dataset = generate_dataset(settings.generator, settings.seed)
            store_dataset(conn, dataset)
            chunks = ingest_all(conn, embedder, settings.retrieval.facts_per_chunk)
            top_k = settings.retrieval.top_k

            own_top1 = own_topk = leaks = 0
            users = [user.user_id for user in dataset.users]
            for fact in dataset.facts:
                hits = retrieve(conn, fact.user_id, fact.question, embedder, top_k)
                own_top1 += bool(hits) and fact.value in hits[0].text
                own_topk += any(fact.value in hit.text for hit in hits)
                for other in users:
                    if other != fact.user_id:
                        leaks += any(fact.value in h.text for h in retrieve(conn, other, fact.question, embedder, top_k))

            sample = dataset.facts[0]
            first = answer_query(conn, sample.user_id, sample.question, embedder, top_k)
            second = answer_query(conn, sample.user_id, sample.question, embedder, top_k)
            return {
                "status": "ok",
                "embedding_backend": embedder.model_name,
                "semantic_model": settings.retrieval.backend == "sentence_transformers",
                "users": len(users),
                "facts": len(dataset.facts),
                "chunks": chunks,
                "own_fact_in_top1": f"{own_top1}/{len(dataset.facts)}",
                "own_fact_in_top_k": f"{own_topk}/{len(dataset.facts)}",
                "cross_user_retrievals": f"{leaks}/{len(dataset.facts) * (len(users) - 1)}",
                "cache": {
                    "first_call_from_cache": first.from_cache if first else None,
                    "second_call_from_cache": second.from_cache if second else None,
                    "source_fact_ids": list(second.source_fact_ids) if second else [],
                },
                "note": "retrieval only; no deletion and no language model",
            }
        finally:
            conn.close()
