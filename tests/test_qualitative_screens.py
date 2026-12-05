import json
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from market_analysis.qualitative.findings import (
    IssuerMatcher, automate_findings, finding_queue, findings_for_report, manual_finding_review,
)
from market_analysis.qualitative.screen_snapshots import capture_snapshot, select_screen
from market_analysis.qualitative.store import import_register, open_store


def _listing(symbol, company, issuer=None, exchange="NASDAQ", aliases=()):
    return {"listing_id": f"{exchange}:{symbol}", "symbol": symbol, "name": company,
            "issuer_id": issuer or company, "exchange": exchange, "aliases": list(aliases)}


class QualitativeScreensTest(unittest.TestCase):
    def setUp(self):
        self.listings = [
            _listing("DGX", "Quest Diagnostics Incorporated", "quest", "NYSE"),
            _listing("NVDA", "NVIDIA Corporation", "nvidia"),
            _listing("GOOG", "Alphabet Class C", "alphabet", aliases=("Google",)),
            _listing("GOOGL", "Alphabet Class A", "alphabet", aliases=("Google",)),
        ]

    def _snapshot(self, conn, snapshot_id="example"):
        ids = [row["listing_id"] for row in self.listings]
        members = lambda choices: [{"listing_id": ids[i]} for i in choices]
        return capture_snapshot(conn, {
            "id": snapshot_id, "report_date": "2026-11-30", "research_cutoff": "2027-01-01T01:48:00+00:00",
            "listings": self.listings,
            "screens": [
                {"id": "a", "effective_date": "2026-11-30", "source": {}, "members": members([0, 1, 2, 3])},
                {"id": "b", "effective_date": "2026-11-27", "source": {}, "members": members([0, 1, 2])},
                {"id": "c", "effective_date": "2026-11-24", "source": {}, "members": members([1, 2, 3])},
            ],
            "ranking_snapshots": [{"rows": [
                {"listing_id": ids[i], "sector": "Technology" if i else "Healthcare",
                 "market_cap_usd": float(i + 1), "cap_source": "test fixture"} for i in range(4)
            ]}],
        })

    def test_screen_intersection_and_frozen_dates(self):
        with closing(open_store(":memory:")) as conn:
            self.assertTrue(self._snapshot(conn))
            self.assertFalse(self._snapshot(conn))
            plan = select_screen(conn, "example", ["a", "b"])
            self.assertEqual([r["symbol"] for r in plan["listings"]], ["DGX", "GOOG", "NVDA"])
            self.assertEqual([s["effective_date"] for s in plan["screens"]], ["2026-11-30", "2026-11-27"])
            plan = select_screen(conn, "example", ["a", "b", "c"])
            self.assertEqual([r["symbol"] for r in plan["listings"]], ["GOOG", "NVDA"])

    def test_issuer_and_share_class_context(self):
        matcher = IssuerMatcher(self.listings)
        self.assertEqual(matcher.match("DGX stock moved")[:2], ([], ["quest"]))
        self.assertEqual(matcher.match("NVIDIA DGX Spark deliveries")[:2], (["nvidia"], []))
        self.assertEqual(matcher.match("NYSE:DGX announces a buyback")[:2], (["quest"], []))
        self.assertEqual(matcher.match("Google and NVIDIA announced a partnership")[:2], (["alphabet", "nvidia"], []))
        self.assertEqual(matcher.match("$GOOG and $GOOGL")[:2], (["alphabet"], []))

    def test_retracted_and_mixed_release_with_capital_return(self):
        with closing(open_store(":memory:")) as conn, TemporaryDirectory() as folder:
            self._snapshot(conn)
            publication = "article:example.org/catalyst"
            conn.execute("INSERT INTO publications(id,url,publication_date) VALUES (?,?,?)",
                         (publication, "https://example.org/catalyst", "2026-11-29"))
            conn.commit()
            path = Path(folder) / "register.json"

            def save(claims, withdrawn=()):
                obs = [{"claim_key": key, "claim_text": text, "claim_kind": "reported_fact",
                        "attributed_to": "Company", "origin": True,
                        "location": {"path": "sources/a.md", "line": 10}} for key, text in claims]
                payload = {"schema_version": 1, "as_of_date": "2026-11-30", "sources": [], "hypotheses": [],
                           "publication_reviews": [{"publication_id": publication, "status": "reviewed",
                                                    "note": "Checked archived wording.",
                                                    "claim_observations": obs, "retracted_claim_keys": withdrawn}]}
                path.write_text(json.dumps(payload))
                self.assertTrue(import_register(conn, path)["imported"])
                self.assertFalse(import_register(conn, path)["imported"])

            save([("incorrect", "Quest Diagnostics authorized a $2B share repurchase.")])
            save([("mixed", "Quest Diagnostics reported Q3 revenue of $2.4B and authorized a $1B share repurchase."),
                  ("regulatory", "Quest Diagnostics reported quarterly revenue and received FDA approval for a new test."),
                  ("ambiguity", "DGX is under review.")], ["incorrect"])
            rows = conn.execute("SELECT claim_key FROM publication_active_claim_observations ORDER BY claim_key")
            self.assertEqual([r["claim_key"] for r in rows], ["ambiguity", "mixed", "regulatory"])
            automate_findings(conn, "example", self.listings, "2026-11-01")
            self.assertEqual(automate_findings(conn, "example", self.listings, "2026-11-01"), {})
            result = findings_for_report(conn, "example")["quest"]
            self.assertEqual([item["topic"] for item in result], ["buyback", "regulatory"])
            self.assertEqual((result[0]["topic"], result[0]["location"]["line"]), ("buyback", 10))
            self.assertIn("$1B", result[0]["text"])
            self.assertNotIn("revenue", result[0]["text"])
            self.assertEqual(result[1]["text"], "received FDA approval for a new test.")
            pending = finding_queue(conn, "example", 10)
            self.assertEqual(len(pending), 1)
            self._snapshot(conn, "another")
            automate_findings(conn, "another", self.listings, "2026-11-01")
            manual_finding_review(conn, "example", {
                **pending[0], "topic": "market", "issuer_ids": ["quest"],
                "reason": "The attached listing reference identifies Quest Diagnostics.",
            })
            automate_findings(conn, "another", self.listings, "2026-11-01")
            self.assertEqual(finding_queue(conn, "another", 10), [])
            self.assertEqual(findings_for_report(conn, "another")["quest"], findings_for_report(conn, "example")["quest"])
