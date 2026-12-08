"""Komut satırı girişi: `python3 -m aion2_ag_izleyici run`.

`start`, `stop` ve `status` masaüstü kısayollarının kullandığı komutlardır; `autostart`
bilgisayara girişte otomatik başlatmayı açar/kapatır (iş `autostart.py`'de yapılır); `rapor` son yapay zekâ
değerlendirmelerini veritabanından salt okunur okuyup yazdırır. Her alt komut
`build_parser` içinde kendi işlevini `set_defaults(func=...)` ile bağlar.
"""

import argparse
import contextlib
import errno
import http.client
import json
import logging
import logging.handlers
import os
import shutil
import signal
import re
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import warnings
import webbrowser
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Optional

from . import APP_ID, autostart, pcap_service
from .db import Database, DatabaseVersionError
from .host_readers import HostSampler
from .monitor import Monitor
from .paths import config_dir, db_path, pcap_ring_dir, pcap_saved_dir, state_dir
from .pcap_snapshot import PcapSnapshotter
from .probes import Resolver
from .reporter import Reporter, cached_providers_loader
from .route_trace import RouteTracer
from .system_readers import read_warp_status
from .web import DEFAULT_PORT, make_server

log = logging.getLogger("aion2_ag_izleyici")

PID_FILE_NAME = "izleyici.pid"
LOG_FILE_NAME = "izleyici.log"
STARTUP_LOG_NAME = "izleyici-baslatma.log"   # start: arka plandaki kopyanın stderr çıktısı
LOG_MAX_BYTES = 5 * 1024 * 1024
LOG_BACKUPS = 2

PROJECT_ROOT = Path(__file__).resolve().parent.parent
START_WAIT_S = 10.0        # start: arka plandaki kopyanın yanıt vermesi için en çok bekleme
STOP_WAIT_S = 10.0         # stop: kapanışın tamamlanması için en çok bekleme
POLL_INTERVAL_S = 0.1
BACKGROUND_JOIN_S = 2.0    # kapanış: her arka plan iş parçacığı için en çok bekleme
AI_CONFIG_NAME = "ai.json"
NOTIFICATION_TITLE = "Ağ İzleyici"


# --- günlük -----------------------------------------------------------------

