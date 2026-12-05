"""One finite pass over a frozen universe, in bounded resumable price runs."""

from collections import Counter
import os
from pathlib import Path

from filelock import FileLock, Timeout

from .calendars import utc_timestamp
from .ingestion import run_ingestion
from .network import DownloadPaused
from .paths import PROJECT_DIR, run_root
from .universe import config_hash, save_selection, select_universe
from .utils import atomic_json


def run_full_backfill(
    config, *, limit=None, root=PROJECT_DIR, as_of=None, progress=print, **ingestion_options
):
    """Advance through all eligible symbols; never restart a paused HTTP budget.

    Configured run boundaries are checkpoints, not universe limits. A server
    block, repeated failures, exhausted HTTP budget or asset-audit error ends
    the entire pass. Rerunning reconciles the shared cache and retry cooldowns.
    """
    if limit is not None and (type(limit) is not int or limit < 1):
        raise ValueError("limit must be a positive integer")
    root = Path(root)
    now = utc_timestamp(as_of)
    run_id = "full_backfill_" + utc_timestamp().strftime("%Y%m%dT%H%M%S%fZ")
    folder = run_root("market-coverage", root) / run_id
    status_name = "full_backfill" if config.registry_name == "latest" else f"full_backfill_{config.registry_name}"
    latest = root / "data/ingestion" / f"{status_name}.json"
    latest.parent.mkdir(parents=True, exist_ok=True)
    state = dict(
        run_id=run_id, pid=os.getpid(), status="running", as_of=now.isoformat(),
        config=config.snapshot(), config_hash=config_hash(config),
        attempted=0, summary={}, batches=[], status_file=str(folder / "runner.json"),
    )
    attempted = set()
    counts = Counter()

    def persist():
        state["updated_at"] = utc_timestamp().isoformat()
        atomic_json(folder / "runner.json", state)
        atomic_json(latest, state)

    lock = FileLock(str(latest.parent / "full_backfill.lock"))
    try:
        lock.acquire(timeout=0)
    except Timeout as exc:
        raise DownloadPaused("Another full-universe backfill is active") from exc
    try:
        persist()
        try:
            payload = select_universe(config, root=root / "data/universe")
        except ValueError as exc:
            if "snapshot missing/expired" not in str(exc):
                raise
            payload = select_universe(config, root=root / "data/universe", refresh=True)
        selection_file = save_selection(payload, folder)
        state.update(
            selection_file=str(selection_file), selected=len(payload["selection"]),
            by_group=dict(Counter(g for row in payload["selection"] for g in row["groups"])),
            unresolved_listings=len(payload["unresolved_listings"]),
        )
        persist()
        while True:
            batch_number = len(state["batches"]) + 1
            if progress:
                progress(f"Full backfill batch {batch_number}: {state['attempted']} attempts completed")
            remaining_limit = limit - state["attempted"] if limit is not None else None
            result = run_ingestion(
                config, "backfill", root=root, as_of=now, progress=progress,
                limit=remaining_limit, selection_payload=payload, selection_file=selection_file,
                skip_symbols=attempted, **ingestion_options,
            )
            attempted.update(row["symbol"] for row in result["results"])
            attempted.update(result.get("already_backfilled_symbols", []))
            counts.update(result["summary"])
            state["attempted"] += result.get("attempted", 0)
            state["summary"] = dict(counts)
            state["batches"].append({
                "run_id": result["run_id"], "attempted": result.get("attempted", 0),
                "summary": result["summary"], "stop_reason": result["stop_reason"],
                "requests": result.get("network", {}).get("requests", 0),
            })
            state["last_batch_file"] = str(folder.parent / result["run_id"] / "run.json")
            state["remaining_unattempted"] = sum(
                symbol not in attempted for symbol in result.get("remaining_jobs", [])
            )
            state["retry_cooldown_symbols"] = result.get("retry_cooldown_symbols", [])
            if result.get("asset_audit", {}).get("errors"):
                state.update(status="paused", stop_detail="Asset audit reported errors")
            elif result["stop_reason"] not in {"complete", "symbol_budget"}:
                state.update(status="paused", stop_detail=result.get("stop_detail") or result["stop_reason"])
            elif result["stop_reason"] == "complete":
                incomplete = any(key != "fresh" and value for key, value in counts.items())
                incomplete |= bool(state["retry_cooldown_symbols"])
                state["status"] = "complete_with_failures" if incomplete else "complete"
            elif limit is not None and state["attempted"] >= limit:
                state["status"] = "symbol_budget"
            elif not result["results"]:
                state.update(status="paused", stop_detail="No progress in the last batch")
            persist()
            if state["status"] != "running":
                break
    except (DownloadPaused, KeyboardInterrupt) as exc:
        state.update(status="paused", stop_detail=str(exc) or "Interrupted; cached progress retained")
    except Exception as exc:
        state.update(status="failed", stop_detail=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        try:
            persist()
        finally:
            lock.release()
    return state
