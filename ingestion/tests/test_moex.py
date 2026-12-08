"""Unit tests for ingestion/moex.py. No network, no database."""

from datetime import date

import pytest

import moex


def _page(rows, index=None, total=None, pagesize=None):
    blocks = [{"charsetinfo": {"name": "utf-8"}}, {"history": rows}]
    if index is not None:
        blocks.append({"history.cursor": [{"INDEX": index, "TOTAL": total, "PAGESIZE": pagesize}]})
    return blocks


def _row(day, board="TQTF", close=10.0):
    return {
        "SECID": "SBMX", "BOARDID": board, "TRADEDATE": day, "OPEN": close, "HIGH": close,
        "LOW": close, "CLOSE": close, "VOLUME": 5, "VALUE": 50.0, "NUMTRADES": 3,
    }


@pytest.fixture
def captured(monkeypatch):
    """Replaces DB helpers with recorders."""
    calls = {"insert": []}

    def fake_insert(table, columns, rows):
        rows = list(rows)
        calls["insert"].append((table, tuple(columns), rows))
        return len(rows)

    monkeypatch.setattr(moex.db, "insert_rows", fake_insert)
    monkeypatch.setattr(moex.time, "sleep", lambda *_: None)
    return calls


def test_get_block_handles_extended_and_plain_json():
    data = [{"charsetinfo": {}}, {"history": [1, 2]}]
    assert moex._get_block(data, "history") == [1, 2]
    assert moex._get_block({"history": [3]}, "history") == [3]
    assert moex._get_block(data, "missing") == []


def test_pagination_follows_cursor(monkeypatch, captured):
    pages = {
        0: _page([_row("2024-01-09"), _row("2024-01-10")], index=0, total=3, pagesize=2),
        2: _page([_row("2024-01-11")], index=2, total=3, pagesize=2),
    }
    requested = []

    def fake_get(url, params):
        requested.append(params["start"])
        return pages[params["start"]]

    monkeypatch.setattr(moex, "_get", fake_get)
    n = moex.fetch_fund_prices("SBMX", "2024-01-01", "2024-01-31", board="TQTF")

    assert n == 3
    assert requested == [0, 2]
    table, columns, rows = captured["insert"][0]
    assert table == "raw.fund_prices"
    assert columns[:3] == ("secid", "boardid", "tradedate")
    assert rows[0][1] == "TQTF" and rows[0][2] == "2024-01-09"


def test_pagination_stops_when_endpoint_ignores_start(monkeypatch, captured):
    same_page = _page([_row(f"2024-01-{d:02d}") for d in range(1, 101)])
    calls = []

    def fake_get(url, params):
        calls.append(params["start"])
        return same_page

    monkeypatch.setattr(moex, "_get", fake_get)
    n = moex.fetch_fund_prices("SBMX", "2024-01-01", "2024-12-31", board="TQTF")
    assert n == 100
    assert len(calls) == 2  # second page adds nothing new -> loop ends


def test_fund_prices_skips_inverted_range(monkeypatch, captured):
    monkeypatch.setattr(moex, "_get", lambda *a, **k: pytest.fail("must not call API"))
    assert moex.fetch_fund_prices("SBMX", "2024-02-01", "2024-01-01") == 0
    assert captured["insert"] == []


BOARDS_MOVED_FUND = [{"boardid": "TQTF", "is_primary": 0, "currencyid": "RUB",
                      "history_from": "2018-09-17", "history_till": "2026-06-19"},
                     {"boardid": "TQBR", "is_primary": 1, "currencyid": "RUB",
                      "history_from": "2026-06-22", "history_till": "2026-12-04"},
                     {"boardid": "EQRP", "is_primary": 0, "currencyid": "RUB",
                      "history_from": "2021-02-01", "history_till": "2026-12-04"},
                     {"boardid": "PSRD", "is_primary": 0, "currencyid": "USD",
                      "history_from": "2021-12-20", "history_till": "2022-07-07"},
                     {"boardid": "SOTC", "is_primary": 0, "currencyid": None,
                      "history_from": "2018-08-24", "history_till": "2022-07-21"},
                     {"boardid": "RPEY", "is_primary": 0, "currencyid": "CNY",
                      "history_from": None, "history_till": None}]


