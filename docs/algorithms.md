# Algorithms and complexity

Notation: *V* entities, *E* relationships, *D* maximum depth (default 6), *C* = 2 propagating channels, *K*
critical processes, *k* the entity budget (default 5,000).

## 1. Change-specific propagation

**Problem.** For every entity, find the strongest route along which a change reaches it. A route's score is the
product of the rule coefficient and (where the rule says so) the edge strength for each step. Routes have at most *D*
steps, must not pass back through a changed entity, and may switch channel only as the rule table allows
(availability may become data, never the reverse).

**Algorithm** ([`graph/propagation.py`](../backend/ripple/graph/propagation.py)). The search runs best-first over
states (entity, channel) and keeps a small Pareto front of labels (score, hops) per state:

- labels pop in non-increasing score order, with ties broken by hops, entity id, channel, predecessor and edge id,
  so the order is total and deterministic;
- a label is discarded if a label for the same state, or an availability label for the same entity when this one is
  data, has already been popped with no more hops;
- labels at depth *D* are not expanded; the continuations they would have produced are counted and the strongest is
  reported.

**Why plain Dijkstra with a hop limit is wrong.** It keeps only the first (strongest) label per state. If the strongest
route to an entity is long and a weaker one is short, the hop limit can cut everything beyond that entity, and raising
the limit can make results disappear. This happens on the fixture
`test_depth_bound_is_exact_and_monotone`. Keeping fewer-hop labels fixes it.

**Correctness argument.** All factors are at most 1, so scores never increase along a route; any prefix of a route
scores at least as much as the route. Induction on route length shows that every valid route of at most *D* steps is
matched or dominated by a popped label with at least the same score and no more hops.

Cross-channel dominance is safe because the rule table is validated at load, at every relation, to satisfy the
invariant that an availability transition has a coefficient and channel rank at least as high as the data
transition. An availability label can therefore follow any continuation a data label can, at least as well. The same
argument shows every reported path is node-simple. Pruning below the impact threshold is exact for the same
monotonicity reason. The property test `test_engine_matches_brute_force_oracle` compares the engine against
exhaustive dynamic programming over all walks on 1,000 random cyclic multigraphs (600 general, 400 shaped to make
the depth bound bind). A deliberately broken version that drops the Pareto labels fails it.

**Complexity.** At most *D* labels per state: **O(D·C·E·log(D·C·V)) time, O(D·C·V) space** in the worst case. In
practice the fronts hold one or two labels and the search touches only the impacted region. Measured medians on
synthetic graphs: 13 ms (1k entities) to 14–29 ms (10k–100k) for random removals, and about 140 ms for hub removals
that reach the entity budget.

**Entity budget.** The search stops when *k* distinct entities have been finalised. Because entities finalise in order
of their best score, the result is exactly the top *k*. The score of the next label is reported as an upper bound
on everything omitted.

**Arithmetic.** Scores are integers in micro-units; products use `(a × b) // 10⁶`. There are no floats and no logarithms
in any hashed result, so results are byte-identical across processes, `PYTHONHASHSEED` values and platforms (tested).

## 2. Derived results per impacted entity

| Output | How | Cost |
|---|---|---|
| Strongest path | predecessor pointers of the best label | O(path length) |
| Direct or indirect | one-step expansion of the seeds | O(degree of the changed entities) |
| *k of n inputs hit* | scan of the entity's incoming transitions against popped labels | O(degree) |
| Alternative routes | top three other predecessors by delivered score | O(degree) — no path enumeration |

Exhaustive path enumeration is exponential and is never attempted; the UI shows the strongest path plus alternative
predecessors.

## 3. Labels: interface, compliance, ownership

- **Interface and ownership** are one-hop expansions from the changed entity: O(degree).
- **Compliance** is a best-first expansion through governing relationships and organisational owner scope, bounded at
  3 hops: O(E_local log V).
