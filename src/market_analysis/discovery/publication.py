"""Reviewed evidence, conditional long plans, and immutable publication revisions."""
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlparse

from filelock import FileLock
import pandas as pd

from ..calendars import utc_timestamp
from ..plans import TradePlan
from ..storage import atomic_csv
from ..utils import atomic_json
from .inputs import cache_inventory, choose_revision, date, decode_price, fingerprint, read_json, timestamp
from .report import _section, render_html, research_charts
from .run import load_bundle, rule_clock, stage, write_manifest
from .settings import HORIZONS, RULE_VERSION, SCHEMA
from .technical import finite

STATES = {"pending", "supported", "mixed", "contradicted", "unavailable"}
MANAGEMENT = {
    "week": {"review": "Daily; reassess at the end of the week", "trailing": "Review against newly confirmed daily higher lows",
             "expiry_sessions": 5},
    "month": {"review": "Daily; reassess weekly", "trailing": "Review against newly confirmed daily swing lows", "expiry_sessions": 21},
    "six_months": {"review": "Weekly and at reporting milestones", "trailing": "Review against newly confirmed weekly higher lows",
                   "expiry_sessions": 126},
    "year": {"review": "Weekly structure; reporting-period thesis checks and quarterly valuation updates",
             "trailing": "Review against newly confirmed weekly higher lows", "expiry_sessions": 252},
}
CAUSES = {"company_specific", "industry_wide", "macro_related", "mechanical", "unexplained"}


def require_text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be nonempty text")
    return value.strip()


def required_time(value, label):
    result = timestamp(value)
    if result is None:
        raise ValueError(f"{label} requires a timezone-aware timestamp")
    return result


def evidence_records(document, parent, candidates, now):
    if document.get("schema") != SCHEMA or document.get("run_id") != parent["run_id"]:
        raise ValueError("Evidence schema or discovery run ID does not match")
    cutoff = utc_timestamp(parent["as_of"])
    sources = {}
    for source in document.get("sources", []):
        identity = require_text(source.get("id"), "evidence source ID")
        if identity in sources:
            raise ValueError(f"Duplicate evidence source {identity}")
        for field in ("name", "paraphrase"):
            require_text(source.get(field), field)
        url = urlparse(require_text(source.get("url"), "source URL"))
        if url.scheme not in {"https", "http", "file"}:
            raise ValueError(f"Unsupported evidence URL for {identity}")
        observed = required_time(source.get("published_at"), f"{identity} published_at")
        available = required_time(source.get("available_at"), f"{identity} available_at")
        captured = required_time(source.get("captured_at"), f"{identity} captured_at")
        if not observed <= available <= cutoff or not available <= captured <= now:
            raise ValueError(f"Evidence outside the frozen analysis cutoff or inconsistent timestamps: {identity}")
        claims = source.get("numeric_claims", [])
        if not isinstance(claims, list):
            raise ValueError(f"{identity} numeric_claims must be an array")
        for claim in claims:
            for key in ("value", "unit", "attribution"):
                if key not in claim or claim[key] is None:
                    raise ValueError(f"Missing {key} in {identity} numeric claim")
        sources[identity] = dict(source)

    reviewed = {}
    for record in document.get("reviews", []):
        cid = record.get("candidate_id")
        if cid not in candidates or cid in reviewed:
            raise ValueError(f"Unknown or duplicate research candidate {cid}")
        status = record.get("status")
        if status not in STATES:
            raise ValueError(f"Unknown research state {status}")
        if not isinstance(record.get("source_ids", []), list):
            raise ValueError(f"{cid} source_ids must be an array")
        ids = list(record.get("source_ids", []))
        if any(source not in sources for source in ids):
            raise ValueError(f"{cid} references an unknown source")
        if status != "pending":
            require_text(record.get("reviewer"), "reviewer")
            require_text(record.get("assessment"), "assessment")
            stamp = required_time(record.get("reviewed_at"), "reviewed_at")
            if stamp > now or any(utc_timestamp(sources[s]["captured_at"]) > stamp for s in ids):
                raise ValueError(f"{cid} review predates evidence capture or is in the future")
            if record.get("explanation") not in CAUSES:
                raise ValueError(f"{cid} needs a valid explanation classification")
            if status in {"supported", "mixed", "contradicted"} and not ids:
                raise ValueError(f"{cid} needs reviewed sources")
        reviewed[cid] = dict(record)
    return sources, reviewed


