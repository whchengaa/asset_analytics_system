"""Regression tests for immutable editions, legacy readers and interrupted consolidation."""
import csv
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from filelock import FileLock
from datetime import date
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd
from pypdf import PdfReader

from market_analysis import CacheStore, Instrument, ReportConfig
from market_analysis.assets import audit_assets, consolidate_assets, sha256
from market_analysis.cli import main
from market_analysis.paths import PROJECT_DIR, find_run, run_root
from market_analysis.publications import archived_publication, publish_file, publish_formats, verify_publications
from market_analysis.storage import atomic_csv


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.root = Path(self.scratch.name).resolve()
        self.source = self.root / "notes.md"
        self.source.write_text("# Edition\n\n[Source](chart.csv#page=7)\n")
        self.options = dict(root=self.root, family="screens", edition="2025-02-28", title="Daily study",
                            run_id="frozen-1", portable=True, provenance={"source": "output/notes.md"})

    def test_editions_reindex_and_portable_links(self):
        dest = publish_file(self.source, **self.options)
        self.assertEqual(dest.name, "2025-02-28_daily-study.md")
        self.assertIn("../../../../chart.csv#page=7", dest.read_text())
        self.assertEqual(archived_publication("output/notes.md", self.root), dest)
        with patch("market_analysis.publications.atomic_json", side_effect=OSError("power loss")):
            self.source.write_text("Revision two")
            with self.assertRaises(OSError):
                publish_file(self.source, **self.options, revision=2)
        r2 = publish_file(self.source, **self.options, revision=2)
        self.assertEqual(r2.name, "2025-02-28_daily-study_r02.md")
        self.assertEqual(r2, publish_file(self.source, **self.options, revision=2))
        with (self.root / "output/reports/index.csv").open() as handle:
            self.assertEqual([r["status"] for r in csv.DictReader(handle)], ["superseded", "current"])
        self.assertEqual(verify_publications(self.root)["errors"], [])
        r2.write_text("corrupt")
        self.assertTrue(verify_publications(self.root)["errors"])

    def test_companion_formats_keep_one_revision_if_only_second_format_changes(self):
        html = self.root / "notes.html"
        html.write_text("<p>First edition</p>")
        options = {key: self.options[key] for key in ("root", "family", "edition", "title", "run_id")}
        first = publish_formats({"md": self.source, "html": html}, **options)
        html.write_text("<p>Second edition</p>")
        second = publish_formats({"md": self.source, "html": html}, **{**options, "run_id": "frozen-2"})
        self.assertEqual({path.stem for path in second.values()}, {"2025-02-28_daily-study_r02"})
        self.assertEqual(first["md"].read_bytes(), second["md"].read_bytes())
        self.assertEqual(publish_formats({"md": self.source, "html": html}, **options), second)

    def test_catalog_refresh_groups_formats_and_preserves_evidence(self):
        run = self.root / "output/runs/custom/frozen-1"
        checks = self.root / "output/checks/custom/frozen-1"
        run.mkdir(parents=True)
        checks.mkdir(parents=True)
        audit = checks / "report audit.json"
        audit.write_text("{}")
        html = self.root / "notes.html"
        html.write_text("<p>First edition</p>")
        options = {key: self.options[key] for key in ("root", "family", "edition", "title", "run_id")}
        options["provenance"] = {"run_path": run.relative_to(self.root).as_posix(),
                                 "checks_path": audit.relative_to(self.root).as_posix()}
        publish_formats({"md": self.source, "html": html}, **options)
        start = self.root / "output/START-HERE.html"
        self.assertEqual(start.read_text().count('data-status="current"'), 1)
        self.assertIn('href="runs/custom/frozen-1"', start.read_text())
        self.assertIn('href="checks/custom/frozen-1/report%20audit.json"', start.read_text())
        start.write_text("stale")
        self.assertTrue(verify_publications(self.root)["errors"])
        self.assertEqual(verify_publications(self.root, rebuild=True)["errors"], [])

    def test_conflict_draft_legacy_and_invalid_date(self):
        publish_file(self.source, **self.options)
        self.source.write_text("different")
        with self.assertRaises(FileExistsError):
            publish_file(self.source, **self.options)
        draft = publish_file(self.source, **self.options, draft=1, view="by sector")
        self.assertIn("_by-sector_draft-01", draft.name)
        with self.assertRaises(ValueError):
            publish_file(self.source, **{**self.options, "edition": "2025-02-30"})
        old = self.root / "output/research/long_patterns/run"
        old.mkdir(parents=True)
        self.assertEqual(find_run("long-patterns", "run", self.root), old)
        current = run_root("long-patterns", self.root) / "run"
        current.mkdir(parents=True)
        self.assertEqual(find_run("long-patterns", "run", self.root), current)

    def test_orphaned_alias_is_reported_adopted_and_new_price_preserved(self):
        path = self.root / "output/runs/example/run/prices.csv"
        frame = pd.DataFrame([{k: 10. for k in ("Open", "High", "Low", "Close")}])
        consolidate_assets(self.root)
        atomic_csv(frame, path, index=False)
        with patch("market_analysis.assets.atomic_json", side_effect=OSError("after alias installation")):
            with self.assertRaises(OSError):
                consolidate_assets(self.root)
        self.assertTrue(path.is_symlink())
        original = path.resolve()
        self.assertTrue(any("Unregistered object alias" in e for e in audit_assets(self.root)["errors"]))
        consolidate_assets(self.root)
        self.assertEqual(audit_assets(self.root)["errors"], [])
        atomic_csv(frame + 1., path, index=False)
        consolidate_assets(self.root)
        self.assertNotEqual(sha256(original), sha256(path))
        self.assertEqual(audit_assets(self.root)["errors"], [])

    def test_retry_after_object_or_alias_installation_fails(self):
        real_replace = os.replace
        for stage in ("object", "alias"):
            with self.subTest(stage=stage):
                root = self.root / stage
                image = root / "output/runs/pilot/run/chart.png"
                image.parent.mkdir(parents=True)
                image.write_bytes(b"frozen image")
                source_hash = sha256(image)

                def interrupt(src, dest):
                    if (stage == "object" and "objects" in Path(dest).parts) or (stage == "alias" and dest == image):
                        raise OSError("interrupted publication")
                    return real_replace(src, dest)

                with patch("market_analysis.assets.os.replace", side_effect=interrupt):
                    with self.assertRaises(OSError):
                        consolidate_assets(root)
                self.assertEqual(sha256(image), source_hash)
                consolidate_assets(root)
                self.assertTrue(image.is_symlink())
                self.assertEqual(audit_assets(root)["errors"], [])
                self.assertEqual(sha256(image.resolve()), source_hash)

    def test_cache_replacement_waits_for_catalog_commit(self):
        store = CacheStore(ReportConfig(cache_dir=self.root / "data/market_cache", cache_format="csv"))
        stock = Instrument("XYZ", "Example", "US", "USD")
        frame = pd.DataFrame([{k: 10. for k in ("Open", "High", "Low", "Close", "Adj Close", "Volume")}],
                             index=pd.DatetimeIndex(["2025-02-27"], name="Date"))
        store.save(stock, frame, {})
        original = sha256(store.paths("XYZ")[0])
        waiting = threading.Event()

        def writer_lock(name):
            waiting.set()
            return FileLock(name)

        with ThreadPoolExecutor(max_workers=1) as pool:
            with FileLock(str(self.root / "data/.assets.lock")):
                with patch("market_analysis.storage.FileLock", side_effect=writer_lock):
                    new_price = pool.submit(store.save, stock, frame + 2., {})
                    self.assertTrue(waiting.wait(5))
                    self.assertEqual(sha256(store.paths("XYZ")[0]), original)
            new_price.result(timeout=5)
        consolidate_assets(self.root)
        loaded, metadata = store.load(stock)
        self.assertEqual(loaded["Close"].iloc[0], 12.)
        self.assertEqual(metadata["sha256"], sha256(store.paths("XYZ")[0]))
        self.assertEqual(audit_assets(self.root)["errors"], [])

    def test_valuation_recipe_through_public_command(self):
        module = "market_analysis.reports.recipes.refresh_report_valuations."
        (PROJECT_DIR / "output/.tests").mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=PROJECT_DIR / "output/.tests") as tmp:
            folder = Path(tmp)
            (folder / "manifest.json").write_text(json.dumps({"instruments": [
                {"symbol": "XYZ", "name": "Example", "market": "US", "currency": "USD"}]}))
            with (patch(module + "load_valuations", return_value={"XYZ": {"status": "fixture"}}),
                  patch(module + "consolidate_assets"), patch(module + "audit_assets", return_value={"errors": []})):
                self.assertEqual(main(["recipe", "refresh_report_valuations", str(folder)]), 0)
            self.assertEqual(pd.read_csv(folder / "valuations.csv").iloc[0]["Status"], "fixture")

    def test_render_outside_original_edition(self):
        (PROJECT_DIR / "output/.tests").mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=PROJECT_DIR / "output/.tests") as temp:
            source = Path(temp) / "review.md"
            source.write_text("# March 2025 holdings review\n\nDaily valuation.\n")
            output = source.with_suffix(".pdf")
            self.assertEqual(main(["render", "--source", str(source), "--output", str(output),
                                   "--edition", str(date(2025, 3, 4))]), 0)
            reader = PdfReader(output)
            self.assertEqual(reader.metadata.title, "March 2025 holdings review")
            text = reader.pages[0].extract_text()
            self.assertIn("2025-03-04", text)
            self.assertNotIn("2026", text)
