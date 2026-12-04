"""SYNTHETIC scalable graph generator for performance testing.

Produces a layered, enterprise-shaped graph of any size: departments own
teams, teams own systems, APIs and databases; processes depend on systems;
systems depend on each other with a hub-heavy (preferential attachment)
degree distribution; policies and contracts govern a share of entities.
Deterministic for a given seed. Not used for the demo; never presented as
real data.

Usage:  uv run python -m synthetic.generator 10000 --out var/synthetic-10k.json
"""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

from ripple.domain.model import (
    Criticality,
    EdgeRecord,
    EntityRecord,
    EntityType,
    Redundancy,
    RelationType,
    VerificationStatus,
)
from ripple.graph.view import BaseGraph

_MIX = [  # share of non-org entities by type
    (EntityType.SYSTEM, 0.20),
    (EntityType.APPLICATION, 0.18),
    (EntityType.API, 0.17),
    (EntityType.DATABASE, 0.10),
    (EntityType.DATA_PIPELINE, 0.05),
    (EntityType.PROCESS, 0.16),
    (EntityType.FINANCIAL_OPERATION, 0.04),
    (EntityType.VENDOR, 0.03),
    (EntityType.POLICY, 0.03),
    (EntityType.CONTRACT, 0.02),
    (EntityType.COMPLIANCE_REQUIREMENT, 0.02),
]
_TECH = {
    EntityType.SYSTEM,
    EntityType.APPLICATION,
    EntityType.API,
    EntityType.DATABASE,
    EntityType.DATA_PIPELINE,
}
_CRIT = [None, Criticality.LOW, Criticality.MEDIUM, Criticality.HIGH, Criticality.CRITICAL]


def generate(n_entities: int, seed: int = 7, avg_dependencies: float = 2.4) -> BaseGraph:
    rnd = random.Random(seed)
    n_depts = max(4, n_entities // 400)
    n_teams = max(8, n_entities // 40)
    ents: list[EntityRecord] = []
    edges: list[EdgeRecord] = []
    eid = 0

    def add_edge(s: str, t: str, rel: RelationType, strength: float | None) -> None:
        nonlocal eid
        if s == t:
            return
        edges.append(
            EdgeRecord(
                f"s{eid}",
                s,
                t,
                rel,
                None if strength is None else round(strength * 1_000_000),
                None,
                VerificationStatus.CONFIRMED
                if rnd.random() < 0.85
                else VerificationStatus.INFERRED_RULE,
            )
        )
        eid += 1

    depts = [f"dept-{i}" for i in range(n_depts)]
    teams = [f"team-{i}" for i in range(n_teams)]
    ents += [EntityRecord(d, f"Department {i}", EntityType.DEPARTMENT) for i, d in enumerate(depts)]
    ents += [EntityRecord(t, f"Team {i}", EntityType.TEAM) for i, t in enumerate(teams)]
    for t in teams:
        add_edge(t, rnd.choice(depts), RelationType.OWNED_BY, None)
    remaining = max(0, n_entities - len(ents))
    by_type: dict[EntityType, list[str]] = {t: [] for t, _ in _MIX}
    types = [t for t, _ in _MIX]
    weights = [w for _, w in _MIX]
    for i in range(remaining):
        t = rnd.choices(types, weights)[0]
        nid = f"{t.value}-{i}"
        crit = rnd.choices(_CRIT, [0.15, 0.2, 0.3, 0.25, 0.1])[0]
        red = rnd.choices(list(Redundancy), [0.25, 0.25, 0.2, 0.3])[0]
        ents.append(EntityRecord(nid, f"{t.value.replace('_', ' ').title()} {i}", t, crit, red))
        by_type[t].append(nid)
    tech = [n for t in _TECH for n in by_type[t]]
    gov = (
        by_type[EntityType.POLICY]
        + by_type[EntityType.CONTRACT]
        + by_type[EntityType.COMPLIANCE_REQUIREMENT]
    )
    # preferential attachment: popular providers get more dependents
    popularity: list[str] = list(tech[: max(1, len(tech) // 50)])
    rels = [
        RelationType.DEPENDS_ON,
        RelationType.USES,
        RelationType.READS_FROM,
        RelationType.WRITES_TO,
        RelationType.INTEGRATES_WITH,
    ]
    for n in tech:
        add_edge(n, rnd.choice(teams), RelationType.OWNED_BY, None)
        for _ in range(max(1, round(rnd.expovariate(1 / avg_dependencies)))):
            prov = rnd.choice(popularity) if popularity and rnd.random() < 0.6 else rnd.choice(tech)
            add_edge(
                n,
                prov,
                rnd.choices(rels, [0.35, 0.25, 0.2, 0.12, 0.08])[0],
                rnd.choice([None, 0.3, 0.5, 0.7, 0.9, 1.0]),
            )
            popularity.append(prov)
    for p in by_type[EntityType.PROCESS] + by_type[EntityType.FINANCIAL_OPERATION]:
        add_edge(p, rnd.choice(teams), RelationType.OWNED_BY, None)
        for _ in range(rnd.randint(1, 4)):
            add_edge(
                p,
                rnd.choice(popularity if rnd.random() < 0.5 else tech),
                RelationType.DEPENDS_ON,
                rnd.choice([None, 0.6, 0.8, 1.0]),
            )
    for v in by_type[EntityType.VENDOR]:
        for _ in range(rnd.randint(1, 3)):
            add_edge(rnd.choice(tech), v, RelationType.DEPENDS_ON, rnd.choice([0.7, 1.0]))
    for g in gov:
        for _ in range(rnd.randint(2, 10)):
            target_pool = tech + by_type[EntityType.PROCESS]
            rel = (
                RelationType.GOVERNED_BY if g.startswith("policy") else RelationType.CONSTRAINED_BY
            )
            add_edge(rnd.choice(target_pool), g, rel, None)
    # de-duplicate parallel identical triples, as the store's unique constraint would
    seen: set[tuple[str, str, str]] = set()
    unique: list[EdgeRecord] = []
    for e in edges:
        k = (e.source, e.target, e.type.value)
        if k not in seen:
            seen.add(k)
            unique.append(e)
    return BaseGraph(ents, unique, version=1)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("entities", type=int)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args()
    g = generate(a.entities, a.seed)
    print(f"SYNTHETIC graph: {g.node_count()} entities, {g.edge_count()} relationships")
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(
            json.dumps(
                {
                    "_note": "SYNTHETIC performance-test graph",
                    "entities": [
                        {"id": n, "name": g.node(n).name, "type": g.node(n).type.value}
                        for n in g.node_ids()
                    ],
                    "relationships": [
                        {
                            "id": e.id,
                            "source": e.source,
                            "target": e.target,
                            "type": e.type.value,
                            "strength": e.strength,
                        }
                        for e in g.edges()
                    ],
                }
            )
        )


if __name__ == "__main__":
    main()