def technical_refresh(settings, now, candidates, original):
    inventory = cache_inventory(settings)
    clock = rule_clock(settings, now)
    refreshed = {}
    cache_lock = settings.prices.cache_dir / ".update.lock"
    if not cache_lock.parent.exists():
        return refreshed, clock
    with FileLock(str(cache_lock), timeout=30):
        for symbol in sorted({candidate["symbol"] for candidate in candidates}):
            if symbol not in inventory:
                refreshed[symbol] = {"reason": "Price cache revision is unavailable"}
                continue
            try:
                item, record, _ = choose_revision(settings, symbol, inventory[symbol], pin=True)
                if item is None:
                    raise ValueError("Price identity is unavailable")
                expected = clock.latest_completed(item.market)
                raw = decode_price(settings, item, record).loc[:expected]
                if raw.empty:
                    raise ValueError("No completed price bars")
                old_date = pd.Timestamp(original[symbol]["close_date"])
                previous = finite(raw.at[old_date, "Close"]) if old_date in raw.index else None
                # Price levels from the original report are meaningful only on the
                # original share basis, including after a provider revision.
                same_basis = previous is not None and abs(previous / original[symbol]["close"] - 1) < 0.0001
                after = raw.loc[raw.index > old_date]
                gaps = clock.sessions(item.market, old_date, expected).difference(raw.index)
                refreshed[symbol] = {"record": record, "market": item.market, "latest": date(raw.index[-1]),
                                     "expected": date(expected), "close": float(raw["Close"].iloc[-1]),
                                     "fresh": raw.index[-1] == expected, "missing_sessions": list(gaps.astype(str)),
                                     "same_basis": bool(same_basis and not after["Stock Splits"].gt(0).any()),
                                     "post_signal_low": finite(after["Low"].min())}
            except (OSError, ValueError, TypeError, KeyError, IndexError) as exc:
                refreshed[symbol] = {"reason": str(exc)}
    return refreshed, clock


def session_window(clock, market, now, horizon, crypto):
    schedule = clock.schedule(market, end=now.tz_localize(None).normalize() + pd.Timedelta(days=440))
    opening = schedule.get("open")
    if opening is None:
        opening = pd.Series(schedule.index.tz_localize("UTC"), index=schedule.index)
    sessions = schedule.index[pd.to_datetime(opening, utc=True).ge(now)]
    n = MANAGEMENT[horizon]["expiry_sessions"]
    if crypto:
        n = {"week": 7, "month": 30, "six_months": 180, "year": 365}[horizon]
    if len(sessions) < n:
        raise ValueError("Calendar does not reach the plan expiry")
    return sessions, sessions[n - 1]


def reward_risk(entry, stop, target, bps):
    cost = bps / 10000
    initial = entry * (1 + cost)
    return (target * (1 - cost) - initial) / (initial - stop * (1 - cost))