def setup_logging(log_file: Path) -> logging.Handler:
    handler = logging.handlers.RotatingFileHandler(
        log_file, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    log.addHandler(handler)
    if log.level == logging.NOTSET or log.level > logging.INFO:
        log.setLevel(logging.INFO)
    return handler


def teardown_logging(handler: logging.Handler) -> None:
    log.removeHandler(handler)
    handler.close()


# --- başlatma yardımcıları ------------------------------------------------------

def start_measuring(monitor: Monitor) -> None:
    """Varsayılan hedefleri ekler; ölçüm yalnızca `auto_start` açıksa başlar."""
    monitor.ensure_default_targets()
    if monitor.settings()["auto_start"]:
        monitor.start()


def _run_route_tracer(tracer: RouteTracer, monitor: Monitor, stop_event: threading.Event) -> None:
    """Yol takibini yalnız ölçüm açıkken yürütür: ölçüm duraklatıldıysa hiçbir aktif paket gitmez."""
    while not stop_event.is_set():
        if monitor.is_running():
            try:
                tracer.step(time.monotonic(), should_continue=monitor.is_running)
            except Exception:
                log.warning("Yol takibi turu başarısız oldu", exc_info=True)
        stop_event.wait(tracer.POLL_S)


def start_background_threads(app: "_App", monitor: Monitor, db: Database) -> None:
    """Yol takibi (`ag-izleyici-yol`), paket kaydı anlık görüntüsü (`ag-izleyici-paket`) ve
    saatlik raporlayıcıyı (`ag-izleyici-rapor`) başlatır.
    Faz 2 tabloları yoksa (eski/yarım şema) hiçbiri başlamaz.
    Her biri kendi içinde korunur: biri başlatılamazsa diğerleri yine başlar."""
    if not db.faz2_enabled or monitor.alerts is None:
        return
    pcap_available: Callable[[], bool] = lambda: False
    try:
        tracer = RouteTracer(db, monitor.alerts, monitor.game_ips_snapshot, Resolver(),
                             read_warp_status)
        monitor.add_red_listener(tracer.request_extra)
        app.start_background("ag-izleyici-yol",
                             lambda stop_event: _run_route_tracer(tracer, monitor, stop_event))
    except Exception:
        log.exception("Yol takibi başlatılamadı; diğer arka plan işleri sürüyor")
    try:
        snapshotter = PcapSnapshotter(db, pcap_ring_dir(), pcap_saved_dir(),
                                      monitor.game_peers_between)
        monitor.add_red_listener(snapshotter.on_red)
        pcap_available = snapshotter.available
        app.start_background("ag-izleyici-paket", snapshotter.run_forever)
    except Exception:
        log.exception("Paket kaydı anlık görüntüsü başlatılamadı; diğer arka plan işleri sürüyor")
    try:
        reporter = Reporter(db, cached_providers_loader(config_dir() / AI_CONFIG_NAME),
                            pcap_available=pcap_available)
        app.ai_enabled = reporter.enabled   # arayüzdeki "son değerlendirme" kutusu "kapalı"yı buradan bilir
        app.start_background("ag-izleyici-rapor", reporter.run_forever)
    except Exception:
        log.exception("Saatlik değerlendirme başlatılamadı; diğer arka plan işleri sürüyor")


def start_capture_control(app: "_App", monitor: Monitor, port: int,
                          service: Optional[pcap_service.PcapService] = None,
                          spawn: Callable = pcap_service.spawn_guard) -> None:
    """Paket kaydı servisini ölçümle birlikte açıp kapatır (`ag-izleyici-paket-servisi`).
    Yalnız varsayılan porttaki kopya yönetir: ikinci bir kopya kapanırken ötekinin kaydını kesmesin."""
    if port != DEFAULT_PORT:
        return
    service = service if service is not None else pcap_service.PcapService()
    if not service.installed():
        return
    try:
        guard = spawn()
    except Exception:
        log.exception("Paket kaydı bekçisi başlatılamadı; kayıt açılmayacak")
        return

    def run(stop_event: threading.Event) -> None:
        try:
            pcap_service.follow(service, monitor.is_running, stop_event)
        finally:
            pcap_service.close_guard(guard)

    app.start_background("ag-izleyici-paket-servisi", run)


def _port_is_free(port: int) -> bool:
    """Port boş mu? Monitor kurulmadan önce bakılır: kurucusu açık olayları kapatır ve
    aynı veritabanını kullanan çalışan bir kopyanın olaylarına dokunmamalı."""
    if port == 0:
        return True
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _port_in_use_message(port: int) -> str:
    return f"{port} portu başka bir program tarafından kullanılıyor. Ağ İzleyici açılamadı."


def _open_browser(url: str) -> None:
    try:
        webbrowser.open(url)
    except Exception:
        log.exception("Tarayıcı açılamadı")


class _App:
    """Çalışan kopyanın kapanış sırası: ölçüm, sunucu, veritabanı, PID dosyası.

    `request_shutdown` ve `close` her iş parçacığından, birden çok kez çağrılabilir.
    """

    def __init__(self, db: Database, monitor: Monitor, pid_path: Path):
        self.db = db
        self.monitor = monitor
        self.pid_path = pid_path
        self.server = None
        self.ai_enabled: Callable[[], bool] = lambda: False   # raporlayıcı kurulunca onun `enabled`i
        self._background: list[tuple[threading.Thread, threading.Event]] = []
        self._lock = threading.Lock()
        self._shutdown_requested = False
        self._closed = False

    def attach(self, server) -> bool:
        """Sunucuyu bağlar; sunucu kurulurken kapatma istendiyse False döner."""
        with self._lock:
            self.server = server
            return not self._shutdown_requested

    def request_shutdown(self) -> None:
        """Ölçümü kapatır ve `serve_forever` döngüsünü bitirir (ayrı iş parçacığında çalışır)."""
        with self._lock:
            if self._shutdown_requested:
                return
            self._shutdown_requested = True
            server = self.server
        try:
            self.monitor.shutdown()
        except Exception:
            log.exception("Ölçüm kapatılırken hata")
        if server is not None:
            server.shutdown()

    def start_background(self, name: str, target: Callable[[threading.Event], None]) -> None:
        """`target(stop_event)` işini adlandırılmış bir daemon iş parçacığında başlatır;
        `close` olayı kurar ve iş parçacığını bekler."""
        stop_event = threading.Event()
        thread = threading.Thread(target=target, args=(stop_event,), daemon=True, name=name)
        self._background.append((thread, stop_event))
        thread.start()

    def _stop_background(self) -> None:
        for _thread, stop_event in self._background:
            stop_event.set()
        for thread, _stop_event in self._background:
            thread.join(timeout=BACKGROUND_JOIN_S)
            if thread.is_alive():
                log.warning("Arka plan iş parçacığı zamanında durmadı: %s", thread.name)

    def request_shutdown_async(self, *_signal_args) -> None:
        # Sinyal işleyicisi ana iş parçacığında koşar; server.shutdown() orada beklerse
        # serve_forever ile kilitlenir. Bu yüzden iş ayrı iş parçacığına verilir.
        threading.Thread(target=self.request_shutdown, daemon=True,
                         name="ag-izleyici-kapanis").start()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        for step in (self._stop_background, self.monitor.shutdown, self._close_server,
                     self.db.close, self._remove_pid_file):
            try:
                step()
            except Exception:
                log.exception("Kapanış adımı başarısız: %s", getattr(step, "__name__", step))

    def _close_server(self) -> None:
        if self.server is not None:
            self.server.server_close()

    def _remove_pid_file(self) -> None:
        try:
            if self.pid_path.read_text(encoding="utf-8").strip() == str(os.getpid()):
                self.pid_path.unlink()
        except FileNotFoundError:
            pass


# --- run ----------------------------------------------------------------------

def _cmd_run(args: argparse.Namespace) -> int:
    state = state_dir()
    handler = setup_logging(state / LOG_FILE_NAME)
    try:
        return _run(args.port, not args.no_browser, state / PID_FILE_NAME)
    except Exception:
        log.exception("Ağ İzleyici beklenmedik bir hatayla durdu")
        raise   # hata terminale/başlatma günlüğüne de düşer; çıkış kodu eskisi gibi
    finally:
        teardown_logging(handler)


def _report_start_error(message: str) -> None:
    """Başlatma hatası hem terminale hem günlüğe yazılır (arka planda stderr kimsenin gözünde değil)."""
    print(message, file=sys.stderr)
    log.error("%s", message)


def _run(port: int, open_browser: bool, pid_path: Path) -> int:
    if not _port_is_free(port):
        _report_start_error(_port_in_use_message(port))
        return 1
    try:
        db = Database(db_path())
    except DatabaseVersionError as exc:   # daha yeni şemalı veritabanı: açılmaz, dokunulmaz
        _report_start_error(f"{exc} Ağ İzleyici açılamadı.")
        return 1
    app: Optional[_App] = None
    previous: dict = {}
    try:
        monitor = Monitor(db, host_sampler=HostSampler() if db.faz2_enabled else None)
        app = _App(db, monitor, pid_path)
        try:
            server = make_server(monitor, db, port, on_shutdown=app.request_shutdown,
                                 ai_enabled=lambda: app.ai_enabled())
        except OSError as exc:   # boş görünen port arada alındı (yarış) ya da izin yok
            if exc.errno == errno.EADDRINUSE:
                _report_start_error(_port_in_use_message(port))
            else:
                _report_start_error(
                    f"{port} portuna bağlanılamadı ({exc.strerror}). Ağ İzleyici açılamadı.")
            return 1
        bound_port = server.server_address[1]
        pid_path.write_text(str(os.getpid()), encoding="utf-8")
        # İşleyiciler kapanış bitene (app.close) dek yerinde kalır: kapanış sırasında gelen
        # ikinci sinyal süreci öldürmemeli.
        previous = {sig: signal.signal(sig, app.request_shutdown_async)
                    for sig in (signal.SIGTERM, signal.SIGINT)}
        start_measuring(monitor)
        try:
            start_background_threads(app, monitor, db)
        except Exception:
            log.exception("Arka plan iş parçacıkları başlatılamadı; ölçüm yine de sürüyor")
        try:
            start_capture_control(app, monitor, bound_port)
        except Exception:
            log.exception("Paket kaydı yönetimi başlatılamadı; ölçüm yine de sürüyor")
        log.info("Ağ İzleyici başladı: http://127.0.0.1:%d (pid %d)", bound_port, os.getpid())
        if open_browser:
            threading.Thread(target=_open_browser, args=(f"http://127.0.0.1:{bound_port}",),
                             daemon=True, name="ag-izleyici-tarayici").start()
        if app.attach(server):
            server.serve_forever()
        log.info("Ağ İzleyici kapanıyor")
        return 0
    finally:
        if app is not None:
            app.close()
        else:
            db.close()
        for sig, old in previous.items():
            signal.signal(sig, old)


# --- health, start, stop, status ------------------------------------------------

def health(port: int, timeout_s: float = 1.0) -> str:
    """127.0.0.1:port kimde? "ours" (bizim uygulama), "other" (başka bir program dinliyor) veya
    "none" (kimse dinlemiyor).

    Bağlantı kurulamazsa "none"; bağlantı kurulup yanıt HTTP/JSON olarak bizden değilse ya da
    zaman aşımına uğrarsa (HTTP konuşmayan yabancı servis) "other" döner.
    """
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout_s)
    try:
        try:
            conn.connect()
        except OSError:
            return "none"
        try:
            conn.request("GET", "/api/health")   # Host başlığı otomatik: 127.0.0.1:<port>
            response = conn.getresponse()
            body = response.read(64 * 1024)
            status = response.status
        except (OSError, http.client.HTTPException):
            return "other"
        if status != 200:
            return "other"
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            return "other"
        return "ours" if isinstance(data, dict) and data.get("app") == APP_ID else "other"
    finally:
        conn.close()


