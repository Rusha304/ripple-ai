"""Change impact analysis: seeding, tiers and attribution.

Every change is expressed as typed delta operations (``overlay.Op``) and
analysed on an overlay of the base graph, so a one-off assessment and a phase
of a simulated strategy run through exactly the same code.

Seeding by operation and entity class (see ``docs/algorithms.md``):

==========================  =======================================================
RemoveEntity, operational   AVAIL 1.0 at the entity, propagated
RemoveEntity, governance    COMPLIANCE expansion (+ notice: continuity not modelled)
RemoveEntity, org           OWNERSHIP labels on owned / approval-dependent entities
ModifyEntity interface      CONTRACT labels on direct consumers
ModifyEntity behavior       DATA × severity at the entity, propagated
ModifyEntity policy         COMPLIANCE expansion (governed entities, owner scope)
ModifyEntity org            OWNERSHIP labels
RemoveRelationship          the relationship's own rule row at the receiving end
Retarget                    CONTRACT × (1 - compatibility) at the end that stays
Add* / ModifyRelationship   no seed; structural differences are reported
==========================  =======================================================

Labels form the *impacted* tier together with propagated impact. CONTRACT and
COMPLIANCE labels on operational entities then *carry* (×0.5 by default) into a
second, separate run whose results form the *at risk if unmitigated* tier.
"""

from __future__ import annotations

import heapq
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from ripple.config import EngineConfig
from ripple.domain.model import (
    BUSINESS_TYPES,
    CHANNEL_RANK,
    SCALE,
    ChangeKind,
    ChangeSpec,
    Channel,
    EntityClass,
    EntityType,
    RelationType,
    Tier,
    mul,
)
from ripple.domain.rules import Direction, LabelRule, RuleSet
from ripple.graph.overlay import (
    AddEntity,
    AddRelationship,
    Aspect,
    ModifyEntity,
    ModifyRelationship,
    Op,
    OverlayGraph,
    RemoveEntity,
    RemoveRelationship,
    Retarget,
)
from ripple.graph.propagation import (
    PathStep,
    Propagation,
    Seed,
    TransitionIndex,
    edge_weight,
    path_flags,
    propagate,
    step_score,
)
from ripple.graph.results import (
    ApprovalRequirement,
    CycleInfo,
    DepartmentImpact,
    EntityRef,
    GovernanceItem,
    ImpactedEntity,
    ImpactResult,
    Limits,
    Notice,
    SpofReport,
    Stakeholder,
    StructuralChange,
    TraversalStats,
)
from ripple.graph.structure import department_of, find_cycles, spof_analysis
from ripple.graph.view import GraphView

ENGINE_VERSION = "1.0.0"

_GOVERNING = frozenset({RelationType.GOVERNED_BY, RelationType.CONSTRAINED_BY})


class AnalysisError(ValueError):
    """The change cannot be analysed as specified (unknown target, wrong kind)."""


@dataclass(frozen=True, slots=True)
class LabelHit:
    node: str
    channel: Channel
    score: int
    hops: int
    path: tuple[PathStep, ...]


@dataclass(slots=True)
class _Seeding:
    seeds: list[Seed]
    labels: dict[str, LabelHit]
    changed: list[str]
    notices: list[Notice]
    structural: bool


