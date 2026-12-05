"""Render researched chart books using the original, isolated PDF chart forms."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from collections import Counter
from datetime import date
from pathlib import Path
from statistics import median
from xml.sax.saxutils import escape

from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject
from reportlab.lib.colors import HexColor
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph

from ..utils import atomic_json
from .pullback_research import score_records, theme_key

W, H = 1190.551, 841.8898
M, GAP = 43, 19
CW = (W - 2 * M - GAP) / 2
CH = 344
BG, PANEL, INK, MUTED, MINT, LINE = ("#12191c", "#0e1215", "#ebf2f2", "#a7b8bc", "#80dcc4", "#334448")


def money(value):
    if value is None:
        return "n/a"
    return f"{value:,.2f}"


def compact(value):
    if value is None:
        return "n/a"
    for scale, unit in ((1e12, "T"), (1e9, "B"), (1e6, "M")):
        if abs(value) >= scale:
            return f"{value / scale:.1f}{unit}"
    return f"{value:,.0f}"


def safe(text):
    return escape(str(text).replace("\u2011", "-").replace("\u2013", "-").replace("\u2014", " - "))


def source_name(source):
    return source.get("author") or source["label"].split(" | ", 1)[0]


def source_link(source, label):
    return f'<a href="{safe(source["url"])}" color="{MINT}">{safe(label)}</a>'


class Book:
    def __init__(self, source, manifest, records, top, editorial, selected=False):
        self.source = source
        self.manifest = manifest
        self.records = {s["symbol"]: s for s in records}
        self.top = top
        self.editorial = editorial
        self.selected = selected
        self.allowed = {s["symbol"] for s in top} if selected else set(self.records)
        self.buffer = io.BytesIO()
        self.c = canvas.Canvas(self.buffer, pagesize=(W, H), pageCompression=1)
        self.c.setTitle(
            f"Rising SMA pullbacks | Top {len(top)}"
            if selected
            else "Rising SMA pullbacks | Research edition"
        )
        self.c.setAuthor("Investment analysis | 16 November 2026")
        self.pages = []
        self.symbol_pages = {}
        self.source_forms = {}
        self.used_refs = set()
        self.minimum_body_font = 100
        for group in manifest["groups"]:
            counts = Counter()
            for s in group["stocks"]:
                page = s["chart_page"]
                counts[page] += 1
                name = f"/Chart{counts[page]}"
                form = source.pages[page - 1]["/Resources"]["/XObject"][name]
                if form["/Subtype"] != "/Form":
                    raise ValueError("Expected vector chart form")
                self.source_forms[s["symbol"]] = (form, page, name)

    def text(self, text, x, y, size=11, color=INK, bold=False):
        self.c.setFont("Bold" if bold else "Body", size)
        self.c.setFillColor(HexColor(color))
        self.c.drawString(x, y, str(text))

    def para(self, text, x, top, width, size=12, leading=None, color=INK, bottom=40):
        p = Paragraph(
            text,
            ParagraphStyle(
                "p",
                fontName="Body",
                fontSize=size,
                leading=leading or size * 1.35,
                textColor=HexColor(color),
                splitLongWords=True,
            ),
        )
        _, height = p.wrap(width, H)
        if top - height < bottom:
            raise ValueError(f"Overflow page {len(self.pages)}: {top - height:.1f} < {bottom}: {text[:80]}")
        p.drawOn(self.c, x, top - height)
        self.minimum_body_font = min(self.minimum_body_font, size)
        return top - height

    def refs(self, keys):
        keys = list(dict.fromkeys(keys))
        self.used_refs.update(keys)
        sources = [self.editorial["sources"][key] for key in keys]
        names = Counter(source_name(source) for source in sources)
        links = []
        for source in sources:
            label = source_name(source)
            if names[label] > 1:
                published = date.fromisoformat(source["date"])
                label += f" ({published:%b} {published.day})"
            links.append(source_link(source, label.replace(" ", "\u00a0")))
        return " · ".join(links)

    def panel(self, x, y, width, height):
        self.c.setFillColor(HexColor(PANEL))
        self.c.setStrokeColor(HexColor(LINE))
        self.c.roundRect(x, y, width, height, 7, fill=1, stroke=1)

    def page(self, title, subtitle, kind):
        if self.pages:
            self.c.showPage()
        self.pages.append(dict(kind=kind, title=title, charts=[]))
        self.c.setFillColor(HexColor(BG))
        self.c.rect(0, 0, W, H, stroke=0, fill=1)
        self.text(title, M, H - 43, 21, MINT, True)
        self.text(subtitle, M, H - 63, 10, MUTED)
        self.c.setStrokeColor(HexColor(LINE))
        self.c.line(M, 34, W - M, 34)
        self.text(
            "AS OF 16 NOV 2026  |  PRICES 13 NOV  |  OUTLOOK 16-20 NOV  |  SCORE IS NOT A PROBABILITY",
            M,
            20,
            8,
            MUTED,
        )
        self.c.setFont("Body", 9)
        self.c.drawRightString(W - M, 20, str(len(self.pages)))

    def intro(self):
        count = len(self.allowed)
        self.page(
            "Rising SMA pullbacks",
            f"RESEARCH EDITION  /  TOP {len(self.top)} ENTRY WATCHLIST"
            if self.selected
            else "RESEARCH EDITION  /  COMPLETE SCREEN",
            "cover",
        )
        self.text(str(count), M, 650, 76, MINT, True)
        self.text(
            "selected listings" if self.selected else "screened listings, individually graded",
            M + 155,
            659,
            25,
        )
        self.text("Week of 16-20 November 2026", M + 155, 626, 19, MUTED)
        left = M
        right = M + CW + GAP
        self.panel(left, 295, CW, 279)
        self.panel(right, 295, CW, 279)
        y = self.para("<b>The trade thesis</b>", left + 20, 553, CW - 40, 17)
        y = self.para(
            "Recent readings favor established cash flows, healthcare value, trusted financial data and selected consumer recoveries. The ranking rewards an orderly technical setup plus identifiable operating evidence. These are possible explanations for buying interest, not proof of the cause of each price move. "
            + self.refs(["C1", "C2", "G2"]),
            left + 20,
            y - 14,
            CW - 40,
            13,
        )
        self.para(
            "A stronger dollar and rising discount rates can interrupt that rotation. Expect dispersion and event-driven gaps; a rising 10-day average alone is not enough. "
            + self.refs(["M1", "E1"]),
            left + 20,
            y - 15,
            CW - 40,
            13,
        )
        y = self.para("<b>How to use the ranking</b>", right + 20, 553, CW - 40, 17)
        y = self.para(
            "Ranks compare the relative likelihood of a higher local-market close on Nov 20 versus Nov 13, with preference for trades that confirm support. Scores are a transparent, subjective 0-100 rubric; they are not calibrated win probabilities or promised returns.",
            right + 20,
            y - 14,
            CW - 40,
            13,
        )
        self.para(
            "Use the 10-day average as a hold/reclaim checkpoint, the prior five-session high as breakout confirmation, and a daily close below the 20-day average as thesis invalidation. Levels are from Nov 13 and must be refreshed as trading unfolds.",
            right + 20,
            y - 15,
            CW - 40,
            13,
        )
        y = self.para("<b>Three calendar checkpoints</b>", M, 263, W - 2 * M, 17)
        y = self.para(
            "Nov 17: US retail sales, 08:30 ET / 21:30 HKT. "
            + self.refs(["E2"])
            + " &nbsp; Nov 17: Nvidia results after the US close, call 14:00 PT / Nov 18 06:00 HKT. "
            + self.refs(["E3"])
            + "<br/>Nov 18: FOMC minutes, 14:00 ET / Nov 19 03:00 HKT. "
            + self.refs(["E1"]),
            M,
            y - 12,
            W - 2 * M,
            13,
        )
        y = self.para(
            "Lok 11/13 美股日報：報告描述資金輪動至公用事業、醫療保健及必需消費，並提及美債殖利率上升；單日板塊漲跌與相對強勢須分開判讀。 "
            + self.refs(["L1"]),
            M,
            y - 15,
            W - 2 * M,
            12,
        )
        y = self.para(
            f"Source window: Nov 2-16, with older issuer releases clearly dated where they corroborate recent readings. All 640 original price histories match the saved chart checksums. The top {len(self.top)} are all US listings because this archive supplies stronger issuer evidence there; this is a coverage-sensitive watchlist, not a diversified portfolio.",
            M,
            y - 15,
            W - 2 * M,
            11,
            color=MUTED,
        )
        if len(self.top) > 20:
            cutoff_score = self.top[-1]["score"]
            tied = [stock for stock in self.top if stock["score"] == cutoff_score]
            self.para(
                f"Ranks {tied[0]['rank']}-{tied[-1]['rank']} share a score of {cutoff_score}. "
                "Their order follows the existing evidence, liquidity and ticker tie-breaks. "
                "The added candidates include more limited or thematic evidence, as shown in the ranking tables.",
                M,
                y - 12,
                W - 2 * M,
                11,
                color=MUTED,
            )

    def rankings(self):
        for start in range(0, len(self.top), 10):
            self.page(
                f"Top {len(self.top)} | ranks {start + 1}-{min(start + 10, len(self.top))}",
                "Higher score = stronger relative upside case and entry quality  |  All levels USD  |  Equal scores are effectively tied",
                "ranking",
            )
            xs = [M + 10, M + 48, M + 130, M + 220, M + 325, M + 435, M + 558, M + 677]
            heads = [
                "Rank",
                "Ticker",
                "Grade / score",
                "Close",
                "10-day",
                "5-day high",
                "20-day",
                "Coming-week setup / evidence",
            ]
            for x, label in zip(xs, heads):
                self.text(label, x, 740, 10, MINT, True)
            for i, s in enumerate(self.top[start : start + 10]):
                y = 713 - i * 59
                m = s["metrics"]
                if i % 2 == 0:
                    self.c.setFillColor(HexColor(PANEL))
                    self.c.rect(M, y - 37, W - 2 * M, 56, fill=1, stroke=0)
                vals = [
                    str(s["rank"]),
                    s["symbol"],
                    f"{s['grade']} / {s['score']}",
                    money(m["close"]),
                    money(m["sma_10"]),
                    money(m["high_5"]),
                    money(m["sma_20"]),
                ]
                for x, label in zip(xs, vals):
                    self.text(label, x, y, 12, MINT if x == xs[1] else INK, x == xs[1])
                self.para(
                    safe(s["bias"])
                    + '<br/><font color="'
                    + MUTED
                    + '">'
                    + safe(s["confidence"])
                    + " "
                    + self.refs(s["refs"])
                    + "</font>",
                    xs[-1],
                    y + 9,
                    W - M - xs[-1] - 8,
                    10.5,
                    bottom=70,
                )
                self.text(s["company"][:64], xs[1], y - 21, 8.5, MUTED)
            self.para(
                "Entry watch = hold or regain the 10-day average, then confirm demand; a close above the five-session high strengthens continuation. A daily close below the 20-day average invalidates this setup. These are decision levels, not automatic orders or guaranteed stop fills. Small score differences are not meaningful.",
                M,
                111,
                W - 2 * M,
                11,
                color=MUTED,
            )

    def methodology(self):
        self.page(
            "Method, evidence and limits",
            "A reproducible score, with explicit uncertainty in the qualitative inputs",
            "method",
        )
        sections = [
            (
                "What the screen establishes",
                "The original Nov 16 book contains 640 listings: 329 US, 46 Hong Kong and 265 mainland China, in 88 original category/part groups. The screen captures rising short moving averages and pullbacks near the 10-day average. Some prices remain below the 200-day average: these are recoveries, not established long-term uptrends. Charts are reused as original vector forms; none were regenerated.",
            ),
            (
                "Score components | maximum 100",
                "Trend 25: price above 50-day/200-day averages (6 each), 20-day above 50-day (6), 50-day above 200-day (4), price above weekly 20-day (3). Pullback 15: absolute 10-day gap at most 1%/2%/larger earns 6/4/2; RSI 50-68 earns 9, 45-72 earns 6, remaining RSI up to 78 earns 3, otherwise 0. Momentum 10: five-session return 0-5% earns 6, -2% to +10% earns 3, otherwise 0; at least 13 green candles earns 4, otherwise 2.",
            ),
            (
                "Liquidity, evidence and theme",
                "Liquidity 10: 20-day average USD turnover at least $25m/$5m/$1m earns 6/4/2; latest volume versus 50-day mean at 0.7-1.8x earns 4, 0.4-2.5x earns 2. Evidence 0-25: analyst-assigned for relevance, recency and corroboration (19-25 issuer-checked, 12-18 archive thesis, lower = weak/thematic). Theme fit 0-15 is analyst-assigned (4-12 used); non-US fit is reduced by 4, floor 2, for weaker direct mapping. This creates a deliberate coverage bias, not an objective market forecast.",
            ),
            (
                "Penalties, grades and ties",
                "Subtract event/issuer penalties, plus 8/5/2 for ATR above 8%/6%/5% of price; turnover below $1m loses 4; funds/SPAC group loses 5 without holdings/NAV verification. Evidence at most 8 caps score at 69. Grades: A >=85, A- >=80, B+ >=75, B >=68, C+ >=60, C >=50, D below 50. Ties use evidence, USD turnover, then symbol. No backtest or calibrated probability model was applied.",
            ),
            (
                "Archive coverage and attribution",
                "Searched recent exports across tech_investment_tweets, tech_investment_2_tweets, macro_investment_tweets, general_substack, Citrini_substack, Gaetano_substack, feedly, lok_patreon, SemiAnalysis_substack, reddit and startup_tweets; reviewed selected relevant passages. Reposts are not independent corroboration. Partial captures, previews and unresolved quotes remain labeled; inaccessible text was not inferred. No reviewed issuer catalyst means insufficient evidence, not evidence of a weak business.",
            ),
            (
                "Trading interpretation",
                "Outlooks are conditional scenarios for Nov 16-20, not directional certainties. Dates and prices stop at the stated cutoff. ATR is the mean of the last 14 true ranges; high/low levels use adjusted saved bars. Earnings schedules were not exhaustively cleared for 640 issuers. Provider market cap and P/E/P/S are retained for reference, with ADR/unit inconsistencies possible; valuation ratios do not enter the score. The selected names share exposure to financial data/payments, healthcare, staples and software.",
            ),
        ]
        for col in range(2):
            y = 741
            x = M + col * (CW + GAP)
            for title, body in sections[col * 3 : col * 3 + 3]:
                y = self.para("<b>" + safe(title) + "</b>", x, y, CW, 15)
                y = self.para(safe(body), x, y - 10, CW, 11.5) - 24

    def category(self, group, stocks):
        self.page(
            group["region"],
            f"CATEGORY OVERVIEW  |  Original part {group['part']}/{group['parts']}  |  "
            + str(len(stocks))
            + " listings in this section",
            "category",
        )
        y = self.para(safe(group["topic"]), M, 690, W - 2 * M, 34, leading=42)
        theme = self.editorial["themes"][theme_key(group["topic"])]
        y = self.para(
            "<b>Why the group may be attracting buyers</b><br/>"
            + safe(theme["why"])
            + " "
            + self.refs([k for k in theme["refs"] if k != "L1"]),
            M,
            y - 31,
            W - 2 * M,
            15,
            leading=21,
        )
        if group["region"] != "US LISTINGS":
            y = self.para(
                "Regional caveat: the archive is US-heavy. This is indirect industry context, not confirmation of local issuer orders, policy benefits or earnings. Confirm exchange announcements, local breadth and liquidity before using a US thematic read-through.",
                M,
                y - 18,
                W - 2 * M,
                13,
                color=MUTED,
            )
        y = self.para(
            "<b>16-20 November outlook</b><br/>" + safe(theme["week"]), M, y - 23, W - 2 * M, 15, leading=21
        )
        if "L1" in theme["refs"]:
            y = self.para(
                "Lok 11/13 美股日報：防禦板塊輪動與殖利率上升同時存在；需觀察資金是否延續流入，不能把相對強勢當作下週必升。 "
                + self.refs(["L1"]),
                M,
                y - 17,
                W - 2 * M,
                12,
            )
        returns = [s["metrics"]["return_5"] for s in stocks if "return_5" in s["metrics"]]
        med = f"{median(returns):+.1f}%" if returns else "unavailable"
        above = sum(s["metrics"]["close"] > s["metrics"].get("sma_200", float("inf")) for s in stocks)
        y = self.para(
            f"<b>Section snapshot</b> &nbsp; Median five-session return {med} &nbsp; | &nbsp; {above}/{len(stocks)} above the 200-day average",
            M,
            y - 27,
            W - 2 * M,
            13,
        )
        listings = " &nbsp; | &nbsp; ".join(
            f"<b>{safe(s['symbol'])}</b> {s['grade']} ({s['score']})" for s in stocks
        )
        self.para(listings, M, y - 17, W - 2 * M, 12, color=MUTED)

    def card(self, s, x, y):
        self.panel(x, y, CW, CH)
        title = f"{s['symbol']}  |  {s['company']}"
        size = 12.5
        while pdfmetrics.stringWidth(title, "Body", size) > CW - 24:
            size -= 0.25
        self.text(title, x + 12, y + CH - 20, size, INK)
        meta = f"Cap ${compact(s['cap_usd'])}  |  P/E {money(s['pe'])}  |  P/S {money(s['ps'])}  |  {s['green_candles']} green  |  10-day gap {s['gap_10ma_pct']:+.2f}%"
        self.text(meta, x + 12, y + CH - 36, 8.5, MUTED)
        form, source_page, name = self.source_forms[s["symbol"]]
        scale = (CW - 10) / float(form["/BBox"][2])
        self.pages[-1]["charts"].append(
            dict(
                symbol=s["symbol"],
                x=x + 5,
                y=y + 15.24,
                scale=scale,
                source_page=source_page,
                form=name,
                sha256=hashlib.sha256(form.get_data()).hexdigest(),
            )
        )
        self.symbol_pages[s["symbol"]] = len(self.pages)

    def note(self, s, x, top, width, height, compact_note=False, short_plan=False):
        m = s["metrics"]
        bottom = top - height
        size = 10.5 if compact_note else 12
        leading = 13.1 if compact_note else 16.2
        if s["rank"] is None:
            self.para(f"<b>{safe(s['symbol'])} | Unrated</b><br/>{safe(s['ranking_reason'])}",
                      x, top, width, size, leading, bottom=bottom)
            return
        title = f'<b>{safe(s["symbol"])}  |  {s["grade"]}  {s["score"]}/100  |  #{s["rank"]}</b> <font color="{MUTED}">{safe(s["bias"])}</font>'
        y = self.para(title, x, top, width, size, leading, bottom=bottom)
        y = self.para(
            "<b>Driver:</b> " + safe(s["why"]) + " " + self.refs(s["refs"]),
            x,
            y - 4,
            width,
            size,
            leading,
            bottom=bottom,
        )
        direction = "Hold" if m["close"] >= m["sma_10"] else "Reclaim"
        caution = (
            "range favored"
            if s["score"] < 60
            else "pause risk"
            if m["rsi_14"] >= 72
            else "conditional continuation"
        )
        trend = "above" if m["close"] > m.get("sma_200", float("inf")) else "below"
        if compact_note or short_plan:
            plan = f"<b>Week:</b> {direction} {money(m['sma_10'])}; above {money(m['high_5'])} confirms demand. Close below {money(m['sma_20'])} invalidates. RSI {m['rsi_14']:.0f}; {caution}."
        else:
            plan = f"<b>Technical / week:</b> Five-session return {m['return_5']:+.1f}%; RSI {m['rsi_14']:.0f}; price {trend} the 200-day average. {direction} the 10-day average at {money(m['sma_10'])}; a daily close above the prior five-session high {money(m['high_5'])} strengthens continuation. A daily close below the 20-day average {money(m['sma_20'])} invalidates the setup. Bias: {caution}."
        y = self.para(plan, x, y - 4, width, size, leading, bottom=bottom)
        self.para(
            "<b>Risk:</b> " + safe(s["risk"]), x, y - 4, width, size, leading, color=MUTED, bottom=bottom
        )

    def chart_page(self, group, stocks, short_plans=()):
        if group is None:
            first, last = stocks[0]["rank"], stocks[-1]["rank"]
            title = f"Charts | ranks {first}-{last}" if first != last else f"Chart | rank {first}"
            subtitle = "Levels in listing currency  |  Evidence links open original sources"
        else:
            title = group["topic"]
            subtitle = (
                f"{group['region']}  |  Original part {group['part']}/{group['parts']}"
                "  |  Levels in listing currency  |  Evidence links open original sources"
            )
        self.page(title, subtitle, "charts")
        right = M + CW + GAP
        if len(stocks) == 3:
            for s, (x, y) in zip(stocks, [(M, 409), (right, 409), (M, 50)]):
                self.card(s, x, y)
            self.panel(right, 50, CW, 344)
            self.text("DRIVERS, NEXT WEEK & INVALIDATION", right + 14, 374, 10, MINT, True)
            for i, s in enumerate(stocks):
                self.note(s, right + 14, 358 - i * 100, CW - 28, 96, True)
                if i < 2:
                    self.c.setStrokeColor(HexColor(LINE))
                    self.c.line(right + 14, 262 - i * 100, W - M - 14, 262 - i * 100)
        elif len(stocks) == 2:
            for s, x in zip(stocks, [M, right]):
                self.card(s, x, 409)
                self.panel(x, 50, CW, 344)
                self.note(s, x + 18, 371, CW - 36, 300, short_plan=s["symbol"] in short_plans)
        else:
            s = stocks[0]
            self.card(s, M, 409)
            self.panel(right, 409, CW, 344)
            self.note(s, right + 18, 731, CW - 36, 300, short_plan=s["symbol"] in short_plans)
            self.panel(M, 109, W - 2 * M, 260)
            y = self.para("<b>Execution and scenario checks</b>", M + 20, 346, W - 2 * M - 40, 16)
            y = self.para(
                "Continuation: price holds or regains the 10-day average and buyers absorb pullbacks; a close through the five-session high improves confirmation. Range: price remains between these checkpoints, so wait for direction. Failure: a daily close beneath the 20-day average weakens this specific setup and calls for reassessment.",
                M + 20,
                y - 14,
                W - 2 * M - 40,
                14,
            )
            self.para(
                "Use current spreads, volume and any new issuer announcement before entry. Avoid chasing a gap far above the planned level; the next several weeks can differ from this five-session outlook. Refresh the moving averages after every close. An overnight gap can pass the invalidation level without an executable fill at that price.",
                M + 20,
                y - 17,
                W - 2 * M - 40,
                13,
                color=MUTED,
            )

    def sources(self):
        refs = [source for key, source in self.editorial["sources"].items() if key in self.used_refs]
        for offset in range(0, len(refs), 12):
            self.page(
                "Source ledger",
                "Links identify the author or publisher  |  Publication date shown unless the entry says capture/check date",
                "sources",
            )
            for j, v in enumerate(refs[offset : offset + 12]):
                col = j // 6
                row = j % 6
                x = M + col * (CW + GAP)
                y = 738 - row * 108
                title = v["label"].partition(" | ")[2]
                label = f"{source_name(v)} | {title}" if title else source_name(v)
                self.para(source_link(v, label) + " &nbsp; " + safe(v["date"]), x, y, CW, 12)
                self.para(safe(v["status"]), x, y - 24, CW, 10.5, color=MUTED)
                local = (
                    Path(v["file"]).parent.name
                    if v.get("file")
                    else "Web cross-check: issuer / official calendar"
                )
                self.para(
                    safe(local),
                    x,
                    y - 55,
                    CW,
                    10,
                )
                if v.get("file"):
                    self.para(
                        '<a href="'
                        + safe(Path(v["file"]).as_uri())
                        + '" color="'
                        + MUTED
                        + '">Open local archive export</a>',
                        x,
                        y - 75,
                        CW,
                        9,
                    )

    def grouped_charts(self):
        for group in self.manifest["groups"]:
            stocks = [self.records[s["symbol"]] for s in group["stocks"] if s["symbol"] in self.allowed]
            if not stocks:
                continue
            if self.selected:
                batches = [stocks[i : i + 3] for i in range(0, len(stocks), 3)]
            else:
                batches = []
                for s in stocks:
                    if not batches or batches[-1][0]["chart_page"] != s["chart_page"]:
                        batches.append([])
                    batches[-1].append(s)
            yield group, stocks, batches

    def build(self, destination, audit_path, rank_order=False):
        if rank_order and not self.selected:
            raise ValueError("Rank order applies to the selected book")
        self.intro()
        self.rankings()
        self.methodology()
        if rank_order:
            # Preserve the wording used for each stock in the grouped edition.
            short_plans = {
                stock["symbol"]
                for _, _, batches in self.grouped_charts()
                for batch in batches
                if len(batch) == 3
                for stock in batch
            }
            for offset in range(0, len(self.top), 2):
                self.chart_page(None, self.top[offset : offset + 2], short_plans)
        else:
            for group, stocks, batches in self.grouped_charts():
                self.category(group, stocks)
                for batch in batches:
                    self.chart_page(group, batch)
        self.sources()
        self.c.save()
        overlay = PdfReader(self.buffer)
        writer = PdfWriter()
        if len(overlay.pages) != len(self.pages):
            raise ValueError("Page plan mismatch")
        for page, plan in zip(overlay.pages, self.pages):
            target = writer.add_page(page)
            resources = target["/Resources"]
            xobjects = resources.setdefault(NameObject("/XObject"), DictionaryObject())
            commands = []
            for i, placement in enumerate(plan["charts"]):
                form = self.source_forms[placement["symbol"]][0]
                name = NameObject(f"/ResearchChart{i + 1}")
                xobjects[name] = writer._add_object(form.clone(writer))
                commands.append(
                    f"q {placement['scale']:.10f} 0 0 {placement['scale']:.10f} {placement['x']:.6f} {placement['y']:.6f} cm {name} Do Q"
                )
            if commands:
                stream = DecodedStreamObject()
                stream.set_data(("\n" + "\n".join(commands) + "\n").encode())
                old = target.raw_get("/Contents")
                target[NameObject("/Contents")] = ArrayObject([old, writer._add_object(stream)])
        for s in self.top:
            writer.add_outline_item(
                f"#{s['rank']} {s['symbol']} | {s['grade']} {s['score']}", self.symbol_pages[s["symbol"]] - 1
            )
        for i, p in enumerate(self.pages):
            if p["kind"] == "category":
                writer.add_outline_item(p["title"] + " | " + self.pages[i + 1]["title"], i)
        writer.add_metadata(
            {
                "/Title": "Rising SMA pullbacks - "
                + (f"Top {len(self.top)}" if self.selected else "Annotated universe")
                + (" in rank order" if rank_order else ""),
                "/Author": "Investment Analysis",
                "/Subject": "Evidence-ranked scenarios for 16-20 November 2026; prices through 13 November",
            }
        )
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_suffix(".pdf.tmp")
        with temporary.open("wb") as handle:
            writer.write(handle)
        os.replace(temporary, destination)
        actual = PdfReader(destination)
        symbols = [s["symbol"] for p in self.pages for s in p["charts"]]
        if set(symbols) != self.allowed or len(symbols) != len(set(symbols)):
            raise ValueError("Chart universe mismatch")
        if rank_order and symbols != [s["symbol"] for s in sorted(self.top, key=lambda s: s["rank"])]:
            raise ValueError("Chart sequence does not match the ranking")
        for p, plan in zip(actual.pages, self.pages):
            forms = p["/Resources"].get("/XObject", {})
            if len(forms) != len(plan["charts"]):
                raise ValueError("Extraneous or missing chart form")
            for i, s in enumerate(plan["charts"]):
                if hashlib.sha256(forms[f"/ResearchChart{i + 1}"].get_data()).hexdigest() != s["sha256"]:
                    raise ValueError("Changed original chart stream")
        audit = dict(
            output=str(destination.resolve()),
            sha256=hashlib.sha256(destination.read_bytes()).hexdigest(),
            page_count=len(actual.pages),
            chart_count=len(symbols),
            chart_symbols=symbols,
            unique_chart_forms=True,
            original_chart_streams_exact=True,
            minimum_body_font=self.minimum_body_font,
            sources=sorted(self.used_refs),
            pages=self.pages,
        )
        atomic_json(audit_path, audit)
        print(json.dumps({k: v for k, v in audit.items() if k not in ("pages", "chart_symbols", "sources")}))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--data", type=Path, help="Screen data, required when computing ranks")
    parser.add_argument("--editorial", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--ranked-data", type=Path, help="Explicit ranked JSON input for replay or destination for computed ranks")
    parser.add_argument("--qa", type=Path, required=True)
    parser.add_argument("--top-count", type=int, default=20)
    parser.add_argument("--selected-only", action="store_true")
    parser.add_argument(
        "--rank-order",
        action="store_true",
        help="Use saved ranks and produce only the selected book in rank order",
    )
    args = parser.parse_args()
    if args.data is None and not args.rank_order:
        parser.error("--data is required when computing ranks")
    for name, path in [("Body", "Arial Unicode.ttf"), ("Bold", "Arial Bold.ttf")]:
        pdfmetrics.registerFont(TTFont(name, "/System/Library/Fonts/Supplemental/" + path))
    pdfmetrics.registerFontFamily("Body", normal="Body", bold="Bold", italic="Body", boldItalic="Bold")
    manifest = json.loads(args.manifest.read_text())
    ed = json.loads(args.editorial.read_text())
    rank_path = args.ranked_data or args.output / "ranked_tickers.json"
    if args.rank_order and args.ranked_data is None and not rank_path.exists():
        rank_path = args.editorial.with_name("ranked_tickers.json")
    if args.rank_order:
        records = json.loads(rank_path.read_text())["records"]
    else:
        records, top = score_records(json.loads(args.data.read_text()), ed, manifest_path=args.manifest)
    ranked = [stock for stock in records if stock["rank"] is not None]
    if not 1 <= args.top_count <= len(ranked):
        parser.error(f"--top-count must be between 1 and {len(ranked)}")
    if not args.rank_order:
        atomic_json(rank_path, {"records": records, "top20": [s["symbol"] for s in top]})
    top = sorted(ranked, key=lambda stock: stock["rank"])[: args.top_count]
    source = PdfReader(args.source)
    if hashlib.sha256(args.source.read_bytes()).hexdigest() != manifest["sha256"]:
        raise ValueError("Source PDF revision mismatch")
    suffix = "_rank_order" if args.rank_order else ""
    outputs = [(True, f"top{args.top_count}{suffix}")]
    if not (args.selected_only or args.rank_order):
        outputs.insert(0, (False, "annotated"))
    for selected, suffix in outputs:
        name = "2026-11-16_rising_sma_pullback_" + suffix
        Book(source, manifest, records, top, ed, selected).build(
            args.output / (name + ".pdf"), args.qa / (name + "_audit.json"), rank_order=args.rank_order
        )


if __name__ == "__main__":
    main()
