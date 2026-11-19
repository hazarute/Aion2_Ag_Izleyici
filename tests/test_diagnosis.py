"""Tanı katmanı testleri: gerçek geçici Database, saf TickView girdileri; ağ yok."""

import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aion2_ag_izleyici import diagnosis
from aion2_ag_izleyici.db import Database
from aion2_ag_izleyici.diagnosis import (CLOSE_AFTER_TICKS, OPEN_AFTER_TICKS, SINKHOLE_IPS,
                                         STALL_RTT_MS, DiagnosisTracker, ProbeView, TickView)

T0 = 1_000_000
STEP = 2000
DISCORD = ("Discord", "gateway.discord.gg")


def probe(name, host, ok=True, rtt=10.0, target_id=None):
    return ProbeView(target_id if target_id is not None else abs(hash(host)) % 10_000,
                     name, host, ok, rtt if ok else None)


def router(ok=True, rtt=1.0):
    return probe("Ev router'ı", "192.168.1.1", ok, rtt, target_id=1)


DNS_OK = (probe("Cloudflare DNS", "1.1.1.1", True, 12.0, 2), probe("Google DNS", "8.8.8.8", True, 15.0, 3))
DNS_DOWN = (probe("Cloudflare DNS", "1.1.1.1", False, None, 2), probe("Google DNS", "8.8.8.8", False, None, 3))


def stalled(rtt=3000.0, ok=True, host=DISCORD[1], name=DISCORD[0]):
    return probe(name, host, ok, rtt if ok else None, target_id=4)


def healthy(host=DISCORD[1], name=DISCORD[0]):
    return probe(name, host, True, 40.0, target_id=4)


class DiagnosisTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Database(Path(self._tmp.name) / "izleyici.db")
        self.addCleanup(self.db.close)
        self.tracker = DiagnosisTracker(self.db)
        self.i = 0

    def ts(self, n=None):
        return T0 + STEP * (self.i if n is None else n)

    def feed(self, *, tcp=(), dns=DNS_OK, rt="ok", resolved=None, warp="connected"):
        """Bir tur besler. rt: 'ok' | 'down' | None (router hedefi yok)."""
        view = TickView(
            ts_ms=self.ts(), warp=warp,
            router=None if rt is None else router(ok=(rt == "ok")),
            tcp=tuple(tcp), dns=tuple(dns), resolved=dict(resolved or {}))
        self.tracker.observe(view)
        self.i += 1
        return view

    def feed_n(self, n, **kw):
        for _ in range(n):
            self.feed(**kw)

    def rows(self, code=None):
        rows = self.db.diagnostics_between(0, 10**13)
        return [r for r in rows if code is None or r["code"] == code]


class ConstantsTest(unittest.TestCase):
    def test_constants(self):
        self.assertEqual((STALL_RTT_MS, OPEN_AFTER_TICKS, CLOSE_AFTER_TICKS),
                         (1000.0, 3, 3))
        self.assertEqual(SINKHOLE_IPS, {"195.175.254.2"})

    def test_views_are_frozen(self):
        with self.assertRaises(Exception):
            probe("a", "1.1.1.1").ok = False
        with self.assertRaises(Exception):
            TickView(1, "connected", None, (), (), {}).ts_ms = 2


