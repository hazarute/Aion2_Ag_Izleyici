import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

from aion2_ag_izleyici.db import SCHEMA_VERSION, Database, MeasurementRow

DAY_MS = 86_400_000


def _row(ts_ms, target_id, **kw):
    base = dict(ts_ms=ts_ms, target_id=target_id, ok=True, rtt_ms=10.0,
                jitter_ms=1.0, loss_pct=0.0, warp="disconnected", tier="ok")
    base.update(kw)
    return MeasurementRow(**base)


class DatabaseTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Database(Path(self._tmp.name) / "izleyici.db")
        self.addCleanup(self.db.close)

    def _target(self, source="manual", host="1.2.3.4"):
        return self.db.upsert_target("tcp", host, 443, "A", source)

    def test_schema_version(self):
        self.assertEqual(SCHEMA_VERSION, 1)
        self.assertEqual(self.db.conn.execute("PRAGMA user_version").fetchone()[0], 1)

    def test_wal_mode(self):
        self.assertEqual(self.db.conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")

    def test_creates_missing_parent_directory(self):
        path = Path(self._tmp.name) / "yok" / "alt" / "izleyici.db"
        db = Database(path)
        self.addCleanup(db.close)
        self.assertTrue(path.exists())

    def test_upsert_target_is_idempotent(self):
        a = self.db.upsert_target("tcp", "1.2.3.4", 443, "A", "manual")
        b = self.db.upsert_target("tcp", "1.2.3.4", 443, "B", "manual")
        self.assertEqual(a, b)
        targets = self.db.list_targets()
        self.assertEqual(len(targets), 1)
        self.assertEqual(targets[0]["name"], "B")
        self.assertEqual(
            set(targets[0]),
            {"id", "kind", "name", "host", "port", "source", "enabled", "last_seen_ms"},
        )

    def test_delete_only_manual(self):
        default_id = self._target("default", "9.9.9.9")
        manual_id = self._target("manual", "1.1.1.1")
        self.db.insert_measurements([_row(1000, manual_id), _row(1000, default_id)])
        self.assertFalse(self.db.delete_target(default_id))
        self.assertTrue(self.db.delete_target(manual_id))
        self.assertEqual([t["id"] for t in self.db.list_targets()], [default_id])
        remaining = self.db.conn.execute(
            "SELECT target_id FROM measurements").fetchall()
        self.assertEqual([r[0] for r in remaining], [default_id])

    def test_delete_target_keeps_name_in_event_detail(self):
        tid = self.db.upsert_target("tcp", "192.0.2.10", 80, "Elle", "manual")
        empty = self.db.open_event(tid, "latency_ms", "red", 1000, 250.0, 200.0, "")
        filled = self.db.open_event(tid, "connection", "info", 2000, None, None, "önceki not")
        icmp = self.db.upsert_target("icmp", "192.0.2.11", None, "Ping", "manual")
        no_port = self.db.open_event(icmp, "latency_ms", "red", 3000, 250.0, 200.0, "")
        other = self._target("default", "9.9.9.9")
        untouched = self.db.open_event(other, "latency_ms", "red", 4000, 250.0, 200.0, "")
        self.assertTrue(self.db.delete_target(tid))
        self.assertTrue(self.db.delete_target(icmp))
        by_id = {e["id"]: e for e in self.db.events_between(0, 10_000)}
        self.assertEqual(by_id[empty]["detail"], "Silinen hedef: Elle (192.0.2.10:80)")
        self.assertEqual(by_id[filled]["detail"],
                         "önceki not | Silinen hedef: Elle (192.0.2.10:80)")
        self.assertEqual(by_id[no_port]["detail"], "Silinen hedef: Ping (192.0.2.11)")
        for event_id in (empty, filled, no_port):
            self.assertIsNone(by_id[event_id]["target_id"])
            self.assertIsNone(by_id[event_id]["target_name"])
        self.assertEqual(by_id[untouched]["detail"], "")       # başka hedefin olayı değişmez
        self.assertEqual(by_id[untouched]["target_id"], other)

    def test_refused_delete_does_not_touch_event_detail(self):
        default_id = self._target("default", "9.9.9.9")
        eid = self.db.open_event(default_id, "latency_ms", "red", 1000, 250.0, 200.0, "")
        self.assertFalse(self.db.delete_target(default_id))
        e = self.db.events_between(0, 10_000)[0]
        self.assertEqual((e["id"], e["target_id"], e["detail"]), (eid, default_id, ""))

    def test_insert_and_series_since(self):
        tid = self._target()
        self.db.insert_measurements(
            [_row(3000, tid), _row(1000, tid), _row(2000, tid, ok=False, rtt_ms=None)])
        series = self.db.series_since(1500)
        self.assertEqual([r.ts_ms for r in series[tid]], [2000, 3000])
        self.assertIsInstance(series[tid][0], MeasurementRow)
        self.assertIs(series[tid][0].ok, False)
        self.assertIsNone(series[tid][0].rtt_ms)

    def test_view_local_time(self):
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "Europe/Istanbul"
        time.tzset()
        try:
            tid = self._target()
            self.db.insert_measurements([_row(1795038963000, tid)])
            row = self.db.conn.execute(
                "SELECT local_time FROM v_measurements").fetchone()
            self.assertEqual(row[0], "2026-11-19 00:56:03")
        finally:
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

    def test_event_open_update_close(self):
        tid = self._target()
        eid = self.db.open_event(tid, "latency_ms", "red", 1000, 250.0, 200.0, "")
        self.db.update_event_worst(eid, 900.0)
        self.db.close_event(eid, 5000)
        e = self.db.events_between(0, 10_000)[0]
        self.assertEqual((e["worst_value"], e["end_ms"]), (900.0, 5000))
        self.assertIsNotNone(e["end_local"])
        self.assertIsNotNone(e["start_local"])
        self.assertEqual(e["target_name"], "A")

    def test_reopen_event_clears_end_and_touches_nothing_else(self):
        tid = self._target()
        eid = self.db.open_event(tid, "latency_ms", "red", 1000, 250.0, 200.0, "ayrıntı")
        self.db.close_event(eid, 5000)
        before = self.db.events_between(0, 10_000)[0]
        self.assertEqual(before["end_ms"], 5000)
        self.assertTrue(self.db.reopen_event(eid))
        after = self.db.events_between(0, 10_000)[0]
        self.assertIsNone(after["end_ms"])
        self.assertIsNone(after["end_local"])
        for key in ("id", "target_id", "metric", "level", "start_ms", "start_local",
                    "worst_value", "threshold", "detail"):
            self.assertEqual(after[key], before[key], key)
        self.db.close_event(eid, 7000)
        self.assertEqual(self.db.events_between(0, 10_000)[0]["end_ms"], 7000)

    def test_reopen_event_is_noop_when_open_or_missing(self):
        tid = self._target()
        eid = self.db.open_event(tid, "latency_ms", "red", 1000, 250.0, 200.0, "")
        self.assertTrue(self.db.reopen_event(eid))          # zaten açık
        self.assertIsNone(self.db.events_between(0, 10_000)[0]["end_ms"])
        self.assertFalse(self.db.reopen_event(424242))      # yok
        self.assertEqual(len(self.db.events_between(0, 10_000)), 1)

    def test_events_between_returns_host_and_port(self):
        tid = self._target()
        self.db.open_event(tid, "latency_ms", "red", 1000, 250.0, 200.0, "")
        self.db.open_event(None, "warp", "info", 2000, None, None, "WARP")
        by_metric = {e["metric"]: e for e in self.db.events_between(0, 10_000)}
        self.assertEqual((by_metric["latency_ms"]["host"], by_metric["latency_ms"]["port"]),
                         ("1.2.3.4", 443))
        self.assertEqual((by_metric["warp"]["host"], by_metric["warp"]["port"]), (None, None))

    def test_events_between_overlap(self):
        tid = self._target()
        eid = self.db.open_event(tid, "latency_ms", "red", 1000, 250.0, 200.0, "")
        self.db.close_event(eid, 5000)
        self.assertEqual(len(self.db.events_between(4000, 9000)), 1)
        self.assertEqual(len(self.db.events_between(6000, 9000)), 0)

    def test_close_dangling_events(self):
        tid = self._target()
        eid = self.db.open_event(tid, "connection", "red", 1000, None, None, "")
        self.db.insert_measurements([_row(7000, tid)])
        self.assertEqual(self.db.close_dangling_events(), 1)
        e = self.db.events_between(0, 10_000)[0]
        self.assertEqual(e["id"], eid)
        self.assertEqual(e["end_ms"], 7000)

    def test_settings_blob_roundtrip(self):
        self.assertEqual(self.db.get_setting_blob(), {})
        self.db.save_setting_blob({"interval_s": 5})
        self.assertEqual(self.db.get_setting_blob(), {"interval_s": 5})

    def test_purge_old(self):
        tid = self._target()
        now = 10 * DAY_MS
        self.db.insert_measurements(
            [_row(now - 1 * DAY_MS, tid), _row(now - 9 * DAY_MS, tid)])
        old = self.db.open_event(tid, "latency_ms", "red", now - 100 * DAY_MS, 1.0, 1.0, "")
        self.db.close_event(old, now - 100 * DAY_MS + 1000)
        recent = self.db.open_event(tid, "latency_ms", "red", now - 1 * DAY_MS, 1.0, 1.0, "")
        self.db.close_event(recent, now - 1 * DAY_MS + 1000)
        self.assertEqual(self.db.purge_old(now, 7, 90), (1, 1))

    def test_insert_batch_with_deleted_target_keeps_live_rows(self):
        dead = self._target("manual", "1.1.1.1")
        live = self._target("default", "9.9.9.9")
        self.assertTrue(self.db.delete_target(dead))
        self.db.insert_measurements([_row(1000, dead), _row(1000, live)])
        rows = self.db.conn.execute(
            "SELECT target_id FROM v_measurements").fetchall()
        self.assertEqual([r[0] for r in rows], [live])
        self.assertEqual(len(self.db.series_since(0)[live]), 1)

    def test_measurements_between_pages_without_gaps_or_duplicates(self):
        a = self._target("manual", "1.1.1.1")
        b = self._target("manual", "2.2.2.2")
        # Aynı ts_ms'i paylaşan satırlar sayfa sınırına denk gelsin (sayfa boyutu 3).
        batch = [_row(ts, tid, rtt_ms=float(ts + tid))
                 for ts in (1000, 2000, 2000, 3000, 4000, 4000, 4000, 9000)
                 for tid in (a, b)]
        self.db.insert_measurements(batch)
        expected = [
            (r[0], r[1]) for r in self.db.conn.execute(
                "SELECT ts_ms, id FROM measurements "
                "WHERE ts_ms BETWEEN 2000 AND 4000 ORDER BY ts_ms, id")
        ]
        rows = list(self.db.measurements_between(2000, 4000, page_size=3))
        self.assertEqual([(r["ts_ms"], r["id"]) for r in rows], expected)
        self.assertEqual(len(rows), 12)
        self.assertEqual(len({r["id"] for r in rows}), 12)
        self.assertIn("local_time", rows[0])
        self.assertEqual(rows[0]["target_name"], "A")

    def test_measurements_between_does_not_hold_lock_while_suspended(self):
        tid = self._target()
        self.db.insert_measurements([_row(1000 + i, tid) for i in range(10)])
        gen = self.db.measurements_between(0, 10_000, page_size=3)
        first = next(gen)
        done = threading.Event()

        def writer():
            self.db.insert_measurements([_row(5000, tid)])
            done.set()

        t = threading.Thread(target=writer, daemon=True)
        t.start()
        self.assertTrue(done.wait(timeout=3), "yazma kilitte takıldı")
        rest = list(gen)
        self.assertEqual(first["ts_ms"], 1000)
        self.assertEqual(len(rest), 10)  # ilk satır dışında 9 eski + yazılan yeni satır


if __name__ == "__main__":
    unittest.main()
