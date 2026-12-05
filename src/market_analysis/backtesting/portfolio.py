"""Timestamp-ordered cash portfolio simulation and trade evidence."""
import math

import numpy as np
import pandas as pd

from ..metrics import metric_definition
from .attribution import benchmark_risk, daily_analytics
from .history import evaluate, qualification, screens
from .ledger import CashLedger


def execution_model(item, raw):
    if item.asset_type in {"index", "sovereign_yield"}:
        return None
    model = raw.get("instrument_models", {}).get(item.symbol)
    if model is not None:
        return {"quantity_step": 1., "multiplier": 1., **model}
    if item.asset_type in {"stock", "equity", "etf", "crypto", "fx"}:
        # Board lots vary by listing and are configurable.
        step = 1e-8 if item.asset_type in {"crypto", "fx"} else 1.
        return {"quantity_step": step, "multiplier": 1.}
    return None


def split_factors(provider):
    """Convert provider split-adjusted share units to shares on each fill date."""
    if "Split Factor" in provider:
        return provider["Split Factor"]
    ratios = provider["Stock Splits"].where(provider["Stock Splits"].gt(0), 1)
    return ratios.iloc[::-1].cumprod().iloc[::-1] / ratios


class Portfolio(CashLedger):
    def __init__(self, dataset, settings, liquidity=None):
        self.liquidity = liquidity
        self.data, self.settings, self.raw = dataset, settings, settings.raw
        super().__init__(self.raw["capital"])
        self.commission = self.raw["commission_bps"] / 10_000
        self.slippage = self.raw["slippage_bps"] / 10_000
        self.base = self.raw["base_currency"]
        self.orders, self.fx = {}, {}
        self.order_log, self.decisions, self.trades = [], [], []
        self.equity, self.holdings, self.charts, self.cash_flows = [], [], [], []
        self.models, self.factors, self.signals, self.priorities, self.qualified = {}, {}, {}, {}, {}
        self.signal_sources = {}
        self.latest_benchmark = None
        self.benchmark_anchor = None
        self.benchmark_rate = None
        self.benchmark_stale = False
        self.benchmark_units = 0.
        self.benchmark_cash = 0.
        self.benchmark_dividends = []
        self.benchmark_basis = self.raw.get("benchmark_return_basis", "cash_total_return")
        self.stale_marks = set()
        self.membership = getattr(dataset, "membership", None)
        self.benchmark_listing = None
        selected, self.screens = screens(dataset, settings)
        for ticker in dataset.symbols:
            h = dataset.frames.get(ticker)
            if h is None:
                continue
            model = execution_model(h.item, self.raw)
            if model is None:
                dataset.coverage[ticker]["execution"] = "No cash execution model; usable as a signal series"
                continue
            if h.item.currency != self.base and self.fx_route(h.item.currency) is None:
                dataset.coverage[ticker]["execution"] = f"No cached FX route from {h.item.currency} to {self.base}"
                continue
            source_ticker = self.raw.get("signal_sources", {}).get(ticker, ticker)
            source = dataset.frames.get(source_ticker)
            if source is None or source.bars.empty:
                dataset.coverage[ticker]["execution"] = f"No usable cached signal series for {source_ticker}"
                continue
            self.models[ticker] = model
            dataset.coverage[ticker]["execution"] = "cash model"
            self.factors[ticker] = split_factors(h.provider)
            self.signals[ticker] = {name: evaluate(self.raw[name], source.features).to_dict()
                                    for name in ("entry", "exit")}
            self.signal_sources[ticker] = source_ticker
            self.priorities[ticker], self.qualified[ticker] = qualification(dataset, settings, selected, ticker)

    def fx_route(self, currency):
        route = self.data.fx.get(currency, {})
        history = self.data.frames.get(route.get("symbol"))
        expected_quote = currency if route.get("invert") else self.base
        if history is not None and history.item.asset_type == "fx" and history.item.currency == expected_quote:
            return route
        return None

    def rate(self, currency, stamp):
        if currency == self.base:
            return 1.
        route = self.fx_route(currency)
        point = self.fx.get(route["symbol"]) if route else None
        if not point or not pd.Timedelta(0) <= stamp - point[0] <= pd.Timedelta(days=self.raw["fx_max_age_days"]):
            return None
        return (1 / point[1]) if route.get("invert", False) else point[1]

    def mark_value(self, ticker, position, stamp):
        rate = self.rate(self.data.frames[ticker].item.currency, stamp)
        return self.marked_value(ticker, position, rate, self.models[ticker]["multiplier"])

    def value(self, stamp):
        values = [self.mark_value(ticker, position, stamp)[2] for ticker, position in self.positions.items()]
        return self.cash + sum(values) if all(value is not None for value in values) else None

    def submit(self, ticker, date, stamp, side, signal_source, signal_date,
               priority=0, budget=None, qualified=None):
        listing = self.membership.eligible(ticker, date, stamp) if self.membership else None
        if self.membership and listing is None:
            return False
        order = {
            "listing_id": listing,
            "order_id": f"O{len(self.order_log) + 1:07d}", "symbol": ticker, "side": side,
            "signal_session": date, "submitted_at": stamp, "priority": priority,
            "budget": budget, "qualified_at": qualified, "status": "pending",
            "signal_source": signal_source, "source_session": signal_date,
        }
        self.order_log.append(order)
        self.orders[ticker] = order
        return True

    def fill(self, ticker, date, stamp):
        order = self.orders[ticker]
        if stamp <= order["submitted_at"]:
            return
        h = self.data.frames[ticker]
        side = order["side"]
        if self.membership and self.membership.eligible(ticker, date, stamp) != order["listing_id"]:
            order["status"] = "skipped_ineligible_listing"
            del self.orders[ticker]
            return
        if date not in h.provider.index or self.rate(h.item.currency, stamp) is None:
            order["last_attempt_at"] = stamp
            order["last_attempt_reason"] = "Missing opening bar or usable FX rate"
            if side == "buy":
                order["status"] = "skipped_missing_open_or_fx"
                del self.orders[ticker]
            return
        factor = self.factors[ticker].get(date, 1.)
        model = self.models[ticker]
        step, multiplier = model["quantity_step"], model["multiplier"]
        rate = self.rate(h.item.currency, stamp)
        bar_price = float(h.provider.Open.at[date])
        if bar_price <= 0 or not math.isfinite(bar_price):
            order["last_attempt_reason"] = "Invalid executable price"
            if side == "buy":
                order["status"] = "skipped_invalid_open"
                del self.orders[ticker]
            return
        effective = bar_price * (1 + self.slippage * (1 if side == "buy" else -1))
        unit_cost = effective * multiplier * rate
        if side == "buy":
            budget = min(self.cash, order["budget"])
            lots = math.floor(budget / (unit_cost * (1 + self.commission)) / factor / step)
            units = lots * step * factor
            if units <= 0 or len(self.positions) >= self.raw["max_positions"]:
                order["status"] = "skipped_capital_or_position_limit"
                del self.orders[ticker]
                return
        else:
            units = self.positions[ticker].units
        if self.liquidity:
            # Use the last scheduled, published session. A missing volume cannot grant liquidity.
            previous = h.schedule.available.searchsorted(stamp, side="left") - 1
            vol_day = h.schedule.index[previous] if previous >= 0 else None
            volume = h.provider.Volume.get(vol_day, np.nan)
            participation = units / volume if pd.notna(volume) and volume > 0 else None
            order.update(volume_session=vol_day, prior_volume=volume, participation=participation)
            if participation is None or participation > self.liquidity["max_participation"]:
                order["last_attempt_reason"] = "Missing prior volume or exceeded participation cap"
                if side == "buy":
                    order["status"] = "skipped_liquidity"
                    del self.orders[ticker]
                return
            impact = self.liquidity["impact_bps"] * math.sqrt(participation) / 10_000
            effective = bar_price * (1 + (self.slippage + impact) * (1 if side == "buy" else -1))
            if side == "buy":
                lots = math.floor(budget / (effective * multiplier * rate * (1 + self.commission)) / factor / step)
                units = lots * step * factor
                if units <= 0:
                    order["status"] = "skipped_capital_or_position_limit"
                    del self.orders[ticker]
                    return
            order.update(impact_bps=impact * 10_000, executed_participation=units / volume)
        order.update(status="filled", filled_at=stamp)
        position = self.positions.get(ticker)
        fill = self.transact(order, date, stamp, units=units, price=bar_price, effective=effective,
                             rate=rate, multiplier=multiplier, fee_rate=self.commission,
                             currency=h.item.currency, factor=factor)
        self.stale_marks.discard(ticker)
        if side == "sell":
            self.finish(ticker, position, fill, stamp)
        del self.orders[ticker]

    def finish(self, ticker, position, sell, stamp, *, holding=None):
        buy = position.entry
        h = self.data.frames[ticker]
        date = sell["session"] if sell else holding["mark_session"]
        exit_value = sell["notional"] if sell else holding["market_value"]
        dividends = position.dividends if sell else holding["cash_distributions"]
        cost = -buy["cash_flow"]
        gross_entry = buy["notional"] - buy["slippage_cost"]
        gross_exit = exit_value + (sell["slippage_cost"] if sell else 0) if exit_value is not None else None
        fees = buy["fee"] + (sell["fee"] if sell else 0)
        slippage = buy["slippage_cost"] + (sell["slippage_cost"] if sell else 0)
        pnl = exit_value + dividends - (sell["fee"] if sell else 0) - cost if exit_value is not None else None
        key = f"{ticker}-{buy['session']:%Y%m%d}-{buy['order_id']}"
        holding_end = sell["at"] if sell else stamp
        trade = {
            "id": key, "symbol": ticker, "listing_id": buy["listing_id"], "status": "closed" if sell else "open",
            "entry_signal_at": buy["submitted_at"], "entry_session": buy["session"],
            "entry_at": buy["at"], "entry_price": buy["nominal_price"], "entry_quantity": buy["quantity"],
            "exit_signal_at": sell["submitted_at"] if sell else None, "exit_session": date if sell else None,
            "exit_at": sell["at"] if sell else None, "exit_price": sell["nominal_price"] if sell else None,
            "exit_quantity": sell["quantity"] if sell else None, "valuation_session": date if not sell else None,
            "valuation_at": stamp if not sell else None, "currency": h.item.currency,
            "base_currency": self.base, "fees": fees, "dividends": dividends, "slippage": slippage,
            "entry_notional": buy["notional"], "exit_value": exit_value,
            "gross_return": ((gross_exit + dividends) / gross_entry - 1
                             if gross_exit is not None else None),
            "net_pnl": pnl, "net_return": pnl / cost if pnl is not None else None,
            "holding_days": (holding_end - buy["at"]).total_seconds() / 86400,
            "holding_sessions": int(h.schedule.index.searchsorted(date) -
                                    h.schedule.index.searchsorted(buy["session"])),
        }
        self.trades.append(trade)
        markers = []
        qualified = buy.get("qualified_at")
        if pd.notna(qualified) and qualified in h.bars.index and qualified != buy["signal_session"]:
            markers.append({"date": qualified, "y": h.bars.Close.at[qualified],
                            "text": "Filter qualified", "kind": "reference"})
        signal = buy["signal_session"]
        if buy["signal_source"] == ticker and "daily.low" in h.features and pd.notna(h.features.at[signal, "daily.low"]):
            markers.append({"date": signal, "y": h.bars.Low.at[signal],
                            "text": "Entry candle low", "kind": "reference"})
        for fill in (buy, sell):
            if not fill:
                continue
            side = fill["side"]
            signal_label = f"{side.title()} signal · close"
            if fill["signal_source"] != ticker:
                signal_label = f"{side.title()} signal · {fill['signal_source']} {fill['source_session']:%Y-%m-%d}"
            s, d = fill["signal_session"], fill["session"]
            conversion = h.bars.Open.at[d] / fill["provider_open"]
            markers.extend([
                {"date": s, "y": h.bars.Close.at[s], "text": signal_label, "kind": "signal"},
                {"date": d, "y": fill["provider_fill"] * conversion, "kind": side,
                 "text": f"{side.title()} fill · {fill['nominal_price']:.6g} {h.item.currency} × {fill['quantity']:.6g}"},
            ])
        if not sell:
            provider_mark = holding["provider_mark"]
            display_mark = provider_mark * (h.bars.Close.at[date] / h.provider.Close.at[date])
            markers.append({"date": date, "y": display_mark, "text": "Last available mark", "kind": "valuation"})
        chart_end = max([date, *(marker["date"] for marker in markers)])
        result = f"{pnl:+,.2f} {self.base} ({trade['net_return']:+.2%})" if pnl is not None else "unavailable"
        gross = f"{trade['gross_return']:+.2%}" if trade["gross_return"] is not None else "unavailable"
        self.charts.append({
            "id": key, "symbol": ticker, "kind": "trade", "start": min(m["date"] for m in markers),
            "end": chart_end, "measurement_start": buy["session"], "measurement_end": date,
            "label": "Closed trade" if sell else "Open at backtest end", "result": result,
            "markers": markers, "thresholds": [], "shade": True,
            "note": f"Net P&L {result} · Gross {gross} · Fees {fees:,.2f} {self.base} · "
                    f"{trade['holding_days']:.1f} calendar days held"
                    + (" · stale mark" if not sell and ticker in self.stale_marks else ""),
        })

    def close(self, ticker, date, stamp):
        h = self.data.frames[ticker]
        position = self.positions.get(ticker)
        listing = self.membership.eligible(ticker, date, stamp) if self.membership else None
        has_bar = date in h.provider.index
        if ticker == self.raw.get("benchmark"):
            self.benchmark_stale = not has_bar or (self.benchmark_listing is not None and listing != self.benchmark_listing)
            if not self.benchmark_stale:
                self.latest_benchmark = float(h.provider.Close.at[date])
        same_listing = position is None or listing == position.entry["listing_id"]
        if not has_bar or not same_listing:
            if position:
                self.stale_marks.add(ticker)
            if ticker in self.models:
                self.decisions.append({"symbol": ticker, "session": date, "at": stamp,
                                       "reason": "missing_session" if not has_bar else "holding_listing_unavailable"})
            return
        self.stale_marks.discard(ticker)
        price = float(h.provider.Close.at[date])
        if h.item.asset_type == "fx" and price > 0:
            self.fx[ticker] = (stamp, price)
        self.marks[ticker] = (date, price)

    @staticmethod
    def cash_distributions(provider, date):
        if date not in provider.index:
            return ()
        row = provider.loc[date]
        return tuple((kind, row[name]) for name, kind in
                     (("Dividends", "dividend"), ("Capital Gains", "capital_gain"))
                     if np.isfinite(row.get(name, np.nan)) and row[name] != 0)

    def dividends(self, ticker, date, stamp):
        h = self.data.frames[ticker]
        position = self.positions[ticker]
        if self.membership and self.membership.eligible(ticker, date, stamp) != position.entry["listing_id"]:
            return
        for kind, amount in self.cash_distributions(h.provider, date):
            self.cash_flows.append({
                "symbol": ticker, "listing_id": position.entry["listing_id"], "session": date, "at": stamp,
                "kind": kind, "native_amount": position.units * amount * self.models[ticker]["multiplier"],
                "currency": h.item.currency, "position": position,
            })

    def credit_dividends(self, stamp):
        for row in self.cash_flows:
            if "credited_at" in row:
                continue
            rate = self.rate(row["currency"], stamp)
            if rate is not None:
                amount = row["native_amount"] * rate
                self.credit(row["position"], amount)
                row.update(credited_at=stamp, fx_rate=rate, base_amount=amount)
        if self.benchmark_dividends:
            h = self.data.frames[self.raw["benchmark"]]
            rate = self.rate(h.item.currency, stamp)
            if rate is not None:
                self.benchmark_cash += sum(self.benchmark_dividends) * rate
                self.benchmark_dividends.clear()

    def record(self, stamp):
        value = self.value(stamp)
        benchmark = None
        if self.latest_benchmark is not None and self.benchmark_rate is not None:
            current = self.latest_benchmark * self.benchmark_rate
            if self.benchmark_anchor is None and current > 0:
                self.benchmark_anchor = current
                self.benchmark_units = self.raw["capital"] / current
            if self.benchmark_anchor:
                benchmark = self.benchmark_units * current + self.benchmark_cash
        self.equity.append({
            "at": stamp, "cash": self.cash, "equity": value, "benchmark": benchmark,
            "benchmark_stale": self.benchmark_stale, "gross_exposure": (value - self.cash) / value if value else None,
            "positions": len(self.positions), "stale_positions": len(self.stale_marks & self.positions.keys()),
        })
        for ticker, position in sorted(self.positions.items()):
            date, price, amount = self.mark_value(ticker, position, stamp)
            item = self.data.frames[ticker].item
            self.holdings.append({"symbol": ticker, "listing_id": position.entry["listing_id"], "at": stamp,
                                  "mark_session": date, "cash_distributions": position.dividends,
                                  "provider_units": position.units, "provider_mark": price,
                                  "currency": item.currency, "fx_rate": self.rate(item.currency, stamp),
                                  "asset_type": item.asset_type, "multiplier": self.models[ticker]["multiplier"],
                                  "market_value": amount, "stale": ticker in self.stale_marks})

    def decision(self, ticker, date, stamp):
        rules = self.signals[ticker]
        priority = self.priorities[ticker].at[date]
        qualified = self.qualified[ticker].at[date]
        source_ticker = self.signal_sources[ticker]
        source = self.data.frames[source_ticker]
        pos = source.schedule.available.searchsorted(stamp, side="right") - 1
        signal_date = source.schedule.index[pos] if pos >= 0 else None
        source_point = source.features.loc[signal_date] if signal_date is not None else {}
        usable = source_point.get("daily.status") == "fresh"
        row = {"symbol": ticker, "session": date, "at": stamp, "signal_source": source_ticker,
               "source_session": signal_date, "qualified_session": qualified, "priority": priority,
               "entry": rules["entry"].get(signal_date) if usable else None,
               "exit": rules["exit"].get(signal_date) if usable else None}
        row.update({name: value for name, value in source_point.items() if not name.endswith(".status")})
        if self.membership and (
                (listing := self.membership.eligible(ticker, date, stamp)) is None
                or (ticker in self.positions and self.positions[ticker].entry["listing_id"] != listing)):
            row["reason"] = "ineligible_listing"
        elif ticker in self.orders:
            row["reason"] = "pending_order"
        elif ticker in self.positions:
            row["reason"] = "holding"
            if row["exit"] is True:
                self.submit(ticker, date, stamp, "sell", source_ticker, signal_date)
                row["reason"] = "exit_order"
        elif row["entry"] is True and pd.notna(priority):
            value = self.value(stamp)
            budget = self.raw["allocation"]
            if self.raw["allocation_mode"] == "fraction":
                budget = budget * value if value is not None else None
            if budget is not None:
                self.submit(ticker, date, stamp, "buy", source_ticker, signal_date, priority, budget, qualified)
                row["reason"] = "entry_order"
            else:
                row["reason"] = "unavailable_equity"
        else:
            row["reason"] = "not_eligible" if pd.isna(priority) else "no_entry_signal"
        self.decisions.append(row)

    def run(self):
        # Each timestamp has open activity and/or bars that just became available.
        timeline = {}
        auxiliaries = {route["symbol"] for route in self.data.fx.values()} | {self.raw.get("benchmark")}
        for ticker, h in self.data.frames.items():
            if ticker not in self.models and ticker not in auxiliaries:
                continue
            for date, row in h.schedule.loc[:self.settings.end].iterrows():
                if row.available > self.data.now:
                    continue
                if date < self.settings.start and h.item.asset_type != "fx":
                    continue
                if date < self.settings.start - pd.Timedelta(days=self.raw["fx_max_age_days"]):
                    continue
                timeline.setdefault(row.available, [[], []])[1].append((ticker, date))
                if date >= self.settings.start and (ticker in self.models or ticker == self.raw.get("benchmark")):
                    timeline.setdefault(row.opening, [[], []])[0].append((ticker, date))
        last = None
        for stamp, (opening, closing) in sorted(timeline.items()):
            for ticker, date in opening:
                if ticker in self.positions:
                    self.dividends(ticker, date, stamp)
                if (ticker == self.raw.get("benchmark") and self.benchmark_units
                        and self.benchmark_basis == "cash_total_return"):
                    provider = self.data.frames[ticker].provider
                    listing = self.membership.eligible(ticker, date, stamp) if self.membership else None
                    if listing == self.benchmark_listing:
                        self.benchmark_dividends.extend(self.benchmark_units * amount
                                                        for _, amount in self.cash_distributions(provider, date))
            # Previously published FX only at an open. Bars becoming available
            # exactly at that open are processed afterwards.
            self.credit_dividends(stamp)
            active = [(t, d) for t, d in opening if t in self.orders]
            active.sort(key=lambda pair: (self.orders[pair[0]]["side"] == "buy",
                                          self.orders[pair[0]]["priority"], pair[0]))
            for ticker, date in active:
                self.fill(ticker, date, stamp)
            for ticker, date in closing:
                self.close(ticker, date, stamp)
            self.credit_dividends(stamp)
            for ticker, date in closing:
                if ticker in self.models and date in self.data.frames[ticker].bars.index:
                    self.decision(ticker, date, stamp)
            active_close = [(t, d) for t, d in closing if t in self.models]
            if active_close:
                last = stamp
                h = self.data.frames.get(self.raw.get("benchmark"))
                if h is not None:
                    self.benchmark_rate = self.rate(h.item.currency, stamp)
                initial_benchmark = self.benchmark_anchor is None
                self.record(stamp)
                if initial_benchmark and self.benchmark_anchor is not None and self.membership and h is not None:
                    ticker = self.raw["benchmark"]
                    date = self.marks[ticker][0]
                    self.benchmark_listing = self.membership.eligible(ticker, date, stamp)
        for order in self.orders.values():
            order["status"] = "unfilled_at_end"
        if last is not None:
            final_holdings = {row["symbol"]: row for row in self.holdings if row["at"] == last}
            for ticker, position in sorted(self.positions.items()):
                self.finish(ticker, position, None, last, holding=final_holdings[ticker])
        for row in self.cash_flows:
            row.pop("position")
        tables = {
            "screens": self.screens, "decisions": self.decisions, "orders": self.order_log, "fills": self.fills,
            "trades": self.trades, "equity": self.equity, "holdings": self.holdings, "cash_flows": self.cash_flows,
            **daily_analytics(self.equity, self.holdings, self.fills, self.cash_flows, self.raw),
            "summary": summarize(self.equity, self.trades, self.fills, self.raw),
        }
        if self.liquidity is None and self.raw.get("analytics_evidence"):
            from .models import modeled_analytics

            tables.update(modeled_analytics(tables, self.raw))
        if self.liquidity is None and self.raw.get("liquidity_scenario"):
            scenario = Portfolio(self.data, self.settings, self.raw["liquidity_scenario"])
            sensitivity, _ = scenario.run()
            for key in ("summary", "equity", "fills", "orders"):
                tables[f"liquidity_{key}"] = sensitivity[key]
        return tables, self.charts


