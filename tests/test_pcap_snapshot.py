import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from aion2_ag_izleyici import pcap_snapshot
from aion2_ag_izleyici.db import Database
from aion2_ag_izleyici.pcap_reader import read_pcap
from aion2_ag_izleyici.pcap_snapshot import PcapSnapshotter
from tests.test_pcap_reader import GAME, LOCAL, PEERS, pcap_bytes, sll2, tcp4, udp4

T0 = 1_700_000_000_000      # kırmızı uyarı anı (ms)
SECOND = 1000


class SnapshotTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.ring = root / "pcap" / "ring"
        self.saved = root / "pcap" / "saved"
        self.db = Database(root / "izleyici.db")
        self.addCleanup(self.db.close)
        self.now = T0 / 1000
        self.peer_calls = []

        def peers(start_ms, end_ms):
            self.peer_calls.append((start_ms, end_ms))
            return set(PEERS)
        self.snap = PcapSnapshotter(self.db, self.ring, self.saved, peers,
                                    clock=lambda: self.now)

    def step(self, now_ms):
        """Saati adımla birlikte ilerletir (uygulamada saat ve adım aynı zamandır)."""
        self.now = now_ms / 1000
        self.snap.step(now_ms)

    def alert(self, ts=T0):
        return self.db.open_alert("main", "rtt_ms", "k", "red", ts, 1.0, 1.0)

    def ring_file(self, name, times, mtime_ms=None):
        """`times` anlarında oyundan gelen birer TCP paketi içeren halka dosyası yazar."""
        self.ring.mkdir(parents=True, exist_ok=True)
        frames = [(t, sll2(tcp4(GAME, LOCAL, 13328, 40000, payload=10, seq=i)))
                  for i, t in enumerate(times)]
        path = self.ring / name
        path.write_bytes(pcap_bytes(276, frames))
        mtime = (mtime_ms if mtime_ms is not None else max(times)) / 1000
        os.utime(path, (mtime, mtime))
        return path

    def saved_files(self, alert_id):
        directory = self.saved / str(alert_id)
        return sorted(directory.iterdir()) if directory.exists() else []

    def rows(self):
        return self.db.pcap_snapshots_between(0, T0 * 2)


class AvailabilityTest(SnapshotTestBase):
    def test_snapshotter_unavailable_without_ring_files(self):
        self.assertFalse(self.snap.available())              # klasör hiç yok
        self.ring.mkdir(parents=True)
        self.assertFalse(self.snap.available())              # boş klasör
        self.ring_file("kayit.pcap00", [T0 - 1000], mtime_ms=T0 - 121 * SECOND)
        self.assertFalse(self.snap.available())              # 120 sn'den eski
        self.assertFalse(self.saved.exists())                # bu yoklama bir şey oluşturmaz

    def test_available_with_recently_changed_file(self):
        self.ring_file("kayit.pcap03", [T0 - 1000], mtime_ms=T0 - 100 * SECOND)
        self.assertTrue(self.snap.available())
        self.now += 30                                       # 130 sn önce değişmiş sayılır
        self.assertFalse(self.snap.available())

    def test_does_not_create_the_ring_dir(self):
        self.step(T0)
        self.snap.cleanup(T0)
        self.assertFalse(self.ring.exists())