class TcpStallTest(DiagnosisTestBase):
    def test_tcp_stall_opens_after_three_ticks_and_closes_after_three_clear_ticks(self):
        self.feed(tcp=[stalled()])
        self.feed(tcp=[stalled(4000.0)])
        self.assertEqual(self.rows(), [])                 # 2 tur: henüz açılmaz
        self.feed(tcp=[stalled(2500.0)], warp="connected")
        [row] = self.rows("tcp_stall_udp_ok")
        self.assertEqual(row["start_ms"], T0)             # takılmanın ilk görüldüğü tur
        self.assertIsNone(row["end_ms"])
        self.assertEqual(row["warp"], "connected")
        self.assertEqual(row["summary"],
                         "TCP bağlantıları takılıyor ama router ve UDP DNS normal "
                         "(WARP durumu: Bağlı).")
        self.assertEqual(row["worst_value"], 4000.0)
        evidence = json.loads(row["evidence"])
        self.assertEqual(set(evidence), {"takili_hedefler", "router_rtt_ms", "udp_dns", "warp",
                                         "en_kotu_rtt_ms"})
        self.assertEqual(evidence["takili_hedefler"],
                         [{"ad": "Discord", "adres": "gateway.discord.gg", "ok": True,
                           "rtt_ms": 2500.0}])           # son durum; en kötü değer ayrıca yazılır
        self.assertEqual(evidence["router_rtt_ms"], 1.0)
        self.assertEqual([d["adres"] for d in evidence["udp_dns"]], ["1.1.1.1", "8.8.8.8"])
        self.assertEqual((evidence["warp"], evidence["en_kotu_rtt_ms"]), ("connected", 4000.0))
        # Düzelme: 3 ardışık temiz tur sonra kapanır; bitiş ilk temiz turdur.
        self.feed(tcp=[healthy()])
        self.feed(tcp=[healthy()])
        self.assertIsNone(self.rows()[0]["end_ms"])
        self.feed(tcp=[healthy()])
        [row] = self.rows()
        self.assertEqual(row["end_ms"], T0 + 3 * STEP)

    def test_clear_counter_resets_if_stall_returns(self):
        self.feed_n(3, tcp=[stalled()])
        self.feed(tcp=[healthy()])
        self.feed(tcp=[healthy()])
        self.feed(tcp=[stalled()])                        # tekrar takıldı: kapanma sayacı sıfırlanır
        self.feed(tcp=[healthy()])
        self.feed(tcp=[healthy()])
        self.assertIsNone(self.rows()[0]["end_ms"])
        self.feed(tcp=[healthy()])
        self.assertIsNotNone(self.rows()[0]["end_ms"])
        self.assertEqual(len(self.rows()), 1)

    def test_failed_probe_counts_as_stalled(self):
        self.feed_n(3, tcp=[stalled(ok=False)])
        [row] = self.rows("tcp_stall_udp_ok")
        self.assertIsNone(row["worst_value"])             # rtt yok
        self.assertEqual(json.loads(row["evidence"])["takili_hedefler"][0]["ok"], False)

    def test_stall_requires_router_ok_and_udp_dns_ok(self):
        for kwargs in ({"rt": "down"}, {"rt": None}, {"dns": DNS_DOWN}, {"dns": ()}):
            with self.subTest(kwargs=kwargs):
                self.setUp()
                self.feed_n(5, tcp=[stalled()], **kwargs)
                self.assertEqual(self.rows("tcp_stall_udp_ok"), [])
        self.setUp()
        self.feed_n(5, tcp=[stalled()], dns=(DNS_DOWN[0], DNS_OK[1]))   # biri yanıtlıyorsa yeter
        self.assertEqual(len(self.rows("tcp_stall_udp_ok")), 1)

    def test_rtt_exactly_1000_counts_as_stalled_999_does_not(self):
        self.feed_n(3, tcp=[stalled(999.9)])
        self.assertEqual(self.rows(), [])
        self.feed_n(3, tcp=[stalled(1000.0)])
        self.assertEqual(len(self.rows("tcp_stall_udp_ok")), 1)

    def test_private_and_game_targets_never_count(self):
        # Özel ağ adresi, kendi adıyla ya da özel adrese çözülen adla gelse de sayılmaz.
        private = probe("Yerel sunucu", "10.0.0.5", True, 5000.0, 7)
        named = probe("Yerel ad", "nas.local", True, 5000.0, 8)
        self.feed_n(6, tcp=[private, named], resolved={"nas.local": "192.168.1.20"})
        self.assertEqual(self.rows(), [])
        # Özel DNS hedefi UDP DNS referansı sayılmaz.
        self.setUp()
        private_dns = (probe("Yerel DNS", "192.168.1.1", True, 3.0, 9),)
        self.feed_n(6, tcp=[stalled()], dns=private_dns)
        self.assertEqual(self.rows(), [])

    def test_flapping_does_not_open(self):
        for _ in range(3):
            self.feed(tcp=[stalled()])
            self.feed(tcp=[stalled()])
            self.feed(tcp=[healthy()])
        self.assertEqual(self.rows(), [])

    def test_targets_missing_from_a_tick_keep_their_consecutive_count(self):
        # Genel hedefler 2 sn hız sınırı yüzünden her turda ölçülmeyebilir.
        self.feed(tcp=[stalled()])
        self.feed(tcp=[])                                 # bu turda ölçülmedi
        self.feed(tcp=[stalled()])
        self.feed(tcp=[])
        self.feed(tcp=[stalled()])
        self.assertEqual(len(self.rows("tcp_stall_udp_ok")), 1)

    def test_recent_reference_results_carry_over_but_expire(self):
        self.feed(tcp=[stalled()])                        # router + DNS bu turda var
        self.feed(tcp=[stalled()], dns=())                # DNS bu turda ölçülmedi: son sonuç geçerli
        self.feed(tcp=[stalled()], dns=())
        self.assertEqual(len(self.rows("tcp_stall_udp_ok")), 1)
        self.setUp()
        self.feed(tcp=[stalled()])
        self.i += 20                                      # 40 sn: eski DNS sonucu bayat
        self.feed(tcp=[stalled()], dns=())
        self.feed(tcp=[stalled()], dns=())
        self.assertEqual(self.rows("tcp_stall_udp_ok"), [])

    def test_removed_target_does_not_keep_incident_open(self):
        self.feed_n(3, tcp=[stalled()])
        self.assertEqual(len(self.rows()), 1)
        self.i += 20                                      # hedef silindi: artık hiç görünmüyor
        self.feed_n(3, tcp=[])
        self.assertIsNotNone(self.rows()[0]["end_ms"])

    def test_router_down_closes_stall_after_three_ticks_and_opens_lan_down(self):
        self.feed_n(3, tcp=[stalled()])
        self.feed_n(2, tcp=[stalled()], rt="down")
        self.assertIsNone(self.rows("tcp_stall_udp_ok")[0]["end_ms"])
        self.feed(tcp=[stalled()], rt="down")
        self.assertIsNotNone(self.rows("tcp_stall_udp_ok")[0]["end_ms"])
        self.assertEqual(len(self.rows("lan_down")), 1)   # aynı turda router konusu açıldı


