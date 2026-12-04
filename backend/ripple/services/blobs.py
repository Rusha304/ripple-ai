"""Content-addressed storage for uploaded bytes (named by SHA-256, never by filename)."""

from __future__ import annotations

import os
import re
from pathlib import Path

_HEX = re.compile(r"^[0-9a-f]{64}$")


class BlobStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, sha: str) -> Path:
        if not _HEX.match(sha):
            raise ValueError("invalid blob id")
        return self.root / sha[:2] / sha

    def put(self, sha: str, data: bytes) -> None:
        p = self._path(sha)
        if p.exists():
            return
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, p)

    def get(self, sha: str) -> bytes:
        return self._path(sha).read_bytes()

    def exists(self, sha: str) -> bool:
        return self._path(sha).exists()
