"""Local date filtering over the verified account ID-history pagination."""
from datetime import datetime, timezone
import math

HistoryDate = datetime | int | float


def history_timestamp(value: HistoryDate | None) -> float | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        timestamp = value.timestamp()
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            timestamp = float(value)
        except OverflowError:
            raise ValueError('offset_date is outside the supported range') from None
        if timestamp >= 100_000_000_000:
            timestamp /= 1000
    else:
        raise ValueError('offset_date must be a datetime or Unix timestamp')
    if not math.isfinite(timestamp) or timestamp < 0:
        raise ValueError('offset_date must be non-negative and finite')
    return timestamp