def build_plan(settings, candidate, review, sources, refresh, clock, now):
    p = {**candidate, "candidate_id": candidate["id"], "evidence_status": review.get("status", "pending"),
         "assessment": review.get("assessment"), "explanation": review.get("explanation", "unexplained"),
         "contradictions": review.get("contradictions", []), "source_ids": review.get("source_ids", []),
         "published_at": now.isoformat(), "status": "watchlist", "target": None, "reward_risk": {},
         "review": MANAGEMENT[candidate["horizon"]]["review"], "trailing": MANAGEMENT[candidate["horizon"]]["trailing"],
         "entry_rule": "Entry trigger in the accepted price range during an eligible session",
         "execution_questions": ["Confirm executable liquidity, spread and stop handling with current venue quotes."],
         "technical_refresh": {key: val for key, val in refresh.items() if key != "record"}}
    reasons = []
    p["watchlist_reasons"] = reasons
    p["entry_range"] = [candidate["entry_trigger"], candidate["max_chase"]]
    p["cost_screen_bps_per_side"] = settings["screening_cost_bps"]
    if p["evidence_status"] not in {"supported", "mixed"}:
        reasons.append("Reviewed supporting evidence is unavailable")
    if not review.get("chart_reviewed") and candidate["setup"] in {"spring_test", "strength_retest", "contracting_base"}:
        reasons.append("Setup requires chart review")
    if candidate["state"] != "confirmed":
        reasons.append("Price setup has not confirmed")
    if candidate["asset_type"] == "etf" and candidate["fund_structure"] != "ordinary":
        fund = review.get("fund", {})
        if fund.get("structure") != "ordinary" or fund.get("source_id") not in p["source_ids"]:
            reasons.append("Ordinary ETF structure and exclusion of leveraged or inverse exposure are unverified")
    if p["evidence_status"] == "mixed" and not p["contradictions"]:
        reasons.append("Mixed review requires an explicit contradiction")
    if not refresh.get("fresh") or refresh.get("missing_sessions"):
        reasons.append(refresh.get("reason", "The completed price history is stale or incomplete"))
    if refresh and not refresh.get("same_basis"):
        reasons.append("Price levels need revalidation after a split or provider revision")
    if refresh.get("close", 0) > p["max_chase"]:
        reasons.append("Latest completed close exceeds the maximum chase price")
    if refresh.get("close", float("inf")) <= p["structural_invalidation"] or (
        refresh.get("post_signal_low") is not None and refresh["post_signal_low"] <= p["protective_stop"]
    ):
        reasons.append("Price reached frozen structural invalidation or the protective stop")
    if not 0 < p["protective_stop"] < p["structural_invalidation"] < p["entry_trigger"] <= p["max_chase"]:
        reasons.append("Invalid long-entry, invalidation or stop geometry")

    target = review.get("target", {})
    target_price = target.get("price")
    basis = target.get("basis")
    if isinstance(target_price, (int, float)) and not isinstance(target_price, bool) and finite(target_price) is not None and (
        target.get("source_id") in p["source_ids"] or
        (target.get("kind") == "frozen_overhead" and p["overhead_supply"] is not None and target_price == p["overhead_supply"])
    ) and isinstance(basis, str) and basis.strip() and target_price > p["max_chase"]:
        p["target"], p["target_basis"] = float(target_price), basis
        if p["overhead_supply"] and p["max_chase"] < p["overhead_supply"] < target_price:
            reasons.append("Identified overhead supply precedes the proposed target")
        if 0 < p["protective_stop"] < p["max_chase"]:
            p["reward_risk"] = {str(bps): reward_risk(p["max_chase"], p["protective_stop"], target_price, bps)
                                for bps in settings["cost_bps"]}
            if p["reward_risk"][str(settings["screening_cost_bps"])] < settings["min_reward_risk"]:
                reasons.append("Reward/risk after estimated costs is below the promotion threshold")
    else:
        reasons.append("No reviewed, credible upside target exceeds the maximum chase price")
    try:
        sessions, expiry = session_window(clock, p["market"], now, p["horizon"], p["asset_type"] == "crypto")
        p["effective_session"], p["expiry_session"] = date(sessions[0]), date(expiry)
    except (IndexError, ValueError, KeyError) as exc:
        reasons.append(f"Execution calendar unavailable: {exc}")
        sessions = pd.DatetimeIndex([])
    p["event_dates"] = review.get("event_dates", [])
    p["event_policy"] = review.get("event_policy")
    short = p["horizon"] in {"week", "month"}
    if not p["event_policy"] or not isinstance(p["event_policy"], str):
        reasons.append("Explicit catalyst and event policy is required")
    if p["asset_type"] == "stock":
        earnings = review.get("earnings", {})
        try:
            release = pd.Timestamp(earnings["date"])
            if earnings["source_id"] not in p["source_ids"] or release.tzinfo or release < now.tz_localize(None).normalize():
                raise ValueError("Invalid release date or source")
            p["earnings_date"] = date(release)
            if short and len(sessions):
                before = sessions[sessions < release]
                eligible = before[:-settings["earnings_buffer_sessions"]] if len(before) else before
                if not len(eligible):
                    reasons.append("The next entry would be within the earnings exclusion window")
                else:
                    p["last_entry_session"] = min(date(eligible[-1]), p["expiry_session"])
                    p["exit_before_earnings"] = date(before[-1])
                    p["expiry_session"] = min(p["expiry_session"], p["exit_before_earnings"])
        except (KeyError, ValueError, TypeError):
            reasons.append("Upcoming earnings timing lacks a dated reviewed source")
    if not short:
        thesis = review.get("business_invalidation")
        p["business_invalidation"] = thesis
        p["spans_earnings"] = review.get("spans_earnings")
        if not isinstance(thesis, str) or not thesis.strip():
            reasons.append("Long-horizon thesis needs a business invalidation criterion")
        if p["asset_type"] == "stock" and type(p["spans_earnings"]) is not bool:
            reasons.append("Specify whether the plan spans earnings")
        if p["spans_earnings"] is False and p.get("earnings_date") and len(sessions):
            before = sessions[sessions < p["earnings_date"]]
            if len(before):
                p["expiry_session"] = min(p["expiry_session"], date(before[-1]))
            else:
                reasons.append("No eligible entry session precedes earnings")
    if not reasons:
        p["status"] = "ready"
    return p


