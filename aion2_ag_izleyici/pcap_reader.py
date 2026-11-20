"""Başlık kayıtlı (klasik) pcap dosyalarını okuma ve kırmızı an penceresini çözümleme (Faz 2).

Yalnız standart kütüphane. Paket kaydı `-s 96` ile alınır: yük kesilmiştir, bu yüzden yük
uzunluğu yakalanan bayttan değil IP/UDP başlığındaki uzunluklardan hesaplanır. Yazılmakta olan
dosyanın yarım son kaydı sessizce atlanır.
"""

import ipaddress
import logging
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator, Optional

log = logging.getLogger("aion2_ag_izleyici")

# Başlangıçtaki 4 baytın (dosyada olduğu gibi) bayt sırasını ve zaman çözünürlüğünü verir.
_MAGICS = {
    b"\xd4\xc3\xb2\xa1": ("<", False),
    b"\xa1\xb2\xc3\xd4": (">", False),
    b"\x4d\x3c\xb2\xa1": ("<", True),
    b"\xa1\xb2\x3c\x4d": (">", True),
}
_GLOBAL_HEADER = 24
_RECORD_HEADER = 16
_MAX_RECORD = 262_144          # bundan büyük kayıt bozuk dosyadır; okuma orada durur

LINK_ETHERNET, LINK_RAW, LINK_LINUX_SLL, LINK_LINUX_SLL2 = 1, 101, 113, 276
_ETH_IPV4, _ETH_IPV6, _ETH_VLAN = 0x0800, 0x86DD, 0x8100

# WARP'ın şifreli WireGuard tüneli fiziksel arayüzde UDP olarak görünür; oyun dışı UDP sayılmaz.
WARP_TUNNEL_UDP_PORTS = frozenset({2408})

FLAG_FIN, FLAG_SYN, FLAG_RST, FLAG_ACK = 0x01, 0x02, 0x04, 0x10


@dataclass(frozen=True)
class Packet:
    ts_ms: int
    src: str
    dst: str
    proto: str            # "tcp" | "udp"
    sport: int
    dport: int
    flags: int            # TCP bayrakları; UDP için 0
    seq: int
    ack: int
    win: int
    payload_len: int


def _parse_global_header(head: bytes) -> Optional[tuple[str, bool, int]]:
    """(bayt sırası, nanosaniye mi, bağlantı türü) ya da tanınmıyorsa None."""
    if len(head) < _GLOBAL_HEADER:
        return None
    magic = _MAGICS.get(head[:4])
    if magic is None:
        return None
    endian, nano = magic
    linktype = struct.unpack_from(endian + "I", head, 20)[0] & 0x0FFFFFFF
    return endian, nano, linktype


