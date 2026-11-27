from copy import deepcopy
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from urban_water_research.counter_days import CounterSample
from urban_water_research.counter_forecast import (
    CounterHistory,
    bounded_errors,
    load_protocol,
    make_example,
    select_fit,
)

START = datetime(2025, 1, 30, tzinfo=UTC)
AS_OF = START + timedelta(hours=18)


def sample(value, minutes, **kwargs):
    return CounterSample(
        START + timedelta(minutes=minutes),
        None if value is None else Decimal(value),
        str(minutes),
        **kwargs,
    )


def history():
    return [
        sample("10", -3),
        sample("10", 4),
        sample("11", 1079),
        sample("12", 1080),
        sample("13", 1380),
        sample("14", 1450),
    ]


def target(day, **changes):
    return {
        "household_code": "HIHAIGUA-H00",
        "component": "water",
        "target_date": day,
        "label_available_at_sample_clock": datetime.combine(day, datetime.min.time(), UTC)
        + timedelta(days=1, minutes=4),
        "archive_received_at": datetime(2026, 11, 4, tzinfo=UTC),
        "status": "exact_counter",
        "point_target_liters": Decimal(100),
        "volume_lower_liters": Decimal(100),
        "volume_upper_liters": Decimal(100),
        **changes,
    }


def example_case():
    day = date(2025, 1, 31)
    days = {day - timedelta(days=i): target(day - timedelta(days=i)) for i in range(2, 30)}
    return (
        target(day),
        days,
        CounterHistory(history(), unit="m3"),
        {"lookback_days": 28, "minimum_exact_history_days": 14},
    )


def test_strict_issuance_boundary_and_future_mutation_do_not_leak():
    original = CounterHistory(history(), unit="m3").intraday(AS_OF, 0)
    changed = history()[:3] + [sample("999", 1080), sample(None, 1380), sample("0", 1450)]
    assert CounterHistory(changed, unit="m3").intraday(AS_OF, 0) == original
    assert original[0]["increment_lower"] == 1000
    assert original[2] == "1079"
    assert original[1] < AS_OF


def test_delay_equality_is_unavailable_and_no_extrapolation_to_asof():
    samples = [sample("10", 0), sample("11", 1065), sample("12", 1070)]
    value, _, _ = CounterHistory(samples, unit="m3").intraday(AS_OF, 15)
    assert value["increment_lower"] == 0
    assert value["elapsed_hours"] == 0
    assert value["sample_age_minutes"] == 1080


def test_boundary_spanning_increment_keeps_bounds():
    samples = [sample("10", -3), sample("10.001", 4), sample("11", 1079)]
    result, _, _ = CounterHistory(samples, unit="m3").intraday(AS_OF, 0)
    assert result["increment_lower"] == 999
    assert result["increment_upper"] == 1000


@pytest.mark.parametrize(
    "middle", [sample(None, 10), sample("9", 10), sample("10", 10, clock_conflict=True)]
)
def test_observed_missing_reset_and_clock_conflict_make_intraday_unusable(middle):
    result, latest, event = CounterHistory(
        history()[:2] + [middle] + history()[2:], unit="m3"
    ).intraday(AS_OF, 0)
    assert result["intraday_usable"] == 0
    assert result["increment_lower"] is None and latest is None and event is None


def test_missing_boundary_has_no_fabricated_zero_increment():
    result, _, _ = CounterHistory([sample("10", 20), sample("11", 1000)], unit="m3").intraday(
        AS_OF, 0
    )
    assert result["increment_lower"] is None


def test_future_target_quality_never_filters_prediction_or_changes_features():
    t, days, counters, p = example_case()
    a, reason = make_example(t, days, counters, hour=18, delay=0, protocol=p)
    assert reason is None
    other = {
        **t,
        "status": "unresolved",
        "point_target_liters": None,
        "volume_lower_liters": None,
        "volume_upper_liters": None,
        "label_available_at_sample_clock": None,
    }
    b, reason = make_example(other, days, counters, hour=18, delay=0, protocol=p)
    assert reason is None
    assert {k: v for k, v in a.items() if k.startswith("f_")} == {
        k: v for k, v in b.items() if k.startswith("f_")
    }
    assert a["latest_assumed_feature_available_at"] < a["as_of"]
    assert all("archive" not in k for k in a if k.startswith("f_"))


