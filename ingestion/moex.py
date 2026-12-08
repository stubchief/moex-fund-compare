"""
ingestion/moex.py

Fetches data from MOEX ISS API and writes it to the raw schema in PostgreSQL.

Public functions:
    fetch_fund_list()                            - fund reference snapshot (MOEX_FUND_BOARDS)
    fetch_fund_price_ranges(secid, ranges)       - daily OHLCV prices for one fund, any date ranges
    fetch_fund_prices(secid, from_date, ...)     - same for a single range
    fetch_index_prices(secid, from_date, ...)    - daily values of an index (IMOEX, MCFTR)

Each function returns the number of rows written.
No transformations are applied here - that is dbt's responsibility.

Environment variables:
    DATABASE_URL       postgres://user:pass@host:port/db
    MOEX_FUND_BOARDS   boards funds trade on, in priority order (default: TQBR,TQTF,TQIF).
                       Funds traded on TQTF/TQIF until mid-2026 and trade on TQBR since then,
                       so the full price history of a fund is spread over several boards.
"""

import logging
import os
import time
from datetime import date, timedelta
from typing import Dict, List, Optional, Sequence, Tuple

import requests

import db

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

BASE_URL = "https://iss.moex.com/iss"
SHARES = "engines/stock/markets/shares"
PAGE_SIZE = 100       # ISS history page size (used only when the cursor block is missing)
REQUEST_DELAY = 0.2   # seconds between paginated requests - be polite to the API
MAX_RETRIES = 3
RETRY_DELAY = 5       # seconds; multiplied by the attempt number (linear backoff)
DEFAULT_START_DATE = "2018-01-01"

FUND_BOARDS = tuple(
    b.strip().upper()
    for b in os.environ.get("MOEX_FUND_BOARDS", "TQBR,TQTF,TQIF").split(",")
    if b.strip()
)
# Total return index is loaded next to the price index: funds reinvest income,
# so they must be compared with a total return benchmark.
INDEX_TICKERS = ("IMOEX", "MCFTR")
# ISS publishes the price index and the total return indices on different boards.
INDEX_BOARDS = {"IMOEX": "SNDX", "MCFTR": "RTSI"}
DEFAULT_INDEX_BOARD = "SNDX"

# Boards that hold only funds. Any other board in FUND_BOARDS (TQBR) also lists shares,
# so its securities are narrowed down to funds by name.
FUND_ONLY_BOARDS = frozenset({"TQTF", "TQIF"})
FUND_NAME_KEYWORDS = ("etf", "бпиф", "ипиф", "зпиф", "фонд", "пай")

HISTORY_COLUMNS = "SECID,BOARDID,TRADEDATE,OPEN,HIGH,LOW,CLOSE,VOLUME,VALUE,NUMTRADES"
RUB_CURRENCIES = (None, "RUB", "SUR")

FUND_INFO_COLUMNS = ("secid", "boardid", "secname", "shortname", "isin", "listlevel")
FUND_PRICE_COLUMNS = (
    "secid", "boardid", "tradedate", "open", "high", "low",
    "close", "volume", "value", "numtrades",
)
INDEX_PRICE_COLUMNS = ("secid", "tradedate", "open", "high", "low", "close", "volume", "value")

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    )
}


# ---------------------------------------------------------------------------
# HTTP client & helpers
# ---------------------------------------------------------------------------

class _RetryableError(Exception):
    """HTTP 429 / 5xx: worth retrying."""


def _get(url: str, params: dict):
    """
    GET request to ISS with retries. Returns parsed JSON.

    Forces iss.json=extended (response is a [meta, data...] list)
    and iss.meta=off (no column metadata). Network errors, HTTP 429/5xx and
    broken JSON are retried with linear backoff; other 4xx fail immediately.
    """
    params = {**params, "iss.json": "extended", "iss.meta": "off"}

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            response = requests.get(url, params=params, headers=_HEADERS, timeout=30)
            if response.status_code == 429 or response.status_code >= 500:
                raise _RetryableError(f"HTTP {response.status_code}")
            response.raise_for_status()
            return response.json()
        except (requests.ConnectionError, requests.Timeout, _RetryableError, ValueError) as e:
            logger.warning("Attempt %d/%d failed for %s: %s", attempt, MAX_RETRIES, url, e)
            if attempt == MAX_RETRIES:
                raise
            time.sleep(RETRY_DELAY * attempt)
    raise RuntimeError("unreachable")  # pragma: no cover


