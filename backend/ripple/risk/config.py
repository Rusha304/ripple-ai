"""Risk configuration: factor weights, bands and normalisation references."""

from __future__ import annotations

import itertools
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ripple.domain.canonical import canonical_hash
from ripple.domain.model import SCALE, to_micro
from ripple.domain.rules import config_to_canonical

FACTOR_LABELS = {
    "criticality": "System criticality",
    "dependency_strength": "Dependency strength",
    "downstream_impact": "Downstream operational impact",
    "financial_exposure": "Financial exposure",
    "compliance_sensitivity": "Compliance sensitivity",
    "redundancy_gap": "Lack of redundancy",
    "data_availability": "Data availability",
    "customer_impact": "Customer impact",
}


@dataclass(frozen=True, slots=True)
class RiskConfig:
    version: str
    weights: Mapping[str, int]
    bands: tuple[tuple[str, int], ...]
    at_risk_weight: int
    downstream_reference: int  # micro-units of "weighted entities"
    financial_reference: int  # USD per day
    governance_sensitivity: Mapping[str, int]
    data_classification: Mapping[str, int]
    redundancy_gap: Mapping[str, int]
    confidence_high: int
    confidence_medium: int
    content_hash: str


def parse_risk_config(raw: Mapping[str, Any]) -> RiskConfig:
    weights = {k: to_micro(float(v)) for k, v in raw["weights"].items()}
    unknown = set(weights) - set(FACTOR_LABELS)
    if unknown:
        raise ValueError(f"unknown risk factors: {sorted(unknown)}")
    missing = set(FACTOR_LABELS) - set(weights)
    if missing:
        raise ValueError(f"risk weights missing for: {sorted(missing)}")
    if sum(weights.values()) <= 0:
        raise ValueError("risk weights must not all be zero")
    bands = tuple((b["name"], to_micro(float(b["upto"]))) for b in raw["bands"])
    if (
        not bands
        or bands[-1][1] != SCALE
        or any(a[1] >= b[1] for a, b in itertools.pairwise(bands))
    ):
        raise ValueError("risk bands must be increasing and end at 1.0")
    content = {k: v for k, v in raw.items() if not k.startswith("_")}
    return RiskConfig(
        version=str(raw.get("version", "unversioned")),
        weights=weights,
        bands=bands,
        at_risk_weight=to_micro(float(raw.get("at_risk_weight", 0.5))),
        downstream_reference=round(float(raw.get("downstream_reference", 12.0)) * SCALE),
        financial_reference=int(raw.get("financial_reference_usd_per_day", 250_000)),
        governance_sensitivity={
            k: to_micro(float(v)) for k, v in raw["governance_sensitivity"].items()
        },
        data_classification={
            k: to_micro(float(v)) for k, v in raw["data_classification_sensitivity"].items()
        },
        redundancy_gap={k: to_micro(float(v)) for k, v in raw["redundancy_gap"].items()},
        confidence_high=to_micro(float(raw["confidence_bands"]["high"])),
        confidence_medium=to_micro(float(raw["confidence_bands"]["medium"])),
        content_hash=canonical_hash(config_to_canonical(content)),
    )
