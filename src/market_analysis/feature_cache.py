"""Resumable, offline builds of daily and weekly screening snapshots."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import shutil
from uuid import uuid4

from filelock import FileLock
import pandas as pd

from .assets import audit_assets, consolidate_assets, sha256
from .cache import CacheStore
from .calendars import MarketClock, utc_timestamp
from .metrics import BASE_METRICS, METRIC_VERSION, RS_RATING_METRICS, TIMEFRAMES, MetricSeries, metric_definition
from .prices import covered_price_bars, repair_split_prices
from .relative_strength import RS_LOOKBACKS, RS_METHOD, RS_WEIGHTS
from .rs_history import load_ratings, rating_receipt
from .storage import atomic_parquet
from .utils import atomic_json


def stable_hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def source_signature(cache, symbol):
    """Detect replacements without opening each price file on a cache hit."""
    path, metadata = cache.paths(symbol)
    signature = []
    for file in (path, metadata, metadata.with_suffix(".txn.json")):
        try:
            stat = file.stat()
        except FileNotFoundError:
            signature.append(None)
        else:
            signature.append((stat.st_ino, stat.st_size, stat.st_mtime_ns))
    return stable_hash(signature)


@dataclass(frozen=True)
class Target:
    symbol: str
    market: str
    asset_type: str
    category: str = ""


class FeatureCache:
    def __init__(self, config, root, scope, *, as_of=None, market_as_of=None, rs_receipts=None):
        self.config = config
        if as_of is not None and market_as_of:
            raise ValueError("Choose a historical cutoff or market cutoffs for a live build")
        self.market_as_of = {market: utc_timestamp(cutoff)
                             for market, cutoff in (market_as_of or {}).items()}
        self.rs_receipts = rs_receipts
        self.now = max(self.market_as_of.values()) if self.market_as_of else utc_timestamp(as_of)
        self.root = Path(root) / scope / config.price_basis
        if as_of is not None:
            self.root /= self.now.strftime("as_of_%Y%m%dT%H%M%S%fZ")
        self.prices = CacheStore(config)
        self.clock = MarketClock(self.now, "2000-01-01", config.close_delay_minutes)

    def _clock(self, market):
        return MarketClock(self.market_as_of.get(market, self.now), "2000-01-01",
                           self.config.close_delay_minutes)

    def expected(self, market):
        if market == "unresolved":
            return None, None
        clock = self._clock(market) if market in self.market_as_of else self.clock
        daily = clock.latest_completed(market)
        rule = "W-SUN" if market == "CRYPTO" else "W-FRI"
        weeks = clock.completed_weeks(market, rule)
        weekly_date = weeks["session"].iloc[-1]
        return daily, weekly_date

    def load(self):
        pointer = self.root / "latest.json"
        if not pointer.exists():
            return None, None
        generation = json.loads(pointer.read_text())["generation"]
        if not re.fullmatch(r"[0-9a-f]{32}", generation):
            raise ValueError("Invalid metrics generation")
        folder = self.root / "generations" / generation
        manifest = json.loads((folder / "manifest.json").read_text())
        frames = []
        for timeframe in TIMEFRAMES:
            path = folder / f"{timeframe}.parquet"
            if sha256(path) != manifest["sha256"][timeframe]:
                raise ValueError(f"Metrics checksum mismatch for {path}")
            frame = pd.read_parquet(path)
            expected = [metric for metric in manifest["metrics"] if metric.startswith(timeframe + ".")]
            if frame["symbol"].duplicated().any() or set(expected) - set(frame.columns):
                raise ValueError(f"Invalid metrics table {path}")
            frames.append(frame.set_index("symbol"))
        if manifest["generation"] != generation:
            raise ValueError("Metrics generation does not match its manifest")
        if not frames[0].index.equals(frames[1].index) or len(frames[0]) != manifest["symbols"]:
            raise ValueError("Daily and weekly metric coverage does not match the manifest")
        return frames[0].join(frames[1], validate="one_to_one"), manifest

    def _rs_inputs(self, expected):
        inputs, provenance = {}, {}
        for market, (day, week) in expected.items():
            receipt = rating_receipt(market) if self.rs_receipts is None else self.rs_receipts.get(market)
            if receipt is None:
                continue
            frame = load_ratings(market, dates=(day, week), receipt=receipt)
            inputs[market] = frame.set_index(["symbol", "session"]).rating
            provenance[market] = {"rating_sha256": receipt["rating_sha256"], "benchmark": receipt["benchmark"],
                                  "ratings": receipt["ratings"]}
        return inputs, provenance

    def _calculate(self, target, signature, expected, metrics, clock, rs_inputs=None):
        from .ingestion import cached_instrument

        row = {"symbol": target.symbol, "market": target.market, "asset_type": target.asset_type,
               "category": target.category, "source_signature": signature, "source_sha256": None,
               "error": None}
        for timeframe, date in zip(TIMEFRAMES, expected):
            row.update({
                f"{timeframe}.expected_date": str(date.date()) if date is not None else None,
                f"{timeframe}.date": None,
                f"{timeframe}.period": None,
                f"{timeframe}.bars": 0,
                f"{timeframe}.usable_bars": 0,
                f"{timeframe}.status": "missing",
                f"{timeframe}.history_gaps": 0,
            })
        row.update(dict.fromkeys(metric.name for metric in metrics))
        if target.market == "unresolved":
            row["error"] = "Market identity unavailable"
            return row
        try:
            item = cached_instrument(target.symbol, self.prices)
            if item is None:
                return row
            raw, metadata = self.prices.load(item)
            if raw is None or source_signature(self.prices, target.symbol) != signature:
                raise ValueError("Source changed during build; refresh to retry")
            if item.market != target.market:
                raise ValueError(f"Cached market {item.market} differs from configured market {target.market}")
            row["source_sha256"] = metadata["sha256"]
            row["source_observed_at"] = metadata.get("observed_at")
            row["source_identity"] = item.frozen_identity()
            raw = raw.loc[raw.index <= expected[0]]
            if raw.empty:
                return row
            raw, _ = repair_split_prices(raw)
            for timeframe, expected_day in zip(TIMEFRAMES, expected):
                bars, gaps = covered_price_bars(raw, item, clock, self.config.price_basis, timeframe)
                if bars.empty:
                    continue
                date = bars["Source Date"].iloc[-1]
                # A time window cannot silently skip a missing exchange session.
                contiguous = bars.loc[bars.index > gaps[-1]] if len(gaps) else bars
                row.update({
                    f"{timeframe}.date": str(date.date()) if date is not None else None,
                    f"{timeframe}.period": str(bars.index[-1].date()),
                    f"{timeframe}.bars": len(bars),
                    f"{timeframe}.status": "fresh" if date == expected_day else "stale",
                    f"{timeframe}.history_gaps": len(gaps),
                })
                series = MetricSeries(contiguous)
                row[f"{timeframe}.usable_bars"] = len(contiguous)
                for metric in metrics:
                    if metric.timeframe != timeframe:
                        continue
                    if metric.kind == "rs_rating":
                        if rs_inputs is not None and date == expected_day:
                            rating = rs_inputs.get((target.symbol, expected_day.strftime("%Y-%m-%d")))
                            if pd.notna(rating):
                                row[metric.name] = int(rating)
                    else:
                        row[metric.name] = series.latest(metric)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            row["error"] = str(exc)
            for timeframe in TIMEFRAMES:
                row[f"{timeframe}.status"] = "failed"
        return row

    def build(self, targets, metrics=(), *, workers=2, batch_size=128, progress=None):
        if not 1 <= workers <= 4 or batch_size < 1:
            raise ValueError("Use one to four metric workers and a positive batch size")
        targets = sorted(targets, key=lambda t: t.symbol)
        if not targets or len({target.symbol for target in targets}) != len(targets):
            raise ValueError("Metrics build requires distinct symbols")
        definitions = tuple(metric_definition(name) for name in sorted(set(BASE_METRICS) | set(metrics)))
        if any(metric.timeframe not in TIMEFRAMES for metric in definitions):
            raise ValueError("Price feature snapshots require daily or weekly metrics.")
        self.root.mkdir(parents=True, exist_ok=True)
        with FileLock(str(self.root / ".build.lock"), timeout=1):
            return self._build(targets, definitions, workers, batch_size, progress)

    def _build(self, targets, definitions, workers, batch_size, progress):
        previous, manifest = self.load()
        expected = {market: self.expected(market) for market in sorted({t.market for t in targets})}
        dates = {market: [str(date.date()) if date is not None else None for date in pair]
                 for market, pair in expected.items()}
        required = {metric.name for metric in definitions}
        if self.market_as_of and manifest:
            # A delayed daily job must never roll back a newer live snapshot.
            if any(day and market in manifest["expected_dates"] and manifest["expected_dates"][market][0]
                   and day < manifest["expected_dates"][market][0] for market, (day, _) in dates.items()):
                return previous, manifest
            required.update(manifest["metrics"])
            definitions = tuple(metric_definition(name) for name in sorted(required))
        current = manifest and manifest["metric_version"] == METRIC_VERSION
        names = sorted(required | (set(manifest["metrics"]) if current else set()))
        signatures = {t.symbol: source_signature(self.prices, t.symbol) for t in targets}
        rs_inputs, provenance = self._rs_inputs(expected)
        rs_signatures = {market: entry["rating_sha256"] for market, entry in provenance.items()}
        scope = stable_hash([METRIC_VERSION, sorted(required), dates, [vars(t) for t in targets],
                             self.config.close_delay_minutes])[:24]
        checkpoint = self.root / "work" / scope
        rows = {}
        settings_match = current and manifest["close_delay_minutes"] == self.config.close_delay_minutes
        if settings_match:
            rows.update((r["symbol"], r) for r in previous.reset_index().to_dict("records"))
        for path in sorted(checkpoint.glob("*.parquet"), key=lambda f: f.stat().st_mtime_ns):
            rows.update((r["symbol"], r) for r in pd.read_parquet(path).to_dict("records"))

        reusable, partial, jobs = {}, {}, []
        for target in targets:
            row = rows.get(target.symbol)
            expected_dates = dates[target.market]
            if (row is not None and row.get("source_signature") == signatures[target.symbol]
                    and all(row.get(k) == v for k, v in vars(target).items())
                    and all(row.get(f"{tf}.expected_date") == date for tf, date in zip(TIMEFRAMES, expected_dates))
                    and all(row.get(f"{tf}.status") != "failed" for tf in TIMEFRAMES)):
                prepared = set(row.get("prepared_metrics", "").split())
                if row.get("rs_history_signature") != rs_signatures.get(target.market):
                    prepared.difference_update(RS_RATING_METRICS)
                    row = {**row, "prepared_metrics": " ".join(sorted(prepared))}
                if required <= prepared:
                    reusable[target.symbol] = row
                    continue
                partial[target.symbol] = row
            jobs.append(target)
        if (not jobs and settings_match and list(previous.index) == list(reusable)
                and all(required <= set(row.split()) for row in previous["prepared_metrics"])):
            # A checkpoint may contain newer values than the published snapshot.
            same_sources = all(previous.at[s, "source_signature"] == signatures[s] for s in reusable)
            same_selection = all(
                previous.at[t.symbol, "market"] == t.market
                and previous.at[t.symbol, "asset_type"] == t.asset_type
                and previous.at[t.symbol, "category"] == t.category for t in targets
            )
            if same_sources and same_selection and manifest["expected_dates"] == dates:
                if checkpoint.exists():
                    shutil.rmtree(checkpoint)
                return previous, manifest

        from threading import local
        thread = local()

        def calculate(target):
            if not hasattr(thread, "clock"):
                thread.clock = {}
            key = target.market if target.market in self.market_as_of else None
            if key not in thread.clock:
                thread.clock[key] = self._clock(key)
            saved = partial.get(target.symbol, {})
            prepared = set(saved.get("prepared_metrics", "").split())
            needed = tuple(metric for metric in definitions if metric.name not in prepared)
            updated = self._calculate(target, signatures[target.symbol], expected[target.market],
                                      needed, thread.clock[key], rs_inputs.get(target.market))
            return {**saved, **updated, "prepared_metrics": " ".join(sorted(prepared | required)),
                    "rs_history_signature": rs_signatures.get(target.market)}

        completed = {}
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for start in range(0, len(jobs), batch_size):
                batch = list(pool.map(calculate, jobs[start:start + batch_size]))
                atomic_parquet(pd.DataFrame(batch), checkpoint / f"{uuid4().hex}.parquet", index=False)
                completed.update((r["symbol"], r) for r in batch)
                if progress:
                    progress(f"Prepared {len(completed)}/{len(jobs)} symbols; reused {len(reusable)}")
        unstable = {symbol for symbol, signature in signatures.items() if source_signature(self.prices, symbol) != signature}
        if unstable:
            raise ValueError(f"Price sources changed for {len(unstable)} symbols during build; rerun to resume")

        rows = {**reusable, **completed}
        frame = pd.DataFrame([rows[t.symbol] for t in targets]).set_index("symbol")
        for name in names:
            if name not in frame:
                frame[name] = float("nan")
            frame[name] = pd.to_numeric(frame[name]).astype("float64")
        rs_rating = {"price_basis": "provider_close", "method": RS_METHOD, "markets": provenance,
                     "lookback_sessions": dict(zip(RS_LOOKBACKS, RS_WEIGHTS, strict=True))}
        return self._publish(frame, names, dates, checkpoint, rs_rating)

    def _publish(self, frame, names, dates, checkpoint, rs_rating):
        generation = uuid4().hex
        folder = self.root / "generations" / generation
        metadata = [column for column in frame if "." not in column]
        hashes = {}
        counts = {}
        for timeframe in TIMEFRAMES:
            columns = [column for column in frame if column.startswith(timeframe + ".")]
            columns = [c for c in columns if c in names or c.rsplit(".", 1)[1] in
                       {"expected_date", "date", "period", "bars", "usable_bars", "status", "history_gaps"}]
            path = folder / f"{timeframe}.parquet"
            selected = (metadata if timeframe == "daily" else []) + columns
            atomic_parquet(frame[selected].reset_index(), path, index=False)
            hashes[timeframe] = sha256(path)
            counts[timeframe] = frame[f"{timeframe}.status"].value_counts().to_dict()
        manifest = {
            "generation": generation, "metric_version": METRIC_VERSION, "metrics": names,
            "price_basis": self.config.price_basis, "as_of": self.now.isoformat(), "built_at": utc_timestamp().isoformat(),
            "expected_dates": dates, "symbols": len(frame), "sha256": hashes, "coverage": counts,
            "close_delay_minutes": self.config.close_delay_minutes,
            "availability": {name: int(frame[name].notna().sum()) for name in names},
            "rs_rating": rs_rating,
        }
        atomic_json(folder / "manifest.json", manifest)
        tables = [folder / f"{timeframe}.parquet" for timeframe in TIMEFRAMES]
        # Use the project catalogue for published tables. Fixture caches outside
        # the project keep their checksums in the generation manifest alone.
        from .paths import PROJECT_DIR

        if folder.resolve().is_relative_to(PROJECT_DIR):
            consolidate_assets(paths=tables)
            audit = audit_assets(paths=tables)
            if audit["errors"]:
                raise ValueError(f"Metrics asset audit failed: {audit['errors'][0]}")
        atomic_json(self.root / "latest.json", {"generation": generation})
        if checkpoint.exists():
            shutil.rmtree(checkpoint)
        return self.load()
