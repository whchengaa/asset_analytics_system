"""Hand-calculated checks of chronology, revaluation, and investment evidence identity."""
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase

import numpy as np
import pandas as pd

from market_analysis.backtesting.entry_cohorts import cash_accrual, monthly_mix, stats
from market_analysis.backtesting.membership import Membership
from market_analysis.backtesting.portfolio import Portfolio
from market_analysis.backtesting.reporting import identity
from market_analysis.discovery.long_actions import replay_brackets
from market_analysis.discovery.long_patterns import collect
from market_analysis.instruments import Instrument
from tests.test_backtesting import history, study_settings
from tests.test_patterns import cup_history


def simulate(h, **raw):
    dataset = SimpleNamespace(symbols=["TEST"], frames={"TEST": h}, fx={}, categories={},
                              now=h.schedule.available.iloc[-1], coverage={"TEST": {}})
    settings = study_settings(h, base_currency="USD", capital=1000., allocation=1., allocation_mode="fraction",
                              max_positions=1, commission_bps=0., slippage_bps=0., fx_max_age_days=5,
                              benchmark="TEST", entry={"metric": "daily.close", "op": ">", "value": 0.},
                              exit={"metric": "daily.close", "op": "<", "value": 0.})
    settings.mode = "backtest"
    settings.raw.update(raw)
    return dataset, settings


