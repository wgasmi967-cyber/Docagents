"""Opaque storage keys; caller filenames are never filesystem paths."""
from pathlib import Path
import re
from uuid import uuid4

from docagent.core.config import settings
from docagent.core.errors import AppError, inaccessible


def _path(key: str) -> Path:
    if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{32}\.[a-z0-9]{1,10}", key):
        raise inaccessible()
    root = settings().storage_path
    path = (root / key).resolve()
    if path.parent != root:
        raise inaccessible()
    return path


def save_file(data: bytes, suffix: str) -> str:
    suffix = suffix.lower().lstrip(".")
    if not re.fullmatch(r"[a-z0-9]{1,10}", suffix):
        raise AppError("UNSUPPORTED_CONTENT", "Invalid file extension")
    key = f"{uuid4().hex}.{suffix}"
    path = _path(key)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as handle:
            handle.write(data)
    except OSError as exc:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise AppError("STORAGE_UNAVAILABLE", "File storage is unavailable", 503) from exc
    return key


def read_file(key: str) -> bytes:
    try:
        return _path(key).read_bytes()
    except FileNotFoundError:
        raise inaccessible() from None


def remove_file(key: str) -> None:
    _path(key).unlink(missing_ok=True)
