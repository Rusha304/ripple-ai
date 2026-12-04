"""Relational schema (SQLAlchemy Core).

The organisational graph is stored as immutable identity rows plus version
rows with a validity interval ``[valid_from, valid_to)`` over the global graph
version. ``valid_to IS NULL`` marks the current row. A partial unique index
guarantees at most one current row per identity. Reading the graph *as of*
version ``v`` selects rows with ``valid_from <= v AND (valid_to IS NULL OR
valid_to > v)``.

Evidence is append-only with the same validity columns, so provenance and
evidence counts can be reconstructed for any historical version.
"""

from __future__ import annotations

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    text,
)

SCHEMA_VERSION = 1

metadata = MetaData()

meta = Table(
    "meta",
    metadata,
    Column("key", String, primary_key=True),
    Column("value", Text, nullable=False),
)

graph_versions = Table(
    "graph_versions",
    metadata,
    Column("version", Integer, primary_key=True),
    Column("base_version", Integer, nullable=False),
    Column("created_at", String, nullable=False),
    Column("actor", String, nullable=False),
    Column("kind", String, nullable=False),
    Column("reason", Text, nullable=False),
    Column("touched", JSON, nullable=False),
    Column("summary", JSON, nullable=False),
)

entities = Table(
    "entities",
    metadata,
    Column("id", String, primary_key=True),
    Column("created_version", Integer, nullable=False),
)

entity_versions = Table(
    "entity_versions",
    metadata,
    Column("row_id", Integer, primary_key=True, autoincrement=True),
    Column("entity_id", String, ForeignKey("entities.id"), nullable=False),
    Column("name", String, nullable=False),
    Column("type", String, nullable=False),
    Column("criticality", String),
    Column("redundancy", String, nullable=False),
    Column("description", Text, nullable=False, default=""),
    Column("aliases", JSON, nullable=False),
    Column("attributes", JSON, nullable=False),
    Column("row_version", Integer, nullable=False),
    Column("valid_from", Integer, nullable=False),
    Column("valid_to", Integer),
    Column("modified_at", String, nullable=False),
    Column("modified_by", String, nullable=False),
    Index("ix_entity_versions_entity", "entity_id", "valid_from"),
    Index("ix_entity_versions_window", "valid_from", "valid_to"),
    Index(
        "uq_entity_versions_current",
        "entity_id",
        unique=True,
        sqlite_where=text("valid_to IS NULL"),
    ),
)

entity_redirects = Table(
    "entity_redirects",
    metadata,
    Column("old_id", String, primary_key=True),
    Column("new_id", String, nullable=False),
    Column("version", Integer, nullable=False),
)

relationships = Table(
    "relationships",
    metadata,
    Column("id", String, primary_key=True),
    Column("source_id", String, ForeignKey("entities.id"), nullable=False),
    Column("target_id", String, ForeignKey("entities.id"), nullable=False),
    Column("type", String, nullable=False),
    Column("created_version", Integer, nullable=False),
    UniqueConstraint("source_id", "target_id", "type", name="uq_relationship_triple"),
    Index("ix_relationships_source", "source_id"),
    Index("ix_relationships_target", "target_id"),
)

relationship_versions = Table(
    "relationship_versions",
    metadata,
    Column("row_id", Integer, primary_key=True, autoincrement=True),
    Column("relationship_id", String, ForeignKey("relationships.id"), nullable=False),
    Column("strength", Integer),
    Column("criticality", String),
    Column("status", String, nullable=False),
    Column("manually_confirmed", Boolean, nullable=False),
    Column("description", Text, nullable=False, default=""),
    Column("row_version", Integer, nullable=False),
    Column("valid_from", Integer, nullable=False),
    Column("valid_to", Integer),
    Column("modified_at", String, nullable=False),
    Column("modified_by", String, nullable=False),
    Index("ix_relationship_versions_rel", "relationship_id", "valid_from"),
    Index("ix_relationship_versions_window", "valid_from", "valid_to"),
    Index(
        "uq_relationship_versions_current",
        "relationship_id",
        unique=True,
        sqlite_where=text("valid_to IS NULL"),
    ),
)

