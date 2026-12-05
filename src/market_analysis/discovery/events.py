"""Point-in-time coverage and contextual event tags for divergence observations."""
from collections import defaultdict

import pandas as pd

from .inputs import available, date, fingerprint, read_json
from .reference import nasdaq_symbol


EVENT_KINDS = ("earnings", "index_rebalance", "options_expiry")


def earnings_calendar(settings, cutoff, clock):
    documents, daily = {}, defaultdict(list)
    for manifest in sorted(settings.data.glob("reference/nasdaq/*/manifest.json")):
        archive = read_json(manifest)
        if not available(archive.get("available_at"), cutoff):
            continue
        for record in archive["calendar_documents"]:
            documents[record["session"]] = {**record, "available_at": archive["available_at"]}
    schedule = clock.schedule("US")
    for day, record in sorted(documents.items()):
        source = settings.root / record["path"]
        document = read_json(source)
        if fingerprint(document) != record["sha256"]:
            raise ValueError(f"Archived earnings calendar checksum failed: {source}")
        report_on = pd.Timestamp(day)
        session = schedule.loc[report_on:].index[0] if len(schedule.loc[report_on:]) else None
        if session is None:
            continue
        forward = schedule.loc[session:].index[:2]
        for row in document["data"]["rows"] or []:
            if not row.get("symbol"):
                continue
            symbol = nasdaq_symbol(row["symbol"])
            timing = row.get("time", "time-not-supplied")
            if timing == "time-after-hours" and report_on == session:
                affects = forward[1:2]
            elif timing == "time-pre-market" or report_on != session:
                affects = forward[:1]
            else:
                affects = forward
            for active in affects:
                daily[symbol, date(active)].append({
                    "kind": "earnings", "status": "calendar_listed" if timing in {"time-pre-market", "time-after-hours"}
                    else "calendar_listed_timing_unknown", "session": date(active), "release_date": day,
                    "timing": timing, "eps": row.get("eps"), "fiscal_quarter": row.get("fiscalQuarterEnding"),
                    "source": record["url"], "archive": record["path"], "available_at": record["available_at"],
                })
    return documents, daily


def build_event_calendar(settings, cutoff, clock, *, fundamentals=None, pinned=None):
    documents, earnings = earnings_calendar(settings, cutoff, clock)
    schedules = [record for record in settings.rules.get("market_event_coverage", [])
                 if available(record["available_at"], cutoff)]
    events = [{**record, "date": day} for record in settings.rules.get("market_events", [])
              if available(record["available_at"], cutoff)
              for day in (record.get("dates") or [record["date"]])]
    regional = defaultdict(list)
    pinned = pinned or []
    if fundamentals is not None and pinned:
        for row in fundamentals.latest_as_snapshots({"earnings"}, cutoff=cutoff, pinned=pinned,
                                                     parts={"calendar"}).itertuples(index=False):
            # The calendar source can give ET even for foreign listings.
            from ..constants import MARKETS

            session = date(pd.Timestamp(row.source_time).tz_convert(MARKETS[row.market][1])) if pd.notna(row.source_time) else row.period
            regional[(row.market, row.symbol, session)].append(
                {"source": "Yahoo earnings calendar", "available_at": row.available_at.isoformat(),
                 "announced_at": row.source_time if pd.notna(row.source_time) else None, "session": session})
    return {"sources": documents, "earnings": earnings, "schedules": schedules, "events": events,
            "yahoo_earnings": regional, "fundamentals_commits": pinned}


def tag_context(calendar, symbol, market, session, previous=None):
    if calendar is None:
        return {kind: {"status": "unknown", "events": []} for kind in EVENT_KINDS}
    tags = {}
    for kind in EVENT_KINDS:
        if kind == "earnings":
            nasdaq = calendar["earnings"].get((symbol, session), []) if market == "US" else []
            yahoo = calendar.get("yahoo_earnings", {}).get((market, symbol, session), [])
            matched = [*nasdaq, *yahoo]
            docs = calendar["sources"]
            covered = [docs[d] for d in (previous, session) if market == "US" and d in docs and docs[d]["rows_available"]]
            state = "calendar_listed" if matched else "covered_no_listing" if len(covered) == 2 else "unknown"
            tags[kind] = {"status": state, "events": matched,
                          "source_coverage": [r["url"] for r in covered] + (["Yahoo earnings calendar"] if yahoo else []),
                          "scope": "Nasdaq earnings calendar" if market == "US" and not yahoo else
                          "Yahoo earnings calendar" if market != "US" else "Nasdaq and Yahoo earnings calendars"}
        else:
            matched = [r for r in calendar["events"] if r["kind"] == kind and r["market"] == market
                       and r["date"] == session and r.get("symbol", symbol) == symbol]
            covered = [r for r in calendar["schedules"] if r["kind"] == kind and r["market"] == market
                       and r["start"] <= session <= r["end"]]
            tags[kind] = {"status": "documented" if matched else "covered_no_match" if covered else "unknown",
                          "events": matched, "source_coverage": [r["source"] for r in covered],
                          "scope": [r["scope"] for r in covered]}
    return tags
