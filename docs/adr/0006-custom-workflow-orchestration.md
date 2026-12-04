# ADR 0006: Plain Python orchestration instead of an agent framework

**Status:** accepted

## Context

An assessment is a short, mostly fixed sequence of steps with a few conditions: interpret only if the rules failed,
review policies only if governance is in scope, explain only if there is something to explain. It needs budgets,
timeouts, partial results and a trace that says why each step ran or was skipped.

## Decision

Implement the planner as ordinary Python:

- a rule-based router ([`planner/router.py`](../../backend/ripple/planner/router.py));
- an assessment service that records each operation's selection, reason, status and timing;
- a `Budget` object (deadline and model-call cap);
- a single-worker executor for model calls.

No LangChain, LangGraph or agent loop.

## Consequences

- Every decision is visible in code and in the stored trace, and is unit-testable without a model.
- There is no autonomous tool use. The model cannot call anything, which also removes a class of prompt-injection
  risk.
- If workflows grow branching, retries across steps, or human-in-the-loop pauses, a workflow engine may become
  worthwhile. The operation and trace structure would map onto one.
