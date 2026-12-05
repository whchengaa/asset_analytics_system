"""FY/quarter labels, native values and provenance for the pinned Yahoo adapter."""
import math
from numbers import Real

import pandas as pd

from ..calendars import utc_timestamp
from ..network import DownloadPaused, YahooRedirectLimitExceeded

FAMILIES = {
    "valuations": "equity", "estimates": "equity", "earnings": "equity",
    "statements": "equity", "funds": "etf", "distributions": "etf",
    "shares": "equity", "holders": "equity", "insiders": "equity",
}
STATEMENTS = {
    "income": (
        "get_income_stmt",
        ("TotalRevenue", "CostOfRevenue", "GrossProfit", "OperatingIncome", "ResearchAndDevelopment",
         "InterestExpense", "PretaxIncome", "NetIncome", "EBITDA", "BasicEPS", "DilutedEPS"),
    ),
    "balance": (
        "get_balance_sheet",
        ("CashAndCashEquivalents", "Receivables", "Inventory", "CurrentAssets", "TotalAssets",
         "CurrentLiabilities", "TotalLiabilitiesNetMinorityInterest", "TotalDebt",
         "StockholdersEquity", "OrdinarySharesNumber"),
    ),
    "cashflow": (
        "get_cashflow",
        ("OperatingCashFlow", "InvestingCashFlow", "FinancingCashFlow", "CapitalExpenditure",
         "FreeCashFlow", "StockBasedCompensation", "CashDividendsPaid", "RepurchaseOfCapitalStock",
         "IssuanceOfCapitalStock"),
    ),
}
ESTIMATES = {
    "eps": "get_earnings_estimate", "revenue": "get_revenue_estimate",
    "trend": "get_eps_trend", "revisions": "get_eps_revisions",
}
HOLDERS = {
    "major": "get_major_holders", "institutional": "get_institutional_holders",
    "mutual_funds": "get_mutualfund_holders",
}
FUNDS = (
    "fund_overview", "fund_operations", "top_holdings", "asset_classes", "sector_weightings",
    "equity_holdings", "bond_holdings", "bond_ratings",
)
METADATA_FIELDS = {
    "date": "Date Reported", "start_date": "Start Date", "filing_date": "Filing Date",
}

EXPECTED_PARTS = {"valuations": 1, "estimates": len(ESTIMATES), "earnings": 2,
                  "statements": 2 * len(STATEMENTS), "funds": len(FUNDS) + 1,
                  "distributions": 1, "shares": 1, "holders": len(HOLDERS), "insiders": 1}


