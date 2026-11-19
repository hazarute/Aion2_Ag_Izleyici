"""Oyunun UDP trafiğini yalnızca okuyarak keşfeden araç (salt-okuma).

Kullanım: python3 tools/udp_kesif.py --sure 60

Bu araç paket göndermez, soket açmaz, sistem ayarına dokunmaz. Yalnızca şunları okur:
`ss -uanpH`, `ss -tinpH` (proje okuyucusuyla), `ip route get <adres>`,
`ip -br addr show dev <arayüz>` ve /sys/class/net/<arayüz>/statistics/ dosyaları.
"""

import argparse
import ipaddress
import re
import subprocess
import sys
import time
from collections.abc import Collection, Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from aion2_ag_izleyici.ss_parser import TcpSocketInfo, find_game_sockets, parse_ss_tinp  # noqa: E402
from aion2_ag_izleyici.system_readers import read_ss  # noqa: E402

GAME_PROCESS_NAMES = {"GameThread"}
SS_UDP_COMMAND = ["ss", "-uanpH"]
SAMPLES_PER_SECOND = 5
_TIMEOUT_S = 3
_IFACE_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.@-]{0,31}$")
_PROCESS_NAME_RE = re.compile(r'\("([^"]*)"')


# --- Saf ayrıştırıcılar -----------------------------------------------------------


def parse_udp_sockets(text: str, process_names: Collection[str]) -> list[dict]:
    """`ss -uanpH` çıktısından, adı verilen süreçlere ait UDP soketlerini döndürür."""
    wanted = set(process_names)
    sockets: list[dict] = []
    for line in text.splitlines():
        parts = line.split(None, 5)
        if len(parts) < 6:
            continue
        _state, recv_q, send_q, local, peer, users = parts
        if not wanted.intersection(_PROCESS_NAME_RE.findall(users)):
            continue
        try:
            recv_value, send_value = int(recv_q), int(send_q)
        except ValueError:
            continue
        sockets.append(
            {"local": local, "peer": peer, "recv_q": recv_value, "send_q": send_value}
        )
    return sockets


def estimate_udp_packets(
    iface_delta: tuple[int, int], tcp_seg_delta: tuple[int, int], seconds: float
) -> dict:
    """Arayüz paket farkından TCP segment farkını çıkarıp saniyeye böler (negatif -> 0)."""
    if seconds <= 0:
        return {"tx_per_s": 0.0, "rx_per_s": 0.0}
    tx = max(0, iface_delta[0] - tcp_seg_delta[0])
    rx = max(0, iface_delta[1] - tcp_seg_delta[1])
    return {"tx_per_s": tx / seconds, "rx_per_s": rx / seconds}


def is_wildcard_peer(peer: str) -> bool:
    return peer.rpartition(":")[2] == "*"


def parse_route_dev(text: str) -> str | None:
    """`ip route get` çıktısındaki `dev <arayüz>` alanını döndürür."""
    tokens = text.split()
    for index, token in enumerate(tokens[:-1]):
        if token == "dev" and _IFACE_RE.match(tokens[index + 1]):
            return tokens[index + 1]
    return None


def parse_addr_brief(text: str) -> list[str]:
    """`ip -br addr show dev X` çıktısındaki adresleri (önek uzunluğu olmadan) döndürür."""
    addresses: list[str] = []
    for line in text.splitlines():
        for token in line.split()[2:]:
            host = token.partition("/")[0]
            try:
                ipaddress.ip_address(host)
            except ValueError:
                continue
            addresses.append(host)
    return addresses


# --- Salt-okuma komut çalıştırma ------------------------------------------------


