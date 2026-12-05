"""Render the SYNTHETIC Kestrel Ridge Retail spec into real documents.

Usage:  uv run python -m synthetic.build_demo

Writes:
- synthetic/demo/documents/**  CSV, JSON, PDF, DOCX, TXT and Markdown files
- synthetic/demo/manifest.json ingestion order and file hashes
- evaluation/dev/demo_relations.json  per-document ground truth (development set)

Output is deterministic: running it twice produces identical bytes (PDF and
DOCX metadata dates are pinned).
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from synthetic.enterprise import (
    COMPANY,
    DEPARTMENTS,
    GOVERNANCE,
    LATE_INVENTORY,
    PROCESSES,
    PROSE_DOCS,
    STRUCTURED_RELATIONS,
    SYNTHETIC_BANNER,
    SYSTEMS,
    TEAMS,
    VENDORS,
)

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "demo" / "documents"
DEV = ROOT.parent / "evaluation" / "dev"
# timezone-aware: fpdf2 stamps a naive date with the machine's local offset
FIXED_DATE = datetime(2026, 11, 30, 9, 0, 0, tzinfo=UTC)

_SYSTEM_FILES = {
    "inventory/billing-and-payments-systems.csv": {"Billing Platform Team", "Payments Engineering"},
    "inventory/finance-systems.csv": {
        "Financial Reporting Team",
        "Accounts Receivable",
        "Tax Team",
    },
    "inventory/commerce-systems.csv": {"Commerce Engineering", "Fulfilment Operations"},
    "inventory/platform-and-data-systems.csv": {"Infrastructure Team", "Data Platform Team"},
    "inventory/business-systems.csv": {
        "Revenue Operations",
        "Marketing Operations",
        "Support Operations",
        "People Systems Team",
    },
}


def _csv(rows: list[dict[str, Any]], cols: list[str]) -> bytes:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow({c: r.get(c, "") for c in cols})
    return buf.getvalue().encode()


def _json(obj: Any) -> bytes:
    return (json.dumps(obj, indent=2, ensure_ascii=False) + "\n").encode()


def _pdf(title: str, sections: list[tuple[str, list[str]]]) -> bytes:
    from fpdf import FPDF

    pdf = FPDF()
    pdf.set_creation_date(FIXED_DATE)
    pdf.set_title(title)
    pdf.set_author(f"{COMPANY} (synthetic)")
    pdf.set_creator("Ripple synthetic data builder")
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 15)
    pdf.multi_cell(0, 8, title, new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "I", 9)
    pdf.multi_cell(0, 5, SYNTHETIC_BANNER, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)
    for heading, paras in sections:
        pdf.set_font("Helvetica", "B", 12)
        pdf.multi_cell(0, 7, heading, new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", "", 11)
        for para in paras:
            pdf.multi_cell(0, 6, para, new_x="LMARGIN", new_y="NEXT")
            pdf.ln(2)
    return bytes(pdf.output())


def _docx(title: str, sections: list[tuple[str, list[str]]]) -> bytes:
    import docx

    d = docx.Document()
    d.core_properties.created = FIXED_DATE
    d.core_properties.modified = FIXED_DATE
    d.core_properties.author = f"{COMPANY} (synthetic)"
    d.core_properties.title = title
    d.add_heading(title, level=0)
    d.add_paragraph(SYNTHETIC_BANNER)
    for heading, paras in sections:
        d.add_heading(heading, level=1)
        for para in paras:
            d.add_paragraph(para)
    buf = io.BytesIO()
    d.save(buf)
    # normalise zip entry timestamps so the file is byte-for-byte reproducible
    src = zipfile.ZipFile(io.BytesIO(buf.getvalue()))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for info in sorted(src.infolist(), key=lambda i: i.filename):
            zi = zipfile.ZipInfo(info.filename, date_time=(2026, 11, 30, 9, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(zi, src.read(info.filename))
    return out.getvalue()


def _text(title: str, sections: list[tuple[str, list[str]]], markdown: bool) -> bytes:
    lines = [f"# {title}" if markdown else title, "", SYNTHETIC_BANNER, ""]
    for heading, paras in sections:
        lines += [f"## {heading}" if markdown else heading, ""]
        for para in paras:
            lines += [para, ""]
    return "\n".join(lines).encode()


def build() -> dict[str, Any]:
    files: dict[str, bytes] = {}
    truth: dict[str, dict[str, Any]] = {}

    # 1. departments and teams
    rows = [{"name": d, "type": "department", "record_source": "SYNTHETIC"} for d in DEPARTMENTS]
    rows += [
        {"name": t, "type": "team", "owner": d, "record_source": "SYNTHETIC"}
        for t, d in TEAMS.items()
    ]
    files["inventory/departments-and-teams.csv"] = _csv(
        rows, ["name", "type", "owner", "record_source"]
    )
    truth["inventory/departments-and-teams.csv"] = {
        "relations": [[t, "OWNED_BY", d] for t, d in TEAMS.items()]
    }

    # 2. systems
    cols = [
        "name",
        "type",
        "criticality",
        "redundancy",
        "owner",
        "aliases",
        "customer_facing",
        "data_classification",
        "record_source",
    ]
    for path, owners in _SYSTEM_FILES.items():
        rows = []
        rels = []
        for name, (t, crit, red, owner, aliases, attrs) in SYSTEMS.items():
            if owner not in owners:
                continue
            cf = attrs.get("customer_facing")
            rows.append(
                {
                    "name": name,
                    "type": t,
                    "criticality": crit or "",
                    "redundancy": red,
                    "owner": owner,
                    "aliases": ";".join(aliases),
                    "customer_facing": "" if cf is None else ("yes" if cf else "no"),
                    "data_classification": attrs.get("data_classification", ""),
                    "record_source": "SYNTHETIC",
                }
            )
            rels.append([name, "OWNED_BY", owner])
        files[path] = _csv(rows, cols)
        truth[path] = {"relations": rels}

    # 3. vendors
    rows = [
        {
            "name": v,
            "type": "vendor",
            "criticality": c,
            "redundancy": r,
            "owner": o,
            "record_source": "SYNTHETIC",
        }
        for v, (c, r, o) in VENDORS.items()
    ]
    files["vendors/vendor-register.csv"] = _csv(
        rows, ["name", "type", "criticality", "redundancy", "owner", "record_source"]
    )
    truth["vendors/vendor-register.csv"] = {
        "relations": [[v, "OWNED_BY", o] for v, (_c, _r, o) in VENDORS.items()]
    }

    # 4. processes
    rows = []
    for name, (t, crit, owner, attrs) in PROCESSES.items():
        rows.append(
            {
                "name": name,
                "type": t,
                "criticality": crit,
                "owner": owner,
                "customer_facing": "yes" if attrs.get("customer_facing") else "",
                "revenue_per_day_usd": attrs.get("revenue_per_day_usd", ""),
                "record_source": "SYNTHETIC",
            }
        )
    files["inventory/business-processes.csv"] = _csv(
        rows,
        [
            "name",
            "type",
            "criticality",
            "owner",
            "customer_facing",
            "revenue_per_day_usd",
            "record_source",
        ],
    )
    truth["inventory/business-processes.csv"] = {
        "relations": [[n, "OWNED_BY", o] for n, (_t, _c, o, _a) in PROCESSES.items()]
    }

    # 5. structured relationships, grouped by their documents
    by_doc: dict[str, list[tuple[str, str, str, float | None, str | None]]] = {}
    for s, r, t, strength, crit, doc in STRUCTURED_RELATIONS:
        by_doc.setdefault(doc, []).append((s, r, t, strength, crit))
    gov_entities = [
        {"name": n, "type": t, "owner": o, **dict(a.items())} for n, (t, o, a) in GOVERNANCE.items()
    ]
    for doc, rels in by_doc.items():
        records = [
            {
                "source": s,
                "relation": r,
                "target": t,
                **({"strength": st} if st is not None else {}),
                **({"criticality": c} if c else {}),
            }
            for s, r, t, st, c in rels
        ]
        if doc.endswith(".json"):
            payload: dict[str, Any] = {
                "_note": SYNTHETIC_BANNER,
                "title": f"{COMPANY} - {Path(doc).stem.replace('-', ' ')}",
            }
            if doc == "governance/governance-register.json":
                payload["entities"] = gov_entities
            payload["relationships"] = records
            files[doc] = _json(payload)
        else:
            files[doc] = _csv(
                [{**rec, "record_source": "SYNTHETIC"} for rec in records],
                ["source", "relation", "target", "strength", "criticality", "record_source"],
            )
        extra = (
            [[n, "OWNED_BY", o] for n, (_t, o, _a) in GOVERNANCE.items()]
            if doc.startswith("governance/")
            else []
        )
        truth[doc] = {"relations": [[s, r, t] for s, r, t, *_ in rels] + extra}

    # 6. prose documents
    for path, title, kind, sections in PROSE_DOCS:
        rendered = [(h, [s for s, _ in sents]) for h, sents in sections]
        if kind == "pdf":
            files[path] = _pdf(title, rendered)
        elif kind == "docx":
            files[path] = _docx(title, rendered)
        else:
            files[path] = _text(title, rendered, markdown=kind == "md")
        supports, negated, uncertain = [], [], []
        for _h, sents in sections:
            for sent, anns in sents:
                for a in anns:
                    if a[0] == "NOT":
                        negated.append([a[1], a[2], a[3], sent])
                    elif a[0] == "UNCERTAIN":
                        uncertain.append([a[1], a[2], sent])
                    else:
                        supports.append([a[0], a[1], a[2], sent])
        truth[path] = {
            "relations": [s[:3] for s in supports],
            "sentences": supports,
            "negated": negated,
            "uncertain": uncertain,
            "prose": True,
        }

    # 7. late additions with a near-duplicate entity name
    files["inventory/late-additions.csv"] = _csv(
        [
            {"name": n, "type": t, "criticality": c, "owner": o, "record_source": "SYNTHETIC"}
            for n, t, c, o in LATE_INVENTORY
        ],
        ["name", "type", "criticality", "owner", "record_source"],
    )
    truth["inventory/late-additions.csv"] = {"relations": [], "expect_review": ["ambiguous_entity"]}

    order = (
        ["inventory/departments-and-teams.csv"]
        + list(_SYSTEM_FILES)
        + [
            "vendors/vendor-register.csv",
            "inventory/business-processes.csv",
            "governance/governance-register.json",
        ]
        + sorted(d for d in by_doc if d != "governance/governance-register.json")
        + ["inventory/late-additions.csv"]
        + [p for p, *_ in PROSE_DOCS]
    )
    assert sorted(order) == sorted(files), set(files) ^ set(order)
    OUT.mkdir(parents=True, exist_ok=True)
    manifest = {"_note": SYNTHETIC_BANNER, "company": COMPANY, "order": [], "files": {}}
    for rel in order:
        p = OUT / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(files[rel])
        manifest["order"].append(rel)
        manifest["files"][rel] = hashlib.sha256(files[rel]).hexdigest()
    (ROOT / "demo" / "manifest.json").write_bytes(_json(manifest))
    DEV.mkdir(parents=True, exist_ok=True)
    (DEV / "demo_relations.json").write_bytes(
        _json(
            {
                "_note": "Development ground truth derived from the synthetic spec: what each document states. "
                "Used to tune and regression-test extraction. Not a held-out set.",
                "documents": truth,
            }
        )
    )
    return manifest


if __name__ == "__main__":
    m = build()
    n_rel = len(STRUCTURED_RELATIONS)
    print(
        f"wrote {len(m['order'])} documents; {n_rel} structured relationships; "
        f"{len(SYSTEMS)} systems, {len(PROCESSES)} processes, {len(DEPARTMENTS)} departments"
    )
