"""Receipt-traced as-of daily F01 forecasting for field and synthetic deliveries."""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import math
import tomllib
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sklearn.ensemble import HistGradientBoostingRegressor
from threadpoolctl import threadpool_limits
from urban_water.calendar import civil_day_start
from urban_water.files import file_sha

from urban_water_research.daily_data import (
    HISTORY_FEATURES,
    INTRADAY_FEATURES,
    Day,
    Hour,
    ModelConfig,
    day_grid,
    group_days,
)
from urban_water_research.forecast.artifacts import read_json, write_json
from urban_water_research.forecast.daily_fit import METHODS
from urban_water_research.forecast.metrics import scores

LEDGER_FORMAT = "urban-water.f01-prediction-ledger.v1"
INSUFFICIENT_RECEIPT_REASON = "insufficient_receipt_trace"


class FieldExperimentConfig(BaseModel):
    """Protocol specification for Istanbul field/synthetic delivery F01 runs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    experiment_id: str = Field(pattern=r"^[a-z0-9-]+$")
    model_flow: Literal["F01"]
    scope: str
    timezone: str
    issuance_hours: tuple[int, ...]
    lookback_days: Literal[28]
    availability_delay_minutes: Literal[0]
    availability_rule: Literal["provenance_received_at_strictly_before_issuance"]
    receipt_basis: Literal["source_receipt"]
    value_semantics: Literal["as_delivered"]
    min_training_examples: int = Field(ge=1)
    seed: int
    model: ModelConfig

    @model_validator(mode="after")
    def validate_clocks(self) -> FieldExperimentConfig:
        try:
            ZoneInfo(self.timezone)
        except Exception as exc:
            raise ValueError(f"invalid timezone: {self.timezone}") from exc
        if self.issuance_hours != (18, 23):
            raise ValueError(
                "field v1 evaluates the predeclared paired 18:00 and 23:00 experiments"
            )
        return self


def load_field_config(path: Path) -> FieldExperimentConfig:
    """Load and validate a field F01 TOML protocol file."""
    with Path(path).open("rb") as incoming:
        return FieldExperimentConfig.model_validate(tomllib.load(incoming))


@dataclass(frozen=True)
class _ParsedRecord:
    stream_key: str
    household_code: str | None
    event_id: str
    revision: int
    kind: str
    occurred_at: datetime
    interval_start: datetime | None
    liters: Decimal
    first_received_at: datetime | None
    receipt_basis: str | None
    valid_from: datetime | None
    valid_to: datetime | None


def _to_utc(value: datetime | str) -> datetime:
    dt = datetime.fromisoformat(value) if isinstance(value, str) else value
    if not isinstance(dt, datetime) or dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("timestamp must be timezone-aware")
    return dt.astimezone(UTC)


def _to_decimal(value: Decimal | int | float | str) -> Decimal:
    dec = value if isinstance(value, Decimal) else Decimal(str(value))
    if not dec.is_finite():
        raise ValueError("measurement liters must be finite")
    return dec


def _parse_receipt_record(rec: dict) -> _ParsedRecord:
    kind = rec["kind"]
    if kind not in {"pulse", "interval", "index"}:
        raise ValueError(f"unsupported measurement kind: {kind!r}")
    occurred_at = _to_utc(rec["occurred_at"])
    interval_start = (
        _to_utc(rec["interval_start"]) if rec.get("interval_start") is not None else None
    )
    if kind == "interval":
        if interval_start is None or interval_start >= occurred_at:
            raise ValueError("interval measurement requires interval_start < occurred_at")
    elif interval_start is not None:
        raise ValueError("only interval measurements may carry interval_start")
    liters = _to_decimal(rec["liters"])
    if liters < 0:
        raise ValueError("measurement liters must be nonnegative")
    first_received_raw = rec.get("first_received_at")
    first_received_at = _to_utc(first_received_raw) if first_received_raw is not None else None
    valid_from = _to_utc(rec["valid_from"]) if rec.get("valid_from") is not None else None
    valid_to = _to_utc(rec["valid_to"]) if rec.get("valid_to") is not None else None
    raw_stream = rec.get("stream_id")
    stream_key = str(raw_stream) if raw_stream is not None else str(rec["stream_code"])
    return _ParsedRecord(
        stream_key=stream_key,
        household_code=rec.get("household_code"),
        event_id=str(rec["event_id"]),
        revision=int(rec["revision"]),
        kind=kind,
        occurred_at=occurred_at,
        interval_start=interval_start,
        liters=liters,
        first_received_at=first_received_at,
        receipt_basis=rec.get("receipt_basis"),
        valid_from=valid_from,
        valid_to=valid_to,
    )


def _installation_matches(
    record: _ParsedRecord, instant: datetime, end: datetime, has_interval: bool
) -> bool:
    if record.valid_from is not None and instant < record.valid_from:
        return False
    if record.valid_to is not None:
        if has_interval:
            return end <= record.valid_to
        return end < record.valid_to
    return True


def _select_highest_revisions(visible: list[_ParsedRecord]) -> list[list[_ParsedRecord]]:
    """Group visible records by (stream_key, event_id) and keep only the highest revision."""
    by_event: dict[tuple[str, str], list[_ParsedRecord]] = defaultdict(list)
    for rec in visible:
        by_event[(rec.stream_key, rec.event_id)].append(rec)

    selected_events: list[list[_ParsedRecord]] = []
    for key in sorted(by_event):
        candidates = by_event[key]
        max_revision = max(c.revision for c in candidates)
        at_max = [c for c in candidates if c.revision == max_revision]
        # Collapse duplicate provenance rows for the same installation while preserving
        # separate installation candidates if a meter moved between households.
        deduped: dict[tuple[str | None, datetime | None, datetime | None], _ParsedRecord] = {}
        for item in at_max:
            inst_key = (item.household_code, item.valid_from, item.valid_to)
            existing = deduped.get(inst_key)
            if existing is None:
                deduped[inst_key] = item
                continue
            if existing.liters != item.liters or existing.occurred_at != item.occurred_at:
                raise ValueError("conflicting content for same event revision")
            if item.first_received_at is not None and (
                existing.first_received_at is None
                or item.first_received_at < existing.first_received_at
            ):
                deduped[inst_key] = item
        selected_events.append(list(deduped.values()))
    selected_events.sort(
        key=lambda group: (group[0].stream_key, group[0].occurred_at, group[0].event_id)
    )
    return selected_events


def _accumulate_hourly_buckets(
    selected_events: list[list[_ParsedRecord]],
) -> tuple[list[Hour], dict[tuple[str, datetime], datetime]]:
    """Convert resolved effective measurements into canonical UTC hourly buckets."""
    bucket_totals: dict[tuple[str, datetime], Decimal] = defaultdict(lambda: Decimal(0))
    latest_received: dict[tuple[str, datetime], datetime] = {}
    previous_index: dict[str, tuple[datetime, Decimal, datetime]] = {}

    for group in selected_events:
        rep = group[0]
        assert rep.first_received_at is not None
        end = rep.occurred_at
        start = rep.interval_start
        volume = rep.liters
        rec_received = rep.first_received_at

        if rep.kind == "index":
            prior = previous_index.get(rep.stream_key)
            previous_index[rep.stream_key] = (rep.occurred_at, rep.liters, rec_received)
            if prior is None:
                continue
            prior_end, prior_liters, prior_received = prior
            start = prior_end
            volume = rep.liters - prior_liters
            rec_received = max(rec_received, prior_received)
            if volume < 0:
                continue

        has_interval = start is not None
        instant = start if start is not None else end
        matching = [
            item
            for item in group
            if item.household_code is not None
            and _installation_matches(item, instant, end, has_interval)
        ]
        if len(matching) != 1:
            continue
        chosen = matching[0]
        assert chosen.household_code is not None
        assert chosen.first_received_at is not None
        item_received = rec_received if rep.kind == "index" else chosen.first_received_at

        bucket_start = instant.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
        bucket_end = bucket_start + timedelta(hours=1)
        if has_interval and end > bucket_end:
            continue

        key = (chosen.household_code, bucket_start)
        bucket_totals[key] += volume
        prev_received = latest_received.get(key)
        latest_received[key] = (
            item_received if prev_received is None else max(prev_received, item_received)
        )

    hours = [
        Hour(household, start, start + timedelta(hours=1), total)
        for (household, start), total in sorted(bucket_totals.items())
    ]
    return hours, latest_received


def _reconstruct_hours_internal(
    receipt_records: list[dict],
    as_of: datetime | None,
    zone: ZoneInfo,
    required_receipt_basis: str,
) -> tuple[list[Hour], dict[tuple[str, datetime], datetime], list[str], set[str], bool]:
    """Reconstruct UTC hourly volumes visible at `as_of` (or all current if `as_of is None`)."""
    del zone  # Hourly buckets are canonical UTC instants; civil grouping uses zone later.
    as_of_utc = _to_utc(as_of) if as_of is not None else None
    parsed = [_parse_receipt_record(rec) for rec in receipt_records]

    reasons_set: set[str] = set()
    bad_households: set[str] = set()
    global_bad_receipt = False
    visible: list[_ParsedRecord] = []

    for rec in parsed:
        is_relevant = (
            True
            if as_of_utc is None
            else (
                rec.occurred_at <= as_of_utc
                or (rec.first_received_at is not None and rec.first_received_at < as_of_utc)
            )
        )
        if is_relevant and (
            rec.first_received_at is None or rec.receipt_basis != required_receipt_basis
        ):
            reasons_set.add(INSUFFICIENT_RECEIPT_REASON)
            if rec.household_code is None:
                global_bad_receipt = True
            else:
                bad_households.add(rec.household_code)
            continue

        if rec.first_received_at is None or rec.receipt_basis != required_receipt_basis:
            continue
        if as_of_utc is not None and not (
            rec.first_received_at < as_of_utc and rec.occurred_at <= as_of_utc
        ):
            continue
        visible.append(rec)

    selected = _select_highest_revisions(visible)
    hours, latest_received = _accumulate_hourly_buckets(selected)
    return hours, latest_received, sorted(reasons_set), bad_households, global_bad_receipt


def reconstruct_as_of_hours(
    receipt_records: list[dict],
    as_of: datetime,
    zone: ZoneInfo,
    required_receipt_basis: str = "source_receipt",
) -> tuple[list[Hour], dict[tuple[str, datetime], datetime], list[str]]:
    """Reconstruct receipt-traced hourly volumes visible strictly before `as_of`."""
    hours, latest_received, reasons, _, _ = _reconstruct_hours_internal(
        receipt_records, as_of, zone, required_receipt_basis
    )
    return hours, latest_received, reasons


def _issuance_instant(issue_day: date, issuance_hour: int, zone: ZoneInfo) -> datetime:
    return datetime.combine(issue_day, time.min, zone).replace(hour=issuance_hour).astimezone(UTC)


def _hour_available_at(
    hour: Hour, latest_received: dict[tuple[str, datetime], datetime]
) -> datetime:
    start_utc = hour.start.astimezone(UTC)
    received = latest_received[(hour.household, start_utc)]
    return max(hour.end.astimezone(UTC), received)


def _day_available_at(
    day_obj: Day, latest_received: dict[tuple[str, datetime], datetime]
) -> datetime:
    return max(
        (_hour_available_at(hour, latest_received) for hour in day_obj.hours),
        default=day_obj.end.astimezone(UTC),
    )


def _compute_field_features(
    history: list[Day],
    available: list[Hour],
    week7: Decimal,
    week14: Decimal,
    target_day: date,
    issue_day: date,
    as_of: datetime,
    zone: ZoneInfo,
) -> dict[str, float]:
    values = [float(d.liters) for d in history]
    recent = values[:7]
    mean7 = sum(recent) / 7
    elapsed = (as_of - civil_day_start(issue_day, zone)).total_seconds() / 3600
    target_day_hours = (
        civil_day_start(target_day + timedelta(days=1), zone) - civil_day_start(target_day, zone)
    ).total_seconds() / 3600
    return {
        "last_complete_day_liters": values[0],
        "weekly_lag_7_liters": float(week7),
        "weekly_lag_14_liters": float(week14),
        "last7_mean_liters": mean7,
        "last7_std_liters": math.sqrt(sum((v - mean7) ** 2 for v in recent) / 7),
        "last28_mean_liters": sum(values) / 28,
        "last28_zero_fraction": sum(v == 0 for v in values) / 28,
        "target_day_of_week": float(target_day.weekday()),
        "target_month": float(target_day.month),
        "target_year_sin": math.sin(2 * math.pi * target_day.timetuple().tm_yday / 366),
        "target_year_cos": math.cos(2 * math.pi * target_day.timetuple().tm_yday / 366),
        "target_day_hours": target_day_hours,
        "intraday_observed_liters": float(sum((h.liters for h in available), Decimal(0))),
        "intraday_available_hours": float(len(available)),
        "intraday_elapsed_hours": elapsed,
        "intraday_available_fraction": len(available) / elapsed,
    }


def _canonical_features_sha(features: dict[str, float]) -> str:
    payload = json.dumps(features, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _model_version(config: FieldExperimentConfig) -> str:
    sklearn_version = importlib.metadata.version("scikit-learn")
    return f"hist-gradient-boosting-{config.model.loss}/sklearn-{sklearn_version}"


def _history_and_intraday(
    days: dict[tuple[str, date], Day],
    household: str,
    issue_day: date,
    as_of: datetime,
    lookback_days: int,
    zone: ZoneInfo,
) -> tuple[list[Day | None], list[datetime], dict[datetime, Hour]]:
    history = [
        days.get((household, issue_day - timedelta(days=i))) for i in range(1, lookback_days + 1)
    ]
    available_grid = [s for s in day_grid(issue_day, zone) if s + timedelta(hours=1) < as_of]
    observed_issue = days.get((household, issue_day))
    by_start = (
        {hr.start.astimezone(UTC): hr for hr in observed_issue.hours} if observed_issue else {}
    )
    return history, available_grid, by_start


def _build_training_examples(
    days: dict[tuple[str, date], Day],
    latest_received: dict[tuple[str, datetime], datetime],
    forecast_target_day: date,
    issuance_hour: int,
    as_of: datetime,
    config: FieldExperimentConfig,
    zone: ZoneInfo,
) -> tuple[list[dict], int]:
    training: list[dict] = []
    purged_n = 0
    seen_issue_candidates: set[tuple[str, date]] = set()

    for household, d in sorted(days):
        if d >= forecast_target_day:
            continue
        target_obj = days[(household, d)]
        if not target_obj.complete:
            continue
        d_issue_day = d - timedelta(days=1)
        d_as_of = _issuance_instant(d_issue_day, issuance_hour, zone)
        history, available_grid, by_start = _history_and_intraday(
            days, household, d_issue_day, d_as_of, config.lookback_days, zone
        )
        if any(item is None or not item.complete for item in history):
            continue
        if not available_grid or not set(available_grid) <= set(by_start):
            continue
        seen_issue_candidates.add((household, d))
        label_available_at = _day_available_at(target_obj, latest_received)
        if label_available_at >= as_of:
            purged_n += 1
            continue
        complete_history = [item for item in history if item is not None]
        available = [by_start[s] for s in available_grid]
        week7 = days[(household, d - timedelta(days=7))].liters
        week14 = days[(household, d - timedelta(days=14))].liters
        features = _compute_field_features(
            complete_history, available, week7, week14, d, d_issue_day, d_as_of, zone
        )
        if not all(math.isfinite(v) for v in features.values()):
            continue
        training.append(
            {
                "household": household,
                "target_day": d,
                "target_liters": target_obj.liters,
                "features": features,
            }
        )

    # Also count issue_day candidates whose labels cannot yet be known before as_of.
    issue_day = forecast_target_day - timedelta(days=1)
    d_issue_day = issue_day - timedelta(days=1)
    d_as_of = _issuance_instant(d_issue_day, issuance_hour, zone)
    all_households = sorted({hh for hh, _ in days})
    for household in all_households:
        if (household, issue_day) in seen_issue_candidates:
            continue
        history, available_grid, by_start = _history_and_intraday(
            days, household, d_issue_day, d_as_of, config.lookback_days, zone
        )
        if any(item is None or not item.complete for item in history):
            continue
        if available_grid and set(available_grid) <= set(by_start):
            purged_n += 1

    return training, purged_n


def _assess_target_household(
    household: str,
    forecast_target_day: date,
    issuance_hour: int,
    as_of: datetime,
    days: dict[tuple[str, date], Day],
    latest_received: dict[tuple[str, datetime], datetime],
    bad_households: set[str],
    global_bad_receipt: bool,
    training: list[dict],
    config: FieldExperimentConfig,
    zone: ZoneInfo,
) -> tuple[dict | None, dict | None]:
    target_day_str = forecast_target_day.isoformat()
    if global_bad_receipt or household in bad_households:
        return None, {
            "household_code": household,
            "target_day": target_day_str,
            "issuance_hour": issuance_hour,
            "reason": INSUFFICIENT_RECEIPT_REASON,
            "detail": f"missing first_received_at or receipt_basis != {config.receipt_basis}",
        }

    issue_day = forecast_target_day - timedelta(days=1)
    history, available_grid, by_start = _history_and_intraday(
        days, household, issue_day, as_of, config.lookback_days, zone
    )
    complete_history_days = sum(1 for item in history if item is not None and item.complete)
    if complete_history_days < config.lookback_days:
        return None, {
            "household_code": household,
            "target_day": target_day_str,
            "issuance_hour": issuance_hour,
            "reason": "history_grid_incomplete",
            "detail": (
                f"available_complete_history_days={complete_history_days}, "
                f"required_lookback_days={config.lookback_days}"
            ),
        }

    complete_history = [item for item in history if item is not None]
    if any(_day_available_at(item, latest_received) >= as_of for item in complete_history):
        return None, {
            "household_code": household,
            "target_day": target_day_str,
            "issuance_hour": issuance_hour,
            "reason": "history_not_available_before_issuance",
            "detail": "lookback day receipt timestamp is not strictly before issuance as_of",
        }

    present_intraday = len(set(available_grid) & set(by_start))
    if not available_grid or not set(available_grid) <= set(by_start):
        return None, {
            "household_code": household,
            "target_day": target_day_str,
            "issuance_hour": issuance_hour,
            "reason": "intraday_grid_incomplete",
            "detail": (
                f"available_intraday_hours={present_intraday}, "
                f"required_intraday_hours={len(available_grid)}"
            ),
        }

    target_sum = sum(float(ex["target_liters"]) for ex in training)
    if (
        len(training) < config.min_training_examples
        or not math.isfinite(target_sum)
        or target_sum <= 0
    ):
        return None, {
            "household_code": household,
            "target_day": target_day_str,
            "issuance_hour": issuance_hour,
            "reason": "insufficient_training_history",
            "detail": (
                f"training_examples_n={len(training)}, "
                f"min_training_examples={config.min_training_examples}, "
                f"training_target_sum={target_sum:.6g}"
            ),
        }

    available = [by_start[s] for s in available_grid]
    week7 = days[(household, forecast_target_day - timedelta(days=7))].liters
    week14 = days[(household, forecast_target_day - timedelta(days=14))].liters
    features = _compute_field_features(
        complete_history, available, week7, week14, forecast_target_day, issue_day, as_of, zone
    )
    latest_feature = max(
        [_day_available_at(item, latest_received) for item in complete_history]
        + [_hour_available_at(hr, latest_received) for hr in available]
    )
    if latest_feature >= as_of or not all(math.isfinite(v) for v in features.values()):
        raise ValueError("feature boundary or finite-value invariant failed")
    return {
        "household_code": household,
        "target_day": target_day_str,
        "issuance_hour": issuance_hour,
        "as_of": as_of.astimezone(zone).isoformat(),
        "latest_feature_available_at": latest_feature.astimezone(zone).isoformat(),
        "features": features,
        "features_sha256": _canonical_features_sha(features),
        "seasonal_naive": float(week7),
    }, None


def _feature_matrix(rows: list[dict], names: tuple[str, ...]) -> np.ndarray:
    matrix = np.asarray(
        [[row["features"][name] for name in names] for row in rows], dtype=np.float64
    )
    if not np.isfinite(matrix).all():
        raise ValueError("training/prediction feature matrix is not finite")
    return matrix


def _fit_and_predict_hour(
    training: list[dict],
    eligible_candidates: list[dict],
    config: FieldExperimentConfig,
) -> dict[str, list[float]]:
    targets = np.asarray([float(row["target_liters"]) for row in training], dtype=np.float64)
    if not np.isfinite(targets).all() or (targets < 0).any() or targets.sum() <= 0:
        raise ValueError("insufficient nonnegative Poisson training signal")

    results: dict[str, list[float]] = {}
    with threadpool_limits(limits=1):
        for method in METHODS:
            if method == "seasonal_naive":
                values = [float(c["seasonal_naive"]) for c in eligible_candidates]
            else:
                names = HISTORY_FEATURES + (
                    INTRADAY_FEATURES if method == "history_plus_intraday" else ()
                )
                model = HistGradientBoostingRegressor(
                    **config.model.model_dump(), categorical_features=None
                )
                model.fit(_feature_matrix(training, names), targets)
                values = model.predict(_feature_matrix(eligible_candidates, names)).tolist()
            if any(not math.isfinite(v) or v < 0 for v in values):
                raise ValueError("model returned an invalid point forecast")
            results[method] = [float(v) for v in values]
    return results


def _ledger_key(entry: dict) -> tuple[str, str, int, str]:
    return (
        entry["household_code"],
        entry["target_day"],
        int(entry["issuance_hour"]),
        entry["method"],
    )


def _load_ledger(path: Path) -> dict[tuple[str, str, int, str], dict]:
    if not path.exists():
        return {}
    raw = read_json(path)
    entries = raw["predictions"] if isinstance(raw, dict) else raw
    return {_ledger_key(item): item for item in entries}


def _save_ledger(
    path: Path, ledger: dict[tuple[str, str, int, str], dict], config: FieldExperimentConfig
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = [ledger[key] for key in sorted(ledger, key=lambda k: (k[1], k[2], k[0], k[3]))]
    payload = {
        "format": LEDGER_FORMAT,
        "protocol_id": config.experiment_id,
        "timezone": config.timezone,
        "predictions": ordered,
    }
    write_json(path, payload)


def _attach_actuals_and_evaluate(
    entries: list[dict], observed_days: dict[tuple[str, date], Day]
) -> tuple[list[dict], dict]:
    hydrated: list[dict] = []
    evaluated_rows: list[dict] = []
    for entry in entries:
        item = dict(entry)
        target_d = date.fromisoformat(item["target_day"])
        day_obj = observed_days.get((item["household_code"], target_d))
        if day_obj is not None and day_obj.complete:
            actual = float(day_obj.liters)
            item["actual_liters"] = actual
            item["absolute_error_liters"] = abs(actual - float(item["predicted_liters"]))
            evaluated_rows.append(item)
        else:
            item["actual_liters"] = None
            item["absolute_error_liters"] = None
        hydrated.append(item)

    by_hour_and_method_groups: dict[tuple[int, str], list[dict]] = defaultdict(list)
    paired_groups: dict[str, dict[int, dict[tuple[str, str], dict]]] = defaultdict(
        lambda: defaultdict(dict)
    )
    for row in evaluated_rows:
        hour = int(row["issuance_hour"])
        method = row["method"]
        by_hour_and_method_groups[(hour, method)].append(row)
        paired_groups[method][hour][(row["household_code"], row["target_day"])] = row

    by_hour_and_method = [
        {
            "issuance_hour": hour,
            "method": method,
            **scores(
                [float(r["actual_liters"]) for r in rows],
                [float(r["predicted_liters"]) for r in rows],
            ),
        }
        for (hour, method), rows in sorted(by_hour_and_method_groups.items())
    ]

    paired_18_vs_23: list[dict] = []
    for method, by_hour in sorted(paired_groups.items()):
        early_map = by_hour.get(18, {})
        late_map = by_hour.get(23, {})
        common = sorted(set(early_map) & set(late_map))
        if not common:
            continue
        actual = [float(early_map[k]["actual_liters"]) for k in common]
        early = scores(actual, [float(early_map[k]["predicted_liters"]) for k in common])
        late = scores(actual, [float(late_map[k]["predicted_liters"]) for k in common])
        paired_18_vs_23.append(
            {
                "method": method,
                "common_n": len(common),
                "unmatched_18": len(early_map) - len(common),
                "unmatched_23": len(late_map) - len(common),
                "mae_18_liters": early["mae_liters"],
                "rmse_18_liters": early["rmse_liters"],
                "wape_18": early["wape"],
                "mae_23_liters": late["mae_liters"],
                "rmse_23_liters": late["rmse_liters"],
                "wape_23": late["wape"],
                "mae_23_minus_18_liters": late["mae_liters"] - early["mae_liters"],
                "inference": "descriptive paired difference; no population significance claim",
            }
        )

    eval_status = (
        "evaluated" if evaluated_rows else "pending_actual_target" if hydrated else "not_applicable"
    )
    evaluation = {
        "status": eval_status,
        "evaluated_predictions_n": len(evaluated_rows),
        "by_hour_and_method": by_hour_and_method,
        "paired_18_vs_23": paired_18_vs_23,
    }
    return hydrated, evaluation


def _empty_report(
    *,
    reason_codes: list[str],
    target_day_str: str | None,
    config: FieldExperimentConfig,
    protocol_sha256: str,
    dataset_id: str | None,
    model_version: str | None,
) -> dict:
    return {
        "status": "insufficient_data",
        "reason_codes": reason_codes,
        "target_day": target_day_str,
        "timezone": config.timezone,
        "protocol_id": config.experiment_id,
        "protocol_sha256": protocol_sha256,
        "dataset_id": dataset_id,
        "model_version": model_version,
        "issuance_hours": list(config.issuance_hours),
        "predictions": [],
        "exclusions": [],
        "evaluation": {
            "status": "not_applicable",
            "evaluated_predictions_n": 0,
            "by_hour_and_method": [],
            "paired_18_vs_23": [],
        },
    }


def evaluate_delivery_forecasts(
    *,
    hourly_dataset_path: Path,
    manifest: dict,
    receipt_records: list[dict],
    households: list[str],
    protocol_path: Path,
    storage_root: Path,
    run_id: str,
    target_day: date | None = None,
) -> dict:
    """Evaluate and persist receipt-traced F01 delivery forecasts for Istanbul 18:00/23:00."""
    del hourly_dataset_path  # Receipt-traced provenance records drive as_of reconstruction.
    protocol_path = Path(protocol_path)
    storage_root = Path(storage_root)
    config = load_field_config(protocol_path)
    protocol_sha256 = file_sha(protocol_path)
    zone = ZoneInfo(config.timezone)
    dataset_id = manifest.get("dataset_id")
    model_version = _model_version(config)

    receipt_basis = manifest.get("receipt_basis")
    if isinstance(receipt_basis, str):
        has_receipt_basis = receipt_basis == config.receipt_basis
    elif isinstance(receipt_basis, (list, tuple, set)):
        has_receipt_basis = config.receipt_basis in receipt_basis
    else:
        has_receipt_basis = False

    manifest_reasons: list[str] = []
    if manifest.get("timezone") != config.timezone:
        manifest_reasons.append("timezone_mismatch")
    if not has_receipt_basis:
        manifest_reasons.append(INSUFFICIENT_RECEIPT_REASON)
    if manifest_reasons:
        return _empty_report(
            reason_codes=manifest_reasons,
            target_day_str=target_day.isoformat() if target_day is not None else None,
            config=config,
            protocol_sha256=protocol_sha256,
            dataset_id=dataset_id,
            model_version=model_version,
        )

    if not receipt_records and target_day is None:
        return _empty_report(
            reason_codes=["no_observations"],
            target_day_str=None,
            config=config,
            protocol_sha256=protocol_sha256,
            dataset_id=dataset_id,
            model_version=model_version,
        )

    current_hours, _, current_reasons, _, _ = _reconstruct_hours_internal(
        receipt_records, None, zone, config.receipt_basis
    )
    observed_days = group_days(current_hours, config.timezone) if current_hours else {}

    if target_day is not None:
        forecast_target_day = target_day
    else:
        if not current_hours:
            reason_codes = (
                [INSUFFICIENT_RECEIPT_REASON]
                if INSUFFICIENT_RECEIPT_REASON in current_reasons
                else ["no_observations"]
            )
            return _empty_report(
                reason_codes=reason_codes,
                target_day_str=None,
                config=config,
                protocol_sha256=protocol_sha256,
                dataset_id=dataset_id,
                model_version=model_version,
            )
        max_observed_hour_day = max(h.start.astimezone(zone).date() for h in current_hours)
        forecast_target_day = max_observed_hour_day + timedelta(days=1)

    forecast_target_day_str = forecast_target_day.isoformat()
    ledger_path = storage_root / "forecasts" / "f01_predictions.json"
    ledger = _load_ledger(ledger_path)
    ledger_changed = False

    sorted_households = sorted(set(households))
    exclusions: list[dict] = []
    target_entries: list[dict] = []

    for issuance_hour in config.issuance_hours:
        issue_day = forecast_target_day - timedelta(days=1)
        as_of = _issuance_instant(issue_day, issuance_hour, zone)

        already_saved_all_methods: dict[str, list[dict]] = {}
        households_needing_eval: list[str] = []
        for household in sorted_households:
            saved = [
                ledger.get((household, forecast_target_day_str, issuance_hour, method))
                for method in METHODS
            ]
            if all(entry is not None for entry in saved):
                already_saved_all_methods[household] = [entry for entry in saved if entry]
            else:
                households_needing_eval.append(household)

        for household in sorted_households:
            if household in already_saved_all_methods:
                target_entries.extend(already_saved_all_methods[household])

        if not households_needing_eval:
            continue

        hours, latest_received, _, bad_households, global_bad_receipt = _reconstruct_hours_internal(
            receipt_records, as_of, zone, config.receipt_basis
        )
        days = group_days(hours, config.timezone) if hours else {}
        training, purged_n = _build_training_examples(
            days, latest_received, forecast_target_day, issuance_hour, as_of, config, zone
        )

        eligible_candidates: list[dict] = []
        for household in households_needing_eval:
            candidate, exclusion = _assess_target_household(
                household,
                forecast_target_day,
                issuance_hour,
                as_of,
                days,
                latest_received,
                bad_households,
                global_bad_receipt,
                training,
                config,
                zone,
            )
            if exclusion is not None:
                exclusions.append(exclusion)
            elif candidate is not None:
                eligible_candidates.append(candidate)

        if not eligible_candidates:
            continue

        predicted_by_method = _fit_and_predict_hour(training, eligible_candidates, config)
        for idx, candidate in enumerate(eligible_candidates):
            household = candidate["household_code"]
            for method in METHODS:
                key = (household, forecast_target_day_str, issuance_hour, method)
                existing = ledger.get(key)
                if existing is not None:
                    target_entries.append(existing)
                    continue
                prediction_id = f"{household}/{forecast_target_day_str}/{issuance_hour}/{method}"
                new_entry = {
                    "prediction_id": prediction_id,
                    "household_code": household,
                    "target_day": forecast_target_day_str,
                    "issuance_hour": issuance_hour,
                    "as_of": candidate["as_of"],
                    "method": method,
                    "predicted_liters": predicted_by_method[method][idx],
                    "latest_feature_available_at": candidate["latest_feature_available_at"],
                    "features_sha256": candidate["features_sha256"],
                    "training_examples_n": len(training),
                    "purged_examples_n": purged_n,
                    "originally_issued_run_id": run_id,
                }
                ledger[key] = new_entry
                target_entries.append(new_entry)
                ledger_changed = True

    if ledger_changed or not ledger_path.exists():
        _save_ledger(ledger_path, ledger, config)

    displayed_by_key: dict[tuple[str, str, int, str], dict] = {
        _ledger_key(entry): entry for entry in target_entries
    }
    if target_day is None and observed_days:
        max_complete_day = max(d for _, d in observed_days)
        for key, entry in ledger.items():
            entry_day = date.fromisoformat(entry["target_day"])
            if entry_day <= max_complete_day and key not in displayed_by_key:
                day_obj = observed_days.get((entry["household_code"], entry_day))
                if day_obj is not None and day_obj.complete:
                    displayed_by_key[key] = entry

    ordered_entries = [
        displayed_by_key[key]
        for key in sorted(displayed_by_key, key=lambda k: (k[1], k[2], k[0], k[3]))
    ]
    hydrated_predictions, evaluation = _attach_actuals_and_evaluate(ordered_entries, observed_days)

    evaluated_n = evaluation["evaluated_predictions_n"]
    has_target_predictions = len(target_entries) > 0
    if has_target_predictions and not exclusions:
        status = "ready"
    elif has_target_predictions and exclusions:
        status = "partial"
    elif evaluated_n > 0:
        status = "partial" if exclusions else "ready"
    else:
        status = "insufficient_data"

    reason_codes = sorted({exc["reason"] for exc in exclusions})
    return {
        "status": status,
        "reason_codes": reason_codes,
        "target_day": forecast_target_day_str,
        "timezone": config.timezone,
        "protocol_id": config.experiment_id,
        "protocol_sha256": protocol_sha256,
        "dataset_id": dataset_id,
        "model_version": model_version,
        "issuance_hours": list(config.issuance_hours),
        "predictions": hydrated_predictions,
        "exclusions": exclusions,
        "evaluation": evaluation,
    }
