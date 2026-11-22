"""Tanı günlüğü: ağ sorunlarının deseni veritabanındaki `diagnostics` tablosuna yazılır.

Bu katman HİÇBİR ağ erişimi yapmaz, komut çalıştırmaz ve hedef eklemez; yalnızca
`Monitor.tick()` içinde zaten yapılmış ölçümlerin sonuçlarını (TickView) okur.
Oyun bağlantıları ve boşta satırlar ağ tanılarına girdi olmaz. Arayüz, `/api/*` ve CSV
bu tabloyu göstermez; yalnızca veritabanından sorgulanır.
"""

import ipaddress
import logging
import threading
from dataclasses import dataclass
from typing import Optional

from .db import Database

log = logging.getLogger("aion2_ag_izleyici")

STALL_RTT_MS = 1000.0
OPEN_AFTER_TICKS = 3
CLOSE_AFTER_TICKS = 3
# Genel hedefler en çok 2 sn'de bir ölçüldüğü için her turda görünmeyebilir; bir hedefin ya da
# referansın son sonucu bu süreden eskiyse (hedef silindi vb.) artık geçerli sayılmaz.
REFERENCE_MAX_AGE_MS = 30_000

# Bilinen engelleme sayfası adresleri. Kaynak: 2026-11-19 agy raporu (Türk Telekom/BTK
# engelleme IP'si).
SINKHOLE_IPS = frozenset({"195.175.254.2"})

CODE_TCP_STALL = "tcp_stall_udp_ok"
CODE_DNS_SINKHOLE = "dns_sinkhole"
CODE_LAN_DOWN = "lan_down"
CODE_MAIN_RECONNECT = "main_reconnect"
CODE_HOST_SLEEP = "host_sleep"

_WARP_LABELS = {"connected": "Bağlı", "disconnected": "Bağlı değil",
                "connecting": "Bağlanıyor", "unknown": "Bilinmiyor"}


@dataclass(frozen=True)
class ProbeView:
    target_id: int
    name: str
    host: str
    ok: bool
    rtt_ms: Optional[float]


@dataclass(frozen=True)
class TickView:
    ts_ms: int
    warp: str
    router: Optional[ProbeView]
    tcp: tuple
    dns: tuple
    resolved: dict   # ad -> çözülen adres (çözülemediyse None)


def _is_private(address) -> bool:
    try:
        ip = ipaddress.ip_address(str(address))
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local


def _warp_label(warp: str) -> str:
    return _WARP_LABELS.get(warp, warp)


def _is_stalled(view: ProbeView) -> bool:
    return (not view.ok) or (view.rtt_ms is not None and view.rtt_ms >= STALL_RTT_MS)


def _probe_dict(view: ProbeView) -> dict:
    return {"ad": view.name, "adres": view.host, "ok": view.ok, "rtt_ms": view.rtt_ms}


class _Seen:
    """Bir hedefin son görülen sonucu ve ardışık takılı tur sayısı."""

    def __init__(self) -> None:
        self.view: Optional[ProbeView] = None
        self.seen_ms = 0
        self.stalled = False
        self.run = 0            # ardışık takılı ölçüm sayısı
        self.since_ms = 0       # bu dizinin ilk ölçümünün zamanı
        self.run_worst: Optional[float] = None   # bu dizideki en yüksek rtt


class _Open:
    """Açık bir tanı satırı ve kapanma sayacı."""

    def __init__(self, diag_id: int, start_ms: int, worst: Optional[float] = None) -> None:
        self.diag_id = diag_id
        self.start_ms = start_ms
        self.worst = worst
        self.clear_run = 0
        self.clear_since_ms = 0


class _MainReconnect:
    def __init__(self, diag_id: int, key, start_ms: int, previous: Optional[str], new: str,
                 first_rtt: Optional[float]) -> None:
        self.diag_id = diag_id
        self.key = key
        self.start_ms = start_ms
        self.previous = previous
        self.new = new
        self.first_rtt = first_rtt
        self.max_rtt = first_rtt
        self.rows = 1

    def evidence(self, after_rtt: Optional[float] = None) -> dict:
        return {"onceki": self.previous, "yeni": self.new, "ilk_rtt_ms": self.first_rtt,
                "grace_icinde_en_yuksek_rtt_ms": self.max_rtt,
                "grace_satir_sayisi": self.rows, "grace_sonrasi_ilk_rtt_ms": after_rtt}


