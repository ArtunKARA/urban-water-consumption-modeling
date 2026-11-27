"""Single-command delivery intake, source-fenced processing, evaluation, and reporting."""

import inspect
import json
import os
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from urban_water.calendar import civil_day_start
from urban_water.datasets import freeze, verify_dataset
from urban_water.db import connect, migrate
from urban_water.files import file_sha
from urban_water.ingestion import work_source
from urban_water.processing import summarize
from urban_water.settings import Settings
from urban_water.sources import collect
from urban_water.sources.registration import register_file
from urban_water.workspace import PROJECT_ROOT, code_sha


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"nonfinite JSON constant: {value}")


def _iso_or_none(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_path, path)
    finally:
        tmp_path.unlink(missing_ok=True)


def _fetch_source_and_job(
    settings: Settings, source_id: str
) -> tuple[dict | None, dict | None, datetime]:
    with connect(settings) as conn:
        now_ts = conn.execute("SELECT clock_timestamp() AS ts").fetchone()["ts"]
        source = conn.execute("SELECT * FROM source WHERE id=%s", (source_id,)).fetchone()
        job = conn.execute("SELECT * FROM job WHERE source_id=%s", (source_id,)).fetchone()
        return source, job, now_ts


_COHORT_VALIDITY_PREDICATE = """
    st.code = %s
    AND c.code = %s
    AND i.retired_at IS NULL
    AND i.valid_from <= COALESCE(m.interval_start, m.occurred_at)
    AND (
        i.valid_to IS NULL
        OR (m.kind <> 'pulse' AND i.valid_to >= m.occurred_at)
        OR (m.kind = 'pulse' AND i.valid_to > m.occurred_at)
    )
    AND mem.valid_from <= COALESCE(m.interval_start, m.occurred_at)
    AND (
        mem.valid_to IS NULL
        OR (m.kind <> 'pulse' AND mem.valid_to >= m.occurred_at)
        OR (m.kind = 'pulse' AND mem.valid_to > m.occurred_at)
    )
"""


def _query_delivery_scope(
    settings: Settings,
    *,
    source_row: dict,
    job_row: dict,
    source_name: str,
    duplicate_delivery: bool,
    was_already_published: bool,
    pre_publish_ts: datetime,
) -> dict:
    source_id = str(source_row["id"])
    with connect(settings) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        accepted_rows = int(
            conn.execute(
                "SELECT count(*) AS n FROM provenance WHERE source_id=%s", (source_id,)
            ).fetchone()["n"]
        )
        quality_rows = list(
            conn.execute(
                "SELECT source_id,row_no,code FROM quality_issue WHERE source_id=%s "
                "ORDER BY row_no,code",
                (source_id,),
            )
        )
        if was_already_published:
            newly_published = 0
        else:
            newly_published = int(
                conn.execute(
                    """SELECT count(DISTINCT p.measurement_id) AS n
                    FROM provenance p
                    JOIN measurement m ON m.id = p.measurement_id
                    JOIN source s ON s.id = p.source_id
                    WHERE p.source_id = %s
                      AND m.published_at >= %s
                      AND NOT EXISTS (
                          SELECT 1
                          FROM provenance p2
                          JOIN source s2 ON s2.id = p2.source_id
                          WHERE p2.measurement_id = p.measurement_id
                            AND p2.source_id <> p.source_id
                            AND s2.state = 'published'
                            AND s2.published_at <= s.published_at
                      )""",
                    (source_id, pre_publish_ts),
                ).fetchone()["n"]
            )
        period_row = conn.execute(
            """SELECT
                min(m.interval_start) AS min_interval_start,
                min(m.occurred_at) AS min_occurred_at,
                max(m.occurred_at) AS max_occurred_at,
                min(p.received_at) AS min_received_at,
                max(p.received_at) AS max_received_at
            FROM provenance p
            JOIN measurement m ON m.id = p.measurement_id
            WHERE p.source_id = %s""",
            (source_id,),
        ).fetchone()
        matched_rows = list(
            conn.execute(
                f"""SELECT DISTINCT
                    s.code AS stream_code,
                    mt.code AS meter_code,
                    h.code AS household_code
                FROM provenance p
                JOIN measurement m ON m.id = p.measurement_id
                JOIN stream s ON s.id = m.stream_id
                JOIN meter mt ON mt.id = s.meter_id
                JOIN installation i ON i.meter_id = s.meter_id
                JOIN household h ON h.id = i.household_id
                JOIN membership mem ON mem.household_id = h.id
                JOIN cohort c ON c.id = mem.cohort_id
                JOIN study st ON st.id = c.study_id
                WHERE p.source_id = %s AND {_COHORT_VALIDITY_PREDICATE}
                ORDER BY stream_code, meter_code, household_code""",
                (source_id, settings.study_code, settings.cohort_code),
            )
        )

    quarantine_issues = [
        {
            "source_id": str(row["source_id"]),
            "row_no": int(row["row_no"]),
            "code": row["code"],
            "locator": f"source:{row['source_id']}:row:{row['row_no']}",
        }
        for row in quality_rows
    ]
    quarantine_by_code: dict[str, int] = {}
    for item in quarantine_issues:
        quarantine_by_code[item["code"]] = quarantine_by_code.get(item["code"], 0) + 1
    quarantined_rows = len(quarantine_issues)
    acquisition = source_row["acquisition"] or {}

    return {
        "source_id": source_id,
        "source_name": source_name,
        "source_sha256": source_row["sha256"],
        "byte_size": int(source_row["byte_size"]),
        "duplicate_delivery": duplicate_delivery,
        "job_id": str(job_row["id"]),
        "job_state": job_row["state"],
        "contract_version": source_row["contract_version"],
        "parser_version": source_row["parser_version"],
        "namespace": source_row["namespace"],
        "mapping_sha256": source_row["options_sha256"],
        "normalizer_options": source_row["normalizer_options"],
        "receipt_basis": acquisition.get("receipt_basis", "source_receipt"),
        "value_semantics": acquisition.get("value_semantics", "as_delivered"),
        "input_rows": accepted_rows + quarantined_rows,
        "accepted_rows": accepted_rows,
        "newly_published_measurements": newly_published,
        "quarantined_rows": quarantined_rows,
        "quarantine_by_code": dict(sorted(quarantine_by_code.items())),
        "quarantine_issues": quarantine_issues,
        "period": {
            "min_interval_start": _iso_or_none(period_row["min_interval_start"]),
            "min_occurred_at": _iso_or_none(period_row["min_occurred_at"]),
            "max_occurred_at": _iso_or_none(period_row["max_occurred_at"]),
            "min_received_at": _iso_or_none(period_row["min_received_at"]),
            "max_received_at": _iso_or_none(period_row["max_received_at"]),
        },
        "matched_streams": sorted({r["stream_code"] for r in matched_rows}),
        "matched_meters": sorted({r["meter_code"] for r in matched_rows}),
        "matched_households": sorted({r["household_code"] for r in matched_rows}),
    }


