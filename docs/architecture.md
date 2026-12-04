# Architecture

Ripple is a modular monolith ([ADR 0001](adr/0001-modular-monolith.md)): one FastAPI process, one SQLite file in
WAL mode ([ADR 0002](adr/0002-sqlite-as-system-of-record.md)), and a React single-page app served by the same
process. An optional local model is reached over HTTP through Ollama.

## System diagram

```mermaid
flowchart LR
  subgraph Browser
    UI[React app<br/>TanStack Query · Cytoscape · Recharts]
  end
  subgraph Process[FastAPI process]
    API[api/<br/>auth · roles · routes · telemetry middleware]
    PL[planner/ + services/assessments<br/>routing · operation plan · trace · budgets]
    ING[services/ingestion<br/>single worker thread]
    subgraph Deterministic[deterministic core — no I/O]
      G[graph/<br/>views · overlay · propagation · structure]
      R[risk/]
      P[planning/]
      S[simulation/]
    end
    AI[ai/<br/>Ollama client · schemas · validators · memo]
    RET[retrieval/<br/>evidence + FTS5]
    EX[ingestion/<br/>parsers · extraction · resolution]
    PER[persistence/<br/>versioned graph store · repositories]
    TEL[telemetry/<br/>buffered metrics]
  end
  DB[(SQLite WAL<br/>graph versions · evidence · passages+FTS5<br/>assessments · audit · metrics · LLM memo)]
  BLOB[(var/blobs<br/>uploads by SHA-256)]
  OLL[[Ollama<br/>qwen2.5:7b — optional]]

  UI -- JSON over HTTP, session cookie --> API
  API --> PL
  API --> ING
  PL --> G & R & P & S
  PL --> AI
  AI --> RET
  ING --> EX
  ING -. unresolved passages .-> AI
  PL & ING & RET --> PER
  PER --> DB
  ING --> BLOB
  AI -- schema-constrained /api/chat --> OLL
  API & PL & ING & AI --> TEL --> DB
```

### Import boundaries

| Package | May import | Does not import |
|---|---|---|
| `domain` | stdlib only | everything else |
| `graph`, `risk`, `planning`, `simulation` | `domain`, `config`, each other | persistence, ai, api, SQLAlchemy |
| `ingestion` (parsers, extraction) | `domain` | persistence, ai |
| `ai` | `domain`, `graph` results, `retrieval`, `planner.budget` | — (nothing deterministic imports `ai`) |
| `persistence` | `domain`, `graph.view` | ai, api |
| `services` | everything above | api |
| `api` | `services` | — |

The deterministic core never touches the database or the model, so it is unit-testable with in-memory graphs and is
the same code path for an assessment, a simulation phase and a reproduction.

## Request flow: an assessment

```mermaid
sequenceDiagram
  participant U as User
  participant A as API
  participant P as Planner
  participant S as Store
  participant E as Engine
  participant M as Model (optional)
  U->>A: POST /api/ask "Replace the Legacy Billing System with a cloud billing platform"
  A->>P: ask(text, user, ai_mode)
  P->>S: load graph (memoised per version)
  P->>P: route with rules → change · REPLACE · target · replacement
  Note over P: complete → the model is not consulted
  P->>S: stored result for (request, graph version, config, engine)?
  alt stored
    S-->>P: assessment id — trace records the reuse
  else not stored (identical concurrent requests share one run)
    P->>E: simulate 4 strategies on overlays of the base version
    P->>E: impact (immediate cut-over) · risk · implementation plan · policy-period check
    P->>S: persist result + SHA-256 + config snapshot + trace
    P-->>A: assessment id (deterministic part complete)
    P--)M: background: policy review (if governance in scope), narrative — under budget
    M--)P: structured JSON
    P->>P: validate entities, quotes, numbers, references → labels
    P->>S: store AI section and updated trace
  end
  A-->>U: 201 {assessment_id, trace}
```

The UI shows the deterministic result immediately and polls while the AI section is pending.

## Adaptive execution planner

Each request is planned as a small set of operations. Each one is *selected* or *skipped* with a recorded reason:

| Operation | Category | Selected when |
|---|---|---|
| `route_request` | deterministic | free text was submitted |
| `interpret_ai` | ai | rules produced no complete request **and** AI is allowed **and** the model is reachable; otherwise the user is asked to clarify |
| `graph_query` | deterministic | the request is a dependency question (no assessment is created) |
| `stored_result_lookup` | cache | always for assessments |
| `structural_analysis` | deterministic | once per graph version and configuration (memoised) |
| `simulate_strategies` | deterministic | the change is a replacement |
| `impact_analysis`, `risk_assessment`, `implementation_plan`, `policy_period_check` | deterministic | every assessment that is not reused |
| `ai_policy_review` | ai | a policy, contract or requirement is in scope **and** AI is allowed and available |
| `ai_narrative` | ai | there are findings to explain **and** AI is allowed and available |
| `validate_ai_output` | deterministic | after any AI task |

