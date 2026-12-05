"""Explicit, bounded concurrency comparison. Never invoked by price jobs."""

from dataclasses import replace
from pathlib import Path
import statistics
import time

import pandas as pd

from .calendars import utc_timestamp
from .ingestion import report_config, validate_item
from .instruments import resolve_watchlist
from .network import NetworkGuard, DownloadPaused
from .paths import PROJECT_DIR, run_root
from .provider import YahooProvider
from .universe import select_universe, save_selection
from .utils import atomic_json, package_versions


def recommend(stages, tolerance, repeats):
    grouped = {}
    for stage in stages:
        if stage["valid"]:
            grouped.setdefault(stage["workers"], []).append(stage["symbols_per_minute"])
    speeds = {w: statistics.median(v) for w, v in grouped.items() if len(v) >= repeats}
    if not speeds:
        return None
    threshold = max(speeds.values()) * (1 - tolerance / 100)
    return min(w for w, speed in speeds.items() if speed >= threshold)


def calibrate(config, *, root=PROJECT_DIR, workload="backfill", provider_factory=YahooProvider):
    if not config.calibration.enabled:
        raise ValueError(
            "Calibration is disabled. Set calibration.enabled=true and invoke prices calibrate explicitly."
        )
    root = Path(root)
    now = utc_timestamp()
    settings = replace(report_config(config, root, now), prefetch_history_for_metadata=False)
    policy = replace(
        config.rate_limit,
        max_requests_per_run=min(config.calibration.max_requests, config.rate_limit.max_requests_per_run),
    )
    guard = NetworkGuard(policy, root / "data/ingestion")
    folder = run_root("market-coverage", root) / ("calibration_" + now.strftime("%Y%m%dT%H%M%S%fZ"))
    result = {
        "captured_at": now.isoformat(),
        "config": config.snapshot(),
        "versions": package_versions(),
        "workload": workload,
        "stages": [],
        "recommended_workers": None,
        "qualification": "Provisional for this workload and connection; no guaranteed Yahoo quota",
    }
    try:
        with guard.job():
            payload = select_universe(config, root=root / "data/universe")
            result["selection_file"] = str(save_selection(payload, folder))
            sample, seen = [], set()
            # Round-robin groups to cover asset classes instead of taking the first alphabetic names.
            groups = [name for name, group in config.groups.items() if group.enabled]
            pools = [[r for r in payload["selection"] if name in r["groups"]] for name in groups]
            while len(sample) < config.calibration.sample_symbols and any(pools):
                for pool in pools:
                    while pool and pool[0]["symbol"] in seen:
                        pool.pop(0)
                    if pool and len(sample) < config.calibration.sample_symbols:
                        row = pool.pop(0)
                        sample.append(row)
                        seen.add(row["symbol"])
            if not sample:
                raise ValueError("Calibration selection is empty")
            provider = provider_factory(settings, guard=guard)
            for row in sample:
                item = resolve_watchlist(
                    [{"symbol": row["symbol"], "category": "calibration", "enabled": True}],
                    settings,
                    provider,
                )[0]
                validate_item(row, item)
            result["symbols"] = [r["symbol"] for r in sample]
            # Future exclusive end forces an uncached chart request in the tested
            # yfinance version. Returned partial bars are not stored or analyzed.
            end = now.tz_localize(None).normalize() + pd.Timedelta(days=1)
            start = settings.history_start(now) if workload == "backfill" else end - pd.Timedelta(days=15)
            # Populate yfinance's own timezone/session caches before comparing
            # workers, so the first stage does not pay extra per-ticker setup.
            before_warmup = guard.requests
            warmup = provider.fetch(result["symbols"], end - pd.Timedelta(days=15), end)
            result["warmup_requests"] = guard.requests - before_warmup
            if len(warmup) != len(sample):
                raise DownloadPaused("Warm-up did not return every sample symbol; calibration stopped")
            for repeat in range(config.calibration.repeats):
                for workers in sorted(set(config.calibration.worker_candidates)):
                    provider.config = replace(settings, download_threads=workers)
                    before = guard.requests
                    event_start = len(guard.events)
                    started = time.monotonic()
                    frames = provider.fetch(result["symbols"], start, end)
                    seconds = time.monotonic() - started
                    calls = guard.requests - before
                    latencies = sorted(e["seconds"] for e in guard.events[event_start:])
                    valid = len(frames) == len(sample) and calls == len(sample)
                    result["stages"].append(
                        dict(
                            workers=workers,
                            repeat=repeat + 1,
                            seconds=seconds,
                            requests=calls,
                            successful_symbols=len(frames),
                            valid=valid,
                            symbols_per_minute=len(frames) * 60 / max(seconds, 0.001),
                            median_request_seconds=statistics.median(latencies) if latencies else None,
                            p95_request_seconds=latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))]
                            if latencies
                            else None,
                            note="" if valid else "Incomplete/cached sample; excluded from recommendation",
                        )
                    )
                    atomic_json(folder / "calibration.json", result)
                    if not valid:
                        raise DownloadPaused(
                            "Incomplete or cached benchmark sample; stopped without increasing concurrency"
                        )
            result["recommended_workers"] = recommend(
                result["stages"],
                config.calibration.minimum_throughput_gain_percent,
                config.calibration.repeats,
            )
    except DownloadPaused as exc:
        result["stop_detail"] = str(exc)
        result["recommended_workers"] = None
    finally:
        result["network"] = guard.summary()
        atomic_json(folder / "calibration.json", result)
    return result
