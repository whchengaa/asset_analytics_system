import copy, json, tempfile, unittest
from pathlib import Path
import numpy as np, pandas as pd
from market_analysis import Instrument, ReportConfig, notebook_watchlist
from market_analysis.plans import read_chart_inputs, EntryPlanReport

PROJECT = Path(__file__).resolve().parents[1]


class LevelTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.row = {
            "symbol": "NVDA",
            "category": "Plan",
            "enabled": True,
            "entry_price": 110,
            "failure_price": 95,
        }

    def tearDown(self):
        self.temp.cleanup()

    def inputs(self, rows=None, **kw):
        return read_chart_inputs(mode="entry_plan", inline_rows=rows or [self.row], **kw)

    def test_standard_inline_is_unchanged_and_copied(self):
        rows = [{"symbol": "NVDA", "category": "Personal", "enabled": True}]
        before = copy.deepcopy(rows)
        loaded = read_chart_inputs(inline_rows=rows)
        self.assertEqual(loaded.watchlist, before)
        self.assertEqual(rows, before)
        self.assertEqual(loaded.plans, {})

    def test_csv_matches_inline_and_preserves_leading_zero_symbol(self):
        row = {**self.row, "symbol": "0700.HK", "stop_loss": 95}
        file = self.root / "plan.csv"
        pd.DataFrame([row]).to_csv(file, index=False)
        csv = read_chart_inputs(source="csv", mode="entry_plan", csv_path=file)
        inline = self.inputs([row])
        self.assertEqual(csv.plans, inline.plans)
        self.assertEqual(csv.watchlist[0]["symbol"], "0700.HK")

    def test_stop_loss_alias_and_disabled_missing_levels(self):
        row = {**self.row}
        row.pop("failure_price")
        row["stop_loss"] = 95
        loaded = self.inputs([row, {"symbol": "SKIP", "enabled": False}])
        self.assertEqual(loaded.plans["NVDA"].failure_label, "Stop loss")
        self.assertEqual(list(loaded.plans), ["NVDA"])

    def test_bad_prices_and_conflicting_stop_are_rejected(self):
        for update in [
            {"entry_price": float("nan")},
            {"failure_price": float("inf")},
            {"entry_price": True},
            {"failure_price": 110},
            {"entry_high": 109},
            {"stop_loss": 96},
        ]:
            with self.subTest(update=update), self.assertRaises(ValueError):
                self.inputs([{**self.row, **update}])

    def test_missing_duplicate_mixed_basis_and_mixed_asof_are_rejected(self):
        for rows in [
            [{"symbol": "NVDA"}],
            [self.row, self.row],
            [self.row, {**self.row, "symbol": "MU", "price_basis": "adjusted"}],
            [
                {**self.row, "as_of": "2026-10-24T12:00:00+08:00"},
                {**self.row, "symbol": "MU", "as_of": "2026-10-25T12:00:00+08:00"},
            ],
        ]:
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                self.inputs(rows)

    def report(self):
        inputs = self.inputs()
        config = ReportConfig(
            as_of="2026-10-24T12:00:00+08:00",
            price_basis="provider_close",
            data_mode="cache_only",
            cache_dir=self.root / "cache",
            output_dir=self.root / "out",
            export_pdf=False,
            export_png=True,
            ma_windows=(10, 20, 50),
            display_months=6,
        )
        report = EntryPlanReport(
            config, [Instrument("NVDA", "Nvidia", "US", "USD")], inputs.plans, progress=None
        )
        dates = pd.bdate_range("2025-01-01", "2026-10-23")
        v = np.linspace(60, 105, len(dates))
        report.frames["NVDA"] = pd.DataFrame(
            {
                "Open": v - 0.2,
                "High": v + 1,
                "Low": v - 1,
                "Close": v,
                "Adj Close": v,
                "Volume": 1000.0,
                "Dividends": 0.0,
                "Stock Splits": 0.0,
            },
            index=dates,
        ).rename_axis("Date")
        report.records["NVDA"] = {"Symbol": "NVDA", "Status": "fresh", "Notes": ""}
        return report

    def test_daily_and_weekly_previews_keep_plan_header_without_level_lines(self):
        from market_analysis.charts import plotting

        plt = plotting()
        report = self.report()
        for tf in ["daily", "weekly"]:
            fig = report.plot_stock("NVDA", tf)
            try:
                levels = {
                    line.get_gid(): list(line.get_ydata()) for line in fig.axes[0].lines if line.get_gid()
                }
                self.assertNotIn("trade_plan_entry", levels)
                self.assertNotIn("trade_plan_failure", levels)
                self.assertIn("current_price_line", levels)
                self.assertTrue(
                    any(
                        "Conditional entry: 110.00" in t.get_text() and "Failure: 95.00" in t.get_text()
                        for t in fig.texts
                    )
                )
            finally:
                plt.close(fig)

    def test_export_dispatches_overridden_chart_renderer(self):
        from unittest.mock import patch

        report = self.report()
        report.config.output_mode = "images_csv"
        with patch.object(report, "plot_stock", wraps=report.plot_stock) as spy:
            outputs = report.export()
            self.assertEqual(spy.call_count, 1)
        self.assertTrue((Path(outputs["png_directory"]) / "NVDA_daily.png").is_file())
        self.assertTrue((Path(outputs["chart_data_directory"]) / "NVDA_daily.csv").is_file())
        self.assertTrue(Path(outputs["trade_plan_csv"]).is_file())
        self.assertNotIn("pdf", outputs)
        manifest = json.loads((Path(outputs["directory"]) / "trade_plan_manifest.json").read_text())
        self.assertEqual(manifest["plans"][0]["failure_price"], 95)

    def test_regular_python_entrypoints_compile(self):
        import ast

        for name in ["market_chart_report.py", "volume_price_checker.py"]:
            ast.parse((PROJECT / name).read_text())


if __name__ == "__main__":
    unittest.main(verbosity=2)
