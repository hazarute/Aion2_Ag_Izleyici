"""Ücretsiz yapay zekâ servislerine (OpenAI uyumlu) istemci ve sıralı servis zinciri.

API anahtarı yalnız ``ProviderConfig.api_key`` içinde yaşar; repr'e, günlüğe,
hata mesajına ve sonuç nesnelerine yazılmaz.
"""

import http.client
import json
import logging
import os
import re
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, NamedTuple

log = logging.getLogger("aion2_ag_izleyici")

USER_AGENT = "aion2-ag-izleyici/1.0"

# ai.json örneği için anahtarsız şablon (liste sırası = zincir sırası).
# Uç noktalar belgelerden doğrulandı; model adlarının ücretsiz katman uygunluğu
# ve bazı servislerde json_object desteği kısmen doğrulanamadı
# (README "Yapay zekâ servisi ayarı (anahtar dosyası)" bölümüne bakın).
DEFAULT_PROVIDERS = [
    {
        "name": "openrouter",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "openrouter/free",
        "api_key": "",
        "timeout_s": 60,
    },
    {
        "name": "groq",
        "base_url": "https://api.groq.com/openai/v1",
        "model": "openai/gpt-oss-120b",
        "api_key": "",
        "timeout_s": 60,
        # Groq ücretsiz katmanı dakikada 8000 token kabul ediyor; tam rapor (~9000 token)
        # reddediliyor (HTTP 413). Bu servise içerik bu tahmini sınıra kısaltılarak gider.
        "max_input_tokens": 5000,
    },
    {
        "name": "gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "gemini-3.8-flash",
        "api_key": "",
        "timeout_s": 60,
    },
]

