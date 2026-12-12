"""Build a landscape chart book from a saved pattern screen."""

from collections import Counter
from dataclasses import replace
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd

from .cache import CacheStore
from .calendars import MarketClock, utc_timestamp
from .charts import plot_research_period, plotting
from .level_chart_report import _verified_rows
from .screen_history import SYMBOL, daily_prices, frozen_instrument
from .paths import project_output, run_workflow, workflow_job
from .patterns import PATTERN_ASSET_LABELS, PATTERN_LABELS, PATTERN_VERSION, STAGE_ORDER
from .prices import moving_average
from .storage import copy_artifact


LEGACY_CUP_LABELS = {"classic": "Cup and handle", "multiple": "Successive cups"}
INDEX_ROWS = 19


def _price(value):
    formatted = f"{float(value):,.4f}".rstrip("0").rstrip(".")
    whole, _, fraction = formatted.partition(".")
    return f"{whole}.{fraction.ljust(2, '0')}"


def _overview(path, manifest, groups, labels):
    from matplotlib import get_data_path
    from reportlab.lib.colors import HexColor
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.pdfbase.pdfmetrics import registerFont
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen.canvas import Canvas

    fonts = Path(get_data_path()) / "fonts" / "ttf"
    registerFont(TTFont("PatternSans", fonts / "DejaVuSans.ttf"))
    registerFont(TTFont("PatternSansBold", fonts / "DejaVuSans-Bold.ttf"))
    width, height = landscape(A4)
    chart = Canvas(str(path), pagesize=(width, height))
    current = manifest.get("pattern_version") == PATTERN_VERSION
    ink, muted, green = "#f0f3f4", "#b7bfc7", "#85dcbc"

    def text(x, y, value, size=10, color=ink, bold=False):
        chart.setFillColor(HexColor(color))
        chart.setFont("PatternSansBold" if bold else "PatternSans", size)
        chart.drawString(x, y, value)

    def background():
        chart.setFillColor(HexColor("#101113"))
        chart.rect(0, 0, width, height, fill=1, stroke=0)

    def line(y):
        chart.setStrokeColor(HexColor("#32373a"))
        chart.line(40, y, width - 40, y)

    matches = [row for rows in groups.values() for row in rows]
    counts = Counter(row["setup"] for row in matches)
    market = "HONG KONG" if manifest["market"] == "HK" else manifest["market"]
    assets = " AND ".join(PATTERN_ASSET_LABELS[kind].upper() for kind in groups)
    background()
    text(40, height - 49, f"CACHED {market} {assets}", 11, green, True)
    title = "VCP and cup-with-handle screen" if current else "Cup-and-handle screen"
    text(40, height - 104, title, 32, ink, True)
    scope = manifest.get("results_by_asset_type", {"stock": manifest["results"]})
    breakdown = "   /   ".join(f"{sum(scope.get(kind, {}).values()):,} {PATTERN_ASSET_LABELS[kind]}"
                               for kind in groups)
    text(40, height - 139, f"Completed session {manifest['expected_date']}   |   {breakdown}", 13, muted)
    unique = len({row["symbol"] for row in matches})
    text(40, height - 205, f"{unique} matching tickers", 23, green, True)
    pattern_totals = "   /   ".join(f"{counts[kind]} {label}" for kind, label in labels.items())
    text(320, height - 205, pattern_totals, 17, ink, True)
    line(height - 221)
    y = height - 249
    settings = manifest["settings"]
    lag = sum(int(row["lag_sessions"]) > 0 for row in matches)
    if current:
        unresolved = manifest["results"].get("unresolved", 0)
        confirmed = sum(row.get("volume_confirmed") == "True" for row in matches)
        breakouts = sum(row["stage"] == "breakout" for row in matches)
        descriptions = [
            f"Setups {len(matches) - breakouts}   |   Price breakouts {breakouts}   |   Volume-confirmed {confirmed}",
            f"{unresolved:,} instruments had incomplete, stale or insufficient contiguous inputs.",
            "VCP uses 2-6 adjacent pullbacks with rising lows and final-contraction volume dry-up.",
            "Cup with handle uses a rounded 35-325-session cup and a quiet 5-20-session upper-half handle.",
            "Each setup freezes its pivot before the next close is tested for a breakout.",
            f'Volume confirmation requires {manifest["breakout_volume_ratio"]:.2f}x the prior 50-session mean.',
        ]
    else:
        descriptions = [
            f'Trend and relative strength qualified for {manifest["trend_pass"]:,} tickers. '
            f'{manifest["results"].get("unresolved", 0):,} had incomplete or stale inputs.',
            f'Trailing 52-week return cutoff is the {settings["rs_percentile"]:g}th percentile within each asset type.',
            f'30-session relative performance is measured against {settings["benchmark"]}.',
            f'Trend requires {settings["min_trend_coverage"]:.0%} session coverage. '
            f'Bases stop at gaps longer than {settings["max_base_gap_sessions"]} sessions.',
            "Each cup has a rounded closing-price floor. Depth includes the lowest intraday wick.",
            f'Successive cups get shallower within a {settings.get("max_sequence_sessions", 252)}-session window and may end without a handle.',
            "The final cup's right rim is the pivot with a handle. Its left rim is the pivot without a handle.",
            f'Breakouts require {settings["breakout_volume_ratio"]:g}x average handle volume or the prior 20-session average without a handle.',
        ]
    if len(groups) > 1:
        for index, (asset, rows) in enumerate(groups.items()):
            title = "stocks" if asset == "stock" else PATTERN_ASSET_LABELS[asset]
            count = len({row["symbol"] for row in rows})
            evaluations = "   /   ".join(
                f'{coverage.get(asset, 0):,} evaluated for {labels[kind]}'
                for kind, coverage in manifest.get("evaluated_by_pattern", {}).items()
            )
            summary = f"{count} matching {title}"
            if evaluations:
                summary += f"   |   {evaluations}"
            descriptions.insert(index, summary)
    if lag:
        descriptions.append(f'Setups based on a prior session: {lag}. Each chart shows its price date.')
    for description in descriptions:
        text(40, y, description, 11, muted)
        y -= 23
    line(60)
    basis = "Split-adjusted prices" if manifest["price_basis"] == "provider_close" else "Daily adjusted prices"
    text(40, 39, f"{basis}   |   Pivot and support are shown in the quote currency", 9, muted)
    chart.showPage()
    for kind, rows in groups.items():
        for position in range(0, len(rows), INDEX_ROWS):
            background()
            text(40, height - 48, f"{PATTERN_ASSET_LABELS[kind].upper()}  /  PATTERN INDEX", 11, green, True)
            text(40, height - 82, "Matches and pivot levels", 22, ink, True)
            columns = (40, 123, 270, 397, 514, 609, 713)
            headings = ("Ticker", "Setup", "State", "Price session", "Close", "Pivot", "Gap")
            for x, header in zip(columns, headings, strict=True):
                text(x, height - 119, header, 10, green, True)
            line(height - 127)
            for index, row in enumerate(rows[position:position + INDEX_ROWS]):
                values = (row["symbol"], labels[row["setup"]], row["state"], row["session"],
                          _price(row["close"]), _price(row["pivot"]), f'{float(row["gap_pct"]):+.2f}%')
                y = height - 147 - index * 20
                for x, value in zip(columns, values, strict=True):
                    text(x, y, value, 10)
            text(40, 35, "Use the PDF bookmarks to open the annotated charts.", 9, muted)
            chart.showPage()
    chart.save()


