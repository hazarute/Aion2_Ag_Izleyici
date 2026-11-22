"""Sistemden yalnızca okuma yapar: `ss`, varsayılan rota ve WARP durumu.

Hiçbir okuyucu istisna fırlatmaz; hata durumunda `""`, `None` veya `"unknown"` döner.
"""

import re
import socket
import struct
import subprocess

SS_COMMAND = ["ss", "-tinpH"]
WARP_COMMAND = ["warp-cli", "status"]
ROUTE_PATH = "/proc/net/route"
_TIMEOUT_S = 3

_WARP_STATUS_RE = re.compile(r"Status update:\s*([A-Za-z]+)", re.IGNORECASE)
_WARP_STATES = {"connected", "disconnected", "connecting"}
# warp-svc kapalıyken warp-cli'nin yazdığı mesaj (küçük harfle karşılaştırılır).
_WARP_DAEMON_DOWN = "unable to connect to the cloudflarewarp daemon"


def _run(command, runner) -> str | None:
    """Komutu çalıştırır; başarısızlıkta None döner.

    `errors="replace"`: geçersiz UTF-8 baytları (ör. 15 bayta kesilmiş süreç adları)
    çözme hatası yerine yerine koyma karakterine dönüşür. UnicodeDecodeError bir
    ValueError alt sınıfıdır; yine de sızarsa burada yakalanır.
    """
    try:
        result = runner(
            command,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if result.returncode != 0:
        return None
    return result.stdout or ""


def read_ss(runner=subprocess.run) -> str:
    output = _run(SS_COMMAND, runner)
    return "" if output is None else output


def parse_default_gateway(route_text: str) -> str | None:
    for line in route_text.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 4 or fields[1] != "00000000":
            continue
        try:
            if not int(fields[3], 16) & 0x2:
                continue
            return socket.inet_ntoa(struct.pack("<L", int(fields[2], 16)))
        except (ValueError, struct.error):
            continue
    return None


def read_default_gateway(path: str = ROUTE_PATH) -> str | None:
    try:
        with open(path, encoding="utf-8") as handle:
            return parse_default_gateway(handle.read())
    except OSError:
        return None


def parse_default_route_iface(route_text: str) -> str | None:
    """Varsayılan rotanın (en düşük metrikli) çıkış arayüzü adı; yoksa None."""
    best: tuple[int, str] | None = None
    for line in route_text.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 7 or fields[1] != "00000000":
            continue
        try:
            if not int(fields[3], 16) & 0x2:
                continue
            metric = int(fields[6])
        except ValueError:
            continue
        if best is None or metric < best[0]:
            best = (metric, fields[0])
    return None if best is None else best[1]


def read_default_route_iface(path: str = ROUTE_PATH) -> str | None:
    try:
        with open(path, encoding="utf-8") as handle:
            return parse_default_route_iface(handle.read())
    except OSError:
        return None


def parse_warp_status(text: str) -> str:
    match = _WARP_STATUS_RE.search(text)
    if match is None:
        return "unknown"
    state = match.group(1).lower()
    return state if state in _WARP_STATES else "unknown"


def read_warp_status(runner=subprocess.run) -> str:
    """WARP durumunu okur; istisna fırlatmaz.

    Servis çalışmıyorsa (warp-cli daemon'a bağlanamıyor) ya da warp-cli hiç kurulu
    değilse trafik tünelden geçemez: `"disconnected"`. Diğer hatalar `"unknown"`.
    """
    try:
        result = runner(
            WARP_COMMAND,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=_TIMEOUT_S,
        )
    except FileNotFoundError:
        return "disconnected"
    except (OSError, subprocess.SubprocessError, ValueError):
        return "unknown"
    if result.returncode != 0:
        combined = f"{result.stdout or ''}\n{result.stderr or ''}".lower()
        return "disconnected" if _WARP_DAEMON_DOWN in combined else "unknown"
    return parse_warp_status(result.stdout or "")
