"""Copy-on-write overlay: a base graph plus a delta of typed operations.

The overlay never copies or mutates the base. Queries for nodes the delta does
not touch return the base's precomputed tuples directly (O(1)); touched nodes
get merged, re-sorted adjacency computed once and cached. Building an overlay
costs O(|delta| log |delta|) plus the degree of touched nodes.

Removed entities become *tombstones*: ``is_removed`` is true, they disappear
from ``node_ids``, structural analyses ignore them, but their remaining edges
stay visible so the removal can be analysed as an impact seed and so
dependents still attached to a removed entity show up as broken.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum

from ripple.domain.model import SCALE, EdgeRecord, EntityRecord, RelationType
from ripple.graph.view import GraphIntegrityError, GraphView


class Aspect(StrEnum):
    INTERFACE = "interface"
    BEHAVIOR = "behavior"
    POLICY = "policy"
    ORG = "org"


@dataclass(frozen=True, slots=True)
class AddEntity:
    entity: EntityRecord


@dataclass(frozen=True, slots=True)
class RemoveEntity:
    entity_id: str


@dataclass(frozen=True, slots=True)
class ModifyEntity:
    """A change to an entity that does not alter structure.

    ``severity`` scales the seed (1.0 = the full change); simulations use it
    for user-asserted parity, e.g. a replacement with 80 % behavioural parity
    is a behaviour change of severity 0.2.
    """

    entity_id: str
    aspect: Aspect
    severity: int = SCALE
    attributes: tuple[tuple[str, object], ...] = ()


@dataclass(frozen=True, slots=True)
class AddRelationship:
    edge: EdgeRecord


@dataclass(frozen=True, slots=True)
class RemoveRelationship:
    edge_id: str


@dataclass(frozen=True, slots=True)
class Retarget:
    """Move one end of a relationship from ``old_endpoint`` to ``new_endpoint``.

    ``compatibility`` (micro-units) is how much of the old contract the new
    endpoint honours; the party that stays attached carries a CONTRACT
    obligation scaled by ``1 - compatibility``.
    """

    edge_id: str
    old_endpoint: str
    new_endpoint: str
    compatibility: int = 0

    @property
    def new_edge_id(self) -> str:
        return f"{self.edge_id}@{self.new_endpoint}"


@dataclass(frozen=True, slots=True)
class ModifyRelationship:
    edge_id: str
    strength: int | None = None
    clear_strength: bool = False


Op = (
    AddEntity
    | RemoveEntity
    | ModifyEntity
    | AddRelationship
    | RemoveRelationship
    | Retarget
    | ModifyRelationship
)


def op_kind(op: Op) -> str:
    return type(op).__name__


def _out_key(e: EdgeRecord) -> tuple[str, str, str]:
    return (e.target, e.type.value, e.id)


def _in_key(e: EdgeRecord) -> tuple[str, str, str]:
    return (e.source, e.type.value, e.id)


class OverlayGraph:
    """A :class:`GraphView` = base view + ordered delta. The base is never modified."""

    def __init__(self, base: GraphView, ops: Sequence[Op], version: int | None = None) -> None:
        self._base = base
        self._ops = tuple(ops)
        self._version = base.version if version is None else version
        self._added_nodes: dict[str, EntityRecord] = {}
        self._node_over: dict[str, EntityRecord] = {}
        self._removed_nodes: set[str] = set()
        self._added_edges: dict[str, EdgeRecord] = {}
        self._edge_over: dict[str, EdgeRecord] = {}
        self._removed_edges: set[str] = set()
        self.retargeted: dict[str, str] = {}  # new edge id -> original edge id
        for op in self._ops:
            self._apply(op)
        touched: set[str] = set()
        for eid in self._removed_edges:
            e = self._base_or_added_edge(eid, include_removed=True)
            if e is not None:
                touched.update((e.source, e.target))
        for e in self._added_edges.values():
            touched.update((e.source, e.target))
        for e in self._edge_over.values():
            touched.update((e.source, e.target))
        self._touched = touched
        self._out_cache: dict[str, tuple[EdgeRecord, ...]] = {}
        self._in_cache: dict[str, tuple[EdgeRecord, ...]] = {}
        self._order: tuple[str, ...] | None = None

    # -- delta application -------------------------------------------------
    def _base_or_added_edge(self, eid: str, include_removed: bool = False) -> EdgeRecord | None:
        if not include_removed and eid in self._removed_edges:
            return None
        if eid in self._edge_over:
            return self._edge_over[eid]
        if eid in self._added_edges:
            return self._added_edges[eid]
        if self._base.has_edge(eid):
            return self._base.edge(eid)
        return None

    def _live_node(self, nid: str) -> bool:
        if nid in self._removed_nodes:
            return False
        return nid in self._added_nodes or self._base.has_node(nid)

    def _apply(self, op: Op) -> None:
        match op:
            case AddEntity(entity=ent):
                if self._live_node(ent.id):
                    raise GraphIntegrityError(f"entity {ent.id} already exists")
                self._added_nodes[ent.id] = ent
                self._removed_nodes.discard(ent.id)
            case RemoveEntity(entity_id=nid):
                if not self._live_node(nid):
                    raise GraphIntegrityError(f"cannot remove missing entity {nid}")
                self._removed_nodes.add(nid)
            case ModifyEntity(entity_id=nid, attributes=attrs):
                if not self._live_node(nid):
                    raise GraphIntegrityError(f"cannot modify missing entity {nid}")
                if attrs:
                    cur = self.node(nid)
                    merged = dict(cur.attributes)
                    merged.update(dict(attrs))
                    rec = replace(cur, attributes=merged)
                    if nid in self._added_nodes:
                        self._added_nodes[nid] = rec
                    else:
                        self._node_over[nid] = rec
            case AddRelationship(edge=e):
                if self._base_or_added_edge(e.id) is not None:
                    raise GraphIntegrityError(f"relationship {e.id} already exists")
                for end in (e.source, e.target):
                    if not self._live_node(end):
                        raise GraphIntegrityError(f"relationship {e.id} references missing {end}")
                self._added_edges[e.id] = e
                self._removed_edges.discard(e.id)
            case RemoveRelationship(edge_id=eid):
                if self._base_or_added_edge(eid) is None:
                    raise GraphIntegrityError(f"cannot remove missing relationship {eid}")
                self._removed_edges.add(eid)
            case Retarget(edge_id=eid, old_endpoint=old, new_endpoint=new):
                cur_e = self._base_or_added_edge(eid)
                if cur_e is None:
                    raise GraphIntegrityError(f"cannot retarget missing relationship {eid}")
                if not self._live_node(new):
                    raise GraphIntegrityError(f"retarget endpoint {new} does not exist")
                if cur_e.source == old:
                    moved = replace(cur_e, id=op.new_edge_id, source=new)
                elif cur_e.target == old:
                    moved = replace(cur_e, id=op.new_edge_id, target=new)
                else:
                    raise GraphIntegrityError(f"{old} is not an endpoint of {eid}")
                self._removed_edges.add(eid)
                self._added_edges[moved.id] = moved
                self.retargeted[moved.id] = self.retargeted.get(eid, eid)
            case ModifyRelationship(edge_id=eid, strength=s, clear_strength=clear):
                old_e = self._base_or_added_edge(eid)
                if old_e is None:
                    raise GraphIntegrityError(f"cannot modify missing relationship {eid}")
                new_e = replace(
                    old_e, strength=None if clear else (s if s is not None else old_e.strength)
                )
                if eid in self._added_edges:
                    self._added_edges[eid] = new_e
                else:
                    self._edge_over[eid] = new_e

    # -- GraphView ---------------------------------------------------------
    @property
    def version(self) -> int:
        return self._version

    @property
    def base(self) -> GraphView:
        return self._base

    @property
    def ops(self) -> tuple[Op, ...]:
        return self._ops

    def has_node(self, node_id: str) -> bool:
        return node_id in self._added_nodes or self._base.has_node(node_id)

    def is_removed(self, node_id: str) -> bool:
        return node_id in self._removed_nodes or self._base.is_removed(node_id)

    def node(self, node_id: str) -> EntityRecord:
        if node_id in self._added_nodes:
            return self._added_nodes[node_id]
        if node_id in self._node_over:
            return self._node_over[node_id]
        return self._base.node(node_id)

    def node_ids(self) -> Sequence[str]:
        if self._order is None:
            live = (set(self._base.node_ids()) | set(self._added_nodes)) - self._removed_nodes
            self._order = tuple(sorted(live))
        return self._order

    def _merge(
        self, node_id: str, base_list: Sequence[EdgeRecord], outgoing: bool
    ) -> tuple[EdgeRecord, ...]:
        out: list[EdgeRecord] = []
        for e in base_list:
            if e.id in self._removed_edges:
                continue
            out.append(self._edge_over.get(e.id, e))
        for e in self._added_edges.values():
            if e.id in self._removed_edges:
                continue  # added in an earlier operation, removed in a later one
            if (e.source if outgoing else e.target) == node_id:
                out.append(e)
        out.sort(key=_out_key if outgoing else _in_key)
        return tuple(out)

    def out_edges(self, node_id: str) -> Sequence[EdgeRecord]:
        if node_id not in self._touched:
            return self._base.out_edges(node_id)
        cached = self._out_cache.get(node_id)
        if cached is None:
            cached = self._merge(node_id, self._base.out_edges(node_id), True)
            self._out_cache[node_id] = cached
        return cached

    def in_edges(self, node_id: str) -> Sequence[EdgeRecord]:
        if node_id not in self._touched:
            return self._base.in_edges(node_id)
        cached = self._in_cache.get(node_id)
        if cached is None:
            cached = self._merge(node_id, self._base.in_edges(node_id), False)
            self._in_cache[node_id] = cached
        return cached

    def has_edge(self, edge_id: str) -> bool:
        return self._base_or_added_edge(edge_id) is not None

    def edge(self, edge_id: str) -> EdgeRecord:
        e = self._base_or_added_edge(edge_id)
        if e is None:
            # removed edges remain addressable for path reporting
            e = self._base_or_added_edge(edge_id, include_removed=True)
        if e is None:
            raise KeyError(edge_id)
        return e

    def edges(self) -> Iterator[EdgeRecord]:
        ids = {e.id for e in self._base.edges()} | set(self._added_edges)
        for eid in sorted(ids - self._removed_edges):
            e = self._base_or_added_edge(eid)
            if e is not None:
                yield e

    def node_count(self) -> int:
        return len(self.node_ids())

    def edge_count(self) -> int:
        return sum(1 for _ in self.edges())

    # -- reporting helpers -------------------------------------------------
    def dangling_edges(self) -> tuple[EdgeRecord, ...]:
        """Live relationships still attached to a removed entity (broken dependencies)."""
        out = []
        for nid in sorted(self._removed_nodes):
            for e in (*self.in_edges(nid), *self.out_edges(nid)):
                other = e.other(nid)
                if not self.is_removed(other):
                    out.append(e)
        return tuple(sorted({e.id: e for e in out}.values(), key=lambda e: e.id))

    def added_relationship_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._added_edges))

    def removed_relationship_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._removed_edges))


def materialise(view: GraphView) -> tuple[list[EntityRecord], list[EdgeRecord]]:
    """Full copy of a view's live content (used by tests and the full-copy benchmark)."""
    nodes = [view.node(n) for n in view.node_ids()]
    live = set(view.node_ids())
    edges = [e for e in view.edges() if e.source in live and e.target in live]
    return nodes, edges


OPERATIONAL_RELATIONS = frozenset(
    {
        RelationType.DEPENDS_ON,
        RelationType.USES,
        RelationType.READS_FROM,
        RelationType.WRITES_TO,
        RelationType.INTEGRATES_WITH,
        RelationType.PROVIDES_SERVICE_TO,
    }
)
