"""Recover the November 30 published U.S. screen snapshot from its frozen artifacts."""

import json
from pathlib import Path
import re

from pypdf import PdfReader

from ..calendars import utc_timestamp
from ..publications import archived_publication
from ..discovery.inputs import available_profiles, link_issuers
from ..discovery.settings import load_settings
from .screen_snapshots import listing_key
from .store import digest

SNAPSHOT_ID = "us-stock-screens-2026-11-30"
RANKED_BOOKS = {
    "ath": "2026-11-30_us_all_time_highs_and_rising_ma_by_sector.pdf",
    "week": "2026-11-30_us_52_week_highs_and_rising_ma_by_sector.pdf",
}
EXCHANGE_CODES = {"N": "NYSE", "P": "NYSEARCA", "A": "NYSEAMERICAN", "Z": "CBOE", "V": "IEX",
                  "Q": "NASDAQ", "G": "NASDAQ", "S": "NASDAQ", "NASDAQ": "NASDAQ"}
SHARE_CLASS = re.compile(r"\s+(?:Common Stock|Ordinary Shares)(?:\s+.*)?$", re.I)
RANK_ROW = re.compile(r"(?m)^(\d{1,2})\n([A-Z][A-Z0-9.\-]*)\n([^\n]+)\n"
                      r"\s*(~?\$[\d.,]+[TBMK]?|N/A|—)\s*\np\. (\d{1,3})\b")
KNOWN_ALIASES = {
    "GOOGL": ("Alphabet", "Google"), "GOOG": ("Alphabet", "Google"), "DIS": ("Walt Disney", "Disney"),
    "PG": ("Procter & Gamble", "P&G"), "NVDA": ("NVIDIA",), "DGX": ("Quest Diagnostics",),
    "FDX": ("FedEx",), "ADP": ("Automatic Data Processing",), "META": ("Meta Platforms", "Facebook"),
}


def _file(root, file):
    return {"path": file.relative_to(root).as_posix(), "sha256": digest(file.read_bytes())}


def _reconcile_identity(raw, directory, cap_exchanges, as_of):
    settings = load_settings()
    census = json.loads(directory.read_text())["records"]
    rows, profiles, listings = {}, {}, {}
    for symbol, (name, _, _, _, _) in raw.items():
        row = census.get(symbol, {})
        sources = row.get("source_records", [])
        claimed = {EXCHANGE_CODES[src.get("exchange")] for src in sources if src.get("exchange") in EXCHANGE_CODES}
        traded = cap_exchanges.get(symbol)
        exchange = traded or (next(iter(claimed)) if len(claimed) == 1 else None)
        if not exchange and any(src.get("source") == "nasdaq" for src in sources):
            exchange = "NASDAQ"
        if not exchange:
            exchange = "US-UNRESOLVED"
        lid = listing_key(exchange, symbol)
        official = next((s.get("name") for s in sources if s.get("name")), None)
        profile = next(available_profiles(settings, symbol, as_of), None)
        if profile is not None:
            profiles[symbol] = profile
        elif official and any(src.get("source") == "nasdaq" for src in sources):
            profiles[symbol] = {"source_kind": "nasdaq_screener", "raw": {"longName": official}}
        override = settings.rules.get("overrides", {}).get(symbol, {})
        reference_cik = profile["raw"].get("cik") if profile else None
        reviewed_issuer = (override.get("issuer") if override.get("source") and override.get("available_at")
                           and utc_timestamp(override["available_at"]) <= as_of else None)
        issuer = reviewed_issuer or (f"CIK:{reference_cik}" if reference_cik else symbol)
        rows[symbol] = {"market": "US", "issuer": issuer, "issuer_verified": issuer != symbol}
        aliases = set(KNOWN_ALIASES.get(symbol, ()))
        if official:
            aliases.add(SHARE_CLASS.sub("", official).strip())
        if profile:
            aliases.update(profile["raw"].get(key) for key in ("longName", "shortName") if profile["raw"].get(key))
        listings[symbol] = {"listing_id": lid, "symbol": symbol, "exchange": exchange, "name": name,
                            "aliases": sorted(aliases), "issuer_id": None}
    link_issuers(rows, profiles)
    for symbol, entry in listings.items():
        row = rows[symbol]
        if row["issuer_verified"]:
            entry["issuer_id"] = row["issuer"]
            entry["issuer_identity_source"] = row.get("issuer_identity_source") or "dated issuer override or CIK"
        elif entry["exchange"] != "US-UNRESOLVED" and (symbol in census or symbol in cap_exchanges):
            entry["issuer_id"] = f"listing:{entry['listing_id']}"
            entry["issuer_identity_source"] = "dated listing directory and archived company name"
    return listings


