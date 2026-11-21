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
                                  GameFlowRow, MeasurementRow)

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
        self.assertEqual(SCHEMA_VERSION, 4)
        self.assertEqual(self.db.conn.execute("PRAGMA user_version").fetchone()[0], 4)
        self.assertEqual(self.db.get_schema_version(), 4)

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

    def test_new_database_opens_directly_as_v4_without_backup(self):
        db = self._open()
        self.assertEqual(user_version(self.path), 4)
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
        # Asıl veritabanında eski veri bozulmadan durur, sürüm 4'tür, tanı yapısı vardır.
        self.assertEqual(user_version(self.path), 4)
        self.assertEqual(table_dump(self.path), before)
        self.assertLessEqual({"diagnostics", "idx_diag_start", "v_diagnostics"},
                             schema_names(db.conn))
        self.assertTrue(db.diagnostics_enabled)
        self.assertEqual(db.get_schema_version(), 4)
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
        self.assertFalse(db.faz2_enabled)           # v2'ye geçemeyen veritabanı v3'e de denenmez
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
        self.assertTrue(db.faz2_enabled)
        self.assertEqual(user_version(self.path), 4)

    def test_failed_backup_leaves_no_partial_file_and_stays_v1(self):
        make_v1_database(self.path)
        before = table_dump(self.path)
        with mock.patch.object(db_mod, "_verify_backup", side_effect=sqlite3.DatabaseError("bozuk")), \
                self.assertLogs("aion2_ag_izleyici", level="ERROR"):
            db = self._open()
        self.assertEqual(self.backups(), [])    # ne yedek ne de yarım dosya
        self.assertFalse(db.diagnostics_enabled)
        self.assertFalse(db.faz2_enabled)
        self.assertEqual(user_version(self.path), 1)   # yedek yoksa şema değişmez
        self.assertEqual(table_dump(self.path), before)
        tid = db.list_targets()[0]["id"]
        db.insert_measurements([_row(3000, tid)])

    def test_v5_db_refused(self):
        conn = sqlite3.connect(str(self.path))
        conn.execute("CREATE TABLE gelecek (x)")
        conn.execute("PRAGMA user_version=5")
        conn.commit()
        conn.close()
        with self.assertRaises(DatabaseVersionError) as ctx:
            Database(self.path)
        message = str(ctx.exception)
        self.assertIn("daha yeni", message)
        self.assertIn("5", message)
        self.assertEqual(user_version(self.path), 5)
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


# Görev 2 öncesi (sürüm 2) tanı yapısının birebir kopyası; v2 → v3 göç testleri gerçek bir
# yükseltmeyi kanıtlasın diye elle kurulur, db.py'den türetilmez.
V2_EXTRA = """
CREATE TABLE IF NOT EXISTS diagnostics (id INTEGER PRIMARY KEY, code TEXT NOT NULL,
  start_ms INTEGER NOT NULL, end_ms INTEGER, start_local TEXT NOT NULL, end_local TEXT,
  warp TEXT NOT NULL, summary TEXT NOT NULL, evidence TEXT NOT NULL DEFAULT '{}', worst_value REAL);
CREATE INDEX IF NOT EXISTS idx_diag_start ON diagnostics (start_ms);
CREATE VIEW IF NOT EXISTS v_diagnostics AS SELECT d.*,
  CASE WHEN d.end_ms IS NULL THEN NULL ELSE (d.end_ms - d.start_ms) / 1000.0 END AS duration_s
  FROM diagnostics d;
"""

FAZ2_NAMES = {
    "game_flow", "host_samples", "alerts", "route_traces", "route_hops", "ai_reports",
    "ai_attempts", "pcap_snapshots", "idx_game_flow_ts", "idx_host_samples_ts",
    "idx_alerts_start", "idx_route_traces_ts", "idx_route_hops_trace",
    "v_alerts", "v_ai_reports", "v_route_hops",
}


def make_v2_database(path: Path) -> None:
    """v1 verisi + bir tanı satırı içeren v2 veritabanı kurar."""
    make_v1_database(path)
    conn = sqlite3.connect(str(path))
    try:
        conn.executescript(V2_EXTRA)
        conn.execute("INSERT INTO diagnostics (code, start_ms, end_ms, start_local, end_local, warp, "
                     "summary, evidence, worst_value) VALUES ('lan_down', 1000, 2000, 's', 'e', "
                     "'connected', 'eski tanı', '{}', NULL)")
        conn.execute("PRAGMA user_version=2")
        conn.commit()
    finally:
        conn.close()


