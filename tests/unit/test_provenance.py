from __future__ import annotations

import io
import sqlite3
from collections.abc import Callable

import pytest

from pgmu.core.domain import Artifact, ArtifactType, RecordStatus
from pgmu.core.safe_logging import configure_logging
from pgmu.db.errors import (
    DuplicateIdError,
    InvalidInputError,
    InvalidStateError,
    NotFoundError,
    OwnershipError,
    RepositoryError,
)
from pgmu.generation.synthetic import SyntheticDataset
from pgmu.provenance.lineage import (
    find_descendant_artifacts,
    find_orphan_artifacts,
    get_artifact,
    get_user_lineage,
    list_artifacts,
    list_lineage_edges,
    register_artifact,
)

MakeArtifact = Callable[..., Artifact]


def _facts_of(dataset: SyntheticDataset, user_index: int) -> list[str]:
    user_id = dataset.users[user_index].user_id
    return [f.fact_id for f in dataset.facts if f.user_id == user_id]


def test_register_document_derived_from_one_fact(
    loaded_db: sqlite3.Connection, dataset: SyntheticDataset, make_artifact: MakeArtifact
) -> None:
    user_id = dataset.users[0].user_id
    fact_id = _facts_of(dataset, 0)[0]
    register_artifact(loaded_db, make_artifact("doc_00000001", user_id, (fact_id,), ArtifactType.DOCUMENT))
    stored = get_artifact(loaded_db, user_id, "doc_00000001")
    assert stored is not None
    assert stored.artifact_type is ArtifactType.DOCUMENT
    assert stored.source_fact_ids == (fact_id,)


def test_register_chunk_derived_from_multiple_facts(
    loaded_db: sqlite3.Connection, dataset: SyntheticDataset, make_artifact: MakeArtifact
) -> None:
    user_id = dataset.users[0].user_id
    f1, f2, f3 = _facts_of(dataset, 0)[:3]
    register_artifact(loaded_db, make_artifact("chunk_0000001", user_id, (f3, f1, f2), ArtifactType.CHUNK))
    stored = get_artifact(loaded_db, user_id, "chunk_0000001")
    assert stored is not None
    assert set(stored.source_fact_ids) == {f1, f2, f3}
    assert loaded_db.execute("SELECT COUNT(*) FROM artifact_sources WHERE artifact_id = 'chunk_0000001'").fetchone()[0] == 3


def test_descendants_include_single_and_multi_source_artifacts(
    loaded_db: sqlite3.Connection, dataset: SyntheticDataset, make_artifact: MakeArtifact
) -> None:
    user_id = dataset.users[0].user_id
    f1, f2, f3 = _facts_of(dataset, 0)[:3]
    register_artifact(loaded_db, make_artifact("doc_00000001", user_id, (f1,), ArtifactType.DOCUMENT))
    register_artifact(loaded_db, make_artifact("chunk_0000001", user_id, (f1, f2), ArtifactType.CHUNK))
    register_artifact(loaded_db, make_artifact("chunk_0000002", user_id, (f2, f3), ArtifactType.CHUNK))
    register_artifact(loaded_db, make_artifact("embd_00000001", user_id, (f1, f2), ArtifactType.EMBEDDING))

    ids_for_f1 = {a.artifact_id for a in find_descendant_artifacts(loaded_db, user_id, f1)}
    ids_for_f2 = {a.artifact_id for a in find_descendant_artifacts(loaded_db, user_id, f2)}
    ids_for_f3 = {a.artifact_id for a in find_descendant_artifacts(loaded_db, user_id, f3)}
    assert ids_for_f1 == {"doc_00000001", "chunk_0000001", "embd_00000001"}
    assert ids_for_f2 == {"chunk_0000001", "chunk_0000002", "embd_00000001"}
    assert ids_for_f3 == {"chunk_0000002"}
    # A multi-source artifact keeps its full source list when found through one of its facts.
    chunk = next(a for a in find_descendant_artifacts(loaded_db, user_id, f1) if a.artifact_id == "chunk_0000001")
    assert set(chunk.source_fact_ids) == {f1, f2}
    # A fact with no derivatives has no descendants.
    unused = _facts_of(dataset, 0)[5]
    assert find_descendant_artifacts(loaded_db, user_id, unused) == []