class DnsSinkholeTest(DiagnosisTestBase):
    SINK = "195.175.254.2"

    def test_dns_sinkhole_opens_and_closes_with_hysteresis(self):
        self.feed(resolved={"gateway.discord.gg": "162.159.135.232"})
        self.assertEqual(self.rows(), [])
        self.feed(resolved={"gateway.discord.gg": self.SINK}, warp="disconnected")
        [row] = self.rows("dns_sinkhole")
        self.assertEqual(row["start_ms"], T0 + STEP)
        self.assertEqual(row["warp"], "disconnected")
        self.assertEqual(json.loads(row["evidence"]),
                         {"hedefler": [{"ad": "gateway.discord.gg", "cozulen_adres": self.SINK}]})
        self.assertIn("gateway.discord.gg", row["summary"])
        self.assertIn(self.SINK, row["summary"])
        self.feed(resolved={"gateway.discord.gg": self.SINK})          # sürüyor: yeni satır yok
        self.assertEqual(len(self.rows()), 1)
        # Normal adrese dönüş: 3 ardışık tur gerekir; tek turluk dönüş kapatmaz.
        self.feed(resolved={"gateway.discord.gg": "162.159.135.232"})
        self.feed(resolved={"gateway.discord.gg": self.SINK})
        self.assertIsNone(self.rows()[0]["end_ms"])
        for _ in range(2):
            self.feed(resolved={"gateway.discord.gg": "162.159.135.232"})
        self.assertIsNone(self.rows()[0]["end_ms"])
        self.feed(resolved={"gateway.discord.gg": "162.159.135.232"})
        [row] = self.rows()
        self.assertEqual(row["end_ms"], T0 + 5 * STEP)                  # temiz dizinin ilk turu

    def test_unresolvable_name_closes_with_hysteresis_and_never_opens(self):
        self.feed_n(5, resolved={"gateway.discord.gg": None})
        self.assertEqual(self.rows(), [])
        self.feed(resolved={"gateway.discord.gg": self.SINK})
        self.feed_n(2, resolved={"gateway.discord.gg": None})
        self.assertIsNone(self.rows()[0]["end_ms"])
        self.feed(resolved={"gateway.discord.gg": None})
        self.assertIsNotNone(self.rows()[0]["end_ms"])

    def test_multiple_names_share_one_open_row_and_evidence_follows(self):
        self.feed(resolved={"a.example": self.SINK})
        self.feed(resolved={"a.example": self.SINK, "b.example": self.SINK})
        [row] = self.rows("dns_sinkhole")
        self.assertEqual([h["ad"] for h in json.loads(row["evidence"])["hedefler"]],
                         ["a.example", "b.example"])
        self.assertIn("a.example", row["summary"])

    def test_ordinary_addresses_never_open(self):
        self.feed_n(5, resolved={"gateway.discord.gg": "162.159.135.232", "x.example": None})
        self.assertEqual(self.rows(), [])


