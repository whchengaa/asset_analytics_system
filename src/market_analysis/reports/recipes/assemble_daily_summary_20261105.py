"""Assemble the November 5 daily report from saved research and audited prices."""
from __future__ import annotations
from market_analysis.reports.context import history_url as history, money, pct, records


from market_analysis.reports.recipe_replay import publish_recipe, replay_job


@replay_job('daily-2026-11-05', 'output/runs/daily/2026-11-05')
def main(work):
    from market_analysis.paths import REPOSITORY_DIR
    import hashlib
    import json

    ROOT = REPOSITORY_DIR
    FOLDER = work
    OUTPUT = work / "daily_market_report_2026-11-05.md"
    ORDER = ["MSFT", "WDAY", "DOCU", "ALGN", "META", "FSLR", "VICI", "NVDA", "COHR", "GFS"]
    prices = {r["symbol"]: r for r in records(FOLDER / "price_snapshot.csv")}
    bench = {r["symbol"]: r for r in records(FOLDER / "benchmark_snapshot.csv")}
    audit = json.loads(
        (
            FOLDER / ("execution.json" if (FOLDER / "execution.json").exists() else "notebook_execution.json")
        ).read_text()
    )
    assert audit.get("source_unchanged", audit.get("source_notebook_unchanged", False))
    assert set(prices) == set(ORDER)
    assert all(r["date"] == "2026-11-04" for r in prices.values())
    bars = {}
    for symbol in ORDER:
        rows = records(FOLDER / f"{symbol}_daily_source.csv")
        last = rows[-1]
        assert last["Date"].startswith("2026-11-04")
        bars[symbol] = dict(
            high=float(last["High"]),
            low=float(last["Low"]),
            volume_ratio=float(last["Volume"]) / (sum(float(r["Volume"]) for r in rows[-21:-1]) / 20),
        )

    def bc(symbol, key="close"):
        return float(bench[symbol][key])

    def ma(symbol, window):
        return money(prices[symbol][f"ma{window}"])

    qqq_distance = (bc("QQQ") / bc("QQQ", "ma200") - 1) * 100
    soxx_distance = (bc("SOXX") / bc("SOXX", "ma200") - 1) * 100
    yield_change = (bc("^TNX") - bc("^TNX", "previous_close")) * 100
    parts = [
        f"""# Daily market report - 5 November 2026

**Next U.S. session:** Thursday, November 5, 09:30-16:00 EST / November 5, 22:30-November 6, 05:00 HKT.  
**Research window:** November 4, 08:30-November 5, 08:30 HKT. Charts use November 4 regular-session closes; COHR's new earnings came after that close.

**My judgment:** Favor operating clouds, established software and selective healthcare. MSFT has the strongest price confirmation; WDAY and DOCU offer less extended entries. Broad semiconductor dip-buying lacks confirmation.

## What moved the market and what matters next

| Market / proxy | Nov 4 close | Session change |
|---|---:|---:|
| [S&P 500]({history('^GSPC')}) | {bc('^GSPC'):,.2f} | {pct(bc('^GSPC','day_change_pct'))} |
| [Dow Jones]({history('^DJI')}) | {bc('^DJI'):,.2f} | {pct(bc('^DJI','day_change_pct'))} |
| [SOXX / semiconductors]({history('SOXX')}) | {money(bc('SOXX'))} | {pct(bc('SOXX','day_change_pct'))} |
| [XLV / healthcare]({history('XLV')}) | {money(bc('XLV'))} | {pct(bc('XLV','day_change_pct'))} |
| [XLF / financials]({history('XLF')}) | {money(bc('XLF'))} | {pct(bc('XLF','day_change_pct'))} |
| [XLE / energy]({history('XLE')}) | {money(bc('XLE'))} | {pct(bc('XLE','day_change_pct'))} |
| [U.S. 10-year yield]({history('^TNX')}) | {bc('^TNX'):.3f}% | {yield_change:+.1f} basis points |

**Price facts:** [QQQ]({history('QQQ')}) closed **{money(bc('QQQ'))} ({pct(bc('QQQ','day_change_pct'))})**, **{qqq_distance:.2f}% above its {money(bc('QQQ','ma200'))} 200-day SMA**. SOXX is **{abs(soxx_distance):.2f}% below its {money(bc('SOXX','ma200'))} 200-day SMA**. [VIX]({history('^VIX')}) fell **20.26% to 16.61**: less broad-market fear alongside semiconductor weakness.

**1. Policy: usable capacity versus future projects.** Saved sources report Democratic control of Congress; Gaetano reproduces an AP Texas projection for Hinojosa. Texas holds **32% of U.S. data-center MW under construction** in his Baxtel dataset. SemiAnalysis models **30.3GW of 2028 exposure in a pause-candidate sweep**, versus **5.7GW** in its less restrictive case. Its **2027 pipeline: 33.8GW, three-quarters already under construction**. Exposure is not cancellation. [Gaetano][texas] | [SemiAnalysis][backlash]

**My inference:** Existing capacity may gain scarcity value; unpermitted projects face delays. Campaign proposals do not establish final rules.

**2. Earnings: demand remains strong; price rewards are selective.** COHR reports **$2.37B revenue**, **40.6% adjusted gross margin**, and a **$20B, five-year PhotonLink agreement** ramping in **early 2028**. GFS's communications/data-center sales grew **81%**, yet shares fell **5.95%**. Citrini estimates annualized hyperscaler capex near **$1T** against ecosystem recurring revenue of **at least $200B**, favoring relative value and non-hardware themes. These are different aggregates, not a company ROI calculation. [COHR][cohr] | [GFS][gfs] | [Citrini][themes]

**3. Macro: cheaper oil, persistent costs.** Brent closed **{money(bc('BZ=F'))}**; Gordon reported a **19.6% three-day drop**. ADP hiring was **86,000** and ISM Services **54.9**, with **no commodities reported falling in price**. Sustained disinflation remains conditional on diplomacy and supply. [Oil][oil] | [ADP][adp] | [ISM][ism] | [Costs][ism-prices]

| Next-session scenario - my judgment | Likelihood | Confirmation |
|---|---|---|
| Rotation continues; selective technology holds | Most likely; medium conviction | QQQ holds {money(bc('QQQ','ma200'))}; cloud/software support survives. |
| Semiconductor relief rally | Plausible; lower conviction | COHR holds its post-earnings opening range; SOXX stops making lower lows. |
| Broad rally fades | Plausible; medium conviction | QQQ loses its 200-day SMA or yields reverse sharply higher. |

## Three sector priorities

| Sector / industry | Hard numbers | What to prepare |
|---|---|---|
| **1. IT - operating clouds and established software** | MSFT **{pct(prices['MSFT']['day_change_pct'])}**; WDAY AI ARR **near $600M, +200%+ YoY**; DOCU IAM **over 15% of ARR**. | Gaetano favors MSFT's usable capacity; Citrini favors durable records and workflows. Require a retest after strong moves. [Gaetano][texas] / [Citrini][themes] |
| **2. Healthcare - cyclical recovery** | XLV **{pct(bc('XLV','day_change_pct'))}**; ALGN **{pct(prices['ALGN']['day_change_pct'])}**. Citrini reports ALGN's first North American orthodontist shipment growth in **six quarters**. | Prefer improving operating evidence; Citrini is trimming some stretched AI-linked healthcare exposure. [Citrini][themes] |
| **3. Clean energy - solar** | TAN **{pct(bc('TAN','day_change_pct'))}**; FSLR **{pct(prices['FSLR']['day_change_pct'])}**, closing **{(1-float(prices['FSLR']['close'])/bars['FSLR']['high'])*100:.1f}% below its session high**. Citrini cites **about 10x earnings**. | Policy repricing is underway, but FSLR's intraday fade argues for support confirmation. [Citrini][themes] / [INB][inb] |

**Next catalysts:** Thursday **20:00 HKT** BoE decision; **21:30 HKT** U.S. productivity/unit labor costs and expected weekly claims. Friday **21:30 HKT** payrolls is the next major labor test. AAOI earnings are listed for November 5, with the precise call time unresolved in the saved calendar. [BoE][boe] | [BLS calendar][bls] | [Claims][claims] | [AAOI][aaoi-calendar]

### Proposed actions for November 5

1. **Prepare MSFT / WDAY / DOCU first.** Favor a controlled retest and hold; MSFT's **6.68%** rise already reflects enthusiasm. Use the ticker-specific failure levels below.
2. **ALGN / FSLR / VICI:** Add rotation exposure only after support forms. ALGN and FSLR remain below their 200-day averages; VICI is a recovery setup with a separate cash-yield thesis.
3. **NVDA / META:** Require a reclaim of the 200-day SMA. Citrini's relative-value preference does not establish an outright long entry. Keep GFS lower priority until price confirms its growth story.
4. **COHR:** Reset the plan around the first **30 minutes** and VWAP after earnings. Avoid using its pre-results close as a live post-results quote. Keep exposure selective into Friday's payrolls.

## Top 10 stocks for the coming trading day

"""
    ]
    profiles = {
        "MSFT": dict(
            name="Microsoft",
            confidence="Medium",
            facts="Gaetano ranks MSFT best positioned for a slower buildout, citing engineering gains that released CPU capacity and enabled more GPU allocation despite delayed third-party deliveries. The **32% Texas construction share** describes the market, not MSFT's own footprint. [Gaetano][texas]",
            judgment="The strongest confirmed cloud move in this group. Monetizing existing capacity is a credible advantage, but today's large gain makes the next entry price important.",
            setup="Prefer a pullback that holds **$542.34**, Wednesday's low, followed by an opening-range/VWAP reclaim. A sustained break below $542.34 cancels that continuation setup; **$559.15** is the next price test.",
        ),
        "WDAY": dict(
            name="Workday",
            confidence="Medium",
            facts="Citrini reports AI ARR **near $600M (+200%+ YoY)**, **5,500 customers using agents** and roughly **900** agent-feature buyers with a **12% uplift**. Its thesis favors ownership of enterprise records; AI monetization still has to offset any seat cannibalization. [Citrini][themes]",
            judgment="An evidence-backed way to express Citrini's software rotation, with price above both main averages. The close well below $208.65 shows that follow-through still needs proving.",
            setup=f"Watch a controlled retest of **{ma('WDAY',20)}** and a new higher low before entry. Failure below that 20-day area cancels the immediate plan. **$208.65** is Wednesday's supply test.",
        ),
        "DOCU": dict(
            name="DocuSign",
            confidence="Medium-low",
            facts="Citrini cites **1.9M customers** and IAM exceeding **15% of ARR**, up from **12.6%** the previous quarter. Active MCP-connected accounts rose **more than 4x**. Those adoption figures support the workflow thesis; they do not quantify incremental profit. [Citrini][themes]",
            judgment="A less extended software candidate than MSFT. Wednesday's small gain and ordinary volume favor patience for support rather than treating it as a strong breakout.",
            setup=f"Prefer a retest that holds the **{ma('DOCU',20)} 20-day SMA**, followed by a higher low and VWAP reclaim. Losing that average invalidates the setup; **$83.35** is the prior session's high.",
        ),
        "ALGN": dict(
            name="Align Technology",
            confidence="Medium after support forms",
            facts="Citrini adds cyclical-value healthcare exposure and reports that ALGN's North American orthodontist shipments grew in Q3 for the **first time in six quarters**. The export does not give a shipment-growth percentage; none is inferred. [Citrini][themes]",
            judgment="A clear operating inflection with a strong price response, aligned with healthcare's leadership. The nearby 200-day average is the next test, so avoid chasing the first jump.",
            setup=f"Prefer a pullback that forms a higher low above **$156.27**, then a reclaim of the opening-range high. A loss of $156.27 cancels the setup. **$166.63** and the **{ma('ALGN',200)} 200-day SMA** are overhead tests.",
        ),
        "META": dict(
            name="Meta Platforms",
            confidence="Medium-low until reclaim",
            facts="Citrini favors **long META / short Alphabet** as relative value. Gaetano sees AI monetization through advertising as distinct from selling cloud capacity. A saved Reuters screenshot reports a **$15B, five-part bond sale** for AI expansion; funding remains material. [Citrini][themes] | [Gaetano][texas] | [Bond report][meta-bond]",
            judgment="A useful monetization-led AI candidate, with a smaller gain than MSFT. The price remains just below its 200-day average, so the chart has not yet confirmed the relative-value thesis.",
            setup=f"Require a reclaim/retest of **{ma('META',200)}**, the 200-day SMA, while holding VWAP. A sustained loss of **$624.50** invalidates that recovery attempt; **$643.09** is Wednesday's high.",
        ),
        "FSLR": dict(
            name="First Solar",
            confidence="Medium-low",
            facts="Citrini cites valuation near **10x earnings** and favors solar economics alongside potential policy support. INB identified solar leadership and linked it to election expectations. Those are valuation and policy arguments; a new subsidy or order is not established by the election. [Citrini][themes] | [INB][inb]",
            judgment="The solar theme has both author support and heavy trading volume. The large fade from $214.87 weakens the case for chasing and makes the session low an important check.",
            setup="Require **$193.49** to hold and a new opening-range/VWAP reclaim before entry. Failure below $193.49 cancels the immediate setup. **$214.87-$215.09** is the prior high/200-day resistance area.",
        ),
        "VICI": dict(
            name="VICI Properties",
            confidence="Medium",
            facts="Citrini cites a **7.5% yield**, historical **4-5% annual AFFO-per-share growth**, **100+ experiential properties** and a **$2B buyback authorization**. The yield is its publication snapshot; authorization does not mean the full amount has been spent. [Citrini][themes]",
            judgment="A differentiated alternative to hardware, combining the experience-spending thesis with income. Lower yields help the setup, but the stock still needs to recover its long-term average.",
            setup="Watch a break/retest of **$25.38** after support forms. A sustained break below **$24.80** invalidates that continuation plan; the **$26.91** 200-day area is the next broader checkpoint.",
        ),
        "NVDA": dict(
            name="Nvidia",
            confidence="Low until price confirms",
            facts="Citrini compares NVDA at **about 17x forward consensus earnings** with AMD at **36x**, using its November 3 valuation snapshot. Revenue grew **more than 5x since 2023**, versus AMD's **about 2x**. The proposed trade is relative value, **long NVDA / short AMD**. [Citrini][themes]",
            judgment="The preferred chip-quality candidate in Citrini's comparison, but Wednesday's decline and loss of the 200-day average argue against an immediate dip-buy. Keep this as a conditional recovery watch.",
            setup=f"Require a reclaim and successful retest of **{ma('NVDA',200)}**, the 200-day SMA, before considering an outright long. A loss of **$199.68** invalidates the near-term rebound attempt.",
        ),
        "COHR": dict(
            name="Coherent",
            confidence="Medium after post-results confirmation",
            facts="Gaetano's saved executive slide reports **$2.37B revenue (+56%)**, **40.6% non-GAAP gross margin**, **$2.09 non-GAAP EPS**, and FY27 growth expected **above 60%**. A new PhotonLink LTA is valued at **about $20B over five years**, ramping in **early 2028**. That is a multiyear agreement, not current-quarter revenue. [Gaetano / executive slide][cohr]",
            judgment="The strongest fresh optical catalyst, with bookings and a new ramp supporting demand. Its after-close results may change the chart materially; let the new session establish support.",
            setup="Use a fresh **30-minute opening range**. Consider a break/retest of its high while holding VWAP; failure below the new range's low cancels the trade. Wednesday's **$187.16-$205.49** range predates earnings.",
        ),
        "GFS": dict(
            name="GlobalFoundries",
            confidence="Low until price confirms",
            facts="Gaetano reports **$1.899B revenue (+13%)**, **$0.53 adjusted EPS**, and **31.4% adjusted gross margin (+540bp)**. Communications/data-center sales rose **81% to $316M**. Management targets a **$1B photonics annualized exit rate in 2027** and about **$4B next-year net capex**; customer funding for roughly **one-third** was still being finalized. [Gaetano][gfs]",
            judgment="Photonics demand is encouraging, while spending and a weak chart keep this below the confirmed rotations. The 2027 exit-rate target is not $1B of already earned annual revenue.",
            setup="Require a reclaim/retest of **$42.20**, Wednesday's high, with sector stabilization. A break below **$39.03** cancels that rebound attempt. Until then, keep it as a watch rather than an active entry.",
        ),
    }
    for rank, symbol in enumerate(ORDER, 1):
        p, row, bar = profiles[symbol], prices[symbol], bars[symbol]
        image = FOLDER / f"charts/{symbol}_daily.png"
        assert image.is_file()
        parts.append(f"### {rank}. {symbol} - {p['name']}\n\n![{symbol} daily notebook chart]({image})\n\n")
        parts.append(
            f"**Price facts - Nov 4:** **{money(row['close'])} ({pct(row['day_change_pct'])})**; 20-day SMA **{ma(symbol,20)}**; 200-day SMA **{ma(symbol,200)}**. Volume **{bar['volume_ratio']:.2f}x** the preceding 20-session mean. [Price history]({history(symbol)})\n\n"
        )
        parts.append(f"**Fundamentals - source-reported results / forecasts:** {p['facts']}\n\n")
        parts.append(f"**My judgment - setup confidence: {p['confidence']}.** {p['judgment']}\n\n")
        parts.append(f"**Entry / failure - my conditional plan:** {p['setup']}\n\n")
    parts.append(
        """## Three priority readings

1. **[Citrini - State of the Themes: The End of the Trade (as we know it)][themes].** The highest-priority portfolio reset: AI relative value, established software, healthcare value and experience spending. Read the underlying company evidence alongside its capex thesis.
2. **[Gaetano - Hinojosa Wins Texas. What Does This Mean for the AI Trade?][texas].** The clearest distinction between usable capacity, delayed delivery, utilization gains and funding costs. Explains the MSFT preference without assuming all clouds benefit equally.
3. **[Invest No Bullshit - Politics and Stocks Fight Back, November 4][inb].** Technical discipline: **Range (to downtrend)**, **36% NYSE / 51% Nasdaq breadth**, and no individual observation-stock picks. Its election expectations and market figures predate the November 4 U.S. close.

### Methodology, coverage and limits

**Scope and weighting:** Research uses saved Markdown in all nine requested folders; no article/post was opened or refreshed for this report. Citrini receives the greatest fundamental weight; INB supplies the technical market filter. Individual-stock SMA, volume and entry analysis is mine, not an attributed author recommendation. Scenario likelihoods and setup confidence are qualitative judgments, not calibrated probabilities.

**Freshness:** Latest captures end November 5 at **08:21 HKT Citrini**, **07:48 tech list 1 / macro / Feedly / Gaetano**, **07:49 general Substack**, and **07:50 Patreon / SemiAnalysis**. Tech list 2 ends **November 4, 20:54 HKT**. Feedly and the latest SemiAnalysis profile scan add no new articles in their final increments. Their recent saved articles supply background, including SemiAnalysis's pre-election construction model. The Nov 4 Patreon premarket attachment remains unresolved in its Markdown export; its unavailable contents are not inferred.

**Facts and forecasts:** Financial results, policy reports and valuations are source-reported, not independently audited. Election control is reported by saved sources; a media race call is distinct from certification. Proposed permit pauses are not final implementation rules. Ren's article and SemiAnalysis background are accessible previews. Citrini's dedicated detailed export says FSLR is near **10x earnings**; this takes precedence over the Following-feed summary's ambiguous 10x phrasing. COHR's slide reports **56%** revenue growth, while another saved post says **50%**; the slide figure is used and the discrepancy retained here. Growth guidance, capex plans, agreement values and capacity scenarios are forward-looking.

**Prices and construction:** Separate Yahoo price-history downloads update all **10 charts through November 4** using the existing notebook, with no saved notebook or personal-watchlist edits. Charts use provider-close OHLCV and standard mode, without entry/failure lines; all prices are USD. Volume ratios use the preceding 20 sessions; chart volume averages use 50. SMA is a simple average and differs from INB's EMA. The 10-year series is already in percent. Brent is a continuous-futures snapshot; reported three-day performance is attributed to Gordon rather than calculated across potentially revised contracts. RVTY was excluded after its repeated provider bar had an open above its high; the raw bar was preserved and not repaired.

**Execution:** The separate report CSV contains the ten candidates. Opening-range/VWAP conditions are observable only during the next session; gaps can bypass failure levels. COHR's chart predates its new results. Event times come from the saved calendar and may change. This report is conditional market preparation, not a direction to buy all ten stocks.
"""
    )
    urls = {
        "themes": "https://citriniresearch.com/p/state-of-the-themes-556",
        "texas": "https://gaetanoresearch.substack.com/p/hinojosa-wins-texas-what-does-this",
        "backlash": "https://newsletter.semianalysis.com/p/the-datacenter-backlash-goes-bipartisan",
        "cohr": "https://x.com/Gaetano2026/status/2118095856620773559",
        "gfs": "https://substack.com/chat/group/36a69bf8-d9e4-454f-b19a-511a000d0b65/post/c9ea6658-4ba4-48af-9138-19b47a88ae5f",
        "oil": "https://x.com/KevRGordon/status/2118102324203655347",
        "adp": "https://x.com/KevRGordon/status/2117991755274723756",
        "ism": "https://x.com/KevRGordon/status/2117995539593855192",
        "ism-prices": "https://x.com/KevRGordon/status/2118001880689435127",
        "inb": "https://www.patreon.com/investnobullshit/posts/mei-gu-ri-bao-yu-174339837",
        "meta-bond": "https://x.com/PhotonCap/status/2118026960043712790",
        "boe": "https://www.bankofengland.co.uk/monetary-policy-summary-and-minutes/2026/november-2026",
        "bls": "https://www.bls.gov/schedule/2026/11_sched.htm",
        "claims": "https://oui.doleta.gov/unemploy/archive.asp",
        "aaoi-calendar": "https://investors.ao-inc.com/news-releases/news-release-details/applied-optoelectronics-announces-date-third-quarter-2026",
    }
    parts.append("\n" + "\n".join(f"[{key}]: {url}" for key, url in urls.items()) + "\n")
    text = "".join(parts)
    OUTPUT.write_text(text)
    source_files = [
        "Citrini_substack/2026-11-03T20-57_2026-11-05T00-21.md",
        "Gaetano_substack/Gaetano_substack_2026-11-04T19-56_2026-11-05T07-48.md",
        "general_substack/substack_following_2026-11-04T17-59_2026-11-05T07-49.md",
        "general_substack/substack_following_2026-11-04T08-17_2026-11-04T19-58.md",
        "tech_investment_tweets/tech_investment_2026-11-04T12-48_2026-11-04T23-48.md",
        "tech_investment_tweets/tech_investment_2026-11-03T23-31_2026-11-04T12-53.md",
        "tech_investment_2_tweets/tech_investment_2_2026-11-04T00-08_2026-11-04T12-54.md",
        "macro_investment_tweets/macro_investment_2026-11-04T18-42_2026-11-05T07-48.md",
        "macro_investment_tweets/macro_investment_2026-11-04T06-40_2026-11-04T19-58.md",
        "lok_patreon/2026-11-03T15-18_2026-11-04T19-57.md",
        "lok_patreon/2026-11-04T14-57_2026-11-05T07-50.md",
        "feedly/feedly_read_later_article_summaries_2026-11-03T13-20_2026-11-04T11-56.md",
        "feedly/feedly_read_later_article_summaries_2026-11-04T11-56_2026-11-04T23-48.md",
        "SemiAnalysis_substack/2026-11-04T19-59_2026-11-05T07-50.md",
        "SemiAnalysis_substack/2026-11-04T07-53_2026-11-04T19-59.md",
        "SemiAnalysis_substack/2026-11-04T04-44.md",
        "SemiAnalysis_substack/2026-11-02T02-40.md",
        "upcoming_events/portfolio_events_2026-10-24_to_2026-12-24.md",
    ]
    digest = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
    inputs = dict(
        report=str(OUTPUT),
        price_session="2026-11-04",
        next_us_session="2026-11-05",
        research_window_hkt=["2026-11-04T08:30:00+08:00", "2026-11-05T08:30:00+08:00"],
        ranked_tickers=ORDER,
        reading_list_count=3,
        original_research_urls=urls,
        source_markdown=[dict(path=str(ROOT / p), sha256=digest(ROOT / p)) for p in source_files],
        charts={
            s: dict(
                path=str(FOLDER / f"charts/{s}_daily.png"),
                date="2026-11-04",
                sha256=digest(FOLDER / f"charts/{s}_daily.png"),
            )
            for s in ORDER
        },
        source_notebook_unchanged=True,
        chart_exceptions=[],
        excluded_price_candidate=json.loads((FOLDER / "price_data_exception.json").read_text()),
    )
    (FOLDER / "report_inputs.json").write_text(json.dumps(inputs, indent=2) + "\n")
    print(publish_recipe(work, OUTPUT, family="daily", edition="2026-11-05", title="daily-market-report"))
    print(f"{len(text.split())} words; 10 current charts; 3 priority readings; {len(urls)} research URLs")


if __name__ == "__main__":
    raise SystemExit(main())
