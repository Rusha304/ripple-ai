"""Text extraction and normalisation for every supported format.

Each parser produces *blocks* (paragraphs, table rows, records) with character
offsets into one normalised text, so every finding can cite an exact span.
Structured formats also yield their records for the structured mappers.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from ripple.ingestion.files import DocKind

MAX_PASSAGE = 700


@dataclass(frozen=True, slots=True)
class Block:
    section: str
    text: str
    kind: str = "paragraph"  # paragraph | heading | row | record
    record: dict[str, Any] | None = None


@dataclass(slots=True)
class ParsedDocument:
    title: str
    text: str = ""
    blocks: list[Block] = field(default_factory=list)
    spans: list[tuple[int, int]] = field(default_factory=list)
    table: str | None = None  # "csv" | "json" for structured sources


@dataclass(frozen=True, slots=True)
class Passage:
    idx: int
    char_start: int
    char_end: int
    section: str
    text: str
    sha256: str
    record: dict[str, Any] | None = None


_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def normalise(s: str) -> str:
    s = unicodedata.normalize("NFKC", s)
    s = _CTRL.sub("", s)
    s = s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    s = re.sub(r"[ \t ]+", " ", s)
    return s.strip()


def _assemble(title: str, blocks: list[Block], table: str | None = None) -> ParsedDocument:
    doc = ParsedDocument(title=title, table=table)
    parts: list[str] = []
    pos = 0
    for b in blocks:
        t = normalise(b.text)
        if not t:
            continue
        nb = Block(b.section, t, b.kind, b.record)
        doc.blocks.append(nb)
        doc.spans.append((pos, pos + len(t)))
        parts.append(t)
        pos += len(t) + 2
    doc.text = "\n\n".join(parts)
    return doc


_HEADING = re.compile(r"^(\d+(\.\d+)*[.)]?\s+)?[A-Z][^.!?:]{0,80}$")


def _looks_like_heading(line: str) -> bool:
    line = line.strip()
    return (
        bool(line)
        and len(line) <= 90
        and not line.endswith((".", ",", ";"))
        and bool(_HEADING.match(line))
        and len(line.split()) <= 10
    )


def parse_text(raw: str, title: str) -> ParsedDocument:
    raw = raw.replace("\r\n", "\n").replace("\r", "\n")
    paras = [p for p in re.split(r"\n\s*\n", raw) if p.strip()]
    blocks: list[Block] = []
    section = ""
    for p in paras:
        lines = [ln.strip() for ln in p.split("\n") if ln.strip()]
        if len(lines) == 1 and lines[0].startswith("#"):
            section = normalise(lines[0].lstrip("#").strip())
            blocks.append(Block(section, section, "heading"))
            continue
        if len(lines) == 1 and _looks_like_heading(lines[0]):
            section = normalise(lines[0])
            blocks.append(Block(section, lines[0], "heading"))
            continue
        if all(ln.startswith(("-", "*", "•")) for ln in lines):
            for ln in lines:
                blocks.append(Block(section, ln.lstrip("-*• ").strip()))
        else:
            blocks.append(Block(section, " ".join(lines)))
    return _assemble(title, blocks)


def parse_csv(raw: str, title: str) -> ParsedDocument:
    reader = csv.DictReader(io.StringIO(raw))
    blocks: list[Block] = []
    for row in reader:
        rec = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items() if k}
        if not any(rec.values()):
            continue
        rendered = "; ".join(f"{k}: {v}" for k, v in rec.items() if v)
        blocks.append(Block("rows", rendered, "row", rec))
    return _assemble(title, blocks, table="csv")


def _flatten_records(data: Any) -> list[tuple[str, dict[str, Any]]]:
    out: list[tuple[str, dict[str, Any]]] = []
    if isinstance(data, list):
        out.extend(("records", r) for r in data if isinstance(r, dict))
    elif isinstance(data, dict):
        for key in sorted(data):
            val = data[key]
            if isinstance(val, list) and all(isinstance(x, dict) for x in val):
                out.extend((key, r) for r in val)
    return out


def parse_json(raw: str, title: str) -> ParsedDocument:
    data = json.loads(raw)
    blocks: list[Block] = []
    if isinstance(data, dict):
        for k in ("title", "description", "note", "notes", "_note"):
            v = data.get(k)
            if isinstance(v, str) and v.strip():
                blocks.append(Block("about", v))
    for section, rec in _flatten_records(data):
        rendered = "; ".join(
            f"{k}: {json.dumps(v) if not isinstance(v, str) else v}" for k, v in rec.items()
        )
        blocks.append(Block(section, rendered, "record", {"__section": section, **rec}))
    return _assemble(title, blocks, table="json")


def parse_pdf(data: bytes, title: str) -> ParsedDocument:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    pages = [page.extract_text() or "" for page in reader.pages]
    raw = "\n\n".join(pages)
    # PDF extraction breaks lines inside paragraphs. A line that continues an unfinished
    # sentence is joined to it; a short title-like line at a sentence boundary is a heading.
    out: list[str] = []
    for line in raw.replace("\r", "").split("\n"):
        ln = line.strip()
        if not ln:
            out.append("")
            continue
        prev = out[-1] if out else ""
        continues = bool(prev) and not re.search(r"[.:;!?]$", prev)
        if continues and not _looks_like_heading(prev):
            out[-1] = prev[:-1] + ln if prev.endswith("-") and ln[:1].islower() else f"{prev} {ln}"
        elif _looks_like_heading(ln) and len(ln.split()) <= 6:
            out += ["", ln, ""]
        else:
            out.append(ln)
    return parse_text("\n".join(out), title)


def parse_docx(data: bytes, title: str) -> ParsedDocument:
    import docx

    d = docx.Document(io.BytesIO(data))
    blocks: list[Block] = []
    section = ""
    for p in d.paragraphs:
        t = p.text.strip()
        if not t:
            continue
        style = (p.style.name if p.style is not None else "") or ""
        if style.lower().startswith(("heading", "title")):
            section = normalise(t)
            blocks.append(Block(section, t, "heading"))
        else:
            blocks.append(Block(section, t))
    for table in d.tables:
        rows = [[c.text.strip() for c in r.cells] for r in table.rows]
        if len(rows) < 2:
            continue
        header = [h.lower() for h in rows[0]]
        for r in rows[1:]:
            rec = {h: v for h, v in zip(header, r, strict=False) if h}
            blocks.append(
                Block("table", "; ".join(f"{k}: {v}" for k, v in rec.items() if v), "row", rec)
            )
    return _assemble(title, blocks)


def parse(kind: DocKind, data: bytes, title: str) -> ParsedDocument:
    if kind is DocKind.PDF:
        return parse_pdf(data, title)
    if kind is DocKind.DOCX:
        return parse_docx(data, title)
    raw = data.decode("utf-8-sig")
    if kind is DocKind.CSV:
        return parse_csv(raw, title)
    if kind is DocKind.JSON:
        return parse_json(raw, title)
    return parse_text(raw, title)


_SENT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])")


def split_sentences(text: str) -> list[tuple[int, int]]:
    """Sentence spans within ``text`` (simple, deterministic)."""
    spans: list[tuple[int, int]] = []
    start = 0
    for m in _SENT.finditer(text):
        spans.append((start, m.start()))
        start = m.end()
    spans.append((start, len(text)))
    return [(a, b) for a, b in spans if text[a:b].strip()]


def to_passages(doc: ParsedDocument) -> list[Passage]:
    """One passage per block; long blocks are split at sentence boundaries."""
    out: list[Passage] = []
    for block, (start, _end) in zip(doc.blocks, doc.spans, strict=True):
        if block.kind == "heading":
            continue
        pieces: list[tuple[int, int]] = []
        if len(block.text) <= MAX_PASSAGE:
            pieces = [(0, len(block.text))]
        else:
            cur_s, cur_e = 0, 0
            for a, b in split_sentences(block.text):
                if b - cur_s > MAX_PASSAGE and cur_e > cur_s:
                    pieces.append((cur_s, cur_e))
                    cur_s = a
                cur_e = b
            pieces.append((cur_s, cur_e))
        for a, b in pieces:
            t = block.text[a:b].strip()
            lead = len(block.text[a:b]) - len(block.text[a:b].lstrip())
            s0 = start + a + lead
            out.append(
                Passage(
                    idx=len(out),
                    char_start=s0,
                    char_end=s0 + len(t),
                    section=block.section,
                    text=t,
                    sha256=hashlib.sha256(t.encode()).hexdigest(),
                    record=block.record,
                )
            )
    return out