class SnapshotFlowTest(SnapshotTestBase):
    def test_on_red_copies_and_second_copy_after_60s(self):
        alert = self.alert()
        times = [T0 - 90 * SECOND + i * SECOND for i in range(100)]       # ts-90 .. ts+9
        self.ring_file("kayit.pcap00", times, mtime_ms=T0 + 10 * SECOND)
        self.snap.on_red(alert, T0, "main")
        self.assertFalse(self.saved.exists())                # on_red diske dokunmaz
        self.step(T0 + 15 * SECOND)
        [first_copy] = self.saved_files(alert)               # ilk kopya sonraki adımda
        self.assertEqual(len(list(read_pcap(first_copy))), 100)
        self.assertEqual(self.rows(), [])                    # sonuç henüz yok
        self.step(T0 + 30 * SECOND)
        self.assertEqual(self.rows(), [])

        later = [T0 - 90 * SECOND + i * SECOND for i in range(150)]       # ts-90 .. ts+59
        self.ring_file("kayit.pcap00", later, mtime_ms=T0 + 60 * SECOND)
        self.step(T0 + 60 * SECOND)
        [saved] = self.saved_files(alert)                    # aynı dosya güncellendi
        self.assertEqual(len(list(read_pcap(saved))), 150)
        [row] = self.rows()
        self.assertEqual((row["alert_id"], row["start_ms"], row["end_ms"], row["status"]),
                         (alert, T0 - 60 * SECOND, T0 + 60 * SECOND, "full"))
        self.assertEqual(row["path"], str(self.saved / str(alert)))
        self.assertEqual(row["stats"]["paket_gelen"], 120)   # ts-60 .. ts+59
        self.assertEqual(row["stats"]["en_uzun_gelen_bosluk_ms"], 1000)
        self.assertEqual(self.peer_calls[-1], (T0 - 60 * SECOND, T0 + 60 * SECOND))
        self.step(T0 + 75 * SECOND)
        self.assertEqual(len(self.rows()), 1)                # ikinci kez yazılmaz

    def test_copy_skips_files_older_than_the_window_and_non_pcap_files(self):
        alert = self.alert()
        self.ring_file("kayit.pcap00", [T0 - 400 * SECOND], mtime_ms=T0 - 300 * SECOND)
        self.ring_file("kayit.pcap01", [T0 - 90 * SECOND, T0 + SECOND])
        (self.ring / "notlar.txt").write_text("x")
        self.snap.on_red(alert, T0, "main")
        self.step(T0 + 15 * SECOND)
        [copied] = self.saved_files(alert)
        self.assertTrue(copied.name.endswith("kayit.pcap01"))

    def test_overlapping_alerts_share_snapshot(self):
        first, second, third = self.alert(), self.alert(T0 + 90 * SECOND), self.alert(T0 + 200 * SECOND)
        times = [T0 - 90 * SECOND + i * SECOND for i in range(400)]
        self.ring_file("kayit.pcap00", times, mtime_ms=T0 + 400 * SECOND)
        self.snap.on_red(first, T0, "main")
        self.snap.on_red(second, T0 + 90 * SECOND, "wan")    # 2 dk içinde: paylaşır
        self.step(T0 + 100 * SECOND)
        self.assertEqual([r["alert_id"] for r in self.rows()], [first])
        self.assertEqual(self.saved_files(second), [])
        self.snap.on_red(third, T0 + 200 * SECOND, "main")   # ilkinden 2 dk sonra: yeni
        self.step(T0 + 270 * SECOND)
        self.assertEqual([r["alert_id"] for r in self.rows()], [first, third])
        self.assertEqual(sorted(p.name for p in self.saved.iterdir()),
                         sorted([str(first), str(third)]))

    def test_late_first_step_still_copies_and_finishes(self):
        alert = self.alert()
        self.ring_file("kayit.pcap00", [T0 - 55 * SECOND, T0 + 50 * SECOND],
                       mtime_ms=T0 + 300 * SECOND)
        self.snap.on_red(alert, T0, "main")
        self.step(T0 + 300 * SECOND)                    # uygulama uzun süre adım atmadı
        [row] = self.rows()
        self.assertEqual((row["status"], row["stats"]["paket_gelen"]), ("full", 2))

    def test_none_when_ring_files_hold_no_packets(self):
        alert = self.alert()
        self.ring.mkdir(parents=True)
        path = self.ring / "kayit.pcap00"
        path.write_bytes(pcap_bytes(276, []))                # servis çalışıyor, paket yok
        os.utime(path, (T0 / 1000, T0 / 1000))
        self.snap.on_red(alert, T0, "main")
        self.step(T0 + 15 * SECOND)
        self.step(T0 + 60 * SECOND)
        [row] = self.rows()
        self.assertEqual((row["status"], row["stats"], row["path"]), ("none", {}, ""))
        self.assertEqual((row["start_ms"], row["end_ms"]), (T0 - 60 * SECOND, T0 + 60 * SECOND))

    def test_no_row_and_payload_says_yok_when_the_service_is_not_running(self):
        from aion2_ag_izleyici.report_payload import build_payload
        alert = self.alert()
        self.snap.on_red(alert, T0, "main")                  # halka klasörü hiç yok
        with self.assertLogs("aion2_ag_izleyici", "INFO"):
            self.step(T0 + 15 * SECOND)
        self.step(T0 + 60 * SECOND)
        self.assertEqual(self.rows(), [])
        hour = T0 // 3_600_000 * 3_600_000
        self.assertEqual(build_payload(self.db, hour, hour + 3_600_000)["paket_kaydi"], "yok")

    def test_no_row_when_ring_files_are_stale(self):
        alert = self.alert()
        self.ring_file("kayit.pcap00", [T0 - 400 * SECOND], mtime_ms=T0 - 300 * SECOND)
        self.snap.on_red(alert, T0, "main")
        with self.assertLogs("aion2_ag_izleyici", "INFO"):
            self.step(T0 + 15 * SECOND)
        self.step(T0 + 60 * SECOND)
        self.assertEqual(self.rows(), [])
        self.assertFalse(self.saved.exists())

    def test_partial_when_ring_rotated(self):
        """Pencerenin başını taşıyan dosya döngüde ezilmiş: yalnız sonraki dosya kaldı."""
        alert = self.alert()
        self.ring_file("kayit.pcap01", [T0 - 20 * SECOND + i * SECOND for i in range(80)])
        self.snap.on_red(alert, T0, "main")
        self.step(T0 + 15 * SECOND)
        self.step(T0 + 60 * SECOND)
        [row] = self.rows()
        self.assertEqual(row["status"], "partial")
        self.assertEqual(row["stats"]["paket_gelen"], 80)

    def test_listing_failure_logs_and_writes_no_row(self):
        alert = self.alert()
        self.snap.on_red(alert, T0, "main")
        with mock.patch.object(self.snap, "available", return_value=True), \
                mock.patch.object(self.snap, "_ring_files", side_effect=PermissionError("izin yok")):
            with self.assertLogs("aion2_ag_izleyici", "WARNING"):
                self.step(T0 + 15 * SECOND)
        self.step(T0 + 60 * SECOND)
        self.assertEqual(self.rows(), [])

    def test_files_starting_after_the_window_are_not_copied(self):
        alert = self.alert()
        self.ring_file("kayit.pcap00", [T0 - 90 * SECOND, T0 + 10 * SECOND])
        self.ring_file("kayit.pcap01", [T0 + 61 * SECOND, T0 + 100 * SECOND],
                       mtime_ms=T0 + 400 * SECOND)         # uyanma sonrası: pencereden sonra
        self.snap.on_red(alert, T0, "main")
        self.step(T0 + 400 * SECOND)
        [copied] = self.saved_files(alert)
        self.assertTrue(copied.name.endswith("kayit.pcap00"))
        [row] = self.rows()
        self.assertEqual(row["status"], "full")

    def test_per_snapshot_copy_cap_prefers_files_nearest_the_alert_and_marks_partial(self):
        alert = self.alert()
        for index, offset in enumerate((-50, -30, -10, 10)):     # beş dosya, 3'ü sığar
            times = [T0 + offset * SECOND, T0 + (offset + 1) * SECOND]
            self.ring_file(f"kayit.pcap0{index}", times, mtime_ms=T0 + (offset + 1) * SECOND + 5000)
        self.ring_file("kayit.pcap09", [T0 - 90 * SECOND, T0 - 80 * SECOND],
                       mtime_ms=T0 - 55 * SECOND)          # an'ı kapsamaz, en uzak
        size = (self.ring / "kayit.pcap00").stat().st_size
        self.snap.on_red(alert, T0, "main")
        with mock.patch.object(pcap_snapshot, "SNAPSHOT_MAX_BYTES", size * 3 + 1):
            self.step(T0 + 15 * SECOND)
            self.step(T0 + 60 * SECOND)
        names = [p.name.split("-", 1)[1] for p in self.saved_files(alert)]
        self.assertEqual(len(names), 3)
        self.assertEqual(sorted(names), ["kayit.pcap01", "kayit.pcap02", "kayit.pcap03"])
        [row] = self.rows()
        self.assertEqual(row["status"], "partial")

    def test_cleanup_runs_after_each_finished_snapshot(self):
        old = self.saved / "7"
        old.mkdir(parents=True)
        (old / "x.pcap00").write_bytes(b"x")
        stamp = (T0 - 9 * 86_400_000) / 1000
        os.utime(old / "x.pcap00", (stamp, stamp))
        alert = self.alert()
        self.ring_file("kayit.pcap00", [T0 - 90 * SECOND, T0 + 30 * SECOND])
        self.snap.on_red(alert, T0, "main")
        self.step(T0 + 15 * SECOND)
        self.assertTrue(old.exists())                        # henüz bitmedi
        self.step(T0 + 60 * SECOND)
        self.assertFalse(old.exists())
        self.assertEqual(len(self.saved_files(alert)), 1)

    def test_copy_name_comes_from_the_copy_not_the_source(self):
        """Kopya sırasında halka dönerse ad, kopyalanan baytların ilk zamanını taşır."""
        alert = self.alert()
        old = self.ring_file("kayit.pcap00", [T0 - 90 * SECOND, T0 + 5 * SECOND])
        newer = pcap_bytes(276, [(T0 + 20 * SECOND, sll2(tcp4(GAME, LOCAL, 13328, 40000)))])
        real_copy = pcap_snapshot.shutil.copyfile

        def rotating_copy(src, dst, **kw):
            old.write_bytes(newer)                          # kaynak okunup kopyalanmadan dönüyor
            return real_copy(src, dst, **kw)
        self.snap.on_red(alert, T0, "main")
        with mock.patch.object(pcap_snapshot.shutil, "copyfile", rotating_copy):
            self.step(T0 + 15 * SECOND)
        [copied] = self.saved_files(alert)
        self.assertTrue(copied.name.startswith(f"{T0 + 20 * SECOND}-"))

    def test_reused_ring_name_keeps_the_earlier_copy(self):
        """Halka aynı adı yeni içerikle yeniden kullanınca ilk kopya ezilmez."""
        alert = self.alert()
        self.ring_file("kayit.pcap00", [T0 - 70 * SECOND, T0 - 30 * SECOND],
                       mtime_ms=T0 + 5 * SECOND)
        self.snap.on_red(alert, T0, "main")
        self.step(T0 + 15 * SECOND)
        self.ring_file("kayit.pcap00", [T0 + 20 * SECOND, T0 + 40 * SECOND])    # yeni nesil
        self.step(T0 + 60 * SECOND)
        self.assertEqual(len(self.saved_files(alert)), 2)
        [row] = self.rows()
        self.assertEqual((row["status"], row["stats"]["paket_gelen"]), ("full", 3))

    def test_non_game_udp_in_the_window_is_counted(self):
        alert = self.alert()
        self.ring.mkdir(parents=True)
        frames = [(T0 - 90 * SECOND, sll2(tcp4(GAME, LOCAL, 13328, 40000))),
                  (T0 - 10 * SECOND, sll2(udp4(LOCAL, "198.51.100.7", 5000, 3478, 20)))]
        path = self.ring / "kayit.pcap00"
        path.write_bytes(pcap_bytes(276, frames))
        os.utime(path, (T0 / 1000, T0 / 1000))
        self.snap.on_red(alert, T0, "main")
        self.step(T0 + 15 * SECOND)
        self.step(T0 + 60 * SECOND)
        [row] = self.rows()
        self.assertEqual(row["stats"]["oyun_disi_udp_paket"], 1)

    def test_corrupt_ring_file_is_skipped_and_logged(self):
        alert = self.alert()
        self.ring.mkdir(parents=True)
        (self.ring / "kayit.pcap00").write_bytes(b"\xff" * 100)
        os.utime(self.ring / "kayit.pcap00", (T0 / 1000, T0 / 1000))
        self.snap.on_red(alert, T0, "main")
        with self.assertLogs("aion2_ag_izleyici", "WARNING"):
            self.step(T0 + 15 * SECOND)
            self.step(T0 + 60 * SECOND)
        [row] = self.rows()
        self.assertEqual((row["status"], row["stats"]), ("none", {}))

    def test_step_with_nothing_requested_is_a_noop(self):
        self.step(T0)
        self.assertEqual(self.rows(), [])
        self.assertFalse(self.saved.exists())


