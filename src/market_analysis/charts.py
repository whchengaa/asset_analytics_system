"""Matplotlib figures, paginated screening tables, and local report exports."""
from __future__ import annotations
from market_analysis.storage import atomic_csv

from dataclasses import asdict
from html import escape
import io
import math
import os
from pathlib import Path
import tempfile
import textwrap

import numpy as np
import pandas as pd

from .config import ReportConfig
from .constants import CATEGORY_ORDER, RSI_PERIOD, category_key, ordered_instruments
from .prices import bollinger_bands, moving_average
from .utils import atomic_json, package_versions

BACKGROUND, GRID = "#101113", "#27292c"
NAVY, INK, MUTED, TEAL, RED = "#eceef0", "#dedfe1", "#95999e", "#00a66b", "#ee3559"
# Futubull reference: MA10 white, MA20 pink, MA50 pale yellow,
# MA150 gold, MA200 blue. Volume MA uses the pale-yellow line.
MA_COLOURS = {200: "#2d79ed", 150: "#d0a024", 50: "#f5db94", 20: "#efa6c3", 10: "#dedfe1"}
BB_UPPER, BB_LOWER = "#9b803a", "#47899e"
BB_BOUND_ALPHA = 0.33
PRICE_ACCENT = "#eb802e"
_CONFIGURED = False


def plotting():
    global _CONFIGURED
    # Avoid writing font caches into a user's global matplotlib configuration.
    os.environ.setdefault("MPLCONFIGDIR", str(Path(tempfile.gettempdir()) / "market_report_mpl"))
    import matplotlib
    import matplotlib.pyplot as plt

    if not _CONFIGURED:
        from matplotlib import font_manager

        # Some macOS CJK fonts live in subfolders not scanned by matplotlib.
        for path in [
            "/System/Library/Fonts/PingFang.ttc",
            "/System/Library/Fonts/STHeiti Light.ttc",
            "/System/Library/Fonts/STHeiti Medium.ttc",
            "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
        ]:
            if Path(path).exists():
                try:
                    font_manager.fontManager.addfont(path)
                except (OSError, RuntimeError):
                    pass
        available = {font.name for font in font_manager.fontManager.ttflist}
        preferred = [
            "DejaVu Sans",
            "Noto Sans CJK SC",
            "Noto Sans CJK TC",
            "PingFang HK",
            "PingFang SC",
            "Heiti TC",
            "Heiti SC",
            "Arial Unicode MS",
        ]
        families = [name for name in preferred if name in available]
        matplotlib.rcParams.update(
            {
                # Explicit families enable matplotlib's per-glyph fallback; using
                # only generic sans-serif resolves to a single font and loses CJK.
                "font.family": families,
                "font.sans-serif": families,
                "font.size": 9,
                "axes.unicode_minus": False,
                "pdf.fonttype": 42,
                "axes.labelcolor": INK,
                "xtick.color": MUTED,
                "ytick.color": MUTED,
                "text.color": INK,
                "axes.facecolor": BACKGROUND,
                "axes.edgecolor": GRID,
                "axes.spines.top": False,
                "axes.spines.right": False,
                "savefig.facecolor": BACKGROUND,
                "figure.facecolor": BACKGROUND,
            }
        )
        _CONFIGURED = True
    return plt


def _page_heading(fig, title, subtitle):
    fig.text(0.045, 0.955, title, fontsize=12, weight="bold", color=INK)
    fig.text(0.045, 0.925, subtitle, fontsize=8, color=MUTED)


def page(title, subtitle=""):
    plt = plotting()
    fig = plt.figure(figsize=(11.69, 8.27), facecolor=BACKGROUND)
    _page_heading(fig, title, subtitle)
    return fig


def format_price(value):
    if pd.isna(value):
        return "N/A"
    if abs(value) < 1:
        return f"{value:,.6g}"
    return f"{value:,.2f}"


def format_percent(value):
    return "N/A" if pd.isna(value) else f"{value:+.2f}%"


