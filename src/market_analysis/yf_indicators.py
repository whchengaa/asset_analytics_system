"""Price coverage and the detached indicator job used by the yf daily shortcut."""

from collections import Counter
from dataclasses import asdict, replace
from datetime import date
import json
from pathlib import Path
import subprocess
import sys
import time

from filelock import FileLock, Timeout
import pandas as pd

from .assets import audit_assets, consolidate_assets
from .cache import CacheStore
from .calendars import MarketClock, utc_timestamp
from .config import ReportConfig
from .constants import SCHEMA_VERSION
from .engine import MarketReport
from .feature_cache import FeatureCache, Target
from .ingestion import cached_instrument
from .instruments import Instrument
from .network import NetworkGuard
from .paths import PROJECT_DIR, workflow_job
from .provider import YahooProvider
from .relative_strength import RS_BENCHMARKS
from .rs_history import refresh_market_history
from .utils import atomic_json


FINISHED = {"complete", "complete_with_gaps", "superseded"}


def _read(path, default=None):
    try:
        return json.loads(path.read_bytes())
    except FileNotFoundError:
        return default


def _price_date(cache, clock, symbol, market, expected):
    path, sidecar = cache.paths(symbol)
    if not path.is_file():
        return None
    # Audited aliases name the immutable price object by checksum. In the
    # usual case we can verify the matching sidecar without decoding OHLCV.
    meta = _read(sidecar, {})
    if (path.is_symlink() and path.readlink().stem == meta.get("sha256")
            and meta.get("schema_version") == SCHEMA_VERSION
            and meta.get("market") == market and meta.get("symbol") == symbol):
        last = date.fromisoformat(meta["last_date"])
        if last.isoformat() <= expected and pd.Timestamp(last) in clock.schedule(market).index:
            return last.isoformat()

    item = cached_instrument(symbol, cache)
    if item is None or item.market != market:
        raise ValueError("Price history has no matching cached market identity")
    raw, _ = cache.load(item)
    if raw is None or raw.index[0] > pd.Timestamp(expected):
        return None
    sessions = clock.sessions(market, raw.index[0], min(raw.index[-1], pd.Timestamp(expected)))
    last = raw.index.intersection(sessions)
    return last[-1].date().isoformat() if len(last) else None


def close_coverage(settings, market, symbols, expected, observed):
    """Find gaps in audited prices without reading or building technical metrics."""
    clock = MarketClock(utc_timestamp(), pd.Timestamp(expected) - pd.Timedelta(days=14),
                        settings.close_delay_minutes)
    cache = CacheStore(settings)
    counts, gaps = Counter(), []
    for symbol in sorted(symbols):
        notes = observed.get(symbol, {}).get("notes")
        try:
            last = _price_date(cache, clock, symbol, market, expected)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            counts["failed"] += 1
            gaps.append(dict(symbol=symbol, status="failed", last_date=None,
                             expected_date=expected, notes=notes or str(exc)))
            continue
        status = "fresh" if last == expected else "stale" if last else "missing"
        counts[status] += 1
        if status != "fresh":
            gaps.append(dict(symbol=symbol, status=status, last_date=last,
                             expected_date=expected, notes=notes))
    return dict(counts), gaps


def record_close_coverage(settings, markets, rows, checks, work, *, baseline_checks=None):
    expected = {}
    for market, status in markets.items():
        target = expected[market] = status["target_close"]
        symbols = {row["symbol"] for row in rows if row["market"] == market}
        untouched = 0
        if baseline_checks is not None:
            baseline = _read(baseline_checks / f"{market}_close_gaps.json")
            untouched = len(symbols)
            symbols &= {row["symbol"] for row in baseline}
            untouched -= len(symbols)
        observed = _read(work / f"{market}_observed.json", {})
        counts, gaps = close_coverage(settings, market, symbols, target, observed)
        if untouched:
            counts["fresh"] = counts.get("fresh", 0) + untouched
        atomic_json(checks / f"{market}_close_gaps.json", gaps, compact=True)
        status.update(daily=counts, price_verified_at=utc_timestamp().isoformat())
    return expected


