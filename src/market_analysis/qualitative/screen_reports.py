"""Render the same reviewed screen findings in HTML and PDF."""

from base64 import b64encode
from html import escape
from io import BytesIO
from itertools import groupby
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from urllib.parse import quote, urlsplit

from pypdf import PdfReader

from ..utils import external_program
from .findings import findings_for_report
from .screen_snapshots import select_screen
from .store import digest

SCREEN_LABELS = {"ath": "All-time highs", "week": "52-week highs", "rising": "Rising moving averages"}


def report_data(conn, snapshot, screens, archive_review=None):
    report = select_screen(conn, snapshot, screens)
    if archive_review:
        from .archive_review import archive_screen_findings

        issuers = {stock["issuer_id"] for stock in report["listings"] if stock["issuer_id"]}
        findings = archive_screen_findings(conn, archive_review, issuers, report["research_cutoff"])
    else:
        findings = findings_for_report(conn, snapshot)
    for stock in report["listings"]:
        stock["findings"] = findings.get(stock["issuer_id"], [])
        stock["report_charts"] = [stock["charts"][run["id"]] for run in report["screens"]
                                  if stock["charts"].get(run["id"])]
    return report


def _title(data):
    return " + ".join(SCREEN_LABELS.get(r["id"], r["id"]) for r in data["screens"])


def _cash(cap):
    if cap is None:
        return "Unavailable"
    for amount, unit in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
        if cap >= amount:
            return f"${cap / amount:,.2f}{unit}"
    return f"${cap:,.0f}"


def _archive_link(root, destination, ref):
    link = ref.get("source_url")
    if link and urlsplit(link).scheme in {"http", "https"}:
        return link
    loc = ref["location"]
    path = (root / loc["path"]).resolve()
    if not path.is_relative_to(root.resolve()):
        return ""
    rel = os.path.relpath(path, destination.parent)
    position = f"#page={loc['page']}" if loc.get("page") else f"#L{loc['line']}" if loc.get("line") else ""
    return quote(rel) + position


def _citation(ref):
    loc = ref["location"]
    marker = f" · p. {loc['page']}" if loc.get("page") else f" · line {loc['line']}" if loc.get("line") else ""
    author = ref.get("author") or ref.get("publication_id")
    return f"{author} · {str(ref.get('publication_date') or 'undated')[:10]}{marker}"


def _findings_html(root, dest, findings):
    formatted = []
    for finding in findings:
        link = _archive_link(root, dest, finding)
        label = escape(_citation(finding))
        source = f'<a href="{escape(link, quote=True)}">{label}</a>' if link else label
        formatted.append(f"<li>{escape(finding['text'])}<small>{source}</small></li>")
    return f"<ul>{''.join(formatted)}</ul>" if formatted else ""


def _preferred_chart(stock):
    return next((panel for panel in stock["report_charts"] if panel.get("bounds")),
                next(iter(stock["report_charts"]), None))


def write_html(project, data, path):
    blocks = []
    line = ", ".join(f"{SCREEN_LABELS.get(run['id'],run['id'])} · {run['effective_date']}"
                     for run in data["screens"])
    with tempfile.TemporaryDirectory(prefix="screen-charts-") as directory:
        readers, renders = {}, {}
        for sector, group in groupby(data["listings"], key=lambda x: x["sector"]):
            blocks.append(f"<section><h2>{escape(sector)}</h2>")
            for rank, item in enumerate(group, 1):
                chart_markup = ""
                panel = _preferred_chart(item)
                if panel:
                    relative = os.path.relpath(project / panel["file"], path.parent)
                    href = f"{escape(quote(relative))}#page={panel['page']}"
                    with _chart_image(project, Path(directory), readers, renders, panel) as image:
                        encoded = BytesIO()
                        image.save(encoded, format="PNG")
                    alt = escape(f"{item['symbol']} price chart", quote=True)
                    payload = b64encode(encoded.getvalue()).decode("ascii")
                    chart_markup = f'<a href="{href}"><img alt="{alt}" loading="lazy" src="data:image/png;base64,{payload}"></a>'
                notes = _findings_html(project.parent, path, item["findings"])
                blocks.append(f"""<article><header><div><strong>{rank:02d} {escape(item['symbol'])}</strong>
                    <span>{escape(item['exchange'])} · {escape(item['name'])}</span></div>
                    <div>{_cash(item['market_cap_usd'])}<small>{escape(item['cap_source'])}</small></div></header>
                    <div class="detail">{chart_markup}{notes}</div></article>""")
            blocks.append("</section>")
    title = escape(_title(data))
    html = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{title}</title>
