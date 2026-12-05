from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from market_analysis.qualitative.startup import ArchiveEvidence, _business_scope, _entity, metrics_in
from market_analysis.qualitative.store import digest


class StartupTests(unittest.TestCase):
    def test_numeric_metrics_keep_basis_and_forecasts(self):
        text = ("Revenue (30d): $3.6k\nMRR: $3.1k/mo\nOver 1,700 paying customers\n"
                "The startup is raising US$2M in funding\nThe team trained 30,000 students and works with 39 healthcare systems.")
        observations = {row["metric"]: row for _, _, row in metrics_in(text)}
        self.assertEqual(float(observations["revenue_30d"]["value"]), 3600)
        self.assertEqual(observations["revenue_30d"]["reporting_period"], "trailing_30_days")
        self.assertEqual(observations["mrr"]["reporting_period"], "per_month")
        self.assertIsNone(observations["mrr"]["currency"])
        self.assertEqual(observations["paying_customers"]["value"], "1700")
        self.assertEqual(observations["funding"]["currency"], "USD")
        self.assertEqual(observations["funding"]["value_status"], "planned_or_forecast")
        self.assertEqual(observations["trainees"]["value"], "30000")
        self.assertEqual(observations["customer_organizations"]["value"], "39")

    def test_archive_citation_matches_unicode_line_boundaries(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            raw = "header\u2028first claim\nMRR: $3k\n".encode()
            (root / "capture.md").write_bytes(raw)
            citation = {"path": "capture.md", "sha256": digest(raw), "line": 3}
            self.assertEqual(ArchiveEvidence(root).text(citation), "MRR: $3k")

    def test_truncated_marketplace_link_does_not_assign_slug(self):
        name, identity, url = _entity("Example App is now listed for sale\nhttps://\ntrustmrr.com/startup/exam\nple-app\n…")
        self.assertEqual(name, "Example App")
        self.assertIsNone(url)
        self.assertFalse(identity.startswith("startup:trustmrr:"))

    def test_investment_fund_size_is_not_startup_funding(self):
        self.assertEqual(metrics_in("Standard Capital is a $425M Series A fund."), [])

    def test_scope_uses_each_statement_in_a_mixed_post(self):
        founder = "Our bootstrapped app now has $20K MRR."
        listed = "Example Corp (NASDAQ: EXM) reported $75M revenue."
        venture = "We raised a $5M Series A."
        unclear = "This SaaS has 2,000 customers."
        body = "\n".join((founder, listed, venture, unclear))
        for statement, expected in ((founder, "startup_or_small_business"), (listed, "other_topic"),
                                    (venture, "venture_financing"), (unclear, "needs_context")):
            with self.subTest(statement=statement):
                metric = metrics_in(statement)[0][2]
                self.assertEqual(_business_scope(statement, body, metric, None)[0], expected)

    def test_marketplace_listing_does_not_supply_scope_for_another_company(self):
        company = "Another business reported $3M revenue."
        listing = "Example App is now listed for sale\nhttps://trustmrr.com/startup/example-app"
        metric = metrics_in(company)[0][2]
        self.assertEqual(_business_scope(company, listing + "\n" + company, metric, "startup:trustmrr:example-app")[0],
                         "needs_context")


class ArchiveAvailabilityTests(unittest.TestCase):
    def test_exact_revisions_publications_retractions_and_approved_ocr(self):
        import json
        from unittest.mock import patch
        from market_analysis.qualitative.archive import _appearance, _current_file, _publication
        from market_analysis.qualitative.startup import ARCHIVE, extract_archive, verify_archive
        from market_analysis.qualitative.store import import_register, open_store

        with TemporaryDirectory() as work:
            root = Path(work)
            folder = root / ARCHIVE
            (folder / "images").mkdir(parents=True)
            (folder / "data").mkdir()
            conn = open_store(root / "research.sqlite3")
            self.addCleanup(conn.close)
            for run, day in [(1,"01"), (2,"03")]:
                stamp = f"2026-01-{day}T12:00:00+00:00"
                conn.execute("INSERT INTO archive_runs VALUES (?,?,?,NULL)", (run,stamp,stamp))

            def save(name, value, run=1):
                path = folder / name
                data = (value if isinstance(value,str) else json.dumps(value)).encode()
                path.write_bytes(data)
                return _current_file(conn, run, path.relative_to(root).as_posix(), ARCHIVE,
                                     digest(data), len(data), path.suffix, "indexed", None)

            def post(number, stamp, text):
                return (f"## #{number}\nDatetime: {stamp}\nURL: https://x.com/a/status/{number}\n"
                        f"Post Text:\n```text\n{text}\n```\nCapture status: verified.\nQuote capture status: verified_none\n")

            early = "2026-01-01T00:00:00+00:00"
            late = "2026-02-10T00:00:00+00:00"
            image = folder / "images/a.png"
            image.write_bytes(b"fixture")
            save("data/ocr_reviewed_1.json", {"images":{"images/a.png":{"text":"MRR: $999M","publication_text":"MRR: $400",
                "reviewed":True,"status":"recognized","sha256":digest(image.read_bytes())}}})
            file_id = save("batch.md", post(1,early,"MRR: $100") + "![image](images/a.png)\n" + post(2,late,"MRR: $200"))
            _publication(conn,"x:1","https://x.com/a/status/1",None,None,early)
            _publication(conn,"x:2","https://x.com/a/status/2",None,None,late)
            _appearance(conn,file_id,"x:1","lines",1,9,"archive_text")
            _appearance(conn,file_id,"x:2","lines",10,20,"archive_text")
            future_id = save("late-edit.md",post(3,early,"MRR: $500"),run=2)
            _publication(conn,"x:3","https://x.com/a/status/3",None,None,early)
            _appearance(conn,future_id,"x:3","lines",1,9,"archive_text")
            reg = extract_archive(conn,root,"2026-01-01")
            self.assertEqual([r["publication_id"] for r in reg["publication_reviews"]],["x:1"])
            obs = reg["publication_reviews"][0]["claim_observations"]
            self.assertEqual({o["business_metric"]["value"] for o in obs},{"100","400"})
            self.assertTrue(any(o["location"].get("json_pointer","").endswith("/publication_text") for o in obs))
            self.assertEqual(reg["availability"]["excluded"],{"revision_late_or_unknown":1,"publication_late_or_undated":1})
            conn.commit()
            register = root / "reg.json"
            register.write_text(json.dumps(reg))
            with patch("market_analysis.qualitative.store.now",return_value="2026-01-01T20:00:00.000000+00:00"):
                import_register(conn,register)
            self.assertEqual(len(verify_archive(conn,root,"2025-12-31",[])["publication_reviews"]),0)
            withdrawals = {**reg, "publication_reviews": [{**reg["publication_reviews"][0], "claim_observations": [],
                                                        "retracted_claim_keys": [o["claim_key"] for o in obs]}]}
            register.write_text(json.dumps(withdrawals))
            with patch("market_analysis.qualitative.store.now",return_value="2026-01-02T01:00:00.000000+00:00"):
                import_register(conn,register)
            verified = verify_archive(conn,root,"2026-01-01",[])
            self.assertEqual(len(verified["publication_reviews"][0]["claim_verifications"]),2)
            self.assertEqual(verified["startup_verification"].get("reviewed_attachment_checked"),1)
            self.assertEqual(verify_archive(conn,root,"2026-01-02",[])["publication_reviews"],[])

    def test_post_quote_and_reddit_detail_match_index_and_evidence_locators(self):
        from market_analysis.qualitative.archive import _capture
        from source_ingestion.evidence import social_record
        row = {"url":"https://x.com/a/status/123","mainText":"preview", "fullText":"full status with $200 MRR",
               "raw":"older raw body","quoteUrl":"https://x.com/b/status/456","quoteText":"short","fullQuoteText":"longer quoted text"}
        indexed = _capture([row],"twitter")
        normalized = social_record(row,"twitter")
        self.assertEqual([(r[5],r[6]) for r in indexed],[("/0/fullText",normalized["text"]),
                                                         ("/0/fullQuoteText",normalized["quote"]["text"])])
        reddit = {"url":"https://reddit.com/r/test/comments/abc/story","text":"preview","verified":True,
                  "detail":{"text":"full Reddit evidence"}}
        self.assertEqual(_capture({"posts":[reddit]},"reddit")[0][5:7],("/posts/0/detail/text","full Reddit evidence"))
