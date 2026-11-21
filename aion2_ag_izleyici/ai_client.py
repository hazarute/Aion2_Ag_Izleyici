"""Ücretsiz yapay zekâ servislerine (OpenAI uyumlu) istemci ve sıralı servis zinciri.

API anahtarı yalnız ``ProviderConfig.api_key`` içinde yaşar; repr'e, günlüğe,
hata mesajına ve sonuç nesnelerine yazılmaz.
"""

import http.client
import json
import logging
import os
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable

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

SYSTEM_PROMPT = (
    "Görev: Sana bir saatlik, adresleri maskelenmiş ağ ölçüm özeti (JSON) verilir. Özet, Aion 2 "
    "oyununu oynayan bir kişinin bilgisayarında ölçülmüştür. Bağlantı bozulmalarının en olası "
    "sebebini kanıta dayanarak değerlendir.\n"
    "Özetin anlamı:\n"
    "- Katmanlar: \"main\" oyunun ana sunucu bağlantısıdır; oyuncunun hissettiği gecikme ve donma "
    "buradadır. \"yan\" oyunun ikincil sunucu bağlantılarıdır; az veri taşırlar. \"router\" ev "
    "modemi ve kullanıcının eklediği ping hedefleridir. \"internet\" internetteki referans hedeflerdir (DNS sunucuları, Discord). \"host\" "
    "oyuncunun bilgisayarıdır (işlemci ve bellek baskısı, disk meşguliyeti, ekran kartı). \"nic\" "
    "ağ kartının hata sayaçlarıdır. \"route\" internetteki ara durakların yol takibidir. \"akis\" "
    "ana bağlantının veri akışıdır. \"tani\" uygulamanın örüntü tanılarıdır.\n"
    "- Birimler: \"_ms\" milisaniye, \"_pct\" yüzde, \"_bps\" saniyede bit, \"_c\" santigrat "
    "derecedir. \"silence_ms\" ana bağlantıdan son veri gelişinden beri geçen süredir; büyük değer "
    "oyunda donma demektir. \"_psi\" ölçüleri işlerin bekleyerek geçirdiği zamanın yüzdesidir; "
    "\"disk_busy_pct\" diskin meşgul olduğu zamanın yüzdesidir.\n"
    "- Tanılar: \"tcp_stall_udp_ok\" TCP bağlantıları takılırken DNS ve router'ın normal kaldığını "
    "gösterir. \"dns_sinkhole\" DNS'in yanlış adres döndürdüğünü gösterir. \"lan_down\" ev ağına "
    "erişilemediğini gösterir. \"main_reconnect\" ana bağlantının yenilendiğini gösterir; karakter "
    "değişiminde de olur ve tek başına sorun değildir.\n"
    "- WARP: \"warp\" nesnesinin \"durum\" ve \"degisimler\" alanları Cloudflare WARP'ın "
    "durumunu verir (\"connected\", \"disconnected\", \"connecting\", \"unknown\"). \"connected\" "
    "iken bilgisayarın internet trafiği WARP tünelinden geçer; bu durumda router normal, internet "
    "hedefleri bozuksa sebep WARP tüneli de olabilir, internet sağlayıcısı da, ve WARP bağlıyken "
    "görülen \"tcp_stall_udp_ok\" tanısı WARP'ı güçlü biçimde gösterir. \"disconnected\" iken trafik "
    "doğrudan internet sağlayıcısından geçer.\n"
    "- \"yan_sicramalar\": ana bağlantı aynı anda sağlıklıyken yan bağlantılarda görülen kısa "
    "sıçramaların sayımıdır; bunlar bağlantı bozulmasının kanıtı sayılmaz. \"anlar\" içindeki yan "
    "anların \"ana_baglanti\" alanı (tek satırlık anlarda \"ana=\" eki) \"etkilendi\" ise ana "
    "bağlantı da o anda bozulmuştur; \"olcum_yok\" ise o anda ana bağlantı ölçülmemiştir ve "
    "etkisi bilinmez.\n"
    "- \"genel_durum\": içerikte varsa bu değeri uygulama bir kuralla hesaplamıştır (kural "
    "\"genel_durum_kurali\" alanında). Cevaptaki \"genel_durum\" alanına bu değeri yaz ve özeti bu "
    "değerle tutarlı kur. İçerikte yoksa genel durumu kendin değerlendir.\n"
    "Kurallar:\n"
    "1. Özetteki bütün sayılar uygulama tarafından hesaplanmıştır. Sayıları olduğu gibi kullan; "
    "yeniden hesaplama, düzeltme veya yuvarlama yapma.\n"
    "2. Yalnız verilen kanıta dayan. Veride olmayan bir şeyi varsayma, uydurma.\n"
    "3. Emin değilsen sebep için \"belirsiz\", güven için \"dusuk\" kullan.\n"
    "4. Geliştirme notlarını yalnız şu türlerde yaz: \"eksik_olcum\" (hangi ölçüm "
    "eksik), \"yanlis_alarm\" (alarm şüpheli görünüyor), \"sinir_onerisi\" (eşik "
    "değişikliği önerisi), \"diger\".\n"
    "5. Bütün metin alanlarını Türkçe yaz.\n"
    "6. Cevabın yalnız aşağıdaki şemaya uyan bir JSON nesnesi olsun:\n"
    "{\n"
    "  \"genel_durum\": \"iyi\" | \"dikkat\" | \"kotu\",\n"
    "  \"ozet\": \"1-600 karakterlik Türkçe özet\",\n"
    "  \"anlar\": [\n"
    "    {\n"
    "      \"an_id\": \"içerikteki an kimliklerinden biri\",\n"
    "      \"sebep\": \"ev_agi\" | \"internet_saglayici\" | \"warp\" | "
    "\"oyun_sunucusu_yolu\" | \"bilgisayar\" | \"belirsiz\",\n"
    "      \"guven\": \"dusuk\" | \"orta\" | \"yuksek\",\n"
    "      \"kanit\": \"kısa Türkçe kanıt cümlesi\"\n"
    "    }\n"
    "  ],\n"
    "  \"gelistirme_notlari\": [\n"
    "    {\"tur\": \"eksik_olcum\" | \"yanlis_alarm\" | \"sinir_onerisi\" | \"diger\", "
    "\"metin\": \"Türkçe not\"}\n"
    "  ]\n"
    "}\n"
    "Liste boşsa boş liste ([]) yaz. Yalnız içerikte verilen an kimliklerini kullan."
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
    outcome: str  # ok | quota | http_error | timeout | network | invalid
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


def run_chain(
    providers: list[ProviderConfig],
    system_prompt: str,
    user_content: str,
    valid_ids: set[str],
    on_attempt: Callable[[ProviderConfig, AttemptResult], None],
    caller=call_provider,
    prepare: Callable[[ProviderConfig], tuple[str, set[str]] | None] | None = None,
) -> tuple[ProviderConfig, dict] | None:
    """Servisleri sırayla dener; ilk geçerli cevabı döndürür, hiçbiri olmazsa None.

    `prepare` verilirse her servis için (içerik, geçerli an kimlikleri) ondan alınır;
    böylece girdi sınırı küçük servise kısaltılmış içerik gider. None dönerse ya da
    hata atarsa o servis denenmeden sıradakine geçilir."""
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
            on_attempt(cfg, result)
            return cfg, report
        on_attempt(cfg, result)
    return None
