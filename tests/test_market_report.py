"""Offline checks for financial calculations and cache failure modes."""
from dataclasses import replace
from contextlib import nullcontext
import json
import io
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
import warnings
from unittest.mock import patch

import numpy as np
import pandas as pd
from pandas.testing import assert_frame_equal

from market_analysis import (
    CacheStore,
    Instrument,
    MarketClock,
    MarketReport,
    ReportConfig,
    CATEGORY_ORDER,
    category_key,
    ordered_instruments,
    add_indicators,
    distance_percent,
    load_watchlist,
    normalise_daily,
    price_frame,
    repair_split_prices,
    weekly_bars,
    resolve_watchlist,
    notebook_watchlist,
    watchlist_rows,
    instrument_from_yahoo,
    YahooProvider,
)
from market_analysis.network import NetworkGuard

NOW = "2026-10-24T12:00:00+08:00"
COIN = Instrument("BTC-USD", "Bitcoin", "CRYPTO", "USD", "crypto", "Crypto")


def prices(start="2020-01-01", end="2026-10-23", frequency="D"):
    dates = pd.date_range(start, end, freq=frequency)
    values = 100 + np.arange(len(dates), dtype=float) / 10
    return pd.DataFrame(
        {
            "Open": values - 0.2,
            "High": values + 2,
            "Low": values - 2,
            "Close": values,
            "Adj Close": values,
            "Volume": 1000.0,
            "Dividends": 0.0,
            "Stock Splits": 0.0,
        },
        index=dates,
    ).rename_axis("Date")


