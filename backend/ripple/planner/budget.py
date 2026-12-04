"""Execution budgets: wall-clock deadline and a cap on model calls per request."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field


class BudgetExceeded(RuntimeError):
    pass


@dataclass
class Budget:
    seconds: float
    max_llm_calls: int
    started: float = field(default_factory=time.monotonic)
    llm_calls: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def remaining_s(self) -> float:
        return max(0.0, self.seconds - (time.monotonic() - self.started))

    def elapsed_ms(self) -> int:
        return round((time.monotonic() - self.started) * 1000)

    def take_llm_call(self, min_seconds: float = 5.0) -> None:
        """Reserve one model call, or raise if the budget cannot accommodate it."""
        with self._lock:
            if self.llm_calls >= self.max_llm_calls:
                raise BudgetExceeded(f"model-call budget of {self.max_llm_calls} reached")
            if self.remaining_s() < min_seconds:
                raise BudgetExceeded(f"less than {min_seconds:.0f}s of the time budget left")
            self.llm_calls += 1

    def release_llm_call(self) -> None:
        """Return a reserved call that was served from the cache."""
        with self._lock:
            self.llm_calls = max(0, self.llm_calls - 1)
