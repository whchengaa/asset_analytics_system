"""Build the sector-ranked US Stage 1-to-2 landscape chart book."""

from dataclasses import replace
from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from matplotlib import get_data_path, use as use_matplotlib_backend
from matplotlib.backends.backend_pdf import PdfPages
import pandas as pd
from pypdf import PdfReader, PdfWriter
from pypdf.annotations import Link
from reportlab.lib.colors import HexColor
from reportlab.pdfbase.pdfmetrics import registerFont
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from ..cache import CacheStore
from ..charts import BACKGROUND, MA_COLOURS, chart_page_plan, format_price, pack_chart_pages, plot_stock, plotting
from ..engine import MarketReport
from ..paths import run_workflow, workflow_job
from ..stage2 import Stage2Settings
from ..screen_history import frozen_us_history, saved_matches, sector_order
from ..stage2_screen import history_window
from ..storage import copy_artifact

SIZE = (16.54 * 72, 11.69 * 72)
GOLD, INK, MUTED, LINE = "#f5db94", "#f4f5f7", "#a9b1bc", "#2d353f"
LEFT, RIGHT = 65, SIZE[0] - 65


def _background(doc):
    doc.setFillColor(HexColor(BACKGROUND))
    doc.rect(0, 0, *SIZE, fill=1, stroke=0)


def _text(doc, x, y, value, size, color=INK, *, bold=False, center=False):
    doc.setFont("Stage2Bold" if bold else "Stage2Sans", size)
    doc.setFillColor(HexColor(color))
    (doc.drawCentredString if center else doc.drawString)(x, y, value)


def _line(doc, y):
    doc.setStrokeColor(HexColor(LINE))
    doc.line(LEFT, y, RIGHT, y)


def _front_matter(path, summary, sectors, pages, qualified):
    font = Path(get_data_path()) / "fonts/ttf"
    registerFont(TTFont("Stage2Sans", font / "DejaVuSans.ttf"))
    registerFont(TTFont("Stage2Bold", font / "DejaVuSans-Bold.ttf"))
    doc = Canvas(str(path), pagesize=SIZE)
    title = "U.S. stocks entering Stage 2"
    doc.setTitle(title)
    _background(doc)
    day = date.fromisoformat(summary["expected_date"])
    y = SIZE[1] - 74
    _text(doc, LEFT, y, "U.S. EQUITIES  /  MINERVINI SCREEN", 13, GOLD, bold=True)
    _text(doc, LEFT, y - 70, title, 49, bold=True)
    _text(doc, LEFT, y - 112, f"{day:%B} {day.day}, {day.year} close   |   U.S. exchange date", 19, MUTED)
    count = sum(n for _, n in sectors)
    _text(doc, LEFT, y - 174, f"{count:,} profile matches in {len(sectors)} sectors", 28, GOLD, bold=True)
    unresolved = summary["outcomes"].get("unresolved", 0)
    screened = summary["universe"]
    _text(doc, LEFT, y - 206, f"{screened - unresolved:,} evaluated of {screened:,} listings"
          f"   |   {unresolved:,} unresolved   |   {summary['rs_basis']}", 16, MUTED)
    y -= 232
    _line(doc, y)
    y -= 32
    for x, label in ((LEFT, "Rank"), (LEFT + 55, "Sector"), (RIGHT - 95, "Stocks"), (RIGHT - 34, "Page")):
        _text(doc, x, y, label, 12, GOLD, bold=True)
    for rank, (sector, n) in enumerate(sectors, 1):
        y -= 21
        _text(doc, LEFT, y, str(rank), 12, MUTED)
        _text(doc, LEFT + 55, y, sector, 13)
        _text(doc, RIGHT - 87, y, str(n), 12, MUTED)
        _text(doc, RIGHT - 31, y, str(pages[sector]), 12, MUTED)
    if y < 216:
        raise ValueError("The sector table exceeds the cover's available height")
    _line(doc, 178)
    if summary["rs_file"] is None:
        rs_note = "Relative strength uses a cross-sectional price-return percentile as a proxy for IBD's proprietary rating."
    else:
        rs_note = "The relative-strength gate uses the supplied session-dated IBD ratings."
    overlay_matches = int(qualified.get("price_source", pd.Series(dtype=str)).eq("Yahoo + TradingView").sum())
    for index, note in enumerate((
        "The screen requires the Trend Template, a recent Stage 1 base and price/volume evidence of the advance.",
        "The gold diamond marks the first qualifying rebound close for the selected pullback. Charts show six months of daily bars.",
        rs_note,
        f"Yahoo Finance supplies historical prices. {overlay_matches:,} matching charts use verified TradingView bars for cutoff gaps.",
        "Scope includes U.S. exchange-listed shares, ADRs and REITs. Sectors are ranked by match count, then by name for ties.",
        "Stocks within each sector are ordered by available USD market capitalization. See the methodology for coverage and thresholds.",
    )):
        _text(doc, LEFT, 151 - index * 20, note, 11, MUTED)
    doc.showPage()
    for rank, (sector, n) in enumerate(sectors, 1):
        _background(doc)
        center, midpoint = SIZE[0] / 2, SIZE[1] / 2
        _text(doc, center, midpoint + 47, f"SECTOR {rank:02d}", 13, GOLD, bold=True, center=True)
        _text(doc, center, midpoint - 10, sector, 32, bold=True, center=True)
        _text(doc, center, midpoint - 48, f"{n:,} {'qualifying stock' if n == 1 else 'qualifying stocks'}",
              14, MUTED, center=True)
        doc.showPage()
    _methodology(doc, summary)
    doc.save()


