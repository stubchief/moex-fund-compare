"""
api/main.py

FastAPI backend for the MOEX ETF Analytics dashboard.

Endpoints:
    GET /                - Dashboard UI (HTML)
    GET /health          - Liveness + database check
    GET /api/funds       - Fund reference list for autocomplete
    GET /api/top-funds   - Top N funds by real return over the last N complete months
    GET /api/performance - Monthly series for selected tickers (+ benchmark and inflation)
    GET /api/calculator  - Investment calculator (nominal vs real result)

All periods are whole calendar months. The current, unfinished month is never used.
"""

import os
import re
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Optional

import psycopg2
import psycopg2.extras
from fastapi import FastAPI, HTTPException, Query
from fastapi.requests import Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

import metrics

app = FastAPI(title="MOEX ETF Analytics API")
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

TICKER_RE = re.compile(r"^[A-Z0-9._-]{1,20}$")
MIN_AVG_TRADING_DAYS = 10  # funds trading less often are excluded from the ranking

# Window aggregation shared by /api/top-funds and /api/calculator.
# Only months with BOTH a nominal return and an inflation figure are used, so
# nominal and real results always describe exactly the same months.
WINDOW_AGG_SQL = """
    COUNT(*)                                                       AS months_count,
    MIN(report_month)                                              AS first_month,
    MAX(report_month)                                              AS last_month,
    EXP(SUM(LN(1 + nominal_return))) - 1                           AS cumulative_nominal,
    EXP(SUM(LN(1 + monthly_inflation))) - 1                        AS smoothed_inflation,
    (ARRAY_AGG(yoy_inflation ORDER BY report_month DESC))[1]       AS yoy_end
"""


# ---------------------------------------------------------------------------
# DB
# ---------------------------------------------------------------------------

@contextmanager
def get_db():
    """Read-only database connection; maps configuration / connectivity errors to HTTP 503."""
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise HTTPException(status_code=503, detail="DATABASE_URL is not configured")
    try:
        conn = psycopg2.connect(database_url, cursor_factory=psycopg2.extras.RealDictCursor)
    except psycopg2.OperationalError:
        raise HTTPException(status_code=503, detail="Database is unavailable") from None
    try:
        conn.set_session(readonly=True)
        yield conn
    finally:
        conn.close()


def _first_of_month(d: date) -> date:
    return d.replace(day=1)


def _window_result(row: dict) -> dict:
    """Turns one aggregated SQL row into cumulative nominal / inflation / real figures."""
    nominal = float(row["cumulative_nominal"])
    inflation = metrics.cumulative_inflation(
        row["months_count"], row["first_month"], row["last_month"],
        row["yoy_end"], row["smoothed_inflation"],
    )
    return {
        "months_count": int(row["months_count"]),
        "first_month": row["first_month"],
        "last_month": row["last_month"],
        "cumulative_nominal": nominal,
        "cumulative_inflation": inflation,
        "cumulative_real": metrics.real_return(nominal, inflation),
        "inflation_is_exact": metrics.is_exact_window(
            row["months_count"], row["first_month"], row["last_month"]
        ),
    }


def _round(value: Optional[float], digits: int = 4) -> Optional[float]:
    return None if value is None else round(value, digits)


# ---------------------------------------------------------------------------
# UI / health
# ---------------------------------------------------------------------------

@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    return templates.TemplateResponse(request=request, name="index.html")


@app.get("/health")
def health():
    with get_db() as conn, conn.cursor() as cur:
        cur.execute("SELECT 1")
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# /api/funds
# ---------------------------------------------------------------------------

