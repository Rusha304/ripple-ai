"""Propagation rule table: parsing, validation and content hashing.

The table is data (``config/propagation_rules.json``); this module turns it
into immutable lookup structures and rejects tables that would break the
engine's correctness argument (see ``docs/algorithms.md``).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from ripple.domain.canonical import canonical_hash
from ripple.domain.model import CHANNEL_RANK, Channel, RelationType, to_micro


class Direction(StrEnum):
    BACKWARD = "backward"  # impact flows from edge target to edge source
    FORWARD = "forward"  # impact flows from edge source to edge target
    BOTH = "both"


class RuleError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Transition:
    to: Channel
    coef: int


@dataclass(frozen=True, slots=True)
class Flow:
    direction: Direction
    use_strength: bool
    avail: Transition | None
    data: Transition | None

    def transition(self, channel: Channel) -> Transition | None:
        if channel is Channel.AVAIL:
            return self.avail
        if channel is Channel.DATA:
            return self.data
        return None


@dataclass(frozen=True, slots=True)
class LabelRule:
    direction: Direction
    coef: int
    use_strength: bool


@dataclass(frozen=True, slots=True)
class RelationRule:
    flows: tuple[Flow, ...]
    contract: LabelRule | None = None
    compliance: LabelRule | None = None
    compliance_scope: LabelRule | None = None
    ownership: LabelRule | None = None


@dataclass(frozen=True, slots=True)
class RuleSet:
    version: str
    relations: Mapping[RelationType, RelationRule]
    carries: Mapping[Channel, Transition]
    compliance_max_hops: int
    unknown_strength: int
    content_hash: str

    def rule(self, rel: RelationType) -> RelationRule:
        return self.relations[rel]


def _transition(raw: Any, where: str) -> Transition | None:
    if raw is None:
        return None
    to = Channel(raw["to"])
    if to not in (Channel.AVAIL, Channel.DATA):
        raise RuleError(f"{where}: flows may only produce AVAIL or DATA, got {to}")
    coef = float(raw["coef"])
    if not 0.0 < coef <= 1.0:
        raise RuleError(f"{where}: coefficient {coef} outside (0, 1]")
    return Transition(to=to, coef=to_micro(coef))


def _label(raw: Any, where: str) -> LabelRule | None:
    if raw is None:
        return None
    coef = float(raw["coef"])
    if not 0.0 < coef <= 1.0:
        raise RuleError(f"{where}: coefficient {coef} outside (0, 1]")
    return LabelRule(
        direction=Direction(raw["direction"]),
        coef=to_micro(coef),
        use_strength=bool(raw.get("use_strength", False)),
    )


def parse_rules(raw: Mapping[str, Any]) -> RuleSet:
    """Parse and validate a rule table. Raises RuleError on any violation."""
    rel_raw = raw.get("relations", {})
    relations: dict[RelationType, RelationRule] = {}
    for rel in RelationType:
        if rel.value not in rel_raw:
            raise RuleError(f"rule table has no row for {rel.value}")
        row = rel_raw[rel.value]
        flows = []
        for i, f in enumerate(row.get("flows", [])):
            where = f"{rel.value}.flows[{i}]"
            avail = _transition(f.get("avail"), where + ".avail")
            data = _transition(f.get("data"), where + ".data")
            if data is not None:
                if avail is None:
                    raise RuleError(f"{where}: a DATA transition requires an AVAIL transition")
                if data.to is not Channel.DATA:
                    raise RuleError(f"{where}: DATA impact can never become AVAIL")
                if avail.coef < data.coef or CHANNEL_RANK[avail.to] < CHANNEL_RANK[data.to]:
                    raise RuleError(
                        f"{where}: AVAIL transition must dominate the DATA transition "
                        "(coefficient and channel rank)"
                    )
            if avail is None and data is None:
                raise RuleError(f"{where}: flow has no transitions")
            flows.append(
                Flow(
                    direction=Direction(f["direction"]),
                    use_strength=bool(f.get("use_strength", True)),
                    avail=avail,
                    data=data,
                )
            )
        unknown = set(row) - {"flows", "contract", "compliance", "compliance_scope", "ownership"}
        if unknown:
            raise RuleError(f"{rel.value}: unknown keys {sorted(unknown)}")
        relations[rel] = RelationRule(
            flows=tuple(flows),
            contract=_label(row.get("contract"), f"{rel.value}.contract"),
            compliance=_label(row.get("compliance"), f"{rel.value}.compliance"),
            compliance_scope=_label(row.get("compliance_scope"), f"{rel.value}.compliance_scope"),
            ownership=_label(row.get("ownership"), f"{rel.value}.ownership"),
        )
    carries: dict[Channel, Transition] = {}
    for label, c in raw.get("carries", {}).items():
        ch = Channel(label)
        if ch not in (Channel.CONTRACT, Channel.COMPLIANCE):
            raise RuleError(f"carries: only CONTRACT and COMPLIANCE may carry, got {ch}")
        t = _transition(c, f"carries.{label}")
        assert t is not None
        carries[ch] = t
    max_hops = int(raw.get("compliance_max_hops", 3))
    if not 1 <= max_hops <= 10:
        raise RuleError("compliance_max_hops must be between 1 and 10")
    unknown_strength = float(raw.get("unknown_strength", 1.0))
    if not 0.0 < unknown_strength <= 1.0:
        raise RuleError("unknown_strength must be in (0, 1]")
    content = {k: v for k, v in raw.items() if not k.startswith("_")}
    return RuleSet(
        version=str(raw.get("version", "unversioned")),
        relations=relations,
        carries=carries,
        compliance_max_hops=max_hops,
        unknown_strength=to_micro(unknown_strength),
        content_hash=canonical_hash(_floats_to_micro(content)),
    )


def _floats_to_micro(obj: Any) -> Any:
    """Make a config document hashable canonically (floats become micro-units)."""
    if isinstance(obj, float):
        return round(obj * 1_000_000)
    if isinstance(obj, dict):
        return {k: _floats_to_micro(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_floats_to_micro(v) for v in obj]
    return obj


config_to_canonical = _floats_to_micro
