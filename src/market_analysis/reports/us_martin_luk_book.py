"""Publish a landscape sector chart book from a saved Martin Luk profile run."""

from argparse import ArgumentParser
from collections import Counter
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import wrap
from urllib.parse import urlsplit

from matplotlib import get_data_path, use
from matplotlib.backends.backend_pdf import PdfPages
import pandas as pd
from pypdf import PdfReader, PdfWriter
from pypdf.annotations import Link
from reportlab.pdfbase.pdfmetrics import registerFont, stringWidth
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from ..cache import CacheStore
from ..calendars import MarketClock
from ..charts import (
    BACKGROUND, chart_page_plan, format_price, pack_chart_pages, packed_chart_placement, plot_stock, plotting,
)
from ..config import ReportConfig
from ..engine import MarketReport
from ..martin_luk_screen import EMA_WINDOWS, emas
from ..paths import project_output, run_workflow, workflow_job
from ..screen_history import frozen_us_history, saved_matches, sector_order
from ..storage import copy_artifact
from .us_stage2_book import GOLD, INK, LEFT, MUTED, RIGHT, SIZE, _background, _cap, _line, _text

TITLE = "Martin Luk U.S. stock screen"
KICKER = "U.S. EQUITIES  /  MARTIN LUK SCREENER"
SECTOR_HEADER_Y = SIZE[1] - 338
ROW_HEIGHT = 21
PATTERNS = {
    "Long pullbacks": ("Long pullback",),
    "Breakouts": ("Long breakout", "Long breakout watch"),
    "Short-bounce": ("Short bounce watch",),
}
SOURCES = (
    ("2024 trade review", "https://tradingresourcehub.substack.com/p/martin-luk-283-usic-2024-key-lessons"),
    ("Pullback examples", "https://x.com/martinlukkt/status/1924750790578647128"),
    ("TraderLion interview", "https://www.youtube.com/watch?v=VKNEJA5r8zw&t=6778s"),
    ("Nasdaq listing directory", "https://www.nasdaqtrader.com/Trader.aspx?id=symboldirdefs"),
    ("TradingView market data", "https://www.tradingview.com/markets/stocks-usa/market-movers-all-stocks/"),
)


def _cover(doc, summary, sectors, pages):
    _background(doc)
    y = SIZE[1] - 74
    day = pd.Timestamp(summary["session"])
    counts = summary["outcomes"]
    unresolved = counts.get("unresolved", 0)
    universe = summary["universe"]
    _text(doc, LEFT, y, KICKER, 13, GOLD, bold=True)
    _text(doc, LEFT, y - 70, TITLE, 49, bold=True)
    _text(doc, LEFT, y - 112, f"{day:%B} {day.day}, {day.year} close   |   U.S. exchange date", 19, MUTED)
    _text(doc, LEFT, y - 174, f"{counts.get('passed', 0):,} qualifying stocks in {len(sectors)} sectors", 28, GOLD, bold=True)
    _text(doc, LEFT, y - 206, f"{universe-unresolved:,} listings evaluated of {universe:,} in scope"
          f"   |   {unresolved:,} unresolved", 16, MUTED)
    _line(doc, y - 232)
    for x, label in ((LEFT, "Rank"), (LEFT + 55, "Sector"), (RIGHT - 95, "Stocks"), (RIGHT - 34, "Page")):
        _text(doc, x, SECTOR_HEADER_Y, label, 12, GOLD, bold=True)
    for rank, (sector, count) in enumerate(sectors, 1):
        y = SECTOR_HEADER_Y - rank * ROW_HEIGHT
        _text(doc, LEFT, y, str(rank), 12, MUTED)
        _text(doc, LEFT + 55, y, sector, 13)
        _text(doc, RIGHT - 87, y, str(count), 12, MUTED)
        _text(doc, RIGHT - 31, y, str(pages[sector]), 12, MUTED)
    _line(doc, 179)
    setup_counts = summary["setups"]
    long_breakout = setup_counts.get("Long breakout", 0)
    watch_breakout = setup_counts.get("Long breakout watch", 0)
    notes = (
        f"{setup_counts.get('Long pullback', 0)} long pullbacks   |   {long_breakout} above-pivot closes"
        f"   |   {watch_breakout} approaching a breakout   |   {setup_counts.get('Short bounce watch', 0)} short bounce watches",
        "Sectors are ranked by qualifying-stock count, with alphabetical ties. Stocks within a sector are ordered by USD market cap.",
        "The gold line marks the setup level. The diamond marks the qualifying session's close. Charts show up to six months of daily bars.",
        "This is a daily watchlist. Intraday triggers, stop placement and broader theme leadership require review.",
        "Yahoo Finance supplies price histories. TradingView supplies cutoff bars where contiguous same-venue overlap verifies the match.",
        "Includes exchange-listed shares, ADRs and REITs in the project universe. Profile rules and coverage are at the back.",
    )
    for index, note in enumerate(notes):
        _text(doc, LEFT, 153 - index * 20, note, 11, MUTED)
    doc.showPage()