def refresh_us_rs_benchmark(settings, expected, policy, *, trial=None, progress=print):
    """Keep the S&P 500 index current alongside the US stock and ETF prices."""
    symbol, market, name = RS_BENCHMARKS["US"]
    cache = CacheStore(settings)
    item = cached_instrument(symbol, cache) or Instrument(symbol, name, market, "USD", "index")
    if item.market != market or item.asset_type != "index" or item.metadata_error:
        raise ValueError(f"Unverified US benchmark identity for {symbol}")
    counts, _ = close_coverage(settings, market, [symbol], expected, {})
    if counts.get("fresh"):
        return {"symbol": symbol, "status": "fresh", "expected_date": expected}
    start = (pd.Timestamp(expected) - pd.Timedelta(days=840)).date().isoformat()
    config = replace(settings, data_mode="update", extended_quotes=False, fetch_start=start)
    guard = NetworkGuard(policy)
    if trial:
        trial.apply(guard)
    with guard.job():
        provider = YahooProvider(config, guard=guard)
        status = MarketReport(config, [item], provider=provider, progress=progress).update()
    assets = [path for path in cache.paths(symbol) if path.is_file()]
    consolidate_assets(paths=assets)
    audit = audit_assets(paths=assets)
    if audit["errors"]:
        raise ValueError(f"{symbol} price audit failed: {audit['errors'][0]}")
    counts, gaps = close_coverage(settings, market, [symbol], expected, {})
    result = {"symbol": symbol, "status": next(iter(counts)), "expected_date": expected}
    if gaps:
        result.update(last_date=gaps[0]["last_date"], notes=status["Notes"].iloc[0])
    return result


def _older(expected, newer):
    return any(market in newer and target < newer[market] for market, target in expected.items())


def queue_build(folder, work, settings, feature_root, scope, targets, expected, metrics, **options):
    """Record a durable job and launch it without waiting for the calculation."""
    folder.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    plan_path = folder / "plan.json"
    status_path = folder / "status.json"
    root = feature_root / scope / settings.price_basis
    root.mkdir(parents=True, exist_ok=True)
    request = root / ".yf-indicators.json"
    result = {"status_file": str(status_path), "plan_file": str(plan_path)}
    if _read(status_path, {}).get("stage") in FINISHED:
        return result
    clock = MarketClock(utc_timestamp(), min(expected.values()), settings.close_delay_minutes)
    cutoffs = {market: (clock.schedule(market).loc[target, "close"]
                        + pd.Timedelta(minutes=settings.close_delay_minutes)).isoformat()
               for market, target in expected.items()}
    with FileLock(root / ".yf-indicator-queue.lock"):
        previous = _read(request, {})
        if _older(expected, previous.get("expected", {})):
            atomic_json(status_path, {"stage": "superseded", "superseded_by": previous["plan_file"]})
            return result
        if plan_path.is_file() and previous.get("plan_file") not in {str(plan_path), None}:
            atomic_json(status_path, {"stage": "superseded", "superseded_by": previous["plan_file"]})
            return result
        if not plan_path.is_file():
            atomic_json(plan_path, {
                "config": asdict(settings), "feature_root": str(feature_root), "scope": scope,
                "targets": [asdict(target) for target in targets], "metrics": sorted(metrics),
                "expected": expected, "cutoffs": cutoffs, "options": options,
            }, compact=True)
        atomic_json(request, {"plan_file": str(plan_path), "expected": expected})
        if not status_path.exists():
            atomic_json(status_path, {"stage": "queued", "queued_at": utc_timestamp().isoformat()})
    try:
        with (work / "worker.log").open("ab") as log:
            subprocess.Popen(
                [sys.executable, "-m", __name__, str(plan_path)], start_new_session=True,
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
            )
    except OSError as exc:
        atomic_json(status_path, {"stage": "failed", "error": f"Could not start worker: {exc}"})
    return result


