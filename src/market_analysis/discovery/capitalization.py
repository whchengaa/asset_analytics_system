"""Map capitalization provenance to completed exchange sessions."""
import math

import pandas as pd

from ..valuations import positive_number


CLOSE_TIMESTAMP_TOLERANCE = pd.Timedelta(minutes=2)


def provider_time(value):
    if not value:
        return None
    try:
        stamp = pd.to_datetime(value, unit="s", utc=True) if isinstance(value, (int, float)) else pd.Timestamp(value)
        return stamp.tz_convert("UTC") if stamp.tzinfo is not None and not pd.isna(stamp) else None
    except (ValueError, OverflowError, TypeError, AttributeError):
        return None


def profile_cap(profile):
    raw = profile["raw"]
    return {"market_cap": raw.get("marketCap"), "market_cap_currency": raw.get("currency"),
            "fetched_at": profile["available_at"], "source": profile["source"],
            "regular_market_time": raw.get("regularMarketTime"),
            "regular_market_price": raw.get("regularMarketPrice"),
            "source_quote_session": raw.get("sourceQuoteSession"),
            "profile_sha256": profile["sha256"]}


def cap_session(snapshot, market, clock, *, closes=None, splits=None, dated_quote_match_relative=0.001):
    """Require a close-linked quote or a unique match to independently cached closes."""
    expected = clock.latest_completed(market)
    out = {"represented_session": None, "expected_cap_session": str(expected.date()), "cap_timestamp": None,
           "source_quote_session": snapshot.get("source_quote_session"), "cap_mark_to_close_factor": None,
           "reference_price_disagreement": None,
           "cap_session_provenance": "unknown", "cap_status": "unverified", "cap_reason": "unknown_cap_session"}
    if positive_number(snapshot.get("market_cap")) is None:
        return {**out, "cap_status": "missing", "cap_reason": "missing_market_cap"}
    fetched = provider_time(snapshot.get("fetched_at"))
    if fetched is None or fetched > clock.now:
        return {**out, "cap_reason": "invalid_snapshot_time"}

    quote = provider_time(snapshot.get("regular_market_time"))
    schedule = clock.schedule(market)
    observed = None
    if quote is not None:
        out["cap_timestamp"] = quote.isoformat()
        # Use actual exchange open and close. The provider can stamp the official close a few seconds late.
        if quote > fetched:
            return {**out, "cap_reason": "quote_after_retrieval"}
        lag = quote - schedule["close"]
        near = schedule.loc[lag.ge(pd.Timedelta(0)) & lag.le(CLOSE_TIMESTAMP_TOLERANCE)]
        if not near.empty:
            observed = near.index[-1]
            out["cap_session_provenance"] = "provider_regular_close_timestamp"
        elif "open" in schedule:
            open_session = schedule.loc[schedule["open"].le(quote) & schedule["close"].gt(quote)]
            if not open_session.empty:
                out["represented_session"] = str(open_session.index[-1].date())
                return {**out, "cap_session_provenance": "provider_intraday_timestamp", "cap_reason": "intraday_cap_quote"}

    if observed is None and closes is not None and quote is None:
        price = positive_number(snapshot.get("regular_market_price"))
        ended = schedule.loc[schedule["close"].le(fetched)].index[-5:]
        recorded = closes.reindex(ended).dropna()
        source_day = snapshot.get("source_quote_session")
        announced = pd.Timestamp(source_day) if source_day else None
        if price and announced in recorded.index:
            out["reference_price_disagreement"] = float(recorded.at[announced] / price - 1)
        if (price and announced in recorded.index
                and math.isclose(recorded.at[announced], price, rel_tol=dated_quote_match_relative, abs_tol=0.005)):
            observed = announced
            out["cap_session_provenance"] = "dated_provider_close_corroborated_by_cached_price"
            sessions = schedule.loc[:expected].index[-2:]
            # Limit a current mark to the immediately preceding session's implied shares.
            if (len(sessions) == 2 and observed == sessions[0] and expected in recorded.index
                    and splits is not None and expected in splits.index and splits.at[expected] == 0):
                out["cap_mark_to_close_factor"] = float(recorded.at[expected] / recorded.at[announced])
                out["cap_session_provenance"] = "inferred_prior_session_shares_at_latest_close"
                observed = expected
        elif price is not None and source_day is None and len(recorded) == len(ended) and len(ended) >= 2:
            consistent = recorded.map(lambda close: math.isclose(close, price, rel_tol=1e-5, abs_tol=0.005))
            if consistent.sum() == 1:
                observed = consistent[consistent].index[0]
                out["cap_session_provenance"] = "inferred_unique_regular_close_price_match"

    if observed is not None:
        out["represented_session"] = str(observed.date())
        if observed > expected:
            out.update(cap_status="unverified", cap_reason="cap_session_not_completed_at_cutoff")
        elif observed < expected:
            out.update(cap_status="stale", cap_reason="stale_cap_session")
        else:
            out.update(cap_status="fresh", cap_reason="available")
    return out
