"""Resumable prices-only jobs using MarketReport and the shared price cache."""

from collections import Counter, defaultdict, deque
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from contextlib import ExitStack, contextmanager
from dataclasses import replace
import json
import re
from pathlib import Path
import time

import pandas as pd

from .cache import CacheStore
from .calendars import MarketClock, utc_timestamp
from .config import ReportConfig
from .constants import YIELD_SYMBOLS
from .engine import MarketReport
from .instruments import resolve_watchlist, Instrument
from .listing_sources import MAINLAND_ETF_SOURCES
from .network import NetworkGuard, DownloadPaused, RequestBudgetExceeded
from .paths import PROJECT_DIR, run_root
from .provider import YahooProvider
from .universe import select_universe, save_selection, config_hash
from .utils import atomic_json, package_versions


def report_config(config, root, now):
    return ReportConfig(
        cache_dir=root / "data/market_cache",
        output_dir=run_root("market-coverage", root),
        fetch_start=str(
            (now.tz_localize(None).normalize() - pd.DateOffset(years=config.history.years)).date()
        ),
        overlap_days=config.history.overlap_days,
        close_delay_minutes=config.history.close_delay_minutes,
        download_threads=config.download.workers,
        download_batch_size=config.download.batch_size,
        max_attempts=config.download.max_attempts,
        timeout=config.download.timeout_seconds,
        retry_delay=config.download.retry_backoff_seconds,
        extended_quotes=False,
        stagger_full_refresh=True,
        metadata_source="history",
        quarantine_invalid_rows=config.download.quarantine_invalid_rows,
        prefetch_history_for_metadata=True,
        as_of=now.isoformat(),
    )


def cached_instrument(symbol, cache):
    path, meta_path = cache.paths(symbol)
    transaction = meta_path.with_suffix(".txn.json")
    if not path.exists() or not (meta_path.exists() or transaction.exists()):
        return None
    # Prefer committed identity; the journal supplies identity for an interrupted initial save.
    saved = json.loads((meta_path if meta_path.exists() else transaction).read_text())
    return Instrument(**{key: saved[key] for key in Instrument.__dataclass_fields__ if key in saved})


def validate_item(row, item):
    if item.metadata_error:
        raise ValueError(item.metadata_error)
    actual = {"stock": "equity"}.get(item.asset_type, item.asset_type)
    expected = row["asset_type"]
    if expected == "sovereign_yield":
        if actual != "index" or item.symbol not in YIELD_SYMBOLS:
            raise ValueError("Expected a supported sovereign-yield benchmark")
        return replace(
            item,
            asset_type="sovereign_yield",
            metadata_note="Raw provider yield level; percent scaling unverified; no conversion applied",
        )
    if expected and actual != expected:
        mainland_source = MAINLAND_ETF_SOURCES.get(item.market)
        if (
            expected == "etf"
            and actual == "equity"
            and mainland_source
            and row["market"] == item.market
            and row["symbol"] == item.symbol
            and item.currency == "CNY"
            and any(
                record.get("source") == mainland_source
                and record.get("market") == item.market
                and record.get("symbol") == item.symbol
                and record.get("kind") == "etf"
                and record.get("currency") == item.currency
                and record.get("exchange") == {"SH": "SSE", "SZ": "SZSE"}[item.market]
                for record in row.get("source_records", [])
            )
        ):
            return replace(
                item,
                asset_type="etf",
                metadata_note="ETF classification verified by official exchange directory; Yahoo equity classification retained in source metadata",
            )
        official = [
            r
            for r in row.get("source_records", [])
            if r.get("source") in {"hkex", "nasdaq", "other"}
            and r.get("kind") == "etf"
            and r.get("symbol") == item.symbol
            and (
                {"RMB": "CNY"}.get(r.get("currency"), r.get("currency")) == item.currency
                if r.get("source") == "hkex"
                else item.market == "US" and item.currency == "USD"
            )
        ]
        if (
            expected == "etf"
            and actual == "equity"
            and item.market in {"US", "HK"}
            and official
            and re.search(r"\bETF\b", item.name, re.I)
        ):
            item = replace(
                item,
                asset_type="etf",
                metadata_note="ETF classification corroborated by official exchange listing and Yahoo fund name; Yahoo quoteType=EQUITY conflicts and is retained in source metadata",
            )
        else:
            raise ValueError(f"Expected {expected}, Yahoo returned {actual}")
    if row["market"] and item.market != row["market"]:
        raise ValueError(f"Expected market {row['market']}, Yahoo returned {item.market}")
    return item


