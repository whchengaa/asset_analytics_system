"""Coverage and evidence checks for the US Stage 1-to-2 screener."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
import pandas as pd

from market_analysis.paths import CONFIG_DIR
from market_analysis.screen_rules import load_screen
from market_analysis.stage2 import Stage2Settings, _recovery, trend_template
from market_analysis.stage2_screen import OHLCV, _add_quote_bars, _official_rs, sector_order


class Stage2Tests(unittest.TestCase):
    def test_template_requires_the_full_average_stack(self):
        screen = load_screen(CONFIG_DIR / "screens/us_stage1_to_stage2.toml")
        close = np.linspace(25, 110, 320)
        bars = pd.DataFrame({"Close": close, "High": close + 0.5, "Low": close - 0.5})
        trend, _, _ = trend_template(bars, screen.stage2)
        self.assertTrue(trend["trend_template_price"])
        self.assertTrue(trend["preferred_sma200_rise"])

        # Price above the 150-day and 200-day lines still fails below the 50-day line.
        bars.loc[319] = [100, 100.5, 99.5]
        trend, _, _ = trend_template(bars, screen.stage2)
        self.assertGreater(trend["close"], trend["sma150"])
        self.assertGreater(trend["sma50"], trend["close"])
        self.assertFalse(trend["trend_template_price"])

    def test_staircase_needs_a_supported_rebound(self):
        closes = np.array([100] * 55 + [101, 104, 108, 112, 109, 105, 103, 105, 109, 113, 116,
                                       115, 112, 109, 111, 114, 116], dtype=float)
        days = pd.bdate_range("2026-05-01", periods=len(closes))
        frame = pd.DataFrame({"Close": closes, "High": closes + 0.5, "Low": closes - 0.5,
                              "Volume": 1000.0}, index=days)
        settings = Stage2Settings()
        self.assertEqual(_recovery(frame, days[55], settings)[0], "missing_supported_recovery")
        frame.loc[days[66:69], "Volume"] = 250
        frame.loc[days[69:], "Volume"] = 1500
        result, evidence = _recovery(frame, days[55], settings)
        self.assertEqual(result, "passed")
        self.assertEqual(evidence["recovery_sessions"], 3)
        self.assertGreater(evidence["recovery_volume_ratio"], 1)

    def test_supplement_requires_a_contiguous_tail_on_the_same_price_basis(self):
        days = pd.to_datetime(["2026-11-27", "2026-11-30", "2026-12-01"])
        observations = [dict(zip(OHLCV, row, strict=True)) for row in (
            (10, 11, 9, 10, 1000), (11, 12, 10, 11.5, 1200), (11.5, 12.5, 11, 12, 1500),
        )]
        raw = pd.DataFrame(observations[:1], index=days[:1])
        quotes = dict(zip(days, observations, strict=True))
        merged, records = _add_quote_bars(raw, quotes, days)
        self.assertEqual(list(merged.index), list(days))
        self.assertEqual(len(records), 2)
        self.assertEqual(_add_quote_bars(raw, {days[0]: quotes[days[0]], days[2]: quotes[days[2]]}, days)[1], [])
        quotes[days[0]]["Close"] = 5
        self.assertEqual(_add_quote_bars(raw, quotes, days)[1], [])

    def test_sector_rank_uses_count_then_name(self):
        frame = pd.DataFrame({"sector": ["Technology", "Industrials", "Healthcare", "Technology"]})
        self.assertEqual(sector_order(frame), [("Technology", 2), ("Healthcare", 1), ("Industrials", 1)])

    def test_official_ratings_must_match_the_screen_session(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "rs.csv"
            path.write_text("symbol,session,rs_rating\nPLMR,2026-12-01,94\n")
            self.assertEqual(_official_rs(path, pd.Timestamp("2026-12-01")), {"PLMR": 94})
            with self.assertRaises(ValueError):
                _official_rs(path, pd.Timestamp("2026-12-02"))