def _get_block(data, block_name: str) -> List[dict]:
    """Extracts one data block from the ISS 'extended' JSON array."""
    if isinstance(data, list):
        for block in data:
            if isinstance(block, dict) and block_name in block:
                return block[block_name]
    elif isinstance(data, dict) and block_name in data:
        return data[block_name]
    return []


def _lower_keys(rows: List[dict]) -> List[dict]:
    return [{k.lower(): v for k, v in r.items()} for r in rows]


def _to_str(value) -> Optional[str]:
    """Converts any value to string. None stays None."""
    return None if value is None else str(value)


def _yesterday() -> str:
    return str(date.today() - timedelta(days=1))


def _paginate_history(url: str, params: dict) -> List[dict]:
    """
    Reads every page of an ISS history response.

    Uses the 'history.cursor' block (INDEX / PAGESIZE / TOTAL) when present,
    otherwise falls back to "a short page is the last page". A page that adds
    no new rows stops the loop, so an endpoint that ignores `start` can never
    cause an infinite loop.
    """
    all_rows: List[dict] = []
    seen = set()
    start = 0

    while True:
        data = _get(url, {**params, "start": start})
        rows = _lower_keys(_get_block(data, "history"))
        if not rows:
            break

        fresh = 0
        for row in rows:
            key = (row.get("secid"), row.get("boardid"), row.get("tradedate"))
            if key not in seen:
                seen.add(key)
                all_rows.append(row)
                fresh += 1
        if fresh == 0:
            break

        cursor = _lower_keys(_get_block(data, "history.cursor"))
        if cursor and cursor[0].get("pagesize") and cursor[0].get("total") is not None:
            next_start = int(cursor[0]["index"]) + int(cursor[0]["pagesize"])
            if next_start >= int(cursor[0]["total"]):
                break
            start = next_start
        else:
            if len(rows) < PAGE_SIZE:
                break
            start += len(rows)

        time.sleep(REQUEST_DELAY)

    return all_rows


# ---------------------------------------------------------------------------
# fetch_fund_list
# ---------------------------------------------------------------------------

def _securities_on_board(board: str) -> List[dict]:
    url = f"{BASE_URL}/{SHARES}/boards/{board}/securities.json"
    params = {
        "iss.only": "securities",
        "securities.columns": "SECID,BOARDID,SECNAME,SHORTNAME,ISIN,LISTLEVEL",
    }
    return _lower_keys(_get_block(_get(url, params), "securities"))


def _looks_like_fund(row: dict) -> bool:
    names = f"{row.get('secname') or ''} {row.get('shortname') or ''}".lower()
    return any(k in names for k in FUND_NAME_KEYWORDS)


def _pick_one_board_per_fund(rows: List[dict]) -> List[dict]:
    """One row per SECID. Boards earlier in FUND_BOARDS win."""
    priority = {b: i for i, b in enumerate(FUND_BOARDS)}
    best: Dict[str, dict] = {}
    for row in rows:
        secid = row.get("secid")
        if not secid:
            continue
        rank = priority.get(str(row.get("boardid") or "").upper(), len(priority))
        current = best.get(secid)
        if current is None or rank < current["_rank"]:
            best[secid] = {**row, "_rank": rank}
    return list(best.values())


