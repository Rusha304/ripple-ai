"""Bounded, change-specific impact propagation.

Algorithm
---------
States are ``(node, channel)`` with channel AVAIL or DATA. A walk's score is
the product of rule coefficients (and edge strengths where the rule says so),
all in [0, 1], so scores never increase along a walk. We run a best-first
search that keeps, per state, a Pareto front of labels ``(score, hops)``:

* labels are popped in non-increasing score order (ties broken totally, see
  ``_key``), so the first label popped for a state carries its best score;
* a popped label is discarded if a label for the same state, or an AVAIL
  label for the same node when this one is DATA, was popped earlier with no
  more hops. Earlier pops have at least the same score, and the rule-table
  invariant (AVAIL transitions dominate DATA transitions) makes that label
  able to follow any continuation at least as well;
* labels with ``hops == max_depth`` are not expanded.

Keeping fewer-hop labels makes the depth bound exact: the result equals the
maximum over all rule-valid walks of at most ``max_depth`` hops, and raising
the bound never removes a node. Because every prefix of a walk scores at least
as much as the walk, pruning below ``min_impact`` is exact as well.

Complexity: at most ``D`` labels per state, ``C = 2`` channels, so
O(D·C·E·log(D·C·V)) time and O(D·C·V) space in the worst case; in practice
the Pareto fronts are tiny and the search touches only the impacted region.
"""

from __future__ import annotations

import heapq
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field

from ripple.config import EngineConfig
from ripple.domain.model import (
    SCALE,
    Channel,
    EdgeRecord,
    RelationType,
    VerificationStatus,
    mul,
)
from ripple.domain.rules import Direction, RuleSet, Transition
from ripple.graph.view import GraphView

_CH_ORD = {Channel.AVAIL: 0, Channel.DATA: 1}
_INF = 1 << 30


@dataclass(frozen=True, slots=True)
class Seed:
    """Where impact enters the search.

    ``origin`` and ``via_edge`` describe how the seed itself arose (for
    example the far end of a removed relationship), so reported paths are
    complete.
    """

    node: str
    channel: Channel
    score: int
    hops: int = 0
    origin: str | None = None
    via_edge: str | None = None


@dataclass(frozen=True, slots=True)
class PathStep:
    node: str
    channel: Channel | None
    score: int
    edge: str | None
    relation: RelationType | None


@dataclass(frozen=True, slots=True)
class NodeBest:
    node: str
    channel: Channel
    score: int
    hops: int
    min_hops: int
    label: int


@dataclass(slots=True)
class PropagationStats:
    labels_pushed: int = 0
    labels_popped: int = 0
    dominated: int = 0
    below_threshold: int = 0
    edges_scanned: int = 0


@dataclass(slots=True)
class PropagationLimits:
    depth_truncated: int = 0
    depth_truncated_best: int = 0
    visit_truncated: bool = False
    omitted_upper_bound: int = 0


@dataclass(slots=True)
class Propagation:
    labels: list[tuple[str, Channel, int, int, int, str | None]]
    seeds: dict[int, Seed]
    best: dict[str, NodeBest]
    stats: PropagationStats
    limits: PropagationLimits
    view: GraphView
    first_label: dict[tuple[str, Channel], int] = field(default_factory=dict)

    def path(self, node: str) -> tuple[PathStep, ...]:
        """Best path to ``node``, origin first. Node-simple by construction."""
        return self.label_path(self.best[node].label)

    def _rel(self, edge_id: str | None) -> RelationType | None:
        if edge_id is None or not self.view.has_edge(edge_id):
            return None
        return self.view.edge(edge_id).type

    def label_path(self, idx: int) -> tuple[PathStep, ...]:
        steps: list[PathStep] = []
        while True:
            node, ch, score, _hops, pred, edge_id = self.labels[idx]
            if pred < 0:
                seed = self.seeds[idx]
                steps.append(PathStep(node, ch, score, seed.via_edge, self._rel(seed.via_edge)))
                if seed.origin is not None:
                    steps.append(PathStep(seed.origin, None, SCALE, None, None))
                break
            steps.append(PathStep(node, ch, score, edge_id, self._rel(edge_id)))
            idx = pred
        steps.reverse()
        return tuple(steps)

    def score_of(self, node: str, channel: Channel) -> int | None:
        i = self.first_label.get((node, channel))
        return None if i is None else self.labels[i][2]


