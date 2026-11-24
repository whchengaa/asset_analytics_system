"""Render a small presentation chart pack from a frozen discovery run."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path

os.environ.setdefault("MPLBACKEND", "Agg")

import pandas as pd
from PIL import Image
from market_analysis.charts import plotting
from market_analysis.instruments import Instrument
from market_analysis.reports.charts import render_saved_frame
from market_analysis.utils import atomic_json


def build(report_dir: Path, run_dir: Path):
    root=run_dir.resolve().parents[3]
    data=json.loads((report_dir/'evidence.json').read_text())
    obs={x['symbol']:x for x in data['observations']}
    inputs=json.loads((run_dir/'inputs.json').read_text())['prices']
    charts=report_dir/'charts'; charts.mkdir(parents=True,exist_ok=True)
    frames={}; sources={}; audits={}
    for sym in ['SPY','QQQ','XLF','XLP','XLK','IGV','XSW','INTU','BILL','VERX']:
        src=inputs[sym]; path=root/src['object']
        assert hashlib.sha256(path.read_bytes()).hexdigest()==src['sha256'],sym
        assert obs[sym]['source_sha256']==src['sha256'],sym
        frame=pd.read_parquet(path).sort_index().loc[:data['price_cutoff']]
        assert str(frame.index[-1].date())==data['price_cutoff']
        assert abs(float(frame.Close.iloc[-1])-obs[sym]['close'])<1e-5
        frames[sym]=frame; sources[sym]=src
        target=charts/f'{sym}.png'
        instrument = Instrument(sym, obs[sym]['name'], 'US', 'USD', obs[sym]['asset_type'], 'Research')
        render_saved_frame(sym, frame, target.with_suffix(''), instrument=instrument,
                           as_of='2026-11-16T11:35:54+00:00', dpi=120)
        audits[sym]={'image_sha256':hashlib.sha256(target.read_bytes()).hexdigest(),'date':data['price_cutoff'],'price_source_sha256':src['sha256']}
    def panel(name,symbols,columns):
        imgs=[Image.open(charts/f'{s}.png').convert('RGB') for s in symbols]
        w,h=imgs[0].size; gap=20
        assert all(im.size==(w,h) for im in imgs)
        rows=(len(imgs)+columns-1)//columns
        canvas=Image.new('RGB',(columns*w+(columns-1)*gap,rows*h+(rows-1)*gap),'#131b1e')
        for i,im in enumerate(imgs):canvas.paste(im,((i%columns)*(w+gap),(i//columns)*(h+gap)))
        target=charts/name
        if target.is_symlink():target.unlink()
        canvas.save(target)
    panel('market.png',['SPY','QQQ'],2)
    panel('sectors.png',['XLF','XLP','XLK','IGV'],2)
    panel('peers.png',['BILL','VERX'],2)
    series={s:frames[s]['Adj Close'].iloc[-22:] for s in ['INTU','BILL','VERX','IGV']}
    together=pd.DataFrame(series)
    assert len(together)==22 and together.notna().all().all()
    relative=together.div(together.iloc[0]).sub(1)*100
    for s in series: assert abs(relative[s].iloc[-1]-obs[s]['returns']['21']*100)<1e-5
    plt=plotting(); fig,ax=plt.subplots(figsize=(14,6.3))
    palette={'INTU':'#f08db5','BILL':'#85e4ce','VERX':'#e8c85c','IGV':'#8b9caa'}
    for s in series:
        ax.plot(relative.index,relative[s],label=f'{s}  {relative[s].iloc[-1]:+.2f}%',color=palette[s],linewidth=2.5 if s=='INTU' else 1.8,linestyle='--' if s=='IGV' else '-')
    ax.set_title('Financial workflow software | Same 21-session window',loc='left',pad=20,fontweight='bold')
    ax.axhline(0,color='#657278',linewidth=.7)
    ax.set_ylabel('Adjusted price change (%)'); ax.grid(alpha=.3)
    ax.legend(loc='upper left',ncol=2,facecolor='#131b1e')
    fig.text(.125,.025,'Each series starts at the same close. Relative performance does not establish predictive lead-lag.',color='#afc2c6',fontsize=9)
    fig.subplots_adjust(bottom=.16,top=.88)
    fig.savefig(charts/'relative_performance.png',dpi=120);plt.close(fig)
    data['chart_source_objects']=sources
    data['chart_audit']=audits
    atomic_json(report_dir/'evidence.json',data)
    print('Rendered',len(audits),'individual charts and four comparison panels from frozen prices.')


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('report_dir', type=Path)
    p.add_argument('run_dir', type=Path)
    p.add_argument('reference_dir', type=Path, nargs='?', help=argparse.SUPPRESS)  # Legacy command line.
    a = p.parse_args()
    build(a.report_dir, a.run_dir)
