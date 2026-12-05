"""Regression tests for the documented daily setup and breakout rules."""

import unittest

import numpy as np
import pandas as pd

from market_analysis.backtesting.pattern_breakouts import replay
from market_analysis.pattern_screen import _complete_tail
from market_analysis.patterns import PatternSettings, scan_patterns


def candles(closes, volumes):
    close = np.asarray(closes, dtype=float)
    return pd.DataFrame(
        {"Open": close - 0.10, "High": close + 0.40, "Low": close - 0.40,
         "Close": close, "Volume": np.asarray(volumes, dtype=float)},
        index=pd.bdate_range("2024-01-01", periods=len(close)),
    )


def vcp_history():
    pivots = [0, 235, 249, 261, 270, 278, 284, 289]
    prices = [30, 99.6, 78.4, 97.6, 87.4, 96.6, 92.55, 96]
    return candles(np.interp(np.arange(290), pivots, prices), [1200] * 278 + [500] * 12)


def cup_history(*, rounded=True, handle_low=91.14, handle_volume=60):
    lead = np.linspace(40, 99, 260)
    offsets = np.linspace(0, 1, 41)
    shape = offsets**2 if rounded else offsets
    left = 75.4 + (99.6 - 75.4) * shape[::-1]
    right = 75.4 + (97.6 - 75.4) * shape[1:]
    handle = [97, 95, 94, handle_low + 0.4, 93, 94, 95, 96.5]
    close = np.r_[lead, left, right, handle]
    return candles(close, [120] * (len(close) - len(handle)) + [handle_volume] * len(handle))