# Free-tier models follow English instructions more reliably than Turkish ones, so the
# prompt and the report text are English. JSON keys and enum values are the app's
# contract with the validator below and stay as they are.
SYSTEM_PROMPT = (
    "Task: You receive a one-hour summary (JSON) of network measurements, with addresses "
    "masked. It was measured on the computer of a person playing the game Aion 2. Assess the "
    "most likely cause of connection problems, based on the evidence.\n"
    "What the summary means:\n"
    "- Layers: \"main\" is the game's main server connection; the lag and freezes the player "
    "feels happen here. \"yan\" are the game's secondary server connections; they carry little "
    "data. \"router\" is the home modem and the ping targets the user added. \"internet\" are "
    "reference targets on the internet (DNS servers, Discord). \"host\" is the player's computer "
    "(CPU and memory pressure, disk busy time, graphics card). \"nic\" are the network card's "
    "error counters. \"route\" is a trace of the intermediate hops on the internet towards two "
    "fixed reference sites (\"frankfurt\", \"turkiye\"), not towards the game servers; a route "
    "change alone is not evidence about the path to the game server. \"akis\" is "
    "the main connection's data flow. \"tani\" are the app's pattern diagnoses.\n"
    "- Units: \"_ms\" is milliseconds, \"_pct\" percent, \"_bps\" bits per second, \"_c\" "
    "degrees Celsius. \"silence_ms\" is the time since data last arrived on the main "
    "connection; a large value means the game froze. Milliseconds are not seconds: 44 ms is "
    "0.044 seconds, never write it as 44 s. The first seconds after a "
    "\"main_reconnect\" (character or server switch) are left out of the \"main\" layer's "
    "numbers. \"_psi\" metrics are the percentage of "
    "time tasks spent waiting; \"disk_busy_pct\" is the percentage of time the disk was busy.\n"
    "- Diagnoses: \"tcp_stall_udp_ok\" means TCP connections stalled while DNS and the router "
    "stayed normal. \"dns_sinkhole\" means DNS returned a wrong address. \"lan_down\" means the "
    "home network was unreachable.\n"
    "- \"ana_baglanti_degisimi\": how many times the main connection was renewed "
    "(\"main_reconnect\"); this also happens when the player switches characters or servers "
    "and is not a problem by itself. Renewals are not listed in \"anlar\".\n"
    "- \"uyku\": periods when the computer was asleep and nothing was measured; they are not "
    "a network fault, so never give them as a cause. Moments that ended when the computer "
    "went to sleep are left out and only counted in \"uykuya_gecis_anlari\".\n"
    "- \"oyun_kapali\" / \"oyun_acik_dk\" 0: the game was not running, so the main "
    "connection was not measured. Say that, and do not describe the main connection's state "
    "or give numbers for it.\n"
    "- WARP: the \"durum\" and \"degisimler\" fields of the \"warp\" object give the state of "
    "Cloudflare WARP (\"connected\", \"disconnected\", \"connecting\", \"unknown\"). While "
    "\"connected\", the computer's internet traffic goes through the WARP tunnel; then, if the "
    "router is normal but internet targets are degraded, the cause may be the WARP tunnel or "
    "the internet provider, and a \"tcp_stall_udp_ok\" diagnosis seen while WARP is connected "
    "strongly points to WARP. While \"disconnected\", traffic goes directly through the "
    "internet provider.\n"
    "- \"yan_sicramalar\": counts of short spikes on the secondary connections that are not "
    "listed in \"anlar\". \"ana_etkilenmedi\" counts spikes while the main connection was "
    "healthy at the same time; they are not evidence of a connection problem. "
    "\"ana_olcum_yok\" counts spikes while the main connection was not measured (e.g. while "
    "the game was starting); their effect is unknown. Secondary-connection moments inside "
    "\"anlar\" carry the \"ana_baglanti\" field (the \"ana=\" suffix in single-line moments) "
    "with \"etkilendi\": the main connection was also degraded at that moment. "
    "\"gecis_sirasinda\" counts secondary spikes "
    "during a main connection switch (character or server change); they are not evidence of "
    "a connection problem either.\n"
    "- \"sonu\": \"yeniden_baglanti\" (single-line \"sonu=yeniden_baglanti\") on a main "
    "\"silence_ms\" moment means the game lost its main connection and reconnected; the player "
    "most likely saw a freeze or a reconnect. This is a real problem; its cause is unknown "
    "unless another layer (router, internet, host) was degraded at the same time.\n"
    "- \"internet_tek_hedef\": a count of spikes seen on only one internet reference target "
    "while the other reference targets were normal at the same time; most likely a problem of "
    "that target or of the path to it, and not evidence of a general connection problem. In internet moments inside \"anlar\", the \"diger_hedefler\" field tells whether "
    "the other reference targets were also degraded (\"etkilendi\") or not measured "
    "(\"olcum_yok\"); in single-line moments it is the \"diger_hedef=\" suffix. Blame the "
    "internet provider only when several internet targets degraded "
    "together while the router stayed normal. An internet moment with \"diger_hedefler\" "
    "\"etkilendi\" is never isolated or single-target: several targets degraded together.\n"
    "- For \"jitter_ms\" and \"loss_pct\" moments on router and internet targets, "
    "\"sure_sn\" is how long the underlying latency jumps or failed probes lasted; the "
    "rolling jitter/loss value itself stays high for longer.\n"
    "- \"genel_durum\": if present in the input, the app computed this value with a fixed rule "
    "(the rule is in the \"genel_durum_kurali\" field). Put this value in the response's "
    "\"genel_durum\" field and make the summary consistent with it. If it is absent, assess "
    "the overall status yourself (\"iyi\" good, \"dikkat\" warning, \"kotu\" bad).\n"
    "Rules:\n"
    "1. Every number in the summary was computed by the app. Use the numbers as given; do not "
    "recompute, correct or round them. Use only numbers that appear in the summary; do not "
    "convert or invent values.\n"
    "2. Rely only on the given evidence. Base every statement on data in the summary.\n"
    "3. When unsure, use \"belirsiz\" (unknown) for the cause and \"dusuk\" (low) for the "
    "confidence.\n"
    "4. A yellow or short moment on the computer, network card or route trace (\"host\", "
    "\"nic\", \"route\") is not a cause of lag by itself; never claim it caused freezes unless "
    "the main connection was degraded at the same time. If there is no \"main\" moment and no "
    "secondary moment with \"ana_baglanti\" \"etkilendi\", no freeze was measured: never "
    "say that freezes happened or name a cause of freezes.\n"
    "5. Route traces go to reference sites, not to the game server; never use "
    "\"oyun_sunucusu_yolu\" for \"route\" moments.\n"
    "6. Write development notes only of these types: \"eksik_olcum\" (a missing measurement), "
    "\"yanlis_alarm\" (an alert that looks false), \"sinir_onerisi\" (a threshold change "
    "suggestion), \"diger\" (other).\n"
    "7. Write all text fields in English.\n"
    "8. Only the moments in \"anlar\" and \"tek_satir_anlar\" can be causes; values below the "
    "yellow threshold are normal and must not be named as a possible cause of freezes. Say "
    "that two moments happened together only if their times overlap.\n"
    "9. Your response is a single JSON object matching this schema; keys and enum values are "
    "exactly as written:\n"
    "{\n"
    "  \"genel_durum\": \"iyi\" | \"dikkat\" | \"kotu\",\n"
    "  \"ozet\": \"English summary, 1-600 characters\",\n"
    "  \"anlar\": [\n"
    "    {\n"
    "      \"an_id\": \"one of the moment ids in the input\",\n"
    "      \"sebep\": \"ev_agi\" | \"internet_saglayici\" | \"warp\" | "
    "\"oyun_sunucusu_yolu\" | \"bilgisayar\" | \"belirsiz\",\n"
    "      \"guven\": \"dusuk\" | \"orta\" | \"yuksek\",\n"
    "      \"kanit\": \"short English evidence sentence\"\n"
    "    }\n"
    "  ],\n"
    "  \"gelistirme_notlari\": [\n"
    "    {\"tur\": \"eksik_olcum\" | \"yanlis_alarm\" | \"sinir_onerisi\" | \"diger\", "
    "\"metin\": \"English note\"}\n"
    "  ]\n"
    "}\n"
    "Sebep values: ev_agi = home network, internet_saglayici = internet provider, warp = WARP "
    "tunnel, oyun_sunucusu_yolu = path to the game server, bilgisayar = the player's computer, "
    "belirsiz = unknown. Write an empty list ([]) when a list is empty. Use only moment ids "
    "given in the input."
)

GENEL_DURUM = ("iyi", "dikkat", "kotu")
SEBEP = ("ev_agi", "internet_saglayici", "warp", "oyun_sunucusu_yolu", "bilgisayar", "belirsiz")
GUVEN = ("dusuk", "orta", "yuksek")
NOT_TUR = ("eksik_olcum", "yanlis_alarm", "sinir_onerisi", "diger")
OZET_MAX = 600


@dataclass(frozen=True)
class ProviderConfig:
    name: str
    base_url: str
    model: str
    api_key: str = field(repr=False)
    timeout_s: float = 60.0
    max_input_tokens: int | None = None   # tahmini token; None = genel sınır


@dataclass(frozen=True)
class AttemptResult:
    outcome: str  # ok | quota | http_error | timeout | network | invalid | rejected
    duration_ms: int
    text: str | None
    tokens_in: int | None
    tokens_out: int | None
    rate_info: dict
    # Cevabın gerçekte hangi model tarafından yazıldığı (cevaptaki üst düzey "model"; ör.
    # "openrouter/free" arka planda başka bir modele yönlenir). Bildirilmediyse None.
    served_model: str | None = None


def _str(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def load_providers(path: Path) -> list[ProviderConfig]:
    """ai.json'dan servis zincirini okur; bozuk/anahtarsız girdiler atlanır."""
    path = Path(path)
    try:
        raw = path.read_text(encoding="utf-8")
        mode = path.stat().st_mode
    except FileNotFoundError:
        log.info("ai.json bulunamadı; yapay zekâ değerlendirmesi kapalı.")
        return []
    except UnicodeDecodeError:
        log.warning("ai.json geçerli değil (UTF-8 metin değil); değerlendirme kapalı.")
        return []
    except OSError as exc:
        log.warning("ai.json okunamadı (%s); yapay zekâ değerlendirmesi kapalı.", type(exc).__name__)
        return []
    if mode & 0o177:
        log.warning(
            "ai.json izinleri 600'den geniş; yalnız sahibi okuyabilsin (chmod 600 ai.json)."
        )
    try:
        data = json.loads(raw)
    except ValueError:
        log.warning("ai.json geçerli JSON değil; yapay zekâ değerlendirmesi kapalı.")
        return []
    entries = data.get("providers") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        log.warning("ai.json biçimi geçersiz ('providers' listesi yok); değerlendirme kapalı.")
        return []
    providers = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        name, base_url = _str(entry.get("name")), _str(entry.get("base_url"))
        model, api_key = _str(entry.get("model")), _str(entry.get("api_key"))
        if not (name and base_url and model and api_key):
            continue
        if not base_url.startswith("https://"):
            log.warning(
                "ai.json: '%s' servisinin adresi https:// ile başlamıyor; servis atlandı.",
                name,
            )
            continue
        timeout = entry.get("timeout_s", 60.0)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
            timeout = 60.0
        limit = entry.get("max_input_tokens")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            limit = None
        providers.append(ProviderConfig(name, base_url, model, api_key, float(timeout), limit))
    return providers


def _rate_info(headers) -> dict:
    try:
        items = headers.items()
    except AttributeError:
        return {}
    return {
        str(k).lower(): str(v) for k, v in items if "ratelimit" in str(k).lower()
    }


def _safe(text, cfg: ProviderConfig) -> str:
    return str(text).replace(cfg.api_key, "***")


def _elapsed_ms(start: float) -> int:
    return int((time.monotonic() - start) * 1000)


def _usage_int(usage, key):
    value = usage.get(key) if isinstance(usage, dict) else None
    return value if isinstance(value, int) and not isinstance(value, bool) else None


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Yönlendirmeyi izlemez: Python yönlendirmede Authorization başlığını yeniden gönderir,
    anahtar başka bir adrese sızabilir. 3xx cevabı HTTPError (http_error) olarak görünür."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirectHandler)


def _open_without_redirects(req, timeout=None):
    return _NO_REDIRECT_OPENER.open(req, timeout=timeout)


def call_provider(
    cfg: ProviderConfig,
    system_prompt: str,
    user_content: str,
    opener=_open_without_redirects,
) -> AttemptResult:
    body = json.dumps(
        {
            "model": cfg.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
        },
        ensure_ascii=False,
    ).encode("utf-8")
    start = time.monotonic()

    def fail(outcome, rate=None):
        return AttemptResult(outcome, _elapsed_ms(start), None, None, None, rate or {})

    try:
        req = urllib.request.Request(
            cfg.base_url.rstrip("/") + "/chat/completions",
            data=body,
            method="POST",
            headers={
                "Authorization": f"Bearer {cfg.api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
                # Python'un varsayılan istemci adı bazı servislerde engelleniyor.
                "User-Agent": USER_AGENT,
            },
        )
        with opener(req, timeout=cfg.timeout_s) as resp:
            raw = resp.read()
            rate = _rate_info(resp.headers)
    except urllib.error.HTTPError as exc:
        rate = _rate_info(exc.headers)
        exc.close()
        outcome = "quota" if exc.code == 429 else "http_error"
        log.warning("Yapay zekâ servisi %s: HTTP %s (%s).", cfg.name, exc.code, outcome)
        return fail(outcome, rate)
    except (socket.timeout, TimeoutError):
        log.warning("Yapay zekâ servisi %s: zaman aşımı.", cfg.name)
        return fail("timeout")
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (socket.timeout, TimeoutError)):
            log.warning("Yapay zekâ servisi %s: zaman aşımı.", cfg.name)
            return fail("timeout")
        log.warning(
            "Yapay zekâ servisi %s: bağlantı hatası (%s).", cfg.name, _safe(exc.reason, cfg)
        )
        return fail("network")
    except (OSError, http.client.HTTPException) as exc:
        log.warning(
            "Yapay zekâ servisi %s: bağlantı hatası (%s).", cfg.name, type(exc).__name__
        )
        return fail("network")
    except ValueError:
        # Geçersiz adres (ör. şemasız base_url) gibi istek kurulamayan durumlar.
        log.warning("Yapay zekâ servisi %s: istek kurulamadı (adres geçersiz).", cfg.name)
        return fail("http_error")

    try:
        data = json.loads(raw)
        text = data["choices"][0]["message"]["content"]
        if not isinstance(text, str) or not text.strip():
            raise ValueError("boş içerik")
    except (ValueError, KeyError, IndexError, TypeError):
        log.warning("Yapay zekâ servisi %s: cevap gövdesi okunamadı.", cfg.name)
        return fail("invalid", rate)
    usage = data.get("usage")
    served = data.get("model")
    served = served.strip() if isinstance(served, str) and served.strip() else None
    return AttemptResult(
        "ok",
        _elapsed_ms(start),
        text,
        _usage_int(usage, "prompt_tokens"),
        _usage_int(usage, "completion_tokens"),
        rate,
        served,
    )


def _enum(item: dict, key: str, allowed: tuple, where: str) -> str:
    value = item.get(key)
    if value not in allowed:
        raise ValueError(f"{where}: '{key}' geçersiz")
    return value


