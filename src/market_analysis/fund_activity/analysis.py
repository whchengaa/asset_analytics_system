"""Resolve disclosed books as of publication, then compare common-equity shares."""

from collections import defaultdict
from dataclasses import dataclass
import json
from functools import lru_cache
from hashlib import sha256 as hash_bytes
from io import BytesIO
import numpy as np
import re

import pandas as pd

from ..calendars import MarketClock, utc_timestamp
from .store import receipts, validate_symbol

CHANGE_COLS = [
    "symbol",
    "cusip",
    "issuer",
    "owner",
    "manager",
    "previous_shares",
    "split_factor",
    "comparable_previous_shares",
    "current_shares",
    "change_shares",
    "activity",
    "prior_filings",
    "current_filings",
]
GAP_COLS = ["owner", "manager", "period", "reason"]


def quarter(value):
    if not re.fullmatch(r"\d{4}Q[1-4]", value):
        raise ValueError("Use YYYYQ1 through YYYYQ4")
    return pd.Period(value, freq="Q")


def filing_rows(root, source, cutoff, periods=None):
    frames = []
    for receipt in receipts(root, source):
        batch = receipt["id"]
        frame = pd.read_parquet(root / "batches" / batch / "filings.parquet")
        if periods:
            frame = frame.loc[frame.period.isin(periods)]
        if not frame.empty:
            frames.append(frame.assign(batch=batch))
    if not frames:
        return pd.DataFrame()
    rows = pd.concat(frames, ignore_index=True)
    dates = rows.loc[rows.available_at.eq(""), "filed"].unique()
    if len(dates):
        start, end = min(dates), pd.Timestamp(max(dates), tz="UTC") + pd.Timedelta(days=10)
        schedule = MarketClock(end, start).schedule("US")
        by_day = {
            s: schedule.loc[schedule.index > pd.Timestamp(s), "open"].iloc[0].isoformat() for s in dates
        }
        rows["available_at"] = rows.available_at.mask(rows.available_at.eq(""), rows.filed.map(by_day))
    rows["available_at"] = pd.to_datetime(rows.available_at, utc=True, format="mixed")
    return rows[rows.available_at <= cutoff].copy()


def read_positions(root, filings, cusips=None, *, columns=None, extra_filters=()):
    frames = []
    for batch, group in filings.groupby("batch"):
        filters = [("accession", "in", group.accession.tolist()), *extra_filters]
        if cusips is not None:
            if not cusips:
                continue
            filters.append(("cusip", "in", sorted(cusips)))
        chunk = pd.read_parquet(
            root / "batches" / batch / "positions.parquet", filters=filters, columns=columns
        )
        frames.append(chunk)
    from .filings import POSITION_COLUMNS

    return (
        pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=columns or POSITION_COLUMNS)
    )


def security_map(root, periods, cutoff, manual=None):
    """Only use common-stock ticker evidence valid on each holdings date and public by the cutoff."""
    rows = filing_rows(root, "sec-nport", cutoff, periods)
    evidence = []
    if not rows.empty:
        latest = rows.sort_values(["available_at", "accession"]).drop_duplicates("accession")
        active = []
        for _, group in latest.groupby(["owner", "period"]):
            book, _ = effective_book(group, "sec-nport")
            active.extend(r.accession for r in book)
        # Keep all physical representations of an active filing. Conflicting identifiers
        # in the two source formats will then fail the one-to-one mapping check.
        rows = rows[rows.accession.isin(active)]
        holds = read_positions(
            root,
            rows,
            columns=["accession", "cusip", "symbol", "asset_type"],
            extra_filters=[("asset_type", "=", "EC"), ("symbol", "!=", "")],
        )
        holds = holds.loc[
            holds.asset_type.eq("EC") & holds.symbol.ne("") & holds.cusip.str.fullmatch(r"[0-9A-Z*@#]{9}")
        ]
        for row in holds.merge(
            rows[["accession", "period", "link"]].drop_duplicates(), on="accession"
        ).itertuples():
            evidence.append((row.period, row.cusip, row.symbol, row.link))
    if manual:
        maps = pd.read_csv(manual, dtype=str, keep_default_na=False)
        for row in maps.itertuples():
            if utc_timestamp(row.available_at) <= cutoff and row.source_url:
                for day in periods:
                    if row.valid_from <= day <= row.valid_through:
                        evidence.append((day, row.cusip, validate_symbol(row.symbol), row.source_url))
    ids = defaultdict(set)
    symbols = defaultdict(set)
    for day, cusip, symbol, _ in evidence:
        ids[day, cusip].add(symbol)
        symbols[day, symbol].add(cusip)
    result = {}
    for day, cusip in ids:
        names = ids[day, cusip]
        if len(names) == 1:
            name = next(iter(names))
            if len(symbols[day, name]) == 1:
                result[day, cusip] = name
    return result, sorted(set(evidence))


