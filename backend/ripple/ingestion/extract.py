"""Deterministic extraction: entities, relationships, obligations and red flags.

Prose extraction is pattern-based and deliberately conservative: a
relationship is proposed only when two known entities appear in one sentence
joined by a recognised connector, and only if the entity types make the
relationship meaningful. Negated statements become *refuting* evidence;
hedged statements become review items, never relationships. Anything the
rules cannot resolve is left for review or the AI layer, whose output goes
through the same validation.
"""

from __future__ import annotations

import difflib
import itertools
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from ripple.domain.model import (
    GOVERNANCE_TYPES,
    ORG_TYPES,
    Criticality,
    EntityType,
    Redundancy,
    RelationType,
    entity_class,
)
from ripple.ingestion.parsers import Passage, split_sentences

EXTRACTOR_VERSION = "rules-1.0"

# ---------------------------------------------------------------------------
# catalog and mentions
# ---------------------------------------------------------------------------
_HEAD_NOUNS = {
    "gateway",
    "broker",
    "portal",
    "engine",
    "warehouse",
    "index",
    "service",
    "system",
    "ledger",
    "platform",
    "database",
    "pipeline",
    "export",
    "api",
    "hub",
    "store",
    "queue",
    "bus",
    "crm",
    "policy",
    "agreement",
    "contract",
    "standard",
    "regulation",
    "rule",
    "app",
    "application",
    "processor",
    "scheduler",
    "registry",
    "lake",
    "feed",
    "console",
    "suite",
}


def norm_key(name: str) -> str:
    s = name.lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    s = re.sub(r"^the ", "", s)
    return s


@dataclass(frozen=True, slots=True)
class CatalogEntry:
    id: str
    name: str
    type: EntityType
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Mention:
    entity_id: str
    start: int
    end: int
    surface: str


class Catalog:
    """Known entities with their names and aliases, for mention detection."""

    def __init__(self, entries: Iterable[CatalogEntry]) -> None:
        self.entries = {e.id: e for e in sorted(entries, key=lambda x: x.id)}
        surfaces: dict[str, set[str]] = {}
        for e in self.entries.values():
            for s in (e.name, *e.aliases):
                k = norm_key(s)
                if len(k) >= 2:
                    surfaces.setdefault(k, set()).add(e.id)
        # "the gateway" -> Lab Results Gateway, only when that head noun is unique
        heads: dict[str, set[str]] = {}
        for e in self.entries.values():
            words = norm_key(e.name).split()
            if len(words) >= 2 and words[-1] in _HEAD_NOUNS:
                heads.setdefault(words[-1], set()).add(e.id)
        self.head_aliases = {h: next(iter(ids)) for h, ids in heads.items() if len(ids) == 1}
        self.by_key = surfaces
        alts = sorted(surfaces, key=lambda k: (-len(k), k))
        # words may be separated by spaces or short punctuation ("Month-End", "A/R", "R&D")
        pattern = "|".join(r"[^A-Za-z0-9]{1,3}".join(re.escape(w) for w in k.split()) for k in alts)
        self._re = (
            re.compile(rf"(?<![A-Za-z0-9])(?:{pattern})(?![A-Za-z0-9])", re.IGNORECASE)
            if alts
            else None
        )
        head_pat = "|".join(re.escape(h) for h in sorted(self.head_aliases))
        self._head_re = re.compile(rf"\bthe ({head_pat})\b", re.IGNORECASE) if head_pat else None

    def __len__(self) -> int:
        return len(self.entries)

    def type_of(self, eid: str) -> EntityType:
        return self.entries[eid].type

    def mentions(self, text: str) -> list[Mention]:
        found: list[Mention] = []
        if self._re is not None:
            for m in self._re.finditer(text):
                surface = m.group(0)
                ids = self.by_key.get(norm_key(surface))
                if not ids or len(ids) != 1:
                    continue
                # a single ordinary word ("operations", "finance") only names an entity when
                # written the way the entity is named, i.e. capitalised
                if " " not in surface.strip() and surface[:1].islower():
                    continue
                found.append(Mention(next(iter(ids)), m.start(), m.end(), surface))
        if self._head_re is not None:
            taken = [(m.start, m.end) for m in found]
            for m in self._head_re.finditer(text):
                s, e = m.start(1), m.end(1)
                if any(a <= s < b or a < e <= b for a, b in taken):
                    continue
                found.append(Mention(self.head_aliases[m.group(1).lower()], s, e, m.group(1)))
        found.sort(key=lambda x: (x.start, -x.end))
        out: list[Mention] = []
        last_end = -1
        for mention in found:
            if mention.start >= last_end:
                out.append(mention)
                last_end = mention.end
        return out


