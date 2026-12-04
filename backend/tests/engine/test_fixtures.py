"""Hand-computed graph fixtures. Every expected number was worked out by hand
from the rule table before the engine was run against it."""

from __future__ import annotations

import pytest
from ripple.config import default_engine_config, default_rules
from ripple.domain.model import ChangeKind as K
from ripple.domain.model import Channel, Tier
from ripple.graph.impact import AnalysisError

from tests.helpers import E, R, graph, run, scores

CFG = default_engine_config()


def test_depth_bound_is_exact_and_monotone() -> None:
    # Plain Dijkstra with a hop bound settles C on its 3-hop strongest path (0.729)
    # and then cannot reach D within 3 hops, although D is 2 hops away via C->S.
    g = graph(
        dict.fromkeys("SABCDE", E.SYSTEM),
        [
            ("A", R.DEPENDS_ON, "S", 0.9),
            ("B", R.DEPENDS_ON, "A", 0.9),
            ("C", R.DEPENDS_ON, "B", 0.9),
            ("C", R.DEPENDS_ON, "S", 0.5),
            ("D", R.DEPENDS_ON, "C", 1.0),
            ("E", R.DEPENDS_ON, "D", 1.0),
        ],
    )
    d3 = run(g, K.REMOVE, "S", cfg=CFG.with_overrides(max_depth=3))
    assert scores(d3) == {"A": 0.9, "B": 0.81, "C": 0.729, "D": 0.5, "E": 0.5}
    assert d3.get("C") is not None and d3.get("C").min_hops == 1  # type: ignore[union-attr]
    assert d3.get("C").hops == 3  # type: ignore[union-attr]
    d2 = run(g, K.REMOVE, "S", cfg=CFG.with_overrides(max_depth=2))
    assert scores(d2) == {"A": 0.9, "B": 0.81, "C": 0.5, "D": 0.5}
    assert d2.limits.depth_truncated > 0
    d6 = run(g, K.REMOVE, "S")
    assert scores(d6)["E"] == 0.729  # deeper bound finds the stronger 5-hop walk


def test_change_kinds_produce_different_impact_sets() -> None:
    g = graph(
        {"W": E.APPLICATION, "Z": E.API, "X": E.SYSTEM, "Dept": E.DEPARTMENT, "P": E.POLICY},
        [
            ("W", R.DEPENDS_ON, "Z"),
            ("Z", R.DEPENDS_ON, "X"),
            ("X", R.OWNED_BY, "Dept"),
            ("Dept", R.GOVERNED_BY, "P"),
        ],
    )
    remove = run(g, K.REMOVE, "X")
    assert scores(remove, "impacted") == {"Z": 1.0, "W": 1.0}
    assert {i.id: i.channel for i in remove.impacted} == {"Z": Channel.AVAIL, "W": Channel.AVAIL}

    iface = run(g, K.MODIFY_INTERFACE, "X")
    assert scores(iface, "impacted") == {"Z": 0.9}
    assert scores(iface, Tier.AT_RISK.value) == {"W": 0.45}
    assert iface.get("Z").channel is Channel.CONTRACT  # type: ignore[union-attr]

    policy = run(g, K.POLICY_CHANGE, "P")
    assert scores(policy, "impacted") == {"Dept": 1.0, "X": 0.8}
    assert scores(policy, Tier.AT_RISK.value) == {"Z": 0.24, "W": 0.144}

    org = run(g, K.ORG_CHANGE, "Dept")
    assert scores(org) == {"X": 0.8}
    assert org.get("X").channel is Channel.OWNERSHIP  # type: ignore[union-attr]


def test_removing_a_relationship_never_exceeds_removing_its_node() -> None:
    g = graph(
        {"A": E.SYSTEM, "B": E.SYSTEM, "C": E.APPLICATION},
        [("A", R.DEPENDS_ON, "B", 0.2), ("C", R.DEPENDS_ON, "A", 1.0)],
    )
    rel = run(g, K.REMOVE_RELATIONSHIP, "r000")
    node = run(g, K.REMOVE, "B")
    assert scores(rel) == {"A": 0.2, "C": 0.2}
    assert scores(node) == scores(rel)
    path = rel.get("C").path  # type: ignore[union-attr]
    assert [s.node for s in path] == ["B", "A", "C"]
    assert path[1].edge == "r000"


def test_losing_a_write_sink_is_not_an_outage() -> None:
    g = graph(
        {"App": E.APPLICATION, "AuditLog": E.DATABASE, "Checkout": E.PROCESS},
        [("App", R.WRITES_TO, "AuditLog", 1.0), ("Checkout", R.DEPENDS_ON, "App", 1.0)],
    )
    r = run(g, K.REMOVE, "AuditLog")
    assert scores(r) == {"App": 0.3, "Checkout": 0.3}