class DiagnosisTracker:
    """Her turda TickView alır; tanı satırlarını açar, günceller ve kapatır."""

    def __init__(self, db: Database):
        self._db = db
        self._lock = threading.RLock()   # Durdur başka bir iş parçacığından kapatabilir
        self._reset()

    def _reset(self) -> None:
        self._open: dict[str, _Open] = {}
        self._main: Optional[_MainReconnect] = None
        self._tcp: dict[int, _Seen] = {}
        self._dns: dict[int, _Seen] = {}
        self._router: Optional[_Seen] = None
        self._router_bad_run = 0
        self._router_bad_since = 0
        self._router_good_run = 0
        self._router_good_since = 0

    # --- giriş -----------------------------------------------------------

    def observe(self, tick: TickView) -> None:
        with self._lock:
            self._remember(tick)
            for detector in (self._eval_lan_down, self._eval_tcp_stall, self._eval_sinkhole):
                try:
                    detector(tick)
                except Exception:
                    log.exception("Tanı değerlendirmesi başarısız: %s",
                                  getattr(detector, "__name__", "?"))

    def close_all(self, ts_ms: int) -> None:
        """Açık tüm tanıları kapatır ve ardışık sayaçları sıfırlar (Durdur/kapanış)."""
        with self._lock:
            try:
                for row in self._open.values():
                    self._db.close_diagnostic(row.diag_id, max(row.start_ms, ts_ms))
                if self._main is not None:
                    main, self._main = self._main, None
                    self._db.close_diagnostic(main.diag_id, max(main.start_ms, ts_ms))
            finally:
                self._reset()

    # --- bellek ----------------------------------------------------------

    @staticmethod
    def _fresh(state: Optional[_Seen], now_ms: int) -> bool:
        return (state is not None and state.view is not None
                and now_ms - state.seen_ms <= REFERENCE_MAX_AGE_MS)

    def _remember(self, tick: TickView) -> None:
        now = tick.ts_ms
        for view in tick.tcp:
            if self._skip_private(view, tick.resolved):
                continue
            state = self._tcp.setdefault(view.target_id, _Seen())
            stalled = _is_stalled(view)
            if stalled:
                if not state.stalled:
                    state.run, state.since_ms, state.run_worst = 0, now, None
                state.run += 1
                if view.rtt_ms is not None and (state.run_worst is None
                                                or view.rtt_ms > state.run_worst):
                    state.run_worst = view.rtt_ms
            else:
                state.run = 0
            state.view, state.seen_ms, state.stalled = view, now, stalled
        for view in tick.dns:
            if self._skip_private(view, tick.resolved):
                continue
            state = self._dns.setdefault(view.target_id, _Seen())
            state.view, state.seen_ms = view, now
        for table in (self._tcp, self._dns):
            for key in [k for k, s in table.items() if not self._fresh(s, now)]:
                del table[key]
        if tick.router is not None:
            if self._router is None:
                self._router = _Seen()
            self._router.view, self._router.seen_ms = tick.router, now

    @staticmethod
    def _skip_private(view: ProbeView, resolved: dict) -> bool:
        return _is_private(view.host) or _is_private(resolved.get(view.host))

    # --- tcp_stall_udp_ok ------------------------------------------------

    def _eval_tcp_stall(self, tick: TickView) -> None:
        now = tick.ts_ms
        stalled = [s for s in self._tcp.values() if s.stalled]
        confirmed = [s for s in stalled if s.run >= OPEN_AFTER_TICKS]
        router_ok = (self._fresh(self._router, now) and self._router.view.ok)
        dns_ok = [s.view for s in self._dns.values() if s.view.ok]
        holds = bool(stalled) and router_ok and bool(dns_ok)
        row = self._open.get(CODE_TCP_STALL)
        if row is None:
            if confirmed and router_ok and dns_ok:
                evidence, worst = self._stall_evidence(tick, stalled)
                diag_id = self._db.open_diagnostic(
                    CODE_TCP_STALL, min(s.since_ms for s in confirmed), tick.warp,
                    "TCP bağlantıları takılıyor ama router ve UDP DNS normal "
                    f"(WARP durumu: {_warp_label(tick.warp)}).", evidence, worst)
                self._open[CODE_TCP_STALL] = _Open(diag_id, min(s.since_ms for s in confirmed),
                                                   worst)
            return
        if holds:
            row.clear_run = 0
            evidence, worst = self._stall_evidence(tick, stalled)
            if worst is not None and (row.worst is None or worst > row.worst):
                row.worst = worst
                self._db.update_diagnostic(row.diag_id, evidence=evidence, worst_value=worst)
            return
        self._count_clear(CODE_TCP_STALL, row, now)

    def _stall_evidence(self, tick: TickView, stalled: list) -> tuple:
        rtts = [s.run_worst for s in stalled if s.run_worst is not None]
        worst = max(rtts) if rtts else None
        router = self._router.view if self._router is not None else None
        evidence = {
            "takili_hedefler": [_probe_dict(s.view) for s in stalled],
            "router_rtt_ms": None if router is None else router.rtt_ms,
            "udp_dns": [_probe_dict(s.view) for s in self._dns.values()],
            "warp": tick.warp,
            "en_kotu_rtt_ms": worst,
        }
        return evidence, worst

    # --- dns_sinkhole ----------------------------------------------------

    def _eval_sinkhole(self, tick: TickView) -> None:
        bad = sorted((name, str(addr).strip()) for name, addr in tick.resolved.items()
                     if addr is not None and str(addr).strip() in SINKHOLE_IPS)
        row = self._open.get(CODE_DNS_SINKHOLE)
        if not bad:
            if row is not None:
                self._count_clear(CODE_DNS_SINKHOLE, row, tick.ts_ms)
            return
        evidence = {"hedefler": [{"ad": n, "cozulen_adres": a} for n, a in bad]}
        name, address = bad[0]
        summary = f"Ad çözümü engelleme sayfası adresine yönleniyor: {name} → {address}."
        if len(bad) > 1:
            summary += f" (+{len(bad) - 1} hedef daha)"
        if row is None:
            diag_id = self._db.open_diagnostic(CODE_DNS_SINKHOLE, tick.ts_ms, tick.warp,
                                               summary, evidence)
            self._open[CODE_DNS_SINKHOLE] = _Open(diag_id, tick.ts_ms)
            return
        row.clear_run = 0
        self._db.update_diagnostic(row.diag_id, summary=summary, evidence=evidence)

    # --- lan_down --------------------------------------------------------

    def _eval_lan_down(self, tick: TickView) -> None:
        now = tick.ts_ms
        row = self._open.get(CODE_LAN_DOWN)
        if tick.router is None:
            # Router hedefi yoksa değerlendirilmez; hedef silindiyse açık satır kapanır.
            if not self._fresh(self._router, now):
                last = self._router.seen_ms if self._router is not None else None
                self._router = None
                self._router_bad_run = self._router_good_run = 0
                if row is not None:
                    self._db.close_diagnostic(row.diag_id, max(row.start_ms, last or now))
                    del self._open[CODE_LAN_DOWN]
            return
        router = tick.router
        if not router.ok:
            if self._router_bad_run == 0:
                self._router_bad_since = now
            self._router_bad_run += 1
            self._router_good_run = 0
            if row is None and self._router_bad_run >= OPEN_AFTER_TICKS:
                diag_id = self._db.open_diagnostic(
                    CODE_LAN_DOWN, self._router_bad_since, tick.warp,
                    f"Router art arda {self._router_bad_run} turdur yanıt vermiyor "
                    f"(WARP durumu: {_warp_label(tick.warp)}).",
                    {"router": {"ad": router.name, "adres": router.host},
                     "son_durum": {"ok": router.ok, "rtt_ms": router.rtt_ms},
                     "warp": tick.warp})
                self._open[CODE_LAN_DOWN] = _Open(diag_id, self._router_bad_since)
            return
        if self._router_good_run == 0:
            self._router_good_since = now
        self._router_good_run += 1
        self._router_bad_run = 0
        if row is not None and self._router_good_run >= CLOSE_AFTER_TICKS:
            self._db.close_diagnostic(row.diag_id, max(row.start_ms, self._router_good_since))
            del self._open[CODE_LAN_DOWN]

    # --- ortak kapanma sayacı ---------------------------------------------

    def _count_clear(self, code: str, row: _Open, now_ms: int) -> None:
        if row.clear_run == 0:
            row.clear_since_ms = now_ms
        row.clear_run += 1
        if row.clear_run >= CLOSE_AFTER_TICKS:
            self._db.close_diagnostic(row.diag_id, max(row.start_ms, row.clear_since_ms))
            del self._open[code]

    # --- host_sleep (bilgisayar uykusu) -----------------------------------

    def host_sleep(self, start_ms: int, end_ms: int, warp: str, slept_s: float) -> None:
        """Bilgisayar uykudaydı: açılıp hemen kapanan bir satır yazılır (ağ arızası değildir).

        `start_ms` uykudan önceki son ölçüm turu, `end_ms` uyanış sonrası ilk tur;
        `slept_s` işletim sisteminin saydığı uyku süresidir.
        """
        slept = round(float(slept_s), 1)
        amount = (f"{round(slept)} sn" if slept < 60 else f"{round(slept / 60)} dk")
        with self._lock:
            diag_id = self._db.open_diagnostic(
                CODE_HOST_SLEEP, start_ms, warp,
                f"Bilgisayar uykudaydı (yaklaşık {amount}); bu sürede ölçüm yapılmadı.",
                {"uyku_sn": slept}, slept)
            self._db.close_diagnostic(diag_id, max(start_ms, end_ms))

    # --- main_reconnect (ana bağlantı geçişi) -----------------------------

    def main_reconnect_start(self, key, ts_ms: int, warp: str, previous: Optional[str],
                             new: str, first_rtt_ms: Optional[float], grace_s: int) -> None:
        """Yeni bir ana bağlantı soketi görüldü: geçiş süresi tanısı açılır.

        Aynı anda en çok bir açık main_reconnect satırı olur; öncekinin kapanışında
        geçiş sonrası ilk rtt bilinmez.
        """
        with self._lock:
            if self._main is not None:
                self._finish_main(ts_ms, None)
            main = _MainReconnect(0, key, ts_ms, previous, new, first_rtt_ms)
            summary = (f"Ana bağlantı değişti ({previous or 'yok'} → {new}); "
                       f"ilk {grace_s} sn değerlendirilmedi.")
            main.diag_id = self._db.open_diagnostic(
                CODE_MAIN_RECONNECT, ts_ms, warp, summary, main.evidence(), main.max_rtt)
            self._main = main

    def main_reconnect_sample(self, key, rtt_ms: Optional[float]) -> None:
        with self._lock:
            main = self._main
            if main is None or main.key != key:
                return
            main.rows += 1
            if rtt_ms is not None and (main.max_rtt is None or rtt_ms > main.max_rtt):
                main.max_rtt = rtt_ms
            self._db.update_diagnostic(main.diag_id, evidence=main.evidence(),
                                       worst_value=main.max_rtt)

    def main_reconnect_end(self, key, ts_ms: int, first_rtt_after_ms: Optional[float]) -> None:
        with self._lock:
            main = self._main
            if main is None or main.key != key:
                return
            self._finish_main(ts_ms, first_rtt_after_ms)

    def _finish_main(self, ts_ms: int, after_rtt: Optional[float]) -> None:
        main, self._main = self._main, None
        self._db.update_diagnostic(main.diag_id, evidence=main.evidence(after_rtt),
                                   worst_value=main.max_rtt)
        self._db.close_diagnostic(main.diag_id, max(main.start_ms, ts_ms))
