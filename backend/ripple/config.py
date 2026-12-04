"""Loading of the versioned analysis configuration from ``config/``.

The rule table, engine bounds and risk weights are data. Their combined
content hash is stored with every assessment so a result can be reproduced or
its difference explained.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from ripple.domain.canonical import canonical_hash
from ripple.domain.model import Criticality, to_micro
from ripple.domain.rules import RuleSet, config_to_canonical, parse_rules
from ripple.risk.config import RiskConfig, parse_risk_config

REPO_ROOT = Path(__file__).resolve().parents[2]


def config_dir() -> Path:
    return Path(os.environ.get("RIPPLE_CONFIG_DIR", REPO_ROOT / "config"))


@dataclass(frozen=True, slots=True)
class EngineConfig:
    max_depth: int
    min_impact: int
    max_visited: int
    material_threshold: int
    alternative_predecessors: int
    spof_min_critical_processes: int
    spof_threshold: int
    spof_critical_levels: frozenset[Criticality]
    content_hash: str

    def with_overrides(self, **kw: Any) -> EngineConfig:
        data = {
            "max_depth": self.max_depth,
            "min_impact": self.min_impact / 1_000_000,
            "max_visited": self.max_visited,
            "material_threshold": self.material_threshold / 1_000_000,
            "alternative_predecessors": self.alternative_predecessors,
            "spof": {
                "min_critical_processes": self.spof_min_critical_processes,
                "threshold": self.spof_threshold / 1_000_000,
                "critical_levels": sorted(c.value for c in self.spof_critical_levels),
            },
        }
        for k, v in kw.items():
            data[k] = v
        return parse_engine_config(data)


def parse_engine_config(raw: dict[str, Any]) -> EngineConfig:
    spof = raw.get("spof", {})
    max_depth = int(raw.get("max_depth", 6))
    if not 1 <= max_depth <= 50:
        raise ValueError("max_depth must be between 1 and 50")
    max_visited = int(raw.get("max_visited", 5000))
    if max_visited < 1:
        raise ValueError("max_visited must be positive")
    content = {k: v for k, v in raw.items() if not k.startswith("_")}
    return EngineConfig(
        max_depth=max_depth,
        min_impact=to_micro(float(raw.get("min_impact", 0.05))),
        max_visited=max_visited,
        material_threshold=to_micro(float(raw.get("material_threshold", 0.5))),
        alternative_predecessors=int(raw.get("alternative_predecessors", 3)),
        spof_min_critical_processes=int(spof.get("min_critical_processes", 2)),
        spof_threshold=to_micro(float(spof.get("threshold", 0.5))),
        spof_critical_levels=frozenset(
            Criticality(c) for c in spof.get("critical_levels", ["high", "critical"])
        ),
        content_hash=canonical_hash(config_to_canonical(content)),
    )


def _read_json(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as fh:
        data: dict[str, Any] = json.load(fh)
    return data


def load_rules(path: Path | None = None) -> RuleSet:
    return parse_rules(_read_json(path or config_dir() / "propagation_rules.json"))


def load_engine_config(path: Path | None = None) -> EngineConfig:
    return parse_engine_config(_read_json(path or config_dir() / "engine.json"))


def load_raw(name: str) -> dict[str, Any]:
    return _read_json(config_dir() / name)


@lru_cache(maxsize=1)
def default_rules() -> RuleSet:
    return load_rules()


@lru_cache(maxsize=1)
def default_engine_config() -> EngineConfig:
    return load_engine_config()


@dataclass(frozen=True, slots=True)
class AnalysisConfig:
    """Everything that determines a deterministic result, plus its combined hash."""

    rules: RuleSet
    engine: EngineConfig
    risk: RiskConfig
    content_hash: str

    def snapshot(self) -> dict[str, Any]:
        """Content-addressed description stored with each assessment."""
        return {
            "rules": {"version": self.rules.version, "hash": self.rules.content_hash},
            "engine": {"hash": self.engine.content_hash},
            "risk": {"version": self.risk.version, "hash": self.risk.content_hash},
            "combined": self.content_hash,
        }


def build_analysis_config(rules: RuleSet, engine: EngineConfig, risk: RiskConfig) -> AnalysisConfig:
    return AnalysisConfig(
        rules=rules,
        engine=engine,
        risk=risk,
        content_hash=canonical_hash(
            {"rules": rules.content_hash, "engine": engine.content_hash, "risk": risk.content_hash}
        ),
    )


def load_risk_config(path: Path | None = None) -> RiskConfig:
    return parse_risk_config(_read_json(path or config_dir() / "risk.json"))


@lru_cache(maxsize=1)
def default_analysis_config() -> AnalysisConfig:
    return build_analysis_config(default_rules(), default_engine_config(), load_risk_config())


def load_config_documents() -> dict[str, dict[str, Any]]:
    """Raw configuration documents, for snapshotting alongside results."""
    return {
        "propagation_rules": load_raw("propagation_rules.json"),
        "engine": load_raw("engine.json"),
        "risk": load_raw("risk.json"),
    }