documents = Table(
    "documents",
    metadata,
    Column("id", String, primary_key=True),
    Column("filename", String, nullable=False, unique=True),
    Column("title", String, nullable=False),
    Column("created_at", String, nullable=False),
    Column("current_version_id", Integer),
    Column("synthetic", Boolean, nullable=False, default=False),
)

document_versions = Table(
    "document_versions",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("document_id", String, ForeignKey("documents.id"), nullable=False),
    Column("version_no", Integer, nullable=False),
    Column("sha256", String, nullable=False),
    Column("size_bytes", Integer, nullable=False),
    Column("media_type", String, nullable=False),
    Column("status", String, nullable=False),
    Column("text", Text, nullable=False, default=""),
    Column("uploaded_at", String, nullable=False),
    Column("uploaded_by", String, nullable=False),
    Column("stats", JSON, nullable=False),
    Column("security_flags", JSON, nullable=False),
    UniqueConstraint("document_id", "version_no", name="uq_document_version_no"),
    Index("ix_document_versions_sha", "sha256"),
)

passages = Table(
    "passages",
    metadata,
    Column("id", String, primary_key=True),
    Column("document_version_id", Integer, ForeignKey("document_versions.id"), nullable=False),
    Column("idx", Integer, nullable=False),
    Column("char_start", Integer, nullable=False),
    Column("char_end", Integer, nullable=False),
    Column("section", String, nullable=False, default=""),
    Column("text", Text, nullable=False),
    Column("sha256", String, nullable=False),
    Index("ix_passages_docver", "document_version_id", "idx"),
    Index("ix_passages_sha", "sha256"),
)

evidence = Table(
    "evidence",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("relationship_id", String, ForeignKey("relationships.id")),
    Column("entity_id", String, ForeignKey("entities.id")),
    Column("document_version_id", Integer, ForeignKey("document_versions.id")),
    Column("passage_id", String, ForeignKey("passages.id")),
    Column("char_start", Integer),
    Column("char_end", Integer),
    Column("quote", Text, nullable=False, default=""),
    Column("method", String, nullable=False),
    Column("polarity", String, nullable=False, default="supports"),
    Column("valid_from", Integer, nullable=False),
    Column("valid_to", Integer),
    Column("created_at", String, nullable=False),
    Index("ix_evidence_rel", "relationship_id", "valid_to"),
    Index("ix_evidence_entity", "entity_id", "valid_to"),
    Index("ix_evidence_docver", "document_version_id"),
)

review_items = Table(
    "review_items",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("kind", String, nullable=False),
    Column("status", String, nullable=False),
    Column("title", String, nullable=False),
    Column("payload", JSON, nullable=False),
    Column("document_version_id", Integer, ForeignKey("document_versions.id")),
    Column("dedupe_key", String, nullable=False),
    Column("created_at", String, nullable=False),
    Column("resolved_at", String),
    Column("resolved_by", String),
    Column("resolution", JSON),
    Index("ix_review_status", "status", "kind"),
    Index("uq_review_open", "dedupe_key", unique=True, sqlite_where=text("status = 'open'")),
)

ingestion_jobs = Table(
    "ingestion_jobs",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("document_version_id", Integer, ForeignKey("document_versions.id"), nullable=False),
    Column("status", String, nullable=False),
    Column("stage", String, nullable=False),
    Column("created_at", String, nullable=False),
    Column("started_at", String),
    Column("finished_at", String),
    Column("error", Text),
    Column("stats", JSON, nullable=False),
    Column("base_version", Integer),
    Column("committed_version", Integer),
    Index("ix_jobs_status", "status"),
)

change_requests = Table(
    "change_requests",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("title", String, nullable=False),
    Column("description", Text, nullable=False),
    Column("spec", JSON, nullable=False),
    Column("constraints", JSON, nullable=False),
    Column("created_by", String, nullable=False),
    Column("created_at", String, nullable=False),
)

config_snapshots = Table(
    "config_snapshots",
    metadata,
    Column("hash", String, primary_key=True),
    Column("content", JSON, nullable=False),
    Column("created_at", String, nullable=False),
)