Budgets (`RIPPLE_REQUEST_BUDGET_S`, `RIPPLE_MAX_LLM_CALLS`) bound each request. Model calls take a call from the
budget before they start; a cache hit returns it. Each call gets the remaining time as its timeout. Every model call is
behind a single-worker executor, so a laptop never runs two inferences at once. One corrective retry is allowed for
invalid output, and a circuit breaker stops calling an unreachable server for 30 s. AI failures produce a *partial*
or *unavailable* AI section; they never affect the deterministic result.

The trace is stored with the assessment and shown on the *Execution trace* tab and in engineering analytics. It
records: operations, reasons, durations, cache use, model calls, tokens and traversal statistics.

## Knowledge graph versioning

```mermaid
flowchart TB
  CS[ChangeSet<br/>base_version · actor · ops] --> TX{{BEGIN IMMEDIATE}}
  TX --> APPLY[apply ops: close old version rows,<br/>insert new rows valid_from = v+1]
  APPLY --> RET[retire relationships whose live supporting<br/>evidence fell to zero, unless confirmed by a person]
  RET --> CHK{touched ids ∩ ids touched<br/>since base_version ≠ ∅?}
  CHK -- yes --> REJ[StaleBaseError → caller recomputes]
  CHK -- no, nothing changed --> NOOP[roll back · version unchanged]
  CHK -- no --> COMMIT[insert graph_versions row v+1 · commit]
```

- Reading *as of* any version is one indexed query per table. History is never rewritten: entity merges are
  versioned mutations with a redirect.
- Ingestion computes against version *v* outside any transaction, including any model calls. It then commits in one
  short transaction, and retries up to three times on a stale base.
- See [data-model.md](data-model.md) for tables and [algorithms.md](algorithms.md) for the correctness arguments.

## Simulation

A strategy is an ordered list of phases, each a list of typed operations: `AddEntity`, `RemoveEntity`,
`ModifyEntity`, `AddRelationship`, `RemoveRelationship`, `Retarget`, `ModifyRelationship`. Phase *k* is analysed on
`OverlayGraph(base, ops₁…ₖ)` with seeds from phase *k*'s operations only, by the same `analyze_ops` that serves
ordinary assessments. The overlay answers queries for untouched entities straight from the base's precomputed
adjacency. It only merges, sorts and caches adjacency for entities the delta touches. Default strategies (immediate,
phased waves by criticality, parallel run with reconciliation, temporary compatibility adapter) are generated from the
graph. Their assumptions (interface compatibility, behavioural parity) are explicit, user-adjustable and stored with
the result. Custom scenarios are built in the UI or posted as operation lists.

## Ingestion pipeline

1. **Validate:** size limit, extension and content sniffing, zip-bomb guard for DOCX.
2. **Hash:** SHA-256. Bytes identical to the current version are *unchanged*; identical to another file, *duplicate*.
   Neither is reprocessed.
3. **Parse** into normalised text, then into passages with exact character spans; index them in FTS5. Scan for
   instruction-like content: flagged passages are never sent to the model.
4. **Extract:**
   - structured records (CSV and JSON system-of-record files become *confirmed* relationships);
   - conservative prose rules (*inferred*);
   - optionally the model, for passages the rules could not resolve (*inferred (AI)*, validated quote by quote).
5. **Resolve entities:** exact names and aliases match automatically. Near-matches of the same type, and the same
   name with a different type, go to human review.
6. **Commit** one change-set. It closes the previous version's evidence, so only relationships no other source
   supports are retired.
7. **Queue for review:** inferred relationships, conflicts (a negated statement contradicting a recorded
   relationship), hedged statements, unknown names and suspected injections.

## Frontend

React 19 with strict TypeScript, Tailwind 4 and shadcn/ui primitives. Cytoscape draws graphs, Recharts draws charts,
and TanStack Query handles caching, request deduplication and polling. Pages:

- Overview
- Graph explorer
- Data ingestion and review queue
- New assessment (plain language or structured)
- Impact workspace (risk breakdown, impacts with paths, propagation graph, governance, strategies, trace, review and reproduce)
- Implementation planner
- What-if simulation
- History and audit
- Engineering analytics

The UI mirrors permissions for display only; the API enforces them.
