"""Offline cache inventory, immutable input references and dated profiles."""
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
import hashlib
import json
import re

import pandas as pd

from ..cache import CacheStore
from ..calendars import utc_timestamp
from ..constants import MARKETS, SCHEMA_VERSION
from ..instruments import Instrument
from ..market_caps import MARKET_CAP_USD, market_cap_frame
from ..network import DownloadPaused, NetworkGuard
from ..provider import YahooProvider
from ..storage import copy_artifact
from ..universe_config import load_universe_config
from ..utils import atomic_json
from ..valuations import positive_number
from .capitalization import cap_session, profile_cap
from .settings import RULE_VERSION, SCHEMA, TRADE_ASSETS


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str, allow_nan=False).encode()).hexdigest()


def timestamp(value):
    try:
        return utc_timestamp(value) if value else None
    except (ValueError, TypeError, OverflowError):
        return None


def date(value):
    return value.strftime("%Y-%m-%d")


def available(value, cutoff):
    stamp = timestamp(value)
    return stamp is not None and stamp <= cutoff


def cache_inventory(settings):
    base = settings.prices.cache_dir / "yahoo/daily"
    sources = defaultdict(list)
    for fmt in ("parquet", "csv"):
        for path in sorted((base / fmt).glob(f"*.{fmt}")):
            sources[path.stem].append(path)
    return sources


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def asset_type(item):
    return {"equity": "stock"}.get(item.asset_type, item.asset_type)


def identify(symbol, meta):
    item = Instrument(**{key: meta[key] for key in Instrument.__dataclass_fields__ if key in meta})
    if item.symbol != symbol or item.metadata_error or item.market not in MARKETS or item.currency in {"--", ""}:
        raise ValueError("Unverified cache identity")
    return item


def choose_revision(settings, symbol, paths, *, pin=False):
    choices, failures = [], []
    for path in paths:
        try:
            target = path.resolve(strict=True)
            source = path.with_suffix(".json")
            transaction = path.with_suffix(".txn.json")
            options = [read_json(p) for p in (source, transaction) if p.exists()]
            if not options:
                raise ValueError("Cache metadata is missing")
            # Committed objects are named by hash, including after consolidation.
            objects = settings.root / "data/objects"
            is_object = target.is_relative_to(objects)
            data = None if is_object or (not pin and len(options) == 1) else target.read_bytes()
            digest = (target.stem if is_object else hashlib.sha256(data).hexdigest()
                      if data is not None else options[0].get("sha256"))
            meta = next((m for m in options if m.get("sha256") == digest), None)
            if meta is None or meta.get("schema_version") != SCHEMA_VERSION:
                raise ValueError("Cache checksum or schema mismatch")
            if not isinstance(digest, str) or len(digest) != 64 or set(digest) - set("0123456789abcdef"):
                raise ValueError("Invalid cache SHA-256")
            item = identify(symbol, meta)
            revision = meta.get("observed_at")
            relative = str(target.relative_to(settings.root))
            choices.append((item, {"sha256": digest, "object": relative, "format": path.suffix[1:],
                                   "source": str(path.relative_to(settings.root)), "metadata": meta,
                                   "metadata_sha256": fingerprint(meta), "available_at": revision,
                                   "availability_status": "observed" if timestamp(revision) is not None else "unknown"},
                            is_object))
        except (OSError, ValueError, TypeError, KeyError) as exc:
            failures.append({"source": str(path.relative_to(settings.root)), "reason": str(exc)})
    if not choices:
        return None, None, failures
    # Prefer the newest observed session, then the newest write, then parquet.
    item, record, is_object = max(choices, key=lambda entry: (
        entry[1]["metadata"].get("last_date") or "", entry[1]["available_at"] or "",
        entry[1]["format"] == "parquet"))
    if pin and not is_object:
        target = settings.data / "price_objects" / record["sha256"][:2] / (
            record["sha256"] + "." + record["format"])
        if not target.exists():
            copy_artifact(settings.root / record["object"], target)
        if hashlib.sha256(target.read_bytes()).hexdigest() != record["sha256"]:
            raise ValueError(f"Source revision changed while freezing {symbol}")
        record["object"] = str(target.relative_to(settings.root))
    failures.extend({"source": other["source"], "sha256": other["sha256"], "reason": "alternate_format"}
                    for _, other, _ in choices if other is not record)
    return item, record, failures


