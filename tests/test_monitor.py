"""Ölçüm döngüsü testleri. Yalnızca sahte okuyucular kullanılır; gerçek ağ yoktur."""

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from aion2_ag_izleyici import monitor as monitor_mod
from aion2_ag_izleyici.db import Database
from aion2_ag_izleyici.host_readers import HostSample
from aion2_ag_izleyici.monitor import (ACTIVE_MIN_INTERVAL_S, MAIN_GRACE_S, MIN_EVAL_SEGS,
                                       MIN_LOSS_SAMPLES, RESUME_GRACE_S, SLEEP_MIN_S,
                                       WARP_REFRESH_S, Monitor, Readers)
from aion2_ag_izleyici.probes import ProbeResult, Resolver
from aion2_ag_izleyici.settings import merge_settings

FIXTURE = (Path(__file__).parent / "fixtures" / "ss_tinp_sample.txt").read_text(encoding="utf-8")
MAIN_IP, TLS_IP, IDLE_IP = "193.202.112.94", "20.113.126.57", "216.107.254.84"
GAME_IPS = {MAIN_IP, TLS_IP, IDLE_IP}
DISCORD_IP = "162.159.135.232"


def _without_peer(text: str, ip: str) -> str:
    """Fixture'dan bir karşı adresin başlık ve ayrıntı satırlarını çıkarır."""
    out, skip = [], False
    for line in text.splitlines():
        if line[:1] not in " \t":
            skip = ip in line
        if not skip:
            out.append(line)
    return "\n".join(out) + "\n"


def _game_line(peer, port, rtt="20.0/5.0", lastrcv=17, segs=100, retrans="0/0",
               local="172.16.0.2:5000") -> str:
    """Tek bir oyun soketi için ss başlık + ayrıntı satırı."""
    return (f'ESTAB      0      0   {local}   {peer}:{port} '
            f'users:(("GameThread",pid=1,fd=2))\n'
            f'\t cubic rtt:{rtt} data_segs_out:{segs} lastrcv:{lastrcv} retrans:{retrans}\n')


# Oyun dışı (chrome) soket: fixture'ın ilk iki satırı.
NON_GAME_TEXT = "\n".join(FIXTURE.splitlines()[:2]) + "\n"
# Soket başına 4. ve 5. satır: 20.113.126.57:443 (TLS) soketi.
TLS_ACTIVE = (FIXTURE.replace("rtt:9.005/0.103", "rtt:900.0/0.103")
              .replace("lastrcv:49023", "lastrcv:100"))
TLS_IDLE = FIXTURE.replace("rtt:9.005/0.103", "rtt:900.0/0.103")


class MonitorTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Database(Path(self._tmp.name) / "izleyici.db")
        self.addCleanup(self.db.close)
        self.ss_text = FIXTURE
        self.warp_state = "connected"
        self.tcp_rtt = 10.0
        self.calls = {"tcp": [], "dns": [], "icmp": []}
        self.dns_fail = {}          # ip -> kalan "başarısız" yanıt sayısı sırası
        self.resolve_map = {"gateway.discord.gg": DISCORD_IP}
        self.now = 1_000_000.0      # duvar saati: yalnızca ts_ms ve olay zamanları
        self.mono = 50_000.0        # tekdüze saat: aralık/hız sınırı/yenileme/temizlik
        self.suspended = 0.0        # toplam uyku süresi (boot saati − tekdüze saat), sn
        self.mon = Monitor(self.db, self._readers(), clock=lambda: self.now,
                           mono=lambda: self.mono, suspended=lambda: self.suspended)
        self.mon.ensure_default_targets()

    def _readers(self) -> Readers:
        def tcp(ip, port):
            self.calls["tcp"].append(ip)
            return ProbeResult(True, self.tcp_rtt, None)

        def dns(ip):
            self.calls["dns"].append(ip)
            queue = self.dns_fail.get(ip)
            if queue and queue.pop(0):
                return ProbeResult(False, None, "zaman aşımı")
            return ProbeResult(True, 10.0, None)

        def icmp(ip):
            self.calls["icmp"].append(ip)
            return ProbeResult(True, 10.0, None)

        def resolve_fn(host, *_args):
            ip = self.resolve_map.get(host)
            if ip is None:
                raise OSError("çözülemedi")
            return [(2, 1, 6, "", (ip, 0))]

        return Readers(ss=lambda: self.ss_text, gateway=lambda: "192.168.1.1",
                       warp=lambda: self.warp_state, tcp=tcp, dns=dns, icmp=icmp,
                       resolver=Resolver(resolve_fn=resolve_fn))

    def advance(self, seconds: float) -> None:
        """İki saati de aynı miktarda ilerletir."""
        self.now += seconds
        self.mono += seconds

    def tick(self, advance: float = ACTIVE_MIN_INTERVAL_S):
        """Saatleri ilerletip bir tur çalıştırır."""
        self.advance(advance)
        return self.mon.tick()

    def tid(self, host, kind=None):
        [t] = [t for t in self.db.list_targets(include_disabled=True)
               if t["host"] == host and (kind is None or t["kind"] == kind)]
        return t["id"]

    def row_for(self, rows, host, kind=None):
        [row] = [r for r in rows if r.target_id == self.tid(host, kind)]
        return row

    def events(self, metric=None):
        evs = self.db.events_between(0, 10**13)
        return [e for e in evs if metric is None or e["metric"] == metric]


class MonitorTickTest(MonitorTestBase):
    def test_tick_records_game_and_default_targets(self):
        rows = self.tick()
        names = {t["name"] for t in self.db.list_targets()}
        self.assertTrue({"Oyun ana bağlantısı", "Discord", "Ev router'ı"} <= names)
        main = self.row_for(rows, MAIN_IP)
        self.assertEqual((main.rtt_ms, main.jitter_ms, main.retrans_total),
                         (20.677, 13.198, 1))
        self.assertEqual(main.warp, "connected")
        self.assertEqual(len(self.db.series_since(0)), len(rows))

    def test_default_targets_use_expected_kinds(self):
        by_name = {t["name"]: t for t in self.db.list_targets()}
        self.assertEqual(by_name["Ev router'ı"]["kind"], "icmp")
        self.assertEqual(by_name["Ev router'ı"]["host"], "192.168.1.1")
        self.assertEqual(by_name["Discord"]["kind"], "tcp")
        self.assertEqual(by_name["Discord"]["port"], 443)
        self.assertEqual({t["source"] for t in by_name.values()}, {"default"})

    def test_game_peers_never_probed(self):
        for _ in range(3):
            self.tick()
        probed = set(self.calls["tcp"]) | set(self.calls["dns"]) | set(self.calls["icmp"])
        self.assertTrue(probed)
        self.assertFalse(probed & GAME_IPS)

    def test_tick_without_game_keeps_other_targets(self):
        self.ss_text = ""
        rows = self.tick()
        hosts = {t["id"]: t["host"] for t in self.db.list_targets()}
        probed_hosts = {hosts[r.target_id] for r in rows}
        self.assertEqual(probed_hosts, {"192.168.1.1", "1.1.1.1", "8.8.8.8", "gateway.discord.gg"})
        self.assertFalse(any(t["kind"] == "game"
                             for t in self.db.list_targets() if t["id"] in {r.target_id for r in rows}))

    def test_idle_game_socket_not_evaluated(self):
        self.tick()
        second = self.tick()
        idle = self.row_for(second, IDLE_IP)
        self.assertTrue(idle.idle)
        self.assertEqual(idle.tier, "idle")
        self.assertEqual(idle.lastrcv_ms, 31593)
        self.assertEqual(self.events(), [])
        self.assertFalse(self.row_for(second, MAIN_IP).idle)

    def test_idle_socket_on_first_observation_is_idle(self):
        rows = self.tick()
        self.assertTrue(self.row_for(rows, IDLE_IP).idle)
        self.assertTrue(self.row_for(rows, TLS_IP).idle)
        self.assertEqual(self.events(), [])

    def test_idle_socket_with_new_data_is_evaluated(self):
        self.tick()
        self.ss_text = FIXTURE.replace("data_segs_out:10 ", "data_segs_out:13 ")
        row = self.row_for(self.tick(), IDLE_IP)
        self.assertFalse(row.idle)
        self.assertNotEqual(row.tier, "idle")

    def test_passive_loss_from_retrans_delta(self):
        self.tick()
        self.ss_text = (FIXTURE.replace(" retrans:0/1 ", " retrans:0/3 ")
                        .replace("data_segs_out:32614", "data_segs_out:32814"))
        main = self.row_for(self.tick(), MAIN_IP)
        self.assertEqual(main.loss_pct, 1.0)
        self.assertEqual(main.retrans_total, 3)

    def test_socket_change_resets_deltas(self):
        self.tick()
        self.ss_text = (FIXTURE.replace("172.16.0.2:48702", "172.16.0.2:48999")
                        .replace(" retrans:0/1 ", " retrans:0/9 "))
        main = self.row_for(self.tick(), MAIN_IP)
        self.assertIsNone(main.loss_pct)  # yeni soket: fark sıfırdan başlar

    def test_main_connection_lost_event(self):
        self.tick()
        self.ss_text = _without_peer(FIXTURE, MAIN_IP)
        rows = self.tick()
        [event] = self.events("connection")
        self.assertIn("Oyun ana bağlantısı kapandı", event["detail"])
        self.assertIn(MAIN_IP, event["detail"])
        self.assertEqual(event["target_id"], self.tid(MAIN_IP))
        self.assertNotIn(self.tid(MAIN_IP), {r.target_id for r in rows})
        self.tick()
        self.assertEqual(len(self.events("connection")), 1)  # tekrar yazılmaz

    def test_warp_change_event(self):
        first = self.tick()
        self.warp_state = "disconnected"
        self.advance(WARP_REFRESH_S)
        rows = self.mon.tick()
        [event] = self.events("warp")
        self.assertEqual(event["detail"], "WARP durumu: Bağlı → Bağlı değil")
        self.assertIsNone(event["target_id"])
        self.assertEqual({r.warp for r in first}, {"connected"})
        self.assertEqual({r.warp for r in rows}, {"disconnected"})
        self.assertEqual(self.mon.warp_status(), "disconnected")

    def test_warp_not_reread_before_refresh_interval(self):
        self.tick()
        self.warp_state = "disconnected"
        rows = self.tick(advance=2.0)
        self.assertEqual({r.warp for r in rows}, {"connected"})
        self.assertEqual(self.events("warp"), [])


class MonitorSparseTrafficTest(MonitorTestBase):
    """I1: seyrek trafikli oyun bağlantısı bayat rttvar yüzünden sahte olay açmaz."""

    PEER, PORT = "216.107.254.84", 443

    def _line(self, segs, lastrcv):
        return _game_line(self.PEER, self.PORT, rtt="127.5/168.2", lastrcv=lastrcv,
                          segs=segs)

    def test_min_eval_segs_constant(self):
        self.assertEqual(MIN_EVAL_SEGS, 3)

    def test_heartbeat_of_one_segment_per_tick_is_idle_without_events(self):
        self.ss_text = self._line(7, 15_000)       # ilk gözlem: sessiz -> boşta
        self.assertTrue(self.row_for(self.tick(), self.PEER).idle)
        for segs in (8, 9, 10, 11):                 # her turda 1 parça, lastrcv taze
            self.ss_text = self._line(segs, 2000)
            row = self.row_for(self.tick(), self.PEER)
            self.assertTrue(row.idle, segs)
            self.assertEqual(row.tier, "idle")
            self.assertEqual((row.rtt_ms, row.jitter_ms, row.data_segs_out, row.lastrcv_ms),
                             (127.5, 168.2, segs, 2000))   # ham alanlar aynen saklanır
        self.assertEqual(self.events(), [])

    def test_two_segments_still_idle_three_evaluated_and_opens_event(self):
        self.ss_text = self._line(7, 15_000)
        self.tick()
        self.ss_text = self._line(9, 2000)          # fark 2 < 3
        self.assertTrue(self.row_for(self.tick(), self.PEER).idle)
        self.assertEqual(self.events(), [])
        self.ss_text = self._line(12, 2000)         # fark 3 -> değerlendirilir
        row = self.row_for(self.tick(), self.PEER)
        self.assertFalse(row.idle)
        self.assertEqual(row.tier, "red")           # rttvar 168.2 >= kırmızı titreme eşiği
        [event] = self.events("jitter_ms")
        self.assertEqual(event["target_id"], self.tid(self.PEER))
        self.assertIsNone(event["end_ms"])

    def test_busy_connection_back_to_heartbeat_closes_event(self):
        self.ss_text = self._line(7, 15_000)
        self.tick()
        self.ss_text = self._line(20, 100)
        self.tick()
        [event] = self.events("jitter_ms")
        self.assertIsNone(event["end_ms"])
        self.ss_text = self._line(21, 2000)         # tekrar kalp atışı -> boşta
        self.assertTrue(self.row_for(self.tick(), self.PEER).idle)
        [event] = self.events("jitter_ms")
        self.assertEqual(event["end_ms"], int(self.now * 1000))

    def test_first_observation_rule_is_unchanged(self):
        stale = _game_line(self.PEER, self.PORT, rtt="127.5/168.2", lastrcv=10_001, segs=7)
        fresh = _game_line("203.0.113.9", 443, rtt="10.0/1.0", lastrcv=500, segs=50)
        self.ss_text = stale + fresh
        rows = self.tick()
        self.assertTrue(self.row_for(rows, self.PEER).idle)           # lastrcv > 10 s
        self.assertFalse(self.row_for(rows, "203.0.113.9").idle)      # taze ilk gözlem