def format_volume(value):
    if pd.isna(value):
        return "N/A"
    for scale, suffix in [(1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")]:
        if abs(value) >= scale:
            return f"{value / scale:,.2f}{suffix}"
    return f"{value:,.0f}"


def draw_price_bars(ax, x, selected, candlestick):
    """Draw provider bars or an explicitly requested close-only line."""
    from matplotlib.patches import Rectangle

    if candlestick:
        width = 0.65
        for date, (_, bar) in zip(x, selected[["Open", "High", "Low", "Close"]].iterrows()):
            if not np.isfinite(bar.to_numpy(dtype=float)).all():
                continue
            colour = TEAL if bar["Close"] >= bar["Open"] else RED
            ax.vlines(date, bar["Low"], bar["High"], color=colour, linewidth=0.8)
            height = abs(bar["Close"] - bar["Open"])
            ax.add_patch(
                Rectangle(
                    (date - width / 2, min(bar["Open"], bar["Close"])),
                    width,
                    max(height, bar["Close"] * 0.0001),
                    facecolor=colour,
                    edgecolor=colour,
                    linewidth=0.5,
                )
            )
        ax.autoscale_view()
    else:
        ax.plot(x, selected["Close"], color=INK, linewidth=1.4, label="Close", zorder=4)


def _style_chart_axis(ax, *, y_grid=True):
    ax.set_facecolor(BACKGROUND)
    ax.set_axisbelow(True)
    ax.grid(axis="both" if y_grid else "x", color=GRID, linewidth=0.55)
    ax.tick_params(labelsize=8, colors=MUTED, length=0)
    for spine in ax.spines.values():
        spine.set_visible(True)
        spine.set_color(GRID)
        spine.set_linewidth(0.55)


def _draw_bollinger_bands(ax, x, frame, *, middle_is_ma):
    if not middle_is_ma:
        ax.plot(x, frame["BB_middle"], color=MA_COLOURS[20], linewidth=1, label="BOLL middle")
    ax.plot(x, frame["BB_upper"], color=BB_UPPER, alpha=BB_BOUND_ALPHA, linewidth=1.15, label="BOLL upper")
    ax.plot(x, frame["BB_lower"], color=BB_LOWER, alpha=BB_BOUND_ALPHA, linewidth=1.15, label="BOLL lower")


def _draw_volume(ax, x, volume, average, colours, window):
    from matplotlib.ticker import FuncFormatter, MaxNLocator

    _style_chart_axis(ax)
    ax.bar(x, volume, width=0.65, color=colours, edgecolor="none", alpha=0.94)
    ax.plot(x, average, color=MA_COLOURS[50], linewidth=1.2, label=f"MAVOL{window}", zorder=3)
    ax.set_ylabel("Volume", fontsize=8)
    ax.yaxis.set_major_formatter(FuncFormatter(lambda value, _: format_volume(value)))
    ax.yaxis.set_major_locator(MaxNLocator(nbins=3, prune="lower"))


def _draw_rsi(ax, x, rsi):
    _style_chart_axis(ax, y_grid=False)
    ax.plot(x, rsi, color=MA_COLOURS[50], linewidth=1.25, zorder=3)
    for level in (30, 50, 70):
        ax.axhline(level, color=MUTED, linestyle=(0, (4, 4)), linewidth=0.8)
    ax.set_yticks([30, 50, 70])


def plot_stock(report, symbol, timeframe, *, figure=None, title_suffix="", lower_panel=None):
    from matplotlib.ticker import FuncFormatter, MaxNLocator

    item, config = report.by_symbol[symbol], report.config
    bars = report.bars(symbol, timeframe)
    record = report.records.get(symbol, {})
    status = record.get("Status", "not loaded")
    subtitle = (
        f"{timeframe.upper()}  /  {item.market}  /  {item.currency}  /  "
        f"{'Split/dividend adjusted prices' if config.price_basis == 'adjusted' else 'Provider Close (split-adjusted)'}  /  {status.upper()}"
    )
    if not bars.empty:
        daily = report.bars(symbol, "daily")
        last = daily.iloc[-1]
        subtitle += (
            f"  |  Latest daily close: {format_price(last['Close'])} {item.currency}"
            f" on {daily.index[-1].date()}"
        )
        if timeframe != "daily":
            subtitle += (
                f"  |  Weekly observations through {pd.Timestamp(bars['Source Date'].iloc[-1]).date()}"
            )
    suffix = f"  |  {title_suffix}" if title_suffix else ""
    title = textwrap.shorten(f"{symbol}  |  {item.name}", width=70 - len(suffix), placeholder="...") + suffix
    if figure is None:
        fig = page(title, subtitle)
    else:
        fig = figure
        fig.set_facecolor(BACKGROUND)
        _page_heading(fig, title, subtitle)
    if bars.empty:
        fig.text(0.06, 0.69, "No completed price bars available", fontsize=17, color=RED)
        message = record.get("Notes") or "No completed weekly observations are available yet."
        fig.text(0.06, 0.59, textwrap.fill(message, 110), fontsize=10, color=INK, va="top")
        return fig
    selected = bars.loc[bars.index >= config.chart_start(report.now)]
    if selected.empty:
        fig.text(0.06, 0.65, "No observations in the requested display window", fontsize=16, color=RED)
        return fig
    x = np.arange(len(selected))
    candle_colours = np.where(selected["Close"] >= selected["Open"], TEAL, RED)
    volume = config.show_volume and selected["Volume"].notna().any()
    # Reserve the right margin for the latest-price badge in preview and exports.
    price_bottom = 0.315 if volume else 0.185
    ax = fig.add_axes([0.08, price_bottom, 0.815, 0.86 - price_bottom])
    _style_chart_axis(ax)
    if volume:
        volume_ax = fig.add_axes([0.08, 0.179, 0.815, 0.10], sharex=ax)
        _draw_volume(
            volume_ax,
            x,
            selected["Volume"],
            selected[f"Volume_SMA_{config.volume_ma_window}"],
            candle_colours,
            config.volume_ma_window,
        )
        volume_ax.tick_params(axis="x", labelbottom=False)
    ax.tick_params(axis="x", labelbottom=False)
    lower_ax = fig.add_axes([0.08, 0.045, 0.815, 0.108], sharex=ax)
    if lower_panel is None:
        rsi = selected[f"RSI_{RSI_PERIOD}"]
        _draw_rsi(lower_ax, x, rsi)
        lower_ax.set_ylim(max(0, min(30, rsi.min()) - 7), min(100, max(70, rsi.max()) + 7))
        latest_rsi = rsi.iloc[-1]
        value = f"{latest_rsi:.3f}" if pd.notna(latest_rsi) else "N/A"
        lower_ax.text(0, 1.06, "RSI", transform=lower_ax.transAxes, va="bottom", fontsize=8)
        lower_ax.text(0.032, 1.06, f"RSI{RSI_PERIOD}:{value}", transform=lower_ax.transAxes,
                      va="bottom", color=MA_COLOURS[50], fontsize=8)
    else:
        lower_panel(lower_ax, x, selected)
    draw_price_bars(ax, x, selected, config.chart_type == "candlestick")
    unit = "D" if timeframe == "daily" else "W"
    for window in config.ma_windows:
        ax.plot(
            x,
            selected[f"SMA_{window}"],
            linewidth=1.25,
            color=MA_COLOURS.get(window),
            label=f"SMA {window}{unit}",
        )
    if config.show_bollinger:
        _draw_bollinger_bands(ax, x, selected, middle_is_ma=config.bb_window in config.ma_windows)
    latest_price = float(last["Close"])
    ax.axhline(
        latest_price,
        color=PRICE_ACCENT,
        linewidth=1.0,
        linestyle=(0, (5, 4)),
        alpha=0.85,
        gid="current_price_line",
    )
    ax.annotate(
        format_price(latest_price),
        xy=(1, latest_price),
        xycoords=ax.get_yaxis_transform(),
        xytext=(5, 0),
        textcoords="offset points",
        ha="left",
        va="center",
        fontsize=9,
        color=BACKGROUND,
        weight="bold",
        bbox={"boxstyle": "round,pad=.3", "facecolor": PRICE_ACCENT, "edgecolor": "none"},
        annotation_clip=False,
        zorder=20,
        gid="current_price_label",
    )
    quote = getattr(report, "extended_quotes", {}).get(symbol)
    if quote:
        extended_price = quote["price"]
        colour = "#65b9ee"
        ax.axhline(
            extended_price, color=colour, linewidth=0.9, linestyle=":", alpha=0.95, gid="extended_price_line"
        )
        # Offset neighbouring badges so both remain readable, with a connector
        # keeping the extended quote anchored to its actual price.
        gap = abs(
            ax.transData.transform((0, extended_price))[1] - ax.transData.transform((0, latest_price))[1]
        )
        offset = (22 if extended_price >= latest_price else -22) if gap < 28 else 0
        stamp = quote["time"].tz_convert("America/New_York").strftime("%m/%d %H:%M ET")
        ax.annotate(
            f"{quote['session']} {format_price(extended_price)}\n{stamp}",
            xy=(1, extended_price),
            xycoords=ax.get_yaxis_transform(),
            xytext=(5, offset),
            textcoords="offset points",
            ha="left",
            va="center",
            fontsize=7,
            color=BACKGROUND,
            weight="bold",
            bbox={"boxstyle": "round,pad=.3", "facecolor": colour, "edgecolor": "none"},
            arrowprops={"arrowstyle": "-", "color": colour} if offset else None,
            annotation_clip=False,
            zorder=21,
            gid="extended_price_label",
        )
    ax.set_yscale(config.price_scale)
    ax.set_ylabel(f"Price ({item.currency})", fontsize=9)
    ax.set_xlim(-1, len(selected))
    # Trading bars have equal spacing, like the reference, without empty weekends.
    lower_ax.xaxis.set_major_locator(MaxNLocator(nbins=7, integer=True))

    def date_label(position, _):
        index = int(round(position))
        return selected.index[index].strftime("%Y/%m/%d") if 0 <= index < len(selected) else ""

    lower_ax.xaxis.set_major_formatter(FuncFormatter(date_label))
    last_bar = selected.iloc[-1]
    if config.show_bollinger:
        fig.text(0.065, 0.905, f"BOLL({config.bb_window},{config.bb_std:g})", fontsize=8, color=INK)
        for left, key, label, colour in [
            (0.23, "BB_middle", "MID", MA_COLOURS[20]),
            (0.43, "BB_upper", "UPPER", BB_UPPER),
            (0.65, "BB_lower", "LOWER", BB_LOWER),
        ]:
            fig.text(left, 0.905, f"{label}: {format_price(last_bar[key])}", fontsize=8, color=colour)
    windows = sorted(config.ma_windows)
    for index, window in enumerate(windows):
        fig.text(
            0.065 + index * 0.89 / len(windows),
            0.88,
            f"MA{window}{unit}: {format_price(last_bar[f'SMA_{window}'])}",
            fontsize=8,
            color=MA_COLOURS.get(window, INK),
        )
    if volume:
        fig.text(
            0.08, 0.292, f"VOL: {format_volume(last_bar['Volume'])}", fontsize=8, color=candle_colours[-1]
        )
        fig.text(
            0.32,
            0.292,
            f"MAVOL{config.volume_ma_window}{unit}: {format_volume(last_bar[f'Volume_SMA_{config.volume_ma_window}'])}",
            fontsize=8,
            color=MA_COLOURS[50],
        )
    # Chart images have no footer. Data notes remain in status rows and exports.
    return fig


def draw_table(fig, headers, rows, rectangle, widths=None, signed_columns=()):
    ax = fig.add_axes(rectangle)
    ax.axis("off")
    table = ax.table(
        cellText=rows, colLabels=headers, cellLoc="left", colLoc="left", colWidths=widths, bbox=[0, 0, 1, 1]
    )
    table.auto_set_font_size(False)
    table.set_fontsize(8)
    for (row, col), cell in table.get_celld().items():
        cell.set_edgecolor(BACKGROUND)
        cell.PAD = 0.07
        if row == 0:
            cell.set_facecolor("#292d32")
            cell.get_text().set_color("white")
            cell.get_text().set_weight("bold")
        else:
            cell.set_facecolor("#181b1e" if row % 2 else "#202327")
            cell.get_text().set_color(INK)
            if col in signed_columns:
                value = str(rows[row - 1][col])
                cell.get_text().set_color(
                    TEAL if value.startswith("+") else (RED if value.startswith("-") else MUTED)
                )
    return table


def cover_page(report, timeframes, count):
    title = " & ".join(t.title() for t in timeframes) + " market report"
    fig = page(title, f"Generated {report.now.tz_convert('Asia/Hong_Kong').strftime('%Y-%m-%d %H:%M %Z')}")
    counts = report.status()["Status"].value_counts()
    fig.text(0.06, 0.73, str(len(report.instruments)), fontsize=58, weight="bold", color=NAVY)
    fig.text(0.20, 0.745, "instruments", fontsize=17, color=INK)
    fig.text(
        0.20,
        0.704,
        f"{counts.get('fresh', 0)} current  /  {counts.get('stale', 0)} stale  /  {counts.get('failed', 0)} failed",
        fontsize=11,
        color=TEAL if counts.get("failed", 0) == 0 else RED,
    )
    c = report.config
    details = [
        ("Timeframes", ", ".join(timeframes)),
        ("Moving averages", ", ".join(str(w) for w in c.ma_windows) + " periods (simple)"),
        (
            "Bollinger Bands",
            f"{c.bb_window} periods, +/- {c.bb_std:g} standard deviations, ddof={c.bb_ddof}"
            if c.show_bollinger
            else "Disabled (set show_bollinger=True to enable)",
        ),
        ("Volume average", f"{c.volume_ma_window} periods at the selected frequency"),
        (
            "Price basis",
            "Split/dividend adjusted OHLC"
            if c.price_basis == "adjusted"
            else "Provider Close (split-adjusted)",
        ),
        ("Chart window", f"From {c.chart_start(report.now).date()}"),
        (
            "Cache policy",
            f"{c.data_mode}; {c.overlap_days}-day overlap; {c.full_refresh_days}-day full refresh",
        ),
        ("Report pages", f"{count}, including chart/status pages and screening tables"),
        ("PDF chart layout", f"{c.pdf_charts_per_page} chart(s) per page"),
    ]
    for n, (label, value) in enumerate(details):
        y = 0.65 - n * 0.047
        fig.text(0.06, y, label, color=MUTED, fontsize=10)
        fig.text(0.29, y, value, color=INK, fontsize=10)
    notes = [
        "MA distance (%) = (latest completed DAILY close / moving average - 1) x 100.",
        "Weekly MAs use completed weeks; their observation date can precede the latest daily close.",
        "52W/13W ranges use daily High/Low over calendar weeks ending at the price date.",
        "Partial = insufficient range history. Gaps = missing sessions or possible suspensions.",
        "Volume uses provider units. Unavailable indicators are N/A; missing symbols remain in the index.",
    ]
    for n, line in enumerate(notes):
        fig.text(0.06, 0.17 - n * 0.023, line, fontsize=8, color=MUTED)
    return fig


def index_page(report, items, mapping, timeframes, part, parts):
    fig = page(
        "Chart index", f"Part {part}/{parts}  |  Page references include unavailable-data status pages"
    )
    headers = ["Symbol", "Name", "Market", "Status"] + [t.title() + " page" for t in timeframes]
    rows = [
        [
            i.symbol,
            textwrap.shorten(i.name, width=35, placeholder="..."),
            i.market,
            report.records[i.symbol]["Status"],
            *[mapping[(i.symbol, t)] for t in timeframes],
        ]
        for i in items
    ]
    height = min(0.72, 0.029 * (len(rows) + 1))
    widths = [0.12, 0.34, 0.08, 0.12] + [0.34 / len(timeframes)] * len(timeframes)
    draw_table(fig, headers, rows, [0.045, 0.81 - height, 0.91, height], widths)
    return fig


def summary_page(report, table, timeframe, part, parts):
    fig = page(
        f"{timeframe.title()} screening table",
        f"Part {part}/{parts}  |  Signed distances use the latest daily close  |  Prices remain in each instrument's currency",
    )
    c, unit = report.config, "D" if timeframe == "daily" else "W"
    n = len(table)
    height = 0.026 * (n + 1)
    headers = ["Symbol", "CCY", "Latest", "Price date", "MA date"] + [f"vs {w}{unit}" for w in c.ma_windows]
    rows = [
        [
            r["Symbol"],
            r["Currency"],
            format_price(r["Latest price"]),
            r["Price date"] or "N/A",
            r["MA date"] or "N/A",
            *[format_percent(r[f"vs {w}{unit} %"]) for w in c.ma_windows],
        ]
        for r in table.to_dict("records")
    ]
    # Dates get more room; the remaining width is shared by MA columns.
    widths = [0.10, 0.05, 0.09, 0.12, 0.12] + [0.52 / len(c.ma_windows)] * len(c.ma_windows)
    draw_table(fig, headers, rows, [0.045, 0.80 - height, 0.91, height], widths, range(5, len(headers)))
    range_top = 0.80 - height - 0.09
    fig.text(
        0.045, range_top + 0.035, "Trailing ranges and data coverage", fontsize=11, weight="bold", color=NAVY
    )
    headers = ["Symbol", "52W high", "52W low", "52W range", "13W high", "13W low", "13W range", "Data"]
    rows = [
        [
            r["Symbol"],
            format_price(r["52W high"]),
            format_price(r["52W low"]),
            r["52W coverage"],
            format_price(r["13W high"]),
            format_price(r["13W low"]),
            r["13W coverage"],
            r["Status"],
        ]
        for r in table.to_dict("records")
    ]
    draw_table(fig, headers, rows, [0.045, range_top - height, 0.91, height])
    fig.text(
        0.045,
        0.065,
        "Full-window MAs only. Range values are unchanged between daily and weekly tables. See run_status.csv for detailed diagnostics.",
        fontsize=7,
        color=MUTED,
    )
    return fig


def valuation_page(table, part, parts):
    from .valuations import RATIOS

    fig = page("Valuation table", f"Part {part}/{parts}  |  Current snapshots for all enabled instruments")
    headers = [
        "Symbol",
        "Name",
        "Current P/E\n(TTM)",
        "Forward P/E",
        "Current P/S\n(TTM)",
        "Forward P/S\n(next FY)",
        "Snapshot\nUTC date",
        "Status",
    ]
    rows = []
    for row in table.to_dict("records"):
        ratios = ["N/A" if pd.isna(row[column]) else f"{row[column]:,.2f}x" for column in RATIOS]
        rows.append(
            [
                row["Symbol"],
                textwrap.shorten(row["Name"], width=27, placeholder="..."),
                *ratios,
                str(row["Snapshot (UTC)"])[:10] if row["Snapshot (UTC)"] else "N/A",
                row["Status"],
            ]
        )
    height = 0.034 * (len(rows) + 1)
    draw_table(
        fig,
        headers,
        rows,
        [0.045, 0.80 - height, 0.91, height],
        [0.10, 0.18, 0.10, 0.10, 0.10, 0.12, 0.14, 0.16],
    )
    notes = [
        "Current P/E and P/S use Yahoo's trailing-12-month ratios; forward P/E is Yahoo's reported multiple.",
        "Forward P/S = market cap / next fiscal-year consensus revenue, with currency conversion when needed.",
        "N/A = unavailable, nonpositive or not applicable. Snapshots are current fundamentals, independent of chart as_of.",
        "See valuations.csv for full retrieval timestamps and per-symbol diagnostics. Cache lifetime is configurable.",
    ]
    for index, note in enumerate(notes):
        fig.text(0.045, 0.12 - index * 0.022, note, fontsize=7, color=MUTED)
    return fig


def chart_page_plan(charts, capacity, first_page):
    """Start each category with a divider, then fill only that category's sheets."""
    labels = {category_key(name): name for name in CATEGORY_ORDER}
    groups = {}
    for item, timeframe in charts:
        key = category_key(item.category)
        label = labels.get(key, item.category.strip() or "Uncategorized")
        groups.setdefault(key, {"category": label, "charts": []})["charts"].append((item, timeframe))
    plan = []
    for group in groups.values():
        plan.append({"page": first_page + len(plan), "category": group["category"], "charts": []})
        for offset in range(0, len(group["charts"]), capacity):
            plan.append(
                {
                    "page": first_page + len(plan),
                    "category": group["category"],
                    "charts": group["charts"][offset : offset + capacity],
                }
            )
    return plan


def packed_chart_placement(sheet_size, chart_size, capacity, count, slot):
    """Return the scale and translation from a chart page into its sheet slot."""
    columns, rows = {1: (1, 1), 4: (2, 2), 9: (3, 3), 12: (4, 3)}[capacity]
    if capacity == 4 and count < 3:
        columns, rows = count, 1
    sheet_width, sheet_height = sheet_size
    chart_width, chart_height = chart_size
    row, column = divmod(slot, columns)
    width, height = sheet_width / columns, sheet_height / rows
    x, y = column * width, sheet_height - (row + 1) * height
    if capacity == 4 and count == 3 and slot == 2:
        x = (sheet_width - width) / 2
    scale = min(width / chart_width, height / chart_height)
    return scale, x + (width - chart_width * scale) / 2, y + (height - chart_height * scale) / 2


def pack_chart_pages(source, destination, intro_count, charts, capacity, plan, individual=None):
    """Add category dividers and impose complete vector charts without headings.

    Reusing the rendered pages keeps standard/entry-plan annotations, searchable
    text and unavailable-data panels intact, without rasterising the charts.
    """
    from pypdf import PdfReader, PdfWriter, Transformation

    plt = plotting()
    reader, writer = PdfReader(source), PdfWriter()
    if reader.metadata:
        writer.add_metadata(dict(reader.metadata))
    for original in reader.pages[:intro_count]:
        writer.add_page(original)
    positions = {(item.symbol, timeframe): offset for offset, (item, timeframe) in enumerate(charts)}

    def get_chart(item, timeframe):
        offset = positions[item.symbol, timeframe]
        if individual is not None:
            return PdfReader(individual[offset]).pages[0]
        return reader.pages[intro_count + offset]
    first_chart = get_chart(*charts[0])
    size = (
        (float(first_chart.mediabox.width) / 72, float(first_chart.mediabox.height) / 72)
        if capacity == 1
        else (16.54, 11.69)
    )
    for entry in plan:
        batch = entry["charts"]
        if capacity == 1 and batch:
            item, timeframe = batch[0]
            writer.add_page(get_chart(item, timeframe))
            continue
        fig = plt.figure(figsize=size, facecolor=BACKGROUND)
        if not batch:
            fig.text(
                0.5, 0.5, entry["category"], ha="center", va="center", fontsize=32, weight="bold", color=INK
            )
        buffer = io.BytesIO()
        try:
            fig.savefig(buffer, format="pdf", bbox_inches=None)
        finally:
            plt.close(fig)
        sheet = writer.add_page(PdfReader(buffer).pages[0])
        sheet_size = float(sheet.mediabox.width), float(sheet.mediabox.height)
        for slot, (item, timeframe) in enumerate(batch):
            chart = get_chart(item, timeframe)
            chart_size = float(chart.mediabox.width), float(chart.mediabox.height)
            scale, tx, ty = packed_chart_placement(sheet_size, chart_size, capacity, len(batch), slot)
            sheet.merge_transformed_page(chart, Transformation().scale(scale).translate(tx, ty))
        sheet.compress_content_streams()
    # Merged pages can duplicate shared font resources; keep dense reports small.
    writer.compress_identical_objects()
    with open(destination, "wb") as stream:
        writer.write(stream)


def chart_data(report, symbol, timeframe):
    """Visible OHLCV and indicators, computed with the chart's full warm-up."""
    c = report.config
    columns = [
        "Open",
        "High",
        "Low",
        "Close",
        "Volume",
        "Source Date",
        *[f"SMA_{window}" for window in c.ma_windows],
        f"Volume_SMA_{c.volume_ma_window}",
        f"RSI_{RSI_PERIOD}",
    ]
    if c.show_bollinger:
        columns += ["BB_middle", "BB_upper", "BB_lower"]
    bars = report.bars(symbol, timeframe)
    if bars.empty:
        return pd.DataFrame(columns=columns).rename_axis("Date")
    return bars.loc[bars.index >= c.chart_start(report.now), columns]


def _save_chart(report, symbol, timeframe, png, pdf):
    fig = report.plot_stock(symbol, timeframe)
    try:
        if png is not None:
            fig.savefig(png, dpi=130)
        if pdf is not None:
            if isinstance(pdf, Path):
                fig.savefig(pdf, format="pdf", bbox_inches=None)
            else:
                pdf.savefig(fig, bbox_inches=None)
    finally:
        plotting().close(fig)


def _save_chart_worker(job):
    """Rebuild only the lightweight per-instrument report context in a child."""
    from .engine import MarketReport
    from .plans import EntryPlanReport

    config, item, now, record, computed, quote, plan, timeframe, png, pdf = job
    report = (MarketReport(config, [item], progress=None) if plan is None else
              EntryPlanReport(config, [item], {item.symbol: plan}, progress=None))
    report.now = now
    report.records[item.symbol] = record
    report._computed = computed
    if quote is not None:
        report.extended_quotes[item.symbol] = quote
    _save_chart(report, item.symbol, timeframe, png, pdf)


def _use_batch_backend():
    import matplotlib

    matplotlib.use("Agg")


def _parallel_charts(report, charts, folder, images, export_pdf):
    from concurrent.futures import ProcessPoolExecutor
    from multiprocessing import get_context

    workers = min(report.config.chart_workers, len(charts), os.cpu_count() or 1)
    individual = [folder / f"{i:05}.pdf" for i in range(len(charts))] if export_pdf else None
    # The spawn workers write files and do not need a GUI backend.
    with ProcessPoolExecutor(
        max_workers=workers, mp_context=get_context("spawn"), initializer=_use_batch_backend,
    ) as pool:
        # Bounded submission avoids enqueuing a copy of every history at once.
        for start in range(0, len(charts), 2 * workers):
            jobs = []
            for i, (item, timeframe) in enumerate(charts[start:start + 2 * workers], start):
                symbol = item.symbol
                computed = {(symbol, scale): report.bars(symbol, scale)
                            for scale in dict.fromkeys(("daily", timeframe))}
                jobs.append((
                    report.config, item, report.now, report.records[symbol], computed,
                    report.extended_quotes.get(symbol), getattr(report, "trade_plans", {}).get(symbol),
                    timeframe, images / f"{symbol}_{timeframe}.png" if images else None,
                    individual[i] if individual else None,
                ))
            list(pool.map(_save_chart_worker, jobs))
    return individual


def export_report(report):
    if not report.records:
        raise ValueError("Run report.update() before exporting.")
    plt = plotting()
    c = report.config
    images_csv = c.output_mode == "images_csv"
    export_pdf = c.export_pdf and not images_csv
    export_html = c.export_html and not images_csv
    export_png = c.export_png or export_html or images_csv
    timeframes = c.export_timeframes or (c.timeframe,)
    items = ordered_instruments(report.instruments)
    stamp = report.now.tz_convert("Asia/Hong_Kong").strftime("%Y%m%d_%H%M%S")
    from .paths import OUTPUT_DIR, run_root
    managed = c.output_dir == OUTPUT_DIR
    destination = (run_root("market-report") / pd.Timestamp.now(tz="UTC").strftime("%Y%m%dT%H%M%S%fZ")
                   if managed else c.output_dir / f"market_report_{stamp}")
    base, suffix = destination, 1
    while True:
        try:
            destination.mkdir(parents=True)
        except FileExistsError:
            destination = base.with_name(base.name + f"_{suffix}")
            suffix += 1
        else:
            break
    summaries = {
        t: report.summary(t).set_index("Symbol").loc[[i.symbol for i in items]].reset_index()
        for t in timeframes
    }
    for timeframe, summary in summaries.items():
        atomic_csv(summary, destination / f"summary_{timeframe}.csv", index=False, encoding="utf-8-sig")
    valuations = report.valuations().set_index("Symbol").loc[[i.symbol for i in items]].reset_index()
    valuation_path = destination / "valuations.csv"
    atomic_csv(valuations, valuation_path, index=False, encoding="utf-8-sig")
    atomic_csv(report.status(), destination / "run_status.csv", index=False, encoding="utf-8-sig")
    atomic_json(destination / "configuration.json", asdict(c))
    versions = package_versions()
    atomic_json(destination / "versions.json", versions)
    index_size, table_size, valuation_size = 28, 10, 16
    index_parts, summary_parts = math.ceil(len(items) / index_size), math.ceil(len(items) / table_size)
    valuation_parts = math.ceil(len(items) / valuation_size)
    intro_count = 1 + index_parts + summary_parts * len(timeframes) + valuation_parts
    charts = [(item, timeframe) for item in items for timeframe in timeframes]
    capacity = c.pdf_charts_per_page
    plan = chart_page_plan(charts, capacity, intro_count + 1) if export_pdf else []
    mapping = {
        (item.symbol, timeframe): entry["page"] for entry in plan for item, timeframe in entry["charts"]
    }
    slots = {
        (item.symbol, timeframe): slot
        for entry in plan
        for slot, (item, timeframe) in enumerate(entry["charts"], 1)
    }
    chart_page_count = sum(bool(entry["charts"]) for entry in plan)
    total_pages = intro_count + len(plan)
    outputs = {"directory": str(destination.resolve()), "valuations_csv": str(valuation_path.resolve())}
    images = destination / "charts" if export_png else None
    if images:
        images.mkdir()
        outputs["png_directory"] = str(images.resolve())
    parallel = c.chart_workers > 1 and len(charts) > 1 and (export_pdf or export_png)
    if export_pdf:
        from matplotlib.backends.backend_pdf import PdfPages

        pdf_path = destination / "market_report.pdf"
        temp_pdf = destination / ".market_report.tmp.pdf"
        render_pdf = destination / ".market_report.single.tmp.pdf"
        try:
            with PdfPages(render_pdf) as pdf:
                pdf.infodict().update(
                    Title="Daily and weekly market research",
                    Author="Market report notebook",
                    Subject="Moving averages, Bollinger Bands and price ranges",
                )

                def save(fig):
                    try:
                        pdf.savefig(fig, bbox_inches=None)
                    finally:
                        plt.close(fig)

                save(cover_page(report, timeframes, total_pages))
                for part, offset in enumerate(range(0, len(items), index_size), 1):
                    save(
                        index_page(
                            report,
                            items[offset : offset + index_size],
                            mapping,
                            timeframes,
                            part,
                            index_parts,
                        )
                    )
                for timeframe in timeframes:
                    for part, offset in enumerate(range(0, len(items), table_size), 1):
                        save(
                            summary_page(
                                report,
                                summaries[timeframe].iloc[offset : offset + table_size],
                                timeframe,
                                part,
                                summary_parts,
                            )
                        )
                for part, offset in enumerate(range(0, len(items), valuation_size), 1):
                    save(
                        valuation_page(
                            valuations.iloc[offset : offset + valuation_size], part, valuation_parts
                        )
                    )
                if not parallel:
                    for item, timeframe in charts:
                        png = images / f"{item.symbol}_{timeframe}.png" if images else None
                        _save_chart(report, item.symbol, timeframe, png, pdf)
            with tempfile.TemporaryDirectory(dir=destination) as scratch:
                individual = _parallel_charts(report, charts, Path(scratch), images, True) if parallel else None
                pack_chart_pages(render_pdf, temp_pdf, intro_count, charts, capacity, plan, individual)
            os.replace(temp_pdf, pdf_path)
        finally:
            temp_pdf.unlink(missing_ok=True)
            render_pdf.unlink(missing_ok=True)
        outputs["pdf"] = str(pdf_path.resolve())
    if export_png and not export_pdf:
        if parallel:
            _parallel_charts(report, charts, destination, images, False)
        else:
            for item, timeframe in charts:
                _save_chart(report, item.symbol, timeframe, images / f"{item.symbol}_{timeframe}.png", None)
    chart_files = []
    if images_csv:
        data_dir = destination / "chart_data"
        data_dir.mkdir()
        for item, timeframe in charts:
            data = chart_data(report, item.symbol, timeframe)
            filename = f"{item.symbol}_{timeframe}.csv"
            atomic_csv(
                data,
                data_dir / filename,
                index_label="Date",
                encoding="utf-8-sig",
                date_format="%Y-%m-%d",
                float_format="%.12g",
            )
            chart_files.append(
                {
                    "symbol": item.symbol,
                    "timeframe": timeframe,
                    "category": item.category,
                    "currency": item.currency,
                    "png": f"charts/{item.symbol}_{timeframe}.png",
                    "csv": f"chart_data/{filename}",
                    "rows": len(data),
                }
            )
        outputs["chart_data_directory"] = str(data_dir.resolve())
    if export_html:
        cards = []
        for item in items:
            for timeframe in timeframes:
                title = escape(f"{item.symbol} - {item.name} - {timeframe}")
                cards.append(
                    f'<article data-market="{escape(item.market)}"><h2>{title}</h2>'
                    f'<img loading="lazy" src="charts/{escape(item.symbol)}_{timeframe}.png" alt="{title}"></article>'
                )
        html = (
            '<!doctype html><html lang="en"><meta charset="utf-8"><title>Market charts</title><style>'
            "body{font:16px system-ui;background:#101113;color:#dedfe1;margin:32px}article{background:#181b1e;margin:24px 0;padding:20px;border-radius:12px}"
            "img{width:100%;height:auto}h2{font-size:14px}table{font-size:12px;border-collapse:collapse}th,td{padding:8px;text-align:left}</style><h1>Market charts</h1>"
            + "<h2>Current valuation snapshots</h2>"
            + valuations.to_html(index=False, na_rep="N/A", float_format=lambda v: f"{v:,.2f}x")
            + "<p>Forward P/S uses next fiscal-year estimated revenue. Snapshots are independent of chart as_of.</p>"
            + "".join(cards)
            + "</html>"
        )
        (destination / "gallery.html").write_text(html, encoding="utf-8")
        outputs["html"] = str((destination / "gallery.html").resolve())
    if c.snapshot_data:
        snapshots = destination / "daily_price_snapshot"
        snapshots.mkdir()
        for symbol, frame in report.frames.items():
            atomic_csv(frame, snapshots / f"{symbol}.csv", index_label="Date", float_format="%.17g")
    manifest = {
        "as_of": report.now.isoformat(),
        "timeframes": list(timeframes),
        "output_mode": c.output_mode,
        "price_basis": c.price_basis,
        "chart_data_start": str(c.chart_start(report.now).date()),
        "chart_files": chart_files,
        "instruments": [asdict(i) for i in items],
        "versions": versions,
        "total_pdf_pages": total_pages if export_pdf else 0,
        "pdf_charts_per_page": capacity,
        "chart_or_status_pages": chart_page_count,
        "chart_count": len(charts),
        "category_pages": [
            {"category": entry["category"], "page": entry["page"]} for entry in plan if not entry["charts"]
        ],
        "chart_pages": [
            {
                "symbol": i.symbol,
                "timeframe": t,
                "page": mapping.get((i.symbol, t)),
                "slot": slots.get((i.symbol, t)),
                "category": i.category,
                "has_bars": not report.bars(i.symbol, t).empty,
            }
            for i, t in charts
        ],
        "outputs": outputs,
    }
    if managed:
        from .publications import publish_formats

        family = "weekly" if list(timeframes) == ["weekly"] else "daily"
        edition = report.now.tz_convert("Asia/Hong_Kong").date().isoformat()
        published = publish_formats({fmt: outputs[fmt] for fmt in ("pdf", "html") if fmt in outputs},
                                    family=family, edition=edition, title="market-chart-report",
                                    run_id=destination.name, provenance={"cutoff": report.now.isoformat(),
                                                                        "timeframes": list(timeframes)})
        outputs.update({"published_" + fmt: str(path) for fmt, path in published.items()})
    atomic_json(destination / "manifest.json", manifest)
    return outputs


def _draw_level_labels(ax, levels):
    """Space labels vertically while pointing to their exact price coordinates."""
    low, high = ax.get_ylim()
    ordered = sorted(levels, key=lambda level: level["price"])
    spacing = min(.115 if any("\n" in level["label"] for level in ordered) else .085,
                  .9 / max(1, len(ordered) - 1))
    previous = .05 - spacing
    for i, level in enumerate(ordered):
        height = (level["price"] - low) / (high - low)
        ceiling = .95 - (len(ordered) - i - 1) * spacing
        height = max(previous + spacing, min(height, ceiling))
        previous = height
        color = _level_color(level["side"])
        ax.annotate(level["label"], xy=(1, level["price"]), xycoords=("axes fraction", "data"),
                    xytext=(1.055, height), textcoords="axes fraction", va="center", ha="left",
                    color=color, fontsize=min(10, 252 * spacing), annotation_clip=False,
                    arrowprops={"arrowstyle": "-", "color": color, "lw": .75, "relpos": (0, .5)},
                    zorder=14)


def _level_color(side):
    return "#6ce3b5" if side == "support" else "#ff8194"


def plot_research_period(frame, request, *, dates=None, config=None):
    """Render annotated dates using indicators warmed up on the observed history."""
    from matplotlib.ticker import FuncFormatter, MaxNLocator

    plt = plotting()
    if config is None:
        config = ReportConfig(**({"show_bollinger": request["show_bollinger"]}
                                if "show_bollinger" in request else {}))
    markers = request["markers"]
    direct = request.get("marker_style") == "direct"
    label_rows = 0 if direct else math.ceil(len(markers) / 2)
    panels = request["panels"]
    index = frame.index if dates is None else dates
    history = frame
    frame = history.reindex(index)
    if config.show_bollinger:
        bands = bollinger_bands(history["Close"], config.bb_window, config.bb_std, config.bb_ddof)
        for name, values in bands.items():
            frame[f"BB_{name}"] = values
    if "Volume" in panels:
        volume_average = moving_average(history["Volume"], config.volume_ma_window).reindex(index)
    levels = request.get("price_levels", ())
    labeled_levels = [level for level in levels if level.get("label")]
    chart_height = 4.5 + 1.15 * len(panels)
    footer_height = 0.8 + 0.25 * label_rows
    height = chart_height + footer_height + 1.25
    fig = plt.figure(figsize=(12, height), facecolor=BACKGROUND)
    fig.text(.055, 1 - .27 / height, f"{request['symbol']}  |  {request['label']}",
             fontsize=16, weight="bold")
    fig.text(.055, 1 - .56 / height, f"{request['id']}  ·  {request['timezone']}"
             f"  ·  {request['basis']}  ·  {request['unit']}", color=MUTED, fontsize=9)
    fig.text(.055, 1 - .79 / height,
             f"Shown {request['display_start']} to {request['display_end']}   |   "
             f"Measured {request['measurement_label']}", fontsize=10)
    zones = any("lower" in level for level in levels)
    right = .73 if zones else .76 if labeled_levels else .96
    headers = {}
    if direct:
        ratios = [.66, 3.6, *([.32, 1.15] * len(panels))]
        grid = fig.add_gridspec(len(ratios), 1, left=.082, right=right,
                               top=1 - 1.29 / height, bottom=footer_height / height,
                               height_ratios=ratios, hspace=.12)
        price = fig.add_subplot(grid[1])
        panel_axes = {name: fig.add_subplot(grid[2 * i + 3], sharex=price)
                      for i, name in enumerate(panels)}
        for i, ax in enumerate([price, *panel_axes.values()]):
            header = fig.add_subplot(grid[2 * i])
            header.set_axis_off()
            headers[ax] = header
    else:
        grid = fig.add_gridspec(1 + len(panels), 1, left=.082, right=right,
                               top=1 - 1.42 / height, bottom=footer_height / height,
                               height_ratios=[4, *([1.15] * len(panels))], hspace=.14)
        price = fig.add_subplot(grid[0])
        panel_axes = {name: fig.add_subplot(grid[i + 1], sharex=price)
                      for i, name in enumerate(panels)}
    axes = [price, *panel_axes.values()]
    x = np.arange(len(frame))
    candles = frame[["Open", "High", "Low", "Close"]].notna().all(axis=1).any()
    _style_chart_axis(price)
    draw_price_bars(price, x, frame, candles)
    price.set_ylabel(f"{'Price' if candles else 'Close line'} ({request['unit']})")
    plotted_touches = set()
    for index_offset, level in enumerate(levels):
        color = _level_color(level["side"])
        lower, upper = level.get("lower", level["price"]), level.get("upper", level["price"])
        if lower != upper:
            price.axhspan(lower, upper, facecolor=color, alpha=.18, edgecolor="none", zorder=1)
        for edge in (lower, upper) if lower != upper else (lower,):
            price.axhline(edge, color=color, linestyle=(index_offset % 3, (1, 2)), lw=1.45, zorder=5)
        for touch in level.get("touches", ()):
            key = (touch["date"], touch["price"], level["side"])
            if key not in plotted_touches:
                price.scatter(index.get_loc(pd.Timestamp(touch["date"])), touch["price"],
                              s=21, facecolor=BACKGROUND, edgecolor=color, linewidth=1, zorder=7)
                plotted_touches.add(key)
    overlays = {int(column.split("_")[-1]): column for column in request["overlays"]}
    for window, column in sorted(overlays.items()):
        legend = f"MA{window}"
        if direct and frame[column].isna().all():
            legend += " (warm-up)"
        price.plot(x, frame[column], color=MA_COLOURS.get(window), lw=1.25, label=legend)
    if config.show_bollinger:
        matching_ma = overlays.get(config.bb_window)
        middle_is_ma = matching_ma is not None and np.allclose(frame[matching_ma], frame["BB_middle"], equal_nan=True)
        _draw_bollinger_bands(price, x, frame, middle_is_ma=middle_is_ma)
    if overlays or config.show_bollinger:
        if direct:
            handles, names = price.get_legend_handles_labels()
            headers[price].legend(handles, names, loc="lower left", bbox_to_anchor=(0, 1.13),
                                  fontsize=8, ncol=7, frameon=False, labelcolor="linecolor", borderaxespad=0)
        else:
            price.legend(loc="lower left", bbox_to_anchor=(0, 1.01), fontsize=8,
                         ncol=7, frameon=False, labelcolor="linecolor", borderaxespad=0)
    for name, ax in panel_axes.items():
        label = name.rsplit(".", 1)[-1]
        if name == "Volume":
            colours = np.where(frame["Close"] >= frame["Open"], TEAL, RED)
            _draw_volume(ax, x, frame[name], volume_average, colours, config.volume_ma_window)
            continue
        if label.startswith("rsi_"):
            _draw_rsi(ax, x, frame[name])
        else:
            _style_chart_axis(ax)
            ax.plot(x, frame[name], color=MA_COLOURS[50], lw=1.25)
        ax.set_ylabel(label.upper().replace("_", " "), fontsize=8)
    for line in request["thresholds"]:
        ax = panel_axes.get(line["metric"])
        if ax is not None:
            ax.axhline(line["y"], color=PRICE_ACCENT, linestyle=(0, (4, 4)), lw=.8)
            ax.annotate(f'Threshold {line["y"]:g}', xy=(.012, line["y"]), xycoords=ax.get_yaxis_transform(),
                        xytext=(0, 2), textcoords="offset points", va="bottom", fontsize=8, color=PRICE_ACCENT,
                        bbox={"facecolor": BACKGROUND, "edgecolor": "none", "pad": .8, "alpha": .85})
    if request.get("shade"):
        first, last = (index.get_loc(pd.Timestamp(request[k])) for k in ("measurement_start", "measurement_end"))
        for ax in axes:
            ax.axvspan(first, last, alpha=.12, color="#68a8df")
    styles = {"signal": ("#f2c56e", "D"), "reference": ("#72b8ff", "s"),
              "endpoint": ("#79c8ff", "v"), "buy": ("#6ce3b5", "^"),
              "sell": ("#ff8194", "v"), "valuation": ("#b8a9ff", "s"),
              "indicator": ("#f2c56e", "o")}
    occupied = {}
    direct_labels = []
    for n, marker in enumerate(markers, 1):
        pos = index.get_loc(pd.Timestamp(marker["date"]))
        y = marker["y"]
        ax = panel_axes[marker["metric"]] if marker["kind"] == "indicator" else price
        color, shape = styles[marker["kind"]]
        if marker["kind"] == "signal":
            for panel in axes:
                if not direct or panel is not price:
                    panel.axvline(pos, color=color, alpha=.32, lw=.8, linestyle=":")
        if direct:
            offset = marker.get("leader_offset", .46) if ax is price else 0
            direct_labels.append((ax, pos + offset, y, marker["text"], color))
            continue
        ax.scatter(pos, y, s=34, marker=shape, color=color, zorder=7)
        bucket = (ax, int(pos / max(1, len(index) / 15)))
        slot = occupied.get(bucket, 0)
        occupied[bucket] = slot + 1
        dx = (12 + (slot // 2) * 9) * (1 if pos < len(index) * .80 else -1)
        dy = (16 + (slot // 2) * 12) * (1 if slot % 2 == 0 else -1)
        ax.annotate(str(n), xy=(pos, y), xytext=(dx, dy), textcoords="offset points",
                    ha="center", va="center", color=BACKGROUND, weight="bold", fontsize=8,
                    bbox={"boxstyle": "round,pad=.22", "fc": color, "ec": "none"},
                    arrowprops={"arrowstyle": "->", "color": color, "lw": .9}, zorder=12)
        details = f"{n}   {marker['date']}   {marker['text']}"
        if marker["kind"] not in {"indicator", "buy", "sell"}:
            details += f" · {marker.get('price_label', format_price(y))}"
        fig.text(.055 + .46 * ((n - 1) % 2), (footer_height - .30 - .25 * ((n - 1) // 2)) / height,
                 details, color=color, fontsize=8.5)
    for ax in axes:
        ax.margins(y=.20)
    for ax in axes[:-1]:
        ax.tick_params(axis="x", labelbottom=False)
    axes[-1].xaxis.set_major_locator(MaxNLocator(nbins=6 if labeled_levels else 8, integer=True))
    axes[-1].xaxis.set_major_formatter(FuncFormatter(
        lambda tick, _: index[int(round(tick))].strftime("%Y-%m-%d") if 0 <= round(tick) < len(index) else ""
    ))
    price.set_xlim(-1.5, len(index) + .5)
    if direct_labels:
        _draw_direct_labels(fig, direct_labels, headers, price)
    if labeled_levels:
        _draw_level_labels(price, labeled_levels)
    if request.get("note"):
        fig.text(.055, .18 / height, textwrap.fill(request["note"], 154), color=MUTED, fontsize=8)
    return fig


def _draw_direct_labels(fig, labels, headers, price):
    """Keep callouts above each plot and price leaders between candles."""
    from matplotlib.patches import ConnectionPatch

    for ax, header in headers.items():
        marks = sorted((mark[1:] for mark in labels if mark[0] == ax), key=lambda mark: mark[0])
        if not marks:
            continue
        x_left, x_right = ax.get_xlim()
        for i, (at, y, label, color) in enumerate(marks):
            # Only the thin leader enters the plot. Its price segment sits
            # outside the candle body and stops at the exact marker height.
            pos = (i + .5) / len(marks) if len(marks) > 1 else np.clip(
                (at - x_left) / (x_right - x_left), .12, .88
            )
            header.text(pos, .61, label, transform=header.transAxes,
                        ha="center", va="center", fontsize=9, color=color,
                        gid="direct_callout")
            fig.add_artist(ConnectionPatch(
                (pos, .30), (at, 1), coordsA=header.transAxes, coordsB=ax.get_xaxis_transform(),
                color=color, alpha=.58, linewidth=.65, zorder=8,
            ))
            fig.add_artist(ConnectionPatch(
                (at, 1), (at, y), coordsA=ax.get_xaxis_transform(), coordsB=ax.transData,
                color=color, alpha=.58, linewidth=.65, zorder=8,
            ))
            if ax is price:
                ax.hlines(y, at - .065, at + .065, color=color, linewidth=1.2, zorder=9)
            else:
                ax.scatter(at, y, s=15, color=color, zorder=9)
