"""Runtime settings from environment variables (prefix ``RIPPLE_``)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from ripple.config import REPO_ROOT


def _env(name: str, default: str) -> str:
    return os.environ.get(f"RIPPLE_{name}", default)


@dataclass(frozen=True, slots=True)
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(_env("DATA_DIR", str(REPO_ROOT / "var"))))
    db_path: str = ""
    ollama_url: str = field(default_factory=lambda: _env("OLLAMA_URL", "http://127.0.0.1:11434"))
    model: str = field(default_factory=lambda: _env("MODEL", "qwen2.5:7b"))
    ai_enabled: bool = field(
        default_factory=lambda: _env("AI_ENABLED", "1") not in ("0", "false", "no")
    )
    llm_timeout_s: float = field(default_factory=lambda: float(_env("LLM_TIMEOUT_S", "90")))
    llm_num_ctx: int = field(default_factory=lambda: int(_env("LLM_NUM_CTX", "4096")))
    llm_max_tokens: int = field(default_factory=lambda: int(_env("LLM_MAX_TOKENS", "900")))
    max_upload_bytes: int = field(
        default_factory=lambda: int(_env("MAX_UPLOAD_BYTES", str(10 * 1024 * 1024)))
    )
    session_hours: int = field(default_factory=lambda: int(_env("SESSION_HOURS", "12")))
    request_budget_s: float = field(default_factory=lambda: float(_env("REQUEST_BUDGET_S", "120")))
    max_llm_calls_per_request: int = field(default_factory=lambda: int(_env("MAX_LLM_CALLS", "4")))
    max_ai_extraction_passages: int = field(
        default_factory=lambda: int(_env("MAX_AI_PASSAGES", "12"))
    )
    seed_demo: bool = field(
        default_factory=lambda: _env("SEED_DEMO", "1") not in ("0", "false", "no")
    )
    cors_origins: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            o
            for o in _env("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",")
            if o
        )
    )

    def resolved_db_path(self) -> str:
        return self.db_path or str(self.data_dir / "ripple.db")

    @property
    def blob_dir(self) -> Path:
        return self.data_dir / "blobs"