def test_writer_outage_reaches_readers_of_the_store_as_data_impact() -> None:
    g = graph(
        {"Api": E.API, "Db": E.DATABASE, "Rep": E.APPLICATION},
        [("Api", R.WRITES_TO, "Db", 1.0), ("Rep", R.READS_FROM, "Db", 1.0)],
    )
    r = run(g, K.REMOVE, "Api")
    assert scores(r) == {"Db": 0.8, "Rep": 0.64}
    assert r.get("Rep").channel is Channel.DATA  # type: ignore[union-attr]
    # an interface change on the writer does not leak into its store
    assert scores(run(g, K.MODIFY_INTERFACE, "Api")) == {}


def test_changed_entity_is_never_impacted_by_itself() -> None:
    g = graph(
        {"X": E.SYSTEM, "Y": E.SYSTEM, "D": E.APPLICATION},
        [("X", R.INTEGRATES_WITH, "Y", 1.0), ("D", R.DEPENDS_ON, "X", 1.0)],
    )
    r = run(g, K.MODIFY_INTERFACE, "X")
    assert "X" not in scores(r)
    assert scores(r, "impacted") == {"Y": 0.8, "D": 0.9}
    rm = run(g, K.REMOVE, "X")
    assert scores(rm) == {"D": 1.0, "Y": 0.6}
    for item in rm.impacted:
        nodes = [s.node for s in item.path]
        assert len(nodes) == len(set(nodes)), "paths must be node-simple"


def test_cycles_terminate_and_are_reported() -> None:
    g = graph(
        {"A": E.SYSTEM, "B": E.SYSTEM, "C": E.SYSTEM, "Z": E.PROCESS},
        [
            ("A", R.DEPENDS_ON, "B"),
            ("B", R.DEPENDS_ON, "C"),
            ("C", R.DEPENDS_ON, "A"),
            ("Z", R.DEPENDS_ON, "C"),
        ],
    )
    r = run(g, K.REMOVE, "A")
    assert scores(r) == {"C": 1.0, "B": 1.0, "Z": 1.0}
    assert [c.nodes for c in r.cycles] == [("A", "B", "C")]
    assert r.cycles[0].cycle == ("A", "B", "C")


def test_unknown_strength_counts_fully_and_is_flagged() -> None:
    g = graph(
        {"A": E.SYSTEM, "B": E.SYSTEM, "C": E.SYSTEM, "D": E.SYSTEM},
        [("B", R.USES, "A"), ("C", R.USES, "B"), ("D", R.USES, "C")],
    )
    r = run(g, K.MODIFY_BEHAVIOR, "A")
    # (0.5)^3 = 0.125 >= 0.05 with unknown strength treated as 1.0; at 0.7 it would vanish
    assert scores(r) == {"B": 0.5, "C": 0.25, "D": 0.125}
    assert all("unknown_strength" in i.path_flags for i in r.impacted)
    assert any(n.code == "unknown_strength" for n in r.notices)


def test_min_impact_is_an_exact_threshold() -> None:
    g = graph(
        {"A": E.SYSTEM, "B": E.SYSTEM, "C": E.SYSTEM},
        [("B", R.USES, "A", 0.5), ("C", R.USES, "B", 0.2)],
    )
    r = run(g, K.MODIFY_BEHAVIOR, "A")
    assert scores(r) == {"B": 0.25}  # C would be 0.025 < 0.05


def test_compliance_chain_and_owner_scope() -> None:
    g = graph(
        {
            "HIPAA": E.COMPLIANCE_REQUIREMENT,
            "ACP": E.POLICY,
            "PMI": E.DATABASE,
            "Portal": E.APPLICATION,
            "IT": E.DEPARTMENT,
            "Broker": E.SYSTEM,
        },
        [
            ("ACP", R.CONSTRAINED_BY, "HIPAA"),
            ("PMI", R.GOVERNED_BY, "ACP"),
            ("Portal", R.READS_FROM, "PMI", 1.0),
            ("IT", R.GOVERNED_BY, "ACP"),
            ("Broker", R.OWNED_BY, "IT"),
        ],
    )
    r = run(g, K.POLICY_CHANGE, "HIPAA")
    assert scores(r, "impacted") == {"ACP": 1.0, "PMI": 1.0, "IT": 1.0, "Broker": 0.8}
    # carried: PMI 1.0*0.5 DATA -> Portal READS_FROM 0.8 => 0.4 ; Broker 0.4 DATA, no dependents
    assert scores(r, Tier.AT_RISK.value) == {"Portal": 0.4}
    pmi_path = [s.node for s in r.get("PMI").path]  # type: ignore[union-attr]
    assert pmi_path == ["HIPAA", "ACP", "PMI"]


