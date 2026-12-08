"""Causal feature projection shared by preparation and replay inference."""

from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from math import isfinite

from .. import replay  # noqa: F401

# replay configures imports for the existing flat exercises package.
from window_features import FEATURE_NAMES, FEATURE_SCHEMA


WINDOW = timedelta(seconds=5)
HISTORY_SIZE = 12
HORIZON_START = timedelta(seconds=25)
HORIZON_END = timedelta(seconds=30)
HISTORY_FIELDS = ("request_count", "unique_ips", "top_path_share", "mean_request_time")
FORECAST_FEATURES = tuple(
    f"t-{HISTORY_SIZE - 1 - index}.{name}"
    for index in range(HISTORY_SIZE)
    for name in HISTORY_FIELDS
)


def utc(value: str) -> datetime:
    time = datetime.fromisoformat(value)
    if time.tzinfo is None:
        raise ValueError(f"Временная отметка без часового пояса: {value}")
    return time.astimezone(timezone.utc)


def horizon(decision: datetime) -> tuple[datetime, datetime]:
    return decision + HORIZON_START, decision + HORIZON_END


class InputHistory:
    """Consume the already-issued slices in order without revising past windows."""

    def __init__(self):
        self.history = defaultdict(lambda: deque(maxlen=HISTORY_SIZE))
        self.last = {}
        self.max_history = 0

    def append(self, row):
        start, end, decision = (utc(row[field]) for field in ("window_start", "window_end", "decision_at"))
        if start.microsecond or start.second % 5 or end - start != WINDOW or decision < end:
            raise ValueError("Нарушена временная схема пятиисекундного окна")
        if row["feature_schema"] != FEATURE_SCHEMA:
            raise ValueError("Неизвестная схема исходных признаков")
        key = row["run_id"], row["server_id"]
        slots = self.history[key]
        if key in self.last:
            previous_end, previous_decision = self.last[key]
            if start < previous_end or decision <= previous_decision:
                raise ValueError("Нарушен порядок окон источника")
            if start != previous_end:
                slots.clear()
        self.last[key] = end, decision

        if row["data_quality"]["log_coverage"] != "complete":
            slots.clear()
            return None, None
        values = row["features"]
        current = [values.get(name) for name in FEATURE_NAMES]
        if any(type(value) not in (int, float) or not isfinite(value) for value in current):
            slots.clear()
            return None, None
        slots.append([values[name] for name in HISTORY_FIELDS])
        self.max_history = max(self.max_history, len(slots))
        if len(slots) < HISTORY_SIZE:
            return current, None
        return current, [value for slot in slots for value in slot]
