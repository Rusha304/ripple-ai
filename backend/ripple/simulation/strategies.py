"""Implementation strategies as phased, typed graph operations.

Strategies differ only in *which operations happen in which phase*; every
number shown for a strategy comes from running the unchanged impact engine
on the resulting overlays. Parameters that cannot be derived from the graph
(how compatible the replacement's interface is, how faithful its behaviour)
are explicit, user-adjustable assumptions stored with the simulation.

Replacing X with X':
* the replacement takes over X's upstream needs and its governance,
  ownership and approval obligations (copied relationships);
* consumers are the entities whose contract rule points at X; they are
  retargeted to X' (or to an adapter) in the order the strategy dictates.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any

from ripple.domain.model import (
    SCALE,
    Criticality,
    EdgeRecord,
    EntityRecord,
    EntityType,
    Redundancy,
    RelationType,
    VerificationStatus,
)
from ripple.domain.rules import Direction, RuleSet
from ripple.graph.overlay import (
    AddEntity,
    AddRelationship,
    Aspect,
    ModifyEntity,
    Op,
    RemoveEntity,
    RemoveRelationship,
    Retarget,
)
from ripple.graph.view import GraphView

_INHERITED = frozenset(
    {
        RelationType.OWNED_BY,
        RelationType.GOVERNED_BY,
        RelationType.CONSTRAINED_BY,
        RelationType.REQUIRES_APPROVAL_FROM,
    }
)


@dataclass(frozen=True, slots=True)
class Phase:
    name: str
    description: str
    ops: tuple[Op, ...]


@dataclass(frozen=True, slots=True)
class Strategy:
    key: str
    name: str
    description: str
    assumptions: dict[str, Any]
    phases: tuple[Phase, ...]


@dataclass(frozen=True, slots=True)
class ReplacementSpec:
    target: str
    new_entity: EntityRecord | None = None  # None: replace with an existing entity
    existing_replacement: str | None = None
    compatibility: int = 0  # how much of the old interface the replacement honours
    parity: int = 700_000  # behavioural faithfulness of the replacement
    validated_parity: int = 950_000  # parity after a successful parallel run
    adapter_compatibility: int = 900_000
    params: dict[str, Any] = field(default_factory=dict)

    @property
    def replacement_id(self) -> str:
        if self.new_entity is not None:
            return self.new_entity.id
        assert self.existing_replacement is not None
        return self.existing_replacement


def _edge_id(*parts: str) -> str:
    return "sim-" + hashlib.sha256("|".join(parts).encode()).hexdigest()[:12]


def consumer_edges(view: GraphView, target: str, rules: RuleSet) -> list[tuple[EdgeRecord, str]]:
    """Edges whose contract obligation points at ``target``, with the consumer's id."""
    out: list[tuple[EdgeRecord, str]] = []
    for e in view.in_edges(target):
        lr = rules.rule(e.type).contract
        if lr is not None and lr.direction in (Direction.BACKWARD, Direction.BOTH):
            out.append((e, e.source))
    for e in view.out_edges(target):
        lr = rules.rule(e.type).contract
        if lr is not None and lr.direction in (Direction.FORWARD, Direction.BOTH):
            out.append((e, e.target))
    return sorted(out, key=lambda x: (x[1], x[0].id))


def _inherited_edges(view: GraphView, target: str, new_id: str, consumers: set[str]) -> list[Op]:
    """Copy X's upstream needs and obligations onto the replacement.

    X's outputs (what it writes to) are not copied: they *move* to the replacement
    when X is switched off (see ``_outputs``).
    """
    ops: list[Op] = []
    for e in view.out_edges(target):
        if e.id in consumers:
            continue
        if e.type in _INHERITED or e.type in (
            RelationType.DEPENDS_ON,
            RelationType.READS_FROM,
            RelationType.USES,
        ):
            ops.append(
                AddRelationship(
                    EdgeRecord(
                        _edge_id(new_id, e.type.value, e.target),
                        new_id,
                        e.target,
                        e.type,
                        e.strength,
                        e.criticality,
                        VerificationStatus.INFERRED_RULE,
                    )
                )
            )
    for e in view.in_edges(target):
        if e.id in consumers:
            continue
        if e.type in (RelationType.PROVIDES_SERVICE_TO,):
            ops.append(
                AddRelationship(
                    EdgeRecord(
                        _edge_id(e.source, e.type.value, new_id),
                        e.source,
                        new_id,
                        e.type,
                        e.strength,
                        e.criticality,
                        VerificationStatus.INFERRED_RULE,
                    )
                )
            )
    return ops


def _outputs(view: GraphView, target: str, new_id: str, consumers: set[str]) -> list[Op]:
    """X's data outputs switch to the replacement when X stops running."""
    return [
        Retarget(e.id, target, new_id, SCALE)
        for e in view.out_edges(target)
        if e.type is RelationType.WRITES_TO and e.id not in consumers
    ]


def _introduce(spec: ReplacementSpec, view: GraphView, consumer_ids: set[str]) -> list[Op]:
    ops: list[Op] = []
    if spec.new_entity is not None:
        ops.append(AddEntity(spec.new_entity))
    ops += _inherited_edges(view, spec.target, spec.replacement_id, consumer_ids)
    return ops


