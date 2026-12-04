# Ripple

**Organisational change impact intelligence.** Ripple maps how an organisation's systems, processes, policies,
contracts, vendors and teams depend on each other. It then answers, before a change is made: *what else moves if we
do this, why, how sure are we, and what is the safest way to do it?*

Ripple is a local-first application: one Python process, one SQLite file and one React app, with an optional local
model served by Ollama. It needs no paid services and no GPU. All analysis is deterministic and reproducible. The model
adds interpretation and explanation, every AI statement is validated and labelled, and everything works without the
model.

> All bundled organisational data is **synthetic** (a fictional company, *Kestrel Ridge Retail*).

---

## What it does

| You ask | Ripple does | Model needed? |
|---|---|---|
| *Which systems depend on the Billing API?* | Graph query with paths | No |
| *Decommission the Message Bus* | Change-specific impact propagation, explainable risk, dependency-ordered plan | No |
| *Shorten the retention policy to five years* | Compliance propagation, policy-period conflict check, then AI reading of the policy text with verified quotes | Only for the reading |
| *Replace the legacy billing system* | All of the above plus four implementation strategies simulated on copy-on-write overlays | Only for the explanation |
| The same question again on an unchanged graph | Returns the stored, byte-identical result | No |

The five engineering centrepieces:

1. **Adaptive execution planner** ([`planner/`](backend/ripple/planner), [`services/assessments.py`](backend/ripple/services/assessments.py)).
   Rules route each request first. The planner selects the minimum set of operations, explains every selected and
   skipped step in an execution trace, reuses stored results, and runs AI only when it adds something, under a time
   and call budget.
2. **Incremental, versioned knowledge graph with provenance** ([`persistence/graph_store.py`](backend/ripple/persistence/graph_store.py)).
   Each entity and relationship row is valid from one graph version until it is replaced. Evidence is append-only, and
   a change-set is rejected if the graph moved on underneath it. A relationship lives exactly as long as some document
   or person supports it.
3. **Deterministic, explainable impact engine** ([`graph/`](backend/ripple/graph)).
   Change-specific propagation over typed channels, run as a best-first search whose depth bound is exact. Integer
   arithmetic keeps results byte-reproducible, and the engine is checked against a brute-force oracle.
4. **Evidence-grounded AI with output validation** ([`ai/`](backend/ripple/ai)).
   Model output is schema-constrained and memoised by content. Every claim is checked against entities, paths,
   numbers and verbatim quotes, then labelled *verified*, *supported*, *inferred* or *unsupported*.
5. **Isolated, delta-based simulation** ([`simulation/`](backend/ripple/simulation), [`graph/overlay.py`](backend/ripple/graph/overlay.py)).
   Strategies are sequences of typed graph operations applied to a copy-on-write overlay of one graph version, and
   the base graph is proven unchanged.

## Quick start

