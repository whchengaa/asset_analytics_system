"""Publish the portfolio performance report from checksummed simulation evidence."""
from pathlib import Path
import tempfile

import pandas as pd

from ..publications import publish_file
from .reporting import checked, has_artifact, load_run


def number(value, digits=2):
    return "Unavailable" if pd.isna(value) else f"{value:,.{digits}f}"


def percent(value):
    return "Unavailable" if pd.isna(value) else f"{value:.2%}"


def table(columns, rows):
    def cell(value):
        return str(value).replace("|", "\\|").replace("\n", " ")
    return "\n".join(["| " + " | ".join(columns) + " |", "|" + "|".join("---" for _ in columns) + "|",
                     *("| " + " | ".join(cell(v) for v in row) + " |" for row in rows)])


def publish_performance(location):
    folder, manifest = load_run(location)
    if manifest["mode"] != "backtest" or not has_artifact("daily_reconciliation.csv", manifest):
        raise ValueError("A portfolio run with daily reconciliation evidence is required")
    def read(name):
        return pd.read_csv(checked(folder, name + ".csv", manifest))
    summary = read("summary").iloc[0]
    daily = read("daily_reconciliation")
    if daily.empty:
        raise ValueError("No portfolio valuations are available")
    final = daily.iloc[-1]
    end = str(final["at"])[:10]
    cash = manifest["config"]["base_currency"]
    invested = final.nav - final.cash
    exposures = read("exposures")
    holdings = exposures.loc[exposures["at"].eq(final["at"])]
    scenario = read("shock")
    scenario = scenario.loc[scenario["at"].eq(final["at"])]
    coverage = manifest["ticker_selection"]
    import json
    sources = json.loads(checked(folder, "coverage.json", manifest).read_bytes())
    available = sum(sources.get(t, {}).get("status") == "usable" for t in coverage)
    verified = sum(sources.get(t, {}).get("revision_availability") == "observed_by_cutoff" for t in coverage)
    lines = [
        f"# {manifest['config']['name']} | portfolio performance", "",
        f"Simulated cash portfolio through {end} in {cash}. The requested window starts "
        f"{manifest['config']['start']}. Each daily value uses the last portfolio valuation on that UTC date.", "",
        table(["Measure", "Result"], [
            ("Opening capital", number(summary.initial_equity)), ("Closing NAV", number(final.nav)),
            ("Closing cash", number(final.cash)), ("Portfolio return", percent(summary.total_return)),
            (f"Benchmark return ({manifest['config'].get('benchmark', 'unspecified')})", percent(summary.benchmark_return)),
            ("Tracking error, annualized", percent(summary.tracking_error)), ("Maximum drawdown", percent(summary.max_drawdown)),
            ("Largest security weight", percent(final.largest_position_weight))]), "",
        f"The benchmark uses {summary.benchmark_return_basis} in {cash} from its first usable valuation. "
        + ("Distributions accrue to cash at the available FX rate without reinvestment."
           if summary.benchmark_return_basis == "cash_total_return" else "The benchmark excludes distributions."), "",
        f"Tracking error uses {int(summary.matched_daily_returns)} paired daily returns and "
        f"{int(summary.annualization_sessions)} sessions per year. The reported universe basis is "
        f"{manifest['universe_basis']}. Usable price inputs cover {available}/{len(coverage)} selected symbols. "
        f"Historical prices are reconstructed from the saved revisions. {verified}/{len(coverage)} selected revisions have verified observation timestamps by the research cutoff.", "",
        "## Daily reconciliation", "",
        f"{int(daily.status.eq('reconciled').sum())}/{len(daily)} valuation days reconcile. "
        f"{int(daily.status.eq('incomplete_fx').sum())} days lack an FX valuation and "
        f"{int(daily.stale_positions.gt(0).sum())} days carry a stale holding mark. "
        f"The maximum absolute P&L residual is {number(daily.pnl_residual.abs().max(), 8)} {cash}. "
        "The tolerance is the greater of 0.01 base-currency units and one ten-billionth of NAV. "
        "Price P&L uses closing FX and includes the price–FX interaction. Currency P&L uses the opening local price.", "",
    ]
    pnl = read("daily_contributions")
    if not pnl.empty:
        by_symbol = pnl.groupby("symbol")[["local_price", "fx", "dividends", "commissions", "slippage", "net_pnl"]].sum(min_count=1)
        lines.extend([table(["Security", "Local price", "FX", "Distributions", "Fees", "Slippage", "Net P&L"],
                            [(ticker, *(number(v) for v in row)) for ticker, row in by_symbol.sort_values("net_pnl").iterrows()]), ""])
    lines.extend(["## Closing exposures", "", table(["Dimension", "Bucket", f"Value ({cash})", "Weight"],
                  [(r.dimension, r.bucket, number(r.market_value), percent(r.weight))
                   for r in holdings.itertuples()]), ""])
    for dimension in ("issuer", "sector"):
        unmapped = holdings.loc[holdings.dimension.eq(dimension) & holdings.bucket.eq("Unmapped"), "market_value"].sum()
        lines.extend([f"{dimension.title()} mapping covers {percent((invested - unmapped) / invested if invested else None)} "
                      "of invested market value.", ""])
    lines.extend(["## FX shock", "", f"All non-{cash} currencies depreciate by 10% against {cash}. "
                  "Local prices and base-currency cash stay fixed. Currency is the trading denomination.",
                  "", table(["Security", "Currency", "FX move", f"Estimated P&L ({cash})"],
                            [(r.symbol, r.currency, percent(r.fx_shock), number(r.shock_pnl)) for r in scenario.itertuples()]),
                  "", f"Total scenario P&L is {number(final.shock_pnl)} {cash}.", ""])
    if has_artifact("liquidity_summary.csv", manifest):
        sensitivity = read("liquidity_summary").iloc[0]
        assumptions = manifest["config"]["liquidity_scenario"]
        lines.extend(["## Execution sensitivity", "",
            f"The alternative execution adds {assumptions['impact_bps']:g} bps times the square root of proposed "
            f"participation to each side and caps orders at {percent(assumptions['max_participation'])} of the prior "
            "published session's volume. Orders exceeding the cap are skipped for entries and retried for exits.", "",
            table(["Execution", "Return", "Fees", "Slippage"], [
                ("Fixed costs", percent(summary.total_return), number(summary.commissions), number(summary.slippage_cost)),
                ("Volume-sensitive", percent(sensitivity.total_return), number(sensitivity.commissions),
                 number(sensitivity.slippage_cost))]), ""])
    if has_artifact("sector_attribution_checks.csv", manifest):
        checks = read("sector_attribution_checks")
        evidence = manifest["config"]["analytics_evidence"]["benchmark_periods"]
        lines += ["## Benchmark sector attribution", "", f"The source is {evidence['source']}. "
                  "Daily Brinson–Fachler effects use beginning weights and base-currency net portfolio P&L. "
                  "Entry-day P&L in a sector with zero opening weight is reported separately.", "",
                  table(["Interval status", "Count"], list(checks.status.value_counts().items())), ""]
        if not checks.empty and "active_return" in checks and pd.notna(checks.iloc[-1].get("active_return")):
            last = checks.iloc[-1]
            lines += [f"Latest interval ends {last['end']}.", "",
                      table(["Daily effect", "Return"], [(key.replace("_", " ").title(), percent(last[key]))
                            for key in ("allocation", "selection", "interaction", "intraday_entry",
                                        "benchmark_return_gap", "residual", "active_return")]), ""]
    if has_artifact("factor_risk_checks.csv", manifest):
        checks = read("factor_risk_checks")
        evidence = manifest["config"]["analytics_evidence"]["factor_models"]
        lines += ["## Factor risk", "", f"The source is {evidence['source']}. Annual covariance and uncorrelated "
                  "security-specific variances determine modeled volatility. Base-currency cash has zero exposure.", "",
                  table(["Valuation status", "Count"], list(checks.status.value_counts().items())), ""]
        if not checks.empty and pd.notna(checks.iloc[-1].get("mapped_variance")):
            last = checks.iloc[-1]
            comp = read("factor_risk")
            lines += [f"Closing model {last.model_id} covers {percent(last.invested_weight_covered)} of invested NAV. "
                      f"Annual portfolio volatility is {percent(last.get('annual_portfolio_volatility'))}.", "",
                      table(["Factor", "Exposure", "Contribution to annual volatility"],
                            [(r.factor, number(r.exposure, 4), percent(r.volatility_contribution))
                             for r in comp.loc[comp["at"].eq(last["at"])].itertuples()]), ""]
    lines += ["## Saved evidence", "", f"Run `{manifest['run_id']}`. The run folder contains the checksummed "
              "input prices and calendars, orders, fills, holdings, daily contributions, reconciliation, exposures and scenario tables.", ""]
    report = "\n".join(lines)
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        source = Path(temp) / "portfolio-performance.md"
        source.write_text(report, encoding="utf-8")
        return publish_file(source, family="portfolio", edition=end, title="portfolio-performance",
                            view=manifest["config"]["name"], run_id=manifest["run_id"], revise=True,
                            provenance={"basis": "simulated", "benchmark": manifest["config"].get("benchmark")})
