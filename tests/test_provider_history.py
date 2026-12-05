"""Identity/history reuse must preserve raw data and all validation boundaries."""

from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import pandas as pd
from pandas.testing import assert_frame_equal

from market_analysis.config import ReportConfig
from market_analysis.engine import MarketReport
from market_analysis.instruments import Instrument
from market_analysis.network import DownloadPaused
from market_analysis.provider import YahooProvider


class HistoryReuseTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        root = Path(self.temp.name)
        self.frame = pd.DataFrame(
            {"Open": 10., "High": 12., "Low": 9., "Close": 11.,
             "Adj Close": 10.5, "Volume": 100., "Dividends": 0., "Stock Splits": 0.},
            index=pd.date_range("2026-11-05", "2026-11-09", tz="America/New_York"),
        ).rename_axis("Date")
        self.ticker = SimpleNamespace(
            history=Mock(return_value=self.frame),
            get_history_metadata=Mock(return_value={"instrumentType": "EQUITY", "currency": "USD",
                "exchangeName": "NMS", "exchangeTimezoneName": "America/New_York"}),
        )
        self.provider = YahooProvider.__new__(YahooProvider)
        self.provider.config = ReportConfig(cache_dir=root / "cache", output_dir=root / "output",
            as_of="2026-11-08T12:00:00Z", fetch_start="2016-11-08", metadata_source="history",
            prefetch_history_for_metadata=True, extended_quotes=False, max_attempts=1)
        self.provider.guard = SimpleNamespace(job=nullcontext, check=Mock())
        self.provider.session = None
        self.provider._prefetched_history = {}
        self.provider.yf = SimpleNamespace(Ticker=lambda *args, **kwargs: self.ticker)
        self.provider._download = Mock(return_value={})

    def tearDown(self):
        self.temp.cleanup()

    def test_identity_then_history_reuses_same_unmodified_response(self):
        info = self.provider.describe("TEST")
        self.assertEqual(info["quoteType"], "EQUITY")
        result = self.provider.fetch(["TEST"], pd.Timestamp("2016-11-08"), pd.Timestamp("2026-11-07"))
        assert_frame_equal(result["TEST"], self.frame)
        self.provider._download.assert_not_called()
        args = self.ticker.history.call_args.kwargs
        self.assertFalse(args["auto_adjust"])
        self.assertFalse(args["repair"])
        self.assertTrue(args["actions"])

    def test_uncaptured_symbols_or_uncovered_ranges_use_normal_downloader(self):
        self.provider.describe("TEST")
        self.provider._download.return_value = {"OTHER": self.frame}
        self.provider.fetch(["TEST", "OTHER"], pd.Timestamp("2016-11-08"), pd.Timestamp("2026-11-07"))
        self.assertEqual(self.provider._download.call_args.args[0], ["OTHER"])
        self.provider.fetch(["TEST"], pd.Timestamp("2010-01-01"), pd.Timestamp("2026-11-07"))
        self.assertEqual(self.provider._download.call_args.args[0], ["TEST"])

    def test_market_report_still_excludes_incomplete_and_future_observations(self):
        self.provider.describe("TEST")
        item = Instrument("TEST", "Test", "US", "USD")
        report = MarketReport(self.provider.config, [item], self.provider, progress=None)
        report.update()
        self.assertEqual(report.frames["TEST"].index.max(), pd.Timestamp("2026-11-06"))
        self.assertEqual(report.records["TEST"]["Status"], "fresh")
        self.provider._download.assert_not_called()

    def test_maximum_history_keeps_older_rows_and_excludes_future_observations(self):
        old_row = self.frame.iloc[:1].set_axis(
            pd.DatetimeIndex(["1980-12-12"], tz="America/New_York", name="Date")
        )
        self.provider._download.return_value = {"TEST": pd.concat([old_row, self.frame])}
        item = Instrument("TEST", "Test", "US", "USD")
        config = replace(self.provider.config, maximum_history=True)
        report = MarketReport(config, [item], self.provider, progress=None)
        report.update()
        self.provider._download.assert_called_once_with(
            ["TEST"], period="max", interval="1d", actions=True, ignore_tz=True
        )
        frame, meta = report.cache.load(item)
        self.assertEqual(frame.index.min(), pd.Timestamp("1980-12-12"))
        self.assertEqual(frame.index.max(), pd.Timestamp("2026-11-06"))
        self.assertEqual(meta["maximum_history_response"]["completed_rows"], 3)

    def test_maximum_history_preserves_cache_if_yahoo_returns_less_coverage(self):
        item = Instrument("TEST", "Test", "US", "USD")
        config = replace(self.provider.config, maximum_history=True)
        report = MarketReport(config, [item], self.provider, progress=None)
        initial_rows = self.frame.iloc[:2].tz_localize(None)
        report.cache.save(item, initial_rows, {"history_checked_start": "2026-11-05"})
        path, metadata_path = report.cache.paths(item.symbol)
        before = path.read_bytes(), metadata_path.read_bytes()
        self.provider._download.return_value = {"TEST": self.frame.iloc[1:]}
        report.update()
        self.assertTrue(report.records["TEST"]["Refresh failed"])
        self.assertEqual((path.read_bytes(), metadata_path.read_bytes()), before)

    def test_japan_maximum_history_can_predate_exchange_calendar_coverage(self):
        index = pd.DatetimeIndex(["1995-01-04", "2026-11-06"], name="Date")
        self.provider._download.return_value = {"1234.T": self.frame.iloc[:2].set_axis(index)}
        item = Instrument("1234.T", "Test Japan", "JP", "JPY")
        config = replace(self.provider.config, maximum_history=True)
        report = MarketReport(config, [item], self.provider, progress=None)
        report.update()
        self.assertEqual(report.frames[item.symbol].index.min(), pd.Timestamp("1995-01-04"))
        self.assertIn("predate exchange calendar coverage", report.records[item.symbol]["Notes"])

    def test_compatible_maximum_history_can_extend_cache_and_retain_the_latest_row(self):
        config = replace(self.provider.config, maximum_history=True)
        item = Instrument("TEST", "Test", "US", "USD")
        report = MarketReport(config, [item], self.provider, progress=None)
        report.cache.save(item, self.frame.iloc[:2].tz_localize(None), {})
        older_row = self.frame.iloc[:1].set_axis(
            pd.DatetimeIndex(["1980-12-12"], tz="America/New_York", name="Date")
        )
        self.provider._download.return_value = {"TEST": pd.concat([older_row, self.frame.iloc[:1]])}
        report.update()
        frame, metadata = report.cache.load(item)
        self.assertEqual(list(frame.index), list(pd.to_datetime(["1980-12-12", "2026-11-05", "2026-11-06"])))
        self.assertEqual(metadata["maximum_history_response"]["retained_cached_rows"], 1)
        self.assertEqual(report.records[item.symbol]["Status"], "fresh")

    def test_reports_do_not_prefetch_and_a_paused_guard_still_stops_reuse(self):
        self.provider.config.prefetch_history_for_metadata = False
        self.provider.describe("TEST")
        self.ticker.history.assert_not_called()
        self.provider.guard.check.side_effect = DownloadPaused("simulated cooldown")
        with self.assertRaises(DownloadPaused):
            self.provider.fetch(["TEST"], pd.Timestamp("2016-11-08"), pd.Timestamp("2026-11-07"))

    def tz_cache(self):
        values = {}
        cache = SimpleNamespace(lookup=lambda symbol: values.get(symbol),
            store=lambda symbol, value: values.pop(symbol, None) if value is None else values.update({symbol: value}))
        self.provider.yf.cache = SimpleNamespace(get_tz_cache=lambda: cache)
        self.provider.configure_listing_timezones([
            {"symbol": "TEST", "market": "US", "source_records": [
                {"symbol": "TEST", "market": "US", "source": "nasdaq"}]},
            {"symbol": "GUESS", "market": "US", "source_records": []},
        ])
        return values

    def test_official_timezone_hint_is_verified_by_yahoo_metadata(self):
        values = self.tz_cache()
        self.ticker.history.side_effect = lambda **kwargs: (
            self.frame if values.get("TEST") == "America/New_York" else self.fail("Timezone hint missing")
        )
        self.provider.describe("TEST")
        self.assertEqual(values, {"TEST": "America/New_York"})
        self.assertNotIn("GUESS", self.provider.listing_timezones)

    def test_mainland_etf_timezone_hint_requires_the_matching_fund_directory(self):
        sh_record = {"symbol": "510300.SS", "market": "SH", "kind": "etf", "source": "sse_etfs"}
        sz_record = {"symbol": "159919.SZ", "market": "SZ", "kind": "etf", "source": "szse_etfs"}
        self.provider.configure_listing_timezones([
            {"symbol": "510300.SS", "market": "SH", "asset_type": "etf", "source_records": [sh_record]},
            {"symbol": "159919.SZ", "market": "SZ", "asset_type": "etf", "source_records": [sz_record]},
            {"symbol": "159915.SZ", "market": "SZ", "asset_type": "etf",
             "source_records": [{**sz_record, "symbol": "159915.SZ", "source": "sse_etfs"}]},
        ])
        self.assertEqual(self.provider.listing_timezones, {
            "510300.SS": "Asia/Shanghai",
            "159919.SZ": "Asia/Shanghai",
        })

    def test_conflicting_or_failed_chart_removes_unverified_timezone_hint(self):
        values = self.tz_cache()
        self.ticker.get_history_metadata.return_value["exchangeTimezoneName"] = "Asia/Tokyo"
        with self.assertRaisesRegex(ValueError, "conflicts with official"):
            self.provider.describe("TEST")
        self.assertEqual(values, {})
        self.assertNotIn("TEST", self.provider._prefetched_history)
        self.ticker.history.side_effect = DownloadPaused("simulated HTTP block")
        with self.assertRaises(DownloadPaused):
            self.provider.describe("TEST")
        self.assertEqual(values, {})

    def test_invalid_prefetched_sample_retries_with_a_fresh_download(self):
        bad = self.frame.copy()
        bad.loc[:, "Open"] = 0.
        self.ticker.history.return_value = bad
        self.provider.config = replace(self.provider.config, max_attempts=2, retry_delay=0,
            quarantine_invalid_rows=True)
        self.provider.describe("TEST")
        self.provider._download.return_value = {"TEST": self.frame}
        item = Instrument("TEST", "Test", "US", "USD")
        report = MarketReport(self.provider.config, [item], self.provider, progress=None)
        with patch("market_analysis.calendars.utc_timestamp", return_value=pd.Timestamp("2026-11-08T12:00:00Z")):
            report.update()
        self.assertEqual(report.records["TEST"]["Status"], "fresh")
        self.provider._download.assert_called_once()
        self.assertEqual(self.provider._download.call_args.kwargs["end"], "2026-11-09")
        self.assertEqual(report.frames["TEST"].index.max(), pd.Timestamp("2026-11-06"))
        self.assertNotIn("TEST", self.provider._prefetched_history)
