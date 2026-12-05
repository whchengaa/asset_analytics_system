import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from market_analysis.backtesting.raschke_pullback import replay
from market_analysis.paths import CONFIG_DIR
from market_analysis.raschke import directional_strength, pullback_levels
from market_analysis.screen_rules import load_screen


class RaschkeTest(unittest.TestCase):
    def test_wilder_seed_flat_and_reversal(self):
        highs = pd.Series([10., 11., 12., 11., 10.])
        bars = pd.DataFrame({"High": highs, "Low": highs - 1})
        adx, positive = directional_strength(bars, 2)
        # DM means on bar 3 are both .5. DX is then zero; initial ADX = (100 + 0)/2.
        np.testing.assert_allclose(adx, [np.nan, np.nan, np.nan, 50., 50.], equal_nan=True)
        self.assertEqual(positive.tolist(), [False, False, True, False, False])
        adx, _ = directional_strength(bars * 0 + 10, 2)
        self.assertEqual(adx.iloc[-1], 0.)

    def test_first_touch_frozen_peak_and_no_future_bars(self):
        close = pd.Series([90.] * 29 + [100., 109., 94., 96., 94., 97.])
        bars = pd.DataFrame({"Close": close, "Low": close - .5, "High": close + .5})
        bars.loc[31, "Low"] = 91.
        strength = pd.Series([28.] * 29 + [31., 34., 29., 26., 25., 24.])
        def indicators(frame):
            return strength.loc[frame.index], pd.Series(True, index=frame.index)

        with patch("market_analysis.raschke.directional_strength", indicators):
            result = pullback_levels(bars)
            self.assertEqual(list(result.index[result.raschke_confirmed.eq(1)]), [32])
            self.assertEqual(result.raschke_stop[32], 91.)
            self.assertEqual(result.raschke_target[32], 109.5)
            pd.testing.assert_frame_equal(result.iloc[:33], pullback_levels(bars.iloc[:33]))
            bars.loc[31, "High"] = 111.  # Old target already traded on the touch day.
            self.assertFalse(pullback_levels(bars).raschke_confirmed.eq(1).any())

    def test_open_only_fills_censoring_and_costs(self):
        rule = load_screen(CONFIG_DIR / "screens/us_raschke_daily_pullback.toml").rule
        frame = pd.DataFrame({"daily.status": "fresh", "daily.close": 100., "daily.raschke_stop": 98.,
                              "daily.raschke_target": 105., "daily.median_traded_value_20": 2e7,
                              "daily.raschke_confirmed": [1., 0., 0.], "Open": [99., 100., 94.],
                              "Close": [100., 97., 95.]}, index=pd.date_range("2025-02-03", periods=3))
        row, = replay(frame, rule)
        self.assertEqual((row["exit_reason"], row["nights"]), ("stop_close", 1))
        self.assertAlmostEqual(row["net_r"], (94 * .999 - 100 * 1.001) / 2)
        self.assertEqual(replay(frame.iloc[:2], rule)[0]["status"], "open_at_boundary")
        frame.iloc[1, frame.columns.get_loc("Open")] = 101.
        self.assertEqual(replay(frame, rule)[0]["status"], "unfilled")
        frame.iloc[1, frame.columns.get_loc("Open")] = 95.
        self.assertEqual(replay(frame, rule)[0]["exit_reason"], "opened_below_stop")
        frame["daily.raschke_target"] = 104.9
        self.assertFalse(replay(frame, rule))
