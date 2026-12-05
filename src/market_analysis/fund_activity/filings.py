"""SEC tabular archives and complete EDGAR 13F submissions."""

from collections.abc import Iterator
from pathlib import Path
import re
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pandas as pd

ACC = "ACCESSION_NUMBER"
FILING_COLUMNS = [
    "accession",
    "cik",
    "owner",
    "name",
    "period",
    "filed",
    "form",
    "amendment",
    "amendment_no",
    "report_type",
    "confidential",
    "shared",
    "expected",
    "link",
    "available_at",
]
POSITION_COLUMNS = [
    "accession",
    "cusip",
    "issuer",
    "class",
    "units",
    "option",
    "quantity",
    "value_as_filed",
    "discretion",
    "other_manager",
    "symbol",
    "asset_type",
]


def date_string(value):
    if pd.isna(value) or not str(value).strip():
        return ""
    return pd.Timestamp(value).date().isoformat()


def filing_link(cik, accession):
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/{accession}-index.htm"


def tables(archive, name, chunksize=None, usecols=None):
    members = [item for item in archive.namelist() if Path(item).name.upper() == name + ".TSV"]
    if len(members) != 1:
        raise ValueError(f"Expected one {name}.tsv")
    with archive.open(members[0]) as stream:
        data = pd.read_csv(
            stream,
            sep="\t",
            dtype=str,
            keep_default_na=False,
            chunksize=chunksize,
            encoding="utf-8-sig",
            quoting=3,
            usecols=usecols,
        )
        if chunksize:
            yield from data
        else:
            yield data


def columns(data, names, optional=()):
    missing = set(names) - set(optional) - set(data)
    if missing:
        raise ValueError(f"Missing filing fields {sorted(missing)}")
    return data.reindex(columns=names, fill_value="").rename(columns=names).fillna("")


def with_identity(data):
    for col in ("period", "filed"):
        dates = {v: date_string(v) for v in data[col].unique()}
        data[col] = data[col].map(dates)
    if (
        not data.accession.str.fullmatch(r"\d{10}-\d{2}-\d{6}").all()
        or not data.cik.str.fullmatch(r"\d{1,10}").all()
    ):
        raise ValueError("Invalid accession or registrant CIK")
    data["cik"] = data.cik.str.zfill(10)
    data["link"] = [filing_link(c, a) for c, a in zip(data.cik, data.accession)]
    return data.reindex(columns=FILING_COLUMNS, fill_value="").fillna("")


def read_bulk(path, source) -> Iterator:
    with ZipFile(path) as archive:
        filings = next(tables(archive, "SUBMISSION"))
        if source == "sec-13f":
            for name in ("COVERPAGE", "SUMMARYPAGE"):
                filings = filings.merge(
                    next(tables(archive, name)), on=ACC, how="left", validate="one_to_one"
                )
            filings = columns(
                filings,
                {
                    ACC: "accession",
                    "CIK": "cik",
                    "FILINGMANAGER_NAME": "name",
                    "PERIODOFREPORT": "period",
                    "FILING_DATE": "filed",
                    "SUBMISSIONTYPE": "form",
                    "AMENDMENTTYPE": "amendment",
                    "AMENDMENTNO": "amendment_no",
                    "REPORTTYPE": "report_type",
                    "ISCONFIDENTIALOMITTED": "confidential",
                    "OTHERINCLUDEDMANAGERSCOUNT": "shared",
                    "TABLEENTRYTOTAL": "expected",
                },
            )
            filings["owner"] = filings.cik.str.zfill(10)
            yield with_identity(filings)
            for chunk in tables(archive, "INFOTABLE", 120000):
                positions = columns(
                    chunk,
                    {
                        ACC: "accession",
                        "CUSIP": "cusip",
                        "NAMEOFISSUER": "issuer",
                        "TITLEOFCLASS": "class",
                        "SSHPRNAMTTYPE": "units",
                        "PUTCALL": "option",
                        "SSHPRNAMT": "quantity",
                        "VALUE": "value_as_filed",
                        "INVESTMENTDISCRETION": "discretion",
                        "OTHERMANAGER": "other_manager",
                    },
                )
                yield positions.reindex(columns=POSITION_COLUMNS, fill_value="")
        else:
            filings = filings[filings.SUB_TYPE.isin(["NPORT-P", "NPORT-P/A"])]
            for name in ("REGISTRANT", "FUND_REPORTED_INFO"):
                filings = filings.merge(
                    next(tables(archive, name)), on=ACC, how="left", validate="one_to_one"
                )
            miscellaneous = pd.to_numeric(filings["ASSETS_ATTRBT_TO_MISC_SECURITY"], errors="coerce")
            filings = columns(
                filings,
                {
                    ACC: "accession",
                    "CIK": "cik",
                    "SERIES_ID": "owner",
                    "SERIES_NAME": "name",
                    "REPORT_DATE": "period",
                    "FILING_DATE": "filed",
                    "SUB_TYPE": "form",
                },
            )
            filings["confidential"] = miscellaneous.ne(0).map({True: "Y", False: ""})
            filings["owner"] = filings.cik.str.zfill(10) + "/" + filings.owner
            yield with_identity(filings)
            # Retain only the small identifier projection while streaming the wide positions.
            tickers = {}
            for part in tables(archive, "IDENTIFIERS", 120000, ["HOLDING_ID", "IDENTIFIER_TICKER"]):
                known = part[part.IDENTIFIER_TICKER.ne("")].drop_duplicates()
                for key, value in known.itertuples(index=False, name=None):
                    if key in tickers and tickers[key] != value:
                        tickers[key] = ""
                    else:
                        tickers[key] = value
            for chunk in tables(archive, "FUND_REPORTED_HOLDING", 120000):
                positions = columns(
                    chunk,
                    {
                        ACC: "accession",
                        "ISSUER_CUSIP": "cusip",
                        "ISSUER_NAME": "issuer",
                        "ISSUER_TITLE": "class",
                        "UNIT": "units",
                        "BALANCE": "quantity",
                        "CURRENCY_VALUE": "value_as_filed",
                        "ASSET_CAT": "asset_type",
                        "PAYOFF_PROFILE": "discretion",
                    },
                )
                positions["symbol"] = chunk.HOLDING_ID.map(tickers).fillna("")
                yield positions.reindex(columns=POSITION_COLUMNS, fill_value="")


