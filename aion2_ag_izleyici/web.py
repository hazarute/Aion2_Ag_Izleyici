"""Yerel HTTP sunucusu: JSON API, CSV dışa aktarma ve arayüz dosyaları.

Güvenlik: sunucu yalnızca 127.0.0.1'e bağlanır. `Host` başlığı denetlenir (DNS
yeniden bağlama saldırılarına karşı), değiştiren isteklerde `Content-Type:
application/json` zorunludur (başka sitelerin form göndermesini engeller; tarayıcı
bunu CORS ön kontrolü olmadan gönderemez) ve hiçbir yanıtta `Access-Control-*`
başlığı yoktur.
"""

import csv
import json
import logging
import re
import socket
import socketserver
import sqlite3
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional

from . import APP_ID, VERSION, autostart as _autostart
from .autostart import AutostartError
from .db import Database
from .monitor import Monitor
from .settings import PRESETS, WINDOW_OPTIONS, SettingsError

log = logging.getLogger("aion2_ag_izleyici")

DEFAULT_PORT = 8765
STATIC_DIR = Path(__file__).resolve().parent / "static"

MAX_BODY_BYTES = 64 * 1024
_REQUEST_TIMEOUT_S = 15
_MAX_MS = 2**62   # SQLite tamsayı sınırının güvenle altında

_MESSAGES = {
    400: "Geçersiz istek.",
    403: "Bu istek kabul edilmedi.",
    404: "Bulunamadı.",
    405: "Bu yöntem desteklenmiyor.",
    411: "Content-Length başlığı gerekli.",
    413: "İstek gövdesi çok büyük.",
    415: "Content-Type application/json olmalı.",
    500: "Sunucu hatası.",
}
_DATE_FORMAT = "%Y-%m-%dT%H:%M"
_DATE_MESSAGE = "Tarih biçimi YYYY-AA-GGTSS:DD olmalı."
_CSV_BOM = b"\xef\xbb\xbf"
_CSV_FLUSH_BYTES = 32 * 1024
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_EVENT_HEADER = ["yerel_baslangic", "yerel_bitis", "hedef", "adres", "olcu", "en_kotu", "esik",
                 "ayrinti"]
_MEASUREMENT_HEADER = ["yerel_saat", "hedef", "adres", "ok", "rtt_ms", "titreme_ms",
                       "kayip_yuzde", "warp", "kademe"]
_SECURITY_HEADERS = (
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),                              # başka sitelerin iframe ile gömmesi
    ("Content-Security-Policy", "frame-ancestors 'none'"),
    ("Cache-Control", "no-store"),
)
_CROSS_SITE_MESSAGE = "İstek reddedildi."
_BODY_MESSAGE = "Geçersiz istek gövdesi."
_SETTING_VALUE_MESSAGE = "Geçersiz ayar değeri."
_TARGET_PATH_RE = re.compile(r"/api/targets/([0-9]{1,18})")
_STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
}


class _Server(ThreadingHTTPServer):
    address_family = socket.AF_INET
    daemon_threads = True
    allow_reuse_address = True

    monitor: Monitor
    db: Database
    on_shutdown: Callable[[], None]
    autostart: Any   # status/enable/disable işlevlerini taşıyan nesne (varsayılan: autostart modülü)
    ai_enabled: Callable[[], bool]   # yapay zekâ değerlendirmesi açık mı (en az bir servis var mı)

    def server_bind(self) -> None:
        # HTTPServer.server_bind getfqdn çağırır (ters DNS araması); gereksiz ve ağa dokunur.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, request, client_address) -> None:
        log.debug("İstek işlenirken bağlantı hatası", exc_info=True)


class _HttpError(Exception):
    """İstemci hatası; istek işleyicisi bunu JSON hata yanıtına çevirir."""

    def __init__(self, status: int, message: Optional[str] = None):
        super().__init__(message)
        self.status = status
        self.message = message or _MESSAGES.get(status, "İstek işlenemedi.")


