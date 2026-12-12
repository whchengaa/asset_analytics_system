"""Atomic writes keep historical content-addressed aliases immutable."""
import os
from pathlib import Path
import shutil
import tempfile

from filelock import FileLock


def atomic_text(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=".", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def atomic_csv(frame, path, *args, **kwargs):
    _atomic_frame(frame.to_csv, path, *args, **kwargs)


def atomic_parquet(frame, path, **kwargs):
    _atomic_frame(frame.to_parquet, path, **kwargs)


def _atomic_frame(write, path, *args, **kwargs):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=".", suffix=path.suffix, dir=path.parent)
    os.close(handle)
    try:
        write(temporary, *args, **kwargs)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def copy_artifact(source, destination):
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=".", suffix=destination.suffix, dir=destination.parent)
    os.close(handle)
    try:
        shutil.copy2(source, temporary)
        os.replace(temporary, destination)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return str(destination)


def asset_lock(cache_dir):
    """Serialize cache alias replacement with the project asset catalog."""
    cache_dir = Path(cache_dir)
    lock_dir = cache_dir.parent if cache_dir.name == "market_cache" else cache_dir
    lock_dir.mkdir(parents=True, exist_ok=True)
    return FileLock(str(lock_dir / ".assets.lock"))
