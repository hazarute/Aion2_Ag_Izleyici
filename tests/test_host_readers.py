import subprocess
import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess

from aion2_ag_izleyici.db import Database
from aion2_ag_izleyici.host_readers import (
    GPU_COMMAND,
    GpuSample,
    HostSample,
    HostSampler,
    NicCounters,
    parse_nvidia_smi,
    parse_proc_stat,
    parse_psi,
    read_gpu,
    read_disk_io_ticks,
    read_nic_counters,
)

PSI_TEXT = (
    "some avg10=1.25 avg60=0.50 avg300=0.10 total=274209569\n"
    "full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n"
)


def stat_line(pid, comm, state, utime, stime):
    # pid (comm) state ppid pgrp session tty tpgid flags minflt cminflt majflt cmajflt utime stime ...
    return f"{pid} ({comm}) {state} 1 1 1 0 -1 0 0 0 0 0 {utime} {stime} 0 0 20 0 1 0 100 0 0\n"


class FakeEnv:
    """Geçici klasörde sahte /proc ve /sys ağacı kurar; saat ve ağ kartı adı elle ayarlanır."""

    def __init__(self, tmp):
        root = Path(tmp)
        self.psi = root / "pressure"
        self.net = root / "net"
        self.proc = root / "proc"
        self.block = root / "block"
        for d in (self.psi, self.net, self.proc, self.block):
            d.mkdir()
        self.now = 100.0
        self.iface = "eno1"
        self.gpu_calls = 0
        self.gpu_value = GpuSample(35.0, 61.0, 2610.0)

    def set_psi(self, cpu, mem, io):
        for name, value in (("cpu", cpu), ("memory", mem), ("io", io)):
            (self.psi / name).write_text(
                f"some avg10={value:.2f} avg60=0.00 avg300=0.00 total=1\n"
                "full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n", encoding="utf-8")

    def set_nic(self, iface="eno1", rx=0, tx=0, rx_err=0, rx_drop=0, tx_err=0, tx_drop=0):
        stats = self.net / iface / "statistics"
        stats.mkdir(parents=True, exist_ok=True)
        for name, value in (("rx_bytes", rx), ("tx_bytes", tx), ("rx_errors", rx_err),
                            ("rx_dropped", rx_drop), ("tx_errors", tx_err), ("tx_dropped", tx_drop)):
            (stats / name).write_text(f"{value}\n", encoding="utf-8")

    def set_disk(self, name, io_ticks):
        """/sys/block/<ad>/stat: 11 alan, 10. alan io_ticks."""
        d = self.block / name
        d.mkdir(exist_ok=True)
        fields = ["100", "0", "800", "50", "200", "0", "1600", "70", "0", str(io_ticks), "120"]
        (d / "stat").write_text("   ".join(fields) + "\n", encoding="utf-8")

    def set_proc(self, pid, state, utime, stime=0, comm="Aion2 (x)"):
        d = self.proc / str(pid)
        d.mkdir(exist_ok=True)
        (d / "stat").write_text(stat_line(pid, comm, state, utime, stime), encoding="utf-8")

    def gpu(self):
        self.gpu_calls += 1
        return self.gpu_value

    def sampler(self):
        return HostSampler(psi_root=self.psi, net_root=self.net, block_root=self.block,
                           proc_root=self.proc,
                           gpu=self.gpu, iface=lambda: self.iface, mono=lambda: self.now,
                           clk_tck=100, ncpu=4)