def _query_cohort_metadata(settings: Settings) -> dict:
    with connect(settings) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        registered_households = {
            row["household_code"]
            for row in conn.execute(
                """SELECT DISTINCT h.code AS household_code
                FROM membership p
                JOIN cohort c ON c.id = p.cohort_id
                JOIN study st ON st.id = c.study_id
                JOIN household h ON h.id = p.household_id
                WHERE st.code = %s AND c.code = %s""",
                (settings.study_code, settings.cohort_code),
            )
        }
        meter_stream_rows = list(
            conn.execute(
                """SELECT DISTINCT mt.code AS meter_code, s.code AS stream_code
                FROM membership p
                JOIN cohort c ON c.id = p.cohort_id
                JOIN study st ON st.id = c.study_id
                JOIN installation i ON i.household_id = p.household_id AND i.retired_at IS NULL
                JOIN meter mt ON mt.id = i.meter_id
                LEFT JOIN stream s ON s.meter_id = mt.id
                WHERE st.code = %s AND c.code = %s""",
                (settings.study_code, settings.cohort_code),
            )
        )
        matched_cohort_rows = list(
            conn.execute(
                f"""SELECT DISTINCT mt.code AS meter_code, h.code AS household_code
                FROM current_measurement m
                JOIN stream s ON s.id = m.stream_id
                JOIN meter mt ON mt.id = s.meter_id
                JOIN installation i ON i.meter_id = s.meter_id
                JOIN household h ON h.id = i.household_id
                JOIN membership mem ON mem.household_id = h.id
                JOIN cohort c ON c.id = mem.cohort_id
                JOIN study st ON st.id = c.study_id
                WHERE {_COHORT_VALIDITY_PREDICATE}""",
                (settings.study_code, settings.cohort_code),
            )
        )
    registered_meters = {r["meter_code"] for r in meter_stream_rows if r["meter_code"] is not None}
    registered_streams = {
        r["stream_code"] for r in meter_stream_rows if r["stream_code"] is not None
    }
    matched_meters = {r["meter_code"] for r in matched_cohort_rows}
    matched_households = {r["household_code"] for r in matched_cohort_rows}
    return {
        "registered_households": registered_households,
        "registered_meters": registered_meters,
        "registered_streams": registered_streams,
        "matched_meters": matched_meters,
        "matched_households": matched_households,
    }


def _query_receipt_records(settings: Settings) -> list[dict]:
    with connect(settings) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        rows = list(
            conn.execute(
                f"""SELECT
                    m.id AS measurement_id,
                    m.stream_id,
                    s.code AS stream_code,
                    mt.code AS meter_code,
                    h.code AS household_code,
                    m.event_id,
                    m.revision,
                    m.kind,
                    m.occurred_at,
                    m.interval_start,
                    m.original_value,
                    m.original_unit,
                    m.liters,
                    m.published_at,
                    i.valid_from,
                    i.valid_to,
                    MIN(p.received_at) AS first_received_at,
                    (ARRAY_AGG(
                        COALESCE(src.acquisition->>'receipt_basis', 'source_receipt')
                        ORDER BY p.received_at ASC, src.id ASC
                    ))[1] AS receipt_basis
                FROM measurement m
                JOIN stream s ON s.id = m.stream_id
                JOIN meter mt ON mt.id = s.meter_id
                JOIN installation i ON i.meter_id = s.meter_id
                JOIN household h ON h.id = i.household_id
                JOIN membership mem ON mem.household_id = h.id
                JOIN cohort c ON c.id = mem.cohort_id
                JOIN study st ON st.id = c.study_id
                JOIN provenance p ON p.measurement_id = m.id
                JOIN source src ON src.id = p.source_id
                WHERE {_COHORT_VALIDITY_PREDICATE}
                GROUP BY
                    m.id,
                    m.stream_id,
                    s.code,
                    mt.code,
                    h.code,
                    m.event_id,
                    m.revision,
                    m.kind,
                    m.occurred_at,
                    m.interval_start,
                    m.original_value,
                    m.original_unit,
                    m.liters,
                    m.published_at,
                    i.valid_from,
                    i.valid_to
                ORDER BY h.code, m.stream_id, m.occurred_at, m.event_id, m.revision""",
                (settings.study_code, settings.cohort_code),
            )
        )
    return [
        {
            "measurement_id": int(row["measurement_id"]),
            "stream_id": str(row["stream_id"]),
            "stream_code": row["stream_code"],
            "meter_code": row["meter_code"],
            "household_code": row["household_code"],
            "event_id": row["event_id"],
            "revision": int(row["revision"]),
            "kind": row["kind"],
            "occurred_at": row["occurred_at"],
            "interval_start": row["interval_start"],
            "original_value": row["original_value"],
            "original_unit": row["original_unit"],
            "liters": row["liters"],
            "published_at": row["published_at"],
            "valid_from": row["valid_from"],
            "valid_to": row["valid_to"],
            "first_received_at": row["first_received_at"],
            "received_at": row["first_received_at"],
            "receipt_basis": row["receipt_basis"],
        }
        for row in rows
    ]


