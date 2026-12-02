import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from aion2_ag_izleyici import reporter as rep
from aion2_ag_izleyici.ai_client import SYSTEM_PROMPT, AttemptResult, ProviderConfig
from aion2_ag_izleyici.db import Database, MeasurementRow
from aion2_ag_izleyici.reporter import (
    CHECK_EVERY_S, MAX_SENDS_PER_STEP, PENDING_MAX_AGE_MS, REPORT_DELAY_S, Reporter,
    cached_providers_loader)

H = 3_600_000
BASE = 497_222 * H                      # tam saat başı (epoch)
NOW = BASE + 10 * H + 10 * 60_000       # BASE+10 saatin 10. dakikası; BASE+9 saati kapanmış
MAIN_IP = "193.202.112.94"
PROVIDER = ProviderConfig("groq", "https://api.example.invalid/v1", "model-x", "gizli-anahtar")
RESPONSE = {"genel_durum": "dikkat", "ozet": "Kısa bir kesinti oldu.", "anlar": [],
            "gelistirme_notlari": []}
EXPIRED = "değerlendirilemedi"


def attempt(outcome="ok"):
    return AttemptResult(outcome, 120, "{}" if outcome == "ok" else None, 100, 50,
                         {"kalan": 3})


class FakeChain:
    """run_chain yerine: her çağrıyı kaydeder; `script` sırayla (denemeler, sonuç) verir."""

    def __init__(self, outcomes=None):
        self.outcomes = list(outcomes) if outcomes else []
        self.calls = []

    def __call__(self, providers, system_prompt, user_content, valid_ids, on_attempt,
                 prepare=None, check=None):
        self.calls.append({"providers": providers, "system_prompt": system_prompt,
                           "user_content": user_content, "valid_ids": valid_ids,
                           "prepare": prepare, "check": check})
        attempts, result = self.outcomes.pop(0) if self.outcomes else (["ok"], RESPONSE)
        for outcome in attempts:
            on_attempt(PROVIDER, attempt(outcome))
        return None if result is None else (PROVIDER, result)


class ReporterTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Database(Path(self._tmp.name) / "izleyici.db")
        self.addCleanup(self.db.close)
        self.main = self.db.upsert_target("game", MAIN_IP, 13328, "Oyun ana bağlantısı", "auto")
        self.router = self.db.upsert_target("icmp", "192.168.1.1", None, "Ev router'ı", "default")
        self.providers = [PROVIDER]
        self.chain = FakeChain()
        self.reporter = Reporter(self.db, lambda: self.providers, clock=lambda: NOW / 1000,
                                 chain=self.chain)

    def meas(self, ts, target=None, **kw):
        base = dict(ts_ms=ts, target_id=target or self.main, ok=True, rtt_ms=20.0, jitter_ms=1.0,
                    loss_pct=0.0, warp="disconnected", tier="ok")
        base.update(kw)
        return MeasurementRow(**base)

    def add_game_hour(self, hour_start):
        self.db.insert_measurements([self.meas(hour_start + 5_000)])

    def rows(self):
        return self.db.reports_between(0, NOW * 2)

    def by_hour(self):
        return {r["hour_start_ms"]: r for r in self.rows()}

    def attempts(self):
        with self.db._lock:
            return self.db.conn.execute(
                "SELECT report_id, provider, model, outcome, duration_ms, tokens_in, tokens_out, "
                "rate_info FROM ai_attempts ORDER BY id").fetchall()


class NoProvidersTest(ReporterTestBase):
    def test_no_providers_creates_no_pending_reports(self):
        self.providers = []
        self.add_game_hour(BASE + 9 * H)
        with self.assertLogs("aion2_ag_izleyici", "WARNING") as logs:
            self.reporter.step(NOW)
            self.reporter.step(NOW + 60_000)
            self.reporter.step(NOW + 120_000)
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.chain.calls, [])
        self.assertFalse(self.reporter.enabled())
        self.assertEqual(len(logs.records), 1)          # uyarı durum değişiminde bir kez
        self.assertIn("kapalı", logs.records[0].getMessage())

    def test_providers_appearing_later_start_reporting_and_log_state_change(self):
        self.providers = []
        self.add_game_hour(BASE + 9 * H)
        with self.assertLogs("aion2_ag_izleyici", "INFO") as logs:
            self.reporter.step(NOW)
            self.providers = [PROVIDER]
            self.reporter.step(NOW + 60_000)
            self.reporter.step(NOW + 120_000)
        self.assertTrue(self.reporter.enabled())
        self.assertEqual(self.by_hour()[BASE + 9 * H]["status"], "done")
        enabled_lines = [r for r in logs.records if "açık" in r.getMessage()]
        self.assertEqual(len(enabled_lines), 1)

    def test_expiry_still_runs_without_providers(self):
        self.providers = []
        old = NOW - PENDING_MAX_AGE_MS - 2 * H
        old = old // H * H
        self.db.create_report(old, "pending", {"saat": "x"})
        with self.assertLogs("aion2_ag_izleyici", "WARNING"):
            self.reporter.step(NOW)
        self.assertEqual(self.by_hour()[old]["status"], "failed")