def _text(item: dict, key: str, where: str) -> str:
    value = item.get(key)
    if not isinstance(value, str):
        raise ValueError(f"{where}: '{key}' metin olmalı")
    return value


def parse_report_response(text: str, valid_ids: set[str] | None = None) -> dict:
    """Servis cevabını şemaya göre doğrular ve temizler; olmazsa ValueError."""
    if not isinstance(text, str):
        raise ValueError("cevap metin değil")
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("cevapta JSON nesnesi yok")
    try:
        data = json.loads(text[start : end + 1])
    except ValueError as exc:
        raise ValueError("JSON ayrıştırılamadı") from exc
    if not isinstance(data, dict):
        raise ValueError("JSON nesnesi bekleniyordu")

    genel = _enum(data, "genel_durum", GENEL_DURUM, "rapor")
    ozet = _text(data, "ozet", "rapor").strip()
    if not 1 <= len(ozet) <= OZET_MAX:
        raise ValueError("ozet 1-600 karakter olmalı")
    anlar_raw, notlar_raw = data.get("anlar"), data.get("gelistirme_notlari")
    if not isinstance(anlar_raw, list) or not isinstance(notlar_raw, list):
        raise ValueError("'anlar' ve 'gelistirme_notlari' liste olmalı")

    anlar = []
    for item in anlar_raw:
        if not isinstance(item, dict):
            raise ValueError("an girdisi nesne olmalı")
        an = {
            "an_id": _text(item, "an_id", "an"),
            "sebep": _enum(item, "sebep", SEBEP, "an"),
            "guven": _enum(item, "guven", GUVEN, "an"),
            "kanit": _text(item, "kanit", "an"),
        }
        if valid_ids is None or an["an_id"] in valid_ids:
            anlar.append(an)
    notlar = []
    for item in notlar_raw:
        if not isinstance(item, dict):
            raise ValueError("not girdisi nesne olmalı")
        notlar.append(
            {
                "tur": _enum(item, "tur", NOT_TUR, "not"),
                "metin": _text(item, "metin", "not"),
            }
        )
    return {"genel_durum": genel, "ozet": ozet, "anlar": anlar, "gelistirme_notlari": notlar}


# --- cevabın içerikle karşılaştırılması ---------------------------------------------------

_LEVELS = ("kirmizi", "sari", "bilgi")
_MINOR_LAYERS = ("host", "nic", "route")
_COMPUTER_LAYERS = ("host", "nic")
# "bilgisayar" sebebi bu katmanlarda ancak aynı anda bir bilgisayar/ağ kartı anı varsa kalır.
_TIMED_CAUSE_LAYERS = ("main", "yan", "router", "internet", "tani")
CAUSE_OVERLAP_MARGIN_S = 10
_CLOCK_TOKEN_RE = re.compile(r"^(\d{2}):(\d{2}):(\d{2})$")
_DURATION_TOKEN_RE = re.compile(r"^(\d+)sn$")


class MomentInfo(NamedTuple):
    """İçerikteki bir anın katmanı, seviyesi ve aralığı (Unix saniye; çözülemezse None)."""
    layer: str
    level: str
    start_s: float | None
    end_s: float | None


def _parse_iso(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _windowed_span(moment: dict) -> tuple[float | None, float | None]:
    start = _parse_iso(moment.get("baslangic"))
    duration = _number(moment.get("sure_sn"))
    if start is None or duration is None:
        return None, None
    return start.timestamp(), start.timestamp() + duration


def _line_span(parts: list[str], level_at: int | None, hour) -> tuple[float | None, float | None]:
    """Tek satırlık anın aralığı: seviye sözcüğünden sonraki ilk HH:MM:SS ve ilk <N>sn.
    Tarih ve saat dilimi içeriğin "saat"inden gelir; sonuç saat + 1 saatten sonraya düşerse
    an önceki güne aittir (gece yarısını kesen saat)."""
    if hour is None or level_at is None:
        return None, None
    rest = parts[level_at + 1:]
    clock = next((m for m in map(_CLOCK_TOKEN_RE.match, rest) if m), None)
    duration = next((m for m in map(_DURATION_TOKEN_RE.match, rest) if m), None)
    if clock is None or duration is None:
        return None, None
    h, mi, se = (int(g) for g in clock.groups())
    if h > 23 or mi > 59 or se > 59:
        return None, None
    start = hour.replace(hour=h, minute=mi, second=se, microsecond=0)
    if start > hour + timedelta(hours=1):
        start -= timedelta(days=1)
    return start.timestamp(), start.timestamp() + int(duration.group(1))


def _moment_info(payload) -> dict[str, MomentInfo]:
    """İçerikteki an kimliği -> MomentInfo: pencereli anların alanlarından (baslangic,
    sure_sn), tek satırlık anlarda satırdan ("a3 uyari internet internet_1 loss_pct kirmizi
    18:11:11 12sn ..."; hedef olmayabilir, seviye katmandan sonraki ilk seviye sözcüğüdür)."""
    info: dict[str, MomentInfo] = {}
    if not isinstance(payload, dict):
        return info
    for moment in payload.get("anlar") or []:
        if isinstance(moment, dict) and moment.get("an_id") and moment.get("katman"):
            info[str(moment["an_id"])] = MomentInfo(str(moment["katman"]),
                                                    str(moment.get("seviye") or ""),
                                                    *_windowed_span(moment))
    hour = _parse_iso(payload.get("saat"))
    for line in payload.get("tek_satir_anlar") or []:
        parts = line.split() if isinstance(line, str) else []
        if len(parts) >= 4:
            level_at = next((i for i in range(3, min(6, len(parts))) if parts[i] in _LEVELS), None)
            level = parts[level_at] if level_at is not None else ""
            info.setdefault(parts[0], MomentInfo(parts[2], level,
                                                 *_line_span(parts, level_at, hour)))
    return info


def _computer_moment_overlaps(target: MomentInfo, info: dict[str, MomentInfo],
                              complete: bool = True) -> bool | None:
    """Aralığı target'ınkiyle ±CAUSE_OVERLAP_MARGIN_S içinde kesişen host/nic anı var mı;
    target'ın ya da herhangi bir host/nic anının zamanı çözülemiyorsa ya da an listesi
    kesilmişse (complete=False: MAX_MOMENTS kesimi kısa host/nic anlarını önce düşürür)
    None (karar yok)."""
    if not complete or target.start_s is None or target.end_s is None:
        return None
    candidates = [m for m in info.values() if m.layer in _COMPUTER_LAYERS]
    if any(m.start_s is None or m.end_s is None for m in candidates):
        return None
    low = target.start_s - CAUSE_OVERLAP_MARGIN_S
    high = target.end_s + CAUSE_OVERLAP_MARGIN_S
    return any(m.start_s <= high and m.end_s >= low for m in candidates)


# Saatler (18:11 / 18:11:11), ISO tarih-saat parçaları ve an kimlikleri (a12) sayı sayılmaz;
# önce metinden silinirler. Ondalık ayırıcı nokta ya da virgül olabilir. Virgülden ya da
# noktadan sonra tam 3 rakam gelen 1-3 rakamlı sayı binlik ayırıcılıdır ("1,500" -> 1500);
# "2,8" ve "2.8" ondalıktır.
_ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}(?:[T ]\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?"
                     r"(?:Z|[+-]\d{2}:?\d{2})?")