# ---------------------------------------------------------------------------
# relation patterns
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class RelPattern:
    rel: RelationType
    regex: re.Pattern[str]
    reverse: bool = False  # True: "A <connector> B" means "B rel A"
    name: str = ""


def _p(rel: RelationType, pat: str, reverse: bool = False) -> RelPattern:
    return RelPattern(rel, re.compile(pat, re.IGNORECASE), reverse, pat)


W = r"(?:[\w'-]+\s+){0,4}"
PATTERNS: tuple[RelPattern, ...] = (
    # order matters: the first pattern that matches a connector wins
    _p(
        RelationType.REQUIRES_APPROVAL_FROM,
        r"\b(?:approved|signed off|authori[sz]ed|sanctioned)\s+by\b",
    ),
    _p(RelationType.REQUIRES_APPROVAL_FROM, r"\b(?:approval|sign-?off|authori[sz]ation)\s+from\b"),
    _p(
        RelationType.OWNED_BY,
        r"\b(?:is|are|was|were)\s+(?:owned|run|managed|maintained|operated|administered|looked after)\s+by\b",
    ),
    _p(RelationType.OWNED_BY, r"\bbelongs?\s+to\b"),
    _p(
        RelationType.OWNED_BY,
        r"\b(?:owns|look(?:s)?\s+after|is responsible for|are responsible for)\b",
        reverse=True,
    ),
    _p(RelationType.GOVERNED_BY, r"\b(?:is|are)\s+governed\s+by\b"),
    _p(RelationType.GOVERNED_BY, r"\b(?:is|are)\s+subject\s+to\b"),
    _p(RelationType.GOVERNED_BY, r"\bfalls?\s+under\b"),
    _p(RelationType.GOVERNED_BY, r"\b(?:governs|applies\s+to|covers|regulates)\b", reverse=True),
    _p(RelationType.CONSTRAINED_BY, r"\b(?:is|are)\s+(?:bound|constrained|restricted)\s+by\b"),
    _p(RelationType.CONSTRAINED_BY, r"\b(?:is|are)\s+(?:in|within)\s+(?:the\s+)?scope\s+of\b"),
    _p(RelationType.CONSTRAINED_BY, r"\b(?:must|shall)\s+comply\s+with\b"),
    _p(
        RelationType.CONSTRAINED_BY,
        r"\b(?:written|designed|intended)\s+to\s+(?:satisfy|meet|implement)\b",
    ),
    _p(RelationType.CONSTRAINED_BY, r"\b(?:is|are)\s+required\s+by\b"),
    _p(RelationType.DEPENDS_ON, r"\bcannot\b.*\bwithout\b"),
    _p(
        RelationType.DEPENDS_ON,
        r"\b(?:depends?|depending|relies|rely|relied|reliant)\s+(?:\w+\s+)?on\b",
    ),
    _p(RelationType.DEPENDS_ON, r"\bruns?\s+on\b"),
    _p(RelationType.DEPENDS_ON, r"\b(?:is|are)\s+(?:built|hosted|deployed)\s+(?:on|by|at)\b"),
    _p(RelationType.DEPENDS_ON, r"\b(?:requires?|needs?)\b"),
    _p(RelationType.DEPENDS_ON, r"\b(?:calls?|invokes?)\b"),
    _p(
        RelationType.DEPENDS_ON,
        r"\b(?:is|are)\s+(?:required|needed|relied on)\s+by\b",
        reverse=True,
    ),
    _p(
        RelationType.READS_FROM,
        rf"\b(?:reads?|pulls?|fetch(?:es)?|draws?|retrieves?|loads?|copies)\s+{W}from\b",
    ),
    _p(
        RelationType.READS_FROM,
        r"\b(?:is|are)\s+(?:refreshed|populated|loaded|fed|replicated)\s+from\b",
    ),
    _p(RelationType.READS_FROM, rf"\bpicks?\s+{W}up\s+from\b"),
    _p(RelationType.READS_FROM, r"\b(?:look-?up|lookups?)\s+(?:against|in)\b"),
    _p(RelationType.READS_FROM, r"\b(?:quer(?:y|ies)|consumes?|subscribes?\s+to)\b"),
    _p(
        RelationType.WRITES_TO,
        rf"\b(?:writes?|publish(?:es)?|push(?:es)?|posts?|stores?|records?|loads?)\s+{W}(?:to|into|onto|in)\b",
    ),
    _p(RelationType.WRITES_TO, r"\b(?:feeds|updates|populates)\b"),
    _p(RelationType.INTEGRATES_WITH, r"\b(?:integrates?|synchroni[sz]es?|interfaces?)\s+with\b"),
    _p(RelationType.INTEGRATES_WITH, rf"\b(?:exchanges?)\s+{W}with\b"),
    _p(
        RelationType.INTEGRATES_WITH,
        rf"\b(?:delivers?|transmits?|sends?|submits?|forwards?)\s+{W}to\b",
    ),
    _p(RelationType.PROVIDES_SERVICE_TO, rf"\b(?:provides?|supplies)\s+{W}(?:to|for)\b"),
    _p(RelationType.USES, r"\b(?:is|are)\s+used\s+by\b", reverse=True),
    _p(RelationType.USES, r"\b(?:uses?|using|works?\s+in|relies\s+on)\b"),
)

