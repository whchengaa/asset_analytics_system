from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from dataclasses import replace
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pandas as pd

from market_analysis.assets import sha256
from market_analysis.cache import CacheStore
from market_analysis.calendars import MarketClock
from market_analysis.config import ReportConfig
from market_analysis.instruments import Instrument
from market_analysis.level_chart_report import _load_matches
from market_analysis.level_screen import load_level_watchlist, run_level_screen
from market_analysis.levels import LevelSettings, ZoneSettings, scan_levels
from market_analysis.paths import CONFIG_DIR
from market_analysis.screen_rules import load_screen
from market_analysis.zones import scan_zones


def swing_bars(dates):
    close = [112.0] * len(dates)
    close[15:20] = [102, 109, 110, 111, 103]
    bars = pd.DataFrame({"Close": close}, index=dates)
    bars["Open"] = bars.Close
    bars["High"] = bars.Close + 1
    bars["Low"] = bars.Close - 1
    bars.iloc[15, bars.columns.get_loc("Low")] = 100
    return bars


def zone_bars(touches=((20, 100), (35, 102), (50, 104))):
    bars = pd.DataFrame({"Close": 112., "High": 113., "Low": 111.},
                        index=pd.bdate_range("2026-07-01", periods=64))
    for index, price in touches:
        bars.iloc[index] = [price + 1, price + 2, price]
    bars.iloc[-1] = [105, 106, 104.5]
    return bars


