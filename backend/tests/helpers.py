"""Small builders for hand-written test graphs."""

from __future__ import annotations

from collections.abc import Iterable

from ripple.config import EngineConfig, default_engine_config, default_rules
from ripple.domain.model import (
    ChangeKind,
    ChangeSpec,
    Criticality,
    EdgeRecord,
    EntityRecord,
    EntityType,
    Redundancy,
    RelationType,
    VerificationStatus,
    to_micro,
)
from ripple.domain.rules import RuleSet
from ripple.graph.impact import analyze_change
from ripple.graph.results import ImpactResult
from ripple.graph.view import BaseGraph

E = EntityType
R = RelationType

EdgeSpec = tuple  # (source, relation, target) or (source, relation, target, strength)


def graph(
    nodes: dict[str, EntityType | tuple[EntityType, Criticality | None, Redundancy]],
    edges: Iterable[EdgeSpec],
    version: int = 1,
    status: VerificationStatus = VerificationStatus.CONFIRMED,
) -> BaseGraph:
    ents = []
    for nid, spec in nodes.items():
        if isinstance(spec, tuple):
            t, crit, red = spec
            ents.append(EntityRecord(nid, nid.replace("_", " ").title(), t, crit, red))
        else:
            ents.append(EntityRecord(nid, nid.replace("_", " ").title(), spec))
    recs = []
    for i, spec in enumerate(edges):
        src, rel, tgt = spec[0], spec[1], spec[2]
        strength = spec[3] if len(spec) > 3 else None
        recs.append(
            EdgeRecord(
                id=f"r{i:03d}",
                source=src,
                target=tgt,
                type=rel,
                strength=None if strength is None else to_micro(strength),
                status=status,
            )
        )
    return BaseGraph(ents, recs, version=version)


def run(
    view: BaseGraph,
    kind: ChangeKind,
    *targets: str,
    rules: RuleSet | None = None,
    cfg: EngineConfig | None = None,
) -> ImpactResult:
    return analyze_change(
        view,
        ChangeSpec(kind, tuple(targets)),
        rules or default_rules(),
        cfg or default_engine_config(),
    )


def scores(result: ImpactResult, tier: str | None = None) -> dict[str, float]:
    return {
        i.id: i.score / 1_000_000
        for i in result.impacted
        if tier is None or i.tier.value == tier
    }
