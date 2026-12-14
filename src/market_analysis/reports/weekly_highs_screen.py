"""Screen the regional stock and ETF cache for weekly highs with rising SMAs."""

from argparse import ArgumentParser
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pandas as pd

from ..cache import CacheStore
from ..calendars import REGIONAL_SESSION_CLOSURES, utc_timestamp
from ..config import ReportConfig
from ..discovery.inputs import identify, read_json
from ..martin_luk_regional import REGIONS, RegionalClock, _selection
from ..paths import OUTPUT_DIR, project_output
from ..patterns import pattern_asset_type
from ..prices import moving_average, repair_split_prices
from ..storage import atomic_csv
from ..utils import atomic_json

WINDOWS = (50, 150, 200)
SLOPE = 5
GROUPS = ("All-time highs", "52-week highs excluding all-time highs")
MARKET_REGION = {market: key for key, (_, markets, _) in REGIONS.items() for market in markets}
TAIWAN_CLOSURE = REGIONAL_SESSION_CLOSURES["TW"][0]
TAIWAN_CLOSURE_SOURCE = "https://www.skis.com.tw/doc/Announcement/20260709201758.htm"


class WeeklyHighClock(RegionalClock):
    def schedule(self, market, start=None, end=None):
        dates = super().schedule(market, start, end)
        if market == "TW":
            dates = dates.drop(pd.Timestamp(TAIWAN_CLOSURE), errors="ignore")
        return dates


def evaluate(raw, calendar, first, end, oldest, max_checked):
    """Test split-adjusted intraday highs, then the split-adjusted close and SMAs."""
    result = {}
    if raw.empty or raw.index[-1] != end:
        return "missing_target_close", result
    year = raw.loc[raw.index >= oldest]
    highs = year.loc[year["Volume"].gt(0) & year["High"].gt(0), "High"]
    week = highs.loc[highs.index >= first]
    if week.empty:
        return "no_traded_high_this_week", result
    latest_high = float(week.max())
    prior = highs.loc[highs.index < first]
    result.update(high=latest_high, high_date=week[week.eq(latest_high)].index[-1].date().isoformat(),
                  prior_52w_high=float(prior.max()) if not prior.empty else None)
    if not prior.empty and latest_high < prior.max():
        return "below_52w_high", result

    # A newly listed security uses its available lifetime if a maximum-history
    # download establishes the start. A known missing comparison date stays unresolved.
    missing = calendar[calendar >= max(oldest, raw.index[0])].difference(year.index)
    if len(missing) or (raw.index[0] > oldest and not max_checked):
        result["missing_52w_sessions"] = len(missing)
        return "incomplete_52w_history", result
    dates = calendar[-(max(WINDOWS) + SLOPE):]
    close = raw["Close"].reindex(dates)
    if len(close) < max(WINDOWS) + SLOPE or not close.gt(0).all():
        return "insufficient_sma_history", result
    values = [moving_average(close, window).iloc[[-SLOPE - 1, -1]] for window in WINDOWS]
    result["close"] = float(close.iloc[-1])
    result.update({f"sma_{w}": float(x.iloc[-1]) for w, x in zip(WINDOWS, values)})
    result.update({f"sma_{w}_change_5": float(x.iloc[-1] / x.iloc[0] - 1) for w, x in zip(WINDOWS, values)})
    stack = [close.iloc[-1], *(x.iloc[-1] for x in values)]
    if any(a <= b for a, b in zip(stack, stack[1:])) or any(x.iloc[-1] <= x.iloc[0] for x in values):
        return "sma_stack_or_slope_failed", result

    older = raw.loc[(raw.index < first) & raw["Volume"].gt(0) & raw["High"].gt(0), "High"]
    prior_high = float(older.max()) if not older.empty else None
    all_time = prior_high is None or latest_high >= prior_high
    result.update(group=GROUPS[0 if all_time else 1], prior_cached_high=prior_high,
                  maximum_history_checked=bool(max_checked))
    return "qualified", result


def _pool_init(config, windows):
    global store, session_windows
    store = CacheStore(config)
    session_windows = windows


