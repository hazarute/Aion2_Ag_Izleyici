"""Paket kaydı sistem servisini uygulamayla eşler: ölçüm sürerken açık, değilse kapalı.

Servisi `scripts/paket-kaydi-kur.sh` kurar; açılışta kendiliğinden başlamaz. Aynı betik, kullanıcıya
yalnız bu birimi şifresiz `start`/`stop` ettiren bir yetki kuralı yazar. Komutlar her zaman
`--no-ask-password` ile gider: kural yoksa şifre penceresi çıkmaz, komut başarısız olur.

Uygulama çökerse ya da zorla kapatılırsa servisi "bekçi" kapatır: bu modülü çalıştıran küçük bir alt
süreç, uygulamaya bağlı borusu kapanana dek bekler ve sonra servisi durdurur.
"""

import logging
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

log = logging.getLogger("aion2_ag_izleyici")

UNIT_NAME = "aion2-paket-kaydi.service"
UNIT_FILE = Path("/etc/systemd/system") / UNIT_NAME
CHECK_EVERY_S = 15      # ölçüm sürerken servisin hâlâ açık olduğuna bu aralıkla bakılır
RETRY_AFTER_S = 300     # açılamayan servis (ör. yetki kuralı yok) bu süreden önce yeniden denenmez
POLL_S = 1.0

PROJECT_ROOT = Path(__file__).resolve().parent.parent
_TIMEOUT_S = 5


class PcapService:
    def __init__(self, runner: Callable = subprocess.run, unit_file: Path = UNIT_FILE):
        self._runner = runner
        self._unit_file = Path(unit_file)

    def installed(self) -> bool:
        return self._unit_file.is_file()

    def is_active(self) -> bool:
        return self._systemctl("is-active")

    def start(self) -> bool:
        return self._systemctl("start")

    def stop(self) -> bool:
        """Komut her zaman gider: yeniden başlamayı bekleyen birim "aktif" görünmez ama biraz sonra
        açılır. Zaten kapalı birimde `stop` zararsızdır."""
        return self._systemctl("stop")

    def _systemctl(self, verb: str) -> bool:
        try:
            result = self._runner(["systemctl", "--no-ask-password", verb, UNIT_NAME],
                                  capture_output=True, text=True, errors="replace",
                                  timeout=_TIMEOUT_S)
        except (OSError, subprocess.SubprocessError, ValueError):
            return False
        return result.returncode == 0


def follow(service: PcapService, wanted: Callable[[], bool], stop_event: threading.Event,
           clock: Callable[[], float] = time.monotonic) -> None:
    """`wanted()` değiştikçe servisi açıp kapatır; `stop_event` kurulunca kapatıp döner."""
    last = None
    next_check = 0.0
    failing = False
    try:
        while not stop_event.is_set():
            want = wanted()
            changed = want != last
            last = want
            if not want:
                if changed and not service.stop():
                    log.warning("Paket kaydı durdurulamadı")
            elif (changed and not failing) or clock() >= next_check:
                if service.is_active() or service.start():
                    failing = False
                    next_check = clock() + CHECK_EVERY_S
                else:
                    if not failing:
                        log.warning("Paket kaydı başlatılamadı; %d sn sonra yeniden denenecek. Sürekli "
                                    "oluyorsa 'sudo bash scripts/paket-kaydi-kur.sh' ile yeniden kur",
                                    RETRY_AFTER_S)
                    failing = True
                    next_check = clock() + RETRY_AFTER_S
            stop_event.wait(POLL_S)
    finally:
        service.stop()


def spawn_guard() -> subprocess.Popen:
    """Bekçiyi ayrı oturumda başlatır: terminaldeki Ctrl+C ona ulaşmaz."""
    return subprocess.Popen([sys.executable, "-m", "aion2_ag_izleyici.pcap_service"],
                            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True, cwd=PROJECT_ROOT)


def close_guard(proc: subprocess.Popen) -> None:
    """Boruyu kapatır ve bekçinin işini bitirmesini bekler: hemen yeniden açılan uygulamanın
    başlattığı kaydı eski bekçi sonradan kapatmasın."""
    try:
        proc.stdin.close()
        proc.wait(timeout=_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired):
        log.warning("Paket kaydı bekçisi zamanında kapanmadı")


def ignore_stop_signals() -> None:
    """systemd uygulamayı durdururken gruptaki herkese SIGTERM yollar; bekçi işini bitirmeli."""
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, signal.SIG_IGN)


def guard_main(stream, service: PcapService) -> None:
    ignore_stop_signals()
    stream.read()      # uygulama nasıl biterse bitsin boru kapanır
    service.stop()


if __name__ == "__main__":
    guard_main(sys.stdin.buffer, PcapService())
