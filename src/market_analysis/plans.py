"""Optional CSV/inline trade plans and horizontal levels for market_report.

No network or filesystem writes occur on import or input validation. Standard
watchlists remain three-field rows; plan metadata live in a separate object.
"""
from __future__ import annotations
from market_analysis.storage import atomic_csv

from dataclasses import asdict, dataclass
from pathlib import Path
import math

import pandas as pd

from .engine import MarketReport
from .utils import atomic_json
from .calendars import utc_timestamp
from .instruments import watchlist_rows


@dataclass(frozen=True)
class TradePlan:
    symbol: str
    entry_price: float
    failure_price: float
    entry_high: float | None = None
    entry_label: str = "Conditional entry"
    failure_label: str = "Failure"
    price_basis: str = "provider_close"
    reference_close: float | None = None
    reference_date: str = ""
    risk_factor: str = ""
    notes: str = ""
    group: str = ""
    rank: str = ""

    @property
    def planned_risk_pct(self):
        return (self.entry_price - self.failure_price) / self.entry_price * 100


@dataclass
class ChartInputs:
    watchlist: list[dict]
    plans: dict[str, TradePlan]
    as_of: str | None
    price_basis: str | None


def _enabled(value):
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"true", "1", "yes"}:
        return True
    if text in {"false", "0", "no"}:
        return False
    raise ValueError(f"enabled must be True/False, yes/no, or 1/0; got {value!r}")


def _number(value, label, optional=False):
    if value is None or str(value).strip() == "":
        if optional:
            return None
        raise ValueError(f"{label} is required in entry_plan mode")
    if isinstance(value, bool):
        raise ValueError(f"{label} must be a positive number")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be a positive number") from exc
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{label} must be finite and positive")
    return number


def read_chart_inputs(*, source="inline", mode="standard", inline_rows=None, csv_path=None):
    """Read either source, preserving ticker strings and ignoring disabled rows.

    Minimum standard columns: symbol (category/enabled default to ''/True).
    entry_plan also requires entry_price and failure_price (or stop_loss).
    Optional fields are documented by TradePlan. A single shared as_of timestamp
    and price_basis are required across enabled plans when provided.
    """
    if source not in {"inline", "csv"} or mode not in {"standard", "entry_plan"}:
        raise ValueError("source must be inline/csv; mode must be standard/entry_plan")
    if source == "csv":
        if csv_path is None:
            raise ValueError("Set CSV_PATH when INPUT_SOURCE='csv'")
        # dtype=str preserves leading zeros; blanks never become floating NaN.
        table = pd.read_csv(
            Path(csv_path).expanduser(), dtype=str, keep_default_na=False, encoding="utf-8-sig"
        )
        table.columns = [str(c).strip() for c in table.columns]
        if table.columns.duplicated().any():
            raise ValueError("CSV has duplicate column names")
        raw = table.to_dict("records")
    else:
        if inline_rows is None:
            raise ValueError("Provide the inline list for the selected chart mode")
        raw = list(inline_rows)
    rows, source_rows = [], {}
    for index, row in enumerate(raw, 1):
        if not isinstance(row, dict) or "symbol" not in row:
            raise ValueError(f"Row {index}: symbol is required")
        symbol = str(row["symbol"]).strip().upper()
        rows.append(
            {
                "symbol": symbol,
                "category": str(row.get("category", "")).strip(),
                "enabled": _enabled(row.get("enabled", True)),
            }
        )
        source_rows[symbol] = row
    rows = watchlist_rows(rows)  # Includes duplicate/symbol checks; returns enabled rows.
    if mode == "standard":
        return ChartInputs(rows, {}, None, None)
    plans, timestamps, bases = {}, set(), set()
    for row in rows:
        symbol = row["symbol"]
        data = source_rows[symbol]
        entry = _number(data.get("entry_price"), f"{symbol}: entry_price")
        failure = _number(data.get("failure_price"), f"{symbol}: failure_price", optional=True)
        stop = _number(data.get("stop_loss"), f"{symbol}: stop_loss", optional=True)
        if failure is None:
            failure = stop
        elif stop is not None and not math.isclose(failure, stop):
            raise ValueError(f"{symbol}: failure_price and stop_loss conflict")
        if failure is None:
            raise ValueError(f"{symbol}: supply failure_price or stop_loss")
        if failure >= entry:
            raise ValueError(f"{symbol}: long-plan failure/stop must be below entry_price")
        high = _number(data.get("entry_high"), f"{symbol}: entry_high", optional=True)
        if high is not None and high < entry:
            raise ValueError(f"{symbol}: entry_high must be at least entry_price")
        basis = str(data.get("price_basis", "") or "provider_close").strip()
        if basis not in {"provider_close", "adjusted"}:
            raise ValueError(f"{symbol}: price_basis must be provider_close or adjusted")
        bases.add(basis)
        if str(data.get("as_of", "")).strip():
            timestamps.add(utc_timestamp(data["as_of"]).isoformat())
        plans[symbol] = TradePlan(
            symbol=symbol,
            entry_price=entry,
            failure_price=failure,
            entry_high=high,
            entry_label=str(data.get("entry_label", "") or "Conditional entry"),
            failure_label=str(
                data.get("failure_label", "") or ("Stop loss" if stop is not None else "Failure")
            ),
            price_basis=basis,
            reference_close=_number(data.get("reference_close"), f"{symbol}: reference_close", optional=True),
            reference_date=str(data.get("reference_date", "")),
            risk_factor=str(data.get("risk_factor", "")),
            notes=str(data.get("notes", "")),
            group=str(data.get("group", "")),
            rank=str(data.get("rank", "")),
        )
    if len(timestamps) > 1 or len(bases) > 1:
        raise ValueError("All enabled plans must share one as_of and price_basis")
    return ChartInputs(rows, plans, next(iter(timestamps), None), next(iter(bases), None))


