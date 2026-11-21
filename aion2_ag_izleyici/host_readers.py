"""Bilgisayarın yükünü, ağ kartı sayaçlarını ve ekran kartını yalnızca okuyarak örnekler.

Hiçbir okuyucu istisna fırlatmaz; okunamayan değer `None` olur. Örnekleyici (`HostSampler`)
oranları ve artışları bir önceki örneğe göre hesaplar.
"""

import os
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional

from .system_readers import _run, read_default_route_iface

HOST_INTERVAL_S = 10.0
GPU_INTERVAL_S = 10.0
GPU_COMMAND = [
    "nvidia-smi",
    "--query-gpu=utilization.gpu,temperature.gpu,clocks.gr",
    "--format=csv,noheader,nounits",
]

_PSI_SOME_RE = re.compile(r"^some\s+avg10=(\d+(?:\.\d+)?)(?:\s|$)", re.MULTILINE)
# Yalnız fiziksel diskler: loop, zram, ram, dm-*, md* alınmaz (sanal/bellek aygıtları).
_DISK_NAME_RE = re.compile(r"nvme\d+n\d+|sd[a-z]+|vd[a-z]+|mmcblk\d+")
_DISK_IO_TICKS_FIELD = 9      # /sys/block/<ad>/stat 10. alan: io_ticks (ms)
_NIC_FILES = ("rx_bytes", "tx_bytes", "rx_errors", "rx_dropped", "tx_errors", "tx_dropped")


def parse_psi(text: str) -> Optional[float]:
    match = _PSI_SOME_RE.search(text)
    return None if match is None else float(match.group(1))


def _read_text(path: Path) -> Optional[str]:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


@dataclass(frozen=True)
class NicCounters:
    rx_bytes: int
    tx_bytes: int
    rx_errors: int
    rx_dropped: int
    tx_errors: int
    tx_dropped: int


def read_nic_counters(iface: str, root: Path = Path("/sys/class/net")) -> Optional[NicCounters]:
    values = []
    for name in _NIC_FILES:
        text = _read_text(root / iface / "statistics" / name)
        if text is None:
            return None
        try:
            values.append(int(text.strip()))
        except ValueError:
            return None
    return NicCounters(*values)


def parse_proc_stat(text: str) -> Optional[tuple[str, int]]:
    """(durum harfi, utime+stime tik). Süreç adı boşluk/parantez içerebilir: son `)` sonrası okunur."""
    end = text.rfind(")")
    if end < 0:
        return None
    fields = text[end + 1:].split()
    if len(fields) < 13:
        return None
    try:
        return fields[0], int(fields[11]) + int(fields[12])
    except ValueError:
        return None


def read_disk_io_ticks(root: Path = Path("/sys/block")) -> dict[str, int]:
    """Fiziksel disklerin io_ticks sayacı (ms); okunamayan aygıt listede olmaz. Liste her çağrıda yeniden okunur."""
    try:
        names = [entry.name for entry in root.iterdir()]
    except OSError:
        return {}
    ticks: dict[str, int] = {}
    for name in names:
        if _DISK_NAME_RE.fullmatch(name) is None:
            continue
        text = _read_text(root / name / "stat")
        if text is None:
            continue
        fields = text.split()
        if len(fields) <= _DISK_IO_TICKS_FIELD:
            continue
        try:
            ticks[name] = int(fields[_DISK_IO_TICKS_FIELD])
        except ValueError:
            continue
    return ticks


@dataclass(frozen=True)
class GpuSample:
    util_pct: Optional[float]
    temp_c: Optional[float]
    clock_mhz: Optional[float]


def _float_or_none(token: str) -> Optional[float]:
    try:
        return float(token.strip())
    except ValueError:
        return None


def parse_nvidia_smi(text: str) -> Optional[GpuSample]:
    """İlk ekran kartının satırı: "util, sıcaklık, saat". Hiçbir değer okunamazsa None."""
    for line in text.splitlines():
        tokens = line.split(",")
        if len(tokens) < 3:
            continue
        values = [_float_or_none(token) for token in tokens[:3]]
        return None if all(v is None for v in values) else GpuSample(*values)
    return None


def read_gpu(runner=subprocess.run) -> Optional[GpuSample]:
    output = _run(GPU_COMMAND, runner)
    return None if output is None else parse_nvidia_smi(output)


@dataclass(frozen=True)
class HostSample:
    """Alan adları `host_samples` sütunlarıyla aynıdır; `*_err`/`*_drop` o örnekteki artıştır."""

    ts_ms: int
    iface: Optional[str]
    cpu_psi: Optional[float]
    mem_psi: Optional[float]
    io_psi: Optional[float]
    rx_bps: Optional[float]
    tx_bps: Optional[float]
    rx_err: int
    rx_drop: int
    tx_err: int
    tx_drop: int
    game_cpu_pct: Optional[float]
    game_state: Optional[str]
    gpu_util_pct: Optional[float]
    gpu_temp_c: Optional[float]
    gpu_clock_mhz: Optional[float]
    # En meşgul fiziksel diskin son örnekten beri meşgul kaldığı süre yüzdesi (0-100).
    disk_busy_pct: Optional[float] = None


def _delta(current: int, previous: int) -> int:
    """Sayaç geri giderse (kart/süreç sıfırlandı) artış 0 sayılır."""
    return current - previous if current >= previous else 0