# ---------------------------------------------------------------------------
# change -> operations
# ---------------------------------------------------------------------------
def ops_for_change(change: ChangeSpec) -> tuple[Op, ...]:
    k = change.kind
    t = change.targets
    if not t and k not in (ChangeKind.ADD_ENTITY, ChangeKind.ADD_RELATIONSHIP):
        raise AnalysisError("change has no targets")
    if k is ChangeKind.REMOVE:
        return tuple(RemoveEntity(x) for x in t)
    if k is ChangeKind.MODIFY_INTERFACE:
        return tuple(ModifyEntity(x, Aspect.INTERFACE) for x in t)
    if k is ChangeKind.MODIFY_BEHAVIOR:
        return tuple(ModifyEntity(x, Aspect.BEHAVIOR) for x in t)
    if k is ChangeKind.POLICY_CHANGE:
        return tuple(ModifyEntity(x, Aspect.POLICY) for x in t)
    if k is ChangeKind.ORG_CHANGE:
        return tuple(ModifyEntity(x, Aspect.ORG) for x in t)
    if k is ChangeKind.REMOVE_RELATIONSHIP:
        return tuple(RemoveRelationship(x) for x in t)
    if k is ChangeKind.ADD_ENTITY:
        if change.new_entity is None:
            raise AnalysisError("ADD_ENTITY requires new_entity")
        return (AddEntity(change.new_entity), *(AddRelationship(e) for e in change.new_edges))
    if k is ChangeKind.ADD_RELATIONSHIP:
        if not change.new_edges:
            raise AnalysisError("ADD_RELATIONSHIP requires new_edges")
        return tuple(AddRelationship(e) for e in change.new_edges)
    raise AnalysisError(
        "REPLACE is analysed as a strategy of phased operations; use the simulation engine"
    )


def validate_targets(view: GraphView, change: ChangeSpec) -> None:
    if change.kind is ChangeKind.REMOVE_RELATIONSHIP:
        missing = [x for x in change.targets if not view.has_edge(x)]
        what = "relationship"
    elif change.kind in (ChangeKind.ADD_ENTITY, ChangeKind.ADD_RELATIONSHIP):
        missing = []
        what = "entity"
    else:
        missing = [x for x in change.targets if not view.has_node(x) or view.is_removed(x)]
        what = "entity"
    if missing:
        raise AnalysisError(f"unknown {what} id(s): {', '.join(sorted(missing))}")


# ---------------------------------------------------------------------------
# labels
# ---------------------------------------------------------------------------
def _label_score(base: int, lr: LabelRule, e_strength: int) -> int:
    s = mul(base, lr.coef)
    return mul(s, e_strength) if lr.use_strength else s


def _one_hop_labels(
    view: GraphView,
    origin: str,
    which: str,
    channel: Channel,
    base: int,
    rules: RuleSet,
    min_impact: int,
    out: dict[str, LabelHit],
    skip: frozenset[str],
) -> None:
    cands: list[tuple[str, str, int]] = []
    for e in view.in_edges(origin):
        lr: LabelRule | None = getattr(rules.rule(e.type), which)
        if lr is not None and lr.direction in (Direction.BACKWARD, Direction.BOTH):
            cands.append((e.source, e.id, _label_score(base, lr, edge_weight(e, rules))))
    for e in view.out_edges(origin):
        lr = getattr(rules.rule(e.type), which)
        if lr is not None and lr.direction in (Direction.FORWARD, Direction.BOTH):
            cands.append((e.target, e.id, _label_score(base, lr, edge_weight(e, rules))))
    for node, eid, score in sorted(cands, key=lambda c: (-c[2], c[0], c[1])):
        if node == origin or node in skip or view.is_removed(node) or score < min_impact:
            continue
        cur = out.get(node)
        if cur is None or _better(score, 1, channel, cur):
            rel = view.edge(eid).type
            path = (
                PathStep(origin, None, SCALE, None, None),
                PathStep(node, channel, score, eid, rel),
            )
            out[node] = LabelHit(node, channel, score, 1, path)


def _better(score: int, hops: int, channel: Channel, cur: LabelHit) -> bool:
    return (score, -hops, CHANNEL_RANK[channel]) > (cur.score, -cur.hops, CHANNEL_RANK[cur.channel])


