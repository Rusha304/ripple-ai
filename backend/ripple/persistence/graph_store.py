"""Versioned graph storage.

Every mutation is a :class:`ChangeSet` committed in one ``BEGIN IMMEDIATE``
transaction that bumps the global graph version exactly once. Change-sets
carry the version they were computed against; if any entity or relationship
they touch has been touched by a later commit, the change-set is rejected with
:class:`StaleBaseError` and the caller recomputes. A change-set with no
effective change is rolled back and leaves the version unchanged, which makes
re-ingesting identical content idempotent.

Provenance: a relationship stays live while at least one live evidence row
supports it or a person confirmed it. Closing one document's evidence never
removes a relationship that another document still supports.
"""

from __future__ import annotations

import hashlib
import re
import threading
from collections import Counter, OrderedDict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Connection, Engine, and_, func, insert, or_, select, update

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
from ripple.persistence.db import Clock, read_tx, utc_now, write_tx
from ripple.persistence.schema import (
    document_versions,
    entities,
    entity_redirects,
    entity_versions,
    evidence,
    graph_versions,
    relationship_versions,
    relationships,
)


class StoreError(Exception):
    status_code = 400


class NotFoundError(StoreError):
    status_code = 404


class ConcurrencyError(StoreError):
    """The row changed since the caller read it (optimistic concurrency)."""

    status_code = 409


class StaleBaseError(StoreError):
    """A later commit touched something this change-set also touches."""

    status_code = 409

    def __init__(self, ids: Sequence[str]) -> None:
        super().__init__("graph changed since this change was prepared: " + ", ".join(ids[:10]))
        self.ids = list(ids)


class IntegrityError(StoreError):
    status_code = 422


# --------------------------------------------------------------------------
# change-set operations
# --------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class PutEntity:
    """Create or update an entity. ``merge`` keeps existing values for fields left as None."""

    id: str | None
    name: str
    type: EntityType
    criticality: Criticality | None = None
    redundancy: Redundancy | None = None
    description: str | None = None
    aliases: tuple[str, ...] = ()
    attributes: dict[str, Any] = field(default_factory=dict)
    expected_row_version: int | None = None
    merge: bool = False


@dataclass(frozen=True, slots=True)
class DeleteEntity:
    id: str
    expected_row_version: int | None = None


@dataclass(frozen=True, slots=True)
class PutRelationship:
    source: str
    target: str
    type: RelationType
    strength: int | None = None
    criticality: Criticality | None = None
    status: VerificationStatus = VerificationStatus.CONFIRMED
    manually_confirmed: bool = False
    description: str | None = None
    expected_row_version: int | None = None
    merge: bool = False
    clear_strength: bool = False


@dataclass(frozen=True, slots=True)
class DeleteRelationship:
    id: str
    expected_row_version: int | None = None


@dataclass(frozen=True, slots=True)
class AddEvidence:
    method: str
    relationship: tuple[str, str, RelationType] | None = None
    entity_id: str | None = None
    document_version_id: int | None = None
    passage_id: str | None = None
    char_start: int | None = None
    char_end: int | None = None
    quote: str = ""
    polarity: str = "supports"


@dataclass(frozen=True, slots=True)
class CloseDocumentEvidence:
    """Close live evidence from every version of a document except ``keep_version_id``."""

    document_id: str
    keep_version_id: int | None = None


@dataclass(frozen=True, slots=True)
class MergeEntities:
    survivor: str
    duplicate: str


Mutation = (
    PutEntity
    | DeleteEntity
    | PutRelationship
    | DeleteRelationship
    | AddEvidence
    | CloseDocumentEvidence
    | MergeEntities
)


@dataclass(frozen=True, slots=True)
class ChangeSet:
    base_version: int
    actor: str
    kind: str
    reason: str
    ops: tuple[Mutation, ...]


@dataclass(frozen=True, slots=True)
class CommitResult:
    version: int
    noop: bool
    entities: tuple[str, ...]
    relationships: tuple[str, ...]
    summary: dict[str, int]
    created_entities: dict[str, str]


class _NoChange(Exception):
    pass


_STATUS_RANK = {
    VerificationStatus.INFERRED_AI: 0,
    VerificationStatus.INFERRED_RULE: 1,
    VerificationStatus.CONFIRMED: 2,
}


