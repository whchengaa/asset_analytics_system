"""Scan a saved stock and ETF universe for chart patterns from cached prices."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import local
from uuid import uuid4

import numpy as np
import pandas as pd

from .assets import sha256
from .cache import CacheStore
from .calendars import MarketClock, utc_timestamp
from .ingestion import cached_instrument
from .screen_history import SYMBOL, daily_prices
from .paths import PROJECT_DIR, run_root
from .patterns import (
    BREAKOUT_VOLUME_RATIO, MIN_PATTERN_BARS, PATTERN_HISTORY, PATTERN_MEASUREMENT_FIELDS, PATTERN_VERSION, STAGE_ORDER,
    pattern_asset_type, scan_patterns,
)
from .storage import atomic_csv
from .utils import atomic_json

CONTEXT_COLUMNS = ("symbol", "name", "asset_type", "session", "lag_sessions", "close", "source_sha256", "source_identity", "source_observed_at")
MATCH_COLUMNS = (
    *CONTEXT_COLUMNS, "kind", "stage", "setup_date", "start_date", "pivot_date", "pivot", "gap_pct",
    "floor_date", "floor", "quiet_ratio", "peak_dates", "trough_dates", "depths_pct",
    "breakout_date", "breakout_volume", "volume_confirmed",
    *PATTERN_MEASUREMENT_FIELDS,
)


def _selection(screen, rows, market):
    result = {}
    for row in rows:
        raw = row["symbol"]
        symbol = raw.strip().upper() if isinstance(raw, str) else ""
        if not SYMBOL.fullmatch(symbol):
            raise ValueError(f"Invalid symbol in pattern screen: {raw!r}")
        kind = pattern_asset_type(row.get("asset_type"))
        if row.get("market") not in (None, market) or (kind is not None and kind not in screen.asset_types):
            continue
        result.setdefault(symbol, kind)
    if not result:
        raise ValueError(f"No {market} instruments in the requested selection for {screen.name}")
    return dict(sorted(result.items()))


def _match_row(pattern, bars, context):
    def date(index):
        return bars.index[index].date().isoformat() if index is not None else None

    return {
        **{key: context[key] for key in CONTEXT_COLUMNS},
        "kind": pattern.kind, "stage": pattern.stage, "setup_date": date(pattern.setup_at),
        "start_date": date(pattern.peaks[0]), "pivot_date": date(pattern.pivot_at), "pivot": pattern.pivot,
        "gap_pct": 100 * (context["close"] / pattern.pivot - 1),
        "floor_date": date(pattern.support_at), "floor": float(bars["Low"].iloc[pattern.support_at]),
        "quiet_ratio": pattern.quiet_ratio,
        "peak_dates": json.dumps([date(i) for i in pattern.peaks]),
        "trough_dates": json.dumps([date(i) for i in pattern.troughs]),
        "depths_pct": json.dumps([100 * depth for depth in pattern.depths]),
        "breakout_date": date(pattern.breakout_at), "breakout_volume": pattern.breakout_volume,
        "volume_confirmed": pattern.volume_confirmed,
        **{field: getattr(pattern, field) for field in PATTERN_MEASUREMENT_FIELDS},
    }


def _complete_tail(bars, gaps):
    if len(gaps):
        bars = bars.loc[bars.index > gaps[-1]]
    bars = bars.tail(PATTERN_HISTORY)
    prices = bars[["High", "Low", "Close"]].to_numpy()
    volumes = bars["Volume"].to_numpy()
    invalid = np.flatnonzero(~((np.isfinite(prices) & (prices > 0)).all(axis=1)
                              & np.isfinite(volumes) & (volumes >= 0)))
    return bars.iloc[invalid[-1] + 1:] if len(invalid) else bars


def run_pattern_screen(screen, rows, config, *, symbol=None, workers=2):
    settings = screen.patterns
    if not 1 <= workers <= 4:
        raise ValueError("Use one to four metric workers")
    market = screen.markets[0]
    targets = _selection(screen, rows, market)
    if symbol is not None and symbol not in targets:
        raise ValueError(f"{symbol} is outside the supplied universe")
    now = utc_timestamp(config.as_of)
    clock = MarketClock(now, "2000-01-01", config.close_delay_minutes)
    expected = clock.latest_completed(market)
    sessions = clock.sessions(market, expected - pd.Timedelta(weeks=104), expected)
    cutoff_dates = {date: lag for lag, date in enumerate(reversed(sessions[-settings.max_lag_sessions - 1:]))}
    config = replace(config, price_basis="provider_close")
    store = CacheStore(config)
    thread = local()

    def read(symbol):
        result = {key: None for key in CONTEXT_COLUMNS}
        result.update(symbol=symbol, asset_type=targets[symbol], usable_sessions=0, result="unresolved",
                      reason=None, patterns_evaluated="", matches=0)
        if not hasattr(thread, "clock"):
            thread.clock = MarketClock(now, "2000-01-01", config.close_delay_minutes)
        try:
            item = cached_instrument(symbol, store)
            if item is None:
                return {**result, "reason": "missing_prices"}, []
            kind = pattern_asset_type(item.asset_type)
            if (item.symbol != symbol or item.market != market or kind not in screen.asset_types
                    or targets[symbol] not in (None, kind)):
                return {**result, "reason": "cached_identity_mismatch"}, []
            result["asset_type"] = kind
            history = daily_prices(store, thread.clock, item, expected, contiguous=False)
            bars, gaps = history.bars, history.gaps
        except (OSError, ValueError, KeyError, TypeError) as error:
            return {**result, "reason": f"cache_error: {error}"}, []
        if bars.empty:
            return {**result, "reason": "missing_prices"}, []
        latest = bars.index[-1]
        result.update(name=item.name, session=latest.date().isoformat(), lag_sessions=cutoff_dates.get(latest),
                      close=float(bars["Close"].iloc[-1]), source_sha256=history.digest, source_identity=item.frozen_identity(),
                      source_observed_at=history.observed_at)
        if latest not in cutoff_dates:
            return {**result, "reason": "stale_prices"}, []
        bars = _complete_tail(bars, gaps)
        result["usable_sessions"] = len(bars)
        covered = [kind for kind in settings.types if len(bars) >= MIN_PATTERN_BARS[kind]]
        if not covered:
            reason = "invalid_latest_bar" if bars.empty else "insufficient_contiguous_history"
            return {**result, "reason": reason}, []
        matches = [_match_row(pattern, bars, result) for pattern in scan_patterns(bars, settings)]
        result.update(result="passed" if matches else "failed", reason="pattern_match" if matches else "no_pattern",
                      patterns_evaluated=",".join(covered), matches=len(matches))
        return result, matches

    if symbol is not None:
        result, matches = read(symbol)
        print(json.dumps({"result": result, "matches": matches}, indent=2))
        return

    print(f"Screening {len(targets):,} {market} instruments through {expected:%Y-%m-%d}", file=sys.stderr, flush=True)
    results, matches = [], []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for index, (row, found) in enumerate(pool.map(read, targets), 1):
            results.append(row)
            matches.extend(found)
            if index % 2000 == 0:
                print(f"Screened {index:,}/{len(targets):,} cache entries", file=sys.stderr, flush=True)
    matches.sort(key=lambda row: (STAGE_ORDER[row["stage"]], row["lag_sessions"], abs(row["gap_pct"]), row["symbol"]))
    if screen.limit is not None:
        matches = matches[:screen.limit]
    parent = run_root("screens", PROJECT_DIR)
    parent.mkdir(parents=True, exist_ok=True)
    folder = parent / f"{utc_timestamp():%Y%m%dT%H%M%S%fZ}_{screen.name}_{uuid4().hex[:8]}"
    with TemporaryDirectory(dir=parent, prefix=".patterns-") as temporary:
        staging = Path(temporary)
        atomic_csv(pd.DataFrame(results), staging / "results.csv", index=False)
        atomic_csv(pd.DataFrame(matches, columns=MATCH_COLUMNS), staging / "matches.csv", index=False)
        payload = {
            "screen": screen.raw, "settings": asdict(settings), "market": market, "as_of": now.isoformat(),
            "expected_date": expected.date().isoformat(), "price_basis": config.price_basis,
            "cache_format": config.cache_format, "close_delay_minutes": config.close_delay_minutes,
            "pattern_version": PATTERN_VERSION, "breakout_volume_ratio": BREAKOUT_VOLUME_RATIO,
            "results": dict(Counter(r["result"] for r in results)),
            "results_by_asset_type": {
                kind: dict(Counter(row["result"] for row in results if (row["asset_type"] or "unknown") == kind))
                for kind in (*screen.asset_types, "unknown")
            },
            "reasons": dict(Counter(r["reason"] for r in results)),
            "price_sessions": dict(Counter(r["session"] for r in results if r["session"])),
            "evaluated_by_pattern": {
                kind: dict(Counter(row["asset_type"] for row in results if kind in row["patterns_evaluated"].split(",")))
                for kind in settings.types
            },
            "returned": len(matches),
            "matching_tickers": len({row["symbol"] for row in matches}),
            "patterns": dict(Counter(row["kind"] for row in matches)),
            "output_sha256": {p.name: sha256(p) for p in staging.iterdir()},
        }
        atomic_json(staging / "run.json", payload)
        os.rename(staging, folder)
    print(json.dumps({"output": str(folder), **payload["results"], "returned": len(matches),
                      "matching_tickers": payload["matching_tickers"], "patterns": payload["patterns"]}, indent=2))
