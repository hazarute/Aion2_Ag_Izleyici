"""Komut satırı testleri: health, start, stop, status ve masaüstü kısayol betikleri.

Hepsi hermetiktir: geçici HOME ve XDG_* klasörleri, bind(0) ile seçilen boş port,
kayıtlı `auto_start=False` (hiçbir aktif ölçüm gönderilmez). Gerçek ev klasörüne,
masaüstüne veya ağa dokunulmaz.
"""

import contextlib
import http.client
import io
import json
import os
import signal
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from unittest import mock

from aion2_ag_izleyici import __main__ as cli
from aion2_ag_izleyici import web
from aion2_ag_izleyici.autostart import UNIT_NAME, AutostartError
from aion2_ag_izleyici.db import Database

PROJECT_ROOT = Path(__file__).resolve().parent.parent
INSTALL = PROJECT_ROOT / "scripts" / "install.sh"
UNINSTALL = PROJECT_ROOT / "scripts" / "uninstall.sh"
NOT_RUNNING = "Ağ İzleyici zaten kapalı."
DEAD_PID = 2**31 - 1   # hiçbir sistemde geçerli bir pid değildir


def free_port() -> int:
    """0'a bağla, numarayı al, kapat (küçük yarış: yerel test makinesinde pratikte görülmez)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def run_cli(*argv):
    """cli.main'i süreç içinde çalıştırır; (çıkış kodu, stdout, stderr) döner."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class _ForeignHttp:
    """127.0.0.1'de verilen yanıtı dönen, bize ait olmayan basit HTTP sunucusu."""

    def __init__(self, status=404, body=b"yok", content_type="text/plain"):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                outer.hosts.append(self.headers.get("Host"))
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.hosts = []
        # HTTPServer değil: HTTPServer.server_bind getfqdn ile ters DNS araması yapar.
        self.server = socketserver.TCPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


class _RawListener:
    """HTTP konuşmayan yabancı servis: bağlantıyı kabul eder; `reply` varsa yazıp kapatır."""

    def __init__(self, reply=None):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen()
        self.port = self.sock.getsockname()[1]
        self._reply = reply
        self._stop = threading.Event()
        self._held = []
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        self.sock.settimeout(0.05)
        while not self._stop.is_set():
            try:
                conn, _addr = self.sock.accept()
            except (socket.timeout, TimeoutError):
                continue
            except OSError:
                return
            if self._reply is None:
                self._held.append(conn)   # hiçbir şey okumaz, yazmaz
            else:
                with conn:
                    conn.sendall(self._reply)

    def close(self):
        self._stop.set()
        self.thread.join(timeout=5)
        for conn in self._held:
            conn.close()
        self.sock.close()


class CliTestBase(unittest.TestCase):
    """Geçici HOME/XDG klasörleri ve kayıtlı auto_start=False ile süreç içi ortam."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.db_file = self.tmp / "izleyici.db"
        db = Database(self.db_file)
        db.save_setting_blob({"auto_start": False})   # ölçüm başlamaz: aktif ölçüm gönderilmez
        db.close()
        self.state = self.tmp / "state" / "aion2-ag-izleyici"
        self.pid_file = self.state / "izleyici.pid"
        patcher = mock.patch.dict(os.environ, {
            "HOME": str(self.tmp / "home"),
            "XDG_STATE_HOME": str(self.tmp / "state"),
            "XDG_DATA_HOME": str(self.tmp / "data"),
            "AG_IZLEYICI_DB": str(self.db_file),
            "PYTHONDONTWRITEBYTECODE": "1",
        })
        patcher.start()
        self.addCleanup(patcher.stop)
        self.port = free_port()
        # Bekleme süreleri kısa: başarısızlık yolları testi yavaşlatmasın.
        for name, value in (("START_WAIT_S", 0.5), ("STOP_WAIT_S", 0.5),
                            ("POLL_INTERVAL_S", 0.01)):
            patcher = mock.patch.object(cli, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    started_pid = None

    def kill_started_instance(self):
        """start'ın arka planda bıraktığı kopyayı öldürür ve toplar (test başarısız olsa bile
        süreç sızmaz). Yalnızca cmdline'ı hâlâ Ağ İzleyici'ye ait olan süreç öldürülür."""
        pid = self.started_pid
        if pid is None:
            try:
                pid = int(self.pid_file.read_text())
            except (OSError, ValueError):
                return
        if cli._is_ours(cli._cmdline(pid)):
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
        with contextlib.suppress(ChildProcessError):
            os.waitpid(pid, 0)   # zombiyi topla

    def foreign_http(self, **kwargs):
        server = _ForeignHttp(**kwargs)
        self.addCleanup(server.close)
        return server

    def raw_listener(self, reply=None):
        listener = _RawListener(reply)
        self.addCleanup(listener.close)
        return listener

    def spawn(self, argv, **kwargs):
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, **kwargs)
        self.addCleanup(self._reap, proc)
        return proc

    @staticmethod
    def _reap(proc):
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=10)

    def fake_instance(self, port=None):
        """cmdline'ında `aion2_ag_izleyici run --port N` geçen, hiçbir şey dinlemeyen süreç."""
        proc = self.spawn([sys.executable, "-c", "import time; time.sleep(60)",
                           "aion2_ag_izleyici", "run", "--port", str(port or self.port)])
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:   # cmdline exec'ten sonra görünür
            try:
                if b"aion2_ag_izleyici" in Path(f"/proc/{proc.pid}/cmdline").read_bytes():
                    return proc
            except OSError:
                pass
            time.sleep(0.01)
        self.fail("sahte süreç hazır olmadı")

    def write_pid(self, text):
        self.state.mkdir(parents=True, exist_ok=True)
        self.pid_file.write_text(str(text), encoding="utf-8")


# --- health -------------------------------------------------------------------

class HealthTest(CliTestBase):
    def test_health_none_when_nothing_listens(self):
        self.assertEqual(cli.health(self.port), "none")

    def test_health_other_for_foreign_server(self):
        server = self.foreign_http(status=404)   # 404 dönen basit http.server
        self.assertEqual(cli.health(server.port), "other")
        self.assertEqual(server.hosts, [f"127.0.0.1:{server.port}"])   # Host başlığı doğru

    def test_health_other_for_wrong_app_json(self):
        server = self.foreign_http(status=200, body=json.dumps({"app": "baska"}).encode(),
                                   content_type="application/json")
        self.assertEqual(cli.health(server.port), "other")

    def test_health_other_for_non_json_200(self):
        server = self.foreign_http(status=200, body=b"<html>merhaba</html>",
                                   content_type="text/html")
        self.assertEqual(cli.health(server.port), "other")

    def test_health_other_for_json_that_is_not_an_object(self):
        server = self.foreign_http(status=200, body=b'["aion2-ag-izleyici"]',
                                   content_type="application/json")
        self.assertEqual(cli.health(server.port), "other")

    def test_health_ours_for_matching_app_json(self):
        server = self.foreign_http(status=200, body=json.dumps(
            {"app": "aion2-ag-izleyici", "version": "1.0.0"}).encode(),
            content_type="application/json")
        self.assertEqual(cli.health(server.port), "ours")

    def test_health_other_for_silent_non_http_listener_without_hanging(self):
        listener = self.raw_listener(reply=None)
        started = time.monotonic()
        self.assertEqual(cli.health(listener.port, timeout_s=0.3), "other")
        self.assertLess(time.monotonic() - started, 3)

    def test_health_other_for_non_http_garbage(self):
        listener = self.raw_listener(reply=b"SSH-2.0-OpenSSH_9.9\r\n")
        self.assertEqual(cli.health(listener.port, timeout_s=0.5), "other")


# --- run + stop ------------------------------------------------------------------

class RunAndStopTest(CliTestBase):
    def run_env(self):
        return {"PATH": os.environ.get("PATH", ""), "HOME": str(self.tmp / "home"),
                "XDG_STATE_HOME": str(self.tmp / "state"),
                "XDG_DATA_HOME": str(self.tmp / "data"),
                "XDG_CONFIG_HOME": str(self.tmp / "config"),
                "AG_IZLEYICI_DB": str(self.db_file),
                "PYTHONPATH": str(PROJECT_ROOT), "PYTHONDONTWRITEBYTECODE": "1"}

    def wait_for(self, predicate, what, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.05)
        self.fail(f"{timeout} sn içinde olmadı: {what}")

    def test_run_and_stop_roundtrip(self):
        proc = self.spawn([sys.executable, "-W", "error", "-m", "aion2_ag_izleyici", "run",
                           "--port", str(self.port), "--no-browser"],
                          cwd=PROJECT_ROOT, env=self.run_env())
        self.wait_for(lambda: cli.health(self.port) == "ours", "health == ours")
        self.assertEqual(self.pid_file.read_text().strip(), str(proc.pid))
        code, out, err = run_cli("stop", "--port", str(self.port))
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(proc.wait(timeout=10), 0)    # süreç 10 sn içinde temiz çıkar
        self.assertFalse(self.pid_file.exists())
        self.assertEqual(cli.health(self.port), "none")

    def test_status_reports_running_then_stopped(self):
        proc = self.spawn([sys.executable, "-m", "aion2_ag_izleyici", "run",
                           "--port", str(self.port), "--no-browser"],
                          cwd=PROJECT_ROOT, env=self.run_env())
        self.wait_for(lambda: cli.health(self.port) == "ours", "health == ours")
        self.assertEqual(run_cli("status", "--port", str(self.port)),
                         (0, f"Ağ İzleyici çalışıyor: http://127.0.0.1:{self.port}\n", ""))
        self.assertEqual(run_cli("stop", "--port", str(self.port))[0], 0)
        proc.wait(timeout=10)
        self.assertEqual(run_cli("status", "--port", str(self.port)),
                         (0, "Ağ İzleyici kapalı.\n", ""))

    def test_start_launches_detached_background_process_and_stop_ends_it(self):
        self.addCleanup(self.kill_started_instance)
        with mock.patch.object(cli.webbrowser, "open") as browser_open:
            code, out, err = run_cli("start", "--port", str(self.port))
        self.assertEqual((code, err), (0, ""), out)
        browser_open.assert_called_once_with(f"http://127.0.0.1:{self.port}")
        self.assertEqual(cli.health(self.port), "ours")
        pid = self.started_pid = int(self.pid_file.read_text())
        self.assertEqual(os.getsid(pid), pid)           # kendi oturumu: terminal kapanınca ölmez
        self.assertNotEqual(os.getsid(pid), os.getsid(0))
        self.assertEqual(run_cli("stop", "--port", str(self.port))[0], 0)
        self.assertEqual(cli.health(self.port), "none")
        self.assertFalse(self.pid_file.exists())


# --- start (süreç ve tarayıcı taklitli) ------------------------------------------

