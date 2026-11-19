"""Komut satırı girişi: `python3 -m aion2_ag_izleyici run`.

Görev 11 `start`, `stop` ve `status` alt komutlarını ekler; her alt komut
`build_parser` içinde kendi işlevini `set_defaults(func=...)` ile bağlar.
"""

import argparse
import errno
import logging
import logging.handlers
import os
import signal
import socket
import sys
import threading
import webbrowser
from pathlib import Path
from typing import Optional

from .db import Database
from .monitor import Monitor
from .paths import db_path, state_dir
from .web import DEFAULT_PORT, make_server

log = logging.getLogger("aion2_ag_izleyici")

PID_FILE_NAME = "izleyici.pid"
LOG_FILE_NAME = "izleyici.log"
LOG_MAX_BYTES = 5 * 1024 * 1024
LOG_BACKUPS = 2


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
        for step in (self.monitor.shutdown, self._close_server, self.db.close,
                     self._remove_pid_file):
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
    finally:
        teardown_logging(handler)


def _run(port: int, open_browser: bool, pid_path: Path) -> int:
    if not _port_is_free(port):
        print(_port_in_use_message(port), file=sys.stderr)
        return 1
    db = Database(db_path())
    app: Optional[_App] = None
    previous: dict = {}
    try:
        monitor = Monitor(db)
        app = _App(db, monitor, pid_path)
        try:
            server = make_server(monitor, db, port, on_shutdown=app.request_shutdown)
        except OSError as exc:   # boş görünen port arada alındı (yarış) ya da izin yok
            if exc.errno == errno.EADDRINUSE:
                print(_port_in_use_message(port), file=sys.stderr)
            else:
                print(f"{port} portuna bağlanılamadı ({exc.strerror}). Ağ İzleyici açılamadı.",
                      file=sys.stderr)
            return 1
        bound_port = server.server_address[1]
        pid_path.write_text(str(os.getpid()), encoding="utf-8")
        # İşleyiciler kapanış bitene (app.close) dek yerinde kalır: kapanış sırasında gelen
        # ikinci sinyal süreci öldürmemeli.
        previous = {sig: signal.signal(sig, app.request_shutdown_async)
                    for sig in (signal.SIGTERM, signal.SIGINT)}
        start_measuring(monitor)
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
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
