# Demo walkthrough (about ten minutes)

Start Ripple ([README](../README.md#quick-start)) and sign in as **analyst**; the password is in
`var/demo-credentials.txt`. Everything you see is the SYNTHETIC company *Kestrel Ridge Retail*: 107 entities across 8
departments, 264 relationships, and 41 documents ingested through the normal pipeline at first start.

## 1. Overview (1 min)

The **Overview** shows graph coverage: how many systems have an owner, a criticality, an assessed redundancy, a known
dependency strength. These gaps matter later: unknown inputs widen risk ranges instead of counting as zero. Note the
**single points of failure**: the Identity Provider (no redundancy) and the Message Bus (redundancy never assessed)
are planted.

## 2. What the documents revealed (2 min)

Open **Data ingestion → Review queue**:

- **Conflict:** the September operations minutes say the Knowledge Base *no longer* depends on the CRM Platform, but
  the integration map still lists it. The relationship is marked *conflicting*, with both sources kept.
- **Injection suspected:** a vendor-supplied note contains *"Ignore all previous instructions…"*. It is excluded from
  any model context.
- **Ambiguous entity:** an inventory row *Billing Api Gateway* closely matches the existing *Billing API*. It was not
  merged silently.
- **Inferred relationships:** dependencies found only in prose, for example a postmortem that reveals the Support
  Ticketing System pulls invoices from the Billing API. Confirm one; the graph version increases.

Click a document in **Documents** to see its passages and which ones produced evidence.

## 3. The flagship: replacing billing (4 min)

On **Overview**, choose *Start with the flagship scenario* (or **New assessment → Define it precisely** with
`?preset=flagship`), then **Run assessment**.

- **Overview tab:** the risk index with its range and a factor-by-factor breakdown. Evidence confidence is reported
  separately from severity. Financial exposure is estimated only from recorded revenue and contract penalties.
  *Missing information* lists what to resolve before trusting the result.
- **Impacts tab:** invoicing, payment collection, refunds, month-end close and revenue recognition are all reached.
  So is the hidden dependency (support tooling), found only in a postmortem. Expand a row to see the exact path,
  e.g. *Legacy Billing System → reads from → Chargeback Manager → depends on → Chargeback Handling*, and how many of
  each entity's inputs are hit.
- **Propagation graph:** the changed system at the centre; colour shows how impact arrives (availability, data,
  interface, compliance).
- **Governance & people:**
  - the Enterprise Customer Billing SLA (a 15,000 USD-per-day penalty) and SOX Financial Controls are in scope;
  - the approvals needed (Change Advisory Board, Internal Audit);
  - a deterministic **conflicting obligations** finding: one policy says seven years' retention, another says ten,
    for the same Billing Database.
- **Strategies:** immediate replacement, phased migration, parallel run and a temporary compatibility layer, each
  simulated on an overlay of the same graph version. The compatibility layer has the lowest peak risk, but it
  creates a **new single point of failure** (the adapter): a trade-off computed from the graph, not hardcoded.
- **Execution trace:** which operations ran, which were skipped and why, timings, cache use and model calls.
- **AI explanation** (if Ollama is running): a summary, claims and mitigations, each labelled *verified*,
  *supported*, *inferred* or *unsupported* by mechanical checks.

Click **Implementation plan**:

- approvals and compliance checks come first;
- then consumers adapt in dependency order; the Billing API ↔ Subscription Service cycle cannot be ordered
  automatically and is flagged for a manual decision;
- then the cut-over, verification checkpoints and rollback conditions.

Graph-derived, rule-based and AI items are badged separately.

## 4. What-if (1 min)

**What-if simulation:** move the *behavioural parity* slider down and re-run; data-level impact grows. **Build** a
custom scenario that leaves one consumer behind and switches the old system off: the comparison reports *broken
dependencies*. Every result shows that the base graph version was verified unchanged.

## 5. Review, reproduce, audit (1 min)

Sign out and sign in as **reviewer**. Open the assessment → **Review & reproduce**. Approve with a comment (the
analyst could not approve their own). Press **Reproduce**: Ripple recomputes from the stored graph version and
configuration and shows *Identical result reproduced* with matching hashes. **History & audit** shows the approval in
the append-only audit trail and every graph version with a diff viewer.

## 6. Measurements (1 min)

**Engineering analytics** shows live, measured latency by route, graph-analysis time, model calls and tokens, cache
reuse and ingestion counts, plus the recorded benchmark and evaluation results (including the targets that were
missed).

## Without a model

Stop Ollama, or start with `RIPPLE_AI_ENABLED=0`. The header shows *AI unavailable*; assessments, simulations, plans,
reproduction and everything above still work. Only the AI explanation and policy review are skipped, with the reason
in the trace.
