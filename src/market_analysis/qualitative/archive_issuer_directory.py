"""Build the archive issuer directory from locally saved listing evidence."""

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path
import re

from ..calendars import utc_timestamp
from ..discovery.inputs import available, available_profiles, link_issuers
from ..discovery.listings import STOCK_KINDS
from ..discovery.settings import load_settings
from ..listing_sources import SOURCES, load_listings
from ..paths import PROJECT_DIR
from ..universe_config import load_universe_config
from .screen_replay import EXCHANGE_CODES, KNOWN_ALIASES
from .screen_snapshots import listing_key
from .store import digest

PROFILE_VENUES = {
    "NMS": "NASDAQ", "NGM": "NASDAQ", "NCM": "NASDAQ", "NAS": "NASDAQ", "NYQ": "NYSE",
    "ASE": "NYSEAMERICAN", "PCX": "NYSEARCA", "BTS": "CBOE", "PNK": "OTC", "OQB": "OTC",
    "OQX": "OTC", "HKG": "HKEX", "SHH": "SSE", "SHZ": "SZSE", "TAI": "TWSE", "TWO": "TPEX",
    "KSC": "KOSPI", "KOE": "KOSDAQ", "JPX": "TSE", "PAR": "EURONEXT_PARIS", "AMS": "EURONEXT_AMSTERDAM",
    "GER": "XETRA", "LSE": "LSE", "MIL": "BORSA_ITALIANA", "TOR": "TSX", "VAN": "TSXV",
    "ASX": "ASX", "HEL": "NASDAQ_HELSINKI", "STO": "NASDAQ_STOCKHOLM", "KLS": "BURSA_MALAYSIA",
    "SES": "SGX", "BSE": "BSE", "NSI": "NSE",
}
VENUE_MARKETS = {
    "NASDAQ": "US", "NYSE": "US", "NYSEAMERICAN": "US", "NYSEARCA": "US", "CBOE": "US", "OTC": "US",
    "HKEX": "HK", "SSE": "SH", "SZSE": "SZ", "TWSE": "TW", "TPEX": "TW", "KOSPI": "KR",
    "KOSDAQ": "KR", "TSE": "JP", "EURONEXT_PARIS": "FR", "EURONEXT_AMSTERDAM": "NL", "XETRA": "DE",
    "LSE": "GB", "BORSA_ITALIANA": "IT", "TSX": "CA", "TSXV": "CA", "ASX": "AU",
    "NASDAQ_HELSINKI": "FI", "NASDAQ_STOCKHOLM": "SE", "BURSA_MALAYSIA": "MY", "SGX": "SG",
    "BSE": "IN", "NSE": "IN",
}
SECURITY_TAIL = re.compile(
    r"\s+(?:[-–—]\s*)?(?:(?:Class\s+[A-Z0-9-]+\s+)?"
    r"(?:Common (?:Stock|Shares)|Capital Stock|Ordinary Shares|New York Registry Shares|"
    r"(?:Sponsored\s+)?American Deposit[ao]ry (?:Shares|Receipts)))(?:\s.*)?$",
    re.I,
)
COMMON_LEGAL_TAIL = re.compile(
    r"(?:,?\s+(?:incorporated|inc\.?|corporation|corp\.?|limited|ltd\.?|company|co\.?|plc|"
    r"holdings?|group))+$", re.I,
)
REVIEWED_CROSS_LISTINGS = (
    ("Taiwan Semiconductor Manufacturing Company Limited", ("TWSE:2330.TW", "NYSE:TSM")),
    ("Toyota Motor Corporation", ("TSE:7203.T", "NYSE:TM")),
    ("Alibaba Group Holding Limited", ("HKEX:9988.HK", "HKEX:89988.HK", "NYSE:BABA")),
)


def _company_name(name):
    return SECURITY_TAIL.sub("", name.strip()).strip(" ,–—-")


def _date(value):
    if not value:
        return None
    for pattern in ("%Y-%m-%d", "%Y/%m/%d", "%Y%m%d"):
        try:
            return datetime.strptime(str(value), pattern).date().isoformat()
        except ValueError:
            continue
    return None


