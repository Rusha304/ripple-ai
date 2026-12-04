# Data model and graph schema

## Entities

| Type | Class | Examples in the demo |
|---|---|---|
| `department`, `team` | org | Finance, Billing Platform Team |
| `system`, `application`, `api`, `database`, `data_pipeline` | operational | Legacy Billing System, Billing API, Finance ETL Pipeline |
| `process`, `financial_operation` | operational | Invoicing, Customer Refunds |
| `vendor` | operational | Paylance Payments |
| `policy`, `contract`, `compliance_requirement` | governance | Refund Approval Policy, Enterprise Customer Billing SLA, SOX Financial Controls |

Every entity has:

- a name and aliases;
- criticality (`low`–`critical`, or not recorded);
- redundancy (`none`, `partial`, `full` or `unknown`);
- free attributes. The ones the engine reads are `customer_facing`, `data_classification`, `revenue_per_day_usd`
  and `penalty_per_day_usd`.

## Relationships

Direction reads as a sentence: `A DEPENDS_ON B` means *A needs B*.

| Type | Meaning | Impact flows | Changed interface obliges |
|---|---|---|---|
| `DEPENDS_ON` | A needs B to work | B → A: availability ×1.0, data ×0.6 | A (×0.9) |
| `USES` | A uses B | B → A: availability ×0.9, data ×0.5 | A (×0.7) |
| `READS_FROM` | A reads data from B | B → A: availability ×0.9, data ×0.8 | A (×0.9) |
| `WRITES_TO` | A writes data into B | A → B: data ×0.8; B → A: availability ×0.3 (losing a sink is not an outage) | A (×0.8) |
| `INTEGRATES_WITH` | two-way exchange | both ways: availability ×0.6, data ×0.6 | the other end (×0.8) |
| `PROVIDES_SERVICE_TO` | A delivers a service to B | A → B: availability ×1.0, data ×0.6 | B (×0.9) |
| `OWNED_BY` | B (team or department) owns A | ownership label on A when B changes; compliance obligations pass from an owner to what it owns (×0.8, ≤ 3 hops) | — |
| `GOVERNED_BY` | A falls under policy B | compliance label on A when B changes | — |
| `CONSTRAINED_BY` | A is bound by contract or requirement B | compliance label on A when B changes | — |
| `REQUIRES_APPROVAL_FROM` | changes to A need B's sign-off | ownership label on A when B changes; B appears as a required approver | — |

Coefficients live in [`config/propagation_rules.json`](../config/propagation_rules.json). They are validated at load
and hashed into every result. They are documented heuristics for ranking, not probabilities.

Each relationship has:

- strength (0–1 or unknown);
- criticality;
- a verification status: `confirmed` (from a system-of-record file or confirmed by a person), `inferred_rule`,
  `inferred_ai` or `conflicting`;
- a *manually confirmed* flag;
- its evidence;
- creation and modification versions and timestamps.

## Impact channels and tiers

| Channel | Propagates | Seeded by |
|---|---|---|
| Availability | yes | removing an operational entity; a removed relationship (its own rule) |
| Data | yes | a behaviour change; a replacement's parity gap; a writer's outage reaching a store |
| Interface (`CONTRACT`) | one hop | an interface change; retargeting a relationship to a less compatible provider |
| Compliance | one hop (plus owner scope) | a policy, contract or requirement change or removal |
| Ownership | one hop | an organisational change or removal |

Findings are reported in two tiers that never mix:

- **impacted:** reached by the change itself;
- **at risk if unmitigated:** reached if the directly obliged entities do not adapt. Interface obligations carry
  forward as availability ×0.5, compliance obligations as data ×0.5.

## Tables

```mermaid
erDiagram
  graph_versions ||--o{ entity_versions : "valid_from / valid_to"
  entities ||--o{ entity_versions : has
  entities ||--o{ relationships : "source / target"
  relationships ||--o{ relationship_versions : has
  relationships ||--o{ evidence : "supported or refuted by"
  documents ||--o{ document_versions : has
  document_versions ||--o{ passages : split_into
  passages ||--o{ evidence : cited_by
  document_versions ||--o{ ingestion_jobs : processed_by
  document_versions ||--o{ review_items : raised
  change_requests ||--o{ assessments : assessed_as
  config_snapshots ||--o{ assessments : configured
  assessments ||--o{ assessment_reviews : reviewed
  users ||--o{ sessions : has
```

| Table | Purpose | Notes |
|---|---|---|
| `graph_versions` | one row per committed change-set | base version, actor, kind, reason, touched ids, summary |
| `entities` / `entity_versions` | identity + attribute history | partial unique index: one current row per entity |
| `relationships` / `relationship_versions` | identity (unique source, target, type) + history | same partial unique index |
| `entity_redirects` | merge history | old id → surviving id at a version |
| `evidence` | append-only support or refutation | document version, passage, span, quote, method, polarity, validity window |
| `documents` / `document_versions` / `passages` | source text | SHA-256 per version; passages carry spans and their own hash |
| `passages_fts` | FTS5 index | written in the same transaction as the passages |
| `review_items` | human review queue | partial unique index on an open dedupe key, so re-ingestion never duplicates items |
| `ingestion_jobs` | persisted stage and status | interrupted jobs are marked at startup and can be re-run |
| `change_requests` / `assessments` | assessments and their results | unique (request hash, graph version, config hash, engine version) = the stored-result cache |
| `config_snapshots` | content-addressed configuration | the exact rules, bounds and weights behind a result |
| `assessment_reviews` | approvals, rejections, comments | optimistic concurrency on the assessment's row version |
| `simulations` | saved scenarios and results | optimistic concurrency on edit |
| `audit_log` | every security-relevant action | append-only, enforced by database triggers |
| `users` / `sessions` | accounts, hashed session tokens | scrypt password hashes; only SHA-256 of tokens is stored |
| `metrics` | measured latencies and counts | written in batches by a background thread |
| `llm_cache` | model output memo | keyed by SHA-256 of the rendered request and the model digest; only schema-valid responses are stored |

## Identifiers

- **Entity ids** are slugs of their first name (`legacy-billing-system`), de-duplicated with a suffix.
- **Relationship ids** are `r-` plus 12 hex characters of SHA-256(`source|target|type`). The same relationship
  asserted by another document, or re-asserted after retirement, gets the same id.
- **Passage ids** are `p<document version>-<index>`.
