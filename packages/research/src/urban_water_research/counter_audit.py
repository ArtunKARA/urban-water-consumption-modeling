"""Semantic and saved-model audit of a frozen forecast, without fitting models."""

import importlib.metadata
import math
from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import joblib
import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor
from threadpoolctl import threadpool_limits
from urban_water.files import file_sha
from urban_water.workspace import PROJECT_ROOT

from urban_water_research import counter_forecast as logic
from urban_water_research.counter_forecast import METHODS
from urban_water_research.forecast.artifacts import read_json
from urban_water_research.forecast.counter_fit import matrix
from urban_water_research.forecast.counter_inputs import (
    build_candidates,
    load_inputs,
    split_for_day,
)
from urban_water_research.forecast.counter_reporting import coverage_rows
from urban_water_research.forecast.counter_run import FrozenCounterRun, load_run
from urban_water_research.forecast.metrics import counter_metric_groups, paired_counter_hours


def target_day(row):
    value = row["target_date"]
    if isinstance(value, str):
        return date.fromisoformat(value)
    if type(value) is not date:
        raise ValueError("target identity requires an ISO calendar date")
    return value


def key(row):
    return (row["component"], row["household"], target_day(row), row["delay_minutes"], row["hour"])


def audit_records(examples, predictions, fits, protocol):
    indexed = {key(r): r for r in examples}
    if len(indexed) != len(examples):
        raise ValueError("duplicate example identities")
    validation, test = (date.fromisoformat(protocol[k]) for k in ("validation_start", "test_start"))
    for r in examples:
        day = target_day(r)
        split = split_for_day(day, validation, test)
        expected_time = datetime.combine(day - timedelta(days=1), time(r["hour"]), UTC)
        if r["split"] != split or r["as_of"] != expected_time:
            raise ValueError("example split or issuance differs from its calendar target")
        if r["latest_assumed_feature_available_at"] >= r["as_of"]:
            raise ValueError("unavailable feature in example")
    fit_index = {f["fit_id"]: f for f in fits}
    if len(fit_index) != len(fits):
        raise ValueError("duplicate fits")
    groups = {}
    selected, expected = {}, set()
    for f in fits:
        group_key = tuple(f[k] for k in ("component", "delay_minutes", "hour", "scope", "split"))
        if group_key in groups:
            raise ValueError("duplicate fit scope")
        groups[group_key] = f
        origin = datetime.fromisoformat(f["origin"])
        expected_origin = protocol["fit_origins_utc"][("validation", "test").index(f["split"])]
        if f["origin"] != expected_origin:
            raise ValueError("fit origin differs from protocol")
        candidates = [
            r for r in examples if all(r[k] == f[k] for k in ("component", "delay_minutes", "hour"))
        ]
        holdouts = protocol["holdout_households"] if f["scope"] == "holdout" else []
        training = logic.select_fit(candidates, origin=origin, holdouts=holdouts)
        if (
            not training
            or f["rows"] != len(training)
            or f["households"] != sorted({r["household"] for r in training})
            or datetime.fromisoformat(f["latest_label_available_at"])
            != max(r["label_available_at"] for r in training)
        ):
            raise ValueError("fit inventory does not match reconstructed training selection")
        evaluation = [
            r
            for r in candidates
            if r["split"] == f["split"] and (f["scope"] == "temporal" or r["household"] in holdouts)
        ]
        if not evaluation or any(origin >= r["as_of"] for r in evaluation):
            raise ValueError("fit cannot precede its prediction issuance")
        selected[f["fit_id"]] = evaluation
        expected.update((f["fit_id"], method, key(r)) for method in METHODS for r in evaluation)
    required_groups = {
        (c, d, h, s, part)
        for c in protocol["components"]
        for d in protocol["assumed_delay_minutes"]
        for h in protocol["issuance_hours"]
        for s in ("temporal", "holdout")
        for part in ("validation", "test")
    }
    if set(groups) != required_groups:
        raise ValueError("fit scopes do not cover the declared protocol")
    seen = set()
    for p in predictions:
        identity = (p["fit_id"], p["method"], key(p))
        if identity in seen or identity not in expected:
            raise ValueError("duplicate or unexpected prediction identity")
        seen.add(identity)
        r, f = indexed[key(p)], fit_index[p["fit_id"]]
        if any(p.get(k) != value for k, value in r.items() if not k.startswith("f_")):
            raise ValueError("prediction metadata or target differs from its example")
        if p["scope"] != f["scope"]:
            raise ValueError("prediction scope differs from its fit")
        if not math.isfinite(p["prediction_liters"]) or p["prediction_liters"] < 0:
            raise ValueError("invalid prediction value")
        if p["method"] == METHODS[0] and p["prediction_liters"] != r["baseline_liters"]:
            raise ValueError("baseline prediction differs from available historical baseline")
    if seen != expected:
        raise ValueError("missing predictions for declared eligible examples/methods")
    return selected