def effective_book(group, source):
    """Apply an amendment only in the context of its original sequence."""
    active = []
    group = group.copy()
    group["order"] = pd.to_numeric(group.amendment_no, errors="coerce").fillna(0)
    unresolved = ""
    for row in group.sort_values(["available_at", "order", "accession"]).itertuples():
        if "NT" in row.form or row.owner.endswith("/"):
            active, unresolved = [], "notice or missing series identity"
        elif not row.form.endswith("/A"):
            if active or unresolved:
                active, unresolved = [], "multiple original filings"
            else:
                active = [row]
        elif source == "sec-nport" or row.amendment.upper() == "RESTATEMENT":
            active, unresolved = [row], ""
        elif (
            active
            and row.amendment.upper() in {"NEW HOLDINGS", "ADD NEW HOLDINGS"}
            and row.order == active[-1].order + 1
        ):
            active.append(row)
        else:
            active, unresolved = [], "unresolved amendment"
    if unresolved or not active:
        return [], unresolved or "missing original filing"
    for row in active:
        if source == "sec-nport" and row.rows == 0:
            return [], "empty public holdings table"
        if source == "sec-13f" and (not str(row.expected).isdigit() or int(row.expected) != row.rows):
            return [], "information-table count mismatch"
        if row.confidential.upper() in {"1", "TRUE", "Y"}:
            return [], "confidential holdings omitted"
        if source == "sec-13f" and (
            row.report_type.upper() != "13F HOLDINGS REPORT"
            or str(row.shared) not in {"0", "0.0"}
            or getattr(row, "shared_rows", False)
        ):
            return [], "shared or incomplete manager coverage"
    return active, ""


@lru_cache(maxsize=256)
def comparison_sessions(start, end):
    first = pd.Timestamp(start) + pd.Timedelta(days=1)
    return MarketClock(pd.Timestamp(end, tz="UTC"), start).sessions("US", first, end)


def split_factor(project, symbol, start, end, cutoff):
    """Read reported split events from the project's verified OHLCV cache."""
    if not symbol or not re.fullmatch(r"[A-Za-z0-9^][A-Za-z0-9.^=_-]{0,35}", symbol) or ".." in symbol:
        return None, ""
    folder = project / "data/market_cache/yahoo/daily/parquet"
    path = folder / (validate_symbol(symbol) + ".parquet")
    sidecar = path.with_suffix(".json")
    if not path.is_file() or not sidecar.is_file():
        return None, ""
    meta = json.loads(sidecar.read_bytes())
    contents = path.read_bytes()
    digest = hash_bytes(contents).hexdigest()
    if meta.get("sha256") != digest or meta.get("market") != "US" or meta.get("symbol") != symbol:
        return None, ""
    if not meta.get("observed_at") or utc_timestamp(meta["observed_at"]) > cutoff:
        return None, ""
    prices = pd.read_parquet(BytesIO(contents), columns=["Stock Splits"])
    dates = pd.DatetimeIndex(prices.index).tz_localize(None).normalize()
    expected = comparison_sessions(start, end)
    if dates.has_duplicates or expected.empty or not expected.isin(dates).all():
        return None, digest
    window = prices.set_axis(dates).loc[expected, "Stock Splits"]
    if not np.isfinite(window).all() or (window < 0).any():
        return None, digest
    return float(window[window > 0].prod()), digest


@dataclass
class Comparison:
    changes: pd.DataFrame
    gaps: pd.DataFrame
    manifest: dict
    mappings: list


