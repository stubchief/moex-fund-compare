from datetime import date

import pytest

import metrics


def test_months_between_is_inclusive():
    assert metrics.months_between(date(2024, 1, 1), date(2024, 1, 1)) == 1
    assert metrics.months_between(date(2023, 11, 1), date(2024, 10, 1)) == 12


def test_exact_inflation_for_contiguous_12_month_window():
    infl = metrics.cumulative_inflation(
        12, date(2023, 11, 1), date(2024, 10, 1), yoy_end=0.085, smoothed=0.0777
    )
    assert infl == 0.085


def test_smoothed_inflation_when_window_has_gaps():
    # 12 rows but spread over 13 months -> not a contiguous year
    infl = metrics.cumulative_inflation(
        12, date(2023, 10, 1), date(2024, 10, 1), yoy_end=0.085, smoothed=0.0777
    )
    assert infl == 0.0777


def test_smoothed_inflation_for_other_window_lengths():
    infl = metrics.cumulative_inflation(
        6, date(2024, 5, 1), date(2024, 10, 1), yoy_end=0.085, smoothed=0.04
    )
    assert infl == 0.04


def test_real_return_fisher():
    assert metrics.real_return(0.20, 0.10) == pytest.approx(1.20 / 1.10 - 1)
    assert metrics.real_return(None, 0.10) is None
    assert metrics.real_return(0.2, None) is None