def replay_models(directory, predictions, fits, protocol, manifest, selected):
    # Only callers explicitly requesting replay may execute these verified local bundles.
    for name in ("scikit-learn", "numpy", "joblib"):
        if importlib.metadata.version(name) != manifest["runtime"][name]:
            raise ValueError("model replay runtime differs from frozen training runtime")
    output = []
    by_model = defaultdict(dict)
    for p in predictions:
        by_model[(p["fit_id"], p["method"])][key(p)] = p["prediction_liters"]
    with threadpool_limits(limits=1):
        for fit in fits:
            for method in METHODS[1:]:
                filename = f"model-{fit['fit_id']}-{method}.joblib"
                path = (directory / filename).resolve()
                if (
                    not path.is_relative_to(directory.resolve())
                    or filename not in manifest["files"]
                    or file_sha(path) != manifest["files"][filename]
                ):
                    raise ValueError("model bundle is not in the verified run")
                bundle = joblib.load(path)
                names = logic.HISTORY + (logic.INTRADAY if method == METHODS[2] else ())
                model = bundle["estimator"]
                if (
                    tuple(bundle["features"]) != names
                    or bundle["fit_id"] != fit["fit_id"]
                    or bundle["protocol_sha256"] != file_sha(directory / "protocol.json")
                    or not isinstance(model, HistGradientBoostingRegressor)
                    or model.n_features_in_ != len(names)
                    or any(model.get_params().get(k) != v for k, v in protocol["model"].items())
                ):
                    raise ValueError(
                        "model bundle feature order, parameters or fit linkage differs"
                    )
                rows = selected[fit["fit_id"]]
                actual = model.predict(matrix(rows, names))
                expected = np.asarray([by_model[(fit["fit_id"], method)][key(r)] for r in rows])
                maximum = float(np.max(np.abs(actual - expected)))
                if not np.isfinite(actual).all() or maximum > 1e-10:
                    raise ValueError("saved model replay differs from frozen predictions")
                output.append(
                    {
                        "fit_id": fit["fit_id"],
                        "method": method,
                        "rows": len(rows),
                        "maximum_absolute_difference_liters": maximum,
                    }
                )
    return output


def audit_coverage(examples, exclusions, coverage, protocol, source_manifest):
    indexed = {key(r) for r in examples}
    excluded = {key(r) for r in exclusions}
    if len(excluded) != len(exclusions) or indexed & excluded:
        raise ValueError("duplicate or overlapping forecast exclusions")
    expected = set()
    start, end = (date.fromisoformat(protocol[k]) for k in ("start_date", "end_exclusive"))
    for component in protocol["components"]:
        for stream in source_manifest["components"][component]["streams"]:
            day = start
            while day < end:
                expected.update(
                    (component, stream["household_code"], day, d, h)
                    for d in protocol["assumed_delay_minutes"]
                    for h in protocol["issuance_hours"]
                )
                day += timedelta(days=1)
    if indexed | excluded != expected:
        raise ValueError("forecast candidates lost or invented relative to source inventory")
    rebuilt = coverage_rows(examples, exclusions)
    if rebuilt != coverage:
        raise ValueError("coverage report differs from actual candidates and exclusions")
    return len(expected)


def rebuild_features(run: FrozenCounterRun, exclusions):
    prepared = (PROJECT_ROOT / run.manifest["input_source_directory"]).resolve()
    litres = (PROJECT_ROOT / run.manifest["input_litre_directory"]).resolve()
    if not prepared.is_relative_to(PROJECT_ROOT) or not litres.is_relative_to(PROJECT_ROOT):
        raise ValueError("source input escapes the research workspace")
    files = run.manifest["files"]
    inputs = load_inputs(
        prepared,
        litres,
        source_digest=files["input-source-manifest.json"],
        litre_digest=files["input-litre-manifest.json"],
    )
    examples, excluded = build_candidates(inputs, run.protocol)
    if examples != run.examples:
        raise ValueError("recomputed features differ from frozen source examples")
    frozen_exclusions = [{**row, "target_date": target_day(row)} for row in exclusions]
    if excluded != frozen_exclusions:
        raise ValueError("feature rebuild changed forecast exclusions")
    return {
        "matched_examples": len(examples),
        "matched_exclusions": len(excluded),
        "candidates": len(examples) + len(excluded),
        "source_units_explicit": True,
    }


def audit_loaded_run(run: FrozenCounterRun, *, replay=False, rebuild=False):
    """Check research semantics using the already verified, loaded tables."""
    directory = run.directory
    selected = audit_records(run.examples, run.predictions, run.fits, run.protocol)
    exclusions = read_json(directory / "exclusions.json")
    candidates = audit_coverage(
        run.examples,
        exclusions,
        read_json(directory / "coverage.json"),
        run.protocol,
        read_json(directory / "input-source-manifest.json"),
    )
    for name, value in (
        ("metrics.json", counter_metric_groups(run.predictions)),
        ("households.json", counter_metric_groups(run.predictions, household=True)),
        ("paired.json", paired_counter_hours(run.predictions)),
    ):
        if read_json(directory / name) != value:
            raise ValueError(f"{name} does not match recomputed forecast metrics")
    feature_rebuild = rebuild_features(run, exclusions) if rebuild else None
    models = (
        replay_models(directory, run.predictions, run.fits, run.protocol, run.manifest, selected)
        if replay
        else []
    )
    return {
        **run.summary(),
        "semantic_audit_passed": True,
        "coverage_candidates": candidates,
        "reports_recomputed": 3,
        "models_replayed": len(models),
        "model_replay": models,
        "feature_rebuild": feature_rebuild,
    }


def audit_run(directory: Path, *, replay=False, rebuild=False):
    return audit_loaded_run(load_run(Path(directory)), replay=replay, rebuild=rebuild)
