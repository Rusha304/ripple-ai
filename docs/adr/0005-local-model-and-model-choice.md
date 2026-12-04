# ADR 0005: Local inference through Ollama; qwen2.5:7b by default

**Status:** accepted

## Context

The brief rules out paid APIs and requires the product to work on a laptop without a GPU. AI is useful here for
interpreting free text, reading policy text and writing explanations. It is not useful, and not allowed, for
computing impacts, scores or plans.

## Decision

- Call Ollama's `/api/chat` with a JSON schema in `format`, temperature 0, a fixed seed, and `think: false` for
  models that support thinking.
- Use one inference at a time, with timeouts, one corrective retry and a circuit breaker.
- Memoise by SHA-256 of the rendered request plus the model **digest**, not the tag, so a re-pulled model never
  reuses old answers.

Two models were measured on this machine (Apple M5, 16 GB) on the development set and reported on the held-out set:

| | qwen2.5:7b (4.7 GB) | qwen3:4b (2.5 GB) |
|---|---|---|
| Extraction precision / recall (development) | 0.986 / 0.945 | 0.958 / 0.945 |
| Schema-valid on first attempt | 6/6 | 6/6 |
| Unsupported factual statements | 27% | 32% |
| Annotated obligations found | 1/2 | 0/2 |
| Ingestion wall time (development corpus) | 6.3 s | 9.7 s |

**Default: `qwen2.5:7b`** (`RIPPLE_MODEL` overrides it).

## Consequences

- AI quality is limited by small local models; every statement is validated and labelled (see
  [evaluation](../evaluation.md)).
- Memory: about 5 GB for the model alongside the app, the browser and the dev tools on a 16 GB machine.
- The product is fully usable with the model off.
