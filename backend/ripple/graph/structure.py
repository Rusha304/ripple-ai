"""Structural graph analyses: dependency cycles, ordering, paths, diffs, SPOFs.

The *dependency digraph* has an arc ``dependent -> dependency`` for
DEPENDS_ON, USES and READS_FROM (as written), PROVIDES_SERVICE_TO (reversed:
the served party depends on the provider) and WRITES_TO (reversed: the
store's contents depend on the writer). INTEGRATES_WITH is symmetric
coupling and would turn every integration into a two-node cycle, so it is
reported separately and excluded here. Governance and ownership edges carry
no operational dependency.

NetworkX computes strongly connected components; everything it returns is
canonicalised (sorted members, sorted lists, rotated cycles) so results do not
depend on library iteration order.
"""

from __future__ import annotations

import heapq
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Sequence

import networkx as nx

from ripple.config import EngineConfig
from ripple.domain.model import (
    BUSINESS_TYPES,
    Channel,
    EdgeRecord,
    EntityClass,
    Redundancy,
    RelationType,
)
from ripple.domain.rules import RuleSet
from ripple.graph.propagation import TransitionIndex, step_score
from ripple.graph.results import (
    CycleInfo,
    EntityDiff,
    GraphDiff,
    SpofInfo,
    SpofReport,
)
from ripple.graph.view import GraphView

_REVERSED = frozenset({RelationType.PROVIDES_SERVICE_TO, RelationType.WRITES_TO})
_FORWARD = frozenset({RelationType.DEPENDS_ON, RelationType.USES, RelationType.READS_FROM})


def dependency_arc(e: EdgeRecord) -> tuple[str, str] | None:
    """(dependent, dependency) for an operational dependency edge, else None."""
    if e.type in _FORWARD:
        return (e.source, e.target)
    if e.type in _REVERSED:
        return (e.target, e.source)
    return None


def dependency_arcs(
    view: GraphView, nodes: Iterable[str] | None = None
) -> Iterator[tuple[str, str, str]]:
    """Yield (dependent, dependency, edge_id) arcs, optionally induced on ``nodes``.

    With a node set this reads only those nodes' own adjacency, O(sum of their
    degrees), instead of scanning every relationship in the graph.
    """
    if nodes is None:
        for e in view.edges():
            if view.is_removed(e.source) or view.is_removed(e.target):
                continue
            arc = dependency_arc(e)
            if arc is not None:
                yield arc[0], arc[1], e.id
        return
    allowed = frozenset(nodes)
    for n in sorted(allowed):
        if not view.has_node(n) or view.is_removed(n):
            continue
        for e in view.out_edges(n):  # each edge is yielded once, from its source's side
            if view.is_removed(e.target) or e.target not in allowed:
                continue
            arc = dependency_arc(e)
            if arc is not None:
                yield arc[0], arc[1], e.id


def dependency_successors(view: GraphView, n: str) -> Iterator[str]:
    """Entities ``n`` depends on (dependency-digraph successors)."""
    for e in view.out_edges(n):
        arc = dependency_arc(e)
        if arc is not None and arc[0] == n and not view.is_removed(arc[1]):
            yield arc[1]
    for e in view.in_edges(n):
        arc = dependency_arc(e)
        if arc is not None and arc[0] == n and not view.is_removed(arc[1]):
            yield arc[1]


def dependency_predecessors(view: GraphView, n: str) -> Iterator[str]:
    """Entities that depend on ``n``."""
    for e in view.in_edges(n):
        arc = dependency_arc(e)
        if arc is not None and arc[1] == n and not view.is_removed(arc[0]):
            yield arc[0]
    for e in view.out_edges(n):
        arc = dependency_arc(e)
        if arc is not None and arc[1] == n and not view.is_removed(arc[0]):
            yield arc[0]


def _reach(
    view: GraphView, starts: Iterable[str], step: Callable[[GraphView, str], Iterator[str]]
) -> set[str]:
    seen = set(starts)
    stack = list(seen)
    while stack:
        n = stack.pop()
        for m in step(view, n):
            if m not in seen:
                seen.add(m)
                stack.append(m)
    return seen