class MonitorMainConnectionStallTest(MonitorTestBase):
    """N1: ana bağlantıda gerçek donma (az veri, uzayan lastrcv) boşta sayılmaz."""

    PEER, PORT = "193.202.112.94", 13328

    def _line(self, segs, lastrcv, rtt):
        return _game_line(self.PEER, self.PORT, rtt=rtt, lastrcv=lastrcv, segs=segs)

    def test_main_stall_stays_evaluated_and_is_one_event(self):
        self.ss_text = self._line(1000, 500, "20.0/5.0")
        self.row_for(self.tick(), self.PEER)
        stall = [(1000, 791, "3713.0/900.0"), (1001, 2500, "4200.0/1100.0"),
                 (1001, 4500, "4600.0/1300.0"), (1002, 6500, "4900.0/1400.0"),
                 (1002, 8000, "5000.0/1400.0"), (1002, 8985, "5028.0/1500.0"),
                 (1003, 9985, "5100.0/1500.0")]
        with mock.patch.object(self.mon._events, "close_target",
                               wraps=self.mon._events.close_target) as closer:
            for segs, lastrcv, rtt in stall:
                self.ss_text = self._line(segs, lastrcv, rtt)
                row = self.row_for(self.tick(), self.PEER)
                self.assertFalse(row.idle, (segs, lastrcv))
                self.assertEqual(row.tier, "red", (segs, lastrcv))
            closer.assert_not_called()
        [event] = [e for e in self.events("latency_ms") if e["target_id"] == self.tid(self.PEER)]
        self.assertIsNone(event["end_ms"])           # donma boyunca tek açık olay
        self.assertEqual(len(self.events("jitter_ms")), 1)
        self.ss_text = self._line(1100, 40, "20.0/5.0")   # toparlandı
        self.tick()
        [event] = [e for e in self.events("latency_ms") if e["target_id"] == self.tid(self.PEER)]
        self.assertIsNotNone(event["end_ms"])

    def test_main_connection_that_really_goes_quiet_is_idle(self):
        self.ss_text = self._line(1000, 500, "20.0/5.0")
        self.tick()
        self.ss_text = self._line(1000, 15_000, "3000.0/900.0")   # fark 0, sessiz > 10 sn
        row = self.row_for(self.tick(), self.PEER)
        self.assertTrue(row.idle)
        self.assertEqual(self.events(), [])

    def test_main_first_observation_rule(self):
        self.ss_text = self._line(1000, 15_000, "3000.0/900.0")
        self.assertTrue(self.row_for(self.tick(), self.PEER).idle)

    def test_main_port_follows_settings(self):
        self.db.save_setting_blob({**self.mon.settings(), "game_main_port": 443})
        self.ss_text = _game_line("216.107.254.84", 443, rtt="127.5/168.2", lastrcv=2000, segs=7)
        self.tick()
        self.ss_text = _game_line("216.107.254.84", 443, rtt="127.5/168.2", lastrcv=2000, segs=8)
        self.assertFalse(self.row_for(self.tick(), "216.107.254.84").idle)   # artık ana bağlantı


class MonitorActiveTest(MonitorTestBase):
    def test_active_rate_limit(self):
        self.mon.update_settings({"interval_s": 1})
        self.tick(advance=1)
        self.tick(advance=1)
        self.assertEqual(self.calls["tcp"].count(DISCORD_IP), 1)
        self.assertEqual(self.calls["icmp"].count("192.168.1.1"), 2)

    def test_public_target_probed_again_after_min_interval(self):
        self.tick()
        self.tick()
        self.assertEqual(self.calls["tcp"].count(DISCORD_IP), 2)

    def test_active_probe_skips_game_peer_ip(self):
        self.resolve_map["gateway.discord.gg"] = MAIN_IP
        rows = self.tick()
        self.assertNotIn(MAIN_IP, self.calls["tcp"])
        self.assertNotIn(self.tid("gateway.discord.gg"), {r.target_id for r in rows})

    def test_unresolvable_host_writes_failed_row(self):
        del self.resolve_map["gateway.discord.gg"]
        row = self.row_for(self.tick(), "gateway.discord.gg")
        self.assertFalse(row.ok)
        self.assertIsNone(row.rtt_ms)
        self.assertEqual(self.calls["tcp"], [])

    def test_failed_probe_counts_as_loss(self):
        self.dns_fail["1.1.1.1"] = [False, True, False, False]
        rows = [self.row_for(self.tick(), "1.1.1.1") for _ in range(4)]
        self.assertFalse(rows[1].ok)
        self.assertIsNone(rows[1].rtt_ms)
        self.assertEqual(rows[3].loss_pct, 25.0)

    def test_red_latency_opens_event(self):
        self.tcp_rtt = 900.0
        rows = self.tick()
        self.assertEqual(self.row_for(rows, "gateway.discord.gg").tier, "red")
        [event] = self.events("latency_ms")
        self.assertIsNone(event["end_ms"])
        self.tcp_rtt = 10.0
        self.tick()
        [event] = self.events("latency_ms")
        self.assertIsNotNone(event["end_ms"])

    def test_probe_exception_becomes_failed_probe(self):
        def boom(ip, port):
            raise ValueError("beklenmedik")
        self.mon._readers.tcp = boom
        with self.assertLogs("aion2_ag_izleyici", level="ERROR"):
            rows = self.tick()
        discord = self.row_for(rows, "gateway.discord.gg")
        self.assertFalse(discord.ok)
        self.assertEqual(len(rows), 7)  # 3 oyun + 4 aktif hedef; diğerleri yine ölçüldü
        self.assertTrue(self.row_for(rows, "1.1.1.1").ok)

    def test_game_peer_targets_are_not_upserted_every_tick(self):
        self.tick()
        with mock.patch.object(self.db, "upsert_target", wraps=self.db.upsert_target) as spy:
            self.tick()
            self.tick()
        spy.assert_not_called()

    def test_per_tick_writes_are_single_insert_and_mark_seen(self):
        self.tick()
        with mock.patch.object(self.db, "insert_measurements",
                               wraps=self.db.insert_measurements) as ins, \
                mock.patch.object(self.db, "mark_seen", wraps=self.db.mark_seen) as seen:
            rows = self.tick()
        ins.assert_called_once()
        seen.assert_called_once()
        self.assertEqual(len(ins.call_args.args[0]), len(rows))


class MonitorLossSampleCountTest(MonitorTestBase):
    """F3: kayıp, pencerede en az MIN_LOSS_SAMPLES örnek varken sınıflandırılır."""

    def test_constant(self):
        self.assertEqual(MIN_LOSS_SAMPLES, 5)

    def test_startup_failures_do_not_open_loss_events(self):
        self.dns_fail["1.1.1.1"] = [True] * 8
        host = "1.1.1.1"
        for n in range(1, MIN_LOSS_SAMPLES):
            row = self.row_for(self.tick(), host)
            self.assertEqual(row.loss_pct, 100.0, n)      # ham değer yine yazılır
            self.assertEqual(row.tier, "unknown", n)       # ama sınıflandırılmaz
            self.assertEqual(self.events("loss_pct"), [], n)
        row = self.row_for(self.tick(), host)              # 5. örnek
        self.assertEqual(row.tier, "red")
        [event] = self.events("loss_pct")
        self.assertEqual((event["worst_value"], event["target_id"]), (100.0, self.tid(host)))

    def test_latency_and_jitter_still_evaluated_before_enough_loss_samples(self):
        self.tcp_rtt = 900.0
        row = self.row_for(self.tick(), "gateway.discord.gg")   # 1. örnek
        self.assertEqual(row.tier, "red")
        self.assertEqual(len(self.events("latency_ms")), 1)
        self.assertEqual(self.events("loss_pct"), [])

    def test_passive_loss_needs_enough_samples_too(self):
        peer = "203.0.113.9"
        segs = 100
        retrans = 0

        def line():
            return _game_line(peer, 443, rtt="10.0/1.0", lastrcv=50, segs=segs,
                              retrans=f"0/{retrans}")

        self.ss_text = line()
        self.tick()                                          # taban (fark yok)
        losses = []
        for n in range(1, MIN_LOSS_SAMPLES + 1):
            segs += 100
            retrans += 50                                    # %33 kayıp
            self.ss_text = line()
            row = self.row_for(self.tick(), peer)
            losses.append(row.loss_pct)
            if n < MIN_LOSS_SAMPLES:
                self.assertNotEqual(row.tier, "red", n)
                self.assertEqual(self.events("loss_pct"), [], n)
        self.assertTrue(all(v and v > 10 for v in losses), losses)
        self.assertEqual(row.tier, "red")
        self.assertEqual(len(self.events("loss_pct")), 1)


class MonitorMonotonicClockTest(MonitorTestBase):
    """F1: aralık, hız sınırı, WARP yenileme ve temizlik tekdüze saatle işler."""

    def test_row_timestamps_use_wall_clock(self):
        rows = self.tick()
        self.assertEqual({r.ts_ms for r in rows}, {int(self.now * 1000)})

    def test_wall_clock_step_back_does_not_freeze_public_probing(self):
        self.tick()
        before = self.calls["tcp"].count(DISCORD_IP)
        self.now -= 3600                 # NTP geri adımı
        self.mono += 2.0
        self.mon.tick()
        self.assertEqual(self.calls["tcp"].count(DISCORD_IP), before + 1)

    def test_wall_clock_step_forward_does_not_probe_early(self):
        self.tick()
        before = self.calls["tcp"].count(DISCORD_IP)
        self.now += 7200                 # ileri adım
        self.mono += 0.5                 # gerçekte yarım saniye geçti
        self.mon.tick()
        self.assertEqual(self.calls["tcp"].count(DISCORD_IP), before)

    def test_wall_clock_step_back_does_not_freeze_warp_refresh(self):
        self.tick()
        self.warp_state = "disconnected"
        self.now -= 3600
        self.mono += WARP_REFRESH_S
        rows = self.mon.tick()
        self.assertEqual({r.warp for r in rows}, {"disconnected"})
        [event] = self.events("warp")
        self.assertEqual(event["detail"], "WARP durumu: Bağlı → Bağlı değil")

    def test_warp_not_reread_when_only_wall_clock_jumps_forward(self):
        self.tick()
        self.warp_state = "disconnected"
        self.now += 3600
        self.mono += 1.0
        rows = self.mon.tick()
        self.assertEqual({r.warp for r in rows}, {"connected"})

    def test_purge_runs_by_monotonic_time(self):
        with mock.patch.object(self.db, "purge_old", wraps=self.db.purge_old) as purge:
            self.tick()
            self.assertEqual(purge.call_count, 1)
            self.now -= 10 * 3600        # geri adım: temizlik donmaz
            self.mono += monitor_mod.PURGE_EVERY_S
            self.mon.tick()
            self.assertEqual(purge.call_count, 2)
            self.now += 10 * 3600        # ileri adım: erken temizlik olmaz
            self.mono += 2.0
            self.mon.tick()
            self.assertEqual(purge.call_count, 2)

    def test_default_mono_is_time_monotonic(self):
        import inspect
        default = inspect.signature(Monitor.__init__).parameters["mono"].default
        self.assertIs(default, time.monotonic)


class MonitorTargetsTest(MonitorTestBase):
    def test_manual_target_rejects_game_peer(self):
        self.tick()
        with self.assertRaises(ValueError) as ctx:
            self.mon.add_manual_target("tcp", MAIN_IP, 13328, "")
        self.assertIn("pasif", str(ctx.exception))

    def test_manual_target_rejects_name_resolving_to_game_peer(self):
        self.tick()
        self.resolve_map["oyun.example.com"] = IDLE_IP
        with self.assertRaises(ValueError) as ctx:
            self.mon.add_manual_target("tcp", "oyun.example.com", 443, "x")
        self.assertIn("pasif", str(ctx.exception))

    def test_manual_target_validation(self):
        for port in (0, 70000, None, True, "443"):
            with self.assertRaises(ValueError) as ctx:
                self.mon.add_manual_target("tcp", "example.com", port, "")
            self.assertEqual(str(ctx.exception), "Geçersiz adres veya port.")
        tid = self.mon.add_manual_target("tcp", "example.com", 443, "")
        self.assertIsInstance(tid, int)
        added = [t for t in self.db.list_targets() if t["id"] == tid][0]
        self.assertEqual((added["name"], added["source"]), ("example.com:443", "manual"))

    def test_manual_target_invalid_hosts(self):
        for host in ("", " ", "a b", "ünlü.example.com", "999.1.1.1", "-x.com", "a..b",
                     "::1", "x" * 300, None, 5):
            with self.assertRaises(ValueError, msg=repr(host)) as ctx:
                self.mon.add_manual_target("icmp", host, None, "")
            self.assertEqual(str(ctx.exception), "Geçersiz adres veya port.")
        with self.assertRaises(ValueError):
            self.mon.add_manual_target("udp", "example.com", 53, "")

    def test_manual_dns_target_ignores_port_and_uses_name(self):
        tid = self.mon.add_manual_target("dns", "9.9.9.9", 53, "Quad9")
        added = [t for t in self.db.list_targets() if t["id"] == tid][0]
        self.assertEqual((added["name"], added["port"]), ("Quad9", None))
        rows = self.tick()
        self.assertIn(tid, {r.target_id for r in rows})
        self.assertIn("9.9.9.9", self.calls["dns"])


