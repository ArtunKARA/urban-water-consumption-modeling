"""Bind a counter experiment to one source snapshot and build its as-of examples."""

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import product
from pathlib import Path

import pyarrow.parquet as pq
from urban_water.files import file_sha

from urban_water_research.counter_day_units import verify_litre_run
from urban_water_research.counter_forecast import CounterHistory, make_example
from urban_water_research.counter_io import read_counter_samples
from urban_water_research.forecast.artifacts import read_json, resolve_pointer


@dataclass(frozen=True)
class CounterInputs:
    source_directory: Path
    litre_directory: Path
    inventory: dict


def load_inputs(
    prepared: Path,
    litres: Path,
    *,
    source_digest: str,
    litre_digest: str,
    policy_digest: str | None = None,
) -> CounterInputs:
    """Check lineage before reading or matching any counter observations."""
    from urban_water.sources.hihaigua_reference import verify_prepared

    if (
        file_sha(prepared / "manifest.json") != source_digest
        or file_sha(litres / "manifest.json") != litre_digest
        or file_sha(litres / "daily-source-manifest.json") != source_digest
    ):
        raise ValueError("daily bounds and raw counter source are different snapshots")
    policy = policy_digest or read_json(prepared / "manifest.json")["policy_sha256"]
    inventory = verify_prepared(prepared, policy)
    if inventory is None:
        raise ValueError("prepared counter inventory is missing")
    verify_litre_run(litres)
    if read_json(litres / "manifest.json")["timezone"] != "UTC":
        raise ValueError("only explicit UTC reference days are supported")
    return CounterInputs(prepared, litres, inventory)


def split_for_day(day: date, validation: date, test: date) -> str:
    if day < validation:
        return "train"
    return "validation" if day < test else "test"


def load_current_inputs(base: Path) -> CounterInputs:
    from urban_water.sources.hihaigua_reference import POLICY

    prepared, source_digest = resolve_pointer(base / "latest.json")
    litres, litre_digest = resolve_pointer(base / "litre-days/latest.json")
    return load_inputs(
        prepared,
        litres,
        source_digest=source_digest,
        litre_digest=litre_digest,
        policy_digest=file_sha(POLICY),
    )


def build_candidates(
    inputs: CounterInputs,
    protocol: dict,
    *,
    on_stream: Callable[[str], None] | None = None,
) -> tuple[list[dict], list[dict]]:
    """Produce one example or explicit exclusion per component/home/day/scenario."""
    start, validation, test, end = (
        date.fromisoformat(protocol[k])
        for k in ("start_date", "validation_start", "test_start", "end_exclusive")
    )
    target_days = [start + timedelta(days=offset) for offset in range((end - start).days)]
    scenarios = list(product(protocol["assumed_delay_minutes"], protocol["issuance_hours"]))
    examples, excluded = [], []
    for component in protocol["components"]:
        info = inputs.inventory["components"][component]
        daily = pq.read_table(inputs.litre_directory / f"{component}-daily-litres.parquet")
        by_stream = defaultdict(list)
        for target in daily.to_pylist():
            by_stream[target["stream_code"]].append(target)
        for stream in info["streams"]:
            stream_code = stream["stream_code"]
            rows = by_stream[stream_code]
            days = {row["target_date"]: row for row in rows}
            if len(days) != len(rows):
                raise ValueError("duplicate daily target")
            missing_day = next((day for day in target_days if day not in days), None)
            if missing_day is not None:
                raise ValueError(
                    f"missing daily target for {component}/{stream_code} on {missing_day}"
                )
            counters = CounterHistory(
                read_counter_samples(
                    inputs.source_directory / component / "counters.parquet", stream_code
                ),
                unit=info["unit_review"]["unit"],
            )
            for day in target_days:
                target = days[day]
                split = split_for_day(day, validation, test)
                for delay, hour in scenarios:
                    row, reason = make_example(
                        target, days, counters, hour=hour, delay=delay, protocol=protocol
                    )
                    if row is not None:
                        examples.append({**row, "split": split})
                        continue
                    excluded.append(
                        {
                            "component": component,
                            "household": target["household_code"],
                            "target_date": day,
                            "hour": hour,
                            "delay_minutes": delay,
                            "split": split,
                            "target_status": target["status"],
                            "reason": reason,
                        }
                    )
            if on_stream is not None:
                on_stream(stream_code)
    return examples, excluded