def _pattern_cover(doc, summary, groups, pages):
    _background(doc)
    y = SIZE[1] - 74
    day = pd.Timestamp(summary["session"])
    counts = summary["outcomes"]
    qualified, unresolved = counts.get("passed", 0), counts.get("unresolved", 0)
    _text(doc, LEFT, y, KICKER, 13, GOLD, bold=True)
    _text(doc, LEFT, y - 70, TITLE, 49, bold=True)
    _text(doc, LEFT, y - 112, f"{day:%B} {day.day}, {day.year} close   |   U.S. exchange date", 19, MUTED)
    _text(doc, LEFT, y - 174, f"{qualified:,} qualifying stocks across {len(groups)} patterns", 28, GOLD, bold=True)
    universe = summary["universe"]
    _text(doc, LEFT, y - 206, f"{universe-unresolved:,} listings evaluated of {universe:,} in scope"
          f"   |   {unresolved:,} unresolved", 16, MUTED)
    _line(doc, y - 232)
    for x, label in ((LEFT, "Pattern"), (RIGHT - 105, "Stocks"), (RIGHT - 34, "Page")):
        _text(doc, x, SECTOR_HEADER_Y, label, 12, GOLD, bold=True)
    for rank, (pattern, group) in enumerate(groups.items(), 1):
        y = SECTOR_HEADER_Y - rank * ROW_HEIGHT
        count = sum(size for _, size in group)
        _text(doc, LEFT, y, pattern, 14)
        _text(doc, RIGHT - 97, y, str(count), 13, MUTED)
        _text(doc, RIGHT - 31, y, str(pages[pattern]), 13, MUTED)
    _line(doc, 179)
    notes = [
        "Each pattern opens with its screening rules and a sector index.",
        "Sectors are ranked by matches within each pattern. Stocks within a sector are ordered by descending USD market cap.",
        "The gold line marks the setup level. The diamond marks the qualifying close. Charts show up to six months of daily bars.",
        "Nasdaq Trader supplies the listing universe. Prices use Yahoo Finance with verified same-venue TradingView supplements.",
    ]
    archive = summary.get("archive_notes")
    if archive:
        notes.extend((
            f"SQLite archive notes appear beside {archive['companies']} charts. Source dates and links accompany each note.",
            "Earnings schedules, financial guidance and operating results are excluded. Individually stated corporate actions are retained.",
        ))
    for index, note in enumerate(notes):
        _text(doc, LEFT, 153 - index * 20, note, 11, MUTED)
    doc.showPage()


