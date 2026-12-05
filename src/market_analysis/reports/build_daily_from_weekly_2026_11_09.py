"""November 9 daily report: prior daily layout, November 8 weekly evidence.

Reuses the weekly review's frozen metrics and existing black chart panels.
No market-data requests, cache updates, chart plotting, or new source fetching.
"""
from __future__ import annotations

import hashlib
import html
import json
import os
from pathlib import Path

from PIL import Image as PILImage
from pypdf import PdfReader
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    Image, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
)

from market_analysis.paths import PROJECT_DIR
from market_analysis.utils import atomic_json
from .weekly_cached_content_2026_11_08 import ref, p
from .build_weekly_cached_2026_11_08 import atomic_text, md_to_rich

WEEKLY = PROJECT_DIR / "output/runs/weekly/2026-11-08"
INPUT_PDF = PROJECT_DIR / "output/runs/published-sources/reports/weekly_watchlist_review_2026-11-08.pdf"
TEMPLATE_MD = PROJECT_DIR / "output/runs/published-sources/markdown/daily_market_report_2026-11-05.md"

DRIVERS = [
    p("**1. Positioning after the selloff.** Ren cites **$57B** of estimated leveraged-ETF selling and a **5% one-day reduction in hedge-fund net bets**. He says positioning may be nearer a bottom, while explicitly cautioning against an immediate Monday V-shaped recovery. These are the author's flow estimates and interpretation.", "flow"),
    p("**2. Permitting and financing.** Gaetano reports IREN's remaining FY27 capex of **$15B**, identified cash/committed funding/prepayments of **$9B**, and a **$6B financing target**. Its >$4B ARR deployment milestone moved from December to January, possibly February, for design/supplier reasons. Campaign proposals and implemented restrictions remain distinct.", "backlash"),
    p("**3. Rates and the next macro events.** Saved reports give October payrolls of **165K**, unemployment **4.1%** and wages **+3.1% YoY**. The Friday recap reports roughly **20bp** of extra December tightening priced. Zorg flags tariff exclusions on **Nov 9** and tool/rare-earth measures on **Nov 10**; Artin lists Tuesday CPI. The deadlines and rollover expectation are source-reported.", "jobs2", "weeklyflow", "trade_dates", "dates"),
    p("**作者技術框架：** 投資唔講廢話列標普指數支持為 **200SMA／7,240**、阻力為 **20EMA**；牛軍建倉強度 **3/10**、清倉強度 **5/10**。這些是作者評分，並非機率；7,240 為指數水平。", "lok"),
]

SECTORS = [
    (
        "1. AI compute / cloud",
        "NeoCloud median **−20.17%**, only **1/16 up** through Nov 5. IREN funding target **$6B**; CRWV bonds near **79.5 cents** in the cited report.",
        p("Citrini favors NVDA over AMD and ORCL over NBIS as relative value. Gaetano distinguishes live capacity, delayed delivery and financing. Tuesday's CRWV report is a source-listed catalyst.", "citrini", "backlash", "dates"),
    ),
    (
        "2. Power generation / solar",
        "Power Plant median **−18.41%** through Nov 5; FSLR **+12.25%** over that interval. Citrini's FSLR valuation snapshot: about **10× earnings**.",
        p("Citrini favors solar. CEG is listed for Monday before open, while the power discussion focuses on future construction permits. The weekly report does not quantify a CEG-specific benefit.", "citrini", "dates", "backlash"),
    ),
    (
        "3. Optics / photonics",
        "Optic median **−21.73%**, **0/16 up** through Nov 5. COHR's PhotonLink agreement totals **$20B over five years**, ramping in early 2028.",
        p("Gaetano documents demand alongside ramp and funding constraints. Ren attributes part of LITE's decline to its floating **4.5-MRVL-share** consideration; the offer has no cash floor/collar.", "cohr", "aaoi", "merger"),
    ),
]