def _exact_market_cap(display, vendor_value):
    match = re.fullmatch(r"~?\$([\d,.]+)([TBMK]?)", display)
    if not match:
        return None, "unavailable"
    scale = {"": 1, "K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}[match[2]]
    digits = len(match[1].partition(".")[2])
    approximate = float(match[1].replace(",", "")) * scale
    if vendor_value and abs(vendor_value - approximate) <= .501 * scale / 10 ** digits:
        return vendor_value, "archived TradingView snapshot"
    method = "archived chart book estimate" if display.startswith("~") else "archived chart book displayed precision"
    return approximate, method


def _ranked_book(root, pdf, exact_caps, listings):
    reader = PdfReader(pdf)
    text = {i: p.extract_text() for i, p in enumerate(reader.pages, 1)}
    chart_page_start = min(i for i, lines in text.items() if "by USD market cap" in lines and "MCap" in lines)
    ranked, full_source = {}, _file(root, pdf)
    page_slots = {}
    for i in range(1, chart_page_start):
        for match in RANK_ROW.finditer(text[i]):
            rank, sym, _, cap, page = match.groups()
            if sym not in listings or sym in ranked:
                raise ValueError(f"Invalid or duplicate ranked listing {sym} in {pdf.name}")
            chart_page = int(page)
            lines = text[chart_page].splitlines()
            sector = lines[2].strip()
            amount, reason = _exact_market_cap(cap, exact_caps.get(sym))
            slot = page_slots.get(chart_page, 0)
            page_slots[chart_page] = slot + 1
            bounds = ((46, 414, 589, 763), (603, 414, 1160, 763), (46, 54, 589, 407))[slot]
            ranked[sym] = {"listing_id": listings[sym]["listing_id"], "sector": sector,
                           "market_cap_usd": amount, "cap_source": reason, "rank_tiebreak": int(rank),
                           "chart": {"file": full_source["path"], "sha256": full_source["sha256"],
                                     "page": chart_page, "bounds": bounds}}
    if len(ranked) != 91:
        raise ValueError(f"Recovered {len(ranked)} of 91 expected listings in {pdf.name}")
    return list(ranked.values()), full_source


def replay_november_30(root):
    """Build the portable input for the archived November 30 charts and screener."""
    from lxml import html

    root = Path(root)
    table = archived_publication("output/reports/2026-11-30_us_stock_screener.html", root)
    directory = root / "tmp/us_sma_trend_20261201/baseline_universe.json"
    tv_ath = root / "tmp/us_ath_20261130_html/tradingview_snapshot.json"
    tv_week = root / "data/market_cache/tradingview/valuations/us_52_week_highs_2026-12-01.json"
    effective = {"ath": "2026-11-30", "week": "2026-11-30", "rising": "2026-11-27"}
    extracts = {
        "ath": (tv_ath, json.loads(tv_ath.read_text())["data"], 2),
        "week": (tv_week, json.loads(tv_week.read_text())["response"]["data"], 7),
    }
    quotes, venues = {}, {}
    for screen, (_, data, ordinal) in extracts.items():
        quotes[screen] = {}
        for row in data:
            venue, _, sym = row["s"].partition(":")
            if sym:
                venues[sym] = venue
                quotes[screen][sym] = row["d"][ordinal]
    raw = {}
    for tr in html.parse(str(table)).xpath("//tbody/tr[@data-screens]"):
        head, cells = tr.xpath("./th")[0], tr.xpath("./td")
        symbol = head.get("data-sort")
        name = head.xpath("./span")[0].text_content().strip()
        sets = tr.get("data-screens").split()
        charts = {}
        for a in cells[-1].xpath(".//a[contains(@href,'#page=')]"):
            prefix, _, printed_page = a.get("href").partition("#page=")
            label = a.text_content().strip()
            screen = next((k for k, start in (("ath", "ATH"), ("week", "52W"), ("rising", "Rising MA"))
                           if label.startswith(start)), None)
            file = (table.parent / prefix).resolve()
            if screen and file.is_relative_to(root.resolve()) and file.is_file():
                charts[screen] = {"file": file.relative_to(root.resolve()).as_posix(), "page": int(printed_page.split('&')[0])}
        cap = cells[2].get("data-sort")
        raw[symbol] = name, cells[1].text_content().strip(), float(cap) if cap else None, sets, charts
    cutoff = "2026-12-02T01:48:00+00:00"
    listings = _reconcile_identity(raw, directory, venues, utc_timestamp(cutoff))
    screens = []
    for k, day in effective.items():
        members = [{"listing_id": listings[s]["listing_id"], "chart": charts.get(k)}
                   for s, (_, _, _, selections, charts) in raw.items() if k in selections]
        source = {"membership": _file(root, table), "listing_directory": _file(root, directory),
                  "rule": {"ath": "all-time high", "week": "52-week high excluding all-time highs",
                           "rising": "rising 50/150/200-day SMA stack"}[k]}
        if k in extracts:
            source["cap_snapshot"] = _file(root, extracts[k][0])
        screens.append({"id": k, "effective_date": day, "source": source, "members": members,
                        **({"excludes": "ath"} if k == "week" else {})})
    ranking = [{"screens": [], "rows": [{"listing_id": listings[s]["listing_id"], "sector": sector,
                                        "market_cap_usd": cap, "cap_source": "archived screener display"}
                                       for s, (_, sector, cap, _, _) in raw.items()]}]
    for k, book in RANKED_BOOKS.items():
        values, source = _ranked_book(root, archived_publication("output/pdf/" + book, root), quotes[k], listings)
        panels = {row["listing_id"]: row.pop("chart") for row in values}
        for selected in next(screen["members"] for screen in screens if screen["id"] == k):
            if panel := panels.get(selected["listing_id"]):
                selected["chart"] = panel
        ranking.append({"screens": [k, "rising"], "rows": values, "source": source})
    return {"id": SNAPSHOT_ID, "report_date": "2026-11-30", "research_cutoff": cutoff,
            "research_cutoff_provenance": "Dec 2 report creation minute; source cover attributes research to the Dec 2 archive summary.",
            "screens": screens, "ranking_snapshots": ranking, "listings": list(listings.values())}
