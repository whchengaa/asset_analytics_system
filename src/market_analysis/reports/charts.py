"""Report-specific CSV chart workflows, without executing notebook cells."""
from market_analysis.storage import atomic_csv
import hashlib
import os
from pathlib import Path
import pandas as pd

from ..charts import plotting
from ..config import ReportConfig
from ..engine import MarketReport
from ..instruments import resolve_watchlist
from ..plans import EntryPlanReport, read_chart_inputs
from ..paths import CACHE_DIR, project_output
from ..utils import atomic_json
from ..workflows import create_report


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def link_artifact(source, target):
    """Expose one generated chart at a report path without making another copy."""
    source, target = Path(source).resolve(), Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink() or target.exists():
        target.unlink()
    target.symlink_to(os.path.relpath(source, target.parent))


def build_report_charts(
    folder,
    *,
    watchlist,
    as_of=None,
    expected_date=None,
    chart_mode="standard",
    data_mode="update",
    provider=None,
):
    folder = project_output(folder)
    folder.mkdir(parents=True, exist_ok=True)
    config = ReportConfig(
        as_of=as_of,
        price_basis="provider_close",
        data_mode=data_mode,
        cache_dir=CACHE_DIR,
        output_dir=folder / "chart_exports",
        output_mode="images_csv",
        snapshot_data=True,
    )
    report = create_report(config, watchlist=watchlist, chart_mode=chart_mode, provider=provider)
    status = report.update()
    observations, layouts = [], []
    for item in report.instruments:
        bars = report.bars(item.symbol, "daily")
        if len(bars) < 2:
            raise RuntimeError(f"{item.symbol}: insufficient completed bars; {status.to_dict('records')}")
        date = str(bars.index[-1].date())
        if expected_date and date != expected_date:
            raise RuntimeError(f"{item.symbol}: expected {expected_date}, got {date}")
        if expected_date and report.records[item.symbol]["Status"] != "fresh":
            raise RuntimeError(f"{item.symbol}: historical chart is not fresh")
        last, prior = bars.iloc[-1], bars.iloc[-2]
        row = dict(
            symbol=item.symbol,
            date=date,
            close=float(last.Close),
            day_change_pct=float((last.Close / prior.Close - 1) * 100),
        )
        row.update({f"ma{n}": float(last[f"SMA_{n}"]) for n in config.ma_windows})
        plan = getattr(report, "plans", {}).get(item.symbol)
        if plan:
            if plan.reference_date and date != plan.reference_date:
                raise RuntimeError(f"{item.symbol}: trade plan reference date differs from prices")
            difference = (
                None if plan.reference_close is None else (last.Close / plan.reference_close - 1) * 100
            )
            if difference is not None and abs(difference) > 2:
                raise RuntimeError(f"{item.symbol}: vendor/reference difference {difference:.2f}% exceeds 2%")
            row.update(
                chart_date=date,
                chart_close=float(last.Close),
                report_reference_close=plan.reference_close,
                vendor_difference_pct=difference,
                entry_price=plan.entry_price,
                failure_price=plan.failure_price,
                entry_high=plan.entry_high,
                entry_label=plan.entry_label,
                planned_risk_pct=plan.planned_risk_pct,
                group=plan.group,
            )
        observations.append(row)
    outputs = report.export()
    for row in observations:
        symbol = row["symbol"]
        image = folder / "charts" / f"{symbol}_daily.png"
        link_artifact(Path(outputs["png_directory"]) / image.name, image)
        atomic_csv(report.frames[symbol], folder / f"{symbol}_daily_source.csv")
        row.update(image=str(image), image_sha256=digest(image))
        fig = report.plot_stock(symbol, "daily")
        try:
            fig.canvas.draw()
            renderer = fig.canvas.get_renderer()
            subtitle = next(t for t in fig.texts if "Latest daily close:" in t.get_text())
            right = subtitle.get_window_extent(renderer).x1 / fig.bbox.width
            left = fig.axes[1].yaxis.get_tightbbox(renderer).x0 / fig.bbox.width
            if len(fig.axes) != 3 or right >= 0.98 or left < 0:
                raise RuntimeError(f"{symbol}: chart header/volume layout failed validation")
            layouts.append(
                dict(
                    symbol=symbol,
                    price_panel_height=fig.axes[0].get_position().height,
                    volume_panel_height=fig.axes[1].get_position().height,
                    subtitle_right_fraction=right,
                    volume_label_left_fraction=left,
                    no_chart_footer=True,
                    no_entry_failure_lines=True,
                    rsi_panel=True,
                )
            )
        finally:
            plotting().close(fig)
    atomic_csv(pd.DataFrame(observations), folder / "price_snapshot.csv", index=False)
    atomic_csv(status, folder / "chart_status.csv", index=False)
    atomic_csv(report.summary(), folder / "chart_summary.csv", index=False)
    source = Path(__file__).parents[1]
    audit = dict(
        source_type="python_package",
        source_unchanged=True,
        renderer_sha256={n: digest(source / n) for n in ("engine.py", "charts.py", "plans.py")},
        parameters=dict(
            chart_mode=chart_mode, as_of=as_of, price_basis=report.config.price_basis, data_mode=data_mode
        ),
        csv=str(Path(watchlist).resolve()),
        latest_complete_session=expected_date,
        charts=observations,
        outputs=outputs,
    )
    atomic_json(folder / "execution.json", audit)
    atomic_json(folder / "chart_manifest.json", audit)
    atomic_json(folder / "chart_layout_validation.json", layouts)
    return audit