class MonitorRemoveTargetTest(MonitorTestBase):
    def test_remove_manual_target_evicts_cache_and_stops_measuring(self):
        tid = self.mon.add_manual_target("tcp", "192.0.2.10", 80, "Elle")
        self.assertIn(tid, {r.target_id for r in self.tick()})
        self.assertTrue(self.mon.remove_manual_target(tid))
        self.assertNotIn(tid, {t["id"] for t in self.db.list_targets(include_disabled=True)})
        # Silinen hedef için artık satır (öksüz kayıt) yazılmaz.
        self.assertNotIn(tid, {r.target_id for r in self.tick()})
        self.assertNotIn(tid, self.db.series_since(0))
        # Aynı hedef yeniden eklenince önbellekte eski kimlik kalmadığı için yeniden yaratılır.
        new_id = self.mon.add_manual_target("tcp", "192.0.2.10", 80, "Elle")
        self.assertNotEqual(new_id, tid)
        self.assertIn(new_id, {r.target_id for r in self.tick()})
        self.assertIn(new_id, {t["id"] for t in self.db.list_targets()})

    def test_remove_closes_open_event_and_keeps_target_name(self):
        tid = self.mon.add_manual_target("tcp", "192.0.2.10", 80, "Elle")
        self.tcp_rtt = 900.0
        self.tick()
        [event] = [e for e in self.events("latency_ms") if e["target_id"] == tid]
        self.assertIsNone(event["end_ms"])
        self.advance(3)
        self.assertTrue(self.mon.remove_manual_target(tid))
        [event] = [e for e in self.events("latency_ms") if e["detail"]]
        self.assertEqual(event["end_ms"], int(self.now * 1000))
        self.assertIsNone(event["target_id"])
        self.assertEqual(event["detail"], "Silinen hedef: Elle (192.0.2.10:80)")
        # Silinen hedefe yeni ihlal gelmez; bellek de temizdir: yeniden eklenince yeni olay açılır.
        new_id = self.mon.add_manual_target("tcp", "192.0.2.10", 80, "Elle")
        self.tick()
        mine = [e for e in self.events("latency_ms") if e["target_id"] == new_id]
        self.assertEqual(len(mine), 1)
        self.assertIsNone(mine[0]["end_ms"])

    def test_remove_refused_target_leaves_its_open_event_open(self):
        default_id = self.tid("gateway.discord.gg")
        self.tcp_rtt = 900.0
        self.tick()
        self.assertFalse(self.mon.remove_manual_target(default_id))
        [event] = [e for e in self.events("latency_ms") if e["target_id"] == default_id]
        self.assertIsNone(event["end_ms"])

    def test_remove_refuses_non_manual_and_unknown_targets(self):
        default_id = self.tid("1.1.1.1")
        self.assertFalse(self.mon.remove_manual_target(default_id))
        self.assertFalse(self.mon.remove_manual_target(99999))
        self.assertIn(default_id, {r.target_id for r in self.tick()})


class MonitorSettingsTest(MonitorTestBase):
    def test_settings_default_and_update_roundtrip(self):
        self.assertEqual(self.mon.settings(), merge_settings({}))
        new = self.mon.update_settings({"interval_s": 5})
        self.assertEqual(new["interval_s"], 5)
        self.assertEqual(self.mon.settings()["interval_s"], 5)
        self.assertEqual(self.db.get_setting_blob()["interval_s"], 5)

    def test_corrupt_settings_blob_falls_back_to_defaults(self):
        for blob in (["liste"], {"thresholds": {"latency_ms": 5}}, {"interval_s": "x"}):
            self.db.save_setting_blob(blob)
            with self.assertLogs("aion2_ag_izleyici", level="WARNING"):
                self.assertEqual(self.mon.settings(), merge_settings({}))
        with self.assertLogs("aion2_ag_izleyici", level="WARNING"):
            self.assertTrue(self.tick())  # tur çökmeden çalışır

    def test_unreadable_settings_json_falls_back(self):
        with mock.patch.object(self.db, "get_setting_blob", side_effect=ValueError("bozuk")):
            with self.assertLogs("aion2_ag_izleyici", level="WARNING"):
                self.assertEqual(self.mon.settings(), merge_settings({}))


class MonitorLifecycleTest(MonitorTestBase):
    def test_start_stop_thread(self):
        ticked = threading.Event()
        self.mon._readers.ss = lambda: (ticked.set(), "")[1]
        self.mon.start()
        self.addCleanup(self.mon.stop)
        self.assertTrue(self.mon.is_running())
        self.assertTrue(ticked.wait(2.0))
        started = time.monotonic()
        self.mon.stop()
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertFalse(self.mon.is_running())

    def test_loop_survives_tick_errors(self):
        second_tick = threading.Event()
        calls = []

        def flaky_tick(_self):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("tur patladı")
            second_tick.set()
            return []

        fast = {**merge_settings({}), "interval_s": 0.02}
        with mock.patch.object(Monitor, "tick", flaky_tick), \
                mock.patch.object(Monitor, "settings", return_value=fast), \
                self.assertLogs("aion2_ag_izleyici", level="ERROR"):
            self.mon.start()
            self.assertTrue(second_tick.wait(2.0))  # hata sonrası döngü sürdü
            self.mon.stop()
        self.assertFalse(self.mon.is_running())

    def test_dangling_events_closed_on_init(self):
        tid = self.tid("1.1.1.1")
        self.db.open_event(tid, "latency_ms", "red", 1000, 300.0, 200.0, "")
        self.assertIsNone(self.events("latency_ms")[0]["end_ms"])
        Monitor(self.db, self._readers(), clock=lambda: self.now, mono=lambda: self.mono)
        self.assertIsNotNone(self.events("latency_ms")[0]["end_ms"])

    def test_stop_closes_open_events_and_forgets_them(self):
        self.tcp_rtt = 900.0
        self.tick()
        self.assertIsNone(self.events("latency_ms")[0]["end_ms"])
        self.advance(5)
        self.mon.stop()                              # Durdur: olay duraklamaya yayılmaz
        [event] = self.events("latency_ms")
        self.assertEqual(event["end_ms"], int(self.now * 1000))
        self.tick()                                  # Başlat sonrası ilk ihlal yeni olay açar
        events = self.events("latency_ms")
        self.assertEqual(len(events), 2)
        self.assertIsNone(events[0]["end_ms"])

    def test_stop_forgets_recently_closed_event(self):
        self.tcp_rtt = 900.0
        self.tick()
        self.tcp_rtt = 10.0
        self.tick()                                  # olay kapandı (hatırlanıyor)
        self.mon.stop()
        self.tcp_rtt = 900.0
        self.tick()                                  # 10 sn içinde ama durdurma araya girdi
        self.assertEqual(len(self.events("latency_ms")), 2)

    def test_shutdown_closes_open_events(self):
        self.tcp_rtt = 900.0
        self.tick()
        self.assertIsNone(self.events("latency_ms")[0]["end_ms"])
        self.mon.shutdown()
        self.assertIsNotNone(self.events("latency_ms")[0]["end_ms"])
        self.assertFalse(self.mon.is_running())


MAIN_PORT = 13328
OLD_MAIN_IP, NEW_MAIN_IP = "193.202.112.94", "193.202.112.130"


