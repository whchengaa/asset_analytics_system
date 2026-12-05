import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import pandas as pd

from market_analysis.assets import sha256
from market_analysis.fund_activity.analysis import (
    compare,
    comparison_sessions,
    effective_book,
    filing_rows,
    security_map,
    split_factor,
)
from market_analysis.fund_activity.filings import (
    ACC,
    FILING_COLUMNS,
    POSITION_COLUMNS,
    read_bulk,
)
from market_analysis.fund_activity.issuers import daily_frames, daily_view
from market_analysis.fund_activity.store import audit, commit, receipts
from market_analysis.fund_activity.update import bulk_file, index_records
from source_ingestion.fund_files import capture


class FundActivityTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name)
        self.root = self.project / "data/fund_activity"
        self.cutoff = pd.Timestamp("2025-02-25T15:00Z")
        self.mapping = self.project / "map.csv"
        self.mapping.write_text(
            "cusip,symbol,valid_from,valid_through,available_at,source_url\n"
            "123456789,ABC,2024-01-01,2025-01-01,2024-01-02T00:00Z,https://example.org/map\n"
        )

    def save(self, source, filings, positions):
        payload = self.project / "source.txt"
        payload.write_text(json.dumps([filings, positions]))
        raw, receipt = capture(self.root / "raw", payload)
        return commit(
            self.root,
            source,
            raw,
            receipt,
            iter([pd.DataFrame(filings), pd.DataFrame(positions, columns=POSITION_COLUMNS)]),
        )

    def add_filing(self, accession, period, day, qty, **extra):
        row = dict.fromkeys(FILING_COLUMNS, "")
        row.update(
            accession=accession,
            cik="0000000001",
            owner="0000000001",
            name="Test manager",
            period=period,
            filed=day[:10],
            available_at=day,
            form="13F-HR",
            report_type="13F HOLDINGS REPORT",
            shared="0",
            expected="1",
            link="https://example.org/" + accession,
        )
        row.update(extra)
        position = [
            accession,
            "123456789",
            "Test issuer",
            "COM",
            "SH",
            "",
            str(qty),
            "123",
            "SOLE",
            "",
            "",
            "",
        ]
        self.save("sec-13f", [row], [position])

    def set_prices(self, symbol, start, end, split=1):
        base = self.project / "data/market_cache/yahoo/daily/parquet"
        base.mkdir(parents=True, exist_ok=True)
        dates = comparison_sessions(start, end)
        frame = pd.DataFrame({"Stock Splits": [0.0] * len(dates)}, index=dates)
        frame.iloc[0, 0] = split
        path = base / (symbol + ".parquet")
        frame.to_parquet(path)
        path.with_suffix(".json").write_text(
            json.dumps(
                dict(sha256=sha256(path), market="US", symbol=symbol, observed_at="2025-01-02T12:00Z")
            )
        )
        return path

    def comparison(self, as_of=None):
        return compare(
            self.project,
            "sec-13f",
            "2024Q4",
            symbols={"ABC"},
            as_of=as_of or self.cutoff,
            manual=self.mapping,
        )

    def test_amendment_cutoff_and_split_only_change(self):
        self.set_prices("ABC", "2024-09-30", "2024-12-31", 2)
        self.add_filing("old", "2024-09-30", "2024-11-01T15:00Z", 100)
        self.add_filing("current", "2024-12-31", "2025-02-10T15:00Z", 200)
        self.add_filing(
            "amend",
            "2024-12-31",
            "2025-02-21T15:00Z",
            150,
            form="13F-HR/A",
            amendment="RESTATEMENT",
            amendment_no="1",
        )
        early = self.comparison("2025-02-20T00:00Z").changes.iloc[0]
        self.assertEqual((early.activity, early.change_shares), ("unchanged", 0))
        latest = self.comparison().changes.iloc[0]
        self.assertEqual((latest.activity, latest.change_shares), ("reduced", -50))
        self.assertTrue(latest.current_filings.endswith("/amend"))

    def test_missing_quarter_and_counts_never_imply_exit(self):
        self.add_filing("old", "2024-09-30", "2024-11-01T15:00Z", 100)
        self.assertTrue(self.comparison().changes.empty)
        self.assertIn("missing", self.comparison().gaps.reason.iloc[0])
        self.add_filing("bad", "2024-12-31", "2025-02-10T15:00Z", 1, expected="3")
        self.assertIn("count mismatch", self.comparison().gaps.reason.iloc[0])

    def test_supplement_confidential_notice_and_shared(self):
        self.add_filing("current", "2024-12-31", "2025-02-10T15:00Z", 2)
        self.add_filing(
            "extra",
            "2024-12-31",
            "2025-02-11T15:00Z",
            4,
            form="13F-HR/A",
            amendment="NEW HOLDINGS",
            amendment_no="1",
        )
        rows = filing_rows(self.root, "sec-13f", self.cutoff)
        self.assertEqual(len(effective_book(rows, "sec-13f")[0]), 2)
        for column, value, reason in [
            ("form", "13F-NT", "notice"),
            ("confidential", "Y", "confidential"),
            ("shared", "1", "shared"),
        ]:
            self.assertIn(reason, effective_book(rows.assign(**{column: value}), "sec-13f")[1])

    def test_conflicting_duplicate_and_filing_date_only(self):
        self.add_filing("old", "2024-09-30", "2024-11-01T15:00Z", 100)
        for quantity in [1, 2]:
            self.add_filing("new", "2024-12-31", "2025-02-07T15:00Z", quantity, available_at="")
        self.assertEqual(len(filing_rows(self.root, "sec-13f", pd.Timestamp("2025-02-10T14:29Z"))), 1)
        self.assertIn("conflicting", self.comparison().gaps.reason.iloc[0])

    def test_unverified_split_and_weekend(self):
        path = self.set_prices("ABC", "2024-12-26", "2024-12-29", 2)
        self.assertEqual(split_factor(self.project, "ABC", "2024-12-26", "2024-12-29", self.cutoff)[0], 2)
        self.assertIsNone(split_factor(self.project, "ABC", "2024-12-24", "2024-12-29", self.cutoff)[0])
        self.assertIsNone(
            split_factor(self.project, "ABC", "2024-12-26", "2024-12-29", pd.Timestamp("2025-01-01T00:00Z"))[
                0
            ]
        )
        path.write_bytes(b"damaged alias")
        self.assertIsNone(split_factor(self.project, "ABC", "2024-12-26", "2024-12-29", self.cutoff)[0])

    def test_mapping_evidence_conflicts(self):
        with self.mapping.open("a") as stream:
            stream.write("123456780,ABC,2024-01-01,2025-01-01,2024-08-01T00:00Z,https://example.org/class\n")
        dates = ["2024-06-30"]
        self.assertTrue(security_map(self.root, dates, pd.Timestamp("2024-07-01T00:00Z"), self.mapping)[0])
        self.assertFalse(security_map(self.root, dates, self.cutoff, self.mapping)[0])

    def test_atomic_replay_and_failed_batch(self):
        self.add_filing("record", "2024-09-30", "2024-11-01T15:00Z", 100)
        record = receipts(self.root)[0]
        self.add_filing("record", "2024-09-30", "2024-11-01T15:00Z", 100)
        self.assertEqual(receipts(self.root), [record])
        self.assertEqual(audit(self.root)["errors"], [])
        bad = self.project / "incomplete.txt"
        bad.write_bytes(b"<SEC-DOCUMENT>")
        raw, receipt = capture(self.root / "raw", bad)
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            commit(self.root, "sec-13f", raw, receipt)
        self.assertEqual(receipts(self.root), [record])

    def test_nport_bulk_identity_does_not_duplicate_positions(self):
        path = self.project / "nport.zip"
        accession = "0000000001-24-000123"
        with ZipFile(path, "w") as archive:

            def table(name, header, data):
                archive.writestr(
                    name + ".tsv", "\t".join(header) + "\n" + "\n".join("\t".join(row) for row in data) + "\n"
                )

            table(
                "SUBMISSION",
                [ACC, "SUB_TYPE", "FILING_DATE", "REPORT_DATE"],
                [[accession, "NPORT-P", "2024-11-29", "2024-09-30"]],
            )
            table("REGISTRANT", [ACC, "CIK"], [[accession, "1"]])
            table(
                "FUND_REPORTED_INFO",
                [ACC, "SERIES_ID", "SERIES_NAME", "ASSETS_ATTRBT_TO_MISC_SECURITY"],
                [[accession, "S1", "Index Fund", "0"]],
            )
            table(
                "IDENTIFIERS",
                ["HOLDING_ID", "IDENTIFIER_TICKER"],
                [["101", "ABC"], ["101", ""], ["102", "ABC"], ["102", "XYZ"]],
            )
            header = [
                ACC,
                "HOLDING_ID",
                "ISSUER_CUSIP",
                "ISSUER_NAME",
                "ISSUER_TITLE",
                "UNIT",
                "BALANCE",
                "CURRENCY_VALUE",
                "ASSET_CAT",
                "PAYOFF_PROFILE",
            ]
            table(
                "FUND_REPORTED_HOLDING",
                header,
                [
                    [accession, key, "123456789", "Test", "Class A", "NS", "2", "20", "EC", "Long"]
                    for key in ["101", "102"]
                ],
            )
        filing, positions = list(read_bulk(path, "sec-nport"))
        self.assertEqual(filing.owner.tolist(), ["0000000001/S1"])
        self.assertEqual(positions.symbol.tolist(), ["ABC", ""])
        self.assertEqual(positions.quantity.tolist(), ["2", "2"])

    def test_index_selection_and_bulk_filename(self):
        self.assertEqual(bulk_file("sec-13f", pd.Period("2026Q2")), "01jun2026-31aug2026_form13f.zip")
        idx = self.project / "master.idx"
        idx.write_text(
            "CIK|Company Name|Form Type|Date Filed|Filename\n1|manager|13F-HR/A|2025-02-10|edgar/data/1/filing.txt\n1|manager|10-Q|2025-02-10|edgar/data/1/other.txt\n"
        )
        self.assertEqual(
            list(index_records(idx, "sec-13f", "2025-01-01", "2025-02-25", {"0000000001"})),
            ["edgar/data/1/filing.txt"],
        )

    def test_ishares_changes_ignore_pure_creations_and_flag_gaps(self):
        for date, qty, outstanding in [
            ("2025-02-20", 10, 100),
            ("2025-02-21", 30, 300),
            ("2025-02-25", 40, 400),
        ]:
            path = self.project / "daily.csv"
            path.write_text(
                f"Index ETF\nFund Holdings as of,{date}\nShares Outstanding,{outstanding}\n\n"
                f"Ticker,Name,CUSIP,Asset Class,Quantity,Market Value\nABC,Test,123456789,Equity,{qty},100\n"
            )
            raw, receipt = capture(self.root / "raw", path)
            receipt["retrieved_at"] = date + "T22:00:00Z"
            commit(self.root, "ishares", raw, receipt, daily_frames(raw, "ishares", "ETF", receipt))
        with patch("market_analysis.fund_activity.analysis.split_factor", return_value=(1, "hash")):
            view = daily_view(self.root, "ishares", self.cutoff, day="2025-02-21")
        self.assertEqual(view["changes"][0]["change_shares"], 20)
        self.assertEqual(view["changes"][0]["change_per_etf_share"], 0)
        later = daily_view(self.root, "ishares", pd.Timestamp("2025-02-25T22:00Z"))
        self.assertEqual(later["changes"], [])
        self.assertIn("2025-02-24", later["missing_source_dates"])

    def test_13f_bulk_joins_rows_by_accession(self):
        archive_path = self.project / "13f.zip"
        original = "0000000001-25-000001"
        notice = "0000000002-25-000001"
        tables = {
            "SUBMISSION": (
                [ACC, "CIK", "PERIODOFREPORT", "FILING_DATE", "SUBMISSIONTYPE"],
                [
                    [original, "1", "31-DEC-2024", "14-FEB-2025", "13F-HR"],
                    [notice, "2", "31-DEC-2024", "14-FEB-2025", "13F-NT"],
                ],
            ),
            "COVERPAGE": (
                [ACC, "FILINGMANAGER_NAME", "AMENDMENTNO", "AMENDMENTTYPE", "REPORTTYPE"],
                [
                    [notice, "Second", "", "", "13F NOTICE"],
                    [original, "First", "", "", "13F HOLDINGS REPORT"],
                ],
            ),
            "SUMMARYPAGE": (
                [ACC, "ISCONFIDENTIALOMITTED", "OTHERINCLUDEDMANAGERSCOUNT", "TABLEENTRYTOTAL"],
                [[original, "N", "0", "1"]],
            ),
            "INFOTABLE": (
                [
                    ACC,
                    "CUSIP",
                    "NAMEOFISSUER",
                    "TITLEOFCLASS",
                    "SSHPRNAMTTYPE",
                    "PUTCALL",
                    "SSHPRNAMT",
                    "VALUE",
                    "INVESTMENTDISCRETION",
                    "OTHERMANAGER",
                ],
                [[original, "123456789", "Example", "Common", "SH", "", "7", "70", "SOLE", ""]],
            ),
        }
        with ZipFile(archive_path, "w") as archive:
            for name, (cols, rows) in tables.items():
                archive.writestr(
                    name + ".tsv", pd.DataFrame(rows, columns=cols).to_csv(sep="\t", index=False)
                )
        raw, receipt = capture(self.root / "raw", archive_path)
        commit(self.root, "sec-13f", raw, receipt)
        entries = filing_rows(self.root, "sec-13f", self.cutoff).set_index("accession")
        self.assertEqual(entries.loc[original, "rows"], 1)
        self.assertEqual(entries.loc[notice, "rows"], 0)
        self.assertEqual(entries.loc[original, "period"], "2024-12-31")
        self.assertEqual(entries.loc[notice, "name"], "Second")

    def test_shared_row_outside_watchlist_excludes_manager(self):
        self.add_filing("original", "2024-09-30", "2024-11-01T15:00Z", 1)
        row = dict.fromkeys(FILING_COLUMNS, "")
        row.update(
            accession="another",
            owner="0000000001",
            name="Test manager",
            period="2024-12-31",
            filed="2025-02-10",
            available_at="2025-02-10T15:00Z",
            form="13F-HR",
            report_type="13F HOLDINGS REPORT",
            shared="0",
            expected="2",
        )
        positions = [
            ["another", c, "Name", "COM", "SH", "", "1", "42", d, "", "", ""]
            for c, d in [("123456789", "SOLE"), ("123456788", "DFND")]
        ]
        self.save("sec-13f", [row], positions)
        self.assertTrue(self.comparison().changes.empty)
        self.assertIn("shared", self.comparison().gaps.reason.iloc[0])

    def test_unlisted_bulk_falls_back_to_index(self):
        from market_analysis.cli import build_parser
        from market_analysis.fund_activity.update import run_update
        from source_ingestion.fund_files import archive_links

        catalog = self.project / "catalog.html"
        catalog.write_text(
            '<a href="/files/past/01jun2026-31aug2026_form13f.zip">ZIP</a>'
            '<a href="https://other.example/untrusted.zip">other</a>'
        )
        url = "https://www.sec.gov/data-research/sec-markets-data/form-13f-data-sets"
        self.assertEqual(list(archive_links(catalog, url)), ["01jun2026-31aug2026_form13f.zip"])
        index = self.project / "index.txt"
        index.write_text(
            "CIK|Company Name|Form Type|Date Filed|Filename\n123|Issuer|10-Q|2026-11-11|edgar/data/123/file.txt\n"
        )
        config = self.project / "config"
        config.mkdir()
        (config / "sources.toml").write_text(
            f'[fund_activity.sec-13f]\ncatalog="{url}"\n'
            'index="https://www.sec.gov/Archives/edgar/full-index/"\narchives="https://www.sec.gov/Archives/"\n'
        )
        observed = []

        def fake_capture(folder, location, **kwargs):
            observed.append(location)
            return (catalog if location == url else index), {"url": location}

        cmd = build_parser().parse_args(
            ["fund-activity", "update", "--source", "sec-13f", "--from-quarter", "2026Q3"]
        )
        with (
            patch("market_analysis.fund_activity.update.capture", side_effect=fake_capture),
            patch(
                "market_analysis.fund_activity.update.utc_timestamp",
                return_value=pd.Timestamp("2026-12-03T00:00Z"),
            ),
        ):
            run = run_update(cmd, self.project)
        self.assertFalse(run["errors"])
        self.assertEqual(
            observed,
            [
                url,
                "https://www.sec.gov/Archives/edgar/full-index/2026/QTR3/master.idx",
                "https://www.sec.gov/Archives/edgar/full-index/2026/QTR4/master.idx",
            ],
        )
