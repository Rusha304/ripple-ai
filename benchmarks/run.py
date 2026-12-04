"""Benchmarks. Every number written here is measured on the machine that runs it.

Usage:
  uv run python -m benchmarks.run                 # everything (AI parts only if Ollama is up)
  uv run python -m benchmarks.run --only scaling  # one suite: scaling, simulation, ingestion,
                                                  # assessments, ai

Results go to benchmarks/results/<suite>.json with the environment, method,
sample counts, median and p95. The engineering analytics page reads them.
Baselines are the straightforward alternative an engineer would actually
write (a full graph copy, a fresh computation, re-ingesting the corpus), not
artificially slowed versions.
"""

from __future__ import annotations

import argparse
import gc
import json
import platform
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import tracemalloc
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import networkx
import sqlalchemy
from ripple.config import default_analysis_config
from ripple.domain.model import (
    SCALE,
    ChangeKind,
    ChangeSpec,
    EdgeRecord,
    EntityClass,
    EntityRecord,
    EntityType,
)
from ripple.graph.impact import analyze_change, analyze_ops
from ripple.graph.overlay import OverlayGraph, materialise
from ripple.graph.propagation import TransitionIndex
from ripple.graph.structure import find_cycles, spof_analysis
from ripple.graph.view import BaseGraph
from ripple.simulation.strategies import ReplacementSpec, default_strategies

from synthetic.generator import generate

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "results"
CFG = default_analysis_config()


def environment() -> dict[str, Any]:
    def sysctl(key: str) -> str:
        try:
            return subprocess.run(
                ["sysctl", "-n", key], capture_output=True, text=True, check=True
            ).stdout.strip()
        except (OSError, subprocess.CalledProcessError):
            return "unknown"

    import sqlite3

    mem = sysctl("hw.memsize")
    return {
        "machine": platform.machine(),
        "cpu": sysctl("machdep.cpu.brand_string")
        if sys.platform == "darwin"
        else platform.processor(),
        "cores": sysctl("hw.ncpu") if sys.platform == "darwin" else "unknown",
        "memory_gb": round(int(mem) / 2**30) if mem.isdigit() else "unknown",
        "os": f"{platform.system()} {platform.release()}",
        "python": platform.python_version(),
        "networkx": networkx.__version__,
        "sqlalchemy": sqlalchemy.__version__,
        "sqlite": sqlite3.sqlite_version,
    }


def pctl(values: list[float]) -> dict[str, float | int]:
    vs = sorted(values)
    p95 = vs[min(len(vs) - 1, round(0.95 * (len(vs) - 1)))]
    return {"n": len(vs), "median": round(statistics.median(vs), 3), "p95": round(p95, 3)}


def timed(fn: Callable[[], Any], repeat: int = 1) -> tuple[list[float], Any]:
    out = None
    samples = []
    for _ in range(repeat):
        t = time.perf_counter()
        out = fn()
        samples.append((time.perf_counter() - t) * 1000)
    return samples, out


def peak_mb(fn: Callable[[], Any]) -> tuple[float, Any]:
    gc.collect()
    tracemalloc.start()
    out = fn()
    _cur, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return round(peak / 2**20, 1), out


def write(name: str, payload: dict[str, Any]) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "environment": environment(),
        **payload,
    }
    (OUT / f"{name}.json").write_text(json.dumps(payload, indent=2) + "\n")
    print(f"wrote {OUT / f'{name}.json'}")


