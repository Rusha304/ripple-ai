"""Storage interfaces that services depend on.

The SQLite classes in this package implement them. A PostgreSQL (or graph
database) implementation only has to satisfy these protocols; no service,
engine or API code changes. Only the methods services use are listed.
"""

from __future__ import annotations

from typing import Any, Protocol

from ripple.graph.view import BaseGraph
from ripple.persistence.graph_store import ChangeSet, CommitResult


class GraphRepository(Protocol):
    def current_version(self) -> int: ...
    def load(self, as_of: int | None = None) -> BaseGraph: ...
    def commit(self, cs: ChangeSet) -> CommitResult: ...
    def versions(self, limit: int = 100) -> list[dict[str, Any]]: ...
    def entity_row(self, entity_id: str) -> dict[str, Any]: ...
    def relationship_row(self, rel_id: str) -> dict[str, Any]: ...
    def entity_history(self, entity_id: str) -> list[dict[str, Any]]: ...
    def relationship_history(self, rel_id: str) -> list[dict[str, Any]]: ...
    def evidence_for(
        self,
        *,
        relationship_id: str | None = None,
        entity_id: str | None = None,
        include_closed: bool = False,
    ) -> list[dict[str, Any]]: ...
    def aliases(self) -> dict[str, list[str]]: ...
    def resolve(self, entity_id: str) -> str: ...


class AuditSink(Protocol):
    def record(
        self,
        actor: str,
        action: str,
        object_type: str,
        object_id: str,
        details: dict[str, Any] | None = None,
    ) -> None: ...


class MetricsSink(Protocol):
    def record_many(self, rows: list[dict[str, Any]]) -> None: ...


class LLMCache(Protocol):
    def get(self, key: str) -> dict[str, Any] | None: ...
    def put(
        self,
        key: str,
        task: str,
        model: str,
        response: dict[str, Any],
        prompt_tokens: int | None,
        completion_tokens: int | None,
        duration_ms: int | None,
    ) -> None: ...
