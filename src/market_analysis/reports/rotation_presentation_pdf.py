"""Present the saved market-rotation Markdown and chart assets as a PDF.

This renderer reads the existing report; it never fetches or calculates prices.
"""
from __future__ import annotations

import argparse
import html
import os
import re
import tempfile
from pathlib import Path

from PIL import Image
from reportlab.lib import colors
from reportlab.lib.pagesizes import A3, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Paragraph, Table, TableStyle

BG = colors.HexColor('#131B1E')
CARD = colors.HexColor('#0F1518')
INK = colors.HexColor('#F0F4F3')
MUTED = colors.HexColor('#AFC2C6')
TEAL = colors.HexColor('#85E4CE')
EDGE = colors.HexColor('#344B50')
W, H = landscape(A3)
M = 44
CW = W - 2*M
TOTAL = 9


def formatted(text: str) -> str:
    text = text.replace('\u2013', '-').replace('\u2014', '-').replace('\u2011', '-')
    text = html.escape(text.strip())
    text = re.sub(r'\*\*(.*?)\*\*', r'<b>\1</b>', text)
    return text.replace('\n', '<br/>')


def parse_table(text: str) -> list[list[str]]:
    rows = [line.strip().strip('|').split('|') for line in text.strip().splitlines()]
    return [[v.strip() for v in row] for i, row in enumerate(rows) if i != 1]