def cycles_through(view: GraphView, edge_ids: Iterable[str]) -> tuple[CycleInfo, ...]:
    """Dependency cycles that pass through at least one of ``edge_ids``.

    A cycle through arc (u -> v) exists only among nodes reachable from v that
    can also reach u, so strongly connected components are computed on that
    region alone: O(size of the region) instead of O(V + E).
    """
    arcs = []
    for eid in edge_ids:
        if not view.has_edge(eid):
            continue
        e = view.edge(eid)
        arc = dependency_arc(e)
        if arc is not None and not (view.is_removed(arc[0]) or view.is_removed(arc[1])):
            arcs.append((arc[0], arc[1], eid))
    if not arcs:
        return ()
    forward = _reach(view, [v for _u, v, _e in arcs], dependency_successors)
    backward = _reach(view, [u for u, _v, _e in arcs], dependency_predecessors)
    region = forward & backward
    wanted = {e for _u, _v, e in arcs}
    return tuple(c for c in find_cycles(view, region) if wanted & set(c.edges))


def _digraph(arcs: Iterable[tuple[str, str, str]], nodes: Iterable[str]) -> nx.DiGraph[str]:
    g: nx.DiGraph[str] = nx.DiGraph()
    g.add_nodes_from(sorted(nodes))
    for u, v, eid in sorted(arcs):
        if g.has_edge(u, v):
            g[u][v]["ids"].append(eid)
        else:
            g.add_edge(u, v, ids=[eid])
    return g


def _shortest_cycle_through(g: nx.DiGraph[str], start: str, members: frozenset[str]) -> list[str]:
    """BFS for the shortest cycle start -> ... -> start inside ``members``."""
    prev: dict[str, str] = {}
    q: deque[str] = deque([start])
    seen = {start}
    while q:
        u = q.popleft()
        for v in sorted(g.successors(u)):
            if v not in members:
                continue
            if v == start:
                path = [u]
                while path[-1] != start:
                    path.append(prev[path[-1]])
                path.reverse()
                return path
            if v not in seen:
                seen.add(v)
                prev[v] = u
                q.append(v)
    return [start]


def find_cycles(view: GraphView, nodes: Iterable[str] | None = None) -> tuple[CycleInfo, ...]:
    """Dependency cycles (non-trivial SCCs and self-loops). O(V + E)."""
    node_list = list(view.node_ids()) if nodes is None else sorted(set(nodes))
    node_list = [n for n in node_list if view.has_node(n) and not view.is_removed(n)]
    arcs = list(dependency_arcs(view, node_list))
    g = _digraph(arcs, node_list)
    out: list[CycleInfo] = []
    for comp in nx.strongly_connected_components(g):
        members = frozenset(comp)
        start = min(members)
        if len(members) == 1 and not g.has_edge(start, start):
            continue
        cyc = _shortest_cycle_through(g, start, members)
        edge_ids: set[str] = set()
        for u in members:
            for v in g.successors(u):
                if v in members:
                    edge_ids.update(g[u][v]["ids"])
        out.append(
            CycleInfo(nodes=tuple(sorted(members)), cycle=tuple(cyc), edges=tuple(sorted(edge_ids)))
        )
    out.sort(key=lambda c: c.nodes)
    return tuple(out)


def dependency_order(
    view: GraphView, nodes: Iterable[str]
) -> tuple[tuple[tuple[str, ...], ...], tuple[CycleInfo, ...]]:
    """Stages in dependency-first order over the condensation of the induced subgraph.

    Each stage is a group of nodes that must be handled together (a single
    node, or a whole dependency cycle). Among available groups the one with
    the smallest member id goes first, so the order is unique. Kahn's
    algorithm with a heap: O((V + E) log V).
    """
    node_list = sorted({n for n in nodes if view.has_node(n)})
    g = _digraph(dependency_arcs(view, node_list), node_list)
    comps = [tuple(sorted(c)) for c in nx.strongly_connected_components(g)]
    comp_of = {n: i for i, c in enumerate(comps) for n in c}
    # arc dependent -> dependency means dependency must come first
    indeg = [0] * len(comps)
    succ: list[set[int]] = [set() for _ in comps]
    for u, v in g.edges():
        cu, cv = comp_of[u], comp_of[v]
        if cu != cv and cu not in succ[cv]:
            succ[cv].add(cu)
            indeg[cu] += 1
    heap = [(comps[i][0], i) for i in range(len(comps)) if indeg[i] == 0]
    heapq.heapify(heap)
    order: list[tuple[str, ...]] = []
    while heap:
        _, i = heapq.heappop(heap)
        order.append(comps[i])
        for j in sorted(succ[i]):
            indeg[j] -= 1
            if indeg[j] == 0:
                heapq.heappush(heap, (comps[j][0], j))
    cycles = find_cycles(view, node_list)
    return tuple(order), cycles