def _parse_ms(text: str, name: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise _HttpError(400, f"{name} tam sayı olmalı.") from None
    if abs(value) > _MAX_MS:
        raise _HttpError(400, f"{name} tam sayı olmalı.")
    return value


def _parse_local_minute(text: str) -> datetime:
    """`YYYY-AA-GGTSS:DD` yerel saat olarak okunur (saat dilimi bilgili datetime döner)."""
    try:
        moment = datetime.strptime(text, _DATE_FORMAT)
        if not 1970 <= moment.year <= 2100:
            raise ValueError(text)
        return moment.astimezone()
    except (ValueError, OverflowError, OSError):
        raise _HttpError(400, _DATE_MESSAGE) from None


def _date_range(query: dict) -> tuple[int, int, datetime, datetime]:
    """(from_ms, to_ms, from_dt, to_dt); parametre yoksa son 24 saat.

    `to` dakikanın sonunu da kapsar (seçici dakika duyarlığındadır).
    """
    now = datetime.now().astimezone()
    if query.get("to"):
        to_dt = _parse_local_minute(query["to"][0])
        to_ms = int(to_dt.timestamp() * 1000) + 59_999
    elif "to" in query:
        raise _HttpError(400, _DATE_MESSAGE)
    else:
        to_dt, to_ms = now, int(now.timestamp() * 1000)
    if query.get("from"):
        from_dt = _parse_local_minute(query["from"][0])
    elif "from" in query:
        raise _HttpError(400, _DATE_MESSAGE)
    else:
        from_dt = to_dt - timedelta(hours=24)
    return int(from_dt.timestamp() * 1000), to_ms, from_dt, to_dt


_REPORT_STATES = {"done": "tamam", "pending": "bekliyor", "failed": "basarisiz",
                  "disabled": "kapali"}


def _hour_range_text(hour_start_ms: int) -> str:
    """Rapor saatinin yerel aralığı: "14:00–15:00"."""
    start = datetime.fromtimestamp(hour_start_ms / 1000).astimezone()
    return f"{start:%H:%M}–{start + timedelta(hours=1):%H:%M}"


def _address(host: Optional[str], port) -> str:
    """host:port metni; hedefsiz (örn. WARP) ya da silinmiş hedefli olayda boş."""
    if host is None:
        return ""
    return host if port is None else f"{host}:{port}"


def _csv_cell(value):
    """Metin hücresi `= + - @` ile başlıyorsa tablo programı formül sayar; önüne ' konur."""
    if value is None:
        return ""
    if isinstance(value, str) and value.startswith(_FORMULA_PREFIXES):
        return "'" + value
    return value


class _CsvOutput:
    """csv.writer için dosya benzeri çıktı; UTF-8 kodlayıp parça parça yazar."""

    def __init__(self, wfile):
        self._wfile = wfile
        self._parts: list[str] = []
        self._size = 0

    def write_bytes(self, data: bytes) -> None:
        self._wfile.write(data)

    def write(self, text: str) -> int:
        self._parts.append(text)
        self._size += len(text)
        if self._size >= _CSV_FLUSH_BYTES:
            self.flush()
        return len(text)

    def flush(self) -> None:
        if self._parts:
            self._wfile.write("".join(self._parts).encode("utf-8"))
            self._parts.clear()
            self._size = 0


def _json_object(body: bytes) -> dict:
    try:
        obj = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise _HttpError(400, _BODY_MESSAGE) from None
    if not isinstance(obj, dict):
        raise _HttpError(400, _BODY_MESSAGE)
    return obj


class _Handler(BaseHTTPRequestHandler):
    server: _Server
    server_version = "AgIzleyici"
    sys_version = ""
    protocol_version = "HTTP/1.0"   # her yanıttan sonra bağlantı kapanır
    timeout = _REQUEST_TIMEOUT_S

    # --- altyapı ------------------------------------------------------------

    def log_message(self, format, *args) -> None:
        """İstek günlükleri sessizdir."""

    def parse_request(self) -> bool:
        """Her yöntem ve yol için, işleyiciler çalışmadan önce Host denetimi."""
        if not super().parse_request():
            return False
        port = self.server.server_address[1]
        hosts = self.headers.get_all("Host") or []
        if len(hosts) != 1 or hosts[0] not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            self.close_connection = True
            self.send_error(403)
            return False
        return True

    def send_error(self, code, message=None, explain=None) -> None:
        text = _MESSAGES.get(code) or HTTPStatus(code).phrase
        self._send_json(code, {"error": text})

    def _begin_response(self, status: int, content_type: str, length: Optional[int] = None,
                        extra: tuple = ()) -> None:
        """Her yanıtın (JSON, hata, statik, CSV) başlıkları yalnızca buradan çıkar."""
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        if length is not None:
            self.send_header("Content-Length", str(length))
        for name, value in extra:
            self.send_header(name, value)
        for name, value in _SECURITY_HEADERS:
            self.send_header(name, value)
        self.end_headers()

    def _send_bytes(self, status: int, content_type: str, body: bytes) -> None:
        try:
            self._begin_response(status, content_type, len(body))
            if self.command != "HEAD":
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True

    def _send_json(self, status: int, obj) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, "application/json; charset=utf-8", body)

    # --- yöntemler ----------------------------------------------------------

    def do_GET(self) -> None:
        self._handle()

    def do_POST(self) -> None:
        self._handle()

    def do_DELETE(self) -> None:
        self._handle()

    def do_HEAD(self) -> None:
        self.send_error(405)

    do_PUT = do_PATCH = do_OPTIONS = do_HEAD

    def _handle(self) -> None:
        try:
            path, _, query = self.path.partition("?")
            if path.startswith("/api/") and self.headers.get("Sec-Fetch-Site", "same-origin") \
                    not in ("same-origin", "none"):
                raise _HttpError(403, _CROSS_SITE_MESSAGE)   # başka sitenin sayfasından gelen istek
            body = b""
            if self.command in ("POST", "DELETE"):
                self._require_json_content_type()
                body = self._read_body()
            self._route(self.command, path, urllib.parse.parse_qs(query, keep_blank_values=True), body)
        except _HttpError as exc:
            self._send_json(exc.status, {"error": exc.message})
        except Exception:
            log.exception("İstek işlenirken beklenmeyen hata: %s %s", self.command, self.path)
            self._send_json(500, {"error": _MESSAGES[500]})

    def _require_json_content_type(self) -> None:
        value = self.headers.get("Content-Type", "")
        if value.split(";", 1)[0].strip().lower() != "application/json":
            raise _HttpError(415)

    def _read_body(self) -> bytes:
        """Gövdeyi okur; boyut, okumadan ÖNCE Content-Length ile denetlenir."""
        if self.headers.get("Transfer-Encoding") is not None:
            raise _HttpError(411)
        raw = self.headers.get("Content-Length")
        if raw is None:
            if self.command == "POST":
                raise _HttpError(411)
            return b""
        raw = raw.strip()
        if not raw.isascii() or not raw.isdigit():
            raise _HttpError(400)
        if len(raw) > 12 or int(raw) > MAX_BODY_BYTES:
            raise _HttpError(413)
        length = int(raw)
        data = self.rfile.read(length)
        if len(data) != length:
            raise _HttpError(400)
        return data

    # --- yönlendirme --------------------------------------------------------

    def _route(self, method: str, path: str, query: dict, body: bytes) -> None:
        if method == "GET":
            if path == "/" or path.startswith("/static/"):
                return self._serve_static("index.html" if path == "/" else path[len("/static/"):])
            if path == "/api/health":
                return self._send_json(200, {"app": APP_ID, "version": VERSION})
            if path == "/api/state":
                return self._send_json(200, self._state())
            if path == "/api/autostart":
                return self._send_json(200, self._autostart(self.server.autostart.status))
            if path == "/api/report/latest":
                return self._send_json(200, self._report_latest())
            if path == "/api/series":
                return self._send_json(200, self._series(query))
            if path == "/api/events":
                from_ms, to_ms, _from_dt, _to_dt = _date_range(query)
                return self._send_json(200, self.server.db.events_between(from_ms, to_ms))
            if path == "/api/export/events.csv":
                return self._export_events(query)
            if path == "/api/export/measurements.csv":
                return self._export_measurements(query)
        elif method == "POST":
            if path == "/api/control":
                return self._send_json(200, self._control(_json_object(body)))
            if path == "/api/settings":
                return self._send_json(200, self._update_settings(_json_object(body)))
            if path == "/api/targets":
                return self._send_json(200, self._add_target(_json_object(body)))
            if path == "/api/autostart":
                return self._send_json(200, self._set_autostart(_json_object(body)))
            if path == "/api/shutdown":
                self._send_json(200, {"ok": True})
                threading.Thread(target=self._run_shutdown_callback, daemon=True,
                                 name="ag-izleyici-kapanis").start()
                return None
        elif method == "DELETE":
            match = _TARGET_PATH_RE.fullmatch(path)
            if match:
                deleted = self.server.monitor.remove_manual_target(int(match.group(1)))
                return self._send_json(200, {"deleted": deleted})
        raise _HttpError(404)

    # --- uç noktalar --------------------------------------------------------

    def _state(self) -> dict:
        monitor = self.server.monitor
        return {
            "running": monitor.is_running(),
            "warp": monitor.warp_status(),   # önbellekteki değer; istek iş parçacığında komut çalışmaz
            "settings": monitor.settings(),
            "presets": PRESETS,
            "window_options": list(WINDOW_OPTIONS),
            "db_path": str(self.server.db.path),
            "targets": self.server.db.list_targets(),
        }

    def _report_latest(self) -> dict:
        """Arayüzdeki "son değerlendirme" kutusunun verisi. İçerik (payload), servis cevabının
        ayrıntıları ve anahtarlar dışarı verilmez; yalnız durum, saat, genel durum, özet, servis adı."""
        answer: dict[str, Any] = {"state": "kapali", "saat": None, "genel_durum": None,
                                  "ozet": None, "servis": None}
        if not self.server.ai_enabled():
            return answer
        report = self.server.db.latest_report()
        if report is None:
            answer["state"] = "yok"
            return answer
        state = _REPORT_STATES.get(report["status"])
        if state is None or state == "kapali":
            return answer
        answer["state"] = state
        answer["saat"] = _hour_range_text(report["hour_start_ms"])
        if state == "tamam":
            answer["genel_durum"] = report["overall"]
            answer["ozet"] = report["summary"]
            answer["servis"] = report["provider"]
        return answer

    def _series(self, query: dict) -> dict:
        now_ms = int(time.time() * 1000)
        values = query.get("since_ms")
        if values:
            since_ms = _parse_ms(values[0], "since_ms")
        else:
            window_min = self.server.monitor.settings()["window_min"]
            since_ms = now_ms - int(window_min) * 60_000
        # Tüm tabloyu belleğe çeken sorguları önler: en geniş pencerenin ötesine bakılamaz.
        since_ms = max(since_ms, now_ms - max(WINDOW_OPTIONS) * 60_000)
        series = {}
        for target_id, rows in self.server.db.series_since(since_ms).items():
            series[str(target_id)] = [
                [r.ts_ms, r.rtt_ms, r.jitter_ms, r.loss_pct, int(r.ok), r.tier] for r in rows]
        return {"now_ms": now_ms, "series": series}

    def _control(self, obj: dict) -> dict:
        action = obj.get("action")
        monitor = self.server.monitor
        if action == "start":
            monitor.start()   # durmakta olan bir tur bitene dek ~6 sn sürebilir; iş parçacığı bağımsız
        elif action == "stop":
            monitor.stop()
        else:
            raise _HttpError(400, "Geçersiz eylem.")
        return {"running": monitor.is_running()}

    def _update_settings(self, obj: dict) -> dict:
        try:
            return self.server.monitor.update_settings(obj)
        except SettingsError as exc:
            raise _HttpError(400, str(exc)) from None
        except sqlite3.Error:
            raise   # veritabanı sorunu istemcinin hatası değildir (500)
        except Exception:
            log.exception("Ayar güncellemesi beklenmedik şekilde başarısız")
            raise _HttpError(400, _SETTING_VALUE_MESSAGE) from None

    def _add_target(self, obj: dict) -> dict:
        try:
            target_id = self.server.monitor.add_manual_target(
                obj.get("kind"), obj.get("host"), obj.get("port"), obj.get("name", ""))
        except ValueError as exc:
            raise _HttpError(400, str(exc)) from None
        return {"id": target_id}

    def _autostart(self, action: Callable[[], dict]) -> dict:
        """Sistem komutu (en çok 5 sn) yalnızca bu uç noktada, istek iş parçacığında çalışır."""
        try:
            return action()
        except AutostartError as exc:
            raise _HttpError(400, str(exc)) from None

    def _set_autostart(self, obj: dict) -> dict:
        enabled = obj.get("enabled")
        if type(enabled) is not bool:   # 1, "true", null gibi değerler kabul edilmez
            raise _HttpError(400, _BODY_MESSAGE)
        autostart = self.server.autostart
        return self._autostart(autostart.enable if enabled else autostart.disable)

    def _run_shutdown_callback(self) -> None:
        try:
            self.server.on_shutdown()
        except Exception:
            log.exception("Kapatma işlevi başarısız oldu")

    # --- CSV ----------------------------------------------------------------

    def _export_events(self, query: dict) -> None:
        from_ms, to_ms, from_dt, to_dt = _date_range(query)
        events = self.server.db.events_between(from_ms, to_ms)
        rows = ([e["start_local"], e["end_local"], e["target_name"],
                 _address(e["host"], e["port"]), e["metric"],
                 e["worst_value"], e["threshold"], e["detail"]] for e in events)
        self._send_csv("olaylar", from_dt, to_dt, _EVENT_HEADER, rows)

    def _export_measurements(self, query: dict) -> None:
        from_ms, to_ms, from_dt, to_dt = _date_range(query)
        measurements = self.server.db.measurements_between(from_ms, to_ms)
        rows = ([m["local_time"], m["target_name"], _address(m["host"], m["port"]), m["ok"],
                 m["rtt_ms"], m["jitter_ms"], m["loss_pct"], m["warp"], m["tier"]]
                for m in measurements)
        self._send_csv("olcumler", from_dt, to_dt, _MEASUREMENT_HEADER, rows)

    def _send_csv(self, prefix: str, from_dt: datetime, to_dt: datetime,
                  header: list[str], rows: Iterable[list]) -> None:
        """CSV'yi satır satır akıtır (Content-Length yok; bağlantı kapanınca biter)."""
        stamp = f"{from_dt:%Y-%m-%dT%H-%M}_{to_dt:%Y-%m-%dT%H-%M}"
        self.close_connection = True
        try:
            self._begin_response(
                200, "text/csv; charset=utf-8",
                extra=(("Content-Disposition", f'attachment; filename="{prefix}_{stamp}.csv"'),))
            out = _CsvOutput(self.wfile)
            out.write_bytes(_CSV_BOM)
            writer = csv.writer(out)
            writer.writerow(header)
            for row in rows:
                writer.writerow([_csv_cell(value) for value in row])
            out.flush()
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass   # istemci indirmeyi bıraktı
        except Exception:
            log.exception("CSV dışa aktarma yarıda kesildi")   # başlıklar gitti; yalnızca kes
        finally:
            close = getattr(rows, "close", None)
            if close is not None:
                close()

    # --- statik dosyalar ----------------------------------------------------

    def _serve_static(self, rel: str) -> None:
        file = _safe_static_file(rel)
        if file is None:
            raise _HttpError(404)
        try:
            data = file.read_bytes()
        except OSError:
            raise _HttpError(404) from None
        content_type = _STATIC_TYPES.get(file.suffix.lower(), "application/octet-stream")
        self._send_bytes(200, content_type, data)


