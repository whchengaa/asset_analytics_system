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
            if action == "run":
                sub.add_argument("--publish", action="store_true", help="Publish the standard PDF and companion Markdown")
        charts = actions.add_parser("charts", help="Resume or verify a saved run's chart images")
        charts.add_argument("--run", required=True)
        explain = actions.add_parser("explain", help="Show the saved evidence for a record")
        explain.add_argument("--run", required=True)
        explain.add_argument("--id", required=True)
        summary = actions.add_parser("report", help="Publish the standard report from saved evidence")
        summary.add_argument("--run", required=True)
        summary.add_argument("--edition", help="ISO edition date, defaulting to today")
        if name == "backtest":
            report = actions.add_parser("portfolio-report", help="Publish a reconciled Markdown performance report")
            report.add_argument("--run", required=True)
            inspect = actions.add_parser("inspect", help="List evidence in a packaged or archived run")
            inspect.add_argument("--run", required=True)
            native = actions.add_parser("replay-spy", help="Rebuild and replay the frozen SPY EMA50 study")
            native.add_argument("--variant", action="append",
                                choices=("opening-price", "following-open", "profit-taking", "spy-rotation"))
            tenbagger = actions.add_parser("replay-tenbagger", help="Replay ranking or maturity corrections")
            tenbagger.add_argument("--check", required=True, choices=("ranking", "maturity"))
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


def differences(before, after, prefix=""):
    """Compare resolved configuration, including nested rule thresholds."""
    for key in sorted(before.keys() | after.keys()):
        left, right = before.get(key), after.get(key)
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(left, dict) and isinstance(right, dict):
            yield from differences(left, right, path)
        elif key not in before or key not in after or left != right:
            yield {"path": path, "before": left, "after": right}


def compare(locations):
    results = [load_run(location) for location in locations]
    _, baseline = results[0]
    cosmetic = {"name", "event_label", "chart_before", "chart_after", "chart_indicators", "catalog"}
    def config(run):
        return {**{k: v for k, v in run["config"].items() if k not in cosmetic}, "mode": run["mode"]}

    provenance = ("as_of", "ticker_selection", "sources", "resolved_fx", "metric_version", "universe_basis")
    comparable = {"start", "end", "outcome_end", "price_basis", "base_currency", "capital", "benchmark",
                  "benchmark_return_basis", "commission_bps", "slippage_bps", "liquidity_scenario"}
    baseline_summary = pd.read_csv(checked(results[0][0], "summary.csv", baseline))
    output = []
    for folder, run in results:
        changes = list(differences(config(baseline), config(run)))
        inputs = list(differences({k: baseline.get(k) for k in provenance}, {k: run.get(k) for k in provenance}))
        scenario = [d["path"] for d in changes if d["path"].split(".")[0] in comparable]
        scenario.extend(d["path"] for d in inputs if d["path"] != "as_of")
        summary = pd.read_csv(checked(folder, "summary.csv", run))
        deltas = {}
        if not scenario and run["mode"] == baseline["mode"] == "backtest" and len(summary) == len(baseline_summary) == 1:
            for metric in ("total_return", "max_drawdown"):
                old, new = baseline_summary.iloc[0].get(metric), summary.iloc[0].get(metric)
                if pd.notna(old) and pd.notna(new):
                    deltas[metric] = (new - old) * 100
        output.append({"run_id": run["run_id"], "differences_from_first": [d["path"] for d in changes + inputs],
                       "configuration_changes": changes, "input_changes": inputs, "scenario_differences": scenario,
                       "delta_percentage_points": deltas, "report": str(folder / "report.html"),
                       "summary": summary.to_dict("records")})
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
        if args.action == "report":
            from .report_summary import publish_summary

            print(publish_summary(args.run, args.edition))
            return 0
        if args.action == "inspect":
            from .catalog import report_metadata

            folder, _ = load_run(args.run, allow_archived=True)
            manifest = report_metadata(folder)
            print(json.dumps({"run": str(folder), "workflow": manifest.get("workflow"),
                              "status": manifest.get("status"), "parents": manifest.get("parent_runs", []),
                              "metadata": manifest.get("metadata_path", "manifest.json"),
                              "evidence": {role: str(folder / path)
                                           for role, path in manifest["artifact_roles"].items()}}, indent=2))
            return 0
        if args.action == "replay-spy":
            from .native_replay import replay_spy

            print(replay_spy(**({"variants": args.variant} if args.variant else {})))
            return 0
        if args.action == "replay-tenbagger":
            from .tenbagger import replay_momentum, replay_ranking

            print({"ranking": replay_ranking, "maturity": replay_momentum}[args.check]())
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
            if args.publish:
                from .report_summary import publish_summary

                print(publish_summary(str(folder)))
        print(f"{manifest['rendered_charts']}/{manifest['required_charts']} annotated images · "
              f"{manifest['status']}")
        print(folder / "report.html")
        return 0 if manifest["status"] == "complete" else 1
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"{args.command}: {exc}")
        return 1
