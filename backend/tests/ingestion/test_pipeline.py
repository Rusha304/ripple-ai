"""End-to-end ingestion of the synthetic demo corpus through the real pipeline."""

from __future__ import annotations

from pathlib import Path

import pytest
from ripple.domain.model import RelationType, VerificationStatus
from ripple.persistence.graph_store import relationship_id
from ripple.services.container import Services, build_services
from ripple.services.ingestion import IngestionService
from ripple.services.reviews import ReviewService
from ripple.services.seed import demo_files, seed_demo
from ripple.settings import Settings


@pytest.fixture(scope="module")
def seeded(tmp_path_factory: pytest.TempPathFactory) -> tuple[Services, IngestionService]:
    d = tmp_path_factory.mktemp("seed")
    svc = build_services(Settings(data_dir=d), start_recorder=False)
    ing = IngestionService(svc)
    out = seed_demo(svc, ing)
    assert out["seeded"] and out.get("processed") == len(demo_files())
    return svc, ing


def _rid(g, s: str, rel: str, t: str) -> str:  # type: ignore[no-untyped-def]
    names = {g.node(n).name: n for n in g.node_ids()}
    return relationship_id(names[s], names[t], RelationType(rel))


def test_demo_graph_size_and_provenance(seeded: tuple[Services, IngestionService]) -> None:
    svc, _ = seeded
    g = svc.graph.load()
    assert 100 <= g.node_count() <= 120
    assert 200 <= g.edge_count() <= 320
    assert all(e.evidence_count >= 1 for e in g.edges()), "every relationship must have provenance"
    jobs = svc.jobs.list_all(limit=200)
    assert all(j["status"] == "succeeded" for j in jobs), [j["error"] for j in jobs if j["error"]]


def test_hidden_dependencies_are_discovered_from_prose(
    seeded: tuple[Services, IngestionService],
) -> None:
    svc, _ = seeded
    g = svc.graph.load()
    for s, rel, t in [
        ("Support Ticketing System", "READS_FROM", "Billing API"),
        ("Collections Workbench", "READS_FROM", "Billing Database"),
        ("Chargeback Manager", "READS_FROM", "Legacy Billing System"),
        ("Month-End Close", "DEPENDS_ON", "Finance ETL Pipeline"),
        ("Billing API", "DEPENDS_ON", "Subscription Service"),
    ]:
        rid = _rid(g, s, rel, t)
        assert g.has_edge(rid), f"missing {s} {rel} {t}"
        assert g.edge(rid).status is VerificationStatus.INFERRED_RULE


def test_planted_conflict_injection_and_ambiguity_reach_review(
    seeded: tuple[Services, IngestionService],
) -> None:
    svc, _ = seeded
    counts = svc.reviews.counts()
    assert counts.get("conflict", 0) >= 1
    assert counts.get("injection_suspected", 0) >= 1
    assert counts.get("ambiguous_entity", 0) >= 1
    assert counts.get("uncertain_statement", 0) >= 1
    assert counts.get("new_entity", 0) >= 1
    g = svc.graph.load()
    kb = _rid(g, "Knowledge Base", "DEPENDS_ON", "CRM Platform")
    assert g.edge(kb).status is VerificationStatus.CONFLICTING
    names = {g.node(n).name for n in g.node_ids()}
    assert "Billing Api Gateway" not in names, "near-duplicates must not be created silently"
    assert "Fraud Rules Engine" not in names


def test_identical_upload_is_not_reprocessed(seeded: tuple[Services, IngestionService]) -> None:
    svc, ing = seeded
    name, path = demo_files()[3]
    v = svc.graph.current_version()
    out = ing.submit(name, path.read_bytes(), "t", wait=True)
    assert out.status == "unchanged" and out.job_id is None
    dup = ing.submit("copy-of-" + name, path.read_bytes(), "t", wait=True)
    assert dup.status == "duplicate"
    assert svc.graph.current_version() == v


def test_incremental_reingest_retires_only_unsupported_relationships(
    seeded: tuple[Services, IngestionService],
) -> None:
    svc, ing = seeded
    g0 = svc.graph.load()
    postmortem = "2026-03-billing-api-outage-postmortem.txt"
    hidden = _rid(g0, "Support Ticketing System", "READS_FROM", "Billing API")
    also_structured = _rid(g0, "Payment Collection", "DEPENDS_ON", "Billing API")
    assert g0.has_edge(hidden) and g0.has_edge(also_structured)
    jobs_before = len(svc.jobs.list_all(limit=500))
    # the document is edited: the sentence about invoice PDFs is removed
    path = dict(demo_files())[postmortem]
    edited = "\n".join(ln for ln in path.read_text().splitlines() if "invoice PDFs" not in ln)
    out = ing.submit(postmortem, edited.encode(), "t", wait=True)
    assert out.status == "processed"
    assert len(svc.jobs.list_all(limit=500)) == jobs_before + 1, (
        "only the changed document is processed"
    )
    g1 = svc.graph.load()
    assert not g1.has_edge(hidden), "a relationship only the old version supported is retired"
    assert g1.has_edge(also_structured), "a relationship other documents support survives"
    assert svc.graph.load(g0.version).has_edge(hidden), "history is preserved"


def test_review_decisions_change_the_graph_and_are_audited(
    seeded: tuple[Services, IngestionService],
) -> None:
    svc, _ = seeded
    items = svc.reviews.list_all(status="open", kind="inferred_relationship")
    item = items[0]
    rs = ReviewService(svc)
    res = rs.decide(item["id"], "confirm", "reviewer")
    g = svc.graph.load()
    assert g.edge(item["payload"]["relationship_id"]).status is VerificationStatus.CONFIRMED
    assert res["graph_version"] == g.version
    assert svc.audit.list_all(object_type="review_item", object_id=str(item["id"]))


def test_failed_parse_leaves_graph_untouched(tmp_path: Path) -> None:
    svc = build_services(Settings(data_dir=tmp_path), start_recorder=False)
    ing = IngestionService(svc)
    # valid PDF header but unparsable body: validation passes, parsing fails
    out = ing.submit("broken.pdf", b"%PDF-1.4\n%garbage that is not a pdf", "t", wait=True)
    assert out.status == "failed"
    assert svc.graph.current_version() == 0
    job = svc.jobs.get(out.job_id)  # type: ignore[arg-type]
    assert job["status"] == "failed" and job["error"]
