"""Run the saved universe through the standard report workflow in bounded batches."""
from collections import Counter
from dataclasses import replace
import json
import time

from filelock import FileLock

from market_analysis.paths import PROJECT_DIR

def run_batch(rows, config, provider, folder):
    from market_analysis.cache import CacheStore
    from market_analysis.engine import MarketReport
    from market_analysis.ingestion import cached_instrument
    from market_analysis.instruments import resolve_watchlist
    from market_analysis.utils import atomic_json

    guard = provider.guard
    guard.requests, guard.peak_active, guard.events = 0, 0, []
    provider.config = config
    cache = CacheStore(config)
    instruments, missing = {}, []
    started = time.monotonic()
    with guard.job():
        for row in rows:
            item = cached_instrument(row["symbol"], cache)
            if item is None:
                missing.append(row)
            else:
                instruments[item.symbol] = replace(item, category=row["category"])
        for item in resolve_watchlist(missing, config, provider) if missing else []:
            instruments[item.symbol] = item
        report = MarketReport(config, list(instruments.values()), provider=provider)
        prices = report.update()
        valuations = report.update_valuations()
        guard.check()
    fetch_seconds = time.monotonic() - started
    outputs = report.export()
    result = {
        "symbols": [row["symbol"] for row in rows],
        "prices": prices.Status.value_counts().to_dict(),
        "valuations": valuations.Status.value_counts().to_dict(),
        "extended_quotes": len(report.extended_quotes),
        "fetch_seconds": fetch_seconds,
        "total_seconds": time.monotonic() - started,
        "network": guard.summary(),
        "outputs": outputs,
    }
    atomic_json(folder / "completed.json", result)
    print(json.dumps({k: v for k, v in result.items() if k not in {"network", "symbols"}}), flush=True)
    return result


def bulk_run_dir(root):
    return root / "output/work/screen-batches/full-universe-2026-11-14"


def main(rate_multiplier=1, fallback_multiplier=0.5):
    output = bulk_run_dir(PROJECT_DIR)
    output.mkdir(parents=True, exist_ok=True)
    with FileLock(str(output / ".run.lock"), timeout=0):
        return _run_locked(PROJECT_DIR, output, rate_multiplier, fallback_multiplier)


def _run_locked(root, output, rate_multiplier, fallback_multiplier):
    from market_analysis.assets import audit_assets, consolidate_assets
    from market_analysis.network import DownloadPaused, NetworkGuard, RequestBudgetExceeded
    from market_analysis.provider import YahooProvider
    from market_analysis.reports.recipe_replay import frozen_seed
    from market_analysis.storage import copy_artifact
    from market_analysis.universe_config import load_universe_config
    from market_analysis.utils import atomic_json
    from market_analysis.workflows import load_config, load_rows

    config_dir = root / "config"
    saved = frozen_seed("output/runs/screen-batches/full_universe_2026-11-14")
    for name in ("universe.json", "rate_trial.json"):
        if (saved / name).is_file() and not (output / name).exists():
            copy_artifact(saved / name, output / name)
    registry = json.loads((root / "data/universe/registry/latest.json").read_text())["records"]
    queue_file = output / "universe.json"
    if queue_file.exists():
        rows = json.loads(queue_file.read_text())
    else:
        rows = [
            {"symbol": symbol, "category": ", ".join(row["groups"]), "enabled": True}
            for symbol, row in sorted(registry.items()) if row.get("selected")
        ]
        atomic_json(queue_file, rows)
    settings = load_universe_config()
    rate_trial = output / "rate_trial.json"
    if rate_trial.exists():
        trial = json.loads(rate_trial.read_text())
        rate_multiplier = trial["rate_multiplier"]
        fallback_multiplier = trial["fallback_multiplier"]
    baseline = settings.rate_limit
    faster = replace(
        baseline,
        min_request_interval_seconds=baseline.min_request_interval_seconds / rate_multiplier,
        request_jitter_seconds=baseline.request_jitter_seconds / rate_multiplier,
    )
    fallback = output / "fallback.json"
    excluded = {row["symbol"] for row in load_rows(config_dir / "watchlist.json")}
    base = load_config(
        config_dir / "report.toml", output_mode="images_csv", data_mode="update",
        export_timeframes=("daily",), quarantine_invalid_rows=True,
        metadata_source="history", stagger_full_refresh=True,
    )
    # Spread the pilot across the entire saved universe.
    pilot = rows[::max(1, len(rows) // 50)][:50]
    pilot_symbols = {row["symbol"] for row in pilot}
    rest = [row for row in rows if row["symbol"] not in pilot_symbols]
    batches = [pilot] + [rest[i:i + 50] for i in range(0, len(rest), 50)]
    multiplier = fallback_multiplier if fallback.exists() else rate_multiplier
    policy = replace(
        baseline,
        min_request_interval_seconds=baseline.min_request_interval_seconds / multiplier,
        request_jitter_seconds=baseline.request_jitter_seconds / multiplier,
    )
    workers = max(1, int(multiplier * settings.download.workers))
    provider = YahooProvider(base, guard=NetworkGuard(policy))
    for number, batch in enumerate(batches):
        folder = output / ("pilot" if number == 0 else f"batch_{number:04d}")
        folder.mkdir(exist_ok=True)
        if (folder / "completed.json").exists():
            continue
        batch = [row for row in batch if row["symbol"] not in excluded]
        if not batch:
            continue
        try:
            run_batch(batch, replace(base, output_dir=folder, download_threads=workers), provider, folder)
        except (RequestBudgetExceeded, DownloadPaused) as exc:
            state = NetworkGuard(baseline).state()
            atomic_json(folder / "paused.json", {"reason": str(exc), "network": state})
            if policy == faster and state.get("cooldown_until", 0) > time.time():
                atomic_json(fallback, {"reason": str(exc), "network": state})
            print(f"Paused batch {number}: {exc}", flush=True)
            return 2
    consolidation = consolidate_assets()
    audit = audit_assets()
    prices, valuations = Counter(), Counter()
    extended = 0
    for file in output.glob("*/completed.json"):
        result = json.loads(file.read_text())
        prices.update(result["prices"])
        valuations.update(result["valuations"])
        extended += result["extended_quotes"]
    atomic_json(output / "summary.json", {
        "selected": len(rows), "excluded_watchlist": sorted(excluded & {row["symbol"] for row in rows}),
        "prices": dict(prices), "valuations": dict(valuations),
        "extended_quotes": extended, "consolidation": consolidation, "audit": audit,
    })
    return int(bool(audit["errors"]))


if __name__ == "__main__":
    raise SystemExit(main())
