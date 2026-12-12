"""Regression tests for archived evidence, ordered rules and dated selections."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import json

import numpy as np
import pandas as pd

from market_analysis.backtesting.cli import differences
from market_analysis.backtesting.history import qualification, screens
from market_analysis.backtesting.native_replay import RULE_ORDER, encode_trial
from market_analysis.backtesting.ranking import ranked_candidates
from market_analysis.publications import publish_file, verify_publications
from market_analysis.screen_history import verified_us_history
from market_analysis.trader_screen import TraderSettings, formation_order


class BacktestDeliveryTests(TestCase):
    def test_publish_and_reindex_preserve_the_revision_and_evidence_links(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = root / "output/runs/backtests/frozen"
            run.mkdir(parents=True)
            (run / "window-results.csv").write_text("window,return\n1,0.15\n")
            source = root / "report.csv"
            source.write_text("return\n0.15\n")
            options = dict(family="backtests", edition="2026-12-10", title="sample", run_id="frozen", root=root)
            original = publish_file(source, **options)
            source.write_text("return\n0.20\n")
            corrected = publish_file(source, **options, revision=2)
            catalog = root / "output/reports/backtests/README.md"
            text = catalog.read_text()
            current, history = text.split("## Revision history")
            self.assertIn(corrected.name, current)
            self.assertIn(original.name, history)
            self.assertIn("[Windows](../../runs/backtests/frozen/window-results.csv)", current)
            catalog.write_text("stale")
            self.assertTrue(verify_publications(root)["errors"])
            self.assertEqual(verify_publications(root, rebuild=True)["errors"], [])
            self.assertEqual(catalog.read_text(), text)

    def test_selection_keeps_original_priority_and_clears_completed_empty_snapshots(self):
        from market_analysis.paths import PROJECT_DIR

        days = pd.date_range("2024-10-07", periods=3)
        schedule = pd.DataFrame({"available": days.tz_localize("UTC") + pd.Timedelta(hours=21)}, index=days)
        dataset = SimpleNamespace(now=schedule.available.iloc[-1], symbols=["A", "Z"],
                                  frames={s: SimpleNamespace(schedule=schedule) for s in ("A", "Z")})
        with TemporaryDirectory(dir=PROJECT_DIR) as tmp:
            archive = Path(tmp) / "selection.csv"
            archive.write_text("available_at,symbol,priority\n2024-10-07T20:00:00Z,Z,0\n"
                               "2024-10-07T20:00:00Z,A,1\n2024-10-08T20:00:00Z,,\n")
            settings = SimpleNamespace(raw={"screen_archive": str(archive), "screen_lag": 0,
                                            "screen_valid_sessions": 3}, screen=None, end=days[-1])
            actual, log = screens(dataset, settings)
        self.assertEqual([actual[s, days[0]] for s in ("Z", "A")], [0, 1])
        self.assertTrue(all(actual[s, day] is None for s in ("A", "Z") for day in days[1:]))
        self.assertEqual(log[-1]["screen_at"].date(), days[1].date())
        rank, _ = qualification(dataset, settings, actual, "A")
        self.assertEqual(rank.notna().tolist(), [True, False, False])

    def test_nonfinite_scores_cannot_occupy_top_slots_and_ties_are_stable(self):
        scores = np.array([[np.nan, 4, 4, float("inf"), 3], [-np.inf, 1, np.nan, np.nan, np.nan]])
        np.testing.assert_array_equal(ranked_candidates(scores, 3), [[1, 2, 4], [1, -1, -1]])

    def test_native_request_uses_named_field_order_after_json_round_trip(self):
        side = dict(zip(RULE_ORDER, range(len(RULE_ORDER)), strict=True))
        state = {"stock_rules": {"long": side, "short": side, "short_slots": 1, "long_slots": 9,
                                 "cooldown": 0, "borrow": 0.03}, "exit_disallowed": False}
        reordered = json.loads(json.dumps(state, sort_keys=True))
        row = SimpleNamespace(window_id=1, mark_index=0, end_index=3)
        paths = {"candidate_path": "candidates", "permission_path": "permissions"}
        self.assertEqual(encode_trial(row, state, paths, "following_session_open"),
                         encode_trial(row, reordered, paths, "following_session_open"))

    def test_compare_finds_an_event_threshold_change(self):
        before = {"event": {"cross_below": {"value": 18}}}
        after = {"event": {"cross_below": {"value": 20}}}
        self.assertEqual(list(differences(before, after)),
                         [{"path": "event.cross_below.value", "before": 18, "after": 20}])

    def test_trader_uses_passing_formation_before_failed_breakout(self):
        hits = [{"result": "failed", "stage": "confirmed_breakout"}, {"result": "passed", "stage": "setup"}]
        self.assertEqual(max(hits, key=formation_order)["stage"], "setup")
        with self.assertRaisesRegex(ValueError, "Unsupported trader settings"):
            TraderSettings.from_config({"method": "brandt", "min_eps_rank": 99})

    def test_trader_rejects_price_revision_observed_after_cutoff(self):
        listing = {"symbol": "TEST", "asset_type": "stock"}
        item = SimpleNamespace(symbol="TEST", market="US", currency="USD", asset_type="stock", metadata_error=None)
        store = SimpleNamespace(load=lambda _: (None, {"observed_at": "2026-12-04T00:00:00Z", "sha256": "digest"}))
        with patch("market_analysis.screen_history.cached_instrument", return_value=item):
            evidence, history = verified_us_history(listing, store, pd.DatetimeIndex([]), {},
                                                    revision_cutoff=pd.Timestamp("2026-11-27T19:30:00Z"))
        self.assertIsNone(history)
        self.assertEqual(evidence["reason"], "price_revision_after_cutoff")