class V3MigrationTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.path = self.dir / "izleyici.db"

    def _open(self):
        db = Database(self.path)
        self.addCleanup(db.close)
        return db

    def backups(self, version):
        return sorted(p.name for p in self.dir.iterdir() if f".v{version}-yedek" in p.name)

    def test_fresh_db_is_v4_with_all_tables(self):
        db = self._open()
        self.assertEqual(user_version(self.path), 4)
        self.assertTrue(db.faz2_enabled)
        self.assertTrue(db.diagnostics_enabled)
        self.assertLessEqual(FAZ2_NAMES, schema_names(db.conn))
        self.assertEqual((self.backups(1), self.backups(2)), ([], []))
        cols = lambda rel: [r[1] for r in db.conn.execute(f"PRAGMA table_info({rel})")]
        self.assertEqual(cols("game_flow"), [
            "id", "ts_ms", "target_id", "bytes_in", "bytes_out", "in_bps", "out_bps",
            "lastsnd_ms", "minrtt_ms", "delivery_bps"])
        self.assertEqual(cols("host_samples"), [
            "id", "ts_ms", "iface", "cpu_psi", "mem_psi", "io_psi", "rx_bps", "tx_bps",
            "rx_err", "rx_drop", "tx_err", "tx_drop", "game_cpu_pct", "game_state",
            "gpu_util_pct", "gpu_temp_c", "gpu_clock_mhz", "disk_busy_pct"])
        self.assertEqual(cols("alerts"), [
            "id", "layer", "metric", "key", "level", "start_ms", "end_ms", "start_local",
            "end_local", "worst_value", "threshold", "target_id", "detail"])
        self.assertEqual(cols("route_traces"), [
            "id", "ts_ms", "label", "host", "warp", "trigger", "reached"])
        self.assertEqual(cols("route_hops"), ["trace_id", "hop", "addr", "rtt_ms", "loss_pct"])
        self.assertEqual(cols("ai_reports"), [
            "id", "hour_start_ms", "hour_local", "status", "created_ms", "updated_ms", "payload",
            "response", "provider", "model", "overall", "summary", "fail_reason"])
        self.assertEqual(cols("ai_attempts"), [
            "id", "report_id", "ts_ms", "provider", "model", "outcome", "duration_ms",
            "tokens_in", "tokens_out", "rate_info"])
        self.assertEqual(cols("pcap_snapshots"), [
            "id", "alert_id", "start_ms", "end_ms", "path", "status", "stats"])
        self.assertEqual(cols("v_alerts")[-1], "duration_s")
        self.assertEqual(cols("v_alerts")[:-1], cols("alerts"))
        self.assertEqual(cols("v_ai_reports")[:len(cols("ai_reports"))], cols("ai_reports"))
        self.assertIn("local_time", cols("v_ai_reports"))
        self.assertEqual(cols("v_route_hops"), [
            "trace_id", "ts_ms", "local_time", "label", "host", "warp", "trigger", "reached",
            "hop", "addr", "rtt_ms", "loss_pct"])

    def test_backup_target_names_per_version(self):
        base = self.dir / "izleyici.db"
        self.assertEqual(db_mod._backup_target(base, 1).name, "izleyici.db.v1-yedek")
        self.assertEqual(db_mod._backup_target(base, 2).name, "izleyici.db.v2-yedek")
        (self.dir / "izleyici.db.v2-yedek").write_bytes(b"x")
        self.assertEqual(db_mod._backup_target(base, 2).name, "izleyici.db.v2-yedek.2")
        self.assertEqual(db_mod._backup_target(base, 1).name, "izleyici.db.v1-yedek")

    def test_v2_db_migrates_with_v2_backup_and_keeps_data(self):
        make_v2_database(self.path)
        before = table_dump(self.path)
        raw = sqlite3.connect(str(self.path))
        try:
            diag_before = raw.execute("SELECT * FROM diagnostics").fetchall()
        finally:
            raw.close()
        db = self._open()
        self.assertEqual(self.backups(2), ["izleyici.db.v2-yedek"])
        self.assertEqual(self.backups(1), [])
        backup = self.dir / "izleyici.db.v2-yedek"
        self.assertEqual(user_version(backup), 2)
        self.assertEqual(table_dump(backup), before)
        conn = sqlite3.connect(f"file:{backup}?mode=ro", uri=True)
        try:
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertTrue(FAZ2_NAMES.isdisjoint(schema_names(conn)))
        finally:
            conn.close()
        self.assertEqual(user_version(self.path), 4)
        self.assertEqual(table_dump(self.path), before)
        self.assertEqual(db.conn.execute("SELECT * FROM diagnostics").fetchall(), diag_before)
        self.assertLessEqual(FAZ2_NAMES, schema_names(db.conn))
        self.assertTrue(db.faz2_enabled)
        self.assertTrue(db.diagnostics_enabled)
        # İkinci açılış yeniden yedeklemez.
        db.close()
        self._open()
        self.assertEqual(self.backups(2), ["izleyici.db.v2-yedek"])

    def test_v1_db_migrates_through_v2_to_v3(self):
        make_v1_database(self.path)
        before = table_dump(self.path)
        db = self._open()
        self.assertEqual(self.backups(1), ["izleyici.db.v1-yedek"])
        self.assertEqual(self.backups(2), ["izleyici.db.v2-yedek"])
        self.assertEqual(user_version(self.dir / "izleyici.db.v1-yedek"), 1)
        self.assertEqual(user_version(self.dir / "izleyici.db.v2-yedek"), 2)
        # v2 yedeği v1 → v2 göçünün sonucudur: tanı yapısı var, Faz 2 yok.
        conn = sqlite3.connect(f"file:{self.dir / 'izleyici.db.v2-yedek'}?mode=ro", uri=True)
        try:
            self.assertIn("diagnostics", schema_names(conn))
            self.assertTrue(FAZ2_NAMES.isdisjoint(schema_names(conn)))
        finally:
            conn.close()
        self.assertEqual(user_version(self.path), 4)
        self.assertEqual(table_dump(self.path), before)
        self.assertEqual(self.backups(3), ["izleyici.db.v3-yedek"])   # v3 → v4 için ayrı yedek
        self.assertTrue(db.diagnostics_enabled)
        self.assertTrue(db.faz2_enabled)
        self.assertLessEqual(FAZ2_NAMES, schema_names(db.conn))

    def test_failed_v3_migration_keeps_v2_and_faz1_works(self):
        make_v2_database(self.path)
        before = table_dump(self.path)
        broken = db_mod._FAZ2_STATEMENTS + ("BU GECERLI BIR SQL DEGIL",)
        with mock.patch.object(db_mod, "_FAZ2_STATEMENTS", broken), \
                self.assertLogs("aion2_ag_izleyici", level="ERROR"):
            db = self._open()
        self.assertFalse(db.faz2_enabled)
        self.assertTrue(db.diagnostics_enabled)             # v2 özellikleri çalışır
        self.assertEqual(db.get_schema_version(), 2)
        self.assertEqual(user_version(self.path), 2)
        self.assertTrue(FAZ2_NAMES.isdisjoint(schema_names(db.conn)))   # tek işlem geri alındı
        self.assertEqual(table_dump(self.path), before)
        self.assertEqual(self.backups(2), ["izleyici.db.v2-yedek"])
        # Faz 1 çalışır; Faz 2 okumaları boş, yazmaları güvenle reddedilir.
        tid = db.list_targets()[0]["id"]
        db.insert_measurements([_row(3000, tid)])
        eid = db.open_event(tid, "latency_ms", "red", 3000, 250.0, 200.0, "")
        db.close_event(eid, 4000)
        did = db.open_diagnostic("lan_down", 5000, "connected", "x", {})
        db.close_diagnostic(did, 6000)
        self.assertEqual(db.alerts_between(0, 10_000), [])
        self.assertEqual(db.route_traces_between(0, 10_000), [])
        self.assertEqual(db.pending_reports(), [])
        self.assertIsNone(db.latest_report())
        self.assertEqual(db.reports_between(0, 10_000), [])
        self.assertEqual(db.report_hours_since(0), set())
        self.assertEqual(db.pcap_snapshots_between(0, 10_000), [])
        self.assertEqual(db.close_dangling_alerts(), 0)
        with self.assertRaises(RuntimeError):
            db.open_alert("main", "rtt_ms", "k", "red", 1000, 1.0, 1.0)
        with self.assertRaises(RuntimeError):
            db.insert_game_flow([GameFlowRow(ts_ms=1, target_id=tid)])
        self.assertEqual(db.purge_old(200 * DAY_MS, 7, 90), (3, 2))
        self.assertEqual(db.last_purge_faz2, 0)

    def test_failed_v3_migration_is_retried_on_next_open(self):
        make_v2_database(self.path)
        broken = db_mod._FAZ2_STATEMENTS + ("BU GECERLI BIR SQL DEGIL",)
        with mock.patch.object(db_mod, "_FAZ2_STATEMENTS", broken), \
                self.assertLogs("aion2_ag_izleyici", level="ERROR"):
            Database(self.path).close()
        db = self._open()
        self.assertTrue(db.faz2_enabled)
        self.assertEqual(user_version(self.path), 4)
        self.assertEqual(self.backups(2), ["izleyici.db.v2-yedek", "izleyici.db.v2-yedek.2"])

    def test_failed_v2_backup_leaves_v2_without_partial_file(self):
        make_v2_database(self.path)
        before = table_dump(self.path)
        with mock.patch.object(db_mod, "_verify_backup", side_effect=sqlite3.DatabaseError("bozuk")), \
                self.assertLogs("aion2_ag_izleyici", level="ERROR"):
            db = self._open()
        self.assertEqual(self.backups(2), [])
        self.assertFalse(db.faz2_enabled)
        self.assertTrue(db.diagnostics_enabled)
        self.assertEqual(user_version(self.path), 2)
        self.assertEqual(table_dump(self.path), before)

    def test_v5_db_refused(self):
        conn = sqlite3.connect(str(self.path))
        conn.execute("CREATE TABLE gelecek (x)")
        conn.execute("PRAGMA user_version=5")
        conn.commit()
        conn.close()
        with self.assertRaises(DatabaseVersionError) as ctx:
            Database(self.path)
        self.assertIn("daha yeni", str(ctx.exception))
        self.assertEqual(user_version(self.path), 5)
        self.assertEqual((self.backups(1), self.backups(2)), ([], []))