class FakeProvider:
    def __init__(self, frames):
        self.frames, self.calls, self.fail_full = frames, [], False

    def fetch(self, symbols, start, end):
        self.calls.append((tuple(symbols), start, end))
        if self.fail_full and end - start > pd.Timedelta(days=100):
            return {}
        return {
            symbol: frame.loc[(frame.index >= start) & (frame.index < end)].copy()
            for symbol in symbols
            if (frame := self.frames.get(symbol)) is not None
        }


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.config = ReportConfig(
            cache_dir=self.root / "cache",
            output_dir=self.root / "output",
            as_of=NOW,
            max_attempts=1,
            retry_delay=0,
            show_volume=False,
            display_years=1,
            export_timeframes=("daily", "weekly"),
        )

    def tearDown(self):
        self.temp.cleanup()

    def report(self, frames=None, config=None, instruments=None):
        provider = FakeProvider(frames or {"BTC-USD": prices()})
        report = MarketReport(config or self.config, instruments or [COIN], provider, progress=None)
        report.update()
        return report, provider

    def test_ma_and_bollinger_have_known_values_and_full_windows(self):
        config = replace(self.config, ma_windows=(3, 2), show_bollinger=True, bb_window=3)
        frame = prices("2026-01-01", "2026-01-05")
        frame["Close"] = [1.0, 2.0, 3.0, 4.0, 5.0]
        result = add_indicators(frame, config)
        self.assertTrue(result["SMA_3"].iloc[:2].isna().all())
        self.assertEqual(result["SMA_3"].iloc[-1], 4)
        self.assertAlmostEqual(result["BB_upper"].iloc[-1], 4 + 2 * np.sqrt(2 / 3))
        self.assertAlmostEqual(result["BB_lower"].iloc[-1], 4 - 2 * np.sqrt(2 / 3))

    def test_rsi_uses_fourteen_changes_then_wilder_smoothing(self):
        frame = prices("2026-01-01", "2026-01-16")
        frame["Close"] = 100 + np.cumsum([0, *([2, -1] * 7), -2])
        rsi = add_indicators(frame, self.config)["RSI_14"]
        self.assertTrue(rsi.iloc[:14].isna().all())
        self.assertAlmostEqual(rsi.iloc[14], 66.66666667)
        self.assertAlmostEqual(rsi.iloc[15], 60.46511628)
        for changes, expected in ((1.0, 100.0), (-1.0, 0.0), (0.0, 50.0)):
            frame["Close"] = 100 + np.arange(len(frame)) * changes
            self.assertEqual(add_indicators(frame, self.config)["RSI_14"].iloc[-1], expected)

    def test_default_is_six_month_daily_candles(self):
        config = ReportConfig()
        self.assertEqual(config.chart_start(pd.Timestamp(NOW)), pd.Timestamp("2026-04-24"))
        self.assertEqual(config.timeframe, "daily")
        self.assertEqual(config.export_timeframes, ("daily",))
        self.assertEqual(config.chart_type, "candlestick")
        self.assertEqual(config.volume_ma_window, 50)
        self.assertFalse(config.show_bollinger)

    def test_category_order_is_shared_stable_and_independent_of_market(self):
        items = [
            replace(COIN, symbol=f"S{index}", category=category, market="HK" if index % 2 else "US")
            for index, category in enumerate(reversed(CATEGORY_ORDER))
        ]
        extra_macro = replace(COIN, symbol="EXTRA", category=" mAcRo ")
        unknown = replace(COIN, symbol="UNKNOWN", category="Unlisted")
        blank = replace(COIN, symbol="BLANK", category="")
        source = [unknown, *items, extra_macro, blank]
        ordered = ordered_instruments(source)
        self.assertEqual([i.category for i in ordered if i in items], list(CATEGORY_ORDER))
        self.assertEqual(ordered[:2], [items[-1], extra_macro])
        self.assertEqual(ordered[-2:], [unknown, blank])
        self.assertEqual(source[0], unknown)  # Sorting never mutates input.
        report = MarketReport(self.config, source, progress=None)
        self.assertEqual(report.instruments, ordered)
        alias = replace(COIN, category="cpu / gpu")
        self.assertEqual(ordered_instruments([items[0], alias])[0], alias)

    def test_pdf_chart_capacity_is_validated(self):
        self.assertEqual(ReportConfig().pdf_charts_per_page, 1)
        for capacity in (1, 9, 12):
            self.assertEqual(ReportConfig(pdf_charts_per_page=capacity).pdf_charts_per_page, capacity)
        for invalid in (0, 2, 10, "9", True, 9.0, None):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "1, 9, or 12"):
                ReportConfig(pdf_charts_per_page=invalid)

    def test_output_mode_is_validated(self):
        self.assertEqual(ReportConfig().output_mode, "report")
        self.assertEqual(ReportConfig(output_mode="images_csv").output_mode, "images_csv")
        with self.assertRaisesRegex(ValueError, "output_mode"):
            ReportConfig(output_mode="typo")

    def test_bollinger_bands_are_opt_in_for_calculations_and_charts(self):
        from market_analysis.charts import plotting

        plt = plotting()
        for enabled in (False, True):
            config = replace(self.config, show_bollinger=enabled, ma_windows=(10,))
            report, _ = self.report(config=config)
            self.assertEqual("BB_upper" in report.bars(COIN.symbol), enabled)
            fig = report.plot_stock(COIN.symbol)
            try:
                labels = {line.get_label() for line in fig.axes[0].lines}
                self.assertEqual("BOLL upper" in labels, enabled)
                self.assertEqual("BOLL lower" in labels, enabled)
                self.assertEqual("BOLL middle" in labels, enabled)
                self.assertEqual(any(text.get_text().startswith("BOLL(") for text in fig.texts), enabled)
            finally:
                plt.close(fig)

    def test_right_axis_price_badge_uses_latest_daily_close_on_weekly_charts(self):
        from market_analysis.charts import format_price, plotting

        plt = plotting()
        for scale in ("linear", "log"):
            config = replace(self.config, as_of="2026-10-21T12:00:00Z", price_scale=scale)
            report, _ = self.report(config=config)
            daily_close = report.bars(COIN.symbol, "daily")["Close"].iloc[-1]
            weekly_close = report.bars(COIN.symbol, "weekly")["Close"].iloc[-1]
            self.assertNotEqual(daily_close, weekly_close)
            fig = report.plot_stock(COIN.symbol, "weekly")
            try:
                axis = fig.axes[0]
                badge = next(text for text in axis.texts if text.get_gid() == "current_price_label")
                line = next(line for line in axis.lines if line.get_gid() == "current_price_line")
                self.assertEqual(badge.get_text(), format_price(daily_close))
                self.assertEqual(badge.xy, (1, daily_close))
                self.assertEqual(list(line.get_ydata()), [daily_close, daily_close])
                # Ensure drawing works with both price scales and a reserved margin.
                fig.canvas.draw()
                self.assertLess(badge.get_window_extent().x1, fig.bbox.x1)
            finally:
                plt.close(fig)

    def test_premarket_uses_latest_complete_bar_from_todays_session(self):
        from market_analysis.charts import plotting

        now = pd.Timestamp("2026-11-06T07:02:00-05:00").tz_convert("UTC")
        spy = Instrument("SPY", "SPDR S&P 500 ETF", "US", "USD", "etf")
        qqq = replace(spy, symbol="QQQ", name="Invesco QQQ")
        daily = prices("2024-01-01", "2026-11-06", "B")
        daily["Adj Close"] = daily["Close"] * 0.99
        provider = FakeProvider({spy.symbol: daily, qqq.symbol: daily})
        config = replace(self.config, as_of=None)
        times = pd.DatetimeIndex(
            [
                "2026-11-05 19:55",
                "2026-11-06 03:55",
                "2026-11-06 06:50",
                "2026-11-06 06:55",
                "2026-11-06 06:56",
                "2026-11-06 07:00",
                "2026-11-06 09:30",
            ],
            tz="America/New_York",
        )
        bars = pd.DataFrame(
            {
                ("SPY", "Close"): [90, 91, 95, 96, 97, 98, 99],
                ("QQQ", "Close"): [80, 81, np.nan, 0, np.nan, 88, 89],
            },
            index=times,
        )
        with patch("yfinance.download", return_value=bars) as download:
            # An offline mock must not contend with a live project's job lock.
            guard = NetworkGuard(root=self.root / "network")
            provider.fetch_extended = YahooProvider(config, guard=guard).fetch_extended
            with patch("market_analysis.engine.utc_timestamp", return_value=now):
                report = MarketReport(config, [spy, qqq], provider, progress=None)
            status = report.update().set_index("Symbol")
        download.assert_called_once()
        kwargs = download.call_args.kwargs
        self.assertEqual(kwargs["tickers"], ["SPY", "QQQ"])
        self.assertEqual(kwargs["interval"], "5m")
        self.assertTrue(kwargs["prepost"])
        self.assertFalse(kwargs["ignore_tz"])
        self.assertEqual(status.at["SPY", "Extended price"], 96)
        self.assertEqual(status.at["SPY", "Extended time"], "2026-11-06T11:55:00+00:00")
        self.assertIn("No completed pre-market bars", status.at["QQQ", "Extended quote note"])
        self.assertNotIn("QQQ", report.extended_quotes)
        self.assertEqual(report.bars("SPY").index[-1], pd.Timestamp("2026-11-05"))
        plt = plotting()
        fig = report.plot_stock("SPY")
        try:
            axis = fig.axes[0]
            badge = next(text for text in axis.texts if text.get_gid() == "extended_price_label")
            self.assertEqual(badge.get_text(), "Pre 96.00\n11/06 06:55 ET")
            self.assertTrue(any(line.get_gid() == "current_price_line" for line in axis.lines))
        finally:
            plt.close(fig)

    def test_extended_session_windows_follow_the_us_exchange_calendar(self):
        for as_of, expected in (
            ("2026-10-30T07:00:00-04:00", ("Pre", "2026-10-30T08:00Z", "2026-10-30T13:30Z")),
            ("2026-11-06T07:00:00-05:00", ("Pre", "2026-11-06T09:00Z", "2026-11-06T14:30Z")),
            ("2026-11-06T09:30:00-05:00", None),
            ("2026-11-08T10:00:00-05:00", ("Post", "2026-11-06T21:00Z", "2026-11-07T01:00Z")),
            ("2026-11-27T14:00:00-05:00", ("Post", "2026-11-27T18:00Z", "2026-11-28T01:00Z")),
        ):
            with self.subTest(as_of=as_of):
                now = pd.Timestamp(as_of)
                clock = MarketClock(now, self.config.history_start(now))
                if expected is not None:
                    session, start, end = expected
                    expected = session, pd.Timestamp(start), pd.Timestamp(end)
                self.assertEqual(clock.us_extended_window(), expected)

    def test_volume_average_requires_full_window_and_includes_warmup(self):
        data = prices("2025-01-01", "2026-10-23")
        data["Volume"] = np.arange(1, len(data) + 1, dtype=float)
        report, _ = self.report({COIN.symbol: data})
        daily = report.bars(COIN.symbol, "daily")
        self.assertTrue(daily["Volume_SMA_50"].iloc[:49].isna().all())
        self.assertEqual(daily["Volume_SMA_50"].iloc[49], 25.5)
        visible = daily.loc[daily.index >= report.config.chart_start(report.now)]
        self.assertFalse(pd.isna(visible["Volume_SMA_50"].iloc[0]))

    def test_weekly_volume_ma_is_average_of_weekly_totals(self):
        data = prices()
        data["Volume"] = np.arange(1, len(data) + 1, dtype=float)
        report, _ = self.report({COIN.symbol: data})
        weekly = report.bars(COIN.symbol, "weekly")
        self.assertTrue(weekly["Volume_SMA_50"].iloc[:49].isna().all())
        self.assertEqual(weekly["Volume_SMA_50"].iloc[-1], weekly["Volume"].iloc[-50:].mean())
        self.assertNotEqual(weekly["Volume_SMA_50"].iloc[-1], data["Volume"].iloc[-50:].mean())

    def test_volume_window_is_included_in_history_requirement(self):
        config = ReportConfig(
            timeframe="weekly",
            export_timeframes=("weekly",),
            ma_windows=(10,),
            bb_window=20,
            volume_ma_window=100,
        )
        self.assertGreaterEqual(
            config.chart_start(pd.Timestamp(NOW)) - config.history_start(pd.Timestamp(NOW)),
            pd.Timedelta(weeks=130),
        )

    def test_default_watchlist_has_only_three_editable_fields(self):
        from market_analysis.workflows import load_rows

        rows = load_rows()
        self.assertGreater(len(rows), 100)
        self.assertTrue(all(set(row) == {"symbol", "category", "enabled"} for row in rows))

    def test_disabled_symbols_are_not_resolved(self):
        class MetadataProvider:
            def __init__(self):
                self.calls = []

            def describe(self, symbol):
                self.calls.append(symbol)
                return {
                    "longName": "NVIDIA Corporation",
                    "currency": "USD",
                    "quoteType": "EQUITY",
                    "exchange": "NMS",
                    "exchangeTimezoneName": "America/New_York",
                }

        provider = MetadataProvider()
        rows = [
            {"symbol": "NVDA", "category": "Chips", "enabled": True},
            {"symbol": "DISABLED", "category": "", "enabled": False},
        ]
        items = resolve_watchlist(rows, self.config, provider, progress=None)
        self.assertEqual(provider.calls, ["NVDA"])
        self.assertEqual(
            (items[0].name, items[0].currency, items[0].market, items[0].asset_type),
            ("NVIDIA Corporation", "USD", "US", "stock"),
        )
        self.assertEqual(items[0].category, "Chips")
        rows[0]["category"] = "Updated category"
        with patch(
            "market_analysis.provider.YahooProvider.__init__",
            side_effect=AssertionError("Must reuse metadata cache"),
        ):
            cached = resolve_watchlist(rows, self.config, progress=None)
        self.assertEqual(cached[0].category, "Updated category")
        self.assertEqual(cached[0].name, "NVIDIA Corporation")

    def test_metadata_cache_only_uses_legacy_cache_without_network(self):
        self.report()
        rows = [{"symbol": COIN.symbol, "category": "Edited in notebook", "enabled": True}]
        with patch(
            "market_analysis.provider.YahooProvider.__init__", side_effect=AssertionError("network forbidden")
        ):
            items = resolve_watchlist(rows, replace(self.config, data_mode="cache_only"), progress=None)
        self.assertEqual(items[0].name, COIN.name)
        self.assertEqual(items[0].category, "Edited in notebook")
        self.assertFalse(items[0].metadata_error)

    def test_unavailable_metadata_is_a_failed_row_not_a_price_request(self):
        rows = [{"symbol": "UNKNOWN", "category": "", "enabled": True}]
        with patch(
            "market_analysis.provider.YahooProvider.__init__", side_effect=AssertionError("network forbidden")
        ):
            items = resolve_watchlist(rows, replace(self.config, data_mode="cache_only"), progress=None)
        provider = FakeProvider({})
        report = MarketReport(self.config, items, provider, progress=None)
        status = report.update()
        self.assertEqual(status["Status"].iloc[0], "failed")
        self.assertEqual(provider.calls, [])
        self.assertIn("metadata unavailable", status["Notes"].iloc[0])
        output = report.export()
        from pypdf import PdfReader

        self.assertIn(
            "No completed price bars",
            "\n".join(page.extract_text() for page in PdfReader(output["pdf"]).pages),
        )

    def test_yahoo_metadata_maps_all_international_markets_and_crypto(self):
        for symbol, exchange, currency, quote_type, market in [
            ("0700.HK", "HKG", "HKD", "EQUITY", "HK"),
            ("600519.SS", "SHH", "CNY", "EQUITY", "SH"),
            ("000001.SZ", "SHZ", "CNY", "EQUITY", "SZ"),
            ("6324.T", "JPX", "JPY", "EQUITY", "JP"),
            ("005930.KS", "KSC", "KRW", "EQUITY", "KR"),
            ("108490.KQ", "KOE", "KRW", "EQUITY", "KR"),
            ("CL=F", "NYM", "USD", "FUTURE", "US_FUTURES"),
            ("SI=F", "CMX", "USD", "FUTURE", "US_FUTURES"),
            ("ZC=F", "CBT", "USX", "FUTURE", "US_FUTURES"),
            ("^VIX", "CXI", "USD", "INDEX", "CBOE"),
            ("^TNX", "CGI", "USD", "INDEX", "CBOE"),
            ("BTC-USD", "CCC", "USD", "CRYPTOCURRENCY", "CRYPTO"),
        ]:
            with self.subTest(symbol=symbol):
                info = {
                    "shortName": symbol,
                    "exchange": exchange,
                    "currency": currency,
                    "quoteType": quote_type,
                }
                item = instrument_from_yahoo(symbol, "Category", info)
                self.assertEqual((item.market, item.currency), (market, currency))

    def test_index_without_quote_currency_uses_points_but_equity_requires_currency(self):
        info = {"shortName": "Hang Seng TECH Index", "exchange": "HKG", "quoteType": "INDEX"}
        item = instrument_from_yahoo("HSTECH.HK", "Macro", info)
        self.assertEqual((item.market, item.currency, item.asset_type), ("HK", "POINTS", "index"))
        self.assertIn("points", item.metadata_note)
        with self.assertRaisesRegex(ValueError, "currency"):
            instrument_from_yahoo("0700.HK", "Stocks", {**info, "quoteType": "EQUITY"})

    def test_added_market_calendars_respect_local_session_closes(self):
        clock = MarketClock("2026-10-28T08:00:00+00:00", "2026-10-01", close_delay_minutes=0)
        for market, expected_date, expected_close in [
            ("JP", "2026-10-28", "2026-10-28T06:30:00Z"),
            ("KR", "2026-10-28", "2026-10-28T06:30:00Z"),
            ("US_FUTURES", "2026-10-27", "2026-10-27T22:00:00Z"),
        ]:
            with self.subTest(market=market):
                latest = clock.latest_completed(market)
                self.assertEqual(latest, pd.Timestamp(expected_date))
                self.assertEqual(clock.schedule(market).loc[latest, "close"], pd.Timestamp(expected_close))

    def test_metadata_missing_asset_type_uses_yahoo_history_metadata(self):
        ticker = SimpleNamespace(
            get_info=lambda: {
                "currency": "USD",
                "exchangeTimezoneName": "America/New_York",
                "quoteType": None,
            },
            get_history_metadata=lambda: {"exchangeName": "NMS", "instrumentType": "ETF"},
        )
        provider = YahooProvider.__new__(YahooProvider)
        provider.guard = SimpleNamespace(job=nullcontext, check=lambda: None)
        provider.session = None
        provider.yf = SimpleNamespace(Ticker=lambda symbol, **kwargs: ticker)
        item = instrument_from_yahoo("QQQ", "", provider.describe("QQQ"))
        self.assertEqual(item.asset_type, "etf")
        self.assertEqual(item.market, "US")

    def test_three_field_watchlist_validates_enabled_without_coercing_false_strings(self):
        with self.assertRaisesRegex(ValueError, "True or False"):
            watchlist_rows([{"symbol": "NVDA", "category": "", "enabled": "False"}])

    def test_percentage_denominator_is_the_moving_average(self):
        self.assertAlmostEqual(distance_percent(110, 100), 10)
        self.assertAlmostEqual(distance_percent(90, 100), -10)
        self.assertTrue(np.isnan(distance_percent(100, np.nan)))
        self.assertTrue(np.isnan(distance_percent(100, 0)))

    def test_adjusted_high_low_and_close_use_same_factor(self):
        frame = prices("2026-01-01", "2026-01-05")
        frame["Adj Close"] *= 0.5
        adjusted = price_frame(frame)
        for field in ["Open", "High", "Low", "Close"]:
            np.testing.assert_allclose(adjusted[field], frame[field] * 0.5)
        np.testing.assert_allclose(adjusted["Volume"], frame["Volume"])

    def test_crypto_aggregation_includes_weekends_and_excludes_incomplete_week(self):
        clock = MarketClock(NOW, "2020-01-01")
        daily = price_frame(prices("2026-10-05", "2026-10-23"))
        weekly = weekly_bars(daily, COIN, clock)
        self.assertEqual(list(weekly.index), list(pd.to_datetime(["2026-10-11", "2026-10-18"])))
        self.assertEqual(weekly["Volume"].iloc[0], 7000)
        self.assertEqual(weekly["Open"].iloc[0], daily["Open"].iloc[0])
        self.assertEqual(weekly["Close"].iloc[0], daily["Close"].iloc[6])
        self.assertEqual(weekly["High"].iloc[0], daily["High"].iloc[:7].max())
        self.assertEqual(weekly["Low"].iloc[0], daily["Low"].iloc[:7].min())

    def test_holiday_shortened_stock_week_is_completed_after_thursday_close(self):
        item = Instrument("QQQ", "QQQ", "US", "USD", "etf")
        # Good Friday 2026 is April 3; Thursday is this week's final session.
        clock = MarketClock("2026-04-02T23:00:00Z", "2025-01-01")
        dates = clock.sessions("US", "2026-03-30", "2026-04-03")
        self.assertEqual(len(dates), 4)
        frame = price_frame(prices("2026-03-30", "2026-04-02"))
        weekly = weekly_bars(frame, item, clock)
        self.assertEqual(len(weekly), 1)
        self.assertEqual(weekly.index[-1], pd.Timestamp("2026-04-03"))
        self.assertEqual(weekly["Source Date"].iloc[-1], pd.Timestamp("2026-04-02"))

    def test_stock_union_weekend_rows_are_not_filled(self):
        item = Instrument("QQQ", "QQQ", "US", "USD", "etf")
        data = prices("2026-10-16", "2026-10-20")
        data.loc["2026-10-17":"2026-10-18", :] = np.nan
        clean = normalise_daily(data, item)
        self.assertEqual(len(clean), 3)
        self.assertNotIn(pd.Timestamp("2026-10-17"), clean.index)

    def test_incremental_fetch_uses_overlap_then_current_cache_needs_no_request(self):
        initial = replace(self.config, as_of="2026-10-23T12:00:00+08:00")
        first, _ = self.report(config=initial)
        old_end = first.frames[COIN.symbol].index[-1]
        report, provider = self.report()
        self.assertEqual(len(provider.calls), 1)
        self.assertEqual(provider.calls[0][1], old_end - pd.Timedelta(days=14))
        self.assertEqual(report.frames[COIN.symbol].index[-1], pd.Timestamp("2026-10-23"))
        self.assertTrue(report.frames[COIN.symbol].index.is_unique)
        current, provider = self.report()
        self.assertEqual(provider.calls, [])
        self.assertEqual(current.status()["Status"].iloc[0], "fresh")

    def test_cache_only_cannot_construct_network_provider(self):
        self.report()
        with patch(
            "market_analysis.provider.YahooProvider.__init__", side_effect=AssertionError("network forbidden")
        ):
            report = MarketReport(replace(self.config, data_mode="cache_only"), [COIN], progress=None)
            report.update()
            self.assertFalse(report.summary("weekly").empty)
            self.assertIsNone(report.provider)

    def test_backfill_and_tail_skip_the_existing_middle(self):
        old = normalise_daily(prices("2025-01-01", "2026-10-22"), COIN)
        CacheStore(self.config).save(
            COIN,
            old,
            {
                "history_checked_start": "2025-01-01",
                "last_full_refresh": "2026-10-23T04:00:00Z",
                "last_check_at": "2026-10-23T04:00:00Z",
            },
        )
        # Keep prices identical in the overlap while providing earlier history.
        data = prices()
        data.loc[old.index, :] = old
        report, provider = self.report({COIN.symbol: data})
        self.assertEqual(len(provider.calls), 2)
        self.assertEqual(provider.calls[0][2], old.index.min() + pd.Timedelta(days=15))
        self.assertEqual(provider.calls[1][1], old.index.max() - pd.Timedelta(days=14))
        self.assertEqual(report.frames[COIN.symbol].index.max(), pd.Timestamp("2026-10-23"))

    def test_failed_update_preserves_cache_bytes_and_marks_stale(self):
        self.report(config=replace(self.config, as_of="2026-10-23T12:00:00+08:00"))
        path, _ = CacheStore(self.config).paths(COIN.symbol)
        before = path.read_bytes()
        provider = FakeProvider({})
        report = MarketReport(self.config, [COIN], provider, progress=None)
        report.update()
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(report.status()["Status"].iloc[0], "stale")

    def test_backfill_adjustment_refresh_preserves_cached_tail(self):
        old = normalise_daily(prices("2025-01-01", "2026-10-22"), COIN)
        CacheStore(self.config).save(COIN, old, {
            "history_checked_start": "2025-01-01",
            "last_full_refresh": "2026-10-23T04:00:00Z",
        })
        revised = prices()
        revised["Adj Close"] *= 0.8
        report, provider = self.report({COIN.symbol: revised})
        self.assertEqual(len(provider.calls), 2)
        self.assertEqual(provider.calls[1][2], pd.Timestamp("2026-10-24"))
        self.assertEqual(report.frames[COIN.symbol].index.max(), pd.Timestamp("2026-10-23"))
        self.assertEqual(report.status()["Status"].iloc[0], "fresh")
        self.assertEqual(report.metadata[COIN.symbol]["history_checked_start"], str(report.required_start.date()))

    def test_historical_adjustment_triggers_full_rebase(self):
        self.report(config=replace(self.config, as_of="2026-10-23T12:00:00+08:00"))
        revised = prices()
        revised["Adj Close"] *= 0.8
        report, provider = self.report({COIN.symbol: revised})
        self.assertEqual(len(provider.calls), 2)
        self.assertEqual(report.status()["Action"].iloc[0], "adjustment_refresh")
        first = report.frames[COIN.symbol].iloc[0]
        self.assertAlmostEqual(first["Adj Close"] / first["Close"], 0.8)

    def test_failed_rebase_does_not_mix_new_adjustments_with_old_prices(self):
        self.report(config=replace(self.config, as_of="2026-10-23T12:00:00+08:00"))
        path, _ = CacheStore(self.config).paths(COIN.symbol)
        before = path.read_bytes()
        revised = prices()
        revised["Adj Close"] *= 0.8
        provider = FakeProvider({COIN.symbol: revised})
        provider.fail_full = True
        report = MarketReport(self.config, [COIN], provider, progress=None)
        report.update()
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(report.status()["Status"].iloc[0], "stale")
        self.assertIn("Adjustment refresh failed", report.status()["Notes"].iloc[0])

    def test_current_cache_with_a_partial_split_is_repaired_and_refreshed(self):
        item = Instrument("TEST", "Split ETF", "US", "USD", "etf")
        correct = normalise_daily(prices("2020-01-01", "2026-10-23", "B"), item)
        correct.loc["2026-10-22", "Stock Splits"] = 3
        cached = correct.copy()
        block = slice("2026-10-19", "2026-10-21")
        price_columns = ["Open", "High", "Low", "Close", "Adj Close"]
        cached.loc[block, price_columns] *= 3
        cached.loc[block, "Volume"] /= 3
        store = CacheStore(self.config)
        store.save(
            item, cached, {"history_checked_start": "2020-01-01", "last_full_refresh": "2026-10-23T04:00:00Z"}
        )
        offline = MarketReport(replace(self.config, data_mode="cache_only"), [item], progress=None)
        offline.update()
        assert_frame_equal(offline.frames[item.symbol], correct, check_freq=False)
        assert_frame_equal(store.load(item)[0], cached, check_freq=False)

        report, provider = self.report({item.symbol: correct}, instruments=[item])
        self.assertEqual(len(provider.calls), 1)
        self.assertEqual(provider.calls[0][1], correct.index[0])
        self.assertEqual(report.status()["Action"].iloc[0], "adjustment_refresh")
        assert_frame_equal(store.load(item)[0], correct, check_freq=False)
        self.assertEqual(self.report({item.symbol: correct}, instruments=[item])[1].calls, [])

    def test_reverse_split_can_leave_the_split_day_on_the_old_basis(self):
        correct = prices("2026-10-19", "2026-10-23")
        correct.loc["2026-10-22", "Stock Splits"] = 0.2
        correct.loc["2026-10-21", "Dividends"] = 0.5
        for stale_adjusted_close in (True, False):
            with self.subTest(stale_adjusted_close=stale_adjusted_close):
                cached = correct.copy()
                block = slice("2026-10-20", "2026-10-22")
                columns = ["Open", "High", "Low", "Close", "Dividends"]
                if stale_adjusted_close:
                    columns.append("Adj Close")
                cached.loc[block, columns] *= 0.2
                cached.loc[block, "Volume"] /= 0.2
                fixed, events = repair_split_prices(cached)
                self.assertEqual(events, ["2026-10-22"])
                assert_frame_equal(fixed, correct)
                self.assertEqual(repair_split_prices(fixed)[1], [])
                cached["Stock Splits"] = 0.0
                self.assertEqual(repair_split_prices(cached)[1], [])

    def test_ipo_history_is_not_repeatedly_backfilled(self):
        frame = prices("2026-09-01", "2026-10-23")
        report, _ = self.report({COIN.symbol: frame})
        row = report.summary("weekly").iloc[0]
        self.assertTrue(np.isnan(row["vs 200W %"]))
        self.assertEqual(row["52W coverage"], "partial")
        _, provider = self.report({COIN.symbol: frame})
        self.assertEqual(provider.calls, [])

    def test_high_low_ranges_use_daily_extremes_calendar_windows_and_same_basis(self):
        data = prices()
        asof = data.index[-1]
        data.loc[asof - pd.Timedelta(weeks=13), "High"] = 5000  # excluded from 13W
        data.loc[asof - pd.Timedelta(days=20), "Low"] = 1
        data["Adj Close"] *= 0.5
        report, _ = self.report({COIN.symbol: data})
        daily, weekly = report.summary("daily").iloc[0], report.summary("weekly").iloc[0]
        self.assertEqual(daily["52W high"], 2500)
        self.assertLess(daily["13W high"], 2500)
        self.assertEqual(daily["13W low"], 0.5)
        for field in ["52W high", "52W low", "13W high", "13W low", "Price date", "Latest price"]:
            self.assertEqual(daily[field], weekly[field])

    def test_csv_and_parquet_round_trip_with_checksum(self):
        data = normalise_daily(prices("2026-01-01", "2026-01-05"), COIN)
        for fmt in ("csv", "parquet"):
            with self.subTest(format=fmt):
                cache = CacheStore(replace(self.config, cache_format=fmt))
                cache.save(COIN, data, {"history_checked_start": "2026-01-01"})
                loaded, _ = cache.load(COIN)
                assert_frame_equal(loaded, data, check_freq=False)
                path, _ = cache.paths(COIN.symbol)
                path.write_bytes(path.read_bytes() + b"corruption")
                with self.assertRaisesRegex(ValueError, "checksum"):
                    cache.load(COIN)

    def test_historical_asof_uses_no_future_bars_and_leaves_cache_unchanged(self):
        self.report()
        path, _ = CacheStore(self.config).paths(COIN.symbol)
        before = path.read_bytes()
        report, provider = self.report(config=replace(self.config, as_of="2026-09-01T12:00:00+08:00"))
        self.assertEqual(provider.calls, [])
        self.assertEqual(report.frames[COIN.symbol].index[-1], pd.Timestamp("2026-08-31"))
        self.assertEqual(path.read_bytes(), before)

    def test_watchlist_preserves_zeros_and_validates_mainland_formats(self):
        path = self.root / "watchlist.csv"
        path.write_text(
            "symbol,name,market,currency,asset_type,category,enabled\n"
            "000001.SZ,Ping An Bank,SZ,CNY,stock,Bank,true\n"
            "600519.SS,Moutai,SH,CNY,stock,Consumer,true\n",
            encoding="utf-8",
        )
        items = load_watchlist(path)
        self.assertEqual(items[0].symbol, "000001.SZ")
        clock = MarketClock(NOW, "2020-01-01")
        for market in ("SH", "SZ"):
            sessions = clock.sessions(market, "2026-10-01", "2026-10-09")
            self.assertNotIn(pd.Timestamp("2026-10-01"), sessions)
            self.assertIn(pd.Timestamp("2026-10-09"), sessions)

    def test_101_symbols_are_fetched_in_bounded_batches(self):
        items = [replace(COIN, symbol=f"COIN{i}-USD") for i in range(101)]
        data = prices("2026-09-01", "2026-10-23")
        report, provider = self.report({i.symbol: data for i in items}, instruments=items)
        self.assertEqual(len(report.status()), 101)
        self.assertEqual(len(provider.calls), 5)
        self.assertTrue(all(len(call[0]) <= 25 for call in provider.calls))

    def test_pdf_page_count_index_and_empty_symbol_status_page(self):
        from pypdf import PdfReader

        missing = replace(COIN, symbol="MISSING-USD", name="Unavailable example")
        report, _ = self.report(instruments=[COIN, missing])
        output = report.export()
        pdf = PdfReader(output["pdf"])
        manifest = json.loads((Path(output["directory"]) / "manifest.json").read_text())
        self.assertEqual(len(pdf.pages), manifest["total_pdf_pages"])
        self.assertEqual(len(pdf.pages), 10)  # five intro pages + Crypto divider + four chart/status pages
        self.assertEqual(manifest["category_pages"], [{"category": "Crypto", "page": 6}])
        self.assertEqual(pdf.pages[5].extract_text().strip(), "Crypto")
        self.assertIn("Valuation table", "\n".join(page.extract_text() for page in pdf.pages))
        valuations = pd.read_csv(output["valuations_csv"])
        self.assertEqual(set(valuations["Symbol"]), {COIN.symbol, missing.symbol})
        for chart in manifest["chart_pages"]:
            text = pdf.pages[chart["page"] - 1].extract_text()
            self.assertIn(chart["symbol"], text)
            self.assertIn(chart["timeframe"].upper(), text)
        empty_page = [p for p in manifest["chart_pages"] if p["symbol"] == missing.symbol][0]
        self.assertIn("No completed price bars", pdf.pages[empty_page["page"] - 1].extract_text())

    def test_images_csv_exports_visible_chart_data_without_pdf_or_network(self):
        missing = replace(COIN, symbol="MISSING-USD", name="Unavailable example")
        for bollinger in (False, True):
            with self.subTest(bollinger=bollinger):
                config = replace(
                    self.config,
                    output_mode="images_csv",
                    export_pdf=True,
                    export_png=False,
                    export_html=True,
                    show_bollinger=bollinger,
                    display_years=None,
                    display_months=6,
                )
                report, provider = self.report(config=config, instruments=[COIN, missing])
                requests = len(provider.calls)
                with patch(
                    "market_analysis.provider.YahooProvider.__init__",
                    side_effect=AssertionError("network forbidden"),
                ), patch(
                    "matplotlib.backends.backend_pdf.PdfPages", side_effect=AssertionError("PDF forbidden")
                ), patch(
                    "market_analysis.charts.pack_chart_pages", side_effect=AssertionError("PDF forbidden")
                ), patch("market_analysis.charts.cover_page", side_effect=AssertionError("PDF forbidden")):
                    outputs = report.export()
                self.assertEqual(len(provider.calls), requests)
                directory = Path(outputs["directory"])
                self.assertNotIn("pdf", outputs)
                self.assertNotIn("html", outputs)
                self.assertFalse(list(directory.glob("*.pdf")))
                self.assertFalse(list(directory.glob("*.html")))
                self.assertEqual(len(list(Path(outputs["png_directory"]).glob("*.png"))), 4)
                self.assertEqual(len(list(Path(outputs["chart_data_directory"]).glob("*.csv"))), 4)
                for filename in (
                    "summary_daily.csv",
                    "summary_weekly.csv",
                    "valuations.csv",
                    "run_status.csv",
                ):
                    self.assertEqual(
                        set(pd.read_csv(directory / filename)["Symbol"]), {COIN.symbol, missing.symbol}
                    )
                manifest = json.loads((directory / "manifest.json").read_text())
                self.assertEqual(manifest["output_mode"], "images_csv")
                self.assertEqual(manifest["price_basis"], config.price_basis)
                self.assertEqual(manifest["total_pdf_pages"], 0)
                self.assertEqual(manifest["chart_or_status_pages"], 0)
                self.assertEqual(manifest["category_pages"], [])
                self.assertTrue(all(c["page"] is None and c["slot"] is None for c in manifest["chart_pages"]))
                self.assertEqual(len(manifest["chart_files"]), 4)
                for entry in manifest["chart_files"]:
                    self.assertTrue((directory / entry["png"]).is_file())
                    data = pd.read_csv(
                        directory / entry["csv"], index_col="Date", parse_dates=["Date", "Source Date"]
                    )
                    self.assertEqual(len(data), entry["rows"])
                    self.assertEqual("BB_upper" in data, bollinger)
                    if entry["symbol"] == missing.symbol:
                        self.assertTrue(data.empty)
                        self.assertIn("RSI_14", data)
                        continue
                    bars = report.bars(COIN.symbol, entry["timeframe"])
                    expected = bars.loc[bars.index >= config.chart_start(report.now), data.columns]
                    assert_frame_equal(data, expected, check_dtype=False, check_freq=False, rtol=1e-11)
                    # Trimming after indicator calculation retains warm-up values.
                    self.assertTrue(data["SMA_200"].notna().all())

    def test_pdf_layouts_preserve_category_sections_modes_and_missing_tiles(self):
        from pypdf import PdfReader
        from market_analysis.plans import EntryPlanReport, TradePlan

        items = [
            replace(COIN, symbol="OTHER", category="Other"),
            replace(COIN, symbol="TECH-Z", category="BigTech"),
            replace(COIN, symbol="MACRO", category="Macro"),
            COIN,
            replace(COIN, symbol="COMMODITY", category="Commodity"),
            replace(COIN, symbol="TECH-A", category="big tech"),
            replace(COIN, symbol="UNKNOWN", category="Unlisted"),
        ]
        items += [replace(COIN, symbol=f"TECH-{letter}", category="BigTech") for letter in "BCDEF"]
        expected = [
            "MACRO",
            "COMMODITY",
            "BTC-USD",
            "TECH-Z",
            "TECH-A",
            *[f"TECH-{letter}" for letter in "BCDEF"],
            "OTHER",
            "UNKNOWN",
        ]
        for mode in ("standard", "entry_plan"):
            for capacity in (1, 9, 12):
                with self.subTest(mode=mode, capacity=capacity):
                    config = replace(
                        self.config,
                        pdf_charts_per_page=capacity,
                        export_html=(mode == "standard" and capacity == 9),
                    )
                    report, _ = self.report(config=config, instruments=items)
                    if mode == "entry_plan":
                        plans = {
                            i.symbol: TradePlan(
                                i.symbol, 110.0, 95.0, entry_high=115.0, price_basis=config.price_basis
                            )
                            for i in items
                        }
                        planned = EntryPlanReport(config, items, plans, progress=None)
                        planned.frames, planned.records = report.frames, report.records
                        report = planned
                    with patch(
                        "market_analysis.provider.YahooProvider.__init__",
                        side_effect=AssertionError("network forbidden"),
                    ):
                        outputs = report.export()
                    directory = Path(outputs["directory"])
                    manifest = json.loads((directory / "manifest.json").read_text())
                    pdf = PdfReader(outputs["pdf"])
                    charts = manifest["chart_pages"]
                    sections = manifest["category_pages"]
                    intro_count = sections[0]["page"] - 1
                    sheet_count = 24 if capacity == 1 else 7
                    self.assertEqual(manifest["chart_count"], 24)
                    self.assertEqual(manifest["chart_or_status_pages"], sheet_count)
                    self.assertEqual(
                        [s["category"] for s in sections],
                        ["Macro", "Commodity", "Crypto", "BigTech", "Other", "Unlisted"],
                    )
                    self.assertEqual(len(pdf.pages), intro_count + 6 + sheet_count)
                    self.assertEqual(manifest["pdf_charts_per_page"], capacity)
                    self.assertEqual(len(pdf.pages), manifest["total_pdf_pages"])
                    self.assertEqual([i["symbol"] for i in manifest["instruments"]], expected)
                    self.assertEqual([i["symbol"] for i in charts], [s for s in expected for _ in range(2)])
                    self.assertEqual(
                        pd.read_csv(directory / "summary_daily.csv")["Symbol"].tolist(), expected
                    )
                    self.assertEqual(pd.read_csv(outputs["valuations_csv"])["Symbol"].tolist(), expected)
                    texts = [p.extract_text() for p in pdf.pages]
                    self.assertNotIn("Completed periods | Yahoo Finance", "\n".join(texts))
                    for section in sections:
                        # PDF extraction can insert spaces between kerned glyphs.
                        self.assertEqual(
                            "".join(texts[section["page"] - 1].split()), "".join(section["category"].split())
                        )
                    page_entries = {}
                    for chart in charts:
                        page_entries.setdefault(chart["page"], []).append(chart)
                        text = texts[chart["page"] - 1]
                        self.assertIn(chart["symbol"], text)
                        self.assertIn(chart["timeframe"].upper(), text)
                        self.assertNotIn("Market charts", text)
                        self.assertNotIn("Read left to right", text)
                        if not chart["has_bars"]:
                            self.assertIn("No completed price bars", text)
                    for number, entries in page_entries.items():
                        self.assertLessEqual(len(entries), capacity)
                        self.assertEqual([e["slot"] for e in entries], list(range(1, len(entries) + 1)))
                        self.assertEqual(len({category_key(e["category"]) for e in entries}), 1)
                        for other in charts:
                            if other["page"] != number and other["symbol"] not in {
                                e["symbol"] for e in entries
                            }:
                                self.assertNotIn(other["symbol"], texts[number - 1])
                    self.assertEqual(
                        sorted(page_entries.keys() | {s["page"] for s in sections}),
                        list(range(intro_count + 1, len(pdf.pages) + 1)),
                    )
                    # The large category has a full sheet and a partial sheet; no
                    # charts from the next category fill its remaining slots.
                    tech_pages = [
                        entries
                        for entries in page_entries.values()
                        if category_key(entries[0]["category"]) == "bigtech"
                    ]
                    self.assertEqual(
                        [len(entries) for entries in tech_pages],
                        [1] * 14 if capacity == 1 else [capacity, 14 - capacity],
                    )
                    for section in sections:
                        first = next(
                            c
                            for c in charts
                            if category_key(c["category"]) == category_key(section["category"])
                        )
                        self.assertEqual(first["page"], section["page"] + 1)
                        self.assertEqual(first["slot"], 1)
                    if capacity > 1:
                        first_grid = pdf.pages[charts[0]["page"] - 1]
                        self.assertAlmostEqual(float(first_grid.mediabox.width), 16.54 * 72, places=2)
                        self.assertAlmostEqual(float(first_grid.mediabox.height), 11.69 * 72, places=2)
                    self.assertIn("Chart index", texts[1])
                    if mode == "entry_plan":
                        self.assertIn("Conditional entry: 110.00-115.00", "\n".join(texts[intro_count:]))
                        self.assertTrue((directory / "trade_plan.csv").is_file())
                    if config.export_html:
                        html = Path(outputs["html"]).read_text()
                        card_order = [html.index(f"<h2>{s} -") for s in expected]
                        self.assertEqual(card_order, sorted(card_order))
                    self.assertFalse(list(directory.glob("*.tmp.pdf")))

    def test_chinese_company_names_have_glyph_fallback(self):
        from market_analysis.charts import page, plotting
        import matplotlib

        plt = plotting()
        if len(matplotlib.rcParams["font.family"]) < 2:
            self.skipTest("Install a CJK font to validate Chinese glyph rendering on this platform.")
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            fig = page("9988.HK | 阿里巴巴", "Chinese company name")
            try:
                fig.savefig(io.BytesIO(), format="png", dpi=60)
            finally:
                plt.close(fig)
        self.assertFalse([w for w in caught if "Glyph" in str(w.message)])


if __name__ == "__main__":
    unittest.main()
