"""Aktif olcumler: TCP baglanti suresi, UDP DNS, ICMP ve ad cozumleme.

Tum olcumler sistemin varsayilan rotasini kullanir; arayuz veya kaynak adresi
secimi yapilmaz. Hicbir olcum veri gondermez (DNS sorgusu ve ICMP echo haric).
"""

import errno
import ipaddress
import os
import random
import socket
import struct
import time
from dataclasses import dataclass

PROBE_TIMEOUT_S = 2.0
_FAILURE_TTL_S = 30.0

_TIMEOUT_ERRNOS = frozenset(
    {errno.EAGAIN, errno.EWOULDBLOCK, errno.ETIMEDOUT, errno.EINPROGRESS}
)


@dataclass(frozen=True)
class ProbeResult:
    ok: bool
    rtt_ms: float | None
    error: str | None


def _fail(error: str) -> ProbeResult:
    return ProbeResult(ok=False, rtt_ms=None, error=error)


def _ok(started: float) -> ProbeResult:
    return ProbeResult(
        ok=True, rtt_ms=(time.perf_counter() - started) * 1000.0, error=None
    )


# --- TCP ---------------------------------------------------------------


def tcp_connect_probe(
    ip: str, port: int, timeout_s: float = PROBE_TIMEOUT_S
) -> ProbeResult:
    """TCP el sikismasi suresini olcer; baglaninca veri gondermeden kapatir.

    ECONNREFUSED da basari sayilir: karsi tarafin RST yaniti bir gidis-donus
    olcumudur.
    """
    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout_s)
        started = time.perf_counter()
        try:
            code = sock.connect_ex((ip, port))
        except (socket.timeout, TimeoutError):
            return _fail("zaman aşımı")
        if code == 0 or code == errno.ECONNREFUSED:
            return _ok(started)
        if code in _TIMEOUT_ERRNOS:
            return _fail("zaman aşımı")
        return _fail("bağlantı hatası")
    except OSError:
        return _fail("bağlantı hatası")
    finally:
        if sock is not None:
            sock.close()


# --- UDP DNS -----------------------------------------------------------


def build_dns_query(qid: int, qname: str) -> bytes:
    """Tek soruluk (tip A, sinif IN, RD acik) DNS sorgusu uretir."""
    header = struct.pack("!HHHHHH", qid & 0xFFFF, 0x0100, 1, 0, 0, 0)
    question = b""
    for label in qname.strip(".").split("."):
        raw = label.encode("ascii")
        if not 0 < len(raw) < 64:
            raise ValueError(f"gecersiz DNS etiketi: {label!r}")
        question += bytes([len(raw)]) + raw
    question += b"\x00" + struct.pack("!HH", 1, 1)
    return header + question


def dns_udp_probe(
    server_ip: str,
    timeout_s: float = PROBE_TIMEOUT_S,
    qname: str = "example.com",
    port: int = 53,
) -> ProbeResult:
    """DNS sunucusuna UDP sorgusu yollar, eslesen yanita kadar gecen sureyi olcer."""
    qid = random.randrange(0x10000)
    query = build_dns_query(qid, qname)
    expected_id = struct.pack("!H", qid)
    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        started = time.perf_counter()
        deadline = time.monotonic() + timeout_s
        sock.sendto(query, (server_ip, port))
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return _fail("zaman aşımı")
            sock.settimeout(remaining)
            try:
                data, _addr = sock.recvfrom(4096)
            except (socket.timeout, TimeoutError):
                return _fail("zaman aşımı")
            except ConnectionRefusedError:
                # ICMP port unreachable: karsi taraf yanit verdi ama DNS degil.
                return _fail("bağlantı reddedildi")
            if len(data) < 3:
                continue
            if data[:2] != expected_id:
                continue
            if not data[2] & 0x80:  # QR bayragi: yanit degil
                continue
            return _ok(started)
    except OSError:
        return _fail("ağ hatası")
    finally:
        if sock is not None:
            sock.close()


# --- ICMP --------------------------------------------------------------


def _icmp_checksum(data: bytes) -> int:
    if len(data) % 2:
        data += b"\x00"
    total = sum(struct.unpack(f"!{len(data) // 2}H", data))
    total = (total & 0xFFFF) + (total >> 16)
    total = (total & 0xFFFF) + (total >> 16)
    return ~total & 0xFFFF


def _build_icmp_echo(ident: int, seq: int, payload: bytes = b"aion2-ping") -> bytes:
    header = struct.pack("!BBHHH", 8, 0, 0, ident & 0xFFFF, seq & 0xFFFF)
    checksum = _icmp_checksum(header + payload)
    return struct.pack("!BBHHH", 8, 0, checksum, ident & 0xFFFF, seq & 0xFFFF) + payload


def icmp_probe(ip: str, timeout_s: float = PROBE_TIMEOUT_S) -> ProbeResult:
    """Yetkisiz ICMP echo (SOCK_DGRAM) ile gidis-donus suresini olcer."""
    seq = random.randrange(1, 0x10000)
    packet = _build_icmp_echo(os.getpid(), seq)
    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP)
        started = time.perf_counter()
        deadline = time.monotonic() + timeout_s
        sock.sendto(packet, (ip, 0))
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return _fail("zaman aşımı")
            sock.settimeout(remaining)
            try:
                data, _addr = sock.recvfrom(1024)
            except (socket.timeout, TimeoutError):
                return _fail("zaman aşımı")
            if len(data) < 8:
                continue
            icmp_type, _code, _csum, _ident, reply_seq = struct.unpack(
                "!BBHHH", data[:8]
            )
            # Cekirdek kimligi (identifier) yeniden yazar; sira numarasi korunur.
            if icmp_type == 0 and reply_seq == seq:
                return _ok(started)
    except PermissionError:
        return _fail("ICMP izni yok")
    except OSError:
        return _fail("ağ hatası")
    finally:
        if sock is not None:
            sock.close()


# --- Ad cozumleme -------------------------------------------------------


class Resolver:
    """IPv4 ad cozumleyici; basarilar ttl_s, hatalar 30 sn onbellekte tutulur."""

    def __init__(self, ttl_s: float = 300.0, resolve_fn=socket.getaddrinfo,
                 clock=time.monotonic):
        self._ttl_s = ttl_s
        self._resolve_fn = resolve_fn
        self._clock = clock
        self._cache: dict[str, tuple[float, str | None]] = {}

    def resolve(self, host: str) -> str | None:
        try:
            ipaddress.ip_address(host)
            return host
        except ValueError:
            pass
        now = self._clock()
        cached = self._cache.get(host)
        if cached is not None and now < cached[0]:
            return cached[1]
        try:
            infos = self._resolve_fn(
                host, None, socket.AF_INET, socket.SOCK_STREAM
            )
            address = infos[0][4][0] if infos else None
        except (OSError, UnicodeError):
            address = None
        ttl = self._ttl_s if address is not None else _FAILURE_TTL_S
        self._cache[host] = (now + ttl, address)
        return address
