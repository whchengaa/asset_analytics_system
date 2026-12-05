"""Compose the weekly review from a specified frozen report's data and images."""
from __future__ import annotations

import hashlib
import html
import json
import os
import re

import pandas as pd
from PIL import Image as PILImage
from reportlab.lib import colors
from reportlab.lib.pagesizes import A3, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Image, Table, TableStyle, PageBreak, ActionFlowable

from market_analysis.paths import PROJECT_DIR
from market_analysis.utils import atomic_json
from .weekly_cached_2026_11_08 import ORDER
from .weekly_cached_content_2026_11_08 import DRIVERS, DAYS, HYPOTHESES, READINGS, ref
from .weekly_movement_content import narratives

SOURCE_REPORT = PROJECT_DIR / "output/runs/market-report/market_report_20261109_213930"
BLUE = colors.HexColor("#16344a")
INK = colors.HexColor("#203243")
MUTED = colors.HexColor("#546776")
PALE = colors.HexColor("#edf3f6")


def atomic_text(path, value):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_name(path.name+".tmp")
    tmp.write_text(value,encoding="utf-8")
    os.replace(tmp,path)


def chart_inventory(metrics, revision):
    """Use only the requested run's existing daily PNGs, without replotting."""
    manifest=json.loads((SOURCE_REPORT/'manifest.json').read_text())
    entries={x['symbol']:x for x in manifest['chart_files'] if x['timeframe']=='daily'}
    if set(entries)!={m['symbol'] for m in metrics}:
        raise ValueError('Requested report does not contain exactly the weekly watchlist')
    result={}
    for symbol,e in entries.items():
        image=SOURCE_REPORT/e['png'];csv=SOURCE_REPORT/e['csv']
        f=pd.read_csv(csv)
        if not image.is_file():raise FileNotFoundError(image)
        result[symbol]={'image':str(image),'original':str(image),'date':str(f['Date'].iloc[-1])[:10],
                        'created':manifest['as_of'],'operation':'existing PNG reused unchanged',
                        'theme':'black','sha256':hashlib.sha256(image.read_bytes()).hexdigest(),
                        'data_source':str(csv),'data_sha256':hashlib.sha256(csv.read_bytes()).hexdigest()}
    atomic_json(revision/'reused_charts.json',result)
    print('Reused',len(result),'daily charts from',SOURCE_REPORT.name)
    return result


def md_to_rich(text):
    text=html.escape(text)
    text=re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)",lambda m:f'<link href="{m[2]}" color="#27648a">{m[1]}</link>',text)
    return re.sub(r"\*\*(.+?)\*\*",lambda m: ('<font name="ArialBold">'+m[1]+'</font>') if all(ord(c) in pdfmetrics.getFont("ArialBold").face.charToGlyph for c in m[1]) else '<b>'+m[1]+'</b>',text)


def shortdate(value):
    return pd.Timestamp(value).strftime("%d %b")


def pct(x):return f"{x:+.2f}%"


def overview(category, METRICS, CATEGORY_METRICS):
    rows=[x for x in METRICS if x["category"]==category]
    if category=="Macro":
        return "**Observed · Oct 30 → Nov 6 closes:** Hong Kong equities opposed the US/Korean decline; semiconductors fell more than broad US stocks. Yield, currency and volatility series are separate exposures, so no mixed-asset median is shown."
    if category=="Commodity":
        return "**Observed · Oct 30 → Nov 6 closes:** Energy/tanker weakness contrasted with precious-metal strength. Futures, equities and ETFs are distinct instruments; no blended category median is shown."
    c=CATEGORY_METRICS[category]
    ranked=sorted(rows,key=lambda x:x['weekly_return'])
    lo,hi=ranked[0],ranked[-1]
    return f"**Observed · Oct 30 → Nov 6 closes:** median **{pct(c['median'])}**; **{c['up']}/{len(rows)} up**; best-to-worst return difference **{hi['weekly_return']-lo['weekly_return']:.2f} percentage points**. Strongest **{hi['symbol']} {pct(hi['weekly_return'])}**; weakest **{lo['symbol']} {pct(lo['weekly_return'])}**."


