"""Ölçüm döngüsü: pasif oyun izleme ve oyun dışı hedeflerin aktif ölçümü.

Güvenlik kuralı: oyunun kendi soketlerinin IP adreslerine hiçbir aktif ölçüm
yapılmaz; oyun bağlantıları yalnızca `ss` çıktısından pasif okunur. Bu modül
sadece ölçer ve okur; ağ yapılandırmasını değiştirmez.
"""

import ipaddress
import logging
import math
import re
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Optional

from .db import Database, GameFlowRow, MeasurementRow
from .diagnosis import DiagnosisTracker, ProbeView, TickView
from .events import EventTracker
from .host_readers import HostSampler
from .probes import (PROBE_TIMEOUT_S, ProbeResult, Resolver, dns_udp_probe,
                     icmp_probe, tcp_connect_probe)
from .settings import apply_update, merge_settings
from .ss_parser import find_game_sockets, parse_ss_tinp
from .stats import (JITTER_WINDOW, LOSS_WINDOW, classify, jitter_ms, loss_pct,
                    passive_loss_pct, worst_tier)
from .system_readers import read_default_gateway, read_ss, read_warp_status
from .thresholds import AlertTracker

log = logging.getLogger("aion2_ag_izleyici")

ACTIVE_MIN_INTERVAL_S = 2.0
IDLE_LASTRCV_MS = 10_000
MIN_EVAL_SEGS = 3
MIN_LOSS_SAMPLES = 5
WARP_REFRESH_S = 5.0
PURGE_EVERY_S = 3600
MAIN_GRACE_S = 15          # yeni kurulan ana bağlantı soketinin ilk saniyeleri değerlendirilmez
SLEEP_MIN_S = 5            # iki tur arasında bu kadar uyku birikirse bilgisayar uyumuş sayılır
RESUME_GRACE_S = 30        # uyanıştan sonra aktif ölçüm yapılmaz (ağ arayüzü birkaç sn'de hazır olur)

_MAX_WORKERS = 4
_STOP_JOIN_S = 1.0
_STOP_LOCK_WAIT_S = PROBE_TIMEOUT_S + 3.0   # takılmış bir tur web iş parçacığını asmasın
_RESTART_JOIN_S = 6.0
_EMPTY_SS_LIMIT = 3
_GAME_IP_MESSAGE = ("Bu adres oyunun kendi bağlantısı; oyun bağlantıları "
                    "yalnızca pasif izlenir.")
_INVALID_MESSAGE = "Geçersiz adres veya port."
_WARP_LABELS = {"connected": "Bağlı", "disconnected": "Bağlı değil",
                "connecting": "Bağlanıyor", "unknown": "Bilinmiyor"}
_HOSTNAME_LABEL_RE = re.compile(r"^[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?$")
_METRIC_KEYS = (("latency_ms", "rtt_ms"), ("loss_pct", "loss_pct"),
                ("jitter_ms", "jitter_ms"))
_MAIN_SEEN_LIMIT = 64       # hatırlanan ana bağlantı 4'lüsü sayısı
_MAIN_ALERT_KEY = "ana"
_HOST_ALERT_KEY = "bilgisayar"
_GPU_ALERT_KEY = "ekran kartı"
_NIC_ALERT_FALLBACK_KEY = "ağ kartı"
# io_psi ölçülür/kaydedilir ama uyarı açmaz (io_uring bekleyenleri şişirir); disk için disk_busy_pct.
_HOST_ALERT_METRICS = ("cpu_psi", "mem_psi", "disk_busy_pct")


@dataclass
class Readers:
    """Sistemden okuyan işlevler; testler bunların sahtelerini verir."""
    ss: Callable[[], str] = read_ss
    gateway: Callable[[], Optional[str]] = read_default_gateway
    warp: Callable[[], str] = read_warp_status
    tcp: Callable[[str, int], ProbeResult] = tcp_connect_probe
    dns: Callable[[str], ProbeResult] = dns_udp_probe
    icmp: Callable[[str], ProbeResult] = icmp_probe
    resolver: Resolver = field(default_factory=Resolver)


@dataclass
class _Sample:
    """Bir hedefin bu turdaki ölçümü; sınıflandırmadan önceki ham hâl."""
    target_id: int
    ok: bool
    rtt_ms: Optional[float]
    jitter_ms: Optional[float]
    loss_pct: Optional[float]
    idle: bool = False
    rttvar_ms: Optional[float] = None
    retrans_total: Optional[int] = None
    data_segs_out: Optional[int] = None
    lastrcv_ms: Optional[int] = None
    loss_samples: int = 0   # kayıp penceresindeki örnek sayısı
    grace: bool = False     # yeni ana bağlantı soketinin geçiş süresi: kaydedilir, değerlendirilmez


@dataclass
class _SocketState:
    """Bir oyun soketinin sayaç geçmişi; 4'lü değişirse sıfırdan başlar."""
    four_tuple: tuple
    retrans: int
    data_segs: int
    deltas: deque = field(default_factory=lambda: deque(maxlen=LOSS_WINDOW))


@dataclass
class _Grace:
    """Yeni kurulmuş bir ana bağlantı soketinin geçiş süresi (tekdüze saatle ölçülür)."""
    start_mono: float


@dataclass
class _ActiveState:
    oks: deque = field(default_factory=lambda: deque(maxlen=LOSS_WINDOW))
    rtts: deque = field(default_factory=lambda: deque(maxlen=JITTER_WINDOW))
    last_probe_s: Optional[float] = None


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def suspended_seconds() -> float:
    """Açılıştan beri toplam uyku süresi (sn); okunamazsa 0 (uyku tespiti yapılmaz).

    Linux'ta tekdüze saat uykuda ilerlemez, boot saati ilerler; aradaki fark uykuda
    geçen süredir.
    """
    try:
        return time.clock_gettime(time.CLOCK_BOOTTIME) - time.monotonic()
    except (AttributeError, OSError, ValueError):
        return 0.0


