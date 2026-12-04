"""API integration tests against the real app with the model server unreachable."""

from __future__ import annotations

import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from ripple.api.app import create_app
from ripple.settings import Settings

PW = "test-password-123"


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    os.environ["RIPPLE_DEMO_PASSWORD"] = PW
    d = tmp_path_factory.mktemp("api")
    app = create_app(Settings(data_dir=d, ollama_url="http://127.0.0.1:9", seed_demo=True))
    with TestClient(app) as c:
        yield c


def login(c: TestClient, user: str) -> dict[str, str]:
    r = c.post("/api/auth/login", json={"username": user, "password": PW})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


@pytest.fixture(scope="module")
def analyst(client: TestClient) -> dict[str, str]:
    return login(client, "analyst")


@pytest.fixture(scope="module")
def reviewer(client: TestClient) -> dict[str, str]:
    return login(client, "reviewer")


@pytest.fixture(scope="module")
def admin(client: TestClient) -> dict[str, str]:
    return login(client, "admin")


def test_authentication_is_required_and_enforced(client: TestClient) -> None:
    assert client.get("/api/graph", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert (
        client.post(
            "/api/auth/login", json={"username": "analyst", "password": "wrong-pass"}
        ).status_code
        == 401
    )
    r = client.post("/api/auth/login", json={"username": "reviewer", "password": PW})
    assert "ripple_session" in r.cookies
    assert client.get("/api/auth/me").json()["role"] == "reviewer"  # cookie session


def test_roles_are_enforced_on_the_server(
    client: TestClient, reviewer: dict[str, str], analyst: dict[str, str]
) -> None:
    body = {"kind": "REMOVE", "targets": ["message-bus"]}
    assert client.post("/api/assessments", json=body, headers=reviewer).status_code == 403
    assert client.get("/api/audit", headers=analyst).status_code == 403
    assert client.get("/api/users", headers=analyst).status_code == 403


def test_demo_graph_and_planted_findings(client: TestClient, analyst: dict[str, str]) -> None:
    g = client.get("/api/graph", headers=analyst).json()
    assert 100 <= len(g["nodes"]) <= 120 and 200 <= len(g["edges"]) <= 320
    an = client.get("/api/graph/analysis", headers=analyst).json()
    spofs = {s["id"] for s in an["spofs"]["entities"]}
    assert {"identity-provider", "legacy-billing-system"} <= spofs
    cycles = [set(c["nodes"]) for c in an["cycles"]]
    assert {"billing-api", "subscription-service"} in cycles
    # orders publish to the bus and inventory reads from it, so the bus joins that cycle
    assert any({"inventory-management-system", "order-management-system"} <= c for c in cycles)
    conflicts = {(c["entity"], c["metric"]) for c in an["policy_conflicts"]}
    assert ("billing-database", "retention") in conflicts


def test_structured_assessment_is_deterministic_cached_and_reproducible(
    client: TestClient, analyst: dict[str, str]
) -> None:
    body = {"kind": "REMOVE", "targets": ["message-bus"], "title": "Decommission the Message Bus"}
    r1 = client.post("/api/assessments", json=body, headers=analyst)
    assert r1.status_code == 201, r1.text
    out1 = r1.json()
    assert out1["cached"] is False
    ops = {o["name"]: o for o in out1["trace"]["operations"]}
    assert ops["impact_analysis"]["status"] == "done"
    assert (
        ops["ai_narrative"]["selected"] is False and "unavailable" in ops["ai_narrative"]["reason"]
    )
    r2 = client.post("/api/assessments", json=body, headers=analyst).json()
    assert r2["cached"] is True and r2["assessment_id"] == out1["assessment_id"]
    a = client.get(f"/api/assessments/{out1['assessment_id']}", headers=analyst).json()
    names = {i["name"] for i in a["result"]["impact"]["impacted"]}
    assert {"Inventory Management System", "Shipping Integration Hub"} <= names
    assert a["result"]["risk"]["factors"] and a["result"]["plan"]["tasks"]
    rep = client.post(f"/api/assessments/{out1['assessment_id']}/reproduce", headers=analyst).json()
    assert rep["match"] and rep["graph_fingerprint_match"]


def test_review_workflow_and_separation_of_duties(
    client: TestClient, analyst: dict[str, str], reviewer: dict[str, str], admin: dict[str, str]
) -> None:
    aid = client.post(
        "/api/assessments",
        json={"kind": "MODIFY_INTERFACE", "targets": ["billing-api"]},
        headers=analyst,
    ).json()["assessment_id"]
    assert (
        client.post(
            f"/api/assessments/{aid}/review",
            json={"decision": "approve", "comment": "ok"},
            headers=analyst,
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/assessments/{aid}/review",
            json={"decision": "approve", "comment": ""},
            headers=reviewer,
        ).status_code
        == 400
    )
    ok = client.post(
        f"/api/assessments/{aid}/review",
        json={"decision": "approve", "comment": "Checked the plan."},
        headers=reviewer,
    )
    assert ok.status_code == 200 and ok.json()["status"] == "approved"
    stale = client.post(
        f"/api/assessments/{aid}/review",
        json={"decision": "reject", "comment": "x", "expected_row_version": 1},
        headers=reviewer,
    )
    assert stale.status_code == 409
    trail = client.get(
        f"/api/audit?object_type=assessment&object_id={aid}", headers=reviewer
    ).json()
    assert {e["action"] for e in trail} >= {"assessment.created", "assessment.approve"}


def test_planner_answers_dependency_questions_without_analysis_or_ai(
    client: TestClient, analyst: dict[str, str]
) -> None:
    r = client.post(
        "/api/ask", json={"text": "Which systems depend on the Billing API?"}, headers=analyst
    ).json()
    assert r["type"] == "answer"
    names = {i["name"] for i in r["answer"]["items"]}
    assert {"Payment Collection", "Support Ticketing System", "Refund Service"} <= names
    selected = [o["name"] for o in r["trace"]["operations"] if o["selected"]]
    assert selected == ["load_graph", "route_request", "graph_query"]


def test_planner_interprets_plain_language_with_rules(
    client: TestClient, analyst: dict[str, str]
) -> None:
    r = client.post(
        "/api/ask",
        json={"text": "Decommission the Warehouse Management System next quarter"},
        headers=analyst,
    )
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["type"] == "assessment"
    assert out["trace"]["interpretation"]["method"] == "rules"
    assert out["trace"]["interpretation"]["kind"] == "REMOVE"


def test_unclear_requests_ask_for_clarification_when_no_model(
    client: TestClient, analyst: dict[str, str]
) -> None:
    r = client.post(
        "/api/ask", json={"text": "Make our operations more efficient somehow"}, headers=analyst
    )
    assert r.status_code == 422
    assert r.json()["error"] == "ClarificationNeeded"


def test_replacement_assessment_includes_strategy_simulation(
    client: TestClient, analyst: dict[str, str]
) -> None:
    r = client.post(
        "/api/ask",
        json={"text": "Replace the Legacy Billing System with a cloud billing platform"},
        headers=analyst,
    ).json()
    a = client.get(f"/api/assessments/{r['assessment_id']}", headers=analyst).json()
    sim = a["result"]["simulation"]
    assert {s["key"] for s in sim["strategies"]} == {
        "immediate",
        "phased",
        "parallel",
        "compat_layer",
    }
    assert sim["isolation_verified"]
    impacted = {i["name"] for i in a["result"]["impact"]["impacted"]}
    assert {"Invoicing", "Billing API", "Chargeback Manager"} <= impacted
    gov = {g["name"] for g in a["result"]["impact"]["governance"]}
    assert "SOX Financial Controls" in gov


def test_simulation_workspace_with_optimistic_concurrency(
    client: TestClient, analyst: dict[str, str]
) -> None:
    body = {
        "target": "legacy-billing-system",
        "replacement_name": "Cloud Billing Platform",
        "parity": 0.8,
    }
    r = client.post("/api/simulations", json=body, headers=analyst)
    assert r.status_code == 201, r.text
    sid = r.json()["simulation_id"]
    ok = client.put(
        f"/api/simulations/{sid}",
        json={**body, "parity": 0.9, "expected_row_version": 1},
        headers=analyst,
    )
    assert ok.status_code == 200 and ok.json()["row_version"] == 2
    stale = client.put(
        f"/api/simulations/{sid}", json={**body, "expected_row_version": 1}, headers=analyst
    )
    assert stale.status_code == 409


def test_document_upload_dedup_and_validation(client: TestClient, analyst: dict[str, str]) -> None:
    text = b"Integration note\n\nThe Returns Portal reads order history from the Order Management System.\n"
    files = {"file": ("returns-note.txt", text, "text/plain")}
    r = client.post("/api/documents", files=files, data={"wait": "true"}, headers=analyst).json()
    assert r["status"] == "processed"
    again = client.post(
        "/api/documents",
        files={"file": ("returns-note.txt", text, "text/plain")},
        data={"wait": "true"},
        headers=analyst,
    ).json()
    assert again["status"] == "unchanged"
    bad = client.post(
        "/api/documents",
        files={"file": ("x.exe", b"MZ", "application/octet-stream")},
        headers=analyst,
    )
    assert bad.status_code == 422


def test_review_queue_decision_creates_a_graph_version(
    client: TestClient, analyst: dict[str, str]
) -> None:
    items = client.get("/api/reviews?kind=inferred_relationship", headers=analyst).json()
    before = client.get("/api/health").json()["graph_version"]
    r = client.post(
        f"/api/reviews/{items[0]['id']}/decision", json={"action": "confirm"}, headers=analyst
    )
    assert r.status_code == 200 and r.json()["graph_version"] == before + 1


def test_entity_edits_use_optimistic_concurrency(
    client: TestClient, analyst: dict[str, str]
) -> None:
    created = client.post(
        "/api/entities", json={"name": "Temporary Test System", "type": "system"}, headers=analyst
    ).json()
    eid = created["id"]
    ent = client.get(f"/api/entities/{eid}", headers=analyst).json()
    upd = {
        "name": "Temporary Test System",
        "type": "system",
        "criticality": "low",
        "expected_row_version": ent["row_version"],
    }
    assert client.put(f"/api/entities/{eid}", json=upd, headers=analyst).status_code == 200
    assert client.put(f"/api/entities/{eid}", json=upd, headers=analyst).status_code == 409
    assert client.delete(f"/api/entities/{eid}", headers=analyst).status_code == 200


def test_concurrent_identical_requests_produce_one_assessment(
    client: TestClient, analyst: dict[str, str]
) -> None:
    body = {"kind": "REMOVE", "targets": ["email-notification-service"]}

    def go(_: int) -> int:
        r = client.post("/api/assessments", json=body, headers=analyst)
        assert r.status_code == 201, r.text
        return int(r.json()["assessment_id"])

    with ThreadPoolExecutor(max_workers=6) as pool:
        ids = set(pool.map(go, range(6)))
    assert len(ids) == 1


def test_analytics_reports_measured_metrics(client: TestClient, analyst: dict[str, str]) -> None:
    client.app.state  # noqa: B018 - touch app to keep fixture alive
    import time

    time.sleep(2.5)  # let the metrics recorder flush
    s = client.get("/api/analytics/summary", headers=analyst).json()
    assert s["api"]["all"]["n"] > 0
    assert s["graph_analysis"]["n"] > 0
    assert s["cache"]["assessment_hits"] >= 1
    assert s["ingestion"]["processed"] >= 41
    assert s["ai"]["status"]["available"] is False


def test_static_security_headers(client: TestClient) -> None:
    r = client.get("/api/health")
    assert r.headers["X-Content-Type-Options"] == "nosniff"


def test_paths_never_escape_the_frontend_directory(client: TestClient) -> None:
    r = client.get("/../../pyproject.toml")
    assert "[project]" not in r.text
    assert Path("pyproject.toml").exists()
