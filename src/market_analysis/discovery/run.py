"""Freeze cache inputs, run local discovery and commit immutable run bundles."""
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from itertools import islice
from pathlib import Path
import shutil
from uuid import uuid4

from filelock import FileLock
import pandas as pd

from ..assets import audit_assets, consolidate_assets, sha256
from ..calendars import MarketClock, utc_timestamp
from ..constants import MARKETS
from ..market_caps import MARKET_CAP_USD, USD_FX_SYMBOLS, usd_fx_rate
from ..metrics import METRIC_VERSION
from ..storage import atomic_parquet
from ..utils import atomic_json, package_versions
from .divergence import divergences
from .events import build_event_calendar, tag_context
from .groups import cohorts, compare_groups, make_benchmarks, peer_context
from .inputs import (apply_caps, available, asset_type, classifications, date, decode_price, fingerprint, identify,
                     inventory, link_issuers, pilot_symbols, read_json)
from .listings import listing_asset, us_listings
from .relationships import all_relationships
from .settings import HORIZONS, RULE_VERSION, SCHEMA
from .technical import cached_features, instrument_candidates


PILOT_CAP_USD = 10_000_000_000


def previous_run(settings, cutoff, scope):
    candidates = []
    for path in settings.runs.glob("*/manifest.json"):
        manifest = read_json(path)
        if (manifest.get("scope", "full_cache") == scope and manifest.get("as_of")
                and utc_timestamp(manifest["as_of"]) < cutoff):
            candidates.append((manifest["as_of"], path.parent))
    return max(candidates)[1] if candidates else None


@contextmanager
def stage(destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.parent / f".{destination.name}.{uuid4().hex}.tmp"
    temporary.mkdir()
    try:
        yield temporary
        if destination.exists():
            raise ValueError(f"Discovery bundle already exists: {destination}")
        temporary.rename(destination)
        try:
            register(destination)
        except Exception:
            # Keep the verified analytical files recoverable after an asset error.
            raise
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)


def register(folder):
    from ..paths import PROJECT_DIR

    if not folder.is_relative_to(PROJECT_DIR):
        return
    assets = [p for p in folder.rglob("*") if p.is_file() and p.suffix in {".png", ".parquet"}]
    if assets:
        consolidate_assets(paths=assets)
        result = audit_assets(paths=assets)
        if result["errors"]:
            raise ValueError(f"Discovery asset audit failed: {result['errors'][0]}")


def write_manifest(folder, manifest):
    files = {p.relative_to(folder).as_posix(): sha256(p) for p in sorted(folder.rglob("*")) if p.is_file()}
    atomic_json(folder / "manifest.json", {**manifest, "schema": SCHEMA, "files": files})


def load_bundle(path):
    path = Path(path).resolve()
    manifest = read_json(path / "manifest.json")
    if manifest["schema"] != SCHEMA:
        raise ValueError(f"Unsupported discovery record schema: {manifest['schema']}")
    for relative, digest in manifest["files"].items():
        target = path / relative
        if not target.absolute().is_relative_to(path) or ".." in Path(relative).parts or sha256(target) != digest:
            raise ValueError(f"Discovery artifact checksum mismatch: {target}")
    return path, manifest