def decode_price(settings, item, record):
    raw = (settings.root / record["object"]).read_bytes()
    if hashlib.sha256(raw).hexdigest() != record["sha256"]:
        raise ValueError(f"Frozen price checksum mismatch for {item.symbol}")
    return CacheStore.decode(raw, item, record["format"])


def inventory(settings, *, pin=False, symbols=None):
    sources = cache_inventory(settings)

    def collect(symbol):
        item, record, alternates = choose_revision(settings, symbol, sources[symbol], pin=pin)
        return symbol, item, record, alternates

    with ThreadPoolExecutor(max_workers=settings["workers"]) as executor:
        symbols = sorted(set(sources) if symbols is None else set(sources) & set(symbols))
        for start in range(0, len(symbols), settings["batch_size"]):
            yield from executor.map(collect, symbols[start:start + settings["batch_size"]])


def audit(settings, now):
    counts, markets, profiles, issues = Counter(), Counter(), Counter(), []
    for symbol, item, _, problems in inventory(settings):
        counts[asset_type(item) if item else "unresolved"] += 1
        if item:
            markets[item.market] += 1
            if asset_type(item) in TRADE_ASSETS:
                profile = latest_profile(settings, symbol, now)
                profiles["archived" if profile else "missing"] += 1
                if profile and _age(profile["available_at"], now) >= pd.Timedelta(days=settings["profile_refresh_days"]):
                    profiles["stale"] += 1
        if problems:
            issues.append({"symbol": symbol, "sources": problems})
    return {"schema": SCHEMA, "as_of": now.isoformat(), "cache_symbols": sum(counts.values()),
            "asset_types": dict(counts), "markets": dict(markets), "profile_coverage": dict(profiles),
            "issues": issues}


def _age(value, cutoff):
    stamp = timestamp(value)
    return cutoff - stamp if stamp is not None else pd.Timedelta.max


def available_profiles(settings, symbol, cutoff):
    for path in sorted((settings.data / "profiles" / symbol).glob("*.json"), reverse=True):
        profile = read_json(path)
        digest = profile.pop("sha256")
        if fingerprint(profile) != digest:
            raise ValueError(f"Profile checksum mismatch: {path}")
        profile["sha256"] = digest
        if available(profile["available_at"], cutoff):
            yield profile


def latest_profile(settings, symbol, cutoff):
    return next(available_profiles(settings, symbol, cutoff), None)


def valuation_snapshot(settings, symbol, cutoff):
    path = settings.prices.cache_dir / "yahoo/valuations" / f"{symbol}.json"
    try:
        saved = read_json(path)
        if saved.get("symbol") == symbol and available(saved.get("fetched_at"), cutoff):
            return saved
    except (OSError, ValueError, TypeError):
        pass
    return {}