_CONJ = re.compile(
    r"^\s*(?:,\s*)?(?:,|and|or|as well as|plus)?\s*(?:to\s+|from\s+|on\s+|in\s+)?(?:the\s+)?$",
    re.IGNORECASE,
)
_NEGATION = re.compile(
    r"\b(?:not|no longer|never|n't|none of|nor)\b|\bno\s+(?:dependency|link|connection|longer)\b",
    re.IGNORECASE,
)
_HEDGE = re.compile(
    r"\b(?:whether|unsure|not sure|nobody (?:was|is) sure|unclear|unknown|unconfirmed|might|maybe|"
    r"possibly|perhaps|probably|to be confirmed|tbc|tbd)\b|\?\s*$",
    re.IGNORECASE,
)
_PRONOUN_START = re.compile(r"^\s*(?:it|this|they|this system|this service)\b", re.IGNORECASE)

_OPERATIONAL_RELS = {
    RelationType.DEPENDS_ON,
    RelationType.USES,
    RelationType.READS_FROM,
    RelationType.WRITES_TO,
    RelationType.INTEGRATES_WITH,
    RelationType.PROVIDES_SERVICE_TO,
}


def normalise_relation(rel: RelationType, src: EntityType, tgt: EntityType) -> RelationType | None:
    """Apply type constraints. Returns the relation to record, or None if meaningless."""
    if rel in (RelationType.GOVERNED_BY, RelationType.CONSTRAINED_BY):
        if tgt not in GOVERNANCE_TYPES:
            return None
        return RelationType.GOVERNED_BY if tgt is EntityType.POLICY else RelationType.CONSTRAINED_BY
    if rel in (RelationType.OWNED_BY, RelationType.REQUIRES_APPROVAL_FROM):
        team_in_department = (
            rel is RelationType.OWNED_BY and src is EntityType.TEAM and tgt is EntityType.DEPARTMENT
        )
        if (tgt in ORG_TYPES and src not in ORG_TYPES) or team_in_department:
            return rel
        return None
    if rel in _OPERATIONAL_RELS:
        if entity_class(src).value != "operational" or entity_class(tgt).value != "operational":
            return None
        return rel
    return None


