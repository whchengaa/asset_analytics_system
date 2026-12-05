"""Regression tests for dated data, replay, and an interrupted Yahoo batch."""
from pathlib import Path
from datetime import timedelta
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

import pandas as pd

from market_analysis.assets import consolidate_assets
from market_analysis.calendars import utc_timestamp
from market_analysis.fundamentals.jobs import load_settings, status, update
from market_analysis.fundamentals.research import revisions
from market_analysis.fundamentals.store import Store
from market_analysis.fundamentals.yahoo import fact, fetch_parts
from market_analysis.network import DownloadPaused, YahooRedirectLimitExceeded
from market_analysis.paths import CONFIG_DIR


LISTING = {"id": "US:NASDAQ:AAPL", "symbol": "AAPL", "market": "US"}


def observed(dataset, part, stamp, rows):
    return dict(dataset=dataset, part=part, observed_at=stamp, status="success", rows=rows, evidence=rows)


class FundamentalHistory(unittest.TestCase):
    def test_membership_orders_by_available_time_then_commit(self):
        with TemporaryDirectory() as folder:
            store = Store(folder)
            commits = []
            for key, day in (("z-old", "01"), ("a-tie", "02"), ("b-tie", "02"), ("x-future", "04")):
                commits.append(store.publish("run", [], membership={"available_at": f"2026-01-{day}T00:00:00Z",
                             "scope": "universe", "rows": [key]}, batch_id=key))
            for pinned in (commits, reversed(commits), None):
                self.assertEqual(store.membership("2026-01-03T00:00:00Z", pinned=pinned, scope="universe")["rows"],
                                 ["b-tie"])
            self.assertIsNone(store.membership("2025-12-01T00:00:00Z", pinned=commits))
            with self.assertRaises(FileNotFoundError):
                store.membership("2026-01-03T00:00:00Z", pinned=["absent"])

    def test_redirect_loop_fails_only_that_endpoint(self):
        ticker = Mock()
        ticker.get_earnings_history.return_value = pd.DataFrame(
            {"epsActual": [1.0]}, index=[pd.Timestamp("2026-09-30")]
        )
        ticker.get_earnings_dates.side_effect = YahooRedirectLimitExceeded("Yahoo redirect limit exceeded")
        parts, pause = fetch_parts(ticker, LISTING, ["earnings"], {}, {}, lambda: None)
        self.assertIsNone(pause)
        self.assertEqual([(r["part"], r["status"]) for r in parts],
                         [("fiscal", "success"), ("calendar", "failed")])
        self.assertEqual(parts[-1]["reason"], "YahooRedirectLimitExceeded")
        ticker.get_earnings_dates.side_effect = DownloadPaused("Yahoo HTTP 429")
        _, pause = fetch_parts(ticker, LISTING, ["earnings"], {}, {}, lambda: None)
        self.assertEqual(pause, "Yahoo HTTP 429")

    def test_signed_revisions_exclude_future_and_keep_pinned_version(self):
        def eps(number, period="2027-12-31"):
            return fact("avg", number, period=period, horizon="+1y", currency="USD", methodology="gaap")

        with TemporaryDirectory() as folder:
            store = Store(Path(folder))
            stamps = ["2026-10-01T09:00:00Z", "2026-11-01T09:00:00Z", "2026-11-02T09:00:00Z"]
            pins = [store.publish("test", [(LISTING, observed("estimates", "eps", stamp, [eps(value)]))])
                    for stamp, value in zip(stamps, [-2, -1, -2])]
            roll = store.publish("test", [(LISTING, observed("estimates", "eps", "2026-11-01T13:00:00Z",
                                                            [eps(30, "2028-12-31")]))])
            cutoff = utc_timestamp("2026-11-01T12:00:00Z")
            good = revisions(store.facts({"estimates"}, cutoff=cutoff, pinned=[*pins, roll]), cutoff)
            self.assertEqual(good.iloc[0].eps_revision, 1)
            self.assertEqual(good.iloc[0].period, "2027-12-31")
            after_rollover = cutoff + timedelta(hours=2)
            self.assertTrue(revisions(store.facts({"estimates"}, cutoff=after_rollover, pinned=[*pins, roll]),
                                      after_rollover).empty)
            latest = store.latest({"estimates"}, pinned=pins[:2])
            self.assertEqual(latest.iloc[0].number, -1)
            self.assertTrue(store.latest({"estimates"}, cutoff="2026-09-30T00:00:00Z").empty)
            self.assertEqual(store.audit()["rows"], 4)

    def test_claimed_early_availability_cannot_predate_the_capture(self):
        with TemporaryDirectory() as folder:
            store = Store(folder)
            late = observed("valuations", "snapshot", "2026-02-01T12:00:00Z", [fact("Forward P/E", 10)])
            late["available_at"] = "2026-01-01T00:00:00Z"
            pin = store.publish("run", [(LISTING, late)])
            self.assertTrue(store.latest({"valuations"}, cutoff="2026-01-15T12:00:00Z", pinned=[pin]).empty)
            row = store.latest({"valuations"}, cutoff="2026-02-01T12:00:00Z", pinned=[pin]).iloc[0]
            self.assertEqual(row.available_at, row.observed_at)

    def test_whole_holdings_snapshot_and_uncommitted_visibility(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            store = Store(root / "data/market_cache")
            first = observed("funds", "top_holdings", "2026-10-01T09:00:00Z", [
                fact("weight", 0.4, entity="A"), fact("weight", 0.15, entity="B"),
            ])
            last = observed("funds", "top_holdings", "2026-11-01T09:00:00Z", [fact("weight", 0.2, entity="A")])
            store.publish("test", [(LISTING, first)])
            batch = store.publish("test", [(LISTING, last)])
            self.assertEqual(store.publish("test", [(LISTING, last)], batch_id=batch), batch)
            self.assertEqual(list(store.latest({"funds"}).entity), ["A"])
            orphan = next((store.root / "batches/funds").rglob("*.parquet")).with_name("uncommitted.parquet")
            orphan.write_bytes(b"uncommitted")
            assets = consolidate_assets(root)
            self.assertEqual(assets["kinds"], {"fundamentals": 6})
            self.assertFalse(orphan.is_symlink())
            self.assertEqual(store.audit()["rows"], 3)

    def test_manifest_and_objects_can_restore_cutoff(self):
        with TemporaryDirectory() as folder, TemporaryDirectory() as backup:
            original = Store(Path(folder))
            capture = observed("statements", "income.quarterly", "2026-11-01T09:00:00Z", [
                fact("NetIncome", -4, period="2026-09-30", horizon="quarterly", currency="USD"),
            ])
            commit = original.publish("restore", [(LISTING, capture)])
            restored = Store(Path(backup))
            for source in original.audit([commit])["files"]:
                dest = restored.root / source.relative_to(original.root)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, dest)
            self.assertEqual(restored.audit([commit])["errors"], [])
            self.assertEqual(restored.latest({"statements"}, pinned=[commit]).iloc[0].number, -4)

    def test_pause_keeps_success_and_resumes_frozen_queue(self):
        class Provider:
            count = 0

            def __init__(self, config, guard):
                pass

            def fundamentals(self, listing, datasets, settings, last_success):
                Provider.count += 1
                part = observed("valuations", "quarterly", "2026-11-01T09:00:00Z",
                                [fact("Forward P/E", 20, horizon="current")])
                if Provider.count == 1:
                    return [part], "paused"
                forecast = observed("estimates", "eps", "2026-11-01T09:02:00Z",
                                    [fact("avg", 20, horizon="+1y")])
                return [forecast], None

        with TemporaryDirectory() as folder:
            root = Path(folder)
            settings = load_settings(CONFIG_DIR / "fundamentals.toml")
            result = update([{"listing": LISTING, "datasets": ["valuations", "estimates"], "last_success": {}}],
                            settings, root=root, provider_factory=Provider, progress=None)
            self.assertEqual(result["status"], "paused")
            self.assertEqual(result["asset_audit"]["rows"], 1)
            result = update(None, None, root=root, run_id=result["run_id"], provider_factory=Provider, progress=None)
            self.assertEqual(result["status"], "complete")
            self.assertEqual(result["asset_audit"]["rows"], 2)
            self.assertEqual(status(root, detailed=True)["pending"], [])
            self.assertEqual(status(root, detailed=True)["unresolved"], [])


if __name__ == "__main__":
    unittest.main()
