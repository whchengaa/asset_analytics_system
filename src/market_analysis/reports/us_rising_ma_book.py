"""Turn a saved US rising-SMA screener run into a sector chart book."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
import csv
from dataclasses import replace
from io import BytesIO
import json
import math
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from ..cache import CacheStore
from ..calendars import utc_timestamp
from ..charts import BACKGROUND, GRID, INK, MA_COLOURS, MUTED, PRICE_ACCENT, plot_stock, plotting
from ..discovery.capitalization import provider_time
from ..discovery.inputs import available_profiles, valuation_snapshot
from ..discovery.settings import load_settings
from ..engine import MarketReport
from ..screen_history import frozen_instrument
from ..paths import CONFIG_DIR, PROJECT_DIR, project_output
from ..storage import copy_artifact
from ..valuations import cap_currency, positive_number
from ..workflows import load_config

WINDOWS = (50, 150, 200)
UNKNOWN = "Unclassified"
SECTOR_LABELS = {"Basic Materials": "Materials", "Consumer Cyclical": "Consumer Discretionary",
                 "Consumer Defensive": "Consumer Staples", "Financial Services": "Financials",
                 "Healthcare": "Health Care", "Technology": "Information Technology"}
MARGIN = 36
PANEL = "#17191d"
PAPER = "#0c0d0f"


class _ScreenPriceCache(CacheStore):
    def __init__(self, config, entries):
        super().__init__(config)
        self.digests = {item.symbol: row["source_sha256"] for item, row, _ in entries}

    def load(self, instrument):
        digest = self.digests[instrument.symbol]
        return self.load_revision(instrument, digest), {"sha256": digest}


def _rows(path):
    with path.open(newline="", encoding="utf-8") as stream:
        return list(csv.DictReader(stream))


def _screen(run_dir):
    manifest = json.loads((run_dir / "run.json").read_text())
    if manifest["screen"]["name"] != "us_rising_ma_stack" or manifest["allow_stale"]:
        raise ValueError("Expected a fresh US rising-SMA screen run")
    snapshot = manifest["snapshot"]
    price_date = snapshot["expected_dates"]["US"][0]
    results, matches = (_rows(run_dir / name) for name in ("results.csv", "matches.csv"))
    if (len({row["symbol"] for row in results}) != len(results)
            or Counter(r["result"] for r in results) != manifest["results"]
            or [r for r in results if r["result"] == "passed"] != matches
            or len(matches) != manifest["returned"]):
        raise ValueError("Screen decisions and exported matches do not reconcile")
    for row in matches:
        ordered = [float(row[field]) for field in ["daily.close", *(f"daily.sma_{w}" for w in WINDOWS)]]
        if (row["market"] != "US" or row["asset_type"] != "stock" or row["daily.date"] != price_date
                or row["daily.status"] != "fresh" or int(row["daily.usable_bars"]) < 205
                or not all(a > b for a, b in zip(ordered, ordered[1:]))
                or not all(float(row[f"daily.sma_{w}_change_5"]) > 0 for w in WINDOWS)):
            raise ValueError(f"Invalid saved match for {row['symbol']}")
    return manifest, price_date, results, matches


def _groups(matches, config):
    lookup = load_settings()
    cutoff = utc_timestamp(config.as_of)
    reference = lookup.data / "reference" / "us_sma_sector_review_2026-12-01.json"
    review = json.loads(reference.read_text()) if reference.is_file() else {}
    evidence = review.get("records", {}) if review.get("review_date", "9999-12-31") <= cutoff.date().isoformat() else {}
    groups = defaultdict(list)
    store = CacheStore(config)
    for row in matches:
        symbol = row["symbol"]
        item = frozen_instrument(row, store, market="US", asset_type="stock", allow_unknown_currency=True)
        if item is None or item.market != "US" or item.asset_type not in {"stock", "equity"}:
            raise ValueError(f"Missing or conflicting stock identity for {symbol}")
        sector, source = UNKNOWN, None
        for saved in available_profiles(lookup, symbol, cutoff):
            mapped = lookup["classification"]["sectors"].get(saved["raw"].get("sector"))
            if mapped:
                sector, source = SECTOR_LABELS.get(mapped, mapped), saved["source"]
                break
        if sector == UNKNOWN and symbol in evidence:
            sector, source = evidence[symbol]["sector"], evidence[symbol]["source"]
        valuation = valuation_snapshot(lookup, symbol, cutoff)
        amount = (positive_number(valuation.get("market_cap"))
                  if cap_currency(valuation.get("market_cap_currency")) == "USD" else None)
        quote_time = provider_time(valuation.get("regular_market_time"))
        quote_date = quote_time.date().isoformat() if amount and quote_time is not None else None
        groups[sector].append((replace(item, category=sector), {
            **row, "market_cap_usd": amount, "market_cap_quote_date": quote_date,
        }, source))
    order = sorted(groups, key=lambda label: (label == UNKNOWN, label))

    def rank(entry):
        item, row, _ = entry
        return -(row["market_cap_usd"] or 0), item.symbol

    return {sector: sorted(groups[sector], key=rank) for sector in order}


def _cap_label(amount):
    if amount is None:
        return "MCap N/A"
    for scale, unit in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
        if amount >= scale:
            return f"MCap ${amount / scale:,.2f}{unit}"
    return f"MCap ${amount:,.0f}"


def _chart_sheet(job):
    config, sector, section_page, section_pages, page, total, session, entries, size = job
    from matplotlib.backends.backend_pdf import FigureCanvasPdf
    from matplotlib.figure import Figure
    from matplotlib.ticker import FuncFormatter, MaxNLocator

    plt = plotting()
    width, height = size
    report = MarketReport(config, [item for item, _, _ in entries], progress=None)
    report.cache = _ScreenPriceCache(config, entries)
    report.update()
    fig = Figure(figsize=(width / 72, height / 72), facecolor=PAPER)
    FigureCanvasPdf(fig)
    gutter, top, bottom = 18, 58, 38
    card_w = (width - 2 * MARGIN - gutter) / 2
    card_h = (height - top - bottom - gutter) / 2
    # SubFigures divide their parent by relative ratios, not the GridSpec's
    # subplot margins. Dedicated spacer rows and columns reserve those margins.
    grid = fig.add_gridspec(5, 5, wspace=0, hspace=0,
                           width_ratios=(MARGIN, card_w, gutter, card_w, MARGIN),
                           height_ratios=(top, card_h, gutter, card_h, bottom))
    fig.text(MARGIN / width, 1 - 38 / height, sector, fontsize=16, weight="bold", color=INK)
    fig.text(1 - MARGIN / width, 1 - 37 / height, f"CHART SHEET {section_page:02d} / {section_pages:02d}",
             fontsize=9, ha="right", color=PRICE_ACCENT)
    fig.text(MARGIN / width, 17 / height, f"US RISING SMA STACK     /     {session} US CLOSE     /     DAILY  |  USD",
             fontsize=8, color=MUTED)
    fig.text(1 - MARGIN / width, 17 / height, f"{page:03d} / {total:03d}", fontsize=8, ha="right", color=MUTED)

    for index, (item, row, _) in enumerate(entries):
        symbol = item.symbol
        bars = report.bars(symbol, "daily")
        if bars.empty or str(bars.index[-1].date()) != session:
            raise ValueError(f"Chart does not end on the screened session for {symbol}")
        if report.metadata[symbol]["sha256"] != row["source_sha256"]:
            raise ValueError(f"Price snapshot changed after screening {symbol}; rerun the screen")
        for window in WINDOWS:
            values = bars[f"SMA_{window}"]
            checks = ((values.iloc[-1], row[f"daily.sma_{window}"]),
                      (values.iloc[-1] / values.iloc[-6] - 1, row[f"daily.sma_{window}_change_5"]))
            if not all(math.isclose(observed, float(expected), rel_tol=1e-9, abs_tol=1e-10)
                       for observed, expected in checks):
                raise ValueError(f"SMA {window} chart values disagree with the screen for {symbol}")
        if not math.isclose(bars["Close"].iloc[-1], float(row["daily.close"]), rel_tol=1e-9):
            raise ValueError(f"Chart close disagrees with the screen for {symbol}")

        panel = fig.add_subfigure(grid[1 + 2 * (index // 2), 1 + 2 * (index % 2)])
        plot_stock(report, symbol, "daily", figure=panel, title_suffix=_cap_label(row["market_cap_usd"]))
        axis = panel.axes[0]
        axis.set_ylabel("")
        axis.yaxis.set_major_locator(MaxNLocator(nbins=5, min_n_ticks=4))
        for aux in panel.axes[1:]:
            aux.set_ylabel("")
        for label_index, label in enumerate(panel.axes[-1].texts):
            label.set_position((.045 if label_index else 0, 1.025))

        def tick(value, _):
            if abs(value) >= 10000:
                return f"{value / 1000:g}k"
            if abs(value) >= 100:
                return f"{value:,.0f}"
            if abs(value) >= 1:
                return f"{value:.2f}".rstrip("0").rstrip(".")
            return f"{value:.5g}"

        axis.yaxis.set_major_formatter(FuncFormatter(tick))

    out = BytesIO()
    fig.savefig(out, format="pdf", metadata={"CreationDate": None})
    plt.close(fig)
    return out.getvalue()


def _front_matter(size, session, requested, results, groups, plan, total):
    from matplotlib import get_data_path
    from reportlab.lib.colors import HexColor
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen.canvas import Canvas

    width, height = size
    fonts = Path(get_data_path()) / "fonts" / "ttf"
    pdfmetrics.registerFont(TTFont("SMA Sans", fonts / "DejaVuSans.ttf"))
    pdfmetrics.registerFont(TTFont("SMA Bold", fonts / "DejaVuSans-Bold.ttf"))
    out = BytesIO()
    canvas = Canvas(out, pagesize=size, pageCompression=1, initialFontName="SMA Sans")

    def text(x, y, value, font_size=12, colour=INK, *, bold=False, right=False):
        canvas.setFont("SMA Bold" if bold else "SMA Sans", font_size)
        canvas.setFillColor(HexColor(colour))
        (canvas.drawRightString if right else canvas.drawString)(x, height - y, str(value))

    def rectangle(x, y, w, h, colour):
        canvas.setFillColor(HexColor(colour))
        canvas.rect(x, height - y - h, w, h, fill=1, stroke=0)

    def base(page, kicker):
        rectangle(0, 0, width, height, BACKGROUND)
        rectangle(0, 0, width, 6, PRICE_ACCENT)
        text(MARGIN, 42, kicker, 10, PRICE_ACCENT, bold=True)
        rectangle(MARGIN, height - 38, width - 2 * MARGIN, 1, GRID)
        text(MARGIN, height - 18, f"US RISING SMA STACK     /     {session} US CLOSE", 8, MUTED)
        text(width - MARGIN, height - 18, f"{page:03d} / {total:03d}", 8, MUTED, right=True)

    base(1, "TECHNICAL SCREEN  /  US EQUITIES")
    text(MARGIN, 113, "Rising moving-average stack", 52, bold=True)
    text(MARGIN, 153, f"Daily stock charts by sector   /   US session close {session}", 18, MUTED)
    fresh = sum(row["daily.status"] == "fresh" for row in results)
    tested = sum(row["result"] != "unresolved" for row in results)
    matches = sum(map(len, groups.values()))
    stats = [(len(results), "US-LISTED STOCKS IN UNIVERSE"), (fresh, "WITH THE TARGET CLOSE"),
             (tested, "WITH A SCREEN DECISION"), (matches, "MATCHES CHARTED")]
    gap = 14
    cell = (width - 2 * MARGIN - 3 * gap) / 4
    for index, (value, label) in enumerate(stats):
        x = MARGIN + index * (cell + gap)
        rectangle(x, 198, cell, 88, PANEL)
        text(x + 17, 244, f"{value:,}", 33, MA_COLOURS[50] if index == 3 else INK, bold=True)
        text(x + 17, 267, label, 9, MUTED, bold=True)

    right = width * .56
    text(MARGIN, 341, "Screen rules", 20, bold=True)
    text(MARGIN, 378, "Close > 50-day SMA > 150-day SMA > 200-day SMA", 15, MA_COLOURS[50], bold=True)
    notes = ["All three averages must be above their values five sessions earlier.",
             "Each average uses split- and dividend-adjusted daily closes.",
             "The longest condition needs 205 consecutive trading sessions.",
             "No market-cap or liquidity filter. No ETFs or preferred shares.",
             "US-listed shares include ADRs and REITs where covered.",
             "Coverage gaps are excluded, not treated as failed signals."]
    for index, line in enumerate(notes):
        text(MARGIN, 411 + 22 * index, line, 12, MUTED)
    text(MARGIN, 572, "Source and chart conventions", 15, bold=True)
    cap_rows = [row for entries in groups.values() for _, row, _ in entries]
    cap_dates = Counter(row["market_cap_quote_date"] for row in cap_rows if row["market_cap_quote_date"])
    missing_caps = sum(row["market_cap_usd"] is None for row in cap_rows)
    lines = ["Listings: Nasdaq Trader exchange directories. Prices: Yahoo Finance.",
             "Sector labels come from archived profiles and issuer disclosures.",
             "Each sector is ranked by reported USD market cap, largest first.",
             "Six months of candles, Bollinger bands, 50-day volume MA and RSI(14)."]
    if cap_dates:
        major_day, major_count = cap_dates.most_common(1)[0]
        lines.append(f"Yahoo Finance market-cap quotes: {major_count:,} dated {major_day}.")
        other_dates = sorted(set(cap_dates) - {major_day})
        if other_dates:
            lines.append("Other quote dates: " + ", ".join(other_dates) + ".")
    if missing_caps:
        lines.append(f"{missing_caps:,} entries with no company market cap appear last in their sector.")
    for index, line in enumerate(lines):
        text(MARGIN, 599 + 17 * index, line, 10.5, MUTED)
    if requested != session:
        text(MARGIN, 732, f"The {requested} close could not be verified across the universe.",
             12, PRICE_ACCENT, bold=True)
    text(MARGIN, 757, f"{len(results)-tested:,} unresolved, including {len(results)-fresh:,} without the target close.",
         11, MUTED)

    text(right, 341, "Sector index", 20, bold=True)
    text(width - MARGIN, 341, "MATCHES  /  PAGE", 9, MUTED, bold=True, right=True)
    for index, (sector, items) in enumerate(groups.items()):
        start, _, _ = plan[sector]
        y = 375 + index * 28
        text(right, y, sector, 13, MA_COLOURS[50] if sector == UNKNOWN else INK)
        text(width - MARGIN - 49, y, f"{len(items):,}", 12, MUTED, right=True)
        text(width - MARGIN, y, f"{start:03d}", 12, PRICE_ACCENT, bold=True, right=True)
        rectangle(right, y + 7, width - MARGIN - right, 0.7, GRID)
    canvas.showPage()

    for index, (sector, items) in enumerate(groups.items(), 1):
        start, first, last = plan[sector]
        base(start, f"SECTOR {index:02d} / {len(groups):02d}")
        rectangle(MARGIN, 235, 65, 4, MA_COLOURS[50])
        text(MARGIN, 326, sector, 63, bold=True)
        text(MARGIN, 382, f"{len(items):,} matching stocks   /   {last-first+1:,} chart sheets", 21, MUTED)
        text(MARGIN, 435, f"CHARTS ON PAGES {first:03d} - {last:03d}", 11, PRICE_ACCENT, bold=True)
        if sector == UNKNOWN:
            text(MARGIN, 471, "A reliable sector label was unavailable in the saved metadata.", 12, MUTED)
        canvas.showPage()
    canvas.save()
    return out.getvalue()


def build(run_dir, destination, *, requested_session=None, workers=4):
    from pypdf import PdfReader, PdfWriter
    from pypdf.annotations import Link
    from pypdf.generic import Fit
    from reportlab.lib.pagesizes import A3, landscape

    if not 1 <= workers <= 4:
        raise ValueError("Choose one to four chart workers")
    os.environ.setdefault("MPLBACKEND", "Agg")
    run_dir, destination = project_output(run_dir), project_output(destination)
    manifest, session, results, matches = _screen(run_dir)
    if not matches:
        raise ValueError("No stock matched the saved screen")
    snapshot = manifest["snapshot"]
    config = load_config(CONFIG_DIR / "report.toml", data_mode="cache_only", as_of=snapshot.get("as_of", snapshot["built_at"]),
                         price_basis=snapshot["price_basis"], close_delay_minutes=snapshot["close_delay_minutes"],
                         chart_series_cache=True)
    groups = _groups(matches, config)
    size = landscape(A3)
    plan, jobs, page = {}, [], 2
    for sector, entries in groups.items():
        slices = [entries[i:i + 4] for i in range(0, len(entries), 4)]
        plan[sector] = (page, page + 1, page + len(slices))
        for part, chunk in enumerate(slices, 1):
            jobs.append((config, sector, part, len(slices), page + part, session, chunk))
        page += 1 + len(slices)
    total = page - 1
    front = _front_matter(size, session, requested_session or session, results, groups, plan, total)
    headings = PdfReader(BytesIO(front))
    writer = PdfWriter()
    writer.add_page(headings.pages[0])
    writer.add_outline_item("Screen rules and sector index", 0)
    writer.add_metadata({"/Title": f"US Rising Moving-Average Stack | {session}", "/Author": "Market Analysis"})
    jobs = [(cfg, sector, part, parts, page, total, day, chunk, size)
            for cfg, sector, part, parts, page, day, chunk in jobs]
    section_number = 0
    chart_counts = Counter()
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for progress, (job, body) in enumerate(zip(jobs, pool.map(_chart_sheet, jobs, chunksize=3), strict=True), 1):
            _, sector, part, _, page, _, _, chunk, _ = job
            if part == 1:
                section_number += 1
                writer.add_page(headings.pages[section_number])
                writer.add_outline_item(sector, len(writer.pages) - 1)
            source = PdfReader(BytesIO(body))
            writer.add_page(source.pages[0])
            writer.reset_translation(source)
            chart_counts[sector] += len(chunk)
            if len(writer.pages) != page:
                raise ValueError("Unexpected chart page number")
            if progress % 20 == 0 or progress == len(jobs):
                print(f"Rendered {progress}/{len(jobs)} chart sheets", flush=True)

    for index, sector in enumerate(groups):
        center = size[1] - (375 + index * 28)
        writer.add_annotation(0, Link(rect=(size[0] * .56, center - 8, size[0] - MARGIN, center + 14),
                                      target_page_index=plan[sector][0] - 1, fit=Fit.fit()))
    if chart_counts != {name: len(entries) for name, entries in groups.items()} or len(writer.pages) != total:
        raise ValueError("Chart or page counts did not reconcile")

    temporary_root = PROJECT_DIR / "tmp/pdfs"
    temporary_root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="us-sma-", dir=temporary_root) as temporary:
        draft = Path(temporary) / "book.pdf"
        writer.write(draft)
        verified = PdfReader(draft)
        for job in jobs:
            _, _, _, _, page, _, _, chunk, _ = job
            text = verified.pages[page - 1].extract_text()
            # Text extraction can insert intra-ticker spaces at kerned letter pairs.
            labels = [(re.sub(r"[ \t]+", "", symbol), re.sub(r"[ \t]+", "", cap)) for symbol, cap in
                      re.findall(r"(?m)^[ \t]*([A-Z0-9][A-Z0-9.\- \t]*)\|[^\n]*\|([^\n]+)", text)]
            expected = [(item.symbol, _cap_label(row["market_cap_usd"]).replace(" ", "")) for item, row, _ in chunk]
            if labels != expected:
                raise ValueError(f"Chart labels differ on page {page}: expected {expected}, got {labels}")
        if len(verified.pages) != total or any(p.mediabox.width <= p.mediabox.height for p in verified.pages):
            raise ValueError("Saved PDF did not preserve page count and landscape layout")
        copy_artifact(draft, destination)
    cap_dates = Counter(row["market_cap_quote_date"] for entries in groups.values() for _, row, _ in entries
                        if row["market_cap_usd"] is not None)
    return {"output": str(destination), "session": session, "pages": total, "charts": len(matches),
            "market_caps": sum(cap_dates.values()), "market_cap_quote_dates": dict(cap_dates),
            "sectors": dict(chart_counts), "sector_pages": plan,
            "price_coverage": dict(Counter(row["daily.status"] for row in results)), "results": manifest["results"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--requested-session")
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    print(json.dumps(build(args.run_dir, args.output, requested_session=args.requested_session,
                           workers=args.workers), indent=2))


if __name__ == "__main__":
    main()
