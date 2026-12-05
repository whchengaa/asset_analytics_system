"""Command line entry points for fund disclosures."""

from pathlib import Path
import json

from ..paths import CONFIG_DIR, PROJECT_DIR
from ..calendars import utc_timestamp

SOURCES = ("sec-13f", "sec-nport", "ark", "ishares")


def add_commands(commands):
    group = commands.add_parser("fund-activity", help="Import and compare public fund disclosures")
    actions = group.add_subparsers(dest="action", required=True)
    update = actions.add_parser("update", help="Download published data or replay saved source files")
    update.add_argument("--source", choices=SOURCES, required=True)
    method = update.add_mutually_exclusive_group()
    method.add_argument("--manifest", type=Path)
    method.add_argument("--input", type=Path, action="append")
    method.add_argument("--from-quarter")
    update.add_argument("--manager-cik", action="append", help="Limit EDGAR index downloads to this filer")
    update.add_argument("--fund", help="iShares fund ticker")
    update.add_argument("--force", action="store_true")
    actions.add_parser("audit")
    actions.add_parser("status")
    for action in ("report", "show"):
        command = actions.add_parser(action)
        command.add_argument(
            "--source", choices=SOURCES if action == "show" else SOURCES[:2], default="sec-13f"
        )
        command.add_argument("--quarter")
        command.add_argument("--as-of", help="UTC publication cutoff or another explicit timezone")
        command.add_argument("--mapping", type=Path, help="Additional dated common-equity CUSIP mappings")
        if action == "report":
            command.add_argument("--watchlist", type=Path, default=CONFIG_DIR / "watchlist.json")
        else:
            command.add_argument("--symbol")
            command.add_argument("--manager-cik")
            command.add_argument("--fund", help="N-PORT registrant CIK/series ID, or daily ETF ticker")
            command.add_argument("--date", help="Exact issuer source date")


def run(args, root=PROJECT_DIR):
    from .store import audit, receipts, validate_symbol

    data = root / "data/fund_activity"
    if args.action == "update":
        from .update import run_update

        result = run_update(args, root)
    elif args.action == "audit":
        result = audit(data)
    elif args.action == "status":
        result = [
            {
                "source": r["source"],
                "filings": r["filings"],
                "positions": r["positions"],
                "retrieved_at": r["evidence"]["retrieved_at"],
                "batch": r["id"],
            }
            for r in receipts(data)
        ]
    elif args.source in {"ark", "ishares"}:
        from .issuers import daily_view

        result = daily_view(data, args.source, utc_timestamp(args.as_of), args.symbol, args.fund, args.date)
    else:
        from .analysis import compare
        from ..workflows import load_rows

        if not args.quarter:
            raise ValueError("Supply --quarter for SEC holdings comparisons")
        owner = None
        if args.action == "report":
            symbols = set()
            omitted = {}
            for row in load_rows(args.watchlist):
                symbol = validate_symbol(row["symbol"])
                metadata = root / "data/market_cache/yahoo/daily/parquet" / (symbol + ".json")
                info = json.loads(metadata.read_bytes()) if metadata.is_file() else row
                if info.get("market") == "US" and info.get("asset_type") in {"stock", "equity"}:
                    symbols.add(symbol)
                else:
                    omitted[symbol] = [info.get("market"), info.get("asset_type")]
            if not symbols:
                raise ValueError(
                    "No enabled U.S. equities with verified instrument metadata in the watchlist"
                )
        else:
            symbols = {validate_symbol(args.symbol)} if args.symbol else None
            owner = args.manager_cik.zfill(10) if args.manager_cik else args.fund
            if symbols is None and not owner:
                raise ValueError("Identify a --symbol, --manager-cik or --fund")
        comparison = compare(
            root,
            args.source,
            args.quarter,
            as_of=args.as_of,
            symbols=symbols,
            owner=owner,
            manual=args.mapping,
        )
        if args.action == "report":
            from .report import publish

            comparison.manifest["outside_watchlist_scope"] = omitted
            result = publish(root, comparison)
        else:
            result = {
                "coverage": comparison.manifest,
                "gaps": comparison.gaps.to_dict("records"),
                "records": json.loads(comparison.changes.to_json(orient="records")),
            }
    print(json.dumps(result, indent=2, default=str, allow_nan=False))
    return int(isinstance(result, dict) and bool(result.get("errors")))