def test_late_history_label_cannot_enter_features():
    t, days, counters, p = example_case()
    recent = t["target_date"] - timedelta(days=2)
    days[recent] = {
        **days[recent],
        "point_target_liters": Decimal(99999),
        "label_available_at_sample_clock": AS_OF,
    }
    result, _ = make_example(t, days, counters, hour=18, delay=0, protocol=p)
    assert result["f_lag_previous_day"] is None
    assert result["f_mean28"] == 100
    assert result["f_known28"] == 27


def test_insufficient_past_is_reported_instead_of_zero_filling():
    t, days, counters, p = example_case()
    row, reason = make_example(
        t, dict(list(days.items())[:13]), counters, hour=18, delay=0, protocol=p
    )
    assert row is None and reason == "insufficient_past_exact_days"


def test_training_purges_future_labels_bounded_targets_and_heldout_households():
    t, days, counters, p = example_case()
    row, _ = make_example(t, days, counters, hour=18, delay=0, protocol=p)
    origin = datetime(2025, 2, 2, tzinfo=UTC)
    rows = [
        row,
        {**row, "label_available_at": origin},
        {**row, "target_status": "bounded_counter"},
        {**row, "household": "HIHAIGUA-H09"},
        {**row, "target_date": origin.date()},
    ]
    assert select_fit(rows, origin=origin, holdouts=["HIHAIGUA-H09"]) == [row]


@pytest.mark.parametrize(
    "lower,upper,pred,expected",
    [(1, 3, 2, (0, 1)), (1, 3, 0, (1, 3)), (1, 3, 5, (2, 4)), (0, 0, 0, (0, 0))],
)
def test_error_envelopes_are_not_midpoint_errors(lower, upper, pred, expected):
    assert bounded_errors(lower, upper, pred) == expected


@pytest.mark.parametrize("values", [(2, 1, 0), (-1, 1, 0), (0, 1, -1), (0, 1, float("nan"))])
def test_invalid_error_envelopes_are_rejected(values):
    with pytest.raises(ValueError):
        bounded_errors(*values)


def test_sample_clock_order_and_exact_numeric_types_are_required():
    with pytest.raises(ValueError, match="strictly increasing"):
        CounterHistory(history()[::-1], unit="m3")
    bad = deepcopy(history())
    bad[0] = CounterSample(START, 1.0, "bad")
    with pytest.raises(ValueError, match="exact decimals"):
        CounterHistory(bad, unit="m3")


def test_fit_origin_is_before_previous_evening_not_target_midnight(tmp_path):
    import json
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "research/experiments/hihaigua-utc-daily-v1.json"
    protocol = load_protocol(path)
    assert protocol["fit_origins_utc"][1] == "2025-10-31T00:00:00+00:00"
    protocol["fit_origins_utc"][1] = "2025-11-01T00:00:00+00:00"
    changed = tmp_path / "protocol.json"
    changed.write_text(json.dumps(protocol), encoding="utf-8")
    with pytest.raises(ValueError, match="previous-evening issuance"):
        load_protocol(changed)


@pytest.mark.parametrize("delay", [-1, True, 0.5, float("nan")])
def test_invalid_delay_cannot_make_future_samples_available(delay):
    with pytest.raises(ValueError, match="nonnegative integer"):
        CounterHistory(history(), unit="m3").intraday(AS_OF, delay)


@pytest.mark.parametrize(
    "as_of",
    [
        AS_OF.replace(tzinfo=None),
        AS_OF.astimezone(timezone(timedelta(hours=3))),
    ],
)
def test_non_utc_or_naive_issuance_is_rejected(as_of):
    with pytest.raises(ValueError, match="explicit UTC"):
        CounterHistory(history(), unit="m3").intraday(as_of, 0)


def test_explicit_litre_unit_is_not_multiplied_by_a_thousand():
    cubic = CounterHistory(history(), unit="m3").intraday(AS_OF, 0)[0]
    litre = CounterHistory(history(), unit="L").intraday(AS_OF, 0)[0]
    assert cubic["increment_lower"] == 1000 * litre["increment_lower"]
    with pytest.raises(ValueError, match="supported volume unit"):
        CounterHistory(history(), unit="gallon")


def test_duplicate_sample_identity_is_rejected():
    rows = history()
    rows[-1] = CounterSample(rows[-1].time, rows[-1].value, rows[0].event_id)
    with pytest.raises(ValueError, match="distinct nonempty"):
        CounterHistory(rows, unit="m3")


def test_missing_unit_is_never_silently_assumed():
    with pytest.raises(TypeError, match="unit"):
        CounterHistory(history())
