"""Incremental updates, completed-session screening and report orchestration."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import hashlib
import random
import time
from typing import Callable
import numpy as np
import pandas as pd
from filelock import FileLock
from .constants import EXTENDED_BAR_INTERVAL, ordered_instruments
from .calendars import MarketClock, utc_timestamp
from .cache import CacheStore
from .provider import YahooProvider
from .network import DownloadPaused
from .storage import atomic_csv
from .utils import atomic_json
from .prices import (
    covered_price_bars,
    normalise_daily,
    repair_split_prices,
    merge_daily,
    adjustment_changed,
    price_frame,
    add_indicators,
    distance_percent,
    hk_close_range_dates,
    HK_CLOSE_RULE_SOURCE,
)


@dataclass
class FetchRequest:
    symbol: str
    start: pd.Timestamp
    end: pd.Timestamp
    kind: str


class MarketReport:
    def __init__(self, config, instruments, provider=None, progress: Callable[[str], None] | None = print):
        self.config = config
        self.instruments = ordered_instruments(instruments)
        if not self.instruments or len({i.symbol for i in self.instruments}) != len(self.instruments):
            raise ValueError("Supply a non-empty watchlist with unique symbols.")
        self.by_symbol = {item.symbol: item for item in self.instruments}
        self.now = utc_timestamp(config.as_of)
        self.required_start = config.history_start(self.now)
        self.clock = MarketClock(self.now, self.required_start, config.close_delay_minutes)
        self.cache = CacheStore(config)
        self.provider = provider
        self.progress = progress or (lambda message: None)
        self.frames, self.metadata, self.records, self._computed = {}, {}, {}, {}
        self._valuations = None
        self.extended_quotes = {}

    def _fetch(self, requests):
        """Retry only missing/invalid symbols; one bounded yfinance pool per batch."""
        output, errors = {}, {}
        groups = defaultdict(list)
        for request in requests:
            start = None if request.kind == "maximum_history" else request.start
            groups[(start, request.end)].append(request.symbol)
        if requests and self.provider is None:
            self.provider = YahooProvider(self.config)
        for (start, end), symbols in groups.items():
            for offset in range(0, len(symbols), self.config.download_batch_size):
                pending = symbols[offset : offset + self.config.download_batch_size]
                window = "maximum daily history" if start is None else f"{start.date()} to {end.date()} (end exclusive)"
                self.progress(f"Fetching {len(pending)} symbol(s): {window}")
                for attempt in range(self.config.max_attempts):
                    try:
                        downloaded = (
                            self.provider.fetch_max_daily(pending) if start is None
                            else self.provider.fetch(pending, start, end)
                        )
                    except DownloadPaused:
                        raise
                    except Exception as exc:
                        downloaded = {}
                        for symbol in pending:
                            errors[symbol] = f"{type(exc).__name__}: {exc}"
                    remaining, action_captures = [], []
                    for symbol in pending:
                        try:
                            if symbol not in downloaded:
                                raise ValueError(
                                    "No prices returned; check symbol, availability or rate limiting."
                                )
                            latest = self.clock.latest_completed(self.by_symbol[symbol].market)
                            source = downloaded[symbol]
                            dates = pd.DatetimeIndex(source.index)
                            if dates.tz is not None:
                                dates = dates.tz_convert(self.by_symbol[symbol].timezone).tz_localize(None)
                            dates = dates.normalize()
                            in_window = (dates < end) & (dates <= latest)
                            if start is not None:
                                in_window &= dates >= start
                            completed = source.loc[in_window]
                            item = self.by_symbol[symbol]
                            if item.asset_type == "etf" and "Capital Gains" in completed and isinstance(
                                self.provider, YahooProvider
                            ):
                                from .fundamentals.research import record_actions

                                capture = record_actions(self.config.cache_dir, completed, item, utc_timestamp())
                                if capture:
                                    action_captures.append(capture)
                            if self.config.quarantine_invalid_rows:
                                frame, rejected = normalise_daily(
                                    completed, self.by_symbol[symbol], quarantine=True
                                )
                                if not rejected.empty:
                                    self._quarantine(symbol, source, rejected)
                            else:
                                frame = normalise_daily(completed, self.by_symbol[symbol])
                            frame = frame.loc[(frame.index < end) & (frame.index <= latest)]
                            if start is not None:
                                frame = frame.loc[frame.index >= start]
                            if frame.empty:
                                raise ValueError("No completed daily bars returned in the requested range.")
                            output[symbol] = frame
                            errors.pop(symbol, None)
                        except Exception as exc:
                            errors[symbol] = f"{type(exc).__name__}: {exc}"
                            discard = getattr(self.provider, "discard_prefetched_history", None)
                            if discard:
                                discard(symbol)
                            remaining.append(symbol)
                    if action_captures:
                        from .fundamentals.store import Store

                        Store(self.config.cache_dir).publish("daily-price-actions", action_captures)
                    pending = remaining
                    if not pending:
                        break
                    if attempt + 1 < self.config.max_attempts:
                        delay = self.config.retry_delay * 2**attempt
                        self.progress(f"Retrying {', '.join(pending)} after {delay:.0f}s")
                        time.sleep(delay + (random.random() if delay else 0))
        return output, errors

    def _quarantine(self, symbol, source, rejected):
        """Retain raw values; excluded observations never enter the active cache."""
        captured = utc_timestamp()
        folder = self.config.cache_dir / "yahoo/quarantine" / symbol / captured.strftime("%Y%m%dT%H%M%S%fZ")
        atomic_csv(source, folder / "provider_response.csv", index_label="Date", float_format="%.17g")
        atomic_csv(rejected, folder / "rejected_rows.csv", index_label="Date", float_format="%.17g")
        quality = {
            "symbol": symbol,
            "captured_at": captured.isoformat(),
            "rows": len(rejected),
            "dates": [str(date.date()) for date in rejected.index],
            "reasons": rejected["Validation errors"].to_dict(),
            "raw_source": str(folder / "provider_response.csv"),
            "rejected_rows": str(folder / "rejected_rows.csv"),
            "quality_report": str(folder / "quality.json"),
            "disposition": "Excluded from active cache; original prices retained, never corrected or filled",
        }
        provenance = getattr(self.provider, "input_provenance", None)
        if callable(provenance):
            quality["input_provenance"] = provenance(symbol)
        # JSON keys must be strings; source CSVs retain exact numeric values.
        quality["reasons"] = {str(key.date()): value for key, value in quality["reasons"].items()}
        atomic_json(folder / "quality.json", quality)
        record = self.records[symbol]
        record["Quarantined dates"] = sorted(set(record.get("Quarantined dates", [])) | set(quality["dates"]))
        record["Quarantined rows"] = len(record["Quarantined dates"])
        record.setdefault("Quarantine sources", []).append(str(folder / "quality.json"))
        self.metadata.setdefault(symbol, {}).setdefault("quarantine_history", []).append(quality)

    def _restore_quarantine(self, symbol, frame, latest):
        """Warnings describe still-missing observations in this analysis window."""
        record = self.records[symbol]
        for key in ("Quarantined dates", "Quarantined rows", "Quarantine sources"):
            record.pop(key, None)
        dates, sources = set(), []
        for capture in self.metadata.get(symbol, {}).get("quarantine_history", []):
            unresolved = {
                date
                for date in capture.get("dates", [])
                if pd.Timestamp(date) <= latest
                and (self.config.maximum_history or pd.Timestamp(date) >= self.required_start)
                and pd.Timestamp(date) not in frame.index
            }
            if unresolved:
                dates.update(unresolved)
                source = capture.get("quality_report") or capture.get("rejected_rows")
                if source and source not in sources:
                    sources.append(source)
        if dates:
            record.update(
                {
                    "Quarantined dates": sorted(dates),
                    "Quarantined rows": len(dates),
                    "Quarantine sources": sources,
                }
            )

    def update(self):
        self.frames, self.metadata, self.records, self._computed = {}, {}, {}, {}
        if self.config.data_mode == "cache_only":
            self._update_locked()
        else:
            self.config.cache_dir.mkdir(parents=True, exist_ok=True)
            with FileLock(str(self.config.cache_dir / ".update.lock"), timeout=1):
                self._update_locked()
        self.update_extended_quotes()
        status = self.status()
        self.progress(
            f"Processed {len(status)} symbol(s): "
            + ", ".join(f"{value} {key}" for key, value in status["Status"].value_counts().items())
        )
        return status

    def update_extended_quotes(self):
        """Load extended prices from intraday bars without changing daily history."""
        self.extended_quotes = {}
        if (
            not self.config.extended_quotes
            or self.config.data_mode == "cache_only"
            or self.config.as_of is not None
        ):
            return
        symbols = [
            item.symbol for item in self.instruments if item.market == "US" and item.symbol in self.frames
        ]
        if not symbols:
            return
        window = self.clock.us_extended_window()
        if window is None:
            return
        if self.provider is None:
            self.provider = YahooProvider(self.config)
        fetch = getattr(self.provider, "fetch_extended", None)
        if fetch is None:
            return
        session, start, end = window
        oldest = self.now - pd.Timedelta(days=4)
        bar_length = pd.Timedelta(EXTENDED_BAR_INTERVAL)
        batch_size = self.config.download_batch_size
        self.progress(f"Fetching {session.lower()}-market bars for {len(symbols)} US symbol(s)")
        for offset in range(0, len(symbols), batch_size):
            batch = symbols[offset : offset + batch_size]
            try:
                frames = fetch(batch)
            except Exception as exc:
                for symbol in batch:
                    self.records[symbol]["Extended quote note"] = f"{type(exc).__name__}: {exc}"
                continue
            for symbol in batch:
                record = self.records[symbol]
                bars = frames.get(symbol)
                if bars is None or bars.empty or "Close" not in bars:
                    record["Extended quote note"] = "Provider returned no intraday bars."
                    continue
                if not isinstance(bars.index, pd.DatetimeIndex) or bars.index.tz is None:
                    record["Extended quote note"] = "Intraday bars lack timezone information."
                    continue
                close = pd.to_numeric(bars["Close"], errors="coerce").tz_convert("UTC")
                stamps = close.index
                # Yahoo can append a live point between five-minute boundaries.
                close = close.loc[
                    (stamps >= start)
                    & (stamps > oldest)
                    & (stamps < end)
                    & (stamps.floor(bar_length) == stamps)
                    & (stamps + bar_length <= self.now)
                    & np.isfinite(close)
                    & (close > 0)
                ].sort_index()
                if close.empty:
                    record["Extended quote note"] = (
                        f"No completed {session.lower()}-market bars in the selected session."
                    )
                    continue
                # The current quote is already in current price units. A previous
                # day's dividend adjustment factor does not apply to it.
                price, stamp = float(close.iloc[-1]), close.index[-1]
                self.extended_quotes[symbol] = {"price": price, "time": stamp, "session": session}
                record["Extended session"] = session
                record["Extended price"] = price
                record["Extended time"] = stamp.isoformat()

    def _update_locked(self):
        requests = []
        for item in self.instruments:
            record = {
                "Symbol": item.symbol,
                "Market": item.market,
                "Action": "cache",
                "Status": "failed",
                "Latest date": None,
                "Expected date": None,
                "Rows": 0,
                "Notes": "",
            }
            self.records[item.symbol] = record
            if item.metadata_error:
                record["Notes"] = "Instrument metadata unavailable: " + item.metadata_error
                continue
            try:
                latest = self.clock.latest_completed(item.market)
                record["Expected date"] = str(latest.date())
                try:
                    old, metadata = self.cache.load(item)
                except Exception:
                    if self.config.data_mode != "full_refresh" and not self.config.maximum_history:
                        raise
                    old, metadata = None, {}
                cached_splits = []
                if old is not None:
                    # An as_of run cannot consume cached future observations.
                    available = old.loc[old.index <= latest]
                    if not available.empty:
                        available, cached_splits = repair_split_prices(available)
                        self.frames[item.symbol] = available
                        if cached_splits:
                            record["Split repair"] = "Rescaled cached history around " + ", ".join(
                                cached_splits
                            )
                    self.metadata[item.symbol] = metadata
                if self.config.data_mode == "cache_only":
                    if item.symbol not in self.frames:
                        record["Notes"] = "No usable cached prices; cache_only does not access the network."
                    continue
                # Historical analysis is deliberately read-only to the persistent cache.
                if old is not None and old.index.max() > latest:
                    record["Notes"] = "Historical as_of: using available cache without modifying future data."
                    continue
                requested = pd.Timestamp(metadata.get("history_checked_start", "2100-01-01"))
                full_at = metadata.get("last_full_refresh")
                stagger = (
                    int(hashlib.sha256(item.symbol.encode()).hexdigest()[:8], 16) % 30
                    if self.config.stagger_full_refresh
                    else 0
                )
                check_clock = utc_timestamp() if metadata.get("observed_at") else self.now
                due = full_at is None or check_clock - utc_timestamp(full_at) >= pd.Timedelta(
                    days=self.config.full_refresh_days + stagger
                )
                end = latest + pd.Timedelta(days=1)
                if self.config.maximum_history:
                    start, kind = self.required_start, "maximum_history"
                elif old is None or self.config.data_mode == "full_refresh" or due:
                    start = (
                        min(self.required_start, old.index.min()) if old is not None else self.required_start
                    )
                    kind = "initial" if old is None else "full_refresh"
                elif cached_splits:
                    start, kind = min(self.required_start, old.index.min()), "adjustment_refresh"
                elif self.required_start < requested and not metadata.get("maximum_history_checked_at"):
                    start, kind = self.required_start, "backfill"
                    end = min(end, old.index.min() + pd.Timedelta(days=self.config.overlap_days + 1))
                elif old.index.max() < latest:
                    checked = metadata.get("last_check_at")
                    through = metadata.get("last_check_through_session")
                    covered = through is None or pd.Timestamp(through) >= latest
                    if covered and checked and pd.Timedelta(0) <= check_clock - utc_timestamp(checked) < pd.Timedelta(
                        minutes=self.config.retry_stale_minutes
                    ):
                        record["Notes"] = "Cached prices are stale; waiting for retry cooldown."
                        continue
                    start, kind = old.index.max() - pd.Timedelta(days=self.config.overlap_days), "incremental"
                else:
                    continue
                record["Action"] = kind
                requests.append(FetchRequest(item.symbol, start, end, kind))
            except Exception as exc:
                record["Notes"] = f"{type(exc).__name__}: {exc}"

        self._process_requests(requests)
        # Earlier backfills and missing tail data can coexist. Fetch each missing
        # segment with overlap instead of downloading the entire cached middle.
        tails = []
        for request in requests:
            symbol = request.symbol
            if (
                request.kind != "backfill"
                or symbol not in self.frames
                or self.records[symbol].get("Refresh failed")
            ):
                continue
            latest = self.clock.latest_completed(self.by_symbol[symbol].market)
            if self.frames[symbol].index.max() < latest:
                self.records[symbol]["Action"] = "backfill+incremental"
                tails.append(
                    FetchRequest(
                        symbol,
                        self.frames[symbol].index.max() - pd.Timedelta(days=self.config.overlap_days),
                        latest + pd.Timedelta(days=1),
                        "incremental",
                    )
                )
        self._process_requests(tails)
        if self.config.maximum_history:
            first_dates = {}
            for symbol, frame in self.frames.items():
                market = self.by_symbol[symbol].market
                first = frame.index.min()
                first_dates[market] = min(first_dates.get(market, first), first)
            for market, first in first_dates.items():
                self.clock.schedule(market, self.clock.session_coverage_start(market, first))
        for item in self.instruments:
            self._finish_record(item)

    def _process_requests(self, requests):
        for offset in range(0, len(requests), self.config.download_batch_size):
            self._process_batch(requests[offset : offset + self.config.download_batch_size])

    def _process_batch(self, requests):
        downloaded, errors = self._fetch(requests)
        rebases = []
        for request in requests:
            symbol = request.symbol
            if symbol not in downloaded:
                self.records[symbol]["Notes"] = errors.get(symbol, "Download failed.")
                if symbol in self.frames:
                    self.records[symbol]["Refresh failed"] = True
                continue
            new, old = downloaded[symbol], self.frames.get(symbol)
            if request.kind in {"incremental", "backfill"} and old is not None:
                if adjustment_changed(old, new, self.by_symbol[symbol]):
                    self.records[symbol]["Action"] = "adjustment_refresh"
                    rebases.append(
                        FetchRequest(
                            symbol,
                            min(old.index.min(), self.required_start),
                            max(
                                request.end,
                                self.clock.latest_completed(self.by_symbol[symbol].market)
                                + pd.Timedelta(days=1),
                            ),
                            "adjustment_refresh",
                        )
                    )
                    continue
            self._commit(request, new)
        refreshed, refresh_errors = self._fetch(rebases)
        for request in rebases:
            if request.symbol in refreshed:
                self._commit(request, refreshed[request.symbol])
            else:
                self.records[request.symbol]["Notes"] = (
                    "Adjustment refresh failed; retained consistent old cache. "
                    + refresh_errors.get(request.symbol, "")
                )
                self.records[request.symbol]["Refresh failed"] = True

    def _commit(self, request, new):
        symbol, item = request.symbol, self.by_symbol[request.symbol]
        old = self.frames.get(symbol)
        try:
            maximum = request.kind == "maximum_history"
            full = request.kind in {"initial", "full_refresh", "adjustment_refresh", "maximum_history"}
            retained_cached_rows = 0
            merged = new if full or old is None else merge_daily(old, new)
            if full and old is not None:
                if (
                    new.index.max() < old.index.max()
                    or new.index.min() > old.index.min()
                    or len(new) < len(old) * 0.95
                ):
                    if not maximum or not self._compatible_history_extension(old, new, item):
                        raise ValueError("Full refresh unexpectedly lost cached coverage; kept old cache.")
                    merged = merge_daily(new, old)
                    retained_cached_rows = len(old.index.difference(new.index))
            merged, splits = repair_split_prices(merged)
            metadata = dict(self.metadata.get(symbol, {}))
            provenance = getattr(self.provider, "input_provenance", None)
            if callable(provenance):
                metadata["last_input_provenance"] = provenance(symbol)
            else:
                metadata.pop("last_input_provenance", None)
            observed_start = new.index.min() if maximum else request.start
            checked_start = min(
                pd.Timestamp(metadata.get("history_checked_start", observed_start)), observed_start
            )
            metadata.update(
                requested_as_of=self.now.isoformat(), observed_at=utc_timestamp().isoformat(),
                last_check_through_session=str((request.end - pd.Timedelta(days=1)).date()),
                history_checked_start=str(checked_start.date())
            )
            metadata["last_check_at"] = metadata["observed_at"]
            close_dates = hk_close_range_dates(merged, item)
            if close_dates:
                metadata["hk_close_range_review"] = {
                    "dates": close_dates, "count": len(close_dates),
                    "source": HK_CLOSE_RULE_SOURCE,
                    "disposition": "Retained unchanged with warning: HKEX nominal-close rules permit differences from traded high/low; individual Yahoo observations are not independently verified",
                }
            else:
                metadata.pop("hk_close_range_review", None)
            if full:
                metadata["last_full_refresh"] = metadata["observed_at"]
            if maximum:
                metadata["maximum_history_checked_at"] = metadata["observed_at"]
                metadata["maximum_history_requested_as_of"] = self.now.isoformat()
                metadata["maximum_history_response"] = {
                    "period": "max", "interval": "1d", "completed_rows": len(new),
                    "first_date": str(new.index.min().date()), "last_date": str(new.index.max().date()),
                }
                if retained_cached_rows:
                    metadata["maximum_history_response"]["retained_cached_rows"] = retained_cached_rows
            metadata = self.cache.save(item, merged, metadata)
            self.frames[symbol], self.metadata[symbol] = merged, metadata
            record = self.records[symbol]
            if retained_cached_rows:
                record["Notes"] = f"Retained {retained_cached_rows} valid cached row(s) absent from maximum history"
            if splits:
                record["Split repair"] = "Rescaled downloaded history around " + ", ".join(splits)
            elif full and record.get("Split repair"):
                record["Split repair"] = "Replaced mixed-basis cache with refreshed provider history"
        except Exception as exc:
            self.records[symbol]["Notes"] = f"{type(exc).__name__}: {exc}"
            self.records[symbol]["Refresh failed"] = True

    @staticmethod
    def _compatible_history_extension(old, new, item):
        """Require additional dates and an unchanged price basis before merging."""
        return (
            not new.index.difference(old.index).empty
            and not new.index.intersection(old.index).empty
            and not adjustment_changed(old, new, item)
        )

    def _finish_record(self, item):
        record = self.records[item.symbol]
        frame = self.frames.get(item.symbol)
        if frame is None or frame.empty:
            record["Status"] = "failed"
            return
        latest = self.clock.latest_completed(item.market)
        self._restore_quarantine(item.symbol, frame, latest)
        record.update(
            {
                "Latest date": str(frame.index.max().date()),
                "Rows": len(frame),
                "Status": "fresh" if frame.index.max() >= latest else "stale",
            }
        )
        if record.get("Refresh failed"):
            record["Status"] = "stale"
        notes = [record["Notes"]] if record["Notes"] else []
        if item.metadata_note:
            notes.append(item.metadata_note)
        if record.get("Quarantined rows"):
            notes.append(
                f"Quarantined {record['Quarantined rows']} invalid provider row(s); raw values/reasons retained separately; historical coverage has gaps"
            )
        review_frame = frame if self.config.maximum_history else frame.loc[frame.index >= self.required_start]
        close_dates = hk_close_range_dates(review_frame, item)
        if close_dates:
            record["HK close outside traded range"] = len(close_dates)
            notes.append(
                f"{len(close_dates)} HK close(s) outside reported traded range; nominal-close rules permit this; raw values retained, individual bars unverified"
            )
        first = self.clock.session_coverage_start(item.market, frame.index.min())
        expected = self.clock.sessions(item.market, first, frame.index.max())
        gaps = expected.difference(frame.index)
        if len(gaps):
            notes.append(f"{len(gaps)} missing session(s), possibly suspensions or provider gaps")
        calendar_dates = frame.index[frame.index >= first]
        if len(calendar_dates) < len(frame):
            notes.append(f"{len(frame) - len(calendar_dates)} observation(s) predate exchange calendar coverage")
        off_calendar = calendar_dates.difference(expected)
        if len(off_calendar):
            notes.append(f"{len(off_calendar)} off-calendar observation(s)")
        if frame["Volume"].isna().any():
            notes.append("Some volume values unavailable")
        adjusted = frame["Adj Close"]
        if adjusted.pct_change(fill_method=None).abs().gt(0.5).any():
            notes.append("Adjusted daily move over 50%; review source data")
        record["Notes"] = "; ".join(notes)

    def status(self):
        return pd.DataFrame(list(self.records.values()))

    def bars(self, symbol, timeframe=None):
        timeframe = timeframe or self.config.timeframe
        if timeframe not in {"daily", "weekly"}:
            raise ValueError("Timeframe must be daily or weekly.")
        key = (symbol, timeframe)
        if key not in self._computed:
            raw = self.frames.get(symbol)
            if raw is None or raw.empty:
                return pd.DataFrame()
            def calculate():
                item = self.by_symbol[symbol]
                selected, gaps = covered_price_bars(raw, item, self.clock, self.config.price_basis, timeframe)
                if len(gaps) and not selected.empty:
                    segments = selected.groupby(gaps.searchsorted(selected.index), sort=False)
                    return pd.concat([add_indicators(block, self.config) for _, block in segments])
                return add_indicators(selected, self.config)

            if self.config.chart_series_cache:
                from .chart_series import load_or_calculate_series

                self._computed[key] = load_or_calculate_series(self, symbol, timeframe, calculate)
            else:
                self._computed[key] = calculate()
        return self._computed[key]

    def summary(self, timeframe=None):
        timeframe = timeframe or self.config.timeframe
        unit, rows = ("D" if timeframe == "daily" else "W"), []
        for item in self.instruments:
            row = {
                "Symbol": item.symbol,
                "Name": item.name,
                "Market": item.market,
                "Category": item.category,
                "Currency": item.currency,
                "Latest price": np.nan,
                "Price date": None,
                "MA date": None,
                "Status": self.records.get(item.symbol, {}).get("Status", "not loaded"),
                "Notes": self.records.get(item.symbol, {}).get("Notes", ""),
            }
            for window in self.config.ma_windows:
                row[f"vs {window}{unit} %"] = np.nan
            for weeks in (52, 13):
                row[f"{weeks}W high"], row[f"{weeks}W low"], row[f"{weeks}W coverage"] = (
                    np.nan,
                    np.nan,
                    "unavailable",
                )
            raw = self.frames.get(item.symbol)
            if raw is not None and not raw.empty:
                daily = price_frame(raw, self.config.price_basis)
                asof, price = daily.index[-1], float(daily["Close"].iloc[-1])
                row.update({"Latest price": price, "Price date": str(asof.date())})
                bars = self.bars(item.symbol, timeframe)
                if not bars.empty:
                    row["MA date"] = str(pd.Timestamp(bars["Source Date"].iloc[-1]).date())
                    missing = []
                    for window in self.config.ma_windows:
                        ma = bars[f"SMA_{window}"].iloc[-1]
                        row[f"vs {window}{unit} %"] = distance_percent(price, ma)
                        if pd.isna(ma):
                            missing.append(f"{window}{unit}")
                    if missing:
                        row["Notes"] = (
                            (row["Notes"] + "; " if row["Notes"] else "")
                            + "Insufficient history: "
                            + ", ".join(missing)
                        )
                else:
                    row["Notes"] = (row["Notes"] + "; " if row["Notes"] else "") + "No completed weekly bars"
                for weeks in (52, 13):
                    boundary = asof - pd.Timedelta(weeks=weeks)
                    prices = daily.loc[daily.index > boundary]
                    row[f"{weeks}W high"] = float(prices["High"].max())
                    row[f"{weeks}W low"] = float(prices["Low"].min())
                    expected = self.clock.sessions(item.market, boundary + pd.Timedelta(days=1), asof)
                    full = len(expected) > 0 and daily.index.min() <= expected[0]
                    gaps = expected.difference(daily.index) if full else []
                    row[f"{weeks}W coverage"] = (
                        "partial" if not full else ("gaps" if len(gaps) else "complete")
                    )
            rows.append(row)
        return pd.DataFrame(rows)

    def plot_stock(self, symbol, timeframe=None):
        from .charts import plot_stock

        return plot_stock(self, symbol, timeframe or self.config.timeframe)

    def update_valuations(self):
        """Refresh current fundamental snapshots; cache_only never uses the network."""
        from .valuations import load_valuations

        self._valuations = load_valuations(
            self.instruments, self.config, provider=self.provider, progress=self.progress
        )
        return self.valuations()

    def valuations(self):
        """Return all enabled instruments without fetching or applying preview filters."""
        from .valuations import valuation_table

        return valuation_table(self.instruments, self._valuations)

    def export(self):
        from .charts import export_report

        return export_report(self)
