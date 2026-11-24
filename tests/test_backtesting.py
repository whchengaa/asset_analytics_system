"""Calendar, signal and cash-ledger regressions using hand-checkable prices."""
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase

import numpy as np
import pandas as pd

from market_analysis.backtesting.events import outcomes, run_study
from market_analysis.backtesting.history import History, evaluate, metric_frame
from market_analysis.backtesting.portfolio import Portfolio
from market_analysis.charts import plot_research_period, plotting
from market_analysis.instruments import Instrument
from market_analysis.metrics import MetricSeries, metric_definition
from market_analysis.prices import price_frame


def history(dates, prices, *, gaps=(), item=None):
    index = pd.DatetimeIndex(dates)
    opens = index.tz_localize("UTC") + pd.Timedelta(hours=14)
    schedule = pd.DataFrame({"opening": opens, "available": opens + pd.Timedelta(hours=7)}, index=index)
    raw = pd.DataFrame({field: prices for field in ("Open", "High", "Low", "Close", "Adj Close")}, index=index)
    raw = raw.assign(Volume=100, Dividends=0., **{"Stock Splits": 0.}).drop(index=list(gaps))
    bars = price_frame(raw)
    features = pd.DataFrame({"daily.close": bars.Close}, index=index)
    features["daily.status"] = np.where(index.isin(bars.index), "fresh", "missing")
    return History(item or Instrument("TEST", "Test", "US", "USD"), schedule, bars, raw, features,
                   {"study_latest_completed": str(index[-1].date())})


def study_settings(h, **kwargs):
    raw = {
        "outcome_end": str(h.schedule.index[-1].date()), "reference": "signal_close",
        "horizon_unit": "sessions", "endpoint_policy": "exact", "outcome": "auto",
        "event": {"cross_below": {"metric": "daily.close", "value": 10}},
        "horizons": [1, 2], "cooldown": 0, "name": "Fixture",
        **kwargs,
    }
    return SimpleNamespace(raw=raw, start=h.schedule.index[0], end=h.schedule.index[-1], screen=None)


