"""Risk calculation correctness and implementation-plan ordering."""

from __future__ import annotations

from dataclasses import replace

from ripple.config import default_analysis_config
from ripple.domain.model import ChangeKind as K
from ripple.domain.model import Criticality as C
from ripple.domain.model import (
    EdgeRecord,
    EntityRecord,
    Redundancy,
    RelationType,
    VerificationStatus,
)
from ripple.graph.view import BaseGraph
from ripple.planning.plan import build_plan
from ripple.risk.engine import assess_risk

from tests.helpers import E, R, graph, run

AC = default_analysis_config()
MAT = AC.engine.material_threshold


def _risk_fixture() -> BaseGraph:
    ents = [
        EntityRecord(
            "X", "Ledger", E.SYSTEM, C.CRITICAL, Redundancy.NONE, {"customer_facing": False}
        ),
        EntityRecord(
            "Z",
            "Payments API",
            E.API,
            C.HIGH,
            Redundancy.UNKNOWN,
            {"customer_facing": True, "revenue_per_day_usd": 10_000},
        ),
        EntityRecord("W", "Reporting", E.APPLICATION, None, Redundancy.UNKNOWN, {}),
    ]
    edges = [
        EdgeRecord("e1", "Z", "X", RelationType.DEPENDS_ON, 1_000_000),
        EdgeRecord("e2", "W", "Z", RelationType.DEPENDS_ON, 500_000),
    ]
    return BaseGraph(ents, edges, 1)


def test_risk_score_matches_hand_calculation() -> None:
    g = _risk_fixture()
    impact = run(g, K.REMOVE, "X")
    risk = assess_risk(g, impact, AC.risk, MAT)
    f = {x.key: x for x in risk.factors}
    assert (f["criticality"].value, f["criticality"].status) == (1_000_000, "partial")
    assert f["dependency_strength"].value == 1_000_000
    assert (
        f["downstream_impact"].low,
        f["downstream_impact"].value,
        f["downstream_impact"].high,
    ) == (72_916, 88_541, 104_166)
    assert f["financial_exposure"].value == 40_000
    assert risk.financial.usd_per_day == 10_000
    assert f["compliance_sensitivity"].status == "unknown"
    assert f["redundancy_gap"].value == 1_000_000
    assert f["data_availability"].value == 0
    assert (f["customer_impact"].value, f["customer_impact"].status) == (1_000_000, "partial")
    assert risk.score == 613_774
    assert (risk.low, risk.high) == (518_583, 674_833)
    assert risk.coverage == 850_000
    assert (risk.band, risk.band_high) == ("high", "high")


def test_missing_inputs_widen_the_interval_instead_of_lowering_risk() -> None:
    bare = graph({"X": E.SYSTEM, "Y": E.APPLICATION}, [("Y", R.DEPENDS_ON, "X")])
    impact = run(bare, K.REMOVE, "X")
    risk = assess_risk(bare, impact, AC.risk, MAT)
    unknown = {x.key for x in risk.factors if x.status == "unknown"}
    assert {
        "criticality",
        "financial_exposure",
        "compliance_sensitivity",
        "redundancy_gap",
        "customer_impact",
    } <= unknown
    assert risk.high - risk.low >= 500_000
    assert risk.financial.usd_per_day is None
    assert risk.coverage < 500_000
    for x in risk.factors:
        if x.status == "unknown":
            assert (x.low, x.high) == (0, 1_000_000)


def test_confidence_is_independent_of_severity() -> None:
    confirmed = graph({"X": E.SYSTEM, "Y": E.APPLICATION}, [("Y", R.DEPENDS_ON, "X", 1.0)])
    inferred = graph(
        {"X": E.SYSTEM, "Y": E.APPLICATION},
        [("Y", R.DEPENDS_ON, "X", 1.0)],
        status=VerificationStatus.INFERRED_AI,
    )
    a = assess_risk(confirmed, run(confirmed, K.REMOVE, "X"), AC.risk, MAT)
    b = assess_risk(inferred, run(inferred, K.REMOVE, "X"), AC.risk, MAT)
    assert a.score == b.score
    assert a.confidence.confirmed_share == 1_000_000
    assert b.confidence.confirmed_share == 0
    assert b.confidence.inferred == 1


