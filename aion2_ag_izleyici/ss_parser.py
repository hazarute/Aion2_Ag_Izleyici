"""`ss -tinpH` çıktısını ayrıştırır (yalnızca metin işler, sistemle konuşmaz)."""

import ipaddress
import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass

_PROCESS_NAME_RE = re.compile(r'\("([^"]*)"')
_PID_RE = re.compile(r"pid=(\d+)")
_DELIVERY_RATE_RE = re.compile(r"(?:^|\s)delivery_rate\s+(\d+(?:\.\d+)?)([KMG]?)bps(?:\s|$)")
_RATE_MULTIPLIERS = {"": 1.0, "K": 1e3, "M": 1e6, "G": 1e9}


@dataclass(frozen=True)
class TcpSocketInfo:
    state: str
    local_ip: str
    local_port: int
    peer_ip: str
    peer_port: int
    processes: tuple[str, ...]
    rtt_ms: float | None
    rttvar_ms: float | None
    retrans_total: int
    data_segs_out: int
    segs_out: int
    segs_in: int
    lastrcv_ms: int | None
    pids: tuple[int, ...] = ()
    bytes_received: int | None = None
    bytes_acked: int | None = None
    lastsnd_ms: int | None = None
    minrtt_ms: float | None = None
    delivery_rate_bps: float | None = None


def _split_address(text: str) -> tuple[str, int]:
    host, _, port = text.rpartition(":")
    return host.strip("[]"), int(port)


def _parse_processes(text: str) -> tuple[str, ...]:
    return tuple(_PROCESS_NAME_RE.findall(text))


def _parse_tokens(detail: str) -> dict[str, str]:
    """İkinci satırdaki `anahtar:değer` belirteçlerini tam ad eşleşmesiyle toplar."""
    tokens: dict[str, str] = {}
    for token in detail.split():
        key, sep, value = token.partition(":")
        if sep and key not in tokens:
            tokens[key] = value
    return tokens


def _int_token(tokens: dict[str, str], key: str, default: int | None) -> int | None:
    try:
        return int(tokens[key])
    except (KeyError, ValueError):
        return default


def _float_token(tokens: dict[str, str], key: str) -> float | None:
    try:
        return float(tokens[key])
    except (KeyError, ValueError):
        return None


def _parse_delivery_rate(detail: str) -> float | None:
    """`delivery_rate 1.5Kbps` iki belirteçli biçimini bit/sn'ye çevirir."""
    match = _DELIVERY_RATE_RE.search(detail)
    if match is None:
        return None
    return float(match.group(1)) * _RATE_MULTIPLIERS[match.group(2)]


def _build_socket(header: str, detail: str) -> TcpSocketInfo | None:
    parts = header.split(None, 5)
    if len(parts) < 5:
        return None
    state, _recv_q, _send_q, local, peer = parts[:5]
    users = parts[5] if len(parts) > 5 else ""
    try:
        local_ip, local_port = _split_address(local)
        peer_ip, peer_port = _split_address(peer)
    except ValueError:
        return None

    tokens = _parse_tokens(detail)
    rtt_ms = rttvar_ms = None
    try:
        rtt_text, rttvar_text = tokens["rtt"].split("/")
        rtt_ms, rttvar_ms = float(rtt_text), float(rttvar_text)
    except (KeyError, ValueError):
        pass
    retrans_total = 0
    try:
        retrans_total = int(tokens["retrans"].split("/")[1])
    except (KeyError, IndexError, ValueError):
        pass

    return TcpSocketInfo(
        state=state,
        local_ip=local_ip,
        local_port=local_port,
        peer_ip=peer_ip,
        peer_port=peer_port,
        processes=_parse_processes(users),
        rtt_ms=rtt_ms,
        rttvar_ms=rttvar_ms,
        retrans_total=retrans_total,
        data_segs_out=_int_token(tokens, "data_segs_out", 0),
        segs_out=_int_token(tokens, "segs_out", 0),
        segs_in=_int_token(tokens, "segs_in", 0),
        lastrcv_ms=_int_token(tokens, "lastrcv", None),
        pids=tuple(int(pid) for pid in _PID_RE.findall(users)),
        bytes_received=_int_token(tokens, "bytes_received", None),
        bytes_acked=_int_token(tokens, "bytes_acked", None),
        lastsnd_ms=_int_token(tokens, "lastsnd", None),
        minrtt_ms=_float_token(tokens, "minrtt"),
        delivery_rate_bps=_parse_delivery_rate(detail),
    )


def parse_ss_tinp(text: str) -> list[TcpSocketInfo]:
    """Her soket bir başlık satırı ve girintili ayrıntı satır(lar)ından oluşur."""
    sockets: list[TcpSocketInfo] = []
    header: str | None = None
    detail_lines: list[str] = []

    def flush() -> None:
        if header is not None:
            sock = _build_socket(header, " ".join(detail_lines))
            if sock is not None:
                sockets.append(sock)

    for line in text.splitlines():
        if not line.strip():
            continue
        if line[0] in " \t":
            if header is not None:
                detail_lines.append(line)
            continue
        flush()
        header, detail_lines = line, []
    flush()
    return sockets


def _is_loopback(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip).is_loopback
    except ValueError:
        return False


def find_game_sockets(
    sockets: Iterable[TcpSocketInfo], process_names: Collection[str]
) -> dict[tuple[str, int], TcpSocketInfo]:
    """Oyun süreçlerine ait, loopback olmayan ESTAB soketleri karşı uca göre seçer."""
    wanted = set(process_names)
    found: dict[tuple[str, int], TcpSocketInfo] = {}
    for sock in sockets:
        if sock.state != "ESTAB" or not wanted.intersection(sock.processes):
            continue
        if _is_loopback(sock.peer_ip):
            continue
        key = (sock.peer_ip, sock.peer_port)
        current = found.get(key)
        if current is None or _recency(sock) < _recency(current):
            found[key] = sock
    return found


def _recency(sock: TcpSocketInfo) -> float:
    return float("inf") if sock.lastrcv_ms is None else sock.lastrcv_ms
