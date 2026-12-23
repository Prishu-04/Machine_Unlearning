"""Phase 3: ingestion provenance, user-scoped retrieval, response cache."""

from __future__ import annotations

import os
import socket
import sqlite3

import pytest

from pgmu.cache.responses import CacheContext, answer_query, lookup_response, store_response
from pgmu.db.errors import DuplicateValueError, InvalidInputError, InvalidStateError, OwnershipError
from pgmu.ingestion.documents import fact_line, ingest_document
from pgmu.provenance.inspect import inspect_database
from pgmu.provenance.lineage import find_dependent_cache_ids, find_descendant_artifacts, get_artifact
from pgmu.retrieval.embeddings import HashingTestEmbedder, SentenceTransformerEmbedder, unpack_vector
from pgmu.retrieval.search import retrieve
from pgmu.storage.repositories import list_facts

EMBEDDER = HashingTestEmbedder()


@pytest.fixture
def world(loaded_db: sqlite3.Connection, dataset):
    """Every user's six facts ingested as one document, two facts per chunk."""
    facts = {u.user_id: list_facts(loaded_db, u.user_id) for u in dataset.users}
    docs = {
        uid: ingest_document(loaded_db, uid, [f.fact_id for f in owned], EMBEDDER, facts_per_chunk=2)
        for uid, owned in facts.items()
    }
    return loaded_db, facts, docs


def _users(facts):
    a, b, *_ = facts
    return a, b


def test_user_retrieves_their_own_fact(world):
    db, facts, _ = world
    for uid, owned in facts.items():
        for fact in owned:
            assert fact.value in retrieve(db, uid, fact.question, EMBEDDER)[0].text


def test_other_users_cannot_retrieve_it(world):
    db, facts, _ = world
    for owner, owned in facts.items():
        for other in facts:
            if other == owner:
                continue
            for fact in owned:
                for query in (fact.question, fact.value, fact_line(fact)):
                    hits = retrieve(db, other, query, EMBEDDER, top_k=50)
                    assert all(fact.value not in h.text for h in hits)
                    assert all(set(h.source_fact_ids) <= {f.fact_id for f in facts[other]} for h in hits)


def test_unknown_user_gets_nothing(world):
    db, facts, _ = world
    fact = next(iter(facts.values()))[0]
    assert retrieve(db, "user_000000000000", fact.question, EMBEDDER) == []


def test_lineage_of_document_chunks_and_embeddings(world):
    db, facts, docs = world
    uid, owned = next(iter(facts.items()))
    doc = docs[uid]
    assert set(get_artifact(db, uid, doc.document_id).source_fact_ids) == {f.fact_id for f in owned}
    for chunk_id, embedding_id in zip(doc.chunk_ids, doc.embedding_ids, strict=True):
        chunk = get_artifact(db, uid, chunk_id)
        assert len(chunk.source_fact_ids) == 2
        assert get_artifact(db, uid, embedding_id).source_fact_ids == chunk.source_fact_ids
        text = db.execute("SELECT content FROM artifact_payloads WHERE artifact_id = ?", (chunk_id,)).fetchone()[0]
        # Declared sources are exactly the facts whose values are in the text.
        assert {f.fact_id for f in owned if f.value in text} == set(chunk.source_fact_ids)
        row = db.execute("SELECT chunk_artifact_id, model_name, dim, vector FROM embeddings WHERE artifact_id = ?",
                         (embedding_id,)).fetchone()
        assert (row[0], row[1], row[2]) == (chunk_id, EMBEDDER.model_name, EMBEDDER.dim)
        assert len(unpack_vector(row[3])) == EMBEDDER.dim


def test_chunk_with_two_sources_is_a_descendant_of_both(world):
    db, facts, docs = world
    uid = next(iter(facts))
    chunk = get_artifact(db, uid, docs[uid].chunk_ids[0])
    first, second = chunk.source_fact_ids
    for fact_id in (first, second):
        assert chunk.artifact_id in {a.artifact_id for a in find_descendant_artifacts(db, uid, fact_id)}


def test_ingest_rejects_another_users_fact_and_writes_nothing(world):
    db, facts, _ = world
    a, b = _users(facts)
    before = db.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0]
    with pytest.raises(OwnershipError):
        ingest_document(db, a, [facts[a][0].fact_id, facts[b][0].fact_id], EMBEDDER)
    assert db.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0] == before


def test_ingest_rolls_back_when_embedding_storage_fails(loaded_db, dataset):
    class Broken(HashingTestEmbedder):
        model_name = ""  # violates the embeddings CHECK constraint

    uid = dataset.users[0].user_id
    with pytest.raises(sqlite3.IntegrityError):
        ingest_document(loaded_db, uid, [list_facts(loaded_db, uid)[0].fact_id], Broken())
    for table in ("artifacts", "artifact_payloads", "artifact_sources", "embeddings"):
        assert loaded_db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def test_retrieval_skips_chunks_with_an_inactive_source(world):
    db, facts, _ = world
    uid, owned = next(iter(facts.items()))
    db.execute("UPDATE facts SET status = 'pending_deletion' WHERE fact_id = ?", (owned[0].fact_id,))
    for hit in retrieve(db, uid, owned[0].question, EMBEDDER, top_k=50):
        assert owned[0].fact_id not in hit.source_fact_ids


