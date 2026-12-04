"""Mechanical validation of AI output against deterministic facts and sources.

Labels, from strongest to weakest:

* ``verified``   – every entity in the claim is part of a cited deterministic
  finding, so the claim restates a graph path the engine computed;
* ``supported``  – it cites real passages, quotes (where required) appear
  verbatim, and the cited text shares substantive vocabulary with the claim.
  This is lexical evidence of relevance, not proof that the claim follows;
* ``inferred``   – references are valid but do not demonstrate the claim, or
  it cites nothing while naming only real, in-scope entities;
* ``unsupported``– a reference, entity, quote or number does not check out.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

_WS = re.compile(r"\s+")
_WORD = re.compile(r"[a-z][a-z0-9-]{3,}")
_NUM = re.compile(r"(?<![A-Za-z#])(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?\s*(%|percent)?")
_STOP = frozenset(
    [
        "this",
        "that",
        "with",
        "from",
        "have",
        "will",
        "would",
        "should",
        "could",
        "they",
        "them",
        "their",
        "there",
        "these",
        "those",
        "which",
        "into",
        "about",
        "after",
        "before",
        "other",
        "than",
        "then",
        "also",
        "only",
        "must",
        "such",
        "more",
        "most",
        "some",
        "each",
        "every",
        "when",
        "what",
        "where",
        "while",
        "being",
        "been",
        "were",
        "your",
        "ours",
        "ourselves",
        "change",
        "changes",
        "proposed",
        "impact",
        "impacted",
        "affect",
        "affected",
        "affects",
        "system",
        "systems",
        "entity",
        "entities",
    ]
)


def norm_text(s: str) -> str:
    s = s.lower().replace("’", "'").replace("“", '"').replace("”", '"')
    return _WS.sub(" ", s).strip(" .,;:\"'")


def quote_in(quote: str, text: str, min_len: int = 12) -> bool:
    q = norm_text(quote)
    return len(q) >= min_len and q in norm_text(text)


def content_words(s: str) -> set[str]:
    return {w for w in _WORD.findall(s.lower()) if w not in _STOP}


def relevance(claim: str, source: str) -> float:
    cw = content_words(claim)
    if not cw:
        return 0.0
    return len(cw & content_words(source)) / len(cw)


def numbers_in(text: str) -> list[str]:
    out = []
    for m in _NUM.finditer(text):
        whole = m.group(1).replace(",", "")
        frac = m.group(2)
        out.append(f"{whole}.{frac}" if frac else whole)
    return out


def allowed_numbers(values: Iterable[object]) -> set[str]:
    """Canonical string forms of every number the model was given."""
    out: set[str] = set()
    for v in values:
        if isinstance(v, bool) or v is None:
            continue
        if isinstance(v, int):
            out.add(str(v))
        elif isinstance(v, float):
            out.update({f"{v:.2f}", f"{v:.1f}", f"{v:.3f}", str(round(v)), f"{v * 100:.0f}"})
        elif isinstance(v, str):
            for n in numbers_in(v):
                out.add(n)
                # a fraction given as 0.40 may be written as 40 (per cent)
                if n.startswith("0.") and len(n) > 2:
                    out.add(str(round(float(n) * 100)))
    # trailing-zero variants: "0.50" and "0.5"
    out |= {x.rstrip("0").rstrip(".") for x in out if "." in x}
    return out


@dataclass(frozen=True, slots=True)
class Check:
    label: str
    reasons: tuple[str, ...] = field(default_factory=tuple)


def check_claim(
    text: str,
    references: Sequence[str],
    *,
    findings: Mapping[str, frozenset[str]],
    passages: Mapping[str, str],
    mentioned: Iterable[str],
    in_scope: frozenset[str],
    known: frozenset[str],
    numbers: set[str],
    relevance_threshold: float = 0.25,
) -> Check:
    """Label one narrative claim. ``mentioned`` are entity ids found in the claim text."""
    reasons: list[str] = []
    ents = set(mentioned)
    bad_refs = [r for r in references if r not in findings and r not in passages]
    if bad_refs:
        reasons.append(f"cites unknown reference(s) {', '.join(bad_refs)}")
    unknown_ents = [e for e in ents if e not in known]
    if unknown_ents:
        reasons.append("names entities that do not exist")
    stray = [
        n for n in numbers_in(text) if n not in numbers and n.rstrip("0").rstrip(".") not in numbers
    ]
    if stray:
        reasons.append(f"states number(s) not in the deterministic results: {', '.join(stray[:5])}")
    if reasons:
        return Check("unsupported", tuple(reasons))
    out_of_scope = sorted(e for e in ents if e not in in_scope)
    f_refs = [r for r in references if r in findings]
    p_refs = [r for r in references if r in passages]
    covered: set[str] = set()
    for r in f_refs:
        covered |= findings[r]
    if f_refs and ents and ents <= covered:
        return Check("verified", ("every named entity belongs to a cited computed finding",))
    if p_refs:
        best = max(relevance(text, passages[r]) for r in p_refs)
        if best >= relevance_threshold and not out_of_scope:
            return Check("supported", (f"cited text shares {best:.0%} of the claim's key terms",))
        reasons.append(f"cited passages share only {best:.0%} of the claim's key terms")
    if f_refs and not ents:
        return Check("inferred", ("cites computed findings but names no entity they cover",))
    if out_of_scope:
        reasons.append("names entities outside the computed impact")
    if not references:
        reasons.append("cites no evidence")
    return Check("inferred", tuple(reasons) or ("references do not demonstrate the claim",))


def check_quoted_finding(
    quote: str,
    reference: str,
    passages: Mapping[str, str],
    statement: str,
    relevance_threshold: float = 0.2,
) -> Check:
    if reference not in passages:
        return Check("unsupported", (f"cites unknown passage {reference}",))
    if not quote_in(quote, passages[reference]):
        return Check("unsupported", ("the quote does not appear in the cited passage",))
    if norm_text(statement) == norm_text(quote) or norm_text(statement) in norm_text(
        passages[reference]
    ):
        return Check(
            "inferred",
            (
                "quote verified, but the finding only restates the source and does not assess the change",
            ),
        )
    rel = relevance(statement, passages[reference])
    if rel >= relevance_threshold:
        return Check(
            "supported", (f"quote verified; passage shares {rel:.0%} of the statement's key terms",)
        )
    return Check(
        "inferred", ("quote verified, but the passage does not clearly support the statement",)
    )
