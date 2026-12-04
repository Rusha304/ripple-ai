"""Immutable result types produced by the deterministic analysis engine.

All numeric values are integers (micro-units for scores). Every collection is
ordered explicitly so ``canonical_hash(result)`` is reproducible.
"""

from __future__ import annotations

from dataclasses import dataclass

from ripple.domain.model import (
    ChangeSpec,
    Channel,
    Criticality,
    EntityType,
    Redundancy,
    RelationType,
    Tier,
)
from ripple.graph.propagation import PathStep


@dataclass(frozen=True, slots=True)
class EntityRef:
    id: str
    name: str
    type: EntityType


@dataclass(frozen=True, slots=True)
class ImpactedEntity:
    id: str
    name: str
    type: EntityType
    criticality: Criticality | None
    tier: Tier
    channel: Channel
    score: int
    hops: int
    min_hops: int
    direct: bool
    path: tuple[PathStep, ...]
    inputs_impacted: int
    inputs_total: int
    alternative_predecessors: tuple[str, ...]
    path_flags: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DepartmentImpact:
    id: str
    name: str
    entities: tuple[str, ...]
    max_score: int
    tiers: tuple[Tier, ...]


@dataclass(frozen=True, slots=True)
class Stakeholder:
    id: str
    name: str
    type: EntityType
    roles: tuple[str, ...]
    entities: tuple[str, ...]
    max_score: int


@dataclass(frozen=True, slots=True)
class ApprovalRequirement:
    approver: str
    approver_name: str
    for_entity: str
    reason: str
    edge: str


@dataclass(frozen=True, slots=True)
class GovernanceItem:
    id: str
    name: str
    type: EntityType
    applies_to: tuple[str, ...]
    via_owner_scope: tuple[str, ...]
    relation_ids: tuple[str, ...]
    max_score: int


@dataclass(frozen=True, slots=True)
class CycleInfo:
    nodes: tuple[str, ...]
    cycle: tuple[str, ...]
    edges: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SpofInfo:
    id: str
    name: str
    type: EntityType
    status: str  # "confirmed" (no redundancy) or "unassessed" (redundancy unknown)
    redundancy: Redundancy
    processes: tuple[str, ...]
    max_score: int


@dataclass(frozen=True, slots=True)
class SpofReport:
    graph_version: int
    threshold: int
    min_processes: int
    max_depth: int
    critical_processes: tuple[str, ...]
    entities: tuple[SpofInfo, ...]


@dataclass(frozen=True, slots=True)
class Limits:
    max_depth: int
    min_impact: int
    max_visited: int
    compliance_max_hops: int
    depth_truncated: int
    depth_truncated_best: int
    visit_truncated: bool
    omitted_upper_bound: int


@dataclass(frozen=True, slots=True)
class Notice:
    code: str
    severity: str  # "info" | "warning"
    message: str
    entities: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TraversalStats:
    labels_pushed: int
    labels_popped: int
    dominated: int
    below_threshold: int
    edges_scanned: int
    entities_reached: int


@dataclass(frozen=True, slots=True)
class StructuralChange:
    new_relationships: tuple[str, ...]
    new_cycles: tuple[CycleInfo, ...]
    new_spofs: tuple[str, ...]
    resolved_spofs: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ImpactResult:
    engine_version: str
    rules_version: str
    graph_version: int
    change: ChangeSpec
    changed: tuple[EntityRef, ...]
    added: tuple[str, ...]
    impacted: tuple[ImpactedEntity, ...]
    departments: tuple[DepartmentImpact, ...]
    processes: tuple[str, ...]
    stakeholders: tuple[Stakeholder, ...]
    approvals: tuple[ApprovalRequirement, ...]
    governance: tuple[GovernanceItem, ...]
    cycles: tuple[CycleInfo, ...]
    spofs: tuple[SpofInfo, ...]
    structural: StructuralChange | None
    limits: Limits
    notices: tuple[Notice, ...]
    stats: TraversalStats

    def tier(self, tier: Tier) -> tuple[ImpactedEntity, ...]:
        return tuple(i for i in self.impacted if i.tier is tier)

    def get(self, entity_id: str) -> ImpactedEntity | None:
        for i in self.impacted:
            if i.id == entity_id:
                return i
        return None


@dataclass(frozen=True, slots=True)
class EntityDiff:
    id: str
    fields: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class GraphDiff:
    from_version: int
    to_version: int
    added_entities: tuple[str, ...]
    removed_entities: tuple[str, ...]
    modified_entities: tuple[EntityDiff, ...]
    added_relationships: tuple[str, ...]
    removed_relationships: tuple[str, ...]
    modified_relationships: tuple[EntityDiff, ...]

    @property
    def is_empty(self) -> bool:
        return not (
            self.added_entities
            or self.removed_entities
            or self.modified_entities
            or self.added_relationships
            or self.removed_relationships
            or self.modified_relationships
        )


DEPENDENCY_RELATIONS = frozenset(
    {
        RelationType.DEPENDS_ON,
        RelationType.USES,
        RelationType.READS_FROM,
        RelationType.WRITES_TO,
        RelationType.PROVIDES_SERVICE_TO,
    }
)