class LanDownTest(DiagnosisTestBase):
    def test_lan_down_opens_after_three_failed_router_ticks(self):
        self.feed_n(2, rt="down")
        self.assertEqual(self.rows(), [])
        self.feed(rt="down", warp="connected")
        [row] = self.rows("lan_down")
        self.assertEqual(row["start_ms"], T0)
        self.assertIsNone(row["worst_value"])
        evidence = json.loads(row["evidence"])
        self.assertEqual(evidence["warp"], "connected")
        self.assertEqual(evidence["son_durum"], {"ok": False, "rtt_ms": None})
        self.assertIn("router", row["summary"].lower())
        self.assertIn("Bağlı", row["summary"])

    def test_lan_down_closes_after_three_ok_ticks(self):
        self.feed_n(3, rt="down")
        self.feed_n(2)
        self.assertIsNone(self.rows()[0]["end_ms"])
        self.feed(rt="down")                              # tekrar yanıtsız: sayaç sıfırlanır
        self.feed_n(2)
        self.assertIsNone(self.rows()[0]["end_ms"])
        self.feed()
        [row] = self.rows()
        self.assertEqual(row["end_ms"], T0 + 6 * STEP)
        self.assertEqual(len(self.rows()), 1)

    def test_flapping_router_does_not_open(self):
        for _ in range(4):
            self.feed_n(2, rt="down")
            self.feed()
        self.assertEqual(self.rows(), [])

    def test_no_router_is_never_evaluated(self):
        self.feed_n(6, rt=None)
        self.assertEqual(self.rows(), [])

    def test_router_removed_while_open_closes_the_row(self):
        self.feed_n(3, rt="down")
        self.i += 20
        self.feed(rt=None)
        self.assertIsNotNone(self.rows("lan_down")[0]["end_ms"])


