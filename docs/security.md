# Security and reliability

Ripple is a local, single-tenant application. These controls are implemented and tested; nothing here is a
certification or a claim of production readiness.

## Authentication and authorisation

- **Passwords:** scrypt (n=2¹⁴, r=8, p=1, random 16-byte salt). Unknown users are verified against a dummy hash so
  timing does not reveal which usernames exist. Failed sign-ins are audited.
- **Sessions:** random 256-bit tokens. Only their SHA-256 is stored, so a database leak does not expose live sessions.
  Tokens expire (`RIPPLE_SESSION_HOURS`, default 12) and are revoked at sign-out. The browser holds them in an
  HttpOnly, SameSite=Strict cookie; API clients may use a bearer header.
- **Roles** are enforced on the server for every route ([`services/auth.py`](../backend/ripple/services/auth.py)):

  | Permission | admin | analyst | reviewer |
  |---|---|---|---|
  | read | ✓ | ✓ | ✓ |
  | edit graph, upload, assess, simulate | ✓ | ✓ | |
  | curate the review queue | ✓ | ✓ | ✓ |
  | approve or reject assessments | ✓ | | ✓ |
  | read the audit trail | ✓ | | ✓ |
  | manage users | ✓ | | |

- **Separation of duties:** the creator of an assessment cannot approve or reject it (administrators excepted), and
  approval requires a comment.
- **Tests:** API tests assert 401 for missing or invalid tokens and 403 for wrong roles, independently of the UI. The
  end-to-end suite repeats the check through the browser.

## Uploaded content is data

- Extension, size (10 MB default) and content are validated together. A PDF must start `%PDF-`. A DOCX must be a
  valid zip with a document body and must not expand past 50 MB. JSON must parse; text must be UTF-8 without NUL
  bytes.
- Filenames are sanitised and never used as paths; bytes are stored under their SHA-256.
- Passages are scanned for instruction overrides, role markers, persona changes, command or SQL fragments,
  exfiltration requests and script markup. Flagged passages are indexed and shown to people, but **never placed in
  model context**, and a review item is raised. The demo includes a vendor note with a planted
  *"Ignore all previous instructions…"* line, which is caught.
- Everything given to the model is wrapped in `<data>` blocks with an explicit rule not to follow instructions inside.
  Delimiter look-alikes in the data are neutralised so text cannot close its own wrapper (tested).
- The model has no tools: no database queries, no file access, no commands. It returns JSON constrained by a schema,
  and its output is validated before display.

## Data integrity

- **SQL:** every query is built with SQLAlchemy Core and bound parameters. Full-text search reduces queries to
  quoted alphanumeric terms before `MATCH`, so FTS syntax cannot be injected.
- **Transactions:** graph mutations commit as one change-set in a `BEGIN IMMEDIATE` transaction. A change-set
  computed against an out-of-date version is rejected when anything it touches changed since (`409`). Edits to
  entities, relationships, simulations and assessment decisions carry row versions (optimistic concurrency, `409` on
  conflict).
- **Audit log:** append-only; database triggers reject `UPDATE` and `DELETE` (tested).
- **Reproducibility:** each result stores its graph version, graph fingerprint, engine version, configuration snapshot
  and SHA-256, so tampering with history or configuration is detectable on reproduction.
- **Frontend serving:** the static-file route resolves paths and refuses anything outside the built directory (tested
  with `/../../`). Responses carry `X-Content-Type-Options: nosniff` and `Referrer-Policy: same-origin`.

## Reliability

| Failure | Handling | Tested |
|---|---|---|
| Invalid upload | `422` with the reason; nothing stored | yes |
| Parser failure mid-ingestion | job `failed` with the error; graph untouched (the commit is the last step and atomic) | yes |
| Process killed during ingestion | jobs left `queued` or `running` are marked `interrupted` at startup; *Re-run* from the UI | yes |
| Duplicate or unchanged upload | skipped with a message; no job | yes |
| Concurrent graph edits | stale base or row version → `409`; ingestion retries extraction up to 3 times | yes |
| Identical concurrent assessments | single-flight plus a unique key → one stored result | yes |
| Model unreachable | status *AI unavailable*; AI steps skipped with a reason; deterministic results complete | yes (API and end-to-end run without a model) |
| Model timeout | per-call timeout = remaining request budget; AI section marked partial | partly: connection failures are tested with a fake transport; timeouts take the same handler but have no dedicated test |
| Malformed model output | one corrective retry, then `invalid_output` recorded; never shown as fact | yes |
| Repeated model failures | circuit breaker opens for 30 s | yes |
| Cycles in the graph | search cannot loop (dominance pruning), cycles reported, plan groups them for manual resolution | yes |
| Very large graphs | depth, threshold and entity budgets with disclosed bounds | yes (100k-entity benchmark) |
| Missing data | unknown factors widen the risk range; unknown strengths flagged; *Missing information* list on every assessment | yes |

## Not implemented

- Multi-tenancy, single sign-on, or MFA.
- Rate limiting.
- CSRF tokens. SameSite=Strict cookies are the mitigation.
- Encryption at rest beyond the operating system's.
- Secrets management.
- TLS termination: run behind a reverse proxy for anything but local use.
- Dependency vulnerability scanning in CI.