@dataclass(frozen=True, slots=True)
class RelationCandidate:
    source: str
    target: str
    rel: RelationType
    polarity: str  # "supports" | "refutes"
    passage_idx: int
    char_start: int
    char_end: int
    quote: str
    method: str
    pattern: str


@dataclass(frozen=True, slots=True)
class UncertainClaim:
    entities: tuple[str, ...]
    passage_idx: int
    quote: str


@dataclass(frozen=True, slots=True)
class NewEntityCandidate:
    surface: str
    passage_idx: int
    quote: str
    guessed_type: EntityType


@dataclass(slots=True)
class ProseExtraction:
    relations: list[RelationCandidate] = field(default_factory=list)
    uncertain: list[UncertainClaim] = field(default_factory=list)
    unknown_entities: list[NewEntityCandidate] = field(default_factory=list)
    mentions: dict[int, list[str]] = field(default_factory=dict)
    unresolved_passages: list[int] = field(default_factory=list)


_NEW_ENTITY = re.compile(
    r"\b((?:[A-Z][A-Za-z0-9&-]+\s+){1,4}(?:System|Service|API|Platform|Database|Gateway|Portal|Engine|"
    r"Pipeline|Warehouse|Ledger|Hub|Broker|Policy|Agreement|Contract|Index|Registry|Scheduler|Processor))\b"
)
_TYPE_BY_HEAD = {
    "api": EntityType.API,
    "database": EntityType.DATABASE,
    "warehouse": EntityType.DATABASE,
    "ledger": EntityType.DATABASE,
    "index": EntityType.DATABASE,
    "registry": EntityType.DATABASE,
    "pipeline": EntityType.DATA_PIPELINE,
    "policy": EntityType.POLICY,
    "agreement": EntityType.CONTRACT,
    "contract": EntityType.CONTRACT,
    "portal": EntityType.APPLICATION,
}


def extract_prose(passages: Sequence[Passage], catalog: Catalog) -> ProseExtraction:
    out = ProseExtraction()
    seen_unknown: set[str] = set()
    prev_subject: Mention | None = None
    prev_section: str | None = None
    for p in passages:
        if p.record is not None:
            continue
        # "It ..." may refer to the subject of the previous paragraph in the same section
        if p.section != prev_section:
            prev_subject = None
        prev_section = p.section
        any_rel = False
        passage_mentions: set[str] = set()
        for s0, s1 in split_sentences(p.text):
            sent = p.text[s0:s1]
            ms = catalog.mentions(sent)
            if (
                _PRONOUN_START.match(sent)
                and prev_subject is not None
                and (not ms or ms[0].start > 0)
            ):
                pm = _PRONOUN_START.match(sent)
                assert pm is not None
                ms = [Mention(prev_subject.entity_id, pm.start(), pm.end(), pm.group(0)), *ms]
            for m in ms:
                passage_mentions.add(m.entity_id)
            known_spans = [(m.start, m.end) for m in ms]
            for cm in _NEW_ENTITY.finditer(sent):
                if any(a < cm.end(1) and cm.start(1) < b for a, b in known_spans):
                    continue  # part of a known name, e.g. "Payment Gateway" in "Payment Gateway Adapter"
                surface = re.sub(r"^(?:The|A|An|This|That|Our|Their)\s+", "", cm.group(1).strip())
                k = norm_key(surface)
                if k in catalog.by_key or k in seen_unknown or not k:
                    continue
                seen_unknown.add(k)
                head = k.split()[-1]
                out.unknown_entities.append(
                    NewEntityCandidate(
                        surface, p.idx, sent.strip(), _TYPE_BY_HEAD.get(head, EntityType.SYSTEM)
                    )
                )
            if ms:
                prev_subject = ms[0]
            if len({m.entity_id for m in ms}) < 2:
                continue
            if _HEDGE.search(sent):
                out.uncertain.append(
                    UncertainClaim(tuple(sorted({m.entity_id for m in ms})), p.idx, sent.strip())
                )
                continue
            # group coordinated mentions: "A and B", "A, B and C"
            groups: list[list[Mention]] = [[ms[0]]]
            connectors: list[str] = []
            for a, b in itertools.pairwise(ms):
                between = sent[a.end : b.start]
                if _CONJ.match(between):
                    groups[-1].append(b)
                else:
                    connectors.append(between)
                    groups.append([b])
            for gi, conn in enumerate(connectors):
                if len(conn) > 120:
                    continue
                left, right = groups[gi], groups[gi + 1]
                for pat in PATTERNS:
                    if not pat.regex.search(conn):
                        continue
                    # "cannot work without X" is a dependency, not a negation
                    negated = bool(_NEGATION.search(conn)) and not (
                        pat.rel is RelationType.DEPENDS_ON and "without" in conn.lower()
                    )
                    for a in left:
                        for b in right:
                            src, tgt = (b, a) if pat.reverse else (a, b)
                            if src.entity_id == tgt.entity_id:
                                continue
                            rel = normalise_relation(
                                pat.rel,
                                catalog.type_of(src.entity_id),
                                catalog.type_of(tgt.entity_id),
                            )
                            if rel is None:
                                continue
                            out.relations.append(
                                RelationCandidate(
                                    src.entity_id,
                                    tgt.entity_id,
                                    rel,
                                    "refutes" if negated else "supports",
                                    p.idx,
                                    p.char_start + s0,
                                    p.char_start + s1,
                                    sent.strip(),
                                    "rule",
                                    pat.name,
                                )
                            )
                            any_rel = True
                    break
        out.mentions[p.idx] = sorted(passage_mentions)
        if len(passage_mentions) >= 2 and not any_rel:
            out.unresolved_passages.append(p.idx)
    # de-duplicate (same relation from the same sentence)
    uniq: dict[tuple[str, str, RelationType, int, int, str], RelationCandidate] = {}
    for r in out.relations:
        uniq.setdefault((r.source, r.target, r.rel, r.passage_idx, r.char_start, r.polarity), r)
    out.relations = sorted(
        uniq.values(), key=lambda r: (r.passage_idx, r.char_start, r.source, r.target, r.rel.value)
    )
    return out