def first_timestamp_ms(path: Path) -> Optional[int]:
    """Dosyadaki ilk kaydın zamanı (ms); dosya boşsa/başlık yarımsa/tanınmıyorsa None."""
    try:
        with open(path, "rb") as handle:
            head = handle.read(_GLOBAL_HEADER + _RECORD_HEADER)
    except OSError:
        return None
    if len(head) < _GLOBAL_HEADER + _RECORD_HEADER:
        return None
    parsed = _parse_global_header(head)
    if parsed is None:
        log.warning("Paket kaydı dosyası tanınmadı (sihirli sayı): %s", Path(path).name)
        return None
    endian, nano, _linktype = parsed
    sec, frac = struct.unpack_from(endian + "II", head, _GLOBAL_HEADER)
    return sec * 1000 + (frac // 1_000_000 if nano else frac // 1000)


def read_pcap(path: Path) -> Iterator[Packet]:
    """`path` dosyasındaki TCP/UDP paketleri (IPv4/IPv6), dosya sırasıyla."""
    try:
        data = Path(path).read_bytes()
    except OSError as exc:
        log.warning("Paket kaydı dosyası okunamadı (%s): %s", Path(path).name, exc)
        return
    if len(data) < _GLOBAL_HEADER:
        return                      # henüz başlığı yazılmamış dosya
    parsed = _parse_global_header(data)
    if parsed is None:
        log.warning("Paket kaydı dosyası tanınmadı (sihirli sayı): %s", Path(path).name)
        return
    endian, nano, linktype = parsed
    link_len = _link_header_length(linktype)
    if link_len is None:
        log.warning("Desteklenmeyen paket kaydı bağlantı türü %d: %s", linktype, Path(path).name)
        return
    divisor = 1_000_000 if nano else 1000
    record = struct.Struct(endian + "IIII")
    offset, size = _GLOBAL_HEADER, len(data)
    while offset + _RECORD_HEADER <= size:
        sec, frac, incl_len, orig_len = record.unpack_from(data, offset)
        offset += _RECORD_HEADER
        if incl_len > _MAX_RECORD or offset + incl_len > size:
            return                  # yarım ya da bozuk son kayıt
        packet = _parse_frame(data, offset, incl_len, orig_len, linktype,
                              sec * 1000 + frac // divisor)
        offset += incl_len
        if packet is not None:
            yield packet


def _link_header_length(linktype: int) -> Optional[int]:
    return {LINK_ETHERNET: 14, LINK_RAW: 0, LINK_LINUX_SLL: 16, LINK_LINUX_SLL2: 20}.get(linktype)


def _parse_frame(data: bytes, offset: int, incl_len: int, orig_len: int, linktype: int,
                 ts_ms: int) -> Optional[Packet]:
    end = offset + incl_len
    start = offset
    if linktype == LINK_ETHERNET:
        if incl_len < 14:
            return None
        ethertype = struct.unpack_from("!H", data, offset + 12)[0]
        start += 14
        while ethertype == _ETH_VLAN and start + 4 <= end:
            ethertype = struct.unpack_from("!H", data, start + 2)[0]
            start += 4
    elif linktype == LINK_LINUX_SLL:
        if incl_len < 16:
            return None
        ethertype = struct.unpack_from("!H", data, offset + 14)[0]
        start += 16
    elif linktype == LINK_LINUX_SLL2:
        if incl_len < 20:
            return None
        ethertype = struct.unpack_from("!H", data, offset)[0]
        start += 20
    else:                           # RAW: sürümü ilk yarım bayt söyler
        if incl_len < 1:
            return None
        ethertype = {4: _ETH_IPV4, 6: _ETH_IPV6}.get(data[offset] >> 4, 0)
    l2_len = start - offset
    if ethertype == _ETH_IPV4:
        return _parse_ipv4(data, start, end, orig_len - l2_len, ts_ms)
    if ethertype == _ETH_IPV6:
        return _parse_ipv6(data, start, end, orig_len - l2_len, ts_ms)
    return None


def _parse_ipv4(data: bytes, start: int, end: int, l3_orig_len: int, ts_ms: int) -> Optional[Packet]:
    if end - start < 20:
        return None
    ihl = (data[start] & 0x0F) * 4
    total_len = struct.unpack_from("!H", data, start + 2)[0]
    frag = struct.unpack_from("!H", data, start + 6)[0] & 0x1FFF
    proto = data[start + 9]
    if ihl < 20 or frag != 0 or proto not in (6, 17) or end - start < ihl:
        return None
    if total_len == 0:              # parçalama boşaltması: gerçek uzunluk yakalama başlığında
        total_len = l3_orig_len
    src = ".".join(str(b) for b in data[start + 12:start + 16])
    dst = ".".join(str(b) for b in data[start + 16:start + 20])
    return _parse_l4(data, start + ihl, end, total_len - ihl, proto, src, dst, ts_ms)


def _parse_ipv6(data: bytes, start: int, end: int, l3_orig_len: int, ts_ms: int) -> Optional[Packet]:
    if end - start < 40:
        return None
    payload_len = struct.unpack_from("!H", data, start + 4)[0]
    proto = data[start + 6]
    if proto not in (6, 17):        # uzantı başlıkları desteklenmez
        return None
    if payload_len == 0:
        payload_len = l3_orig_len - 40
    src = _ipv6_text(data[start + 8:start + 24])
    dst = _ipv6_text(data[start + 24:start + 40])
    return _parse_l4(data, start + 40, end, payload_len, proto, src, dst, ts_ms)


def _ipv6_text(raw: bytes) -> str:
    return str(ipaddress.IPv6Address(bytes(raw)))


def _parse_l4(data: bytes, start: int, end: int, l4_len: int, proto: int, src: str, dst: str,
              ts_ms: int) -> Optional[Packet]:
    if proto == 17:
        if end - start < 8:
            return None
        sport, dport, length = struct.unpack_from("!HHH", data, start)
        return Packet(ts_ms, src, dst, "udp", sport, dport, 0, 0, 0, 0,
                      max(0, (length or l4_len) - 8))
    if end - start < 20:
        return None
    sport, dport, seq, ack, offset_byte, flags, win = struct.unpack_from("!HHIIBBH", data, start)
    header_len = (offset_byte >> 4) * 4
    return Packet(ts_ms, src, dst, "tcp", sport, dport, flags, seq, ack, win,
                  max(0, l4_len - header_len))


def analyze_window(packets: Iterable[Packet], game_peers: set[tuple[str, int]],
                   start_ms: int, end_ms: int) -> dict:
    """[start_ms, end_ms] penceresindeki paketlerden kalite göstergeleri.

    Oyun paketi: karşı adresi `game_peers` içindeki TCP/UDP paketi (gelen: kaynak, giden: hedef).
    Oyun dışı UDP ayrıca sayılır (WARP tüneli portlarındaki UDP `tunel_udp_paket` altında);
    oyun dışı TCP yok sayılır. Boşluk yalnız oyun karşı
    adreslerinden gelen paketler arasındadır.
    """
    window = sorted((p for p in packets if start_ms <= p.ts_ms <= end_ms), key=lambda p: p.ts_ms)
    result = {"paket_gelen": 0, "paket_giden": 0, "en_uzun_gelen_bosluk_ms": 0,
              "yeniden_gonderim": 0, "yinelenen_onay": 0, "sifir_pencere": 0,
              "rst": 0, "fin": 0, "oyun_disi_udp_paket": 0, "tunel_udp_paket": 0}
    last_incoming: Optional[int] = None
    seen_seq: dict[tuple, set[int]] = {}
    ack_run: dict[tuple, tuple[int, int]] = {}      # akış -> (son onay, art arda sayısı)
    for p in window:
        incoming = (p.src, p.sport) in game_peers
        outgoing = (p.dst, p.dport) in game_peers
        if not incoming and not outgoing:
            if p.proto == "udp":
                tunnel = p.sport in WARP_TUNNEL_UDP_PORTS or p.dport in WARP_TUNNEL_UDP_PORTS
                result["tunel_udp_paket" if tunnel else "oyun_disi_udp_paket"] += 1
            continue
        if incoming:
            result["paket_gelen"] += 1
            if last_incoming is not None:
                result["en_uzun_gelen_bosluk_ms"] = max(
                    result["en_uzun_gelen_bosluk_ms"], p.ts_ms - last_incoming)
            last_incoming = p.ts_ms
        else:
            result["paket_giden"] += 1
        if p.proto != "tcp":
            continue
        flow = (p.src, p.sport, p.dst, p.dport)
        if p.flags & FLAG_RST:
            result["rst"] += 1
        if p.flags & FLAG_FIN:
            result["fin"] += 1
        if p.win == 0 and not p.flags & (FLAG_SYN | FLAG_RST):
            result["sifir_pencere"] += 1
        if p.payload_len > 0:
            seen = seen_seq.setdefault(flow, set())
            if p.seq in seen:
                result["yeniden_gonderim"] += 1
            seen.add(p.seq)
            ack_run.pop(flow, None)
        elif p.flags & FLAG_ACK and not p.flags & (FLAG_SYN | FLAG_FIN | FLAG_RST):
            last_ack, run = ack_run.get(flow, (None, 0))
            run = run + 1 if last_ack == p.ack else 1
            ack_run[flow] = (p.ack, run)
            if run >= 3:
                result["yinelenen_onay"] += 1
        else:
            ack_run.pop(flow, None)
    return result
