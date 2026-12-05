"""Check split setup/rise windows and close-versus-open counting."""

import unittest

import numpy as np
import pandas as pd

from market_analysis.candle_reversal import CandleReversalSettings, scan_candle_reversals


def bars(opens, closes):
    index = pd.bdate_range("2025-05-01", periods=len(opens))
    opens, closes = np.asarray(opens, dtype=float), np.asarray(closes, dtype=float)
    return pd.DataFrame({"Open": opens, "Close": closes, "High": np.maximum(opens, closes),
                         "Low": np.minimum(opens, closes), "Volume": 100}, index=index)


class CandleReversalTests(unittest.TestCase):
    def test_downtrend_includes_exact_threshold_and_ignores_dojis(self):
        tape = bars([100] * 20, [99] * 4 + [100] * 5 + [90] + [101] * 7 + [100] * 3)
        matches, evaluated = scan_candle_reversals(tape, 10)
        self.assertEqual(evaluated, ["A"])
        match, = matches
        self.assertEqual((match["setup"], match["red_days"], match["green_days"]), ("Downtrend", 5, 7))
        self.assertEqual(match["base_end"], tape.index[9].date().isoformat())
        self.assertEqual(match["rise_start"], tape.index[10].date().isoformat())
        tape.loc[tape.index[0], "Close"] = 100
        self.assertEqual(scan_candle_reversals(tape, 10)[0], [])

    def test_flat_uses_intraday_extremes_and_inclusive_bounds(self):
        tape = bars([100] * 20, [100] * 9 + [105] + [101] * 7 + [100] * 3)
        tape.loc[tape.index[3], "High"] = 110
        match, = scan_candle_reversals(tape, 10)[0]
        self.assertEqual(match["setup"], "Flat")
        tape.loc[tape.index[3], "High"] = 110.01
        self.assertEqual(scan_candle_reversals(tape, 10)[0], [])

    def test_distinct_windows_and_override(self):
        widths = [("A", 10, 7), ("B", 20, 13), ("C", 30, 20)]
        for group, length, minimum in widths:
            with self.subTest(group=group):
                tape = bars([100] * (length + 5), [100] * 5 + [101] * minimum + [100] * (length - minimum))
                match = next(r for r in scan_candle_reversals(tape, 5)[0] if r["group"] == group)
                self.assertEqual(match["base_end"], tape.index[4].date().isoformat())
                self.assertEqual(match["rise_start"], tape.index[5].date().isoformat())
                self.assertEqual(match["green_days"], minimum)
                self.assertFalse(any(r["group"] == group for r in scan_candle_reversals(tape, 10)[0]))

    def test_green_count_can_pass_with_negative_net_move(self):
        tape = bars([100] * 20, [100] * 10 + [101] * 7 + [99, 98, 95])
        match, = scan_candle_reversals(tape, 10)[0]
        self.assertEqual(match["green_days"], 7)
        self.assertLess(match["rise_change"], 0)

    def test_reject_invalid_setup_window(self):
        for value in (True, 0, -1, 5.5):
            with self.subTest(value=value), self.assertRaises(ValueError):
                CandleReversalSettings.from_config({"setup_sessions": value})


if __name__ == "__main__":
    unittest.main()
