"""Saatlik yapay zekâ değerlendirmesinin içeriği (Faz 2): ölçüm özeti, önemli anlar, maskeleme.

Yapay zekâ servisine giden her şey buradan geçer. Sayıları burada hesaplarız; servis yalnız
yorumlar. İçerikte IPv4/IPv6 adresi, ana makine adı, kullanıcı adı ve klasör yolu bulunmaz:
bilinen adresler rolüne göre etiketlenir (`ana_sunucu_A`, `durak_3_ev`...), kalanı `[adres]`
olur ve içeriğin tamamı en sonda bir kez daha taranır.
"""

import bisect
import copy
import getpass
import ipaddress
import json
import math
import re
import statistics
from datetime import datetime
from types import SimpleNamespace
from typing import Iterable, Optional

from .diagnosis import CODE_HOST_SLEEP
from .host_readers import HOST_INTERVAL_S
from .route_trace import ROUTE_TARGETS, analyze_trace
from .stats import JITTER_WINDOW
from .thresholds import LAYER_THRESHOLDS, PCAP_GAP_MS, layer_tier

# monitor.py'de ana soketin hedef adı; hedef tablosundan ana/yan sunucu ayrımı bununla yapılır.
MAIN_TARGET_NAME = "Oyun ana bağlantısı"

DAY_MS = 86_400_000
WINDOW_SPAN_S = 60            # an çevresinde ±60 sn
WINDOW_SLICE_S = 10           # 10 sn'lik dilimler
MAX_WINDOWED_MOMENTS = 5
MAX_MOMENTS = 30
TRACE_NEAR_MS = 10 * 60 * 1000
PREVIOUS_REPORTS = 6
DETAIL_MAX_CHARS = 160
EVIDENCE_MAX_CHARS = 600
MAX_BAD_HOPS_SHOWN = 6
MAX_WARP_CHANGES = 10
SIDE_CHECK_MARGIN_MS = 5000   # yan sıçramada ana bağlantıya bakılan pencerenin ±payı
# Ana sessizliği bu aralıkta başlayan bir yenilenmeyle biterse "yeniden bağlanmayla bitti" sayılır:
# [bitiş − RECONNECT_BEFORE_END_MS, bitiş + RECONNECT_AFTER_SILENCE_MS]
RECONNECT_BEFORE_END_MS = 2000
RECONNECT_AFTER_SILENCE_MS = 10_000
# Genel durum kuralının eşikleri (süre = önemli katmanlardaki toplam süre).
STATUS_DURATION_S = 60
STATUS_RED_COUNT = 5            # kırmızı bölüm sayısı (birleştirilmiş aralıklar)
STATUS_MERGE_GAP_MS = 5000      # bu kadar ya da daha az boşluklu anlar tek bölüm sayılır
# Uykuya geçiş: bilgisayar uyurken ağ kartı kapatılır; uykunun başlangıcından en çok bu kadar
# önce başlayıp uykuyla (±SLEEP_EDGE_MS) biten anlar ve bu aralıktaki ölçümler ağ arızası değildir.
PRE_SLEEP_MS = 10_000
SLEEP_EDGE_MS = 2000
# Router/internet titreme ve kayıp anlarında asıl sıçramanın süresi: titreme son JITTER_WINDOW,
# kayıp son LOSS_WINDOW denemeden hesaplandığı için tek bir sıçrama göstergeyi çok daha uzun
# süre yüksek tutar. Asıl süre, anın başlangıcından en çok RAW_LOOKBACK_PROBES deneme önce ile
# anın sonu arasındaki ham sıçramalardan (ardışık gecikme farkı sarı titreme eşiğini aşan
# örnekler / yanıtsız denemeler) bulunur.
RAW_LOOKBACK_PROBES = 2
PROBE_INTERVAL_MS = 2000

# --- adres kalıpları ---------------------------------------------------------------------

# IPv6 adayı: en az iki ":" içeren onaltılık/":"/"." dizisinin ipaddress ile doğrulanan en uzun
# parçası. Saat dizgeleri ("14:00:00") ve MAC adresleri geçerli IPv6 olmadığından eşleşmez; ":"
# ya da harfle bitişik yazılmış adresler ("v6:2001:db8::1") ve IPv4 gömülü adresler
# ("::ffff:1.2.3.4") yakalanır.
_RUN_RE = re.compile(r"[0-9A-Fa-f:.]{2,}")
_SCOPE_RE = re.compile(r"%[0-9A-Za-z._-]+")
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


def _is_ipv6(candidate: str) -> bool:
    try:
        ipaddress.IPv6Address(candidate)
        return True
    except ValueError:
        return False


class _Ipv6Matcher:
    """`re.Pattern` benzeri: `findall`, `sub` (geri çağrı `.group(0)` olan bir nesne alır).

    Bir dizide (run) herhangi bir yerde geçerli bir IPv6 varsa dizinin, EN ERKEN geçerli
    başlangıçtan EN GEÇ geçerli bitişe kadar olan kısmı bütünüyle adres sayılır: öndeki serbest
    bir onaltılık karakter ("c:1:2:...") fazla maskelenebilir ama adresin hiçbir parçası açıkta
    kalmaz. Aday uzunluğu en çok 45 karakterdir (bir IPv6 metninin üst sınırı); bu yüzden
    maliyet dizi uzunluğuyla doğrusal artar.
    """

    MAX_ADDRESS_CHARS = 45

    @classmethod
    def _run_span(cls, token: str) -> Optional[tuple[int, int]]:
        colons = [i for i, c in enumerate(token) if c == ":"]
        if len(colons) < 2:
            return None
        first = last = None
        limit = cls.MAX_ADDRESS_CHARS
        for i in range(len(token)):
            if token[i] not in _HEX_DIGITS and not token.startswith("::", i):
                continue
            k = bisect.bisect_left(colons, i)
            if k + 1 >= len(colons) or colons[k + 1] - i >= limit:
                continue             # 45 karakter içinde iki ":" yok: geçerli adres olamaz
            for j in range(min(len(token), i + limit), colons[k + 1], -1):
                if _is_ipv6(token[i:j]):
                    first = i if first is None else first
                    last = j if last is None else max(last, j)
                    break
        return None if first is None else (first, last)

    @classmethod
    def spans(cls, text: str) -> list[tuple[int, int]]:
        found = []
        for run in _RUN_RE.finditer(text):
            token = run.group(0)
            if token.count(":") < 2 or _HEX_DIGITS.isdisjoint(token):
                continue
            span = cls._run_span(token)
            if span is None:
                continue
            start, end = run.start() + span[0], run.start() + span[1]
            scope = _SCOPE_RE.match(text, end) if span[1] == len(token) else None
            found.append((start, scope.end() if scope else end))
        return found

    def findall(self, text: str) -> list[str]:
        return [text[a:b] for a, b in self.spans(text)]

    def sub(self, repl, text: str) -> str:
        out, last = [], 0
        for a, b in self.spans(text):
            out.append(text[last:a])
            out.append(repl(SimpleNamespace(group=lambda _n=0, _t=text[a:b]: _t)))
            last = b
        out.append(text[last:])
        return "".join(out)


IPV4_RE = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?!\d)")
IPV6_RE = _Ipv6Matcher()

_IPV4_WITH_PORT_RE = re.compile(IPV4_RE.pattern + r"(?::\d{1,5}(?!\d))?")
_PATH_RE = re.compile(r"(?<!\w)(?:/(?:home|root|Users)(?:/[^\s\"'<>,;()\[\]{}]*)?|~/[^\s\"'<>,;()\[\]{}]*)")
_DOMAIN_RE = re.compile(
    r"(?<![\w.-])(?:[a-z0-9-]+\.)+(?:com|net|org|io|gg|tr|de|co|gov|edu|app|dev|tv|me|us|uk|eu|ru|info)(?![\w-])",
    re.IGNORECASE)


