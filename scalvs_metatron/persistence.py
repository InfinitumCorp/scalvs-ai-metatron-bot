"""JSON file persistence for the ontology, written atomically.

The file is replaced with ``os.replace`` after an fsync, so a crash mid-write
leaves the previous version in place rather than a truncated file.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any


class OntologyPersistenceError(OSError):
    """The ontology file could not be read or is not valid ontology JSON."""


def _fsync_directory(directory: Path) -> None:
    """Flush the rename itself to disk so it survives power loss (POSIX only).

    Best effort: platforms that cannot open or fsync a directory (Windows)
    are skipped, since the file contents are already durable.
    """
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _reject_constant(name: str) -> Any:
    raise ValueError(f"non-finite number {name} is not allowed")


class OntologyPersistence:
    def __init__(self, storage_path: str | os.PathLike[str]):
        path = Path(storage_path)
        if not str(storage_path):
            raise ValueError("ontology storage path must not be empty")
        self.storage_path = path

    def save(self, data: dict[str, Any]) -> None:
        payload = json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n"
        directory = self.storage_path.parent
        directory.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".ontology-", suffix=".tmp", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.storage_path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        _fsync_directory(directory)

    def load(self) -> dict[str, Any]:
        try:
            text = self.storage_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except UnicodeDecodeError as exc:
            raise OntologyPersistenceError(f"{self.storage_path}: not valid UTF-8: {exc}") from None
        try:
            data = json.loads(text, parse_constant=_reject_constant)
        except (ValueError, RecursionError) as exc:
            raise OntologyPersistenceError(f"{self.storage_path}: not valid JSON: {exc}") from None
        if not isinstance(data, dict):
            raise OntologyPersistenceError(f"{self.storage_path}: top level must be an object")
        return data