_CLOCK_RE = re.compile(r"(?<![\d.,:])\d{1,2}:\d{2}(?::\d{2})?(?![\d:])")
_MOMENT_ID_RE = re.compile(r"(?<!\w)a\d+(?!\w)")
_NUMBER_RE = re.compile(
    r"(?P<pre>%\s*)?(?<![\w.,])"
    r"(?:(?P<thousands>\d{1,3}(?:,\d{3})+|\d{1,3}(?:\.\d{3})+)(?!\d)|(?P<plain>\d+(?:[.,]\d+)?))"
    r"(?:(?:\s*|-)(?P<unit>ms|seconds?|secs?|sn|s|percent|%|minutes?|mins?|dk)"
    r"(?![^\W\d_]))?", re.IGNORECASE)
_UNITS = {"ms": "ms", "second": "s", "seconds": "s", "sec": "s", "secs": "s", "sn": "s",
          "s": "s", "percent": "pct", "%": "pct", "minute": "dk", "minutes": "dk",
          "min": "dk", "mins": "dk", "dk": "dk"}


def _numbers_with_units(text) -> list[tuple[float, str | None]]:
    """Metindeki (sayı, birim) çiftleri; birim 's' | 'ms' | 'pct' | 'dk' ya da None."""
    if not isinstance(text, str):
        return []
    for pattern in (_ISO_RE, _CLOCK_RE, _MOMENT_ID_RE):
        text = pattern.sub(" ", text)
    found = []
    for m in _NUMBER_RE.finditer(text):
        if m.group("thousands"):
            value = float(re.sub(r"[.,]", "", m.group("thousands")))
        else:
            value = float(m.group("plain").replace(",", "."))
        unit = m.group("unit")
        found.append((value, _UNITS[unit.lower()] if unit else ("pct" if m.group("pre") else None)))
    return found


def numbers_in(text) -> list[float]:
    """Metindeki sayılar (saat, ISO tarih ve an kimlikleri hariç), sırasıyla."""
    return [value for value, _unit in _numbers_with_units(text)]


def _unit_of_name(name) -> str | None:
    """Anahtar ya da metrik adının birimi: _ms, _sn, _pct/_yuzde, _dk."""
    if not isinstance(name, str):
        return None
    for suffix, unit in (("_ms", "ms"), ("_sn", "s"), ("_pct", "pct"), ("_yuzde", "pct"),
                         ("_dk", "dk")):
        if name.endswith(suffix):
            return unit
    return None


_COUNT_KEYS = ("metrikler",)      # altındaki değerler ölçüm adına göre sayılmış adetlerdir
_UNITLESS_KEYS = ("ornek",)       # ölçüm istatistiği içinde örnek adedi
_LINE_WORST_RE = re.compile(r"(?<!\w)en_kotu=(\d+(?:\.\d+)?)")


def _payload_numbers(obj, out: list, unit: str | None = None) -> list:
    """İçerikteki (değer, birim) çiftleri, iç içe. Birim en yakın birimli anahtardan
    (latency_ms altındaki ortanca/en_kotu ms'dir), pencereli anda `en_kotu` metrik adından,
    tek satırlık anda `en_kotu=` değeri satırdaki metrik adından, metinlerde sayının
    ardındaki birimden ("120sn") gelir."""
    if isinstance(obj, dict):
        moment_unit = _unit_of_name(obj.get("metrik"))
        for key, value in obj.items():
            if key in _COUNT_KEYS:
                _payload_numbers(value, out, None)
                for count in (value.values() if isinstance(value, dict) else ()):
                    if isinstance(count, (int, float)) and not isinstance(count, bool):
                        out.append((float(count), None))
                continue
            if key == "en_kotu" and moment_unit:
                child = moment_unit
            elif key in _UNITLESS_KEYS:
                child = None
            else:
                child = _unit_of_name(key) or unit
            _payload_numbers(value, out, child)
    elif isinstance(obj, (list, tuple)):
        for value in obj:
            _payload_numbers(value, out, unit)
    elif isinstance(obj, bool):
        pass
    elif isinstance(obj, (int, float)):
        out.append((float(obj), unit))
    elif isinstance(obj, str):
        worst = _LINE_WORST_RE.search(obj)
        line_unit = next((u for u in map(_unit_of_name, obj.split()) if u), None)
        for value, text_unit in _numbers_with_units(obj):
            if worst and line_unit and value == float(worst.group(1)) and text_unit is None:
                text_unit = line_unit
            out.append((value, text_unit))
    return out