class LevelTests(unittest.TestCase):
    def setUp(self):
        self.bars = swing_bars(pd.bdate_range("2026-09-01", periods=22))
        self.settings = LevelSettings(sma_windows=())

    def pivot(self, bars, settings=None, position=15, kind="swing_low"):
        date = self.bars.index[position].date().isoformat()
        levels, _, _ = scan_levels(bars, settings or self.settings)
        return next((level for level in levels if level.kind == kind and level.swing_date == date), None)

    def test_confirmed_move_uses_completed_bars_and_inclusive_proximity(self):
        self.assertIsNone(self.pivot(self.bars.iloc[:18]))
        pivot = self.pivot(self.bars.iloc[:20])
        self.assertEqual((pivot.price, pivot.move_fraction), (100, 0.09))
        self.assertEqual(pivot.move_date, self.bars.index[16].date().isoformat())
        self.assertEqual(pivot.confirmed_date, self.bars.index[18].date().isoformat())
        self.assertAlmostEqual(pivot.distance_fraction, 0.03)
        self.assertTrue(pivot.matches)
        self.assertIsNone(self.pivot(self.bars, replace(self.settings, min_move_atr=10)))

    def test_retest_after_two_closing_breaks_stays_inactive(self):
        bars = self.bars.copy()
        bars.iloc[19:21] = [97, 97, 98, 96]
        bars.iloc[21] = [102, 102, 103, 101]
        self.assertEqual(self.pivot(bars.iloc[:20]).status, "intact")
        level = self.pivot(bars)
        self.assertEqual(level.break_date, bars.index[20].date().isoformat())
        self.assertEqual(level.status, "broken")
        self.assertFalse(level.matches)

    def test_highs_use_the_same_rules_in_reverse(self):
        highs = 200 - self.bars.rename(columns={"High": "Low", "Low": "High"})
        level = self.pivot(highs.iloc[:20], kind="swing_high")
        self.assertEqual((level.price, level.move_close), (100, 91))
        self.assertTrue(level.matches)
        self.assertFalse(self.pivot(highs.iloc[:20], replace(self.settings, mode="support"),
                                    kind="swing_high").matches)

    def test_repeated_low_and_later_undercut_before_confirmation(self):
        bars = self.bars.copy()
        bars.iloc[14, bars.columns.get_loc("Low")] = 100
        self.assertIsNone(self.pivot(bars, position=14))
        self.assertIsNotNone(self.pivot(bars))
        bars.iloc[16:19] = [105, 105, 106, 104]
        bars.iloc[19] = [111, 111, 112, 99]
        self.assertIsNone(self.pivot(bars))
        bars.iloc[19, bars.columns.get_loc("Low")] = 102
        self.assertIsNotNone(self.pivot(bars, replace(self.settings, confirmation_sessions=4)))
        self.assertIsNone(self.pivot(bars, replace(self.settings, confirmation_sessions=3)))

    def test_zone_waits_for_retests_and_ranks_the_near_edge(self):
        bars = zone_bars()
        settings = replace(self.settings, zone=ZoneSettings(), proximity_fraction=.1)
        self.assertFalse(scan_zones(bars.iloc[:38], settings)[0])
        old = next(zone for zone in scan_zones(bars.iloc[:50], settings)[0] if zone.side == "support")
        self.assertEqual((old.lower, old.upper, old.touch_count), (100, 102, 2))
        zone = next(zone for zone in scan_zones(bars, settings)[0] if zone.side == "support" and zone.matches)
        self.assertEqual((zone.lower, zone.upper, zone.touch_count), (100, 104, 3))
        self.assertAlmostEqual(zone.distance_fraction, 1 / 104)
        self.assertGreater(zone.updated_date, zone.confirmed_date)

        highs = 204 - bars.rename(columns={"High": "Low", "Low": "High"})
        resistance = next(zone for zone in scan_zones(highs, settings)[0]
                          if zone.side == "resistance" and zone.matches)
        self.assertEqual((resistance.lower, resistance.upper, resistance.touch_count), (100, 104, 3))
        self.assertAlmostEqual(resistance.distance_fraction, 1 / 100)
        bars.iloc[-1] = [103, 105, 102]
        inside = next(zone for zone in scan_zones(bars, settings)[0] if zone.side == "support" and zone.matches)
        self.assertEqual((inside.price_relation, inside.distance_fraction), ("inside", 0))

    def test_zone_disallows_chained_width_and_one_visit(self):
        settings = replace(self.settings, zone=ZoneSettings(), proximity_fraction=.1)
        zones = scan_zones(zone_bars(((20, 100), (35, 104), (50, 108))), settings)[0]
        supports = [zone for zone in zones if zone.side == "support"]
        self.assertTrue(supports)
        self.assertTrue(all(zone.touch_count == 2 and zone.width_fraction <= .05 for zone in supports))
        close_touches = zone_bars(((20, 100), (23, 101)))
        short_swings = replace(settings, swing_before=1, swing_after=1)
        self.assertFalse(any(zone.side == "support" for zone in scan_zones(close_touches, short_swings)[0]))

    def test_zone_break_uses_confirmed_bounds_and_cannot_be_reused(self):
        bars = zone_bars()
        bars.iloc[59:61] = [96, 97, 95]
        settings = replace(self.settings, zone=ZoneSettings(), proximity_fraction=.1)
        zones = scan_zones(bars, settings)[0]
        supports = [zone for zone in zones if zone.side == "support"]
        self.assertTrue(supports)
        self.assertTrue(all(not z.matches and z.break_date == bars.index[60].date().isoformat() for z in supports))

    def test_level_screen_saves_full_selection_and_respects_source_revision(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = ReportConfig(cache_dir=root / "cache", cache_format="csv", data_mode="cache_only",
                                  as_of="2026-10-15T22:00:00Z")
            clock = MarketClock(config.as_of, "2025-01-01")
            dates = clock.sessions("US", "2026-08-01", "2026-10-15")[-20:]
            bars = swing_bars(dates)
            bars["Adj Close"] = bars.Close
            bars["Volume"] = 1000
            bars["Stock Splits"] = 0.0
            bars.loc[dates[:12], ["Open", "High", "Low", "Close"]] *= 2
            bars.at[dates[12], "Stock Splits"] = 2
            store = CacheStore(config)
            item = Instrument("TEST", "Test", "US", "USD")
            store.save(item, bars, {})
            tickers = root / "tickers.csv"
            tickers.write_text("symbol,enabled\ntest,true\nTEST,true\n0700.HK,true\nBAD/NAME,true\nOFF,false\n")
            screen = load_screen(CONFIG_DIR / "screens/near_support_resistance.toml")

            def run(rows, cfg=config, **kwargs):
                with patch("market_analysis.level_screen.PROJECT_DIR", root), redirect_stdout(io.StringIO()) as out:
                    run_level_screen(screen, rows, cfg, workers=1, **kwargs)
                return json.loads(out.getvalue())

            summary = run(load_level_watchlist(tickers))
            self.assertEqual(summary["returned"], 1)
            folder = Path(summary["output"])
            results = pd.read_csv(folder / "results.csv", dtype={"symbol": str}).set_index("symbol")
            self.assertEqual(list(results.index), ["TEST", "0700.HK", "BAD/NAME"])
            self.assertEqual(results.at["BAD/NAME", "reason"], "invalid_symbol")
            self.assertEqual(results.at["0700.HK", "reason"], "no_cached_prices")
            one = run([{"symbol": "TEST"}], symbol="TEST")["result"]
            self.assertEqual(one["nearest_swing_date"], results.at["TEST", "nearest_swing_date"])
            self.assertEqual(one["nearest_price"], 100)
            self.assertEqual(one["missing_smas"], "sma_50,sma_150,sma_200")
            manifest = json.loads((folder / "run.json").read_text())
            self.assertEqual(manifest["output_sha256"]["levels.csv"], sha256(folder / "levels.csv"))
            _, loaded = _load_matches(folder, manifest)
            self.assertEqual([(level["side"], level["price"]) for level in loaded["TEST"]], [("support", 100)])
            old = replace(config, as_of=f"{dates[17].date()}T22:00:00Z")
            explained = run([{"symbol": "TEST"}], old, symbol="TEST")
            self.assertFalse(any(level["kind"] == "swing_low" for level in explained["levels"]))
            stale = replace(config, as_of="2026-10-16T22:00:00Z")
            self.assertEqual(run([{"symbol": "TEST"}], stale, symbol="TEST")["result"]["reason"], "stale_prices")
            self.assertEqual(run([{"symbol": "TEST"}], stale, symbol="TEST", allow_stale=True)
                             ["result"]["result"], "passed")
            removed = bars.drop(bars.index[16])
            store.save(item, removed, {})
            gap = run([{"symbol": "TEST"}], symbol="TEST")["result"]
            self.assertEqual(gap["history_gaps"], 1)
            self.assertEqual(gap["result"], "unresolved")
            self.assertNotEqual(gap["source_sha256"], one["source_sha256"])

    def test_parallel_korean_session_calendars_agree(self):
        def latest(year):
            return MarketClock("2026-11-15T14:23:00Z", f"{year}-01-01").latest_completed("KR")

        with ThreadPoolExecutor(max_workers=2) as pool:
            dates = list(pool.map(latest, [2000, 2001, 2002, 2003]))
        self.assertEqual(dates, [pd.Timestamp("2026-11-13")] * 4)


if __name__ == "__main__":
    unittest.main()