def test_stakeholders_approvals_and_governance_attribution() -> None:
    g = graph(
        {
            "Billing": E.SYSTEM,
            "Invoicing": E.PROCESS,
            "Finance": E.DEPARTMENT,
            "BillingTeam": E.TEAM,
            "Compliance": E.DEPARTMENT,
            "SOX": E.COMPLIANCE_REQUIREMENT,
        },
        [
            ("Invoicing", R.DEPENDS_ON, "Billing", 1.0),
            ("Billing", R.OWNED_BY, "BillingTeam"),
            ("BillingTeam", R.OWNED_BY, "Finance"),
            ("Invoicing", R.OWNED_BY, "Finance"),
            ("Billing", R.REQUIRES_APPROVAL_FROM, "Compliance"),
            ("Invoicing", R.CONSTRAINED_BY, "SOX"),
        ],
    )
    r = run(g, K.REMOVE, "Billing")
    assert [d.id for d in r.departments] == ["Finance"]
    assert set(r.departments[0].entities) == {"Billing", "Invoicing"}
    assert [(a.approver, a.for_entity) for a in r.approvals] == [("Compliance", "Billing")]
    assert {s.id for s in r.stakeholders} == {"BillingTeam", "Finance", "Compliance"}
    assert [(gi.id, gi.applies_to) for gi in r.governance] == [("SOX", ("Invoicing",))]
    assert r.processes == ("Invoicing",)


def test_unmodelled_changes_are_flagged_not_silently_empty() -> None:
    g = graph({"P": E.POLICY, "S": E.SYSTEM}, [("S", R.GOVERNED_BY, "P")])
    r = run(g, K.MODIFY_INTERFACE, "P")
    assert r.impacted == ()
    assert any(n.code == "unmodelled_change" for n in r.notices)
    assert not any(n.code == "no_impact" for n in r.notices)


def test_unknown_targets_are_rejected() -> None:
    g = graph({"A": E.SYSTEM}, [])
    with pytest.raises(AnalysisError):
        run(g, K.REMOVE, "missing")
    with pytest.raises(AnalysisError):
        run(g, K.REPLACE, "A")


def test_visit_limit_returns_true_top_k_and_discloses_bound() -> None:
    g = graph(
        dict.fromkeys("XABCD", E.SYSTEM),
        [
            ("A", R.DEPENDS_ON, "X", 0.9),
            ("B", R.DEPENDS_ON, "X", 0.8),
            ("C", R.DEPENDS_ON, "X", 0.7),
            ("D", R.DEPENDS_ON, "X", 0.6),
        ],
    )
    r = run(g, K.REMOVE, "X", cfg=CFG.with_overrides(max_visited=3))
    # the changed entity itself occupies one visit slot
    assert scores(r) == {"A": 0.9, "B": 0.8}
    assert r.limits.visit_truncated and r.limits.omitted_upper_bound == 700_000


def test_spof_detection_respects_declared_redundancy() -> None:
    from ripple.domain.model import Criticality as C
    from ripple.domain.model import Redundancy as Red
    from ripple.graph.structure import spof_analysis

    g = graph(
        {
            "DB": (E.DATABASE, C.HIGH, Red.NONE),
            "Cache": (E.SYSTEM, C.LOW, Red.FULL),
            "Svc": (E.API, C.HIGH, Red.UNKNOWN),
            "P1": (E.PROCESS, C.CRITICAL, Red.UNKNOWN),
            "P2": (E.PROCESS, C.HIGH, Red.UNKNOWN),
            "P3": (E.PROCESS, C.LOW, Red.UNKNOWN),
        },
        [
            ("Svc", R.READS_FROM, "DB", 1.0),
            ("P1", R.DEPENDS_ON, "Svc", 1.0),
            ("P2", R.DEPENDS_ON, "Svc", 1.0),
            ("P3", R.DEPENDS_ON, "DB", 1.0),
            ("P1", R.USES, "Cache", 1.0),
            ("P2", R.USES, "Cache", 1.0),
        ],
    )
    rep = spof_analysis(g, default_rules(), CFG)
    got = {s.id: (s.status, s.processes) for s in rep.entities}
    assert got == {"DB": ("confirmed", ("P1", "P2")), "Svc": ("unassessed", ("P1", "P2"))}