def rule_clock(settings, cutoff):
    # Covers the longest daily history window and leaves room for holidays.
    years = (settings["history_sessions"] // 220) + 2
    start = cutoff.tz_localize(None).normalize() - pd.DateOffset(years=years)
    return MarketClock(cutoff, max(start, pd.Timestamp("1991-01-01")), settings["close_delay_minutes"])


def freeze(settings, cutoff, *, scope="full_cache", clock=None, listings=None, progress=print, archive=None):
    pinned, members, profiles, caps, missing = {}, {}, {}, {}, {}
    cache_lock = settings.prices.cache_dir / ".update.lock"
    # All normal price writers and price consolidation share this lock. Asset
    # objects remain at stable hashes once the live aliases are released.
    lock = FileLock(str(cache_lock), timeout=30) if cache_lock.parent.is_dir() else nullcontext()
    with lock:
        symbols, context = None, set()
        if scope == "us_listed":
            context = {settings["benchmarks"].get("US"), *USD_FX_SYMBOLS.values()} - {None}
            symbols = set(listings) | context
        if scope == "us_large_cap":
            context = {settings["benchmarks"].get("US"), *USD_FX_SYMBOLS.values()} - {None}
            fx = {symbol: source for symbol, item, source, _ in inventory(settings, symbols=USD_FX_SYMBOLS.values()) if item}
            quotes = frozen_fx(settings, cutoff, fx, clock or rule_clock(settings, cutoff))
            symbols = pilot_symbols(settings, cutoff, PILOT_CAP_USD, quotes) | context
        archived_caps = archive or {}
        for index, (symbol, item, price, issues) in enumerate(inventory(settings, pin=True, symbols=symbols), 1):
            listed = (listings or {}).get(symbol)
            if listed:
                cached_kind = asset_type(item) if item and item.market == "US" else None
                official_kind = listing_asset(listed, cached_kind)
                if cached_kind not in {"stock", "etf"} or official_kind is None:
                    missing[symbol] = {"symbol": symbol, "name": listed[0]["name"], "market": "US",
                                       "asset_type": official_kind or "unresolved", "status": "unresolved",
                                       "reason": "US listing type or cached price identity could not be verified", "files": issues}
                    continue
                item = replace(item, asset_type=official_kind, name=listed[0]["name"])
            if item:
                if scope == "us_large_cap" and symbol not in context and (item.market != "US" or asset_type(item) != "stock"):
                    continue
                member, profile, cap = classifications(settings, item, cutoff, archived_cap=archived_caps.get(symbol))
                if listed:
                    member.update(name=listed[0]["name"], listing_records=listed,
                                  listing_kind=listed[0]["kind"], cached_asset_type=cached_kind,
                                  listing_type_source=("cache_identity_for_unresolved_listing" if all(r["kind"] == "unresolved" for r in listed)
                                                       else "exchange_directory"))
                members[symbol] = member
                pinned[symbol] = price
                if issues:
                    pinned[symbol]["other_sources"] = issues
                if profile:
                    profiles[symbol] = profile
                if member["asset_type"] == "stock":
                    caps[symbol] = cap
            elif symbols is None or symbol in context:
                missing[symbol] = {"symbol": symbol, "status": "unresolved", "reason": "No verified cache revision",
                                   "files": issues}
            if progress and index % 5000 == 0:
                progress(f"Inventoried {index:,} cached symbols")
        if listings:
            for symbol, rows in listings.items():
                if symbol not in members and symbol not in missing:
                    kind = listing_asset(rows)
                    mapping_needed = all(r.get("unresolved_reason") == "symbol_mapping" for r in rows)
                    missing[symbol] = {"symbol": symbol, "name": rows[0]["name"], "market": "US",
                                       "asset_type": kind or "unresolved",
                                       "status": "missing" if kind and not mapping_needed else "unresolved",
                                       "reason": ("Official listing symbol has no verified cache mapping" if mapping_needed else
                                                  "No cached daily price history for this listing" if kind else
                                                  "Uncertain listing classification and no cached identity")}
    link_issuers(members, profiles)
    return pinned, members, profiles, caps, missing


def prepare_prices(settings, cutoff, pinned, membership, missing, clock, *, progress=print):
    observations = dict(missing)
    dates, schedules, returns, volumes, schedules_meta = {}, {}, defaultdict(dict), defaultdict(dict), {}
    for market in sorted({member["market"] for member in membership.values()}):
        try:
            current = clock.latest_completed(market)
            weekly_rule = "W-SUN" if market == "CRYPTO" else "W-FRI"
            weekly = clock.completed_weeks(market, weekly_rule)["session"].iloc[-1]
            schedule = clock.schedule(market).loc[:current].tail(settings["history_sessions"])
            dates[market], schedules[market] = (current, weekly), schedule
            schedules_meta[market] = {"latest_session": date(current), "latest_week_session": date(weekly),
                                      "calendar": MARKETS[market][0], "timezone": MARKETS[market][1],
                                      "sha256": fingerprint(list(zip(schedule.index.astype(str), schedule["close"].astype(str))))}
        except (ValueError, KeyError, IndexError) as exc:
            schedules_meta[market] = {"reason": str(exc)}

    def prepare(symbol):
        market = membership[symbol]["market"]
        try:
            override = membership[symbol].get("override") or {}
            if override.get("price_continuity") == "disputed":
                raise ValueError(override.get("reason", "Provider share-basis continuity is disputed"))
            if market not in dates:
                raise ValueError(schedules_meta[market]["reason"])
            item = identify(symbol, pinned[symbol]["metadata"])
            if membership[symbol].get("listing_records"):
                item = replace(item, asset_type=membership[symbol]["asset_type"])
            row, daily, volume, reused = cached_features(
                settings, item, pinned[symbol], clock, schedules[market], *dates[market], schedules_meta[market]["sha256"])
            return symbol, row, daily, volume, reused
        except (OSError, ValueError, TypeError, KeyError, IndexError) as exc:
            return symbol, {"symbol": symbol, "status": "unresolved", "reason": str(exc), "returns": {}}, None, None, False

    reused_count = 0
    symbols = iter(sorted(pinned))
    with ThreadPoolExecutor(max_workers=settings["workers"]) as workers:
        while batch := list(islice(symbols, settings["batch_size"])):
            for symbol, row, daily, volume, reused in workers.map(prepare, batch):
                m, source = membership[symbol], pinned[symbol]
                row.update({key: m[key] for key in ("market", "asset_type", "sector", "industry", "currency", "cap_band")})
                row["name"] = m.get("name", source["metadata"].get("name", symbol))
                row["fund_structure"] = m.get("fund_structure")
                row["source_sha256"] = source["sha256"]
                row["source_available_at"] = source["available_at"]
                row["as_known_price_revision"] = available(source["available_at"], cutoff)
                row["price_basis"] = "adjusted returns; provider close for quote levels"
                if m["asset_type"] not in {"stock", "etf", "crypto"}:
                    row["exclusion"] = "context only"
                if m["fund_structure"] in {"leveraged", "inverse", "leveraged_inverse"}:
                    row["exclusion"] = "leveraged or inverse fund"
                observations[symbol] = row
                if daily is not None:
                    returns[m["market"]][symbol], volumes[m["market"]][symbol] = daily, volume
                reused_count += reused
            if progress and (len(observations) % 2048 < settings["batch_size"] or len(observations) == len(pinned) + len(missing)):
                progress(f"Prepared prices for {len(observations):,} symbols; reused {reused_count:,}")
    panels = {m: pd.DataFrame(values, index=schedules[m].index) for m, values in returns.items()}
    volume_panels = {m: pd.DataFrame(values, index=schedules[m].index) for m, values in volumes.items()}
    return observations, panels, volume_panels, schedules_meta, reused_count


def frozen_fx(settings, cutoff, pinned, clock):
    expected = clock.latest_completed("FX")
    quotes = {}
    for currency, symbol in USD_FX_SYMBOLS.items():
        if symbol not in pinned:
            continue
        source = pinned[symbol]
        if not available(source["available_at"], cutoff):
            continue
        try:
            item = identify(symbol, source["metadata"])
            prices = decode_price(settings, item, source).loc[:expected]
            if not prices.empty:
                quotes[currency] = (symbol, date(prices.index[-1]), usd_fx_rate(currency, item, prices["Close"].iloc[-1]))
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return quotes


def refresh_us_benchmark(settings, *, progress=print):
    """Update the configured US index alone through the shared price workflow."""
    from ..engine import MarketReport

    symbol = settings["benchmarks"]["US"]
    row = next(inventory(settings, symbols=[symbol]), None)
    if row is None or row[1] is None or row[1].market != "US" or row[1].asset_type != "index":
        raise ValueError(f"Unverified US benchmark identity for {symbol}")
    _, item, revision, _ = row
    now = utc_timestamp()
    expected = rule_clock(settings, now).latest_completed("US")
    if revision["metadata"].get("last_date") == date(expected):
        return f"{symbol} cache already represents completed session {date(expected)}"
    history_start = revision["metadata"].get("history_checked_start") or revision["metadata"].get("first_date")
    config = replace(settings.prices, data_mode="update", cache_format=revision["format"],
                     fetch_start=history_start, extended_quotes=False, quarantine_invalid_rows=True)
    report = MarketReport(config, [item], progress=progress)
    status = report.update()
    assets = [p for p in report.cache.paths(symbol) if p.is_file()]
    with FileLock(str(config.cache_dir / ".update.lock"), timeout=30):
        consolidate_assets(paths=assets)
        finding = audit_assets(paths=assets)
    if finding["errors"]:
        raise ValueError(f"Benchmark asset audit failed: {finding['errors'][0]}")
    return status.to_string(index=False)


def rank_candidates(settings, membership, observations, benchmarks, alerts_by_symbol, group_records):
    candidates = []
    by_group = {(r["market"], r["sector"], r["horizon"]): r for r in group_records if r["level"] == "sector"}
    size_groups = defaultdict(list)
    for g in group_records:
        if g["level"] in {"sector_size", "industry_size"} and g["status"] == "normal" and g["cap_band"] != "unclassified":
            size_groups[g["market"], g["sector"], g["industry"], g["horizon"]].append(g)
    for symbol, membership_row in membership.items():
        row = observations[symbol]
        if membership_row["market"] not in benchmarks:
            continue
        if (membership_row.get("override") or {}).get("price_continuity") == "disputed":
            continue
        benchmark = benchmarks[membership_row["market"]]
        leadership = defaultdict(list)
        m = membership_row
        if m["asset_type"] == "stock" and m["cap_band"] != "unclassified" and m["sector"] != "unknown":
            for horizon, index in zip(HORIZONS, (1, 2, 4, 5)):
                window = settings["stock_windows"][index]
                local = size_groups[m["market"], m["sector"], m["industry"], horizon]
                local = local or size_groups[m["market"], m["sector"], "", horizon]
                own = row["returns"].get(str(window))
                for group in local:
                    if (own is not None and 0 < own < group["equal_weight_return"]
                            and group["cap_band"] != m.get("analysis_cap_band", m["cap_band"])):
                        leadership[horizon].append(group["id"])
        items = instrument_candidates(settings, row, m, benchmark["returns"], alerts_by_symbol.get(symbol, ()), leadership)
        for candidate in items:
            group = by_group.get((candidate["market"], candidate["sector"], candidate["horizon"]), {})
            candidate["group_participation"] = group.get("advancing") if group.get("status") == "normal" else None
            strength = candidate["relative_return"]
            if (group.get("status") == "normal" and group.get("advancing") is not None and group["advancing"] > .5
                    and strength is not None and strength > 0):
                candidate["context"] = "rotation_candidate"
            if candidate["setup"] in {"support_reclaim", "spring_test"} and candidate["return"] < 0:
                candidate["context"] = "contrarian_recovery_candidate"
            candidate["benchmark"] = benchmark["id"]
            candidate["fund_structure"] = membership_row["fund_structure"]
        candidates.extend(items)

    def ordering(c):
        rebound = c["setup"] in {"support_reclaim", "spring_test"}
        strength = c["relative_return"] if c["relative_return"] is not None else c["return"]
        return (c["state"] != "confirmed", -strength, c["reclaim_quality_atr"] if rebound else 0,
                -(c["persistence"] or 0), -(c["group_participation"] or 0), -(c["relative_volume"] or 0), c["symbol"])

    candidates.sort(key=lambda c: (c["horizon"], *ordering(c), c["market"], c["setup"]))
    ranks = Counter()
    by_symbol_horizon = defaultdict(list)
    for c in candidates:
        group_key = tuple(c[field] for field in ("market", "asset_type", "setup", "horizon"))
        ranks[group_key] += 1
        c["rank"] = ranks[group_key]
        by_symbol_horizon[c["symbol"], c["horizon"]].append(c["id"])
    for c in candidates:
        alternatives = by_symbol_horizon[c["symbol"], c["horizon"]]
        c["alternatives"] = [candidate for candidate in alternatives if candidate != c["id"]]
        c["primary"] = c["id"] == alternatives[0]

    queue, unique = [], set()
    ordered = sorted(candidates, key=lambda c: (c["state"] != "confirmed", c["rank"], *ordering(c)[1:]))
    for horizon in HORIZONS:
        count, industries = 0, Counter()
        for c in ordered:
            if c["horizon"] != horizon or not c["primary"]:
                continue
            symbol = c["symbol"]
            industry = c["industry"]
            if industry != "unknown" and industries[industry] >= settings["queue_per_industry"]:
                continue
            if symbol not in unique and len(unique) == settings["queue_max_unique"]:
                continue
            unique.add(symbol)
            industries[industry] += 1
            queue.append(c)
            count += 1
            if count == settings["queue_per_horizon"]:
                break
    return candidates, queue


def scan(settings, cutoff, *, scope="full_cache", progress=print):
    created = utc_timestamp()
    if cutoff > created:
        raise ValueError("Discovery cutoff cannot be in the future")
    clock = rule_clock(settings, cutoff)
    listings, listing_sources, unresolved_listings = None, [], []
    if scope == "us_listed":
        listings, listing_sources, unresolved_listings = us_listings(settings, cutoff)
        if progress:
            progress(f"Reconciled {len(listings):,} US stock, ETF or identity-pending listings from official directories")
    from ..fundamentals.store import Store
    from ..fundamentals.research import archived_quotes

    fundamentals = Store(settings.prices.cache_dir)
    fundamentals_pin = [path.stem for path in fundamentals.commits()]
    archive = archived_quotes(fundamentals, cutoff, fundamentals_pin)
    pinned, members, profiles, caps, missing = freeze(settings, cutoff, scope=scope, clock=clock, listings=listings,
                                                       progress=progress, archive=archive)
    apply_caps(settings, members, caps, frozen_fx(settings, cutoff, pinned, clock), clock, pinned, scope=scope)
    exclusions = Counter()
    if scope == "us_large_cap":
        kept = set()
        for symbol, member in members.items():
            if symbol == settings["benchmarks"].get("US"):
                kept.add(symbol)
                continue
            if member["asset_type"] == "fx":
                continue
            capitalization = member.get("capitalization", {})
            value = capitalization.get(MARKET_CAP_USD)
            if capitalization.get("fundamental.status") == "fresh" and value is not None and value > PILOT_CAP_USD:
                kept.add(symbol)
            else:
                reason = ("market_cap_not_above_threshold" if capitalization.get("fundamental.status") == "fresh"
                          else capitalization.get("fundamental.reason", "unknown_capitalization"))
                exclusions[reason] += 1
        missing = {symbol: row for symbol, row in missing.items() if symbol == settings["benchmarks"].get("US")}
        fx_inputs = {s: pinned[s] for s in pinned if s in USD_FX_SYMBOLS.values()}
        pinned, members, profiles, caps = ({s: values[s] for s in sorted(kept) if s in values}
                                           for values in (pinned, members, profiles, caps))
        if progress:
            progress(f"US large-cap pilot selected {sum(m['asset_type'] == 'stock' for m in members.values()):,} stocks")
    elif scope == "us_listed":
        fx_inputs = {s: pinned.pop(s) for s in USD_FX_SYMBOLS.values() if s in pinned}
        for symbol in fx_inputs:
            members.pop(symbol, None)
    else:
        fx_inputs = {}
    observations, panels, volumes, calendars, reused = prepare_prices(
        settings, cutoff, pinned, members, missing, clock, progress=progress)
    old = previous_run(settings, cutoff, scope)
    historical = load_bundle(old)[1] if old else None
    groups = {key: value for key, value in cohorts(members, observations).items() if key[0] in panels}
    benchmarks, benchmark_meta = make_benchmarks(settings, panels, members, observations, groups)
    for row in observations.values():
        benchmark = benchmark_meta.get(row.get("market"), {})
        row["benchmark"] = benchmark.get("id")
        if "returns" not in row:
            continue
        broad = benchmark.get("returns", {})
        row["benchmark_relative_returns"] = {window: change - broad[window] if change is not None and broad.get(window) is not None
                                               else None for window, change in row["returns"].items()}
        if row.get("asset_type") == "crypto" and benchmark.get("id") == "BTC-USD":
            row["btc_relative_returns"] = {window: (1 + change) / (1 + broad[window]) - 1
                                           if change is not None and broad.get(window) is not None and broad[window] > -1
                                           else None for window, change in row["returns"].items()}
    old_groups = read_json(old / "groups.json") if old else []
    group_rows, group_series, group_meta = compare_groups(
        settings, members, observations, groups, panels, benchmark_meta, old_groups)
    peers, definitions = peer_context(settings, members, panels, groups)
    event_calendar = build_event_calendar(settings, cutoff, clock, fundamentals=fundamentals, pinned=fundamentals_pin)
    alerts, clusters, by_symbol = divergences(settings, panels, volumes, peers, definitions, members, observations,
                                            groups, calendar=event_calendar)
    candidates, queue = rank_candidates(settings, members, observations, benchmark_meta, by_symbol, group_rows)
    if progress:
        progress(f"Comparing return relationships for {len(group_meta):,} cohorts")
        if queue:
            progress("Frozen chart queue: " + ", ".join(dict.fromkeys(c["symbol"] for c in queue)))
    old_relationships = read_json(old / "relationships.json") if old else []
    relationships, relation_changes, learned = all_relationships(
        settings, panels, group_series, group_meta, peers, definitions, members, benchmarks, benchmark_meta,
        queue, old_relationships)
    peers_latest = {r["left"]: r for r in relationships if r["kind"] == "stock_vs_peers" and r["window"] == 60}
    for alert in alerts:
        rel = peers_latest.get(alert["symbol"])
        if rel:
            alert["relationship_context"] = {key: rel[key] for key in ("pearson", "market_adjusted", "coverage", "start", "end")}
    if progress:
        progress(f"Prepared {len(candidates):,} setup observations and {len(queue)} research packets")
    from .report import create_briefing, research_charts, track_previous

    for alert in alerts:
        if alert["market"] in panels and alert["event_date"]:
            stamp = clock.schedule(alert["market"]).at[pd.Timestamp(alert["event_date"]), "close"]
            alert["available_at"] = (stamp + pd.Timedelta(minutes=settings["close_delay_minutes"])).isoformat()

    digest = fingerprint([settings.config_sha256, RULE_VERSION, METRIC_VERSION, cutoff.isoformat(), scope,
                          event_calendar["fundamentals_commits"],
                          calendars, {s: (v["sha256"], v["metadata_sha256"]) for s, v in pinned.items()},
                          members, caps, missing, listing_sources, event_calendar["sources"],
                          historical["run_id"] if historical else None])
    run_id = f"{cutoff.strftime('%Y%m%dT%H%M%SZ')}_{digest[:12]}"
    destination = settings.runs / run_id
    coverage = Counter(row["status"] for row in observations.values())
    if destination.exists():
        load_bundle(destination)
        return destination, dict(coverage)
    changes = track_previous(settings, cutoff, pinned, old, candidates, observations, alerts, relation_changes)
    market_counts = Counter((row.get("market", "unresolved"), row["status"]) for row in observations.values())
    with stage(destination) as folder:
        chart_links = research_charts(settings, folder, queue, pinned, clock, calendars)
        packets = []
        for candidate in queue:
            symbol = candidate["symbol"]
            schedule = clock.schedule(candidate["market"])
            prior = schedule.loc[:candidate["event_date"]].index[-2:]
            packets.append({**candidate, "chart": chart_links.get(candidate["id"]),
                            "price_observation": observations[symbol], "membership": members[symbol],
                            "group_context": [r for r in group_rows if r["market"] == candidate["market"] and
                                              r["horizon"] == candidate["horizon"] and (
                                                  r["level"] == "market" and r["asset_type"] == candidate["asset_type"] or
                                                  r["level"] == "sector" and r["sector"] == candidate["sector"])],
                            "relationships": [r for r in relationships if symbol in (r["left"], r["right"]) and
                                              r["window"] == 60],
                            "divergences": by_symbol.get(symbol, []),
                            "event_context": tag_context(event_calendar, symbol, candidate["market"], candidate["event_date"],
                                                         date(prior[0]) if len(prior) == 2 else None),
                            "related_companies": definitions.get(symbol, {}).get("members", []),
                            "hypotheses": ["Company event", "Industry rotation", "Macro repricing", "Mechanical flows"],
                            "disconfirmation": ["No matching primary-source event", "Peer move reverses",
                                                 "Break of the frozen structural invalidation"],
                            "leadership_status": "exploratory hypothesis", "evidence_status": "pending"})
        for name, data in {
            "inputs": {"prices": pinned, "fx_inputs": fx_inputs, "profiles": profiles, "capitalization": caps, "calendars": calendars,
                       "benchmarks": benchmark_meta, "event_sources": event_calendar["sources"],
                       "fundamentals_commits": event_calendar["fundamentals_commits"],
                       "listing_sources": listing_sources,
                       "config": settings.rules, "input_sha256": digest},
            "membership": list(members.values()), "observations": list(observations.values()), "groups": group_rows,
            "group_definitions": group_meta, "relationships": relationships, "relationship_changes": relation_changes,
            "market_event_context": {k: event_calendar[k] for k in ("sources", "schedules", "events")},
            "price_groups": learned, "divergences": alerts, "clusters": clusters,
            "candidates": candidates, "research_queue": packets, "changes": changes,
        }.items():
            atomic_json(folder / f"{name}.json", data, compact=True)
        if listings is not None:
            atomic_json(folder / "listing_universe.json", {"listings": listings, "sources": listing_sources,
                                                           "unresolved_symbol_mappings": unresolved_listings}, compact=True)
        for market, series in group_series.items():
            series = series.assign(benchmark=benchmarks[market])
            atomic_parquet(series, folder / "series" / f"{market}.parquet", index=True)
        coverage_info = {"scope": scope, "scope_exclusions_after_cap_prefilter": dict(exclusions),
                         "status": dict(coverage), "markets": {f"{m}:{s}": n for (m, s), n in sorted(market_counts.items())},
                         "classification": dict(Counter("unknown" if m["sector"] == "unknown" else "classified"
                                                        for m in members.values() if m["asset_type"] == "stock")),
                         "asset_types": dict(Counter(m["asset_type"] for m in members.values())),
                         "unresolved_reasons": dict(Counter(r.get("reason", "unspecified") for r in observations.values()
                                                            if r["status"] == "unresolved"))}
        stocks = [m for m in members.values() if m["asset_type"] == "stock"]
        coverage_info["pilot_coverage"] = {
            "stock_listings": len(stocks), "independent_issuers": len({m["issuer"] for m in stocks}),
            "industry_classified": sum(m["industry"] != "unknown" for m in stocks),
            "known_multi_listing_issuers": len({m["issuer"] for m in stocks if len(m["listing_symbols"]) > 1}),
            "capitalization_session_provenance": dict(Counter(m.get("capitalization", {}).get("fundamental.cap_session_provenance", "unknown") for m in stocks)),
            "qualified_sector_cap_cells": sum(g["level"] == "sector_size" and g["horizon"] == "month" and
                                              g["status"] == "normal" for g in group_rows),
            "event_tag_counts": {kind: dict(Counter(a["event_context"][kind]["status"] for a in alerts))
                                 for kind in ("earnings", "index_rebalance", "options_expiry")},
            "market_volume_context_count": sum(a["volume_context_coverage"] == "available" for a in alerts),
            "peer_move_sensitivity": {str(floor): sum(a.get("opposite_threshold_sensitivity", {}).get(str(floor), False)
                                                      for a in alerts) for floor in settings["peer_move_sensitivity"]},
            "prominent_group_relationship_changes": sum(r["prominent"] for r in relation_changes),
        }
        if listings is not None:
            coverage_info["listing_scope"] = {"tracked_listings": len(listings), "unresolved_symbol_mappings": len(unresolved_listings),
                                              "directory_sources": listing_sources,
                                              "by_asset_and_status": dict(Counter(f"{r['asset_type']}:{r['status']}" for s, r in observations.items()
                                                                                 if s in listings)),
                                              "listing_type_differences": sum(m.get("listing_records") is not None and
                                                                              m["asset_type"] != m["cached_asset_type"] for m in members.values()),
                                              "etfs_with_exposure_classification": sum(m["asset_type"] == "etf" and
                                                                                       m.get("exposure") != "unknown" for m in members.values())}
        create_briefing(folder, cutoff.isoformat(), coverage_info, group_rows, relationships, relation_changes,
                        learned, alerts, clusters, packets, changes, benchmark_meta, observations if listings is not None else None)
        write_manifest(folder, {"kind": "scan", "rules": RULE_VERSION, "metric_version": METRIC_VERSION,
                                "run_id": run_id, "as_of": cutoff.isoformat(), "created_at": created.isoformat(),
                                "archived_at": utc_timestamp().isoformat(),
                                "input_sha256": digest, "config_sha256": settings.config_sha256,
                                "previous_run": historical["run_id"] if historical else None,
                                "mode": "current_cohort_exploration", "scope": scope, "feature_cache_hits": reused,
                                "runtime": package_versions(), "coverage": coverage_info})
    return destination, dict(coverage)
