"""Incremental, idempotent document ingestion.

Pipeline per document version (each stage is recorded on the job row):

1. validate (size, type sniffing) and hash;
2. short-circuit: identical bytes already ingested under this name are
   *unchanged*; identical bytes under another name are a *duplicate* — neither
   is reprocessed;
3. parse into normalised text and passages (indexed for full-text search);
4. extract: structured records, deterministic prose rules, and optionally the
   AI extractor for passages the rules could not resolve (validated output);
5. resolve entities against the catalogue; anything ambiguous goes to review;
6. commit one change-set against the graph version the extraction used. If a
   concurrent commit touched the same entities, the extraction is redone (at
   most three attempts). The change-set also closes the previous version's
   evidence, so relationships only this document supported are retired while
   relationships other documents support stay;
7. open review items, make the version current, record metrics and audit.

Only the changed document is processed; the rest of the corpus is untouched.
LLM calls are memoised per passage content, so re-ingesting an edited document
only pays for passages whose text changed.
"""

from __future__ import annotations

import hashlib
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Protocol

from ripple.domain.model import EntityType, RelationType, VerificationStatus, entity_class
from ripple.graph.view import BaseGraph
from ripple.ingestion.extract import (
    Catalog,
    CatalogEntry,
    EntityAssertion,
    RelationCandidate,
    Resolution,
    extract_prose,
    extract_structured,
    norm_key,
    normalise_relation,
    resolve_name,
    scan_injection,
)
from ripple.ingestion.files import MEDIA_TYPES, DocKind, UploadRejected, validate_upload
from ripple.ingestion.parsers import Passage, parse, to_passages
from ripple.persistence.graph_store import (
    AddEvidence,
    ChangeSet,
    CloseDocumentEvidence,
    Mutation,
    PutEntity,
    PutRelationship,
    StaleBaseError,
    relationship_id,
    slugify,
)
from ripple.persistence.repositories import PassageInput
from ripple.services.container import Services

MAX_COMMIT_ATTEMPTS = 3
KIND_BY_MEDIA_TYPE: dict[str, DocKind] = {v: k for k, v in MEDIA_TYPES.items()}


class AIRelationExtractor(Protocol):
    def extract_relations(
        self, passages: Sequence[Passage], catalog: Catalog, passage_ids: Sequence[str]
    ) -> tuple[list[RelationCandidate], dict[str, Any]]: ...


@dataclass(frozen=True, slots=True)
class IngestOutcome:
    status: str  # queued | processed | unchanged | duplicate | failed
    document_id: str
    version_id: int | None
    job_id: int | None
    message: str
    duplicate_of: str | None = None


@dataclass(slots=True)
class _Plan:
    ops: list[Mutation] = field(default_factory=list)
    reviews: list[dict[str, Any]] = field(default_factory=list)
    stats: dict[str, int] = field(default_factory=dict)

    def bump(self, key: str, n: int = 1) -> None:
        self.stats[key] = self.stats.get(key, 0) + n


def document_id_for(filename: str) -> str:
    return "doc-" + slugify(filename.rsplit(".", 1)[0] + "-" + filename.rsplit(".", 1)[-1])


def _review_key(*parts: Any) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:32]


