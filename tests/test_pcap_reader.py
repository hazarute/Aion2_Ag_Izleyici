import socket
import struct
import tempfile
import unittest
from pathlib import Path

from aion2_ag_izleyici.pcap_reader import Packet, analyze_window, read_pcap

GAME = "203.0.113.9"
LOCAL = "10.0.0.2"
PEERS = {(GAME, 13328)}

SYN, FIN, RST, ACK = 0x02, 0x01, 0x04, 0x10


# --- pcap üretimi (ikili sabit dosya yok) ------------------------------------

def ipv4(src, dst, proto, l4, total_payload=0):
    total = 20 + len(l4) + total_payload
    head = struct.pack("!BBHHHBBH4s4s", 0x45, 0, total, 0, 0, 64, proto, 0,
                       socket.inet_aton(src), socket.inet_aton(dst))
    return head + l4


def ipv6(src, dst, nxt, l4, total_payload=0):
    head = struct.pack("!IHBB16s16s", 6 << 28, len(l4) + total_payload, nxt, 64,
                       socket.inet_pton(socket.AF_INET6, src),
                       socket.inet_pton(socket.AF_INET6, dst))
    return head + l4


def tcp(sport, dport, seq=0, ack=0, flags=ACK, win=1000):
    return struct.pack("!HHIIBBHHH", sport, dport, seq, ack, 5 << 4, flags, win, 0, 0)


def udp(sport, dport, payload_len=0):
    return struct.pack("!HHHH", sport, dport, 8 + payload_len, 0)


def tcp4(src, dst, sport, dport, payload=0, **kw):
    return ipv4(src, dst, 6, tcp(sport, dport, **kw), payload)


def udp4(src, dst, sport, dport, payload=0):
    return ipv4(src, dst, 17, udp(sport, dport, payload), payload)


def sll2(l3, ethertype=0x0800):
    return struct.pack("!HHIHBB8s", ethertype, 0, 2, 1, 0, 6, b"\0" * 8) + l3


def sll(l3, ethertype=0x0800):
    return struct.pack("!HHH8sH", 0, 1, 6, b"\0" * 8, ethertype) + l3


def ethernet(l3, ethertype=0x0800):
    return b"\1" * 6 + b"\2" * 6 + struct.pack("!H", ethertype) + l3


def pcap_bytes(linktype, records, endian="<", nano=False):
    """records: (ts_ms, çerçeve) listesi. Sihirli sayı ve bayt sırası seçilebilir."""
    magic = 0xA1B23C4D if nano else 0xA1B2C3D4
    out = struct.pack(endian + "IHHiIII", magic, 2, 4, 0, 0, 96, linktype)
    for ts_ms, frame in records:
        sec, ms = divmod(ts_ms, 1000)
        frac = ms * 1_000_000 if nano else ms * 1000
        out += struct.pack(endian + "IIII", sec, frac, len(frame), len(frame)) + frame
    return out


class ReaderTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def write(self, name, data):
        path = self.dir / name
        path.write_bytes(data)
        return path