def _build_rs_history(cache, markets, report, workers):
    inputs, results = {}, {}
    run_id = "yf-daily-" + utc_timestamp().strftime("%Y%m%dT%H%M%S%fZ")
    run = workflow_job("runs", "rs-ratings", run_id, PROJECT_DIR)
    checks = workflow_job("checks", "rs-ratings", run_id, PROJECT_DIR)
    for market, target in markets.items():
        if market not in RS_BENCHMARKS:
            continue
        report("rs_history", active_market=market, rs_history=results)
        config = replace(cache.config, as_of=cache.market_as_of[market].isoformat(),
                         data_mode="cache_only", price_basis="provider_close")
        try:
            receipt = refresh_market_history(
                market, config, run, checks, reuse_benchmark_supplement=True, workers=workers,
            )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            results[market] = {"stage": "failed", "error": f"{type(exc).__name__}: {exc}"}
            continue
        inputs[market] = {**receipt, "path": PROJECT_DIR / receipt["ratings"]}
        needed = {value.date().isoformat() for value in cache.expected(market)}
        gaps = sorted(day for day in needed
                      if not receipt["start"] <= day <= receipt["end"] or day in receipt["unrated_sessions"])
        results[market] = {"stage": "complete_with_gaps" if gaps else "complete",
                           "target_close": target, "unrated_sessions": gaps,
                           "receipt": str(checks / f"{market}.json")}
    return inputs, results


def run_build(plan_path):
    plan = _read(plan_path)
    status_path = plan_path.with_name("status.json")
    cache = FeatureCache(ReportConfig(**plan["config"]), plan["feature_root"], plan["scope"],
                         market_as_of=plan["cutoffs"])
    request = cache.root / ".yf-indicators.json"

    def report(stage, **fields):
        atomic_json(status_path, {"stage": stage, "updated_at": utc_timestamp().isoformat(), **fields})

    # This lock is independent of Yahoo and ensures an older calculation
    # cannot run after a newer queued calculation for the same live profile.
    with FileLock(cache.root / ".yf-indicator-worker.lock"):
        if _read(status_path, {}).get("stage") in FINISHED:
            return
        targets = [Target(**target) for target in plan["targets"]]
        rs_history = {}
        try:
            while True:
                current = _read(request, {})
                if current.get("plan_file") != str(plan_path):
                    report("superseded", superseded_by=current.get("plan_file"))
                    return
                try:
                    if cache.rs_receipts is None:
                        cache.rs_receipts, rs_history = _build_rs_history(
                            cache, plan["expected"], report, plan["options"].get("workers", 2),
                        )
                        # A price retry may have queued a replacement during the history build.
                        continue
                    report("running", rs_history=rs_history)
                    frame, manifest = cache.build(
                        targets, plan["metrics"], **plan["options"],
                        progress=lambda message: report("running", progress=message, rs_history=rs_history),
                    )
                except Timeout:
                    report("waiting_for_feature_cache", rs_history=rs_history)
                except ValueError as exc:
                    if not str(exc).startswith("Price sources changed"):
                        raise
                    cache.rs_receipts = None
                    report("waiting_for_stable_prices", reason=str(exc), rs_history=rs_history)
                else:
                    break
                time.sleep(5)
            if _older(plan["expected"], {
                market: dates[0] for market, dates in manifest["expected_dates"].items() if dates[0]
            }):
                report("superseded", generation=manifest["generation"])
                return
            stage = "complete_with_gaps" if any(r["stage"] != "complete" for r in rs_history.values()) else "complete"
            report(stage, generation=manifest["generation"], metrics=len(manifest["metrics"]),
                   rs_history=rs_history,
                   manifest=str(cache.root / "generations" / manifest["generation"] / "manifest.json"),
                   markets={market: {
                       timeframe: frame.loc[frame["market"].eq(market), f"{timeframe}.status"]
                       .value_counts().to_dict()
                       for timeframe in ("daily", "weekly")
                   } for market in plan["expected"]})
        except Exception as exc:
            report("failed", error=f"{type(exc).__name__}: {exc}")
            raise


if __name__ == "__main__":
    run_build(Path(sys.argv[1]))
