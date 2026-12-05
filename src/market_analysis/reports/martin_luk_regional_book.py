"""Build regional, sector-ranked Martin Luk books from a frozen cache screen."""

from argparse import ArgumentParser
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
import json
import re
from pathlib import Path

from matplotlib import get_data_path, use
import numpy as np
import pandas as pd
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, RectangleObject
from reportlab.pdfbase.pdfmetrics import registerFont, stringWidth
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from ..assets import sha256
from ..cache import CacheStore
from ..charts import BACKGROUND, MA_COLOURS, packed_chart_placement
from ..config import ReportConfig
from ..engine import MarketReport
from ..martin_luk_regional import REGIONS, RegionalClock
from ..martin_luk_regional_metadata import enrich, industry_headings
from ..martin_luk_screen import EMA_WINDOWS
from ..paths import project_output
from ..prices import repair_split_prices
from ..screen_history import consecutive_us_history, frozen_instrument, sector_order
from ..storage import atomic_csv, copy_artifact
from ..utils import atomic_json
from .us_martin_luk_book import _chart
from .us_stage2_book import GOLD, INK, LEFT, MUTED, RIGHT, SIZE, _background, _line, _text

KIND = {"stock": "Stocks", "etf": "ETFs"}
SUMMARY_LABELS = {
    "Long pullback": "Long pullbacks", "Long breakout": "Breakouts",
    "Long breakout watch": "Breakout watches", "Short bounce watch": "Short-bounce watches",
}


def _fit(doc, x, y, label, wanted, width, *, color=INK, bold=False, center=False):
    font = "Stage2Bold" if bold else "Stage2Sans"
    size = min(wanted, width * wanted / (stringWidth(label, font, wanted) or 1))
    _text(doc, x, y, label, size, color, bold=bold, center=center)


def _page_number(doc, index, label):
    _line(doc, 47)
    _text(doc, LEFT, 26, label, 9, MUTED)
    _text(doc, RIGHT - 24, 26, f"{index:02}", 9, MUTED)


def _cover(doc, meta, order, dividers):
    _background(doc)
    y = SIZE[1] - 70
    label = meta["label"]
    _text(doc, LEFT, y, f"CACHE-ONLY DAILY SCREEN   /   {meta['session']}", 13, GOLD, bold=True)
    _text(doc, LEFT, y - 64, "Martin Luk screener", 51, bold=True)
    _text(doc, LEFT, y - 107, label, 27)
    passed = meta["outcomes"]["passed"]
    scanned = passed + meta["outcomes"].get("failed", 0)
    unresolved = meta["outcomes"].get("unresolved", 0)
    _text(doc, LEFT, y - 167, f"{passed:,} qualified across {len(order)} sectors", 29, GOLD, bold=True)
    _text(doc, LEFT, y - 199, f"{scanned:,} of {scanned+unresolved:,} listings evaluated"
                              f"    /    {unresolved:,} unresolved from cache", 15, MUTED)
    counts = meta["setups"]
    pattern_summary = "    |    ".join(f"{label} {counts.get(key, 0):,}" for key, label in SUMMARY_LABELS.items())
    _text(doc, LEFT, y - 231, pattern_summary, 13, MUTED)
    _line(doc, y - 257)
    offset = (RIGHT - LEFT) / 2 + 13
    nrows = (len(order) + 1) // 2
    stride = min(23, 300 / max(nrows, 1))
    for col in range(1 + (len(order) > 1)):
        x = LEFT + offset * col
        for dx, heading in ((0, "RANK"), (44, "SECTOR / EXPOSURE"), (423, "MATCHES"), (483, "PAGE")):
            _text(doc, x + dx, y - 284, heading, 10, GOLD, bold=True)
        for i, (sector, n) in enumerate(order[col*nrows:(col+1)*nrows], 1):
            row_y = y - 286 - i * stride
            _text(doc, x, row_y, f"{col*nrows+i:02}", 11, MUTED)
            _fit(doc, x + 44, row_y, sector, 12, 368)
            _text(doc, x + 432, row_y, str(n), 11)
            _text(doc, x + 484, row_y, str(dividers[sector]), 11)
    _text(doc, LEFT, 93, "Gold dotted line = setup level. Diamond = session close. Purple marks a setup-specific anchored VWAP or prior low.", 11, MUTED)
    _text(doc, LEFT, 72, "Open any sector from the PDF bookmarks. The next page explains the screen, size ranking and cached data coverage.", 11, MUTED)
    _page_number(doc, 1, label)
    doc.showPage()


