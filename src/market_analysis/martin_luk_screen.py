"""Run the Martin Luk daily watchlist profile on a dated US equity universe."""

from argparse import ArgumentParser
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
import math
from pathlib import Path
import tomllib

import numpy as np
import pandas as pd

from .assets import sha256
from .cache import CacheStore
from .calendars import MarketClock, utc_timestamp
from .config import ReportConfig
from .discovery.inputs import classifications
from .discovery.settings import load_settings
from .paths import PROJECT_DIR, project_output
from .patterns import pattern_asset_type
from .prices import price_frame, weekly_bars
from .screen_history import TV_SECTORS, UNKNOWN, listing_snapshot, load_quotes, sector_order, verified_us_history
from .storage import atomic_csv
from .utils import atomic_json
from .valuations import positive_number

DEFAULT_PROFILE = PROJECT_DIR / "config/screens/us_martin_luk.toml"
EMA_WINDOWS = (9, 21, 50)

LUK_SECTIONS = {
    "common": ("min_price", "min_median_dollar_volume", "adr_sessions", "min_adr", "preferred_adr",
               "min_sessions", "trend_sessions", "min_directional_return", "touch_adr"),
    "long_pullback": ("high_sessions", "low_sessions", "min_drawdown", "max_drawdown",
                      "max_close_from_support_adr", "avwap_min_age", "avwap_max_age"),
    "long_breakout": ("base_sessions", "max_base_range", "max_base_range_adr", "max_recent_adr_ratio",
                      "max_distance_from_pivot_adr", "min_breakout_volume_ratio"),
    "short_bounce": ("break_window", "min_room_to_low_adr", "max_close_from_resistance_adr",
                     "min_completed_weeks"),
    "execution": ("max_stop", "max_stop_as_adr"),
}
LUK_COUNTS = {"break_window", "avwap_min_age", "avwap_max_age"}


def validate_profile(profile):
    for key, required in LUK_SECTIONS.items():
        values = profile.get(key)
        if not isinstance(values, dict) or set(values) != set(required):
            raise ValueError(f"Invalid Martin Luk section [{key}]")
        for name, value in values.items():
            count = name.endswith(("_sessions", "_weeks")) or name in LUK_COUNTS
            if (type(value) not in (int, float) or not math.isfinite(value) or value <= 0
                    or (count and type(value) is not int)):
                raise ValueError(f"Invalid Martin Luk setting {key}.{name}")
    return profile


def emas(close):
    return pd.DataFrame({
        period: close.ewm(span=period, adjust=False, min_periods=period).mean()
        for period in EMA_WINDOWS
    })


def _merge_quotes(paths, expected, clock):
    quotes, captures = {}, []
    for path in paths:
        snapshot, provenance = load_quotes(path, expected, clock.now, clock=clock)
        captures.append(provenance)
        for ticker, venues in snapshot.items():
            combined = quotes.setdefault(ticker, {})
            for venue, quote in venues.items():
                old = combined.get(venue, {})
                combined[venue] = {**quote, "bars": {**old.get("bars", {}), **quote["bars"]}}
    if any(a["captured_at"] >= b["captured_at"] for a, b in zip(captures, captures[1:])):
        raise ValueError("Supply supplemental captures from oldest to newest")
    return quotes, captures


def _swing_avwap(bars, before, settings):
    low = bars["Low"]
    pivot = low.eq(low.rolling(5, center=True).min())
    possible = low.index[pivot]
    eligible = possible.intersection(bars.index[-settings["avwap_max_age"]-1:-settings["avwap_min_age"]])
    eligible = eligible[eligible < before]
    if eligible.empty:
        return None, None
    anchor = eligible[-1]
    since = bars.loc[anchor:]
    volume = since["Volume"]
    typical = (since["High"] + since["Low"] + since["Close"]) / 3
    if volume.sum() <= 0:
        return None, None
    return float((typical * volume).sum() / volume.sum()), anchor