def summarize(equity, trades, fills, raw):
    closed = [t for t in trades if t["status"] == "closed"]
    frame = pd.DataFrame(equity)
    daily = pd.DataFrame()
    annual = np.nan
    if not frame.empty:
        frame = frame.set_index("at")
        daily = frame.groupby(frame.index.normalize()).tail(1)
        frame["drawdown"] = frame.equity / frame.equity.cummax().clip(lower=raw["capital"]) - 1
        for row, dd in zip(equity, frame.drawdown):
            row["drawdown"] = dd
        days = (frame.index[-1] - frame.index[0]).total_seconds() / 86400
        last = frame.equity.iloc[-1]
        annual = (last / raw["capital"]) ** (365.25 / days) - 1 if days >= 30 and last > 0 else np.nan
    pnl = pd.Series([t["net_pnl"] for t in closed], dtype=float)
    return [{
        "first_valuation": equity[0]["at"] if equity else None,
        "last_valuation": equity[-1]["at"] if equity else None,
        "first_fill": fills[0]["at"] if fills else None, "last_fill": fills[-1]["at"] if fills else None,
        "initial_equity": raw["capital"], "final_equity": equity[-1]["equity"] if equity else None,
        "total_return": ((equity[-1]["equity"] / raw["capital"] - 1)
                         if equity and equity[-1]["equity"] is not None else None),
        "annualized_return": annual, **benchmark_risk(daily, raw),
        "max_drawdown": frame.drawdown.min() if len(frame) else None,
        "mean_daily_exposure": daily.gross_exposure.mean() if len(frame) else None,
        "daily_volatility": daily.equity.pct_change(fill_method=None).std() if len(frame) else None,
        "benchmark_return": (equity[-1]["benchmark"] / raw["capital"] - 1
                             if equity and equity[-1]["benchmark"] is not None else None),
        "closed_trades": len(closed), "open_trades": len(trades) - len(closed),
        "win_fraction": pnl.gt(0).mean(), "trade_expectancy": pnl.mean(),
        "average_win": pnl[pnl.gt(0)].mean(), "average_loss": pnl[pnl.lt(0)].mean(),
        "average_holding_days": pd.Series([t["holding_days"] for t in closed], dtype=float).mean(),
        "stale_valuation_snapshots": sum(r["stale_positions"] > 0 for r in equity),
        "commissions": sum(f["fee"] for f in fills), "slippage_cost": sum(f["slippage_cost"] for f in fills),
        "turnover_over_initial_capital": sum(f["notional"] for f in fills) / raw["capital"],
        "missing_equity_snapshots": sum(r["equity"] is None for r in equity),
    }]