class RowRulesTest(DiagnosisTestBase):
    def test_one_open_row_per_code_and_worst_value_updates_only_when_worse(self):
        self.feed_n(3, tcp=[stalled(2000.0)])
        with mock.patch.object(self.db, "update_diagnostic",
                               wraps=self.db.update_diagnostic) as upd:
            self.feed(tcp=[stalled(1500.0)])              # daha iyi: yazma yok
            self.feed(tcp=[stalled(2000.0)])              # eşit: yazma yok
            self.assertEqual([c for c in upd.call_args_list if "worst_value" in c.kwargs], [])
            self.feed(tcp=[stalled(2600.0)])
            self.feed(tcp=[stalled(1100.0)])
        [row] = self.rows("tcp_stall_udp_ok")
        self.assertEqual(row["worst_value"], 2600.0)
        self.assertEqual(json.loads(row["evidence"])["en_kotu_rtt_ms"], 2600.0)
        self.assertEqual(json.loads(row["evidence"])["takili_hedefler"][0]["rtt_ms"], 2600.0)
        self.feed_n(10, tcp=[stalled(5000.0)])
        self.assertEqual(len(self.rows("tcp_stall_udp_ok")), 1)       # hâlâ tek satır
        self.assertEqual(self.rows("tcp_stall_udp_ok")[0]["worst_value"], 5000.0)

    def test_evidence_json_is_bounded_and_valid(self):
        many = [probe("Hedef " + "x" * 200 + str(n), f"host{n}.example.com", True, 2000.0 + n, n + 100)
                for n in range(300)]
        big_dns = tuple(probe("DNS " + "y" * 200, f"9.9.{n // 250}.{n % 250}", True, 5.0, n + 1000)
                        for n in range(100))
        self.feed_n(3, tcp=many, dns=big_dns)
        [row] = self.rows("tcp_stall_udp_ok")
        self.assertLessEqual(len(row["evidence"].encode("utf-8")), 4096)
        evidence = json.loads(row["evidence"])
        self.assertTrue(evidence["kisaltildi"])
        self.assertEqual(evidence["warp"], "connected")

    def test_close_all_closes_every_open_row_and_forgets_progress(self):
        self.feed_n(3, tcp=[stalled()])
        self.feed_n(3, rt="down", resolved={"gateway.discord.gg": "195.175.254.2"})
        open_codes = {r["code"] for r in self.rows() if r["end_ms"] is None}
        self.assertEqual(open_codes, {"dns_sinkhole", "lan_down"})
        end = self.ts() + 500
        self.tracker.close_all(end)
        self.assertEqual([r for r in self.rows() if r["end_ms"] is None], [])
        for row in self.rows():
            self.assertGreaterEqual(row["end_ms"], row["start_ms"])
        self.assertEqual(self.rows("dns_sinkhole")[0]["end_ms"], end)
        # Durdur/Başlat sonrası ardışık sayaçlar sıfırdan başlar: tek yeni tur satır açmaz.
        before = len(self.rows())
        self.feed(rt="down")
        self.assertEqual(len(self.rows()), before)
        self.tracker.close_all(self.ts())                  # ikinci çağrı zararsız

    def test_close_all_never_ends_before_start(self):
        self.feed_n(3, rt="down")
        self.tracker.close_all(0)
        self.assertEqual(self.rows("lan_down")[0]["end_ms"], T0)

    def test_close_dangling_after_restart_uses_last_measurement_time(self):
        tid = self.db.upsert_target("tcp", "1.2.3.4", 443, "A", "manual")
        from aion2_ag_izleyici.db import MeasurementRow
        self.feed_n(3, rt="down")                          # tracker'a haber vermeden "çökme"
        self.db.insert_measurements([MeasurementRow(T0 + 9 * STEP, tid, True, 1.0, 0.0, 0.0,
                                                    "connected", "ok")])
        self.assertEqual(self.db.close_dangling_diagnostics(), 1)
        self.assertEqual(self.rows("lan_down")[0]["end_ms"], T0 + 9 * STEP)

    def test_independent_codes_can_be_open_together(self):
        self.feed_n(3, tcp=[stalled()], resolved={"gateway.discord.gg": "195.175.254.2"})
        self.assertEqual({r["code"] for r in self.rows()}, {"tcp_stall_udp_ok", "dns_sinkhole"})

    def test_a_failing_detector_does_not_block_the_others(self):
        with mock.patch.object(self.tracker, "_eval_lan_down", side_effect=RuntimeError("x")), \
                self.assertLogs("aion2_ag_izleyici", level="ERROR"):
            self.feed_n(3, tcp=[stalled()])
        self.assertEqual(len(self.rows("tcp_stall_udp_ok")), 1)


