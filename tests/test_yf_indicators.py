"""Check price-only coverage and the independent indicator receipts."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import pandas as pd

from market_analysis.cache import CacheStore
from market_analysis.calendars import MarketClock
from market_analysis.config import ReportConfig
from market_analysis.feature_cache import FeatureCache, Target
from market_analysis.instruments import Instrument
from market_analysis.universe_config import RateLimit
from market_analysis.yf_indicators import (
    close_coverage, queue_build, record_close_coverage, refresh_us_rs_benchmark, run_build,
)


class YFIndicatorTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.features = self.root / "features"
        self.config = ReportConfig(cache_dir=self.root / "prices", cache_format="csv",
                                   data_mode="cache_only")
        self.store = CacheStore(self.config)
        self.target = Target("TEST", "US", "stock")

    def save_prices(self, dates, symbol="TEST", asset_type="stock"):
        dates = pd.to_datetime(dates)
        prices = pd.DataFrame({
            "Open": 100., "High": 102., "Low": 99., "Close": 101., "Adj Close": 101.,
            "Volume": 1000., "Dividends": 0., "Stock Splits": 0.,
        }, index=dates).rename_axis("Date")
        return self.store.save(Instrument(symbol, symbol, "US", "USD", asset_type), prices, {})

    def test_close_coverage_checks_actual_session_when_later_prices_exist(self):
        self.save_prices(["2026-03-31", "2026-04-02"])
        meta = self.save_prices(["2026-04-01"], "FRESH")
        alias, _ = self.store.paths("FRESH")
        obj = self.root / (meta["sha256"] + ".csv")
        alias.rename(obj)
        alias.symlink_to(obj)
        counts, gaps = close_coverage(
            self.config, "US", ["TEST", "MISSING", "FRESH"], "2026-04-01",
            {"MISSING": {"notes": "No data returned"}},
        )
        self.assertEqual(counts, {"fresh": 1, "stale": 1, "missing": 1})
        self.assertEqual(gaps[0]["notes"], "No data returned")
        self.assertEqual(gaps[1]["last_date"], "2026-03-31")

    def test_retry_supersedes_queued_build_and_publishes_at_the_price_cutoff(self):
        self.save_prices(["2026-03-30", "2026-03-31", "2026-04-01", "2026-04-02"])
        with patch("market_analysis.yf_indicators.subprocess.Popen") as launch:
            daily, retry = [queue_build(
                self.root / folder, self.root / "work" / folder, self.config,
                self.features, "us", [self.target], {"US": "2026-04-01"}, (),
            ) for folder in ("daily", "retry")]
        self.assertEqual(launch.call_count, 2)
        self.assertTrue(launch.call_args.kwargs["start_new_session"])
        daily_log = Path(daily["status_file"])
        retry_log = Path(retry["status_file"])
        self.assertEqual(json.loads(retry_log.read_bytes())["stage"], "queued")
        run_build(Path(daily["plan_file"]))
        self.assertEqual(json.loads(daily_log.read_bytes())["stage"], "superseded")
        with patch("market_analysis.yf_indicators._build_rs_history", return_value=({}, {})):
            run_build(Path(retry["plan_file"]))
        self.assertEqual(json.loads(retry_log.read_bytes())["stage"], "complete")
        frame, manifest = FeatureCache(self.config, self.features, "us").load()
        self.assertEqual(frame.at["TEST", "daily.date"], "2026-04-01")
        self.assertEqual(manifest["expected_dates"]["US"], ["2026-04-01", "2026-03-27"])

    def test_background_worker_rebuilds_rs_history_through_the_price_cutoff(self):
        clock = MarketClock("2026-04-02T23:00:00Z", "2024-01-01")
        dates = clock.schedule("US").loc["2024-01-01":"2026-04-02"].index
        targets = [Target(f"TICK{n}", "US", "stock") for n in range(12)]
        for n, symbol in enumerate([target.symbol for target in targets] + ["^GSPC"]):
            close = pd.Series([100 * (1 + n / 10000) ** t for t in range(len(dates))], index=dates)
            raw = pd.DataFrame({"Open": close, "High": close + 1, "Low": close - 1, "Close": close,
                                "Adj Close": close, "Volume": 1000., "Dividends": 0., "Stock Splits": 0.})
            self.store.save(Instrument(symbol, symbol, "US", "USD",
                                       "index" if symbol == "^GSPC" else "stock"), raw.rename_axis("Date"), {})
        registry = self.root / "data" / "universe" / "registry" / "us.json"
        registry.parent.mkdir(parents=True)
        registry.write_text(json.dumps({"records": {
            target.symbol: {"selected": True, "market": "US", "asset_type": "stock"} for target in targets
        }}))
        with patch("market_analysis.yf_indicators.subprocess.Popen"):
            job = queue_build(self.root / "daily", self.root / "work", self.config, self.features,
                              "us", targets, {"US": "2026-04-01"}, (), workers=2)
        with (
            patch("market_analysis.yf_indicators.PROJECT_DIR", self.root),
            patch("market_analysis.rs_history.PROJECT_DIR", self.root),
            patch("market_analysis.rs_history.POINTERS", self.root / "data" / "rs_ratings"),
        ):
            run_build(Path(job["plan_file"]))
        status = json.loads(Path(job["status_file"]).read_bytes())
        self.assertEqual(status["stage"], "complete", status)
        rs_status = status["rs_history"]["US"]
        self.assertEqual(rs_status["stage"], "complete")
        receipt = json.loads(Path(rs_status["receipt"]).read_bytes())
        self.assertEqual(receipt["end"], "2026-04-01")
        self.assertEqual(receipt["method"], "fred6724-v1")
        frame, manifest = FeatureCache(self.config, self.features, "us").load()
        self.assertEqual(frame["daily.rs_rating"].count(), 12)
        self.assertEqual(frame["weekly.rs_rating"].count(), 12)
        self.assertEqual(manifest["rs_rating"]["markets"]["US"]["rating_sha256"], receipt["rating_sha256"])

    def test_us_benchmark_refresh_uses_the_same_pacing_and_skips_a_fresh_close(self):
        trial = Mock()
        policy = RateLimit()
        with (
            patch("market_analysis.yf_indicators.NetworkGuard") as guard,
            patch("market_analysis.yf_indicators.YahooProvider") as provider,
            patch("market_analysis.yf_indicators.MarketReport") as report,
            patch("market_analysis.yf_indicators.consolidate_assets"),
            patch("market_analysis.yf_indicators.audit_assets", return_value={"errors": []}),
        ):
            report.return_value.update.side_effect = lambda: self.save_prices(["2026-04-01"], "^GSPC", "index")
            first = refresh_us_rs_benchmark(self.config, "2026-04-01", policy, trial=trial)
            second = refresh_us_rs_benchmark(self.config, "2026-04-01", policy, trial=trial)
        self.assertEqual(first, second)
        self.assertEqual(first["status"], "fresh")
        guard.assert_called_once_with(policy)
        trial.apply.assert_called_once_with(guard.return_value)
        self.assertEqual(provider.call_args.kwargs["guard"], guard.return_value)
        self.assertEqual(report.call_args.args[1][0].asset_type, "index")

    def test_retry_receipt_counts_untouched_prices_and_recovered_targets(self):
        self.save_prices(["2026-04-01"])
        baseline = self.root / "baseline"
        baseline.mkdir()
        (baseline / "US_close_gaps.json").write_text('[{"symbol":"TEST"}]')
        markets = {"US": {"target_close": "2026-04-01"}}
        rows = [{"symbol": symbol, "market": "US"} for symbol in ("TEST", "ALREADY-FRESH")]
        checks = self.root / "checks"
        record_close_coverage(self.config, markets, rows, checks, self.root / "work",
                              baseline_checks=baseline)
        self.assertEqual(markets["US"]["daily"], {"fresh": 2})
        self.assertEqual(json.loads((checks / "US_close_gaps.json").read_bytes()), [])
