-- Switch context to the analytical database
\connect etf_db

-- =============================================================
-- raw schema DDL
--
-- Data is stored as received from the API: all fields are TEXT.
-- ingested_at is the only field we add ourselves.
--
--   fund_info, fund_prices, index_prices  append-only; duplicates are
--                                         removed in dbt staging.
--   cbr_macro                             snapshot, replaced on every load.
--
-- The ingestion scripts run the same idempotent DDL (ingestion/db.py) on every
-- start, so this file only matters for the very first database initialization.
-- Transformations start in dbt staging, not here.
-- =============================================================

CREATE SCHEMA IF NOT EXISTS raw;

-- -------------------------------------------------------------
-- Fund registry snapshots (funds on the boards from MOEX_FUND_BOARDS).
-- A new snapshot is appended on every run; the latest one defines
-- which funds are currently listed.
-- -------------------------------------------------------------
CREATE TABLE IF NOT EXISTS raw.fund_info (
    secid           TEXT        NOT NULL,   -- ticker, e.g. SBMX
    boardid         TEXT,                   -- board the fund trades on, e.g. TQTF
    secname         TEXT,                   -- full name
    shortname       TEXT,                   -- short name
    isin            TEXT,                   -- ISIN code
    listlevel       TEXT,                   -- listing level (1 / 2 / 3)
    ingested_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_raw_fund_info_secid
    ON raw.fund_info (secid);

-- -------------------------------------------------------------
-- Daily fund prices. One row = one trading day on one board.
-- Duplicates are possible on re-runs; deduplication is in dbt staging.
-- -------------------------------------------------------------
CREATE TABLE IF NOT EXISTS raw.fund_prices (
    secid           TEXT        NOT NULL,
    boardid         TEXT,
    tradedate       TEXT        NOT NULL,   -- 'YYYY-MM-DD', string as returned by API
    open            TEXT,
    high            TEXT,
    low             TEXT,
    close           TEXT,
    volume          TEXT,                   -- number of units traded
    value           TEXT,                   -- traded value in RUB
    numtrades       TEXT,                   -- number of trades
    ingested_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_raw_fund_prices_secid_date
    ON raw.fund_prices (secid, tradedate);

-- -------------------------------------------------------------
-- Daily index values: IMOEX (price index) and MCFTR (total return index)
-- -------------------------------------------------------------
CREATE TABLE IF NOT EXISTS raw.index_prices (
    secid           TEXT        NOT NULL,   -- 'IMOEX' or 'MCFTR'
    tradedate       TEXT        NOT NULL,
    open            TEXT,
    high            TEXT,
    low             TEXT,
    close           TEXT,
    volume          TEXT,
    value           TEXT,
    ingested_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_raw_index_prices_secid_date
    ON raw.index_prices (secid, tradedate);

-- -------------------------------------------------------------
-- Monthly macro indicators from CBR (inflation YoY, key rate).
-- One row = one calendar month. Replaced as a whole on every load.
-- -------------------------------------------------------------
CREATE TABLE IF NOT EXISTS raw.cbr_macro (
    period           TEXT        NOT NULL,  -- 'YYYY-MM-DD' (normalized from MM.YYYY)
    key_rate         TEXT,                  -- e.g. '16.00'
    inflation_yoy    TEXT,                  -- e.g. '7.44' (inflation year-over-year, %)
    target_inflation TEXT,                  -- e.g. '4.00' (CBR target)
    ingested_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_raw_cbr_macro_period
    ON raw.cbr_macro (period);
