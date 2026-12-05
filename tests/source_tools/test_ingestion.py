from __future__ import annotations

from contextlib import redirect_stdout, redirect_stderr
from dataclasses import replace
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from source_ingestion.cli import main
from source_ingestion.config import Source, load_sources
from source_ingestion.legacy_inputs import load_capture
from source_ingestion.manifests import read_manifest
from source_ingestion.markdown import render
from source_ingestion.media import download_manifest, download_one
from source_ingestion.paths import atomic_write, sha256, within
from source_ingestion.records import parse_time
from source_ingestion.sources.reddit import choose_images
from source_ingestion.sources.twitter import normalize, split_rendered
from source_ingestion.validation import inspect_source, validate
from source_ingestion.workflows import process

PNG = b"\x89PNG\r\n\x1a\n" + b"fixture image bytes"


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = Source("test", "twitter", self.root, "test", "https://x.com/a")

    def json(self, name, value):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False))
        return path

    def capture(self, rows=None, **kwargs):
        rows = (
            rows
            if rows is not None
            else [
                {
                    "url": "https://x.com/a/status/123",
                    "datetime": "2026-11-08T10:00:00Z",
                    "text": "2026\n100\n$NVDA\n```\n## #9",
                }
            ]
        )
        return load_capture(self.json("capture.json", rows), self.source, **kwargs)

    def image(self, name="images/a.png", data=PNG):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def entry(self, **kwargs):
        return {
            "post_id": "123",
            "asset_id": "a",
            "url": "https://media.example/a.png",
            "path": "images/a.png",
            "order": 1,
            **kwargs,
        }

    def test_imports_do_not_read_or_write_source_files(self):
        import importlib
        import source_ingestion.cli

        with (
            patch("pathlib.Path.read_text", side_effect=AssertionError("import read")),
            patch("pathlib.Path.mkdir", side_effect=AssertionError("import write")),
        ):
            importlib.reload(source_ingestion.cli)

    def test_numeric_lines_and_fences_survive(self):
        capture = self.capture()
        text, _ = render(capture, self.source, [], self.root / "out.md")
        self.assertIn(capture["records"][0]["text"], text)
        self.assertIn("````text", text)
        output = self.root / "out.md"
        output.write_text(text)
        self.assertEqual(validate(capture, self.source, [], markdown=output)["errors"], [])

    def test_new_posts_envelope_and_nested_quotes(self):
        row = {
            "url": "https://x.com/a/status/123",
            "datetime_utc": "2026-11-08T10:00:00Z",
            "text": "Main",
            "quoted_post_text": "Quote",
            "quoted_post_url": "https://x.com/b/status/456",
            "nested_quoted_post_text": "Nested",
            "nested_quoted_post_url": "https://x.com/c/status/789",
        }
        capture = load_capture(
            self.json(
                "new.json",
                {
                    "new_posts": [row],
                    "cutoff_utc": "2026-11-08T09:00:00Z",
                    "capture_through_utc": "2026-11-08T11:00:00Z",
                },
            ),
            self.source,
        )
        record = capture["records"][0]
        self.assertEqual(record["quote"]["text"], "Quote")
        self.assertEqual(record["nested_quotes"][0]["text"], "Nested")
        self.assertEqual(capture["cutoff"], "2026-11-08T09:00:00Z")

    def test_reddit_feed_envelope_and_source_isolation(self):
        source = replace(self.source, kind="reddit", options={"subreddit": "test"})
        row = {
            "feed": {
                "id": "t3_abc",
                "url": "https://reddit.com/r/test/comments/abc/title",
                "text": "Preview",
            },
            "verified": False,
        }
        path = self.json("reddit.json", {"source": "https://reddit.com/r/test/new/", "posts": [row]})
        self.assertEqual(load_capture(path, source)["records"][0]["text"], "Preview")
        with self.assertRaises(ValueError):
            load_capture(path, replace(source, options={"subreddit": "other"}))

    def test_extended_manifest_aliases(self):
        manifest = self.json(
            "manifest.json",
            {"images": [{"post_id": "t3_123", "filename": "a.png", "source_url": "https://media/a.png"}]},
        )
        self.assertEqual(read_manifest(manifest, self.source)[0]["url"], "https://media/a.png")
        tsv = self.root / "manifest.tsv"
        tsv.write_text("key\tsource\tdest\na\thttps://media/a.png\ta.png\n")
        self.assertEqual(read_manifest(tsv, self.source)[0]["path"], "images/a.png")

    def test_export_does_not_publish_structurally_invalid_manifest(self):
        from source_ingestion.workflows import export

        output = self.root / "bad.md"
        with self.assertRaises(ValueError):
            export(self.source, self.capture(), [self.entry(post_id="wrong")], output)
        self.assertFalse(output.exists())

    def test_manifest_window_filter_uses_original_indices(self):
        from source_ingestion.workflows import prepare

        path = self.json(
            "dated.json",
            [{"url": f"https://x.com/a/status/{n}", "datetime": f"2026-11-08T10:00:0{n}Z"} for n in [1, 2]],
        )
        manifest = self.json(
            "manifest.json",
            [{"post": n, "url": f"https://media/{n}.png", "path": f"images/{n}.png"} for n in [1, 2]],
        )
        capture, entries = prepare(self.source, path, manifest=manifest, cutoff="2026-11-08T10:00:01Z")
        self.assertEqual([r["id"] for r in capture["records"]], ["2"])
        self.assertEqual([e["post_id"] for e in entries], ["2"])

    def test_stored_window_conflict_and_retry_recover_cursor(self):
        src = replace(self.source, export_glob="test_*.md", cutoff_policy="latest_export_end")
        start, end = "2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z"
        future = {"url": "https://x.com/a/status/123", "datetime": "2026-01-10T00:00:00Z"}
        envelope = dict(cutoff=start, through=end, coverage="complete", records=[future])
        with self.assertRaisesRegex(ValueError, "exceeds"):
            load_capture(self.json("input.json", envelope), src, through="2026-01-10T00:00:00Z")
        result = process(src, self.json("input.json", envelope), output=self.root / "test_failed.md",
                         work_dir=self.root / "attempt")
        self.assertEqual(result["posts"], 0)
        self.assertFalse(result["complete"])
        self.assertEqual(inspect_source(src)["cutoff"], start)
        envelope["records"] = []
        result = process(src, self.json("retry.json", envelope), output=self.root / "test_retry.md",
                         work_dir=self.root / "retry")
        self.assertTrue(result["complete"])
        self.assertEqual(inspect_source(src)["cutoff"], end)
        self.assertEqual(inspect_source(src)["coverage_gaps"], [])

    def test_conflicting_existing_image_is_unavailable_after_manifest_reload(self):
        self.image()
        entry = self.entry(status="conflict", error="Existing bytes differ")
        entries = read_manifest(self.json("transfers.json", {"assets": [entry]}), self.source)
        capture = self.capture()
        rendered, result = render(capture, self.source, entries, self.root / "out.md")
        self.assertNotIn("![", rendered)
        self.assertIn("Unresolved image transfer (conflict)", rendered)
        self.assertEqual(result["embedded_images"], 0)
        self.assertEqual(validate(capture, self.source, entries)["missing_images"], [entry["path"]])

    def test_partial_interval_is_recoverable_by_two_overlapping_retries(self):
        src = replace(self.source, export_glob="test*.md", cutoff_policy="latest_export_end")

        def write(name, first, last, complete):
            date = lambda d: f"2026-01-{d:02d}T00:00:00Z"
            meta = {"source_id": src.id, "cutoff": date(first), "through": date(last), "complete": complete}
            (self.root / f"test{name}.md").write_text("<!-- source-ingestion: " + json.dumps(meta) + " -->")

        write("original",1,10,False)
        write("later",11,15,True)
        self.assertEqual(inspect_source(src)["cutoff"], "2026-01-01T00:00:00Z")
        write("retry1",1,7,True)
        self.assertEqual(inspect_source(src)["cutoff"], "2026-01-07T00:00:00Z")
        write("retry2",7,11,True)
        self.assertEqual(inspect_source(src)["cutoff"], "2026-01-15T00:00:00Z")
        self.assertFalse(inspect_source(src)["coverage_gaps"])

    def test_old_normalized_empty_browser_detail_replays_as_unresolved(self):
        capture = self.capture()
        record = capture["records"][0]
        record.update(text="", verification={"status":"verified","basis":"browser_detail","matched_id":record["id"],
                                            "opening_matches":True,"expanded":True})
        path = self.json("normalized.json",capture)
        original = path.read_bytes()
        self.assertEqual(load_capture(path,self.source)["records"][0]["verification"]["status"],"unresolved")
        self.assertEqual(path.read_bytes(),original)

    def test_quote_evidence_is_bound_to_its_own_identity_and_date(self):
        row = dict(url="https://x.com/a/status/123", quoteUrl="https://x.com/b/status/222", fullQuoteText="detail",
                   quoteVerification={"status": "verified", "basis": "browser_detail", "matched_id": "999",
                                      "opening_matches": True, "expanded": True}, quoteDate="2026-01-01T00:00:00Z")
        self.assertEqual(normalize(row)["quote"]["verification"]["status"], "unresolved")
        row["quoteVerification"]["matched_id"] = "222"
        self.assertEqual(normalize(row)["quote"]["verification"]["status"], "verified")

    def test_rendered_ui_cleanup_keeps_numbers(self):
        text, quote = split_rendered(
            "Person\n@a\n·\n2h\nRevenue\n2026\n100\n6:52 pm · 11 Jul 2026\nViews\n123"
        )
        self.assertEqual(text, "Revenue\n2026\n100")

    def test_legacy_verification_is_not_inferred(self):
        row = normalize(
            {
                "url": "https://x.com/a/status/123",
                "fullText": "Complete",
                "detailCapturedAt": "2026-01-01T00:00:00Z",
            }
        )
        self.assertEqual(row["verification"]["status"], "unresolved")

    def test_browser_evidence_is_required(self):
        evidence = {
            "status": "verified",
            "basis": "browser_detail",
            "matched_id": "123",
            "opening_matches": True,
            "expanded": True,
        }
        self.assertEqual(
            normalize({"url": "https://x.com/a/status/123", "datetime": "2026-01-01T00:00:00Z",
                       "mainText": "opening text", "verification": evidence})["verification"][
                "status"
            ],
            "verified",
        )
        evidence["matched_id"] = "999"
        self.assertEqual(
            normalize({"url": "https://x.com/a/status/123", "datetime": "2026-01-01T00:00:00Z",
                       "mainText": "opening text", "verification": evidence})["verification"][
                "status"
            ],
            "unresolved",
        )

    def test_map_envelope_and_unknown_fields(self):
        path = self.json("map.json", {"https://x.com/a/status/123": {"text": "hello", "custom": {"x": 1}}})
        capture = load_capture(path, self.source)
        self.assertEqual(capture["records"][0]["legacy"]["custom"], {"x": 1})
        path = self.json(
            "envelope.json",
            {"records": [{"url": "https://x.com/a/status/123", "text": "hello"}], "custom": 42},
        )
        self.assertEqual(load_capture(path, self.source)["legacy_metadata"]["custom"], 42)

    def test_duplicate_variants_retained(self):
        rows = [
            {"url": "https://x.com/a/status/123", "text": "A"},
            {"url": "https://x.com/a/status/123", "text": "A longer"},
        ]
        record = self.capture(rows)["records"][0]
        self.assertEqual(record["text"], "A longer")
        self.assertEqual(record["variants"][0]["text"], "A")

    def test_exclusive_cutoff_and_timezone(self):
        rows = [
            {"url": f"https://x.com/a/status/{n}", "datetime": dt}
            for n, dt in [
                (1, "2026-11-08T10:00:00Z"),
                (2, "2026-11-08T18:00:01+08:00"),
                (3, "2026-11-08T10:01:00Z"),
            ]
        ]
        capture = self.capture(rows, cutoff="2026-11-08T10:00:00Z", through="2026-11-08T10:00:01Z")
        self.assertEqual([r["id"] for r in capture["records"]], ["2"])

    def test_no_naive_or_guessed_timestamps(self):
        with self.assertRaises(ValueError):
            parse_time("2026-11-08T10:00:00")
        with self.assertRaises(ValueError):
            self.capture([{"url": "https://x.com/a/status/123"}], cutoff="2026-11-08T10:00:00Z")

    def test_empty_capture(self):
        capture = self.capture([])
        text, stats = render(capture, self.source, [], self.root / "empty.md")
        self.assertEqual(stats["posts"], 0)
        self.assertIn("Posts captured: 0", text)

    def test_explicit_reddit_detail_preserved(self):
        source = replace(self.source, kind="reddit")
        capture = load_capture(
            self.json(
                "reddit.json",
                {
                    "posts": [
                        {
                            "id": "t3_abc",
                            "url": "https://reddit.com/r/test/comments/abc/title",
                            "verified": True,
                            "text": "preview",
                            "detail": {"text": "full", "links": [{"url": "https://example.com"}]},
                        }
                    ]
                },
            ),
            source,
        )
        self.assertEqual(capture["records"][0]["text"], "full")
        self.assertEqual(capture["records"][0]["verification"]["basis"], "legacy_explicit_verified_flag")

    def test_reddit_original_preference_and_order(self):
        rows = choose_images(
            [
                {"src": "https://preview.redd.it/a.jpg?w=10"},
                {"src": "https://i.redd.it/b.jpg"},
                {"src": "https://i.redd.it/a.jpg"},
            ]
        )
        self.assertEqual([r["url"] for r in rows], ["https://i.redd.it/a.jpg", "https://i.redd.it/b.jpg"])

    def test_manifest_tsv_variants(self):
        samples = [
            "https://media.example/a.png\timages/a.png\n",
            "a.png\thttps://media.example/a.png\n",
            "filename\tmedia_url\nid_image1.png\thttps://media.example/a.png\n",
        ]
        for text in samples:
            with self.subTest(text=text):
                path = self.root / "manifest.tsv"
                path.write_text(text)
                result = read_manifest(path, self.source)
                self.assertEqual(result[0]["url"], "https://media.example/a.png")
                self.assertTrue(result[0]["path"].startswith("images/"))

    def test_manifest_json_aliases_and_post_lookup(self):
        capture = self.capture()
        for row in [
            {"postId": "123", "file": "a.png", "url": "https://m/a"},
            {"id": "t3_123", "path": "images/a.png", "url": "https://m/a"},
            {"post": 1, "path": "images/a.png", "url": "https://m/a"},
        ]:
            result = read_manifest(self.json("manifest.json", [row]), self.source, capture)
            self.assertEqual(result[0]["post_id"], "123")

    def test_ambiguous_manifest_fails(self):
        path = self.root / "ambiguous.tsv"
        path.write_text("a\tb\n")
        with self.assertRaises(ValueError):
            read_manifest(path, self.source)

    def test_traversal_and_symlink_escape(self):
        for path in ["../escape.png", "/tmp/escape.png"]:
            with self.assertRaises(ValueError):
                within(self.root, path)
        (self.root / "escape").symlink_to("/tmp")
        with self.assertRaises(ValueError):
            within(self.root, "escape/a.png")

    def test_manifest_filename_collision(self):
        entries = [self.entry(), self.entry(asset_id="different")]
        with self.assertRaises(ValueError):
            download_manifest(entries, self.root)

    def test_failed_download_keeps_original(self):
        destination = self.image()
        entry = self.entry()
        result = download_one(
            entry,
            self.root,
            attempts=2,
            sleep=lambda _: None,
            opener=lambda *a, **k: io.BytesIO(b"<html>error</html>"),
        )
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["attempts"], 2)
        self.assertEqual(destination.read_bytes(), PNG)
        self.assertFalse(list(destination.parent.glob(".media-*")))

    def test_download_success_and_resume_no_network(self):
        entry = self.entry()
        result = download_one(entry, self.root, opener=lambda *a, **k: io.BytesIO(PNG))
        self.assertEqual(result["status"], "downloaded")
        again = download_one(result, self.root, opener=lambda *a, **k: self.fail("resume used network"))
        self.assertEqual(again["status"], "existing_verified")

    def test_local_only_manifest_validates_without_network(self):
        self.image()
        result = download_one(
            self.entry(url=""), self.root, opener=lambda *a, **k: self.fail("local file used network")
        )
        self.assertEqual(result["status"], "local_validated")
        result = download_one(self.entry(url="", sha256="wrong"), self.root)
        self.assertEqual(result["status"], "failed")

    def test_article_export_cannot_bypass_capability_check(self):
        from source_ingestion.workflows import prepare

        capture = self.capture()
        source = replace(self.source, kind="patreon")
        path = self.json("normalized.json", capture)
        with self.assertRaises(ValueError):
            prepare(source, path)

    def test_download_collision_preserves_old_bytes(self):
        path = self.image()
        result = download_one(self.entry(), self.root, opener=lambda *a, **k: io.BytesIO(PNG + b"new"))
        self.assertEqual(result["status"], "conflict")
        self.assertEqual(path.read_bytes(), PNG)

    def test_download_checks_expected_hash(self):
        result = download_one(
            self.entry(sha256="0" * 64), self.root, attempts=1, opener=lambda *a, **k: io.BytesIO(PNG)
        )
        self.assertEqual(result["status"], "failed")
        self.assertFalse((self.root / "images/a.png").exists())

    def test_shared_download_keeps_post_associations(self):
        entries = [self.entry(), self.entry(post_id="456", order=2)]
        result = download_manifest(
            entries, self.root, opener=lambda *a, **k: io.BytesIO(PNG), output=self.root / "results.json"
        )
        self.assertEqual([a["post_id"] for a in result["assets"]], ["123", "456"])
        self.assertEqual(result["assets"][1]["order"], 2)

    def test_atomic_no_clobber(self):
        path = self.root / "original"
        atomic_write(path, "old")
        with self.assertRaises(FileExistsError):
            atomic_write(path, "new")
        self.assertEqual(path.read_text(), "old")

    def test_ordered_inline_images_and_reviewed_ocr(self):
        self.image()
        self.image("images/b.png")
        capture = self.capture()
        capture["records"][0]["text"] = "Before\n\nAfter"
        capture["records"][0]["blocks"] = [
            {"type": "text", "text": "Before"},
            {"type": "image", "asset_id": "b"},
            {"type": "text", "text": "After"},
            {"type": "image", "asset_id": "a"},
        ]
        entries = [self.entry(), self.entry(asset_id="b", path="images/b.png", order=2)]
        ocr = {
            "images": {
                "images/b.png": {
                    "text": "raw article",
                    "sha256": sha256(self.root / "images/b.png"),
                    "reviewed": True,
                    "publication_text": "Reviewed excerpt and summary",
                }
            }
        }
        output = self.root / "out.md"
        text, _ = render(capture, self.source, entries, output, ocr)
        output.write_text(text)
        self.assertLess(text.index("images/b.png"), text.index("After"))
        self.assertLess(text.index("After"), text.index("images/a.png"))
        self.assertIn("Reviewed excerpt and summary", text)
        self.assertNotIn("raw article", text)
        self.assertEqual(validate(capture, self.source, entries, markdown=output)["errors"], [])
        output.write_text(text.replace("After", "Edited"))
        self.assertIn("Markdown text block sequence differs from capture: 123",
                      validate(capture, self.source, entries, markdown=output)["errors"])
        capture["records"][0]["blocks"][2]["text"] = "Edited"
        self.assertIn("Ordered text does not match the captured body: 123",
                      validate(capture, self.source, entries)["errors"])

    def test_stale_ocr_not_published(self):
        self.image()
        text, _ = render(
            self.capture(),
            self.source,
            [self.entry()],
            self.root / "out.md",
            {"images": {"images/a.png": {"sha256": "wrong", "reviewed": True, "publication_text": "STALE"}}},
        )
        self.assertNotIn("STALE", text)
        self.assertIn("checksum", text)

    def test_missing_media_disclosed(self):
        capture = self.capture()
        text, stats = render(capture, self.source, [self.entry()], self.root / "out.md")
        self.assertEqual(stats["missing_images"], 1)
        self.assertIn("Unresolved image:", text)
        self.assertNotIn("![", text)

    def test_manifest_unmapped_media_is_error(self):
        result = validate(self.capture(), self.source, [self.entry(post_id="unknown")])
        self.assertTrue(result["errors"])

    def test_captured_media_cannot_silently_disappear(self):
        capture = self.capture()
        capture["records"][0]["media"] = ["https://pbs.twimg.com/media/asset?format=png&name=orig"]
        self.assertTrue(validate(capture, self.source, [])["errors"])

    def test_latest_cutoff_is_per_subreddit_and_not_mtime(self):
        src = replace(self.source, kind="reddit", prefix="wallstreetbets", export_glob="wallstreetbets_*.md")
        (self.root / "wallstreetbets_2026-11-01T00-00_2026-11-08T11-00.md").write_text(
            "Datetime: 2026-11-08T10:12:34.123Z\n"
        )
        (self.root / "stocks_2026-11-01T00-00_2026-11-09T11-00.md").write_text(
            "Datetime: 2026-11-09T10:12:34Z\n"
        )
        self.assertEqual(parse_time(inspect_source(src)["cutoff"]), parse_time("2026-11-08T10:12:34.123Z"))

    def test_source_config_paths_are_config_relative(self):
        path = self.root / "nested/sources.toml"
        path.parent.mkdir()
        path.write_text('archive_root=".."\n[sources.a]\nkind="twitter"\ndirectory="archive"\n')
        self.assertEqual(load_sources(path)["a"].root, (self.root / "archive").resolve())

    def test_offline_process_preserves_input(self):
        original = self.json(
            "capture.json",
            [{"url": "https://x.com/a/status/123", "datetime": "2026-11-08T10:00:00Z", "text": "Hello"}],
        )
        before = original.read_bytes()
        with patch("urllib.request.urlopen", side_effect=AssertionError("network")):
            result = process(
                self.source, original, output=self.root / "replay.md", work_dir=self.root / "work"
            )
        self.assertEqual(result["posts"], 1)
        self.assertEqual(original.read_bytes(), before)
        self.assertTrue((self.root / "work/validation.json").is_file())

    def test_cli_partial_exit_and_no_clobber(self):
        conf = self.root / "sources.toml"
        conf.write_text('archive_root="."\n[sources.test]\nkind="twitter"\ndirectory="."\n')
        path = self.json("capture.json", [])
        args = [
            "--config",
            str(conf),
            "export",
            "--source",
            "test",
            "--input",
            str(path),
            "--output",
            str(self.root / "out.md"),
        ]
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(main(args), 3)
            self.assertEqual(main(args), 2)
            self.assertEqual(main(args[:-1] + [str(self.root / "out2.md"), "--allow-partial"]), 0)


if __name__ == "__main__":
    unittest.main()