class TransitionIndex:
    """Per relation type, the flows applicable in each direction."""

    __slots__ = ("backward", "forward", "rules")

    def __init__(self, rules: RuleSet) -> None:
        self.rules = rules
        back: dict[RelationType, list[tuple[bool, Transition | None, Transition | None]]] = {}
        fwd: dict[RelationType, list[tuple[bool, Transition | None, Transition | None]]] = {}
        for rel, row in rules.relations.items():
            for f in row.flows:
                entry = (f.use_strength, f.avail, f.data)
                if f.direction in (Direction.BACKWARD, Direction.BOTH):
                    back.setdefault(rel, []).append(entry)
                if f.direction in (Direction.FORWARD, Direction.BOTH):
                    fwd.setdefault(rel, []).append(entry)
        self.backward = back
        self.forward = fwd

    def transitions(
        self, view: GraphView, node: str, channel: Channel
    ) -> Iterator[tuple[EdgeRecord, str, Transition, bool]]:
        """Yield (edge, receiver, transition, use_strength) in deterministic order."""
        avail = channel is Channel.AVAIL
        for e in view.in_edges(node):
            for use_strength, ta, td in self.backward.get(e.type, ()):
                t = ta if avail else td
                if t is not None:
                    yield e, e.source, t, use_strength
        for e in view.out_edges(node):
            for use_strength, ta, td in self.forward.get(e.type, ()):
                t = ta if avail else td
                if t is not None:
                    yield e, e.target, t, use_strength

    def reverse_transitions(
        self, view: GraphView, node: str, channel: Channel
    ) -> Iterator[tuple[EdgeRecord, str, Transition, bool, Channel]]:
        """Transitions that *arrive* at ``node`` on ``channel``.

        Yields (edge, origin, transition, use_strength, origin_channel).
        """
        for e in view.out_edges(node):  # node is the source: backward flows arrive here
            for use_strength, ta, td in self.backward.get(e.type, ()):
                if ta is not None and ta.to is channel:
                    yield e, e.target, ta, use_strength, Channel.AVAIL
                if td is not None and td.to is channel:
                    yield e, e.target, td, use_strength, Channel.DATA
        for e in view.in_edges(node):  # node is the target: forward flows arrive here
            for use_strength, ta, td in self.forward.get(e.type, ()):
                if ta is not None and ta.to is channel:
                    yield e, e.source, ta, use_strength, Channel.AVAIL
                if td is not None and td.to is channel:
                    yield e, e.source, td, use_strength, Channel.DATA


def edge_weight(e: EdgeRecord, rules: RuleSet) -> int:
    return e.strength if e.strength is not None else rules.unknown_strength


def step_score(score: int, t: Transition, use_strength: bool, e: EdgeRecord, rules: RuleSet) -> int:
    s = mul(score, t.coef)
    if use_strength:
        s = mul(s, edge_weight(e, rules))
    return s


