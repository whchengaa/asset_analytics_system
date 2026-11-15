"""Portable source paths and atomic writes; independent of market storage."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tempfile


def find_config(explicit=None):
    if explicit:
        path = Path(explicit).expanduser().resolve()
    elif os.environ.get("SOURCE_INGESTION_CONFIG"):
        path = Path(os.environ["SOURCE_INGESTION_CONFIG"]).expanduser().resolve()
    else:
        candidates = [Path(__file__).resolve().parents[2] / "config/sources.toml"]
        for parent in (Path.cwd(), *Path.cwd().parents):
            candidates.extend([
                parent / "config/sources.toml",
                parent / "asset_analytics_system/config/sources.toml",
                parent / "python_scripts/config/sources.toml",
            ])
        path = next((p for p in candidates if p.is_file()), None)
        if path is None:
            raise ValueError(
                "Use --config /path/to/asset_analytics_system/config/sources.toml or SOURCE_INGESTION_CONFIG"
            )
    if not path.is_file():
        raise ValueError(f"Source configuration not found: {path}")
    return path


def within(root, relative):
    root = Path(root).resolve()
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError(f"Expected a relative archive path: {relative}")
    candidate = root / path
    if not candidate.resolve().is_relative_to(root):
        raise ValueError(f"Path escapes source archive: {relative}")
    return candidate


def sha256(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def atomic_write(path, data, *, overwrite=False):
    """No-clobber by default; replacing an alias never mutates its target."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = data.encode("utf-8") if isinstance(data, str) else data
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        if overwrite:
            os.replace(temporary, path)
        else:
            os.link(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return path


def write_json(path, value, *, overwrite=False):
    return atomic_write(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n", overwrite=overwrite)