def _scan(job):
    symbol, listing = job
    row = {"symbol": symbol}
    if listing:
        row.update({k: listing[k] for k in ("region", "market", "asset_type", "name")})
    try:
        alias, sidecar = store.paths(symbol)
        journal = sidecar.with_suffix(".txn.json")
        if not alias.exists() or not (sidecar.exists() or journal.exists()):
            return {**row, "reason": "missing_prices"} if listing else None
        metadata = read_json(sidecar if sidecar.exists() else journal)
        item = identify(symbol, metadata)
        kind = pattern_asset_type(item.asset_type)
        region = MARKET_REGION.get(item.market)
        if not region or kind not in {"stock", "etf"}:
            return {**row, "reason": "conflicting_cached_identity"} if listing else None
        if listing and (item.market != listing["market"] or kind != listing["asset_type"]):
            return {**row, "reason": "conflicting_cached_identity"}
        row.update(region=region, market=item.market, asset_type=kind, name=item.name, currency=item.currency,
                   universe_source="registry" if listing else "cached identity",
                   source_identity=item.frozen_identity(), cached_through=metadata.get("last_date"))
        calendar, first, end, oldest = session_windows[item.market]
        if metadata.get("last_date", "") < end.date().isoformat() and not journal.exists():
            return {**row, "reason": "missing_target_close"}
        raw, metadata = store.load(item)
        if raw is None:
            return {**row, "reason": "missing_prices"}
        # Keep observations predating the eligible calendar for the lifetime high.
        raw = raw.loc[(raw.index <= end) & ((raw.index < calendar[0]) | raw.index.isin(calendar))]
        raw, repairs = repair_split_prices(raw)
        reason, facts = evaluate(raw, calendar, first, end, oldest, metadata.get("maximum_history_checked_at"))
        row.update(session=end.date().isoformat(), source_sha256=metadata["sha256"],
                   history_start=raw.index[0].date().isoformat() if len(raw) else None,
                   split_repairs=len(repairs), reason=reason, **facts)
        return row
    except (OSError, KeyError, TypeError, ValueError) as exc:
        return {**row, "reason": "cache_read_error", "detail": str(exc)} if "market" in row else None


def scan(run, as_of, workers):
    now = utc_timestamp(as_of)
    config = ReportConfig(as_of=now.isoformat(), price_basis="provider_close", data_mode="cache_only")
    clock = WeeklyHighClock(now, (now - pd.Timedelta(days=395)).date().isoformat(), config.close_delay_minutes)
    windows, dates = {}, {}
    for market in MARKET_REGION:
        week = clock.completed_weeks(market, "W-FRI")
        end = week.iloc[-1]["session"]
        first = week.index[-1] - pd.Timedelta(days=4)
        oldest = end - pd.Timedelta(weeks=52)
        calendar = clock.sessions(market, clock.start, end)
        windows[market] = calendar, first, end, oldest
        dates[market] = {"first": first.date().isoformat(), "end": end.date().isoformat(),
                         "comparison_start": oldest.date().isoformat()}
    selection, registries = _selection(run)
    cache = CacheStore(config)
    alias_dir = cache.paths("SPY")[0].parent
    symbols = set(selection) | {path.stem for path in alias_dir.glob("*.parquet")}
    rows = []
    print(f"Inspecting {len(symbols):,} cache or registry symbols", flush=True)
    with ProcessPoolExecutor(workers, initializer=_pool_init, initargs=(config, windows)) as pool:
        jobs = ((s, selection.get(s)) for s in sorted(symbols))
        for i, row in enumerate(pool.map(_scan, jobs, chunksize=40), 1):
            if row is not None:
                rows.append(row)
            if i % 4000 == 0:
                print(f"Inspected {i:,}/{len(symbols):,} symbols", flush=True)
    results = pd.DataFrame(rows)
    atomic_csv(results, run / "results.csv", index=False)
    matches = results.loc[results["reason"].eq("qualified")]
    atomic_csv(matches, run / "matches.csv", index=False)
    summary = {"as_of": now.isoformat(), "dates": dates, "registries": registries,
               "added_market_closures": {"TW": {TAIWAN_CLOSURE: TAIWAN_CLOSURE_SOURCE}},
               "counts": dict(Counter(results["reason"])), "screen": {"sma": WINDOWS, "slope_sessions": SLOPE,
               "high_window": "Latest completed Monday-Friday exchange week",
               "price_basis": config.price_basis, "ath_basis": "Observed cached lifetime"}}
    atomic_json(run / "run.json", summary)
    print(matches.groupby(["region", "asset_type", "group"]).size().to_string(), flush=True)
    print(summary["counts"], flush=True)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--as-of", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    if Path(args.run_id).name != args.run_id or args.run_id in {"", ".", ".."}:
        parser.error("Supply a single run directory name")
    run = project_output(OUTPUT_DIR / "runs/weekly-highs" / args.run_id)
    run.mkdir(parents=True, exist_ok=False)
    scan(run, args.as_of, args.workers)


if __name__ == "__main__":
    main()