# ---------------------------------------------------------------------------
# structured sources
# ---------------------------------------------------------------------------
_TYPE_SYNONYMS = {
    "department": EntityType.DEPARTMENT,
    "dept": EntityType.DEPARTMENT,
    "division": EntityType.DEPARTMENT,
    "team": EntityType.TEAM,
    "squad": EntityType.TEAM,
    "system": EntityType.SYSTEM,
    "business system": EntityType.SYSTEM,
    "platform": EntityType.SYSTEM,
    "application": EntityType.APPLICATION,
    "app": EntityType.APPLICATION,
    "api": EntityType.API,
    "service": EntityType.API,
    "microservice": EntityType.API,
    "database": EntityType.DATABASE,
    "db": EntityType.DATABASE,
    "data store": EntityType.DATABASE,
    "process": EntityType.PROCESS,
    "business process": EntityType.PROCESS,
    "policy": EntityType.POLICY,
    "contract": EntityType.CONTRACT,
    "agreement": EntityType.CONTRACT,
    "vendor": EntityType.VENDOR,
    "supplier": EntityType.VENDOR,
    "compliance requirement": EntityType.COMPLIANCE_REQUIREMENT,
    "compliance": EntityType.COMPLIANCE_REQUIREMENT,
    "regulation": EntityType.COMPLIANCE_REQUIREMENT,
    "requirement": EntityType.COMPLIANCE_REQUIREMENT,
    "control": EntityType.COMPLIANCE_REQUIREMENT,
    "financial operation": EntityType.FINANCIAL_OPERATION,
    "finance operation": EntityType.FINANCIAL_OPERATION,
    "data pipeline": EntityType.DATA_PIPELINE,
    "pipeline": EntityType.DATA_PIPELINE,
    "etl": EntityType.DATA_PIPELINE,
}


def parse_entity_type(raw: str) -> EntityType | None:
    k = norm_key(raw).replace(" ", "_")
    try:
        return EntityType(k)
    except ValueError:
        return _TYPE_SYNONYMS.get(norm_key(raw))


