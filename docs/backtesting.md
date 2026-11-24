# Event studies and portfolio backtests

Run from `asset_analytics_system/` using the existing project environment.

```bash
uv run market-analysis study validate --name btc_rsi_below_18
uv run market-analysis study run --name btc_rsi_below_18
uv run market-analysis backtest run --name early_uptrend_ma_pullback
uv run market-analysis study explain --run RUN_ID --id BTC-USD-20200312
uv run market-analysis backtest charts --run RUN_ID
uv run market-analysis experiments compare --runs RUN_A RUN_B
uv run market-analysis experiments grid --config config/experiments/btc_rsi_thresholds.toml --period development
```

Both runners read the shared price cache. Price updates use the existing
`market-analysis prices` commands. A run can take a timezone-aware
`--as-of` cutoff. Presets live under `config/studies/` and `config/backtests/`.
Pass a project-relative TOML path to use a custom preset.

## Selection and dates

Choose one of `symbols = ["0700.HK", "BTC-USD", "^TNX"]`, `watchlist =
"config/watchlist.json"`, or `all_cached = true`. Use `cache_format = "csv"`
if the selected histories are in that cache format. Instruments outside today's
download selections work through their saved identity and price cache.

`start` and `end` are inclusive session labels in each ticker's calendar.
`outcome_end` can extend an event study's observation window beyond the last
permitted signal. The run also freezes the completed-data cutoff, provider
snapshot, holidays, dates used for indicator warm-up, and per-ticker gaps.
Charts can show context outside the measured interval using `chart_before`
and `chart_after`. Context is drawn from the same frozen data.

Default metric initialization uses the available cached history, restarting
after a missing session. Each weekly metric uses completed weeks with the coverage
rules of the screening workflow. The completed daily bar is available after its
calendar close plus `close_delay_minutes` (60 by default). Historical results
use a frozen revision of available cached prices. A fixed list or the current
cache can omit delisted tickers and can contain later revisions.

## Conditions and selection

Use the existing comparison tables from `config/screens/` for `event`,
`entry`, and `exit`. Conditions can use the shared registry's daily and weekly
metrics, arithmetic operands, and the `all`, `any`, and `not` operators.
`cross_below` uses previous ≥ threshold and current < threshold, with a
symmetric definition for `cross_above`. Both accept `value` or `other_metric`.
`lag`, `consecutive`, and `recent` accept a positive `sessions` and a nested
`rule`. Consecutive and recent windows include the current session. Missing
inputs are retained as unknown when the available data cannot resolve the rule.

An optional `screen = "early_uptrend"` recomputes the saved selection and rank
at each historical decision timestamp using the latest available features across
the configured selection. `screen_lag` defaults to one session for portfolios
and zero for studies. `screen_valid_sessions` can retain a prior qualification
for additional sessions. Alternatively, `screen_archive` accepts a CSV with
`symbol,available_at`, with timezone-aware timestamps. Rows sharing a
timestamp describe the complete membership for that snapshot. Only published
snapshots can affect eligibility. Keep archive dates and any membership history
consistent with the actual publication record.

## Event study execution and output

`horizon_unit` accepts `sessions`, `calendar_days`, or `bars` (daily bars
in this release). For calendar days choose `exact`, `next_session`, or
`previous_session` in `endpoint_policy`. The engine uses the expected schedule
and records unavailable prices, gaps, and unfinished outcomes per horizon.
`reference` accepts `signal_close` or `next_eligible_open`. The latter measures
from the first scheduled open strictly after signal availability, with endpoints
anchored to that open session. Set `endpoint = "open"` for open-to-open returns.
With a one-session horizon the exit is the open after the entry session.
Price excursions include the exit open and end before that session's intraday range.
For an opening-price benchmark, `reference = "next_session_open"` uses the
next session by date even when its open coincides with the signal close.
Use `next_eligible_open` to require an opening strictly after signal availability.
The default endpoint is the close. Event measurements do not model position size or
execution costs. Optional `cooldown` suppresses additional signals within a
specified number of sessions.

`outcome = "auto"` reports fractional returns for price series and changes
in the provider's quoted units for yield series. To report yield differences
in basis points, set a verified `yield_multiplier` (100 for quotes expressed
as percentage points). `change` reports a difference in the native quoted unit.
Event summaries include the conditional and unconditional outcomes with usable
counts, dates, overlap counts, and excluded outcomes. Price excursions use the
observed highs and lows after the reference; they are unavailable when those
inputs are incomplete.

One PNG is saved per retained event. The reference and horizon arrows link to
the rows in `outcomes.csv`. Crossing charts show the actual indicator value
and threshold. The five- and ten-day endpoints show alternative hypothetical
exit prices.

## Portfolio execution and output

The cash model supports stocks, ETFs, crypto and unleveraged spot FX by default.
Indexes and quoted yields can serve as study series or benchmarks. Choose a
tradable ticker as the strategy's proxy when a series cannot be traded directly.
For other positive-price instruments, an explicit
`[instrument_models."TICKER"]` cash model accepts `kind = "cash"`,
`quantity_step`, and `multiplier`. Stock and ETF quantity steps default
to one share. Set the relevant lot size where needed. The cash model does
not simulate leveraged contracts, margin, borrow, or intraday order types.

Set `base_currency`, `capital`, `allocation`, `allocation_mode`
(`fraction` or `fixed`), `max_positions`, and fee and slippage basis points.
Positions and fills are valued with cached FX closes available at the
transaction timestamp. Set an explicit `[fx.HKD]` route with
`symbol = "USDHKD=X"` and `invert = true`, for example. FX availability and
staleness are recorded. Order sizes are calculated from the signal-time
portfolio and capped by cash and position limits when filled.

Orders fill at the first opening timestamp strictly after submission.
Exits are processed before entries at the same opening timestamp. Proceeds are
reusable immediately in this cash model. On a missing open or FX rate, an
entry is skipped and a pending exit can wait for the next usable open. The
ledger uses provider split-adjusted share units and converts to historical
share quantities for lot rounding and display using recorded split factors.
Dividends are modeled on the recorded ex-date opening, before new orders.
Missing held closes retain the last mark with a stale flag. End-of-run
positions are marked as open, and unavailable valuations are reported.

One PNG is saved per round-trip trade or open position. Separate arrows show
signals and simulated executions, with fill prices and quantities taken from
the ledger. The plotted coordinate uses the chart's price basis. Holdings are
shaded through the exit or last available valuation.

## Audit and comparisons

Results are stored under `output/research/backtests/` in separate run folders.
Open `report.html` for date ranges, per-ticker coverage, summaries, and a
filterable image index. Each record has a stable ID shared by the CSVs, index,
and annotation requests. Input frames, schedule frames, chart data, and images
have checksums. `charts --run` retries missing or failed images using the
run's saved frames. Every required image has to reconcile before the run is
marked complete.

The experiment grid takes dot-separated paths for setting overrides and
optional, disjoint chronological periods. Run one named period at a time.
Event outcomes are censored at the selected period's end. Portfolio periods
start with fresh capital and report any open positions at the end. Choose
parameters on development data and reserve the final period for the
configured result. The comparison command reports differing source
revisions, date ranges, or measurement assumptions along with the summaries.

To apply entry and exit conditions from a different cached series, add a
`[signal_sources]` table mapping the traded ticker to the signal ticker.
For example, `TLT = "^TNX"` evaluates the configured conditions on the newest
yield observation available at TLT's decision timestamp, then sends orders
for TLT. A configured eligibility screen still applies to the traded ticker.
The decision and fill ledgers retain both ticker identities and session dates.
