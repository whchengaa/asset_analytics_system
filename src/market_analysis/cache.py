"""Checksummed, atomic daily-price cache storage."""
from __future__ import annotations

import os
import json
import hashlib
import io
import re
import tempfile
from pathlib import Path
from dataclasses import asdict
import pandas as pd
from .constants import SCHEMA_VERSION
from .prices import normalise_daily
from .utils import atomic_json
from .storage import asset_lock


class CacheStore:
    def __init__(self, config):
        self.config = config

    def paths(self, symbol):
        base = self.config.cache_dir / "yahoo" / "daily" / self.config.cache_format
        return base / f"{symbol}.{self.config.cache_format}", base / f"{symbol}.json"

    def load(self, instrument):
        path, meta_path = self.paths(instrument.symbol)
        try:
            contents, metadata = self._read_generation(path, meta_path)
        except (FileNotFoundError, ValueError):
            # Retry a racing writer under its lock. Ordinary cache-only reads
            # can still use a read-only cache without creating a lock file.
            with asset_lock(self.config.cache_dir):
                contents, metadata = self._read_generation(path, meta_path)
        if contents is None:
            return None, {}
        if metadata.get("schema_version") != SCHEMA_VERSION:
            raise ValueError("Cache schema changed; select full_refresh.")
        for name in ("symbol", "market", "currency"):
            if metadata.get(name) != getattr(instrument, name):
                raise ValueError(f"Cache {name} does not match watchlist; select full_refresh.")
        return self.decode(contents, instrument, self.config.cache_format), metadata

    @staticmethod
    def _read_generation(path, meta_path):
        if not path.is_file():
            return None, {}
        contents = path.read_bytes()
        digest = hashlib.sha256(contents).hexdigest()
        # The write-ahead sidecar also recovers an interrupted commit.
        for sidecar in (meta_path, meta_path.with_suffix(".txn.json"), meta_path):
            try:
                metadata = json.loads(sidecar.read_bytes())
            except FileNotFoundError:
                continue
            if metadata.get("sha256") == digest:
                return contents, metadata
        raise ValueError("Cache metadata missing or checksum mismatch; select full_refresh.")

    def load_revision(self, instrument, digest, cache_format=None):
        """Read the exact saved price object, including archives whose live alias has changed."""
        cache_format = cache_format or self.config.cache_format
        if cache_format not in {"csv", "parquet"} or not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError(f"Invalid frozen price reference for {instrument.symbol}")
        if Path(instrument.symbol).name != instrument.symbol:
            raise ValueError("Invalid frozen instrument symbol")
        root = self.config.cache_dir
        archived = root.parent / "objects" / digest[:2] / f"{digest}.{cache_format}"
        alias = root / "yahoo" / "daily" / cache_format / f"{instrument.symbol}.{cache_format}"
        path = archived if archived.is_file() else alias
        if not path.is_file():
            raise ValueError(f"Frozen price revision unavailable for {instrument.symbol}: {digest}")
        contents = path.read_bytes()
        if hashlib.sha256(contents).hexdigest() != digest:
            raise ValueError(f"Frozen price checksum mismatch for {instrument.symbol}: {digest}")
        return self.decode(contents, instrument, cache_format)

    @staticmethod
    def decode(contents, instrument, cache_format):
        """Decode a cache revision already pinned and checksum-verified by the caller."""
        frame = (
            pd.read_parquet(io.BytesIO(contents))
            if cache_format == "parquet"
            else pd.read_csv(io.BytesIO(contents), index_col="Date", parse_dates=["Date"], float_precision="round_trip")
        )
        return normalise_daily(frame, instrument)

    def save(self, instrument, frame, metadata):
        path, meta_path = self.paths(instrument.symbol)
        path.parent.mkdir(parents=True, exist_ok=True)
        handle, temp = tempfile.mkstemp(prefix="." + path.stem, suffix=path.suffix, dir=path.parent)
        os.close(handle)
        try:
            if self.config.cache_format == "parquet":
                frame.to_parquet(temp, index=True)
            else:
                frame.to_csv(temp, index_label="Date", float_format="%.17g")
            metadata = {
                **metadata,
                **asdict(instrument),
                "schema_version": SCHEMA_VERSION,
                "provider": "Yahoo Finance via yfinance",
                "timezone": instrument.timezone,
                "storage_basis": "provider OHLCV plus Adj Close; auto_adjust=False",
                "first_date": str(frame.index.min().date()),
                "last_date": str(frame.index.max().date()),
                "sha256": hashlib.sha256(Path(temp).read_bytes()).hexdigest(),
            }
            # Consolidation replaces these same paths with object aliases.
            # Serialize the commit so it cannot replace a later price revision.
            with asset_lock(self.config.cache_dir):
                transaction = meta_path.with_suffix(".txn.json")
                # An unchanged byte revision retains its earliest documented
                # observation even when the provider is checked again.
                if metadata.get("observed_at") and meta_path.is_file():
                    try:
                        prior = json.loads(meta_path.read_text())
                        if (prior.get("sha256") == metadata["sha256"] and prior.get("observed_at")
                                and all(prior.get(k) == metadata[k] for k in asdict(instrument))):
                            first = pd.Timestamp(prior["observed_at"])
                            current = pd.Timestamp(metadata["observed_at"])
                            if first.tz is not None and first < current:
                                metadata["observed_at"] = first.isoformat()
                    except (ValueError, OSError, TypeError):
                        pass
                atomic_json(transaction, metadata)
                os.replace(temp, path)
                atomic_json(meta_path, metadata)
                transaction.unlink(missing_ok=True)
        finally:
            Path(temp).unlink(missing_ok=True)
        return metadata