def render_saved_frame(
    symbol,
    frame,
    destination,
    *,
    basis="adjusted",
    instrument=None,
    as_of=None,
    entry=None,
    stop=None,
    entry_high=None,
    dpi=165,
    formats=("png",),
    size_points=None,
):
    """Render captured prices through the same chart engine as live reports.

    Already-adjusted snapshots should pass basis='provider_close' to avoid applying
    Adj Close a second time. No provider is constructed and no cache is modified.
    """
    destination = project_output(destination)
    frame = frame.copy().sort_index()
    frame = frame.loc[~frame.index.duplicated(keep="last")]
    if frame.empty:
        raise ValueError(f"{symbol}: empty saved frame")
    if "Adj Close" not in frame:
        frame["Adj Close"] = frame.Close
    for column in ("Dividends", "Stock Splits"):
        if column not in frame:
            frame[column] = 0.0
    if instrument is None:
        config = ReportConfig(data_mode="cache_only")
        resolved = resolve_watchlist(
            [dict(symbol=symbol, category="Research", enabled=True)], config, progress=None
        )[0]
        if resolved.metadata_error:
            raise ValueError(f"{symbol}: supply instrument metadata for this saved snapshot")
        instrument = resolved
    as_of = (
        as_of
        or (pd.Timestamp(frame.index[-1]).tz_localize("UTC") + pd.Timedelta(days=1, hours=6)).isoformat()
    )
    config = ReportConfig(as_of=as_of, data_mode="cache_only", price_basis=basis, export_pdf=False)
    if entry is not None and stop is not None and 0 < stop < entry:
        inputs = read_chart_inputs(
            mode="entry_plan",
            inline_rows=[
                dict(
                    symbol=symbol,
                    category=instrument.category,
                    enabled=True,
                    entry_price=entry,
                    failure_price=stop,
                    entry_high=entry_high,
                    price_basis=basis,
                )
            ],
        )
        report = EntryPlanReport(config, [instrument], inputs.plans, progress=None)
    else:
        report = MarketReport(config, [instrument], progress=None)
    report.frames[symbol] = frame
    report.records[symbol] = dict(
        Symbol=symbol, Status="snapshot", Notes="Saved historical research snapshot"
    )
    figure = report.plot_stock(symbol, "daily")
    if size_points is not None:
        figure.set_size_inches(size_points[0] / 72, size_points[1] / 72)
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        for extension in formats:
            target = destination.with_suffix("." + extension)
            if target.is_symlink():
                target.unlink()
            figure.savefig(target, dpi=dpi)
    finally:
        plotting().close(figure)
    return destination.with_suffix("." + formats[0])
