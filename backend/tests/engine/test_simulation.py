"""Counterfactual simulation: isolation, determinism and derived (not hardcoded) differences."""

from __future__ import annotations

from ripple.config import default_analysis_config
from ripple.domain.model import Criticality as C
from ripple.domain.model import EntityRecord, EntityType, Redundancy
from ripple.graph.overlay import AddEntity, RemoveEntity, Retarget
from ripple.graph.view import fingerprint
from ripple.simulation.engine import op_from_json, op_json, simulate
from ripple.simulation.strategies import (
    Phase,
    ReplacementSpec,
    Strategy,
    consumer_edges,
    default_strategies,
)

from tests.helpers import E, R, graph

CFG = default_analysis_config()


def _billing():  # type: ignore[no-untyped-def]
    return graph(
        {
            "Bill": (E.SYSTEM, C.CRITICAL, Redundancy.NONE),
            "Api": (E.API, C.CRITICAL, Redundancy.NONE),
            "Inv": (E.APPLICATION, C.HIGH, Redundancy.UNKNOWN),
            "Rep": (E.APPLICATION, C.LOW, Redundancy.UNKNOWN),
            "DB": (E.DATABASE, C.HIGH, Redundancy.PARTIAL),
            "Invoicing": (E.PROCESS, C.CRITICAL, Redundancy.UNKNOWN),
            "Close": (E.PROCESS, C.CRITICAL, Redundancy.UNKNOWN),
            "CRM": (E.SYSTEM, C.HIGH, Redundancy.FULL),
            "Refunds": (E.FINANCIAL_OPERATION, C.CRITICAL, Redundancy.UNKNOWN),
            "Team": E.TEAM,
            "SOX": E.COMPLIANCE_REQUIREMENT,
        },
        [
            ("Api", R.DEPENDS_ON, "Bill", 1.0),
            ("Inv", R.READS_FROM, "Bill", 0.9),
            ("Rep", R.READS_FROM, "Bill", 0.5),
            ("Bill", R.WRITES_TO, "DB", 1.0),
            ("Close", R.DEPENDS_ON, "DB", 1.0),
            ("Invoicing", R.DEPENDS_ON, "Inv", 1.0),
            ("Invoicing", R.DEPENDS_ON, "Api", 1.0),
            ("Bill", R.READS_FROM, "CRM", 0.9),
            ("Bill", R.OWNED_BY, "Team"),
            ("Bill", R.CONSTRAINED_BY, "SOX"),
            ("Refunds", R.DEPENDS_ON, "Api", 1.0),
        ],
    )


def _spec() -> ReplacementSpec:
    return ReplacementSpec(
        "Bill",
        EntityRecord("New", "New Billing", EntityType.SYSTEM, C.CRITICAL, Redundancy.PARTIAL),
    )


def test_consumers_are_derived_from_contract_rules() -> None:
    g = _billing()
    assert [c for _e, c in consumer_edges(g, "Bill", CFG.rules)] == ["Api", "Inv", "Rep"]


def test_strategies_never_mutate_the_base_and_are_reproducible() -> None:
    g = _billing()
    before = fingerprint(g)
    a = simulate(g, default_strategies(g, _spec(), CFG.rules), CFG)
    b = simulate(g, default_strategies(g, _spec(), CFG.rules), CFG)
    assert fingerprint(g) == before
    assert a["isolation_verified"] and a["base_fingerprint"] == before
    assert a["result_hash"] == b["result_hash"]


def test_strategy_differences_come_from_the_operations() -> None:
    g = _billing()
    res = {
        s["key"]: s
        for s in simulate(g, default_strategies(g, _spec(), CFG.rules), CFG)["strategies"]
    }
    imm, ph, par, comp = res["immediate"], res["phased"], res["parallel"], res["compat_layer"]
    # immediate does everything at once; phased spreads it over waves (low criticality first)
    assert imm["comparison"]["phases"] == 1 and ph["comparison"]["phases"] == 2 + 3
    assert ph["comparison"]["peak_risk"] < imm["comparison"]["peak_risk"]
    wave1 = ph["phases"][1]
    assert {t["id"] for t in wave1["top_impacted"]} >= {"Rep"} and "Api" not in {
        t["id"] for t in wave1["top_impacted"]
    }
    # the adapter keeps consumers on the old interface but becomes a new single point of failure
    assert comp["comparison"]["new_spofs"] == ["New-compat-adapter"]
    assert comp["phases"][1]["material_impacted"] == 0
    # nothing is left attached to the old system in any default strategy
    assert all(s["comparison"]["broken_dependencies"] == 0 for s in res.values())
    # every strategy inherits the old system's obligations
    assert all("SOX" in s["comparison"]["compliance_checks"] for s in (imm, ph))
    assert par["assumptions"]["validated_parity"] == 950_000


def test_custom_scenario_that_forgets_a_consumer_reports_broken_dependencies() -> None:
    g = _billing()
    new = EntityRecord("New", "New Billing", EntityType.SYSTEM)
    api_edge = next(e.id for e in g.in_edges("Bill") if e.source == "Api")
    custom = Strategy(
        "custom",
        "Rushed cut-over",
        "Moves only the API",
        {},
        (
            Phase(
                "Cut-over",
                "",
                (AddEntity(new), Retarget(api_edge, "Bill", "New"), RemoveEntity("Bill")),
            ),
        ),
    )
    out = simulate(g, [custom], CFG)["strategies"][0]
    broken = out["phases"][0]["broken_dependencies"]
    assert len(broken) == 3  # Inv and Rep still read from it, and the DB still receives its writes
    assert out["comparison"]["cutovers_without_fallback"] == 1


def test_operations_round_trip_through_json() -> None:
    g = _billing()
    for strat in default_strategies(g, _spec(), CFG.rules):
        for ph in strat.phases:
            for op in ph.ops:
                assert op_from_json(op_json(op)) == op
