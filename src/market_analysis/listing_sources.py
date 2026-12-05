"""Official listing directories. Discovery never calls Yahoo."""

import csv
import hashlib
import io
import json
import re
import os
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
from xml.etree import ElementTree as ET

from .asia_listings import parse_japan, parse_korea_etfs, parse_korea_stocks, parse_taiwan
from .utils import atomic_json

def _sse_directory(stock_type):
    return "https://query.sse.com.cn/sseQuery/commonQuery.do?" + urlencode({
        "sqlId": "COMMON_SSE_CP_GPJCTPZ_GPLB_GP_L", "STOCK_TYPE": stock_type,
        "REG_PROVINCE": "", "CSRC_CODE": "", "STOCK_CODE": "", "COMPANY_STATUS": "",
        "isPagination": "true", "pageHelp.pageSize": 5000, "pageHelp.pageNo": 1,
        "pageHelp.beginPage": 1, "pageHelp.endPage": 1, "pageHelp.cacheSize": 1,
    })


def _szse_directory(tab):
    return f"https://www.szse.cn/api/report/ShowReport?SHOWTYPE=xlsx&CATALOGID=1110&TABKEY=tab{tab}"


URLS = {
    "nasdaq": "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt",
    "other": "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt",
    "hkex": "https://www.hkex.com.hk/eng/services/trading/securities/securitieslists/ListOfSecurities.xlsx",
    "sse_main_a": _sse_directory(1), "sse_main_b": _sse_directory(2), "sse_star": _sse_directory(8),
    "szse_a": _szse_directory(1), "szse_b": _szse_directory(2), "szse_cdr": _szse_directory(3),
    # SSE fund type 00 covers active, passive and exchange-traded money-market ETFs.
    "sse_etfs": "https://query.sse.com.cn/commonSoaQuery.do?" + urlencode({
        "sqlId": "FUND_LIST", "fundType": "00", "subClass": "", "etfApType": "", "pagecache": "false",
        "isPagination": "true", "pageHelp.pageSize": 2000, "pageHelp.pageNo": 1,
        "pageHelp.beginPage": 1, "pageHelp.endPage": 1, "pageHelp.cacheSize": 1,
    }),
    "szse_etfs": "https://www.szse.cn/api/report/ShowReport?SHOWTYPE=xlsx&CATALOGID=1000_lf&TABKEY=tab1&selectJjlb=ETF",
    "twse": "https://isin.twse.com.tw/isin/e_C_public.jsp?strMode=2",
    "tpex": "https://isin.twse.com.tw/isin/e_C_public.jsp?strMode=4",
    "krx_kind": "https://kind.krx.co.kr/corpgeneral/corpList.do?method=download",
    "naver_kr_etfs": "https://finance.naver.com/api/sise/etfItemList.nhn",
    "jpx": "https://www.jpx.co.jp/english/markets/statistics-equities/misc/tvdivq0000001vg2-att/data_e.xlsx",
}
SOURCES = {
    "US": ("nasdaq", "other"), "HK": ("hkex",),
    "SH": ("sse_main_a", "sse_main_b", "sse_star"), "SZ": ("szse_a", "szse_b", "szse_cdr"),
    "TW": ("twse", "tpex"), "KR": ("krx_kind", "naver_kr_etfs"), "JP": ("jpx",),
}
MAINLAND_ETF_SOURCES = {"SH": "sse_etfs", "SZ": "szse_etfs"}
SOURCE_SUFFIXES = {
    "hkex": ".xlsx", "jpx": ".xlsx", "twse": ".html", "tpex": ".html",
    "krx_kind": ".html", "naver_kr_etfs": ".json",
}


def classify_us(name, etf):
    name = name.upper()
    if re.search(r"\bETNS?\b|EXCHANGE TRADED NOTES?|INDEX PLUS TRUST CERTIFICATES", name):
        return "excluded"
    if etf == "Y":
        return "etf"
    if re.search(r"\b(WARRANTS?|RIGHTS?|NOTES?|BONDS?|DEBENTURES?|ETN)\b", name):
        return "excluded"
    if "PREFERRED" in name or "PREFERENCE" in name:
        return "preferred"
    if re.search(r"\b(ADSS?|ADRS?)\b|AMERICAN DEPOSIT[AO]RY SHARES?|DEPOSIT[AO]RY (RECEIPTS|ORDINARY)", name):
        return "adr"
    if "DEPOSITARY SHARES" in name:
        return "preferred"
    common_units = bool(re.search(r"\bCOMMON UNITS\b|\bLIMITED PARTNERSHIP UNITS\b", name))
    if re.search(r"\bUNITS?\b", name) and not common_units:
        return "excluded"
    if "REIT" in name or "REAL ESTATE INVESTMENT TRUST" in name:
        return "reit"
    if common_units or re.search(r"\b(COMMON|ORDINARY|BENEFICIAL|CAPITAL STOCK|REGISTRY SHARES|VOTING SHARES)\b", name):
        return "equity"
    return "unresolved"


