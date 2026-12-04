"""Property-based tests of the propagation engine against an independent oracle.

The oracle maximises over *all* rule-valid walks of at most D hops by plain
dynamic programming over hop layers (no heaps, no pruning, no dominance), so
it shares none of the engine's optimisations.
"""

from __future__ import annotations

import os
import random
import subprocess
import sys
from collections.abc import Sequence

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from ripple.config import EngineConfig, default_engine_config, default_rules
from ripple.domain.canonical import canonical_hash
from ripple.domain.model import (
    ChangeKind,
    ChangeSpec,
    Channel,
    EdgeRecord,
    EntityRecord,
    EntityType,
    RelationType,
    Tier,
    mul,
)
from ripple.domain.rules import Direction, RuleSet
from ripple.graph.impact import analyze_change, analyze_ops
from ripple.graph.overlay import AddRelationship, Aspect, ModifyEntity, OverlayGraph, materialise
from ripple.graph.view import BaseGraph, fingerprint

RULES = default_rules()
CFG = default_engine_config()
OPERATIONAL_RELS = [
    RelationType.DEPENDS_ON,
    RelationType.USES,
    RelationType.READS_FROM,
    RelationType.WRITES_TO,
    RelationType.INTEGRATES_WITH,
    RelationType.PROVIDES_SERVICE_TO,
]
STRENGTHS = [None, 200_000, 500_000, 700_000, 900_000, 1_000_000]


def oracle(
    view: BaseGraph, seed: str, channel: Channel, rules: RuleSet, cfg: EngineConfig, depth: int
) -> dict[str, int]:
    best: dict[tuple[str, Channel], int] = {(seed, channel): 1_000_000}
    layer = dict(best)
    for _ in range(depth):
        nxt: dict[tuple[str, Channel], int] = {}
        for (node, ch), score in layer.items():
            for e in view.edges():
                for f in rules.rule(e.type).flows:
                    t = f.transition(ch)
                    if t is None:
                        continue
                    pairs = []
                    if f.direction in (Direction.BACKWARD, Direction.BOTH) and e.target == node:
                        pairs.append(e.source)
                    if f.direction in (Direction.FORWARD, Direction.BOTH) and e.source == node:
                        pairs.append(e.target)
                    for r in pairs:
                        if r == seed:
                            continue
                        s = mul(score, t.coef)
                        if f.use_strength:
                            s = mul(
                                s, e.strength if e.strength is not None else rules.unknown_strength
                            )
                        if s < cfg.min_impact:
                            continue
                        key = (r, t.to)
                        if s > nxt.get(key, -1):
                            nxt[key] = s
        for k, v in nxt.items():
            if v > best.get(k, -1):
                best[k] = v
        layer = nxt
    out: dict[str, int] = {}
    for (n, _ch), s in best.items():
        if n != seed and s > out.get(n, -1):
            out[n] = s
    return out


@st.composite
def random_graph(draw: st.DrawFn) -> BaseGraph:
    """Random small multigraphs, half of them built around a strong chain plus
    weak shortcuts, which is where a hop bound interacts with best-path search."""
    n = draw(st.integers(min_value=2, max_value=7))
    names = [f"n{i}" for i in range(n)]
    ents = [EntityRecord(x, x, EntityType.SYSTEM) for x in names]
    edges: list[EdgeRecord] = []
    if draw(st.booleans()):
        for i in range(n - 1):  # n{i+1} depends strongly on n{i}
            edges.append(
                EdgeRecord(
                    f"c{i:02d}",
                    names[i + 1],
                    names[i],
                    RelationType.DEPENDS_ON,
                    draw(st.sampled_from([800_000, 900_000, 1_000_000])),
                )
            )
    m = draw(st.integers(min_value=0 if edges else 1, max_value=12))
    for i in range(m):
        s = draw(st.sampled_from(names))
        t = draw(st.sampled_from(names))
        rel = draw(st.sampled_from(OPERATIONAL_RELS))
        strength = draw(st.sampled_from(STRENGTHS))
        edges.append(EdgeRecord(f"e{i:02d}", s, t, rel, strength))
    return BaseGraph(ents, edges, version=1)


