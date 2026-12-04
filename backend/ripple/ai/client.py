"""Ollama client with structured outputs, bounded retries and a circuit breaker.

Only two endpoints are used: ``/api/chat`` (schema-constrained via ``format``)
and the model metadata endpoints. The client never exposes tools, database
access or shell commands to the model; it only exchanges text and JSON.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass
from typing import Any

import httpx
from pydantic import BaseModel, ValidationError


class AIUnavailable(RuntimeError):
    """The model server cannot be reached, timed out, or the breaker is open."""


class AIOutputError(RuntimeError):
    """The model answered, but not with output matching the schema (after a retry)."""


@dataclass(frozen=True, slots=True)
class ChatResult:
    data: dict[str, Any]
    raw: str
    model: str
    prompt_tokens: int | None
    completion_tokens: int | None
    total_ms: int
    load_ms: int | None
    attempts: int


@dataclass(frozen=True, slots=True)
class ModelInfo:
    name: str
    digest: str
    capabilities: tuple[str, ...]
    parameter_size: str
    quantization: str


class CircuitBreaker:
    """Opens after ``threshold`` consecutive availability failures for ``cooldown_s``."""

    def __init__(self, threshold: int = 3, cooldown_s: float = 30.0) -> None:
        self.threshold = threshold
        self.cooldown_s = cooldown_s
        self.failures = 0
        self.opened_at: float | None = None
        self._lock = threading.Lock()

    def allow(self) -> bool:
        with self._lock:
            if self.opened_at is None:
                return True
            if time.monotonic() - self.opened_at >= self.cooldown_s:
                self.opened_at = None  # half-open: let one call through
                self.failures = self.threshold - 1
                return True
            return False

    def success(self) -> None:
        with self._lock:
            self.failures = 0
            self.opened_at = None

    def failure(self) -> None:
        with self._lock:
            self.failures += 1
            if self.failures >= self.threshold:
                self.opened_at = time.monotonic()

    @property
    def state(self) -> str:
        with self._lock:
            return (
                "open"
                if self.opened_at is not None
                else ("degraded" if self.failures else "closed")
            )


class OllamaClient:
    def __init__(
        self,
        base_url: str,
        *,
        timeout_s: float = 90.0,
        num_ctx: int = 4096,
        max_tokens: int = 900,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s
        self.num_ctx = num_ctx
        self.max_tokens = max_tokens
        self.breaker = CircuitBreaker()
        self._http = httpx.Client(
            base_url=self.base_url,
            transport=transport,
            timeout=httpx.Timeout(timeout_s, connect=3.0),
        )
        self._info: dict[str, ModelInfo] = {}
        self.last_error: str | None = None

    def close(self) -> None:
        self._http.close()

    # ------------------------------------------------------------------ meta
    def version(self) -> str | None:
        try:
            r = self._http.get("/api/version", timeout=2.0)
            r.raise_for_status()
            return str(r.json().get("version"))
        except (httpx.HTTPError, ValueError) as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            return None

    def model_info(self, model: str) -> ModelInfo:
        if model in self._info:
            return self._info[model]
        try:
            tags = self._http.get("/api/tags", timeout=5.0).json().get("models", [])
            show = self._http.post("/api/show", json={"model": model}, timeout=10.0)
            show.raise_for_status()
            sj = show.json()
        except (httpx.HTTPError, ValueError) as exc:
            self.breaker.failure()
            self.last_error = f"{type(exc).__name__}: {exc}"
            raise AIUnavailable(f"cannot reach the model server: {exc}") from exc
        digest = next(
            (
                t.get("digest", "")
                for t in tags
                if t.get("name") == model or t.get("model") == model
            ),
            "",
        )
        if not digest:
            raise AIUnavailable(f"model {model} is not installed on the model server")
        details = sj.get("details", {})
        info = ModelInfo(
            model,
            digest,
            tuple(sj.get("capabilities", [])),
            str(details.get("parameter_size", "")),
            str(details.get("quantization_level", "")),
        )
        self._info[model] = info
        return info

    # ------------------------------------------------------------------ chat
    def chat_structured(
        self,
        model: str,
        system: str,
        user: str,
        schema: type[BaseModel],
        *,
        timeout_s: float | None = None,
        seed: int = 7,
    ) -> ChatResult:
        """One schema-constrained chat call, with one corrective retry on invalid output."""
        if not self.breaker.allow():
            raise AIUnavailable("the model server failed repeatedly; retrying later (circuit open)")
        info = self.model_info(model)
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
            "format": schema.model_json_schema(),
            "keep_alive": "10m",
            "options": {
                "temperature": 0,
                "seed": seed,
                "num_ctx": self.num_ctx,
                "num_predict": self.max_tokens,
            },
        }
        if "thinking" in info.capabilities:
            body["think"] = False
        t0 = time.perf_counter()
        prompt_tokens = completion_tokens = 0
        load_ms: int | None = None
        last_raw = ""
        for attempt in (1, 2):
            try:
                r = self._http.post("/api/chat", json=body, timeout=timeout_s or self.timeout_s)
                r.raise_for_status()
                payload = r.json()
            except httpx.TimeoutException as exc:
                self.breaker.failure()
                self.last_error = "timeout"
                raise AIUnavailable(
                    f"model call timed out after {timeout_s or self.timeout_s:.0f}s"
                ) from exc
            except (httpx.HTTPError, ValueError) as exc:
                self.breaker.failure()
                self.last_error = f"{type(exc).__name__}: {exc}"
                raise AIUnavailable(f"model call failed: {exc}") from exc
            self.breaker.success()
            prompt_tokens += int(payload.get("prompt_eval_count") or 0)
            completion_tokens += int(payload.get("eval_count") or 0)
            if load_ms is None and payload.get("load_duration"):
                load_ms = int(payload["load_duration"] / 1e6)
            last_raw = str(payload.get("message", {}).get("content", ""))
            try:
                data = json.loads(last_raw)
                schema.model_validate(data)
            except (json.JSONDecodeError, ValidationError) as exc:
                if attempt == 2:
                    raise AIOutputError(
                        f"output did not match the schema after a retry: {exc}"
                    ) from exc
                # corrective retry: show the model its own invalid output and the error
                body["messages"] = [
                    *messages,
                    {"role": "assistant", "content": last_raw[:4000]},
                    {
                        "role": "user",
                        "content": "That output was not valid for the required JSON "
                        f"schema ({str(exc)[:300]}). Reply again with only valid JSON.",
                    },
                ]
                continue
            return ChatResult(
                data,
                last_raw,
                model,
                prompt_tokens,
                completion_tokens,
                round((time.perf_counter() - t0) * 1000),
                load_ms,
                attempt,
            )
        raise AIOutputError("unreachable")  # pragma: no cover
