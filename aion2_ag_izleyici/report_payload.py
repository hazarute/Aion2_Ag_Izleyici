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
from typing import Optional

from .host_readers import HOST_INTERVAL_S
from .route_trace import ROUTE_TARGETS, analyze_trace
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

# --- adres kalıpları ---------------------------------------------------------------------

_H = r"[0-9a-f]{1,4}"
_IPV6_FORMS = (
    rf"(?:{_H}:){{7}}{_H}",
    rf"(?:{_H}:){{1,7}}:",
    rf"(?:{_H}:){{1,6}}:{_H}",
    rf"(?:{_H}:){{1,5}}(?::{_H}){{1,2}}",
    rf"(?:{_H}:){{1,4}}(?::{_H}){{1,3}}",
    rf"(?:{_H}:){{1,3}}(?::{_H}){{1,4}}",
    rf"(?:{_H}:){{1,2}}(?::{_H}){{1,5}}",
    rf"{_H}:(?::{_H}){{1,6}}",
    rf":(?::{_H}){{1,7}}",
)
# Saat dizgeleri ("14:00:00") eşleşmez: sıkıştırılmış biçim "::" ister, tam biçim 8 öbek ister.
IPV4_RE = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?!\d)")
IPV6_RE = re.compile(
    rf"(?<![0-9a-z:.])(?:{'|'.join(_IPV6_FORMS)})(?:%[0-9a-z._-]+)?(?![0-9a-z:])", re.IGNORECASE)