- **At-risk tier.** Labels on operational entities seed a second propagation run (the *at risk if unmitigated* tier),
  with the same bounds and complexity as §1.

## 4. Single points of failure

An entity is a single point of failure when its redundancy is not declared and at least *N* (default 2) critical
processes would receive an availability impact ≥ θ (default 0.5) if it were removed. Availability-only path products
do not depend on direction, so **one reverse best-first search per critical process** gives that process's exposure
to every entity at once: **O(K·D·E·log V)**. The report is memoised per (graph version, configuration). Measured: 2 ms
for 1k entities and 29 ms for 10k.

Articulation points are not used. Under "a process fails if any hard dependency fails" semantics, cut vertices are the
wrong concept: an entity can take a process down without disconnecting the graph.

## 5. Dependency cycles and ordering

- **Strongly connected components** are computed with NetworkX on the *dependency digraph*: arcs
  dependent → dependency for depends-on, uses and reads-from; reversed for provides-service-to and writes-to;
  integrations excluded, as they are symmetric. **O(V + E).** Output is canonicalised: sorted members, sorted list,
  representative cycle found by breadth-first search from the smallest member.
- **Cycles among affected entities** read only those entities' own adjacency: O(Σ degree).
- **New cycles after a change.** A cycle that did not exist before must use an added relationship (u → v). It can
  only lie in the region reachable from v that can also reach u, so components are computed on that region alone
  (`cycles_through`). This replaced two whole-graph computations per simulation phase (see the
  [benchmark report](benchmarks.md#optimisation-driven-by-measurement)). Equivalence with a full recompute is
  property-tested.
- **Implementation order** is Kahn's algorithm on the condensation, taking the smallest available group id first:
  **O((V + E) log V)**. Members of a cycle form one group and are flagged for manual resolution.

## 6. Copy-on-write overlay

`OverlayGraph(base, ops)` costs O(|ops| log |ops|) to build plus O(degree) per touched entity on first access.
Queries for untouched entities return the base's precomputed tuples (O(1)), and the base is never copied. Removed
entities stay visible as tombstones, so a removal can seed impact and dependents still attached to a removed entity
can be reported. Overlay results equal results on a materialised copy (property test). The base fingerprint
(SHA-256 over canonical content, O(V + E)) is unchanged after every simulation.

## 7. Versioned storage

| Operation | Cost |
|---|---|
| Commit a change-set | O(\|ops\| · log N) indexed writes, one transaction |
| Stale-base check | O(versions since base + \|touched\|) |
| As-of load | three indexed range scans, then O(V log V + E log E) to build sorted adjacency; memoised per version (LRU of 4) |
| Graph diff | compare two as-of views: O(V + E) |
| Retirement check | one indexed count per relationship whose evidence changed |

## 8. Extraction and entity resolution

- **Mentions:** one compiled alternation of all known names, longest first, at word boundaries; single common words
  only when capitalised. O(text × names) worst case; practically linear.
- **Relations:** for each sentence, adjacent mention groups (coordinated with *and* or commas) are joined when the
  text between them matches one of 34 connector patterns. Entity types must make sense for the relationship (e.g.
  *owned by* needs a team or department). Negation flips polarity; hedging (*unclear*, *whether*, *maybe*) creates a
  review item instead of a relationship.
- **Resolution:** exact normalised name or alias matches automatically. Otherwise a name of the **same type** is a
  candidate when it is character-similar (ratio ≥ 0.82) or contains every word of the other name plus one. Candidates
  go to review; different types are distinct entities by design.

## 9. Risk

Eight normalised factors: criticality, dependency strength, downstream impact, financial exposure, compliance
sensitivity, redundancy gap, data availability and customer impact.

- **Point index:** the weighted mean over factors with inputs.
- **Range:** low and high take unknown factors as 0 and 1 respectively.
- **Coverage:** the share of weight that had inputs.

O(impacted + governing items). Evidence confidence is computed separately, from the share of impact weight resting
only on confirmed relationships with known strength.
