"""AI tasks: interpretation, extraction, policy review and explanation.

Every call is schema-constrained, budgeted, memoised by the exact rendered
request plus the model digest, recorded as telemetry, and validated before
its output is shown. When the model is unavailable the deterministic product
keeps working and the AI section says so.
"""

from __future__ import annotations

import hashlib
import re
import time
from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel

from ripple.ai import prompts
from ripple.ai.client import AIOutputError, AIUnavailable, OllamaClient
from ripple.ai.schemas import ChangeInterpretation, ExtractedRelations, Narrative, PolicyReview
from ripple.ai.validate import (
    allowed_numbers,
    check_claim,
    check_quoted_finding,
    quote_in,
)
from ripple.domain.model import SCALE, EntityClass, RelationType, Tier
from ripple.graph.results import ImpactResult
from ripple.graph.view import GraphView
from ripple.ingestion.extract import (
    Catalog,
    CatalogEntry,
    RelationCandidate,
    norm_key,
    normalise_relation,
)
from ripple.ingestion.parsers import Passage
from ripple.planner.budget import Budget, BudgetExceeded
from ripple.planning.plan import ImplementationPlan
from ripple.retrieval.retriever import RetrievedPassage, retrieve
from ripple.risk.engine import RiskAssessment
from ripple.services.container import Services


def catalog_for(view: GraphView) -> Catalog:
    return Catalog(CatalogEntry(n, view.node(n).name, view.node(n).type) for n in view.node_ids())