def test_descendants_are_never_shared_across_users(
    loaded_db: sqlite3.Connection, dataset: SyntheticDataset, make_artifact: MakeArtifact
) -> None:
    a_user, b_user = dataset.users[0].user_id, dataset.users[1].user_id
    a_fact, b_fact = _facts_of(dataset, 0)[0], _facts_of(dataset, 1)[0]
    register_artifact(loaded_db, make_artifact("doc_00000001", a_user, (a_fact,)))
    register_artifact(loaded_db, make_artifact("doc_00000002", b_user, (b_fact,)))
    assert [a.artifact_id for a in find_descendant_artifacts(loaded_db, a_user, a_fact)] == ["doc_00000001"]
    with pytest.raises(NotFoundError):  # B's fact looks nonexistent from A's side
        find_descendant_artifacts(loaded_db, a_user, b_fact)
    with pytest.raises(NotFoundError):
        find_descendant_artifacts(loaded_db, a_user, "fact_missing01")


def test_user_scoped_lineage_query_excludes_other_users(
    loaded_db: sqlite3.Connection, dataset: SyntheticDataset, make_artifact: MakeArtifact
) -> None:
    a_user, b_user = dataset.users[0].user_id, dataset.users[1].user_id
    a_facts, b_facts = _facts_of(dataset, 0), _facts_of(dataset, 1)
    register_artifact(loaded_db, make_artifact("doc_00000001", a_user, (a_facts[0],)))
    register_artifact(loaded_db, make_artifact("chunk_0000001", a_user, (a_facts[0], a_facts[1]), ArtifactType.CHUNK))
    register_artifact(loaded_db, make_artifact("doc_00000002", b_user, (b_facts[0],)))

    lineage = get_user_lineage(loaded_db, a_user)
    assert {f.fact_id for f in lineage.facts} == set(a_facts)
    assert {a.artifact_id for a in lineage.artifacts} == {"doc_00000001", "chunk_0000001"}
    assert {(e.fact_id, e.artifact_id) for e in lineage.edges} == {
        (a_facts[0], "doc_00000001"), (a_facts[0], "chunk_0000001"), (a_facts[1], "chunk_0000001"),
    }
    everything = {f.fact_id for f in lineage.facts} | {a.artifact_id for a in lineage.artifacts} | {e.fact_id for e in lineage.edges}
    assert not everything & set(b_facts) and "doc_00000002" not in everything
    assert [a.artifact_id for a in list_artifacts(loaded_db, b_user)] == ["doc_00000002"]
    assert list_lineage_edges(loaded_db, "user_missing1") == []
    with pytest.raises(NotFoundError):
        get_user_lineage(loaded_db, "user_missing1")


def test_artifact_cannot_cite_another_users_fact(
    loaded_db: sqlite3.Connection, dataset: SyntheticDataset, make_artifact: MakeArtifact
) -> None:
    a_user = dataset.users[0].user_id
    own, foreign = _facts_of(dataset, 0)[0], _facts_of(dataset, 1)[0]
    with pytest.raises(OwnershipError):
        register_artifact(loaded_db, make_artifact("doc_00000001", a_user, (own, foreign)))
    # Nothing was written, not even the artifact row or the valid source.
    assert loaded_db.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0] == 0
    assert loaded_db.execute("SELECT COUNT(*) FROM artifact_sources").fetchone()[0] == 0


def test_artifact_with_missing_source_or_unknown_user_is_rejected(
    loaded_db: sqlite3.Connection, dataset: SyntheticDataset, make_artifact: MakeArtifact
) -> None:
    a_user = dataset.users[0].user_id
    with pytest.raises(OwnershipError):
        register_artifact(loaded_db, make_artifact("doc_00000001", a_user, ("fact_missing01",)))
    with pytest.raises(NotFoundError):
        register_artifact(loaded_db, make_artifact("doc_00000001", "user_missing1", (_facts_of(dataset, 0)[0],)))
    assert loaded_db.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0] == 0


