"""Eşik olaylarının açılması, birleştirilmesi ve kapanması."""

import math
import threading
from typing import Optional

from .db import Database

METRICS = ("latency_ms", "loss_pct", "jitter_ms")


def _as_number(value) -> Optional[float]:
    """Sayısal olmayan, bool veya NaN değerleri 'ölçüm yok' sayar."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    return value


class EventTracker:
    """Her (hedef, ölçüm) için kırmızı eşik ihlallerini tek olayda birleştirir."""

    def __init__(self, db: Database):
        self._db = db
        self._lock = threading.Lock()
        # (target_id, metric) -> [event_id, worst]
        self._open: dict[tuple[int, str], list] = {}

    def observe(self, target_id: int, ts_ms: int, values: dict,
                thresholds: dict) -> None:
        with self._lock:
            for metric in METRICS:
                value = _as_number(values.get(metric))
                limits = thresholds.get(metric)
                if value is None or not limits or "red" not in limits:
                    continue
                red = limits["red"]
                key = (target_id, metric)
                state = self._open.get(key)
                if value >= red:
                    if state is None:
                        event_id = self._db.open_event(
                            target_id, metric, "red", ts_ms, value, red, "")
                        self._open[key] = [event_id, value]
                    elif value > state[1]:
                        state[1] = value
                        self._db.update_event_worst(state[0], value)
                elif state is not None:
                    self._db.close_event(state[0], ts_ms)
                    del self._open[key]

    def instant(self, target_id: Optional[int], metric: str, ts_ms: int,
                detail: str) -> int:
        event_id = self._db.open_event(target_id, metric, "info", ts_ms,
                                       None, None, detail)
        self._db.close_event(event_id, ts_ms)
        return event_id

    def close_target(self, target_id: int, ts_ms: int) -> None:
        with self._lock:
            for key in [k for k in self._open if k[0] == target_id]:
                self._db.close_event(self._open.pop(key)[0], ts_ms)

    def close_all(self, ts_ms: int) -> None:
        with self._lock:
            for event_id, _worst in self._open.values():
                self._db.close_event(event_id, ts_ms)
            self._open.clear()