class EventStudyTests(TestCase):
    def test_next_session_open_uses_confirmation_boundary(self):
        dates = pd.date_range("2024-01-01", periods=5)
        h = history(dates, [11., 9., 10., 12., 15.])
        h.schedule["available"] = h.schedule["opening"] + pd.Timedelta(days=1)
        dataset = SimpleNamespace(symbols=["TEST"], frames={"TEST": h})
        settings = study_settings(h, reference="next_session_open", endpoint="open", horizons=[1])
        tables, charts = run_study(dataset, settings)
        result, = tables["outcomes"]
        self.assertEqual(result["reference_at"], dates[2])
        self.assertEqual(result["endpoint_at"], dates[3])
        self.assertAlmostEqual(result["value"], .2)
        self.assertEqual(charts[0]["markers"][1]["date"], dates[2])

    def test_next_open_to_open_excludes_the_exit_sessions_intraday_range(self):
        dates = pd.date_range("2024-01-01", periods=5)
        h = history(dates, [11., 9., 10., 12., 15.])
        h.bars.loc[dates[2], "Low"] = 8.
        h.bars.loc[dates[3], ["Low", "High", "Close"]] = [1., 20., 18.]
        settings = study_settings(h, reference="next_eligible_open", endpoint="open", horizons=[1])
        dataset = SimpleNamespace(symbols=["TEST"], frames={"TEST": h})
        tables, charts = run_study(dataset, settings)
        outcome, = tables["outcomes"]
        self.assertEqual(outcome["reference_at"], dates[2])
        self.assertEqual(outcome["endpoint_at"], dates[3])
        self.assertEqual(outcome["endpoint_field"], "Open")
        self.assertAlmostEqual(outcome["value"], .20)
        self.assertAlmostEqual(outcome["favorable"], .20)
        self.assertAlmostEqual(outcome["adverse"], -.20)
        self.assertEqual(charts[0]["markers"][-1]["y"], 12.)

    def test_annotated_chart_warms_up_bands_before_selecting_dates(self):
        dates = pd.date_range("2024-01-01", periods=25)
        h = history(dates, np.arange(1., 26.), gaps=[dates[22]])
        display = dates[-4:]
        request = {"symbol": "TEST", "id": "test", "label": "Event", "timezone": "UTC", "basis": "adjusted",
                   "unit": "USD", "display_start": "2024-01-22", "display_end": "2024-01-25",
                   "measurement_label": "2024-01-22", "overlays": [], "panels": [], "thresholds": [],
                   "markers": [{"date": "2024-01-22", "kind": "signal", "y": 22., "text": "Signal"}]}
        figure = plot_research_period(h.bars, request, dates=display)
        try:
            lines = {artist.get_label(): artist for artist in figure.axes[0].lines}
            closes = np.arange(3., 23.)
            midpoint = closes.mean()
            spread = 2 * closes.std()
            for name, expected in (("middle", midpoint), ("upper", midpoint + spread), ("lower", midpoint - spread)):
                plotted = lines[f"BOLL {name}"].get_ydata()
                self.assertEqual(len(plotted), len(display))
                self.assertAlmostEqual(plotted[0], expected)
                self.assertTrue(np.isnan(plotted[1]))
        finally:
            plotting().close(figure)

    def test_direct_callouts_stay_outside_candles_and_keep_sma_overlays(self):
        from matplotlib.text import Text

        dates = pd.date_range("2024-01-01", periods=6)
        bars = history(dates, [100., 105., 94., 98., 91., 99.]).bars
        bars["daily.sma_10"] = 100.
        bars["daily.rsi_14"] = [45., 39., 26., 28., 25., 32.]
        marks = [
            {"date": dates[2], "kind": "signal", "y": 94., "text": "Signal close $94.00"},
            {"date": dates[3], "kind": "buy", "y": 98., "text": "Entry open $98.00"},
            {"date": dates[2], "kind": "indicator", "y": 26., "text": "RSI14 26.00", "metric": "daily.rsi_14"},
        ]
        request = {"symbol": "TEST", "id": "test", "label": "Event", "timezone": "UTC", "basis": "adjusted",
                   "unit": "USD", "display_start": "2024-01-01", "display_end": "2024-01-06",
                   "measurement_label": "2024-01-03", "overlays": ["daily.sma_10"], "panels": ["daily.rsi_14"],
                   "thresholds": [], "markers": marks, "marker_style": "direct", "show_bollinger": False}
        figure = plot_research_period(bars, request)
        try:
            figure.canvas.draw()
            renderer = figure.canvas.get_renderer()
            price = figure.axes[0]
            self.assertEqual([line.get_label() for line in price.lines], ["MA10"])
            labels = [obj for obj in figure.findobj(Text) if obj.get_gid() == "direct_callout"]
            self.assertCountEqual([label.get_text() for label in labels], [mark["text"] for mark in marks])
            for label in labels:
                self.assertFalse(label.get_window_extent(renderer).overlaps(price.get_window_extent(renderer)))
        finally:
            plotting().close(figure)

    def test_crossing_and_horizons_preserve_gaps_and_incomplete_tail(self):
        dates = pd.date_range("2024-01-01", periods=7)
        h = history(dates, [10., 9., 8., 11., 7., 6., 12.], gaps=[dates[3]])
        dataset = SimpleNamespace(symbols=["TEST"], frames={"TEST": h})
        settings = study_settings(h)
        tables, charts = run_study(dataset, settings)
        self.assertEqual([row["signal"] for row in tables["events"]], [dates[1]])
        by_horizon = {row["horizon"]: row for row in tables["outcomes"]}
        self.assertEqual(by_horizon[1]["endpoint_at"], dates[2])
        self.assertAlmostEqual(by_horizon[1]["value"], 8 / 9 - 1)
        self.assertEqual(by_horizon[2]["status"], "missing_price")
        self.assertEqual(len(charts), 1)
        self.assertEqual(charts[0]["markers"][-1]["date"], dates[2])
        _, _, _, _, status, _ = outcomes(h, settings, np.array([6]), 2)
        self.assertEqual(status[0], "unfinished")

    def test_calendar_horizons_policy_and_price_at_reference(self):
        h = history(pd.to_datetime(["2024-01-05", "2024-01-08", "2024-01-09"]), [10., 11., 12.])
        settings = study_settings(h, horizon_unit="calendar_days")
        self.assertEqual(outcomes(h, settings, np.array([0]), 1)[4][0], "no_calendar_endpoint")
        settings.raw["endpoint_policy"] = "next_session"
        result = outcomes(h, settings, np.array([0]), 1)
        self.assertEqual(result[0][0], 1)
        self.assertAlmostEqual(result[5][0], .1)

    def test_nullable_crossing_and_segmented_indicator(self):
        dates = pd.date_range("2024-01-01", periods=8)
        h = history(dates, list(range(1, 9)), gaps=[dates[3]])
        definition = metric_definition("daily.sma_2")
        metrics = metric_frame(h.bars, dates, [definition])
        self.assertTrue(pd.isna(metrics.iloc[4, 0]))
        self.assertEqual(metrics.iloc[5, 0], MetricSeries(h.bars.loc[dates[4]:dates[5]]).latest(definition))
        rule = {"not": {"cross_below": {"metric": "daily.close", "value": 11}}}
        result = evaluate(rule, h.features)
        self.assertTrue(pd.isna(result.loc[dates[4]]))


