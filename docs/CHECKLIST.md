# Implementation checklist

`[x]` done and tested · `[~]` partial (see note) · `[ ]` not done

## 1. Foundations
- [x] Repository, Python 3.13 with `uv`, Ruff, mypy (strict), pytest, Hypothesis
- [x] Requirements, acceptance criteria and pinned definitions ([requirements.md](requirements.md))
- [x] Architecture decision records 0001–0008

## 2. Contracts and ground truth
- [x] Domain types, change kinds, channels, tiers
- [x] Propagation rule table as configuration, validated at load, hashed into results
- [x] Hand-computed engine fixtures
- [x] Held-out organisation: documents, annotations, impact labels, hash-frozen before any engine code
- [x] Evaluation harness: precision, recall, F1, citation validity, reproducibility, isolation, recovery, coverage

## 3. Vertical slice → full application
- [x] SQLite schema (WAL, indexes, partial unique indexes, FTS5, append-only audit triggers)
- [x] Sign-in, roles, server-side permissions, separation of duties
- [x] Assessments end to end through the API and UI
- [x] Playwright journey covering all 14 acceptance criteria, with no model available

## 4. Deterministic engine
- [x] Read-only graph views, base and copy-on-write overlay, fingerprints
- [x] Change seeding for every change kind; best-first propagation with Pareto labels (exact depth bound)
- [x] Impacted and at-risk tiers, strongest paths, inputs hit, alternative predecessors
- [x] Strongly connected components, cycles, condensation order, shortest paths, graph diff, local new-cycle detection
- [x] Single-point-of-failure analysis
- [x] Risk factors with intervals, coverage, financial exposure only from recorded figures, separate evidence confidence
- [x] Implementation plans (topological, cycle-aware, sources badged)
- [x] Brute-force oracle and property tests (depth monotonicity, strength monotonicity, overlay equivalence, load-order determinism, cross-process hashes)

## 5. Versioning, ingestion, provenance
- [x] Interval-versioned storage, change-sets, stale-base rejection, as-of loads, merges with redirects
- [x] Parsers: TXT, Markdown, CSV, JSON, PDF (pypdf), DOCX
- [x] Structured mappers, rule-based prose extraction (negation and hedge aware), entity resolution
- [x] Append-only evidence, provenance-aware retirement, incremental re-ingestion
- [x] Review queue: inferred relationships, conflicts, ambiguous and unknown entities, hedged claims, injection flags
- [x] Retrieval: source documents, evidence, FTS5
- [x] Synthetic demo enterprise (41 documents in 6 formats) and scalable generator (to 100k+ entities)

## 6. AI reasoning
- [x] Ollama client: schemas, timeouts, corrective retry, circuit breaker, memo by digest
- [x] Tasks: change interpretation, extraction for unresolved passages, policy review, narrative and mitigations
- [x] Validators and labels (verified, supported, inferred, unsupported)
- [x] Prompt-injection defences (scanning, exclusion, data wrapping, no tools)
- [x] Measured model selection (qwen2.5:7b vs qwen3:4b)

## 7. Planner and simulation
- [x] Rule-first router, dependency questions without assessments, clarification when unresolved
- [x] Operation selection with reasons, budgets, partial results, execution trace
- [x] Stored-result reuse and in-flight de-duplication
- [x] Phased strategies on overlays, comparison, before and after, isolation proof
- [x] Custom scenarios (UI builder and API)

## 8. Frontend
- [x] Overview · graph explorer · ingestion and review · new assessment · impact workspace · implementation planner · simulation · history and audit · engineering analytics
- [~] Responsive layout is designed for desktop and tablet widths; phone layouts are usable but not optimised

## 9. Benchmarks
- [x] Full versus incremental ingestion
- [x] Fresh versus stored assessments, API latency
- [x] Graph-only versus hybrid execution
- [x] Relevant versus full context
- [x] Full copy versus delta simulation (with the profiling-driven optimisation)
- [x] Traversal across graph sizes, memory
- [ ] Sustained load test (Locust or similar): not run; concurrency is covered by tests only

## 10. Testing
- [x] 112 backend tests: unit, property, integration, API, concurrency, security-related
- [x] End-to-end: journey, server-side role enforcement, dependency questions
- [x] CI workflow (lint, types, tests with coverage, deterministic evaluation, demo reproducibility, end-to-end)
- [~] Frontend component unit tests: none; covered by end-to-end tests only

## 11. Documentation
- [x] README and setup
- [x] Architecture with diagrams, data model, API
- [x] ADRs, algorithms and complexity, evaluation methodology and results
- [x] Benchmark report, security and reliability, limitations and scaling strategy
- [x] Demonstration walkthrough
