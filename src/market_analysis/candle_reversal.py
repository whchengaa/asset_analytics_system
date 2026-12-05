"""Screen consecutive cached sessions for a flat or declining base followed by green candles."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, asdict, replace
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
from .paths import PROJECT_DIR, project_output, run_root
from .storage import atomic_csv
from .utils import atomic_json

CANDLE_GROUPS = {"A": (10, 7), "B": (20, 13), "C": (30, 20)}
UNCLASSIFIED = "Unclassified"
MATCH_COLUMNS = (
    "market", "group", "sector", "sector_source", "symbol", "name", "currency", "session", "setup",
    "base_start", "base_end", "base_open", "base_close", "base_change", "base_range", "red_days",
    "rise_start", "rise_end", "green_days", "rise_sessions", "rise_minimum", "rise_change",
    "close", "five_day_high", "five_day_low", "median_turnover",
)


@dataclass(frozen=True)
class CandleReversalSettings:
    setup_sessions: int = 10
    sector_snapshot: str | None = None

    @classmethod
    def from_config(cls, raw):
        if not isinstance(raw, dict) or set(raw) - {"setup_sessions", "sector_snapshot"}:
            raise ValueError("Use setup_sessions and an optional sector_snapshot in [candle_reversal]")
        sessions = raw.get("setup_sessions", 10)
        snapshot = raw.get("sector_snapshot")
        if type(sessions) is not int or sessions < 1:
            raise ValueError("candle_reversal.setup_sessions must be a positive integer")
        if snapshot is not None and (not isinstance(snapshot, str) or not snapshot.strip()):
            raise ValueError("candle_reversal.sector_snapshot must be a nonempty project path")
        return cls(sessions, snapshot)


def scan_candle_reversals(bars, setup_sessions, *, groups=CANDLE_GROUPS):
    """Return matches and evaluated groups. Each base ends just before its rising window."""
    frame = bars.tail(setup_sessions + max(period for period, _ in groups.values()))
    ohlc = frame[["Open", "High", "Low", "Close"]].to_numpy(dtype=float)
    valid = (np.isfinite(ohlc) & (ohlc > 0)).all(axis=1)
    matches, evaluated = [], []
    for group, (period, minimum) in groups.items():
        needed = setup_sessions + period
        if len(frame) < needed or not valid[-needed:].all():
            continue
        evaluated.append(group)
        base = ohlc[-needed:-period]
        rise = ohlc[-period:]
        green = int(np.count_nonzero(rise[:, 3] > rise[:, 0]))
        if green < minimum:
            continue
        first_open, last_close = base[0, 0], base[-1, 3]
        highest, lowest = base[:, 1].max(), base[:, 2].min()
        red = int(np.count_nonzero(base[:, 3] < base[:, 0]))
        if red * 2 >= setup_sessions and last_close <= first_open * .90:
            setup = "Downtrend"
        elif first_open * .95 <= last_close <= first_open * 1.05 and highest <= lowest * 1.10:
            setup = "Flat"
        else:
            continue

        turnover = frame["Volume"].iloc[-period:].to_numpy(dtype=float) * rise[:, 3]
        turnover = turnover[np.isfinite(turnover) & (turnover >= 0)]
        def date(index):
            return frame.index[index].date().isoformat()

        matches.append({
            "group": group, "setup": setup, "base_start": date(-needed), "base_end": date(-period - 1),
            "base_open": float(first_open), "base_close": float(last_close),
            "base_change": float(last_close / first_open - 1), "base_range": float(highest / lowest - 1),
            "red_days": red, "rise_start": date(-period), "rise_end": date(-1), "green_days": green,
            "rise_sessions": period, "rise_minimum": minimum, "rise_change": float(rise[-1, 3] / rise[0, 0] - 1),
            "close": float(rise[-1, 3]), "five_day_high": float(rise[-5:, 1].max()),
            "five_day_low": float(rise[-5:, 2].min()),
            "median_turnover": float(np.median(turnover)) if len(turnover) else None,
        })
    return matches, evaluated


def _sector_snapshot(path, as_of):
    if path is None:
        return {}, None
    source = project_output(path)
    if not source.is_file():
        return {}, None
    data = json.loads(source.read_text())
    if utc_timestamp(data["available_at"]) > as_of:
        return {}, None
    return data, {"source": data["source"], "path": str(source), "sha256": sha256(source),
                  "url": data.get("url")}


def run_candle_reversal_screen(screen, universe, config, *, symbol=None, workers=2):
    from .discovery.inputs import classifications
    from .discovery.settings import load_settings

    settings = screen.candle_reversal
    as_of = utc_timestamp(config.as_of)
    config = replace(config, price_basis="provider_close")
    store = CacheStore(config)
    clock = MarketClock(as_of, "2000-01-01", config.close_delay_minutes)
    expected = {market: clock.latest_completed(market) for market in screen.markets}
    targets = {}
    for row in universe:
        ticker = row["symbol"].strip().upper()
        market, kind = row.get("market"), row.get("asset_type")
        if market not in (None, *expected) or kind not in (None, "stock", "equity"):
            continue
        if not SYMBOL.fullmatch(ticker):
            raise ValueError(f"Invalid symbol: {ticker!r}")
        targets.setdefault(ticker, market)
    if not targets or (symbol is not None and symbol not in targets):
        raise ValueError("No selected stock in the requested universe")
    thread = local()
    discovery = load_settings()

    def read(ticker):
        row = {"symbol": ticker, "market": targets[ticker], "session": None, "result": "unresolved",
               "reason": None, "contiguous_sessions": 0, "evaluated_groups": "", "source_sha256": None}
        if not hasattr(thread, "clock"):
            thread.clock = MarketClock(as_of, "2000-01-01", config.close_delay_minutes)
        try:
            item = cached_instrument(ticker, store)
            if item is None:
                return {**row, "reason": "missing_prices"}, [], None
            if (item.symbol != ticker or item.market not in expected or item.asset_type not in {"equity", "stock"}
                    or targets[ticker] not in (None, item.market)):
                return {**row, "reason": "cached_identity_mismatch"}, [], None
            row["market"] = item.market
            latest = expected[item.market]
            history = daily_prices(store, thread.clock, item, latest, contiguous=False)
            bars, gaps = history.bars, history.gaps
        except (OSError, ValueError, TypeError, KeyError) as error:
            return {**row, "reason": f"cache_error: {error}"}, [], None
        if bars.empty:
            return {**row, "reason": "missing_prices"}, [], None
        row.update(session=bars.index[-1].date().isoformat(), source_sha256=history.digest, source_identity=item.frozen_identity(),
                      source_observed_at=history.observed_at)
        if bars.index[-1] != latest:
            return {**row, "reason": "stale_prices"}, [], None
        if len(gaps):
            bars = bars.loc[bars.index > gaps[-1]]
        matches, evaluated = scan_candle_reversals(bars, settings.setup_sessions)
        row.update(contiguous_sessions=len(bars), evaluated_groups="".join(evaluated))
        if not evaluated:
            return {**row, "reason": "insufficient_contiguous_ohlc"}, [], None
        row.update(result="passed" if matches else "failed", reason="match" if matches else "no_match")
        for match in matches:
            match.update(market=item.market, symbol=ticker, name=item.name, currency=item.currency, session=row["session"])
        return row, matches, item if matches else None

    snapshot, provenance = _sector_snapshot(settings.sector_snapshot, as_of)

    def classify(matches, item):
        sector = snapshot.get("sectors", {}).get(item.symbol)
        source = snapshot.get("sector_sources", {}).get(item.symbol, snapshot.get("source")) if sector else None
        name = snapshot.get("names", {}).get(item.symbol, item.name)
        if not sector:
            try:
                info, _, _ = classifications(discovery, item, as_of, archived_cap={})
                sector = info["sector"]
                source = info.get("classification_source")
            except (OSError, ValueError, KeyError, TypeError):
                sector = None
        for match in matches:
            match.update(name=name, sector=sector if sector and sector != "unknown" else UNCLASSIFIED,
                         sector_source=source if sector and sector != "unknown" else None)

    if symbol is not None:
        row, matches, item = read(symbol)
        if item:
            classify(matches, item)
        print(json.dumps({"result": row, "matches": matches}, indent=2))
        return

    print(f"Screening {len(targets):,} stocks across {', '.join(expected)}", file=sys.stderr, flush=True)
    results, matches = [], []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for index, (row, found, item) in enumerate(pool.map(read, sorted(targets)), 1):
            results.append(row)
            if item:
                classify(found, item)
                matches.extend(found)
            if index % 2000 == 0:
                print(f"Screened {index:,}/{len(targets):,}", file=sys.stderr, flush=True)
    matches.sort(key=lambda row: (screen.markets.index(row["market"]), row["group"], row["sector"] == UNCLASSIFIED,
                                  row["sector"], -(row["median_turnover"] or 0), row["symbol"]))
    scope = {}
    for market in expected:
        market_rows = [row for row in results if row["market"] == market]
        market_matches = [row for row in matches if row["market"] == market]
        scope[market] = {
            "results": dict(Counter(row["result"] for row in market_rows)),
            "reasons": dict(Counter(row["reason"] for row in market_rows)),
            "evaluated": {key: sum(key in row["evaluated_groups"] for row in market_rows) for key in CANDLE_GROUPS},
            "matches": dict(Counter(row["group"] for row in market_matches)),
            "unique": len({row["symbol"] for row in market_matches}),
            "unclassified": len({row["symbol"] for row in market_matches if row["sector"] == UNCLASSIFIED}),
        }
    parent = run_root("screens", PROJECT_DIR)
    parent.mkdir(parents=True, exist_ok=True)
    destination = parent / f"{utc_timestamp():%Y%m%dT%H%M%S%fZ}_{screen.name}_{uuid4().hex[:8]}"
    with TemporaryDirectory(dir=parent, prefix=".candle-reversal-") as temporary:
        staging = Path(temporary)
        atomic_csv(pd.DataFrame(results), staging / "results.csv", index=False)
        atomic_csv(pd.DataFrame(matches, columns=MATCH_COLUMNS), staging / "matches.csv", index=False)
        payload = {"screen": screen.raw, "settings": asdict(settings), "as_of": as_of.isoformat(),
                   "expected_dates": {market: date.date().isoformat() for market, date in expected.items()},
                   "price_basis": config.price_basis, "scope": scope, "groups": CANDLE_GROUPS,
                   "sector_snapshot": provenance, "returned": len(matches),
                   "output_sha256": {file.name: sha256(file) for file in staging.iterdir()}}
        atomic_json(staging / "run.json", payload)
        os.rename(staging, destination)
    print(json.dumps({"output": str(destination), "scope": scope, "returned": len(matches)}, indent=2))