def _snapshot_listings(conn, cutoff):
    exists = conn.execute("SELECT 1 FROM sqlite_schema WHERE name='screen_snapshots'").fetchone()
    if not exists:
        return {}, []
    listings, provenance = {}, []
    for row in conn.execute("""
        SELECT id, report_date, digest, payload FROM screen_snapshots
        WHERE report_date<=? AND research_cutoff<=? ORDER BY report_date DESC,id
    """, (cutoff.date().isoformat(), cutoff.isoformat(timespec="microseconds"))):
        identifier, day, checksum, payload = row
        source = {"source": "screen_snapshot", "snapshot_id": identifier, "sha256": checksum, "date": day}
        provenance.append(source)
        for listing in json.loads(payload)["listings"]:
            if listing.get("issuer_id"):
                listings.setdefault(listing["listing_id"], {**listing, "provenance": [source]})
    return listings, provenance


def _directory_rows(root, cutoff):
    policy = replace(load_universe_config(root / "config/universe.toml").discovery, allow_stale_sources=True)
    rows, sources, missing = [], {}, []
    for market in SOURCES:
        try:
            listings, references = load_listings(market, root / "data/universe", policy, now=cutoff)
        except (OSError, ValueError, KeyError) as exc:
            missing.append({"market": market, "reason": str(exc)})
            continue
        for ref in references:
            if available(ref["captured_at"], cutoff):
                name = ref["source"]
                sources[name] = {
                    "source": name, "captured_at": ref["captured_at"], "sha256": ref["sha256"],
                    "path": f"data/universe/sources/{name}/{ref['file']}", "url": ref["url"],
                    "source_declared_time": ref.get("source_declared_time"),
                }
        rows.extend(r for r in listings if r["source"] in sources)
    return rows, sources, missing


def _cached_instruments(root, cutoff):
    ignored = 0
    records = {}
    folder = root / "data/market_cache/yahoo/instrument_metadata"

    def read(path):
        try:
            raw = path.read_bytes()
            saved = json.loads(raw)
            data = saved["yahoo"]
            exchange = PROFILE_VENUES.get(data.get("exchange"))
            name = data.get("longName")
            if (saved["symbol"] != path.stem or not available(saved.get("fetched_at"), cutoff)
                    or data.get("quoteType") != "EQUITY" or not exchange or not name):
                return None, False
            return (data, exchange, {
                "source": "cached_market_identity", "captured_at": saved["fetched_at"],
                "path": path.relative_to(root).as_posix(), "sha256": digest(raw),
            }), False
        except (OSError, ValueError, KeyError, TypeError):
            return None, True

    paths = sorted(path for path in folder.glob("*.json")
                   if re.fullmatch(r"[A-Z0-9][A-Z0-9.\-]*", path.stem))
    with ThreadPoolExecutor(max_workers=8) as executor:
        for path, (identity, invalid) in zip(paths, executor.map(read, paths)):
            if identity:
                records[path.stem] = identity
            ignored += invalid
    return records, ignored


def _reference_profiles(settings, symbols, cutoff):
    profiles, invalid = {}, 0
    for symbol in sorted(symbols):
        try:
            profile = next(available_profiles(settings, symbol, cutoff), None)
        except (OSError, ValueError, KeyError, TypeError):
            invalid += 1
            continue
        if profile and profile.get("symbol") == symbol and profile.get("raw", {}).get("symbol", symbol) == symbol:
            profiles[symbol] = profile
    return profiles, invalid


def _reference_identity(override, profile, cutoff):
    if override.get("issuer") and override.get("source") and available(override.get("available_at"), cutoff):
        return override["issuer"], {"source": "dated issuer override", "url": override["source"],
                                    "captured_at": override["available_at"]}
    cik = str((profile or {}).get("raw", {}).get("cik") or "")
    if cik.isdecimal() and int(cik):
        return f"CIK:{int(cik)}", {"source": "archived profile CIK", "url": profile["source"],
                                 "captured_at": profile["available_at"], "sha256": profile["sha256"]}
    return None, None


def _legal_identity(name):
    return re.sub(r"[^\w]+", " ", _company_name(name).casefold()).strip()