def plan_records(plans):
    return [{**asdict(plan), "planned_risk_pct": plan.planned_risk_pct} for plan in plans.values()]


class EntryPlanReport(MarketReport):
    """The normal report with a plan header and optional entry zone."""

    def __init__(self, config, instruments, plans, **kwargs):
        self.trade_plans = dict(plans)
        super().__init__(config, instruments, **kwargs)
        missing = set(self.by_symbol) - set(self.trade_plans)
        if missing:
            raise ValueError(f"Missing entry/failure levels for {sorted(missing)}")
        for symbol in self.by_symbol:
            if self.trade_plans[symbol].price_basis != config.price_basis:
                raise ValueError(f"{symbol}: chart and plan price_basis must match")

    def plot_stock(self, symbol, timeframe=None):
        from .charts import format_price

        fig = super().plot_stock(symbol, timeframe)
        fig.set_size_inches(11.69, 6.4, forward=True)
        # Keep labels readable when two landscape charts share a portrait page.
        for text in fig.texts:
            x, y = text.get_position()
            if self.config.show_bollinger:
                if abs(y - 0.905) < 0.001:
                    text.set_position((x, 0.88))
                elif abs(y - 0.88) < 0.001:
                    text.set_position((x, 0.855))
            if text.get_fontsize() >= 8:
                text.set_fontsize(max(9.5, text.get_fontsize()))
        for axis in fig.axes:
            axis.tick_params(labelsize=9.5)
            axis.xaxis.label.set_fontsize(10)
            axis.yaxis.label.set_fontsize(10)
        if not fig.axes:
            return fig  # The normal unavailable-data status page remains visible.
        plan = self.trade_plans[symbol]
        ax = fig.axes[0]
        if self.config.show_bollinger:
            position = ax.get_position()
            ax.set_position([position.x0, position.y0, position.width, 0.835 - position.y0])
        entry_colour = "#b7dfbf"
        if plan.entry_high is not None and plan.entry_high > plan.entry_price:
            ax.axhspan(plan.entry_price, plan.entry_high, color=entry_colour, alpha=0.10, zorder=1)
        entry_text = format_price(plan.entry_price)
        if plan.entry_high is not None and plan.entry_high > plan.entry_price:
            entry_text += "-" + format_price(plan.entry_high)
        fig.text(
            0.065,
            0.905,
            f"{plan.entry_label}: {entry_text}  |  {plan.failure_label}: {format_price(plan.failure_price)}"
            f"  |  Entry-to-failure: {plan.planned_risk_pct:.2f}%",
            fontsize=10,
            color=entry_colour,
            weight="bold",
        )
        return fig

    def export(self):
        outputs = super().export()
        destination = Path(outputs["directory"])
        plan_path = destination / "trade_plan.csv"
        atomic_csv(pd.DataFrame(plan_records(self.trade_plans)), plan_path, index=False, encoding="utf-8-sig")
        audit = []
        for symbol, plan in self.trade_plans.items():
            bars = self.bars(symbol, "daily")
            close = None if bars.empty else float(bars["Close"].iloc[-1])
            difference = (
                None
                if close is None or plan.reference_close is None
                else (close / plan.reference_close - 1) * 100
            )
            audit.append(
                {
                    "symbol": symbol,
                    "chart_close": close,
                    "chart_date": None if bars.empty else str(bars.index[-1].date()),
                    "report_reference_close": plan.reference_close,
                    "vendor_difference_pct": difference,
                }
            )
        atomic_json(
            destination / "trade_plan_manifest.json",
            {
                "mode": "entry_plan",
                "as_of": self.now.isoformat(),
                "price_basis": self.config.price_basis,
                "plans": plan_records(self.trade_plans),
                "price_comparison": audit,
            },
        )
        outputs["trade_plan_csv"] = str(plan_path.resolve())
        return outputs