def read_submission(path, source="sec-13f"):
    """Parse both XML documents and reconcile against the SEC header and cover totals."""
    contents = Path(path).read_bytes()
    if not contents.rstrip().endswith(b"</SEC-DOCUMENT>"):
        raise ValueError("Incomplete EDGAR submission")

    def header(key):
        match = re.search(rb"^<" + key.encode() + rb">([^\r\n<]+)", contents, re.M | re.I)
        if match is None:
            match = re.search(
                rb"^\s*" + key.replace("-", " ").encode() + rb":\s*([^\r\n]+)", contents, re.M | re.I
            )
        if match is None:
            raise ValueError(f"Missing EDGAR {key} header")
        return match[1].decode().strip()

    accession = header("ACCESSION-NUMBER")
    form = header("CONFORMED-SUBMISSION-TYPE")
    blocks = re.findall(rb"<XML>\s*(.*?)\s*</XML>", contents, re.S | re.I)
    cover = None
    rows = []
    for block in blocks:
        if b"edgarSubmission" not in block[:550] and b"informationTable" not in block[:550]:
            continue
        root = ET.fromstring(block)
        for node in root.iter():
            node.tag = node.tag.rsplit("}", 1)[-1]
        if root.tag == "edgarSubmission":
            if cover is not None:
                raise ValueError("Multiple submission covers")
            cover = root
        elif root.tag == "informationTable":
            for item in root.findall("infoTable"):
                rows.append(
                    [
                        accession,
                        item.findtext("cusip"),
                        item.findtext("nameOfIssuer"),
                        item.findtext("titleOfClass"),
                        item.findtext("shrsOrPrnAmt/sshPrnamtType"),
                        item.findtext("putCall"),
                        item.findtext("shrsOrPrnAmt/sshPrnamt"),
                        item.findtext("value"),
                        item.findtext("investmentDiscretion"),
                        item.findtext("otherManager"),
                        "",
                        "",
                    ]
                )
    if cover is None:
        raise ValueError("No filing cover in submission")

    def field(tag):
        return cover.findtext(".//" + tag, "").strip()

    filed = header("FILING-DATE") if b"<FILING-DATE>" in contents else header("FILED-AS-OF-DATE")
    accepted = pd.to_datetime(header("ACCEPTANCE-DATETIME"), format="%Y%m%d%H%M%S").tz_localize(
        "America/New_York"
    )
    # After-hours submissions can be disseminated on the next filing day.
    available = (
        accepted.tz_convert("UTC").isoformat()
        if str(accepted.date()) == date_string(filed) and accepted.strftime("%H%M%S") <= "173000"
        else ""
    )
    if source == "sec-nport" and form in {"NPORT-P", "NPORT-P/A"}:
        cik = field("genInfo/regCik")
        series = field("genInfo/seriesId")
        if not series:
            raise ValueError("N-PORT filing lacks a series identifier")
        for item in cover.findall(".//invstOrSec"):
            ticker = item.find("identifiers/ticker")
            rows.append(
                [
                    accession,
                    item.findtext("cusip"),
                    item.findtext("name"),
                    item.findtext("title"),
                    item.findtext("units"),
                    "",
                    item.findtext("balance"),
                    item.findtext("valUSD"),
                    item.findtext("payoffProfile"),
                    "",
                    ticker.get("value", "") if ticker is not None else "",
                    item.findtext("assetCat"),
                ]
            )
        entry = [
            accession,
            cik,
            cik.zfill(10) + "/" + series,
            field("genInfo/seriesName"),
            field("genInfo/repPdDate"),
            filed,
            form,
            "",
            "",
            "",
            "Y" if float(field("assetsAttrMiscSec") or "nan") != 0 else field("isConfidential"),
            "",
            "",
            "",
            available,
        ]
    elif source == "sec-13f" and form in {"13F-HR", "13F-HR/A", "13F-NT", "13F-NT/A"}:
        cik = field("credentials/cik")
        entry = [
            accession,
            cik,
            cik.zfill(10),
            field("filingManager/name"),
            field("reportCalendarOrQuarter"),
            filed,
            form,
            field("amendmentType"),
            field("amendmentNo"),
            field("reportType"),
            field("isConfidentialOmitted"),
            field("otherIncludedManagersCount"),
            field("tableEntryTotal"),
            "",
            available,
        ]
    else:
        raise ValueError(f"Unexpected form {form} for {source}")
    if (
        field("submissionType") != form
        or int(cik) != int(header("CENTRAL-INDEX-KEY"))
        or date_string(entry[4]) != date_string(header("CONFORMED-PERIOD-OF-REPORT"))
    ):
        raise ValueError("EDGAR cover conflicts with submission header")
    yield with_identity(pd.DataFrame([entry], columns=FILING_COLUMNS))
    yield pd.DataFrame(rows, columns=POSITION_COLUMNS).fillna("")
