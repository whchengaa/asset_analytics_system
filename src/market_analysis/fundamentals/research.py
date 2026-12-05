"""Point-in-time research fields, legacy imports and repeatable revisions."""
from collections import defaultdict
import json

import pandas as pd

from ..calendars import utc_timestamp
from ..paths import project_output, run_root
from ..metrics import EPS_REVISION_30D, FUNDAMENTAL_METRICS
from ..storage import atomic_csv
from ..utils import atomic_json
from .jobs import MARKET_NAMES, load_settings, pilot_rows, receipts_for, register, select
from .store import Store, fingerprint, latest_facts
from .yahoo import clean, distributions, fact



def quote_capture(listing, payload, observed, *, source="yahoo"):
    data = clean(payload)
    return listing, dict(dataset="quotes", part="current", observed_at=utc_timestamp(observed).isoformat(),
                         source=source, evidence=data, rows=[fact("quote", listing["symbol"], detail=data)])


def archived_quotes(store, cutoff, pinned):
    quotes = {}
    rows = store.latest({"quotes"}, cutoff=cutoff, pinned=pinned)
    for row in rows.sort_values("available_at").itertuples(index=False):
        payload = json.loads(row.detail)
        if row.source == "yahoo":
            payload["fetched_at"] = row.observed_at.isoformat()
        quotes[row.symbol] = {**payload, "available_at": row.available_at.isoformat()}
    return quotes


def listing_for(item):
    exchange = getattr(item, "exchange", None) or item.market
    return {"id": f"{item.market}:{exchange}:{item.symbol}", "market": item.market,
            "symbol": item.symbol, "currency": item.currency, "timezone": item.timezone}


def record_actions(cache_dir, source, item, observed):
    listing = listing_for(item)
    rows = [r for r in distributions(source, listing) if r is not None]
    if not rows:
        return
    for row in rows:
        row["detail"] = {"source": "Yahoo daily chart"}
    return listing, dict(dataset="distributions", part="capital_gains", observed_at=observed.isoformat(),
                         evidence=rows, rows=rows)


def revision_frames(store, *, cutoff, pinned, symbols=None):
    return store.facts({"estimates"}, cutoff=cutoff, symbols=symbols, pinned=pinned,
                       fields=["current", "30daysAgo", "avg"])


def revisions(frames, cutoff, *, confirmations=None):
    """Prefer two actual snapshots for like fiscal target, currency and basis."""
    target = cutoff - pd.Timedelta(days=30)
    selected = defaultdict(list)
    latest_target = {}
    for frame in frames:
        eligible = frame["dataset"].eq("estimates") & frame["available_at"].le(cutoff)
        for row in frame.loc[eligible].itertuples(index=False):
            if row.horizon != "+1y":
                continue
            fiscal_target = row.period, row.currency, row.methodology
            relevant = (row.part == "eps" and row.field == "avg"
                        or row.part == "trend" and row.field in {"current", "30daysAgo"})
            if not relevant:
                continue
            prior = latest_target.get(row.listing)
            if row.field in {"avg", "current"} and (prior is None or row.available_at >= prior[0]):
                latest_target[row.listing] = row.available_at, fiscal_target
            if all(pd.notna(value) and value for value in fiscal_target):
                selected[(row.listing, *fiscal_target)].append(row)
    results = {}
    for (listing, period, currency, methodology), rows in selected.items():
        if latest_target.get(listing, (None, None))[1] != (period, currency, methodology):
            continue
        actual = [row for row in rows if row.part == "eps" and pd.notna(row.number)]
        trends = [row for row in rows if row.part == "trend" and pd.notna(row.number)]
        newest = max(actual, key=lambda row: row.available_at, default=None)
        previous = max(
            (row for row in actual if row.available_at <= target),
            key=lambda row: (confirmation_time(confirmations, row, target), row.available_at),
            default=None,
        )
        source = "archived_snapshots"
        if (newest is None or previous is None
                or target - confirmation_time(confirmations, previous, target) > pd.Timedelta(days=14)):
            # This comparison is explicitly the provider's trend, captured now.
            newest = max((row for row in trends if row.field == "current"),
                         key=lambda row: row.available_at, default=None)
            previous = next((row for row in trends if row.field == "30daysAgo" and newest and
                             row.available_at == newest.available_at), None)
            source = "yahoo_reported_trend"
        if newest is None or previous is None:
            continue
        checked = confirmation_time(confirmations, newest, cutoff)
        if cutoff - checked > pd.Timedelta(days=14):
            continue
        key = newest.market, newest.symbol
        candidate = {"market": newest.market, "symbol": newest.symbol, "period": period, "currency": currency,
                     "methodology": methodology, "available_at": newest.available_at, "checked_at": checked,
                     "current_eps": newest.number,
                     "previous_eps": previous.number, "eps_revision": newest.number - previous.number,
                     "comparison_source": source}
        if key not in results or newest.available_at > results[key]["available_at"]:
            results[key] = candidate
    return pd.DataFrame(list(results.values()), columns=[
        "market", "symbol", "period", "currency", "methodology", "available_at", "checked_at", "current_eps",
        "previous_eps", "eps_revision", "comparison_source",
    ])


