"""Content-addressed storage for captured prices, cache snapshots and charts.

Aliases remain at report paths so existing Markdown and manifests continue to work.
A source is unlinked only after the stored file's hash has been verified. Different
price histories are never merged based on a shared ticker or filename.
"""
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import shutil
from uuid import uuid4

from filelock import FileLock
from .paths import PROJECT_DIR, CACHE_DIR, OUTPUT_DIR
from .utils import atomic_json
from .storage import copy_artifact


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _mutable_preview(relative):
    return relative.parts[0] == "output" and any(
        part in {"qa", "qa_final"} for part in relative.parts[1:-1]
    )


def _candidates(root, paths=None):
    for p in sorted(root.rglob("*") if paths is None else paths):
        if (
            not p.is_file()
            or p.is_symlink()
            or any(x in p.relative_to(root).parts for x in (".venv", "__pycache__", ".git", ".tests"))
        ):
            continue
        relative = p.relative_to(root)
        if _mutable_preview(relative):
            continue
        if relative.parts[:2] in {("data", "objects"), ("charts", "objects")}:
            continue
        if relative.parts[:2] == ("data", "feature_cache") and any(
            name in relative.parts for name in ("work", "chart_series")
        ):
            continue
        if p.suffix.lower() in {".png", ".jpg", ".jpeg", ".svg"} and relative.parts[0] in {
            "output",
            "charts",
        }:
            yield p, "chart"
        elif p.suffix == ".parquet":
            kind = "metrics" if relative.parts[:2] == ("data", "feature_cache") else "price"
            yield p, kind
        elif p.suffix == ".csv" and relative.parts[0] in {"data", "output"}:
            with p.open(encoding="utf-8-sig") as stream:
                header = stream.readline()
            if all(name in header for name in ("Open", "High", "Low", "Close")):
                yield p, "price"
        elif p.suffix == ".json" and ("market_cache" in p.parts or "cache_snapshots" in p.parts):
            yield p, "cache_metadata"


def consolidate_assets(root=PROJECT_DIR, *, paths=None):
    root = Path(root).resolve()
    manifest = root / "migration/assets.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    (root / "data").mkdir(parents=True, exist_ok=True)
    with FileLock(str(root / "data/.assets.lock")):
        payload = (
            json.loads(manifest.read_text()) if manifest.exists() else {"schema_version": 1, "records": {}}
        )
        records = payload["records"]
        detached = 0
        # PDF QA images are regenerated during layout review. Keeping them as
        # ordinary files prevents a renderer from writing through an alias
        # into an immutable object. Published charts/prices stay deduplicated.
        for name, record in list(records.items()):
            if paths is not None or record["kind"] != "chart" or not _mutable_preview(Path(name)):
                continue
            path = root / name
            if path.is_symlink() and path.exists():
                if not path.resolve().is_relative_to(root):
                    raise ValueError(f"External QA preview link: {path}")
                copy_artifact(path, path)
                detached += 1
            del records[name]
        saved = 0
        for source, kind in _candidates(root, paths):
            digest = sha256(source)
            store = root / ("charts/objects" if kind == "chart" else "data/objects")
            target = store / digest[:2] / (digest + source.suffix.lower())
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                if sha256(target) != digest:
                    raise ValueError(f"Corrupt stored asset: {target}")
                saved += source.stat().st_size
            else:
                shutil.copy2(source, target)
                if sha256(target) != digest:
                    raise ValueError(f"Asset copy did not verify: {source}")
            size = source.stat().st_size
            relative = str(source.relative_to(root))
            alias = source.with_name(f".{source.name}.{uuid4().hex}.tmp")
            try:
                alias.symlink_to(os.path.relpath(target, source.parent))
                os.replace(alias, source)
            finally:
                alias.unlink(missing_ok=True)
            records[relative] = dict(
                target=str(target.relative_to(root)), sha256=digest, bytes=size, kind=kind
            )
        payload["records"] = records
        payload["summary"] = _summary(records)
        atomic_json(manifest, payload)
    return {**payload["summary"], "bytes_saved_this_run": saved, "mutable_previews_detached": detached}


