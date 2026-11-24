"""Create the INTU fundamental presentation from the existing Markdown and charts."""
from __future__ import annotations

import argparse
import html
import os
from pathlib import Path
import re
import tempfile

from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Paragraph, Table, TableStyle

from .rotation_presentation_pdf import (
    Presentation, BG, CARD, INK, MUTED, TEAL, EDGE, W, H, M, CW, parse_table,
)


def inline(text):
    text=text.replace('\u2013','-').replace('\u2014','-').replace('\u2011','-')
    text=html.escape(text.strip())
    def link(m):
        label,url=m.groups()
        if url.startswith('https://'):
            return f'<a href="{url}" color="#85E4CE"><u>{label}</u></a>'
        if 'Gaetano_substack' in url:
            return f'<a href="https://gaetanoresearch.substack.com/p/the-ai-selloff-anthropics-growth" color="#85E4CE"><u>{label}</u></a>'
        return label
    text=re.sub(r'\[([^\]]+)\]\(([^)]+)\)',link,text)
    text=re.sub(r'\*\*(.*?)\*\*',r'<b>\1</b>',text)
    return text.replace('\n','<br/>')


class FundamentalPresentation(Presentation):
    def p(self,text,x,top,width,size=15,color=INK,leading=None):
        para=Paragraph(inline(text),ParagraphStyle('body',fontName='Arial',fontSize=size,
            leading=leading or size*1.4,textColor=color))
        _,height=para.wrap(width,H)
        assert top+height < H-42,(self.num,'paragraph overflow',top,height)
        para.drawOn(self.c,x,H-top-height)
        return top+height

    def prose_table(self,text,top,fractions,size=15):
        rows=parse_table(text); data=[]
        for i,row in enumerate(rows):
            style=ParagraphStyle('cell',fontName='Arial-Bold' if i==0 else 'Arial',
                fontSize=size,leading=size*1.35,textColor=TEAL if i==0 else INK)
            data.append([Paragraph(inline(cell),style) for cell in row])
        t=Table(data,colWidths=[CW*f for f in fractions])
        t.setStyle(TableStyle([
            ('BACKGROUND',(0,0),(-1,-1),CARD),('VALIGN',(0,0),(-1,-1),'TOP'),
            ('LEFTPADDING',(0,0),(-1,-1),16),('RIGHTPADDING',(0,0),(-1,-1),16),
            ('TOPPADDING',(0,0),(-1,-1),13),('BOTTOMPADDING',(0,0),(-1,-1),13),
            ('LINEBELOW',(0,0),(-1,-1),.5,EDGE),
        ]))
        _,height=t.wrap(CW,H)
        assert top+height < H-42,(self.num,'table overflow',top,height)
        t.drawOn(self.c,M,H-top-height)
        return top+height

    def render(self):
        b=self.blocks
        assert len(b)==9
        y=self.page('01 / Overall market','INTU: can earnings unlock a catch-up?',
            'One-candidate presentation draft | 17 November 2026 | Market data through 13 November US close')
        y=self.p(b[0][2],M,y,CW,15)
        y=self.table(b[1][1],M,y+17,[CW*.28,CW*.24,CW*.24,CW*.24],size=13)
        y=self.p(b[1][2],M,y+16,CW,15)
        self.pair(['SPY.png','QQQ.png'],y+20)

        y=self.page('02 / Sector movement','Financials and staples lead the monthly advance')
        y=self.table(b[2][1],M,y,[CW*.28,CW*.24,CW*.24,CW*.24],size=14)
        sector_intro,sector_rest=b[2][2].split(' INTU belongs',1)
        y=self.p(sector_intro,M,y+20,CW,17)
        self.pair(['XLF.png','XLP.png'],y+28)

        y=self.page('02 / Software context','The candidate sits inside a weak software sector')
        y=self.p('INTU belongs'+sector_rest,M,y,CW,17)
        end=self.pair(['XLK.png','IGV.png'],y+32)
        self.p('Charts retain MA10, MA20, MA50, MA150, MA200, RSI(14), volume bars and the 50-day volume average.',M,end+25,CW,13,MUTED)

        y=self.page('03 / The moving group','Vertex and BILL advanced; Intuit barely moved last week')
        y=self.p(b[3][1],M,y,CW,15)
        y=self.table(b[3][2],M,y+17,[CW*.15,CW*.18,CW*.17,CW*.32,CW*.18],size=13,
            highlight_last=True,headers=['Stock','1 month','Latest week','Volume / preceding 50-session average','RSI(14)'])
        y=self.p(b[3][3],M,y+18,CW,15)
        self.chart('relative_performance.png',M,y+20,CW,max_height=H-60-y-20)

        y=self.page('04 / Peer fundamentals',"What actually supports the leaders' moves?")
        y=self.p(b[4][1],M,y,CW,15)
        y=self.prose_table(b[4][2],y+17,[.20,.45,.35],size=14)
        y=self.p(b[4][3],M,y+16,CW,13,MUTED)
        self.pair(['BILL.png','VERX.png'],y+20)

        y=self.page('05 / Intuit fundamentals',"The business case and the reasons it may still lag")
        y=self.p(b[5][1],M,y,CW,16)
        y=self.prose_table(b[5][2],y+23,[.56,.44],size=16)
        y=self.p(b[5][3],M,y+24,CW,15)
        y=self.p(b[5][4],M,y+23,CW,16)
        self.p(b[5][5],M,y+24,CW,16)

        y=self.page('06 / Correlation evidence','A measurable relationship; catch-up still needs confirmation')
        y=self.p(b[4][4],M,y,CW,18)
        y=self.table(b[6][1],M,y+33,[CW*.17,CW*.16,CW*.16,CW*.16,CW*.16,CW*.19],size=15,
            headers=['Pair','Adjusted r | 60 sessions','Adjusted r | 126','Adjusted r | 252','Spearman r | 60','Adjusted r | 60\nafter day removal'])
        y=self.p(b[6][2],M,y+29,CW,16,MUTED)
        self.p(b[6][3],M,y+26,CW,18)

        y=self.page('07 / Price and payoff','INTU: modest stabilization, limited confirmation')
        chart_w=755; side_x=M+chart_w+22; side_w=CW-chart_w-22
        end=self.chart('INTU.png',M,y,chart_w)
        t_end=self.table(b[7][2],side_x,y,[side_w*.61,side_w*.39],size=12)
        self.p('Saved state: potential follower / watch.\nNearest-supply payoff: 0.40R before costs.',side_x,t_end+22,side_w,14,TEAL)
        end=self.p(b[7][3],M,end+18,CW,15)
        self.p(b[7][4],M,end+16,CW,15)

        y=self.page('08 / The next evidence','Earnings on November 19 will test the thesis')
        y=self.p(b[8][1],M,y,CW,15)
        y=self.prose_table(b[8][2],y+19,[.5,.5],size=14)
        y=self.p(b[8][3],M,y+22,CW,16)
        y=self.p(b[8][5],M,y+25,CW,11,MUTED)
        self.p('Fundamental sources were published before the November 13 price cutoff and reviewed November 17. Underlined source labels link to the original articles and company disclosures.',M,y+12,CW,11,MUTED)
        assert self.num==9


def render_pdf(report_dir,output):
    fonts=Path('/System/Library/Fonts/Supplemental')
    pdfmetrics.registerFont(TTFont('Arial',str(fonts/'Arial.ttf')))
    pdfmetrics.registerFont(TTFont('Arial-Bold',str(fonts/'Arial Bold.ttf')))
    pdfmetrics.registerFontFamily('Arial',normal='Arial',bold='Arial-Bold',italic='Arial',boldItalic='Arial-Bold')
    output.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(prefix='intu-',suffix='.pdf',dir=output.parent);os.close(fd)
    try:
        c=Canvas(tmp,pagesize=(W,H),pageCompression=1)
        c.setTitle('INTU: can earnings unlock a catch-up in financial software?')
        c.setAuthor('Market Analysis')
        c.setSubject('Fundamental candidate draft; prices through 13 November 2026')
        FundamentalPresentation(c,report_dir).render();c.save()
        os.chmod(tmp,0o644);os.replace(tmp,output)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
    print(output)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('report_dir',type=Path);p.add_argument('output',type=Path)
    a=p.parse_args();render_pdf(a.report_dir,a.output)
