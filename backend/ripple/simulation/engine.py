"""Counterfactual simulation over delta overlays of a fixed base graph version.

For each strategy, phase k is analysed on ``OverlayGraph(base, ops_1..k)``
with seeds from phase k's operations only, using the same engine as a normal
assessment. The base view is fingerprinted before and after; any difference
fails the simulation loudly.

Space: each phase holds only its delta (O(|delta|)) plus adjacency for the
entities the delta touches; the base graph is shared, never copied.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from ripple.config import AnalysisConfig
from ripple.domain.canonical import canonical_hash, to_plain
from ripple.domain.model import SCALE, ChangeKind, ChangeSpec, Tier
from ripple.graph.impact import analyze_ops
from ripple.graph.overlay import (
    AddEntity,
    AddRelationship,
    ModifyEntity,
    ModifyRelationship,
    Op,
    OverlayGraph,
    RemoveEntity,
    RemoveRelationship,
    Retarget,
)
from ripple.graph.propagation import TransitionIndex
from ripple.graph.results import ImpactResult, SpofReport
from ripple.graph.structure import find_cycles, graph_diff, spof_analysis
from ripple.graph.view import GraphView, fingerprint
from ripple.planning.plan import build_plan
from ripple.risk.engine import assess_risk
from ripple.simulation.strategies import Strategy

FULL_CYCLE_COUNT_LIMIT = 20_000


class IsolationError(RuntimeError):
    """A simulation changed its base graph. This must never happen."""


@dataclass(frozen=True, slots=True)
class PhaseResult:
    name: str
    description: str
    ops: tuple[dict[str, Any], ...]
    impacted: int
    material_impacted: int
    at_risk: int
    max_score: int
    risk_score: int | None
    risk_low: int
    risk_high: int
    risk_band: str
    departments: tuple[str, ...]
    broken_dependencies: tuple[str, ...]
    new_cycles: tuple[tuple[str, ...], ...]
    new_spofs: tuple[str, ...]
    governance: tuple[str, ...]
    mitigations: tuple[str, ...]
    top_impacted: tuple[dict[str, Any], ...]


@dataclass(frozen=True, slots=True)
class StrategyResult:
    key: str
    name: str
    description: str
    assumptions: dict[str, Any]
    phases: tuple[PhaseResult, ...]
    comparison: dict[str, Any]


def op_json(op: Op) -> dict[str, Any]:
    d = to_plain(op)
    return {"op": type(op).__name__, **d}


def op_from_json(d: dict[str, Any]) -> Op:
    from ripple.domain.model import (
        Criticality,
        EdgeRecord,
        EntityRecord,
        EntityType,
        Redundancy,
        RelationType,
        VerificationStatus,
    )
    from ripple.graph.overlay import Aspect

    kind = d.get("op")

    def ent(x: dict[str, Any]) -> EntityRecord:
        return EntityRecord(
            x["id"],
            x["name"],
            EntityType(x["type"]),
            Criticality(x["criticality"]) if x.get("criticality") else None,
            Redundancy(x.get("redundancy") or "unknown"),
            dict(x.get("attributes") or {}),
        )

    def edge(x: dict[str, Any]) -> EdgeRecord:
        return EdgeRecord(
            x["id"],
            x["source"],
            x["target"],
            RelationType(x["type"]),
            x.get("strength"),
            Criticality(x["criticality"]) if x.get("criticality") else None,
            VerificationStatus(x.get("status") or "inferred_rule"),
        )

    if kind == "AddEntity":
        return AddEntity(ent(d["entity"]))
    if kind == "RemoveEntity":
        return RemoveEntity(d["entity_id"])
    if kind == "ModifyEntity":
        return ModifyEntity(d["entity_id"], Aspect(d["aspect"]), int(d.get("severity", SCALE)))
    if kind == "AddRelationship":
        return AddRelationship(edge(d["edge"]))
    if kind == "RemoveRelationship":
        return RemoveRelationship(d["edge_id"])
    if kind == "Retarget":
        return Retarget(
            d["edge_id"], d["old_endpoint"], d["new_endpoint"], int(d.get("compatibility", 0))
        )
    if kind == "ModifyRelationship":
        return ModifyRelationship(
            d["edge_id"], d.get("strength"), bool(d.get("clear_strength", False))
        )
    raise ValueError(f"unknown operation {kind!r}")


def _phase_change(ops: tuple[Op, ...]) -> ChangeSpec:
    targets: set[str] = set()
    for o in ops:
        if isinstance(o, AddEntity):
            targets.add(o.entity.id)
        elif isinstance(o, RemoveEntity | ModifyEntity):
            targets.add(o.entity_id)
        elif isinstance(o, RemoveRelationship | Retarget | ModifyRelationship):
            targets.add(o.edge_id)
        elif isinstance(o, AddRelationship):
            targets.add(o.edge.id)
    return ChangeSpec(ChangeKind.REPLACE, tuple(sorted(targets)), description="simulated phase")


def _broken(view: OverlayGraph, idx: TransitionIndex) -> tuple[str, ...]:
    """Live relationships through which a removed entity would still deliver impact.

    These are dependents left attached to something that no longer exists. The
    removed entity's own upstream needs and obligations are not counted.
    """
    out: set[str] = set()
    for x in _removed_ids(view):
        for e in view.in_edges(x):
            if not view.is_removed(e.source) and idx.backward.get(e.type):
                out.add(e.id)
        for e in view.out_edges(x):
            if not view.is_removed(e.target) and idx.forward.get(e.type):
                out.add(e.id)
    return tuple(sorted(out))


def _removed_ids(view: OverlayGraph) -> list[str]:
    return sorted({o.entity_id for o in view.ops if isinstance(o, RemoveEntity)})


def simulate(
    base: GraphView, strategies: list[Strategy], cfg: AnalysisConfig, spof: SpofReport | None = None
) -> dict[str, Any]:
    t0 = time.perf_counter()
    before = fingerprint(base)
    idx = TransitionIndex(cfg.rules)
    base_spof = spof or spof_analysis(base, cfg.rules, cfg.engine, idx)
    # whole-graph cycle counts are only for the before/after table; above this size they are
    # reported as not computed rather than paid for on every simulation
    count_cycles = base.node_count() <= FULL_CYCLE_COUNT_LIMIT
    base_cycles = {c.nodes for c in find_cycles(base)} if count_cycles else set()
    results: list[StrategyResult] = []
    for strat in strategies:
        prior: list[Op] = []
        phases: list[PhaseResult] = []
        seen_impacted: set[str] = set()
        for ph in strat.phases:
            res: ImpactResult = analyze_ops(
                base,
                ph.ops,
                cfg.rules,
                cfg.engine,
                change=_phase_change(ph.ops),
                prior_ops=tuple(prior),
                index=idx,
                spof=base_spof,
            )
            post = OverlayGraph(base, (*prior, *ph.ops))
            risk = assess_risk(post, res, cfg.risk, cfg.engine.material_threshold)
            plan = build_plan(post, res, risk, cfg.engine.material_threshold)
            imp = res.tier(Tier.IMPACTED)
            seen_impacted |= {i.id for i in imp}
            new_cycles = tuple(
                c.nodes
                for c in (res.structural.new_cycles if res.structural else ())
                if c.nodes not in base_cycles
            )
            phases.append(
                PhaseResult(
                    name=ph.name,
                    description=ph.description,
                    ops=tuple(op_json(o) for o in ph.ops),
                    impacted=len(imp),
                    material_impacted=sum(
                        1 for i in imp if i.score >= cfg.engine.material_threshold
                    ),
                    at_risk=len(res.tier(Tier.AT_RISK)),
                    max_score=max((i.score for i in res.impacted), default=0),
                    risk_score=risk.score,
                    risk_low=risk.low,
                    risk_high=risk.high,
                    risk_band=risk.band,
                    departments=tuple(d.id for d in res.departments),
                    broken_dependencies=_broken(post, idx),
                    new_cycles=new_cycles,
                    new_spofs=res.structural.new_spofs if res.structural else (),
                    governance=tuple(g.id for g in res.governance),
                    mitigations=tuple(
                        t.title
                        for t in plan.tasks
                        if t.kind
                        in ("fallback", "adapt", "coordinate_cycle", "compliance_check", "approval")
                    ),
                    top_impacted=tuple(
                        {
                            "id": i.id,
                            "name": i.name,
                            "score": i.score,
                            "channel": i.channel.value,
                            "tier": i.tier.value,
                        }
                        for i in res.impacted[:8]
                    ),
                )
            )
            prior.extend(ph.ops)
        final = OverlayGraph(base, prior)
        diff = graph_diff(base, final)
        final_spof = spof_analysis(final, cfg.rules, cfg.engine, idx)
        b_sp = {s.id for s in base_spof.entities}
        f_sp = {s.id for s in final_spof.entities}
        no_fallback = sum(
            1
            for ph in strat.phases
            if any(isinstance(o, RemoveEntity) for o in ph.ops)
            and any(isinstance(o, Retarget) for o in ph.ops)
        )
        comparison = {
            "phases": len(phases),
            "peak_impacted": max((p.impacted for p in phases), default=0),
            "peak_material_impacted": max((p.material_impacted for p in phases), default=0),
            "distinct_impacted": len(seen_impacted),
            "peak_risk": max((p.risk_score or 0 for p in phases), default=0),
            "peak_risk_high": max((p.risk_high for p in phases), default=0),
            "peak_risk_band": max(phases, key=lambda p: p.risk_score or 0).risk_band
            if phases
            else "low",
            "cutovers_without_fallback": no_fallback,
            "broken_dependencies": max((len(p.broken_dependencies) for p in phases), default=0),
            "added_relationships": len(diff.added_relationships),
            "removed_relationships": len(diff.removed_relationships),
            "new_cycles": sorted({c for p in phases for c in p.new_cycles}),
            "new_spofs": sorted(f_sp - b_sp),
            "resolved_spofs": sorted(b_sp - f_sp),
            "compliance_checks": sorted({g for p in phases for g in p.governance}),
            "mitigation_actions": len({m for p in phases for m in p.mitigations}),
            "before": {
                "entities": base.node_count(),
                "relationships": base.edge_count(),
                "spofs": len(b_sp),
                "cycles": len(base_cycles) if count_cycles else None,
            },
            "after": {
                "entities": final.node_count(),
                "relationships": final.edge_count(),
                "spofs": len(f_sp),
                "cycles": len(find_cycles(final)) if count_cycles else None,
            },
        }
        results.append(
            StrategyResult(
                strat.key,
                strat.name,
                strat.description,
                strat.assumptions,
                tuple(phases),
                comparison,
            )
        )
    after = fingerprint(base)
    if after != before:
        raise IsolationError("simulation modified its base graph")
    payload = {
        "base_version": base.version,
        "base_fingerprint": before,
        "isolation_verified": True,
        "strategies": [to_plain(r) for r in results],
        "recommendation": _recommend(results),
    }
    return {
        **payload,
        "result_hash": canonical_hash(payload),
        "duration_ms": round((time.perf_counter() - t0) * 1000),
    }


def _recommend(results: list[StrategyResult]) -> dict[str, Any]:
    """Rank by peak risk, then cut-overs without fallback, then peak disruption. Deterministic."""
    if not results:
        return {}
    ranked = sorted(
        results,
        key=lambda r: (
            r.comparison["peak_risk"],
            r.comparison["cutovers_without_fallback"],
            r.comparison["peak_material_impacted"],
            len(r.comparison["new_spofs"]),
            r.key,
        ),
    )
    best = ranked[0]
    return {
        "strategy": best.key,
        "ranking": [r.key for r in ranked],
        "basis": "lowest peak risk index across phases, then fewest cut-overs without a fallback, then the "
        "smallest peak number of impacted entities, then fewest new single points of failure",
    }
