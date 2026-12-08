"""
ingestion/db.py

Shared database helpers for the ingestion scripts: connection handling,
idempotent raw-schema DDL and small insert helpers.

Environment variables: DATABASE_URL (postgresql://user:pass@host:port/db)
"""

import os
from contextlib import contextmanager
from datetime import date
from typing import Iterable, Optional, Sequence

import psycopg2
import psycopg2.extras

# Idempotent DDL: safe to run on every ingestion start, also on databases
# that were created by an older version of infra/sql/02_raw_schema.sql.
RAW_DDL = """
CREATE SCHEMA IF NOT EXISTS raw;

CREATE TABLE IF NOT EXISTS raw.fund_info (
    secid       TEXT        NOT NULL,
    boardid     TEXT,
    secname     TEXT,
    shortname   TEXT,
    isin        TEXT,
    listlevel   TEXT,
    ingested_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
ALTER TABLE raw.fund_info ADD COLUMN IF NOT EXISTS boardid TEXT;
CREATE INDEX IF NOT EXISTS idx_raw_fund_info_secid ON raw.fund_info (secid);

CREATE TABLE IF NOT EXISTS raw.fund_prices (
    secid       TEXT        NOT NULL,
    boardid     TEXT,
    tradedate   TEXT        NOT NULL,
    open        TEXT,
    high        TEXT,
    low         TEXT,
    close       TEXT,
    volume      TEXT,
    value       TEXT,
    numtrades   TEXT,
    ingested_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
ALTER TABLE raw.fund_prices ADD COLUMN IF NOT EXISTS boardid TEXT;
ALTER TABLE raw.fund_prices ADD COLUMN IF NOT EXISTS numtrades TEXT;
CREATE INDEX IF NOT EXISTS idx_raw_fund_prices_secid_date
    ON raw.fund_prices (secid, tradedate);

CREATE TABLE IF NOT EXISTS raw.index_prices (
    secid       TEXT        NOT NULL,
    tradedate   TEXT        NOT NULL,
    open        TEXT,
    high        TEXT,
    low         TEXT,
    close       TEXT,
    volume      TEXT,
    value       TEXT,
    ingested_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_raw_index_prices_secid_date
    ON raw.index_prices (secid, tradedate);

CREATE TABLE IF NOT EXISTS raw.cbr_macro (
    period           TEXT        NOT NULL,
    key_rate         TEXT,
    inflation_yoy    TEXT,
    target_inflation TEXT,
    ingested_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_raw_cbr_macro_period ON raw.cbr_macro (period);
"""

# Tables the helpers are allowed to touch (table names are interpolated into SQL).
_ALLOWED_TABLES = {
    "raw.fund_info",
    "raw.fund_prices",
    "raw.index_prices",
    "raw.cbr_macro",
}


def _check_table(table: str) -> None:
    if table not in _ALLOWED_TABLES:
        raise ValueError(f"Unexpected table name: {table}")


@contextmanager
def connection():
    """Opens a connection, commits on success, rolls back on error, always closes."""
    conn = psycopg2.connect(os.environ["DATABASE_URL"])
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ensure_schema() -> None:
    """Creates / upgrades the raw schema. Idempotent."""
    with connection() as conn, conn.cursor() as cur:
        cur.execute(RAW_DDL)


def insert_rows(table: str, columns: Sequence[str], rows: Iterable[Sequence]) -> int:
    """Appends rows to a raw table in a single transaction. Returns row count."""
    _check_table(table)
    rows = list(rows)
    if not rows:
        return 0
    with connection() as conn, conn.cursor() as cur:
        psycopg2.extras.execute_values(
            cur,
            f"INSERT INTO {table} ({', '.join(columns)}) VALUES %s",
            rows,
            page_size=500,
        )
    return len(rows)


def replace_rows(table: str, columns: Sequence[str], rows: Iterable[Sequence]) -> int:
    """
    Replaces the whole content of a snapshot table (DELETE + INSERT in ONE
    transaction, so readers never see a half-empty table).
    """
    _check_table(table)
    rows = list(rows)
    if not rows:
        return 0
    with connection() as conn, conn.cursor() as cur:
        cur.execute(f"DELETE FROM {table}")
        psycopg2.extras.execute_values(
            cur,
            f"INSERT INTO {table} ({', '.join(columns)}) VALUES %s",
            rows,
            page_size=500,
        )
    return len(rows)


def latest_trade_date(table: str, secid: str) -> Optional[date]:
    """Returns the latest loaded trade date for a ticker, or None."""
    _check_table(table)
    with connection() as conn, conn.cursor() as cur:
        cur.execute(f"SELECT MAX(tradedate::date) FROM {table} WHERE secid = %s", (secid,))
        row = cur.fetchone()
    return row[0] if row and row[0] else None


def trade_date_range(table: str, secid: str):
    """Returns (first, last) loaded trade date for a ticker; (None, None) if nothing is loaded."""
    _check_table(table)
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            f"SELECT MIN(tradedate::date), MAX(tradedate::date) FROM {table} WHERE secid = %s",
            (secid,),
        )
        row = cur.fetchone()
    return (row[0], row[1]) if row else (None, None)