def _attach_issuer_group(rows, pinned, primary, reason):
    explicit = {r["issuer_id"] for r in rows if r["listing_id"] in pinned
                or not r["issuer_id"].startswith("listing:")}
    if len(explicit) > 1:
        return
    issuer = next(iter(explicit), primary["issuer_id"])
    for entry in rows:
        entry["issuer_id"] = issuer
        entry["issuer_identity_source"] = reason
        entry["issuer_related_listings"] = sorted(r["listing_id"] for r in rows)


def _apply_reviewed_cross_listings(entries, cache, pinned):
    for legal_name, listing_ids in REVIEWED_CROSS_LISTINGS:
        rows = [entries.get(lid) for lid in listing_ids]
        if not all(rows):
            continue
        # Every listing must corroborate the same full legal name in a saved
        # venue-qualified identity and must appear in an official directory.
        name = _legal_identity(legal_name)
        references = [cache.get(row["symbol"]) for row in rows]
        if not all(ref and ref[1] == row["exchange"] and _legal_identity(ref[0]["longName"]) == name
                   and any(source.get("url") and source.get("path") for source in row["provenance"])
                   for ref, row in zip(references, rows)):
            continue
        _attach_issuer_group(rows, pinned, rows[0], "reviewed cross-listing with matching archived legal entities")


def _add_adr_connections(entries, cached, pinned):
    """Join one ADR to its listed ordinary issuer when independently archived legal names agree."""
    candidates = defaultdict(list)
    for entry in entries.values():
        cached_identity = cached.get(entry["symbol"])
        if cached_identity and cached_identity[1] == entry["exchange"]:
            key = _legal_identity(cached_identity[0]["longName"])
            core = COMMON_LEGAL_TAIL.sub("", key)
            if len(core.split()) >= 2 or (len(core) >= 4 and len(key.split()) >= 3):
                candidates[key].append(entry)
    for same_name in candidates.values():
        ordinary = [r for r in same_name if r["market"] != "US" and r["asset_kind"] == "equity"]
        adrs = [r for r in same_name if r["market"] == "US" and r["asset_kind"] == "adr"]
        if len(ordinary) != 1 or not adrs or len(ordinary) + len(adrs) != len(same_name):
            continue
        _attach_issuer_group(same_name, pinned, ordinary[0],
                             "official ordinary and ADR listings with matching saved legal names")