def confirmation_index(store, pin, symbols=None):
    found = defaultdict(list)
    wanted = None if symbols is None else set(symbols)
    for row in receipts_for(store, pin):
        if (row["status"] == "success" and not row["terminal"]
            and row["dataset"] in {"estimates", "funds", "valuations", "statements"}
            and (wanted is None or row["symbol"] in wanted)):
            key = row["listing"], row["dataset"], row["part"], row.get("evidence_hash")
            found[key].append(utc_timestamp(row["observed_at"]).ceil("us"))
    return found


def confirmation_time(index, row, cutoff):
    times = (index or {}).get((row.listing, row.dataset, row.part, row.evidence_hash), ())
    return max((time for time in times if row.available_at <= time <= cutoff), default=row.available_at)


def operating_margins(data):
    if data.empty:
        return data
    facts = data.loc[data["part"].eq("income.quarterly") & data["currency"].notna() & data["period"].notna()]
    if facts.empty:
        return facts
    cols = ["listing", "symbol", "market", "period", "currency"]
    metrics = facts.sort_values("available_at").drop_duplicates([*cols, "field"], keep="last")
    metrics = metrics.pivot(index=cols, columns="field", values="number").reset_index()
    if not {"OperatingIncome", "TotalRevenue"} <= set(metrics):
        return facts.iloc[:0]
    metrics["number"] = metrics["OperatingIncome"] / metrics["TotalRevenue"].where(metrics["TotalRevenue"].gt(0))
    metadata = facts.sort_values("available_at").drop_duplicates(cols, keep="last")
    # A new fiscal period with incomplete reporting remains unresolved.
    return (metadata.drop(columns="number").merge(metrics[cols + ["number"]], on=cols)
            .sort_values(["period", "available_at"]).drop_duplicates("listing", keep="last"))


class ResearchFacts:
    def __init__(self, cache_dir, metrics, cutoff, symbols, *, pinned=None):
        self.store = Store(cache_dir)
        self.pinned = [path.stem for path in self.store.commits(pinned)]
        self.through = utc_timestamp(cutoff)
        self.symbols = frozenset(symbols) if symbols is not None else None
        self.metrics = set(metrics) & FUNDAMENTAL_METRICS.keys()
        # Backtests load only necessary fields once and reuse them across decisions.
        self.confirmations = confirmation_index(self.store, self.pinned, symbols) if self.metrics else {}
        self.revision_data = (list(revision_frames(self.store, cutoff=cutoff, pinned=self.pinned, symbols=symbols))
                              if EPS_REVISION_30D in self.metrics else [])

        self.fields = {"valuations": ["Forward P/E"], "funds": ["Annual Report Expense Ratio"],
                  "statements": ["OperatingIncome", "TotalRevenue"]}
        datasets = {FUNDAMENTAL_METRICS[name][1] for name in self.metrics if name != EPS_REVISION_30D}
        self.data = {dataset: list(self.store.facts({dataset}, cutoff=cutoff, symbols=symbols,
                                                    pinned=self.pinned, fields=self.fields[dataset]))
                     for dataset in datasets}

    def join(self, frame, cutoff):
        cutoff = utc_timestamp(cutoff)
        for name in sorted(self.metrics):
            if name == EPS_REVISION_30D:
                data = revisions(self.revision_data, cutoff, confirmations=self.confirmations).rename(
                    columns={"eps_revision": "number"})
            else:
                dataset = FUNDAMENTAL_METRICS[name][1]
                if cutoff > self.through or (self.symbols is not None and not self.symbols.issuperset(frame.index)):
                    data = self.store.latest({dataset}, cutoff=cutoff, symbols=frame.index,
                                             pinned=self.pinned, fields=self.fields[dataset])
                else:
                    data = latest_facts(part.loc[part["available_at"].le(cutoff) & part["symbol"].isin(frame.index)]
                                        for part in self.data[dataset])
                if dataset == "statements":
                    data = operating_margins(data)
                elif not data.empty:
                    selected = data["horizon"].eq("current") if dataset == "valuations" else data["entity"].eq("fund")
                    data = data.loc[selected]
            values = {}
            if not data.empty:
                for row in data.sort_values("available_at").itertuples(index=False):
                    values[row.market, row.symbol] = row
            by_listing = [values.get((market, symbol)) for symbol, market in zip(frame.index, frame["market"])]
            frame[name] = [row.number if row is not None else float("nan") for row in by_listing]
            ttl = 45 if FUNDAMENTAL_METRICS[name][1] in {"funds", "statements"} else 14
            frame[name + ".status"] = [
                "missing" if row is None or pd.isna(row.number) else "stale" if cutoff - (
                    row.checked_at if name == EPS_REVISION_30D else confirmation_time(self.confirmations, row, cutoff)
                ) > pd.Timedelta(days=ttl) else "fresh" for row in by_listing
            ]
        return frame