def parse_us(content, source):
    reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig")), delimiter="|")
    symbol_key = "Symbol" if source == "nasdaq" else "ACT Symbol"
    if not {symbol_key, "Security Name", "ETF", "Test Issue"} <= set(reader.fieldnames or []):
        raise ValueError(f"Changed {source} listing schema")
    result = []
    for row in reader:
        original = row[symbol_key]
        if original.startswith("File Creation Time") or row["Test Issue"] != "N":
            continue
        symbol = original.replace(".", "-")
        kind = classify_us(row["Security Name"], row["ETF"])
        directory_kind = kind
        unresolved_reason = "classification" if kind == "unresolved" else None
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9\-]*", symbol):
            kind = "unresolved"
            unresolved_reason = "symbol_mapping"
        result.append(
            dict(
                symbol=symbol,
                source_symbol=original,
                name=row["Security Name"],
                market="US",
                kind=kind,
                source=source,
                exchange=row.get("Exchange", "NASDAQ"),
                unresolved_reason=unresolved_reason,
                directory_kind=directory_kind,
            )
        )
    return result


def xlsx_rows(content):
    """Read cell values without Excel or optional workbook dependencies."""
    ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(io.BytesIO(content)) as book:
        strings = []
        if "xl/sharedStrings.xml" in book.namelist():
            strings = [
                "".join(si.itertext())
                for si in ET.fromstring(book.read("xl/sharedStrings.xml")).findall("s:si", ns)
            ]
        sheet = ET.fromstring(book.read("xl/worksheets/sheet1.xml"))
        for row in sheet.findall(".//s:sheetData/s:row", ns):
            values = {}
            for cell in row.findall("s:c", ns):
                col = re.match(r"[A-Z]+", cell.get("r", "A1"))[0]
                value = cell.find("s:v", ns)
                value = value.text if value is not None else ""
                if cell.get("t") == "s" and value:
                    value = strings[int(value)]
                elif cell.get("t") == "inlineStr":
                    value = "".join(cell.itertext())
                values[col] = value or ""
            yield values


def parse_hk(content):
    header, result = None, []
    for row in xlsx_rows(content):
        normal = {col: re.sub(r"\s+", " ", val).strip().lower() for col, val in row.items()}
        if header is None:
            if "stock code" in normal.values() and "category" in normal.values():
                header = {name: col for col, name in normal.items()}
            continue

        def value(name):
            return row.get(header.get(name, ""), "").strip()

        code = value("stock code")
        if not re.fullmatch(r"\d+(?:\.0+)?", code):
            continue
        code = str(int(float(code))).zfill(4)
        category = value("category").upper()
        subcategory = value("sub-category").upper()
        name = value("name of securities") or value("stock name") or code
        if (
            "EXCHANGE TRADED FUNDS" in category + " " + subcategory
            or category == "ETF"
            or subcategory == "ETF"
        ):
            kind = "etf"
        elif "REIT" in category or "REAL ESTATE INVESTMENT TRUST" in category:
            kind = "reit"
        elif category in {"EQUITY SECURITIES", "EQUITIES", "EQUITY"} and "DEPOSITARY RECEIPTS" in subcategory:
            kind = "adr"
        elif category in {"EQUITY SECURITIES", "EQUITIES", "EQUITY"} and (
            "EQUITY SECURITIES" in subcategory or not subcategory
        ):
            kind = "equity"
        elif any(
            v in category + " " + subcategory
            for v in (
                "WARRANT",
                "BOND",
                "DEBT",
                "CBBC",
                "CALLABLE BULL",
                "RIGHT",
                "STRUCTURED",
                "LEVERAGED",
                "INVERSE",
            )
        ):
            kind = "excluded"
        else:
            kind = "unresolved"
        # Nil-paid subscription rights can appear under the broad Equity
        # category. They are separate instruments from the ordinary shares.
        rights = kind in {"equity", "adr", "reit"} and re.search(
            r"(?:\s|-)(?:RTS|RIGHTS)$", name, re.I
        )
        if rights:
            kind = "excluded"
        result.append(
            dict(
                symbol=code + ".HK",
                source_symbol=value("stock code"),
                name=name,
                market="HK",
                kind=kind,
                source="hkex",
                exchange="HKEX",
                currency=value("trading currency"),
                source_category=category,
                source_subcategory=subcategory,
            )
        )
        if rights:
            result[-1]["exclusion_reason"] = "Subscription rights, not ordinary shares or ETF units"
    if header is None:
        raise ValueError("Changed HKEX schema: expected Stock Code and Category")
    return result


