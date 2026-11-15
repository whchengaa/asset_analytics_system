"""Freeze completed-session cache inputs and measure weekly relative movement.

Uses the authoritative MarketReport/YahooProvider for optional missing-tail
updates, price_frame for adjustment, and never plots charts.
"""
from __future__ import annotations

import argparse
from dataclasses import replace
import hashlib
import io
import itertools
import json
from pathlib import Path

import numpy as np
import pandas as pd

from market_analysis.config import ReportConfig
from market_analysis.calendars import utc_timestamp
from market_analysis.engine import MarketReport
from market_analysis.instruments import Instrument
from market_analysis.paths import PROJECT_DIR
from market_analysis.prices import price_frame
from market_analysis.provider import YahooProvider
from market_analysis.storage import atomic_csv
from market_analysis.utils import atomic_json


def cached_inputs(watchlist):
    cache = PROJECT_DIR / "data/market_cache/yahoo/daily/parquet"
    result = []
    for row in watchlist:
        path = cache / f"{row['symbol']}.parquet"
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        meta = json.loads(path.with_suffix('.json').read_text())
        if digest != meta.get('sha256'):
            raise RuntimeError(f"Concurrent or invalid cache write: {row['symbol']}; retry snapshot")
        frame = pd.read_parquet(io.BytesIO(raw))
        frame.index = pd.to_datetime(frame.index).tz_localize(None).normalize()
        result.append((row, path, raw, digest, meta, frame.sort_index()))
    return result


def refresh_missing(watchlist, end, output):
    before = cached_inputs(watchlist)
    missing = [r for r in before if pd.Timestamp(end) not in r[-1].index]
    atomic_json(output / 'coverage_before.json', [dict(symbol=r[0]['symbol'], latest=str(r[-1].index.max().date()), friday_present=pd.Timestamp(end) in r[-1].index) for r in before])
    if not missing:
        print('Every symbol already has the requested Friday bar.', flush=True)
        return
    # Use actual request time for retry cooldowns. Analysis is independently
    # capped at end; current metadata must not be compared to a past clock.
    as_of = utc_timestamp().isoformat()
    settings = ReportConfig(as_of=as_of, fetch_start='2026-06-01',
        retry_stale_minutes=0, full_refresh_days=3650, extended_quotes=False,
        download_threads=2, download_batch_size=10, quarantine_invalid_rows=True,
        output_dir=output)
    instruments = []
    for row, _, _, _, meta, _ in missing:
        item = Instrument(**{k: meta[k] for k in Instrument.__dataclass_fields__ if k in meta})
        instruments.append(replace(item, category=row['category']))
    provider = YahooProvider(settings)
    print('Updating missing Friday bars:', ', '.join(i.symbol for i in instruments), flush=True)
    with provider.guard.job():
        report = MarketReport(settings, instruments, provider=provider)
        status = report.update()
    atomic_csv(status, output / 'refresh_status.csv', index=False)
    atomic_json(output / 'refresh_summary.json', dict(symbols=[i.symbol for i in instruments], http_requests=provider.guard.requests, as_of=as_of, status=status.to_dict('records')))
    print(status.to_string(index=False), flush=True)


def finite(value):
    return float(value) if pd.notna(value) and np.isfinite(value) else None


def report_inputs(watchlist, source_report):
    """Read a frozen standard report export; its OHLC is already adjusted."""
    manifest = json.loads((source_report / 'manifest.json').read_text())
    if manifest['price_basis'] != 'adjusted':
        raise ValueError('Weekly movement requires adjusted report exports')
    metadata = {r['symbol']: r for r in manifest['instruments']}
    exports = {r['symbol']: r for r in manifest['chart_files'] if r['timeframe'] == 'daily'}
    result = []
    for row in watchlist:
        symbol = row['symbol']
        entry = exports[symbol]
        if entry['category'] != row['category']:
            raise ValueError(f'Category mismatch for {symbol}')
        path = source_report / entry['csv']
        raw = path.read_bytes()
        frame = pd.read_csv(io.BytesIO(raw), parse_dates=['Date']).set_index('Date')
        frame.index = pd.to_datetime(frame.index).tz_localize(None).normalize()
        if not frame.index.is_unique or not frame.index.is_monotonic_increasing:
            raise ValueError(f'Invalid export dates: {symbol}')
        result.append((row, path, raw, hashlib.sha256(raw).hexdigest(), metadata[symbol], frame))
    return result