class QuietAndSendTest(ReporterTestBase):
    def test_quiet_hour_not_sent(self):
        # yalnız router ölçümü: oyun kapalı, an yok -> sessiz
        self.db.insert_measurements([self.meas(BASE + 9 * H + 5_000, self.router)])
        self.reporter.step(NOW)
        row = self.by_hour()[BASE + 9 * H]
        self.assertEqual(row["status"], "quiet")
        self.assertEqual(self.chain.calls, [])

    def test_pending_sent_and_completed_with_attempts_logged(self):
        hour = BASE + 9 * H
        self.add_game_hour(hour)
        alert = self.db.open_alert("router", "latency_ms", "Ev router'ı", "red", hour + 60_000,
                                   50.0, 20.0)
        self.db.close_alert(alert, hour + 100_000)         # 40 sn kırmızı: kural "dikkat" verir
        self.chain.outcomes = [(["quota", "ok"], RESPONSE)]
        self.reporter.step(NOW)
        row = self.by_hour()[hour]
        self.assertEqual((row["status"], row["provider"], row["model"]),
                         ("done", "groq", "model-x"))
        self.assertEqual((row["overall"], row["summary"]),
                         ("dikkat", "Kısa bir kesinti oldu."))
        # cevap a1'e sebep yazmadı: uygulama "belirsiz" sebepli notlu bir an ekler
        self.assertEqual(row["response"], {**RESPONSE, "anlar": [
            {"an_id": "a1", "sebep": "belirsiz", "guven": "dusuk",
             "kanit": "The AI gave no cause for this moment.",
             "duzeltme": ["yapay zekâ bu ana sebep yazmadı"]}]})
        self.assertEqual(len(self.chain.calls), 1)
        call = self.chain.calls[0]
        self.assertEqual(call["system_prompt"], SYSTEM_PROMPT)
        self.assertEqual(call["providers"], [PROVIDER])
        self.assertEqual(json.loads(call["user_content"]), row["payload"])
        self.assertEqual(call["user_content"], json.dumps(row["payload"], ensure_ascii=False))
        self.assertEqual(call["valid_ids"], {"a1"})
        attempts = self.attempts()
        self.assertEqual([a[:7] for a in attempts],
                         [(row["id"], "groq", "model-x", "quota", 120, 100, 50),
                          (row["id"], "groq", "model-x", "ok", 120, 100, 50)])
        self.assertEqual(json.loads(attempts[0][7]), {"kalan": 3})

    def test_valid_ids_include_single_line_moments(self):
        hour = BASE + 9 * H
        self.add_game_hour(hour)
        for i in range(8):                  # 5 pencereli ve geri kalanı tek satır
            alert = self.db.open_alert("router", "latency_ms", f"k{i}", "red",
                                       hour + 60_000 + i * 10_000, 50.0, 20.0)
            self.db.close_alert(alert, hour + 65_000 + i * 10_000)
        self.reporter.step(NOW)
        payload = self.by_hour()[hour]["payload"]
        self.assertTrue(payload["tek_satir_anlar"])
        ids = self.chain.calls[0]["valid_ids"]
        self.assertEqual(ids, {f"a{i}" for i in range(1, len(payload["anlar"])
                                                      + len(payload["tek_satir_anlar"]) + 1)})

    def test_prepare_shortens_content_only_for_limited_provider(self):
        hour = BASE + 9 * H
        self.add_game_hour(hour)
        for i in range(8):
            alert = self.db.open_alert("router", "latency_ms", f"k{i}", "red",
                                       hour + 60_000 + i * 10_000, 50.0, 20.0)
            self.db.close_alert(alert, hour + 65_000 + i * 10_000)
        self.reporter.step(NOW)
        payload = self.by_hour()[hour]["payload"]
        prepare = self.chain.calls[0]["prepare"]
        full = json.dumps(payload, ensure_ascii=False)
        self.assertEqual(prepare(PROVIDER), (full, rep._moment_ids(payload)))
        limit = rep.estimate_tokens(payload) // 2
        small = ProviderConfig("kucuk", "https://k.invalid/v1", "m", "k", max_input_tokens=limit)
        text, ids = prepare(small)
        self.assertLessEqual(rep.estimate_tokens(json.loads(text)), limit)
        self.assertLess(len(text), len(full))
        self.assertTrue(ids)
        self.assertLessEqual(ids, rep._moment_ids(payload))
        roomy = ProviderConfig("genis", "https://g.invalid/v1", "m", "k",
                               max_input_tokens=rep.estimate_tokens(payload))
        self.assertEqual(prepare(roomy)[0], full)        # sığıyorsa dokunulmaz
        self.assertEqual(self.by_hour()[hour]["payload"], payload)   # saklanan içerik değişmez

    def test_prepare_skips_provider_when_shortened_content_leaks(self):
        hour = BASE + 9 * H
        self.add_game_hour(hour)
        self.reporter.step(NOW)
        payload = self.by_hour()[hour]["payload"]
        prepare = self.chain.calls[0]["prepare"]
        small = ProviderConfig("kucuk", "https://k.invalid/v1", "m", "k", max_input_tokens=50)
        with mock.patch.object(rep, "find_leaks", return_value=["sizinti"]):
            self.assertIsNone(prepare(small))
            self.assertIsNotNone(prepare(PROVIDER))    # kısaltılmayan içerik zaten tarandı
        self.assertTrue(payload)

    def test_payload_reports_packet_capture_from_the_availability_callback(self):
        hour = BASE + 9 * H
        self.add_game_hour(hour)
        alert = self.db.open_alert("router", "latency_ms", "k", "red", hour + 60_000, 50.0, 20.0)
        self.db.close_alert(alert, hour + 65_000)
        self.reporter.step(NOW)
        self.assertEqual(self.by_hour()[hour]["payload"]["paket_kaydi"], "yok")   # varsayılan
        for status, available in (("kurulu", True), ("yok", False)):
            with self.subTest(status=status):
                with self.db._lock, self.db.conn:
                    self.db.conn.execute("DELETE FROM ai_reports")
                reporter = Reporter(self.db, lambda: self.providers, clock=lambda: NOW / 1000,
                                    chain=self.chain, pcap_available=lambda: available)
                reporter.step(NOW)
                self.assertEqual(self.by_hour()[hour]["payload"]["paket_kaydi"], status)

    def test_all_fail_stays_pending_then_retried_with_backoff(self):
        hour = BASE + 9 * H
        self.add_game_hour(hour)
        self.chain.outcomes = [(["http_error", "timeout"], None)] * 4
        self.reporter.step(NOW)
        self.assertEqual(self.by_hour()[hour]["status"], "pending")
        self.assertEqual([a[3] for a in self.attempts()], ["http_error", "timeout"])
        self.reporter.step(NOW + CHECK_EVERY_S * 1000)       # bir dakika sonra denenmez
        self.assertEqual(len(self.chain.calls), 1)
        schedule = [(4, 1, False), (5, 2, True),             # 5 dk: ikinci deneme
                    (19, 2, False), (20, 3, True),           # +15 dk: üçüncü
                    (79, 3, False), (80, 4, True)]           # +60 dk: dördüncü
        for minutes, calls, retried in schedule:
            before = len(self.chain.calls)
            self.reporter.step(NOW + minutes * 60_000)
            self.assertEqual(len(self.chain.calls) - before, 1 if retried else 0, minutes)
            self.assertEqual(len(self.chain.calls), calls if not retried else calls, minutes)
        self.reporter.step(NOW + 139 * 60_000)               # bundan sonra da 60 dk
        self.assertEqual(len(self.chain.calls), 4)
        self.chain.outcomes = []                              # servis düzeldi
        self.reporter.step(NOW + 140 * 60_000)
        self.assertEqual(len(self.chain.calls), 5)
        self.assertEqual(self.by_hour()[hour]["status"], "done")
        self.assertEqual(len(self.rows()), 1)

    def test_waiting_message_is_logged_only_on_first_failure(self):
        self.add_game_hour(BASE + 9 * H)
        self.chain.outcomes = [(["timeout"], None)] * 3
        with self.assertLogs("aion2_ag_izleyici", "INFO") as logs:
            for minutes in (0, 5, 20):
                self.reporter.step(NOW + minutes * 60_000)
        self.assertEqual(len(self.chain.calls), 3)
        self.assertEqual(len([r for r in logs.records if "bekliyor" in r.getMessage()]), 1)

    def test_step_stops_sending_after_first_failed_chain(self):
        for i in range(3):
            self.db.create_report(BASE + (6 + i) * H, "pending",
                                  {"saat": str(i), "anlar": [], "tek_satir_anlar": []})
        self.chain.outcomes = [(["timeout"], None)] * 5
        self.reporter.step(NOW)
        self.assertEqual(len(self.chain.calls), 1)

    def test_backed_off_report_does_not_block_newer_reports(self):
        old, new = BASE + 6 * H, BASE + 7 * H
        for hour in (old, new):
            self.db.create_report(hour, "pending",
                                  {"saat": str(hour), "anlar": [], "tek_satir_anlar": []})
        self.chain.outcomes = [(["timeout"], None)]          # eski rapor başarısız, sonrası başarılı
        self.reporter.step(NOW)
        self.assertEqual(self.by_hour()[old]["status"], "pending")
        self.assertEqual(self.by_hour()[new]["status"], "pending")
        self.chain.calls.clear()
        self.reporter.step(NOW + 60_000)                      # eski geri çekilmede: yeni gönderilir
        sent = [json.loads(c["user_content"])["saat"] for c in self.chain.calls]
        self.assertEqual(sent, [str(new)])
        self.assertEqual(self.by_hour()[new]["status"], "done")
        self.assertEqual(self.by_hour()[old]["status"], "pending")

    def test_quota_provider_is_skipped_for_an_hour(self):
        p1 = ProviderConfig("p1", "https://a.invalid/v1", "m1", "k1")
        p2 = ProviderConfig("p2", "https://b.invalid/v1", "m2", "k2")
        self.providers = [p1, p2]
        seen = []

        def chain(providers, system_prompt, user_content, valid_ids, on_attempt, prepare=None,
                  check=None):
            seen.append([p.name for p in providers])
            for cfg in providers:
                if cfg.name == "p1":
                    on_attempt(cfg, attempt("quota"))
                    continue
                on_attempt(cfg, attempt("ok"))
                return cfg, RESPONSE
            return None
        self.reporter._chain = chain
        for i in range(2):
            self.db.create_report(BASE + (6 + i) * H, "pending",
                                  {"saat": str(i), "anlar": [], "tek_satir_anlar": []})
        self.reporter.step(NOW)
        self.assertEqual(seen, [["p1", "p2"], ["p2"]])        # ikinci raporda p1 atlandı
        self.db.create_report(BASE + 8 * H, "pending", {"saat": "3", "anlar": [],
                                                        "tek_satir_anlar": []})
        self.reporter.step(NOW + 59 * 60_000)
        self.assertEqual(seen[-1], ["p2"])
        self.db.create_report(BASE + 9 * H, "pending", {"saat": "4", "anlar": [],
                                                        "tek_satir_anlar": []})
        self.reporter.step(NOW + 61 * 60_000)                 # dinlenme bitti
        self.assertEqual(seen[-1], ["p1", "p2"])

    def test_all_providers_cooling_down_means_no_chain_call_and_no_new_backoff(self):
        self.add_game_hour(BASE + 9 * H)
        self.chain.outcomes = [(["quota"], None)] + [(["ok"], RESPONSE)]
        self.reporter.step(NOW)
        self.assertEqual(len(self.chain.calls), 1)
        self.reporter.step(NOW + 6 * 60_000)                  # geri çekilme bitti, servis dinleniyor
        self.reporter.step(NOW + 30 * 60_000)
        self.assertEqual(len(self.chain.calls), 1)
        self.reporter.step(NOW + 61 * 60_000)                 # dinlenme bitti: hemen denenir
        self.assertEqual(len(self.chain.calls), 2)
        self.assertEqual(self.rows()[0]["status"], "done")

    def test_pending_older_than_24h_fails(self):
        old = (NOW - PENDING_MAX_AGE_MS) // H * H - 2 * H
        recent = BASE + 9 * H
        self.db.create_report(old, "pending", {"saat": "eski"})
        self.db.create_report(recent, "pending", {"saat": "yeni", "anlar": [],
                                                  "tek_satir_anlar": []})
        self.reporter.step(NOW)
        rows = self.by_hour()
        self.assertEqual((rows[old]["status"], rows[old]["fail_reason"]), ("failed", EXPIRED))
        self.assertEqual(rows[recent]["status"], "done")
        self.assertEqual(len(self.chain.calls), 1)       # eski olan hiç gönderilmedi

    def test_max_three_sends_per_step(self):
        hours = [BASE + (6 + i) * H for i in range(5)]
        for hour in hours:
            self.db.create_report(hour, "pending", {"saat": str(hour), "anlar": [],
                                                    "tek_satir_anlar": []})
        self.assertEqual(MAX_SENDS_PER_STEP, 3)
        self.reporter.step(NOW)
        sent = [json.loads(c["user_content"])["saat"] for c in self.chain.calls]
        self.assertEqual(sent, [str(h) for h in hours[:3]])   # eskiden yeniye
        self.assertEqual([r["status"] for r in self.rows()].count("done"), 3)
        self.chain.calls.clear()
        self.reporter.step(NOW + 60_000)
        self.assertEqual(len(self.chain.calls), 2)
        self.assertEqual([r["status"] for r in self.rows()], ["done"] * 5)

    def test_hour_closed_less_than_delay_ago_is_not_opened_yet(self):
        hour = BASE + 9 * H
        self.add_game_hour(hour)
        just_after = BASE + 10 * H + (REPORT_DELAY_S - 1) * 1000
        self.reporter.step(just_after)
        self.assertEqual(self.rows(), [])
        self.reporter.step(BASE + 10 * H + REPORT_DELAY_S * 1000)
        self.assertEqual(list(self.by_hour()), [hour])

    def test_hour_without_measurements_gets_no_row(self):
        self.reporter.step(NOW)
        self.assertEqual(self.rows(), [])

    def test_failing_chain_exception_does_not_break_other_state(self):
        hour = BASE + 9 * H
        self.add_game_hour(hour)

        def boom(*_args, **_kwargs):
            raise RuntimeError("servis çöktü")
        self.reporter._chain = boom
        with self.assertRaises(RuntimeError):
            self.reporter.step(NOW)
        self.assertEqual(self.by_hour()[hour]["status"], "pending")   # satır kaldı, sonra denenir