def _notify_failure(message: str, detail: Optional[str] = None) -> None:
    """Hata mesajı stderr'e yazılır (varsa nedeni de bir satır olarak); `notify-send` varsa
    yalnızca kısa mesaj masaüstü bildirimi olarak da gösterilir."""
    print(message, file=sys.stderr)
    if detail:
        print(detail, file=sys.stderr)
    if shutil.which("notify-send") is None:
        return
    try:
        subprocess.run(["notify-send", NOTIFICATION_TITLE, message], check=False, timeout=5,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        pass   # bildirim gösterilemedi: mesaj zaten stderr'de


@contextlib.contextmanager
def _quiet_resource_warnings():
    """Arka plana bilerek bırakılan alt süreç nesnesi çöpe giderken ResourceWarning vermesin."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", ResourceWarning)
        yield


def _cmd_start(args: argparse.Namespace) -> int:
    port = args.port
    url = f"http://127.0.0.1:{port}"
    state = health(port)
    if state == "ours":
        _open_browser(url)
        return 0
    if state == "other":
        _notify_failure(_port_in_use_message(port))
        return 1
    state_path = state_dir()
    startup_log = state_path / STARTUP_LOG_NAME
    proc = None
    try:
        # Çocuğun stderr'i başlatma günlüğüne gider (her start'ta sıfırlanır, yalnızca bize açık).
        with open(startup_log, "w", encoding="utf-8",
                  opener=lambda path, flags: os.open(path, flags, 0o600)) as startup_file:
            os.fchmod(startup_file.fileno(), 0o600)
            proc = subprocess.Popen(
                [sys.executable, "-m", "aion2_ag_izleyici", "run", "--no-browser",
                 "--port", str(port)],
                start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=startup_file, cwd=PROJECT_ROOT)
    except OSError:
        _fail_start(state_path)
        return 1
    deadline = time.monotonic() + START_WAIT_S
    while True:
        state = health(port)
        exited = proc.poll() is not None
        if state == "ours" or exited or time.monotonic() >= deadline:
            break
        time.sleep(POLL_INTERVAL_S)
    if state != "ours" and exited:
        state = health(port)   # çift tıklamada ikinci kopya portu kaybedip çıkar; ilk kopya bizimdir
    with _quiet_resource_warnings():
        proc = None   # alt süreç bilerek arka planda bırakılır; nesnesi burada atılır
    if state == "ours":
        _open_browser(url)
        return 0
    _fail_start(state_path)
    return 1


def _last_line(path: Path) -> Optional[str]:
    """Dosyanın son boş olmayan satırı; dosya yok/boşsa None."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        if line.strip():
            return line.strip()
    return None


def _fail_start(state_path: Path) -> None:
    """Ayrıntıyı gerçekten içeren dosyayı gösterir: başlatma günlüğü doluysa o, değilse normal günlük."""
    startup_log = state_path / STARTUP_LOG_NAME
    cause = _last_line(startup_log)
    cited = startup_log if cause else state_path / LOG_FILE_NAME
    _notify_failure(f"Ağ İzleyici başlatılamadı. Ayrıntı: {cited}", cause)


def _post_shutdown(port: int) -> bool:
    """`POST /api/shutdown`; sunucu kabul ettiyse True."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("POST", "/api/shutdown", body=b"{}",
                     headers={"Content-Type": "application/json"})
        response = conn.getresponse()
        response.read(64 * 1024)
        return response.status == 200
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def _read_pid(pid_path: Path) -> Optional[int]:
    """PID dosyasındaki pozitif tam sayı; yoksa, okunamıyorsa veya bozuksa None.

    Bozuk içerik dosyanın eski/yalan olduğunu gösterir ve dosya silinir; okunamayan dosyaya
    dokunulmaz.
    """
    try:
        text = pid_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):   # dosya yok ya da okunamıyor
        return None
    text = text.strip()
    if text.isascii() and text.isdigit() and len(text) <= 10 and int(text) > 0:
        return int(text)
    _remove_quietly(pid_path)
    return None


def _remove_quietly(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def _cmdline(pid: int) -> Optional[list[str]]:
    """/proc/<pid>/cmdline parçaları; süreç yoksa (veya zombi/boşsa) None."""
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return None
    parts = [part.decode("utf-8", "replace") for part in raw.split(b"\0") if part]
    return parts or None


def _is_ours(tokens: Optional[list[str]]) -> bool:
    return bool(tokens) and any("aion2_ag_izleyici" in token for token in tokens)


def _port_of(tokens: list[str]) -> int:
    """Bir `run` komut satırındaki port (verilmediyse varsayılan)."""
    for index, token in enumerate(tokens):
        value = None
        if token == "--port" and index + 1 < len(tokens):
            value = tokens[index + 1]
        elif token.startswith("--port="):
            value = token[len("--port="):]
        if value is not None:
            try:
                return int(value)
            except ValueError:
                return -1
    return DEFAULT_PORT


def _verified_instance(pid: Optional[int], port: int) -> Optional[int]:
    """Sinyal göndermek güvenli mi? PID, /proc cmdline'ı ile doğrulanmış, bu portta `run`
    çalıştıran bir Ağ İzleyici süreci ise kendisi; değilse None."""
    if pid is None or pid <= 0 or pid == os.getpid():
        return None
    tokens = _cmdline(pid)
    if not _is_ours(tokens) or "run" not in tokens or _port_of(tokens) != port:
        return None
    return pid


def _wait_stopped(port: int, pid: Optional[int]) -> bool:
    deadline = time.monotonic() + STOP_WAIT_S
    while True:
        gone = pid is None or not _is_ours(_cmdline(pid))
        if gone and health(port, timeout_s=0.5) == "none":
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(POLL_INTERVAL_S)


def _cmd_stop(args: argparse.Namespace) -> int:
    port = args.port
    pid_path = state_dir() / PID_FILE_NAME
    pid = _read_pid(pid_path)
    if pid is not None and not _is_ours(_cmdline(pid)):
        _remove_quietly(pid_path)   # böyle bir Ağ İzleyici süreci yok: eski PID dosyası
    verified = _verified_instance(pid, port)
    state = health(port)
    waited_pid = None
    if state == "ours" and _post_shutdown(port):
        pass
    elif verified is not None:
        try:
            os.kill(verified, signal.SIGTERM)
        except ProcessLookupError:
            pass
        except OSError as exc:
            print(f"Ağ İzleyici kapatılamadı ({exc.strerror}).", file=sys.stderr)
            return 1
        waited_pid = verified
    elif state == "ours":
        print("Ağ İzleyici kapatılamadı: kapatma isteği kabul edilmedi.", file=sys.stderr)
        return 1
    else:
        print("Ağ İzleyici zaten kapalı.")
        return 0
    if not _wait_stopped(port, waited_pid):
        print("Ağ İzleyici kapanmadı.", file=sys.stderr)
        return 1
    if waited_pid is not None and _read_pid(pid_path) == waited_pid:
        _remove_quietly(pid_path)
    print("Ağ İzleyici kapatıldı.")
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    port = args.port
    state = health(port)
    if state == "ours":
        print(f"Ağ İzleyici çalışıyor: http://127.0.0.1:{port}")
        return 0
    if state == "other":
        print(f"{port} portu başka bir program tarafından kullanılıyor; Ağ İzleyici bu portta "
              "çalışmıyor.", file=sys.stderr)
        return 1
    print("Ağ İzleyici kapalı.")
    return 0


# --- autostart -------------------------------------------------------------------

def _cmd_autostart(args: argparse.Namespace) -> int:
    try:
        if args.action == "enable":
            autostart.enable()
            print("Bilgisayara girişte otomatik başlatma açıldı.")
        elif args.action == "disable":
            autostart.disable()
            print("Otomatik başlatma kapatıldı; çalışan uygulama durmadı.")
        else:
            state = autostart.status()
            if not state["available"]:
                print(state["message"], file=sys.stderr)
                return 1
            print("Açılışta otomatik başlatma: " + ("açık." if state["enabled"] else "kapalı."))
            if state["message"]:
                print(state["message"], file=sys.stderr)
    except autostart.AutostartError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


# --- rapor -------------------------------------------------------------------------

NO_REPORTS_TEXT = "Henüz değerlendirme raporu yok."
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_STATUS_TEXT = {"done": "Tamamlandı", "pending": "Bekliyor", "failed": "Başarısız",
                "disabled": "Kapalı"}
_OVERALL_TEXT = {"iyi": "İyi", "dikkat": "Dikkat", "kotu": "Kötü"}
_CAUSE_TEXT = {"ev_agi": "ev ağı", "internet_saglayici": "internet sağlayıcı", "warp": "WARP",
               "oyun_sunucusu_yolu": "oyun sunucusuna giden yol", "bilgisayar": "bilgisayar",
               "belirsiz": "belirsiz"}
_CONFIDENCE_TEXT = {"dusuk": "düşük", "orta": "orta", "yuksek": "yüksek"}
_NOTE_KINDS = (("eksik_olcum", "Eksik ölçüm"), ("yanlis_alarm", "Yanlış alarm"),
               ("sinir_onerisi", "Eşik önerisi"), ("diger", "Diğer"))
_REPORT_QUERY = ("SELECT hour_start_ms, status, provider, model, overall, summary, fail_reason, "
                 "payload, response FROM ai_reports WHERE status != 'quiet' "
                 "ORDER BY hour_start_ms DESC, id DESC LIMIT ?")


def _positive_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("sayı olmalı") from None
    if value < 1:
        raise argparse.ArgumentTypeError("en az 1 olmalı")
    return value


def _plain(value) -> str:
    """Servis cevabından gelen metin terminale yazılırken kontrol karakterlerinden arındırılır."""
    return _CONTROL_CHARS.sub("", str(value)).strip()


def _json_or_none(text) -> Optional[dict]:
    if not text:
        return None
    try:
        value = json.loads(text)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _read_reports(path: Path, limit: int) -> list[dict]:
    """Veritabanından son `limit` raporu (quiet hariç, yeniden eskiye) salt okunur okur.
    Dosya yoksa ya da rapor tablosu yoksa (eski şema) boş liste döner; hiçbir şey yazılmaz."""
    if not path.is_file():
        return []
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        rows = conn.execute(_REPORT_QUERY, (limit,)).fetchall()
    except sqlite3.OperationalError:   # ai_reports tablosu yok: Faz 2 öncesi şema
        return []
    finally:
        conn.close()
    names = ("hour_start_ms", "status", "provider", "model", "overall", "summary", "fail_reason",
             "payload", "response")
    reports = []
    for row in rows:
        report = dict(zip(names, row))
        report["payload"] = _json_or_none(report["payload"])
        report["response"] = _json_or_none(report["response"])
        reports.append(report)
    return reports


def _hour_label(hour_start_ms: int) -> str:
    start = datetime.fromtimestamp(hour_start_ms / 1000).astimezone()
    return f"{start:%Y-%m-%d %H:%M}–{start + timedelta(hours=1):%H:%M}"


def _layer_by_moment(payload: Optional[dict]) -> dict[str, str]:
    """İçerikteki an kimliği -> katman: pencereli anlardan `katman` alanı, tek satırlık anlardan
    satırın üçüncü sözcüğü ("a5 olay router latency_ms ...")."""
    layers: dict[str, str] = {}
    if not payload:
        return layers
    for moment in payload.get("anlar") or []:
        if isinstance(moment, dict) and moment.get("an_id") and moment.get("katman"):
            layers[str(moment["an_id"])] = str(moment["katman"])
    for line in payload.get("tek_satir_anlar") or []:
        parts = line.split() if isinstance(line, str) else []
        if len(parts) >= 3:
            layers.setdefault(parts[0], parts[2])
    return layers


def _format_report(report: dict) -> list[str]:
    lines = [f"== {_hour_label(report['hour_start_ms'])} =="]
    status = _STATUS_TEXT.get(report["status"], _plain(report["status"]))
    if report["status"] == "failed" and report["fail_reason"]:
        status += f" ({_plain(report['fail_reason'])})"
    lines.append(f"Durum: {status}")
    response = report["response"]
    if report["status"] != "done" or not response:
        return lines
    service = _plain(report["provider"] or "—")
    if report["model"]:
        service += f" ({_plain(report['model'])})"
    lines.append(f"Cevap veren servis: {service}")
    overall = response.get("genel_durum")
    lines.append(f"Genel durum: {_OVERALL_TEXT.get(overall, _plain(overall))}")
    lines.append(f"Özet: {_plain(response.get('ozet', ''))}")
    unverified = response.get("dogrulanmayan_sayilar")
    if isinstance(unverified, list) and unverified:
        lines.append("Doğrulanamayan sayılar: "
                     + ", ".join(_plain(str(n)) for n in unverified))
    problems = response.get("icerik_sorunlari")
    if isinstance(problems, list) and problems:     # hiçbir servis temiz cevap vermedi
        lines.append("İçerik uyarısı (yapay zekâ metni verilerle çelişiyor): "
                     + "; ".join(_plain(str(p)) for p in problems))
    layers = _layer_by_moment(report["payload"])
    moments = [m for m in response.get("anlar") or [] if isinstance(m, dict)]
    if moments:
        lines.append("Anlar:")
    for moment in moments:
        an_id = _plain(moment.get("an_id", "?"))
        cause = moment.get("sebep")
        confidence = moment.get("guven")
        lines.append(f"  - {an_id} (katman: {_plain(layers.get(an_id, 'bilinmiyor'))}) "
                     f"sebep: {_CAUSE_TEXT.get(cause, _plain(cause))}, "
                     f"güven: {_CONFIDENCE_TEXT.get(confidence, _plain(confidence))}")
        lines.append(f"    Kanıt: {_plain(moment.get('kanit', ''))}")
        corrections = moment.get("duzeltme")
        if isinstance(corrections, list) and corrections:
            lines.append("    Uygulama düzeltmesi: "
                         + "; ".join(_plain(str(c)) for c in corrections))
    notes = [n for n in response.get("gelistirme_notlari") or [] if isinstance(n, dict)]
    if notes:
        lines.append("Geliştirme notları:")
    for note in notes:
        lines.append(f"  - [{_note_kind_label(note.get('tur'))}] {_plain(note.get('metin', ''))}")
    return lines


def _note_kind_label(kind) -> str:
    return dict(_NOTE_KINDS).get(kind, _plain(kind))


def _format_notes(reports: list[dict]) -> list[str]:
    """Son raporların geliştirme notları: türe göre gruplu, aynı metin tekrar sayılı."""
    counts: dict[str, dict[str, int]] = {}
    for report in reports:
        response = report["response"] or {}
        for note in response.get("gelistirme_notlari") or []:
            if isinstance(note, dict) and _plain(note.get("metin", "")):
                group = counts.setdefault(str(note.get("tur")), {})
                text = _plain(note["metin"])
                group[text] = group.get(text, 0) + 1
    if not counts:
        return [f"Son {len(reports)} raporda geliştirme notu yok."]
    known = [kind for kind, _label in _NOTE_KINDS]
    lines = [f"Geliştirme notları (son {len(reports)} rapor):"]
    for kind in known + sorted(set(counts) - set(known)):
        if kind not in counts:
            continue
        lines += ["", _note_kind_label(kind)]
        for text, count in sorted(counts[kind].items(), key=lambda item: -item[1]):
            lines.append(f"  - {text}" + (f" ({count} kez)" if count > 1 else ""))
    return lines


def _cmd_rapor(args: argparse.Namespace) -> int:
    reports = _read_reports(db_path(), args.son)
    if not reports:
        print(NO_REPORTS_TEXT)
        return 0
    if args.notlar:
        print("\n".join(_format_notes(reports)))
        return 0
    blocks = ["\n".join(_format_report(report)) for report in reports]
    print("\n\n".join(blocks))
    return 0


# --- komut satırı -----------------------------------------------------------------

def _port_arg(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("port bir sayı olmalı") from None
    if not 1 <= value <= 65535:
        raise argparse.ArgumentTypeError("port 1 ile 65535 arasında olmalı")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ag-izleyici", description="Aion 2 Ağ İzleyici")
    sub = parser.add_subparsers(dest="command", required=True, metavar="komut")
    run = sub.add_parser("run", help="Ön planda çalıştırır")
    run.add_argument("--port", type=_port_arg, default=DEFAULT_PORT,
                     help=f"Dinlenecek port (varsayılan {DEFAULT_PORT})")
    run.add_argument("--no-browser", action="store_true",
                     help="Tarayıcıyı otomatik açma")
    run.set_defaults(func=_cmd_run)
    for name, func, help_text in (
            ("start", _cmd_start, "Arka planda açar ve tarayıcıyı gösterir (açıksa yalnızca tarayıcıyı açar)"),
            ("stop", _cmd_stop, "Çalışan kopyayı kapatır"),
            ("status", _cmd_status, "Açık mı kapalı mı gösterir")):
        sub_parser = sub.add_parser(name, help=help_text)
        sub_parser.add_argument("--port", type=_port_arg, default=DEFAULT_PORT,
                                help=f"Port (varsayılan {DEFAULT_PORT})")
        sub_parser.set_defaults(func=func)
    auto = sub.add_parser("autostart", help="Bilgisayara girişte otomatik başlatmayı yönetir")
    auto.add_argument("action", choices=("enable", "disable", "status"),
                      metavar="{enable,disable,status}",
                      help="enable: aç, disable: kapat, status: durumu göster")
    auto.set_defaults(func=_cmd_autostart)
    rapor = sub.add_parser(
        "rapor", help="Son yapay zekâ değerlendirmelerini yazdırır (uygulama açıkken de çalışır)")
    rapor.add_argument("--son", type=_positive_int, default=5, metavar="N",
                       help="Gösterilecek son rapor sayısı (varsayılan 5)")
    rapor.add_argument("--notlar", action="store_true",
                       help="Yalnız geliştirme notlarını türe göre gruplu ve tekrar sayılı yazdırır")
    rapor.set_defaults(func=_cmd_rapor)
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
