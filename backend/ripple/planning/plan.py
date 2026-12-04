"""Dependency-aware implementation plans.

Every task records where it came from:

* ``graph`` – derived mechanically from relationships (approvals, governing
  items, dependents that must adapt, verification of downstream entities,
  cycles that need manual resolution);
* ``rule`` – a fixed, documented recommendation triggered by a graph fact
  (fallback for a single point of failure, rollback trigger for a critical
  process, open questions for missing data);
* ``ai`` – recommendations added later by the AI layer, kept separate.

Ordering: approvals and compliance checks come first, then dependents adapt
in dependency order (a dependency's adaptation precedes its dependents'),
then the change itself, then verification. The adaptation order is the
topological order of the condensation of the dependency subgraph; members of
a dependency cycle share one coordinated task flagged for manual resolution.
The whole plan is emitted in a deterministic topological order of its task
graph (Kahn, ties broken by task id).
"""

from __future__ import annotations

import heapq
from dataclasses import dataclass

from ripple.domain.model import SCALE, ChangeKind, Criticality, EntityClass, Tier
from ripple.graph.results import ImpactResult
from ripple.graph.structure import dependency_arc, dependency_order, owners_of
from ripple.graph.view import GraphView
from ripple.risk.engine import RiskAssessment

PHASES = ("prerequisite", "adapt", "execute", "verify", "follow_up")


@dataclass(frozen=True, slots=True)
class PlanTask:
    id: str
    phase: str
    kind: str
    title: str
    detail: str
    entities: tuple[str, ...]
    responsible: tuple[str, ...]
    depends_on: tuple[str, ...]
    source: str  # "graph" | "rule" | "ai"
    requires_manual_resolution: bool = False
    evidence: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class OpenQuestion:
    code: str
    question: str
    entities: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ImplementationPlan:
    tasks: tuple[PlanTask, ...]
    adaptation_stages: tuple[tuple[str, ...], ...]
    rollback_conditions: tuple[str, ...]
    open_questions: tuple[OpenQuestion, ...]
    manual_resolution_required: bool
    notes: tuple[str, ...]


_VERB = {
    ChangeKind.REMOVE: "Decommission",
    ChangeKind.MODIFY_INTERFACE: "Release the interface change to",
    ChangeKind.MODIFY_BEHAVIOR: "Deploy the behaviour change to",
    ChangeKind.POLICY_CHANGE: "Put into effect the revision of",
    ChangeKind.ORG_CHANGE: "Carry out the organisational change for",
    ChangeKind.REMOVE_RELATIONSHIP: "Remove the relationship",
    ChangeKind.ADD_ENTITY: "Introduce",
    ChangeKind.ADD_RELATIONSHIP: "Introduce the relationship",
    ChangeKind.REPLACE: "Cut over from",
}

_ADAPT = {
    "AVAIL": "Migrate {name} off the changed dependency or provide a fallback",
    "DATA": "Validate {name} against the changed data or behaviour",
    "CONTRACT": "Adapt {name} to the new interface",
    "COMPLIANCE": "Bring {name} into line with the revised obligation",
    "OWNERSHIP": "Confirm the new owner or approver for {name}",
}


def _responsible(view: GraphView, entity: str) -> tuple[str, ...]:
    return tuple(
        sorted(
            {view.node(e.target).name for e in owners_of(view, entity) if view.has_node(e.target)}
        )
    )