def _compliance_labels(
    view: GraphView,
    origin: str,
    base: int,
    rules: RuleSet,
    min_impact: int,
    out: dict[str, LabelHit],
    skip: frozenset[str],
) -> None:
    """Best-first expansion through governing relations and owner scope.

    Expands from the changed governance item, through chained governance items
    (a policy constrained by a changed requirement) and through organisational
    owners (a department governed by a policy passes the obligation to what it
    owns), for at most ``compliance_max_hops`` hops.
    """
    # entries: (node, score, hops, predecessor entry, edge id); heap ties break on node id
    entries: list[tuple[str, int, int, int, str | None]] = [(origin, base, 0, -1, None)]
    heap: list[tuple[int, int, str, int]] = [(-base, 0, origin, 0)]
    done: set[str] = set()
    while heap:
        neg, hops, node, ei = heapq.heappop(heap)
        if node in done:
            continue
        done.add(node)
        score = -neg
        if node != origin and node not in skip and not view.is_removed(node):
            steps: list[PathStep] = []
            j = ei
            while j >= 0:
                n, sc, _h, pred, eid = entries[j]
                rel = view.edge(eid).type if eid is not None else None
                steps.append(PathStep(n, Channel.COMPLIANCE if pred >= 0 else None, sc, eid, rel))
                j = pred
            steps.reverse()
            hit = LabelHit(node, Channel.COMPLIANCE, score, hops, tuple(steps))
            cur = out.get(node)
            if cur is None or _better(score, hops, Channel.COMPLIANCE, cur):
                out[node] = hit
        if hops >= rules.compliance_max_hops:
            continue
        cls = view.node(node).cls
        if node != origin and cls is EntityClass.OPERATIONAL:
            continue
        for e in view.in_edges(node):
            row = rules.rule(e.type)
            lrs: list[LabelRule] = []
            if row.compliance is not None and row.compliance.direction is not Direction.FORWARD:
                lrs.append(row.compliance)
            if (
                cls is EntityClass.ORG
                and row.compliance_scope is not None
                and row.compliance_scope.direction is not Direction.FORWARD
            ):
                lrs.append(row.compliance_scope)
            for lr in lrs:
                s2 = _label_score(score, lr, edge_weight(e, rules))
                if s2 < min_impact or e.source in done or e.source == origin:
                    continue
                entries.append((e.source, s2, hops + 1, ei, e.id))
                heapq.heappush(heap, (-s2, hops + 1, e.source, len(entries) - 1))