ACTIONS = [
    p("**Use the authors' market framework:** Ren rejects an automatic Monday V-shaped rebound; Gaetano treats **QQQ 660** as a possible pivot after failed **702** tests and a bounce near **638**. His broader approach uses smaller positions during volatility.", "flow", "levels", "weekstart"),
    p("**Separate published long expressions from event watches:** Citrini's long directions include **NVDA** (against AMD), **ORCL** (against NBIS in the primary article) and **FSLR**. These are source positions; the weekly review supplies no current standalone entry/failure prices.", "citrini"),
    p("**Prepare for Monday's listed catalysts:** **CEG before open; ASTS, RKLB and PLUG after close**, according to the saved calendar. CEG and ASTS receive ticker pages below; the other two remain calendar references. Tuesday CPI/CRWV and tool/rare-earth deadlines follow immediately.", "dates", "trade_dates"),
    p("**Keep the neocloud update labeled:** A secondhand post attributes a switch from short NBIS to short IREN to Citrini, citing earnings exposure and financing. The weekly archive contains no directly saved primary confirmation of that update; it is not treated as a verified new order.", "swap"),
]

TICKERS = [
    {
        "symbol": "NVDA", "name": "Nvidia",
        "fundamental": p("Citrini compares NVDA at about **17× forward earnings** with AMD at **36×**. The weekly review retains that relative-value case alongside the author's preference for quality, first movers and cash-generating infrastructure. The multiples are publication snapshots.", "citrini"),
        "view": p("**Published position: long NVDA / short AMD.** The weekly review also retains SemiAnalysis's competing TPU evidence: **1.2–2.7× tokens/$** on specified FP8 GLM comparisons, subject to workload, precision and serving conditions.", "citrini", "tpu"),
        "plan": "**Entry / failure in the source:** No current NVDA entry, stop or failure price is supplied. The published trade expresses relative performance against AMD; it does not supply a standalone Monday long trigger.",
    },
    {
        "symbol": "ORCL", "name": "Oracle",
        "fundamental": p("Citrini favors quality and live compute over speculative growth and backlog, expressing that view as **long ORCL / short NBIS**. Gaetano's project discussion distinguishes existing capacity from future delivery, permitting and funding obligations.", "citrini", "backlash"),
        "view": p("**Published position: the long leg of Citrini's neocloud pair.** A later secondhand post reports replacing the NBIS short with IREN. The weekly review labels that update secondhand; it does not establish a fresh ORCL purchase or revised target.", "citrini", "swap"),
        "plan": "**Entry / failure in the source:** The weekly review supplies no current ORCL entry/failure level. Its relative-value preference is retained without adding a price trigger.",
    },
    {
        "symbol": "FSLR", "name": "First Solar",
        "fundamental": p("Citrini favors solar and cites First Solar near **10× earnings**, arguing that economics and a political shift could help. TE is included as a more speculative expression. The valuation is the author's snapshot, not a recalculated current multiple.", "citrini"),
        "view": p("**Published direction: long solar / FSLR.** FSLR led the weekly Cell category at the common cutoff. This source position is distinct from a newly announced subsidy, order or daily timing instruction.", "citrini"),
        "plan": "**Entry / failure in the source:** No fresh FSLR entry, stop or Monday timing call is given. Its latest cached price and older black chart have separate dates below.",
    },
    {
        "symbol": "APP", "name": "AppLovin",
        "fundamental": p("Kawz reports revenue **+55%**, e-commerce advertising spend **more than doubling**, and Q4 revenue-growth guidance of **43–44%**. Unity Vector grew **126%**, evidence cited against a strictly zero-sum competition narrative.", "adtech"),
        "view": p("**Source hypothesis: the crowded short thesis may be wrong.** FundaAI's checks indicated take-rate recovery and no rollback of the IAP model. These are author-reported checks, not independently confirmed market-wide positioning or a quantified probability.", "appcheck"),
        "plan": "**Entry / failure in the source:** The weekly material does not give a Monday entry or failure price. APP's recorded outperformance is an observation rather than an additional purchase instruction.",
    },
    {
        "symbol": "COHR", "name": "Coherent",
        "fundamental": p("The weekly review highlights Gaetano's account of a **$20B five-year PhotonLink agreement**, with ramp expected in **early 2028**. It places that commitment alongside strong reported optical demand and the sector's simultaneous price decline.", "cohr"),
        "view": p("**Source focus: operating demand versus price weakness.** The weekly review contrasts the agreement and optical growth with the sector selloff. The agreement's lifetime value is not current-quarter revenue, and its annual allocation/minimums were not disclosed in the cited account.", "cohr"),
        "plan": "**Entry / failure in the source:** No current COHR entry or failure price is given in the weekly review. Its cached decline and moving-average position remain dated observations.",
    },
    {
        "symbol": "RIOT", "name": "Riot Platforms",
        "fundamental": p("Singularity Research reports a **910MW Anthropic lease**, roughly **$5.5B project cost**, and first rent in **June 2027**. The weekly NeoCloud basket had only **1/16 positive members** through Nov 5; RIOT was that positive outlier.", "roundup"),
        "view": p("**Counter-evidence in the source:** A Reddit earnings review reports BTC holdings falling from **11,380 to 2,418**, and an unresolved **$573M bridge maturity on Dec 31**. These remain attributed claims, rather than a verified balance-sheet review or a named-author Monday buy instruction.", "riot"),
        "plan": "**Entry / failure in the source:** No current RIOT entry, failure price or hedge ratio was provided. The lease and financing details supply the source basis for monitoring the outlier.",
    },
    {
        "symbol": "CEG", "name": "Constellation Energy",
        "fundamental": p("The saved calendar lists CEG **Monday, Nov 9 before open**. The weekly Power Plant basket fell a median **18.41%** through Nov 5, with CEG's **8.66% decline** the smallest of its three members.", "dates"),
        "view": p("**Source status: event watch, no directional call.** Gaetano distinguishes existing projects from future permitting and cites Duke's **>5GW under construction** expected next year. That figure belongs to Duke, not CEG; the weekly review does not quantify a CEG-specific gain from the permitting debate.", "backlash"),
        "plan": "**Entry / failure in the source:** The calendar supplies timing, without an entry, target or stop. The chart predates the scheduled report and cannot show its market reaction.",
    },
    {
        "symbol": "ASTS", "name": "AST SpaceMobile",
        "fundamental": p("The saved calendar places ASTS **Monday, Nov 9 after close**. Citrini's sector discussion identifies uncertainty around FY27 Golden Dome funding and a **$1.5T proposed defense package**; it does not identify an ASTS-specific award or cancellation.", "dates", "citrini"),
        "view": p("**Source status: event watch, no directional call.** Mr. Derivatives lists ASTS among new **52-week lows**. It was the weakest Space member at the weekly common cutoff, followed by a positive Nov 6 cached session. No causal explanation for its entire decline was established.", "lows"),
        "plan": "**Entry / failure in the source:** No authored ASTS entry/failure level is supplied. Its latest cached price is Nov 6; the reused black chart ends Nov 5, before the scheduled results.",
    },
    {
        "symbol": "CRWV", "name": "CoreWeave",
        "fundamental": p("The saved roundup reports CRWV bonds near **79.5 cents** and some maturities yielding **over 15%**. The calendar lists **Tuesday, Nov 10 after close** results. Both the bond quotations and calendar are timestamped source reports.", "roundup", "dates"),
        "view": p("**Opposing source views:** The weekly review retains Dylan Patel's favorable operator assessment of CRWV/NBIS and **$11T global AI capex by end-2029** forecast, republished Nov 3 from an earlier talk. That view predates the political shock and does not establish current financing availability.", "compute"),
        "plan": "**Entry / failure in the source:** No current CRWV stock entry/failure price is supplied. Monday is preparation for the source-listed next-day event, with no known outcome in the weekly report.",
    },
    {
        "symbol": "IREN", "name": "IREN",
        "fundamental": p("Gaetano reports **$15B remaining FY27 capex**, **$9B identified funding** and a **$6B financing target**. The >$4B ARR deployment milestone shifted to January, possibly February. Customer termination/prepayment rights accompany the delivery schedule.", "backlash"),
        "view": p("**Source status: financing watch / secondhand short-leg update.** A tweet quotes an attributed Citrini swap from NBIS to IREN on the short leg, citing earnings exposure and IREN's balance sheet. The weekly review has no directly saved Citrini primary confirmation of this update.", "swap"),
        "plan": "**Entry / failure in the source:** The weekly material supplies no current IREN short entry, stop, borrow availability or outright buy signal. Its chart and price remain dated Nov 5.",
    },
]