class RuleStatusAndServedModelTest(ReporterTestBase):
    def _red_router_hour(self, seconds):
        hour = BASE + 9 * H
        self.add_game_hour(hour)
        alert = self.db.open_alert("router", "latency_ms", "Ev router'ı", "red", hour + 60_000,
                                   50.0, 20.0)
        self.db.close_alert(alert, hour + 60_000 + seconds * 1000)
        return hour

    def test_rule_status_in_payload_replaces_the_ai_status(self):
        hour = self._red_router_hour(60)              # kural: kotu; model "dikkat" diyor
        self.reporter.step(NOW)
        row = self.by_hour()[hour]
        self.assertEqual(row["payload"]["genel_durum"], "kotu")
        self.assertEqual(row["overall"], "kotu")
        self.assertEqual(row["response"]["genel_durum"], "kotu")
        self.assertEqual(row["response"]["ozet"], RESPONSE["ozet"])
        self.assertEqual(RESPONSE["genel_durum"], "dikkat")      # girdi sözlüğü değişmedi

    def test_ai_status_stays_when_payload_has_no_rule_status(self):
        hour = BASE + 9 * H
        self.db.create_report(hour, "pending", {"saat": "eski", "anlar": [], "tek_satir_anlar": []})
        self.reporter.step(NOW)
        row = self.by_hour()[hour]
        self.assertEqual((row["overall"], row["response"]["genel_durum"]), ("dikkat", "dikkat"))

    def test_stored_response_carries_payload_checks(self):
        hour = BASE + 9 * H
        self.db.create_report(hour, "pending", {
            "saat": "eski", "genel_durum": "iyi", "ozet": {"main": {"silence_ms": {"en_kotu": 75}}},
            "anlar": [{"an_id": "a1", "katman": "host", "seviye": "sari"}],
            "tek_satir_anlar": ["a2 uyari route frankfurt hop_loss_pct kirmizi 10:00:05 3sn"]})
        response = {"genel_durum": "kotu", "ozet": "Silence reached 34 s, worst 75 ms.",
                    "anlar": [{"an_id": "a1", "sebep": "bilgisayar", "guven": "yuksek",
                               "kanit": "Disk busy."},
                              {"an_id": "a2", "sebep": "oyun_sunucusu_yolu", "guven": "orta",
                               "kanit": "Route loss."}],
                    "gelistirme_notlari": []}
        self.chain.outcomes = [(["ok"], response)]
        self.reporter.step(NOW)
        row = self.by_hour()[hour]
        stored = row["response"]
        self.assertEqual((row["overall"], stored["genel_durum"]), ("iyi", "iyi"))
        self.assertEqual([(m["an_id"], m["sebep"], m["guven"]) for m in stored["anlar"]],
                         [("a1", "bilgisayar", "dusuk"), ("a2", "belirsiz", "dusuk")])
        self.assertEqual(stored["dogrulanmayan_sayilar"], [34])
        self.assertEqual(response["anlar"][0]["guven"], "yuksek")      # girdi değişmedi

    def test_served_model_is_recorded_for_attempts_and_report(self):
        hour = self._red_router_hour(40)

        def chain(providers, system_prompt, user_content, valid_ids, on_attempt, prepare=None,
                  check=None):
            on_attempt(PROVIDER, AttemptResult("quota", 5, None, None, None, {}))
            on_attempt(PROVIDER, AttemptResult("ok", 7, "{}", 1, 2, {}, "gercek/model-y"))
            return PROVIDER, RESPONSE

        self.reporter._chain = chain
        self.reporter.step(NOW)
        row = self.by_hour()[hour]
        self.assertEqual(row["model"], "gercek/model-y")
        self.assertEqual([a[2] for a in self.attempts()], ["model-x", "gercek/model-y"])

    def test_attempt_turned_invalid_by_the_chain_still_records_served_model(self):
        from aion2_ag_izleyici.ai_client import run_chain
        hour = self._red_router_hour(40)
        replies = [AttemptResult("ok", 7, "bu JSON değil", 1, 2, {}, "gercek/model-y"),
                   AttemptResult("ok", 9, json.dumps(RESPONSE), 1, 2, {}, "gercek/model-z")]
        self.reporter._chain = lambda *a, **kw: run_chain(
            *a, caller=lambda cfg, system, user: replies.pop(0), **kw)
        self.providers = [PROVIDER, ProviderConfig("ikinci", "https://b.example.invalid/v1",
                                                   "model-q", "baska-anahtar")]
        self.reporter.step(NOW)
        attempts = self.attempts()
        self.assertEqual([(a[2], a[3]) for a in attempts],
                         [("gercek/model-y", "invalid"), ("gercek/model-z", "ok")])
        self.assertEqual((self.by_hour()[hour]["provider"], self.by_hour()[hour]["model"]),
                         ("ikinci", "gercek/model-z"))

    def _two_providers_reply(self, *texts_and_models):
        from aion2_ag_izleyici.ai_client import run_chain
        replies = [AttemptResult("ok", 7, text, 1, 2, {}, model)
                   for text, model in texts_and_models]
        self.reporter._chain = lambda *a, **kw: run_chain(
            *a, caller=lambda cfg, system, user: replies.pop(0), **kw)
        self.providers = [PROVIDER, ProviderConfig("ikinci", "https://b.example.invalid/v1",
                                                   "model-q", "baska-anahtar")]

    def test_contradicting_answer_is_rejected_and_next_provider_used(self):
        hour = self._red_router_hour(40)
        bad = {**RESPONSE, "ozet": "Disk spikes caused freezes."}      # ana bağlantı sorunu yok
        self._two_providers_reply((json.dumps(bad), "gercek/model-y"),
                                  (json.dumps(RESPONSE), "gercek/model-z"))
        self.reporter.step(NOW)
        self.assertEqual([(a[2], a[3]) for a in self.attempts()],
                         [("gercek/model-y", "rejected"), ("gercek/model-z", "ok")])
        row = self.by_hour()[hour]
        self.assertEqual((row["provider"], row["model"], row["summary"]),
                         ("ikinci", "gercek/model-z", RESPONSE["ozet"]))
        self.assertNotIn("icerik_sorunlari", row["response"])

    def test_first_rejected_answer_is_stored_with_problems_when_none_is_clean(self):
        hour = self._red_router_hour(40)
        first = {**RESPONSE, "ozet": "Disk spikes caused freezes."}
        second = {**RESPONSE, "ozet": "The disk caused stalls."}
        self._two_providers_reply((json.dumps(first), "gercek/model-y"),
                                  (json.dumps(second), "gercek/model-z"))
        self.reporter.step(NOW)
        self.assertEqual([a[3] for a in self.attempts()], ["rejected", "rejected"])
        row = self.by_hour()[hour]
        self.assertEqual((row["status"], row["provider"], row["model"], row["summary"]),
                         ("done", "groq", "gercek/model-y", first["ozet"]))
        self.assertEqual(row["response"]["icerik_sorunlari"],
                         ["ana bağlantı sorunu yokken donma iddiası"])

    def test_missing_or_blank_served_model_falls_back_to_configured_model(self):
        for served in (None, ""):
            with self.subTest(served=served):
                self.db.conn.execute("DELETE FROM ai_attempts")
                self.db.conn.execute("DELETE FROM ai_reports")
                self.db.conn.commit()
                hour = self._red_router_hour(40)
                self.reporter._chain = (
                    lambda providers, sp, uc, ids, on_attempt, prepare=None, check=None, s=served:
                    (on_attempt(PROVIDER, AttemptResult("ok", 7, "{}", 1, 2, {}, s)),
                     (PROVIDER, RESPONSE))[1])
                self.reporter.step(NOW)
                self.assertEqual(self.by_hour()[hour]["model"], "model-x")
                self.assertEqual(self.attempts()[0][2], "model-x")


