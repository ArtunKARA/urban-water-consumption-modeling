"""As-of features and bounded-label evaluation for a declared UTC archive replay."""

import math
from bisect import bisect_left
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal, localcontext
from statistics import mean, median, pstdev

from urban_water_research.counter_days import _boundary
from urban_water_research.forecast.counter_protocol import METHODS as METHODS
from urban_water_research.forecast.counter_protocol import load_protocol as load_protocol
from urban_water_research.forecast.counter_protocol import validate_delay as validate_delay
from urban_water_research.forecast.metrics import bounded_errors as bounded_errors

HISTORY = (
    "weekday",
    "month",
    "annual_sin",
    "annual_cos",
    "lag_previous_day",
    "lag_week",
    "mean7",
    "mean28",
    "median28",
    "std28",
    "known7",
    "known28",
    "bounded28",
)
INTRADAY = (
    "increment_lower",
    "increment_upper",
    "elapsed_hours",
    "sample_age_minutes",
    "intraday_usable",
    "sampling_gaps",
)


class CounterHistory:
    def __init__(self, samples, *, unit):
        if unit not in {"m3", "L"}:
            raise ValueError("counter history requires an explicit supported volume unit")
        self.unit = unit
        self.litre_factor = Decimal(1000 if unit == "m3" else 1)
        self.samples = samples
        self.clocks = [s.time for s in samples]
        if any(t.tzinfo is None or t.utcoffset() is None for t in self.clocks):
            raise ValueError("counter history requires offset-aware sample clocks")
        if any(b <= a for a, b in zip(self.clocks, self.clocks[1:], strict=False)):
            raise ValueError("counter history clocks must be strictly increasing")
        self.bad, self.decreases, self.gaps = [0], [0], [0]
        identities = set()
        for i, sample in enumerate(samples):
            if (
                not isinstance(sample.event_id, str)
                or not sample.event_id
                or sample.event_id in identities
            ):
                raise ValueError("counter history requires distinct nonempty event identities")
            identities.add(sample.event_id)
            if sample.value is not None and (
                not isinstance(sample.value, Decimal)
                or not sample.value.is_finite()
                or sample.value < 0
            ):
                raise ValueError("counter history requires finite nonnegative exact decimals")
            prior = samples[i - 1] if i else None
            self.bad.append(self.bad[-1] + (sample.value is None or sample.clock_conflict))
            self.decreases.append(
                self.decreases[-1]
                + bool(
                    prior
                    and prior.value is not None
                    and sample.value is not None
                    and sample.value < prior.value
                )
            )
            self.gaps.append(
                self.gaps[-1] + bool(prior and (sample.time - prior.time).total_seconds() > 630)
            )

    def intraday(self, as_of, delay_minutes):
        validate_delay(delay_minutes)
        if as_of.tzinfo is None or as_of.utcoffset() != timedelta(0):
            raise ValueError("intraday issuance requires an explicit UTC clock")
        cutoff = as_of - timedelta(minutes=delay_minutes)
        last = bisect_left(self.clocks, cutoff) - 1  # Strictly before, including zero-delay case.
        empty = {k: None for k in INTRADAY}
        empty["intraday_usable"] = 0.0
        if last < 0:
            return empty, None, None
        start = datetime.combine(as_of.date(), time(), UTC)
        bound = _boundary(self.samples, self.clocks, start, 630)
        if (
            bound.reason
            or bound.left is None
            or bound.right is None
            or bound.right > last
            or self.clocks[last] < start
        ):
            return empty, None, None
        left = bound.left
        if (
            self.bad[last + 1] != self.bad[left]
            or self.decreases[last + 1] != self.decreases[left + 1]
        ):
            return empty, None, None
        with localcontext() as ctx:
            ctx.prec = 100
            current = self.samples[last].value
            lower = max(Decimal(0), current - bound.upper) * self.litre_factor
            upper = (current - bound.lower) * self.litre_factor
        if upper < lower:
            return empty, None, None
        available = self.clocks[last] + timedelta(minutes=delay_minutes)
        if available >= as_of:
            raise ValueError("intraday feature is unavailable at issuance")
        return (
            {
                "increment_lower": float(lower),
                "increment_upper": float(upper),
                "elapsed_hours": (self.clocks[last] - start).total_seconds() / 3600,
                "sample_age_minutes": (as_of - self.clocks[last]).total_seconds() / 60,
                "intraday_usable": 1.0,
                "sampling_gaps": float(self.gaps[last + 1] - self.gaps[left + 1]),
            },
            available,
            self.samples[last].event_id,
        )


def make_example(target, days, counters, *, hour, delay, protocol):
    validate_delay(delay)
    if type(hour) is not int or not 0 <= hour <= 23:
        raise ValueError("issuance hour must be an integer between 0 and 23")
    day = target["target_date"]
    as_of = datetime.combine(day - timedelta(days=1), time(hour), UTC)
    history = []
    for offset in range(2, protocol["lookback_days"] + 2):
        record = days.get(day - timedelta(days=offset))
        ready = None if record is None else record["label_available_at_sample_clock"]
        if ready is not None and ready + timedelta(minutes=delay) < as_of:
            history.append((offset, record, ready + timedelta(minutes=delay)))
    points = {
        offset: float(r["point_target_liters"])
        for offset, r, _ in history
        if r["status"] == "exact_counter"
    }
    if len(points) < protocol["minimum_exact_history_days"]:
        return None, "insufficient_past_exact_days"
    recent = [v for k, v in points.items() if k <= 8]
    values = list(points.values())
    cycle = 2 * math.pi * day.timetuple().tm_yday / 365.25
    features = {
        "weekday": float(day.weekday()),
        "month": float(day.month),
        "annual_sin": math.sin(cycle),
        "annual_cos": math.cos(cycle),
        "lag_previous_day": points.get(2),
        "lag_week": points.get(7),
        "mean7": mean(recent) if recent else None,
        "mean28": mean(values),
        "median28": median(values),
        "std28": pstdev(values),
        "known7": float(len(recent)),
        "known28": float(len(points)),
        "bounded28": float(sum(r["status"] == "bounded_counter" for _, r, _ in history)),
    }
    intraday, latest, event_id = counters.intraday(as_of, delay)
    features.update(intraday)
    latest = max([t for _, _, t in history] + ([latest] if latest else []))
    if latest >= as_of:
        raise ValueError("history feature is unavailable at issuance")
    label_available = target["label_available_at_sample_clock"]
    return {
        "household": target["household_code"],
        "component": target["component"],
        "target_date": day,
        "hour": hour,
        "delay_minutes": delay,
        "as_of": as_of,
        "latest_assumed_feature_available_at": latest,
        "intraday_last_event_id": event_id,
        "label_available_at": None
        if label_available is None
        else label_available + timedelta(minutes=delay),
        "archive_received_at": target["archive_received_at"],
        "target_status": target["status"],
        "target_point_liters": target["point_target_liters"],
        "target_lower_liters": target["volume_lower_liters"],
        "target_upper_liters": target["volume_upper_liters"],
        "baseline_liters": points.get(7, mean(values)),
        "baseline_used_fallback": 7 not in points,
        **{"f_" + k: v for k, v in features.items()},
    }, None


def select_fit(rows, *, origin, holdouts=()):
    return [
        r
        for r in rows
        if r["household"] not in holdouts
        and r["as_of"] < origin
        and r["target_date"] < origin.date()
        and r["target_status"] == "exact_counter"
        and r["label_available_at"] is not None
        and r["label_available_at"] < origin
    ]