class ReadPcapTest(ReaderTestBase):
    def test_reads_sll2_ipv4_tcp_and_udp(self):
        frames = [
            (1_700_000_000_123, sll2(tcp4(LOCAL, GAME, 40000, 13328, payload=77, seq=1000,
                                          ack=5, flags=ACK | 0x08, win=512))),
            (1_700_000_000_456, sll2(udp4(GAME, LOCAL, 9000, 40001, payload=33))),
        ]
        path = self.write("a.pcap", pcap_bytes(276, frames))
        first, second = list(read_pcap(path))
        self.assertEqual(first, Packet(ts_ms=1_700_000_000_123, src=LOCAL, dst=GAME,
                                       proto="tcp", sport=40000, dport=13328,
                                       flags=ACK | 0x08, seq=1000, ack=5, win=512,
                                       payload_len=77))
        self.assertEqual(second, Packet(ts_ms=1_700_000_000_456, src=GAME, dst=LOCAL,
                                        proto="udp", sport=9000, dport=40001, flags=0,
                                        seq=0, ack=0, win=0, payload_len=33))

    def test_every_supported_link_type(self):
        packet = tcp4(LOCAL, GAME, 1, 2, payload=10)
        wrappers = {1: ethernet(packet), 101: packet, 113: sll(packet), 276: sll2(packet)}
        for linktype, frame in wrappers.items():
            with self.subTest(linktype=linktype):
                path = self.write(f"l{linktype}.pcap", pcap_bytes(linktype, [(5000, frame)]))
                [pkt] = list(read_pcap(path))
                self.assertEqual((pkt.src, pkt.dst, pkt.payload_len), (LOCAL, GAME, 10))

    def test_reads_ipv6_tcp_and_udp(self):
        a, b = "2001:db8::1", "2001:db8::2"
        frames = [(1000, sll2(ipv6(a, b, 6, tcp(1, 2, seq=9), 40), 0x86DD)),
                  (2000, sll2(ipv6(b, a, 17, udp(3, 4, 12), 12), 0x86DD))]
        first, second = list(read_pcap(self.write("v6.pcap", pcap_bytes(276, frames))))
        self.assertEqual((first.src, first.dst, first.proto, first.seq, first.payload_len),
                         (a, b, "tcp", 9, 40))
        self.assertEqual((second.proto, second.sport, second.dport, second.payload_len),
                         ("udp", 3, 4, 12))

    def test_reads_ethernet_and_nanosecond_pcap(self):
        frame = ethernet(tcp4(LOCAL, GAME, 1, 2, payload=5))
        nano = self.write("n.pcap", pcap_bytes(1, [(1_700_000_000_250, frame)], nano=True))
        big = self.write("b.pcap", pcap_bytes(1, [(1_700_000_000_250, frame)], endian=">"))
        big_nano = self.write("bn.pcap", pcap_bytes(1, [(1_700_000_000_250, frame)],
                                                    endian=">", nano=True))
        for path in (nano, big, big_nano):
            with self.subTest(path=path.name):
                [pkt] = list(read_pcap(path))
                self.assertEqual(pkt.ts_ms, 1_700_000_000_250)
                self.assertEqual(pkt.payload_len, 5)

    def test_truncated_last_record_is_ignored(self):
        data = pcap_bytes(276, [(1000, sll2(tcp4(LOCAL, GAME, 1, 2))),
                                (2000, sll2(tcp4(LOCAL, GAME, 3, 4)))])
        for cut in (3, 60, 70):      # gövde yarım / gövde yok / kayıt başlığı yarım
            with self.subTest(cut=cut):
                path = self.write("t.pcap", data[:-cut])
                self.assertEqual([p.sport for p in read_pcap(path)], [1])

    def test_header_only_and_empty_files_yield_nothing(self):
        self.assertEqual(list(read_pcap(self.write("h.pcap", pcap_bytes(276, [])))), [])
        self.assertEqual(list(read_pcap(self.write("e.pcap", b""))), [])
        self.assertEqual(list(read_pcap(self.write("s.pcap", b"\xd4\xc3\xb2"))), [])

    def test_unknown_link_type_and_bad_magic_log_and_yield_nothing(self):
        frame = sll2(tcp4(LOCAL, GAME, 1, 2))
        unknown = self.write("u.pcap", pcap_bytes(147, [(1000, frame)]))
        with self.assertLogs("aion2_ag_izleyici", "WARNING"):
            self.assertEqual(list(read_pcap(unknown)), [])
        bad = self.write("m.pcap", b"\x00" * 64)
        with self.assertLogs("aion2_ag_izleyici", "WARNING"):
            self.assertEqual(list(read_pcap(bad)), [])

    def test_missing_file_yields_nothing(self):
        with self.assertLogs("aion2_ag_izleyici", "WARNING"):
            self.assertEqual(list(read_pcap(self.dir / "yok.pcap")), [])

    def test_skips_non_ip_icmp_fragments_and_garbage(self):
        icmp = sll2(ipv4(LOCAL, GAME, 1, b"\x08\0\0\0\0\0\0\0"))
        arp = sll2(b"\0" * 28, 0x0806)
        fragment = bytearray(tcp4(LOCAL, GAME, 7, 8))
        fragment[6:8] = struct.pack("!H", 100)        # parça kaydırması != 0
        short = sll2(b"\x45\x00")
        good = sll2(tcp4(LOCAL, GAME, 9, 10))
        frames = [(1, icmp), (2, arp), (3, sll2(bytes(fragment))), (4, short), (5, b"\x01"),
                  (6, good)]
        packets = list(read_pcap(self.write("g.pcap", pcap_bytes(276, frames))))
        self.assertEqual([p.sport for p in packets], [9])

    def test_payload_len_uses_original_length_when_ip_length_is_zero(self):
        """Parçalama boşaltması (TSO) açıkken IP toplam uzunluğu 0 görünebilir."""
        packet = bytearray(tcp4(LOCAL, GAME, 1, 2))
        packet[2:4] = b"\0\0"
        frame = sll2(bytes(packet))
        data = bytearray(pcap_bytes(276, [(1000, frame)]))
        struct.pack_into("<I", data, 24 + 12, len(frame) + 1400)     # orig_len büyük
        [pkt] = list(read_pcap(self.write("z.pcap", bytes(data))))
        self.assertEqual(pkt.payload_len, 1400)


