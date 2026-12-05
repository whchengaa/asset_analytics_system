"""Regression tests for source deduplication and point-in-time decisions."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from market_analysis.qualitative.archive import _capture, _markdown, _pdf, source_identity
from market_analysis.qualitative.cli import _record_event, queue, search, status
from market_analysis.qualitative.recheck import claim_rechecks
from market_analysis.qualitative.store import canonical, digest, import_register, open_store, packet


class QualitativeTest(unittest.TestCase):
    def test_numeric_screen_does_not_complete_general_publication_review(self):
        with closing(open_store(":memory:")) as conn, tempfile.TemporaryDirectory() as directory:
            path = "startup_tweets/export.md"
            conn.execute("INSERT INTO archive_runs(id,started_at) VALUES (1,'2026-11-25T00:00:00+00:00')")
            conn.execute("INSERT INTO files(id,path,archive,sha256,size,kind,status,active,first_run)"
                         " VALUES (1,?,'startup_tweets','hash',100,'.md','indexed',1,1)", (path,))
            conn.execute("INSERT INTO publications(id) VALUES ('x:123')")
            conn.execute("INSERT INTO appearances(file_id,publication_id,loc_type,start,end,access)"
                         " VALUES (1,'x:123','line',1,3,'archive_text')")
            conn.commit()
            register = Path(directory) / "screen.json"
            register.write_text(json.dumps({"schema_version": 1, "as_of_date": "2026-11-26", "sources": [],
                                            "hypotheses": [], "publication_reviews": [{"publication_id": "x:123",
                                                "status": "no_material_claim", "note": "Historic numeric screen.",
                                                "startup_screening": {"outcome": "no_supported_numeric_match"}}]}))
            import_register(conn, register)
            self.assertEqual(len(queue(conn, "startup_tweets", 10, parse_only=True)), 1)
            self.assertEqual(status(conn)["identified_publications_pending_parse"], 1)
            conn.execute("INSERT INTO review_events VALUES ('x:123','9999-11-27T00:00:00+00:00','reviewed','Full content review.')")
            self.assertEqual(queue(conn, "startup_tweets", 10, parse_only=True), [])

    def test_parse_queue_skips_reviewed_captures_with_verification_gaps(self):
        with closing(open_store(":memory:")) as conn:
            path = "feedly/export.md"
            conn.execute("INSERT INTO archive_runs(id,started_at) VALUES (1,'2026-11-25T00:00:00+00:00')")
            conn.execute("INSERT INTO files(id,path,archive,sha256,size,kind,status,active,first_run)"
                         " VALUES (1,?,'feedly','hash',100,'.md','indexed',1,1)", (path,))
            _markdown(conn, 1, "hash", "## 1. Semiconductor demand\n\n"
                      "[Original source](https://example.org/research/demand)\n\nPublisher summary.",
                      "feedly", path, Path.cwd())
            publication = conn.execute("SELECT publication_id FROM appearances").fetchone()[0]
            self.assertEqual(len(queue(conn, None, 10, parse_only=True)), 1)
            conn.execute("INSERT INTO review_events VALUES (?,?,'needs_verification','Original missing.')",
                         (publication, "2026-11-26T00:00:00+00:00"))
            self.assertEqual(queue(conn, None, 10, parse_only=True), [])
            self.assertEqual(len(queue(conn, None, 10)), 1)
            self.assertEqual(status(conn)["identified_publications_pending_verification"], 1)
            conn.execute("INSERT INTO archive_runs(id,started_at) VALUES (2,'2026-11-27T00:00:00+00:00')")
            conn.execute("UPDATE files SET first_run=2")
            self.assertEqual(len(queue(conn, None, 10, parse_only=True)), 1)

    def test_feedly_original_source_link_sets_publication_identity(self):
        with closing(open_store(":memory:")) as conn:
            path = "feedly/export.md"
            conn.execute("INSERT INTO files(id,path,archive,sha256,size,kind,status,active)"
                         " VALUES (1,?,'feedly','hash',100,'.md','indexed',1)", (path,))
            _markdown(conn, 1, "hash", "## 1. Semiconductor demand\n\n"
                      "[Original source](https://example.org/research/demand)\n\nPublisher summary.",
                      "feedly", path, Path.cwd())
            self.assertEqual(conn.execute("SELECT publication_id FROM appearances").fetchone()[0],
                             "article:example.org/research/demand")

    def test_semianalysis_index_uses_article_detail_and_capture_summary(self):
        article = "https://newsletter.semianalysis.com/p/example"
        listing = "https://newsletter.semianalysis.com/archive?sort=new"
        self.assertEqual(source_identity(listing, "substack"), (None, None))
        with closing(open_store(":memory:")) as conn:
            path = "SemiAnalysis_substack/export.md"
            conn.execute("INSERT INTO files(id,path,archive,sha256,size,kind,status,active)"
                         " VALUES (1,?,'SemiAnalysis_substack','hash',200,'.md','indexed',1)", (path,))
            _markdown(conn, 1, "hash", f"# Incremental fetch\n\n**Source:** [Latest]({listing}) and "
                      f"the verified [post detail page]({article})\n\n## Post 12345 — Example\n\nPreview.",
                      "substack", path, Path.cwd())
            self.assertEqual(conn.execute("SELECT url FROM publications").fetchone()[0], article)
        capture = {"new_posts": [{"url": article, "title": "Example", "authors": ["A", "B"],
                                  "published_at": "2026-11-30T21:22:31+08:00", "content_summary": "Preview text."}]}
        self.assertEqual(_capture(capture, "substack"), [(
            "article:newsletter.semianalysis.com/p/example", article, "Example", "A, B",
            "2026-11-30T21:22:31+08:00", "/new_posts/0", "Preview text."
        )])

    def test_patron_post_and_escaped_pdf_use_the_same_publication(self):
        with closing(open_store(":memory:")) as conn, tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            archive = root / "lok_patreon"
            archive.mkdir()
            (archive / "Market Preview.pdf").touch()
            path = "lok_patreon/export.md"
            conn.execute("INSERT INTO files(id,path,archive,sha256,size,kind,status,active)"
                         " VALUES (1,?,'lok_patreon','hash',200,'.md','indexed',1)", (path,))
            _markdown(conn, 1, "hash", "## 美股盤前速報\n\n"
                      "- **Patreon 原帖：** [美股盤前速報](https://www.patreon.com/posts/preview-12345)（帖文 ID：12345）\n"
                      "- **PDF 附件：** [Market Preview](Market%20Preview.pdf)\n",
                      "patreon", path, root)
            self.assertEqual(tuple(conn.execute("SELECT path,publication_id FROM pdf_links").fetchone()),
                             ("lok_patreon/Market Preview.pdf", "patreon:12345"))

    def test_review_register_preserves_citations_and_deduplicates_mentions(self):
        with closing(open_store(":memory:")) as conn, tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "archive_review_batch.json"
            publication = "reddit:example"
            observations = [
                {"claim_key": "orders", "origin": "issuer", "evidence_type": "issuer_statement",
                 "location": {"path": "source/a.md", "sha256": "md_hash", "line": line}}
                for line in (5, 12)
            ]
            review = {"publication_id": publication, "status": "reviewed", "note": "Checked both citations.",
                      "reviewed_location": observations[0]["location"], "claim_observations": observations}
            register = {"schema_version": 1, "as_of_date": "2026-11-26", "sources": [],
                        "hypotheses": [], "publication_reviews": [review]}
            path.write_text(json.dumps(register))
            with conn:
                conn.execute("INSERT INTO publications(id) VALUES (?)", (publication,))
                conn.execute("INSERT INTO research_imports VALUES (?,?,?,?)",
                             (digest(canonical(register)), str(path), "2026-11-26", "original import"))
                conn.execute("INSERT INTO review_events VALUES (?,?,?,?)",
                             (publication, "original review", review["status"], review["note"]))
            backfilled = import_register(conn, path, link_existing_reviews=True)
            self.assertFalse(backfilled["imported"])
            self.assertEqual(backfilled["added_publication_reviews"], 1)
            self.assertEqual(import_register(conn, path)["added_publication_reviews"], 0)
            self.assertEqual(conn.execute("SELECT count(*) FROM review_events").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT recorded_at FROM publication_review_details").fetchone()[0],
                             "original review")
            self.assertEqual([json.loads(row["location"]) for row in conn.execute(
                "SELECT location FROM publication_claim_observations ORDER BY json_extract(location, '$.line')"
            )], [item["location"] for item in observations])
            self.assertEqual(tuple(conn.execute("SELECT * FROM publication_claim_mentions").fetchone()),
                             (publication, "orders"))
            with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                conn.execute("UPDATE publication_review_details SET payload='{}'")
            conn.rollback()

            review.update(status="needs_verification", note="The later review found a coverage gap.")
            path.write_text(json.dumps(register))
            self.assertEqual(import_register(conn, path)["added_publication_reviews"], 1)
            self.assertEqual(conn.execute(
                "SELECT status FROM review_events ORDER BY rowid DESC LIMIT 1"
            ).fetchone()[0], "needs_verification")
            self.assertEqual(conn.execute("SELECT count(*) FROM publication_claim_mentions").fetchone()[0], 1)

    def test_retraction_preserves_history_and_excludes_only_the_corrected_mention(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / "research.sqlite3"
            register_path = Path(folder) / "batch.json"
            correct_id, other_id = "reddit:correct", "reddit:other"
            register = {"schema_version": 1, "as_of_date": "2026-11-26", "sources": [],
                        "hypotheses": [], "publication_reviews": []}
            observation = {"claim_key": "june-payrolls", "origin": "reported release",
                           "evidence_type": "release_relay", "location": {"path": "a.md", "line": 5}}

            with closing(open_store(db)) as conn, conn:
                conn.executemany("INSERT INTO publications(id) VALUES (?)", [(correct_id,), (other_id,)])
                conn.execute("DROP VIEW publication_claim_mentions")
                conn.execute("""
                    CREATE VIEW publication_claim_mentions AS
                    SELECT DISTINCT publication_id, claim_key FROM publication_claim_observations
                """)

            with closing(open_store(db)) as conn:
                register["publication_reviews"] = [
                    {"publication_id": pub, "status": "reviewed", "note": "Initial review.",
                     "claim_observations": [observation]} for pub in (correct_id, other_id)
                ]
                register_path.write_text(json.dumps(register))
                import_register(conn, register_path)
                register["publication_reviews"] = [
                    {"publication_id": correct_id, "status": "reviewed", "note": "Only April was cited.",
                     "retracted_claim_keys": ["june-payrolls"]}
                ]
                register_path.write_text(json.dumps(register))
                import_register(conn, register_path)
                self.assertEqual(conn.execute("SELECT count(*) FROM publication_claim_observations").fetchone()[0], 2)
                self.assertEqual(conn.execute("SELECT count(*) FROM publication_active_claim_observations").fetchone()[0],
                                 1)
                self.assertEqual([tuple(row) for row in conn.execute("SELECT * FROM publication_claim_mentions")],
                                 [(other_id, "june-payrolls")])

    def test_pdf_and_markdown_same_publication_share_one_passage(self):
        url = "https://example.substack.com/p/report"
        publication = source_identity(url, "substack")[0]
        excerpt = "供應鏈 reported 274.9 million euros of orders."
        with closing(open_store(":memory:")) as conn:
            conn.executemany(
                """INSERT INTO files(id,path,archive,sha256,size,kind,status,active)
                VALUES (?,?,?,?,1,?,'indexed',1)""",
                [(1, "source/a.md", "source", "md_hash", ".md"),
                 (2, "source/a.pdf", "source", "pdf_hash", ".pdf")],
            )
            _markdown(conn, 1, "md_hash", f"# Report\n\nSource: {url}\n\n{excerpt}\n", "substack",
                      "source/a.md", Path.cwd())
            _pdf(conn, 2, "pdf_hash", [excerpt], publication)
            matches = search(conn, "供應鏈 orders", None, 10)["matches"]
            self.assertEqual(len(matches), 1)
            self.assertEqual(matches[0]["location_count"], 2)
            self.assertEqual({row["publication_id"] for row in matches[0]["locations"]}, {publication})
            self.assertEqual(conn.execute("SELECT terms FROM passage_terms LIMIT 1").fetchone()[0], None)

    def test_register_and_weekly_decision_keep_earlier_versions(self):
        with closing(open_store(":memory:")) as conn, tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "record.json"
            for as_of, claim in (("2026-11-26", "new"), ("2026-11-07", "earlier")):
                path.write_text(json.dumps({
                    "schema_version": 1, "as_of_date": as_of, "sources": [],
                    "hypotheses": [{"id": "test", "status": "watch", "claim": claim}],
                }))
                self.assertTrue(import_register(conn, path)["imported"])
                self.assertFalse(import_register(conn, path)["imported"])
            self.assertEqual(packet(conn, "test")["hypothesis"]["claim"], "new")
            self.assertEqual(packet(conn, "test", "2026-11-20")["hypothesis"]["claim"], "earlier")
            decision = {"id": "week-1", "hypothesis_id": "test", "hypothesis_date": "2026-11-26",
                        "published_at": "2026-11-26T10:00:00+08:00",
                        "rank": 1, "probability": None, "reference_price": 10, "action": "wait",
                        "entry_rule": None, "exit_rule": None, "expiry": None}
            path.write_text(json.dumps(decision))
            self.assertTrue(_record_event(conn, "record-decision", path)["inserted"])
            self.assertFalse(_record_event(conn, "record-decision", path)["inserted"])
            with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                conn.execute("UPDATE weekly_decisions SET payload='{}'")
            conn.rollback()
            decision["action"] = "buy"
            path.write_text(json.dumps(decision))
            with self.assertRaisesRegex(ValueError, "immutable record"):
                _record_event(conn, "record-decision", path)

    def test_confirmed_current_claim_comes_due_and_keeps_earlier_findings(self):
        with closing(open_store(":memory:")) as conn, tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "register.json"
            atoms = [
                {"id": "current-margin", "status": "primary_checked", "claim": "Margin remains above 30%."},
                {"id": "historical-margin", "status": "primary_checked", "claim": "First quarter was 33%."},
                {"id": "uncorroborated", "status": "attributed_unverified", "claim": "New deal reported."},
            ]

            def register(day, cases=(), checkpoints=()):
                path.write_text(json.dumps({
                    "schema_version": 1, "as_of_date": day, "sources": [],
                    "hypotheses": list(cases), "claim_rechecks": list(checkpoints),
                }))
                return import_register(conn, path)

            register("2026-11-26", [{"id": "case", "status": "watch", "atoms": atoms}])
            checkpoint = {
                "hypothesis_id": "case", "hypothesis_date": "2026-11-26", "claim_id": "current-margin",
                "checked_at": "2026-11-26T12:00:00+08:00", "recheck_on": "2026-12-05",
                "reason": "Review whether the latest filed margin clears 30%.",
            }
            self.assertEqual(register("2026-11-27", checkpoints=[checkpoint])["added_claim_rechecks"], 1)
            self.assertEqual(import_register(conn, path)["added_claim_rechecks"], 0)
            register("2026-12-01", [{"id": "case", "status": "watch", "atoms": atoms}])
            self.assertEqual([item["claim_id"] for item in claim_rechecks(conn, on="2026-12-04")],
                             ["uncorroborated"])
            untracked = claim_rechecks(conn, on="2026-12-04", include_untracked=True)
            self.assertEqual(untracked[-1]["claim_id"], "historical-margin")
            self.assertEqual(untracked[-1]["reasons"], ["untracked"])
            due = claim_rechecks(conn, on="2026-12-05")[0]
            self.assertEqual((due["claim_id"], due["hypothesis_date"], due["reasons"], due["new_evidence"]),
                             ("current-margin", "2026-12-01", ["due"], []))
            self.assertEqual(due["checkpoint"], checkpoint)

            resolution = {
                "claim_id": due["claim_id"], "claim_digest": due["claim_digest"], "author": "Analyst",
                "topic": "margin", "source_ids": ["report"],
            }
            for id, stamp, outcome in (
                ("old", "2026-11-26T11:00:00+08:00", "confirmed"),
                ("new", "2026-12-05T10:00:00+08:00", "contradicted"),
            ):
                path.write_text(json.dumps({**resolution, "id": id, "observed_at": stamp, "outcome": outcome}))
                _record_event(conn, "record-resolution", path)
            self.assertEqual(claim_rechecks(conn, on="2026-12-05")[0]["latest_resolution"]["outcome"],
                             "contradicted")
            later = {**checkpoint, "hypothesis_date": "2026-12-01", "checked_at": "2026-12-05T10:01:00+08:00",
                     "recheck_on": None}
            register("2026-12-05", checkpoints=[later])
            self.assertEqual([item["claim_id"] for item in claim_rechecks(conn, on="2026-12-06")],
                             ["uncorroborated"])
            self.assertEqual(conn.execute("SELECT count(*) FROM claim_rechecks").fetchone()[0], 2)
            self.assertEqual(conn.execute("SELECT count(*) FROM claim_resolutions").fetchone()[0], 2)
            with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                conn.execute("UPDATE claim_rechecks SET recheck_on=NULL")
            conn.rollback()
            register("2026-12-06", [{"id": "case", "status": "resolved_historical_forecast", "atoms": atoms}])
            self.assertEqual(claim_rechecks(conn, on="2026-12-06", include_untracked=True), [])

    def test_claim_recheck_uses_active_exact_keys_and_deduplicates_evidence_origins(self):
        with closing(open_store(":memory:")) as conn, tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "register.json"
            day = "2026-11-26"

            def upload(hour, *, reviews=(), cases=(), checkpoints=()):
                path.write_text(json.dumps({
                    "schema_version": 1, "as_of_date": day, "sources": [],
                    "hypotheses": list(cases), "claim_rechecks": list(checkpoints),
                    "publication_reviews": list(reviews),
                }))
                with patch("market_analysis.qualitative.store.now", return_value=f"{day}T{hour:02d}:00:00.000000+00:00"):
                    return import_register(conn, path)

            def review(id, origin=None, role=False, key="orders"):
                return {"publication_id": id, "status": "reviewed", "note": "Orders coverage.",
                        "claim_observations": [
                            {"claim_key": key, "origin": role, "evidence_origin_id": origin,
                             "evidence_type": "release", "location": {"path": f"{id}.md", "line": 4}}]}

            ids = ("old", "repeat-old", "original-old", "new", "repeat-new", "retract", "assessed", "unknown",
                   "unrelated")
            with conn:
                conn.executemany("INSERT INTO publications(id) VALUES (?)", [(id,) for id in ids])
            upload(9, reviews=[review("old", "source A")], cases=[{
                "id": "case", "status": "open",
                "atoms": [{"id": "case-orders", "claim": "Orders sustain growth.", "status": "primary_checked"}],
            }])
            checkpoint = {
                "hypothesis_id": "case", "hypothesis_date": day, "claim_id": "case-orders",
                "checked_at": f"{day}T18:30:00+08:00", "recheck_on": None,
                "reason": "Check new comparable filings.", "publication_claim_keys": ["orders"],
            }
            upload(10, checkpoints=[checkpoint])
            upload(11, reviews=[
                review("repeat-old", "source A"), review("original-old", "source A", True),
                review("new", "source B", True), review("repeat-new", "source B"),
                review("retract", "source C", True), review("assessed", "source D", True),
                review("unknown", role="old archive relay"), review("unrelated", "source E", True, "other-orders"),
            ])
            upload(12, reviews=[
                {"publication_id": "retract", "status": "reviewed", "note": "Not orders.",
                 "retracted_claim_keys": ["orders"]},
                {"publication_id": "assessed", "status": "reviewed", "note": "Checked original.",
                 "claim_verifications": [{"claim_key": "orders", "outcome": "confirmed"}]},
            ])
            items = claim_rechecks(conn, on=day)
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["reasons"], ["new_evidence"])
            self.assertEqual([entry["publication_id"] for entry in items[0]["new_evidence"]],
                             ["new", "original-old"])
            self.assertEqual(items[0]["new_evidence"][0]["location"], {"path": "new.md", "line": 4})
            with self.assertRaisesRegex(ValueError, "immutable recheck"):
                upload(13, checkpoints=[{**checkpoint, "reason": "Unexpected overwrite."}])
            upload(14, checkpoints=[{**checkpoint, "checked_at": f"{day}T14:00:00Z"}])
            self.assertEqual(claim_rechecks(conn, on=day), [])