def adapter(plan):
    return TradePlan(plan["symbol"], plan["entry_trigger"], plan["protective_stop"], plan["max_chase"],
                     price_basis=plan["price_basis"], reference_close=plan["close"],
                     reference_date=plan["close_date"], notes=plan["event_policy"], group=plan["horizon"],
                     rank=str(plan["rank"]))


def publish(settings, run_dir, evidence, *, now=None):
    path, manifest = load_bundle(run_dir)
    if manifest.get("kind") != "scan":
        raise ValueError("A publication must link to a frozen discovery scan")
    now = utc_timestamp(now)
    if now < utc_timestamp(manifest.get("archived_at", manifest["created_at"])):
        raise ValueError("A publication cannot predate its discovery scan")
    inputs = read_json(path / "inputs.json")
    settings = type(settings)(settings.root, inputs["config"], manifest["config_sha256"])
    frozen = {c["id"]: c for c in read_json(path / "candidates.json")}
    queue = {c["id"]: c for c in read_json(path / "research_queue.json")}
    document = read_json(Path(evidence))
    sources, reviewed = evidence_records(document, manifest, frozen, now)
    limitations = [require_text(line, "review limitation") for line in document.get("review_limitations", [])]
    selected = {**queue, **{cid: frozen[cid] for cid in reviewed}}
    selected = {cid: c for cid, c in selected.items() if c["primary"]}
    if any(not frozen[cid]["primary"] for cid in reviewed):
        raise ValueError("Review the primary plan per instrument/horizon; alternate setups are attached by ID")
    refreshed, clock = technical_refresh(settings, now, selected.values(), {c["symbol"]: c for c in selected.values()})
    rows = [build_plan(settings, {**frozen[cid], "frozen_chart": queue.get(cid, {}).get("chart"),
                                 "relationship_context": queue.get(cid, {}).get("relationships", []),
                                 "event_context": queue.get(cid, {}).get("event_context", {}),
                                 "leadership_status": queue.get(cid, {}).get("leadership_status", "unavailable")},
                       reviewed.get(cid, {}), sources, refreshed.get(c["symbol"], {}), clock, now)
            for cid, c in selected.items()]
    digest = fingerprint([manifest["run_id"], document, refreshed, now.isoformat(), RULE_VERSION])
    destination = path / "publications" / f"{now.strftime('%Y%m%dT%H%M%SZ')}_{digest[:12]}"
    if destination.exists():
        load_bundle(destination)
        return destination
    with stage(destination) as folder:
        ready = {p["id"]: p for p in rows if p["status"] == "ready"}
        original_clock = rule_clock(settings, utc_timestamp(manifest["as_of"]))
        chart_links = research_charts(settings, folder, [frozen[c] for c in ready], inputs["prices"],
                                      original_clock, inputs["calendars"], ready)
        for p in rows:
            if p["id"] in chart_links:
                p["chart"] = chart_links[p["id"]]
            elif p.get("frozen_chart"):
                p["chart"] = "../../" + p["frozen_chart"]
        atomic_json(folder / "plans.json", rows, compact=True)
        atomic_json(folder / "evidence.json", document)
        atomic_json(folder / "technical_refresh.json", refreshed, compact=True)
        for horizon in HORIZONS:
            plans = {p["symbol"]: asdict(adapter(p)) for p in ready.values() if p["horizon"] == horizon}
            atomic_json(folder / "chart_inputs" / f"{horizon}.json", plans)
            if plans:
                atomic_csv(pd.DataFrame([{"symbol": p["symbol"], "market": p["market"], "name": p["symbol"],
                                          "enabled": True, "category": p["sector"], "currency": p["currency"],
                                          **asdict(adapter(p))}
                                         for p in ready.values() if p["horizon"] == horizon]),
                           folder / "chart_inputs" / f"{horizon}.csv", index=False)
        stats = manifest["coverage"].get("pilot_coverage", {})
        listing_scope = manifest["coverage"].get("listing_scope")
        source_backed = sum(bool(p["source_ids"]) and p["evidence_status"] != "pending" for p in rows)
        reviewed_count = sum(p["evidence_status"] != "pending" for p in rows)
        publication_state = "reviewed" if source_backed and source_backed == len(rows) else "partial_review" if source_backed else "preliminary"
        stats_rows = [{"measure": key, "coverage": value} for key, value in stats.items()]
        stats_rows.extend({"measure": key, "coverage": value} for key, value in
                          [("sector_classification", manifest["coverage"]["classification"]),
                           ("benchmark", inputs.get("benchmarks", {}).get("US")),
                           ("reviewed_candidates", reviewed_count), ("source_backed_reviews", source_backed)])
        if listing_scope:
            stats_rows += [{"measure": key, "coverage": value}
                           for key, value in sorted(listing_scope["by_asset_and_status"].items())]
        render_html(folder, "Market discovery publication", f"{publication_state.replace('_', ' ').title()}. "
                    f"{reviewed_count} reviews and {len(ready)} ready plans. Published {now.isoformat()}.",
                    [_section("Universe coverage" if listing_scope else "Pilot coverage", stats_rows,
                              ("measure", "coverage"), "../../manifest.json"),
                     _section("Trade plans and watchlist", rows, ("horizon", "symbol", "setup", "status", "evidence_status",
                                                    "entry_trigger", "max_chase", "protective_stop", "target",
                                                    "reward_risk", "expiry_session", "assessment", "source_ids",
                                                    "watchlist_reasons"), "plans.json"),
                     _section("Research sources", sources.values(), ("id", "name", "published_at", "source_method",
                                                                          "paraphrase", "url"), "evidence.json"),
                     _section("Review limitations", [{"limitation": line} for line in limitations], ("limitation",))],
                    (("Original scan", "../../index.html"), ("Briefing", "briefing.md"), ("Reviewed evidence", "evidence.json")))
        lines = ["# Conditional trade plans", "", f"Publication time {now.isoformat()}. Source observations were frozen in {manifest['run_id']}.",
                 "", f"{len(ready)} reviewed conditional plans and {len(rows) - len(ready)} watchlist entries.",
                 f"{reviewed_count} candidate reviews, with {source_backed} linked to dated source records.", ""]
        if stats:
            lines.extend(["## Universe coverage" if listing_scope else "## Pilot coverage", "",
                          f"- {stats['stock_listings']} stocks with cached identities and {stats['independent_issuers']} issuer representatives.",
                          f"- Industry classification for {stats['industry_classified']} listings.",
                          f"- Capitalization provenance: {stats['capitalization_session_provenance']}.",
                          f"- Event tag coverage across individual alerts: {stats['event_tag_counts']}.",
                          "- Leadership studies are a separate follow-on.", ""])
            if listing_scope:
                lines.extend([f"Exchange coverage includes {listing_scope['tracked_listings']:,} official or identity-pending listings. See the underlying scan for each listing's cache status.", ""])
        if limitations:
            lines.extend(["## Review limitations", "", *(f"- {line}" for line in limitations), ""])
        for horizon in HORIZONS:
            lines.extend([f"## {horizon.replace('_', ' ').title()}", ""])
            for p in [row for row in rows if row["horizon"] == horizon]:
                c = f" [Chart]({p['chart']})." if p.get("chart") else ""
                lines.append(f"- **{p['symbol']}** · {p['status']}. {p['reason']}.{c}")
                for reason in p["watchlist_reasons"]:
                    lines.append(f"  - {reason}.")
                if p.get("assessment"):
                    lines.append(f"  - {p['assessment']}")
                if p["source_ids"]:
                    lines.append("  - " + " · ".join(f"[{sources[s]['name']}]({sources[s]['url']})" for s in p["source_ids"]))
                if p["status"] == "ready":
                    lines.append(f"  - Entry {p['entry_trigger']:g}–{p['max_chase']:g}; stop {p['protective_stop']:g}; "
                                 f"target {p['target']:g} {p['currency']}. {p['event_policy']}.")
            lines.append("")
        (folder / "briefing.md").write_text("\n".join(lines), encoding="utf-8")
        write_manifest(folder, {"kind": "publication", "parent": manifest["run_id"], "rules": RULE_VERSION,
                                "as_of": manifest["as_of"], "published_at": now.isoformat(),
                                "publication_sha256": digest, "ready": len(ready), "watchlist": len(rows) - len(ready),
                                "reviewed": reviewed_count, "source_backed": source_backed,
                                "publication_state": publication_state})
    return destination
