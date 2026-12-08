"""Paket kaydı servisini uygulamayla eşleme: gerçek systemctl hiç çağrılmaz."""
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aion2_ag_izleyici import __main__ as cli
from aion2_ag_izleyici import pcap_service as ps
from aion2_ag_izleyici.web import DEFAULT_PORT

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class FakeSystemctl:
    def __init__(self, active=False, start_ok=True):
        self.active, self.start_ok, self.commands = active, start_ok, []

    def __call__(self, command, **kwargs):
        self.commands.append(command)
        verb = command[-2]
        code = 0
        if verb == "is-active":
            code = 0 if self.active else 3
        elif verb == "start":
            if self.start_ok:
                self.active = True
            else:
                code = 1
        elif verb == "stop":
            self.active = False
        return subprocess.CompletedProcess(command, code, "", "")

    def verbs(self):
        return [c[-2] for c in self.commands if c[-2] != "is-active"]


class ScriptedStop:
    """`follow` için durdurma olayı: her beklemede saati ilerletir ve sıradaki adımı uygular."""

    def __init__(self, steps):
        self.steps, self.now, self._set = list(steps), 0.0, False

    def is_set(self):
        return self._set

    def wait(self, timeout):
        if not self.steps:
            self._set = True
            return
        seconds, action = self.steps.pop(0)
        self.now += seconds
        if action:
            action()


class ServiceCommandTest(unittest.TestCase):
    def test_start_and_stop_never_ask_for_a_password(self):
        fake = FakeSystemctl()
        service = ps.PcapService(runner=fake)
        self.assertTrue(service.start())
        self.assertTrue(service.stop())
        for verb in ("start", "stop"):
            self.assertIn(["systemctl", "--no-ask-password", verb, ps.UNIT_NAME], fake.commands)

    def test_stop_is_sent_even_when_the_service_does_not_look_active(self):
        # Yeniden başlamayı bekleyen ("activating") birim aktif görünmez ama biraz sonra açılır.
        fake = FakeSystemctl(active=False)
        self.assertTrue(ps.PcapService(runner=fake).stop())
        self.assertEqual(fake.commands,
                         [["systemctl", "--no-ask-password", "stop", ps.UNIT_NAME]])

    def test_missing_or_hanging_systemctl_is_not_an_error(self):
        for error in (FileNotFoundError(), subprocess.TimeoutExpired("systemctl", 5)):
            service = ps.PcapService(runner=mock.Mock(side_effect=error))
            self.assertFalse(service.start())
            self.assertFalse(service.is_active())
            self.assertFalse(service.stop())

    def test_every_command_has_a_timeout(self):
        runner = mock.Mock(return_value=subprocess.CompletedProcess([], 0, "", ""))
        ps.PcapService(runner=runner).start()
        self.assertEqual(runner.call_args.kwargs["timeout"], 5)

    def test_installed_means_the_unit_file_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ps.UNIT_NAME
            self.assertFalse(ps.PcapService(unit_file=path).installed())
            path.write_text("x", encoding="utf-8")
            self.assertTrue(ps.PcapService(unit_file=path).installed())


class FollowTest(unittest.TestCase):
    def run_follow(self, fake, wanted, steps):
        stop = ScriptedStop(steps)
        ps.follow(ps.PcapService(runner=fake), lambda: wanted[0], stop, clock=lambda: stop.now)

    def test_follows_measuring_and_stops_on_exit(self):
        fake, wanted = FakeSystemctl(), [True]
        self.run_follow(fake, wanted, [
            (1, lambda: wanted.__setitem__(0, False)),   # Durdur
            (1, lambda: wanted.__setitem__(0, True)),    # Başlat
            (1, None),
        ])
        self.assertEqual(fake.verbs(), ["start", "stop", "start", "stop"])

    def test_pause_and_exit_stop_a_service_that_is_waiting_to_restart(self):
        fake, wanted = FakeSystemctl(), [True]

        def crash_then_pause():
            fake.active = False
            wanted[0] = False

        self.run_follow(fake, wanted, [(1, crash_then_pause), (1, None)])
        self.assertEqual(fake.verbs(), ["start", "stop", "stop"])

    def test_leftover_service_is_stopped_when_not_measuring(self):
        fake = FakeSystemctl(active=True)
        self.run_follow(fake, [False], [(1, None)])
        self.assertEqual(fake.verbs(), ["stop", "stop"])

    def test_externally_stopped_service_comes_back_within_check_interval(self):
        fake = FakeSystemctl()
        self.run_follow(fake, [True], [
            (1, lambda: setattr(fake, "active", False)),
            (ps.CHECK_EVERY_S, None),
        ])
        self.assertEqual(fake.verbs(), ["start", "start", "stop"])

    def test_failed_start_waits_and_is_logged_once(self):
        fake = FakeSystemctl(start_ok=False)
        with self.assertLogs("aion2_ag_izleyici", "WARNING") as logs:
            self.run_follow(fake, [True], [
                (ps.CHECK_EVERY_S, None),     # henüz yeniden denenmez
                (ps.RETRY_AFTER_S, None),     # yeniden denenir
                (1, None),
            ])
        self.assertEqual(fake.verbs(), ["start", "start", "stop"])
        self.assertEqual(len(logs.records), 1)


