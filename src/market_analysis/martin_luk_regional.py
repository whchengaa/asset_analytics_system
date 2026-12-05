"""Run the Martin Luk profile against the active regional stock and ETF cache."""

from argparse import ArgumentParser
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import json
from pathlib import Path
import tomllib

import pandas as pd

from .assets import sha256
from .cache import CacheStore
from .calendars import MarketClock, utc_timestamp
from .config import ReportConfig
from .ingestion import cached_instrument
from .market_caps import USD_FX_SYMBOLS, _fx_quote
from .martin_luk_screen import DEFAULT_PROFILE, evaluate
from .paths import PROJECT_DIR, project_output
from .patterns import pattern_asset_type
from .prices import repair_split_prices
from .screen_history import SYMBOL, consecutive_us_history
from .storage import atomic_csv, copy_artifact
from .utils import atomic_json

REGIONS = {
    "us": ("United States", ("US",), "us"),
    "hk": ("Hong Kong", ("HK",), "hk"),
    "shanghai_shenzhen": ("Shanghai and Shenzhen", ("SH", "SZ"), "shanghai_shenzhen_stocks_etfs"),
    "korea_japan": ("Korea and Japan", ("KR", "JP"), "taiwan_korea_japan"),
    "taiwan": ("Taiwan", ("TW",), "taiwan_korea_japan"),
}
BENCHMARKS = {
    "US": ("SPY", "US", "S&P 500"),
    "HK": ("2800.HK", "HK", "Hang Seng"),
    "SH": ("510300.SS", "SH", "CSI 300"),
    "SZ": ("510300.SS", "SH", "CSI 300"),
    "KR": ("069500.KS", "KR", "KOSPI 200"),
    "JP": ("1306.T", "JP", "TOPIX"),
    "TW": ("0050.TW", "TW", "FTSE TWSE Taiwan 50"),
}
CLOSURES = {"KR": ("2026-06-03", "2026-07-17")}
KRX_CLOSURE_NOTICE = (
    "https://docs.publicnow.com/viewDoc?filename=37151%5CEXT%5CC324C1207E64FD91B987648534FF8545ABCD902C_"
    "BF3AB79ADDE83CEC7F9E6943AC7D9D2E9DBFEFDE.PDF"
)


class RegionalClock(MarketClock):
    """Supplement the calendar package with KRX's published 2026 closures."""

    def schedule(self, market, start=None, end=None):
        schedule = super().schedule(market, start, end)
        if market in CLOSURES:
            return schedule.drop(pd.to_datetime(CLOSURES[market]), errors="ignore")
        return schedule


def history(store, listing, sessions):
    symbol = listing["symbol"]
    outcome = {key: listing[key] for key in ("symbol", "market", "asset_type", "region", "name")}
    outcome.update(result="unresolved")
    try:
        item = cached_instrument(symbol, store)
        if item is None:
            return {**outcome, "reason": "missing_prices"}, None, None
        if (item.symbol != symbol or item.market != listing["market"] or item.metadata_error
                or pattern_asset_type(item.asset_type) != listing["asset_type"]):
            return {**outcome, "reason": "unverified_identity"}, None, None
        raw, meta = store.load(item)
        if raw is None or raw.empty:
            return {**outcome, "reason": "missing_prices"}, None, None
        raw, _ = repair_split_prices(raw.loc[raw.index.isin(sessions)])
        if not raw.empty:
            outcome.update(session=str(raw.index[-1].date()), name=item.name, currency=item.currency,
                           source_identity=item.frozen_identity(), source_sha256=meta["sha256"])
        raw, reason = consecutive_us_history(raw, sessions)
        if reason:
            return {**outcome, "reason": reason}, None, None
    except (OSError, KeyError, TypeError, ValueError) as exc:
        return {**outcome, "reason": "price_error", "detail": str(exc)}, None, None
    outcome.update(history_start=str(raw.index[0].date()), sessions=len(raw))
    return outcome, item, raw


def _selection(run):
    inputs = run / "inputs"
    inputs.mkdir(parents=True, exist_ok=True)
    selection = {}
    receipts = {}
    for key, (_, markets, registry) in REGIONS.items():
        ref = inputs / f"{registry}.json"
        if registry not in receipts:
            source = PROJECT_DIR / "data/universe/registry" / ref.name
            copy_artifact(source, ref)
            receipts[registry] = {"file": str(ref.relative_to(run)), "sha256": sha256(ref)}
        rows = json.loads(ref.read_text())["records"]
        for symbol, row in rows.items():
            kind = pattern_asset_type(row.get("asset_type"))
            if row.get("selected") and row.get("market") in markets and kind in {"stock", "etf"}:
                if not SYMBOL.fullmatch(symbol) or symbol in selection:
                    raise ValueError(f"Invalid or duplicate selected symbol {symbol}")
                selection[symbol] = {**row, "symbol": symbol, "asset_type": kind, "region": key}
    return selection, receipts


