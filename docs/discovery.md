# Price-led market discovery

Discovery uses the shared daily cache and requires a timezone-aware cutoff. Begin with the US large-cap pilot to validate local data, research capacity, and coverage before running a broader analysis.

```sh
market-analysis discovery scan --scope us_large_cap --as-of "$(date -u +%FT%TZ)"
market-analysis discovery publish --run-dir PATH --evidence PATH
```

The first milestone is a published, reviewed US-listed pilot with linked source evidence, qualified watchlist entries or ready conditional plans, and explicit data coverage. The pilot requires a cached US stock identity and an eligible completed-session company capitalization above US$10 billion. Study results and historical reconstruction are follow-on work. The workflow archives the inputs needed for those studies while you run and publish the pilot.

For the whole US listing scope, refresh the two official symbol directories and run the following scope. It includes exchange-listed stocks, depositary receipts, REITs, preferred stock and ETFs. ETF names with known leveraged or inverse structures remain in price coverage while the candidate filter excludes them. Unclassified capitalization stays visible. The report reconciles the official scope with the cache and includes missing histories, identity-pending listings and a searchable symbol table. OTC listings and exchange-traded notes fall outside this scope.

```sh
market-analysis universe preview --groups us_equities us_etfs --refresh
market-analysis discovery scan --scope us_listed --as-of "$(date -u +%FT%TZ)"
```

The `us_listed` reference import accepts the unfiltered Nasdaq stock screener and its dated table. It enriches matched stock identities while leaving ETF exposures and structures unclassified where the archived sources provide insufficient information.

```sh
market-analysis discovery audit
market-analysis discovery enrich --pilot-from PATH --limit 20 --refresh-benchmark
market-analysis discovery import-nasdaq --screener DOWNLOAD_JSON --dated-screener DATED_JSON --earnings DAY_JSON
market-analysis discovery scan --scope full_cache --as-of "$(date -u +%FT%TZ)"
```

`enrich` uses the shared Yahoo request guard and checkpoints original responses. It refreshes sector and industry independently of capitalization. Recent complete profiles reuse capitalization linked to the latest completed session, and completed-session cap refreshes are at most once per session when Yahoo supplies an archived response. `--refresh-benchmark` checks and updates the US index alone through the shared price workflow. `import-nasdaq` archives downloaded structured screener data and calendar rows. Its dated table corroborates the pricing session for the matching source row. Scan, audit, study and publish read local inputs. A completed run is named by cutoff and input hash. New evidence and studies each create linked immutable folders inside that run.

## Valuation and alert coverage

Capitalization freshness compares the represented valuation session with the most recent completed exchange session, after the configured close delay. The availability timestamp is separate. Friday's close remains current through the weekend and Monday pre-open. Legacy values with only a retrieval timestamp remain unverified, and a dated quote observed during the current regular session stays ineligible until there's a closing observation. A source-dated quote is corroborated against the cached close within the greater of one half-cent or 10 basis points. That tolerance applies to reference data reconciliation. If the source was the immediately preceding session and the price cache has the new completed close with zero recorded splits, a marked value can carry the prior session's implied shares across one session. The mark applies the change between the two cached closes. The row discloses inference, source and represented dates, the original reported cap, price disagreement, factor, and any known share-basis dispute. Share issuance or unrecorded corporate actions can affect this estimate. FX freshness is evaluated separately. The current pilot uses the $10–<50B, $50–<200B and $200B+ analysis bands alongside the detailed individual cap labels.

Only market-adjusted group changes with a verified benchmark and a 0.30-or-larger change surviving deletion of the most influential observation are surfaced prominently. Raw and individual effect-size diagnostics remain available in structured records. Non-overlapping 60/252-session windows use coverage checks and show membership and benchmark changes. Market adjustment and influence removal do not provide a significance test. Broad significance alerts would require a pre-defined testing family, time-series dependence and false-discovery controls that account for pair selection.

Opposite-direction alerts require an absolute peer return of at least 0.25%. The report shows sensitivity at 0.10%, 0.25%, and 0.50%. This is an experimental rule. Exceptional relative moves remain separately visible. Volume context compares the instrument's relative volume to the median across independent issuers when at least 80% of that market cohort has volume data. Earnings rows map pre-market and after-hours listings to the respective reaction session. A listing without timing can flag either adjacent session, with timing unknown. The MSCI and OCC tags cover only their explicitly named schedules. A covered day without a listing or match describes that source's coverage. Uncovered activity remains unknown.

## Inputs and outputs

Open `index.html` locally. Its filters and paginated tables work offline. `briefing.md` links to annotated shortlist charts. Structured records include coverage states, observations, complete candidate rows, group membership, breadth, correlations, divergence and research packets. The manifest verifies every artifact. `inputs.json` retains configuration, source-price and metadata hashes, classification snapshots, market calendars, benchmark identities and available timestamps. Frozen prices point to content-addressed objects. Preserve those objects with the run bundles.