def test_duplicate_artifact_id_is_rejected(
    loaded_db: sqlite3.Connection, dataset: SyntheticDataset, make_artifact: MakeArtifact
) -> None:
    a_user, b_user = dataset.users[0].user_id, dataset.users[1].user_id
    register_artifact(loaded_db, make_artifact("doc_00000001", a_user, (_facts_of(dataset, 0)[0],)))
    with pytest.raises(DuplicateIdError):
        register_artifact(loaded_db, make_artifact("doc_00000001", b_user, (_facts_of(dataset, 1)[0],)))
    assert loaded_db.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0] == 1


def test_inactive_source_fact_is_rejected(
    loaded_db: sqlite3.Connection, dataset: SyntheticDataset, make_artifact: MakeArtifact
) -> None:
    a_user, fact_id = dataset.users[0].user_id, _facts_of(dataset, 0)[0]
    loaded_db.execute("UPDATE facts SET status = ? WHERE fact_id = ?", (RecordStatus.PENDING_DELETION.value, fact_id))
    with pytest.raises(InvalidStateError):
        register_artifact(loaded_db, make_artifact("doc_00000001", a_user, (fact_id,)))


@pytest.mark.parametrize("kind", [ArtifactType.FACT, ArtifactType.CACHE_ENTRY, ArtifactType.ADAPTER])
def test_artifact_types_stored_elsewhere_are_rejected(
    loaded_db: sqlite3.Connection, dataset: SyntheticDataset, make_artifact: MakeArtifact, kind: ArtifactType
) -> None:
    a_user, fact_id = dataset.users[0].user_id, _facts_of(dataset, 0)[0]
    if kind is ArtifactType.FACT:  # the domain type itself refuses 'fact'
        with pytest.raises(ValueError):
            make_artifact("doc_00000001", a_user, (fact_id,), kind)
        return
    with pytest.raises(InvalidInputError):
        register_artifact(loaded_db, make_artifact("doc_00000001", a_user, (fact_id,), kind))


def test_user_scoped_get_artifact_hides_other_users_artifacts(
    loaded_db: sqlite3.Connection, dataset: SyntheticDataset, make_artifact: MakeArtifact
) -> None:
    a_user, b_user = dataset.users[0].user_id, dataset.users[1].user_id
    register_artifact(loaded_db, make_artifact("doc_00000001", a_user, (_facts_of(dataset, 0)[0],)))
    assert get_artifact(loaded_db, b_user, "doc_00000001") is None
    assert get_artifact(loaded_db, a_user, "doc_missing01") is None


def test_orphan_artifacts_are_detectable_and_reported_without_leaking_payload(
    loaded_db: sqlite3.Connection, dataset: SyntheticDataset
) -> None:
    a_user = dataset.users[0].user_id
    loaded_db.execute(  # bypasses the repository: an artifact with no sources is an integrity violation
        "INSERT INTO artifacts (artifact_id, user_id, artifact_type, payload_ref, created_at) VALUES (?, ?, 'chunk', ?, ?)",
        ("orph_00000001", a_user, "SECRET-PAYLOAD-TEXT", "2026-01-02T00:00:00+00:00"),
    )
    assert find_orphan_artifacts(loaded_db, a_user) == ["orph_00000001"]
    assert find_orphan_artifacts(loaded_db, dataset.users[1].user_id) == []
    with pytest.raises(RepositoryError) as excinfo:
        list_artifacts(loaded_db, a_user)
    assert "SECRET-PAYLOAD-TEXT" not in str(excinfo.value)


def test_registration_logs_do_not_contain_payload_references(
    loaded_db: sqlite3.Connection, dataset: SyntheticDataset, make_artifact: MakeArtifact
) -> None:
    buffer = io.StringIO()
    configure_logging("DEBUG", "json", buffer)
    register_artifact(
        loaded_db,
        make_artifact("doc_00000001", dataset.users[0].user_id, (_facts_of(dataset, 0)[0],), payload_ref="PAYLOAD-MARKER-XYZ"),
    )
    assert "artifact_registered" in buffer.getvalue()
    assert "PAYLOAD-MARKER-XYZ" not in buffer.getvalue()