# --- çözümleme ------------------------------------------------------------------

def pkt(ts, incoming=True, proto="tcp", flags=ACK, seq=0, ack=0, win=1000, payload_len=0,
        peer=(GAME, 13328), local_port=40000):
    if incoming:
        src, sport, dst, dport = peer[0], peer[1], LOCAL, local_port
    else:
        src, sport, dst, dport = LOCAL, local_port, peer[0], peer[1]
    if proto == "udp":
        flags = seq = ack = win = 0
    return Packet(ts, src, dst, proto, sport, dport, flags, seq, ack, win, payload_len)


class AnalyzeWindowTest(unittest.TestCase):
    def analyze(self, packets, start=1000, end=10_000):
        return analyze_window(packets, PEERS, start, end)

    def test_counts_and_longest_incoming_gap_only_between_game_packets(self):
        packets = [
            pkt(1000), pkt(1200), pkt(4200), pkt(4300),           # en uzun boşluk 3000
            pkt(2000, incoming=False), pkt(3000, incoming=False),  # giden: boşluğu bölmez
            pkt(5000, peer=("198.51.100.7", 13328)),               # oyun karşı adresi değil
            pkt(500), pkt(9500 + 1000),                            # pencere dışı
        ]
        result = self.analyze(packets)
        self.assertEqual(result["paket_gelen"], 4)
        self.assertEqual(result["paket_giden"], 2)
        self.assertEqual(result["en_uzun_gelen_bosluk_ms"], 3000)

    def test_gap_is_zero_with_fewer_than_two_incoming_packets(self):
        self.assertEqual(self.analyze([pkt(2000)])["en_uzun_gelen_bosluk_ms"], 0)
        self.assertEqual(self.analyze([])["en_uzun_gelen_bosluk_ms"], 0)

    def test_unordered_input_is_sorted_for_gap(self):
        packets = [pkt(4200), pkt(1000), pkt(1200)]
        self.assertEqual(self.analyze(packets)["en_uzun_gelen_bosluk_ms"], 3000)

    def test_analyze_gap_retrans_dupack_zero_window(self):
        packets = [
            pkt(1000, incoming=False, seq=100, payload_len=50),
            pkt(1100, incoming=False, seq=100, payload_len=50),     # yeniden gönderim
            pkt(1200, incoming=False, seq=150, payload_len=50),     # yeni veri
            pkt(1300, incoming=False, seq=100, payload_len=0, ack=1),   # yüksüz: sayılmaz
            pkt(2000, incoming=False, ack=500),                     # 1. onay
            pkt(2100, incoming=False, ack=500),                     # 2.
            pkt(2200, incoming=False, ack=500),                     # 3. -> yinelenen
            pkt(2300, incoming=False, ack=500),                     # 4. -> yinelenen
            pkt(2400, incoming=False, ack=501),                     # yeni onay: seri sıfırlanır
            pkt(2500, incoming=False, ack=501),
            pkt(3000, win=0),                                       # sıfır pencere
            pkt(3100, flags=RST | ACK),
            pkt(3200, flags=FIN | ACK),
            pkt(3300, flags=SYN | ACK, win=0),                      # SYN: sıfır pencere sayılmaz
        ]
        result = self.analyze(packets)
        self.assertEqual(result["yeniden_gonderim"], 1)
        self.assertEqual(result["yinelenen_onay"], 2)
        self.assertEqual(result["sifir_pencere"], 1)
        self.assertEqual(result["rst"], 1)
        self.assertEqual(result["fin"], 1)

    def test_retransmission_is_tracked_per_flow_and_direction(self):
        packets = [pkt(1000, incoming=False, seq=7, payload_len=10),
                   pkt(1100, incoming=True, seq=7, payload_len=10),          # öbür yön
                   pkt(1200, incoming=False, seq=7, payload_len=10, local_port=40001)]  # öbür akış
        self.assertEqual(self.analyze(packets)["yeniden_gonderim"], 0)

    def test_data_packet_breaks_duplicate_ack_run(self):
        packets = [pkt(1000, incoming=False, ack=9), pkt(1100, incoming=False, ack=9),
                   pkt(1200, incoming=False, ack=9, seq=1, payload_len=5),
                   pkt(1300, incoming=False, ack=9)]
        self.assertEqual(self.analyze(packets)["yinelenen_onay"], 0)

    def test_non_game_udp_counted(self):
        other = ("198.51.100.7", 3478)
        packets = [
            pkt(1500, proto="udp", peer=other), pkt(1600, incoming=False, proto="udp", peer=other),
            pkt(1700, proto="udp", peer=(GAME, 13329)),          # aynı adres, başka port
            pkt(1800, proto="udp", peer=(GAME, 13328)),          # oyun
            pkt(1900, proto="tcp", peer=other),                  # oyun dışı TCP: sayılmaz
            pkt(20_000, proto="udp", peer=other),                # pencere dışı
        ]
        result = self.analyze(packets)
        self.assertEqual(result["oyun_disi_udp_paket"], 3)
        self.assertEqual(result["paket_gelen"], 1)
        self.assertEqual(result["paket_giden"], 0)

    def test_warp_tunnel_udp_is_not_counted_as_non_game_udp(self):
        warp = ("162.159.192.1", 2408)
        packets = [pkt(1500, incoming=False, proto="udp", peer=warp),    # hedef 2408
                   pkt(1600, proto="udp", peer=warp),                    # kaynak 2408
                   pkt(1700, proto="udp", peer=("198.51.100.7", 3478))]
        result = self.analyze(packets)
        self.assertEqual((result["tunel_udp_paket"], result["oyun_disi_udp_paket"]), (2, 1))
        self.assertEqual((result["paket_gelen"], result["paket_giden"]), (0, 0))

    def test_empty_input_gives_all_zero_keys(self):
        result = self.analyze([])
        self.assertEqual(set(result), {
            "paket_gelen", "paket_giden", "en_uzun_gelen_bosluk_ms", "yeniden_gonderim",
            "yinelenen_onay", "sifir_pencere", "rst", "fin", "oyun_disi_udp_paket",
            "tunel_udp_paket"})
        self.assertTrue(all(value == 0 for value in result.values()))

    def test_accepts_a_generator(self):
        result = self.analyze(pkt(1000 + i * 100) for i in range(3))
        self.assertEqual(result["paket_gelen"], 3)


if __name__ == "__main__":
    unittest.main()
