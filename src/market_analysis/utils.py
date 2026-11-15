"""Atomic metadata writes and runtime version reporting."""
from __future__ import annotations

import os
import json
import tempfile
import importlib.metadata
from pathlib import Path


def atomic_json(path, value, *, compact=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(prefix=path.name, suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            if compact:
                # dumps uses the C encoder for compact output. The large live
                # registry is checkpointed for every symbol, so formatting it
                # repeatedly can otherwise hold up paced download workers.
                stream.write(json.dumps(
                    value, separators=(",", ":"), ensure_ascii=False, default=str, allow_nan=False
                ))
            else:
                json.dump(value, stream, indent=2, ensure_ascii=False, default=str, allow_nan=False)
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def package_versions():
    result = {}
    for package in ["pandas", "numpy", "matplotlib", "yfinance", "pyarrow", "exchange-calendars", "pypdf"]:
        try:
            result[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            result[package] = "not installed"
    return result


def external_program(name):
    """Resolve optional native report tools from PATH or a configured binary."""
    import shutil

    value = os.environ.get("MARKET_ANALYSIS_" + name.upper()) or shutil.which(name)
    if value:
        return value
    if name == "pdftotext":
        candidates = sorted(
            (Path.home() / ".cache/codex-runtimes").glob(
                "*/dependencies/native/poppler/poppler/bin/pdftotext"
            )
        )
        if candidates:
            return str(candidates[-1])
    raise FileNotFoundError(f"Install {name} on PATH or set MARKET_ANALYSIS_{name.upper()}")
