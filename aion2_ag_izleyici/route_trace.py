"""Yetkisiz yol takibi (Faz 2): TTL sınırlı ICMP echo ile durak durak gecikme ve kayıp.

Yöntem: `SOCK_DGRAM`/`IPPROTO_ICMP` soketi (root gerekmez), her durak için `IP_TTL`,
`IP_RECVERR` açık. Yanıt ya hedeften gelen echo reply'dir ya da ara yönlendiricinin
ICMP "time exceeded" hatasıdır; ikincisi hata kuyruğundan (`MSG_ERRQUEUE`) okunur.

Oyun soketlerinin karşı adreslerine hiçbir paket gönderilmez: çözülen hedef adres
`game_ips` kümesindeyse o hedef atlanır.
"""

import logging
import os
import random
import socket
import statistics
import struct
import threading
import time
from dataclasses import dataclass
from typing import Callable

from .db import Database
from .probes import _build_icmp_echo
from .thresholds import LAYER_THRESHOLDS, AlertTracker

log = logging.getLogger("aion2_ag_izleyici")

# (etiket, ana makine): Frankfurt'ta tek konumlu (anycast olmayan) bir sunucu ve
# Türkiye içi tarafsız bir sunucu. Seçim gerekçesi docs/veritabani.md'dedir.
ROUTE_TARGETS: tuple[tuple[str, str], ...] = (
    ("frankfurt", "mirror.fra10.de.leaseweb.net"),
    ("turkiye", "www.ulakbim.gov.tr"),
)
ROUTE_INTERVAL_S = 300
ROUTE_EXTRA_MIN_GAP_S = 60
BASELINE_WINDOW_S = 24 * 3600
# Kötü bölge en az bu kadar yanıt veren durağa yayılmalı; tek duraklık kayıp bölgesi
# yalnız 3 denemenin 2'si kaybolduysa sayılır.
MIN_BAD_HOPS = 2
SINGLE_HOP_MIN_LOSS_PCT = 66.6
# Hedefe ulaşamayan bir takip, temel çizgi penceresinde aynı hedefe en az bu kadar takip
# ulaştıysa "yarıda kesildi" sayılır (hep ulaşılamayan hedefte uyarı üretilmez).
MIN_BASELINE_REACHED = 3

MAX_HOPS = 20
PROBES_PER_HOP = 3
PROBE_TIMEOUT_S = 1.0

MSG_ERRQUEUE = getattr(socket, "MSG_ERRQUEUE", 0x2000)
_IP_RECVERR = getattr(socket, "IP_RECVERR", 11)
_SO_EE_ORIGIN_ICMP = 2
_ICMP_TIME_EXCEEDED = 11
_ICMP_ECHO_REPLY = 0
# sock_extended_err: errno, origin, type, code, pad, info, data; ardından sockaddr_in
_EXTENDED_ERR = struct.Struct("=IBBBBII")
_SOCKADDR_IN = struct.Struct("=HH4s")


@dataclass(frozen=True)
class RouteHop:
    hop: int
    addr: str | None
    rtt_ms: float | None
    loss_pct: float


def parse_errqueue(ancdata) -> str | None:
    """Hata kuyruğu yardımcı verisinden ICMP time exceeded gönderenin adresini çıkarır."""
    for level, kind, data in ancdata:
        if level != socket.SOL_IP or kind != _IP_RECVERR:
            continue
        if len(data) < _EXTENDED_ERR.size + _SOCKADDR_IN.size:
            continue
        _errno, origin, icmp_type, *_rest = _EXTENDED_ERR.unpack_from(data)
        if origin != _SO_EE_ORIGIN_ICMP or icmp_type != _ICMP_TIME_EXCEEDED:
            continue
        family, _port, raw = _SOCKADDR_IN.unpack_from(data, _EXTENDED_ERR.size)
        if family != socket.AF_INET:
            continue
        return socket.inet_ntoa(raw)
    return None


