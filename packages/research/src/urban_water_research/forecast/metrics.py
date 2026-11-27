"""Point errors and report tables; no training or storage dependencies."""

import math
from collections import Counter, defaultdict


def scores(actual, predicted):
    if len(actual) != len(predicted) or not actual:
        raise ValueError("metrics require matching nonempty samples")
    if any(not math.isfinite(v) or v < 0 for v in [*actual, *predicted]):
        raise ValueError("metrics require finite nonnegative point forecasts/targets")
    errors = [abs(a - p) for a, p in zip(actual, predicted, strict=True)]
    denominator = sum(abs(a) for a in actual)
    return {
        "n": len(actual),
        "mae_liters": sum(errors) / len(errors),
        "rmse_liters": math.sqrt(sum(e * e for e in errors) / len(errors)),
        "wape": sum(errors) / denominator if denominator else None,
        "wape_status": "defined" if denominator else "zero_target_denominator",
        "interval_coverage": None,
        "interval_status": "point_forecasts_only",
    }


def metric_tables(predictions):
    pooled, by_household, by_fold = defaultdict(list), defaultdict(list), defaultdict(list)
    for row in predictions:
        key = (row["scope"], row["issuance_hour"], row["split"], row["method"])
        pooled[key].append(row)
        by_household[(*key, row["household"])].append(row)
        by_fold[(*key, row["fold_id"])].append(row)

    def table(groups, extra=None):
        result = []
        for key, rows in sorted(groups.items()):
            scope, hour, split, method, *_ = key
            item = {
                "scope": scope,
                "issuance_hour": hour,
                "split": split,
                "method": method,
                **scores([r["actual_liters"] for r in rows], [r["predicted_liters"] for r in rows]),
            }
            if extra:
                item[extra] = key[-1]
            result.append(item)
        return result

    return {
        "pooled": table(pooled),
        "households": table(by_household, "household"),
        "folds": table(by_fold, "fold_id"),
    }


def paired_tables(predictions):
    grouped = defaultdict(lambda: defaultdict(dict))
    for row in predictions:
        key = (row["scope"], row["split"], row["method"])
        pair = (row["household"], row["target_day"])
        if pair in grouped[key][row["issuance_hour"]]:
            raise ValueError("duplicate paired forecast for a household/target day")
        grouped[key][row["issuance_hour"]][pair] = row
    result = []
    for (scope, split, method), by_hour in sorted(grouped.items()):
        a, b = by_hour[18], by_hour[23]
        common = sorted(set(a) & set(b))
        if not common:
            raise ValueError("no common target household-days for paired comparison")
        actual = [a[key]["actual_liters"] for key in common]
        if any(a[key]["actual_liters"] != b[key]["actual_liters"] for key in common):
            raise ValueError("paired issuance targets differ")
        early = scores(actual, [a[key]["predicted_liters"] for key in common])
        late = scores(actual, [b[key]["predicted_liters"] for key in common])
        result.append(
            {
                "scope": scope,
                "split": split,
                "method": method,
                "common_n": len(common),
                "unmatched_18": len(a) - len(common),
                "unmatched_23": len(b) - len(common),
                "mae_18_liters": early["mae_liters"],
                "mae_23_liters": late["mae_liters"],
                "mae_23_minus_18_liters": late["mae_liters"] - early["mae_liters"],
                "inference": "descriptive paired difference; no population significance claim",
            }
        )
    return result


def counter_metrics(rows):
    exact = [r for r in rows if r["target_status"] == "exact_counter"]
    bounded = [r for r in rows if r["target_lower_liters"] is not None]
    result = {
        "forecast_rows": len(rows),
        "baseline_fallback_rows": sum(r["baseline_used_fallback"] for r in rows),
        "target_status_counts": dict(Counter(r["target_status"] for r in rows)),
        "exact_subset": scores(
            [float(r["target_point_liters"]) for r in exact],
            [r["prediction_liters"] for r in exact],
        )
        if exact
        else None,
        "resolvable_bounds_n": len(bounded),
        "absolute_error_lower_mean_liters": None,
        "absolute_error_upper_mean_liters": None,
        "interpretation": (
            "Recorded-target error envelopes, "
            "not prediction intervals or physical calibration bounds"
        ),
    }
    if bounded:
        errors = [
            bounded_errors(
                float(r["target_lower_liters"]),
                float(r["target_upper_liters"]),
                r["prediction_liters"],
            )
            for r in bounded
        ]
        result["absolute_error_lower_mean_liters"] = sum(e[0] for e in errors) / len(errors)
        result["absolute_error_upper_mean_liters"] = sum(e[1] for e in errors) / len(errors)
    return result


def counter_metric_groups(rows, *, household=False):
    grouped = defaultdict(list)
    keys = ["component", "delay_minutes", "hour", "scope", "split", "method"]
    if household:
        keys.append("household")
    for r in rows:
        grouped[tuple(r[k] for k in keys)].append(r)
    return [
        {**dict(zip(keys, key, strict=True)), **counter_metrics(items)}
        for key, items in sorted(grouped.items())
    ]


def paired_counter_hours(rows):
    groups = defaultdict(lambda: {18: {}, 23: {}})
    for r in rows:
        key = tuple(r[k] for k in ("component", "delay_minutes", "scope", "split", "method"))
        identity = (r["household"], r["target_date"])
        if identity in groups[key][r["hour"]]:
            raise ValueError("duplicate paired forecast")
        groups[key][r["hour"]][identity] = r
    result = []
    for key, hours in sorted(groups.items()):
        common = sorted(set(hours[18]) & set(hours[23]))
        a, b = [hours[18][k] for k in common], [hours[23][k] for k in common]
        if any(
            x["target_point_liters"] != y["target_point_liters"]
            or x["target_status"] != y["target_status"]
            for x, y in zip(a, b, strict=True)
        ):
            raise ValueError("paired target identity changed")
        result.append(
            {
                **dict(
                    zip(
                        ("component", "delay_minutes", "scope", "split", "method"), key, strict=True
                    )
                ),
                "common_forecast_rows": len(common),
                "unmatched18": len(hours[18]) - len(common),
                "unmatched23": len(hours[23]) - len(common),
                "hour18": counter_metrics(a),
                "hour23": counter_metrics(b),
            }
        )
    return result


def bounded_errors(lower, upper, prediction):
    if any(not math.isfinite(float(v)) for v in (lower, upper, prediction)):
        raise ValueError("error envelopes require finite values")
    if lower < 0 or upper < lower or prediction < 0:
        raise ValueError("invalid consumption bounds or prediction")
    return max(lower - prediction, prediction - upper, 0), max(
        abs(prediction - lower), abs(prediction - upper)
    )
