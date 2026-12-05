"""Manifest-published Parquet observations with reproducible cutoff reads."""
from collections import defaultdict
from hashlib import sha256
import gzip
from io import BytesIO
import json
from pathlib import Path
from uuid import uuid4
import os
import re

from filelock import FileLock
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from ..assets import sha256 as file_digest
from ..calendars import utc_timestamp
from ..storage import atomic_parquet
from ..utils import atomic_json

SCHEMA_VERSION = 1
COLUMNS = (
    "listing", "symbol", "market", "dataset", "part", "source", "run_id", "observed_at",
    "available_at", "source_time", "evidence_hash", "field", "period", "horizon",
    "unit", "currency", "methodology", "entity", "number", "text", "detail",
)
FACT_SCHEMA = pa.schema([
    (column, pa.float64() if column == "number" else
     pa.timestamp("us", tz="UTC") if column in {"observed_at", "available_at"} else pa.string())
    for column in COLUMNS
])
POINT_DATASETS = {"valuations", "quotes", "statements", "shares", "distributions", "earnings"}
SUCCESS = {"success", "no_events"}


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def fingerprint(value):
    return sha256(canonical(value).encode()).hexdigest()


def read_json(path, default=None):
    return json.loads(path.read_bytes()) if path.exists() else default


class Store:
    def __init__(self, cache_dir):
        self.root = Path(cache_dir) / "yahoo/fundamentals"

    def commits(self, pinned=None):
        if pinned is None:
            return sorted((self.root / "commits").glob("*.json"))
        pinned = list(pinned)
        if any(not isinstance(commit, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", commit) for commit in pinned):
            raise ValueError("Invalid pinned fundamentals commit ID")
        return [self.root / "commits" / f"{commit}.json" for commit in sorted(set(pinned))]

    def publish(self, run, captures, receipts=(), *, membership=None, batch_id=None):
        """A single atomic manifest makes every compressed part visible together."""
        if not captures and not receipts and membership is None:
            return None
        self.root.mkdir(parents=True, exist_ok=True)
        with FileLock(str(self.root / ".write.lock")):
            batch = batch_id or f"{utc_timestamp():%Y%m%dT%H%M%S%fZ}-{uuid4().hex}"
            manifest = self.root / "commits" / f"{batch}.json"
            if manifest.exists():
                return batch
            records, evidence, saves = defaultdict(list), {}, []
            for listing, capture in captures:
                instant = utc_timestamp(capture["observed_at"])
                observed = instant.floor("us")
                available = max(instant, utc_timestamp(capture.get("available_at", instant))).ceil("us")
                source = capture.get("source", "yahoo")
                # Preserve provider-returned frames, including unmapped cells. The
                # evidence is stored once for the whole snapshot at this hash.
                payload = capture.get("evidence")
                digest = fingerprint(payload)
                evidence[digest] = payload
                dataset, part = capture["dataset"], capture["part"]
                common = dict(listing=listing["id"], symbol=listing["symbol"], market=listing["market"],
                              dataset=dataset, part=part, source=source, run_id=run,
                              observed_at=observed, available_at=available, evidence_hash=digest)
                for row in capture["rows"]:
                    detail = canonical(row["detail"]) if row.get("detail") is not None else None
                    records[(dataset, listing["market"], observed.strftime("%Y-%m"))].append(
                        {**row, **common, "detail": detail})
            for (dataset, market, month), rows in records.items():
                path = self.root / "batches" / dataset / market / month / (batch + ".parquet")
                frame = pd.DataFrame(rows, columns=COLUMNS)
                atomic_parquet(frame, path, engine="pyarrow", schema=FACT_SCHEMA, compression="zstd", index=False)
                saves.append({"file": str(path.relative_to(self.root)), "sha256": file_digest(path),
                              "dataset": dataset, "market": market, "month": month, "rows": len(rows),
                              "first_available": min(row["available_at"] for row in rows).isoformat()})
            # A content key per response makes unchanged provider returns cheap without a file per ticker.
            if evidence:
                path = self.root / "batches" / "evidence" / f"{batch}.json.gz"
                path.parent.mkdir(parents=True, exist_ok=True)
                temporary = path.with_name("." + path.name + ".tmp")
                try:
                    temporary.write_bytes(gzip.compress(canonical(evidence).encode(), mtime=0))
                    os.replace(temporary, path)
                finally:
                    temporary.unlink(missing_ok=True)
                saves.append({"file": str(path.relative_to(self.root)), "sha256": file_digest(path),
                              "rows": len(evidence), "dataset": "evidence"})
            commit = dict(schema_version=SCHEMA_VERSION, id=batch, run_id=run, files=saves,
                          receipts=list(receipts), selection=membership)
            atomic_json(manifest, commit, compact=True)
        return batch

    def facts(self, datasets, *, cutoff=None, symbols=None, markets=None, pinned=None, fields=None):
        """Yield filtered dataframes. A caller can aggregate without loading all history."""
        if symbols is not None and not len(symbols):
            return
        cutoff = utc_timestamp(cutoff)
        filters = [("available_at", "<=", cutoff), ("observed_at", "<=", cutoff)]
        if symbols is not None:
            filters.append(("symbol", "in", sorted(set(symbols))))
        if fields is not None:
            filters.append(("field", "in", sorted(set(fields))))
        for path in self.commits(pinned):
            manifest = read_json(path)
            if manifest is None:
                raise FileNotFoundError(f"Missing pinned fundamentals commit {path.name}")
            for entry in manifest["files"]:
                if (entry["dataset"] not in datasets or (markets and entry["market"] not in markets)
                    or utc_timestamp(entry["first_available"]) > cutoff):
                    continue
                partition = self.root / entry["file"]
                if pinned is not None:
                    payload = partition.read_bytes()
                    if sha256(payload).hexdigest() != entry["sha256"]:
                        raise ValueError(f"Fundamentals partition checksum mismatch: {partition}")
                    partition = BytesIO(payload)
                frame = pd.read_parquet(partition, engine="pyarrow", filters=filters)
                if not frame.empty:
                    # Older archived batches may have been supplied an earlier source time.
                    early = frame["available_at"] < frame["observed_at"]
                    if early.any():
                        frame.loc[early, "available_at"] = frame.loc[early, "observed_at"]
                    yield frame

    def latest_as_snapshots(self, datasets, *, cutoff=None, pinned=None, parts=None):
        return self.latest(datasets, cutoff=cutoff, pinned=pinned, force_snapshots=True, parts=parts)

    def latest(self, datasets, *, cutoff=None, symbols=None, markets=None, pinned=None, fields=None,
               force_snapshots=False, parts=None):
        frames = self.facts(datasets, cutoff=cutoff, symbols=symbols, markets=markets,
                            pinned=pinned, fields=fields)
        return latest_facts(frames, force_snapshots=force_snapshots, parts=parts)

    def state(self):
        states = {}
        for path in self.commits():
            for row in read_json(path)["receipts"]:
                key = (row["listing"], row["dataset"], row["part"])
                latest = states.get(key, {})
                observed = row["observed_at"]
                current = dict(row if observed >= latest.get("observed_at", "") else latest)
                current["last_success"] = latest.get("last_success")
                current["digest"] = latest.get("digest")
                if row["status"] in SUCCESS and observed >= (current["last_success"] or ""):
                    current.update(last_success=observed, digest=row["digest"])
                states[key] = current
        return states

    def audit(self, pinned=None):
        checks, rows, files = [], 0, []
        for path in self.commits(pinned):
            try:
                manifest = read_json(path)
                if manifest["schema_version"] != SCHEMA_VERSION or path.stem != manifest["id"]:
                    raise ValueError("Commit identity or version mismatch")
                files.append(path)
                evidence_keys = set()
                referenced = set()
                for record in manifest["files"]:
                    entry = self.root / record["file"]
                    if not entry.absolute().is_relative_to(self.root.absolute()) or ".." in Path(record["file"]).parts:
                        raise ValueError(f"Invalid manifest path {entry}")
                    if file_digest(entry) != record["sha256"]:
                        raise ValueError(f"Checksum mismatch {entry}")
                    files.append(entry)
                    if entry.suffix == ".parquet":
                        handler = pq.ParquetFile(entry)
                        if handler.metadata.num_rows != record["rows"] or handler.schema_arrow != FACT_SCHEMA:
                            raise ValueError(f"Schema or row count mismatch {entry}")
                        referenced.update(handler.read(columns=["evidence_hash"]).column(0).to_pylist())
                        rows += record["rows"]
                    elif entry.suffix == ".gz":
                        payload = json.loads(gzip.decompress(entry.read_bytes()))
                        if len(payload) != record["rows"] or any(fingerprint(value) != key for key, value in payload.items()):
                            raise ValueError(f"Evidence hash or record count mismatch {entry}")
                        evidence_keys.update(payload)
                if referenced - evidence_keys:
                    raise ValueError("Fact references missing provider evidence")
            except (ValueError, KeyError, TypeError, OSError) as exc:
                checks.append(f"{path.name}: {exc}")
        return {"errors": checks, "rows": rows, "files": files}

    def membership(self, cutoff=None, *, pinned=None, scope=None):
        cutoff = utc_timestamp(cutoff)
        best = None
        for path in self.commits(pinned):
            manifest = read_json(path)
            if manifest is None:
                raise FileNotFoundError(f"Missing pinned fundamentals commit {path.name}")
            selection = manifest.get("selection")
            if not selection or not selection.get("available_at") or (scope is not None and selection.get("scope") != scope):
                continue
            stamp = utc_timestamp(selection["available_at"])
            key = stamp, path.stem
            if stamp <= cutoff and (best is None or key > best[0]):
                best = key, selection
        return best[1] if best else None


def latest_facts(frames, *, force_snapshots=False, parts=None):
    """Select dated point observations and whole snapshots from eligible partitions."""
    latest = None
    keys = ["listing", "dataset", "part", "source"]
    snapshots = defaultdict(list)
    for frame in frames:
        if parts:
            frame = frame[frame["part"].isin(parts)]
        point_dataset = frame["dataset"].isin(POINT_DATASETS) & ~frame["part"].eq("calendar")
        if force_snapshots:
            point_dataset &= False
        points = frame[point_dataset]
        if not points.empty:
            identity = keys + ["field", "period", "horizon", "entity", "methodology"]
            latest = points if latest is None else pd.concat([latest, points], ignore_index=True)
            latest = latest.sort_values("available_at", kind="stable").drop_duplicates(identity, keep="last")
        for key, group in frame[~point_dataset].groupby(keys, sort=False):
            stamp = group["available_at"].max()
            prior = snapshots.get(key)
            if prior is None or stamp >= prior[0]:
                snapshots[key] = (stamp, group.loc[group["available_at"].eq(stamp)])
    frames = ([latest] if latest is not None else []) + [group for _, group in snapshots.values()]
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=COLUMNS)