Requirements: Python 3.13 with [uv](https://docs.astral.sh/uv/), Node 22+ with pnpm. Optional:
[Ollama](https://ollama.com) with `qwen2.5:7b` for the AI features.

```bash
uv sync && (cd frontend && pnpm install && pnpm build)
```

```bash
uv run uvicorn ripple.api.app:app --port 8000
```

Open <http://localhost:8000>. On first start Ripple ingests the 41 synthetic demo documents through the normal
pipeline (about a second) and creates three local accounts. Their generated password is written to
`var/demo-credentials.txt`; set `RIPPLE_DEMO_PASSWORD` before the first start to choose it instead.

| Account | Can |
|---|---|
| `analyst` | explore, upload, curate the review queue, assess, simulate |
| `reviewer` | approve or reject assessments, read the audit trail, curate |
| `admin` | everything |

AI features (optional):

```bash
ollama pull qwen2.5:7b && ollama serve
```

Without Ollama, the header shows *AI unavailable* and every deterministic feature works unchanged.

For frontend development with hot reload, run `pnpm dev` in `frontend/` (port 5173, proxies `/api` to port 8000).
Docker is not required. Configuration is via `RIPPLE_*` environment variables ([`settings.py`](backend/ripple/settings.py)).

## Measured results

All on an Apple M5, 10 cores, 16 GB, Python 3.13, single process. Full method and tables:
[`docs/benchmarks.md`](docs/benchmarks.md) and [`docs/evaluation.md`](docs/evaluation.md).

| Target from the brief | Measured | Status |
|---|---|---|
| 100% correctness on deterministic graph fixtures | 38/38 fixture and property tests, including 1,000 random graphs against a brute-force oracle | met |
| 100% valid citations for verified findings | 300/300 evidence rows for confirmed relationships resolve to a passage containing the quote | met |
| ≥ 95% dependency discovery precision and recall | demo enterprise **0.996 / 0.992**; held-out organisation **0.92 / 0.77** | met on demo, **missed on held-out** |
| Zero base-graph mutations in simulation | 0 across 20 strategy runs, checked by fingerprint | met |
| Zero reprocessing of identical documents | 0 jobs for 41 re-uploads | met |
| ≥ 90% coverage of deterministic logic | 93.6% (whole backend 82.7%) | met |
| Sub-200 ms cached API responses | stored-result POST 1.8 ms median, 2.1 ms p95 (in-process) | met |

Other measurements:

- **Held-out impact accuracy** (6 human-labelled scenarios): recall **1.00**. Precision 0.73 over everything reported;
  1.00 for findings scored ≥ 0.50 (recall 0.81 for those).
- **Scale:** removing a random system in a 100,000-entity, 361,000-relationship synthetic graph takes 14 ms median and
  145 ms p95; hub removals 138 ms median.
- **Simulation:** replacing a hub on that graph takes 0.59 s on the overlay, against 1.08 s by duplicating the graph,
  and uses 75 MB against 117 MB.
- **Incremental ingestion:** one edited document takes 6.5 ms, against 423 ms for re-ingesting the whole corpus.
- **AI:** graph-only assessments take 9–13 ms; with policy review and narrative on qwen2.5:7b, 32–50 s. Model output
  was 100% schema-valid on the first attempt. The validator labelled 27% of factual AI statements *unsupported* and
  showed them as such.

## Documentation

| | |
|---|---|
| [Architecture](docs/architecture.md) | modules, request flow, diagrams |
| [Data model and graph schema](docs/data-model.md) | tables, entity and relationship types, propagation semantics |
| [Algorithms and complexity](docs/algorithms.md) | propagation, bounds, SPOF, cycles, overlay, correctness arguments |
| [API](docs/api.md) | endpoints and the role each needs (live OpenAPI at `/docs`) |
| [Evaluation methodology and results](docs/evaluation.md) | datasets, metrics, held-out protocol, failures |
| [Benchmark report](docs/benchmarks.md) | method, environment, results, the optimisation the profiler drove |
| [Security and reliability](docs/security.md) | threat model, controls, failure handling |
| [Limitations and scaling](docs/limitations.md) | what is not done, when to move to PostgreSQL or a graph database |
| [Demo walkthrough](docs/demo-walkthrough.md) | a ten-minute tour of the flagship scenario |
| [Requirements](docs/requirements.md) · [Checklist](docs/CHECKLIST.md) · [ADRs](docs/adr) | |

## Repository layout

```
backend/ripple/   domain · graph · risk · planning · simulation · planner · ai · ingestion · retrieval
                  persistence · services · telemetry · api
backend/tests/    unit, property, integration, concurrency, security and API tests (pytest + Hypothesis)
frontend/         React 19 + TypeScript (strict), Tailwind, shadcn/ui, Cytoscape, Recharts, TanStack Query
frontend/e2e/     Playwright journey covering every acceptance criterion
config/           propagation rules, engine bounds, risk weights (versioned and hashed into results)
synthetic/        the demo enterprise spec, its document builder, and a scalable graph generator
evaluation/       frozen held-out set, development ground truth, harness, results
benchmarks/       benchmark harness and results
docs/             documentation and architecture decision records
```

## Development

```bash
uv run pytest
```

```bash
uv run ruff check backend && uv run mypy
```

```bash
cd frontend && pnpm typecheck && pnpm test:e2e
```

```bash
uv run python -m evaluation.run --ai qwen2.5:7b
```

```bash
uv run python -m benchmarks.run
```

```bash
uv run python -m synthetic.build_demo
```

The last three record measured results and regenerate the demo documents (byte-for-byte reproducible).

CI ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) runs lint, strict types, the test suite with coverage,
the deterministic evaluation, the reproducibility check of the demo documents, and the end-to-end journey.