assessments = Table(
    "assessments",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("change_request_id", Integer, ForeignKey("change_requests.id"), nullable=False),
    Column("graph_version", Integer, nullable=False),
    Column("graph_fingerprint", String, nullable=False),
    Column("engine_version", String, nullable=False),
    Column("config_hash", String, ForeignKey("config_snapshots.hash"), nullable=False),
    Column("request_hash", String, nullable=False),
    Column("result", JSON, nullable=False),
    Column("result_hash", String, nullable=False),
    Column("ai", JSON),
    Column("trace", JSON, nullable=False),
    Column("status", String, nullable=False),
    Column("risk_score", Integer),
    Column("risk_band", String, nullable=False),
    Column("created_by", String, nullable=False),
    Column("created_at", String, nullable=False),
    Column("row_version", Integer, nullable=False, default=1),
    UniqueConstraint(
        "request_hash", "graph_version", "config_hash", "engine_version", name="uq_assessment_key"
    ),
    Index("ix_assessments_created", "created_at"),
)

assessment_reviews = Table(
    "assessment_reviews",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("assessment_id", Integer, ForeignKey("assessments.id"), nullable=False),
    Column("actor", String, nullable=False),
    Column("decision", String, nullable=False),
    Column("comment", Text, nullable=False),
    Column("created_at", String, nullable=False),
    Index("ix_reviews_assessment", "assessment_id"),
)

simulations = Table(
    "simulations",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("title", String, nullable=False),
    Column("base_version", Integer, nullable=False),
    Column("request", JSON, nullable=False),
    Column("strategies", JSON, nullable=False),
    Column("result", JSON, nullable=False),
    Column("result_hash", String, nullable=False),
    Column("config_hash", String, nullable=False),
    Column("created_by", String, nullable=False),
    Column("created_at", String, nullable=False),
    Column("updated_at", String, nullable=False),
    Column("row_version", Integer, nullable=False, default=1),
)

audit_log = Table(
    "audit_log",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("at", String, nullable=False),
    Column("actor", String, nullable=False),
    Column("action", String, nullable=False),
    Column("object_type", String, nullable=False),
    Column("object_id", String, nullable=False),
    Column("details", JSON, nullable=False),
    Index("ix_audit_object", "object_type", "object_id"),
    Index("ix_audit_at", "at"),
)

users = Table(
    "users",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("username", String, nullable=False, unique=True),
    Column("display_name", String, nullable=False),
    Column("role", String, nullable=False),
    Column("password_hash", String, nullable=False),
    Column("active", Boolean, nullable=False, default=True),
    Column("created_at", String, nullable=False),
)

sessions = Table(
    "sessions",
    metadata,
    Column("token_hash", String, primary_key=True),
    Column("user_id", Integer, ForeignKey("users.id"), nullable=False),
    Column("created_at", String, nullable=False),
    Column("expires_at", String, nullable=False),
    Column("revoked", Boolean, nullable=False, default=False),
)

metrics = Table(
    "metrics",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("at", String, nullable=False),
    Column("kind", String, nullable=False),
    Column("name", String, nullable=False),
    Column("duration_ms", Integer),
    Column("value", Integer),
    Column("tags", JSON, nullable=False),
    Index("ix_metrics_kind_at", "kind", "at"),
)

llm_cache = Table(
    "llm_cache",
    metadata,
    Column("key", String, primary_key=True),
    Column("task", String, nullable=False),
    Column("model", String, nullable=False),
    Column("response", JSON, nullable=False),
    Column("prompt_tokens", Integer),
    Column("completion_tokens", Integer),
    Column("duration_ms", Integer),
    Column("created_at", String, nullable=False),
    Column("hits", Integer, nullable=False, default=0),
)

EXTRA_DDL = [
    # Full-text index over passages. Kept in the same file and transaction as the
    # passages themselves so a passage and its index entry always commit together.
    "CREATE VIRTUAL TABLE IF NOT EXISTS passages_fts USING fts5("
    "passage_id UNINDEXED, document_version_id UNINDEXED, text, tokenize='porter unicode61')",
    # The audit log is append-only.
    "CREATE TRIGGER IF NOT EXISTS audit_log_no_update BEFORE UPDATE ON audit_log "
    "BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS audit_log_no_delete BEFORE DELETE ON audit_log "
    "BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END",
]