def queue_jobs(
    selection, registry, cache, settings, now, action, config, *, fill_missing_history=False,
    retry_symbols=(),
):
    clock = MarketClock(now, settings.history_start(now), settings.close_delay_minutes)
    buckets, pending, skipped = defaultdict(list), [], []
    retry_symbols = set(retry_symbols)
    for row in selection:
        symbol = row["symbol"]
        state = registry.get(symbol, {})
        if not settings.maximum_history:
            try:
                item = cached_instrument(symbol, cache)
                frame, meta = cache.load(item) if item else (None, {})
            except (OSError, KeyError, ValueError):
                if not fill_missing_history:
                    raise
                item, frame, meta = None, None, {}
            latest = clock.latest_completed(item.market) if item else None
            requested = pd.Timestamp(meta.get("history_checked_start", "2100-01-01"))
            needs_backfill = frame is None or (
                requested > settings.history_start(now) and not meta.get("maximum_history_checked_at")
            )
            if action == "update" and needs_backfill and not fill_missing_history:
                pending.append(symbol)
                continue
            if action == "backfill" and not needs_backfill:
                continue
            if action == "update" and not needs_backfill and frame.index.max() >= latest:
                continue
        cooldown = state.get("retry_after")
        if symbol not in retry_symbols and cooldown and utc_timestamp(cooldown) > now:
            skipped.append(symbol)
            continue
        buckets[(0 if row["explicit"] else 1, row["market"])].append(row)
    output = []
    for priority in (0, 1):
        queues = []
        for key in sorted(buckets):
            if key[0] == priority:
                queues.append(
                    deque(
                        sorted(
                            buckets[key],
                            key=lambda r: (
                                registry.get(r["symbol"], {}).get("last_attempt_at", ""),
                                r["symbol"],
                            ),
                        )
                    )
                )
        while any(queues):
            for queue in queues:
                if queue:
                    output.append(queue.popleft())
    return output, pending, skipped


@contextmanager
def metadata_batch(batch, settings, provider, guard, on_start):
    """Keep at most the configured workers active; checkpoint on the main thread."""
    pending = {}
    rows = iter(batch)
    pool = ThreadPoolExecutor(max_workers=settings.download_threads)

    def resolve(row):
        guard.check()
        item = resolve_watchlist(
            [{"symbol": row["symbol"], "category": ",".join(row["groups"]), "enabled": True}],
            settings, provider, progress=None,
        )[0]
        return validate_item(row, item)

    def schedule():
        row = next(rows, None)
        if row is not None:
            guard.check()
            on_start(row)
            pending[pool.submit(resolve, row)] = row

    def results():
        for _ in range(min(len(batch), settings.download_threads)):
            schedule()
        while pending:
            completed, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in completed:
                row = pending.pop(future)
                try:
                    item, error = future.result(), None
                except DownloadPaused:
                    raise
                except Exception as exc:
                    item, error = None, exc
                yield row, item, error
                schedule()
    cancelled = None
    try:
        yield results()
    except BaseException:
        with guard.mutex:
            if guard.halted is None:
                cancelled = DownloadPaused("Metadata batch cancelled; queued work retained")
                guard.halted = cancelled
        raise
    finally:
        for future in pending:
            future.cancel()
        pool.shutdown(wait=True, cancel_futures=True)
        # The local cancellation lasts only until this pool has drained.
        # A transport rejection observed by an in-flight worker still applies.
        if cancelled is not None and guard.halted is cancelled:
            guard.halted = None


