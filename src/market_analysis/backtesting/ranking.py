"""Stable top candidates from a symbol-ordered score matrix."""
import numpy as np


def ranked_candidates(scores, count, eligible=None):
    """Return symbol indices ordered by decreasing finite score, padded with -1."""
    values = np.asarray(scores)
    if values.ndim < 1 or type(count) is not int or count < 1:
        raise ValueError("Candidate scores and a positive integer limit are required")
    finite = np.isfinite(values)
    if eligible is not None:
        finite &= eligible
    ranked = np.where(finite, values, -np.inf)
    order = np.argsort(-ranked, axis=-1, kind="stable")[..., :count]
    selected = np.where(np.take_along_axis(finite, order, axis=-1), order, -1)
    result = np.full((*values.shape[:-1], count), -1, dtype="int32")
    result[..., :selected.shape[-1]] = selected
    return result


def tenbagger_candidates(quotes, scores, count, destination):
    """Write the four frozen capitalization policies using bounded memory."""
    features, sessions, symbols = scores.shape
    if quotes.shape[:2] != (sessions, symbols) or quotes.shape[-1] < 12:
        raise ValueError("Quotes and candidate scores do not describe the same panel")
    result = np.lib.format.open_memmap(destination, mode="w+", dtype="int32",
                                       shape=(4, features, sessions, count))
    for start in range(0, sessions, 160):
        batch = slice(start, min(start + 160, sessions))
        cap, dated = quotes[batch, :, 10], quotes[batch, :, 11]
        lanes = (None, cap >= 1e9, (cap >= 1e9) & (cap <= 30e9), dated >= 1e9)
        for feature in range(features):
            for lane, mask in enumerate(lanes):
                result[lane, feature, batch] = ranked_candidates(scores[feature, batch], count, mask)
    result.flush()
