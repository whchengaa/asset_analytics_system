"""Frozen listing queues with independent per-endpoint coverage and restarts."""
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import resource
import sys
import time
import tomllib

import pandas as pd
from ..storage import atomic_csv
from filelock import FileLock

from ..assets import audit_assets, consolidate_assets
from ..calendars import utc_timestamp
from ..constants import MARKETS
from ..ingestion import report_config
from ..network import DownloadPaused, NetworkGuard
from ..paths import CONFIG_DIR, PROJECT_DIR, run_root
from ..provider import YahooProvider
from ..universe_config import load_universe_config
from ..utils import atomic_json
from .store import SUCCESS, Store, fingerprint, read_json
from .yahoo import EXPECTED_PARTS, FAMILIES

MARKET_NAMES = ("US", "HK", "TW", "KR", "JP")
ANCHORS = {"US": ("AAPL", "BRK-B", "SPY", "AGG"), "HK": ("0700.HK", "9988.HK", "2800.HK"),
           "TW": ("2330.TW", "2317.TW", "0050.TW"), "KR": ("005930.KS", "069500.KS"),
           "JP": ("7203.T", "6758.T", "1306.T")}
RUN_NAME = re.compile(r"^[0-9]{8}T[0-9]{12}Z$")


def load_settings(path):
    with Path(path).open("rb") as stream:
        data = tomllib.load(stream)
    required = {"workers", "batch_size", "pilot_stocks_per_market", "pilot_etfs_per_market",
                "shares_history_years", "shares_overlap_days", "distribution_history_years",
                "retry_hours", "unsupported_recheck_days", "valuation_quarters"}
    if set(data) != required | {"schema_version", "refresh_days"} or data["schema_version"] != 1:
        raise ValueError("Unknown or missing fundamentals configuration key")
    if set(data["refresh_days"]) != set(FAMILIES):
        raise ValueError("Refresh cadence must be set for each fundamentals dataset")
    if any(type(v) is not int or v <= 0 for v in [*(data[k] for k in required), *data["refresh_days"].values()]):
        raise ValueError("Fundamentals settings must be positive integers")
    return data


def select(root, *, markets=MARKET_NAMES, paths=None):
    registry = root / "data/universe/registry"
    default = [registry / "latest.json", registry / "taiwan_korea_japan.json"]
    selections, sources = {}, []
    for path in map(Path, paths or default):
        contents = path.read_bytes()
        from hashlib import sha256

        sources.append({"path": str(path), "sha256": sha256(contents).hexdigest()})
        blob = json.loads(contents)
        rows = blob["selection"] if "selection" in blob else [
            dict(row, symbol=symbol) for symbol, row in blob["records"].items() if row.get("selected")
        ]
        for row in rows:
            market, kind = row.get("market"), row.get("asset_type")
            if market not in markets or kind not in {"stock", "equity", "etf"}:
                continue
            symbol = row["symbol"]
            if not re.fullmatch(r"[A-Z0-9^][A-Z0-9.^=\-]*", symbol):
                raise ValueError(f"Invalid saved listing symbol {symbol!r}")
            official = [record for record in row.get("source_records", [])
                        if record.get("symbol") == symbol and record.get("market") == market]
            exchanges = sorted({record["exchange"] for record in official if record.get("exchange")})
            primary = exchanges[0] if exchanges else market
            row_id = f"{market}:{primary}:{symbol}"
            curr = {record["currency"] for record in official if record.get("currency")}
            selections[row_id] = dict(id=row_id, symbol=symbol, market=market, exchange=primary,
                asset_type="equity" if kind == "stock" else kind, name=row.get("name"),
                timezone=MARKETS[market][1], currency=row.get("currency") or (next(iter(curr)) if len(curr) == 1 else None),
                source_records=official, listing_status=row.get("status"), first_seen_at=row.get("first_seen_at"))
    return sorted(selections.values(), key=lambda row: row["id"]), sources


