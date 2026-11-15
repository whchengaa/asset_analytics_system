"""HK nominal closes are distinct from traded-range data; raw values stay intact."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pandas as pd
from pandas.testing import assert_frame_equal

from market_analysis.config import ReportConfig
from market_analysis.engine import MarketReport
from market_analysis.instruments import Instrument
from market_analysis.prices import normalise_daily, hk_close_range_dates


class HKPriceSemanticsTests(unittest.TestCase):
    def setUp(self):
        self.item = Instrument("0122.HK", "Crocodile", "HK", "HKD")
        self.frame = pd.DataFrame({"Open": [1.395], "High": [1.395], "Low": [1.395],
            "Close": [1.4], "Adj Close": [1.4], "Volume": [2000.],
            "Dividends": [0.], "Stock Splits": [0.]},
            index=pd.DatetimeIndex(["2026-11-06"], name="Date"))

    def test_nominal_close_difference_is_flagged_without_altering_values(self):
        result = normalise_daily(self.frame, self.item)
        assert_frame_equal(result, self.frame)
        self.assertEqual(hk_close_range_dates(result, self.item), ["2026-11-06"])
        result, rejected = normalise_daily(self.frame, self.item, quarantine=True)
        self.assertTrue(rejected.empty)
        assert_frame_equal(result, self.frame)

    def test_other_markets_and_hk_open_range_errors_stay_strict(self):
        for item in [replace(self.item, market="US", currency="USD"),
                     replace(self.item, market="CRYPTO", currency="USD", asset_type="crypto")]:
            with self.assertRaisesRegex(ValueError, "OHLC"):
                normalise_daily(self.frame, item)
        for column, value in [("Open", 1.5), ("High", 1.3), ("Close", -1), ("Volume", -1)]:
            frame = self.frame.copy(); frame.loc[:, column] = value
            with self.assertRaises(ValueError):
                normalise_daily(frame, self.item)

    def test_market_warning_and_provenance_survive_cache_reload(self):
        with TemporaryDirectory() as temp:
            config = ReportConfig(cache_dir=Path(temp)/"cache", output_dir=Path(temp)/"output",
                as_of="2026-11-08T12:00:00Z", fetch_start="2016-11-08", extended_quotes=False)
            class Provider:
                def fetch(inner, symbols, start, end):
                    return {self.item.symbol: self.frame}
            report = MarketReport(config, [self.item], Provider(), progress=None)
            report.update()
            self.assertEqual(report.records[self.item.symbol]["Status"], "fresh")
            self.assertEqual(report.metadata[self.item.symbol]["hk_close_range_review"]["count"], 1)
            offline = MarketReport(replace(config, data_mode="cache_only"), [self.item], progress=None)
            offline.update()
            self.assertIn("individual bars unverified", offline.records[self.item.symbol]["Notes"])
            assert_frame_equal(offline.frames[self.item.symbol], self.frame)
