# Evaluation methodology and results

Run with `uv run python -m evaluation.run [--ai qwen2.5:7b --ai qwen3:4b]`. Results are written to
[`evaluation/results/`](../evaluation/results) and shown on the engineering analytics page. Every number below comes
from those files (Apple M5, 16 GB, December 2026).

## Datasets

| Set | Contents | Role |
|---|---|---|
| **Development**: `evaluation/dev/demo_relations.json` | Per-document ground truth for the 41 synthetic demo documents, generated with them from the same spec. Each prose sentence lists the relationships it states, negates or only hedges. | Used while writing the extraction rules. Not a fair test of them. |
| **Held-out**: `evaluation/heldout/` | A different fictional organisation (a clinic network): an inventory CSV, four prose documents, hand annotations (required, optional and must-not relationships), and six change scenarios labelled by reasoning about the business. | Written and **hash-frozen** (`MANIFEST.sha256`, committed before any extraction or engine code existed). The harness refuses to run if any file changed. Never used to tune rules. |
| **Engine fixtures** | Hand-computed small graphs (`backend/tests/engine/test_fixtures.py`) plus a brute-force oracle over random graphs. | Correctness of deterministic code. |

**Limitation:** one person wrote the demo corpus, the held-out documents and the annotations. A held-out set written
and annotated by someone else would be a stronger test. Semantic AI claims are checked mechanically and against a small
manual annotation, not by another model.

## Metrics

- **Extraction:** precision, recall and F1 of relationships extracted from prose. *Exact* requires the same type;
  *family* treats depends-on / uses / reads-from as one family and governed-by / constrained-by as another.
  *Optional* annotations count as neither hit nor miss. *Must-not* annotations (negated or hedged statements) count
  violations.
- **Dependency discovery:** the whole graph built by ingestion against everything the documents state.
- **Impact accuracy:** the engine's affected set against human labels. *Marginal* labels count as neither. Two
  readings: everything reported, and only findings at or above 0.50.
- **Citation validity:** each live evidence row resolves to an existing passage of an existing document version, and
  the quote is contained in it.
- **Structured output validity:** model calls whose output matched the schema on the first attempt, and failures after
  the corrective retry.
- **Unsupported claim rate:** the validator's *unsupported* labels over all factual AI statements (narrative claims,
  summary, policy findings; recommendations excluded).

## Results

### Extraction from prose

| Dataset | Extractor | Precision | Recall | F1 |
|---|---|---|---|---|
| development | rules | 0.986 | 0.932 | 0.958 |
| development | rules + qwen2.5:7b | 0.986 | 0.945 | 0.965 |
| development | rules + qwen3:4b | 0.958 | 0.945 | 0.952 |
| **held-out** | rules | **0.920** | **0.767** | **0.836** |
| held-out | rules + qwen2.5:7b | 0.920 | 0.767 | 0.836 |
| held-out | rules + qwen3:4b | 0.852 (family: 0.926) | 0.767 (family: 0.833) | 0.807 (family: 0.877) |

No negated or hedged statement became a relationship, in any configuration. The model only sees passages where rules
found two or more entities but no relationship, so its contribution is small by design. The held-out misses are
phrasings the rules do not attempt:

- a subject named only through a role ("the Billing Operations process that…");
- *during*, *delivers to* and *needs … to* constructions;
- a sentence that only names one entity and refers to the other by context.

### Dependency discovery

| Dataset | Scope | Precision | Recall |
|---|---|---|---|
| demo enterprise | all relationships (265 expected) | 0.996 | 0.992 |
| demo enterprise | operational dependencies (126) | 0.992 | 0.984 |
| held-out | all relationships (30) | 0.920 | 0.767 |

The planted contradiction (a meeting note saying a dependency was removed) was flagged *conflicting* and sent to
review: 1 of 1. The ≥ 95% target is met on the development corpus and **missed on the held-out set**.

### Impact accuracy against human judgement (held-out)

| Scenario | All reported (P / R) | Material ≥ 0.50 (P / R) |
|---|---|---|
| HO-1 Decommission the Message Broker | 0.92 / 1.00 | 1.00 / 0.82 |
| HO-2 Change the Claims Engine interface | 0.83 / 1.00 | 1.00 / 0.80 |
| HO-3 Revise the retention policy | 0.71 / 1.00 | 1.00 / 0.40 |
| HO-4 Terminate the clearinghouse vendor | 1.00 / 1.00 | 1.00 / 1.00 |
| HO-5 Dissolve IT Services | 1.00 / 1.00 | 1.00 / 1.00 |
| HO-6 Remove the Patient Master Index | 0.20 / 1.00 | 1.00 / 1.00 |
| **Total** | **0.73 / 1.00** | **1.00 / 0.81** |

Nothing a person would flag was missed. Tier assignment (impacted versus at-risk) agreed with the labels for every
correctly found entity. The errors are informative:

- **Eligibility Service (HO-1, HO-2, HO-3).** It is flagged through the vendor *integration*: the export integrates
  with the vendor, which the eligibility check depends on. Integration impact propagates as availability in both
  directions, which over-states it here. I anticipated this when writing the labels and did **not** change the rules
  afterwards, because that would tune to the held-out set. The candidate fix is to convert impact arriving through an
  integration into data impact at the partner; it is listed in [limitations](limitations.md).
- **HO-6.** Eight low-scoring data effects spread through the records system. A person calls them marginal or
  irrelevant. Every one of them is below 0.50, so the material reading has perfect precision.

### Engineering targets

| Check | Measured | Target | Status |
|---|---|---|---|
| Deterministic fixtures and oracle properties | 38/38 tests (1,000 random graphs against the oracle) | 100% | met |
| Reproducibility | 1 distinct result hash across 3 processes with different hash seeds | identical | met |
| Citation validity, confirmed relationships | 300/300 | 100% | met |
| Citation validity, all live evidence | 317/317 | 100% | met |
| Simulation isolation | 0 base mutations in 20 strategy runs | 0 | met |
| Reprocessing identical documents | 0 jobs for 41 re-uploads | 0 | met |
| Failure recovery | interrupted ingestion recovered; deterministic analysis with no model | recover | met |
| Risk calculation | matches an independent hand calculation | exact | met |
| Coverage of deterministic packages | 93.6% of 1,877 statements (backend overall 82.7%) | ≥ 90% | met |
| Structured output validity, qwen2.5:7b | 6/6 valid on first attempt | valid | met |
| Structured output validity, qwen3:4b | 6/6 valid on first attempt | valid | met |
| Unsupported factual claims, qwen2.5:7b | 6/22 (27%); 15 inferred, 1 supported | low and labelled | measured |
| Unsupported factual claims, qwen3:4b | 7/22 (32%); 9 inferred, 6 verified | low and labelled | measured |
| Policy findings against manual annotation, qwen2.5:7b | 1/2 expected obligations found and supported | all | **missed** |
| Policy findings against manual annotation, qwen3:4b | 0/2 | all | **missed** |

The AI numbers say what the design assumes: small local models are useful for wording and for surfacing candidate
obligations, but a quarter to a third of their factual statements do not survive mechanical checks. Ripple therefore
shows every statement with its label and keeps all numbers, paths and plans deterministic. The deterministic policy-
period check found the planted seven-year versus ten-year retention conflict independently of the model.

### Model choice

`qwen2.5:7b` is the default ([ADR 0005](adr/0005-local-model-and-model-choice.md)). On the development set it
matched or beat `qwen3:4b` on extraction precision, had fewer unsupported claims, found more of the annotated
obligations, and ingested faster on this machine. The held-out set was reported for both models but was not used to
choose.
