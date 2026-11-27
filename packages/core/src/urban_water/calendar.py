"""Civil calendar boundaries with explicit treatment of DST folds and gaps."""

from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo


@lru_cache(maxsize=4096)
def civil_day_start(day: date, zone: ZoneInfo) -> datetime:
    """Earliest UTC boundary for a civil date; resolve midnight folds/gaps explicitly."""
    naive = datetime.combine(day, time.min)
    guesses = [naive.replace(tzinfo=zone, fold=fold).astimezone(UTC) for fold in (0, 1)]
    valid = [g for g in guesses if g.astimezone(zone).replace(tzinfo=None) == naive]
    if valid:
        return min(valid)
    # A skipped midnight/date has no exact wall-clock representation. Find the transition
    # instead of normalizing to an arbitrary minute inside the new civil date.
    low, high = sorted(guesses)
    while high - low > timedelta(microseconds=1):
        middle = low + (high - low) / 2
        if middle.astimezone(zone).date() >= day:
            high = middle
        else:
            low = middle
    return high