def _method(doc, meta, profile):
    _background(doc)
    y = SIZE[1] - 69
    _text(doc, LEFT, y, "MARTIN LUK SCREENER   /   READ BEFORE USING", 13, GOLD, bold=True)
    _text(doc, LEFT, y - 58, "Methodology and coverage", 39, bold=True)
    y -= 88
    _line(doc, y)
    c, p, b, s, e = (profile[key] for key in ("common", "long_pullback", "long_breakout", "short_bounce", "execution"))
    benchmarks = "    |    ".join(f"{market}: {r['symbol']} ({r['label']}, {r['return']:+.2%})"
                                  for market, r in meta["benchmarks"].items())
    fx_rates = ", ".join(f"{ccy} {date}" for ccy, date in meta["fx_days"].items())
    missing = meta["unresolved_reasons"]
    size_rule = ("Stocks rank by cached USD-equivalent market cap. Size is an available snapshot, not necessarily the cutoff-session value."
                 if meta["kind"] == "stock" else
                 "ETFs rank by USD-equivalent MCap where available, otherwise AUM or total assets. These proxies are labeled and not identical.")
    sections = (
        ("Eligibility and direction", [
            f"At least {c['min_sessions']} consecutive daily sessions through the latest completed local exchange session."
            f" Price ≥ US${c['min_price']:g}, prior {c['adr_sessions']}-session median turnover ≥ US${c['min_median_dollar_volume']/1e6:g}M.",
            f"Prior {c['adr_sessions']}-session ADR (mean high / low minus one) ≥ {c['min_adr']:.0%}. At least {c['preferred_adr']:.0%} is preferred, not required.",
            f"Longs need EMA 9 > 21 > 50, rising EMA 9 and 21, close at or above EMA 21, and a 21-session return ≥ {c['min_directional_return']:.0%} and above the benchmark.",
            "21-session, same-dated price-return benchmarks: " + benchmarks,
            *(["The KRX calendar excludes the separately announced June 3 and July 17, 2026 market closures."]
              if "KR" in meta["benchmarks"] else []),
            *([f"{market}: intermediate benchmark bars missing on {', '.join(r['missing_intermediate'])}; both endpoint closes were cached."
               for market, r in meta["benchmarks"].items() if r.get("missing_intermediate")]),
        ]),
        ("Long pullback and breakout", [
            f"Pullback: {p['min_drawdown']:.1%}–{p['max_drawdown']:.0%} drawdown from a preceding {p['high_sessions']}-session high to a low in the last {p['low_sessions']} sessions.",
            f"The low must touch support within {c['touch_adr']:g} ADR and the close must finish no more than {p['max_close_from_support_adr']:g} ADR above it."
            " Support is EMA 9, EMA 21, a prior high or swing-low anchored VWAP.",
            f"Breakout: {b['base_sessions']}-session range ≤ {b['max_base_range']:.0%} and ≤ {b['max_base_range_adr']:g} ADR,"
            f" with the last five ranges averaging ≤ {b['max_recent_adr_ratio']:g} ADR.",
            f"Close within {b['max_distance_from_pivot_adr']:g} ADR of the base high. Above-pivot closes need ≥ {b['min_breakout_volume_ratio']:g}× prior median share volume."
            " Pullbacks take precedence when both qualify.",
        ]),
        ("Short-bounce watch", [
            f"EMA 9 < 21 < 50 with falling EMA 9 and 21, and a completed weekly close below a falling weekly EMA 9."
            f" The 21-session return must be ≤ −{c['min_directional_return']:.0%} and trail its benchmark.",
            f"First bounce to the daily 9 EMA since the low after a recent breakdown, with ≥ {s['min_room_to_low_adr']:g} ADR of room back to that low.",
            f"Daily setup only. Intraday triggers, actual stops (planning ceiling {e['max_stop']:.0%} or {e['max_stop_as_adr']:.0%} of ADR, whichever is tighter), and short borrow are not screened.",
        ]),
        ("Ranking, chart and cache limitations", [
            "Sectors ordered by match count, then name. ETF sectors describe fund exposure. Listed exposures are used where the archived name or benchmark identifies them.",
            size_rule,
            f"Sizes marked unavailable sort last. {meta['size_missing']:,} missing size and {meta['sector_missing']:,} unclassified."
            + (f" FX observations (local units per USD): {fx_rates}." if fx_rates else ""),
            "Charts show daily candles, EMA 9/21/50, Bollinger Bands, volume with its 50-session average, and RSI 14.",
            f"Unresolved: {missing.get('missing_cutoff_bar', 0)+missing.get('missing_prices', 0):,} missing prices or the cutoff bar, "
            f"{missing.get('insufficient_contiguous_history', 0):,} short histories, "
            f"{missing.get('no_positive_cutoff_volume', 0):,} missing positive cutoff volume, "
            f"{sum(v for k,v in missing.items() if k not in {'missing_cutoff_bar','missing_prices','insufficient_contiguous_history','no_positive_cutoff_volume'}):,} other.",
        ]),
    )
    for heading, lines in sections:
        y -= 26
        _text(doc, LEFT, y, heading, 15, GOLD, bold=True)
        for line in lines:
            y -= 20
            _fit(doc, LEFT, y, line, 11.5, RIGHT - LEFT, color=MUTED)
    if y < 62:
        raise ValueError("Regional methodology exceeds page")
    _page_number(doc, 2, meta["label"])
    doc.showPage()