def _mainland_row(code, name, source, category, currency, listed_at, *, kind="equity", share_class=None):
    if not re.fullmatch(r"[0-9]{6}", code) or not name or not listed_at:
        raise ValueError(f"Invalid {source} listing: {code!r}, {name!r}, {listed_at!r}")
    market, suffix, exchange = ("SH", ".SS", "SSE") if source.startswith("sse_") else ("SZ", ".SZ", "SZSE")
    row = dict(symbol=code + suffix, source_symbol=code, name=name, market=market, kind=kind,
               source=source, exchange=exchange, source_category=category, currency=currency, listed_at=listed_at)
    if share_class is not None:
        row["share_class"] = share_class
    return row


def _sse_single_page(content, source):
    response = json.loads(content)
    listings = response.get("result")
    page = response.get("pageHelp") or {}
    if (not isinstance(listings, list) or page.get("total") != len(listings)
            or page.get("pageCount") != 1 or page.get("pageNo") != 1):
        raise ValueError(f"Incomplete {source} listing directory")
    return listings


def parse_sse(content, source):
    stock_type, board = {"sse_main_a": ("1", "Main Board"), "sse_main_b": ("2", "Main Board"),
                         "sse_star": ("8", "STAR")}[source]
    result = []
    for row in _sse_single_page(content, source):
        if row["STOCK_TYPE"] != stock_type:
            raise ValueError(f"Unexpected stock type in {source}")
        if row["DELIST_DATE"] not in {"-", "", None}:
            continue
        b_share = source == "sse_main_b"
        code = row["B_STOCK_CODE" if b_share else "A_STOCK_CODE"]
        share_class = "B" if b_share else "CDR" if source == "sse_star" and code.startswith("689") else "A"
        result.append(_mainland_row(code, row["SEC_NAME_CN"], source, board, "USD" if b_share else "CNY",
                                    row["LIST_DATE"], share_class=share_class))
    return result


def parse_szse(content, source):
    share_class, code_key, name_key, date_key = {
        "szse_a": ("A", "A股代码", "A股简称", "A股上市日期"),
        "szse_b": ("B", "B股代码", "B股简称", "B股上市日期"),
        "szse_cdr": ("CDR", "CDR代码", "CDR简称", "上市日期"),
    }[source]
    rows = iter(xlsx_rows(content))
    header = {re.sub(r"\s+", "", value): key for key, value in next(rows, {}).items()}
    if not {"板块", code_key, name_key, date_key} <= header.keys():
        raise ValueError(f"Changed {source} listing schema")
    result = []
    for row in rows:
        code, name, listed_at, board = (row.get(header[key], "").strip()
                                        for key in (code_key, name_key, date_key, "板块"))
        if not any((code, name, listed_at, board)):
            continue
        result.append(_mainland_row(code, name, source, board, "HKD" if share_class == "B" else "CNY",
                                    listed_at, share_class=share_class))
    return result


def parse_sse_etfs(content):
    source = "sse_etfs"
    result = []
    for fund in _sse_single_page(content, source):
        if fund["fundType"] != "00" or fund["etfApType"] not in {"0", "1"} or not fund["subClass"]:
            raise ValueError(f"Unexpected fund type in {source}: {fund['fundCode']}")
        row = _mainland_row(fund["fundCode"], fund["secNameFull"], source, "ETF", "CNY", fund["listingDate"],
                            kind="etf")
        row.update(source_subcategory=fund["subClass"], active=fund["etfApType"] == "1")
        result.append(row)
    return result


def parse_szse_etfs(content):
    source = "szse_etfs"
    columns = ("基金代码", "基金简称", "基金类别", "投资类别", "上市日期")
    rows = iter(xlsx_rows(content))
    header = {re.sub(r"\s+", "", value): key for key, value in next(rows, {}).items()}
    if not set(columns) <= header.keys():
        raise ValueError(f"Changed {source} listing schema")
    result = []
    for row in rows:
        code, name, category, investment_type, listed_at = (row.get(header[key], "").strip() for key in columns)
        if not any((code, name, category, investment_type, listed_at)):
            continue
        if category != "ETF":
            raise ValueError(f"Unexpected fund type in {source}: {code} ({category})")
        listing = _mainland_row(code, name, source, category, "CNY", listed_at, kind="etf")
        listing["source_subcategory"] = investment_type
        result.append(listing)
    return result