def propagate(
    view: GraphView,
    seeds: Sequence[Seed],
    rules: RuleSet,
    cfg: EngineConfig,
    *,
    index: TransitionIndex | None = None,
    absorbing: Iterable[str] = (),
    excluded_edges: Iterable[str] = (),
    max_depth: int | None = None,
) -> Propagation:
    idx = index or TransitionIndex(rules)
    absorbing_set = frozenset(absorbing)
    excluded = frozenset(excluded_edges)
    depth = cfg.max_depth if max_depth is None else max_depth
    min_impact = cfg.min_impact
    stats = PropagationStats()
    limits = PropagationLimits()

    # heap entry: (-score, hops, node, ch_ord, pred_node, edge_id, pred_ch_ord, pred_label, seed_no)
    heap: list[tuple[int, int, str, int, str, str, int, int, int]] = []
    seed_list = sorted(
        seeds, key=lambda s: (-s.score, s.hops, s.node, _CH_ORD[s.channel], s.via_edge or "")
    )
    for i, s in enumerate(seed_list):
        if s.channel not in _CH_ORD:
            raise ValueError(f"seeds must be AVAIL or DATA, got {s.channel}")
        if s.score < min_impact:
            stats.below_threshold += 1
            continue
        heapq.heappush(
            heap, (-s.score, s.hops, s.node, _CH_ORD[s.channel], "", s.via_edge or "", -1, -1, i)
        )
        stats.labels_pushed += 1

    labels: list[tuple[str, Channel, int, int, int, str | None]] = []
    seeds_by_label: dict[int, Seed] = {}
    popped: dict[tuple[str, Channel], int] = {}
    first_label: dict[tuple[str, Channel], int] = {}
    best: dict[str, NodeBest] = {}
    min_hops: dict[str, int] = {}
    channels = (Channel.AVAIL, Channel.DATA)

    while heap:
        neg, hops, node, cho, _pn, edge_id, _pco, pred, seed_no = heap[0]
        score = -neg
        ch = channels[cho]
        if popped.get((node, ch), _INF) <= hops or (
            ch is Channel.DATA and popped.get((node, Channel.AVAIL), _INF) <= hops
        ):
            heapq.heappop(heap)
            stats.dominated += 1
            continue
        if node not in best and len(best) >= cfg.max_visited:
            limits.visit_truncated = True
            limits.omitted_upper_bound = score
            break
        heapq.heappop(heap)
        stats.labels_popped += 1
        popped[(node, ch)] = hops
        li = len(labels)
        labels.append((node, ch, score, hops, pred, edge_id if pred >= 0 else None))
        first_label.setdefault((node, ch), li)
        if pred < 0:
            seeds_by_label[li] = seed_list[seed_no]
        if node not in best:
            best[node] = NodeBest(node, ch, score, hops, hops, li)
            min_hops[node] = hops
        elif hops < min_hops[node]:
            min_hops[node] = hops

        if view.is_removed(node) and pred >= 0:
            continue  # tombstoned entities receive nothing and pass nothing on
        frontier = hops >= depth
        for e, receiver, t, use_strength in idx.transitions(view, node, ch):
            stats.edges_scanned += 1
            if e.id in excluded or receiver in absorbing_set or view.is_removed(receiver):
                continue
            s2 = step_score(score, t, use_strength, e, rules)
            if s2 < min_impact:
                stats.below_threshold += 1
                continue
            h2 = hops + 1
            if frontier:
                limits.depth_truncated += 1
                limits.depth_truncated_best = max(limits.depth_truncated_best, s2)
                continue
            if popped.get((receiver, t.to), _INF) <= h2 or (
                t.to is Channel.DATA and popped.get((receiver, Channel.AVAIL), _INF) <= h2
            ):
                stats.dominated += 1
                continue
            heapq.heappush(heap, (-s2, h2, receiver, _CH_ORD[t.to], node, e.id, cho, li, -1))
            stats.labels_pushed += 1

    for n, nb in list(best.items()):
        if min_hops[n] != nb.min_hops:
            best[n] = NodeBest(nb.node, nb.channel, nb.score, nb.hops, min_hops[n], nb.label)
    return Propagation(
        labels=labels,
        seeds=seeds_by_label,
        best=best,
        stats=stats,
        limits=limits,
        view=view,
        first_label=first_label,
    )


def path_flags(view: GraphView, steps: Sequence[PathStep]) -> tuple[str, ...]:
    """Evidence-quality flags for the edges of a path (sorted, de-duplicated)."""
    flags: set[str] = set()
    for st in steps:
        if st.edge is None or not view.has_edge(st.edge):
            continue
        e = view.edge(st.edge)
        if e.strength is None:
            flags.add("unknown_strength")
        if e.status in (VerificationStatus.INFERRED_AI, VerificationStatus.INFERRED_RULE):
            flags.add("inferred")
        elif e.status is VerificationStatus.CONFLICTING:
            flags.add("conflicting")
    return tuple(sorted(flags))
