"""Fit the Aalborg chronological folds and emit prediction records."""

import math
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import joblib
import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor
from threadpoolctl import threadpool_limits

from urban_water_research.daily_data import HISTORY_FEATURES, INTRADAY_FEATURES, select_training

METHODS = ("seasonal_naive", "history_only", "history_plus_intraday")


def _matrix(rows, names):
    result = np.asarray([[r.features[name] for name in names] for r in rows], dtype=np.float64)
    if not np.isfinite(result).all():
        raise ValueError("training/prediction feature matrix is not finite")
    return result


def fit_daily_models(examples, config, directory):
    predictions, folds = [], []
    zone = ZoneInfo(config.timezone)
    periods = [("validation", config.split.validation_start, config.split.test_start)]
    dates = [*config.split.test_refit_dates, config.split.end_exclusive]
    periods += [("test", start, stop) for start, stop in zip(dates[:-1], dates[1:], strict=True)]
    heldout = set(config.split.holdout_households)
    with threadpool_limits(limits=1):
        for scope in ("temporal", "household_holdout"):
            for hour in config.issuance_hours:
                for split, start, stop in periods:
                    origin = (
                        datetime.combine(start - timedelta(days=1), datetime.min.time(), zone)
                        .replace(hour=hour)
                        .astimezone(UTC)
                    )
                    training, purged = select_training(
                        examples,
                        origin=origin,
                        issuance_hour=hour,
                        held_out=heldout if scope == "household_holdout" else set(),
                    )
                    evaluation = [
                        r
                        for r in examples
                        if r.issuance_hour == hour
                        and start <= r.target_day < stop
                        and (scope == "temporal" or r.household in heldout)
                    ]
                    if not evaluation:
                        raise ValueError("evaluation fold is empty")
                    if scope == "household_holdout" and any(
                        r.household in heldout for r in training
                    ):
                        raise ValueError("held-out household entered model fitting")
                    fold_id = f"{scope}-{hour}-{start.isoformat()}"
                    folds.append(
                        {
                            "fold_id": fold_id,
                            "scope": scope,
                            "issuance_hour": hour,
                            "split": split,
                            "origin": origin.isoformat(),
                            "target_start": start,
                            "target_end_exclusive": stop,
                            "training_n": len(training),
                            "evaluation_n": len(evaluation),
                            "purged_label_n": len(purged),
                            "latest_training_label_available_at": max(
                                r.label_available_at for r in training
                            ),
                            "training_households": sorted({r.household for r in training}),
                            "training_keys": [r.key for r in training],
                            "evaluation_keys": [r.key for r in evaluation],
                            "purged_keys": [r.key for r in purged],
                        }
                    )
                    targets = np.asarray([float(r.target_liters) for r in training])
                    if not np.isfinite(targets).all() or (targets < 0).any() or targets.sum() <= 0:
                        raise ValueError("insufficient nonnegative Poisson training signal")
                    for method in METHODS:
                        if method == "seasonal_naive":
                            values = [float(r.seasonal_naive) for r in evaluation]
                            model_key = None
                        else:
                            names = HISTORY_FEATURES + (
                                INTRADAY_FEATURES if method == "history_plus_intraday" else ()
                            )
                            model = HistGradientBoostingRegressor(
                                **config.model.model_dump(), categorical_features=None
                            )
                            model.fit(_matrix(training, names), targets)
                            values = model.predict(_matrix(evaluation, names)).tolist()
                            model_path = directory / "models" / f"{fold_id}-{method}.joblib"
                            model_path.parent.mkdir(parents=True, exist_ok=True)
                            joblib.dump(
                                {
                                    "model": model,
                                    "feature_names": names,
                                    "origin": origin.isoformat(),
                                },
                                model_path,
                                compress=3,
                            )
                            model_key = model_path.relative_to(directory).as_posix()
                        for row, value in zip(evaluation, values, strict=True):
                            if not math.isfinite(value) or value < 0:
                                raise ValueError("model returned an invalid point forecast")
                            predictions.append(
                                {
                                    "scope": scope,
                                    "issuance_hour": hour,
                                    "split": split,
                                    "fold_id": fold_id,
                                    "method": method,
                                    "household": row.household,
                                    "target_day": row.target_day.isoformat(),
                                    "as_of": row.as_of.isoformat(),
                                    "actual_liters": float(row.target_liters),
                                    "predicted_liters": value,
                                    "absolute_error_liters": abs(float(row.target_liters) - value),
                                    "model_key": model_key,
                                }
                            )
    return predictions, folds
