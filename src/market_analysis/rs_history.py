"""Build and read the canonical session-level Fred6724 RS Rating history."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
import hashlib
import io
import json
from pathlib import Path

from filelock import FileLock
import numpy as np
import pandas as pd

from .assets import audit_assets, consolidate_assets, sha256
from .cache import CacheStore
from .calendars import MarketClock, REGIONAL_SESSION_CLOSURES, utc_timestamp
from .config import ReportConfig
from .ingestion import cached_instrument
from .paths import PROJECT_DIR, workflow_job
from .patterns import pattern_asset_type
from .prices import repair_split_prices
from .relative_strength import RS_BENCHMARKS, RS_METHOD, RS_PERCENTILES, fred_cutoffs, fred_ratings, fred_scores
from .storage import atomic_csv, atomic_parquet, copy_artifact
from .utils import atomic_json

REGISTRIES = {"US": "us", "HK": "hk", "SH": "shanghai_shenzhen_stocks_etfs",
              "SZ": "shanghai_shenzhen_stocks_etfs", "KR": "taiwan_korea_japan",
              "JP": "taiwan_korea_japan", "TW": "taiwan_korea_japan"}
POINTERS = PROJECT_DIR / "data" / "rs_ratings"
FRED_SCRIPT = "https://www.tradingview.com/script/pziQwiT2/"
US_ARCHIVE = "https://github.com/Fred6725/rs-log/commits/main/output/RSRATING.csv"
CUTOFF_COLUMNS = [f"cutoff_{percentile}" for percentile in RS_PERCENTILES]


def rating_receipt(market):
    if market not in RS_BENCHMARKS:
        return None
    path = POINTERS / f"{market}.json"
    if not path.is_file():
        return None
    record = json.loads(path.read_text())
    if record["method"] != RS_METHOD or record["market"] != market:
        return None
    location = PROJECT_DIR / record["ratings"]
    history = (PROJECT_DIR / "output" / "runs" / "rs-ratings").resolve()
    objects = (PROJECT_DIR / "data" / "objects").resolve()
    target = location.resolve()
    if not location.parent.resolve().is_relative_to(history) or not (
            target.is_relative_to(history) or target.is_relative_to(objects)):
        raise ValueError(f"Invalid RS history location for {market}")
    return {**record, "path": location}


def load_ratings(market, *, dates=None, symbols=None, receipt=None):
    record = rating_receipt(market) if receipt is None else receipt
    if record is None:
        return pd.DataFrame(columns=["session", "symbol", "rating"])
    if sha256(record["path"]) != record["rating_sha256"]:
        raise ValueError(f"RS history checksum does not match the current {market} receipt")
    filters = []
    if dates is not None:
        filters.append(("session", "in", sorted({pd.Timestamp(day).strftime("%Y-%m-%d") for day in dates})))
    if symbols is not None:
        filters.append(("symbol", "in", sorted(set(symbols))))
    return pd.read_parquet(record["path"], columns=["session", "symbol", "rating"], filters=filters or None)


def _read_close(store, symbol, market, kind=None):
    instrument = cached_instrument(symbol, store)
    if instrument is None:
        return None, {}, "missing_prices"
    if instrument.market != market or instrument.metadata_error or (
            kind is not None and pattern_asset_type(instrument.asset_type) != kind):
        return None, {}, "unverified_identity"
    raw, meta = store.load(instrument)
    if raw is None or raw.empty:
        return None, {}, "missing_prices"
    repaired, _ = repair_split_prices(raw)
    return repaired.Close.where(repaired.Close.gt(0)), meta, None


def _listed_start(row, close, meta):
    first = close.first_valid_index()
    if first is None:
        return False
    if meta.get("maximum_history_checked_at"):
        return True
    for source in row.get("source_records", ()):
        listed = pd.to_datetime(source.get("listed_at"), errors="coerce")
        if pd.notna(listed) and pd.Timedelta(0) <= first - listed.normalize() <= pd.Timedelta(days=7):
            return True
    return False


def _us_cutoffs(path, schedule):
    if path is None:
        return {}
    snapshots = []
    for record in json.loads(path.read_text()):
        if "csv" not in record:
            continue
        raw = record["csv"].encode()
        if hashlib.sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest() != record["blob"]:
            raise ValueError(f"Published cutoffs failed verification for {record['commit']}")
        rows = list(csv.reader(io.StringIO(record["csv"])))
        values = tuple(dict.fromkeys(float(row[4]) for row in rows))
        if len(rows) != 35 or len(values) != 7 or sorted(values, reverse=True) != list(values):
            raise ValueError(f"Unexpected published cutoffs for {record['commit']}")
        snapshots.append((utc_timestamp(record["committed_at"]), values, record["commit"]))
    snapshots.sort()
    result, current, next_snapshot = {}, None, iter(snapshots)
    upcoming = next(next_snapshot, None)
    for session, close in schedule.close.items():
        while upcoming is not None and upcoming[0] <= close:
            current = upcoming
            upcoming = next(next_snapshot, None)
        if current is not None:
            result[session] = current
    return result


def build_market(market, config, run, checks, *, published=None, spx=None, supplement=None, workers=4):
    clock = MarketClock(config.as_of, utc_timestamp(config.as_of).date() - pd.Timedelta(days=840),
                        config.close_delay_minutes)
    end = clock.latest_completed(market)
    schedule = clock.schedule(market).loc[:end].drop(pd.to_datetime(REGIONAL_SESSION_CLOSURES.get(market, ())),
                                                    errors="ignore")
    end = schedule.index[-1]
    period = schedule.loc[end - pd.DateOffset(years=1) + pd.Timedelta(days=1):]
    schedule = schedule.iloc[max(0, schedule.index.get_loc(period.index[0]) - 252):]
    store = CacheStore(config)
    symbol, home, label = RS_BENCHMARKS[market]
    index, metadata, reason = _read_close(store, symbol, home)
    if market == "US" and spx is not None:
        source = pd.read_csv(spx, index_col=0, parse_dates=True).iloc[:, 0].dropna()
        index = source.combine_first(index) if index is not None else source
        benchmark_receipt = {"source": "FRED SP500", "sha256": sha256(spx)}
    else:
        if index is None:
            raise ValueError(f"Benchmark {symbol} is unavailable: {reason}")
        benchmark_receipt = {"source": "Yahoo price cache", "sha256": metadata["sha256"]}
    if supplement is not None and market != "US":
        filename = supplement if supplement.is_file() else supplement / f"{symbol}-verified-candidate.csv"
        if filename.is_file():
            supplement_table = pd.read_csv(filename, index_col=0, parse_dates=True)
            supplemental = supplement_table.close.dropna()
            common = index.dropna().index.intersection(supplemental.index).intersection(schedule.index)
            missing = schedule.index[index.reindex(schedule.index).isna()].intersection(supplemental.index)
            if len(missing) and len(common) >= 2 and np.allclose(index.loc[common], supplemental.loc[common], rtol=.0015):
                copy_artifact(filename, run / "inputs" / f"{market}-benchmark-supplement.csv")
                index = index.combine_first(supplemental.reindex(missing))
                sources = sorted(set(supplement_table.source_url.dropna())) if "source_url" in supplement_table else []
                benchmark_receipt.update(supplement_sha256=sha256(filename),
                                         supplemental_sources=sources or ["market_analysis.provider.YahooProvider"],
                                         supplemental_sessions=missing.strftime("%Y-%m-%d").tolist())
    registry = PROJECT_DIR / "data" / "universe" / "registry" / f"{REGISTRIES[market]}.json"
    registry_input = run / "inputs" / f"{market}-registry.json"
    copy_artifact(registry, registry_input)
    universe = json.loads(registry_input.read_text())["records"]
    rows = [(symbol, row, pattern_asset_type(row.get("asset_type"))) for symbol, row in universe.items()
            if row.get("selected") and row.get("market") == market]
    rows = [(symbol, row, kind) for symbol, row, kind in rows if kind in {"stock", "etf"}]
    print(f"{market}: reading prices for {len(rows):,} selected listings", flush=True)

    def read(row):
        ticker, listing, kind = row
        try:
            close, meta, reason = _read_close(store, ticker, market, kind)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            return ticker, kind, None, None, False, f"price_error: {exc}"
        short = close is not None and _listed_start(listing, close, meta)
        return ticker, kind, close.reindex(schedule.index) if close is not None else None, meta.get("sha256"), short, reason

    with ThreadPoolExecutor(max_workers=workers) as pool:
        loaded = list(pool.map(read, rows))
    if not any(close is not None for _, _, close, _, _, _ in loaded):
        raise ValueError(f"No verified price history in the {market} stock universe")
    closes = pd.DataFrame({ticker: close for ticker, _, close, _, _, _ in loaded if close is not None},
                          index=schedule.index)
    scores = fred_scores(closes, index, short_history=[ticker for ticker, _, _, _, short, _ in loaded if short])
    scores = scores.reindex(period.index)
    stock_symbols = [ticker for ticker, kind, close, _, _, _ in loaded if kind == "stock" and close is not None]
    source_cutoffs = _us_cutoffs(published, period) if market == "US" else {}
    ratings, calibration = [], []
    for session, score in scores.iterrows():
        estimate = source_cutoffs.get(session)
        observed, commit = None, None
        peers = int(score.reindex(stock_symbols).between(0, 590, inclusive="neither").sum())
        if estimate is None:
            cutoffs = fred_cutoffs(score.reindex(stock_symbols))
            source = "reconstructed_us" if market == "US" else "local_market"
        else:
            observed, cutoffs, commit = estimate
            source = "publisher_archive"
        rating = pd.Series(fred_ratings(score, cutoffs), index=score.index).dropna().astype("uint8")
        day = str(session.date())
        ratings.append(pd.DataFrame({"session": day, "symbol": rating.index, "rating": rating.values}))
        detail = {"session": day, "source": "unavailable", "eligible_stock_scores": peers, "ratings": len(rating)}
        if cutoffs is not None:
            detail.update(source=source, observed_at=observed, commit=commit)
            detail.update(zip(CUTOFF_COLUMNS, cutoffs, strict=True))
        calibration.append(detail)
    ratings = pd.concat(ratings, ignore_index=True)
    if ratings.empty or ratings.duplicated(["session", "symbol"]).any() or not ratings.rating.between(1, 99).all():
        raise ValueError(f"No valid unique RS Ratings for {market}")
    covered = ratings.groupby("symbol").size()
    coverage = pd.DataFrame([{"symbol": ticker, "asset_type": kind, "price_sha256": digest,
                              "verified_ipo_history": short, "rated_sessions": int(covered.get(ticker, 0)),
                              "reason": reason or ("insufficient_price_or_cutoff_history" if ticker not in covered else "")}
                             for ticker, kind, _, digest, short, reason in loaded])
    report = pd.DataFrame(calibration)
    rating_path = run / f"{market}-ratings.parquet"
    atomic_parquet(ratings, rating_path, index=False)
    atomic_csv(report, run / f"{market}-cutoffs.csv", index=False)
    atomic_csv(coverage, checks / f"{market}-coverage.csv", index=False)
    atomic_csv(index.reindex(schedule.index).rename("close").rename_axis("session").reset_index(),
               run / "inputs" / f"{market}-benchmark.csv", index=False)
    consolidate_assets(PROJECT_DIR, paths=[rating_path])
    audit = audit_assets(PROJECT_DIR, paths=[rating_path])
    if audit["errors"]:
        raise ValueError(f"{market} RS history asset audit failed: {audit['errors'][0]}")
    receipt = {"method": RS_METHOD, "market": market, "benchmark": {"symbol": symbol, "name": label, **benchmark_receipt},
               "start": str(period.index[0].date()), "end": str(period.index[-1].date()), "sessions": len(period),
               "selected_stocks": int(coverage.asset_type.eq("stock").sum()),
               "rated_stocks": int((coverage.asset_type.eq("stock") & coverage.rated_sessions.gt(0)).sum()),
               "fully_rated_stocks": int((coverage.asset_type.eq("stock") & coverage.rated_sessions.eq(len(period))).sum()),
               "cutoff_sources": report.source.value_counts().to_dict(), "unrated_sessions": report.loc[report.ratings.eq(0), "session"].tolist(),
               "registry_sha256": sha256(registry_input), "ratings": str(rating_path.relative_to(PROJECT_DIR)),
               "rating_rows": len(ratings), "rating_sha256": sha256(rating_path), "script": FRED_SCRIPT,
               "publisher_archive": US_ARCHIVE if market == "US" else None}
    atomic_json(checks / f"{market}.json", receipt)
    POINTERS.mkdir(parents=True, exist_ok=True)
    with FileLock(str(POINTERS / f".{market}.lock")):
        active = rating_receipt(market)
        if active is None or active["end"] <= receipt["end"]:
            atomic_json(POINTERS / f"{market}.json", receipt)
    return receipt


def refresh_market_history(market, config, run, checks, *, published=None, spx=None,
                           supplement=None, reuse_benchmark_supplement=False, workers=4):
    """Rebuild from cached prices and preserve verified supplemental inputs."""
    previous = rating_receipt(market)
    inputs = run / "inputs"
    prior_inputs = previous["path"].parent / "inputs" if previous is not None else None
    if market == "US":
        paths = []
        for source, name in ((published, "US-publisher-cutoffs.json"), (spx, "US-SP500-source.csv")):
            if source is None and prior_inputs is not None and (prior_inputs / name).is_file():
                source = prior_inputs / name
                if name == "US-SP500-source.csv" and previous["benchmark"].get("source") == "FRED SP500":
                    if sha256(source) != previous["benchmark"].get("sha256"):
                        raise ValueError("Saved S&P 500 benchmark supplement failed its checksum")
            paths.append(Path(copy_artifact(source, inputs / name)) if source is not None else None)
        published, spx = paths
    elif reuse_benchmark_supplement and supplement is None and prior_inputs is not None:
        candidate = prior_inputs / f"{market}-benchmark-supplement.csv"
        benchmark = previous["benchmark"]
        if (candidate.is_file() and benchmark.get("symbol") == RS_BENCHMARKS[market][0]
                and sha256(candidate) == benchmark.get("supplement_sha256")):
            supplement = candidate
    return build_market(market, config, run, checks, published=published, spx=spx,
                        supplement=supplement, workers=workers)


def add_arguments(parser):
    parser.add_argument("--markets", nargs="+", choices=RS_BENCHMARKS, required=True)
    parser.add_argument("--as-of", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--us-cutoffs", type=Path, help="Verified JSON snapshots of Fred6725's public cutoff archive")
    parser.add_argument("--spx-closes", type=Path, help="Dated supplementary S&P 500 index close CSV")
    parser.add_argument("--benchmark-supplements", type=Path, help="Directory of verified same-symbol benchmark fills")
    parser.add_argument("--workers", type=int, choices=range(1, 9), default=4)


def run_history(args):
    run = workflow_job("runs", "rs-ratings", args.run_id)
    checks = workflow_job("checks", "rs-ratings", args.run_id)
    run.mkdir(parents=True, exist_ok=True)
    config = ReportConfig(as_of=args.as_of, price_basis="provider_close", data_mode="cache_only")
    with FileLock(str(run / ".build.lock"), timeout=0):
        for market in dict.fromkeys(args.markets):
            rating_path, receipt_path = run / f"{market}-ratings.parquet", checks / f"{market}.json"
            if rating_path.is_file() and receipt_path.is_file():
                completed = json.loads(receipt_path.read_text())
                if sha256(rating_path) != completed["rating_sha256"]:
                    raise ValueError(f"Completed {market} history failed its checksum")
                print(f"{market}: verified existing history for this run", flush=True)
                continue
            print(json.dumps(refresh_market_history(
                market, config, run, checks, published=args.us_cutoffs, spx=args.spx_closes,
                supplement=args.benchmark_supplements, workers=args.workers,
            )), flush=True)
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    add_arguments(parser)
    raise SystemExit(run_history(parser.parse_args()))
