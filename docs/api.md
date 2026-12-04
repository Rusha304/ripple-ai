# API

JSON over HTTP under `/api`. The live OpenAPI schema and an interactive console are at `/docs` and `/openapi.json`
while the server runs.

**Authentication:** `POST /api/auth/login` sets an HttpOnly session cookie and also returns the token. Other clients
may send `Authorization: Bearer <token>`. Every route below except `health`, `login` and `logout` requires a valid
session and the listed permission ([roles](security.md#authentication-and-authorisation)).

**Errors:** `{"error": "<Type>", "detail": "<message>"}` with status:

| Status | Meaning |
|---|---|
| 400 | invalid request |
| 401 | not signed in |
| 403 | role lacks permission |
| 404 | not found |
| 409 | stale version or concurrent edit — reload and retry |
| 422 | validation, unprocessable upload or analysis error, or a request that needs clarification (the body includes how the rules read it) |

Scores in results are integers in micro-units (1,000,000 = 1.0); relationship strengths in graph payloads are 0–1.

## Session and system

| Method | Path | Permission | Purpose |
|---|---|---|---|
| POST | `/api/auth/login` | — | `{username, password}` → `{user, token}` and session cookie |
| POST | `/api/auth/logout` | — | revoke the session |
| GET | `/api/auth/me` | signed in | current user, role and permissions |
| GET | `/api/health` | — | liveness, graph version, demo seeding status |
| GET | `/api/system/status` | read | versions, model availability, configuration hashes, peak memory |
| GET | `/api/dashboard` | read | counts, coverage, single points of failure, recent assessments, open reviews, recent versions |

## Graph

| Method | Path | Permission | Purpose |
|---|---|---|---|
| GET | `/api/graph?version=` | read | all entities and relationships at a version (default current) |
| GET | `/api/graph/versions?limit=` | read | committed change-sets, newest first |
| GET | `/api/graph/diff?from=&to=` | read | added, removed and modified entities and relationships |
| GET | `/api/graph/analysis` | read | single points of failure, cycles, conflicting policy periods |
| GET | `/api/graph/neighbourhood/{id}?direction=both\|upstream\|downstream&hops=` | read | bounded neighbourhood |
| GET | `/api/graph/path?source=&target=&undirected=` | read | shortest relationship path |
| GET | `/api/entities?q=&type=&limit=` | read | search and filter |
| GET | `/api/entities/{id}` | read | details, relationships, evidence, history, single-point-of-failure status (follows merge redirects) |
| POST | `/api/entities` | graph.write | create; new graph version |
| PUT | `/api/entities/{id}` | graph.write | update with `expected_row_version` → `409` on conflict |
| DELETE | `/api/entities/{id}?expected_row_version=` | graph.write | delete; closes its relationships |
| GET | `/api/relationships/{id}` | read | details, evidence with passages (including retired), history |
| POST | `/api/relationships` | graph.write | create (marked confirmed by a person) |
| PUT | `/api/relationships/{id}` | graph.write | update strength, criticality, description |
| DELETE | `/api/relationships/{id}` | graph.write | delete |

## Documents, ingestion and review

| Method | Path | Permission | Purpose |
|---|---|---|---|
| GET | `/api/documents` | read | documents with their current version and statistics |
| POST | `/api/documents` | docs.upload | multipart `file` (+ `wait=true` to process synchronously) → `queued` / `processed` / `unchanged` / `duplicate` / `failed` |
| GET | `/api/documents/{id}` | read | versions, passages, evidence, review items |
| GET | `/api/passages/{id}` | read | one passage with its document |
| GET | `/api/search?q=` | read | full-text passage search (BM25) |
| GET | `/api/jobs`, `/api/jobs/{id}` | read | ingestion jobs with stage, statistics and errors |
| POST | `/api/jobs/{id}/rerun` | docs.upload | re-run a failed or interrupted job |
| GET | `/api/reviews?status=&kind=` | read | review queue |
| POST | `/api/reviews/{id}/decision` | curate | `{action, params}`; actions depend on the kind (confirm, reject, keep, remove, merge, create, dismiss, acknowledge) |

## Assessments

| Method | Path | Permission | Purpose |
|---|---|---|---|
| POST | `/api/ask` | assess | free text → a dependency answer, a new (or reused) assessment, or `422` asking for clarification |
| POST | `/api/assessments/interpret` | assess | how the rules read a sentence (no side effects) |
| POST | `/api/assessments` | assess | structured request: `kind`, `targets`, optional replacement, compatibility, parity, `max_depth`, `min_impact`, `ai_mode` (`auto`\|`off`\|`full`) → `{assessment_id, cached, trace}` |
| GET | `/api/assessments` | read | history |
| GET | `/api/assessments/{id}` | read | result (impact, risk, plan, policy conflicts, simulation), AI section, trace, reviews |
| POST | `/api/assessments/{id}/review` | approve (comment: read) | `{decision: approve\|reject\|comment, comment, expected_row_version}`; creators cannot approve their own |
| POST | `/api/assessments/{id}/reproduce` | read | recompute from the stored graph version and configuration; compare hashes |

## Simulation, governance, analytics and audit

| Method | Path | Permission | Purpose |
|---|---|---|---|
| POST | `/api/simulations` | simulate | target, replacement, assumptions, strategy keys, optional custom scenarios (phases of operations) |
| PUT | `/api/simulations/{id}` | simulate | edit and re-run with `expected_row_version` |
| GET | `/api/simulations`, `/api/simulations/{id}` | read | saved simulations and results |
| GET | `/api/governance/conflicts` | read | conflicting obligation periods across all governing items |
| GET | `/api/analytics/summary` | read | measured API latency by route, graph-analysis time, AI calls, tokens and latency, cache use, ingestion counts, memory |
| GET | `/api/analytics/traces` | read | recent execution traces |
| GET | `/api/analytics/benchmarks`, `/api/analytics/evaluation` | read | recorded benchmark and evaluation results |
| GET | `/api/audit?object_type=&object_id=&actor=` | audit.read | append-only audit trail |
| GET | `/api/users` | admin | accounts |

## Example

```bash
curl -s -c jar -H 'Content-Type: application/json' -d '{"username":"analyst","password":"…"}' localhost:8000/api/auth/login >/dev/null
```

```bash
curl -s -b jar -H 'Content-Type: application/json' -d '{"text":"Decommission the Message Bus"}' localhost:8000/api/ask
```