class MonitorMainGraceTest(MonitorTestBase):
    """Görev 13b: yeni kurulmuş ana bağlantı soketinin ilk MAIN_GRACE_S saniyesi değerlendirilmez."""

    def _main(self, rtt, lastrcv, segs, local_port=5000, peer=OLD_MAIN_IP, port=MAIN_PORT):
        return _game_line(peer, port, rtt=rtt, lastrcv=lastrcv, segs=segs,
                          local=f"172.16.0.2:{local_port}")

    def prime(self):
        """Monitörün ilk (başarılı) soket okuması: oyun yok; sonraki soketlerin yaşı bilinir."""
        self.ss_text = NON_GAME_TEXT
        self.tick()

    def diag(self, code="main_reconnect"):
        return [d for d in self.db.diagnostics_between(0, 10**13) if d["code"] == code]

    def test_constant(self):
        self.assertEqual(MAIN_GRACE_S, 15)

    def test_real_pattern_inside_grace_is_unknown_raw_values_kept_no_events(self):
        self.prime()
        # 2026-11-20 gerçek örüntüsü: yeni 4'lü, ilk satırlarda rtt 4461 -> 266 -> ~25,
        # veri farkı 0-1, lastrcv büyüyor.
        pattern = [("4461.0/1200.0", 800, 1000), ("266.0/300.0", 2800, 1001),
                   ("25.0/60.0", 4800, 1001), ("25.0/10.0", 6800, 1001),
                   ("24.0/9.0", 8800, 1001), ("25.0/9.0", 10_800, 1001)]
        rows = []
        for rtt, lastrcv, segs in pattern:
            self.ss_text = self._main(rtt, lastrcv, segs)
            rows.append(self.row_for(self.tick(), OLD_MAIN_IP))
        self.assertEqual([r.tier for r in rows], ["unknown"] * 6)
        self.assertEqual([r.idle for r in rows], [False] * 6)       # arayüzde "boşta" yazmaz
        self.assertEqual([r.rtt_ms for r in rows], [4461.0, 266.0, 25.0, 25.0, 24.0, 25.0])
        self.assertEqual([r.jitter_ms for r in rows], [1200.0, 300.0, 60.0, 10.0, 9.0, 9.0])
        self.assertEqual([r.lastrcv_ms for r in rows], [800, 2800, 4800, 6800, 8800, 10_800])
        self.assertEqual([r.data_segs_out for r in rows], [1000, 1001, 1001, 1001, 1001, 1001])
        self.assertEqual([r.retrans_total for r in rows], [0] * 6)
        self.assertEqual(self.events("latency_ms"), [])
        self.assertEqual(self.events("jitter_ms"), [])
        stored = self.db.conn.execute(
            "SELECT tier, idle FROM measurements WHERE target_id = ? ORDER BY ts_ms",
            (self.tid(OLD_MAIN_IP),)).fetchall()
        self.assertEqual(set(stored), {("unknown", 0)})

    def test_grace_rows_do_not_reach_event_tracker(self):
        self.prime()
        self.ss_text = self._main("4461.0/1200.0", 800, 1000)
        with mock.patch.object(self.mon._events, "observe",
                               wraps=self.mon._events.observe) as observe:
            self.tick()
            game_calls = [c for c in observe.call_args_list
                          if c.args[0] == self.tid(OLD_MAIN_IP)]
            self.assertEqual(game_calls, [])

    def test_after_grace_same_bad_value_opens_event(self):
        self.prime()
        bad = "4461.0/1200.0"
        self.ss_text = self._main(bad, 800, 1000)
        self.assertEqual(self.row_for(self.tick(), OLD_MAIN_IP).tier, "unknown")
        self.ss_text = self._main(bad, 2800, 1001)
        self.assertEqual(self.row_for(self.tick(12.0), OLD_MAIN_IP).tier,
                         "unknown")        # 14 sn: hâlâ geçiş süresi
        self.assertEqual(self.events("latency_ms"), [])
        self.ss_text = self._main(bad, 3800, 1002)
        row = self.row_for(self.tick(4.0), OLD_MAIN_IP)       # 16 sn: normal değerlendirme
        self.assertEqual(row.tier, "red")
        self.assertFalse(row.idle)
        [event] = [e for e in self.events("latency_ms") if e["target_id"] == self.tid(OLD_MAIN_IP)]
        self.assertIsNone(event["end_ms"])

    def test_grace_ends_at_exactly_main_grace_seconds(self):
        self.prime()
        self.ss_text = self._main("3000.0/900.0", 800, 1000)
        self.tick()
        self.ss_text = self._main("3000.0/900.0", 2000, 1001)
        self.assertEqual(self.row_for(self.tick(MAIN_GRACE_S - 0.5), OLD_MAIN_IP).tier, "unknown")
        self.ss_text = self._main("3000.0/900.0", 2500, 1002)
        self.assertEqual(self.row_for(self.tick(0.5), OLD_MAIN_IP).tier, "red")   # 15.0 sn

    def test_socket_present_at_first_read_gets_no_grace(self):
        self.ss_text = self._main("4461.0/1200.0", 800, 1000)
        row = self.row_for(self.tick(), OLD_MAIN_IP)          # monitörün ilk turu: yaşı bilinmez
        self.assertEqual(row.tier, "red")
        self.assertEqual(self.diag(), [])
        self.assertEqual(len(self.events("latency_ms")) >= 1, True)

    def test_first_failed_socket_read_does_not_count_as_first_read(self):
        self.ss_text = ""                                     # geçici boş okuma: ilk okuma sayılmaz
        self.tick()
        self.ss_text = self._main("4461.0/1200.0", 800, 1000)
        self.assertEqual(self.row_for(self.tick(), OLD_MAIN_IP).tier, "red")

    def test_new_main_socket_when_game_opens_while_monitoring_gets_grace(self):
        self.prime()
        self.ss_text = self._main("4461.0/1200.0", 800, 1000)
        row = self.row_for(self.tick(), OLD_MAIN_IP)
        self.assertEqual((row.tier, row.idle), ("unknown", False))
        [d] = self.diag()
        self.assertEqual(json.loads(d["evidence"])["onceki"], None)

    def test_established_socket_is_unaffected_and_same_tuple_never_restarts_grace(self):
        self.ss_text = self._main("20.0/5.0", 500, 1000)
        self.tick()
        for segs in (1100, 1200):
            self.ss_text = self._main("20.0/5.0", 500, segs)
            self.assertEqual(self.row_for(self.tick(30.0), OLD_MAIN_IP).tier, "ok")
        self.assertEqual(self.diag(), [])

    def test_non_main_connection_gets_no_grace(self):
        self.prime()
        peer = "216.107.254.84"
        self.ss_text = _game_line(peer, 443, rtt="4461.0/1200.0", lastrcv=800, segs=1000)
        row = self.row_for(self.tick(), peer)                 # yeni soket, ana olmayan
        self.assertEqual((row.tier, row.idle), ("red", False))
        self.assertEqual(self.diag(), [])

    def test_main_port_follows_settings_for_grace(self):
        self.db.save_setting_blob({**self.mon.settings(), "game_main_port": 443})
        self.prime()
        self.ss_text = _game_line("216.107.254.84", 443, rtt="4461.0/1200.0", lastrcv=800,
                                  segs=1000)
        self.assertEqual(self.row_for(self.tick(), "216.107.254.84").tier, "unknown")
        self.ss_text = _game_line(OLD_MAIN_IP, MAIN_PORT, rtt="4461.0/1200.0", lastrcv=800,
                                  segs=1000)
        self.assertEqual(self.row_for(self.tick(), OLD_MAIN_IP).tier, "red")   # artık ana değil

    def test_grace_follows_monotonic_clock_not_wall_clock(self):
        self.prime()
        self.ss_text = self._main("3000.0/900.0", 800, 1000)
        self.tick()
        self.now += 3600                                      # duvar saati ileri sıçradı
        self.ss_text = self._main("3000.0/900.0", 1500, 1001)
        self.mono += 2
        self.assertEqual(self.row_for(self.mon.tick(), OLD_MAIN_IP).tier, "unknown")
        self.mono += 20                                       # tekdüze saat geçişi bitirir
        self.now -= 7200                                      # duvar saati geri de gitse
        self.ss_text = self._main("3000.0/900.0", 1800, 1002)
        self.assertEqual(self.row_for(self.mon.tick(), OLD_MAIN_IP).tier, "red")

    def test_idle_rule_is_not_used_for_grace_even_when_old_rule_would_say_idle(self):
        self.prime()
        self.ss_text = self._main("3000.0/900.0", 12_000, 1000)    # ilk gözlem + sessiz
        row = self.row_for(self.tick(), OLD_MAIN_IP)
        self.assertEqual((row.tier, row.idle), ("unknown", False))

    def test_main_reconnect_row_fields_and_closes_when_grace_ends(self):
        self.ss_text = self._main("20.0/5.0", 500, 1000)
        self.tick()                                           # ilk tur: önceki ana soket
        self.ss_text = self._main("4461.0/1200.0", 800, 2000, local_port=5001, peer=NEW_MAIN_IP)
        self.tick()
        start_ms = int(self.now * 1000)
        [d] = self.diag()
        self.assertEqual((d["start_ms"], d["end_ms"]), (start_ms, None))
        self.assertEqual(d["summary"], f"Ana bağlantı değişti ({OLD_MAIN_IP}:{MAIN_PORT} → "
                                       f"{NEW_MAIN_IP}:{MAIN_PORT}); ilk 15 sn değerlendirilmedi.")
        self.assertEqual((d["warp"], d["worst_value"]), ("connected", 4461.0))
        for rtt, lastrcv in (("266.0/300.0", 2800), ("25.0/60.0", 4800), ("30.0/20.0", 6800)):
            self.ss_text = self._main(rtt, lastrcv, 2001, local_port=5001, peer=NEW_MAIN_IP)
            self.tick()
        self.assertIsNone(self.diag()[0]["end_ms"])           # grace sürüyor: satır açık
        self.ss_text = self._main("24.0/9.0", 9000, 2002, local_port=5001, peer=NEW_MAIN_IP)
        self.tick(10.0)                                       # grace bitti (kümülatif 16 sn)
        end_ms = int(self.now * 1000)
        [d] = self.diag()
        self.assertEqual(d["end_ms"], end_ms)
        self.assertEqual(json.loads(d["evidence"]), {
            "onceki": f"{OLD_MAIN_IP}:{MAIN_PORT}", "yeni": f"{NEW_MAIN_IP}:{MAIN_PORT}",
            "ilk_rtt_ms": 4461.0, "grace_icinde_en_yuksek_rtt_ms": 4461.0,
            "grace_satir_sayisi": 4, "grace_sonrasi_ilk_rtt_ms": 24.0})
        self.assertEqual(d["worst_value"], 4461.0)
        self.assertEqual(d["duration_s"], (end_ms - start_ms) / 1000.0)
        self.tick()
        self.assertEqual(len(self.diag()), 1)                 # ek satır yok

    def test_same_peer_new_local_port_is_also_a_new_main_connection(self):
        self.ss_text = self._main("20.0/5.0", 500, 1000)
        self.tick()
        self.ss_text = self._main("500.0/100.0", 500, 1000, local_port=5002)    # aynı eş, yeni yerel port
        row = self.row_for(self.tick(), OLD_MAIN_IP)
        self.assertEqual((row.tier, row.idle), ("unknown", False))
        [d] = self.diag()
        self.assertEqual(json.loads(d["evidence"])["onceki"], f"{OLD_MAIN_IP}:{MAIN_PORT}")
        self.assertEqual(json.loads(d["evidence"])["yeni"], f"{OLD_MAIN_IP}:{MAIN_PORT}")

    def test_second_change_during_grace_closes_first_row_and_opens_second(self):
        self.ss_text = self._main("20.0/5.0", 500, 1000)
        self.tick()
        self.ss_text = self._main("900.0/90.0", 500, 1000, local_port=5001)
        self.tick()
        self.ss_text = self._main("900.0/90.0", 500, 1000, local_port=5002)
        self.tick()
        rows = self.diag()
        self.assertEqual(len(rows), 2)
        self.assertEqual(len([r for r in rows if r["end_ms"] is None]), 1)

    def test_main_socket_vanishing_during_grace_closes_the_row(self):
        self.prime()
        self.ss_text = self._main("900.0/90.0", 500, 1000)
        self.tick()
        self.assertIsNone(self.diag()[0]["end_ms"])
        self.ss_text = NON_GAME_TEXT
        self.tick()
        self.assertEqual(self.diag()[0]["end_ms"], int(self.now * 1000))

    def test_stop_closes_open_main_reconnect_row(self):
        self.prime()
        self.ss_text = self._main("900.0/90.0", 500, 1000)
        self.tick()
        tick_ms = int(self.now * 1000)
        self.advance(3)
        self.mon.stop()
        self.assertEqual(self.diag()[0]["end_ms"], tick_ms)    # son ölçüm zamanı

    def test_shutdown_closes_open_main_reconnect_row(self):
        self.prime()
        self.ss_text = self._main("900.0/90.0", 500, 1000)
        self.tick()
        self.mon.shutdown()
        self.assertIsNotNone(self.diag()[0]["end_ms"])

    def test_grace_diagnostic_is_skipped_while_stopping_but_rows_still_written(self):
        self.prime()
        self.ss_text = self._main("900.0/90.0", 500, 1000)
        with mock.patch.object(Monitor, "_events_blocked", return_value=True):
            row = self.row_for(self.tick(), OLD_MAIN_IP)
        self.assertEqual(row.tier, "unknown")                  # satır yine yazılır
        self.assertEqual(self.diag(), [])
        self.assertEqual(self.events("latency_ms"), [])


class MonitorDiagnosticsFeedTest(MonitorTestBase):
    def captured(self):
        views = []
        real = self.mon._diagnosis.observe
        self.mon._diagnosis.observe = lambda view: (views.append(view), real(view))[1]
        return views

    def diag(self, code=None):
        rows = self.db.diagnostics_between(0, 10**13)
        return [d for d in rows if code is None or d["code"] == code]

    def test_tick_feeds_active_rows_only(self):
        views = self.captured()
        self.tick()
        [view] = views
        self.assertEqual(view.ts_ms, int(self.now * 1000))
        self.assertEqual(view.warp, "connected")
        self.assertEqual((view.router.host, view.router.ok), ("192.168.1.1", True))
        self.assertEqual([p.host for p in view.tcp], ["gateway.discord.gg"])
        self.assertEqual(sorted(p.host for p in view.dns), ["1.1.1.1", "8.8.8.8"])
        self.assertEqual(view.resolved, {"gateway.discord.gg": DISCORD_IP})
        # Oyun (aktif olmayan, pasif) hedefleri ve idle satırlar girdide yoktur.
        game_ids = {t["id"] for t in self.db.list_targets() if t["kind"] == "game"}
        self.assertTrue(game_ids)
        fed = {view.router.target_id} | {p.target_id for p in view.tcp + view.dns}
        self.assertTrue(fed.isdisjoint(game_ids))
        fed_hosts = {view.router.host} | {p.host for p in view.tcp + view.dns}
        self.assertTrue(fed_hosts.isdisjoint(GAME_IPS))

    def test_targets_skipped_by_rate_limit_are_not_in_the_view(self):
        views = self.captured()
        self.tick(0.5)                      # ilk tur
        self.tick(0.5)                      # genel hedefler hız sınırında: yalnızca router
        self.assertEqual([p.host for p in views[1].tcp], [])
        self.assertEqual(views[1].dns, ())
        self.assertEqual(views[1].router.host, "192.168.1.1")

    def test_unresolvable_name_is_not_a_tcp_stall_input_but_shows_in_resolved(self):
        self.resolve_map.pop("gateway.discord.gg")
        views = self.captured()
        self.tick()
        self.assertEqual(views[0].tcp, ())
        self.assertEqual(views[0].resolved, {"gateway.discord.gg": None})

    def test_manual_name_and_ip_targets_are_classified_by_kind(self):
        self.resolve_map["site.example"] = "198.51.100.7"
        self.mon.add_manual_target("tcp", "site.example", 443, "Site")
        self.mon.add_manual_target("tcp", "198.51.100.9", 80, "IP")
        self.mon.add_manual_target("icmp", "198.51.100.10", None, "Elle ping")
        views = self.captured()
        self.tick()
        view = views[0]
        self.assertEqual(sorted(p.host for p in view.tcp),
                         ["198.51.100.9", "gateway.discord.gg", "site.example"])
        self.assertEqual(view.router.host, "192.168.1.1")            # elle eklenen ping router değil
        self.assertEqual(view.resolved["site.example"], "198.51.100.7")
        self.assertNotIn("198.51.100.9", view.resolved)              # IP yazımı ad değildir

    def test_tcp_stall_through_the_monitor_opens_and_closes(self):
        self.tcp_rtt = 3000.0
        self.tick()
        self.tick()
        self.assertEqual(self.diag("tcp_stall_udp_ok"), [])
        self.tick()
        [row] = self.diag("tcp_stall_udp_ok")
        self.assertEqual(row["warp"], "connected")
        self.assertEqual(row["worst_value"], 3000.0)
        self.assertIsNone(row["end_ms"])
        self.tcp_rtt = 10.0
        for _ in range(3):
            self.tick()
        self.assertIsNotNone(self.diag("tcp_stall_udp_ok")[0]["end_ms"])

    def test_dns_sinkhole_through_the_monitor(self):
        self.resolve_map["gateway.discord.gg"] = "195.175.254.2"
        self.tick()
        [row] = self.diag("dns_sinkhole")
        self.assertIn("195.175.254.2", row["summary"])

    def test_diagnosis_error_never_breaks_the_tick(self):
        with mock.patch.object(self.mon._diagnosis, "observe", side_effect=RuntimeError("tanı")), \
                self.assertLogs("aion2_ag_izleyici", level="ERROR"):
            rows = self.tick()
        self.assertTrue(rows)
        self.assertEqual(len(self.db.series_since(0)), len(rows))
        self.assertTrue(self.tick())                                  # sonraki tur sağlam

    def test_view_building_error_never_breaks_the_tick(self):
        with mock.patch.object(Monitor, "_tick_view", side_effect=RuntimeError("görünüm")), \
                self.assertLogs("aion2_ag_izleyici", level="ERROR"):
            rows = self.tick()
        self.assertTrue(rows)

    def test_feed_skipped_while_stopping(self):
        with mock.patch.object(Monitor, "_events_blocked", return_value=True), \
                mock.patch.object(self.mon._diagnosis, "observe") as observe:
            rows = self.tick()
        observe.assert_not_called()
        self.assertTrue(rows)                                         # ölçüm satırları yine yazılır

    def test_dangling_diagnostics_closed_on_init(self):
        did = self.db.open_diagnostic("lan_down", 1000, "connected", "x", {})
        Monitor(self.db, self._readers(), clock=lambda: self.now, mono=lambda: self.mono)
        [row] = [d for d in self.diag() if d["id"] == did]
        self.assertIsNotNone(row["end_ms"])

    def test_stop_closes_open_diagnostics_with_last_measurement_time(self):
        self.tcp_rtt = 3000.0
        for _ in range(3):
            self.tick()
        tick_ms = int(self.now * 1000)
        self.assertIsNone(self.diag("tcp_stall_udp_ok")[0]["end_ms"])
        self.advance(5)
        self.mon.stop()
        self.assertEqual(self.diag("tcp_stall_udp_ok")[0]["end_ms"], tick_ms)
        self.tick()                    # Başlat sonrası sayaçlar sıfırdan: tek tur satır açmaz
        self.assertEqual(len(self.diag("tcp_stall_udp_ok")), 1)

    def test_stop_closes_diagnostics_even_when_tick_lock_is_stuck(self):
        self.tcp_rtt = 3000.0
        for _ in range(3):
            self.tick()
        with mock.patch.object(monitor_mod, "_STOP_LOCK_WAIT_S", 0.05):
            with self.mon._tick_lock:
                with self.assertLogs("aion2_ag_izleyici", level="WARNING"):
                    self.mon.stop()
        self.assertIsNotNone(self.diag("tcp_stall_udp_ok")[0]["end_ms"])

    def test_shutdown_closes_open_diagnostics(self):
        self.tcp_rtt = 3000.0
        for _ in range(3):
            self.tick()
        self.mon.shutdown()
        self.assertIsNotNone(self.diag("tcp_stall_udp_ok")[0]["end_ms"])

    def test_in_flight_tick_cannot_open_diagnostics_while_stopping(self):
        entered, gate = threading.Event(), threading.Event()
        self.tcp_rtt = 3000.0
        for _ in range(2):
            self.tick()                                     # 2 tur: bir sonraki açar
        calls = []

        def gated_tcp(ip, port):
            calls.append(ip)
            if len(calls) == 1:
                entered.set()
                gate.wait(10.0)
            return ProbeResult(True, 3000.0, None)

        self.mon._readers.tcp = gated_tcp
        self.addCleanup(gate.set)
        self.addCleanup(self.mon.stop)
        self.advance(ACTIVE_MIN_INTERVAL_S)
        self.mon.start()
        self.assertTrue(entered.wait(5.0))
        stopper = threading.Thread(target=self.mon.stop)
        with mock.patch.object(monitor_mod, "_STOP_JOIN_S", 0.05):
            stopper.start()
            deadline = time.monotonic() + 5
            while not self.mon._stop_event.is_set() and time.monotonic() < deadline:
                threading.Event().wait(0.005)
            threading.Event().wait(0.2)
        gate.set()
        stopper.join(15.0)
        self.mon._thread.join(5.0)
        self.assertEqual([d for d in self.diag() if d["end_ms"] is None], [])
        self.assertEqual(self.diag("tcp_stall_udp_ok"), [])