class PortfolioEvidenceTests(TestCase):
    def test_same_asset_dividend_benchmark_and_price_only(self):
        dates = pd.bdate_range("2024-01-01", periods=4)
        h = history(dates, [100., 100., 90., 90.])
        h.provider.loc[dates[2], "Dividends"] = 10.
        for basis, expected in (("price", -.1), ("cash_total_return", 0.)):
            data, settings = simulate(h, benchmark_return_basis=basis)
            tables, _ = Portfolio(data, settings).run()
            result = tables["summary"][0]
            self.assertEqual(result["total_return"], 0)
            self.assertAlmostEqual(result["benchmark_return"], expected)
            pnl = tables["daily_contributions"][1]
            self.assertEqual((pnl["local_price"], pnl["dividends"]), (-100, 100))
            self.assertTrue(all(r["status"] == "reconciled" for r in tables["daily_reconciliation"]))
            self.assertEqual(result["tracking_error"], 0 if basis == "cash_total_return" else None)

    def test_capital_gain_and_later_fx_mark(self):
        dates = pd.bdate_range("2024-01-01", periods=4)
        h = history(dates, [100., 100., 95., 95.], item=Instrument("TEST", "Test", "US", "EUR", "etf"))
        h.provider["Capital Gains"] = [0., 0., 5., 0.]
        fx = history(dates, [1., 1., 1., 1.2], item=Instrument("EURUSD=X", "EUR/USD", "FX", "USD", "fx"))
        fx.schedule.loc[dates[-1], "available"] += pd.Timedelta(hours=3)
        data, settings = simulate(h)
        data.now = fx.schedule.available.iloc[-1]
        data.frames[fx.item.symbol] = fx
        data.fx = {"EUR": {"symbol": fx.item.symbol}}
        tables, _ = Portfolio(data, settings).run()
        self.assertEqual(tables["cash_flows"][0]["kind"], "capital_gain")
        self.assertAlmostEqual(tables["summary"][0]["total_return"], 0.)
        self.assertAlmostEqual(tables["summary"][0]["benchmark_return"], 0.)
        self.assertEqual(tables["trades"][0]["exit_value"], tables["holdings"][-1]["market_value"])

    def test_recycled_ticker_cannot_fill_or_mark_prior_listing(self):
        dates = pd.bdate_range("2024-01-01", periods=4)
        for replacement in (1, 2):
            with self.subTest(replacement=replacement):
                h = history(dates, [10. if i < replacement else 100. for i in range(len(dates))])
                data, settings = simulate(h, benchmark=None)
                def record(listing, offset, status):
                    return dict(listing_id=listing, symbol="TEST", status=status,
                                effective_from=dates[offset].date().isoformat(),
                                available_at=dates[offset].tz_localize("UTC").isoformat())
                data.membership = Membership([record("first", 0, "active"),
                                              record("first", replacement, "delisted"),
                                              record("second", replacement, "active")])
                tables, _ = Portfolio(data, settings).run()
                if replacement == 1:
                    self.assertEqual(tables["orders"][0]["status"], "skipped_ineligible_listing")
                    self.assertTrue(all(fill["listing_id"] == "second" for fill in tables["fills"]))
                else:
                    self.assertEqual(tables["equity"][-1]["equity"], 1000.)
                    self.assertEqual(tables["equity"][-1]["stale_positions"], 1)
                    self.assertEqual(tables["trades"][0]["listing_id"], "first")

    def test_missing_fx_and_fees_are_visible_in_reconciliation(self):
        dates = pd.bdate_range("2024-01-01", periods=4)
        h = history(dates, [100., 100., 91., 91.], item=Instrument("TEST", "Test", "US", "EUR"))
        fx = history(dates, [1., 1., 1.1, 1.1], item=Instrument("EURUSD=X", "EUR/USD", "FX", "USD", "fx"))
        h.provider.loc[dates[2], "Stock Splits"] = 2.
        data, settings = simulate(h, slippage_bps=5, commission_bps=2)
        data.frames[fx.item.symbol] = fx
        data.fx = {"EUR": {"symbol": fx.item.symbol}}
        tables, _ = Portfolio(data, settings).run()
        row = tables["daily_contributions"][1]
        self.assertGreater(row["fx"], 0)
        self.assertLess(row["local_price"], 0)
        self.assertLess(tables["daily_contributions"][0]["commissions"], 0)
        self.assertTrue(all(r["status"] == "reconciled" for r in tables["daily_reconciliation"]))
        nav = tables["daily_reconciliation"][-1]
        self.assertAlmostEqual(nav["shock_pnl"], -(nav["nav"]-nav["cash"])*.1)
        fx = replace(fx, provider=fx.provider.iloc[:1])
        data.frames[fx.item.symbol] = fx
        settings.raw["fx_max_age_days"] = 1
        tables, _ = Portfolio(data, settings).run()
        self.assertEqual(tables["daily_reconciliation"][-1]["status"], "incomplete_fx")

    def test_volume_sensitivity_uses_published_prior_volume(self):
        dates = pd.bdate_range("2024-01-01", periods=4)
        h = history(dates, [100.] * len(dates))
        h.provider.loc[dates[1], "Volume"] = 1_000_000
        data, settings = simulate(h, liquidity_scenario={"impact_bps": 20, "max_participation": .05})
        tables, _ = Portfolio(data, settings).run()
        self.assertEqual(len(tables["fills"]), 1)
        order = tables["liquidity_orders"][0]
        self.assertEqual((order["status"], order["volume_session"], order["prior_volume"]),
                         ("skipped_liquidity", dates[0], 100.))

    def test_material_identity_and_folder_independence(self):
        dates = pd.bdate_range("2024-01-01", periods=4)
        h = history(dates, [100.] * len(dates))
        data, settings = simulate(h, watchlist="old/watchlist.csv")
        baseline = identity(data, settings)
        for name in ("fundamentals/store.py", "fundamentals/research.py", "metrics.py", "prices.py"):
            self.assertIn(name, baseline["code"])
        data.coverage["TEST"]["status"] = "unavailable"
        self.assertNotEqual(identity(data, settings), baseline)
        data.coverage["TEST"].clear()
        settings.raw["watchlist"] = "moved/watchlist.csv"
        self.assertEqual(identity(data, settings), baseline)
        data.frames["TEST"] = replace(h, item=replace(h.item, asset_type="index"))
        self.assertNotEqual(identity(data, settings), baseline)
        self.assertFalse(Portfolio(data, settings).models)
        data.frames["TEST"] = replace(h, schedule=h.schedule.assign(available=h.schedule.available + pd.Timedelta(minutes=1)))
        self.assertNotEqual(identity(data, settings), baseline)

    def test_listing_rename_and_delisting_respect_availability(self):
        rows = [dict(listing_id="123", symbol=s, status=status, effective_from=d, available_at=t) for s,status,d,t in [
            ("OLD", "active", "2020-01-01", "2020-01-01T00:00Z"),
            ("NEW", "active", "2020-01-02", "2020-01-02T05:00Z"),
            ("NEW", "delisted", "2020-01-03", "2020-01-03T05:00Z")]]
        m = Membership(rows)
        session = pd.Timestamp("2020-01-02")
        self.assertEqual(m.eligible("OLD", session, pd.Timestamp("2020-01-02T04:00Z")), "123")
        self.assertIsNone(m.eligible("OLD", session, pd.Timestamp("2020-01-02T06:00Z")))
        self.assertEqual(m.eligible("NEW", session, pd.Timestamp("2020-01-02T06:00Z")), "123")
        self.assertIsNone(m.eligible("NEW", pd.Timestamp("2020-01-03"), pd.Timestamp("2020-01-03T06:00Z")))

    def test_censored_november_pattern_still_trades_on_november_20(self):
        raw = cup_history(handle_low=93.).copy()
        raw.index = pd.bdate_range(end="2024-11-18", periods=len(raw))
        raw.Volume *= 10000
        raw.loc[pd.Timestamp("2024-11-19")] = [97.5, 99.6, 97., 99., 2_800_000]
        future = pd.bdate_range("2024-11-20", periods=10)
        for day in future:
            raw.loc[day] = [99., 100., 98., 99., 1_200_000]
        raw["Adj Close"], raw["Dividends"] = raw.Close, 0.
        def run(cutoff):
            bars = raw.loc[:cutoff]
            benchmark = {"trend": pd.Series(True, index=bars.index), "relative": pd.Series(0., index=bars.index)}
            signals = []
            _, events, _, _ = collect("DEMO", bars, bars.index, benchmark, True, dated_signals=signals)
            selected = pd.DataFrame(signals).query("family == 'cup_handle' and signal_date == '2024-11-19'")
            sessions = bars.loc["2024-11-19":].index
            opening = sessions.tz_localize("UTC") + pd.Timedelta(hours=14, minutes=30)
            schedule = pd.DataFrame({"open": opening, "close": opening + pd.Timedelta(hours=6, minutes=30)},
                                    index=sessions)
            quotes = {"DEMO": bars.loc[sessions, ["Open","High","Low","Close","Dividends"]].to_numpy()}
            return events, replay_brackets(selected, sessions, quotes, schedule)
        early, (nav_a, fills_a, holdings, orders_a) = run(future[0])
        later, (nav_b, fills_b, _, orders_b) = run(future[-1])
        self.assertFalse(any(e["family"] == "cup_handle" and e["signal_date"] == "2024-11-19" for e in early))
        self.assertTrue(any(e["family"] == "cup_handle" and e["signal_date"] == "2024-11-19" for e in later))
        self.assertEqual(nav_a, nav_b[:len(nav_a)])
        self.assertEqual(fills_a, fills_b[:1])
        self.assertEqual(orders_a, orders_b[:1])
        self.assertEqual((fills_a[0]["session"], holdings[-1]["symbol"]), (future[0], "DEMO"))
        self.assertEqual(fills_b[-1]["reason"], "time")

    def test_simultaneous_brackets_rank_and_opening_gap_release_capacity(self):
        dates = pd.bdate_range("2024-11-19", periods=4)
        opening = dates.tz_localize("UTC") + pd.Timedelta(hours=14, minutes=30)
        schedule = pd.DataFrame({"open": opening, "close": opening + pd.Timedelta(hours=6, minutes=30)}, index=dates)
        signals = [dict(symbol=symbol, signal_date=str(dates[0].date()), dollar_volume=100 - index,
                        trigger=100., stop=95., max_entry=101.) for index,symbol in enumerate("ABCD")]
        signals.append({**signals[-1], "signal_date": str(dates[1].date())})
        prices = {symbol: np.tile([100., 102., 98., 100., 0.], (4,1)) for symbol in "ABCD"}
        prices["A"][2] = [92., 95., 89., 93., 0.]
        prices["B"][2] = [100., 115., 94., 104., 0.]
        prices["C"][2] = np.nan
        daily, fills, _, orders = replay_brackets(pd.DataFrame(signals), dates, prices, schedule)
        self.assertEqual([f["symbol"] for f in fills[:3]], list("ABC"))
        self.assertEqual(orders[3]["status"], "position_limit")
        self.assertEqual([(f["symbol"], f["side"], f["phase"]) for f in fills[3:]],
                         [("A", "sell", "open"), ("D", "buy", "open"), ("B", "sell", "intraday_bracket")])
        self.assertEqual(fills[-1]["reason"], "stop")
        self.assertEqual((daily[2]["stale_positions"], daily[2]["uncertain_positions"]), (1,1))

    def test_cash_accrual_monthly_drift_and_drawdown(self):
        sessions = pd.to_datetime(["2024-01-30", "2024-01-31", "2024-02-01", "2024-02-02"])
        rates = pd.Series([5., 50.], index=pd.to_datetime(["2024-01-29","2024-01-31"]))
        cash = cash_accrual(sessions, rates)
        self.assertAlmostEqual(cash[1], 1 + .05 / (1 - .05*91/360) / 360)
        assets = np.array([[1.,1.],[2.,1.],[4.,1.],[2.,1.]])
        path = monthly_mix(assets, [.5,.5], [2])
        np.testing.assert_allclose(path, [1.,1.5,2.5,1.875])
        self.assertAlmostEqual(stats(path, sessions)["dd"], -.25)
