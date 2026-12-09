"""Small display helpers for accounts UI."""

from __future__ import annotations

from datetime import date


def format_day_ordinal(value: date | None) -> str:
    """Format a date like ``4th Dec 26``."""
    if value is None:
        return ""
    day = value.day
    if 11 <= (day % 100) <= 13:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    return f"{day}{suffix} {value.strftime('%b')} {value.strftime('%y')}"
