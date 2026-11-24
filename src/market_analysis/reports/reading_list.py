"""Render a ranked, source-linked reading list from an editorial JSON file.

Run with ``python -m market_analysis.reports.reading_list --source FILE --output FILE``.
The renderer uses no price downloads, chart generation or source ingestion.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Paragraph

from ..paths import project_output


NAVY = HexColor("#173249")
INK = HexColor("#243746")
MUTED = HexColor("#647585")
TEAL = HexColor("#087E8B")
RULE = HexColor("#D9E3E9")
PAGE_W, PAGE_H = A4
LEFT, RIGHT, BOTTOM = 43, 43, 46
WIDTH = PAGE_W - LEFT - RIGHT
GUTTER = 37


def register_fonts(font_dir: Path) -> None:
    for name, file in (
        ("Reading", "Arial.ttf"),
        ("ReadingBold", "Arial Bold.ttf"),
        ("ReadingCJK", "Arial Unicode.ttf"),
    ):
        pdfmetrics.registerFont(TTFont(name, str(font_dir / file)))
    pdfmetrics.registerFontFamily("Reading", normal="Reading", bold="ReadingBold")
    pdfmetrics.registerFontFamily("ReadingCJK", normal="ReadingCJK", bold="ReadingCJK")


def rich_text(value: str) -> str:
    """Escape editorial prose, preserve only bold, and add a CJK font fallback."""
    value = value.replace("\u2011", "-").replace("\u2013", "-").replace("\u2014", "-")
    value = escape(value).replace("&lt;b&gt;", "<b>").replace("&lt;/b&gt;", "</b>")
    return re.sub(
        r"([\u2e80-\u9fff\uf900-\ufaff\uff00-\uffef]+)",
        r'<font name="ReadingCJK">\1</font>',
        value,
    )


def styles() -> dict[str, ParagraphStyle]:
    common = dict(fontName="Reading", textColor=INK, fontSize=9.5, leading=13.0)
    defs = {
        "title": dict(fontName="ReadingBold", fontSize=24, leading=28, textColor=NAVY),
        "section": dict(fontName="ReadingBold", fontSize=17, leading=21, textColor=NAVY),
        "intro": dict(fontSize=10, leading=14, textColor=MUTED),
        "item_title": dict(fontName="ReadingBold", fontSize=11.4, leading=14.3, textColor=NAVY),
        "meta": dict(fontSize=8.0, leading=10.5, textColor=MUTED),
        "body": {},
        "status": dict(fontSize=8.4, leading=11.3, textColor=MUTED),
        "url": dict(fontSize=7.5, leading=9.5, textColor=TEAL, splitLongWords=True),
        "method": dict(fontSize=8.1, leading=11.2, textColor=MUTED),
    }
    return {k: ParagraphStyle(k, **(common | v)) for k, v in defs.items()}


def paragraph(text: str, style: ParagraphStyle, width: float, *, raw: bool = False):
    p = Paragraph(text if raw else rich_text(text), style)
    _, height = p.wrap(width, 10000)
    return p, height


def card(entry: dict, style: dict, *, external: bool = False):
    width = WIDTH - GUTTER
    link = quoteattr(entry["url"])
    title = f'<link href={link} color="#173249">{rich_text(entry["title"])}</link>'
    blocks = [(paragraph(title, style["item_title"], width, raw=True), 3)]
    meta = f'{entry["author"]} | {entry["date"]} | {entry["type"]}'
    blocks.append((paragraph(meta, style["meta"], width), 4))
    if entry.get("topic"):
        blocks.append((paragraph(entry["topic"], style["meta"], width), 6))
    chinese = entry.get("language") == "zh"
    facts_label = "數字與報導：" if chinese else "Reported data: "
    why_label = "閱讀價值：" if chinese else "Why it matters: "
    evidence_label = "證據界線：" if chinese else "Evidence limits: "
    blocks.append((paragraph(f"<b>{facts_label}</b>{entry['facts']}", style["body"], width), 4))
    blocks.append((paragraph(f"<b>{why_label}</b>{entry['why']}", style["body"], width), 4))
    if not external:
        blocks.append((paragraph(f"<b>{evidence_label}</b>{entry['status']}", style["status"], width), 5))
    url = f'<link href={link} color="#087E8B">{escape(entry["url"])}</link>'
    blocks.append((paragraph(url, style["url"], width, raw=True), 0))
    height = sum(p[1] + gap for p, gap in blocks) + 17
    return {"entry": entry, "blocks": blocks, "height": height, "external": external}


def render(source: Path, output: Path, font_dir: Path) -> dict:
    data = json.loads(source.read_text())
    for section in ("repo", "external"):
        entries = data[section]
        if [e["rank"] for e in entries] != list(range(1, len(entries) + 1)):
            raise ValueError(f"Nonconsecutive {section} ranks")
        for entry in entries:
            if not entry["url"].startswith("https://"):
                raise ValueError(f"Expected an original HTTPS URL: {entry['url']}")
    all_urls = [e["url"] for section in ("repo", "external") for e in data[section]]
    if len(all_urls) != len(set(all_urls)):
        raise ValueError("Duplicate recommended URLs")
    register_fonts(font_dir)
    style = styles()
    # Layout is calculated before drawing so headers can show each page's ranks.
    pages = []
    for section, external in (("repo", False), ("external", True)):
        cards = [card(e, style, external=external) for e in data[section]]
        page = None
        for item in cards:
            if page is None or page["used"] + item["height"] > page["capacity"]:
                first = not pages
                first_external = external and not any(p["section"] == "external" for p in pages)
                heading = []
                if first:
                    heading += [(data["title"], "title", 8), (data["subtitle"], "intro", 9),
                                (data["intro"], "intro", 16)]
                else:
                    heading += [("Outside the repository" if external else "From your repository", "section", 8)]
                    if first_external:
                        heading += [(data["external_intro"], "intro", 13)]
                heading_height = sum(paragraph(t, style[s], WIDTH)[1] + gap for t, s, gap in heading)
                page = {"section": section, "heading": heading, "cards": [], "used": 0,
                        "capacity": PAGE_H - 58 - BOTTOM - heading_height - 20}
                pages.append(page)
            if item["height"] > page["capacity"]:
                raise ValueError(f"Reading {item['entry']['rank']} exceeds a full page")
            page["cards"].append(item)
            page["used"] += item["height"]

    methods = [(paragraph(t, style["method"], WIDTH), 8) for t in data["methodology"]]
    methods_height = 34 + sum(p[1] + gap for p, gap in methods)
    last = pages[-1]
    if last["capacity"] - last["used"] < methods_height:
        pages.append({"section": "methods", "heading": [("Selection notes and coverage", "section", 15)],
                      "cards": [], "methods": methods})
    else:
        last["methods"] = methods

    output = project_output(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(output.name + ".tmp")
    c = Canvas(str(temporary), pagesize=A4, pageCompression=1)
    c.setTitle(data["title"] + " | " + data["subtitle"])
    c.setAuthor("Investment reading review")
    c.setSubject("Ranked repository readings and supplementary primary sources")
    for page_number, page in enumerate(pages, 1):
        c.setFillColor(TEAL)
        c.rect(LEFT, PAGE_H - 34, 24, 3, stroke=0, fill=1)
        c.setFont("ReadingBold", 7.5)
        c.setFillColor(MUTED)
        c.drawString(LEFT + 32, PAGE_H - 34, "MACRO + AI  /  WEEKLY READING LIST")
        c.setFont("Reading", 7.5)
        c.drawRightString(PAGE_W - RIGHT, PAGE_H - 34, data["as_of"])
        y = PAGE_H - 58
        for text, kind, gap in page["heading"]:
            p, h = paragraph(text, style[kind], WIDTH)
            p.drawOn(c, LEFT, y - h)
            y -= h + gap
        if page["cards"]:
            start, end = page["cards"][0]["entry"]["rank"], page["cards"][-1]["entry"]["rank"]
            c.setFont("ReadingBold", 8)
            c.setFillColor(TEAL)
            label = "EXTERNAL PRIORITY" if page["section"] == "external" else "REPOSITORY PRIORITY"
            ranks = f"{start:02d}" if start == end else f"{start:02d}-{end:02d}"
            c.drawString(LEFT, y - 8, f"{label}  {ranks}")
            y -= 20
        for item in page["cards"]:
            start_y = y
            rank = item["entry"]["rank"]
            c.bookmarkPage(f"{page['section']}-{rank}")
            c.addOutlineEntry(f"{page['section'].upper()} {rank}. {item['entry']['title']}",
                              f"{page['section']}-{rank}", level=0)
            c.setFont("ReadingBold", 19)
            c.setFillColor(TEAL)
            c.drawString(LEFT, y - 17, f"{rank:02d}")
            for (p, h), gap in item["blocks"]:
                p.drawOn(c, LEFT + GUTTER, y - h)
                y -= h + gap
            y = start_y - item["height"]
            c.setStrokeColor(RULE)
            c.setLineWidth(0.5)
            c.line(LEFT, y + 9, PAGE_W - RIGHT, y + 9)
        if page.get("methods"):
            if page["cards"]:
                y -= 9
                p, h = paragraph("Selection notes and coverage", style["section"], WIDTH)
                p.drawOn(c, LEFT, y - h)
                y -= h + 4
            for (p, h), gap in page["methods"]:
                p.drawOn(c, LEFT, y - h)
                y -= h + gap
        if y < BOTTOM - 1:
            raise ValueError(f"Page {page_number} extends into the footer: {y:.1f}")
        c.setStrokeColor(RULE)
        c.line(LEFT, 32, PAGE_W - RIGHT, 32)
        c.setFillColor(MUTED)
        c.setFont("Reading", 7.3)
        c.drawString(LEFT, 20, data.get("footer", "Original URLs linked in every reading"))
        c.drawRightString(PAGE_W - RIGHT, 20, f"{page_number} / {len(pages)}")
        c.showPage()
    c.save()
    temporary.replace(output)
    return {"output": str(output), "pages": len(pages), "repo": len(data["repo"]),
            "external": len(data["external"])}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--font-dir", type=Path, default=Path("/System/Library/Fonts/Supplemental"))
    args = parser.parse_args()
    print(json.dumps(render(args.source, args.output, args.font_dir)))


if __name__ == "__main__":
    main()