<style>
:root{{--text:#17302e;--dim:#4a6660;--sheet:#f5f8f7;--line:#cbd9d4}}
*{{box-sizing:border-box}}body{{margin:0;color:var(--text);background:var(--sheet);font:16px system-ui,sans-serif}}
main{{max-width:1200px;margin:auto;padding:3rem 1.4rem}}h1{{font-size:clamp(2rem,5vw,3.4rem);line-height:1.05;margin:0}}
h2{{font-size:1.3rem;margin:2rem 0 .7rem}}article{{background:white;border-top:1px solid var(--line);padding:.9rem 1rem}}
article header{{display:flex;justify-content:space-between;gap:1rem;margin-bottom:.65rem}}
.detail{{display:grid;grid-template-columns:1.35fr 1fr;gap:1rem;align-items:start}}
.detail img{{display:block;width:100%;height:auto}}
small,span{{display:block;color:var(--dim);margin-top:.2rem}}a{{color:#07685b;margin-right:.45rem}}
p{{color:var(--dim)}}ul{{padding-left:1.2rem;margin:.55rem 0 0}}li+li{{margin-top:.55rem}}
@media(max-width:650px){{.detail{{grid-template-columns:1fr}}}}
</style></head><body><main><h1>{title}</h1><p>{escape(line)} · {len(data['listings'])} listings</p>
<p>Research cutoff {escape(data['research_cutoff'])}</p>{''.join(blocks)}</main></body></html>"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(html)
            handle.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def _exact_chart_bounds(page, approximate):
    """Find a chart form's placed bounds in the archived composite chart page."""
    resources = page["/Resources"].get("/XObject")
    if not resources:
        return approximate
    resources = resources.get_object()
    candidates = []
    previous = None
    for operands, operator in page.get_contents().operations:
        if (operator == b"Do" and previous and re.fullmatch(r"/Chart\d+", str(operands[0]))
                and operands[0] in resources):
            form = resources[operands[0]].get_object()
            a, b, c, d, x, y = previous
            if "/BBox" in form and not (b or c) and a > 0 and d > 0:
                left, bottom, right, top = map(float, form["/BBox"])
                candidates.append((x + a * left, y + d * bottom, x + a * right, y + d * top))
        previous = tuple(map(float, operands)) if operator == b"cm" else None
    if not candidates:
        return approximate
    x0, y0, x1, y1 = approximate

    def overlap(box):
        left, bottom, right, top = box
        return max(0, min(x1, right) - max(x0, left)) * max(0, min(y1, top) - max(y0, bottom))

    box = max(candidates, key=overlap)
    return box if overlap(box) else approximate


def _chart_image(project, scratch, readers, renders, panel):
    from PIL import Image

    file = (project / panel["file"]).resolve()
    if not file.is_relative_to(project.resolve()):
        raise ValueError("Chart asset lies outside the project")
    if file not in readers:
        if panel.get("sha256") and digest(file.read_bytes()) != panel["sha256"]:
            raise ValueError(f"Chart source changed on disk: {file}")
        readers[file] = PdfReader(file)
    page_number = panel["page"]
    page = readers[file].pages[page_number - 1]
    bounds = page.mediabox
    key = file, page_number
    if key not in renders:
        target = scratch / f"chart-{len(renders):04d}"
        run = subprocess.run([external_program("pdftoppm"), "-f", str(page_number), "-l", str(page_number),
                              "-r", "115", "-png", "-singlefile", str(file), str(target)],
                             capture_output=True, text=True)
        if run.returncode:
            raise ValueError(f"Could not render PDF chart {file.name} page {page_number}: {run.stderr.strip()}")
        renders[key] = target.with_suffix(".png")
    hint = panel.get("bounds")
    x0, y0, x1, y1 = _exact_chart_bounds(page, hint) if hint else map(float, bounds)
    x0, x1 = x0 - float(bounds.left), x1 - float(bounds.left)
    y0, y1 = y0 - float(bounds.bottom), y1 - float(bounds.bottom)
    with Image.open(renders[key]) as image:
        width, height = image.size
        px, py = width / float(bounds.width), height / float(bounds.height)
        return image.crop((round(x0 * px), height - round(y1 * py), round(x1 * px), height - round(y0 * py)))


def write_pdf(project, data, path):
    from reportlab.lib.colors import HexColor
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Paragraph
    from reportlab.pdfgen.canvas import Canvas

    width, height = 935, 670
    stream = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024)
    canvas = Canvas(stream, pagesize=(width, height), pageCompression=1)
    canvas.setTitle(_title(data))
    ink, accent, dim = (HexColor(h) for h in ("#18342f", "#14695e", "#49665f"))
    text_style = ParagraphStyle("Finding", fontName="Helvetica", fontSize=10, leading=13, textColor=ink)
    source_style = ParagraphStyle("Source", fontName="Helvetica", fontSize=8, leading=10, textColor=accent)
    wide_font = Path("/System/Library/Fonts/Supplemental/Arial Unicode.ttf")
    if wide_font.is_file():
        pdfmetrics.registerFont(TTFont("Archive Unicode", wide_font))
        named_wide_font = "Archive Unicode"
    else:
        named_wide_font = "STSong-Light"
        pdfmetrics.registerFont(UnicodeCIDFont(named_wide_font))
    wide_text = ParagraphStyle("Finding Unicode", parent=text_style, fontName=named_wide_font, wordWrap="CJK")
    wide_source = ParagraphStyle("Source Unicode", parent=source_style, fontName=named_wide_font, wordWrap="CJK")
    page_count = 0
    readers, renders = {}, {}
    if not data["listings"]:
        canvas.setFont("Helvetica-Bold", 22)
        canvas.drawString(36, height - 54, "No listings match all selected screens")
        canvas.showPage()
        page_count += 1
    with tempfile.TemporaryDirectory(prefix="screen-charts-") as folder:
        for sector, group in groupby(data["listings"], key=lambda x: x["sector"]):
            stocks = list(group)
            for offset in range(0, len(stocks), 2):
                selected = stocks[offset:offset + 2]
                canvas.setFont("Helvetica-Bold", 20)
                canvas.setFillColor(ink)
                canvas.drawString(35, height - 38, sector)
                canvas.setFont("Helvetica", 9)
                canvas.setFillColor(dim)
                screen_dates = "  |  ".join(f"{SCREEN_LABELS.get(r['id'],r['id'])}  {r['effective_date']}"
                                           for r in data["screens"])
                canvas.drawString(36, height - 55, screen_dates)
                canvas.drawRightString(width - 36, height - 55, f"Research through {data['research_cutoff'][:16]} UTC")
                for index, stock in enumerate(selected):
                    top = 580 - index * 281
                    canvas.setFont("Helvetica-Bold", 13)
                    canvas.setFillColor(ink)
                    canvas.drawString(36, top + 17, f"{offset + index + 1:02d}   {stock['symbol']}   {stock['name']}")
                    canvas.setFont("Helvetica", 9)
                    canvas.drawRightString(width - 37, top + 17,
                                           f"{stock['exchange']}  ·  {_cash(stock['market_cap_usd'])}")
                    canvas.setStrokeColor(HexColor("#cbd9d4"))
                    canvas.line(36, top + 8, width - 36, top + 8)
                    panel = _preferred_chart(stock)
                    if panel:
                        with _chart_image(project, Path(folder), readers, renders, panel) as chart:
                            scale = min(468 / chart.width, 238 / chart.height)
                            canvas.drawImage(ImageReader(chart), 36, top - 245, chart.width * scale, chart.height * scale)
                    y = top - 4
                    for finding in stock["findings"]:
                        link = _archive_link(project.parent, path, finding)
                        label = escape(_citation(finding))
                        cite = Paragraph(f'<a href="{escape(link, quote=True)}">{label}</a>' if link else label,
                                         source_style if label.isascii() else wide_source)
                        body = Paragraph(escape(finding["text"]), text_style if finding["text"].isascii() else wide_text)
                        _, h_body = body.wrap(377, 250)
                        _, h_cite = cite.wrap(377, 100)
                        if y - h_body - h_cite < top - 240:
                            break
                        body.drawOn(canvas, 522, y - h_body)
                        cite.drawOn(canvas, 522, y - h_body - h_cite - 2)
                        y -= h_body + h_cite + 10
                page_count += 1
                canvas.showPage()
    canvas.save()
    stream.seek(0)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".screen-", suffix=".pdf", delete=False) as handle:
        temp_path = Path(handle.name)
        try:
            shutil.copyfileobj(stream, handle)
            handle.close()
            if len(PdfReader(temp_path).pages) != page_count:
                raise ValueError("Rendered page count does not match the screen report")
            os.replace(temp_path, path)
        finally:
            temp_path.unlink(missing_ok=True)
            stream.close()