# ---------------------------------------------------------------------------
# seeding
# ---------------------------------------------------------------------------
def _seed_ops(post: OverlayGraph, ops: Sequence[Op], rules: RuleSet, cfg: EngineConfig) -> _Seeding:
    seeds: list[Seed] = []
    labels: dict[str, LabelHit] = {}
    changed: list[str] = []
    notices: list[Notice] = []
    structural = False
    for op in ops:
        if isinstance(op, RemoveEntity | ModifyEntity | AddEntity):
            nid = op.entity.id if isinstance(op, AddEntity) else op.entity_id
            if nid not in changed:
                changed.append(nid)
    skip = frozenset(changed)
    mi = cfg.min_impact

    def unmodelled(nid: str, what: str) -> None:
        ent = post.node(nid)
        notices.append(
            Notice(
                "unmodelled_change",
                "warning",
                f"No propagation rule models {what} on a {ent.type.value} ({ent.name}). "
                "The empty result does not mean the change is safe.",
                (nid,),
            )
        )

    for op in ops:
        match op:
            case RemoveEntity(entity_id=nid):
                cls = post.node(nid).cls
                if cls is EntityClass.OPERATIONAL:
                    seeds.append(Seed(nid, Channel.AVAIL, SCALE))
                elif cls is EntityClass.GOVERNANCE:
                    _compliance_labels(post, nid, SCALE, rules, mi, labels, skip)
                    notices.append(
                        Notice(
                            "governance_removal",
                            "warning",
                            f"Removing {post.node(nid).name} is analysed as a compliance change for "
                            "the entities it governs. Loss of services delivered under it is not "
                            "modelled: assess the vendor or system that provides them separately.",
                            (nid,),
                        )
                    )
                else:
                    _one_hop_labels(
                        post, nid, "ownership", Channel.OWNERSHIP, SCALE, rules, mi, labels, skip
                    )
            case ModifyEntity(entity_id=nid, aspect=aspect, severity=sev):
                cls = post.node(nid).cls
                if sev <= 0:
                    continue
                if aspect is Aspect.BEHAVIOR:
                    if cls is EntityClass.OPERATIONAL:
                        seeds.append(Seed(nid, Channel.DATA, sev))
                    else:
                        unmodelled(nid, "a behaviour change")
                elif aspect is Aspect.INTERFACE:
                    if cls is EntityClass.OPERATIONAL:
                        _one_hop_labels(
                            post, nid, "contract", Channel.CONTRACT, sev, rules, mi, labels, skip
                        )
                    else:
                        unmodelled(nid, "an interface change")
                elif aspect is Aspect.POLICY:
                    if cls is EntityClass.GOVERNANCE:
                        _compliance_labels(post, nid, sev, rules, mi, labels, skip)
                    else:
                        unmodelled(nid, "a policy change")
                elif aspect is Aspect.ORG:
                    if cls is EntityClass.ORG:
                        _one_hop_labels(
                            post, nid, "ownership", Channel.OWNERSHIP, sev, rules, mi, labels, skip
                        )
                    else:
                        unmodelled(nid, "an organisational change")
            case RemoveRelationship(edge_id=eid):
                structural = True
                e = post.edge(eid)
                row = rules.rule(e.type)
                for f in row.flows:
                    t = f.avail
                    if t is None:
                        continue
                    pairs: list[tuple[str, str]] = []
                    if f.direction in (Direction.BACKWARD, Direction.BOTH):
                        pairs.append((e.target, e.source))
                    if f.direction in (Direction.FORWARD, Direction.BOTH):
                        pairs.append((e.source, e.target))
                    for origin, receiver in pairs:
                        if post.is_removed(receiver) or receiver in skip:
                            continue
                        s = step_score(SCALE, t, f.use_strength, e, rules)
                        seeds.append(Seed(receiver, t.to, s, hops=1, origin=origin, via_edge=eid))
                for which, ch in (
                    ("ownership", Channel.OWNERSHIP),
                    ("compliance", Channel.COMPLIANCE),
                ):
                    lr: LabelRule | None = getattr(row, which)
                    if lr is None or row.flows:
                        continue
                    receiver = e.source if lr.direction is not Direction.FORWARD else e.target
                    origin = e.other(receiver)
                    s = _label_score(SCALE, lr, edge_weight(e, rules))
                    if s >= mi and receiver not in skip:
                        hit = LabelHit(
                            receiver,
                            ch,
                            s,
                            1,
                            (
                                PathStep(origin, None, SCALE, None, None),
                                PathStep(receiver, ch, s, eid, e.type),
                            ),
                        )
                        cur = labels.get(receiver)
                        if cur is None or _better(s, 1, ch, cur):
                            labels[receiver] = hit
            case Retarget(new_endpoint=new, compatibility=compat):
                structural = True
                moved = post.edge(op.new_edge_id)
                stayed = moved.other(new)
                lr = rules.rule(moved.type).contract
                obligation = SCALE - compat
                if lr is None or obligation <= 0 or stayed in skip or post.is_removed(stayed):
                    continue
                # the obligation applies only when the *provider* end moved: for a backward
                # contract the provider is the edge target, for a forward one the source
                moved_target = moved.target == new
                if (lr.direction is Direction.BACKWARD and not moved_target) or (
                    lr.direction is Direction.FORWARD and moved_target
                ):
                    continue
                s = _label_score(obligation, lr, edge_weight(moved, rules))
                if s < mi:
                    continue
                hit = LabelHit(
                    stayed,
                    Channel.CONTRACT,
                    s,
                    1,
                    (
                        PathStep(new, None, SCALE, None, None),
                        PathStep(stayed, Channel.CONTRACT, s, moved.id, moved.type),
                    ),
                )
                cur = labels.get(stayed)
                if cur is None or _better(s, 1, Channel.CONTRACT, cur):
                    labels[stayed] = hit
            case AddEntity() | AddRelationship() | ModifyRelationship():
                structural = True
    return _Seeding(seeds, labels, changed, notices, structural)


# ---------------------------------------------------------------------------
# assembly helpers
# ---------------------------------------------------------------------------
def _direct_receivers(
    post: GraphView,
    seeds: Sequence[Seed],
    rules: RuleSet,
    idx: TransitionIndex,
    min_impact: int,
    absorbing: frozenset[str],
) -> set[str]:
    direct: set[str] = set()
    for s in seeds:
        if s.hops >= 1:
            direct.add(s.node)
            continue
        for e, receiver, t, use_strength in idx.transitions(post, s.node, s.channel):
            if receiver in absorbing or post.is_removed(receiver):
                continue
            if step_score(s.score, t, use_strength, e, rules) >= min_impact:
                direct.add(receiver)
    return direct


