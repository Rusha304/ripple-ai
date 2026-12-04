# ADR 0001: One process, one package, enforced module boundaries

**Status:** accepted

## Context

Ripple has twelve functional areas (ingestion, graph, analysis, planning, risk, AI, simulation, persistence, API and so on). The demo data set is a few hundred relationships and the target user runs it on a laptop.

## Decision

A single Python package served by one FastAPI process. Boundaries are kept by import direction rather than by network calls:

```
api → planner → {graph, risk, planning, simulation, ai, ingestion, retrieval} → domain
                                   persistence implements repository protocols
```

- `domain` has no I/O and imports nothing from the rest of the package.
- `graph`, `risk`, `planning` and `simulation` are pure: they take a read-only graph view and return values. They never touch the database or the model.
- `ai` is the only package that talks to a model, and nothing deterministic imports it.
- `persistence` is the only package that imports SQLAlchemy.

## Why not services

Splitting would add serialisation, deployment and failure modes without solving a problem we have. The analysis is CPU-bound in-process work measured in milliseconds; an RPC hop would cost more than the computation.

## When to revisit

- Ingestion or inference needs to scale independently of the API (multiple concurrent writers, a queue of large documents).
- More than one team owns code in the package and release cadences diverge.

The repository protocols and the read-only graph view are the seams where a split would happen.
