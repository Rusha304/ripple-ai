"""Core domain vocabulary shared by every module.

Nothing here performs I/O. Scores and strengths are integers in micro-units
(``SCALE`` = 1.0) so that results are exact and identical across platforms.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

SCALE = 1_000_000
"""Fixed-point unit: an integer ``x`` represents ``x / SCALE``."""


def to_micro(value: float) -> int:
    """Convert a fraction in [0, 1] to micro-units (rounded, never truncated)."""
    if not 0.0 <= value <= 1.0:
        raise ValueError(f"fraction out of range: {value}")
    return round(value * SCALE)


def mul(a: int, b: int) -> int:
    """Multiply two micro-unit values. Exact integer arithmetic, floor rounding."""
    return (a * b) // SCALE


def fmt(micro: int) -> str:
    """Human-readable rendering of a micro-unit value with three decimals."""
    return f"{micro / SCALE:.3f}"


class EntityType(StrEnum):
    DEPARTMENT = "department"
    TEAM = "team"
    SYSTEM = "system"
    APPLICATION = "application"
    API = "api"
    DATABASE = "database"
    PROCESS = "process"
    POLICY = "policy"
    CONTRACT = "contract"
    VENDOR = "vendor"
    COMPLIANCE_REQUIREMENT = "compliance_requirement"
    FINANCIAL_OPERATION = "financial_operation"
    DATA_PIPELINE = "data_pipeline"


ORG_TYPES = frozenset({EntityType.DEPARTMENT, EntityType.TEAM})
GOVERNANCE_TYPES = frozenset(
    {EntityType.POLICY, EntityType.CONTRACT, EntityType.COMPLIANCE_REQUIREMENT}
)
OPERATIONAL_TYPES = frozenset(set(EntityType) - ORG_TYPES - GOVERNANCE_TYPES)
TECHNICAL_TYPES = frozenset(
    {
        EntityType.SYSTEM,
        EntityType.APPLICATION,
        EntityType.API,
        EntityType.DATABASE,
        EntityType.DATA_PIPELINE,
    }
)
BUSINESS_TYPES = frozenset({EntityType.PROCESS, EntityType.FINANCIAL_OPERATION})


class EntityClass(StrEnum):
    OPERATIONAL = "operational"
    GOVERNANCE = "governance"
    ORG = "org"


def entity_class(t: EntityType) -> EntityClass:
    if t in ORG_TYPES:
        return EntityClass.ORG
    if t in GOVERNANCE_TYPES:
        return EntityClass.GOVERNANCE
    return EntityClass.OPERATIONAL


class RelationType(StrEnum):
    DEPENDS_ON = "DEPENDS_ON"
    OWNED_BY = "OWNED_BY"
    USES = "USES"
    READS_FROM = "READS_FROM"
    WRITES_TO = "WRITES_TO"
    GOVERNED_BY = "GOVERNED_BY"
    INTEGRATES_WITH = "INTEGRATES_WITH"
    PROVIDES_SERVICE_TO = "PROVIDES_SERVICE_TO"
    REQUIRES_APPROVAL_FROM = "REQUIRES_APPROVAL_FROM"
    CONSTRAINED_BY = "CONSTRAINED_BY"


class Criticality(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


CRITICALITY_WEIGHT: Mapping[Criticality, int] = {
    Criticality.LOW: 250_000,
    Criticality.MEDIUM: 500_000,
    Criticality.HIGH: 750_000,
    Criticality.CRITICAL: 1_000_000,
}


class Redundancy(StrEnum):
    NONE = "none"
    PARTIAL = "partial"
    FULL = "full"
    UNKNOWN = "unknown"


class VerificationStatus(StrEnum):
    CONFIRMED = "confirmed"
    INFERRED_RULE = "inferred_rule"
    INFERRED_AI = "inferred_ai"
    CONFLICTING = "conflicting"


class Channel(StrEnum):
    """How impact reaches an entity.

    AVAIL and DATA propagate transitively. CONTRACT, COMPLIANCE and OWNERSHIP
    are one-hop obligations that never propagate on their own.
    """

    AVAIL = "AVAIL"
    DATA = "DATA"
    CONTRACT = "CONTRACT"
    COMPLIANCE = "COMPLIANCE"
    OWNERSHIP = "OWNERSHIP"


PROPAGATING_CHANNELS = (Channel.AVAIL, Channel.DATA)
CHANNEL_RANK: Mapping[Channel, int] = {
    Channel.AVAIL: 5,
    Channel.CONTRACT: 4,
    Channel.COMPLIANCE: 3,
    Channel.DATA: 2,
    Channel.OWNERSHIP: 1,
}


class Tier(StrEnum):
    IMPACTED = "impacted"
    AT_RISK = "at_risk_if_unmitigated"


class ChangeKind(StrEnum):
    REMOVE = "REMOVE"
    MODIFY_INTERFACE = "MODIFY_INTERFACE"
    MODIFY_BEHAVIOR = "MODIFY_BEHAVIOR"
    REPLACE = "REPLACE"
    POLICY_CHANGE = "POLICY_CHANGE"
    ORG_CHANGE = "ORG_CHANGE"
    ADD_ENTITY = "ADD_ENTITY"
    ADD_RELATIONSHIP = "ADD_RELATIONSHIP"
    REMOVE_RELATIONSHIP = "REMOVE_RELATIONSHIP"


@dataclass(frozen=True, slots=True)
class EntityRecord:
    """An entity as the analysis engine sees it at one graph version."""

    id: str
    name: str
    type: EntityType
    criticality: Criticality | None = None
    redundancy: Redundancy = Redundancy.UNKNOWN
    attributes: Mapping[str, Any] = field(default_factory=dict, compare=True, hash=False)

    @property
    def cls(self) -> EntityClass:
        return entity_class(self.type)


@dataclass(frozen=True, slots=True)
class EdgeRecord:
    """A relationship ``source --type--> target`` at one graph version.

    ``strength`` is in micro-units; ``None`` means unknown.
    """

    id: str
    source: str
    target: str
    type: RelationType
    strength: int | None = None
    criticality: Criticality | None = None
    status: VerificationStatus = VerificationStatus.CONFIRMED
    evidence_count: int = 0

    def other(self, node_id: str) -> str:
        return self.target if node_id == self.source else self.source


@dataclass(frozen=True, slots=True)
class ChangeSpec:
    """A structured, normalised description of a proposed change.

    ``targets`` holds entity ids, except for REMOVE_RELATIONSHIP where it holds
    relationship ids. Optional fields only apply to the kinds that use them.
    """

    kind: ChangeKind
    targets: tuple[str, ...]
    replacement: str | None = None
    new_entity: EntityRecord | None = None
    new_edges: tuple[EdgeRecord, ...] = ()
    compatibility: int = 0
    parity: int = 0
    description: str = ""

    def normalised(self) -> ChangeSpec:
        return ChangeSpec(
            kind=self.kind,
            targets=tuple(sorted(set(self.targets))),
            replacement=self.replacement,
            new_entity=self.new_entity,
            new_edges=tuple(sorted(self.new_edges, key=lambda e: e.id)),
            compatibility=self.compatibility,
            parity=self.parity,
            description=self.description.strip(),
        )