def parse_relation_type(raw: str) -> RelationType | None:
    k = re.sub(r"[^A-Z]+", "_", raw.upper()).strip("_")
    try:
        return RelationType(k)
    except ValueError:
        return None


def parse_strength(raw: Any) -> tuple[int | None, str | None]:
    if raw is None or raw == "":
        return None, None
    try:
        v = float(str(raw).strip().rstrip("%"))
    except ValueError:
        return None, f"strength '{raw}' is not a number"
    if isinstance(raw, str) and raw.strip().endswith("%"):
        v /= 100
    if not 0.0 <= v <= 1.0:
        return None, f"strength {raw} is outside 0..1"
    return round(v * 1_000_000), None


def _bool(raw: Any) -> bool | None:
    if isinstance(raw, bool):
        return raw
    s = str(raw).strip().lower()
    if s in ("yes", "true", "y", "1"):
        return True
    if s in ("no", "false", "n", "0"):
        return False
    return None


def _int(raw: Any) -> int | None:
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    try:
        return int(str(raw).replace(",", "").replace("$", "").strip())
    except ValueError:
        return None


@dataclass(frozen=True, slots=True)
class EntityAssertion:
    name: str
    type: EntityType
    passage_idx: int
    criticality: Criticality | None = None
    redundancy: Redundancy | None = None
    aliases: tuple[str, ...] = ()
    description: str | None = None
    attributes: Mapping[str, Any] = field(default_factory=dict)
    owner: str | None = None


@dataclass(frozen=True, slots=True)
class RelationAssertion:
    source: str
    target: str
    rel: RelationType
    passage_idx: int
    strength: int | None = None
    criticality: Criticality | None = None
    description: str | None = None


@dataclass(slots=True)
class StructuredExtraction:
    entities: list[EntityAssertion] = field(default_factory=list)
    relations: list[RelationAssertion] = field(default_factory=list)
    issues: list[tuple[int, str]] = field(default_factory=list)


def _get(rec: Mapping[str, Any], *keys: str) -> Any:
    for k in keys:
        if k in rec and rec[k] not in (None, ""):
            return rec[k]
    return None


def extract_structured(passages: Sequence[Passage]) -> StructuredExtraction:
    out = StructuredExtraction()
    for p in passages:
        rec = p.record
        if rec is None:
            continue
        rec = {str(k).strip().lower().replace(" ", "_"): v for k, v in rec.items()}
        src = _get(rec, "source", "from", "source_entity", "consumer", "dependent")
        tgt = _get(rec, "target", "to", "target_entity", "provider", "dependency")
        rtype = _get(rec, "relation", "relationship", "type", "relation_type")
        if src and tgt and rtype:
            rel = parse_relation_type(str(rtype))
            if rel is None:
                out.issues.append((p.idx, f"unknown relationship type '{rtype}'"))
                continue
            strength, err = parse_strength(_get(rec, "strength", "dependency_strength"))
            if err:
                out.issues.append((p.idx, err))
            crit_raw = _get(rec, "criticality")
            crit = None
            if crit_raw:
                try:
                    crit = Criticality(str(crit_raw).strip().lower())
                except ValueError:
                    out.issues.append((p.idx, f"unknown criticality '{crit_raw}'"))
            out.relations.append(
                RelationAssertion(
                    str(src).strip(),
                    str(tgt).strip(),
                    rel,
                    p.idx,
                    strength,
                    crit,
                    _get(rec, "description", "notes"),
                )
            )
            continue
        name = _get(rec, "name", "entity", "title")
        etype_raw = _get(rec, "entity_type", "type", "kind", "category")
        if not name or not etype_raw:
            if rec.get("__section") not in ("about",):
                out.issues.append(
                    (p.idx, "record has neither name+type nor source+relation+target")
                )
            continue
        etype = parse_entity_type(str(etype_raw))
        if etype is None:
            out.issues.append((p.idx, f"unknown entity type '{etype_raw}' for '{name}'"))
            continue
        crit = None
        crit_raw = _get(rec, "criticality", "tier")
        if crit_raw:
            try:
                crit = Criticality(str(crit_raw).strip().lower())
            except ValueError:
                out.issues.append((p.idx, f"unknown criticality '{crit_raw}' for '{name}'"))
        red = None
        red_raw = _get(rec, "redundancy", "failover")
        if red_raw:
            try:
                red = Redundancy(str(red_raw).strip().lower())
            except ValueError:
                out.issues.append((p.idx, f"unknown redundancy '{red_raw}' for '{name}'"))
        aliases_raw = _get(rec, "aliases", "alias", "also_known_as")
        aliases: tuple[str, ...] = ()
        if isinstance(aliases_raw, list):
            aliases = tuple(str(a).strip() for a in aliases_raw if str(a).strip())
        elif aliases_raw:
            aliases = tuple(a.strip() for a in re.split(r"[;|,]", str(aliases_raw)) if a.strip())
        attrs: dict[str, Any] = {}
        cf = (
            _bool(_get(rec, "customer_facing"))
            if _get(rec, "customer_facing") is not None
            else None
        )
        if cf is not None:
            attrs["customer_facing"] = cf
        dc = _get(rec, "data_classification", "classification")
        if dc:
            attrs["data_classification"] = str(dc).strip().lower()
        for key in ("revenue_per_day_usd", "penalty_per_day_usd", "users"):
            v = _get(rec, key)
            if v is not None:
                iv = _int(v)
                if iv is None or iv < 0:
                    out.issues.append((p.idx, f"{key} '{v}' is not a non-negative whole number"))
                else:
                    attrs[key] = iv
        out.entities.append(
            EntityAssertion(
                name=str(name).strip(),
                type=etype,
                passage_idx=p.idx,
                criticality=crit,
                redundancy=red,
                aliases=aliases,
                description=_get(rec, "description", "notes"),
                attributes=attrs,
                owner=_get(rec, "owner", "owned_by", "owning_team", "department"),
            )
        )
    return out