def _divider(doc, index, rank, sector, count, label, setups):
    _background(doc)
    center, mid = SIZE[0] / 2, SIZE[1] / 2
    _text(doc, center, mid + 73, f"SECTOR {rank:02}", 15, GOLD, bold=True, center=True)
    _fit(doc, center, mid + 5, sector, 43, RIGHT - LEFT - 76, bold=True, center=True)
    _text(doc, center, mid - 48, f"{count:,} {'qualifying ticker' if count == 1 else 'qualifying tickers'}",
          17, MUTED, center=True)
    details = "   /   ".join(f"{count} {SUMMARY_LABELS[pattern].lower()}" for pattern, count in setups.items())
    _fit(doc, center, mid - 79, details, 11, RIGHT - LEFT, color=GOLD, center=True)
    _page_number(doc, index, label)
    doc.showPage()


def _configuration(summary):
    return ReportConfig(as_of=summary["as_of"], price_basis="provider_close", ma_windows=EMA_WINDOWS,
                        extended_quotes=False, cache_format=summary["cache_format"], data_mode="cache_only")


def _render_chart(job):
    row, summary, path = job
    use("Agg")
    MA_COLOURS.update({9: "#dedfe1", 21: "#efa6c3"})
    config = _configuration(summary)
    store = CacheStore(config)
    item = frozen_instrument(row, store)
    clock = RegionalClock(summary["as_of"], summary["history_start"], config.close_delay_minutes)
    window = clock.sessions(item.market, summary["history_start"], pd.Timestamp(row["session"]))
    raw = store.load_revision(item, row["source_sha256"])
    raw, _ = repair_split_prices(raw.loc[raw.index.isin(window)])
    raw, error = consecutive_us_history(raw, window)
    if (error or len(raw) != int(row["sessions"]) or str(raw.index[0].date()) != row["history_start"]
            or not np.isclose(raw["Close"].iloc[-1], row["close"], rtol=1e-9)):
        raise ValueError(f"Frozen history mismatch for {item.symbol}: {error}")
    item = replace(item, name=row["name"], category=row["sector"])
    report = MarketReport(config, [item], progress=None)
    report.frames = {item.symbol: raw}
    report.records = {item.symbol: {"Status": "fresh"}}
    chart_row = {**row, "regional_report": True}
    _chart(report, chart_row, path)
    return path