def build_plan(
    view: GraphView, impact: ImpactResult, risk: RiskAssessment | None, material: int
) -> ImplementationPlan:
    tasks: dict[str, PlanTask] = {}
    counter = [0]

    def new_id() -> str:
        counter[0] += 1
        return f"T{counter[0]:02d}"

    changed = [c.id for c in impact.changed]
    changed_names = ", ".join(c.name for c in impact.changed) or "the change"
    prereq: list[str] = []

    # 1. approvals (graph)
    for a in impact.approvals:
        tid = new_id()
        tasks[tid] = PlanTask(
            tid,
            "prerequisite",
            "approval",
            f"Obtain sign-off from {a.approver_name}",
            f"{view.node(a.for_entity).name} requires approval from {a.approver_name} ({a.reason}).",
            (a.for_entity,),
            (a.approver_name,),
            (),
            "graph",
            evidence=(a.edge,),
        )
        prereq.append(tid)
    # 2. governing items (graph)
    for g in impact.governance:
        tid = new_id()
        names = ", ".join(view.node(x).name for x in g.applies_to)
        tasks[tid] = PlanTask(
            tid,
            "prerequisite",
            "compliance_check",
            f"Check the change against {g.name}",
            f"{g.name} ({g.type.value.replace('_', ' ')}) governs {names}."
            + (
                " Some of these are covered only through their owning team or department."
                if g.via_owner_scope
                else ""
            ),
            g.applies_to,
            _responsible(view, g.id),
            (),
            "graph",
            evidence=g.relation_ids,
        )
        prereq.append(tid)
    # 3. single points of failure in scope (rule)
    for s in impact.spofs:
        tid = new_id()
        tasks[tid] = PlanTask(
            tid,
            "prerequisite",
            "fallback",
            f"Put a fallback in place for {s.name}",
            f"{s.name} is a single point of failure for {len(s.processes)} critical process(es) "
            f"(redundancy {s.redundancy.value}). Arrange failover or a manual workaround before changing it.",
            (s.id, *s.processes),
            _responsible(view, s.id),
            (),
            "rule",
        )
        prereq.append(tid)

    # 4. adaptation of directly impacted entities in dependency order (graph)
    direct = [i for i in impact.impacted if i.tier is Tier.IMPACTED and i.direct]
    direct_ids = {i.id for i in direct}
    by_id = {i.id: i for i in impact.impacted}
    stages, _cycles = dependency_order(view, [i.id for i in direct if view.has_node(i.id)])
    group_task: dict[str, str] = {}
    adapt_tasks: list[str] = []
    for stage in stages:
        members = [m for m in stage if m in direct_ids]
        if not members:
            continue
        tid = new_id()
        in_cycle = len(stage) > 1
        if in_cycle:
            title = "Coordinate the adaptation of " + ", ".join(view.node(m).name for m in members)
            detail = (
                "These entities depend on each other in a cycle, so no safe order exists. "
                "Plan a joint cut-over or break the cycle first."
            )
        else:
            item = by_id[members[0]]
            title = _ADAPT[item.channel.value].format(name=item.name)
            detail = (
                f"Directly impacted via {item.channel.value.lower()} at {item.score / SCALE:.2f}; "
                f"{item.inputs_impacted} of {item.inputs_total} of its inputs are affected."
            )
        deps: set[str] = set(prereq)
        for m in members:
            for e in (*view.out_edges(m), *view.in_edges(m)):
                arc = dependency_arc(e)
                if arc is None or arc[0] != m:
                    continue
                # m depends on arc[1]: that dependency adapts first
                dep_task = group_task.get(arc[1])
                if dep_task and dep_task != tid:
                    deps.add(dep_task)
        resp = tuple(sorted({r for m in members for r in _responsible(view, m)}))
        tasks[tid] = PlanTask(
            tid,
            "adapt",
            "coordinate_cycle" if in_cycle else "adapt",
            title,
            detail,
            tuple(members),
            resp,
            tuple(sorted(deps)),
            "graph",
            requires_manual_resolution=in_cycle,
            evidence=tuple(sorted({st.edge for m in members for st in by_id[m].path if st.edge})),
        )
        for m in members:
            group_task[m] = tid
        adapt_tasks.append(tid)

    # 5. the change itself
    exec_id = new_id()
    verb = _VERB.get(impact.change.kind, "Apply")
    tasks[exec_id] = PlanTask(
        exec_id,
        "execute",
        "execute",
        f"{verb} {changed_names}",
        "Apply the change only after the prerequisites and adaptations above are complete.",
        tuple(changed),
        tuple(sorted({r for c in changed for r in _responsible(view, c)})),
        tuple(sorted(set(prereq) | set(adapt_tasks))),
        "graph",
    )

    # 6. verification checkpoints for material downstream impact (graph)
    verify_ids: list[str] = []
    for i in impact.impacted:
        if i.score < material or (i.direct and i.tier is Tier.IMPACTED):
            continue
        tid = new_id()
        tier = "at risk if unmitigated" if i.tier is Tier.AT_RISK else "indirectly impacted"
        tasks[tid] = PlanTask(
            tid,
            "verify",
            "verify",
            f"Verify {i.name} after the change",
            f"{i.name} is {tier} ({i.score / SCALE:.2f}) via "
            + " → ".join(view.node(s.node).name for s in i.path)
            + ".",
            (i.id,),
            _responsible(view, i.id),
            (exec_id,),
            "graph",
            evidence=tuple(st.edge for st in i.path if st.edge),
        )
        verify_ids.append(tid)

    # 7. rollback conditions (rule)
    rollback: list[str] = []
    crit_hit = [
        i
        for i in impact.impacted
        if i.criticality in (Criticality.HIGH, Criticality.CRITICAL)
        and i.tier is Tier.IMPACTED
        and i.score >= material
    ]
    for i in crit_hit:
        rollback.append(
            f"Roll back if {i.name} ({i.criticality.value if i.criticality else ''}) fails "
            "its validation checkpoint."
        )
    if any(view.node(c).cls is EntityClass.OPERATIONAL for c in changed) and impact.change.kind in (
        ChangeKind.REMOVE,
        ChangeKind.REPLACE,
    ):
        rollback.append(
            "Keep the decommissioned component restorable until all verification tasks pass."
        )
    if rollback:
        tid = new_id()
        tasks[tid] = PlanTask(
            tid,
            "follow_up",
            "rollback",
            "Define and rehearse the rollback",
            " ".join(rollback),
            tuple(i.id for i in crit_hit),
            (),
            (exec_id,),
            "rule",
        )

    # 8. cycles touching the change (graph)
    manual = any(t.requires_manual_resolution for t in tasks.values())
    for c in impact.cycles:
        if any(
            t.kind == "coordinate_cycle" and set(t.entities) <= set(c.nodes) for t in tasks.values()
        ):
            continue
        tid = new_id()
        tasks[tid] = PlanTask(
            tid,
            "prerequisite",
            "cycle",
            "Resolve the circular dependency "
            + " → ".join(view.node(n).name for n in (*c.cycle, c.cycle[0])),
            "Entities in this cycle cannot be ordered automatically. Decide which link to break or "
            "plan a coordinated change.",
            c.nodes,
            (),
            (),
            "graph",
            requires_manual_resolution=True,
            evidence=c.edges,
        )
        manual = True
        # the change must wait for the decision
        et = tasks[exec_id]
        tasks[exec_id] = PlanTask(
            et.id,
            et.phase,
            et.kind,
            et.title,
            et.detail,
            et.entities,
            et.responsible,
            tuple(sorted({*et.depends_on, tid})),
            et.source,
        )

    questions = _open_questions(view, impact, risk)
    ordered = _topological(tasks)
    notes = (
        "Graph-derived tasks follow mechanically from recorded relationships; rule-based tasks are "
        "fixed recommendations triggered by graph facts; AI recommendations, if any, are listed separately.",
    )
    return ImplementationPlan(
        tasks=ordered,
        adaptation_stages=tuple(
            tuple(m for m in s if m in direct_ids)
            for s in stages
            if any(m in direct_ids for m in s)
        ),
        rollback_conditions=tuple(rollback),
        open_questions=questions,
        manual_resolution_required=manual,
        notes=notes,
    )


