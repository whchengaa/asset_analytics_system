"""Daily source-reported trades and ETF portfolio snapshots."""

import csv
from decimal import Decimal
import json
from itertools import takewhile

import pandas as pd

from .filings import FILING_COLUMNS, POSITION_COLUMNS


def daily_frames(path, source, fund, receipt):
    if source == "ark":
        import xlrd

        # ARK's published BIFF workbook has overlapping allocation entries. The
        # workbook stream remains readable. Validate its header and each trade below.
        book = xlrd.open_workbook(path, ignore_workbook_corruption=True)
        sheet = book.sheet_by_index(0)
        rows = [sheet.row_values(i) for i in range(sheet.nrows)]
        headers = ["FUND", "Date", "Direction", "Ticker", "ISIN", "Name", "Shares", "% of ETF"]
        start = next((i for i, row in enumerate(rows) if row[:8] == headers), None)
        if start is None:
            raise ValueError("Unrecognized ARK workbook columns")
        positions = []
        for row in rows[start + 1 :]:
            if not any(row):
                continue
            owner, day, side, symbol, isin, name, qty, weight = row[:8]
            if side not in {"Buy", "Sell"} or not owner or not isin or not symbol or float(qty) <= 0:
                raise ValueError("Invalid ARK trade row")
            if isinstance(day, (float, int)):
                day = xlrd.xldate_as_datetime(day, book.datemode)
            period = pd.Timestamp(day).date().isoformat()
            positions.append(
                (
                    owner,
                    period,
                    [f"{owner}/{period}", "", name, "", "SH", "", str(qty), "", side, "", symbol, "trade"],
                )
            )
        if not positions:
            raise ValueError("ARK workbook has no dated trade rows")
        owners = {(owner, period): {} for owner, period, _ in positions}
        entries = [r for _, _, r in positions]
    else:
        with path.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.reader(stream))
        header = next((i for i, row in enumerate(rows) if row and row[0] == "Ticker"), None)
        if header is None:
            raise ValueError("Unrecognized iShares CSV")
        info = dict(row[:2] for row in rows[:header] if len(row) >= 2)
        period = pd.Timestamp(info["Fund Holdings as of"]).date().isoformat()
        outstanding = Decimal(info["Shares Outstanding"].replace(",", ""))
        if not outstanding.is_finite() or outstanding <= 0:
            raise ValueError("Invalid ETF shares outstanding")
        if not fund:
            raise ValueError("Supply the iShares fund symbol")
        names = {"ITOT": "iShares Core S&P Total U.S. Stock Market ETF", "IVV": "iShares Core S&P 500 ETF"}
        if fund in names and rows[0][0] != names[fund]:
            raise ValueError(f"Source fund name disagrees with {fund}")
        owner = fund
        owners = {(owner, period): {"name": rows[0][0], "shares_outstanding": str(outstanding)}}
        headers = rows[header]
        entries = []
        for values in takewhile(lambda x: len(x) > 1, rows[header + 1 :]):
            if len(values) != len(headers):
                raise ValueError("Truncated iShares holdings row")
            r = dict(zip(headers, values))
            entries.append(
                [
                    f"{owner}/{period}",
                    r.get("CUSIP", ""),
                    r["Name"],
                    "",
                    "quantity",
                    "",
                    r["Quantity"].replace(",", ""),
                    r["Market Value"].replace(",", ""),
                    "",
                    "",
                    r["Ticker"],
                    r["Asset Class"],
                ]
            )
        if not entries:
            raise ValueError("Empty iShares portfolio")
    filings = []
    for (owner, day), extra in sorted(owners.items()):
        row = dict.fromkeys(FILING_COLUMNS, "")
        row.update(
            accession=f"{owner}/{day}",
            owner=owner,
            name=owner,
            period=day,
            filed=day,
            available_at=receipt["retrieved_at"],
            form=source,
            link=receipt["url"],
        )
        row.update(extra)
        filings.append(row)
    yield pd.DataFrame(filings)
    yield pd.DataFrame(entries, columns=POSITION_COLUMNS)


