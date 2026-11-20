import unittest
from pathlib import Path

from aion2_ag_izleyici.ss_parser import (
    TcpSocketInfo,
    find_game_sockets,
    parse_ss_tinp,
)

FIXTURE = (Path(__file__).parent / "fixtures" / "ss_tinp_sample.txt").read_text(
    encoding="utf-8"
)


def by_peer(ip, port, text=FIXTURE):
    for sock in parse_ss_tinp(text):
        if (sock.peer_ip, sock.peer_port) == (ip, port):
            return sock
    raise AssertionError(f"soket bulunamadı: {ip}:{port}")


def make_socket(peer_ip="1.2.3.4", peer_port=443, lastrcv_ms=10, **overrides):
    fields = dict(
        state="ESTAB",
        local_ip="172.16.0.2",
        local_port=40000,
        peer_ip=peer_ip,
        peer_port=peer_port,
        processes=("GameThread",),
        rtt_ms=10.0,
        rttvar_ms=1.0,
        retrans_total=0,
        data_segs_out=1,
        segs_out=1,
        segs_in=1,
        lastrcv_ms=lastrcv_ms,
    )
    fields.update(overrides)
    return TcpSocketInfo(**fields)


class ParseSsTinpTest(unittest.TestCase):
    def test_parses_all_sockets(self):
        self.assertEqual(len(parse_ss_tinp(FIXTURE)), 7)

    def test_main_game_connection_fields(self):
        s = by_peer("193.202.112.94", 13328)
        self.assertEqual((s.state, s.local_ip, s.local_port), ("ESTAB", "172.16.0.2", 48702))
        self.assertEqual(s.processes, ("GameThread", "wineserver"))
        self.assertEqual(
            (s.rtt_ms, s.rttvar_ms, s.retrans_total, s.data_segs_out, s.lastrcv_ms),
            (20.677, 13.198, 1, 32614, 17),
        )
        self.assertEqual((s.segs_out, s.segs_in), (40345, 40038))

    def test_missing_retrans_is_zero(self):
        s = by_peer("20.113.126.57", 443)
        self.assertEqual((s.retrans_total, s.data_segs_out), (0, 198))

    def test_ipv6_brackets_removed(self):
        s = by_peer("2607:6bc0::10", 443)
        self.assertEqual(s.local_ip, "2606:4700:110:8c0e:e71f:d345:7ec5:c459")
        self.assertEqual(s.local_port, 44170)

    def test_line_without_users(self):
        lines = FIXTURE.splitlines(keepends=True)
        chrome_block = "".join(lines[0:2])
        self.assertIn("users:", chrome_block)
        stripped = chrome_block.replace(' users:(("chrome",pid=51471,fd=32))', "")
        self.assertNotIn("users:", stripped)
        sockets = parse_ss_tinp(stripped)
        self.assertEqual(len(sockets), 1)
        self.assertEqual(sockets[0].processes, ())
        self.assertEqual((sockets[0].peer_ip, sockets[0].peer_port), ("192.168.1.96", 8009))

    def test_empty_and_garbage_input(self):
        self.assertEqual(parse_ss_tinp(""), [])
        self.assertEqual(parse_ss_tinp("bozuk satır\n"), [])


class FindGameSocketsTest(unittest.TestCase):
    def test_find_game_sockets(self):
        found = find_game_sockets(parse_ss_tinp(FIXTURE), {"GameThread"})
        self.assertEqual(
            set(found),
            {
                ("193.202.112.94", 13328),
                ("20.113.126.57", 443),
                ("216.107.254.84", 443),
            },
        )

    def test_find_game_sockets_prefers_most_recent(self):
        old = make_socket(lastrcv_ms=500, local_port=40001)
        new = make_socket(lastrcv_ms=20, local_port=40002)
        for order in ((old, new), (new, old)):
            found = find_game_sockets(order, {"GameThread"})
            self.assertEqual(list(found), [("1.2.3.4", 443)])
            self.assertEqual(found[("1.2.3.4", 443)].lastrcv_ms, 20)


GAME_FIXTURE = (
    Path(__file__).parent / "fixtures" / "ss_tinp_game_sample.txt"
).read_text(encoding="utf-8")


def ss_block(detail, users=' users:(("GameThread",pid=4242,fd=88))'):
    header = f"ESTAB 0 0 192.168.1.100:50000 1.2.3.4:13328{users}\n"
    return header + "\t " + detail + "\n"


class GameSocketFieldsTest(unittest.TestCase):
    def test_game_fixture_parses_new_fields(self):
        s = by_peer("193.202.112.94", 13328, GAME_FIXTURE)
        self.assertEqual(s.pids, (343828, 343730))
        self.assertEqual((s.bytes_acked, s.bytes_received), (6797, 57356))
        self.assertEqual(s.lastsnd_ms, 15)
        self.assertEqual(s.minrtt_ms, 7.973)
        self.assertEqual(s.delivery_rate_bps, 3992600.0)

    def test_delivery_rate_units(self):
        cases = {
            "1.5Kbps": 1500.0,
            "12Mbps": 12e6,
            "1.2Gbps": 1.2e9,
            "800bps": 800.0,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                sock = parse_ss_tinp(ss_block(f"cubic rtt:1/1 delivery_rate {text} delivered:1"))[0]
                self.assertEqual(sock.delivery_rate_bps, expected)

    def test_pids_parsed_from_users(self):
        sock = parse_ss_tinp(ss_block("cubic rtt:1/1"))[0]
        self.assertEqual(sock.pids, (4242,))

    def test_missing_new_fields_are_none(self):
        sock = parse_ss_tinp(ss_block("cubic rtt:1/1", users=""))[0]
        self.assertEqual(sock.pids, ())
        self.assertIsNone(sock.bytes_received)
        self.assertIsNone(sock.bytes_acked)
        self.assertIsNone(sock.lastsnd_ms)
        self.assertIsNone(sock.minrtt_ms)
        self.assertIsNone(sock.delivery_rate_bps)

    def test_make_socket_defaults_keep_old_constructors_working(self):
        sock = make_socket()
        self.assertEqual(sock.pids, ())
        self.assertIsNone(sock.delivery_rate_bps)


if __name__ == "__main__":
    unittest.main()
