# ADR 0007: Provenance-anchored lexical retrieval; no embeddings yet

**Status:** accepted

## Context

AI tasks need the passages relevant to the entities in scope, without sending the corpus.

## Decision

Retrieve, in priority order:

1. the governing item's own source document (matched by title);
2. passages already linked as evidence to the entities' relationships;
3. SQLite FTS5 BM25 matches on the entity names.

Order the results canonically, cap them by count and characters, and exclude passages flagged for instruction-like
text. Sentence-transformer embeddings were **not added**: provenance already pins most relevant passages, and adding a
heavy dependency without a measured gap would contradict the brief.

## Consequences

- Retrieval cut a policy-review prompt from 2,406 to 466 tokens. The relevant-context answer found more obligations
  than the full-context one (2 versus 1); see [benchmarks](../benchmarks.md#6-relevant-versus-full-context).
- Paraphrased mentions that share no words with an entity name are missed. Measure recall of retrieval on a labelled
  set before adding embeddings behind the same interface.