class MainReconnectTrackerTest(DiagnosisTestBase):
    def test_row_is_written_with_exact_fields_and_closes_with_after_grace_rtt(self):
        key = ("172.16.0.2", 5000, "193.202.112.130", 13328)
        self.tracker.main_reconnect_start(key, T0, "connected", "193.202.112.94:13328",
                                          "193.202.112.130:13328", 4461.0, 15)
        [row] = self.rows("main_reconnect")
        self.assertEqual((row["start_ms"], row["end_ms"], row["warp"]), (T0, None, "connected"))
        self.assertEqual(row["summary"], "Ana bağlantı değişti (193.202.112.94:13328 → "
                                         "193.202.112.130:13328); ilk 15 sn değerlendirilmedi.")
        self.assertEqual(row["worst_value"], 4461.0)
        self.tracker.main_reconnect_sample(key, 266.0)
        self.tracker.main_reconnect_sample(key, 25.0)
        self.tracker.main_reconnect_sample(key, None)
        self.tracker.main_reconnect_end(key, T0 + 16_000, 24.5)
        [row] = self.rows("main_reconnect")
        self.assertEqual(row["end_ms"], T0 + 16_000)
        self.assertEqual(row["worst_value"], 4461.0)
        self.assertEqual(json.loads(row["evidence"]),
                         {"onceki": "193.202.112.94:13328", "yeni": "193.202.112.130:13328",
                          "ilk_rtt_ms": 4461.0, "grace_icinde_en_yuksek_rtt_ms": 4461.0,
                          "grace_satir_sayisi": 4, "grace_sonrasi_ilk_rtt_ms": 24.5})
        self.assertAlmostEqual(row["duration_s"], 16.0)

    def test_highest_rtt_is_not_necessarily_the_first(self):
        key = ("a", 1, "b", 2)
        self.tracker.main_reconnect_start(key, T0, "connected", None, "b:2", 100.0, 15)
        self.tracker.main_reconnect_sample(key, 900.0)
        self.tracker.main_reconnect_sample(key, 300.0)
        self.tracker.main_reconnect_end(key, T0 + 15_000, None)
        [row] = self.rows("main_reconnect")
        evidence = json.loads(row["evidence"])
        self.assertEqual((row["worst_value"], evidence["grace_icinde_en_yuksek_rtt_ms"],
                          evidence["ilk_rtt_ms"], evidence["grace_sonrasi_ilk_rtt_ms"],
                          evidence["onceki"]), (900.0, 900.0, 100.0, None, None))
        self.assertIn("(yok → b:2)", row["summary"])

    def test_new_reconnect_closes_the_previous_open_row_so_only_one_is_open(self):
        first, second = ("a", 1, "b", 2), ("a", 3, "c", 2)
        self.tracker.main_reconnect_start(first, T0, "connected", None, "b:2", 10.0, 15)
        self.tracker.main_reconnect_start(second, T0 + 4000, "connected", "b:2", "c:2", 20.0, 15)
        rows = self.rows("main_reconnect")
        self.assertEqual(sorted((r["start_ms"], r["end_ms"]) for r in rows),
                         [(T0, T0 + 4000), (T0 + 4000, None)])
        # Eski anahtara ait geç gelen çağrılar yeni satırı bozmaz.
        self.tracker.main_reconnect_sample(first, 9999.0)
        self.tracker.main_reconnect_end(first, T0 + 5000, 1.0)
        open_row = [r for r in self.rows("main_reconnect") if r["end_ms"] is None]
        self.assertEqual(len(open_row), 1)
        self.assertEqual(json.loads(open_row[0]["evidence"])["grace_satir_sayisi"], 1)

    def test_close_all_closes_open_main_reconnect_row(self):
        key = ("a", 1, "b", 2)
        self.tracker.main_reconnect_start(key, T0, "connected", None, "b:2", 10.0, 15)
        self.tracker.close_all(T0 + 7000)
        self.assertEqual(self.rows("main_reconnect")[0]["end_ms"], T0 + 7000)
        self.tracker.main_reconnect_end(key, T0 + 9000, 5.0)           # artık yok sayılır
        self.assertEqual(self.rows("main_reconnect")[0]["end_ms"], T0 + 7000)


class TrackerPurityTest(unittest.TestCase):
    def test_tracker_never_touches_network(self):
        source = Path(diagnosis.__file__).read_text(encoding="utf-8")
        imported = set(re.findall(r"^\s*(?:from|import)\s+([A-Za-z_][\w.]*)", source, re.M))
        forbidden = {"socket", "subprocess", "ssl", "urllib", "http", "asyncio", "select",
                     "selectors", "ftplib", "smtplib", "telnetlib", "xmlrpc", "requests",
                     "os", "shutil", "ctypes", "multiprocessing"}
        self.assertEqual({m.split(".")[0] for m in imported} & forbidden, set(), imported)
        self.assertNotIn("probes", imported)
        self.assertNotIn(".probes", source)
        for needle in ("socket.", "subprocess", "getaddrinfo", "os.system", "Popen"):
            self.assertNotIn(needle, source)


if __name__ == "__main__":
    unittest.main()