def _icmp_socket() -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP)
    sock.setsockopt(socket.SOL_IP, _IP_RECVERR, 1)
    return sock


def _read_errqueue(sock) -> str | None:
    """Hata kuyruğundaki tek kaydı okur; boşsa None."""
    try:
        _data, ancdata, _flags, _addr = sock.recvmsg(
            1024, 512, MSG_ERRQUEUE | socket.MSG_DONTWAIT)
    except OSError:
        return None
    return parse_errqueue(ancdata)


def _drain_errqueue(sock) -> None:
    """Önceki denemelerden kalan hata kayıtlarını atar (yanlış durağa yazılmasın)."""
    for _ in range(64):
        try:
            sock.recvmsg(1024, 512, MSG_ERRQUEUE | socket.MSG_DONTWAIT)
        except OSError:
            return


def _probe_once(sock, dest_ip: str, seq: int, timeout_s: float,
                clock) -> tuple[str | None, float | None, bool]:
    """Tek deneme: (yanıtlayan adres, rtt_ms, hedefe ulaşıldı mı); yanıt yoksa (None, None, False)."""
    _drain_errqueue(sock)
    packet = _build_icmp_echo(os.getpid(), seq)
    started = clock()
    deadline = started + timeout_s
    try:
        sock.sendto(packet, (dest_ip, 0))
    except OSError:
        return None, None, False
    while True:
        remaining = deadline - clock()
        if remaining <= 0:
            return None, None, False
        sock.settimeout(remaining)
        try:
            data, addr = sock.recvfrom(1024)
        except (socket.timeout, TimeoutError):
            return None, None, False
        except OSError:
            # ICMP hatası bekliyor: gönderen adres hata kuyruğundadır.
            sender = _read_errqueue(sock)
            if sender is not None:
                return sender, (clock() - started) * 1000.0, False
            continue
        if len(data) < 8:
            continue
        icmp_type, _code, _csum, _ident, reply_seq = struct.unpack("!BBHHH", data[:8])
        if icmp_type == _ICMP_ECHO_REPLY and reply_seq == seq:
            return addr[0], (clock() - started) * 1000.0, True


def trace(dest_ip: str, max_hops: int = MAX_HOPS, probes: int = PROBES_PER_HOP,
          timeout_s: float = PROBE_TIMEOUT_S, sock_factory=_icmp_socket,
          clock=time.monotonic,
          should_continue: Callable[[], bool] | None = None) -> tuple[list[RouteHop], bool]:
    """`dest_ip`'ye durak durak takip yapar; (duraklar, hedefe ulaşıldı mı) döner.

    `should_continue` her durağın başında sorulur; False dönerse takip orada biter ve o ana
    kadar toplananlar döner (ölçüm duraklatılınca aktif paket gitmesin diye).

    Yetkisiz ICMP soketi açılamazsa (`OSError`) istisna fırlatır; çağıran yakalar.
    """
    sock = sock_factory()
    hops: list[RouteHop] = []
    reached = False
    seq = random.randrange(1, 0x8000)
    try:
        for ttl in range(1, max_hops + 1):
            if should_continue is not None and not should_continue():
                break
            sock.setsockopt(socket.SOL_IP, socket.IP_TTL, ttl)
            addrs: list[str] = []
            rtts: list[float] = []
            hop_reached = False
            for _ in range(probes):
                seq = seq % 0xFFFF + 1
                addr, rtt, is_dest = _probe_once(sock, dest_ip, seq, timeout_s, clock)
                if rtt is None:
                    continue
                addrs.append(addr)
                rtts.append(rtt)
                hop_reached = hop_reached or is_dest
            loss = 100.0 * (probes - len(rtts)) / probes
            hops.append(RouteHop(ttl, addrs[0] if addrs else None,
                                 statistics.median(rtts) if rtts else None, loss))
            if hop_reached:
                reached = True
                break
    finally:
        sock.close()
    return hops, reached