def test_risk_config_rejects_bad_weights() -> None:
    import pytest
    from ripple.config import load_raw
    from ripple.risk.config import parse_risk_config

    raw = load_raw("risk.json")
    bad = dict(raw, weights={**raw["weights"], "astrology": 0.1})
    with pytest.raises(ValueError):
        parse_risk_config(bad)
    with pytest.raises(ValueError):
        parse_risk_config(dict(raw, bands=[{"name": "x", "upto": 0.5}]))


def _assert_topological(plan) -> None:  # type: ignore[no-untyped-def]
    seen: set[str] = set()
    for t in plan.tasks:
        assert set(t.depends_on) <= seen, f"{t.id} depends on a later task"
        seen.add(t.id)


def test_plan_orders_approvals_adaptation_execution_and_verification() -> None:
    g = graph(
        {
            "X": (E.SYSTEM, C.HIGH, Redundancy.NONE),
            "Z": (E.API, C.HIGH, Redundancy.UNKNOWN),
            "Y": (E.API, C.MEDIUM, Redundancy.UNKNOWN),
            "W": (E.PROCESS, C.CRITICAL, Redundancy.UNKNOWN),
            "Team": E.TEAM,
            "Risk": E.DEPARTMENT,
            "SOX": E.COMPLIANCE_REQUIREMENT,
        },
        [
            ("Z", R.DEPENDS_ON, "X", 1.0),
            ("Y", R.DEPENDS_ON, "X", 1.0),
            ("Y", R.DEPENDS_ON, "Z", 1.0),
            ("W", R.DEPENDS_ON, "Y", 1.0),
            ("X", R.OWNED_BY, "Team"),
            ("X", R.REQUIRES_APPROVAL_FROM, "Risk"),
            ("W", R.CONSTRAINED_BY, "SOX"),
        ],
    )
    impact = run(g, K.REMOVE, "X")
    plan = build_plan(g, impact, assess_risk(g, impact, AC.risk, MAT), MAT)
    _assert_topological(plan)
    kinds = [t.kind for t in plan.tasks]
    assert (
        kinds.index("approval")
        < kinds.index("adapt")
        < kinds.index("execute")
        < kinds.index("verify")
    )
    adapt = [t for t in plan.tasks if t.kind == "adapt"]
    assert [t.entities for t in adapt] == [("Z",), ("Y",)]  # Y depends on Z, so Z adapts first
    assert adapt[0].id in adapt[1].depends_on
    assert plan.adaptation_stages == (("Z",), ("Y",))
    verify = [t for t in plan.tasks if t.kind == "verify"]
    assert [t.entities for t in verify] == [("W",)]
    assert {t.source for t in plan.tasks} <= {"graph", "rule"}
    assert not plan.manual_resolution_required


def test_plan_flags_cycles_for_manual_resolution() -> None:
    g = graph(
        {"X": E.SYSTEM, "A": E.SYSTEM, "B": E.SYSTEM},
        [
            ("A", R.DEPENDS_ON, "X", 1.0),
            ("B", R.DEPENDS_ON, "X", 1.0),
            ("A", R.DEPENDS_ON, "B", 1.0),
            ("B", R.DEPENDS_ON, "A", 1.0),
        ],
    )
    impact = run(g, K.REMOVE, "X")
    plan = build_plan(g, impact, None, MAT)
    _assert_topological(plan)
    assert plan.manual_resolution_required
    coord = [t for t in plan.tasks if t.kind == "coordinate_cycle"]
    assert len(coord) == 1 and set(coord[0].entities) == {"A", "B"}


def test_open_questions_surface_missing_information() -> None:
    g = graph({"X": E.SYSTEM, "Y": E.APPLICATION}, [("Y", R.DEPENDS_ON, "X")])
    impact = run(g, K.REMOVE, "X")
    plan = build_plan(g, impact, assess_risk(g, impact, AC.risk, MAT), MAT)
    codes = {q.code for q in plan.open_questions}
    assert {"unknown_strength", "no_owner", "missing_financial_exposure"} <= codes


def test_entity_record_attributes_do_not_leak_between_copies() -> None:
    a = EntityRecord("a", "A", E.SYSTEM, attributes={"k": 1})
    b = replace(a, attributes={"k": 2})
    assert a.attributes["k"] == 1 and b.attributes["k"] == 2
