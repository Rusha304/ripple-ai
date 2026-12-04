"""Measured telemetry: latency, AI usage, cache use, ingestion counts.

Samples are buffered in memory and flushed to the metrics table in batches by
a background thread, so request handlers never wait on a metrics write.
Everything the analytics page shows comes from these recorded samples or from
benchmark result files; nothing is estimated or hardcoded.
"""

from __future__ import annotations

import contextlib
import resource
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from ripple.persistence.repositories import MetricsRepository


class Recorder:
    def __init__(self, repo: MetricsRepository | None, flush_every_s: float = 2.0) -> None:
        self.repo = repo
        self._buf: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._flush_every = flush_every_s

    def start(self) -> None:
        if self.repo is None or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="metrics-flush", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self.flush()

    def _loop(self) -> None:
        while not self._stop.wait(self._flush_every):
            with contextlib.suppress(Exception):  # metrics must never break the app
                self.flush()

    def record(
        self,
        kind: str,
        name: str,
        *,
        duration_ms: float | None = None,
        value: int | None = None,
        **tags: Any,
    ) -> None:
        row = {
            "kind": kind,
            "name": name,
            "duration_ms": None if duration_ms is None else round(duration_ms),
            "value": value,
            "tags": tags,
        }
        with self._lock:
            self._buf.append(row)

    def flush(self) -> None:
        with self._lock:
            rows, self._buf = self._buf, []
        if rows and self.repo is not None:
            self.repo.record_many(rows)

    @contextmanager
    def timed(self, kind: str, name: str, **tags: Any) -> Iterator[dict[str, Any]]:
        extra: dict[str, Any] = {}
        t0 = time.perf_counter()
        try:
            yield extra
        finally:
            self.record(
                kind, name, duration_ms=(time.perf_counter() - t0) * 1000, **{**tags, **extra}
            )


def peak_rss_mb() -> float:
    """Peak resident set size of this process in MB (macOS reports bytes, Linux KiB)."""
    r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return r / (1024 * 1024) if sys.platform == "darwin" else r / 1024
