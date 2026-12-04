"""Deterministic conflicting-obligation detection.

For every policy, contract or requirement, obligations with a numeric period
(retention, deletion, notification) are extracted from the documents titled
after it. When two governing items impose the same kind of obligation on the
same entity with different periods, that is reported as a conflict with both
source quotes. No model is involved.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from ripple.domain.model import GOVERNANCE_TYPES, RelationType
from ripple.graph.view import GraphView
from ripple.ingestion.extract import extract_obligations, norm_key
from ripple.ingestion.parsers import Passage
from ripple.services.container import Services

_GOVERNING = (RelationType.GOVERNED_BY, RelationType.CONSTRAINED_BY)


def obligations_by_item(svc: Services, view: GraphView) -> dict[str, list[dict[str, Any]]]:
    titles = {
        norm_key(d["title"]): d for d in svc.docs.list_documents() if d.get("current_version_id")
    }
    out: dict[str, list[dict[str, Any]]] = {}
    for n in view.node_ids():
        ent = view.node(n)
        if ent.type not in GOVERNANCE_TYPES:
            continue
        doc = titles.get(norm_key(ent.name))
        if doc is None:
            continue
        rows = svc.docs.passages_for_version(doc["current_version_id"])
        passages = [
            Passage(r["idx"], r["char_start"], r["char_end"], r["section"], r["text"], r["sha256"])
            for r in rows
        ]
        ids = {r["idx"]: r["id"] for r in rows}
        out[n] = [
            {
                "metric": o.metric,
                "value": o.value,
                "unit": o.unit,
                "days": o.days,
                "quote": o.quote,
                "passage_id": ids.get(o.passage_idx),
                "document_id": doc["id"],
            }
            for o in extract_obligations(passages)
        ]
    return out


def obligation_conflicts(
    svc: Services, view: GraphView, scope: set[str] | None = None
) -> list[dict[str, Any]]:
    obligations = obligations_by_item(svc, view)
    governed: dict[str, set[str]] = defaultdict(set)
    for e in view.edges():
        if e.type in _GOVERNING and e.target in obligations:
            governed[e.source].add(e.target)
    conflicts: list[dict[str, Any]] = []
    for entity in sorted(governed):
        if scope is not None and entity not in scope:
            continue
        by_metric: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for item in sorted(governed[entity]):
            for ob in obligations[item]:
                by_metric[ob["metric"]].append(
                    {**ob, "governing_item": item, "governing_name": view.node(item).name}
                )
        for metric, obs in sorted(by_metric.items()):
            items = {o["governing_item"] for o in obs}
            periods = {o["days"] for o in obs}
            if len(items) >= 2 and len(periods) >= 2:
                conflicts.append(
                    {
                        "entity": entity,
                        "entity_name": view.node(entity).name,
                        "metric": metric,
                        "obligations": sorted(obs, key=lambda o: (o["governing_item"], o["days"])),
                        "explanation": f"{len(items)} governing items set different {metric} periods for "
                        f"{view.node(entity).name}: "
                        + "; ".join(
                            f"{o['governing_name']} {o['value']} {o['unit']}"
                            for o in sorted(obs, key=lambda o: o["governing_item"])
                        ),
                        "source": "deterministic",
                    }
                )
    return conflicts