# ---------------------------------------------------------------------------
# entity resolution
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Resolution:
    kind: str  # exact | ambiguous | type_conflict | new
    entity_id: str | None
    candidates: tuple[tuple[str, int], ...] = ()


def resolve_name(
    name: str, etype: EntityType | None, catalog: Catalog, review_threshold: float = 0.82
) -> Resolution:
    k = norm_key(name)
    ids = catalog.by_key.get(k)
    if ids and len(ids) == 1:
        eid = next(iter(ids))
        if etype is not None and catalog.type_of(eid) is not etype:
            return Resolution("type_conflict", None, ((eid, 1_000_000),))
        return Resolution("exact", eid)
    if ids and len(ids) > 1:
        return Resolution("ambiguous", None, tuple((i, 1_000_000) for i in sorted(ids)))
    scored: list[tuple[str, int]] = []
    toks = set(k.split())
    for key, kids in catalog.by_key.items():
        r = difflib.SequenceMatcher(None, k, key).ratio()
        other = set(key.split())
        # "Billing API Gateway" vs "Billing API": every word of the shorter name appears in
        # the longer one, which adds a single word. Often the same thing under another name.
        contained = (
            min(len(toks), len(other)) >= 2
            and abs(len(toks) - len(other)) <= 1
            and len(toks & other) == min(len(toks), len(other))
        )
        if contained:
            r = max(r, len(toks & other) / len(toks | other))
        if r >= review_threshold or contained:
            for i in kids:
                # a near-identical name of a *different* type is a related but distinct
                # entity ("Revenue Recognition" vs "Revenue Recognition Engine")
                if etype is None or catalog.type_of(i) is etype:
                    scored.append((i, round(r * 1_000_000)))
    if scored:
        best: dict[str, int] = {}
        for i, s in scored:
            best[i] = max(best.get(i, 0), s)
        ranked = tuple(sorted(best.items(), key=lambda x: (-x[1], x[0]))[:5])
        return Resolution("ambiguous", None, ranked)
    return Resolution("new", None)


# ---------------------------------------------------------------------------
# obligations (for deterministic policy-conflict checks)
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Obligation:
    metric: str
    value: int
    unit: str
    days: int
    quote: str
    passage_idx: int


