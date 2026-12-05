"""Offline regressions for historical prices, indicator warm-up and turnover."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from dataclasses import replace

import pandas as pd

from market_analysis import CacheStore, Instrument, MarketReport, ReportConfig
from market_analysis.backtesting.history import metric_frame
from market_analysis.calendars import MarketClock, utc_timestamp
from market_analysis.feature_cache import FeatureCache, Target
from market_analysis.discovery.inputs import choose_revision
from market_analysis.discovery.settings import load_settings
from market_analysis.market_caps import convert_to_usd, usd_fx_rate
from market_analysis.metrics import MetricSeries, metric_definition
from market_analysis.prices import average_volume, distance_percent, price_frame, simple_atr, weekly_bars
from market_analysis.reports.pullback_research import _run_fx_quotes, score_records, turnover_usd
from market_analysis.screen_history import frozen_instrument, frozen_us_history
from test_market_report import FakeProvider, prices


class MarketRevisionTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.config = ReportConfig(cache_dir=self.root / "data/market_cache", cache_format="csv",
                                   as_of="2026-11-06T23:00:00Z", data_mode="cache_only", ma_windows=(3,))
        self.item = Instrument("TEST", "Example", "US", "USD")
        self.store = CacheStore(self.config)

    def test_fx_pair_date_and_orientation(self):
        quote = dict(fx_currency="HKD", fx_symbol="USDHKD=X", units_per_usd=7.8,
                     observed_on="2026-11-06", expected_on="2026-11-06")
        def usd(**changes):
            return convert_to_usd(78e6, "HKD", **(quote | changes))
        self.assertEqual(usd(), (10e6, "fresh"))
        self.assertEqual(convert_to_usd(0, "HKD", **quote), (0., "fresh"))
        self.assertEqual(usd(fx_currency="CNY"), (None, "missing_fx_route"))
        self.assertEqual(usd(units_per_usd=None), (None, "missing_fx"))
        self.assertEqual(usd(units_per_usd=-2), (None, "missing_fx"))
        self.assertEqual(usd(observed_on="2026-11-05"), (10e6, "stale"))
        self.assertEqual(usd(observed_on="2026-11-07"), (None, "future_fx"))
        self.assertEqual(usd(observed_on="yesterday"), (None, "invalid_fx_date"))
        self.assertEqual(convert_to_usd(78, "USD", **quote), (78., "not_required"))
        fx = Instrument("EURUSD=X", "EUR/USD", "FX", "USD", "fx")
        rate = usd_fx_rate("EUR", fx, 1.25)
        self.assertEqual(convert_to_usd(8., "EUR", **(quote | dict(fx_currency="EUR", fx_symbol=fx.symbol,
                                                                   units_per_usd=rate))), (10., "fresh"))
        rates = _run_fx_quotes([{"fundamental.currency": "USD"}, {"fundamental.currency": "HKD",
                               "fundamental.fx_rate": "7.8", "fundamental.fx_symbol": "USDHKD=X",
                               "fundamental.fx_date": "2026-11-06"}])
        self.assertEqual(turnover_usd(78e6, "HKD", rates, "2026-11-06")[0], 10e6)
        self.assertEqual(turnover_usd(78e6, "HKD", rates, "2026-11-09")[0], None)
        rows, top = score_records({"records": [{"metrics": {"close": 30}, "turnover_fx": {"status": "stale"}}]}, {})
        self.assertEqual((rows[0]["rank"], rows[0]["ranking_status"], top), (None, "unavailable", []))

    def test_legacy_turnover_needs_matching_original_price_revision(self):
        row = {"symbol": "0005.HK", "currency": "HKD", "source_sha256": "a" * 64,
               "metrics": {"turnover_usd_20": 78e6 * 7.8}}
        with self.assertRaisesRegex(ValueError, "Legacy turnover"):
            score_records({"records": [row]}, {})
        path = self.root / "manifest.json"
        path.write_text("{}")
        correction = {"symbol": row["symbol"], "source_sha256": row["source_sha256"],
                      "metrics": {"turnover_usd_20": 10e6}, "turnover_fx": {"status": "fresh"}}
        with patch("market_analysis.reports.pullback_research.prepare_records",
                   return_value={"records": [correction]}):
            records, _ = score_records({"records": [row]}, {}, manifest_path=path)
        self.assertEqual(records[0]["metrics"]["turnover_usd_20"], 10e6)

    def test_frozen_identity_object_replay_without_alias_and_wrong_bytes(self):
        days = pd.bdate_range("2026-11-02", periods=5)
        raw = prices().iloc[:5].set_axis(days.rename("Date"))
        meta = self.store.save(self.item, raw, {})
        live, sidecar = self.store.paths(self.item.symbol)
        blob = live.read_bytes()
        digest = meta["sha256"]
        pinned = self.root / "data/objects" / digest[:2] / f"{digest}.csv"
        pinned.parent.mkdir(parents=True)
        pinned.write_bytes(blob)
        live.unlink()
        sidecar.unlink()
        row = dict(symbol=self.item.symbol, source_sha256=digest, source_identity=self.item.frozen_identity(),
                   supplemental_bars="[]", close=raw.Close.iloc[-1])
        item, replay = frozen_us_history(row, self.store, days)
        self.assertEqual(item, self.item)
        pd.testing.assert_series_equal(replay.Close, raw.Close, check_freq=False)
        self.assertRaises(ValueError, frozen_instrument, dict(row, symbol="OTHER"), self.store)
        pinned.write_bytes(blob + b" ")
        self.assertRaisesRegex(ValueError, "checksum", self.store.load_revision, self.item, digest)

    def test_cache_off_cold_and_warm_match_after_hole(self):
        dates = pd.to_datetime(["2026-11-02", "2026-11-03", "2026-11-05", "2026-11-06"])
        raw = prices().iloc[:4].set_axis(dates.rename("Date"))
        self.store.save(self.item, raw, {})
        values = []
        with patch("market_analysis.chart_series.PROJECT_DIR", self.root):
            for cache in (False, True, True):
                report = MarketReport(replace(self.config, chart_series_cache=cache), [self.item], progress=None)
                report.update()
                values.append(report.bars(self.item.symbol, "daily"))
                self.assertTrue(report.bars(self.item.symbol, "weekly").empty)
                self.assertTrue(pd.isna(values[-1]["SMA_3"].iloc[-1]))
        pd.testing.assert_frame_equal(values[0], values[1])
        pd.testing.assert_frame_equal(values[0], values[2])

    def test_drawdown_recovery_at_exact_window_and_atr_volume_policies(self):
        bars = prices().iloc[:3].copy()
        bars["Close"] = [5., 7., 6.]
        for name, expected in [("drawdown", 6/7-1), ("recovery", 6/5-1)]:
            metric = metric_definition(f"daily.{name}_3")
            series = MetricSeries(bars)
            self.assertAlmostEqual(series.latest(metric), expected)
            self.assertEqual(series.latest(metric), series.series(metric).iloc[-1])
            self.assertIsNone(MetricSeries(bars.iloc[:2]).latest(metric))
        self.assertTrue(pd.isna(simple_atr(bars, 3).iloc[-1]))
        self.assertTrue(pd.notna(simple_atr(bars, 3, require_previous=False).iloc[-1]))
        volume = pd.Series([10., 20., 60.])
        self.assertEqual(average_volume(volume, 2, include_current=True).iloc[-1], 40.)
        self.assertEqual(average_volume(volume, 2, include_current=False).iloc[-1], 15.)

    def test_us_and_hk_completed_bars_match_summary_features_and_backtest(self):
        # Thanksgiving closes the US market on Thursday, and HK trades that day.
        config = replace(self.config, as_of="2026-11-27T23:00:00Z", ma_windows=(3,))
        clock = MarketClock(config.as_of, "2026-09-01", config.close_delay_minutes)
        sessions = {}
        items = [self.item, Instrument("0005.HK", "HSBC", "HK", "HKD")]
        for item in items:
            days = clock.sessions(item.market, "2026-09-01", "2026-11-27")
            sessions[item.symbol] = days
            self.assertEqual(pd.Timestamp("2026-11-26") in days, item.market == "HK")
            raw = prices().iloc[:len(days)].set_axis(days.rename("Date"))
            raw = raw.drop(days[-12])
            # Split and dividend around an earlier exchange session; the provider
            # has already expressed OHLC on a consistent post-split share basis.
            raw.iloc[10, raw.columns.get_loc("Stock Splits")] = 2.0
            raw.iloc[25, raw.columns.get_loc("Dividends")] = 1.0
            raw.loc[:raw.index[24], "Adj Close"] = raw.Close.iloc[:25] * 0.99
            self.store.save(item, raw, {})
        targets = [Target(i.symbol, i.market, i.asset_type) for i in items]
        for basis in ("adjusted", "provider_close"):
            cfg = replace(config, price_basis=basis)
            fc = FeatureCache(cfg, self.root / "features", basis, as_of=cfg.as_of)
            names = ["daily.sma_3", "weekly.sma_3", "daily.drawdown_3"]
            snapshot, manifest = fc.build(targets, names)
            self.assertEqual(pd.Timestamp(manifest["as_of"]), pd.Timestamp(cfg.as_of))
            self.assertNotEqual(manifest["built_at"], manifest["as_of"])
            with patch("market_analysis.chart_series.PROJECT_DIR", self.root):
                for mode in (False, True, True):
                    report = MarketReport(replace(cfg, chart_series_cache=mode), items, progress=None)
                    report.update()
                    for item in items:
                        raw = report.frames[item.symbol]
                        observed = price_frame(raw.loc[raw.index.isin(sessions[item.symbol])], basis)
                        for timeframe in ("daily", "weekly"):
                            bars, expected = observed, sessions[item.symbol]
                            if timeframe == "weekly":
                                bars = weekly_bars(observed, item, clock, require_coverage=True)
                                expected = clock.completed_weeks(item.market, "W-FRI", observed.index[0]).index
                            metric = metric_definition(f"{timeframe}.sma_3")
                            history = metric_frame(bars, expected, [metric])
                            chart = report.bars(item.symbol, timeframe)
                            pd.testing.assert_series_equal(chart["SMA_3"], history.loc[chart.index, metric.name],
                                                           check_names=False, check_freq=False, check_index_type=False)
                            last = chart["SMA_3"].iloc[-1]
                            saved = snapshot.at[item.symbol, metric.name]
                            summary = report.summary(timeframe).set_index("Symbol").loc[item.symbol]
                            distance = summary["vs 3" + ("D" if timeframe == "daily" else "W") + " %"]
                            if pd.isna(last):
                                self.assertTrue(pd.isna(saved) and pd.isna(distance))
                            else:
                                self.assertAlmostEqual(last, saved)
                                self.assertAlmostEqual(distance, distance_percent(summary["Latest price"], last))

    def test_past_requested_date_does_not_backdate_observation(self):
        config = replace(self.config, data_mode="update", download_batch_size=1, max_attempts=1, retry_delay=0)
        raw = prices("2026-11-02", "2026-11-06", "B")
        report = MarketReport(config, [self.item], FakeProvider({"TEST": raw}), progress=None)
        observed = pd.Timestamp("2026-12-03T01:00:00Z")
        with patch("market_analysis.engine.utc_timestamp", side_effect=lambda value=None: observed if value is None else utc_timestamp(value)):
            report.update()
        metadata = report.metadata["TEST"]
        self.assertEqual(metadata["observed_at"], observed.isoformat())
        self.assertEqual(pd.Timestamp(metadata["requested_as_of"]), pd.Timestamp(config.as_of))
        updated = self.store.save(self.item, raw, dict(metadata, observed_at="2026-12-04T00:00:00Z"))
        self.assertEqual(updated["observed_at"], observed.isoformat())

        # Legacy last_check_at was sometimes the requested as_of and is not
        # independent evidence that this particular revision was already known.
        path, side = self.store.paths(self.item.symbol)
        legacy = json.loads(side.read_text())
        del legacy["observed_at"]
        legacy["last_check_at"] = config.as_of
        side.write_text(json.dumps(legacy))
        settings = replace(load_settings(), root=self.root)
        _, chosen, _ = choose_revision(settings, self.item.symbol, [path], pin=False)
        self.assertIsNone(chosen["available_at"])
        self.assertEqual(chosen["availability_status"], "unknown")