def fetch_fund_list() -> int:
    """
    Appends a snapshot of the fund reference list (one row per fund). Older snapshots are
    kept: dbt staging takes the latest row per ticker, and the latest snapshot defines which
    funds are still listed.
    """
    rows: List[dict] = []
    for board in FUND_BOARDS:
        board_rows = _securities_on_board(board)
        if board not in FUND_ONLY_BOARDS:
            board_rows = [r for r in board_rows if _looks_like_fund(r)]
        logger.info("fund_list: board %s -> %d funds", board, len(board_rows))
        rows.extend(board_rows)

    funds = _pick_one_board_per_fund(rows)
    if not funds:
        logger.warning("fund_list: no funds found on boards %s", ", ".join(FUND_BOARDS))
        return 0

    records = [
        (
            f["secid"],
            f.get("boardid"),
            f.get("secname"),
            f.get("shortname"),
            f.get("isin"),
            _to_str(f.get("listlevel")),
        )
        for f in funds
    ]
    written = db.insert_rows("raw.fund_info", FUND_INFO_COLUMNS, records)
    logger.info("fund_list: wrote %d rows", written)
    return written


# ---------------------------------------------------------------------------
# fetch_fund_prices
# ---------------------------------------------------------------------------

def _price_boards(secid: str) -> List[dict]:
    """
    Boards of a security that carry its rouble price history, in FUND_BOARDS priority order,
    each with the dates ISS has history for (history_from / history_till). A fund that moved
    from TQTF to TQBR has one entry per board with consecutive date ranges.
    """
    url = f"{BASE_URL}/securities/{secid}.json"
    params = {
        "iss.only": "boards",
        "boards.columns": "boardid,is_primary,currencyid,history_from,history_till",
    }
    rows = _lower_keys(_get_block(_get(url, params), "boards"))
    priority = {b: i for i, b in enumerate(FUND_BOARDS)}
    boards = [
        r for r in rows
        if str(r.get("boardid") or "").upper() in priority
        and r.get("history_from")
        and r.get("currencyid") in RUB_CURRENCIES
    ]
    return sorted(boards, key=lambda r: priority[str(r["boardid"]).upper()])


def fetch_fund_price_ranges(
    secid: str,
    ranges: Sequence[Tuple[str, str]],
    board: Optional[str] = None,
) -> int:
    """
    Fetches daily OHLCV prices for one fund for each (from, till) range. Every range is
    clipped to the dates each board actually has history for, so no requests are made for
    periods a board does not cover. With `board` only that board is used (no discovery).
    Returns the number of rows written.
    """
    ranges = [(f, t) for f, t in ranges if f <= t]
    if not ranges:
        return 0

    if board:
        boards = [{"boardid": board, "history_from": None, "history_till": None}]
    else:
        boards = _price_boards(secid)
        if not boards:
            logger.warning("fund_prices: %s has no history on boards %s",
                           secid, ", ".join(FUND_BOARDS))
            return 0

    records = []
    for b in boards:
        board_id = str(b["boardid"]).upper()
        url = f"{BASE_URL}/history/{SHARES}/boards/{board_id}/securities/{secid}.json"
        for from_date, to_date in ranges:
            start = max(from_date, b.get("history_from") or from_date)
            end = min(to_date, b.get("history_till") or to_date)
            if start > end:
                continue
            logger.info("Fetching %s on %s from %s to %s", secid, board_id, start, end)
            params = {"from": start, "till": end, "history.columns": HISTORY_COLUMNS}
            for row in _paginate_history(url, params):
                if not row.get("tradedate"):
                    continue
                records.append((
                    row.get("secid") or secid,
                    row.get("boardid") or board_id,
                    row["tradedate"],
                    _to_str(row.get("open")),
                    _to_str(row.get("high")),
                    _to_str(row.get("low")),
                    _to_str(row.get("close")),
                    _to_str(row.get("volume")),
                    _to_str(row.get("value")),
                    _to_str(row.get("numtrades")),
                ))

    if not records:
        logger.info("fund_prices: no new data for %s", secid)
        return 0

    written = db.insert_rows("raw.fund_prices", FUND_PRICE_COLUMNS, records)
    logger.info("fund_prices: wrote %d rows for %s", written, secid)
    return written


