from copy import deepcopy
from datetime import UTC, date, datetime, time, timedelta

import pytest
from urban_water_research.counter_audit import audit_coverage, audit_records
from urban_water_research.counter_benchmark import METHODS
from urban_water_research.counter_forecast import select_fit


@pytest.fixture
def experiment():
    protocol = {
        "components": ["water"],
        "issuance_hours": [18],
        "assumed_delay_minutes": [0],
        "validation_start": "2025-09-01",
        "test_start": "2025-11-01",
        "fit_origins_utc": ["2025-08-31T00:00:00+00:00", "2025-10-31T00:00:00+00:00"],
        "holdout_households": ["H09"],
    }
    examples = []
    for day, split in [
        (date(2025, 8, 27), "train"),
        (date(2025, 9, 1), "validation"),
        (date(2025, 10, 28), "validation"),
        (date(2025, 11, 1), "test"),
    ]:
        for home in ["H00", "H09"]:
            as_of = datetime.combine(day - timedelta(days=1), time(18), UTC)
            examples.append(
                {
                    "component": "water",
                    "household": home,
                    "target_date": day,
                    "delay_minutes": 0,
                    "hour": 18,
                    "as_of": as_of,
                    "split": split,
                    "latest_assumed_feature_available_at": as_of - timedelta(minutes=1),
                    "label_available_at": datetime.combine(day + timedelta(days=1), time(), UTC),
                    "target_status": "exact_counter",
                    "target_point_liters": 10,
                    "target_lower_liters": 10,
                    "target_upper_liters": 10,
                    "baseline_liters": 10.0,
                    "baseline_used_fallback": False,
                }
            )
    fits, predictions = [], []
    for scope in ["temporal", "holdout"]:
        for split, text in zip(["validation", "test"], protocol["fit_origins_utc"], strict=True):
            holdouts = protocol["holdout_households"] if scope == "holdout" else []
            training = select_fit(examples, origin=datetime.fromisoformat(text), holdouts=holdouts)
            fit_id = scope + "-" + split
            fits.append(
                {
                    "fit_id": fit_id,
                    "component": "water",
                    "delay_minutes": 0,
                    "hour": 18,
                    "scope": scope,
                    "split": split,
                    "origin": text,
                    "rows": len(training),
                    "households": sorted({r["household"] for r in training}),
                    "latest_label_available_at": max(
                        r["label_available_at"] for r in training
                    ).isoformat(),
                }
            )
            for r in examples:
                if r["split"] == split and (scope == "temporal" or r["household"] in holdouts):
                    predictions.extend(
                        {
                            **r,
                            "scope": scope,
                            "method": method,
                            "fit_id": fit_id,
                            "prediction_liters": 10.0,
                        }
                        for method in METHODS
                    )
    return examples, predictions, fits, protocol


def test_semantic_audit_reconstructs_all_declared_scopes(experiment):
    assert len(audit_records(*experiment)) == 4


def test_duplicate_prediction_cannot_hide_a_missing_prediction(experiment):
    examples, predictions, fits, protocol = deepcopy(experiment)
    predictions[-1] = predictions[0]
    with pytest.raises(ValueError, match="duplicate or unexpected"):
        audit_records(examples, predictions, fits, protocol)


def test_prediction_count_alone_does_not_prove_method_completeness(experiment):
    examples, predictions, fits, protocol = experiment
    with pytest.raises(ValueError, match="missing predictions"):
        audit_records(examples, predictions[:-1], fits, protocol)


def test_prediction_target_cannot_differ_from_its_example(experiment):
    examples, predictions, fits, protocol = deepcopy(experiment)
    predictions[0]["target_point_liters"] = 999
    with pytest.raises(ValueError, match="target differs"):
        audit_records(examples, predictions, fits, protocol)


def test_changed_baseline_prediction_is_detected(experiment):
    examples, predictions, fits, protocol = deepcopy(experiment)
    predictions[0]["prediction_liters"] = 999.0
    with pytest.raises(ValueError, match="baseline prediction"):
        audit_records(examples, predictions, fits, protocol)


def test_claimed_training_count_must_match_actual_selection(experiment):
    examples, predictions, fits, protocol = deepcopy(experiment)
    fits[0]["rows"] += 1
    with pytest.raises(ValueError, match="reconstructed training"):
        audit_records(examples, predictions, fits, protocol)


def test_wrong_example_split_is_detected(experiment):
    examples, predictions, fits, protocol = deepcopy(experiment)
    examples[0]["split"] = "test"
    with pytest.raises(ValueError, match="split or issuance"):
        audit_records(examples, predictions, fits, protocol)