class MonitorDiagnosticsDisabledTest(MonitorTestBase):
    def test_monitor_works_when_database_has_no_diagnostics_feature(self):
        self.db.diagnostics_enabled = False         # göç başarısız olmuş veritabanı
        mon = Monitor(self.db, self._readers(), clock=lambda: self.now, mono=lambda: self.mono)
        self.assertIsNone(mon._diagnosis)
        self.now += 2
        self.mono += 2
        self.assertTrue(mon.tick())
        mon.stop()
        mon.shutdown()
        self.assertEqual(self.db.conn.execute("SELECT COUNT(*) FROM diagnostics").fetchone()[0], 0)


class NormalizeIpTest(unittest.TestCase):
    def test_normalize_ip(self):
        n = monitor_mod.normalize_ip
        self.assertEqual(n("193.202.112.94"), "193.202.112.94")
        self.assertEqual(n("::ffff:193.202.112.94"), "193.202.112.94")
        self.assertEqual(n("[::ffff:193.202.112.94]"), "193.202.112.94")
        self.assertEqual(n("::FFFF:C1CA:705E"), "193.202.112.94")
        self.assertEqual(n("fe80::1%eth0"), "fe80::1")
        self.assertEqual(n("2606:4700::1"), "2606:4700::1")
        self.assertEqual(n("  Gateway.Discord.GG "), "gateway.discord.gg")
        self.assertEqual(n("%%çöp"), "%%çöp")


class MonitorMappedAddressTest(MonitorTestBase):
    def test_ipv4_mapped_game_peer_is_never_probed_or_added(self):
        self.ss_text = _game_line("[::ffff:193.202.112.94]", 13328)
        self.resolve_map["gateway.discord.gg"] = MAIN_IP
        rows = self.tick()
        [game] = [t for t in self.db.list_targets() if t["kind"] == "game"]
        self.assertEqual(game["host"], MAIN_IP)  # tek yazım biçimi
        with self.assertRaises(ValueError) as ctx:
            self.mon.add_manual_target("tcp", MAIN_IP, 443, "")
        self.assertIn("pasif", str(ctx.exception))
        self.tick()
        probed = set(self.calls["tcp"]) | set(self.calls["dns"]) | set(self.calls["icmp"])
        self.assertNotIn(MAIN_IP, probed)
        self.assertNotIn(self.tid("gateway.discord.gg"), {r.target_id for r in rows})

    def test_mapped_spelling_from_resolver_is_not_probed(self):
        self.resolve_map["gateway.discord.gg"] = "::ffff:" + MAIN_IP
        rows = self.tick()
        self.assertNotIn(self.tid("gateway.discord.gg"), {r.target_id for r in rows})
        probed = set(self.calls["tcp"]) | set(self.calls["dns"]) | set(self.calls["icmp"])
        self.assertFalse({MAIN_IP, "::ffff:" + MAIN_IP} & probed)

    def test_both_spellings_of_one_peer_yield_one_row(self):
        self.ss_text = (_game_line("193.202.112.94", 13328)
                        + _game_line("[::ffff:193.202.112.94]", 13328, local="172.16.0.2:5001"))
        rows = self.tick()
        self.assertEqual(len([t for t in self.db.list_targets() if t["kind"] == "game"]), 1)
        self.assertEqual(len([r for r in rows if r.target_id == self.tid(MAIN_IP)]), 1)

    def test_target_added_before_game_peer_is_skipped_once_peer_appears(self):
        self.ss_text = NON_GAME_TEXT
        tid = self.mon.add_manual_target("tcp", "203.0.113.7", 443, "Önce")
        self.tick()
        self.assertEqual(self.calls["tcp"].count("203.0.113.7"), 1)
        self.ss_text = NON_GAME_TEXT + _game_line("[::ffff:203.0.113.7]", 443)
        rows = self.tick()
        self.tick()
        self.assertEqual(self.calls["tcp"].count("203.0.113.7"), 1)
        self.assertNotIn(tid, {r.target_id for r in rows})

    def test_game_targets_from_db_are_known_at_startup(self):
        db2 = Database(Path(self._tmp.name) / "ikinci.db")
        self.addCleanup(db2.close)
        db2.upsert_target("game", MAIN_IP, 13328, "Oyun ana bağlantısı", "auto")
        old = db2.upsert_target("game", "::ffff:" + TLS_IP, 443, "Oyun bağlantısı", "auto")
        db2.conn.execute("UPDATE targets SET enabled = 0 WHERE id = ?", (old,))
        db2.conn.commit()
        self.ss_text = ""
        mon2 = Monitor(db2, self._readers(), clock=lambda: self.now, mono=lambda: self.mono)
        mon2.ensure_default_targets()
        for ip in (MAIN_IP, TLS_IP):
            with self.assertRaises(ValueError) as ctx:
                mon2.add_manual_target("tcp", ip, 443, "")
            self.assertIn("pasif", str(ctx.exception))
        self.resolve_map["gateway.discord.gg"] = TLS_IP
        self.advance(2)
        mon2.tick()
        probed = set(self.calls["tcp"]) | set(self.calls["dns"]) | set(self.calls["icmp"])
        self.assertTrue(probed)
        self.assertFalse(probed & {MAIN_IP, TLS_IP})


class MonitorGameEventClosingTest(MonitorTestBase):
    def _open_tls_event(self):
        self.ss_text = TLS_ACTIVE
        self.tick()
        [event] = self.events("latency_ms")
        self.assertIsNone(event["end_ms"])
        self.assertEqual(event["target_id"], self.tid(TLS_IP))

    def test_event_closed_when_non_main_socket_disappears(self):
        self._open_tls_event()
        self.ss_text = _without_peer(TLS_ACTIVE, TLS_IP)
        self.tick()
        [event] = self.events("latency_ms")
        self.assertEqual(event["end_ms"], int(self.now * 1000))
        self.assertEqual(self.events("connection"), [])  # ana bağlantı değil, hâlâ var

    def test_event_closed_when_socket_turns_idle(self):
        self._open_tls_event()
        self.ss_text = TLS_IDLE
        rows = self.tick()
        self.assertTrue(self.row_for(rows, TLS_IP).idle)
        [event] = self.events("latency_ms")
        self.assertEqual(event["end_ms"], int(self.now * 1000))


class MonitorEmptySsTest(MonitorTestBase):
    def test_single_empty_read_is_transient(self):
        self.tick()
        self.ss_text = ""
        rows = self.tick()
        self.assertNotIn(self.tid(MAIN_IP), {r.target_id for r in rows})
        self.assertEqual(self.events("connection"), [])
        self.assertTrue(rows)  # aktif hedefler sürdü
        self.ss_text = (FIXTURE.replace(" retrans:0/1 ", " retrans:0/3 ")
                        .replace("data_segs_out:32614", "data_segs_out:32814"))
        main = self.row_for(self.tick(), MAIN_IP)
        self.assertEqual(main.loss_pct, 1.0)  # taban korundu

    def test_three_empty_reads_close_connection(self):
        self.tick()
        self.ss_text = ""
        self.tick()
        self.tick()
        self.assertEqual(self.events("connection"), [])
        self.tick()
        [event] = self.events("connection")
        self.assertIn("Oyun ana bağlantısı kapandı", event["detail"])

    def test_non_empty_text_resets_empty_counter(self):
        self.tick()
        self.ss_text = ""
        self.tick()
        self.tick()
        self.ss_text = FIXTURE
        self.tick()
        self.ss_text = ""
        self.tick()
        self.tick()
        self.assertEqual(self.events("connection"), [])


class MonitorStopRaceTest(MonitorTestBase):
    """N2: Durdur'a basıldığında süren tur sonradan olay açmaz."""

    def _wait_for(self, predicate, seconds=5.0):
        deadline = time.monotonic() + seconds
        while not predicate():
            if time.monotonic() >= deadline:
                self.fail("beklenen durum oluşmadı")
            threading.Event().wait(0.005)

    def test_stop_during_inflight_breaching_tick_leaves_no_open_event(self):
        entered, gate = threading.Event(), threading.Event()
        calls = []

        def gated_tcp(ip, port):
            calls.append(ip)
            if len(calls) == 1:
                entered.set()
                gate.wait(10.0)
            return ProbeResult(True, 900.0, None)      # kırmızı gecikme

        self.mon._readers.tcp = gated_tcp
        self.addCleanup(gate.set)
        self.addCleanup(self.mon.stop)
        self.mon.start()
        self.assertTrue(entered.wait(5.0))              # tur probun içinde
        stopper = threading.Thread(target=self.mon.stop)
        with mock.patch.object(monitor_mod, "_STOP_JOIN_S", 0.05):   # bekleme kısa: tur sürerken geçilir
            stopper.start()
            self._wait_for(self.mon._stop_event.is_set)
            threading.Event().wait(0.2)                 # stop() bekleme süresini geçmiş olsun
        gate.set()                                      # tur şimdi bitebilir
        stopper.join(15.0)
        self.assertFalse(stopper.is_alive())
        thread = self.mon._thread
        thread.join(5.0)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.events("latency_ms"), [])           # tur olay açmadı
        self.assertEqual([e for e in self.events() if e["end_ms"] is None], [])
        # Tur ölçüm satırlarını yine de yazdı.
        self.assertTrue(self.db.series_since(0))
        # Başlat sonrası her şey normal: sonraki ihlal olağan bir olay açar.
        self.advance(ACTIVE_MIN_INTERVAL_S)             # sahte saat: hız sınırı dolsun
        self.mon.start()
        self._wait_for(lambda: self.events("latency_ms"))
        [event] = self.events("latency_ms")
        self.assertIsNone(event["end_ms"])
        self.mon.stop()
        self.assertIsNotNone(self.events("latency_ms")[0]["end_ms"])

    def test_stop_gives_up_waiting_for_a_stuck_tick_but_still_closes_events(self):
        self.tcp_rtt = 900.0
        self.tick()                                    # açık olay
        self.assertIsNone(self.events("latency_ms")[0]["end_ms"])
        with mock.patch.object(monitor_mod, "_STOP_LOCK_WAIT_S", 0.05):
            with self.mon._tick_lock:                  # takılmış tur
                with self.assertLogs("aion2_ag_izleyici", level="WARNING"):
                    self.mon.stop()                    # asılmaz, uyarır
        self.assertIsNotNone(self.events("latency_ms")[0]["end_ms"])


