"""Content-addressed storage for captured prices, cache snapshots and charts.

Aliases remain at report paths so existing Markdown and manifests continue to work.
A source is unlinked only after the stored file's hash has been verified. Different
price histories are never merged based on a shared ticker or filename.
"""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import errno
from itertools import islice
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
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _mutable_preview(relative):
    return relative.parts[:2] == ("output", "checks") or relative.parts[0] == "output" and any(
        part in {"qa", "qa_final"} for part in relative.parts[1:-1]
    )


def _files(root, *, links_only=False):
    """Visit project files without following directory aliases or scanning object stores."""
    ignored_names = {".git", ".venv", "__pycache__", ".tests", "node_modules"}
    stores = {root / "charts/objects", root / "data/objects"}
    folders = [root]
    while folders:
        with os.scandir(folders.pop()) as entries:
            for entry in entries:
                if entry.name in ignored_names:
                    continue
                path = Path(entry.path)
                if entry.is_dir(follow_symlinks=False):
                    if path not in stores:
                        folders.append(path)
                elif not links_only or entry.is_symlink():
                    yield path


def _object_link(root, path):
    """Only direct object aliases belong to the asset catalog; report links may form chains."""
    if not path.is_symlink():
        return None
    target = Path(os.path.abspath(path.parent / path.readlink()))
    if target.parent.parent in {root / "data/objects", root / "charts/objects"}:
        return target
    return None


def _candidates(root, paths=None, *, registered=None):
    fundamentals = root / "data/market_cache/yahoo/fundamentals"
    fund_root = root / "data/fund_activity"
    fund_published = set()
    if fund_root.is_dir():
        for receipt in (fund_root / "commits").glob("*.json"):
            record = json.loads(receipt.read_bytes())
            fund_published.add(receipt)
            fund_published.update(fund_root / "batches" / record["id"] / name for name in record["files"])
    published = set()
    if paths is None:
        for manifest in (fundamentals / "commits").glob("*.json"):
            payload = json.loads(manifest.read_bytes())
            published.add(manifest)
            published.update(fundamentals / record["file"] for record in payload["files"])
    for p in _files(root) if paths is None else paths:
        if registered and p.is_symlink():
            row = registered.get(str(p.relative_to(root)))
            if row and _object_link(root, p) == root / row["target"]:
                continue
        if (
            not p.is_file()
            or (p.is_symlink() and _object_link(root, p) is None)
            or p.name.startswith(".")
            or any(x in p.relative_to(root).parts for x in (".venv", "__pycache__", ".git", ".tests"))
        ):
            continue
        relative = p.relative_to(root)
        if relative.parts[:2] == ("data", "fund_activity"):
            if p in fund_published:
                yield p, "fund_activity"
            continue
        if _mutable_preview(relative):
            continue
        if relative.parts[:2] in {("data", "objects"), ("charts", "objects")}:
            continue
        if relative.parts[:2] == ("data", "feature_cache") and any(
            name in relative.parts for name in ("work", "chart_series")
        ):
            continue
        if relative.parts[:4] == ("data", "market_cache", "yahoo", "fundamentals"):
            if (paths is None and p in published
                or paths is not None and relative.parts[4:5] in {("batches",), ("commits",)}
                and not p.name.startswith(".") and p.suffix in {".parquet", ".json", ".gz"}):
                yield p, "fundamentals"
            continue
        if p.suffix.lower() in {".png", ".jpg", ".jpeg", ".svg"} and relative.parts[0] in {
            "output",
            "charts",
        }:
            yield p, "chart"
        elif p.suffix == ".parquet":
            metrics = (relative.parts[:2] == ("data", "feature_cache")
                       or relative.parts[:3] == ("output", "runs", "rs-ratings"))
            kind = "metrics" if metrics else "price"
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
        verified = set()
        for source, kind in _candidates(root, paths, registered=records):
            relative = str(source.relative_to(root))
            existing = _object_link(root, source)
            if existing is not None and records.get(relative, {}).get("target") == str(existing.relative_to(root)):
                continue
            digest = sha256(source)
            store = root / ("charts/objects" if kind == "chart" else "data/objects")
            target = store / digest[:2] / (digest + source.suffix.lower())
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                if target not in verified and sha256(target) != digest:
                    raise ValueError(f"Corrupt stored asset: {target}")
                saved += source.stat().st_size
            else:
                temporary = target.with_name(f".{uuid4().hex}.tmp")
                try:
                    shutil.copy2(source, temporary)
                    if sha256(temporary) != digest:
                        raise ValueError(f"Asset copy did not verify: {source}")
                    os.replace(temporary, target)
                finally:
                    temporary.unlink(missing_ok=True)
            verified.add(target)
            size = source.stat().st_size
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
    """Snapshot alias ownership under the writer lock, then hash immutable objects."""
    root = Path(root).resolve()
    manifest = root / "migration/assets.json"
    errors = []
    if not manifest.exists():
        return {"errors": ["Asset manifest does not exist. Run assets consolidate."]}
    if paths is not None:
        paths = list(paths)
    with FileLock(str(root / "data/.assets.lock")):
        records = json.loads(manifest.read_bytes())["records"]
        if paths is not None:
            names = [str(Path(p).relative_to(root)) for p in paths]
            errors.extend(f"Missing manifest record: {name}" for name in names if name not in records)
            records = {name: records[name] for name in names if name in records}
        targets = {}
        for name, record in records.items():
            path = root / name
            target = root / record["target"]
            if targets.setdefault(target, record["sha256"]) != record["sha256"]:
                errors.append(f"Conflicting stored object checksums: {record['target']}")
            try:
                alias = os.readlink(path)
            except FileNotFoundError:
                errors.append(f"Missing alias: {name}")
            except OSError as exc:
                if exc.errno != errno.EINVAL:
                    raise
                # Cache writers can install a revision before the next consolidation.
                if (Path(name).parts[:2] != ("data", "market_cache")
                        or record["kind"] not in {"price", "cache_metadata"}):
                    if not path.is_file() or sha256(path) != record["sha256"]:
                        errors.append(f"Registered asset was replaced: {name}")
            else:
                lexical = os.path.normpath(os.path.join(path.parent, alias))
                if lexical != str(target) and path.resolve() != target:
                    errors.append(f"Alias target mismatch: {name}")
        other_links = _files(root, links_only=True) if paths is None else (p for p in paths if p.is_symlink())
        for path in other_links:
            relative = str(path.relative_to(root))
            if relative in records:
                continue
            if not path.exists() or not path.resolve().is_relative_to(root):
                errors.append(f"Broken or external link: {relative}")
            elif _object_link(root, path) is not None:
                errors.append(f"Unregistered object alias: {relative}")

    def verify(item):
        target, expected = item
        try:
            if sha256(target) != expected:
                return f"Checksum mismatch: {target.relative_to(root)}"
        except FileNotFoundError:
            return f"Missing stored object: {target}"
        return None

    entries = iter(targets.items())
    with ThreadPoolExecutor(max_workers=8) as pool:
        while batch := list(islice(entries, 512)):
            errors.extend(problem for problem in pool.map(verify, batch) if problem)
    return {**_summary(records), "checked_objects": len(targets), "errors": errors}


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
