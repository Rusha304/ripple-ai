"""SQLite repositories for everything except the versioned graph.

Each repository is a thin, parameterised-query layer with no business logic.
The protocols in :mod:`ripple.persistence.interfaces` describe them so another
database can be substituted without touching services.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Engine, func, insert, select, text, update

from ripple.persistence.db import Clock, read_tx, utc_now, write_tx
from ripple.persistence.graph_store import ConcurrencyError, NotFoundError
from ripple.persistence.schema import (
    assessment_reviews,
    assessments,
    audit_log,
    change_requests,
    config_snapshots,
    document_versions,
    documents,
    ingestion_jobs,
    llm_cache,
    metrics,
    passages,
    review_items,
    sessions,
    simulations,
    users,
)


@dataclass(frozen=True, slots=True)
class PassageInput:
    idx: int
    char_start: int
    char_end: int
    section: str
    text: str
    sha256: str


class DocumentRepository:
    def __init__(self, engine: Engine, clock: Clock = utc_now) -> None:
        self.engine = engine
        self.clock = clock

    def find_version_by_hash(self, sha: str) -> dict[str, Any] | None:
        with read_tx(self.engine) as conn:
            row = (
                conn.execute(
                    select(document_versions, documents.c.filename)
                    .join(documents, documents.c.id == document_versions.c.document_id)
                    .where(document_versions.c.sha256 == sha)
                    .order_by(document_versions.c.id)
                )
                .mappings()
                .first()
            )
            return dict(row) if row else None

    def get_by_filename(self, filename: str) -> dict[str, Any] | None:
        with read_tx(self.engine) as conn:
            row = (
                conn.execute(select(documents).where(documents.c.filename == filename))
                .mappings()
                .first()
            )
            return dict(row) if row else None

    def create_version(
        self,
        *,
        document_id: str,
        filename: str,
        title: str,
        sha256: str,
        size: int,
        media_type: str,
        uploaded_by: str,
        synthetic: bool = False,
    ) -> dict[str, Any]:
        now = self.clock()
        with write_tx(self.engine) as conn:
            doc = (
                conn.execute(select(documents).where(documents.c.id == document_id))
                .mappings()
                .first()
            )
            if doc is None:
                conn.execute(
                    insert(documents).values(
                        id=document_id,
                        filename=filename,
                        title=title,
                        created_at=now,
                        current_version_id=None,
                        synthetic=synthetic,
                    )
                )
            n = conn.execute(
                select(func.coalesce(func.max(document_versions.c.version_no), 0)).where(
                    document_versions.c.document_id == document_id
                )
            ).scalar_one()
            res = conn.execute(
                insert(document_versions).values(
                    document_id=document_id,
                    version_no=int(n) + 1,
                    sha256=sha256,
                    size_bytes=size,
                    media_type=media_type,
                    status="pending",
                    text="",
                    uploaded_at=now,
                    uploaded_by=uploaded_by,
                    stats={},
                    security_flags=[],
                )
            )
            vid = int(res.inserted_primary_key[0])  # type: ignore[index]
            row = (
                conn.execute(select(document_versions).where(document_versions.c.id == vid))
                .mappings()
                .one()
            )
            return dict(row)

    def store_text_and_passages(
        self,
        version_id: int,
        text_value: str,
        items: Sequence[PassageInput],
        security_flags: Sequence[dict[str, Any]],
    ) -> list[str]:
        """Persist normalised text and passages with their FTS entries (one transaction)."""
        ids = [f"p{version_id}-{p.idx:04d}" for p in items]
        with write_tx(self.engine) as conn:
            conn.execute(
                update(document_versions)
                .where(document_versions.c.id == version_id)
                .values(text=text_value, security_flags=list(security_flags))
            )
            existing = set(
                conn.execute(
                    select(passages.c.id).where(passages.c.document_version_id == version_id)
                ).scalars()
            )
            new = [(pid, p) for pid, p in zip(ids, items, strict=True) if pid not in existing]
            if new:
                conn.execute(
                    insert(passages),
                    [
                        {
                            "id": pid,
                            "document_version_id": version_id,
                            "idx": p.idx,
                            "char_start": p.char_start,
                            "char_end": p.char_end,
                            "section": p.section,
                            "text": p.text,
                            "sha256": p.sha256,
                        }
                        for pid, p in new
                    ],
                )
                conn.execute(
                    text(
                        "INSERT INTO passages_fts (passage_id, document_version_id, text) "
                        "VALUES (:pid, :dv, :t)"
                    ),
                    [{"pid": pid, "dv": version_id, "t": p.text} for pid, p in new],
                )
        return ids

    def set_status(self, version_id: int, status: str, stats: dict[str, Any] | None = None) -> None:
        with write_tx(self.engine) as conn:
            values: dict[str, Any] = {"status": status}
            if stats is not None:
                values["stats"] = stats
            conn.execute(
                update(document_versions)
                .where(document_versions.c.id == version_id)
                .values(**values)
            )

    def make_current(self, document_id: str, version_id: int) -> int | None:
        """Point the document at a version; returns the previous current version id."""
        with write_tx(self.engine) as conn:
            prev = conn.execute(
                select(documents.c.current_version_id).where(documents.c.id == document_id)
            ).scalar()
            conn.execute(
                update(documents)
                .where(documents.c.id == document_id)
                .values(current_version_id=version_id)
            )
            if prev is not None and prev != version_id:
                conn.execute(
                    update(document_versions)
                    .where(document_versions.c.id == prev)
                    .values(status="superseded")
                )
            return int(prev) if prev is not None else None

    def version(self, version_id: int) -> dict[str, Any]:
        with read_tx(self.engine) as conn:
            row = (
                conn.execute(
                    select(
                        document_versions,
                        documents.c.filename,
                        documents.c.title,
                        documents.c.synthetic,
                    )
                    .join(documents, documents.c.id == document_versions.c.document_id)
                    .where(document_versions.c.id == version_id)
                )
                .mappings()
                .first()
            )
            if row is None:
                raise NotFoundError(f"document version {version_id} not found")
            return dict(row)

    def passages_for_version(self, version_id: int) -> list[dict[str, Any]]:
        with read_tx(self.engine) as conn:
            return [
                dict(r)
                for r in conn.execute(
                    select(passages)
                    .where(passages.c.document_version_id == version_id)
                    .order_by(passages.c.idx)
                ).mappings()
            ]

    def passage(self, passage_id: str) -> dict[str, Any] | None:
        with read_tx(self.engine) as conn:
            row = (
                conn.execute(
                    select(
                        passages,
                        document_versions.c.document_id,
                        documents.c.title,
                        documents.c.current_version_id,
                    )
                    .join(
                        document_versions, document_versions.c.id == passages.c.document_version_id
                    )
                    .join(documents, documents.c.id == document_versions.c.document_id)
                    .where(passages.c.id == passage_id)
                )
                .mappings()
                .first()
            )
            return dict(row) if row else None

    def passage_hashes(self, document_id: str) -> dict[str, str]:
        """Passage hash -> passage id over all earlier versions of a document."""
        with read_tx(self.engine) as conn:
            rows = conn.execute(
                select(passages.c.sha256, passages.c.id)
                .join(document_versions, document_versions.c.id == passages.c.document_version_id)
                .where(document_versions.c.document_id == document_id)
                .order_by(passages.c.id)
            ).all()
            return {r.sha256: r.id for r in rows}

    def list_documents(self) -> list[dict[str, Any]]:
        with read_tx(self.engine) as conn:
            q = (
                select(
                    documents,
                    document_versions.c.version_no,
                    document_versions.c.status,
                    document_versions.c.sha256,
                    document_versions.c.size_bytes,
                    document_versions.c.media_type,
                    document_versions.c.uploaded_at,
                    document_versions.c.stats,
                    document_versions.c.security_flags,
                )
                .join(
                    document_versions,
                    document_versions.c.id == documents.c.current_version_id,
                    isouter=True,
                )
                .order_by(documents.c.filename)
            )
            return [dict(r) for r in conn.execute(q).mappings()]

    def versions_of(self, document_id: str) -> list[dict[str, Any]]:
        with read_tx(self.engine) as conn:
            return [
                dict(r)
                for r in conn.execute(
                    select(
                        document_versions.c.id,
                        document_versions.c.version_no,
                        document_versions.c.sha256,
                        document_versions.c.status,
                        document_versions.c.uploaded_at,
                        document_versions.c.uploaded_by,
                        document_versions.c.stats,
                        document_versions.c.size_bytes,
                    )
                    .where(document_versions.c.document_id == document_id)
                    .order_by(document_versions.c.version_no)
                ).mappings()
            ]

    def search(
        self, query: str, limit: int = 20, current_only: bool = True
    ) -> list[dict[str, Any]]:
        """BM25-ranked passages for a free-text query, safe against FTS syntax injection."""
        terms = re.findall(r"[A-Za-z0-9]{2,}", query)[:24]
        if not terms:
            return []
        match = " OR ".join(f'"{t}"' for t in terms)
        sql = (
            "SELECT f.passage_id AS passage_id, bm25(passages_fts) AS rank, p.text AS text, "
            "p.document_version_id AS document_version_id, p.char_start AS char_start, "
            "p.char_end AS char_end, d.id AS document_id, d.title AS title "
            "FROM passages_fts f JOIN passages p ON p.id = f.passage_id "
            "JOIN document_versions dv ON dv.id = p.document_version_id "
            "JOIN documents d ON d.id = dv.document_id "
            "WHERE passages_fts MATCH :m "
            + ("AND d.current_version_id = dv.id " if current_only else "")
            + "ORDER BY rank, f.passage_id LIMIT :lim"
        )
        with read_tx(self.engine) as conn:
            return [dict(r) for r in conn.execute(text(sql), {"m": match, "lim": limit}).mappings()]

    def stats(self) -> dict[str, int]:
        with read_tx(self.engine) as conn:
            rows = conn.execute(
                select(document_versions.c.status, func.count()).group_by(
                    document_versions.c.status
                )
            ).all()
            out = {r[0]: int(r[1]) for r in rows}
            out["documents"] = int(
                conn.execute(select(func.count()).select_from(documents)).scalar_one()
            )
            out["passages"] = int(
                conn.execute(select(func.count()).select_from(passages)).scalar_one()
            )
            return out


class ReviewRepository:
    def __init__(self, engine: Engine, clock: Clock = utc_now) -> None:
        self.engine = engine
        self.clock = clock

    def open_item(
        self,
        *,
        kind: str,
        title: str,
        payload: dict[str, Any],
        dedupe_key: str,
        document_version_id: int | None,
    ) -> int | None:
        """Create an open review item unless an identical one is already open."""
        with write_tx(self.engine) as conn:
            exists = conn.execute(
                select(review_items.c.id).where(
                    review_items.c.dedupe_key == dedupe_key, review_items.c.status == "open"
                )
            ).first()
            if exists:
                return None
            res = conn.execute(
                insert(review_items).values(
                    kind=kind,
                    status="open",
                    title=title[:300],
                    payload=payload,
                    document_version_id=document_version_id,
                    dedupe_key=dedupe_key,
                    created_at=self.clock(),
                )
            )
            return int(res.inserted_primary_key[0])  # type: ignore[index]

    def list_all(
        self, status: str | None = "open", kind: str | None = None, limit: int = 200
    ) -> list[dict[str, Any]]:
        with read_tx(self.engine) as conn:
            q = select(review_items).order_by(review_items.c.id.desc()).limit(limit)
            if status:
                q = q.where(review_items.c.status == status)
            if kind:
                q = q.where(review_items.c.kind == kind)
            return [dict(r) for r in conn.execute(q).mappings()]

    def get(self, item_id: int) -> dict[str, Any]:
        with read_tx(self.engine) as conn:
            row = (
                conn.execute(select(review_items).where(review_items.c.id == item_id))
                .mappings()
                .first()
            )
            if row is None:
                raise NotFoundError(f"review item {item_id} not found")
            return dict(row)

    def resolve(self, item_id: int, status: str, actor: str, resolution: dict[str, Any]) -> None:
        with write_tx(self.engine) as conn:
            res = conn.execute(
                update(review_items)
                .where(review_items.c.id == item_id, review_items.c.status == "open")
                .values(
                    status=status,
                    resolved_at=self.clock(),
                    resolved_by=actor,
                    resolution=resolution,
                )
            )
            if not res.rowcount:
                raise ConcurrencyError(f"review item {item_id} is no longer open")

    def counts(self) -> dict[str, int]:
        with read_tx(self.engine) as conn:
            rows = conn.execute(
                select(review_items.c.kind, func.count())
                .where(review_items.c.status == "open")
                .group_by(review_items.c.kind)
            ).all()
            return {r[0]: int(r[1]) for r in rows}


class JobRepository:
    def __init__(self, engine: Engine, clock: Clock = utc_now) -> None:
        self.engine = engine
        self.clock = clock

    def create(self, document_version_id: int) -> int:
        with write_tx(self.engine) as conn:
            res = conn.execute(
                insert(ingestion_jobs).values(
                    document_version_id=document_version_id,
                    status="queued",
                    stage="queued",
                    created_at=self.clock(),
                    stats={},
                )
            )
            return int(res.inserted_primary_key[0])  # type: ignore[index]

    def update(self, job_id: int, **values: Any) -> None:
        with write_tx(self.engine) as conn:
            conn.execute(
                update(ingestion_jobs).where(ingestion_jobs.c.id == job_id).values(**values)
            )

    def get(self, job_id: int) -> dict[str, Any]:
        with read_tx(self.engine) as conn:
            row = (
                conn.execute(select(ingestion_jobs).where(ingestion_jobs.c.id == job_id))
                .mappings()
                .first()
            )
            if row is None:
                raise NotFoundError(f"job {job_id} not found")
            return dict(row)

    def list_all(self, limit: int = 100) -> list[dict[str, Any]]:
        with read_tx(self.engine) as conn:
            return [
                dict(r)
                for r in conn.execute(
                    select(ingestion_jobs, documents.c.filename)
                    .join(
                        document_versions,
                        document_versions.c.id == ingestion_jobs.c.document_version_id,
                    )
                    .join(documents, documents.c.id == document_versions.c.document_id)
                    .order_by(ingestion_jobs.c.id.desc())
                    .limit(limit)
                ).mappings()
            ]

    def mark_interrupted(self) -> list[int]:
        """Jobs left running by a crash are marked interrupted so they can be re-run."""
        with write_tx(self.engine) as conn:
            ids = list(
                conn.execute(
                    select(ingestion_jobs.c.id).where(
                        ingestion_jobs.c.status.in_(["queued", "running"])
                    )
                ).scalars()
            )
            if ids:
                conn.execute(
                    update(ingestion_jobs)
                    .where(ingestion_jobs.c.id.in_(ids))
                    .values(
                        status="interrupted",
                        finished_at=self.clock(),
                        error="process stopped before the job finished",
                    )
                )
            return ids


class AssessmentRepository:
    def __init__(self, engine: Engine, clock: Clock = utc_now) -> None:
        self.engine = engine
        self.clock = clock

    def create_change_request(
        self,
        *,
        title: str,
        description: str,
        spec: dict[str, Any],
        constraints: dict[str, Any],
        actor: str,
    ) -> int:
        with write_tx(self.engine) as conn:
            res = conn.execute(
                insert(change_requests).values(
                    title=title,
                    description=description,
                    spec=spec,
                    constraints=constraints,
                    created_by=actor,
                    created_at=self.clock(),
                )
            )
            return int(res.inserted_primary_key[0])  # type: ignore[index]

    def change_request(self, cr_id: int) -> dict[str, Any]:
        with read_tx(self.engine) as conn:
            row = (
                conn.execute(select(change_requests).where(change_requests.c.id == cr_id))
                .mappings()
                .first()
            )
            if row is None:
                raise NotFoundError(f"change request {cr_id} not found")
            return dict(row)

    def put_config_snapshot(self, h: str, content: dict[str, Any]) -> None:
        with write_tx(self.engine) as conn:
            if not conn.execute(
                select(config_snapshots.c.hash).where(config_snapshots.c.hash == h)
            ).first():
                conn.execute(
                    insert(config_snapshots).values(
                        hash=h, content=content, created_at=self.clock()
                    )
                )

    def config_snapshot(self, h: str) -> dict[str, Any] | None:
        with read_tx(self.engine) as conn:
            row = conn.execute(
                select(config_snapshots.c.content).where(config_snapshots.c.hash == h)
            ).first()
            return dict(row[0]) if row else None

    def find_cached(
        self, request_hash: str, graph_version: int, config_hash: str, engine_version: str
    ) -> dict[str, Any] | None:
        with read_tx(self.engine) as conn:
            row = (
                conn.execute(
                    select(assessments).where(
                        assessments.c.request_hash == request_hash,
                        assessments.c.graph_version == graph_version,
                        assessments.c.config_hash == config_hash,
                        assessments.c.engine_version == engine_version,
                    )
                )
                .mappings()
                .first()
            )
            return dict(row) if row else None

    def insert(self, **values: Any) -> int:
        with write_tx(self.engine) as conn:
            res = conn.execute(
                insert(assessments).values(created_at=self.clock(), row_version=1, **values)
            )
            return int(res.inserted_primary_key[0])  # type: ignore[index]

    def get(self, assessment_id: int) -> dict[str, Any]:
        with read_tx(self.engine) as conn:
            row = (
                conn.execute(
                    select(
                        assessments,
                        change_requests.c.title,
                        change_requests.c.description,
                        change_requests.c.spec,
                        change_requests.c.constraints,
                    )
                    .join(change_requests, change_requests.c.id == assessments.c.change_request_id)
                    .where(assessments.c.id == assessment_id)
                )
                .mappings()
                .first()
            )
            if row is None:
                raise NotFoundError(f"assessment {assessment_id} not found")
            return dict(row)

    def list_all(self, limit: int = 100) -> list[dict[str, Any]]:
        with read_tx(self.engine) as conn:
            return [
                dict(r)
                for r in conn.execute(
                    select(
                        assessments.c.id,
                        assessments.c.change_request_id,
                        assessments.c.graph_version,
                        assessments.c.status,
                        assessments.c.risk_score,
                        assessments.c.risk_band,
                        assessments.c.created_by,
                        assessments.c.created_at,
                        assessments.c.result_hash,
                        assessments.c.engine_version,
                        change_requests.c.title,
                        change_requests.c.spec,
                    )
                    .join(change_requests, change_requests.c.id == assessments.c.change_request_id)
                    .order_by(assessments.c.id.desc())
                    .limit(limit)
                ).mappings()
            ]

    def set_ai(self, assessment_id: int, ai: dict[str, Any]) -> None:
        with write_tx(self.engine) as conn:
            conn.execute(update(assessments).where(assessments.c.id == assessment_id).values(ai=ai))

    def set_trace(self, assessment_id: int, trace: dict[str, Any]) -> None:
        with write_tx(self.engine) as conn:
            conn.execute(
                update(assessments).where(assessments.c.id == assessment_id).values(trace=trace)
            )

    def record_review(
        self,
        assessment_id: int,
        actor: str,
        decision: str,
        comment: str,
        expected_row_version: int | None,
    ) -> dict[str, Any]:
        new_status = {"approve": "approved", "reject": "rejected"}.get(decision)
        with write_tx(self.engine) as conn:
            row = conn.execute(
                select(assessments.c.status, assessments.c.row_version).where(
                    assessments.c.id == assessment_id
                )
            ).first()
            if row is None:
                raise NotFoundError(f"assessment {assessment_id} not found")
            if expected_row_version is not None and row.row_version != expected_row_version:
                raise ConcurrencyError(
                    "the assessment changed since you loaded it; reload and retry"
                )
            conn.execute(
                insert(assessment_reviews).values(
                    assessment_id=assessment_id,
                    actor=actor,
                    decision=decision,
                    comment=comment,
                    created_at=self.clock(),
                )
            )
            if new_status:
                conn.execute(
                    update(assessments)
                    .where(assessments.c.id == assessment_id)
                    .values(status=new_status, row_version=row.row_version + 1)
                )
            return {
                "status": new_status or row.status,
                "row_version": row.row_version + (1 if new_status else 0),
            }

    def reviews(self, assessment_id: int) -> list[dict[str, Any]]:
        with read_tx(self.engine) as conn:
            return [
                dict(r)
                for r in conn.execute(
                    select(assessment_reviews)
                    .where(assessment_reviews.c.assessment_id == assessment_id)
                    .order_by(assessment_reviews.c.id)
                ).mappings()
            ]


class SimulationRepository:
    def __init__(self, engine: Engine, clock: Clock = utc_now) -> None:
        self.engine = engine
        self.clock = clock

    def insert(self, **values: Any) -> int:
        now = self.clock()
        with write_tx(self.engine) as conn:
            res = conn.execute(
                insert(simulations).values(created_at=now, updated_at=now, row_version=1, **values)
            )
            return int(res.inserted_primary_key[0])  # type: ignore[index]

    def update(self, sim_id: int, expected_row_version: int, **values: Any) -> int:
        with write_tx(self.engine) as conn:
            res = conn.execute(
                update(simulations)
                .where(
                    simulations.c.id == sim_id, simulations.c.row_version == expected_row_version
                )
                .values(updated_at=self.clock(), row_version=expected_row_version + 1, **values)
            )
            if not res.rowcount:
                raise ConcurrencyError(
                    "the simulation changed since you loaded it; reload and retry"
                )
            return expected_row_version + 1

    def get(self, sim_id: int) -> dict[str, Any]:
        with read_tx(self.engine) as conn:
            row = (
                conn.execute(select(simulations).where(simulations.c.id == sim_id))
                .mappings()
                .first()
            )
            if row is None:
                raise NotFoundError(f"simulation {sim_id} not found")
            return dict(row)

    def list_all(self, limit: int = 100) -> list[dict[str, Any]]:
        with read_tx(self.engine) as conn:
            return [
                dict(r)
                for r in conn.execute(
                    select(
                        simulations.c.id,
                        simulations.c.title,
                        simulations.c.base_version,
                        simulations.c.created_by,
                        simulations.c.created_at,
                        simulations.c.updated_at,
                        simulations.c.result_hash,
                    )
                    .order_by(simulations.c.id.desc())
                    .limit(limit)
                ).mappings()
            ]


class AuditRepository:
    def __init__(self, engine: Engine, clock: Clock = utc_now) -> None:
        self.engine = engine
        self.clock = clock

    def record(
        self,
        actor: str,
        action: str,
        object_type: str,
        object_id: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        with write_tx(self.engine) as conn:
            conn.execute(
                insert(audit_log).values(
                    at=self.clock(),
                    actor=actor,
                    action=action,
                    object_type=object_type,
                    object_id=str(object_id),
                    details=details or {},
                )
            )

    def list_all(
        self,
        *,
        object_type: str | None = None,
        object_id: str | None = None,
        actor: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        with read_tx(self.engine) as conn:
            q = select(audit_log).order_by(audit_log.c.id.desc()).limit(limit)
            if object_type:
                q = q.where(audit_log.c.object_type == object_type)
            if object_id:
                q = q.where(audit_log.c.object_id == object_id)
            if actor:
                q = q.where(audit_log.c.actor == actor)
            return [dict(r) for r in conn.execute(q).mappings()]


class UserRepository:
    def __init__(self, engine: Engine, clock: Clock = utc_now) -> None:
        self.engine = engine
        self.clock = clock

    def create(self, username: str, display_name: str, role: str, password_hash: str) -> int:
        with write_tx(self.engine) as conn:
            res = conn.execute(
                insert(users).values(
                    username=username,
                    display_name=display_name,
                    role=role,
                    password_hash=password_hash,
                    active=True,
                    created_at=self.clock(),
                )
            )
            return int(res.inserted_primary_key[0])  # type: ignore[index]

    def by_username(self, username: str) -> dict[str, Any] | None:
        with read_tx(self.engine) as conn:
            row = conn.execute(select(users).where(users.c.username == username)).mappings().first()
            return dict(row) if row else None

    def by_id(self, user_id: int) -> dict[str, Any] | None:
        with read_tx(self.engine) as conn:
            row = conn.execute(select(users).where(users.c.id == user_id)).mappings().first()
            return dict(row) if row else None

    def list_all(self) -> list[dict[str, Any]]:
        with read_tx(self.engine) as conn:
            return [
                dict(r)
                for r in conn.execute(
                    select(
                        users.c.id,
                        users.c.username,
                        users.c.display_name,
                        users.c.role,
                        users.c.active,
                        users.c.created_at,
                    ).order_by(users.c.id)
                ).mappings()
            ]

    def count(self) -> int:
        with read_tx(self.engine) as conn:
            return int(conn.execute(select(func.count()).select_from(users)).scalar_one())

    def create_session(self, token_hash: str, user_id: int, expires_at: str) -> None:
        with write_tx(self.engine) as conn:
            conn.execute(
                insert(sessions).values(
                    token_hash=token_hash,
                    user_id=user_id,
                    created_at=self.clock(),
                    expires_at=expires_at,
                    revoked=False,
                )
            )

    def session(self, token_hash: str) -> dict[str, Any] | None:
        with read_tx(self.engine) as conn:
            row = (
                conn.execute(select(sessions).where(sessions.c.token_hash == token_hash))
                .mappings()
                .first()
            )
            return dict(row) if row else None

    def revoke_session(self, token_hash: str) -> None:
        with write_tx(self.engine) as conn:
            conn.execute(
                update(sessions).where(sessions.c.token_hash == token_hash).values(revoked=True)
            )


class MetricsRepository:
    def __init__(self, engine: Engine, clock: Clock = utc_now) -> None:
        self.engine = engine
        self.clock = clock

    def record_many(self, rows: Sequence[dict[str, Any]]) -> None:
        if not rows:
            return
        now = self.clock()
        with write_tx(self.engine) as conn:
            conn.execute(
                insert(metrics),
                [
                    {
                        "at": r.get("at", now),
                        "kind": r["kind"],
                        "name": r["name"],
                        "duration_ms": r.get("duration_ms"),
                        "value": r.get("value"),
                        "tags": r.get("tags", {}),
                    }
                    for r in rows
                ],
            )

    def query(self, kind: str, since: str | None = None, limit: int = 5000) -> list[dict[str, Any]]:
        with read_tx(self.engine) as conn:
            q = (
                select(metrics)
                .where(metrics.c.kind == kind)
                .order_by(metrics.c.id.desc())
                .limit(limit)
            )
            if since:
                q = q.where(metrics.c.at >= since)
            return [dict(r) for r in conn.execute(q).mappings()]

    def counts(self) -> dict[str, int]:
        with read_tx(self.engine) as conn:
            return {
                r[0]: int(r[1])
                for r in conn.execute(
                    select(metrics.c.kind, func.count()).group_by(metrics.c.kind)
                ).all()
            }


class LLMCacheRepository:
    def __init__(self, engine: Engine, clock: Clock = utc_now) -> None:
        self.engine = engine
        self.clock = clock

    def get(self, key: str) -> dict[str, Any] | None:
        with write_tx(self.engine) as conn:
            row = conn.execute(select(llm_cache).where(llm_cache.c.key == key)).mappings().first()
            if row is None:
                return None
            conn.execute(
                update(llm_cache).where(llm_cache.c.key == key).values(hits=llm_cache.c.hits + 1)
            )
            return dict(row)

    def put(
        self,
        key: str,
        task: str,
        model: str,
        response: dict[str, Any],
        prompt_tokens: int | None,
        completion_tokens: int | None,
        duration_ms: int | None,
    ) -> None:
        with write_tx(self.engine) as conn:
            if conn.execute(select(llm_cache.c.key).where(llm_cache.c.key == key)).first():
                return
            conn.execute(
                insert(llm_cache).values(
                    key=key,
                    task=task,
                    model=model,
                    response=response,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    duration_ms=duration_ms,
                    created_at=self.clock(),
                    hits=0,
                )
            )

    def stats(self) -> dict[str, int]:
        with read_tx(self.engine) as conn:
            row = conn.execute(
                select(func.count(), func.coalesce(func.sum(llm_cache.c.hits), 0))
            ).one()
            return {"entries": int(row[0]), "hits": int(row[1])}