def _empty_forecast_report(
    *,
    status: str,
    reason_codes: list[str],
    timezone: str,
    dataset_id: str,
    target_day: date | None,
    protocol_id: str | None = None,
    protocol_sha256: str | None = None,
    issuance_hours: list[int] | None = None,
) -> dict:
    return {
        "status": status,
        "reason_codes": reason_codes,
        "target_day": target_day.isoformat() if target_day is not None else None,
        "timezone": timezone,
        "protocol_id": protocol_id,
        "protocol_sha256": protocol_sha256,
        "dataset_id": dataset_id,
        "model_version": None,
        "issuance_hours": issuance_hours if issuance_hours is not None else [18, 23],
        "predictions": [],
        "exclusions": [],
        "evaluation": {
            "status": "not_applicable",
            "evaluated_predictions_n": 0,
            "by_hour_and_method": [],
            "paired_18_vs_23": [],
        },
    }


def _invoke_forecast_evaluator(
    evaluator: Callable[..., dict],
    *,
    hourly_parquet: Path,
    hour_dataset: dict,
    receipt_records: list[dict],
    households: list[str],
    protocol_path: Path,
    output_dir: Path,
    run_id: str,
    target_day: date | None,
    settings: Settings,
) -> dict:
    canonical = {
        "hourly_dataset_path": hourly_parquet,
        "manifest": hour_dataset,
        "receipt_records": receipt_records,
        "households": households,
        "protocol_path": protocol_path,
        "storage_root": settings.storage_root,
        "run_id": run_id,
        "target_day": target_day,
    }
    aliases = {
        **canonical,
        "hourly_path": hourly_parquet,
        "hourly_parquet_path": hourly_parquet,
        "hourly_dataset": hour_dataset,
        "dataset_path": hourly_parquet,
        "dataset_dir": Path(hour_dataset["directory"]),
        "dataset_id": hour_dataset["dataset_id"],
        "records": receipt_records,
        "config_path": protocol_path,
        "output_dir": output_dir,
        "deliveries_dir": output_dir,
        "output_root": output_dir,
        "timezone": settings.timezone,
        "settings": settings,
    }
    sig = inspect.signature(evaluator)
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
        return evaluator(**canonical)
    kwargs = {name: aliases[name] for name in sig.parameters if name in aliases}
    return evaluator(**kwargs)


def _evaluate_forecast(
    settings: Settings,
    *,
    hour_dataset: dict,
    households: list[str],
    out_dir: Path,
    run_id: str,
    target_day: date | None,
    protocol_path: Path | None,
    no_forecast: bool,
) -> dict:
    dataset_id = hour_dataset["dataset_id"]
    if no_forecast:
        return _empty_forecast_report(
            status="not_requested",
            reason_codes=["forecast_disabled_by_flag"],
            timezone=settings.timezone,
            dataset_id=dataset_id,
            target_day=target_day,
        )
    try:
        from urban_water_research.field_forecast import evaluate_delivery_forecasts
    except ImportError:
        return _empty_forecast_report(
            status="not_requested",
            reason_codes=["research_package_not_installed"],
            timezone=settings.timezone,
            dataset_id=dataset_id,
            target_day=target_day,
        )

    resolved_protocol = (
        protocol_path
        if protocol_path is not None
        else PROJECT_ROOT / "research/experiments/field-daily-v1.toml"
    ).resolve()
    protocol_id = resolved_protocol.stem if resolved_protocol.is_file() else None
    protocol_sha = file_sha(resolved_protocol) if resolved_protocol.is_file() else None
    receipt_records = _query_receipt_records(settings)
    hourly_parquet = Path(hour_dataset["directory"]) / "observed_volume.parquet"

    base = _empty_forecast_report(
        status="insufficient_data",
        reason_codes=[],
        timezone=settings.timezone,
        dataset_id=dataset_id,
        target_day=target_day,
        protocol_id=protocol_id,
        protocol_sha256=protocol_sha,
    )
    try:
        result = _invoke_forecast_evaluator(
            evaluate_delivery_forecasts,
            hourly_parquet=hourly_parquet,
            hour_dataset=hour_dataset,
            receipt_records=receipt_records,
            households=households,
            protocol_path=resolved_protocol,
            output_dir=out_dir,
            run_id=run_id,
            target_day=target_day,
            settings=settings,
        )
        if not isinstance(result, dict):
            raise TypeError("forecast evaluator must return a mapping")
    except Exception as exc:
        return _empty_forecast_report(
            status="model_error",
            reason_codes=[type(exc).__name__],
            timezone=settings.timezone,
            dataset_id=dataset_id,
            target_day=target_day,
            protocol_id=protocol_id,
            protocol_sha256=protocol_sha,
        )

    merged = {**base, **result}
    if isinstance(result.get("evaluation"), dict):
        merged["evaluation"] = {**base["evaluation"], **result["evaluation"]}
    return merged


def _load_supplemental_json(path: Path) -> tuple[Any | None, str | None, str | None]:
    if not path.is_file():
        return None, None, "file_not_found"
    digest = file_sha(path)
    try:
        payload = json.loads(
            path.read_text(encoding="utf-8"),
            parse_constant=_reject_json_constant,
        )
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None, digest, "malformed_json"
    return payload, digest, None