def _verify(path, plan, rows):
    book = PdfReader(path)
    if len(book.pages) != len(plan) + 2:
        raise ValueError(f"Incorrect page count for {path}")
    seen, dividers = [], []
    for page_number, page in enumerate(book.pages, 1):
        if float(page.mediabox.width) <= float(page.mediabox.height):
            raise ValueError("Expected landscape pages")
        if page_number <= 2:
            continue
        entry = plan[page_number - 3]
        text = page.extract_text()
        if not entry["charts"]:
            if entry["category"] not in text:
                raise ValueError(f"Missing sector divider on page {page_number}: {entry['category']}")
            dividers.append(entry["category"])
            continue
        expected = [item.symbol for item, _ in entry["charts"]]
        headers = re.findall(r"^[ \t]*([A-Z0-9][A-Z0-9.-]*)[ \t]*\|[^\n]*?\|\s+(?:MCap|AUM|Total assets)\b",
                             text, re.M)
        if headers != expected or text.count("21D vs ") != len(expected) or len(expected) > 4:
            raise ValueError(f"Missing or unordered charts on page {page_number}: {headers} != {expected}")
        for symbol in expected:
            header = next(line for line in text.splitlines() if line.partition("|")[0].strip() == symbol)
            parts = [part.strip() for part in header.split("|")]
            industry = rows[symbol]["industry"]
            if parts[2:-1] != ([industry] if industry else []):
                raise ValueError(f"Incorrect same-line industry label for {symbol}: {header}")
        if not all(label in text for label in ("BOLL", "RSI", "EMA9D", "EMA21D", "EMA50D", "MAVOL50")):
            raise ValueError(f"Missing expected chart indicators on page {page_number}")
        seen.extend(headers)
    if len(seen) != len(rows) or len(set(seen)) != len(rows):
        raise ValueError(f"Missing or duplicate qualified listings in {path}")
    return {"pages": len(book.pages), "charts": len(seen), "sector_order": dividers,
            "sha256": sha256(path), "file": path.name}


def _chart_sheet(writer, paths):
    """Place each vector chart as a reusable form, preserving its own font resources."""
    page = writer.add_blank_page(*SIZE)
    xobjects = DictionaryObject()
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/XObject"): xobjects})
    r, g, b = (int(BACKGROUND[n:n+2], 16)/255 for n in (1, 3, 5))
    commands = [f"q {r:.6f} {g:.6f} {b:.6f} rg 0 0 {SIZE[0]} {SIZE[1]} re f Q"]
    for slot, path in enumerate(paths):
        chart = PdfReader(path).pages[0]
        form = DecodedStreamObject()
        form.set_data(chart.get_contents().get_data())
        form.update({NameObject("/Type"): NameObject("/XObject"),
                     NameObject("/Subtype"): NameObject("/Form"),
                     NameObject("/BBox"): RectangleObject(chart.mediabox),
                     NameObject("/Resources"): chart["/Resources"].clone(writer)})
        key = NameObject(f"/Chart{slot}")
        xobjects[key] = writer._add_object(form.flate_encode())
        original = float(chart.mediabox.width), float(chart.mediabox.height)
        scale, x, y = packed_chart_placement(SIZE, original, 4, len(paths), slot)
        commands.append(f"q {scale:.9f} 0 0 {scale:.9f} {x:.9f} {y:.9f} cm {key} Do Q")
    stream = DecodedStreamObject()
    stream.set_data(("\n".join(commands) + "\n").encode("ascii"))
    page[NameObject("/Contents")] = writer._add_object(stream)


