"""Completed-session benchmark context using the authoritative shared cache."""
from market_analysis.storage import atomic_csv
from urllib.parse import quote
import pandas as pd
from ..config import ReportConfig
from ..paths import CACHE_DIR, project_output

BENCHMARKS = (
    "^GSPC",
    "^IXIC",
    "^NDX",
    "^VIX",
    "^TNX",
    "QQQ",
    "SOXX",
    "XLK",
    "XLV",
    "XLE",
    "XLI",
    "XLP",
    "XLU",
    "BZ=F",
    "GC=F",
)


def build_price_context(folder, session, *, symbols=BENCHMARKS, data_mode="update", provider=None):
    folder = project_output(folder)
    folder.mkdir(parents=True, exist_ok=True)
    as_of = (pd.Timestamp(session).tz_localize("UTC") + pd.Timedelta(days=1, hours=6)).isoformat()
    config = ReportConfig(
        as_of=as_of,
        data_mode=data_mode,
        price_basis="provider_close",
        cache_dir=CACHE_DIR,
        output_dir=folder,
        export_pdf=False,
    )
    # Resolve through the same metadata rules as charts; no independent download logic.
    from ..instruments import resolve_watchlist
    from ..engine import MarketReport

    rows = [{"symbol": s, "category": "Macro", "enabled": True} for s in symbols]
    report = MarketReport(config, resolve_watchlist(rows, config, provider=provider), provider=provider)
    status = report.update()
    result = []
    for symbol in symbols:
        bars = report.bars(symbol, "daily")
        if len(bars) < 2 or str(bars.index[-1].date()) != session:
            raise RuntimeError(
                f"{symbol}: expected completed session {session}; inspect {status.to_dict('records')}"
            )
        atomic_csv(
            report.frames[symbol], folder / f"benchmark_{symbol.replace('^', '').replace('=', '_')}.csv"
        )
        last, prior = bars.iloc[-1], bars.iloc[-2]
        result.append(
            dict(
                symbol=symbol,
                date=session,
                close=float(last.Close),
                previous_close=float(prior.Close),
                day_change_pct=float((last.Close / prior.Close - 1) * 100),
                ma20=float(last.SMA_20),
                ma200=float(last.SMA_200),
                source_url=f"https://finance.yahoo.com/quote/{quote(symbol, safe='')}/history/",
            )
        )
    table = pd.DataFrame(result)
    atomic_csv(table, folder / "benchmark_snapshot.csv", index=False)
    return table