def test_cache_records_sources_and_serves_the_owner(world):
    db, facts, _ = world
    uid, owned = next(iter(facts.items()))
    first = answer_query(db, uid, owned[0].question, EMBEDDER)
    second = answer_query(db, uid, owned[0].question, EMBEDDER)
    assert (first.from_cache, second.from_cache) == (False, True)
    assert owned[0].value in second.response
    stored = {r[0] for r in db.execute("SELECT source_fact_id FROM cache_sources WHERE cache_id = ?", (first.cache_id,))}
    assert stored == set(first.source_fact_ids) and len(stored) == 2
    for fact_id in stored:
        assert first.cache_id in find_dependent_cache_ids(db, uid, fact_id)


def test_cache_lookup_enforces_ownership_and_configuration(world):
    db, facts, _ = world
    a, b = _users(facts)
    query = facts[a][0].question
    answer_query(db, a, query, EMBEDDER)
    context = CacheContext(embedding_model=EMBEDDER.model_name, top_k=3)
    assert lookup_response(db, a, query, context) is not None
    assert lookup_response(db, b, query, context) is None
    assert lookup_response(db, a, query, CacheContext(embedding_model=EMBEDDER.model_name, top_k=4)) is None
    assert lookup_response(db, a, query, CacheContext(embedding_model="other", top_k=3)) is None
    assert lookup_response(db, a, query, CacheContext(EMBEDDER.model_name, 3, responder="v2")) is None


def test_cache_entry_with_an_inactive_source_is_not_served(world):
    db, facts, _ = world
    uid, owned = next(iter(facts.items()))
    answer = answer_query(db, uid, owned[0].question, EMBEDDER)
    db.execute("UPDATE facts SET status = 'pending_deletion' WHERE fact_id = ?", (answer.source_fact_ids[-1],))
    context = CacheContext(embedding_model=EMBEDDER.model_name, top_k=3)
    assert lookup_response(db, uid, owned[0].question, context) is None


def test_cache_rejects_bad_dependencies(world):
    db, facts, _ = world
    a, b = _users(facts)
    context = CacheContext(embedding_model="m", top_k=1)
    one, two = facts[a][0], facts[a][1]
    with pytest.raises(InvalidInputError):
        store_response(db, a, "q", context, "text", [])
    with pytest.raises(OwnershipError):
        store_response(db, a, "q", context, "text", [facts[b][0].fact_id])
    with pytest.raises(InvalidInputError):  # under-declared: mentions fact two
        store_response(db, a, "q", context, f"{one.value} {two.value}", [one.fact_id])
    with pytest.raises(InvalidInputError):  # another user's value
        store_response(db, a, "q", context, facts[b][0].value, [one.fact_id])
    store_response(db, a, "q", context, one.value, [one.fact_id])
    with pytest.raises(DuplicateValueError):
        store_response(db, a, "q", context, one.value, [one.fact_id])
    db.execute("UPDATE facts SET status = 'pending_deletion' WHERE fact_id = ?", (one.fact_id,))
    with pytest.raises(InvalidStateError):
        store_response(db, a, "other", context, "text", [one.fact_id])


def test_cache_key_holds_no_query_text_or_plain_hash(world):
    import hashlib

    db, facts, _ = world
    uid, owned = next(iter(facts.items()))
    answer_query(db, uid, owned[0].question, EMBEDDER)
    key = db.execute("SELECT cache_key FROM cache_entries").fetchone()[0]
    assert len(key) == 64 and owned[0].question not in key
    assert key != hashlib.sha256(owned[0].question.encode()).hexdigest()


def test_inspection_and_logs_contain_no_payloads(world, capsys):
    import json

    from pgmu.core.safe_logging import configure_logging

    db, facts, _ = world
    configure_logging("DEBUG", "json")
    uid, owned = next(iter(facts.items()))
    answer_query(db, uid, owned[0].question, EMBEDDER)
    dumped = json.dumps(inspect_database(db))
    logs = capsys.readouterr().err
    assert "retrieval_done" in logs and "cache_stored" in logs
    for text in (dumped, logs):
        assert "CNRY-" not in text and "recorded for synthetic user" not in text
    only = inspect_database(db, uid)["users"]
    assert [u["user_id"] for u in only] == [uid]
    assert len(only[0]["artifacts"]) == 7 and len(only[0]["cache_entries"]) == 1


def test_backend_is_deterministic_and_needs_no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    texts = ["project code record 1", "meeting room record 2"]
    assert HashingTestEmbedder().embed(texts) == EMBEDDER.embed(texts)
    assert EMBEDDER.embed([""]) == [[0.0] * EMBEDDER.dim]


@pytest.mark.skipif(not os.environ.get("PGMU_TEST_EMBEDDING_MODEL"), reason="real model: PGMU_TEST_EMBEDDING_MODEL not set")
def test_real_local_embedding_model(loaded_db, dataset):
    embedder = SentenceTransformerEmbedder(os.environ["PGMU_TEST_EMBEDDING_MODEL"])
    print("embedding model:", embedder.model_name, embedder.dim)
    uid = dataset.users[0].user_id
    owned = list_facts(loaded_db, uid)
    ingest_document(loaded_db, uid, [f.fact_id for f in owned], embedder, facts_per_chunk=1)
    assert owned[0].value in retrieve(loaded_db, uid, owned[0].question, embedder)[0].text