def _settings_usable(s: dict) -> bool:
    """merge_settings'in doğrulamadığı alanların tur için kullanılabilirliği."""
    try:
        if not _is_number(s["interval_s"]) or s["interval_s"] <= 0:
            return False
        for metric, _ in _METRIC_KEYS:
            limits = s["thresholds"][metric]
            if not (_is_number(limits["yellow"]) and _is_number(limits["red"])):
                return False
        retention = s["retention_days"]
        if not (_is_number(retention["measurements"]) and _is_number(retention["events"])):
            return False
        names = s["game_process_names"]
        return (isinstance(names, list) and all(isinstance(n, str) for n in names)
                and isinstance(s["game_main_port"], int))
    except (KeyError, TypeError):
        return False


def _valid_host(host) -> bool:
    if not isinstance(host, str) or not host or not host.isascii():
        return False
    if any(ch.isspace() for ch in host):
        return False
    try:
        return ipaddress.ip_address(host).version == 4
    except ValueError:
        pass
    labels = host.split(".")
    if len(host) > 253 or not all(_HOSTNAME_LABEL_RE.match(p) for p in labels):
        return False
    return not all(p.isdigit() for p in labels)  # "999.1.1.1" gibi sahte IP'ler


def normalize_ip(text) -> str:
    """Tek yazım biçimi: köşeli parantez, %kapsam ve IPv4-eşlemeli IPv6 (::ffff:a.b.c.d)
    atılır; ayrıştırılamazsa kırpılmış küçük harfli girdi döner."""
    original = str(text).strip()
    cleaned = original
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    cleaned = cleaned.split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(cleaned)
    except ValueError:
        return original.lower()
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return str(ip)


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _is_private(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip).is_private
    except ValueError:
        return False