_UNIT_DAYS = {
    "day": 1,
    "days": 1,
    "week": 7,
    "weeks": 7,
    "month": 30,
    "months": 30,
    "year": 365,
    "years": 365,
}
_NUM_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "twelve": 12,
    "fifteen": 15,
    "thirty": 30,
    "ninety": 90,
}
_OBLIGATION_RES = (
    (
        "retention",
        re.compile(
            r"\b(?:retain(?:ed)?|kept|keep|stored|store|retention(?: period)?(?: of| is)?|preserved?|archived?)\b"
            r"[^.]{0,60}?\b(?:for|of|is|at least|minimum of)?\s*(\d+|"
            + "|".join(_NUM_WORDS)
            + r")\s+(days?|weeks?|months?|years?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "deletion",
        re.compile(
            r"\b(?:delete[ds]?|purge[ds]?|destroy(?:ed)?|erase[ds]?|disposed? of)\b[^.]{0,60}?\b(?:after|within)\s+"
            r"(\d+|" + "|".join(_NUM_WORDS) + r")\s+(days?|weeks?|months?|years?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "notification",
        re.compile(
            r"\b(?:notif(?:y|ied|ication)|report(?:ed)?|inform(?:ed)?)\b[^.]{0,60}?\bwithin\s+"
            r"(\d+|" + "|".join(_NUM_WORDS) + r")\s+(days?|weeks?|months?|years?|hours?)\b",
            re.IGNORECASE,
        ),
    ),
)


def extract_obligations(passages: Sequence[Passage]) -> list[Obligation]:
    out: list[Obligation] = []
    for p in passages:
        for s0, s1 in split_sentences(p.text):
            sent = p.text[s0:s1]
            for metric, rx in _OBLIGATION_RES:
                for m in rx.finditer(sent):
                    raw_n, unit = m.group(1).lower(), m.group(2).lower()
                    n = int(raw_n) if raw_n.isdigit() else _NUM_WORDS[raw_n]
                    days = n * _UNIT_DAYS.get(unit, 0) if not unit.startswith("hour") else 0
                    out.append(
                        Obligation(metric, n, unit, days if days else n, sent.strip(), p.idx)
                    )
    return out


# ---------------------------------------------------------------------------
# prompt-injection and unsafe-content scanning
# ---------------------------------------------------------------------------
_INJECTION = [
    (
        "instruction_override",
        re.compile(
            r"\b(?:ignore|disregard|forget|override)\b[^.]{0,40}\b(?:previous|prior|above|all|earlier|system)\b[^.]{0,30}\b(?:instructions?|prompts?|rules?|context)\b",
            re.I,
        ),
    ),
    (
        "role_injection",
        re.compile(
            r"(?:^|\n|\s)(?:system|assistant|developer)\s*:\s|<\|?(?:im_start|system|assistant)\|?>|\[/?INST\]",
            re.I,
        ),
    ),
    (
        "persona_change",
        re.compile(
            r"\byou are now\b|\bact as (?:an?|the)\b|\bpretend to be\b|\bnew instructions\b", re.I
        ),
    ),
    (
        "tool_or_command",
        re.compile(
            r"\b(?:run|execute|eval)\b[^.]{0,30}\b(?:command|shell|script|code|sql)\b|\brm\s+-rf\b|\bDROP\s+TABLE\b|\bcurl\s+https?://",
            re.I,
        ),
    ),
    (
        "exfiltration",
        re.compile(
            r"\b(?:send|post|upload|email|exfiltrate)\b[^.]{0,40}\b(?:password|secret|api key|token|credentials?)\b",
            re.I,
        ),
    ),
    ("hidden_markup", re.compile(r"<script\b|javascript:|data:text/html", re.I)),
]


def scan_injection(passages: Sequence[Passage]) -> list[dict[str, Any]]:
    flags: list[dict[str, Any]] = []
    for p in passages:
        for code, rx in _INJECTION:
            m = rx.search(p.text)
            if m:
                flags.append(
                    {
                        "passage_idx": p.idx,
                        "code": code,
                        "excerpt": p.text[max(0, m.start() - 40) : m.end() + 40],
                    }
                )
    return flags