def _inputs(
    prop: Propagation,
    post: GraphView,
    node: str,
    rules: RuleSet,
    idx: TransitionIndex,
    min_impact: int,
    k_alt: int,
) -> tuple[int, int, tuple[str, ...]]:
    total: set[str] = set()
    delivered: dict[str, int] = {}
    for ch in (Channel.AVAIL, Channel.DATA):
        for e, origin, t, use_strength, och in idx.reverse_transitions(post, node, ch):
            if origin == node:
                continue
            total.add(origin)
            li = prop.first_label.get((origin, och))
            if li is None:
                continue
            if any(st.node == node for st in prop.label_path(li)):
                continue
            s = step_score(prop.labels[li][2], t, use_strength, e, rules)
            if s >= min_impact and s > delivered.get(origin, -1):
                delivered[origin] = s
    best_path = prop.path(node)
    pred = best_path[-2].node if len(best_path) >= 2 else None
    alts = sorted(((s, o) for o, s in delivered.items() if o != pred), key=lambda x: (-x[0], x[1]))
    return len(delivered), len(total), tuple(o for _, o in alts[:k_alt])


def _merge_limits(cfg: EngineConfig, rules: RuleSet, props: Iterable[Propagation]) -> Limits:
    dt = dtb = omitted = 0
    vt = False
    for p in props:
        dt += p.limits.depth_truncated
        dtb = max(dtb, p.limits.depth_truncated_best)
        vt = vt or p.limits.visit_truncated
        omitted = max(omitted, p.limits.omitted_upper_bound)
    return Limits(
        max_depth=cfg.max_depth,
        min_impact=cfg.min_impact,
        max_visited=cfg.max_visited,
        compliance_max_hops=rules.compliance_max_hops,
        depth_truncated=dt,
        depth_truncated_best=dtb,
        visit_truncated=vt,
        omitted_upper_bound=omitted,
    )