def _valid_address(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return False
    return True


def command_allowed(command: list[str]) -> bool:
    """Yalnızca bu aracın kullandığı üç salt-okuma komut biçimine izin verir."""
    if command == SS_UDP_COMMAND:
        return True
    if len(command) == 4 and command[:3] == ["ip", "route", "get"]:
        return _valid_address(command[3])
    if len(command) == 6 and command[:5] == ["ip", "-br", "addr", "show", "dev"]:
        return _IFACE_RE.match(command[5]) is not None
    return False


def _run_readonly(command: list[str]) -> str:
    """İzin verilen komutu çalıştırır; yasak komut veya her türlü hatada "" döner."""
    if not command_allowed(command):
        return ""
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, errors="replace", timeout=_TIMEOUT_S
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return ""
    return result.stdout or "" if result.returncode == 0 else ""


def read_ss_udp() -> str:
    return _run_readonly(SS_UDP_COMMAND)


def read_route_dev(address: str) -> str | None:
    return parse_route_dev(_run_readonly(["ip", "route", "get", address]))


def read_iface_addresses(iface: str) -> list[str]:
    return parse_addr_brief(_run_readonly(["ip", "-br", "addr", "show", "dev", iface]))


def read_iface_packets(iface: str) -> tuple[int, int] | None:
    """(tx_packets, rx_packets) sayaçlarını okur; okunamazsa None."""
    if not _IFACE_RE.match(iface):
        return None
    base = Path("/sys/class/net") / iface / "statistics"
    try:
        tx = int((base / "tx_packets").read_text(encoding="utf-8"))
        rx = int((base / "rx_packets").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return tx, rx


def tcp_segment_delta(
    start_sockets: Iterable[TcpSocketInfo],
    end_sockets: Iterable[TcpSocketInfo],
    addresses: Collection[str],
) -> tuple[int, int]:
    """Süre içinde yerel adresi `addresses` içinde olan TCP soketlerinin (giden, gelen) segment farkı.

    Fark soket başına hesaplanır (anahtar: yerel/karşı adres ve port):
    iki görüntüde de olan soket için son - ilk (negatifse 0), yalnızca sonda olan soket için
    son değer, yalnızca başta olan (süre içinde kapanan) soket için hiçbir şey.
    """
    wanted = {ipaddress.ip_address(a) for a in addresses if _valid_address(a)}

    def snapshot(sockets: Iterable[TcpSocketInfo]) -> dict[tuple, TcpSocketInfo]:
        result = {}
        for sock in sockets:
            if not _valid_address(sock.local_ip):
                continue
            if ipaddress.ip_address(sock.local_ip) not in wanted:
                continue
            result[(sock.local_ip, sock.local_port, sock.peer_ip, sock.peer_port)] = sock
        return result

    before = snapshot(start_sockets)
    out_total = in_total = 0
    for key, sock in snapshot(end_sockets).items():
        old = before.get(key)
        old_out, old_in = (old.segs_out, old.segs_in) if old else (0, 0)
        out_total += max(0, sock.segs_out - old_out)
        in_total += max(0, sock.segs_in - old_in)
    return out_total, in_total


# --- Keşif --------------------------------------------------------------------------


def discover(seconds: float, sleep=time.sleep, clock=time.monotonic) -> dict | None:
    """Oyun yoksa None; varsa ölçüm sonuçlarını sözlük olarak döndürür."""
    start_tcp_text = read_ss()
    game = find_game_sockets(parse_ss_tinp(start_tcp_text), GAME_PROCESS_NAMES)
    if not game:
        return None

    main_peer = next(iter(game.values())).peer_ip
    iface = read_route_dev(main_peer) if _valid_address(main_peer) else None
    addresses = read_iface_addresses(iface) if iface else []
    start_counters = read_iface_packets(iface) if iface else None
    started = clock()

    bound_seen: set[str] = set()
    connected: set[str] = set()
    peers: set[str] = set()
    queued: set[str] = set()
    max_bound = samples = ss_failures = 0
    deadline = started + seconds
    while True:
        text = read_ss_udp()
        samples += 1
        if not text.strip():
            ss_failures += 1
        socks = parse_udp_sockets(text, GAME_PROCESS_NAMES)
        max_bound = max(max_bound, len(socks))
        for sock in socks:
            pair = f'{sock["local"]} -> {sock["peer"]}'
            bound_seen.add(pair)
            if not is_wildcard_peer(sock["peer"]):
                connected.add(pair)
                peers.add(sock["peer"])
            if sock["recv_q"] or sock["send_q"]:
                queued.add(pair)
        if clock() >= deadline:
            break
        sleep(1.0 / SAMPLES_PER_SECOND)

    elapsed = clock() - started
    end_counters = read_iface_packets(iface) if iface else None
    end_tcp_text = read_ss()

    iface_info = estimate = None
    if iface and start_counters and end_counters and addresses and end_tcp_text:
        iface_delta = (end_counters[0] - start_counters[0], end_counters[1] - start_counters[1])
        seg_delta = tcp_segment_delta(
            parse_ss_tinp(start_tcp_text), parse_ss_tinp(end_tcp_text), addresses
        )
        estimate = estimate_udp_packets(iface_delta, seg_delta, elapsed)
        iface_info = {"name": iface, "iface_delta": iface_delta, "tcp_delta": seg_delta}
    return {
        "seconds": elapsed,
        "samples": samples,
        "max_bound": max_bound,
        "unique_sockets": len(bound_seen),
        "connected": connected,
        "peers": peers,
        "queued": len(queued),
        "ss_failures": ss_failures,
        "iface_name": iface,
        "iface": iface_info,
        "estimate": estimate,
    }


# --- Türkçe rapor -------------------------------------------------------------------


def format_report(data: dict | None) -> str:
    if data is None:
        return (
            "Oyun şu anda çalışmıyor gibi görünüyor (GameThread adlı süreçte kurulu bir "
            "bağlantı bulunamadı).\nOyunu açıp oyun dünyasına girdikten sonra aracı tekrar çalıştırın."
        )
    lines = [
        f"UDP keşfi (yalnızca okuma): {data['seconds']:.0f} saniye, {data['samples']} okuma.",
        "",
    ]
    if data["ss_failures"] == data["samples"]:
        lines.append("UYARI: UDP soket listesi hiç okunamadı; aşağıdaki UDP sayıları geçersizdir.")
    elif data["ss_failures"]:
        lines.append(f"Not: {data['ss_failures']} okumada UDP soket listesi alınamadı.")
    lines.append(f"Oyunun UDP soket sayısı (aynı anda en çok): {data['max_bound']}")
    lines.append(f"Karşı adresi belli (bağlı) UDP soket sayısı: {len(data['connected'])}")
    if data["peers"]:
        lines.append("Görülen karşı adresler:")
        lines.extend(f"  - {peer}" for peer in sorted(data["peers"]))
    else:
        lines.append("Görülen karşı adresler: yok (soketlerin hiçbirinin karşı adresi belli değil)")
    lines.append(f"Kuyruğu (Recv-Q/Send-Q) hiç dolan soket sayısı: {data['queued']}")
    lines.append("")
    estimate = data["estimate"]
    if estimate is None:
        reason = (
            "oyunun ağ arayüzü belirlenemedi"
            if not data["iface_name"]
            else f"{data['iface_name']} arayüzünün sayaçları veya adresleri okunamadı"
        )
        lines.append(f"TCP dışı paket tahmini yapılamadı: {reason}.")
    else:
        lines.append(f"Oyunun kullandığı arayüz: {data['iface']['name']}")
        lines.append(
            "Tahmini TCP dışı paket hızı (UDP ve diğer): "
            f"giden {estimate['tx_per_s']:.1f} paket/sn, gelen {estimate['rx_per_s']:.1f} paket/sn"
        )
    lines.append("")
    lines.append(
        "Tahminin sınırı: arayüzdeki bütün paketlerden TCP segmentleri çıkarıldığı için sonuca "
        "WARP'ın kendi denetim trafiği ve aynı arayüzü kullanan diğer programlar da karışabilir; "
        "ölçüm sırasında açılan veya kapanan bağlantılar da tahmini biraz şaşırtabilir. "
        "Kesin bir UDP ölçümü değildir."
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Oyunun UDP trafiğini yalnızca okuyarak keşfeder.")
    parser.add_argument("--sure", type=float, default=60.0, help="ölçüm süresi (saniye), varsayılan 60")
    args = parser.parse_args(argv)
    print(format_report(discover(max(args.sure, 0.0))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
