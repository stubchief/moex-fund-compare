"""API tests: input validation and ranking logic with a fake database."""

from contextlib import contextmanager
from datetime import date

import pytest
from fastapi.testclient import TestClient

import main


class FakeCursor:
    def __init__(self, rows):
        self.rows = rows
        self.executed = []

    def execute(self, sql, params=None):
        self.executed.append((sql, params))

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeConn:
    def __init__(self, rows):
        self.cur = FakeCursor(rows)

    def cursor(self):
        return self.cur


@pytest.fixture
def client():
    return TestClient(main.app)


@pytest.fixture
def fake_db(monkeypatch):
    def install(rows):
        conn = FakeConn(rows)

        @contextmanager
        def fake_get_db():
            yield conn

        monkeypatch.setattr(main, "get_db", fake_get_db)
        return conn

    return install


def _agg_row(ticker, nominal, yoy_end, smoothed, months=12, first=date(2023, 11, 1),
             last=date(2024, 10, 1), name=None, payout=False):
    return {
        "fund_ticker": ticker, "fund_name": name or ticker, "months_count": months,
        "first_month": first, "last_month": last, "cumulative_nominal": nominal,
        "smoothed_inflation": smoothed, "yoy_end": yoy_end,
        "avg_trading_days": 20, "distributes_income": payout,
    }


def test_missing_database_url_gives_503(client, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert client.get("/api/funds").status_code == 503


def test_calculator_rejects_bad_date(client):
    r = client.get("/api/calculator", params={
        "ticker": "SBMX", "amount": 1000, "from": "not-a-date", "to": "2024-01-01"})
    assert r.status_code == 422


def test_calculator_rejects_inverted_period(client):
    r = client.get("/api/calculator", params={
        "ticker": "SBMX", "amount": 1000, "from": "2024-06-01", "to": "2024-01-01"})
    assert r.status_code == 400


def test_calculator_rejects_bad_ticker(client):
    r = client.get("/api/calculator", params={
        "ticker": "SB MX;--", "amount": 1000, "from": "2024-01-01", "to": "2024-06-01"})
    assert r.status_code == 400


def test_performance_rejects_bad_input(client):
    assert client.get("/api/performance", params={"tickers": " , "}).status_code == 400
    too_many = ",".join(f"T{i}" for i in range(21))
    assert client.get("/api/performance", params={"tickers": too_many}).status_code == 400
    assert client.get("/api/performance", params={"tickers": "A'B"}).status_code == 400


def test_top_funds_ranks_by_real_return_using_exact_yoy(client, fake_db):
    fake_db([
        _agg_row("LOW", nominal=0.10, yoy_end=0.08, smoothed=0.0777),
        _agg_row("HIGH", nominal=0.20, yoy_end=0.08, smoothed=0.0777),
    ])
    body = client.get("/api/top-funds", params={"months": 12, "limit": 5}).json()
    assert [r["fund_ticker"] for r in body] == ["HIGH", "LOW"]
    assert body[0]["cumulative_inflation"] == 0.08  # exact 12-month YoY, not the smoothed value
    assert body[0]["cumulative_real"] == pytest.approx(1.2 / 1.08 - 1, abs=1e-4)


def test_top_funds_respects_limit(client, fake_db):
    fake_db([_agg_row(f"F{i}", nominal=i / 100, yoy_end=0.08, smoothed=0.07) for i in range(5)])
    assert len(client.get("/api/top-funds", params={"limit": 2}).json()) == 2


def test_calculator_reports_months_actually_used(client, fake_db):
    fake_db([{
        "months_count": 11, "first_month": date(2024, 1, 1), "last_month": date(2024, 11, 1),
        "cumulative_nominal": 0.10, "smoothed_inflation": 0.07, "yoy_end": 0.08,
    }])
    body = client.get("/api/calculator", params={
        "ticker": "sbmx", "amount": 100000, "from": "2024-01-15", "to": "2024-12-31"}).json()
    assert body["ticker"] == "SBMX"
    assert body["months_requested"] == 12
    assert body["months_count"] == 11
    assert body["inflation_is_exact"] is False
    assert body["nominal_final_value"] == 110000.0
    assert body["real_final_value"] == pytest.approx(100000 * 1.10 / 1.07, abs=0.01)


def test_calculator_404_when_no_months(client, fake_db):
    fake_db([{"months_count": 0}])
    r = client.get("/api/calculator", params={
        "ticker": "SBMX", "amount": 1, "from": "2024-01-01", "to": "2024-02-01"})
    assert r.status_code == 404
