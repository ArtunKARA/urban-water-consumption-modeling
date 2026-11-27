"""Tests for field F01 protocol and as-of receipt-traced forecasting."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

pytest.importorskip("urban_water_research", reason="install the research extra")
pytest.importorskip("sklearn", reason="install the research extra")

from urban_water.db import PROJECT_ROOT
from urban_water_research.daily_data import day_grid
from urban_water_research.field_forecast import (
    FieldExperimentConfig,
    evaluate_delivery_forecasts,
    load_field_config,
    reconstruct_as_of_hours,
)
from urban_water_research.forecast.artifacts import read_json
from urban_water_research.forecast.metrics import scores

pytestmark = pytest.mark.research

ISTANBUL = ZoneInfo("Europe/Istanbul")
PROTOCOL_PATH = PROJECT_ROOT / "research/experiments/field-daily-v1.toml"


def _make_manifest(
    *,
    timezone: str = "Europe/Istanbul",
    receipt_basis: list[str] | None = None,
    dataset_id: str = "ds-field-test-1",
) -> dict:
    return {
        "format": "urban-water.dataset.v2",
        "dataset_id": dataset_id,
        "grain": "hour",
        "timezone": timezone,
        "environment": "synthetic",
        "receipt_basis": ["source_receipt"] if receipt_basis is None else receipt_basis,
        "value_semantics": ["as_delivered"],
    }


def _hour_liters(household: str, local_start: datetime) -> Decimal:
    base = {"H-IST-01": 4, "H-IST-02": 7, "H-IST-03": 10, "H-IST-04": 5}.get(household, 6)
    hour_factor = 1 + (local_start.hour % 6)
    dow_factor = 1 + (local_start.weekday() % 3)
    return Decimal(base + hour_factor + dow_factor)


def _make_interval_record(
    household: str,
    start_utc: datetime,
    *,
    liters: Decimal | None = None,
    revision: int = 1,
    first_received_at: datetime | None = None,
    receipt_basis: str = "source_receipt",
    event_id: str | None = None,
) -> dict:
    end_utc = start_utc + timedelta(hours=1)
    local_start = start_utc.astimezone(ISTANBUL)
    val = _hour_liters(household, local_start) if liters is None else liters
    rec_time = end_utc + timedelta(minutes=5) if first_received_at is None else first_received_at
    return {
        "measurement_id": f"{household}-{start_utc.isoformat()}-r{revision}",
        "stream_id": f"stream-{household}",
        "stream_code": f"S-{household}",
        "household_code": household,
        "event_id": event_id or f"evt-{household}-{start_utc.isoformat()}",
        "revision": revision,
        "kind": "interval",
        "occurred_at": end_utc,
        "interval_start": start_utc,
        "liters": val,
        "first_received_at": rec_time,
        "receipt_basis": receipt_basis,
    }


def _build_history_records(
    households: tuple[str, ...] = ("H-IST-01", "H-IST-02", "H-IST-03"),
    start_day: date = date(2026, 1, 4),
    end_day_inclusive: date = date(2026, 2, 12),
    *,
    receipt_basis: str = "source_receipt",
) -> list[dict]:
    records: list[dict] = []
    day = start_day
    while day <= end_day_inclusive:
        for household in households:
            for hour_start in day_grid(day, ISTANBUL):
                records.append(
                    _make_interval_record(household, hour_start, receipt_basis=receipt_basis)
                )
        day += timedelta(days=1)
    return records


def _add_issue_day_hours(
    records: list[dict],
    households: tuple[str, ...],
    issue_day: date,
    *,
    through_local_hour_inclusive: int,
) -> list[dict]:
    result = list(records)
    for hour_start in day_grid(issue_day, ISTANBUL):
        if hour_start.astimezone(ISTANBUL).hour <= through_local_hour_inclusive:
            for household in households:
                result.append(_make_interval_record(household, hour_start))
    return result


def test_field_protocol_loads_and_rejects_unapproved_changes():
    cfg = load_field_config(PROTOCOL_PATH)
    assert cfg.experiment_id == "field-daily-v1"
    assert cfg.timezone == "Europe/Istanbul"
    assert cfg.issuance_hours == (18, 23)
    assert cfg.lookback_days == 28
    assert cfg.availability_rule == "provenance_received_at_strictly_before_issuance"
    assert cfg.receipt_basis == "source_receipt"
    assert cfg.value_semantics == "as_delivered"
    assert cfg.min_training_examples == 12
    assert cfg.model.loss == "poisson"
    assert cfg.model.early_stopping is False

    bad_cases = [
        {"timezone": "Invalid/City"},
        {"issuance_hours": (18, 22)},
        {"lookback_days": 14},
        {"availability_rule": "interval_end plus assumed delay strictly before issuance"},
        {"availability_delay_minutes": 15},
        {"receipt_basis": "research_archive_import"},
        {"value_semantics": "upstream_processed_volume"},
        {"min_training_examples": 0},
        {"model": {**cfg.model.model_dump(), "early_stopping": True}},
        {"model": {**cfg.model.model_dump(), "loss": "squared_error"}},
    ]
    for change in bad_cases:
        raw = cfg.model_dump()
        raw.update(change)
        with pytest.raises(ValueError):
            FieldExperimentConfig.model_validate(raw)


def test_18_and_23_forecasting_when_target_day_does_not_exist_yet(tmp_path: Path):
    households = ("H-IST-01", "H-IST-02", "H-IST-03")
    base = _build_history_records(households, date(2026, 1, 4), date(2026, 2, 12))
    # Issue day 2026-02-13 only up to 16:00+03 (ending 17:00+03): 18:00 eligible, 23:00 missing.
    delivery_18 = _add_issue_day_hours(
        base, households, date(2026, 2, 13), through_local_hour_inclusive=16
    )

    report_18 = evaluate_delivery_forecasts(
        hourly_dataset_path=tmp_path / "observed_volume.parquet",
        manifest=_make_manifest(),
        receipt_records=delivery_18,
        households=list(households),
        protocol_path=PROTOCOL_PATH,
        storage_root=tmp_path,
        run_id="run-18",
        target_day=None,
    )
    assert report_18["target_day"] == "2026-02-14"
    assert report_18["timezone"] == "Europe/Istanbul"
    assert report_18["protocol_id"] == "field-daily-v1"
    assert report_18["status"] == "partial"
    assert report_18["reason_codes"] == ["intraday_grid_incomplete"]
    assert len(report_18["predictions"]) == 3 * 3
    assert all(p["issuance_hour"] == 18 for p in report_18["predictions"])
    assert all(p["actual_liters"] is None for p in report_18["predictions"])
    assert all(p["originally_issued_run_id"] == "run-18" for p in report_18["predictions"])
    assert all(
        datetime.fromisoformat(p["latest_feature_available_at"])
        < datetime.fromisoformat(p["as_of"])
        for p in report_18["predictions"]
    )
    assert report_18["evaluation"]["status"] == "pending_actual_target"

    # Now hours 17:00..21:00+03 arrive before 23:00+03; 2026-02-14 still does not exist.
    delivery_23 = _add_issue_day_hours(
        base, households, date(2026, 2, 13), through_local_hour_inclusive=21
    )
    report_23 = evaluate_delivery_forecasts(
        hourly_dataset_path=tmp_path / "observed_volume.parquet",
        manifest=_make_manifest(),
        receipt_records=delivery_23,
        households=list(households),
        protocol_path=PROTOCOL_PATH,
        storage_root=tmp_path,
        run_id="run-23",
        target_day=None,
    )
    assert report_23["target_day"] == "2026-02-14"
    assert report_23["status"] == "ready"
    assert report_23["exclusions"] == []
    assert len(report_23["predictions"]) == 3 * 3 * 2
    assert {p["issuance_hour"] for p in report_23["predictions"]} == {18, 23}
    assert all(
        p["originally_issued_run_id"] == ("run-18" if p["issuance_hour"] == 18 else "run-23")
        for p in report_23["predictions"]
    )
    assert all(p["actual_liters"] is None for p in report_23["predictions"])
    assert report_23["evaluation"]["status"] == "pending_actual_target"
    assert (tmp_path / "forecasts" / "f01_predictions.json").exists()


def test_late_revision_after_18_preserves_18_changes_23_and_keeps_ledger_immutable(tmp_path: Path):
    households = ("H-IST-01", "H-IST-02", "H-IST-03")
    base = _build_history_records(households, date(2026, 1, 4), date(2026, 2, 12))
    baseline_records = _add_issue_day_hours(
        base, households, date(2026, 2, 13), through_local_hour_inclusive=21
    )

    # Add a revision=2 arriving at 19:30+03 for 16:00+03 of H-IST-01 (already had rev=1 at 17:05).
    target_hour_utc = datetime(2026, 2, 13, 16, 0, tzinfo=ISTANBUL).astimezone(UTC)
    late_received = datetime(2026, 2, 13, 19, 30, tzinfo=ISTANBUL)
    revised_records = [
        *baseline_records,
        _make_interval_record(
            "H-IST-01",
            target_hour_utc,
            liters=Decimal("400"),
            revision=2,
            first_received_at=late_received,
        ),
    ]

    root_clean = tmp_path / "clean"
    root_revised = tmp_path / "revised"
    clean_report = evaluate_delivery_forecasts(
        hourly_dataset_path=tmp_path / "clean.parquet",
        manifest=_make_manifest(),
        receipt_records=baseline_records,
        households=list(households),
        protocol_path=PROTOCOL_PATH,
        storage_root=root_clean,
        run_id="run-clean",
    )
    revised_report = evaluate_delivery_forecasts(
        hourly_dataset_path=tmp_path / "revised.parquet",
        manifest=_make_manifest(),
        receipt_records=revised_records,
        households=list(households),
        protocol_path=PROTOCOL_PATH,
        storage_root=root_revised,
        run_id="run-revised",
    )

    clean_18 = {
        (p["household_code"], p["method"]): p
        for p in clean_report["predictions"]
        if p["issuance_hour"] == 18
    }
    revised_18 = {
        (p["household_code"], p["method"]): p
        for p in revised_report["predictions"]
        if p["issuance_hour"] == 18
    }
    for key, orig in clean_18.items():
        assert revised_18[key]["features_sha256"] == orig["features_sha256"]
        assert revised_18[key]["predicted_liters"] == orig["predicted_liters"]
        assert revised_18[key]["latest_feature_available_at"] == orig["latest_feature_available_at"]

    clean_23_h1 = next(
        p
        for p in clean_report["predictions"]
        if p["household_code"] == "H-IST-01"
        and p["issuance_hour"] == 23
        and p["method"] == "history_plus_intraday"
    )
    revised_23_h1 = next(
        p
        for p in revised_report["predictions"]
        if p["household_code"] == "H-IST-01"
        and p["issuance_hour"] == 23
        and p["method"] == "history_plus_intraday"
    )
    assert revised_23_h1["features_sha256"] != clean_23_h1["features_sha256"]
    assert revised_23_h1["predicted_liters"] != clean_23_h1["predicted_liters"]

    # Re-running against root_clean after the late revision arrives must NOT mutate saved ledger.
    rerun_report = evaluate_delivery_forecasts(
        hourly_dataset_path=tmp_path / "revised.parquet",
        manifest=_make_manifest(),
        receipt_records=revised_records,
        households=list(households),
        protocol_path=PROTOCOL_PATH,
        storage_root=root_clean,
        run_id="run-rerun",
    )
    assert rerun_report["predictions"] == [
        {**p, "actual_liters": None, "absolute_error_liters": None}
        for p in clean_report["predictions"]
    ]
    assert all(p["originally_issued_run_id"] == "run-clean" for p in rerun_report["predictions"])


def test_household_with_9_of_28_days_excluded_with_history_grid_incomplete(tmp_path: Path):
    full_households = ("H-IST-01", "H-IST-02", "H-IST-03")
    records = _build_history_records(full_households, date(2026, 1, 4), date(2026, 2, 12))
    # H-IST-04 only has 9 complete days in the 28-day lookback (2026-02-04 .. 2026-02-12).
    records.extend(_build_history_records(("H-IST-04",), date(2026, 2, 4), date(2026, 2, 12)))
    records = _add_issue_day_hours(
        records, (*full_households, "H-IST-04"), date(2026, 2, 13), through_local_hour_inclusive=21
    )

    report = evaluate_delivery_forecasts(
        hourly_dataset_path=tmp_path / "observed_volume.parquet",
        manifest=_make_manifest(),
        receipt_records=records,
        households=[*full_households, "H-IST-04"],
        protocol_path=PROTOCOL_PATH,
        storage_root=tmp_path,
        run_id="run-partial-history",
    )
    assert report["status"] == "partial"
    assert report["reason_codes"] == ["history_grid_incomplete"]
    h4_exclusions = [e for e in report["exclusions"] if e["household_code"] == "H-IST-04"]
    assert len(h4_exclusions) == 2
    for exc in h4_exclusions:
        assert exc["reason"] == "history_grid_incomplete"
        assert exc["detail"] == "available_complete_history_days=9, required_lookback_days=28"
    assert all(p["household_code"] != "H-IST-04" for p in report["predictions"])
    assert len(report["predictions"]) == 3 * 3 * 2


def test_missing_receipt_trace_or_archive_import_fails_closed(tmp_path: Path):
    households = ("H-IST-01", "H-IST-02", "H-IST-03")
    records = _build_history_records(households, date(2026, 1, 4), date(2026, 2, 12))
    records = _add_issue_day_hours(
        records, households, date(2026, 2, 13), through_local_hour_inclusive=21
    )

    # 1. Manifest declares research_archive_import instead of source_receipt.
    archive_report = evaluate_delivery_forecasts(
        hourly_dataset_path=tmp_path / "observed_volume.parquet",
        manifest=_make_manifest(receipt_basis=["research_archive_import"]),
        receipt_records=records,
        households=list(households),
        protocol_path=PROTOCOL_PATH,
        storage_root=tmp_path / "m1",
        run_id="run-archive-manifest",
    )
    assert archive_report["status"] == "insufficient_data"
    assert archive_report["reason_codes"] == ["insufficient_receipt_trace"]
    assert archive_report["predictions"] == []

    # 2. Records have first_received_at = None.
    no_received = [{**r, "first_received_at": None} for r in records]
    hours_none, _, reasons_none = reconstruct_as_of_hours(
        no_received,
        datetime(2026, 2, 13, 18, 0, tzinfo=ISTANBUL),
        ISTANBUL,
        "source_receipt",
    )
    assert hours_none == []
    assert reasons_none == ["insufficient_receipt_trace"]

    no_received_report = evaluate_delivery_forecasts(
        hourly_dataset_path=tmp_path / "observed_volume.parquet",
        manifest=_make_manifest(),
        receipt_records=no_received,
        households=list(households),
        protocol_path=PROTOCOL_PATH,
        storage_root=tmp_path / "m2",
        run_id="run-no-received",
    )
    assert no_received_report["status"] == "insufficient_data"
    assert no_received_report["reason_codes"] == ["insufficient_receipt_trace"]
    assert no_received_report["predictions"] == []

    # 3. Records carry receipt_basis = "research_archive_import".
    archive_records = [{**r, "receipt_basis": "research_archive_import"} for r in records]
    archive_rec_report = evaluate_delivery_forecasts(
        hourly_dataset_path=tmp_path / "observed_volume.parquet",
        manifest=_make_manifest(),
        receipt_records=archive_records,
        households=list(households),
        protocol_path=PROTOCOL_PATH,
        storage_root=tmp_path / "m3",
        run_id="run-archive-records",
        target_day=date(2026, 2, 14),
    )
    assert archive_rec_report["status"] == "insufficient_data"
    assert archive_rec_report["reason_codes"] == ["insufficient_receipt_trace"]
    assert archive_rec_report["predictions"] == []
    assert all(
        e["reason"] == "insufficient_receipt_trace" for e in archive_rec_report["exclusions"]
    )


def test_post_arrival_actuals_evaluate_metrics_without_altering_saved_predictions(tmp_path: Path):
    households = ("H-IST-01", "H-IST-02", "H-IST-03")
    base = _build_history_records(households, date(2026, 1, 4), date(2026, 2, 12))
    pre_target = _add_issue_day_hours(
        base, households, date(2026, 2, 13), through_local_hour_inclusive=21
    )

    issued = evaluate_delivery_forecasts(
        hourly_dataset_path=tmp_path / "observed_volume.parquet",
        manifest=_make_manifest(),
        receipt_records=pre_target,
        households=list(households),
        protocol_path=PROTOCOL_PATH,
        storage_root=tmp_path,
        run_id="run-issue",
        target_day=None,
    )
    assert issued["target_day"] == "2026-02-14"
    saved_before = {
        (p["household_code"], p["target_day"], p["issuance_hour"], p["method"]): p
        for p in issued["predictions"]
    }

    # Full actuals arrive for 2026-02-13 (22:00, 23:00) and all 24 hours of 2026-02-14.
    with_actuals = _add_issue_day_hours(
        base, households, date(2026, 2, 13), through_local_hour_inclusive=23
    )
    with_actuals = _add_issue_day_hours(
        with_actuals, households, date(2026, 2, 14), through_local_hour_inclusive=23
    )
    expected_actuals = {
        hh: float(
            sum(
                _hour_liters(hh, hr.astimezone(ISTANBUL))
                for hr in day_grid(date(2026, 2, 14), ISTANBUL)
            )
        )
        for hh in households
    }

    # Evaluate explicitly for 2026-02-14.
    evaluated = evaluate_delivery_forecasts(
        hourly_dataset_path=tmp_path / "observed_volume.parquet",
        manifest=_make_manifest(),
        receipt_records=with_actuals,
        households=list(households),
        protocol_path=PROTOCOL_PATH,
        storage_root=tmp_path,
        run_id="run-eval",
        target_day=date(2026, 2, 14),
    )
    assert evaluated["status"] == "ready"
    assert evaluated["evaluation"]["status"] == "evaluated"
    assert evaluated["evaluation"]["evaluated_predictions_n"] == len(saved_before)

    for pred in evaluated["predictions"]:
        key = (
            pred["household_code"],
            pred["target_day"],
            pred["issuance_hour"],
            pred["method"],
        )
        orig = saved_before[key]
        assert pred["predicted_liters"] == orig["predicted_liters"]
        assert pred["prediction_id"] == orig["prediction_id"]
        assert pred["originally_issued_run_id"] == "run-issue"
        assert pred["features_sha256"] == orig["features_sha256"]
        expected_act = expected_actuals[pred["household_code"]]
        assert pred["actual_liters"] == pytest.approx(expected_act)
        assert pred["absolute_error_liters"] == pytest.approx(
            abs(expected_act - orig["predicted_liters"])
        )

    # Verify MAE/RMSE/WAPE and paired_18_vs_23 match independent scores() computation.
    for row in evaluated["evaluation"]["by_hour_and_method"]:
        subset = [
            p
            for p in evaluated["predictions"]
            if p["issuance_hour"] == row["issuance_hour"] and p["method"] == row["method"]
        ]
        expected_scores = scores(
            [p["actual_liters"] for p in subset],
            [p["predicted_liters"] for p in subset],
        )
        assert row["n"] == expected_scores["n"]
        assert row["mae_liters"] == pytest.approx(expected_scores["mae_liters"])
        assert row["rmse_liters"] == pytest.approx(expected_scores["rmse_liters"])
        assert row["wape"] == pytest.approx(expected_scores["wape"])

    assert len(evaluated["evaluation"]["paired_18_vs_23"]) == 3
    for pair in evaluated["evaluation"]["paired_18_vs_23"]:
        assert pair["common_n"] == len(households)
        assert pair["mae_23_minus_18_liters"] == pytest.approx(
            pair["mae_23_liters"] - pair["mae_18_liters"]
        )

    # Verify target_day=None in Delivery 3 also evaluates previously saved 2026-02-14 forecasts
    # while preserving ledger predicted_liters and issuing 2026-02-15 forecasts.
    auto_eval = evaluate_delivery_forecasts(
        hourly_dataset_path=tmp_path / "observed_volume.parquet",
        manifest=_make_manifest(),
        receipt_records=with_actuals,
        households=list(households),
        protocol_path=PROTOCOL_PATH,
        storage_root=tmp_path,
        run_id="run-auto-next",
        target_day=None,
    )
    assert auto_eval["target_day"] == "2026-02-15"
    assert auto_eval["evaluation"]["status"] == "evaluated"
    assert auto_eval["evaluation"]["evaluated_predictions_n"] == len(saved_before)
    ledger = read_json(tmp_path / "forecasts" / "f01_predictions.json")
    for entry in ledger["predictions"]:
        if entry["target_day"] == "2026-02-14":
            key = (
                entry["household_code"],
                entry["target_day"],
                entry["issuance_hour"],
                entry["method"],
            )
            assert entry["predicted_liters"] == saved_before[key]["predicted_liters"]
            assert entry["originally_issued_run_id"] == "run-issue"


def test_reconstruct_as_of_hours_supports_pulse_interval_index_and_installations():
    t0 = datetime(2026, 2, 13, 10, 0, tzinfo=ISTANBUL).astimezone(UTC)
    as_of = datetime(2026, 2, 13, 18, 0, tzinfo=ISTANBUL).astimezone(UTC)
    records = [
        # Pulse records inside hour 10:00+03
        {
            "measurement_id": 1,
            "stream_id": "s-pulse",
            "stream_code": "SP",
            "household_code": "H1",
            "event_id": "p1",
            "revision": 1,
            "kind": "pulse",
            "occurred_at": t0 + timedelta(minutes=10),
            "interval_start": None,
            "liters": Decimal("2.5"),
            "first_received_at": t0 + timedelta(minutes=12),
            "receipt_basis": "source_receipt",
        },
        {
            "measurement_id": 2,
            "stream_id": "s-pulse",
            "stream_code": "SP",
            "household_code": "H1",
            "event_id": "p2",
            "revision": 1,
            "kind": "pulse",
            "occurred_at": t0 + timedelta(minutes=45),
            "interval_start": None,
            "liters": Decimal("3.5"),
            "first_received_at": t0 + timedelta(minutes=50),
            "receipt_basis": "source_receipt",
        },
        # Index stream: baseline 100 -> 115 (delta 15), then negative reset 90 (ignored)
        {
            "measurement_id": 3,
            "stream_id": "s-idx",
            "stream_code": "SI",
            "household_code": "H1",
            "event_id": "i1",
            "revision": 1,
            "kind": "index",
            "occurred_at": t0,
            "interval_start": None,
            "liters": Decimal("100"),
            "first_received_at": t0 + timedelta(minutes=1),
            "receipt_basis": "source_receipt",
        },
        {
            "measurement_id": 4,
            "stream_id": "s-idx",
            "stream_code": "SI",
            "household_code": "H1",
            "event_id": "i2",
            "revision": 1,
            "kind": "index",
            "occurred_at": t0 + timedelta(hours=1),
            "interval_start": None,
            "liters": Decimal("115"),
            "first_received_at": t0 + timedelta(hours=1, minutes=5),
            "receipt_basis": "source_receipt",
        },
        {
            "measurement_id": 5,
            "stream_id": "s-idx",
            "stream_code": "SI",
            "household_code": "H1",
            "event_id": "i3",
            "revision": 1,
            "kind": "index",
            "occurred_at": t0 + timedelta(hours=2),
            "interval_start": None,
            "liters": Decimal("90"),
            "first_received_at": t0 + timedelta(hours=2, minutes=5),
            "receipt_basis": "source_receipt",
        },
        # Cross-bucket interval spanning 11:30 -> 12:30 (excluded)
        {
            "measurement_id": 6,
            "stream_id": "s-int",
            "stream_code": "SINT",
            "household_code": "H1",
            "event_id": "x1",
            "revision": 1,
            "kind": "interval",
            "occurred_at": t0 + timedelta(hours=2, minutes=30),
            "interval_start": t0 + timedelta(hours=1, minutes=30),
            "liters": Decimal("99"),
            "first_received_at": t0 + timedelta(hours=2, minutes=35),
            "receipt_basis": "source_receipt",
        },
        # Record received strictly AT as_of must NOT be visible (strictly before required)
        {
            "measurement_id": 7,
            "stream_id": "s-pulse",
            "stream_code": "SP",
            "household_code": "H1",
            "event_id": "p3",
            "revision": 1,
            "kind": "pulse",
            "occurred_at": t0 + timedelta(minutes=20),
            "interval_start": None,
            "liters": Decimal("50"),
            "first_received_at": as_of,
            "receipt_basis": "source_receipt",
        },
    ]
    hours, latest_received, reasons = reconstruct_as_of_hours(
        records, as_of, ISTANBUL, "source_receipt"
    )
    assert reasons == []
    assert len(hours) == 1
    assert hours[0].household == "H1"
    assert hours[0].start == t0
    assert hours[0].liters == Decimal("21.0")
    assert latest_received[("H1", t0)] == t0 + timedelta(hours=1, minutes=5)


def test_reconstruct_as_of_hours_resolves_installations_and_revisions():
    t0 = datetime(2026, 2, 13, 10, 0, tzinfo=ISTANBUL).astimezone(UTC)
    handoff = t0 + timedelta(hours=1)
    as_of = datetime(2026, 2, 13, 18, 0, tzinfo=ISTANBUL).astimezone(UTC)

    # Meter S-M1 belonged to H1 in [t0, handoff) and moved to H2 in [handoff, None).
    records = [
        {
            "measurement_id": 10,
            "stream_id": "s-m1",
            "stream_code": "S-M1",
            "household_code": "H1",
            "event_id": "ev1",
            "revision": 1,
            "kind": "interval",
            "occurred_at": handoff,
            "interval_start": t0,
            "liters": Decimal("10"),
            "first_received_at": handoff + timedelta(minutes=2),
            "receipt_basis": "source_receipt",
            "valid_from": t0,
            "valid_to": handoff,
        },
        {
            "measurement_id": 10,
            "stream_id": "s-m1",
            "stream_code": "S-M1",
            "household_code": "H2",
            "event_id": "ev1",
            "revision": 1,
            "kind": "interval",
            "occurred_at": handoff,
            "interval_start": t0,
            "liters": Decimal("10"),
            "first_received_at": handoff + timedelta(minutes=2),
            "receipt_basis": "source_receipt",
            "valid_from": handoff,
            "valid_to": None,
        },
        # Revision 2 replaces revision 1 (liters 10 -> 14) before as_of.
        {
            "measurement_id": 11,
            "stream_id": "s-m1",
            "stream_code": "S-M1",
            "household_code": "H1",
            "event_id": "ev1",
            "revision": 2,
            "kind": "interval",
            "occurred_at": handoff,
            "interval_start": t0,
            "liters": Decimal("14"),
            "first_received_at": handoff + timedelta(minutes=20),
            "receipt_basis": "source_receipt",
            "valid_from": t0,
            "valid_to": handoff,
        },
        # Next hour goes to H2.
        {
            "measurement_id": 12,
            "stream_id": "s-m1",
            "stream_code": "S-M1",
            "household_code": "H2",
            "event_id": "ev2",
            "revision": 1,
            "kind": "interval",
            "occurred_at": handoff + timedelta(hours=1),
            "interval_start": handoff,
            "liters": Decimal("7"),
            "first_received_at": handoff + timedelta(hours=1, minutes=5),
            "receipt_basis": "source_receipt",
            "valid_from": handoff,
            "valid_to": None,
        },
    ]
    hours, latest_received, reasons = reconstruct_as_of_hours(
        records, as_of, ISTANBUL, "source_receipt"
    )
    assert reasons == []
    assert [(h.household, h.start, h.liters) for h in hours] == [
        ("H1", t0, Decimal("14")),
        ("H2", handoff, Decimal("7")),
    ]
    assert latest_received[("H1", t0)] == handoff + timedelta(minutes=20)
    assert latest_received[("H2", handoff)] == handoff + timedelta(hours=1, minutes=5)


def test_insufficient_training_history_excludes_household(tmp_path: Path):
    # Only 31 complete days -> 28 lookback + 2 complete training days * 1 household = 2 < 12.
    records = _build_history_records(("H-IST-01",), date(2026, 1, 13), date(2026, 2, 12))
    records = _add_issue_day_hours(
        records, ("H-IST-01",), date(2026, 2, 13), through_local_hour_inclusive=21
    )
    report = evaluate_delivery_forecasts(
        hourly_dataset_path=tmp_path / "observed_volume.parquet",
        manifest=_make_manifest(),
        receipt_records=records,
        households=["H-IST-01"],
        protocol_path=PROTOCOL_PATH,
        storage_root=tmp_path,
        run_id="run-short-train",
    )
    assert report["status"] == "insufficient_data"
    assert report["reason_codes"] == ["insufficient_training_history"]
    assert len(report["exclusions"]) == 2
    assert all(e["reason"] == "insufficient_training_history" for e in report["exclusions"])
