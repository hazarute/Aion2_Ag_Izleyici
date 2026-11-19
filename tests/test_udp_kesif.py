import re
import unittest
from pathlib import Path

from tools import udp_kesif
from tools.udp_kesif import (
    command_allowed,
    estimate_udp_packets,
    format_report,
    parse_addr_brief,
    parse_route_dev,
    parse_udp_sockets,
    tcp_segment_delta,
)
from aion2_ag_izleyici.ss_parser import TcpSocketInfo

UDP_TEXT = (
    'UNCONN 0      0      0.0.0.0:34505       0.0.0.0:*   users:(("GameThread",pid=84298,fd=881))\n'
    'ESTAB  0      0      172.16.0.2:40000    203.0.113.5:7777   users:(("GameThread",pid=84298,fd=900))\n'
    'UNCONN 0      0      127.0.0.1:37300     0.0.0.0:*   users:(("wineserver",pid=84184,fd=8267))\n'
)


class ParseUdpSocketsTest(unittest.TestCase):
    def test_parse_udp_sockets(self):
        socks = parse_udp_sockets(UDP_TEXT, {"GameThread"})
        assert len(socks) == 2 and socks[1]["peer"] == "203.0.113.5:7777"

    def test_fields(self):
        socks = parse_udp_sockets(UDP_TEXT, {"GameThread"})
        self.assertEqual(
            socks[1],
            {"local": "172.16.0.2:40000", "peer": "203.0.113.5:7777", "recv_q": 0, "send_q": 0},
        )

    def test_queues_are_integers(self):
        text = 'ESTAB  12  345  10.0.0.2:1  1.2.3.4:5  users:(("GameThread",pid=1,fd=2))\n'
        sock = parse_udp_sockets(text, {"GameThread"})[0]
        self.assertEqual((sock["recv_q"], sock["send_q"]), (12, 345))

    def test_empty_and_garbage_text(self):
        self.assertEqual(parse_udp_sockets("", {"GameThread"}), [])
        self.assertEqual(parse_udp_sockets("\n  \nbozuk satir\nA B C\n", {"GameThread"}), [])

    def test_star_peer_and_ipv6(self):
        text = (
            'UNCONN 0 0 [::]:5353 *:* users:(("GameThread",pid=1,fd=3))\n'
            'ESTAB  0 0 [2606:4700::1]:4000 [2001:db8::5]:7777 users:(("GameThread",pid=1,fd=4))\n'
        )
        socks = parse_udp_sockets(text, {"GameThread"})
        self.assertEqual([s["peer"] for s in socks], ["*:*", "[2001:db8::5]:7777"])

    def test_socket_without_process_column_is_skipped(self):
        text = "UNCONN 0 0 0.0.0.0:68 0.0.0.0:*\n"
        self.assertEqual(parse_udp_sockets(text, {"GameThread"}), [])


class EstimateUdpPacketsTest(unittest.TestCase):
    def test_estimate_udp_packets(self):
        assert estimate_udp_packets((1300, 900), (1000, 1000), 10.0) == {
            "tx_per_s": 30.0,
            "rx_per_s": 0.0,
        }

    def test_zero_seconds_does_not_divide(self):
        self.assertEqual(
            estimate_udp_packets((100, 100), (0, 0), 0.0), {"tx_per_s": 0.0, "rx_per_s": 0.0}
        )


class RouteAndAddressTest(unittest.TestCase):
    def test_parse_route_dev(self):
        text = "203.0.113.5 dev CloudflareWARP src 172.16.0.2 uid 1000 \n    cache \n"
        self.assertEqual(parse_route_dev(text), "CloudflareWARP")
        self.assertIsNone(parse_route_dev(""))
        self.assertIsNone(parse_route_dev("RTNETLINK answers: Network is unreachable"))

    def test_parse_addr_brief(self):
        text = "CloudflareWARP   UNKNOWN   172.16.0.2/32 2606:4700:110:8a1::1/128 fe80::1/64\n"
        self.assertEqual(
            parse_addr_brief(text), ["172.16.0.2", "2606:4700:110:8a1::1", "fe80::1"]
        )
        self.assertEqual(parse_addr_brief(""), [])


def _tcp(local_ip, local_port, peer_ip, peer_port, segs_out, segs_in):
    return TcpSocketInfo(
        state="ESTAB", local_ip=local_ip, local_port=local_port, peer_ip=peer_ip,
        peer_port=peer_port, processes=(), rtt_ms=None, rttvar_ms=None, retrans_total=0,
        data_segs_out=0, segs_out=segs_out, segs_in=segs_in, lastrcv_ms=None,
    )