def _pools(pairs: list) -> dict:
    """Birime göre karşılaştırma havuzları; None birimsiz sayılar içindir (dönüşümsüz)."""
    tagged = {u: [v for v, unit in pairs if unit == u] for u in ("s", "ms", "pct", "dk")}
    seconds = tagged["s"] + [v / 1000 for v in tagged["ms"]]
    return {"s": seconds,
            "ms": tagged["ms"] + [v * 1000 for v in seconds],
            "pct": tagged["pct"],
            "dk": tagged["dk"] + [v / 60 for v in seconds],
            None: [v for v, _unit in pairs]}


def _measured_part(payload):
    """Sayı havuzuna giren içerik: önceki raporların özetleri modelin kendi yazısıdır, ölçüm
    değildir; havuza girerse eski bir uydurma sayı sonraki raporda doğrulanmış görünür."""
    if not isinstance(payload, dict) or not isinstance(payload.get("son_24_saat"), dict):
        return payload
    day = {k: v for k, v in payload["son_24_saat"].items() if k != "onceki_raporlar"}
    return {**payload, "son_24_saat": day}


def _verified(number: float, pool: list[float]) -> bool:
    """Havuzdaki bir değere |fark| <= max(0,5; değerin %5'i) yakınsa doğrulanmış sayılır."""
    return any(abs(number - value) <= max(0.5, abs(value) * 0.05) for value in pool)


def _plain_number(value: float):
    return int(value) if value.is_integer() else value


def _check_moment(moment: dict, info: dict[str, MomentInfo], complete: bool = True) -> dict:
    """Tek bir cevap anını içerikteki bilgisine göre düzeltir (moment kopyadır). Sebep
    "belirsiz"e çevrilirken güven orta/yuksek ise dusuk'a iner; not bunu da söyler.
    complete=False ise içerikteki an listesi kesilmiştir, zaman kuralı uygulanmaz."""
    found = info.get(moment.get("an_id"))
    if found is None:
        return moment
    notes: list[str] = []
    layer, cause = found.layer, moment.get("sebep")
    if layer in _MINOR_LAYERS and found.level == "sari" and moment.get("guven") in ("yuksek", "orta"):
        moment["guven"] = "dusuk"
        notes.append("sarı bilgisayar, ağ kartı ya da yol takibi anı tek başına takılma "
                     "nedeni değildir: güven düşük")
    unknown_note = None
    if layer == "route" and cause == "oyun_sunucusu_yolu":
        unknown_note = "yol takibi referans sitelere gider, oyun sunucusu yoluna bağlanamaz"
    elif layer == "route" and cause == "bilgisayar":
        unknown_note = "yol takibi bilgisayara bağlanamaz"
    elif layer in _COMPUTER_LAYERS and cause not in ("bilgisayar", "belirsiz"):
        unknown_note = "bilgisayar ve ağ kartı anları yalnız bilgisayara bağlanabilir"
    elif (layer in _TIMED_CAUSE_LAYERS and cause == "bilgisayar"
          and _computer_moment_overlaps(found, info, complete) is False):
        moment["sebep"] = "belirsiz"
        moment["guven"] = "dusuk"
        notes.append("aynı anda bilgisayar anı yok")
    if unknown_note is not None:
        moment["sebep"] = "belirsiz"
        if moment.get("guven") in ("yuksek", "orta"):
            moment["guven"] = "dusuk"
            unknown_note += ", güven düşürüldü"
        notes.append(unknown_note)
    if notes:
        moment["duzeltme"] = notes
    return moment


MISSING_MOMENT_TEXT = "The AI gave no cause for this moment."
MISSING_MOMENT_NOTE = "yapay zekâ bu ana sebep yazmadı"


def _moment_order(an_id) -> tuple:
    match = re.fullmatch(r"a(\d+)", an_id) if isinstance(an_id, str) else None
    return (0, int(match.group(1)), "") if match else (1, 0, str(an_id))


def fill_missing_moments(response: dict, payload) -> dict:
    """Cevabın sebep yazmadığı her an için "belirsiz / dusuk" sebepli, `duzeltme` notlu bir an
    ekler; anlar kimlik sırasına dizilir. Girdiyi değiştirmez. Kimlikler içeriktendir."""
    ids = set(_moment_info(payload))
    moments = [m for m in response.get("anlar") or [] if isinstance(m, dict)]
    answered = {m.get("an_id") for m in moments}
    missing = sorted(ids - answered, key=_moment_order)
    if not missing:
        return response
    moments = moments + [{"an_id": an_id, "sebep": "belirsiz", "guven": "dusuk",
                          "kanit": MISSING_MOMENT_TEXT, "duzeltme": [MISSING_MOMENT_NOTE]}
                         for an_id in missing]
    moments.sort(key=lambda m: _moment_order(m.get("an_id")))
    return {**response, "anlar": moments}


def _response_texts(response: dict) -> list:
    texts = [response.get("ozet")]
    texts += [m.get("kanit") for m in response.get("anlar") or [] if isinstance(m, dict)]
    texts += [n.get("metin") for n in response.get("gelistirme_notlari") or []
              if isinstance(n, dict)]
    return texts


def unverified_numbers(response: dict, payload) -> list:
    """Özet, kanıt ve not metinlerinde içerikte karşılığı bulunmayan sayılar (sırasıyla, tekil).
    Ardında birim olan sayı yalnız o birimin havuzuyla karşılaştırılır."""
    pools = _pools(_payload_numbers(_measured_part(payload), []))
    unverified: list = []
    for text in _response_texts(response):
        for number, unit in _numbers_with_units(text):
            value = _plain_number(number)
            if value not in unverified and not _verified(number, pools[unit]):
                unverified.append(value)
    return unverified