READINGS = [
    ("citrini", "The published NVDA/AMD and ORCL/NBIS pairs, solar valuation case, and rotation away from speculative infrastructure exposure."),
    ("backlash", "Project-level permitting, customer protections, IREN's $6B financing target and delivery-timing distinctions."),
    ("lok", "中文技術框架：標普指數 200SMA／7,240、20EMA，以及作者的建倉／清倉強度評分。"),
]

METHODS = [
    "**Inputs and scope:** Adapted from the November 8 weekly PDF, with the November 5 daily Markdown as the layout reference. Content is a Monday-session adaptation of the saved week's review, not a newly captured 24-hour news export. The weekly report's underlying source URLs are retained. No fresh article, tweet, quote or market data was fetched.",
    "**Prices and chart cutoffs:** All calculations reuse the weekly report's frozen metrics. Common returns are October 30→November 5; they are four US sessions, not a completed five-session week. FSLR, APP and ASTS have November 6 price updates; the other seven ticker prices end November 5. All ten black charts end November 5. A latest-session change is shown only against its printed date; it must not be read as a live Monday move. No shared cache was refreshed or chart replotted.",
    "**Figures and source boundaries:** Financial results, estimates, valuations, targets and policy reports remain attributed claims. The $1T annualized capex / ≥$200B ecosystem ARR comparison in the weekly report concerns different aggregates. Subscriber previews, secondhand positions and anonymous financing claims retain their qualifications. Category context does not establish a company-specific revenue effect. Source-listed event dates have not been independently refreshed.",
    "**Direction and technical framework:** Citrini receives the main fundamental weight; 投資唔講廢話's technical framework is kept in Chinese. Cached below/above-MA50 observations are calculations inherited from the weekly review, not source-issued signals. QQQ 660/702/638 are Gaetano's references; the S&P 7,240 reference is an index level and not a SPY price. Unlike older daily reports, no assistant conviction score, likelihood, market judgment or new entry/failure level is added. Missing source levels remain unavailable.",
    "**Watchlist and construction:** The ten-item order organizes author coverage and near-session catalysts; it is not an expected-return ranking or a list of ten unconditional long positions. CEG/ASTS are event watches; CRWV is a next-day financing/event watch; IREN includes an explicitly secondhand short view. The personal watchlist is untouched. Each ticker's chart is immediately below its heading. Working inputs, chart hashes, the weekly PDF hash and output checks are saved in output/runs/daily/2026-11-09/.",
]