def _make_book(folder, checks, key, kind, frame, all_rows, summary, executor):
    region, markets, _ = REGIONS[key]
    filename = f"martin-luk-{key.replace('_', '-')}-{KIND[kind].lower()}.pdf"
    base = folder / filename.removesuffix(".pdf")
    scratch = base
    scratch.mkdir(exist_ok=True)
    cache = CacheStore(_configuration(summary))
    order = sector_order(frame)
    sector_rank = {sector: i for i, (sector, _) in enumerate(order, 1)}
    frame = frame.assign(sector_rank=frame["sector"].map(sector_rank)).sort_values(
        ["sector_rank", "market_cap", "symbol"], ascending=[True, False, True], na_position="last")
    rows = frame.to_dict("records")
    by_sector = {sector: [] for sector, _ in order}
    for row in rows:
        item = replace(frozen_instrument(row, cache), name=row["name"], category=row["sector"])
        chart = (item, "daily")
        by_sector[row["sector"]].append(chart)
    plan, dividers = [], {}
    for sector, group in by_sector.items():
        dividers[sector] = len(plan) + 3
        plan.append(dict(category=sector, charts=[]))
        plan.extend(dict(category=sector, charts=group[i:i+4]) for i in range(0, len(group), 4))
    sessions = sorted({summary["sessions"][m] for m in markets})
    scope = all_rows.loc[all_rows["region"].eq(key) & all_rows["asset_type"].eq(kind)]
    currencies = set(scope["currency"].dropna()) | set(frame.get("size_currency", pd.Series(dtype=str)).dropna())
    meta = {"label": f"{region}  /  {KIND[kind]}", "session": " / ".join(sessions), "kind": kind,
            "outcomes": dict(Counter(scope["result"])),
            "unresolved_reasons": dict(Counter(scope.loc[scope["result"].eq("unresolved"), "reason"])),
            "setups": dict(Counter(frame["setup"])), "benchmarks": {m: summary["benchmarks"][m] for m in markets},
            "fx_days": {c: r["date"] for c, r in summary["fx"].items() if c in currencies and r["date"]},
            "size_missing": int(frame["market_cap"].isna().sum()), "sector_missing": int(frame["sector"].eq("Unclassified").sum())}
    fonts = Path(get_data_path()) / "fonts/ttf"
    registerFont(TTFont("Stage2Sans", fonts / "DejaVuSans.ttf"))
    registerFont(TTFont("Stage2Bold", fonts / "DejaVuSans-Bold.ttf"))
    front = scratch / "front.pdf"
    canvas = Canvas(str(front), pagesize=SIZE)
    canvas.setTitle(f"Martin Luk screener  |  {meta['label']}  |  {meta['session']}")
    _cover(canvas, meta, order, dividers)
    _method(canvas, meta, summary["profile"])
    for rank, (sector, count) in enumerate(order, 1):
        setup_counts = Counter(frame.loc[frame["sector"].eq(sector), "setup"])
        _divider(canvas, dividers[sector], rank, sector, count, meta["label"], setup_counts)
    canvas.save()
    args = [(row, summary, scratch / f"{i:04}.pdf") for i, row in enumerate(rows, 1)]
    print(f"{meta['label']}: rendering {len(rows)} charts in {len(order)} sector groups", flush=True)
    individuals = []
    for i, chart in enumerate(executor.map(_render_chart, args), 1):
        individuals.append(chart)
        if i % 25 == 0 or i == len(args):
            print(f"{meta['label']}: {i}/{len(args)} charts", flush=True)
    by_symbol = {row["symbol"]: path for row, path in zip(rows, individuals)}
    cover = PdfReader(front)
    writer = PdfWriter()
    writer.add_metadata(dict(cover.metadata))
    writer.add_page(cover.pages[0])
    writer.add_page(cover.pages[1])
    writer.add_outline_item("Screen overview", 0)
    writer.add_outline_item("Methodology and coverage", 1)
    blank = iter(cover.pages[2:])
    outline = None
    for index, entry in enumerate(plan, 2):
        if entry["charts"]:
            _chart_sheet(writer, [by_symbol[item.symbol] for item, _ in entry["charts"]])
            for item, _ in entry["charts"]:
                writer.add_outline_item(item.symbol, index, parent=outline)
        else:
            writer.add_page(next(blank))
            outline = writer.add_outline_item(entry["category"], index)
    writer.compress_identical_objects()
    finished = scratch / "final.pdf"
    writer.write(finished)
    checked = {"region": key, "kind": kind, **meta,
               **_verify(finished, plan, {row["symbol"]: row for row in rows})}
    checked["file"] = filename
    copy_artifact(finished, folder / filename)
    atomic_json(checks / f"{key}-{kind}.json", checked)
    return checked


