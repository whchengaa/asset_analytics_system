"""Regressions for point-in-time discovery and publication."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from market_analysis.cache import CacheStore
from market_analysis.calendars import utc_timestamp
from market_analysis.discovery.capitalization import cap_session
from market_analysis.discovery.divergence import divergences, opposite_direction, robust_departure
from market_analysis.discovery.events import tag_context
from market_analysis.discovery.groups import basket, cohorts, peer_context
from market_analysis.discovery.inputs import cap_band, classifications, fingerprint
from market_analysis.discovery.publication import build_plan, evidence_records, publish, reward_risk
from market_analysis.discovery.relationships import block_pearson, learned_groups, measure, pair_rows, prominent_change
from market_analysis.discovery.report import observe_plan
from market_analysis.discovery.run import load_bundle, rule_clock, scan
from market_analysis.discovery.settings import Settings, load_settings
from market_analysis.discovery.studies import adjust, design, evaluate, study
from market_analysis.instruments import Instrument
from market_analysis.metrics import MetricSeries, metric_definition
from market_analysis.utils import atomic_json

CUT = pd.Timestamp("2026-10-30T22:00:00Z")
BASE = load_settings()


class DiscoveryRulesTest(unittest.TestCase):
    def test_cap_boundaries_and_profile_availability(self):
        for band, boundary in BASE["cap_bands"].items():
            self.assertEqual(cap_band(float(boundary) or 1, BASE["cap_bands"]), band)
        for value in [None, 0, np.nan, np.inf, -1]:
            self.assertEqual(cap_band(value, BASE["cap_bands"]), "unclassified")
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(Path(tmp), BASE.rules, BASE.config_sha256)
            item = Instrument("XYZ", "Example", "US", "USD")
            profile = {"symbol": "XYZ", "available_at": "2026-11-10T22:00:00Z",
                       "raw": {"sector": "Technology", "industry": "Semiconductors", "marketCap": 1e9},
                       "source": "example provider"}
            atomic_json(settings.data / "profiles/XYZ/20261110.json", {**profile, "sha256": fingerprint(profile)})
            row, archived, _ = classifications(settings, item, CUT)
            self.assertIsNone(archived)
            self.assertEqual(row["industry"], "unknown")
            row, archived, _ = classifications(settings, item, pd.Timestamp("2026-11-11T00:00:00Z"))
            self.assertEqual(row["industry"], "Semiconductors")
            self.assertEqual(archived["raw"], profile["raw"])

    def test_cap_freshness_uses_weekend_holiday_and_preopen_sessions(self):
        weekend = rule_clock(BASE, pd.Timestamp("2026-11-16T09:33:00Z"))
        snapshot = {"market_cap": 25e9, "fetched_at": "2026-11-16T08:00:00Z",
                    "regular_market_time": "2026-11-13T21:00:01Z"}
        result = cap_session(snapshot, "US", weekend)
        self.assertEqual((result["cap_status"], result["represented_session"]), ("fresh", "2026-11-13"))
        self.assertEqual(cap_session({**snapshot, "regular_market_time": "2026-11-12T21:00:01Z"},
                                     "US", weekend)["cap_reason"], "stale_cap_session")
        self.assertEqual(cap_session({**snapshot, "regular_market_time": None}, "US", weekend)["cap_reason"],
                         "unknown_cap_session")
        preopen = rule_clock(BASE, pd.Timestamp("2026-11-27T13:00:00Z"))
        snapshot.update(fetched_at="2026-11-27T12:00:00Z", regular_market_time="2026-11-25T21:00:00Z")
        self.assertEqual(cap_session(snapshot, "US", preopen)["cap_status"], "fresh")
        early_close = rule_clock(BASE, pd.Timestamp("2026-11-27T20:00:00Z"))
        self.assertEqual(cap_session(snapshot, "US", early_close)["cap_reason"], "stale_cap_session")
        snapshot.update(fetched_at="2026-11-27T19:30:00Z", regular_market_time="2026-11-27T17:00:00Z")
        self.assertEqual(cap_session(snapshot, "US", early_close)["cap_reason"], "intraday_cap_quote")

    def test_one_session_mark_requires_corroboration_and_no_split(self):
        clock = rule_clock(BASE, pd.Timestamp("2026-11-16T09:33:00Z"))
        idx = pd.to_datetime(["2026-11-12", "2026-11-13"])
        closes = pd.Series([100., 105.], index=idx)
        snapshot = {"market_cap": 20e9, "fetched_at": "2026-11-16T08:00:00Z",
                    "regular_market_price": 100., "source_quote_session": "2026-11-12"}
        result = cap_session(snapshot, "US", clock, closes=closes, splits=pd.Series(0., index=idx))
        self.assertEqual(result["source_quote_session"], "2026-11-12")
        self.assertEqual((result["cap_status"], result["cap_mark_to_close_factor"]), ("fresh", 1.05))
        self.assertEqual(result["cap_session_provenance"], "inferred_prior_session_shares_at_latest_close")
        self.assertEqual(cap_session(snapshot, "US", clock, closes=closes,
                                     splits=pd.Series([0., 2.], index=idx))["cap_status"], "stale")
        self.assertEqual(cap_session({**snapshot, "regular_market_price": 90.}, "US", clock,
                                     closes=closes, splits=pd.Series(0., index=idx))["cap_status"], "unverified")

    def test_horizon_metrics_do_not_fill_holes_or_include_signal_volume(self):
        idx = pd.date_range("2026-01-01", periods=65)
        bars = pd.DataFrame({"Close": 100., "High": 102., "Low": 99., "Volume": 10.}, index=idx)
        bars.loc[idx[-2], "Close"] = np.nan
        bars.loc[idx[-1], ["High", "Volume"]] = [150, 50]
        m = MetricSeries(bars)
        self.assertEqual(m.latest(metric_definition("daily.volume_ratio_50")), 5)
        self.assertEqual(m.latest(metric_definition("daily.prior_high_20")), 102)
        self.assertIsNone(m.latest(metric_definition("daily.return_1")))

    def test_correlation_signs_common_factor_and_observation_coverage(self):
        rng = np.random.default_rng(42)
        idx = pd.date_range("2025-01-01", periods=330)
        market = rng.normal(size=len(idx))
        left = market * 3 + rng.normal(size=len(idx))
        right = market * 3 + rng.normal(size=len(idx))
        f = pd.DataFrame({"left": left, "right": right, "market": market}, index=idx)
        row = measure(f, 252, .8)
        self.assertGreater(row["pearson"], .8)
        self.assertLess(abs(row["market_adjusted"]), .16)
        self.assertEqual(measure(f.assign(right=-f["left"]), 126, .8)["pearson"], -1)
        self.assertEqual(measure(f.assign(right=1.), 126, .8)["reason"], "zero_variance")
        f.loc[idx[-20:], "right"] = np.nan
        self.assertEqual(measure(f, 60, .8)["paired"], 40)
        self.assertIsNone(measure(f, 60, .8)["pearson"])
        values = f[["left", "right"]].to_numpy()
        self.assertAlmostEqual(block_pearson(values, values, 250)[0, 1], f["left"].corr(f["right"]))

    def test_correlation_change_compares_nonoverlapping_windows(self):
        rng = np.random.default_rng(2)
        i = pd.date_range("2025-01-01", periods=330)
        left = pd.Series(rng.normal(size=len(i)), index=i)
        right = left.copy()
        right.iloc[-60:] *= -1
        _, change = pair_rows(BASE, left, right, pd.Series(rng.normal(size=len(i)), index=i),
                              category="stock_pair", market="US", left="A", right="B")
        self.assertTrue(change["sign_change"])
        self.assertTrue(change["survives_influential_removal"])
        self.assertLess(change["baseline"]["end"], change["recent"]["start"])
        benchmark = {"kind": "verified_cached_benchmark"}
        self.assertFalse(prominent_change(change, benchmark))
        independent = pd.Series(rng.normal(size=len(i)), index=i)
        _, stable = pair_rows(BASE, left, left * 2, independent,
                              category="group_pair", market="US", left="stable_A", right="stable_B")
        self.assertIsNone(stable)
        _, group = pair_rows(BASE, left, right, independent,
                             category="group_pair", market="US", left="group_A", right="group_B")
        self.assertTrue(prominent_change(group, benchmark))
        self.assertFalse(prominent_change(group, {"kind": "equal_weight_local_comparison"}))

    def test_membership_dedup_and_leave_one_issuer_out(self):
        members = {s: {"market": "US", "asset_type": "stock", "sector": "Technology", "industry": "Chips",
                       "cap_band": "mega", "issuer": s[0]} for s in ("A1", "A2", "B1", "C1")}
        observations = {s: {"status": "fresh", "usable_bars": 100} for s in members}
        groups = cohorts(members, observations)
        self.assertEqual(len(groups["US", "stock", "market", "", "", ""]), 3)
        panel = pd.DataFrame({"A1": [2., 4.], "A2": [10., 12.], "B1": [0., 2.], "C1": [2., 4.]})
        peers, definitions = peer_context(BASE, members, {"US": panel}, groups)
        self.assertEqual(definitions["A2"]["members"], ["B1", "C1"])
        self.assertEqual(peers["US"]["A2"].tolist(), [1., 3.])
        self.assertTrue(pd.isna(basket(panel[["A1", "B1"]].where(panel["A1"].lt(4)), .8).iloc[-1]))
        bands = BASE["pilot_analysis_bands"]
        for s, cap in zip(members, (49e9, 220e9, 50e9, 200e9)):
            members[s]["analysis_cap_band"] = cap_band(cap, bands)
        grouped = cohorts(members, observations)
        size = {k[-1]: set(v) for k, v in grouped.items() if k[2] == "sector_size"}
        self.assertEqual(size, {"10B_to_50B": {"A"}, "50B_to_200B": {"B"}, "200B_plus": {"C"}})

    def test_price_groups_require_all_pairs_and_distinct_issuers(self):
        members = {s: {"issuer": s, "sector": "Technology", "industry": "Chips"} for s in "ABC"}
        rows = [{"market": "US", "kind": "stock_pair", "left": a, "right": b, "window": window,
                 "pearson": .8, "spearman": .8, "market_adjusted": .5}
                for a, b in [("A","B"), ("B","C"), ("A","C")] for window in [60, 126]]
        self.assertEqual(learned_groups(BASE, rows[:-2], members), [])
        self.assertEqual(learned_groups(BASE, rows, members)[0]["members"], ["A", "B", "C"])
        self.assertEqual(members["A"]["industry"], "Chips")

    def test_robust_divergence_baseline_excludes_event(self):
        history = pd.Series(np.r_[np.tile([-.01, 0, .01], 20), .2])
        self.assertGreater(robust_departure(history, 60, 60, .8), 10)
        self.assertIsNone(robust_departure(history, 30, 60, .8))

    def test_divergence_separates_small_peer_moves_and_event_coverage(self):
        self.assertFalse(opposite_direction(.02, -.0003, BASE["minimum_peer_move"]))
        self.assertTrue(opposite_direction(.02, -.006, BASE["minimum_peer_move"]))
        self.assertFalse(opposite_direction(-.02, -.006, BASE["minimum_peer_move"]))
        self.assertEqual(tag_context(None, "XYZ", "US", "2026-11-13")["earnings"]["status"], "unknown")
        cal = {"earnings": {("XYZ", "2026-11-13"): [{"source": "exchange", "timing": "time-after-hours"}]},
               "sources": {d: {"rows_available": True, "url": "exchange"} for d in ("2026-11-12", "2026-11-13")},
               "events": [], "schedules": []}
        tags = tag_context(cal, "XYZ", "US", "2026-11-13", "2026-11-12")
        self.assertEqual(tags["earnings"]["status"], "calendar_listed")
        self.assertEqual(tags["options_expiry"]["status"], "unknown")
        self.assertEqual(tag_context(cal, "OTHER", "US", "2026-11-13", "2026-11-12")["earnings"]["status"],
                         "covered_no_listing")

    def test_cluster_keeps_uncached_peers_in_coverage(self):
        idx = pd.bdate_range("2026-08-03", periods=70)
        panel = pd.DataFrame({s: np.sin(np.arange(len(idx))) * .002 for s in "ABCD"}, index=idx)
        peer_returns = pd.DataFrame(0., index=idx, columns=list("ABC"))
        panel.loc[idx[-1], list("ABC")] = .06
        peer_returns.loc[idx[-1], :] = -.01
        volume = pd.DataFrame(3., index=idx, columns=list("ABCD"))
        members = {s: {"issuer": s, "sector": "Technology", "industry": "Chips", "cap_band": "unclassified"}
                   for s in [*"ABCD", "MISSING"]}
        groups = {("US", "stock", "industry", "Technology", "Chips", ""): {s: s for s in members}}
        _, clusters, _ = divergences(BASE, {"US": panel}, {"US": volume}, {"US": peer_returns},
                                     {s: {} for s in "ABC"}, members, {}, groups)
        self.assertEqual(len(clusters), 1)
        self.assertEqual(clusters[0]["outsiders"], ["D", "MISSING"])
        self.assertEqual(clusters[0]["outside_status"], "insufficient_outside_peers")

    def test_lead_lag_is_purged_and_exploratory_cannot_promote(self):
        rng = np.random.default_rng(1923)
        idx = pd.bdate_range("2016-01-01", periods=2400)
        leader = pd.Series(rng.normal(0, .01, len(idx)), idx)
        market = pd.Series(rng.normal(0, .01, len(idx)), idx)
        industry = pd.Series(rng.normal(0, .01, len(idx)), idx)
        follower = leader.shift() * .8 + market * .1 + pd.Series(rng.normal(0, .003, len(idx)), idx)
        sample = design(leader, follower, market, industry, 1, 1, .5)
        self.assertGreater(len(sample), 200)
        result = evaluate(sample, "continuation", BASE)
        self.assertGreater(result["incremental_mse"], 0)
        self.assertGreaterEqual(result["events"], 30)
        self.assertEqual(len(result["folds"]), 3)
        for fold in result["folds"]:
            self.assertLess(fold["train_last_outcome_position"], fold["test_start_position"])
        exploratory = deepcopy(result)
        adjust([exploratory], BASE, "exploratory")
        self.assertEqual(exploratory["status"], "exploratory")
        adjust([result], BASE, "as_known")
        self.assertEqual(result["status"], "supported_predictive_relationship")

    def test_evidence_after_cutoff_is_rejected(self):
        source = {"id": "release", "name": "Release", "paraphrase": "A claim.", "url": "https://example.org",
                  "published_at": "2026-11-01T00:00:00Z", "available_at": "2026-11-01T00:00:00Z",
                  "captured_at": "2026-11-01T00:00:00Z"}
        with self.assertRaisesRegex(ValueError, "frozen analysis cutoff"):
            evidence_records({"schema": 1, "run_id": "x", "sources": [source]}, {"run_id": "x", "as_of": str(CUT)},
                             {}, pd.Timestamp("2026-11-16T00:00:00Z"))

    def test_plan_stop_geometry_and_daily_order(self):
        candidate = {"id": "a", "horizon": "week", "symbol": "ABC", "market": "US", "asset_type": "stock",
                     "entry_trigger": 100., "protective_stop": 94., "structural_invalidation": 95.,
                     "max_chase": 101., "state": "confirmed", "setup": "continuation_breakout", "overhead_supply": None}
        review = {"status": "supported", "source_ids": ["filing"], "event_policy": "Exit before earnings.",
                  "earnings": {"date": "2026-12-01", "source_id": "filing"},
                  "target": {"price": 120., "source_id": "filing", "basis": "Documented valuation sensitivity"}}
        clock = rule_clock(BASE, CUT)
        refreshed = {"fresh": True, "same_basis": True, "close": 99.}
        plan = build_plan(BASE, candidate, review, {}, refreshed, clock, CUT)
        self.assertEqual(plan["status"], "ready")
        self.assertLess(reward_risk(101, 94, 120, 50), reward_risk(101, 94, 120, 0))
        f = pd.DataFrame({"Low": [93.], "High": [121.]}, index=pd.to_datetime(["2026-11-03"]))
        self.assertEqual(observe_plan(f, plan)["status"], "ambiguous_daily_order")
        plan = build_plan(BASE, candidate, {**review, "earnings": {"date": "2026-11-04", "source_id": "filing"}},
                          {}, refreshed, clock, CUT)
        self.assertEqual(plan["status"], "watchlist")


class DiscoveryWorkflowTest(unittest.TestCase):
    def test_full_us_scope_reconciles_listings_without_cap_floor(self):
        def listing(symbol, kind):
            return [{"symbol": symbol, "name": symbol, "market": "US", "kind": kind}]

        directory = {"SMALL": listing("SMALL", "equity"), "FUND": listing("FUND", "etf"),
                     "PREF": listing("PREF", "preferred"), "NEW": listing("NEW", "equity"),
                     "UNSURE": listing("UNSURE", "unresolved"),
                     "PREF$A": [{**listing("PREF$A", "preferred")[0], "unresolved_reason": "symbol_mapping"}]}
        with tempfile.TemporaryDirectory() as tmp, patch(
                "market_analysis.discovery.run.us_listings", return_value=(directory, [], [])):
            settings = Settings(Path(tmp), BASE.rules, BASE.config_sha256)
            cache = CacheStore(settings.prices)
            idx = pd.to_datetime(["2026-10-29", "2026-10-30"])
            frame = pd.DataFrame({name: [100., 101.] for name in ("Open", "High", "Low", "Close", "Adj Close", "Volume")}, index=idx)
            for symbol in ("SMALL", "FUND", "PREF", "OFFLIST"):
                cache.save(Instrument(symbol, symbol, "US", "USD"), frame, {"last_check_at": str(CUT)})
            path, _ = scan(settings, CUT, scope="us_listed", progress=None)
            observations = {r["symbol"]: r for r in json.loads((path / "observations.json").read_text())}
            self.assertEqual(set(observations), set(directory))
            self.assertEqual(observations["FUND"]["asset_type"], "etf")
            self.assertEqual(observations["SMALL"]["cap_band"], "unclassified")
            self.assertEqual(observations["PREF"]["asset_type"], "stock")
            self.assertEqual(observations["NEW"]["status"], "missing")
            self.assertEqual(observations["UNSURE"]["status"], "unresolved")
            self.assertEqual((observations["PREF$A"]["asset_type"], observations["PREF$A"]["status"]),
                             ("stock", "unresolved"))

    def test_pilot_selects_only_fresh_us_stock_caps_strictly_above_ten_billion(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(Path(tmp), BASE.rules, BASE.config_sha256)
            items = [("BIG", "US", "stock", 10_000_000_001, "2026-10-30T10:00:00Z"),
                     ("AT", "US", "stock", 10_000_000_000, "2026-10-30T10:00:00Z"),
                     ("OLD", "US", "stock", 15_000_000_000, "2026-10-20T10:00:00Z"),
                     ("FUND", "US", "etf", 20_000_000_000, "2026-10-30T10:00:00Z"),
                     ("FRX.PA", "FR", "stock", 31_000_000_000, "2026-10-30T10:00:00Z"),
                     ("^GSPC", "US", "index", None, "2026-10-30T10:00:00Z")]
            cache = CacheStore(settings.prices)
            idx = pd.to_datetime(["2026-10-29", "2026-10-30"])
            frame = pd.DataFrame({name: [100.0, 101.0] for name in ("Open", "High", "Low", "Close", "Adj Close", "Volume")},
                                 index=idx)
            for symbol, market, kind, cap, stamp in items:
                cache.save(Instrument(symbol, symbol, market, "USD", kind), frame, {"last_check_at": str(CUT)})
                quote = "2026-10-30T20:00:01Z" if symbol != "OLD" else "2026-10-19T20:00:01Z"
                if symbol != "OLD":
                    stamp = "2026-10-30T21:00:01Z"
                atomic_json(settings.prices.cache_dir / "yahoo/valuations" / f"{symbol}.json",
                            {"symbol": symbol, "market_cap": cap, "market_cap_currency": "USD", "fetched_at": stamp,
                             "regular_market_time": quote})
            path, _ = scan(settings, CUT, scope="us_large_cap", progress=None)
            self.assertEqual({row["symbol"] for row in json.loads((path / "membership.json").read_text())}, {"BIG", "^GSPC"})

    def test_offline_run_study_and_publication(self):
        with tempfile.TemporaryDirectory() as tmp, patch(
            "market_analysis.discovery.inputs.YahooProvider", side_effect=AssertionError("Offline workflow contacted provider")
        ):
            settings = Settings(Path(tmp), BASE.rules, BASE.config_sha256)
            clock = rule_clock(settings, CUT)
            dates = clock.schedule("US").loc[:clock.latest_completed("US")].index[-380:]
            cache = CacheStore(settings.prices)
            for i, symbol in enumerate(["AAA", "BBB", "CCC", "DDD", "EEE", "FFF"]):
                c = 100 + np.arange(len(dates)) * .12 + np.sin(np.arange(len(dates)) / (5 + i)) * 2
                c[-1] += 5
                frame = pd.DataFrame({"Open": c - .2, "High": c + 1, "Low": c - 1, "Close": c,
                                      "Adj Close": c, "Volume": 10000.}, index=dates)
                cache.save(Instrument(symbol, symbol, "US", "USD"), frame,
                           {"last_check_at": "2026-10-30T20:30:00Z"})
            run, coverage = scan(settings, CUT, progress=None)
            self.assertEqual(coverage, {"fresh": 6})
            self.assertEqual(scan(settings, CUT, progress=None)[0], run)
            path, manifest = load_bundle(run)
            self.assertIn("candidates.json", manifest["files"])
            self.assertEqual(len(json.loads((path / "observations.json").read_text())), 6)
            evidence = settings.root / "evidence.json"
            now = utc_timestamp()
            candidate = json.loads((path / "research_queue.json").read_text())[0]
            source = {"id": "test_release", "url": "https://example.org/results", "name": "Results",
                      "published_at": "2026-10-29T21:00:00Z", "available_at": "2026-10-29T21:00:00Z",
                      "captured_at": now.isoformat(), "paraphrase": "Quarterly results were reviewed."}
            review = {"candidate_id": candidate["id"], "status": "mixed", "source_ids": [source["id"]],
                      "reviewer": "Analyst", "reviewed_at": now.isoformat(), "explanation": "company_specific",
                      "assessment": "A dated report exists. Price continuity remains uncertain.", "contradictions": ["Stale market"]}
            atomic_json(evidence, {"schema": 1, "run_id": manifest["run_id"], "sources": [source], "reviews": [review]})
            publication = publish(settings, run, evidence, now=now)
            self.assertFalse((path / "studies").exists())
            self.assertEqual(load_bundle(publication)[1]["source_backed"], 1)
            self.assertEqual(load_bundle(publication)[1]["ready"], 0)
            self.assertTrue(all((publication / "chart_inputs" / f"{h}.json").is_file()
                                for h in ("week", "month", "six_months", "year")))
            study_dir = study(settings, path, "exploratory")
            self.assertTrue((study_dir / "index.html").is_file())


if __name__ == "__main__":
    unittest.main()