def _pattern_rules(pattern, profile):
    c, p, b, s = (profile[k] for k in ("common", "long_pullback", "long_breakout", "short_bounce"))
    benchmark_days = c["trend_sessions"]
    threshold = c["min_directional_return"]
    universe = (f"At least {c['min_sessions']} consecutive daily sessions, a close of "
                f"${c['min_price']:g} or higher and median daily dollar volume of at least "
                f"${c['min_median_dollar_volume']/1e6:g}M. Average daily range (ADR) must reach {c['min_adr']:.0%}. "
                f"Both liquidity and ADR use the prior {c['adr_sessions']} sessions. ADR averages (high / low) minus 1.")
    rising = (f"Daily EMA 9 > 21 > 50. The 9 and 21 must have risen over five sessions. "
              f"The stock closes at or above the 21 EMA, gains at least {threshold:.0%} in {benchmark_days} sessions "
              "and outperforms SPY over the same period.")
    if pattern == "Long pullbacks":
        return (
            ("Eligible stocks", universe),
            ("Uptrend", rising),
            ("Pullback and support", (
                f"The low of the latest {p['low_sessions']} sessions must sit "
                f"{p['min_drawdown']:.1%} to {p['max_drawdown']:.0%} below an earlier high in the prior "
                f"{p['high_sessions']} sessions. That low must come within {c['touch_adr']:g} ADR of today’s "
                "9 or 21 EMA, the highest high from 6 to 25 sessions ago, or anchored VWAP. "
                "For VWAP, the screen uses the most recent five-bar swing low, "
                f"{p['avwap_min_age']} to {p['avwap_max_age']} sessions old and before the pullback low. "
                "It weights each bar’s typical price by volume."
            )),
            ("Close and chart level", (
                f"The stock closes at or above support and within {p['max_close_from_support_adr']:g} ADR of it. "
                "The chart marks the qualifying level nearest the pullback low. An intraday reversal can then give an entry trigger."
            )),
        )
    if pattern == "Breakouts":
        return (
            ("Eligible stocks", universe),
            ("Uptrend", rising),
            ("Tight base", (
                f"Use the prior {b['base_sessions']} sessions. The range from the lowest low to the highest high "
                f"must be no wider than {b['max_base_range']:.0%} or {b['max_base_range_adr']:g} ADR, whichever is smaller. "
                f"The five daily ranges before the cutoff must average at most {b['max_recent_adr_ratio']:g} ADR."
            )),
            ("Pivot and volume", (
                f"The highest base high is the pivot. Close must be within {b['max_distance_from_pivot_adr']:g} ADR of it. "
                f"A close above the pivot needs at least {b['min_breakout_volume_ratio']:g} times the median share volume "
                "of the prior 20 sessions. A close at or below the pivot is a breakout watch. "
                "If a stock meets both long rules, it appears under Long pullbacks."
            )),
        )
    return (
        ("Eligible stocks", universe),
        ("Downtrend", (
            f"Daily EMA 9 < 21 < 50. The 9 and 21 must have fallen over five sessions. "
            f"The stock closes below its 9 EMA, loses at least {threshold:.0%} in {benchmark_days} sessions and trails SPY. "
            f"Use at least {s['min_completed_weeks']} completed weeks. The latest weekly close must be below a falling weekly 9 EMA."
        )),
        ("First bounce into resistance", (
            f"Use the latest cross below the daily 9 EMA within {s['break_window']} sessions, at least two sessions "
            f"before the cutoff. Following the subsequent low, the first test of the 9 EMA must be in the last two sessions. "
            f"A test reaches the EMA or comes within {c['touch_adr']:g} ADR from below. The bounce from that low "
            f"must reach at least one ADR and the final close stays below the 9 EMA, within {s['max_close_from_resistance_adr']:g} ADR."
        )),
        ("Room to prior low", (
            f"The distance from the cutoff close back to the low must be at least {s['min_room_to_low_adr']:g} ADR. "
            "The chart marks the daily 9 EMA. An intraday rejection, stop placement and borrow availability require separate review."
        )),
    )


def _wrapped(doc, y, value, width):
    line = ""
    size = 13
    for word in value.split():
        candidate = f"{line} {word}".strip()
        if line and stringWidth(candidate, "Stage2Sans", size) > width:
            _text(doc, LEFT, y, line, size, MUTED)
            y -= 21
            line = word
        else:
            line = candidate
    _text(doc, LEFT, y, line, size, MUTED)
    return y - 21


