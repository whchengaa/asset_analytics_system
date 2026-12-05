"""Execution and availability regressions for the long-pattern research workflow."""

import unittest

import numpy as np
import pandas as pd

from market_analysis.discovery.long_actions import execution_window
from market_analysis.discovery.long_patterns import History, SIDE_COST, collect, filled_outcome
from market_analysis.patterns import scan_patterns, PatternSettings
from tests.test_patterns import cup_history


class LongPatternTests(unittest.TestCase):
    def test_ambiguous_bar_stops_first_and_down_gap_fills_at_open(self):
        ambiguous = History(np.array([[100.0, 111.0, 94.0, 105.0]]), np.array([9.0]), np.ones(1, bool))
        result = filled_outcome(ambiguous, 0, 100, 5, 0)
        self.assertEqual(result[3], "stop")
        self.assertAlmostEqual(result[0], -0.05 - 1.95 * SIDE_COST)
        gap = History(
            np.array([[100.0, 104.0, 99.0, 102.0], [90.0, 97.0, 88.0, 93.0]]),
            np.array([9.0, 1.0]),
            np.ones(2, bool),
        )
        result = filled_outcome(gap, 0, 100, 5, 1)
        self.assertEqual(result[3], "gap_stop")
        self.assertAlmostEqual(result[-1], -0.09)
        self.assertLess(result[1], -1.0)

    def test_execution_window_respects_structural_width_at_actual_fill(self):
        low, high = execution_window(100, 94, 105)
        self.assertEqual(low, 100)
        self.assertTrue(0.01 <= (high - 94) / high <= 0.08)
        self.assertGreater((high + 0.01 - 94) / (high + 0.01), 0.08)

    def test_historical_replay_uses_same_prior_cup_as_daily_screen(self):
        raw = cup_history(handle_low=93.0).copy()
        raw.Volume *= 10000
        sig = raw.index[-1] + pd.offsets.BDay()
        raw.loc[sig] = [97.5, 99.6, 97.0, 99.0, 2_800_000]
        (pattern,) = [
            p for p in scan_patterns(raw, PatternSettings(("cup_handle",))) if p.stage == "breakout"
        ]
        self.assertTrue(pattern.volume_confirmed)
        for day in pd.bdate_range(sig + pd.offsets.BDay(), periods=10):
            raw.loc[day] = [99.0, 100.0, 98.0, 99.0, 1_200_000]
        raw["Adj Close"], raw["Dividends"] = raw.Close, 0.0
        benchmark = {"trend": pd.Series(True, index=raw.index), "relative": pd.Series(0.0, index=raw.index)}
        _, events, _, _ = collect("DEMO", raw, raw.index, benchmark, True)
        (cup,) = [e for e in events if e["family"] == "cup_handle" and e["signal_date"] == str(sig.date())]
        self.assertAlmostEqual(cup["trigger"], pattern.pivot)
        self.assertEqual(cup["entry"], 99.0)
        self.assertEqual(cup["exit_reason"], "time")