from market_analysis.reports.recipe_replay import publish_recipe, replay_job


@replay_job('daily-2026-11-09', 'output/runs/daily/2026-11-09')
def build(work):
    WORK = work
    PDF = work / "daily_market_report_2026-11-09.pdf"
    MD = work / "daily_market_report_2026-11-09.md"
    WORK.mkdir(parents=True, exist_ok=True)
    PDF.parent.mkdir(parents=True, exist_ok=True)
    metrics = {x["symbol"]: x for x in json.loads((WEEKLY/"metrics.json").read_text())}
    charts = json.loads((WEEKLY/"reused_charts.json").read_text())
    for chart in charts.values():
        image = Path(chart["image"])
        if image.parent.name == "charts":
            image = PROJECT_DIR / "output/runs/market-report" / Path(*image.parts[-3:])
        else:
            image = WEEKLY / "reused_chart_panels" / image.name
        chart["image"] = str(image)
    reader = PdfReader(INPUT_PDF)
    weekly_text = "\n\n".join(page.extract_text() or "" for page in reader.pages)
    atomic_text(WORK/"weekly_report_extracted.txt", weekly_text)
    assert all(t["symbol"] in weekly_text for t in TICKERS)
    for ticker in TICKERS:
        chart=charts[ticker["symbol"]]
        assert chart["theme"]=="black"
        assert hashlib.sha256(Path(chart["image"]).read_bytes()).hexdigest() == chart["sha256"]

    pdfmetrics.registerFont(TTFont("ArialU", "/System/Library/Fonts/Supplemental/Arial Unicode.ttf"))
    pdfmetrics.registerFont(TTFont("ArialBold", "/System/Library/Fonts/Supplemental/Arial Bold.ttf"))
    pdfmetrics.registerFontFamily("ArialU", normal="ArialU", bold="ArialU", italic="ArialU", boldItalic="ArialU")
    ink=colors.HexColor("#253141"); blue=colors.HexColor("#15364d"); muted=colors.HexColor("#526274")
    styles={
        "title": ParagraphStyle("DailyTitle",fontName="ArialBold",fontSize=25,leading=29,spaceAfter=12,textColor=blue),
        "section": ParagraphStyle("DailySection",fontName="ArialBold",fontSize=16,leading=20,spaceAfter=10,textColor=blue,keepWithNext=True),
        "ticker": ParagraphStyle("DailyTicker",fontName="ArialBold",fontSize=16,leading=20,spaceAfter=10,textColor=blue,keepWithNext=True),
        "body": ParagraphStyle("DailyBody",fontName="ArialU",fontSize=9.6,leading=13.2,spaceAfter=7,textColor=ink,wordWrap="CJK"),
        "meta": ParagraphStyle("DailyMeta",fontName="ArialU",fontSize=8.5,leading=11.8,spaceAfter=8,textColor=muted,wordWrap="CJK"),
        "cell": ParagraphStyle("DailyCell",fontName="ArialU",fontSize=8.2,leading=11,spaceAfter=0,textColor=ink,wordWrap="CJK"),
    }
    story=[];md=[]
    def para(text,kind="body"):
        story.append(Paragraph(md_to_rich(text),styles[kind]));md.append(text+"\n")
    def heading(text,newpage=False):
        if newpage:story.append(PageBreak())
        story.append(Paragraph(html.escape(text),styles["section"]));md.append("\n## "+text+"\n")
    width=A4[0]-88
    para("Daily market report · 9 November 2026","title");md[0]="# Daily market report - 9 November 2026\n"
    para("**Next U.S. session:** Monday, Nov 9, 09:30–16:00 EST / Nov 9, 22:30–Nov 10, 05:00 HKT. **Content basis:** the November 8 weekly review; cached price and chart dates are labeled below.","meta")
    heading("What moved the market and what matters next")
    para("**Weekly price context · Oct 30→Nov 5:** QQQ **−6.29%**, SOXX **−16.08%**, VIX **+45.11%**. The saved Friday recap reports SOXX **+4.2%** on Nov 6, outside those common-date calculations. The weekly cached QQQ price was **$656.10 on Nov 6**. "+ref("weeklyflow"))
    for text in DRIVERS:para(text)

    heading("Three sector priorities", True)
    rows=[]
    for title,numbers,evidence in SECTORS:
        rows.append([Paragraph(md_to_rich("**"+title+"**"),styles["cell"]),Paragraph(md_to_rich(numbers),styles["cell"]),Paragraph(md_to_rich(evidence),styles["cell"])])
    table=Table(rows,colWidths=[width*.19,width*.32,width*.49],hAlign="LEFT")
    table.setStyle(TableStyle([("VALIGN",(0,0),(-1,-1),"TOP"),("ROWBACKGROUNDS",(0,0),(-1,-1),[colors.HexColor("#edf3f6"),colors.white]),("GRID",(0,0),(-1,-1),.35,colors.HexColor("#cbd7df")),("LEFTPADDING",(0,0),(-1,-1),7),("RIGHTPADDING",(0,0),(-1,-1),7),("TOPPADDING",(0,0),(-1,-1),8),("BOTTOMPADDING",(0,0),(-1,-1),8)]))
    story.append(table);story.append(Spacer(1,14))
    md.append("| Sector | Hard numbers | Source view / catalyst |\n|---|---|---|\n"+"\n".join("| "+" | ".join(row)+" |" for row in SECTORS)+"\n")
    heading("Proposed actions for November 9 · Authors' framework")
    for i,text in enumerate(ACTIONS,1):para(f"{i}. {text}")

    heading("Top 10 stocks for the coming trading day")
    para("Published positions and event watches are labeled separately on each ticker page. Every chart below is an existing black panel, with its cutoff printed.","meta")
    for i,ticker in enumerate(TICKERS,1):
        symbol=ticker["symbol"];m=metrics[symbol];c=charts[symbol]
        story.append(PageBreak())
        title=f"{i}. {symbol} · {ticker['name']}"
        story.append(Paragraph(html.escape(title),styles["ticker"]));md.append("\n### "+title+"\n")
        with PILImage.open(c["image"]) as im:
            ratio=im.height/im.width
        story.append(Image(c["image"],width=width,height=width*ratio))
        story.append(Spacer(1,5))
        rel=os.path.relpath(c["image"],MD.parent)
        md.append(f"![{symbol} cached black daily chart]({rel})\n")
        para(f"Chart cutoff: **{c['date']}** · reused black panel from the weekly report.","meta")
        ma="above" if m["above_ma50"] else "below"
        para(f"**Price facts · {m['date']}:** **${m['close']:,.2f}**; last cached session **{m['session_change']:+.2f}%**. Oct 30→Nov 5: **{m['common_return']:+.2f}%**; through {m['date']}: **{m['latest_return']:+.2f}%**. Latest cached close **{ma} MA50**.")
        para("**Fundamentals — source-reported:** "+ticker["fundamental"])
        para(ticker["view"])
        para(ticker["plan"],"meta")

    heading("Three priority readings", True)
    for i,(key,description) in enumerate(READINGS,1):para(f"**{i}. {ref(key)}.** {description}")
    story.append(Spacer(1,9))
    heading("Methodology, coverage and limits")
    for text in METHODS:para(text,"meta")
    def furniture(canvas,doc):
        canvas.saveState();canvas.setStrokeColor(colors.HexColor("#cbd7df"));canvas.setLineWidth(.45)
        canvas.line(44,A4[1]-30,A4[0]-44,A4[1]-30);canvas.line(44,31,A4[0]-44,31)
        canvas.setFillColor(muted);canvas.setFont("ArialU",7)
        canvas.drawString(44,A4[1]-23,"DAILY MARKET REPORT  |  MONDAY, 9 NOVEMBER 2026")
        canvas.drawString(44,19,"Source: Nov 8 weekly review  |  Cached black charts; dates labeled")
        canvas.drawRightString(A4[0]-44,19,str(doc.page));canvas.restoreState()
    tmp=PDF.with_suffix(".tmp.pdf")
    doc=SimpleDocTemplate(str(tmp),pagesize=A4,leftMargin=44,rightMargin=44,topMargin=48,bottomMargin=44,title="Daily market report — 9 November 2026",author="Investment Analysis")
    doc.build(story,onFirstPage=furniture,onLaterPages=furniture)
    os.replace(tmp,PDF);atomic_text(MD,"\n".join(md))
    atomic_json(WORK/"daily_watchlist.json", [{"symbol":t["symbol"],"category":metrics[t["symbol"]]["category"],"enabled":True} for t in TICKERS])
    atomic_json(WORK/"report_manifest.json",{
        "report_date":"2026-11-09","session":"2026-11-09 America/New_York",
        "source_pdf":str(INPUT_PDF),"source_pdf_sha256":hashlib.sha256(INPUT_PDF.read_bytes()).hexdigest(),
        "format_reference":str(TEMPLATE_MD),"format_reference_sha256":hashlib.sha256(TEMPLATE_MD.read_bytes()).hexdigest(),
        "symbols":[t["symbol"] for t in TICKERS],"charts":{t["symbol"]:charts[t["symbol"]] for t in TICKERS},
        "metrics":{t["symbol"]:metrics[t["symbol"]] for t in TICKERS},
        "new_price_fetches":0,"new_chart_plots":0,"new_source_fetches":0,
        "pdf":str(PDF),"markdown":str(MD),
    })
    print("PDF",PDF,"bytes",PDF.stat().st_size,flush=True)
    print("MD",MD,"bytes",MD.stat().st_size,flush=True)

    for artifact in (PDF, MD):
        print(publish_recipe(work, artifact, family="daily", edition="2026-11-09", title="daily-market-report"))


if __name__=="__main__":build()