class CleanupTest(SnapshotTestBase):
    def make_dir(self, name, size, age_ms, now_ms=T0):
        directory = self.saved / name
        directory.mkdir(parents=True)
        path = directory / "x.pcap00"
        path.write_bytes(b"x" * size)
        mtime = (now_ms - age_ms) / 1000
        os.utime(path, (mtime, mtime))
        return directory

    def test_cleanup_age_and_size_cap(self):
        day = 86_400_000
        old = self.make_dir("1", 10, 8 * day)
        mid = self.make_dir("2", 600, 3 * day)
        newer = self.make_dir("3", 600, 2 * day)
        newest = self.make_dir("4", 600, 1 * day)
        (self.saved / "stray.txt").write_text("dokunma")
        with mock.patch.object(pcap_snapshot, "SAVED_MAX_BYTES", 1500):
            self.snap.cleanup(T0)
        self.assertFalse(old.exists())                       # 7 günden eski
        self.assertFalse(mid.exists())                       # üst sınır: en eski önce
        self.assertTrue(newer.exists() and newest.exists())
        self.assertTrue((self.saved / "stray.txt").exists())

    def test_cleanup_keeps_everything_within_limits(self):
        a = self.make_dir("1", 100, 1000)
        b = self.make_dir("2", 100, 2000)
        self.snap.cleanup(T0)
        self.assertTrue(a.exists() and b.exists())

    def test_cleanup_without_saved_dir_is_a_noop(self):
        self.snap.cleanup(T0)
        self.assertFalse(self.saved.exists())

    def test_cleanup_spares_directories_of_pending_requests(self):
        alert = self.alert()
        directory = self.make_dir(str(alert), 5000, 8 * 86_400_000)
        self.snap.on_red(alert, T0, "main")
        self.snap.cleanup(T0)
        self.assertTrue(directory.exists())


class RunForeverTest(SnapshotTestBase):
    def test_loop_steps_then_cleans_up_once_and_stops(self):
        stop = threading.Event()
        calls = []
        self.snap.step = lambda now_ms: (calls.append(("step", now_ms)),
                                         stop.set() if len(calls) >= 4 else None)
        self.snap.cleanup = lambda now_ms: calls.append(("cleanup", now_ms))
        with mock.patch.object(pcap_snapshot, "STEP_EVERY_S", 0.001):
            self.snap.run_forever(stop)
        kinds = [kind for kind, _ in calls]
        self.assertEqual(kinds.count("cleanup"), 1)
        self.assertGreaterEqual(kinds.count("step"), 3)

    def test_loop_survives_a_failing_step(self):
        stop = threading.Event()
        count = {"n": 0}

        def failing(now_ms):
            count["n"] += 1
            if count["n"] >= 2:
                stop.set()
            raise RuntimeError("deneme")
        self.snap.step = failing
        with mock.patch.object(pcap_snapshot, "STEP_EVERY_S", 0.001), \
                self.assertLogs("aion2_ag_izleyici", "WARNING"):
            self.snap.run_forever(stop)
        self.assertGreaterEqual(count["n"], 2)


if __name__ == "__main__":
    unittest.main()