class CatchUpTest(ReporterTestBase):
    def test_catch_up_after_downtime_and_no_duplicates(self):
        data_hours = [BASE + 3 * H, BASE + 4 * H, BASE + 8 * H]     # 5-7. saatlerde boşluk
        for hour in data_hours:
            self.add_game_hour(hour)
        self.chain.outcomes = [(["http_error"], None)] * 30         # satırlar pending kalsın
        self.reporter.step(NOW)
        self.assertEqual(sorted(self.by_hour()), data_hours)
        for second in (NOW + 60_000, NOW + 120_000):
            self.reporter.step(second)
        self.assertEqual(sorted(self.by_hour()), data_hours)
        self.assertEqual(len(self.rows()), 3)
        self.reporter.step(NOW - 5 * H)                              # saat geri alındı
        self.assertEqual(sorted(self.by_hour()), data_hours)
        self.assertEqual(len(self.rows()), 3)

    def test_only_last_24_hours_are_opened(self):
        stale = (NOW - PENDING_MAX_AGE_MS) // H * H - 3 * H
        fresh = BASE + 9 * H
        self.add_game_hour(stale)
        self.add_game_hour(fresh)
        self.reporter.step(NOW)
        self.assertEqual(list(self.by_hour()), [fresh])

    def test_done_hour_is_never_recreated(self):
        hour = BASE + 9 * H
        self.add_game_hour(hour)
        self.reporter.step(NOW)
        self.reporter.step(NOW + 60_000)
        self.assertEqual(len(self.chain.calls), 1)
        self.assertEqual(len(self.rows()), 1)


