"""Command-line interface for market prices, charts, screening and saved reports."""
from market_analysis.storage import atomic_csv
import argparse
import json
from pathlib import Path
import sys

from .paths import CONFIG_DIR, OUTPUT_DIR, project_output, run_root, workflow_root
from .workflows import create_report, load_config


def _settings(parser):
    parser.add_argument("--config", type=Path, default=CONFIG_DIR / "report.toml")
    parser.add_argument("--mode", choices=["update", "cache_only", "full_refresh"])
    parser.add_argument("--as-of", help="Timezone-aware historical cutoff")
    parser.add_argument("--output-dir", type=Path)


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    report = commands.add_parser("report", help="Fetch, screen and export standard or entry-plan charts")
    _settings(report)
    report.add_argument(
        "--watchlist",
        type=Path,
        default=CONFIG_DIR / "watchlist.json",
        help="JSON, simple CSV or legacy metadata CSV",
    )
    report.add_argument("--chart-mode", choices=["standard", "entry_plan"], default="standard")
    report.add_argument("--timeframes", nargs="+", choices=["daily", "weekly"])
    window = report.add_mutually_exclusive_group()
    window.add_argument("--months", type=int)
    window.add_argument("--years", type=int)
    report.add_argument("--output-mode", choices=["report", "images_csv"])
    report.add_argument("--pdf-charts-per-page", type=int, choices=[1, 9, 12])
    report.add_argument("--cache-format", choices=["csv", "parquet"])
    report.add_argument("--no-pdf", action="store_true", default=None)
    report.add_argument("--png", action="store_true", default=None)
    report.add_argument("--html", action="store_true", default=None)
    report.add_argument("--bollinger", action=argparse.BooleanOptionalAction, help="Show Bollinger Bands (on by default)")
    valuation = report.add_mutually_exclusive_group()
    valuation.add_argument("--skip-valuations", action="store_true")
    valuation.add_argument("--cached-valuations", action="store_true")
    report.add_argument("--chart-workers", type=int, choices=range(1, 5))
    report.add_argument("--filter-markets", nargs="*", default=[])
    report.add_argument("--filter-categories", nargs="*", default=[])
    report.add_argument("--sort-column")
    report.add_argument("--sort-ascending", action="store_true")
    report.add_argument("--preview-page", type=int, help="Save one filtered chart-preview page as PNGs")
    report.add_argument("--charts-per-page", type=int, default=5)
    volume = commands.add_parser("volume", help="Rank latest completed-session open, close and volume")
    _settings(volume)
    volume.add_argument("--watchlist", type=Path, default=CONFIG_DIR / "volume_watchlist.json")
    volume.add_argument("--html", action="store_true")
    context = commands.add_parser("context", help="Build daily benchmark price context")
    context.add_argument("--folder", type=Path, required=True)
    context.add_argument("--session", required=True)
    context.add_argument("--symbols", nargs="+")
    context.add_argument("--cache-only", action="store_true")
    charts = commands.add_parser("charts", help="Build validated daily/weekly-report chart inputs")
    charts.add_argument("--folder", type=Path, required=True)
    charts.add_argument("--csv", type=Path, required=True)
    charts.add_argument("--as-of")
    charts.add_argument("--expected-date")
    charts.add_argument("--chart-mode", choices=["standard", "entry_plan"], default="standard")
    charts.add_argument("--cache-only", action="store_true")
    viewer = commands.add_parser("chart-viewer", help="Open interactive charts from the local price cache")
    viewer.add_argument("--config", type=Path, default=CONFIG_DIR / "report.toml")
    viewer.add_argument("--port", type=int, default=8765)
    recipe = commands.add_parser("recipe", help="Run a preserved dated research/report recipe")
    recipe.add_argument("name", nargs="?", help="Use --list for available recipes")
    recipe.add_argument("--list", action="store_true")
    recipe.add_argument("arguments", nargs=argparse.REMAINDER)
    render = commands.add_parser("render", help="Render source-linked Markdown to PDF")
    render.add_argument("arguments", nargs=argparse.REMAINDER)
    assets = commands.add_parser("assets", help="Audit or deduplicate local captured data/charts")
    assets.add_argument("action", choices=["audit", "consolidate"])
    assets.add_argument("--paths", nargs="+", type=Path, help="Limit the operation to the listed project assets")
    stocks = commands.add_parser("stocks", help="Refresh prices, market caps and valuations for the saved stock universe")
    stocks.add_argument("action", choices=["update"])
    stocks.add_argument("--config", type=Path, default=CONFIG_DIR / "universe.toml")
    for name, actions in (("universe", ("preview", "audit")), ("prices", ("backfill", "update", "calibrate"))):
        command = commands.add_parser(name, help="Maintain selected market histories" if name == "prices" else "Inspect configured symbol selection")
        command.add_argument("action", choices=actions)
        command.add_argument("--config", type=Path, default=CONFIG_DIR / "universe.toml")
        command.add_argument("--groups", nargs="+")
        if name == "universe":
            command.add_argument("--refresh", action="store_true", help="Refresh official listing directories; never calls Yahoo")
        else:
            command.add_argument("--limit", type=int)
            command.add_argument("--until-done", action="store_true", help="Backfill the full selection in bounded runs; stop on any pause")
            command.add_argument("--workload", choices=["backfill", "update"], default="backfill", help="Calibration workload")
    from .screen_cli import add_commands

    add_commands(commands)
    from .backtesting.cli import add_commands as add_backtesting_commands

    add_backtesting_commands(commands)
    from .discovery.cli import add_commands as add_discovery_commands

    add_discovery_commands(commands)
    from .fundamentals.cli import add_commands as add_fundamentals_commands

    add_fundamentals_commands(commands)
    from .fund_activity.cli import add_commands as add_fund_activity_commands

    add_fund_activity_commands(commands)
    from .qualitative.cli import add_commands as add_knowledge_commands

    from . import publications
    from .rs_history import add_arguments as add_rs_arguments

    publications.add_commands(commands)
    add_rs_arguments(commands.add_parser("rs-ratings", help="Build the canonical Fred6724 RS Rating history"))
    add_knowledge_commands(commands)
    return parser


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    # Forward renderer flags intact to its dedicated parser.
    if argv and argv[0] == "render":
        from .reports.render import main as render

        render(argv[1:])
        return 0
    args = build_parser().parse_args(argv)
    if args.command == "rs-ratings":
        from .rs_history import run_history

        return run_history(args)
    if args.command == "chart-viewer":
        from .chart_viewer import serve

        return serve(args.config, args.port)
    if args.command == "outputs":
        from . import publications

        return publications.run(args)
    if args.command == "knowledge":
        from .qualitative.cli import run

        return run(args)
    if args.command == "fund-activity":
        from .fund_activity.cli import run

        return run(args)
    if args.command == "fundamentals":
        from .fundamentals.cli import run

        return run(args)
    if args.command == "discovery":
        from .discovery.cli import run

        return run(args)
    if args.command in {"study", "backtest", "experiments"}:
        from .backtesting.cli import run

        return run(args)
    if args.command in {"metrics", "screen", "research"}:
        from .screen_cli import run

        return run(args)
    if args.command == "stocks":
        from .stocks import update_stocks
        from .universe_config import load_universe_config

        return update_stocks(load_universe_config(args.config))
    if args.command in {"universe", "prices"}:
        if args.command == "prices" and args.until_done and args.action != "backfill":
            raise ValueError("--until-done is supported only for prices backfill")
        from .universe_config import load_universe_config
        config = load_universe_config(args.config, args.groups)
        if args.command == "universe":
            from .universe import select_universe, preview, save_selection
            from .paths import PROJECT_DIR
            payload = preview(select_universe(config, refresh=args.refresh))
            if args.action == "audit":
                from .ingestion import queue_jobs, report_config
                from .cache import CacheStore
                from .calendars import utc_timestamp
                now = utc_timestamp()
                settings = report_config(config, PROJECT_DIR, now)
                registry_path = config.registry_path(PROJECT_DIR)
                registry = json.loads(registry_path.read_text()).get("records", {}) if registry_path.exists() else {}
                cache = CacheStore(settings)
                for action in ("backfill", "update"):
                    queue, pending, cooldown = queue_jobs(payload["selection"], registry, cache, settings, now, action, config)
                    payload[action] = {"eligible": len(queue), "pending_backfills": len(pending), "cooldown": len(cooldown)}
                payload["registry"] = {r["symbol"]: registry.get(r["symbol"], {}) for r in payload["selection"]}
            target = save_selection(payload, run_root("market-coverage", PROJECT_DIR))
            print(json.dumps(payload["summary"], indent=2))
            if args.action == "audit":
                print(json.dumps({k: payload[k] for k in ("backfill", "update")}, indent=2))
            print(f"Full selection and provenance: {target}")
            return 0
        if args.action == "calibrate":
            from .calibration import calibrate
            result = calibrate(config, workload=args.workload)
        elif args.until_done:
            from .backfill import run_full_backfill
            result = run_full_backfill(config, limit=args.limit)
        else:
            from .ingestion import run_ingestion
            result = run_ingestion(config, args.action, limit=args.limit)
        print(json.dumps(result, indent=2))
        unsuccessful_pass = "batches" in result and any(
            status != "fresh" and count for status, count in result.get("summary", {}).items()
        )
        return int(bool(result.get("stop_detail") or unsuccessful_pass or result.get("status") in {"paused", "failed", "complete_with_failures"} or any(r["Status"] != "fresh" for r in result.get("results", [])) or result.get("asset_audit", {}).get("errors")))
    if args.command in {"report", "volume"}:
        settings = dict(data_mode=args.mode, as_of=args.as_of, output_dir=args.output_dir)
        if args.command == "report":
            settings.update(
                timeframe=args.timeframes[0] if args.timeframes else None,
                export_timeframes=tuple(args.timeframes) if args.timeframes else None,
                display_months=args.months,
                display_years=args.years,
                output_mode=args.output_mode,
                pdf_charts_per_page=args.pdf_charts_per_page,
                cache_format=args.cache_format,
                export_pdf=False if args.no_pdf else None,
                export_png=args.png,
                export_html=args.html,
                show_bollinger=args.bollinger,
                chart_workers=args.chart_workers,
            )
        config = load_config(args.config, **settings)
        project_output(config.cache_dir)
        project_output(config.output_dir)
        if args.command == "volume":
            from .volume import run_volume

            history, ranking, status = run_volume(config, args.watchlist)
            folder = (
                (run_root("volume") if config.output_dir == OUTPUT_DIR else config.output_dir)
                / f"volume_{__import__('pandas').Timestamp.now(tz='UTC').strftime('%Y%m%dT%H%M%S%fZ')}"
            )
            folder.mkdir(parents=True, exist_ok=False)
            atomic_csv(history, folder / "historical_daily_prices.csv", index=False)
            atomic_csv(ranking, folder / "latest_price_volume_rankings.csv")
            atomic_csv(status, folder / "run_status.csv", index=False)
            if args.html:
                ranking.to_html(folder / "ranking.html", float_format=lambda n: f"{n:,.2f}")
            print(ranking.to_string())
            print(folder)
            from .assets import consolidate_assets

            consolidate_assets()
            return int(status["Status"].eq("failed").any())
        report = create_report(config, watchlist=args.watchlist, chart_mode=args.chart_mode)
        status = report.update()
        print(status.to_string(index=False))
        if not args.skip_valuations:
            if args.cached_valuations:
                from dataclasses import replace

                from .valuations import load_valuations

                report._valuations = load_valuations(
                    report.instruments, replace(config, data_mode="cache_only"), progress=None,
                )
                print(report.valuations().to_string(index=False))
            else:
                print(report.update_valuations().to_string(index=False))
        from .screening import filter_summary, preview_figures
        from .charts import plotting

        for timeframe in report.config.export_timeframes:
            summary = filter_summary(
                report.summary(timeframe),
                markets=args.filter_markets,
                categories=args.filter_categories,
                sort_column=args.sort_column,
                ascending=args.sort_ascending,
            )
            print(summary.to_string(index=False))
            if args.preview_page is not None:
                folder = (workflow_root("checks", "market-report") if config.output_dir == OUTPUT_DIR else config.output_dir) / ("preview_" + report.now.strftime("%Y%m%d_%H%M%S"))
                folder.mkdir(parents=True, exist_ok=True)
                for symbol, figure in preview_figures(
                    report,
                    summary,
                    timeframe=timeframe,
                    page=args.preview_page,
                    page_size=args.charts_per_page,
                ):
                    try:
                        target = folder / f"{symbol}_{timeframe}.png"
                        if target.is_symlink():
                            target.unlink()
                        figure.savefig(target, dpi=130)
                    finally:
                        plotting().close(figure)
        exported = report.export()
        print(json.dumps(exported, indent=2))
        from .assets import audit_assets, consolidate_assets

        paths = list(Path(exported["directory"]).rglob("*"))
        consolidate_assets(paths=paths)
        audited = [path for path in paths if path.is_symlink()]
        if config.data_mode != "cache_only":
            from filelock import FileLock

            price_files = [path for symbol in report.frames for path in report.cache.paths(symbol)
                           if path.is_file()]
            with FileLock(str(config.cache_dir / ".update.lock")):
                consolidate_assets(paths=price_files)
                audited.extend(path for path in price_files if path.is_symlink())
        audit = audit_assets(paths=audited)
        if audit["errors"]:
            print(f"Report asset audit failed: {audit['errors'][0]}", file=sys.stderr)
            return 1
        return int(status["Status"].eq("failed").any() or not report.frames)
    if args.command == "context":
        from .reports.prices import build_price_context

        kwargs = dict(symbols=args.symbols) if args.symbols else {}
        print(
            build_price_context(
                args.folder, args.session, data_mode="cache_only" if args.cache_only else "update", **kwargs
            ).to_string(index=False)
        )
    elif args.command == "charts":
        from .reports.charts import build_report_charts

        audit = build_report_charts(
            args.folder,
            watchlist=args.csv,
            as_of=args.as_of,
            expected_date=args.expected_date,
            chart_mode=args.chart_mode,
            data_mode="cache_only" if args.cache_only else "update",
        )
        print(f"Exported {len(audit['charts'])} charts")
    elif args.command == "recipe":
        from .reports.registry import list_recipes, run_recipe

        if args.list:
            print("\n".join(list_recipes()))
        elif args.name:
            return run_recipe(args.name, args.arguments)
        else:
            raise ValueError("Provide a recipe name or --list")
    elif args.command == "assets":
        from .assets import audit_assets, consolidate_assets

        paths = [project_output(path) for path in args.paths] if args.paths else None
        result = consolidate_assets(paths=paths) if args.action == "consolidate" else audit_assets(paths=paths)
        print(json.dumps(result, indent=2))
        return int(bool(result.get("errors")))
    if args.command in {"context", "charts"}:
        from .assets import consolidate_assets

        consolidate_assets()
    return 0