# İçerikle çelişki denetimleri (gerçek 95 raporda denendi, 2026-12-02: doğru raporların hiçbirini
# reddetmedi). Cümle . ; ! ? ile bölünür; olumsuzluk kuralı için bkz. _negated.
_SENTENCE_RE = re.compile(r"(?<=[.;!?])\s+")
# "main" sıfat olarak ("the main finding") değil, ana bağlantı anlamında geçmeli.
_MAIN_RE = re.compile(
    r"\bmain(?:[- ](?:aion ?2 |game |server )?)(?:connection|link|server|game)\b|"
    r"game (?:server )?connection|game link", re.I)
_MAIN_UNMEASURED_RE = re.compile(
    r"not (?:been )?(?:measured|running|open|active|captured|available)|"
    r"n't (?:been )?(?:measured|running|open|active|captured|available)|\bno main\b|"
    r"was closed|unmeasured|unavailable|\bidle\b|game (?:was )?off|\b0 min|"
    r"without (?:a |the )?(?:game|main)|no game", re.I)
# "tcp_stall_udp_ok" tanı adı ve "install" donma sayılmaz.
_FREEZE_RE = re.compile(r"\bfreez\w*|\bstall(?:s|ed|ing)?\b", re.I)
_NEGATION_RE = re.compile(
    r"\b(?:no|not|without|never|none|nor|cannot|unknown|unlikely|zero|if|whether)\b|n't|-free",
    re.I)
# Karşılaştırma ("the computer, not the network", "whether or not WARP was on") iddiayı
# olumsuzlamaz; olumsuzluk aranmadan önce silinir.
_COMPARISON_RE = re.compile(
    r"\b(?:rather than|whether or not|not (?:the |a |an )?(?:\w+[- ])?(?:network|internet|"
    r"connection|router|provider|isp|warp|wi-?fi|general|home|server|path|layer)\w*)", re.I)
# Sonek olumsuzluğu iddianın kendi yan cümlesinde aranır.
_SUFFIX_END_RE = re.compile(r"[,;(\u2014]|\b(?:while|because|whereas|when)\b", re.I)
# Karşıtlık sözcüğü olumsuzluğun etkisini keser: "no loss, but disk spikes caused freezes".
_CONTRAST_RE = re.compile(r"\b(?:but|however|yet|although|though|whereas)\b", re.I)
_ISOLATED_RE = re.compile(
    r"other (?:internet |reference )?targets? (?:\w+ ){0,2}normal|isolated|single[- ]target|"
    r"only one (?:internet )?target|target-specific", re.I)


def _negated(sentence: str, at: int) -> bool:
    """Cümlede `at` konumundaki iddia olumsuz mu: olumsuzluk sözcüğü, önündeki son karşıtlık
    sözcüğünden sonra ya da arkasında, kendi yan cümlesi içinde (ilk karşıtlık sözcüğü, virgül,
    noktalı virgül ya da while/because/when'e kadar) geçiyorsa. Karşılaştırma kalıpları
    ("not the network") sayılmaz."""
    text = _COMPARISON_RE.sub(lambda m: " " * len(m.group(0)), sentence)   # konumlar korunur
    before = _CONTRAST_RE.split(text[:at])[-1]
    after = _SUFFIX_END_RE.split(_CONTRAST_RE.split(text[at:])[0])[0]
    return bool(_NEGATION_RE.search(before) or _NEGATION_RE.search(after))


def _sentences(text) -> list[str]:
    return [s for s in _SENTENCE_RE.split(text) if s.strip()] if isinstance(text, str) else []


def _main_issue_in(payload: dict) -> bool:
    """İçerikte ana bağlantı sorunu (ana bağlantı anı ya da onu etkileyen yan an) var mı."""
    for moment in payload.get("anlar") or []:
        if isinstance(moment, dict) and (moment.get("katman") == "main"
                                         or moment.get("ana_baglanti") == "etkilendi"):
            return True
    for line in payload.get("tek_satir_anlar") or []:
        parts = line.split() if isinstance(line, str) else []
        if len(parts) > 2 and (parts[2] == "main" or "ana=etkilendi" in parts):
            return True
    return False


def _affected_internet_ids(payload: dict) -> set[str]:
    ids = {str(m["an_id"]) for m in payload.get("anlar") or []
           if isinstance(m, dict) and m.get("an_id") and m.get("diger_hedefler") == "etkilendi"}
    ids |= {line.split()[0] for line in payload.get("tek_satir_anlar") or []
            if isinstance(line, str) and "diger_hedef=etkilendi" in line.split()}
    return ids


def content_problems(response: dict, payload) -> list[str]:
    """Cevabın içerikle çeliştiği yerler (Türkçe kısa açıklamalar); boş liste = temiz.

    - İçerikte karşılığı olmayan sayı (bkz. unverified_numbers).
    - Oyun kapalıyken (oyun_acik_dk 0) ana bağlantının durumunu anlatan cümle.
    - Ana bağlantı sorunu yokken olumsuzlanmamış donma iddiası.
    - Diğer hedeflerin de bozulduğu internet anına "tek hedef / yalıtılmış" diyen kanıt."""
    if not isinstance(payload, dict):
        return []
    problems: list[str] = []
    # Eşik önerisi tanımı gereği içerikte olmayan yeni bir sayı önerir; sayı denetimine girmez.
    without_proposals = {**response, "gelistirme_notlari": [
        n for n in response.get("gelistirme_notlari") or []
        if not (isinstance(n, dict) and n.get("tur") == "sinir_onerisi")]}
    numbers = unverified_numbers(without_proposals, payload)
    if numbers:
        problems.append("içerikte olmayan sayılar: " + ", ".join(str(n) for n in numbers))
    texts = _response_texts(response)
    if payload.get("oyun_acik_dk") == 0 and any(
            _MAIN_RE.search(s) and not _MAIN_UNMEASURED_RE.search(s)
            for t in texts for s in _sentences(t)):
        problems.append("oyun kapalıyken ana bağlantı anlatılıyor")
    if not _main_issue_in(payload):
        for sentence in (s for t in texts for s in _sentences(t)):
            if any(not _negated(sentence, m.start()) for m in _FREEZE_RE.finditer(sentence)):
                problems.append("ana bağlantı sorunu yokken donma iddiası")
                break
    affected = _affected_internet_ids(payload)
    for moment in response.get("anlar") or []:
        if (isinstance(moment, dict) and moment.get("an_id") in affected
                and any(not _negated(sentence, m.start())
                        for sentence in _sentences(moment.get("kanit"))
                        for m in _ISOLATED_RE.finditer(sentence))):
            problems.append(f"{moment['an_id']}: diğer hedefler de bozulmuşken tek hedef deniyor")
    return problems