def _summary(records):
    return dict(
        aliases=len(records),
        unique_objects=len({r["target"] for r in records.values()}),
        duplicate_aliases=len(records) - len({r["target"] for r in records.values()}),
        kinds=dict(Counter(r["kind"] for r in records.values())),
        duplicate_bytes=sum(r["bytes"] for r in records.values())
        - sum(r["bytes"] for r in {r["target"]: r for r in records.values()}.values()),
    )


def audit_assets(root=PROJECT_DIR, *, paths=None):
    root = Path(root).resolve()
    manifest = root / "migration/assets.json"
    if not manifest.exists():
        return {"errors": ["Asset manifest does not exist. Run assets consolidate."]}
    records = json.loads(manifest.read_text())["records"]
    errors, checked = [], {}
    if paths is not None:
        names = [str(Path(path).relative_to(root)) for path in paths]
        errors.extend(f"Missing manifest record: {name}" for name in names if name not in records)
        records = {name: records[name] for name in names if name in records}
    for name, record in records.items():
        path, target = root / name, root / record["target"]
        if not path.exists():
            errors.append(f"Missing alias: {name}")
            continue
        if not target.exists():
            errors.append(f"Missing stored object: {target}")
            continue
        if target not in checked:
            checked[target] = sha256(target)
        if checked[target] != record["sha256"]:
            errors.append(f"Checksum mismatch: {record['target']}")
        # Atomic cache/report updates may replace an alias with a new file. Its
        # old object remains valid; consolidate will register the new revision.
        if path.is_symlink() and path.resolve() != target.resolve():
            errors.append(f"Alias target mismatch: {name}")
    # Validate all internal links, including report aliases created by workflows.
    for path in root.rglob("*") if paths is None else paths:
        if path.is_symlink() and not any(
            x in path.relative_to(root).parts for x in (".venv", ".git", ".tests")
        ):
            if not path.exists() or not path.resolve().is_relative_to(root):
                errors.append(f"Broken or external link: {path.relative_to(root)}")
    return {**_summary(records), "checked_objects": len(checked), "errors": errors}


def promote_historical_caches():
    """Fill absent symbols from historical caches; authoritative symbols win.

    Import matching price/JSON pairs only. A conflicting older snapshot remains
    in its report folder; it never silently overwrites the authoritative cache.
    """
    candidates = {}
    for path in OUTPUT_DIR.rglob("*.parquet"):
        if "market_cache" not in path.parts or not path.with_suffix(".json").exists():
            continue
        metadata = json.loads(path.with_suffix(".json").read_text())
        if metadata.get("sha256") != sha256(path):
            raise ValueError(f"Historical cache checksum mismatch: {path}")
        key = (metadata.get("last_date", ""), metadata.get("last_check_at", ""))
        symbol = path.stem
        if symbol not in candidates or key > candidates[symbol][0]:
            candidates[symbol] = key, path
    imported = []
    for symbol, (_, source) in sorted(candidates.items()):
        destination = CACHE_DIR / "yahoo/daily/parquet" / source.name
        if not destination.exists():
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
            shutil.copy2(source.with_suffix(".json"), destination.with_suffix(".json"))
            imported.append(symbol)
        metadata_source = source.parents[2] / "instrument_metadata" / f"{symbol}.json"
        metadata_destination = CACHE_DIR / "yahoo/instrument_metadata" / f"{symbol}.json"
        if metadata_source.exists() and not metadata_destination.exists():
            shutil.copy2(metadata_source, metadata_destination)
    result = dict(
        policy="Keep authoritative cache; import only absent symbols from latest valid snapshot",
        imported=imported,
    )
    atomic_json(PROJECT_DIR / "migration/cache_imports.json", result)
    return result
