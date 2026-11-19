"""Açılışta otomatik başlatma (systemd kullanıcı servisi) testleri.

Hepsi hermetiktir: gerçek `systemctl` hiçbir testte çalışmaz. Servis dosyasının klasörü
geçici `XDG_CONFIG_HOME` ile (sahte `runner` kipi) ya da geçici `AG_IZLEYICI_SYSTEMD_DIR` ile
(test kipi: hiç komut çağrılmaz) seçilir; gerçek `~/.config`e dokunulmaz.
"""

import logging
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aion2_ag_izleyici import autostart
from aion2_ag_izleyici.autostart import UNIT_NAME, AutostartError

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = PROJECT_ROOT / "scripts"
ENABLE_SCRIPT = SCRIPTS / "enable-autostart.sh"
DISABLE_SCRIPT = SCRIPTS / "disable-autostart.sh"
DAEMON_RELOAD = ["systemctl", "--user", "daemon-reload"]
ENABLE = ["systemctl", "--user", "enable", UNIT_NAME]
DISABLE = ["systemctl", "--user", "disable", UNIT_NAME]
IS_ENABLED = ["systemctl", "--user", "is-enabled", UNIT_NAME]
NO_SYSTEMD = "Bu bilgisayarda otomatik başlatma kullanılamıyor (systemd bulunamadı)."


