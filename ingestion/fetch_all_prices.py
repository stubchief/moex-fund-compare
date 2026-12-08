"""
ingestion/fetch_all_prices.py

Loads daily prices for every fund in the latest registry snapshot.

Per fund it loads whatever is missing:
  * a fund with no data: everything from the fallback start date;
  * forward: from the day after the latest loaded date up to yesterday;
  * backward: from the fallback start date up to the day before the earliest loaded date.
    The backward range is clipped to the dates MOEX has history for, so it costs no history
    requests once a fund is complete, and it repairs funds whose early history is missing.

The script exits with a non-zero code when more than MAX_FAILURE_RATIO of the
funds failed (default 10%), so the Airflow task goes red instead of silently
publishing partial data. Individual failures are always logged.

Environment variables:
    DATABASE_URL
    MAX_FAILURE_RATIO   share of funds allowed to fail (default 0.1)
"""

import logging
import os
import sys
from datetime import date, timedelta
from typing import List, Optional, Tuple

import db
from moex import fetch_fund_price_ranges

logger = logging.getLogger(__name__)


def plan_ranges(
    first_loaded: Optional[date],
    last_loaded: Optional[date],
    yesterday: date,
    fallback_start: str,
) -> List[Tuple[str, str]]:
    """
    Date ranges (from, till) to request for one fund. The newest day MOEX can have is
    yesterday. Ranges may be empty or reach before the fund was listed: the caller clips
    them to the history each board really has.
    """
    if first_loaded is None or last_loaded is None:
        return [(fallback_start, str(yesterday))]

    ranges: List[Tuple[str, str]] = []
    if str(first_loaded) > fallback_start:
        ranges.append((fallback_start, str(first_loaded - timedelta(days=1))))
    forward_start = last_loaded + timedelta(days=1)
    if forward_start <= yesterday:
        ranges.append((str(forward_start), str(yesterday)))
    return ranges


def too_many_failures(failed: int, total: int, max_ratio: float) -> bool:
    return total > 0 and failed / total > max_ratio


def load_registry() -> List[str]:
    """Tickers of the funds in the latest registry snapshot."""
    with db.connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT DISTINCT secid
            FROM raw.fund_info
            WHERE secid IS NOT NULL
              AND ingested_at = (SELECT MAX(ingested_at) FROM raw.fund_info)
            ORDER BY secid
            """
        )
        return [row[0].strip().upper() for row in cur.fetchall()]


def fetch_prices_for_all_registered_funds(fallback_start_date: str = "2018-01-01") -> int:
    """Returns the number of failed funds. Raises SystemExit on fatal problems."""
    if not os.environ.get("DATABASE_URL"):
        logger.error("DATABASE_URL environment variable is missing.")
        sys.exit(1)

    db.ensure_schema()
    funds = load_registry()
    if not funds:
        logger.error("No funds in raw.fund_info - run `moex.py fund-list` first.")
        sys.exit(1)

    max_ratio = float(os.environ.get("MAX_FAILURE_RATIO", "0.1"))
    yesterday = date.today() - timedelta(days=1)
    total = len(funds)
    failed: List[str] = []

    logger.info("Found %d funds in registry. Starting sync...", total)
    for index, ticker in enumerate(funds, start=1):
        try:
            first, last = db.trade_date_range("raw.fund_prices", ticker)
            ranges = plan_ranges(first, last, yesterday, fallback_start_date)
            if not ranges:
                logger.info("[%d/%d] %s is up to date.", index, total, ticker)
                continue
            rows = fetch_fund_price_ranges(ticker, ranges)
            logger.info("[%d/%d] %s: %d new rows", index, total, ticker, rows)
        except Exception as e:  # noqa: BLE001 - one broken fund must not stop the others
            logger.error("[%d/%d] %s failed: %s", index, total, ticker, e)
            failed.append(ticker)

    logger.info("Sync finished: %d/%d funds ok.", total - len(failed), total)
    if failed:
        logger.error("Failed funds: %s", ", ".join(failed))
    if too_many_failures(len(failed), total, max_ratio):
        logger.error("Failure ratio above %.0f%% - failing the task.", max_ratio * 100)
        sys.exit(1)
    return len(failed)


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    fetch_prices_for_all_registered_funds(fallback_start_date="2018-01-01")
