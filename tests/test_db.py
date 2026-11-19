import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from aion2_ag_izleyici import db as db_mod
from aion2_ag_izleyici.db import (SCHEMA_VERSION, Database, DatabaseVersionError,
                                  MeasurementRow)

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
        self.assertEqual(SCHEMA_VERSION, 2)
        self.assertEqual(self.db.conn.execute("PRAGMA user_version").fetchone()[0], 2)
        self.assertEqual(self.db.get_schema_version(), 2)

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


# Görev 13 öncesi (sürüm 1) şemanın birebir kopyası: göç testi gerçek bir v1 → v2 yükseltmesini
# kanıtlasın diye elle kurulur; db.py'deki güncel şemadan türetilmez.
V1_SCHEMA = """
CREATE TABLE IF NOT EXISTS targets (id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL CHECK (kind IN ('game','tcp','dns','icmp')),
  name TEXT NOT NULL, host TEXT NOT NULL, port INTEGER,
  source TEXT NOT NULL CHECK (source IN ('auto','default','manual')),
  enabled INTEGER NOT NULL DEFAULT 1, first_seen_ms INTEGER NOT NULL, last_seen_ms INTEGER,
  UNIQUE (kind, host, port));
CREATE TABLE IF NOT EXISTS measurements (id INTEGER PRIMARY KEY, ts_ms INTEGER NOT NULL,
  target_id INTEGER NOT NULL REFERENCES targets(id),
  ok INTEGER NOT NULL, rtt_ms REAL, jitter_ms REAL, loss_pct REAL, warp TEXT NOT NULL, tier TEXT NOT NULL,
  idle INTEGER NOT NULL DEFAULT 0, rttvar_ms REAL, retrans_total INTEGER, data_segs_out INTEGER, lastrcv_ms INTEGER);
CREATE INDEX IF NOT EXISTS idx_meas_target_ts ON measurements (target_id, ts_ms);
CREATE INDEX IF NOT EXISTS idx_meas_ts ON measurements (ts_ms);
CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, target_id INTEGER REFERENCES targets(id),
  metric TEXT NOT NULL CHECK (metric IN ('latency_ms','loss_pct','jitter_ms','warp','connection')),
  level TEXT NOT NULL, start_ms INTEGER NOT NULL, end_ms INTEGER, start_local TEXT NOT NULL, end_local TEXT,
  worst_value REAL, threshold REAL, detail TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS idx_events_start ON events (start_ms);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE VIEW IF NOT EXISTS v_measurements AS SELECT m.*, datetime(m.ts_ms/1000, 'unixepoch', 'localtime') AS local_time,
  t.name AS target_name, t.kind AS target_kind, t.host, t.port FROM measurements m JOIN targets t ON t.id = m.target_id;
CREATE VIEW IF NOT EXISTS v_events AS SELECT e.*, t.name AS target_name, t.host, t.port FROM events e LEFT JOIN targets t ON t.id = e.target_id;
"""


def make_v1_database(path: Path, *, wal: bool = True) -> dict:
    """Eski (v1) şemayla, içinde ölçüm + olay + ayar olan bir veritabanı kurar."""
    conn = sqlite3.connect(str(path))
    try:
        if wal:
            conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(V1_SCHEMA)
        conn.execute("INSERT INTO targets (id, kind, name, host, port, source, first_seen_ms) "
                     "VALUES (1, 'tcp', 'Discord', 'gateway.discord.gg', 443, 'default', 500)")
        conn.execute("INSERT INTO measurements (ts_ms, target_id, ok, rtt_ms, jitter_ms, loss_pct, "
                     "warp, tier) VALUES (1000, 1, 1, 12.5, 1.0, 0.0, 'connected', 'ok')")
        conn.execute("INSERT INTO measurements (ts_ms, target_id, ok, rtt_ms, jitter_ms, loss_pct, "
                     "warp, tier) VALUES (2000, 1, 0, NULL, NULL, 100.0, 'connected', 'red')")
        conn.execute("INSERT INTO events (target_id, metric, level, start_ms, end_ms, start_local, "
                     "end_local, worst_value, threshold, detail) "
                     "VALUES (1, 'latency_ms', 'red', 1000, 2000, 's', 'e', 300.0, 200.0, 'eski olay')")
        conn.execute("INSERT INTO settings (key, value) VALUES ('app', '{\"interval_s\": 5}')")
        conn.execute("PRAGMA user_version=1")
        conn.commit()
    finally:
        conn.close()
    return {"measurements": 2, "events": 1}