def _boards_api(requested):
    """Fake ISS: boards block for /securities/X, one history row per board request."""
    def fake_get(url, params):
        if "/history/" not in url:
            return [{"boards": BOARDS_MOVED_FUND}]
        board = url.split("/boards/")[1].split("/")[0]
        requested.append((board, params["from"], params["till"]))
        return [{"history": [{"SECID": "SBMX", "BOARDID": board, "TRADEDATE": params["from"],
                              "CLOSE": 10.0}]}]
    return fake_get


def test_price_boards_keeps_only_rouble_main_boards_in_priority_order(monkeypatch):
    monkeypatch.setattr(moex, "FUND_BOARDS", ("TQBR", "TQTF", "TQIF"))
    monkeypatch.setattr(moex, "_get", _boards_api([]))
    boards = [b["boardid"] for b in moex._price_boards("SBMX")]
    assert boards == ["TQBR", "TQTF"]  # no EQRP / PSRD (USD) / SOTC / RPEY (no history)


def test_full_history_is_split_between_old_and_new_board(monkeypatch, captured):
    monkeypatch.setattr(moex, "FUND_BOARDS", ("TQBR", "TQTF", "TQIF"))
    requested = []
    monkeypatch.setattr(moex, "_get", _boards_api(requested))

    n = moex.fetch_fund_price_ranges("SBMX", [("2018-01-01", "2026-12-05")])

    assert n == 2
    assert ("TQTF", "2018-09-17", "2026-06-19") in requested   # clipped to the board's history
    assert ("TQBR", "2026-06-22", "2026-12-04") in requested   # clipped to history_till
    assert len(requested) == 2                                  # nothing for EQRP / PSRD / SOTC
    boards_written = {row[1] for row in captured["insert"][0][2]}
    assert boards_written == {"TQTF", "TQBR"}


def test_backward_range_loads_only_the_missing_early_part(monkeypatch, captured):
    """Data exists since 2026-06-22 (TQBR only): the early TQTF history must be fetched."""
    monkeypatch.setattr(moex, "FUND_BOARDS", ("TQBR", "TQTF", "TQIF"))
    requested = []
    monkeypatch.setattr(moex, "_get", _boards_api(requested))

    moex.fetch_fund_price_ranges("SBMX", [("2018-01-01", "2026-06-21")])

    assert requested == [("TQTF", "2018-09-17", "2026-06-19")]  # TQBR range is empty -> no request


def test_complete_fund_makes_no_history_requests(monkeypatch, captured):
    monkeypatch.setattr(moex, "FUND_BOARDS", ("TQBR", "TQTF", "TQIF"))
    requested = []
    monkeypatch.setattr(moex, "_get", _boards_api(requested))
    # earliest loaded day is the first day of history -> backward range ends before any board starts
    assert moex.fetch_fund_price_ranges("SBMX", [("2018-01-01", "2018-09-16")]) == 0
    assert requested == []
    assert captured["insert"] == []


def test_explicit_board_skips_board_discovery(monkeypatch, captured):
    monkeypatch.setattr(moex, "_get", lambda url, params: (
        pytest.fail("no discovery expected") if "/history/" not in url
        else [{"history": [{"SECID": "SBMX", "BOARDID": "TQTF", "TRADEDATE": "2024-01-09",
                            "CLOSE": 1}]}]))
    assert moex.fetch_fund_prices("SBMX", "2024-01-01", "2024-01-31", board="TQTF") == 1