class GuardTest(unittest.TestCase):
    def test_guard_stops_the_service_when_the_stream_ends(self):
        fake = FakeSystemctl(active=True)
        with mock.patch.object(ps.signal, "signal"):
            ps.guard_main(io.BytesIO(b""), ps.PcapService(runner=fake))
        self.assertEqual(fake.verbs(), ["stop"])

    def test_guard_process_outlives_sigterm_and_acts_when_the_pipe_closes(self):
        # Gerçek alt süreç, sahte servisle: stop çağrıldığında işaret dosyası yazılır.
        code = (
            "import sys, pathlib\n"
            "from aion2_ag_izleyici import pcap_service as ps\n"
            "class S:\n"
            "    def stop(self): pathlib.Path(sys.argv[1]).write_text('durdu')\n"
            "ps.ignore_stop_signals()\n"
            "print('hazir', flush=True)\n"
            "ps.guard_main(sys.stdin.buffer, S())\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            mark = Path(tmp) / "isaret"
            proc = subprocess.Popen([sys.executable, "-c", code, str(mark)], cwd=PROJECT_ROOT,
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            try:
                self.assertEqual(proc.stdout.readline().strip(), b"hazir")
                proc.terminate()
                self.assertFalse(mark.exists())
                ps.close_guard(proc)
                self.assertEqual(proc.returncode, 0)
                self.assertEqual(mark.read_text(), "durdu")
            finally:
                proc.stdout.close()
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()

    def test_spawn_guard_runs_the_module_in_its_own_session(self):
        with mock.patch.object(ps.subprocess, "Popen") as popen:
            ps.spawn_guard()
        self.assertEqual(popen.call_args.args[0],
                         [sys.executable, "-m", "aion2_ag_izleyici.pcap_service"])
        self.assertTrue(popen.call_args.kwargs["start_new_session"])
        self.assertEqual(popen.call_args.kwargs["stdin"], subprocess.PIPE)


class CaptureControlWiringTest(unittest.TestCase):
    def wire(self, port, installed=True):
        app, spawn = mock.Mock(), mock.Mock()
        service = mock.Mock()
        service.installed.return_value = installed
        cli.start_capture_control(app, mock.Mock(), port, service=service, spawn=spawn)
        return app, spawn

    def test_default_port_starts_the_follower_and_the_guard(self):
        app, spawn = self.wire(DEFAULT_PORT)
        spawn.assert_called_once_with()
        self.assertEqual(app.start_background.call_args.args[0], "ag-izleyici-paket-servisi")

    def test_other_port_or_not_installed_does_nothing(self):
        for app, spawn in (self.wire(DEFAULT_PORT + 1), self.wire(DEFAULT_PORT, installed=False)):
            spawn.assert_not_called()
            app.start_background.assert_not_called()

    def test_guard_failure_leaves_the_app_running(self):
        service = mock.Mock()
        service.installed.return_value = True
        app = mock.Mock()
        with self.assertLogs("aion2_ag_izleyici", "ERROR"):
            cli.start_capture_control(app, mock.Mock(), DEFAULT_PORT, service=service,
                                      spawn=mock.Mock(side_effect=OSError("yok")))
        app.start_background.assert_not_called()   # bekçisiz kayıt açılmaz


if __name__ == "__main__":
    unittest.main()
