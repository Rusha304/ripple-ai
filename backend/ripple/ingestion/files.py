"""Upload validation: size limits, content sniffing and safe names.

The declared extension must agree with the bytes. Nothing derived from a
filename is ever used as a filesystem path; stored blobs are named by their
SHA-256.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import unicodedata
import zipfile
from dataclasses import dataclass
from enum import StrEnum


class DocKind(StrEnum):
    PDF = "pdf"
    DOCX = "docx"
    CSV = "csv"
    JSON = "json"
    TEXT = "text"


MEDIA_TYPES = {
    DocKind.PDF: "application/pdf",
    DocKind.DOCX: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    DocKind.CSV: "text/csv",
    DocKind.JSON: "application/json",
    DocKind.TEXT: "text/plain",
}

_EXT = {
    ".pdf": DocKind.PDF,
    ".docx": DocKind.DOCX,
    ".csv": DocKind.CSV,
    ".json": DocKind.JSON,
    ".txt": DocKind.TEXT,
    ".md": DocKind.TEXT,
}

MAX_BYTES = 10 * 1024 * 1024
MAX_DOCX_UNCOMPRESSED = 50 * 1024 * 1024


class UploadRejected(ValueError):
    status_code = 422


@dataclass(frozen=True, slots=True)
class ValidatedUpload:
    filename: str
    kind: DocKind
    media_type: str
    sha256: str
    size: int


def safe_filename(name: str) -> str:
    base = re.split(r"[\\/]", name or "")[-1]
    base = unicodedata.normalize("NFKC", base)
    base = re.sub(r"[^A-Za-z0-9._ -]", "_", base).strip(" .")
    if not base:
        raise UploadRejected("file name is empty after sanitising")
    return base[:120]


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _decodes_as_text(data: bytes) -> bool:
    if b"\x00" in data:
        return False
    try:
        data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return False
    return True


def validate_upload(filename: str, data: bytes, max_bytes: int = MAX_BYTES) -> ValidatedUpload:
    name = safe_filename(filename)
    ext = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
    kind = _EXT.get(ext)
    if kind is None:
        raise UploadRejected(
            f"unsupported file type '{ext or '(none)'}'; allowed: {', '.join(sorted(_EXT))}"
        )
    size = len(data)
    if size == 0:
        raise UploadRejected("file is empty")
    if size > max_bytes:
        raise UploadRejected(f"file is {size:,} bytes; the limit is {max_bytes:,}")
    if kind is DocKind.PDF:
        if not data.startswith(b"%PDF-"):
            raise UploadRejected("file does not look like a PDF")
    elif kind is DocKind.DOCX:
        if not data.startswith(b"PK\x03\x04"):
            raise UploadRejected("file does not look like a DOCX document")
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                info = zf.getinfo("word/document.xml")
                total = sum(i.file_size for i in zf.infolist())
                if total > MAX_DOCX_UNCOMPRESSED or info.file_size > MAX_DOCX_UNCOMPRESSED:
                    raise UploadRejected("DOCX expands beyond the safe size limit")
        except KeyError as exc:
            raise UploadRejected("DOCX has no document body") from exc
        except zipfile.BadZipFile as exc:
            raise UploadRejected("DOCX archive is corrupt") from exc
    else:
        if not _decodes_as_text(data):
            raise UploadRejected("text file is not valid UTF-8")
        if kind is DocKind.JSON:
            try:
                json.loads(data.decode("utf-8-sig"))
            except json.JSONDecodeError as exc:
                raise UploadRejected(f"invalid JSON: {exc.msg} at line {exc.lineno}") from exc
    return ValidatedUpload(name, kind, MEDIA_TYPES[kind], sha256_bytes(data), size)
