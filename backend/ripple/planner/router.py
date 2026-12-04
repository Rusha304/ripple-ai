"""Deterministic request routing and change interpretation.

Free text is first classified with rules: dependency questions, change
requests with a recognisable verb, and entity names linked against the
catalogue. Only when the rules cannot produce a complete structured request
does the planner consider the language model.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from ripple.domain.model import ChangeKind, EntityClass
from ripple.graph.view import GraphView
from ripple.ingestion.extract import Catalog, CatalogEntry, norm_key, resolve_name

_KIND_RULES: tuple[tuple[ChangeKind, re.Pattern[str]], ...] = (
    (
        ChangeKind.REPLACE,
        re.compile(
            r"\b(?:replac\w*|swap\w*|migrat\w*\s+(?:\w+\s+){0,3}(?:to|onto|off)|move\s+(?:\w+\s+){0,3}(?:to|onto))\b",
            re.I,
        ),
    ),
    (
        ChangeKind.REMOVE,
        re.compile(
            r"\b(?:remov\w*|decommission\w*|retir\w*|sunset\w*|shut\w*\s*down|switch\w*\s+off|turn\w*\s+off|deprecat\w*|eliminat\w*|drop\w*|terminat\w*|discontinu\w*|cancel\w*)\b",
            re.I,
        ),
    ),
    (
        ChangeKind.ORG_CHANGE,
        re.compile(
            r"\b(?:reorg\w*|restructur\w*|merg\w*\s+(?:the\s+)?team|fold\w*|dissolv\w*|disband\w*|split\w*\s+(?:the\s+)?team|re-?assign\w*\s+ownership)\b",
            re.I,
        ),
    ),
    (
        ChangeKind.POLICY_CHANGE,
        re.compile(
            r"\b(?:shorten\w*|lengthen\w*|extend\w*|tighten\w*|relax\w*|revis\w*|amend\w*|renegotiat\w*)\b",
            re.I,
        ),
    ),
    (
        ChangeKind.MODIFY_INTERFACE,
        re.compile(
            r"\b(?:breaking|v\d+\b|new\s+version|api\s+change|interface|schema|endpoint|contract\s+change|deprecat\w*\s+endpoint)\b",
            re.I,
        ),
    ),
    (
        ChangeKind.MODIFY_BEHAVIOR,
        re.compile(
            r"\b(?:chang\w*|updat\w*|modif\w*|alter\w*|rework\w*|reconfigur\w*|upgrad\w*|patch\w*|tun\w*)\b",
            re.I,
        ),
    ),
)
_DOWNSTREAM = re.compile(
    r"\b(?:which|what|who)\b.*\b(?:depend\w*|rel(?:y|ies)|use\w*|read\w*|consum\w*|need\w*|call\w*)\b.*\b(?:on|from)?\b|\bdownstream\b|\bdependents?\b",
    re.I,
)
_UPSTREAM = re.compile(
    r"\bwhat\s+does\b.*\b(?:depend\w*|rel(?:y|ies)|use|need)\b|\bupstream\b|\bdepends?\s+on\s+what\b",
    re.I,
)
_QUESTION = re.compile(r"^\s*(?:which|what|who|list|show)\b|\?\s*$", re.I)
_WHAT_IF = re.compile(
    r"\bwhat\s+(?:happens|would happen|breaks|is affected)\b|\bimpact\s+of\b|\bif\s+we\b", re.I
)
_POLICY_SIGNAL = re.compile(
    r"\b(?:polic\w*|complian\w*|regulat\w*|contract\w*|sla|violat\w*|legal|obligation\w*|sox|gdpr|pci)\b",
    re.I,
)
_REPLACEMENT = re.compile(
    r"\b(?:with|by|for|to|onto)\s+(?:an?\s+|the\s+|our\s+)?(?P<name>[A-Za-z0-9][\w&/ .-]{2,60}?)(?:[.,;]|$|\s+(?:in|during|by|before|after|next|this)\b)",
    re.I,
)


@dataclass
class RoutedRequest:
    request_class: str  # dependency_query | change | unclear
    method: str  # structured | rules | ai | none
    kind: ChangeKind | None = None
    targets: list[str] = field(default_factory=list)
    replacement_name: str | None = None
    replacement_id: str | None = None
    direction: str | None = None  # for dependency queries
    signals: list[str] = field(default_factory=list)
    candidates: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        if self.request_class == "dependency_query":
            return bool(self.targets)
        return self.kind is not None and bool(self.targets)


def catalog_of(view: GraphView) -> Catalog:
    return Catalog(CatalogEntry(n, view.node(n).name, view.node(n).type) for n in view.node_ids())


def route(text: str, view: GraphView, catalog: Catalog | None = None) -> RoutedRequest:
    cat = catalog or catalog_of(view)
    t = text.strip()
    mentions = cat.mentions(t)
    ids: list[str] = []
    for m in mentions:
        if m.entity_id not in ids:
            ids.append(m.entity_id)
    signals = []
    if _POLICY_SIGNAL.search(t):
        signals.append("mentions_policy_or_contract")
    if re.search(r"\b(?:entire|whole|all of|every)\b", t, re.I):
        signals.append("broad_scope")
    is_question = bool(_QUESTION.search(t)) and not _WHAT_IF.search(t)
    if is_question and (_DOWNSTREAM.search(t) or _UPSTREAM.search(t)):
        direction = "upstream" if _UPSTREAM.search(t) else "downstream"
        r = RoutedRequest(
            "dependency_query", "rules", direction=direction, targets=ids[:1], signals=signals
        )
        if not ids:
            r.notes.append("no known entity was named in the question")
        return r
    kind: ChangeKind | None = None
    for k, rx in _KIND_RULES:
        if rx.search(t):
            kind = k
            break
    targets = list(ids)
    replacement_name = replacement_id = None
    if kind is ChangeKind.REPLACE and targets:
        after = t[t.lower().find(view.node(targets[0]).name.lower()) + 1 :]
        rm = _REPLACEMENT.search(after)
        if rm:
            replacement_name = rm.group("name").strip()
            res = resolve_name(replacement_name, None, cat)
            if res.kind == "exact" and res.entity_id and res.entity_id != targets[0]:
                replacement_id = res.entity_id
        if replacement_id in targets:
            targets.remove(replacement_id)
        targets = targets[:1]
    classes = {view.node(x).cls for x in targets}
    # a generic change verb aimed at a policy or a team means a policy or organisational change;
    # without any change verb the kind stays unknown
    if (
        targets
        and kind in (ChangeKind.MODIFY_BEHAVIOR, ChangeKind.POLICY_CHANGE)
        and classes == {EntityClass.GOVERNANCE}
    ):
        kind = ChangeKind.POLICY_CHANGE
    elif targets and kind is ChangeKind.MODIFY_BEHAVIOR and classes == {EntityClass.ORG}:
        kind = ChangeKind.ORG_CHANGE
    elif kind is ChangeKind.POLICY_CHANGE and classes and EntityClass.GOVERNANCE not in classes:
        kind = ChangeKind.MODIFY_BEHAVIOR
    if kind is ChangeKind.REPLACE and not replacement_name:
        kind = None
    r = RoutedRequest(
        "change" if targets or kind else "unclear",
        "rules",
        kind,
        targets,
        replacement_name,
        replacement_id,
        signals=signals,
    )
    if not targets:
        # offer near matches for capitalised phrases so the user can pick
        for phrase in re.findall(r"\b(?:[A-Z][\w-]+(?:\s+|$)){1,5}", t):
            res = resolve_name(phrase.strip(), None, cat)
            for eid, score in res.candidates[:3]:
                r.candidates.append({"id": eid, "name": view.node(eid).name, "score": score})
        r.notes.append("no known entity was named")
    if kind is None:
        r.notes.append("the kind of change could not be determined from the wording")
    if kind is ChangeKind.REPLACE and replacement_name and not replacement_id:
        r.notes.append(f"'{replacement_name}' is new: it will be introduced as a new system")
    return r


def normalise_text(text: str) -> str:
    return " ".join(norm_key(w) for w in text.split())
