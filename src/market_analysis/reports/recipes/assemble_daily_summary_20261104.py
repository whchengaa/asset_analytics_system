"""Create the November 4 briefing from saved Markdown and validated chart data."""
from __future__ import annotations
from market_analysis.reports.context import history_url, money, pct, records


from market_analysis.reports.recipe_replay import publish_recipe, replay_job


@replay_job('daily-2026-11-04', 'output/runs/daily/2026-11-04')
def main(work):
    from market_analysis.paths import REPOSITORY_DIR
    import hashlib
    import json

    ROOT = REPOSITORY_DIR
    FOLDER = work
    OUTPUT = work / "daily_market_report_2026-11-04.md"
    prices = {r["symbol"]: r for r in records(FOLDER / "price_snapshot.csv")}
    bench = {r["symbol"]: r for r in records(FOLDER / "benchmark_snapshot.csv")}
    order = ["RVTY", "AMD", "AMZN", "FN", "LSCC", "DAL", "TSEM", "AEHR", "AAOI", "COHR"]
    assert set(prices) == set(order)
    assert all(r["date"] == "2026-11-03" for r in prices.values())
    audit = json.loads(
        (
            FOLDER / ("execution.json" if (FOLDER / "execution.json").exists() else "notebook_execution.json")
        ).read_text()
    )
    assert audit.get("source_unchanged", audit.get("source_notebook_unchanged", False))

    def bc(symbol, key="close"):
        return float(bench[symbol][key])

    def ticker_ma(symbol, window):
        return float(prices[symbol][f"ma{window}"])

    bars = {}
    for symbol in order:
        rows = records(FOLDER / f"{symbol}_daily_source.csv")
        last = rows[-1]
        assert last["Date"].startswith("2026-11-03")
        bars[symbol] = {
            "high": float(last["High"]),
            "low": float(last["Low"]),
            "volume_ratio": float(last["Volume"]) / (sum(float(r["Volume"]) for r in rows[-21:-1]) / 20),
        }
    qqq_distance = (bc("QQQ") / bc("QQQ", "ma200") - 1) * 100
    soxx_distance = (bc("SOXX") / bc("SOXX", "ma200") - 1) * 100
    yield_change = (bc("^TNX") - bc("^TNX", "previous_close")) * 100
    parts = [
        f"""# Daily market report - 4 November 2026

**Next U.S. session:** Wednesday, November 4, 09:30-16:00 EST / November 4, 22:30-November 5, 05:00 HKT.  
**Research window:** November 3, 08:30-November 4, 08:30 HKT; latest saved export 08:24 HKT. Charts use November 3 regular-session closes. AMD's earnings arrived after that close.

**My judgment:** Prepare RVTY and the AMD post-earnings setup first, with AMZN as the steadier cloud candidate. FN and AEHR have already jumped sharply. The technology rebound needs follow-through; choose entries after support forms.

## What moved the market and what matters next

| Market / proxy | Nov 3 close | Session change |
|---|---:|---:|
| [S&P 500]({history_url('^GSPC')}) | {bc('^GSPC'):,.2f} | {pct(bc('^GSPC','day_change_pct'))} |
| [Nasdaq-100]({history_url('^NDX')}) | {bc('^NDX'):,.2f} | {pct(bc('^NDX','day_change_pct'))} |
| [QQQ]({history_url('QQQ')}) | {money(bc('QQQ'))} | {pct(bc('QQQ','day_change_pct'))} |
| [SOXX]({history_url('SOXX')}) | {money(bc('SOXX'))} | {pct(bc('SOXX','day_change_pct'))} |
| [VIX]({history_url('^VIX')}) | {bc('^VIX'):.2f} | {pct(bc('^VIX','day_change_pct'))} |
| [U.S. 10-year yield]({history_url('^TNX')}) | {bc('^TNX'):.3f}% | {yield_change:+.1f} basis points |
| [XLK / technology]({history_url('XLK')}) | {money(bc('XLK'))} | {pct(bc('XLK','day_change_pct'))} |
| [XLP / consumer staples]({history_url('XLP')}) | {money(bc('XLP'))} | {pct(bc('XLP','day_change_pct'))} |

**Price facts:** QQQ is **{qqq_distance:.2f}% above its {money(bc('QQQ','ma200'))} 200-day SMA**. SOXX is still **{abs(soxx_distance):.2f}% below its {money(bc('SOXX','ma200'))} 200-day SMA**. Technology recovered while recent defensive winners weakened; VIX remains above 20.

**1. Earnings delivery is the strongest positive evidence.** AMD reported **$13.4B revenue (+45%)** and **$8.55B Data Center revenue (+97%)**, with a **$17B Q4 revenue midpoint**. FN gained **{pct(prices['FN']['day_change_pct'])}**, LSCC **{pct(prices['LSCC']['day_change_pct'])}** and AEHR **{pct(prices['AEHR']['day_change_pct'])}** after their earlier results. AMD's **$554M FCF versus $1.05B expected** keeps cash conversion central. [AMD earnings card][amd] | [Gaetano][gaetano-earn]

**2. Capacity and financing remain competing forces.** Semi Doped's S-1 summary reports Anthropic Q3 revenue near **$17B**, operating loss **$567M**, and **$5B short-term compute expense**. Commitments total **$895.4B across multiple years**; a separate post puts **$69.8B due within 12 months**. SemiAnalysis's SpaceX preview discusses a **13GW target**, with **3.6GW under construction**. Targets, commitments and operating capacity are different measures. [S-1 summary][semi-daily] | [Commitment horizons][ant-commit] | [SpaceX preview][semi-spacex]

**3. Policy and geopolitics can override a one-day rebound.** Citrini's election preview says its sampled views see Iran as the larger market variable; this is a subjective survey, not a poll. Saved material contains prediction-market prices, but no confirmed congressional outcome. Do not treat a preferred election scenario as a result. [Citrini preview][cit-election]

| Next-session scenario - my judgment | Likelihood | Confirmation to watch |
|---|---|---|
| Selective recovery with volatile rotations | Most likely; medium conviction | QQQ holds {money(bc('QQQ','ma200'))}; earnings winners keep support. |
| Broader, more durable technology rebound | Plausible; lower conviction | SOXX reclaims {money(bc('SOXX','ma200'))} and holds; AMD's post-earnings move survives the open. |
| Relief rally fades | Plausible; medium conviction | QQQ loses its 200-day average; strong earnings fail to attract follow-through. |

## Three sector priorities

| Sector / industry | Numbers to anchor the view | Coming-session focus |
|---|---|---|
| **1. IT - semiconductors and optics** | SOXX **{pct(bc('SOXX','day_change_pct'))}**. AMD Data Center **+97%**; FN data-center sales **+78%**. | Select actual shipment/revenue growth. Several charts remain below long-term averages despite the bounce. |
| **2. Healthcare - life-science tools** | XLV **{pct(bc('XLV','day_change_pct'))}**, while RVTY gained **{pct(prices['RVTY']['day_change_pct'])}**. Citrini reports Life Sciences organic growth **-3% to +9%**. | RVTY is a company-specific recovery; require support after its earnings jump. |
| **3. Industrials - airlines** | XLI **{pct(bc('XLI','day_change_pct'))}**; XLE **{pct(bc('XLE','day_change_pct'))}**. DAL remains above its 20- and 200-day SMAs. | Watch whether cheaper-energy expectations support travel margins. A lasting fuel-cost benefit remains conditional on diplomacy. |

**Coming catalysts:** AMD's after-close results are now available. The saved calendar lists **COHR, QCOM, ARM and GFS on Wednesday**, and **AAOI on Thursday**. ADP and services data are also Wednesday watch items in the saved INB calendar; stronger data could sustain yield pressure. These are published schedules, not live confirmations. [Saved earnings calendar][calendar] | [INB calendar][inb-calendar]

### Proposed actions for November 4

1. **RVTY / AMD:** For RVTY, require its post-earnings support to hold. For AMD, let the first 30 minutes form an opening range; consider a break/retest of that range's high while holding VWAP.
2. **AMZN / FN / LSCC:** Use the confirmation levels below. Gaetano trimmed **50% of his FN shares** into strength; the strong quarter and his profit-taking both belong in the decision. [Gaetano's trim][fn-trim]
3. **Avoid chasing AEHR's 26.5% jump.** Choose the best confirmed setup among related optics/test names rather than treating them as independent exposures.
4. **COHR / AAOI:** Treat upcoming earnings as a separate position decision. Reassess after results if there is no controlled entry before them. Keep DAL as a non-AI alternative; adjust to any confirmed policy or Iran developments.

## Top 10 stocks for the coming trading day

Ranked for preparation. **Setup confidence is my assessment of the evidence, not calibrated odds of a gain.** The price facts are calculated from completed November 3 bars; entry/failure rules are my conditional plans.
"""
    ]
    profiles = {
        "RVTY": {
            "name": "Revvity",
            "confidence": "Medium",
            "facts": "Citrini reports pro-forma revenue **$710M (+7%) vs $695M consensus**. Life Sciences organic growth improved from **-3% in Q2 to +9% in Q3**. FY guidance moved to the top of its prior range; **November 13 investor day** is the next stated checkpoint. AI demand was not formally quantified. [Citrini][cit-rvty]",
            "judgment": "The strongest new fundamental idea from Citrini. The shares closed well below the day's $171.74 high, so the earnings response still needs to hold its lower support.",
            "setup": "Require Tuesday's $162.58 low to hold, then a reclaim/retest of the new session's opening-range high. A sustained loss of $162.58 invalidates this immediate continuation setup.",
        },
        "AMD": {
            "name": "Advanced Micro Devices",
            "confidence": "Medium after price confirmation",
            "facts": "The saved earnings card reports revenue **$13.4B**, adjusted EPS **$2.09**, Data Center revenue **$8.55B (+97%)**, and Q4 revenue guidance **$17B +/-3% vs $16.23B consensus**. FCF was **$554M vs $1.05B expected**. An author attributes weak cash conversion partly to inventory preparation; that explanation is an inference. [Earnings card][amd] | [Cash-flow analysis][amd-cash]",
            "judgment": "The most consequential new earnings test for the AI trade. Faster Data Center growth supports the supplier thesis; the next quarter must convert the ramp and working capital into cash.",
            "setup": "The chart predates earnings. Use a fresh 30-minute opening range and VWAP; enter only after a successful break/retest. Loss of the new range's low cancels the setup. Tuesday's close is not a post-earnings quote.",
        },
        "AMZN": {
            "name": "Amazon",
            "confidence": "Medium",
            "facts": "Nomura's analysis, saved in Feedly, reports AWS revenue **$46B (+39%)** and operating margin **38.7% vs 34.6%** a year earlier. Gaetano reports trailing-year FCF **-$42.4B**. Nomura's view that buildout cash flow follows a J-curve is an investment thesis. [Nomura via Feedly][nomura] | [Gaetano background][gaetano-week]",
            "judgment": "The steadier cloud candidate: it has held above the 200-day average through the selloff and is approaching its 20-day average. AWS margin improvement helps, while cash funding remains the constraint.",
            "setup": "Require a reclaim and hold of the $253.82 20-day SMA. Losing Tuesday's $245.89 low invalidates the immediate recovery setup; the $243.50 200-day area is a broader trend checkpoint.",
        },
        "FN": {
            "name": "Fabrinet",
            "confidence": "Medium on a controlled retest",
            "facts": "Gaetano reports revenue **$1.474B**, adjusted EPS **$4.34**, and data-center sales **$777M (+78%)**. December midpoint guidance is **$1.625B revenue / $4.85 EPS**. Quarterly capex was **$159M vs $21M operating cash flow**, including a **$77M property purchase**. He subsequently trimmed **50% of his shares**. [Earnings review][gaetano-earn] | [Position update][fn-trim]",
            "judgment": "The quarter and guide support the growth thesis, but the stock has already repriced sharply. The author's trim reinforces waiting for a controlled retest instead of chasing the headline.",
            "setup": "Prefer a pullback that holds the new opening range, followed by a break/retest of that range's high. The $371.63 Tuesday high is an overhead test. A failed range invalidates the intraday setup.",
        },
        "LSCC": {
            "name": "Lattice Semiconductor",
            "confidence": "Medium",
            "facts": "Revenue was **$291M**, including **$39M from AMI**; the existing FPGA business generated **$252M (+about 90%)**. December midpoint guidance is **$335M revenue / $0.84 EPS**. Quarterly FCF was **$77.6M**. Management's **60%+ 2027 revenue-growth outlook** includes a full year of AMI. [Gaetano][gaetano-earn]",
            "judgment": "A strong revenue/FCF combination, with growth in the existing business as well as acquisition contribution. The heavy-volume bounce is useful evidence, but it has not yet recovered the 200-day average.",
            "setup": "Require a reclaim and hold of the $108.58 20-day SMA; $111.20 is Tuesday's high. Failure below $101.78 cancels that short-term recovery setup.",
        },
        "DAL": {
            "name": "Delta Air Lines",
            "confidence": "Medium-low",
            "facts": "INB reported a **4.08% Monday gain** and a volume-backed breakout as oil fell. Feedly's energy article attributes the oil decline to diplomatic signals, while preserving officials' statements that no breakthrough had been reached. Any airline-margin benefit is conditional. [INB, Nov 3][inb3] | [Energy report][energy]",
            "judgment": "A useful alternative to the AI names, with price still above its main moving averages. Tuesday's pause is constructive only if the prior breakout holds and fuel headlines remain supportive.",
            "setup": "Require a break/retest of Tuesday's $84.71 high while holding above $82.87. A sustained loss of $82.87 invalidates this immediate continuation setup.",
        },
        "TSEM": {
            "name": "Tower Semiconductor",
            "confidence": "Medium-low",
            "facts": "Gaetano reports Q3 revenue **$526M (+33%)**, silicon-photonics sales **about $240M**, and adjusted EPS **$1.15**. Q4 revenue guidance is **$600M**. The **$3.6B revenue / $1.2B net-income 2028 model** assumes **85% utilization** after expansion; it is a scenario. [Gaetano][gaetano-earn]",
            "judgment": "The silicon-photonics delivery numbers are stronger than the chart. Revenue growth and booked capacity justify preparation, but its large distance below the moving averages makes this a recovery trade.",
            "setup": "Require Tuesday's $164.00 high to be reclaimed and held. A loss of $153.56 defeats that recovery setup; the $195.10 20-day average remains a more distant repair checkpoint.",
        },
        "AEHR": {
            "name": "Aehr Test Systems",
            "confidence": "Medium-low after consolidation",
            "facts": "Revenue tripled to **$33M**; bookings were **$46.7M**. FY revenue guidance moved to **$150M, the top of the prior $130-150M range**. Gaetano reports **12+ Sonoma systems/month** shipping to a lead hyperscaler and a second processor qualified for a planned **2027 ramp**. [Gaetano][gaetano-earn]",
            "judgment": "The production-order evidence has improved, but a 26.5% session leaves little room for an undisciplined entry. Wait for consolidation and proof the surge can retain buyers.",
            "setup": "Prefer a new opening-range base and a hold above the $66.81 20-day SMA. Failure of that new base cancels the setup. Tuesday's $54.01 low is too distant to substitute for a fresh intraday failure level.",
        },
        "AAOI": {
            "name": "Applied Optoelectronics",
            "confidence": "Low before earnings",
            "facts": "A saved Rosenblatt summary describes **900,000 four-inch InP wafers over 2027-2031**, or **180,000/year**, and a **$194.4M 2027 supply contract**. Export licenses remain a condition. Gaetano calls the supply support meaningful but wants revenue and margins to inflect. Rosenblatt's **$5.8B implied annual transceiver output** is an analyst scenario. [Contract analysis][aaoi-supply] | [Gaetano][aaoi-gaetano]",
            "judgment": "The supply agreement gives the ramp a more concrete procurement basis. The weak chart and licensing/execution conditions still argue for waiting for delivery evidence and the approaching earnings update.",
            "setup": "Require Tuesday's $66.58 high to be reclaimed and held; a break below $62.30 invalidates that reversal setup. The saved calendar lists Thursday results; an earnings hold is a separate decision.",
        },
        "COHR": {
            "name": "Coherent",
            "confidence": "Low before results",
            "facts": "Gaetano cites management's path toward a **$3B-plus quarter by June 2027**. His new merger review says COHR may gain value as an independent supplier but could face a stronger MRVL/LITE competitor. Neither customer-order transfers nor that revenue milestone are realized results. [Gaetano background][gaetano-week] | [New review][gaetano-earn]",
            "judgment": "An important Wednesday earnings checkpoint for the optical basket. I prefer fresh guidance and evidence on margins before upgrading it from a watch candidate to an actionable long.",
            "setup": "The saved calendar lists Wednesday results. Before them, $213.87 is Tuesday's high and $201.26 its low; prefer a post-results opening-range setup after the new guide is known.",
        },
    }
    for rank, symbol in enumerate(order, 1):
        p, row, bar = profiles[symbol], prices[symbol], bars[symbol]
        image = FOLDER / f"charts/{symbol}_daily.png"
        assert image.is_file()
        parts.append(f"\n### {rank}. {symbol} - {p['name']}\n\n![{symbol} daily notebook chart]({image})\n")
        parts.append(
            f"\n**Price facts - Nov 3:** {money(row['close'])} ({pct(row['day_change_pct'])}); 20-day SMA **{money(row['ma20'])}**; 200-day SMA **{money(row['ma200'])}**. Volume **{bar['volume_ratio']:.2f}x** the preceding 20-session mean. [Price history]({history_url(symbol)})\n"
        )
        parts.append(f"\n**Fundamentals - source-reported results / forecasts:** {p['facts']}\n")
        parts.append(f"\n**My judgment - setup confidence: {p['confidence']}.** {p['judgment']}\n")
        parts.append(f"\n**Entry / failure - my conditional plan:** {p['setup']}\n")
    parts.append(
        """
## Three priority readings

1. **[Citrini - Update on Revvity][cit-rvty].** Read for the **-3% to +9% Life Sciences organic-growth turn**, the broader spending recovery and the November 13 checkpoint. AI demand remains unquantified.
2. **[Gaetano - Strong Earnings To Start The Week][gaetano-earn].** The most useful cross-company review of FN, TSEM, LSCC, AEHR and the MRVL/LITE deal. Pair its growth figures with the author's separate FN trim.
3. **[Invest No Bullshit - Brief Happiness, November 3][inb3].** Read for the range-bound technical view, breadth, cash-funding concerns and the effect of oil on sector rotation. Its daily charts describe **November 2**.

### Methodology, coverage and limits

**Sources and timing:** Research uses saved Markdown from the nine requested folders; no live article/post refresh was used. The latest captures end at Nov 4, 08:24 HKT for macro tweets, 08:21:55 for general Substack, 08:08 for tech list 2, 07:52 for tech list 1, 08:03:59 for Citrini, 04:14 for Gaetano, and 07:53 for Patreon. Feedly ends Nov 3, 21:20 HKT. Older company results are dated as background. Newer SemiAnalysis previews were captured in general_substack although the dedicated profile refresh did not surface them.

**Attribution:** Figures are author/source reports, not independent audits. Citrini's election root post and the SemiAnalysis SpaceX article are accessible previews; missing gated passages were not inferred. Citrini's RVTY record preserves the accessible chat-list text. Gaetano's earnings review and the visible FN trim are separate records. Management guidance, analyst capacity/revenue models and my interpretation are labeled; no reported election odds are treated as an outcome.

**Numeric differences:** AMD revenue is rounded to $13.4B in the earnings card; another saved chart gives $13.377B. FN is $1.474B in Gaetano's detailed review versus roughly $1.475B in an earlier tweet. Anthropic commitments span different maturities and are not one year's capex or cash debt.

**Prices and execution:** All ten charts use unaltered completed November 3 OHLCV from Yahoo through the existing notebook; AMD's chart predates its after-close earnings. Moving averages use provider closing prices; volume ratios compare the latest session with the preceding 20. SMA means simple moving average; INB's 20-day EMA is a different measure. The 10-year series is already in percent. All stock prices and levels are USD. The report CSV is separate from the personal watchlist; the saved notebook was not edited. Standard chart mode has no entry/failure lines.

**Interpretation:** Scenario likelihoods and setup confidence are qualitative judgments, not calibrated probabilities. Opening ranges and VWAP become available during the next session; a gap can bypass a failure level. This is a preparation list with conditional entries. Published calendars may change, and results absent from the saved material are not assumed.
"""
    )
    urls = {
        "amd": "https://x.com/wallstengine/status/2117727672058978440",
        "amd-cash": "https://x.com/Leoskie_L/status/2117748572146094388",
        "gaetano-earn": "https://gaetanoresearch.substack.com/p/strong-earnings-to-start-the-week",
        "fn-trim": "https://substack.com/chat/group/38a110a9-3f98-49f4-9dfc-f436b47a7618/post/cad3615f-9b0b-4373-855b-fc8b811f14ed",
        "cit-rvty": "https://substack.com/chat/group/a1354d9a-cddf-488d-933f-9d1f72b91927/post/8af18069-d612-45fd-bd84-52ef99a09bb5",
        "cit-election": "https://substack.com/chat/group/a1354d9a-cddf-488d-933f-9d1f72b91927/post/e3febe6e-6a35-46c0-8500-eb07f2d67813",
        "semi-daily": "https://daily.semidoped.com/p/daily-update-november-3rd-2026",
        "ant-commit": "https://x.com/GlobalMktObserv/status/2117681270171803749",
        "semi-spacex": "https://newsletter.semianalysis.com/p/elon-is-doing-it-again-spacex-will",
        "calendar": "https://pequityresearch.substack.com/p/speedrun-upcoming-events-this-week-c0f",
        "inb-calendar": "https://www.patreon.com/investnobullshit/posts/mei-gu-ri-bao-2-174155673",
        "inb3": "https://www.patreon.com/investnobullshit/posts/mei-gu-ri-bao-de-174240550",
        "nomura": "https://wallstreetcn.com/articles/3785036",
        "gaetano-week": "https://gaetanoresearch.substack.com/p/optical-earnings-ai-spending-and",
        "energy": "https://wallstreetcn.com/articles/3785033",
        "aaoi-supply": "https://x.com/sean_________/status/2117730139887055070",
        "aaoi-gaetano": "https://x.com/Gaetano2026/status/2117725178881044825",
    }
    parts.append("\n" + "\n".join(f"[{key}]: {url}" for key, url in urls.items()) + "\n")
    text = "".join(parts)
    OUTPUT.write_text(text)
    source_files = [
        "Citrini_substack/2026-10-30T17-52_2026-11-04T00-03.md",
        "Gaetano_substack/Gaetano_substack_2026-11-03T04-15_2026-11-04T04-14.md",
        "general_substack/substack_following_2026-11-03T15-48_2026-11-04T08-21.md",
        "tech_investment_tweets/tech_investment_2026-11-03T13-16_2026-11-03T23-52.md",
        "tech_investment_2_tweets/tech_investment_2_2026-11-03T13-29_2026-11-04T00-08.md",
        "macro_investment_tweets/macro_investment_2026-11-03T21-25_2026-11-04T08-24.md",
        "lok_patreon/2026-11-02T22-17_2026-11-03T21-18.md",
        "lok_patreon/2026-11-03T15-18_2026-11-04T07-53.md",
        "feedly/feedly_read_later_article_summaries_2026-10-28T17-43_2026-11-03T13-20.md",
        "SemiAnalysis_substack/2026-11-03T21-33_2026-11-04T07-53.md",
    ]
    inputs = dict(
        report=str(OUTPUT),
        price_session="2026-11-03",
        next_us_session="2026-11-04",
        research_window_hkt=["2026-11-03T08:30:00+08:00", "2026-11-04T08:30:00+08:00"],
        ranked_tickers=order,
        reading_list_count=3,
        original_research_urls=urls,
        source_markdown=[
            dict(path=str(ROOT / p), sha256=hashlib.sha256((ROOT / p).read_bytes()).hexdigest())
            for p in source_files
        ],
        charts={
            s: dict(
                path=str(FOLDER / f"charts/{s}_daily.png"),
                date="2026-11-03",
                sha256=hashlib.sha256((FOLDER / f"charts/{s}_daily.png").read_bytes()).hexdigest(),
            )
            for s in order
        },
        source_notebook_unchanged=True,
        chart_exceptions=[],
    )
    (FOLDER / "report_inputs.json").write_text(json.dumps(inputs, indent=2) + "\n")
    print(publish_recipe(work, OUTPUT, family="daily", edition="2026-11-04", title="daily-market-report"))
    print(
        f"{len(text.split())} words; 10 current charts; 3 priority readings; {len(urls)} original research URLs"
    )


if __name__ == "__main__":
    raise SystemExit(main())