def _pattern_chart(row, bars, item, config):
    setup = row["setup"]
    has_handle = row["has_handle"] == "True"
    pivot = float(row["pivot"])
    floor = float(row["floor"])
    show_from = max(bars.index.searchsorted(pd.Timestamp(row["start_date"])) - 24, 0)
    dates = bars.index[show_from:]
    markers = []

    def marker(date, price, text, style="reference"):
        markers.append({"date": date, "y": float(price), "kind": style, "text": text, "price_label": _price(price)})

    current = bool(row.get("setup_date"))
    support_label = "Handle low" if has_handle else "Cup low"
    if current:
        peaks = json.loads(row["peak_dates"])
        troughs = json.loads(row["trough_dates"])
        depths = json.loads(row["depths_pct"])
        if row["kind"] == "vcp":
            for n, (peak, trough, depth) in enumerate(zip(peaks, troughs, depths, strict=True), 1):
                label = f"Peak {n} / pivot" if peak == row["pivot_date"] else f"Peak {n}"
                marker(peak, bars.at[peak, "High"], label)
                marker(trough, bars.at[trough, "Low"], f"Trough {n} ({depth:.2f}%)")
            detail = "Depths " + " > ".join(f"{depth:.2f}%" for depth in depths)
            support_label = "Final trough"
        else:
            marker(peaks[0], bars.at[peaks[0], "High"], "Left rim")
            marker(troughs[0], bars.at[troughs[0], "Low"], "Cup low")
            marker(row["pivot_date"], pivot, "Right rim / handle pivot")
            marker(row["floor_date"], floor, "Handle low")
            detail = f"Cup depth {depths[0]:.2f}% | Handle depth {100 * (1 - floor / pivot):.2f}%"
    else:
        if setup == "classic":
            marker(row["start_date"], bars.at[row["start_date"], "High"], "Left rim")
            marker(row["cup_floor_date"], row["cup_floor"], "Cup low (including wick)")
            detail = (f'Cup depth {float(row["cup_depth_pct"]):.1f}% | '
                      f'{float(row["bottom_closes"]):g} closes near the floor')
            marker(row["pivot_date"], pivot, "Right rim / handle pivot")
            if row["heavy_bottom_candle"] == "True":
                detail += " | Heavy-volume red candle at the floor"
        else:
            cups = json.loads(row["cup_sequence"])
            marker(row["start_date"], bars.at[row["start_date"], "High"], "First left rim")
            for index, cup in enumerate(cups, 1):
                left, bottom, right = cup["left"], cup["bottom"], cup["right"]
                if index > 1 and left != cups[index - 2]["right"]:
                    suffix = " / pivot" if left == row["pivot_date"] else ""
                    marker(left, bars.at[left, "High"], f"Cup {index} left rim{suffix}")
                flag = " | Heavy red candle" if cup["heavy_bottom_candle"] else ""
                marker(bottom, bars.at[bottom, "Low"], f'Cup {index} low ({cup["depth_pct"]:.2f}%){flag}')
                label = f"Cup {index} right rim"
                if right == row["pivot_date"]:
                    label += " / pivot"
                marker(right, bars.at[right, "High"], label)
            detail = (f'{len(cups)} cups | Depths ' + " > ".join(f'{cup["depth_pct"]:.2f}%' for cup in cups)
                      if len(cups) <= 5 else f"{len(cups)} cups with decreasing depth")
        if has_handle:
            marker(row["floor_date"], floor, "Handle low")
    if row["breakout_date"]:
        marker(row["breakout_date"], bars.at[row["breakout_date"], "Close"],
               f'Breakout ({float(row["breakout_volume"]):.2f}x volume)', "signal")
    if row.get("retest_date"):
        marker(row["retest_date"], bars.at[row["retest_date"], "Low"], "Pivot retest", "endpoint")

    overlays = ("SMA_20", "SMA_50")
    bars = bars.assign(SMA_20=moving_average(bars["Close"], 20), SMA_50=moving_average(bars["Close"], 50))
    detail += f' | Closing gap {float(row["gap_pct"]):+.2f}%'
    lag = int(row["lag_sessions"])
    freshness = "latest session" if lag == 0 else f"lagged {lag} session{'s' if lag != 1 else ''}"
    recent_volume = bars["Volume"].tail(20)
    traded = int(recent_volume.gt(0).sum())
    note = item.name or row["symbol"]
    if current:
        quiet_window = "Handle" if has_handle else "Final contraction"
        note += f' | {quiet_window} median volume {float(row["quiet_ratio"]):.2f}x the prior 50-session median'
        if row.get("vcp_close_range_5_pct"):
            note += f' | Setup 5-close range {float(row["vcp_close_range_5_pct"]):.2f}%'
        if row.get("handle_retracement_pct"):
            confirmation = "confirmed swing" if row["handle_low_confirmed"] == "True" else "forming low"
            note += (f' | Retraced {float(row["handle_retracement_pct"]):.1f}% of cup'
                     f' | Low age {float(row["handle_low_age_sessions"]):.0f} sessions ({confirmation})')
    elif has_handle:
        note += f' | Handle volume {float(row["quiet_ratio"]):.2f}x the preceding average'
    else:
        note += " | Pivot at the final cup's left rim"
    if traded < 10:
        note += f" | Positive volume on {traded}/20 recent bars"
    shape = PATTERN_LABELS[setup] if current else LEGACY_CUP_LABELS[setup]
    if setup == "multiple":
        shape += " with handle" if has_handle else " without handle"
    request = {
        "symbol": row["symbol"], "label": shape + " | " + row["state"],
        "id": f"{row['session']} ({freshness})", "timezone": item.timezone,
        "basis": "split-adjusted" if config.price_basis == "provider_close" else config.price_basis,
        "unit": item.currency, "display_start": str(dates[0].date()),
        "display_end": row["session"], "measurement_label": detail, "panels": ["Volume"],
        "thresholds": [], "overlays": overlays, "markers": markers,
        "price_levels": [
            {"price": pivot, "side": "resistance", "label": f"Pivot {_price(pivot)}"},
            {"price": floor, "side": "support", "label": f"{support_label} {_price(floor)}"},
        ],
        "note": note,
    }
    return plot_research_period(bars, request, dates=dates, config=config)