def _long_pullback(bars, e, close, adr, common, params):
    low = bars["Low"].iloc[-params["low_sessions"]:]
    swing_low = low.min()
    low_day = low.idxmin()
    lookback = bars.iloc[-params["high_sessions"]-1:-1]
    recent_high = lookback.loc[lookback.index < low_day, "High"].max()
    drawdown = 1 - swing_low / recent_high
    if not params["min_drawdown"] <= drawdown <= params["max_drawdown"]:
        return None
    levels = {"9 EMA": e[9], "21 EMA": e[21]}
    earlier = bars["High"].iloc[-26:-6].max()
    levels["Prior high"] = earlier
    avwap, anchor = _swing_avwap(bars, low_day, params)
    if avwap:
        levels["Anchored VWAP"] = avwap
    width = adr * common["touch_adr"]
    touches = [(tag, point) for tag, point in levels.items()
               if abs(swing_low / point - 1) <= width
               and 0 <= close / point - 1 <= adr * params["max_close_from_support_adr"]]
    if not touches:
        return None
    label, point = min(touches, key=lambda level: abs(swing_low / level[1] - 1))
    return {"setup": "Long pullback", "level_name": label, "level": float(point),
            "drawdown": float(drawdown), "evidence_date": str(low_day.date()),
            "anchor": str(anchor.date()) if label == "Anchored VWAP" else None,
            "confluence": ", ".join(name for name, _ in touches)}


def _long_breakout(bars, close, adr, params, ranges):
    n = params["base_sessions"]
    base = bars.iloc[-n-1:-1]
    pivot = base["High"].max()
    if (pivot / base["Low"].min() - 1 > min(params["max_base_range"], params["max_base_range_adr"] * adr)
            or ranges.iloc[-6:-1].mean() > adr * params["max_recent_adr_ratio"]
            or abs(close / pivot - 1) > adr * params["max_distance_from_pivot_adr"]):
        return None
    volume_ratio = bars["Volume"].iloc[-1] / bars["Volume"].iloc[-21:-1].median()
    if close > pivot and volume_ratio < params["min_breakout_volume_ratio"]:
        return None
    return {"setup": "Long breakout" if close > pivot else "Long breakout watch", "level_name": "Base high",
            "level": float(pivot), "volume_ratio": float(volume_ratio), "evidence_date": str(base["High"].idxmax().date())}


def _short_bounce(bars, close, adr, averages, item, clock, common, params):
    week = weekly_bars(bars, item, clock, require_coverage=True)
    if len(week) < params["min_completed_weeks"]:
        return None
    week9 = week["Close"].ewm(span=9, adjust=False, min_periods=9).mean()
    if week["Close"].iloc[-1] >= week9.iloc[-1] or week9.iloc[-1] >= week9.iloc[-2]:
        return None
    below = bars["Close"].lt(averages[9])
    breaks = np.flatnonzero((below & ~below.shift(fill_value=False)).to_numpy())
    recent = breaks[breaks >= len(bars) - params["break_window"]]
    if recent.size == 0 or not below.iloc[-1]:
        return None
    first = recent[-1]
    if len(bars) - first < 3:
        return None
    since = bars.iloc[first:]
    support = since["Low"].iloc[:-1].min()
    prior_low = since["Low"].iloc[:-1].idxmin()
    after_low = bars.loc[bars.index > prior_low]
    e = averages[9].iloc[-1]
    width = adr * common["touch_adr"]
    # Look for the first test since the low. A second local test suggests chop.
    test = after_low["High"].ge(averages[9].reindex(after_low.index) * (1 - width))
    if (not test.iloc[-2:].any() or test.iloc[:-2].any()
            or not (0 < e / close - 1 <= adr * params["max_close_from_resistance_adr"])
            or bars["High"].iloc[-2:].max() < support * (1 + adr)
            or (1 - support / close) < params["min_room_to_low_adr"] * adr):
        return None
    return {"setup": "Short bounce watch", "level_name": "9 EMA", "level": float(e),
            "prior_low": float(support), "evidence_date": str(test[test].index[0].date())}


