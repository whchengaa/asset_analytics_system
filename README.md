# Market analysis

Source-collection and export utilities also live here, in the independent `source_ingestion` package. Run `uv run --extra sources source-ingestion sources list`; edit `config/sources.toml` for source settings. See [source ingestion commands, browser workflow and migration](docs/source_ingestion.md). Captured articles, posts, images and PDFs remain in their original source archives. The two packages use separate archives.

The market-price project now lives entirely in this directory. The two notebooks were replaced by regular Python entry points, and reusable code is an installable `market_analysis` package. Daily/weekly datasets, research artifacts, generated charts and published reports have been relocated here.

## Layout

```text
asset_analytics_system/
├── pyproject.toml
├── market_chart_report.py          # former market_chart_report.ipynb workflow
├── volume_price_checker.py         # former volume_price_checker.ipynb workflow
├── config/
│   ├── report.toml                 # notebook settings, including 9 charts/PDF page
│   ├── watchlist.json              # complete original watchlist and enabled flags
│   └── volume_watchlist.json       # original 11-ticker volume checker input
├── src/market_analysis/
│   ├── config.py, paths.py, constants.py
│   ├── instruments.py, calendars.py
│   ├── provider.py                 # sole Yahoo network adapter
│   ├── cache.py, prices.py         # checksummed raw cache, adjustments, indicators
│   ├── engine.py                   # incremental updates and completed sessions
│   ├── charts.py                   # authoritative price/volume/RSI renderer + exports
│   ├── plans.py, valuations.py
│   ├── screening.py, volume.py     # reusable research features and volume ranking
│   ├── workflows.py, cli.py
│   ├── storage.py, assets.py       # atomic writes and exact-content deduplication
│   └── reports/
│       ├── prices.py, charts.py    # daily/weekly benchmark and chart workflows
│       ├── context.py, history.py  # saved-input helpers and validated history lookup
│       ├── render.py               # source-linked Markdown → PDF
│       ├── trade_charts.py         # structural plans using the same chart renderer
│       ├── registry.py
│       └── recipes/                # preserved dated analyses, prose and PDF builders
├── data/
│   ├── market_cache/              # one active Yahoo price/metadata/valuation cache
│   └── objects/                   # unique captured CSV/Parquet/cache-JSON objects
├── charts/objects/                # unique captured chart/image objects
├── output/
│   ├── reports/<family>/<year>/    # reader-facing editions, with reports/index.csv
│   ├── runs/<workflow>/<run-id>/   # frozen inputs, results and run manifests
│   ├── checks/<workflow>/          # audit results and visual QA
│   └── work/<workflow>/            # temporary builds and resumable jobs
├── migration/                     # relocations, asset hashes and preservation audits
└── tests/
```

Start with the [publication index](output/reports/index.csv). The [December 3 implementation report](docs/implementation_release_2026-12-03.md) records the migration, corrected results and verification. Reports are grouped into `daily`, `weekly`, `screens`, `investment-research`, `backtests` and `portfolio`. Dates lead every issued filename. Related formats share an edition and stem. Views use suffixes such as `_by-sector`. A correction advances the edition to `_r02` and marks earlier versions superseded. Historical inputs and original report files are kept under `output/runs/`.

```sh
market-analysis outputs publish output/work/brief.md --family investment-research --edition 2026-12-03 --title investment-brief --run-id example-run
market-analysis outputs verify
market-analysis outputs reindex
```

The qualitative database lives in `data/qualitative/research.sqlite3`. Migration receipts and rollback tools are under `migration/system_upgrade_20261203/`.

Use the indexed publication paths and the run directories in new references. The remaining legacy paths serve links embedded in archived editions. [December 5 output cleanup verification](output/checks/output-path-retirement/2026-12-05/verification.json)

Actual captured price data and images are stored once in the object directories. Relative symlinks preserve historical filenames and Markdown image references. These are aliases to local files inside this directory, not duplicate copies or network links. Keep symlinks when copying this project.

The Git repository contains the source, tests, configuration, and documentation. Market data, charts, generated reports, and migration records are stored locally. Restore those artifacts separately when running historical workflows from a fresh checkout.

## Install

Use `uv` to manage Python versions and this project's isolated environment. Python 3.12 is selected in `.python-version`; the package supports Python 3.11 or newer. Keep Apple's `/usr/bin/python3` unchanged.

```bash
brew install uv
uv python install 3.12
cd /Users/calvin/Documents/investment-analysis/asset_analytics_system
uv sync --extra reports
uv run --extra reports market-analysis report
```

The first two commands are a one-time Mac setup. `uv sync` creates `.venv/` here, installs this project and its dependencies, and writes `uv.lock`. Keep `.python-version`, `pyproject.toml` and `uv.lock` with the project; `.venv/` is generated and ignored. The interpreter is managed by `uv` independently of other projects. This setup has no dependency on another project's virtual environment.

Run commands as `uv run --extra reports market-analysis ...` from this directory. If you prefer ordinary `python` commands, activate the local environment with `source .venv/bin/activate`; then `python market_chart_report.py` and `market-analysis report` use it. When using `uv run` afterward, retain `--extra reports` for PDF report recipes so their optional packages stay installed.

These are setup instructions; a project environment is created only when you run `uv sync`. Installing `uv` does not replace Apple's Python or require upgrading a global Python for every project.

`pyproject.toml` is the dependency source of truth. `requirements-market-report.txt` is only a compatibility entry for installation **from this directory**. Jupyter, IPython, notebook execution and automatic runtime package installation are no longer needed.