class MonitorRestartTest(MonitorTestBase):
    def test_start_right_after_stop_mid_tick_keeps_monitoring(self):
        entered, gate = threading.Event(), threading.Event()
        ss_calls, second_tick = [], threading.Event()
        first = []

        def slow_tcp(ip, port):
            if not first:
                first.append(1)
                entered.set()
                gate.wait(5.0)
            return ProbeResult(True, 10.0, None)

        def counting_ss():
            ss_calls.append(1)
            if len(ss_calls) >= 2:
                second_tick.set()
            return ""

        self.mon._readers.tcp = slow_tcp
        self.mon._readers.ss = counting_ss
        self.addCleanup(self.mon.stop)
        self.addCleanup(gate.set)
        self.mon.start()
        self.assertTrue(entered.wait(2.0))
        threading.Timer(1.5, gate.set).start()
        self.mon.stop()
        self.assertFalse(self.mon.is_running())  # durdurma istendi
        self.mon.start()                         # eski tur bitene kadar bekler
        self.assertTrue(self.mon.is_running())
        self.assertTrue(second_tick.wait(3.0))
        workers = [t for t in threading.enumerate() if t.name == "ag-izleyici-olcum"]
        self.assertEqual(len(workers), 1)

    def test_start_when_running_is_noop(self):
        self.mon.start()
        self.addCleanup(self.mon.stop)
        thread = self.mon._thread
        self.mon.start()
        self.assertIs(self.mon._thread, thread)


def _flow_line(peer, port, rx, acked, lastrcv=17, segs=100, local="172.16.0.2:5000",
               rtt="20.0/5.0", lastsnd=28, minrtt="8.7", rate="2000000bps",
               users='("GameThread",pid=84298,fd=2),("wineserver",pid=84184,fd=3)') -> str:
    """Bayt sayaçları, lastsnd, minrtt ve delivery_rate taşıyan tek oyun soketi."""
    return (f'ESTAB      0      0   {local}   {peer}:{port} users:({users})\n'
            f'\t cubic rtt:{rtt} bytes_acked:{acked} bytes_received:{rx} data_segs_out:{segs} '
            f'lastsnd:{lastsnd} lastrcv:{lastrcv} minrtt:{minrtt} delivery_rate {rate} '
            f'retrans:0/0\n')


class FakeHostSampler:
    """HostSampler yerine: 10 sn aralık kuralı, kuyruktan örnek, çağrı kaydı."""

    def __init__(self, **overrides):
        self.overrides = overrides
        self.last_mono = None
        self.pids_seen = []

    def due(self, mono_s):
        return self.last_mono is None or mono_s - self.last_mono >= 10.0

    def sample(self, ts_ms, game_pids):
        self.last_mono = self._mono()
        self.pids_seen.append(list(game_pids))
        values = dict(ts_ms=ts_ms, iface="eth0", cpu_psi=1.0, mem_psi=0.0, io_psi=0.0,
                      rx_bps=1000.0, tx_bps=500.0, rx_err=0, rx_drop=0, tx_err=0, tx_drop=0,
                      game_cpu_pct=10.0, game_state="S", gpu_util_pct=5.0, gpu_temp_c=50.0,
                      gpu_clock_mhz=300.0, disk_busy_pct=5.0)
        values.update(self.overrides)
        return HostSample(**values)

    _mono = staticmethod(lambda: 0.0)


class MonitorFaz2TestBase(MonitorTestBase):
    def make_monitor(self, sampler=None, db=None):
        if sampler is not None:
            sampler._mono = lambda: self.mono
        mon = Monitor(db or self.db, self._readers(), clock=lambda: self.now,
                      mono=lambda: self.mono, host_sampler=sampler,
                      suspended=lambda: self.suspended)
        mon.ensure_default_targets()
        return mon

    def alerts(self, layer=None, metric=None):
        return [a for a in self.db.alerts_between(0, 10**13)
                if (layer is None or a["layer"] == layer)
                and (metric is None or a["metric"] == metric)]

    def flow(self):
        cur = self.db.conn.execute(
            "SELECT ts_ms, target_id, bytes_in, bytes_out, in_bps, out_bps, lastsnd_ms, "
            "minrtt_ms, delivery_bps FROM game_flow ORDER BY id")
        return cur.fetchall()


class MonitorGameFlowTest(MonitorFaz2TestBase):
    PEER, PORT = "193.202.112.94", 13328

    def line(self, rx, acked, local="172.16.0.2:5000", **kw):
        return _flow_line(self.PEER, self.PORT, rx, acked, local=local, **kw)

    def test_game_flow_rows_with_rates(self):
        self.ss_text = self.line(1000, 400)
        self.tick()
        self.ss_text = self.line(2000, 900, lastsnd=30, minrtt="9.5", rate="3000000bps")
        self.tick(2.0)
        first, second = [r for r in self.flow() if r[1] == self.tid(self.PEER)]
        main_id = self.tid(self.PEER)
        self.assertEqual(first, (int((self.now - 2) * 1000), main_id, 1000, 400, None, None,
                                 28, 8.7, 2_000_000.0))
        self.assertEqual(second, (int(self.now * 1000), main_id, 2000, 900, 4000.0, 2000.0,
                                  30, 9.5, 3_000_000.0))

    def test_rate_resets_when_four_tuple_changes_or_counter_goes_back(self):
        self.ss_text = self.line(1000, 400)
        self.tick()
        self.ss_text = self.line(5000, 800, local="172.16.0.2:5001")   # yeni 4'lü
        self.tick()
        self.ss_text = self.line(6000, 900, local="172.16.0.2:5001")
        self.tick()
        self.ss_text = self.line(100, 950, local="172.16.0.2:5001")    # alınan sayaç geri gitti
        self.tick()
        rows = [r for r in self.flow() if r[1] == self.tid(self.PEER)]
        self.assertEqual([(r[4], r[5]) for r in rows],
                         [(None, None), (None, None), (4000.0, 400.0), (None, 200.0)])

    def test_game_flow_has_one_row_per_game_socket_and_none_for_manual_targets(self):
        self.tick()
        ids = {r[1] for r in self.flow()}
        self.assertEqual(ids, {self.tid(ip) for ip in GAME_IPS})

    def test_game_peers_between_and_ips_snapshot(self):
        self.tick()
        start = int(self.now * 1000)
        self.tick()
        self.assertEqual(self.mon.game_peers_between(start, start),
                         {(MAIN_IP, 13328), (TLS_IP, 443), (IDLE_IP, 443)})
        self.assertEqual(self.mon.game_peers_between(0, start - 1), set())
        snapshot = self.mon.game_ips_snapshot()
        self.assertEqual(snapshot, GAME_IPS)
        snapshot.add("1.2.3.4")
        self.assertNotIn("1.2.3.4", self.mon.game_ips_snapshot())


class MonitorAlertFeedTest(MonitorFaz2TestBase):
    PEER, PORT = "193.202.112.94", 13328

    def line(self, rx, lastrcv, segs=100, rtt="20.0/5.0", local="172.16.0.2:5000"):
        return _flow_line(self.PEER, self.PORT, rx, 100, lastrcv=lastrcv, segs=segs, rtt=rtt,
                          local=local)

    def test_main_silence_alert_opens_red_at_3000ms_even_when_idle(self):
        self.ss_text = self.line(1000, 500)
        self.tick()
        self.assertEqual(self.alerts("main"), [])
        self.ss_text = self.line(1000, 3000)                     # veri yok, sessiz < 10 sn
        row = self.row_for(self.tick(), self.PEER)
        self.assertFalse(row.idle)
        [alert] = self.alerts("main", "silence_ms")
        self.assertEqual((alert["level"], alert["key"], alert["worst_value"]), ("red", "ana", 3000))
        self.ss_text = self.line(1000, 15_000, rtt="900.0/400.0")   # artık boşta
        row = self.row_for(self.tick(), self.PEER)
        self.assertTrue(row.idle)
        [alert] = self.alerts("main", "silence_ms")
        self.assertEqual(alert["worst_value"], 15_000)
        self.assertIsNone(alert["end_ms"])
        self.assertEqual(self.alerts("main", "latency_ms"), [])    # boştaki bayat RTT uyarı açmaz
        self.assertEqual(self.alerts("main", "jitter_ms"), [])

    def test_main_latency_jitter_and_loss_use_the_event_rules(self):
        self.ss_text = self.line(1000, 20)
        self.tick()
        self.ss_text = self.line(1100, 20, segs=110, rtt="200.0/60.0")
        self.tick()
        [latency] = self.alerts("main", "latency_ms")
        self.assertEqual((latency["level"], latency["worst_value"]), ("red", 200.0))
        self.assertEqual(self.alerts("main", "jitter_ms")[0]["level"], "red")
        # Kayıp, MIN_LOSS_SAMPLES doldurulana kadar beslenmez.
        self.assertEqual(self.alerts("main", "loss_pct"), [])
        for i in range(MIN_LOSS_SAMPLES + 1):
            self.ss_text = _flow_line(self.PEER, self.PORT, 1200 + i, 100, lastrcv=20,
                                      segs=120 + 10 * i, rtt="20.0/5.0").replace(
                "retrans:0/0", f"retrans:0/{5 * (i + 1)}")
            self.tick()
        self.assertTrue(self.alerts("main", "loss_pct"))

    def test_grace_samples_do_not_alert(self):
        self.ss_text = NON_GAME_TEXT
        self.tick()                                              # ilk okuma: oyun yok
        self.ss_text = self.line(1000, 5000, rtt="4461.0/1200.0")
        row = self.row_for(self.tick(), self.PEER)
        self.assertEqual(row.tier, "unknown")
        self.assertEqual(self.alerts("main"), [])
        self.ss_text = self.line(1000, 5000, rtt="4461.0/1200.0")
        self.tick(MAIN_GRACE_S + 1)                              # geçiş bitti: aynı değer uyarı açar
        self.assertTrue(self.alerts("main", "latency_ms"))

    def test_default_targets_feed_router_and_internet_layers(self):
        self.tcp_rtt = 500.0
        self.tick()
        [router] = self.alerts("router", "latency_ms")             # sahte ICMP 10 ms >= 5 ms
        self.assertEqual((router["key"], router["level"]), ("Ev router'ı", "yellow"))
        [discord] = self.alerts("internet", "latency_ms")
        self.assertEqual((discord["key"], discord["level"]), ("Discord", "red"))

    def test_side_and_manual_targets_do_not_alert(self):
        self.resolve_map["example.org"] = "93.184.216.34"
        self.mon.add_manual_target("tcp", "example.org", 443, "Elle eklenen")
        self.tcp_rtt = 500.0
        self.ss_text = (self.line(1000, 20) +
                        _flow_line(TLS_IP, 443, 10, 10, lastrcv=3000, segs=10, rtt="900.0/400.0",
                                   local="172.16.0.2:6000"))
        self.tick()
        self.ss_text = (self.line(1100, 20, segs=120) +
                        _flow_line(TLS_IP, 443, 20, 20, lastrcv=3500, segs=30, rtt="900.0/400.0",
                                   local="172.16.0.2:6000"))
        self.tick()
        keys = {(a["layer"], a["key"]) for a in self.alerts()}
        self.assertIn(("internet", "Discord"), keys)
        self.assertNotIn(("internet", "Elle eklenen"), keys)
        self.assertEqual({a["layer"] for a in self.alerts()} - {"router", "internet", "main"}, set())
        self.assertEqual(self.alerts("main"), [])         # yan bağlantı 3 sn sessiz ve 900 ms: uyarı yok

    def test_alert_closes_after_two_clear_samples(self):
        self.ss_text = self.line(1000, 3500)
        self.tick()
        self.ss_text = self.line(1000, 100)
        self.tick()
        self.tick()
        [alert] = self.alerts("main", "silence_ms")
        self.assertIsNotNone(alert["end_ms"])