class PortfolioTests(TestCase):
    def test_split_adjusted_units_dividend_and_next_open_reconcile(self):
        dates = pd.date_range("2024-01-01", periods=5)
        h = history(dates, [50., 50., 55., 60., 60.])
        h.provider.loc[dates[2], "Stock Splits"] = 2.
        h.provider.loc[dates[2], "Dividends"] = 1.
        dataset = SimpleNamespace(symbols=["TEST"], frames={"TEST": h}, fx={},
                                  now=h.schedule.available.iloc[-1], coverage={"TEST": {}})
        settings = study_settings(h, base_currency="USD", capital=1000., allocation=1.,
                                  allocation_mode="fraction", max_positions=1, commission_bps=0.,
                                  slippage_bps=0., fx_max_age_days=5,
                                  entry={"metric": "daily.close", "op": "==", "value": 50.},
                                  exit={"metric": "daily.close", "op": ">", "value": 51.})
        tables, charts = Portfolio(dataset, settings).run()
        buy, sell = tables["fills"]
        self.assertEqual((buy["session"], buy["nominal_price"], buy["quantity"]), (dates[1], 100., 10.))
        self.assertEqual((sell["session"], sell["nominal_price"], sell["quantity"]), (dates[3], 60., 20.))
        self.assertGreater(buy["at"], buy["submitted_at"])
        self.assertEqual(tables["trades"][0]["net_pnl"], 220.)
        self.assertEqual(tables["equity"][-1]["equity"], 1220.)
        self.assertEqual([m["kind"] for m in charts[0]["markers"]], ["signal", "buy", "signal", "sell"])

    def test_continuous_market_cannot_use_the_open_at_signal_boundary(self):
        dates = pd.date_range("2024-01-01", periods=4)
        h = history(dates, [50., 51., 52., 53.])
        opening = dates.tz_localize("UTC")
        h = replace(h, schedule=pd.DataFrame({"opening": opening, "available": opening + pd.Timedelta(days=1)},
                                             index=dates))
        dataset = SimpleNamespace(symbols=["TEST"], frames={"TEST": h}, fx={},
                                  now=h.schedule.available.iloc[-1], coverage={"TEST": {}})
        settings = study_settings(h, base_currency="USD", capital=1000., allocation=1.,
                                  allocation_mode="fraction", max_positions=1, commission_bps=0.,
                                  slippage_bps=0., fx_max_age_days=5,
                                  entry={"metric": "daily.close", "op": "==", "value": 50.},
                                  exit={"metric": "daily.close", "op": "<", "value": 0.})
        tables, charts = Portfolio(dataset, settings).run()
        self.assertEqual(tables["fills"][0]["session"], dates[2])
        self.assertEqual(tables["trades"][0]["status"], "open")
        self.assertEqual(charts[0]["markers"][-1]["kind"], "valuation")

    def test_external_signal_waits_for_its_market_close(self):
        dates = pd.date_range("2024-01-01", periods=5)
        traded = history(dates, [50.] * 5)
        external = history(dates, [20., 5., 20., 20., 20.],
                           item=Instrument("INDEX", "Index", "US", "POINTS", "index"))
        external.schedule["available"] += pd.Timedelta(hours=2)
        dataset = SimpleNamespace(symbols=["TEST"], frames={"TEST": traded, "INDEX": external}, fx={},
                                  now=traded.schedule.available.iloc[-1], coverage={"TEST": {}})
        settings = study_settings(traded, base_currency="USD", capital=1000., allocation=1.,
                                  allocation_mode="fraction", max_positions=1, commission_bps=0.,
                                  slippage_bps=0., fx_max_age_days=5,
                                  signal_sources={"TEST": "INDEX"},
                                  entry={"metric": "daily.close", "op": "<", "value": 10.},
                                  exit={"metric": "daily.close", "op": ">", "value": 10.})
        tables, _ = Portfolio(dataset, settings).run()
        buy, sell = tables["fills"]
        self.assertEqual(sell["session"], dates[4])
        self.assertEqual((buy["source_session"], buy["signal_session"], buy["session"]),
                         (dates[1], dates[2], dates[3]))
        self.assertEqual(buy["symbol"], "TEST")
        self.assertEqual(buy["signal_source"], "INDEX")