def _topological(tasks: dict[str, PlanTask]) -> tuple[PlanTask, ...]:
    indeg = dict.fromkeys(tasks, 0)
    succ: dict[str, list[str]] = {t: [] for t in tasks}
    for t in tasks.values():
        for d in t.depends_on:
            if d in tasks:
                indeg[t.id] += 1
                succ[d].append(t.id)
    heap = [(PHASES.index(tasks[t].phase), t) for t, d in indeg.items() if d == 0]
    heapq.heapify(heap)
    out: list[PlanTask] = []
    while heap:
        _, tid = heapq.heappop(heap)
        out.append(tasks[tid])
        for nxt in sorted(succ[tid]):
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                heapq.heappush(heap, (PHASES.index(tasks[nxt].phase), nxt))
    if len(out) != len(tasks):  # pragma: no cover - task graph is acyclic by construction
        raise RuntimeError("implementation plan contains a dependency cycle")
    return tuple(out)


def _open_questions(
    view: GraphView, impact: ImpactResult, risk: RiskAssessment | None
) -> tuple[OpenQuestion, ...]:
    qs: list[OpenQuestion] = []
    unknown = [i.id for i in impact.impacted if "unknown_strength" in i.path_flags]
    if unknown:
        qs.append(
            OpenQuestion(
                "unknown_strength",
                "How strongly do these entities really depend on the changed path? Strength is "
                "unrecorded and was assumed to be full.",
                tuple(unknown[:20]),
            )
        )
    unverified = [i.id for i in impact.impacted if {"inferred", "conflicting"} & set(i.path_flags)]
    if unverified:
        qs.append(
            OpenQuestion(
                "unverified_relationships",
                "Confirm the inferred or conflicting relationships these findings rely on.",
                tuple(unverified[:20]),
            )
        )
    unassessed = [s.id for s in impact.spofs if s.status == "unassessed"]
    if unassessed:
        qs.append(
            OpenQuestion(
                "redundancy_unassessed",
                "Is there a failover for these entities? Redundancy has not been assessed.",
                tuple(unassessed),
            )
        )
    if risk is not None:
        for f in risk.factors:
            if f.status == "unknown":
                qs.append(
                    OpenQuestion(
                        f"missing_{f.key}",
                        f"Missing input for {f.label.lower()}: {f.explanation}",
                        f.inputs,
                    )
                )
    for n in impact.notices:
        if n.code in ("unmodelled_change", "governance_removal"):
            qs.append(OpenQuestion(n.code, n.message, n.entities))
    no_owner = [c.id for c in impact.changed if not owners_of(view, c.id)]
    if no_owner:
        qs.append(
            OpenQuestion(
                "no_owner", "Who owns the changed entities? No owner is recorded.", tuple(no_owner)
            )
        )
    return tuple(qs)
