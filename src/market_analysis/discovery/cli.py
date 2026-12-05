"""Explicit offline discovery commands and resumable provider profile enrichment."""
import argparse
import json
from pathlib import Path
import sys

from filelock import Timeout

from ..calendars import utc_timestamp
from .settings import load_settings


def add_commands(commands):
    discovery = commands.add_parser("discovery", help="Freeze and study price-led market observations")
    discovery.add_argument("--config", type=Path)
    actions = discovery.add_subparsers(dest="action", required=True)
    long_patterns = actions.add_parser("long-patterns", help="Replay US long setups and publish fresh paper alerts")
    long_patterns.add_argument("--as-of", help="Timezone-aware cutoff; defaults to now")
    long_patterns.add_argument("--reference-run", type=Path, help="Retain a prior research cohort and chosen rule")
    long_patterns.add_argument("--no-pdf", action="store_true", help="Only save structured results")
    replay = actions.add_parser("long-portfolio", help="Replay one frozen long-pattern portfolio and compare methodologies")
    replay.add_argument("--run", required=True)
    replay.add_argument("--cohort", choices=("pilot", "replication"), required=True)
    brief = actions.add_parser("long-brief", help="Render a saved long-pattern study as a PDF")
    brief.add_argument("--run-dir", type=Path, required=True)
    audit = actions.add_parser("audit", help="Inspect cached histories and profile coverage offline")
    audit.add_argument("--as-of")
    enrich = actions.add_parser("enrich", help="Archive Yahoo profiles with shared provider limits")
    enrich.add_argument("--limit", type=int, required=True)
    enrich.add_argument("--symbols", nargs="+", help="Prioritize specific cached symbols")
    enrich.add_argument("--pilot-from", type=Path, help="Update only stocks from a verified US large-cap scan bundle")
    enrich.add_argument("--continue-batches", action="store_true", help="Continue across committed provider batches")
    enrich.add_argument("--refresh-benchmark", action="store_true", help="Refresh the US comparison index before a pilot batch")
    reference = actions.add_parser("import-nasdaq", help="Archive structured Nasdaq reference data for eligible cached US stocks")
    reference.add_argument("--screener", type=Path, required=True)
    reference.add_argument("--dated-screener", type=Path, required=True)
    reference.add_argument("--earnings", nargs="*", type=Path, default=())
    reference.add_argument("--scope", choices=("us_large_cap", "us_listed"), default="us_large_cap")
    scan = actions.add_parser("scan", help="Create an immutable offline discovery bundle")
    scan.add_argument("--as-of", required=True, help="Timezone-aware UTC or offset timestamp")
    scan.add_argument("--scope", choices=("full_cache", "us_large_cap", "us_listed"), default="full_cache",
                      help="us_listed covers exchange-listed US stocks and ETFs without a cap floor")
    study = actions.add_parser("study", help="Save a linked leadership study")
    study.add_argument("--run-dir", type=Path, required=True)
    study.add_argument("--mode", choices=("exploratory", "as_known"), required=True)
    publish = actions.add_parser("publish", help="Apply reviewed evidence and refresh conditional checks offline")
    publish.add_argument("--run-dir", type=Path, required=True)
    publish.add_argument("--evidence", type=Path, required=True)


def run(args: argparse.Namespace):
    settings = load_settings(args.config)
    try:
        if args.action == "long-portfolio":
            from .long_actions import replay_archived

            print(replay_archived(args.run, args.cohort))
            return 0
        if args.action == "long-patterns":
            from .long_patterns import publish_long_research

            folder = publish_long_research(utc_timestamp(args.as_of), args.reference_run)
            result = {"run_dir": str(folder)}
            if not args.no_pdf:
                result["pdf"] = str(long_pdf(folder))
        elif args.action == "long-brief":
            result = {"pdf": str(long_pdf(args.run_dir))}
        elif args.action == "audit":
            from .inputs import audit

            result = audit(settings, utc_timestamp(args.as_of))
        elif args.action == "enrich":
            from .inputs import enrich, read_json
            from .run import load_bundle, refresh_us_benchmark

            symbols = list(dict.fromkeys(symbol.upper() for symbol in (args.symbols or ())))
            log = lambda message: print(message, file=sys.stderr, flush=True)
            if args.pilot_from:
                path, manifest = load_bundle(args.pilot_from)
                if manifest.get("kind") != "scan" or manifest.get("scope") != "us_large_cap":
                    raise ValueError("--pilot-from requires a US large-cap scan")
                permitted = {row["symbol"] for row in read_json(path / "membership.json")
                             if row["market"] == "US" and row["asset_type"] == "stock"}
                if not permitted or set(symbols) - permitted:
                    raise ValueError("The pilot has no stocks or some --symbols lie outside it")
                prioritized = [row["symbol"] for row in read_json(path / "research_queue.json")]
                symbols = symbols or list(dict.fromkeys([*prioritized, *sorted(permitted)]))
            if args.refresh_benchmark:
                if not args.pilot_from:
                    raise ValueError("Supply --pilot-from when refreshing the US benchmark")
                log(refresh_us_benchmark(settings, progress=log))
            result = enrich(settings, args.limit, symbols=symbols, continue_batches=args.continue_batches, progress=log)
        elif args.action == "import-nasdaq":
            from .reference import import_nasdaq

            result = import_nasdaq(settings, args.screener, args.dated_screener, args.earnings, scope=args.scope)
        elif args.action == "scan":
            from .run import scan

            folder, coverage = scan(settings, utc_timestamp(args.as_of),
                                    scope=args.scope,
                                    progress=lambda message: print(message, file=sys.stderr, flush=True))
            result = {"run_dir": str(folder), "price_coverage": coverage}
        elif args.action == "study":
            from .studies import study

            result = {"study_dir": str(study(settings, args.run_dir, args.mode))}
        else:
            from .publication import publish

            result = {"publication_dir": str(publish(settings, args.run_dir, args.evidence))}
    except (ValueError, OSError, Timeout) as exc:
        print(f"Discovery: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return int(bool(result.get("pause") or any(row["status"] == "failed" for row in result.get("results", []))))


def long_pdf(folder):
    try:
        from ..reports.long_pattern_brief import publish_brief
    except ModuleNotFoundError as exc:
        if exc.name == "reportlab":
            raise ValueError("Install the reports extra to render the PDF. The saved run can be rendered with long-brief.") from exc
        raise
    return publish_brief(folder)