def fetch_fund_prices(
    secid: str,
    from_date: str,
    to_date: Optional[str] = None,
    board: Optional[str] = None,
) -> int:
    """Single-range convenience wrapper around fetch_fund_price_ranges."""
    return fetch_fund_price_ranges(secid, [(from_date, to_date or _yesterday())], board)


# ---------------------------------------------------------------------------
# fetch_index_prices
# ---------------------------------------------------------------------------

def fetch_index_prices(
    secid: str = "IMOEX",
    from_date: Optional[str] = None,
    to_date: Optional[str] = None,
) -> int:
    """
    Fetches daily values of an index (board per INDEX_BOARDS; if that board has nothing,
    all boards are tried). Incremental when `from_date` is omitted: starts the day after
    the latest loaded date.
    """
    if from_date is None:
        last = db.latest_trade_date("raw.index_prices", secid)
        from_date = str(last + timedelta(days=1)) if last else DEFAULT_START_DATE
    to_date = to_date or _yesterday()
    if from_date > to_date:
        logger.info("index_prices: %s is up to date", secid)
        return 0

    board = INDEX_BOARDS.get(secid, DEFAULT_INDEX_BOARD)
    index_market = f"{BASE_URL}/history/engines/stock/markets/index"
    params = {
        "from": from_date,
        "till": to_date,
        "history.columns": "SECID,TRADEDATE,OPEN,HIGH,LOW,CLOSE,VOLUME,VALUE",
    }

    logger.info("Fetching %s (board %s) from %s to %s", secid, board, from_date, to_date)
    rows = _paginate_history(f"{index_market}/boards/{board}/securities/{secid}.json", params)
    if not rows:
        logger.info("index_prices: nothing for %s on board %s, trying all boards", secid, board)
        rows = _paginate_history(f"{index_market}/securities/{secid}.json", params)

    records = [
        (
            secid,
            row["tradedate"],
            _to_str(row.get("open")),
            _to_str(row.get("high")),
            _to_str(row.get("low")),
            _to_str(row.get("close")),
            _to_str(row.get("volume")),
            _to_str(row.get("value")),
        )
        for row in rows
        if row.get("tradedate")
    ]
    if not records:
        logger.warning("index_prices: no data for %s %s - %s", secid, from_date, to_date)
        return 0

    written = db.insert_rows("raw.index_prices", INDEX_PRICE_COLUMNS, records)
    logger.info("index_prices: wrote %d rows for %s", written, secid)
    return written


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> None:
    import argparse

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    parser = argparse.ArgumentParser(description="MOEX ISS ingestion")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("fund-list", help="Append a fund reference snapshot")

    p_fund = subparsers.add_parser("fund-prices", help="Load prices for one fund")
    p_fund.add_argument("secid", help="Fund ticker, e.g. SBMX")
    p_fund.add_argument("--board", default=None, help="Board, e.g. TQTF")
    p_fund.add_argument("--from-date", default=DEFAULT_START_DATE)
    p_fund.add_argument("--to-date", default=None)

    p_idx = subparsers.add_parser("index-prices", help="Load index values (incremental)")
    p_idx.add_argument("--secid", action="append", default=None,
                       help=f"Index ticker, repeatable (default: {', '.join(INDEX_TICKERS)})")
    p_idx.add_argument("--from-date", default=None, help="Default: continue after last loaded day")
    p_idx.add_argument("--to-date", default=None)

    args = parser.parse_args()
    db.ensure_schema()

    if args.command == "fund-list":
        print(f"Done: {fetch_fund_list()} rows")
    elif args.command == "fund-prices":
        n = fetch_fund_prices(args.secid, args.from_date, args.to_date, args.board)
        print(f"Done: {n} rows")
    elif args.command == "index-prices":
        total = 0
        for secid in args.secid or INDEX_TICKERS:
            total += fetch_index_prices(secid, args.from_date, args.to_date)
        print(f"Done: {total} rows")


if __name__ == "__main__":
    main()
