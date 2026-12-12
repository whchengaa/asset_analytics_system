"""Reader-facing summaries built from frozen backtest tables."""
import json
from pathlib import Path
import tempfile

import pandas as pd

from ..calendars import utc_timestamp
from ..paths import PROJECT_DIR, output_reference, workflow_job
from ..publications import publish_formats
from .performance_report import number, percent, table


def rule_lines(rule):
    """Wrap the resolved rule as a readable list in Markdown and PDF."""
    if not rule:
        return ["Unavailable", ""]
    return [f"- `{key}` {json.dumps(value, ensure_ascii=False)}" for key, value in rule.items()] + [""]


def reading_summary(manifest, summary, coverage, *, sensitivity=None):
    config = manifest["config"]
    dates = f"{config['start']} to {config['end']}"
    usable = sum(row.get("status") == "usable" for row in coverage.values())
    verified = sum(row.get("revision_availability") == "observed_by_cutoff" for row in coverage.values())
    lines = ["## Scope", "",
             f"Requested sessions {dates}. Data cutoff {manifest['as_of']}.",
             f"Universe basis {manifest.get('universe_basis', 'unspecified')}. Usable histories {usable} of "
             f"{len(coverage)}. Revisions verified by the cutoff {verified} of {len(coverage)}.",
             f"Price basis {config.get('price_basis', 'unspecified')}.", ""]
    if manifest["mode"] == "study":
        lines.extend(["## Event study", "",
                      f"Signal reference {config.get('reference', 'unspecified')}. "
                      f"Endpoint {config.get('endpoint', 'unspecified')}. "
                      f"Outcomes through {config.get('outcome_end', config['end'])}.", "",
                      "The unconditional baseline uses eligible observations for each symbol and horizon. "
                      "Overlaps count completed event windows that share a period with another window.", "",
                      "### Trigger", "", *rule_lines(config.get("event"))])
        def format_value(value, unit):
            return percent(value) if unit == "return" else number(value)
        rows = [(r["symbol"], f"{r['horizon']} {r['horizon_unit'].replace('_', ' ')}", r["unit"],
                 r["events"], r["count"], r["overlapping"], format_value(r["median"], r["unit"]),
                 format_value(r["baseline_median"], r["unit"]))
                for r in summary.to_dict("records") if "symbol" in r]
        lines.extend([table(["Ticker", "Horizon", "Unit", "Events", "Complete", "Overlap",
                             "Median", "Baseline median"], rows), ""])
    else:
        row = summary.iloc[0]
        currency = config.get("base_currency", "")
        basis = row.get("benchmark_return_basis", config.get("benchmark_return_basis", "unspecified"))
        lines.extend(["## Portfolio results", "",
                      f"Benchmark {config.get('benchmark', 'unspecified')} in {currency}, using {basis}. "
                      f"Capital {number(row.get('initial_equity'))} {currency}. "
                      f"Costs per side {config.get('commission_bps', 0):g} bps commission and "
                      f"{config.get('slippage_bps', 0):g} bps slippage.", "",
                      table(["Metric", "Result"], [
                          ("Portfolio cumulative return", percent(row.get("total_return"))),
                          ("Benchmark cumulative return", percent(row.get("benchmark_return"))),
                          ("Maximum drawdown", percent(row.get("max_drawdown"))),
                          ("Closed / open trades", f"{number(row.get('closed_trades'), 0)} / "
                                                   f"{number(row.get('open_trades'), 0)}"),
                          ("Mean daily gross exposure", percent(row.get("mean_daily_exposure"))),
                      ]), "",
                      "Daily bar execution models opening prices and slippage. Check the fills and stale-price coverage "
                      "when a result depends on order timing or sparse histories.", ""])
        if sensitivity is not None and len(sensitivity):
            alt = sensitivity.iloc[0]
            lines.extend(["## Execution cost scenario", "",
                          "Both rows use the same saved strategy and dates. The second row changes execution costs "
                          "and applies the volume participation cap.", "",
                          table(["Execution", "Return", "Return change (pp)", "Drawdown", "Drawdown change (pp)", "Closed trades"], [
                              ("Baseline", percent(row.total_return), "0.00", percent(row.max_drawdown), "0.00", number(row.closed_trades, 0)),
                              ("Volume-sensitive", percent(alt.total_return), number(100 * (alt.total_return - row.total_return)),
                               percent(alt.max_drawdown), number(100 * (alt.max_drawdown - row.max_drawdown)), number(alt.closed_trades, 0)),
                          ]), ""])
        for side in ("entry", "exit"):
            lines.extend([f"## {side.title()} rule", "", *rule_lines(config.get(side))])
    return lines


def publish_summary(location, edition=None):
    from .reporting import EVIDENCE, checked, evidence_path, has_artifact, load_run

    folder, manifest = load_run(location, allow_archived=True)
    edition = edition or utc_timestamp().date().isoformat()
    if manifest.get("workflow") in {"spy-ema50-native-replay", "tenbagger-ranking", "tenbagger-maturity"}:
        return publish_replay_summary(folder, manifest, edition)
    if manifest["mode"] not in {"backtest", "study"}:
        raise ValueError("Use 'backtest inspect' to read archived evidence and its existing reports")
    def read(name):
        return pd.read_csv(checked(folder, name, manifest))

    config = manifest["config"]
    title = config.get("catalog", {}).get("title") or config["name"]
    coverage = json.loads(checked(folder, "coverage.json", manifest).read_bytes())
    alternative = read("liquidity_summary.csv") if has_artifact("liquidity_summary.csv", manifest) else None
    lines = [f"# {title}", "", *reading_summary(manifest, read("summary.csv"), coverage, sensitivity=alternative)]
    links = {label: folder / evidence_path(name, manifest) for label, name in EVIDENCE.items()
             if has_artifact(name, manifest) and checked(folder, name, manifest)}
    return publish_summary_files(folder, edition, title, lines, links)