def build(run, destination, checks, workers, *, refresh_metadata=False):
    technical = json.loads((run / "technical_run.json").read_bytes())
    read = {"dtype": {"symbol": str}, "keep_default_na": False, "na_values": [""]}
    results = pd.read_csv(run / "results.csv", **read)
    matches = pd.read_csv(run / "technical_matches.csv", **read)
    if set(matches["symbol"]) != set(results.loc[results["result"].eq("passed"), "symbol"]) or matches["symbol"].duplicated().any():
        raise ValueError("Saved screening matches do not agree with the full disposition list")
    destination.mkdir(parents=True, exist_ok=True)
    checks.mkdir(parents=True, exist_ok=True)
    for m, benchmark in technical["benchmarks"].items():
        if benchmark["result"] != "available":
            raise ValueError(f"Unresolved cached benchmark for {m}")
    if (run / "qualified.csv").exists() and not refresh_metadata:
        rows = pd.read_csv(run / "qualified.csv", **read)
        if set(rows["symbol"]) != set(matches["symbol"]) or rows["symbol"].duplicated().any():
            raise ValueError("Saved enriched matches differ from the technical matches")
        metadata = json.loads((run / "metadata_sources.json").read_bytes())
    else:
        rows, metadata = enrich(matches, technical, CacheStore(_configuration(technical)))
        atomic_csv(rows, run / "qualified.csv", index=False)
        atomic_json(run / "metadata_sources.json", metadata)
    reviewed_path = run / "inputs" / "reviewed_industries.json"
    reviewed = json.loads(reviewed_path.read_bytes()) if reviewed_path.exists() else {}
    industry_labels = industry_headings(rows, technical["as_of"], reviewed)
    industry_path = run / "industry_headings.json"
    atomic_json(industry_path, industry_labels)
    rows["industry"] = rows["symbol"].map({s: details["display"] for s, details in industry_labels.items()})
    print(f"{len(rows)} qualified listings; metadata frozen", flush=True)
    reports, skipped = [], []
    with ProcessPoolExecutor(max_workers=workers) as executor:
        for key in REGIONS:
            for kind in KIND:
                subset = rows.loc[rows["region"].eq(key) & rows["asset_type"].eq(kind)]
                if subset.empty:
                    skipped.append({"region": key, "kind": kind})
                    continue
                reports.append(_make_book(destination, checks, key, kind, subset, results, technical, executor))
    atomic_json(run / "books.json", {"reports": reports, "skipped": skipped, "metadata_sources": metadata,
                                   "industry_headings_sha256": sha256(industry_path),
                                   "technical_run_sha256": sha256(run / "technical_run.json"),
                                   "qualified_sha256": sha256(run / "qualified.csv")})
    print(f"{len(reports)} books verified, {len(skipped)} empty groups skipped", flush=True)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--checks-dir", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--refresh-metadata", action="store_true")
    args = parser.parse_args()
    build(project_output(args.run_dir / "books.json").parent, project_output(args.work_dir / "report.pdf").parent,
          project_output(args.checks_dir / "result.json").parent, args.workers,
          refresh_metadata=args.refresh_metadata)


if __name__ == "__main__":
    main()