def apply_payload_checks(response: dict, payload) -> dict:
    """Doğrulanmış cevabı içerikle karşılaştırıp düzeltir; girdiyi değiştirmez.

    - Bilgisayar, ağ kartı ya da yol takibi katmanındaki sarı anın güveni yuksek/orta ise
      dusuk'a iner (tek başına takılma nedeni değildir).
    - Yol takibi anında "oyun_sunucusu_yolu" sebebi belirsiz olur (yol takibi referans
      sitelere gider).
    - Sebep katmana ve zamana uymalı (bkz. _check_moment); sebebi belirsize çevrilen anın
      güveni de dusuk olur. İçerikteki "toplam_an" listelenen anlardan fazlaysa liste
      kesilmiştir, zaman kuralı uygulanmaz. Düzeltilen ana "duzeltme" alanı (Türkçe kısa
      açıklamalar) eklenir. İçerikte bilgisi bulunmayan ana dokunulmaz.
    - Özet, kanıt ve not metinlerinde içerikte karşılığı bulunmayan sayılar
      "dogrulanmayan_sayilar" alanına yazılır (yoksa alan eklenmez); cevap yine kabul edilir.
      Ardında birim olan sayı (s/sn, ms, %, dk) yalnız o birimin havuzuyla karşılaştırılır
      (saniye havuzunda ms değerlerinin ÷1000'i de vardır); birimsiz sayı bütün değerlerle,
      dönüşümsüz karşılaştırılır. Model ms değerini "s" diye yazarsa böylece yakalanır."""
    info = _moment_info(payload)
    total = payload.get("toplam_an", 0) if isinstance(payload, dict) else 0
    if isinstance(total, bool) or not isinstance(total, int):
        total = 0
    complete = total <= len(info)
    moments = [_check_moment(dict(moment), info, complete)
               for moment in response.get("anlar") or []]
    unverified = unverified_numbers(response, payload)
    checked = {**response, "anlar": moments}
    if unverified:
        checked["dogrulanmayan_sayilar"] = unverified
    else:
        checked.pop("dogrulanmayan_sayilar", None)
    return checked


def run_chain(
    providers: list[ProviderConfig],
    system_prompt: str,
    user_content: str,
    valid_ids: set[str],
    on_attempt: Callable[[ProviderConfig, AttemptResult], None],
    caller=call_provider,
    prepare: Callable[[ProviderConfig], tuple[str, set[str]] | None] | None = None,
    check: Callable[[dict], list[str]] | None = None,
) -> tuple[ProviderConfig, dict] | None:
    """Servisleri sırayla dener; ilk geçerli cevabı döndürür, hiçbiri olmazsa None.

    `prepare` verilirse her servis için (içerik, geçerli an kimlikleri) ondan alınır;
    böylece girdi sınırı küçük servise kısaltılmış içerik gider. None dönerse ya da
    hata atarsa o servis denenmeden sıradakine geçilir.

    `check` verilirse şemaya uyan cevap ona da sorulur; içerikle çelişki listesi dönerse deneme
    "rejected" kaydedilir ve sıradaki servis denenir. Hiçbir servis temiz cevap vermezse ilk
    reddedilen cevap, çelişkileri `icerik_sorunlari` alanında, döner."""
    fallback: tuple[ProviderConfig, dict] | None = None
    for cfg in providers:
        if prepare:
            try:
                prepared = prepare(cfg)
            except Exception:
                log.warning("Yapay zekâ servisi %s için içerik hazırlanamadı; atlandı.",
                            cfg.name, exc_info=True)
                prepared = None
            if prepared is None:
                continue
            content, ids = prepared
        else:
            content, ids = user_content, valid_ids
        result = caller(cfg, system_prompt, content)
        if result.outcome == "ok":
            try:
                report = parse_report_response(result.text, ids)
            except ValueError as exc:
                log.warning("Yapay zekâ servisi %s: cevap şemaya uymuyor (%s).", cfg.name, exc)
                result = replace(result, outcome="invalid")
                on_attempt(cfg, result)
                continue
            problems = _safe_check(check, report, cfg)
            if problems:
                log.warning("Yapay zekâ servisi %s: cevap içerikle çelişiyor (%s).", cfg.name,
                            "; ".join(problems))
                on_attempt(cfg, replace(result, outcome="rejected"))
                if fallback is None:
                    fallback = (cfg, {**report, "icerik_sorunlari": problems})
                continue
            on_attempt(cfg, result)
            return cfg, report
        on_attempt(cfg, result)
    return fallback


def _safe_check(check, report: dict, cfg: ProviderConfig) -> list[str]:
    if check is None:
        return []
    try:
        return list(check(report))
    except Exception:
        log.warning("Yapay zekâ servisi %s cevabı denetlenemedi; kabul edildi.", cfg.name,
                    exc_info=True)
        return []
