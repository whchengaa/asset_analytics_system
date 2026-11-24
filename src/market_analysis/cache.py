"""Checksummed, atomic daily-price cache storage."""
from __future__ import annotations

import os
import json
import hashlib
import io
import tempfile
from pathlib import Path
from dataclasses import asdict
import pandas as pd
from .constants import SCHEMA_VERSION
from .prices import normalise_daily
from .utils import atomic_json


class CacheStore:
    def __init__(self, config):
        self.config = config

    def paths(self, symbol):
        base = self.config.cache_dir / "yahoo" / "daily" / self.config.cache_format
        return base / f"{symbol}.{self.config.cache_format}", base / f"{symbol}.json"

    def load(self, instrument):
        path, meta_path = self.paths(instrument.symbol)
        if not path.exists():
            return None, {}
        transaction = meta_path.with_suffix(".txn.json")
        if not meta_path.exists() and not transaction.exists():
            raise ValueError("Cache metadata is missing; select full_refresh to rebuild it.")
        metadata = json.loads((meta_path if meta_path.exists() else transaction).read_text(encoding="utf-8"))
        # A crash between replacing data and metadata is recoverable using the
        # write-ahead record. Read-only callers need not mutate the cache.
        transaction = meta_path.with_suffix(".txn.json")
        contents = path.read_bytes()
        digest = hashlib.sha256(contents).hexdigest()
        if transaction.exists() and metadata.get("sha256") != digest:
            pending = json.loads(transaction.read_text())
            if pending.get("sha256") == digest:
                metadata = pending
        if metadata.get("schema_version") != SCHEMA_VERSION:
            raise ValueError("Cache schema changed; select full_refresh.")
        if metadata.get("sha256") != digest:
            raise ValueError("Cache checksum mismatch; select full_refresh.")
        for name in ("symbol", "market", "currency"):
            if metadata.get(name) != getattr(instrument, name):
                raise ValueError(f"Cache {name} does not match watchlist; select full_refresh.")
        return self.decode(contents, instrument, self.config.cache_format), metadata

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
        handle, temp = tempfile.mkstemp(prefix=path.stem, suffix=path.suffix, dir=path.parent)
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
            transaction = meta_path.with_suffix(".txn.json")
            atomic_json(transaction, metadata)
            os.replace(temp, path)
            atomic_json(meta_path, metadata)
            transaction.unlink(missing_ok=True)
        finally:
            Path(temp).unlink(missing_ok=True)
        return metadata