# ---------------------------------------------------------------------------
def bench_scaling(sizes: list[int]) -> None:
    rows, spof_rows = [], []
    for n in sizes:
        g0 = generate(n)
        nodes = [g0.node(x) for x in g0.node_ids()]
        edges = list(g0.edges())
        del g0
        build_ms, g = timed(lambda nodes=nodes, edges=edges: BaseGraph(nodes, edges, 1))
        mem, _ = peak_mb(lambda nodes=nodes, edges=edges: BaseGraph(nodes, edges, 1))
        idx = TransitionIndex(CFG.rules)
        ops = [
            x for x in g.node_ids() if g.node(x).cls is EntityClass.OPERATIONAL and g.in_edges(x)
        ]
        rnd = random.Random(1)
        sample = rnd.sample(ops, min(40, len(ops)))
        hubs = sorted(ops, key=lambda x: -len(g.in_edges(x)))[:5]
        spof_stub = spof_analysis(
            BaseGraph([], [], 1), CFG.rules, CFG.engine, idx
        )  # empty report: isolates traversal cost
        times, sizes_hit, hub_times, hub_hit = [], [], [], []
        for x in sample:
            t, r = timed(
                lambda x=x: analyze_change(
                    g,
                    ChangeSpec(ChangeKind.REMOVE, (x,)),
                    CFG.rules,
                    CFG.engine,
                    index=idx,
                    spof=spof_stub,
                )
            )
            times += t
            sizes_hit.append(len(r.impacted))
        for x in hubs:
            t, r = timed(
                lambda x=x: analyze_change(
                    g,
                    ChangeSpec(ChangeKind.REMOVE, (x,)),
                    CFG.rules,
                    CFG.engine,
                    index=idx,
                    spof=spof_stub,
                )
            )
            hub_times += t
            hub_hit.append((len(r.impacted), r.limits.visit_truncated))
        scc_ms, cycles = timed(lambda: find_cycles(g))
        p = pctl(times)
        h = pctl(hub_times)
        rows.append(
            [
                n,
                g.edge_count(),
                round(build_ms[0], 1),
                mem,
                p["median"],
                p["p95"],
                round(statistics.mean(sizes_hit), 1),
                h["median"],
                max(c for c, _t in hub_hit),
                sum(1 for _c, t in hub_hit if t),
                round(scc_ms[0], 1),
                len(cycles),
            ]
        )
        if n <= 10_000:
            spof_ms, rep = timed(lambda g=g: spof_analysis(g, CFG.rules, CFG.engine, idx))
            spof_rows.append(
                [n, len(rep.critical_processes), round(spof_ms[0], 1), len(rep.entities)]
            )
        print(
            f"scaling {n}: build {build_ms[0]:.0f} ms, remove p50 {p['median']} ms, hub p50 {h['median']} ms"
        )
        gc.collect()
    write(
        "scaling",
        {
            "title": "Graph analysis across graph sizes",
            "description": "SYNTHETIC generated graphs (synthetic/generator.py, seed 7). Impact analysis of removing 40 random "
            "operational entities and the 5 most depended-on hubs, with the default bounds (depth 6, threshold "
            "0.05, 5,000-entity budget). Memory is the tracemalloc peak while building the graph.",
            "tables": [
                {
                    "title": "Impact analysis",
                    "columns": [
                        "entities",
                        "relationships",
                        "build_ms",
                        "graph_memory_mb",
                        "remove_median_ms",
                        "remove_p95_ms",
                        "mean_impacted",
                        "hub_median_ms",
                        "hub_max_impacted",
                        "hubs_hit_entity_budget",
                        "all_cycles_ms",
                        "cycles",
                    ],
                    "rows": rows,
                    "chart": {"x": "entities", "y": ["remove_median_ms", "hub_median_ms"]},
                },
                {
                    "title": "Single-point-of-failure analysis (whole graph)",
                    "description": "One bounded reverse search per critical process; memoised per graph version in the app.",
                    "columns": ["entities", "critical_processes", "ms", "spofs_found"],
                    "rows": spof_rows,
                },
            ],
            "notes": [
                "Hub removals in large graphs can reach the 5,000-entity budget; the result then reports the true top "
                "5,000 and an upper bound on every omitted score.",
                "Pure Python; NetworkX is used only for strongly connected components.",
            ],
        },
    )