def slugify(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return s[:60] or "entity"


def relationship_id(source: str, target: str, rel: RelationType) -> str:
    digest = hashlib.sha256(f"{source}|{target}|{rel.value}".encode()).hexdigest()[:12]
    return f"r-{digest}"


def _window(table: Any, v: int | None) -> Any:
    if v is None:
        return table.c.valid_to.is_(None)
    return and_(table.c.valid_from <= v, or_(table.c.valid_to.is_(None), table.c.valid_to > v))


@dataclass(slots=True)
class _Ctx:
    conn: Connection
    version: int
    actor: str
    now: str
    touched: set[str] = field(default_factory=set)
    entities: set[str] = field(default_factory=set)
    rels: set[str] = field(default_factory=set)
    check_retire: set[str] = field(default_factory=set)
    summary: Counter[str] = field(default_factory=Counter)
    created: dict[str, str] = field(default_factory=dict)


class GraphStore:
    def __init__(self, engine: Engine, clock: Clock = utc_now, cache_size: int = 4) -> None:
        self.engine = engine
        self.clock = clock
        self._cache: OrderedDict[int, BaseGraph] = OrderedDict()
        self._cache_size = cache_size
        self._lock = threading.Lock()
        self.cache_hits = 0
        self.cache_misses = 0

    # ------------------------------------------------------------------ reads
    def current_version(self, conn: Connection | None = None) -> int:
        if conn is None:
            with read_tx(self.engine) as c:
                return self.current_version(c)
        v = conn.execute(select(func.max(graph_versions.c.version))).scalar()
        return int(v or 0)

    def load(self, as_of: int | None = None) -> BaseGraph:
        """The graph at ``as_of`` (default: current), memoised per version."""
        with read_tx(self.engine) as conn:
            cur = self.current_version(conn)
            v = cur if as_of is None else as_of
            if v < 0 or v > cur:
                raise NotFoundError(f"graph version {v} does not exist (current is {cur})")
            with self._lock:
                g = self._cache.get(v)
                if g is not None:
                    self._cache.move_to_end(v)
                    self.cache_hits += 1
                    return g
            self.cache_misses += 1
            g = self._load(conn, None if v == cur else v, v)
        with self._lock:
            self._cache[v] = g
            self._cache.move_to_end(v)
            while len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)
        return g

    def _load(self, conn: Connection, as_of: int | None, version: int) -> BaseGraph:
        ev = entity_versions
        ents = [
            EntityRecord(
                id=r.entity_id,
                name=r.name,
                type=EntityType(r.type),
                criticality=Criticality(r.criticality) if r.criticality else None,
                redundancy=Redundancy(r.redundancy),
                attributes=r.attributes or {},
            )
            for r in conn.execute(
                select(
                    ev.c.entity_id,
                    ev.c.name,
                    ev.c.type,
                    ev.c.criticality,
                    ev.c.redundancy,
                    ev.c.attributes,
                )
                .where(_window(ev, as_of))
                .order_by(ev.c.entity_id)
            )
        ]
        counts: dict[str, int] = {
            row[0]: int(row[1])
            for row in conn.execute(
                select(evidence.c.relationship_id, func.count())
                .where(
                    evidence.c.relationship_id.is_not(None),
                    _window(evidence, as_of),
                    evidence.c.polarity == "supports",
                )
                .group_by(evidence.c.relationship_id)
            )
        }
        rv, r = relationship_versions, relationships
        edges = [
            EdgeRecord(
                id=row.id,
                source=row.source_id,
                target=row.target_id,
                type=RelationType(row.type),
                strength=row.strength,
                criticality=Criticality(row.criticality) if row.criticality else None,
                status=VerificationStatus(row.status),
                evidence_count=int(counts.get(row.id, 0)),
            )
            for row in conn.execute(
                select(
                    r.c.id,
                    r.c.source_id,
                    r.c.target_id,
                    r.c.type,
                    rv.c.strength,
                    rv.c.criticality,
                    rv.c.status,
                )
                .join(rv, rv.c.relationship_id == r.c.id)
                .where(_window(rv, as_of))
                .order_by(r.c.id)
            )
        ]
        return BaseGraph(ents, edges, version=version)

    def versions(self, limit: int = 100) -> list[dict[str, Any]]:
        with read_tx(self.engine) as conn:
            rows = conn.execute(
                select(graph_versions).order_by(graph_versions.c.version.desc()).limit(limit)
            ).mappings()
            return [dict(r) for r in rows]

    def resolve(self, entity_id: str) -> str:
        with read_tx(self.engine) as conn:
            seen = {entity_id}
            cur = entity_id
            while True:
                row = conn.execute(
                    select(entity_redirects.c.new_id).where(entity_redirects.c.old_id == cur)
                ).first()
                if row is None or row[0] in seen:
                    return cur
                cur = row[0]
                seen.add(cur)

    def entity_row(self, entity_id: str, conn: Connection | None = None) -> dict[str, Any]:
        if conn is None:
            with read_tx(self.engine) as c:
                return self.entity_row(entity_id, c)
        row = (
            conn.execute(
                select(entity_versions).where(
                    entity_versions.c.entity_id == entity_id, entity_versions.c.valid_to.is_(None)
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            raise NotFoundError(f"entity {entity_id} not found")
        return dict(row)

    def relationship_row(self, rel_id: str, conn: Connection | None = None) -> dict[str, Any]:
        if conn is None:
            with read_tx(self.engine) as c:
                return self.relationship_row(rel_id, c)
        row = (
            conn.execute(
                select(relationships, relationship_versions)
                .join(
                    relationship_versions,
                    relationship_versions.c.relationship_id == relationships.c.id,
                )
                .where(relationships.c.id == rel_id, relationship_versions.c.valid_to.is_(None))
            )
            .mappings()
            .first()
        )
        if row is None:
            raise NotFoundError(f"relationship {rel_id} not found")
        return dict(row)

    def entity_history(self, entity_id: str) -> list[dict[str, Any]]:
        with read_tx(self.engine) as conn:
            return [
                dict(r)
                for r in conn.execute(
                    select(entity_versions)
                    .where(entity_versions.c.entity_id == entity_id)
                    .order_by(entity_versions.c.valid_from)
                ).mappings()
            ]

    def relationship_history(self, rel_id: str) -> list[dict[str, Any]]:
        with read_tx(self.engine) as conn:
            return [
                dict(r)
                for r in conn.execute(
                    select(relationship_versions)
                    .where(relationship_versions.c.relationship_id == rel_id)
                    .order_by(relationship_versions.c.valid_from)
                ).mappings()
            ]

    def evidence_for(
        self,
        *,
        relationship_id: str | None = None,
        entity_id: str | None = None,
        include_closed: bool = False,
    ) -> list[dict[str, Any]]:
        with read_tx(self.engine) as conn:
            q = (
                select(evidence, document_versions.c.document_id, document_versions.c.version_no)
                .join(
                    document_versions,
                    document_versions.c.id == evidence.c.document_version_id,
                    isouter=True,
                )
                .order_by(evidence.c.id)
            )
            if relationship_id is not None:
                q = q.where(evidence.c.relationship_id == relationship_id)
            if entity_id is not None:
                q = q.where(evidence.c.entity_id == entity_id)
            if not include_closed:
                q = q.where(evidence.c.valid_to.is_(None))
            return [dict(r) for r in conn.execute(q).mappings()]

    def aliases(self) -> dict[str, list[str]]:
        """Current names and aliases per entity id (for entity resolution)."""
        with read_tx(self.engine) as conn:
            out: dict[str, list[str]] = {}
            for r in conn.execute(
                select(
                    entity_versions.c.entity_id, entity_versions.c.name, entity_versions.c.aliases
                )
                .where(entity_versions.c.valid_to.is_(None))
                .order_by(entity_versions.c.entity_id)
            ):
                out[r.entity_id] = [r.name, *(r.aliases or [])]
            return out

    # ----------------------------------------------------------------- writes
    def commit(self, cs: ChangeSet) -> CommitResult:
        try:
            with write_tx(self.engine) as conn:
                cur = self.current_version(conn)
                ctx = _Ctx(conn=conn, version=cur + 1, actor=cs.actor, now=self.clock())
                for op in cs.ops:
                    self._apply(ctx, op)
                self._retire_unsupported(ctx)
                if not ctx.touched:
                    raise _NoChange
                if cs.base_version < cur:
                    later: set[str] = set()
                    for (t,) in conn.execute(
                        select(graph_versions.c.touched).where(
                            graph_versions.c.version > cs.base_version
                        )
                    ):
                        later.update(t)
                    overlap = sorted(later & ctx.touched)
                    if overlap:
                        raise StaleBaseError(overlap)
                conn.execute(
                    insert(graph_versions).values(
                        version=ctx.version,
                        base_version=cs.base_version,
                        created_at=ctx.now,
                        actor=cs.actor,
                        kind=cs.kind,
                        reason=cs.reason[:2000],
                        touched=sorted(ctx.touched),
                        summary=dict(sorted(ctx.summary.items())),
                    )
                )
                return CommitResult(
                    version=ctx.version,
                    noop=False,
                    entities=tuple(sorted(ctx.entities)),
                    relationships=tuple(sorted(ctx.rels)),
                    summary=dict(ctx.summary),
                    created_entities=dict(ctx.created),
                )
        except _NoChange:
            return CommitResult(self.current_version(), True, (), (), {}, {})

    # -- helpers
    def _open_entity(self, ctx: _Ctx, eid: str) -> dict[str, Any] | None:
        row = (
            ctx.conn.execute(
                select(entity_versions).where(
                    entity_versions.c.entity_id == eid, entity_versions.c.valid_to.is_(None)
                )
            )
            .mappings()
            .first()
        )
        return dict(row) if row else None

    def _open_rel(self, ctx: _Ctx, rid: str) -> dict[str, Any] | None:
        row = (
            ctx.conn.execute(
                select(relationship_versions).where(
                    relationship_versions.c.relationship_id == rid,
                    relationship_versions.c.valid_to.is_(None),
                )
            )
            .mappings()
            .first()
        )
        return dict(row) if row else None

    def _close_entity_row(self, ctx: _Ctx, row: dict[str, Any]) -> None:
        if row["valid_from"] == ctx.version:  # created and changed in the same commit
            ctx.conn.execute(
                entity_versions.delete().where(entity_versions.c.row_id == row["row_id"])
            )
        else:
            ctx.conn.execute(
                update(entity_versions)
                .where(entity_versions.c.row_id == row["row_id"])
                .values(valid_to=ctx.version)
            )

    def _close_rel_row(self, ctx: _Ctx, row: dict[str, Any]) -> None:
        if row["valid_from"] == ctx.version:
            ctx.conn.execute(
                relationship_versions.delete().where(
                    relationship_versions.c.row_id == row["row_id"]
                )
            )
        else:
            ctx.conn.execute(
                update(relationship_versions)
                .where(relationship_versions.c.row_id == row["row_id"])
                .values(valid_to=ctx.version)
            )

    def _new_entity_id(self, ctx: _Ctx, name: str) -> str:
        base = slugify(name)
        cand, n = base, 2
        while ctx.conn.execute(select(entities.c.id).where(entities.c.id == cand)).first():
            cand = f"{base}-{n}"
            n += 1
        return cand

    def _apply(self, ctx: _Ctx, op: Mutation) -> None:
        if isinstance(op, PutEntity):
            self._put_entity(ctx, op)
        elif isinstance(op, DeleteEntity):
            self._delete_entity(ctx, op.id, op.expected_row_version)
        elif isinstance(op, PutRelationship):
            self._put_rel(ctx, op)
        elif isinstance(op, DeleteRelationship):
            row = self._open_rel(ctx, op.id)
            if row is None:
                raise NotFoundError(f"relationship {op.id} not found")
            if (
                op.expected_row_version is not None
                and row["row_version"] != op.expected_row_version
            ):
                raise ConcurrencyError(f"relationship {op.id} was modified by someone else")
            self._close_rel_row(ctx, row)
            self._close_evidence(ctx, relationship_id=op.id)
            ctx.touched.add(op.id)
            ctx.rels.add(op.id)
            ctx.summary["relationships_deleted"] += 1
        elif isinstance(op, AddEvidence):
            self._add_evidence(ctx, op)
        elif isinstance(op, CloseDocumentEvidence):
            self._close_document_evidence(ctx, op)
        elif isinstance(op, MergeEntities):
            self._merge(ctx, op)
        else:  # pragma: no cover
            raise TypeError(op)

    def _put_entity(self, ctx: _Ctx, op: PutEntity) -> str:
        eid = op.id
        identity = (
            eid is not None
            and ctx.conn.execute(select(entities.c.id).where(entities.c.id == eid)).first()
            is not None
        )
        if not identity:
            eid = eid or self._new_entity_id(ctx, op.name)
            ctx.conn.execute(insert(entities).values(id=eid, created_version=ctx.version))
            ctx.created[op.name] = eid
        assert eid is not None
        # an existing identity without an open row was deleted earlier and is now re-created
        row = self._open_entity(ctx, eid) if identity else None
        if op.expected_row_version is not None and (
            row is None or row["row_version"] != op.expected_row_version
        ):
            raise ConcurrencyError(f"entity {eid} was modified by someone else")
        if row is not None and op.merge:
            new = {
                "name": op.name or row["name"],
                "type": op.type.value,
                "criticality": op.criticality.value if op.criticality else row["criticality"],
                "redundancy": op.redundancy.value if op.redundancy else row["redundancy"],
                "description": op.description if op.description is not None else row["description"],
                "aliases": sorted(set(row["aliases"] or []) | set(op.aliases)),
                "attributes": {**(row["attributes"] or {}), **op.attributes},
            }
        else:
            new = {
                "name": op.name,
                "type": op.type.value,
                "criticality": op.criticality.value if op.criticality else None,
                "redundancy": (op.redundancy or Redundancy.UNKNOWN).value,
                "description": op.description or "",
                "aliases": sorted(set(op.aliases)),
                "attributes": dict(op.attributes),
            }
        if row is not None and all(row[k] == v for k, v in new.items()):
            ctx.entities.add(eid)
            return eid
        if row is not None and row["type"] != new["type"]:
            # type changes alter how every incident relationship propagates; record loudly
            ctx.summary["entity_type_changes"] += 1
        if row is not None:
            self._close_entity_row(ctx, row)
        ctx.conn.execute(
            insert(entity_versions).values(
                entity_id=eid,
                **new,
                row_version=(row["row_version"] + 1) if row else 1,
                valid_from=ctx.version,
                valid_to=None,
                modified_at=ctx.now,
                modified_by=ctx.actor,
            )
        )
        ctx.touched.add(eid)
        ctx.entities.add(eid)
        ctx.summary["entities_updated" if row else "entities_created"] += 1
        return eid

    def _delete_entity(self, ctx: _Ctx, eid: str, expected: int | None) -> None:
        row = self._open_entity(ctx, eid)
        if row is None:
            raise NotFoundError(f"entity {eid} not found")
        if expected is not None and row["row_version"] != expected:
            raise ConcurrencyError(f"entity {eid} was modified by someone else")
        self._close_entity_row(ctx, row)
        incident = (
            ctx.conn.execute(
                select(relationships.c.id).where(
                    or_(relationships.c.source_id == eid, relationships.c.target_id == eid)
                )
            )
            .scalars()
            .all()
        )
        for rid in incident:
            rrow = self._open_rel(ctx, rid)
            if rrow is not None:
                self._close_rel_row(ctx, rrow)
                self._close_evidence(ctx, relationship_id=rid)
                ctx.touched.add(rid)
                ctx.rels.add(rid)
                ctx.summary["relationships_deleted"] += 1
        self._close_evidence(ctx, entity_id=eid)
        ctx.touched.add(eid)
        ctx.entities.add(eid)
        ctx.summary["entities_deleted"] += 1

    def _put_rel(self, ctx: _Ctx, op: PutRelationship) -> str:
        for end in (op.source, op.target):
            if self._open_entity(ctx, end) is None:
                raise IntegrityError(f"relationship endpoint {end} does not exist")
        if op.source == op.target:
            raise IntegrityError("self-relationships are not allowed")
        rid = relationship_id(op.source, op.target, op.type)
        if not ctx.conn.execute(
            select(relationships.c.id).where(relationships.c.id == rid)
        ).first():
            ctx.conn.execute(
                insert(relationships).values(
                    id=rid,
                    source_id=op.source,
                    target_id=op.target,
                    type=op.type.value,
                    created_version=ctx.version,
                )
            )
        row = self._open_rel(ctx, rid)
        if op.expected_row_version is not None and (
            row is None or row["row_version"] != op.expected_row_version
        ):
            raise ConcurrencyError(f"relationship {rid} was modified by someone else")
        if row is not None and op.merge:
            old_status = VerificationStatus(row["status"])
            status = old_status
            if (
                op.status is VerificationStatus.CONFLICTING
                or old_status is VerificationStatus.CONFLICTING
            ):
                status = (
                    VerificationStatus.CONFLICTING
                    if not op.manually_confirmed
                    else VerificationStatus.CONFIRMED
                )
            elif _STATUS_RANK.get(op.status, 0) > _STATUS_RANK.get(old_status, 0):
                status = op.status
            new = {
                "strength": None
                if op.clear_strength
                else (op.strength if op.strength is not None else row["strength"]),
                "criticality": op.criticality.value if op.criticality else row["criticality"],
                "status": status.value,
                "manually_confirmed": bool(row["manually_confirmed"] or op.manually_confirmed),
                "description": op.description if op.description is not None else row["description"],
            }
        else:
            new = {
                "strength": op.strength,
                "criticality": op.criticality.value if op.criticality else None,
                "status": op.status.value,
                "manually_confirmed": op.manually_confirmed,
                "description": op.description or "",
            }
        if row is not None and all(row[k] == v for k, v in new.items()):
            ctx.rels.add(rid)
            return rid
        if row is not None:
            self._close_rel_row(ctx, row)
        ctx.conn.execute(
            insert(relationship_versions).values(
                relationship_id=rid,
                **new,
                row_version=(row["row_version"] + 1) if row else 1,
                valid_from=ctx.version,
                valid_to=None,
                modified_at=ctx.now,
                modified_by=ctx.actor,
            )
        )
        ctx.touched.add(rid)
        ctx.rels.add(rid)
        ctx.summary["relationships_updated" if row else "relationships_created"] += 1
        return rid

    def _add_evidence(self, ctx: _Ctx, op: AddEvidence) -> None:
        rid = None
        if op.relationship is not None:
            s, t, rel = op.relationship
            rid = relationship_id(s, t, rel)
            if self._open_rel(ctx, rid) is None:
                raise IntegrityError(f"evidence for missing relationship {s} {rel.value} {t}")
        if op.entity_id is not None and self._open_entity(ctx, op.entity_id) is None:
            raise IntegrityError(f"evidence for missing entity {op.entity_id}")
        conds = [
            evidence.c.valid_to.is_(None),
            evidence.c.method == op.method,
            evidence.c.quote == op.quote,
            evidence.c.polarity == op.polarity,
        ]
        conds.append(
            evidence.c.relationship_id == rid if rid else evidence.c.relationship_id.is_(None)
        )
        conds.append(
            evidence.c.entity_id == op.entity_id if op.entity_id else evidence.c.entity_id.is_(None)
        )
        conds.append(
            evidence.c.document_version_id == op.document_version_id
            if op.document_version_id is not None
            else evidence.c.document_version_id.is_(None)
        )
        conds.append(
            evidence.c.passage_id == op.passage_id
            if op.passage_id
            else evidence.c.passage_id.is_(None)
        )
        if ctx.conn.execute(select(evidence.c.id).where(*conds)).first():
            return  # identical live evidence already recorded: idempotent
        ctx.conn.execute(
            insert(evidence).values(
                relationship_id=rid,
                entity_id=op.entity_id,
                document_version_id=op.document_version_id,
                passage_id=op.passage_id,
                char_start=op.char_start,
                char_end=op.char_end,
                quote=op.quote[:2000],
                method=op.method,
                polarity=op.polarity,
                valid_from=ctx.version,
                valid_to=None,
                created_at=ctx.now,
            )
        )
        key = rid or op.entity_id
        if key:
            ctx.touched.add(key)
        if rid:
            ctx.rels.add(rid)
        ctx.summary["evidence_added"] += 1

    def _close_evidence(
        self, ctx: _Ctx, *, relationship_id: str | None = None, entity_id: str | None = None
    ) -> int:
        cond = (
            evidence.c.relationship_id == relationship_id
            if relationship_id
            else evidence.c.entity_id == entity_id
        )
        res = ctx.conn.execute(
            update(evidence).where(cond, evidence.c.valid_to.is_(None)).values(valid_to=ctx.version)
        )
        return int(res.rowcount or 0)

    def _close_document_evidence(self, ctx: _Ctx, op: CloseDocumentEvidence) -> None:
        dv = document_versions
        version_ids = select(dv.c.id).where(dv.c.document_id == op.document_id)
        if op.keep_version_id is not None:
            version_ids = version_ids.where(dv.c.id != op.keep_version_id)
        rows = ctx.conn.execute(
            select(evidence.c.id, evidence.c.relationship_id, evidence.c.entity_id).where(
                evidence.c.document_version_id.in_(version_ids), evidence.c.valid_to.is_(None)
            )
        ).all()
        if not rows:
            return
        ctx.conn.execute(
            update(evidence)
            .where(evidence.c.id.in_([r.id for r in rows]))
            .values(valid_to=ctx.version)
        )
        for r in rows:
            if r.relationship_id:
                ctx.check_retire.add(r.relationship_id)
                ctx.touched.add(r.relationship_id)
            if r.entity_id:
                ctx.touched.add(r.entity_id)
        ctx.summary["evidence_closed"] += len(rows)

    def _retire_unsupported(self, ctx: _Ctx) -> None:
        for rid in sorted(ctx.check_retire):
            row = self._open_rel(ctx, rid)
            if row is None or row["manually_confirmed"]:
                continue
            live = ctx.conn.execute(
                select(func.count())
                .select_from(evidence)
                .where(
                    evidence.c.relationship_id == rid,
                    evidence.c.valid_to.is_(None),
                    evidence.c.polarity == "supports",
                )
            ).scalar()
            if live:
                continue
            self._close_rel_row(ctx, row)
            ctx.touched.add(rid)
            ctx.rels.add(rid)
            ctx.summary["relationships_retired"] += 1

    def _merge(self, ctx: _Ctx, op: MergeEntities) -> None:
        if op.survivor == op.duplicate:
            raise IntegrityError("cannot merge an entity into itself")
        surv = self._open_entity(ctx, op.survivor)
        dup = self._open_entity(ctx, op.duplicate)
        if surv is None or dup is None:
            raise NotFoundError("both entities must exist to merge them")
        # carry the duplicate's name as an alias of the survivor
        self._put_entity(
            ctx,
            PutEntity(
                id=op.survivor,
                name=surv["name"],
                type=EntityType(surv["type"]),
                aliases=(dup["name"], *(dup["aliases"] or [])),
                merge=True,
            ),
        )
        incident = (
            ctx.conn.execute(
                select(relationships)
                .where(
                    or_(
                        relationships.c.source_id == op.duplicate,
                        relationships.c.target_id == op.duplicate,
                    )
                )
                .order_by(relationships.c.id)
            )
            .mappings()
            .all()
        )
        for rel in incident:
            rrow = self._open_rel(ctx, rel["id"])
            if rrow is None:
                continue
            s = op.survivor if rel["source_id"] == op.duplicate else rel["source_id"]
            t = op.survivor if rel["target_id"] == op.duplicate else rel["target_id"]
            moved_ev = (
                ctx.conn.execute(
                    select(evidence).where(
                        evidence.c.relationship_id == rel["id"], evidence.c.valid_to.is_(None)
                    )
                )
                .mappings()
                .all()
            )
            self._close_rel_row(ctx, rrow)
            self._close_evidence(ctx, relationship_id=rel["id"])
            ctx.touched.add(rel["id"])
            if s == t:
                ctx.summary["self_loops_dropped"] += 1
                continue
            new_rid = self._put_rel(
                ctx,
                PutRelationship(
                    source=s,
                    target=t,
                    type=RelationType(rel["type"]),
                    strength=rrow["strength"],
                    criticality=Criticality(rrow["criticality"]) if rrow["criticality"] else None,
                    status=VerificationStatus(rrow["status"]),
                    manually_confirmed=bool(rrow["manually_confirmed"]),
                    description=rrow["description"],
                    merge=True,
                ),
            )
            for ev in moved_ev:
                ctx.conn.execute(
                    insert(evidence).values(
                        relationship_id=new_rid,
                        entity_id=None,
                        document_version_id=ev["document_version_id"],
                        passage_id=ev["passage_id"],
                        char_start=ev["char_start"],
                        char_end=ev["char_end"],
                        quote=ev["quote"],
                        method=ev["method"],
                        polarity=ev["polarity"],
                        valid_from=ctx.version,
                        valid_to=None,
                        created_at=ctx.now,
                    )
                )
        self._close_entity_row(ctx, dup)
        ctx.conn.execute(
            update(evidence)
            .where(evidence.c.entity_id == op.duplicate, evidence.c.valid_to.is_(None))
            .values(valid_to=ctx.version)
        )
        ctx.conn.execute(
            insert(entity_redirects).values(
                old_id=op.duplicate, new_id=op.survivor, version=ctx.version
            )
        )
        ctx.touched.update((op.duplicate, op.survivor))
        ctx.entities.update((op.duplicate, op.survivor))
        ctx.summary["entities_merged"] += 1


def entity_ids_by_type(graph: BaseGraph, types: Iterable[EntityType]) -> list[str]:
    ts = set(types)
    return [n for n in graph.node_ids() if graph.node(n).type in ts]
