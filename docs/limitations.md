# Known limitations and scaling strategy

## Accuracy

- **Held-out extraction recall is 0.77.** The prose rules are conservative by design: precision 0.92, and no negated
  or hedged statement ever became a link. They miss role-based subjects ("the Billing Operations process that…"),
  some verb constructions, and relationships spread across sentences. The model step barely helps because it only
  sees passages where rules found two entities and no link.
  *Next step:* send passages with a single entity mention plus their neighbours to the model, and measure on a
  new held-out set.
- **Integration impact is over-stated.** INTEGRATES_WITH propagates availability both ways. A partner degraded by its
  counterparty then degrades everything that depends on the partner (the Eligibility Service false positive in the
  held-out scenarios). *Candidate fix:* impact arriving through an integration becomes data impact at the partner.
  It is deliberately not applied yet, because it was identified on held-out data; it needs a fresh evaluation set.
- **Low-score data effects are noisy.** Everything reported has precision 0.73 against human labels; findings ≥ 0.50
  have 1.00. The UI sorts by score and distinguishes material findings, but a stricter default threshold for data
  effects may suit some organisations.
- **Coefficients are heuristics.** Propagation coefficients and risk weights are documented, configurable and
  versioned, but not calibrated against incident history. The risk index ranks and explains; it is not a
  probability.
- **The AI layer is weak on small local models.** 27–32% of factual AI statements were labelled *unsupported*, and
  policy-review recall against a manual annotation was 0–1 of 2. Labels make this visible; they do not fix it. The
  validator also has blind spots:
  - it checks that a number appears in the deterministic results, not that the model attributed it to the right
    thing;
  - "supported" means lexical overlap with a real passage, not logical entailment.
- **One author for all evaluation data.** The demo corpus, held-out documents and annotations were written by the
  same person.

## Product scope

- **Analysis only.** Ripple assesses and plans changes; it never executes them, and it does not integrate with change
  management or CMDB tools.
- **Redundancy is a declared attribute.** There are no alternative-provider groups ("either of these two payment
  gateways"), so failover must be expressed through redundancy and strength.
- **Simulation covers replacements.** Default strategies exist for replacements; other kinds of change can be
  simulated as custom scenarios through the API, but the UI builder targets replacements.
- **Policy conflict checks only compare durations.** The deterministic check covers numeric periods (retention,
  deletion, notification). Other contradictions rely on the AI review.
- **English only, no OCR.** Documents must be text-based English; scanned PDFs extract nothing.
- **Frontend tests.** Only end-to-end tests (Playwright) cover the frontend; there are no component unit tests.

## Engineering

- **Single writer.** SQLite serialises writes; ingestion uses one worker thread. Sustained concurrent editing by many
  users was not load-tested.
- **Pure Python search.** Analysis at 100k entities takes 14–145 ms, plus about 0.6 s for cycle checks when
  simulating a hub replacement in a very cyclic graph. It is adequate for organisational graphs, not for millions of
  entities.
- **Synthetic data.** All demo and benchmark data are synthetic; real organisational graphs will have different
  degree and cycle structure.
- **AI execution.** AI runs in-process on a background thread. If the process stops mid-run, that assessment's AI
  section stays *pending* (the deterministic result is unaffected); there is no resume.

## Scaling strategy

| Signal | Move |
|---|---|
| Several concurrent writers, multiple app instances, or a need for replicas and point-in-time recovery | Implement the repository protocols ([`persistence/interfaces.py`](../backend/ripple/persistence/interfaces.py)) on **PostgreSQL**. Interval versioning maps one-to-one (partial unique indexes and range predicates are native). FTS5 becomes `tsvector` with GIN indexes. Change-sets keep the same stale-base check under `SERIALIZABLE` or advisory locks. |
| Graphs beyond ~1M entities, or many traversals per second | Keep the engine's `GraphView` contract and put a compact in-memory adjacency (arrays of integer ids) behind it, or move hot paths to Rust/C via PyO3. A **graph database** (Neo4j, Memgraph) pays off mainly for ad-hoc multi-hop queries by users. Ripple's propagation is a custom best-first search, so it would still run in application code over a fetched subgraph. |
| Large document volumes | Move ingestion jobs to a queue with several workers; the job table, idempotent change-sets and stale-base retries already make this safe. Add embedding retrieval behind the retriever interface if evaluation shows lexical retrieval missing relevant passages. |
| Bigger or faster models | Point `RIPPLE_OLLAMA_URL` and `RIPPLE_MODEL` at a GPU host. The memo cache keys on the model digest, so changing models never reuses stale answers. |
| Multi-tenancy | Add a tenant id to every identity table and to cache keys; enforce it in the repositories. |

Microservices are not on this list. Nothing measured so far needs them.
