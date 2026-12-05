"""Archived recipes write independent generations and issue immutable reports."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from market_analysis.assets import sha256
from market_analysis.paths import PROJECT_DIR
from market_analysis.publications import publish_file
from market_analysis.report_links import local_links
from market_analysis.reports.registry import run_recipe
from market_analysis.reports.recipe_replay import publish_recipe, replay_job


class RecipeReplayTests(unittest.TestCase):
    def test_failed_generation_and_mutable_media_cannot_change_an_issued_report(self):
        with TemporaryDirectory() as directory, patch("market_analysis.reports.recipe_replay.PROJECT_DIR", Path(directory).resolve()):
            root = Path(directory).resolve()
            archive = root / "output/daily/2026-11-03"
            archive.mkdir(parents=True)
            original = root / "historical-object"
            original.write_bytes(b"original chart")
            (archive / "chart.png").symlink_to(original)
            reports = []

            @replay_job("daily-fixture", "output/runs/daily/2026-11-03")
            def issue(work, expected, replacement):
                self.assertEqual((work / "chart.png").read_bytes(), expected)
                (work / "chart.png").write_bytes(replacement)
                report = work / "market.md"
                report.write_text("![Chart](chart.png)\n")
                reports.append(publish_recipe(work, report, family="daily", title="Market", edition="2026-11-03"))

            @replay_job("daily-fixture")
            def fail(work):
                (work / "chart.png").write_bytes(b"incomplete")
                raise ValueError("failed build")

            issue(b"original chart", b"first")
            with self.assertRaisesRegex(ValueError, "failed build"):
                fail()
            issue(b"first", b"second")
            self.assertEqual(original.read_bytes(), b"original chart")
            self.assertTrue((archive / "chart.png").is_symlink())
            self.assertEqual([p.name for p in reports], ["2026-11-03_market.md", "2026-11-03_market_r02.md"])
            for path, data in zip(reports, [b"first", b"second"], strict=True):
                links = list(local_links(path))
                self.assertEqual(len(links), 1)
                target = links[0][2]
                self.assertTrue(target.is_relative_to(root / "output/runs/recipe-replay/media"))
                self.assertEqual(target.read_bytes(), data)
            pointer = root / "output/work/recipe-replay/daily-fixture/current.json"
            self.assertEqual((pointer.parent / json.loads(pointer.read_text())["generation"] / "chart.png").read_bytes(), b"second")


    def test_archived_daily_recipe_preserves_issued_bytes_and_all_chart_links(self):
        frozen = PROJECT_DIR / "output/runs/daily/2026-11-03"
        if not (frozen / "report_inputs.json").is_file():
            self.skipTest("Saved November 3 inputs are absent from this checkout")
        checksum = sha256(frozen / "report_inputs.json")
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            seed = root / "output/runs/daily/2026-11-03"
            seed.parent.mkdir(parents=True)
            seed.symlink_to(frozen, target_is_directory=True)
            original = root / "original.md"
            original.write_text("Issued edition")
            first = publish_file(original, family="daily", edition="2026-11-03", title="daily-market-report",
                                 run_id="original", root=root)
            with (patch("market_analysis.reports.recipe_replay.PROJECT_DIR", root),
                  patch("market_analysis.assets.consolidate_assets"), redirect_stdout(io.StringIO())):
                self.assertEqual(run_recipe("assemble_daily_summary_20261103"), 0)
                self.assertEqual(run_recipe("assemble_daily_summary_20261103"), 0)
            self.assertEqual(first.read_text(), "Issued edition")
            second = first.with_name("2026-11-03_daily-market-report_r02.md")
            targets = [target for _, _, target in local_links(second)]
            self.assertEqual(len(targets), 10)
            self.assertTrue(all(target.is_file() for target in targets))
            self.assertEqual(len(list(first.parent.glob("*.md"))), 2)
        self.assertEqual(sha256(frozen / "report_inputs.json"), checksum)