def _pattern_title(doc, summary, pattern, sectors, sector_pages):
    _background(doc)
    y = SIZE[1] - 74
    count = sum(size for _, size in sectors)
    span = "sector" if len(sectors) == 1 else "sectors"
    _text(doc, LEFT, y, KICKER, 13, GOLD, bold=True)
    _text(doc, LEFT, y - 70, pattern, 48, bold=True)
    _text(doc, LEFT, y - 108, f"{count} qualifying stocks in {len(sectors)} {span}", 22, GOLD, bold=True)
    _line(doc, y - 137)
    y -= 180
    sector_x = LEFT + 746
    _text(doc, sector_x, y, "SECTOR INDEX", 13, GOLD, bold=True)
    _text(doc, RIGHT - 74, y, "Stocks", 11, GOLD, bold=True)
    _text(doc, RIGHT - 28, y, "Page", 11, GOLD, bold=True)
    links = []
    for rank, (sector, size) in enumerate(sectors, 1):
        row = y - 27 * rank
        _text(doc, sector_x, row, f"{rank:02d}  {sector}", 12)
        _text(doc, RIGHT - 60, row, str(size), 12, MUTED)
        _text(doc, RIGHT - 25, row, str(sector_pages[sector]), 12, MUTED)
        links.append(((sector_x, row - 6, RIGHT, row + 14), sector_pages[sector]))
    if pattern == "Breakouts":
        counts = summary["setups"]
        _text(doc, sector_x, y - 27 * len(sectors) - 42,
              f"{counts.get('Long breakout', 0)} above pivot   |   {counts.get('Long breakout watch', 0)} watches",
              12, MUTED)
    for heading, value in _pattern_rules(pattern, summary["profile"]):
        _text(doc, LEFT, y, heading, 16, GOLD, bold=True)
        y = _wrapped(doc, y - 27, value, 704) - 19
    if y < 55:
        raise ValueError(f"Methodology extends beyond the page for {pattern}")
    doc.showPage()
    return links


def _divider(doc, rank, sector, count, pattern=None):
    _background(doc)
    x, y = SIZE[0] / 2, SIZE[1] / 2
    label = "qualifying stock" if count == 1 else "qualifying stocks"
    label_top = f"{pattern.upper()}  /  SECTOR {rank:02d}" if pattern else f"SECTOR {rank:02d}"
    _text(doc, x, y + 52, label_top, 13, GOLD, bold=True, center=True)
    _text(doc, x, y - 10, sector, 32, INK, bold=True, center=True)
    _text(doc, x, y - 48, f"{count} {label}", 14, MUTED, center=True)
    doc.showPage()


def _methodology(doc, summary):
    _background(doc)
    y = SIZE[1] - 74
    _text(doc, LEFT, y, KICKER, 13, GOLD, bold=True)
    _text(doc, LEFT, y - 66, "Screener profile and coverage", 40, bold=True)
    y -= 103
    _line(doc, y)
    profile = summary["profile"]
    c, p, b, s, e = (profile[k] for k in ("common", "long_pullback", "long_breakout", "short_bounce", "execution"))
    coverage, market = summary["reasons"], summary["benchmark"]
    sections = (
        ("Stock selection and market context", (
            f"Close at least ${c['min_price']:g} and median daily dollar volume at least ${c['min_median_dollar_volume']/1e6:g}M"
            f" over the prior {c['adr_sessions']} sessions. Average daily range is the mean of High / Low minus one.",
            f"ADR must be at least {c['min_adr']:.0%}. Luk favored over 5% in his 2024 review. The liquidity and 4% floors are screening choices.",
            f"Longs require EMA 9 > 21 > 50, a rising 9 and 21 over five sessions, a close at or above the 21,"
            f" and a {c['trend_sessions']}-day gain of at least {c['min_directional_return']:.0%} that beats SPY.",
            f"SPY closed at {market['close']:.2f} versus its 21 EMA at {market['ema21']:.2f}. Its {c['trend_sessions']}-session "
            f"return was {market['return']:+.2%}. This comparison measures price strength against the broad market.",
        )),
        ("Long pullback and breakout", (
            f"Pullback depth {p['min_drawdown']:.1%} to {p['max_drawdown']:.0%} from a preceding {p['high_sessions']}-session high "
            f"to the low of the last {p['low_sessions']} sessions. The low must reach within {c['touch_adr']:g} ADR of support.",
            f"Support can be the current 9 or 21 EMA, a prior high, or daily VWAP anchored to a confirmed swing low. "
            f"Close must be above support by up to {p['max_close_from_support_adr']:g} ADR.",
            f"Breakout: the prior {b['base_sessions']}-session range is at most {b['max_base_range']:.0%} and {b['max_base_range_adr']:g} ADR. "
            f"The last five pre-cutoff ranges must average at most {b['max_recent_adr_ratio']:g} ADR.",
            f"Close must be within {b['max_distance_from_pivot_adr']:g} ADR of the base high. A close above it needs "
            f"{b['min_breakout_volume_ratio']:g}x median share volume. A name meeting both long rules counts once as a pullback.",
        )),
        ("Short bounce", (
            f"EMA 9 < 21 < 50 with falling 9 and 21, a falling weekly 9 EMA and a completed weekly close below it. "
            f"The {c['trend_sessions']}-session stock return must be at most -{c['min_directional_return']:.0%} and trail SPY.",
            f"Price recently broke below the daily 9 EMA. Its first test of that declining average after the subsequent low "
            f"must be fresh, with at least {s['min_room_to_low_adr']:g} ADR of room back to that low.",
        )),
        ("From a watchlist to an entry", (
            "Luk uses the opening reversal or the break of the prior one- or five-minute candle for execution. "
            "Daily bars cannot resolve the order of events inside a session.",
            f"The planning ceiling is the smaller of {e['max_stop']:.0%} of entry and "
            f"{e['max_stop_as_adr']:.0%} of ADR. Luk chooses the stop after seeing the actual trigger and nearby candle extreme.",
            "Luk often trims longs into strength and can trail the balance with the daily 9 EMA. "
            "He tends to cover shorts sooner as price moves into support.",
            "Catalyst gaps and parabolic reversals require event or intraday review. "
            "Borrow availability and execution costs are outside the screen.",
        )),
        ("Data coverage", (
            f"Each name requires {c['min_sessions']} consecutive sessions ending at the cutoff. Missing cutoff bars "
            f"({coverage.get('missing_cutoff_bar', 0):,}) and insufficient history ({coverage.get('insufficient_contiguous_history', 0):,}) are unresolved.",
            f"Other unresolved coverage includes unavailable or unverified histories and cutoff volume. "
            f"{summary['qualified_using_supplement']:,} qualifying stocks use verified TradingView bars for gaps.",
            "Sector labels use issuer classifications, with exchange REIT records and TradingView as fallbacks. "
            "Dollar-volume, trend and setup thresholds operationalize the examples.",
        )),
    )
    for headline, lines in sections:
        y -= 29
        _text(doc, LEFT, y, headline, 16, GOLD, bold=True)
        for line in lines:
            y -= 18
            _text(doc, LEFT, y, line, 11.4, MUTED)
    y -= 33
    for index, (label, url) in enumerate(SOURCES):
        x = LEFT + index * 178
        _text(doc, x, y, label, 11, GOLD)
        doc.linkURL(url, (x, y - 5, x + 172, y + 13), relative=0)
    doc.showPage()