def make_v3_database(path: Path) -> None:
    """v2 verisi + Faz 2 tabloları (sürüm 3 biçimi, disk_busy_pct sütunsuz) + bir bilgisayar örneği."""
    make_v2_database(path)
    conn = sqlite3.connect(str(path))
    try:
        for statement in db_mod._FAZ2_STATEMENTS:
            conn.execute(statement)
        conn.execute("INSERT INTO host_samples (ts_ms, iface, cpu_psi, io_psi) "
                     "VALUES (1000, 'eno1', 2.5, 3.5)")
        conn.execute("PRAGMA user_version=3")
        conn.commit()
    finally:
        conn.close()


class V4MigrationTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.path = self.dir / "izleyici.db"

    def _open(self):
        db = Database(self.path)
        self.addCleanup(db.close)
        return db

    def backups(self, version):
        return sorted(p.name for p in self.dir.iterdir() if f".v{version}-yedek" in p.name)

    @staticmethod
    def _host_columns(conn):
        return [r[1] for r in conn.execute("PRAGMA table_info(host_samples)")]

    def test_v3_db_is_backed_up_then_gets_the_column_and_keeps_data(self):
        make_v3_database(self.path)
        before = table_dump(self.path)
        db = self._open()
        self.assertEqual(self.backups(3), ["izleyici.db.v3-yedek"])
        backup = self.dir / "izleyici.db.v3-yedek"
        self.assertEqual(user_version(backup), 3)
        conn = sqlite3.connect(f"file:{backup}?mode=ro", uri=True)
        try:
            self.assertNotIn("disk_busy_pct", self._host_columns(conn))
            self.assertEqual(conn.execute("SELECT ts_ms, cpu_psi, io_psi FROM host_samples")
                             .fetchall(), [(1000, 2.5, 3.5)])
        finally:
            conn.close()
        self.assertEqual(user_version(self.path), 4)
        self.assertTrue(db.disk_busy_enabled)
        self.assertTrue(db.faz2_enabled)
        self.assertEqual(self._host_columns(db.conn)[-1], "disk_busy_pct")
        self.assertEqual(table_dump(self.path), before)
        rows = db.host_samples_between(0, 10_000)
        self.assertEqual([(r["ts_ms"], r["cpu_psi"], r["io_psi"], r["disk_busy_pct"])
                          for r in rows], [(1000, 2.5, 3.5, None)])     # eski satırda NULL
        # İkinci açılış yeniden yedeklemez.
        db.close()
        self._open()
        self.assertEqual(self.backups(3), ["izleyici.db.v3-yedek"])

    def test_fresh_db_is_v4_with_no_backups(self):
        db = self._open()
        self.assertEqual(user_version(self.path), 4)
        self.assertTrue(db.disk_busy_enabled)
        self.assertEqual(self._host_columns(db.conn)[-1], "disk_busy_pct")
        self.assertEqual([p.name for p in self.dir.iterdir() if "-yedek" in p.name], [])

    def test_failed_v4_migration_stays_v3_and_app_keeps_running(self):
        make_v3_database(self.path)
        before = table_dump(self.path)
        broken = db_mod._V4_STATEMENTS + ("BU GECERLI BIR SQL DEGIL",)
        with mock.patch.object(db_mod, "_V4_STATEMENTS", broken), \
                self.assertLogs("aion2_ag_izleyici", level="ERROR"):
            db = self._open()
        self.assertFalse(db.disk_busy_enabled)
        self.assertTrue(db.faz2_enabled)                      # diğer Faz 2 özellikleri çalışır
        self.assertEqual(user_version(self.path), 3)
        self.assertNotIn("disk_busy_pct", self._host_columns(db.conn))   # tek işlem geri alındı
        self.assertEqual(table_dump(self.path), before)
        self.assertEqual(self.backups(3), ["izleyici.db.v3-yedek"])
        # Örnek yazılır (sütun olmadan), okuma disk_busy_pct anahtarını None ile verir.
        from types import SimpleNamespace
        db.insert_host_sample(SimpleNamespace(
            ts_ms=2000, iface="eno1", cpu_psi=1.0, mem_psi=0.0, io_psi=0.0, rx_bps=1.0, tx_bps=1.0,
            rx_err=0, rx_drop=0, tx_err=0, tx_drop=0, game_cpu_pct=None, game_state=None,
            gpu_util_pct=None, gpu_temp_c=None, gpu_clock_mhz=None, disk_busy_pct=77.0))
        rows = db.host_samples_between(0, 10_000)
        self.assertEqual([(r["ts_ms"], r["disk_busy_pct"]) for r in rows],
                         [(1000, None), (2000, None)])
        # Düzelince bir sonraki açılışta göç tamamlanır.
        db.close()
        db2 = self._open()
        self.assertTrue(db2.disk_busy_enabled)
        self.assertEqual(user_version(self.path), 4)
        self.assertEqual(self.backups(3), ["izleyici.db.v3-yedek", "izleyici.db.v3-yedek.2"])

    def test_failed_v3_backup_leaves_v3_without_disk_busy(self):
        make_v3_database(self.path)
        with mock.patch.object(db_mod, "_verify_backup", side_effect=sqlite3.DatabaseError("bozuk")), \
                self.assertLogs("aion2_ag_izleyici", level="ERROR"):
            db = self._open()
        self.assertEqual(self.backups(3), [])
        self.assertFalse(db.disk_busy_enabled)
        self.assertTrue(db.faz2_enabled)
        self.assertEqual(user_version(self.path), 3)           # yedek yoksa şema değişmez

    def test_backup_target_name_for_v3(self):
        base = self.dir / "izleyici.db"
        self.assertEqual(db_mod._backup_target(base, 3).name, "izleyici.db.v3-yedek")


