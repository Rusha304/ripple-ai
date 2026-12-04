# ADR 0008: Interval-versioned graph and byte-reproducible results

**Status:** accepted

## Context

Assessments must be reproducible: same graph version and configuration, same bytes. Simulations must reference a
specific base version. Provenance must survive document edits.

## Decision

- **Interval versioning.** Immutable identity rows plus version rows valid from one version until another
  (`valid_from`, `valid_to`). One global version per committed change-set. Append-only evidence with the same
  validity columns. Merges are versioned mutations with redirects, so history is never rewritten.
- **Stale-base rejection.** Change-sets carry their base version and are rejected if anything they touch changed
  since.
- **Determinism rules:**
  - integer micro-unit arithmetic, no floats or logarithms in results;
  - total tie-breaks;
  - sorted adjacency and outputs, so no set order reaches a result;
  - canonical JSON with sorted keys;
  - a content-addressed configuration snapshot stored with every result.

## Consequences

- *Reproduce* recomputes from the as-of graph and snapshot and compares SHA-256. If they differ, it says whether
  history, engine or configuration changed. This was verified across processes with different `PYTHONHASHSEED`
  values.
- Storage grows with history, which is acceptable at organisational scale; old versions could be compacted into
  snapshots later.
- The stored assessment row, unique on (request, graph version, configuration, engine version), doubles as the
  deterministic result cache, so no separate cache invalidation exists to get wrong.