def shortest_path(
    view: GraphView, source: str, target: str, *, undirected: bool = False, max_hops: int = 12
) -> tuple[str, ...] | None:
    """Shortest relationship path as alternating node and edge ids, or None. BFS, O(V + E)."""
    if not (view.has_node(source) and view.has_node(target)):
        return None
    if source == target:
        return (source,)
    prev: dict[str, tuple[str, str]] = {}
    q: deque[tuple[str, int]] = deque([(source, 0)])
    seen = {source}
    while q:
        u, d = q.popleft()
        if d >= max_hops:
            continue
        nbrs: list[tuple[str, str]] = [(e.target, e.id) for e in view.out_edges(u)]
        if undirected:
            nbrs += [(e.source, e.id) for e in view.in_edges(u)]
        for v, eid in sorted(nbrs):
            if v in seen or view.is_removed(v):
                continue
            seen.add(v)
            prev[v] = (u, eid)
            if v == target:
                out = [v]
                while out[-1] != source:
                    p, pe = prev[out[-1]]
                    out.extend([pe, p])
                out.reverse()
                return tuple(out)
            q.append((v, d + 1))
    return None


def neighbourhood(
    view: GraphView, center: str, *, direction: str = "both", max_hops: int = 2, limit: int = 400
) -> tuple[tuple[str, ...], tuple[str, ...], bool]:
    """Nodes and edges within ``max_hops`` of ``center``; (nodes, edges, truncated).

    ``direction`` is "downstream" (what depends on the node, i.e. who is hit
    if it changes), "upstream" (what it depends on) or "both". Uses the
    dependency digraph orientation for operational edges and raw edges for
    the rest.
    """
    if not view.has_node(center):
        return (), (), False
    nodes = {center}
    edges: set[str] = set()
    frontier = [center]
    truncated = False
    for _ in range(max_hops):
        nxt: list[str] = []
        for u in frontier:
            cand: list[tuple[str, str]] = []
            for e in view.in_edges(u):
                arc = dependency_arc(e)
                is_down = arc is None or arc[1] == u  # e.source depends on u
                if direction == "both" or (direction == "downstream") == is_down:
                    cand.append((e.source, e.id))
            for e in view.out_edges(u):
                arc = dependency_arc(e)
                is_up = arc is None or arc[0] == u  # u depends on e.target
                if direction == "both" or (direction == "upstream") == is_up:
                    cand.append((e.target, e.id))
            for v, eid in sorted(cand):
                if view.is_removed(v):
                    continue
                edges.add(eid)
                if v not in nodes:
                    if len(nodes) >= limit:
                        truncated = True
                        continue
                    nodes.add(v)
                    nxt.append(v)
        frontier = sorted(nxt)
    # keep only edges with both ends retained
    kept = tuple(
        sorted(e for e in edges if view.edge(e).source in nodes and view.edge(e).target in nodes)
    )
    return tuple(sorted(nodes)), kept, truncated


def graph_diff(a: GraphView, b: GraphView) -> GraphDiff:
    """Entity and relationship differences between two views. O(V + E)."""
    a_nodes = {n for n in a.node_ids() if not a.is_removed(n)}
    b_nodes = {n for n in b.node_ids() if not b.is_removed(n)}
    mod_nodes: list[EntityDiff] = []
    for n in sorted(a_nodes & b_nodes):
        x, y = a.node(n), b.node(n)
        if x != y:
            fields = [
                f
                for f in ("name", "type", "criticality", "redundancy", "attributes")
                if getattr(x, f) != getattr(y, f)
            ]
            mod_nodes.append(EntityDiff(n, tuple(fields)))
    a_edges = {e.id: e for e in a.edges() if e.source in a_nodes and e.target in a_nodes}
    b_edges = {e.id: e for e in b.edges() if e.source in b_nodes and e.target in b_nodes}
    mod_edges: list[EntityDiff] = []
    for eid in sorted(a_edges.keys() & b_edges.keys()):
        x2, y2 = a_edges[eid], b_edges[eid]
        if x2 != y2:
            fields = [
                f
                for f in (
                    "source",
                    "target",
                    "type",
                    "strength",
                    "criticality",
                    "status",
                    "evidence_count",
                )
                if getattr(x2, f) != getattr(y2, f)
            ]
            mod_edges.append(EntityDiff(eid, tuple(fields)))
    return GraphDiff(
        from_version=a.version,
        to_version=b.version,
        added_entities=tuple(sorted(b_nodes - a_nodes)),
        removed_entities=tuple(sorted(a_nodes - b_nodes)),
        modified_entities=tuple(mod_nodes),
        added_relationships=tuple(sorted(b_edges.keys() - a_edges.keys())),
        removed_relationships=tuple(sorted(a_edges.keys() - b_edges.keys())),
        modified_relationships=tuple(mod_edges),
    )


