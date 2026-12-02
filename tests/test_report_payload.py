import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

from aion2_ag_izleyici import report_payload as rp
from aion2_ag_izleyici.db import Database, MeasurementRow
from aion2_ag_izleyici.thresholds import LAYER_THRESHOLDS
from aion2_ag_izleyici.report_payload import (
    DEFAULT_TOKEN_LIMIT, IPV4_RE, IPV6_RE, Masker, build_payload, estimate_tokens, find_leaks, fit_payload, is_quiet)

HOUR = 497_222 * 3_600_000          # tam saat başı (epoch)
END = HOUR + 3_600_000
MAIN_IP = "193.202.112.94"
SIDE_IP = "45.10.20.30"
GATEWAY_IP = "192.168.1.1"
DISCORD_HOST = "gateway.discord.gg"


def _all_strings(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _all_strings(k)
            yield from _all_strings(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            yield from _all_strings(v)
    elif isinstance(obj, str):
        yield obj


def _host_sample(ts, **kw):
    base = dict(ts_ms=ts, iface="enp5s0", cpu_psi=1.0, mem_psi=0.0, io_psi=0.0, rx_bps=1.0,
                tx_bps=1.0, rx_err=0, rx_drop=0, tx_err=0, tx_drop=0, game_cpu_pct=10.0,
                game_state="S", gpu_util_pct=10.0, gpu_temp_c=60.0, gpu_clock_mhz=1000.0,
                disk_busy_pct=5.0)
    base.update(kw)
    return NS(**base)


class PayloadTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Database(Path(self._tmp.name) / "izleyici.db")
        self.addCleanup(self.db.close)
        self.main = self.db.upsert_target("game", MAIN_IP, 13328, "Oyun ana bağlantısı", "auto")
        self.side = self.db.upsert_target("game", SIDE_IP, 7777, "Oyun bağlantısı", "auto")
        self.router = self.db.upsert_target("icmp", GATEWAY_IP, None, "Ev router'ı", "default")
        self.discord = self.db.upsert_target("tcp", DISCORD_HOST, 443, "Discord", "default")

    def meas(self, ts, target, **kw):
        base = dict(ts_ms=ts, target_id=target, ok=True, rtt_ms=10.0, jitter_ms=1.0,
                    loss_pct=0.0, warp="disconnected", tier="ok")
        base.update(kw)
        return MeasurementRow(**base)


class PayloadStatsTest(PayloadTestBase):
    def test_payload_shape_and_stats(self):
        # ana bağlantı: 1..100 ms, saniyede bir; sarı (>=80) 21 örnek, kırmızı (>=150) yok
        self.db.insert_measurements(
            [self.meas(HOUR + 10_000 + i * 1000, self.main, rtt_ms=float(i + 1))
             for i in range(100)])
        self.db.insert_host_sample(_host_sample(HOUR + 20_000, cpu_psi=25.0))
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual(set(payload), {
            "saat", "oyun_acik_dk", "warp", "uyku", "ozet", "anlar", "tek_satir_anlar",
            "toplam_an", "ana_baglanti_degisimi", "yan_sicramalar", "internet_tek_hedef",
            "genel_durum", "genel_durum_kurali", "son_24_saat", "sinirlar", "paket_kaydi"})
        latency = payload["ozet"]["main"]["latency_ms"]
        self.assertEqual(latency, {"ortanca": 50.5, "p95": 95.0, "en_kotu": 100.0,
                                   "sari_yuzde": 21.0, "kirmizi_yuzde": 0.0, "ornek": 100})
        self.assertEqual(payload["ozet"]["host"]["cpu_psi"]["sari_yuzde"], 100.0)
        # eşiği olmayan yeni ölçümler: yalnız dağılım, sarı/kırmızı yüzdesi yok
        self.assertEqual(payload["ozet"]["host"]["game_cpu_pct"],
                         {"ortanca": 10.0, "p95": 10.0, "en_kotu": 10.0, "ornek": 1})
        for metric, value in (("gpu_util_pct", 10.0), ("gpu_clock_mhz", 1000.0),
                              ("rx_bps", 1.0), ("tx_bps", 1.0)):
            self.assertEqual(payload["ozet"]["host"][metric]["ortanca"], value)
        self.assertEqual(payload["sinirlar"]["main"]["latency_ms"], [80, 150])
        self.assertEqual(payload["sinirlar"]["paket"]["sessizlik_ms"], [1500, 3000])
        self.assertTrue(payload["saat"].startswith("20"))

    def test_summary_has_disk_busy_pct_but_not_io_psi(self):
        # io_psi ölçülüp kaydedilir ama rapor içeriğine girmez; yerine disk meşguliyeti girer.
        self.db.insert_host_sample(_host_sample(HOUR + 20_000, io_psi=90.0, disk_busy_pct=96.0))
        self.db.insert_host_sample(_host_sample(HOUR + 30_000, io_psi=90.0, disk_busy_pct=10.0))
        payload = build_payload(self.db, HOUR, END)
        host = payload["ozet"]["host"]
        self.assertNotIn("io_psi", host)
        self.assertEqual(host["disk_busy_pct"]["en_kotu"], 96.0)
        self.assertEqual(host["disk_busy_pct"]["kirmizi_yuzde"], 50.0)
        self.assertEqual(payload["sinirlar"]["host"]["disk_busy_pct"], [80, 95])
        self.assertNotIn("io_psi", json.dumps(payload))

    def test_main_socket_flow_reaches_summary_and_windows_but_side_socket_does_not(self):
        from aion2_ag_izleyici.db import GameFlowRow
        self.db.insert_game_flow([
            GameFlowRow(HOUR + 10_000, self.main, 1, 1, 8000.0, 4000.0, 20, 11.0, 90_000.0),
            GameFlowRow(HOUR + 12_000, self.main, 2, 2, 12000.0, 6000.0, 40, 13.0, 110_000.0),
            GameFlowRow(HOUR + 10_000, self.side, 1, 1, 999_999.0, 999_999.0, 9999, 99.0, 1.0)])
        alert = self.db.open_alert("main", "latency_ms", "ana", "red", HOUR + 11_000, 200.0, 150.0)
        self.db.close_alert(alert, HOUR + 15_000)
        payload = build_payload(self.db, HOUR, END)
        akis = payload["ozet"]["akis"]
        self.assertEqual(set(akis), {"in_bps", "out_bps", "lastsnd_ms", "minrtt_ms",
                                     "delivery_bps"})
        self.assertEqual(akis["in_bps"], {"ortanca": 10000.0, "p95": 12000.0, "en_kotu": 12000.0,
                                          "ornek": 2})
        self.assertEqual(akis["lastsnd_ms"]["en_kotu"], 40.0)
        self.assertEqual(payload["son_24_saat"]["katman_ortancalari"]["akis"]["minrtt_ms"], 12.0)
        slices = [s for s in payload["anlar"][0]["pencere"] if "akis" in s]
        self.assertTrue(slices)
        self.assertEqual([s["akis"]["in_bps"] for s in slices], [8000.0, 12000.0])
        self.assertNotIn("999999", json.dumps(payload))

    def test_samples_outside_hour_are_not_counted_in_summary(self):
        self.db.insert_measurements([
            self.meas(HOUR - 30_000, self.main, rtt_ms=500.0),
            self.meas(HOUR + 5000, self.main, rtt_ms=20.0),
            self.meas(END + 30_000, self.main, rtt_ms=500.0)])
        latency = build_payload(self.db, HOUR, END)["ozet"]["main"]["latency_ms"]
        self.assertEqual((latency["ornek"], latency["en_kotu"]), (1, 20.0))

    def test_idle_main_samples_skip_quality_but_keep_silence(self):
        self.db.insert_measurements([
            self.meas(HOUR + 1000, self.main, rtt_ms=900.0, idle=True, lastrcv_ms=4000),
            self.meas(HOUR + 2000, self.main, rtt_ms=20.0, lastrcv_ms=100)])
        ozet = build_payload(self.db, HOUR, END)["ozet"]["main"]
        self.assertEqual(ozet["latency_ms"]["ornek"], 1)
        self.assertEqual((ozet["silence_ms"]["ornek"], ozet["silence_ms"]["kirmizi_yuzde"]),
                         (2, 50.0))

    def test_main_grace_rows_are_left_out_of_main_series(self):
        # yeni ana soketin geçiş süresi (kademe "unknown"): sessizlik/gecikme özete girmez
        self.db.insert_measurements([
            self.meas(HOUR + 1000, self.main, rtt_ms=900.0, lastrcv_ms=2600, tier="unknown"),
            self.meas(HOUR + 2000, self.main, rtt_ms=20.0, lastrcv_ms=100)])
        ozet = build_payload(self.db, HOUR, END)["ozet"]["main"]
        self.assertEqual((ozet["latency_ms"]["ornek"], ozet["latency_ms"]["en_kotu"]), (1, 20.0))
        self.assertEqual((ozet["silence_ms"]["ornek"], ozet["silence_ms"]["en_kotu"]), (1, 100.0))

    def test_main_grace_rows_stay_out_of_windows_and_day_medians(self):
        self.db.insert_measurements(
            [self.meas(HOUR + 600_000 + i * 1000, self.main, rtt_ms=900.0, lastrcv_ms=2600,
                       tier="unknown") for i in range(10)]
            + [self.meas(HOUR + 615_000, self.main, rtt_ms=20.0, lastrcv_ms=100)])
        alert = self.db.open_alert("main", "latency_ms", "ana", "red", HOUR + 605_000, 200.0, 150.0)
        self.db.close_alert(alert, HOUR + 606_000)
        payload = build_payload(self.db, HOUR, END)
        day = payload["son_24_saat"]["katman_ortancalari"]["main"]
        self.assertEqual((day["latency_ms"], day["silence_ms"]), (20.0, 100.0))
        mains = [s["main"] for s in payload["anlar"][0]["pencere"] if "main" in s]
        self.assertEqual(mains, [{"silence_ms": 100.0, "latency_ms": 20.0, "jitter_ms": 1.0,
                                  "loss_pct": 0.0}])

    def test_warp_changes_and_game_minutes(self):
        self.db.insert_measurements([
            self.meas(HOUR + 60_000, self.main, warp="disconnected"),
            self.meas(HOUR + 120_000, self.main, warp="connected"),
            self.meas(HOUR + 125_000, self.main, warp="connected"),
            self.meas(HOUR + 120_500, self.router, warp="connected")])
        self.db.insert_host_sample(_host_sample(HOUR + 300_000, game_state="S"))
        self.db.insert_host_sample(_host_sample(HOUR + 310_000, game_state=None))
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual(payload["warp"]["baslangic"], "disconnected")
        self.assertEqual(payload["warp"]["durum"], "connected")
        self.assertEqual(len(payload["warp"]["degisimler"]), 1)
        self.assertEqual(payload["warp"]["degisimler"][0]["durum"], "connected")
        self.assertEqual(payload["oyun_acik_dk"], 3)        # dakika 1, 2 ve 5

    def test_nic_errors_per_minute_use_sample_spacing(self):
        self.db.insert_host_sample(_host_sample(HOUR + 10_000))
        self.db.insert_host_sample(_host_sample(HOUR + 20_000, rx_err=2, tx_drop=1))
        nic = build_payload(self.db, HOUR, END)["ozet"]["nic"]["errors_per_min"]
        self.assertEqual((nic["en_kotu"], nic["ornek"]), (18.0, 2))   # 3 hata / 10 sn


class MomentsTest(PayloadTestBase):
    def _alert(self, layer, level, start_s, dur_s, metric="latency_ms", key="ana", worst=100.0):
        alert = self.db.open_alert(layer, metric, key, level, HOUR + start_s * 1000, worst, 80.0)
        self.db.close_alert(alert, HOUR + (start_s + dur_s) * 1000)
        return alert

    def test_moments_ordering_and_top5_windows(self):
        self._alert("main", "yellow", 100, 500)            # en uzun ama sarı
        self._alert("main", "red", 700, 10, metric="loss_pct", worst=20.0)
        self._alert("main", "red", 800, 100, metric="silence_ms", worst=4000.0)
        for i in range(5):
            self._alert("host", "yellow", 1000 + i * 100, 20 + i, metric="cpu_psi",
                        key="bilgisayar")
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual(payload["toplam_an"], 8)
        ids = [m["an_id"] for m in payload["anlar"]]
        self.assertEqual(ids, ["a1", "a2", "a3", "a4", "a5"])
        first, second, third = payload["anlar"][:3]
        self.assertEqual((first["metrik"], first["seviye"], first["sure_sn"]),
                         ("silence_ms", "kirmizi", 100))
        self.assertEqual((second["metrik"], second["sure_sn"]), ("loss_pct", 10))
        self.assertEqual((third["metrik"], third["seviye"], third["sure_sn"]),
                         ("latency_ms", "sari", 500))
        for moment in payload["anlar"]:
            self.assertEqual(len(moment["pencere"]), 12)
            self.assertEqual(moment["paket"], "yok")
            self.assertIn("yol_takibi", moment)
            self.assertEqual(moment["kaynak"], "uyari")
        self.assertEqual(len(payload["tek_satir_anlar"]), 3)
        self.assertTrue(payload["tek_satir_anlar"][0].startswith("a6 uyari host"))
        self.assertFalse(is_quiet(payload))

    def test_events_and_diagnostics_are_moments(self):
        ev = self.db.open_event(self.router, "latency_ms", "red", HOUR + 5000, 40.0, 20.0, "yavaş")
        self.db.close_event(ev, HOUR + 15_000)
        diag = self.db.open_diagnostic("lan_down", HOUR + 60_000, "connected", "Ev ağı kesildi",
                                       {"router_rtt_ms": None}, None)
        self.db.close_diagnostic(diag, HOUR + 90_000)
        payload = build_payload(self.db, HOUR, END)
        by_source = {m["kaynak"]: m for m in payload["anlar"]}
        self.assertEqual(by_source["olay"]["katman"], "router")
        self.assertEqual(by_source["olay"]["hedef"], "router")
        self.assertEqual(by_source["olay"]["en_kotu"], 40.0)
        self.assertEqual(by_source["tani"]["metrik"], "lan_down")
        self.assertEqual(by_source["tani"]["kanit"], {"router_rtt_ms": None})

    def test_open_alert_duration_runs_to_hour_end(self):
        self.db.open_alert("main", "latency_ms", "ana", "red", END - 120_000, 200.0, 150.0)
        [moment] = build_payload(self.db, HOUR, END)["anlar"]
        self.assertEqual(moment["sure_sn"], 120)

    def test_window_buckets_10s(self):
        start = HOUR + 600_000
        self.db.open_alert("main", "latency_ms", "ana", "red", start, 200.0, 150.0)
        rows = []
        for offset in range(-60, 60):
            rtt = 100.0 + offset if offset < 0 else 300.0 + offset
            rows.append(self.meas(start + offset * 1000, self.main, rtt_ms=rtt))
        self.db.insert_measurements(rows)
        [moment] = build_payload(self.db, HOUR, END)["anlar"]
        window = moment["pencere"]
        self.assertEqual([s["t"] for s in window], list(range(-60, 60, 10)))
        # -60..-51 sn: değerler 40..49 -> ortanca 44.5; +0..+9 sn: 300..309 -> 304.5
        self.assertEqual(window[0]["main"]["latency_ms"], 44.5)
        self.assertEqual(window[6]["main"]["latency_ms"], 304.5)
        self.assertEqual(window[11]["main"]["latency_ms"], 354.5)

    def test_truncated_trace_with_reach_history_is_analysed_as_total_loss(self):
        start = HOUR + 600_000
        self.db.open_alert("main", "latency_ms", "ana", "red", start, 200.0, 150.0)
        full = [NS(hop=1, addr=GATEWAY_IP, rtt_ms=1.0, loss_pct=0.0),
                NS(hop=2, addr="203.0.113.9", rtt_ms=9.0, loss_pct=0.0)]
        for i in range(3):
            self.db.insert_route_trace(HOUR - 3_600_000 + i * 1000, "frankfurt", "198.51.100.7",
                                       "connected", "periodic", True, full)
        cut = full + [NS(hop=3, addr=None, rtt_ms=None, loss_pct=100.0)]
        self.db.insert_route_trace(start + 30_000, "frankfurt", "198.51.100.7", "connected",
                                   "alert", False, cut)
        [moment] = build_payload(self.db, HOUR, END)["anlar"]
        trace = moment["yol_takibi"]
        self.assertEqual((trace["ulasti"], trace["ilk_kotu_durak"], trace["kayip_yuzde"]),
                         (False, 3, 100.0))

    def test_route_trace_and_packet_summary_attach_to_nearest_moment(self):
        start = HOUR + 600_000
        self.db.open_alert("main", "latency_ms", "ana", "red", start, 200.0, 150.0)
        hops = [NS(hop=1, addr=GATEWAY_IP, rtt_ms=1.0, loss_pct=0.0),
                NS(hop=2, addr="100.64.3.1", rtt_ms=2.0, loss_pct=0.0),
                NS(hop=3, addr="203.0.113.9", rtt_ms=30.0, loss_pct=50.0),
                NS(hop=4, addr="203.0.113.10", rtt_ms=40.0, loss_pct=50.0)]
        self.db.insert_route_trace(start + 30_000, "frankfurt", "198.51.100.7", "connected",
                                   "alert", True, hops)
        self.db.insert_route_trace(start + 3_000_000, "turkiye", "198.51.100.8", "connected",
                                   "periodic", True, hops[:1])
        self.db.insert_pcap_snapshot(None, start - 30_000, start + 30_000, "x.pcap", "partial",
                                     {"paket": 120, "yeniden_gonderim": 3})
        payload = build_payload(self.db, HOUR, END)
        [moment] = payload["anlar"]
        trace = moment["yol_takibi"]
        self.assertEqual((trace["hedef"], trace["tetik"], trace["ilk_kotu_durak"]),
                         ("frankfurt", "alert", 3))
        self.assertEqual([h["n"] for h in trace["kotu_duraklar"]], [3, 4])
        self.assertEqual(moment["paket"], {"durum": "kismi",
                                           "istatistik": {"paket": 120, "yeniden_gonderim": 3}})
        self.assertEqual(payload["paket_kaydi"], "kurulu")

    def test_missing_pcap_says_yok(self):
        self.db.open_alert("main", "latency_ms", "ana", "red", HOUR + 1000, 200.0, 150.0)
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual(payload["anlar"][0]["paket"], "yok")
        self.assertEqual(payload["paket_kaydi"], "yok")
        self.assertEqual(build_payload(self.db, HOUR, END, pcap_installed=True)["paket_kaydi"],
                         "kurulu")
        # kayıt satırı var ama boş (none): an için yine "yok"
        self.db.insert_pcap_snapshot(None, HOUR, HOUR + 5000, "", "none", {})
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual(payload["anlar"][0]["paket"], "yok")
        self.assertEqual(payload["paket_kaydi"], "yok")      # "none" satırı kayıt sayılmaz

    def test_previous_reports_summaries_capped_at_six(self):
        for i in range(8):
            start = HOUR - (i + 1) * 3_600_000
            rid = self.db.create_report(start, "pending", {"x": 1})
            self.db.complete_report(rid, "groq", "m", {"genel_durum": "iyi", "ozet": f"özet {i}"},
                                    "iyi", f"özet {i}")
        failed = self.db.create_report(HOUR - 3_600_000 * 20, "pending", None)
        self.db.fail_report(failed, "x")
        previous = build_payload(self.db, HOUR, END)["son_24_saat"]["onceki_raporlar"]
        self.assertEqual(len(previous), 6)
        self.assertEqual(previous[-1]["ozet"], "özet 0")     # en yeni sonda
        self.assertEqual(previous[-1]["genel_durum"], "iyi")


class NoLeakTest(PayloadTestBase):
    def test_payload_contains_no_ip_addresses(self):
        start = HOUR + 600_000
        ipv6 = "2001:db8:85a3::8a2e:370:7334"
        custom_host = "oyun.ornek.internal"          # bilinen bir alan adı uzantısı değil
        self.db.upsert_target("tcp", custom_host, 443, "Özel", "manual")
        self.db.open_alert("main", "latency_ms", "ana", "red", start, 200.0, 150.0,
                           target_id=self.main, detail=f"{MAIN_IP}:13328 yavaş")
        ev = self.db.open_event(self.main, "connection", "info", start + 1000, None, None,
                                f"Oyun ana bağlantısı kapandı: {MAIN_IP}:13328 ve {ipv6} "
                                f"({DISCORD_HOST}, {custom_host}) /home/hazars/.local/share/x.db")
        self.db.close_event(ev, start + 5000)
        diag = self.db.open_diagnostic(
            "main_reconnect", start + 2000, "connected",
            f"Ana bağlantı değişti ({MAIN_IP}:13328 → {SIDE_IP}:7777); ilk 30 sn değerlendirilmedi.",
            {"onceki": f"{MAIN_IP}:13328", "yeni": f"{SIDE_IP}:7777",
             "hedefler": [{"ad": DISCORD_HOST, "cozulen_adres": "203.0.113.77"}], "v6": ipv6},
            12.0)
        self.db.close_diagnostic(diag, start + 9000)
        diag = self.db.open_diagnostic(
            "lan_down", start + 3000, "connected",
            f"Ev ağı kesildi ({MAIN_IP}:13328 → {SIDE_IP}:7777, {ipv6}, {DISCORD_HOST}).",
            {"onceki": f"{MAIN_IP}:13328", "yeni": f"{SIDE_IP}:7777",
             "hedefler": [{"ad": DISCORD_HOST, "cozulen_adres": "203.0.113.77"}], "v6": ipv6},
            12.0)
        self.db.close_diagnostic(diag, start + 9000)
        ev = self.db.open_event(self.main, "latency_ms", "red", start + 1500, 300.0, 80.0,
                                f"Gecikme: {MAIN_IP}:13328 ve {ipv6} "
                                f"({DISCORD_HOST}, {custom_host}) /home/hazars/.local/share/x.db")
        self.db.close_event(ev, start + 5000)
        hops = [NS(hop=1, addr="10.0.0.1", rtt_ms=1.0, loss_pct=60.0),
                NS(hop=2, addr="100.64.3.1", rtt_ms=2.0, loss_pct=60.0),
                NS(hop=3, addr="198.51.100.20", rtt_ms=60.0, loss_pct=60.0),
                NS(hop=4, addr="2001:db8::5", rtt_ms=61.0, loss_pct=60.0)]
        self.db.insert_route_trace(start, "frankfurt", "198.51.100.7", "connected", "alert",
                                   True, hops)
        self.db.insert_pcap_snapshot(None, start - 1000, start + 1000, "/home/hazars/x.pcap",
                                     "full", {"karsi": f"{SIDE_IP}:7777", "yol": "/home/hazars/x"})
        self.db.insert_measurements([self.meas(start, self.main), self.meas(start, self.discord)])
        rid = self.db.create_report(HOUR - 3_600_000, "pending", None)
        self.db.complete_report(rid, "groq", "m",
                                {"genel_durum": "iyi", "ozet": f"{MAIN_IP} sorunluydu"}, "iyi", "x")

        payload = build_payload(self.db, HOUR, END, pcap_installed=True)
        text = json.dumps(payload, ensure_ascii=False)
        self.assertEqual(payload["ana_baglanti_degisimi"], 1)
        self.assertIn("lan_down", text)
        self.assertEqual(IPV4_RE.findall(text), [])
        self.assertEqual(IPV6_RE.findall(text), [])
        for target in self.db.list_targets(include_disabled=True):
            self.assertNotIn(target["host"], text)
        for needle in (DISCORD_HOST, "/home/", "hazars", "203.0.113.77", "198.51.100"):
            self.assertNotIn(needle, text)
        self.assertIn("ana_sunucu_A", text)
        self.assertIn("durak_1_ev", text)
        self.assertIn("durak_2_saglayici", text)
        fitted = json.dumps(fit_payload(payload, limit=400), ensure_ascii=False)
        self.assertEqual(IPV4_RE.findall(fitted) + IPV6_RE.findall(fitted), [])
        hosts = [t["host"] for t in self.db.list_targets(include_disabled=True)]
        self.assertEqual(find_leaks(payload, hosts), [])
        self.assertEqual(find_leaks(fit_payload(payload, limit=400), hosts), [])
        self.assertEqual(find_leaks(fit_payload(payload, limit=1500), hosts), [])

    def test_truncated_detail_never_leaves_address_fragments(self):
        start = HOUR + 600_000
        custom_host = "oyun.ornek.internal"
        self.db.upsert_target("tcp", custom_host, 443, "Özel", "manual")
        details = [("y" * 152) + f" {MAIN_IP}:13328 sonra",
                   ("y" * 150) + f" {DISCORD_HOST} sonra",
                   ("y" * 148) + f" {custom_host} sonra",
                   ("y" * 150) + " 2001:db8:85a3::8a2e:370:7334 sonra",
                   ("y" * 140) + " /home/hazars/.local/share/x sonra"]
        for i, detail in enumerate(details):
            ev = self.db.open_event(self.main, "connection", "red", start + i * 1000, None, None,
                                    detail)            # bilgi seviyesi an olmaz; kırmızı olay
            self.db.close_event(ev, start + i * 1000 + 500)
        payload = build_payload(self.db, HOUR, END)
        texts = [m["ayrinti"] for m in payload["anlar"]]
        self.assertEqual(len(texts), 5)
        text = json.dumps(payload, ensure_ascii=False)
        for fragment in ("193.", "202.", "gateway", "discord", "oyun.", "ornek", "2001", "8a2e",
                         "/home", "hazars"):
            self.assertNotIn(fragment, text)
        for detail_text in texts:
            self.assertLessEqual(len(detail_text), 160)
        self.assertEqual(find_leaks(payload, [DISCORD_HOST, custom_host, MAIN_IP]), [])


class MaskerTest(unittest.TestCase):
    def test_masker_consistent_labels(self):
        masker = Masker()
        a = masker.label("193.202.112.94", "ana_sunucu")
        self.assertEqual(a, "ana_sunucu_A")
        self.assertEqual(masker.label("193.202.112.94", "yan_sunucu"), a)    # aynı ip, aynı etiket
        self.assertEqual(masker.label("45.10.20.30", "ana_sunucu"), "ana_sunucu_B")
        self.assertEqual(masker.label("192.168.1.1", "durak"), "durak_1_ev")
        self.assertEqual(masker.label("100.64.9.9", "durak"), "durak_2_saglayici")
        self.assertEqual(masker.label("8.8.4.4", "durak"), "durak_3")
        self.assertEqual(masker.label("8.8.4.4", "durak"), "durak_3")
        self.assertEqual(masker.label("not-an-ip", "durak"), "[adres]")

    def test_scrub_replaces_known_and_unknown_addresses(self):
        masker = Masker(hostnames=["gateway.discord.gg", "tr.example.test"])
        known = masker.label("193.202.112.94", "ana_sunucu")
        text = ("193.202.112.94:13328 → 10.1.2.3:99; v6 fe80::1%eth0 ve [2001:db8::1]:443; "
                "saat 14:00:00; GATEWAY.discord.gg:443 /home/hazars/a b ~/x/y root tr.example.test")
        out = masker.scrub(text)
        self.assertIn(f"{known} → [adres]; v6 [adres] ve [[adres]]:443", out)
        self.assertIn("saat 14:00:00", out)
        self.assertIn("[ad]:443 [yol] b [yol]", out)
        self.assertNotIn("discord", out.lower())
        self.assertEqual(IPV4_RE.findall(out) + IPV6_RE.findall(out), [])

    def test_scrub_obj_walks_nested_structures_and_keys(self):
        masker = Masker()
        out = masker.scrub_obj({"1.2.3.4": ["a 5.6.7.8", {"k": "/home/x/y"}, 3, None]})
        self.assertEqual(out, {"[adres]": ["a [adres]", {"k": "[yol]"}, 3, None]})

    def test_ipv6_after_colon_or_letters_is_masked(self):
        masker = Masker()
        for text in ("v6:2001:db8::1", "addr:fe80::1%eth0", "abc2001:db8::1", "ip=2001:db8::1."):
            out = masker.scrub(text)
            self.assertEqual(IPV6_RE.findall(out), [], out)
            self.assertNotIn("2001", out)
            self.assertNotIn("fe80", out)
        self.assertEqual(masker.scrub("v6:2001:db8::1"), "v[adres]")
        self.assertEqual(IPV6_RE.findall("a:2001:db8::1 b"), ["a:2001:db8::1"])

    def test_full_form_ipv6_after_hex_prefix_is_masked_whole(self):
        masker = Masker()
        cases = {
            "src:2001:0db8:85a3:0000:0000:8a2e:0370:7334": "sr[adres]",
            "v6:2001:db8:85a3:0:0:8a2e:370:7334": "v[adres]",
            "c:1:2:3:4:5:6:7:8": "[adres]",
            "ip 2001:0db8:85a3:0000:0000:8a2e:0370:7334 son": "ip [adres] son",
        }
        for text, expected in cases.items():
            out = masker.scrub(text)
            self.assertEqual(out, expected, text)
            self.assertEqual(find_leaks({"a": out}), [])
        self.assertNotIn("7334", masker.scrub("src:2001:0db8:85a3:0000:0000:8a2e:0370:7334"))
        self.assertNotIn(":8", masker.scrub("c:1:2:3:4:5:6:7:8"))
        # saat ve MAC dizgeleri olduğu gibi kalır
        keep = "12:30:45.123 aa:bb:cc:dd:ee:ff 14:00:00"
        self.assertEqual(masker.scrub(keep), keep)

    def test_scrub_is_linear_on_long_pathological_runs(self):
        masker = Masker()
        for text in ("1." * 5000 + "::", "1:" * 5000 + "1", "a::" * 3000, "1." * 5000 + "com",
                     " ".join(["abc.def.ghij"] * 2000)):
            started = time.monotonic()
            masker.scrub(text)
            IPV6_RE.findall(text)
            # 2 sn: yük altında sapmaya pay; doğrusal olmayan eski hata 8000 karakterde ~15 sn sürüyordu
            self.assertLess(time.monotonic() - started, 2.0, text[:12])

    def test_ipv4_mapped_ipv6_is_masked_whole(self):
        masker = Masker()
        label = masker.label("193.202.112.94", "ana_sunucu")
        out = masker.scrub("x ::ffff:193.202.112.94 y ::ffff:10.9.8.7:80 z")
        self.assertEqual(out, f"x {label} y [adres]:80 z")
        for octet in ("193", "202", "112", "94", "10.9"):
            self.assertNotIn(octet, out.replace(label, ""))
        self.assertEqual(len(IPV6_RE.findall("::ffff:193.202.112.94")), 1)

    def test_time_and_mac_strings_are_not_ipv6(self):
        for text in ("2026-11-20T14:00:00+03:00", "aa:bb:cc:dd:ee:ff", "12:30"):
            self.assertEqual(IPV6_RE.findall(text), [], text)
        for text in ("2001:db8::1", "::1", "fe80::1%eth0", "1:2:3:4:5:6:7:8", "2001:db8:85a3::8a2e"):
            self.assertEqual(len(IPV6_RE.findall(text)), 1, text)


class FindLeaksTest(unittest.TestCase):
    def test_clean_payload_returns_empty(self):
        clean = {"saat": "2026-11-20T14:00:00+03:00", "a": ["ana_sunucu_A", "[adres]", "[ad]"]}
        self.assertEqual(find_leaks(clean, ["gateway.discord.gg", ""]), [])

    def test_reports_addresses_hosts_and_home_paths(self):
        payload = {"x": "gelen 193.202.112.94:13328", "y": ["fe80::1", "GATEWAY.Discord.gg"],
                   "z": {"yol": "/home/hazars/x.db", "k": "/root/a"}, "t": "14:00:00"}
        leaks = find_leaks(payload, ["gateway.discord.gg", "yok.example"])
        self.assertEqual(leaks, ["193.202.112.94", "fe80::1", "gateway.discord.gg", "/home/",
                                 "/root/"])

    def test_detects_ipv6_after_colon_and_mapped_ipv4(self):
        self.assertTrue(find_leaks({"a": "v6:2001:db8::1"}))
        self.assertTrue(find_leaks({"a": "::ffff:193.202.112.94"}))

    def test_known_strings_match_on_word_boundaries_case_insensitively(self):
        for text in ("x gateway.discord.gg y", "GATEWAY.DISCORD.GG:443", "(gateway.discord.gg)",
                     "ana-gateway.discord.gg"):
            self.assertEqual(find_leaks({"a": text}, ["gateway.discord.gg"]),
                             ["gateway.discord.gg"], text)
        for text in ("oyunlar", "boyun", "oyun_x", "1oyun"):
            self.assertEqual(find_leaks({"a": text}, ["oyun"]), [], text)
        self.assertEqual(find_leaks({"a": "Özel Sunucum burada"}, ["özel sunucum"]),
                         ["özel sunucum"])
        self.assertEqual(find_leaks({"a": "a (evdeki-nas) b"}, ["evdeki-nas"]), ["evdeki-nas"])
        self.assertEqual(find_leaks({"a": "xgateway.discord.gg"}, ["gateway.discord.gg"]), [])

    def test_ip_in_free_text_is_still_caught_with_known_hosts_given(self):
        self.assertEqual(find_leaks({"a": "bağlandı 193.202.112.94 evet"}, ["193.202.112.94"]),
                         ["193.202.112.94"])

    def test_deduplicates_and_accepts_any_iterable(self):
        payload = {"a": "1.2.3.4 ve 1.2.3.4", "b": "srv.test"}
        self.assertEqual(find_leaks(payload, iter(["srv.test"])), ["1.2.3.4", "srv.test"])


class FitPayloadTest(PayloadTestBase):
    def _busy_payload(self):
        for i in range(25):
            alert = self.db.open_alert("host", "cpu_psi", "bilgisayar", "red",
                                       HOUR + 60_000 + i * 60_000, 60.0, 50.0,
                                       detail="x" * 150)
            self.db.close_alert(alert, HOUR + 90_000 + i * 60_000)
        rows = []
        for i in range(3500):
            rows.append(self.meas(HOUR + i * 1000, self.main, rtt_ms=float(20 + i % 40)))
            rows.append(self.meas(HOUR + i * 1000, self.router, rtt_ms=float(2 + i % 9)))
        self.db.insert_measurements(rows)
        for i in range(0, 3500, 10):
            self.db.insert_host_sample(_host_sample(HOUR + i * 1000, cpu_psi=float(i % 70)))
        return build_payload(self.db, HOUR, END)

    def test_fit_payload_under_limit(self):
        payload = self._busy_payload()
        original = json.dumps(payload, sort_keys=True)
        self.assertGreater(estimate_tokens(payload), DEFAULT_TOKEN_LIMIT)
        fitted = fit_payload(payload)
        self.assertLessEqual(estimate_tokens(fitted), DEFAULT_TOKEN_LIMIT)
        self.assertEqual(json.dumps(payload, sort_keys=True), original)    # girdi değişmez
        self.assertEqual(fitted["saat"], payload["saat"])
        self.assertIn("ozet", fitted)
        self.assertTrue(fitted["tek_satir_anlar"])
        for limit in (3000, 1500, 600):
            small = fit_payload(payload, limit=limit)
            self.assertLessEqual(estimate_tokens(small), limit)

    def test_fit_payload_accepts_already_short_payload(self):
        payload = self._busy_payload()
        short = fit_payload(payload, limit=1500)
        self.assertTrue(short["kisaltildi"])
        self.assertNotIn("anlar", short)
        frozen = json.dumps(short, sort_keys=True)
        for limit in (1000, 500):
            smaller = fit_payload(short, limit=limit)        # istisna atmaz
            self.assertLessEqual(estimate_tokens(smaller), limit)
            self.assertTrue(smaller["kisaltildi"])
        self.assertEqual(json.dumps(short, sort_keys=True), frozen)   # girdi değişmez

    def test_fit_payload_returns_unchanged_copy_when_small(self):
        self.db.open_alert("main", "latency_ms", "ana", "red", HOUR + 1000, 200.0, 150.0)
        payload = build_payload(self.db, HOUR, END)
        fitted = fit_payload(payload)
        self.assertEqual(fitted, payload)
        self.assertIsNot(fitted, payload)

    def test_fit_order_demotes_windows_then_trims_then_summarises(self):
        payload = self._busy_payload()
        windowed = lambda p: len(p["anlar"])
        # 1) pencereli an sayısı 5'ten aşağı iner; fazlası tek satıra gider
        step1 = fit_payload(payload, limit=estimate_tokens(payload) - 1)
        self.assertLess(windowed(step1), windowed(payload))
        self.assertEqual(windowed(step1) + len(step1["tek_satir_anlar"]), payload["toplam_an"])
        self.assertEqual(len(step1["anlar"][0]["pencere"]), 12)
        # 2) tek pencereli ana inildiğinde pencere ±30 sn'ye iner
        one_window = dict(payload, anlar=payload["anlar"][:1],
                          tek_satir_anlar=[rp._line(m) for m in payload["anlar"][1:]]
                          + payload["tek_satir_anlar"])
        limit = estimate_tokens(one_window) - 1
        step2 = fit_payload(payload, limit=limit)
        self.assertEqual(len(step2["anlar"]), 1)
        self.assertEqual([s["t"] for s in step2["anlar"][0]["pencere"]],
                         [-30, -20, -10, 0, 10, 20])
        # 3) yalnız özet + tek satırlar
        tiny = fit_payload(payload, limit=700)
        self.assertTrue(tiny["kisaltildi"])
        self.assertEqual(set(tiny), {"saat", "oyun_acik_dk", "kisaltildi", "ozet",
                                     "tek_satir_anlar", "yan_sicramalar", "genel_durum",
                                     "genel_durum_kurali", "uyku", "ana_baglanti_degisimi",
                                     "toplam_an"})
        for key in ("yan_sicramalar", "genel_durum", "genel_durum_kurali", "uyku",
                    "ana_baglanti_degisimi"):
            self.assertEqual(tiny[key], payload[key])


class InternetSingleTargetTest(PayloadTestBase):
    """Yalnız tek internet hedefinde görülen sıçramalar (diğerleri normalken) anlardan çıkar."""

    ALERT_S = 600

    def setUp(self):
        super().setUp()
        self.google = self.db.upsert_target("dns", "8.8.8.8", None,
                                            "İnternet referansı (Google DNS)", "default")
        self.cloudflare = self.db.upsert_target("dns", "1.1.1.1", None,
                                                "İnternet referansı (Cloudflare DNS)", "default")

    def _alert(self, level="red", metric="latency_ms", worst=1175.0, dur_s=2,
               name="İnternet referansı (Google DNS)"):
        alert = self.db.open_alert("internet", metric, name, level, HOUR + self.ALERT_S * 1000,
                                   worst, 150.0)
        self.db.close_alert(alert, HOUR + (self.ALERT_S + dur_s) * 1000)

    def _rows(self, target, from_s, to_s, **kw):
        self.db.insert_measurements(
            [self.meas(HOUR + t * 1000, target, **kw) for t in range(from_s, to_s, 2)])

    def test_single_target_spike_is_summarised_and_does_not_change_status(self):
        self._rows(self.cloudflare, 580, 620, rtt_ms=12.0)
        self._rows(self.discord, 580, 620, rtt_ms=11.0)
        self._alert()
        self._alert(level="red", metric="jitter_ms", worst=266.0, dur_s=20)
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual(payload["anlar"], [])
        self.assertEqual(payload["toplam_an"], 0)
        self.assertEqual(payload["genel_durum"], "iyi")
        single = payload["internet_tek_hedef"]
        self.assertEqual(single["diger_hedefler_normal"], 2)
        self.assertEqual(single["metrikler"], {"jitter_ms": 1, "latency_ms": 1})
        self.assertEqual(single["en_kotu_gecikme_ms"], 1175.0)
        self.assertEqual(len(single["hedefler"]), 1)
        self.assertTrue(single["hedefler"][0].startswith("internet_"))
        self.assertEqual(find_leaks(payload, ["8.8.8.8", "1.1.1.1", DISCORD_HOST]), [])
        self.assertNotIn("_target_id", json.dumps(payload))

    def test_spike_on_several_targets_stays_a_moment(self):
        self._rows(self.cloudflare, 580, 620, rtt_ms=12.0)
        self._rows(self.discord, 596, 604, rtt_ms=300.0)       # yellow eşiği aşıldı
        self._alert()
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual(len(payload["anlar"]), 1)
        self.assertEqual(payload["anlar"][0]["diger_hedefler"], "etkilendi")
        self.assertEqual(payload["internet_tek_hedef"]["diger_hedefler_normal"], 0)
        self.assertEqual(payload["genel_durum"], "dikkat")

    def test_loss_on_another_target_counts_as_affected(self):
        self._rows(self.cloudflare, 580, 596, rtt_ms=12.0)
        self._rows(self.cloudflare, 596, 604, rtt_ms=12.0, loss_pct=50.0)
        self._alert()
        self.assertEqual(build_payload(self.db, HOUR, END)["anlar"][0]["diger_hedefler"],
                         "etkilendi")

    def test_other_targets_unmeasured_is_olcum_yok_and_kept(self):
        self._rows(self.cloudflare, 100, 200, rtt_ms=12.0)       # pencere dışında
        self._alert()
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual(payload["anlar"][0]["diger_hedefler"], "olcum_yok")

    def test_window_margin_is_five_seconds(self):
        # diğer hedefin kötü ölçümü bitişten 5 sn sonra: pencerede; 7 sn sonra: dışında
        self._rows(self.cloudflare, 590, 600, rtt_ms=12.0)
        self.db.insert_measurements([self.meas(HOUR + (self.ALERT_S + 2 + 5) * 1000,
                                               self.cloudflare, rtt_ms=300.0)])
        self._alert()
        self.assertEqual(build_payload(self.db, HOUR, END)["anlar"][0]["diger_hedefler"],
                         "etkilendi")

    def test_window_margin_excludes_seven_seconds_after_end(self):
        self._rows(self.cloudflare, 590, 600, rtt_ms=12.0)
        self.db.insert_measurements([self.meas(HOUR + (self.ALERT_S + 2 + 7) * 1000,
                                               self.cloudflare, rtt_ms=300.0)])
        self._alert()
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual(payload["anlar"], [])
        self.assertEqual(payload["internet_tek_hedef"]["diger_hedefler_normal"], 1)

    def test_alert_with_target_id_is_resolved_by_id(self):
        self._rows(self.cloudflare, 580, 620, rtt_ms=12.0)
        alert = self.db.open_alert("internet", "latency_ms", "başka bir ad", "red",
                                   HOUR + self.ALERT_S * 1000, 900.0, 150.0,
                                   target_id=self.google)
        self.db.close_alert(alert, HOUR + (self.ALERT_S + 2) * 1000)
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual(payload["anlar"], [])
        self.assertEqual(payload["internet_tek_hedef"]["diger_hedefler_normal"], 1)

    def test_event_sourced_internet_moment_is_split_too(self):
        self._rows(self.cloudflare, 580, 620, rtt_ms=12.0)
        event = self.db.open_event(self.google, "latency_ms", "red", HOUR + self.ALERT_S * 1000,
                                   900.0, 150.0, "sıçrama")
        self.db.close_event(event, HOUR + (self.ALERT_S + 2) * 1000)
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual(payload["anlar"], [])
        self.assertEqual(payload["internet_tek_hedef"]["diger_hedefler_normal"], 1)

    def test_persistently_high_other_target_does_not_count_as_affected(self):
        # Google saatlerdir ~180 ms: kendi normali yüksek; Discord'un tekil sıçraması tek hedeftir
        self._rows(self.google, -3 * 3600, 900, rtt_ms=180.0)
        self._rows(self.cloudflare, 580, 620, rtt_ms=12.0)
        self._alert(name="Discord", worst=1010.0)
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual([a for a in payload["anlar"] if a["katman"] == "internet"], [])
        self.assertEqual(payload["internet_tek_hedef"]["diger_hedefler_normal"], 1)

    def test_intermittently_lossy_other_target_does_not_count_as_affected(self):
        # Google son saatlerde aralıklı %10 kayıplı (çoğu örnek 0): Discord'un tekil sıçraması tek
        # hedeftir; eski mutlak kural ve 24 saat ortancası bunu "etkilendi" sayardı
        rows = [self.meas(HOUR + t * 1000, self.google, rtt_ms=20.0,
                          loss_pct=10.0 if (t // 2) % 5 == 0 else 0.0)
                for t in range(-3 * 3600, 900, 2)]
        self.db.insert_measurements(rows)
        self._rows(self.cloudflare, 580, 620, rtt_ms=12.0)
        self._alert(name="Discord", worst=1021.0)
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual([a for a in payload["anlar"] if a["katman"] == "internet"], [])
        self.assertEqual(payload["internet_tek_hedef"]["diger_hedefler_normal"], 1)

    def test_loss_baseline_is_capped_after_a_bad_day(self):
        # Discord dün saatlerce %100 kayıplıydı (95. yüzdelik 100); şimdi yine tamamen kopuk:
        # tavan olmadan 100 - 100 < 1 olur ve ortak kesinti "tek hedef" sanılırdı
        self.db.insert_measurements(
            [self.meas(HOUR + t * 1000, self.discord, ok=False, rtt_ms=None, loss_pct=100.0)
             for t in range(-6 * 3600, 900, 2)])
        self._rows(self.cloudflare, 580, 620, rtt_ms=12.0)
        self._alert(name="İnternet referansı (Cloudflare DNS)", worst=900.0)
        self.assertEqual(build_payload(self.db, HOUR, END)["anlar"][0]["diger_hedefler"],
                         "etkilendi")

    def test_shared_jitter_without_latency_spike_stays_a_moment(self):
        # üç hedefte aynı anda titreme ~40 ms, gecikme < 60 ms, kayıp 0: ortak bozulmadır
        self._rows(self.cloudflare, -3 * 3600, 0, rtt_ms=12.0, jitter_ms=1.0)
        self._rows(self.cloudflare, 580, 620, rtt_ms=40.0, jitter_ms=40.0)
        self._rows(self.discord, 580, 620, rtt_ms=40.0, jitter_ms=40.0)
        self._alert(level="yellow", metric="jitter_ms", worst=40.0)
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual(payload["anlar"][0]["diger_hedefler"], "etkilendi")
        self.assertEqual(payload["internet_tek_hedef"]["diger_hedefler_normal"], 0)

    def _jittery_after_spike(self, spike_s, from_s, to_s):
        """Diğer hedef 2 sn arayla ölçülür; `spike_s`'de tek gecikme sıçraması olur ve titreme,
        sıçramanın kendisi dahil son 10 ölçümden hesaplandığı için 10 örnek boyunca yüksek kalır."""
        self.db.insert_measurements([
            self.meas(HOUR + t * 1000, self.cloudflare,
                      rtt_ms=900.0 if t == spike_s else 12.0,
                      jitter_ms=180.0 if spike_s <= t < spike_s + 20 else 1.0)
            for t in range(from_s, to_s, 2)])

    def test_stale_jitter_from_one_latency_spike_does_not_count(self):
        # diğer hedefte pencereden ~10 sn önce tek gecikme sıçraması: titremesi yüksek ama
        # gecikmesi sakin değil, titreme yolu bunu saymaz
        self._rows(self.cloudflare, -3 * 3600, 0, rtt_ms=12.0, jitter_ms=1.0)
        self._jittery_after_spike(585, 571, 621)
        self._alert(level="yellow", metric="jitter_ms", worst=40.0)
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual(payload["anlar"], [])
        self.assertEqual(payload["internet_tek_hedef"]["diger_hedefler_normal"], 1)

    def test_failed_pings_between_spike_and_jitter_keep_the_spike_in_view(self):
        # sıçramadan sonra başarısız denemeler (gecikme boş) olsa da titreme son 10 BAŞARILI
        # gecikmeden hesaplanır; sıçrama hâlâ o 10 içindedir ve titreme bayat sayılır
        self._rows(self.cloudflare, -3 * 3600, 0, rtt_ms=12.0, jitter_ms=1.0)
        rows = []
        for t in range(571, 621, 2):
            if 587 <= t < 595:
                rows.append(self.meas(HOUR + t * 1000, self.cloudflare, ok=False, rtt_ms=None,
                                      jitter_ms=None))
            else:
                rows.append(self.meas(HOUR + t * 1000, self.cloudflare,
                                      rtt_ms=900.0 if t == 585 else 12.0,
                                      jitter_ms=180.0 if 585 <= t < 613 else 1.0))
        self.db.insert_measurements(rows)
        self._alert(level="yellow", metric="jitter_ms", worst=40.0)
        self.assertEqual(build_payload(self.db, HOUR, END)["anlar"], [])

    def test_long_jitter_moment_needs_more_than_one_spike_elsewhere(self):
        self._rows(self.cloudflare, -3 * 3600, 0, rtt_ms=12.0, jitter_ms=1.0)
        self._jittery_after_spike(801, 571, 1521)
        self._alert(level="yellow", metric="jitter_ms", worst=40.0, dur_s=912)
        self.assertEqual(build_payload(self.db, HOUR, END)["anlar"], [])

    def test_jitter_only_on_this_target_is_single(self):
        self._rows(self.cloudflare, 580, 620, rtt_ms=12.0, jitter_ms=1.0)
        self._alert(level="yellow", metric="jitter_ms", worst=40.0)
        self.assertEqual(build_payload(self.db, HOUR, END)["anlar"], [])

    def test_other_targets_jitter_is_ignored_for_latency_moments(self):
        # diğer hedefin titremesi eski bir tek sıçramadan kalmış olabilir: gecikme anını etkilemez
        self._rows(self.cloudflare, 580, 620, rtt_ms=12.0, jitter_ms=45.0)
        self._alert()
        self.assertEqual(build_payload(self.db, HOUR, END)["anlar"], [])

    def test_persistently_jittery_other_target_does_not_count(self):
        self._rows(self.cloudflare, -3 * 3600, 900, rtt_ms=40.0, jitter_ms=45.0)
        self._alert(level="yellow", metric="jitter_ms", worst=40.0)
        self.assertEqual(build_payload(self.db, HOUR, END)["anlar"], [])

    def test_single_noise_sample_in_a_long_window_is_not_enough(self):
        self._rows(self.cloudflare, -3 * 3600, 0, rtt_ms=12.0)
        self._rows(self.cloudflare, 580, 900, rtt_ms=12.0)
        self.db.insert_measurements([self.meas(HOUR + 701_000, self.cloudflare, rtt_ms=300.0)])
        self._alert(dur_s=259)
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual(payload["anlar"], [])
        self.assertEqual(payload["internet_tek_hedef"]["diger_hedefler_normal"], 1)

    def test_single_bad_sample_in_a_short_window_still_counts(self):
        # kısa anda (2 sn ± 5 sn, ~6 örnek) tek kötü örnek ortak bir anlık kopmayı gösterir
        self._rows(self.cloudflare, 580, 620, rtt_ms=12.0)
        self.db.insert_measurements([self.meas(HOUR + 601_000, self.cloudflare, rtt_ms=300.0)])
        self._alert()
        self.assertEqual(build_payload(self.db, HOUR, END)["anlar"][0]["diger_hedefler"],
                         "etkilendi")

    def test_long_shared_outage_is_not_normalised_away(self):
        # 24 saatlik normal düşük; iki hedef de 20 dk birlikte kötü: an kalır
        self._rows(self.cloudflare, -3 * 3600, 0, rtt_ms=12.0)
        self._rows(self.cloudflare, 0, 1800, rtt_ms=300.0)
        self._alert(dur_s=1200)
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual(payload["anlar"][0]["diger_hedefler"], "etkilendi")

    def test_manual_internet_target_is_not_a_reference(self):
        manual = self.db.upsert_target("dns", "9.9.9.9", None, "Quad9", "manual")
        self.db.insert_measurements([self.meas(HOUR + t * 1000, manual, rtt_ms=500.0)
                                     for t in range(590, 610, 2)])
        self._rows(self.cloudflare, 580, 620, rtt_ms=12.0)
        self._alert()
        self.assertEqual(build_payload(self.db, HOUR, END)["anlar"], [])

    def test_single_line_form_carries_other_targets_state(self):
        self._rows(self.discord, 596, 604, rtt_ms=300.0)
        self._alert()
        moment = dict(build_payload(self.db, HOUR, END)["anlar"][0])
        self.assertTrue(rp._line(moment).endswith(" diger_hedef=etkilendi"))

    def test_short_form_keeps_non_empty_single_target_summary(self):
        self._rows(self.cloudflare, 580, 620, rtt_ms=12.0)
        self._alert()
        payload = build_payload(self.db, HOUR, END)
        tiny = fit_payload(payload, limit=400)
        self.assertEqual(tiny["internet_tek_hedef"], payload["internet_tek_hedef"])


class SideBurstTest(PayloadTestBase):
    """Ana bağlantı etkilenmeden olan yan sunucu sıçramaları tek özette toplanır (2a)."""

    EVENT_S = 600           # olayın saat içindeki başlangıcı (sn)

    def _side_event(self, start_s=EVENT_S, dur_s=3, metric="latency_ms", worst=200.0,
                    target=None, level="red"):
        event = self.db.open_event(target or self.side, metric, level, HOUR + start_s * 1000,
                                   worst, 80.0, "sıçrama")
        self.db.close_event(event, HOUR + (start_s + dur_s) * 1000)

    def _main_rows(self, from_s, to_s, **kw):
        self.db.insert_measurements(
            [self.meas(HOUR + t * 1000, self.main, **kw) for t in range(from_s, to_s)])

    def _payload(self):
        return build_payload(self.db, HOUR, END)

    def test_healthy_main_removes_side_moment_and_counts_it(self):
        self._main_rows(540, 660, rtt_ms=20.0, lastrcv_ms=100)
        self._side_event(worst=250.0)
        self._side_event(start_s=900, metric="jitter_ms", worst=90.0)     # ana ölçüm yok: kalır
        self._main_rows(890, 920, rtt_ms=20.0, lastrcv_ms=100)
        payload = self._payload()
        self.assertEqual(payload["anlar"], [])
        self.assertEqual(payload["tek_satir_anlar"], [])
        self.assertEqual(payload["toplam_an"], 0)
        self.assertEqual(payload["yan_sicramalar"], {
            "ana_etkilenmedi": 2, "ana_olcum_yok": 0, "gecis_sirasinda": 0, "hedef_sayisi": 1,
            "metrikler": {"jitter_ms": 1, "latency_ms": 1}, "en_kotu_gecikme_ms": 250.0,
            "aciklama": rp.SIDE_NOTE})

    def test_empty_side_summary_is_still_written(self):
        payload = self._payload()
        self.assertEqual(payload["yan_sicramalar"], {
            "ana_etkilenmedi": 0, "ana_olcum_yok": 0, "gecis_sirasinda": 0, "hedef_sayisi": 0,
            "metrikler": {}, "en_kotu_gecikme_ms": None, "aciklama": rp.SIDE_NOTE})

    def test_side_note_explains_both_counts(self):
        self.assertEqual(rp.SIDE_NOTE, (
            "Secondary connections carry little data, so their latency measurement can spike on "
            "its own. In 'ana_etkilenmedi' spikes the main game connection was healthy at the "
            "same time; in 'ana_olcum_yok' spikes the main connection was not measured (e.g. "
            "while the game was starting), so their effect is unknown."))

    def test_two_side_targets_are_counted_separately(self):
        other = self.db.upsert_target("game", "45.10.20.31", 7778, "Oyun bağlantısı 2", "auto")
        self._main_rows(540, 960, rtt_ms=20.0, lastrcv_ms=100)
        self._side_event()
        self._side_event(start_s=800, target=other)
        summary = self._payload()["yan_sicramalar"]
        self.assertEqual((summary["ana_etkilenmedi"], summary["hedef_sayisi"]), (2, 2))

    def test_main_latency_at_yellow_threshold_keeps_moment_as_affected(self):
        self._main_rows(540, 660, rtt_ms=20.0, lastrcv_ms=100)
        self._main_rows(601, 602, rtt_ms=80.0, lastrcv_ms=100)      # tam eşik: etkilendi
        self._side_event()
        payload = self._payload()
        [moment] = payload["anlar"]
        self.assertEqual((moment["katman"], moment["ana_baglanti"]), ("yan", "etkilendi"))
        self.assertEqual(payload["yan_sicramalar"]["ana_etkilenmedi"], 0)

    def test_main_latency_just_below_threshold_still_counts_as_healthy(self):
        self._main_rows(540, 660, rtt_ms=79.9, lastrcv_ms=100)
        self._side_event()
        payload = self._payload()
        self.assertEqual(payload["anlar"], [])
        self.assertEqual(payload["yan_sicramalar"]["ana_etkilenmedi"], 1)

    def test_main_silence_limit_is_the_red_threshold(self):
        # sarı eşik (1500) ve altı etkilemez; 2999 etkilemez, kırmızı eşik 3000 etkiler
        self.assertEqual(LAYER_THRESHOLDS[("main", "silence_ms")], (1500, 3000))
        for silence, expected in ((1500, "etkilenmedi"), (2999, "etkilenmedi"),
                                  (3000, "etkilendi")):
            with self.subTest(silence=silence):
                self.db.conn.execute("DELETE FROM measurements")
                self.db.conn.execute("DELETE FROM events")
                self.db.conn.commit()
                self._main_rows(540, 660, rtt_ms=20.0, lastrcv_ms=100)
                self._main_rows(603, 604, rtt_ms=20.0, lastrcv_ms=silence)
                self._side_event()
                payload = self._payload()
                if expected == "etkilenmedi":
                    self.assertEqual(payload["anlar"], [])
                    self.assertEqual(payload["yan_sicramalar"]["ana_etkilenmedi"], 1)
                else:
                    self.assertEqual(payload["anlar"][0]["ana_baglanti"], "etkilendi")

    def test_window_is_five_seconds_before_start_and_after_end(self):
        # olay 600-603 sn: pencere 595..608 sn (uçlar dahil)
        for spike_s, expected in ((594, "etkilenmedi"), (595, "etkilendi"),
                                  (608, "etkilendi"), (609, "etkilenmedi")):
            with self.subTest(spike_s=spike_s):
                self.db.conn.execute("DELETE FROM measurements")
                self.db.conn.execute("DELETE FROM events")
                self.db.conn.commit()
                self._main_rows(540, 660, rtt_ms=20.0, lastrcv_ms=100)
                self._main_rows(spike_s, spike_s + 1, rtt_ms=300.0, lastrcv_ms=100)
                self._side_event()
                payload = self._payload()
                if expected == "etkilenmedi":
                    self.assertEqual(payload["anlar"], [])
                else:
                    self.assertEqual(payload["anlar"][0]["ana_baglanti"], "etkilendi")

    def test_side_spike_during_main_switch_is_counted_not_kept(self):
        # ana soket geçiş süresinde (kademe "unknown"): ana ölçüm sayılmaz ama an da kalmaz
        self._main_rows(595, 615, rtt_ms=20.0, lastrcv_ms=2600, tier="unknown")
        self._side_event()
        payload = self._payload()
        self.assertEqual(payload["anlar"], [])
        self.assertEqual(payload["toplam_an"], 0)
        self.assertEqual(payload["yan_sicramalar"]["gecis_sirasinda"], 1)
        self.assertEqual(payload["yan_sicramalar"]["ana_etkilenmedi"], 0)

    def test_switch_with_real_main_degradation_stays_affected(self):
        self._main_rows(595, 600, rtt_ms=20.0, lastrcv_ms=100, tier="unknown")
        self._main_rows(600, 615, rtt_ms=300.0, lastrcv_ms=100)
        self._side_event()
        payload = self._payload()
        self.assertEqual(payload["anlar"][0]["ana_baglanti"], "etkilendi")
        self.assertEqual(payload["yan_sicramalar"]["gecis_sirasinda"], 0)

    def test_missing_main_measurement_is_counted_not_kept(self):
        self._side_event()
        payload = self._payload()
        self.assertEqual(payload["anlar"], [])
        self.assertEqual(payload["yan_sicramalar"]["ana_olcum_yok"], 1)
        self.assertEqual(payload["yan_sicramalar"]["ana_etkilenmedi"], 0)

    def test_idle_main_samples_do_not_count_as_a_measurement(self):
        self._main_rows(540, 660, rtt_ms=20.0, lastrcv_ms=100, idle=True)
        self._side_event()
        payload = self._payload()
        self.assertEqual(payload["anlar"], [])
        self.assertEqual(payload["yan_sicramalar"]["ana_olcum_yok"], 1)

    def test_side_moments_without_main_measurement_are_counted(self):
        for i in range(3):                                     # ana ölçüm yok
            self._side_event(start_s=100 + i * 100, worst=200.0 + i)
        self._main_rows(1995, 2010, rtt_ms=300.0, lastrcv_ms=100)
        self._side_event(start_s=2000)                         # ana etkilendi: kalır
        payload = self._payload()
        [moment] = payload["anlar"]
        self.assertEqual((moment["katman"], moment["ana_baglanti"]), ("yan", "etkilendi"))
        self.assertEqual(payload["tek_satir_anlar"], [])
        self.assertEqual(payload["toplam_an"], 1)
        summary = payload["yan_sicramalar"]
        self.assertEqual(summary["ana_olcum_yok"], 3)
        self.assertEqual(summary["ana_etkilenmedi"], 0)
        self.assertEqual(summary["metrikler"], {"latency_ms": 3})
        self.assertEqual(summary["hedef_sayisi"], 1)
        self.assertEqual(summary["en_kotu_gecikme_ms"], 202.0)
        text = json.dumps(payload["anlar"] + payload["tek_satir_anlar"], ensure_ascii=False)
        self.assertNotIn("olcum_yok", text)

    def test_single_line_form_carries_main_state(self):
        self._main_rows(0, 1000, rtt_ms=300.0, lastrcv_ms=100)
        for i in range(7):
            self._side_event(start_s=100 + i * 100)
        payload = self._payload()
        self.assertEqual(len(payload["anlar"]), 5)
        self.assertEqual(len(payload["tek_satir_anlar"]), 2)
        self.assertTrue(all(line.endswith(" ana=etkilendi") for line in payload["tek_satir_anlar"]))
        self.assertEqual(rp._line({"an_id": "a9", "kaynak": "uyari", "katman": "main",
                                   "metrik": "latency_ms", "seviye": "kirmizi",
                                   "baslangic": "2026-01-01T10:00:00+03:00", "sure_sn": 3,
                                   "en_kotu": None}),
                         "a9 uyari main latency_ms kirmizi 10:00:00 3sn")

    def test_filtering_precedes_the_cut_and_ids_stay_consecutive(self):
        self._main_rows(0, 3600, rtt_ms=20.0, lastrcv_ms=100)
        for i in range(40):                                    # hepsi süzülür
            self._side_event(start_s=100 + i * 60, dur_s=2)
        self._main_rows(3000, 3001, rtt_ms=300.0, lastrcv_ms=100)
        self._side_event(start_s=3000, dur_s=2)                # etkilendi, kalır
        alert = self.db.open_alert("router", "latency_ms", "Ev router'ı", "red",
                                   HOUR + 200_000, 50.0, 20.0)
        self.db.close_alert(alert, HOUR + 210_000)
        payload = self._payload()
        self.assertEqual(payload["toplam_an"], 2)
        self.assertEqual(payload["yan_sicramalar"]["ana_etkilenmedi"], 40)
        self.assertEqual([m["an_id"] for m in payload["anlar"]], ["a1", "a2"])
        self.assertEqual(payload["tek_satir_anlar"], [])

    def test_more_than_max_moments_after_filtering_is_still_cut(self):
        self._main_rows(0, 1000, rtt_ms=300.0, lastrcv_ms=100)      # ana etkilendi: anlar kalır
        for i in range(rp.MAX_MOMENTS + 5):
            self._side_event(start_s=10 + i * 20, dur_s=2)
        payload = self._payload()
        self.assertEqual(payload["toplam_an"], rp.MAX_MOMENTS + 5)
        ids = [m["an_id"] for m in payload["anlar"]] + [
            line.split()[0] for line in payload["tek_satir_anlar"]]
        self.assertEqual(ids, [f"a{i}" for i in range(1, rp.MAX_MOMENTS + 1)])

    def test_no_private_keys_leak_and_payload_is_clean(self):
        self._main_rows(540, 960, rtt_ms=20.0, lastrcv_ms=100)
        self._side_event()
        self._side_event(start_s=800)
        self._main_rows(800, 801, rtt_ms=300.0, lastrcv_ms=100)
        payload = self._payload()

        def keys(obj):
            if isinstance(obj, dict):
                for k, v in obj.items():
                    yield k
                    yield from keys(v)
            elif isinstance(obj, list):
                for v in obj:
                    yield from keys(v)

        self.assertEqual([k for k in keys(payload) if str(k).startswith("_")], [])
        self.assertEqual(find_leaks(payload, [MAIN_IP, SIDE_IP, GATEWAY_IP, DISCORD_HOST]), [])

    def test_fit_payload_short_form_keeps_side_summary_and_status(self):
        self._main_rows(540, 660, rtt_ms=20.0, lastrcv_ms=100)
        self._side_event()
        for i in range(25):
            alert = self.db.open_alert("host", "cpu_psi", "bilgisayar", "red",
                                       HOUR + 1000_000 + i * 60_000, 60.0, 50.0, detail="x" * 150)
            self.db.close_alert(alert, HOUR + 1030_000 + i * 60_000)
        payload = self._payload()
        short = fit_payload(payload, limit=1500)
        self.assertTrue(short["kisaltildi"])
        for key in ("yan_sicramalar", "genel_durum", "genel_durum_kurali"):
            self.assertEqual(short[key], payload[key])
        again = fit_payload(short, limit=1200)         # saklanmış kısa içerik daha da kısalır
        for key in ("yan_sicramalar", "genel_durum", "genel_durum_kurali"):
            self.assertEqual(again[key], payload[key])


class OverallStatusTest(PayloadTestBase):
    """Genel durum uygulamanın kuralıyla belirlenir (2b)."""

    def _alert(self, layer, level, dur_s, metric="latency_ms", key="Ev router'ı", start_s=100):
        alert = self.db.open_alert(layer, metric, key, level, HOUR + start_s * 1000, 50.0, 20.0)
        self.db.close_alert(alert, HOUR + (start_s + dur_s) * 1000)

    def _status(self):
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual(payload["genel_durum_kurali"], rp._STATUS_RULE)
        return payload["genel_durum"]

    def test_constants_are_named(self):
        self.assertEqual((rp.STATUS_DURATION_S, rp.STATUS_RED_COUNT), (60, 5))

    def test_quiet_hour_is_good(self):
        self.assertEqual(self._status(), "iyi")

    def test_red_duration_boundary(self):
        self._alert("router", "red", 59)
        self.assertEqual(self._status(), "dikkat")
        self._alert("main", "red", 1, metric="loss_pct", key="ana", start_s=500)   # toplam 60 sn
        self.assertEqual(self._status(), "kotu")

    def test_single_red_of_exactly_sixty_seconds_is_bad(self):
        self._alert("router", "red", 60)
        self.assertEqual(self._status(), "kotu")

    def test_red_count_boundary(self):
        for i in range(4):
            self._alert("internet", "red", 1, key="Discord", start_s=100 + i * 100)
        self.assertEqual(self._status(), "dikkat")
        self._alert("internet", "red", 1, key="Discord", start_s=900)
        self.assertEqual(self._status(), "kotu")

    def test_yellow_duration_boundary(self):
        self._alert("main", "yellow", 59, key="ana")
        self.assertEqual(self._status(), "iyi")
        self._alert("router", "yellow", 1, start_s=500)
        self.assertEqual(self._status(), "dikkat")

    def test_single_yellow_below_a_minute_is_good(self):
        self._alert("router", "yellow", 30)
        self.assertEqual(self._status(), "iyi")

    def test_host_only_red_never_makes_it_bad(self):
        # ana bağlantı bozulmadıkça bilgisayar kırmızısı ne "kotu" ne "dikkat" yapar
        for i in range(6):
            self._alert("host", "red", 300, metric="cpu_psi", key="bilgisayar", start_s=100 + i * 400)
        self.assertEqual(self._status(), "iyi")

    def test_host_red_alone_keeps_status_good(self):
        # tek an: 12 sn disk kırmızısı, ana bağlantı aynı anda sağlıklı ölçülüyor
        self.db.insert_measurements([self.meas(HOUR + t * 1000, self.main, rtt_ms=20.0,
                                               lastrcv_ms=100) for t in range(0, 1200)])
        self._alert("host", "red", 12, metric="disk_busy_pct", key="bilgisayar", start_s=600)
        self.assertEqual(self._status(), "iyi")

    def test_host_red_with_main_degradation_is_warning(self):
        self._alert("host", "red", 12, metric="disk_busy_pct", key="bilgisayar", start_s=600)
        self._alert("main", "yellow", 5, metric="silence_ms", key="ana", start_s=605)
        self.assertEqual(self._status(), "dikkat")

    def test_host_red_near_main_degradation_within_gap_is_warning(self):
        # host [600, 612] sn; ana sarı 617'de başlar: 5 sn boşluk sınırda sayılır, 6 sn sayılmaz
        for start_s, expected in ((617, "dikkat"), (618, "iyi")):
            with self.subTest(start_s=start_s):
                self.db.conn.execute("DELETE FROM alerts")
                self.db.conn.commit()
                self._alert("host", "red", 12, metric="disk_busy_pct", key="bilgisayar",
                            start_s=600)
                self._alert("main", "yellow", 5, metric="silence_ms", key="ana", start_s=start_s)
                self.assertEqual(self._status(), expected)

    def test_host_red_with_affected_side_burst_is_warning(self):
        self.db.insert_measurements([self.meas(HOUR + 101_000, self.main, rtt_ms=400.0)])
        event = self.db.open_event(self.side, "latency_ms", "yellow", HOUR + 100_000,
                                   300.0, 80.0, "x")
        self.db.close_event(event, HOUR + 102_000)
        self._alert("host", "red", 3, metric="disk_busy_pct", key="bilgisayar", start_s=101)
        self.assertEqual(self._status(), "dikkat")

    def test_host_red_with_router_yellow_only_is_good(self):
        # ana bağlantı sorunu değil: router sarısı bilgisayar kırmızısını dikkate çekmez
        self._alert("host", "red", 12, metric="disk_busy_pct", key="bilgisayar", start_s=600)
        self._alert("router", "yellow", 10, start_s=605)
        self.assertEqual(self._status(), "iyi")

    def test_route_red_alone_keeps_status_good(self):
        self._alert("route", "red", 5, metric="hop_loss_pct", key="frankfurt")
        self.assertEqual(self._status(), "iyi")

    def test_nic_red_alone_keeps_status_good(self):
        self._alert("nic", "red", 5, metric="errors_per_min", key="enp5s0")
        self.assertEqual(self._status(), "iyi")

    def test_nic_and_route_red_with_main_degradation_are_warning(self):
        for layer, metric, key in (("nic", "errors_per_min", "enp5s0"),
                                   ("route", "hop_loss_pct", "frankfurt")):
            with self.subTest(layer=layer):
                self.db.conn.execute("DELETE FROM alerts")
                self.db.conn.commit()
                self._alert(layer, "red", 5, metric=metric, key=key)
                self._alert("main", "yellow", 3, metric="silence_ms", key="ana", start_s=102)
                self.assertEqual(self._status(), "dikkat")

    def test_rule_text_ties_minor_red_to_main_degradation(self):
        self.assertIn("or the computer, network card or route trace has a red moment while the "
                      "main connection was degraded at the same time; otherwise iyi (good).",
                      rp._STATUS_RULE)

    def test_host_yellow_alone_is_good(self):
        self._alert("host", "yellow", 600, metric="cpu_psi", key="bilgisayar")
        self.assertEqual(self._status(), "iyi")

    def test_unaffected_side_bursts_alone_are_good(self):
        rows = [self.meas(HOUR + t * 1000, self.main, rtt_ms=20.0, lastrcv_ms=100)
                for t in range(0, 1200)]
        self.db.insert_measurements(rows)
        for i in range(8):
            event = self.db.open_event(self.side, "latency_ms", "red", HOUR + 100_000 + i * 100_000,
                                       300.0, 80.0, "sıçrama")
            self.db.close_event(event, HOUR + 110_000 + i * 100_000)
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual(payload["yan_sicramalar"]["ana_etkilenmedi"], 8)
        self.assertEqual(payload["genel_durum"], "iyi")

    def test_affected_side_burst_counts_as_important(self):
        self.db.insert_measurements([self.meas(HOUR + 101_000, self.main, rtt_ms=400.0)])
        event = self.db.open_event(self.side, "latency_ms", "red", HOUR + 100_000, 300.0, 80.0, "x")
        self.db.close_event(event, HOUR + 102_000)
        self.assertEqual(self._status(), "dikkat")

    def test_side_burst_without_main_measurement_is_not_important(self):
        event = self.db.open_event(self.side, "latency_ms", "red", HOUR + 100_000, 300.0, 80.0, "x")
        self.db.close_event(event, HOUR + 102_000)
        self.assertEqual(self._status(), "iyi")

    def test_main_reconnect_diagnostic_does_not_count(self):
        diag = self.db.open_diagnostic("main_reconnect", HOUR + 60_000, "connected",
                                       "Yeniden bağlandı", {}, None)
        self.db.close_diagnostic(diag, HOUR + 400_000)
        self.assertEqual(self._status(), "iyi")
        diag = self.db.open_diagnostic("lan_down", HOUR + 500_000, "connected", "Ev ağı kesildi",
                                       {}, None)
        self.db.close_diagnostic(diag, HOUR + 505_000)
        self.assertEqual(self._status(), "dikkat")

    def test_rule_uses_full_list_before_the_moment_cut(self):
        for i in range(rp.MAX_MOMENTS + 5):
            self._alert("router", "red", 1, start_s=10 + i * 20)
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual(payload["toplam_an"], rp.MAX_MOMENTS + 5)
        self.assertEqual(payload["genel_durum"], "kotu")

    def test_overall_status_ignores_main_reconnect_even_when_red(self):
        moment = {"katman": "tani", "metrik": "main_reconnect", "seviye": "kirmizi", "sure_sn": 500,
                  "_start": HOUR + 1000}
        self.assertEqual(rp._overall_status([moment], HOUR, END), "iyi")

    def test_merge_gap_constant_is_five_seconds(self):
        self.assertEqual(rp.STATUS_MERGE_GAP_MS, 5000)

    def test_overlapping_red_moments_are_one_episode(self):
        # her sıçrama iki ölçüden iki an üretir (gecikme + titreşim); 4 sıçrama = 4 bölüm
        for i in range(4):
            self._alert("router", "red", 3, start_s=100 + i * 100)
            self._alert("router", "red", 3, metric="jitter_ms", start_s=100 + i * 100)
        self.assertEqual(self._status(), "dikkat")
        self._alert("router", "red", 3, start_s=900)
        self._alert("router", "red", 3, metric="jitter_ms", start_s=900)      # 5. bölüm
        self.assertEqual(self._status(), "kotu")

    def test_overlapping_red_durations_are_not_added_up(self):
        self._alert("router", "red", 40, start_s=100)
        self._alert("internet", "red", 40, key="Discord", start_s=110)     # birleşim 50 sn
        self.assertEqual(self._status(), "dikkat")
        self._alert("main", "red", 40, metric="loss_pct", key="ana", start_s=140)   # birleşim 80 sn
        self.assertEqual(self._status(), "kotu")

    def test_gap_of_five_seconds_merges_but_six_does_not(self):
        for step, expected in ((6, "dikkat"), (7, "kotu")):
            with self.subTest(step=step):
                self.db.conn.execute("DELETE FROM alerts")
                self.db.conn.commit()
                for i in range(5):          # 1 sn'lik beş kırmızı; boşluk 5 sn / 6 sn
                    self._alert("router", "red", 1, start_s=100 + i * step)
                self.assertEqual(self._status(), expected)

    def test_four_and_five_separate_short_episodes(self):
        for i in range(4):
            self._alert("main", "red", 2, metric="loss_pct", key="ana", start_s=100 + i * 60)
        self.assertEqual(self._status(), "dikkat")
        self._alert("main", "red", 2, metric="loss_pct", key="ana", start_s=400)
        self.assertEqual(self._status(), "kotu")

    def test_yellow_total_uses_merged_intervals(self):
        self._alert("router", "yellow", 40, start_s=100)
        self._alert("router", "yellow", 40, metric="jitter_ms", start_s=110)   # birleşim 50 sn
        self.assertEqual(self._status(), "iyi")
        self._alert("main", "yellow", 20, key="ana", start_s=500)               # toplam 70 sn
        self.assertEqual(self._status(), "dikkat")

    def test_zero_duration_moment_counts_as_one_second_and_hour_clip(self):
        zero = {"katman": "router", "metrik": "latency_ms", "seviye": "kirmizi", "sure_sn": 0}
        episodes = rp._merged_episodes([dict(zero, _start=END - 500)], HOUR, END)
        self.assertEqual(episodes, [(END - 500, END)])           # saat sonuna kırpılır
        moments = [dict(zero, _start=HOUR + i * 10_000) for i in range(5)]
        self.assertEqual(rp._overall_status(moments, HOUR, END), "kotu")

    def test_moment_started_before_the_hour_counts_only_its_part_inside(self):
        # saatten 50 dk önce başlayıp saate 10 sn giren kırmızı an: bu saatte 10 sn -> dikkat
        alert = self.db.open_alert("router", "latency_ms", "Ev router'ı", "red",
                                   HOUR - 50 * 60_000, 50.0, 20.0)
        self.db.close_alert(alert, HOUR + 10_000)
        self.assertEqual(self._status(), "dikkat")
        # sonraki ayrı bölümü yutmaz: 10 sn + 5 sn = 15 sn, iki bölüm
        self._alert("internet", "red", 5, key="Discord", start_s=1000)
        self.assertEqual(self._status(), "dikkat")
        self._alert("main", "red", 46, key="ana", metric="loss_pct", start_s=2000)   # 10+5+46 >= 60
        self.assertEqual(self._status(), "kotu")

    def test_moment_ending_before_the_hour_or_starting_after_it_is_dropped(self):
        before = {"_start": HOUR - 120_000, "sure_sn": 60}
        after = {"_start": END + 1000, "sure_sn": 60}
        self.assertEqual(rp._merged_episodes([before, after], HOUR, END), [])
        straddle = {"_start": HOUR - 30_000, "sure_sn": 40}
        self.assertEqual(rp._merged_episodes([straddle], HOUR, END), [(HOUR, HOUR + 10_000)])

    def test_internal_keys_never_reach_the_payload(self):
        alert = self.db.open_alert("router", "latency_ms", "Ev router'ı", "red",
                                   HOUR - 60_000, 50.0, 20.0)
        self.db.close_alert(alert, HOUR + 10_000)
        for i in range(6):
            self._alert("router", "red", 3, start_s=100 + i * 100, metric="jitter_ms")
        text = json.dumps(build_payload(self.db, HOUR, END))
        self.assertNotIn('"_', text)


class ReconnectEndTest(PayloadTestBase):
    """Yeniden bağlanmayla biten ana bağlantı kesintisi işaretlenir."""

    SILENCE_S = 554           # 17:09:14 gibi; 18 sn sürer (17:09:32'de biter)
    SILENCE_DUR_S = 18

    def _silence(self, start_s=SILENCE_S, dur_s=SILENCE_DUR_S):
        alert = self.db.open_alert("main", "silence_ms", "ana", "red", HOUR + start_s * 1000,
                                   17682.0, 3000.0)
        self.db.close_alert(alert, HOUR + (start_s + dur_s) * 1000)

    def _reconnect(self, at_s):
        diag = self.db.open_diagnostic("main_reconnect", HOUR + at_s * 1000, "connected",
                                       "Yeniden bağlandı", {}, None)
        self.db.close_diagnostic(diag, HOUR + (at_s + 16) * 1000)

    def _silence_moment(self, payload):
        [moment] = [m for m in payload["anlar"] if m["metrik"] == "silence_ms"]
        return moment

    def test_constant(self):
        self.assertEqual(rp.RECONNECT_AFTER_SILENCE_MS, 10_000)

    def test_silence_ending_in_reconnect_is_marked(self):
        self._silence()
        before = build_payload(self.db, HOUR, END)["genel_durum"]
        self._reconnect(self.SILENCE_S + self.SILENCE_DUR_S)
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual(self._silence_moment(payload)["sonu"], "yeniden_baglanti")
        self.assertEqual(payload["genel_durum"], "dikkat")
        self.assertEqual(payload["genel_durum"], before)

    def test_reconnect_shortly_after_silence_is_marked(self):
        self._silence()
        self._reconnect(self.SILENCE_S + self.SILENCE_DUR_S + 8)
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual(self._silence_moment(payload)["sonu"], "yeniden_baglanti")

    def test_reconnect_long_after_silence_is_not_marked(self):
        self._silence()
        self._reconnect(self.SILENCE_S + self.SILENCE_DUR_S + 30)
        payload = build_payload(self.db, HOUR, END)
        self.assertNotIn("sonu", self._silence_moment(payload))

    def test_single_line_moment_shows_reconnect_end(self):
        for i in range(5):                     # daha uzun 5 kırmızı an öne geçer
            alert = self.db.open_alert("router", "latency_ms", "Ev router'ı", "red",
                                       HOUR + (1000 + i * 100) * 1000, 50.0, 20.0)
            self.db.close_alert(alert, HOUR + (1030 + i * 100) * 1000)
        self._silence()
        self._reconnect(self.SILENCE_S + self.SILENCE_DUR_S)
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual(len(payload["anlar"]), 5)
        [line] = payload["tek_satir_anlar"]
        self.assertTrue(line.startswith("a6 uyari main ana silence_ms "), line)
        self.assertTrue(line.endswith(" sonu=yeniden_baglanti"), line)


class InfoMomentTest(PayloadTestBase):
    """Bilgi seviyeli anlar (main_reconnect tanısı, connection olayı) modele an olarak gitmez."""

    def _alert(self, level, start_s, dur_s):
        alert = self.db.open_alert("router", "latency_ms", "Ev router'ı", level,
                                   HOUR + start_s * 1000, 50.0, 20.0)
        self.db.close_alert(alert, HOUR + (start_s + dur_s) * 1000)

    def _info(self, count, start_s=1000):
        for i in range(count):
            at = HOUR + (start_s + i * 30) * 1000
            diag = self.db.open_diagnostic("main_reconnect", at, "connected", "Yeniden bağlandı",
                                           {}, None)
            self.db.close_diagnostic(diag, at + 16_000)
            ev = self.db.open_event(self.main, "connection", "info", at + 1000, None, None,
                                    "Oyun ana bağlantısı kapandı")
            self.db.close_event(ev, at + 1000)

    def test_info_moments_leave_and_are_counted(self):
        self._alert("red", 100, 10)
        self._alert("yellow", 300, 70)
        before = build_payload(self.db, HOUR, END)
        self.assertEqual(before["ana_baglanti_degisimi"], 0)
        self._info(3)
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual(payload["ana_baglanti_degisimi"], 3)
        self.assertEqual(payload["toplam_an"], 2)
        self.assertEqual([m["seviye"] for m in payload["anlar"]], ["kirmizi", "sari"])
        self.assertEqual([m["an_id"] for m in payload["anlar"]], ["a1", "a2"])
        text = json.dumps(payload["anlar"] + payload["tek_satir_anlar"], ensure_ascii=False)
        for gone in ("main_reconnect", "connection", "bilgi"):
            self.assertNotIn(gone, text)
        self.assertEqual(payload["genel_durum"], before["genel_durum"])   # hüküm değişmez
        self.assertEqual(payload["genel_durum"], "dikkat")

    def test_overall_status_same_with_and_without_info_moments(self):
        self._alert("red", 100, 10)
        info = [{"katman": "tani", "metrik": "main_reconnect", "seviye": "bilgi", "sure_sn": 300,
                 "_start": HOUR + 200_000},
                {"katman": "main", "metrik": "connection", "seviye": "bilgi", "sure_sn": 0,
                 "_start": HOUR + 400_000}]
        real = [{"katman": "router", "metrik": "latency_ms", "seviye": "kirmizi", "sure_sn": 10,
                 "_start": HOUR + 100_000}]
        for moments in ([], real):
            self.assertEqual(rp._overall_status(moments + info, HOUR, END),
                             rp._overall_status(moments, HOUR, END))

    def test_filter_happens_before_the_moment_cut(self):
        self._info(rp.MAX_MOMENTS + 5, start_s=10)
        for i in range(3):
            self._alert("red", 2000 + i * 100, 1)
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual(payload["toplam_an"], 3)
        self.assertEqual(payload["ana_baglanti_degisimi"], rp.MAX_MOMENTS + 5)
        self.assertEqual([m["an_id"] for m in payload["anlar"]], ["a1", "a2", "a3"])
        self.assertEqual(payload["tek_satir_anlar"], [])

    def test_reconnect_crossing_the_hour_counts_only_in_its_start_hour(self):
        diag = self.db.open_diagnostic("main_reconnect", HOUR - 2000, "connected",
                                       "Yeniden bağlandı", {}, None)     # 14:59:58 gibi
        self.db.close_diagnostic(diag, HOUR + 14_000)
        self.assertEqual(build_payload(self.db, HOUR - 3_600_000, HOUR)["ana_baglanti_degisimi"], 1)
        self.assertEqual(build_payload(self.db, HOUR, END)["ana_baglanti_degisimi"], 0)

    def test_tiny_limit_drops_the_count_last(self):
        short = {"saat": "x", "oyun_acik_dk": 1, "ozet": {}, "tek_satir_anlar": ["a1 y"],
                 "genel_durum_kurali": "k" * 200, "ana_baglanti_degisimi": 3}
        bare = {k: v for k, v in short.items() if k != "ana_baglanti_degisimi"}
        limit = estimate_tokens({**bare, "tek_satir_anlar": [], "kisaltildi": True}) + 5
        trimmed = rp._trim_short(dict(short), limit)
        self.assertEqual(trimmed["tek_satir_anlar"], [])              # önce satırlar gitti
        self.assertNotIn("ana_baglanti_degisimi", trimmed)            # sonra sayı
        self.assertLessEqual(estimate_tokens(trimmed), limit)
        roomy = rp._trim_short(dict(short), estimate_tokens(
            {**short, "tek_satir_anlar": [], "kisaltildi": True}))
        self.assertEqual(roomy["ana_baglanti_degisimi"], 3)           # satır gitmesi yeterliyse kalır

    def test_tiny_limit_drops_side_note_but_keeps_side_counts(self):
        side = {"ana_etkilenmedi": 2, "ana_olcum_yok": 3, "aciklama": rp.SIDE_NOTE}
        short = {"saat": "x", "oyun_acik_dk": 1, "ozet": {}, "tek_satir_anlar": [],
                 "yan_sicramalar": dict(side), "ana_baglanti_degisimi": 3}
        roomy = rp._trim_short(dict(short), estimate_tokens({**short, "kisaltildi": True}))
        self.assertEqual(roomy["yan_sicramalar"], side)                # sığıyorsa açıklama kalır
        limit = estimate_tokens({**short, "kisaltildi": True}) - 1
        trimmed = rp._trim_short(dict(short), limit)
        self.assertEqual(trimmed["yan_sicramalar"], {"ana_etkilenmedi": 2, "ana_olcum_yok": 3})
        self.assertEqual(trimmed["ana_baglanti_degisimi"], 3)          # sayı açıklamadan sonra gider
        self.assertLessEqual(estimate_tokens(trimmed), limit)

    def test_short_form_keeps_the_count(self):
        self.db.insert_measurements(
            [self.meas(HOUR + i * 1000, self.main, rtt_ms=float(20 + i % 40)) for i in range(2000)])
        for i in range(40):
            self._alert("red", 100 + i * 20, 1)
        self._info(2, start_s=3000)
        payload = build_payload(self.db, HOUR, END)
        short = fit_payload(payload, limit=1500)
        self.assertNotIn("anlar", short)
        self.assertEqual(short["ana_baglanti_degisimi"], 2)
        self.assertEqual(fit_payload(short, limit=1200)["ana_baglanti_degisimi"], 2)


class SleepTest(PayloadTestBase):
    """Bilgisayar uykusu (`host_sleep` tanısı) an değildir; ayrı `uyku` alanında özetlenir."""

    def _sleep(self, start, end, seconds=None):
        seconds = (end - start) / 1000 if seconds is None else seconds
        diag = self.db.open_diagnostic("host_sleep", start, "disconnected",
                                       "Bilgisayar uykudaydı (yaklaşık 40 dk); bu sürede ölçüm "
                                       "yapılmadı.", {"uyku_sn": seconds}, seconds)
        self.db.close_diagnostic(diag, end)

    def test_periods_are_clipped_to_the_hour_and_sorted(self):
        self._sleep(HOUR + 1_000_000, HOUR + 1_090_500)
        self._sleep(HOUR - 600_000, HOUR + 300_000)            # saatten önce başladı
        self._sleep(END - 60_000, END + 600_000)               # saatten sonra bitti
        self._sleep(HOUR - 900_000, HOUR - 800_000)            # tamamen önceki saatte
        payload = build_payload(self.db, HOUR, END)
        sleep = payload["uyku"]
        self.assertEqual(sleep["donemler"], [
            {"baslangic": rp._iso(HOUR), "bitis": rp._iso(HOUR + 300_000), "sure_sn": 300},
            {"baslangic": rp._iso(HOUR + 1_000_000), "bitis": rp._iso(HOUR + 1_090_500),
             "sure_sn": 90},
            {"baslangic": rp._iso(END - 60_000), "bitis": rp._iso(END), "sure_sn": 60}])
        self.assertEqual(sleep["sure_dk"], 7.5)                  # 300 + 90,5 + 60 = 450,5 sn
        self.assertEqual(sleep["aciklama"], rp.SLEEP_NOTE)

    def test_no_sleep_still_writes_the_field(self):
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual(payload["uyku"], {"sure_dk": 0.0, "donemler": [],
                                           "aciklama": rp.SLEEP_NOTE})

    def test_sleep_is_not_a_moment_and_does_not_change_the_status(self):
        self._sleep(HOUR + 60_000, HOUR + 2_500_000)           # 40 dk uyku
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual((payload["anlar"], payload["tek_satir_anlar"], payload["toplam_an"]),
                         ([], [], 0))
        self.assertEqual(payload["genel_durum"], "iyi")
        self.assertNotIn("host_sleep", json.dumps(payload))
        diag = self.db.open_diagnostic("lan_down", HOUR + 2_600_000, "connected", "Ev ağı kesildi",
                                       {}, None)
        self.db.close_diagnostic(diag, HOUR + 2_605_000)
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual([m["metrik"] for m in payload["anlar"]], ["lan_down"])
        self.assertEqual(payload["genel_durum"], "dikkat")       # gerçek tanı yine sayılır

    def test_short_form_keeps_the_field_and_no_leaks(self):
        self.db.insert_measurements(
            [self.meas(HOUR + i * 1000, self.main, rtt_ms=float(20 + i % 40)) for i in range(2000)])
        for i in range(40):
            alert = self.db.open_alert("router", "latency_ms", "Ev router'ı", "red",
                                       HOUR + 100_000 + i * 20_000, 50.0, 20.0)
            self.db.close_alert(alert, HOUR + 101_000 + i * 20_000)
        self._sleep(HOUR + 2_000_000, HOUR + 2_600_000)
        payload = build_payload(self.db, HOUR, END)
        hosts = [MAIN_IP, SIDE_IP, GATEWAY_IP, DISCORD_HOST]
        self.assertEqual(find_leaks(payload, hosts), [])
        short = fit_payload(payload, limit=1500)
        self.assertNotIn("anlar", short)
        self.assertEqual(short["uyku"], payload["uyku"])
        self.assertEqual(find_leaks(short, hosts), [])
        tiny = fit_payload(payload, limit=500)                  # çok küçük sınırda sıkışır, kalır
        self.assertEqual(tiny["uyku"]["sure_dk"], 10.0)
        self.assertLessEqual(estimate_tokens(tiny), 500)


class QuietTest(PayloadTestBase):
    def test_quiet_hour(self):
        self.db.insert_measurements([self.meas(HOUR + 5000, self.router),
                                     self.meas(HOUR + 5000, self.discord)])
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual(payload["oyun_acik_dk"], 0)
        self.assertEqual((payload["anlar"], payload["tek_satir_anlar"]), ([], []))
        self.assertTrue(is_quiet(payload))

    def test_game_open_or_any_moment_is_not_quiet(self):
        self.db.insert_measurements([self.meas(HOUR + 5000, self.main)])
        self.assertFalse(is_quiet(build_payload(self.db, HOUR, END)))

    def test_alert_without_game_is_not_quiet(self):
        self.db.open_alert("router", "latency_ms", "Ev router'ı", "red", HOUR + 1000, 50.0, 20.0)
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual(payload["oyun_acik_dk"], 0)
        self.assertFalse(is_quiet(payload))
        self.assertEqual(payload["anlar"][0]["hedef"], "router")


if __name__ == "__main__":
    unittest.main()


class PreSleepTest(SleepTest):
    """Uykuya geçerken ağ kartı kapanır: uykuyla biten kayıp anları ve ölçümler ağ arızası değil
    (2026-11-29 16:48:57 ve 18:34:34 gerçek örnekleri)."""

    def test_moments_ending_at_sleep_start_are_dropped_and_counted(self):
        sleep_at = HOUR + 1_000_000
        self._sleep(sleep_at, sleep_at + 600_000)
        for key in ("Ev router'ı", "Discord"):
            alert = self.db.open_alert("router" if key == "Ev router'ı" else "internet",
                                       "loss_pct", key, "red", sleep_at - 4000, 15.8, 10.0)
            self.db.close_alert(alert, sleep_at)
        diag = self.db.open_diagnostic("lan_down", sleep_at - 4000, "disconnected", "Ev ağı",
                                       {}, None)
        self.db.close_diagnostic(diag, sleep_at)
        self.db.insert_measurements([
            self.meas(sleep_at - 2000, self.router, ok=False, rtt_ms=None, loss_pct=15.8),
            self.meas(sleep_at - 30_000, self.router, rtt_ms=0.4, loss_pct=0.0)])
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual((payload["anlar"], payload["tek_satir_anlar"], payload["toplam_an"]),
                         ([], [], 0))
        self.assertEqual(payload["genel_durum"], "iyi")
        self.assertEqual(payload["uyku"]["uykuya_gecis_anlari"], 3)
        self.assertEqual(payload["uyku"]["gecis_aciklamasi"], rp.SLEEP_EDGE_NOTE)
        self.assertEqual(payload["ozet"]["router"]["loss_pct"]["en_kotu"], 0.0)

    def test_moment_that_started_well_before_sleep_is_kept(self):
        sleep_at = HOUR + 1_000_000
        self._sleep(sleep_at, sleep_at + 600_000)
        alert = self.db.open_alert("router", "loss_pct", "Ev router'ı", "red",
                                   sleep_at - 60_000, 50.0, 10.0)
        self.db.close_alert(alert, sleep_at)
        alert = self.db.open_alert("router", "loss_pct", "Ev router'ı", "red",
                                   sleep_at - 4000, 50.0, 10.0)
        self.db.close_alert(alert, sleep_at - 3000)          # uykudan önce bitti: gerçek
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual(payload["toplam_an"], 2)
        self.assertNotIn("uykuya_gecis_anlari", payload["uyku"])


class SpreadDurationTest(PayloadTestBase):
    """Titreme/kayıp göstergesi tek sıçramada uzun süre yüksek kalır; an süresi asıl sıçramanın
    süresidir (2026-12-01 20:39 gerçek örneği: gecikme 2 sn, titreme anı 20 sn)."""

    def test_jitter_moment_duration_is_the_latency_jump(self):
        start = HOUR + 600_000
        rows = [self.meas(start - 20_000 + i * 2000, self.discord, rtt_ms=10.0) for i in range(10)]
        rows += [self.meas(start, self.discord, rtt_ms=1066.6, jitter_ms=117.8)]
        rows += [self.meas(start + 2000 + i * 2000, self.discord, rtt_ms=11.0, jitter_ms=235.0)
                 for i in range(10)]
        self.db.insert_measurements(rows)
        alert = self.db.open_alert("internet", "jitter_ms", "Discord", "red", start, 235.0, 50.0)
        self.db.close_alert(alert, start + 20_000)
        moment = build_payload(self.db, HOUR, END)["anlar"][0]
        self.assertEqual((moment["metrik"], moment["sure_sn"]), ("jitter_ms", 4))

    def test_loss_moment_duration_is_the_failed_probes(self):
        start = HOUR + 600_000
        rows = [self.meas(start + i * 2000, self.discord, ok=(i != 0),
                          rtt_ms=None if i == 0 else 10.0, loss_pct=5.0) for i in range(20)]
        self.db.insert_measurements(rows)
        alert = self.db.open_alert("internet", "loss_pct", "Discord", "yellow", start, 5.0, 1.0)
        self.db.close_alert(alert, start + 40_000)
        moment = build_payload(self.db, HOUR, END)["anlar"][0]
        self.assertEqual(moment["sure_sn"], 2)

    def test_without_raw_spikes_duration_is_unchanged(self):
        alert = self.db.open_alert("internet", "jitter_ms", "Discord", "red", HOUR + 1000, 60.0, 50.0)
        self.db.close_alert(alert, HOUR + 21_000)
        self.assertEqual(build_payload(self.db, HOUR, END)["anlar"][0]["sure_sn"], 20)


class GameClosedTest(PayloadTestBase):
    def test_closed_game_hour_has_note_and_no_day_main_medians(self):
        self.db.insert_measurements([self.meas(HOUR - 3_600_000, self.main, rtt_ms=30.0),
                                     self.meas(HOUR + 5000, self.router, rtt_ms=0.4)])
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual(payload["oyun_acik_dk"], 0)
        self.assertEqual(payload["oyun_kapali"], rp.GAME_CLOSED_NOTE)
        self.assertNotIn("main", payload["son_24_saat"]["katman_ortancalari"])
        self.assertIn("router", payload["son_24_saat"]["katman_ortancalari"])
        self.assertEqual(fit_payload(payload, limit=300)["oyun_kapali"], rp.GAME_CLOSED_NOTE)

    def test_open_game_hour_has_no_note(self):
        self.db.insert_measurements([self.meas(HOUR + 5000, self.main, rtt_ms=30.0)])
        payload = build_payload(self.db, HOUR, END)
        self.assertNotIn("oyun_kapali", payload)
        self.assertIn("main", payload["son_24_saat"]["katman_ortancalari"])


class PreSleepEdgeTest(SleepTest):
    def test_still_open_moment_at_sleep_start_is_dropped(self):
        sleep_at = HOUR + 1_000_000
        self._sleep(sleep_at, sleep_at + 600_000)
        self.db.open_alert("router", "loss_pct", "Ev router'ı", "red", sleep_at - 2000, 15.8, 10.0)
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual((payload["toplam_an"], payload["uyku"]["uykuya_gecis_anlari"]), (0, 1))

    def test_sleep_starting_just_after_the_hour_drops_moment_at_hour_end(self):
        sleep_at = END + 3000
        self._sleep(sleep_at, sleep_at + 600_000)
        alert = self.db.open_alert("router", "loss_pct", "Ev router'ı", "red", END - 1000,
                                   15.8, 10.0)
        self.db.close_alert(alert, sleep_at)
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual((payload["toplam_an"], payload["genel_durum"]), (0, "iyi"))
        self.assertEqual(payload["uyku"]["uykuya_gecis_anlari"], 1)


class SpreadDurationEdgeTest(PayloadTestBase):
    def test_spike_before_moment_start_keeps_at_least_one_second(self):
        start = HOUR + 600_000
        self.db.insert_measurements([
            self.meas(start - 4000, self.discord, ok=False, rtt_ms=None, loss_pct=5.0),
            self.meas(start, self.discord, rtt_ms=10.0, loss_pct=5.0)])
        alert = self.db.open_alert("internet", "loss_pct", "Discord", "yellow", start, 5.0, 1.0)
        self.db.close_alert(alert, start + 40_000)
        self.assertEqual(build_payload(self.db, HOUR, END)["anlar"][0]["sure_sn"], 1)

    def test_targets_jumping_together_are_not_single_target_after_trim(self):
        """Şişmiş 20 sn'lik pencerede diğer hedefin tek kötü örneği %20 payın altında kalırdı;
        asıl süreyle iki hedefin birlikte bozulduğu görülür (2026-11-28 17:36 örneği)."""
        cloudflare = self.db.upsert_target("dns", "1.1.1.1", 53, "İnternet referansı", "default")
        start = HOUR + 600_000
        rows = []
        for target in (self.discord, cloudflare):
            rows += [self.meas(start - 20_000 + i * 2000, target, rtt_ms=10.0) for i in range(10)]
            rows += [self.meas(start, target, rtt_ms=1500.0, jitter_ms=150.0)]
            rows += [self.meas(start + 2000 + i * 2000, target, rtt_ms=10.0, jitter_ms=150.0)
                     for i in range(10)]
        self.db.insert_measurements(rows)
        alert = self.db.open_alert("internet", "jitter_ms", "Discord", "red", start, 150.0, 50.0)
        self.db.close_alert(alert, start + 20_000)
        payload = build_payload(self.db, HOUR, END)
        self.assertEqual(payload["internet_tek_hedef"]["diger_hedefler_normal"], 0)
        self.assertEqual([(m["metrik"], m["sure_sn"], m["diger_hedefler"])
                          for m in payload["anlar"]], [("jitter_ms", 4, "etkilendi")])