Stocks use provider sector and industry mappings and dated source-backed overrides for verified issuer identity. Fund and crypto classifications also accept dated overrides. Unverified fund structure blocks promotion. Verified duplicate issuers count once in breadth. Matrix rows show a group’s usable coverage and independent issuer count. Breadth uses normalized instrument-level volume. Prices use adjusted OHLC for analytical returns and structural features. Quote levels use the latest provider-close share basis. A market without a verified cached benchmark uses a coverage-qualified local comparison basket. FX conversions use units of local currency per USD with separate cap and FX dates.

Technical notes are indexed in [AhJu trading course](../../other/AhJu%20trading%20course.md), [Trade Like a Stock Market Wizard](../../other/Trade%20Like%20a%20Stock%20Market%20Wizard.md), and [Wyckoff accumulation phases](../../other/Wyckoff-accumulation-phases.md). The software records approximate setup conditions. Review chart structure before assigning a named pattern.

## Reviewed evidence

Read local research and visit original sources in the built-in browser. Save source captures in their research archives and cite them from the evidence record. Availability is distinct from capture time. Evidence published and available before the frozen scan can be captured and reviewed afterward. Use the source timezone or UTC and record numeric attribution, units, dates, and contradictions.

The evidence JSON contains `schema`, `run_id`, `sources`, and `reviews`. Add each primary candidate ID from `research_queue.json` when reviewed. Record structured archives and distinguish publisher references available only through an index from full captured source pages. A preliminary export has no source-backed review and cannot satisfy the first publication milestone. Research-evidence `supported` describes an assessment of sources. `supported_predictive_relationship` has a separate, stricter forecasting standard.

```json
{
  "schema": 1,
  "run_id": "<scan manifest run_id>",
  "sources": [{
    "id": "release",
    "name": "Issuer release",
    "url": "https://example.com/release",
    "published_at": "2026-11-10T16:30:00Z",
    "available_at": "2026-11-10T16:30:00Z",
    "captured_at": "2026-11-16T12:00:00Z",
    "paraphrase": "Reviewed explanation of the announcement and the associated risks.",
    "numeric_claims": [{"value": 12, "unit": "percent", "attribution": "Issuer, year-over-year comparison"}]
  }],
  "reviews": [{
    "candidate_id": "<primary candidate id>",
    "status": "mixed",
    "reviewer": "Analyst",
    "reviewed_at": "2026-11-16T12:15:00Z",
    "explanation": "company_specific",
    "assessment": "The timing fits the release. Peer evidence remains thin.",
    "source_ids": ["release"],
    "contradictions": ["Prior-period base may explain part of the acceleration."],
    "chart_reviewed": true,
    "event_policy": "Reassess the business evidence at the next completed reporting period.",
    "event_dates": [],
    "earnings": {"date": "2027-02-10", "source_id": "release"},
    "spans_earnings": true,
    "business_invalidation": "Two successive reporting periods below the documented baseline.",
    "target": {"price": 125, "source_id": "release", "basis": "Documented valuation sensitivity"}
  }]
}
```

Target basis must be credible at review. A frozen resistance objective may use `kind: frozen_overhead` and the exact recorded `overhead_supply` price. A fund review can verify ordinary structure with `fund.structure` and `fund.source_id`. The publisher refreshes completed bars, checks the original share basis and stop geometry, and calculates cost-adjusted reward/risk using the maximum chase price. A stock plan needs dated earnings evidence. Short horizons block new entries near earnings and set exit timing. Longer horizons record earnings exposure and business invalidation. Reviewed, qualifying plans are exported to separate horizon-specific files for the existing TradePlan reader. Daily tracking records observed levels, expiry and ambiguous bar ordering.

Tests cover cache snapshots, pilot eligibility, price alignment, peer exclusion, return relationships, synthetic leadership, evidence timestamps, and trade-plan ordering.

## Leadership follow-on

```sh
market-analysis discovery study --run-dir PATH --mode exploratory
market-analysis discovery study --run-dir PATH --mode as_known
```

Exploratory studies use current cohorts for description. As-known studies use membership snapshots archived before an effective session and contemporaneously archived daily observations. Monthly rebalance does not limit event anchors to the rebalance date. On-demand scans leave unobserved days as gaps, so monthly membership snapshots alone provide insufficient daily data. Thirty independent 21-session out-of-sample outcomes take about 2.5 years of outcomes alone, before training, purging, event sparsity, or gaps. Five-session outcomes can mature sooner.

The current study code uses chronological folds, a block bootstrap, and Holm correction. The 999-draw default gives a minimum p-value of 0.001. More than 50 eligible tests prevent a rejection at 5% under that resolution. Address the pre-specified test family and bootstrap resolution when resuming predictive research. The support standard remains three completed out-of-sample folds, 30 non-overlapping relevant events, consistent positive incremental forecasting performance, as-known inputs, and adjusted significance at 5%.
