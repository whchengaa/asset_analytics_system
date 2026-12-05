"""Offline behavioral checks for selection, pacing and resumable ingestion."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from io import BytesIO
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

import pandas as pd
from curl_cffi.requests import Session

from market_analysis.cache import CacheStore
from market_analysis.backfill import run_full_backfill
from market_analysis.calendars import MarketClock, utc_timestamp
from market_analysis.calibration import calibrate, recommend
from market_analysis.config import ReportConfig
from market_analysis.engine import MarketReport
from market_analysis.ingestion import run_ingestion, validate_item
from market_analysis.instruments import Instrument
from market_analysis.listing_sources import (
    URLS, classify_us, load_listings, parse_hk, parse_sse, parse_sse_etfs, parse_szse_etfs, parse_us,
)
from market_analysis.network import NetworkGuard, DownloadPaused, RequestBudgetExceeded, guarded_session
from market_analysis.paths import CONFIG_DIR
from market_analysis.provider import YahooProvider
from market_analysis.prices import normalise_daily
from market_analysis.stocks import update_stocks
from market_analysis.universe import select_universe
from market_analysis.universe_config import UniverseConfig, Group, RateLimit, load_universe_config
from market_analysis.utils import atomic_json


def bars(start="2016-01-01", end="2026-11-07"):
    index = pd.date_range(start, end)
    return pd.DataFrame(
        {
            "Open": 10.0,
            "High": 12.0,
            "Low": 9.0,
            "Close": 11.0,
            "Adj Close": 11.0,
            "Volume": 100.0,
            "Dividends": 0.0,
            "Stock Splits": 0.0,
        },
        index=index,
    ).rename_axis("Date")


def listing_workbook(values):
    xml = '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
    for i, row in enumerate(values, 1):
        xml += (
            "<row>"
            + "".join(
                f'<c r="{chr(65 + j)}{i}" t="inlineStr"><is><t>{value}</t></is></c>'
                for j, value in enumerate(row)
            )
            + "</row>"
        )
    xml += "</sheetData></worksheet>"
    stream = BytesIO()
    with zipfile.ZipFile(stream, "w") as book:
        book.writestr("xl/worksheets/sheet1.xml", xml)
    return stream.getvalue()


class FakeProvider:
    calls = []
    stop_on = None

    def __init__(self, config, guard):
        self.config, self.guard = config, guard

    def describe(self, symbol):
        return {
            "quoteType": "CRYPTOCURRENCY",
            "exchange": "CCC",
            "currency": "USD",
            "exchangeTimezoneName": "UTC",
        }

    def fetch(self, symbols, start, end):
        self.calls.append(tuple(symbols))
        if self.stop_on in symbols:
            raise RequestBudgetExceeded("simulated request budget")
        return {s: bars().loc[start : end - pd.Timedelta(days=1)] for s in symbols}


class Clock:
    def __init__(self):
        self.value = 1000.0

    def now(self):
        return self.value

    def sleep(self, seconds):
        self.value += seconds


class UniverseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def config(self):
        config = UniverseConfig(
            groups={
                "coins": Group(
                    market="CRYPTO", asset_type="crypto", symbols=["AAA-USD", "BBB-USD", "CCC-USD"]
                ),
                "overlap": Group(market="CRYPTO", asset_type="crypto", symbols=["AAA-USD"]),
                "disabled": Group(enabled=False, market="HK", asset_type="equity", mode="all_listed"),
            }
        )
        config.download.max_backfill_symbols_per_run = 1
        config.download.max_attempts = 1
        return config

    def test_combined_stock_refresh_keeps_price_and_cap_when_forward_ps_is_missing(self):
        config = UniverseConfig(groups={
            "stocks": Group(market="US", asset_type="equity", symbols=["AAA"]),
            "funds": Group(market="US", asset_type="etf", symbols=["QQQ"]),
        })
        config.download.max_attempts = 1
        registry = self.root / "data/universe/registry/latest.json"
        selection = select_universe(config, root=self.root / "data/universe")["selection"]
        atomic_json(registry, {"records": {row["symbol"]: dict(row, selected=True) for row in selection}})
        calls = []

        class StockProvider(FakeProvider):
            def describe(self, symbol):
                return {"quoteType": "EQUITY", "exchange": "NMS", "currency": "USD",
                        "exchangeTimezoneName": "America/New_York"}

            def fetch(self, symbols, start, end):
                calls.extend(("price", symbol) for symbol in symbols)
                clock = MarketClock(utc_timestamp(self.config.as_of), start, self.config.close_delay_minutes)
                dates = clock.sessions("US", start, end - pd.Timedelta(days=1))
                return {symbol: bars(start, end).loc[dates] for symbol in symbols}

            def valuation(self, symbol):
                calls.append(("valuation", symbol))
                return {"market_cap": 750_000_000, "market_cap_currency": "USD", "trailing_pe": 20}

        options = dict(root=self.root, provider_factory=StockProvider, progress=None)
        self.assertEqual(update_stocks(config, **options), 0)
        self.assertEqual(update_stocks(config, **options), 0)
        self.assertEqual(calls, [("price", "AAA"), ("valuation", "AAA")])
        self.assertTrue(json.loads(registry.read_text())["records"]["QQQ"]["selected"])
        coverage = sorted(self.root.glob("output/runs/market-coverage/*_stocks/coverage.csv"))[-1]
        result = pd.read_csv(coverage).iloc[0]
        self.assertEqual(result["Price Status"], "fresh")
        self.assertEqual(result["fundamental.market_cap_usd"], 750_000_000)
        self.assertTrue(pd.isna(result["Forward P/S (next FY)"]))

    def test_stock_refresh_checks_valuations_after_price_metadata_cancellation(self):
        config = UniverseConfig(groups={
            "stocks": Group(market="US", asset_type="equity", symbols=["AAA", "BBB", "CCC"]),
        })
        config.download.max_attempts = 1
        registry = self.root / "data/universe/registry/latest.json"
        selection = select_universe(config, root=self.root / "data/universe")["selection"]
        atomic_json(registry, {"records": {row["symbol"]: dict(row, selected=True) for row in selection}})

        class StockProvider(FakeProvider):
            def describe(self, symbol):
                raise ValueError("Missing chart metadata")

            def valuation(self, symbol):
                return {"market_cap": 750_000_000, "market_cap_currency": "USD"}

        self.assertEqual(update_stocks(config, root=self.root, provider_factory=StockProvider, progress=None), 1)
        path = next(self.root.glob("output/runs/market-coverage/*_stocks/run.json"))
        result = json.loads(path.read_text())
        self.assertIn("Three consecutive instrument failures", result["price_stop_detail"])
        self.assertIsNone(result["stop_detail"])
        self.assertEqual(result["valuation_symbols_refreshed"], 3)

    def test_selection_deduplicates_and_exclusion_wins_without_fetching_disabled_sources(self):
        config = self.config()
        config.selection.include_symbols = ["AAA-USD", "DDD-USD"]
        config.selection.exclude_symbols = ["BBB-USD"]
        with patch("market_analysis.universe.load_listings", side_effect=AssertionError("network")):
            payload = select_universe(config, root=self.root)
        selected = {r["symbol"]: r for r in payload["selection"]}
        self.assertEqual(set(selected), {"AAA-USD", "CCC-USD", "DDD-USD"})
        self.assertEqual(set(selected["AAA-USD"]["groups"]), {"coins", "overlap", "explicit_additions"})

    def test_config_custom_market_and_bad_options(self):
        path = self.root / "config.toml"
        base = '[groups.japan_watchlist]\nenabled=true\nmarket="JP"\nasset_type="equity"\nmode="list"\nsymbols=["7203.T"]\n'
        path.write_text(base)
        self.assertEqual(load_universe_config(path).groups["japan_watchlist"].symbols, ["7203.T"])
        for invalid in (
            base.replace('mode="list"', 'mode="all_listed"'),
            base.replace('market="JP"', 'market="TYPO"'),
            base + "typo=true\n",
            "[download]\nworkers=true\n",
            "[rate_limit]\nmin_request_interval_seconds=nan\n",
        ):
            path.write_text(invalid)
            with self.assertRaises(ValueError):
                load_universe_config(path)

    def test_named_backfill_preserves_the_default_registry_and_audits_its_cache(self):
        default_registry = self.root / "data/universe/registry/latest.json"
        atomic_json(default_registry, {"records": {"AAPL": {"selected": True}}})
        atomic_json(self.root / "migration/assets.json", {"records": {
            "output/old/charts/AAPL.png": {
                "target": "charts/objects/old.png", "kind": "chart", "bytes": 1, "sha256": "old",
            },
        }})
        config = self.config()
        config.registry_name = "separate"
        result = run_ingestion(config, "backfill", root=self.root, provider_factory=FakeProvider,
                               as_of="2026-06-01T21:05:00Z", progress=None)
        self.assertTrue(json.loads(default_registry.read_text())["records"]["AAPL"]["selected"])
        registry = json.loads(config.registry_path(self.root).read_text())["records"]
        self.assertEqual(set(registry), {"AAA-USD", "BBB-USD", "CCC-USD"})
        self.assertEqual(result["asset_audit"]["errors"], [])
        self.assertGreaterEqual(result["asset_audit"]["checked_objects"], 2)

    def test_shanghai_b_share_directory_excludes_delisted_rows_and_rejects_truncation(self):
        active = {"STOCK_TYPE": "2", "LIST_DATE": "19961122", "DELIST_DATE": "-", "A_STOCK_CODE": "600054",
                  "B_STOCK_CODE": "900942", "SEC_NAME_CN": "黄山Ｂ股"}
        response = {"pageHelp": {"total": 2, "pageCount": 1, "pageNo": 1},
                    "result": [active, {**active, "B_STOCK_CODE": "900999", "DELIST_DATE": "20260303"}]}
        rows = parse_sse(json.dumps(response).encode(), "sse_main_b")
        self.assertEqual([(r["symbol"], r["currency"]) for r in rows], [("900942.SS", "USD")])
        response["pageHelp"]["total"] = 3
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            parse_sse(json.dumps(response).encode(), "sse_main_b")

    def test_mainland_etf_groups_select_active_and_money_market_funds(self):
        config = load_universe_config(CONFIG_DIR / "universe_shanghai_shenzhen_stocks_etfs.toml",
                                      groups=["sh_etfs", "sz_etfs"])
        sse = {"pageHelp": {"total": 2, "pageCount": 1, "pageNo": 1}, "result": [
            {"fundCode": "581000", "secNameFull": "大盘成长主动ETF摩根", "fundType": "00",
             "etfApType": "1", "subClass": "03", "listingDate": "20261123"},
            {"fundCode": "511990", "secNameFull": "华宝添益ETF", "fundType": "00",
             "etfApType": "0", "subClass": "05", "listingDate": "20130128"},
        ]}
        szse = listing_workbook([
            ["基金代码", "基金简称", "基金类别", "投资类别", "上市日期"],
            ["158000", "港股通金融ETF鹏华", "ETF", "股票基金", "2026-08-26"],
        ])
        fixtures = {URLS["sse_etfs"]: json.dumps(sse).encode(), URLS["szse_etfs"]: szse}
        payload = select_universe(config, root=self.root, refresh=True, fetch=fixtures.__getitem__)
        self.assertEqual({source["source"] for source in payload["sources"]}, {"sse_etfs", "szse_etfs"})
        self.assertEqual(
            [(row["symbol"], row["market"], row["asset_type"], row["groups"], row["source_records"][0]["currency"])
             for row in payload["selection"]],
            [("158000.SZ", "SZ", "etf", ["sz_etfs"], "CNY"), ("511990.SS", "SH", "etf", ["sh_etfs"], "CNY"),
             ("581000.SS", "SH", "etf", ["sh_etfs"], "CNY")],
        )
        self.assertTrue(payload["selection"][-1]["source_records"][0]["active"])
        self.assertEqual(payload, select_universe(config, root=self.root))

    def test_mainland_etf_adapters_reject_partial_and_wrong_category_directories(self):
        with self.assertRaisesRegex(ValueError, "Incomplete sse_etfs"):
            parse_sse_etfs(b'{"pageHelp":{"total":2,"pageCount":2,"pageNo":1},"result":[]}')
        with self.assertRaisesRegex(ValueError, "Unexpected fund type in szse_etfs"):
            parse_szse_etfs(listing_workbook([
                ["基金代码", "基金简称", "基金类别", "投资类别", "上市日期"],
                ["160000", "其他基金", "LOF", "股票基金", "2026-08-26"],
            ]))

    def test_us_directory_filters_and_keeps_share_class_mapping(self):
        content = b"ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|Test Issue|NASDAQ Symbol\nBRK.B|Berkshire Common Stock|N|BRK.B|N|100|N|BRK.B\nTEST|Test Common Stock|N|TEST|N|100|Y|TEST\nFUND|Fund ETF|P|FUND|Y|100|N|FUND\nWARR|Example Warrants|N|WARR|N|100|N|WARR\nFile Creation Time: today|||||||\n"
        rows = parse_us(content, "other")
        self.assertEqual(
            [(r["symbol"], r["kind"]) for r in rows],
            [("BRK-B", "equity"), ("FUND", "etf"), ("WARR", "excluded")],
        )

    def test_hk_excel_schema_classifies_subcategories_and_leading_zeros(self):
        values = [
            ["Stock Code", "Name of Securities", "Category", "Sub-Category"],
            ["00700", "TENCENT", "Equity", "Equity Securities (Main Board)"],
            ["02800", "TRACKER", "Exchange Traded Products", "Exchange Traded Funds"],
            ["12345", "WARRANT", "Derivative Warrants", ""],
            ["02996", "GOLDENPOWER RTS", "Equity", "Equity Securities (Main Board)"],
            ["02998", "GOLDENPOWER-4K", "Equity", "Equity Securities (Main Board)"],
            ["03919", "GOLDENPOWER-2K", "Equity", "Equity Securities (Main Board)"],
        ]
        rows = parse_hk(listing_workbook(values))
        self.assertEqual(
            [(r["symbol"], r["kind"]) for r in rows],
            [("0700.HK", "equity"), ("2800.HK", "etf"), ("12345.HK", "excluded"),
             ("2996.HK", "excluded"), ("2998.HK", "equity"), ("3919.HK", "equity")],
        )

    def test_us_ordinary_share_variants_and_ads_are_not_preferred(self):
        for name in ["Arm - American Depositary Shares", "Hesai - American Depositary Share",
                     "Ascentage - American Depository Shares", "Example - ADSs"]:
            self.assertEqual(classify_us(name, "N"), "adr")
        for name in ["Alphabet - Class C Capital Stock", "ASML - New York Registry Shares",
                     "Shopify - Class A Subordinate Voting Shares"]:
            self.assertEqual(classify_us(name, "N"), "equity")
        self.assertEqual(classify_us("Example Depositary Shares representing Preferred Stock", "N"), "preferred")

    def test_common_partnership_units_are_distinct_from_preferred_and_spac_units(self):
        for name in ["Energy Transfer LP Common Units", "Brookfield Infrastructure Partners LP Limited Partnership Units"]:
            self.assertEqual(classify_us(name, "N"), "equity")
        self.assertEqual(classify_us("Brookfield Preferred Limited Partnership Units", "N"), "preferred")
        self.assertEqual(classify_us("Example Acquisition Corp Units", "N"), "excluded")
        self.assertEqual(classify_us("Example Units with Common Shares and Warrants", "N"), "excluded")

    def test_unlabeled_us_listing_is_candidate_but_invalid_mapping_is_excluded(self):
        config = self.config()
        config.groups = {"us": Group(market="US", asset_type="equity", mode="all_listed")}
        rows = parse_us(b"Symbol|Security Name|ETF|Test Issue\nTSM|Taiwan Semiconductor Manufacturing Company Ltd.|N|N\nBAD$A|Example Corp.|N|N\n", "nasdaq")
        with patch("market_analysis.universe.load_listings", return_value=(rows, [])):
            payload = select_universe(config, root=self.root)
        self.assertEqual([r["symbol"] for r in payload["selection"]], ["TSM"])
        self.assertEqual(len(payload["unresolved_listings"]), 2)
        self.assertIn("requires Yahoo validation", payload["selection"][0]["classification_note"])

    def test_us_etf_conflict_requires_official_listing_and_etf_fund_name(self):
        item = Instrument("ACEM", "American Century Emerging Markets Insights ETF", "US", "USD", "stock")
        row = {"market": "US", "asset_type": "etf", "source_records": [
            {"source": "nasdaq", "kind": "etf", "symbol": "ACEM"}]}
        self.assertEqual(validate_item(row, item).asset_type, "etf")
        for invalid in [dict(row, source_records=[]), dict(row, source_records=[{"source": "other", "kind": "equity", "symbol": "ACEM"}])]:
            with self.assertRaises(ValueError):
                validate_item(invalid, item)
        with self.assertRaises(ValueError):
            validate_item(row, replace(item, name="An unrelated company"))

    def test_reviewed_fund_type_requires_yahoo_evidence_and_respects_group_toggles(self):
        config = self.config()
        config.groups = {"stocks": Group(market="US", asset_type="equity", mode="all_listed"),
                         "funds": Group(market="US", asset_type="etf", mode="all_listed")}
        source = self.root / "data/universe"
        atomic_json(source / "classification_reviews.json", {"records": {
            "BAR": {"market": "US", "asset_type": "etf", "reason": "Native Yahoo ETF identity"}}})
        identity = {"symbol": "BAR", "fetched_at": utc_timestamp().isoformat(), "yahoo": {
            "quoteType": "ETF", "currency": "USD", "exchange": "PCX",
            "exchangeTimezoneName": "America/New_York", "longName": "GraniteShares Gold Trust"}}
        path = self.root / "data/market_cache/yahoo/instrument_metadata/BAR.json"
        atomic_json(path, identity)
        rows = [{"symbol": "BAR", "market": "US", "kind": "equity", "source": "other", "name": "Gold Trust shares"}]
        with patch("market_analysis.universe.load_listings", return_value=(rows, [])):
            selected = select_universe(config, root=source)["selection"]
            self.assertEqual(selected[0]["groups"], ["funds"])
            self.assertEqual(selected[0]["asset_type"], "etf")
            self.assertEqual(selected[0]["source_records"][0]["kind"], "equity")
            config.groups["funds"].enabled = False
            self.assertEqual(select_universe(config, root=source)["selection"], [])
            config.groups["funds"].enabled = True
            identity["yahoo"]["quoteType"] = "EQUITY"
            atomic_json(path, identity)
            selected = select_universe(config, root=source)["selection"]
            self.assertEqual(selected[0]["groups"], ["stocks"])

    def test_no_stale_source_without_explicit_opt_in(self):
        config = self.config()
        with self.assertRaisesRegex(ValueError, "snapshot missing"):
            load_listings("US", self.root, config.discovery)

    def test_reviewed_closed_end_trust_routes_to_equities_with_original_flags_preserved(self):
        config = self.config()
        config.groups = {"stocks": Group(market="US", asset_type="equity", mode="all_listed"),
                         "funds": Group(market="US", asset_type="etf", mode="all_listed")}
        source = self.root / "data/universe"
        atomic_json(source / "classification_reviews.json", {"records": {
            "CEF": {"market": "US", "asset_type": "equity", "reason": "Reviewed closed-end trust"}}})
        identity = {"symbol": "CEF", "fetched_at": utc_timestamp().isoformat(), "yahoo": {
            "quoteType": "EQUITY", "currency": "USD", "exchange": "ASE",
            "exchangeTimezoneName": "America/New_York", "longName": "Sprott Physical Gold and Silver Trust"}}
        path = self.root / "data/market_cache/yahoo/instrument_metadata/CEF.json"
        atomic_json(path, identity)
        rows = [{"symbol": "CEF", "market": "US", "kind": "etf", "source": "other", "name": "Sprott trust units"}]
        with patch("market_analysis.universe.load_listings", return_value=(rows, [])):
            selected = select_universe(config, root=source)["selection"]
            self.assertEqual(selected[0]["groups"], ["stocks"])
            self.assertEqual(selected[0]["source_records"][0]["kind"], "etf")
            config.groups["stocks"].enabled = False
            self.assertEqual(select_universe(config, root=source)["selection"], [])
            identity["yahoo"]["quoteType"] = "ETF"
            atomic_json(path, identity)
            selected = select_universe(config, root=source)["selection"]
            self.assertEqual(selected[0]["groups"], ["funds"])

    def guard(self, **kwargs):
        clock = Clock()
        policy = replace(RateLimit(), request_jitter_seconds=0.0, **kwargs)
        return NetworkGuard(policy, self.root, clock=clock.now, sleep=clock.sleep), clock

    def test_concurrent_actual_sends_share_spacing_and_budget(self):
        guard, clock = self.guard(max_requests_per_run=3)
        session = guarded_session(guard)
        with patch.object(
            Session, "request", return_value=SimpleNamespace(status_code=200, headers={})
        ) as send:
            with ThreadPoolExecutor(max_workers=3) as pool:
                list(pool.map(lambda _: session.get("https://query1.finance.yahoo.com/test"), range(3)))
            with self.assertRaises(RequestBudgetExceeded):
                session.get("https://query1.finance.yahoo.com/test")
        self.assertEqual(send.call_count, 3)
        self.assertEqual(sorted(e["started_at"] for e in guard.events), [1000.0, 1002.0, 1004.0])
        self.assertEqual(guard.requests, 3)
        session.close()

    def test_redirect_and_internal_retry_calls_count_as_requests(self):
        guard, _ = self.guard()
        session = guarded_session(guard)
        responses = [
            SimpleNamespace(status_code=302, headers={"Location": "/next"}),
            SimpleNamespace(status_code=200, headers={}),
            SimpleNamespace(status_code=200, headers={}),
        ]
        with patch.object(Session, "request", side_effect=responses) as send:
            session.get("https://query1.finance.yahoo.com/first")
            session.get("https://query1.finance.yahoo.com/retry")
        self.assertEqual(guard.requests, 3)
        self.assertTrue(all(call.kwargs["allow_redirects"] is False for call in send.call_args_list))
        session.close()

    def test_429_stops_sends_and_restart_obeys_retry_after(self):
        guard, clock = self.guard()
        session = guarded_session(guard)
        with patch.object(
            Session, "request", return_value=SimpleNamespace(status_code=429, headers={"Retry-After": "3600"})
        ) as send:
            with self.assertRaises(DownloadPaused):
                session.get("https://query1.finance.yahoo.com/test")
            with self.assertRaises(DownloadPaused):
                session.get("https://query1.finance.yahoo.com/test")
        self.assertEqual(send.call_count, 1)
        self.assertEqual(guard.state()["cooldown_until"], 4600.0)
        restarted = NetworkGuard(root=self.root, clock=clock.now, sleep=clock.sleep)
        with self.assertRaises(DownloadPaused):
            restarted.reserve()
        session.close()

    def test_real_yfinance_provider_surfaces_swallowed_transport_pause(self):
        guard, _ = self.guard()
        provider = YahooProvider(ReportConfig(cache_dir=self.root / "cache"), guard=guard)
        response = SimpleNamespace(status_code=429, headers={})
        with patch.object(Session, "request", return_value=response) as send:
            with self.assertRaises(DownloadPaused):
                provider.fetch(["AAPL"], pd.Timestamp("2026-11-01"), pd.Timestamp("2026-11-08"))
        self.assertEqual(send.call_count, 1)
        self.assertEqual(guard.requests, 1)
        provider.session.close()

    def test_waiting_worker_cancels_when_another_observes_429(self):
        guard, clock = self.guard()
        entered, release = threading.Event(), threading.Event()
        def paced_sleep(seconds):
            entered.set()
            release.wait(timeout=5)
            clock.sleep(seconds)
        guard.sleep = paced_sleep
        first = guard.reserve()
        with ThreadPoolExecutor(max_workers=2) as pool:
            waiting = pool.submit(guard.reserve)
            self.assertTrue(entered.wait(timeout=2))
            observed = pool.submit(guard.observe, first, 429)
            try:
                observed.result(timeout=2)
            finally:
                release.set()
            with self.assertRaises(DownloadPaused):
                waiting.result(timeout=2)
        self.assertEqual(guard.requests, 1)
        self.assertEqual(guard.state()["rate_limit_strikes"], 1)

    def test_separate_job_cannot_acquire_active_project_lock(self):
        first, _ = self.guard()
        second = NetworkGuard(root=self.root)
        with first.job():
            with self.assertRaisesRegex(DownloadPaused, "Another project"):
                with second.job():
                    self.fail("second job acquired lock")

    def test_configured_batch_is_one_bounded_provider_fetch(self):
        FakeProvider.calls, FakeProvider.stop_on = [], None
        config = self.config()
        config.download.max_backfill_symbols_per_run = 3
        config.download.batch_size = 2
        result = run_ingestion(
            config,
            "backfill",
            root=self.root,
            provider_factory=FakeProvider,
            as_of="2026-11-08T12:00:00Z",
            progress=None,
            consolidate=False,
        )
        self.assertEqual(result["summary"], {"fresh": 3})
        self.assertEqual([len(call) for call in FakeProvider.calls], [2, 1])

    def test_weekend_update_backfills_missing_symbols_with_bounded_batch_allowance(self):
        class BudgetProvider(FakeProvider):
            def __init__(self, settings, guard):
                super().__init__(settings, guard)
                guard.sleep = lambda _: None

            def fetch(self, symbols, start, end):
                for _ in symbols:
                    started = self.guard.reserve()
                    self.guard.observe(started, 200)
                return super().fetch(symbols, start, end)

        FakeProvider.calls, FakeProvider.stop_on = [], None
        config = self.config()
        config.download.batch_size = 2
        config.rate_limit = replace(config.rate_limit, max_requests_per_run=2)
        result = run_ingestion(
            config, "update", root=self.root, provider_factory=BudgetProvider,
            as_of="2026-11-08T12:00:00Z", progress=None, consolidate=False,
            budget_per_batch=True, fill_missing_history=True,
        )
        self.assertEqual(result["summary"], {"fresh": 3})
        self.assertEqual(result["network"]["requests"], 3)
        self.assertEqual(result["pending_backfills"], [])
        self.assertEqual([len(call) for call in FakeProvider.calls], [2, 1])

    def test_successful_metadata_resets_failures_before_price_results_are_available(self):
        class AlternatingProvider(FakeProvider):
            def describe(inner, symbol):
                if symbol in {"AAA-USD", "CCC-USD", "EEE-USD"}:
                    raise ValueError("Unavailable instrument")
                return super().describe(symbol)
        config = self.config()
        config.groups = {"coins": Group(market="CRYPTO", asset_type="crypto",
            symbols=[f"{c * 3}-USD" for c in "ABCDEF"])}
        config.download.workers = 1
        config.download.batch_size = config.download.max_backfill_symbols_per_run = 6
        FakeProvider.calls, FakeProvider.stop_on = [], None
        result = run_ingestion(config, "backfill", root=self.root, provider_factory=AlternatingProvider,
            as_of="2026-11-08T12:00:00Z", progress=None, consolidate=False)
        self.assertEqual(result["attempted"], 6)
        self.assertEqual(result["stop_reason"], "complete")
        self.assertEqual(result["summary"], {"failed": 3, "fresh": 3})

    def test_three_actual_consecutive_metadata_failures_stop_the_remaining_queue(self):
        class InvalidProvider(FakeProvider):
            def describe(inner, symbol):
                raise ValueError("Unavailable instrument")
        config = self.config()
        config.groups = {"coins": Group(market="CRYPTO", asset_type="crypto",
            symbols=[f"{c * 3}-USD" for c in "ABCDEF"])}
        config.download.workers = 1
        config.download.batch_size = config.download.max_backfill_symbols_per_run = 6
        result = run_ingestion(config, "backfill", root=self.root, provider_factory=InvalidProvider,
            as_of="2026-11-08T12:00:00Z", progress=None, consolidate=False)
        self.assertEqual(result["attempted"], 3)
        self.assertEqual(result["stop_reason"], "paused")
        self.assertEqual(result["summary"], {"failed": 3})

    def test_configured_metadata_workers_actually_overlap(self):
        barrier = threading.Barrier(2)
        lock = threading.Lock()
        activity = {"active": 0, "peak": 0}
        class ParallelProvider(FakeProvider):
            def describe(inner, symbol):
                with lock:
                    activity["active"] += 1
                    activity["peak"] = max(activity["peak"], activity["active"])
                try:
                    barrier.wait(timeout=3)
                    return super().describe(symbol)
                finally:
                    with lock:
                        activity["active"] -= 1
        config = self.config()
        config.groups = {"coins": Group(market="CRYPTO", asset_type="crypto", symbols=["AAA-USD", "BBB-USD"])}
        config.download.workers = 2
        config.download.batch_size = config.download.max_backfill_symbols_per_run = 2
        FakeProvider.stop_on = None
        result = run_ingestion(config, "backfill", root=self.root, provider_factory=ParallelProvider,
            as_of="2026-11-08T12:00:00Z", progress=None, consolidate=False)
        self.assertEqual(result["summary"], {"fresh": 2})
        self.assertEqual(activity["peak"], 2)

    def test_parallel_metadata_block_does_not_schedule_the_remaining_queue(self):
        barrier = threading.Barrier(2)
        seen = []
        class BlockedProvider(FakeProvider):
            def describe(inner, symbol):
                seen.append(symbol)
                barrier.wait(timeout=3)
                inner.guard.halted = DownloadPaused("simulated shared HTTP 429")
                raise inner.guard.halted
        config = self.config()
        config.download.workers = 2
        config.download.batch_size = config.download.max_backfill_symbols_per_run = 3
        result = run_ingestion(config, "backfill", root=self.root, provider_factory=BlockedProvider,
            as_of="2026-11-08T12:00:00Z", progress=None, consolidate=False)
        self.assertEqual(result["stop_reason"], "paused")
        self.assertEqual(set(seen), {"AAA-USD", "BBB-USD"})
        self.assertEqual(result["attempted"], 2)

    def test_resume_advances_and_update_never_backfills_uncached_symbols(self):
        FakeProvider.calls, FakeProvider.stop_on = [], None
        config = self.config()
        first = run_ingestion(
            config,
            "backfill",
            root=self.root,
            provider_factory=FakeProvider,
            as_of="2026-11-08T12:00:00Z",
            progress=None,
            consolidate=False,
        )
        second = run_ingestion(
            config,
            "backfill",
            root=self.root,
            provider_factory=FakeProvider,
            as_of="2026-11-08T12:00:00Z",
            progress=None,
            consolidate=False,
        )
        self.assertEqual(first["summary"], {"fresh": 1})
        self.assertEqual(second["summary"], {"fresh": 1})
        self.assertEqual(FakeProvider.calls, [("AAA-USD",), ("BBB-USD",)])
        update = run_ingestion(
            config,
            "update",
            root=self.root,
            provider_factory=FakeProvider,
            as_of="2026-11-08T12:00:00Z",
            progress=None,
            consolidate=False,
        )
        self.assertEqual(update["attempted"], 0)
        self.assertEqual(update["pending_backfills"], ["CCC-USD"])

    def test_full_pass_crosses_symbol_caps_and_resume_skips_completed_histories(self):
        FakeProvider.calls, FakeProvider.stop_on = [], None
        config = self.config()
        options = dict(root=self.root, provider_factory=FakeProvider,
                       as_of="2026-11-08T12:00:00Z", progress=None, consolidate=False)
        result = run_full_backfill(config, **options)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["summary"], {"fresh": 3})
        self.assertEqual([b["attempted"] for b in result["batches"]], [1, 1, 1])
        self.assertEqual(FakeProvider.calls, [("AAA-USD",), ("BBB-USD",), ("CCC-USD",)])
        saved = json.loads((self.root / "data/ingestion/full_backfill.json").read_text())
        self.assertEqual(saved["status"], "complete")
        result = run_full_backfill(config, **options)
        self.assertEqual(result["attempted"], 0)
        self.assertEqual(len(FakeProvider.calls), 3)

    def test_full_pass_stops_at_http_budget_and_can_resume(self):
        FakeProvider.calls, FakeProvider.stop_on = [], "BBB-USD"
        config = self.config()
        options = dict(root=self.root, provider_factory=FakeProvider,
                       as_of="2026-11-08T12:00:00Z", progress=None, consolidate=False)
        result = run_full_backfill(config, **options)
        self.assertEqual(result["status"], "paused")
        self.assertEqual(result["batches"][-1]["stop_reason"], "request_budget")
        self.assertEqual(FakeProvider.calls, [("AAA-USD",), ("BBB-USD",)])
        FakeProvider.stop_on = None
        result = run_full_backfill(config, **options)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["summary"], {"fresh": 2})

    def test_full_pass_does_not_repeatedly_load_preexisting_completed_histories(self):
        FakeProvider.calls, FakeProvider.stop_on = [], None
        config = self.config()
        options = dict(root=self.root, provider_factory=FakeProvider,
                       as_of="2026-11-08T12:00:00Z", progress=None, consolidate=False)
        run_ingestion(config, "backfill", **options)
        loads = []
        original = CacheStore.load
        def tracking_load(cache, item):
            loads.append(item.symbol)
            return original(cache, item)
        with patch.object(CacheStore, "load", new=tracking_load):
            result = run_full_backfill(config, **options)
        self.assertEqual(result["summary"], {"fresh": 2})
        self.assertEqual(loads.count("AAA-USD"), 1)

    def test_full_pass_respects_total_limit_and_does_not_repeat_failed_symbols(self):
        class OneInvalidProvider(FakeProvider):
            def describe(self, symbol):
                if symbol == "BBB-USD":
                    raise ValueError("Invalid instrument")
                return super().describe(symbol)

        FakeProvider.calls, FakeProvider.stop_on = [], None
        config = self.config()
        config.download.failed_symbol_cooldown_hours = 0
        options = dict(root=self.root, provider_factory=OneInvalidProvider,
                       as_of="2026-11-08T12:00:00Z", progress=None, consolidate=False)
        result = run_full_backfill(config, limit=1, **options)
        self.assertEqual(result["status"], "symbol_budget")
        self.assertEqual(result["attempted"], 1)
        result = run_full_backfill(config, **options)
        self.assertEqual(result["status"], "complete_with_failures")
        self.assertEqual(result["summary"], {"failed": 1, "fresh": 1})
        self.assertEqual(result["attempted"], 2)

    def test_duplicate_full_pass_is_refused_without_overwriting_status(self):
        from filelock import FileLock
        path = self.root / "data/ingestion/full_backfill.lock"
        path.parent.mkdir(parents=True)
        with FileLock(path):
            with self.assertRaisesRegex(DownloadPaused, "Another full-universe"):
                run_full_backfill(self.config(), root=self.root, progress=None)
        self.assertFalse((path.parent / "full_backfill.json").exists())

    def test_paused_full_pass_cli_is_not_a_successful_exit(self):
        from market_analysis.cli import main
        with patch("market_analysis.backfill.run_full_backfill", return_value={
                "status": "paused", "summary": {}, "batches": []}), patch("builtins.print"):
            self.assertEqual(main(["prices", "backfill", "--until-done"]), 1)

    def test_interruption_keeps_successful_cache_and_requeues_unfinished(self):
        FakeProvider.calls, FakeProvider.stop_on = [], "BBB-USD"
        config = self.config()
        config.download.max_backfill_symbols_per_run = 3
        config.download.batch_size = 1
        result = run_ingestion(
            config,
            "backfill",
            root=self.root,
            provider_factory=FakeProvider,
            as_of="2026-11-08T12:00:00Z",
            progress=None,
            consolidate=False,
        )
        self.assertEqual(result["stop_reason"], "request_budget")
        self.assertEqual(result["summary"], {"fresh": 1})
        self.assertIn("BBB-USD", result["remaining_jobs"])
        FakeProvider.stop_on = None
        resumed = run_ingestion(
            config,
            "backfill",
            root=self.root,
            provider_factory=FakeProvider,
            as_of="2026-11-08T12:00:00Z",
            progress=None,
            consolidate=False,
        )
        self.assertEqual(resumed["summary"], {"fresh": 2})
        self.assertEqual(FakeProvider.calls.count(("AAA-USD",)), 1)

    def test_cache_recovers_when_metadata_replace_is_interrupted(self):
        item = Instrument("BTC-USD", "Bitcoin", "CRYPTO", "USD", "crypto")
        cache = CacheStore(ReportConfig(cache_dir=self.root, cache_format="csv"))
        cache.save(item, bars("2026-11-01", "2026-11-05"), {})
        original = atomic_json

        def crash(path, value):
            if Path(path).name == "BTC-USD.json":
                raise OSError("simulated crash")
            original(path, value)

        with patch("market_analysis.cache.atomic_json", side_effect=crash):
            with self.assertRaises(OSError):
                cache.save(item, bars("2026-11-01", "2026-11-06"), {})
        frame, metadata = cache.load(item)
        self.assertEqual(str(frame.index.max().date()), "2026-11-06")
        self.assertEqual(metadata["last_date"], "2026-11-06")

    def test_initial_cache_write_is_recoverable_before_first_metadata_commit(self):
        item = Instrument("BTC-USD", "Bitcoin", "CRYPTO", "USD", "crypto")
        cache = CacheStore(ReportConfig(cache_dir=self.root, cache_format="csv"))
        original = atomic_json

        def crash(path, value):
            if Path(path).name == "BTC-USD.json":
                raise OSError("simulated initial interruption")
            original(path, value)

        with patch("market_analysis.cache.atomic_json", side_effect=crash):
            with self.assertRaises(OSError):
                cache.save(item, bars("2026-11-01", "2026-11-06"), {})
        frame, _ = cache.load(item)
        self.assertEqual(len(frame), 6)

    def test_yield_negative_levels_and_missing_volume_are_not_stock_prices(self):
        item = Instrument("^TNX", "Yield", "US", "POINTS", "sovereign_yield")
        data = pd.DataFrame({"Close": [-0.1, 0.0]}, index=pd.date_range("2026-01-01", periods=2))
        frame = normalise_daily(data, item)
        self.assertTrue(frame["Volume"].isna().all())
        self.assertEqual(frame["Close"].tolist(), [-0.1, 0.0])
        fx = MarketClock(utc_timestamp("2026-11-08T12:00:00Z"), pd.Timestamp("2026-11-01"), 0)
        self.assertEqual(str(fx.latest_completed("FX").date()), "2026-11-06")

    def test_calibration_is_disabled_and_chooses_lowest_near_best(self):
        with patch("market_analysis.calibration.YahooProvider", side_effect=AssertionError("network")):
            with self.assertRaisesRegex(ValueError, "disabled"):
                calibrate(self.config(), root=self.root)
        stages = [
            {"workers": w, "valid": True, "symbols_per_minute": speed}
            for _ in range(2)
            for w, speed in [(1, 90), (2, 99), (3, 100)]
        ]
        self.assertEqual(recommend(stages, 10, 2), 1)
        self.assertIsNone(recommend(stages[:1], 10, 2))

    def test_quarantine_preserves_bad_values_and_strict_validation_stays_strict(self):
        item = Instrument("BTC-USD", "Bitcoin", "CRYPTO", "USD", "crypto")
        source = bars("2026-11-01", "2026-11-03")
        source.loc["2026-11-01", "Open"] = 0.0
        source.loc["2026-11-02", "Close"] = 13.0
        with self.assertRaises(ValueError):
            normalise_daily(source, item)
        accepted, rejected = normalise_daily(source, item, quarantine=True)
        self.assertEqual(len(accepted), 1)
        self.assertEqual(rejected.loc["2026-11-01", "Open"], 0.0)
        self.assertEqual(rejected.loc["2026-11-02", "Close"], 13.0)
        self.assertIn("inconsistent", rejected.loc["2026-11-02", "Validation errors"])
        self.assertEqual(accepted.loc["2026-11-03", "Close"], source.loc["2026-11-03", "Close"])

    def test_ingestion_quarantines_source_rows_without_corrupting_active_cache(self):
        class BadProvider(FakeProvider):
            def fetch(self, symbols, start, end):
                frames = super().fetch(symbols, start, end)
                for frame in frames.values():
                    frame.iloc[0, frame.columns.get_loc("Open")] = 0.0
                return frames

        FakeProvider.calls, FakeProvider.stop_on = [], None
        result = run_ingestion(
            self.config(),
            "backfill",
            root=self.root,
            provider_factory=BadProvider,
            as_of="2026-11-08T12:00:00Z",
            progress=None,
            consolidate=False,
        )
        self.assertEqual(result["summary"], {"fresh": 1})
        row = result["results"][0]
        self.assertEqual(row["Quarantined rows"], 1)
        quality = json.loads(Path(row["Quarantine sources"][0]).read_text())
        raw = pd.read_csv(quality["raw_source"])
        self.assertEqual(raw.iloc[0]["Open"], 0.0)
        active = pd.read_parquet(self.root / "data/market_cache/yahoo/daily/parquet/AAA-USD.parquet")
        self.assertTrue(active["Open"].gt(0).all())
        self.assertIn("historical coverage has gaps", row["Notes"])

    def test_hk_etf_conflict_requires_official_listing_and_matching_fund_identity(self):
        item = Instrument("2802.HK", "CSOP ETF Series - Covered Call ETF", "HK", "HKD", "stock")
        row = {
            "symbol": "2802.HK",
            "market": "HK",
            "asset_type": "etf",
            "source_records": [{"source": "hkex", "kind": "etf", "symbol": "2802.HK", "currency": "HKD"}],
        }
        resolved = validate_item(row, item)
        self.assertEqual(resolved.asset_type, "etf")
        self.assertIn("quoteType=EQUITY conflicts", resolved.metadata_note)
        with self.assertRaises(ValueError):
            validate_item({**row, "source_records": []}, item)
        with self.assertRaises(ValueError):
            validate_item(row, replace(item, name="An unrelated company"))

    def test_mainland_etf_conflict_requires_matching_official_fund_directory(self):
        cases = (
            ("511990.SS", "Hwabao WP Listed MMKt A", "SH", "SSE", "sse_etfs"),
            ("159919.SZ", "Harvest SZSE 300 Index Fund", "SZ", "SZSE", "szse_etfs"),
        )
        for symbol, name, market, exchange, source in cases:
            with self.subTest(market=market):
                item = Instrument(symbol, name, market, "CNY", "stock")
                official = dict(symbol=symbol, market=market, exchange=exchange, source=source,
                                kind="etf", currency="CNY")
                row = dict(symbol=symbol, market=market, asset_type="etf", source_records=[official])
                resolved = validate_item(row, item)
                self.assertEqual(resolved.asset_type, "etf")
                self.assertIn("official exchange directory", resolved.metadata_note)
                for key, wrong_value in (
                    ("source", "explicit"), ("market", "HK"), ("symbol", "000001.SZ"),
                    ("exchange", "HKEX"), ("kind", "equity"), ("currency", "USD"),
                ):
                    with self.subTest(key=key), self.assertRaises(ValueError):
                        validate_item({**row, "source_records": [{**official, key: wrong_value}]}, item)
                with self.assertRaises(ValueError):
                    validate_item(row, replace(item, currency="USD"))

    def test_quarantine_warning_survives_reload_filters_asof_and_clears_when_restored(self):
        item = Instrument("BTC-USD", "Bitcoin", "CRYPTO", "USD", "crypto")
        config = ReportConfig(
            cache_dir=self.root,
            data_mode="cache_only",
            as_of="2026-11-08T12:00:00Z",
            fetch_start="2026-11-01",
            extended_quotes=False,
        )
        store = CacheStore(config)
        metadata = {
            "quarantine_history": [
                {"dates": ["2026-11-05", "2026-11-09"], "quality_report": "retained-quality.json"}
            ]
        }
        store.save(item, bars("2026-11-01", "2026-11-07").drop(pd.Timestamp("2026-11-05")), metadata)
        report = MarketReport(config, [item], progress=None)
        record = report.update().iloc[0]
        self.assertEqual(record["Quarantined rows"], 1)
        self.assertEqual(record["Quarantined dates"], ["2026-11-05"])
        self.assertIn("Quarantined 1", record["Notes"])
        earlier = MarketReport(replace(config, as_of="2026-11-05T12:00:00Z"), [item], progress=None)
        self.assertNotIn("Quarantined", earlier.update().iloc[0]["Notes"])
        store.save(item, bars("2026-11-01", "2026-11-07"), metadata)
        restored = MarketReport(config, [item], progress=None)
        self.assertNotIn("Quarantined", restored.update().iloc[0]["Notes"])


if __name__ == "__main__":
    unittest.main()
