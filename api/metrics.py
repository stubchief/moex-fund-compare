"""
Pure helpers for window-level return maths. No database access, easy to test.

Inflation over a window:
  * the CBR series is YEAR-over-year inflation, so for a window of exactly
    12 consecutive months the cumulative inflation IS the YoY value of the last
    month of the window (exact);
  * for any other window the monthly rates (smoothed from YoY) are compounded,
    which is an approximation.
"""

from datetime import date
from typing import Optional


def months_between(first: date, last: date) -> int:
    """Number of calendar months from `first` to `last`, inclusive."""
    return (last.year - first.year) * 12 + (last.month - first.month) + 1


def cumulative_inflation(
    months_count: int,
    first_month: date,
    last_month: date,
    yoy_end: Optional[float],
    smoothed: Optional[float],
) -> Optional[float]:
    """Cumulative inflation over a window; exact for a contiguous 12-month window."""
    if (
        months_count == 12
        and months_between(first_month, last_month) == 12
        and yoy_end is not None
    ):
        return float(yoy_end)
    return None if smoothed is None else float(smoothed)


def is_exact_window(months_count: int, first_month: date, last_month: date) -> bool:
    return months_count == 12 and months_between(first_month, last_month) == 12


def real_return(nominal: Optional[float], inflation: Optional[float]) -> Optional[float]:
    """Fisher equation: (1 + nominal) / (1 + inflation) - 1."""
    if nominal is None or inflation is None:
        return None
    return (1 + nominal) / (1 + inflation) - 1