# ---------------------------------------------------------------------------
def bench_simulation(sizes: list[int]) -> None:
    rows = []
    for n in sizes:
        g = generate(n)
        idx = TransitionIndex(CFG.rules)
        ops_nodes = [x for x in g.node_ids() if g.node(x).cls is EntityClass.OPERATIONAL]
        hub = max(ops_nodes, key=lambda x: len(g.in_edges(x)))
        spec = ReplacementSpec(hub, EntityRecord("new-hub", "New hub", g.node(hub).type))
        strat = default_strategies(g, spec, CFG.rules)[0]
        phase_ops = strat.phases[0].ops
        empty = spof_analysis(BaseGraph([], [], 1), CFG.rules, CFG.engine, idx)

        def delta() -> Any:
            return analyze_ops(
                g, phase_ops, CFG.rules, CFG.engine, index=idx, spof=empty, structural_spof=False
            )

        def full_copy() -> Any:
            # the straightforward alternative: duplicate the whole base graph for the scenario,
            # then run exactly the same analysis on the duplicate
            nodes, edges = materialise(g)
            copy = BaseGraph(nodes, edges, g.version)
            return analyze_ops(
                copy, phase_ops, CFG.rules, CFG.engine, index=idx, spof=empty, structural_spof=False
            ), copy

        d_ms, _ = timed(delta, repeat=5)
        f_ms, _ = timed(full_copy, repeat=3)
        d_mem, _ = peak_mb(delta)
        f_mem, _ = peak_mb(full_copy)
        overlay_build, _ = timed(lambda: OverlayGraph(g, phase_ops), repeat=5)
        rows.append(
            [
                n,
                g.edge_count(),
                len(phase_ops),
                pctl(overlay_build)["median"],
                pctl(d_ms)["median"],
                pctl(f_ms)["median"],
                d_mem,
                f_mem,
                round(pctl(f_ms)["median"] / max(0.001, pctl(d_ms)["median"]), 1),
            ]
        )
        print(
            f"simulation {n}: delta {pctl(d_ms)['median']} ms / {d_mem} MB vs copy {pctl(f_ms)['median']} ms / {f_mem} MB"
        )
    write(
        "simulation",
        {
            "title": "Delta overlay versus full graph copy",
            "description": "Replacing the most depended-on system (immediate cut-over: add replacement, retarget every "
            "consumer, switch off the old system). 'Delta' analyses a copy-on-write overlay of the shared base; "
            "'full copy' duplicates the whole base graph for the scenario and runs the same analysis on the "
            "duplicate. Medians of 5 and 3 runs.",
            "tables": [
                {
                    "title": "Simulation cost",
                    "columns": [
                        "entities",
                        "relationships",
                        "operations",
                        "overlay_build_ms",
                        "delta_ms",
                        "full_copy_ms",
                        "delta_peak_mb",
                        "full_copy_peak_mb",
                        "speedup_x",
                    ],
                    "rows": rows,
                    "chart": {"x": "entities", "y": ["delta_ms", "full_copy_ms"], "log": True},
                }
            ],
            "notes": [
                "Both approaches give identical impact results (property-tested in backend/tests/engine/test_properties.py)."
            ],
        },
    )


# ---------------------------------------------------------------------------
def _services(d: Path) -> Any:
    from ripple.services.container import build_services
    from ripple.settings import Settings

    return build_services(
        Settings(data_dir=d, ollama_url="http://127.0.0.1:9", ai_enabled=False),
        start_recorder=False,
    )