def test_coverage_cannot_hide_an_entire_household_day():
    row = {
        "component": "water",
        "household": "H00",
        "target_date": date(2025, 11, 1),
        "delay_minutes": 0,
        "hour": 18,
        "split": "test",
        "target_status": "exact_counter",
    }
    p = {
        "start_date": "2025-11-01",
        "end_exclusive": "2025-11-02",
        "components": ["water"],
        "assumed_delay_minutes": [0],
        "issuance_hours": [18],
    }
    source = {
        "components": {"water": {"streams": [{"household_code": "H00"}, {"household_code": "H09"}]}}
    }
    with pytest.raises(ValueError, match="lost or invented"):
        audit_coverage([row], [], [], p, source)
    excluded = {**row, "household": "H09"}
    coverage = [
        {
            "component": "water",
            "household": h,
            "delay_minutes": 0,
            "hour": 18,
            "split": "test",
            "month": "2025-11",
            "candidates": 1,
            "target_exact_counter": 1,
            ("forecast_available" if h == "H00" else "insufficient_history"): 1,
        }
        for h in ["H00", "H09"]
    ]
    assert audit_coverage([row], [excluded], coverage, p, source) == 2
    # Exclusions are JSON dates while examples are Arrow date32 values.
    assert (
        audit_coverage([row], [{**excluded, "target_date": "2025-11-01"}], coverage, p, source) == 2
    )
    coverage[1]["insufficient_history"] = 0
    with pytest.raises(ValueError, match="coverage report differs"):
        audit_coverage([row], [excluded], coverage, p, source)


@pytest.fixture
def saved_models(tmp_path):
    import importlib.metadata
    import json

    import joblib
    from sklearn.ensemble import HistGradientBoostingRegressor
    from threadpoolctl import threadpool_limits
    from urban_water.sources.hihaigua_reference import sha256
    from urban_water_research.counter_benchmark import matrix
    from urban_water_research.counter_forecast import HISTORY, INTRADAY

    protocol = {
        "model": {"loss": "poisson", "max_iter": 3, "early_stopping": False, "random_state": 42}
    }
    (tmp_path / "protocol.json").write_text(json.dumps(protocol), encoding="utf-8")
    examples = [
        {
            "component": "water",
            "household": "H00",
            "target_date": date(2025, 11, i + 1),
            "delay_minutes": 0,
            "hour": 18,
            **{"f_" + name: float(i) for name in HISTORY + INTRADAY},
        }
        for i in range(8)
    ]
    predictions = []
    manifest = {
        "runtime": {
            name: importlib.metadata.version(name) for name in ["scikit-learn", "numpy", "joblib"]
        },
        "files": {},
    }
    with threadpool_limits(limits=1):
        for method in METHODS[1:]:
            names = HISTORY + (INTRADAY if method == METHODS[2] else ())
            model = HistGradientBoostingRegressor(**protocol["model"]).fit(
                matrix(examples, names), list(range(1, 9))
            )
            values = model.predict(matrix(examples, names))
            filename = f"model-f-{method}.joblib"
            joblib.dump(
                {
                    "estimator": model,
                    "features": names,
                    "fit_id": "f",
                    "protocol_sha256": sha256(tmp_path / "protocol.json"),
                },
                tmp_path / filename,
            )
            manifest["files"][filename] = sha256(tmp_path / filename)
            predictions.extend(
                {**r, "fit_id": "f", "method": method, "prediction_liters": float(v)}
                for r, v in zip(examples, values, strict=True)
            )
    return tmp_path, predictions, [{"fit_id": "f"}], protocol, manifest, {"f": examples}


def test_verified_saved_estimators_reproduce_frozen_predictions(saved_models):
    from urban_water_research.counter_audit import replay_models

    result = replay_models(*saved_models)
    assert len(result) == 2 and all(r["maximum_absolute_difference_liters"] == 0 for r in result)


def test_changed_expected_prediction_is_detected_by_replay(saved_models):
    from urban_water_research.counter_audit import replay_models

    args = list(saved_models)
    args[1] = deepcopy(args[1])
    args[1][0]["prediction_liters"] += 1
    with pytest.raises(ValueError, match="replay differs"):
        replay_models(*args)


def test_changed_feature_order_is_detected_even_after_rehash(saved_models):
    import joblib
    from urban_water.sources.hihaigua_reference import sha256
    from urban_water_research.counter_audit import replay_models

    path, _, _, _, manifest, _ = saved_models
    filename = "model-f-history_only.joblib"
    bundle = joblib.load(path / filename)
    bundle["features"] = tuple(reversed(bundle["features"]))
    joblib.dump(bundle, path / filename)
    manifest["files"][filename] = sha256(path / filename)
    with pytest.raises(ValueError, match="feature order"):
        replay_models(*saved_models)


def test_model_checksum_is_checked_before_executing_pickle(saved_models, monkeypatch):
    from urban_water_research import counter_audit

    path, *_ = saved_models
    (path / "model-f-history_only.joblib").write_bytes(b"changed")

    def forbidden(*args, **kwargs):
        pytest.fail("unverified pickle was executed")

    monkeypatch.setattr(counter_audit.joblib, "load", forbidden)
    with pytest.raises(ValueError, match="not in the verified run"):
        counter_audit.replay_models(*saved_models)