def daily_view(root, source, cutoff, symbol=None, fund=None, day=None):
    from .analysis import filing_rows, read_positions

    rows = filing_rows(root, source, cutoff)
    if fund and not rows.empty:
        rows = rows[rows.owner.eq(fund)]
    if day and not rows.empty:
        rows = rows[rows.period <= day]
    if rows.empty or day and day not in set(rows.period):
        raise ValueError("No archived observations for the requested fund, date and cutoff")
    latest = day or rows.period.max()
    rows = rows.sort_values(["available_at", "batch"]).drop_duplicates("accession", keep="last")
    current = rows[rows.period.eq(latest)]
    result = read_positions(root, current)
    result = result.merge(current[["accession", "owner", "period", "link"]], on="accession")
    if symbol:
        result = result[result.symbol == symbol]
    from ..calendars import MarketClock

    dates = sorted(set(rows.period))
    clock = MarketClock(cutoff, dates[0])
    through = day or clock.latest_completed("US").date().isoformat()
    sessions = clock.sessions("US", dates[0], through)
    gaps = sorted(set(sessions.strftime("%Y-%m-%d")) - set(dates))
    response = dict(
        source=source,
        date=latest,
        first_archived_date=dates[0],
        coverage_through=through,
        missing_source_dates=gaps,
    )
    if source == "ishares":
        result["shares_outstanding"] = result.accession.map(current.set_index("accession").shares_outstanding)
        shares = pd.to_numeric(result.shares_outstanding)
        result["shares_per_etf_share"] = (
            pd.to_numeric(result.quantity, errors="coerce").div(shares).where(result.asset_type.eq("Equity"))
        )
        schedule = clock.schedule("US")
        previous = schedule[schedule.index < pd.Timestamp(latest)].index[-1].date().isoformat()
        response["missing_dates_by_fund"] = {
            owner: sorted(
                set(sessions[sessions >= pd.Timestamp(data.period.min())].strftime("%Y-%m-%d"))
                - set(data.period)
            )
            for owner, data in rows.groupby("owner")
        }
        response["prior_session"] = previous
        response["missing_current_funds"] = sorted(set(rows.owner) - set(current.owner))
        prior = rows[rows.period.eq(previous)]
        response["missing_prior_funds"] = sorted(set(current.owner) - set(prior.owner))
        response["changes"] = compare_snapshots(root, current, prior, latest, previous, cutoff, symbol)
    if source == "ark":
        result = result.rename(columns={"discretion": "side", "quantity": "shares"})
    response["records"] = json.loads(result.to_json(orient="records", double_precision=15))
    return response


def compare_snapshots(root, current, prior, day, previous, cutoff, symbol):
    from .analysis import read_positions, split_factor

    def equities(fund_rows):
        positions = read_positions(root, fund_rows, extra_filters=[("asset_type", "=", "Equity")])
        if symbol:
            positions = positions[positions.symbol.eq(symbol)]
        return {ticker: group for ticker, group in positions.groupby("symbol")}

    project = root.parent.parent
    compared = []
    factors = {}

    def adjustment(ticker):
        if ticker not in factors:
            factors[ticker] = split_factor(project, ticker, previous, day, cutoff)[0]
        return factors[ticker]

    for fund in sorted(set(current.owner) & set(prior.owner)):
        new_filing, old_filing = current[current.owner.eq(fund)], prior[prior.owner.eq(fund)]
        new, old = equities(new_filing), equities(old_filing)
        for ticker in sorted(set(old) | set(new)):
            first, last = old.get(ticker), new.get(ticker)
            record = dict(
                fund=fund,
                symbol=ticker,
                prior_date=previous,
                date=day,
                change_shares=None,
                change_per_etf_share=None,
            )
            pairs = pd.concat([g for g in (first, last) if g is not None])
            if (
                not ticker
                or ticker == "-"
                or any(len(g) != 1 for g in (first, last) if g is not None)
                or pairs.cusip.nunique() > 1
                or pairs.issuer.nunique() > 1
            ):
                compared.append({**record, "status": "ambiguous security"})
                continue
            before = float(first.quantity.iloc[0]) if first is not None else 0
            after = float(last.quantity.iloc[0]) if last is not None else 0
            equity_factor = adjustment(ticker)
            fund_factor = adjustment(fund)
            if equity_factor is None:
                status = "unverified security split history"
            else:
                record["change_shares"] = after - before * equity_factor
                status = "unverified ETF split history"
                if fund_factor is not None:
                    old_units = float(old_filing.shares_outstanding.iloc[0])
                    new_units = float(new_filing.shares_outstanding.iloc[0])
                    record["change_per_etf_share"] = after / new_units - before * equity_factor / (
                        old_units * fund_factor
                    )
                    status = "compared holdings snapshots"
            compared.append({**record, "status": status})
    return compared