def done(returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


class FakeRunner:
    """`subprocess.run` yerine geçer; çağrıları kaydeder. `rules`: komut -> yanıt ya da istisna."""

    def __init__(self, rules=None, default=None):
        self.calls = []
        self.kwargs = []
        self.rules = rules or {}
        self.default = default if default is not None else done()

    def __call__(self, cmd, **kwargs):
        assert isinstance(cmd, list), "komut liste olmalı (kabuk yok)"
        self.calls.append(list(cmd))
        self.kwargs.append(kwargs)
        outcome = self.rules.get(tuple(cmd), self.default)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


class AutostartTestBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.config = self.tmp / "config"
        patcher = mock.patch.dict(os.environ, {"HOME": str(self.tmp / "home"),
                                               "XDG_CONFIG_HOME": str(self.config)})
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("AG_IZLEYICI_SYSTEMD_DIR", None)
        handler = logging.NullHandler()   # uyarı günlüğü test çıktısına taşmasın
        autostart.log.addHandler(handler)
        self.addCleanup(autostart.log.removeHandler, handler)
        self.unit_dir = self.config / "systemd" / "user"
        self.unit_path = self.unit_dir / UNIT_NAME

    def listing(self):
        return sorted(p.name for p in self.unit_dir.iterdir()) if self.unit_dir.exists() else []


class RenderUnitTest(unittest.TestCase):
    def test_render_unit_has_required_lines(self):
        root = Path("/tmp/proje Masaüstü/Aion 2")
        text = autostart.render_unit(root)
        lines = text.splitlines()
        self.assertIn("[Unit]", lines)
        self.assertIn("[Service]", lines)
        self.assertIn("[Install]", lines)
        self.assertIn("Description=Aion 2 Ağ İzleyici", lines)
        self.assertIn("StartLimitIntervalSec=300", lines)
        self.assertIn("StartLimitBurst=5", lines)
        self.assertIn('ExecStart="/tmp/proje Masaüstü/Aion 2/bin/ag-izleyici" run --no-browser',
                      lines)
        self.assertIn("Restart=on-failure", lines)
        self.assertIn("RestartSec=10", lines)
        self.assertIn("WantedBy=default.target", lines)
        self.assertNotIn("After=", text)
        self.assertNotIn("network-online", text)
        self.assertTrue(text.endswith("\n"))
        self.assertIn("ü", text)

    def test_render_unit_section_order(self):
        text = autostart.render_unit(Path("/x"))
        self.assertLess(text.index("[Unit]"), text.index("[Service]"))
        self.assertLess(text.index("[Service]"), text.index("[Install]"))
        self.assertLess(text.index("Description="), text.index("[Service]"))
        self.assertLess(text.index("ExecStart="), text.index("[Install]"))
        self.assertLess(text.index("WantedBy="), len(text))
        self.assertGreater(text.index("WantedBy="), text.index("[Install]"))

    def test_start_limit_lines_are_in_unit_section_only(self):
        sections = {}
        current = None
        for line in autostart.render_unit(Path("/x")).splitlines():
            if line.startswith("["):
                current = line
                sections[current] = []
            elif current and line:
                sections[current].append(line)
        for line in ("StartLimitIntervalSec=300", "StartLimitBurst=5"):
            self.assertIn(line, sections["[Unit]"])
            self.assertNotIn(line, sections["[Service]"])
            self.assertNotIn(line, sections["[Install]"])
        self.assertIn("Description=Aion 2 Ağ İzleyici", sections["[Unit]"])
        self.assertLess(sections["[Unit]"].index("Description=Aion 2 Ağ İzleyici"),
                        sections["[Unit]"].index("StartLimitIntervalSec=300"))
        self.assertNotIn("RestartPreventExitStatus", "".join(sections["[Service]"]))

    def test_render_unit_path_escaping_cases(self):
        cases = {
            "/a b/Masaüstü": 'ExecStart="/a b/Masaüstü/bin/ag-izleyici" run --no-browser',
            "/p/100%": 'ExecStart="/p/100%%/bin/ag-izleyici" run --no-browser',
            "/p/a$b": 'ExecStart="/p/a$b/bin/ag-izleyici" run --no-browser',
            "/p $%ü": 'ExecStart="/p $%%ü/bin/ag-izleyici" run --no-browser',
        }
        for root, expected in cases.items():
            with self.subTest(root=root):
                self.assertIn(expected, autostart.render_unit(Path(root)).splitlines())

    def test_render_unit_rejects_double_quote_and_backslash(self):
        # systemd bu karakterleri yürütülebilir yolunda kabul etmez ("special characters")
        for bad in ('/a"b', "/a\\b", '/a b/q"x', "/p/\\"):
            with self.subTest(bad=bad), self.assertRaises(AutostartError) as caught:
                autostart.render_unit(Path(bad))
            self.assertIn("klasör", str(caught.exception))

    @unittest.skipUnless(shutil.which("systemd-analyze"), "systemd-analyze kurulu değil")
    def test_systemd_analyze_accepts_the_rendered_unit_for_safe_paths(self):
        # `verify` yalnızca dosyayı okur; sistemde hiçbir durum değişmez.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        runtime = Path(tmp.name) / "calisma"   # gerçek çalışma klasörüne dokunulmaz
        runtime.mkdir(mode=0o700)
        env = {"PATH": os.environ["PATH"], "HOME": tmp.name, "LC_ALL": "C.UTF-8",
               "XDG_RUNTIME_DIR": str(runtime)}
        for index, name in enumerate(("proje Masaüstü", "yüzde%", "dolar$", "a b%c$ü")):
            with self.subTest(name=name):
                project = Path(tmp.name) / name
                (project / "bin").mkdir(parents=True)
                launcher = project / "bin" / "ag-izleyici"
                launcher.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
                launcher.chmod(0o755)
                unit = Path(tmp.name) / f"birim{index}" / UNIT_NAME
                unit.parent.mkdir()
                unit.write_text(autostart.render_unit(project), encoding="utf-8")
                result = subprocess.run(["systemd-analyze", "--user", "verify", str(unit)],
                                        env=env, capture_output=True, text=True, timeout=60,
                                        stdin=subprocess.DEVNULL)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertNotIn("special characters", result.stdout + result.stderr)

    def test_render_unit_rejects_control_characters(self):
        for bad in ("/a\nb", "/a\rb", "/a\tb", "/a\x00b"):
            with self.subTest(bad=bad), self.assertRaises(AutostartError) as caught:
                autostart.render_unit(Path(bad))
            self.assertIn("klasör", str(caught.exception))


class UnitDirTest(AutostartTestBase):
    def test_unit_dir_uses_xdg_config_home(self):
        self.assertEqual(autostart.unit_dir(), self.unit_dir)

    def test_unit_dir_falls_back_to_home_dot_config(self):
        del os.environ["XDG_CONFIG_HOME"]
        self.assertEqual(autostart.unit_dir(), self.tmp / "home" / ".config" / "systemd" / "user")

    def test_relative_or_empty_xdg_config_home_is_ignored(self):
        for value in ("goreli/yol", ""):
            os.environ["XDG_CONFIG_HOME"] = value
            self.assertEqual(autostart.unit_dir(),
                             self.tmp / "home" / ".config" / "systemd" / "user", value)

    def test_test_mode_env_var_selects_directory_itself(self):
        os.environ["AG_IZLEYICI_SYSTEMD_DIR"] = str(self.tmp / "deneme")
        self.assertEqual(autostart.unit_dir(), self.tmp / "deneme")


class EnableDisableTest(AutostartTestBase):
    def test_enable_writes_unit_and_calls_only_expected_systemctl(self):
        runner = FakeRunner()
        result = autostart.enable(runner)
        self.assertEqual(runner.calls, [DAEMON_RELOAD, ENABLE])
        self.assertEqual(result, {"enabled": True, "available": True, "message": None})
        self.assertEqual(self.unit_path.read_text(encoding="utf-8"),
                         autostart.render_unit(PROJECT_ROOT))
        self.assertEqual(self.listing(), [UNIT_NAME])   # geçici dosya kalmaz
        self.assertEqual(self.unit_path.stat().st_mode & 0o777, 0o644)
        for call in runner.calls:
            self.assertNotIn("--now", call)
            self.assertNotIn("stop", call)
            self.assertNotIn("start", call)
        for kwargs in runner.kwargs:
            self.assertEqual(kwargs, {"capture_output": True, "text": True,
                                      "errors": "replace", "timeout": 5})

    def test_enable_is_idempotent(self):
        runner = FakeRunner()
        first = autostart.enable(runner)
        content = self.unit_path.read_text(encoding="utf-8")
        second = autostart.enable(runner)
        self.assertEqual(first, second)
        self.assertEqual(self.unit_path.read_text(encoding="utf-8"), content)
        self.assertEqual(runner.calls, [DAEMON_RELOAD, ENABLE, DAEMON_RELOAD, ENABLE])
        self.assertEqual(self.listing(), [UNIT_NAME])

    def test_enable_replaces_stale_unit_content(self):
        self.unit_dir.mkdir(parents=True)
        self.unit_path.write_text("eski içerik", encoding="utf-8")
        autostart.enable(FakeRunner())
        self.assertEqual(self.unit_path.read_text(encoding="utf-8"),
                         autostart.render_unit(PROJECT_ROOT))

    def test_enable_does_not_replace_a_symlinked_unit_with_identical_content(self):
        self.unit_dir.mkdir(parents=True)
        real = self.tmp / "dotfiles.service"
        real.write_text(autostart.render_unit(PROJECT_ROOT), encoding="utf-8")
        self.unit_path.symlink_to(real)
        autostart.enable(FakeRunner())
        self.assertTrue(self.unit_path.is_symlink())

    def test_disable_removes_unit_and_does_not_stop_service(self):
        autostart.enable(FakeRunner())
        runner = FakeRunner()
        result = autostart.disable(runner)
        self.assertEqual(runner.calls, [DISABLE, DAEMON_RELOAD])
        self.assertEqual(result, {"enabled": False, "available": True, "message": None})
        self.assertFalse(self.unit_path.exists())
        for call in runner.calls:
            self.assertNotIn("--now", call)
            self.assertNotIn("stop", call)

    def test_disable_when_already_off_is_not_an_error(self):
        runner = FakeRunner({tuple(DISABLE): done(1, "", "Unit file does not exist")})
        result = autostart.disable(runner)
        self.assertFalse(result["enabled"])
        self.assertEqual(runner.calls, [DISABLE, DAEMON_RELOAD])

    def test_disable_failure_raises_and_keeps_the_unit(self):
        autostart.enable(FakeRunner())
        runner = FakeRunner({tuple(DISABLE): done(1, "", "Failed to connect to bus")})
        with self.assertRaises(AutostartError) as caught:
            autostart.disable(runner)
        self.assertIn("başarısız", str(caught.exception))
        self.assertNotIn("bus", str(caught.exception))
        self.assertTrue(self.unit_path.exists())
        self.assertEqual(runner.calls, [DISABLE])

    def test_disable_reload_failure_raises(self):
        autostart.enable(FakeRunner())
        runner = FakeRunner({tuple(DAEMON_RELOAD): done(1)})
        with self.assertRaises(AutostartError):
            autostart.disable(runner)

    def test_disable_cannot_remove_unit_raises_turkish_error(self):
        autostart.enable(FakeRunner())
        with mock.patch.object(Path, "unlink", side_effect=PermissionError("gizli ayrıntı")):
            with self.assertRaises(AutostartError) as caught:
                autostart.disable(FakeRunner())
        self.assertNotIn("gizli", str(caught.exception))

    def test_enable_with_unsupported_project_path_writes_nothing(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        runner = FakeRunner()
        for name in ('ters"tirnak', "ters\\bol"):
            with self.subTest(name=name):
                project = Path(tmp.name) / name
                (project / "bin").mkdir(parents=True)
                launcher = project / "bin" / "ag-izleyici"
                launcher.write_text("#!/bin/sh\n", encoding="utf-8")
                launcher.chmod(0o755)
                with mock.patch.object(autostart, "PROJECT_ROOT", project):
                    with self.assertRaises(AutostartError):
                        autostart.enable(runner)
                self.assertEqual(self.listing(), [])
        self.assertEqual(runner.calls, [])

    def test_enable_refuses_when_launcher_is_missing(self):
        empty = self.tmp / "bos-proje"
        empty.mkdir()
        runner = FakeRunner()
        with mock.patch.object(autostart, "PROJECT_ROOT", empty):
            with self.assertRaises(AutostartError) as caught:
                autostart.enable(runner)
        self.assertIn("Başlatıcı", str(caught.exception))
        self.assertEqual(runner.calls, [])
        self.assertEqual(self.listing(), [])

    def test_enable_refuses_when_launcher_is_not_executable(self):
        project = self.tmp / "proje"
        (project / "bin").mkdir(parents=True)
        launcher = project / "bin" / "ag-izleyici"
        launcher.write_text("#!/bin/sh\n", encoding="utf-8")
        launcher.chmod(0o644)
        runner = FakeRunner()
        with mock.patch.object(autostart, "PROJECT_ROOT", project):
            with self.assertRaises(AutostartError):
                autostart.enable(runner)
        self.assertEqual(runner.calls, [])
        self.assertEqual(self.listing(), [])

    def test_enable_unit_dir_cannot_be_created(self):
        self.config.mkdir()
        (self.config / "systemd").write_text("dosya", encoding="utf-8")   # klasör olamaz
        runner = FakeRunner()
        with self.assertRaises(AutostartError) as caught:
            autostart.enable(runner)
        self.assertIn("yazılamadı", str(caught.exception))
        self.assertEqual(runner.calls, [])


class FailureTest(AutostartTestBase):
    def test_systemctl_failure_raises_and_leaves_no_half_written_unit(self):
        for failing in (DAEMON_RELOAD, ENABLE):
            with self.subTest(failing=failing):
                runner = FakeRunner({tuple(failing): done(1, "", "Failed: gizli metin")})
                with self.assertRaises(AutostartError) as caught:
                    autostart.enable(runner)
                self.assertIn("başarısız", str(caught.exception))
                self.assertNotIn("gizli", str(caught.exception))
                self.assertEqual(self.listing(), [])   # ne dosya ne geçici dosya

    def test_failure_restores_the_previous_unit_content(self):
        self.unit_dir.mkdir(parents=True)
        self.unit_path.write_text("eski içerik", encoding="utf-8")
        with self.assertRaises(AutostartError):
            autostart.enable(FakeRunner({tuple(ENABLE): done(1)}))
        self.assertEqual(self.unit_path.read_text(encoding="utf-8"), "eski içerik")
        self.assertEqual(self.listing(), [UNIT_NAME])

    def test_every_kind_of_failure_becomes_autostart_error_without_leaking_text(self):
        failures = (FileNotFoundError("systemctl"), PermissionError("gizli"),
                    OSError("gizli"), subprocess.TimeoutExpired(["systemctl"], 5),
                    subprocess.SubprocessError("gizli"), ValueError("gizli"),
                    UnicodeDecodeError("utf-8", b"\xff", 0, 1, "gizli"))
        for failure in failures:
            for func in (autostart.enable, autostart.disable):
                with self.subTest(failure=repr(failure), func=func.__name__):
                    runner = FakeRunner(default=failure)
                    with self.assertRaises(AutostartError) as caught:
                        func(runner)
                    message = str(caught.exception)
                    self.assertTrue(message)
                    self.assertNotIn("gizli", message)
                    self.assertNotIn("systemctl", message)
                    self.assertEqual(self.listing() if func is autostart.enable else [], [])

    def test_timeout_message_is_turkish(self):
        runner = FakeRunner(default=subprocess.TimeoutExpired(["systemctl"], 5))
        with self.assertRaises(AutostartError) as caught:
            autostart.enable(runner)
        self.assertIn("yanıt vermedi", str(caught.exception))

    def test_missing_systemctl_message_is_the_fixed_turkish_text(self):
        runner = FakeRunner(default=FileNotFoundError("systemctl"))
        for func in (autostart.enable, autostart.disable):
            with self.assertRaises(AutostartError) as caught:
                func(runner)
            self.assertEqual(str(caught.exception), NO_SYSTEMD)


class StatusTest(AutostartTestBase):
    def write_unit(self):
        self.unit_dir.mkdir(parents=True)
        self.unit_path.write_text(autostart.render_unit(PROJECT_ROOT), encoding="utf-8")

    def test_status_reports_enabled_only_when_file_and_systemctl_agree(self):
        cases = (
            (True, done(0, "enabled\n"), True),
            (True, done(1, "disabled\n"), False),
            (True, done(0, "static\n"), False),
            (True, done(0, "enabled-runtime\n"), False),
            (True, done(1, "", "bir hata"), False),
            (False, done(0, "enabled\n"), False),
            (False, done(1, "disabled\n"), False),
        )
        for has_file, answer, expected in cases:
            with self.subTest(has_file=has_file, answer=answer.stdout, rc=answer.returncode):
                if has_file and not self.unit_path.exists():
                    self.write_unit()
                if not has_file and self.unit_path.exists():
                    self.unit_path.unlink()
                runner = FakeRunner({tuple(IS_ENABLED): answer})
                status = autostart.status(runner)
                self.assertEqual(status, {"enabled": expected, "available": True,
                                          "message": None})
                self.assertEqual(runner.calls, [IS_ENABLED])

    def test_status_unavailable_without_systemctl(self):
        runner = FakeRunner(default=FileNotFoundError("systemctl"))
        status = autostart.status(runner)
        self.assertEqual(status, {"enabled": False, "available": False, "message": NO_SYSTEMD})
        for func in (autostart.enable, autostart.disable):
            with self.assertRaises(AutostartError) as caught:
                func(runner)
            self.assertEqual(str(caught.exception), NO_SYSTEMD)
        self.assertEqual(self.listing(), [])

    def test_status_timeout_is_reported_not_raised(self):
        self.write_unit()
        runner = FakeRunner(default=subprocess.TimeoutExpired(["systemctl"], 5))
        status = autostart.status(runner)
        self.assertEqual(status["available"], True)
        self.assertEqual(status["enabled"], False)
        self.assertIn("yanıt vermedi", status["message"])

    def test_status_other_failures_never_raise(self):
        for failure in (PermissionError("x"), OSError("x"), ValueError("x"),
                        subprocess.SubprocessError("x")):
            with self.subTest(failure=repr(failure)):
                status = autostart.status(FakeRunner(default=failure))
                self.assertIs(status["enabled"], False)
                self.assertIsInstance(status["message"], str)

    def test_status_has_exactly_the_documented_keys(self):
        status = autostart.status(FakeRunner({tuple(IS_ENABLED): done(1, "disabled\n")}))
        self.assertEqual(set(status), {"enabled", "available", "message"})


class TestModeTest(AutostartTestBase):
    """AG_IZLEYICI_SYSTEMD_DIR tanımlıyken `systemctl` hiç çağrılmaz."""

    def setUp(self):
        super().setUp()
        self.test_dir = self.tmp / "sistemd-deneme"
        os.environ["AG_IZLEYICI_SYSTEMD_DIR"] = str(self.test_dir)
        self.forbidden = FakeRunner(default=AssertionError("systemctl çağrılmamalıydı"))

    def test_test_mode_env_var_never_calls_runner(self):
        self.assertEqual(autostart.status(self.forbidden),
                         {"enabled": False, "available": True, "message": None})
        self.assertEqual(autostart.enable(self.forbidden),
                         {"enabled": True, "available": True, "message": None})
        self.assertEqual((self.test_dir / UNIT_NAME).read_text(encoding="utf-8"),
                         autostart.render_unit(PROJECT_ROOT))
        self.assertEqual(autostart.status(self.forbidden),
                         {"enabled": True, "available": True, "message": None})
        self.assertEqual(autostart.disable(self.forbidden),
                         {"enabled": False, "available": True, "message": None})
        self.assertFalse((self.test_dir / UNIT_NAME).exists())
        self.assertEqual(autostart.disable(self.forbidden)["enabled"], False)   # tekrar: sorun yok
        self.assertEqual(self.forbidden.calls, [])
        self.assertFalse(self.config.exists())   # gerçek (XDG) klasöre dokunulmadı

    def test_test_mode_status_follows_the_file_only(self):
        self.test_dir.mkdir(parents=True)
        (self.test_dir / UNIT_NAME).write_text("x", encoding="utf-8")
        self.assertTrue(autostart.status(self.forbidden)["enabled"])


class SourceScanTest(unittest.TestCase):
    FORBIDDEN = (r"sudo", r"loginctl", r"warp-cli", r"\bip\s", r"\bnft\b", r"iptables",
                 r"resolvectl", r"--system", r"--now")

    def files(self):
        return [PROJECT_ROOT / "aion2_ag_izleyici" / "autostart.py", ENABLE_SCRIPT,
                DISABLE_SCRIPT]

    def test_source_scan_no_forbidden_commands(self):
        for path in self.files():
            text = path.read_text(encoding="utf-8")
            for pattern in self.FORBIDDEN:
                self.assertIsNone(re.search(pattern, text), f"{path.name}: {pattern}")

    def test_only_the_four_systemctl_commands_exist_in_the_source(self):
        text = (PROJECT_ROOT / "aion2_ag_izleyici" / "autostart.py").read_text(encoding="utf-8")
        verbs = set(re.findall(r'_systemctl\([^,)]*,\s*"([a-z-]+)"', text))
        self.assertEqual(verbs, {"daemon-reload", "enable", "disable", "is-enabled"})
        self.assertNotIn("shell=True", text)
        self.assertNotIn("os.system", text)

    def test_web_and_cli_do_not_call_systemctl_themselves(self):
        for name in ("web.py", "__main__.py"):
            text = (PROJECT_ROOT / "aion2_ag_izleyici" / name).read_text(encoding="utf-8")
            self.assertNotIn("systemctl", text, name)


class ScriptTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.unit_dir = self.tmp / "sistemd"
        self.home = self.tmp / "home"

    def env(self):
        return {"PATH": os.environ["PATH"], "HOME": str(self.home),
                "AG_IZLEYICI_SYSTEMD_DIR": str(self.unit_dir),
                "PYTHONDONTWRITEBYTECODE": "1", "LC_ALL": "C.UTF-8"}

    def bash(self, script, cwd=None):
        return subprocess.run(["bash", str(script)], env=self.env(), cwd=cwd or self.tmp,
                              capture_output=True, text=True, timeout=60,
                              stdin=subprocess.DEVNULL)

    def test_scripts_are_thin_wrappers_and_work_in_test_mode(self):
        for script, action in ((ENABLE_SCRIPT, "enable"), (DISABLE_SCRIPT, "disable")):
            text = script.read_text(encoding="utf-8")
            self.assertIn("set -euo pipefail", text)
            self.assertIn("readlink -f", text)
            self.assertIn(f"-m aion2_ag_izleyici autostart {action}", text)
            code = [line for line in text.splitlines()
                    if line.strip() and not line.lstrip().startswith("#")]
            self.assertLessEqual(len(code), 8, script)
        unit = self.unit_dir / UNIT_NAME
        result = self.bash(ENABLE_SCRIPT)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(unit.read_text(encoding="utf-8"), autostart.render_unit(PROJECT_ROOT))
        self.assertIn('ExecStart="' + str(PROJECT_ROOT / "bin" / "ag-izleyici") + '"',
                      unit.read_text(encoding="utf-8"))
        self.assertEqual(self.bash(ENABLE_SCRIPT).returncode, 0)    # tekrar güvenli
        result = self.bash(DISABLE_SCRIPT)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(unit.exists())
        self.assertEqual(self.bash(DISABLE_SCRIPT).returncode, 0)   # tekrar güvenli
        self.assertFalse(self.home.exists(), "gerçek ev klasörüne dokunulmamalı")

    def test_scripts_resolve_project_through_symlink_and_other_cwd(self):
        link = self.tmp / "kisayol.sh"
        link.symlink_to(ENABLE_SCRIPT)
        other = self.tmp / "baska klasör"
        other.mkdir()
        result = self.bash(link, cwd=other)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.unit_dir / UNIT_NAME).is_file())

    def test_script_reports_turkish_error_and_nonzero_exit_on_failure(self):
        self.unit_dir.parent.mkdir(parents=True, exist_ok=True)
        self.unit_dir.write_text("dosya", encoding="utf-8")   # klasör olması gereken yer dosya
        result = self.bash(ENABLE_SCRIPT)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("yazılamadı", result.stderr)
        self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