def _pattern_plan(matches, items):
    by_symbol = {item.symbol: item for item in items}
    groups, plan = {}, []
    allowed = {setup for setups in PATTERNS.values() for setup in setups}
    if not set(matches["setup"]).issubset(allowed):
        raise ValueError("Unrecognized setup in the saved screen")
    for pattern, setups in PATTERNS.items():
        subset = matches.loc[matches["setup"].isin(setups)]
        sectors = sector_order(subset)
        groups[pattern] = sectors
        plan.append({"page": len(plan) + 2, "category": pattern, "charts": [], "pattern_title": True})
        ranks = {sector: rank for rank, (sector, _) in enumerate(sectors)}
        ordered = subset.assign(rank=subset["sector"].map(ranks)).sort_values(
            ["rank", "market_cap", "symbol"], ascending=[True, False, True], na_position="last"
        )
        charts = [(by_symbol[symbol], "daily") for symbol in ordered["symbol"]]
        for entry in chart_page_plan(charts, 4, len(plan) + 2):
            plan.append({**entry, "pattern": pattern})
    return groups, plan


def _front(path, summary, sectors, plan, patterns):
    fonts = Path(get_data_path()) / "fonts/ttf"
    registerFont(TTFont("Stage2Sans", fonts / "DejaVuSans.ttf"))
    registerFont(TTFont("Stage2Bold", fonts / "DejaVuSans-Bold.ttf"))
    doc = Canvas(str(path), pagesize=SIZE)
    links = {}
    titles = [entry for entry in plan if not entry["charts"]]
    count_by_sector = dict(sectors)
    if patterns is None:
        pages = {entry["category"]: entry["page"] for entry in titles}
        _cover(doc, summary, sectors, pages)
    else:
        pages = {entry["category"]: entry["page"] for entry in titles if entry.get("pattern_title")}
        _pattern_cover(doc, summary, patterns, pages)
    links[0] = [
        ((LEFT, y - 5, RIGHT, y + 13), page)
        for rank, page in enumerate(pages.values(), 1)
        for y in (SECTOR_HEADER_Y - rank * ROW_HEIGHT,)
    ]
    sector_ranks = Counter()
    for entry in titles:
        label, page = entry["category"], entry["page"]
        if entry.get("pattern_title"):
            group = patterns[label]
            sector_pages = {row["category"]: row["page"] for row in titles if row.get("pattern") == label}
            links[page - 1] = _pattern_title(doc, summary, label, group, sector_pages)
        else:
            pattern = entry.get("pattern")
            sector_ranks[pattern] += 1
            sizes = count_by_sector if pattern is None else dict(patterns[pattern])
            _divider(doc, sector_ranks[pattern], label, sizes[label], pattern)
    _methodology(doc, summary)
    doc.save()
    return links


