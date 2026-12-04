# Benchmark report

Run with `uv run python -m benchmarks.run` (suites: `scaling`, `simulation`, `ingestion`, `assessments`, `ai`).
Results are written to [`benchmarks/results/`](../benchmarks/results) with environment, sample counts, median and p95,
and are shown on the engineering analytics page.

**Environment:** Apple M5, 10 cores, 16 GB RAM, macOS 26, Python 3.13.14, NetworkX 3.7, SQLAlchemy 2.1.9, SQLite
3.50.4, Ollama 0.40.19 with `qwen2.5:7b` (Q4_K_M). Single process, other applications running. Timings use
`time.perf_counter`; memory is the `tracemalloc` peak of the measured call.

**Baselines** are what an engineer would otherwise write: a full graph copy, a fresh computation, re-ingesting the
corpus, sending all text to the model. Nothing was slowed down to make a comparison look better. The first version of
the simulation baseline was wrong (it analysed an empty change); it was corrected before any number was reported.

## 1. Graph analysis across sizes

Synthetic layered graphs from [`synthetic/generator.py`](../synthetic/generator.py) (seed 7, hub-heavy degree
distribution). Removal of 40 random operational entities and of the 5 most depended-on hubs, default bounds (depth 6,
threshold 0.05, 5,000-entity budget).

| Entities | Relationships | Build | Graph memory | Remove: median / p95 | Mean impacted | Hub removal: median | Hubs hitting the budget | All cycles |
|---|---|---|---|---|---|---|---|---|
| 1,000 | 3,624 | 1 ms | 0.5 MB | 13 / 25 ms | 389 | 25 ms | 0 / 5 | 2 ms |
| 10,000 | 36,519 | 16 ms | 5 MB | 26 / 170 ms | 1,592 | 161 ms | 5 / 5 | 29 ms |
| 50,000 | 180,715 | 118 ms | 32 MB | 29 / 197 ms | 1,633 | 139 ms | 5 / 5 | 308 ms |
| 100,000 | 361,157 | 348 ms | 64 MB | 14 / 145 ms | 1,246 | 138 ms | 5 / 5 | 666 ms |

Cost tracks the size of the impacted region, not the graph. Hub removals in large graphs reach the 5,000-entity
budget; the result is then the exact top 5,000 with a disclosed bound on everything omitted, which is why their cost
plateaus. Single-point-of-failure analysis over the whole graph took 2 ms (1k) and 29 ms (10k); it is memoised per
graph version.

## 2. Delta overlay versus full copy

Replace the most depended-on system with the immediate strategy: add the replacement, retarget every consumer, switch
off the old system. *Delta* analyses a copy-on-write overlay of the shared base. *Full copy* duplicates the base graph
for the scenario and runs the same analysis. Medians of 5 and 3 runs.

| Entities | Operations | Overlay build | Delta | Full copy | Delta memory | Copy memory |
|---|---|---|---|---|---|---|
| 10,000 | 85 | 0.13 ms | 133 ms | 152 ms | 13.5 MB | 16.6 MB |
| 50,000 | 135 | 0.21 ms | 301 ms | 507 ms | 40.0 MB | 60.9 MB |
| 100,000 | 163 | 0.26 ms | 587 ms | 1,080 ms | 75.2 MB | 116.6 MB |

At 100k entities the overlay is 1.8× faster and uses 35% less memory, and the gap grows with graph size. Building the
overlay itself costs under a third of a millisecond: what remains is analysis of the change, which both approaches
share.

### Optimisation driven by measurement

The first fair measurement showed the overlay saving only about 25%:

| Entities | Delta, before | Delta, after | Full copy, before | Full copy, after |
|---|---|---|---|---|
| 10,000 | 179 ms / 19.2 MB | 133 ms / 13.5 MB | 204 ms | 152 ms |
| 50,000 | 717 ms / 72.2 MB | 301 ms / 40.0 MB | 966 ms | 507 ms |
| 100,000 | 1,615 ms / 138.8 MB | 587 ms / 75.2 MB | 2,075 ms | 1,080 ms |

`cProfile` on the 100k case showed propagation taking 0.07 s of 2.9 s. 90% went to recomputing strongly connected
components over the whole graph twice per phase, to find *new* cycles, plus a full edge scan to find cycles among
affected entities. Two changes followed:

1. **Induced arcs from local adjacency:** for a node set, read only those nodes' edges instead of scanning every edge.
2. **New cycles only where they can exist:** a cycle that did not exist must pass through an added relationship
   (u → v), so components are computed on the region reachable from v that can reach u.

Both are property-tested against the full recompute. The remaining delta time at 100k is mostly that region: the
synthetic graph is hub-heavy and very cyclic, so it is large. Real organisational graphs should be smaller there.

## 3. Ingestion

SYNTHETIC demo corpus: 41 documents (13 CSV, 3 JSON, 10 PDF, 2 DOCX, 8 TXT, 5 Markdown), rule-based extraction.

| Mode | Samples | Median | p95 |
|---|---|---|---|
| Full corpus into a fresh database | 3 | 423 ms | 679 ms |
| One edited document | 10 | 6.5 ms | 7.7 ms |
| Identical re-upload, per file | 41 | 0.18 ms | 0.23 ms |

Ten edits of one document created exactly ten jobs; re-uploading all 41 unchanged documents created none. Only the
edited document's evidence changes; relationships other documents support survive (tested).

## 4. Stored results and API latency

Demo graph (107 entities, 264 relationships), AI off. *Fresh* runs impact, risk, plan and policy checks and stores the
result. *Stored* is the same request on the same graph version and configuration. HTTP numbers use the in-process
test client, so they exclude network time but include routing, authentication, validation and serialisation.

| Request | Samples | Median | p95 |
|---|---|---|---|
| Fresh assessment (service) | 25 | 3.44 ms | 7.85 ms |
| Stored result reused (service) | 25 | 0.45 ms | 0.67 ms |
| `POST /api/assessments` first | 1 | 10.5 ms | — |
| `POST /api/assessments` repeat (stored) | 50 | 1.83 ms | 2.07 ms |
| `GET /api/assessments/{id}` | 50 | 1.55 ms | 1.73 ms |
| `GET /api/graph` | 30 | 1.36 ms | 1.52 ms |
| `GET /api/dashboard` | 30 | 1.71 ms | 1.93 ms |

The sub-200 ms target for cached responses is met by two orders of magnitude at this scale. At this graph size even
fresh analysis is fast; reuse matters more for reproducibility, and for the AI sections it lets the system skip
entirely.

## 5. Graph-only versus hybrid execution

Same change assessed with AI off and with AI forced on (policy review + narrative), warm model, one inference at a
time.

| Change | Graph only | Hybrid | Model calls | Prompt / completion tokens |
|---|---|---|---|---|
| Policy change | 9.1 ms | 32.4 s | 2 | 1,386 / 760 |
| Interface change | 13.3 ms | 34.7 s | 2 | 1,311 / 774 |
| Removal | 11.5 ms | 50.0 s | 2 | 1,627 / 1,091 |

AI is three to four orders of magnitude slower than the deterministic analysis. That is why the planner runs it only
when needed, never blocks on it, memoises it by content, and shows deterministic results first.

## 6. Relevant versus full context

One policy review (shortening the retention policy), with the passages retrieval selected for the governing items in
scope versus every prose passage in the corpus.

| Context | Passages | Prompt tokens | Completion tokens | Latency | Findings |
|---|---|---|---|---|---|
| Relevant (retrieved) | 8 | 466 | 291 | 14.9 s | 2 |
| Full corpus | 99 | 2,406 | 131 | 11.4 s | 1 |

Retrieval cut the prompt 5.2×. Latency did not fall: on this machine generation dominates, and the full-context
answer was shorter and found less (one obligation instead of two). At this corpus size, the case for retrieval is
answer quality and keeping irrelevant or flagged text away from the model, not speed. On a real corpus the full
context would not fit the 4k–16k context window at all.

## Load and concurrency

`backend/tests/api/test_api.py` sends six identical assessment requests concurrently and checks that exactly one
assessment is created. `backend/tests/persistence/test_graph_store.py` runs six writer threads × 10 commits and checks
that there are 60 versions with no lost updates. A dedicated load test (Locust or similar) was not run; the API
latencies above are per-request, not under sustained concurrent load.
