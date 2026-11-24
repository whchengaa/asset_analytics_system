"""Run a price-level screen against an arbitrary ticker selection."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import csv
from dataclasses import asdict, fields, replace
import json
import math
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import local
from uuid import uuid4

import pandas as pd

from .assets import sha256
from .cache import CacheStore
from .calendars import MarketClock, utc_timestamp
from .constants import MARKETS, YIELD_SYMBOLS
from .feature_cache import source_signature
from .ingestion import cached_instrument
from .levels import LEVEL_VERSION, PriceLevel, scan_levels
from .paths import PROJECT_DIR
from .prices import covered_price_bars, moving_average, repair_split_prices
from .storage import atomic_csv
from .utils import atomic_json
from .zones import PriceZone, ZONE_VERSION, scan_zones

SYMBOL = re.compile(r"[A-Z0-9^][A-Z0-9.^=\-]*")


def load_level_watchlist(path):
    """Preserve ticker strings and accept either a plain list or standard watchlist rows."""
    path = Path(path)
    if path.suffix.lower() == ".json":
        rows = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(rows, list):
            raise ValueError("A JSON watchlist must be an array of tickers or watchlist records")
        rows = [{"symbol": row} if isinstance(row, str) else row for row in rows]
        if any(not isinstance(row, dict) or "symbol" not in row for row in rows):
            raise ValueError("Each JSON watchlist item needs a ticker string or a symbol field")
        if any(type(row.get("enabled", True)) is not bool for row in rows):
            raise ValueError("JSON watchlist enabled values must be true or false")
        return [row for row in rows if row.get("enabled", True)]
    if path.suffix.lower() != ".csv":
        raise ValueError("Specify a JSON or CSV watchlist")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if "symbol" not in (reader.fieldnames or []):
            raise ValueError("A CSV watchlist requires a symbol column")
        rows = []
        for row in reader:
            enabled = (row.get("enabled") or "true").strip().lower()
            if enabled in {"false", "no", "0"}:
                continue
            if enabled not in {"true", "yes", "1"}:
                raise ValueError(f"Invalid enabled flag on CSV line {reader.line_num}")
            rows.append(row)
        return rows


def _selection(rows):
    deduplicated = {}
    requested = []
    for row in rows:
        raw = row["symbol"]
        requested.append(raw if isinstance(raw, str) else str(raw))
        symbol = raw.strip().upper() if isinstance(raw, str) else str(raw)
        valid = isinstance(raw, str) and bool(SYMBOL.fullmatch(symbol))
        deduplicated.setdefault((symbol, valid), {**row, "symbol": symbol, "valid": valid})
    if not deduplicated:
        raise ValueError("Supply at least one enabled ticker")
    return list(deduplicated.values()), requested


def _daily_prices(store, clock, item, expected):
    signature = source_signature(store, item.symbol)
    raw, metadata = store.load(item)
    if source_signature(store, item.symbol) != signature:
        raise ValueError("Cached prices changed while being read; rerun the screen")
    if raw is None:
        return pd.DataFrame(), pd.DatetimeIndex([]), None, 0
    raw = raw.loc[raw.index <= expected]
    if raw.empty:
        return raw, pd.DatetimeIndex([]), metadata["sha256"], 0
    repaired, _ = repair_split_prices(raw)
    bars, gaps = covered_price_bars(repaired, item, clock, store.config.price_basis, "daily")
    contiguous = bars.loc[bars.index > gaps[-1]] if len(gaps) else bars
    return contiguous, gaps, metadata["sha256"], len(bars)


def _zone_rank(distance, touch_count, last_touch):
    return distance, -touch_count, -int(last_touch.replace("-", ""))


def _scan_ticker(screen, target, store, clock, expected_dates, allow_stale):
    symbol = target["symbol"]
    row = {
        "symbol": symbol, "category": target.get("category") or ", ".join(target.get("groups", [])),
        "market": target.get("market") or None, "asset_type": target.get("asset_type") or None,
        "currency": None, "result": "unresolved", "reason": None, "price_status": None,
        "latest_date": None, "expected_date": None, "latest_close": None, "latest_atr": None,
        "source_sha256": None, "observed_sessions": 0, "contiguous_sessions": 0, "history_gaps": 0,
        "last_gap_date": None, "swing_scan_sessions": 0, "swing_coverage": "unavailable",
        "missing_smas": "", "near_support": False, "near_resistance": False, "matching_levels": 0,
        "nearest_kind": None, "nearest_side": None, "nearest_price": None, "nearest_swing_date": None,
        "nearest_distance_pct": None, "nearest_distance_atr": None,
    }
    settings = screen.levels
    if settings.zone:
        row.update(nearest_lower=None, nearest_upper=None, nearest_touch_count=None,
                   nearest_last_touch_date=None, nearest_price_relation=None)
    if not target["valid"]:
        return {**row, "reason": "invalid_symbol"}, []
    try:
        path, _ = store.paths(symbol)
        item = cached_instrument(symbol, store)
        if item is None:
            reason = "missing_cache_metadata" if path.exists() else "no_cached_prices"
            return {**row, "reason": reason, "price_status": "missing"}, []
        if item.symbol != symbol:
            return {**row, "reason": "cached_symbol_mismatch", "price_status": "failed"}, []
        asset_type = "stock" if item.asset_type == "equity" else item.asset_type
        row.update(market=item.market, asset_type=asset_type, currency=item.currency)
        if item.market not in MARKETS:
            return {**row, "reason": "unsupported_market"}, []
        if target.get("market") and target["market"].upper() != item.market:
            return {**row, "reason": "cached_market_mismatch"}, []
        if ((screen.markets and item.market not in screen.markets)
                or (screen.asset_types and asset_type not in screen.asset_types)):
            return {**row, "result": "excluded", "reason": "outside_screen_selection"}, []
        if item.market not in expected_dates:
            expected_dates[item.market] = clock.latest_completed(item.market)
        expected = expected_dates[item.market]
        row["expected_date"] = expected.date().isoformat()
        bars, gaps, digest, observed = _daily_prices(store, clock, item, expected)
        row.update(source_sha256=digest, observed_sessions=observed, contiguous_sessions=len(bars),
                   history_gaps=len(gaps), last_gap_date=gaps[-1].date().isoformat() if len(gaps) else None)
        if bars.empty:
            return {**row, "reason": "no_completed_bars", "price_status": "missing"}, []
        latest = bars.index[-1]
        close = float(bars["Close"].iloc[-1])
        price_status = "fresh" if latest == expected else "stale"
        row.update(latest_date=latest.date().isoformat(), latest_close=close, price_status=price_status)
        if not math.isfinite(close) or close <= 0:
            return {**row, "reason": "nonpositive_or_unavailable_close", "latest_close": None}, []
        scan = scan_zones if settings.zone else scan_levels
        levels, sessions, atr = scan(bars, settings)
    except (OSError, ValueError, KeyError, TypeError, OverflowError) as exc:
        return {**row, "reason": str(exc), "price_status": "failed"}, []

    minimum = settings.swing_after
    if settings.zone:
        minimum += (settings.zone.min_touches - 1) * settings.zone.separation_sessions
    coverage = "unavailable" if sessions <= minimum else (
        "full" if sessions == settings.lookback_sessions else "partial"
    )
    missing_smas = [level.kind for level in levels if level.price is None]
    eligible = price_status == "fresh" or allow_stale
    matches = [level for level in levels if level.matches and eligible]
    row.update(swing_scan_sessions=sessions, swing_coverage=coverage, latest_atr=atr,
               missing_smas=",".join(missing_smas), matching_levels=len(matches),
               near_support=any(level.side == "support" for level in matches),
               near_resistance=any(level.side == "resistance" for level in matches))
    if matches:
        if settings.zone:
            best = min(matches, key=lambda z: _zone_rank(z.distance_fraction, z.touch_count, z.last_touch_date))
            row.update(nearest_lower=best.lower, nearest_upper=best.upper, nearest_touch_count=best.touch_count,
                       nearest_last_touch_date=best.last_touch_date, nearest_price_relation=best.price_relation)
        else:
            best = min(matches, key=lambda level: (level.distance_fraction, level.kind, level.swing_date or ""))
        row.update(result="passed", nearest_kind=best.kind, nearest_side=best.side,
                   nearest_price=best.price, nearest_swing_date=getattr(best, "swing_date", None),
                   nearest_distance_pct=100 * best.distance_fraction, nearest_distance_atr=best.distance_atr)
    elif not eligible:
        row["reason"] = "stale_prices"
    elif coverage == "unavailable" or (missing_smas and settings.mode != "resistance"):
        row["reason"] = "insufficient_level_inputs"
    else:
        row.update(result="failed", reason="no_nearby_zone" if settings.zone else "no_nearby_level")

    evidence = []
    for level in levels:
        record = asdict(level)
        for key in tuple(record):
            if key.endswith("_fraction"):
                value = record.pop(key)
                record[key.replace("_fraction", "_pct")] = 100 * value if value is not None else None
        evidence.append({"symbol": symbol, **record, "matches": level.matches and eligible})
    return row, evidence


def _price_label(price):
    return f"{price:,.2f}" if price >= 1 else f"{price:.4g}"


def render_level_chart(folder, store, clock, row, levels, settings, *, pdf=None):
    """Draw every matched level from a screen and optionally add a vector PDF page."""
    from .charts import plot_research_period, plotting

    item = cached_instrument(row["symbol"], store)
    if item is None or item.symbol != row["symbol"]:
        raise ValueError(f"Cached identity changed before charting {row['symbol']}; rerun the screen")
    bars, _, digest, _ = _daily_prices(store, clock, item, pd.Timestamp(row["expected_date"]))
    if digest != row["source_sha256"]:
        raise ValueError(f"Cached prices changed before charting {row['symbol']}; rerun the screen")
    if bars.empty or bars.index[-1] != pd.Timestamp(row["latest_date"]):
        raise ValueError(f"Cached session differs from the screen result for {item.symbol}")
    bollinger_window = store.config.bb_window if store.config.show_bollinger else 1
    warmup = max(bollinger_window, max(settings.sma_windows, default=1)) - 1
    bars = bars.tail(settings.history_sessions + warmup).copy()
    overlays = []
    for window in settings.sma_windows:
        column = f"SMA_{window}"
        bars[column] = moving_average(bars["Close"], window)
        if bars[column].tail(settings.history_sessions).notna().any():
            overlays.append(column)
    dates = bars.index[-settings.history_sessions:]
    matches = [level for level in levels if level["matches"]]
    if settings.zone:
        matches.sort(key=lambda z: _zone_rank(z["distance_pct"], z["touch_count"], z["last_touch_date"]))
    else:
        matches.sort(key=lambda level: (level["distance_pct"], level["kind"], level["swing_date"] or ""))
    best = matches[0]
    markers = []
    if best.get("swing_date"):
        markers.append({"date": best["swing_date"], "kind": "reference",
                        "y": best["price"], "text": best["kind"].replace("_", " ")})
        confirmed = best["confirmed_date"]
        markers.append({"date": confirmed, "kind": "signal", "y": bars.at[confirmed, "Close"],
                        "text": "Level confirmed"})
    last_text = f'{best["distance_pct"]:.2f}% from {best["side"]}'
    if best.get("price_relation") == "inside":
        last_text = f'Inside {best["side"]} zone'
    markers.append({"date": row["latest_date"], "kind": "endpoint", "y": row["latest_close"], "text": last_text})
    unit = item.currency
    if item.symbol in YIELD_SYMBOLS:
        unit = "yield level"
    elif item.asset_type == "index":
        unit = "index points"
    price_levels = []
    for level in matches:
        if settings.zone:
            low, high, side = level["lower"], level["upper"], level["side"]
            bounds = f"{_price_label(low)}-{_price_label(high)}"
            price_levels.append({"price": (low + high) / 2, "side": side, "lower": low, "upper": high,
                                 "touches": level["touches"],
                                 "label": f'{side.capitalize()} {bounds}\n{level["touch_count"]} touches'})
            continue
        kind = level["kind"]
        label = f"{kind[4:]}D SMA" if kind.startswith("sma_") else kind.replace("_", " ").capitalize()
        price = level["price"]
        price_levels.append({"price": price, "side": level["side"], "label": f"{label}   {_price_label(price)}"})
    noun = "zone" if settings.zone else "level"
    request = {
        "symbol": item.symbol, "label": "Support and resistance", "id": "Daily chart",
        "timezone": item.timezone, "basis": store.config.price_basis, "unit": unit,
        "display_start": str(dates[0].date()), "display_end": row["latest_date"],
        "measurement_label": f'{len(matches)} matching {noun if len(matches) == 1 else noun + "s"}', "panels": [],
        "thresholds": [], "overlays": overlays, "markers": markers,
        "price_levels": price_levels,
    }
    figure = plot_research_period(bars, request, dates=dates, config=store.config)
    folder.mkdir(parents=True, exist_ok=True)
    try:
        figure.savefig(folder / f"{item.symbol}.png", dpi=150)
        if pdf is not None:
            pdf.savefig(figure)
    finally:
        plotting().close(figure)
    return replace(item, category=row["category"])


def run_level_screen(screen, rows, config, *, allow_stale=False, symbol=None, charts=0, workers=2):
    if charts < 0 or not 1 <= workers <= 4:
        raise ValueError("Charts must be nonnegative; use one to four metric workers")
    targets, requested = _selection(rows)
    if symbol is not None:
        targets = [target for target in targets if target["symbol"] == symbol]
        if not targets:
            raise ValueError(f"{symbol} is outside the supplied ticker selection")
    store = CacheStore(config)
    now = utc_timestamp(config.as_of)
    thread = local()

    def evaluate(target):
        if not hasattr(thread, "clock"):
            thread.clock = MarketClock(now, "2000-01-01", config.close_delay_minutes)
            thread.expected_dates = {}
        return _scan_ticker(screen, target, store, thread.clock, thread.expected_dates, allow_stale)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        scanned = list(pool.map(evaluate, targets))
    if symbol is not None:
        for row, levels in scanned:
            print(json.dumps({"settings": asdict(screen.levels), "result": row, "levels": levels}, indent=2))
        return

    def rank(pair):
        row, _ = pair
        distance = row["nearest_distance_pct"]
        if screen.levels.zone:
            return (*_zone_rank(distance, row["nearest_touch_count"], row["nearest_last_touch_date"]), row["symbol"])
        return distance, row["symbol"]

    matches = sorted((pair for pair in scanned if pair[0]["result"] == "passed"), key=rank)[:screen.limit]
    frame = pd.DataFrame([row for row, _ in scanned])
    record_type = PriceZone if screen.levels.zone else PriceLevel
    evidence_name = "zones.csv" if screen.levels.zone else "levels.csv"
    level_columns = [field.name.replace("_fraction", "_pct") for field in fields(record_type)]
    evidence = pd.DataFrame([level for _, levels in scanned for level in levels], columns=["symbol", *level_columns])
    if screen.levels.zone:
        evidence["touches"] = evidence["touches"].map(lambda entries: json.dumps(entries, separators=(",", ":")))
    matches_frame = pd.DataFrame([row for row, _ in matches], columns=frame.columns)
    parent = PROJECT_DIR / "output/research/screens"
    parent.mkdir(parents=True, exist_ok=True)
    name = re.sub(r"[^a-zA-Z0-9_-]", "_", screen.name)
    folder = parent / f"{utc_timestamp():%Y%m%dT%H%M%S%fZ}_{name}_{uuid4().hex[:8]}"
    with TemporaryDirectory(dir=parent, prefix=".levels-") as temporary:
        staging = Path(temporary)
        atomic_csv(frame, staging / "results.csv", index=False)
        atomic_csv(matches_frame, staging / "matches.csv", index=False)
        atomic_csv(evidence, staging / evidence_name, index=False)
        atomic_json(staging / "watchlist.json", [
            {"symbol": row["symbol"], "category": row["category"], "enabled": True} for row, _ in matches
        ])
        if charts and matches:
            clock = MarketClock(now, "2000-01-01", config.close_delay_minutes)
            for row, levels in matches[:charts]:
                render_level_chart(staging / "charts", store, clock, row, levels, screen.levels)
        counts = dict(Counter(frame.result))
        atomic_json(staging / "run.json", {
            "screen": screen.raw, "settings": asdict(screen.levels), "evidence_file": evidence_name,
            "algorithm_version": ZONE_VERSION if screen.levels.zone else LEVEL_VERSION,
            "as_of": now.isoformat(), "published_at": utc_timestamp().isoformat(),
            "price_basis": config.price_basis, "cache_format": config.cache_format, "allow_stale": allow_stale,
            "close_delay_minutes": config.close_delay_minutes, "requested_symbols": requested,
            "results": counts, "returned": len(matches),
            "output_sha256": {str(path.relative_to(staging)): sha256(path)
                              for path in sorted(staging.rglob("*")) if path.is_file()},
        })
        os.rename(staging, folder)
    print(json.dumps({"output": str(folder), **counts, "returned": len(matches)}, indent=2))
