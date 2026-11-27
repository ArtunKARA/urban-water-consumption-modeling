from datetime import date

import pytest
from urban_water_research.counter_diagnostics import distribution, paired_comparison


def row(home, day, prediction, method="a", truth=0):
    return {
        "household": home,
        "target_date": date(2025, 11, day),
        "target_status": "exact_counter",
        "target_point_liters": truth,
        "prediction_liters": prediction,
        "method": method,
    }


def test_macro_household_error_does_not_overweight_longer_recorded_history():
    rows = [row("short", 1, 100.0)] + [row("long", d, 0.0) for d in range(1, 10)]
    result = distribution(rows)
    assert result["pooled_mae_liters"] == 10
    assert result["macro_household_mae_liters"] == 50
    assert result["households"] == 2 and result["n"] == 10


def test_no_exact_targets_does_not_invent_a_zero_error():
    assert distribution([])["pooled_mae_liters"] is None


def test_comparison_uses_common_targets_and_reports_household_directions():
    rows = [
        row("a", 1, 10.0, "a"),
        row("a", 1, 5.0, "b"),
        row("b", 1, 1.0, "a"),
        row("b", 1, 2.0, "b"),
        row("a", 2, 3.0, "a"),
    ]
    result = paired_comparison(rows, dimension="method", arms=("a", "b"), group_keys=())[0]
    assert result["common_exact_rows"] == 2 and result["unmatched_reference"] == 1
    assert result["improved_households"] == 1 and result["worse_households"] == 1
    assert result["mean_absolute_error_difference_liters"] == -2.0


def test_duplicate_or_changed_targets_cannot_enter_paired_summary():
    with pytest.raises(ValueError, match="duplicate diagnostic"):
        paired_comparison(
            [row("a", 1, 1.0), row("a", 1, 2.0)], dimension="method", arms=("a", "b"), group_keys=()
        )
    with pytest.raises(ValueError, match="target mismatch"):
        paired_comparison(
            [row("a", 1, 1.0), row("a", 1, 2.0, "b", truth=1)],
            dimension="method",
            arms=("a", "b"),
            group_keys=(),
        )
