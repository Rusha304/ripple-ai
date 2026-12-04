# ADR 0004: A custom propagation engine; NetworkX only for components

**Status:** accepted

## Context

Impact analysis needs change-specific, channel-aware, bounded best-path propagation with exact depth bounds,
deterministic tie-breaking and integer scores. General graph libraries offer shortest paths and traversal, but not
this semantics.

## Decision

- Write the propagation search ourselves ([`graph/propagation.py`](../../backend/ripple/graph/propagation.py)), over
  a minimal read-only `GraphView` protocol backed by sorted adjacency tuples.
- Use NetworkX only for strongly connected components, then canonicalise its output so library iteration order
  cannot reach a result hash.

## Consequences

- We own the correctness argument. It is tested against a brute-force oracle and hand-computed fixtures (see
  [algorithms](../algorithms.md)).
- The same engine runs on a stored version, an overlay and a materialised copy, because it only sees the protocol.
- No per-request conversion into NetworkX objects is needed for the hot path. NetworkX `MultiDiGraph` would add
  memory and non-deterministic edge keys we do not need: relationships are unique per (source, target, type).

## When to revisit

Graphs in the millions of entities: move adjacency to integer arrays or a compiled extension behind the same
protocol.