Markdown-to-PDF commands additionally need `pandoc` on PATH. The source-indexing recipe needs Poppler's `pdftotext`; it can also use `MARKET_ANALYSIS_PDFTOTEXT` or an installed Codex runtime's bundled binary. Report fonts use Matplotlib's bundled fonts where the old scripts used machine-specific font paths.

Editable installs work from any working directory. A wheel installation can locate this checkout from its working directory; otherwise set `MARKET_ANALYSIS_HOME` to the absolute path of this `asset_analytics_system` directory. Data and output defaults are anchored here, and CLI artifact paths are checked against this boundary.

## Interactive chart viewer

From `asset_analytics_system/`, run:

```bash
.venv/bin/market-analysis chart-viewer
```

Open [http://127.0.0.1:8765/](http://127.0.0.1:8765/) in your browser. Use a Yahoo ticker such as `NVDA` or `0700.HK`, choose Daily or Weekly, and toggle the overlays and indicator panes above the chart. For crypto, use a pair such as `BTC-USD`, `BTC/USD`, or `ETH-USD`. Drag to pan, scroll to zoom, or choose a range below the chart. Use `--port` if 8765 is occupied. Stop the server with Ctrl+C in its terminal.

The viewer reads the existing Yahoo cache on each chart load and uses the report settings for price basis, moving averages, Bollinger Bands, and volume. RSI and completed weekly bars come from the shared report engine. After refreshing prices through the usual workflow, load the ticker again to see the new data.

TradingView Lightweight Charts 5.3.0 is bundled from the official npm package, with its license and attribution in `src/market_analysis/chart_web/vendor/`. The viewer serves the bundle locally and requires no Node.js installation or CDN at runtime.

## Run charts and reports

Edit `config/watchlist.json` and `config/report.toml`, then run the following with the local environment activated (or prefix each command with `uv run --extra reports`):

```bash
market-analysis report
market-analysis report --mode cache_only --output-mode images_csv
market-analysis report --timeframes daily weekly --png --html
market-analysis report --watchlist /path/to/trade_plan.csv --chart-mode entry_plan --mode cache_only
market-analysis report --filter-categories BigTech --sort-column 'vs 50D %' --preview-page 1
```

Without installing the package, the entry points also work from the parent workspace in an environment with the declared dependencies:

```bash
python asset_analytics_system/market_chart_report.py --mode cache_only --output-mode images_csv
python asset_analytics_system/volume_price_checker.py --mode cache_only
```

Standard inputs accept the preserved JSON watchlist, a simple CSV (`symbol,category,enabled`), or the legacy full-metadata CSV. Entry plans accept CSV or JSON with `entry_price` and `failure_price`/`stop_loss`; the original optional fields, validation, entry ranges and reference-date/price checks remain available. `--as-of` requires a timezone. Disabled rows are preserved in the input and skipped at runtime; leading-zero international symbols stay strings.

Both chart modes share raw provider OHLCV plus `Adj Close`, since adjustment basis is applied at calculation time. The standard configured basis remains split/dividend adjusted; entry plans use their declared basis. There is no separate active cache for entry plans or individual daily/weekly reports.

Price charts use the dark palette in `futu-chart-style.jpg` and show 20-bar Bollinger Bands at two population standard deviations by default. The window uses bars at the chart's frequency and includes available history before the display range. Use `market-analysis report --no-bollinger` or `show_bollinger = false` in report settings to hide the bands.

Standard and entry-plan charts retain daily/weekly candles, six-month defaults, ordered categories, MA10/20/50/150/200, volume averages, Wilder RSI, extended-hours overlays, logarithmic/linear scales, current-close badges and unavailable-data status output. PDF layouts support 1, 9 or 12 charts per page with category dividers. Output modes retain PDF, PNG, HTML, numeric screening/valuation/status CSVs, matching visible chart-data CSVs, snapshots and manifests. `images_csv` skips PDF/HTML.

Console filters/sorting and optional preview pages affect screening and previews; exports still include the full enabled input. `screening.filter_summary` and `screening.preview_figures` are also available to Python callers. Figures returned by the preview generator should be closed after display/save.

The volume checker retains tidy historical prices, per-symbol latest-session selection, opening gaps, close-to-close and open-to-close changes, and volume divided by the full trailing 50-session average **including the latest bar**. It now uses the shared cache and **completed sessions**, so intraday partial bars are consistently excluded. CSV history/rankings are always saved; `market-analysis volume --html` also saves an HTML table. Research trend screens deliberately retain their separate prior-50-session volume convention.

## Daily, weekly and research workflows

All examples below run from `asset_analytics_system/` with the local environment activated (or prefix each command with `uv run --extra reports`):

```bash
market-analysis context --folder output/runs/daily/2026-11-04 --session 2026-11-03 --cache-only
market-analysis charts --folder output/runs/daily/2026-11-04 --csv output/runs/daily/2026-11-04/daily_watchlist.csv --as-of 2026-11-04T06:00:00Z --expected-date 2026-11-03 --cache-only
market-analysis charts --folder output/runs/weekly/2026-10-26 --csv output/runs/weekly/2026-10-26/weekly_trade_plan.csv --chart-mode entry_plan --cache-only
market-analysis recipe --list
market-analysis recipe assemble_daily_summary_20261104
market-analysis recipe alpha_2026_11_07.fresh_technicals
market-analysis render --source output/reports/daily/2026/2026-11-04_daily-market-report.md --output output/work/daily-market-report-preview.pdf
```

The dated recipes retain their research-specific formulas, rankings, source citations and prose. Shared fetch, adjustment, screening, chart and CSV-formatting logic lives in reusable modules; importing a recipe performs no report I/O or network requests. Research candlestick renderers now call the same chart engine. Existing published historical PDFs retain their original bytes/layout; rebuilding a report uses the unified renderer.

The old market-bottom research directory had no per-symbol OHLCV source CSVs before this migration. Its metrics, plans and published PDF remain intact. `reports.history.research_history` can recover matching histories from the central cache or retained older snapshots, with exact session/close checks and indicator warm-up requirements. It raises an explicit error when no suitable capture exists. See `migration/historical_reproduction.json` for the audit; historical reports are not silently reconstructed from different prices. Existing source-notebook names/hashes in historical provenance describe how those reports were originally created, and are not runtime dependencies.

The shared cache keeps all original authoritative histories. Another 28 absent symbols were imported from checksum-validated historical report caches; existing authoritative symbols were not silently overwritten. Other differing raw captures remain available as distinct snapshots. A normal update uses the original overlap, retry, stale-data, split-repair and adjustment-change logic. `cache_only` never constructs a network provider. Current valuation snapshots remain distinct from historical chart dates, with the original trailing/forward P/E/P/S logic and stale/failure indicators.

## Deduplication and safe writes

```bash
market-analysis assets consolidate
market-analysis assets audit
```

Successful CLI report, volume, daily/weekly chart and recipe runs register new objects after writing. Deduplication is based on full SHA-256 bytes, never ticker or filename alone. Do not edit files in `data/objects` or `charts/objects` directly. Use `storage.atomic_csv`, `utils.atomic_json` and `CacheStore.save` for replacements; they atomically replace an alias, preserving every other historical artifact that points to the old object. Generated chart writers similarly replace aliases before saving.

`migration/relocation.json` maps old locations to new locations and records the full pre-refactor rollback archive in `/private/tmp/investment-analysis-before-refactor-20261108.tar.gz`. That temporary archive contains the original notebooks and superseded renderers as well as original data. `migration/preservation_audit.json` verifies original assets and report links; `migration/assets.json` maps aliases to stored objects and hashes. Unrelated article/PDF extraction files in `tmp/pdfs/optics/` were left in place.

## Maintain selected market histories

`config/universe.toml` controls downloaded histories independently of the report watchlist. Default groups select US/HK equities and ETFs from official directories plus explicit FX, US sovereign-yield, sovereign-bond ETF and crypto lists. Start by inspecting the selection. None of these commands schedules recurring work.

The current crypto list is a dated intersection of **CoinGecko's overall market-cap ranks 1–100** with verified Yahoo USD histories, excluding stablecoins, yield-bearing stablecoins, gold-backed tokens and cash-like tokenized funds. The overall rank boundary is applied first; lower-ranked coins never fill excluded positions. The November 8, 2026 snapshot yields 75 symbols. The config comment links to the ranked CSV and matching evidence. `market_analysis.crypto_selection` can reuse the frozen evidence without repeating Yahoo requests; it does not require exactly 100 resulting symbols. This explicit list remains fixed until refreshed.

```bash
cd /Users/calvin/Documents/investment-analysis/asset_analytics_system
uv sync --extra reports --extra dev
uv run market-analysis universe preview --refresh
uv run market-analysis universe preview --groups hk_equities hk_etfs
uv run market-analysis universe audit

# These commands make Yahoo requests; invoke when ready to fetch prices.
uv run market-analysis prices backfill --groups major_fx crypto --limit 10
uv run market-analysis prices backfill
uv run market-analysis prices update
```

Plain `universe preview` reads saved listing snapshots and makes no Yahoo requests. `--refresh` downloads only the exchange listing directories. An absent/expired directory requires refresh unless `discovery.allow_stale_sources=true`; stale age and refresh failures remain in exported provenance. Price commands refresh required expired directories before freezing their selection. Explicit-list-only groups require no directory download.

The preview prints counts and saves the complete symbol list, configuration, unresolved classifications and source provenance under `output/runs/market-coverage/`. Its cached count means data/metadata files exist, not that Yahoo identity, freshness or full coverage have been verified. `universe audit` reads cache checksums and the ingestion registry to report eligible backfills, pending uncached symbols, update work and retry cooldowns.

### Change groups or add a market

Set a group's `enabled=false` to stop maintaining it. Use `mode="list"` and `symbols` for a chosen watchlist, removing options that apply only to other asset types:

```toml
[groups.hk_equities]
enabled = true
market = "HK"
asset_type = "equity"
mode = "list"
symbols = ["0700.HK", "9988.HK", "0005.HK"]

[groups.japan_watchlist]
enabled = true
market = "JP"
asset_type = "equity"
mode = "list"
symbols = ["7203.T", "6758.T", "9984.T"]
```

Group names are user-defined. Equity/ETF list markets currently support US, HK, SH, SZ, TW, JP, KR and FR. FX uses market `FX`, crypto uses `CRYPTO`, and the supported sovereign-yield benchmarks use logical market `US` (their actual calendar comes from validated metadata). An entirely new market needs a code mapping/calendar/timezone; `all_listed` additionally needs a source adapter. Unsupported combinations fail before network work.

`config/universe_shanghai_shenzhen.toml` discovers Shanghai Main Board and STAR stocks and Shenzhen Main Board and ChiNext stocks from the exchange directories, including A shares, B shares and listed CDRs. The profile uses the same Yahoo request pacing and the same price and valuation caches as `config/universe.toml`. Its `registry_name` selects `data/universe/registry/shanghai_shenzhen.json`, so a China run and a default run each retain their own active selection.

```bash
uv run market-analysis universe preview --config config/universe_shanghai_shenzhen.toml --refresh
uv run market-analysis prices backfill --config config/universe_shanghai_shenzhen.toml --until-done
uv run market-analysis stocks update --config config/universe_shanghai_shenzhen.toml
uv run market-analysis metrics build --profile shanghai_shenzhen
```

The last command caches the base daily and weekly indicators, volume metrics and the technical inputs used by the two saved screens for this profile. Check the price and valuation coverage reports for provider gaps before interpreting the results.

The `shanghai_shenzhen_stocks_etfs` research profile has its own registry and uses the same stock directories and shared price cache. It selects A shares, B shares and listed CDRs from both exchanges, along with active, passive and money-market ETFs from the official fund directories. The exchange selections cover the full directories beyond Stock Connect eligibility. Each listing is a candidate for Yahoo price validation.

```bash
uv run market-analysis universe preview --config config/universe_shanghai_shenzhen_stocks_etfs.toml --refresh
uv run market-analysis prices backfill --config config/universe_shanghai_shenzhen_stocks_etfs.toml --until-done
uv run market-analysis metrics build --profile shanghai_shenzhen_stocks_etfs
```

The `taiwan_korea_japan` research profile points to one universe config and one registry. It groups stocks and ETFs from TWSE and TPEx, KOSPI and KOSDAQ, and the Tokyo Stock Exchange. Stock discovery uses the Taiwan ISIN directories, KRX KIND and the JPX month-end workbook. ETF discovery uses the Taiwan and JPX directories and Naver Finance's Korean ETF directory. The KRX company list omits separate preferred counters. KONEX, Tokyo PRO Market and Japanese five-character share classes appear in the unresolved list pending a verified Yahoo symbol mapping. JPX's combined ETF/ETN category is filtered by the published ETN product names in the workbook. Every selected listing remains a Yahoo validation candidate.

```bash
uv run market-analysis universe preview --config config/universe_taiwan_korea_japan.toml --refresh
uv run market-analysis prices backfill --config config/universe_taiwan_korea_japan.toml --until-done
uv run market-analysis metrics build --profile taiwan_korea_japan
```

US/HK `all_listed` uses Nasdaq Trader's two listing directories and HKEX's full securities XLSX. US security-name heuristics distinguish common/ordinary and voting shares, American depositary shares/receipts, preferred shares and explicitly named REITs. These source classifications are candidates, not an authoritative global security master. Valid US non-ETF symbols without a clear security-class name remain labeled unresolved but enter the equity validation queue, so listings such as TSM are not silently omitted; Yahoo must still confirm equity identity. Unresolved symbol mappings and HK categories remain outside the selected universe. HK ETF discovery uses the exchange's `Exchange Traded Funds` subcategory; separately classified leveraged/inverse ETPs are excluded. Warrants, rights, debt and test issues are excluded. Source identifiers, classifications, source-declared dates, capture times and hashes remain available for review. Current listings do not provide a survivorship-free historical universe.

Selection is the union of enabled groups plus `selection.include_symbols`, minus `selection.exclude_symbols`. Exclusions always win. Duplicates download once and keep every group membership. Disabling sovereign-bond ETFs will not remove a bond ETF also selected through `us_etfs`; explicitly exclude the ticker to remove it globally. `--groups` overrides group toggles for one invocation; explicit additions/exclusions still apply.

### Bounded downloads and resumption

Library defaults are one worker, ten symbols per batch, fifty backfill attempts and five hundred actual Yahoo HTTP sends per invocation. The checked-in `universe.toml` uses sixteen workers and 200 backfill attempts, with configured HTTP spacing of 0.125 seconds plus up to 0.125 seconds of jitter and the same 500-send ceiling. These policies are not guaranteed Yahoo quotas. A price batch is not a single HTTP request. `--limit` can reduce the symbol cap. Updates have the HTTP cap and optional `--limit`; they never silently initialize uncached symbols.

For the entire configured selection, use `uv run market-analysis prices backfill --until-done`. This advances automatically through bounded runs controlled by `download.max_backfill_symbols_per_run` (currently 200), each with its own HTTP budget and full asset checks. Per-symbol progress is persisted throughout each run. Increasing this cap reduces repeated local audit work without changing workers, HTTP pacing or the request ceiling. It freezes the listing snapshot and history cutoff for the pass, skips already checked histories, and attempts each remaining symbol once. An exhausted HTTP budget, Yahoo block, repeated failures or failed asset audit stops the entire pass; it does not automatically restart after those pauses. Rerun the same command to resume from the shared cache, respecting symbol and server cooldowns. `--limit` sets a total attempt limit for this pass when supplied. Progress and the process ID are saved atomically to `data/ingestion/full_backfill.json`; individual checkpoints remain under `output/runs/market-coverage/`. A second full-universe runner is refused. Listing candidates still require Yahoo validation; unresolved classifications and excluded mappings remain reported.

Backfill requests ten calendar years independently of chart-display/indicator warm-up settings. Histories that have already checked that range are skipped even if Yahoo supplied fewer years. Explicit-list groups have initial priority; other work rotates across markets, with older attempts first. Failed symbols receive a 24-hour retry cooldown. Repeated invocations reconcile the persistent registry and checksummed cache, then advance through remaining jobs. Disabled symbols retain their history.

HK subscription-rights short names ending in `RTS` or `RIGHTS` are excluded even when the source uses a broad Equity category. Temporary ordinary-share counters remain candidates for Yahoo validation; their availability can differ from the permanent counter. Reviewed classification corrections live in `data/universe/classification_reviews.json`. Equity/ETF corrections require a matching current Yahoo identity no older than 30 days, preserve the original source classification and respect the corrected category's group toggle. Closed-end trust units can therefore remain equity securities without being relabeled as ETFs.

Updates use completed sessions, the fourteen-day overlap and the existing adjustment-change checks. Periodic full refreshes are staggered across symbols. Metadata is cached. FX dates use a documented UTC Monday-Friday observation policy, completing at the next UTC midnight plus close delay; provider anomalies are reported. Crypto uses UTC seven-day bars. Sovereign yields retain raw provider levels with `provider_yield_level_unverified` units: no assumed percentage scaling or total-return interpretation. GOVT/IGOV are ETF prices, not individual government-bond prices. Missing macro volume/OHLC fields stay missing; no prices are fabricated.

`YahooProvider` uses a guarded curl-cffi session. Every HTTP send, including redirects, authentication and library retries, is paced and counted. The tested yfinance version is pinned in `pyproject.toml`/`uv.lock`. Request timing and cooldown state are shared under `data/ingestion/`. A Yahoo-job lock coordinates ingestion, reports and valuations in this project. All bundled profiles use a ten-minute cooldown after Yahoo returns HTTP 401, 403 or 429. A longer Yahoo `Retry-After` takes precedence. A price ingestion command shares one request budget across all its provider work.

The guard saves progress and stops new sends during a cooldown. All profiles read the persisted deadline across restarts. Timeouts use bounded backoff. Three consecutive missing or invalid instruments stop the job. Identifiable pauses propagate even when yfinance internally catches an exception.

Each run saves selection/configuration, package versions, symbol outcomes, remaining jobs, request events and elapsed time in `output/runs/market-coverage/`; checkpoints and the registry live under `data/ingestion/` and `data/universe/registry/`. Request events omit URLs, cookies and authentication values. A deliberate symbol cap is a successful partial run. Failed/stale data, active cooldown or exhausted HTTP budget return nonzero with resumable progress. Cache writes have a write-ahead metadata record to recover interruption between data and metadata replacement. Existing object aliases and older captures are preserved; completed jobs run asset consolidation/auditing.

Price ingestion uses lightweight chart identity metadata. `download.quarantine_invalid_rows=true` keeps strict price checks while isolating bad historical observations: the entire original provider response and rejected rows/reasons are retained under `data/market_cache/yahoo/quarantine/`, and only valid rows enter the active cache. No OHLC value is corrected, widened, interpolated or filled. Run status and cache metadata identify quarantined dates and historical gaps; a current latest bar does not imply complete historical coverage. Set this option false to reject the entire affected history instead. Ordinary report configs remain strict by default. For a Yahoo `EQUITY`/official ETF classification conflict, ingestion accepts ETF classification only when the official HKEX or Nasdaq Trader symbol/classification and Yahoo's explicit ETF fund name corroborate it, retaining the conflicting Yahoo source label and a visible note. HK listings must match official currency; US funds must quote in USD.

For uncached ingestion identities, `YahooProvider` fetches the requested daily history once, reads identity from that same chart response, and reuses the untouched frame when `MarketReport` requests prices. This avoids an extra short-history request. Engine date cutoffs, adjustment checks and quarantine still apply. Cached identities and requests outside that captured range use the ordinary downloader. Reports and concurrency calibration do not enable this reuse.

Matching official US/HK listings also supply hints for missing entries in yfinance's timezone cache. Yahoo's chart metadata must agree with the expected exchange timezone before the response can be used; a failed or conflicting response removes the unverified hint. This avoids a separate timezone-setup request without inferring the asset identity or bypassing any HTTP guard.

An invalid captured response is discarded before retrying. Retries also avoid yfinance's historical-response cache; the provider can request a later exclusive end to obtain fresh HTTP data, while `MarketReport` still filters to the original requested/completed-session window before storing prices.

Common limited-partnership units are equity candidates; composite/SPAC units, preferred units and warrant bundles remain separately filtered. Reviewed fund classifications live in `data/universe/classification_reviews.json`. An ETF upgrade is applied before group selection only when fresh native Yahoo identity still confirms ETF type and the same market. The original exchange-directory classification is preserved. This handles commodity trusts such as BAR without forcing an unverified identity or overriding disabled categories.

HK equity/ETF closes use a market-specific check: [HKEX distinguishes traded day high/low from closing prices that may use nominal bid/ask quotes](https://www.hkex.com.hk/Services/Trading/Securities/Overview/Trading-Mechanism?sc_lang=en). A positive finite close outside the traded range is retained unchanged and flagged in run notes and `hk_close_range_review` metadata, with dates and the rule source. This is consistent with the exchange mechanism; it is not independent verification of each Yahoo bar. High/low ordering, opening-price bounds, finite positive prices and volume checks still apply. Other markets retain their existing OHLC bounds. No range or price is widened to force a match.

### Optional concurrency calibration

Calibration is deferred by default. Enable `[calibration].enabled=true` and explicitly invoke:

```bash
uv run market-analysis prices calibrate --workload backfill
uv run market-analysis prices calibrate --workload update
```

It uses up to ten representative configured symbols, validates metadata, then compares workers 1, 2 and 3 at the **same HTTP pacing**, for two repetitions within the shared benchmark request budget. Initial metadata/authentication costs are accounted separately from stage timings. It records throughput, request latency, actual sends and errors. Incomplete/cached samples or access blocks stop escalation. Raw benchmark frames are not written to the price cache; only measurements/provenance are saved. It recommends the lowest worker count within ten percent of the best complete measured throughput. The result is provisional for that connection/workload and never rewrites the config. It does not seek Yahoo's blocking threshold or promise immunity to future rate limits.

## Validate

```bash
cd asset_analytics_system
PYTHONPATH=src python -m unittest discover -s tests -v
python -m compileall -q src tests
market-analysis assets audit
```

The original 62 tests are retained with package imports and regular-Python input checks. Additional integration checks cover deduplication without snapshot loss, atomic cache writes, volume rankings, shared-cache entry plans, numeric screening, chart/benchmark workflows, portable paths and recipe imports. The refactor was also checked with real cached daily/weekly exports, an 11-symbol volume run, a 10-symbol report-chart run, a dated daily-report assembly, all active cache checksums and numeric parity against saved screening results. These checks use captured data; they do not refresh live market prices.

## Futu AI watchlist reports and US/HK screens

`config/research_profiles.toml` defines the watchlist, full-universe registry and worker counts.
The `futu_ai_watchlist` profile uses the enabled report watchlist and creates daily and weekly charts with
Bollinger Bands. Its default is to read the existing price cache. Add `--download` for a targeted
price update. Watchlist reports read existing valuation snapshots. Use the `hk` and `us`
profiles for each market's listed stocks and ETFs. Each uses its own listing registry and
daily and weekly metrics cache. Both use the shared raw price cache and Yahoo request pacing.
The `us_hk` profile remains available for existing cross-market workflows.

```bash
uv run market-analysis metrics build --profile hk
uv run market-analysis metrics build --profile us
uv run market-analysis research hk --download
uv run market-analysis research us --download
```

To refresh completed daily prices, market caps and valuation ratios together for all stocks
in the combined registry, run:

```bash
uv run market-analysis stocks update
uv run market-analysis screen run --name rising_sma_green_candles
```

`stocks update` reuses current prices and valuation snapshots, refreshes older valuation
snapshots that lack market-cap fields, and saves market cap even when forward P/S is unavailable.
It refreshes the USD conversion pairs for HKD and CNY, writes `coverage.csv` and `run.json`
under `output/runs/market-coverage`, and stops on the shared Yahoo cooldown. Rerun the
same command after cooldown to reuse completed writes. The saved selection determines which
stocks are covered. Update the listing selection through the usual universe workflow.

The screen compares both SMAs with the previous completed session, requires the latest close
above both averages, and counts daily candles whose close is strictly above their own open.
The cap threshold uses `fundamental.market_cap_usd`, which joins current cached valuation
and FX data to the price metrics. Missing or stale market caps are unknown by default.
Current market caps are unavailable for historical screens and backtests.

```bash
uv run market-analysis research futu_ai_watchlist
uv run market-analysis research us_hk --screen early_uptrend
uv run market-analysis research us_hk --download --screen early_uptrend
```

Universe downloads use the existing rate limiter, incremental updates and company classifications.
The request allowance renews at each configured download batch, while Yahoo pacing and the
cooldown remain shared. A pause ends the download pass. Restarting the workflow reuses committed
prices and reports instruments still waiting for cooldown. Newly selected instruments or
those with insufficient cached history are routed through the existing price backfill logic
during a universe download. A `research us_hk` run without `--download` prepares metrics from cached
data only.

```bash
uv run market-analysis metrics list
uv run market-analysis metrics build --profile us_hk
uv run market-analysis metrics refresh --metric daily.sma_30
uv run market-analysis metrics status
uv run market-analysis metrics audit
uv run market-analysis screen validate --name early_uptrend
uv run market-analysis screen run --name early_uptrend
uv run market-analysis screen explain --name early_uptrend --symbol AAPL
```

### Raschke daily pullback

`us_raschke_daily_pullback` is a long-only US stock screen adapted from Linda Raschke's
Holy Grail. A daily Wilder ADX(14) cross above 30 arms the screen when positive directional
movement dominates, EMA(20) rises and the entire bar is above the EMA. The first pullback
must touch the EMA within 20 sessions. In the following three sessions a close above the
previous high and the EMA confirms the setup. A gap entirely below the EMA on first contact
or a retest of the old peak before confirmation cancels it. ADX may fall during the pullback.
[Raschke's published rules](https://lindaraschke.net/wp-content/uploads/2026/01/august1997.pdf#page=2)

The screen freezes the lowest low from touch through confirmation and the highest high from
the impulse through the day before the touch. It requires a positive stop distance of at
most 3% of the confirmation close, at least 2.5 times that distance to the old peak, and
20-session median traded value of at least $10 million (adjusted close times volume on
the default price basis). Matches are ranked by planned reward/risk, highest first.
The stop, target, close and planned ratio appear in `matches.csv`.

```sh
uv run market-analysis screen run --name us_raschke_daily_pullback --profile futu_ai_watchlist
uv run market-analysis screen run --name us_raschke_daily_pullback --profile us_hk
uv run python -m market_analysis.backtesting.raschke_pullback
uv run python -m market_analysis.backtesting.raschke_pullback --comparison
```

The replay models a buy limit in the next opening auction at the confirmation close. An
open above the limit leaves the order unfilled. A closing breach of the stop or target,
or the tenth held close, triggers an exit at the following open. An opening fill at or
below the stop exits at the subsequent open. There are no same-session round trips.
Execution uses adjusted prices and charges 10 basis points per side. Overnight gaps and
close-based exits can take losses beyond the planned stop. Each replay freezes its rules,
per-symbol inputs and signal ledger under `output/runs/backtests/`. The default sample is
the current watchlist. The comparison uses a deterministic sample of 1,000 other current
US listings. Both are retrospective and can omit delistings.

Build and refresh both reuse valid data. Every profile maintains adjusted SMA 10, 20, 50, 150
and 200, Wilder RSI 14 and Bollinger Bands with a 20-bar population standard deviation and a
multiplier of 2. The daily and weekly tables publish together under `data/feature_cache`.
The current snapshot may be audited with `metrics audit`. Historical `--as-of` snapshots have
their own scope and cut off bars by the exchange calendar. They use the available source
revision recorded in the snapshot.

Daily indicators use exchange sessions. Weekly indicators use complete weeks with every
scheduled session present. A gap restarts the indicator history after that gap, so a
moving average with an incomplete window remains unavailable. Weekly values carry the
week label and the actual final session date. The watchlist chart cache uses the same rules.

Use `config/screens/early_uptrend.toml` as a template. A comparison uses `metric`, `op` and
either `value` or `other_metric`. Inclusive ranges use `metric` and `between = [low, high]`.
Combine expressions with `all`, `any` and `not`. Use `subtract` and `divide` for arithmetic
between compatible metrics. Returns, up-day shares and SMA changes use fractions, so
0.65 means 65%. RSI uses 0–100. `sma_cross_10_above_20` counts bars since the last observed
crossover and returns infinity when no event occurred in the observed history. `atr_14`
uses the arithmetic mean of 14 true ranges. `rank.by` can group by market, category or
asset type. `limit` applies per group when a grouped ranking is selected.

Screens require fresh data by default. An unavailable value stays unknown through a
negation. Use `--allow-stale` for research that explicitly accepts dated values.
Unknown metric names fail validation. Supported metric parameters are calculated on demand.
Specify persistent screens in the profile's `active_screens` list. Other experimental
metrics are reused for unchanged price sources and refreshed on request.

Screen exports include all decisions, matches, explanations, the metric snapshot manifest
and a compatible chart watchlist under `output/runs/screens`. To chart shortlisted
results, pass that run's `watchlist.json` to `market-analysis report --config
config/weekday_report.toml --watchlist PATH`. For combined PDF and PNG output, set
`--output-mode report --png`. Chart workers keep output order stable and share a figure
between output formats. The default is two chart workers and two metric workers, independently
configurable in the profiles.

## Support and resistance screen

Run the saved screen from the project directory with any ticker list:

```bash
uv run market-analysis screen run --name near_support_resistance --symbols NVDA AAPL 0700.HK
uv run market-analysis screen run --name near_support_resistance --watchlist /path/to/tickers.csv --charts 3
uv run market-analysis screen run --name near_support_resistance --profile futu_ai_watchlist
uv run market-analysis screen explain --name near_support_resistance --symbol NVDA --as-of 2026-11-06T23:00:00Z
```

JSON accepts an array of ticker strings or watchlist records with `symbol` and optional `category`
and `enabled`. CSV requires a `symbol` header and accepts those same optional fields. Inline and file
inputs override the profile selection. Levels screens default to `futu_ai_watchlist`. Pass a different
profile to use its saved selection and price settings. Symbols are case normalized and deduplicated.
The screen uses cached prices. Missing or unsupported inputs are reported per ticker. Stale prices
are unresolved unless you pass `--allow-stale`, and every result includes its actual close date.

The [saved configuration](config/screens/near_support_resistance.toml) searches the last 252
completed sessions. A swing low needs five prior lows at or above it and three later lows above it.
It also needs a closing rebound of at least the larger of 8% and twice ATR14 at the swing, within
20 sessions and before a fresh intraday low. Swing highs reverse those rules. Both checks must have
completed before the level is eligible. Two consecutive later closes beyond a level by more than
half of each session's ATR break it. Historical cutoffs use the cache revision available at run time.

The screen also evaluates the 50-, 150-, and 200-day SMAs as potential support. A latest close within
3% above support or below resistance qualifies, including the boundary. Change `levels.mode` to
`support` or `resistance` to screen one side. Exchange-session gaps restart the usable history;
the results report the scan coverage and any unavailable SMAs. A valid match can qualify with
partial coverage.

Each run publishes `matches.csv` sorted by nearest qualifying level, `results.csv` for the entire
selection, `levels.csv` with confirmed and broken swings and the evaluated SMAs, a chart-ready
`watchlist.json`, and a `run.json` with settings, cutoff, and output checksums. The results include
the price source checksum and distance in percent and ATR units. `--charts N` renders annotated
charts for the first N matches in the run folder. Use `screen validate --name near_support_resistance`
to inspect the effective settings.

Reproduce charts for every ticker in a saved shortlist and assemble a landscape PDF:

```bash
uv run market-analysis screen chart --run-dir output/runs/screens/PATH_TO_RUN \
  --output output/work/watchlist_support_resistance.pdf
```

The command reads the saved `matches.csv` and `levels.csv`, verifies their checksums and the original
cached price revision, and uses the saved cutoff and price basis. Every matching level gets a labeled
dotted line. The PDF opens each category with a divider and fits up to four charts per landscape page.
Individual PNGs and the page manifest are stored under `chart_reports/` in the saved run folder.

Use `--name near_support_resistance_zones` on `screen run` or `screen explain` to find price bands.
The [zone configuration](config/screens/near_support_resistance_zones.toml) defaults to a 5% maximum
band width and a 10% maximum distance from the nearer edge. At least two separate visits and one
major reversal are required. Retests need a 3% or one pre-touch ATR closing move, whichever is larger.
Visits must be at least five sessions apart and have a close on the rebound or rejection side of the
combined band between them. Overlapping hypotheses that share a visit prefer more visits, then the
latest visit, then a narrower band. Two consecutive closes beyond the far edge by more than half
their own ATR break a band. The wider bounds of an updated zone apply once the additional visit is
confirmed. The output records width, dates, break status, and the individual visits in `zones.csv`.
`screen chart` accepts these runs and draws the matched bands and their visits with the same PDF layout.

## VCP and cup-with-handle screen

Run the US stock and ETF preset and chart its matches:

```bash
uv run market-analysis screen run --name us_base_patterns --profile us_hk
uv run --extra reports market-analysis screen chart --run-dir output/runs/screens/PATH_TO_RUN \
  --output output/work/us_base_patterns.pdf
```

The [US preset](config/screens/us_base_patterns.toml) and
[Hong Kong stock preset](config/screens/hk_base_patterns.toml) implement the daily
[pattern specification](output/runs/investment-research/programmatic_vcp_and_cup_with_handle.md).
Both use consecutive, completed split-adjusted bars from the cache and allow one session
of lag. The two detectors have separate labels and pivots, and a ticker can match both.

VCP tests adjacent pullbacks against the uptrend at the first peak, rising lows, and
final-contraction volume dry-up. Cup with handle tests a rounded cup, a prior advance,
and an upper-half handle with quieter volume. A setup freezes its pivot. A price breakout
occurs when the next close exceeds that pivot, and its separate volume flag requires
1.40 times the mean of the prior 50 sessions. The output preserves all qualifying
rim pairs, their anchors, each pivot, and the price and setup dates. The PDF
replays the matches against the saved cache revisions.

The match CSV and charts include the VCP five-session closing range, plus cup handle
retracement and sessions since the handle low. The CSV flags VCP ranges below 2.5%
and handle lows confirmed by the detector's two-sided swing rule. Breakout rows carry
the measurements from the prior setup close. These fields are informational.

Replay breakout outcomes from saved US and HK price-screen snapshots:

```bash
uv run python -m market_analysis.backtesting.pattern_breakouts US_RUN_DIR HK_RUN_DIR \
  --output output/runs/backtests/pattern_breakouts
```

The study uses each base's first qualifying close and freezes the pivot and support
for ten exchange sessions. It counts the first close above pivot if it has at least
1.40 times the prior 50-session mean volume and support held through that close. The
setup ledger distinguishes price-only breaks, support breaches and expiry. Each
observation needs ten usable follow-up bars. The input universe represents the saved
listings and has survivorship and cached-price coverage limitations.

## U.S. Stage 1-to-Stage 2 screen

The three cache-only US breakout profiles share the listing universe and a completed
US session. Run them together to read the price cache once.

```sh
market-analysis research us_hk --screen us_peter_brandt --screen us_william_oneil --screen us_david_ryan --as-of 2026-11-30T22:00:00Z
```

Use `market-analysis screen validate --name us_william_oneil` or `screen explain`
with the same cutoff and a symbol. The run folders contain the saved selection,
all listing outcomes, and separate formation rows with their proposed levels.
The growth-stock profiles use local ranking proxies. `review` means a required
input was unavailable for a formation that cleared its known gates. An armed
setup still needs its price and volume trigger. The levels are conditional
research outputs and the screen does not simulate order fills.

The [Minervini profile](config/screens/us_stage1_to_stage2.toml) defines the Trend
Template, the Stage 1 base, and the price and volume checks for a supported advance.
Run it against the maintained U.S. listings or pass the selection JSON from a fresh
`market-analysis universe preview --groups us_equities --refresh`.

```bash
uv run market-analysis screen run --name us_stage1_to_stage2 --universe-snapshot SELECTION_JSON
uv run --extra reports market-analysis screen chart --run-dir RUN_DIRECTORY
```

The screen records missing or insufficient price data as unresolved. A dated
TradingView capture can fill verified gaps via `--supplemental-quotes`. Supply `--rs-ratings` with a
CSV of `symbol`, `session` and `rs_rating` to use official IBD ratings for the
screen date. Otherwise it uses a price-return percentile. `results.csv` gives
the disposition for every listing, and `matches.csv` contains the qualifying
evidence. The report ranks sectors by match count.

## Flat or down, then rising

Run the saved US and Hong Kong stock screen with a configurable base window:

```bash
uv run market-analysis screen run --name flat_or_down_then_rising --setup-sessions 10
uv run --extra reports market-analysis screen chart --run-dir output/runs/screens/PATH_TO_RUN \
  --output output/work/flat_or_down_then_rising.pdf
```

Groups A, B, and C require at least 7 of 10, 13 of 20, or 20 of 30 candles
that close above their open, respectively. The base uses the immediately
preceding sessions. The screen tests each group against consecutive cached
exchange sessions, saves full measurements and sector sources, and lets a
ticker qualify independently for each group. The report groups rows by
market, rising window, and sector.

## Event studies and portfolio backtests

Use cached prices with saved TOML rules. Every run reports the dates
supporting its results and saves a separate annotated PNG per retained event
or trade. See [backtesting commands and configuration](docs/backtesting.md).

```bash
uv run market-analysis study run --name btc_rsi_below_18
uv run market-analysis backtest run --name early_uptrend_ma_pullback
```

## Price-led discovery

Start with the offline US large-cap pilot, then open the local report and review its frozen research queue.

```sh
market-analysis discovery scan --scope us_large_cap --as-of "$(date -u +%FT%TZ)"
```

See [price-led discovery](docs/discovery.md) for the full-cache workflow, studies, and reviewed plan publication.

## Fundamentals and ETF research data

Run `market-analysis fundamentals plan --pilot` to preview the five-market collection. The [fundamentals guide](docs/fundamentals.md) covers refresh, recovery, coverage and point-in-time screens.

## Fund activity

Compare reported share positions by stock, institutional manager or fund series. Run `uv run market-analysis fund-activity show --symbol NVDA --quarter 2026Q3` to query the local pilot. The [fund activity guide](docs/fund_activity.md) covers SEC backfills, ARK trades, iShares holdings and watchlist PDF reports.