def _parse_source(content, name):
    if name == "hkex":
        return parse_hk(content)
    if name == "sse_etfs":
        rows = parse_sse_etfs(content)
    elif name == "szse_etfs":
        rows = parse_szse_etfs(content)
    elif name.startswith("sse_"):
        rows = parse_sse(content, name)
    elif name.startswith("szse_"):
        rows = parse_szse(content, name)
    elif name in {"twse", "tpex"}:
        rows = parse_taiwan(content, name)
    elif name == "krx_kind":
        rows = parse_korea_stocks(content)
    elif name == "naver_kr_etfs":
        rows = parse_korea_etfs(content)
    elif name == "jpx":
        rows = parse_japan(xlsx_rows(content))
    else:
        return parse_us(content, name)
    if len({row["symbol"] for row in rows}) != len(rows):
        raise ValueError(f"Duplicate security codes in {name} listing directory")
    return rows


def fetch_source(url):
    headers = {"User-Agent": "market-analysis/1.0"}
    referer = {"query.sse.com.cn": "https://www.sse.com.cn/", "www.szse.cn": "https://www.szse.cn/"}
    host = urlsplit(url).hostname
    if host in referer:
        headers.update({"Referer": referer[host], "User-Agent": "Mozilla/5.0"})
    elif host in {"isin.twse.com.tw", "kind.krx.co.kr", "finance.naver.com", "www.jpx.co.jp"}:
        headers["User-Agent"] = "Mozilla/5.0"
    with urlopen(Request(url, headers=headers), timeout=60 if host == "isin.twse.com.tw" else 30) as response:
        return response.read()


def atomic_bytes(path, content):
    handle, temp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(content)
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def load_listings(market, root, policy, *, refresh=False, fetch=fetch_source, now=None, asset_types=("equity",)):
    now = now or datetime.now(timezone.utc)
    rows, provenance = [], []
    names = SOURCES[market]
    if market in MAINLAND_ETF_SOURCES:
        if "equity" not in asset_types:
            names = ()
        if "etf" in asset_types:
            names += (MAINLAND_ETF_SOURCES[market],)
    for name in names:
        folder = Path(root) / "sources" / name
        latest = folder / "latest.json"
        meta = json.loads(latest.read_text()) if latest.exists() else None
        fresh = (
            meta
            and (now - datetime.fromisoformat(meta["captured_at"])).total_seconds()
            < policy.refresh_hours * 3600
        )
        if refresh:
            try:
                content = fetch(URLS[name])
                parsed = _parse_source(content, name)
                if not parsed and name != "szse_cdr":
                    raise ValueError(f"Empty directory: {name}")
                digest = hashlib.sha256(content).hexdigest()
                folder.mkdir(parents=True, exist_ok=True)
                suffix = SOURCE_SUFFIXES.get(name, ".xlsx" if name.startswith("szse_")
                                             else ".json" if name.startswith("sse_") else ".txt")
                asset = folder / (digest + suffix)
                if not asset.exists():
                    atomic_bytes(asset, content)
                meta = dict(
                    source=name,
                    url=URLS[name],
                    captured_at=now.isoformat(),
                    sha256=digest,
                    file=asset.name,
                    rows=len(parsed),
                )
                if name == "hkex":
                    declarations = [
                        v for row in xlsx_rows(content) for v in row.values() if "Updated as at" in v
                    ]
                    meta["source_declared_time"] = declarations[0] if declarations else None
                elif name in SOURCES["US"]:
                    declarations = [
                        line
                        for line in content.decode("utf-8-sig").splitlines()
                        if line.startswith("File Creation Time")
                    ]
                    meta["source_declared_time"] = declarations[0].split("|")[0] if declarations else None
                elif name == "jpx":
                    meta["source_declared_time"] = parsed[0]["effective_date"]
                else:
                    meta["source_declared_time"] = None
                atomic_json(folder / (now.strftime("%Y%m%dT%H%M%S%f") + ".json"), meta)
                atomic_json(latest, meta)
                fresh = True
            except Exception as exc:
                if not (meta and policy.allow_stale_sources):
                    raise
                meta = {**meta, "refresh_error": f"{type(exc).__name__}: {exc}"}
        if meta is None or (not fresh and not policy.allow_stale_sources):
            raise ValueError(f"{name} listing snapshot missing/expired; run universe preview --refresh")
        content = (folder / meta["file"]).read_bytes()
        if hashlib.sha256(content).hexdigest() != meta["sha256"]:
            raise ValueError(f"Listing checksum mismatch: {name}")
        rows.extend(_parse_source(content, name))
        provenance.append({**meta, "stale": not fresh})
    return rows, provenance