def _parse_iso_instant(value: Any, zone: ZoneInfo, *, allow_date: bool = False) -> datetime:
    if not isinstance(value, str) or not value:
        raise ValueError("timestamp must be a nonempty ISO-8601 string")
    if allow_date and len(value) == 10 and "T" not in value and " " not in value:
        return civil_day_start(date.fromisoformat(value), zone)
    instant = datetime.fromisoformat(value)
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise ValueError("timestamp requires an explicit UTC offset")
    return instant


def _period_dict(instants: list[datetime]) -> dict[str, str | None]:
    if not instants:
        return {"start": None, "end": None}
    return {"start": min(instants).isoformat(), "end": max(instants).isoformat()}


def _extract_records(
    payload: Any,
    *,
    container_keys: tuple[str, ...],
    nested_observation_key: str | None = None,
    nested_registry_key: str | None = None,
    single_record_predicate: Callable[[dict], bool] | None = None,
) -> list[Any] | None:
    if isinstance(payload, list):
        return payload
    if not isinstance(payload, dict):
        return None
    collected: list[Any] = []
    matched_container = False
    for key in container_keys:
        if key in payload:
            value = payload[key]
            if not isinstance(value, list):
                return None
            collected.extend(value)
            matched_container = True
    if matched_container:
        return collected
    if nested_observation_key and isinstance(payload.get("observations"), dict):
        obs = payload["observations"]
        if nested_observation_key in obs:
            value = obs[nested_observation_key]
            return value if isinstance(value, list) else None
    if nested_registry_key and isinstance(payload.get("registry"), dict):
        reg = payload["registry"]
        if nested_registry_key in reg:
            value = reg[nested_registry_key]
            return value if isinstance(value, list) else None
    if single_record_predicate is not None and single_record_predicate(payload):
        return [payload]
    return None


def _collect_record_instants(record: dict, zone: ZoneInfo, instants: list[datetime]) -> None:
    period = record.get("period")
    if period is not None:
        if not isinstance(period, dict):
            raise ValueError("period must be an object")
        for bound in ("start", "end"):
            if period.get(bound) is not None:
                instants.append(_parse_iso_instant(period[bound], zone, allow_date=True))
    source_ref = record.get("source_ref")
    if isinstance(source_ref, dict) and source_ref.get("known_at") is not None:
        instants.append(_parse_iso_instant(source_ref["known_at"], zone))
    for key in (
        "known_at",
        "valid_from",
        "valid_to",
        "effective_from",
        "effective_to",
        "recorded_at",
        "timestamp",
    ):
        if record.get(key) is not None:
            instants.append(_parse_iso_instant(record[key], zone, allow_date=True))
    if record.get("collection_date") is not None:
        instants.append(_parse_iso_instant(record["collection_date"], zone, allow_date=True))


def _analyze_household_context(
    path: Path | None,
    registered_households: set[str],
    zone: ZoneInfo,
) -> dict:
    base = {
        "depends_on": "survey_responses / institutional_profiles",
        "enables": ["P01", "F01_context"],
        "status": "not_provided",
        "matched_households_count": 0,
        "matched_household_codes": [],
        "unmatched_household_codes": [],
        "total_records": 0,
        "period": {"start": None, "end": None},
        "file_sha256": None,
    }
    if path is None:
        return base
    payload, digest, err = _load_supplemental_json(path)
    if err is not None:
        return {**base, "status": "invalid", "file_sha256": digest, "reason": err}
    records = _extract_records(
        payload,
        container_keys=(
            "survey_responses",
            "institutional_profiles",
            "households",
            "records",
            "entries",
        ),
        nested_observation_key="survey_responses",
        nested_registry_key="households",
        single_record_predicate=lambda d: "household_code" in d or "household_id" in d,
    )
    if records is None:
        return {
            **base,
            "status": "invalid",
            "file_sha256": digest,
            "reason": "malformed_household_context",
        }
    codes: set[str] = set()
    instants: list[datetime] = []
    for rec in records:
        if not isinstance(rec, dict):
            return {
                **base,
                "status": "invalid",
                "file_sha256": digest,
                "reason": "invalid_record_type",
            }
        code = rec.get("household_code") or rec.get("household_id")
        if not isinstance(code, str) or not code.strip():
            return {
                **base,
                "status": "invalid",
                "file_sha256": digest,
                "reason": "missing_household_identifier",
            }
        codes.add(code)
        try:
            _collect_record_instants(rec, zone, instants)
        except ValueError:
            return {
                **base,
                "status": "invalid",
                "file_sha256": digest,
                "reason": "invalid_timestamp",
            }
    matched = sorted(codes & registered_households)
    unmatched = sorted(codes - registered_households)
    total = len(records)
    if total == 0 or not matched:
        status = "insufficient_data"
    elif registered_households <= set(matched) and not unmatched:
        status = "ready"
    else:
        status = "partial"
    return {
        **base,
        "status": status,
        "matched_households_count": len(matched),
        "matched_household_codes": matched,
        "unmatched_household_codes": unmatched,
        "total_records": total,
        "period": _period_dict(instants),
        "file_sha256": digest,
    }


def _parse_liters(rec: dict) -> Decimal:
    if "value" in rec:
        raw_val = rec["value"]
        unit = rec.get("unit", "L")
    elif "liters" in rec:
        raw_val = rec["liters"]
        unit = "L"
    elif "total_liters" in rec:
        raw_val = rec["total_liters"]
        unit = "L"
    else:
        raise ValueError("missing volume")
    if isinstance(raw_val, bool):
        raise ValueError("boolean volume")
    try:
        amount = Decimal(str(raw_val))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("invalid volume") from exc
    if not amount.is_finite() or amount < 0:
        raise ValueError("negative or nonfinite volume")
    if unit == "m3":
        return amount * Decimal(1000)
    if unit == "L":
        return amount
    raise ValueError("unsupported volume unit")


