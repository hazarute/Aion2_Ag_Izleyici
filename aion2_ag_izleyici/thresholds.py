"""Katmanlı (sarı/kırmızı) eşik tablosu ve uyarı takibi (Faz 2)."""

import logging
import math
import threading
from typing import Callable, Optional

from .db import Database

log = logging.getLogger("aion2_ag_izleyici")

# (katman, ölçüm) -> (sarı, kırmızı); karşılaştırma ">="
LAYER_THRESHOLDS: dict[tuple[str, str], tuple[float, float]] = {
    ("main", "latency_ms"): (80, 150),
    ("main", "silence_ms"): (1500, 3000),
    ("main", "jitter_ms"): (30, 50),
    ("main", "loss_pct"): (1, 10),
    ("router", "latency_ms"): (5, 20),
    ("router", "jitter_ms"): (30, 50),
    ("router", "loss_pct"): (1, 10),
    ("internet", "latency_ms"): (60, 150),
    ("internet", "jitter_ms"): (30, 50),
    ("internet", "loss_pct"): (1, 10),
    ("nic", "errors_per_min"): (1, 11),   # dakikada >0 sarı, >10 kırmızı
    ("host", "cpu_psi"): (20, 50),
    ("host", "mem_psi"): (5, 20),
    ("host", "disk_busy_pct"): (80, 95),   # io_psi artık uyarı üretmez: io_uring bekleyenleri şişirir
    ("host", "gpu_temp_c"): (80, 88),
    ("route", "hop_increase_ms"): (30, 80),
    ("route", "hop_loss_pct"): (5, 20),
}

# Yalnız raporda etiketlemek için (paket kaydındaki sessizlik aralığı)
PCAP_GAP_MS = (1500, 3000)


def _as_number(value) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    return value


def layer_tier(layer: str, metric: str, value: Optional[float]) -> str:
    """'ok' | 'yellow' | 'red' | 'unknown' (değer yok ya da eşik tanımsız)."""
    limits = LAYER_THRESHOLDS.get((layer, metric))
    number = _as_number(value)
    if limits is None or number is None:
        return "unknown"
    if number >= limits[1]:
        return "red"
    if number >= limits[0]:
        return "yellow"
    return "ok"


class AlertTracker:
    """(katman, ölçüm, anahtar) başına en çok bir açık uyarı satırı tutar.

    Eşik tek örnekle aşılınca uyarı açılır; açıkken kötüleşen değer `worst_value`'yu,
    kırmızıya çıkış seviyeyi günceller (seviye düşmez). Ardışık CLOSE_AFTER_CLEAR temiz
    örnekle kapanır; bitiş zamanı eşiğin altındaki ilk örnektir. Ölçüm ve yol takibi
    iş parçacıkları aynı nesneyi kullanır; iç durum bir kilitle korunur.
    """

    CLOSE_AFTER_CLEAR = 2

    def __init__(self, db: Database,
                 on_red: Optional[Callable[[int, int, str], None]] = None):
        self._db = db
        self._on_red = on_red
        self._lock = threading.Lock()
        # (layer, metric, key) -> {id, level, worst, clear, first_clear_ms}
        self._open: dict[tuple[str, str, str], dict] = {}

    def observe(self, ts_ms: int, layer: str, metric: str, key: str,
                value: Optional[float], target_id: Optional[int] = None,
                detail: str = "") -> None:
        limits = LAYER_THRESHOLDS.get((layer, metric))
        number = _as_number(value)
        if limits is None or number is None:
            return
        tier = layer_tier(layer, metric, number)
        red_alert = None
        with self._lock:
            state = self._open.get((layer, metric, key))
            if tier == "ok":
                if state is None:
                    return
                if state["clear"] == 0:
                    state["first_clear_ms"] = ts_ms
                state["clear"] += 1
                if state["clear"] >= self.CLOSE_AFTER_CLEAR:
                    self._db.close_alert(state["id"], state["first_clear_ms"])
                    del self._open[(layer, metric, key)]
                return
            threshold = limits[1] if tier == "red" else limits[0]
            if state is None:
                alert_id = self._db.open_alert(layer, metric, key, tier, ts_ms, number,
                                               threshold, target_id, detail)
                self._open[(layer, metric, key)] = {
                    "id": alert_id, "level": tier, "worst": number,
                    "clear": 0, "first_clear_ms": ts_ms}
                if tier == "red":
                    red_alert = alert_id
            else:
                state["clear"] = 0
                changes = {}
                if tier == "red" and state["level"] != "red":
                    state["level"] = "red"
                    changes["level"] = "red"
                    changes["threshold"] = threshold
                    red_alert = state["id"]
                if number > state["worst"]:
                    state["worst"] = number
                    changes["worst_value"] = number
                if changes:
                    self._db.update_alert(state["id"], **changes)
        if red_alert is not None and self._on_red is not None:
            try:
                self._on_red(red_alert, ts_ms, layer)
            except Exception:
                log.warning("Kırmızı uyarı geri çağrısı başarısız oldu", exc_info=True)

    def close_key(self, ts_ms: int, layer: str, metric: Optional[str], key: str) -> None:
        """Girdisi kaybolan (soket kapandı, hedef kalktı...) açık uyarıları `ts_ms`'de kapatır.

        `metric` None ise o katman ve anahtarın tüm ölçümleri kapanır.
        """
        with self._lock:
            for open_key in [k for k in self._open
                             if k[0] == layer and k[2] == key and (metric is None or k[1] == metric)]:
                self._db.close_alert(self._open.pop(open_key)["id"], ts_ms)

    def close_all(self, ts_ms: int) -> None:
        with self._lock:
            for state in self._open.values():
                self._db.close_alert(state["id"], ts_ms)
            self._open.clear()
