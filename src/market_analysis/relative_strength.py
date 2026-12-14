"""Fred6724's RS Rating score and seven-cutoff conversion."""

import numpy as np
import pandas as pd


RS_LOOKBACKS = (63, 126, 189, 252)
RS_WEIGHTS = (0.4, 0.2, 0.2, 0.2)
RS_METHOD = "fred6724-v1"
RS_PERCENTILES = (98, 89, 69, 49, 29, 9, 1)
RS_BANDS = ((98, 90, .33), (89, 70, 2.1), (69, 50, 0),
            (49, 30, 0), (29, 10, 0), (9, 2, 0))
REGIONAL_BENCHMARKS = {
    "US": ("SPY", "US", "S&P 500"),
    "HK": ("2800.HK", "HK", "Hang Seng"),
    "SH": ("510300.SS", "SH", "CSI 300"),
    "SZ": ("510300.SS", "SH", "CSI 300"),
    "KR": ("069500.KS", "KR", "KOSPI 200"),
    "JP": ("1306.T", "JP", "TOPIX"),
    "TW": ("0050.TW", "TW", "FTSE TWSE Taiwan 50"),
}
RS_BENCHMARKS = {
    **REGIONAL_BENCHMARKS,
    "US": ("^GSPC", "US", "S&P 500 Index"),
    "JP": ("1308.T", "JP", "TOPIX"),
}


def fred_scores(closes, benchmark, *, short_history=()):
    """Score columns on a common exchange calendar without filling missing closes.

    A verified IPO can use its first bar for the longer, unavailable lookbacks.
    The benchmark uses that same endpoint, as it does in the Pine script.
    """
    values = closes.to_numpy(dtype=float)
    reference = benchmark.reindex(closes.index).to_numpy(dtype=float)
    row = np.arange(len(closes))[:, None]
    column = np.arange(len(closes.columns))
    first = np.argmax(np.isfinite(values) & (values > 0), axis=0)
    use_first = closes.columns.isin(short_history)
    stock_growth = np.zeros_like(values)
    benchmark_growth = np.zeros_like(values)
    with np.errstate(divide="ignore", invalid="ignore"):
        for lookback, weight in zip(RS_LOOKBACKS, RS_WEIGHTS, strict=True):
            endpoint = np.where(use_first, np.maximum(row - lookback, first), row - lookback)
            valid = (endpoint >= 0) & (row >= first)
            endpoint = endpoint.clip(min=0)
            stock_growth += weight * np.where(valid, values / values[endpoint, column], np.nan)
            benchmark_growth += weight * np.where(valid, reference[:, None] / reference[endpoint], np.nan)
        score = 100 * stock_growth / benchmark_growth
    return pd.DataFrame(np.where(np.isfinite(score) & (score > 0), score, np.nan),
                        index=closes.index, columns=closes.columns)


def fred_cutoffs(scores):
    """Use the publisher's qcut buckets and the highest score in each anchor bucket."""
    scores = scores.dropna().loc[lambda values: values.between(0, 590, inclusive="neither")]
    if scores.size < len(RS_PERCENTILES):
        return None
    buckets = scores.groupby(pd.qcut(scores, 100, labels=False, duplicates="drop")).max()
    if not len(buckets):
        return None
    anchors = buckets.reindex(RS_PERCENTILES, method="nearest").to_numpy(dtype=float)
    return anchors if (np.diff(anchors) < 0).all() else None


def fred_ratings(scores, cutoffs):
    """Apply the Pine rating bands and round the positive display value to 1–99."""
    result = np.full(np.shape(scores), np.nan)
    if cutoffs is None:
        return result
    cutoffs = np.asarray(cutoffs, dtype=float)
    if cutoffs.shape != (7,) or not np.isfinite(cutoffs).all() or (np.diff(cutoffs) >= 0).any():
        raise ValueError("Fred6724 requires seven descending cutoffs")
    score = np.asarray(scores, dtype=float)
    result = np.where(score >= cutoffs[0], 99, result)
    result = np.where(score <= cutoffs[-1], 1, result)
    for (upper, lower, calibration), high, low in zip(RS_BANDS, cutoffs[:-1], cutoffs[1:], strict=True):
        selected = (score < high) & (score >= low)
        if not selected.any():
            continue
        if high - 1 == low:
            continue
        current = score[selected]
        numerator = np.minimum(current + (current - low) * calibration, high - 1)
        k1, k2 = low / lower, (high - 1) / upper
        denominator = k1 - (k1 - k2) / (high - 1 - low) * (current - low)
        result[selected] = np.floor(np.clip(numerator / denominator, lower, upper) + .5)
    return result