def test_fund_list_filters_shares_on_main_board_and_prefers_priority(monkeypatch, captured):
    monkeypatch.setattr(moex, "FUND_BOARDS", ("TQBR", "TQTF"))
    boards = {
        "TQBR": [
            {"SECID": "SBER", "BOARDID": "TQBR", "SECNAME": "Сбербанк", "SHORTNAME": "Сбербанк",
             "ISIN": "X", "LISTLEVEL": 1},
            {"SECID": "SBMX", "BOARDID": "TQBR", "SECNAME": "БПИФ Индекс МосБиржи",
             "SHORTNAME": "SBMX ETF", "ISIN": "Y", "LISTLEVEL": 1},
        ],
        "TQTF": [
            {"SECID": "SBMX", "BOARDID": "TQTF", "SECNAME": "x", "SHORTNAME": "x",
             "ISIN": "Y", "LISTLEVEL": 1},
            {"SECID": "OLD", "BOARDID": "TQTF", "SECNAME": "Fund", "SHORTNAME": "Fund",
             "ISIN": "Z", "LISTLEVEL": None},
        ],
    }
    monkeypatch.setattr(moex, "_securities_on_board",
                        lambda b: moex._lower_keys(boards[b]))

    assert moex.fetch_fund_list() == 2
    by_secid = {r[0]: r for r in captured["insert"][0][2]}
    assert set(by_secid) == {"SBMX", "OLD"}          # SBER dropped: shares are not funds
    assert by_secid["SBMX"][1] == "TQBR"             # TQBR has priority over TQTF
    assert by_secid["OLD"][5] is None                # TQTF is fund-only: kept without a name match


def test_fund_list_with_no_funds_writes_nothing(monkeypatch, captured):
    monkeypatch.setattr(moex, "FUND_BOARDS", ("TQBR",))
    monkeypatch.setattr(moex, "_securities_on_board", lambda b: [])
    assert moex.fetch_fund_list() == 0
    assert captured["insert"] == []


def test_index_prices_is_incremental(monkeypatch, captured):
    monkeypatch.setattr(moex.db, "latest_trade_date", lambda table, secid: date(2024, 1, 10))
    monkeypatch.setattr(moex, "_yesterday", lambda: "2024-01-31")
    seen = {}

    def fake_get(url, params):
        seen["from"] = params["from"]
        seen["url"] = url
        return [{"history": [{"SECID": "MCFTR", "TRADEDATE": "2024-01-11", "CLOSE": 1.0}]}]

    monkeypatch.setattr(moex, "_get", fake_get)
    assert moex.fetch_index_prices("MCFTR") == 1
    assert seen["from"] == "2024-01-11"
    assert seen["url"].endswith("/boards/RTSI/securities/MCFTR.json")  # total return indices


def test_index_prices_up_to_date_makes_no_request(monkeypatch, captured):
    monkeypatch.setattr(moex.db, "latest_trade_date", lambda table, secid: date(2024, 1, 31))
    monkeypatch.setattr(moex, "_yesterday", lambda: "2024-01-31")
    monkeypatch.setattr(moex, "_get", lambda *a, **k: pytest.fail("must not call API"))
    assert moex.fetch_index_prices("IMOEX") == 0


def test_index_prices_use_sndx_for_imoex_and_fall_back_to_all_boards(monkeypatch, captured):
    monkeypatch.setattr(moex.db, "latest_trade_date", lambda table, secid: None)
    monkeypatch.setattr(moex, "_yesterday", lambda: "2024-01-31")
    urls = []

    def fake_get(url, params):
        urls.append(url)
        if "/boards/" in url:
            return [{"history": []}]  # the mapped board has nothing
        return [{"history": [{"SECID": "IMOEX", "TRADEDATE": "2024-01-10", "CLOSE": 3000.0}]}]

    monkeypatch.setattr(moex, "_get", fake_get)
    assert moex.fetch_index_prices("IMOEX") == 1
    assert urls[0].endswith("/boards/SNDX/securities/IMOEX.json")
    assert "/boards/" not in urls[1] and urls[1].endswith("/index/securities/IMOEX.json")