def enrich(settings, limit, *, symbols=None, continue_batches=False, provider_factory=YahooProvider, progress=None):
    if limit < 1:
        raise ValueError("--limit must be positive")
    now = utc_timestamp()
    from .run import rule_clock

    clock = rule_clock(settings, now)
    policy = load_universe_config(settings.root / "config/universe.toml").rate_limit
    network = NetworkGuard(policy, settings.root / "data/ingestion")
    results = []
    attempted = 0
    detail = None
    state_file = settings.data / "enrichment_state.json"
    state = read_json(state_file) if state_file.exists() else {}
    try:
        with network.job():
            provider = provider_factory(settings.prices, guard=network)
            if symbols:
                sources = cache_inventory(settings)
                queue = ((symbol, *choose_revision(settings, symbol, sources.get(symbol, ()))) for symbol in symbols)
            else:
                queue = inventory(settings)
            for symbol, item, price, _ in queue:
                if not item or asset_type(item) not in TRADE_ASSETS:
                    continue
                previous = latest_profile(settings, symbol, now)
                classified = previous and previous["raw"].get("sector") and previous["raw"].get("industry")
                recent_profile = classified and _age(previous["available_at"], now) < pd.Timedelta(days=settings["profile_refresh_days"])
                if asset_type(item) == "stock" and recent_profile:
                    old_cap, _ = assess_cap(settings, item, price, valuation_snapshot(settings, symbol, now), clock)
                    tried = any(p.get("source_kind") != "nasdaq_screener" and
                                timestamp(p["available_at"]) >= clock.schedule(item.market).at[clock.latest_completed(item.market), "close"]
                                for p in available_profiles(settings, symbol, now))
                    if old_cap[1]["cap_status"] == "fresh" or tried:
                        continue
                elif recent_profile:
                    continue
                retry = state.get(symbol)
                if isinstance(retry, dict) and _age(retry.get("failed_at"), now) < pd.Timedelta(days=1):
                    continue
                if attempted >= limit:
                    break
                if continue_batches and attempted % 80 == 0:
                    network.begin_batch()
                attempted += 1
                try:
                    raw = provider.describe(symbol)
                    if not raw or raw.get("symbol", symbol).upper() != symbol.upper():
                        raise ValueError("Provider profile absent or symbol mismatch")
                    fetched = utc_timestamp()
                    # Retain provider fields, using JSON-compatible scalar representations.
                    raw = json.loads(json.dumps(raw, default=str))
                    profile = {"schema": SCHEMA, "rules": RULE_VERSION, "symbol": symbol,
                               "source": "Yahoo Finance via yfinance",
                               "available_at": fetched.isoformat(), "raw": raw, "identity": asdict(item)}
                    atomic_json(settings.data / "profiles" / symbol /
                                f"{fetched.strftime('%Y%m%dT%H%M%S%fZ')}.json",
                                {**profile, "sha256": fingerprint(profile)})
                    results.append({"symbol": symbol, "status": "archived", "available_at": profile["available_at"]})
                except DownloadPaused:
                    raise
                except (OSError, ValueError, TypeError, RuntimeError, KeyError) as exc:
                    results.append({"symbol": symbol, "status": "failed", "reason": str(exc)})
                    if "Could not resolve" in str(exc) or "DNSError" in str(exc):
                        raise DownloadPaused("Yahoo DNS resolution failed; enrichment remains resumable") from exc
                    state[symbol] = {"failed_at": utc_timestamp().isoformat(), "reason": str(exc)}
                    atomic_json(state_file, state, compact=True)
                if progress and attempted % 25 == 0:
                    progress(f"Attempted {attempted} profiles; archived {sum(r['status'] == 'archived' for r in results)}")
    except DownloadPaused as exc:
        detail = str(exc)
    return {"attempted": attempted, "results": results, "pause": detail, "network": network.summary()}


def cap_band(value, bands):
    value = positive_number(value)
    if value is None:
        return "unclassified"
    return next((name for name, threshold in sorted(bands.items(), key=lambda p: -p[1]) if value >= threshold),
                "unclassified")