class MonitorAlertLifecycleTest(MonitorFaz2TestBase):
    """Girdisi kaybolan uyarılar bayat kalmaz (Faz 1 olay yaşam döngüsünün karşılığı)."""
    PEER, PORT = "193.202.112.94", 13328

    def line(self, lastrcv, rtt="20.0/5.0", segs=100):
        return _flow_line(self.PEER, self.PORT, 1000, 100, lastrcv=lastrcv, segs=segs, rtt=rtt)

    def open_ends(self, layer=None, metric=None):
        return [a for a in self.alerts(layer, metric) if a["end_ms"] is None]

    def test_main_alerts_close_when_main_socket_disappears(self):
        self.ss_text = self.line(500)
        self.tick()
        self.ss_text = self.line(3500, rtt="200.0/60.0")
        self.tick()
        self.assertTrue(self.open_ends("main", "silence_ms"))
        self.assertTrue(self.open_ends("main", "latency_ms"))
        self.ss_text = NON_GAME_TEXT                       # ss başarılı, ana soket yok
        self.tick(3600.0)                                  # 1 saat sonra bile açık kalmaz
        closed_ms = int(self.now * 1000)
        self.assertEqual(self.open_ends("main"), [])
        for alert in self.alerts("main"):
            self.assertEqual(alert["end_ms"], closed_ms)

    def test_ss_read_failure_keeps_main_alerts_open(self):
        self.ss_text = self.line(3500)
        self.tick()
        self.ss_text = ""                                  # geçici boş okuma: tur atlanır
        self.tick()
        self.assertEqual(self.mon._tick_game, None)
        self.assertTrue(self.open_ends("main", "silence_ms"))

    def test_idle_main_closes_latency_jitter_loss_but_not_silence(self):
        self.ss_text = self.line(500)
        self.tick()
        self.ss_text = self.line(3000, rtt="200.0/60.0")   # veri yok, sessiz < 10 sn: boşta değil
        self.tick()
        self.assertEqual(len(self.open_ends("main")), 3)   # gecikme, titreme, sessizlik
        self.ss_text = self.line(15_000, rtt="200.0/60.0")   # artık boşta
        self.tick()
        closed_ms = int(self.now * 1000)
        self.assertEqual([a["metric"] for a in self.open_ends("main")], ["silence_ms"])
        self.assertEqual(self.alerts("main", "latency_ms")[0]["end_ms"], closed_ms)
        self.assertEqual(self.alerts("main", "jitter_ms")[0]["end_ms"], closed_ms)

    def test_default_target_that_is_no_longer_active_closes_its_alert(self):
        self.tcp_rtt = 500.0
        self.tick()
        self.assertTrue(self.open_ends("internet", "latency_ms"))
        self.db.conn.execute("UPDATE targets SET enabled = 0 WHERE name = 'Discord'")
        self.db.conn.commit()
        self.tick()
        closed_ms = int(self.now * 1000)
        self.assertEqual(self.alerts("internet", "latency_ms")[0]["end_ms"], closed_ms)
        self.assertTrue(self.open_ends("router", "latency_ms"))   # etkin hedefin uyarısı sürer

    def test_rate_limited_default_target_keeps_its_alert(self):
        self.tcp_rtt = 500.0
        self.tick()
        self.tick(0.5)                                     # hız sınırı: Discord bu turda ölçülmez
        self.assertTrue(self.open_ends("internet", "latency_ms"))


class MonitorHostFeedTest(MonitorFaz2TestBase):
    def host_rows(self):
        return self.db.conn.execute(
            "SELECT ts_ms, iface, cpu_psi FROM host_samples ORDER BY id").fetchall()

    def test_host_sample_written_every_10s_only(self):
        sampler = FakeHostSampler()
        self.mon = self.make_monitor(sampler)
        for _ in range(11):
            self.tick(2.0)
        self.assertEqual(len(self.host_rows()), 3)       # t=2, 12, 22 sn (11 tur x 2 sn)
        self.assertEqual(self.host_rows()[0][1:], ("eth0", 1.0))

    def test_only_game_process_pids_are_passed_to_the_sampler(self):
        sampler = FakeHostSampler()
        self.mon = self.make_monitor(sampler)
        self.tick()
        self.assertEqual(sampler.pids_seen, [[84298]])    # wineserver (84184) hariç

    def test_host_layers_and_nic_errors_per_minute_are_fed(self):
        sampler = FakeHostSampler(cpu_psi=60.0, mem_psi=6.0, io_psi=1.0, gpu_temp_c=90.0,
                                  rx_err=2, tx_drop=3)
        self.mon = self.make_monitor(sampler)
        self.tick(2.0)
        self.assertEqual(self.alerts("nic"), [])          # ilk örnekte artış yok: beslenmez
        self.tick(10.0)                                   # 10 sn sonra: 5 artış -> 30 / dk
        levels = {(a["layer"], a["metric"], a["key"]): (a["level"], a["worst_value"])
                  for a in self.alerts() if a["layer"] in ("host", "nic")}
        self.assertEqual(levels, {
            ("host", "cpu_psi", "bilgisayar"): ("red", 60.0),
            ("host", "mem_psi", "bilgisayar"): ("yellow", 6.0),
            ("host", "gpu_temp_c", "ekran kartı"): ("red", 90.0),
            ("nic", "errors_per_min", "eth0"): ("red", 30.0),
        })

    def test_io_psi_opens_no_alert_but_disk_busy_pct_does(self):
        sampler = FakeHostSampler(io_psi=99.0, disk_busy_pct=96.0)
        self.mon = self.make_monitor(sampler)
        self.tick(2.0)
        host = {(a["metric"], a["key"]): (a["level"], a["worst_value"])
                for a in self.alerts("host")}
        self.assertEqual(host, {("disk_busy_pct", "bilgisayar"): ("red", 96.0)})
        self.assertEqual(self.alerts("host", "io_psi"), [])
        # io_psi yine de kaydedilir (geçmişle karşılaştırma için).
        row = self.db.conn.execute("SELECT io_psi, disk_busy_pct FROM host_samples").fetchone()
        self.assertEqual(tuple(row), (99.0, 96.0))

    def test_disk_busy_pct_yellow_between_80_and_95(self):
        sampler = FakeHostSampler(disk_busy_pct=85.0)
        self.mon = self.make_monitor(sampler)
        self.tick(2.0)
        [alert] = self.alerts("host", "disk_busy_pct")
        self.assertEqual((alert["level"], alert["worst_value"]), ("yellow", 85.0))

    def test_nic_alert_closes_when_iface_changes(self):
        sampler = FakeHostSampler(rx_err=20)
        self.mon = self.make_monitor(sampler)
        self.tick(2.0)
        self.tick(10.0)
        [alert] = self.alerts("nic")
        self.assertEqual((alert["key"], alert["end_ms"]), ("eth0", None))
        sampler.overrides.update(iface="wlan0", rx_err=0)
        self.tick(10.0)
        self.assertEqual(self.alerts("nic")[0]["end_ms"], int(self.now * 1000))

    def test_gpu_temp_alert_closes_when_temperature_becomes_unreadable(self):
        sampler = FakeHostSampler(gpu_temp_c=90.0)
        self.mon = self.make_monitor(sampler)
        self.tick(2.0)
        self.assertIsNone(self.alerts("host", "gpu_temp_c")[0]["end_ms"])
        sampler.overrides.update(gpu_temp_c=None)
        self.tick(10.0)
        self.assertEqual(self.alerts("host", "gpu_temp_c")[0]["end_ms"], int(self.now * 1000))

    def test_no_sampler_still_feeds_game_flow_and_alerts(self):
        self.tick()
        self.assertTrue(self.flow())
        self.assertEqual(self.db.conn.execute("SELECT COUNT(*) FROM host_samples").fetchone()[0], 0)

    def test_sampler_error_does_not_break_tick_or_other_feeds(self):
        sampler = FakeHostSampler()
        sampler.sample = mock.Mock(side_effect=RuntimeError("örnek"))
        self.mon = self.make_monitor(sampler)
        with self.assertLogs("aion2_ag_izleyici", level="ERROR"):
            rows = self.tick()
        self.assertTrue(rows)
        self.assertTrue(self.flow())


class MonitorRedListenerTest(MonitorFaz2TestBase):
    def red_main(self, lastrcv):
        self.ss_text = _flow_line("193.202.112.94", 13328, 1000, 100, lastrcv=lastrcv)
        self.tick()

    def test_red_listener_called_once_per_alert_and_errors_swallowed(self):
        calls, good = [], []

        def bad(alert_id, ts_ms, layer):
            calls.append("bad")
            raise RuntimeError("dinleyici")

        self.mon.add_red_listener(bad)
        self.mon.add_red_listener(lambda a, t, layer: good.append((a, t, layer)))
        self.red_main(500)
        self.assertEqual(good, [])                         # henüz kırmızı yok
        with self.assertLogs("aion2_ag_izleyici", level="WARNING"):
            self.red_main(3000)
        [alert] = self.alerts("main", "silence_ms")
        self.assertEqual(good, [(alert["id"], int(self.now * 1000), "main")])
        self.assertEqual(calls, ["bad"])
        self.red_main(4000)                                # sürüyor: yeniden çağrılmaz
        self.assertEqual(len(good), 1)


class MonitorFaz2DisabledTest(MonitorFaz2TestBase):
    def test_faz2_disabled_db_keeps_faz1_behaviour(self):
        self.db.faz2_enabled = False
        sampler = FakeHostSampler()
        mon = self.make_monitor(sampler)
        self.assertIsNone(mon.alerts)
        self.now += 2
        self.mono += 2
        with mock.patch.object(Database, "insert_game_flow") as flow:
            rows = mon.tick()
        self.assertTrue(rows)
        flow.assert_not_called()
        self.assertEqual(sampler.pids_seen, [])
        mon.stop()
        mon.shutdown()
        self.assertEqual(self.db.conn.execute("SELECT COUNT(*) FROM game_flow").fetchone()[0], 0)
        self.assertEqual(self.db.conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0], 0)
        self.assertEqual(mon.game_peers_between(0, 10**13), set())

    def test_feed_error_does_not_break_tick(self):
        with mock.patch.object(Database, "insert_game_flow", side_effect=RuntimeError("akış")), \
                self.assertLogs("aion2_ag_izleyici", level="ERROR"):
            rows = self.tick()
        self.assertTrue(rows)
        self.assertEqual(len(self.db.series_since(0)), len(rows))
        self.assertTrue(self.alerts("router"))             # öbür beslemeler sürer
        self.assertTrue(self.tick())

    def test_alert_feed_error_does_not_break_tick(self):
        with mock.patch.object(self.mon.alerts, "observe", side_effect=RuntimeError("uyarı")), \
                self.assertLogs("aion2_ag_izleyici", level="ERROR"):
            rows = self.tick()
        self.assertTrue(rows)
        self.assertTrue(self.flow())

    def test_feed_skipped_while_stopping(self):
        sampler = FakeHostSampler()
        self.mon = self.make_monitor(sampler)
        with mock.patch.object(Monitor, "_events_blocked", return_value=True):
            rows = self.tick()
        self.assertTrue(rows)                              # ölçüm satırları yine yazılır
        self.assertEqual(self.flow(), [])
        self.assertEqual(self.alerts(), [])
        self.assertEqual(sampler.pids_seen, [])

    def test_stop_closes_open_alerts(self):
        self.ss_text = _flow_line("193.202.112.94", 13328, 1000, 100, lastrcv=3500)
        self.tick()
        self.assertIsNone(self.alerts("main", "silence_ms")[0]["end_ms"])
        tick_ms = int(self.now * 1000)
        self.advance(5)
        self.mon.stop()
        self.assertEqual([a["end_ms"] for a in self.alerts("main", "silence_ms")], [tick_ms])
        self.assertEqual([a for a in self.alerts() if a["end_ms"] is None], [])

    def test_shutdown_closes_open_alerts(self):
        self.tick()
        self.assertTrue([a for a in self.alerts() if a["end_ms"] is None])
        self.mon.shutdown()
        self.assertEqual([a for a in self.alerts() if a["end_ms"] is None], [])

    def test_dangling_alerts_closed_on_init(self):
        alert_id = self.db.open_alert("main", "silence_ms", "ana", "red", 1000, 4000.0, 3000.0)
        self.make_monitor()
        [row] = [a for a in self.alerts() if a["id"] == alert_id]
        self.assertIsNotNone(row["end_ms"])

    def test_flow_rates_do_not_span_a_stop_start_pause(self):
        self.ss_text = _flow_line("193.202.112.94", 13328, 1000, 100)
        self.tick()
        self.mon.stop()
        self.ss_text = _flow_line("193.202.112.94", 13328, 9000, 900)
        self.tick(120.0)
        rows = [r for r in self.flow() if r[1] == self.tid("193.202.112.94")]
        self.assertEqual([r[4] for r in rows], [None, None])


