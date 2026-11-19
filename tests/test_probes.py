import os
import socket
import struct
import threading
import unittest
from unittest import mock

from aion2_ag_izleyici import probes
from aion2_ag_izleyici.probes import (
    ProbeResult,
    Resolver,
    build_dns_query,
    dns_udp_probe,
    icmp_probe,
    tcp_connect_probe,
)


class _UdpServer:
    """127.0.0.1 uzerinde calisan kucuk UDP sunucu; handler(sock, data, addr)."""

    def __init__(self, handler):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))  # yalnizca test sunucusu
        self.sock.settimeout(0.05)
        self.port = self.sock.getsockname()[1]
        self._handler = handler
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        while not self._stop.is_set():
            try:
                data, addr = self.sock.recvfrom(2048)
            except (socket.timeout, TimeoutError):
                continue
            except OSError:
                return
            if self._handler is not None:
                self._handler(self.sock, data, addr)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join(timeout=2)
        self.sock.close()


class TcpProbeTests(unittest.TestCase):
    def test_tcp_probe_open_port(self):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            port = srv.getsockname()[1]
            result = tcp_connect_probe("127.0.0.1", port)
        finally:
            srv.close()
        self.assertTrue(result.ok)
        self.assertIsNone(result.error)
        self.assertIsNotNone(result.rtt_ms)
        self.assertGreaterEqual(result.rtt_ms, 0)
        self.assertLess(result.rtt_ms, 100)

    def test_tcp_probe_refused_counts_as_reply(self):
        # Dinlenmeyen yerel port: RST gelir, gidis-donus olculmus olur.
        tmp = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            tmp.bind(("127.0.0.1", 0))
            port = tmp.getsockname()[1]
        finally:
            tmp.close()
        result = tcp_connect_probe("127.0.0.1", port)
        self.assertTrue(result.ok)
        self.assertIsNotNone(result.rtt_ms)

    def test_tcp_probe_timeout(self):
        fake = mock.MagicMock()
        fake.connect_ex.side_effect = socket.timeout()
        with mock.patch.object(probes.socket, "socket", return_value=fake):
            result = tcp_connect_probe("127.0.0.1", 9, timeout_s=0.1)
        self.assertFalse(result.ok)
        self.assertIsNone(result.rtt_ms)
        self.assertEqual(result.error, "zaman aşımı")
        fake.close.assert_called_once()

    def test_tcp_probe_other_error(self):
        import errno

        fake = mock.MagicMock()
        fake.connect_ex.return_value = errno.ENETUNREACH
        with mock.patch.object(probes.socket, "socket", return_value=fake):
            result = tcp_connect_probe("127.0.0.1", 9)
        self.assertFalse(result.ok)
        self.assertIsNone(result.rtt_ms)
        self.assertEqual(result.error, "bağlantı hatası")
        fake.close.assert_called_once()

    def test_tcp_probe_closes_socket_without_sending(self):
        fake = mock.MagicMock()
        fake.connect_ex.return_value = 0
        with mock.patch.object(probes.socket, "socket", return_value=fake):
            result = tcp_connect_probe("127.0.0.1", 9)
        self.assertTrue(result.ok)
        fake.send.assert_not_called()
        fake.sendall.assert_not_called()
        fake.close.assert_called_once()


class DnsTests(unittest.TestCase):
    def test_build_dns_query(self):
        q = build_dns_query(0x1234, "example.com")
        self.assertEqual(q[:2], b"\x12\x34")
        self.assertEqual(q[2:4], b"\x01\x00")
        self.assertEqual(q[4:6], b"\x00\x01")  # QDCOUNT
        self.assertEqual(
            q[12:], b"\x07example\x03com\x00\x00\x01\x00\x01"
        )

    def test_dns_probe_against_local_server(self):
        def echo_as_response(sock, data, addr):
            resp = data[:2] + bytes([data[2] | 0x80]) + data[3:]
            sock.sendto(resp, addr)

        with _UdpServer(echo_as_response) as srv:
            result = dns_udp_probe("127.0.0.1", timeout_s=1.0, port=srv.port)
        self.assertTrue(result.ok)
        self.assertIsNone(result.error)
        self.assertIsNotNone(result.rtt_ms)
        self.assertGreaterEqual(result.rtt_ms, 0)

    def test_dns_probe_ignores_wrong_id(self):
        def wrong_id(sock, data, addr):
            bad = bytes([data[0] ^ 0xFF, data[1]])
            resp = bad + bytes([data[2] | 0x80]) + data[3:]
            for _ in range(3):
                sock.sendto(resp, addr)

        with _UdpServer(wrong_id) as srv:
            result = dns_udp_probe("127.0.0.1", timeout_s=0.3, port=srv.port)
        self.assertFalse(result.ok)
        self.assertIsNone(result.rtt_ms)
        self.assertEqual(result.error, "zaman aşımı")

    def test_dns_probe_waits_past_wrong_id_for_correct_reply(self):
        def wrong_then_right(sock, data, addr):
            bad = bytes([data[0] ^ 0xFF, data[1]])
            sock.sendto(bad + bytes([data[2] | 0x80]) + data[3:], addr)
            sock.sendto(data[:2] + bytes([data[2] | 0x80]) + data[3:], addr)

        with _UdpServer(wrong_then_right) as srv:
            result = dns_udp_probe("127.0.0.1", timeout_s=1.0, port=srv.port)
        self.assertTrue(result.ok)

    def test_dns_probe_ignores_short_and_non_response_packets(self):
        def junk_then_right(sock, data, addr):
            sock.sendto(b"\x01", addr)  # 2 bayttan kisa
            sock.sendto(data, addr)  # QR bayragi kapali: yanit degil
            sock.sendto(data[:2] + bytes([data[2] | 0x80]) + data[3:], addr)

        with _UdpServer(junk_then_right) as srv:
            result = dns_udp_probe("127.0.0.1", timeout_s=1.0, port=srv.port)
        self.assertTrue(result.ok)

    def test_dns_probe_timeout(self):
        with _UdpServer(None) as srv:
            result = dns_udp_probe("127.0.0.1", timeout_s=0.2, port=srv.port)
        self.assertFalse(result.ok)
        self.assertIsNone(result.rtt_ms)
        self.assertEqual(result.error, "zaman aşımı")