class Monitor:
    def __init__(self, db: Database, readers: Optional[Readers] = None,
                 clock: Callable[[], float] = time.time,
                 mono: Callable[[], float] = time.monotonic,
                 host_sampler: Optional[HostSampler] = None,
                 suspended: Callable[[], float] = suspended_seconds):
        self._db = db
        self._readers = readers if readers is not None else Readers()
        self._clock = clock
        self._mono = mono
        self._suspended = suspended
        self._last_suspended_s: Optional[float] = None   # önceki turdaki toplam uyku süresi
        self._resume_until: Optional[float] = None       # uyanış sonrası aktif ölçüm arası (tekdüze)
        self._sleep_sockets: set[tuple] = set()   # uykudan sağ çıkan, henüz veri almamış soket 4'lüleri
        self._wake_mono: Optional[float] = None    # son uyanışın tekdüze zamanı
        self._events = EventTracker(db)
        self._diagnosis: Optional[DiagnosisTracker] = (
            DiagnosisTracker(db) if getattr(db, "diagnostics_enabled", False) else None)
        self._host_sampler = host_sampler
        # Faz 2 uyarı takibi; yol takipçisi gibi dış bileşenler bunu paylaşır.
        self.alerts: Optional[AlertTracker] = (
            AlertTracker(db, on_red=self._fan_out_red)
            if getattr(db, "faz2_enabled", False) else None)
        self._red_listeners: list[Callable[[int, int, str], None]] = []
        self._listener_lock = threading.Lock()
        self._tick_game: Optional[list] = None   # bu turun oyun soketleri; None = ss okunamadı
        self._last_game_pids: list[int] = []
        self._flow_state: dict[tuple[str, int], tuple] = {}
        self._last_host_mono: Optional[float] = None
        self._conn_alert_keys: set[tuple[str, str]] = set()   # (katman, anahtar): router/internet
        self._nic_alert_key: Optional[str] = None
        self._state_lock = threading.RLock()   # önbellekler ve oyun IP kümesi
        self._tick_lock = threading.Lock()     # turlar birbirini beklesin
        self._target_ids: dict[tuple, int] = {}
        self._game_ips: set[str] = set()
        self._socket_state: dict[tuple[str, int], _SocketState] = {}
        self._game_peers: dict[tuple[str, int], int] = {}
        self._sockets_read_once = False        # ss en az bir kez başarıyla okundu
        self._main_seen: deque = deque(maxlen=_MAIN_SEEN_LIMIT)   # görülen ana soket 4'lüleri
        self._grace: dict[tuple, _Grace] = {}
        self._last_main_peer: Optional[str] = None
        self._tick_resolved: dict[str, Optional[str]] = {}
        self._last_tick_ms: Optional[int] = None
        self._idle_ids: set[int] = set()
        self._empty_ss = 0
        self._lifecycle_lock = threading.Lock()
        self._active_state: dict[int, _ActiveState] = {}
        self._warp: Optional[str] = None
        self._warp_read_s: Optional[float] = None
        self._last_purge_s: Optional[float] = None
        self._stop_event = threading.Event()
        self._stopping = False   # stop() başladı: süren tur olay açmaz; start() kaldırır
        self._thread: Optional[threading.Thread] = None
        for target in db.list_targets(include_disabled=True):
            self._remember(target["kind"], target["host"], target["port"], target["id"])
        db.close_dangling_events()
        if self._diagnosis is not None:
            try:
                db.close_dangling_diagnostics()
            except Exception:
                log.exception("Açık kalmış tanılar kapatılamadı")
        if self.alerts is not None:
            try:
                db.close_dangling_alerts()
            except Exception:
                log.exception("Açık kalmış uyarılar kapatılamadı")

    # --- Faz 2 dış arayüzü --------------------------------------------------

    def add_red_listener(self, fn: Callable[[int, int, str], None]) -> None:
        """Kırmızı uyarı (ilk geçiş) olunca `fn(alert_id, ts_ms, layer)` çağrılır."""
        with self._listener_lock:
            self._red_listeners.append(fn)

    def _fan_out_red(self, alert_id: int, ts_ms: int, layer: str) -> None:
        with self._listener_lock:
            listeners = list(self._red_listeners)
        for fn in listeners:
            try:
                fn(alert_id, ts_ms, layer)
            except Exception:
                log.warning("Kırmızı uyarı dinleyicisi başarısız oldu", exc_info=True)

    def game_ips_snapshot(self) -> set[str]:
        """Oyun karşı adreslerinin kopyası (aktif paket gönderilmeyecek adresler)."""
        with self._state_lock:
            return set(self._game_ips)

    def game_peers_between(self, from_ms: int, to_ms: int) -> set[tuple[str, int]]:
        """Aralıkta `game_flow` satırı yazılmış oyun karşı adresleri (IP, port)."""
        if not getattr(self._db, "faz2_enabled", False):
            return set()
        with self._db._lock:
            rows = self._db.conn.execute(
                "SELECT DISTINCT t.host, t.port FROM game_flow f "
                "JOIN targets t ON t.id = f.target_id "
                "WHERE t.kind = 'game' AND f.ts_ms >= ? AND f.ts_ms <= ?",
                (from_ms, to_ms)).fetchall()
        return {(host, port) for host, port in rows}

    # --- ayarlar ----------------------------------------------------------

    def settings(self) -> dict:
        try:
            stored = self._db.get_setting_blob()
            if not isinstance(stored, dict):
                raise ValueError("kayıtlı ayar bir sözlük değil")
            merged = merge_settings(stored)
            if not _settings_usable(merged):
                raise ValueError("kayıtlı ayar kullanılamaz durumda")
            return merged
        except Exception as exc:
            log.warning("Kayıtlı ayarlar okunamadı, varsayılanlar kullanılıyor: %s", exc)
            return merge_settings({})

    def update_settings(self, update: dict) -> dict:
        new = apply_update(self.settings(), update)
        self._db.save_setting_blob(new)
        return new

    # --- hedefler ---------------------------------------------------------

    def _remember(self, kind: str, host: str, port: Optional[int], target_id: int) -> None:
        if kind == "game":
            host = normalize_ip(host)
        with self._state_lock:
            self._target_ids[(kind, host, port)] = target_id
            if kind == "game":
                self._game_ips.add(host)

    def _target_id(self, kind: str, host: str, port: Optional[int],
                   name: str, source: str) -> int:
        """Bilinen hedef için veritabanına yazmadan, yeni hedef için upsert ile id verir."""
        with self._state_lock:
            known = self._target_ids.get((kind, host, port))
        if known is not None:
            return known
        target_id = self._db.upsert_target(kind, host, port, name, source)
        self._remember(kind, host, port, target_id)
        return target_id

    def ensure_default_targets(self) -> None:
        try:
            gateway = self._readers.gateway()
        except Exception:
            log.exception("Varsayılan ağ geçidi okunamadı")
            gateway = None
        if gateway:
            self._target_id("icmp", gateway, None, "Ev router'ı", "default")
        self._target_id("dns", "1.1.1.1", None, "İnternet referansı (Cloudflare DNS)", "default")
        self._target_id("dns", "8.8.8.8", None, "İnternet referansı (Google DNS)", "default")
        self._target_id("tcp", "gateway.discord.gg", 443, "Discord", "default")

    def add_manual_target(self, kind: str, host: str, port: Optional[int], name: str) -> int:
        if kind not in ("tcp", "dns", "icmp") or not _valid_host(host):
            raise ValueError(_INVALID_MESSAGE)
        if kind == "tcp":
            if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
                raise ValueError(_INVALID_MESSAGE)
        else:
            port = None
        if not isinstance(name, str):
            raise ValueError(_INVALID_MESSAGE)
        resolved = self._resolve(host)
        with self._state_lock:
            if {normalize_ip(host), resolved} & self._game_ips:
                raise ValueError(_GAME_IP_MESSAGE)
        label = name.strip() or (f"{host}:{port}" if port is not None else host)
        return self._target_id(kind, host, port, label, "manual")

    def remove_manual_target(self, target_id: int) -> bool:
        """Elle eklenen hedefi siler ve kimliğini önbellekten düşürür.

        Tur kilidi de alınır: süren bir tur silinen kimlik için öksüz ölçüm yazamaz.
        Kilit sırası (önce tur, sonra durum) turdakiyle aynıdır.
        """
        with self._tick_lock, self._state_lock:
            if self._is_manual(target_id):  # açık olay "sürüyor" kalmasın; silmeden önce kapanır
                self._safe_events(self._events.close_target, target_id,
                                  int(self._clock() * 1000))
            deleted = self._db.delete_target(target_id)
            if deleted:
                for key in [k for k, v in self._target_ids.items() if v == target_id]:
                    del self._target_ids[key]
                self._active_state.pop(target_id, None)
            return deleted

    def _is_manual(self, target_id: int) -> bool:
        return any(t["id"] == target_id and t["source"] == "manual"
                   for t in self._db.list_targets(include_disabled=True))

    def _resolve(self, host: str) -> Optional[str]:
        try:
            ip = self._readers.resolver.resolve(host)
            return None if ip is None else normalize_ip(ip)
        except Exception:
            log.exception("Ad çözülemedi: %r", host)
            return None

    # --- tur --------------------------------------------------------------

    def tick(self) -> list[MeasurementRow]:
        with self._tick_lock:
            # Duvar saati yalnızca kayıt/olay zamanı içindir; aralık ve hız sınırı hesapları
            # tekdüze saatle yapılır (saat geri/ileri adımlasa da ölçüm donmaz).
            now_ms = int(self._clock() * 1000)
            mono_s = self._mono()
            slept_s = self._slept_since_last_tick()
            # Durdur sırasında süren uyanış turu kapatma yapmaz; Durdur açık kalanları uykudan
            # önceki son tur zamanıyla kapatsın diye o zaman korunur (uykuya yayılmasın).
            keep_last_tick = slept_s is not None and self._events_blocked()
            if slept_s is not None:
                self._after_sleep(now_ms, mono_s, slept_s)
            resuming = self._resuming(mono_s)
            cfg = self.settings()
            warp = self._read_warp(mono_s, now_ms)
            self._tick_game = None
            samples = self._game_samples(now_ms, mono_s, warp, cfg)
            active_targets = self._list_active_targets()
            # Uyanıştan hemen sonra aktif ölçüm yapılmaz: ağ arayüzü hazır olmadan gelen
            # yanıtsızlık ağ arızası gibi kaydedilmesin. Oyun soketleri (pasif) sürer.
            active = [] if resuming else self._active_samples(mono_s, active_targets)
            rows = self._evaluate(samples + active, now_ms, warp, cfg)
            self._persist(rows, mono_s, now_ms, cfg)
            if not keep_last_tick:
                self._last_tick_ms = now_ms
            if not resuming:
                self._feed_diagnosis(now_ms, warp, active_targets, active)
            self._feed_faz2(now_ms, mono_s, cfg, active_targets, active)
            return rows

    # uyku

    def _slept_since_last_tick(self) -> Optional[float]:
        """Önceki turdan bu yana biriken uyku süresi (sn); uyku yoksa ya da bilinmiyorsa None.

        İlk turda (ya da Durdur'dan sonraki ilk turda) karşılaştırma yapılmaz.
        """
        try:
            current = float(self._suspended())
        except Exception:
            log.exception("Uyku süresi okunamadı")
            current = None
        if current is not None and not math.isfinite(current):
            current = None
        previous, self._last_suspended_s = self._last_suspended_s, current
        if previous is None or current is None:
            return None
        gained = current - previous
        return gained if gained >= SLEEP_MIN_S else None

    def _after_sleep(self, now_ms: int, mono_s: float, slept_s: float) -> None:
        """Bilgisayar uyandı: uyku öncesinden kalan her şey kapanır ve sıfırlanır.

        Açık olaylar, uyarılar ve tanılar son ölçüm turunun zamanıyla kapanır (Durdur'daki
        gibi; uykuya yayılmaz) ve uyku `host_sleep` tanısı olarak yazılır. Sayaçlar, kayıp ve
        titreme pencereleri ile akış/hız sayaçları sıfırdan başlar; kayıp yüzdesi uyku
        öncesi örnekleri taşımaz. Durdur sırasında süren tur bunların hiçbirini yazmaz.
        """
        last_ms = now_ms if self._last_tick_ms is None else self._last_tick_ms
        if not self._events_blocked():
            self._safe_events(self._events.close_all, last_ms)
            self._close_alerts(last_ms)
            self._safe_diag("close_all", last_ms)
            self._safe_diag("host_sleep", last_ms, now_ms, self._warp or "unknown", slept_s)
        self._reset_rate_state()
        self._active_state = {}
        # Uykudan sağ çıkan oyun soketleri uyanıştan sonra veri alana dek değerlendirilmez:
        # uykuda büyüyen sessizlik ve uyanıştaki yeniden gönderimler donma gibi görünmesin.
        self._sleep_sockets = {state.four_tuple for state in self._socket_state.values()}
        self._wake_mono = mono_s
        self._socket_state = {}
        self._resume_until = mono_s + RESUME_GRACE_S
        log.info("Bilgisayar uykudan uyandı (yaklaşık %.0f sn); ölçüm yeniden başlıyor", slept_s)

    def _resuming(self, mono_s: float) -> bool:
        """Uyanış sonrası aktif ölçüm arası sürüyor mu (tekdüze saatle)."""
        if self._resume_until is None:
            return False
        if mono_s < self._resume_until:
            return True
        self._resume_until = None
        return False

    def _reset_rate_state(self) -> None:
        """Hız ve kart hatası sayaçları ile katman uyarı anahtarları sıfırdan başlar."""
        self._flow_state = {}
        self._last_host_mono = None
        self._conn_alert_keys = set()
        self._nic_alert_key = None

    def _read_warp(self, mono_s: float, now_ms: int) -> str:
        if self._warp is None or mono_s - self._warp_read_s >= WARP_REFRESH_S:
            try:
                status = self._readers.warp()
            except Exception:
                log.exception("WARP durumu okunamadı")
                status = "unknown"
            previous, self._warp, self._warp_read_s = self._warp, status, mono_s
            if previous is not None and previous != status:
                detail = (f"WARP durumu: {_WARP_LABELS.get(previous, previous)}"
                          f" → {_WARP_LABELS.get(status, status)}")
                self._safe_events(self._events.instant, None, "warp", now_ms, detail)
        return self._warp

    def _events_blocked(self) -> bool:
        """Durdur sırasında hâlâ süren ölçüm turu olay yazamaz (ölçüm satırlarını yazabilir)."""
        return self._stopping and threading.current_thread() is self._thread

    def _safe_events(self, fn, *args) -> None:
        if self._events_blocked():
            return
        try:
            fn(*args)
        except Exception:
            log.exception("Olay kaydı yazılamadı")

    def _safe_diag(self, method: str, *args) -> None:
        """Tanı günlüğü çağrısı: Durdur sırasında süren tur yazmaz, hata turu bozmaz."""
        if self._diagnosis is None or self._events_blocked():
            return
        try:
            getattr(self._diagnosis, method)(*args)
        except Exception:
            log.exception("Tanı kaydı yazılamadı")

    def _tick_view(self, now_ms: int, warp: str, targets: list[dict],
                   samples: list[_Sample]) -> TickView:
        """Bu turda zaten yapılmış aktif ölçümlerin sonuçlarından salt okunur görünüm kurar."""
        by_id = {s.target_id: s for s in samples}
        resolved = dict(self._tick_resolved)
        router, tcp, dns = None, [], []
        for t in targets:
            sample = by_id.get(t["id"])
            if sample is None:
                continue    # bu turda ölçülmedi (hız sınırı, oyun adresi)
            view = ProbeView(t["id"], t["name"], t["host"], sample.ok, sample.rtt_ms)
            if t["kind"] == "icmp" and t["source"] == "default":
                router = view
            elif t["kind"] == "tcp":
                if t["host"] in resolved and resolved[t["host"]] is None:
                    continue    # ad çözülemedi: TCP takılması değil, ölçüm hiç yapılmadı
                tcp.append(view)
            elif t["kind"] == "dns":
                dns.append(view)
        return TickView(now_ms, warp, router, tuple(tcp), tuple(dns), resolved)

    def _feed_diagnosis(self, now_ms: int, warp: str, targets: list[dict],
                        samples: list[_Sample]) -> None:
        if self._diagnosis is None or self._events_blocked():
            return
        try:
            self._diagnosis.observe(self._tick_view(now_ms, warp, targets, samples))
        except Exception:
            log.exception("Tanı kaydı yazılamadı")

    # Faz 2: akış, bilgisayar ve katman uyarıları

    def _feed_faz2(self, now_ms: int, mono_s: float, cfg: dict, targets: list[dict],
                   active: list[_Sample]) -> None:
        """Ölçüm turunun sonunda akış satırlarını, bilgisayar örneğini ve uyarıları besler.

        Her adım ayrı korunur: biri patlarsa diğerleri ve tur sürer. Durdur sırasında hiçbir
        şey yazılmaz.
        """
        if self._events_blocked() or not getattr(self._db, "faz2_enabled", False):
            return
        for step in (lambda: self._feed_game_flow(now_ms, mono_s),
                     lambda: self._feed_connection_alerts(now_ms, targets, active),
                     lambda: self._feed_host(now_ms, mono_s, cfg)):
            try:
                step()
            except Exception:
                log.exception("Genişletilmiş ölçüm kaydı yazılamadı")

    @staticmethod
    def _rate_bps(previous: Optional[int], current: Optional[int],
                  elapsed_s: float) -> Optional[float]:
        if previous is None or current is None or current < previous or elapsed_s <= 0:
            return None
        return (current - previous) * 8 / elapsed_s

    def _feed_game_flow(self, now_ms: int, mono_s: float) -> None:
        if self._tick_game is None:      # ss okunamadı: bu tur akış satırı yok
            return
        rows, state = [], {}
        for target_id, key, sock, _sample, _is_main in self._tick_game:
            four = (sock.local_ip, sock.local_port, sock.peer_ip, sock.peer_port)
            previous = self._flow_state.get(key)
            in_bps = out_bps = None
            if previous is not None and previous[0] == four:
                elapsed = mono_s - previous[3]
                in_bps = self._rate_bps(previous[1], sock.bytes_received, elapsed)
                out_bps = self._rate_bps(previous[2], sock.bytes_acked, elapsed)
            state[key] = (four, sock.bytes_received, sock.bytes_acked, mono_s)
            rows.append(GameFlowRow(
                now_ms, target_id, sock.bytes_received, sock.bytes_acked, in_bps, out_bps,
                sock.lastsnd_ms, sock.minrtt_ms, sock.delivery_rate_bps))
        self._flow_state = state
        if rows:
            self._db.insert_game_flow(rows)

    def _feed_connection_alerts(self, now_ms: int, targets: list[dict],
                                active: list[_Sample]) -> None:
        if self.alerts is None:
            return
        if self._tick_game is not None:    # ss okunamadıysa ana uyarılara dokunulmaz
            main = [(sample, sock) for _tid, _key, sock, sample, is_main in self._tick_game
                    if is_main and not sample.grace]
            if main:    # birden çok ana soket varsa en yeni trafik alan olan
                sample, sock = min(main, key=lambda m: m[1].lastrcv_ms
                                   if m[1].lastrcv_ms is not None else float("inf"))
                self._observe_connection("main", _MAIN_ALERT_KEY, "Oyun ana bağlantısı",
                                         sample, now_ms, evaluate_quality=not sample.idle)
                if sample.idle:    # bayat gecikme/titreme/kayıp uyarıları kapanır; sessizlik sürer
                    for metric in ("latency_ms", "jitter_ms", "loss_pct"):
                        self.alerts.close_key(now_ms, "main", metric, _MAIN_ALERT_KEY)
            else:
                self.alerts.close_key(now_ms, "main", None, _MAIN_ALERT_KEY)
        by_id = {s.target_id: s for s in active}
        current: set[tuple[str, str]] = set()
        for t in targets:
            if t["source"] != "default":
                continue
            if t["kind"] == "icmp":
                layer = "router"
            elif t["kind"] in ("dns", "tcp"):
                layer = "internet"
            else:
                continue
            current.add((layer, t["name"]))
            sample = by_id.get(t["id"])
            if sample is not None:
                self._observe_connection(layer, t["name"], t["name"], sample, now_ms)
        for layer, key in self._conn_alert_keys - current:   # hedef artık etkin değil
            self.alerts.close_key(now_ms, layer, None, key)
        self._conn_alert_keys = current

    def _observe_connection(self, layer: str, key: str, detail: str, sample: _Sample,
                            now_ms: int, evaluate_quality: bool = True) -> None:
        if evaluate_quality:
            loss = sample.loss_pct if sample.loss_samples >= MIN_LOSS_SAMPLES else None
            for metric, value in (("latency_ms", sample.rtt_ms),
                                  ("jitter_ms", sample.jitter_ms), ("loss_pct", loss)):
                self.alerts.observe(now_ms, layer, metric, key, value, sample.target_id, detail)
        if layer == "main":
            self.alerts.observe(now_ms, layer, "silence_ms", key, sample.lastrcv_ms,
                                sample.target_id, detail)

    def _game_pids(self, names: list[str]) -> list[int]:
        """Yalnız oyun süreçlerinin pid'leri (wineserver gibi eşlik edenler hariç)."""
        if self._tick_game is None:
            return self._last_game_pids
        wanted = set(names)
        pids = sorted({pid for _t, _k, sock, _s, _m in self._tick_game
                       for name, pid in zip(sock.processes, sock.pids) if name in wanted})
        self._last_game_pids = pids
        return pids

    def _feed_host(self, now_ms: int, mono_s: float, cfg: dict) -> None:
        sampler = self._host_sampler
        if sampler is None or not sampler.due(mono_s):
            return
        sample = sampler.sample(now_ms, self._game_pids(cfg["game_process_names"]))
        previous_mono, self._last_host_mono = self._last_host_mono, mono_s
        self._db.insert_host_sample(sample)
        if self.alerts is None:
            return
        for metric in _HOST_ALERT_METRICS:
            self.alerts.observe(now_ms, "host", metric, _HOST_ALERT_KEY, getattr(sample, metric))
        if sample.gpu_temp_c is None:    # ekran kartı okunamıyor: açık uyarı bayat kalmasın
            self.alerts.close_key(now_ms, "host", "gpu_temp_c", _GPU_ALERT_KEY)
        else:
            self.alerts.observe(now_ms, "host", "gpu_temp_c", _GPU_ALERT_KEY, sample.gpu_temp_c)
        nic_key = sample.iface or _NIC_ALERT_FALLBACK_KEY
        if self._nic_alert_key is not None and self._nic_alert_key != nic_key:
            self.alerts.close_key(now_ms, "nic", None, self._nic_alert_key)   # kart değişti
        self._nic_alert_key = nic_key
        if previous_mono is not None and mono_s > previous_mono:
            errors = sample.rx_err + sample.rx_drop + sample.tx_err + sample.tx_drop
            self.alerts.observe(now_ms, "nic", "errors_per_min", nic_key,
                                errors * 60 / (mono_s - previous_mono))

    # oyun (pasif)

    def _read_game_sockets(self, cfg: dict) -> Optional[dict]:
        """Oyun soketleri (normalize IP anahtarlı); geçici boş okumada None döner."""
        try:
            text = self._readers.ss()
        except Exception:
            log.exception("ss okunamadı")
            text = ""
        if not text.strip():
            # Boş çıktı çoğu zaman geçici okuma hatasıdır; 3 ardışık boşta gerçek sayılır.
            self._empty_ss += 1
            if self._empty_ss < _EMPTY_SS_LIMIT:
                return None
        else:
            self._empty_ss = 0
        found: dict[tuple[str, int], object] = {}
        try:
            parsed = find_game_sockets(parse_ss_tinp(text), cfg["game_process_names"])
        except Exception:
            log.exception("ss çıktısı işlenemedi")
            return None
        for (ip, port), sock in parsed.items():
            key = (normalize_ip(ip), port)
            current = found.get(key)
            if current is None or (sock.lastrcv_ms or 0) < (current.lastrcv_ms or 0):
                found[key] = sock
        return found

    def _game_samples(self, now_ms: int, mono_s: float, warp: str,
                      cfg: dict) -> list[_Sample]:
        sockets = self._read_game_sockets(cfg)
        if sockets is None:
            return []
        main_port = cfg["game_main_port"]
        samples, peers, idle_ids = [], {}, set()
        first_read = not self._sockets_read_once
        game_view: list[tuple] = []    # Faz 2 beslemesi: (hedef, anahtar, soket, örnek, ana mı)
        main_now: list[tuple] = []     # bu turdaki ana bağlantı soketleri (4'lü, "ip:port")
        new_main: list[str] = []       # bu turda yeni görülen ana soketlerin adresleri
        seen_now: set[tuple] = set()   # bu turdaki tüm oyun soketi 4'lüleri
        for (ip, port), sock in sockets.items():
            is_main = port == main_port
            name = "Oyun ana bağlantısı" if is_main else "Oyun bağlantısı"
            target_id = self._target_id("game", ip, port, name, "auto")
            four = (sock.local_ip, sock.local_port, sock.peer_ip, sock.peer_port)
            seen_now.add(four)
            asleep = self._quiet_since_wake((ip, port), four, sock, mono_s)
            sample = self._game_sample(target_id, (ip, port), sock, is_main)
            if asleep:    # geçiş süresindeki gibi: ham değerler yazılır, kademe bilinmiyor
                sample.grace, sample.idle = True, False
            if is_main:
                main_now.append((four, f"{ip}:{port}"))
                self._main_grace(sample, four, f"{ip}:{port}", first_read, new_main,
                                 now_ms, mono_s, warp)
            samples.append(sample)
            game_view.append((target_id, (ip, port), sock, sample, is_main))
            peers[(ip, port)] = target_id
            if sample.idle:
                idle_ids.add(target_id)
                if target_id not in self._idle_ids:  # boşta geçişinde açık olaylar kapanır
                    self._safe_events(self._events.close_target, target_id, now_ms)
        for key, target_id in self._game_peers.items():
            if key in peers:
                continue
            if key[1] == main_port:
                self._safe_events(self._events.instant, target_id, "connection", now_ms,
                                  f"Oyun ana bağlantısı kapandı: {key[0]}:{key[1]}")
            self._safe_events(self._events.close_target, target_id, now_ms)
        self._game_peers, self._idle_ids = peers, idle_ids
        self._socket_state = {k: v for k, v in self._socket_state.items() if k in sockets}
        self._sleep_sockets &= seen_now          # kaybolan soket artık beklenmez
        self._finish_main_tracking(main_now, new_main, now_ms)
        self._sockets_read_once = True
        self._tick_game = game_view
        return samples

    def _quiet_since_wake(self, key: tuple[str, int], four: tuple, sock, mono_s: float) -> bool:
        """Soket uykudan sağ çıktı ve uyanıştan beri hiç veri almadı mı.

        Veri alındığı (lastrcv uyanıştan geçen süreden küçük) ilk turda soket kümeden çıkar ve
        sayaç geçmişi sıfırdan başlar: uyanıştan sonraki yeniden gönderimler kayıp yüzdesine
        girmez. lastrcv okunamıyorsa eski kural işler.
        """
        if four not in self._sleep_sockets:
            return False
        lastrcv = sock.lastrcv_ms
        if (lastrcv is not None and self._wake_mono is not None
                and lastrcv >= (mono_s - self._wake_mono) * 1000):
            return True
        self._sleep_sockets.discard(four)
        self._socket_state.pop(key, None)
        return False

    def _main_grace(self, sample: _Sample, four: tuple, address: str, first_read: bool,
                    new_main: list[str], now_ms: int, mono_s: float, warp: str) -> None:
        """Ana bağlantı soketi yeniyse geçiş süresini başlatır; süre içindeki satırı işaretler.

        Yeni = 4'lüsü daha önce görülmemiş ve monitörün ilk başarılı soket okumasından sonra
        gelmiş (ilk okumadaki soketlerin yaşı bilinmez; onlara eski kural uygulanır). Süre
        tekdüze saatle ölçülür; satırlar ham değerleriyle kaydedilir ama kademesi "unknown"
        olur, olaylara girmez ve "boşta" sayılmaz.
        """
        is_new = four not in self._main_seen
        if is_new:
            self._main_seen.append(four)
            if not first_read:
                self._grace[four] = _Grace(mono_s)
                if not new_main:   # aynı turda birden çok yeni soket olsa da tek satır açılır
                    self._safe_diag("main_reconnect_start", four, now_ms, warp,
                                    self._last_main_peer, address, sample.rtt_ms, MAIN_GRACE_S)
                new_main.append(address)
        grace = self._grace.get(four)
        if grace is None:
            return
        if mono_s - grace.start_mono < MAIN_GRACE_S:
            sample.grace, sample.idle = True, False
            if not is_new:
                self._safe_diag("main_reconnect_sample", four, sample.rtt_ms)
        else:
            del self._grace[four]
            self._safe_diag("main_reconnect_end", four, now_ms, sample.rtt_ms)

    def _finish_main_tracking(self, main_now: list[tuple], new_main: list[str],
                              now_ms: int) -> None:
        current = {four for four, _ in main_now}
        for four in [f for f in self._grace if f not in current]:
            del self._grace[four]      # soket geçiş süresi bitmeden kayboldu
            self._safe_diag("main_reconnect_end", four, now_ms, None)
        addresses = [address for _, address in main_now]
        if new_main:
            self._last_main_peer = new_main[0]
        elif addresses and self._last_main_peer not in addresses:
            self._last_main_peer = addresses[0]

    def _game_sample(self, target_id: int, key: tuple[str, int], sock,
                     is_main: bool = False) -> _Sample:
        four_tuple = (sock.local_ip, sock.local_port, sock.peer_ip, sock.peer_port)
        state = self._socket_state.get(key)
        data_delta = None
        if state is None or state.four_tuple != four_tuple:
            state = _SocketState(four_tuple, sock.retrans_total, sock.data_segs_out)
            self._socket_state[key] = state
        else:
            data_delta = max(0, sock.data_segs_out - state.data_segs)
            retrans_delta = max(0, sock.retrans_total - state.retrans)
            state.deltas.append((retrans_delta, data_delta))
            state.retrans, state.data_segs = sock.retrans_total, sock.data_segs_out
        # Ana bağlantıda gerçek donma da az veri + uzayan lastrcv olarak görünür; orada eski kural
        # geçerlidir: yalnızca hiç veri gitmediyse ve uzun süredir bir şey alınmadıysa boşta.
        # Diğer bağlantılarda bu turda MIN_EVAL_SEGS'ten az veri parçası giden soket boşta
        # sayılır: dakikada bir parça alışverişi yapan bağlantının bayat rtt/rttvar değerleri
        # sahte olay açmasın. İlk gözlemde fark yoktur (None); o zaman yalnızca lastrcv'ye
        # bakılır, böylece uzun süredir sessiz bir soketin eski RTT değerleri sahte olay açmaz.
        quiet = sock.lastrcv_ms is not None and sock.lastrcv_ms > IDLE_LASTRCV_MS
        if data_delta is None:
            idle = quiet
        elif is_main:
            idle = data_delta == 0 and quiet
        else:
            idle = data_delta < MIN_EVAL_SEGS
        return _Sample(target_id, True, sock.rtt_ms, sock.rttvar_ms,
                       passive_loss_pct(list(state.deltas)), idle, sock.rttvar_ms,
                       sock.retrans_total, sock.data_segs_out, sock.lastrcv_ms,
                       len(state.deltas))

    # aktif hedefler

    def _list_active_targets(self) -> list[dict]:
        targets = self._db.list_targets()
        for t in targets:
            self._remember(t["kind"], t["host"], t["port"], t["id"])
        return [t for t in targets if t["kind"] != "game"]

    def _active_samples(self, mono_s: float, targets: list[dict]) -> list[_Sample]:
        with self._state_lock:
            game_ips = set(self._game_ips)
        self._active_state = {t["id"]: self._active_state.get(t["id"], _ActiveState())
                              for t in targets}
        samples, due = [], []
        self._tick_resolved = resolved = {}   # yalnızca tanı görünümü içindir; yeniden çözümleme yapılmaz
        for t in targets:
            state = self._active_state[t["id"]]
            ip = self._resolve(t["host"])
            if not _is_ip_literal(t["host"]):
                resolved[t["host"]] = ip
            if ip is not None and ip in game_ips:
                continue  # oyun adreslerine aktif ölçüm yapılmaz
            if ((ip is None or not _is_private(ip)) and state.last_probe_s is not None
                    and mono_s - state.last_probe_s < ACTIVE_MIN_INTERVAL_S):
                continue
            state.last_probe_s = mono_s
            if ip is None:
                samples.append(self._record(t["id"], state, ProbeResult(False, None, "ad çözülemedi")))
            else:
                due.append((t, ip, state))
        if due:
            with ThreadPoolExecutor(max_workers=_MAX_WORKERS) as pool:
                results = list(pool.map(lambda d: self._probe(d[0], d[1]), due))
            samples += [self._record(t["id"], state, result)
                        for (t, _ip, state), result in zip(due, results)]
        return samples

    def _probe(self, target: dict, ip: str) -> ProbeResult:
        """Tek ölçüm; beklenmeyen istisna başarısız ölçüme çevrilir."""
        try:
            kind = target["kind"]
            if kind == "tcp" and target["port"] is not None:
                return self._readers.tcp(ip, target["port"])
            if kind == "dns":
                return self._readers.dns(ip)
            if kind == "icmp":
                return self._readers.icmp(ip)
            return ProbeResult(False, None, "geçersiz hedef")
        except Exception:
            log.exception("Ölçüm beklenmedik şekilde başarısız: %s %s", target["kind"], target["name"])
            return ProbeResult(False, None, "beklenmeyen hata")

    @staticmethod
    def _record(target_id: int, state: _ActiveState, result: ProbeResult) -> _Sample:
        ok = bool(result.ok)
        state.oks.append(ok)
        rtt = result.rtt_ms if ok else None
        if rtt is not None:
            state.rtts.append(rtt)
        return _Sample(target_id, ok, rtt, jitter_ms(list(state.rtts)),
                       loss_pct(list(state.oks)), loss_samples=len(state.oks))

    # değerlendirme ve yazma

    def _evaluate(self, samples: list[_Sample], now_ms: int, warp: str,
                  cfg: dict) -> list[MeasurementRow]:
        limits = cfg["thresholds"]
        rows = []
        for s in samples:
            if s.grace:  # yeni ana soketin geçiş süresi: ham değerler yazılır, kademe bilinmiyor
                tier = "unknown"
            elif s.idle:  # boşta satırlar sınıflandırılmaz, olaylara gitmez
                tier = "idle"
            else:
                values = {metric: getattr(s, attr) for metric, attr in _METRIC_KEYS}
                if s.loss_samples < MIN_LOSS_SAMPLES:
                    # Birkaç örnekten çıkan kayıp yüzdesi güvenilmez (ilk başarısız örnek %100
                    # okunur): satıra yazılır ama kademe ve olaylar yalnızca gecikme/titremeye bakar.
                    values["loss_pct"] = None
                tier = worst_tier(classify(values[m], limits[m]["yellow"], limits[m]["red"])
                                  for m, _ in _METRIC_KEYS)
                self._safe_events(self._events.observe, s.target_id, now_ms, values, limits)
            rows.append(MeasurementRow(
                now_ms, s.target_id, s.ok, s.rtt_ms, s.jitter_ms, s.loss_pct, warp, tier,
                s.idle, s.rttvar_ms, s.retrans_total, s.data_segs_out, s.lastrcv_ms))
        return rows

    def _persist(self, rows: list[MeasurementRow], mono_s: float, now_ms: int,
                 cfg: dict) -> None:
        if rows:
            self._db.insert_measurements(rows)
            self._db.mark_seen(sorted({r.target_id for r in rows}), now_ms)
        if self._last_purge_s is None or mono_s - self._last_purge_s >= PURGE_EVERY_S:
            self._last_purge_s = mono_s
            retention = cfg["retention_days"]
            try:
                self._db.purge_old(now_ms, int(retention["measurements"]),
                                   int(retention["events"]))
            except Exception:
                log.exception("Eski kayıtlar temizlenemedi")

    # --- döngü ------------------------------------------------------------

    def _run(self, stop_event: threading.Event) -> None:
        while not stop_event.is_set():
            started = time.monotonic()
            try:
                self.tick()
            except Exception:
                log.exception("Ölçüm turunda beklenmeyen hata")
            interval = float(self.settings()["interval_s"])
            # Tur aralığı aşarsa bekleme sıfır olur ve tur birikmeden hemen başlar.
            stop_event.wait(max(0.0, started + interval - time.monotonic()))

    def start(self) -> None:
        with self._lifecycle_lock:
            thread = self._thread
            if thread is not None and thread.is_alive():
                if not self._stop_event.is_set():
                    return
                thread.join(timeout=_RESTART_JOIN_S)  # durdurulan tur bitsin
                if thread.is_alive():
                    log.error("Eski ölçüm iş parçacığı bitmedi; yeniden başlatılamadı")
                    return
            try:
                self.ensure_default_targets()
            except Exception:
                log.exception("Varsayılan hedefler eklenemedi")
            self._stopping = False
            self._last_suspended_s = None   # duraklamadaki uyku, Başlat'tan sonra uyku sayılmaz
            self._stop_event = threading.Event()
            self._thread = threading.Thread(target=self._run, args=(self._stop_event,),
                                            name="ag-izleyici-olcum", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._lifecycle_lock:
            self._stopping = True       # süren tur, bayrak kalkana dek olay açmaz
            self._stop_event.set()
            thread = self._thread
            if thread is not None:
                thread.join(timeout=_STOP_JOIN_S)
        # Duraklama olayları açık bırakmaz; Başlat sonrası ihlal yeni olay açar. Süren tur
        # bitene kadar (en çok _STOP_LOCK_WAIT_S) beklenir; takılmışsa yine de kapatılır.
        locked = self._tick_lock.acquire(timeout=_STOP_LOCK_WAIT_S)
        try:
            if not locked:
                log.warning("Süren ölçüm turu zamanında bitmedi; açık olaylar yine de kapatılıyor")
            now_ms = int(self._clock() * 1000)
            self._safe_events(self._events.close_all, now_ms)
            # Tanılar son ölçüm turunun zamanıyla kapanır (duraklamaya yayılmaz).
            self._close_alerts(now_ms if self._last_tick_ms is None else self._last_tick_ms)
            self._safe_diag("close_all", now_ms if self._last_tick_ms is None
                            else self._last_tick_ms)
            if locked:   # Başlat sonrası hızlar duraklamayı kapsamasın: sayaçlar sıfırdan başlar
                self._reset_rate_state()
                # Duraklamadan sonraki ilk tur uyku karşılaştırması yapmaz (duraklama uyku sayılmaz).
                self._last_suspended_s = None
        finally:
            if locked:
                self._tick_lock.release()

    def _close_alerts(self, ts_ms: int) -> None:
        if self.alerts is None:
            return
        try:
            self.alerts.close_all(ts_ms)
        except Exception:
            log.exception("Uyarılar kapatılamadı")

    def is_running(self) -> bool:
        thread = self._thread
        return (thread is not None and thread.is_alive()
                and not self._stop_event.is_set())

    def warp_status(self) -> str:
        return self._warp or "unknown"

    def shutdown(self) -> None:
        self.stop()
        now_ms = int(self._clock() * 1000)
        self._events.close_all(now_ms)
        self._close_alerts(now_ms if self._last_tick_ms is None else self._last_tick_ms)
        self._safe_diag("close_all", now_ms if self._last_tick_ms is None
                        else self._last_tick_ms)