def _methodology(doc, summary):
    _background(doc)
    s = Stage2Settings.from_config(summary["settings"])
    y = SIZE[1] - 74
    _text(doc, LEFT, y, "U.S. EQUITIES  /  MINERVINI SCREEN", 13, GOLD, bold=True)
    _text(doc, LEFT, y - 67, "Methodology and coverage", 40, bold=True)
    y -= 105
    _line(doc, y)
    reasons = summary["reasons"]
    excluded = (summary["listing_snapshot"] or {}).get("excluded_directory_records", {})
    exclusions = ", ".join(f"{n:,} {kind}" for kind, n in sorted(excluded.items()))
    groups = [
        ("Trend Template", [
            f"Close > 50-day SMA > 150-day SMA > 200-day SMA. Five-session samples of the 200-day SMA must rise over {s.sma_rise_sessions} sessions.",
            f"Close is at least {s.min_above_52w_low:.0%} above the 252-session intraday low and at most {s.max_below_52w_high:.0%} below the intraday high. RS must be {s.min_rs} or higher.",
            f"A rising 200-day SMA over {s.preferred_sma_rise_sessions} sessions and RS in the 80s or 90s are preferences.",
            f"The price-return proxy weights the trailing 63-, 126-, 189- and 252-session returns 40/20/20/20 across {summary['ranked_universe']:,} covered listings."
            if summary["rs_file"] is None else "The screen uses the supplied IBD ratings on the stated session.",
        ]),
        ("Stage 1 base and transition", [
            f"Use {s.base_weeks} complete weeks. Weekly closes straddle the 200-day SMA, with median distance at most {s.max_median_base_ma_distance:.0%} and SMA change at most {s.max_base_ma_change:.0%}.",
            f"The base range is at most {s.max_base_range:.0%}. Base volume per session is below {s.max_base_to_prior_volume:.2f}x the prior {s.prior_decline_weeks}-week mean. The prior period declines at least {s.min_prior_decline:.0%}.",
            f"The base ended {s.min_advance_weeks}-{s.max_advance_weeks} completed weeks before the screen. Within its first {s.min_advance_weeks} weeks, the advance closed above both long SMAs as the 200-day SMA rose.",
            "The latest two confirmed daily swing highs and two swing lows must both rise. Each pivot uses two completed sessions on either side.",
        ]),
        ("Accumulation and supported rebound", [
            f"Up weeks with above-average volume outnumber down weeks. One up week gains at least {s.big_up_week_return:.0%} on {s.big_up_week_volume_ratio:.2f}x average volume.",
            f"Weekly volume compares shares per session with the prior {s.volume_average_weeks} complete weeks. This accounts for shortened holiday weeks.",
            f"At least one pullback of {s.min_pullback:.0%} or more occurs on daily volume below the prior 50-session average. Within {s.max_recovery_sessions} sessions, price closes within",
            f"{s.max_recovery_distance:.0%} of the preceding swing high or above it, on higher average daily volume than during the pullback.",
        ]),
        ("Coverage and sources", [
            f"Unresolved coverage includes {reasons.get('insufficient_consecutive_history', 0):,} listings with too little consecutive history and {reasons.get('no_positive_cutoff_volume', 0):,} with zero or missing cutoff volume.",
            f"{reasons.get('incomplete_transition_history', 0):,} lack earlier transition history. {reasons.get('missing_cutoff_bar', 0) + reasons.get('missing_prices', 0):,} lack a cutoff bar or price series. See the run CSV for all dispositions.",
            "Cutoff bars are from Yahoo Finance and verified TradingView supplements. Nasdaq Trader supplied the U.S. listing directory.",
            "Sector labels use the project's cached issuer classifications, with TradingView as a fallback.",
            *([f"Out-of-scope or unmapped directory records include {exclusions}."] if exclusions else []),
        ]),
    ]
    for heading, lines in groups:
        y -= 33
        _text(doc, LEFT, y, heading, 16, GOLD, bold=True)
        for statement in lines:
            y -= 19
            _text(doc, LEFT, y, statement, 12, MUTED)
    for x, label, url in (
        (LEFT, "Minervini, Chapter 5", "https://books.google.com/books?id=i5ZdR7mekpEC"),
        (LEFT + 175, "Nasdaq Trader directories", "https://www.nasdaqtrader.com/Trader.aspx?id=symboldirdefs"),
        (LEFT + 385, "TradingView market data", "https://www.tradingview.com/markets/stocks-usa/market-movers-all-stocks/"),
    ):
        _text(doc, x, y - 35, label, 11, GOLD)
        doc.linkURL(url, (x, y - 39, x + 151, y - 22), relative=0)
    doc.showPage()


