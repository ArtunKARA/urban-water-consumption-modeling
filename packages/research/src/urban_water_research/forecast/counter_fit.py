"""Chronological counter fits and saved estimator bundles."""

from datetime import datetime
from itertools import product

import joblib
import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor
from threadpoolctl import threadpool_limits

from urban_water_research.counter_forecast import HISTORY, INTRADAY, METHODS, select_fit


def matrix(rows, names):
    values = np.asarray(
        [[r["f_" + k] if r["f_" + k] is not None else np.nan for k in names] for r in rows],
        dtype=float,
    )
    if np.isinf(values).any():
        raise ValueError("infinite model feature")
    return values


def _fit_method(method, training, evaluation, directory, fit_id, protocol, protocol_sha256):
    if method == METHODS[0]:
        return [r["baseline_liters"] for r in evaluation]
    names = HISTORY + (INTRADAY if method == METHODS[2] else ())
    model = HistGradientBoostingRegressor(**protocol["model"])
    model.fit(matrix(training, names), [float(r["target_point_liters"]) for r in training])
    values = model.predict(matrix(evaluation, names)).tolist()
    joblib.dump(
        {
            "estimator": model,
            "features": names,
            "fit_id": fit_id,
            "protocol_sha256": protocol_sha256,
        },
        directory / f"model-{fit_id}-{method}.joblib",
    )
    return values


def _fit_scope(group, protocol, scope, split, origin_text):
    origin = datetime.fromisoformat(origin_text)
    holdouts = protocol["holdout_households"] if scope == "holdout" else []
    training = select_fit(group, origin=origin, holdouts=holdouts)
    evaluation = [
        r
        for r in group
        if r["split"] == split and (scope == "temporal" or r["household"] in holdouts)
    ]
    if evaluation and origin >= min(r["as_of"] for r in evaluation):
        raise ValueError("fit must precede all forecast issuance times")
    if (
        not training
        or not evaluation
        or sum(float(r["target_point_liters"]) for r in training) <= 0
    ):
        raise ValueError("insufficient positive training/evaluation scope")
    return training, evaluation


def fit_counter_models(examples, protocol, directory, protocol_sha256):
    predictions, fits = [], []
    scenarios = product(
        protocol["components"], protocol["assumed_delay_minutes"], protocol["issuance_hours"]
    )
    periods = list(zip(("validation", "test"), protocol["fit_origins_utc"], strict=True))
    with threadpool_limits(limits=1):
        for component, delay, hour in scenarios:
            group = [
                r
                for r in examples
                if (r["component"], r["delay_minutes"], r["hour"]) == (component, delay, hour)
            ]
            for scope, (split, origin_text) in product(("temporal", "holdout"), periods):
                training, evaluation = _fit_scope(group, protocol, scope, split, origin_text)
                fit_id = f"{component}-d{delay}-h{hour}-{scope}-{split}"
                fits.append(
                    {
                        "fit_id": fit_id,
                        "component": component,
                        "delay_minutes": delay,
                        "hour": hour,
                        "scope": scope,
                        "split": split,
                        "origin": origin_text,
                        "rows": len(training),
                        "households": sorted({r["household"] for r in training}),
                        "latest_label_available_at": max(
                            r["label_available_at"] for r in training
                        ).isoformat(),
                    }
                )
                for method in METHODS:
                    values = _fit_method(
                        method, training, evaluation, directory, fit_id, protocol, protocol_sha256
                    )
                    for row, value in zip(evaluation, values, strict=True):
                        predictions.append(
                            {
                                **{k: v for k, v in row.items() if not k.startswith("f_")},
                                "scope": scope,
                                "method": method,
                                "fit_id": fit_id,
                                "prediction_liters": float(value),
                            }
                        )
    return predictions, fits
