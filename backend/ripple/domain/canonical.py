"""Canonical serialisation used for result hashing and cache keys.

Rules: keys sorted, no insignificant whitespace, UTF-8, and floats rejected so
that nothing platform-dependent can reach a hash. Dataclasses, enums, tuples,
mappings and sets (sorted) are supported.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from collections.abc import Mapping
from enum import Enum
from typing import Any


class CanonicalError(TypeError):
    pass


def to_plain(obj: Any) -> Any:
    """Convert to JSON-compatible plain data with deterministic ordering."""
    if obj is None or isinstance(obj, bool | int | str):
        return obj
    if isinstance(obj, float):
        raise CanonicalError("floats are not allowed in canonical data; use micro-units")
    if isinstance(obj, Enum):
        return to_plain(obj.value)
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: to_plain(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
    if isinstance(obj, Mapping):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            key = k.value if isinstance(k, Enum) else k
            if not isinstance(key, str):
                raise CanonicalError(f"mapping keys must be strings, got {type(key).__name__}")
            out[key] = to_plain(v)
        return out
    if isinstance(obj, list | tuple):
        return [to_plain(v) for v in obj]
    if isinstance(obj, set | frozenset):
        items = [to_plain(v) for v in obj]
        return sorted(items, key=lambda x: json.dumps(x, sort_keys=True))
    if hasattr(obj, "model_dump"):
        return to_plain(obj.model_dump(mode="python"))
    raise CanonicalError(f"cannot canonicalise {type(obj).__name__}")


def canonical_bytes(obj: Any) -> bytes:
    return json.dumps(
        to_plain(obj), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def sha256_hex(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def canonical_hash(obj: Any) -> str:
    return sha256_hex(canonical_bytes(obj))