def _chart_inputs(config, summary, rows):
    settings = Stage2Settings.from_config(summary["settings"])
    clock = history_window(config, settings)
    expected = pd.Timestamp(summary["expected_date"])
    sessions = clock.sessions("US", clock.start, expected)
    store = CacheStore(config)
    items, frames = [], {}
    for row in rows:
        symbol = row["symbol"]
        item, raw = frozen_us_history(row, store, sessions)
        if pd.Timestamp(row["recovery_date"]) not in raw.index:
            raise ValueError(f"Recovery evidence is missing for {symbol}")
        items.append(replace(item, category=row["sector"], name=row["name"]))
        frames[symbol] = raw
    return items, frames


def _cap(value):
    if pd.isna(value):
        return "unavailable"
    for scale, suffix in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
        if value >= scale:
            return f"${value / scale:.2f}{suffix}"
    return f"${value:.2f}"


def _chart(report, row, out, rs_label):
    symbol = row["symbol"]
    fig = plot_stock(report, symbol, "daily")
    heading, subtitle = fig.texts[:2]
    heading.set_text(f"{symbol}  |  {row['name']}  |  MCap {_cap(row['market_cap'])}")
    heading.set_parse_math(False)
    width = heading.get_window_extent(renderer=fig.canvas.get_renderer()).width
    available = fig.bbox.width * (0.97 - heading.get_position()[0])
    if width > available:
        heading.set_fontsize(heading.get_fontsize() * available / width)
    base, recovery = (pd.Timestamp(row[key]) for key in ("base_end", "recovery_date"))
    subtitle.set_text(f"Close {format_price(row['close'])} USD   |   {rs_label} {row['rs_rating']:.0f}"
                      f"   |   Base ended {base:%b %d}   |   Rebound {recovery:%b %d}")
    subtitle.set_color(MA_COLOURS[50])
    frame = report.bars(symbol, "daily")
    shown = frame.loc[frame.index >= report.config.chart_start(report.now)]
    x = shown.index.get_loc(recovery)
    axis = fig.axes[0]
    axis.axvline(x, color=GOLD, ls=":", lw=0.9, alpha=0.65, zorder=8)
    axis.scatter([x], [shown.at[recovery, "Close"]], marker="D", c=[GOLD], edgecolors=BACKGROUND,
                 linewidths=0.7, s=47, zorder=21)
    with PdfPages(out) as pdf:
        pdf.savefig(fig)
    plotting().close(fig)


