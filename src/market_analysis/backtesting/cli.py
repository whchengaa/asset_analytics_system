"""Offline study and portfolio commands."""
import json

import pandas as pd

from ..calendars import utc_timestamp
from .config import load_settings
from .events import run_study
from .history import Dataset
from .portfolio import Portfolio
from .reporting import checked, load_run, new_run, plain, resume


def add_commands(commands):
    for name, help_text in (("study", "Measure forward outcomes after historical conditions"),
                            ("backtest", "Simulate a strategy with shared portfolio capital")):
        parser = commands.add_parser(name, help=help_text)
        actions = parser.add_subparsers(dest="action", required=True)
        for action in ("validate", "run"):
            sub = actions.add_parser(action)
            sub.add_argument("--name", required=True, help="Saved preset name or TOML path")
            sub.add_argument("--cache-only", action="store_true", help="Default, requires local cached data")
            sub.add_argument("--as-of", help="Optional timezone-aware data freeze")
        charts = actions.add_parser("charts", help="Resume or verify a saved run's chart images")
        charts.add_argument("--run", required=True)
        explain = actions.add_parser("explain", help="Show the saved evidence for a record")
        explain.add_argument("--run", required=True)
        explain.add_argument("--id", required=True)
        if name == "backtest":
            report = actions.add_parser("portfolio-report", help="Publish a reconciled Markdown performance report")
            report.add_argument("--run", required=True)
    experiments = commands.add_parser("experiments", help="Compare saved research runs")
    actions = experiments.add_subparsers(dest="action", required=True)
    cohorts = actions.add_parser("entry-cohorts", help="Replay the frozen SPY/QQQ entry study")
    cohorts.add_argument("--config", help="Path to the dated price and rates configuration")
    compare = actions.add_parser("compare")
    compare.add_argument("--runs", nargs="+", required=True)
    grid = actions.add_parser("grid", help="Run a saved parameter grid in one selected period")
    grid.add_argument("--config", required=True)
    grid.add_argument("--period")
    grid.add_argument("--max-runs", type=int, default=16)


def explain(location, record_id):
    folder, manifest = load_run(location)
    requests = json.loads(checked(folder, "chart_requests.json", manifest).read_text())
    request = next((row for row in requests if row["id"] == record_id), None)
    if request is None:
        raise ValueError(f"No record {record_id!r} in the run")
    output = {"chart": str(folder / request["image"]), "annotations": request["markers"]}
    if request["kind"] == "event":
        for name in ("events", "outcomes"):
            frame = pd.read_csv(checked(folder, f"{name}.csv", manifest))
            output[name] = frame.loc[frame.id.eq(record_id)].to_dict("records")
    else:
        trade = pd.read_csv(checked(folder, "trades.csv", manifest))
        output["trade"] = trade.loc[trade.id.eq(record_id)].to_dict("records")
        fills = pd.read_csv(checked(folder, "fills.csv", manifest))
        row = output["trade"][0]
        dates = [row["entry_at"], row["exit_at"]]
        output["fills"] = fills.loc[fills.symbol.eq(row["symbol"]) & fills["at"].isin(dates)].to_dict("records")
    return output


def compare(locations):
    results = [load_run(location) for location in locations]
    relevant = ("start", "end", "outcome_end", "horizons", "horizon_unit", "outcome", "yield_multiplier",
                "endpoint_policy", "reference", "endpoint", "price_basis", "base_currency", "benchmark", "capital",
                "allocation", "allocation_mode", "max_positions", "commission_bps", "slippage_bps",
                "fx_max_age_days", "close_delay_minutes", "benchmark_return_basis", "risk_sessions_per_year", "liquidity_scenario")
    _, baseline = results[0]
    output = []
    for folder, run in results:
        diffs = [key for key in relevant if run["config"].get(key) != baseline["config"].get(key)]
        diffs.extend(key for key in ("mode", "ticker_selection", "sources", "resolved_fx", "metric_version")
                     if run[key] != baseline[key])
        summary = pd.read_csv(checked(folder, "summary.csv", run))
        output.append({"run_id": run["run_id"], "differences_from_first": diffs,
                       "report": str(folder / "report.html"), "summary": summary.to_dict("records")})
    return output


def run(args):
    try:
        if args.command == "experiments" and args.action == "entry-cohorts":
            from .entry_cohorts import run_cohorts

            print(run_cohorts(args.config))
            return 0
        if args.command == "experiments" and args.action == "grid":
            from .experiments import grid

            target, results = grid(args.config, args.period, args.max_runs)
            print(target)
            return 0 if all(row["status"] == "complete" for row in results) else 1
        if args.command == "experiments":
            print(json.dumps(plain(compare(args.runs)), indent=2))
            return 0
        if args.action == "portfolio-report":
            from .performance_report import publish_performance

            print(publish_performance(args.run))
            return 0
        if args.action == "explain":
            print(json.dumps(plain(explain(args.run, args.id)), indent=2))
            return 0
        if args.action == "charts":
            folder, manifest = resume(args.run)
        else:
            settings = load_settings(args.command, args.name)
            if args.as_of:
                settings.raw["as_of"] = utc_timestamp(args.as_of).isoformat()
            dataset = Dataset(settings)
            portfolio = Portfolio(dataset, settings) if args.command == "backtest" else None
            if args.action == "validate":
                print(json.dumps(plain({"as_of": dataset.now, "tickers": dataset.symbols,
                                        "coverage": dataset.coverage}), indent=2))
                if portfolio is not None:
                    return 0 if portfolio.models else 1
                return 0 if any(t in dataset.frames for t in dataset.symbols) else 1
            if not any(t in dataset.frames for t in dataset.symbols):
                raise ValueError("None of the selected tickers has readable cached data. Run validate for details.")
            if portfolio is not None and not portfolio.models:
                raise ValueError("No selected ticker has a usable execution model and FX route. Run validate for details.")
            tables, charts = portfolio.run() if portfolio is not None else run_study(dataset, settings)
            folder, manifest = new_run(dataset, settings, tables, charts)
        print(f"{manifest['rendered_charts']}/{manifest['required_charts']} annotated images · "
              f"{manifest['status']}")
        print(folder / "report.html")
        return 0 if manifest["status"] == "complete" else 1
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"{args.command}: {exc}")
        return 1