def evaluate(raw, item, clock, profile, benchmark):
    common = profile["common"]
    bars = price_frame(raw, "provider_close")
    close = float(bars["Close"].iloc[-1])
    ranges = (bars["High"] - bars["Low"]) / bars["Low"]
    basis = bars.iloc[-common["adr_sessions"]-1:-1]
    adr = float(ranges.reindex(basis.index).mean())
    liquidity = float((basis["Close"] * basis["Volume"]).median())
    result = {"close": close, "adr": adr, "median_dollar_volume": liquidity}
    if close < common["min_price"] or liquidity < common["min_median_dollar_volume"]:
        return "price_or_liquidity", result
    if adr < common["min_adr"]:
        return "below_min_adr", result
    averages = emas(bars["Close"])
    e = averages.iloc[-1]
    rising = e.gt(averages.iloc[-6])
    falling = e.lt(averages.iloc[-6])
    prior = bars["Close"].iloc[-common["trend_sessions"]-1]
    performance = close / prior - 1
    result.update(return_21=float(performance), relative_21=float(performance - benchmark),
                  ema9=float(e[9]), ema21=float(e[21]), ema50=float(e[50]))
    minimum = common["min_directional_return"]
    bullish = (e[9] > e[21] > e[50] and rising[9] and rising[21] and close >= e[21]
               and performance >= minimum and performance > benchmark)
    bearish = (e[9] < e[21] < e[50] and falling[9] and falling[21] and close < e[9]
               and performance <= -minimum and performance < benchmark)
    if not (bullish or bearish):
        return "trend_or_relative_strength", result
    if bullish:
        match = (_long_pullback(bars, e, close, adr, common, profile["long_pullback"])
                 or _long_breakout(bars, close, adr, profile["long_breakout"], ranges))
    else:
        match = _short_bounce(bars, close, adr, averages, item, clock, common, profile["short_bounce"])
    if match is None:
        return "no_setup", result
    execution = profile["execution"]
    return "qualified", {**result, **match, "adr_preferred": adr >= common["preferred_adr"],
                         "stop_ceiling": min(execution["max_stop"], adr * execution["max_stop_as_adr"])}


def _classify(result, listing, item, quote, expected, now, discovery):
    membership, _, cap = classifications(discovery, item, now)
    sector = membership["sector"]
    source = membership["classification_source"]
    if sector == "unknown":
        reit = any(r.get("directory_kind") == "reit" for r in listing.get("source_records", []))
        sector = "Real Estate" if reit else TV_SECTORS.get(quote.get("sector"), UNKNOWN)
        source = "Nasdaq Trader REIT" if reit else "TradingView" if sector != UNKNOWN else None
    tv_cap = quote.get("cap") if expected in quote.get("bars", {}) else None
    yahoo_cap = positive_number(cap.get("market_cap")) if cap.get("market_cap_currency") == "USD" else None
    return {**result, "sector": sector, "sector_source": source, "market_cap": tv_cap or yahoo_cap,
            "market_cap_source": "TradingView" if tv_cap else "Yahoo Finance" if yahoo_cap else None}


