"""Shortlist dated earnings read-through hypotheses from the frozen US industry map."""

import json
import tomllib

import numpy as np
import pandas as pd

from ..assets import sha256
from ..calendars import MarketClock, utc_timestamp
from ..fundamentals.store import Store
from ..paths import CACHE_DIR, CONFIG_DIR, OUTPUT_DIR, find_run
from ..utils import atomic_json
from .long_patterns import MIN_DOLLAR_VOLUME, frozen_stock, latest_input, write_table

COLUMNS = [
    "leader",
    "peer",
    "industry",
    "economic_groups",
    "reaction",
    "peer_earnings_et",
    "eps_estimate",
    "eps_actual",
    "leader_excess",
    "peer_excess",
    "peer_since_excess",
    "peer_close",
    "availability",
    "peer_calendar_available",
    "leader_evidence_hash",
    "peer_evidence_hash",
    "peer_eps_estimate",
    "status",
]


def peer_queue(folder, cutoff, evidence):
    groups = [
        g
        for g in tomllib.loads((CONFIG_DIR / "earnings_peer_groups.toml").read_text())["groups"]
        if utc_timestamp(g["available_at"]) <= cutoff
    ]
    themed = {s for g in groups for s in g["members"]}
    classification, manifest = latest_input(
        "discovery",
        "manifest.json",
        cutoff,
        lambda m: m.get("scope") == "us_listed" and m.get("kind") == "scan",
    )
    path = classification / "membership.json"
    if sha256(path) != manifest["files"][path.name]:
        raise ValueError("Industry membership checksum mismatch")
    industry = {
        r["symbol"]: r
        for r in json.loads(path.read_bytes())
        if r["asset_type"] == "stock"
        and r["market"] == "US"
        and (r["industry"] not in ("", "unknown") or r["symbol"] in themed)
    }
    screen = find_run("screens", evidence["screen"], OUTPUT_DIR.parent)
    stocks = (
        pd.read_csv(screen / "results.csv", keep_default_na=False)
        .query("asset_type=='stock'")
        .set_index("symbol")
    )
    expected = pd.Timestamp(evidence["session"])
    clock = MarketClock(cutoff, expected - pd.Timedelta(days=120))
    schedule = clock.schedule("US", end=expected + pd.Timedelta(days=45))
    days = schedule.index
    past = days[days <= expected][-5:]
    future = days[days > expected][:10]
    store = Store(CACHE_DIR)
    pinned = [p.stem for p in store.commits() if p.stem[:8] <= cutoff.strftime("%Y%m%d")]
    facts = store.latest({"earnings"}, cutoff=cutoff, markets={"US"}, pinned=pinned, parts={"calendar"})
    stamp = pd.to_datetime(facts.source_time, utc=True, errors="coerce", format="mixed")
    et = stamp.dt.tz_convert("America/New_York")
    facts = facts.assign(time=stamp, day=et.dt.tz_localize(None).dt.normalize())
    # A missing timestamp can flag an imminent event. A timed release is required to infer its reaction.
    day = facts.day.fillna(pd.to_datetime(facts.period, errors="coerce"))
    pending = facts.loc[day.gt(expected) & (facts.time.isna() | facts.time.gt(cutoff))].copy()
    pending["event_day"] = day.loc[pending.index]
    pending = pending.sort_values(["event_day", "available_at"]).drop_duplicates("symbol")
    calendars = dict(zip(pending.symbol, pending.event_day.dt.strftime("%Y-%m-%d")))
    pending = pending[pending.event_day.isin(future)]
    reports = facts[
        (facts.day >= days[days < past[0]][-1]) & (facts.day <= expected) & (facts.time <= cutoff)
    ]
    money = {}

    def bars(s):
        if s not in money:
            k = stocks.at[s, "source_sha256"] if s in stocks.index else ""
            money[s] = frozen_stock(s, k).reindex(days[days <= expected][-42:]) if k else pd.DataFrame()
        return money[s]

    spy = frozen_stock("SPY", evidence["benchmark_sha256"])["Adj Close"]
    candidates = []
    beats, leaders = 0, 0
    for r in reports.itertuples():
        if r.symbol not in industry or r.day not in days:
            continue
        detail = json.loads(r.detail)
        actual, estimate = detail.get("Reported EPS"), detail.get("EPS Estimate")
        if actual is None or estimate is None or actual <= estimate:
            continue
        if r.time >= schedule.at[r.day, "close"]:
            reaction = days[days > r.day][0]
        elif r.time <= schedule.at[r.day, "open"]:
            reaction = r.day
        else:
            continue
        if reaction not in past:
            continue
        beats += 1
        previous = days[days < reaction][-1]
        source = bars(r.symbol)
        if source.empty:
            continue

        def excess(frame, end):
            return (
                frame.at[end, "Adj Close"] / frame.at[previous, "Adj Close"] - spy.at[end] / spy.at[previous]
            )

        def liquid(frame):
            tail = frame.loc[:expected].tail(20)
            return (
                len(tail) == 20
                and tail.Close.notna().all()
                and (tail.Close * tail.Volume).median() >= MIN_DOLLAR_VOLUME
            )

        move = excess(source, reaction)
        if not (move >= 0.03 and liquid(source)):
            continue
        leaders += 1
        leader = industry[r.symbol]
        for peer in pending.itertuples():
            item = industry.get(peer.symbol)
            shared = [g["name"] for g in groups if {r.symbol, peer.symbol} <= g["members"].keys()]
            if (
                not item
                or (
                    not shared
                    and (item["industry"] != leader["industry"] or item["industry"] in ("", "unknown"))
                )
                or item["issuer"] == leader["issuer"]
                or peer.symbol == r.symbol
            ):
                continue
            prices = bars(peer.symbol)
            if prices.empty or not liquid(prices):
                continue
            first, total = excess(prices, reaction), excess(prices, expected)
            if not (np.isfinite(total) and -0.01 <= first <= move / 2 and -0.01 <= total <= move / 2):
                continue
            candidates.append(
                dict(
                    leader=r.symbol,
                    peer=peer.symbol,
                    industry=item["industry"],
                    economic_groups=" | ".join(shared),
                    reaction=str(reaction.date()),
                    peer_earnings_et=str(peer.event_day.date()),
                    eps_estimate=estimate,
                    eps_actual=actual,
                    leader_excess=move,
                    peer_excess=first,
                    peer_since_excess=total,
                    peer_close=prices.at[expected, "Close"],
                    availability=r.available_at.isoformat(),
                    peer_calendar_available=peer.available_at.isoformat(),
                    leader_evidence_hash=r.evidence_hash,
                    peer_evidence_hash=peer.evidence_hash,
                    peer_eps_estimate=json.loads(peer.detail).get("EPS Estimate"),
                    status="research only; verify shared driver, consensus and issuer calendar",
                )
            )
    candidates.sort(
        key=lambda row: (row["peer_earnings_et"], -row["leader_excess"], row["leader"], row["peer"])
    )
    write_table(folder, "earnings_peers.csv", candidates, COLUMNS)
    write_table(
        folder,
        "upcoming_earnings.csv",
        [{"symbol": k, "next_provider_date": v} for k, v in sorted(calendars.items())],
        ["symbol", "next_provider_date"],
    )
    atomic_json(
        folder / "peer_coverage.json",
        dict(
            as_of=cutoff.isoformat(),
            industry_run=classification.name,
            classification_as_of=manifest["as_of"],
            economic_groups=groups,
            calendar_symbols=int(facts.symbol.nunique()),
            upcoming_symbols=len(pending),
            recent_beats=beats,
            liquid_leaders=leaders,
            pairs=len(candidates),
            earliest_vintage=str(facts.available_at.min()),
            latest_vintage=str(facts.available_at.max()),
            known_calendar_times=int(facts.time.notna().sum()),
            fundamental_commits=pinned,
            reaction_window=[str(past[0].date()), str(expected.date())],
            upcoming_window=[str(future[0].date()), str(future[-1].date())],
            price_hashes={s: stocks.at[s, "source_sha256"] for s in money if s in stocks.index},
        ),
    )
    return candidates
