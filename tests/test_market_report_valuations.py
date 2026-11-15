"""Offline valuation formula, currency, caching and all-ticker table checks."""
from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock, patch

import pandas as pd

from market_analysis import Instrument, ReportConfig
from market_analysis.valuations import (
    RATIOS,
    load_valuations,
    style_valuations,
    valuation_table,
    yahoo_valuation,
)


NOW = "2026-10-28T08:00:00Z"


class ValuationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.config = ReportConfig(
            cache_dir=self.root / "cache", as_of="2020-01-01T00:00:00Z", max_attempts=1, retry_delay=0
        )
        self.items = [
            Instrument("AAA", "Example", "US", "USD"),
            Instrument("QQQ", "ETF", "US", "USD", "etf"),
            Instrument("BTC-USD", "Bitcoin", "CRYPTO", "USD", "crypto"),
        ]
        self.info = {
            "quoteType": "EQUITY",
            "currency": "USD",
            "financialCurrency": "USD",
            "trailingPE": 25,
            "forwardPE": 20,
            "priceToSalesTrailing12Months": 3,
            "marketCap": 1200,
        }
        self.estimates = pd.DataFrame(
            {"avg": [9, 99, 400], "currency": ["USD"] * 3}, index=["+1q", "0y", "+1y"]
        )

    def tearDown(self):
        self.temp.cleanup()

    def yahoo(self, info=None, estimates=None, fx=None):
        ticker = SimpleNamespace(
            get_info=lambda: info or self.info,
            get_revenue_estimate=Mock(return_value=self.estimates if estimates is None else estimates),
        )
        provider = SimpleNamespace(
            Ticker=Mock(
                side_effect=lambda symbol: ticker
                if symbol == "AAA"
                else SimpleNamespace(get_info=lambda: fx or {})
            )
        )
        return provider, ticker

    def test_forward_ps_uses_next_fiscal_year_and_leaves_reported_ratios_unchanged(self):
        yf, _ = self.yahoo()
        values = yahoo_valuation(yf, "AAA")
        self.assertEqual(values["forward_ps"], 3)
        self.assertEqual(values["trailing_ps"], 3)
        self.assertEqual(values["trailing_pe"], 25)
        self.assertEqual(values["forward_pe"], 20)
        self.assertEqual(values["revenue_period"], "+1y")
        self.assertEqual(yf.Ticker.call_count, 1)

    def test_forward_ps_converts_market_cap_to_estimate_currency(self):
        info = {**self.info, "currency": "HKD", "financialCurrency": "USD"}
        estimates = self.estimates.assign(currency="CNY")
        yf, _ = self.yahoo(info=info, estimates=estimates, fx={"regularMarketPrice": 0.9})
        values = yahoo_valuation(yf, "AAA")
        self.assertAlmostEqual(values["forward_ps"], 2.7)
        self.assertEqual(values["revenue_currency"], "CNY")
        yf.Ticker.assert_any_call("HKDCNY=X")

    def test_missing_fx_or_estimates_preserves_other_ratios(self):
        yf, _ = self.yahoo(info={**self.info, "currency": "HKD"})
        values = yahoo_valuation(yf, "AAA")
        self.assertIsNone(values["forward_ps"])
        self.assertEqual(values["trailing_pe"], 25)
        self.assertEqual(values["market_cap"], 1200)
        self.assertEqual(values["market_cap_currency"], "HKD")
        self.assertIn("FX", values["notes"])
        yf, ticker = self.yahoo()
        ticker.get_revenue_estimate.side_effect = RuntimeError("forecast unavailable")
        values = yahoo_valuation(yf, "AAA")
        self.assertIsNone(values["forward_ps"])
        self.assertEqual(values["forward_pe"], 20)
        self.assertEqual(values["market_cap"], 1200)
        self.assertEqual(values["market_cap_currency"], "USD")
        self.assertIn("forecast unavailable", values["notes"])

    def test_stock_update_refreshes_legacy_snapshot_without_market_cap(self):
        provider = SimpleNamespace(valuation=Mock(return_value={"trailing_pe": 25}))
        load_valuations(self.items[:1], self.config, provider, progress=None, now=NOW)
        provider.valuation.return_value = {"trailing_pe": 25, "market_cap": 1200, "market_cap_currency": "USD"}
        for _ in range(2):
            values = load_valuations(self.items[:1], self.config, provider, progress=None, now=NOW,
                                     require_market_cap=True)
            self.assertIsNone(values["AAA"]["forward_ps"])
            self.assertEqual(valuation_table(self.items[:1], values).loc[0, "Market Cap"], 1200)
        self.assertEqual(provider.valuation.call_count, 2)

    def test_funds_keep_available_ratios_without_requesting_analyst_revenue(self):
        yf, ticker = self.yahoo(
            info={
                **self.info,
                "quoteType": "ETF",
                "trailingPE": -5,
                "forwardPE": float("inf"),
                "priceToSalesTrailing12Months": 0,
            }
        )
        values = yahoo_valuation(yf, "AAA")
        self.assertTrue(all(values[key] is None for key in RATIOS.values()))
        ticker.get_revenue_estimate.assert_not_called()

    def test_daily_cache_reuse_and_full_refresh_use_actual_retrieval_time(self):
        provider = SimpleNamespace(
            valuation=Mock(
                return_value={"trailing_pe": 25, "forward_pe": 20, "trailing_ps": 3, "forward_ps": 2}
            )
        )
        values = load_valuations(self.items, self.config, provider, progress=None, now=NOW)
        self.assertEqual(provider.valuation.call_count, 3)
        self.assertEqual(pd.Timestamp(values["AAA"]["fetched_at"]), pd.Timestamp(NOW))
        with patch(
            "market_analysis.valuations.YahooProvider",
            side_effect=AssertionError("No requests for fresh snapshots"),
        ):
            cached = load_valuations(self.items, self.config, progress=None, now="2026-10-28T09:00:00Z")
        self.assertEqual(cached, values)
        load_valuations(
            self.items, replace(self.config, data_mode="full_refresh"), provider, progress=None, now=NOW
        )
        self.assertEqual(provider.valuation.call_count, 6)
        load_valuations(self.items, self.config, provider, progress=None, now="2026-10-29T09:00:00Z")
        self.assertEqual(provider.valuation.call_count, 9)

    def test_offline_keeps_every_ticker_and_does_not_create_cache_or_provider(self):
        config = replace(self.config, data_mode="cache_only")
        with patch("market_analysis.valuations.YahooProvider", side_effect=AssertionError("Offline mode")):
            values = load_valuations(self.items, config, progress=None, now=NOW)
        self.assertFalse(config.cache_dir.exists())
        table = valuation_table(self.items, values)
        self.assertEqual(table["Symbol"].tolist(), [item.symbol for item in self.items])
        self.assertTrue(table[list(RATIOS)].isna().all().all())
        html = style_valuations(table).hide(axis="index").to_html()
        self.assertIn("N/A", html)
        self.assertIn("BTC-USD", html)

    def test_failed_refresh_retains_cached_ratios_and_bytes(self):
        provider = SimpleNamespace(
            valuation=Mock(
                return_value={"trailing_pe": 25, "forward_pe": 20, "trailing_ps": 3, "forward_ps": 2}
            )
        )
        load_valuations(self.items, self.config, provider, progress=None, now=NOW)
        path = self.config.cache_dir / "yahoo" / "valuations" / "AAA.json"
        before = path.read_bytes()
        provider.valuation.side_effect = RuntimeError("provider down")
        values = load_valuations(self.items, self.config, provider, progress=None, now="2026-10-30T08:00:00Z")
        self.assertEqual(values["AAA"]["trailing_pe"], 25)
        self.assertEqual(values["AAA"]["status"], "stale")
        self.assertEqual(path.read_bytes(), before)
        self.assertIn("provider down", values["AAA"]["notes"])

    def test_partial_results_cache_unavailable_values_and_do_not_retry_every_run(self):
        provider = SimpleNamespace(valuation=Mock(return_value={"trailing_pe": 25}))
        first = load_valuations(self.items, self.config, provider, progress=None, now=NOW)
        second = load_valuations(self.items, self.config, provider, progress=None, now=NOW)
        self.assertEqual(provider.valuation.call_count, 3)
        self.assertEqual(first, second)
        self.assertEqual(second["AAA"]["status"], "partial")
        self.assertIsNone(second["AAA"]["forward_ps"])
        table = valuation_table(self.items, second)
        self.assertEqual(table["Current P/E (TTM)"].iloc[0], 25)
        self.assertTrue(pd.isna(table["Forward P/S (next FY)"].iloc[0]))

    def test_offline_expired_snapshots_are_marked_stale(self):
        provider = SimpleNamespace(valuation=Mock(return_value={"trailing_pe": 25}))
        load_valuations(self.items, self.config, provider, progress=None, now=NOW)
        config = replace(self.config, data_mode="cache_only")
        with patch("market_analysis.valuations.YahooProvider", side_effect=AssertionError("Offline mode")):
            values = load_valuations(self.items, config, progress=None, now="2026-10-30T08:00:00Z")
        self.assertEqual(values["AAA"]["status"], "stale")
        self.assertEqual(values["AAA"]["trailing_pe"], 25)


if __name__ == "__main__":
    unittest.main()
