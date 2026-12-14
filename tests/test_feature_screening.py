"""Offline correctness checks for metric coverage, caching and rule evaluation."""
from dataclasses import replace
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd

from market_analysis.cache import CacheStore
from market_analysis.config import ReportConfig
from market_analysis.engine import MarketReport
from market_analysis.feature_cache import FeatureCache, Target
from market_analysis.instruments import Instrument
from market_analysis.market_caps import market_cap_frame
from market_analysis.metrics import MARKET_CAP_USD, MetricSeries, metric_definition
from market_analysis.relative_strength import fred_ratings, fred_scores
from market_analysis.screen_rules import evaluate_rule, validate_rule


def bars(dates, close=None):
    values = pd.Series(range(100, 100 + len(dates)), index=dates, dtype=float) if close is None else close
    return pd.DataFrame({
        "Open": values - 1, "High": values + 2, "Low": values - 2, "Close": values,
        "Adj Close": values, "Volume": 1000., "Dividends": 0., "Stock Splits": 0.,
    }, index=dates).rename_axis("Date")


class FeatureTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.item = Instrument("TEST", "Test", "US", "USD")
        self.config = ReportConfig(cache_dir=self.root / "prices", output_dir=self.root / "reports",
                                   as_of="2026-04-02T23:00:00Z", data_mode="cache_only",
                                   show_bollinger=True, chart_series_cache=True)
        self.cache = FeatureCache(self.config, self.root / "features", "test", as_of=self.config.as_of)
        self.targets = [Target("TEST", "US", "stock")]
        dates = self.cache.clock.sessions("US", pd.Timestamp("2021-01-04"), pd.Timestamp("2026-04-10"))
        self.raw = bars(dates)
        self.store = CacheStore(self.config)

    def test_completed_holiday_week_matches_chart_series_and_reuses_snapshot(self):
        self.store.save(self.item, self.raw, {})
        first, manifest = self.cache.build(self.targets)
        row = first.loc["TEST"]
        self.assertEqual(row["weekly.date"], "2026-04-02")
        self.assertEqual(row["weekly.period"], "2026-04-03")
        self.assertEqual(row["daily.date"], "2026-04-02")
        report = MarketReport(self.config, [self.item], progress=None)
        report.update()
        with patch("market_analysis.chart_series.PROJECT_DIR", self.root):
            for timeframe in ("daily", "weekly"):
                series = report.bars("TEST", timeframe).iloc[-1]
                for metric, column in (("sma_200", "SMA_200"), ("rsi_14", "RSI_14"),
                                       ("bb_20_2_upper", "BB_upper")):
                    self.assertAlmostEqual(row[f"{timeframe}.{metric}"], series[column])
            report._computed.clear()
            with patch("market_analysis.engine.add_indicators", side_effect=AssertionError("cache miss")):
                self.assertEqual(report.bars("TEST", "weekly")["Source Date"].iloc[-1], pd.Timestamp("2026-04-02"))
        with patch.object(self.cache, "_calculate", side_effect=AssertionError("cache miss")):
            second, saved = self.cache.build(self.targets)
        self.assertEqual(saved["generation"], manifest["generation"])
        pd.testing.assert_frame_equal(first, second)

    def test_new_metric_resume_and_source_correction(self):
        self.store.save(self.item, self.raw, {})
        self.cache.build(self.targets)
        original = self.cache._calculate
        with patch.object(self.cache, "_calculate", wraps=original) as calls:
            data, _ = self.cache.build(self.targets, ["daily.sma_30"])
            self.assertEqual([m.name for m in calls.call_args.args[3]], ["daily.sma_30"])
        old = data.at["TEST", "daily.sma_30"]
        with patch.object(self.cache, "_publish", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.cache.build(self.targets, ["daily.sma_30", "weekly.rsi_7"])
        with patch.object(self.cache, "_calculate", side_effect=AssertionError("checkpoint ignored")):
            data, _ = self.cache.build(self.targets, ["daily.sma_30", "weekly.rsi_7"])
        self.assertEqual(data.at["TEST", "weekly.rsi_7"], 100)
        corrected = self.raw.copy()
        corrected.loc["2026-04-02", ["Open", "High", "Low", "Close", "Adj Close"]] += 50
        self.store.save(self.item, corrected, {})
        data, _ = self.cache.build(self.targets, ["daily.sma_30"])
        self.assertGreater(data.at["TEST", "daily.sma_30"], old)
        self.assertTrue(pd.isna(data.at["TEST", "weekly.rsi_7"]))

    def test_missing_sessions_and_not_rule(self):
        dates = pd.to_datetime(["2026-03-30", "2026-03-31", "2026-04-02"])
        self.store.save(self.item, bars(dates), {})
        frame, _ = self.cache.build(self.targets)
        row = frame.loc["TEST"]
        self.assertEqual(row["daily.history_gaps"], 1)
        self.assertEqual(row["weekly.status"], "missing")
        self.assertTrue(pd.isna(row["daily.sma_10"]))
        rule = {"not": {"metric": "daily.sma_10", "op": ">", "value": 100}}
        validate_rule(rule, set())
        self.assertTrue(pd.isna(evaluate_rule(rule, frame).iloc[0]))
        valid = {"any": [rule, {"metric": "daily.close", "op": ">", "value": 100}]}
        self.assertTrue(evaluate_rule(valid, frame).iloc[0])

    def test_rs_rating_uses_last_completed_week_and_invalidates_on_history_change(self):
        config = replace(self.config, as_of="2026-04-01T23:00:00Z")
        cache = FeatureCache(config, self.root / "features", "test", as_of=config.as_of)
        prices = bars(self.raw.index, pd.Series(100., index=self.raw.index))
        self.store.save(self.item, prices, {})
        saved = pd.DataFrame({"symbol": ["TEST", "TEST"], "session": ["2026-03-27", "2026-04-01"],
                              "rating": [61, 84]})
        with patch("market_analysis.feature_cache.rating_receipt", return_value=None):
            first, manifest = cache.build(self.targets)
        self.assertTrue(pd.isna(first.at["TEST", "daily.rs_rating"]))
        self.assertEqual(manifest["rs_rating"]["markets"], {})
        receipt = {"rating_sha256": "first", "benchmark": {"symbol": "^GSPC"}, "ratings": "frozen"}
        with patch("market_analysis.feature_cache.rating_receipt", return_value=receipt), \
                patch("market_analysis.feature_cache.load_ratings", return_value=saved):
            frame, manifest = cache.build(self.targets)
        self.assertEqual(frame.at["TEST", "daily.rs_rating"], 84)
        self.assertEqual(frame.at["TEST", "weekly.rs_rating"], 61)
        self.assertEqual(frame.at["TEST", "weekly.date"], "2026-03-27")
        with patch("market_analysis.feature_cache.rating_receipt", return_value={**receipt, "rating_sha256": "second"}), \
                patch("market_analysis.feature_cache.load_ratings", return_value=saved.iloc[:1]), \
                patch.object(cache, "_calculate", wraps=cache._calculate) as call:
            corrected, _ = cache.build(self.targets)
        self.assertEqual({m.name for m in call.call_args.args[3]}, {"daily.rs_rating", "weekly.rs_rating"})
        self.assertTrue(pd.isna(corrected.at["TEST", "daily.rs_rating"]))
        self.assertEqual(corrected.at["TEST", "weekly.rs_rating"], 61)

    def test_fred_rating_has_exact_bands_and_uses_verified_ipo_history(self):
        sessions = pd.bdate_range("2026-01-02", periods=64)
        benchmark = pd.Series(100., index=sessions)
        closes = pd.DataFrame({"NEW": benchmark, "UNKNOWN": benchmark})
        closes.iloc[-1] = 200
        scores = fred_scores(closes, benchmark, short_history=["NEW"])
        self.assertTrue(scores.UNKNOWN.isna().all())
        self.assertEqual(scores.NEW.iloc[-1], 200)
        self.assertEqual(fred_ratings([10, 99.04, 117.11, 195.93, 200],
                                      [195.93, 117.11, 99.04, 91.66, 80.96, 53.64, 24.86]).tolist(),
                         [1, 70, 90, 99, 99])

    def test_current_week_can_remain_unfinished_and_cache_reads_verified_bytes(self):
        config = replace(self.config, as_of="2026-04-01T21:30:00Z", close_delay_minutes=0)
        self.store.save(self.item, self.raw, {})
        with patch("market_analysis.cache.pd.read_parquet", wraps=pd.read_parquet) as decode:
            data, _ = FeatureCache(config, self.root / "features", "test", as_of=config.as_of).build(self.targets)
        row = data.loc["TEST"]
        self.assertEqual(row["weekly.date"], "2026-03-27")
        self.assertEqual(row["weekly.status"], "fresh")
        self.assertTrue(any(isinstance(call.args[0], BytesIO) for call in decode.call_args_list))

    def test_green_candles_count_close_above_open_and_require_twenty_observations(self):
        raw = self.raw.iloc[:20].copy()
        raw.iloc[-5:, raw.columns.get_loc("Open")] = raw["Close"].iloc[-5:]
        metric = metric_definition("daily.green_candles_20")
        self.assertIsNone(MetricSeries(raw.iloc[:-1]).latest(metric))
        self.assertEqual(MetricSeries(raw).latest(metric), 15)
        raw.iloc[0, raw.columns.get_loc("Open")] = float("nan")
        self.assertIsNone(MetricSeries(raw).latest(metric))

    def test_usd_market_cap_converts_hkd_and_rejects_stale_and_future_values(self):
        now = "2026-04-04T08:00:00Z"
        rates = pd.Series([7.8, 8.0], index=pd.to_datetime(["2026-04-03", "2026-04-06"]))
        self.store.save(Instrument("USDHKD=X", "USD/HKD", "FX", "HKD", "fx"), bars(rates.index, rates), {})
        hkd_cap = {"market_cap": 4_680_000_000, "market_cap_currency": "HKD", "fetched_at": now}
        caps = market_cap_frame(["HK", "STALE", "FUTURE", "EXACT", "MISSING"], self.config, now=now,
                                snapshots={
                                    "HK": hkd_cap,
                                    "STALE": dict(hkd_cap, fetched_at="2026-04-02T08:00:00Z"),
                                    "FUTURE": dict(hkd_cap, fetched_at="2026-04-04T09:00:00Z"),
                                    "EXACT": {"market_cap": 500_000_000, "market_cap_currency": "USD",
                                              "fetched_at": now},
                                })
        self.assertAlmostEqual(caps.at["HK", MARKET_CAP_USD], 600_000_000)
        self.assertEqual(caps.at["HK", "fundamental.fx_date"], "2026-04-03")
        rule = {"metric": MARKET_CAP_USD, "op": ">", "value": 500_000_000}
        results = evaluate_rule(rule, caps)
        self.assertTrue(results.at["HK"])
        self.assertFalse(results.at["EXACT"])
        self.assertTrue(results.loc[["STALE", "FUTURE", "MISSING"]].isna().all())
        self.assertTrue(evaluate_rule(rule, caps, allow_stale=True).at["STALE"])


if __name__ == "__main__":
    unittest.main()
