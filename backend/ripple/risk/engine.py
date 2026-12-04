"""Explainable, configurable risk assessment over a deterministic impact result.

Each factor is normalised to [0, 1] and reported with the inputs it used and a
sentence explaining the calculation. A factor that has no inputs is
*unknown*: it is excluded from the point estimate (weights are renormalised
over known factors) and contributes its full [0, 1] range to the reported
interval, so missing data can only widen the interval, never lower risk.

Severity and evidence confidence are separate outputs. Nothing here is a
probability.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from ripple.domain.model import (
    CRITICALITY_WEIGHT,
    SCALE,
    Criticality,
    EntityClass,
    EntityType,
    Redundancy,
    Tier,
    mul,
)
from ripple.graph.results import ImpactedEntity, ImpactResult
from ripple.graph.view import GraphView
from ripple.risk.config import FACTOR_LABELS, RiskConfig

DISCLAIMER = (
    "Heuristic severity index computed from configured weights. It ranks and explains "
    "risk; it is not a probability and has not been calibrated against outcomes."
)


@dataclass(frozen=True, slots=True)
class RiskFactor:
    key: str
    label: str
    weight: int
    status: str  # "known" | "partial" | "unknown"
    value: int | None
    low: int
    high: int
    explanation: str
    inputs: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ExposureItem:
    entity: str
    attribute: str
    amount_usd: int
    impact: int
    exposure_usd: int


@dataclass(frozen=True, slots=True)
class FinancialExposure:
    usd_per_day: int | None
    items: tuple[ExposureItem, ...]
    note: str


@dataclass(frozen=True, slots=True)
class EvidenceConfidence:
    level: str  # "high" | "medium" | "low" | "none"
    confirmed_share: int
    total: int
    confirmed: int
    inferred: int
    conflicting: int
    unknown_strength: int
    factor_coverage: int
    explanation: str


@dataclass(frozen=True, slots=True)
class RiskAssessment:
    config_version: str
    score: int | None
    low: int
    high: int
    band: str
    band_high: str
    coverage: int
    factors: tuple[RiskFactor, ...]
    confidence: EvidenceConfidence
    financial: FinancialExposure
    disclaimer: str


def _band(cfg: RiskConfig, v: int) -> str:
    for name, upto in cfg.bands:
        if v <= upto:
            return name
    return cfg.bands[-1][0]


def _pct(v: int | None) -> str:
    return "unknown" if v is None else f"{v / SCALE:.2f}"


def _factor(
    cfg: RiskConfig,
    key: str,
    value: int | None,
    low: int,
    high: int,
    explanation: str,
    inputs: Sequence[str],
    partial: bool = False,
) -> RiskFactor:
    if value is None:
        status = "unknown"
        low, high = 0, SCALE
    else:
        status = "partial" if partial or low != high else "known"
    return RiskFactor(
        key=key,
        label=FACTOR_LABELS[key],
        weight=cfg.weights[key],
        status=status,
        value=value,
        low=low,
        high=high,
        explanation=explanation,
        inputs=tuple(sorted(set(inputs))),
    )


def assess_risk(
    view: GraphView, impact: ImpactResult, cfg: RiskConfig, material: int
) -> RiskAssessment:
    # an entity that is only being added affects nothing until something depends on it
    added = set(impact.added)
    changed_ids = [c.id for c in impact.changed if c.id not in added]
    impacted = list(impact.impacted)
    imp_tier = [i for i in impacted if i.tier is Tier.IMPACTED]
    weight_of = {
        i.id: (i.score if i.tier is Tier.IMPACTED else mul(i.score, cfg.at_risk_weight))
        for i in impacted
    }
    scope_score: dict[str, int] = dict.fromkeys(changed_ids, SCALE)
    for i in imp_tier:
        if i.score >= material:
            scope_score[i.id] = max(scope_score.get(i.id, 0), i.score)
    factors: list[RiskFactor] = []

    # 1. criticality of what is changed or materially impacted
    known = [(n, s, view.node(n).criticality) for n, s in scope_score.items()]
    with_crit = [(n, s, c) for n, s, c in known if c is not None]
    no_crit = [n for n, _s, c in known if c is None]
    if with_crit:
        vals = [mul(CRITICALITY_WEIGHT[c], s) for _n, s, c in with_crit]
        lo = max(vals)
        hi = max([lo, *[s for n, s, _c in known if n in no_crit]])
        top = max(with_crit, key=lambda x: (mul(CRITICALITY_WEIGHT[x[2]], x[1]), x[0]))
        factors.append(
            _factor(
                cfg,
                "criticality",
                lo,
                lo,
                hi,
                f"Highest criticality × impact among changed and materially impacted entities: "
                f"{view.node(top[0]).name} ({top[2].value}, impact {_pct(top[1])})."
                + (
                    f" Criticality unknown for {len(no_crit)} entit(ies); the upper bound assumes critical."
                    if no_crit
                    else ""
                ),
                [n for n, _s, _c in with_crit],
                partial=bool(no_crit),
            )
        )
    else:
        factors.append(
            _factor(
                cfg,
                "criticality",
                None,
                0,
                0,
                "No criticality is recorded for any changed or materially impacted entity.",
                no_crit,
            )
        )

    # 2. dependency strength: how tightly the direct dependents are coupled
    direct = [i for i in imp_tier if i.direct]
    if not direct:
        factors.append(
            _factor(
                cfg,
                "dependency_strength",
                0,
                0,
                0,
                "No entity depends directly on the changed entities.",
                [],
            )
        )
    else:
        top_d = max(direct, key=lambda i: (i.score, i.id))
        assumed = [i.id for i in direct if "unknown_strength" in i.path_flags]
        factors.append(
            _factor(
                cfg,
                "dependency_strength",
                top_d.score,
                top_d.score,
                top_d.score,
                f"Strongest direct dependency: {top_d.name} at {_pct(top_d.score)} across {len(direct)} direct dependent(s)."
                + (
                    f" {len(assumed)} use relationships of unknown strength, counted at full strength."
                    if assumed
                    else ""
                ),
                [i.id for i in direct],
                partial=bool(assumed),
            )
        )

    # 3. downstream impact: criticality-weighted breadth, at-risk tier discounted
    total_lo = total_hi = 0
    unknown_c = 0
    for i in impacted:
        w = weight_of[i.id]
        if i.criticality is None:
            unknown_c += 1
            total_lo += mul(w, CRITICALITY_WEIGHT[Criticality.LOW])
            total_hi += mul(w, CRITICALITY_WEIGHT[Criticality.CRITICAL])
        else:
            cw = CRITICALITY_WEIGHT[i.criticality]
            total_lo += mul(w, cw)
            total_hi += mul(w, cw)
    ref = cfg.downstream_reference
    d_lo, d_hi = min(SCALE, total_lo * SCALE // ref), min(SCALE, total_hi * SCALE // ref)
    d_mid = (d_lo + d_hi) // 2
    factors.append(
        _factor(
            cfg,
            "downstream_impact",
            d_mid,
            d_lo,
            d_hi,
            f"{len(imp_tier)} impacted and {len(impacted) - len(imp_tier)} at-risk entities, weighted by impact and "
            f"criticality (at-risk × {_pct(cfg.at_risk_weight)}), against a reference of {ref / SCALE:g} fully "
            "impacted critical entities."
            + (
                f" {unknown_c} have unknown criticality; bounds assume low and critical."
                if unknown_c
                else ""
            ),
            [i.id for i in impacted],
            partial=bool(unknown_c),
        )
    )

    # 4. financial exposure, only when monetary inputs exist
    fin = _financial(view, impact, scope_score, cfg)
    if fin.usd_per_day is None:
        factors.append(_factor(cfg, "financial_exposure", None, 0, 0, fin.note, []))
    else:
        v = min(SCALE, fin.usd_per_day * SCALE // max(1, cfg.financial_reference))
        factors.append(
            _factor(
                cfg,
                "financial_exposure",
                v,
                v,
                v,
                f"Estimated {fin.usd_per_day:,} USD/day at stake against a reference of "
                f"{cfg.financial_reference:,} USD/day. {fin.note}",
                [x.entity for x in fin.items],
            )
        )

    # 5. compliance sensitivity
    gov_vals = [(g.id, cfg.governance_sensitivity.get(g.type.value, 0)) for g in impact.governance]
    changed_gov = [
        (c, cfg.governance_sensitivity.get(view.node(c).type.value, 0))
        for c in changed_ids
        if view.node(c).cls is EntityClass.GOVERNANCE
    ]
    cls_vals = []
    for n in list(scope_score):
        dc = view.node(n).attributes.get("data_classification")
        if isinstance(dc, str) and dc in cfg.data_classification:
            cls_vals.append((n, cfg.data_classification[dc]))
    all_vals = gov_vals + changed_gov + cls_vals
    if all_vals:
        top_c = max(all_vals, key=lambda x: (x[1], x[0]))
        factors.append(
            _factor(
                cfg,
                "compliance_sensitivity",
                top_c[1],
                top_c[1],
                top_c[1],
                f"{len(gov_vals) + len(changed_gov)} governing policy/contract/requirement link(s) and "
                f"{len(cls_vals)} data classification(s) in scope; most sensitive: {view.node(top_c[0]).name}.",
                [x[0] for x in all_vals],
            )
        )
    else:
        factors.append(
            _factor(
                cfg,
                "compliance_sensitivity",
                None,
                0,
                0,
                "No governing policy, contract or requirement and no data classification is recorded for "
                "the affected entities. This may mean they are unregulated or that the links are undocumented.",
                [],
            )
        )

    # 6. redundancy gap of the changed operational entities
    ops = [c for c in changed_ids if view.node(c).cls is EntityClass.OPERATIONAL]
    if not ops:
        factors.append(
            _factor(
                cfg,
                "redundancy_gap",
                0,
                0,
                0,
                "No operational entity is changed, so redundancy does not apply.",
                [],
            )
        )
    else:
        known_r = [
            (c, cfg.redundancy_gap[view.node(c).redundancy.value])
            for c in ops
            if view.node(c).redundancy is not Redundancy.UNKNOWN
        ]
        unknown_r = [c for c in ops if view.node(c).redundancy is Redundancy.UNKNOWN]
        if not known_r:
            factors.append(
                _factor(
                    cfg,
                    "redundancy_gap",
                    None,
                    0,
                    0,
                    "Redundancy has not been assessed for the changed entities.",
                    unknown_r,
                )
            )
        else:
            v = max(x[1] for x in known_r)
            factors.append(
                _factor(
                    cfg,
                    "redundancy_gap",
                    v,
                    v,
                    SCALE if unknown_r else v,
                    "Redundancy of changed entities: "
                    + ", ".join(f"{view.node(c).name}={view.node(c).redundancy.value}" for c in ops)
                    + ".",
                    ops,
                    partial=bool(unknown_r),
                )
            )

    # 7. data availability: stores and pipelines hit
    data_hits = [i for i in impacted if i.type in (EntityType.DATABASE, EntityType.DATA_PIPELINE)]
    data_changed = [
        c
        for c in changed_ids
        if view.node(c).type in (EntityType.DATABASE, EntityType.DATA_PIPELINE)
    ]
    if data_changed:
        factors.append(
            _factor(
                cfg,
                "data_availability",
                SCALE,
                SCALE,
                SCALE,
                "A database or data pipeline is itself being changed.",
                data_changed,
            )
        )
    elif data_hits:
        top_h = max(data_hits, key=lambda i: (weight_of[i.id], i.id))
        factors.append(
            _factor(
                cfg,
                "data_availability",
                weight_of[top_h.id],
                weight_of[top_h.id],
                weight_of[top_h.id],
                f"{len(data_hits)} data store(s) or pipeline(s) affected; strongest: {top_h.name}.",
                [i.id for i in data_hits],
            )
        )
    else:
        factors.append(
            _factor(
                cfg, "data_availability", 0, 0, 0, "No database or data pipeline is affected.", []
            )
        )

    # 8. customer impact
    scoped = dict.fromkeys(changed_ids, SCALE) | {i.id: weight_of[i.id] for i in impacted}
    flagged: list[tuple[str, int]] = []
    unknown_cf: list[str] = []
    for n, w in scoped.items():
        cf = view.node(n).attributes.get("customer_facing")
        if cf is True:
            flagged.append((n, w))
        elif cf is None and view.node(n).cls is EntityClass.OPERATIONAL:
            unknown_cf.append(n)
    if flagged:
        top_f = max(flagged, key=lambda x: (x[1], x[0]))
        factors.append(
            _factor(
                cfg,
                "customer_impact",
                top_f[1],
                top_f[1],
                top_f[1] if not unknown_cf else max(top_f[1], max(scoped[u] for u in unknown_cf)),
                f"{len(flagged)} customer-facing entit(ies) affected; strongest: {view.node(top_f[0]).name}.",
                [x[0] for x in flagged],
                partial=bool(unknown_cf),
            )
        )
    elif unknown_cf and len(unknown_cf) == len(
        [n for n in scoped if view.node(n).cls is EntityClass.OPERATIONAL]
    ):
        factors.append(
            _factor(
                cfg,
                "customer_impact",
                None,
                0,
                0,
                "Whether affected entities face customers is not recorded.",
                unknown_cf,
            )
        )
    else:
        hi = max((scoped[u] for u in unknown_cf), default=0)
        factors.append(
            _factor(
                cfg,
                "customer_impact",
                0,
                0,
                hi,
                "No affected entity is recorded as customer-facing."
                + (f" {len(unknown_cf)} are unclassified." if unknown_cf else ""),
                unknown_cf,
                partial=bool(unknown_cf),
            )
        )

    total_w = sum(f.weight for f in factors)
    known_f = [f for f in factors if f.value is not None]
    known_w = sum(f.weight for f in known_f)
    score = (
        (sum(f.weight * f.value for f in known_f if f.value is not None) // known_w)
        if known_w
        else None
    )
    low = sum(f.weight * f.low for f in factors) // total_w
    high = sum(f.weight * f.high for f in factors) // total_w
    coverage = known_w * SCALE // total_w
    conf = _confidence(impacted, coverage, cfg)
    return RiskAssessment(
        config_version=cfg.version,
        score=score,
        low=low,
        high=high,
        band=_band(cfg, score) if score is not None else "unknown",
        band_high=_band(cfg, high),
        coverage=coverage,
        factors=tuple(factors),
        confidence=conf,
        financial=fin,
        disclaimer=DISCLAIMER,
    )


def _financial(
    view: GraphView, impact: ImpactResult, scope: Mapping[str, int], cfg: RiskConfig
) -> FinancialExposure:
    items: list[ExposureItem] = []
    for n in sorted(scope):
        amt = view.node(n).attributes.get("revenue_per_day_usd")
        if isinstance(amt, int) and amt > 0:
            items.append(
                ExposureItem(n, "revenue_per_day_usd", amt, scope[n], amt * scope[n] // SCALE)
            )
    contracts = [g for g in impact.governance if g.type is EntityType.CONTRACT]
    for c in contracts:
        pen = view.node(c.id).attributes.get("penalty_per_day_usd")
        if isinstance(pen, int) and pen > 0:
            items.append(
                ExposureItem(
                    c.id, "penalty_per_day_usd", pen, c.max_score, pen * c.max_score // SCALE
                )
            )
    if not items:
        return FinancialExposure(
            None,
            (),
            "No revenue or contractual penalty figures are recorded for the affected entities, "
            "so no financial estimate is made.",
        )
    total = sum(i.exposure_usd for i in items)
    return FinancialExposure(
        total,
        tuple(items),
        "Sum of recorded daily revenue and contractual penalties, each scaled by its impact score. "
        "Only recorded figures are used.",
    )


def _confidence(
    impacted: Sequence[ImpactedEntity], coverage: int, cfg: RiskConfig
) -> EvidenceConfidence:
    if not impacted:
        return EvidenceConfidence(
            "none", 0, 0, 0, 0, 0, 0, coverage, "There are no impact findings to assess."
        )
    total_w = sum(i.score for i in impacted) or 1
    confirmed_w = sum(i.score for i in impacted if not i.path_flags)
    share = confirmed_w * SCALE // total_w
    blended = (share + coverage) // 2
    level = (
        "high"
        if blended >= cfg.confidence_high
        else ("medium" if blended >= cfg.confidence_medium else "low")
    )
    c = sum(1 for i in impacted if not i.path_flags)
    inf = sum(1 for i in impacted if "inferred" in i.path_flags)
    con = sum(1 for i in impacted if "conflicting" in i.path_flags)
    unk = sum(1 for i in impacted if "unknown_strength" in i.path_flags)
    return EvidenceConfidence(
        level,
        share,
        len(impacted),
        c,
        inf,
        con,
        unk,
        coverage,
        f"{c} of {len(impacted)} findings rest only on confirmed relationships with known strength "
        f"({share / SCALE:.0%} by impact weight); {coverage / SCALE:.0%} of the risk weight has inputs.",
    )
