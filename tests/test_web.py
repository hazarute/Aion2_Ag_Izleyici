"""Web sunucusu testleri. Sahte okuyucular kullanılır; gerçek ağ, ss veya warp-cli yoktur.

Sunucu 127.0.0.1 üzerinde port 0 ile (sistem boş port seçer) ayrı bir iş parçacığında
çalışır; istemci `http.client` ile bağlanır, böylece Host ve Content-Type başlıkları
tam denetlenir.
"""

import csv
import http.client
import inspect
import io
import json
import logging.handlers
import os
import select
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from aion2_ag_izleyici import autostart as real_autostart
from aion2_ag_izleyici import web
from aion2_ag_izleyici.autostart import AutostartError
from aion2_ag_izleyici.db import Database
from aion2_ag_izleyici.monitor import Monitor, Readers
from aion2_ag_izleyici.probes import ProbeResult, Resolver

FIXTURE = (Path(__file__).parent / "fixtures" / "ss_tinp_sample.txt").read_text(encoding="utf-8")
JSON_HEADERS = {"Content-Type": "application/json"}


def fake_readers(ss_text: str = FIXTURE) -> Readers:
    def resolve_fn(host, *_args):
        if host == "gateway.discord.gg":
            return [(2, 1, 6, "", ("162.159.135.232", 0))]
        raise OSError("çözülemedi")

    return Readers(ss=lambda: ss_text, gateway=lambda: "192.168.1.1",
                   warp=lambda: "connected",
                   tcp=lambda ip, port: ProbeResult(True, 10.0, None),
                   dns=lambda ip: ProbeResult(True, 10.0, None),
                   icmp=lambda ip: ProbeResult(True, 10.0, None),
                   resolver=Resolver(resolve_fn=resolve_fn))


class FakeAutostart:
    """Gerçek `systemctl`in yerine geçer: çağrıları kaydeder, istenirse hata fırlatır."""

    def __init__(self):
        self.calls = []
        self.state = {"enabled": False, "available": True, "message": None}
        self.error = None

    def _call(self, name):
        self.calls.append(name)
        if self.error is not None:
            raise self.error
        return dict(self.state)

    def status(self):
        return self._call("status")

    def enable(self):
        self._call("enable")
        self.state = {"enabled": True, "available": True, "message": None}
        return dict(self.state)

    def disable(self):
        self._call("disable")
        self.state = {"enabled": False, "available": True, "message": None}
        return dict(self.state)


class WebTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Database(Path(self._tmp.name) / "izleyici.db")
        self.addCleanup(self.db.close)
        self.mon = Monitor(self.db, fake_readers())
        self.mon.ensure_default_targets()
        self.shutdown_called = threading.Event()
        self.autostart = FakeAutostart()   # gerçek systemctl hiçbir testte çalışmaz
        self.server = web.make_server(self.mon, self.db, 0,
                                      on_shutdown=self.shutdown_called.set,
                                      autostart=self.autostart)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)

    def _stop_server(self):
        self.mon.stop()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.assertFalse(self.thread.is_alive())

    # --- istemci yardımcıları -----------------------------------------------

    def request(self, method, path, body=None, headers=None, host=None):
        """(durum, başlıklar, gövde baytları) döner."""
        headers = dict(headers or {})
        if host is not None:
            headers["Host"] = host
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            return resp.status, resp, resp.read()
        finally:
            conn.close()

    def get(self, path, **kw):
        status, _resp, data = self.request("GET", path, **kw)
        return status, json.loads(data)

    def post(self, path, obj, **kw):
        status, _resp, data = self.request("POST", path, json.dumps(obj).encode("utf-8"),
                                           JSON_HEADERS, **kw)
        return status, json.loads(data)

    def raw_exchange(self, lines: list[str]):
        """Başlık satırlarını elle gönderir (gövde yok); (durum, gövde) döner."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.putrequest(lines[0].split()[0], lines[0].split()[1],
                            skip_host=True, skip_accept_encoding=True)
            for line in lines[1:]:
                name, _, value = line.partition(": ")
                conn.putheader(name, value)
            conn.endheaders()
            resp = conn.getresponse()
            return resp.status, resp.read()
        finally:
            conn.close()


class WebBasicsTest(WebTestBase):
    def test_server_binds_only_loopback(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

    def test_health(self):
        status, body = self.get("/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"app": "aion2-ag-izleyici", "version": "1.0.0"})

    def test_api_headers(self):
        status, resp, _data = self.request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(resp.getheader("Content-Type"), "application/json; charset=utf-8")
        self.assertEqual(resp.getheader("X-Content-Type-Options"), "nosniff")
        self.assertEqual(resp.getheader("Cache-Control"), "no-store")

    def test_state_contains_settings_and_targets(self):
        status, body = self.get("/api/state")
        self.assertEqual(status, 200)
        self.assertIs(body["running"], False)
        self.assertEqual(body["warp"], "unknown")  # henüz tur çalışmadı; önbellek boş
        self.assertEqual(body["settings"]["interval_s"], 2)
        self.assertEqual(body["presets"]["latency_ms"], [100, 200, 500])
        self.assertEqual(body["window_options"], [5, 15, 30, 60])
        self.assertEqual(body["db_path"], str(self.db.path))
        hosts = {t["host"] for t in body["targets"]}
        self.assertTrue({"1.1.1.1", "8.8.8.8", "gateway.discord.gg"} <= hosts)

    def test_state_uses_cached_warp_without_probing(self):
        self.mon.tick()
        _status, body = self.get("/api/state")
        self.assertEqual(body["warp"], "connected")

    def test_series_since(self):
        self.mon.tick()
        status, body = self.get("/api/series?since_ms=0")
        self.assertEqual(status, 200)
        self.assertIsInstance(body["now_ms"], int)
        self.assertTrue(body["series"])
        for rows in body["series"].values():
            for row in rows:
                self.assertEqual(len(row), 6)
                self.assertIn(row[4], (0, 1))
                self.assertIsInstance(row[5], str)

    def test_series_bad_since_is_400(self):
        for value in ("abc", "1.5", "99999999999999999999999"):
            status, body = self.get(f"/api/series?since_ms={value}")
            self.assertEqual(status, 400, value)
            self.assertIn("error", body)

    def test_unknown_path_is_404_json(self):
        status, body = self.get("/api/yok")
        self.assertEqual(status, 404)
        self.assertIn("error", body)

    def test_unexpected_error_is_500_without_traceback(self):
        with mock.patch.object(self.db, "list_targets", side_effect=RuntimeError("gizli ayrıntı")), \
                self.assertLogs("aion2_ag_izleyici", level="ERROR"):
            status, resp, data = self.request("GET", "/api/state")
        self.assertEqual(status, 500)
        self.assertNotIn(b"gizli", data)
        self.assertNotIn(b"Traceback", data)
        self.assertEqual(resp.getheader("Content-Type"), "application/json; charset=utf-8")


class WebSecurityTest(WebTestBase):
    def test_rejects_foreign_host_header(self):
        for host in ("evil.example:%d", "127.0.0.1:1", "localhost:1", "127.0.0.1",
                     "localhost", "127.0.0.1.evil.example:%d", "[::1]:%d"):
            host = host % self.port if "%d" in host else host
            for method, path in (("GET", "/api/health"), ("GET", "/"),
                                 ("GET", "/static/index.html"), ("DELETE", "/api/targets/1"),
                                 ("POST", "/api/shutdown"), ("OPTIONS", "/api/health")):
                status, _resp, _data = self.request(method, path, body=None,
                                                    headers=JSON_HEADERS, host=host)
                self.assertEqual(status, 403, (host, method, path))
        self.assertFalse(self.shutdown_called.wait(0.2))

    def test_rejects_missing_host_header(self):
        status, _body = self.raw_exchange(["GET /api/health HTTP/1.1"])
        self.assertEqual(status, 403)

    def test_rejects_foreign_host_on_unknown_method(self):
        status, _body = self.raw_exchange(["FOO /api/health HTTP/1.1", "Host: evil.example"])
        self.assertEqual(status, 403)

    def test_accepts_localhost_and_loopback_host(self):
        for host in (f"127.0.0.1:{self.port}", f"localhost:{self.port}"):
            status, body = self.get("/api/health", host=host)
            self.assertEqual((status, body["app"]), (200, "aion2-ag-izleyici"))

    def test_rejects_non_json_post(self):
        for ctype in ("application/x-www-form-urlencoded", "text/plain",
                      "multipart/form-data; boundary=x", "application/jsonx", None):
            headers = {"Content-Type": ctype} if ctype else {}
            status, _resp, _data = self.request("POST", "/api/control", b'{"action": "stop"}',
                                                headers)
            self.assertEqual(status, 415, ctype)
        status, _resp, _data = self.request("DELETE", "/api/targets/1", None,
                                            {"Content-Type": "text/plain"})
        self.assertEqual(status, 415)
        self.assertFalse(self.shutdown_called.is_set())
        status, _resp, _data = self.request("POST", "/api/shutdown", b"{}",
                                            {"Content-Type": "text/plain"})
        self.assertEqual(status, 415)
        self.assertFalse(self.shutdown_called.wait(0.2))

    def test_json_content_type_with_charset_is_accepted(self):
        status, _resp, data = self.request(
            "POST", "/api/control", b'{"action": "stop"}',
            {"Content-Type": "application/json; charset=utf-8"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data), {"running": False})

    def test_body_over_64kb_is_413_before_reading(self):
        # Gövde hiç gönderilmez: sunucu yalnızca Content-Length'e bakıp reddetmeli.
        status, _body = self.raw_exchange([
            "POST /api/settings HTTP/1.1", f"Host: 127.0.0.1:{self.port}",
            "Content-Type: application/json", f"Content-Length: {64 * 1024 + 1}"])
        self.assertEqual(status, 413)

    def test_body_of_exactly_64kb_is_not_rejected_for_size(self):
        padding = " " * (64 * 1024 - 2)
        status, _resp, _data = self.request("POST", "/api/settings", ("{}" + padding).encode(),
                                            JSON_HEADERS)
        self.assertEqual(status, 200)

    def test_post_without_content_length_is_411(self):
        status, _body = self.raw_exchange([
            "POST /api/control HTTP/1.1", f"Host: 127.0.0.1:{self.port}",
            "Content-Type: application/json"])
        self.assertEqual(status, 411)

    def test_post_with_invalid_content_length_is_400(self):
        for value in ("abc", "-5", "1e3", ""):
            status, _body = self.raw_exchange([
                "POST /api/control HTTP/1.1", f"Host: 127.0.0.1:{self.port}",
                "Content-Type: application/json", f"Content-Length: {value}"])
            self.assertEqual(status, 400, repr(value))

    def test_no_cors_headers_and_options_not_allowed(self):
        for method in ("GET", "OPTIONS"):
            _status, resp, _data = self.request(method, "/api/health",
                                                headers={"Origin": "https://evil.example"})
            names = [name.lower() for name, _value in resp.getheaders()]
            self.assertFalse([n for n in names if n.startswith("access-control")], method)
        status, _resp, _data = self.request("OPTIONS", "/api/control")
        self.assertEqual(status, 405)


SECURITY_HEADERS = {"X-Frame-Options": "DENY",
                    "Content-Security-Policy": "frame-ancestors 'none'",
                    "X-Content-Type-Options": "nosniff"}


class WebFramingTest(WebTestBase):
    def test_every_response_forbids_framing(self):
        foreign = f"evil.example:{self.port}"
        cases = [
            ("GET", "/", None, {}),
            ("GET", "/static/index.html", None, {}),
            ("GET", "/static/yok.html", None, {}),                      # 404 statik
            ("GET", "/api/health", None, {}),
            ("GET", "/api/yok", None, {}),                              # 404
            ("GET", "/api/health", None, {"Host": foreign}),            # 403 Host
            ("GET", "/api/health", None, {"Sec-Fetch-Site": "cross-site"}),   # 403
            ("POST", "/api/control", b"{}", {"Content-Type": "text/plain"}),  # 415
            ("OPTIONS", "/api/health", None, {}),                       # 405
            ("GET", "/api/series?since_ms=abc", None, {}),              # 400
            ("GET", "/api/export/events.csv", None, {}),
            ("GET", "/api/export/measurements.csv", None, {}),
        ]
        for method, path, body, headers in cases:
            _status, resp, _data = self.request(method, path, body, headers)
            for name, value in SECURITY_HEADERS.items():
                self.assertEqual(resp.getheader(name), value, (method, path, headers, name))
            if path.startswith("/api/"):
                self.assertEqual(resp.getheader("Cache-Control"), "no-store", (method, path))
            self.assertFalse([n for n, _v in resp.getheaders() if n.lower().startswith("access-control")])

    def test_413_and_500_responses_forbid_framing(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(conn.close)
        conn.putrequest("POST", "/api/settings")   # gövde gönderilmez: yalnızca Content-Length
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Content-Length", str(64 * 1024 + 1))
        conn.endheaders()
        resp = conn.getresponse()
        resp.read()
        status = resp.status
        self.assertEqual(status, 413)
        for name, value in SECURITY_HEADERS.items():
            self.assertEqual(resp.getheader(name), value, name)
        with mock.patch.object(self.db, "list_targets", side_effect=RuntimeError("x")), \
                self.assertLogs("aion2_ag_izleyici", level="ERROR"):
            status, resp, _data = self.request("GET", "/api/state")
        self.assertEqual(status, 500)
        for name, value in SECURITY_HEADERS.items():
            self.assertEqual(resp.getheader(name), value, name)


class WebSeriesClampTest(WebTestBase):
    def _insert(self, ts_ms):
        from aion2_ag_izleyici.db import MeasurementRow
        target_id = self.db.list_targets()[0]["id"]
        self.db.insert_measurements([MeasurementRow(ts_ms, target_id, True, 12.0, None, None,
                                                    "connected", "ok")])

    def test_since_ms_is_clamped_to_largest_window(self):
        now = int(time.time() * 1000)
        self._insert(now - 2 * 3_600_000)      # 2 saat önce: pencerenin dışında
        self._insert(now - 5 * 60_000)         # 5 dk önce
        real = self.db.series_since
        calls = []

        def spy(since_ms):
            calls.append(since_ms)
            return real(since_ms)

        for requested in ("0", "-5", str(-(2**62))):
            with mock.patch.object(self.db, "series_since", side_effect=spy):
                status, body = self.get(f"/api/series?since_ms={requested}")
            self.assertEqual(status, 200)
            stamps = [row[0] for rows in body["series"].values() for row in rows]
            self.assertEqual(stamps, [now - 5 * 60_000], requested)
            floor = body["now_ms"] - max(web.WINDOW_OPTIONS) * 60_000
            self.assertEqual(calls[-1], floor)

    def test_since_ms_inside_window_is_kept(self):
        now = int(time.time() * 1000)
        self._insert(now - 10 * 60_000)
        self._insert(now - 2 * 60_000)
        since = now - 5 * 60_000
        status, body = self.get(f"/api/series?since_ms={since}")
        self.assertEqual(status, 200)
        stamps = [row[0] for rows in body["series"].values() for row in rows]
        self.assertEqual(stamps, [now - 2 * 60_000])


class WebFetchSiteTest(WebTestBase):
    DENIED = {"error": "İstek reddedildi."}

    def _headers(self, value, base=None):
        headers = dict(base or {})
        if value is not None:
            headers["Sec-Fetch-Site"] = value
        return headers

    def test_cross_site_requests_to_api_are_rejected(self):
        for value in ("cross-site", "same-site", "", "None", "same-origin ", "x"):
            for method, path, body, base in (
                    ("GET", "/api/health", None, {}),
                    ("GET", "/api/state", None, {}),
                    ("GET", "/api/series?since_ms=0", None, {}),
                    ("GET", "/api/events", None, {}),
                    ("GET", "/api/export/events.csv", None, {}),
                    ("GET", "/api/export/measurements.csv", None, {}),
                    ("POST", "/api/control", b'{"action": "start"}', JSON_HEADERS),
                    ("POST", "/api/shutdown", b"{}", JSON_HEADERS),
                    ("DELETE", "/api/targets/1", None, JSON_HEADERS)):
                status, _resp, data = self.request(method, path, body, self._headers(value, base))
                self.assertEqual(status, 403, (value, method, path))
                self.assertEqual(json.loads(data), self.DENIED, (value, method, path))
        self.assertFalse(self.mon.is_running())
        self.assertFalse(self.shutdown_called.wait(0.2))

    def test_same_origin_none_and_missing_header_are_accepted(self):
        for value in ("same-origin", "none", None):
            for path in ("/api/health", "/api/export/events.csv"):
                status, _resp, _data = self.request("GET", path, None, self._headers(value))
                self.assertEqual(status, 200, (value, path))
            status, _resp, data = self.request("POST", "/api/control", b'{"action": "stop"}',
                                               self._headers(value, JSON_HEADERS))
            self.assertEqual((status, json.loads(data)), (200, {"running": False}), value)

    def test_page_itself_is_not_subject_to_the_check(self):
        for path in ("/", "/static/index.html"):
            status, _resp, _data = self.request("GET", path, None, {"Sec-Fetch-Site": "cross-site"})
            self.assertEqual(status, 200, path)


class WebStaticTest(WebTestBase):
    def test_index_is_served(self):
        status, resp, data = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertEqual(resp.getheader("Content-Type"), "text/html; charset=utf-8")
        self.assertEqual(resp.getheader("X-Content-Type-Options"), "nosniff")
        self.assertIn(b"<html", data.lower())
        status, _resp, data2 = self.request("GET", "/static/index.html")
        self.assertEqual((status, data2), (200, data))

    def test_static_path_traversal(self):
        for path in ("/static/../web.py", "/static/%2e%2e/web.py", "/static/%2E%2E%2Fweb.py",
                     "/static/..%2fweb.py", "/static//etc/passwd", "/static/%2fetc/passwd",
                     "/static/a/../../web.py", "/static/index.html%00.png",
                     "/static/..\\web.py", "/static/", "/static", "/static/yok.html",
                     "/../web.py", "/%2e%2e/web.py"):
            status, _resp, data = self.request("GET", path)
            self.assertEqual(status, 404, path)
            self.assertNotIn(b"make_server", data, path)

    def test_static_symlink_escape_is_404(self):
        root = Path(self._tmp.name) / "static"
        root.mkdir()
        (root / "ok.txt").write_text("merhaba", encoding="utf-8")
        outside = Path(self._tmp.name) / "gizli.txt"
        outside.write_text("gizli", encoding="utf-8")
        (root / "link.txt").symlink_to(outside)
        (root / "dirlink").symlink_to(Path(self._tmp.name), target_is_directory=True)
        with mock.patch.object(web, "STATIC_DIR", root):
            status, _resp, data = self.request("GET", "/static/ok.txt")
            self.assertEqual((status, data), (200, "merhaba".encode()))
            for path in ("/static/link.txt", "/static/dirlink/gizli.txt"):
                status, _resp, data = self.request("GET", path)
                self.assertEqual(status, 404, path)
                self.assertNotIn(b"gizli", data)


class WebMutationTest(WebTestBase):
    def test_control_start_stop(self):
        self.assertEqual(self.post("/api/control", {"action": "start"}), (200, {"running": True}))
        self.assertTrue(self.mon.is_running())
        self.assertEqual(self.get("/api/state")[1]["running"], True)
        self.assertEqual(self.post("/api/control", {"action": "stop"}), (200, {"running": False}))
        self.assertFalse(self.mon.is_running())

    def test_control_rejects_unknown_action(self):
        for body in ({"action": "restart"}, {"action": 5}, {}, {"action": ["start"]}):
            status, resp = self.post("/api/control", body)
            self.assertEqual(status, 400, body)
            self.assertIn("error", resp)
        self.assertFalse(self.mon.is_running())

    def test_settings_update_returns_current_settings(self):
        status, body = self.post("/api/settings", {"interval_s": 5})
        self.assertEqual(status, 200)
        self.assertEqual(body["interval_s"], 5)
        self.assertEqual(self.get("/api/state")[1]["settings"]["interval_s"], 5)
        self.assertEqual(self.mon.settings()["interval_s"], 5)

    def test_settings_invalid_returns_400_turkish(self):
        status, body = self.post("/api/settings", {"interval_s": 0})
        self.assertEqual(status, 400)
        self.assertTrue(body["error"].startswith("Ölçüm aralığı"), body)
        self.assertEqual(self.mon.settings()["interval_s"], 2)

    def test_settings_unexpected_shapes_are_400_not_500(self):
        huge = 10**400   # float'a çevrilemez: OverflowError
        cases = [
            {"thresholds": {"latency_ms": {"yellow": huge}}},
            {"thresholds": {"latency_ms": {"yellow": 1, "red": huge}}},
            {"thresholds": {"latency_ms": [1, 2]}},
            {"thresholds": [1]},
            {"retention_days": 5},
            {"interval_s": [1]},
            {"auto_start": {"a": 1}},
            {"nonexistent": 1},
        ]
        with self.assertLogs("aion2_ag_izleyici", level="ERROR"):   # OverflowError kaydı
            for case in cases:
                status, body = self.post("/api/settings", case)
                self.assertEqual(status, 400, case)
                self.assertIn("error", body)
        with mock.patch("aion2_ag_izleyici.monitor.apply_update",
                        side_effect=OverflowError("çok büyük")), \
                self.assertLogs("aion2_ag_izleyici", level="ERROR"):
            status, body = self.post("/api/settings", {"interval_s": 3})
        self.assertEqual((status, body), (400, {"error": "Geçersiz ayar değeri."}))

    def test_malformed_json_body_is_400(self):
        for raw in (b"{not json", b"", b"\xff\xfe", b"[1, 2]", b"5", b"null", b'"x"'):
            for path in ("/api/settings", "/api/control", "/api/targets"):
                status, _resp, data = self.request("POST", path, raw, JSON_HEADERS)
                self.assertEqual(status, 400, (path, raw))
                self.assertEqual(json.loads(data), {"error": "Geçersiz istek gövdesi."})

    def test_add_and_delete_target(self):
        status, body = self.post("/api/targets", {"kind": "tcp", "host": "127.0.0.1",
                                                  "port": 9, "name": "Deneme"})
        self.assertEqual(status, 200)
        target_id = body["id"]
        self.assertIsInstance(target_id, int)
        targets = self.get("/api/state")[1]["targets"]
        self.assertIn((target_id, "manual", "Deneme"),
                      [(t["id"], t["source"], t["name"]) for t in targets])
        status, _resp, data = self.request("DELETE", f"/api/targets/{target_id}", None,
                                           JSON_HEADERS)
        self.assertEqual((status, json.loads(data)), (200, {"deleted": True}))
        self.assertNotIn(target_id, [t["id"] for t in self.get("/api/state")[1]["targets"]])

    def test_delete_goes_through_monitor_and_evicts_cache(self):
        self.mon.tick()   # oyun hedefleri önce oluşsun; silinen kimlik başka hedefle karışmasın
        _status, body = self.post("/api/targets", {"kind": "tcp", "host": "192.0.2.10",
                                                   "port": 80, "name": ""})
        old_id = body["id"]
        self.mon.tick()
        self.assertIn(str(old_id), self.get("/api/series?since_ms=0")[1]["series"])
        self.request("DELETE", f"/api/targets/{old_id}", None, JSON_HEADERS)
        self.mon.tick()
        self.assertNotIn(str(old_id), self.get("/api/series?since_ms=0")[1]["series"])
        # Önbellekte eski kimlik kalsaydı yeniden ekleme veritabanına yazmadan eski kimliği döner.
        _status, body = self.post("/api/targets", {"kind": "tcp", "host": "192.0.2.10",
                                                   "port": 80, "name": ""})
        self.assertIn(body["id"], [t["id"] for t in self.db.list_targets()])
        self.mon.tick()
        self.assertIn(str(body["id"]), self.get("/api/series?since_ms=0")[1]["series"])

    def test_delete_refuses_default_and_unknown_targets(self):
        default_id = self.db.list_targets()[0]["id"]
        for target_id in (default_id, 99999):
            status, _resp, data = self.request("DELETE", f"/api/targets/{target_id}", None,
                                               JSON_HEADERS)
            self.assertEqual((status, json.loads(data)), (200, {"deleted": False}))
        for bad in ("abc", "1.5", "-1", "", "1/2", "%D9%A3"):   # son değer: Arapça-Hint rakamı
            status, _resp, _data = self.request("DELETE", f"/api/targets/{bad}", None,
                                                JSON_HEADERS)
            self.assertEqual(status, 404, bad)

    def test_add_game_peer_rejected(self):
        self.mon.tick()
        status, body = self.post("/api/targets", {"kind": "tcp", "host": "193.202.112.94",
                                                  "port": 13328, "name": "oyun"})
        self.assertEqual(status, 400)
        self.assertIn("pasif", body["error"])

    def test_add_target_invalid_returns_400(self):
        for body in ({"kind": "udp", "host": "example.com", "port": 53},
                     {"kind": "tcp", "host": "example.com", "port": 70000},
                     {"kind": "tcp", "host": "example.com"},
                     {"kind": "tcp", "host": ["x"], "port": 1},
                     {"kind": ["tcp"], "host": "example.com", "port": 1},
                     {"kind": "tcp", "host": "example.com", "port": 80, "name": 5},
                     {}):
            status, resp = self.post("/api/targets", body)
            self.assertEqual(status, 400, body)
            self.assertIn("error", resp)

    def test_shutdown_calls_callback(self):
        status, body = self.post("/api/shutdown", {})
        self.assertEqual((status, body), (200, {"ok": True}))
        self.assertTrue(self.shutdown_called.wait(1))

    def test_shutdown_callback_failure_is_logged_not_fatal(self):
        called = threading.Event()

        def boom():
            called.set()
            raise RuntimeError("kapanış hatası")
        self.server.on_shutdown = boom
        with self.assertLogs("aion2_ag_izleyici", level="ERROR"):
            status, body = self.post("/api/shutdown", {})
            self.assertEqual((status, body), (200, {"ok": True}))
            # 200 cevabı iş parçacığı başlamadan gider: önce geri çağrının çalışmasını bekle,
            # sonra günlük kaydını yazan iş parçacığının bitmesini.
            self.assertTrue(called.wait(5))
            for _ in range(250):
                if not any(t.name == "ag-izleyici-kapanis" for t in threading.enumerate()):
                    break
                threading.Event().wait(0.02)
        self.assertEqual(self.get("/api/health")[0], 200)


def _local_text(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M")


def _ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


def _parse_csv(data: bytes) -> list[list[str]]:
    text = data.decode("utf-8")
    assert text.startswith("\ufeff"), "UTF-8 BOM yok"
    return list(csv.reader(io.StringIO(text[1:], newline="")))


class WebAutostartTest(WebTestBase):
    BODY_ERROR = {"error": "Geçersiz istek gövdesi."}

    def test_get_returns_status_dict(self):
        status, body = self.get("/api/autostart")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"enabled": False, "available": True, "message": None})
        self.assertEqual(self.autostart.calls, ["status"])

    def test_post_true_enables_and_false_disables(self):
        status, body = self.post("/api/autostart", {"enabled": True})
        self.assertEqual((status, body["enabled"]), (200, True))
        status, body = self.post("/api/autostart", {"enabled": False})
        self.assertEqual((status, body["enabled"]), (200, False))
        self.assertEqual(self.autostart.calls, ["enable", "disable"])

    def test_post_with_non_boolean_enabled_is_400(self):
        bodies = (b'{"enabled": 1}', b'{"enabled": 0}', b'{"enabled": "true"}',
                  b'{"enabled": "false"}', b'{"enabled": null}', b'{"enabled": [true]}',
                  b'{"enabled": {}}', b'{"enabled": 1.0}', b'{}', b'{"baska": true}',
                  b'[true]', b'true', b'"x"', b'', b'not json', b'\xff\xfe')
        for raw in bodies:
            status, _resp, data = self.request("POST", "/api/autostart", raw, JSON_HEADERS)
            self.assertEqual(status, 400, raw)
            self.assertEqual(json.loads(data), self.BODY_ERROR, raw)
        self.assertEqual(self.autostart.calls, [])

    def test_autostart_error_is_400_with_its_turkish_text_verbatim(self):
        self.autostart.error = AutostartError("Bu bilgisayarda yapılamadı <b>.")
        for status, body in (self.get("/api/autostart"),
                             self.post("/api/autostart", {"enabled": True}),
                             self.post("/api/autostart", {"enabled": False})):
            self.assertEqual(status, 400)
            self.assertEqual(body, {"error": "Bu bilgisayarda yapılamadı <b>."})

    def test_unexpected_exception_is_500_without_leaking_text(self):
        self.autostart.error = RuntimeError("gizli ayrıntı /home/biri")
        with self.assertLogs("aion2_ag_izleyici", level="ERROR"):
            status, resp, data = self.request("POST", "/api/autostart",
                                              b'{"enabled": true}', JSON_HEADERS)
        self.assertEqual(status, 500)
        self.assertNotIn(b"gizli", data)
        self.assertEqual(json.loads(data), {"error": "Sunucu hatası."})

    def test_same_guards_as_other_endpoints(self):
        for host in ("evil.example", f"127.0.0.1:{self.port + 1}", "localhost"):
            for method in ("GET", "POST"):
                status, _resp, _data = self.request(method, "/api/autostart",
                                                    b'{"enabled": true}', JSON_HEADERS, host=host)
                self.assertEqual(status, 403, (host, method))
        for ctype in ("text/plain", "application/x-www-form-urlencoded", "application/jsonx", None):
            headers = {"Content-Type": ctype} if ctype else {}
            status, _resp, _data = self.request("POST", "/api/autostart", b'{"enabled": true}',
                                                headers)
            self.assertEqual(status, 415, ctype)
        for value in ("cross-site", "same-site", "", "x"):
            for method, body, headers in (("GET", None, {}),
                                          ("POST", b'{"enabled": true}', dict(JSON_HEADERS))):
                headers["Sec-Fetch-Site"] = value
                status, _resp, data = self.request(method, "/api/autostart", body, headers)
                self.assertEqual(status, 403, (value, method))
                self.assertEqual(json.loads(data), {"error": "İstek reddedildi."})
        self.assertEqual(self.autostart.calls, [])

    def test_same_origin_none_and_missing_fetch_site_are_accepted(self):
        for value in ("same-origin", "none", None):
            headers = {"Sec-Fetch-Site": value} if value else {}
            status, _resp, _data = self.request("GET", "/api/autostart", None, headers)
            self.assertEqual(status, 200, value)

    def test_size_and_length_limits_apply(self):
        status, _body = self.raw_exchange([
            "POST /api/autostart HTTP/1.1", f"Host: 127.0.0.1:{self.port}",
            "Content-Type: application/json", f"Content-Length: {web.MAX_BODY_BYTES + 1}"])
        self.assertEqual(status, 413)
        status, _body = self.raw_exchange([
            "POST /api/autostart HTTP/1.1", f"Host: 127.0.0.1:{self.port}",
            "Content-Type: application/json"])
        self.assertEqual(status, 411)
        self.assertEqual(self.autostart.calls, [])

    def test_security_headers_on_success_and_error_responses(self):
        self.autostart.error = AutostartError("Hata.")
        cases = (self.request("GET", "/api/autostart"),                      # 400
                 self.request("POST", "/api/autostart", b'{"enabled": 5}', JSON_HEADERS),
                 self.request("GET", "/api/autostart", None, {"Sec-Fetch-Site": "cross-site"}))
        self.autostart.error = None
        cases += (self.request("GET", "/api/autostart"),)                    # 200
        self.assertEqual([c[0] for c in cases], [400, 400, 403, 200])
        for _status, resp, _data in cases:
            self.assertEqual(resp.getheader("X-Content-Type-Options"), "nosniff")
            self.assertEqual(resp.getheader("X-Frame-Options"), "DENY")
            self.assertEqual(resp.getheader("Content-Security-Policy"), "frame-ancestors 'none'")
            self.assertEqual(resp.getheader("Cache-Control"), "no-store")
            self.assertEqual(resp.getheader("Content-Type"), "application/json; charset=utf-8")
            self.assertIsNone(resp.getheader("Access-Control-Allow-Origin"))

    def test_other_methods_are_not_routed(self):
        for method in ("DELETE", "PUT", "OPTIONS"):
            status, _resp, _data = self.request(method, "/api/autostart", b"{}", JSON_HEADERS)
            self.assertIn(status, (404, 405), method)
        self.assertEqual(self.autostart.calls, [])

    def test_state_and_other_reads_never_touch_autostart(self):
        self.autostart.error = AssertionError("autostart çağrılmamalıydı")
        for path in ("/api/state", "/api/series", "/api/health", "/api/events",
                     "/api/export/events.csv", "/api/export/measurements.csv", "/",
                     "/static/app.js"):
            status, _resp, _data = self.request("GET", path)
            self.assertEqual(status, 200, path)
        self.post("/api/settings", {"interval_s": 3})
        self.post("/api/control", {"action": "stop"})
        self.assertEqual(self.autostart.calls, [])
        status, body = self.get("/api/state")
        self.assertNotIn("autostart", body)

    def test_make_server_defaults_to_the_real_module(self):
        server = web.make_server(self.mon, self.db, 0)
        self.addCleanup(server.server_close)
        self.assertIs(server.autostart, real_autostart)


class WebReportLatestTest(WebTestBase):
    """GET /api/report/latest: kutu için beş durum; yapay zekâ açık mı bilgisi dışarıdan gelir."""

    HOUR_MS = 1_795_172_400_000   # 2026-11-20 11:00 UTC = 14:00 (TZ=XXX-3)

    def setUp(self):
        patcher = mock.patch.dict(os.environ, {"TZ": "XXX-3"})
        patcher.start()
        time.tzset()
        self.addCleanup(time.tzset)
        self.addCleanup(patcher.stop)
        super().setUp()
        self.enabled = True
        self.server.ai_enabled = lambda: self.enabled

    def latest(self):
        status, body = self.get("/api/report/latest")
        self.assertEqual(status, 200)
        self.assertEqual(set(body), {"state", "saat", "genel_durum", "ozet", "servis"})
        return body

    def done(self, hour_ms, overall="iyi", summary="Her şey yolunda.", provider="groq"):
        report_id = self.db.create_report(hour_ms, "pending", {"anlar": []})
        self.db.complete_report(report_id, provider, "m", {"genel_durum": overall,
                                "ozet": summary, "anlar": [], "gelistirme_notlari": []},
                                overall, summary)

    def test_report_latest_states(self):
        empty = {"saat": None, "genel_durum": None, "ozet": None, "servis": None}
        # yok: servis var, rapor yok
        self.assertEqual(self.latest(), {"state": "yok", **empty})
        # quiet satırı raporun yerini tutmaz
        self.db.create_report(self.HOUR_MS - 3_600_000, "quiet", None)
        self.assertEqual(self.latest()["state"], "yok")
        # bekliyor
        self.db.create_report(self.HOUR_MS, "pending", {"anlar": []})
        self.assertEqual(self.latest(), {"state": "bekliyor", "saat": "14:00–15:00",
                                         "genel_durum": None, "ozet": None, "servis": None})
        # tamam
        self.done(self.HOUR_MS + 3_600_000, overall="dikkat", summary="Kısa kopma.")
        self.assertEqual(self.latest(), {"state": "tamam", "saat": "15:00–16:00",
                                         "genel_durum": "dikkat", "ozet": "Kısa kopma.",
                                         "servis": "groq"})
        # basarisiz
        failed = self.db.create_report(self.HOUR_MS + 7_200_000, "pending", {"anlar": []})
        self.db.fail_report(failed, "değerlendirilemedi")
        self.assertEqual(self.latest(), {"state": "basarisiz", "saat": "16:00–17:00",
                                         "genel_durum": None, "ozet": None, "servis": None})
        # kapali: hiç servis yok, eski raporlar olsa da
        self.enabled = False
        self.assertEqual(self.latest(), {"state": "kapali", **empty})

    def test_default_without_ai_enabled_is_closed(self):
        server = web.make_server(self.mon, self.db, 0)
        self.addCleanup(server.server_close)
        self.assertIs(server.ai_enabled(), False)
        called = []
        other = web.make_server(self.mon, self.db, 0, ai_enabled=lambda: called.append(1) or True)
        self.addCleanup(other.server_close)
        self.assertTrue(other.ai_enabled())

    def test_report_latest_does_not_expose_the_payload_or_keys(self):
        self.done(self.HOUR_MS)
        _status, _resp, data = self.request("GET", "/api/report/latest")
        for forbidden in (b"payload", b"api_key", b"response", b"anlar"):
            self.assertNotIn(forbidden, data)

    def test_report_latest_is_get_only(self):
        status, _body = self.post("/api/report/latest", {})
        self.assertEqual(status, 404)


class WebEventsTest(WebTestBase):
    DATE_ERROR = "Tarih biçimi YYYY-AA-GGTSS:DD olmalı."

    def _event(self, start: datetime, end: datetime | None = None, target_id=None,
               detail="", metric="latency_ms", worst=300.0, threshold=200.0):
        event_id = self.db.open_event(target_id, metric, "red", _ms(start), worst, threshold, detail)
        if end is not None:
            self.db.close_event(event_id, _ms(end))
        return event_id

    def test_events_bad_date_400(self):
        for path in ("/api/events?from=d%C3%BCn", "/api/events?to=2026-13-45T99:99",
                     "/api/events?from=2026-11-19", "/api/events?from=2026-11-19T10:00:00",
                     "/api/events?from=", "/api/events?from=0001-01-01T00:00",
                     "/api/export/events.csv?from=d%C3%BCn", "/api/export/measurements.csv?to=x"):
            status, body = self.get(path)
            self.assertEqual((status, body), (400, {"error": self.DATE_ERROR}), path)

    def test_events_default_is_last_24_hours(self):
        now = datetime.now()
        recent = self._event(now - timedelta(hours=2), now - timedelta(hours=1))
        self._event(now - timedelta(days=3), now - timedelta(days=2, hours=23))
        status, body = self.get("/api/events")
        self.assertEqual(status, 200)
        self.assertEqual([e["id"] for e in body], [recent])
        self.assertEqual(body[0]["metric"], "latency_ms")

    def test_events_filtered_by_range_local_time(self):
        base = datetime.now().replace(second=30, microsecond=0) - timedelta(days=5)
        inside = self._event(base, base + timedelta(minutes=3))
        self._event(base - timedelta(days=1), base - timedelta(days=1) + timedelta(minutes=3))
        # "to" dakikanın tamamını kapsar: olay 30. saniyede başlar, to aynı dakikadır.
        query = f"from={_local_text(base - timedelta(hours=1))}&to={_local_text(base)}"
        status, body = self.get(f"/api/events?{query}")
        self.assertEqual((status, [e["id"] for e in body]), (200, [inside]))

    def test_events_csv(self):
        now = datetime.now().replace(microsecond=0)
        game_id = self.db.list_targets()[0]["id"]
        self._event(now - timedelta(minutes=10), now - timedelta(minutes=9), game_id,
                    detail="ayrıntı, virgüllü \"tırnak\"")
        self._event(now - timedelta(minutes=5), None, None, detail="", metric="warp",
                    worst=None, threshold=None)
        status, resp, data = self.request("GET", "/api/export/events.csv")
        self.assertEqual(status, 200)
        self.assertEqual(data[:3], b"\xef\xbb\xbf")
        self.assertEqual(resp.getheader("Content-Type"), "text/csv; charset=utf-8")
        self.assertRegex(resp.getheader("Content-Disposition"),
                         r'^attachment; filename="olaylar_\d{4}-\d\d-\d\dT\d\d-\d\d_'
                         r'\d{4}-\d\d-\d\dT\d\d-\d\d\.csv"$')
        self.assertTrue(data[3:].startswith(
            b"yerel_baslangic,yerel_bitis,hedef,adres,olcu,en_kotu,esik,ayrinti\r\n"))
        rows = _parse_csv(data)
        self.assertEqual(rows[0], ["yerel_baslangic", "yerel_bitis", "hedef", "adres", "olcu",
                                   "en_kotu", "esik", "ayrinti"])
        by_metric = {r[4]: r for r in rows[1:]}
        closed = by_metric["latency_ms"]
        first = self.db.list_targets()[0]
        self.assertEqual(closed[0], (now - timedelta(minutes=10)).astimezone().isoformat(timespec="seconds"))
        self.assertTrue(closed[1])
        self.assertEqual((closed[2], closed[5], closed[6]), (first["name"], "300.0", "200.0"))
        self.assertEqual(closed[3], f"{first['host']}:{first['port']}" if first["port"] is not None
                         else first["host"])
        self.assertEqual(closed[7], "ayrıntı, virgüllü \"tırnak\"")
        still_open = by_metric["warp"]
        self.assertEqual((still_open[1], still_open[2], still_open[3], still_open[5], still_open[6]),
                         ("", "", "", "", ""))   # hedefsiz olayda adres boş

    def test_events_csv_filename_follows_range_and_neutralises_formulas(self):
        start = datetime(2026, 11, 19, 10, 5)
        target_id = self.mon.add_manual_target("tcp", "192.0.2.7", 80, "=HYPERLINK(\"http://x\")")
        self._event(start, start + timedelta(minutes=1), target_id, detail="@komut")
        status, resp, data = self.request(
            "GET", "/api/export/events.csv?from=2026-11-19T10:00&to=2026-11-19T11:30")
        self.assertEqual(status, 200)
        self.assertEqual(resp.getheader("Content-Disposition"),
                         'attachment; filename="olaylar_2026-11-19T10-00_2026-11-19T11-30.csv"')
        row = _parse_csv(data)[1]
        self.assertEqual(row[2], "'=HYPERLINK(\"http://x\")")
        self.assertEqual(row[3], "192.0.2.7:80")
        self.assertEqual(row[7], "'@komut")
        self.assertEqual(row[5], "300.0")   # sayılar değişmez

    def test_events_csv_address_cell_is_formula_guarded(self):
        start = datetime(2026, 11, 19, 10, 5)
        # host alanı normalde alan adı/IP'dir; yine de metin hücresi korumasından geçmeli.
        target_id = self.db.upsert_target("tcp", "-cmd.example.com", 80, "T", "manual")
        self._event(start, start + timedelta(minutes=1), target_id)
        _status, _resp, data = self.request(
            "GET", "/api/export/events.csv?from=2026-11-19T10:00&to=2026-11-19T11:30")
        self.assertEqual(_parse_csv(data)[1][3], "'-cmd.example.com:80")

    def test_deleted_target_event_is_closed_and_keeps_name_in_list_and_csv(self):
        target_id = self.mon.add_manual_target("tcp", "192.0.2.10", 80, "Elle")
        self.mon._events.observe(target_id, int(datetime.now().timestamp() * 1000),
                                 {"latency_ms": 900.0}, self.mon.settings()["thresholds"])
        status, _resp, _data = self.request("DELETE", f"/api/targets/{target_id}", None,
                                            JSON_HEADERS)
        self.assertEqual(status, 200)
        status, body = self.get("/api/events")
        [event] = body
        self.assertIsNotNone(event["end_local"])
        self.assertEqual((event["target_name"], event["host"], event["port"]), (None, None, None))
        self.assertEqual(event["detail"], "Silinen hedef: Elle (192.0.2.10:80)")
        _status, _resp, data = self.request("GET", "/api/export/events.csv")
        row = _parse_csv(data)[1]
        self.assertEqual((row[1] != "", row[2], row[3], row[7]),
                         (True, "", "", "Silinen hedef: Elle (192.0.2.10:80)"))

    def test_diagnostics_never_appear_in_api_csv_or_ui(self):
        """Tanı günlüğü yalnızca veritabanındadır; arayüz, /api/* ve CSV onu göstermez."""
        now = datetime.now().replace(microsecond=0)
        game = self.db.list_targets()[0]
        event_id = self._event(now - timedelta(minutes=10), now - timedelta(minutes=9),
                               game["id"], detail="olay ayrıntısı")
        marker = "TANI-ISARETI-benzersiz"
        for code in ("tcp_stall_udp_ok", "dns_sinkhole", "lan_down", "main_reconnect"):
            did = self.db.open_diagnostic(code, _ms(now - timedelta(minutes=10)), "connected",
                                          marker, {"gizli": marker}, 1234.5)
            self.db.close_diagnostic(did, _ms(now - timedelta(minutes=9)))
        self.assertEqual(len(self.db.diagnostics_between(0, 10**13)), 4)   # gerçekten yazıldı
        status, body = self.get("/api/events")
        self.assertEqual((status, [e["id"] for e in body]), (200, [event_id]))
        everything = []
        for path in ("/api/events", "/api/export/events.csv", "/api/export/measurements.csv",
                     "/api/state", "/api/series", "/api/health", "/", "/static/app.js", "/static/index.html"):
            status, _resp, data = self.request("GET", path)
            self.assertEqual(status, 200, path)
            everything.append((path, data.decode("utf-8", "replace")))
        for path, text in everything:
            for needle in (marker, "1234.5", "main_reconnect", "tcp_stall_udp_ok",
                           "dns_sinkhole", "lan_down", "diagnostic", "v_diagnostics"):
                self.assertNotIn(needle, text, (path, needle))
        _status, _resp, data = self.request("GET", "/api/export/events.csv")
        rows = _parse_csv(data)
        self.assertEqual(len(rows), 2)                      # başlık + tek olay
        status, _resp, _data = self.request("GET", "/api/diagnostics")
        self.assertEqual(status, 404)                       # böyle bir uç yok

    def test_events_api_has_host_and_port(self):
        now = datetime.now()
        game = [t for t in self.db.list_targets() if t["port"] is not None][0]
        with_target = self._event(now - timedelta(minutes=10), now - timedelta(minutes=9), game["id"])
        warp = self._event(now - timedelta(minutes=5), None, None, metric="warp",
                           worst=None, threshold=None)
        status, body = self.get("/api/events")
        self.assertEqual(status, 200)
        by_id = {e["id"]: e for e in body}
        self.assertEqual((by_id[with_target]["host"], by_id[with_target]["port"]),
                         (game["host"], game["port"]))
        self.assertIn("host", by_id[warp])
        self.assertEqual((by_id[warp]["host"], by_id[warp]["port"]), (None, None))

    def test_measurements_csv_header(self):
        status, resp, data = self.request("GET", "/api/export/measurements.csv")
        self.assertEqual(status, 200)
        self.assertEqual(data[:3], b"\xef\xbb\xbf")
        self.assertEqual(resp.getheader("Content-Type"), "text/csv; charset=utf-8")
        self.assertTrue(resp.getheader("Content-Disposition").startswith(
            'attachment; filename="olcumler_'))
        self.assertEqual(data[3:].decode("utf-8").splitlines()[0],
                         "yerel_saat,hedef,adres,ok,rtt_ms,titreme_ms,kayip_yuzde,warp,kademe")

    def test_measurements_csv_rows_are_streamed_in_pages(self):
        self.mon.tick()
        extra = []
        base = int(time.time() * 1000) - 60_000   # geçmişte: 'to' varsayılanı şimdidir
        target_id = self.db.list_targets()[0]["id"]
        from aion2_ag_izleyici.db import MeasurementRow
        for i in range(20):
            extra.append(MeasurementRow(base + i, target_id, i % 2 == 0, 10.0 + i, None, None,
                                        "connected", "ok"))
        self.db.insert_measurements(extra)
        expected = len(list(self.db.measurements_between(0, 10**15)))
        original = self.db.measurements_between
        returned = []

        def small_pages(from_ms, to_ms, page_size=0):
            gen = original(from_ms, to_ms, page_size=7)
            returned.append(gen)
            return gen

        with mock.patch.object(self.db, "measurements_between", side_effect=small_pages):
            status, resp, data = self.request(
                "GET", f"/api/export/measurements.csv?from={_local_text(datetime.now() - timedelta(hours=1))}")
        self.assertEqual(status, 200)
        self.assertTrue(returned and inspect.isgenerator(returned[0]))
        self.assertIsNone(resp.getheader("Content-Length"))   # akıtılır, belleğe toplanmaz
        rows = _parse_csv(data)
        self.assertEqual(len(rows) - 1, expected)
        first = [r for r in rows[1:] if r[2] == self.db.list_targets()[0]["host"]]
        self.assertTrue(first)
        self.assertIn(first[0][3], ("0", "1"))
        game = [r for r in rows[1:] if r[2].endswith(":13328")]
        self.assertTrue(game, "tcp/oyun adresi host:port biçiminde yazılmalı")
        self.assertRegex(rows[1][0], r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$")


PROJECT_ROOT = Path(__file__).resolve().parent.parent


def free_port() -> int:
    """Boş bir port bulur: 0'a bağla, numarayı al, kapat.

    Küçük yarış: kapatma ile alt sürecin bağlanması arasında başka bir program aynı
    portu alabilir; yerel test makinesinde pratikte görülmez.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class RunCommandTest(unittest.TestCase):
    """`python3 -m aion2_ag_izleyici run` alt süreç olarak; yalnızca geçici klasörler kullanılır."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.db_file = self.tmp / "izleyici.db"
        self.state_home = self.tmp / "state"
        self.state = self.state_home / "aion2-ag-izleyici"
        # auto_start kapalı: ölçüm iş parçacığı hiç başlamaz, hiçbir aktif ölçüm gönderilmez.
        db = Database(self.db_file)
        db.save_setting_blob({"auto_start": False})
        db.close()
        self.port = free_port()
        self.env = {"PATH": os.environ.get("PATH", ""), "HOME": str(self.tmp / "home"),
                    "XDG_STATE_HOME": str(self.state_home),
                    "XDG_DATA_HOME": str(self.tmp / "data"),
                    "XDG_CONFIG_HOME": str(self.tmp / "config"),
                    "AG_IZLEYICI_DB": str(self.db_file),
                    "PYTHONPATH": str(PROJECT_ROOT), "PYTHONDONTWRITEBYTECODE": "1"}

    def start(self, port=None, extra=()):
        proc = subprocess.Popen(
            [sys.executable, "-W", "error", "-m", "aion2_ag_izleyici", "run", "--port",
             str(port or self.port), "--no-browser", *extra],
            cwd=PROJECT_ROOT, env=self.env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(self._reap, proc)
        return proc

    @staticmethod
    def _reap(proc):
        if proc.poll() is None:
            proc.kill()
        proc.communicate()

    def wait_healthy(self, proc, port=None):
        url = f"http://127.0.0.1:{port or self.port}/api/health"
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                self.fail(f"süreç erken çıktı: {proc.communicate()}")
            try:
                with urllib.request.urlopen(url, timeout=2) as resp:
                    return resp.status, json.loads(resp.read())
            except (urllib.error.URLError, ConnectionError, TimeoutError):
                time.sleep(0.05)
        self.fail("sunucu 10 sn içinde hazır olmadı")

    def assert_clean_exit(self, proc):
        out, err = proc.communicate(timeout=10)
        self.assertEqual(proc.returncode, 0, (out, err))
        self.assertFalse((self.state / "izleyici.pid").exists())
        self.assertEqual(err, "")   # -W error altında uyarı/istisna yok
        self.assertFalse((self.tmp / "home").exists(), "gerçek ev klasörüne dokunulmamalı")

    def test_run_sigterm_cleanup(self):
        proc = self.start()
        status, body = self.wait_healthy(proc)
        self.assertEqual((status, body["app"]), (200, "aion2-ag-izleyici"))
        self.assertEqual((self.state / "izleyici.pid").read_text().strip(), str(proc.pid))
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/state", timeout=5) as resp:
            state = json.loads(resp.read())
        self.assertIs(state["running"], False)      # auto_start kapalı: ölçüm yok
        self.assertEqual(state["db_path"], str(self.db_file))
        proc.send_signal(signal.SIGTERM)
        self.assert_clean_exit(proc)
        self.assertTrue((self.state / "izleyici.log").exists())
        check = Database(self.db_file)
        self.addCleanup(check.close)
        self.assertEqual(list(check.measurements_between(0, 10**15)), [])   # hiç ölçüm yazılmadı

    def test_run_refuses_newer_database_with_turkish_message(self):
        newer = self.tmp / "yeni.db"
        conn = sqlite3.connect(str(newer))
        conn.execute("PRAGMA user_version=5")
        conn.commit()
        conn.close()
        self.env["AG_IZLEYICI_DB"] = str(newer)
        proc = self.start()
        out, err = proc.communicate(timeout=10)
        self.assertEqual(proc.returncode, 1, (out, err))
        self.assertIn("daha yeni", err)
        self.assertNotIn("Traceback", err)
        check = sqlite3.connect(str(newer))
        self.addCleanup(check.close)
        self.assertEqual(check.execute("PRAGMA user_version").fetchone()[0], 5)

    def test_run_sigint_cleanup(self):
        proc = self.start()
        self.wait_healthy(proc)
        proc.send_signal(signal.SIGINT)
        self.assert_clean_exit(proc)

    def test_run_double_signal_is_safe(self):
        proc = self.start()
        self.wait_healthy(proc)
        proc.send_signal(signal.SIGTERM)
        proc.send_signal(signal.SIGINT)
        proc.send_signal(signal.SIGTERM)
        self.assert_clean_exit(proc)

    def test_run_signal_during_cleanup_is_still_safe(self):
        # Kapanış sırasında (db.close yavaşlatılmış) gelen ikinci sinyal süreci öldürmemeli.
        script = self.tmp / "slow_close.py"
        script.write_text(
            "import sys, time\n"
            "from aion2_ag_izleyici import __main__ as cli\n"
            "from aion2_ag_izleyici.db import Database\n"
            "original = Database.close\n"
            "def slow_close(self):\n"
            "    print('closing', flush=True)\n"
            "    time.sleep(1.5)\n"
            "    original(self)\n"
            "Database.close = slow_close\n"
            "sys.exit(cli.main(sys.argv[1:]))\n", encoding="utf-8")
        proc = subprocess.Popen(
            [sys.executable, "-W", "error", str(script), "run", "--port", str(self.port),
             "--no-browser"],
            cwd=PROJECT_ROOT, env=self.env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(self._reap, proc)
        self.wait_healthy(proc)
        proc.send_signal(signal.SIGTERM)
        ready, _w, _x = select.select([proc.stdout], [], [], 10)
        self.assertTrue(ready, "kapanış başlamadı")
        self.assertEqual(proc.stdout.readline().strip(), "closing")
        proc.send_signal(signal.SIGTERM)
        proc.send_signal(signal.SIGINT)
        out, err = proc.communicate(timeout=10)
        self.assertEqual(proc.returncode, 0, (out, err))
        self.assertFalse((self.state / "izleyici.pid").exists())
        self.assertEqual(err, "")

    def test_run_api_shutdown_cleanup(self):
        proc = self.start()
        self.wait_healthy(proc)
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/shutdown", data=b"{}", method="POST",
            headers=JSON_HEADERS)
        with urllib.request.urlopen(request, timeout=5) as resp:
            self.assertEqual(json.loads(resp.read()), {"ok": True})
        self.assert_clean_exit(proc)

    def test_run_port_in_use_exits_with_turkish_message(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker:
            blocker.bind(("127.0.0.1", 0))
            blocker.listen()
            port = blocker.getsockname()[1]
            proc = self.start(port)
            out, err = proc.communicate(timeout=10)
        self.assertEqual(proc.returncode, 1, (out, err))
        self.assertEqual(
            err, f"{port} portu başka bir program tarafından kullanılıyor. Ağ İzleyici açılamadı.\n")
        self.assertFalse((self.state / "izleyici.pid").exists())

    def test_run_port_in_use_leaves_other_instances_events_alone(self):
        # Port doluyken Monitor kurulmamalı: kurucusu açık olayları kapatır.
        db = Database(self.db_file)
        self.addCleanup(db.close)
        target_id = db.upsert_target("tcp", "192.0.2.1", 80, "x", "manual")
        db.open_event(target_id, "latency_ms", "red", 1000, 300.0, 200.0, "")
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker:
            blocker.bind(("127.0.0.1", 0))
            blocker.listen()
            proc = self.start(blocker.getsockname()[1])
            proc.communicate(timeout=10)
        self.assertEqual(proc.returncode, 1)
        self.assertIsNone(db.events_between(0, 10**13)[0]["end_ms"])


class RunHelpersTest(unittest.TestCase):
    def test_auto_start_false_starts_no_measurement_thread(self):
        from aion2_ag_izleyici import __main__ as cli
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "izleyici.db")
            self.addCleanup(db.close)
            db.save_setting_blob({"auto_start": False})
            probes = []
            readers = fake_readers()
            readers.tcp = readers.dns = readers.icmp = lambda *a: probes.append(a)
            monitor = Monitor(db, readers)
            before = {t.name for t in threading.enumerate()}
            cli.start_measuring(monitor)
            self.assertFalse(monitor.is_running())
            self.assertIsNone(monitor._thread)
            self.assertEqual({t.name for t in threading.enumerate()}, before)
            self.assertEqual(probes, [])
            self.assertTrue(db.list_targets())   # varsayılan hedefler yine de eklenir

    def test_auto_start_true_starts_measurement_thread(self):
        from aion2_ag_izleyici import __main__ as cli
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "izleyici.db")
            self.addCleanup(db.close)
            monitor = Monitor(db, fake_readers())
            self.addCleanup(monitor.stop)
            cli.start_measuring(monitor)
            self.assertTrue(monitor.is_running())

    def test_log_handler_rotates_at_5mb_with_two_backups(self):
        from aion2_ag_izleyici import __main__ as cli
        with tempfile.TemporaryDirectory() as tmp:
            handler = cli.setup_logging(Path(tmp) / "izleyici.log")
            try:
                self.assertIsInstance(handler, logging.handlers.RotatingFileHandler)
                self.assertEqual((handler.maxBytes, handler.backupCount), (5 * 1024 * 1024, 2))
                self.assertIn(handler, logging.getLogger("aion2_ag_izleyici").handlers)
            finally:
                cli.teardown_logging(handler)
            self.assertNotIn(handler, logging.getLogger("aion2_ag_izleyici").handlers)

    def test_parser_defaults(self):
        from aion2_ag_izleyici import __main__ as cli
        args = cli.build_parser().parse_args(["run"])
        self.assertEqual((args.command, args.port, args.no_browser), ("run", 8765, False))
        args = cli.build_parser().parse_args(["run", "--port", "9000", "--no-browser"])
        self.assertEqual((args.port, args.no_browser), (9000, True))


if __name__ == "__main__":
    unittest.main()