@app.get("/api/funds")
def get_funds():
    """Returns all known funds (listed and delisted) with the payout flag."""
    with get_db() as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT
                i.fund_ticker,
                i.fund_name_ru AS fund_name,
                i.isin,
                i.list_level,
                i.is_listed,
                COALESCE(p.distributes_income, FALSE) AS distributes_income
            FROM analytics.stg_fund_info i
            LEFT JOIN analytics.fund_payout_policy p
                   ON UPPER(TRIM(p.fund_ticker)) = i.fund_ticker
            ORDER BY i.fund_ticker
        """)
        return cur.fetchall()


# ---------------------------------------------------------------------------
# /api/top-funds
# ---------------------------------------------------------------------------

@app.get("/api/top-funds")
def get_top_funds(
    months: int = Query(12, ge=1, le=60, description="Window length in complete months"),
    limit: int = Query(10, ge=1, le=50, description="Number of funds to return"),
):
    """
    Top funds by cumulative real return over the last `months` complete months
    for which inflation is known. Only funds with a return in EVERY month of
    the window and regular trading are ranked, so all funds cover the same period.
    """
    with get_db() as conn, conn.cursor() as cur:
        cur.execute(f"""
            WITH bounds AS (
                SELECT MAX(report_month) AS end_month
                FROM analytics.fct_market_monthly
                WHERE monthly_inflation IS NOT NULL
            ),
            windowed AS (
                SELECT
                    f.fund_ticker,
                    {WINDOW_AGG_SQL},
                    AVG(f.trading_days)         AS avg_trading_days,
                    BOOL_OR(f.distributes_income) AS distributes_income
                FROM analytics.fct_fund_monthly_performance f
                CROSS JOIN bounds b
                WHERE f.report_month >  b.end_month - (%(months)s * INTERVAL '1 month')
                  AND f.report_month <= b.end_month
                  AND f.nominal_return    IS NOT NULL
                  AND f.monthly_inflation IS NOT NULL
                GROUP BY f.fund_ticker
                HAVING COUNT(*) = %(months)s
                   AND AVG(f.trading_days) >= %(min_days)s
            )
            SELECT w.*, i.fund_name_ru AS fund_name
            FROM windowed w
            LEFT JOIN analytics.stg_fund_info i USING (fund_ticker)
        """, {"months": months, "min_days": MIN_AVG_TRADING_DAYS})
        rows = cur.fetchall()

    result = []
    for row in rows:
        window = _window_result(row)
        result.append({
            "fund_ticker": row["fund_ticker"],
            "fund_name": row["fund_name"],
            "distributes_income": bool(row["distributes_income"]),
            "months_count": window["months_count"],
            "window_start": window["first_month"],
            "window_end": window["last_month"],
            "cumulative_nominal": _round(window["cumulative_nominal"]),
            "cumulative_inflation": _round(window["cumulative_inflation"]),
            "cumulative_real": _round(window["cumulative_real"]),
        })
    result.sort(key=lambda r: (r["cumulative_real"] is None, -(r["cumulative_real"] or 0)))
    return result[:limit]


# ---------------------------------------------------------------------------
# /api/performance
# ---------------------------------------------------------------------------

@app.get("/api/performance")
def get_performance(
    tickers: str = Query(..., description="Comma-separated tickers, e.g. SBMX,AKGD"),
    from_date: Optional[date] = Query(None, alias="from", description="Start date YYYY-MM-DD"),
    to_date: Optional[date] = Query(None, alias="to", description="End date YYYY-MM-DD"),
):
    """
    Monthly performance for the requested tickers, plus the benchmark
    (total return index), price index and inflation series for chart lines.
    """
    ticker_list = list(dict.fromkeys(t.strip().upper() for t in tickers.split(",") if t.strip()))
    if not ticker_list:
        raise HTTPException(status_code=400, detail="No valid tickers provided")
    if len(ticker_list) > 20:
        raise HTTPException(status_code=400, detail="Maximum 20 tickers per request")
    if any(not TICKER_RE.match(t) for t in ticker_list):
        raise HTTPException(status_code=400, detail="Invalid ticker format")
    if from_date and to_date and from_date > to_date:
        raise HTTPException(status_code=400, detail="'from' must not be after 'to'")

    params = {
        "tickers": ticker_list,
        "from_month": _first_of_month(from_date) if from_date else None,
        "to_month": _first_of_month(to_date) if to_date else None,
    }
    with get_db() as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT
                fund_ticker, report_month, nominal_return, real_return,
                index_return, alpha_vs_index, key_rate, trading_days
            FROM analytics.fct_fund_monthly_performance
            WHERE fund_ticker = ANY(%(tickers)s)
              AND (%(from_month)s::DATE IS NULL OR report_month >= %(from_month)s::DATE)
              AND (%(to_month)s::DATE   IS NULL OR report_month <= %(to_month)s::DATE)
              AND nominal_return IS NOT NULL
            ORDER BY fund_ticker, report_month
        """, params)
        fund_rows = cur.fetchall()

        cur.execute("""
            SELECT
                report_month, index_return, index_price_return,
                monthly_inflation, yoy_inflation, key_rate
            FROM analytics.fct_market_monthly
            WHERE (%(from_month)s::DATE IS NULL OR report_month >= %(from_month)s::DATE)
              AND (%(to_month)s::DATE   IS NULL OR report_month <= %(to_month)s::DATE)
              AND index_return IS NOT NULL
            ORDER BY report_month
        """, params)
        index_rows = cur.fetchall()

    return {"funds": fund_rows, "index": index_rows}