def run_research(args, root, store):
    if args.action == "seed":
        from ..valuations import read_valuation

        rows, _ = select(root, markets=args.market or MARKET_NAMES, paths=args.selection)
        if args.pilot:
            rows = pilot_rows(rows, load_settings(args.settings))
        if args.symbol:
            rows = [row for row in rows if row["symbol"] in {s.upper() for s in args.symbol}]
        if args.limit:
            rows = rows[:args.limit]
        captures, commits = [], []
        now = utc_timestamp()
        existing = set()
        for frame in store.facts({"quotes"}, cutoff=now, fields=["quote"]):
            existing.update(zip(frame.listing, frame.evidence_hash))
        for listing in rows:
            try:
                payload = read_valuation(root / "data/market_cache/yahoo/valuations", listing["symbol"])
                utc_timestamp(payload["fetched_at"])
            except (OSError, ValueError, TypeError, KeyError):
                continue
            if (listing["id"], fingerprint(clean(payload))) not in existing:
                captures.append(quote_capture(listing, payload, now, source="legacy_import"))
        for offset in range(0, len(captures), 256):
            commits.append(store.publish("legacy-import", captures[offset:offset + 256]))
        audit = register(root, store, commits)
        print(json.dumps({"seeded": len(captures), "available_at": now.isoformat(), "audit": audit}, indent=2))
        return int(bool(audit["errors"]))

    cutoff = utc_timestamp(args.as_of)
    pin = [p.stem for p in store.commits(args.commit)]
    symbols = [s.upper() for s in args.symbol] if args.symbol else None
    frame = revisions(revision_frames(store, cutoff=cutoff, pinned=pin, symbols=symbols),
                      cutoff, confirmations=confirmation_index(store, pin, symbols))
    frame = frame.loc[frame["eps_revision"].gt(0)]
    selection = store.membership(cutoff, pinned=pin, scope="universe")
    screened = len(frame)
    universe_basis = "explicit_symbols" if args.symbol else "dated_membership" if selection else "membership_unavailable"
    if not args.symbol and selection is None:
        frame = frame.iloc[:0]
    if selection and not args.symbol:
        present = {(row["market"], row["symbol"]) for row in selection["rows"]}
        frame = frame.loc[[(row.market, row.symbol) in present for row in frame.itertuples(index=False)]]
    membership_excluded = screened - len(frame)
    if args.market:
        frame = frame[frame.market.isin(args.market)]
    frame = frame.sort_values(["market", "currency", "eps_revision", "symbol"], ascending=[True, True, False, True])
    if args.limit is not None:
        frame = frame.head(args.limit)
    inputs = {"method": "eps-revisions-v2", "cutoff": cutoff.isoformat(), "commits": pin,
              "symbols": sorted(set(symbols or [])), "markets": sorted(set(args.market or [])), "limit": args.limit}
    run = f"{cutoff:%Y-%m-%d}_eps-revisions_{fingerprint(inputs)[:16]}"
    output = project_output(args.output or run_root("fundamentals", root) / run / f"{cutoff:%Y-%m-%d}_eps-revisions.csv")
    atomic_csv(frame, output, index=False)
    receipt = {**inputs, "rows": len(frame), "universe_basis": universe_basis,
               "membership_excluded": membership_excluded,
               "membership_available_at": selection.get("available_at") if selection else None}
    atomic_json(output.with_suffix(".json"), receipt)
    print(json.dumps({"matches": len(frame), "output": str(output)}, indent=2))
    return 0