def table_dump(path: Path) -> dict:
    """Bir veritabanının eski veri tablolarının tam içeriği (salt okuma)."""
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return {t: conn.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall()
                for t in ("targets", "measurements", "events", "settings")}
    finally:
        conn.close()


def user_version(path: Path) -> int:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return conn.execute("PRAGMA user_version").fetchone()[0]
    finally:
        conn.close()


def schema_names(conn) -> set:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}


class SchemaMigrationTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.path = self.dir / "izleyici.db"

    def _open(self):
        db = Database(self.path)
        self.addCleanup(db.close)
        return db

    def backups(self):
        return sorted(p.name for p in self.dir.iterdir() if ".v1-yedek" in p.name)

    def test_new_database_opens_directly_as_v2_without_backup(self):
        db = self._open()
        self.assertEqual(user_version(self.path), 2)
        self.assertTrue(db.diagnostics_enabled)
        self.assertLessEqual({"diagnostics", "idx_diag_start", "v_diagnostics"},
                             schema_names(db.conn))
        self.assertEqual(self.backups(), [])

    def test_v1_database_is_backed_up_then_upgraded(self):
        counts = make_v1_database(self.path)
        before = table_dump(self.path)
        self.assertEqual(len(before["measurements"]), counts["measurements"])
        db = self._open()
        backup = self.dir / "izleyici.db.v1-yedek"
        self.assertEqual(self.backups(), ["izleyici.db.v1-yedek"])
        # Yedek eski sürümdeki verinin aynısıdır ve eski şemadadır.
        self.assertEqual(table_dump(backup), before)
        self.assertEqual(user_version(backup), 1)
        conn = sqlite3.connect(f"file:{backup}?mode=ro", uri=True)
        try:
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertNotIn("diagnostics", schema_names(conn))
        finally:
            conn.close()
        # Asıl veritabanında eski veri bozulmadan durur, sürüm 2'dir, tanı yapısı vardır.
        self.assertEqual(user_version(self.path), 2)
        self.assertEqual(table_dump(self.path), before)
        self.assertLessEqual({"diagnostics", "idx_diag_start", "v_diagnostics"},
                             schema_names(db.conn))
        self.assertTrue(db.diagnostics_enabled)
        self.assertEqual(db.get_schema_version(), 2)
        self.assertEqual(db.get_setting_blob(), {"interval_s": 5})

    def test_backup_is_taken_from_a_non_wal_v1_database_too(self):
        make_v1_database(self.path, wal=False)
        before = table_dump(self.path)
        self._open()
        self.assertEqual(table_dump(self.dir / "izleyici.db.v1-yedek"), before)

    def test_second_open_does_not_back_up_again(self):
        make_v1_database(self.path)
        self._open().close()
        self.assertEqual(self.backups(), ["izleyici.db.v1-yedek"])
        self._open()
        self.assertEqual(self.backups(), ["izleyici.db.v1-yedek"])

    def test_existing_backup_is_never_overwritten(self):
        make_v1_database(self.path)
        sentinel = self.dir / "izleyici.db.v1-yedek"
        sentinel.write_bytes(b"onceki yedek")
        (self.dir / "izleyici.db.v1-yedek.2").write_bytes(b"ikinci yedek")
        self._open()
        self.assertEqual(sentinel.read_bytes(), b"onceki yedek")
        self.assertEqual((self.dir / "izleyici.db.v1-yedek.2").read_bytes(), b"ikinci yedek")
        self.assertEqual(self.backups(), ["izleyici.db.v1-yedek", "izleyici.db.v1-yedek.2",
                                          "izleyici.db.v1-yedek.3"])
        self.assertEqual(user_version(self.dir / "izleyici.db.v1-yedek.3"), 1)

    def test_migration_is_a_single_transaction_and_failure_leaves_v1(self):
        make_v1_database(self.path)
        before = table_dump(self.path)
        broken = db_mod._DIAG_STATEMENTS + ("BU GECERLI BIR SQL DEGIL",)
        with mock.patch.object(db_mod, "_DIAG_STATEMENTS", broken), \
                self.assertLogs("aion2_ag_izleyici", level="ERROR"):
            db = self._open()
        self.assertFalse(db.diagnostics_enabled)
        self.assertEqual(db.get_schema_version(), 1)
        self.assertEqual(user_version(self.path), 1)
        # Yarım kalan tablo/indeks/görünüm yok: tek işlem geri alındı.
        self.assertTrue({"diagnostics", "idx_diag_start", "v_diagnostics"}
                        .isdisjoint(schema_names(db.conn)))
        self.assertEqual(table_dump(self.path), before)
        self.assertEqual(self.backups(), ["izleyici.db.v1-yedek"])   # yedek değerli, kalır
        # Ölçüm ve olay API'leri çalışır; tanı API'leri güvenle devre dışıdır.
        tid = db.list_targets()[0]["id"]
        db.insert_measurements([_row(3000, tid)])
        eid = db.open_event(tid, "latency_ms", "red", 3000, 250.0, 200.0, "")
        db.close_event(eid, 4000)
        self.assertEqual(len(db.events_between(0, 10_000)), 2)
        self.assertEqual(db.diagnostics_between(0, 10_000), [])
        self.assertEqual(db.close_dangling_diagnostics(), 0)
        self.assertEqual(db.purge_old(200 * DAY_MS, 7, 90), (3, 2))
        with self.assertRaises(RuntimeError):
            db.open_diagnostic("lan_down", 1000, "connected", "x", {})

    def test_failed_migration_is_retried_on_next_open(self):
        make_v1_database(self.path)
        broken = db_mod._DIAG_STATEMENTS + ("BU GECERLI BIR SQL DEGIL",)
        with mock.patch.object(db_mod, "_DIAG_STATEMENTS", broken), \
                self.assertLogs("aion2_ag_izleyici", level="ERROR"):
            Database(self.path).close()
        db = self._open()                       # düzelince göç tamamlanır
        self.assertTrue(db.diagnostics_enabled)
        self.assertEqual(user_version(self.path), 2)

    def test_failed_backup_leaves_no_partial_file_and_stays_v1(self):
        make_v1_database(self.path)
        before = table_dump(self.path)
        with mock.patch.object(db_mod, "_verify_backup", side_effect=sqlite3.DatabaseError("bozuk")), \
                self.assertLogs("aion2_ag_izleyici", level="ERROR"):
            db = self._open()
        self.assertEqual(self.backups(), [])    # ne yedek ne de yarım dosya
        self.assertFalse(db.diagnostics_enabled)
        self.assertEqual(user_version(self.path), 1)   # yedek yoksa şema değişmez
        self.assertEqual(table_dump(self.path), before)
        tid = db.list_targets()[0]["id"]
        db.insert_measurements([_row(3000, tid)])

    def test_newer_schema_is_refused_with_turkish_error_and_untouched(self):
        conn = sqlite3.connect(str(self.path))
        conn.execute("CREATE TABLE gelecek (x)")
        conn.execute("PRAGMA user_version=3")
        conn.commit()
        conn.close()
        with self.assertRaises(DatabaseVersionError) as ctx:
            Database(self.path)
        message = str(ctx.exception)
        self.assertIn("daha yeni", message)
        self.assertIn("3", message)
        self.assertEqual(user_version(self.path), 3)
        self.assertEqual(self.backups(), [])
        conn = sqlite3.connect(str(self.path))
        try:
            self.assertEqual(schema_names(conn) - {"gelecek"}, set())   # hiçbir tablo eklenmedi
        finally:
            conn.close()

    def test_v2_database_reopens_unchanged(self):
        db = self._open()
        did = db.open_diagnostic("lan_down", 1000, "connected", "x", {"a": 1})
        db.close()
        db2 = self._open()
        self.assertEqual(db2.diagnostics_between(0, 10_000)[0]["id"], did)
        self.assertEqual(self.backups(), [])


class DiagnosticsApiTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Database(Path(self._tmp.name) / "izleyici.db")
        self.addCleanup(self.db.close)

    def test_open_update_close_roundtrip(self):
        did = self.db.open_diagnostic("tcp_stall_udp_ok", 1000, "connected", "özet",
                                      {"takili": ["a"]}, 1500.0)
        [row] = self.db.diagnostics_between(0, 10_000)
        self.assertEqual((row["id"], row["code"], row["start_ms"], row["end_ms"],
                          row["warp"], row["summary"], row["worst_value"]),
                         (did, "tcp_stall_udp_ok", 1000, None, "connected", "özet", 1500.0))
        self.assertEqual(json.loads(row["evidence"]), {"takili": ["a"]})
        self.assertTrue(row["start_local"])
        self.assertIsNone(row["end_local"])
        self.assertIsNone(row["duration_s"])
        self.db.close_diagnostic(did, 4500)
        [row] = self.db.diagnostics_between(0, 10_000)
        self.assertEqual(row["end_ms"], 4500)
        self.assertTrue(row["end_local"])
        self.assertEqual(row["duration_s"], 3.5)

    def test_view_has_all_columns_plus_duration(self):
        cols = [r[1] for r in self.db.conn.execute("PRAGMA table_info(v_diagnostics)")]
        self.assertEqual(cols, ["id", "code", "start_ms", "end_ms", "start_local", "end_local",
                                "warp", "summary", "evidence", "worst_value", "duration_s"])

    def test_evidence_defaults_and_worst_value_optional(self):
        did = self.db.open_diagnostic("lan_down", 1000, "unknown", "x", {})
        [row] = self.db.diagnostics_between(0, 10_000)
        self.assertEqual((row["evidence"], row["worst_value"]), ("{}", None))
        self.assertEqual(row["id"], did)

    def test_update_writes_only_given_fields_and_only_on_change(self):
        did = self.db.open_diagnostic("tcp_stall_udp_ok", 1000, "connected", "özet",
                                      {"a": 1}, 100.0)
        self.assertFalse(self.db.update_diagnostic(did))                       # hiçbir alan verilmedi
        self.assertFalse(self.db.update_diagnostic(did, worst_value=100.0))    # aynı değer
        self.assertFalse(self.db.update_diagnostic(did, summary="özet", evidence={"a": 1}))
        self.assertTrue(self.db.update_diagnostic(did, worst_value=250.0))
        [row] = self.db.diagnostics_between(0, 10_000)
        self.assertEqual((row["worst_value"], row["summary"]), (250.0, "özet"))
        self.assertEqual(json.loads(row["evidence"]), {"a": 1})                # dokunulmadı
        self.assertTrue(self.db.update_diagnostic(did, summary="yeni", evidence={"b": 2}))
        [row] = self.db.diagnostics_between(0, 10_000)
        self.assertEqual((row["summary"], row["worst_value"]), ("yeni", 250.0))
        self.assertEqual(json.loads(row["evidence"]), {"b": 2})

    def test_update_that_changes_nothing_issues_no_write(self):
        did = self.db.open_diagnostic("lan_down", 1000, "connected", "özet", {"a": 1}, 5.0)
        statements = []
        self.db.conn.set_trace_callback(statements.append)
        self.addCleanup(self.db.conn.set_trace_callback, None)
        self.db.update_diagnostic(did, summary="özet", evidence={"a": 1}, worst_value=5.0)
        self.assertEqual([s for s in statements if s.lstrip().upper().startswith("UPDATE")], [])

    def test_evidence_is_bounded_and_stays_valid_json(self):
        big = {"hedefler": [{"ad": "x" * 300, "adres": f"10.0.0.{i}", "rtt_ms": float(i)}
                            for i in range(200)], "uzun": "y" * 10_000, "warp": "connected"}
        did = self.db.open_diagnostic("tcp_stall_udp_ok", 1000, "connected", "özet", big)
        raw = self.db.conn.execute("SELECT evidence FROM diagnostics WHERE id = ?", (did,)).fetchone()[0]
        self.assertLessEqual(len(raw.encode("utf-8")), 4096)
        parsed = json.loads(raw)
        self.assertTrue(parsed["kisaltildi"])
        self.assertEqual(parsed["warp"], "connected")
        self.db.update_diagnostic(did, evidence=big)    # güncellemede de sınırlı
        raw = self.db.conn.execute("SELECT evidence FROM diagnostics WHERE id = ?", (did,)).fetchone()[0]
        self.assertLessEqual(len(raw.encode("utf-8")), 4096)
        json.loads(raw)

    def test_small_evidence_is_not_marked_truncated_and_keeps_turkish_text(self):
        did = self.db.open_diagnostic("dns_sinkhole", 1000, "connected", "özet", {"ad": "çözüm ığş"})
        raw = self.db.conn.execute("SELECT evidence FROM diagnostics WHERE id = ?", (did,)).fetchone()[0]
        self.assertEqual(json.loads(raw), {"ad": "çözüm ığş"})
        self.assertIn("çözüm", raw)             # \u escape değil

    def test_diagnostics_between_overlap_and_newest_first(self):
        a = self.db.open_diagnostic("lan_down", 1000, "connected", "a", {})
        self.db.close_diagnostic(a, 5000)
        b = self.db.open_diagnostic("tcp_stall_udp_ok", 8000, "connected", "b", {})   # açık
        self.assertEqual([r["id"] for r in self.db.diagnostics_between(0, 10_000)], [b, a])
        self.assertEqual([r["id"] for r in self.db.diagnostics_between(4000, 9000)], [b, a])
        self.assertEqual([r["id"] for r in self.db.diagnostics_between(6000, 7000)], [])
        self.assertEqual([r["id"] for r in self.db.diagnostics_between(6000, 9000)], [b])

    def test_close_dangling_uses_last_measurement_time_or_start(self):
        tid = self.db.upsert_target("tcp", "1.2.3.4", 443, "A", "manual")
        a = self.db.open_diagnostic("lan_down", 1000, "connected", "a", {})
        self.assertEqual(self.db.close_dangling_diagnostics(), 1)       # ölçüm yok -> başlangıç
        self.assertEqual(self.db.diagnostics_between(0, 10**6)[0]["end_ms"], 1000)
        b = self.db.open_diagnostic("tcp_stall_udp_ok", 2000, "connected", "b", {})
        self.db.insert_measurements([_row(7000, tid)])
        c = self.db.open_diagnostic("dns_sinkhole", 9000, "connected", "c", {})   # son ölçümden sonra
        self.assertEqual(self.db.close_dangling_diagnostics(), 2)
        ends = {r["id"]: r["end_ms"] for r in self.db.diagnostics_between(0, 10**6)}
        self.assertEqual(ends, {a: 1000, b: 7000, c: 9000})
        self.assertEqual(self.db.close_dangling_diagnostics(), 0)

    def test_purge_old_deletes_old_diagnostics_by_event_retention_and_keeps_pair_return(self):
        tid = self.db.upsert_target("tcp", "1.2.3.4", 443, "A", "manual")
        now = 100 * DAY_MS
        self.db.insert_measurements([_row(now - 9 * DAY_MS, tid), _row(now - 1 * DAY_MS, tid)])
        old_event = self.db.open_event(tid, "latency_ms", "red", now - 100 * DAY_MS, 1.0, 1.0, "")
        self.db.close_event(old_event, now - 100 * DAY_MS + 1000)
        old = self.db.open_diagnostic("lan_down", now - 100 * DAY_MS, "connected", "eski", {})
        self.db.close_diagnostic(old, now - 100 * DAY_MS + 1000)
        old2 = self.db.open_diagnostic("lan_down", now - 95 * DAY_MS, "connected", "eski2", {})
        self.db.close_diagnostic(old2, now - 95 * DAY_MS + 1000)
        recent = self.db.open_diagnostic("lan_down", now - 1 * DAY_MS, "connected", "yeni", {})
        self.db.close_diagnostic(recent, now - 1 * DAY_MS + 1000)
        still_open = self.db.open_diagnostic("dns_sinkhole", now - 120 * DAY_MS, "connected", "açık", {})
        result = self.db.purge_old(now, 7, 90)
        self.assertEqual(result, (1, 1))                  # tanı silmeleri olay sayısına eklenmez
        self.assertEqual(self.db.last_purge_diagnostics, 2)
        left = {r["id"] for r in self.db.diagnostics_between(0, 10**13)}
        self.assertEqual(left, {recent, still_open})      # açık tanı silinmez

    def test_purge_old_diagnostics_counter_resets_each_call(self):
        self.db.purge_old(DAY_MS * 100, 7, 90)
        self.assertEqual(self.db.last_purge_diagnostics, 0)


if __name__ == "__main__":
    unittest.main()