def screen(run, as_of, workers, *, rescan=()):
    config = ReportConfig(as_of=as_of, price_basis="provider_close", data_mode="cache_only")
    now = utc_timestamp(as_of)
    clock = RegionalClock(now, (now.date()-timedelta(days=540)).isoformat(), config.close_delay_minutes)
    store = CacheStore(config)
    profile = tomllib.loads(DEFAULT_PROFILE.read_text())
    selection, registry_receipts = _selection(run)
    end = {market: clock.latest_completed(market) for market in BENCHMARKS}
    sessions = {m: clock.sessions(m, clock.start, day) for m, day in end.items()}
    for m in sessions:
        clock.completed_weeks(m, "W-FRI", sessions[m][0])
    fx_day = min(end.values())
    rates = {"USD": {"symbol": None, "date": None, "rate": 1.0}}
    for currency in USD_FX_SYMBOLS:
        symbol, day, rate = _fx_quote(currency, store, fx_day)
        rates[currency] = {"symbol": symbol, "date": day, "rate": rate}
    mapped_profiles = {}
    for currency, row in rates.items():
        if row["rate"] is None:
            continue
        common = dict(profile["common"])
        for field in ("min_price", "min_median_dollar_volume"):
            common[field] *= row["rate"]
        mapped_profiles[currency] = {**profile, "common": common}

    lookback = profile["common"]["trend_sessions"]
    benchmarks = {}
    for m, (symbol, home, label) in BENCHMARKS.items():
        inputs, item, _ = history(store, {"symbol": symbol, "name": label, "market": home,
                                         "asset_type": "etf", "region": "benchmark"}, sessions[home])
        dates = sessions[m][-lookback-1:]
        if item is not None and end[home] == end[m] and len(dates) > lookback:
            benchmark_raw, _ = store.load(item)
            benchmark_raw, _ = repair_split_prices(benchmark_raw.loc[benchmark_raw.index.isin(sessions[home])])
            # Endpoint returns do not require an intermediate candle. Use the
            # same dated endpoints as the listing, never a previous-close fill.
            close = benchmark_raw["Close"].reindex(dates)
            if close.iloc[0] > 0 and close.iloc[-1] > 0:
                inputs.update(result="available", method="same-dated close-to-close return",
                              start=str(dates[0].date()), end=str(dates[-1].date()),
                              missing_intermediate=[str(day.date()) for day in close.index[close.isna()]])
                inputs["return"] = float(close.iloc[-1]/close.iloc[0]-1)
        benchmarks[m] = {**inputs, "label": label, "symbol": symbol}
    print(json.dumps({m: (str(end[m].date()), b.get("return"), b.get("reason")) for m, b in benchmarks.items()}),
          flush=True)

    def scan(row):
        m = row["market"]
        result, item, raw = history(store, row, sessions[m])
        if raw is None:
            return result
        if len(raw) < profile["common"]["min_sessions"]:
            return {**result, "reason": "insufficient_contiguous_history"}
        local = mapped_profiles.get(item.currency)
        if local is None:
            return {**result, "reason": "missing_cached_fx"}
        benchmark = benchmarks[m]
        if "return" not in benchmark:
            return {**result, "reason": "missing_cached_benchmark"}
        reason, facts = evaluate(raw, item, clock, local, benchmark["return"])
        return {**result, **facts, "result": "passed" if reason == "qualified" else "failed",
                "reason": reason, "benchmark": benchmark["symbol"]}

    if rescan:
        existing = pd.read_csv(run / "results.csv", dtype={"symbol": str}, keep_default_na=False, na_values=[""])
        results = existing.loc[~existing["market"].isin(rescan)].to_dict("records")
        retained = {row["symbol"] for row in results}
        if retained != {symbol for symbol, row in selection.items() if row["market"] not in rescan}:
            raise ValueError("The retained listing universe differs from the saved registry")
        summary = json.loads((run / "technical_run.json").read_text())
        if summary["as_of"] != now.isoformat() or any(benchmarks[m]["return"] != summary["benchmarks"][m]["return"]
                                                    for m in set(BENCHMARKS)-set(rescan)):
            raise ValueError("The retained benchmark endpoints do not match the saved run")
    else:
        retained, results = set(), []
    waiting = [row for symbol, row in selection.items() if symbol not in retained]
    print(f"Screening {len(waiting):,} selected listings using cached daily bars", flush=True)
    with ThreadPoolExecutor(max_workers=workers) as executor:
        for i, result in enumerate(executor.map(scan, waiting), 1):
            results.append(result)
            if i % 3000 == 0:
                print(f"Evaluated cache coverage for {i:,}/{len(waiting):,} listings", flush=True)
    frame = pd.DataFrame(results)
    passed = frame.loc[frame["result"].eq("passed")].copy()
    atomic_csv(frame, run / "results.csv", index=False)
    atomic_csv(passed, run / "technical_matches.csv", index=False)
    summary = {"profile": profile, "as_of": now.isoformat(), "cache_format": config.cache_format,
               "price_basis": config.price_basis, "history_start": str(clock.start.date()),
               "sessions": {m: str(d.date()) for m, d in end.items()}, "benchmarks": benchmarks, "fx": rates,
               "calendar_closures": CLOSURES, "calendar_source": KRX_CLOSURE_NOTICE,
               "registry_inputs": registry_receipts, "outcomes": dict(Counter(frame["result"])),
               "regions": {f"{r}/{k}": dict(Counter(frame.loc[
                   frame["region"].eq(r) & frame["asset_type"].eq(k), "result"]))
                   for r in REGIONS for k in ("stock", "etf")}}
    atomic_json(run / "technical_run.json", summary)
    print(json.dumps(summary["regions"], indent=2), flush=True)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--as-of", required=True, help="Timezone-aware price cutoff")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--rescan", nargs="+", choices=tuple(BENCHMARKS), default=())
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers must be positive")
    run = project_output(args.run_dir / "technical_run.json").parent
    if (run / "technical_run.json").exists() and not args.rescan:
        raise ValueError("Use a new run directory for a new price screen")
    screen(run, args.as_of, args.workers, rescan=args.rescan)


if __name__ == "__main__":
    main()