def _persistent_from(flags: list[tuple[int, bool]]) -> int | None:
    """Yanıt veren duraklar (sıra, kötü mü) için: kötü olan ve sonrasında yanıt veren hepsi
    kötü olan ilk durağın sırası; yoksa None."""
    start = None
    for hop, bad in flags:
        if not bad:
            start = None
        elif start is None:
            start = hop
    return start


def analyze_trace(hops, baseline: dict[int, float], reached: bool = True,
                  baseline_reached: int = 0) -> dict:
    """Bir takibi değerlendirir.

    Bir durak yalnız kendisi ve ondan SONRAKİ TÜM yanıt veren duraklar kötüyse kötü sayılır;
    tek bir ara durağın yanıtsızlığı ya da hız sınırı kötü sayılmaz. Kayıp: durağın
    `loss_pct > 0` olması. Artış: rtt - baseline >= sarı eşik (`hop_increase_ms`).

    Döner: `max_increase_ms` (kötü artış bölgesindeki en büyük artış; bölge yoksa 0.0;
    karşılaştırılabilir durak yoksa None), `loss_pct_from_hop` (ilk kötü kayıp durağındaki
    kayıp; yoksa 0.0; hiç yanıt veren durak yoksa None), `first_bad_hop`.

    Yarıda kesilen takip: `reached` False ve temel çizgi penceresinde aynı hedefe en az
    `MIN_BASELINE_REACHED` takip ulaşmışsa (`baseline_reached`), son yanıt veren duraktan
    sonraki ilk durak %100 kayıplı bir bölgenin başı sayılır (en az 2 durak kuralına bakılmaz).
    """
    responding = [h for h in hops if h.rtt_ms is not None]
    if not responding:
        return {"max_increase_ms": None, "loss_pct_from_hop": None, "first_bad_hop": None}

    loss_start = _persistent_from([(h.hop, h.loss_pct > 0) for h in responding])
    loss_value = 0.0
    if loss_start is not None:
        tail = [h for h in responding if h.hop >= loss_start]
        # Tek duraklık kuyruk yalnız denemelerin en az 2/3'ü kaybolduysa sayılır.
        if len(tail) >= MIN_BAD_HOPS or tail[0].loss_pct >= SINGLE_HOP_MIN_LOSS_PCT:
            loss_value = tail[0].loss_pct
        else:
            loss_start = None

    if not reached and baseline_reached >= MIN_BASELINE_REACHED:
        loss_start = max(h.hop for h in responding) + 1
        loss_value = 100.0

    yellow = LAYER_THRESHOLDS[("route", "hop_increase_ms")][0]
    comparable = [(h.hop, h.rtt_ms - baseline[h.hop]) for h in responding if h.hop in baseline]
    increase_start = None
    increase_value = None
    if comparable:
        increase_start = _persistent_from([(hop, inc >= yellow) for hop, inc in comparable])
        increase_value = 0.0
        if increase_start is not None:
            tail = [inc for hop, inc in comparable if hop >= increase_start]
            if len(tail) >= MIN_BAD_HOPS:
                increase_value = max(tail)
            else:
                increase_start = None

    starts = [s for s in (loss_start, increase_start) if s is not None]
    return {"max_increase_ms": increase_value, "loss_pct_from_hop": loss_value,
            "first_bad_hop": min(starts) if starts else None}


