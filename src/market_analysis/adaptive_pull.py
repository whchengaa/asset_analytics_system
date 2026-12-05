"""Run a price backfill, stock fundamentals refresh, and indicator build."""

import argparse
from dataclasses import replace
from datetime import datetime, timezone
from functools import partial
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time

from filelock import FileLock

from .backfill import run_full_backfill
from .calendars import utc_timestamp
from .cli import main as market_analysis
from .network import NetworkGuard
from .paths import PROJECT_DIR, run_root
from .provider import YahooProvider
from .stocks import update_stocks
from .universe_config import load_universe_config
from .utils import atomic_json


def _read(path):
    return json.loads(path.read_text()) if path.is_file() else {}


def run(config_path, profile, *, resume_fundamentals=False, internal_cache_dir=None):
    root = PROJECT_DIR
    settings = load_universe_config(config_path)
    if settings.registry_name != profile:
        raise ValueError("Use the research profile matching the universe registry")
    registry = settings.registry_path(root)
    coverage = run_root("market-coverage", root)
    status_path = coverage / f"{profile}_pull_{utc_timestamp().strftime('%Y%m%dT%H%M%S%fZ')}" / "status.json"
    state = {"profile": profile, "pid": os.getpid(), "attempts": []}
    policy = settings.rate_limit
    network = NetworkGuard(policy, root / "data/ingestion")
    had_gaps = False

    def publish(stage, **details):
        state.update(stage=stage, updated_at=utc_timestamp().isoformat(),
                     rate_limit=vars(policy), **details)
        atomic_json(status_path, state)
        print(stage, details, flush=True)

    def wait_for_cooldown(stage):
        while (until := network.state().get("cooldown_until", 0)) > time.time():
            publish("cooldown", next_stage=stage,
                    resume_after=datetime.fromtimestamp(until, timezone.utc).isoformat())
            time.sleep(min(30, max(0, until - time.time())))

    def fund_report(since):
        for path in sorted(coverage.glob("*_stocks/run.json"), reverse=True):
            if path.stat().st_mtime < since:
                break
            report = _read(path)
            if report.get("registry") == str(registry):
                return path, report
        raise RuntimeError("Could not find this run's stock coverage report")

    print(f"Status file: {status_path}", flush=True)
    with FileLock(root / f"data/ingestion/{profile}_pull.lock").acquire(timeout=0):
        try:
            stages = ("fundamentals",) if resume_fundamentals else ("prices", "fundamentals")
            for stage in stages:
                interruptions = 0
                while True:
                    wait_for_cooldown(stage)
                    before = network.state().get("rate_limit_strikes", 0)
                    current = replace(settings, rate_limit=policy)
                    publish(stage, next_stage=None, resume_after=None)
                    if stage == "prices":
                        report = run_full_backfill(current)
                        report_path = report["status_file"]
                        done = report["status"] in {"complete", "complete_with_failures"}
                        gaps = report["status"] == "complete_with_failures"
                        detail = report.get("stop_detail") or ""
                        audited = detail != "Asset audit reported errors"
                        attempted = report.get("attempted", 0)
                    else:
                        started = time.time()
                        if resume_fundamentals:
                            provider_factory = partial(YahooProvider, internal_cache_dir=internal_cache_dir)
                            gaps = bool(update_stocks(current, provider_factory=provider_factory,
                                                       refresh_stock_prices=False))
                        else:
                            gaps = bool(update_stocks(current))
                        report_path, report = fund_report(started)
                        detail = report.get("stop_detail") or report.get("price_stop_detail") or ""
                        audited = not report.get("asset_audit", {}).get("errors")
                        done = not detail and report["valuation_symbols_checked"] == report["stocks"]
                        attempted = report.get("valuation_symbols_refreshed", 0)
                    state["attempts"].append({
                        "stage": stage, "report": str(report_path), "detail": detail,
                        "attempted": attempted, "request_interval": policy.min_request_interval_seconds,
                    })
                    if done and audited:
                        had_gaps |= gaps
                        break
                    latest = network.state()
                    blocked = latest.get("rate_limit_strikes", 0) > before
                    throttled = blocked and latest["last_block_status"] == 429
                    if throttled:
                        policy = replace(
                            policy,
                            min_request_interval_seconds=min(2.0, 2 * policy.min_request_interval_seconds),
                        )
                        publish("rate_limited", next_stage=stage)
                    interruptions = 0 if attempted else interruptions + 1
                    resumable = (blocked or "request budget exhausted" in detail.lower()
                                 or "Three consecutive" in detail)
                    if not audited or not resumable or interruptions >= 3:
                        publish("stopped", detail=detail or "See the coverage report", failed_stage=stage)
                        return 1
            publish("indicators")
            if market_analysis(["metrics", "build", "--profile", profile]):
                publish("stopped", failed_stage="indicators")
                return 1
            publish("finished_with_coverage_gaps" if had_gaps else "complete")
            return 0
        except Exception as error:
            publish("failed", detail=f"{type(error).__name__}: {error}")
            raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--resume-fundamentals", action="store_true",
                        help="Resume from the saved registry with a fresh Yahoo session")
    args = parser.parse_args()
    if args.resume_fundamentals:
        with TemporaryDirectory(prefix="market-yahoo-session-") as cache:
            raise SystemExit(run(args.config, args.profile, resume_fundamentals=True,
                                 internal_cache_dir=Path(cache)))
    raise SystemExit(run(args.config, args.profile))