class TcpSegmentDeltaTest(unittest.TestCase):
    ADDRS = ["172.16.0.2"]

    def test_closed_long_lived_socket_does_not_inflate_estimate(self):
        start = [
            _tcp("172.16.0.2", 1000, "1.1.1.1", 443, 10, 10),
            _tcp("172.16.0.2", 1001, "2.2.2.2", 443, 200000, 300000),
        ]
        end = [_tcp("172.16.0.2", 1000, "1.1.1.1", 443, 610, 610)]
        delta = tcp_segment_delta(start, end, self.ADDRS)
        self.assertEqual(delta, (600, 600))
        self.assertEqual(
            estimate_udp_packets((1200, 1200), delta, 60.0),
            {"tx_per_s": 10.0, "rx_per_s": 10.0},
        )

    def test_socket_only_at_end_counts_fully(self):
        end = [_tcp("172.16.0.2", 1000, "1.1.1.1", 443, 50, 70)]
        self.assertEqual(tcp_segment_delta([], end, self.ADDRS), (50, 70))

    def test_socket_only_at_start_counts_nothing(self):
        start = [_tcp("172.16.0.2", 1000, "1.1.1.1", 443, 50, 70)]
        self.assertEqual(tcp_segment_delta(start, [], self.ADDRS), (0, 0))

    def test_socket_on_other_local_address_is_ignored(self):
        start = [_tcp("192.168.1.5", 1000, "1.1.1.1", 443, 10, 10)]
        end = [
            _tcp("192.168.1.5", 1000, "1.1.1.1", 443, 900, 900),
            _tcp("10.0.0.9", 2000, "1.1.1.1", 443, 5, 5),
        ]
        self.assertEqual(tcp_segment_delta(start, end, self.ADDRS), (0, 0))

    def test_reset_counter_never_gives_negative(self):
        start = [_tcp("172.16.0.2", 1000, "1.1.1.1", 443, 500, 500)]
        end = [_tcp("172.16.0.2", 1000, "1.1.1.1", 443, 20, 20)]
        self.assertEqual(tcp_segment_delta(start, end, self.ADDRS), (0, 0))


class SafetyTest(unittest.TestCase):
    def test_command_allowlist(self):
        ok = [
            ["ss", "-uanpH"],
            ["ip", "route", "get", "203.0.113.5"],
            ["ip", "-br", "addr", "show", "dev", "CloudflareWARP"],
        ]
        for command in ok:
            self.assertTrue(command_allowed(command), command)
        bad = [
            ["ip", "route", "add", "1.2.3.4"],
            ["ip", "route", "get", "-6"],
            ["ip", "route", "get", "bir ad"],
            ["ip", "link", "set", "dev", "x", "down"],
            ["ip", "-br", "addr", "show", "dev", "--help"],
            ["ip", "-br", "addr", "show", "dev", "x;rm"],
            ["ss", "-K"],
            ["sudo", "ss"],
            ["nft", "list", "ruleset"],
        ]
        for command in bad:
            self.assertFalse(command_allowed(command), command)

    def test_source_has_no_forbidden_command_names(self):
        source = Path(udp_kesif.__file__).read_text(encoding="utf-8")
        for word in ("sudo", "nft", "iptables", "resolvectl", "warp-cli", "tcpdump"):
            self.assertIsNone(
                re.search(rf"\b{re.escape(word)}\b", source), f"kaynakta yasak komut adı: {word}"
            )
        self.assertNotIn("import socket", source)
        self.assertNotIn("/etc", source)


class ReportTest(unittest.TestCase):
    def test_game_not_running_message(self):
        text = format_report(None)
        self.assertIn("çalışmıyor", text)

    def test_report_without_interface(self):
        data = {
            "seconds": 5.0,
            "samples": 25,
            "max_bound": 2,
            "connected": {"172.16.0.2:40000 -> 203.0.113.5:7777"},
            "peers": {"203.0.113.5:7777"},
            "queued": 1,
            "unique_sockets": 2,
            "ss_failures": 0,
            "iface_name": None,
            "iface": None,
            "estimate": None,
        }
        text = format_report(data)
        self.assertIn("203.0.113.5:7777", text)
        self.assertIn("belirlenemedi", text)
        self.assertIn("sınır", text.lower())

    def test_report_with_estimate(self):
        data = {
            "seconds": 5.0,
            "samples": 25,
            "max_bound": 1,
            "unique_sockets": 1,
            "connected": set(),
            "peers": set(),
            "queued": 0,
            "ss_failures": 0,
            "iface_name": "CloudflareWARP",
            "iface": {"name": "CloudflareWARP", "iface_delta": (10, 10), "tcp_delta": (5, 5)},
            "estimate": {"tx_per_s": 1.0, "rx_per_s": 2.5},
        }
        text = format_report(data)
        self.assertIn("giden 1.0 paket/sn, gelen 2.5 paket/sn", text)
        self.assertIn("CloudflareWARP", text)
        self.assertIn("yok", text)
        self.assertNotIn("kapanan TCP bağlantıları da tahmini büyütür", text)
        self.assertIn("açılan veya kapanan", text)


if __name__ == "__main__":
    unittest.main()