# ---------------------------------------------------------------------------
# /api/calculator
# ---------------------------------------------------------------------------

@app.get("/api/calculator")
def calculate(
    ticker: str = Query(..., description="Fund ticker, e.g. SBMX"),
    amount: float = Query(..., gt=0, description="Initial investment in RUB"),
    from_date: date = Query(..., alias="from", description="Start date YYYY-MM-DD"),
    to_date: date = Query(..., alias="to", description="End date YYYY-MM-DD"),
):
    """
    Investment result for a fund over a period.

    The period is snapped to whole calendar months: from the month of `from`
    to the month of `to`, inclusive. Only months with both a fund return and
    an inflation figure are used; the response reports the months actually used.
    Cumulative return is the product of monthly returns: exp(sum(ln(1 + r))) - 1.
    """
    ticker = ticker.strip().upper()
    if not TICKER_RE.match(ticker):
        raise HTTPException(status_code=400, detail="Invalid ticker format")
    if from_date > to_date:
        raise HTTPException(status_code=400, detail="'from' must not be after 'to'")

    from_month, to_month = _first_of_month(from_date), _first_of_month(to_date)

    with get_db() as conn, conn.cursor() as cur:
        cur.execute(f"""
            SELECT {WINDOW_AGG_SQL}
            FROM analytics.fct_fund_monthly_performance
            WHERE fund_ticker = %(ticker)s
              AND report_month BETWEEN %(from_month)s AND %(to_month)s
              AND nominal_return    IS NOT NULL
              AND monthly_inflation IS NOT NULL
        """, {"ticker": ticker, "from_month": from_month, "to_month": to_month})
        row = cur.fetchone()

    if not row or not row["months_count"]:
        raise HTTPException(
            status_code=404,
            detail=f"No data found for {ticker} in the requested period",
        )

    window = _window_result(row)
    nominal, real = window["cumulative_nominal"], window["cumulative_real"]

    return {
        "ticker": ticker,
        "amount": amount,
        "from_date": from_date,
        "to_date": to_date,
        "months_requested": metrics.months_between(from_month, to_month),
        "months_count": window["months_count"],
        "first_month": window["first_month"],
        "last_month": window["last_month"],
        "cumulative_nominal": _round(nominal),
        "cumulative_inflation": _round(window["cumulative_inflation"]),
        "cumulative_real": _round(real),
        "inflation_is_exact": window["inflation_is_exact"],
        "nominal_final_value": round(amount * (1 + nominal), 2),
        "real_final_value": None if real is None else round(amount * (1 + real), 2),
    }
