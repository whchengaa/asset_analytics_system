"""Numeric screening-table presentation."""
from __future__ import annotations

import pandas as pd


def style_summary(summary):
    """Keep percentages numeric for sorting; apply presentation only at display time."""
    distance_cols = [col for col in summary if col.startswith("vs ")]
    price_cols = [col for col in summary if col == "Latest price" or col.endswith(("W high", "W low"))]
    formats = {col: "{:+.2f}%" for col in distance_cols}
    formats.update({col: "{:,.2f}" for col in price_cols})

    def colour(value):
        if pd.isna(value):
            return "color: #64748b"
        return "color: #087f5b" if value > 0 else ("color: #b42338" if value < 0 else "color: #475569")

    return (
        summary.style.format(formats, na_rep="N/A", escape="html")
        .map(colour, subset=distance_cols)
        .set_properties(**{"white-space": "nowrap", "font-size": "12px"})
        .set_table_styles(
            [{"selector": "th", "props": [("background-color", "#eaf0f6"), ("text-align", "left")]}]
        )
    )
