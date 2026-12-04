"""Lightweight authentication and role-based authorisation.

Passwords are hashed with scrypt (stdlib). Session tokens are random 256-bit
values; only their SHA-256 is stored, so a database leak does not leak live
sessions. Authorisation is enforced by the API layer on every request using
the permission table below; the frontend only mirrors it for display.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

from ripple.persistence.graph_store import StoreError
from ripple.services.container import Services


class Role(StrEnum):
    ADMIN = "admin"
    ANALYST = "analyst"
    REVIEWER = "reviewer"


class Permission(StrEnum):
    READ = "read"
    GRAPH_WRITE = "graph.write"
    DOCS_UPLOAD = "docs.upload"
    CURATE = "curate"  # resolve ingestion review items
    ASSESS = "assess"
    SIMULATE = "simulate"
    APPROVE = "approve"
    AUDIT = "audit.read"
    ADMIN = "admin"


ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.ADMIN: frozenset(Permission),
    Role.ANALYST: frozenset(
        {
            Permission.READ,
            Permission.GRAPH_WRITE,
            Permission.DOCS_UPLOAD,
            Permission.CURATE,
            Permission.ASSESS,
            Permission.SIMULATE,
        }
    ),
    Role.REVIEWER: frozenset(
        {Permission.READ, Permission.APPROVE, Permission.AUDIT, Permission.CURATE}
    ),
}


class AuthError(StoreError):
    status_code = 401


class ForbiddenError(StoreError):
    status_code = 403


_N, _R, _P = 2**14, 8, 1


def hash_password(password: str) -> str:
    if len(password) < 8:
        raise ValueError("passwords must be at least 8 characters")
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return (
        f"scrypt${_N}${_R}${_P}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"
    )


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt_b64, dk_b64 = stored.split("$")
    except ValueError:
        return False
    if algo != "scrypt":
        return False
    dk = hashlib.scrypt(
        password.encode(), salt=base64.b64decode(salt_b64), n=int(n), r=int(r), p=int(p), dklen=32
    )
    return hmac.compare_digest(dk, base64.b64decode(dk_b64))


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class AuthService:
    def __init__(self, svc: Services) -> None:
        self.svc = svc

    def create_user(self, username: str, display_name: str, role: Role, password: str) -> int:
        if self.svc.users.by_username(username) is not None:
            raise StoreError(f"user {username} already exists")
        uid = self.svc.users.create(username, display_name, role.value, hash_password(password))
        self.svc.audit.record("system", "user.created", "user", username, {"role": role.value})
        return uid

    def login(self, username: str, password: str) -> tuple[str, dict[str, Any]]:
        user = self.svc.users.by_username(username)
        # verify against a dummy hash for unknown users so timing does not reveal which names exist
        stored = user["password_hash"] if user else _DUMMY
        ok = verify_password(password, stored)
        if user is None or not ok or not user["active"]:
            self.svc.audit.record(username[:64], "auth.failed", "user", username[:64], {})
            raise AuthError("invalid username or password")
        token = secrets.token_urlsafe(32)
        expires = datetime.now(UTC) + timedelta(hours=self.svc.settings.session_hours)
        self.svc.users.create_session(_token_hash(token), user["id"], expires.isoformat())
        self.svc.audit.record(username, "auth.login", "user", username, {})
        return token, self.public(user)

    def logout(self, token: str) -> None:
        self.svc.users.revoke_session(_token_hash(token))

    def authenticate(self, token: str | None) -> dict[str, Any]:
        if not token:
            raise AuthError("authentication required")
        sess = self.svc.users.session(_token_hash(token))
        if sess is None or sess["revoked"]:
            raise AuthError("session is not valid")
        if datetime.fromisoformat(sess["expires_at"]) < datetime.now(UTC):
            raise AuthError("session expired")
        user = self.svc.users.by_id(sess["user_id"])
        if user is None or not user["active"]:
            raise AuthError("user is not active")
        return self.public(user)

    @staticmethod
    def public(user: dict[str, Any]) -> dict[str, Any]:
        role = Role(user["role"])
        return {
            "id": user["id"],
            "username": user["username"],
            "display_name": user["display_name"],
            "role": role.value,
            "permissions": sorted(p.value for p in ROLE_PERMISSIONS[role]),
        }


def require(user: dict[str, Any], perm: Permission) -> None:
    if perm.value not in user["permissions"]:
        raise ForbiddenError(f"your role ({user['role']}) does not allow '{perm.value}'")


_DUMMY = hash_password("not-a-real-password-0000")