def classifications(settings, item, cutoff, *, archived_cap=None):
    symbol, kind = item.symbol, asset_type(item)
    profile = latest_profile(settings, symbol, cutoff) if kind in TRADE_ASSETS else None
    override = settings.rules.get("overrides", {}).get(symbol, {})
    if override and not (override.get("source") and available(override.get("available_at"), cutoff)):
        override = {}
    raw = profile["raw"] if profile else {}
    mapping = settings["classification"]
    sector = mapping["sectors"].get(raw.get("sector"), "unknown")
    # Yahoo industry labels are retained verbatim when not given an explicit alias.
    original_industry = raw.get("industry")
    industry = (mapping["industries"].get(original_industry, original_industry) or "unknown"
                if sector != "unknown" else "unknown")
    issuer = override.get("issuer") or (f"CIK:{raw['cik']}" if raw.get("cik") else symbol)
    fund_structure = override.get("fund_structure", "unknown")
    if kind == "etf" and fund_structure == "unknown":
        label = " ".join((item.name, str(raw.get("longName", ""))))
        if re.search(r"\b(?:inverse|ultrashort|bear\s+[123]x|daily\s+short|proshares short|yieldmax\b.*\bshort)\b", label, re.IGNORECASE):
            fund_structure = "inverse"
        elif re.search(r"\b(?:ultrapro|proshares ultra|leveraged|[23]x|1\.[25]\d?x|roundhill\b.*\bweeklypay)\b", label, re.IGNORECASE):
            fund_structure = "leveraged"
    membership = {"symbol": symbol, "market": item.market, "asset_type": kind, "currency": item.currency,
                  "issuer": issuer, "issuer_verified": issuer != symbol,
                  "listing_symbols": [symbol],
                  "sector": override.get("sector", sector) if kind == "stock" else "unknown",
                  "industry": override.get("industry", industry) if kind == "stock" else "unknown",
                  "classification_version": mapping["version"], "cap_band": "unclassified",
                  "profile_sha256": profile["sha256"] if profile else None,
                  "profile_available_at": profile["available_at"] if profile else None,
                  "classification_source": profile["source"] if profile else None,
                  "source_sector": raw.get("sector"), "source_industry": original_industry,
                  "override": override or None, "exposure": override.get("exposure", "unknown"),
                  "geography": override.get("geography", "unknown"),
                  "exposure_asset_class": override.get("exposure_asset_class", "unknown"),
                  "crypto_category": override.get("crypto_category", "unknown"),
                  "fund_structure": fund_structure,
                  "volume_basis": "provider aggregate; venue liquidity unverified" if kind == "crypto" else "provider reported volume"}
    cap = {}
    if kind == "stock":
        cap = archived_cap if archived_cap is not None else valuation_snapshot(settings, symbol, cutoff)
    membership["classification_sha256"] = fingerprint(membership)
    return membership, profile, cap


def assess_cap(settings, item, source, saved, clock):
    versions = ([saved] if saved else []) + [profile_cap(profile) for profile in available_profiles(
        settings, item.symbol, clock.now) if positive_number(profile["raw"].get("marketCap")) is not None]
    closes, splits = None, None
    if (available(source["available_at"], clock.now) and any(not record.get("regular_market_time") and
            record.get("regular_market_price") for record in versions)):
        try:
            bars = decode_price(settings, item, source)
            closes, splits = bars["Close"], bars["Stock Splits"]
        except (ValueError, OSError, KeyError):
            pass
    assessed = [(record, cap_session(record, item.market, clock, closes=closes, splits=splits,
                                     dated_quote_match_relative=settings["cap_dated_quote_match_relative"]))
                for record in versions or [{}]]
    selected = max(assessed, key=lambda pair: (
            pair[1]["cap_status"] == "fresh",
            pair[1]["cap_session_provenance"] in {"provider_regular_close_timestamp", "dated_provider_close_corroborated_by_cached_price"},
            pair[1]["cap_status"] == "stale", pair[1]["represented_session"] or "", pair[0].get("fetched_at", "")))
    return selected, assessed


