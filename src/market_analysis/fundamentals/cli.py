"""Offline planning and explicit Yahoo fundamentals updates."""
import json
from pathlib import Path

from filelock import Timeout

from ..calendars import utc_timestamp
from ..paths import CONFIG_DIR, PROJECT_DIR
from .jobs import MARKET_NAMES, event_due, load_settings, pilot_rows, queue, select, status, summary, update
from .store import Store
from .yahoo import FAMILIES


def add_commands(commands):
    parser = commands.add_parser("fundamentals", help="Collect and audit dated fundamentals and ETF data")
    parser.add_argument("action", choices=("plan", "update", "status", "retry", "audit", "screen", "seed"))
    parser.add_argument("--settings", type=Path, default=CONFIG_DIR / "fundamentals.toml")
    parser.add_argument("--selection", type=Path, action="append")
    parser.add_argument("--market", choices=MARKET_NAMES, action="append")
    parser.add_argument("--symbol", action="append")
    parser.add_argument("--dataset", choices=tuple(FAMILIES), action="append")
    parser.add_argument("--pilot", action="store_true")
    parser.add_argument("--force", action="store_true", help="Refresh even if the last capture is current")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--run-id")
    parser.add_argument("--as-of")
    parser.add_argument("--commit", action="append", help="Pin a stored manifest for a reproducible screen")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--detailed", action="store_true")
    parser.add_argument("--reason", action="append", help="Retry only a given endpoint status or error type")


def print_result(result, detailed):
    omitted = {"receipts", "pending", "unresolved", "commits"}
    print(json.dumps({k: v for k, v in result.items() if detailed or k not in omitted}, indent=2, default=str))


def run(args):
    root = PROJECT_DIR
    store = Store(root / "data/market_cache")
    if args.action == "status":
        print_result(status(root, args.run_id, detailed=args.detailed), args.detailed)
        return 0
    if args.action == "audit":
        from ..assets import audit_assets

        audit = store.audit(args.commit)
        paths = [path for path in audit["files"] if path.is_symlink()]
        if paths:
            audit["errors"].extend(audit_assets(root, paths=paths)["errors"])
        audit["files"] = len(audit["files"])
        print_result(audit, args.detailed)
        return int(bool(audit["errors"]))
    if args.action in {"screen", "seed"}:
        from .research import run_research

        return run_research(args, root, store)
    if args.action == "retry" and args.run_id:
        if args.market or args.symbol or args.dataset or args.pilot or args.selection or args.limit or args.reason:
            raise ValueError("Retry --run-id resumes the exact frozen queue. Use retry without it for filters.")
        try:
            result = update(None, None, root=root, run_id=args.run_id, progress=lambda line: print(line, flush=True))
        except Timeout:
            print("Another fundamentals writer is active. Check fundamentals status.")
            return 1
    else:
        settings = load_settings(args.settings)
        rows, sources = select(root, markets=args.market or MARKET_NAMES, paths=args.selection)
        if args.symbol:
            requested = {symbol.upper() for symbol in args.symbol}
            rows = [row for row in rows if row["symbol"] in requested]
            if missing := requested - {row["symbol"] for row in rows}:
                raise ValueError(f"Symbols outside the saved selection: {sorted(missing)}")
        if args.pilot:
            rows = pilot_rows(rows, settings)
        now = utc_timestamp()
        membership = {"available_at": now.isoformat(), "sources": sources, "rows": rows,
                      "scope": "pilot" if args.pilot else "filtered" if args.symbol or args.market else "universe"}
        work = queue(rows, args.dataset or FAMILIES, settings, store.state(), now,
                     force=args.force or args.pilot, retry=args.action == "retry", event_listings=event_due(store, now),
                     reasons=args.reason)
        if args.limit is not None:
            if args.limit < 1:
                raise ValueError("--limit must be positive")
            work = work[:args.limit]
        if args.action == "plan":
            plan = {"listings": len(rows), "due_listings": len(work), "due_datasets": summary(work),
                    "selection": membership}
            if not args.detailed:
                plan.pop("selection")
            print_result(plan, args.detailed)
            return 0
        try:
            result = update(work, settings, root=root, membership=membership, progress=lambda line: print(line, flush=True))
        except Timeout:
            print("Another fundamentals writer is active. Check fundamentals status.")
            return 1
    print_result(result, args.detailed)
    return int(result["status"] == "paused" or bool(result["asset_audit"]["errors"]))