def _waves(
    view: GraphView, consumers: list[tuple[EdgeRecord, str]]
) -> list[list[tuple[EdgeRecord, str]]]:
    """Least critical consumers migrate first; the most critical last."""

    def level(eid: str) -> int:
        c = view.node(eid).criticality
        return {
            None: 0,
            Criticality.LOW: 0,
            Criticality.MEDIUM: 0,
            Criticality.HIGH: 1,
            Criticality.CRITICAL: 2,
        }[c]

    buckets: dict[int, list[tuple[EdgeRecord, str]]] = {}
    for e, c in consumers:
        buckets.setdefault(level(c), []).append((e, c))
    return [buckets[k] for k in sorted(buckets)]


def default_strategies(view: GraphView, spec: ReplacementSpec, rules: RuleSet) -> list[Strategy]:
    x, xn = spec.target, spec.replacement_id
    consumers = consumer_edges(view, x, rules)
    consumer_edge_ids = {e.id for e, _c in consumers}
    intro = _introduce(spec, view, consumer_edge_ids)
    behaviour = ModifyEntity(xn, Aspect.BEHAVIOR, severity=SCALE - spec.parity)
    validated = ModifyEntity(xn, Aspect.BEHAVIOR, severity=SCALE - spec.validated_parity)
    retarget_all = [Retarget(e.id, x, xn, spec.compatibility) for e, _c in consumers]
    outputs = _outputs(view, x, xn, consumer_edge_ids)
    common = {
        "compatibility": spec.compatibility,
        "parity": spec.parity,
        "consumers": len(consumers),
        "inherits": "upstream needs, ownership, governance and approvals of " + view.node(x).name,
    }
    strategies = [
        Strategy(
            "immediate",
            "Immediate replacement",
            "Introduce the replacement, move every consumer and switch off the old system in one cut-over.",
            {**common},
            (
                Phase(
                    "Cut-over",
                    "Everything changes at once; there is no fallback.",
                    (*intro, *retarget_all, *outputs, behaviour, RemoveEntity(x)),
                ),
            ),
        ),
    ]
    waves = _waves(view, consumers)
    phased: list[Phase] = [
        Phase("Introduce", "Stand up the replacement alongside the old system.", (*intro,))
    ]
    for i, wave in enumerate(waves, 1):
        names = ", ".join(view.node(c).name for _e, c in wave[:4]) + ("…" if len(wave) > 4 else "")
        phased.append(
            Phase(
                f"Migrate wave {i}",
                f"Move {len(wave)} consumer(s): {names}",
                (*[Retarget(e.id, x, xn, spec.compatibility) for e, _c in wave], behaviour),
            )
        )
    phased.append(
        Phase(
            "Decommission",
            "Switch off the old system once every consumer has moved; "
            "its outputs now come from the replacement.",
            (*outputs, behaviour, RemoveEntity(x)),
        )
    )
    strategies.append(
        Strategy(
            "phased",
            "Phased migration",
            "Migrate consumers in waves, least critical first, then decommission.",
            {**common, "waves": len(waves)},
            tuple(phased),
        )
    )
    # reconciliation: the replacement reads the old system's results to compare them,
    # so changes flow from the old system to the new one, never back. The replacement
    # does not need the feed to operate, hence the low strength.
    recon = EdgeRecord(
        _edge_id(xn, "reconcile", x),
        xn,
        x,
        RelationType.READS_FROM,
        300_000,
        None,
        VerificationStatus.INFERRED_RULE,
    )
    strategies.append(
        Strategy(
            "parallel",
            "Parallel run",
            "Run both systems side by side and reconcile outputs before cutting consumers over.",
            {**common, "validated_parity": spec.validated_parity},
            (
                Phase(
                    "Parallel run",
                    "Both systems process the same work; outputs are reconciled.",
                    (*intro, AddRelationship(recon), behaviour),
                ),
                Phase(
                    "Cut-over",
                    "Consumers move once reconciliation has validated the replacement.",
                    (*retarget_all, validated),
                ),
                Phase(
                    "Decommission",
                    "Stop reconciliation and switch off the old system.",
                    (RemoveRelationship(recon.id), *outputs, validated, RemoveEntity(x)),
                ),
            ),
        )
    )
    adapter = EntityRecord(
        f"{xn}-compat-adapter",
        f"{view.node(x).name} compatibility adapter",
        EntityType.API,
        view.node(x).criticality,
        Redundancy.UNKNOWN,
        {"simulated": True},
    )
    adapter_link = EdgeRecord(
        _edge_id(adapter.id, "DEPENDS_ON", xn),
        adapter.id,
        xn,
        RelationType.DEPENDS_ON,
        SCALE,
        view.node(x).criticality,
        VerificationStatus.INFERRED_RULE,
    )
    strategies.append(
        Strategy(
            "compat_layer",
            "Temporary compatibility layer",
            "Put an adapter that speaks the old interface in front of the replacement, so consumers move "
            "without changing code; retire the adapter later.",
            {**common, "adapter_compatibility": spec.adapter_compatibility},
            (
                Phase(
                    "Introduce replacement and adapter",
                    "The adapter translates the old interface.",
                    (*intro, AddEntity(adapter), AddRelationship(adapter_link), behaviour),
                ),
                Phase(
                    "Move consumers to the adapter",
                    "Consumers keep their integration code.",
                    tuple(
                        Retarget(e.id, x, adapter.id, spec.adapter_compatibility)
                        for e, _c in consumers
                    ),
                ),
                Phase(
                    "Decommission",
                    "Switch off the old system; its outputs come from the replacement.",
                    (*outputs, behaviour, RemoveEntity(x)),
                ),
            ),
        )
    )
    return strategies