class RouteTracer:
    """Hedeflere 300 sn'de bir, kırmızı uyarıda (en çok 60 sn arayla) ek yol takibi yapar.

    `request_extra` kırmızı dinleyici olarak ölçüm iş parçacığında, tur kilidi tutulurken
    çağrılır; bu yüzden yalnız bir bayrak kaldırır, takip kendi iş parçacığında koşar.
    """

    POLL_S = 1.0

    def __init__(self, db: Database, alerts: AlertTracker, game_ips: Callable[[], set[str]],
                 resolver, warp: Callable[[], str], tracer=trace, clock=time.time,
                 mono=time.monotonic):
        self._db = db
        self._alerts = alerts
        self._game_ips = game_ips
        self._resolver = resolver
        self._warp = warp
        self._tracer = tracer
        self._clock = clock
        self._mono = mono
        self._lock = threading.Lock()
        self._extra_pending = False
        self._last_periodic_s: float | None = None
        self._last_trace_s: float | None = None

    def request_extra(self, alert_id: int, ts_ms: int, layer: str) -> None:
        if layer == "route":
            return
        with self._lock:
            self._extra_pending = True

    def run_forever(self, stop_event: threading.Event) -> None:
        while not stop_event.is_set():
            try:
                self.step(self._mono())
            except Exception:
                log.warning("Yol takibi turu başarısız oldu", exc_info=True)
            stop_event.wait(self.POLL_S)

    def step(self, mono_s: float,
             should_continue: Callable[[], bool] = lambda: True) -> None:
        """Vakti gelmişse hedefleri izler. `should_continue` False olursa sürmekte olan takip
        yarıda kalır; yarım takip için satır yazılmaz, uyarılara dokunulmaz."""
        trigger = None
        with self._lock:
            if (self._last_periodic_s is None
                    or mono_s - self._last_periodic_s >= ROUTE_INTERVAL_S):
                trigger = "periodic"
                self._last_periodic_s = mono_s
                self._extra_pending = False
            elif (self._extra_pending and (self._last_trace_s is None
                                           or mono_s - self._last_trace_s
                                           >= ROUTE_EXTRA_MIN_GAP_S)):
                trigger = "alert"
                self._extra_pending = False
            if trigger is not None:
                self._last_trace_s = mono_s
        if trigger is None:
            return
        for label, host in ROUTE_TARGETS:
            if not should_continue():
                return
            try:
                self._trace_target(label, host, trigger, should_continue)
            except Exception:
                log.warning("Yol takibi başarısız oldu (%s)", label, exc_info=True)
                try:
                    self._alerts.close_key(int(self._clock() * 1000), "route", None, label)
                except Exception:
                    log.warning("Yol uyarıları kapatılamadı (%s)", label, exc_info=True)

    def _baseline(self, label: str, now_ms: int) -> tuple[dict[int, float], int]:
        """(durak başına ortanca gecikme, penceredeki hedefe ulaşan takip sayısı)."""
        samples: dict[int, list[float]] = {}
        reached = 0
        for item in self._db.route_traces_between(
                now_ms - BASELINE_WINDOW_S * 1000, now_ms, label):
            reached += 1 if item["reached"] else 0
            for hop in item["hops"]:
                if hop["rtt_ms"] is not None:
                    samples.setdefault(hop["hop"], []).append(hop["rtt_ms"])
        return {hop: statistics.median(values) for hop, values in samples.items()}, reached

    def _trace_target(self, label: str, host: str, trigger: str,
                      should_continue: Callable[[], bool] = lambda: True) -> None:
        ts_ms = int(self._clock() * 1000)
        ip = self._resolver.resolve(host)
        if ip is None or ip in self._game_ips():
            self._alerts.close_key(ts_ms, "route", None, label)
            return
        baseline, baseline_reached = self._baseline(label, ts_ms)
        hops, reached = self._tracer(ip, should_continue=should_continue)
        if not should_continue():
            return
        self._db.insert_route_trace(ts_ms, label, ip, self._warp(), trigger, reached, hops)
        result = analyze_trace(hops, baseline, reached, baseline_reached)
        detail = ("" if result["first_bad_hop"] is None
                  else f"{result['first_bad_hop']}. duraktan itibaren")
        for metric, field in (("hop_increase_ms", "max_increase_ms"),
                              ("hop_loss_pct", "loss_pct_from_hop")):
            if result[field] is not None:
                self._alerts.observe(ts_ms, "route", metric, label, result[field],
                                     detail=detail)
            else:
                self._alerts.close_key(ts_ms, "route", metric, label)
