"""Saatlik yapay zekâ değerlendirmesinin zamanlayıcısı (Faz 2).

Her adımda: süresi dolan bekleyenleri düşürür, kapanmış ve ölçümü olan saatler için içerik
kurar (sessizse `quiet`, değilse `pending`), bekleyenleri eskiden yeniye en çok
`MAX_SENDS_PER_STEP` kadar servis zincirine gönderir. Gönderimden hemen önce son bir gizlilik
taraması yapılır; sızıntı varsa içerik gönderilmez. Servis yoksa hiçbir satır açılmaz. Başarısız rapor 5, 15, sonra 60 dk arayla yeniden denenir
(bellekte; yeniden başlatmada sıfırlanır) ve sıradaki yeni saatleri engellemez; kotası biten
servis 60 dk dinlendirilir.
"""

import json
import logging
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from .ai_client import (GENEL_DURUM, SYSTEM_PROMPT, ProviderConfig, apply_payload_checks,
                        content_problems, fill_missing_moments,
                        load_providers, run_chain)
from .report_payload import build_payload, estimate_tokens, find_leaks, fit_payload, is_quiet

log = logging.getLogger("aion2_ag_izleyici")

HOUR_MS = 3_600_000
REPORT_DELAY_S = 120
CHECK_EVERY_S = 60
PENDING_MAX_AGE_MS = 24 * 3600 * 1000
MAX_SENDS_PER_STEP = 3
RETRY_BACKOFF_MS = (5 * 60_000, 15 * 60_000, 60 * 60_000)   # sonraki hep 60 dk
QUOTA_COOLDOWN_MS = 60 * 60_000
MIN_NAME_LEN = 4

FAIL_EXPIRED = "değerlendirilemedi"
FAIL_PRIVACY = "gizlilik taraması: gönderilmedi"


def cached_providers_loader(path: Path, load: Callable[[Path], list[ProviderConfig]] = load_providers,
                            ) -> Callable[[], list[ProviderConfig]]:
    """`path` dosyasını yalnız değiştiğinde yeniden okuyan yükleyici.

    `load_providers` her çağrıda günlüğe yazar; dakikada bir çağrılsa aynı uyarı sürekli
    tekrarlanırdı. Dosyanın (değişim zamanı, boyut, izin) üçlüsü aynıysa önceki sonuç döner.
    """
    state: dict = {}
    lock = threading.Lock()     # zamanlayıcı ve HTTP iş parçacıkları birlikte çağırır

    def loader() -> list[ProviderConfig]:
        with lock:
            try:
                info = Path(path).stat()
                key: Optional[tuple] = (info.st_mtime_ns, info.st_size, info.st_mode)
            except OSError:
                key = None
            if "providers" not in state or state["key"] != key:
                state["providers"] = load(path)
                state["key"] = key
            return state["providers"]

    return loader


def _moment_ids(payload: dict) -> set[str]:
    """İçerikteki an kimlikleri: pencereli anların `an_id`'si ve tek satırlıkların ilk sözcüğü."""
    ids = {m["an_id"] for m in payload.get("anlar") or [] if isinstance(m, dict) and "an_id" in m}
    for line in payload.get("tek_satir_anlar") or []:
        if isinstance(line, str) and line.strip():
            ids.add(line.split(None, 1)[0])
        elif isinstance(line, dict) and "an_id" in line:
            ids.add(line["an_id"])
    return ids


