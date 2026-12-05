"""Cash settlement, provider-share positions and valuation shared by long-only simulations."""
from dataclasses import dataclass


@dataclass
class Position:
    entry: dict
    units: float
    dividends: float = 0.0


class CashLedger:
    def __init__(self, capital):
        self.cash = float(capital)
        self.positions = {}
        self.marks = {}
        self.fills = []

    def transact(self, order, date, stamp, *, units, price, effective, rate, multiplier,
                 fee_rate, currency, factor=1.0, phase="open"):
        """Book the actual fill and its costs. Prices use provider split-adjusted units."""
        ticker, side = order["symbol"], order["side"]
        if units <= 0 or side not in {"buy", "sell"}:
            raise ValueError("Invalid cash fill")
        position = self.positions.get(ticker)
        if (side == "buy" and position is not None or
                side == "sell" and (position is None or units != position.units)):
            raise ValueError(f"Inconsistent position for {side} {ticker}")
        notional = units * effective * multiplier * rate
        fee = notional * fee_rate
        cash_flow = (-notional if side == "buy" else notional) - fee
        fill = {
            **order, "session": date, "at": stamp, "currency": currency, "fx_rate": rate,
            "phase": phase, "provider_open": price if phase == "open" else None,
            "reference_price": price, "provider_fill": effective,
            "nominal_price": effective * factor, "quantity": units / factor,
            "provider_units": units, "multiplier": multiplier, "split_factor": factor,
            "notional": notional, "fee": fee, "cash_flow": cash_flow,
            "slippage_cost": abs(effective - price) * units * rate * multiplier,
        }
        self.cash += cash_flow
        self.marks[ticker] = (date, price)
        self.fills.append(fill)
        if side == "buy":
            self.positions[ticker] = Position(fill, units)
        else:
            del self.positions[ticker]
        return fill

    def credit(self, position, amount):
        self.cash += amount
        position.dividends += amount

    def marked_value(self, ticker, position, rate, multiplier=1.0):
        date, price = self.marks[ticker]
        amount = None if rate is None else position.units * price * rate * multiplier
        return date, price, amount