def caption(symbol,charts,BY_SYMBOL):
    m=BY_SYMBOL[symbol]; c=charts[symbol]
    if symbol=="QC=F":
        return f"**{symbol} · PROVISIONAL SERIES** | corrected weekly return {pct(m['weekly_return'])}. Chart through {shortdate(c['date'])}; quote scale/contract identity unverified."
    unit = "provider level" if symbol.startswith("^") or symbol in {"DX-Y.NYB", "HSTECH.HK"} else m["currency"]
    v=m['week_volume_ratio']
    volume=f'{v:.2f}×' if v is not None else 'n/a'
    extra=f"; since Fri **{pct(m['since_friday_return'])}**" if m['dataset_latest_date']>'2026-11-06' else ''
    return f"**{symbol}** · {unit} {m['dataset_latest_close']:,.2f} ({shortdate(m['dataset_latest_date'])}) | Week **{pct(m['weekly_return'])}**; Fri **{pct(m['friday_return'])}**{extra}; week volume {volume}. Chart through {shortdate(c['date'])}."


METHODS = [
    "**Scope:** Revised November 9 using market_report_20261109_213930, captured at 21:39 HKT. Readings cover November 2-8, 2026. All 204 enabled symbols in watchlist.json remain in their configured categories: the requested 21 in sequence, followed by Other AI and Other. The coming-week drivers, daily source-derived docket, hypotheses and top-ten reading list retain their original source coverage.",
    "**Weekly and later observations:** Weekly return = November 6 adjusted close / October 30 adjusted close - 1. Every symbol has both endpoints: five US sessions, four Japanese sessions (November 3 holiday), and seven daily crypto bars. The specified export's latest bars are November 6 for 183 symbols, November 9 for 16 Asian symbols, and November 8 for five tokens. Later observations appear separately as 'since Fri' returns and latest chart/caption dates; they are excluded from the completed-week return and correlation. HSTECH is missing November 2 and has too little history for correlation/volume inference. Returns are in local currency; international closes are not simultaneous. ^TNX/^TYX returns are relative changes in provider levels, not basis-point yield changes.",
    "**Frozen input and calculation:** All calculations in this revision read the specified folder's 204 daily chart-data CSVs, using its manifest's instruments and adjusted price basis. Those prices were exported by the authoritative market_analysis chart pipeline and are not adjusted a second time. Precomputed SMA columns are not fed back into price adjustment. CSV bytes and chart hashes are recorded in report_revision_20261109_213930. No new network price fetch or chart plotting is needed for this revision. The existing report's weekly returns are reproduced, while available volume and post-Friday observations are recalculated from the requested export.",
    "**Price and volume comparisons:** Equal-member medians are descriptive watchlist summaries, not capitalization-weighted sector indexes. Gap = ticker return minus category median, in percentage points; Macro/Commodity omit this mixed-asset comparison. Direction = sign opposite to the median; size = absolute gap at least max(5pp, 2.5× median absolute deviation). These flags are descriptive, not statistical tests; unflagged extremes are still discussed where relevant. Weekly volume = mean available-session share volume divided by mean of the 20 pre-week sessions ending October 30; Friday volume uses the same denominator. Ratios do not measure buying versus selling, dollar flows, or float turnover. Missing/zero or inadequate volume is n/a, never evidence of no trading. Futures ratios are suppressed because repeated Friday/Thursday volume and contract-roll comparability are unresolved.",
    "**Correlation wording:** 'Prior 60 shared trading days correlation' uses daily close-to-close returns ending October 30, before the analyzed week (minimum 40 observations where 60 are unavailable). 'Recent 5 shared trading days correlation' uses returns in November 2-6; Japan-linked pairs have four shared dates. Returns are calculated after aligning each pair's price dates, so holiday-spanning intervals match. The displayed count is the number of two-stock return observations, not calendar days. 'Weekly return difference' is the absolute difference between the two weekly percentage returns: -28.11% versus -35.94% differs by 7.83 percentage points. The short weekly correlation sample is exploratory; differences in exchange hours, FX and instrument type also matter.",
    "**Charts and corrected data:** All 204 daily black PNGs come directly from market_report_20261109_213930 and are embedded without pixel changes. Charts use their full original histories and latest dates, which may extend beyond the report's Friday weekly cutoff. Their original premarket overlays retain their source timestamps. QC=F's current image reflects the corrected Nov 5 quote, but contract/quote scale remains unverified; the provisional return stays excluded from comparative outlier rankings. None of the earlier November 5 chart panels is used in this revision.",
    "**Evidence and access:** The prior corpus includes 101 candidate Markdown exports across the source archives plus Reddit and 21 inventoried November-named PDFs. Saved Markdown was used first; no saved tweet needed reopening. Supplemental Bloomberg, company/SEC releases, S&P's index notice and Fastly reaction analysis were read in the built-in browser to address gaps. Original URLs accompany claims. Older Strategy/T1 announcements are explicitly background; effective dates and publication dates are kept distinct. Preview-only, anonymous, conflicting and unverified claims stay labeled. Later retrospective commentary can propose an explanation but is not itself an earlier trading catalyst. The saved recap's SOXX Friday +4.2% conflicts with the cache's +3.51%; the report uses the cache and does not reconcile the discrepancy by substituting the headline.",
    "**Causal limits and source positions:** Observed = cache calculation; source/company fact = what the linked publication reports; attributed explanation = the author's interpretation; possible link = evidence-compatible mechanism, not proof; unresolved = no sufficiently specific evidence established from the screened material and targeted follow-up. Likelihoods are not invented. No independent investment judgment, target or conviction has been added. Weekday placement is a review schedule around sources, not an author-issued order sheet; direction/levels remain the authors', and missing sizing/stops remain missing. Hypotheses are not proven by their inclusion.",
    "**Audit artifacts:** report_revision_20261109_213930 contains movement_metrics.json, category_metrics.json, snapshot_manifest.json, frozen report CSVs, reused_charts.json, comparison/validation records and a backup of the preceding report. Earlier source-access notes remain in movement_revision_20261109. The specified source folder and personal watchlist are unchanged. Shared asset consolidation and audit run after report generation.",
]