def bench_ingestion() -> None:
    from ripple.services.ingestion import IngestionService
    from ripple.services.seed import demo_files

    files = demo_files()
    full_runs = []
    tmp_root = Path(tempfile.mkdtemp(prefix="ripple-bench-"))
    try:
        for i in range(3):
            svc = _services(tmp_root / f"full{i}")
            ing = IngestionService(svc)
            t = time.perf_counter()
            for name, path in files:
                ing.submit(name, path.read_bytes(), "bench", synthetic=True, wait=True)
            full_runs.append((time.perf_counter() - t) * 1000)
        # incremental: one edited document, and identical re-uploads
        svc = _services(tmp_root / "inc")
        ing = IngestionService(svc)
        for name, path in files:
            ing.submit(name, path.read_bytes(), "bench", synthetic=True, wait=True)
        target_name, target_path = next((n, p) for n, p in files if n.startswith("2026-03-billing"))
        base_text = target_path.read_text()
        inc, dup = [], []
        jobs_before = len(svc.jobs.list_all(limit=10_000))
        for k in range(10):
            edited = (
                base_text
                + f"\n\nReview note {k}: the Support Ticketing System reads from the CRM Platform.\n"
            )
            t = time.perf_counter()
            ing.submit(target_name, edited.encode(), "bench", wait=True)
            inc.append((time.perf_counter() - t) * 1000)
        jobs_after_edits = len(svc.jobs.list_all(limit=10_000))
        for name, path in files:
            t = time.perf_counter()
            ing.submit(name, path.read_bytes(), "bench", wait=True)
            dup.append((time.perf_counter() - t) * 1000)
        jobs_after_dups = len(svc.jobs.list_all(limit=10_000))
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)
    f, ic, du = pctl(full_runs), pctl(inc), pctl(dup)
    write(
        "ingestion",
        {
            "title": "Full versus incremental ingestion",
            "description": f"SYNTHETIC demo corpus of {len(files)} documents (CSV, JSON, PDF, DOCX, TXT, MD), rule-based "
            "extraction only. 'Full' rebuilds the graph from every document in a fresh database; "
            "'incremental' re-ingests one edited document; 'identical' re-uploads unchanged files.",
            "tables": [
                {
                    "title": "Ingestion time",
                    "columns": ["mode", "samples", "median_ms", "p95_ms", "documents_processed"],
                    "rows": [
                        ["full corpus", f["n"], f["median"], f["p95"], len(files)],
                        ["one edited document", ic["n"], ic["median"], ic["p95"], 1],
                        ["identical re-upload (per file)", du["n"], du["median"], du["p95"], 0],
                    ],
                    "chart": {"x": "mode", "y": ["median_ms"]},
                },
                {
                    "title": "Reprocessing",
                    "columns": ["check", "value"],
                    "rows": [
                        [
                            "jobs created by 10 edits of one document",
                            jobs_after_edits - jobs_before,
                        ],
                        [
                            f"jobs created by re-uploading all {len(files)} unchanged documents",
                            jobs_after_dups - jobs_after_edits,
                        ],
                    ],
                },
            ],
        },
    )


# ---------------------------------------------------------------------------
def bench_assessments() -> None:
    from fastapi.testclient import TestClient
    from ripple.api.app import create_app
    from ripple.services.assessments import AssessmentRequest, AssessmentService
    from ripple.services.ingestion import IngestionService
    from ripple.services.seed import seed_demo
    from ripple.settings import Settings

    tmp = Path(tempfile.mkdtemp(prefix="ripple-bench-"))
    try:
        svc = _services(tmp / "a")
        seed_demo(svc, IngestionService(svc))
        asv = AssessmentService(svc, None)
        g = svc.graph.load()
        targets = [
            n for n in g.node_ids() if g.node(n).cls is EntityClass.OPERATIONAL and g.in_edges(n)
        ][:25]
        user = {"username": "bench", "role": "analyst"}
        fresh, stored = [], []
        for t in targets:
            req = AssessmentRequest(kind="REMOVE", targets=[t], ai_mode="off")
            a, _ = timed(lambda req=req: asv.create(req, user))
            b, _ = timed(lambda req=req: asv.create(req, user))
            fresh += a
            stored += b
        f, s = pctl(fresh), pctl(stored)
        # HTTP level
        import os

        os.environ["RIPPLE_DEMO_PASSWORD"] = "bench-password-1"
        app = create_app(
            Settings(data_dir=tmp / "api", ollama_url="http://127.0.0.1:9", ai_enabled=False)
        )
        with TestClient(app) as c:
            tok = c.post(
                "/api/auth/login", json={"username": "analyst", "password": "bench-password-1"}
            ).json()["token"]
            h = {"Authorization": f"Bearer {tok}"}
            body = {"kind": "REMOVE", "targets": ["message-bus"], "ai_mode": "off"}
            first, _ = timed(lambda: c.post("/api/assessments", json=body, headers=h))
            aid = c.post("/api/assessments", json=body, headers=h).json()["assessment_id"]
            repeat_post, _ = timed(
                lambda: c.post("/api/assessments", json=body, headers=h), repeat=50
            )
            get_one, _ = timed(lambda: c.get(f"/api/assessments/{aid}", headers=h), repeat=50)
            graph_get, _ = timed(lambda: c.get("/api/graph", headers=h), repeat=30)
            dash, _ = timed(lambda: c.get("/api/dashboard", headers=h), repeat=30)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    rp, gg, gr, db = pctl(repeat_post), pctl(get_one), pctl(graph_get), pctl(dash)
    write(
        "assessments",
        {
            "title": "Stored-result reuse and API latency",
            "description": "SYNTHETIC demo graph (≈107 entities, ≈264 relationships), AI off. 'Fresh' runs impact, risk, "
            "plan and policy checks and stores the result; 'stored' is the same request on the same graph "
            "version and configuration, answered from the stored assessment. HTTP figures are in-process "
            "(FastAPI TestClient), so they exclude network time.",
            "tables": [
                {
                    "title": "Service level",
                    "columns": ["request", "samples", "median_ms", "p95_ms"],
                    "rows": [
                        ["fresh assessment", f["n"], f["median"], f["p95"]],
                        ["stored result reused", s["n"], s["median"], s["p95"]],
                    ],
                    "chart": {"x": "request", "y": ["median_ms", "p95_ms"]},
                },
                {
                    "title": "HTTP level",
                    "columns": ["endpoint", "samples", "median_ms", "p95_ms"],
                    "rows": [
                        ["POST /api/assessments (first)", 1, round(first[0], 1), None],
                        [
                            "POST /api/assessments (repeat, stored)",
                            rp["n"],
                            rp["median"],
                            rp["p95"],
                        ],
                        ["GET /api/assessments/{id}", gg["n"], gg["median"], gg["p95"]],
                        ["GET /api/graph", gr["n"], gr["median"], gr["p95"]],
                        ["GET /api/dashboard", db["n"], db["median"], db["p95"]],
                    ],
                },
            ],
        },
    )