def _reverse_avail_scores(
    view: GraphView,
    target: str,
    rules: RuleSet,
    index: TransitionIndex,
    threshold: int,
    max_depth: int,
) -> dict[str, int]:
    """For every origin X: the best AVAIL-only walk score X -> ``target``.

    Single-channel path products do not depend on traversal direction, so one
    reverse best-first search per critical process gives, for every X at
    once, the AVAIL score that process would receive if X were removed.
    Pareto labels (score, hops) keep the depth bound exact.
    """
    best: dict[str, int] = {}
    popped_hops: dict[str, int] = {}
    heap: list[tuple[int, int, str]] = [(-1_000_000, 0, target)]
    while heap:
        neg, hops, node = heapq.heappop(heap)
        if popped_hops.get(node, 1 << 30) <= hops:
            continue
        popped_hops[node] = hops
        score = -neg
        best.setdefault(node, score)
        if hops >= max_depth:
            continue
        for e, origin, t, use_strength, och in index.reverse_transitions(view, node, Channel.AVAIL):
            if och is not Channel.AVAIL or origin == target or view.is_removed(origin):
                continue
            s2 = step_score(score, t, use_strength, e, rules)
            if s2 < threshold or popped_hops.get(origin, 1 << 30) <= hops + 1:
                continue
            heapq.heappush(heap, (-s2, hops + 1, origin))
    best.pop(target, None)
    return best


def spof_analysis(
    view: GraphView, rules: RuleSet, cfg: EngineConfig, index: TransitionIndex | None = None
) -> SpofReport:
    """Entities whose loss would take down several critical business processes.

    X is a single point of failure when its redundancy is not declared
    (``none`` or ``unknown``) and at least ``min_critical_processes``
    critical processes would receive an AVAIL impact of at least
    ``threshold`` if X were removed. Cost: one bounded reverse search per
    critical process, O(K · D · E · log V) worst case.
    """
    idx = index or TransitionIndex(rules)
    critical = [
        n
        for n in view.node_ids()
        if not view.is_removed(n)
        and view.node(n).type in BUSINESS_TYPES
        and view.node(n).criticality in cfg.spof_critical_levels
    ]
    hits: dict[str, dict[str, int]] = {}
    for p in critical:
        for x, s in _reverse_avail_scores(
            view, p, rules, idx, cfg.spof_threshold, cfg.max_depth
        ).items():
            hits.setdefault(x, {})[p] = s
    infos: list[SpofInfo] = []
    for x in sorted(hits):
        ent = view.node(x)
        if ent.cls is not EntityClass.OPERATIONAL:
            continue
        procs = hits[x]
        if len(procs) < cfg.spof_min_critical_processes:
            continue
        if ent.redundancy is Redundancy.NONE:
            status = "confirmed"
        elif ent.redundancy is Redundancy.UNKNOWN:
            status = "unassessed"
        else:
            continue
        infos.append(
            SpofInfo(
                id=x,
                name=ent.name,
                type=ent.type,
                status=status,
                redundancy=ent.redundancy,
                processes=tuple(sorted(procs)),
                max_score=max(procs.values()),
            )
        )
    return SpofReport(
        graph_version=view.version,
        threshold=cfg.spof_threshold,
        min_processes=cfg.spof_min_critical_processes,
        max_depth=cfg.max_depth,
        critical_processes=tuple(critical),
        entities=tuple(infos),
    )


def owners_of(view: GraphView, node: str) -> tuple[EdgeRecord, ...]:
    return tuple(e for e in view.out_edges(node) if e.type is RelationType.OWNED_BY)


def department_of(view: GraphView, node: str, max_hops: int = 3) -> tuple[str, ...]:
    """Departments reached through OWNED_BY (entity -> team -> department)."""
    from ripple.domain.model import EntityType

    found: set[str] = set()
    frontier = [node]
    seen = {node}
    for _ in range(max_hops + 1):
        nxt = []
        for n in frontier:
            if view.node(n).type is EntityType.DEPARTMENT:
                found.add(n)
                continue
            for e in owners_of(view, n):
                if e.target not in seen and not view.is_removed(e.target):
                    seen.add(e.target)
                    nxt.append(e.target)
        frontier = nxt
    return tuple(sorted(found))


def sorted_unique(items: Iterable[str]) -> tuple[str, ...]:
    return tuple(sorted(set(items)))


def ids(seq: Sequence[EdgeRecord]) -> tuple[str, ...]:
    return tuple(e.id for e in seq)