class PrivacyGateTest(ReporterTestBase):
    def test_leaking_payload_is_not_sent_and_fails(self):
        hour = BASE + 9 * H
        leaky = {"saat": "x", "anlar": [{"an_id": "a1", "kanit": f"adres {MAIN_IP} görüldü"}],
                 "tek_satir_anlar": []}
        self.db.create_report(hour, "pending", leaky)
        with self.assertLogs("aion2_ag_izleyici", "WARNING") as logs:
            self.reporter.step(NOW)
        row = self.by_hour()[hour]
        self.assertEqual((row["status"], row["fail_reason"]),
                         ("failed", "gizlilik taraması: gönderilmedi"))
        self.assertEqual(self.chain.calls, [])
        text = " ".join(r.getMessage() for r in logs.records)
        self.assertIn("1 bulgu", text)
        self.assertNotIn(MAIN_IP, text)

    def test_known_target_names_and_hosts_count_as_leaks(self):
        self.db.upsert_target("tcp", "gateway.ornek-sunucu.test", 443, "Özel Sunucum", "manual")
        for i, secret in enumerate(("gateway.ornek-sunucu.test", "özel sunucum")):
            self.db.create_report(BASE + (7 + i) * H, "pending",
                                  {"saat": "x", "anlar": [], "tek_satir_anlar": [f"a1 {secret}"]})
        with self.assertLogs("aion2_ag_izleyici", "WARNING"):
            self.reporter.step(NOW)
        self.assertEqual([r["status"] for r in self.rows()], ["failed", "failed"])
        self.assertEqual(self.chain.calls, [])

    def test_only_long_manual_names_and_all_hosts_are_scanned(self):
        self.db.upsert_target("tcp", "kisa.ornek.test", 443, "nas", "manual")          # < 4 karakter
        self.db.upsert_target("tcp", "nas.ornek.test", 443, "evdeki-nas", "manual")
        generic = {"saat": "x", "anlar": [], "tek_satir_anlar": [
            "a1 nas Ev router'ı Oyun ana bağlantısı Discord"]}      # adlar meşru metin
        self.db.create_report(BASE + 8 * H, "pending", generic)
        self.reporter.step(NOW)
        self.assertEqual(self.by_hour()[BASE + 8 * H]["status"], "done")
        self.assertEqual(len(self.chain.calls), 1)
        leaky = {"saat": "y", "anlar": [], "tek_satir_anlar": ["a1 evdeki-nas yavaş"]}
        self.db.create_report(BASE + 9 * H, "pending", leaky)
        with self.assertLogs("aion2_ag_izleyici", "WARNING"):
            self.reporter.step(NOW + 60_000)
        self.assertEqual(self.by_hour()[BASE + 9 * H]["status"], "failed")
        self.assertEqual(len(self.chain.calls), 1)

    def test_disabled_targets_are_included_in_scan(self):
        target = self.db.upsert_target("tcp", "kapali.ornek.test", 443, "Kapalı", "manual")
        with self.db._lock, self.db.conn:
            self.db.conn.execute("UPDATE targets SET enabled = 0 WHERE id = ?", (target,))
        self.db.create_report(BASE + 9 * H, "pending",
                              {"saat": "x", "anlar": [], "tek_satir_anlar": ["a1 kapali.ornek.test"]})
        with self.assertLogs("aion2_ag_izleyici", "WARNING"):
            self.reporter.step(NOW)
        self.assertEqual(self.rows()[0]["status"], "failed")

    def test_real_built_payload_passes_the_gate(self):
        hour = BASE + 9 * H
        self.add_game_hour(hour)
        alert = self.db.open_alert("router", "latency_ms", "Ev router'ı", "red", hour + 60_000,
                                   50.0, 20.0)
        self.db.close_alert(alert, hour + 120_000)
        ev = self.db.open_event(self.main, "latency_ms", "red", hour + 5000, 200.0, 150.0,
                                f"{MAIN_IP}:13328 → bağlantı yavaş")
        self.db.close_event(ev, hour + 9000)
        self.reporter.step(NOW)
        self.assertEqual(len(self.chain.calls), 1)       # kapıya takılmadı
        self.assertEqual(self.by_hour()[hour]["status"], "done")
        self.assertNotIn(MAIN_IP, self.chain.calls[0]["user_content"])