def _analyze_regional_total(
    path: Path | None,
    observed_period: tuple[datetime | None, datetime | None],
    zone: ZoneInfo,
) -> dict:
    base = {
        "depends_on": "area_consumption",
        "enables": ["F03"],
        "status": "not_provided",
        "matched_areas_count": 0,
        "matched_area_ids": [],
        "overlapping_periods_count": 0,
        "total_records": 0,
        "period": {"start": None, "end": None},
        "total_regional_liters": None,
        "file_sha256": None,
    }
    if path is None:
        return base
    payload, digest, err = _load_supplemental_json(path)
    if err is not None:
        return {**base, "status": "invalid", "file_sha256": digest, "reason": err}
    records = _extract_records(
        payload,
        container_keys=("area_consumption", "records", "entries"),
        nested_observation_key="area_consumption",
        single_record_predicate=lambda d: "area_id" in d or "area_code" in d,
    )
    if records is None:
        return {
            **base,
            "status": "invalid",
            "file_sha256": digest,
            "reason": "malformed_regional_total",
        }
    obs_start, obs_end = observed_period
    parsed_records: list[tuple[str, datetime, datetime, Decimal]] = []
    bounds: list[datetime] = []
    for rec in records:
        if not isinstance(rec, dict):
            return {
                **base,
                "status": "invalid",
                "file_sha256": digest,
                "reason": "invalid_record_type",
            }
        area_id = rec.get("area_id") or rec.get("area_code")
        if not isinstance(area_id, str) or not area_id.strip():
            return {
                **base,
                "status": "invalid",
                "file_sha256": digest,
                "reason": "missing_area_identifier",
            }
        period_obj = rec.get("period") if isinstance(rec.get("period"), dict) else rec
        try:
            start = _parse_iso_instant(period_obj.get("start"), zone, allow_date=True)
            end = _parse_iso_instant(period_obj.get("end"), zone, allow_date=True)
            if end <= start:
                raise ValueError("regional period must be positive")
            liters = _parse_liters(rec)
        except ValueError:
            return {
                **base,
                "status": "invalid",
                "file_sha256": digest,
                "reason": "invalid_regional_total_record",
            }
        parsed_records.append((area_id, start, end, liters))
        bounds.extend((start, end))

    overlapping = [
        item
        for item in parsed_records
        if obs_start is not None
        and obs_end is not None
        and item[1] < obs_end
        and obs_start < item[2]
    ]
    total = len(parsed_records)
    if total == 0 or not overlapping:
        return {
            **base,
            "status": "insufficient_data",
            "total_records": total,
            "period": _period_dict(bounds),
            "file_sha256": digest,
        }
    matched_areas = sorted({item[0] for item in overlapping})
    total_liters = sum((item[3] for item in overlapping), Decimal(0))
    status = "ready" if len(overlapping) == total else "partial"
    return {
        **base,
        "status": status,
        "matched_areas_count": len(matched_areas),
        "matched_area_ids": matched_areas,
        "overlapping_periods_count": len(overlapping),
        "total_records": total,
        "period": _period_dict(bounds),
        "total_regional_liters": str(total_liters),
        "file_sha256": digest,
    }


def _curve_meter_refs(curve: dict) -> set[str]:
    refs: set[str] = set()
    for single_key in ("meter_code", "meter_id"):
        if curve.get(single_key) is not None:
            val = curve[single_key]
            if not isinstance(val, str) or not val.strip():
                raise ValueError("invalid meter reference")
            refs.add(val)
    for list_key in ("meter_codes", "meter_ids", "applies_to_meters"):
        if curve.get(list_key) is not None:
            values = curve[list_key]
            if not isinstance(values, list) or not all(
                isinstance(v, str) and v.strip() for v in values
            ):
                raise ValueError("invalid meter reference list")
            refs.update(values)
    return refs


def _analyze_meter_error_curve(
    path: Path | None,
    registered_meters: set[str],
    zone: ZoneInfo,
) -> dict:
    base = {
        "depends_on": "meter_error_curves",
        "enables": ["E01"],
        "status": "not_provided",
        "matched_meters_count": 0,
        "matched_meter_codes": [],
        "matched_curve_ids": [],
        "unmatched_meter_codes": [],
        "total_curves": 0,
        "period": {"start": None, "end": None},
        "file_sha256": None,
    }
    if path is None:
        return base
    payload, digest, err = _load_supplemental_json(path)
    if err is not None:
        return {**base, "status": "invalid", "file_sha256": digest, "reason": err}
    curves = _extract_records(
        payload,
        container_keys=("meter_error_curves", "curves", "records", "entries"),
        nested_observation_key="meter_error_curves",
        single_record_predicate=lambda d: "curve_id" in d and "points" in d,
    )
    if curves is None:
        return {
            **base,
            "status": "invalid",
            "file_sha256": digest,
            "reason": "malformed_meter_error_curve",
        }
    all_refs: set[str] = set()
    matched_curve_ids: set[str] = set()
    instants: list[datetime] = []
    for curve in curves:
        if not isinstance(curve, dict):
            return {
                **base,
                "status": "invalid",
                "file_sha256": digest,
                "reason": "invalid_curve_type",
            }
        curve_id = curve.get("curve_id")
        points = curve.get("points")
        if (
            not isinstance(curve_id, str)
            or not curve_id.strip()
            or not isinstance(points, list)
            or not points
        ):
            return {
                **base,
                "status": "invalid",
                "file_sha256": digest,
                "reason": "invalid_curve_definition",
            }
        basis = curve.get("basis")
        if basis is not None and basis not in {"validated_reference", "assumed_scenario"}:
            return {
                **base,
                "status": "invalid",
                "file_sha256": digest,
                "reason": "invalid_curve_basis",
            }
        try:
            for point in points:
                if not isinstance(point, dict):
                    raise ValueError("curve point must be an object")
                flow_raw = point.get("flow_liters_per_hour")
                err_raw = point.get("signed_error_percent")
                if isinstance(flow_raw, bool) or isinstance(err_raw, bool):
                    raise ValueError("curve point cannot be boolean")
                flow = Decimal(str(flow_raw))
                signed_err = Decimal(str(err_raw))
                if not flow.is_finite() or flow < 0 or not signed_err.is_finite():
                    raise ValueError("invalid curve point values")
            refs = _curve_meter_refs(curve)
            _collect_record_instants(curve, zone, instants)
        except (InvalidOperation, ValueError):
            return {
                **base,
                "status": "invalid",
                "file_sha256": digest,
                "reason": "invalid_curve_points_or_metadata",
            }
        all_refs.update(refs)
        if refs & registered_meters:
            matched_curve_ids.add(curve_id)

    matched_meters = sorted(all_refs & registered_meters)
    unmatched_meters = sorted(all_refs - registered_meters)
    total = len(curves)
    if total == 0 or not matched_meters:
        status = "insufficient_data"
    elif registered_meters <= set(matched_meters) and not unmatched_meters:
        status = "ready"
    else:
        status = "partial"
    return {
        **base,
        "status": status,
        "matched_meters_count": len(matched_meters),
        "matched_meter_codes": matched_meters,
        "matched_curve_ids": sorted(matched_curve_ids),
        "unmatched_meter_codes": unmatched_meters,
        "total_curves": total,
        "period": _period_dict(instants),
        "file_sha256": digest,
    }


def _render_markdown_report(report: dict) -> str:
    delivery = report["delivery_scope"]
    cohort = report["cohort_scope"]
    population = cohort["population"]
    forecast = report["forecast_report"]
    supp = report["supplemental_analyses"]

    lines = [
        "# Teslimat Alım ve Değerlendirme Raporu",
        "",
        f"- **Format:** `{report['format']}`",
        f"- **Çalıştırma Kimliği (`run_id`):** `{report['run_id']}`",
        f"- **Oluşturulma Zamanı (UTC):** `{report['generated_at']}`",
        f"- **Genel Durum:** `{report['status']}`",
        f"- **Ortam / Çalışma / Kohort:** `{report['environment']}` / "
        f"`{report['study_code']}` / `{report['cohort_code']}`",
        f"- **Zaman Dilimi:** `{report['timezone']}`",
        f"- **Süre:** `{report['elapsed_seconds']} s`",
        f"- **Kod SHA-256:** `{report['code_sha256']}`",
        "",
        "## Özet",
        "",
        report["summary_tr"],
        "",
        "## 1. Teslimat Kapsamı",
        "",
        f"- **Kaynak:** `{delivery['source_name']}` (`{delivery['source_id']}`)",
        f"- **Kaynak SHA-256:** `{delivery['source_sha256']}` ({delivery['byte_size']} bayt)",
        f"- **Tekrar Teslim:** `{delivery['duplicate_delivery']}`",
        f"- **Sözleşme / Ayrıştırıcı / Ad Alanı:** `{delivery['contract_version']}` / "
        f"`{delivery['parser_version']}` / `{delivery['namespace']}`",
        f"- **Erişim / Hacim Anlamı:** `{delivery['receipt_basis']}` / "
        f"`{delivery['value_semantics']}`",
        f"- **Satır Sayıları:** girdi `{delivery['input_rows']}`, "
        f"kabul `{delivery['accepted_rows']}`, "
        f"yeni yayımlanan `{delivery['newly_published_measurements']}`, "
        f"karantina `{delivery['quarantined_rows']}`",
        f"- **Eşleşen Akışlar:** `{', '.join(delivery['matched_streams']) or '-'}`",
        f"- **Eşleşen Sayaçlar:** `{', '.join(delivery['matched_meters']) or '-'}`",
        f"- **Eşleşen Haneler:** `{', '.join(delivery['matched_households']) or '-'}`",
        "",
    ]

    if delivery["quarantine_issues"]:
        lines.extend(
            [
                "### Karantina Sorunları",
                "",
                "| Satır | Kod | Konum |",
                "|---:|---|---|",
            ]
        )
        for issue in delivery["quarantine_issues"]:
            lines.append(f"| {issue['row_no']} | `{issue['code']}` | `{issue['locator']}` |")
        lines.append("")

    lines.extend(
        [
            "## 2. Kohort Özeti ve Dondurulmuş Veri Setleri",
            "",
            f"- **Veri Setleri Doğrulandı:** `{cohort['datasets_verified']}`",
            f"- **Günlük Dataset:** `{cohort['dataset_ids']['day']}`",
            f"- **Saatlik Dataset:** `{cohort['dataset_ids']['hour']}`",
            f"- **Dönem:** `{cohort['period']['start']}` – `{cohort['period']['end']}`",
            f"- **Nüfus:** kayıtlı hane `{population['registered_households']}`, "
            f"kayıtlı sayaç `{population['registered_meters']}`, "
            f"kayıtlı akış `{population['registered_streams']}`, "
            f"temsil edilen hane `{population['represented_households']}`, "
            f"girdi gözlemi `{population['input_observations']}`",
            f"- **Gözlenen / Atanamayan Hacim:** `{cohort['observed_liters']} L` / "
            f"`{cohort['unallocated_liters']} L`",
            f"- **İletim Sürekliliği:** `{cohort['transmission_continuity']['coverage_status']}` "
            f"(`{cohort['transmission_continuity']['reason']}`)",
            "",
        ]
    )

    if cohort["daily_household_totals"]:
        lines.extend(
            [
                "### Günlük Hane Toplamları",
                "",
                "| Hane | Yerel Tarih | Gözlenen (L) | Gözlem Sayısı | Kapsama |",
                "|---|---|---:|---:|---|",
            ]
        )
        for row in cohort["daily_household_totals"]:
            lines.append(
                f"| `{row['household_code']}` | `{row['local_date']}` | "
                f"{row['observed_liters']} | {row['observations']} | `{row['coverage_status']}` |"
            )
        lines.append("")

    lines.extend(
        [
            "## 3. F01 Ertesi Gün Tahmin Raporu",
            "",
            f"- **Durum:** `{forecast['status']}`",
            f"- **Neden Kodları:** `{', '.join(forecast['reason_codes']) or '-'}`",
            f"- **Hedef Gün:** `{forecast['target_day']}`",
            f"- **Protokol:** `{forecast['protocol_id']}`",
            f"- **Tahmin / Dışlama Sayısı:** `{len(forecast['predictions'])}` / "
            f"`{len(forecast['exclusions'])}`",
            f"- **Değerlendirme Durumu:** `{forecast['evaluation']['status']}` "
            f"(değerlendirilen: `{forecast['evaluation']['evaluated_predictions_n']}`)",
            "",
            "## 4. Ek Analiz Kapsamı",
            "",
            "| Analiz | Durum | Eşleşen | Toplam Kayıt | SHA-256 |",
            "|---|---|---:|---:|---|",
            f"| `household_context` (P01, F01_context) | `{supp['household_context']['status']}` | "
            f"{supp['household_context']['matched_households_count']} | "
            f"{supp['household_context']['total_records']} | "
            f"`{supp['household_context']['file_sha256'] or '-'}` |",
            f"| `regional_total` (F03) | `{supp['regional_total']['status']}` | "
            f"{supp['regional_total']['matched_areas_count']} | "
            f"{supp['regional_total']['total_records']} | "
            f"`{supp['regional_total']['file_sha256'] or '-'}` |",
            f"| `meter_error_curve` (E01) | `{supp['meter_error_curve']['status']}` | "
            f"{supp['meter_error_curve']['matched_meters_count']} | "
            f"{supp['meter_error_curve']['total_curves']} | "
            f"`{supp['meter_error_curve']['file_sha256'] or '-'}` |",
            "",
        ]
    )
    return "\n".join(lines)


def deliver(
    settings: Settings,
    config_path: Path,
    source_name: str = "meter_readings",
    *,
    registry_path: Path | None = None,
    output_dir: Path | None = None,
    target_day: date | None = None,
    protocol_path: Path | None = None,
    no_forecast: bool = False,
    household_context_path: Path | None = None,
    regional_total_path: Path | None = None,
    meter_error_curve_path: Path | None = None,
) -> dict:
    """Execute the full delivery intake, processing, verification, and reporting workflow."""
    start_monotonic = time.monotonic()
    run_id = uuid4().hex

    migrate(settings)
    if registry_path is not None:
        register_file(settings, registry_path)

    accepted = collect(settings, config_path, source_name)
    source_id = accepted["source_id"]
    duplicate_delivery = bool(accepted["duplicate"])

    source_row, job_row, pre_publish_ts = _fetch_source_and_job(settings, source_id)
    if source_row is None or job_row is None:
        raise RuntimeError(f"delivery source or job missing after collect for {source_id}")

    was_already_published = source_row["state"] == "published" and job_row["state"] == "succeeded"
    if not was_already_published:
        work_source(settings, source_id)
        source_row, job_row, _ = _fetch_source_and_job(settings, source_id)

    if (
        source_row is None
        or job_row is None
        or source_row["state"] != "published"
        or job_row["state"] != "succeeded"
    ):
        s_state = source_row["state"] if source_row else "missing"
        j_state = job_row["state"] if job_row else "missing"
        err = job_row["error_code"] if job_row else None
        raise RuntimeError(
            f"delivery processing did not succeed for source {source_id}: "
            f"source_state={s_state}, job_state={j_state}, error_code={err}"
        )

    delivery_scope = _query_delivery_scope(
        settings,
        source_row=source_row,
        job_row=job_row,
        source_name=source_name,
        duplicate_delivery=duplicate_delivery,
        was_already_published=was_already_published,
        pre_publish_ts=pre_publish_ts,
    )

    day_summary = summarize(settings, "day")
    hour_summary = summarize(settings, "hour")
    day_dataset = freeze(settings, "day")
    hour_dataset = freeze(settings, "hour")
    day_verify = verify_dataset(settings, day_dataset["dataset_id"])
    hour_verify = verify_dataset(settings, hour_dataset["dataset_id"])
    datasets_verified = bool(day_verify.get("verified") and hour_verify.get("verified"))

    zone = ZoneInfo(settings.timezone)
    daily_household_totals = [
        {
            "household_code": row["household_code"],
            "local_date": datetime.fromisoformat(row["start"]).astimezone(zone).date().isoformat(),
            "start": row["start"],
            "end": row["end"],
            "observed_liters": row["observed_liters"],
            "observations": row["observations"],
            "coverage_status": row["coverage_status"],
        }
        for row in day_summary["rows"]
    ]
    if daily_household_totals:
        day_starts = [datetime.fromisoformat(row["start"]) for row in daily_household_totals]
        day_ends = [datetime.fromisoformat(row["end"]) for row in daily_household_totals]
        obs_start_dt: datetime | None = min(day_starts)
        obs_end_dt: datetime | None = max(day_ends)
        cohort_period = {
            "start": obs_start_dt.isoformat(),
            "end": obs_end_dt.isoformat(),
            "local_days": sorted({row["local_date"] for row in daily_household_totals}),
        }
    else:
        obs_start_dt = None
        obs_end_dt = None
        cohort_period = {"start": None, "end": None, "local_days": []}

    cohort_meta = _query_cohort_metadata(settings)
    observed_liters = str(
        sum((Decimal(row["observed_liters"]) for row in day_summary["rows"]), Decimal(0))
    )
    hourly_observed_liters = str(
        sum((Decimal(row["observed_liters"]) for row in hour_summary["rows"]), Decimal(0))
    )
    cohort_scope = {
        "dataset_ids": {"day": day_dataset["dataset_id"], "hour": hour_dataset["dataset_id"]},
        "dataset_paths": {
            "day": str(Path(day_dataset["directory"]) / "observed_volume.parquet"),
            "hour": str(Path(hour_dataset["directory"]) / "observed_volume.parquet"),
        },
        "datasets_verified": datasets_verified,
        "period": cohort_period,
        "population": {
            "registered_households": day_summary["population"]["registered_households"],
            "registered_meters": len(cohort_meta["registered_meters"]),
            "registered_streams": len(cohort_meta["registered_streams"]),
            "matched_meters": len(cohort_meta["matched_meters"]),
            "matched_households": len(cohort_meta["matched_households"]),
            "represented_households": day_summary["population"]["represented_households"],
            "input_observations": day_summary["population"]["input_observations"],
        },
        "observed_liters": observed_liters,
        "unallocated_liters": day_summary["unallocated_liters"],
        "diagnostics": day_summary["diagnostics"],
        "transmission_continuity": {
            "coverage_status": "unknown",
            "expected_frequency": None,
            "reason": "expected_transmission_frequency_not_declared",
        },
        "daily_household_totals": daily_household_totals,
        "hourly_summary": {
            "bucket_count": len(hour_summary["rows"]),
            "observed_liters": hourly_observed_liters,
            "unallocated_liters": hour_summary["unallocated_liters"],
        },
    }

    out_dir = (
        output_dir if output_dir is not None else settings.storage_root / "deliveries"
    ).resolve()
    forecast_report = _evaluate_forecast(
        settings,
        hour_dataset=hour_dataset,
        households=sorted(cohort_meta["registered_households"]),
        out_dir=out_dir,
        run_id=run_id,
        target_day=target_day,
        protocol_path=protocol_path,
        no_forecast=no_forecast,
    )

    supplemental_analyses = {
        "household_context": _analyze_household_context(
            household_context_path, cohort_meta["registered_households"], zone
        ),
        "regional_total": _analyze_regional_total(
            regional_total_path, (obs_start_dt, obs_end_dt), zone
        ),
        "meter_error_curve": _analyze_meter_error_curve(
            meter_error_curve_path, cohort_meta["registered_meters"], zone
        ),
    }

    observed_rows_count = len(day_summary["rows"])
    unallocated_decimal = Decimal(cohort_scope["unallocated_liters"])
    if observed_rows_count == 0:
        status = "insufficient_data"
    elif (
        delivery_scope["quarantined_rows"] > 0
        or unallocated_decimal > 0
        or forecast_report["status"] in {"model_error", "partial"}
        or any(
            item["status"] in {"partial", "insufficient_data", "invalid"}
            for item in supplemental_analyses.values()
        )
    ):
        status = "partial"
    else:
        status = "ready"

    period_text = (
        f"{cohort_period['start']} – {cohort_period['end']}"
        if cohort_period["start"] and cohort_period["end"]
        else "dönem yok"
    )
    summary_tr = (
        f"Teslim durumu: {status}. "
        f"Eşleşen sayaç/hane: {len(delivery_scope['matched_meters'])}/"
        f"{len(delivery_scope['matched_households'])} "
        f"(kohort kayıtlı: {cohort_scope['population']['registered_meters']}/"
        f"{cohort_scope['population']['registered_households']}). "
        f"Dönem: {period_text}. "
        f"Gözlenen hacim: {observed_liters} L, "
        f"atanamayan hacim: {cohort_scope['unallocated_liters']} L. "
        f"Karantina satır sayısı: {delivery_scope['quarantined_rows']}. "
        f"F01 tahmin durumu: {forecast_report['status']} "
        f"(tahmin: {len(forecast_report['predictions'])}, "
        f"dışlama: {len(forecast_report['exclusions'])})."
    )

    run_dir = out_dir / run_id
    report_path = run_dir / "report.json"
    markdown_report_path = run_dir / "report.md"

    report = {
        "format": "urban-water.delivery-report.v1",
        "run_id": run_id,
        "generated_at": datetime.now(UTC).isoformat(),
        "elapsed_seconds": round(time.monotonic() - start_monotonic, 4),
        "status": status,
        "environment": settings.environment,
        "study_code": settings.study_code,
        "cohort_code": settings.cohort_code,
        "timezone": settings.timezone,
        "code_sha256": code_sha(),
        "summary_tr": summary_tr,
        "report_path": str(report_path),
        "markdown_report_path": str(markdown_report_path),
        "delivery_scope": delivery_scope,
        "cohort_scope": cohort_scope,
        "forecast_report": forecast_report,
        "supplemental_analyses": supplemental_analyses,
    }
    normalized_report = json.loads(json.dumps(report, ensure_ascii=False, default=str))
    rendered_json = json.dumps(normalized_report, ensure_ascii=False, indent=2) + "\n"
    rendered_markdown = _render_markdown_report(normalized_report)

    _atomic_write_text(markdown_report_path, rendered_markdown)
    _atomic_write_text(report_path, rendered_json)
    _atomic_write_text(out_dir / "latest.json", rendered_json)

    return normalized_report
