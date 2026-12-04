# Implementation checklist

Status of every piece of functionality. `[x]` done and tested, `[~]` in progress, `[ ]` pending, `[!]` blocked (with reason).

## 1. Foundations
- [x] Repository skeleton, Python 3.13 environment (`uv`), lint / type / test tooling
- [x] Requirements, acceptance criteria and pinned definitions (`docs/requirements.md`)
- [x] First architecture decision records

## 2. Contracts and ground truth
- [ ] Domain types and enums
- [ ] Propagation rule table with load-time validation
- [ ] Hand-computed graph fixtures
- [ ] Held-out organisation: prose documents, annotations, expected impacts (hash-frozen)
- [ ] Evaluation harness (precision / recall / F1, reproducibility, isolation)

## 3. Vertical slice
- [ ] SQLite schema and repositories
- [ ] Sign-in and roles
- [ ] One structured assessment end to end through the API
- [ ] React shell with sign-in and assessment view
- [ ] First Playwright test

## 4. Deterministic engine
- [ ] Graph views (base, overlay) and fingerprinting
- [ ] Change seeding and best-first propagation with Pareto labels
- [ ] Impacted and at-risk tiers, paths, impacted-inputs counts
- [ ] SCC / cycles, topological ordering, shortest paths, graph diff
- [ ] Single-point-of-failure analysis
- [ ] Risk engine with factor breakdown, interval and evidence confidence
- [ ] Implementation-plan generator
- [ ] Brute-force oracle and property tests

## 5. Versioning, ingestion, provenance
- [ ] Versioned graph storage, change-sets, stale-base rejection, as-of loads
- [ ] Parsers: TXT, CSV, JSON, PDF, DOCX
- [ ] Structured and rule-based extraction, entity resolution
- [ ] Evidence, provenance-aware retirement, incremental re-ingestion
- [ ] Review queue: ambiguous entities, conflicts, inferred relationships
- [ ] Full-text retrieval (FTS5) and entity-anchored retrieval
- [ ] Demo enterprise and its documents
- [ ] Scalable synthetic graph generator

## 6. AI reasoning
- [ ] Ollama client with structured outputs, timeouts, retry, circuit breaker
- [ ] Tasks: interpretation, extraction, policy reading, narrative
- [ ] Evidence validators and support labels
- [ ] Prompt-injection defences
- [ ] Measured model selection

## 7. Planner and simulation
- [ ] Deterministic router and entity linking
- [ ] Operation plan, budgets, bounded retries, partial results, trace
- [ ] Stored-result reuse and in-flight de-duplication
- [ ] Overlay graph, typed ops, phased strategies, comparison
- [ ] Custom scenarios

## 8. Frontend
- [ ] Executive dashboard
- [ ] Graph explorer
- [ ] Ingestion workspace and review queue
- [ ] New change assessment
- [ ] Impact assessment workspace
- [ ] What-if simulation workspace
- [ ] Implementation planner
- [ ] History and audit trail
- [ ] Engineering analytics

## 9. Benchmarks
- [ ] Full vs incremental ingestion
- [ ] Stored vs fresh assessments
- [ ] Graph-only vs hybrid execution
- [ ] Full-context vs relevant-context retrieval
- [ ] Full-copy vs delta simulation
- [ ] Traversal across graph sizes, memory and CPU
- [ ] Load test

## 10. Testing
- [ ] Unit, integration, property, regression
- [ ] Concurrency and security tests
- [ ] End-to-end journey, including model unavailable
- [ ] Continuous integration workflow

## 11. Documentation
- [ ] README and setup
- [ ] Architecture, diagram, data model, API
- [ ] ADRs, complexity analysis, evaluation methodology
- [ ] Benchmark report, security notes, limitations, scaling strategy
- [ ] Demonstration walkthrough