_IPV4_WITH_PORT_RE = re.compile(IPV4_RE.pattern + r"(?::\d{1,5}(?!\d))?")
_PATH_RE = re.compile(r"(?<!\w)(?:/(?:home|root|Users)(?:/[^\s\"'<>,;()\[\]{}]*)?|~/[^\s\"'<>,;()\[\]{}]*)")
_DOMAIN_RE = re.compile(
    r"\b(?:[a-z0-9-]+\.)+(?:com|net|org|io|gg|tr|de|co|gov|edu|app|dev|tv|me|us|uk|eu|ru|info)\b",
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
        return ipaddress.ip_address(text.split("%", 1)[0])
    except ValueError:
        return None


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

    def values_between(self, key, lo: int, hi: int) -> list[float]:
        """[lo, hi) aralığındaki değerler."""
        times, values = self._sorted[key]
        return values[bisect.bisect_left(times, lo):bisect.bisect_left(times, hi)]


def _stats(layer: str, metric: str, values: list[float]) -> dict:
    ordered = sorted(values)
    tiers = [layer_tier(layer, metric, v) for v in values]
    count = len(values)
    return {"ortanca": _num(statistics.median(ordered)), "p95": _num(_p95(ordered)),
            "en_kotu": _num(ordered[-1]),
            "sari_yuzde": _num(100 * tiers.count("yellow") / count),
            "kirmizi_yuzde": _num(100 * tiers.count("red") / count), "ornek": count}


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

def _collect_series(measurements, host_rows, targets_by_id) -> tuple:
    series = _Series()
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
            series.add("main", "silence_ms", ts, row["lastrcv_ms"])
        elif layer not in ("router", "internet") or target["source"] != "default":
            continue
        if row["idle"]:
            continue
        series.add(layer, "latency_ms", ts, row["rtt_ms"])
        series.add(layer, "jitter_ms", ts, row["jitter_ms"])
        series.add(layer, "loss_pct", ts, row["loss_pct"])
    previous_ts = None
    for row in host_rows:
        ts = row["ts_ms"]
        if row["game_state"] is not None:
            game_minutes.add(ts // 60_000)
        for metric in ("cpu_psi", "mem_psi", "io_psi", "gpu_temp_c"):
            series.add("host", metric, ts, row[metric])
        errors = sum(row[k] or 0 for k in ("rx_err", "rx_drop", "tx_err", "tx_drop"))
        elapsed_ms = ts - previous_ts if previous_ts is not None else HOST_INTERVAL_S * 1000
        if elapsed_ms > 0:
            series.add("nic", "errors_per_min", ts, errors * 60_000 / elapsed_ms)
        previous_ts = ts
    series.finish()
    return series, game_minutes, warp_rows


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
    text = " ".join(str(text).split())
    return text if len(text) <= DETAIL_MAX_CHARS else text[:DETAIL_MAX_CHARS - 1] + "…"


_EVENT_LEVELS = {"red": "kirmizi", "yellow": "sari", "info": "bilgi"}


def _moments(db, hour_start: int, hour_end: int, targets: list[dict],
             labels: dict[int, str]) -> list[dict]:
    by_id = {t["id"]: t for t in targets}
    by_name = {t["name"]: t["id"] for t in targets}
    found = []

    def target_label(layer: str, key, target_id):
        if target_id is None and layer in ("router", "internet", "main"):
            target_id = by_name.get(key)
        return labels.get(target_id)

    def duration(start, end):
        return max(0, int(((hour_end if end is None else min(end, hour_end)) - start) / 1000))

    for a in db.alerts_between(hour_start, hour_end):
        item = {"kaynak": "uyari", "katman": a["layer"], "metrik": a["metric"],
                "seviye": _EVENT_LEVELS.get(a["level"], a["level"]), "start": a["start_ms"],
                "end": a["end_ms"], "en_kotu": _num(a["worst_value"])}
        item["hedef"] = ("ana" if a["layer"] == "main" else
                         "ag_karti" if a["layer"] == "nic" else
                         target_label(a["layer"], a["key"], a["target_id"]) or a["key"])
        if a["detail"] and a["layer"] == "route":
            item["ayrinti"] = a["detail"]
        found.append(item)
    for e in db.events_between(hour_start, hour_end):
        target = by_id.get(e["target_id"])
        layer = _layer_of(target) if target is not None else None
        item = {"kaynak": "olay", "katman": layer or "bilinmeyen", "metrik": e["metric"],
                "seviye": _EVENT_LEVELS.get(e["level"], e["level"]), "start": e["start_ms"],
                "end": e["end_ms"], "en_kotu": _num(e["worst_value"])}
        if layer is not None:
            item["hedef"] = labels.get(e["target_id"])
        if e["detail"]:
            item["ayrinti"] = e["detail"]
        found.append(item)
    for d in db.diagnostics_between(hour_start, hour_end):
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
                  "_anchor": min(max(m["start"], hour_start), hour_end)}
        for optional in ("hedef", "ayrinti", "kanit"):
            if m.get(optional) is not None:
                moment[optional] = _cut(m[optional]) if optional == "ayrinti" else m[optional]
        moments.append(moment)
    return moments


def _trace_summaries(db, hour_start: int, hour_end: int, masker: Masker) -> list[dict]:
    """Saatin (±TRACE_NEAR_MS) yol takipleri, her biri çözümlenmiş ve maskelenmiş."""
    traces = db.route_traces_between(hour_start - TRACE_NEAR_MS, hour_end + TRACE_NEAR_MS)
    history: dict[str, dict[int, list[float]]] = {}
    for old in db.route_traces_between(hour_end - DAY_MS, hour_start - 1):
        for hop in old["hops"]:
            if hop["rtt_ms"] is not None:
                history.setdefault(old["label"], {}).setdefault(hop["hop"], []).append(hop["rtt_ms"])
    summaries = []
    for trace in traces:
        baseline = {hop: statistics.median(vals)
                    for hop, vals in history.get(trace["label"], {}).items()}
        hops = [SimpleNamespace(hop=h["hop"], addr=h["addr"], rtt_ms=h["rtt_ms"],
                                loss_pct=h["loss_pct"] or 0.0) for h in trace["hops"]]
        result = analyze_trace(hops, baseline)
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
    from_ms = min(hour_start_ms - margin, hour_end_ms - DAY_MS)
    series, game_minutes, warp_rows = _collect_series(
        db.measurements_between(from_ms, hour_end_ms + margin),
        db.host_samples_between(from_ms, hour_end_ms + margin), by_id)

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

    moments = _moments(db, hour_start_ms, hour_end_ms, targets, labels)
    total_moments = len(moments)
    moments = moments[:MAX_MOMENTS]
    traces = _trace_summaries(db, hour_start_ms, hour_end_ms, masker)
    snapshots = db.pcap_snapshots_between(hour_start_ms - margin, hour_end_ms + margin)
    windowed, lines = [], []
    for index, moment in enumerate(moments, 1):
        anchor = moment.pop("_anchor")
        moment["an_id"] = f"a{index}"
        if index <= MAX_WINDOWED_MOMENTS:
            moment["pencere"] = _window(series, anchor)
            moment["yol_takibi"] = _nearest_trace(traces, anchor)
            moment["paket"] = _packet_summary(snapshots, anchor, masker)
            windowed.append(moment)
        else:
            lines.append(_line(moment))

    recent_pcap = pcap_installed or bool(
        db.pcap_snapshots_between(hour_end_ms - DAY_MS, hour_end_ms))
    payload = {
        "saat": _iso(hour_start_ms),
        "oyun_acik_dk": sum(1 for m in game_minutes
                            if hour_start_ms <= m * 60_000 < hour_end_ms),
        "warp": _warp_summary(warp_rows, hour_start_ms, hour_end_ms),
        "ozet": summary,
        "anlar": windowed,
        "tek_satir_anlar": lines,
        "toplam_an": total_moments,
        "son_24_saat": {"katman_ortancalari": day,
                        "onceki_raporlar": _previous_reports(db, hour_start_ms, hour_end_ms, masker)},
        "sinirlar": _limits_table(),
        "paket_kaydi": "kurulu" if recent_pcap else "yok",
    }
    return masker.scrub_obj(payload)


def _line(moment: dict) -> str:
    """Pencere ve ek ayrıntı olmadan tek satırlık özet."""
    target = f" {moment['hedef']}" if moment.get("hedef") else ""
    worst = "" if moment.get("en_kotu") is None else f" en_kotu={moment['en_kotu']}"
    return (f"{moment['an_id']} {moment['kaynak']} {moment['katman']}{target} {moment['metrik']} "
            f"{moment['seviye']} {moment['baslangic'][11:19]} {moment['sure_sn']}sn{worst}")


# --- boyut -------------------------------------------------------------------------------

def estimate_tokens(payload) -> int:
    return len(json.dumps(payload, ensure_ascii=False)) // 3


def is_quiet(payload: dict) -> bool:
    return (payload.get("oyun_acik_dk") == 0 and not payload.get("anlar")
            and not payload.get("tek_satir_anlar"))


def fit_payload(payload: dict, limit: int = 6000) -> dict:
    """İçeriği `limit` tahmini token'a sığdırır; girdiyi değiştirmez."""
    p = copy.deepcopy(payload)

    def fits() -> bool:
        return estimate_tokens(p) <= limit

    if fits():
        return p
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
    while lines and estimate_tokens(short) > limit:
        lines.pop()
    return short