class HostSampler:
    def __init__(
        self,
        psi_root: Path = Path("/proc/pressure"),
        net_root: Path = Path("/sys/class/net"),
        block_root: Path = Path("/sys/block"),
        proc_root: Path = Path("/proc"),
        gpu: Callable[[], Optional[GpuSample]] = read_gpu,
        iface: Callable[[], Optional[str]] = read_default_route_iface,
        mono: Callable[[], float] = time.monotonic,
        clk_tck: int = os.sysconf("SC_CLK_TCK"),
        ncpu: Optional[int] = os.cpu_count(),
    ):
        self._psi_root = psi_root
        self._net_root = net_root
        self._block_root = block_root
        self._proc_root = proc_root
        self._gpu = gpu
        self._iface = iface
        self._mono = mono
        self._clk_tck = clk_tck
        self._ncpu = ncpu or 1
        self._last_mono: Optional[float] = None
        self._last_iface: Optional[str] = None
        self._last_nic: Optional[NicCounters] = None
        self._last_ticks: dict[int, int] = {}
        self._last_disk_ticks: dict[str, int] = {}
        self._gpu_mono: Optional[float] = None
        self._gpu_sample: Optional[GpuSample] = None

    def due(self, mono_s: float) -> bool:
        return self._last_mono is None or mono_s - self._last_mono >= HOST_INTERVAL_S

    def sample(self, ts_ms: int, game_pids: Iterable[int]) -> HostSample:
        now = self._mono()
        elapsed = None if self._last_mono is None else now - self._last_mono
        if elapsed is not None and elapsed <= 0:
            elapsed = None

        iface = self._iface()
        nic = None if iface is None else read_nic_counters(iface, self._net_root)
        same_iface = iface is not None and iface == self._last_iface
        previous_nic = self._last_nic if same_iface else None
        rx_bps = tx_bps = None
        rx_err = rx_drop = tx_err = tx_drop = 0
        if nic is not None and previous_nic is not None:
            rx_err = _delta(nic.rx_errors, previous_nic.rx_errors)
            rx_drop = _delta(nic.rx_dropped, previous_nic.rx_dropped)
            tx_err = _delta(nic.tx_errors, previous_nic.tx_errors)
            tx_drop = _delta(nic.tx_dropped, previous_nic.tx_dropped)
            if elapsed is not None:
                rx_bps = _delta(nic.rx_bytes, previous_nic.rx_bytes) * 8 / elapsed
                tx_bps = _delta(nic.tx_bytes, previous_nic.tx_bytes) * 8 / elapsed

        game_cpu_pct, game_state = self._game(list(game_pids), elapsed)
        disk_busy_pct = self._disk_busy(elapsed)

        if self._gpu_mono is None or now - self._gpu_mono >= GPU_INTERVAL_S:
            self._gpu_sample = self._gpu()
            self._gpu_mono = now
        gpu = self._gpu_sample

        self._last_mono = now
        self._last_iface = iface
        self._last_nic = nic
        return HostSample(
            ts_ms=ts_ms,
            iface=iface,
            cpu_psi=self._psi("cpu"),
            mem_psi=self._psi("memory"),
            io_psi=self._psi("io"),
            rx_bps=rx_bps,
            tx_bps=tx_bps,
            rx_err=rx_err,
            rx_drop=rx_drop,
            tx_err=tx_err,
            tx_drop=tx_drop,
            game_cpu_pct=game_cpu_pct,
            game_state=game_state,
            gpu_util_pct=None if gpu is None else gpu.util_pct,
            gpu_temp_c=None if gpu is None else gpu.temp_c,
            gpu_clock_mhz=None if gpu is None else gpu.clock_mhz,
            disk_busy_pct=disk_busy_pct,
        )

    def _psi(self, name: str) -> Optional[float]:
        text = _read_text(self._psi_root / name)
        return None if text is None else parse_psi(text)

    def _disk_busy(self, elapsed: Optional[float]) -> Optional[float]:
        """En meşgul diskin yüzdesi; önceki örnekte de görülen aygıtların io_ticks farkından, 100'e kırpılır."""
        ticks = read_disk_io_ticks(self._block_root)
        previous = self._last_disk_ticks
        self._last_disk_ticks = ticks
        common = [name for name in ticks if name in previous]
        if elapsed is None or not common:
            return None
        busiest = max(_delta(ticks[name], previous[name]) for name in common)
        return min(100.0, busiest / (elapsed * 1000) * 100)

    def _game(self, pids: list[int], elapsed: Optional[float]):
        """(CPU yüzdesi, ilk okunabilen pid'in durum harfi). Yüzde, önceki örnekte de görülen pid'lerin tik farkından."""
        ticks: dict[int, int] = {}
        state = None
        for pid in pids:
            text = _read_text(self._proc_root / str(pid) / "stat")
            parsed = None if text is None else parse_proc_stat(text)
            if parsed is None:
                continue
            ticks[pid] = parsed[1]
            if state is None:
                state = parsed[0]
        previous = self._last_ticks
        self._last_ticks = ticks
        common = [pid for pid in ticks if pid in previous]
        if elapsed is None or not common or self._clk_tck <= 0:
            return None, state
        total = sum(_delta(ticks[pid], previous[pid]) for pid in common)
        return total / (elapsed * self._clk_tck) * 100 / self._ncpu, state
