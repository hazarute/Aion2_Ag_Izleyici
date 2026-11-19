import tempfile
import unittest
from pathlib import Path

from aion2_ag_izleyici.db import Database
from aion2_ag_izleyici.events import METRICS, EventTracker

T = {
    "latency_ms": {"yellow": 100, "red": 200},
    "loss_pct": {"yellow": 1, "red": 10},
    "jitter_ms": {"yellow": 30, "red": 50},
}


class EventTrackerTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Database(Path(self._tmp.name) / "izleyici.db")
        self.addCleanup(self.db.close)
        self.tid = self.db.upsert_target("tcp", "1.2.3.4", 443, "A", "manual")
        self.tr = EventTracker(self.db)

    def _events(self):
        return self.db.events_between(0, 100_000)

    def test_metrics_constant(self):
        self.assertEqual(METRICS, ("latency_ms", "loss_pct", "jitter_ms"))

    def test_consecutive_breaches_merge(self):
        for ts, v in [(1000, 250), (2000, 900), (3000, 300), (4000, 50)]:
            self.tr.observe(self.tid, ts, {"latency_ms": v}, T)
        [e] = self._events()
        self.assertEqual(
            (e["start_ms"], e["end_ms"], e["worst_value"], e["threshold"]),
            (1000, 4000, 900, 200),
        )
        self.assertEqual(e["level"], "red")
        self.assertEqual(e["metric"], "latency_ms")
        self.assertEqual(e["target_id"], self.tid)

    def test_yellow_does_not_create_event(self):
        self.tr.observe(self.tid, 1000, {"latency_ms": 150}, T)
        self.tr.observe(self.tid, 2000, {"latency_ms": 199.9}, T)
        self.assertEqual(self._events(), [])

    def test_none_keeps_state(self):
        for ts, v in [(1000, 250), (2000, None), (3000, 250), (4000, 10)]:
            self.tr.observe(self.tid, ts, {"latency_ms": v}, T)
        [e] = self._events()
        self.assertEqual((e["start_ms"], e["end_ms"]), (1000, 4000))

    def test_none_without_open_event_creates_nothing(self):
        self.tr.observe(self.tid, 1000, {"latency_ms": None}, T)
        self.assertEqual(self._events(), [])

    def test_metrics_independent(self):
        self.tr.observe(self.tid, 1000, {"latency_ms": 250, "loss_pct": 20}, T)
        self.tr.observe(self.tid, 2000, {"latency_ms": 50, "loss_pct": 20}, T)
        events = {e["metric"]: e for e in self._events()}
        self.assertEqual(set(events), {"latency_ms", "loss_pct"})
        self.assertEqual(events["latency_ms"]["end_ms"], 2000)
        self.assertIsNone(events["loss_pct"]["end_ms"])
        self.assertEqual(events["loss_pct"]["threshold"], 10)
        self.assertEqual(events["loss_pct"]["worst_value"], 20)

    def test_targets_independent(self):
        other = self.db.upsert_target("tcp", "5.6.7.8", 443, "B", "manual")
        self.tr.observe(self.tid, 1000, {"latency_ms": 250}, T)
        self.tr.observe(other, 2000, {"latency_ms": 250}, T)
        self.tr.observe(self.tid, 3000, {"latency_ms": 10}, T)
        by_target = {e["target_id"]: e for e in self._events()}
        self.assertEqual(by_target[self.tid]["end_ms"], 3000)
        self.assertIsNone(by_target[other]["end_ms"])

    def test_exactly_red_opens_event(self):
        self.tr.observe(self.tid, 1000, {"latency_ms": 200}, T)
        [e] = self._events()
        self.assertEqual(e["worst_value"], 200)

    def test_instant_event(self):
        event_id = self.tr.instant(None, "warp", 5000, "WARP bağlantısı kesildi")
        [e] = self._events()
        self.assertEqual(e["id"], event_id)
        self.assertEqual((e["start_ms"], e["end_ms"]), (5000, 5000))
        self.assertEqual(e["metric"], "warp")
        self.assertEqual(e["level"], "info")
        self.assertIsNone(e["target_id"])
        self.assertEqual(e["detail"], "WARP bağlantısı kesildi")

    def test_instant_does_not_touch_open_threshold_event(self):
        self.tr.observe(self.tid, 1000, {"latency_ms": 250}, T)
        self.tr.instant(self.tid, "connection", 2000, "x")
        self.tr.observe(self.tid, 3000, {"latency_ms": 10}, T)
        by_metric = {e["metric"]: e for e in self._events()}
        self.assertEqual(by_metric["latency_ms"]["end_ms"], 3000)
        self.assertEqual(by_metric["connection"]["end_ms"], 2000)

    def test_close_all(self):
        self.tr.observe(self.tid, 1000, {"latency_ms": 250, "loss_pct": 20}, T)
        self.tr.close_all(9000)
        self.assertEqual({e["end_ms"] for e in self._events()}, {9000})
        self.tr.observe(self.tid, 10_000, {"latency_ms": 260}, T)
        events = self._events()
        self.assertEqual(len(events), 3)
        newest = events[0]
        self.assertEqual((newest["start_ms"], newest["metric"]), (10_000, "latency_ms"))
        self.assertIsNone(newest["end_ms"])

    def test_close_target(self):
        other = self.db.upsert_target("tcp", "5.6.7.8", 443, "B", "manual")
        self.tr.observe(self.tid, 1000, {"latency_ms": 250, "jitter_ms": 80}, T)
        self.tr.observe(other, 1000, {"latency_ms": 250}, T)
        self.tr.close_target(self.tid, 7000)
        by_target = {}
        for e in self._events():
            by_target.setdefault(e["target_id"], []).append(e)
        self.assertEqual({e["end_ms"] for e in by_target[self.tid]}, {7000})
        self.assertEqual(len(by_target[self.tid]), 2)
        self.assertIsNone(by_target[other][0]["end_ms"])
        # kapatılan hedefte yeni ihlal yeni olay açar
        self.tr.observe(self.tid, 8000, {"latency_ms": 250}, T)
        self.assertEqual(len([e for e in self._events() if e["target_id"] == self.tid]), 3)

    def test_threshold_change_while_open(self):
        self.tr.observe(self.tid, 1000, {"latency_ms": 250}, T)
        raised = {**T, "latency_ms": {"yellow": 100, "red": 400}}
        # 300 < yeni red (400): olay kapanır, saklanan eşik ilk değer kalır
        self.tr.observe(self.tid, 2000, {"latency_ms": 300}, raised)
        [e] = self._events()
        self.assertEqual((e["end_ms"], e["threshold"]), (2000, 200))

    def test_threshold_change_takes_effect_immediately(self):
        raised = {**T, "latency_ms": {"yellow": 100, "red": 400}}
        self.tr.observe(self.tid, 1000, {"latency_ms": 300}, raised)
        self.assertEqual(self._events(), [])
        self.tr.observe(self.tid, 2000, {"latency_ms": 300}, T)
        [e] = self._events()
        self.assertEqual((e["start_ms"], e["threshold"]), (2000, 200))

    def test_ignored_keys_and_missing_thresholds(self):
        self.tr.observe(self.tid, 1000, {"warp": 999, "latency_ms": 250, "loss_pct": 99},
                        {"latency_ms": T["latency_ms"]})
        [e] = self._events()
        self.assertEqual(e["metric"], "latency_ms")

    def test_worst_written_only_when_increased(self):
        calls = []
        original = self.db.update_event_worst
        self.db.update_event_worst = lambda i, w: (calls.append(w), original(i, w))[1]
        for ts, v in [(1000, 250), (2000, 250), (3000, 240), (4000, 300), (5000, 300)]:
            self.tr.observe(self.tid, ts, {"latency_ms": v}, T)
        self.assertEqual(calls, [300])
        [e] = self._events()
        self.assertEqual(e["worst_value"], 300)

    def test_non_numeric_values_treated_as_missing(self):
        self.tr.observe(self.tid, 1000, {"latency_ms": 250}, T)
        for bad in ("abc", float("nan"), True):
            self.tr.observe(self.tid, 2000, {"latency_ms": bad}, T)
        [e] = self._events()
        self.assertIsNone(e["end_ms"])
        self.assertEqual(e["worst_value"], 250)


if __name__ == "__main__":
    unittest.main()
