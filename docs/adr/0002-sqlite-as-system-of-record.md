# ADR 0002: SQLite (WAL) as the system of record

**Status:** accepted

## Context

We need durable storage for entities, relationships, versions, evidence, documents, assessments, simulations, audit and metrics, plus full-text search over passages. The application must start with no infrastructure.

## Decision

One SQLite database in WAL mode with `foreign_keys=ON`, `synchronous=NORMAL` and a busy timeout. Writes that change the graph run in `BEGIN IMMEDIATE` transactions. Full-text retrieval uses FTS5 in the same file, so a passage and its index entry commit together.

All access goes through repository protocols in `ripple.persistence.repositories`. Nothing outside `ripple.persistence` imports SQLAlchemy or writes SQL.

## Consequences

- One writer at a time. That matches the design: graph mutations are short change-sets and ingestion uses a single worker.
- The whole state is one file, which makes backup, test isolation and reproduction trivial.
- No server-side concurrency, replication or row-level security.

## When to move to PostgreSQL

- Sustained concurrent writers (several ingestion workers, many editors) where the single write lock shows up in measured latency.
- The database must be shared by more than one application instance.
- Operational needs: point-in-time recovery, replicas, managed backups.

The migration path is to add a PostgreSQL implementation of the repository protocols. FTS5 queries map to `tsvector` indexes; the partial unique indexes used for versioning are supported as written.
