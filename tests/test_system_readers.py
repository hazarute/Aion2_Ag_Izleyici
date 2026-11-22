import locale
import subprocess
import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess

from aion2_ag_izleyici import system_readers
from aion2_ag_izleyici.system_readers import (
    parse_default_gateway,
    parse_default_route_iface,
    parse_warp_status,
    read_default_gateway,
    read_default_route_iface,
    read_ss,
    read_warp_status,
)

ROUTE_HEADER = "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"
ROUTE_ENO1 = "eno1\t00000000\t0101A8C0\t0003\t0\t0\t100\t00000000\t0\t0\t0\n"
ROUTE_DOCKER = "docker0\t000011AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0\n"


class DefaultGatewayTest(unittest.TestCase):
    def test_parse_default_gateway(self):
        self.assertEqual(
            parse_default_gateway(ROUTE_HEADER + ROUTE_ENO1 + ROUTE_DOCKER), "192.168.1.1"
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "route"
            path.write_text(ROUTE_HEADER + ROUTE_ENO1, encoding="utf-8")
            self.assertEqual(read_default_gateway(str(path)), "192.168.1.1")
            self.assertIsNone(read_default_gateway(str(Path(tmp) / "yok")))

    def test_parse_default_gateway_none(self):
        self.assertIsNone(parse_default_gateway(ROUTE_HEADER + ROUTE_DOCKER))


class DefaultRouteIfaceTest(unittest.TestCase):
    def test_default_route_iface(self):
        self.assertEqual(parse_default_route_iface(ROUTE_HEADER + ROUTE_DOCKER + ROUTE_ENO1), "eno1")
        self.assertIsNone(parse_default_route_iface(ROUTE_HEADER + ROUTE_DOCKER))
        self.assertIsNone(parse_default_route_iface(""))

    def test_lowest_metric_default_route_wins(self):
        wlan = "wlan0\t00000000\t0101A8C0\t0003\t0\t0\t600\t00000000\t0\t0\t0\n"
        self.assertEqual(parse_default_route_iface(ROUTE_HEADER + wlan + ROUTE_ENO1), "eno1")

    def test_read_default_route_iface_from_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "route"
            path.write_text(ROUTE_HEADER + ROUTE_ENO1, encoding="utf-8")
            self.assertEqual(read_default_route_iface(str(path)), "eno1")
            self.assertIsNone(read_default_route_iface(str(Path(tmp) / "yok")))


class WarpStatusTest(unittest.TestCase):
    def test_parse_warp_status(self):
        self.assertEqual(parse_warp_status("Status update: Connected\nNetwork: healthy\n"), "connected")
        self.assertEqual(
            parse_warp_status("Status update: Disconnected. Reason: Manual Disconnection\n"),
            "disconnected",
        )
        self.assertEqual(parse_warp_status("Status update: Connecting\n"), "connecting")
        self.assertEqual(parse_warp_status(""), "unknown")

    def test_read_warp_status_uses_only_status_command(self):
        calls = []

        def fake(args, **kwargs):
            calls.append((list(args), kwargs))
            return CompletedProcess(args, 0, "Status update: Connected\n", "")

        self.assertEqual(read_warp_status(runner=fake), "connected")
        self.assertEqual([c[0] for c in calls], [["warp-cli", "status"]])
        self.assertEqual(system_readers.WARP_COMMAND, ["warp-cli", "status"])
        kwargs = calls[0][1]
        self.assertTrue(kwargs["capture_output"])
        self.assertTrue(kwargs["text"])
        self.assertEqual(kwargs["timeout"], 3)
        self.assertEqual(kwargs["errors"], "replace")

    def test_read_warp_status_missing_binary(self):
        # warp-cli kurulu değilse trafik tünelden geçemez: bağlı değil.
        def fake(args, **kwargs):
            raise FileNotFoundError("warp-cli")

        self.assertEqual(read_warp_status(runner=fake), "disconnected")

        def timeout(args, **kwargs):
            raise subprocess.TimeoutExpired(args, 3)

        def failing(args, **kwargs):
            return CompletedProcess(args, 1, "Status update: Connected\n", "hata")

        def other_oserror(args, **kwargs):
            raise PermissionError("izin yok")

        self.assertEqual(read_warp_status(runner=timeout), "unknown")
        self.assertEqual(read_warp_status(runner=failing), "unknown")
        self.assertEqual(read_warp_status(runner=other_oserror), "unknown")

    def test_read_warp_status_daemon_not_running(self):
        # Bu makinede servis kapalıyken ölçülen gerçek çıktı: rc=1, stdout boş, mesaj stderr'de.
        stderr = ("Unable to connect to the CloudflareWARP daemon: No such file or directory "
                  "(os error 2)\n\nMaybe the daemon is not running?")

        def daemon_down(args, **kwargs):
            return CompletedProcess(args, 1, "", stderr)

        self.assertEqual(read_warp_status(runner=daemon_down), "disconnected")

        def daemon_down_stdout_lower(args, **kwargs):
            return CompletedProcess(args, 1, "unable to connect to the cloudflarewarp daemon\n", "")

        self.assertEqual(read_warp_status(runner=daemon_down_stdout_lower), "disconnected")

    def test_read_warp_status_other_failure_text_is_unknown(self):
        def other(args, **kwargs):
            return CompletedProcess(args, 1, "", "Error: something else went wrong")

        self.assertEqual(read_warp_status(runner=other), "unknown")

        # Mesaj geçse bile çıkış kodu 0 ise başarılı çıktı ayrıştırması değişmez.
        def rc_zero(args, **kwargs):
            return CompletedProcess(args, 0, "Unable to connect to the CloudflareWARP daemon", "")

        self.assertEqual(read_warp_status(runner=rc_zero), "unknown")


class ReadSsTest(unittest.TestCase):
    def test_read_ss_command_and_failure(self):
        calls = []

        def fake(args, **kwargs):
            calls.append((list(args), kwargs))
            return CompletedProcess(args, 0, "satır\n", "")

        self.assertEqual(read_ss(runner=fake), "satır\n")
        self.assertEqual([c[0] for c in calls], [["ss", "-tinpH"]])
        self.assertEqual(system_readers.SS_COMMAND, ["ss", "-tinpH"])
        self.assertEqual(calls[0][1]["timeout"], 3)
        self.assertEqual(calls[0][1]["errors"], "replace")
        self.assertTrue(calls[0][1]["capture_output"])
        self.assertTrue(calls[0][1]["text"])

        def boom(args, **kwargs):
            raise OSError("ss yok")

        self.assertEqual(read_ss(runner=boom), "")

        def failing(args, **kwargs):
            return CompletedProcess(args, 1, "kısmi", "hata")

        self.assertEqual(read_ss(runner=failing), "")


class DecodeErrorTest(unittest.TestCase):
    def test_decode_error_from_runner_degrades(self):
        def bad_decode(args, **kwargs):
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

        self.assertEqual(read_ss(runner=bad_decode), "")
        self.assertEqual(read_warp_status(runner=bad_decode), "unknown")

    def test_real_subprocess_invalid_utf8_is_replaced(self):
        # Gerçek subprocess.run; zararsız printf geçersiz UTF-8 baytları yazar.
        output = system_readers._run(["printf", "x\\xff\\xfe"], subprocess.run)
        self.assertIsNotNone(output)
        self.assertTrue(output.startswith("x"))
        if locale.getpreferredencoding(False).lower().replace("-", "") == "utf8":
            self.assertIn("\ufffd", output)


if __name__ == "__main__":
    unittest.main()