def _attribution(
    view: GraphView,
    changed: Sequence[str],
    impacted: Sequence[ImpactedEntity],
    material: int,
) -> tuple[
    tuple[DepartmentImpact, ...],
    tuple[Stakeholder, ...],
    tuple[ApprovalRequirement, ...],
    tuple[GovernanceItem, ...],
]:
    score_of: dict[str, int] = dict.fromkeys(changed, SCALE)
    tier_of: dict[str, Tier] = {}
    for i in impacted:
        score_of[i.id] = i.score
        tier_of[i.id] = i.tier
    # departments
    deps: dict[str, tuple[set[str], int, set[Tier]]] = {}
    for nid, sc in score_of.items():
        for d in department_of(view, nid):
            ents, mx, tiers = deps.setdefault(d, (set(), 0, set()))
            ents.add(nid)
            if nid in tier_of:
                tiers.add(tier_of[nid])
            deps[d] = (ents, max(mx, sc), tiers)
    departments = tuple(
        DepartmentImpact(
            d,
            view.node(d).name,
            tuple(sorted(v[0])),
            v[1],
            tuple(sorted(v[2], key=lambda t: t.value)),
        )
        for d, v in sorted(deps.items(), key=lambda kv: (-kv[1][1], kv[0]))
    )
    # stakeholders and approvals
    sh: dict[str, tuple[set[str], set[str], int]] = {}
    approvals: list[ApprovalRequirement] = []

    def add_sh(sid: str, role: str, ent: str, sc: int) -> None:
        roles, ents, mx = sh.setdefault(sid, (set(), set(), 0))
        roles.add(role)
        ents.add(ent)
        sh[sid] = (roles, ents, max(mx, sc))

    for nid in sorted(score_of):
        sc = score_of[nid]
        is_changed = nid not in tier_of
        tier = tier_of.get(nid)
        for e in view.out_edges(nid):
            if view.is_removed(e.target):
                continue
            if e.type is RelationType.OWNED_BY:
                role = (
                    "owner_of_changed"
                    if is_changed
                    else ("owner_of_impacted" if tier is Tier.IMPACTED else "owner_of_at_risk")
                )
                add_sh(e.target, role, nid, sc)
            elif e.type is RelationType.REQUIRES_APPROVAL_FROM:
                if is_changed:
                    reason = "changed entity requires approval"
                elif tier is Tier.IMPACTED and sc >= material:
                    reason = "materially impacted entity requires approval"
                else:
                    continue
                add_sh(e.target, "approver", nid, sc)
                approvals.append(
                    ApprovalRequirement(e.target, view.node(e.target).name, nid, reason, e.id)
                )
    stakeholders = tuple(
        Stakeholder(
            sid,
            view.node(sid).name,
            view.node(sid).type,
            tuple(sorted(v[0])),
            tuple(sorted(v[1])),
            v[2],
        )
        for sid, v in sorted(sh.items(), key=lambda kv: (-kv[1][2], kv[0]))
    )
    approvals.sort(key=lambda a: (a.approver, a.for_entity, a.edge))
    # governance relevance (changed + impacted tier)
    # gid -> (directly governed, governed only through an owner, relation ids, max score)
    gov: dict[str, tuple[set[str], set[str], set[str], int]] = {}
    scope = [nid for nid in score_of if nid not in tier_of or tier_of[nid] is Tier.IMPACTED]
    changed_set = set(changed)
    for nid in sorted(scope):
        sc = score_of[nid]
        direct_items = [e for e in view.out_edges(nid) if e.type in _GOVERNING]
        owner_items = [
            g
            for o in view.out_edges(nid)
            if o.type is RelationType.OWNED_BY
            for g in view.out_edges(o.target)
            if g.type in _GOVERNING
        ]
        for e, via_owner in [(x, False) for x in direct_items] + [(x, True) for x in owner_items]:
            gid = e.target
            if gid in changed_set or view.is_removed(gid):
                continue
            direct_set, via, rels, mx = gov.setdefault(gid, (set(), set(), set(), 0))
            (via if via_owner else direct_set).add(nid)
            rels.add(e.id)
            gov[gid] = (direct_set, via, rels, max(mx, sc))
    governance = tuple(
        GovernanceItem(
            gid,
            view.node(gid).name,
            view.node(gid).type,
            tuple(sorted(v[0] | v[1])),
            tuple(sorted(v[1] - v[0])),
            tuple(sorted(v[2])),
            v[3],
        )
        for gid, v in sorted(gov.items(), key=lambda kv: (-kv[1][3], kv[0]))
    )
    return departments, stakeholders, tuple(approvals), governance