def run_screen(profile, selection, quote_paths, as_of, output, workers, *, price_revision_policy=None):
    config = ReportConfig(as_of=as_of, price_basis="provider_close")
    now = utc_timestamp(as_of)
    clock = MarketClock(now, now.tz_localize(None).normalize() - pd.Timedelta(days=540), config.close_delay_minutes)
    expected = clock.latest_completed("US")
    sessions = clock.sessions("US", clock.start, expected)
    clock.completed_weeks("US", "W-FRI")
    policy = price_revision_policy or ("verified_by_cutoff" if as_of else "reconstruct")
    if policy not in {"verified_by_cutoff", "reconstruct"}:
        raise ValueError("Unknown price revision policy")
    cutoff = now if policy == "verified_by_cutoff" else None
    listings, selection_info = listing_snapshot(selection, cutoff=cutoff)
    quotes, captures = _merge_quotes(quote_paths, expected, clock)
    targets = {row["symbol"]: row for row in listings
               if row["market"] == "US" and pattern_asset_type(row["asset_type"]) == "stock"}
    if not targets:
        raise ValueError("The selection has no US stock listings")
    store = CacheStore(config)
    spy = {"symbol": "SPY", "asset_type": "etf", "source_records": [{"exchange": "P"}]}
    bench_outcome, benchmark_data = verified_us_history(spy, store, sessions, quotes, revision_cutoff=cutoff)
    lookback = profile["common"]["trend_sessions"]
    if benchmark_data is None or len(benchmark_data[1]) <= lookback:
        raise ValueError(f"SPY benchmark history is incomplete: {bench_outcome}")
    benchmark_raw = benchmark_data[1]
    spy_change = float(benchmark_raw["Close"].iloc[-1] / benchmark_raw["Close"].iloc[-lookback-1] - 1)
    discovery = load_settings()

    def scan(listing):
        row, loaded = verified_us_history(listing, store, sessions, quotes, revision_cutoff=cutoff)
        if loaded is None:
            return row
        item, raw, quote = loaded
        row["history_start"] = str(raw.index[0].date())
        if len(raw) < profile["common"]["min_sessions"]:
            return {**row, "reason": "insufficient_contiguous_history"}
        reason, details = evaluate(raw, item, clock, profile, spy_change)
        if reason != "qualified":
            return {**row, **details, "result": "failed", "reason": reason}
        return _classify({**row, **details, "result": "passed", "reason": reason},
                         listing, item, quote, expected, now, discovery)

    print(f"Screening {len(targets):,} U.S. listings through {expected:%Y-%m-%d}", flush=True)
    rows = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for row in pool.map(scan, targets.values()):
            rows.append(row)
            if len(rows) % 1000 == 0:
                print(f"Read {len(rows):,} listings", flush=True)
    results = pd.DataFrame(rows)
    matches = results.loc[results["result"].eq("passed")].copy()
    matches = matches.reindex(columns=matches.columns.union(["sector", "market_cap", "setup"], sort=False))
    sectors = sector_order(matches)
    if len(matches):
        rank = {sector: n for n, (sector, _) in enumerate(sectors, 1)}
        matches["sector_rank"] = matches["sector"].map(rank)
        matches = matches.sort_values(["sector_rank", "market_cap", "symbol"], ascending=[True, False, True])
    output.mkdir(parents=True, exist_ok=True)
    atomic_csv(results, output / "results.csv", index=False)
    atomic_csv(matches, output / "matches.csv", index=False)
    summary = {"profile": profile, "as_of": now.isoformat(), "session": str(expected.date()),
               "price_revision_policy": policy,
               "history_start": str(sessions[0].date()), "benchmark": {
                   "symbol": "SPY", "return": spy_change,
                   "close": float(benchmark_raw["Close"].iloc[-1]),
                   "ema21": float(emas(benchmark_raw["Close"])[21].iloc[-1]), **bench_outcome,
               },
               "universe": len(targets), "outcomes": dict(Counter(results["result"])),
               "reasons": dict(Counter(results["reason"])),
               "setups": dict(Counter(matches["setup"])), "sectors": dict(sectors),
               "qualified_using_supplement": int(matches.get("price_source", pd.Series(dtype=str)).eq("Yahoo + TradingView").sum()),
               "listing_snapshot": selection_info, "supplemental_quotes": captures}
    summary["output_sha256"] = {name: sha256(output / name) for name in ("matches.csv", "results.csv")}
    atomic_json(output / "run.json", summary)
    print(json.dumps({k: summary[k] for k in ("session", "outcomes", "reasons", "setups", "sectors")}, indent=2))
    return summary


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, default=DEFAULT_PROFILE)
    parser.add_argument("--universe-snapshot", type=Path, required=True)
    parser.add_argument("--supplemental-quotes", nargs="*", type=Path, default=[])
    parser.add_argument("--as-of", required=True, help="Timezone-aware cutoff for completed US sessions")
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--price-revision-policy", choices=("verified_by_cutoff", "reconstruct"))
    parser.add_argument("--pdf", type=Path, help="Also publish the sector chart book")
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers must be positive")
    with args.profile.open("rb") as stream:
        profile = validate_profile(tomllib.load(stream))
    output = project_output(args.run_dir / "run.json").parent
    run_screen(profile, args.universe_snapshot, args.supplemental_quotes, args.as_of, output, args.workers,
               price_revision_policy=args.price_revision_policy)
    if args.pdf:
        from .reports.us_martin_luk_book import build

        build(output, project_output(args.pdf))


if __name__ == "__main__":
    main()