class IcmpTests(unittest.TestCase):
    def test_icmp_probe_loopback(self):
        result = icmp_probe("127.0.0.1", timeout_s=1.0)
        if not result.ok and result.error == "ICMP izni yok":
            self.skipTest("yetkisiz ICMP soketi kullanilamiyor")
        self.assertTrue(result.ok, result)
        self.assertIsNotNone(result.rtt_ms)
        self.assertGreaterEqual(result.rtt_ms, 0)

    def test_icmp_checksum_of_built_packet_is_valid(self):
        packet = probes._build_icmp_echo(0x1234, 7)
        self.assertEqual(packet[0], 8)
        self.assertEqual(struct.unpack("!HH", packet[4:8]), (0x1234, 7))
        self.assertEqual(probes._icmp_checksum(packet), 0)

    def test_icmp_permission_error(self):
        with mock.patch.object(
            probes.socket, "socket", side_effect=PermissionError()
        ):
            result = icmp_probe("127.0.0.1")
        self.assertEqual(
            result, ProbeResult(ok=False, rtt_ms=None, error="ICMP izni yok")
        )

    def test_icmp_ignores_non_echo_reply_until_real_reply(self):
        class FakeSock:
            def __init__(self):
                self.seq = None
                self.queue = []
                self.closed = False

            def settimeout(self, t):
                pass

            def sendto(self, data, addr):
                self.seq = struct.unpack("!H", data[6:8])[0]
                unreach = struct.pack("!BBHI", 3, 1, 0, 0)  # type 3
                wrong_seq = struct.pack("!BBHHH", 0, 0, 0, 1, self.seq ^ 1)
                good = struct.pack("!BBHHH", 0, 0, 0, 1, self.seq)
                self.queue = [unreach, wrong_seq, good]

            def recvfrom(self, n):
                return self.queue.pop(0), ("127.0.0.1", 0)

            def close(self):
                self.closed = True

        fake = FakeSock()
        with mock.patch.object(probes.socket, "socket", return_value=fake):
            result = icmp_probe("127.0.0.1", timeout_s=1.0)
        self.assertTrue(result.ok)
        self.assertTrue(fake.closed)

    def test_icmp_timeout(self):
        fake = mock.MagicMock()
        fake.recvfrom.side_effect = socket.timeout()
        with mock.patch.object(probes.socket, "socket", return_value=fake):
            result = icmp_probe("127.0.0.1", timeout_s=0.1)
        self.assertFalse(result.ok)
        self.assertEqual(result.error, "zaman aşımı")
        fake.close.assert_called_once()


class ResolverTests(unittest.TestCase):
    def test_resolver_caches(self):
        now = [0.0]
        calls = []

        def fake_resolve(host, port, family=0, type=0, *a, **k):
            calls.append(host)
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.2.3.4", 0))]

        r = Resolver(ttl_s=300.0, resolve_fn=fake_resolve, clock=lambda: now[0])
        self.assertEqual(r.resolve("example.com"), "1.2.3.4")
        self.assertEqual(r.resolve("example.com"), "1.2.3.4")
        self.assertEqual(len(calls), 1)
        now[0] = 301.0
        self.assertEqual(r.resolve("example.com"), "1.2.3.4")
        self.assertEqual(len(calls), 2)

    def test_resolver_failure_returns_none(self):
        def failing(*a, **k):
            raise socket.gaierror(-2, "bilinmiyor")

        r = Resolver(resolve_fn=failing)
        self.assertIsNone(r.resolve("yok.invalid"))

    def test_resolver_failure_cached_30s(self):
        now = [0.0]
        calls = []

        def failing(*a, **k):
            calls.append(1)
            raise socket.gaierror(-2, "bilinmiyor")

        r = Resolver(ttl_s=300.0, resolve_fn=failing, clock=lambda: now[0])
        self.assertIsNone(r.resolve("yok.invalid"))
        now[0] = 29.0
        self.assertIsNone(r.resolve("yok.invalid"))
        self.assertEqual(len(calls), 1)
        now[0] = 31.0
        self.assertIsNone(r.resolve("yok.invalid"))
        self.assertEqual(len(calls), 2)

    def test_resolver_ip_literal_skips_resolve_fn(self):
        fn = mock.Mock()
        r = Resolver(resolve_fn=fn)
        self.assertEqual(r.resolve("192.0.2.5"), "192.0.2.5")
        fn.assert_not_called()


class SourceScanTests(unittest.TestCase):
    def test_no_bind_calls(self):
        path = os.path.join(
            os.path.dirname(probes.__file__), "probes.py"
        )
        with open(path, encoding="utf-8") as f:
            text = f.read()
        self.assertGreater(len(text), 100)  # bos dosyada gecmesin
        self.assertNotIn("bind(", text)
        self.assertNotIn("SO_BINDTODEVICE", text)


if __name__ == "__main__":
    unittest.main()