def analyze(watchlist, base, end, output, source_report=None):
    inputs = report_inputs(watchlist, source_report) if source_report else cached_inputs(watchlist)
    frames, records, provenance = {}, [], []
    for row, path, raw, digest, meta, frame in inputs:
        frozen = output / ('report_snapshots' if source_report else 'cache_snapshots') / f"{row['symbol']}{path.suffix}"
        frozen.parent.mkdir(parents=True, exist_ok=True)
        temp = frozen.with_suffix('.tmp'); temp.write_bytes(raw); temp.replace(frozen)
        atomic_json(frozen.with_suffix('.json'), meta)
        # Standard chart exports already use the authoritative renderer's
        # adjusted prices. Never adjust them a second time.
        all_prices = frame if source_report else price_frame(frame, 'adjusted')
        f = all_prices.loc[:end]
        frames[row['symbol']] = f
        before = f.loc[:base]
        week = f.loc[pd.Timestamp(base)+pd.Timedelta(days=1):end]
        baseline = before.tail(20)
        last = f.iloc[-1]
        ret = f.Close.pct_change(fill_method=None)*100
        vol = week.Volume
        vbase = baseline.Volume.mean()
        has_volume = len(baseline)==20 and (baseline.Volume>0).sum()>=15 and vbase>0 and (vol>0).any()
        ratios = vol/vbase if has_volume else pd.Series(dtype=float)
        wr = ret.reindex(week.index)
        peakdate = ratios.idxmax() if len(ratios) else None
        friday = f.loc[pd.Timestamp(end)] if pd.Timestamp(end) in f.index else None
        dataset_last = all_prices.iloc[-1]
        dataset_ret = all_prices.Close.pct_change(fill_method=None)*100
        r = dict(**row, name=meta.get('name',row['symbol']), market=meta['market'],currency=meta['currency'],asset_type=meta['asset_type'],
            base_date=str(before.index[-1].date()),date=str(last.name.date()),cache_latest=str(frame.index.max().date()),
            base=float(before.Close.iloc[-1]),close=float(last.Close), friday_complete=friday is not None,
            latest_return=float((last.Close/before.Close.iloc[-1]-1)*100),
            weekly_return=float((friday.Close/before.Close.iloc[-1]-1)*100) if friday is not None else None,
            week_sessions=len(week),session_change=finite(ret.iloc[-1]),
            friday_return=finite(ret.get(pd.Timestamp(end))),
            above_ma50=bool(last.Close>f.Close.rolling(50).mean().iloc[-1]),
            dataset_latest_date=str(dataset_last.name.date()),dataset_latest_close=float(dataset_last.Close),
            dataset_latest_session_return=finite(dataset_ret.iloc[-1]),
            since_friday_return=float((dataset_last.Close/friday.Close-1)*100) if friday is not None else None,
            week_volume_ratio=finite(ratios.mean()) if len(ratios) else None,
            friday_volume_ratio=finite(ratios.get(pd.Timestamp(end))) if len(ratios) else None,
            volume_baseline=float(vbase) if has_volume else None,week_avg_volume=finite(vol.mean()) if has_volume else None,
            peak_volume_date=str(peakdate.date()) if peakdate is not None else None,
            peak_volume_ratio=finite(ratios.max()) if len(ratios) else None,
            peak_volume_return=finite(ret.get(peakdate)) if peakdate is not None else None,
            up_volume_share=finite(vol.loc[wr>0].sum()/vol.sum()*100) if has_volume and vol.sum()>0 else None,
            daily=[dict(date=str(d.date()),return_pct=finite(ret.get(d)),volume=finite(f.loc[d,'Volume']),vol_ratio=finite(ratios.get(d))) for d in week.index],
            data_exception='Provider corrected the Nov 5 discontinuity, but quote scale/contract identity remains unverified; excluded from cross-asset outlier ranking' if row['symbol']=='QC=F' else None)
        r['volume_quality'] = 'valid'
        if not has_volume:
            r['volume_quality'] = 'Missing/zero or insufficient baseline volume'
        elif (vol<=0).any() or vol.isna().any():
            r['volume_quality'] = 'Missing/zero weekly volume; no complete-week ratio'
        elif meta['asset_type']=='future':
            r['volume_quality'] = 'Futures contract-roll comparability unverified; Friday volume repeats Thursday'
        if r['volume_quality']!='valid':
            r['raw_week_volume_ratio']=r['week_volume_ratio']
            r['raw_friday_volume_ratio']=r['friday_volume_ratio']
            r['week_volume_ratio']=None; r['friday_volume_ratio']=None; r['up_volume_share']=None
        records.append(r)
        provenance.append(dict(symbol=row['symbol'],source=str(path),sha256=digest,snapshot=str(frozen),last_check_at=meta.get('last_check_at')))
    cats={}
    for category in dict.fromkeys(r['category'] for r in records):
        members=[r for r in records if r['category']==category]
        valid=[r for r in members if r['friday_complete'] and not r['data_exception']]
        med=float(np.median([r['weekly_return'] for r in valid])) if valid else None
        mad=float(np.median([abs(r['weekly_return']-med) for r in valid])) if valid else None
        threshold=max(5.,2.5*mad) if mad is not None else None
        for r in members:
            value=r['weekly_return']
            r['median_gap_pp']=value-med if value is not None and med is not None and not r['data_exception'] else None
            r['opposite_direction']=bool(value*med<0) if value is not None and med is not None else False
            r['large_relative_move']=bool(abs(value-med)>=threshold) if value is not None and threshold is not None and not r['data_exception'] else False
        pairs=[]
        for a,b in itertools.combinations(valid,2):
            if a['asset_type']=='sovereign_yield' or b['asset_type']=='sovereign_yield': continue
            fa,fb=frames[a['symbol']],frames[b['symbol']]
            prices=pd.concat([fa.Close.rename('a'),fb.Close.rename('b')],axis=1,sort=True).dropna()
            # Compute both returns over identical paired-date intervals. This
            # avoids comparing a multi-day holiday return to a one-day return.
            aligned=prices.pct_change(fill_method=None).dropna()
            prior=aligned.loc[:base].tail(60)
            recent=aligned.loc[pd.Timestamp(base)+pd.Timedelta(days=1):end]
            if len(prior)<40 or len(recent)<4 or prior.a.std()==0 or prior.b.std()==0: continue
            corr=prior.a.corr(prior.b)
            beta=prior.a.cov(prior.b)/prior.b.var()
            alpha=prior.a.mean()-beta*prior.b.mean()
            fitted=alpha+beta*recent.b
            predicted=(np.prod(1+fitted)-1)*100
            residual=a['weekly_return']-predicted
            pairs.append(dict(a=a['symbol'],b=b['symbol'],prior_corr=finite(corr),prior_n=len(prior),week_corr=finite(recent.a.corr(recent.b)),week_n=len(recent),gap_pp=a['weekly_return']-b['weekly_return'],a_return=a['weekly_return'],b_return=b['weekly_return'],beta=finite(beta),regression_gap_pp=finite(residual),same_market=a['market']==b['market']))
        pairs.sort(key=lambda p:abs(p['gap_pp']),reverse=True)
        cats[category]=dict(count=len(members),valid_count=len(valid),median=med,mad=mad,outlier_threshold_pp=threshold,up=sum(r['weekly_return']>0 for r in valid),
            valid_volume=sum(r['week_volume_ratio'] is not None for r in valid),
            median_volume_ratio=finite(np.median([r['week_volume_ratio'] for r in valid if r['week_volume_ratio'] is not None])) if any(r['week_volume_ratio'] is not None for r in valid) else None,
            pairs=pairs,correlated_divergences=[p for p in pairs if p['prior_corr']>=.6 and abs(p['gap_pp'])>=5],
            ranked=[r['symbol'] for r in sorted(valid,key=lambda r:r['weekly_return'],reverse=True)])
    atomic_json(output/'movement_metrics.json',records)
    atomic_json(output/'category_metrics.json',cats)
    atomic_json(output/'snapshot_manifest.json',dict(base=base,end=end,price_basis='adjusted',source_report=str(source_report) if source_report else None,volume_basis='exported shares; prior 20 sessions ending base',records=provenance))
    for category, c in cats.items():
        print('\n'+category, 'median',round(c['median'],2),'up',c['up'],'/',c['valid_count'])
        for r in sorted([r for r in records if r['category']==category],key=lambda r:r['weekly_return'] if r['weekly_return'] is not None else -999,reverse=True):
            print(r['symbol'],f"{r['latest_return']:+.2f}%",'Fri',r['date'],'V',round(r['week_volume_ratio'],2) if r['week_volume_ratio'] else None,'FriRet',round(r['friday_return'],2) if r['friday_return'] is not None else None)
        for p in c['correlated_divergences'][:4]: print('PAIR',p)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--base',default='2026-10-30');parser.add_argument('--end',default='2026-11-06')
    parser.add_argument('--folder',type=Path,required=True);parser.add_argument('--refresh-missing',action='store_true')
    parser.add_argument('--source-report',type=Path,help='Use this standard report folder instead of the active cache')
    args=parser.parse_args();args.folder.mkdir(parents=True,exist_ok=True)
    watch=[r for r in json.loads((PROJECT_DIR/'config/watchlist.json').read_text()) if r['enabled']]
    if args.source_report and args.refresh_missing:
        parser.error('--source-report is a frozen input and cannot be combined with --refresh-missing')
    if args.refresh_missing:refresh_missing(watch,args.end,args.folder)
    analyze(watch,args.base,args.end,args.folder,args.source_report)


if __name__=='__main__':main()