class IngestionService:
    def __init__(self, svc: Services, ai_extractor: AIRelationExtractor | None = None) -> None:
        self.svc = svc
        self.ai_extractor = ai_extractor
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ingest")
        self._lock = threading.Lock()
        self._futures: dict[int, Future[None]] = {}

    # ----------------------------------------------------------------- submit
    def submit(
        self, filename: str, data: bytes, actor: str, *, synthetic: bool = False, wait: bool = False
    ) -> IngestOutcome:
        t0 = time.perf_counter()
        try:
            up = validate_upload(filename, data, self.svc.settings.max_upload_bytes)
        except UploadRejected as exc:
            self.svc.recorder.record("ingestion", "rejected", value=1, reason=str(exc)[:200])
            raise
        doc_id = document_id_for(up.filename)
        existing = self.svc.docs.find_version_by_hash(up.sha256)
        if existing is not None and existing["status"] != "failed":
            same_doc = existing["document_id"] == doc_id
            status = "unchanged" if same_doc else "duplicate"
            self.svc.recorder.record(
                "ingestion",
                f"skipped_{status}",
                value=1,
                duration_ms=(time.perf_counter() - t0) * 1000,
            )
            self.svc.audit.record(
                actor,
                f"document.{status}",
                "document",
                doc_id,
                {"sha256": up.sha256, "matches": existing["filename"]},
            )
            return IngestOutcome(
                status,
                existing["document_id"] if same_doc else doc_id,
                existing["id"],
                None,
                "Identical content is already ingested; nothing was reprocessed."
                if same_doc
                else f"Identical content was already ingested as {existing['filename']}.",
                duplicate_of=None if same_doc else existing["filename"],
            )
        self.svc.blobs.put(up.sha256, data)
        title = up.filename.rsplit(".", 1)[0].replace("_", " ").replace("-", " ").strip().title()
        dv = self.svc.docs.create_version(
            document_id=doc_id,
            filename=up.filename,
            title=title,
            sha256=up.sha256,
            size=up.size,
            media_type=up.media_type,
            uploaded_by=actor,
            synthetic=synthetic,
        )
        job_id = self.svc.jobs.create(dv["id"])
        self.svc.audit.record(
            actor,
            "document.uploaded",
            "document",
            doc_id,
            {"version": dv["version_no"], "sha256": up.sha256, "job": job_id},
        )
        if wait:
            self.run_job(job_id, actor)
            job = self.svc.jobs.get(job_id)
            return IngestOutcome(
                "processed" if job["status"] == "succeeded" else "failed",
                doc_id,
                dv["id"],
                job_id,
                job.get("error") or "processed",
            )
        with self._lock:
            self._futures[job_id] = self._pool.submit(self.run_job, job_id, actor)
        return IngestOutcome("queued", doc_id, dv["id"], job_id, "queued for processing")

    def rerun(self, job_id: int, actor: str, wait: bool = False) -> int:
        old = self.svc.jobs.get(job_id)
        if old["status"] in ("queued", "running"):
            raise UploadRejected("job is still active")
        new_id = self.svc.jobs.create(old["document_version_id"])
        self.svc.audit.record(actor, "ingestion.rerun", "job", str(job_id), {"new_job": new_id})
        if wait:
            self.run_job(new_id, actor)
        else:
            with self._lock:
                self._futures[new_id] = self._pool.submit(self.run_job, new_id, actor)
        return new_id

    def wait_idle(self, timeout: float = 600) -> None:
        with self._lock:
            futs = list(self._futures.values())
        for f in futs:
            f.result(timeout=timeout)

    def shutdown(self) -> None:
        self._pool.shutdown(wait=True)

    # -------------------------------------------------------------------- run
    def run_job(self, job_id: int, actor: str) -> None:
        svc = self.svc
        job = svc.jobs.get(job_id)
        dv = svc.docs.version(job["document_version_id"])
        timings: dict[str, int] = {}
        svc.jobs.update(job_id, status="running", stage="parse", started_at=svc.clock())
        svc.docs.set_status(dv["id"], "processing")
        try:
            t = time.perf_counter()
            kind = KIND_BY_MEDIA_TYPE[dv["media_type"]]
            data = svc.blobs.get(dv["sha256"])
            parsed = parse(kind, data, dv["title"])
            passages = to_passages(parsed)
            flags = scan_injection(passages)
            pids = svc.docs.store_text_and_passages(
                dv["id"],
                parsed.text,
                [
                    PassageInput(p.idx, p.char_start, p.char_end, p.section, p.text, p.sha256)
                    for p in passages
                ],
                flags,
            )
            timings["parse_ms"] = round((time.perf_counter() - t) * 1000)
            plan: _Plan | None = None
            version = None
            for attempt in range(1, MAX_COMMIT_ATTEMPTS + 1):
                svc.jobs.update(job_id, stage="extract")
                t = time.perf_counter()
                base = svc.graph.current_version()
                graph = svc.graph.load(base)
                plan = self._plan(dv, passages, pids, parsed.table, graph, flags)
                timings["extract_ms"] = round((time.perf_counter() - t) * 1000)
                svc.jobs.update(job_id, stage="commit", base_version=base)
                t = time.perf_counter()
                try:
                    res = svc.graph.commit(
                        ChangeSet(
                            base,
                            actor,
                            "ingestion",
                            f"ingest {dv['filename']} v{dv['version_no']}",
                            tuple(plan.ops),
                        )
                    )
                except StaleBaseError:
                    plan.bump("stale_retries")
                    if attempt == MAX_COMMIT_ATTEMPTS:
                        raise
                    continue
                timings["commit_ms"] = round((time.perf_counter() - t) * 1000)
                version = res.version
                plan.stats.update({f"graph_{k}": v for k, v in res.summary.items()})
                plan.stats["graph_noop"] = int(res.noop)
                break
            assert plan is not None
            svc.jobs.update(job_id, stage="review")
            opened = 0
            for r in plan.reviews:
                if svc.reviews.open_item(**r) is not None:
                    opened += 1
            plan.stats["reviews_opened"] = opened
            svc.docs.make_current(dv["document_id"], dv["id"])
            stats = {
                **plan.stats,
                **timings,
                "passages": len(passages),
                "security_flags": len(flags),
            }
            svc.docs.set_status(dv["id"], "processed", stats)
            svc.jobs.update(
                job_id,
                status="succeeded",
                stage="done",
                finished_at=svc.clock(),
                stats=stats,
                committed_version=version,
            )
            total = sum(v for k, v in timings.items())
            svc.recorder.record(
                "ingestion",
                "document_processed",
                duration_ms=total,
                value=1,
                passages=len(passages),
                media_type=dv["media_type"],
            )
            svc.audit.record(
                actor,
                "document.processed",
                "document",
                dv["document_id"],
                {"version": dv["version_no"], "graph_version": version, "stats": stats},
            )
        except Exception as exc:
            svc.docs.set_status(dv["id"], "failed")
            svc.jobs.update(
                job_id,
                status="failed",
                finished_at=svc.clock(),
                error=f"{type(exc).__name__}: {exc}"[:2000],
            )
            svc.recorder.record("ingestion", "document_failed", value=1)
            svc.audit.record(
                actor, "document.failed", "document", dv["document_id"], {"error": str(exc)[:500]}
            )

    # ------------------------------------------------------------------- plan
    def _catalog(
        self, graph: BaseGraph, extra: Sequence[tuple[str, str, EntityType, tuple[str, ...]]]
    ) -> Catalog:
        aliases = self.svc.graph.aliases()
        entries = [
            CatalogEntry(n, graph.node(n).name, graph.node(n).type, tuple(aliases.get(n, [])[1:]))
            for n in graph.node_ids()
        ]
        known = {e.id for e in entries}
        entries += [CatalogEntry(i, nm, t, al) for i, nm, t, al in extra if i not in known]
        return Catalog(entries)

    def _rejected_triples(self) -> set[tuple[str, str, str]]:
        out: set[tuple[str, str, str]] = set()
        for item in self.svc.reviews.list_all(
            status="rejected", kind="inferred_relationship", limit=5000
        ):
            p = item["payload"]
            out.add((p.get("source", ""), p.get("relation", ""), p.get("target", "")))
        return out

    def _plan(
        self,
        dv: dict[str, Any],
        passages: list[Passage],
        pids: list[str],
        table: str | None,
        graph: BaseGraph,
        flags: list[dict[str, Any]],
    ) -> _Plan:
        plan = _Plan()
        vid = dv["id"]
        doc_id = dv["document_id"]
        pid = dict(zip([p.idx for p in passages], pids, strict=True))
        pby = {p.idx: p for p in passages}
        flagged = {f["passage_idx"] for f in flags}
        rejected = self._rejected_triples()

        def review(kind: str, title: str, payload: dict[str, Any], *key: Any) -> None:
            plan.reviews.append(
                {
                    "kind": kind,
                    "title": title,
                    "payload": payload,
                    "dedupe_key": _review_key(kind, *key),
                    "document_version_id": vid,
                }
            )

        for f in flags:
            review(
                "injection_suspected",
                f"Instruction-like text in {dv['filename']}",
                {**f, "passage_id": pid.get(f["passage_idx"]), "document": dv["filename"]},
                doc_id,
                f["passage_idx"],
                f["code"],
            )

        # 1. structured entities
        structured = extract_structured(passages) if table else extract_structured([])
        base_catalog = self._catalog(graph, [])
        used_ids = set(graph.node_ids())
        new_entities: list[tuple[str, str, EntityType, tuple[str, ...]]] = []
        entity_ids: dict[int, str] = {}
        for ea in structured.entities:
            res = resolve_name(ea.name, ea.type, base_catalog)
            if res.kind == "exact" and res.entity_id:
                eid = res.entity_id
                plan.ops.append(self._put_entity(eid, ea, merge=True))
                plan.bump("entities_matched")
            elif res.kind == "new":
                eid = slugify(ea.name)
                n = 2
                while eid in used_ids:
                    eid, n = f"{slugify(ea.name)}-{n}", n + 1
                used_ids.add(eid)
                new_entities.append((eid, ea.name, ea.type, ea.aliases))
                plan.ops.append(self._put_entity(eid, ea, merge=False))
                plan.bump("entities_new")
            else:
                self._review_entity(review, ea, res, pid.get(ea.passage_idx), dv["filename"])
                plan.bump("entities_for_review")
                continue
            entity_ids[ea.passage_idx] = eid
            p = pby[ea.passage_idx]
            plan.ops.append(
                AddEvidence(
                    "structured",
                    entity_id=eid,
                    document_version_id=vid,
                    passage_id=pid[p.idx],
                    char_start=p.char_start,
                    char_end=p.char_end,
                    quote=p.text[:500],
                )
            )
        catalog = self._catalog(graph, new_entities)

        # 2. relationships from structured sources (system of record => confirmed)
        live = {(e.source, e.target, e.type): e for e in graph.edges()}
        rel_assertions: list[tuple[str, str, RelationType, int, int | None, Any, str, str]] = []
        for ea in structured.entities:
            if ea.owner and ea.passage_idx in entity_ids:
                o = resolve_name(str(ea.owner), None, catalog)
                if o.kind == "exact" and o.entity_id:
                    rel_assertions.append(
                        (
                            entity_ids[ea.passage_idx],
                            o.entity_id,
                            RelationType.OWNED_BY,
                            ea.passage_idx,
                            None,
                            None,
                            "structured",
                            "owner column",
                        )
                    )
                else:
                    review(
                        "unresolved_reference",
                        f"Unknown owner '{ea.owner}' for {ea.name}",
                        {
                            "name": str(ea.owner),
                            "for": ea.name,
                            "candidates": list(o.candidates),
                            "passage_id": pid.get(ea.passage_idx),
                        },
                        "owner",
                        norm_key(str(ea.owner)),
                    )
        for ra in structured.relations:
            ends: list[str] = []
            for nm in (ra.source, ra.target):
                r = resolve_name(nm, None, catalog)
                if r.kind == "exact" and r.entity_id:
                    ends.append(r.entity_id)
                else:
                    review(
                        "unresolved_reference",
                        f"Unknown entity '{nm}' in {dv['filename']}",
                        {
                            "name": nm,
                            "candidates": list(r.candidates),
                            "passage_id": pid.get(ra.passage_idx),
                            "document": dv["filename"],
                        },
                        "ref",
                        norm_key(nm),
                    )
            if len(ends) != 2:
                plan.bump("relations_unresolved")
                continue
            rel = normalise_relation(ra.rel, catalog.type_of(ends[0]), catalog.type_of(ends[1]))
            if rel is None:
                review(
                    "invalid_record",
                    f"{ra.source} {ra.rel.value} {ra.target} does not fit the entity types",
                    {
                        "source": ends[0],
                        "target": ends[1],
                        "relation": ra.rel.value,
                        "passage_id": pid.get(ra.passage_idx),
                    },
                    "invalid",
                    ends[0],
                    ra.rel.value,
                    ends[1],
                )
                plan.bump("relations_invalid")
                continue
            rel_assertions.append(
                (
                    ends[0],
                    ends[1],
                    rel,
                    ra.passage_idx,
                    ra.strength,
                    ra.criticality,
                    "structured",
                    ra.description or "",
                )
            )
        for idx, msg in structured.issues:
            review(
                "invalid_record",
                f"Record skipped in {dv['filename']}: {msg}",
                {"message": msg, "passage_id": pid.get(idx), "document": dv["filename"]},
                doc_id,
                idx,
                msg,
            )
            plan.bump("records_invalid")

        for s, t, rel, idx, strength, crit, method, note in rel_assertions:
            existing = live.get((s, t, rel))
            keep_strength = strength
            if (
                existing is not None
                and strength is not None
                and existing.strength is not None
                and abs(existing.strength - strength) > 200_000
            ):
                keep_strength = None
                review(
                    "conflict",
                    f"Conflicting strength for {graph.node(s).name if graph.has_node(s) else s} "
                    f"{rel.value} {graph.node(t).name if graph.has_node(t) else t}",
                    {
                        "relationship_id": relationship_id(s, t, rel),
                        "source": s,
                        "target": t,
                        "relation": rel.value,
                        "recorded": existing.strength,
                        "asserted": strength,
                        "passage_id": pid.get(idx),
                        "document": dv["filename"],
                    },
                    "strength",
                    s,
                    t,
                    rel.value,
                    strength,
                )
                plan.bump("conflicts")
            plan.ops.append(
                PutRelationship(
                    s,
                    t,
                    rel,
                    strength=keep_strength,
                    criticality=crit,
                    status=VerificationStatus.CONFIRMED,
                    merge=True,
                    description=note or None,
                )
            )
            p = pby[idx]
            plan.ops.append(
                AddEvidence(
                    method,
                    relationship=(s, t, rel),
                    document_version_id=vid,
                    passage_id=pid[idx],
                    char_start=p.char_start,
                    char_end=p.char_end,
                    quote=p.text[:500],
                )
            )
            plan.bump("relations_structured")

        # 3. prose
        prose_passages = [p for p in passages if p.record is None]
        prose = extract_prose(prose_passages, catalog)
        candidates = list(prose.relations)
        ai_meta: dict[str, Any] = {}
        if self.ai_extractor is not None and prose.unresolved_passages:
            todo = [pby[i] for i in prose.unresolved_passages if i not in flagged]
            todo = todo[: self.svc.settings.max_ai_extraction_passages]
            if todo:
                ai_cands, ai_meta = self.ai_extractor.extract_relations(
                    todo, catalog, [pid[p.idx] for p in todo]
                )
                candidates += ai_cands
        plan.stats.update({f"ai_{k}": v for k, v in ai_meta.items() if isinstance(v, int)})
        structured_keys = {(s, t, rel) for s, t, rel, *_ in rel_assertions}
        for c in candidates:
            key = (c.source, c.target, c.rel)
            if (c.source, c.rel.value, c.target) in rejected:
                plan.bump("relations_previously_rejected")
                continue
            status = (
                VerificationStatus.INFERRED_AI
                if c.method == "ai"
                else VerificationStatus.INFERRED_RULE
            )
            if c.polarity == "refutes":
                if key in live or key in structured_keys:
                    plan.ops.append(
                        PutRelationship(
                            c.source,
                            c.target,
                            c.rel,
                            status=VerificationStatus.CONFLICTING,
                            merge=True,
                        )
                    )
                    plan.ops.append(
                        AddEvidence(
                            c.method,
                            relationship=key,
                            document_version_id=vid,
                            passage_id=pid[c.passage_idx],
                            char_start=c.char_start,
                            char_end=c.char_end,
                            quote=c.quote,
                            polarity="refutes",
                        )
                    )
                    review(
                        "conflict",
                        f"{dv['filename']} contradicts {catalog.entries[c.source].name} "
                        f"{c.rel.value} {catalog.entries[c.target].name}",
                        {
                            "relationship_id": relationship_id(*key),
                            "source": c.source,
                            "target": c.target,
                            "relation": c.rel.value,
                            "quote": c.quote,
                            "passage_id": pid[c.passage_idx],
                            "document": dv["filename"],
                        },
                        "refute",
                        *key,
                    )
                    plan.bump("conflicts")
                else:
                    plan.bump("negations_without_relationship")
                continue
            plan.ops.append(PutRelationship(c.source, c.target, c.rel, status=status, merge=True))
            plan.ops.append(
                AddEvidence(
                    c.method,
                    relationship=key,
                    document_version_id=vid,
                    passage_id=pid[c.passage_idx],
                    char_start=c.char_start,
                    char_end=c.char_end,
                    quote=c.quote,
                )
            )
            plan.bump("relations_ai" if c.method == "ai" else "relations_rule")
            existing = live.get(key)
            unconfirmed = existing is None or existing.status in (
                VerificationStatus.INFERRED_RULE,
                VerificationStatus.INFERRED_AI,
            )
            if unconfirmed and key not in structured_keys:
                review(
                    "inferred_relationship",
                    f"Confirm: {catalog.entries[c.source].name} {c.rel.value} {catalog.entries[c.target].name}",
                    {
                        "relationship_id": relationship_id(*key),
                        "source": c.source,
                        "target": c.target,
                        "relation": c.rel.value,
                        "quote": c.quote,
                        "method": c.method,
                        "passage_id": pid[c.passage_idx],
                        "document": dv["filename"],
                    },
                    "infer",
                    *key,
                )
        for u in prose.uncertain:
            review(
                "uncertain_statement",
                f"Unconfirmed claim in {dv['filename']}",
                {
                    "entities": list(u.entities),
                    "quote": u.quote,
                    "passage_id": pid[u.passage_idx],
                    "document": dv["filename"],
                },
                "uncertain",
                doc_id,
                u.quote,
            )
            plan.bump("uncertain_statements")
        for ne in prose.unknown_entities:
            review(
                "new_entity",
                f"Unknown entity mentioned: {ne.surface}",
                {
                    "name": ne.surface,
                    "guessed_type": ne.guessed_type.value,
                    "quote": ne.quote,
                    "passage_id": pid[ne.passage_idx],
                    "document": dv["filename"],
                },
                "new",
                norm_key(ne.surface),
            )
            plan.bump("unknown_entities")
        plan.stats["unresolved_passages"] = len(prose.unresolved_passages)

        # 4. evidence from earlier versions of this document no longer applies
        plan.ops.append(CloseDocumentEvidence(doc_id, keep_version_id=vid))
        return plan

    @staticmethod
    def _put_entity(eid: str, ea: EntityAssertion, merge: bool) -> PutEntity:
        return PutEntity(
            id=eid,
            name=ea.name,
            type=ea.type,
            criticality=ea.criticality,
            redundancy=ea.redundancy,
            description=ea.description,
            aliases=ea.aliases,
            attributes=dict(ea.attributes),
            merge=merge,
        )

    @staticmethod
    def _review_entity(
        review: Callable[..., None],
        ea: EntityAssertion,
        res: Resolution,
        passage_id: str | None,
        filename: str,
    ) -> None:
        if res.kind == "type_conflict":
            title = f"'{ea.name}' is recorded with a different type"
        else:
            title = f"'{ea.name}' may be an existing entity"
        review(
            "ambiguous_entity",
            title,
            {
                "name": ea.name,
                "type": ea.type.value,
                "criticality": ea.criticality.value if ea.criticality else None,
                "redundancy": ea.redundancy.value if ea.redundancy else None,
                "aliases": list(ea.aliases),
                "attributes": dict(ea.attributes),
                "candidates": [list(c) for c in res.candidates],
                "reason": res.kind,
                "passage_id": passage_id,
                "document": filename,
                "operational": entity_class(ea.type).value,
            },
            "entity",
            norm_key(ea.name),
            ea.type.value,
        )