def run_ingestion(
    config,
    action,
    *,
    limit=None,
    root=PROJECT_DIR,
    provider_factory=YahooProvider,
    as_of=None,
    progress=print,
    consolidate=True,
    selection_payload=None,
    selection_file=None,
    skip_symbols=(),
    budget_per_batch=False,
    fill_missing_history=False,
    guard=None,
    pause_on_stale=True,
    maximum_history=False,
    retry_symbols=(),
):
    root = Path(root).resolve()
    now = utc_timestamp(as_of)
    settings = report_config(config, root, now)
    if maximum_history:
        settings = replace(settings, maximum_history=True, prefetch_history_for_metadata=False)
    cache = CacheStore(settings)
    guard = guard or NetworkGuard(config.rate_limit, root / "data/ingestion")
    registry_path = config.registry_path(root)
    run_id = utc_timestamp().strftime("%Y%m%dT%H%M%S%fZ")
    folder = run_root("market-coverage", root) / run_id
    checkpoint = root / "data/ingestion" / (run_id + ".json")
    started = time.monotonic()
    result = dict(
        run_id=run_id,
        action=action,
        captured_at=now.isoformat(),
        config=config.snapshot(),
        config_hash=config_hash(config),
        versions=package_versions(),
        results=[],
        attempted=0,
        stop_reason="complete",
    )
    if maximum_history:
        result["history_period"] = "max"
    if limit is not None and (type(limit) is not int or limit < 1):
        raise ValueError("limit must be a positive integer")
    cap = config.download.max_backfill_symbols_per_run if action == "backfill" else float("inf")
    if limit is not None:
        cap = min(cap, limit)
    registry = {}
    registry_loaded = False
    queue = []
    payload = None
    attempted_symbols = set()
    consecutive_metadata_failures = 0

    def persist(*, boundary=False):
        if budget_per_batch and not boundary:
            return
        result["network"] = guard.summary()
        result["elapsed_seconds"] = time.monotonic() - started
        atomic_json(checkpoint, result)
        atomic_json(folder / "run.json", result)
        if registry_loaded and guard.job_lock.is_locked:
            atomic_json(registry_path, {"updated_at": utc_timestamp().isoformat(), "records": registry}, compact=True)

    try:
        with guard.job(), ExitStack() as before_unlock:
            if budget_per_batch:
                before_unlock.callback(persist, boundary=True)
            if selection_payload is not None:
                payload = selection_payload
            else:
                try:
                    payload = select_universe(config, root=root / "data/universe")
                except ValueError as exc:
                    if "snapshot missing/expired" not in str(exc):
                        raise
                    payload = select_universe(config, root=root / "data/universe", refresh=True)
            result["selection_file"] = str(selection_file or save_selection(payload, folder))
            registry = (
                json.loads(registry_path.read_text()).get("records", {}) if registry_path.exists() else {}
            )
            registry_loaded = True
            selected = {r["symbol"] for r in payload["selection"]}
            for symbol, record in registry.items():
                if not maximum_history or symbol in selected:
                    record["selected"] = symbol in selected
            for row in payload["selection"]:
                saved = registry.setdefault(row["symbol"], {"first_seen_at": now.isoformat()})
                listing = {
                    key: value for key, value in row.items()
                    if key not in {"cached", "first_date", "last_date", "validation"}
                }
                saved.setdefault("validation", "candidate")
                saved.update(**listing, selected=True, last_seen_at=now.isoformat())
            excluded_attempts = set(skip_symbols)
            candidates = [row for row in payload["selection"] if row["symbol"] not in excluded_attempts]
            queue, pending, skipped = queue_jobs(
                candidates,
                registry, cache, settings, now, action, config, fill_missing_history=fill_missing_history,
                retry_symbols=retry_symbols,
            )
            result.update(
                selected=len(selected),
                eligible=len(queue),
                pending_backfills=pending,
                retry_cooldown_symbols=skipped,
                attempted=0,
            )
            if action == "backfill":
                result["already_backfilled_symbols"] = sorted(
                    {row["symbol"] for row in candidates} - {row["symbol"] for row in queue} - set(skipped)
                )
            persist(boundary=True)
            provider = provider_factory(settings, guard=guard) if queue else None
            configure_timezones = getattr(provider, "configure_listing_timezones", None)
            if configure_timezones:
                configure_timezones(payload["selection"])
            if provider is not None and getattr(provider, "provenance", None):
                result["input_provenance"] = provider.provenance
            for offset in range(
                0,
                min(len(queue), int(cap) if cap != float("inf") else len(queue)),
                config.download.batch_size,
            ):
                batch = queue[
                    offset : offset
                    + min(
                        config.download.batch_size,
                        int(cap - offset) if cap != float("inf") else config.download.batch_size,
                    )
                ]
                if budget_per_batch:
                    guard.begin_batch()
                items = []
                def mark_started(row):
                    symbol = row["symbol"]
                    attempted_symbols.add(symbol)
                    record = registry[symbol]
                    record["last_attempt_at"] = now.isoformat()
                    record["validation"] = "candidate"
                    result["attempted"] += 1
                    # The weekend pass checkpoints completed batches. Each
                    # price write remains durable between checkpoints.
                    persist()

                with metadata_batch(batch, settings, provider, guard, mark_started) as resolved:
                    for row, item, error in resolved:
                        symbol = row["symbol"]
                        record = registry[symbol]
                        if error is None:
                            consecutive_metadata_failures = 0
                            record.update(
                                validation="validated", market=item.market, asset_type=item.asset_type,
                                currency=item.currency, timezone=item.timezone,
                                quote_unit="provider_yield_level_unverified"
                                if item.asset_type == "sovereign_yield" else item.currency,
                            )
                            items.append(item)
                        else:
                            consecutive_metadata_failures += 1
                            record.update(
                                status="failed", error=f"{type(error).__name__}: {error}",
                                retry_after=(now + pd.Timedelta(hours=config.download.failed_symbol_cooldown_hours)).isoformat(),
                            )
                            result["results"].append({"symbol": symbol, "Status": "failed", "Notes": record["error"]})
                        persist()
                        if consecutive_metadata_failures >= 3:
                            raise DownloadPaused(
                                "Three consecutive instrument failures; stopped to avoid repeated invalid requests"
                            )
                if items:
                    report = MarketReport(settings, items, provider, progress=progress)
                    paused = None
                    try:
                        report.update()
                    except DownloadPaused as exc:
                        paused = exc
                    for item in items:
                        symbol = item.symbol
                        record = registry[symbol]
                        if paused and (maximum_history or symbol not in report.frames):
                            continue
                        if paused:
                            report._finish_record(item)
                        status = report.records[symbol]
                        record.update(status=status["Status"], notes=status["Notes"])
                        saved_maximum = maximum_history and (
                            report.metadata.get(symbol, {}).get("maximum_history_requested_as_of") == now.isoformat()
                        )
                        if status["Status"] == "fresh" or saved_maximum:
                            frame = report.frames[symbol]
                            record.update(
                                first_date=str(frame.index.min().date()),
                                last_date=str(frame.index.max().date()),
                                rows=len(frame),
                                retry_after=None,
                                last_success_at=now.isoformat(),
                                error=None,
                            )
                            if saved_maximum:
                                record["maximum_history_checked_at"] = report.metadata[symbol]["maximum_history_checked_at"]
                        else:
                            record.update(
                                error=status["Notes"] or "Prices not current",
                                retry_after=(
                                    now + pd.Timedelta(hours=config.download.failed_symbol_cooldown_hours)
                                ).isoformat(),
                            )
                        result["results"].append({"symbol": symbol, **status})
                        persist()
                    if paused:
                        raise paused
                    recent = result["results"][-3:]
                    failures = {"failed", "stale"} if pause_on_stale else {"failed"}
                    if len(recent) == 3 and all(r["Status"] in failures for r in recent):
                        raise DownloadPaused("Three consecutive price failures; stopped")
                if budget_per_batch:
                    persist(boundary=True)
            result["remaining_jobs"] = [r["symbol"] for r in queue[result["attempted"] :]]
            if result["remaining_jobs"]:
                result["stop_reason"] = "symbol_budget"
    except (DownloadPaused, KeyboardInterrupt) as exc:
        result["stop_reason"] = (
            "request_budget"
            if isinstance(exc, RequestBudgetExceeded)
            else ("interrupted" if isinstance(exc, KeyboardInterrupt) else "paused")
        )
        result["stop_detail"] = str(exc) or "Interrupted; progress saved"
    finally:
        completed = {r["symbol"] for r in result["results"] if r["Status"] == "fresh"}
        result["remaining_jobs"] = [r["symbol"] for r in queue if r["symbol"] not in completed]
        result["summary"] = dict(Counter(r["Status"] for r in result["results"]))
        persist(boundary=True)
        if consolidate:
            from .assets import consolidate_assets, audit_assets

            paths = None
            if config.registry_name != "latest":
                # A named universe owns its price checkpoint, not every archived report.
                # Checked histories are also verified by CacheStore before skipping them.
                yahoo = settings.cache_dir / "yahoo"
                paths = []
                for symbol in sorted(attempted_symbols):
                    paths.extend(cache.paths(symbol))
                    paths.append(yahoo / "instrument_metadata" / f"{symbol}.json")
                    paths.extend((yahoo / "quarantine" / symbol).rglob("*"))
                paths = [p for p in paths if p.is_file() or p.is_symlink()]
                result["asset_audit_scope"] = "attempted_symbol_caches"
            result["asset_consolidation"] = consolidate_assets(root, paths=paths)
            result["asset_audit"] = audit_assets(root, paths=paths)
            atomic_json(folder / "run.json", result)
    return result