class MonitorFaz1EventsUnchangedTest(MonitorFaz2TestBase):
    def run_scenario(self, db, faz2):
        db.faz2_enabled = faz2
        now = [1_000_000.0]
        mono = [50_000.0]
        state = {"rtt": 10.0}
        readers = self._readers()
        readers.tcp = lambda ip, port: ProbeResult(True, state["rtt"], None)
        mon = Monitor(db, readers, clock=lambda: now[0], mono=lambda: mono[0],
                      host_sampler=FakeHostSampler() if faz2 else None)
        mon.ensure_default_targets()
        script = [(10.0, FIXTURE), (10.0, FIXTURE), (600.0, TLS_ACTIVE), (600.0, TLS_ACTIVE),
                  (10.0, FIXTURE), (10.0, FIXTURE), (10.0, _without_peer(FIXTURE, MAIN_IP)),
                  (10.0, FIXTURE)]
        for step, (rtt, text) in enumerate(script):
            state["rtt"] = 400.0 if step in (2, 3) else rtt
            readers.ss = lambda text=text: text
            now[0] += 2
            mono[0] += 2
            mon.tick()
        mon.stop()
        return db.events_between(0, 10**13), db.series_since(0)

    def test_faz1_events_unchanged(self):
        with tempfile.TemporaryDirectory() as other:
            plain_db = Database(Path(other) / "izleyici.db")
            self.addCleanup(plain_db.close)
            plain = self.run_scenario(plain_db, faz2=False)
            extended = self.run_scenario(self.db, faz2=True)
        self.assertTrue(plain[0])                          # senaryo gerçekten olay üretiyor
        self.assertEqual(extended, plain)


class MonitorSleepTest(MonitorFaz2TestBase):
    """Bilgisayar uykusu: sahte `suspended` saatiyle; uyku ağ arızası sayılmaz."""

    def setUp(self):
        super().setUp()
        self.router_ok = True

        def icmp(ip):
            self.calls["icmp"].append(ip)
            return ProbeResult(True, 1.0, None) if self.router_ok else \
                ProbeResult(False, None, "zaman aşımı")

        self.mon._readers.icmp = icmp

    def diag(self, code=None):
        return [d for d in self.db.diagnostics_between(0, 10**13)
                if code is None or d["code"] == code]

    def sleep(self, seconds: float, awake_s: float = ACTIVE_MIN_INTERVAL_S):
        """Uyku: duvar saati ve boot saati ilerler, tekdüze saat yalnızca uyanık kısımda."""
        self.suspended += seconds
        self.now += seconds + awake_s
        self.mono += awake_s
        return self.mon.tick()

    def router_rows(self, rows):
        router = self.tid("192.168.1.1")
        return [r for r in rows if r.target_id == router]

    def break_router(self) -> int:
        """Router 5 tur yanıtsız: lan_down tanısı, kayıp uyarısı ve olayı açık; son tur ms döner."""
        self.router_ok = False
        for _ in range(MIN_LOSS_SAMPLES):
            self.tick()
        self.assertIsNone(self.diag("lan_down")[0]["end_ms"])
        self.assertIsNone(self.alerts("router", "loss_pct")[0]["end_ms"])
        self.assertIsNone(self.events("loss_pct")[0]["end_ms"])
        return int(self.now * 1000)

    def test_first_tick_does_not_compare(self):
        self.suspended = 5000.0                 # açılıştan önceki uykular sayılmaz
        rows = self.tick()
        self.assertEqual(self.diag("host_sleep"), [])
        self.assertTrue(self.router_rows(rows))

    def test_increase_below_threshold_changes_nothing(self):
        last_ms = self.break_router()
        self.router_ok = True
        rows = self.sleep(SLEEP_MIN_S - 0.1)
        self.assertEqual(self.diag("host_sleep"), [])
        self.assertTrue(self.router_rows(rows))                    # aktif ölçüm sürüyor
        self.assertIsNone(self.diag("lan_down")[0]["end_ms"])      # tek iyi tur kapatmaz
        self.assertIsNone(self.alerts("router", "loss_pct")[0]["end_ms"])
        self.assertGreater(self.router_rows(rows)[0].loss_pct, 50)  # pencere taşınıyor
        for event in self.events("loss_pct"):
            self.assertNotEqual(event["end_ms"], last_ms)

    def test_sleep_closes_everything_at_last_tick_and_writes_host_sleep(self):
        last_ms = self.break_router()
        self.router_ok = True
        self.sleep(2400.0)
        wake_ms = int(self.now * 1000)
        self.assertEqual(self.diag("lan_down")[0]["end_ms"], last_ms)
        for alert in self.alerts("router"):
            self.assertEqual(alert["end_ms"], last_ms)
        [event] = self.events("loss_pct")
        self.assertEqual(event["end_ms"], last_ms)
        [row] = self.diag("host_sleep")
        self.assertEqual((row["start_ms"], row["end_ms"]), (last_ms, wake_ms))
        self.assertEqual(row["worst_value"], 2400.0)
        self.assertEqual(row["summary"],
                         "Bilgisayar uykudaydı (yaklaşık 40 dk); bu sürede ölçüm yapılmadı.")
        self.assertEqual(json.loads(row["evidence"]), {"uyku_sn": 2400.0})
        self.assertEqual([d for d in self.diag() if d["end_ms"] is None], [])

    def test_short_sleep_summary_uses_seconds(self):
        self.tick()
        self.sleep(SLEEP_MIN_S)
        [row] = self.diag("host_sleep")
        self.assertIn("yaklaşık 5 sn", row["summary"])

    def test_no_active_probes_for_30_seconds_after_wake_then_resume(self):
        self.tick()
        self.router_ok = False                   # ağ arayüzü uyanışta henüz hazır değil
        probes = len(self.calls["icmp"])
        rows = self.sleep(2400.0)
        game_ids = {t["id"] for t in self.db.list_targets() if t["kind"] == "game"}
        self.assertTrue(rows)
        self.assertTrue({r.target_id for r in rows} <= game_ids)   # oyun soketleri sürer
        for _ in range(int(RESUME_GRACE_S // ACTIVE_MIN_INTERVAL_S) - 2):
            rows = self.tick()
            self.assertEqual(self.router_rows(rows), [])
        self.assertEqual(len(self.calls["icmp"]), probes)          # yoklama da yapılmadı
        self.assertEqual(self.diag("lan_down"), [])                # tanıya girdi verilmedi
        self.assertEqual(self.alerts("router"), [])
        self.router_ok = True
        rows = self.tick(RESUME_GRACE_S)                           # süre doldu
        self.assertTrue(self.router_rows(rows))
        self.assertEqual(len(self.calls["icmp"]), probes + 1)

    def test_grace_uses_monotonic_clock(self):
        self.tick()
        self.sleep(600.0)
        self.now += 3600                         # duvar saati ileri atladı: süre dolmuş sayılmaz
        rows = self.tick()
        self.assertEqual(self.router_rows(rows), [])

    def test_loss_window_starts_empty_after_sleep(self):
        self.break_router()
        self.router_ok = True
        self.sleep(600.0)
        rows = self.tick(RESUME_GRACE_S)
        [router] = self.router_rows(rows)
        self.assertEqual((router.ok, router.loss_pct), (True, 0.0))  # uyku öncesi başarısızlar yok
        self.assertEqual(len(self.mon._active_state[router.target_id].oks), 1)

    def test_pause_is_not_a_sleep(self):
        self.tick()
        self.mon.stop()
        self.suspended += 600.0                  # duraklamada uyku oldu
        rows = self.tick()
        self.assertEqual(self.diag("host_sleep"), [])
        self.assertTrue(self.router_rows(rows))

    def test_in_flight_tick_while_stopping_writes_nothing(self):
        self.break_router()
        with mock.patch.object(Monitor, "_events_blocked", return_value=True):
            self.sleep(600.0)
        self.assertEqual(self.diag("host_sleep"), [])
        self.assertIsNone(self.diag("lan_down")[0]["end_ms"])      # Durdur kapatacak

    def test_stop_during_wake_tick_closes_at_the_last_tick_before_sleep(self):
        last_ms = self.break_router()
        with mock.patch.object(Monitor, "_events_blocked", return_value=True):
            self.sleep(2400.0)                   # Durdur sırasında süren uyanış turu
        self.mon.stop()
        self.assertEqual(self.diag("lan_down")[0]["end_ms"], last_ms)   # uykuya yayılmaz
        for alert in self.alerts("router"):
            self.assertEqual(alert["end_ms"], last_ms)

    def test_probes_resume_exactly_30_seconds_after_wake(self):
        self.tick()
        self.sleep(600.0)
        probes = len(self.calls["icmp"])
        rows = self.tick(RESUME_GRACE_S - 0.25)  # uyanış + 29,75 sn
        self.assertEqual(self.router_rows(rows), [])
        self.assertEqual(len(self.calls["icmp"]), probes)
        rows = self.tick(0.25)                   # uyanış + 30 sn
        self.assertTrue(self.router_rows(rows))
        self.assertEqual(len(self.calls["icmp"]), probes + 1)

    # oyun soketleri

    def game_text(self, lastrcv, segs, retrans):
        """Ana ve yan oyun soketi (aynı sayaçlarla)."""
        return (_game_line(MAIN_IP, 13328, rtt="45.0/5.0", lastrcv=lastrcv, segs=segs,
                           retrans=f"0/{retrans}")
                + _game_line(TLS_IP, 443, rtt="40.0/5.0", lastrcv=lastrcv, segs=segs,
                             retrans=f"0/{retrans}", local="172.16.0.2:6000"))

    def game_rows(self, rows):
        ids = {self.tid(MAIN_IP), self.tid(TLS_IP)}
        return [r for r in rows if r.target_id in ids]

    def test_socket_surviving_sleep_is_not_judged_until_it_receives_data(self):
        segs, retrans = 1000, 0
        for _ in range(8):                       # oyun açık, trafik normal
            segs += 20
            self.ss_text = self.game_text(20, segs, retrans)
            self.tick()
        self.assertEqual(self.alerts("main"), [])
        self.ss_text = self.game_text(2020, segs, retrans)
        game = self.game_rows(self.sleep(600.0))
        for k in range(1, 21):                   # 40 sn: hiç veri gelmiyor, yeniden gönderim sürüyor
            segs, retrans = segs + 1, retrans + 1
            self.ss_text = self.game_text(2020 + k * 2000, segs, retrans)
            game += self.game_rows(self.tick())
        self.assertEqual(len(game), 42)
        self.assertEqual({(r.tier, r.idle) for r in game}, {("unknown", False)})
        self.assertGreater(max(r.lastrcv_ms for r in game), 40_000)
        self.assertEqual(self.alerts("main"), [])
        self.assertEqual(self.events(), [])
        for _ in range(3):                       # veri geldi: normal değerlendirme
            segs += 20
            self.ss_text = self.game_text(30, segs, retrans)
            game = self.game_rows(self.tick())
            self.assertEqual({r.tier for r in game}, {"ok"})
        self.assertEqual(self.mon._sleep_sockets, set())
        self.assertEqual({r.loss_pct for r in game}, {0.0})       # uyanıştaki yeniden gönderimler sayılmaz
        self.assertEqual(self.alerts("main"), [])
        self.assertEqual(self.events(), [])

    def test_vanished_socket_is_forgotten(self):
        self.ss_text = self.game_text(20, 100, 0)
        self.tick()
        self.ss_text = NON_GAME_TEXT
        self.sleep(600.0)
        self.assertEqual(self.mon._sleep_sockets, set())

    def test_passive_loss_window_starts_empty_after_sleep(self):
        segs, retrans = 1000, 0
        for _ in range(MIN_LOSS_SAMPLES + 1):    # uyku öncesi kayıplı trafik
            segs, retrans = segs + 100, retrans + 5
            self.ss_text = self.game_text(20, segs, retrans)
            before = self.game_rows(self.tick())
        self.assertTrue(all(r.loss_pct > 0 for r in before))
        self.ss_text = self.game_text(2020, segs + 1, retrans + 1)
        wake = self.game_rows(self.sleep(600.0))
        self.assertEqual([r.loss_pct for r in wake], [None, None])  # pencere boş başladı
        self.assertEqual({r.retrans_total for r in wake}, {retrans + 1})

    def test_unreadable_sleep_clock_disables_detection(self):
        def broken():
            raise OSError("saat yok")

        self.mon._suspended = broken
        with self.assertLogs("aion2_ag_izleyici", level="ERROR"):
            self.tick()
            rows = self.sleep(600.0)
        self.assertEqual(self.diag("host_sleep"), [])
        self.assertTrue(self.router_rows(rows))

    def test_default_reader_returns_zero_when_boot_clock_is_missing(self):
        with mock.patch.object(monitor_mod.time, "clock_gettime", side_effect=OSError):
            self.assertEqual(monitor_mod.suspended_seconds(), 0.0)
        self.assertIsInstance(monitor_mod.suspended_seconds(), float)


if __name__ == "__main__":
    unittest.main()