def load_archive_issuer_directory(conn, *, root=PROJECT_DIR, cutoff=None):
    """Return verified local listing evidence and a JSON-serializable coverage receipt."""
    root = Path(root).resolve()
    cutoff = utc_timestamp(cutoff or datetime.now(timezone.utc))
    settings = load_settings(root=root)
    pinned, snapshots = _snapshot_listings(conn, cutoff)
    rows, official, missing = _directory_rows(root, cutoff)
    cache, invalid_cache = _cached_instruments(root, cutoff)
    unknown_venue = Counter(r["exchange"] for r in rows if r["market"] == "US" and r["exchange"] not in EXCHANGE_CODES)
    rows = [r for r in rows if r["market"] != "US" or r["exchange"] in EXCHANGE_CODES]
    rows = [r for r in rows if r["kind"] in STOCK_KINDS
            or (r["kind"] == "unresolved" and r.get("unresolved_reason") == "classification"
                and (r["symbol"] in cache or
                     listing_key(EXCHANGE_CODES.get(r["exchange"], r["exchange"]), r["symbol"]) in pinned))]
    us_symbols = {r["symbol"] for r in rows if r["market"] == "US"}
    profiles, invalid_profiles = _reference_profiles(settings, us_symbols, cutoff)
    overrides = settings.rules.get("overrides", {})
    entries, discovery_rows, discovery_profiles = {}, {}, {}
    for raw in rows:
        symbol, market = raw["symbol"], raw["market"]
        exchange = EXCHANGE_CODES.get(raw["exchange"], raw["exchange"]).upper()
        identity = listing_key(exchange, symbol)
        native = str(raw.get("source_symbol") or symbol).upper()
        native_identity = listing_key(exchange, native)
        if market == "US" and identity not in pinned and native_identity in pinned:
            identity = native_identity
        prior = pinned.get(identity, {})
        profile = profiles.get(symbol) if market == "US" else None
        cache_ref = cache.get(symbol)
        if cache_ref and cache_ref[1] != exchange:
            cache_ref = None
        explicit, explicit_reference = _reference_identity(overrides.get(symbol, {}) if market == "US" else {},
                                                           profile, cutoff)
        source = official[raw["source"]]
        name = _company_name(raw["name"])
        aliases = {name, *prior.get("aliases", ()), *KNOWN_ALIASES.get(symbol, ())}
        provenance = [source, *prior.get("provenance", ())]
        if profile:
            profile_name = _company_name(profile.get("raw", {}).get("longName") or "")
            if profile_name:
                aliases.add(profile_name)
                provenance.append({"source": profile["source_kind"], "url": profile["source"],
                                   "captured_at": profile["available_at"], "sha256": profile["sha256"]})
        if explicit_reference:
            provenance.append(explicit_reference)
        if cache_ref:
            aliases.add(cache_ref[0]["longName"])
            provenance.append(cache_ref[2])
        symbol_forms = {symbol, native}
        if market == "HK":
            symbol_forms.add(symbol.partition(".")[0])
            symbol_forms.add(str(int(symbol.partition(".")[0])))
        issuer = prior.get("issuer_id") or explicit or f"listing:{identity}"
        reason = (prior.get("issuer_identity_source") or (explicit_reference or {}).get("source")
                  or "saved exchange listing and company name")
        entries[identity] = {
            "listing_id": identity, "symbol": prior.get("symbol", symbol), "exchange": exchange, "market": market,
            "issuer_id": issuer, "issuer_identity_source": reason, "name": prior.get("name") or name,
            "aliases": sorted(aliases - {""}), "symbol_aliases": sorted(symbol_forms),
            "listed_at": _date(raw.get("listed_at")), "asset_kind": raw["kind"], "provenance": provenance,
        }
        if market == "US":
            discovery_rows[symbol] = {"market": market, "issuer": issuer,
                                      "issuer_verified": bool(explicit or prior)}
            if profile:
                discovery_profiles[symbol] = profile
            elif raw["source"] == "nasdaq":
                discovery_profiles[symbol] = {"source_kind": "nasdaq_screener",
                                               "raw": {"longName": raw["name"].replace(" - ", " ")}}
    link_issuers(discovery_rows, discovery_profiles)
    for entry in entries.values():
        if entry["market"] != "US" or entry["listing_id"] in pinned:
            continue
        linked = discovery_rows[entry["symbol"]]
        if linked["issuer_verified"] and linked.get("issuer_identity_source"):
            entry["issuer_id"] = linked["issuer"]
            entry["issuer_identity_source"] = linked["issuer_identity_source"]
    for identity, entry in pinned.items():
        entries.setdefault(identity, {**entry, "market": "US", "asset_kind": "equity",
                                      "symbol_aliases": [entry["symbol"]], "listed_at": None})
    for symbol, (data, exchange, provenance) in cache.items():
        identity = listing_key(exchange, symbol)
        variant = listing_key(exchange, symbol.replace("-", "."))
        if identity not in entries and variant not in entries:
            entries[identity] = {
                "listing_id": identity, "symbol": symbol, "exchange": exchange, "market": VENUE_MARKETS[exchange],
                "issuer_id": f"listing:{identity}", "issuer_identity_source": "saved venue-identified market metadata",
                "name": data["longName"], "aliases": [], "symbol_aliases": [symbol],
                "listed_at": None, "asset_kind": "equity", "provenance": [provenance],
            }
    _add_adr_connections(entries, cache, pinned)
    _apply_reviewed_cross_listings(entries, cache, pinned)
    result = sorted(entries.values(), key=lambda row: row["listing_id"])
    receipt = {
        "exchange_reference_files": list(official.values()), "existing_screen_snapshots": snapshots,
        "missing_exchange_references": missing, "invalid_profile_files": invalid_profiles,
        "invalid_cached_identity_files": invalid_cache, "unmapped_us_exchange_rows": dict(unknown_venue),
        "listing_count": len(result),
        "issuer_count": len({r["issuer_id"] for r in result}),
        "listings_by_market": dict(Counter(r["market"] for r in result)),
    }
    return result, receipt