def _letters(n: int) -> str:
    """1 -> A, 26 -> Z, 27 -> AA ..."""
    out = ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out = chr(ord("A") + rem) + out
    return out


def _parse_ip(text: str):
    try:
        parsed = ipaddress.ip_address(text.split("%", 1)[0])
    except ValueError:
        return None
    mapped = getattr(parsed, "ipv4_mapped", None)    # ::ffff:1.2.3.4 -> 1.2.3.4
    return mapped if mapped is not None else parsed


_CGNAT = ipaddress.ip_network("100.64.0.0/10")


class Masker:
    """Adresleri tutarlı etiketlerle değiştirir; aynı adres her yerde aynı etiketi alır."""

    def __init__(self, hostnames=(), usernames=()):
        self._labels: dict[str, str] = {}
        self._counts: dict[str, int] = {}
        names = sorted({h.strip().lower() for h in hostnames
                        if h and h.strip() and _parse_ip(h.strip()) is None},
                       key=len, reverse=True)
        self._hostname_re = (re.compile(
            r"(?<![\w.-])(?:%s)(?![\w-])" % "|".join(re.escape(n) for n in names),
            re.IGNORECASE) if names else None)
        users = sorted({u for u in usernames if u and len(u) >= 4}, key=len, reverse=True)
        self._user_re = (re.compile(
            r"(?<![\w-])(?:%s)(?![\w-])" % "|".join(re.escape(u) for u in users))
            if users else None)

    def label(self, ip: str, role: str) -> str:
        """`role`: ana_sunucu | yan_sunucu | router | internet | durak. Çözülemeyen adres `[adres]`."""
        parsed = _parse_ip(str(ip)) if ip is not None else None
        if parsed is None:
            return "[adres]"
        key = str(parsed)
        if key in self._labels:
            return self._labels[key]
        n = self._counts.get(role, 0) + 1
        self._counts[role] = n
        if role == "durak":
            if parsed.is_private:
                name = f"durak_{n}_ev"
            elif parsed.version == 4 and parsed in _CGNAT:
                name = f"durak_{n}_saglayici"
            else:
                name = f"durak_{n}"
        else:
            name = f"{role}_{_letters(n)}"
        self._labels[key] = name
        return name

    def _known(self, text: str) -> str:
        parsed = _parse_ip(text)
        return self._labels.get(str(parsed), "[adres]") if parsed is not None else "[adres]"

    def scrub(self, text):
        if not isinstance(text, str):
            return text
        out = text
        if self._hostname_re is not None:
            out = self._hostname_re.sub("[ad]", out)
        out = _PATH_RE.sub("[yol]", out)
        out = IPV6_RE.sub(lambda m: self._known(m.group(0)), out)
        out = _IPV4_WITH_PORT_RE.sub(lambda m: self._known(m.group(0).split(":", 1)[0]), out)
        out = _DOMAIN_RE.sub("[ad]", out)
        if self._user_re is not None:
            out = self._user_re.sub("[kullanici]", out)
        return out

    def scrub_obj(self, obj):
        if isinstance(obj, dict):
            return {self.scrub(k): self.scrub_obj(v) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [self.scrub_obj(v) for v in obj]
        return self.scrub(obj)


# --- yardımcılar -------------------------------------------------------------------------

def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000).astimezone().isoformat(timespec="seconds")


def _clock(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000).astimezone().strftime("%H:%M:%S")


def _num(value) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    return round(float(value), 1)


def _p95(sorted_values: list) -> float:
    return sorted_values[max(0, math.ceil(0.95 * len(sorted_values)) - 1)]


class _Series:
    """(katman, ölçüm) başına zaman sıralı değerler."""

    def __init__(self):
        self._data: dict[tuple[str, str], list] = {}
        self._sorted: Optional[dict] = None

    def add(self, layer: str, metric: str, ts_ms: int, value) -> None:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return
        if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
            return
        self._data.setdefault((layer, metric), []).append((ts_ms, float(value)))

    def finish(self) -> None:
        self._sorted = {}
        for key, pairs in self._data.items():
            pairs.sort(key=lambda p: p[0])
            self._sorted[key] = ([p[0] for p in pairs], [p[1] for p in pairs])

    def keys(self):
        return self._sorted.keys()

    def times_values_between(self, key, lo: int, hi: int) -> tuple[list[int], list[float]]:
        """[lo, hi) aralığındaki (zamanlar, değerler)."""
        times, values = self._sorted[key]
        a, b = bisect.bisect_left(times, lo), bisect.bisect_left(times, hi)
        return times[a:b], values[a:b]

    def last_values_until(self, key, ts: int, count: int) -> list[float]:
        """`ts` dahil, ona kadarki son `count` değer."""
        if key not in self._sorted:
            return []
        times, values = self._sorted[key]
        end = bisect.bisect_right(times, ts)
        return values[max(0, end - count):end]

    def values_between(self, key, lo: int, hi: int) -> list[float]:
        """[lo, hi) aralığındaki değerler."""
        times, values = self._sorted[key]
        return values[bisect.bisect_left(times, lo):bisect.bisect_left(times, hi)]


def _stats(layer: str, metric: str, values: list[float]) -> dict:
    ordered = sorted(values)
    count = len(values)
    result = {"ortanca": _num(statistics.median(ordered)), "p95": _num(_p95(ordered)),
              "en_kotu": _num(ordered[-1])}
    if (layer, metric) in LAYER_THRESHOLDS:      # eşiksiz ölçümde sarı/kırmızı yüzdesi anlamsız
        tiers = [layer_tier(layer, metric, v) for v in values]
        result["sari_yuzde"] = _num(100 * tiers.count("yellow") / count)
        result["kirmizi_yuzde"] = _num(100 * tiers.count("red") / count)
    result["ornek"] = count
    return result


def _role_labels(targets: list[dict]) -> dict[int, str]:
    """Hedef kimliği -> rol etiketi (ana_sunucu, yan_sunucu_1, router, internet_2 ...)."""
    groups: dict[str, list[int]] = {}
    for t in targets:
        layer = _layer_of(t)
        if layer is not None:
            groups.setdefault(layer, []).append(t["id"])
    base = {"main": "ana_sunucu", "yan": "yan_sunucu", "router": "router", "internet": "internet"}
    out = {}
    for layer, ids in groups.items():
        for i, target_id in enumerate(sorted(ids), 1):
            out[target_id] = base[layer] if len(ids) == 1 and layer in ("main", "router") \
                else f"{base[layer]}_{i}"
    return out


def _layer_of(target: dict) -> Optional[str]:
    kind = target["kind"]
    if kind == "game":
        return "main" if target["name"] == MAIN_TARGET_NAME else "yan"
    if kind == "icmp":
        return "router"
    if kind in ("dns", "tcp"):
        return "internet"
    return None


_ROLE_OF_LAYER = {"main": "ana_sunucu", "yan": "yan_sunucu", "router": "router",
                  "internet": "internet"}


# --- içerik kurma ------------------------------------------------------------------------

# Eşiği olmayan, yalnız dağılımı raporlanan akış ve bilgisayar ölçümleri.
_FLOW_METRICS = ("in_bps", "out_bps", "lastsnd_ms", "minrtt_ms", "delivery_bps")
_HOST_METRICS = ("cpu_psi", "mem_psi", "disk_busy_pct", "gpu_temp_c",
                 "rx_bps", "tx_bps", "game_cpu_pct", "gpu_util_pct", "gpu_clock_mhz")


