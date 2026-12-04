"""Overlay graph against a naive reference implementation under random operation sequences."""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st
from ripple.domain.model import EdgeRecord, EntityRecord, EntityType, RelationType
from ripple.graph.overlay import (
    AddEntity,
    AddRelationship,
    Op,
    OverlayGraph,
    RemoveEntity,
    RemoveRelationship,
    Retarget,
)
from ripple.graph.view import BaseGraph, GraphIntegrityError, fingerprint

RELS = [RelationType.DEPENDS_ON, RelationType.READS_FROM, RelationType.WRITES_TO]


def _base() -> BaseGraph:
    names = [f"n{i}" for i in range(5)]
    ents = [EntityRecord(n, n, EntityType.SYSTEM) for n in names]
    edges = [
        EdgeRecord(f"b{i}", names[i], names[(i + 1) % 5], RELS[i % 3], 500_000) for i in range(5)
    ]
    return BaseGraph(ents, edges, 1)


def _reference(base: BaseGraph, ops: list[Op]) -> tuple[set[str], dict[str, EdgeRecord], set[str]]:
    nodes = set(base.node_ids())
    removed: set[str] = set()
    edges = {e.id: e for e in base.edges()}
    for op in ops:
        if isinstance(op, AddEntity):
            nodes.add(op.entity.id)
        elif isinstance(op, RemoveEntity):
            removed.add(op.entity_id)
        elif isinstance(op, AddRelationship):
            edges[op.edge.id] = op.edge
        elif isinstance(op, RemoveRelationship):
            edges.pop(op.edge_id)
        elif isinstance(op, Retarget):
            e = edges.pop(op.edge_id)
            if e.source == op.old_endpoint:
                e = EdgeRecord(
                    op.new_edge_id,
                    op.new_endpoint,
                    e.target,
                    e.type,
                    e.strength,
                    e.criticality,
                    e.status,
                )
            else:
                e = EdgeRecord(
                    op.new_edge_id,
                    e.source,
                    op.new_endpoint,
                    e.type,
                    e.strength,
                    e.criticality,
                    e.status,
                )
            edges[e.id] = e
    return nodes, edges, removed


op_spec = st.lists(
    st.tuples(
        st.sampled_from(["add_e", "add_r", "rm_r", "retarget", "rm_e"]),
        st.integers(0, 7),
        st.integers(0, 7),
        st.integers(0, 2),
    ),
    max_size=14,
)


@settings(max_examples=300, deadline=None)
@given(steps=op_spec)
def test_overlay_adjacency_matches_reference(steps: list[tuple[str, int, int, int]]) -> None:
    base = _base()
    ops: list[Op] = []
    for kind, a, b, r in steps:
        nodes, edges, removed = _reference(base, ops)
        live = sorted(nodes - removed)
        cand: Op | None = None
        if kind == "add_e":
            nid = f"x{a}"
            if nid not in nodes:
                cand = AddEntity(EntityRecord(nid, nid, EntityType.API))
        elif kind == "add_r" and len(live) >= 2:
            s, t = live[a % len(live)], live[b % len(live)]
            eid = f"a{len(ops)}"
            if s != t:
                cand = AddRelationship(EdgeRecord(eid, s, t, RELS[r], 700_000))
        elif kind == "rm_r" and edges:
            cand = RemoveRelationship(sorted(edges)[a % len(edges)])
        elif kind == "retarget" and edges and live:
            e = edges[sorted(edges)[a % len(edges)]]
            new = live[b % len(live)]
            if (
                new not in (e.source, e.target)
                and Retarget(e.id, e.target, new).new_edge_id not in edges
            ):
                cand = Retarget(e.id, e.target, new)
        elif kind == "rm_e" and live:
            cand = RemoveEntity(live[a % len(live)])
        if cand is not None:
            ops.append(cand)
    before = fingerprint(base)
    try:
        ov = OverlayGraph(base, ops)
    except GraphIntegrityError:
        return
    nodes, edges, removed = _reference(base, ops)
    assert set(ov.node_ids()) == nodes - removed
    assert {e.id for e in ov.edges()} == set(edges)
    for n in nodes:
        assert {e.id for e in ov.out_edges(n)} == {e.id for e in edges.values() if e.source == n}
        assert {e.id for e in ov.in_edges(n)} == {e.id for e in edges.values() if e.target == n}
        outs = list(ov.out_edges(n))
        assert outs == sorted(outs, key=lambda e: (e.target, e.type.value, e.id))
    assert fingerprint(base) == before