def clean(value):
    if isinstance(value, (pd.DataFrame, pd.Series)):
        frame = value.to_frame() if isinstance(value, pd.Series) else value
        return {"index": [clean(x) for x in frame.index], "columns": [clean(x) for x in frame.columns],
                "values": [[clean(x) for x in row] for row in frame.itertuples(index=False, name=None)]}
    if isinstance(value, dict):
        return {str(k): clean(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [clean(x) for x in value]
    if value is None or pd.isna(value):
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if hasattr(value, "item"):
        return clean(value.item())
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def currency(value):
    return value if isinstance(value, str) and len(value) == 3 and value.isascii() and value.isupper() else None


def date_text(value):
    return pd.Timestamp(value).date().isoformat()


def fact(field, value, *, period=None, horizon=None, unit=None, currency=None, methodology=None,
         entity=None, source_time=None, detail=None):
    value = clean(value)
    if value is None:
        return None
    return dict(field=str(field), period=period, horizon=horizon, unit=unit, currency=currency,
                methodology=methodology, entity=entity, source_time=source_time, detail=clean(detail),
                number=float(value) if isinstance(value, Real) and not isinstance(value, bool) else None,
                text=value if isinstance(value, str) else None)


def measurements(frame, fields, *, freq, currency_code):
    for key, row in frame.iterrows():
        if key not in fields:
            continue
        unit = "shares" if key == "OrdinarySharesNumber" else "per_share" if key.endswith("EPS") else "money"
        for period, value in row.items():
            yield fact(key, value, period=date_text(period), horizon=freq, unit=unit,
                       currency=None if unit == "shares" else currency_code,
                       detail={"currency_source": "Yahoo financialCurrency"} if currency_code and unit != "shares" else None)


def valuations(frame, quote_currency):
    for key, row in frame.iterrows():
        money = key in {"Market Cap", "Enterprise Value"}
        for period, value in row.items():
            yield fact(key, value, period=None if period == "Current" else date_text(period),
                       horizon="current" if period == "Current" else "quarterly",
                       unit="money" if money else "ratio", currency=quote_currency if money else None)


def estimates(frame, part, targets, financial_currency):
    for horizon, row in frame.iterrows():
        for field, value in row.items():
            if field in {"currency", "methodology"}:
                continue
            is_count = field == "numberOfAnalysts" or part == "revisions"
            unit = "count" if is_count else "fraction" if field == "growth" else (
                "money" if part == "revenue" else "per_share")
            code = currency(row.get("currency")) or (financial_currency if part == "revenue" else None)
            yield fact(field, value, period=targets.get(horizon), horizon=horizon, unit=unit,
                       currency=code if unit in {"money", "per_share"} else None,
                       methodology=clean(row.get("methodology")))


def events(frame, part):
    for stamp, row in frame.iterrows():
        values = clean(row.to_dict())
        if not any(v is not None for v in values.values()) and part != "calendar":
            continue
        yield fact("event", str(stamp), period=date_text(stamp),
                   source_time=clean(stamp) if part == "calendar" and getattr(stamp, "tzinfo", None) else None,
                   methodology=values.get("methodology"), detail=values)


def point_series(series, field, unit, code=None, timezone=None):
    seen = {}
    for stamp, value in series.items():
        when = pd.Timestamp(stamp)
        if timezone and when.tzinfo is not None:
            when = when.tz_convert(timezone)
        key = date_text(when)
        seen[key] = seen.get(key, 0) + 1
        if field == "capital_gain" and (pd.isna(value) or value <= 0):
            continue
        # An explicit occurrence preserves conflicting same-day source points.
        yield fact(field, value, period=key, unit=unit, currency=code, entity=str(seen[key]))


def list_records(frame, part):
    for pos, (key, row) in enumerate(frame.iterrows()):
        values = clean(row.to_dict())
        if any(v is not None for v in values.values()):
            holder = values.get("Holder") or values.get("Insider") or str(key)
            when = next((values[label] for label in METADATA_FIELDS.values() if values.get(label)), None)
            if part == "top_holdings":
                yield fact("weight", values.get("Holding Percent"), entity=str(key), unit="fraction",
                           detail=values)
            else:
                yield fact("record", holder, period=date_text(when) if when else None,
                           entity=str(pos), detail=values)


def fund_facts(payload, part, symbol):
    if isinstance(payload, dict):
        for key, value in payload.items():
            yield fact(key, value, unit="fraction" if part.endswith(("classes", "weightings", "ratings")) else None)
    elif part == "top_holdings":
        yield from list_records(payload, part)
    else:
        for key, row in payload.iterrows():
            label = row.get("Attributes", key)
            for column, value in row.items():
                if column != "Attributes":
                    yield fact(label, value, entity="fund" if column == symbol else str(column))


def distributions(frame, listing):
    if "Capital Gains" in frame:
        yield from point_series(frame["Capital Gains"], "capital_gain", "per_share",
                                currency(listing.get("currency")), listing.get("timezone"))


def fetch_parts(ticker, listing, families, settings, last_success, check):
    """Return successful sibling parts even if a later call is interrupted."""
    result = []
    quote_currency = currency(listing.get("currency"))
    financial_currency = currency(listing.get("financial_currency"))
    targets = {}

    def read(dataset, part, fetch, parse):
        check()
        try:
            payload = fetch()
            check()
            observed = utc_timestamp().isoformat()
            rows = [] if payload is None else [row for row in parse(payload) if row is not None]
            result.append(dict(dataset=dataset, part=part, observed_at=observed,
                               status=("success" if rows else "no_events" if dataset == "distributions"
                                       and not payload.empty and "Capital Gains" in payload else "empty_unverified"),
                               rows=rows,
                               evidence=clean(payload)))
        except Exception as exc:
            if isinstance(exc, DownloadPaused) and not isinstance(exc, YahooRedirectLimitExceeded):
                raise
            check()
            reason = type(exc).__name__
            unsupported = (dataset == "funds" and reason == "YFDataException"
                           and "No Fund data found" in str(exc))
            result.append(dict(dataset=dataset, part=part, observed_at=utc_timestamp().isoformat(),
                               status="unsupported" if unsupported else "failed",
                               reason=reason, rows=[], evidence=None))

    def forecast(part):
        getter = getattr(ticker, ESTIMATES[part])
        frame = getter()
        # yfinance 1.8.0 exposes relative labels publicly, while its already
        # fetched trend module can also carry explicit endDate per horizon.
        analysis = getattr(ticker, "_analysis", None)
        if not targets and hasattr(analysis, "_fetch_earnings_trend"):
            for item in analysis._fetch_earnings_trend().get("trend", []):
                if item.get("endDate"):
                    targets[item["period"]] = date_text(item["endDate"])
        return frame

    try:
        if not financial_currency and any(dataset in families for dataset in ("estimates", "statements")):
            # Public statement getters omit reporting currency. Source this
            # hint from the issuer's financial currency, with its own receipt.
            read("metadata", "reporting_currency", lambda: {
                "financialCurrency": (ticker.get_info() or {}).get("financialCurrency")},
                lambda data: [fact("financialCurrency", currency(data["financialCurrency"]))])
            if result[-1]["status"] == "success":
                financial_currency = result[-1]["rows"][0]["text"]
        for dataset in families:
            if dataset == "valuations":
                read(dataset, "quarterly", lambda: ticker.get_valuation_measures(
                    freq="quarterly", periods=settings["valuation_quarters"]),
                    lambda data: valuations(data, quote_currency))
            elif dataset == "estimates":
                for part in ESTIMATES:
                    read(dataset, part, lambda: forecast(part),
                         lambda data: estimates(data, part, targets, financial_currency))
            elif dataset == "earnings":
                read(dataset, "fiscal", ticker.get_earnings_history, lambda data: events(data, "fiscal"))
                read(dataset, "calendar", ticker.get_earnings_dates, lambda data: events(data, "calendar"))
            elif dataset == "statements":
                for part, (method, fields) in STATEMENTS.items():
                    for freq in ("yearly", "quarterly"):
                        read(dataset, f"{part}.{freq}", lambda: getattr(ticker, method)(freq=freq),
                             lambda data: measurements(data, fields, freq=freq, currency_code=financial_currency))
            elif dataset == "funds":
                def fund_quote():
                    info = ticker.get_info() or {}
                    return {key: info.get(key) for key in ("navPrice", "navDate", "currency", "totalAssets")}

                def fund_quote_facts(data):
                    code = currency(data["currency"])
                    nav = data["navDate"]
                    period = date_text(pd.Timestamp(nav, unit="s", tz="UTC")) if isinstance(nav, Real) else None
                    yield fact("NAV", data["navPrice"], period=period, currency=code, unit="per_share")
                    yield fact("Total Assets", data["totalAssets"], unit="money")

                read(dataset, "quote", fund_quote, fund_quote_facts)
                for part in FUNDS:
                    read(dataset, part, lambda: getattr(ticker.funds_data, part),
                         lambda data: fund_facts(data, part, listing["symbol"]))
            elif dataset == "distributions":
                years = settings["distribution_history_years"]
                period = "1mo" if last_success.get(dataset) else f"{years}y"
                read(dataset, "capital_gains", lambda: ticker.history(period=period, actions=True,
                     auto_adjust=False, keepna=True, raise_errors=True).filter(items=["Capital Gains"]),
                     lambda data: distributions(data, listing))
            elif dataset == "shares":
                now = utc_timestamp()
                start = (now - pd.Timedelta(days=settings["shares_overlap_days"])
                         if last_success.get(dataset) else now - pd.DateOffset(years=settings["shares_history_years"]))
                read(dataset, "outstanding", lambda: ticker.get_shares_full(start=start, end=now),
                     lambda data: point_series(data, "shares", "shares", timezone=listing.get("timezone")))
            elif dataset == "holders":
                for part, method in HOLDERS.items():
                    read(dataset, part, getattr(ticker, method), lambda data: list_records(data, part))
            elif dataset == "insiders":
                read(dataset, "transactions", ticker.get_insider_transactions,
                     lambda data: list_records(data, "transactions"))
    except DownloadPaused as pause:
        return result, str(pause)
    return result, None
