"""Versioned storage: history, provenance, concurrency and idempotency."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from ripple.domain.canonical import canonical_hash
from ripple.domain.model import EntityType, RelationType, VerificationStatus
from ripple.graph.view import fingerprint
from ripple.persistence.db import init_db, make_engine
from ripple.persistence.graph_store import (
    AddEvidence,
    ChangeSet,
    CloseDocumentEvidence,
    ConcurrencyError,
    DeleteEntity,
    GraphStore,
    IntegrityError,
    MergeEntities,
    PutEntity,
    PutRelationship,
    StaleBaseError,
    relationship_id,
)
from ripple.persistence.repositories import AuditRepository, DocumentRepository
from sqlalchemy import Engine

E = EntityType
R = RelationType


def _engine(tmp_path: Path) -> Engine:
    eng = make_engine(tmp_path / "t.db")
    init_db(eng)
    return eng


def _cs(store: GraphStore, *ops, base: int | None = None, actor: str = "t") -> ChangeSet:  # type: ignore[no-untyped-def]
    return ChangeSet(
        store.current_version() if base is None else base, actor, "test", "test", tuple(ops)
    )


@pytest.fixture
def store(tmp_path: Path) -> GraphStore:
    return GraphStore(_engine(tmp_path))


def _seed(store: GraphStore) -> None:
    store.commit(
        _cs(
            store,
            PutEntity("a", "Alpha", E.SYSTEM),
            PutEntity("b", "Beta", E.API),
            PutEntity("c", "Gamma", E.PROCESS),
            PutRelationship("b", "a", R.DEPENDS_ON, 900_000),
            PutRelationship("c", "b", R.USES),
        )
    )


def test_every_commit_bumps_the_version_once_and_history_is_readable(store: GraphStore) -> None:
    _seed(store)
    assert store.current_version() == 1
    g1 = store.load()
    assert g1.node_count() == 3 and g1.edge_count() == 2
    store.commit(_cs(store, PutEntity("a", "Alpha Core", E.SYSTEM)))
    store.commit(_cs(store, DeleteEntity("c")))
    assert store.current_version() == 3
    assert store.load(1).node("a").name == "Alpha"
    assert store.load(2).node("a").name == "Alpha Core"
    g3 = store.load(3)
    assert not g3.has_node("c") and g3.edge_count() == 1  # incident relationship closed too
    assert store.load(1).has_node("c")


def test_identical_changes_are_noops(store: GraphStore) -> None:
    _seed(store)
    res = store.commit(
        _cs(
            store,
            PutEntity("a", "Alpha", E.SYSTEM),
            PutRelationship("b", "a", R.DEPENDS_ON, 900_000),
        )
    )
    assert res.noop and store.current_version() == 1


def test_optimistic_concurrency_on_row_versions(store: GraphStore) -> None:
    _seed(store)
    rv = store.entity_row("a")["row_version"]
    store.commit(_cs(store, PutEntity("a", "A2", E.SYSTEM, expected_row_version=rv)))
    with pytest.raises(ConcurrencyError):
        store.commit(_cs(store, PutEntity("a", "A3", E.SYSTEM, expected_row_version=rv)))


def test_stale_base_is_rejected_only_when_touched_sets_overlap(store: GraphStore) -> None:
    _seed(store)
    base = store.current_version()
    store.commit(_cs(store, PutEntity("a", "Alpha 2", E.SYSTEM)))
    with pytest.raises(StaleBaseError):
        store.commit(_cs(store, PutEntity("a", "Alpha 3", E.SYSTEM), base=base))
    ok = store.commit(_cs(store, PutEntity("c", "Gamma 2", E.PROCESS), base=base))
    assert not ok.noop


def test_relationship_survives_while_another_document_supports_it(tmp_path: Path) -> None:
    eng = _engine(tmp_path)
    store, docs = GraphStore(eng), DocumentRepository(eng)
    _seed(store)
    v1 = docs.create_version(
        document_id="d1",
        filename="d1.txt",
        title="d1",
        sha256="x1",
        size=1,
        media_type="text/plain",
        uploaded_by="t",
    )
    v2 = docs.create_version(
        document_id="d2",
        filename="d2.txt",
        title="d2",
        sha256="x2",
        size=1,
        media_type="text/plain",
        uploaded_by="t",
    )
    key = ("b", "a", R.DEPENDS_ON)
    store.commit(
        _cs(
            store,
            AddEvidence("rule", relationship=key, document_version_id=v1["id"], quote="b needs a"),
            AddEvidence("rule", relationship=key, document_version_id=v2["id"], quote="b calls a"),
        )
    )
    rid = relationship_id(*key)
    assert store.load().edge(rid).evidence_count == 2
    # d1 is replaced by a version that no longer mentions the relationship
    store.commit(_cs(store, CloseDocumentEvidence("d1")))
    assert store.load().has_edge(rid) and store.load().edge(rid).evidence_count == 1
    store.commit(_cs(store, CloseDocumentEvidence("d2")))
    assert not store.load().has_edge(rid)  # no support left: retired
    assert store.load(store.current_version() - 1).has_edge(rid)  # but still in history


def test_manually_confirmed_relationships_are_never_retired(store: GraphStore) -> None:
    _seed(store)
    store.commit(_cs(store, PutRelationship("c", "a", R.READS_FROM, manually_confirmed=True)))
    store.commit(_cs(store, CloseDocumentEvidence("nothing")))
    assert store.load().has_edge(relationship_id("c", "a", R.READS_FROM))


def test_merge_moves_relationships_drops_self_loops_and_keeps_history(store: GraphStore) -> None:
    _seed(store)
    store.commit(
        _cs(
            store,
            PutEntity("a2", "Alpha (old name)", E.SYSTEM),
            PutRelationship("c", "a2", R.READS_FROM, 500_000),
            PutRelationship("a2", "a", R.INTEGRATES_WITH),
        )
    )
    before = store.current_version()
    store.commit(_cs(store, MergeEntities("a", "a2")))
    g = store.load()
    assert not g.has_node("a2")
    assert g.has_edge(relationship_id("c", "a", R.READS_FROM))
    assert not any(e.source == e.target for e in g.edges())
    assert "Alpha (old name)" in store.entity_row("a")["aliases"]
    assert store.resolve("a2") == "a"
    assert store.load(before).has_node("a2")


def test_ingestion_merge_never_downgrades_confirmed_status(store: GraphStore) -> None:
    _seed(store)
    store.commit(
        _cs(
            store,
            PutRelationship(
                "b", "a", R.DEPENDS_ON, status=VerificationStatus.INFERRED_AI, merge=True
            ),
        )
    )
    row = store.relationship_row(relationship_id("b", "a", R.DEPENDS_ON))
    assert row["status"] == "confirmed" and row["strength"] == 900_000


def test_invalid_relationships_are_rejected(store: GraphStore) -> None:
    _seed(store)
    with pytest.raises(IntegrityError):
        store.commit(_cs(store, PutRelationship("a", "missing", R.USES)))
    with pytest.raises(IntegrityError):
        store.commit(_cs(store, PutRelationship("a", "a", R.USES)))
    assert store.current_version() == 1


def test_audit_log_is_append_only(tmp_path: Path) -> None:
    eng = _engine(tmp_path)
    audit = AuditRepository(eng)
    audit.record("u", "x", "t", "1")
    with eng.begin() as conn, pytest.raises(Exception, match="append-only"):
        conn.exec_driver_sql("DELETE FROM audit_log")


def test_concurrent_writers_serialise_without_lost_updates(tmp_path: Path) -> None:
    eng = _engine(tmp_path)
    store = GraphStore(eng)
    errors: list[BaseException] = []

    def worker(i: int) -> None:
        try:
            for j in range(10):
                store.commit(
                    ChangeSet(
                        store.current_version(),
                        f"w{i}",
                        "test",
                        "",
                        (PutEntity(f"e{i}-{j}", f"E {i} {j}", E.SYSTEM),),
                    )
                )
        except BaseException as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert store.current_version() == 60
    assert store.load().node_count() == 60


ops_strategy = st.lists(
    st.tuples(
        st.sampled_from(["put", "rename", "delete", "rel", "unrel_doc", "merge"]),
        st.integers(0, 4),
        st.integers(0, 4),
        st.sampled_from([R.DEPENDS_ON, R.USES, R.READS_FROM]),
    ),
    min_size=1,
    max_size=25,
)


@settings(
    max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(steps=ops_strategy)
def test_history_is_immutable_under_random_mutation_sequences(
    tmp_path_factory: pytest.TempPathFactory, steps
) -> None:  # type: ignore[no-untyped-def]
    eng = _engine(tmp_path_factory.mktemp("h"))
    store = GraphStore(eng, cache_size=1)
    docs = DocumentRepository(eng)
    dv = docs.create_version(
        document_id="d",
        filename="d.txt",
        title="d",
        sha256="s",
        size=1,
        media_type="text/plain",
        uploaded_by="t",
    )
    snapshots: dict[int, str] = {0: fingerprint(store.load())}
    for kind, i, j, rel in steps:
        a, b = f"n{i}", f"n{j}"
        g = store.load()
        ops: list = []
        if kind == "put":
            ops = [PutEntity(a, f"Node {i}", E.SYSTEM)]
        elif kind == "rename" and g.has_node(a):
            ops = [PutEntity(a, f"Node {i} v{store.current_version()}", E.SYSTEM)]
        elif kind == "delete" and g.has_node(a):
            ops = [DeleteEntity(a)]
        elif kind == "rel" and g.has_node(a) and g.has_node(b) and a != b:
            ops = [
                PutRelationship(a, b, rel),
                AddEvidence(
                    "rule", relationship=(a, b, rel), document_version_id=dv["id"], quote=f"{a}-{b}"
                ),
            ]
        elif kind == "unrel_doc":
            ops = [CloseDocumentEvidence("d")]
        elif kind == "merge" and g.has_node(a) and g.has_node(b) and a != b:
            ops = [MergeEntities(a, b)]
        if not ops:
            continue
        res = store.commit(ChangeSet(store.current_version(), "t", "test", "", tuple(ops)))
        snapshots[res.version] = fingerprint(store.load())
        # no dangling edges ever
        cur = store.load()
        for e in cur.edges():
            assert cur.has_node(e.source) and cur.has_node(e.target)
    # every historical version, re-read cold, equals the snapshot taken when it was committed
    cold = GraphStore(eng, cache_size=1)
    for v, fp in snapshots.items():
        assert fingerprint(cold.load(v)) == fp, f"history of version {v} changed"
    assert canonical_hash(sorted(snapshots)) == canonical_hash(sorted(snapshots))