class ParsersTest(unittest.TestCase):
    def test_parse_psi(self):
        self.assertEqual(parse_psi(PSI_TEXT), 1.25)
        self.assertEqual(parse_psi("some avg10=0.00 avg60=1 avg300=2 total=3\n"), 0.0)
        self.assertIsNone(parse_psi(""))
        self.assertIsNone(parse_psi("full avg10=3.00 avg60=0 avg300=0 total=0\n"))
        self.assertIsNone(parse_psi("some avg10=abc\n"))

    def test_proc_stat_with_spaces_and_parens_in_name(self):
        self.assertEqual(parse_proc_stat(stat_line(42, "Aion2", "S", 150, 30)), ("S", 180))
        self.assertEqual(parse_proc_stat(stat_line(42, "Game (Thread) 1", "R", 10, 5)), ("R", 15))
        self.assertEqual(parse_proc_stat(stat_line(42, ") S 1 (", "D", 7, 1)), ("D", 8))
        self.assertIsNone(parse_proc_stat(""))
        self.assertIsNone(parse_proc_stat("42 (kisa) S 1 2\n"))
        self.assertIsNone(parse_proc_stat(stat_line(42, "x", "S", "abc", 1)))

    def test_nvidia_smi_parse_and_failure_none(self):
        self.assertEqual(parse_nvidia_smi("35, 61, 2610\n"), GpuSample(35.0, 61.0, 2610.0))
        self.assertEqual(parse_nvidia_smi("35, [N/A], 2610\n"), GpuSample(35.0, None, 2610.0))
        self.assertEqual(parse_nvidia_smi("10, 50, 300\n20, 55, 400\n"), GpuSample(10.0, 50.0, 300.0))
        self.assertIsNone(parse_nvidia_smi(""))
        self.assertIsNone(parse_nvidia_smi("garbled"))
        self.assertIsNone(parse_nvidia_smi("[N/A], [N/A], [N/A]"))

        calls = []

        def ok(command, **kwargs):
            calls.append((command, kwargs))
            return CompletedProcess(command, 0, stdout="35, 61, 2610\n", stderr="")

        self.assertEqual(read_gpu(runner=ok), GpuSample(35.0, 61.0, 2610.0))
        self.assertEqual(calls[0][0], [
            "nvidia-smi", "--query-gpu=utilization.gpu,temperature.gpu,clocks.gr",
            "--format=csv,noheader,nounits"])
        self.assertEqual(GPU_COMMAND, calls[0][0])
        self.assertEqual(calls[0][1]["timeout"], 3)

        def missing(command, **kwargs):
            raise FileNotFoundError("nvidia-smi")

        def timeout(command, **kwargs):
            raise subprocess.TimeoutExpired(command, 3)

        def failing(command, **kwargs):
            return CompletedProcess(command, 9, stdout="", stderr="hata")

        for runner in (missing, timeout, failing):
            self.assertIsNone(read_gpu(runner=runner))


class NicCountersTest(unittest.TestCase):
    def test_read_nic_counters_and_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = FakeEnv(tmp)
            env.set_nic("eno1", rx=1000, tx=2000, rx_err=1, rx_drop=2, tx_err=3, tx_drop=4)
            self.assertEqual(read_nic_counters("eno1", env.net), NicCounters(1000, 2000, 1, 2, 3, 4))
            self.assertIsNone(read_nic_counters("yok0", env.net))
            (env.net / "eno1" / "statistics" / "tx_dropped").unlink()
            self.assertIsNone(read_nic_counters("eno1", env.net))
            (env.net / "eno1" / "statistics" / "tx_dropped").write_text("x\n", encoding="utf-8")
            self.assertIsNone(read_nic_counters("eno1", env.net))


class DiskIoTicksTest(unittest.TestCase):
    def test_only_physical_disks_are_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = FakeEnv(tmp)
            physical = ("nvme0n1", "nvme12n3", "sda", "sdab", "vda", "mmcblk0")
            for i, name in enumerate(physical):
                env.set_disk(name, 100 + i)
            for name in ("loop0", "zram0", "ram0", "dm-0", "md0", "md127", "sr0", "nbd0",
                         "sda1", "nvme0n1p1", "mmcblk0p1", "SDA", "xvda"):
                env.set_disk(name, 999_999)
            self.assertEqual(read_disk_io_ticks(env.block),
                             {name: 100 + i for i, name in enumerate(physical)})

    def test_unreadable_devices_are_skipped_and_missing_root_is_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = FakeEnv(tmp)
            env.set_disk("sda", 10)
            env.set_disk("sdb", 20)
            (env.block / "sdb" / "stat").write_text("1 2 3\n", encoding="utf-8")   # kısa satır
            env.set_disk("sdc", 30)
            (env.block / "sdc" / "stat").write_text("1 2 3 4 5 6 7 8 9 x 11\n", encoding="utf-8")
            (env.block / "sdd").mkdir()                                             # stat yok
            self.assertEqual(read_disk_io_ticks(env.block), {"sda": 10})
            self.assertEqual(read_disk_io_ticks(Path(tmp) / "yok"), {})


class HostSamplerTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.env = FakeEnv(self._tmp.name)

    def test_sampler_rates_and_deltas(self):
        env = self.env
        env.set_psi(1.0, 2.0, 3.0)
        env.set_nic(rx=1_000_000, tx=500_000, rx_err=5, rx_drop=6, tx_err=7, tx_drop=8)
        env.set_proc(4242, "S", 1000, 0)
        sampler = env.sampler()

        first = sampler.sample(1_000, [4242])
        self.assertIsInstance(first, HostSample)
        self.assertEqual((first.ts_ms, first.iface), (1_000, "eno1"))
        self.assertEqual((first.cpu_psi, first.mem_psi, first.io_psi), (1.0, 2.0, 3.0))
        self.assertIsNone(first.rx_bps)
        self.assertIsNone(first.tx_bps)
        self.assertEqual((first.rx_err, first.rx_drop, first.tx_err, first.tx_drop), (0, 0, 0, 0))
        self.assertIsNone(first.game_cpu_pct)
        self.assertEqual(first.game_state, "S")
        self.assertEqual((first.gpu_util_pct, first.gpu_temp_c, first.gpu_clock_mhz),
                         (35.0, 61.0, 2610.0))

        env.now += 10.0
        env.set_psi(4.0, 5.0, 6.0)
        env.set_nic(rx=2_250_000, tx=500_000 + 125_000, rx_err=6, rx_drop=9, tx_err=7, tx_drop=10)
        # +400 tik (utime+stime) / (10 sn × 100) × 100 / 4 çekirdek = %10
        env.set_proc(4242, "R", 1200, 200)
        second = sampler.sample(11_000, [4242])
        self.assertEqual(second.rx_bps, 1_250_000 * 8 / 10.0)
        self.assertEqual(second.tx_bps, 125_000 * 8 / 10.0)
        self.assertEqual((second.rx_err, second.rx_drop, second.tx_err, second.tx_drop), (1, 3, 0, 2))
        self.assertAlmostEqual(second.game_cpu_pct, 10.0)
        self.assertEqual(second.game_state, "R")

    def test_game_cpu_pct_sums_multiple_pids(self):
        env = self.env
        env.set_psi(0, 0, 0)
        env.set_nic()
        env.set_proc(10, "S", 100, 0)
        env.set_proc(11, "R", 200, 50)
        sampler = env.sampler()
        sampler.sample(1_000, [10, 11])
        env.now += 10.0
        env.set_proc(10, "S", 300, 0)    # +200 tik
        env.set_proc(11, "R", 300, 150)  # +100 +100 tik
        sample = sampler.sample(11_000, [10, 11])
        # 400 tik / (10 sn × 100) × 100 / 4 çekirdek = 10.0
        self.assertAlmostEqual(sample.game_cpu_pct, 10.0)
        self.assertEqual(sample.game_state, "S")  # ilk pid

    def test_no_pids_gives_none_cpu_and_state(self):
        env = self.env
        env.set_psi(0, 0, 0)
        env.set_nic()
        sampler = env.sampler()
        sampler.sample(1_000, [])
        env.now += 10.0
        sample = sampler.sample(11_000, [])
        self.assertIsNone(sample.game_cpu_pct)
        self.assertIsNone(sample.game_state)

    def test_counter_reset_gives_zero_delta(self):
        env = self.env
        env.set_psi(0, 0, 0)
        env.set_nic(rx=5_000_000, tx=5_000_000, rx_err=50, rx_drop=50, tx_err=50, tx_drop=50)
        env.set_proc(7, "S", 5000)
        sampler = env.sampler()
        sampler.sample(1_000, [7])
        env.now += 10.0
        env.set_nic(rx=100, tx=100, rx_err=1, rx_drop=1, tx_err=1, tx_drop=1)  # kart sıfırlandı
        env.set_proc(7, "S", 10)  # süreç sayacı da geri gitti
        sample = sampler.sample(11_000, [7])
        self.assertEqual((sample.rx_err, sample.rx_drop, sample.tx_err, sample.tx_drop), (0, 0, 0, 0))
        self.assertEqual((sample.rx_bps, sample.tx_bps), (0.0, 0.0))
        self.assertEqual(sample.game_cpu_pct, 0.0)

    def test_iface_change_resets_rates(self):
        env = self.env
        env.set_psi(0, 0, 0)
        env.set_nic("eno1", rx=1_000, tx=1_000, rx_err=1)
        env.set_nic("wlan0", rx=9_000_000, tx=9_000_000, rx_err=900)
        sampler = env.sampler()
        sampler.sample(1_000, [])
        env.now += 10.0
        env.iface = "wlan0"
        changed = sampler.sample(11_000, [])
        self.assertEqual(changed.iface, "wlan0")
        self.assertIsNone(changed.rx_bps)
        self.assertIsNone(changed.tx_bps)
        self.assertEqual((changed.rx_err, changed.rx_drop, changed.tx_err, changed.tx_drop), (0, 0, 0, 0))
        env.now += 10.0
        env.set_nic("wlan0", rx=9_000_000 + 100_000, tx=9_000_000, rx_err=902)
        after = sampler.sample(21_000, [])
        self.assertEqual(after.rx_bps, 100_000 * 8 / 10.0)
        self.assertEqual(after.rx_err, 2)

    def test_disk_busy_first_sample_is_none_then_percent_of_elapsed(self):
        env = self.env
        env.set_disk("nvme0n1", 1_000)
        env.set_disk("sda", 5_000)
        env.set_disk("loop0", 0)
        sampler = env.sampler()
        self.assertIsNone(sampler.sample(1_000, []).disk_busy_pct)        # ilk örnek
        env.now += 10.0
        env.set_disk("nvme0n1", 1_000 + 2_500)      # 10 sn'de 2500 ms: %25
        env.set_disk("sda", 5_000 + 4_000)          # 10 sn'de 4000 ms: %40 (en meşgul)
        env.set_disk("loop0", 1_000_000)            # sayılmaz
        self.assertEqual(sampler.sample(11_000, []).disk_busy_pct, 40.0)

    def test_disk_busy_is_clamped_to_100(self):
        env = self.env
        env.set_disk("sda", 0)
        sampler = env.sampler()
        sampler.sample(1_000, [])
        env.now += 10.0
        env.set_disk("sda", 12_345)                 # süreden büyük artış
        self.assertEqual(sampler.sample(11_000, []).disk_busy_pct, 100.0)

    def test_disk_busy_counter_going_backwards_counts_as_zero_for_that_device(self):
        env = self.env
        env.set_disk("sda", 9_000)
        env.set_disk("sdb", 100)
        sampler = env.sampler()
        sampler.sample(1_000, [])
        env.now += 10.0
        env.set_disk("sda", 50)                     # sayaç sıfırlandı
        env.set_disk("sdb", 100 + 1_000)            # %10
        self.assertEqual(sampler.sample(11_000, []).disk_busy_pct, 10.0)
        env.now += 10.0
        env.set_disk("sdb", 100)                    # tek aygıt da geri gitti
        env.set_disk("sda", 10)
        self.assertEqual(sampler.sample(21_000, []).disk_busy_pct, 0.0)

    def test_disk_busy_none_when_no_device_or_no_elapsed_time(self):
        env = self.env                              # hiç aygıt yok
        sampler = env.sampler()
        sampler.sample(1_000, [])
        env.now += 10.0
        self.assertIsNone(sampler.sample(11_000, []).disk_busy_pct)
        env.set_disk("sda", 100)
        env.now += 10.0
        self.assertIsNone(sampler.sample(21_000, []).disk_busy_pct)       # önceki örnekte aygıt yoktu
        env.set_disk("sda", 200)
        self.assertIsNone(sampler.sample(21_500, []).disk_busy_pct)       # süre 0: ölçülemez
        env.now += 10.0
        env.set_disk("sda", 1_200)
        self.assertEqual(sampler.sample(31_500, []).disk_busy_pct, 10.0)

    def test_disk_list_is_reread_each_sample(self):
        env = self.env
        env.set_disk("sda", 0)
        sampler = env.sampler()
        sampler.sample(1_000, [])
        env.now += 10.0
        env.set_disk("sdb", 9_000)                  # yeni takılan disk: önceki yok, sayılmaz
        env.set_disk("sda", 1_000)
        self.assertEqual(sampler.sample(11_000, []).disk_busy_pct, 10.0)
        env.now += 10.0
        env.set_disk("sdb", 9_000 + 5_000)          # artık görülüyor
        (env.block / "sda" / "stat").unlink()       # sda çıkarıldı
        self.assertEqual(sampler.sample(21_000, []).disk_busy_pct, 50.0)

    def test_missing_files_give_none_not_error(self):
        env = self.env  # hiçbir dosya kurulmadı
        env.iface = None
        env.gpu_value = None
        sampler = env.sampler()
        sample = sampler.sample(1_000, [999])
        self.assertIsNone(sample.iface)
        for name in ("cpu_psi", "mem_psi", "io_psi", "disk_busy_pct", "rx_bps", "tx_bps",
                     "game_cpu_pct", "game_state", "gpu_util_pct", "gpu_temp_c", "gpu_clock_mhz"):
            self.assertIsNone(getattr(sample, name), name)
        self.assertEqual((sample.rx_err, sample.rx_drop, sample.tx_err, sample.tx_drop), (0, 0, 0, 0))
        env.iface = "eno1"  # kart adı var ama sysfs yok
        env.now += 10.0
        again = sampler.sample(11_000, [999])
        self.assertEqual(again.iface, "eno1")
        self.assertIsNone(again.rx_bps)

    def test_due_and_gpu_throttle(self):
        env = self.env
        env.set_psi(0, 0, 0)
        env.set_nic()
        sampler = env.sampler()
        self.assertTrue(sampler.due(env.now))
        sampler.sample(1_000, [])
        self.assertFalse(sampler.due(env.now + 9.9))
        self.assertTrue(sampler.due(env.now + 10.0))
        self.assertEqual(env.gpu_calls, 1)
        env.now += 4.0  # aralıktan önce örneklenirse ekran kartı yeniden sorulmaz
        sampler.sample(5_000, [])
        self.assertEqual(env.gpu_calls, 1)
        env.now += 6.0
        sampler.sample(11_000, [])
        self.assertEqual(env.gpu_calls, 2)

    def test_host_sample_round_trips_through_database(self):
        env = self.env
        env.set_psi(1.0, 2.0, 3.0)
        env.set_nic(rx=1_000, tx=1_000)
        env.set_proc(5, "S", 100)
        env.set_disk("sda", 0)
        sampler = env.sampler()
        sampler.sample(1_000, [5])
        env.now += 10.0
        env.set_disk("sda", 3_000)
        env.set_nic(rx=101_000, tx=51_000, rx_err=2)
        env.set_proc(5, "S", 200)
        sample = sampler.sample(11_000, [5])
        db = Database(Path(self._tmp.name) / "izleyici.db")
        self.addCleanup(db.close)
        db.insert_host_sample(sample)
        row = db.conn.execute(
            "SELECT ts_ms, iface, cpu_psi, mem_psi, io_psi, rx_bps, tx_bps, rx_err, game_state, "
            "gpu_util_pct, disk_busy_pct FROM host_samples").fetchone()
        self.assertEqual(tuple(row), (11_000, "eno1", 1.0, 2.0, 3.0, 80_000.0, 40_000.0, 2, "S", 35.0,
                                      30.0))


if __name__ == "__main__":
    unittest.main()