from market_analysis.reports.recipe_replay import publish_recipe, replay_job


@replay_job('weekly-cached-2026-11-08', 'output/runs/weekly/2026-11-08')
def build(work):
    PDF = work / "weekly_watchlist_review_2026-11-08.pdf"
    MD = work / "weekly_watchlist_review_2026-11-08.md"
    REVISION = work / "report_revision_20261109_213930"
    METRICS = json.loads((REVISION / "movement_metrics.json").read_text())
    CATEGORY_METRICS = json.loads((REVISION / "category_metrics.json").read_text())
    CATEGORIES = narratives(METRICS, CATEGORY_METRICS)
    BY_SYMBOL = {x["symbol"]:x for x in METRICS}
    charts=chart_inventory(METRICS,REVISION)
    pdfmetrics.registerFont(TTFont("ArialU","/System/Library/Fonts/Supplemental/Arial Unicode.ttf"))
    pdfmetrics.registerFont(TTFont("ArialBold","/System/Library/Fonts/Supplemental/Arial Bold.ttf"))
    pdfmetrics.registerFontFamily("ArialU",normal="ArialU",bold="ArialU",italic="ArialU",boldItalic="ArialU")
    styles={
      "body":ParagraphStyle("body",fontName="ArialU",fontSize=11,leading=16,textColor=INK,spaceAfter=8,wordWrap="CJK"),
      "title":ParagraphStyle("title",fontName="ArialBold",fontSize=27,leading=33,textColor=BLUE,spaceAfter=14),
      "h1":ParagraphStyle("h1",fontName="ArialBold",fontSize=23,leading=29,textColor=BLUE,spaceAfter=12,keepWithNext=True),
      "h2":ParagraphStyle("h2",fontName="ArialU",fontSize=15,leading=21,textColor=BLUE,spaceAfter=9,keepWithNext=True),
      "small":ParagraphStyle("small",fontName="ArialU",fontSize=8.5,leading=12,textColor=MUTED,spaceAfter=5,wordWrap="CJK"),
      "caption":ParagraphStyle("caption",fontName="ArialU",fontSize=9,leading=12,textColor=INK,spaceAfter=5,wordWrap="CJK"),
      "cell":ParagraphStyle("cell",fontName="ArialU",fontSize=9.5,leading=12,textColor=INK,wordWrap="CJK"),
    }
    PDF.parent.mkdir(parents=True,exist_ok=True)
    page_size=landscape(A3); width=page_size[0]-80
    story=[]; markdown=[]
    def add(text,kind="body"):
        story.append(Paragraph(md_to_rich(text),styles[kind]));markdown.append(text+"\n")
    class SectionMarker(ActionFlowable):
        def __init__(self,title):
            super().__init__(); self.title=title
        def apply(self,doc):
            doc.section=self.title
    def heading(text,newpage=True):
        story.append(SectionMarker(text))
        if newpage:story.append(PageBreak())
        q=Paragraph(html.escape(text),styles["h1"]);q.section=text;story.append(q)
        markdown.append("\n## "+text+"\n")
    def movement_table(category):
        headers=['Symbol','Name','Week return','Fri return','vs median (points)','Week volume','Fri volume','Since Fri','Pattern']
        rows=sorted((x for x in METRICS if x['category']==category),key=lambda x:x['weekly_return'],reverse=True)
        data=[headers]
        for m in rows:
            mixed=category in {'Macro','Commodity'}
            flag=[]
            if m['data_exception']:flag=['Provisional series']
            elif not mixed:
                if m['opposite_direction']:flag.append('Opposite direction')
                if m['large_relative_move']:flag.append('Large relative gap')
            elif m['symbol'] in {'^HSI','HSTECH.HK'}:flag=['HK equity exception']
            if m['week_volume_ratio'] is None:flag.append('Volume n/a')
            def vr(key):return f"{m[key]:.2f}×" if m[key] is not None else 'n/a'
            data.append([m['symbol'],m['name'],pct(m['weekly_return']),pct(m['friday_return']),
                         '—' if mixed or m['data_exception'] else f"{m['median_gap_pp']:+.2f}",
                         vr('week_volume_ratio'),vr('friday_volume_ratio'),
                         pct(m['since_friday_return']) if m['dataset_latest_date']>'2026-11-06' else '—',
                         '; '.join(flag) or '—'])
        column_units=[90,210,75,75,85,80,80,90,165]
        table=Table([[Paragraph(html.escape(str(v)),styles['cell']) for v in row] for row in data],
                    colWidths=[width*f/sum(column_units) for f in column_units],repeatRows=1,hAlign='LEFT')
        table.setStyle(TableStyle([
            ('BACKGROUND',(0,0),(-1,0),PALE),('VALIGN',(0,0),(-1,-1),'TOP'),
            ('LEFTPADDING',(0,0),(-1,-1),7),('RIGHTPADDING',(0,0),(-1,-1),7),
            ('TOPPADDING',(0,0),(-1,-1),5),('BOTTOMPADDING',(0,0),(-1,-1),5),
            ('ROWBACKGROUNDS',(0,1),(-1,-1),[colors.white,colors.HexColor('#f7f9fb')]),
            ('LINEBELOW',(0,0),(-1,0),.7,colors.HexColor('#b9cbd5'))]))
        story.append(table);story.append(Spacer(1,10))
        markdown.append('| '+' | '.join(headers)+' |\n| '+' | '.join(['---']*len(headers))+' |\n'+
                        '\n'.join('| '+' | '.join(str(v).replace('|','/') for v in row)+' |' for row in data[1:])+'\n')
    def grid(symbols):
        # Every row is indivisible; only whole chart rows can move to next page.
        for offset in range(0,len(symbols),3):
            batch=symbols[offset:offset+3];cells=[];mdcells=[]
            for sym in batch:
                c=charts[sym];cap=caption(sym,charts,BY_SYMBOL)
                im=PILImage.open(c["image"]); w=(width-24)/3;h=min(235,w*im.height/im.width)
                iw=h*im.width/im.height
                image=Image(c["image"],width=iw,height=h)
                cells.append([Paragraph(md_to_rich(cap),styles["caption"]),image])
                rel=os.path.relpath(c["image"],MD.parent)
                mdcells.append(cap.replace("|","·")+f'<br><img src="{rel}" alt="{html.escape(sym)} cached daily chart" width="100%">')
            cells += [""]*(3-len(cells));mdcells += [""]*(3-len(mdcells))
            tab=Table([cells],colWidths=[width/3]*3,hAlign="LEFT")
            tab.setStyle(TableStyle([("VALIGN",(0,0),(-1,-1),"TOP"),("LEFTPADDING",(0,0),(-1,-1),4),("RIGHTPADDING",(0,0),(-1,-1),4),("TOPPADDING",(0,0),(-1,-1),7),("BOTTOMPADDING",(0,0),(-1,-1),10),("LINEBELOW",(0,0),(-1,-1),0.4,colors.HexColor("#d9e3e9"))]))
            story.append(tab)
            # HTML table is supported by Markdown renderers and fixes 3-column layout.
            markdown.append('<table width="100%"><tr>'+''.join('<td width="33.33%" valign="top">'+re.sub(r'\*\*(.*?)\*\*',r'<strong>\1</strong>',cell)+'</td>' for cell in mdcells)+'</tr></table>\n')
    add("Weekly Watchlist Review", "title")
    markdown[0]="# Weekly Watchlist Review\n"
    add("Saved reading: 2–8 November 2026 · Coming trading week: 9–13 November", "h2")
    add("Data and all 204 charts: market_report_20261109_213930 · Weekly comparison: October 30-November 6 · Later Asian/crypto observations appear separately as 'since Fri' returns. Correlations explicitly state the prior/recent day counts; return differences use percentage points.","small")
    heading("What will drive the coming week",False)
    for t in DRIVERS:add(t)
    heading("Proposed trade reviews · Source-derived daily docket",False)
    add("The authors did not publish a complete five-day order sheet. This docket places their existing positions and conditions around the dates in the saved reading. It adds no price target, position size or market forecast.","small")
    for day in DAYS:
        heading(day["title"])
        for t in day["text"]:add(t)
        grid(day["symbols"])
    for n,category in enumerate(ORDER):
        title=f"{n+1:02d} · {category}"
        if n>=21:title+=" · Additional watchlist category"
        heading(title)
        add(overview(category,METRICS,CATEGORY_METRICS))
        for t in CATEGORIES[category]:add(t)
        newer=[x for x in METRICS if x['category']==category and x['dataset_latest_date']>'2026-11-06']
        if newer:
            dates=sorted({x['dataset_latest_date'] for x in newer})
            pieces=[]
            for date in dates:
                members=[x for x in newer if x['dataset_latest_date']==date]
                pieces.append(shortdate(date)+': '+ '; '.join(f"{x['symbol']} **{pct(x['since_friday_return'])}**" for x in members))
            add("**Newer observations - change since Friday's close:** "+' · '.join(pieces)+'. These later moves are separate from the completed-week figures above.')
        movement_table(category)
        symbols=[x["symbol"] for x in METRICS if x["category"]==category]
        add(f"{len(symbols)} configured symbols · Week = Oct 30-Nov 6; since Fri = later observation where available · Latest daily charts from the specified export below", "small")
        grid(symbols)
    heading("Distinctive and non-consensus source hypotheses")
    add("These are attributed hypotheses, not findings that the hypotheses are true. Authors' supporting evidence and qualifications are retained; no probability has been added.","small")
    for i,t in enumerate(HYPOTHESES,1):add(f"{i}. {t}")
    heading("Top 10 reading materials · Original source URLs")
    for i,(key,description) in enumerate(READINGS,1):
        add(f"{i:02d}. {ref(key)}","h2")
        markdown[-1]=f"### {i}. {ref(key)}\n"
        add(description)
    heading("Methodology, source access and coverage")
    for text in METHODS:add(text)
    class Doc(SimpleDocTemplate):
        section="Weekly Watchlist Review"
        def afterFlowable(self,flow):
            if hasattr(flow,"section"):
                self.section=flow.section
                self.canv.bookmarkPage(self.section)
                self.canv.addOutlineEntry(self.section,self.section,level=0)
    def furniture(canvas,doc):
        canvas.setStrokeColor(colors.HexColor("#b9cbd5"));canvas.line(40,35,page_size[0]-40,35)
        canvas.setFont("ArialU",8);canvas.setFillColor(MUTED)
        canvas.drawString(40,22,"WEEKLY WATCHLIST REVIEW  |  REVISED 9 NOV 2026  |  FRIDAY DATA + EXISTING CHARTS")
        canvas.drawRightString(page_size[0]-40,22,str(doc.page))
        if doc.page>1:
            canvas.drawString(40,page_size[1]-25,doc.section[:110])
    tmp=PDF.with_suffix(".tmp.pdf")
    doc=Doc(str(tmp),pagesize=page_size,rightMargin=40,leftMargin=40,topMargin=45,bottomMargin=45,title="Weekly Watchlist Review — 8 November 2026",author="Source-attributed market review")
    doc.build(story,onFirstPage=furniture,onLaterPages=furniture)
    os.replace(tmp,PDF)
    atomic_text(MD,"\n".join(markdown))
    print("PDF",PDF,"bytes",PDF.stat().st_size)
    print("MD",MD,"bytes",MD.stat().st_size)
    for artifact in (PDF, MD):
        print(publish_recipe(work, artifact, family="weekly", edition="2026-11-08", title="weekly-watchlist-review"))
    return charts


if __name__=="__main__":build()
