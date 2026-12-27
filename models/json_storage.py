##
## SORABOT, 2026
## json_storage.py
## File description:
## Atomic JSON persistence helpers shared by on-disk stores.
##

from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any


class JsonStorageError(RuntimeError):
    """Raised when a JSON store cannot be read safely (e.g. corrupted file)."""


_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


def lock_for(path: Path) -> threading.RLock:
    """Return a process-wide re-entrant lock dedicated to ``path``."""
    key = str(Path(path).resolve())
    with _LOCKS_GUARD:
        lock = _LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _LOCKS[key] = lock
        return lock


def read_json(path: Path, default: Any) -> Any:
    """
    Read a JSON file. Return ``default`` when the file does not exist.

    A corrupted file raises ``JsonStorageError`` instead of being silently
    replaced, so callers never overwrite data they could not read.
    """
    path = Path(path)
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise JsonStorageError(f"Corrupted JSON file: {path.name}") from exc
    except OSError as exc:
        raise JsonStorageError(f"Cannot read JSON file: {path.name}") from exc


def atomic_write_json(path: Path, data: Any, *, mode: int = 0o600) -> None:
    """
    Write JSON to a temporary file in the same directory, then atomically
    replace the target with ``os.replace``.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise
