"""Synthetic delivery packages and independent ground truths for intake testing.

Computes all expected values directly from generator inputs and domain arithmetic,
without importing ``urban_water`` or ``urban_water_research``.
"""

import csv
import hashlib
import io
import json
import os
import random
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import ValidationError
from urban_water_contracts import Measurement

TIMEZONE_NAME = "Europe/Istanbul"
ISTANBUL = ZoneInfo(TIMEZONE_NAME)
CENTI_LITER = Decimal("0.01")

CSV_COLUMNS = (
    "reading_id",
    "stream_code",
    "revision",
    "kind",
    "period_start",
    "period_end",
    "arrived_at",
    "value",
    "unit",
)
ALT_CSV_COLUMNS = (
    "olay_kodu",
    "akis_no",
    "rev",
    "olcum_turu",
    "baslangic_ani",
    "bitis_ani",
    "alim_ani",
    "okuma_degeri",
    "olcu_birimi",
)

# Realistic hourly baseline consumption (L/h) for a household in Europe/Istanbul.
DIURNAL_BASE_LITERS = (
    Decimal("2.10"),
    Decimal("1.80"),
    Decimal("1.65"),
    Decimal("1.70"),
    Decimal("2.00"),
    Decimal("3.20"),
    Decimal("6.40"),
    Decimal("10.80"),
    Decimal("11.40"),
    Decimal("8.90"),
    Decimal("6.70"),
    Decimal("5.90"),
    Decimal("6.30"),
    Decimal("5.80"),
    Decimal("5.20"),
    Decimal("5.60"),
    Decimal("6.80"),
    Decimal("9.40"),
    Decimal("12.60"),
    Decimal("13.20"),
    Decimal("11.80"),
    Decimal("9.10"),
    Decimal("6.20"),
    Decimal("3.60"),
)

SHORT_REGISTRY = {
    "format": "urban-water.registry.v1",
    "entries": [
        {
            "household_code": "SHORT-H01",
            "meter_code": "SHORT-M01",
            "stream_code": "SHORT-S01",
            "kind": "interval",
            "valid_from": "2026-01-01T00:00:00+03:00",
        },
        {
            "household_code": "SHORT-H02",
            "meter_code": "SHORT-M02",
            "stream_code": "SHORT-S02",
            "kind": "pulse",
            "liters_per_pulse": "0.5",
            "valid_from": "2026-01-01T00:00:00+03:00",
        },
        {
            "household_code": "SHORT-H03",
            "meter_code": "SHORT-M03",
            "stream_code": "SHORT-S03",
            "kind": "interval",
            "valid_from": "2026-01-01T00:00:00+03:00",
        },
    ],
}

SHORT_INITIAL_ROWS = (
    {
        "reading_id": "evt-short-01",
        "stream_code": "SHORT-S01",
        "revision": "1",
        "kind": "interval",
        "period_start": "2026-03-01T08:00:00+03:00",
        "period_end": "2026-03-01T09:00:00+03:00",
        "arrived_at": "2026-03-01T09:05:00+03:00",
        "value": "14.25",
        "unit": "L",
    },
    {
        "reading_id": "evt-short-02",
        "stream_code": "SHORT-S01",
        "revision": "1",
        "kind": "interval",
        "period_start": "2026-03-01T09:00:00+03:00",
        "period_end": "2026-03-01T10:00:00+03:00",
        "arrived_at": "2026-03-01T10:05:00+03:00",
        "value": "0",
        "unit": "L",
    },
    {
        "reading_id": "evt-short-03",
        "stream_code": "SHORT-S01",
        "revision": "1",
        "kind": "interval",
        "period_start": "2026-03-01T18:00:00+03:00",
        "period_end": "2026-03-01T19:00:00+03:00",
        "arrived_at": "2026-03-01T19:05:00+03:00",
        "value": "11.75",
        "unit": "L",
    },
    {
        "reading_id": "evt-short-01",
        "stream_code": "SHORT-S01",
        "revision": "1",
        "kind": "interval",
        "period_start": "2026-03-01T08:00:00+03:00",
        "period_end": "2026-03-01T09:00:00+03:00",
        "arrived_at": "2026-03-01T09:10:00+03:00",
        "value": "14.25",
        "unit": "L",
    },
    {
        "reading_id": "evt-short-04",
        "stream_code": "SHORT-S02",
        "revision": "1",
        "kind": "pulse",
        "period_start": "",
        "period_end": "2026-03-01T10:15:00+03:00",
        "arrived_at": "2026-03-01T10:20:00+03:00",
        "value": "20",
        "unit": "pulse",
    },
    {
        "reading_id": "evt-short-05",
        "stream_code": "SHORT-S02",
        "revision": "1",
        "kind": "pulse",
        "period_start": "",
        "period_end": "2026-03-01T14:30:00+03:00",
        "arrived_at": "2026-03-01T14:35:00+03:00",
        "value": "13",
        "unit": "pulse",
    },
    {
        "reading_id": "evt-short-06",
        "stream_code": "SHORT-S03",
        "revision": "1",
        "kind": "interval",
        "period_start": "2026-03-01T23:00:00+03:00",
        "period_end": "2026-03-02T01:00:00+03:00",
        "arrived_at": "2026-03-02T01:05:00+03:00",
        "value": "5.00",
        "unit": "L",
    },
    {
        "reading_id": "evt-short-07",
        "stream_code": "SHORT-UNMATCHED-99",
        "revision": "1",
        "kind": "interval",
        "period_start": "2026-03-01T11:00:00+03:00",
        "period_end": "2026-03-01T12:00:00+03:00",
        "arrived_at": "2026-03-01T12:05:00+03:00",
        "value": "8.00",
        "unit": "L",
    },
    {
        "reading_id": "evt-short-08",
        "stream_code": "SHORT-S01",
        "revision": "1",
        "kind": "interval",
        "period_start": "2026-03-01T12:00:00+03:00",
        "period_end": "2026-03-01T13:00:00+03:00",
        "arrived_at": "2026-03-01T13:05:00+03:00",
        "value": "3.00",
        "unit": "gal",
    },
)

SHORT_CORRECTION_ROWS = (
    {
        "reading_id": "evt-short-03",
        "stream_code": "SHORT-S01",
        "revision": "2",
        "kind": "interval",
        "period_start": "2026-03-01T18:00:00+03:00",
        "period_end": "2026-03-01T19:00:00+03:00",
        "arrived_at": "2026-03-02T09:00:00+03:00",
        "value": "15.75",
        "unit": "L",
    },
)

LONG_REGISTRY = {
    "format": "urban-water.registry.v1",
    "entries": [
        {
            "household_code": "LONG-H01",
            "meter_code": "LONG-M01",
            "stream_code": "LONG-S01",
            "kind": "interval",
            "valid_from": "2026-01-01T00:00:00+03:00",
        },
        {
            "household_code": "LONG-H02",
            "meter_code": "LONG-M02",
            "stream_code": "LONG-S02",
            "kind": "interval",
            "valid_from": "2026-01-01T00:00:00+03:00",
        },
        {
            "household_code": "LONG-H03",
            "meter_code": "LONG-M03",
            "stream_code": "LONG-S03",
            "kind": "interval",
            "valid_from": "2026-01-01T00:00:00+03:00",
        },
        {
            "household_code": "LONG-H04",
            "meter_code": "LONG-M04",
            "stream_code": "LONG-S04",
            "kind": "interval",
            "valid_from": "2026-02-04T00:00:00+03:00",
        },
    ],
}

LONG_HOUSEHOLD_SPECS = (
    ("LONG-H01", "LONG-M01", "LONG-S01", Decimal("1.00"), date(2026, 1, 1)),
    ("LONG-H02", "LONG-M02", "LONG-S02", Decimal("1.25"), date(2026, 1, 1)),
    ("LONG-H03", "LONG-M03", "LONG-S03", Decimal("0.85"), date(2026, 1, 1)),
    ("LONG-H04", "LONG-M04", "LONG-S04", Decimal("1.10"), date(2026, 2, 4)),
)


def _write_bytes(path: Path, data: bytes) -> str:
    """Atomically write bytes to ``path`` and return its SHA-256 hex digest."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.tmp")
    with temporary.open("wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)
    return hashlib.sha256(data).hexdigest()


def _write_json(path: Path, payload: dict) -> str:
    """Write formatted UTF-8 JSON atomically and return its SHA-256 hex digest."""
    encoded = (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    return _write_bytes(path, encoded)


def _write_csv(
    path: Path,
    columns: tuple[str, ...],
    rows: list[dict[str, str]] | tuple[dict[str, str], ...],
    *,
    delimiter: str = ",",
    column_map: dict[str, str] | None = None,
) -> str:
    """Serialize row dicts into a single-line-per-record UTF-8 CSV and return SHA-256."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=delimiter, lineterminator="\n")
    writer.writerow(columns)
    source_keys = [column_map[col] for col in columns] if column_map else list(columns)
    for row in rows:
        writer.writerow([row[key] for key in source_keys])
    return _write_bytes(path, buffer.getvalue().encode("utf-8"))


def _format_liters(value: Decimal) -> str:
    """Format a liter value to exact 2-decimal string without losing precision."""
    return f"{value.quantize(CENTI_LITER, rounding=ROUND_HALF_UP)}"


def _local_day_bounds(day: date) -> tuple[datetime, datetime]:
    """Return [start, end) aware datetimes in Europe/Istanbul for a civil date."""
    start = datetime.combine(day, time.min, tzinfo=ISTANBUL)
    end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=ISTANBUL)
    return start, end


def _bucket_bounds(instant: datetime, grain: str) -> tuple[datetime, datetime]:
    """Return [bucket_start, bucket_end) in UTC (hour) or Europe/Istanbul (day)."""
    if grain == "hour":
        start = instant.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
        return start, start + timedelta(hours=1)
    local_day = instant.astimezone(ISTANBUL).date()
    return _local_day_bounds(local_day)


def _validate_and_convert_row(
    row: dict[str, str],
    registry_by_stream: dict[str, dict],
) -> tuple[Measurement | None, Decimal | None, str | None]:
    """Validate one CSV row against Measurement contract and registry without core imports."""
    try:
        payload: dict[str, object] = {
            "stream_code": row["stream_code"],
            "event_id": row["reading_id"],
            "revision": int(row["revision"]),
            "kind": row["kind"],
            "occurred_at": row["period_end"],
            "received_at": row["arrived_at"],
            "interval_start": row["period_start"] or None,
            "value": row["value"],
            "unit": row["unit"],
        }
        record = Measurement.model_validate(payload)
    except (ValidationError, ValueError):
        return None, None, "invalid_contract"

    entry = registry_by_stream.get(record.stream_code)
    if entry is None:
        return None, None, "unknown_stream"
    if entry["kind"] != record.kind:
        return None, None, "stream_kind_mismatch"

    valid_from = datetime.fromisoformat(entry["valid_from"])
    valid_to = datetime.fromisoformat(entry["valid_to"]) if entry.get("valid_to") else None
    start = record.interval_start if record.kind == "interval" else record.occurred_at
    covered = start >= valid_from and (
        valid_to is None
        or (
            record.occurred_at < valid_to
            if record.kind == "pulse"
            else record.occurred_at <= valid_to
        )
    )
    if not covered:
        return None, None, "outside_stream_configuration"

    if record.kind == "pulse":
        liters = record.value * Decimal(entry["liters_per_pulse"])
    elif record.unit == "m3":
        liters = record.value * Decimal("1000")
    else:
        liters = record.value
    return record, liters, None


def _evaluate_short_stage(
    delivered_batches: list[list[dict[str, str]]],
    registry: dict,
) -> dict:
    """Independently compute short-package provenance, quarantine, and summary truths."""
    registry_by_stream = {entry["stream_code"]: entry for entry in registry["entries"]}
    effective: dict[tuple[str, str], tuple[int, Measurement, Decimal, str]] = {}
    batch_reports = []
    seen_canonical: set[tuple[str, str, int]] = set()

    for batch in delivered_batches:
        accepted_rows = 0
        new_measurements = 0
        quarantine_issues = []
        matched_streams: set[str] = set()
        matched_meters: set[str] = set()
        matched_households: set[str] = set()

        for row_no, row in enumerate(batch, start=1):
            record, liters, issue = _validate_and_convert_row(row, registry_by_stream)
            if issue is not None or record is None or liters is None:
                quarantine_issues.append(
                    {
                        "row_no": row_no,
                        "code": issue,
                        "reading_id": row["reading_id"],
                    }
                )
                continue

            accepted_rows += 1
            entry = registry_by_stream[record.stream_code]
            matched_streams.add(entry["stream_code"])
            matched_meters.add(entry["meter_code"])
            matched_households.add(entry["household_code"])

            canonical_key = (record.stream_code, record.event_id, record.revision)
            if canonical_key not in seen_canonical:
                seen_canonical.add(canonical_key)
                new_measurements += 1

            event_key = (record.stream_code, record.event_id)
            prior = effective.get(event_key)
            if prior is None or record.revision > prior[0]:
                effective[event_key] = (
                    record.revision,
                    record,
                    liters,
                    entry["household_code"],
                )

        by_code = dict(sorted(Counter(item["code"] for item in quarantine_issues).items()))
        batch_reports.append(
            {
                "input_rows": len(batch),
                "accepted_rows": accepted_rows,
                "newly_published_measurements": new_measurements,
                "quarantined_rows": len(quarantine_issues),
                "quarantine_by_code": by_code,
                "quarantine_issues": quarantine_issues,
                "matched_streams": sorted(matched_streams),
                "matched_meters": sorted(matched_meters),
                "matched_households": sorted(matched_households),
            }
        )

    def summarize(grain: str) -> dict:
        totals: dict[tuple[str, datetime, datetime], Decimal] = defaultdict(lambda: Decimal(0))
        counts: dict[tuple[str, datetime, datetime], int] = defaultdict(int)
        unallocated = Decimal(0)
        cross_bucket = 0

        for _, record, liters, household_code in sorted(
            effective.values(),
            key=lambda item: (item[1].stream_code, item[1].occurred_at, item[1].event_id),
        ):
            instant = (
                record.interval_start if record.interval_start is not None else record.occurred_at
            )
            bucket_start, bucket_end = _bucket_bounds(instant, grain)
            if record.interval_start is not None and record.occurred_at > bucket_end:
                cross_bucket += 1
                unallocated += liters
                continue
            key = (household_code, bucket_start, bucket_end)
            totals[key] += liters
            counts[key] += 1

        rows = []
        for (household_code, b_start, b_end), liters in sorted(totals.items()):
            item = {
                "household_code": household_code,
                "start": b_start.astimezone(ISTANBUL).isoformat(),
                "end": b_end.astimezone(ISTANBUL).isoformat(),
                "observed_liters": _format_liters(liters),
                "observations": counts[(household_code, b_start, b_end)],
            }
            if grain == "day":
                item["local_date"] = b_start.astimezone(ISTANBUL).date().isoformat()
            rows.append(item)

        observed_sum = sum(totals.values(), Decimal(0))
        return {
            "observed_liters": _format_liters(observed_sum),
            "unallocated_liters": _format_liters(unallocated),
            "diagnostics": {"cross_bucket_interval": cross_bucket} if cross_bucket else {},
            "rows": rows,
        }

    daily = summarize("day")
    hourly = summarize("hour")
    return {
        "batches": batch_reports,
        "latest_delivery": batch_reports[-1],
        "unique_canonical_measurements": len(effective),
        "observed_liters": daily["observed_liters"],
        "unallocated_liters": daily["unallocated_liters"],
        "diagnostics": daily["diagnostics"],
        "daily_household_totals": daily["rows"],
        "hourly_bucket_count": len(hourly["rows"]),
        "hourly_totals": hourly["rows"],
    }


def _generate_long_rows(
    seed: int,
) -> tuple[list[dict[str, str]], list[dict[str, str]], list[dict[str, str]]]:
    """Generate deterministic, seeded hourly interval rows for the three long-package CSVs."""
    rng = random.Random(seed)
    initial_rows: list[dict[str, str]] = []
    late_intraday_rows: list[dict[str, str]] = []
    target_outcome_rows: list[dict[str, str]] = []

    day = date(2026, 1, 1)
    while day <= date(2026, 2, 14):
        weekend_factor = (
            Decimal("1.15")
            if day.weekday() >= 5
            else Decimal("1.05")
            if day.weekday() == 4
            else Decimal("1.00")
        )
        day_start = datetime.combine(day, time.min, tzinfo=ISTANBUL)
        for hour in range(24):
            period_start = day_start + timedelta(hours=hour)
            period_end = period_start + timedelta(hours=1)
            default_arrived = period_end + timedelta(minutes=5)

            for hh_index, (hh_code, _meter_code, stream_code, scale, start_date) in enumerate(
                LONG_HOUSEHOLD_SPECS, start=1
            ):
                # Consume RNG identically across households/days for seed reproducibility.
                jitter = Decimal(str(rng.uniform(0.85, 1.15)))
                if day < start_date:
                    continue
                raw_liters = DIURNAL_BASE_LITERS[hour] * scale * weekend_factor * jitter
                bounded = min(max(raw_liters, Decimal("1.00")), Decimal("25.00"))
                liters = bounded.quantize(CENTI_LITER, rounding=ROUND_HALF_UP)

                event_id = f"evt-long-{hh_index:02d}-{day.strftime('%Y%m%d')}h{hour:02d}"
                row = {
                    "reading_id": event_id,
                    "stream_code": stream_code,
                    "revision": "1",
                    "kind": "interval",
                    "period_start": period_start.isoformat(),
                    "period_end": period_end.isoformat(),
                    "arrived_at": default_arrived.isoformat(),
                    "value": f"{liters}",
                    "unit": "L",
                }

                if day < date(2026, 2, 13) or (day == date(2026, 2, 13) and hour < 22):
                    initial_rows.append(row)
                    if hh_code == "LONG-H01" and day == date(2026, 2, 13) and hour == 15:
                        corrected = (liters + Decimal("12.00")).quantize(
                            CENTI_LITER, rounding=ROUND_HALF_UP
                        )
                        late_intraday_rows.append(
                            {
                                **row,
                                "revision": "2",
                                "arrived_at": "2026-02-13T19:30:00+03:00",
                                "value": f"{corrected}",
                            }
                        )
                elif day == date(2026, 2, 13) and hour == 22:
                    late_intraday_rows.append(row)
                else:
                    target_outcome_rows.append(row)

        day += timedelta(days=1)

    return initial_rows, late_intraday_rows, target_outcome_rows


def _reduce_long_stage(
    all_rows: list[dict[str, str]],
    registry: dict,
    *,
    issue_day: date,
    target_day: date,
) -> dict:
    """Independently compute long-package totals and causal 18:00 / 23:00 intraday views."""
    stream_to_hh = {entry["stream_code"]: entry["household_code"] for entry in registry["entries"]}
    households = sorted(stream_to_hh.values())

    # Full-visibility resolution (latest revision across all delivered rows).
    effective: dict[tuple[str, str], tuple[int, datetime, datetime, Decimal, str]] = {}
    for row in all_rows:
        rev = int(row["revision"])
        start = datetime.fromisoformat(row["period_start"])
        end = datetime.fromisoformat(row["period_end"])
        liters = Decimal(row["value"])
        hh = stream_to_hh[row["stream_code"]]
        key = (row["stream_code"], row["reading_id"])
        prior = effective.get(key)
        if prior is None or rev > prior[0]:
            effective[key] = (rev, start, end, liters, hh)

    daily_totals: dict[str, dict[str, Decimal]] = {
        hh: defaultdict(lambda: Decimal(0)) for hh in households
    }
    daily_hours: dict[str, dict[str, int]] = {hh: defaultdict(int) for hh in households}
    hourly_totals: dict[str, dict[str, str]] = {hh: {} for hh in households}
    total_liters = Decimal(0)

    for _, start, _end, liters, hh in sorted(effective.values(), key=lambda x: (x[4], x[1])):
        local_date = start.astimezone(ISTANBUL).date().isoformat()
        daily_totals[hh][local_date] += liters
        daily_hours[hh][local_date] += 1
        hourly_totals[hh][start.astimezone(ISTANBUL).isoformat()] = _format_liters(liters)
        total_liters += liters

    issue_start, issue_end = _local_day_bounds(issue_day)

    def intraday_at(hour_of_day: int) -> dict:
        as_of = datetime.combine(issue_day, time(hour_of_day, 0), tzinfo=ISTANBUL)
        visible: dict[tuple[str, str], tuple[int, datetime, Decimal, str]] = {}
        for row in all_rows:
            arrived = datetime.fromisoformat(row["arrived_at"])
            start = datetime.fromisoformat(row["period_start"])
            end = datetime.fromisoformat(row["period_end"])
            if arrived >= as_of:
                continue
            if not (issue_start <= start < end <= issue_end):
                continue
            rev = int(row["revision"])
            liters = Decimal(row["value"])
            hh = stream_to_hh[row["stream_code"]]
            key = (row["stream_code"], row["reading_id"])
            prior = visible.get(key)
            if prior is None or rev > prior[0]:
                visible[key] = (rev, start, liters, hh)

        by_hh: dict[str, dict[str, object]] = {}
        for hh in households:
            hh_items = [item for item in visible.values() if item[3] == hh]
            hh_sum = sum((item[2] for item in hh_items), Decimal(0))
            by_hh[hh] = {
                "available_hours": len(hh_items),
                "observed_liters": _format_liters(hh_sum),
            }
        return {
            "as_of": as_of.isoformat(),
            "by_household": by_hh,
        }

    formatted_daily = {
        hh: {d: _format_liters(val) for d, val in sorted(days.items())}
        for hh, days in sorted(daily_totals.items())
    }
    formatted_hours = {
        hh: {d: cnt for d, cnt in sorted(days.items())} for hh, days in sorted(daily_hours.items())
    }
    issue_iso = issue_day.isoformat()
    target_iso = target_day.isoformat()

    result = {
        "total_input_rows": len(all_rows),
        "unique_canonical_measurements": len(effective),
        "total_observed_liters": _format_liters(total_liters),
        "unallocated_liters": "0.00",
        "daily_household_totals": formatted_daily,
        "daily_household_hours": formatted_hours,
        "hourly_totals": hourly_totals,
        "issue_day_totals": {hh: formatted_daily[hh][issue_iso] for hh in households},
        "intraday_availability": {
            "18:00": intraday_at(18),
            "23:00": intraday_at(23),
        },
    }
    if all(target_iso in formatted_daily[hh] for hh in households):
        result["target_day_actual_daily_totals"] = {
            hh: formatted_daily[hh][target_iso] for hh in households
        }
        result["target_day_hourly_totals"] = {
            hh: {ts: val for ts, val in hourly_totals[hh].items() if ts.startswith(target_iso)}
            for hh in households
        }
    return result


def _build_supplemental_fixtures() -> tuple[dict, dict, dict, dict]:
    """Create supplemental JSON fixtures and their independently derived expectations."""
    household_context = {
        "format": "urban-water.household-context.v1",
        "records": [
            {
                "record_id": "ctx-long-h01",
                "household_code": "LONG-H01",
                "recorded_at": "2026-01-15T10:00:00+03:00",
                "known_at": "2026-01-15T10:00:00+03:00",
                "household_size": 3,
                "daytime_occupants": 1,
                "dwelling_type": "apartment",
                "has_garden": False,
                "income_band": "try_30000_to_under_60000",
            },
            {
                "record_id": "ctx-long-h02",
                "household_code": "LONG-H02",
                "recorded_at": "2026-01-20T14:30:00+03:00",
                "known_at": "2026-01-20T14:30:00+03:00",
                "household_size": 4,
                "daytime_occupants": 2,
                "dwelling_type": "detached",
                "has_garden": True,
                "garden_metered": True,
                "income_band": "try_60000_to_125000",
            },
            {
                "record_id": "ctx-unknown-h99",
                "household_code": "UNKNOWN-H99",
                "recorded_at": "2026-02-01T12:00:00+03:00",
                "known_at": "2026-02-01T12:00:00+03:00",
                "household_size": 2,
                "daytime_occupants": 0,
                "dwelling_type": "apartment",
                "has_garden": False,
                "income_band": "try_0_to_under_30000",
            },
        ],
    }

    regional_total = {
        "format": "urban-water.regional-total.v1",
        "records": [
            {
                "record_id": "reg-area-ist-01-20260201",
                "area_id": "AREA-IST-01",
                "period": {
                    "start": "2026-02-01T00:00:00+03:00",
                    "end": "2026-02-15T00:00:00+03:00",
                },
                "value": "125000.00",
                "unit": "L",
                "population_scope": "all_domestic",
                "known_at": "2026-02-15T06:00:00+03:00",
            }
        ],
    }

    meter_error_curve = {
        "format": "urban-water.meter-error-curve.v1",
        "curves": [
            {
                "curve_id": "curve-long-m01-v1",
                "meter_code": "LONG-M01",
                "technology": "volumetric",
                "model_code": "SYN-V100",
                "basis": "validated_reference",
                "flow_basis": "reference",
                "error_definition": "relative_to_reference",
                "valid_from": "2026-01-01T00:00:00+03:00",
                "valid_to": None,
                "points": [
                    {"flow_liters_per_hour": "15", "signed_error_percent": "-4.0"},
                    {"flow_liters_per_hour": "60", "signed_error_percent": "-1.2"},
                    {"flow_liters_per_hour": "250", "signed_error_percent": "0.5"},
                ],
            },
            {
                "curve_id": "curve-other-m99-v1",
                "meter_code": "OTHER-M99",
                "technology": "velocity",
                "model_code": "SYN-W50",
                "basis": "validated_reference",
                "flow_basis": "reference",
                "error_definition": "relative_to_reference",
                "valid_from": "2026-01-01T00:00:00+03:00",
                "valid_to": None,
                "points": [
                    {"flow_liters_per_hour": "25", "signed_error_percent": "-5.0"},
                    {"flow_liters_per_hour": "120", "signed_error_percent": "-1.5"},
                    {"flow_liters_per_hour": "500", "signed_error_percent": "0.8"},
                ],
            },
        ],
    }

    registered_households = {entry["household_code"] for entry in LONG_REGISTRY["entries"]}
    registered_meters = {entry["meter_code"] for entry in LONG_REGISTRY["entries"]}

    ctx_codes = [rec["household_code"] for rec in household_context["records"]]
    ctx_times = [rec["recorded_at"] for rec in household_context["records"]]
    matched_hh = sorted(code for code in ctx_codes if code in registered_households)
    unmatched_hh = sorted(code for code in ctx_codes if code not in registered_households)

    matched_curves = [
        c for c in meter_error_curve["curves"] if c["meter_code"] in registered_meters
    ]
    unmatched_curves = [
        c for c in meter_error_curve["curves"] if c["meter_code"] not in registered_meters
    ]

    expected_supplemental = {
        "household_context": {
            "total_records": len(household_context["records"]),
            "matched_households_count": len(matched_hh),
            "matched_household_codes": matched_hh,
            "unmatched_household_codes": unmatched_hh,
            "period": {"start": min(ctx_times), "end": max(ctx_times)},
        },
        "regional_total": {
            "total_records": len(regional_total["records"]),
            "matched_areas_count": 1,
            "matched_area_ids": ["AREA-IST-01"],
            "overlapping_periods_count": 1,
            "total_regional_liters": "125000.00",
            "period": {
                "start": "2026-02-01T00:00:00+03:00",
                "end": "2026-02-15T00:00:00+03:00",
            },
        },
        "meter_error_curve": {
            "total_curves": len(meter_error_curve["curves"]),
            "matched_meters_count": len(matched_curves),
            "matched_meter_codes": sorted(c["meter_code"] for c in matched_curves),
            "matched_curve_ids": sorted(c["curve_id"] for c in matched_curves),
            "unmatched_meter_codes": sorted(c["meter_code"] for c in unmatched_curves),
        },
    }
    return household_context, regional_total, meter_error_curve, expected_supplemental


def _render_source_toml(
    *,
    namespace: str,
    relative_path: str,
    delimiter: str = ",",
    fields: dict[str, str],
) -> str:
    """Render a self-contained mapped_csv_v1 source TOML using relative paths."""
    lines = [
        "# Self-contained synthetic delivery source configuration.",
        "[sources.meter_readings]",
        f'namespace = "{namespace}"',
        'family = "meter_measurements"',
        'data_kind = "synthetic"',
        'reader = "local_file_v1"',
        'normalizer = "mapped_csv_v1"',
        f'path = "{relative_path}"',
        'receipt_basis = "source_receipt"',
        'value_semantics = "as_delivered"',
    ]
    if delimiter != ",":
        lines.append(f'delimiter = "{delimiter}"')
    lines.append("")
    lines.append("[sources.meter_readings.fields]")
    for target_field, source_col in fields.items():
        lines.append(f'{target_field} = "{source_col}"')
    return "\n".join(lines) + "\n"


def generate_delivery_packages(root: Path, seed: int = 20261126) -> dict:
    """Generate short/long synthetic delivery packages, supplemental fixtures, and expected truths.

    Returns a dictionary of generated paths and summary metadata.
    """
    root = Path(root).resolve()
    short_dir = root / "short"
    long_dir = root / "long"
    supp_dir = root / "supplemental"
    expected_dir = root / "expected"
    configs_dir = root / "configs"

    standard_fields = {
        "event_id": "reading_id",
        "stream_code": "stream_code",
        "revision": "revision",
        "kind": "kind",
        "interval_start": "period_start",
        "occurred_at": "period_end",
        "received_at": "arrived_at",
        "value": "value",
        "unit": "unit",
    }
    alt_fields = dict(zip(standard_fields.keys(), ALT_CSV_COLUMNS, strict=True))
    alt_column_map = dict(zip(ALT_CSV_COLUMNS, CSV_COLUMNS, strict=True))

    # 1. Short package
    short_registry_path = short_dir / "registry.json"
    _write_json(short_registry_path, SHORT_REGISTRY)

    short_csv_path = short_dir / "measurements.csv"
    _write_csv(short_csv_path, CSV_COLUMNS, SHORT_INITIAL_ROWS)

    short_alt_path = short_dir / "measurements_alt_columns.csv"
    _write_csv(
        short_alt_path,
        ALT_CSV_COLUMNS,
        SHORT_INITIAL_ROWS,
        delimiter=";",
        column_map=alt_column_map,
    )

    short_corr_path = short_dir / "measurements_correction.csv"
    _write_csv(short_corr_path, CSV_COLUMNS, SHORT_CORRECTION_ROWS)

    bad_header_columns = (
        "reading_id",
        "stream_code",
        "revision",
        "kind",
        "period_start",
        "period_end",
        "arrived_at",
    )
    short_bad_path = short_dir / "measurements_bad_header.csv"
    _write_csv(
        short_bad_path,
        bad_header_columns,
        [
            {
                "reading_id": "evt-bad-01",
                "stream_code": "SHORT-S01",
                "revision": "1",
                "kind": "interval",
                "period_start": "2026-03-01T08:00:00+03:00",
                "period_end": "2026-03-01T09:00:00+03:00",
                "arrived_at": "2026-03-01T09:05:00+03:00",
            }
        ],
    )

    short_initial_truth = _evaluate_short_stage([list(SHORT_INITIAL_ROWS)], SHORT_REGISTRY)
    short_corrected_truth = _evaluate_short_stage(
        [list(SHORT_INITIAL_ROWS), list(SHORT_CORRECTION_ROWS)],
        SHORT_REGISTRY,
    )
    expected_short = {
        "format": "urban-water.delivery-expected-short.v1",
        "timezone": TIMEZONE_NAME,
        "local_date": "2026-03-01",
        "registry": {
            "registered_households": len(SHORT_REGISTRY["entries"]),
            "registered_meters": len(SHORT_REGISTRY["entries"]),
            "registered_streams": len(SHORT_REGISTRY["entries"]),
            "household_codes": [e["household_code"] for e in SHORT_REGISTRY["entries"]],
        },
        "initial": short_initial_truth,
        "after_correction": short_corrected_truth,
    }
    expected_short_path = expected_dir / "expected_short.json"
    _write_json(expected_short_path, expected_short)

    # 2. Long package
    long_registry_path = long_dir / "registry.json"
    _write_json(long_registry_path, LONG_REGISTRY)

    long_init_rows, long_late_rows, long_target_rows = _generate_long_rows(seed)
    long_init_path = long_dir / "measurements_initial.csv"
    _write_csv(long_init_path, CSV_COLUMNS, long_init_rows)

    long_late_path = long_dir / "measurements_late_intraday.csv"
    _write_csv(long_late_path, CSV_COLUMNS, long_late_rows)

    long_target_path = long_dir / "measurements_target_outcome.csv"
    _write_csv(long_target_path, CSV_COLUMNS, long_target_rows)

    # 3. Supplemental fixtures
    household_context, regional_total, meter_error_curve, supp_expected = (
        _build_supplemental_fixtures()
    )
    ctx_path = supp_dir / "household_context.json"
    reg_path = supp_dir / "regional_total.json"
    curve_path = supp_dir / "meter_error_curve.json"
    ctx_sha = _write_json(ctx_path, household_context)
    reg_sha = _write_json(reg_path, regional_total)
    curve_sha = _write_json(curve_path, meter_error_curve)
    supp_expected["household_context"]["file_sha256"] = ctx_sha
    supp_expected["regional_total"]["file_sha256"] = reg_sha
    supp_expected["meter_error_curve"]["file_sha256"] = curve_sha

    issue_day = date(2026, 2, 13)
    target_day = date(2026, 2, 14)
    long_initial_truth = _reduce_long_stage(
        long_init_rows, LONG_REGISTRY, issue_day=issue_day, target_day=target_day
    )
    long_after_late_truth = _reduce_long_stage(
        long_init_rows + long_late_rows, LONG_REGISTRY, issue_day=issue_day, target_day=target_day
    )
    long_after_target_truth = _reduce_long_stage(
        long_init_rows + long_late_rows + long_target_rows,
        LONG_REGISTRY,
        issue_day=issue_day,
        target_day=target_day,
    )

    h04_complete_days = (date(2026, 2, 13) - date(2026, 2, 4)).days
    expected_long = {
        "format": "urban-water.delivery-expected-long.v1",
        "seed": seed,
        "timezone": TIMEZONE_NAME,
        "date_range": {"start": "2026-01-01", "end_inclusive": "2026-02-14"},
        "issue_day": issue_day.isoformat(),
        "target_day": target_day.isoformat(),
        "registry": {
            "registered_households": len(LONG_REGISTRY["entries"]),
            "registered_meters": len(LONG_REGISTRY["entries"]),
            "registered_streams": len(LONG_REGISTRY["entries"]),
            "household_codes": [e["household_code"] for e in LONG_REGISTRY["entries"]],
        },
        "eligibility": {
            "required_lookback_days": 28,
            "eligible_households": ["LONG-H01", "LONG-H02", "LONG-H03"],
            "excluded_households": [
                {
                    "household_code": "LONG-H04",
                    "target_day": target_day.isoformat(),
                    "reason": "history_grid_incomplete",
                    "available_complete_history_days": h04_complete_days,
                    "required_lookback_days": 28,
                }
            ],
        },
        "initial": long_initial_truth,
        "after_late_intraday": long_after_late_truth,
        "after_target_outcome": long_after_target_truth,
        "supplemental": supp_expected,
    }
    expected_long_path = expected_dir / "expected_long.json"
    _write_json(expected_long_path, expected_long)

    # 4. Self-contained TOMLs inside <root>/configs/
    config_specs = {
        "short-delivery.toml": _render_source_toml(
            namespace="short-delivery",
            relative_path="../short/measurements.csv",
            fields=standard_fields,
        ),
        "short-alt-columns.toml": _render_source_toml(
            namespace="short-delivery",
            relative_path="../short/measurements_alt_columns.csv",
            delimiter=";",
            fields=alt_fields,
        ),
        "short-correction.toml": _render_source_toml(
            namespace="short-delivery",
            relative_path="../short/measurements_correction.csv",
            fields=standard_fields,
        ),
        "short-bad-header.toml": _render_source_toml(
            namespace="short-delivery",
            relative_path="../short/measurements_bad_header.csv",
            fields=standard_fields,
        ),
        "long-delivery.toml": _render_source_toml(
            namespace="long-delivery",
            relative_path="../long/measurements_initial.csv",
            fields=standard_fields,
        ),
        "long-late-intraday.toml": _render_source_toml(
            namespace="long-delivery",
            relative_path="../long/measurements_late_intraday.csv",
            fields=standard_fields,
        ),
        "long-target-outcome.toml": _render_source_toml(
            namespace="long-delivery",
            relative_path="../long/measurements_target_outcome.csv",
            fields=standard_fields,
        ),
    }
    written_configs = []
    for filename, content in config_specs.items():
        cfg_path = configs_dir / filename
        _write_bytes(cfg_path, content.encode("utf-8"))
        written_configs.append(str(cfg_path))

    return {
        "seed": seed,
        "root": str(root),
        "short": {
            "directory": str(short_dir),
            "registry": str(short_registry_path),
            "measurements": str(short_csv_path),
            "measurements_alt_columns": str(short_alt_path),
            "measurements_correction": str(short_corr_path),
            "measurements_bad_header": str(short_bad_path),
        },
        "long": {
            "directory": str(long_dir),
            "registry": str(long_registry_path),
            "measurements_initial": str(long_init_path),
            "measurements_late_intraday": str(long_late_path),
            "measurements_target_outcome": str(long_target_path),
        },
        "supplemental": {
            "directory": str(supp_dir),
            "household_context": str(ctx_path),
            "regional_total": str(reg_path),
            "meter_error_curve": str(curve_path),
        },
        "expected": {
            "directory": str(expected_dir),
            "short": str(expected_short_path),
            "long": str(expected_long_path),
        },
        "configs": {
            "directory": str(configs_dir),
            "files": sorted(written_configs),
        },
    }
