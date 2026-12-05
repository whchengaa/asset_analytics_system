import json
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from market_analysis.qualitative.archive_issuer_match import ArchiveIssuerMatcher
from market_analysis.qualitative.archive_resolution import resolve_pending
from market_analysis.qualitative.archive_review import (
    apply_archive_reviews, archive_findings, archive_screen_findings, review_archive,
)
from market_analysis.qualitative.archive_topics import classify_components
from market_analysis.qualitative.store import digest, import_register, open_store


def listing(exchange, symbol, name, issuer, aliases=()):
    return {"listing_id": f"{exchange}:{symbol}", "exchange": exchange, "symbol": symbol,
            "name": name, "issuer_id": issuer, "aliases": list(aliases), "symbol_aliases": []}


LISTINGS = [
    listing("NYSE", "DGX", "Quest Diagnostics Incorporated", "quest"),
    listing("NASDAQ", "NVDA", "NVIDIA Corporation", "nvidia", ("NVIDIA",)),
    listing("NYSE", "TSM", "Taiwan Semiconductor Manufacturing Co", "tsmc", ("TSMC",)),
    listing("TWSE", "2330.TW", "Taiwan Semiconductor Manufacturing", "tsmc", ("台積電",)),
]


class ArchiveFindingReviewTest(unittest.TestCase):
    def test_qualified_symbols_and_company_names(self):
        matcher = ArchiveIssuerMatcher(LISTINGS)
        self.assertEqual(matcher.match("DGX is discussed")[:2], (set(), {"quest"}))
        self.assertEqual(matcher.match("NVIDIA DGX Spark was introduced")[:2], ({"nvidia"}, set()))
        self.assertEqual(matcher.match("NYSE:DGX and 台積電 (2330.TW) raised guidance")[:2],
                         ({"quest", "tsmc"}, set()))
        body = "台積電公布Q3營收超預期，並宣佈每股派發5元股息；另獲法院批准合併。"
        parts = classify_components(body)
        self.assertEqual([topic for _, topic, _ in parts], ["operating_results", "dividend", "regulatory"])
        self.assertEqual("".join(text for text, _, _ in parts), body)

    def test_archive_scope_manual_excerpt_and_screen_filter(self):
        with TemporaryDirectory() as folder, closing(open_store(":memory:")) as conn:
            root = Path(folder)
            source = root / "original.md"
            body = "Quest Diagnostics posted Q3 EPS of $2.4 with $500M of quarterly repurchases."
            uncertain = "DGX is discussed. Figure is a historical snapshot."
            source.write_text(body + "\n" + uncertain + "\n")
            cite = {"path": source.name, "line": 1, "sha256": digest(source.read_bytes())}
            with conn:
                conn.execute("INSERT INTO publications(id,publication_date) VALUES ('article:p','2026-11-30')")
                conn.execute("INSERT INTO publications(id,publication_date) VALUES ('article:empty','2026-11-30')")
                conn.execute("INSERT INTO files VALUES (1,?,'feedly',?,? ,'.md','indexed',NULL,NULL,1)",
                             (source.name, cite["sha256"], source.stat().st_size))
                conn.execute("INSERT INTO appearances VALUES (1,1,'article:p','lines',1,2,'archive_text')")
                conn.execute("INSERT INTO appearances VALUES (2,1,'article:empty','lines',3,3,'archive_text')")
                conn.execute("INSERT INTO review_events VALUES ('article:empty','2026-11-30','no_material_claim','tested')")
            register = root / "review.json"
            register.write_text(json.dumps({
                "schema_version": 1, "as_of_date": "2026-11-30", "sources": [], "hypotheses": [],
                "publication_reviews": [{"publication_id": "article:p", "status": "reviewed",
                                         "note": "Checked article.", "claim_observations": [{
                                             "claim_key": "q3", "claim_kind": "reported_fact", "claim_text": body,
                                             "location": cite, "origin": True, "attributed_to": "issuer",
                                         }, {
                                             "claim_key": "uncertain", "claim_kind": "reported_fact", "claim_text": uncertain,
                                             "location": {**cite, "line": 2}, "origin": True, "attributed_to": "issuer",
                                         }]}],
            }))
            receipt = import_register(conn, register)
            path = "market_analysis.qualitative.archive_issuer_directory.load_archive_issuer_directory"
            with patch(path, return_value=(LISTINGS, {})):
                result = review_archive(conn, "all")
                self.assertFalse(review_archive(conn, "all")["inserted"])
            self.assertEqual(result["publication_coverage"], {"has_observations": 1, "no_material_claim": 1})
            self.assertEqual(result["observations"], 2)
            self.assertFalse(archive_screen_findings(conn, "all", {"quest"}, "2099-12-31"))
            correction = root / "assignments.json"
            correction.write_text(json.dumps({"decisions": [{
                "import_sha": receipt["sha256"], "publication_id": "article:p", "ordinal": 0,
                "body_contains": "Q3 EPS", "excerpt": "$500M of quarterly repurchases",
                "topic": "buyback", "issuer_symbols": ["NYSE:DGX"], "issuer_status": "confirmed",
                "reason": "Exact capital return clause from the same source.",
            }]}))
            self.assertEqual(apply_archive_reviews(conn, "all", correction, root=root)["applied"], 1)
            self.assertEqual(apply_archive_reviews(conn, "all", correction, root=root)["applied"], 0)
            self.assertEqual(len(archive_findings(conn, "all", issuer="NYSE:DGX")), 2)
            self.assertEqual(archive_screen_findings(conn, "all", {"quest"}, "2099-12-31")["quest"][0]["topic"],
                             "buyback")
            closure = resolve_pending(conn, "followup", "all")
            self.assertEqual(closure["scope"], 2)
            self.assertEqual(closure["remaining_in_scope"], 0)
            self.assertEqual(archive_findings(conn, "all", needs_review=True), [])
            collision = archive_findings(conn, "all", issuer_status="no_issuer_assigned")[0]
            self.assertEqual(collision["issuer_ids"], [])
            self.assertEqual(collision["rationale"]["possible_issuer_ids"], ["quest"])
            self.assertEqual(archive_findings(conn, "all", topic="evidence_context")[0]["issuer_ids"], [])
            self.assertTrue(resolve_pending(conn, "followup", "all")["already_completed"])