@settings(max_examples=600, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(g=random_graph(), depth=st.integers(1, 5), data=st.data())
def test_engine_matches_brute_force_oracle(g: BaseGraph, depth: int, data: st.DataObject) -> None:
    seed = data.draw(st.sampled_from(list(g.node_ids())))
    kind = data.draw(st.sampled_from([ChangeKind.REMOVE, ChangeKind.MODIFY_BEHAVIOR]))
    cfg = CFG.with_overrides(max_depth=depth)
    r = analyze_change(g, ChangeSpec(kind, (seed,)), RULES, cfg)
    got = {i.id: i.score for i in r.impacted if i.tier is Tier.IMPACTED}
    ch = Channel.AVAIL if kind is ChangeKind.REMOVE else Channel.DATA
    assert got == oracle(g, seed, ch, RULES, cfg, depth)
    for i in r.impacted:
        nodes = [s.node for s in i.path]
        assert len(nodes) == len(set(nodes)), "reported paths must be node-simple"
        assert nodes[0] == seed and nodes[-1] == i.id
        assert i.path[-1].score == i.score
        assert i.hops == len(i.path) - 1 <= depth


@settings(max_examples=150, deadline=None)
@given(g=random_graph(), data=st.data())
def test_raising_depth_never_removes_or_lowers(g: BaseGraph, data: st.DataObject) -> None:
    seed = data.draw(st.sampled_from(list(g.node_ids())))
    prev: dict[str, int] = {}
    for d in range(1, 7):
        r = analyze_change(
            g, ChangeSpec(ChangeKind.REMOVE, (seed,)), RULES, CFG.with_overrides(max_depth=d)
        )
        cur = {i.id: i.score for i in r.impacted}
        for k, v in prev.items():
            assert k in cur and cur[k] >= v
        prev = cur


@settings(max_examples=150, deadline=None)
@given(g=random_graph(), data=st.data())
def test_raising_a_strength_never_lowers_a_score(g: BaseGraph, data: st.DataObject) -> None:
    seed = data.draw(st.sampled_from(list(g.node_ids())))
    edges = list(g.edges())
    target = data.draw(st.sampled_from(edges))
    base_r = analyze_change(g, ChangeSpec(ChangeKind.REMOVE, (seed,)), RULES, CFG)
    raised = [
        EdgeRecord(e.id, e.source, e.target, e.type, 1_000_000) if e.id == target.id else e
        for e in edges
    ]
    g2 = BaseGraph([g.node(n) for n in g.node_ids()], raised, version=1)
    r2 = analyze_change(g2, ChangeSpec(ChangeKind.REMOVE, (seed,)), RULES, CFG)
    after = {i.id: i.score for i in r2.impacted}
    for i in base_r.impacted:
        assert after.get(i.id, -1) >= i.score


@settings(max_examples=120, deadline=None)
@given(g=random_graph(), data=st.data())
def test_overlay_equals_materialised_graph_and_never_mutates_base(
    g: BaseGraph, data: st.DataObject
) -> None:
    names = list(g.node_ids())
    s = data.draw(st.sampled_from(names))
    t = data.draw(st.sampled_from(names))
    rel = data.draw(st.sampled_from(OPERATIONAL_RELS))
    new_edge = EdgeRecord("zz-new", s, t, rel, 800_000)
    seed = data.draw(st.sampled_from(names))
    before = fingerprint(g)
    via_overlay = analyze_ops(
        g, [ModifyEntity(seed, Aspect.BEHAVIOR)], RULES, CFG, prior_ops=[AddRelationship(new_edge)]
    )
    nodes, edges = materialise(OverlayGraph(g, [AddRelationship(new_edge)]))
    copy = BaseGraph(nodes, edges, version=g.version)
    via_copy = analyze_ops(copy, [ModifyEntity(seed, Aspect.BEHAVIOR)], RULES, CFG)
    assert canonical_hash(via_overlay.impacted) == canonical_hash(via_copy.impacted)
    assert fingerprint(g) == before


def _shuffled(g: BaseGraph, rnd: random.Random) -> BaseGraph:
    nodes = [g.node(n) for n in g.node_ids()]
    edges = list(g.edges())
    rnd.shuffle(nodes)
    rnd.shuffle(edges)
    return BaseGraph(nodes, edges, version=g.version)


@settings(max_examples=60, deadline=None)
@given(g=random_graph(), seed_no=st.integers(0, 10_000), data=st.data())
def test_result_hash_ignores_load_order(g: BaseGraph, seed_no: int, data: st.DataObject) -> None:
    seed = data.draw(st.sampled_from(list(g.node_ids())))
    spec = ChangeSpec(ChangeKind.REMOVE, (seed,))
    a = canonical_hash(analyze_change(g, spec, RULES, CFG))
    b = canonical_hash(analyze_change(_shuffled(g, random.Random(seed_no)), spec, RULES, CFG))
    assert a == b


_HASH_SCRIPT = """
import random
from ripple.config import default_engine_config, default_rules
from ripple.domain.canonical import canonical_hash
from ripple.domain.model import ChangeKind, ChangeSpec, EdgeRecord, EntityRecord, EntityType, RelationType
from ripple.graph.impact import analyze_change
from ripple.graph.view import BaseGraph
rnd = random.Random(7)
rels = list(RelationType)
names = [f"n{i}" for i in range(40)]
ents = [EntityRecord(n, n, rnd.choice(list(EntityType))) for n in names]
edges = [EdgeRecord(f"e{i}", rnd.choice(names), rnd.choice(names), rnd.choice(rels),
         rnd.choice([None, 300000, 900000])) for i in range(160)]
g = BaseGraph(ents, edges, 1)
ops = [n for n in names if ents[names.index(n)].type.value in ("system", "api", "database")][:3]
out = [canonical_hash(analyze_change(g, ChangeSpec(ChangeKind.REMOVE, (o,)), default_rules(), default_engine_config())) for o in ops]
print(",".join(out))
"""


def _run_with_hashseed(seed: str) -> str:
    env = dict(os.environ, PYTHONHASHSEED=seed)
    proc = subprocess.run(
        [sys.executable, "-c", _HASH_SCRIPT], env=env, capture_output=True, text=True, check=True
    )
    return proc.stdout.strip()


def test_result_hash_identical_across_processes_and_hash_seeds() -> None:
    outs: Sequence[str] = [_run_with_hashseed(s) for s in ("0", "1", "12345", "random")]
    assert len(set(outs)) == 1 and outs[0]


@st.composite
def chain_with_shortcuts(draw: st.DrawFn) -> tuple[BaseGraph, int]:
    """A strong dependency chain n0 <- n1 <- ... plus weak shortcuts back to earlier
    links: the shape where the strongest path is long and a weaker one is short."""
    n = draw(st.integers(min_value=4, max_value=8))
    names = [f"n{i}" for i in range(n)]
    ents = [EntityRecord(x, x, EntityType.SYSTEM) for x in names]
    edges = [
        EdgeRecord(
            f"c{i}",
            names[i + 1],
            names[i],
            RelationType.DEPENDS_ON,
            draw(st.sampled_from([900_000, 950_000, 1_000_000])),
        )
        for i in range(n - 1)
    ]
    for j in range(draw(st.integers(1, 3))):
        hi = draw(st.integers(2, n - 1))
        lo = draw(st.integers(0, hi - 2))
        rel = draw(
            st.sampled_from([RelationType.DEPENDS_ON, RelationType.USES, RelationType.READS_FROM])
        )
        edges.append(
            EdgeRecord(
                f"s{j}",
                names[hi],
                names[lo],
                rel,
                draw(st.sampled_from([200_000, 400_000, 600_000])),
            )
        )
    return BaseGraph(ents, edges, version=1), draw(st.integers(1, n - 1))


@settings(max_examples=400, deadline=None)
@given(case=chain_with_shortcuts())
def test_engine_matches_oracle_when_hop_bound_binds(case: tuple[BaseGraph, int]) -> None:
    g, depth = case
    cfg = CFG.with_overrides(max_depth=depth)
    r = analyze_change(g, ChangeSpec(ChangeKind.REMOVE, ("n0",)), RULES, cfg)
    got = {i.id: i.score for i in r.impacted}
    assert got == oracle(g, "n0", Channel.AVAIL, RULES, cfg, depth)


@settings(max_examples=150, deadline=None)
@given(g=random_graph(), data=st.data())
def test_targeted_new_cycle_detection_matches_full_recompute(
    g: BaseGraph, data: st.DataObject
) -> None:
    from ripple.graph.structure import cycles_through, find_cycles

    names = list(g.node_ids())
    new_edges = [
        EdgeRecord(
            f"zz{i}",
            data.draw(st.sampled_from(names)),
            data.draw(st.sampled_from(names)),
            data.draw(st.sampled_from(OPERATIONAL_RELS)),
            700_000,
        )
        for i in range(data.draw(st.integers(1, 3)))
    ]
    post = OverlayGraph(g, [AddRelationship(e) for e in new_edges])
    targeted = {c.nodes for c in cycles_through(post, [e.id for e in new_edges])}
    before = {c.nodes for c in find_cycles(g)}
    full_new = {
        c.nodes
        for c in find_cycles(post)
        if c.nodes not in before or set(c.edges) & {e.id for e in new_edges}
    }
    full_through_new = {
        c.nodes for c in find_cycles(post) if set(c.edges) & {e.id for e in new_edges}
    }
    assert targeted == full_through_new
    assert {c for c in full_new if c not in before} <= targeted


@settings(max_examples=100, deadline=None)
@given(g=random_graph(), data=st.data())
def test_node_local_arcs_equal_filtered_global_arcs(g: BaseGraph, data: st.DataObject) -> None:
    from ripple.graph.structure import dependency_arcs

    names = list(g.node_ids())
    subset = data.draw(st.sets(st.sampled_from(names)))
    local = sorted(dependency_arcs(g, subset))
    glob = sorted((u, v, e) for u, v, e in dependency_arcs(g) if u in subset and v in subset)
    assert local == glob
