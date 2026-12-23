"""Phase 4: provenance-guided deletion."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from pgmu.cache.responses import answer_query
from pgmu.core.safe_logging import configure_logging
from pgmu.db.connection import connect, transaction
from pgmu.db.errors import InvalidStateError
from pgmu.deletion import service
from pgmu.deletion.service import DeletionRejected, delete_one_fact, delete_user
from pgmu.ingestion.documents import ingest_document
from pgmu.provenance.lineage import find_orphan_artifacts
from pgmu.retrieval.embeddings import HashingTestEmbedder
from pgmu.retrieval.search import retrieve
from pgmu.storage.repositories import add_fact, list_facts

EMBEDDER = HashingTestEmbedder()
USER_TABLES = ("users", "facts", "artifacts", "artifact_sources", "artifact_payloads", "embeddings",
               "cache_entries", "cache_sources")


@pytest.fixture
def world(loaded_db: sqlite3.Connection, dataset):
    """All users ingested (two facts per chunk) with one cached answer per fact."""
    facts = {u.user_id: list_facts(loaded_db, u.user_id) for u in dataset.users}
    for uid, owned in facts.items():
        ingest_document(loaded_db, uid, [f.fact_id for f in owned], EMBEDDER, facts_per_chunk=2)
        for fact in owned:
            answer_query(loaded_db, uid, fact.question, EMBEDDER)
    return loaded_db, facts


def snapshot(db, user_id):
    return {
        t: sorted(tuple(r) for r in db.execute(f"SELECT * FROM {t} WHERE user_id = ?", (user_id,)))
        for t in USER_TABLES
    }


def live_text(db) -> str:
    return "\n".join(
        r[0]
        for q in ("SELECT content FROM artifact_payloads", "SELECT response_payload FROM cache_entries",
                  "SELECT value || question FROM facts")
        for r in db.execute(q)
    )


def database_file(db) -> Path:
    return Path(db.execute("PRAGMA database_list").fetchone()[2])


def statuses(report):
    return {c["component"]: c["status"] for c in report["components"]}


def target_of(facts, index=0):
    uid = next(iter(facts))
    return uid, facts[uid][index]


def test_fact_deletion_removes_record_and_every_descendant(world):
    db, facts = world
    uid, target = target_of(facts)
    before = {r[0] for r in db.execute("SELECT artifact_id FROM artifact_sources WHERE source_fact_id = ?",
                                       (target.fact_id,))}
    report = delete_one_fact(db, uid, target.fact_id, EMBEDDER)
    assert report["status"] == "completed"
    listed = {i["artifact_id"] for i in report["manifest"]}
    assert before <= listed and target.fact_id in listed
    assert {i["status"] for i in report["manifest"]} == {"completed"}
    assert report["manifest_counts"].keys() == {"fact", "document", "chunk", "embedding", "cache_entry"}
    for table, column in (("facts", "fact_id"), ("artifact_sources", "source_fact_id"),
                          ("cache_sources", "source_fact_id")):
        assert db.execute(f"SELECT COUNT(*) FROM {table} WHERE {column} = ?", (target.fact_id,)).fetchone()[0] == 0
    for artifact_id in before:
        for table in ("artifacts", "artifact_payloads", "embeddings"):
            assert not db.execute(f"SELECT 1 FROM {table} WHERE artifact_id = ?", (artifact_id,)).fetchone()
    assert target.value not in live_text(db)
    assert find_orphan_artifacts(db, uid) == []


def test_shared_chunk_is_removed_and_retained_fact_rebuilt(world):
    db, facts = world
    uid, target = target_of(facts)
    partner = facts[uid][1]
    old = db.execute("SELECT artifact_id FROM artifact_payloads WHERE instr(content, ?) > 0 AND instr(content, ?) > 0 "
                     "AND artifact_id LIKE 'chk%'", (target.value, partner.value)).fetchone()[0]
    report = delete_one_fact(db, uid, target.fact_id, EMBEDDER)
    assert statuses(report)["retained_reindex"] == "completed"
    assert not db.execute("SELECT 1 FROM artifacts WHERE artifact_id = ?", (old,)).fetchone()
    for fact in facts[uid][1:]:
        assert fact.value in retrieve(db, uid, fact.question, EMBEDDER)[0].text


def test_without_an_embedder_reindex_is_reported_as_skipped_then_can_be_run(world):
    db, facts = world
    uid, target = target_of(facts)
    report = delete_one_fact(db, uid, target.fact_id)
    assert report["status"] == "completed" and statuses(report)["retained_reindex"] == "skipped"
    again = delete_one_fact(db, uid, target.fact_id, EMBEDDER)
    assert again["already_completed"] and statuses(again)["retained_reindex"] == "completed"


def test_dependent_cache_entries_are_removed_and_others_kept(world):
    db, facts = world
    uid, target = target_of(facts)
    dependent = {r[0] for r in db.execute("SELECT cache_id FROM cache_sources WHERE source_fact_id = ?",
                                          (target.fact_id,))}
    total = db.execute("SELECT COUNT(*) FROM cache_entries").fetchone()[0]
    assert dependent
    delete_one_fact(db, uid, target.fact_id, EMBEDDER)
    remaining = {r[0] for r in db.execute("SELECT cache_id FROM cache_entries")}
    assert not dependent & remaining and len(remaining) == total - len(dependent)
    answer = answer_query(db, uid, target.question, EMBEDDER)
    assert answer is None or target.value not in answer.response


def test_deleted_entries_stay_deleted_after_reopening(world):
    db, facts = world
    uid, target = target_of(facts)
    vectors = [r[0] for r in db.execute(
        "SELECT e.vector FROM embeddings e JOIN artifact_sources s ON s.artifact_id = e.artifact_id "
        "WHERE s.source_fact_id = ?", (target.fact_id,))]
    path = database_file(db)
    assert target.value.encode() in path.read_bytes()
    delete_one_fact(db, uid, target.fact_id, EMBEDDER)
    db.close()
    raw = path.read_bytes()
    assert target.value.encode() not in raw
    assert vectors and all(v not in raw for v in vectors)
    reopened = connect(path)
    for query in (target.question, target.value):
        assert all(target.value not in h.text for h in retrieve(reopened, uid, query, EMBEDDER, top_k=50))
    assert not reopened.execute("SELECT 1 FROM facts WHERE fact_id = ?", (target.fact_id,)).fetchone()
    reopened.close()


def test_whole_user_deletion_and_isolation(world):
    db, facts = world
    victim, *others = facts
    before = {o: snapshot(db, o) for o in others}
    path = database_file(db)
    report = delete_user(db, victim)
    assert report["status"] == "completed"
    assert all(rows == [] for rows in snapshot(db, victim).values())
    assert {o: snapshot(db, o) for o in others} == before
    assert all(f.value.encode() not in path.read_bytes() for f in facts[victim])
    assert retrieve(db, victim, facts[victim][0].question, EMBEDDER) == []


def test_fact_deletion_leaves_other_users_unchanged(world):
    db, facts = world
    uid, target = target_of(facts)
    others = [o for o in facts if o != uid]
    before = {o: snapshot(db, o) for o in others}
    delete_one_fact(db, uid, target.fact_id, EMBEDDER)
    assert {o: snapshot(db, o) for o in others} == before


def test_unauthorized_and_unknown_targets_are_rejected(world):
    db, facts = world
    a, b, *_ = facts
    before = snapshot(db, a)
    for user, fact_id in ((b, facts[a][0].fact_id), (a, "fact_000000000000"), (a, facts[a][0].value)):
        with pytest.raises(DeletionRejected):
            delete_one_fact(db, user, fact_id)
    with pytest.raises(DeletionRejected):
        delete_user(db, "user_000000000000")
    assert snapshot(db, a) == before
    assert db.execute("SELECT COUNT(*) FROM deletion_requests").fetchone()[0] == 0
    events = [tuple(r) for r in db.execute("SELECT * FROM audit_events")]
    assert len(events) == 4 and facts[a][0].value not in json.dumps(events)


def test_repeating_a_deletion_is_safe(world):
    db, facts = world
    uid, target = target_of(facts)
    first = delete_one_fact(db, uid, target.fact_id, EMBEDDER)
    state = snapshot(db, uid)
    second = delete_one_fact(db, uid, target.fact_id, EMBEDDER)
    assert second["already_completed"] and second["request_id"] == first["request_id"]
    assert snapshot(db, uid) == state
    assert delete_user(db, uid)["status"] == "completed"
    assert delete_user(db, uid)["already_completed"]
    assert db.execute("SELECT COUNT(*) FROM deletion_requests").fetchone()[0] == 2


def test_failure_inside_the_delete_step_rolls_back_and_can_be_retried(world, monkeypatch):
    db, facts = world
    uid, target = target_of(facts)
    before = snapshot(db, uid)

    def boom(*_):
        raise sqlite3.OperationalError("injected")

    with monkeypatch.context() as patched:
        patched.setattr(service, "_scan_residual", boom)
        report = delete_one_fact(db, uid, target.fact_id, EMBEDDER)
    assert report["status"] == "failed"
    assert {i["status"] for i in report["manifest"]} == {"failed"}
    after = snapshot(db, uid)
    assert all(len(after[t]) == len(before[t]) for t in USER_TABLES)  # nothing removed
    # Still hidden while the request is unfinished.
    assert all(target.value not in h.text for h in retrieve(db, uid, target.question, EMBEDDER, top_k=50))
    with pytest.raises(InvalidStateError):
        ingest_document(db, uid, [target.fact_id], EMBEDDER)
    retried = delete_one_fact(db, uid, target.fact_id, EMBEDDER)
    assert retried["status"] == "completed" and retried["request_id"] == report["request_id"]


def test_compaction_failure_is_partial_failure_then_retry_completes(world, monkeypatch):
    db, facts = world
    uid, target = target_of(facts)

    def boom(_):
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patched:
        patched.setattr(service, "_compact", boom)
        report = delete_one_fact(db, uid, target.fact_id, EMBEDDER)
    assert report["status"] == "partial_failure"
    assert statuses(report)["storage_compaction"] == "failed"
    assert delete_one_fact(db, uid, target.fact_id, EMBEDDER)["status"] == "completed"


def test_unregistered_copy_blocks_success(world):
    db, facts = world
    uid, target = target_of(facts)
    victim = db.execute("SELECT artifact_id FROM artifact_payloads WHERE instr(content, ?) = 0 AND user_id = ?",
                        (target.value, uid)).fetchone()[0]
    db.execute("UPDATE artifact_payloads SET content = content || ? WHERE artifact_id = ?", (target.value, victim))
    report = delete_one_fact(db, uid, target.fact_id, EMBEDDER)
    assert report["status"] == "failed"
    assert {c["error_code"] for c in report["components"] if c["status"] == "failed"} == {"residual_value_found"}


@pytest.mark.parametrize("scope", ["fact", "user"])
def test_adapter_trained_on_the_data_is_never_reported_complete(world, scope):
    db, facts = world
    uid, target = target_of(facts)
    db.execute("INSERT INTO adapter_builds VALUES ('adapter_0001', ?, 'm/x', 'p', 'active', 1, 't')", (uid,))
    db.execute("INSERT INTO adapter_training_sources VALUES ('adapter_0001', ?, ?)", (target.fact_id, uid))
    run = (lambda: delete_one_fact(db, uid, target.fact_id)) if scope == "fact" else (lambda: delete_user(db, uid))
    for _ in range(2):  # a retry must not turn it into a success
        report = run()
        assert report["status"] == "partial_failure"
        assert statuses(report)["adapters"] == "failed"
    assert not db.execute("SELECT 1 FROM facts WHERE fact_id = ?", (target.fact_id,)).fetchone()
    if scope == "user":
        assert statuses(report)["user_record"] == "skipped"


def test_manifest_is_committed_before_anything_is_removed(world, monkeypatch):
    db, facts = world
    uid, target = target_of(facts)
    seen = {}

    def check(conn, *_):
        other = connect(database_file(db))
        seen["items"] = other.execute("SELECT COUNT(*) FROM deletion_manifest").fetchone()[0]
        seen["fact"] = other.execute("SELECT COUNT(*) FROM facts WHERE fact_id = ?", (target.fact_id,)).fetchone()[0]
        other.close()
        raise sqlite3.OperationalError("stop here")

    monkeypatch.setattr(service, "_delete_rows", check)
    delete_one_fact(db, uid, target.fact_id)
    assert seen["items"] > 0 and seen["fact"] == 1


def test_cannot_run_inside_an_open_transaction(world):
    db, facts = world
    uid, target = target_of(facts)
    with pytest.raises(InvalidStateError), transaction(db):
        delete_one_fact(db, uid, target.fact_id)


def test_pending_user_accepts_no_new_facts(world):
    db, facts = world
    uid, target = target_of(facts)
    db.execute("UPDATE users SET status = 'pending_deletion' WHERE user_id = ?", (uid,))
    with pytest.raises(InvalidStateError):
        add_fact(db, target.model_copy(update={"fact_id": "fact_new00001", "value": "CNRY-NEW-00000001"}))


def test_audit_evidence_and_logs_contain_no_values(world, capsys):
    db, facts = world
    configure_logging("DEBUG", "json")
    uid, target = target_of(facts)
    report = delete_one_fact(db, uid, target.fact_id, EMBEDDER)
    delete_user(db, uid)
    evidence = [
        tuple(r)
        for t in ("deletion_requests", "deletion_manifest", "deletion_components", "deletion_reindex", "audit_events")
        for r in db.execute(f"SELECT * FROM {t}")
    ]
    text = json.dumps([evidence, report]) + capsys.readouterr().err
    assert "deletion_finished" in text
    for fact in facts[uid]:
        assert fact.value not in text and fact.question not in text
    assert "CNRY-" not in text
