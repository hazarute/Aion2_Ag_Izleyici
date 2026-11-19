import tempfile
import unittest
from pathlib import Path

from aion2_ag_izleyici.db import Database
from aion2_ag_izleyici.events import MERGE_GAP_MS, METRICS, EventTracker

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


class EventMergeGapTest(unittest.TestCase):
    """I2: kısa aralıkla art arda gelen ihlaller aynı olayı yeniden açar."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Database(Path(self._tmp.name) / "izleyici.db")
        self.addCleanup(self.db.close)
        self.tid = self.db.upsert_target("tcp", "1.2.3.4", 443, "A", "manual")
        self.tr = EventTracker(self.db)

    def _events(self):
        return self.db.events_between(0, 1_000_000)

    def _obs(self, ts, value, metric="latency_ms", tid=None, limits=T):
        self.tr.observe(self.tid if tid is None else tid, ts, {metric: value}, limits)

    def test_constant(self):
        self.assertEqual(MERGE_GAP_MS, 10_000)

    def test_breach_dip_breach_within_gap_is_one_event(self):
        self._obs(1000, 250)
        self._obs(2000, 100)
        [e] = self._events()
        self.assertEqual(e["end_ms"], 2000)
        self._obs(3000, 300)
        [e] = self._events()
        self.assertIsNone(e["end_ms"])               # yeniden açıldı
        self.assertIsNone(e["end_local"])
        self.assertEqual(e["worst_value"], 300)
        self._obs(4000, 50)
        [e] = self._events()
        self.assertEqual((e["start_ms"], e["end_ms"], e["worst_value"]), (1000, 4000, 300))

    def test_many_flaps_stay_one_event(self):
        for i in range(10):
            self._obs(1000 + i * 2000, 250 + i)
            self._obs(2000 + i * 2000, 100)
        [e] = self._events()
        self.assertEqual((e["start_ms"], e["end_ms"], e["worst_value"]), (1000, 20_000, 259))

    def test_gap_boundary(self):
        self._obs(1000, 250)
        self._obs(2000, 100)               # bitiş 2000
        self._obs(12_000, 250)             # tam 10 sn: birleşir
        self.assertEqual(len(self._events()), 1)
        self._obs(13_000, 100)             # bitiş 13000
        self._obs(23_001, 250)             # 10 sn'den uzun: yeni olay
        events = self._events()
        self.assertEqual(len(events), 2)
        self.assertEqual((events[1]["start_ms"], events[1]["end_ms"]), (1000, 13_000))
        self.assertEqual((events[0]["start_ms"], events[0]["end_ms"]), (23_001, None))

    def test_gap_longer_than_ten_seconds_creates_new_event(self):
        self._obs(1000, 250)
        self._obs(2000, 100)
        self._obs(30_000, 260)
        events = self._events()
        self.assertEqual(len(events), 2)
        self.assertEqual(events[1]["end_ms"], 2000)
        self.assertIsNone(events[0]["end_ms"])

    def test_reopen_keeps_stored_worst_when_new_value_is_lower(self):
        writes = []
        original = self.db.update_event_worst
        self.db.update_event_worst = lambda i, w: (writes.append(w), original(i, w))[1]
        self._obs(1000, 900)
        self._obs(2000, 100)
        self._obs(3000, 250)               # 900'den düşük: yazılmaz
        self._obs(4000, 100)
        self._obs(5000, 950)               # yüksek: yazılır
        self.assertEqual(writes, [950])
        [e] = self._events()
        self.assertEqual(e["worst_value"], 950)

    def test_reopen_bumps_nothing_else(self):
        self._obs(1000, 250)
        self._obs(2000, 100)
        before = self._events()[0]
        self._obs(3000, 250)
        after = self._events()[0]
        for key in ("id", "target_id", "metric", "level", "start_ms", "start_local",
                    "threshold", "detail"):
            self.assertEqual(after[key], before[key], key)
        self.assertEqual(len(self._events()), 1)

    def test_metrics_and_targets_merge_independently(self):
        other = self.db.upsert_target("tcp", "5.6.7.8", 443, "B", "manual")
        self._obs(1000, 250)
        self._obs(2000, 100)
        self._obs(3000, 90, metric="jitter_ms")      # başka ölçü: yeni olay
        self._obs(3000, 250, tid=other)              # başka hedef: yeni olay
        self._obs(4000, 250)                         # asıl ölçü/hedef: birleşir
        events = self._events()
        self.assertEqual(sorted((e["target_id"], e["metric"], e["start_ms"]) for e in events),
                         sorted([(self.tid, "latency_ms", 1000),
                                 (self.tid, "jitter_ms", 3000),
                                 (other, "latency_ms", 3000)]))
    def test_close_all_clears_remembered_closed_event(self):
        self._obs(1000, 250)
        self._obs(2000, 100)
        self.tr.close_all(2500)
        self._obs(3000, 250)
        self.assertEqual(len(self._events()), 2)

    def test_close_target_clears_remembered_closed_event_for_that_target_only(self):
        other = self.db.upsert_target("tcp", "5.6.7.8", 443, "B", "manual")
        for tid in (self.tid, other):
            self._obs(1000, 250, tid=tid)
            self._obs(2000, 100, tid=tid)
        self.tr.close_target(self.tid, 2500)
        self._obs(3000, 250, tid=self.tid)           # unutuldu: yeni olay
        self._obs(3000, 250, tid=other)              # hatırlanıyor: birleşir
        events = self._events()
        self.assertEqual(len([e for e in events if e["target_id"] == self.tid]), 2)
        self.assertEqual(len([e for e in events if e["target_id"] == other]), 1)

    def test_threshold_change_forgets_closed_event(self):
        raised = {**T, "latency_ms": {"yellow": 100, "red": 400}}
        self._obs(1000, 250)
        self._obs(2000, 300, limits=raised)          # yeni eşiğin altı: kapanır
        self._obs(3000, 500, limits=raised)          # farklı eşik: yeni olay
        events = self._events()
        self.assertEqual(len(events), 2)
        self.assertEqual({e["threshold"] for e in events}, {200, 400})

    def test_threshold_change_after_normal_close_forgets_closed_event(self):
        lowered = {**T, "latency_ms": {"yellow": 50, "red": 120}}
        self._obs(1000, 250)
        self._obs(2000, 100)                         # eski eşikle kapanır (esik 200)
        self._obs(3000, 150, limits=lowered)         # yeni eşik 120: eski olayla birleşmez
        self.assertEqual(len(self._events()), 2)

    def test_reopen_failure_falls_back_to_new_event(self):
        self._obs(1000, 250)
        self._obs(2000, 100)
        self.db.conn.execute("DELETE FROM events")   # örn. saklama süresi temizledi
        self.db.conn.commit()
        self._obs(3000, 260)
        [e] = self._events()
        self.assertEqual((e["start_ms"], e["end_ms"], e["worst_value"]), (3000, None, 260))

    def test_none_keeps_closed_memory_and_instant_does_not_touch_it(self):
        self._obs(1000, 250)
        self._obs(2000, 100)
        self.tr.instant(self.tid, "connection", 2500, "x")
        self._obs(3000, None)
        self._obs(4000, 250)
        self.assertEqual(len([e for e in self._events() if e["metric"] == "latency_ms"]), 1)


if __name__ == "__main__":
    unittest.main()
