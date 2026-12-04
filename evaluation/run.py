"""Evaluation harness. Reports measured results, including misses.

Usage:
  uv run python -m evaluation.run                      # deterministic suites
  uv run python -m evaluation.run --ai qwen2.5:7b --ai qwen3:4b   # plus model-based suites

Data:
- evaluation/dev/demo_relations.json  development ground truth (used while building rules)
- evaluation/heldout/                  held-out organisation, frozen by MANIFEST.sha256 before
                                       any extraction or engine code was written; never used
                                       to tune rules. Its integrity is checked before use.

Results: evaluation/results/*.json, rendered by the engineering analytics page.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ripple.config import default_analysis_config
from ripple.domain.canonical import canonical_hash
from ripple.domain.model import (
    ChangeKind,
    ChangeSpec,
    EdgeRecord,
    EntityRecord,
    EntityType,
    RelationType,
    Tier,
)
from ripple.graph.impact import analyze_change
from ripple.graph.view import BaseGraph, fingerprint
from ripple.persistence.graph_store import slugify

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parent
OUT = ROOT / "results"
HELD = ROOT / "heldout"
CFG = default_analysis_config()
FAMILIES = [{"DEPENDS_ON", "USES", "READS_FROM"}, {"GOVERNED_BY", "CONSTRAINED_BY"}]


def fam(rel: str) -> str:
    for f in FAMILIES:
        if rel in f:
            return "|".join(sorted(f))
    return rel


def prf(tp: int, fp: int, fn: int) -> tuple[float, float, float]:
    p = tp / (tp + fp) if tp + fp else 1.0
    r = tp / (tp + fn) if tp + fn else 1.0
    f = 2 * p * r / (p + r) if p + r else 0.0
    return round(p, 3), round(r, 3), round(f, 3)


def write(name: str, payload: dict[str, Any]) -> None:
    import platform

    OUT.mkdir(parents=True, exist_ok=True)
    env = {
        "python": platform.python_version(),
        "machine": platform.machine(),
        "os": platform.system(),
    }
    payload = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "environment": env,
        **payload,
    }
    (OUT / f"{name}.json").write_text(json.dumps(payload, indent=2) + "\n")
    print(f"wrote {OUT / f'{name}.json'}")


def verify_heldout() -> None:
    manifest = (HELD / "MANIFEST.sha256").read_text().split("\n")
    for line in filter(None, manifest):
        digest, rel = line.split(maxsplit=1)
        actual = hashlib.sha256((HELD / rel).read_bytes()).hexdigest()
        if actual != digest:
            raise SystemExit(
                f"held-out file {rel} changed since it was frozen; refusing to evaluate"
            )


# ---------------------------------------------------------------------------
def _services(d: Path, ai_model: str | None = None) -> Any:
    from ripple.ai.service import AIService
    from ripple.services.container import build_services
    from ripple.services.ingestion import IngestionService
    from ripple.settings import Settings

    st = Settings(
        data_dir=d,
        ai_enabled=ai_model is not None,
        **({} if ai_model else {"ollama_url": "http://127.0.0.1:9"}),
    )
    svc = build_services(st, start_recorder=False)
    ai = AIService(svc, model=ai_model) if ai_model else None
    return svc, IngestionService(svc, ai), ai


def _predicted_by_doc(svc: Any, method: str | None = None) -> dict[str, set[tuple[str, str, str]]]:
    from sqlalchemy import text

    g = svc.graph.load()
    name = {n: g.node(n).name for n in g.node_ids()}
    q = (
        "select r.source_id, r.type, r.target_id, d.filename from evidence e join relationships r on r.id = e.relationship_id "
        "join document_versions dv on dv.id = e.document_version_id join documents d on d.id = dv.document_id "
        "where e.polarity = 'supports'" + (" and e.method = :m" if method else "")
    )
    out: dict[str, set[tuple[str, str, str]]] = {}
    with svc.engine.connect() as c:
        for s, t, tg, fn in c.execute(text(q), {"m": method} if method else {}):
            out.setdefault(fn, set()).add((name.get(s, s), t, name.get(tg, tg)))
    return out


def _score(
    pred: set[tuple[str, str, str]],
    req: set[tuple[str, str, str]],
    optional: set[tuple[str, str, str]],
    family: bool,
) -> tuple[int, int, int]:
    f = (lambda x: (x[0], fam(x[1]), x[2])) if family else (lambda x: x)
    got, want, opt = {f(x) for x in pred}, {f(x) for x in req}, {f(x) for x in optional}
    return len(got & want), len(got - want - opt), len(want - got)


def eval_extraction(models: list[str]) -> dict[str, Any]:
    verify_heldout()
    dev_truth = json.loads((ROOT / "dev" / "demo_relations.json").read_text())["documents"]
    ann = json.loads((HELD / "annotations.json").read_text())["documents"]
    rows: list[list[Any]] = []
    misses: dict[str, list[str]] = {}
    timing: list[list[Any]] = []
    for model in [None, *models]:
        label = "rules only" if model is None else f"rules + {model}"
        # development set: the synthetic demo corpus
        tmp = Path(tempfile.mkdtemp(prefix="ripple-eval-"))
        try:
            from ripple.services.seed import seed_demo

            svc, ing, _ai = _services(tmp / "dev", model)
            t0 = time.perf_counter()
            seed_demo(svc, ing)
            dev_s = time.perf_counter() - t0
            pred = _predicted_by_doc(svc)
            tot = {"exact": [0, 0, 0], "family": [0, 0, 0]}
            for path, info in dev_truth.items():
                if not info.get("prose"):
                    continue
                got = pred.get(Path(path).name, set())
                req = {tuple(r) for r in info["relations"]}
                for k, famflag in (("exact", False), ("family", True)):
                    tp, fp, fn = _score(got, req, set(), famflag)  # type: ignore[arg-type]
                    tot[k] = [tot[k][0] + tp, tot[k][1] + fp, tot[k][2] + fn]
            for k in ("exact", "family"):
                rows.append(["development (demo prose)", label, k, *tot[k], *prf(*tot[k])])
            # held-out organisation
            svc2, ing2, _ = _services(tmp / "held", model)
            t1 = time.perf_counter()
            ing2.submit(
                "inventory.csv",
                (HELD / "documents" / "inventory.csv").read_bytes(),
                "eval",
                wait=True,
            )
            for doc in sorted(ann):
                ing2.submit(doc, (HELD / "documents" / doc).read_bytes(), "eval", wait=True)
            held_s = time.perf_counter() - t1
            pred2 = _predicted_by_doc(svc2)
            tot = {"exact": [0, 0, 0], "family": [0, 0, 0]}
            violations = 0
            miss_list: list[str] = []
            for doc, info in ann.items():
                got = pred2.get(doc, set())
                req = {(r["source"], r["type"], r["target"]) for r in info["required"]}
                opt = {(r["source"], r["type"], r["target"]) for r in info["optional"]}
                for k, famflag in (("exact", False), ("family", True)):
                    tp, fp, fn = _score(got, req, opt, famflag)
                    tot[k] = [tot[k][0] + tp, tot[k][1] + fp, tot[k][2] + fn]
                for r in info["must_not"]:
                    if any(
                        g[0] == r["source"] and g[2] == r["target"] and fam(g[1]) == fam(r["type"])
                        for g in got
                    ):
                        violations += 1
                miss_list += [f"{doc}: {s} {t} {tg}" for s, t, tg in sorted(req - got)]
            for k in ("exact", "family"):
                rows.append(["held-out (never tuned on)", label, k, *tot[k], *prf(*tot[k])])
            rows.append(
                [
                    "held-out (never tuned on)",
                    label,
                    "negated or uncertain statements turned into links",
                    violations,
                    None,
                    None,
                    None,
                    None,
                    None,
                ]
            )
            misses[label] = miss_list
            timing.append([label, round(dev_s, 1), round(held_s, 1)])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    return {"rows": rows, "misses": misses, "timing": timing}


# ---------------------------------------------------------------------------
def _heldout_graph() -> BaseGraph:
    import csv

    inv = list(csv.DictReader((HELD / "documents" / "inventory.csv").read_text().splitlines()))
    ents = {
        r["name"]: EntityRecord(slugify(r["name"]), r["name"], EntityType(r["type"])) for r in inv
    }
    ann = json.loads((HELD / "annotations.json").read_text())["documents"]
    edges: dict[str, EdgeRecord] = {}
    for info in ann.values():
        for r in info["required"]:
            s, t = ents[r["source"]].id, ents[r["target"]].id
            eid = f"{s}|{r['type']}|{t}"
            edges[eid] = EdgeRecord(eid, s, t, RelationType(r["type"]))
    return BaseGraph(ents.values(), edges.values(), version=1)


def eval_impact() -> dict[str, Any]:
    verify_heldout()
    g = _heldout_graph()
    exp = json.loads((HELD / "impact_expectations.json").read_text())
    material = round(exp["scoring"]["material_threshold"] * 1_000_000)
    rows, detail = [], []
    totals = {"all": [0, 0, 0], "material": [0, 0, 0]}
    for sc in exp["scenarios"]:
        targets = tuple(slugify(t) for t in sc["change"]["targets"])
        res = analyze_change(
            g, ChangeSpec(ChangeKind(sc["change"]["kind"]), targets), CFG.rules, CFG.engine
        )
        name = {n: g.node(n).name for n in g.node_ids()}
        marginal = set(sc["marginal"])
        expected = (set(sc["impacted"]) | set(sc["at_risk"])) - marginal
        for key, items in (
            ("all", res.impacted),
            ("material", [i for i in res.impacted if i.score >= material]),
        ):
            pred = {name[i.id] for i in items} - marginal
            tp, fp, fn = len(pred & expected), len(pred - expected), len(expected - pred)
            totals[key] = [a + b for a, b in zip(totals[key], [tp, fp, fn], strict=True)]
            p, r, f = prf(tp, fp, fn)
            rows.append([sc["id"], sc["title"], key, tp, fp, fn, p, r, f])
            if key == "all":
                tier_ok = sum(
                    1
                    for i in res.impacted
                    if (name[i.id] in sc["impacted"]) == (i.tier is Tier.IMPACTED)
                    and name[i.id] in expected
                )
                detail.append(
                    {
                        "scenario": sc["id"],
                        "false_positives": sorted(pred - expected),
                        "missed": sorted(expected - pred),
                        "tier_agreement": f"{tier_ok}/{len(pred & expected)}",
                    }
                )
    for key in ("all", "material"):
        rows.append(["TOTAL", "", key, *totals[key], *prf(*totals[key])])
    return {"rows": rows, "detail": detail}


# ---------------------------------------------------------------------------
def eval_discovery() -> list[list[Any]]:
    """Dependency discovery: the graph ingestion builds versus the graph the documents describe."""
    from ripple.services.seed import seed_demo

    from synthetic.enterprise import (
        GOVERNANCE,
        PROCESSES,
        PROSE_DOCS,
        STRUCTURED_RELATIONS,
        SYSTEMS,
        TEAMS,
        VENDORS,
    )

    expected: set[tuple[str, str, str]] = {(s, r, t) for s, r, t, *_ in STRUCTURED_RELATIONS}
    expected |= {(t, "OWNED_BY", d) for t, d in TEAMS.items()}
    expected |= {(n, "OWNED_BY", v[3]) for n, v in SYSTEMS.items()}
    expected |= {(n, "OWNED_BY", v[2]) for n, v in PROCESSES.items()}
    expected |= {(n, "OWNED_BY", v[2]) for n, v in VENDORS.items()}
    expected |= {(n, "OWNED_BY", v[1]) for n, v in GOVERNANCE.items()}
    refuted = set()
    for _p, _t, _k, sections in PROSE_DOCS:
        for _h, sents in sections:
            for _s, anns in sents:
                for a in anns:
                    if a[0] == "NOT":
                        refuted.add((a[1], a[2], a[3]))
                    elif a[0] != "UNCERTAIN":
                        expected.add((a[0], a[1], a[2]))
    tmp = Path(tempfile.mkdtemp(prefix="ripple-eval-"))
    try:
        svc, ing, _ = _services(tmp / "d")
        seed_demo(svc, ing)
        g = svc.graph.load()
        name = {n: g.node(n).name for n in g.node_ids()}
        got = {(name[e.source], e.type.value, name[e.target]) for e in g.edges()}
        conflicting = {
            (name[e.source], e.type.value, name[e.target])
            for e in g.edges()
            if e.status.value == "conflicting"
        }
        deps = {
            "DEPENDS_ON",
            "USES",
            "READS_FROM",
            "WRITES_TO",
            "INTEGRATES_WITH",
            "PROVIDES_SERVICE_TO",
        }
        rows = []
        for label, flt in (
            ("all relationships", lambda x: True),
            ("operational dependencies only", lambda x: x[1] in deps),
        ):
            E = {x for x in expected if flt(x)}
            G = {x for x in got if flt(x)}
            tp, fp, fn = len(E & G), len(G - E), len(E - G)
            rows.append(
                ["demo enterprise (development)", label, len(E), tp, fp, fn, *prf(tp, fp, fn)]
            )
        rows.append(
            [
                "demo enterprise (development)",
                "refuted relationships flagged conflicting",
                len(refuted),
                len(refuted & conflicting),
                None,
                len(refuted - conflicting),
                None,
                None,
                None,
            ]
        )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    # held-out: the full graph built from inventory + prose versus every annotated relationship
    ann = json.loads((HELD / "annotations.json").read_text())["documents"]
    req = {(r["source"], r["type"], r["target"]) for info in ann.values() for r in info["required"]}
    opt = {(r["source"], r["type"], r["target"]) for info in ann.values() for r in info["optional"]}
    tmp = Path(tempfile.mkdtemp(prefix="ripple-eval-"))
    try:
        svc, ing, _ = _services(tmp / "h")
        ing.submit(
            "inventory.csv", (HELD / "documents" / "inventory.csv").read_bytes(), "eval", wait=True
        )
        for doc in sorted(ann):
            ing.submit(doc, (HELD / "documents" / doc).read_bytes(), "eval", wait=True)
        g = svc.graph.load()
        name = {n: g.node(n).name for n in g.node_ids()}
        got = {(name[e.source], e.type.value, name[e.target]) for e in g.edges()}
        for label, famflag in (("exact type", False), ("type family", True)):
            tp, fp, fn = _score(got, req, opt, famflag)
            rows.append(["held-out organisation", label, len(req), tp, fp, fn, *prf(tp, fp, fn)])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return rows


# ---------------------------------------------------------------------------
def eval_quality(models: list[str]) -> list[list[Any]]:
    rows: list[list[Any]] = []
    # 1. deterministic fixtures and oracle properties via the test-suite
    junit = Path(tempfile.mkdtemp()) / "junit.xml"
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "backend/tests/engine",
            "-q",
            "-p",
            "no:cacheprovider",
            f"--junitxml={junit}",
        ],
        cwd=REPO,
        capture_output=True,
        check=False,
    )
    suite = ET.parse(junit).getroot()
    suite = suite if suite.tag == "testsuite" else suite[0]
    total, failed = (
        int(suite.get("tests", 0)),
        int(suite.get("failures", 0)) + int(suite.get("errors", 0)),
    )
    rows.append(
        [
            "Deterministic graph fixtures and oracle properties",
            f"{total - failed}/{total} tests pass",
            "100% correctness",
            "met" if failed == 0 else "missed",
        ]
    )
    # 2. reproducibility across processes and hash seeds
    script = "from evaluation.run import flagship_hash; print(flagship_hash())"
    hashes = {
        subprocess.run(
            [sys.executable, "-c", script],
            cwd=REPO,
            capture_output=True,
            text=True,
            env={**__import__("os").environ, "PYTHONHASHSEED": s},
        ).stdout.strip()
        for s in ("0", "1", "2024")
    }
    rows.append(
        [
            "Deterministic reproducibility",
            f"{len(hashes)} distinct result hash across 3 processes",
            "identical",
            "met" if len(hashes) == 1 else "missed",
        ]
    )
    # 3. demo-level checks: citation validity, isolation, reprocessing, recovery
    from ripple.services.seed import demo_files, seed_demo
    from ripple.simulation.engine import simulate
    from ripple.simulation.strategies import ReplacementSpec, default_strategies
    from sqlalchemy import text

    tmp = Path(tempfile.mkdtemp(prefix="ripple-eval-"))
    try:
        svc, ing, _ = _services(tmp / "q")
        seed_demo(svc, ing)
        with svc.engine.connect() as c:
            ev = (
                c.execute(
                    text(
                        "select e.quote, e.passage_id, e.char_start, e.char_end, p.text as ptext, dv.text as dtext, "
                        "rv.status from evidence e join relationship_versions rv on rv.relationship_id = e.relationship_id "
                        "and rv.valid_to is null left join passages p on p.id = e.passage_id left join document_versions dv "
                        "on dv.id = e.document_version_id where e.valid_to is null and e.polarity = 'supports'"
                    )
                )
                .mappings()
                .all()
            )
        verified = [r for r in ev if r["status"] == "confirmed"]

        def valid(r: Any) -> bool:
            if not r["passage_id"] or r["ptext"] is None:
                return False
            q = re.sub(r"\s+", " ", r["quote"]).strip().lower()
            pt = re.sub(r"\s+", " ", r["ptext"]).lower()
            span_ok = (
                r["char_start"] is None
                or (r["dtext"] or "")[r["char_start"] : r["char_end"]].strip() != ""
            )
            return bool(q) and (q in pt or pt in q) and span_ok

        ok = sum(1 for r in verified if valid(r))
        rows.append(
            [
                "Citation validity for confirmed relationships",
                f"{ok}/{len(verified)} evidence rows resolve to "
                "an existing passage containing the quote",
                "100%",
                "met" if ok == len(verified) else "missed",
            ]
        )
        ok_all = sum(1 for r in ev if valid(r))
        rows.append(
            [
                "Citation validity for all live evidence",
                f"{ok_all}/{len(ev)}",
                "100%",
                "met" if ok_all == len(ev) else "missed",
            ]
        )
        g = svc.graph.load()
        before = fingerprint(g)
        mutated = 0
        runs = 0
        for target in (
            "legacy-billing-system",
            "message-bus",
            "identity-provider",
            "billing-api",
            "general-ledger",
        ):
            spec = ReplacementSpec(
                target, EntityRecord(f"new-{target}", f"New {target}", g.node(target).type)
            )
            simulate(g, default_strategies(g, spec, CFG.rules), CFG)
            runs += 4
            mutated += int(fingerprint(g) != before)
        mutated += int(svc.graph.load().version != g.version)
        rows.append(
            [
                "Simulation isolation",
                f"{mutated} base-graph mutations across {runs} strategy runs",
                "0",
                "met" if mutated == 0 else "missed",
            ]
        )
        jobs_before = len(svc.jobs.list_all(limit=10_000))
        for nme, path in demo_files():
            ing.submit(nme, path.read_bytes(), "eval", wait=True)
        reproc = len(svc.jobs.list_all(limit=10_000)) - jobs_before
        rows.append(
            [
                "Unnecessary reprocessing of identical documents",
                f"{reproc} jobs for {len(demo_files())} re-uploads",
                "0",
                "met" if reproc == 0 else "missed",
            ]
        )
        # failure recovery: interrupted job, model unavailable, malformed model output
        from ripple.services.assessments import AssessmentRequest, AssessmentService

        dv = svc.docs.create_version(
            document_id="doc-x",
            filename="x.txt",
            title="x",
            sha256="0" * 64,
            size=1,
            media_type="text/plain",
            uploaded_by="eval",
        )
        svc.blobs.put("0" * 64, b"The Billing API depends on the Legacy Billing System.")
        jid = svc.jobs.create(dv["id"])
        svc.jobs.update(jid, status="running", stage="extract")
        interrupted = svc.jobs.mark_interrupted()
        new_job = ing.rerun(jid, "eval", wait=True)
        recovered = jid in interrupted and svc.jobs.get(new_job)["status"] == "succeeded"
        asv = AssessmentService(svc, None)
        out = asv.create(
            AssessmentRequest(kind="REMOVE", targets=["message-bus"], ai_mode="auto"),
            {"username": "eval", "role": "analyst"},
        )
        det_ok = bool(svc.assessments.get(out["assessment_id"])["result"]["impact"]["impacted"])
        rows.append(
            [
                "Failure recovery",
                f"interrupted ingestion recovered: {recovered}; deterministic analysis with no model: {det_ok}",
                "recover",
                "met" if recovered and det_ok else "missed",
            ]
        )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    # 4. risk calculation against a hand calculation
    r = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "backend/tests/engine/test_risk_plan.py::test_risk_score_matches_hand_calculation",
            "-q",
            "-p",
            "no:cacheprovider",
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    rows.append(
        [
            "Risk calculation correctness",
            "matches the hand calculation" if r.returncode == 0 else "mismatch",
            "exact",
            "met" if r.returncode == 0 else "missed",
        ]
    )
    # 5. coverage of deterministic business logic
    cov_json = Path(tempfile.mkdtemp()) / "cov.json"
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "backend/tests",
            "-q",
            "-p",
            "no:cacheprovider",
            "--cov=backend/ripple",
            f"--cov-report=json:{cov_json}",
            "-W",
            "ignore::DeprecationWarning",
        ],
        cwd=REPO,
        capture_output=True,
        check=False,
    )
    if cov_json.exists():
        files = json.loads(cov_json.read_text())["files"]
        det = {
            k: v
            for k, v in files.items()
            if re.search(r"ripple/(graph|risk|planning|domain|simulation)/", k)
        }
        cov_stmts = sum(v["summary"]["num_statements"] for v in det.values())
        cov_hit = sum(v["summary"]["covered_lines"] for v in det.values())
        pct = round(100 * cov_hit / cov_stmts, 1) if cov_stmts else 0.0
        overall = json.loads(cov_json.read_text())["totals"]["percent_covered"]
        rows.append(
            [
                "Test coverage, deterministic packages (graph, risk, planning, domain, simulation)",
                f"{pct}% of {cov_stmts} statements (whole backend {overall:.1f}%)",
                "≥ 90%",
                "met" if pct >= 90 else "missed",
            ]
        )
    # 6. AI output validity and unsupported claims (model-based)
    for model in models:
        rows += eval_ai_outputs(model)
    return rows


def flagship_hash() -> str:
    from synthetic.enterprise import STRUCTURED_RELATIONS  # noqa: F401  (ensures the demo spec imports)

    g = _demo_graph_for_hash()
    res = analyze_change(
        g, ChangeSpec(ChangeKind.REMOVE, ("legacy-billing-system",)), CFG.rules, CFG.engine
    )
    return canonical_hash(res)


def _demo_graph_for_hash() -> BaseGraph:
    from synthetic.enterprise import STRUCTURED_RELATIONS, SYSTEMS

    ents = {n: EntityRecord(slugify(n), n, EntityType(v[0])) for n, v in SYSTEMS.items()}
    edges = []
    for s, r, t, st, _c, _d in STRUCTURED_RELATIONS:
        if s in ents and t in ents:
            edges.append(
                EdgeRecord(
                    f"{s}|{r}|{t}",
                    ents[s].id,
                    ents[t].id,
                    RelationType(r),
                    None if st is None else round(st * 1_000_000),
                )
            )
    return BaseGraph(ents.values(), edges, 1)


EXPECTED_POLICY_FINDINGS = {
    # manually annotated: what a careful reader must flag when retention is shortened to five years
    "retention-policy-change": [
        ("Financial Records Retention Policy", "seven years"),
        ("Finance Data Archiving Standard", "ten years"),
    ],
}


def eval_ai_outputs(model: str) -> list[list[Any]]:
    from ripple.services.assessments import AssessmentRequest, AssessmentService
    from ripple.services.seed import seed_demo

    tmp = Path(tempfile.mkdtemp(prefix="ripple-eval-"))
    rows: list[list[Any]] = []
    try:
        svc, _ing, ai = _services(tmp / "ai", model)
        if ai is None or not ai.status(fresh=True).get("available"):
            return [
                [f"AI outputs ({model})", "model unavailable — not measured", "—", "not measured"]
            ]
        seed_demo(svc, IngestionService_no_ai(svc))
        asv = AssessmentService(svc, ai)
        user = {"username": "eval", "role": "analyst"}
        cases = [
            (
                "retention-policy-change",
                "POLICY_CHANGE",
                ["financial-records-retention-policy"],
                "Shorten the Financial Records Retention Policy from seven to five years.",
            ),
            (
                "billing-api-v2",
                "MODIFY_INTERFACE",
                ["billing-api"],
                "Ship a breaking v2 of the Billing API.",
            ),
            ("remove-message-bus", "REMOVE", ["message-bus"], "Decommission the Message Bus."),
        ]
        calls = attempts_ok = invalid = 0
        labels: dict[str, int] = {}
        policy_hits = policy_expected = 0
        for key, kind, targets, text in cases:
            out = asv.create(
                AssessmentRequest(kind=kind, targets=targets, description=text, ai_mode="full"),
                user,
            )
            asv.wait_for_ai(out["assessment_id"])
            a = svc.assessments.get(out["assessment_id"])["ai"] or {}
            for c in a.get("calls", []):
                if not c.get("cached"):
                    calls += 1
                    attempts_ok += int(c.get("attempts") == 1)
            invalid += sum(1 for e in a.get("errors", []) if e.get("error") == "invalid_output")
            factual = [
                *a.get("narrative", {}).get("claims", []),
                *a.get("policy", {}).get("findings", []),
            ]
            if a.get("narrative"):
                factual.append(a["narrative"]["summary_check"])
            for f in factual:
                labels[f["label"]] = labels.get(f["label"], 0) + 1
            for gov, phrase in EXPECTED_POLICY_FINDINGS.get(key, []):
                policy_expected += 1
                if any(
                    f.get("governing_name") == gov
                    and phrase in (f.get("quote", "") + f.get("concern", "")).lower()
                    and f["label"] in ("supported", "verified")
                    for f in a.get("policy", {}).get("findings", [])
                ):
                    policy_hits += 1
        total = sum(labels.values())
        rows.append(
            [
                f"Structured output validity ({model})",
                f"{attempts_ok}/{calls} calls schema-valid on the first "
                f"attempt; {invalid} failed after the corrective retry",
                "valid",
                "met" if invalid == 0 else "missed",
            ]
        )
        rows.append(
            [
                f"Unsupported factual claim rate ({model})",
                f"{labels.get('unsupported', 0)}/{total} = {labels.get('unsupported', 0) / total:.0%} unsupported; "
                + ", ".join(f"{k} {v}" for k, v in sorted(labels.items()))
                if total
                else "no claims produced",
                "low, and labelled",
                "measured",
            ]
        )
        rows.append(
            [
                f"Policy findings vs manual annotation ({model})",
                f"{policy_hits}/{policy_expected} expected obligations found and supported",
                "all",
                "met" if policy_hits == policy_expected else "missed",
            ]
        )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return rows


def IngestionService_no_ai(svc: Any) -> Any:
    from ripple.services.ingestion import IngestionService

    return IngestionService(svc, None)


def _table(
    title: str,
    columns: list[str],
    rows: Iterable[list[Any]],
    description: str = "",
    chart: dict[str, Any] | None = None,
) -> dict[str, Any]:
    t: dict[str, Any] = {
        "title": title,
        "description": description,
        "columns": columns,
        "rows": list(rows),
    }
    if chart:
        t["chart"] = chart
    return t


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--ai", action="append", default=[], help="Ollama model to evaluate (repeatable)"
    )
    ap.add_argument(
        "--only", action="append", choices=["extraction", "impact", "discovery", "quality"]
    )
    a = ap.parse_args()
    suites = a.only or ["extraction", "impact", "discovery", "quality"]
    if "extraction" in suites:
        ex = eval_extraction(a.ai)
        write(
            "extraction",
            {
                "title": "Relationship extraction from prose",
                "description": "Precision, recall and F1 of relationships extracted from prose documents. 'Exact' requires "
                "the same relationship type; 'family' accepts DEPENDS_ON / USES / READS_FROM as one family and "
                "GOVERNED_BY / CONSTRAINED_BY as another. The held-out set was written and hash-frozen before "
                "the extractor existed and was never used to tune it.",
                "tables": [
                    _table(
                        "Extraction quality",
                        [
                            "dataset",
                            "extractor",
                            "match",
                            "tp",
                            "fp",
                            "fn",
                            "precision",
                            "recall",
                            "f1",
                        ],
                        ex["rows"],
                    ),
                    _table(
                        "Ingestion wall time (s)",
                        ["extractor", "development corpus", "held-out corpus"],
                        ex["timing"],
                    ),
                ],
                "notes": [
                    f"Held-out misses ({k}): " + ("; ".join(v) if v else "none")
                    for k, v in ex["misses"].items()
                ]
                + [
                    "The same person wrote the demo corpus, the held-out documents and the annotations; a held-out "
                    "set written by others would be a stronger test."
                ],
            },
        )
    if "impact" in suites:
        im = eval_impact()
        write(
            "impact",
            {
                "title": "Impact analysis against human judgement (held-out)",
                "description": "Six change scenarios on the held-out organisation, labelled by reasoning about the business "
                "before the engine existed. 'all' scores everything the engine reports; 'material' only "
                "findings at or above 0.50. Items labelled 'marginal' count as neither hit nor miss.",
                "tables": [
                    _table(
                        "Per scenario",
                        [
                            "scenario",
                            "title",
                            "reading",
                            "tp",
                            "fp",
                            "fn",
                            "precision",
                            "recall",
                            "f1",
                        ],
                        im["rows"],
                    )
                ],
                "notes": [
                    f"{d['scenario']}: missed {d['missed'] or 'nothing'}; extra {d['false_positives'] or 'nothing'}; "
                    f"tier agreement {d['tier_agreement']}"
                    for d in im["detail"]
                ],
            },
        )
    if "discovery" in suites:
        write(
            "discovery",
            {
                "title": "Dependency discovery",
                "description": "The graph built by ingesting every document, compared with the relationships the documents "
                "describe. Includes structured sources (system-of-record files) and prose.",
                "tables": [
                    _table(
                        "Graph versus documents",
                        [
                            "dataset",
                            "scope",
                            "expected",
                            "tp",
                            "fp",
                            "fn",
                            "precision",
                            "recall",
                            "f1",
                        ],
                        eval_discovery(),
                    )
                ],
            },
        )
    if "quality" in suites:
        write(
            "quality",
            {
                "title": "Engineering targets",
                "description": "Measured against the targets in the brief. Targets are goals; 'missed' is reported as such.",
                "tables": [
                    _table("Checks", ["check", "measured", "target", "status"], eval_quality(a.ai))
                ],
            },
        )


if __name__ == "__main__":
    main()
