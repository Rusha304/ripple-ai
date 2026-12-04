"""First-run bootstrap: demo users and the SYNTHETIC demo enterprise.

The demo enterprise is loaded by ingesting its documents through the normal
pipeline, so every relationship in the demo graph has real provenance.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
from pathlib import Path
from typing import Any

from ripple.config import REPO_ROOT
from ripple.services.auth import AuthService, Role
from ripple.services.container import Services
from ripple.services.ingestion import IngestionService

DEMO_DIR = REPO_ROOT / "synthetic" / "demo"
DEMO_USERS = [
    ("admin", "Avery Admin", Role.ADMIN),
    ("analyst", "Jordan Analyst", Role.ANALYST),
    ("reviewer", "Riley Reviewer", Role.REVIEWER),
]


def ensure_demo_users(svc: Services) -> dict[str, str] | None:
    """Create demo accounts on an empty database. Returns credentials if created."""
    if svc.users.count() > 0:
        return None
    password = os.environ.get("RIPPLE_DEMO_PASSWORD") or secrets.token_urlsafe(12)
    auth = AuthService(svc)
    for username, name, role in DEMO_USERS:
        auth.create_user(username, name, role, password)
    creds = {u: password for u, _n, _r in DEMO_USERS}
    path = svc.settings.data_dir / "demo-credentials.txt"
    path.write_text(
        "Local demo accounts (generated on first start; stored only on this machine)\n"
        + "\n".join(f"{u} / {password}  ({r.value})" for u, _n, r in DEMO_USERS)
        + "\n"
    )
    with contextlib.suppress(OSError):
        path.chmod(0o600)
    return creds


def demo_files(demo_dir: Path = DEMO_DIR) -> list[tuple[str, Path]]:
    manifest = json.loads((demo_dir / "manifest.json").read_text())
    return [(Path(rel).name, demo_dir / "documents" / rel) for rel in manifest["order"]]


def seed_demo(
    svc: Services, ingestion: IngestionService, actor: str = "system:seed"
) -> dict[str, Any]:
    if svc.graph.current_version() > 0:
        return {"seeded": False, "reason": "graph is not empty"}
    results: dict[str, int] = {}
    for filename, path in demo_files():
        out = ingestion.submit(filename, path.read_bytes(), actor, synthetic=True, wait=True)
        results[out.status] = results.get(out.status, 0) + 1
    svc.audit.record(actor, "demo.seeded", "graph", str(svc.graph.current_version()), results)
    return {"seeded": True, **results, "graph_version": svc.graph.current_version()}