def chart_stage2_screen(folder, destination, config):
    use_matplotlib_backend("Agg")
    summary = json.loads((folder / "run.json").read_bytes())
    matches = saved_matches(folder, summary)
    sectors = sector_order(matches)
    if (matches["symbol"].duplicated().any() or sectors != list(summary["sectors"].items())
            or len(matches) != summary["outcomes"].get("passed", 0)):
        raise ValueError("Saved match data does not agree with the sector summary")
    config = replace(config, as_of=summary["as_of"], price_basis=summary["price_basis"],
                     cache_format=summary["cache_format"], display_months=6)
    rows = matches.to_dict(orient="records")
    items, frames = _chart_inputs(config, summary, rows)
    charts = [(item, "daily") for item in items]
    plan = chart_page_plan(charts, 4, 2)
    pages = {entry["category"]: entry["page"] for entry in plan if not entry["charts"]}
    if list(pages) != [sector for sector, _ in sectors]:
        raise ValueError("Unexpected sector ordering in chart layout")
    work = workflow_job("work", run_workflow(folder, "screens"), folder.resolve().name)
    work.mkdir(parents=True, exist_ok=True)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=work, prefix="stage2-") as temporary:
        root = Path(temporary)
        front = root / "front.pdf"
        _front_matter(front, summary, sectors, pages, matches)
        extra = PdfReader(front)
        writer = PdfWriter()
        writer.add_page(extra.pages[0])
        writer.add_outline_item("Screen overview", 0)
        if items:
            report = MarketReport(config, items, progress=None)
            report.frames = frames
            report.records = {symbol: {"Status": "fresh"} for symbol in frames}
            individual = []
            rs_label = "RS proxy" if summary["rs_file"] is None else "IBD RS"
            for index, row in enumerate(rows, 1):
                output = root / f"chart-{index:04}.pdf"
                _chart(report, row, output, rs_label)
                individual.append(output)
                if index % 20 == 0:
                    print(f"Rendered {index}/{len(rows)} charts", flush=True)
            packed = root / "packed.pdf"
            pack_chart_pages(front, packed, 1, charts, 4, plan, individual=individual)
            sheets = PdfReader(packed)
            bookmarks = {}
            divider = 0
            for entry in plan:
                index, sector = entry["page"] - 1, entry["category"]
                if not entry["charts"]:
                    divider += 1
                    writer.add_page(extra.pages[divider])
                    bookmarks[sector] = writer.add_outline_item(sector, index)
                else:
                    writer.add_page(sheets.pages[index])
                    for item, _ in entry["charts"]:
                        writer.add_outline_item(item.symbol, index, parent=bookmarks[sector])
        writer.add_page(extra.pages[-1])
        writer.add_outline_item("Methodology and coverage", len(writer.pages) - 1)
        for rank, (sector, _) in enumerate(sectors, 1):
            row_y = SIZE[1] - 338 - rank * 21
            writer.add_annotation(0, Link(rect=(LEFT, row_y - 5, RIGHT, row_y + 13),
                                          target_page_index=pages[sector] - 1, border=[0, 0, 0]))
        writer.add_metadata({"/Title": f"U.S. stocks entering Stage 2 | {summary['expected_date']}",
                             "/Subject": "Minervini screen sectors ranked by qualifying stock count"})
        writer.compress_identical_objects()
        finished = root / "finished.pdf"
        writer.write(finished)
        checked = PdfReader(finished)
        if len(checked.pages) != len(plan) + 2:
            raise ValueError("Unexpected page count in the assembled PDF")
        for entry in plan:
            content = checked.pages[entry["page"] - 1].extract_text()
            if entry["charts"] and content.count("Rebound ") != len(entry["charts"]):
                raise ValueError(f"Missing chart on page {entry['page']}")
            if not entry["charts"] and entry["category"] not in content:
                raise ValueError(f"Missing sector title on page {entry['page']}")
        copy_artifact(finished, destination)
    return {"report": str(destination), "matches": len(matches), "sectors": dict(sectors), "pages": len(plan) + 2}
