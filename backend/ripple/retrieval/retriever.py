"""Relevant-context retrieval for AI tasks.

Instead of sending documents wholesale, retrieval selects passages anchored to
the entities in scope:

1. evidence passages already linked to the governing items and changed
   entities (exact provenance, no search needed);
2. BM25 full-text matches (SQLite FTS5) on the names of those entities,
   current document versions only.

Passages flagged for instruction-like content are excluded from model
context. Output order is canonical (document, offset) so prompts are stable.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from ripple.ingestion.extract import norm_key
from ripple.services.container import Services


@dataclass(frozen=True, slots=True)
class RetrievedPassage:
    ref: str
    passage_id: str
    document_id: str
    title: str
    text: str
    char_start: int
    reason: str


def _flagged_passages(svc: Services, version_ids: Iterable[int]) -> set[str]:
    out: set[str] = set()
    for vid in set(version_ids):
        dv = svc.docs.version(vid)
        for f in dv.get("security_flags") or []:
            out.add(f"p{vid}-{int(f['passage_idx']):04d}")
    return out


def retrieve(
    svc: Services,
    entity_ids: Sequence[str],
    *,
    names: Sequence[str] = (),
    limit: int = 10,
    max_chars: int = 6000,
) -> list[RetrievedPassage]:
    found: dict[str, str] = {}
    graph = svc.graph.load()
    # 1. the governing item's own document (a policy PDF titled like the policy)
    wanted = {norm_key(n) for n in names}
    for doc in svc.docs.list_documents():
        if doc.get("current_version_id") and norm_key(doc["title"]) in wanted:
            for p in svc.docs.passages_for_version(doc["current_version_id"])[:8]:
                found.setdefault(p["id"], "source_document")
    # 2. prose evidence already linked to the entities' relationships
    for eid in sorted(set(entity_ids)):
        for rel in graph.in_edges(eid) if graph.has_node(eid) else ():
            for ev in svc.graph.evidence_for(relationship_id=rel.id):
                if ev.get("passage_id") and ev.get("method") != "structured":
                    found.setdefault(ev["passage_id"], "evidence")
    # 3. full-text matches on the names
    for n in sorted(set(names)):
        for hit in svc.docs.search(n, limit=4):
            found.setdefault(hit["passage_id"], "search")
    rows: list[tuple[dict[str, Any], str]] = []
    for pid, reason in found.items():
        row = svc.docs.passage(pid)
        if row is None or row["current_version_id"] != row["document_version_id"]:
            continue
        rows.append((row, reason))
    flagged = _flagged_passages(svc, [p["document_version_id"] for p, _ in rows])
    rows = [(p, r) for p, r in rows if p["id"] not in flagged]
    # source documents first, then linked evidence, then search hits; canonical order within each
    rank = {"source_document": 0, "evidence": 1, "search": 2}
    rows.sort(key=lambda x: (rank[x[1]], x[0]["document_id"], x[0]["char_start"]))
    out: list[RetrievedPassage] = []
    total = 0
    for p, reason in rows:
        if len(out) >= limit or total + len(p["text"]) > max_chars:
            break
        total += len(p["text"])
        out.append(
            RetrievedPassage(
                "", p["id"], p["document_id"], p["title"], p["text"], p["char_start"], reason
            )
        )
    out.sort(key=lambda r: (r.document_id, r.char_start))
    return [
        RetrievedPassage(
            f"P{i + 1}", r.passage_id, r.document_id, r.title, r.text, r.char_start, r.reason
        )
        for i, r in enumerate(out)
    ]
