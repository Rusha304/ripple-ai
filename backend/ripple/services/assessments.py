"""Assessment orchestration: the adaptive execution planner.

For each request the planner decides which operations are necessary, runs
them, and records an execution trace explaining every decision:

* a stored result for the same request, graph version, configuration and
  engine version is reused instead of recomputed (the assessments table is
  the deterministic cache); identical concurrent requests share one run;
* free text is interpreted by rules first; the model is consulted only when
  the rules cannot produce a complete request and AI is available;
* the deterministic analysis (impact, risk, plan, policy-period conflicts and,
  for replacements, strategy simulation) always runs and is persisted first;
* AI policy review runs only when governing items are in scope; the AI
  narrative runs only if AI is enabled for the request. Both run in the
  background under a time and call budget, so a slow or absent model never
  blocks or breaks the deterministic result.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from ripple.ai.client import AIUnavailable
from ripple.ai.service import AIService
from ripple.config import (
    AnalysisConfig,
    build_analysis_config,
    load_config_documents,
    parse_engine_config,
)
from ripple.domain.canonical import canonical_hash, to_plain
from ripple.domain.model import (
    SCALE,
    ChangeKind,
    ChangeSpec,
    Criticality,
    EntityClass,
    EntityRecord,
    EntityType,
    Redundancy,
    Tier,
)
from ripple.domain.rules import parse_rules
from ripple.graph.impact import ENGINE_VERSION, AnalysisError, analyze_change, analyze_ops
from ripple.graph.overlay import OverlayGraph
from ripple.graph.propagation import TransitionIndex
from ripple.graph.results import ImpactResult, SpofReport
from ripple.graph.structure import neighbourhood, spof_analysis
from ripple.graph.view import GraphView, fingerprint
from ripple.persistence.graph_store import ConcurrencyError, StoreError, slugify
from ripple.planner.budget import Budget
from ripple.planner.router import RoutedRequest, route
from ripple.planning.plan import build_plan
from ripple.risk.config import parse_risk_config
from ripple.risk.engine import assess_risk
from ripple.services.container import Services
from ripple.services.governance import obligation_conflicts
from ripple.simulation.engine import simulate
from ripple.simulation.strategies import ReplacementSpec, default_strategies


class ClarificationNeeded(StoreError):
    status_code = 422

    def __init__(self, message: str, routed: RoutedRequest, trace: dict[str, Any]) -> None:
        super().__init__(message)
        self.routed = routed
        self.trace = trace


@dataclass
class AssessmentRequest:
    title: str = ""
    description: str = ""
    text: str = ""
    kind: str | None = None
    targets: list[str] = field(default_factory=list)
    replacement_id: str | None = None
    replacement_name: str | None = None
    replacement_type: str = "system"
    compatibility: float = 0.0
    parity: float = 0.7
    max_depth: int | None = None
    min_impact: float | None = None
    ai_mode: str = "auto"  # auto | off | full
    constraints: dict[str, Any] = field(default_factory=dict)


class Trace:
    def __init__(self, budget: Budget) -> None:
        self.t0 = time.perf_counter()
        self.ops: list[dict[str, Any]] = []
        self.data: dict[str, Any] = {
            "cache": {},
            "budget": {"seconds": budget.seconds, "max_llm_calls": budget.max_llm_calls},
        }

    def op(
        self,
        name: str,
        category: str,
        *,
        selected: bool,
        reason: str,
        status: str | None = None,
        ms: float | None = None,
        **details: Any,
    ) -> dict[str, Any]:
        rec = {
            "name": name,
            "category": category,
            "selected": selected,
            "reason": reason,
            "status": status or ("done" if selected else "skipped"),
            "duration_ms": None if ms is None else round(ms, 2),
            **({"details": details} if details else {}),
        }
        self.ops.append(rec)
        return rec

    def run(
        self, name: str, category: str, reason: str, fn: Callable[[], Any], **details: Any
    ) -> Any:
        t = time.perf_counter()
        try:
            out = fn()
        except Exception as exc:
            self.op(
                name,
                category,
                selected=True,
                reason=reason,
                status="failed",
                ms=(time.perf_counter() - t) * 1000,
                error=str(exc)[:300],
                **details,
            )
            raise
        self.op(
            name,
            category,
            selected=True,
            reason=reason,
            ms=(time.perf_counter() - t) * 1000,
            **details,
        )
        return out

    def as_dict(self) -> dict[str, Any]:
        return {
            **self.data,
            "operations": self.ops,
            "total_ms": round((time.perf_counter() - self.t0) * 1000, 2),
        }


class AssessmentService:
    def __init__(self, svc: Services, ai: AIService | None) -> None:
        self.svc = svc
        self.ai = ai
        self._ai_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ai")
        self._ai_futures: dict[int, Future[None]] = {}
        self._inflight: dict[str, threading.Event] = {}
        self._inflight_lock = threading.Lock()
        self._spof: dict[tuple[int, str], SpofReport] = {}
        self._index = TransitionIndex(svc.analysis.rules)

    # ------------------------------------------------------------------ utils
    def spof_report(
        self, view: GraphView, cfg: AnalysisConfig | None = None
    ) -> tuple[SpofReport, bool]:
        cfg = cfg or self.svc.analysis
        key = (view.version, cfg.content_hash)
        hit = self._spof.get(key)
        if hit is not None:
            return hit, True
        rep = spof_analysis(view, cfg.rules, cfg.engine, TransitionIndex(cfg.rules))
        self._spof[key] = rep
        if len(self._spof) > 8:
            self._spof.pop(next(iter(self._spof)))
        return rep, False

    def _config_for(self, req: AssessmentRequest) -> tuple[AnalysisConfig, dict[str, Any]]:
        docs = load_config_documents()
        engine_raw = dict(docs["engine"])
        if req.max_depth is not None:
            engine_raw["max_depth"] = int(req.max_depth)
        if req.min_impact is not None:
            engine_raw["min_impact"] = float(req.min_impact)
        base = self.svc.analysis
        engine = parse_engine_config(engine_raw)
        cfg = (
            base
            if engine.content_hash == base.engine.content_hash
            else build_analysis_config(base.rules, engine, base.risk)
        )
        return cfg, {**docs, "engine": engine_raw}

    @staticmethod
    def config_from_snapshot(content: dict[str, Any]) -> AnalysisConfig:
        docs = content["documents"]
        return build_analysis_config(
            parse_rules(docs["propagation_rules"]),
            parse_engine_config(docs["engine"]),
            parse_risk_config(docs["risk"]),
        )

    # --------------------------------------------------------------- routing
    def ask(self, text: str, user: dict[str, Any], ai_mode: str = "auto") -> dict[str, Any]:
        """Free-text entry point: answer dependency questions, assess changes, or ask back."""
        budget = Budget(
            self.svc.settings.request_budget_s, self.svc.settings.max_llm_calls_per_request
        )
        trace = Trace(budget)
        view = trace.run(
            "load_graph", "io", "every request needs the current graph", self.svc.graph.load
        )
        routed = trace.run(
            "route_request",
            "deterministic",
            "classify the request with rules before any model",
            lambda: route(text, view),
        )
        trace.data["request_class"] = routed.request_class
        if routed.request_class == "dependency_query" and routed.complete:
            ans = trace.run(
                "graph_query",
                "deterministic",
                f"a {routed.direction} dependency question is answered from the graph alone",
                lambda: self._dependency_answer(view, routed),
            )
            for op in ("impact_analysis", "risk_assessment", "ai_policy_review", "ai_narrative"):
                trace.op(
                    op,
                    "deterministic" if not op.startswith("ai") else "ai",
                    selected=False,
                    reason="not needed to answer a dependency question",
                )
            trace.data["llm"] = {"calls": 0}
            self._record(trace, "ask:dependency_query")
            return {"type": "answer", "answer": ans, "trace": trace.as_dict()}
        req = AssessmentRequest(title=text[:120], description=text, text=text, ai_mode=ai_mode)
        return {
            "type": "assessment",
            **self.create(req, user, routed=routed, trace=trace, view=view),
        }

    def _dependency_answer(self, view: GraphView, routed: RoutedRequest) -> dict[str, Any]:
        target = routed.targets[0]
        cfg = self.svc.analysis
        if routed.direction == "downstream":
            res = analyze_change(
                view,
                ChangeSpec(ChangeKind.REMOVE, (target,)),
                cfg.rules,
                cfg.engine,
                index=self._index,
                spof=self.spof_report(view)[0],
            )
            items = [
                {
                    "id": i.id,
                    "name": i.name,
                    "type": i.type.value,
                    "hops": i.min_hops,
                    "direct": i.direct,
                    "score": i.score,
                    "path": [s.node for s in i.path],
                }
                for i in res.impacted
            ]
            return {
                "entity": target,
                "entity_name": view.node(target).name,
                "direction": "downstream",
                "question": f"What depends on {view.node(target).name}?",
                "items": items,
                "limits": to_plain(res.limits),
            }
        nodes, edges, truncated = neighbourhood(
            view, target, direction="upstream", max_hops=cfg.engine.max_depth
        )
        items = [
            {"id": n, "name": view.node(n).name, "type": view.node(n).type.value}
            for n in nodes
            if n != target
        ]
        return {
            "entity": target,
            "entity_name": view.node(target).name,
            "direction": "upstream",
            "question": f"What does {view.node(target).name} depend on?",
            "items": items,
            "edges": list(edges),
            "truncated": truncated,
        }

    # -------------------------------------------------------------- creation
    def create(
        self,
        req: AssessmentRequest,
        user: dict[str, Any],
        *,
        routed: RoutedRequest | None = None,
        trace: Trace | None = None,
        view: GraphView | None = None,
    ) -> dict[str, Any]:
        budget = Budget(
            self.svc.settings.request_budget_s, self.svc.settings.max_llm_calls_per_request
        )
        trace = trace or Trace(budget)
        if view is None:
            view = trace.run(
                "load_graph", "io", "the analysis needs the current graph", self.svc.graph.load
            )
        spec, replacement, routed = self._interpret(req, view, trace, budget, routed)
        cfg, cfg_docs = self._config_for(req)
        request_key = canonical_hash(
            {
                "spec": spec,
                "replacement": replacement and to_plain(replacement),
                "engine": cfg.engine.content_hash,
            }
        )
        cached = trace.run(
            "stored_result_lookup",
            "cache",
            "an identical request on this graph version and configuration needs no recomputation",
            lambda: self.svc.assessments.find_cached(
                request_key, view.version, cfg.content_hash, ENGINE_VERSION
            ),
        )
        if cached is not None:
            trace.data["cache"]["assessment"] = "hit"
            for op in (
                "impact_analysis",
                "risk_assessment",
                "implementation_plan",
                "ai_policy_review",
                "ai_narrative",
            ):
                trace.op(
                    op,
                    "ai" if op.startswith("ai") else "deterministic",
                    selected=False,
                    reason=f"reused stored assessment #{cached['id']}",
                    status="cached",
                )
            trace.data["llm"] = {"calls": 0}
            self._record(trace, "assessment:cached")
            self.svc.audit.record(
                user["username"], "assessment.reused", "assessment", str(cached["id"]), {}
            )
            return {"assessment_id": cached["id"], "cached": True, "trace": trace.as_dict()}
        trace.data["cache"]["assessment"] = "miss"
        # single-flight: identical requests arriving together share one computation
        flight_key = f"{request_key}:{view.version}:{cfg.content_hash}"
        with self._inflight_lock:
            ev = self._inflight.get(flight_key)
            leader = ev is None
            if leader:
                ev = threading.Event()
                self._inflight[flight_key] = ev
        if not leader:
            assert ev is not None
            ev.wait(timeout=60)
            again = self.svc.assessments.find_cached(
                request_key, view.version, cfg.content_hash, ENGINE_VERSION
            )
            if again is not None:
                trace.data["cache"]["assessment"] = "in_flight_shared"
                trace.op(
                    "deduplicated",
                    "cache",
                    selected=True,
                    reason="an identical request was already running",
                )
                return {"assessment_id": again["id"], "cached": True, "trace": trace.as_dict()}
        try:
            return self._compute(
                req,
                user,
                view,
                spec,
                replacement,
                routed,
                cfg,
                cfg_docs,
                request_key,
                trace,
                budget,
            )
        finally:
            if leader:
                with self._inflight_lock:
                    self._inflight.pop(flight_key, None)
                ev.set()  # type: ignore[union-attr]

    def _interpret(
        self,
        req: AssessmentRequest,
        view: GraphView,
        trace: Trace,
        budget: Budget,
        routed: RoutedRequest | None,
    ) -> tuple[ChangeSpec, ReplacementSpec | None, RoutedRequest]:
        if req.kind and req.targets:
            trace.op(
                "interpret_request",
                "deterministic",
                selected=True,
                reason="the request is already structured",
                method="structured",
            )
            routed = RoutedRequest(
                "change",
                "structured",
                ChangeKind(req.kind),
                list(req.targets),
                req.replacement_name,
                req.replacement_id,
            )
        else:
            if routed is None:
                routed = trace.run(
                    "route_request",
                    "deterministic",
                    "rules first: verbs and entity names",
                    lambda: route(req.text or req.description or req.title, view),
                )
            if routed.complete:
                trace.op(
                    "interpret_ai",
                    "ai",
                    selected=False,
                    reason="rules produced a complete request; no model needed",
                )
            else:
                ai_ok = (
                    self.ai is not None
                    and req.ai_mode != "off"
                    and self.ai.status().get("available")
                )
                if not ai_ok:
                    why = (
                        "AI is turned off for this request"
                        if req.ai_mode == "off"
                        else "the model is unavailable"
                    )
                    trace.op(
                        "interpret_ai",
                        "ai",
                        selected=False,
                        reason=f"rules were inconclusive and {why}",
                    )
                    raise ClarificationNeeded(
                        "Please name the entity and the kind of change. " + " ".join(routed.notes),
                        routed,
                        trace.as_dict(),
                    )
                ai = self.ai
                assert ai is not None
                text = req.text or req.description or req.title
                interp = trace.run(
                    "interpret_ai",
                    "ai",
                    "rules could not resolve the request: " + "; ".join(routed.notes),
                    lambda: ai.interpret_change(text, view, budget),
                )
                trace.data.setdefault("llm_calls", []).extend(interp["calls"])
                kind = None if interp["kind"] == "UNCLEAR" else ChangeKind(interp["kind"])
                targets = interp["targets"] or routed.targets
                routed = RoutedRequest(
                    "change",
                    "ai",
                    kind or routed.kind,
                    targets,
                    interp.get("replacement") or routed.replacement_name,
                    routed.replacement_id,
                    signals=routed.signals,
                    notes=[*routed.notes, *interp.get("ambiguities", [])],
                )
                if not routed.complete:
                    raise ClarificationNeeded(
                        "The request is still ambiguous: " + "; ".join(routed.notes),
                        routed,
                        trace.as_dict(),
                    )
        assert routed.kind is not None
        for t in routed.targets:
            if not view.has_node(t):
                raise AnalysisError(f"unknown entity {t}")
        replacement = None
        if routed.kind is ChangeKind.REPLACE:
            target = routed.targets[0]
            if routed.replacement_id:
                replacement = ReplacementSpec(
                    target,
                    existing_replacement=routed.replacement_id,
                    compatibility=round(req.compatibility * SCALE),
                    parity=round(req.parity * SCALE),
                )
            else:
                name = (routed.replacement_name or "Replacement").strip()
                if name.islower():
                    name = name.title()
                old = view.node(target)
                rid = slugify(name)
                while view.has_node(rid):
                    rid += "-new"
                replacement = ReplacementSpec(
                    target,
                    EntityRecord(
                        rid,
                        name,
                        EntityType(req.replacement_type or old.type.value),
                        old.criticality,
                        Redundancy.UNKNOWN,
                        {"proposed": True},
                    ),
                    compatibility=round(req.compatibility * SCALE),
                    parity=round(req.parity * SCALE),
                )
        spec = ChangeSpec(
            routed.kind,
            tuple(routed.targets),
            replacement=replacement.replacement_id if replacement else None,
            description=(req.description or req.text or req.title)[:2000],
        ).normalised()
        trace.data["interpretation"] = {
            "method": routed.method,
            "kind": routed.kind.value,
            "targets": list(spec.targets),
            "replacement": spec.replacement,
            "signals": routed.signals,
            "notes": routed.notes,
        }
        return spec, replacement, routed

    def _compute(
        self,
        req: AssessmentRequest,
        user: dict[str, Any],
        view: GraphView,
        spec: ChangeSpec,
        replacement: ReplacementSpec | None,
        routed: RoutedRequest,
        cfg: AnalysisConfig,
        cfg_docs: dict[str, Any],
        request_key: str,
        trace: Trace,
        budget: Budget,
    ) -> dict[str, Any]:
        spof, spof_hit = self.spof_report(view, cfg)
        trace.op(
            "structural_analysis",
            "deterministic",
            selected=True,
            reason="single points of failure are computed once per graph version",
            status="cached" if spof_hit else "done",
        )
        trace.data["cache"]["spof"] = "hit" if spof_hit else "miss"
        t_det = time.perf_counter()
        simulation = None
        if spec.kind is ChangeKind.REPLACE:
            assert replacement is not None
            strategies = default_strategies(view, replacement, cfg.rules)
            simulation = trace.run(
                "simulate_strategies",
                "deterministic",
                "a replacement is compared across implementation strategies",
                lambda: simulate(view, strategies, cfg, spof),
            )
            immediate = strategies[0]
            impact: ImpactResult = trace.run(
                "impact_analysis",
                "deterministic",
                "headline impact is the immediate cut-over, the most disruptive strategy",
                lambda: analyze_ops(
                    view,
                    immediate.phases[0].ops,
                    cfg.rules,
                    cfg.engine,
                    change=spec,
                    index=TransitionIndex(cfg.rules),
                    spof=spof,
                ),
            )
            post: GraphView = OverlayGraph(view, immediate.phases[0].ops)
        else:
            trace.op(
                "simulate_strategies",
                "deterministic",
                selected=False,
                reason="strategy simulation applies to replacements; use the simulation workspace for others",
            )
            impact = trace.run(
                "impact_analysis",
                "deterministic",
                "change-specific propagation over the graph",
                lambda: analyze_change(
                    view, spec, cfg.rules, cfg.engine, index=TransitionIndex(cfg.rules), spof=spof
                ),
            )
            post = view
        trace.data["graph_stats"] = to_plain(impact.stats)
        risk = trace.run(
            "risk_assessment",
            "deterministic",
            "explainable factor model, never the model",
            lambda: assess_risk(post, impact, cfg.risk, cfg.engine.material_threshold),
        )
        plan = trace.run(
            "implementation_plan",
            "deterministic",
            "dependency-ordered tasks from the graph",
            lambda: build_plan(post, impact, risk, cfg.engine.material_threshold),
        )
        scope = {c.id for c in impact.changed} | {i.id for i in impact.impacted}
        conflicts = trace.run(
            "policy_period_check",
            "deterministic",
            "compares numeric obligations of governing items without a model",
            lambda: obligation_conflicts(self.svc, view, scope),
        )
        det_ms = (time.perf_counter() - t_det) * 1000
        payload = {
            "request": {
                "spec": to_plain(spec),
                "replacement": replacement and to_plain(replacement),
            },
            "impact": to_plain(impact),
            "risk": to_plain(risk),
            "plan": to_plain(plan),
            "obligation_conflicts": conflicts,
            "simulation": simulation
            and {k: v for k, v in simulation.items() if k != "duration_ms"},
        }
        result_hash = canonical_hash(payload)
        snapshot = {"documents": cfg_docs, **cfg.snapshot()}
        self.svc.assessments.put_config_snapshot(cfg.content_hash, snapshot)
        # decide on AI work before persisting so the trace is complete
        ai_plan = self._plan_ai(req, impact, routed, trace)
        cr_id = self.svc.assessments.create_change_request(
            title=req.title
            or spec.description[:120]
            or f"{spec.kind.value} {', '.join(spec.targets)}",
            description=req.description or req.text,
            spec=to_plain(spec),
            constraints={
                "max_depth": cfg.engine.max_depth,
                "min_impact": cfg.engine.min_impact / SCALE,
                "ai_mode": req.ai_mode,
                **req.constraints,
            },
            actor=user["username"],
        )
        trace.data["timing"] = {"deterministic_ms": round(det_ms, 2)}
        trace.data["llm"] = {
            "calls": len([c for c in trace.data.get("llm_calls", []) if not c["cached"]])
        }
        try:
            aid = self.svc.assessments.insert(
                change_request_id=cr_id,
                graph_version=view.version,
                graph_fingerprint=fingerprint(view),
                engine_version=ENGINE_VERSION,
                config_hash=cfg.content_hash,
                request_hash=request_key,
                result=payload,
                result_hash=result_hash,
                ai={
                    "status": "pending" if ai_plan else "skipped",
                    "reason": None if ai_plan else trace.data.get("ai_skip_reason"),
                },
                trace=trace.as_dict(),
                status="pending_review",
                risk_score=risk.score,
                risk_band=risk.band,
                created_by=user["username"],
            )
        except Exception as exc:  # unique key race: another process stored the same result first
            again = self.svc.assessments.find_cached(
                request_key, view.version, cfg.content_hash, ENGINE_VERSION
            )
            if again is None:
                raise
            del exc
            return {"assessment_id": again["id"], "cached": True, "trace": trace.as_dict()}
        self.svc.recorder.record(
            "graph_analysis",
            spec.kind.value,
            duration_ms=det_ms,
            value=len(impact.impacted),
            entities=view.node_count(),
        )
        self._record(trace, "assessment:computed")
        self.svc.audit.record(
            user["username"],
            "assessment.created",
            "assessment",
            str(aid),
            {
                "kind": spec.kind.value,
                "targets": list(spec.targets),
                "graph_version": view.version,
                "result_hash": result_hash,
                "interpretation": routed.method,
            },
        )
        if ai_plan:
            self._ai_futures[aid] = self._ai_pool.submit(
                self._run_ai, aid, req, impact, risk, plan, post, ai_plan, budget
            )
        return {"assessment_id": aid, "cached": False, "trace": trace.as_dict()}

    def _plan_ai(
        self, req: AssessmentRequest, impact: ImpactResult, routed: RoutedRequest, trace: Trace
    ) -> dict[str, bool] | None:
        reason_off = None
        if self.ai is None or req.ai_mode == "off":
            reason_off = "AI is turned off for this request"
        elif not self.ai.status().get("available"):
            reason_off = "the model is unavailable; deterministic results are complete without it"
        if reason_off:
            trace.op("ai_policy_review", "ai", selected=False, reason=reason_off)
            trace.op("ai_narrative", "ai", selected=False, reason=reason_off)
            trace.data["ai_skip_reason"] = reason_off
            return None
        gov = bool(impact.governance) or any(
            c
            for c in impact.changed
            if c.type in (EntityType.POLICY, EntityType.CONTRACT, EntityType.COMPLIANCE_REQUIREMENT)
        )
        want_policy = gov
        trace.op(
            "ai_policy_review",
            "ai",
            selected=want_policy,
            status="queued" if want_policy else "skipped",
            reason=(
                f"{len(impact.governance)} policy/contract/requirement item(s) are in scope and their "
                "text needs interpretation"
            )
            if want_policy
            else "no policy, contract or requirement is in scope",
        )
        material = [
            i for i in impact.impacted if i.score >= self.svc.analysis.engine.material_threshold
        ]
        want_narr = req.ai_mode == "full" or bool(impact.impacted)
        trace.op(
            "ai_narrative",
            "ai",
            selected=want_narr,
            status="queued" if want_narr else "skipped",
            reason=(
                f"{len(impact.impacted)} findings ({len(material)} material) need a readable explanation "
                "and mitigations"
            )
            if want_narr
            else "nothing is impacted; there is nothing to explain",
        )
        if not (want_policy or want_narr):
            trace.data["ai_skip_reason"] = "no AI task was needed"
            return None
        return {"policy": want_policy, "narrative": want_narr}

    def _run_ai(
        self,
        aid: int,
        req: AssessmentRequest,
        impact: ImpactResult,
        risk: Any,
        plan: Any,
        view: GraphView,
        ai_plan: dict[str, bool],
        budget: Budget,
    ) -> None:
        assert self.ai is not None
        t = time.perf_counter()
        text = req.description or req.text or req.title
        try:
            out = self.ai.assess(
                text,
                impact,
                risk,
                plan,
                view,
                budget,
                want_policy=ai_plan["policy"],
                want_narrative=ai_plan["narrative"],
            )
        except AIUnavailable as exc:
            out = {"status": "unavailable", "reason": str(exc), "calls": []}
        except Exception as exc:  # pragma: no cover - never let AI failures escape
            out = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:500], "calls": []}
        out["duration_ms"] = round((time.perf_counter() - t) * 1000)
        self.svc.assessments.set_ai(aid, out)
        row = self.svc.assessments.get(aid)
        tr = dict(row["trace"])
        calls = out.get("calls", [])
        tr["llm"] = {
            "calls": sum(1 for c in calls if not c.get("cached")),
            "cached_calls": sum(1 for c in calls if c.get("cached")),
            "prompt_tokens": sum(c.get("prompt_tokens") or 0 for c in calls),
            "completion_tokens": sum(c.get("completion_tokens") or 0 for c in calls),
            "duration_ms": sum(c.get("duration_ms") or 0 for c in calls),
        }
        tr["cache"] = {
            **tr.get("cache", {}),
            "llm_hits": tr["llm"]["cached_calls"],
            "llm_misses": tr["llm"]["calls"],
        }
        status_of = {e["task"]: e["error"] for e in out.get("errors", [])}
        for op in tr["operations"]:
            if op["name"] in ("ai_policy_review", "ai_narrative") and op["status"] == "queued":
                task = "policy" if op["name"] == "ai_policy_review" else "narrative"
                op["status"] = (
                    "failed" if task in status_of else ("done" if task in out else "skipped")
                )
                if task in status_of:
                    op["reason"] += f" — {status_of[task]}"
        tr["operations"].append(
            {
                "name": "validate_ai_output",
                "category": "deterministic",
                "selected": True,
                "reason": "check entities, citations, quotes and numbers against the sources",
                "status": "done" if out.get("status") in ("ok", "partial") else "skipped",
                "duration_ms": None,
            }
        )
        tr["ai_ms"] = out["duration_ms"]
        self.svc.assessments.set_trace(aid, tr)
        self.svc.recorder.record(
            "ai_assessment",
            out.get("status", "unknown"),
            duration_ms=out["duration_ms"],
            value=tr["llm"]["calls"],
        )

    def wait_for_ai(self, aid: int, timeout: float = 600) -> None:
        f = self._ai_futures.get(aid)
        if f is not None:
            f.result(timeout=timeout)

    def _record(self, trace: Trace, name: str) -> None:
        d = trace.as_dict()
        self.svc.recorder.record(
            "planner",
            name,
            duration_ms=d["total_ms"],
            value=len([o for o in d["operations"] if o["selected"]]),
            skipped=len([o for o in d["operations"] if not o["selected"]]),
            cache=d.get("cache", {}).get("assessment"),
        )

    # ---------------------------------------------------------------- reading
    def get(self, aid: int) -> dict[str, Any]:
        row = self.svc.assessments.get(aid)
        row["reviews"] = self.svc.assessments.reviews(aid)
        return row

    def review(
        self,
        aid: int,
        user: dict[str, Any],
        decision: str,
        comment: str,
        expected_row_version: int | None,
    ) -> dict[str, Any]:
        if decision not in ("approve", "reject", "comment"):
            raise StoreError("decision must be approve, reject or comment")
        row = self.svc.assessments.get(aid)
        if (
            decision != "comment"
            and row["created_by"] == user["username"]
            and user["role"] != "admin"
        ):
            raise ConcurrencyError(
                "separation of duties: you cannot approve or reject your own assessment"
            )
        if decision != "comment" and not comment.strip():
            raise StoreError("a comment is required when approving or rejecting")
        out = self.svc.assessments.record_review(
            aid, user["username"], decision, comment.strip()[:4000], expected_row_version
        )
        self.svc.audit.record(
            user["username"],
            f"assessment.{decision}",
            "assessment",
            str(aid),
            {"comment": comment[:200]},
        )
        return out

    def reproduce(self, aid: int, user: dict[str, Any]) -> dict[str, Any]:
        """Recompute a stored assessment from its graph version and configuration snapshot."""
        t0 = time.perf_counter()
        row = self.svc.assessments.get(aid)
        snap = self.svc.assessments.config_snapshot(row["config_hash"])
        if snap is None:
            raise StoreError("the configuration snapshot for this assessment is missing")
        cfg = self.config_from_snapshot(snap)
        view = self.svc.graph.load(row["graph_version"])
        fp = fingerprint(view)
        req = row["result"]["request"]
        spec_d = req["spec"]
        spec = ChangeSpec(
            ChangeKind(spec_d["kind"]),
            tuple(spec_d["targets"]),
            replacement=spec_d["replacement"],
            description=spec_d["description"],
        ).normalised()
        spof = spof_analysis(view, cfg.rules, cfg.engine, TransitionIndex(cfg.rules))
        simulation = None
        if spec.kind is ChangeKind.REPLACE:
            r = req["replacement"]
            ne = r.get("new_entity")
            replacement = ReplacementSpec(
                r["target"],
                EntityRecord(
                    ne["id"],
                    ne["name"],
                    EntityType(ne["type"]),
                    Criticality(ne["criticality"]) if ne.get("criticality") else None,
                    Redundancy(ne["redundancy"]),
                    dict(ne.get("attributes") or {}),
                )
                if ne
                else None,
                existing_replacement=r.get("existing_replacement"),
                compatibility=r["compatibility"],
                parity=r["parity"],
                validated_parity=r["validated_parity"],
                adapter_compatibility=r["adapter_compatibility"],
            )
            strategies = default_strategies(view, replacement, cfg.rules)
            simulation = simulate(view, strategies, cfg, spof)
            impact = analyze_ops(
                view,
                strategies[0].phases[0].ops,
                cfg.rules,
                cfg.engine,
                change=spec,
                index=TransitionIndex(cfg.rules),
                spof=spof,
            )
            post: GraphView = OverlayGraph(view, strategies[0].phases[0].ops)
        else:
            impact = analyze_change(
                view, spec, cfg.rules, cfg.engine, index=TransitionIndex(cfg.rules), spof=spof
            )
            post = view
        risk = assess_risk(post, impact, cfg.risk, cfg.engine.material_threshold)
        plan = build_plan(post, impact, risk, cfg.engine.material_threshold)
        scope = {c.id for c in impact.changed} | {i.id for i in impact.impacted}
        payload = {
            "request": req,
            "impact": to_plain(impact),
            "risk": to_plain(risk),
            "plan": to_plain(plan),
            "obligation_conflicts": obligation_conflicts(self.svc, view, scope),
            "simulation": simulation
            and {k: v for k, v in simulation.items() if k != "duration_ms"},
        }
        h = canonical_hash(payload)
        out = {
            "assessment_id": aid,
            "match": h == row["result_hash"],
            "stored_hash": row["result_hash"],
            "recomputed_hash": h,
            "graph_version": row["graph_version"],
            "graph_fingerprint_match": fp == row["graph_fingerprint"],
            "engine_version_match": row["engine_version"] == ENGINE_VERSION,
            "config_hash_match": cfg.content_hash == row["config_hash"],
            "duration_ms": round((time.perf_counter() - t0) * 1000, 2),
        }
        if not out["match"]:
            out["explanation"] = (
                "history differs from when the assessment was made"
                if not out["graph_fingerprint_match"]
                else "the engine version changed"
                if not out["engine_version_match"]
                else "the configuration differs"
                if not out["config_hash_match"]
                else "source documents used for policy-period checks changed since the assessment"
            )
        self.svc.audit.record(
            user["username"],
            "assessment.reproduced",
            "assessment",
            str(aid),
            {"match": out["match"]},
        )
        self.svc.recorder.record(
            "reproduce", "assessment", duration_ms=out["duration_ms"], value=int(out["match"])
        )
        return out

    # ------------------------------------------------------------- summaries
    def dashboard(self) -> dict[str, Any]:
        view = self.svc.graph.load()
        spof, _ = self.spof_report(view)
        items = self.svc.assessments.list_all(limit=200)
        by_type: dict[str, int] = {}
        for n in view.node_ids():
            t = view.node(n).type.value
            by_type[t] = by_type.get(t, 0) + 1
        edges = list(view.edges())
        unknown_strength = sum(1 for e in edges if e.strength is None)
        status: dict[str, int] = {}
        for e in edges:
            status[e.status.value] = status.get(e.status.value, 0) + 1
        ops = [n for n in view.node_ids() if view.node(n).cls is EntityClass.OPERATIONAL]
        no_owner = [
            n for n in ops if not any(e.type.value == "OWNED_BY" for e in view.out_edges(n))
        ]
        no_crit = [n for n in ops if view.node(n).criticality is None]
        no_red = [n for n in ops if view.node(n).redundancy is Redundancy.UNKNOWN]
        return {
            "graph_version": view.version,
            "entities": view.node_count(),
            "relationships": view.edge_count(),
            "entities_by_type": by_type,
            "relationship_status": status,
            "coverage": {
                "operational_entities": len(ops),
                "with_owner": len(ops) - len(no_owner),
                "with_criticality": len(ops) - len(no_crit),
                "with_redundancy_assessed": len(ops) - len(no_red),
                "relationships_with_strength": len(edges) - unknown_strength,
                "confirmed_relationships": status.get("confirmed", 0),
            },
            "spofs": [to_plain(s) for s in spof.entities],
            "recent_assessments": items[:8],
            "assessment_counts": {
                "total": len(items),
                "pending_review": sum(1 for a in items if a["status"] == "pending_review"),
                "approved": sum(1 for a in items if a["status"] == "approved"),
                "rejected": sum(1 for a in items if a["status"] == "rejected"),
            },
            "critical_risks": [a for a in items if a["risk_band"] in ("high", "critical")][:6],
            "open_reviews": self.svc.reviews.counts(),
            "tier_note": Tier.AT_RISK.value,
        }