def chart_saved_pattern_screen(run_dir, destination, config):
    from pypdf import PdfReader, PdfWriter

    run_dir = Path(run_dir)
    destination = project_output(destination)
    if destination.suffix.lower() != ".pdf":
        raise ValueError("The pattern chart output must be a PDF")
    if destination.exists():
        raise FileExistsError(f"Pattern report already exists: {destination}")
    manifest = json.loads((run_dir / "run.json").read_text())
    matches = _verified_rows(run_dir, manifest, "matches.csv")
    version = manifest.get("pattern_version")
    if version not in (None, PATTERN_VERSION):
        raise ValueError(f"Unsupported pattern report version: {version}")
    current = version == PATTERN_VERSION
    labels = PATTERN_LABELS if current else LEGACY_CUP_LABELS
    stages = STAGE_ORDER if current else {"retest", "breakout", "forming"}
    if current:
        keys = {(row["symbol"], row["kind"], row["setup_date"], row["peak_dates"], row["trough_dates"])
                for row in matches}
    else:
        if any(row["kind"] != "cup_handle" for row in matches):
            raise ValueError("Use the archived PDF for this earlier pattern run.")
        keys = {row["symbol"] for row in matches}
    if (len(matches) != manifest["returned"] or len(keys) != len(matches)
            or any(not SYMBOL.fullmatch(row["symbol"]) for row in matches)):
        raise ValueError("Pattern matches do not agree with the saved screen")
    groups = {kind: [] for kind in manifest["screen"]["asset_types"]}
    for row in matches:
        asset = row.get("asset_type") or "stock"
        if asset not in groups:
            raise ValueError(f"Invalid asset type for {row['symbol']}: {asset}")
        if current:
            row["setup"] = row["kind"]
            row["has_handle"] = str(row["kind"] == "cup_handle")
            row["state"] = "Setup"
            if row["stage"] == "breakout":
                row["state"] = "Volume-confirmed" if row["volume_confirmed"] == "True" else "Price breakout"
        else:
            row.setdefault("setup", "classic")
            row.setdefault("has_handle", "True")
            row["state"] = row["stage"].title()
        if row["setup"] not in labels or row["stage"] not in stages:
            raise ValueError(f"Invalid setup for {row['symbol']}")
        groups[asset].append(row)
    counts = Counter(row["setup"] for row in matches)
    config = replace(config, as_of=manifest["as_of"], price_basis=manifest["price_basis"],
                     close_delay_minutes=manifest["close_delay_minutes"], cache_format=manifest["cache_format"],
                     show_bollinger=False, data_mode="cache_only")
    store = CacheStore(config)
    clock = MarketClock(utc_timestamp(config.as_of), "2000-01-01", config.close_delay_minutes)
    work = workflow_job("work", run_workflow(run_dir, "screens"), run_dir.resolve().name)
    work.mkdir(parents=True, exist_ok=True)
    plt = plotting()
    from matplotlib.backends.backend_pdf import PdfPages

    with TemporaryDirectory(dir=work, prefix="base-patterns-") as temporary:
        folder = Path(temporary)
        intro = folder / "intro.pdf"
        _overview(intro, manifest, groups, labels)
        writer = PdfWriter()
        writer.append(intro)
        title = "VCP and cup-with-handle screen" if current else "cup-and-handle screen"
        writer.add_metadata({"/Title": f'{manifest["market"]} {title} | {manifest["expected_date"]}'})
        writer.add_outline_item("Scan overview", 0)
        if matches:
            writer.add_outline_item("Match index", 1)
        for asset, rows in groups.items():
            if not rows:
                continue
            group = [row for setup in labels for row in rows if row["setup"] == setup]
            chart_file = folder / f"{asset}.pdf"
            with PdfPages(chart_file) as pdf:
                for row in group:
                    if not all(
                        math.isfinite(float(row[key])) and float(row[key]) > 0 for key in ("pivot", "floor")
                    ):
                        raise ValueError(f"Invalid pattern data for {row['symbol']}")
                    item = frozen_instrument(row, store, market=manifest["market"], asset_type=asset,
                                             allow_unknown_currency=True)
                    bars = daily_prices(store, clock, item, pd.Timestamp(row["session"]),
                                                contiguous=False, digest=row["source_sha256"]).bars
                    if (bars.empty or str(bars.index[-1].date()) != row["session"]
                            or not math.isclose(float(bars.Close.iloc[-1]), float(row["close"]), rel_tol=1e-9)):
                        raise ValueError(f"Saved close or session differs for {row['symbol']}")
                    figure = _pattern_chart(row, bars, item, config)
                    try:
                        pdf.savefig(figure)
                    finally:
                        plt.close(figure)
            offset = len(writer.pages)
            writer.append(chart_file)
            bookmark = writer.add_outline_item(PATTERN_ASSET_LABELS[asset], offset)
            patterns = {}
            for index, row in enumerate(group):
                setup = row["setup"]
                if setup not in patterns:
                    patterns[setup] = writer.add_outline_item(labels[setup], offset + index, parent=bookmark)
                writer.add_outline_item(f'{row["symbol"]} | {row["state"]} | {row["pivot_date"]}', offset + index,
                                        parent=patterns[setup])
        assembled = folder / "combined.pdf"
        with assembled.open("wb") as output:
            writer.write(output)
        page_count = len(PdfReader(assembled).pages)
        if page_count != 1 + sum(math.ceil(len(rows) / INDEX_ROWS) for rows in groups.values()) + len(matches):
            raise ValueError("The assembled chart book has missing pages")
        destination.parent.mkdir(parents=True, exist_ok=True)
        copy_artifact(assembled, destination)
    return {"pdf": str(destination), "tickers": len({row["symbol"] for row in matches}),
            "patterns": dict(counts), "pages": page_count}