# ---------------------------------------------------------------------------
def bench_ai(model: str) -> None:
    from ripple.ai.client import OllamaClient
    from ripple.ai.prompts import POLICY_SYSTEM, policy_prompt
    from ripple.ai.schemas import PolicyReview
    from ripple.ai.service import AIService
    from ripple.services.assessments import AssessmentRequest, AssessmentService
    from ripple.services.container import build_services
    from ripple.services.ingestion import IngestionService
    from ripple.services.seed import seed_demo
    from ripple.settings import Settings

    tmp = Path(tempfile.mkdtemp(prefix="ripple-bench-"))
    try:
        svc = build_services(Settings(data_dir=tmp / "ai"), start_recorder=False)
        seed_demo(svc, IngestionService(svc))
        ai = AIService(svc, model=model)
        if not ai.status(fresh=True).get("available"):
            print("AI benchmark skipped: model unavailable")
            return
        user = {"username": "bench", "role": "analyst"}
        asv_off = AssessmentService(svc, None)
        asv_ai = AssessmentService(svc, ai)
        scenarios = [
            (
                "POLICY_CHANGE",
                ["financial-records-retention-policy"],
                "Shorten retention to five years",
            ),
            ("MODIFY_INTERFACE", ["billing-api"], "Ship a breaking v2 of the Billing API"),
            ("REMOVE", ["message-bus"], "Decommission the Message Bus"),
        ]
        # warm the model so load time is not attributed to the first scenario
        OllamaClient(svc.settings.ollama_url).chat_structured(
            model, "Reply.", "Say ok.", PolicyReview
        )
        rows = []
        for kind, targets, text in scenarios:
            det, _out = timed(
                lambda kind=kind, targets=targets, text=text: asv_off.create(
                    AssessmentRequest(
                        kind=kind,
                        targets=targets,
                        description=text,
                        ai_mode="off",
                        title=text + " (graph only)",
                    ),
                    user,
                )
            )
            t0 = time.perf_counter()
            res = asv_ai.create(
                AssessmentRequest(
                    kind=kind,
                    targets=targets,
                    description=text,
                    ai_mode="full",
                    title=text + " (hybrid)",
                    max_depth=6,
                    min_impact=0.0501,
                ),
                user,
            )
            asv_ai.wait_for_ai(res["assessment_id"])
            hybrid = (time.perf_counter() - t0) * 1000
            a = svc.assessments.get(res["assessment_id"])
            calls = (a["ai"] or {}).get("calls", [])
            rows.append(
                [
                    kind,
                    round(det[0], 1),
                    round(hybrid),
                    sum(1 for c in calls if not c["cached"]),
                    sum(c.get("prompt_tokens") or 0 for c in calls),
                    sum(c.get("completion_tokens") or 0 for c in calls),
                    (a["ai"] or {}).get("status"),
                ]
            )
        # relevant vs full context for one policy review
        g = svc.graph.load()
        from ripple.retrieval.retriever import retrieve

        gov = [
            "financial-records-retention-policy",
            "finance-data-archiving-standard",
            "sox-financial-controls",
        ]
        relevant = retrieve(svc, gov, names=[g.node(x).name for x in gov], limit=8)
        all_passages = []
        for d in svc.docs.list_documents():
            if d["filename"].endswith((".pdf", ".docx", ".txt", ".md")):
                all_passages += svc.docs.passages_for_version(d["current_version_id"])
        full = [(f"P{i + 1}", p["text"]) for i, p in enumerate(all_passages)]
        rel = [(p.ref, p.text) for p in relevant]
        client = OllamaClient(svc.settings.ollama_url, num_ctx=16384)
        ctx_rows = []
        for label, passages in (("relevant (retrieved)", rel), ("full corpus", full)):
            prompt = policy_prompt(
                "Shorten the Financial Records Retention Policy to five years.",
                [g.node(x).name for x in gov],
                ["Billing Database", "General Ledger"],
                passages,
            )
            r = client.chat_structured(model, POLICY_SYSTEM, prompt, PolicyReview, timeout_s=600)
            ctx_rows.append(
                [
                    label,
                    len(passages),
                    r.prompt_tokens,
                    r.completion_tokens,
                    r.total_ms,
                    len(r.data.get("findings", [])),
                ]
            )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    write(
        "ai",
        {
            "title": f"Graph-only versus hybrid execution ({model})",
            "description": "Same change, assessed with AI off and with AI forced on. Hybrid wall time includes policy review "
            "and narrative generation on a warm local model, one inference at a time. The deterministic "
            "result is identical in both modes; AI adds explanation, not numbers.",
            "tables": [
                {
                    "title": "Execution modes",
                    "columns": [
                        "change",
                        "graph_only_ms",
                        "hybrid_ms",
                        "model_calls",
                        "prompt_tokens",
                        "completion_tokens",
                        "ai_status",
                    ],
                    "rows": rows,
                    "chart": {"x": "change", "y": ["graph_only_ms", "hybrid_ms"], "log": True},
                },
                {
                    "title": "Relevant versus full context (one policy review)",
                    "description": "Retrieved passages for the governing items in scope versus every prose passage in the corpus.",
                    "columns": [
                        "context",
                        "passages",
                        "prompt_tokens",
                        "completion_tokens",
                        "latency_ms",
                        "findings",
                    ],
                    "rows": ctx_rows,
                    "chart": {"x": "context", "y": ["prompt_tokens"]},
                },
            ],
            "notes": [
                f"Model {model} via Ollama on this machine; CPU and GPU shared with other processes."
            ],
        },
    )


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--only",
        action="append",
        choices=["scaling", "simulation", "ingestion", "assessments", "ai"],
    )
    ap.add_argument("--sizes", default="1000,10000,50000,100000")
    ap.add_argument("--model", default="qwen2.5:7b")
    a = ap.parse_args()
    sizes = [int(x) for x in a.sizes.split(",")]
    suites = a.only or ["scaling", "simulation", "ingestion", "assessments", "ai"]
    if "scaling" in suites:
        bench_scaling(sizes)
    if "simulation" in suites:
        bench_simulation([s for s in sizes if s >= 10_000] or sizes)
    if "ingestion" in suites:
        bench_ingestion()
    if "assessments" in suites:
        bench_assessments()
    if "ai" in suites:
        bench_ai(a.model)


if __name__ == "__main__":
    main()

_ = (SCALE, EdgeRecord, EntityType)