class Presentation:
    def __init__(self, canvas: Canvas, report_dir: Path):
        self.c = canvas
        self.report_dir = report_dir
        self.blocks = [s.split('\n\n') for s in (report_dir/'report.md').read_text().split('\n## ')]
        self.num = 0

    def p(self, text, x, top, width, size=15, color=INK, leading=None):
        style = ParagraphStyle('body', fontName='Arial', fontSize=size,
                               leading=leading or size*1.4, textColor=color)
        para = Paragraph(formatted(text), style)
        _, height = para.wrap(width, H)
        assert top+height < H-42, (self.num, 'paragraph overflow', top, height)
        para.drawOn(self.c, x, H-top-height)
        return top+height

    def page(self, section, title, subtitle=None):
        if self.num:
            self.c.showPage()
        self.num += 1
        self.c.setFillColor(BG)
        self.c.rect(0, 0, W, H, fill=1, stroke=0)
        key = f'page{self.num}'
        self.c.bookmarkPage(key)
        self.c.addOutlineEntry(title, key, level=0)
        self.p(section.upper(), M, 25, CW, 11, TEAL)
        top = self.p(title, M, 49, CW, 27, INK, 33)
        if subtitle:
            top = self.p(subtitle, M, top+9, CW, 12, MUTED)
        self.c.setStrokeColor(EDGE)
        self.c.line(M, 34, W-M, 34)
        self.c.setFillColor(MUTED)
        self.c.setFont('Arial', 9)
        self.c.drawString(M, 19, 'MARKET ROTATION  |  Presentation: 17 Nov 2026  |  Saved data: 13 Nov 2026 US close')
        self.c.drawRightString(W-M, 19, f'{self.num:02d} / {TOTAL:02d}')
        return top+22

    def table(self, text, x, top, widths, size=13, highlight_last=False, headers=None):
        rows = parse_table(text)
        if headers:
            assert len(headers) == len(rows[0])
            rows[0] = headers
        out=[]
        for i, row in enumerate(rows):
            cells=[]
            for j, value in enumerate(row):
                style=ParagraphStyle('cell', fontName='Arial-Bold' if i==0 else 'Arial',
                    fontSize=size if i else size-1, leading=size*1.32,
                    textColor=TEAL if i==0 else INK, alignment=0 if j==0 else 2)
                cells.append(Paragraph(formatted(value),style))
            out.append(cells)
        table=Table(out,colWidths=widths, hAlign='LEFT')
        styles=[('BACKGROUND',(0,0),(-1,-1),CARD),('VALIGN',(0,0),(-1,-1),'MIDDLE'),
                ('LEFTPADDING',(0,0),(-1,-1),13),('RIGHTPADDING',(0,0),(-1,-1),13),
                ('TOPPADDING',(0,0),(-1,-1),10),('BOTTOMPADDING',(0,0),(-1,-1),10),
                ('LINEBELOW',(0,0),(-1,0),.8,EDGE),('LINEBELOW',(0,1),(-1,-1),.3,EDGE)]
        if highlight_last:
            styles.append(('BACKGROUND',(0,-1),(-1,-1),colors.HexColor('#243431')))
        table.setStyle(TableStyle(styles))
        _, ht=table.wrap(sum(widths),H)
        assert top+ht < H-46, (self.num, 'table overflow',top,ht)
        table.drawOn(self.c,x,H-top-ht)
        return top+ht

    def chart(self, name, x, top, width, max_height=None):
        path = self.report_dir/'charts'/name
        with Image.open(path) as im:
            iw, ih=im.size
        height=width*ih/iw
        if max_height and height>max_height:
            original_width=width
            width*=max_height/height
            x+=(original_width-width)/2
            height=max_height
        assert top+height < H-42, (self.num, 'chart overflow',name,top,height)
        self.c.drawImage(str(path.resolve()),x,H-top-height,width,height)
        return top+height

    def pair(self, names, top):
        width=min((CW-20)/2, (H-60-top)*1402/992)
        left=(W-(2*width+20))/2
        return max(self.chart(name,left+i*(width+20),top,width) for i,name in enumerate(names))

    def render(self):
        b=self.blocks
        assert len(b)==6, 'Unexpected report structure'
        # 1: The benchmark context is the first page, without a separate cover.
        y=self.page('01 / Overall market', 'SPY and QQQ rebounded; monthly weakness remains',
                    'From the market to a possible software catch-up trade | Presentation draft')
        y=self.table(b[1][1],M,y,[CW*.28,CW*.24,CW*.24,CW*.24],size=14)
        y=self.p(b[1][2],M,y+20,CW,16)
        y=self.p(b[1][3],M,y+10,CW,15,MUTED)
        y=self.pair(['SPY.png','QQQ.png'],y+24)
        self.p('Charts: MA10 / MA20 / MA50 / MA150 / MA200, RSI(14), volume bars and the 50-day volume average.',M,y+11,CW,11,MUTED)

        # 2-3: Four sector charts remain large enough for inspecting indicators.
        y=self.page('02 / Sector movement', 'Financials and staples lead the monthly recovery')
        y=self.table(b[2][1],M,y,[CW*.28,CW*.24,CW*.24,CW*.24],size=14)
        y=self.p(b[2][2],M,y+19,CW,16)
        self.pair(['XLF.png','XLP.png'],y+22)

        y=self.page('02 / Sector participation', 'Utilities gained, while technology participation remains narrow')
        y=self.p(b[2][5],M,y,CW,15)
        y=self.table(b[2][6],M,y+18,[CW*.28,CW*.24,CW*.22,CW*.26],size=13,
            headers=['Saved stock sector','1-month equal-weight return','Issuers advancing','Usable / known issuers'])
        y=self.p(b[2][7],M,y+17,CW,15)
        self.pair(['XLU.png','XLK.png'],y+18)

        # 4: The return gap is distinct from evidence of future catch-up.
        y=self.page('03 / A pocket within software', 'Four software stocks advanced; GWRE fell behind')
        y=self.p(b[3][1],M,y,CW,15)
        y=self.table(b[3][2],M,y+15,[CW*.15,CW*.18,CW*.17,CW*.32,CW*.18],size=13,
            highlight_last=True,headers=['Stock','1-month return','Latest week','Volume / prior 50-session average','RSI(14)'])
        y=self.p(b[3][3],M,y+17,CW,15)
        self.chart('software_relative_performance.png',M+80,y+18,CW-160,max_height=H-55-(y+18))

        # 5-6: Four individual chart assets, unmodified and embedded at source resolution.
        y=self.page('03 / Software leaders', 'PCOR and BSY: strong monthly moves, elevated RSI')
        y=self.p(b[3][5],M,y,CW,17)
        self.pair(['PCOR.png','BSY.png'],y+35)
        self.p('PCOR: +32.46% over 21 sessions, RSI 83.6.  |  BSY: +22.36%, RSI 72.1.',M,699,CW,16,TEAL)
        self.p('Each daily chart retains all five moving averages, RSI and volume. The latest volume ratios are below 1.0x.',M,736,CW,13,MUTED)

        y=self.page('03 / Software leaders', 'TYL and MANH: additional stocks participating in the move')
        y=self.p('TYL gained **16.62%** and MANH **13.30%** over the month. Their latest weekly returns were **+0.83%** and **+1.73%**, respectively.',M,y,CW,17)
        self.pair(['TYL.png','MANH.png'],y+35)
        self.p('TYL / GWRE adjusted correlation: 0.708 over 60 sessions.  |  MANH / GWRE: 0.585.',M,688,CW,16,TEAL)
        self.p('The next page sets out the full correlation evidence and the limits of the catch-up interpretation.',M,730,CW,14,MUTED)

        # 7: All supplied coefficients, paired sample sizes and limitations.
        y=self.page('04 / The evidence behind the hypothesis', 'Why GWRE might participate in the same move')
        y=self.p(b[4][1],M,y,CW,17)
        for line in b[4][2].splitlines():
            y=self.p(line,M,y+13,CW,15)
        y=self.table(b[4][3],M,y+23,[CW*.17,CW*.16,CW*.16,CW*.16,CW*.16,CW*.19],size=13,
            headers=['Pair','Adjusted r | 60','Adjusted r | 126','Adjusted r | 252','Spearman r | 60','Adjusted r | 60\nafter day removal'])
        y=self.p(b[4][4],M,y+20,CW,13,MUTED)
        y=self.p(b[4][5],M,y+17,CW,15)
        self.p(b[4][6],M,y+20,CW,15)

        # 8: GWRE gets a larger chart, alongside the complete saved snapshot.
        y=self.page('05 / The lagging candidate', "GWRE's chart must begin to support the hypothesis")
        chart_w=755
        table_x=M+chart_w+22
        side_w=CW-chart_w-22
        chart_end=self.chart('GWRE.png',M,y,chart_w)
        end=self.table(b[5][2],table_x,y,[side_w*.66,side_w*.34],size=12)
        self.p('The saved 20-day average is a checkpoint; it changes as new sessions arrive.',table_x,end+21,side_w,14,TEAL)
        self.p(b[5][3],M,chart_end+25,CW,17)

        # 9: Keep decision criteria separate from an unconfirmed trade setup.
        y=self.page('06 / What would confirm the idea', 'A conditional watch, awaiting a reversal setup')
        # Text comparison table uses left alignment in both columns.
        rows=parse_table(b[5][4])
        styles=[]
        for i,row in enumerate(rows):
            styles.append([Paragraph(formatted(cell),ParagraphStyle('check',fontName='Arial-Bold' if i==0 else 'Arial',fontSize=16 if i==0 else 15,leading=22,textColor=TEAL if i==0 else INK)) for cell in row])
        t=Table(styles,colWidths=[CW/2,CW/2])
        t.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,-1),CARD),('VALIGN',(0,0),(-1,-1),'TOP'),('LEFTPADDING',(0,0),(-1,-1),18),('RIGHTPADDING',(0,0),(-1,-1),18),('TOPPADDING',(0,0),(-1,-1),17),('BOTTOMPADDING',(0,0),(-1,-1),17),('LINEBELOW',(0,0),(-1,-1),.5,EDGE),('LINEAFTER',(0,0),(0,-1),.5,EDGE)]))
        _,ht=t.wrap(CW,H)
        assert y+ht < H-42
        t.drawOn(self.c,M,H-y-ht)
        y=self.p(b[5][5],M,y+ht+24,CW,16)
        y=self.p(b[5][8],M,y+34,CW,12,MUTED)
        self.p('Source package: report.md, evidence.json and the original chart images. This PDF only changes presentation; it uses the saved November 16 analysis and November 13 price cutoff.',M,y+18,CW,12,MUTED)
        assert self.num==TOTAL


def render_rotation_pdf(report_dir: Path, output: Path) -> None:
    font_root=Path('/System/Library/Fonts/Supplemental')
    pdfmetrics.registerFont(TTFont('Arial',str(font_root/'Arial.ttf')))
    pdfmetrics.registerFont(TTFont('Arial-Bold',str(font_root/'Arial Bold.ttf')))
    pdfmetrics.registerFontFamily('Arial',normal='Arial',bold='Arial-Bold',italic='Arial',boldItalic='Arial-Bold')
    output.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(prefix='rotation-',suffix='.pdf',dir=output.parent)
    os.close(fd)
    try:
        c=Canvas(tmp,pagesize=(W,H),pageCompression=1)
        c.setTitle('Market rotation and the GWRE catch-up hypothesis')
        c.setAuthor('Market Analysis')
        c.setSubject('Saved analysis through 13 November 2026; presentation generated 17 November 2026')
        Presentation(c,report_dir).render()
        c.save()
        os.chmod(tmp,0o644)
        os.replace(tmp,output)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    print(output)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('report_dir',type=Path)
    parser.add_argument('output',type=Path)
    args=parser.parse_args()
    render_rotation_pdf(args.report_dir,args.output)