class AIService:
    def __init__(
        self, svc: Services, client: OllamaClient | None = None, model: str | None = None
    ) -> None:
        self.svc = svc
        st = svc.settings
        self.client = client or OllamaClient(
            st.ollama_url,
            timeout_s=st.llm_timeout_s,
            num_ctx=st.llm_num_ctx,
            max_tokens=st.llm_max_tokens,
        )
        self.model = model or st.model
        self.enabled = st.ai_enabled
        self._status_cache: tuple[float, dict[str, Any]] | None = None

    # ------------------------------------------------------------------ status
    def status(self, fresh: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        if not fresh and self._status_cache and now - self._status_cache[0] < 10:
            return self._status_cache[1]
        if not self.enabled:
            out = {
                "available": False,
                "reason": "AI is disabled by configuration",
                "model": self.model,
            }
        else:
            version = self.client.version()
            if version is None:
                out = {
                    "available": False,
                    "model": self.model,
                    "reason": "the model server is not reachable",
                    "detail": self.client.last_error,
                    "breaker": self.client.breaker.state,
                }
            else:
                try:
                    info = self.client.model_info(self.model)
                    out = {
                        "available": True,
                        "model": self.model,
                        "digest": info.digest[:12],
                        "server_version": version,
                        "parameters": info.parameter_size,
                        "quantization": info.quantization,
                        "breaker": self.client.breaker.state,
                    }
                except AIUnavailable as exc:
                    out = {
                        "available": False,
                        "model": self.model,
                        "reason": str(exc),
                        "server_version": version,
                    }
        self._status_cache = (now, out)
        return out

    # -------------------------------------------------------------------- core
    def _call(
        self,
        task: str,
        system: str,
        user: str,
        schema: type[BaseModel],
        budget: Budget | None,
        calls: list[dict[str, Any]],
    ) -> dict[str, Any]:
        if not self.enabled:
            raise AIUnavailable("AI is disabled by configuration")
        info = self.client.model_info(self.model)
        key = hashlib.sha256(
            "\x1f".join(
                [prompts.PROMPT_VERSION, task, self.model, info.digest, system, user]
            ).encode()
        ).hexdigest()
        cached = self.svc.llm_cache.get(key)
        if cached is not None:
            calls.append(
                {
                    "task": task,
                    "cached": True,
                    "duration_ms": 0,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "attempts": 0,
                }
            )
            self.svc.recorder.record(
                "llm_call", task, duration_ms=0, value=0, cached=True, model=self.model
            )
            return dict(cached["response"])
        if budget is not None:
            budget.take_llm_call()
        timeout = (
            None if budget is None else max(5.0, min(self.client.timeout_s, budget.remaining_s()))
        )
        res = self.client.chat_structured(self.model, system, user, schema, timeout_s=timeout)
        self.svc.llm_cache.put(
            key, task, self.model, res.data, res.prompt_tokens, res.completion_tokens, res.total_ms
        )
        calls.append(
            {
                "task": task,
                "cached": False,
                "duration_ms": res.total_ms,
                "load_ms": res.load_ms,
                "prompt_tokens": res.prompt_tokens,
                "completion_tokens": res.completion_tokens,
                "attempts": res.attempts,
            }
        )
        self.svc.recorder.record(
            "llm_call",
            task,
            duration_ms=res.total_ms,
            value=(res.prompt_tokens or 0) + (res.completion_tokens or 0),
            cached=False,
            model=self.model,
            prompt_tokens=res.prompt_tokens,
            completion_tokens=res.completion_tokens,
            attempts=res.attempts,
        )
        return res.data

    # ----------------------------------------------------- change interpretation
    def interpret_change(
        self, text: str, view: GraphView, budget: Budget | None = None
    ) -> dict[str, Any]:
        calls: list[dict[str, Any]] = []
        words = set(re.findall(r"[a-z0-9]{3,}", text.lower()))
        scored = []
        for n in view.node_ids():
            name = view.node(n).name
            ws = set(norm_key(name).split())
            overlap = len(ws & words)
            if overlap:
                scored.append((-overlap, name))
        candidates = [nm for _o, nm in sorted(scored)[:40]] or [
            view.node(n).name for n in view.node_ids()
        ][:40]
        data = self._call(
            "interpret",
            prompts.INTERPRET_SYSTEM,
            prompts.interpret_prompt(text, candidates),
            ChangeInterpretation,
            budget,
            calls,
        )
        parsed = ChangeInterpretation.model_validate(data)
        by_name = {norm_key(view.node(n).name): n for n in view.node_ids()}
        targets, unresolved = [], []
        for t in parsed.targets:
            eid = by_name.get(norm_key(t))
            (targets.append(eid) if eid else unresolved.append(t))
        return {
            "kind": parsed.kind,
            "targets": targets,
            "unresolved": unresolved,
            "replacement": parsed.replacement,
            "ambiguities": parsed.ambiguities,
            "calls": calls,
            "candidates_offered": len(candidates),
        }

    # --------------------------------------------------------------- extraction
    def extract_relations(
        self, passages: Sequence[Passage], catalog: Catalog, passage_ids: Sequence[str]
    ) -> tuple[list[RelationCandidate], dict[str, Any]]:
        calls: list[dict[str, Any]] = []
        out: list[RelationCandidate] = []
        meta = {
            "calls": 0,
            "cached": 0,
            "proposed": 0,
            "accepted": 0,
            "rejected": 0,
            "errors": 0,
            "unavailable": 0,
        }
        if not self.enabled:
            return out, meta
        for p in passages:
            ms = catalog.mentions(p.text)
            ids = sorted({m.entity_id for m in ms})
            if len(ids) < 2:
                continue
            names = [catalog.entries[i].name for i in ids]
            try:
                data = self._call(
                    "extract",
                    prompts.EXTRACT_SYSTEM,
                    prompts.extract_prompt(p.text, names),
                    ExtractedRelations,
                    None,
                    calls,
                )
            except AIUnavailable:
                meta["unavailable"] = 1
                break
            except AIOutputError:
                meta["errors"] += 1
                continue
            by_name = {norm_key(catalog.entries[i].name): i for i in ids}
            for r in ExtractedRelations.model_validate(data).relations:
                meta["proposed"] += 1
                s, t = by_name.get(norm_key(r.source)), by_name.get(norm_key(r.target))
                if not s or not t or s == t or not quote_in(r.quote, p.text, min_len=8):
                    meta["rejected"] += 1
                    continue
                rel = normalise_relation(
                    RelationType(r.relation), catalog.type_of(s), catalog.type_of(t)
                )
                if rel is None:
                    meta["rejected"] += 1
                    continue
                meta["accepted"] += 1
                out.append(
                    RelationCandidate(
                        s,
                        t,
                        rel,
                        "supports",
                        p.idx,
                        p.char_start,
                        p.char_end,
                        r.quote.strip(),
                        "ai",
                        f"{self.model}",
                    )
                )
        meta["calls"] = sum(1 for c in calls if not c["cached"])
        meta["cached"] = sum(1 for c in calls if c["cached"])
        return out, meta

    # ------------------------------------------------------------ policy review
    def review_policies(
        self,
        change_text: str,
        impact: ImpactResult,
        view: GraphView,
        budget: Budget | None,
        calls: list[dict[str, Any]],
    ) -> dict[str, Any]:
        gov_ids = [g.id for g in impact.governance]
        gov_ids += [c.id for c in impact.changed if view.node(c.id).cls is EntityClass.GOVERNANCE]
        if not gov_ids:
            return {
                "status": "skipped",
                "reason": "no policy, contract or requirement is in scope",
                "findings": [],
            }
        passages = retrieve(self.svc, gov_ids, names=[view.node(g).name for g in gov_ids], limit=8)
        if not passages:
            return {
                "status": "skipped",
                "reason": "no source passages are linked to the governing items",
                "findings": [],
            }
        affected = [view.node(c.id).name for c in impact.changed] + [
            i.name for i in impact.impacted[:15]
        ]
        data = self._call(
            "policy",
            prompts.POLICY_SYSTEM,
            prompts.policy_prompt(
                change_text,
                [view.node(g).name for g in gov_ids],
                affected,
                [(p.ref, p.text) for p in passages],
            ),
            PolicyReview,
            budget,
            calls,
        )
        review = PolicyReview.model_validate(data)
        pmap = {p.ref: p.text for p in passages}
        by_name = {norm_key(view.node(n).name): n for n in view.node_ids()}
        findings = []
        for f in review.findings:
            chk = check_quoted_finding(f.quote, f.reference, pmap, f.concern)
            gid = by_name.get(norm_key(f.governing_item))
            reasons = list(chk.reasons)
            label = chk.label
            if gid is None or gid not in gov_ids:
                label, reasons = "unsupported", [*reasons, "governing item is not in scope"]
            affected_ids = [by_name[norm_key(a)] for a in f.affected if norm_key(a) in by_name]
            if len(affected_ids) < len(f.affected) and label != "unsupported":
                label, reasons = "inferred", [*reasons, "names entities that do not exist"]
            ref = next((p for p in passages if p.ref == f.reference), None)
            findings.append(
                {
                    "kind": f.kind,
                    "governing_item": gid,
                    "governing_name": f.governing_item,
                    "affected": affected_ids,
                    "concern": f.concern,
                    "quote": f.quote,
                    "reference": f.reference,
                    "passage_id": ref.passage_id if ref else None,
                    "document_id": ref.document_id if ref else None,
                    "label": label,
                    "reasons": reasons,
                    "source": "ai",
                }
            )
        return {
            "status": "ok",
            "findings": findings,
            "not_assessable": review.not_assessable,
            "passages": [_passage_json(p) for p in passages],
        }

    # ---------------------------------------------------------------- narrative
    def explain(
        self,
        change_text: str,
        impact: ImpactResult,
        risk: RiskAssessment,
        plan: ImplementationPlan,
        view: GraphView,
        policy: dict[str, Any] | None,
        budget: Budget | None,
        calls: list[dict[str, Any]],
    ) -> dict[str, Any]:
        top = [i for i in impact.impacted if i.tier is Tier.IMPACTED][:10] + [
            i for i in impact.impacted if i.tier is Tier.AT_RISK
        ][:4]
        findings: list[tuple[str, str]] = []
        f_entities: dict[str, frozenset[str]] = {}
        for k, i in enumerate(top, 1):
            fid = f"F{k}"
            path = " -> ".join(view.node(s.node).name for s in i.path)
            tier = "impacted" if i.tier is Tier.IMPACTED else "at risk if unmitigated"
            findings.append(
                (fid, f"{i.name} ({i.type.value}) is {tier} at {i.score / SCALE:.2f} via {path}")
            )
            f_entities[fid] = frozenset(s.node for s in i.path)
        base = len(findings)
        for k, g in enumerate(impact.governance[:4], base + 1):
            fid = f"F{k}"
            findings.append(
                (
                    fid,
                    f"{g.name} ({g.type.value.replace('_', ' ')}) applies to "
                    + ", ".join(view.node(a).name for a in g.applies_to[:5]),
                )
            )
            f_entities[fid] = frozenset((g.id, *g.applies_to))
        passages = [(p["ref"], p["text"]) for p in (policy or {}).get("passages", [])][:4]
        facts = {
            "change": change_text,
            "changed": [c.name for c in impact.changed],
            "impacted_count": len(impact.tier(Tier.IMPACTED)),
            "at_risk_count": len(impact.tier(Tier.AT_RISK)),
            "departments": [d.name for d in impact.departments],
            "risk_index": None if risk.score is None else round(risk.score / SCALE, 2),
            "risk_range": [round(risk.low / SCALE, 2), round(risk.high / SCALE, 2)],
            "risk_band": risk.band,
            "evidence_confidence": risk.confidence.level,
            "financial_exposure_usd_per_day": risk.financial.usd_per_day,
            "single_points_of_failure": [s.name for s in impact.spofs],
            "dependency_cycles": [[view.node(n).name for n in c.nodes] for c in impact.cycles],
            "required_approvals": sorted({a.approver_name for a in impact.approvals}),
            "open_questions": [q.question for q in plan.open_questions[:5]],
        }
        data = self._call(
            "narrative",
            prompts.NARRATIVE_SYSTEM,
            prompts.narrative_prompt(facts, findings, passages),
            Narrative,
            budget,
            calls,
        )
        nar = Narrative.model_validate(data)
        cat = catalog_for(view)
        in_scope = frozenset(
            [c.id for c in impact.changed]
            + [i.id for i in impact.impacted]
            + [g.id for g in impact.governance]
            + [s.id for s in impact.stakeholders]
            + [d.id for d in impact.departments]
        )
        known = frozenset(view.node_ids())
        numbers = allowed_numbers(
            [*_walk(facts), *[t for _f, t in findings], *[t for _p, t in passages]]
        )
        pmap = dict(passages)

        def label(text: str, refs: Sequence[str]) -> dict[str, Any]:
            mentioned = sorted({m.entity_id for m in cat.mentions(text)})
            chk = check_claim(
                text,
                refs,
                findings=f_entities,
                passages=pmap,
                mentioned=mentioned,
                in_scope=in_scope,
                known=known,
                numbers=numbers,
            )
            return {"label": chk.label, "reasons": list(chk.reasons), "entities": mentioned}

        summary_check = label(nar.summary, [r for c in nar.claims for r in c.references])
        claims = [
            {"text": c.text, "references": c.references, **label(c.text, c.references)}
            for c in nar.claims
        ]
        mitigations = []
        for m in nar.mitigations:
            lab = label(m.action, m.references)
            names_ok = all(
                norm_key(e) in {norm_key(view.node(n).name) for n in in_scope} for e in m.entities
            )
            if not names_ok and lab["label"] != "unsupported":
                lab["label"] = "inferred"
                lab["reasons"].append("refers to entities outside the computed impact")
            mitigations.append(
                {
                    "action": m.action,
                    "entities": m.entities,
                    "references": m.references,
                    **lab,
                    "source": "ai",
                }
            )
        return {
            "status": "ok",
            "summary": nar.summary,
            "summary_check": summary_check,
            "claims": claims,
            "mitigations": mitigations,
            "open_questions": nar.open_questions,
            "findings": [{"id": f, "text": t} for f, t in findings],
        }

    # ---------------------------------------------------------------- assess
    def assess(
        self,
        change_text: str,
        impact: ImpactResult,
        risk: RiskAssessment,
        plan: ImplementationPlan,
        view: GraphView,
        budget: Budget | None,
        want_policy: bool = True,
        want_narrative: bool = True,
    ) -> dict[str, Any]:
        calls: list[dict[str, Any]] = []
        out: dict[str, Any] = {
            "model": self.model,
            "prompt_version": prompts.PROMPT_VERSION,
            "calls": calls,
            "errors": [],
        }
        try:
            out["digest"] = self.client.model_info(self.model).digest[:12]
        except AIUnavailable as exc:
            out.update(status="unavailable", reason=str(exc))
            return out
        policy = None
        for task, wanted in (("policy", want_policy), ("narrative", want_narrative)):
            if not wanted:
                continue
            try:
                if task == "policy":
                    policy = self.review_policies(change_text, impact, view, budget, calls)
                    out["policy"] = policy
                else:
                    out["narrative"] = self.explain(
                        change_text, impact, risk, plan, view, policy, budget, calls
                    )
            except BudgetExceeded as exc:
                out["errors"].append({"task": task, "error": "budget", "detail": str(exc)})
            except AIUnavailable as exc:
                out["errors"].append({"task": task, "error": "unavailable", "detail": str(exc)})
                break
            except AIOutputError as exc:
                out["errors"].append(
                    {"task": task, "error": "invalid_output", "detail": str(exc)[:300]}
                )
        produced = [k for k in ("policy", "narrative") if k in out]
        out["status"] = (
            "ok"
            if produced and not out["errors"]
            else (
                "partial"
                if produced
                else "unavailable"
                if any(e["error"] == "unavailable" for e in out["errors"])
                else "error"
            )
        )
        return out


def _passage_json(p: RetrievedPassage) -> dict[str, Any]:
    return {
        "ref": p.ref,
        "passage_id": p.passage_id,
        "document_id": p.document_id,
        "title": p.title,
        "text": p.text,
        "reason": p.reason,
    }


def _walk(obj: Any) -> list[Any]:
    if isinstance(obj, dict):
        return [x for v in obj.values() for x in _walk(v)]
    if isinstance(obj, list):
        return [x for v in obj for x in _walk(v)]
    return [obj]
