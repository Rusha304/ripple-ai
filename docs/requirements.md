# Requirements and acceptance criteria

Ripple AI answers one question before an enterprise change is made: *what else moves if we do this, why, how sure are we, and what is the safest way to do it?*

Every requirement below has an identifier that tests, the checklist and the evaluation report refer to.

## Functional requirements

| ID | Requirement |
|---|---|
| FR-1 | Maintain a versioned, directed knowledge graph of typed entities and typed relationships with criticality, strength, verification status, evidence and timestamps. |
| FR-2 | Create, edit, delete, search and filter entities and relationships. Every mutation produces a new graph version and an audit record. |
| FR-3 | Ingest PDF, DOCX, CSV, JSON and plain-text files: validate, hash, de-duplicate, extract, resolve entities, attach evidence to source passages. |
| FR-4 | Re-ingesting a changed document updates only what that document supports. A relationship survives while any other live evidence supports it. |
| FR-5 | Ambiguous entity matches, conflicting claims, new entities proposed from prose and inferred relationships go to a human review queue. Nothing is merged silently. |
| FR-6 | Compute the impact of a proposed change deterministically: directly and indirectly impacted entities, supporting paths, departments, processes, relevant policies and contracts, stakeholders, approvals, cycles and single points of failure. |
| FR-7 | Propagation is change-specific. Removing a system, changing its interface, changing its behaviour, changing a policy and changing ownership travel different relationships and produce different result sets. |
| FR-8 | Produce a configurable risk score with a factor-by-factor breakdown. Severity and evidence confidence are separate. Missing inputs widen the interval; they never count as zero. |
| FR-9 | An adaptive planner chooses the minimum workflow for each request and records which operations ran, which were skipped and why. |
| FR-10 | AI is used for interpretation, extraction, policy reading, explanation and recommendations only. Every AI finding is validated against the graph and the cited passages and labelled supported, inferred or unsupported. |
| FR-11 | Simulate alternative strategies as deltas over a specific base graph version and compare them. The base graph is never modified. |
| FR-12 | Generate a dependency-ordered implementation plan with prerequisites, approvals, mitigations, checkpoints, rollback conditions and open questions. Graph-derived items are distinguishable from AI recommendations. |
| FR-13 | Assessments can be reviewed, approved or rejected with comments. The application never executes a change. |
| FR-14 | Any stored assessment can be reproduced from its graph version and configuration snapshot and compared byte-for-byte. |
| FR-15 | Authentication with administrator, analyst and reviewer roles enforced by the backend. |
| FR-16 | An engineering analytics view shows measured latency, AI usage, cache use, ingestion statistics, evaluation results and execution traces. Nothing on it is hardcoded. |
| FR-17 | Everything deterministic keeps working when the model server is unreachable. |

## Non-functional requirements

| ID | Requirement | Target (not a claim) |
|---|---|---|
| NFR-1 | Deterministic results are byte-identical across processes and load orders. | 100 % on fixtures |
| NFR-2 | Deterministic graph fixtures correct. | 100 % |
| NFR-3 | Dependency discovery precision and recall on evaluation data. | ≥ 95 % each |
| NFR-4 | Citation references valid for findings marked verified. | 100 % |
| NFR-5 | Base graph mutations during simulation. | 0 |
| NFR-6 | Identical documents reprocessed. | 0 |
| NFR-7 | Test coverage of deterministic business logic. | ≥ 90 % |
| NFR-8 | Stored-result API responses. | < 200 ms |
| NFR-9 | Bounded execution: every traversal, retry, LLM call and request has an explicit limit that is disclosed when hit. | — |
| NFR-10 | Runs on a laptop without a GPU, without paid services, with at most two start commands. | — |
| NFR-11 | Uploaded content is treated as data. No document text can cause an action, a query or a command. | — |

## Acceptance criteria

A release is acceptable when an automated end-to-end run and a manual pass both show a user can:

1. Launch the application locally.
2. Explore the synthetic enterprise.
3. Upload and process documents.
4. Inspect extracted entities, relationships and evidence.
5. Submit a proposed change.
6. See direct and indirect impacts.
7. Inspect the exact supporting paths.
8. Review an explained risk score and its evidence.
9. Compare several implementation strategies.
10. Generate a dependency-aware implementation plan.
11. Review and approve an assessment.
12. Revisit earlier assessments and the audit history.
13. Inspect measured performance and evaluation metrics.
14. Keep using deterministic analysis with the model unavailable.

## Pinned definitions

These are fixed before the engine is written, so tests and ground truth mean the same thing.

- **Edge direction.** `A —TYPE→ B` reads "A TYPE B": `A DEPENDS_ON B` means A needs B.
- **Changed entity.** An entity named in the change request. It is never reported as impacted by its own change.
- **Impacted.** Reached from a changed entity by at least one applicable rule with a score at or above the cut-off.
- **Direct.** Reachable by a single applicable rule from a changed entity, whichever path is strongest.
- **Indirect.** Impacted and not direct.
- **At risk if unmitigated.** What would be hit next if a directly obligated entity (a consumer of a changed interface, a governed entity under a changed policy) is not adapted. Reported as a separate tier.
- **Score.** The largest product of rule coefficients and edge strengths over any rule-valid route of bounded length. A heuristic ordering, not a probability.
- **Unknown strength.** Counts as full strength when deciding who is impacted, and is flagged. It lowers evidence confidence only.
- **Evidence confidence.** How much of a finding rests on confirmed versus inferred, conflicting or assumed inputs. Independent of severity.