def _inputs(config, summary, matches):
    store = CacheStore(config)
    items, frames = [], {}
    end = pd.Timestamp(summary["session"])
    clock = MarketClock(summary["as_of"], pd.Timestamp(summary["history_start"]), config.close_delay_minutes)
    sessions = clock.sessions("US", summary["history_start"], end)
    for row in matches:
        symbol = row["symbol"]
        item, raw = frozen_us_history(row, store, sessions)
        items.append(replace(item, name=row["name"], category=row["sector"]))
        frames[symbol] = raw
    return items, frames


def _draw_archive_notes(fig, symbol, notes):
    """Reserve space below the chart panels for the cited archive notes."""
    from matplotlib.lines import Line2D

    if not notes:
        return []
    active_links = []
    height = fig.get_figheight() * 72
    rows = [(note, [line for paragraph in note["text"].splitlines()
                    for line in wrap(paragraph, 103, break_long_words=False, break_on_hyphens=False)]) for note in notes]
    needed = (44 + sum(len(lines) * 15 + 21 for _, lines in rows)) / height
    if needed > .34:
        raise ValueError(f"Archive notes are too long to fit beside the chart for {symbol}")
    scale = 1 - needed / .86
    for axis in fig.axes:
        pos = axis.get_position()
        axis.set_position([pos.x0, pos.y0 * scale + needed, pos.width, pos.height * scale])
    for label in fig.texts:
        x, y = label.get_position()
        if y < .86:
            label.set_position((x, y * scale + needed))
    x, y = .067, needed - 7 / height
    fig.add_artist(Line2D([x, .94], [y, y], color="#323943", linewidth=0.8, transform=fig.transFigure))
    y -= 18 / height
    fig.text(x, y, f"SQLITE ARCHIVE  /  {symbol}", color=GOLD, weight="bold", fontsize=10.5, va="top")
    y -= 19 / height
    for note, lines in rows:
        fig.text(x, y, "\n".join(lines), color=INK, fontsize=12, va="top", linespacing=1.18, parse_math=False)
        y -= (len(lines) * 15 + 1) / height
        source = fig.text(x, y, note["source"], color=GOLD, fontsize=10, va="top", parse_math=False)
        if urlsplit(note.get("url") or "").scheme in {"https", "http"}:
            bounds = source.get_window_extent(renderer=fig.canvas.get_renderer())
            rect = tuple(value * 72 / fig.dpi for value in (bounds.x0, bounds.y0, bounds.x1, bounds.y1))
            active_links.append((rect, note["url"]))
        y -= 20 / height
    return active_links