class _FakeTracer:
    """RouteTracer yerine: ağa dokunmaz, adımları sayar."""
    POLL_S = 0.01
    instances: list = []

    def __init__(self, db, alerts, game_ips, resolver, warp):
        self.args = (db, alerts, game_ips, resolver, warp)
        self.steps = 0
        self.stepped = threading.Event()
        _FakeTracer.instances.append(self)

    def request_extra(self, alert_id, ts_ms, layer):
        pass

    def step(self, mono_s, should_continue=None):
        self.steps += 1
        self.should_continue = should_continue
        self.stepped.set()


class _FakeReporter:
    instances: list = []

    def __init__(self, db, providers_loader, pcap_available=None):
        self.db = db
        self.providers_loader = providers_loader
        self.pcap_available = pcap_available
        self.started = threading.Event()
        self.stopped_by_event = False
        self.thread_name = None
        _FakeReporter.instances.append(self)

    def enabled(self):
        return True

    def run_forever(self, stop_event):
        self.thread_name = threading.current_thread().name
        self.started.set()
        stop_event.wait()
        self.stopped_by_event = True


class BackgroundThreadsTest(CliTestBase):
    def setUp(self):
        super().setUp()
        _FakeTracer.instances, _FakeReporter.instances = [], []
        self.state.mkdir(parents=True, exist_ok=True)
        config_home = self.tmp / "config"
        patcher = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(config_home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        (config_home / "aion2-ag-izleyici").mkdir(parents=True)
        ai_json = config_home / "aion2-ag-izleyici" / "ai.json"
        ai_json.write_text(json.dumps({"providers": [{
            "name": "deneme", "base_url": "https://ornek.invalid/v1", "model": "m",
            "api_key": "anahtar"}]}), encoding="utf-8")
        ai_json.chmod(0o600)

    def names(self):
        return {t.name for t in threading.enumerate()}

    def test_threads_started_and_stopped_by_run(self):
        patches = [mock.patch.object(cli, "RouteTracer", _FakeTracer),
                   mock.patch.object(cli, "Reporter", _FakeReporter),
                   mock.patch.object(cli.Monitor, "is_running", return_value=True),
                   mock.patch.object(cli.Monitor, "add_red_listener", autospec=True),
                   # gerçek /run/aion2-paket-kaydi bu makinede var olabilir: var olmayan bir yol
                   mock.patch.object(cli, "pcap_ring_dir",
                                     return_value=Path(self._tmp.name) / "halka-yok")]
        mocks = [p.start() for p in patches]
        for p in patches:
            self.addCleanup(p.stop)
        add_listener = mocks[3]
        seen = {}

        def stopper():
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if (_FakeReporter.instances and _FakeReporter.instances[0].started.is_set()
                        and _FakeTracer.instances and _FakeTracer.instances[0].stepped.is_set()
                        and cli.health(self.port) == "ours"):
                    break
                time.sleep(0.01)
            seen["names"] = self.names()
            while not cli._post_shutdown(self.port) and time.monotonic() < deadline + 5:
                time.sleep(0.05)   # başarısızlıkta da kapat: test asılı kalmasın
        helper = threading.Thread(target=stopper, daemon=True)
        helper.start()
        code = cli._run(self.port, False, self.pid_file)
        helper.join(10)
        self.assertEqual(code, 0)
        self.assertLessEqual({"ag-izleyici-yol", "ag-izleyici-paket", "ag-izleyici-rapor"},
                             seen["names"])
        reporter, tracer = _FakeReporter.instances[0], _FakeTracer.instances[0]
        self.assertEqual(reporter.thread_name, "ag-izleyici-rapor")
        self.assertTrue(reporter.stopped_by_event)                 # app.close olayı kurdu
        self.assertTrue({"ag-izleyici-yol", "ag-izleyici-paket", "ag-izleyici-rapor"}
                        .isdisjoint(self.names()))
        self.assertGreaterEqual(tracer.steps, 1)
        self.assertIsNotNone(tracer.args[1])                       # monitor.alerts
        listeners = [call.args[1] for call in add_listener.call_args_list]
        self.assertEqual(len(listeners), 2)
        self.assertEqual(listeners[0], tracer.request_extra)
        self.assertEqual(listeners[1].__self__.__class__.__name__, "PcapSnapshotter")
        self.assertFalse(reporter.pcap_available())            # halka klasörü yok: kurulu değil
        self.assertIs(reporter.pcap_available.__self__, listeners[1].__self__)
        self.assertEqual(len(reporter.providers_loader()), 1)      # ai.json okundu

    def test_report_box_state_follows_the_reporter(self):
        """Sunucu "kapalı" bilgisini raporlayıcının `enabled`inden alır (ai.json'a kendisi bakmaz)."""
        enabled = {"value": False}
        _FakeReporter.enabled = lambda self: enabled["value"]
        self.addCleanup(lambda: setattr(_FakeReporter, "enabled", lambda self: True))
        for target, fake in (("RouteTracer", _FakeTracer), ("Reporter", _FakeReporter)):
            patcher = mock.patch.object(cli, target, fake)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(cli.Monitor, "is_running", return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(cli.Monitor, "add_red_listener", autospec=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        seen = []

        def latest():
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
            try:
                conn.request("GET", "/api/report/latest")
                return json.loads(conn.getresponse().read())["state"]
            finally:
                conn.close()

        def prober():
            deadline = time.monotonic() + 10
            while cli.health(self.port) != "ours" and time.monotonic() < deadline:
                time.sleep(0.01)
            seen.append(latest())
            enabled["value"] = True
            seen.append(latest())
            while not cli._post_shutdown(self.port) and time.monotonic() < deadline + 5:
                time.sleep(0.05)
        helper = threading.Thread(target=prober, daemon=True)
        helper.start()
        self.assertEqual(cli._run(self.port, False, self.pid_file), 0)
        helper.join(10)
        self.assertEqual(seen, ["kapali", "yok"])

    def test_route_tracer_loop_does_not_probe_while_measuring_is_off(self):
        tracer = _FakeTracer(None, None, None, None, None)
        monitor = mock.Mock()
        monitor.is_running.return_value = False
        stop = threading.Event()
        thread = threading.Thread(target=cli._run_route_tracer, args=(tracer, monitor, stop),
                                  daemon=True)
        thread.start()
        time.sleep(0.1)
        self.assertEqual(tracer.steps, 0)
        monitor.is_running.return_value = True
        self.assertTrue(tracer.stepped.wait(5))
        self.assertEqual(tracer.should_continue, monitor.is_running)   # iz sürerken duraklatma izlenir
        stop.set()
        thread.join(5)
        self.assertFalse(thread.is_alive())

    def test_nothing_started_without_faz2_tables(self):
        app = mock.Mock()
        db = mock.Mock(faz2_enabled=False)
        with mock.patch.object(cli, "RouteTracer") as tracer_cls, \
                mock.patch.object(cli, "Reporter") as reporter_cls:
            cli.start_background_threads(app, mock.Mock(), db)
        app.start_background.assert_not_called()
        tracer_cls.assert_not_called()
        reporter_cls.assert_not_called()

    def _start_with_failure(self, failing):
        """`failing` (RouteTracer | PcapSnapshotter | Reporter) kurulurken patlar; kalanlar sahte."""
        app = mock.Mock()
        db = mock.Mock(faz2_enabled=True)
        monitor = mock.Mock()
        patches = {name: mock.patch.object(cli, name, mock.Mock(name=name))
                   for name in ("RouteTracer", "PcapSnapshotter", "Reporter")}
        started = {name: p.start() for name, p in patches.items()}
        for p in patches.values():
            self.addCleanup(p.stop)
        started[failing].side_effect = RuntimeError("kurulamadı")
        started["Reporter"].return_value.enabled = lambda: True
        with self.assertLogs("aion2_ag_izleyici", "WARNING") as logs:
            cli.start_background_threads(app, monitor, db)
        names = [call.args[0] for call in app.start_background.call_args_list]
        return app, names, started, "\n".join(logs.output)

    def test_route_tracer_failure_does_not_block_snapshotter_and_reporter(self):
        app, names, _started, log_text = self._start_with_failure("RouteTracer")
        self.assertEqual(names, ["ag-izleyici-paket", "ag-izleyici-rapor"])
        self.assertTrue(app.ai_enabled())                      # raporlayıcı yine bağlandı
        self.assertIn("Yol takibi başlatılamadı", log_text)

    def test_snapshotter_failure_does_not_block_tracer_and_reporter(self):
        app, names, started, log_text = self._start_with_failure("PcapSnapshotter")
        self.assertEqual(names, ["ag-izleyici-yol", "ag-izleyici-rapor"])
        self.assertTrue(app.ai_enabled())
        self.assertFalse(started["Reporter"].call_args.kwargs["pcap_available"]())  # kayıt kurulu değil
        self.assertIn("Paket kaydı anlık görüntüsü başlatılamadı", log_text)

    def test_reporter_failure_does_not_block_tracer_and_snapshotter(self):
        _app, names, _started, log_text = self._start_with_failure("Reporter")
        self.assertEqual(names, ["ag-izleyici-yol", "ag-izleyici-paket"])
        self.assertIn("Saatlik değerlendirme başlatılamadı", log_text)

    def test_close_logs_when_a_background_thread_ignores_stop(self):
        app = cli._App(mock.Mock(), mock.Mock(), self.pid_file)
        release = threading.Event()
        self.addCleanup(release.set)
        app.start_background("ag-izleyici-takili", lambda _stop: release.wait(10))
        with mock.patch.object(cli, "BACKGROUND_JOIN_S", 0.05), \
                self.assertLogs("aion2_ag_izleyici", "WARNING") as logs:
            app.close()
        self.assertIn("ag-izleyici-takili", logs.output[0])


class StartTest(CliTestBase):
    def start(self, health_results, poll_result=None, which="/usr/bin/notify-send",
              popen_error=None, popen_hook=None):
        """start'ı health/Popen/tarayıcı/notify-send taklitleriyle çalıştırır.

        `popen_hook(kwargs)`, sahte Popen çağrıldığında çalışır (çocuğun yazdıklarını taklit eder).
        """
        fake_proc = mock.Mock()
        fake_proc.poll.return_value = poll_result
        if popen_hook is not None:
            def popen_error(*_args, **kwargs):   # noqa: F811
                popen_hook(kwargs)
                return fake_proc
        with mock.patch.object(cli, "health", side_effect=health_results) as health, \
                mock.patch.object(cli.subprocess, "Popen", return_value=fake_proc,
                                  side_effect=popen_error) as popen, \
                mock.patch.object(cli.webbrowser, "open") as browser_open, \
                mock.patch.object(cli.subprocess, "run") as run, \
                mock.patch.object(cli.shutil, "which", return_value=which):
            result = run_cli("start", "--port", str(self.port))
        return result, health, popen, browser_open, run

    def test_start_when_already_running_opens_browser_only(self):
        (code, out, err), _health, popen, browser_open, run = self.start(["ours"])
        self.assertEqual((code, err), (0, ""), out)
        popen.assert_not_called()
        run.assert_not_called()
        browser_open.assert_called_once_with(f"http://127.0.0.1:{self.port}")

    def test_start_port_taken_by_other(self):
        (code, _out, err), _health, popen, browser_open, run = self.start(["other"])
        expected = f"{self.port} portu başka bir program tarafından kullanılıyor. " \
                   "Ağ İzleyici açılamadı."
        self.assertEqual(code, 1)
        self.assertIn(expected, err)
        popen.assert_not_called()
        browser_open.assert_not_called()
        run.assert_called_once()
        args = run.call_args.args[0]
        self.assertEqual(args[:2], ["notify-send", "Ağ İzleyici"])
        self.assertIn("başka bir program", args[2])
        self.assertEqual(args[2], expected)

    def test_start_failure_without_notify_send_still_reports_on_stderr(self):
        (code, _out, err), _health, _popen, _browser, run = self.start(["other"], which=None)
        self.assertEqual(code, 1)
        self.assertIn("başka bir program", err)
        run.assert_not_called()

    def test_start_failure_ignores_notify_send_failure(self):
        fake_proc = mock.Mock()
        with mock.patch.object(cli, "health", return_value="other"), \
                mock.patch.object(cli.subprocess, "Popen", return_value=fake_proc), \
                mock.patch.object(cli.webbrowser, "open"), \
                mock.patch.object(cli.shutil, "which", return_value="/usr/bin/notify-send"), \
                mock.patch.object(cli.subprocess, "run", side_effect=OSError("yok")):
            code, _out, err = run_cli("start", "--port", str(self.port))
        self.assertEqual(code, 1)
        self.assertIn("başka bir program", err)

    def test_start_spawns_detached_background_run_and_opens_browser_when_healthy(self):
        (code, _out, err), _health, popen, browser_open, run = self.start(
            ["none", "none", "ours"])
        self.assertEqual((code, err), (0, ""))
        popen.assert_called_once()
        self.assertEqual(
            popen.call_args.args[0],
            [sys.executable, "-m", "aion2_ag_izleyici", "run", "--no-browser",
             "--port", str(self.port)])
        kwargs = popen.call_args.kwargs
        self.assertIs(kwargs["start_new_session"], True)
        self.assertEqual((kwargs["stdin"], kwargs["stdout"]), (subprocess.DEVNULL,) * 2)
        self.assertEqual(Path(kwargs["stderr"].name), self.state / "izleyici-baslatma.log")
        self.assertTrue(kwargs["stderr"].closed)   # üst sürecin kopyası Popen'den sonra kapanır
        self.assertEqual(Path(kwargs["cwd"]), PROJECT_ROOT)
        self.assertFalse(kwargs.get("shell"))
        browser_open.assert_called_once_with(f"http://127.0.0.1:{self.port}")
        run.assert_not_called()

    def test_start_fails_when_child_never_becomes_healthy(self):
        (code, _out, err), _health, popen, browser_open, run = self.start(
            ["none"] * 1000, poll_result=None)
        log_path = self.state / "izleyici.log"
        expected = f"Ağ İzleyici başlatılamadı. Ayrıntı: {log_path}"
        self.assertEqual(code, 1)
        self.assertIn(expected, err)
        popen.assert_called_once()
        browser_open.assert_not_called()
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], ["notify-send", "Ağ İzleyici", expected])

    def test_start_captures_child_stderr_in_startup_log_with_private_mode(self):
        seen = {}

        def hook(kwargs):
            seen["mode"] = os.stat(kwargs["stderr"].name).st_mode & 0o777
            seen["before"] = Path(kwargs["stderr"].name).read_text(encoding="utf-8")

        startup = self.state / "izleyici-baslatma.log"
        self.state.mkdir(parents=True, exist_ok=True)
        startup.write_text("ESKI BASLATMA CIKTISI\n", encoding="utf-8")   # her start'ta kesilir
        self.start(["none", "none", "ours"], popen_hook=hook)
        self.assertEqual(seen["before"], "")
        self.assertEqual(seen["mode"], 0o600)

    def test_start_failure_cites_startup_log_and_shows_its_last_line(self):
        def hook(kwargs):
            kwargs["stderr"].write("Traceback (most recent call last):\n"
                                   "sqlite3.OperationalError: unable to open database file\n\n")
            kwargs["stderr"].flush()

        (code, _out, err), _health, _popen, _browser, run = self.start(
            ["none"] * 1000, poll_result=1, popen_hook=hook)
        startup = self.state / "izleyici-baslatma.log"
        prefix = f"Ağ İzleyici başlatılamadı. Ayrıntı: {startup}"
        self.assertEqual(code, 1)
        self.assertIn(prefix, err)
        self.assertIn("sqlite3.OperationalError: unable to open database file", err)
        notified = run.call_args.args[0]
        self.assertEqual(notified, ["notify-send", "Ağ İzleyici", prefix])   # bildirim kısa kalır

    def test_start_failure_cites_normal_log_when_startup_log_is_empty(self):
        (code, _out, err), _health, _popen, _browser, _run = self.start(
            ["none"] * 1000, poll_result=1)
        self.assertEqual(code, 1)
        self.assertIn(f"Ayrıntı: {self.state / 'izleyici.log'}", err)

    def test_start_real_child_failure_detail_reaches_the_cited_file(self):
        # Gözden geçirenin senaryosu: veritabanı yolu bir KLASÖR. Gerçek alt süreç.
        bad_db = self.tmp / "klasor-db"
        bad_db.mkdir()
        with mock.patch.dict(os.environ, {"AG_IZLEYICI_DB": str(bad_db)}), \
                mock.patch.object(cli.subprocess, "run") as notify, \
                mock.patch.object(cli.shutil, "which", return_value="/usr/bin/notify-send"), \
                mock.patch.object(cli.webbrowser, "open") as browser_open:
            self.addCleanup(self.kill_started_instance)
            code, _out, err = run_cli("start", "--port", str(self.port))
        self.assertEqual(code, 1)
        browser_open.assert_not_called()
        prefix = "Ağ İzleyici başlatılamadı. Ayrıntı: "
        line = next(l for l in err.splitlines() if l.startswith(prefix))
        cited = Path(line[len(prefix):])
        self.assertEqual(cited.parent, self.state)
        self.assertGreater(cited.stat().st_size, 0)
        self.assertIn("unable to open database file", cited.read_text(encoding="utf-8"))
        self.assertIn("unable to open database file", err)
        self.assertEqual(notify.call_args.args[0][2], line)
        self.assertFalse(self.pid_file.exists())

    def test_start_fails_fast_when_child_exits_early(self):
        started = time.monotonic()
        with mock.patch.object(cli, "START_WAIT_S", 30.0):
            (code, _out, err), _health, _popen, browser_open, _run = self.start(
                ["none"] * 1000, poll_result=1)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(code, 1)
        self.assertIn("Ağ İzleyici başlatılamadı. Ayrıntı: ", err)
        browser_open.assert_not_called()

    def test_start_child_lost_port_race_to_our_other_instance_is_success(self):
        # Çift tıklama: ikinci alt süreç portu kaybedip çıkar; ama ilk kopya bizimdir.
        (code, _out, err), _health, popen, browser_open, _run = self.start(
            ["none", "none", "ours"], poll_result=1)
        self.assertEqual((code, err), (0, ""))
        popen.assert_called_once()
        browser_open.assert_called_once()

    def test_start_reports_when_process_cannot_be_launched(self):
        (code, _out, err), _health, _popen, browser_open, run = self.start(
            ["none"], popen_error=OSError("exec başarısız"))
        self.assertEqual(code, 1)
        self.assertIn("Ağ İzleyici başlatılamadı. Ayrıntı: ", err)
        browser_open.assert_not_called()
        run.assert_called_once()


class RunLoggingTest(CliTestBase):
    def read_log(self):
        return (self.state / "izleyici.log").read_text(encoding="utf-8")

    def test_uncaught_exception_in_run_is_logged_with_traceback_and_reraised(self):
        with mock.patch.object(cli, "_run", side_effect=RuntimeError("beklenmeyen patlama")):
            with self.assertRaises(RuntimeError):
                cli.main(["run", "--port", str(self.port), "--no-browser"])
        text = self.read_log()
        self.assertIn("beklenmeyen patlama", text)
        self.assertIn("Traceback", text)

    def test_database_open_failure_is_logged(self):
        bad_db = self.tmp / "klasor-db"
        bad_db.mkdir()
        with mock.patch.dict(os.environ, {"AG_IZLEYICI_DB": str(bad_db)}):
            with self.assertRaises(Exception) as caught:
                cli.main(["run", "--port", str(self.port), "--no-browser"])
        self.assertIn("unable to open database file", str(caught.exception))
        self.assertIn("unable to open database file", self.read_log())

    def test_port_in_use_message_is_logged_and_still_printed_exactly(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker:
            blocker.bind(("127.0.0.1", 0))
            blocker.listen()
            port = blocker.getsockname()[1]
            code, out, err = run_cli("run", "--port", str(port), "--no-browser")
        expected = f"{port} portu başka bir program tarafından kullanılıyor. Ağ İzleyici açılamadı."
        self.assertEqual((code, out, err), (1, "", expected + "\n"))
        self.assertIn(expected, self.read_log())


# --- stop -------------------------------------------------------------------------

class StopTest(CliTestBase):
    def test_stop_when_not_running(self):
        with mock.patch.object(cli.os, "kill") as kill:
            code, out, err = run_cli("stop", "--port", str(self.port))
        self.assertEqual((code, err), (0, ""))
        self.assertIn("zaten kapalı", out)
        self.assertEqual(out.strip(), NOT_RUNNING)
        kill.assert_not_called()

    def test_stop_with_stale_pid_file_reports_closed_and_removes_it(self):
        self.write_pid(DEAD_PID)
        with mock.patch.object(cli.os, "kill") as kill:
            code, out, err = run_cli("stop", "--port", str(self.port))
        self.assertEqual((code, out.strip(), err), (0, NOT_RUNNING, ""))
        kill.assert_not_called()
        self.assertFalse(self.pid_file.exists())

    def test_stop_with_garbage_pid_file_never_signals(self):
        for garbage in ("", "abc", "0", "-1", "12 34", "1e3", "\x00\x01", "99999999999999999999"):
            with self.subTest(garbage=garbage):
                self.write_pid(garbage)
                with mock.patch.object(cli.os, "kill") as kill:
                    code, out, err = run_cli("stop", "--port", str(self.port))
                self.assertEqual((code, out.strip(), err), (0, NOT_RUNNING, ""))
                kill.assert_not_called()

    def test_stop_with_unreadable_pid_file_never_signals(self):
        self.state.mkdir(parents=True, exist_ok=True)
        self.pid_file.mkdir()   # dosya yerine klasör: okuma OSError verir
        with mock.patch.object(cli.os, "kill") as kill:
            code, out, err = run_cli("stop", "--port", str(self.port))
        self.assertEqual((code, out.strip(), err), (0, NOT_RUNNING, ""))
        kill.assert_not_called()

    def test_stop_never_signals_unverified_pid(self):
        # Canlı ama bize ait olmayan süreç (cmdline'ında aion2_ag_izleyici yok).
        other = self.spawn(["sleep", "60"])
        self.write_pid(other.pid)
        with mock.patch.object(cli.os, "kill") as kill:
            code, out, err = run_cli("stop", "--port", str(self.port))
        self.assertEqual((code, out.strip(), err), (0, NOT_RUNNING, ""))
        kill.assert_not_called()
        self.assertIsNone(other.poll())
        self.assertFalse(self.pid_file.exists())   # yalan söyleyen eski PID dosyası silinir

    def test_stop_never_signals_own_process_or_non_positive_pids(self):
        for pid in (os.getpid(), 0, -1):
            with self.subTest(pid=pid):
                self.write_pid(pid)
                with mock.patch.object(cli.os, "kill") as kill:
                    run_cli("stop", "--port", str(self.port))
                kill.assert_not_called()

    def test_stop_sigterm_fallback_for_verified_process_when_http_fails(self):
        child = self.fake_instance()
        self.write_pid(child.pid)
        code, out, err = run_cli("stop", "--port", str(self.port))
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(child.wait(timeout=10), -signal.SIGTERM)

    def test_stop_sigterm_fallback_when_shutdown_request_fails(self):
        child = self.fake_instance()
        self.write_pid(child.pid)
        # Sunucu bizim görünüyor ama /api/shutdown başarısız: PID yedeği devreye girer.
        states = iter(["ours"])
        with mock.patch.object(cli, "health", side_effect=lambda *a, **k: next(states, "none")), \
                mock.patch.object(cli, "_post_shutdown", return_value=False) as post:
            code, out, err = run_cli("stop", "--port", str(self.port))
        self.assertEqual((code, err), (0, ""), out)
        post.assert_called_once_with(self.port)
        self.assertEqual(child.wait(timeout=10), -signal.SIGTERM)

    def test_stop_does_not_signal_instance_running_on_another_port(self):
        child = self.fake_instance(port=free_port())   # bizim süreç ama başka portta
        self.write_pid(child.pid)
        with mock.patch.object(cli.os, "kill") as kill:
            code, out, err = run_cli("stop", "--port", str(self.port))
        self.assertEqual((code, out.strip(), err), (0, NOT_RUNNING, ""))
        kill.assert_not_called()
        self.assertIsNone(child.poll())
        self.assertTrue(self.pid_file.exists())   # başka kopyanın PID dosyasına dokunulmaz

    def test_stop_never_posts_to_foreign_server(self):
        server = self.foreign_http(status=404)
        with mock.patch.object(cli, "_post_shutdown") as post:
            code, out, err = run_cli("stop", "--port", str(server.port))
        self.assertEqual((code, out.strip(), err), (0, NOT_RUNNING, ""))
        post.assert_not_called()

    def test_stop_fails_when_server_keeps_running(self):
        with mock.patch.object(cli, "health", return_value="ours"), \
                mock.patch.object(cli, "_post_shutdown", return_value=True):
            code, out, err = run_cli("stop", "--port", str(self.port))
        self.assertEqual(code, 1)
        self.assertIn("kapanmadı", err)

    def test_stop_fails_when_ours_but_cannot_be_stopped(self):
        with mock.patch.object(cli, "health", return_value="ours"), \
                mock.patch.object(cli, "_post_shutdown", return_value=False), \
                mock.patch.object(cli.os, "kill") as kill:
            code, out, err = run_cli("stop", "--port", str(self.port))
        self.assertEqual(code, 1)
        self.assertNotEqual(err, "")
        kill.assert_not_called()


# --- status ------------------------------------------------------------------------

class StatusTest(CliTestBase):
    def test_status_closed(self):
        self.assertEqual(run_cli("status", "--port", str(self.port)),
                         (0, "Ağ İzleyici kapalı.\n", ""))

    def test_status_running(self):
        with mock.patch.object(cli, "health", return_value="ours"):
            self.assertEqual(run_cli("status", "--port", str(self.port)),
                             (0, f"Ağ İzleyici çalışıyor: http://127.0.0.1:{self.port}\n", ""))

    def test_status_port_used_by_other_program(self):
        server = self.foreign_http(status=404)
        code, out, err = run_cli("status", "--port", str(server.port))
        self.assertEqual((code, out), (1, ""))
        self.assertIn(f"{server.port} portu başka bir program tarafından kullanılıyor", err)

    def test_status_defaults_to_port_8765(self):
        with mock.patch.object(cli, "health", return_value="ours") as health:
            code, out, _err = run_cli("status")
        self.assertEqual(code, 0)
        self.assertEqual(out, "Ağ İzleyici çalışıyor: http://127.0.0.1:8765\n")
        self.assertEqual(health.call_args.args[0], 8765)


class ParserTest(unittest.TestCase):
    def test_all_commands_accept_port_and_default_to_8765(self):
        for command in ("run", "start", "stop", "status"):
            with self.subTest(command=command):
                self.assertEqual(cli.build_parser().parse_args([command]).port, 8765)
                self.assertEqual(
                    cli.build_parser().parse_args([command, "--port", "9001"]).port, 9001)

    def test_invalid_port_is_rejected(self):
        for command in ("start", "stop", "status"):
            for bad in ("abc", "0", "70000"):
                with self.subTest(command=command, port=bad):
                    with contextlib.redirect_stderr(io.StringIO()), \
                            self.assertRaises(SystemExit) as caught:
                        cli.build_parser().parse_args([command, "--port", bad])
                    self.assertEqual(caught.exception.code, 2)


class AutostartCommandTest(CliTestBase):
    """`autostart status|enable|disable`: AG_IZLEYICI_SYSTEMD_DIR ile test kipinde (systemctl yok)."""

    def setUp(self):
        super().setUp()
        self.unit_dir = self.tmp / "sistemd"
        patcher = mock.patch.dict(os.environ, {"AG_IZLEYICI_SYSTEMD_DIR": str(self.unit_dir)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.unit = self.unit_dir / UNIT_NAME

    def test_status_enable_disable_roundtrip_in_test_mode(self):
        code, out, err = run_cli("autostart", "status")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("kapalı", out)
        code, out, err = run_cli("autostart", "enable")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("açıldı", out)
        self.assertTrue(self.unit.is_file())
        code, out, err = run_cli("autostart", "status")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("açık", out)
        code, out, err = run_cli("autostart", "disable")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("kapatıldı", out)
        self.assertIn("çalışan uygulama durmadı", out)
        self.assertFalse(self.unit.exists())
        self.assertFalse((self.tmp / "home").exists(), "gerçek ev klasörüne dokunulmamalı")

    def test_enable_and_disable_twice_are_fine(self):
        for action in ("enable", "enable", "disable", "disable"):
            self.assertEqual(run_cli("autostart", action)[0], 0, action)

    def test_autostart_error_goes_to_stderr_with_exit_code_1(self):
        for action in ("enable", "disable"):
            with mock.patch.object(cli.autostart, action,
                                   side_effect=AutostartError("Şu şey olmadı.")):
                code, out, err = run_cli("autostart", action)
            self.assertEqual((code, out, err), (1, "", "Şu şey olmadı.\n"), action)

    def test_status_unavailable_reports_message_and_exit_1(self):
        answer = {"enabled": False, "available": False, "message": "Bulunamadı."}
        with mock.patch.object(cli.autostart, "status", return_value=answer):
            code, out, err = run_cli("autostart", "status")
        self.assertEqual((code, out, err), (1, "", "Bulunamadı.\n"))

    def test_status_shows_server_message_when_available(self):
        answer = {"enabled": False, "available": True, "message": "Yanıt gelmedi."}
        with mock.patch.object(cli.autostart, "status", return_value=answer):
            code, out, err = run_cli("autostart", "status")
        self.assertEqual(code, 0)
        self.assertIn("kapalı", out)
        self.assertIn("Yanıt gelmedi.", err)

    def test_parser_requires_a_valid_action(self):
        for argv in (["autostart"], ["autostart", "baslat"]):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
                cli.build_parser().parse_args(argv)
            self.assertEqual(caught.exception.code, 2)


# --- rapor komutu ---------------------------------------------------------------------

HOUR_14_LOCAL_MS = 1_795_172_400_000   # 2026-11-20 11:00 UTC = 14:00 (TZ=XXX-3)


class RaporCommandTest(CliTestBase):
    """`rapor`: veritabanını salt okunur açar, gerçek HOME/ağ yok; saat dilimi sabitlenir."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(os.environ, {"TZ": "XXX-3"})   # UTC+3, tz veritabanı gerekmez
        patcher.start()
        time.tzset()
        self.addCleanup(time.tzset)
        self.addCleanup(patcher.stop)

    def add_done(self, hour_ms, provider="groq", overall="dikkat", summary="Oyun bağlantısında kopma var.",
                 moments=None, notes=None, payload_moments=None, extra=None):
        db = Database(self.db_file)
        try:
            payload = {"anlar": payload_moments if payload_moments is not None else [
                {"an_id": "a1", "katman": "oyun", "metrik": "latency_ms"}],
                "tek_satir_anlar": ["a2 olay router latency_ms kırmızı 10 sn"]}
            report_id = db.create_report(hour_ms, "pending", payload)
            response = {"genel_durum": overall, "ozet": summary,
                        "anlar": moments if moments is not None else [
                            {"an_id": "a1", "sebep": "ev_agi", "guven": "yuksek",
                             "kanit": "Router gecikmesi de yükseldi."},
                            {"an_id": "a2", "sebep": "belirsiz", "guven": "dusuk",
                             "kanit": "Tek ölçüm."}],
                        "gelistirme_notlari": notes if notes is not None else [],
                        **(extra or {})}
            db.complete_report(report_id, provider, "model-x", response, overall, summary)
        finally:
            db.close()

    def test_rapor_prints_reports_and_notes(self):
        self.add_done(HOUR_14_LOCAL_MS, notes=[
            {"tur": "eksik_olcum", "metin": "Disk ölçümü yok."},
            {"tur": "yanlis_alarm", "metin": "Alarm şüpheli."}])
        self.add_done(HOUR_14_LOCAL_MS + 3_600_000, provider="gemini", overall="kotu",
                      summary="Uzun kesinti.", notes=[
                          {"tur": "eksik_olcum", "metin": "Disk ölçümü yok."},
                          {"tur": "sinir_onerisi", "metin": "Eşiği yükselt."}])
        db = Database(self.db_file)
        pending = db.create_report(HOUR_14_LOCAL_MS + 7_200_000, "pending", {"anlar": []})
        failed = db.create_report(HOUR_14_LOCAL_MS + 10_800_000, "pending", {"anlar": []})
        db.fail_report(failed, "değerlendirilemedi")
        db.create_report(HOUR_14_LOCAL_MS + 14_400_000, "quiet", None)
        db.close()
        self.assertIsNotNone(pending)

        code, out, err = run_cli("rapor")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("2026-11-20 14:00–15:00", out)
        self.assertIn("Durum: Tamamlandı", out)
        self.assertIn("Cevap veren servis: groq", out)
        self.assertIn("Genel durum: Dikkat", out)
        self.assertIn("Özet: Oyun bağlantısında kopma var.", out)
        self.assertIn("a1", out)
        self.assertIn("katman: oyun", out)            # payload'daki an_id -> katman eşlemesi
        self.assertIn("katman: router", out)          # tek satırlık anlardan
        self.assertIn("sebep: ev ağı", out)
        self.assertIn("güven: yüksek", out)
        self.assertIn("Kanıt: Router gecikmesi de yükseldi.", out)
        self.assertIn("Durum: Bekliyor", out)
        self.assertIn("Durum: Başarısız (değerlendirilemedi)", out)
        self.assertIn("Disk ölçümü yok.", out)         # geliştirme notları da görünür
        self.assertEqual(out.count("== 2026-"), 4)     # quiet gösterilmez
        self.assertLess(out.index("17:00–18:00"), out.index("14:00–15:00"))   # yeniden eskiye

    def test_rapor_shows_unverified_numbers_only_when_present(self):
        self.add_done(HOUR_14_LOCAL_MS, extra={"dogrulanmayan_sayilar": [34, 2.5]})
        _code, out, _err = run_cli("rapor")
        self.assertIn("Doğrulanamayan sayılar: 34, 2.5", out)
        self.assertLess(out.index("Özet:"), out.index("Doğrulanamayan sayılar:"))
        self.add_done(HOUR_14_LOCAL_MS + 3_600_000)
        _code, out, _err = run_cli("rapor", "--son", "1")
        self.assertNotIn("Doğrulanamayan", out)

    def test_rapor_shows_content_warning_only_when_present(self):
        self.add_done(HOUR_14_LOCAL_MS, extra={"icerik_sorunlari": [
            "oyun kapalıyken ana bağlantı anlatılıyor", "içerikte olmayan sayılar: 44"]})
        _code, out, _err = run_cli("rapor")
        self.assertIn("İçerik uyarısı (yapay zekâ metni verilerle çelişiyor): oyun kapalıyken "
                      "ana bağlantı anlatılıyor; içerikte olmayan sayılar: 44", out)
        self.add_done(HOUR_14_LOCAL_MS + 3_600_000)
        _code, out, _err = run_cli("rapor", "--son", "1")
        self.assertNotIn("İçerik uyarısı", out)

    def test_rapor_shows_app_corrections_only_when_present(self):
        self.add_done(HOUR_14_LOCAL_MS, moments=[
            {"an_id": "a1", "sebep": "belirsiz", "guven": "dusuk", "kanit": "Disk meşguldü.",
             "duzeltme": ["aynı anda bilgisayar anı yok", "ikinci açıklama"]}])
        _code, out, _err = run_cli("rapor")
        self.assertIn("    Uygulama düzeltmesi: aynı anda bilgisayar anı yok; ikinci açıklama\n", out)
        self.assertLess(out.index("Kanıt: Disk meşguldü."), out.index("Uygulama düzeltmesi:"))
        self.add_done(HOUR_14_LOCAL_MS + 3_600_000)       # duzeltme alanı olmayan eski cevap
        code, out, err = run_cli("rapor", "--son", "1")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Kanıt: Router gecikmesi de yükseldi.", out)
        self.assertNotIn("Uygulama düzeltmesi", out)

    def test_rapor_son_limits_the_count(self):
        for n in range(4):
            self.add_done(HOUR_14_LOCAL_MS + n * 3_600_000)
        _code, out, _err = run_cli("rapor", "--son", "2")
        self.assertEqual(out.count("== 2026-"), 2)
        self.assertIn("16:00–17:00", out)
        self.assertNotIn("14:00–15:00", out)
        _code, out, _err = run_cli("rapor")
        self.assertEqual(out.count("== 2026-"), 4)
        for bad in ("0", "-1", "abc"):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
                cli.build_parser().parse_args(["rapor", "--son", bad])
            self.assertEqual(caught.exception.code, 2)

    def test_rapor_notlar_groups_by_kind_and_counts_repeats(self):
        for n in range(3):
            self.add_done(HOUR_14_LOCAL_MS + n * 3_600_000, notes=[
                {"tur": "eksik_olcum", "metin": "Disk ölçümü yok."},
                {"tur": "yanlis_alarm", "metin": "Alarm şüpheli."}] + (
                [{"tur": "diger", "metin": "Başka şey."}] if n == 2 else []))
        self.add_done(HOUR_14_LOCAL_MS - 3_600_000, notes=[   # --son 3 dışında kalır
            {"tur": "sinir_onerisi", "metin": "Eski öneri."}])
        code, out, err = run_cli("rapor", "--notlar", "--son", "3")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Eksik ölçüm", out)
        self.assertIn("Disk ölçümü yok. (3 kez)", out)
        self.assertIn("Alarm şüpheli. (3 kez)", out)
        self.assertIn("Başka şey.", out)
        self.assertNotIn("Başka şey. (", out)          # tek geçen sayısız
        self.assertNotIn("Eski öneri.", out)
        self.assertNotIn("Özet:", out)                 # yalnız notlar
        self.assertLess(out.index("Eksik ölçüm"), out.index("Yanlış alarm"))

    def test_rapor_notlar_without_notes(self):
        self.add_done(HOUR_14_LOCAL_MS)
        code, out, _err = run_cli("rapor", "--notlar")
        self.assertEqual(code, 0)
        self.assertIn("geliştirme notu yok", out)

    def test_rapor_empty_db(self):
        for argv in (("rapor",), ("rapor", "--notlar")):
            self.assertEqual(run_cli(*argv), (0, "Henüz değerlendirme raporu yok.\n", ""))

    def test_rapor_missing_db_file_is_empty_and_creates_nothing(self):
        missing = self.tmp / "yok" / "izleyici.db"
        with mock.patch.dict(os.environ, {"AG_IZLEYICI_DB": str(missing)}):
            self.assertEqual(run_cli("rapor"), (0, "Henüz değerlendirme raporu yok.\n", ""))
        self.assertFalse(missing.exists())

    def test_rapor_old_schema_without_report_table_is_empty(self):
        import sqlite3
        old = self.tmp / "eski.db"
        conn = sqlite3.connect(old)
        conn.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        conn.commit()
        conn.close()
        with mock.patch.dict(os.environ, {"AG_IZLEYICI_DB": str(old)}):
            self.assertEqual(run_cli("rapor"), (0, "Henüz değerlendirme raporu yok.\n", ""))

    def test_rapor_opens_the_database_read_only_and_leaves_it_unchanged(self):
        self.add_done(HOUR_14_LOCAL_MS)
        before = self.db_file.read_bytes()
        real_connect = cli.sqlite3.connect
        calls = []

        def spy(*args, **kwargs):
            calls.append((args, kwargs))
            return real_connect(*args, **kwargs)

        with mock.patch.object(cli.sqlite3, "connect", side_effect=spy):
            code, _out, _err = run_cli("rapor")
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 1)
        self.assertIn("mode=ro", calls[0][0][0])
        self.assertTrue(calls[0][1].get("uri"))
        self.assertEqual(self.db_file.read_bytes(), before)

    def test_rapor_works_while_db_open_elsewhere(self):
        self.add_done(HOUR_14_LOCAL_MS)
        running = Database(self.db_file)   # çalışan uygulamanın bağlantısı
        self.addCleanup(running.close)
        running.create_report(HOUR_14_LOCAL_MS + 3_600_000, "pending", {"anlar": []})
        with running.conn:                 # yazma işlemi sürerken de okunabilir (WAL)
            running.conn.execute("UPDATE ai_reports SET updated_ms = updated_ms + 1")
            code, out, err = run_cli("rapor")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("14:00–15:00", out)
        self.assertIn("Durum: Bekliyor", out)

    def test_rapor_strips_control_characters_from_service_text(self):
        self.add_done(HOUR_14_LOCAL_MS, summary="Normal\x1b[31m kırmızı\x07 metin.")
        _code, out, _err = run_cli("rapor")
        self.assertNotIn("\x1b", out)
        self.assertNotIn("\x07", out)
        self.assertIn("Normal", out)

    def test_rapor_tolerates_unexpected_stored_values(self):
        self.add_done(HOUR_14_LOCAL_MS, moments=[
            {"an_id": "a9", "sebep": "yeni_sebep", "guven": "orta", "kanit": "x"}],
            payload_moments=[])
        code, out, _err = run_cli("rapor")
        self.assertEqual(code, 0)
        self.assertIn("katman: bilinmiyor", out)
        self.assertIn("sebep: yeni_sebep", out)

    def test_rapor_is_listed_in_help(self):
        self.assertIn("rapor", cli.build_parser().format_help())


# --- masaüstü kısayol betikleri ----------------------------------------------------

DESKTOP_FILES = ("aion2-ag-izleyici.desktop", "aion2-ag-izleyici-kapat.desktop")


def tree(root: Path) -> set:
    return {str(p.relative_to(root)) for p in root.rglob("*")}


class ScriptTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.desktop = self.home / "Masaüstü"
        self.data = self.tmp / "data"
        self.apps = self.data / "applications"
        self.stubs = self.tmp / "stubs"
        self.stubs.mkdir()
        # Sahte update-desktop-database: çağrılırsa işaret dosyası bırakır ve uygulama klasörüne
        # önbellek dosyaları yazar (gerçek araç gibi). Betikler onu hiç çağırmamalı.
        self.stub_log = self.stubs / "udd-cagrildi"
        self.write_stub("update-desktop-database",
                        f'echo "$@" >> "{self.stub_log}"; echo x > "$1/mimeinfo.cache"; '
                        'echo x > "$1/intent.cache"')

    def write_stub(self, name, body):
        path = self.stubs / name
        path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
        path.chmod(0o755)

    def env(self, **overrides):
        env = {"PATH": f"{self.stubs}:{os.environ['PATH']}", "HOME": str(self.home),
               "XDG_DATA_HOME": str(self.data), "XDG_DESKTOP_DIR": str(self.desktop),
               "LC_ALL": "C.UTF-8"}
        env.update(overrides)
        return {k: v for k, v in env.items() if v is not None}

    def bash(self, script, env=None, cwd=None):
        return subprocess.run(
            ["bash", str(script)], env=env if env is not None else self.env(),
            cwd=cwd or self.tmp, capture_output=True, text=True, timeout=60,
            stdin=subprocess.DEVNULL)

    def copy_project(self, name):
        """scripts/ ve bin/ klasörlerini özel karakterli bir proje klasörüne kopyalar."""
        root = self.tmp / name
        (root / "bin").mkdir(parents=True)
        (root / "scripts").mkdir()
        for rel in ("bin/ag-izleyici", "scripts/install.sh", "scripts/uninstall.sh",
                    "scripts/lib.sh"):
            source = PROJECT_ROOT / rel
            if source.exists():
                (root / rel).write_bytes(source.read_bytes())
        (root / "bin" / "ag-izleyici").chmod(0o644)   # install.sh çalıştırma izni vermeli
        return root


class InstallScriptTest(ScriptTestBase):
    def desktop_text(self, directory, name):
        return (directory / name).read_text(encoding="utf-8")

    def test_install_script_writes_desktop_files(self):
        before = tree(PROJECT_ROOT) - {p for p in tree(PROJECT_ROOT)
                                       if "__pycache__" in p or p.startswith(".git")
                                       or p.startswith(".superpowers")}
        result = self.bash(INSTALL)
        self.assertEqual(result.returncode, 0, result.stderr)
        exec_open = f'Exec="{PROJECT_ROOT}/bin/ag-izleyici"'
        for directory in (self.desktop, self.apps):
            for name in DESKTOP_FILES:
                path = directory / name
                self.assertTrue(path.is_file(), path)
                self.assertTrue(os.access(path, os.X_OK), f"{path} çalıştırılabilir değil")
                self.assertEqual(path.stat().st_mode & 0o100, 0o100)
            main = self.desktop_text(directory, DESKTOP_FILES[0])
            stop = self.desktop_text(directory, DESKTOP_FILES[1])
            self.assertTrue(main.startswith("[Desktop Entry]\n"))
            self.assertIn("\nName=Ağ İzleyici\n", main)
            self.assertIn("\nType=Application\n", main)
            self.assertIn("\nTerminal=false\n", main)
            self.assertIn("\nIcon=network-wired\n", main)
            self.assertIn(f"\n{exec_open} start\n", main)
            self.assertIn("\nName=Ağ İzleyiciyi Kapat\n", stop)
            self.assertIn("\nType=Application\n", stop)
            self.assertIn("\nTerminal=false\n", stop)
            self.assertIn("\nIcon=process-stop\n", stop)
            self.assertIn(f"\n{exec_open} stop\n", stop)
        # Yalnızca beklenen dört dosya (ve klasörleri) var: geçici ağacın dışına/içine fazlası yazılmadı.
        files = {str(p.relative_to(self.tmp)) for p in self.tmp.rglob("*") if p.is_file()
                 and "stubs" not in p.parts and p.name != "stub.log"}
        self.assertEqual(files, {f"home/Masaüstü/{n}" for n in DESKTOP_FILES}
                         | {f"data/applications/{n}" for n in DESKTOP_FILES})
        self.assertFalse(self.stub_log.exists(), "update-desktop-database çağrılmamalı")
        self.assertEqual(sorted(p.name for p in self.apps.iterdir()), sorted(DESKTOP_FILES))
        after = tree(PROJECT_ROOT) - {p for p in tree(PROJECT_ROOT)
                                      if "__pycache__" in p or p.startswith(".git")
                                      or p.startswith(".superpowers")}
        self.assertEqual(before, after, "proje klasörüne dosya eklenmemeli")
        self.assertIn("Ağ İzleyici", result.stdout)
        self.assertIn(str(self.apps), result.stdout)

    def test_install_makes_launcher_executable(self):
        root = self.copy_project("Proje")
        result = self.bash(root / "scripts" / "install.sh")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(os.access(root / "bin" / "ag-izleyici", os.X_OK))

    def test_install_is_idempotent(self):
        first = self.bash(INSTALL)
        snapshot = {p: p.read_bytes() for p in self.tmp.rglob("*.desktop")}
        modes = {p: p.stat().st_mode for p in snapshot}
        second = self.bash(INSTALL)
        self.assertEqual((first.returncode, second.returncode), (0, 0), second.stderr)
        self.assertEqual({p: p.read_bytes() for p in self.tmp.rglob("*.desktop")}, snapshot)
        self.assertEqual({p: p.stat().st_mode for p in snapshot}, modes)
        self.assertEqual(len(snapshot), 4)

    def test_install_resolves_project_from_script_location_not_cwd(self):
        other_cwd = self.tmp / "baska yer"
        other_cwd.mkdir()
        link = self.tmp / "kisayol-install.sh"
        link.symlink_to(INSTALL)   # sembolik bağ üzerinden de gerçek konum bulunur
        result = self.bash(link, cwd=other_cwd)
        self.assertEqual(result.returncode, 0, result.stderr)
        text = self.desktop_text(self.desktop, DESKTOP_FILES[0])
        self.assertIn(f'Exec="{PROJECT_ROOT}/bin/ag-izleyici" start', text)

    def test_install_escapes_special_characters_in_exec(self):
        root = self.copy_project('P r%o$j"e\\ü')
        result = self.bash(root / "scripts" / "install.sh")
        self.assertEqual(result.returncode, 0, result.stderr)
        # Desktop Entry: % -> %%, " ve $ -> \" \$, \ -> dört ters bölü.
        escaped = f'{self.tmp}/P r%%o\\$j\\"e\\\\\\\\ü/bin/ag-izleyici'
        for name, verb in zip(DESKTOP_FILES, ("start", "stop")):
            text = self.desktop_text(self.desktop, name)
            self.assertIn(f'\nExec="{escaped}" {verb}\n', text)

    def test_install_without_xdg_desktop_dir_uses_xdg_user_dir(self):
        self.write_stub("xdg-user-dir", f'echo "{self.home}/Masaüstü"')
        result = self.bash(INSTALL, env=self.env(XDG_DESKTOP_DIR=None))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.desktop / DESKTOP_FILES[0]).is_file())

    def test_install_falls_back_to_home_desktop_only_if_it_exists(self):
        self.write_stub("xdg-user-dir", f'echo "{self.home}"')   # ayarsızken HOME döner
        (self.home / "Desktop").mkdir()
        result = self.bash(INSTALL, env=self.env(XDG_DESKTOP_DIR=None))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.home / "Desktop" / DESKTOP_FILES[0]).is_file())
        self.assertFalse((self.home / DESKTOP_FILES[0]).exists())

    def test_install_skips_desktop_copy_when_no_desktop_folder(self):
        self.write_stub("xdg-user-dir", "exit 1")
        result = self.bash(INSTALL, env=self.env(XDG_DESKTOP_DIR=None))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.home / "Desktop").exists())
        self.assertFalse((self.home / "Masaüstü").exists())
        for name in DESKTOP_FILES:
            self.assertTrue((self.apps / name).is_file())
        self.assertIn("masaüstü", result.stdout.lower())   # atlandığı söylenir
        desktop_files = [p for p in self.home.rglob("*.desktop")]
        self.assertEqual(desktop_files, [])

    def test_install_uses_default_data_home_when_xdg_data_home_unset(self):
        result = self.bash(INSTALL, env=self.env(XDG_DATA_HOME=None))
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in DESKTOP_FILES:
            self.assertTrue((self.home / ".local/share/applications" / name).is_file())

    def test_scripts_never_call_update_desktop_database(self):
        self.assertEqual(self.bash(INSTALL).returncode, 0)
        self.assertEqual(self.bash(UNINSTALL).returncode, 0)
        self.assertFalse(self.stub_log.exists())
        self.assertEqual(list(self.apps.iterdir()), [])   # önbellek dosyası da oluşmadı
        for script in (INSTALL, UNINSTALL):
            self.assertNotIn("update-desktop-database", script.read_text(encoding="utf-8"))

    def test_relative_xdg_desktop_dir_is_ignored_with_a_note(self):
        cwd = self.tmp / "cwd"
        cwd.mkdir()
        self.write_stub("xdg-user-dir", "exit 1")
        result = self.bash(INSTALL, env=self.env(XDG_DESKTOP_DIR="goreli/masaustu"), cwd=cwd)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(list(cwd.rglob("*")), [])   # çalışma klasörüne hiçbir şey yazılmadı
        self.assertIn("XDG_DESKTOP_DIR", result.stdout)
        self.assertIn("yok sayıldı", result.stdout)
        for name in DESKTOP_FILES:
            self.assertTrue((self.apps / name).is_file())

    def test_xdg_desktop_dir_equal_to_home_is_ignored_and_falls_back(self):
        self.write_stub("xdg-user-dir", f'echo "{self.home}/Masaüstü"')
        for value in (str(self.home), str(self.home) + "/"):
            with self.subTest(value=value):
                result = self.bash(INSTALL, env=self.env(XDG_DESKTOP_DIR=value))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(list(self.home.glob("*.desktop")), [])   # HOME'a yazılmadı
                self.assertIn("yok sayıldı", result.stdout)
                self.assertTrue((self.home / "Masaüstü" / DESKTOP_FILES[0]).is_file())

    def test_uninstall_ignores_invalid_xdg_desktop_dir_too(self):
        victim = self.home / DESKTOP_FILES[0]
        victim.write_text("dokunma", encoding="utf-8")   # HOME'da aynı adlı dosya silinmemeli
        self.write_stub("xdg-user-dir", "exit 1")
        result = self.bash(UNINSTALL, env=self.env(XDG_DESKTOP_DIR=str(self.home)))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(victim.read_text(encoding="utf-8"), "dokunma")

    def test_scripts_use_strict_mode_and_no_sudo(self):
        for script in (INSTALL, UNINSTALL, PROJECT_ROOT / "scripts" / "lib.sh"):
            text = script.read_text(encoding="utf-8")
            self.assertNotIn("sudo", text, script)
        for script in (INSTALL, UNINSTALL):
            self.assertIn("set -euo pipefail", script.read_text(encoding="utf-8"), script)


class UninstallScriptTest(ScriptTestBase):
    def test_uninstall_removes_only_the_four_files_and_keeps_database(self):
        self.assertEqual(self.bash(INSTALL).returncode, 0)
        db = self.data / "aion2-ag-izleyici" / "izleyici.db"
        db.parent.mkdir(parents=True)
        db.write_bytes(b"veritabani")
        unrelated = [self.desktop / "notlarim.txt", self.apps / "baska.desktop",
                     self.desktop / "aion2-ag-izleyici.desktop.bak"]
        for path in unrelated:
            path.write_text("dokunma", encoding="utf-8")
        result = self.bash(UNINSTALL)
        self.assertEqual(result.returncode, 0, result.stderr)
        for directory in (self.desktop, self.apps):
            for name in DESKTOP_FILES:
                self.assertFalse((directory / name).exists(), directory / name)
        for path in unrelated:
            self.assertEqual(path.read_text(encoding="utf-8"), "dokunma")
        self.assertEqual(db.read_bytes(), b"veritabani")
        self.assertIn(str(db), result.stdout)   # veritabanının yeri ekrana yazılır
        files = {str(p.relative_to(self.tmp)) for p in self.tmp.rglob("*")
                 if p.is_file() and "stubs" not in p.parts and p.name != "stub.log"}
        self.assertEqual(files, {"home/Masaüstü/notlarim.txt", "home/Masaüstü/"
                                 "aion2-ag-izleyici.desktop.bak",
                                 "data/applications/baska.desktop",
                                 "data/aion2-ag-izleyici/izleyici.db"})

    def test_uninstall_is_idempotent_when_nothing_is_installed(self):
        first = self.bash(UNINSTALL)
        second = self.bash(UNINSTALL)
        self.assertEqual((first.returncode, second.returncode), (0, 0), second.stderr)
        self.assertEqual(list(self.tmp.rglob("*.desktop")), [])

    def test_uninstall_without_desktop_folder_still_cleans_applications(self):
        self.write_stub("xdg-user-dir", "exit 1")
        env = self.env(XDG_DESKTOP_DIR=None)
        self.assertEqual(self.bash(INSTALL, env=env).returncode, 0)
        result = self.bash(UNINSTALL, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(list(self.tmp.rglob("*.desktop")), [])

    def test_uninstall_does_not_follow_symlinks_or_remove_directories(self):
        self.apps.mkdir(parents=True)
        victim = self.tmp / "hedef.txt"
        victim.write_text("kalmali", encoding="utf-8")
        (self.apps / DESKTOP_FILES[0]).symlink_to(victim)   # bağın kendisi silinir, hedef kalır
        (self.apps / DESKTOP_FILES[1]).mkdir()               # klasör silinmez
        result = self.bash(UNINSTALL)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(victim.read_text(encoding="utf-8"), "kalmali")
        self.assertTrue((self.apps / DESKTOP_FILES[1]).is_dir())


class ReadmeTest(unittest.TestCase):
    """README, kodun gerçek davranışıyla tutarlı kalsın diye değişmez kısımlarını denetler."""

    @classmethod
    def setUpClass(cls):
        cls.text = (PROJECT_ROOT / "README.tr.md").read_text(encoding="utf-8")

    def test_sections_in_order(self):
        headings = [line[3:] for line in self.text.splitlines() if line.startswith("## ")]
        self.assertEqual(headings, [
            "Ne işe yarar", "Kurulum", "Açma", "Kapama", "Açılışta otomatik başlatma",
            "Ölçmeyi duraklatma",
            "Ekranda ne görürüm", "Yapay zekâ değerlendirmesi", "Paket kaydı (isteğe bağlı)",
            "Kayıtlar nerede",
            "Disk kullanımı", "Uygulama neye dokunmaz", "Bilinen sınırlar", "Kaldırma"])

    def test_udp_sentence_is_the_one_from_the_discovery_document(self):
        doc = (PROJECT_ROOT / "docs" / "kesif" / "udp-kesif.md").read_text(encoding="utf-8")
        marker = 'README "Bilinen sınırlar" cümlesi (Görev 11\'de kullanılır): "'
        sentence = doc.split(marker, 1)[1].split('"\n', 1)[0]
        self.assertIn(sentence, self.text)

    def test_log_files_are_named_accurately(self):
        self.assertIn("`izleyici-baslatma.log`", self.text)
        self.assertIn("`izleyici.log`", self.text)
        self.assertEqual(cli.STARTUP_LOG_NAME, "izleyici-baslatma.log")
        self.assertEqual(cli.LOG_FILE_NAME, "izleyici.log")
        self.assertNotIn("Ayrıntılar günlük dosyasındadır", self.text)   # eski, yanlış cümle

    def test_technical_terms_are_explained_in_plain_language(self):
        for phrase in (
                "port (bilgisayarın bir programa ayırdığı numaralı kapı)",
                "DNS (site adlarını sayılara çeviren sistem)",
                "CSV (Excel veya LibreOffice'te açılan basit tablo dosyası)",
                "gecikme (verinin gidip gelmesi için geçen süre)",
                "titreme (gecikmenin dalgalanması)",
                "paket kaybı (yolda kaybolan veri parçaları)",
                "WARP (Cloudflare'in bağlantı hizmeti)",
                "ping, karşıya küçük bir mesaj gönderip yanıt süresini ölçme yöntemidir",
                "TCP ve UDP, bilgisayarların veri alışverişinde kullandığı iki ayrı yöntemdir",
                "günlük dosyası (uygulamanın tuttuğu not defteri)",
        ):
            self.assertIn(phrase, self.text)

    def test_facts_match_the_code(self):
        self.assertIn(f"http://127.0.0.1:{cli.DEFAULT_PORT}", self.text)
        index = (PROJECT_ROOT / "aion2_ag_izleyici" / "static" / "index.html").read_text(
            encoding="utf-8")
        for label in ("Durdur", "Başlat", "Uygulamayı kapat", "Ayarlar"):
            self.assertIn(label, self.text)
            if label != "Durdur":   # "Durdur" arayüzde app.js'te belirir
                self.assertIn(f">{label}<", index)
        self.assertIn("Durdur", (PROJECT_ROOT / "aion2_ag_izleyici" / "static" / "app.js"
                                 ).read_text(encoding="utf-8"))
        for path in ("scripts/install.sh", "scripts/uninstall.sh", "docs/veritabani.md",
                     "bin/ag-izleyici"):
            self.assertIn(path, self.text)
            self.assertTrue((PROJECT_ROOT / path).is_file(), path)
        self.assertIn("~/.local/share/aion2-ag-izleyici/izleyici.db", self.text)
        self.assertIn("~/.local/state/aion2-ag-izleyici/", self.text)

    def ai_section(self):
        start = self.text.index("## Yapay zekâ değerlendirmesi")
        return self.text[start:self.text.index("\n## ", start + 1)]

    def test_ai_section_matches_the_code(self):
        from aion2_ag_izleyici import ai_client, reporter
        section = self.ai_section()
        for phrase in ("isteğe bağlıdır ve kapalı başlar", "console.groq.com", "openrouter.ai",
                       "aistudio.google.com", "chmod 600 ~/.config/aion2-ag-izleyici/ai.json",
                       "~/.config/aion2-ag-izleyici/ai.json", "bin/ag-izleyici rapor",
                       "bin/ag-izleyici rapor --son 10", "bin/ag-izleyici rapor --notlar",
                       "Kotalar ve model adları sık değişir", "maskeleme", "yaklaşık 2 dakika",
                       "son 24 saatin", "yeşilse", "sarıysa", "kırmızıysa",
                       "API anahtarların (servislere girişte kullanılan gizli şifre)",
                       "kota (servisin ücretsiz sunduğu kullanım sınırı)"):
            self.assertIn(phrase, section)
        self.assertEqual(reporter.REPORT_DELAY_S, 120)
        self.assertEqual(reporter.PENDING_MAX_AGE_MS, 24 * 3600 * 1000)
        self.assertEqual(cli.AI_CONFIG_NAME, "ai.json")
        # örnekteki servis listesi gerçekten okunabilen bir ai.json'dur
        import re
        import tempfile
        block = re.search(r"```json\n(.*?)```", section, re.S).group(1)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ai.json"
            path.write_text(block.replace('"api_key": ""', '"api_key": "x"'), encoding="utf-8")
            path.chmod(0o600)
            loaded = ai_client.load_providers(path)
        names = [p.name for p in loaded]
        self.assertEqual(names, [d["name"] for d in ai_client.DEFAULT_PROVIDERS])
        self.assertEqual([p.max_input_tokens for p in loaded],
                         [d.get("max_input_tokens") for d in ai_client.DEFAULT_PROVIDERS])
        # kutudaki metinler arayüzdekilerle aynı
        app_js = (PROJECT_ROOT / "aion2_ag_izleyici" / "static" / "app.js").read_text(encoding="utf-8")
        for box_text in ("Değerlendirme kapalı — API anahtarı eklenmemiş.",
                         "Henüz değerlendirme yok.",
                         "Değerlendirme bekliyor (servislere ulaşılamadı)."):
            self.assertIn(box_text, section)
            self.assertIn(box_text, app_js)
        self.assertIn("Henüz değerlendirme raporu yok.", section)
        self.assertEqual(cli.NO_REPORTS_TEXT, "Henüz değerlendirme raporu yok.")

    def test_disk_section_numbers_come_from_the_documented_calculation(self):
        import re
        doc = (PROJECT_ROOT / "docs" / "veritabani.md").read_text(encoding="utf-8")
        script = re.search(r"```python\n(.*?)```", doc[doc.index("## Disk kullanımı tahmini"):],
                           re.S).group(1)
        result = subprocess.run([sys.executable, "-I", "-c", script], cwd=PROJECT_ROOT,
                                capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = re.findall(r"oyun günde (\d+) saat .*Faz 1 (\d+) MB, Faz 2 eki (\d+) MB, "
                          r"toplam (\d+) MB", result.stdout)
        self.assertEqual([r[0] for r in rows], ["24", "4"], result.stdout)
        start = self.text.index("## Disk kullanımı")
        section = self.text[start:self.text.index("\n## ", start + 1)]
        for row, label in zip(rows, ("günde 24 saat", "günde 4 saat")):
            line = next(l for l in section.splitlines() if f"Oyun {label}" in l)
            self.assertEqual(re.findall(r"yaklaşık (\d+) MB", line), list(row[1:]), line)
        self.assertIn("20 dosya × 10 MB = 200 MB", section)
        self.assertIn("en çok 300 MB ve 7 gün", section)
        self.assertIn("1 GB", section)

    def test_port_busy_sentence_does_not_promise_a_log(self):
        # `start` ile port başka programa aitse yalnızca bildirim/stderr olur; günlüğe yazılmaz.
        self.assertIn("Port başka bir programa aitse bildirim ve terminal mesajı dışında "
                      "hiçbir günlük dosyasına bir şey yazılmaz", self.text)
        self.assertNotIn("Ayrıntılar günlük dosyalarındadır:", self.text)

    def test_events_csv_address_column_is_documented(self):
        self.assertIn("`adres` sütunu", self.text)
        header = web._EVENT_HEADER
        self.assertEqual(header[3], "adres")
        self.assertEqual(header[2], "hedef")

    def autostart_section(self):
        start = self.text.index("## Açılışta otomatik başlatma")
        end = self.text.index("\n## ", start + 1)
        return self.text[start:end]

    def test_autostart_section_matches_the_code(self):
        from aion2_ag_izleyici import autostart
        section = self.autostart_section()
        index = (PROJECT_ROOT / "aion2_ag_izleyici" / "static" / "index.html").read_text(
            encoding="utf-8")
        label = "Bilgisayara girişte Ağ İzleyici kendiliğinden başlasın"
        self.assertIn(label, index)
        self.assertIn(f"**Ayarlar** → **Açılış**", section)
        self.assertIn(f"\"{label}\"", section)
        for command in ("bash scripts/enable-autostart.sh", "bash scripts/disable-autostart.sh",
                        "bin/ag-izleyici autostart status"):
            self.assertIn(command, section)
        self.assertTrue((PROJECT_ROOT / "scripts" / "enable-autostart.sh").is_file())
        self.assertTrue((PROJECT_ROOT / "scripts" / "disable-autostart.sh").is_file())
        self.assertEqual(autostart.UNIT_NAME, "aion2-ag-izleyici.service")
        self.assertIn("`~/.config/systemd/user/aion2-ag-izleyici.service`", section)
        unit = autostart.render_unit(PROJECT_ROOT)
        self.assertIn("run --no-browser", unit)          # "tarayıcı kendiliğinden açılmaz"
        self.assertIn("Restart=on-failure", unit)        # hatayla durursa yeniden açılır
        self.assertIn("RestartSec=10", unit)             # 10 saniye sonra
        self.assertIn("StartLimitIntervalSec=300", unit)  # 5 dakikada
        self.assertIn("StartLimitBurst=5", unit)          # en çok 5 deneme
        self.assertNotIn("--now", Path(autostart.__file__).read_text(encoding="utf-8"))
        for phrase in (
                "systemd (Linux'un arka plan programlarını başlatıp yöneten bölümü)",
                "yönetici şifresi istemez",
                "çalışan uygulamayı durdurmaz",
                "10 saniye sonra",
                "en çok 5 dakikada 5 kez",
                "bir sonraki girişte sistem yeniden dener",
                "Sistemin giriş sırasında kendisinin başlattığı kopya",
                "Masaüstü simgesiyle açtığın kopya",
                "`default.target.wants`",
                "`~/.local/state/aion2-ag-izleyici/izleyici.log`",
                "Bu bilgisayarda otomatik başlatma kullanılamıyor (systemd bulunamadı).",
        ):
            self.assertIn(phrase, section)

    def test_removal_section_warns_about_autostart(self):
        removal = self.text[self.text.index("## Kaldırma"):]
        self.assertIn("scripts/disable-autostart.sh", removal)
        self.assertIn("en çok 5 kez", removal)
        self.assertNotIn("her girişte başlatmaya çalışır", self.text)

    def test_autostart_section_does_not_claim_a_single_file(self):
        self.assertNotIn("tek bir dosya", self.autostart_section())


class DatabaseDocTest(unittest.TestCase):
    """docs/veritabani.md kodla çelişmesin."""

    @classmethod
    def setUpClass(cls):
        cls.text = (PROJECT_ROOT / "docs" / "veritabani.md").read_text(encoding="utf-8")

    def test_example_query_2_groups_by_address_too(self):
        self.assertIn("GROUP BY target_name, host, port, warp", self.text)
        self.assertNotIn("GROUP BY target_name, warp", self.text)

    def test_retention_sentence_is_truthful(self):
        self.assertNotIn("bu sürelerden eski kayıt bulunmaz", self.text)
        self.assertIn("saatte bir", self.text)
        self.assertIn("uygulama kapalıyken temizlik yapılmaz", self.text)

    def test_purge_sentence_matches_the_code(self):
        # _last_purge_s start()'ta sıfırlanmaz: Durdur->Başlat temizliği yeniden tetiklemez.
        self.assertNotIn("ölçümün her başlangıcındaki", self.text)
        self.assertIn("uygulama açıldıktan sonraki ilk turda", self.text)
        self.assertIn("Durdur ile Başlat arasında", self.text)

    def test_idle_sentence_distinguishes_main_connection(self):
        self.assertIn("ana bağlantıda ise", self.text)

    def test_rate_limit_sentence_matches_the_code(self):
        from aion2_ag_izleyici import monitor
        self.assertEqual(monitor.ACTIVE_MIN_INTERVAL_S, 2.0)
        self.assertEqual(monitor.PURGE_EVERY_S, 3600)
        self.assertIn("en çok 2 saniyede bir", self.text)
        self.assertIn("ölçüm aralığı 1 saniyeyse", self.text)

    def test_events_documentation_mentions_merge_and_deleted_target(self):
        from aion2_ag_izleyici import events
        self.assertEqual(events.MERGE_GAP_MS, 10_000)
        self.assertIn("10 saniye", self.text)
        self.assertIn("Silinen hedef:", self.text)
        self.assertIn("en az 5 örnek", self.text)   # kayıp kademesi (MIN_LOSS_SAMPLES)
        from aion2_ag_izleyici import monitor
        self.assertEqual(monitor.MIN_LOSS_SAMPLES, 5)
        self.assertIn("en az 3 veri parçası", self.text)   # MIN_EVAL_SEGS
        self.assertEqual(monitor.MIN_EVAL_SEGS, 3)

    # --- Görev 13: tanı günlüğü ve geçiş süresi belgesi koda uysun --------------------

    def _doc_schema_connection(self):
        import re
        import sqlite3
        block = re.search(r"```sql\nCREATE TABLE targets.*?```", self.text, re.S).group(0)
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.executescript(block.strip("`").removeprefix("sql\n"))
        return conn

    def test_documented_schema_equals_real_schema(self):
        import tempfile
        from pathlib import Path
        from aion2_ag_izleyici.db import SCHEMA_VERSION, Database
        self.assertEqual(SCHEMA_VERSION, 4)
        self.assertIn("şu an `4`", self.text)
        doc = self._doc_schema_connection()
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "izleyici.db")
            try:
                query = ("SELECT type, name FROM sqlite_master "
                         "WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name")
                self.assertEqual(doc.execute(query).fetchall(), db.conn.execute(query).fetchall())
                for relation in ("diagnostics", "v_diagnostics", "game_flow", "host_samples",
                                 "alerts", "v_alerts", "route_traces", "route_hops",
                                 "v_route_hops", "ai_reports", "v_ai_reports", "ai_attempts",
                                 "pcap_snapshots"):
                    self.assertEqual(
                        doc.execute(f"PRAGMA table_info({relation})").fetchall(),
                        db.conn.execute(f"PRAGMA table_info({relation})").fetchall(), relation)
            finally:
                db.close()

    def test_documented_diagnostic_thresholds_match_the_code(self):
        from aion2_ag_izleyici import diagnosis, monitor
        self.assertEqual((diagnosis.STALL_RTT_MS, diagnosis.OPEN_AFTER_TICKS,
                          diagnosis.CLOSE_AFTER_TICKS), (1000.0, 3, 3))
        self.assertEqual(monitor.MAIN_GRACE_S, 15)
        self.assertEqual(diagnosis.REFERENCE_MAX_AGE_MS, 30_000)
        self.assertEqual(set(diagnosis.SINKHOLE_IPS), {"195.175.254.2"})
        for text in ("rtt_ms >= 1000", "ardışık **3 ölçümdür**", "**3 tur art arda**",
                     "ardışık **3 turdur**", "195.175.254.2", "30 saniyeye", "ilk 15 saniyesi",
                     "game_main_port", "izleyici.db.v1-yedek", ".v1-yedek.2", "4096 bayt",
                     "`v_diagnostics`", "### `diagnostics`", "tier = 'unknown'"):
            self.assertIn(text, self.text)
        for code in (diagnosis.CODE_TCP_STALL, diagnosis.CODE_DNS_SINKHOLE,
                     diagnosis.CODE_LAN_DOWN, diagnosis.CODE_MAIN_RECONNECT):
            self.assertIn(f"`{code}`", self.text)

    def test_documented_summaries_and_evidence_keys_match_real_rows(self):
        import json
        import tempfile
        from pathlib import Path
        from aion2_ag_izleyici.db import Database
        from aion2_ag_izleyici.diagnosis import DiagnosisTracker, ProbeView, TickView

        def probe(i, name, host, ok=True, rtt=10.0):
            return ProbeView(i, name, host, ok, rtt if ok else None)

        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "izleyici.db")
            try:
                tracker = DiagnosisTracker(db)
                dns = (probe(2, "DNS", "1.1.1.1"),)
                for n in range(3):
                    tracker.observe(TickView(1000 + n, "connected", probe(1, "Router", "192.168.1.1", False),
                                             (), dns, {"a.example": "195.175.254.2"}))
                for n in range(3):
                    tracker.observe(TickView(5000 + n, "connected", probe(1, "Router", "192.168.1.1"),
                                             (probe(3, "Discord", "gateway.discord.gg", True, 3000.0),),
                                             dns, {}))
                tracker.main_reconnect_start("k", 9000, "connected", "a:1", "b:1", 100.0, 15)
                tracker.main_reconnect_end("k", 9100, 5.0)
                rows = {r["code"]: r for r in db.diagnostics_between(0, 10**13)}
            finally:
                db.close()
        self.assertEqual(set(rows), {"tcp_stall_udp_ok", "dns_sinkhole", "lan_down",
                                     "main_reconnect"})
        templates = {
            "tcp_stall_udp_ok": "TCP bağlantıları takılıyor ama router ve UDP DNS normal "
                                "(WARP durumu: <durum>).",
            "lan_down": "Router art arda 3 turdur yanıt vermiyor (WARP durumu: <durum>).",
            "dns_sinkhole": "Ad çözümü engelleme sayfası adresine yönleniyor: <ad> → <adres>.",
            "main_reconnect": "Ana bağlantı değişti (<eski adres> → <yeni adres>); "
                              "ilk 15 sn değerlendirilmedi.",
        }
        for code, template in templates.items():
            self.assertIn(template, self.text, code)
        self.assertEqual(rows["tcp_stall_udp_ok"]["summary"], templates["tcp_stall_udp_ok"]
                         .replace("<durum>", "Bağlı"))
        self.assertEqual(rows["lan_down"]["summary"], templates["lan_down"].replace("<durum>", "Bağlı"))
        self.assertEqual(rows["dns_sinkhole"]["summary"], templates["dns_sinkhole"]
                         .replace("<ad>", "a.example").replace("<adres>", "195.175.254.2"))
        self.assertEqual(rows["main_reconnect"]["summary"], templates["main_reconnect"]
                         .replace("<eski adres>", "a:1").replace("<yeni adres>", "b:1"))

        def keys(value):
            found = set()
            if isinstance(value, dict):
                for k, v in value.items():
                    found.add(k)
                    found |= keys(v)
            elif isinstance(value, list):
                for v in value:
                    found |= keys(v)
            return found

        for code, row in rows.items():
            for key in keys(json.loads(row["evidence"])):
                self.assertIn(f"`{key}`", self.text, (code, key))


if __name__ == "__main__":
    unittest.main()