class Reporter:
    def __init__(self, db, providers_loader: Callable[[], list[ProviderConfig]],
                 clock: Callable[[], float] = time.time, chain=run_chain,
                 pcap_available: Callable[[], bool] = lambda: False):
        self._db = db
        self._pcap_available = pcap_available
        self._load_providers = providers_loader
        self._clock = clock
        self._chain = chain
        self._state: Optional[str] = None       # "disabled" | "enabled"; bellekte tutulur
        self._stop: Optional[threading.Event] = None
        self._failures: dict[int, tuple[int, int]] = {}   # rapor kimliği -> (hata sayısı, sonraki deneme ms)
        self._cooldown: dict[str, int] = {}               # servis adı -> kota dinlenmesi bitişi ms

    def enabled(self) -> bool:
        return bool(self._load_providers())

    def run_forever(self, stop_event: threading.Event) -> None:
        self._stop = stop_event
        while not stop_event.is_set():
            try:
                self.step(int(self._clock() * 1000))
            except Exception:
                log.warning("Rapor adımı başarısız oldu", exc_info=True)
            stop_event.wait(CHECK_EVERY_S)

    def step(self, now_ms: int) -> None:
        providers = self._load_providers()
        self._note_state(providers)
        self._expire_old_pending(now_ms)
        if not providers:
            return
        self._open_due_hours(now_ms)
        self._send_pending(providers, now_ms)

    # --- adımlar --------------------------------------------------------------

    def _note_state(self, providers: list[ProviderConfig]) -> None:
        """Durum değişiminde bir kez günlüğe yazar (her adımda değil)."""
        state = "enabled" if providers else "disabled"
        if state == self._state:
            return
        self._state = state
        if providers:
            log.info("Yapay zekâ değerlendirmesi açık (%d servis).", len(providers))
        else:
            log.warning("Yapay zekâ değerlendirmesi kapalı: kullanılabilir servis yok "
                        "(ai.json eksik, bozuk ya da anahtarsız).")

    def _expire_old_pending(self, now_ms: int) -> None:
        cutoff = now_ms - PENDING_MAX_AGE_MS
        for report in self._db.pending_reports():
            if report["hour_start_ms"] < cutoff:
                self._db.fail_report(report["id"], FAIL_EXPIRED)

    def _open_due_hours(self, now_ms: int) -> None:
        """Kapanmış, ölçümü olan, satırı olmayan son 24 saatin saatleri için satır açar."""
        last_end = (now_ms - REPORT_DELAY_S * 1000) // HOUR_MS * HOUR_MS
        earliest_start = now_ms - PENDING_MAX_AGE_MS
        starts = []
        start = last_end - HOUR_MS
        while start >= earliest_start:
            starts.append(start)
            start -= HOUR_MS
        if not starts:
            return
        existing = self._db.report_hours_since(starts[-1])
        for hour_start in reversed(starts):          # eskiden yeniye
            if hour_start in existing or self._stopping():
                continue
            hour_end = hour_start + HOUR_MS
            try:
                if not self._has_measurements(hour_start, hour_end):
                    continue
                payload = build_payload(self._db, hour_start, hour_end,
                                       pcap_installed=self._pcap_available())
                status = "quiet" if is_quiet(payload) else "pending"
                self._db.create_report(
                    hour_start, status, fit_payload(payload) if status == "pending" else None)
            except Exception:
                log.warning("Saat içeriği kurulamadı; sonraki adımda yeniden denenecek",
                            exc_info=True)

    def _has_measurements(self, from_ms: int, to_ms: int) -> bool:
        rows = self._db.measurements_between(from_ms, to_ms - 1, page_size=1)
        try:
            return next(rows, None) is not None
        finally:
            rows.close()

    def _send_pending(self, providers: list[ProviderConfig], now_ms: int) -> None:
        pending = [r for r in self._db.pending_reports()
                   if r["hour_start_ms"] >= now_ms - PENDING_MAX_AGE_MS]
        live = {r["id"] for r in pending}
        for report_id in [i for i in self._failures if i not in live]:
            del self._failures[report_id]
        due = [r for r in pending if self._failures.get(r["id"], (0, 0))[1] <= now_ms]
        for report in due[:MAX_SENDS_PER_STEP]:
            if self._stopping():
                return
            available = [p for p in providers if self._cooldown.get(p.name, 0) <= now_ms]
            if not available:
                return                      # hepsi dinleniyor: deneme sayılmaz
            if self._send_one(report, available, now_ms) is False:
                return                      # servisler çalışmıyor: bu adımda daha fazla denenmez

    def _send_one(self, report: dict, providers: list[ProviderConfig],
                  now_ms: int) -> Optional[bool]:
        """False: zincir cevap alamadı (geri çekilme kuruldu); True: tamamlandı; None: gönderilmedi."""
        report_id = report["id"]
        payload = report.get("payload")
        if not isinstance(payload, dict):
            self._db.fail_report(report_id, FAIL_EXPIRED)
            return None
        leaks = find_leaks(payload, known_hosts=self._known_hosts())
        if leaks:
            self._db.fail_report(report_id, FAIL_PRIVACY)
            log.warning("Gizlilik taraması %d bulgu buldu; rapor gönderilmedi.", len(leaks))
            return None

        served_models: dict[str, str] = {}      # servis adı -> başarılı cevabı yazan gerçek model

        def on_attempt(cfg: ProviderConfig, result) -> None:
            if result.outcome == "quota":
                self._cooldown[cfg.name] = now_ms + QUOTA_COOLDOWN_MS
            served = getattr(result, "served_model", None) or cfg.model
            if result.outcome in ("ok", "rejected"):    # reddedilen cevap yedek olarak dönebilir
                served_models[cfg.name] = served
            try:
                self._db.insert_ai_attempt(
                    report_id, int(self._clock() * 1000), cfg.name, served, result.outcome,
                    result.duration_ms, result.tokens_in, result.tokens_out, result.rate_info)
            except Exception:
                log.warning("Yapay zekâ denemesi kaydedilemedi", exc_info=True)

        def prepare(cfg: ProviderConfig) -> Optional[tuple[str, set[str]]]:
            """Servise gidecek içerik; kısaltılmış içerik taramadan geçmezse None (servis atlanır)."""
            body = payload
            if cfg.max_input_tokens and estimate_tokens(payload) > cfg.max_input_tokens:
                body = fit_payload(payload, cfg.max_input_tokens)
                if find_leaks(body, known_hosts=self._known_hosts()):
                    log.warning("Kısaltılmış özet gizlilik taramasından geçmedi; %s atlandı.",
                                cfg.name)
                    return None
            return json.dumps(body, ensure_ascii=False), _moment_ids(body)

        def check(response: dict) -> list[str]:
            """İçerikle çelişen cevap reddedilir, sıradaki servis denenir (bkz. run_chain)."""
            return content_problems(response, payload)

        outcome = self._chain(providers, SYSTEM_PROMPT, json.dumps(payload, ensure_ascii=False),
                              _moment_ids(payload), on_attempt, prepare=prepare, check=check)
        if outcome is None:
            count = self._failures.get(report_id, (0, 0))[0] + 1
            delay = RETRY_BACKOFF_MS[min(count, len(RETRY_BACKOFF_MS)) - 1]
            self._failures[report_id] = (count, now_ms + delay)
            if count == 1:                  # günlüğü doldurmamak için yalnız ilk başarısızlıkta
                log.info("Hiçbir servis geçerli cevap vermedi; rapor bekliyor (saat %s).",
                         payload.get("saat"))
            return False
        self._failures.pop(report_id, None)
        cfg, response = outcome
        rule_status = payload.get("genel_durum")
        if rule_status in GENEL_DURUM:      # genel durumu uygulamanın kuralı belirler, model değil
            response = {**response, "genel_durum": rule_status}
        # Katman/seviyeye göre güven ve sebep düzeltmeleri, içerikte karşılığı olmayan sayılar
        response = apply_payload_checks(response, payload)
        # Yapay zekânın sebep yazmadığı anlar "belirsiz" olarak eklenir; rapor her anı gösterir.
        response = fill_missing_moments(response, payload)
        self._db.complete_report(report_id, cfg.name, served_models.get(cfg.name) or cfg.model,
                                 response, response["genel_durum"], response["ozet"])
        return True

    def _known_hosts(self) -> list[str]:
        """Her hedefin adresi (kapalılar dahil) ve kullanıcının koyduğu (`manual`) en az 4
        karakterlik adlar. Varsayılan/otomatik hedef adları ("Ev router'ı") içerikte meşrudur."""
        hosts: list[str] = []
        for target in self._db.list_targets(include_disabled=True):
            hosts.append(target["host"])
            if target["source"] == "manual" and len(target["name"] or "") >= MIN_NAME_LEN:
                hosts.append(target["name"])
        return [h for h in hosts if h]

    def _stopping(self) -> bool:
        return self._stop is not None and self._stop.is_set()
