from unittest import TestCase
from unittest.mock import patch

import numpy as np
import pandas as pd

from market_analysis.trader_patterns import Base, brandt_signals, growth_signals
from market_analysis.trader_screen import TraderSettings, _evaluate_growth
from market_analysis.trader_fundamentals import growth_fields


class TraderScreenTests(TestCase):
    def test_brandt_thirteen_week_trigger_uses_last_inside_bar(self):
        dates = pd.bdate_range("2026-08-31", periods=66)
        close = 95 + 4.4 * np.cos(2*np.pi*(np.arange(66)-4)/15)
        bars = pd.DataFrame({"High": close + .55, "Low": close - .55, "Close": close}, index=dates)
        bars.iloc[-2] = [99.85, 98.8, 99.3]
        bars.iloc[-1] = [101.5, 99.1, 101]
        weeks = list(zip(dates[0:65:5], dates[4:65:5], strict=True))
        hit, = [row for row in brandt_signals(bars, weeks, TraderSettings("brandt")) if row["base_weeks"] == 13]
        self.assertEqual((hit["stage"], hit["side"], hit["pattern"]), ("trigger_touched", "long", "rectangle"))
        self.assertEqual((hit["entry"], hit["initial_stop"], hit["atr_fraction"]), (100.75, 98.8, .45))
        self.assertEqual(hit["atr_date"], dates[-2].date().isoformat())
        bars.iloc[-1, 0] = 103
        hit_after, = [row for row in brandt_signals(bars, weeks, TraderSettings("brandt")) if row["base_weeks"] == 13]
        self.assertEqual(hit, hit_after)

    def test_oneil_raw_ceiling_and_ten_cent_buy_point_have_distinct_states(self):
        dates = pd.bdate_range("2026-01-02", periods=254)
        bars = pd.DataFrame({"High": 100., "Low": 97., "Close": 99., "Volume": 100.}, index=dates)
        base = Base("cup_handle", 180, 240, 100., 85., .15)
        bars.iloc[-1] = [100.11, 98., 100.02, 140.]
        with patch("market_analysis.trader_patterns._growth_bases", side_effect=[[base], []]):
            hit, = growth_signals(bars, TraderSettings("oneil"))
        self.assertEqual((hit["entry"], hit["stage"]), (100.10, "intraday_only"))
        bars.iloc[-1, 2] = 100.10
        with patch("market_analysis.trader_patterns._growth_bases", side_effect=[[base], []]):
            hit, = growth_signals(bars, TraderSettings("oneil"))
        self.assertEqual(hit["stage"], "confirmed_breakout")
        self.assertEqual(_evaluate_growth(hit, {}, TraderSettings("oneil"), None)["result"], "review")
        self.assertEqual(_evaluate_growth(hit, {"eps_yoy": .20}, TraderSettings("oneil"), None)["result"], "failed")

    def test_ryan_rejects_close_that_only_touches_prior_high(self):
        dates = pd.bdate_range("2026-01-02", periods=254)
        bars = pd.DataFrame({"High": 101., "Low": 99., "Close": 100., "Volume": 100.}, index=dates)
        bars.iloc[-11:-1, 3] = 70.
        bars.iloc[-1] = [101.02, 100., 101., 200.]
        base = Base("flat_base", 190, 200, 101., 97., .04)
        with patch("market_analysis.trader_patterns._growth_bases", side_effect=[[base], []]):
            hit, = growth_signals(bars, TraderSettings("ryan"))
        self.assertEqual((hit["entry"], hit["stage"], hit["failure_below"]), (101.01, "intraday_only", 101.0))

    def test_growth_matches_fiscal_year_ago_with_absent_method_tags(self):
        facts = pd.DataFrame([
            {"period": "2025-09-27", "number": 1.5},
            {"period": "2026-09-26", "number": 1.95},
        ]).assign(symbol="TEST", listing="US:TEST", source="yahoo", field="DilutedEPS",
                  part="income.quarterly", currency="USD", methodology=np.nan, available_at="2026-11-01")
        fields = growth_fields(facts)
        self.assertAlmostEqual(fields["eps_yoy"], .30)
        self.assertTrue(np.isnan(fields["sales_yoy"]))