class RunForeverTest(ReporterTestBase):
    def test_run_forever_steps_until_stopped(self):
        hour = BASE + 9 * H
        self.add_game_hour(hour)
        stop = threading.Event()
        done = threading.Event()
        original = self.reporter.step

        def step_then_stop(now_ms):
            original(now_ms)
            done.set()
            stop.set()
        self.reporter.step = step_then_stop
        thread = threading.Thread(target=self.reporter.run_forever, args=(stop,), daemon=True)
        thread.start()
        self.assertTrue(done.wait(5))
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.by_hour()[hour]["status"], "done")

    def test_step_failure_is_logged_and_loop_continues(self):
        stop = threading.Event()
        calls = []

        def flaky(now_ms):
            calls.append(now_ms)
            if len(calls) == 1:
                raise RuntimeError("geçici")
            stop.set()
        self.reporter.step = flaky
        with self.assertLogs("aion2_ag_izleyici", "WARNING"):
            with mock.patch.object(rep, "CHECK_EVERY_S", 0.01):
                self.reporter.run_forever(stop)
        self.assertEqual(len(calls), 2)


class CachedLoaderTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "ai.json"

    def test_reads_file_only_when_it_changes(self):
        loads = []

        def fake_load(path):
            loads.append(path)
            return [PROVIDER] if path.exists() else []
        loader = cached_providers_loader(self.path, fake_load)
        self.assertEqual((loader(), loader(), loader()), ([], [], []))
        self.assertEqual(len(loads), 1)                    # dosya yok: bir kez okundu
        self.path.write_text("{}", encoding="utf-8")
        self.assertEqual(loader(), [PROVIDER])
        self.assertEqual(loader(), [PROVIDER])
        self.assertEqual(len(loads), 2)
        self.path.write_text('{"providers": []}', encoding="utf-8")   # boyut değişti
        loader()
        self.assertEqual(len(loads), 3)
        self.path.chmod(0o600)                              # izin değişimi de yeniden okutur
        loader()
        self.assertEqual(len(loads), 4)

    def test_concurrent_callers_load_once_and_never_see_partial_state(self):
        calls, errors, results = [], [], []
        entered, release = threading.Event(), threading.Event()

        def slow_load(path):
            calls.append(path)
            entered.set()
            release.wait(5)
            return [PROVIDER]
        loader = cached_providers_loader(self.path, slow_load)

        def call():
            try:
                results.append(loader())
            except Exception as exc:               # KeyError gibi yarım durum hataları
                errors.append(exc)
        first = threading.Thread(target=call)
        first.start()
        self.assertTrue(entered.wait(5))
        second = threading.Thread(target=call)
        second.start()
        second.join(0.2)                           # kilit varsa ikinci çağrı bekler
        release.set()
        first.join(5)
        second.join(5)
        self.assertEqual(errors, [])
        self.assertEqual(len(calls), 1)
        self.assertEqual(results, [[PROVIDER], [PROVIDER]])

    def test_real_loader_warns_once_for_broken_config(self):
        self.path.write_text("{bozuk", encoding="utf-8")
        self.path.chmod(0o600)
        loader = cached_providers_loader(self.path)
        with self.assertLogs("aion2_ag_izleyici", "WARNING") as logs:
            for _ in range(5):
                self.assertEqual(loader(), [])
        self.assertEqual(len(logs.records), 1)


if __name__ == "__main__":
    unittest.main()
