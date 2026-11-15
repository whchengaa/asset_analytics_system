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
