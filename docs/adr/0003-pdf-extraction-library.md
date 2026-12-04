# ADR 0003: pypdf for PDF text extraction instead of PyMuPDF

**Status:** accepted

## Context

The brief suggests PyMuPDF "or another suitably licensed lightweight PDF extraction library". PyMuPDF is licensed under AGPL-3.0 (or a commercial licence). Shipping an AGPL dependency inside a product intended for enterprises imposes source-disclosure obligations on anyone who offers it over a network.

## Decision

Use **pypdf** (BSD-3-Clause, pure Python, no native dependencies) for text extraction.

The synthetic PDF documents in the demo data set are generated with **fpdf2**, which is a development-only dependency and is not imported by the application.

## Consequences

- Extraction quality on text-based PDFs is sufficient for policies, contracts and runbooks. Layout-heavy or scanned documents extract worse than with MuPDF, and there is no OCR.
- Extraction is slower than MuPDF. It runs once per document version and is not on a request path.

## When to revisit

If scanned documents or complex layouts become a real input, evaluate a commercial PyMuPDF licence or an OCR stage behind the same parser interface (`ripple.ingestion.parsers`).
