"""Eşik olaylarının açılması, birleştirilmesi ve kapanması."""

import math
import threading
from typing import Optional

from .db import Database

METRICS = ("latency_ms", "loss_pct", "jitter_ms")
MERGE_GAP_MS = 10_000


def _as_number(value) -> Optional[float]:
    """Sayısal olmayan, bool veya NaN değerleri 'ölçüm yok' sayar."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    return value


class EventTracker:
    """Her (hedef, ölçüm) için kırmızı eşik ihlallerini tek olayda birleştirir.

    Eşiğin altına kısa süreliğine inip tekrar çıkan ölçüm yeni olay açmaz: kapanan
    olay MERGE_GAP_MS içinde yeniden ihlal gelirse yeniden açılır (bitiş zamanı yine
    "eşiğin altındaki ilk örnek"tir; aradaki düşüş olayın aralığına dahildir).
    """

    def __init__(self, db: Database):
        self._db = db
        self._lock = threading.Lock()
        # (target_id, metric) -> [event_id, worst, threshold]
        self._open: dict[tuple[int, str], list] = {}
        # (target_id, metric) -> (event_id, end_ms, worst, threshold); yalnızca bellekte
        self._closed: dict[tuple[int, str], tuple] = {}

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
                        self._breach(key, ts_ms, value, red)
                    elif value > state[1]:
                        state[1] = value
                        self._db.update_event_worst(state[0], value)
                elif state is not None:
                    self._db.close_event(state[0], ts_ms)
                    del self._open[key]
                    if state[2] == red:   # eşik değiştiyse eski olayla birleştirilmez
                        self._closed[key] = (state[0], ts_ms, state[1], red)

    def _breach(self, key: tuple[int, str], ts_ms: int, value, red) -> None:
        closed = self._closed.pop(key, None)
        if (closed is not None and closed[3] == red
                and 0 <= ts_ms - closed[1] <= MERGE_GAP_MS
                and self._db.reopen_event(closed[0])):
            event_id, worst = closed[0], closed[2]
            if value > worst:
                worst = value
                self._db.update_event_worst(event_id, value)
            self._open[key] = [event_id, worst, red]
            return
        event_id = self._db.open_event(key[0], key[1], "red", ts_ms, value, red, "")
        self._open[key] = [event_id, value, red]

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
            for key in [k for k in self._closed if k[0] == target_id]:
                del self._closed[key]

    def close_all(self, ts_ms: int) -> None:
        with self._lock:
            for event_id, _worst, _threshold in self._open.values():
                self._db.close_event(event_id, ts_ms)
            self._open.clear()
            self._closed.clear()
