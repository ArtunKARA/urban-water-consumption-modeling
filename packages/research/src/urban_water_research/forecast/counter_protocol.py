"""Configuration and fixed method names for the UTC counter experiment."""

import json
from datetime import UTC, date, datetime, time, timedelta

METHODS = ("weekly_with_history_fallback", "history_only", "history_plus_intraday")


def validate_delay(delay):
    if type(delay) is not int or delay < 0:
        raise ValueError("assumed delay must be nonnegative integer minutes")


def load_protocol(path):
    p = json.loads(path.read_text(encoding="utf-8"))
    if (
        p.get("schema") != "urban-water.counter-forecast-protocol.v1"
        or p.get("offline_reference_training_allowed") is not True
        or p.get("timezone") != "UTC"
        or p.get("components") != ["water", "hotWater"]
        or p.get("issuance_hours") != [18, 23]
        or p.get("assumed_delay_minutes") != [0, 15]
    ):
        raise ValueError("unsupported or unapproved offline UTC protocol")
    if not 1 <= p["minimum_exact_history_days"] <= p["lookback_days"] <= 365:
        raise ValueError("invalid historical window")
    if any(type(p[k]) is not int for k in ("minimum_exact_history_days", "lookback_days")):
        raise ValueError("historical window counts must be integers")
    for delay in p["assumed_delay_minutes"]:
        validate_delay(delay)
    if p["model"].get("early_stopping") is not False or p["model"].get("loss") != "poisson":
        raise ValueError("declare Poisson with no hidden random early-stopping validation")
    dates = [
        date.fromisoformat(p[k])
        for k in ("start_date", "validation_start", "test_start", "end_exclusive")
    ]
    if dates != sorted(set(dates)):
        raise ValueError("invalid chronological splits")
    expected_origins = [
        datetime.combine(d - timedelta(days=1), time(), UTC).isoformat() for d in dates[1:3]
    ]
    if p["fit_origins_utc"] != expected_origins:
        raise ValueError("fit origins must precede the first previous-evening issuance")
    return p