def _chart(report, row, path, notes=()):
    symbol = row["symbol"]
    bars = report.bars(symbol, "daily")
    for window, series in emas(bars["Close"]).items():
        # Reuse the template's indicator positions and paint the profile's EMAs.
        bars[f"SMA_{window}"] = series
    fig = plot_stock(report, symbol, "daily")
    heading, subtitle = fig.texts[:2]
    heading_parts = [symbol, row["name"]]
    if row.get("industry"):
        heading_parts.append(row["industry"])
    heading_parts.append(f"{row.get('size_label', 'MCap')} {_cap(row['market_cap'])}")
    heading.set_text("  |  ".join(heading_parts))
    heading.set_parse_math(False)
    width = heading.get_window_extent(renderer=fig.canvas.get_renderer()).width
    available = fig.bbox.width * (0.97 - heading.get_position()[0])
    if width > available:
        heading.set_fontsize(heading.get_fontsize() * available / width)
    quote_currency = f" {row['currency']}" if row.get("regional_report") else ""
    subtitle.set_text(f"{row['setup']}  |  {row['level_name']} {format_price(row['level'])}  |  "
                      f"Close {format_price(row['close'])}{quote_currency}  |  ADR {row['adr']:.1%}  |  "
                      f"21D vs {row.get('benchmark', 'SPY')} {row['relative_21'] * 100:+.1f} pp")
    subtitle.set_color(GOLD)
    for label in fig.texts:
        if label.get_text().startswith(("MA9D:", "MA21D:", "MA50D:")):
            label.set_text("E" + label.get_text())
    axis = fig.axes[0]
    for line in axis.lines:
        if line.get_label().startswith("SMA "):
            line.set_label(line.get_label().replace("SMA ", "EMA ", 1))
    window = bars.loc[bars.index >= report.config.chart_start(report.now)]
    x = len(window) - 1
    if row.get("regional_report") and pd.notna(row.get("anchor")):
        since = bars.loc[pd.Timestamp(row["anchor"]):]
        typical = since[["High", "Low", "Close"]].mean(axis=1)
        avwap = (typical * since["Volume"]).cumsum() / since["Volume"].cumsum()
        axis.plot(range(len(window)), avwap.reindex(window.index), color="#d8a5f5",
                  lw=1.4, alpha=.95, zorder=8)
        fig.text(.72, .85, f"AVWAP anchor {row['anchor']}", color="#d8a5f5", fontsize=8)
    if row.get("regional_report") and pd.notna(row.get("prior_low")):
        axis.axhline(row["prior_low"], color="#c489ad", lw=.7, alpha=.8, ls="--", zorder=8)
        fig.text(.72, .85, f"Prior low {format_price(row['prior_low'])}", color="#c489ad", fontsize=8)
    axis.axhline(row["level"], color=GOLD, lw=0.8, alpha=0.8, ls=":", zorder=9)
    axis.scatter([x], [row["close"]], marker="D", c=[GOLD], edgecolors=BACKGROUND, linewidths=0.7,
                 s=38, zorder=21)
    links = _draw_archive_notes(fig, symbol, notes)
    size = tuple(value * 72 for value in fig.get_size_inches())
    with PdfPages(path) as pdf:
        pdf.savefig(fig)
    plotting().close(fig)
    return size, links