# ---------------------------------------------------------------------------
# public entry points
# ---------------------------------------------------------------------------
def analyze_ops(
    base: GraphView,
    ops: Sequence[Op],
    rules: RuleSet,
    cfg: EngineConfig,
    *,
    change: ChangeSpec | None = None,
    prior_ops: Sequence[Op] = (),
    index: TransitionIndex | None = None,
    spof: SpofReport | None = None,
    structural_spof: bool = True,
) -> ImpactResult:
    """Analyse a set of operations applied (after ``prior_ops``) to ``base``."""
    idx = index or TransitionIndex(rules)
    before: GraphView = OverlayGraph(base, prior_ops) if prior_ops else base
    post = OverlayGraph(base, (*prior_ops, *ops))
    sd = _seed_ops(post, ops, rules, cfg)
    absorbing = frozenset(sd.changed)

    prop = propagate(post, sd.seeds, rules, cfg, index=idx, absorbing=absorbing)
    direct = _direct_receivers(post, sd.seeds, rules, idx, cfg.min_impact, absorbing)

    entries: dict[str, ImpactedEntity] = {}
    for nid, nb in prop.best.items():
        if nid in absorbing:
            continue
        path = prop.path(nid)
        k, n, alts = _inputs(
            prop, post, nid, rules, idx, cfg.min_impact, cfg.alternative_predecessors
        )
        ent = post.node(nid)
        entries[nid] = ImpactedEntity(
            id=nid,
            name=ent.name,
            type=ent.type,
            criticality=ent.criticality,
            tier=Tier.IMPACTED,
            channel=nb.channel,
            score=nb.score,
            hops=nb.hops,
            min_hops=nb.min_hops,
            direct=nid in direct,
            path=path,
            inputs_impacted=k,
            inputs_total=n,
            alternative_predecessors=alts,
            path_flags=path_flags(post, path),
        )
    for nid, hit in sd.labels.items():
        cur = entries.get(nid)
        if cur is not None and (cur.score, CHANNEL_RANK[cur.channel]) >= (
            hit.score,
            CHANNEL_RANK[hit.channel],
        ):
            continue
        ent = post.node(nid)
        entries[nid] = ImpactedEntity(
            id=nid,
            name=ent.name,
            type=ent.type,
            criticality=ent.criticality,
            tier=Tier.IMPACTED,
            channel=hit.channel,
            score=hit.score,
            hops=hit.hops,
            min_hops=min(hit.hops, cur.min_hops) if cur else hit.hops,
            direct=hit.hops == 1 or (cur.direct if cur else False),
            path=hit.path,
            inputs_impacted=1,
            inputs_total=1,
            alternative_predecessors=(),
            path_flags=path_flags(post, hit.path),
        )

    # at-risk tier: carried obligations, analysed separately and never mixed
    carry_seeds: list[Seed] = []
    carry_paths: dict[str, tuple[PathStep, ...]] = {}
    for nid, hit in sorted(sd.labels.items()):
        carry = rules.carries.get(hit.channel)
        if carry is None or post.node(nid).cls is not EntityClass.OPERATIONAL:
            continue
        carry_seeds.append(Seed(nid, carry.to, mul(hit.score, carry.coef), hops=hit.hops))
        carry_paths[nid] = hit.path
    props = [prop]
    if carry_seeds:
        rprop = propagate(post, carry_seeds, rules, cfg, index=idx, absorbing=absorbing)
        props.append(rprop)
        seed_nodes = {s.node for s in carry_seeds}
        for nid, nb in rprop.best.items():
            if nid in absorbing or nid in entries or nid in seed_nodes:
                continue
            tail = rprop.path(nid)
            head = carry_paths.get(tail[0].node, ())
            path = (*head[:-1], *tail) if head else tail
            ent = post.node(nid)
            entries[nid] = ImpactedEntity(
                id=nid,
                name=ent.name,
                type=ent.type,
                criticality=ent.criticality,
                tier=Tier.AT_RISK,
                channel=nb.channel,
                score=nb.score,
                hops=nb.hops,
                min_hops=nb.min_hops,
                direct=False,
                path=path,
                inputs_impacted=0,
                inputs_total=0,
                alternative_predecessors=(),
                path_flags=path_flags(post, path),
            )

    impacted = tuple(
        sorted(entries.values(), key=lambda i: (i.tier is not Tier.IMPACTED, -i.score, i.id))
    )
    changed_refs = tuple(
        EntityRef(c, post.node(c).name, post.node(c).type) for c in sorted(sd.changed)
    )
    affected = [*sd.changed, *entries]
    departments, stakeholders, approvals, governance = _attribution(
        post, sd.changed, impacted, cfg.material_threshold
    )
    cycles = find_cycles(before, [a for a in affected if before.has_node(a)])
    base_spof = spof if spof is not None else spof_analysis(before, rules, cfg, idx)
    affected_set = set(affected)
    spofs = tuple(s for s in base_spof.entities if s.id in affected_set)

    structural: StructuralChange | None = None
    if sd.structural:
        new_rel = tuple(r for r in post.added_relationship_ids() if before.has_edge(r) is False)
        before_cycles = {c.nodes for c in find_cycles(before)}
        new_cycles = tuple(c for c in find_cycles(post) if c.nodes not in before_cycles)
        new_spofs: tuple[str, ...] = ()
        resolved: tuple[str, ...] = ()
        if structural_spof:
            after_spof = spof_analysis(post, rules, cfg, idx)
            b = {s.id for s in base_spof.entities}
            a = {s.id for s in after_spof.entities}
            new_spofs, resolved = tuple(sorted(a - b)), tuple(sorted(b - a))
        structural = StructuralChange(new_rel, new_cycles, new_spofs, resolved)

    notices = list(sd.notices)
    flagged = [i.id for i in impacted if "unknown_strength" in i.path_flags]
    if flagged:
        notices.append(
            Notice(
                "unknown_strength",
                "info",
                f"{len(flagged)} finding(s) rely on relationships with unknown strength. They are "
                "counted at full strength so they are not missed; confidence is reduced instead.",
                tuple(flagged[:50]),
            )
        )
    inferred = [i.id for i in impacted if {"inferred", "conflicting"} & set(i.path_flags)]
    if inferred:
        notices.append(
            Notice(
                "unverified_paths",
                "info",
                f"{len(inferred)} finding(s) depend on inferred or conflicting relationships.",
                tuple(inferred[:50]),
            )
        )
    lim = _merge_limits(cfg, rules, props)
    if lim.visit_truncated:
        notices.append(
            Notice(
                "visit_limit",
                "warning",
                f"Stopped after {cfg.max_visited} entities. Every omitted entity scores at most "
                f"{lim.omitted_upper_bound / SCALE:.3f}.",
            )
        )
    if lim.depth_truncated:
        notices.append(
            Notice(
                "depth_limit",
                "info",
                f"{lim.depth_truncated} continuation(s) beyond {cfg.max_depth} hops were not followed; "
                f"the strongest would have scored {lim.depth_truncated_best / SCALE:.3f}.",
            )
        )
    if (
        not impacted
        and not any(n.code == "unmodelled_change" for n in notices)
        and not sd.structural
    ):
        notices.append(Notice("no_impact", "info", "No entity is impacted above the threshold."))
    notices.sort(key=lambda n: (n.severity != "warning", n.code, n.entities))

    stats = TraversalStats(
        labels_pushed=sum(p.stats.labels_pushed for p in props),
        labels_popped=sum(p.stats.labels_popped for p in props),
        dominated=sum(p.stats.dominated for p in props),
        below_threshold=sum(p.stats.below_threshold for p in props),
        edges_scanned=sum(p.stats.edges_scanned for p in props),
        entities_reached=len(entries),
    )
    return ImpactResult(
        engine_version=ENGINE_VERSION,
        rules_version=rules.version,
        graph_version=base.version,
        change=(change or ChangeSpec(ChangeKind.ADD_RELATIONSHIP, ())).normalised(),
        changed=changed_refs,
        added=tuple(
            sorted(
                o.entity.id
                for o in ops
                if isinstance(o, AddEntity)
                and not any(
                    isinstance(m, ModifyEntity | RemoveEntity) and m.entity_id == o.entity.id
                    for m in ops
                )
            )
        ),
        impacted=impacted,
        departments=departments,
        processes=tuple(i.id for i in impacted if i.type in BUSINESS_TYPES),
        stakeholders=stakeholders,
        approvals=approvals,
        governance=governance,
        cycles=cycles,
        spofs=spofs,
        structural=structural,
        limits=lim,
        notices=tuple(notices),
        stats=stats,
    )


def analyze_change(
    view: GraphView,
    change: ChangeSpec,
    rules: RuleSet,
    cfg: EngineConfig,
    *,
    index: TransitionIndex | None = None,
    spof: SpofReport | None = None,
) -> ImpactResult:
    """Deterministic impact of a structured change on one graph version."""
    change = change.normalised()
    validate_targets(view, change)
    return analyze_ops(
        view, ops_for_change(change), rules, cfg, change=change, index=index, spof=spof
    )


def cycles_among(view: GraphView, nodes: Iterable[str]) -> tuple[CycleInfo, ...]:
    return find_cycles(view, nodes)


__all__ = [
    "ENGINE_VERSION",
    "AnalysisError",
    "EntityType",
    "analyze_change",
    "analyze_ops",
    "ops_for_change",
]
