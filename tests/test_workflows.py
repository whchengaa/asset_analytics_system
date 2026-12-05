"""Offline integration checks for consolidation, CSV workflows and notebook conversion."""
from dataclasses import replace
from importlib import import_module
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from market_analysis import CacheStore, Instrument, MarketReport, ReportConfig, normalise_daily
from market_analysis.assets import audit_assets, consolidate_assets
from market_analysis.cli import build_parser
from market_analysis.paths import PROJECT_DIR
from market_analysis.reports.charts import build_report_charts, render_saved_frame
from market_analysis.reports.prices import build_price_context
from market_analysis.reports.registry import list_recipes
from market_analysis.storage import atomic_csv
from market_analysis.utils import atomic_json
from market_analysis.volume import daily_history, get_field, rank_latest
from market_analysis.workflows import create_report, load_config


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        parent = PROJECT_DIR / "output/.tests"
        parent.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=parent)
        self.root = Path(self.temp.name)
        dates = pd.bdate_range("2025-01-01", "2026-11-05")
        values = np.linspace(70, 120, len(dates))
        self.raw = pd.DataFrame(
            dict(
                Open=values - 1,
                High=values + 2,
                Low=values - 2,
                Close=values,
                Volume=1000.0,
                **{"Adj Close": values},
            ),
            index=dates,
        ).rename_axis("Date")
        self.item = Instrument("TEST", "Test security", "US", "USD", category="Research")
        self.csv = self.root / "watchlist.csv"
        pd.DataFrame([dict(symbol="TEST", category="Research", enabled=True)]).to_csv(self.csv, index=False)

    def tearDown(self):
        self.temp.cleanup()

    def test_consolidation_preserves_distinct_snapshots_and_atomic_rewrites(self):
        (self.root / "data").mkdir()
        folder = self.root / "output"
        folder.mkdir()
        self.raw.to_csv(folder / "one.csv")
        self.raw.to_csv(folder / "copy.csv")
        different = self.raw.copy()
        different["Close"] += 0.5
        different.to_csv(folder / "different.csv")
        result = consolidate_assets(self.root)
        self.assertEqual(result["unique_objects"], 2)
        self.assertEqual(result["duplicate_aliases"], 1)
        self.assertEqual((folder / "one.csv").resolve(), (folder / "copy.csv").resolve())
        original = (folder / "copy.csv").read_bytes()
        atomic_csv(different, folder / "one.csv")
        self.assertEqual((folder / "copy.csv").read_bytes(), original)
        consolidate_assets(self.root)
        self.assertEqual(audit_assets(self.root)["errors"], [])

    def test_mutable_qa_previews_are_not_turned_into_shared_objects(self):
        preview = self.root / "output/runs/weekly/2026-11-08/qa_final/page-01.png"
        preview.parent.mkdir(parents=True)
        preview.write_bytes(b"preview revision one")
        chart = self.root / "charts/published.png"
        chart.parent.mkdir(parents=True)
        chart.write_bytes(b"published chart")
        consolidate_assets(self.root)
        self.assertFalse(preview.is_symlink())
        self.assertTrue(chart.is_symlink())
        preview.write_bytes(b"preview revision two")
        self.assertEqual(audit_assets(self.root)["errors"], [])

    def test_existing_qa_aliases_are_detached_without_modifying_the_object(self):
        import hashlib
        preview = self.root / "output/runs/weekly/2026-11-08/qa_final/page-01.png"
        data = b"old QA pixels"
        digest = hashlib.sha256(data).hexdigest()
        target = self.root / "charts/objects" / digest[:2] / (digest + ".png")
        target.parent.mkdir(parents=True)
        target.write_bytes(data)
        preview.parent.mkdir(parents=True)
        preview.symlink_to(target)
        atomic_json(self.root / "migration/assets.json", {"schema_version": 1, "records": {
            str(preview.relative_to(self.root)): {"kind": "chart", "target": str(target.relative_to(self.root)),
                "sha256": digest, "bytes": len(data)}}})
        result = consolidate_assets(self.root)
        self.assertEqual(result["mutable_previews_detached"], 1)
        self.assertFalse(preview.is_symlink())
        preview.write_bytes(b"new QA pixels")
        self.assertEqual(target.read_bytes(), data)
        self.assertEqual(audit_assets(self.root)["errors"], [])

    def test_cache_updates_do_not_mutate_captured_snapshots(self):
        config = ReportConfig(cache_dir=self.root / "data/market_cache")
        store = CacheStore(config)
        store.save(self.item, normalise_daily(self.raw, self.item), {})
        snapshot = self.root / "output/TEST.parquet"
        snapshot.parent.mkdir()
        snapshot.write_bytes(store.paths("TEST")[0].read_bytes())
        consolidate_assets(self.root)
        previous = snapshot.read_bytes()
        updated = self.raw.copy()
        updated.loc[updated.index[-1], "Volume"] = 3000
        store.save(self.item, normalise_daily(updated, self.item), {})
        self.assertEqual(snapshot.read_bytes(), previous)
        self.assertEqual(store.load(self.item)[0].Volume.iloc[-1], 3000)

    def test_volume_ranking_keeps_latest_session_per_market_and_full_volume_window(self):
        other = self.raw.iloc[:-1].copy()
        history = daily_history({"TEST": self.raw, "OTHER": other}, {"TEST": "Research", "OTHER": "Research"})
        ranking = rank_latest(history)
        self.assertEqual(set(ranking.Latest_Session), {"2026-11-04", "2026-11-05"})
        self.assertTrue(ranking["Volume_Today_vs_50D_MA_%"].eq(100).all())
        self.assertEqual(history.loc[history.Ticker.eq("TEST"), "Volume_50D_MA"].isna().sum(), 49)

    def test_get_field_supports_both_yahoo_column_layouts(self):
        ticker_first = pd.concat({"TEST": self.raw}, axis=1)
        field_first = ticker_first.swaplevel(axis=1)
        pd.testing.assert_frame_equal(
            get_field(ticker_first, "Close", ["TEST"]), get_field(field_first, "Close", ["TEST"])
        )

    def test_config_and_default_storage_are_independent_of_cwd(self):
        before = Path.cwd()
        try:
            os.chdir(self.root)
            config = load_config(PROJECT_DIR / "config/report.toml", data_mode="cache_only")
        finally:
            os.chdir(before)
        self.assertEqual(config.cache_dir, PROJECT_DIR / "data/market_cache")
        self.assertEqual(config.pdf_charts_per_page, 9)

    def test_entry_plan_and_standard_share_one_raw_cache(self):
        plan = self.root / "plan.csv"
        pd.DataFrame(
            [
                dict(
                    symbol="TEST",
                    category="Research",
                    enabled=True,
                    entry_price=125,
                    failure_price=110,
                    price_basis="provider_close",
                )
            ]
        ).to_csv(plan, index=False)
        config = ReportConfig(data_mode="cache_only", cache_dir=self.root / "cache")
        with patch("market_analysis.workflows.resolve_watchlist", return_value=[self.item]):
            standard = create_report(config, watchlist=self.csv)
            entry = create_report(config, watchlist=plan, chart_mode="entry_plan")
        self.assertEqual(standard.config.cache_dir, entry.config.cache_dir)
        self.assertEqual(entry.config.price_basis, "provider_close")

    def test_benchmark_context_uses_injected_shared_report_without_network(self):
        config = ReportConfig(as_of="2026-11-06T06:00:00Z", data_mode="cache_only")
        report = MarketReport(config, [self.item], progress=None)
        report.frames["TEST"] = normalise_daily(self.raw, self.item)
        report.records["TEST"] = dict(Symbol="TEST", Status="fresh", Notes="")
        with patch("market_analysis.instruments.resolve_watchlist", return_value=[self.item]), patch(
            "market_analysis.engine.MarketReport", return_value=report
        ), patch.object(report, "update", return_value=report.status()), patch(
            "market_analysis.provider.YahooProvider.__init__", side_effect=AssertionError("network")
        ):
            table = build_price_context(self.root, "2026-11-05", symbols=["TEST"], data_mode="cache_only")
        self.assertAlmostEqual(table.close.iloc[0], self.raw.Close.iloc[-1])
        self.assertTrue((self.root / "benchmark_snapshot.csv").exists())

    def test_chart_workflow_exports_real_bars_and_audits_without_notebook(self):
        config = ReportConfig(
            as_of="2026-11-06T06:00:00Z",
            data_mode="cache_only",
            price_basis="provider_close",
            output_dir=self.root / "exports",
            output_mode="images_csv",
        )
        report = MarketReport(config, [self.item], progress=None)
        report.frames["TEST"] = normalise_daily(self.raw, self.item)
        report.records["TEST"] = dict(Symbol="TEST", Status="fresh", Notes="")
        with patch("market_analysis.reports.charts.create_report", return_value=report), patch.object(
            report, "update", return_value=report.status()
        ):
            audit = build_report_charts(
                self.root, watchlist=self.csv, expected_date="2026-11-05", data_mode="cache_only"
            )
        self.assertEqual(audit["source_type"], "python_package")
        self.assertTrue((self.root / "charts/TEST_daily.png").is_symlink())
        self.assertTrue((self.root / "execution.json").is_file())
        self.assertTrue((self.root / "TEST_daily_source.csv").is_file())
        self.assertEqual(audit["charts"][0]["date"], "2026-11-05")

    def test_saved_adjusted_history_is_not_adjusted_twice(self):
        frame = self.raw.copy()
        frame["Adj Close"] = frame.Close / 2
        with patch("market_analysis.provider.YahooProvider.__init__", side_effect=AssertionError("network")):
            image = render_saved_frame(
                "TEST", frame, self.root / "saved", basis="provider_close", instrument=self.item
            )
        self.assertTrue(image.is_file())
        self.assertGreater(image.stat().st_size, 1000)

    def test_recipes_have_no_import_time_report_io(self):
        with patch.object(Path, "read_text", side_effect=AssertionError("import-time read")), patch.object(
            Path, "mkdir", side_effect=AssertionError("import-time write")
        ):
            for name in list_recipes():
                module = import_module("market_analysis.reports.recipes." + name)
                self.assertTrue(callable(module.main), name)

    def test_screening_uses_adjusted_prices_and_preserves_template_features(self):
        from market_analysis.prices import price_frame
        from market_analysis.screening import technical_metrics, filter_summary

        raw = self.raw.copy()
        raw["Adj Close"] = raw.Close / 2
        result, adjusted = technical_metrics("TEST", raw, price_frame(raw).Close)
        self.assertAlmostEqual(result["price"], raw.Close.iloc[-1] / 2)
        self.assertAlmostEqual(result["ma200"], adjusted.Close.tail(200).mean())
        self.assertEqual(result["rs6w"], 0)
        self.assertEqual(result["template_count"], sum(result["rules"]))
        self.assertEqual(result["trend7"], sum(result["rules"][2:]) + int(all(result["rules"][:2])))
        summary = pd.DataFrame(
            [
                dict(Symbol="TEST", Market="US", Category="Research", distance=2),
                dict(Symbol="OTHER", Market="HK", Category="Research", distance=10),
            ]
        )
        self.assertEqual(filter_summary(summary, sort_column="distance").Symbol.tolist(), ["OTHER", "TEST"])
        self.assertEqual(filter_summary(summary, markets=["US"]).Symbol.tolist(), ["TEST"])

    def test_cli_exposes_both_chart_modes_and_output_modes(self):
        parser = build_parser()
        args = parser.parse_args(
            [
                "report",
                "--chart-mode",
                "entry_plan",
                "--output-mode",
                "images_csv",
                "--mode",
                "cache_only",
                "--timeframes",
                "daily",
                "weekly",
            ]
        )
        self.assertEqual(args.chart_mode, "entry_plan")
        self.assertEqual(args.timeframes, ["daily", "weekly"])
        self.assertTrue(load_config(args.config, show_bollinger=args.bollinger).show_bollinger)
        args = parser.parse_args(["report", "--no-bollinger"])
        self.assertFalse(load_config(args.config, show_bollinger=args.bollinger).show_bollinger)


if __name__ == "__main__":
    unittest.main()