class Faz2ApiTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Database(Path(self._tmp.name) / "izleyici.db")
        self.addCleanup(self.db.close)

    def count(self, table):
        return self.db.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def test_insert_game_flow(self):
        tid = self.db.upsert_target("game", "10.0.0.5", 7000, "Oyun", "auto")
        self.db.insert_game_flow([
            GameFlowRow(1000, tid, 100, 200, 10.0, 20.0, 5, 12.5, 4000.0),
            GameFlowRow(2000, tid, None, None, None, None, None, None, None)])
        rows = self.db.conn.execute(
            "SELECT ts_ms, target_id, bytes_in, bytes_out, in_bps, out_bps, lastsnd_ms, "
            "minrtt_ms, delivery_bps FROM game_flow ORDER BY ts_ms").fetchall()
        self.assertEqual(rows[0], (1000, tid, 100, 200, 10.0, 20.0, 5, 12.5, 4000.0))
        self.assertEqual(rows[1], (2000, tid, None, None, None, None, None, None, None))
        with self.assertRaises(Exception):
            GameFlowRow(1, 2).ts_ms = 5          # donmuş

    def test_game_flow_between_returns_dicts_in_time_order(self):
        tid = self.db.upsert_target("game", "10.0.0.5", 7000, "Oyun", "auto")
        self.db.insert_game_flow([
            GameFlowRow(3000, tid, 1, 2, 3.0, 4.0, 5, 6.0, 7.0),
            GameFlowRow(1000, tid, None, None, None, None, None, None, None),
            GameFlowRow(9000, tid, 1, 2, 3.0, 4.0, 5, 6.0, 7.0)])
        rows = self.db.game_flow_between(1000, 3000)
        self.assertEqual([r["ts_ms"] for r in rows], [1000, 3000])
        self.assertEqual(rows[1], {"ts_ms": 3000, "target_id": tid, "in_bps": 3.0, "out_bps": 4.0,
                                   "lastsnd_ms": 5, "minrtt_ms": 6.0, "delivery_bps": 7.0})
        self.assertEqual(self.db.game_flow_between(4000, 5000), [])

    def test_insert_host_sample_reads_attributes_by_name(self):
        from types import SimpleNamespace
        sample = SimpleNamespace(
            ts_ms=1000, iface="enp5s0", cpu_psi=1.5, mem_psi=0.0, io_psi=0.2, rx_bps=1e6,
            tx_bps=2e5, rx_err=1, rx_drop=2, tx_err=3, tx_drop=4, game_cpu_pct=55.0,
            game_state="R", gpu_util_pct=70.0, gpu_temp_c=61.0, gpu_clock_mhz=1800.0, disk_busy_pct=42.5)
        self.db.insert_host_sample(sample)
        row = self.db.conn.execute(
            "SELECT ts_ms, iface, cpu_psi, mem_psi, io_psi, rx_bps, tx_bps, rx_err, rx_drop, "
            "tx_err, tx_drop, game_cpu_pct, game_state, gpu_util_pct, gpu_temp_c, gpu_clock_mhz, "
            "disk_busy_pct FROM host_samples").fetchone()
        self.assertEqual(row, (1000, "enp5s0", 1.5, 0.0, 0.2, 1e6, 2e5, 1, 2, 3, 4, 55.0, "R",
                               70.0, 61.0, 1800.0, 42.5))

    def test_host_samples_between_oldest_first_and_bounded(self):
        from types import SimpleNamespace
        for ts in (3000, 1000, 2000, 9000):
            self.db.insert_host_sample(SimpleNamespace(
                ts_ms=ts, iface="enp5s0", cpu_psi=ts / 1000, mem_psi=0.0, io_psi=0.0, rx_bps=1.0,
                tx_bps=2.0, rx_err=0, rx_drop=0, tx_err=0, tx_drop=0, game_cpu_pct=None,
                game_state=None, gpu_util_pct=None, gpu_temp_c=None, gpu_clock_mhz=None,
                disk_busy_pct=None))
        rows = self.db.host_samples_between(1000, 3000)
        self.assertEqual([r["ts_ms"] for r in rows], [1000, 2000, 3000])
        self.assertEqual(rows[0]["cpu_psi"], 1.0)
        self.assertIsNone(rows[0]["game_state"])
        self.assertEqual(self.db.host_samples_between(4000, 5000), [])

    def test_alert_open_update_close_and_dangling(self):
        tid = self.db.upsert_target("tcp", "1.2.3.4", 443, "A", "manual")
        a = self.db.open_alert("main", "rtt_ms", "oyun", "yellow", 1000, 120.0, 100.0,
                               target_id=tid, detail="ilk")
        b = self.db.open_alert("router", "loss_pct", "gw", "red", 2000, 30.0, 20.0)
        [row_b, row_a] = self.db.alerts_between(0, 10_000)        # yeniden eskiye
        self.assertEqual((row_a["id"], row_a["layer"], row_a["metric"], row_a["key"],
                          row_a["level"], row_a["start_ms"], row_a["end_ms"],
                          row_a["worst_value"], row_a["threshold"], row_a["target_id"],
                          row_a["detail"]),
                         (a, "main", "rtt_ms", "oyun", "yellow", 1000, None, 120.0, 100.0, tid,
                          "ilk"))
        self.assertTrue(row_a["start_local"])
        self.assertIsNone(row_a["end_local"])
        self.assertIsNone(row_a["duration_s"])
        self.assertEqual((row_b["target_id"], row_b["detail"]), (None, ""))
        self.db.update_alert(a, level="red", worst_value=300.0, threshold=200.0)
        self.db.update_alert(b)                                    # alan yok: değişmez
        self.db.update_alert(b, worst_value=40.0)                  # yalnız verilen alan
        by_id = {r["id"]: r for r in self.db.alerts_between(0, 10_000)}
        self.assertEqual((by_id[a]["level"], by_id[a]["worst_value"], by_id[a]["threshold"]),
                         ("red", 300.0, 200.0))
        self.assertEqual((by_id[b]["level"], by_id[b]["worst_value"], by_id[b]["threshold"]),
                         ("red", 40.0, 20.0))
        self.db.close_alert(a, 4500)
        by_id = {r["id"]: r for r in self.db.alerts_between(0, 10_000)}
        self.assertEqual(by_id[a]["end_ms"], 4500)
        self.assertTrue(by_id[a]["end_local"])
        self.assertEqual(by_id[a]["duration_s"], 3.5)
        # Çakışma kuralı (events_between ile aynı)
        self.assertEqual([r["id"] for r in self.db.alerts_between(4000, 9000)], [b, a])
        self.assertEqual([r["id"] for r in self.db.alerts_between(5000, 9000)], [b])
        # Sarkan: son ölçümden sonra başlayan başlangıçla, öncekiler son ölçümle kapanır.
        c = self.db.open_alert("host", "cpu_psi", "k", "red", 3000, 1.0, 1.0)
        d = self.db.open_alert("nic", "rx_drop", "k", "red", 9000, 1.0, 1.0)
        self.db.insert_measurements([_row(7000, tid)])
        self.assertEqual(self.db.close_dangling_alerts(), 3)       # b, c, d açıktı
        ends = {r["id"]: r["end_ms"] for r in self.db.alerts_between(0, 10**6)}
        self.assertEqual(ends, {a: 4500, b: 7000, c: 7000, d: 9000})
        self.assertEqual(self.db.close_dangling_alerts(), 0)

    def test_alert_level_is_checked(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.open_alert("main", "rtt_ms", "k", "orange", 1000, 1.0, 1.0)

    def test_dangling_alert_without_measurements_uses_start(self):
        self.db.open_alert("main", "rtt_ms", "k", "red", 1000, 1.0, 1.0)
        self.assertEqual(self.db.close_dangling_alerts(), 1)
        self.assertEqual(self.db.alerts_between(0, 10_000)[0]["end_ms"], 1000)

    def test_route_trace_roundtrip_with_hops(self):
        from types import SimpleNamespace as H
        hops = [H(hop=1, addr="192.168.1.1", rtt_ms=1.2, loss_pct=0.0),
                H(hop=2, addr=None, rtt_ms=None, loss_pct=100.0),
                H(hop=3, addr="203.0.113.9", rtt_ms=18.5, loss_pct=0.0)]
        t1 = self.db.insert_route_trace(1000, "Discord", "gateway.discord.gg", "connected",
                                        "periodic", True, hops)
        t2 = self.db.insert_route_trace(2000, "Cloudflare", "1.1.1.1", "disconnected",
                                        "alert", False, [])
        self.db.insert_route_trace(99_000, "Discord", "gateway.discord.gg", "connected",
                                   "periodic", True, hops[:1])
        rows = self.db.route_traces_between(0, 10_000)
        self.assertEqual([r["id"] for r in rows], [t1, t2])        # eskiden yeniye
        first = rows[0]
        self.assertEqual((first["ts_ms"], first["label"], first["host"], first["warp"],
                          first["trigger"], first["reached"]),
                         (1000, "Discord", "gateway.discord.gg", "connected", "periodic", 1))
        self.assertEqual([(h["hop"], h["addr"], h["rtt_ms"], h["loss_pct"]) for h in first["hops"]],
                         [(1, "192.168.1.1", 1.2, 0.0), (2, None, None, 100.0),
                          (3, "203.0.113.9", 18.5, 0.0)])
        self.assertEqual((rows[1]["reached"], rows[1]["hops"]), (0, []))
        only = self.db.route_traces_between(0, 10_000, label="Cloudflare")
        self.assertEqual([r["id"] for r in only], [t2])
        view = self.db.conn.execute(
            "SELECT trace_id, hop, addr, label, trigger FROM v_route_hops "
            "WHERE trace_id = ? ORDER BY hop", (t1,)).fetchall()
        self.assertEqual(view[0], (t1, 1, "192.168.1.1", "Discord", "periodic"))
        self.assertEqual(len(view), 3)
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.insert_route_trace(3000, "x", "h", "connected", "manual", True, [])
        self.assertEqual(self.count("route_traces"), 3)           # başarısız ekleme iz bırakmaz

    def test_create_report_unique_per_hour(self):
        hour = 1_700_000_000_000 - 1_700_000_000_000 % 3_600_000
        first = self.db.create_report(hour, "pending", {"n": 1})
        self.assertIsInstance(first, int)
        self.assertIsNone(self.db.create_report(hour, "pending", {"n": 2}))
        self.assertIsNone(self.db.create_report(hour, "quiet", None))
        self.assertEqual(self.count("ai_reports"), 1)
        other = self.db.create_report(hour + 3_600_000, "quiet", None)
        self.assertNotEqual(other, first)
        [row] = [r for r in self.db.reports_between(hour, hour) if r["id"] == first]
        self.assertEqual((row["status"], row["payload"], row["hour_start_ms"]),
                         ("pending", {"n": 1}, hour))
        self.assertTrue(row["hour_local"])

    def test_report_lifecycle(self):
        H = 3_600_000
        base = 100 * H
        r1 = self.db.create_report(base, "pending", {"saat": 1})
        r2 = self.db.create_report(base + H, "pending", {"saat": 2})
        r3 = self.db.create_report(base + 2 * H, "quiet", None)
        r4 = self.db.create_report(base + 3 * H, "pending", {"saat": 4})
        self.assertEqual([r["id"] for r in self.db.pending_reports()], [r1, r2, r4])
        self.assertEqual(self.db.pending_reports()[0]["payload"], {"saat": 1})
        self.db.insert_ai_attempt(r1, 5000, "groq", "model-a", "quota", 1200, None, None,
                                  {"retry_after_s": 30})
        self.db.insert_ai_attempt(r1, 6000, "gemini", "model-b", "ok", 900, 1500, 300,
                                  {"remaining": 10})
        attempts = self.db.conn.execute(
            "SELECT report_id, ts_ms, provider, model, outcome, duration_ms, tokens_in, "
            "tokens_out, rate_info FROM ai_attempts ORDER BY ts_ms").fetchall()
        self.assertEqual(attempts[0][:8], (r1, 5000, "groq", "model-a", "quota", 1200, None, None))
        self.assertEqual(json.loads(attempts[0][8]), {"retry_after_s": 30})
        self.assertEqual(attempts[1][6:8], (1500, 300))
        self.db.complete_report(r1, "gemini", "model-b", {"genel": "iyi"}, "good", "Her şey yolunda")
        self.db.fail_report(r2, "değerlendirilemedi")
        self.assertEqual([r["id"] for r in self.db.pending_reports()], [r4])
        done = {r["id"]: r for r in self.db.reports_between(base, base + 10 * H)}
        self.assertEqual((done[r1]["status"], done[r1]["provider"], done[r1]["model"],
                          done[r1]["response"], done[r1]["overall"], done[r1]["summary"]),
                         ("done", "gemini", "model-b", {"genel": "iyi"}, "good",
                          "Her şey yolunda"))
        self.assertEqual((done[r2]["status"], done[r2]["fail_reason"]),
                         ("failed", "değerlendirilemedi"))
        self.assertEqual(done[r3]["status"], "quiet")
        self.assertTrue(done[r1]["local_time"])
        # En yeni, quiet hariç; bekleyen de sayılır.
        self.assertEqual(self.db.latest_report()["id"], r4)
        self.db.fail_report(r4, "x")
        self.assertEqual(self.db.latest_report()["id"], r4)
        self.assertEqual(self.db.report_hours_since(base + H), {base + H, base + 2 * H, base + 3 * H})
        self.assertEqual(self.db.report_hours_since(base + 4 * H), set())
        self.assertEqual([r["id"] for r in self.db.reports_between(base + H, base + 2 * H)],
                         [r2, r3])                                  # eskiden yeniye

    def test_latest_report_none_when_only_quiet(self):
        self.assertIsNone(self.db.latest_report())
        self.db.create_report(1000, "quiet", None)
        self.assertIsNone(self.db.latest_report())

    def test_pcap_snapshot_roundtrip(self):
        alert = self.db.open_alert("main", "rtt_ms", "k", "red", 1000, 1.0, 1.0)
        pid = self.db.insert_pcap_snapshot(alert, 900, 1500, "kayit/a.pcap", "partial",
                                           {"paket": 12, "kayip": 1})
        self.db.insert_pcap_snapshot(None, 90_000, 91_000, "kayit/b.pcap", "none", {})
        [row] = self.db.pcap_snapshots_between(0, 10_000)
        self.assertEqual((row["id"], row["alert_id"], row["start_ms"], row["end_ms"], row["path"],
                          row["status"], row["stats"]),
                         (pid, alert, 900, 1500, "kayit/a.pcap", "partial",
                          {"paket": 12, "kayip": 1}))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.insert_pcap_snapshot(None, 1, 2, "p", "weird", {})

    def test_purge_covers_faz2_tables_and_keeps_return_pair(self):
        from types import SimpleNamespace as H
        tid = self.db.upsert_target("tcp", "1.2.3.4", 443, "A", "manual")
        now = 100 * DAY_MS
        old_m, new_m = now - 9 * DAY_MS, now - 1 * DAY_MS          # ölçüm süresi 7 gün
        old_e, new_e = now - 100 * DAY_MS, now - 1 * DAY_MS        # olay süresi 90 gün
        self.db.insert_measurements([_row(old_m, tid), _row(new_m, tid)])
        ev = self.db.open_event(tid, "latency_ms", "red", old_e, 1.0, 1.0, "")
        self.db.close_event(ev, old_e + 1000)
        self.db.insert_game_flow([GameFlowRow(old_m, tid), GameFlowRow(new_m, tid)])
        for ts in (old_m, new_m):
            self.db.insert_host_sample(H(
                ts_ms=ts, iface="x", cpu_psi=0, mem_psi=0, io_psi=0, rx_bps=0, tx_bps=0, rx_err=0,
                rx_drop=0, tx_err=0, tx_drop=0, game_cpu_pct=0, game_state="R", gpu_util_pct=0,
                gpu_temp_c=0, gpu_clock_mhz=0, disk_busy_pct=0))
        hop = [H(hop=1, addr="a", rtt_ms=1.0, loss_pct=0.0)]
        old_trace = self.db.insert_route_trace(old_m, "L", "h", "connected", "periodic", True, hop)
        new_trace = self.db.insert_route_trace(new_m, "L", "h", "connected", "periodic", True, hop)
        self.db.insert_pcap_snapshot(None, old_m, old_m + 10, "o", "full", {})
        self.db.insert_pcap_snapshot(None, new_m, new_m + 10, "n", "full", {})
        old_alert = self.db.open_alert("main", "rtt_ms", "k", "red", old_e, 1.0, 1.0)
        self.db.close_alert(old_alert, old_e + 1000)
        new_alert = self.db.open_alert("main", "rtt_ms", "k", "red", new_e, 1.0, 1.0)
        self.db.close_alert(new_alert, new_e + 1000)
        open_alert = self.db.open_alert("host", "cpu_psi", "k", "red", old_e, 1.0, 1.0)
        old_report = self.db.create_report(old_e, "failed", None)
        new_report = self.db.create_report(new_e, "pending", {"x": 1})
        self.db.insert_ai_attempt(old_report, old_e + 5, "p", "m", "quota", 1, None, None, {})
        self.db.insert_ai_attempt(new_report, new_e + 5, "p", "m", "ok", 1, 1, 1, {})
        result = self.db.purge_old(now, 7, 90)
        self.assertEqual(result, (1, 1))                            # Faz 1 dönüş çifti aynı
        self.assertEqual(self.count("game_flow"), 1)
        self.assertEqual(self.count("host_samples"), 1)
        self.assertEqual([r["id"] for r in self.db.route_traces_between(0, 10**13)], [new_trace])
        self.assertEqual(self.count("route_hops"), 1)
        self.assertEqual(self.db.conn.execute("SELECT trace_id FROM route_hops").fetchone()[0],
                         new_trace)
        self.assertEqual([r["path"] for r in self.db.pcap_snapshots_between(0, 10**13)], ["n"])
        left = {r["id"] for r in self.db.alerts_between(0, 10**13)}
        self.assertEqual(left, {new_alert, open_alert})             # açık uyarı silinmez
        self.assertEqual(self.count("ai_reports"), 1)
        self.assertEqual(self.db.conn.execute("SELECT id FROM ai_reports").fetchone()[0], new_report)
        self.assertEqual(self.count("ai_attempts"), 1)
        self.assertEqual(self.db.conn.execute("SELECT report_id FROM ai_attempts").fetchone()[0],
                         new_report)
        self.assertGreater(self.db.last_purge_faz2, 0)
        self.db.purge_old(now, 7, 90)
        self.assertEqual(self.db.last_purge_faz2, 0)               # her çağrıda sıfırlanır


if __name__ == "__main__":
    unittest.main()
