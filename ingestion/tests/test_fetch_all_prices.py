"""Unit tests for the load planning logic in fetch_all_prices.py."""

from datetime import date

import fetch_all_prices as fap

YESTERDAY = date(2024, 5, 10)
START = "2018-01-01"


def test_new_fund_gets_full_backfill():
    assert fap.plan_ranges(None, None, YESTERDAY, START) == [(START, "2024-05-10")]


def test_loaded_fund_gets_forward_and_backward_ranges():
    ranges = fap.plan_ranges(date(2024, 1, 5), date(2024, 5, 7), YESTERDAY, START)
    assert ranges == [(START, "2024-01-04"), ("2024-05-08", "2024-05-10")]


def test_fund_up_to_date_only_checks_the_early_history():
    ranges = fap.plan_ranges(date(2024, 1, 5), date(2024, 5, 10), YESTERDAY, START)
    assert ranges == [(START, "2024-01-04")]  # clipped to nothing by the caller if complete


def test_fund_complete_back_to_fallback_start_has_nothing_to_do():
    assert fap.plan_ranges(date(2018, 1, 1), date(2024, 5, 10), YESTERDAY, START) == []


def test_failure_threshold():
    assert not fap.too_many_failures(0, 100, 0.1)
    assert not fap.too_many_failures(10, 100, 0.1)
    assert fap.too_many_failures(11, 100, 0.1)
    assert not fap.too_many_failures(0, 0, 0.1)