class PatternTests(unittest.TestCase):
    def setUp(self):
        self.cup = PatternSettings(types=("cup_handle",))
        self.vcp = PatternSettings(types=("vcp",))

    def test_vcp_pivot_is_last_peak_and_depths_use_each_peak(self):
        match, = scan_patterns(vcp_history(), self.vcp)
        self.assertEqual(match.peaks, (235, 261, 278))
        self.assertEqual(match.troughs, (249, 270, 284))
        self.assertAlmostEqual(match.pivot, 97)
        np.testing.assert_allclose(match.depths, [0.22, 11 / 98, 0.05], rtol=1e-12)
        closes = vcp_history().Close.tail(5)
        self.assertAlmostEqual(match.vcp_close_range_5_pct, 100 * (closes.max() - closes.min()) / closes.iloc[-1])
        self.assertFalse(match.vcp_tight)
        self.assertIsNone(match.handle_retracement_pct)

    def test_vcp_volume_and_holding_low_are_required(self):
        bars = vcp_history()
        loud = bars.assign(Volume=1200)
        self.assertEqual(scan_patterns(loud, self.vcp), [])
        bars.iloc[-1, bars.columns.get_loc("Low")] = 92
        self.assertEqual(scan_patterns(bars, self.vcp), [])

    def test_breakout_uses_frozen_pivot_and_reports_volume_separately(self):
        bars = vcp_history()
        next_day = bars.index[-1] + pd.offsets.BDay()
        bars.loc[next_day] = [96, 100, 95, 97, 800]
        self.assertFalse(any(match.stage == "breakout" for match in scan_patterns(bars, self.vcp)))
        bars.loc[next_day, "Close"] = 98
        match, = scan_patterns(bars, self.vcp)
        self.assertEqual(match.stage, "breakout")
        self.assertEqual(match.setup_at, len(bars) - 2)
        self.assertAlmostEqual(match.pivot, 97)
        self.assertAlmostEqual(match.vcp_close_range_5_pct, scan_patterns(bars.iloc[:-1], self.vcp)[0].vcp_close_range_5_pct)
        self.assertFalse(match.volume_confirmed)
        bars.loc[next_day, "Volume"] = 2000
        match, = scan_patterns(bars, self.vcp)
        self.assertTrue(match.volume_confirmed)

    def test_rounded_cup_with_upper_half_handle_and_overlapping_labels(self):
        bars = cup_history()
        matches = {match.kind: match for match in scan_patterns(bars, PatternSettings())}
        self.assertEqual(set(matches), {"vcp", "cup_handle"})
        cup = matches["cup_handle"]
        self.assertEqual(cup.stage, "setup")
        self.assertEqual(cup.peaks, (260, 340))
        self.assertEqual(cup.troughs, (300,))
        self.assertAlmostEqual(cup.pivot, 98)
        self.assertAlmostEqual(cup.depths[0], 0.25)
        self.assertAlmostEqual(cup.handle_retracement_pct, 100 * (98 - 91.14) / (98 - 75))
        self.assertEqual(cup.handle_low_age_sessions, 4)
        self.assertTrue(cup.handle_low_confirmed)
        self.assertIsNone(cup.vcp_close_range_5_pct)

    def test_recent_handle_low_is_visible_before_its_swing_is_confirmed(self):
        bars = cup_history().iloc[:-3].copy()
        setup, = scan_patterns(bars, self.cup)
        self.assertEqual(setup.handle_low_age_sessions, 1)
        self.assertFalse(setup.handle_low_confirmed)
        next_day = bars.index[-1] + pd.offsets.BDay()
        bars.loc[next_day] = [97, 99, 96, 98.5, 240]
        match, = scan_patterns(bars, self.cup)
        self.assertEqual(match.stage, "breakout")
        self.assertEqual(match.handle_low_age_sessions, 1)
        self.assertFalse(match.handle_low_confirmed)

    def test_replay_freezes_first_setup_and_excludes_missing_followup(self):
        bars = cup_history()
        dates = pd.bdate_range(bars.index[-1] + pd.offsets.BDay(), periods=10)
        future = pd.DataFrame([[98, 99, 96, 98.5, 240]] * 10, index=dates, columns=bars.columns)
        combined = pd.concat([bars, future])
        events, skipped = replay(combined, bars.index[-10], "US", "TEST")
        match, = [r for r in events if r["kind"] == "cup_handle"]
        self.assertEqual(match["outcome"], "confirmed")
        self.assertEqual(match["outcome_date"], str(dates[0].date()))
        self.assertEqual(match["handle_low_age_sessions"], 1)
        self.assertFalse(skipped["cup_handle_incomplete_followup"])
        missing = combined.copy()
        missing.loc[dates[3], "Close"] = np.nan
        events, skipped = replay(missing, bars.index[-10], "US", "TEST")
        self.assertFalse(any(r["kind"] == "cup_handle" for r in events))
        self.assertEqual(skipped["cup_handle_incomplete_followup"], 1)

    def test_cup_rejects_v_shaped_low_or_handle_out_of_range(self):
        for bars in (cup_history(rounded=False), cup_history(handle_low=86), cup_history(handle_volume=120)):
            self.assertEqual(scan_patterns(bars, self.cup), [])
        bars = cup_history()
        bars.iloc[-1, bars.columns.get_loc("High")] = 98.01
        self.assertEqual(scan_patterns(bars, self.cup), [])

    def test_unconfirmed_swings_cannot_trigger_early_breakout(self):
        bars = vcp_history().iloc[:286].copy()
        bars.iloc[-1, bars.columns.get_loc("Close")] = 97.2
        bars.iloc[-1, bars.columns.get_loc("High")] = 97.5
        self.assertFalse(any(match.stage == "breakout" for match in scan_patterns(bars, self.vcp)))

    def test_a_gap_or_invalid_volume_starts_a_new_contiguous_window(self):
        bars = vcp_history()
        gap_date = bars.index[20]
        bars = bars.drop(gap_date)
        self.assertEqual(_complete_tail(bars, [gap_date]).index[0], bars.index[20])
        bars.loc[bars.index[25], "Volume"] = np.nan
        self.assertEqual(_complete_tail(bars, [gap_date]).index[0], bars.index[26])
        bars.loc[bars.index[-1], "Volume"] = np.nan
        self.assertTrue(_complete_tail(bars, [gap_date]).empty)


if __name__ == "__main__":
    unittest.main()