def _safe_static_file(rel: str) -> Optional[Path]:
    """`static/` altındaki gerçek dosya; klasör dışına çıkan her yol için None."""
    rel = urllib.parse.unquote(rel)
    if not rel or "\x00" in rel or "\\" in rel or rel.startswith("/"):
        return None
    if any(part in ("", ".", "..") or part.startswith(".") for part in rel.split("/")):
        return None
    try:
        root = STATIC_DIR.resolve()
        candidate = (root / rel).resolve()   # simgesel bağlar burada çözülür
        if not candidate.is_relative_to(root) or not candidate.is_file():
            return None
    except (OSError, ValueError, RuntimeError):
        return None
    return candidate


def make_server(monitor: Monitor, db: Database, port: int = DEFAULT_PORT,
                on_shutdown: Callable[[], None] = lambda: None,
                autostart: Any = _autostart,
                ai_enabled: Callable[[], bool] = lambda: False) -> ThreadingHTTPServer:
    """Yalnızca 127.0.0.1'e bağlı sunucuyu kurar (port 0: sistem boş port seçer).

    `autostart`: açılışta otomatik başlatma uygulaması; testler sahte bir nesne verir.
    `ai_enabled`: yapay zekâ servisi tanımlı mı (`Reporter.enabled`); verilmezse "kapalı" sayılır."""
    server = _Server(("127.0.0.1", port), _Handler)
    server.monitor = monitor
    server.db = db
    server.on_shutdown = on_shutdown
    server.autostart = autostart
    server.ai_enabled = ai_enabled
    return server
