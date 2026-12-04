"""Read-only graph views.

Every analysis in Ripple is written against :class:`GraphView`. ``BaseGraph``
holds one committed graph version in plain sorted adjacency lists; the
simulation overlay implements the same protocol without copying the base.

Ordering contract (relied on for determinism): ``node_ids`` is sorted,
``out_edges`` is sorted by (target, type, id), ``in_edges`` by
(source, type, id), and ``edges`` by id.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from typing import Protocol, runtime_checkable

from ripple.domain.canonical import canonical_hash
from ripple.domain.model import EdgeRecord, EntityRecord


class GraphIntegrityError(ValueError):
    pass


@runtime_checkable
class GraphView(Protocol):
    @property
    def version(self) -> int: ...

    def has_node(self, node_id: str) -> bool: ...

    def node(self, node_id: str) -> EntityRecord: ...

    def node_ids(self) -> Sequence[str]: ...

    def out_edges(self, node_id: str) -> Sequence[EdgeRecord]: ...

    def in_edges(self, node_id: str) -> Sequence[EdgeRecord]: ...

    def has_edge(self, edge_id: str) -> bool: ...

    def edge(self, edge_id: str) -> EdgeRecord: ...

    def edges(self) -> Iterator[EdgeRecord]: ...

    def node_count(self) -> int: ...

    def edge_count(self) -> int: ...

    def is_removed(self, node_id: str) -> bool:
        """True for an entity removed by a simulated change (still visible as a seed)."""
        ...


def _out_key(e: EdgeRecord) -> tuple[str, str, str]:
    return (e.target, e.type.value, e.id)


def _in_key(e: EdgeRecord) -> tuple[str, str, str]:
    return (e.source, e.type.value, e.id)


class BaseGraph:
    """An immutable graph version held as sorted adjacency tuples.

    Construction is O(V log V + E log E); every query is O(1) or returns a
    precomputed tuple.
    """

    __slots__ = ("_edges", "_in", "_nodes", "_order", "_out", "_version")

    def __init__(
        self,
        entities: Iterable[EntityRecord],
        relationships: Iterable[EdgeRecord],
        version: int = 0,
    ) -> None:
        nodes: dict[str, EntityRecord] = {}
        for ent in entities:
            if ent.id in nodes:
                raise GraphIntegrityError(f"duplicate entity id {ent.id}")
            nodes[ent.id] = ent
        edges: dict[str, EdgeRecord] = {}
        out: dict[str, list[EdgeRecord]] = {nid: [] for nid in nodes}
        inc: dict[str, list[EdgeRecord]] = {nid: [] for nid in nodes}
        for e in relationships:
            if e.id in edges:
                raise GraphIntegrityError(f"duplicate relationship id {e.id}")
            if e.source not in nodes or e.target not in nodes:
                raise GraphIntegrityError(
                    f"relationship {e.id} references a missing entity ({e.source} -> {e.target})"
                )
            edges[e.id] = e
            out[e.source].append(e)
            inc[e.target].append(e)
        self._version = version
        self._nodes = nodes
        self._order = tuple(sorted(nodes))
        self._edges = edges
        self._out = {k: tuple(sorted(v, key=_out_key)) for k, v in out.items()}
        self._in = {k: tuple(sorted(v, key=_in_key)) for k, v in inc.items()}

    @property
    def version(self) -> int:
        return self._version

    def has_node(self, node_id: str) -> bool:
        return node_id in self._nodes

    def node(self, node_id: str) -> EntityRecord:
        return self._nodes[node_id]

    def node_ids(self) -> Sequence[str]:
        return self._order

    def out_edges(self, node_id: str) -> Sequence[EdgeRecord]:
        return self._out.get(node_id, ())

    def in_edges(self, node_id: str) -> Sequence[EdgeRecord]:
        return self._in.get(node_id, ())

    def has_edge(self, edge_id: str) -> bool:
        return edge_id in self._edges

    def edge(self, edge_id: str) -> EdgeRecord:
        return self._edges[edge_id]

    def edges(self) -> Iterator[EdgeRecord]:
        for eid in sorted(self._edges):
            yield self._edges[eid]

    def node_count(self) -> int:
        return len(self._nodes)

    def edge_count(self) -> int:
        return len(self._edges)

    def is_removed(self, node_id: str) -> bool:
        return False


def fingerprint(view: GraphView) -> str:
    """Content hash of every live entity and relationship in a view.

    Used to prove that simulations never mutate their base and to tell a
    changed history apart from a changed engine when reproducing a result.
    O(V + E).
    """
    nodes = [view.node(n) for n in view.node_ids()]
    edges = [
        e for e in view.edges() if not (view.is_removed(e.source) or view.is_removed(e.target))
    ]
    return canonical_hash({"nodes": nodes, "edges": edges})


def iter_neighbours(view: GraphView, node_id: str) -> Iterator[str]:
    seen: set[str] = set()
    for e in view.out_edges(node_id):
        if e.target not in seen:
            seen.add(e.target)
            yield e.target
    for e in view.in_edges(node_id):
        if e.source not in seen:
            seen.add(e.source)
            yield e.source
