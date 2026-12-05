"""Immutable, stream-written batches made visible by a final commit receipt."""

from collections import Counter
import json
from pathlib import Path
import re
import tempfile
from zipfile import is_zipfile

from filelock import FileLock
import pyarrow as pa
import pyarrow.parquet as pq

from ..assets import sha256
from ..utils import atomic_json
from .filings import read_bulk, read_submission, POSITION_COLUMNS

VERSION = 1


def receipts(root, source=None):
    folder = Path(root) / "commits"
    result = [json.loads(p.read_bytes()) for p in sorted(folder.glob("*.json"))]
    return [r for r in result if source is None or r["source"] == source]


def commit(root, source, raw, receipt, frames=None):
    root = Path(root)
    key = f"{source}-v{VERSION}-{receipt['sha256']}"
    dest = root / "batches" / key
    record = root / "commits" / (key + ".json")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(root / ".write.lock")):
        if record.exists():
            return json.loads(record.read_bytes())
        if frames is None:
            if is_zipfile(raw):
                frames = read_bulk(raw, source)
            else:
                frames = read_submission(raw, source)
        frames = iter(frames)
        filings = next(frames).copy()
        if filings.empty or filings.accession.duplicated().any():
            raise ValueError("Empty or duplicate filing identifiers in a batch")
        counts = Counter()
        with tempfile.TemporaryDirectory(prefix=".stage-", dir=root) as scratch:
            stage = Path(scratch)
            schema = pa.schema([(col, pa.string()) for col in POSITION_COLUMNS])
            with pq.ParquetWriter(stage / "positions.parquet", schema, compression="zstd") as writer:
                for frame in frames:
                    frame = frame[POSITION_COLUMNS].fillna("").astype(str)
                    counts.update(frame.accession.value_counts().to_dict())
                    writer.write_table(pa.Table.from_pandas(frame, schema=schema, preserve_index=False))
            if counts.keys() - set(filings.accession):
                raise ValueError("Position rows have no matching filing")
            filings["rows"] = filings.accession.map(lambda a: counts[a])
            filings.to_parquet(stage / "filings.parquet", index=False, compression="zstd")
            files = {p.name: sha256(p) for p in stage.iterdir()}
            if dest.exists():
                if any(sha256(dest / name) != digest for name, digest in files.items()):
                    raise ValueError("Uncommitted batch contents conflict")
            else:
                stage.rename(dest)
            result = dict(
                id=key,
                schema_version=VERSION,
                source=source,
                evidence=receipt,
                files=files,
                filings=len(filings),
                positions=sum(counts.values()),
            )
            atomic_json(record, result)
        return result


def audit(root):
    errors = []
    records = receipts(root)
    for r in records:
        for name, expected in r["files"].items():
            p = root / "batches" / r["id"] / name
            if not p.is_file() or sha256(p) != expected:
                errors.append(str(p))
        raw = root / "raw" / r["evidence"]["sha256"]
        if not raw.is_file() or sha256(raw) != r["evidence"]["sha256"]:
            errors.append(str(raw))
    return dict(batches=len(records), errors=errors)


def validate_symbol(value):
    if not re.fullmatch(r"[A-Za-z0-9^][A-Za-z0-9.^=_/-]{0,35}", value) or "/" in value or ".." in value:
        raise ValueError(f"Invalid symbol {value!r}")
    return value.upper()