def _collect_series(measurements, host_rows, targets_by_id, flow_rows=()) -> tuple:
    """Katman serileri, oyun dakikaları, WARP satırları ve internet hedefi başına seriler.

    Yeni ana soketin geçiş süresindeki satırlar (kademe "unknown") ana bağlantı serilerine
    girmez: karakter/sunucu geçişindeki sessizlik donma değildir ve `main_reconnect` tanısı
    olarak zaten anlardadır."""
    series = _Series()
    per_target = _Series()              # (hedef kimliği, ölçüm): internet tek hedef ayrımı için
    grace = _Series()                   # ana soket geçiş satırlarının zamanları (yan anlar için)
    raw = _Series()                     # router/internet hedefi başına ham gecikme ve yanıtsızlık
    game_minutes: set[int] = set()
    warp_rows: list[tuple[int, str]] = []
    for row in measurements:
        target = targets_by_id.get(row["target_id"])
        if target is None:
            continue
        ts = row["ts_ms"]
        warp_rows.append((ts, row["warp"]))
        layer = _layer_of(target)
        if target["kind"] == "game":
            game_minutes.add(ts // 60_000)
        if layer == "main":
            if row["tier"] == "unknown":
                grace.add("main", "gecis", ts, 1)
                continue
            series.add("main", "silence_ms", ts, row["lastrcv_ms"])
        elif layer not in ("router", "internet") or target["source"] != "default":
            continue
        if layer in ("router", "internet"):
            raw.add(row["target_id"], "fail", ts, 0 if row["ok"] else 1)
            raw.add(row["target_id"], "rtt", ts, row["rtt_ms"])
        if row["idle"]:
            continue
        series.add(layer, "latency_ms", ts, row["rtt_ms"])
        series.add(layer, "jitter_ms", ts, row["jitter_ms"])
        series.add(layer, "loss_pct", ts, row["loss_pct"])
        if layer == "internet":
            per_target.add(row["target_id"], "latency_ms", ts, row["rtt_ms"])
            per_target.add(row["target_id"], "loss_pct", ts, row["loss_pct"])
            per_target.add(row["target_id"], "jitter_ms", ts, row["jitter_ms"])
    for row in flow_rows:          # yalnız ana soketin akışı; yan soketler özete girmez
        target = targets_by_id.get(row["target_id"])
        if target is None or _layer_of(target) != "main":
            continue
        game_minutes.add(row["ts_ms"] // 60_000)      # ana soketin akışı varsa oyun açıktır
        for metric in _FLOW_METRICS:
            series.add("akis", metric, row["ts_ms"], row[metric])
    previous_ts = None
    for row in host_rows:
        ts = row["ts_ms"]
        if row["game_state"] is not None:
            game_minutes.add(ts // 60_000)
        for metric in _HOST_METRICS:
            series.add("host", metric, ts, row[metric])
        errors = sum(row[k] or 0 for k in ("rx_err", "rx_drop", "tx_err", "tx_drop"))
        elapsed_ms = ts - previous_ts if previous_ts is not None else HOST_INTERVAL_S * 1000
        if elapsed_ms > 0:
            series.add("nic", "errors_per_min", ts, errors * 60_000 / elapsed_ms)
        previous_ts = ts
    series.finish()
    per_target.finish()
    grace.finish()
    raw.finish()
    return series, game_minutes, warp_rows, per_target, grace, raw


def _warp_summary(warp_rows, hour_start: int, hour_end: int) -> dict:
    rows = sorted((r for r in warp_rows if hour_start <= r[0] < hour_end), key=lambda r: r[0])
    if not rows:
        return {"durum": "bilinmiyor", "degisimler": []}
    changes, current = [], rows[0][1]
    for ts, state in rows[1:]:
        if state != current:
            changes.append({"saat": _clock(ts), "durum": state})
            current = state
    return {"baslangic": rows[0][1], "durum": current, "degisimler": changes[:MAX_WARP_CHANGES]}


SLEEP_NOTE = "The computer was asleep; no measurements were taken and this is not a network fault."


def _sleep_summary(db, hour_start: int, hour_end: int) -> dict:
    """Saate düşen bilgisayar uykusu dönemleri (`host_sleep` tanıları), saate kırpılmış."""
    periods, total_ms = [], 0
    rows = [d for d in db.diagnostics_between(hour_start, hour_end) if d["code"] == CODE_HOST_SLEEP]
    for d in sorted(rows, key=lambda r: (r["start_ms"], r["id"])):
        lo = max(d["start_ms"], hour_start)
        hi = min(hour_end if d["end_ms"] is None else d["end_ms"], hour_end)
        if hi <= lo:
            continue
        total_ms += hi - lo
        periods.append({"baslangic": _iso(lo), "bitis": _iso(hi), "sure_sn": int((hi - lo) / 1000)})
    return {"sure_dk": round(total_ms / 60_000, 1), "donemler": periods, "aciklama": SLEEP_NOTE}


GAME_CLOSED_NOTE = ("The game was not running this hour, so the main connection was not measured; "
                    "do not describe its state or give numbers for it.")

SLEEP_EDGE_NOTE = ("Moments that ended when the computer went to sleep are left out and only "
                   "counted in 'uykuya_gecis_anlari': the network card is switched off at that "
                   "moment, so they are not a network fault.")


def _sleep_starts(db, from_ms: int, to_ms: int) -> list[int]:
    """[from_ms, to_ms] aralığında başlayan bilgisayar uykularının başlangıçları."""
    return sorted(d["start_ms"] for d in db.diagnostics_between(from_ms, to_ms)
                  if d["code"] == CODE_HOST_SLEEP and from_ms <= d["start_ms"] <= to_ms)


def _before_sleep(ts_ms: int, sleep_starts: list[int]) -> bool:
    """Ölçüm zamanı bir uykunun başlangıcından en çok PRE_SLEEP_MS önce mi (uykuya geçiş)."""
    return any(start - PRE_SLEEP_MS <= ts_ms <= start for start in sleep_starts)


def _drop_pre_sleep(moments: list[dict], sleep_starts: list[int]) -> tuple[list[dict], int]:
    """Uykunun başlangıcından en çok PRE_SLEEP_MS önce başlayıp uykuyla (±SLEEP_EDGE_MS) biten
    anları ayıklar (yol takibi hariç: o ölçüm ayrı ve seyrek); (kalanlar, ayıklanan sayısı).
    Anlar `_start` ve `_end` (ham bitiş, None = sürüyor) taşır."""
    kept, dropped = [], 0
    for m in moments:
        start, end = m["_start"], m.get("_end")
        if m["katman"] != "route" and any(
                s - PRE_SLEEP_MS <= start <= s
                and (end is None or abs(end - s) <= SLEEP_EDGE_MS)
                for s in sleep_starts):
            dropped += 1
            continue
        kept.append(m)
    return kept, dropped


def _raw_spikes(raw: _Series, layer: str, target_id, metric: str, lo: int, hi: int) -> list[int]:
    """[lo, hi] aralığında asıl sıçramaların zamanları: kayıpta yanıtsız denemeler, titremede
    bir önceki gecikmeye göre farkı sarı titreme eşiğini aşan örnekler."""
    if metric == "loss_pct":
        key = (target_id, "fail")
        if key not in raw.keys():
            return []
        times, values = raw.times_values_between(key, lo, hi + 1)
        return [t for t, v in zip(times, values) if v]
    key = (target_id, "rtt")
    if key not in raw.keys():
        return []
    times, values = raw.times_values_between(key, lo - PROBE_INTERVAL_MS * 3, hi + 1)
    limit = LAYER_THRESHOLDS[(layer, "jitter_ms")][0]
    return [t for (_, a), (t, b) in zip(zip(times, values), zip(times[1:], values[1:]))
            if t >= lo and abs(b - a) >= limit]


def _trim_spread_durations(moments: list[dict], raw: _Series) -> None:
    """Router/internet titreme ve kayıp anlarının süresini asıl sıçramaların süresine indirir
    (anın başlangıcı değişmez, süre yalnız kısalır). Ham sıçrama bulunamazsa dokunmaz.

    Bilerek internet tek hedef ayrımından ÖNCE çalışır: diğer hedeflere anın asıl süresinin
    ±5 sn penceresinde bakılır. Şişmiş süreyle pencere uzar, diğer hedefin kısa sıçraması %20
    payının altında kalır ve birlikte bozulan hedefler "tek hedef" sanılırdı (2026-11-28 17:36
    gerçek örneği)."""
    for m in moments:
        if (m["katman"] not in ("router", "internet") or m["metrik"] not in ("jitter_ms", "loss_pct")
                or m.get("_target_id") is None):
            continue
        start = m["_start"]
        end = start + m["sure_sn"] * 1000
        spikes = _raw_spikes(raw, m["katman"], m["_target_id"], m["metrik"],
                             start - RAW_LOOKBACK_PROBES * PROBE_INTERVAL_MS, end)
        if not spikes:
            continue
        real_s = math.ceil((max(spikes) + PROBE_INTERVAL_MS - start) / 1000)
        # Sıçrama anın başlangıcından önce kalsa da süre en az 1 sn (anın kendisi vardı).
        m["sure_sn"] = min(m["sure_sn"], max(1, real_s))


def _window(series: _Series, anchor_ms: int, span_s: int = WINDOW_SPAN_S) -> list[dict]:
    slices = []
    for offset in range(-span_s, span_s, WINDOW_SLICE_S):
        lo = anchor_ms + offset * 1000
        hi = lo + WINDOW_SLICE_S * 1000
        item: dict = {"t": offset}
        for key in series.keys():
            values = series.values_between(key, lo, hi)
            if values:
                item.setdefault(key[0], {})[key[1]] = _num(statistics.median(values))
        slices.append(item)
    return slices


def _cut(text: str) -> str:
    """Kısaltır; adres/ad parçası kalmasın diye YALNIZ maskelenmiş metin verilmelidir."""
    text = " ".join(str(text).split())
    return text if len(text) <= DETAIL_MAX_CHARS else text[:DETAIL_MAX_CHARS - 1] + "…"


_EVENT_LEVELS = {"red": "kirmizi", "yellow": "sari", "info": "bilgi"}


def _moments(db, hour_start: int, hour_end: int, targets: list[dict],
             labels: dict[int, str], masker: Masker) -> list[dict]:
    by_id = {t["id"]: t for t in targets}
    by_name = {t["name"]: t["id"] for t in targets}
    found = []

    def target_id_of(layer: str, key, target_id):
        if target_id is None and layer in ("router", "internet", "main"):
            target_id = by_name.get(key)
        return target_id

    def duration(start, end):
        return max(0, int(((hour_end if end is None else min(end, hour_end)) - start) / 1000))

    for a in db.alerts_between(hour_start, hour_end):
        item = {"kaynak": "uyari", "katman": a["layer"], "metrik": a["metric"],
                "seviye": _EVENT_LEVELS.get(a["level"], a["level"]), "start": a["start_ms"],
                "end": a["end_ms"], "en_kotu": _num(a["worst_value"])}
        resolved = target_id_of(a["layer"], a["key"], a["target_id"])
        item["_target_id"] = resolved
        item["hedef"] = ("ana" if a["layer"] == "main" else
                         "ag_karti" if a["layer"] == "nic" else
                         labels.get(resolved) or a["key"])
        if a["detail"] and a["layer"] == "route":
            item["ayrinti"] = a["detail"]
        found.append(item)
    for e in db.events_between(hour_start, hour_end):
        target = by_id.get(e["target_id"])
        layer = _layer_of(target) if target is not None else None
        item = {"kaynak": "olay", "katman": layer or "bilinmeyen", "metrik": e["metric"],
                "seviye": _EVENT_LEVELS.get(e["level"], e["level"]), "start": e["start_ms"],
                "end": e["end_ms"], "en_kotu": _num(e["worst_value"]),
                "_target_id": e["target_id"]}
        if layer is not None:
            item["hedef"] = labels.get(e["target_id"])
        if e["detail"]:
            item["ayrinti"] = e["detail"]
        found.append(item)
    for d in db.diagnostics_between(hour_start, hour_end):
        if d["code"] == CODE_HOST_SLEEP:      # uyku an değildir; "uyku" alanında özetlenir
            continue
        item = {"kaynak": "tani", "katman": "tani", "metrik": d["code"],
                "seviye": "bilgi" if d["code"] == "main_reconnect" else "kirmizi",
                "start": d["start_ms"], "end": d["end_ms"], "en_kotu": _num(d["worst_value"]),
                "ayrinti": d["summary"]}
        try:
            evidence = json.loads(d["evidence"]) if d["evidence"] else None
        except ValueError:
            evidence = None
        if evidence and len(json.dumps(evidence, ensure_ascii=False)) <= EVIDENCE_MAX_CHARS:
            item["kanit"] = evidence
        found.append(item)

    order = {"kirmizi": 0}
    found.sort(key=lambda m: (order.get(m["seviye"], 1), -duration(m["start"], m["end"]),
                              m["start"]))
    moments = []
    for m in found:
        moment = {"kaynak": m["kaynak"], "katman": m["katman"], "metrik": m["metrik"],
                  "seviye": m["seviye"], "baslangic": _iso(m["start"]),
                  "sure_sn": duration(m["start"], m["end"]), "en_kotu": m["en_kotu"],
                  "_anchor": min(max(m["start"], hour_start), hour_end), "_start": m["start"],
                  "_end": m["end"], "_target_id": m.get("_target_id")}
        for optional in ("hedef", "ayrinti", "kanit"):
            if m.get(optional) is not None:
                moment[optional] = _cut(masker.scrub(m[optional])) if optional == "ayrinti" else m[optional]
        moments.append(moment)
    return moments


# --- yan sıçramalar ve genel durum ---------------------------------------------------------

SIDE_NOTE = ("Secondary connections carry little data, so their latency measurement can spike on "
             "its own. In 'ana_etkilenmedi' spikes the main game connection was healthy at the "
             "same time; in 'ana_olcum_yok' spikes the main connection was not measured (e.g. "
             "while the game was starting), so their effect is unknown.")


def _main_state(series: _Series, start_ms: int, duration_s: int,
                grace: Optional[_Series] = None) -> str:
    """Yan olayın ±5 sn penceresinde ana bağlantı: 'etkilenmedi' | 'etkilendi' | 'gecis' |
    'olcum_yok'. 'gecis': pencerede ana ölçüm yok ama ana soket geçiş süresindeydi
    (karakter/sunucu değişimi)."""
    lo = start_ms - SIDE_CHECK_MARGIN_MS
    hi = start_ms + duration_s * 1000 + SIDE_CHECK_MARGIN_MS + 1      # bitiş dahil

    def values(key, source=series):
        return source.values_between(key, lo, hi) if key in source.keys() else []

    latency = values(("main", "latency_ms"))
    if not latency:
        if grace is not None and values(("main", "gecis"), grace):
            return "gecis"
        return "olcum_yok"
    silence = values(("main", "silence_ms"))
    if (max(latency) < LAYER_THRESHOLDS[("main", "latency_ms")][0]
            and max(silence, default=0.0) < LAYER_THRESHOLDS[("main", "silence_ms")][1]):
        return "etkilenmedi"
    return "etkilendi"


def _split_side_moments(moments: list[dict], series: _Series,
                        grace: Optional[_Series] = None) -> tuple[list[dict], dict]:
    """Ana bağlantı etkilenmeden, ana bağlantı ölçülmezken ya da ana soket geçişi sırasında olan
    yan sıçramaları anlardan çıkarıp tek özette toplar.

    Kalan yan anlar (yalnız ana bağlantının da etkilendiği anlar) `ana_baglanti` alanı alır.
    İçsel `_start` anahtarı genel durum hesabı için kalır; `build_payload` içerikten önce atar."""
    kept: list[dict] = []
    dropped: list[dict] = []          # etkilenmedi + olcum_yok; metrik/hedef özeti bunlardan
    unaffected = 0
    unmeasured = 0
    during_switch = 0
    for moment in moments:
        start = moment["_start"]
        if moment["kaynak"] == "olay" and moment["katman"] == "yan":
            state = _main_state(series, start, moment["sure_sn"], grace)
            if state == "gecis":
                during_switch += 1
                continue
            if state == "etkilenmedi":
                unaffected += 1
                dropped.append(moment)
                continue
            if state == "olcum_yok":
                unmeasured += 1
                dropped.append(moment)
                continue
            moment["ana_baglanti"] = state
        kept.append(moment)
    metrics: dict[str, int] = {}
    for moment in dropped:
        metrics[moment["metrik"]] = metrics.get(moment["metrik"], 0) + 1
    latencies = [m["en_kotu"] for m in dropped
                 if m["metrik"] == "latency_ms" and m["en_kotu"] is not None]
    summary = {"ana_etkilenmedi": unaffected,
               "ana_olcum_yok": unmeasured,
               "gecis_sirasinda": during_switch,
               "hedef_sayisi": len({m["hedef"] for m in dropped if m.get("hedef")}),
               "metrikler": dict(sorted(metrics.items(), key=lambda kv: (-kv[1], kv[0]))),
               "en_kotu_gecikme_ms": max(latencies) if latencies else None,
               "aciklama": SIDE_NOTE}
    return kept, summary


INTERNET_SINGLE_NOTE = (
    "Only this target degraded while the other internet targets were normal; most likely a "
    "problem of that target or the path to it, not a general connection problem.")


OTHER_AFFECTED_SHARE = 0.2     # diğer hedefin penceredeki örneklerinin en az bu payı kötü olmalı


def _other_baseline(per_target: _Series, key, lo: int, hi: int) -> float:
    """Diğer hedefin [lo, hi) normali: gecikme/titremede ortanca, kayıpta 95. yüzdelik (kırmızı
    eşikle sınırlı: kötü bir günden sonra %100'e oturup susmasın); ölçüm yoksa 0."""
    if key not in per_target.keys():
        return 0.0
    history = sorted(per_target.values_between(key, lo, hi))
    if not history:
        return 0.0
    if key[1] == "loss_pct":
        return min(_p95(history), LAYER_THRESHOLDS[("internet", "loss_pct")][1])
    return statistics.median(history)


_OTHER_METRICS = ("latency_ms", "loss_pct")
_OTHER_METRICS_FOR_JITTER = ("latency_ms", "loss_pct", "jitter_ms")


def _other_internet_state(per_target: _Series, target_id, start_ms: int, duration_s: int,
                          metric_of_moment: str = "latency_ms") -> str:
    """İnternet anının ±5 sn penceresinde DİĞER internet hedefleri: 'normal' | 'etkilendi' |
    'olcum_yok'.

    Bir örnek, sarı eşiğe ulaşır VE hedefin kendi normalini en az sarı eşik kadar aşarsa kötü
    sayılır. Normal, pencereden önceki 24 saatten alınır (ölçüm yoksa 0): gecikmede ortanca,
    kayıpta 95. yüzdelik (kayıp çoğu zaman 0'dır; aralıklı kayıplı bir hedefin ortancası 0 kalır
    ve tek başarısız deneme ~40 sn %5 görünür), en çok kırmızı kayıp eşiği (yoksa kötü bir
    günün ardından normal %100 olur ve hedefin tamamen kopması 24 saat görünmez). Hedef, penceredeki örneklerinin en az
    OTHER_AFFECTED_SHARE payı (aşağı yuvarlanır, en az 1 örnek) kötüyse 'etkilendi' yapar; uzun bir pencerede tek
    bir gürültü örneği yetmez. Böylece saatlerce kötü seyreden bir hedef başka bir hedefin tekil
    sıçramasını "birlikte bozuldu" göstermez; normal 24 saatten alındığı için uzun süren ortak bir
    arıza da kendini normalleştiremez.

    Diğer hedeflerde gecikme ve kayba bakılır; titreme anında (`metric_of_moment` jitter_ms)
    titremeye de bakılır (normali ortanca), çünkü gecikme sarıya çıkmadan yalnız titremenin
    birlikte bozulduğu bir an ancak böyle görülür. Titreme son JITTER_WINDOW gecikme ölçümünden
    hesaplanır; bu yüzden tek bir gecikme sıçraması ~10 titreme örneğine yayılır ve %20 kuralını
    uzun pencerelerde tek sıçramaya indirirdi. Bunu önlemek için bir titreme örneği, ancak aynı
    hedefin o ana kadarki son JITTER_WINDOW gecikmesinde sıçrama (gecikme kuralına göre kötü
    örnek) yoksa sayılır: titreme yolu yalnız gecikme kuralının göremediği "gecikmesi sakin ama
    titremesi yüksek" durumu yakalar. Gecikme ve kayıp anlarında titremeye hiç bakılmaz."""
    end_ms = start_ms + duration_s * 1000
    lo = start_ms - SIDE_CHECK_MARGIN_MS
    hi = end_ms + SIDE_CHECK_MARGIN_MS + 1      # bitiş dahil
    checked = _OTHER_METRICS_FOR_JITTER if metric_of_moment == "jitter_ms" else _OTHER_METRICS
    limits = {m: LAYER_THRESHOLDS[("internet", m)][0] for m in checked}
    measured = False
    for key in per_target.keys():
        other, metric = key
        if other == target_id or metric not in limits:
            continue
        values = per_target.values_between(key, lo, hi)
        if not values:
            continue
        measured = True
        limit = limits[metric]
        if max(values) < limit:
            continue
        baseline = _other_baseline(per_target, key, start_ms - DAY_MS, lo)
        if metric == "jitter_ms":
            latency_key = (other, "latency_ms")
            latency_limit = LAYER_THRESHOLDS[("internet", "latency_ms")][0]
            latency_base = _other_baseline(per_target, latency_key, start_ms - DAY_MS, lo)
            times, _ = per_target.times_values_between(key, lo, hi)
            bad = sum(1 for t, v in zip(times, values)
                      if v >= limit and v - baseline >= limit and not any(
                          x >= latency_limit and x - latency_base >= latency_limit
                          for x in per_target.last_values_until(latency_key, t, JITTER_WINDOW)))
        else:
            bad = sum(1 for v in values if v >= limit and v - baseline >= limit)
        if bad >= max(1, math.floor(OTHER_AFFECTED_SHARE * len(values))):
            return "etkilendi"
    return "normal" if measured else "olcum_yok"


def _split_internet_moments(moments: list[dict], per_target: _Series) -> tuple[list[dict], dict]:
    """Yalnız tek internet hedefinde görülen (diğer hedefler aynı anda normalken) anları
    anlardan çıkarıp tek özette toplar; kalan internet anları `diger_hedefler` alanı alır."""
    kept: list[dict] = []
    dropped: list[dict] = []
    for moment in moments:
        if moment["katman"] == "internet" and moment["kaynak"] in ("uyari", "olay"):
            state = _other_internet_state(per_target, moment.get("_target_id"),
                                          moment["_start"], moment["sure_sn"], moment["metrik"])
            if state == "normal":
                dropped.append(moment)
                continue
            moment["diger_hedefler"] = state
        kept.append(moment)
    metrics: dict[str, int] = {}
    for moment in dropped:
        metrics[moment["metrik"]] = metrics.get(moment["metrik"], 0) + 1
    latencies = [m["en_kotu"] for m in dropped
                 if m["metrik"] == "latency_ms" and m["en_kotu"] is not None]
    summary = {"diger_hedefler_normal": len(dropped),
               "hedefler": sorted({m["hedef"] for m in dropped if m.get("hedef")}),
               "metrikler": dict(sorted(metrics.items(), key=lambda kv: (-kv[1], kv[0]))),
               "en_kotu_gecikme_ms": max(latencies) if latencies else None,
               "aciklama": INTERNET_SINGLE_NOTE}
    return kept, summary


_STATUS_RULE = (
    f"Red moments on the main connection, router, internet (except spikes on a single internet "
    f"target, see internet_tek_hedef), secondary spikes that affected the "
    f"main connection, and diagnoses are merged into one episode when at most "
    f"{STATUS_MERGE_GAP_MS // 1000} s apart; kotu (bad) if red episodes total {STATUS_DURATION_S} s "
    f"or more, or number {STATUS_RED_COUNT} or more; dikkat (warning) if these layers have at "
    f"least one red moment, merged yellow time totals {STATUS_DURATION_S} s or more, or the computer, "
    f"network card or route trace has a red moment while the main connection was degraded at the "
    f"same time; otherwise iyi (good).")


def _merged_episodes(moments: list[dict], hour_start_ms: int,
                     hour_end_ms: int) -> list[tuple[int, int]]:
    """Anların zaman aralıklarının birleşimi: [gerçek başlangıç, gerçek başlangıç + max(sure_sn, 1)
    sn], iki ucu da saate kırpılmış (saat dışında kalan ya da kırpılınca boşalan aralık sayılmaz);
    aralarında en çok STATUS_MERGE_GAP_MS boşluk olanlar (katman, hedef ve ölçüm fark etmeksizin)
    tek bölüm olur."""
    spans = []
    for m in moments:
        start, end = _moment_span(m)
        lo = max(start, hour_start_ms)
        hi = min(end, hour_end_ms)
        if hi > lo:
            spans.append((lo, hi))
    merged: list[list[int]] = []
    for start, end in sorted(spans):
        if merged and start - merged[-1][1] <= STATUS_MERGE_GAP_MS:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(a, b) for a, b in merged]


def _moment_span(moment: dict) -> tuple[int, int]:
    """Anın gerçek aralığı (ms): [başlangıç, başlangıç + max(sure_sn, 1) sn]."""
    start = moment["_start"]
    return start, start + max(moment["sure_sn"], 1) * 1000


def _overall_status(moments: list[dict], hour_start_ms: int, hour_end_ms: int) -> str:
    """Uygulamanın kuralıyla genel durum ('iyi' | 'dikkat' | 'kotu'). Anlar `_start` taşır."""
    important, minor_reds, main_issues = [], [], []
    for m in moments:
        layer = m["katman"]
        main_issue = layer == "main" or (layer == "yan" and m.get("ana_baglanti") == "etkilendi")
        if main_issue:
            main_issues.append(m)
        if main_issue or layer in ("router", "internet") or (
                layer == "tani" and m["metrik"] != "main_reconnect"):
            important.append(m)
        elif layer in ("host", "nic", "route") and m["seviye"] == "kirmizi":
            minor_reds.append(m)
    # Bilgisayar / ağ kartı / yol takibi kırmızısı ancak ±STATUS_MERGE_GAP_MS içinde ana bağlantı
    # sorunuyla (ana bağlantı anı ya da ana bağlantıyı etkileyen yan an) kesişirse dikkat sebebidir.
    issue_spans = [_moment_span(m) for m in main_issues]
    minor_red = any(lo - STATUS_MERGE_GAP_MS <= i_hi and i_lo <= hi + STATUS_MERGE_GAP_MS
                    for lo, hi in map(_moment_span, minor_reds) for i_lo, i_hi in issue_spans)
    red = _merged_episodes([m for m in important if m["seviye"] == "kirmizi"],
                           hour_start_ms, hour_end_ms)
    yellow = _merged_episodes([m for m in important if m["seviye"] == "sari"],
                              hour_start_ms, hour_end_ms)
    red_s = sum(b - a for a, b in red) / 1000
    if red_s >= STATUS_DURATION_S or len(red) >= STATUS_RED_COUNT:
        return "kotu"
    if red or sum(b - a for a, b in yellow) / 1000 >= STATUS_DURATION_S or minor_red:
        return "dikkat"
    return "iyi"


def _trace_summaries(db, hour_start: int, hour_end: int, masker: Masker) -> list[dict]:
    """Saatin (±TRACE_NEAR_MS) yol takipleri, her biri çözümlenmiş ve maskelenmiş."""
    traces = db.route_traces_between(hour_start - TRACE_NEAR_MS, hour_end + TRACE_NEAR_MS)
    history: dict[str, dict[int, list[float]]] = {}
    reached_count: dict[str, int] = {}
    for old in db.route_traces_between(hour_end - DAY_MS, hour_start - 1):
        if old["reached"]:
            reached_count[old["label"]] = reached_count.get(old["label"], 0) + 1
        for hop in old["hops"]:
            if hop["rtt_ms"] is not None:
                history.setdefault(old["label"], {}).setdefault(hop["hop"], []).append(hop["rtt_ms"])
    summaries = []
    for trace in traces:
        baseline = {hop: statistics.median(vals)
                    for hop, vals in history.get(trace["label"], {}).items()}
        hops = [SimpleNamespace(hop=h["hop"], addr=h["addr"], rtt_ms=h["rtt_ms"],
                                loss_pct=h["loss_pct"] or 0.0) for h in trace["hops"]]
        result = analyze_trace(hops, baseline, bool(trace["reached"]),
                               reached_count.get(trace["label"], 0))
        hop_labels = {h.hop: (masker.label(h.addr, "durak") if h.addr else None) for h in hops}
        first_bad = result["first_bad_hop"]
        bad_hops = [] if first_bad is None else [
            {"n": h.hop, "adres": hop_labels[h.hop], "rtt_ms": _num(h.rtt_ms),
             "kayip_yuzde": _num(h.loss_pct)}
            for h in hops if h.hop >= first_bad][:MAX_BAD_HOPS_SHOWN]
        summaries.append({
            "_ts": trace["ts_ms"],
            "hedef": trace["label"], "saat": _iso(trace["ts_ms"]), "tetik": trace["trigger"],
            "ulasti": bool(trace["reached"]), "durak_sayisi": len(hops), "ilk_kotu_durak": first_bad,
            "en_buyuk_artis_ms": _num(result["max_increase_ms"]),
            "kayip_yuzde": _num(result["loss_pct_from_hop"]), "kotu_duraklar": bad_hops})
    return summaries


def _nearest_trace(summaries: list[dict], anchor_ms: int) -> Optional[dict]:
    best = min(summaries, key=lambda s: abs(s["_ts"] - anchor_ms), default=None)
    if best is None or abs(best["_ts"] - anchor_ms) > TRACE_NEAR_MS:
        return None
    return {k: v for k, v in best.items() if k != "_ts"}


def _packet_summary(snapshots: list[dict], anchor_ms: int, masker: Masker):
    span = WINDOW_SPAN_S * 1000
    near = [s for s in snapshots
            if s["start_ms"] <= anchor_ms + span and s["end_ms"] >= anchor_ms - span
            and s["status"] in ("full", "partial")]
    if not near:
        return "yok"
    snap = min(near, key=lambda s: abs(s["start_ms"] - anchor_ms))
    return {"durum": "tam" if snap["status"] == "full" else "kismi",
            "istatistik": masker.scrub_obj(snap["stats"] or {})}


def _limits_table() -> dict:
    table: dict = {}
    for (layer, metric), (yellow, red) in LAYER_THRESHOLDS.items():
        table.setdefault(layer, {})[metric] = [yellow, red]
    table["paket"] = {"sessizlik_ms": list(PCAP_GAP_MS)}
    return table


def _previous_reports(db, hour_start: int, hour_end: int, masker: Masker) -> list[dict]:
    out = []
    for report in db.reports_between(hour_end - DAY_MS, hour_start - 1):
        response = report.get("response")
        if report.get("status") != "done" or not isinstance(response, dict):
            continue
        out.append({"saat": report.get("hour_local"), "genel_durum": response.get("genel_durum"),
                    "ozet": masker.scrub(response.get("ozet"))})
    return out[-PREVIOUS_REPORTS:]


def _system_username() -> list[str]:
    try:
        return [getpass.getuser()]
    except Exception:
        return []


def _mark_reconnect_end(moments: list[dict]) -> None:
    """Ana bağlantı sessizliği (`silence_ms`) bitişinden en çok 2 sn önce ile
    RECONNECT_AFTER_SILENCE_MS sonrası arasında bir `main_reconnect` yenilenmesi başladıysa ana
    `"sonu": "yeniden_baglanti"` yazar. Bilgi anları (yenilenmeler) dahil bütün anlarla, `_start`
    atılmadan önce çağrılır. Genel durum hesabını değiştirmez."""
    reconnects = [m["_start"] for m in moments
                  if m["kaynak"] == "tani" and m["metrik"] == "main_reconnect"]
    if not reconnects:
        return
    for moment in moments:
        if moment["katman"] != "main" or moment["metrik"] != "silence_ms":
            continue
        end = moment["_start"] + moment["sure_sn"] * 1000
        if any(end - RECONNECT_BEFORE_END_MS <= at <= end + RECONNECT_AFTER_SILENCE_MS
               for at in reconnects):
            moment["sonu"] = "yeniden_baglanti"


def build_payload(db, hour_start_ms: int, hour_end_ms: int, pcap_installed: bool = False) -> dict:
    """[hour_start_ms, hour_end_ms) saatinin maskelenmiş özetini kurar (henüz sığdırılmamış)."""
    targets = db.list_targets(include_disabled=True)
    by_id = {t["id"]: t for t in targets}
    labels = _role_labels(targets)

    hostnames = [t["host"] for t in targets] + [h for _label, h in ROUTE_TARGETS]
    hostnames += [t["name"] for t in targets if "." in t["name"] and " " not in t["name"]]
    masker = Masker(hostnames, _system_username())
    for t in targets:
        layer = _layer_of(t)
        if layer is not None and _parse_ip(t["host"]) is not None:
            masker.label(t["host"], _ROLE_OF_LAYER[layer])

    margin = WINDOW_SPAN_S * 1000
    from_ms = hour_start_ms - DAY_MS - margin   # 24 saatlik normal saatin başındaki an için de tam
    # Uykuya geçişteki ölçümler (ağ kartı kapanırken görülen kayıp) hiçbir seriye girmez.
    sleep_starts = _sleep_starts(db, from_ms, hour_end_ms + margin)
    series, game_minutes, warp_rows, per_target, grace, raw = _collect_series(
        (row for row in db.measurements_between(from_ms, hour_end_ms + margin)
         if not _before_sleep(row["ts_ms"], sleep_starts)),
        db.host_samples_between(from_ms, hour_end_ms + margin), by_id,
        db.game_flow_between(from_ms, hour_end_ms + margin))

    summary: dict = {}
    for layer, metric in series.keys():
        values = series.values_between((layer, metric), hour_start_ms, hour_end_ms)
        if values:
            summary.setdefault(layer, {})[metric] = _stats(layer, metric, values)
    day: dict = {}
    for layer, metric in series.keys():
        values = series.values_between((layer, metric), hour_end_ms - DAY_MS, hour_end_ms)
        if values:
            day.setdefault(layer, {})[metric] = _num(statistics.median(values))

    all_moments = _moments(db, hour_start_ms, hour_end_ms, targets, labels, masker)
    all_moments, sleep_edge = _drop_pre_sleep(all_moments, sleep_starts)
    _trim_spread_durations(all_moments, raw)
    # Bilgi anları (ana bağlantı yenilenmesi, ana soketin kapanması) sorun değildir; modele
    # tek tek sınıflandırılacak an olarak gitmez, yalnız yenilenme sayısı yazılır. Genel durum
    # hesabı bunları zaten saymadığı için hüküm değişmez. Önceki saatte başlayıp bu saate taşan
    # yenilenme önceki saatte sayılmıştır; iki saatte sayılmasın diye yalnız burada başlayanlar.
    reconnects = sum(1 for m in all_moments
                     if m["kaynak"] == "tani" and m["metrik"] == "main_reconnect"
                     and m["_start"] >= hour_start_ms)
    _mark_reconnect_end(all_moments)
    moments, side_summary = _split_side_moments(
        [m for m in all_moments if m["seviye"] != "bilgi"], series, grace)
    moments, internet_single = _split_internet_moments(moments, per_target)
    # MAX_MOMENTS kesiminden önceki tam liste üzerinden
    overall = _overall_status(moments, hour_start_ms, hour_end_ms)
    total_moments = len(moments)
    moments = moments[:MAX_MOMENTS]
    traces = _trace_summaries(db, hour_start_ms, hour_end_ms, masker)
    snapshots = db.pcap_snapshots_between(hour_start_ms - margin, hour_end_ms + margin)
    windowed, lines = [], []
    for index, moment in enumerate(moments, 1):
        anchor = moment.pop("_anchor")
        moment.pop("_start", None)
        moment.pop("_end", None)
        moment.pop("_target_id", None)
        moment["an_id"] = f"a{index}"
        if index <= MAX_WINDOWED_MOMENTS:
            moment["pencere"] = _window(series, anchor)
            moment["yol_takibi"] = _nearest_trace(traces, anchor)
            moment["paket"] = _packet_summary(snapshots, anchor, masker)
            windowed.append(moment)
        else:
            lines.append(_line(moment))

    # "none" satırı kaydın OLMADIĞINI söyler; yalnız gerçek (tam/kısmi) kayıt "kurulu" sayılır.
    game_minutes_in_hour = sum(1 for m in game_minutes if hour_start_ms <= m * 60_000 < hour_end_ms)
    sleep = _sleep_summary(db, hour_start_ms, hour_end_ms)
    if sleep_edge:
        sleep = {**sleep, "uykuya_gecis_anlari": sleep_edge, "gecis_aciklamasi": SLEEP_EDGE_NOTE}
    if game_minutes_in_hour == 0:
        # Oyun kapalıyken ana bağlantı ölçülmez; günün ana bağlantı ortancaları bu saatin
        # değeriymiş gibi anlatılmasın diye içerikte yer almaz.
        day = {layer: values for layer, values in day.items() if layer not in ("main", "akis")}
    recent_pcap = pcap_installed or any(
        s["status"] != "none" for s in db.pcap_snapshots_between(hour_end_ms - DAY_MS, hour_end_ms))
    payload = {
        "saat": _iso(hour_start_ms),
        "oyun_acik_dk": game_minutes_in_hour,
        "warp": _warp_summary(warp_rows, hour_start_ms, hour_end_ms),
        "uyku": sleep,
        "ozet": summary,
        "anlar": windowed,
        "tek_satir_anlar": lines,
        "toplam_an": total_moments,
        "ana_baglanti_degisimi": reconnects,
        "yan_sicramalar": side_summary,
        "internet_tek_hedef": internet_single,
        "genel_durum": overall,
        "genel_durum_kurali": _STATUS_RULE,
        "son_24_saat": {"katman_ortancalari": day,
                        "onceki_raporlar": _previous_reports(db, hour_start_ms, hour_end_ms, masker)},
        "sinirlar": _limits_table(),
        "paket_kaydi": "kurulu" if recent_pcap else "yok",
    }
    if game_minutes_in_hour == 0:
        payload["oyun_kapali"] = GAME_CLOSED_NOTE
    return masker.scrub_obj(payload)


_HOME_PATH_RE = re.compile(r"(?<!\w)/(?:home|root|Users)/")


def find_leaks(payload: dict, known_hosts: Iterable[str] = ()) -> list[str]:
    """Gönderilecek içerikte kalan sızıntılar: IPv4/IPv6 eşleşmeleri, bilinen ad/host dizgeleri
    (büyük/küçük harf duyarsız, sözcük sınırında: "oyun" adı "oyunlar" içinde eşleşmez ama
    "x gateway.discord.gg y" içindeki host eşleşir) ve `/home/` türü yollar. Boş liste = temiz."""
    text = json.dumps(payload, ensure_ascii=False)
    leaks = IPV4_RE.findall(text) + IPV6_RE.findall(text)
    for known in known_hosts:
        if known and re.search(rf"(?<!\w){re.escape(known)}(?!\w)", text, re.IGNORECASE):
            leaks.append(known)
    leaks += [m.group(0) for m in _HOME_PATH_RE.finditer(text)]
    return list(dict.fromkeys(leaks))


def _line(moment: dict) -> str:
    """Pencere ve ek ayrıntı olmadan tek satırlık özet."""
    target = f" {moment['hedef']}" if moment.get("hedef") else ""
    worst = "" if moment.get("en_kotu") is None else f" en_kotu={moment['en_kotu']}"
    main = f" ana={moment['ana_baglanti']}" if moment.get("ana_baglanti") else ""
    others = f" diger_hedef={moment['diger_hedefler']}" if moment.get("diger_hedefler") else ""
    end = f" sonu={moment['sonu']}" if moment.get("sonu") else ""     # her zaman satırın sonunda
    return (f"{moment['an_id']} {moment['kaynak']} {moment['katman']}{target} {moment['metrik']} "
            f"{moment['seviye']} {moment['baslangic'][11:19]} {moment['sure_sn']}sn{worst}{main}"
            f"{others}{end}")


# --- boyut -------------------------------------------------------------------------------

# Ölçüm (2026-11-21, gerçek DB'deki ai_attempts.tokens_in ile ai_reports.payload uzunluğu):
# Türkçe JSON içerikte OpenRouter ve Groq token başına ~1,95-2,2 karakter saydı. Tahmin
# karakter/2 alınır; az da olsa fazla tahmin eder, sınır aşılmaz.
CHARS_PER_TOKEN = 2
# Genel içerik sınırı (tahmini token). Önceki tahminle (karakter/3, sınır 6000) aynı
# ~18 000 karakterlik bütçe korunur; büyük bağlamlı servisler bu boyutu sorunsuz aldı.
DEFAULT_TOKEN_LIMIT = 9000


def estimate_tokens(payload) -> int:
    return len(json.dumps(payload, ensure_ascii=False)) // CHARS_PER_TOKEN


def is_quiet(payload: dict) -> bool:
    return (payload.get("oyun_acik_dk") == 0 and not payload.get("anlar")
            and not payload.get("tek_satir_anlar"))


def fit_payload(payload: dict, limit: int = DEFAULT_TOKEN_LIMIT) -> dict:
    """İçeriği `limit` tahmini token'a sığdırır; girdiyi değiştirmez."""
    p = copy.deepcopy(payload)

    def fits() -> bool:
        return estimate_tokens(p) <= limit

    if fits():
        return p
    if "anlar" not in p:                             # zaten kısa biçim (ör. saklanmış kısa içerik
        return _trim_short(p, limit)                 # daha küçük sınırlı servise gidiyor)
    while len(p["anlar"]) > 1 and not fits():       # fazla pencereli anlar tek satıra iner
        p["tek_satir_anlar"].insert(0, _line(p["anlar"].pop()))
    if not fits():
        for moment in p["anlar"]:
            moment["pencere"] = [s for s in moment.get("pencere", [])
                                 if -WINDOW_SPAN_S // 2 <= s["t"] < WINDOW_SPAN_S // 2]
    for keep in (3, 1, 0):                           # önceki raporlar azalır, sonra gün özeti gider
        if fits():
            return p
        p["son_24_saat"]["onceki_raporlar"] = p["son_24_saat"]["onceki_raporlar"][-keep:] if keep else []
    if not fits():
        p["son_24_saat"] = {}
    if fits():
        return p
    lines = [_line(m) for m in p["anlar"]] + p["tek_satir_anlar"]
    short = {"saat": p["saat"], "oyun_acik_dk": p["oyun_acik_dk"], "kisaltildi": True,
             "ozet": p["ozet"], "tek_satir_anlar": lines}
    for key in ("yan_sicramalar", "genel_durum", "genel_durum_kurali", "uyku", "oyun_kapali",
                "ana_baglanti_degisimi", "toplam_an"):
        # kurallı hüküm, yan özet, uyku, yenilenme sayısı ve toplam an sayısı kalır; toplam_an
        # olmazsa satırlar atıldıktan sonra zaman kuralı listeyi tam sanır
        if key in p:
            short[key] = p[key]
    single = p.get("internet_tek_hedef")
    if single and single.get("diger_hedefler_normal"):   # boşsa kısa biçimde yer kaplamaz
        short["internet_tek_hedef"] = single
    return _trim_short(short, limit)


def _trim_short(short: dict, limit: int) -> dict:
    """Kısa biçimi sınıra indirir: önce sondaki satırlar, gerekirse özet ölçümleri."""
    short["kisaltildi"] = True
    lines = short.setdefault("tek_satir_anlar", [])
    short.setdefault("ozet", {})
    while lines and estimate_tokens(short) > limit:
        lines.pop()
    if estimate_tokens(short) > limit:               # çok küçük sınırda özet de kırpılır:
        short["ozet"] = copy.deepcopy(short["ozet"])  # önce eşiksiz ölçümler, sonra sondakiler
        order = [(l, m) for l, ms in short["ozet"].items() for m in ms
                 if (l, m) not in LAYER_THRESHOLDS]
        order += [(l, m) for l, ms in short["ozet"].items() for m in ms
                  if (l, m) in LAYER_THRESHOLDS][::-1]
        for layer, metric in order:
            if estimate_tokens(short) <= limit:
                break
            short["ozet"][layer].pop(metric, None)
            if not short["ozet"][layer]:
                del short["ozet"][layer]
    sleep = short.get("uyku")
    if isinstance(sleep, dict) and estimate_tokens(short) > limit:
        # En son uyku sıkışır ama alan kalır: açıklama talimatta da var, sonra dönem listesi gider.
        short["uyku"] = {k: v for k, v in sleep.items() if k != "aciklama"}
        if estimate_tokens(short) > limit:
            short["uyku"] = {"sure_dk": sleep.get("sure_dk", 0), "donemler": []}
    side = short.get("yan_sicramalar")
    if isinstance(side, dict) and "aciklama" in side and estimate_tokens(short) > limit:
        # Yan sıçrama açıklaması talimatta da var; sayılar kalır, açıklama gider.
        short["yan_sicramalar"] = {k: v for k, v in side.items() if k != "aciklama"}
    if estimate_tokens(short) > limit:               # çok küçük sınırda en son ana bağlantı
        short.pop("ana_baglanti_degisimi", None)     # yenilenme sayısı gider
    return short