def apply_caps(settings, rows, snapshots, quotes, clock, pinned, *, scope):
    if not snapshots:
        return
    selected, states = {}, {}
    for symbol, saved in snapshots.items():
        source = pinned[symbol]
        item = identify(symbol, source["metadata"])
        (selected[symbol], states[symbol]), assessed = assess_cap(settings, item, source, saved, clock)
        snapshots[symbol] = {"selected": selected[symbol], "assessments": [state for _, state in assessed]}
        factor = states[symbol]["cap_mark_to_close_factor"]
        states[symbol]["reported_market_cap"] = selected[symbol].get("market_cap")
        states[symbol]["market_cap_source"] = selected[symbol].get("source", "Yahoo valuation cache") if selected[symbol] else None
        if factor is not None:
            selected[symbol] = {**selected[symbol], "market_cap": float(selected[symbol]["market_cap"] * factor)}
    caps = market_cap_frame(list(selected), settings.prices, now=clock.now, snapshots=selected,
                            frozen_quotes=quotes, session_states=states).astype(object)
    caps = caps.where(pd.notna(caps), None)
    for symbol, cap in caps.to_dict("index").items():
        override = rows[symbol].get("override") or {}
        if override.get("market_cap_state") == "disputed":
            cap["fundamental.status"] = "unverified"
            cap["fundamental.reason"] = "disputed_share_basis"
            cap["fundamental.share_basis_status"] = "disputed"
        else:
            cap["fundamental.share_basis_status"] = "no_known_dispute"
        rows[symbol]["capitalization"] = cap
        if cap["fundamental.status"] == "fresh":
            rows[symbol]["cap_band"] = cap_band(cap[MARKET_CAP_USD], settings["cap_bands"])
            if scope == "us_large_cap":
                rows[symbol]["analysis_cap_band"] = cap_band(cap[MARKET_CAP_USD], settings["pilot_analysis_bands"])
        rows[symbol]["membership_sha256"] = fingerprint(rows[symbol])


def link_issuers(rows, profiles):
    """Link explicitly named share classes within the same Nasdaq reference feed."""
    classes = defaultdict(list)
    for symbol, profile in profiles.items():
        if profile.get("source_kind") != "nasdaq_screener" or symbol not in rows:
            continue
        name = profile["raw"].get("longName", "")
        match = re.fullmatch(r"(.+?)\s+Class\s+([A-Z0-9-]+)\s+(?:Common Stock|Capital Stock|Ordinary Shares).*",
                             name.strip(), flags=re.IGNORECASE)
        if match:
            classes[rows[symbol]["market"], match[1].casefold()].append((symbol, match[2].upper()))
    for (market, issuer_name), candidates in classes.items():
        known = {rows[s]["issuer"] for s, _ in candidates if rows[s]["issuer_verified"]}
        if len({cls for _, cls in candidates}) > 1 and len(known) <= 1:
            issuer = next(iter(known), f"nasdaq-name:{market}:{issuer_name}")
            for s, _ in candidates:
                rows[s].update(issuer=issuer, issuer_verified=True, issuer_identity_source="Nasdaq explicit share-class names")
    listings = defaultdict(list)
    for symbol, row in rows.items():
        listings[row["issuer"]].append(symbol)
    for row in rows.values():
        row["listing_symbols"] = sorted(listings[row["issuer"]])
        row["classification_sha256"] = fingerprint({k: v for k, v in row.items() if k != "classification_sha256"})


def pilot_symbols(settings, cutoff, minimum, quotes):
    """Use cap metadata to select price files without reading the entire OHLCV universe."""
    candidates = set()
    rates = {"USD": 1.0, **{currency: quote[2] for currency, quote in quotes.items() if quote[2]}}

    def eligible(cap, currency, fetched):
        value, rate = positive_number(cap), rates.get(currency)
        if value is None or not rate or not available(fetched, cutoff):
            return False
        return value / rate > minimum

    valuation_root = settings.prices.cache_dir / "yahoo/valuations"
    for path in valuation_root.glob("*.json"):
        try:
            saved = read_json(path)
            if eligible(saved.get("market_cap"), saved.get("market_cap_currency"), saved.get("fetched_at")):
                candidates.add(path.stem)
        except (OSError, ValueError, TypeError):
            continue
    for folder in (settings.data / "profiles").glob("*"):
        profile = latest_profile(settings, folder.name, cutoff)
        if profile is None:
            continue
        raw = profile["raw"]
        if eligible(raw.get("marketCap"), raw.get("currency"), profile["available_at"]):
            candidates.add(folder.name)
    return candidates