def compare(project, source, target, *, as_of=None, symbols=None, owner=None, manual=None):
    root = project / "data/fund_activity"
    cutoff = utc_timestamp(as_of)
    end = quarter(target)
    period_ends = [(end - 1).end_time.date().isoformat(), end.end_time.date().isoformat()]
    # N-PORT fiscal quarters can end in other months; use each series' actual month ends.
    if source == "sec-nport":
        rows = filing_rows(root, source, cutoff)
        if not rows.empty:
            rows = rows[rows.period.str[:4].ne("")].copy()
            rows["q"] = pd.to_datetime(rows.period).dt.to_period("Q")
            rows = rows[rows.q.isin([end - 1, end])]
        if owner and not rows.empty:
            rows = rows[rows.owner == owner]
    else:
        rows = filing_rows(root, source, cutoff, period_ends)
        if owner and not rows.empty:
            rows = rows[rows.owner == owner]
    if rows.empty:
        raise ValueError("No public filings match the selected source, period, owner and as-of time")
    dates = sorted(set(period_ends) | set(rows.period))
    mapping, evidence = security_map(root, dates, cutoff, manual)
    wanted = set(symbols) if symbols is not None else None
    selected = {k[1] for k, v in mapping.items() if wanted is None or v in wanted}
    if source == "sec-13f":
        shared = read_positions(root, rows, columns=["accession", "discretion", "other_manager"])
        has_other = ~shared.other_manager.str.strip().str.upper().isin(["", "NONE", "N/A", "0"])
        rows["shared_rows"] = rows.accession.isin(
            shared.loc[has_other | shared.discretion.str.upper().ne("SOLE"), "accession"]
        )
    # A duplicate accession with conflicting cover details cannot drive a comparison.
    conflicts = set()
    for accession, group in rows[rows.accession.duplicated(False)].groupby("accession"):
        if len(group.drop(columns=["batch", "available_at", "q"], errors="ignore").drop_duplicates()) > 1:
            conflicts.add(accession)
            continue
        copies = []
        for batch in group.batch:
            copy = read_positions(root, group[group.batch.eq(batch)])
            copies.append(copy.sort_values(list(copy.columns)).reset_index(drop=True))
        if any(not copies[0].equals(other) for other in copies[1:]):
            conflicts.add(accession)
    rows = rows.sort_values("available_at").drop_duplicates("accession")
    all_positions = read_positions(root, rows, selected if wanted is not None else None)
    positions = {key: g for key, g in all_positions.groupby("accession")}
    changes, gaps, split_revisions, eligible = [], [], {}, []
    factors = {}
    mapped_for_all = None
    for entity, filings in rows.groupby("owner", sort=True):
        owner_name = filings.sort_values("period").name.iloc[-1]
        books = []
        for q in (end - 1, end):
            current = filings.loc[pd.to_datetime(filings.period).dt.to_period("Q") == q]
            reason = ""
            if current.empty:
                reason = "missing filing by cutoff"
            elif len(current.period.unique()) != 1 or current.accession.isin(conflicts).any():
                reason = "ambiguous statements or conflicting accession"
            else:
                active, reason = effective_book(current, source)
            if reason:
                gaps.append([entity, owner_name, str(q), reason])
                continue
            lots = [positions[r.accession] for r in active if r.accession in positions]
            comparable = pd.concat(lots) if lots else all_positions.iloc[:0]
            if source == "sec-13f":
                comparable = comparable[comparable.units.eq("SH") & comparable.option.eq("")]
            else:
                comparable = comparable[
                    comparable.units.eq("NS")
                    & comparable.asset_type.eq("EC")
                    & comparable.discretion.str.upper().eq("LONG")
                ]
            comparable = comparable.copy()
            comparable["quantity"] = pd.to_numeric(comparable.quantity, errors="coerce")
            if not np.isfinite(comparable.quantity).all() or (comparable.quantity < 0).any():
                gaps.append([entity, owner_name, str(q), "missing or invalid long share count"])
                continue
            by_id = comparable.groupby("cusip").agg(quantity=("quantity", "sum"), issuer=("issuer", "first"))
            books.append((active[-1].period, by_id, " ".join(r.link for r in active)))
        if len(books) != 2:
            continue
        (a, old, old_link), (b, new, new_link) = books
        if source == "sec-nport" and pd.Period(b, freq="M") - 3 != pd.Period(a, freq="M"):
            gaps.append([entity, owner_name, target, "nonconsecutive fiscal quarters"])
            continue
        eligible.append(entity)
        available_symbols = {
            name for (day, cusip), name in mapping.items() if day == b and mapping.get((a, cusip)) == name
        }
        mapped_for_all = available_symbols if mapped_for_all is None else mapped_for_all & available_symbols
        for cusip in old.index.union(new.index):
            symbol = mapping.get((b, cusip), "")
            stable = symbol and mapping.get((a, cusip)) == symbol
            if wanted is not None and symbol not in wanted and mapping.get((a, cusip)) not in wanted:
                continue
            before = old.at[cusip, "quantity"] if cusip in old.index else 0
            after = new.at[cusip, "quantity"] if cusip in new.index else 0
            issuer = (new if cusip in new.index else old).at[cusip, "issuer"]
            key = (symbol, a, b, bool(stable))
            if key not in factors:
                factors[key] = split_factor(project, symbol, a, b, cutoff) if stable else (None, "")
            factor, digest = factors[key]
            if digest:
                split_revisions[symbol] = digest
            basis = before * factor if factor is not None and stable else None
            delta = after - basis if basis is not None else None
            if not stable:
                activity = "unresolved security"
            elif delta is None:
                activity = "unverified split history"
            elif before == 0 and after > 0:
                activity = "newly reported"
            elif before > 0 and after == 0:
                activity = "no longer reported"
            else:
                activity = "increased" if delta > 0 else "reduced" if delta < 0 else "unchanged"
            changes.append(
                [
                    symbol or mapping.get((a, cusip), ""),
                    cusip,
                    issuer,
                    entity,
                    owner_name,
                    before,
                    factor,
                    basis,
                    after,
                    delta,
                    activity,
                    old_link,
                    new_link,
                ]
            )
    manifest = dict(
        source=source,
        quarter=target,
        as_of=cutoff.isoformat(),
        eligible_owners=eligible,
        observed_owners=int(rows.owner.nunique()),
        excluded=len(set(rows.owner) - set(eligible)),
        scope="Locally captured public filings",
        batches=sorted(rows.batch.unique()),
        requested_symbols=sorted(wanted) if wanted is not None else None,
        mapped_symbols=sorted(
            (mapped_for_all or set()) if wanted is None else (mapped_for_all or set()) & wanted
        ),
        price_revisions=split_revisions,
    )
    return Comparison(
        pd.DataFrame(changes, columns=CHANGE_COLS), pd.DataFrame(gaps, columns=GAP_COLS), manifest, evidence
    )
