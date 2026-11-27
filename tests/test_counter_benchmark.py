import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from urban_water.datasets import file_sha
from urban_water_research import counter_benchmark
from urban_water_research.counter_benchmark import METHODS, metrics, verify_run
from urban_water_research.forecast.counter_inputs import CounterInputs


@pytest.fixture
def frozen_forecast(tmp_path):
    root = Path(__file__).resolve().parents[1]
    (tmp_path / "protocol.json").write_bytes(
        (root / "research/experiments/hihaigua-utc-daily-v1.json").read_bytes()
    )
    for name in [
        "input-source-manifest.json",
        "input-litre-manifest.json",
        "metrics.json",
        "paired.json",
        "households.json",
        "exclusions.json",
        "coverage.json",
    ]:
        (tmp_path / name).write_text("{}", encoding="utf-8")
    (tmp_path / "report.md").write_text("fixture", encoding="utf-8")
    (tmp_path / "test-mae.png").write_bytes(b"not-rendered-fixture")
    as_of = datetime(2025, 10, 31, 18, tzinfo=UTC)
    example = {
        "component": "water",
        "household": "HIHAIGUA-H00",
        "target_date": date(2025, 11, 1),
        "delay_minutes": 0,
        "hour": 18,
        "as_of": as_of,
        "latest_assumed_feature_available_at": as_of - timedelta(minutes=1),
    }
    pq.write_table(pa.Table.from_pylist([example]), tmp_path / "examples.parquet")
    pq.write_table(
        pa.Table.from_pylist([{**example, "fit_id": "f", "prediction_liters": 10.0}]),
        tmp_path / "predictions.parquet",
    )
    fit = {
        "fit_id": "f",
        "scope": "holdout",
        "households": ["HIHAIGUA-H00"],
        "origin": "2025-10-31T00:00:00+00:00",
        "latest_label_available_at": "2025-10-30T00:04:00+00:00",
    }
    (tmp_path / "fits.json").write_text(json.dumps([fit]), encoding="utf-8")
    for method in METHODS[1:]:
        (tmp_path / f"model-f-{method}.joblib").write_bytes(b"not-loaded-fixture")
    manifest = {
        "schema": "urban-water.counter-forecast-run.v1",
        "status": "complete",
        "operational_readiness": False,
        "example_rows": 1,
        "prediction_rows": 1,
        "files": {p.name: file_sha(p) for p in tmp_path.iterdir()},
    }
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return tmp_path, manifest


def update(path, manifest, name, content):
    (path / name).write_text(json.dumps(content), encoding="utf-8")
    manifest["files"][name] = file_sha(path / name)
    (path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def test_frozen_run_verifies_without_executing_model_pickle(frozen_forecast):
    path, _ = frozen_forecast
    assert verify_run(path)["predictions"] == 1


@pytest.mark.parametrize(
    "changes,match",
    [
        ({"origin": "2025-11-01T00:00:00+00:00"}, "after its issuance"),
        ({"latest_label_available_at": "2025-10-31T00:00:00+00:00"}, "label available"),
        ({"households": ["HIHAIGUA-H09"]}, "held-out household"),
    ],
)
def test_rehashed_fit_metadata_still_cannot_violate_time_or_holdout(
    frozen_forecast, changes, match
):
    path, manifest = frozen_forecast
    fit = json.loads((path / "fits.json").read_text(encoding="utf-8"))[0]
    update(path, manifest, "fits.json", [{**fit, **changes}])
    with pytest.raises(ValueError, match=match):
        verify_run(path)


def test_corrupted_artifact_is_rejected(frozen_forecast):
    path, _ = frozen_forecast
    (path / "predictions.parquet").write_bytes(b"changed")
    with pytest.raises(ValueError, match="checksum"):
        verify_run(path)


def test_model_bundle_cannot_be_silently_omitted(frozen_forecast):
    path, manifest = frozen_forecast
    del manifest["files"]["model-f-history_only.joblib"]
    (path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="model bundles"):
        verify_run(path)


def test_invalidated_run_is_rejected(frozen_forecast):
    path, _ = frozen_forecast
    (path / "erratum.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="invalidation"):
        verify_run(path)


def test_missing_calendar_day_stops_benchmark_before_training(tmp_path, monkeypatch):
    pq.write_table(
        pa.table(
            {
                "stream_code": ["S1", "S1"],
                "target_date": [date(2025, 1, 1), date(2025, 1, 3)],
            }
        ),
        tmp_path / "water-daily-litres.parquet",
    )
    inventory = {
        "components": {"water": {"streams": [{"stream_code": "S1"}], "unit_review": {"unit": "m3"}}}
    }
    monkeypatch.setattr(
        counter_benchmark,
        "load_current_inputs",
        lambda _: CounterInputs(tmp_path, tmp_path, inventory),
    )

    def unexpected_fit(*args):
        pytest.fail("training started with an incomplete daily calendar")

    monkeypatch.setattr(counter_benchmark, "fit_counter_models", unexpected_fit)
    output = tmp_path / "runs"
    output.mkdir()
    pointer = output / "latest.json"
    pointer.write_bytes(b'{"directory": "previous-run"}')
    with pytest.raises(ValueError, match="missing daily target for water/S1 on 2025-01-02"):
        counter_benchmark.run_benchmark(output_root=output, result_path=None)
    assert pointer.read_bytes() == b'{"directory": "previous-run"}'


def test_unresolved_targets_remain_in_coverage_but_never_point_scores():
    rows = [
        {
            "target_status": "exact_counter",
            "target_point_liters": 0,
            "target_lower_liters": 0,
            "target_upper_liters": 0,
            "prediction_liters": 1.0,
            "baseline_used_fallback": False,
        },
        {
            "target_status": "bounded_counter",
            "target_point_liters": None,
            "target_lower_liters": 1,
            "target_upper_liters": 3,
            "prediction_liters": 2.0,
            "baseline_used_fallback": True,
        },
        {
            "target_status": "unresolved",
            "target_point_liters": None,
            "target_lower_liters": None,
            "target_upper_liters": None,
            "prediction_liters": 100.0,
            "baseline_used_fallback": False,
        },
    ]
    result = metrics(rows)
    assert result["forecast_rows"] == 3
    assert result["exact_subset"]["n"] == 1 and result["exact_subset"]["wape"] is None
    assert result["resolvable_bounds_n"] == 2
    assert result["absolute_error_lower_mean_liters"] == 0.5
    assert result["absolute_error_upper_mean_liters"] == 1.0
