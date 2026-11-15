"""Persistent series for chart requests with identical completed source data."""
import hashlib
import io
import json

from filelock import FileLock

import pandas as pd

from .feature_cache import stable_hash
from .metrics import METRIC_VERSION
from .paths import PROJECT_DIR
from .storage import atomic_parquet
from .utils import atomic_json


def load_or_calculate_series(report, symbol, timeframe, calculate):
    raw = report.frames[symbol]
    source = report.metadata.get(symbol, {}).get("sha256")
    if source is None:
        return calculate()
    config = report.config
    item = report.by_symbol[symbol]
    expected = None
    if timeframe == "weekly":
        rule = "W-SUN" if item.market == "CRYPTO" else "W-FRI"
        weeks = report.clock.completed_weeks(item.market, rule, raw.index[0])
        expected = str(weeks.index[-1]) if not weeks.empty else None
    identity = {
        "source_sha256": source, "symbol": symbol, "market": item.market,
        "basis": config.price_basis, "timeframe": timeframe, "version": METRIC_VERSION,
        "first": str(raw.index[0]), "last": str(raw.index[-1]), "count": len(raw),
        "completed_week": expected,
        "sma": list(config.ma_windows), "volume_sma": config.volume_ma_window,
        "bb": [config.bb_window, config.bb_std, config.bb_ddof] if config.show_bollinger else None,
    }
    key = stable_hash(identity)
    folder = PROJECT_DIR / "data/feature_cache/chart_series" / stable_hash(symbol)[:24]
    slot = stable_hash({k: v for k, v in identity.items()
                        if k not in {"source_sha256", "first", "last", "count", "completed_week"}})
    if config.as_of:
        slot = stable_hash([slot, report.now.isoformat()])
    path = folder / f"{slot}.parquet"
    manifest = path.with_suffix(".json")
    try:
        saved = json.loads(manifest.read_text())
        if saved["key"] == key:
            contents = path.read_bytes()
            if hashlib.sha256(contents).hexdigest() == saved["sha256"]:
                return pd.read_parquet(io.BytesIO(contents))
    except (OSError, ValueError, KeyError):
        pass
    result = calculate()
    from .assets import sha256

    folder.mkdir(parents=True, exist_ok=True)
    with FileLock(str(path.with_suffix(".lock"))):
        atomic_parquet(result, path)
        atomic_json(manifest, {"key": key, "sha256": sha256(path), **identity})
    return result