def publish_replay_summary(folder, manifest, edition):
    from .reporting import checked

    workflow = manifest["workflow"]
    title = manifest["catalog"]["title"]
    links = {label: checked(folder, path, manifest) for label, path in manifest["artifact_roles"].items()}
    lines = [f"# {title}", ""]
    if workflow == "spy-ema50-native-replay":
        ordinary = pd.read_csv(links["Windows"]) if "Windows" in links else pd.DataFrame()
        if len(ordinary):
            ordinary["entries"] = ordinary.long_trades + ordinary.short_trades
        rotation = pd.read_csv(links["Rotation windows"]) if "Rotation windows" in links else pd.DataFrame()
        data = pd.concat([ordinary, rotation], ignore_index=True)
        anchor = data[data.window_id.eq(0)]
        windows = data[data.window_id.ne(0)]
        baseline = anchor.loc[anchor.variant.eq("opening-price")].return_fraction
        lines += ["Stocks are selected after observing the open. The following-open policies reserve stock "
                  "orders and execute them at the next session’s opening price. The opening-price scenario "
                  "reproduces the original entry assumption.", "",
                  f"Each run starts with USD {number(1000000, 0)}. Stock entries use USD {number(100000, 0)} "
                  "with 5 basis points per side and 3% annual short borrow. The SPY regime controls "
                  "permissions. The frozen roster includes historical share coverage gaps.", ""]
        if len(anchor):
            lines += [f"## Decade comparison for {anchor.iloc[0].start_date} to {anchor.iloc[0].end_date}", "",
                      table(["Variant", "Closing NAV", "Return", "Change (pp)", "Drawdown", "Entries"], [
                          (row.variant, number(row.ending_nav, 0), percent(row.return_fraction),
                           number((row.return_fraction - baseline.iloc[0]) * 100) if len(baseline) else "—",
                           percent(row.max_drawdown), number(row.entries, 0)) for row in anchor.itertuples()
                      ]), ""]
        lines += ["## Four-year rolling windows", "",
                  "The windows overlap. The subset with trades is identified retrospectively. Historical roster "
                  "and share coverage affect whether an entry is available.", "",
                  table(["Variant", "Windows", "With entries", "Median return", "Median with entries", "Median drawdown"], [
                      (name, len(rows), len(active := rows[rows.entries.gt(0)]),
                       percent(rows.return_fraction.median()), percent(active.return_fraction.median()),
                       percent(rows.max_drawdown.median()))
                      for name, rows in windows[windows.years.eq(4)].groupby("variant", sort=False)
                  ]), ""]
    elif workflow == "tenbagger-maturity":
        data = pd.read_csv(links["Summary"])
        lines += ["The published weekly momentum study blocked entries during the last four sessions before the "
                  "end and on the endpoint itself. The continuous variant can enter on an eligible signal "
                  "and values any remaining shares at the final close.", "",
                  "Both runs use the original 63-session momentum signal, four slots, a 10% stop, a 3× target "
                  "and 15 basis points per side over December 2022 through November 2026.", "",
                  table(["Variant", "Return", "Maximum drawdown", "Entries", "Closed trades"],
                        [(r["variant"], percent(r["return"]), percent(-r["drawdown"]), int(r["entries"]),
                          int(r["closed_trades"])) for r in data.to_dict("records")]), ""]
    else:
        data = pd.read_csv(links["Variants"])
        changes = pd.read_csv(links["Candidate changes"])
        liquid = changes[changes.universe.eq("Liquid")]
        dated = changes[changes.universe.eq("Dated shares $1bn+")]
        lines += [f"The corrected top-52 ranking masks nonfinite scores and breaks ties by symbol. "
                  f"The liquidity-only lane regained {int(liquid.recovered_candidates.sum())} candidate slots. "
                  f"The dated-share lane regained {int(dated.recovered_candidates.sum())} slots.", "",
                  "The table compares frozen configurations and dates from the archived search. "
                  "Return changes are measured in percentage points.", "",
                  table(["Sample", "Cases replayed", "Return changed", "Largest absolute change (pp)"],
                        [(sample.replace("-", " ").capitalize(), number(len(rows), 0),
                          int(rows.return_change_pp.abs().gt(1e-8).sum()),
                          number(rows.return_change_pp.abs().max()))
                         for sample, rows in data.groupby("sample", sort=False)]), ""]
    return publish_summary_files(folder, edition, title, lines, links,
                                 provenance={"parent_runs": manifest.get("parent_runs", [])})


def publish_summary_files(folder, edition, title, lines, links, *, provenance=None):
    from urllib.parse import quote
    from ..reports.render import main as render_pdf

    folder = Path(folder).resolve()
    work = workflow_job("work", "backtests", folder.name) / "report"
    work.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=work) as temporary:
        source = Path(temporary) / "report.md"
        report = Path(temporary) / "report.pdf"
        links = {**links, "Run manifest": folder / "manifest.json"}
        lines = [*lines, "## Saved evidence", "",
                 " · ".join(f"[{label}]({quote(str(path))})" for label, path in links.items()), ""]
        source.write_text("\n".join(lines), encoding="utf-8")
        render_pdf(["--source", str(source), "--output", str(report), "--title", title, "--edition", edition,
                    "--continuous"])
        references = dict(provenance or {})
        if run_path := output_reference(folder, "runs"):
            references["run_path"] = run_path
        return publish_formats({"pdf": report, "markdown": source}, family="backtests", edition=edition,
                               title=title, run_id=folder.name, root=PROJECT_DIR, provenance=references)
