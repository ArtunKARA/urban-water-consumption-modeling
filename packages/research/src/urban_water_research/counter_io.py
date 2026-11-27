"""Exact counter input shared by daily inspection and retrospective experiments."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from urban_water_research.counter_days import CounterSample


def read_counter_samples(path, stream_code):
    table = pq.read_table(
        path,
        filters=[("stream_code", "=", stream_code)],
        columns=["occurred_at", "counter_value", "event_id", "quality_flags"],
    )
    if not pa.types.is_timestamp(table["occurred_at"].type) or not table["occurred_at"].type.tz:
        raise ValueError("source counter timestamps require an explicit timezone")
    if not pa.types.is_decimal(table["counter_value"].type):
        raise ValueError("source counter values require an exact Arrow decimal type")
    if table["occurred_at"].null_count:
        raise ValueError("source counter timestamps cannot be missing")
    clocks = pc.cast(
        pc.cast(table["occurred_at"], pa.timestamp("us", tz="UTC"), safe=True), pa.int64()
    ).to_pylist()
    values = pc.cast(table["counter_value"], pa.string()).to_pylist()
    identities = table["event_id"].to_pylist()
    issues = table["quality_flags"].to_pylist()
    epoch = datetime(1970, 1, 1, tzinfo=UTC)
    return [
        CounterSample(
            epoch + timedelta(microseconds=clock),
            Decimal(value) if value is not None else None,
            identity,
            "text_epoch_clock_mismatch" in flags,
        )
        for clock, value, identity, flags in zip(clocks, values, identities, issues, strict=True)
    ]