def pilot_rows(rows, settings):
    chosen = []
    for market in MARKET_NAMES:
        for kind, size_key in (("equity", "pilot_stocks_per_market"), ("etf", "pilot_etfs_per_market")):
            universe = [row for row in rows if row["market"] == market and row["asset_type"] == kind]
            anchors = [row for row in universe if row["symbol"] in ANCHORS.get(market, ())]
            tiers = [row for row in universe if row not in anchors]
            target = settings[size_key]
            anchors = anchors[:target]
            size = min(target - len(anchors), len(tiers))
            chosen.extend(anchors + [tiers[i * len(tiers) // size] for i in range(size)])
    return chosen


def event_due(store, now):
    calendar = store.latest_as_snapshots({"earnings"}, cutoff=now, parts={"calendar"})
    if calendar.empty:
        return set()
    start = (now - pd.Timedelta(days=2)).date().isoformat()
    end = (now + pd.Timedelta(days=3)).date().isoformat()
    return set(calendar.loc[calendar["period"].between(start, end), "listing"])


def queue(rows, datasets, settings, states, now, *, force=False, retry=False, event_listings=(), reasons=()):
    by_family = defaultdict(list)
    for (listing, dataset, _), state in states.items():
        if state["part"] != "__summary__":
            by_family[listing, dataset].append(state)
    work = []
    event_listings = set(event_listings)
    for row in rows:
        pending = []
        last_success = {}
        for dataset in datasets:
            if FAMILIES[dataset] != row["asset_type"]:
                continue
            prior = by_family[row["id"], dataset]
            valid = [record["last_success"] for record in prior if record.get("last_success")]
            if valid:
                last_success[dataset] = max(valid)
            failures = [item for item in prior if item["part"] != "__summary__" and item["status"] not in SUCCESS
                        and (not reasons or item.get("reason") in reasons or item["status"] in reasons)]
            eligible = bool(failures) if retry else force or not prior or any(
                now >= utc_timestamp(item["observed_at"]) + (
                    pd.Timedelta(days=settings["refresh_days"][dataset]) if item["status"] in SUCCESS
                    else pd.Timedelta(days=settings["unsupported_recheck_days"]) if item["status"] == "unsupported"
                    else pd.Timedelta(hours=settings["retry_hours"])
                ) for item in prior
            )
            if not eligible and not retry and dataset in {"statements", "estimates", "earnings", "valuations"}:
                eligible = row["id"] in event_listings and all(
                    utc_timestamp(item["observed_at"]).tz_convert(row["timezone"]).date() <
                    now.tz_convert(row["timezone"]).date() for item in prior
                )
            if eligible:
                pending.append(dataset)
        if pending:
            work.append({"listing": row, "datasets": pending, "last_success": last_success})
    return sorted(work, key=lambda job: job["listing"]["id"] not in event_listings)


def summary(work):
    counts = Counter((job["listing"]["market"], dataset) for job in work for dataset in job["datasets"])
    return {f"{market}/{dataset}": count for (market, dataset), count in sorted(counts.items())}


def run_folder(root, run_id):
    if not RUN_NAME.fullmatch(run_id):
        raise ValueError(f"Invalid fundamentals run id {run_id!r}")
    return Path(root) / "data/ingestion/fundamentals" / run_id


def status(root, run_id=None, *, detailed=False):
    base = Path(root) / "data/ingestion/fundamentals"
    if run_id is None:
        pointer = read_json(base / "latest.json", {})
        run_id = pointer.get("run_id")
    if run_id is None:
        return {"status": "no_runs"}
    saved = read_json(run_folder(root, run_id) / "status.json")
    if saved is None:
        raise ValueError(f"No fundamentals run {run_id}")
    if detailed and "receipts" not in saved:
        store = Store(Path(root) / "data/market_cache")
        saved["receipts"] = receipts_for(store, saved["commits"])
        plan = read_json(run_folder(root, run_id) / "plan.json")
        saved["pending"] = pending_work(plan["work"], saved["receipts"])
        saved["unresolved"] = unresolved_parts(saved["receipts"])
    network = read_json(Path(root) / "data/ingestion/network.json", {})
    until = network.get("cooldown_until", 0)
    if until > time.time():
        timestamp = pd.Timestamp(until, unit="s", tz="UTC")
        saved["cooldown"] = {"until_utc": timestamp.isoformat(), "until_hkt": timestamp.tz_convert("Asia/Hong_Kong").isoformat(),
                             "http_status": network.get("last_block_status")}
    return saved


def receipts_for(store, commits):
    return [receipt for path in store.commits(commits) for receipt in read_json(path)["receipts"]]


def pending_work(work, receipts):
    done = {(row["listing"], row["dataset"]) for row in receipts if row["terminal"]}
    pending = []
    for job in work:
        remaining = [ds for ds in job["datasets"] if (job["listing"]["id"], ds) not in done]
        if remaining:
            pending.append({**job, "datasets": remaining})
    return pending


def unresolved_parts(receipts):
    last = {(row["listing"], row["dataset"], row["part"]): row for row in receipts if not row["terminal"]}
    return [{key: row.get(key) for key in ("market", "symbol", "dataset", "part", "status", "reason")}
            for row in last.values() if row["status"] not in SUCCESS]


def field_coverage(receipts):
    last = {(row["listing"], row["dataset"], row["part"]): row for row in receipts if not row["terminal"]}
    checked, fields = Counter(), Counter()
    periods = defaultdict(list)
    for row in last.values():
        endpoint = row["market"], row["dataset"], row["part"]
        checked[endpoint] += 1
        if row.get("first_period"):
            periods[endpoint].extend([row["first_period"], row["last_period"]])
        for field in row["fields"]:
            fields[(*endpoint, field)] += 1
    return pd.DataFrame([
        dict(market=market, dataset=dataset, part=part, field=field, available=count,
             attempted=checked[market, dataset, part], first_period=min(periods[market, dataset, part], default=None),
             last_period=max(periods[market, dataset, part], default=None))
        for (market, dataset, part, field), count in sorted(fields.items())
    ], columns=("market", "dataset", "part", "field", "available", "attempted", "first_period", "last_period"))


def register(root, store, commits):
    audit = store.audit(commits)
    files = audit.pop("files")
    if not audit["errors"] and files:
        consolidate_assets(root, paths=files)
        audit["errors"].extend(audit_assets(root, paths=files)["errors"])
    return audit


def update(work, settings, *, root=PROJECT_DIR, membership=None, run_id=None,
           provider_factory=YahooProvider, progress=print, workers=None):
    root = Path(root).resolve()
    store = Store(root / "data/market_cache")
    prefix = root / "data/ingestion/fundamentals"
    prefix.mkdir(parents=True, exist_ok=True)
    with FileLock(str(prefix / ".runner.lock"), timeout=0):
        return _update(root, store, prefix, work, settings, membership, run_id, provider_factory, progress, workers)


def _update(root, store, prefix, work, settings, membership, run_id, provider_factory, progress, workers):
    if run_id is None:
        run_id = f"{utc_timestamp():%Y%m%dT%H%M%S%fZ}"
        folder = run_folder(root, run_id)
        atomic_json(folder / "plan.json", {"work": work, "settings": settings, "membership": membership}, compact=True)
        atomic_json(prefix / "latest.json", {"run_id": run_id})
    else:
        folder = run_folder(root, run_id)
        plan = read_json(folder / "plan.json")
        if not plan:
            raise ValueError(f"No frozen fundamentals plan for {run_id}")
        work, settings, membership = plan["work"], plan["settings"], plan["membership"]
    worker_count = settings["workers"] if workers is None else workers
    prior = read_json(folder / "status.json", {})
    commits = list(prior.get("commits", []))
    receipts = receipts_for(store, commits)
    pending = pending_work(work, receipts)
    starts = dict(prior.get("active_seconds_by_family", {}))
    requests = int(prior.get("requests", 0))
    states = store.state()
    conf = load_universe_config(CONFIG_DIR / "universe.toml")
    guard = NetworkGuard(conf.rate_limit, root / "data/ingestion")
    provider = provider_factory(report_config(conf, root, utc_timestamp()), guard=guard)
    stop, state = None, "running"
    planned = summary(work)
    remaining = Counter(summary(pending))
    coverage = Counter()
    completed = Counter()

    def record_progress(rows):
        for row in rows:
            if row["terminal"]:
                key = f"{row['market']}/{row['dataset']}"
                coverage[f"{key}/{row['status']}"] += 1
                completed[key] += 1

    record_progress(receipts)

    def save():
        by_family = dict(+remaining)
        eta = {}
        if sum(starts.values()) >= 300:
            for key, pending_count in by_family.items():
                if completed[key]:
                    rate = starts.get(key, 0) / completed[key]
                    eta[key] = [round(pending_count * rate * 0.75), round(pending_count * rate * 1.5)]
        current = dict(run_id=run_id, status=state, stop_detail=stop, planned=planned,
                       remaining=by_family, coverage=dict(coverage), requests=requests + guard.requests,
                       commits=commits, active_seconds_by_family=starts,
                       eta_active_seconds=eta, updated_at=utc_timestamp().isoformat(),
                       peak_rss_bytes=max(prior.get("peak_rss_bytes", 0),
                           resource.getrusage(resource.RUSAGE_SELF).ru_maxrss *
                           (1 if sys.platform == "darwin" else 1024)))
        atomic_json(folder / "status.json", current, compact=True)
        return current

    def fetch(job):
        try:
            return provider.fundamentals(job["listing"], job["datasets"], settings, job["last_success"])
        except DownloadPaused as exc:
            return [], str(exc)

    save()
    while pending:
        batch = pending[:settings["batch_size"]]
        batch_id = f"{run_id}-{len(commits):06d}"
        existing = read_json(store.root / "commits" / f"{batch_id}.json")
        started = time.monotonic()
        if existing:
            batch_receipts = existing["receipts"]
            interrupted = existing.get("selection", {}).get("interrupted") if existing.get("selection") else None
        else:
            captures, batch_receipts, interrupted = [], [], None
            try:
                with guard.job(), ThreadPoolExecutor(max_workers=worker_count) as executor:
                    guard.begin_batch()
                    outcomes = list(executor.map(fetch, batch))
            except (DownloadPaused, KeyboardInterrupt) as exc:
                stop = str(exc) or "Interrupted"
                break
            for job, (parts, pause) in zip(batch, outcomes):
                listing = job["listing"]
                family_parts = Counter(part["dataset"] for part in parts)
                interrupted = interrupted or pause
                by_dataset = defaultdict(list)
                for part in parts:
                    dataset = part["dataset"]
                    key = listing["id"], dataset, part["part"]
                    digest = fingerprint({"evidence": part["evidence"], "rows": part["rows"]})
                    old = states.get(key, {})
                    changed = old.get("digest") != digest
                    if changed and part["status"] not in {"failed", "unsupported"}:
                        captures.append((listing, part))
                    success = part["status"] in SUCCESS
                    periods = [row["period"] for row in part["rows"] if row.get("period")]
                    receipt = dict(listing=listing["id"], symbol=listing["symbol"],
                        market=listing["market"], dataset=dataset, part=part["part"],
                        status=part["status"], reason=part.get("reason"), digest=digest,
                        evidence_hash=fingerprint(part["evidence"]),
                        observed_at=part["observed_at"], rows=len(part["rows"]),
                        fields=sorted({r["field"] for r in part["rows"]}), changed=changed,
                        first_period=min(periods, default=None), last_period=max(periods, default=None),
                        terminal=False)
                    batch_receipts.append(receipt)
                    by_dataset[dataset].append(receipt)
                    if success:
                        states[key] = {"digest": digest}
                for dataset in job["datasets"]:
                    if pause and family_parts[dataset] != EXPECTED_PARTS[dataset]:
                        continue
                    statuses = Counter(r["status"] for r in by_dataset[dataset])
                    outcome = ("success" if sum(statuses[s] for s in SUCCESS) == family_parts[dataset]
                               and family_parts[dataset] else "partial" if any(statuses[s] for s in SUCCESS)
                               else "failed" if statuses["failed"] else "unsupported" if statuses["unsupported"]
                               else "empty_unverified")
                    batch_receipts.append(dict(listing=listing["id"], market=listing["market"],
                        symbol=listing["symbol"], dataset=dataset, part="__summary__", terminal=True,
                        status=outcome, digest=None, observed_at=utc_timestamp().isoformat()))
            # Persist the subset collected before a cooldown, then resume the rest.
            selection = ({**membership, "interrupted": interrupted} if membership and not commits else
                         {"interrupted": interrupted})
            store.publish(run_id, captures, batch_receipts, membership=selection, batch_id=batch_id)
        record_progress(batch_receipts)
        for row in batch_receipts:
            if row["terminal"]:
                remaining[f"{row['market']}/{row['dataset']}"] -= 1
        attempted = sum(len(job["datasets"]) for job in batch)
        elapsed = time.monotonic() - started
        for key, count in summary(batch).items():
            starts[key] = starts.get(key, 0) + elapsed * count / attempted
        pending = pending_work(batch, batch_receipts) + pending[len(batch):]
        receipts.extend(batch_receipts)
        commits.append(batch_id)
        stop = interrupted
        save()
        if progress:
            progress(f"{run_id} | {len(work) - len(pending)}/{len(work)} listings | "
                     f"{requests + guard.requests} Yahoo sends | {sum(remaining.values())} datasets pending")
        if stop:
            break
    terminal = [r for r in receipts if r["terminal"]]
    state = "paused" if stop else "complete_with_gaps" if any(r["status"] != "success" for r in terminal) else "complete"
    result = save()
    result["asset_audit"] = register(root, store, commits)
    result["committed_bytes"] = sum(path.stat().st_size for path in store.audit(commits)["files"])
    unresolved = unresolved_parts(receipts)
    coverage_dir = run_root("fundamentals", root) / run_id
    statuses = ("success", "partial", "empty_unverified", "unsupported", "failed")
    matrix = []
    for key, count in sorted(planned.items()):
        market, dataset = key.split("/")
        matrix.append(dict(market=market, dataset=dataset, planned=count, attempted=completed[key],
                           pending=remaining[key], **{state: coverage[f"{key}/{state}"] for state in statuses}))
    atomic_csv(pd.DataFrame(matrix), coverage_dir / "coverage.csv", index=False)
    atomic_csv(pd.DataFrame(unresolved, columns=("market", "symbol", "dataset", "part", "status", "reason")),
               coverage_dir / "unresolved.csv", index=False)
    atomic_csv(field_coverage(receipts), coverage_dir / "fields.csv", index=False)
    result["coverage_dir"] = str(coverage_dir)
    atomic_json(folder / "status.json", result, compact=True)
    return {**result, "receipts": receipts, "pending": pending, "unresolved": unresolved}
