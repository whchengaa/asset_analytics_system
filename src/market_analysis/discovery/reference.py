"""Import archived, structured Nasdaq market snapshots without scraping pages."""
from dataclasses import asdict
from pathlib import Path
import re

import pandas as pd

from ..calendars import utc_timestamp
from ..utils import atomic_json
from ..valuations import positive_number
from .inputs import asset_type, fingerprint, inventory, read_json
from .settings import RULE_VERSION, SCHEMA

SCREENER_URL = "https://www.nasdaq.com/market-activity/stocks/screener"
DOWNLOAD_URL = "https://api.nasdaq.com/api/screener/stocks?tableonly=true&download=true&marketcap=large%7Cmega"
DATED_URL = "https://api.nasdaq.com/api/screener/stocks?tableonly=true&limit=2000&offset=0&marketcap=large%7Cmega"
EARNINGS_URL = "https://api.nasdaq.com/api/calendar/earnings"


def nasdaq_symbol(value):
    return re.sub(r"[./]", "-", value.strip().upper())


def number(value):
    return positive_number(str(value).strip().replace("$", "").replace(",", ""))


def data_response(path):
    document = read_json(Path(path))
    if document.get("status", {}).get("rCode") != 200 or not isinstance(document.get("data"), dict):
        raise ValueError(f"Unsuccessful Nasdaq data response: {path}")
    return document


def relative_source(settings, path):
    return str(path.relative_to(settings.root))


def import_nasdaq(settings, screener, dated, earnings_paths, *, now=None, scope="us_large_cap"):
    from .run import PILOT_CAP_USD

    now = utc_timestamp(now)
    dataset, comparison = data_response(screener), data_response(dated)
    later = comparison["data"]
    asof = later["asof"]
    if not asof.startswith("Last price as of "):
        raise ValueError(f"Unrecognized Nasdaq valuation date: {asof}")
    day = pd.Timestamp(asof.removeprefix("Last price as of "))
    if day.date() > now.date():
        raise ValueError("Nasdaq valuation comparison is from the future")
    rows = dataset["data"]["rows"]
    confirmed = {nasdaq_symbol(row["symbol"]): row for row in later["table"]["rows"]}
    if scope == "us_listed":
        from .listings import listing_asset, us_listings

        listings, _, _ = us_listings(settings, now)
        all_vetted = {nasdaq_symbol(row["symbol"]): row for row in rows
                      if listing_asset(listings.get(nasdaq_symbol(row["symbol"]), []), "stock") == "stock"
                      and nasdaq_symbol(row["symbol"]) in listings}
        download_url = DOWNLOAD_URL.split("&marketcap=")[0]
        dated_url = DATED_URL.split("&limit=")[0] + "&limit=10000&offset=0"
    else:
        all_vetted = {nasdaq_symbol(row["symbol"]): row for row in rows
                      if (number(row.get("marketCap")) or 0) > PILOT_CAP_USD}
        download_url, dated_url = DOWNLOAD_URL, DATED_URL
    candidates = set(all_vetted)
    instruments = {symbol: item for symbol, item, _, _ in inventory(settings, symbols=candidates)
                   if item and item.market == "US" and asset_type(item) == "stock"}
    destination = settings.data / "reference" / "nasdaq" / now.strftime("%Y%m%dT%H%M%S%fZ")
    archive = {}
    for name, payload, source in (("screener.json", dataset, download_url), ("dated.json", comparison, dated_url)):
        path = destination / name
        atomic_json(path, payload, compact=True)
        archive[name] = {"url": source, "path": relative_source(settings, path), "sha256": fingerprint(payload)}
    calendar_documents = []
    for path in earnings_paths:
        result = data_response(path)
        date_text = result["data"].get("asOf")
        if not date_text:
            raise ValueError(f"Nasdaq earnings response lacks a session date: {path}")
        calendar_day = pd.Timestamp(date_text).strftime("%Y-%m-%d")
        output = destination / f"earnings-{calendar_day}.json"
        atomic_json(output, result, compact=True)
        calendar_documents.append({"session": calendar_day, "path": relative_source(settings, output),
                                   "url": f"{EARNINGS_URL}?date={calendar_day}", "sha256": fingerprint(result),
                                   "rows_available": isinstance(result["data"].get("rows"), list)})
    mismatched = 0
    for symbol, item in sorted(instruments.items()):
        row, evidence = all_vetted[symbol], confirmed.get(symbol, {})
        corroborated = (number(row.get("marketCap")) == number(evidence.get("marketCap")) and
                        number(row.get("lastsale")) == number(evidence.get("lastsale")) and number(row.get("lastsale")))
        if not corroborated:
            mismatched += 1
        profile = {"schema": SCHEMA, "rules": RULE_VERSION, "symbol": symbol, "source": SCREENER_URL,
                   "source_kind": "nasdaq_screener", "available_at": now.isoformat(), "identity": asdict(item),
                   "snapshot": archive["screener.json"], "quote_date_source": archive["dated.json"],
                   "raw": {"symbol": symbol, "longName": row["name"], "sector": row.get("sector"),
                           "industry": row.get("industry"), "marketCap": number(row.get("marketCap")),
                           "regularMarketPrice": number(row.get("lastsale")), "currency": "USD",
                           "sourceQuoteSession": day.strftime("%Y-%m-%d") if corroborated else None,
                           "country": row.get("country"), "exchange_row": row}}
        stamp = now.strftime("%Y%m%dT%H%M%S%fZ")
        atomic_json(settings.data / "profiles" / symbol / f"{stamp}.json",
                    {**profile, "sha256": fingerprint(profile)}, compact=True)
    manifest = {"source": SCREENER_URL, "scope": scope, "capitalization_source_session": day.strftime("%Y-%m-%d"),
                "available_at": now.isoformat(), "archived_profiles": len(instruments),
                "screened_rows": len(rows), "matched_current_cache": len(instruments),
                "unconfirmed_source_session": mismatched, "source_documents": archive,
                "calendar_documents": calendar_documents}
    atomic_json(destination / "manifest.json", manifest)
    return manifest
