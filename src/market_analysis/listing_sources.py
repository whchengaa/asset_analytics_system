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
from urllib.request import Request, urlopen
from xml.etree import ElementTree as ET

from .utils import atomic_json

URLS = {
    "nasdaq": "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt",
    "other": "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt",
    "hkex": "https://www.hkex.com.hk/eng/services/trading/securities/securitieslists/ListOfSecurities.xlsx",
}
SOURCES = {"US": ("nasdaq", "other"), "HK": ("hkex",)}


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


def fetch_source(url):
    with urlopen(Request(url, headers={"User-Agent": "market-analysis/1.0"}), timeout=30) as response:
        return response.read()


def atomic_bytes(path, content):
    handle, temp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(content)
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def load_listings(market, root, policy, *, refresh=False, fetch=fetch_source, now=None):
    now = now or datetime.now(timezone.utc)
    rows, provenance = [], []
    for name in SOURCES[market]:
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
                parsed = parse_hk(content) if name == "hkex" else parse_us(content, name)
                if not parsed:
                    raise ValueError(f"Empty directory: {name}")
                digest = hashlib.sha256(content).hexdigest()
                folder.mkdir(parents=True, exist_ok=True)
                asset = folder / (digest + (".xlsx" if name == "hkex" else ".txt"))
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
                else:
                    declarations = [
                        line
                        for line in content.decode("utf-8-sig").splitlines()
                        if line.startswith("File Creation Time")
                    ]
                    meta["source_declared_time"] = declarations[0].split("|")[0] if declarations else None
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
        rows.extend(parse_hk(content) if name == "hkex" else parse_us(content, name))
        provenance.append({**meta, "stale": not fresh})
    return rows, provenance