def build(run_dir, destination, *, group_by="sector", findings_path=None):
    use("Agg")
    summary = json.loads((run_dir / "run.json").read_text())
    matches = saved_matches(run_dir, summary)
    sectors = sector_order(matches)
    if (matches["symbol"].duplicated().any() or sectors != list(summary["sectors"].items())
            or len(matches) != summary["outcomes"].get("passed", 0)
            or dict(Counter(matches["setup"])) != summary["setups"]):
        raise ValueError("Saved matches do not agree with the screen summary")
    notes = {}
    if findings_path:
        archive = json.loads(findings_path.read_text())
        if archive["session"] != summary["session"]:
            raise ValueError("The archive notes must match the screen session")
        notes = archive["notes"]
        if not set(notes).issubset(matches["symbol"]) or any(not content for content in notes.values()):
            raise ValueError("Some archive notes have no matched stock or no content")
        summary["archive_notes"] = {"companies": len(notes)}
    config = ReportConfig(as_of=summary["as_of"], price_basis="provider_close",
                          ma_windows=EMA_WINDOWS, extended_quotes=False)
    records = matches.to_dict("records")
    items, frames = _inputs(config, summary, records)
    charts = [(item, "daily") for item in items]
    patterns = None
    if group_by == "pattern":
        patterns, plan = _pattern_plan(matches, items)
    else:
        plan = chart_page_plan(charts, 4, 2)
        if [entry["category"] for entry in plan if not entry["charts"]] != list(summary["sectors"]):
            raise ValueError("The chart layout changed the sector ranking")
    work = workflow_job("work", run_workflow(run_dir, "martin-luk"), run_dir.resolve().name)
    work.mkdir(parents=True, exist_ok=True)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=work, prefix="martin-luk-") as temporary:
        root = Path(temporary)
        front = root / "front.pdf"
        links = _front(front, summary, sectors, plan, patterns)
        extra = PdfReader(front)
        writer = PdfWriter()
        writer.add_page(extra.pages[0])
        writer.add_outline_item("Screen overview", 0)
        citation_links = {}
        if items:
            report = MarketReport(config, items, progress=None)
            report.frames = frames
            report.records = {symbol: {"Status": "fresh"} for symbol in frames}
            individual = []
            for index, row in enumerate(records, 1):
                chart = root / f"chart-{index:04}.pdf"
                citation_links[row["symbol"]] = _chart(report, row, chart, notes.get(row["symbol"], ()))
                individual.append(chart)
                if index % 20 == 0 or index == len(records):
                    print(f"Rendered {index}/{len(records)} charts", flush=True)
            packed = root / "packed.pdf"
            pack_chart_pages(front, packed, 0, charts, 4,
                             [entry for entry in plan if entry["charts"]], individual=individual)
            sheets = iter(PdfReader(packed).pages)
        else:
            sheets = iter(())
        title_pages = iter(extra.pages[1:-1])
        pattern_bookmark = None
        sector_bookmark = None
        for entry in plan:
            index, label = entry["page"] - 1, entry["category"]
            if entry["charts"]:
                # Packed sheets share an empty annotation array after deduplication.
                # Assign citation links directly to each final page.
                page = writer.add_page(next(sheets), excluded_keys=("/Annots",))
                sheet_size = float(page.mediabox.width), float(page.mediabox.height)
                for slot, (item, _) in enumerate(entry["charts"]):
                    writer.add_outline_item(item.symbol, index, parent=sector_bookmark)
                    chart_size, rectangles = citation_links[item.symbol]
                    if rectangles:
                        scale, tx, ty = packed_chart_placement(sheet_size, chart_size, 4, len(entry["charts"]), slot)
                        for (x0, y0, x1, y1), url in rectangles:
                            rect = (tx + x0 * scale, ty + y0 * scale, tx + x1 * scale, ty + y1 * scale)
                            writer.add_annotation(index, Link(rect=rect, url=url, border=[0, 0, 0]))
            elif entry.get("pattern_title"):
                writer.add_page(next(title_pages))
                pattern_bookmark = writer.add_outline_item(label, index)
            else:
                writer.add_page(next(title_pages))
                sector_bookmark = writer.add_outline_item(label, index, parent=pattern_bookmark)
        writer.add_page(extra.pages[-1])
        writer.add_outline_item("Screener profile and coverage", len(writer.pages) - 1)
        for index, targets in links.items():
            for rect, page in targets:
                writer.add_annotation(index, Link(rect=rect, target_page_index=page - 1, border=[0, 0, 0]))
        subject = ("Daily setups grouped by pattern and then sector" if patterns is not None
                   else "Daily setups with sectors ranked by qualifying stock count")
        writer.add_metadata({"/Title": f"{TITLE} | {summary['session']}", "/Subject": subject})
        writer.compress_identical_objects()
        finished = root / "finished.pdf"
        writer.write(finished)
        checked = PdfReader(finished)
        if len(checked.pages) != len(plan) + 2:
            raise ValueError("Unexpected chart book page count")
        for entry in plan:
            text = checked.pages[entry["page"] - 1].extract_text()
            if entry["charts"]:
                actual = [line.split("|", 1)[0].strip() for line in text.splitlines() if "MCap" in line]
                expected = [item.symbol for item, _ in entry["charts"]]
                noted = [symbol for symbol in expected if f"SQLITE ARCHIVE  /  {symbol}" in text]
                if noted != [symbol for symbol in expected if symbol in notes]:
                    raise ValueError(f"Missing archive note on page {entry['page']}")
                expected_links = sum(len(citation_links[symbol][1]) for symbol in expected)
                if len(checked.pages[entry["page"] - 1].get("/Annots", [])) != expected_links:
                    raise ValueError(f"Mismatched archive source links on page {entry['page']}")
                if actual != expected or text.count("vs SPY") != len(expected):
                    raise ValueError(f"Missing or mismatched chart on page {entry['page']}: {actual} vs {expected}")
            elif entry["category"] not in text:
                raise ValueError(f"Missing sector divider on page {entry['page']}")
        copy_artifact(finished, destination)
    print(f"{destination}: {len(matches)} charts, {len(sectors)} sectors, {len(plan) + 2} pages")


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--group-by", choices=("sector", "pattern"), default="sector")
    parser.add_argument("--findings", type=Path, help="Reviewed SQLite archive notes for this screen session")
    args = parser.parse_args()
    build(args.run_dir, project_output(args.output), group_by=args.group_by, findings_path=args.findings)


if __name__ == "__main__":
    main()
