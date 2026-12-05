"""Read dated stock industries and ETF exposures for weekly-high chart titles."""

import re

from ..discovery.inputs import available_profiles
from ..discovery.settings import load_settings
from ..martin_luk_regional_metadata import _directories

UNAVAILABLE = "N/A"

# Apply only to an explicit term in the cached name or exchange benchmark.
# Specific exposures precede their broader counterparts.
ETF_NAME_EXPOSURES = tuple((label, re.compile(pattern, re.IGNORECASE)) for label, pattern in (
    ("US Treasury Floating Rate", r"\bTreasury Floating Rate\b"),
    ("US Dollar Futures", r"\b(?:US Dollar|U\.S\. Dollar|USD)\b.*\bFutures\b"),
    ("China Government Bonds", r"\b(?:China Treasury|CGB|Dongcai Fund)\b"),
    ("Korean Treasury Bonds", r"\bKTB\b"),
    ("Korean Monetary Stabilization Bonds", r"\bMSB\b"),
    ("Korean Overnight Funding Rate", r"\bKOFR\b"),
    ("Certificates of Deposit", r"\bCD Active\b"),
    ("Financial Institution Bonds", r"\b(?:Financial Bond|Specialized Bank Bond|Special Bank Bond)\b"),
    ("Corporate Bonds", r"\b(?:Corporate Bond|Credit Bond|Credit [A-Z]+ ETF|Short Term Note)\b"),
    ("Sovereign Bonds", r"\b(?:Treasury|Government Bond|Government Bonds)\b"),
    ("Short-Term Bonds", r"\bShort[- ]Term Bond\b"),
    ("Money Market", r"\b(?:Money Market|MMF)\b"),
    ("Box Spreads", r"\bMonth Box\b"),
    ("Collateralized Loan Obligations", r"\bCLO\b"),
    ("Cybersecurity", r"\b(?:Cyber[ -]?security|PANW)\b"),
    ("Biotechnology", r"\b(?:Biotechnology|Biotech)\b"),
    ("Pharmaceuticals", r"\bPharmaceuticals?\b"),
    ("Medical Devices", r"\bMedical Devices\b"),
    ("Biotechnology and Medical Technology", r"\bBio & Med Tech\b"),
    ("Life Sciences", r"\bLife Sciences\b"),
    ("Health Care Innovation", r"\b(?:Health Innovation|Future Health Care)\b"),
    ("Health Care Equity", r"\b(?:Health Care|Medical ETF)\b"),
    ("Financials Ex Banks", r"\bFINANCIALS \(EX BANKS\)"),
    ("Property and Casualty Insurance", r"\bProperty & Casualty Insurance\b"),
    ("Real Estate Investment Trusts", r"\bREITs?\b"),
    ("Water Infrastructure", r"\b(?:Water Resources|Water ETF)\b"),
    ("Aerospace and Defense", r"\bSecurity & Defense\b"),
    ("Leisure and Entertainment", r"\b(?:Leisure and Entertainment|Live and Sports)\b"),
    ("Low-Volatility Equity", r"\bLow Volatility\b"),
    ("Protected Equity", r"\b(?:Structured Alt Protection|Defined Protec(?:tion)?)\b"),
    ("Buffered Equity", r"\b(?:Buffer|Buffered)\b"),
    ("Dividend Equity", r"\b(?:High Dividend|Dividend Aristocrats|Shareholder Return)\b"),
    ("Equal-Weight Equity", r"\bEqual Weight\b"),
    ("Growth Equity", r"\b(?:Efficient Growth|India Growth)\b"),
    ("Small- and Mid-Cap Equity", r"\bSMID Cap\b"),
    ("Mid-Cap Equity", r"\b(?:Mid Cap|MidCap)\b"),
    ("Quality Growth Equity", r"\bQuality GARP\b"),
    ("United Arab Emirates Equity", r"\bMSCI UAE\b"),
    ("Consumer Staples Equity", r"\bConsumer Staples\b"),
    ("US Dollar", r"\b(?:US Dollar|U\.S\. Dollar|USD)\b"),
    ("Euro", r"\bUltraShort Euro\b"),
))

# Keep long source classifications readable in a single chart heading.
SHORT_INDUSTRIES = {
    "Biotechnology: Biological Products (No Diagnostic Substances)": "Biotechnology: Biological Products",
    "Medical/Dental Instruments": "Medical and Dental Instruments",
    "Computer and Peripheral Equipm": "Computer and Peripheral Equipment",
}


def clean_label(value):
    if not isinstance(value, str):
        return None
    label = " ".join(value.split()).replace("|", "/")
    if label.casefold() in {"", "n/a", "-", "unknown", "unclassified", "none"}:
        return None
    return label


def chart_industry(row, profiles, directories):
    if row.asset_type == "etf":
        exposure = clean_label(directories["benchmarks"].get(row.symbol))
        if exposure:
            return exposure, "Cached exchange fund benchmark"
        for profile in profiles:
            exposure = clean_label(profile["raw"].get("category"))
            if exposure:
                return exposure, profile["source"]
        name = " ".join(filter(None, (row.name, directories["names"].get(row.symbol))))
        for exposure, pattern in ETF_NAME_EXPOSURES:
            if pattern.search(name):
                return exposure, "Explicit exposure in cached fund name"
        return UNAVAILABLE, None

    for profile in profiles:
        industry = clean_label(profile["raw"].get("industry"))
        if industry:
            return SHORT_INDUSTRIES.get(industry, industry), profile["source"]
    native = directories["stocks"].get(row.symbol)
    if native:
        sector, detail, source = native
        if source.endswith("/ CSRC"):
            # The cached mainland directories give the broad CSRC industry
            # in Chinese. Use the existing English rendering of that label.
            return sector, source
        if detail := clean_label(detail):
            if source == "JPX TOPIX-17":
                source = "JPX 33-sector listing classification"
            return SHORT_INDUSTRIES.get(detail, detail), source
    if row.sector == "Acquisition Companies":
        return row.sector, "Acquisition company name in listing cache"
    return UNAVAILABLE, None


def add_chart_industries(frame, cutoff):
    settings = load_settings()
    stocks, names, benchmarks, _, receipts = _directories(cutoff)
    directories = {"stocks": stocks, "names": names, "benchmarks": benchmarks}
    classifications = [
        chart_industry(row, available_profiles(settings, row.symbol, cutoff), directories)
        for row in frame.itertuples(index=False)
    ]
    details = frame.copy()
    details[["industry_or_exposure", "industry_source"]] = classifications
    return details, receipts
