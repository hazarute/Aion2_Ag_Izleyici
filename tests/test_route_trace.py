import errno
import socket
import struct
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from aion2_ag_izleyici import route_trace
from aion2_ag_izleyici.db import Database
from aion2_ag_izleyici.route_trace import (
    ROUTE_EXTRA_MIN_GAP_S, ROUTE_INTERVAL_S, ROUTE_TARGETS, RouteHop,
    RouteTracer, analyze_trace, parse_errqueue, trace)
from aion2_ag_izleyici.thresholds import AlertTracker

DEST = "203.0.113.9"


def errqueue_data(offender: str, ee_type: int = 11, origin: int = 2) -> bytes:
    """sock_extended_err (16 bayt) + sockaddr_in (16 bayt)."""
    extended = struct.pack("=IBBBBII", errno.EHOSTUNREACH, origin, ee_type, 0, 0, 0, 0)
    sockaddr = struct.pack("=HH4s8x", socket.AF_INET, 0, socket.inet_aton(offender))
    return extended + sockaddr


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class FakeSock:
    """Her TTL için sıradaki yanıtı oynatan sahte ICMP soketi.

    script[ttl] = [sonuç, ...]; sonuç: None (sessiz), ("exceeded", adres, rtt_ms),
    ("reply", rtt_ms). Sonuçlar o TTL'e yapılan denemelere sırayla uygulanır.
    """

    def __init__(self, script, clock):
        self.script = script
        self.clock = clock
        self.ttl = None
        self.timeout = None
        self.sent = []
        self._count = {}
        self._reply = None
        self._error = None
        self.closed = False

    def setsockopt(self, level, name, value):
        if name == socket.IP_TTL:
            self.ttl = value

    def settimeout(self, value):
        self.timeout = value

    def sendto(self, packet, address):
        self.sent.append((self.ttl, address))
        index = self._count.get(self.ttl, 0)
        self._count[self.ttl] = index + 1
        outcomes = self.script.get(self.ttl, [])
        outcome = outcomes[index] if index < len(outcomes) else None
        self._reply = self._error = None
        if outcome is None:
            return len(packet)
        seq = struct.unpack("!H", packet[6:8])[0]
        if outcome[0] == "reply":
            self._reply = (outcome[1], struct.pack("!BBHHH", 0, 0, 0, 0, seq))
        else:
            self._error = (outcome[2], errqueue_data(outcome[1]))
        return len(packet)

    def recvfrom(self, size):
        if self._error is not None:
            self.clock.now += self._error[0] / 1000.0
            raise OSError(errno.EHOSTUNREACH, "ulaşılamıyor")
        if self._reply is not None:
            rtt_ms, data = self._reply
            self._reply = None
            self.clock.now += rtt_ms / 1000.0
            return data, (DEST, 0)
        self.clock.now += self.timeout
        raise socket.timeout("zaman aşımı")

    def recvmsg(self, size, ancsize, flags):
        if flags & route_trace.MSG_ERRQUEUE == 0 or self._error is None:
            raise BlockingIOError(errno.EAGAIN, "boş")
        _rtt, data = self._error
        self._error = None
        return b"", [(socket.SOL_IP, socket.IP_RECVERR, data)], flags, None

    def close(self):
        self.closed = True


def run_trace(script, **kwargs):
    clock = FakeClock()
    sock = FakeSock(script, clock)
    result = trace(DEST, sock_factory=lambda: sock, clock=clock, **kwargs)
    return result, sock


class ParseErrqueueTest(unittest.TestCase):
    def test_parse_errqueue_time_exceeded(self):
        ancdata = [(socket.SOL_IP, socket.IP_RECVERR, errqueue_data("198.51.100.7"))]
        self.assertEqual(parse_errqueue(ancdata), "198.51.100.7")

    def test_parse_errqueue_ignores_other_messages(self):
        self.assertIsNone(parse_errqueue([]))
        # varış yeri ulaşılamıyor (tip 3) ve başka katman/tür yok sayılır
        self.assertIsNone(parse_errqueue(
            [(socket.SOL_IP, socket.IP_RECVERR, errqueue_data("198.51.100.7", ee_type=3))]))
        self.assertIsNone(parse_errqueue(
            [(socket.SOL_IP, socket.IP_RECVERR, errqueue_data("198.51.100.7", origin=1))]))
        self.assertIsNone(parse_errqueue(
            [(socket.SOL_IP, socket.IP_TTL, errqueue_data("198.51.100.7"))]))
        self.assertIsNone(parse_errqueue(
            [(socket.SOL_IP, socket.IP_RECVERR, b"\x00" * 10)]))


class TraceTest(unittest.TestCase):
    def test_trace_stops_when_destination_replies(self):
        script = {
            1: [("exceeded", "192.168.1.1", 1.0)] * 3,
            2: [("exceeded", "10.0.0.1", 5.0)] * 3,
            3: [("reply", 20.0)] * 3,
        }
        (hops, reached), sock = run_trace(script, max_hops=10)
        self.assertTrue(reached)
        self.assertEqual([h.hop for h in hops], [1, 2, 3])
        self.assertEqual(hops[0].addr, "192.168.1.1")
        self.assertEqual(hops[2].addr, DEST)
        self.assertEqual({ttl for ttl, _ in sock.sent}, {1, 2, 3})
        self.assertEqual(len(sock.sent), 9)
        self.assertTrue(all(addr == (DEST, 0) for _, addr in sock.sent))
        self.assertTrue(sock.closed)

    def test_trace_unreached_gives_up_after_max_hops(self):
        (hops, reached), sock = run_trace({}, max_hops=4, probes=2)
        self.assertFalse(reached)
        self.assertEqual(len(hops), 4)
        self.assertEqual(len(sock.sent), 8)
        for hop in hops:
            self.assertIsNone(hop.addr)
            self.assertIsNone(hop.rtt_ms)
            self.assertEqual(hop.loss_pct, 100.0)

    def test_trace_stops_before_next_hop_when_should_continue_turns_false(self):
        script = {1: [("exceeded", "192.168.1.1", 1.0)] * 3,
                  2: [("exceeded", "10.0.0.1", 5.0)] * 3,
                  3: [("reply", 20.0)] * 3}
        checks = []

        def should_continue():
            checks.append(1)
            return len(checks) <= 2             # 3. durak başlamadan önce durdur
        (hops, reached), sock = run_trace(script, max_hops=10, should_continue=should_continue)
        self.assertFalse(reached)
        self.assertEqual([h.hop for h in hops], [1, 2])
        self.assertEqual({ttl for ttl, _ in sock.sent}, {1, 2})
        self.assertEqual(len(checks), 3)
        self.assertTrue(sock.closed)

    def test_trace_loss_and_rtt_per_hop(self):
        script = {
            1: [("exceeded", "192.168.1.1", 2.0),
                ("exceeded", "192.168.1.1", 4.0),
                ("exceeded", "192.168.1.1", 6.0)],
            2: [("exceeded", "10.0.0.1", 10.0), None, ("exceeded", "10.0.0.1", 30.0)],
            3: [None, None, None],
            4: [("reply", 40.0), None, None],
        }
        (hops, reached), _sock = run_trace(script, max_hops=10)
        self.assertTrue(reached)
        self.assertEqual(len(hops), 4)
        self.assertEqual((hops[0].hop, hops[0].addr, hops[0].loss_pct),
                         (1, "192.168.1.1", 0.0))
        self.assertAlmostEqual(hops[0].rtt_ms, 4.0)
        self.assertEqual(hops[1].addr, "10.0.0.1")
        self.assertAlmostEqual(hops[1].rtt_ms, 20.0)
        self.assertAlmostEqual(hops[1].loss_pct, 100 / 3)
        self.assertEqual(hops[2], RouteHop(3, None, None, 100.0))
        self.assertEqual(hops[3].addr, DEST)
        self.assertAlmostEqual(hops[3].rtt_ms, 40.0)
        self.assertAlmostEqual(hops[3].loss_pct, 200 / 3)

    def test_trace_survives_send_failure(self):
        class Broken(FakeSock):
            def sendto(self, packet, address):
                raise OSError(errno.ENETUNREACH, "ağ yok")

        clock = FakeClock()
        sock = Broken({}, clock)
        hops, reached = trace(DEST, max_hops=2, probes=1, sock_factory=lambda: sock,
                              clock=clock)
        self.assertFalse(reached)
        self.assertEqual([h.loss_pct for h in hops], [100.0, 100.0])


def hop(n, rtt, loss=0.0, addr="x"):
    return RouteHop(n, None if rtt is None else addr, rtt, loss)


class AnalyzeTest(unittest.TestCase):
    def test_analyze_ignores_single_silent_middle_hop(self):
        hops = [hop(1, 2), hop(2, 8), hop(3, None, 100.0), hop(4, 15), hop(5, 20)]
        baseline = {1: 2.0, 2: 8.0, 4: 15.0, 5: 20.0}
        result = analyze_trace(hops, baseline)
        self.assertEqual(result["loss_pct_from_hop"], 0.0)
        self.assertEqual(result["max_increase_ms"], 0.0)
        self.assertIsNone(result["first_bad_hop"])

    def test_analyze_detects_loss_from_hop_onward(self):
        hops = [hop(1, 2), hop(2, 8, 33.3), hop(3, 15, 66.7), hop(4, None, 100.0),
                hop(5, 20, 33.3)]
        result = analyze_trace(hops, {})
        self.assertEqual(result["first_bad_hop"], 2)
        self.assertAlmostEqual(result["loss_pct_from_hop"], 33.3)

    def test_analyze_loss_that_clears_later_is_not_bad(self):
        # Ara durağın hız sınırı: sonraki duraklar temiz
        hops = [hop(1, 2), hop(2, 8, 66.7), hop(3, 15), hop(4, 20)]
        result = analyze_trace(hops, {})
        self.assertEqual(result["loss_pct_from_hop"], 0.0)
        self.assertIsNone(result["first_bad_hop"])

    def test_analyze_detects_increase_from_hop_onward(self):
        hops = [hop(1, 2), hop(2, 60), hop(3, 70), hop(4, None, 100.0), hop(5, 95)]
        baseline = {1: 2.0, 2: 8.0, 3: 15.0, 4: 20.0, 5: 25.0}
        result = analyze_trace(hops, baseline)
        self.assertEqual(result["first_bad_hop"], 2)
        self.assertAlmostEqual(result["max_increase_ms"], 70.0)

    def test_analyze_single_increase_not_persistent(self):
        hops = [hop(1, 2), hop(2, 60), hop(3, 16), hop(4, 21)]
        baseline = {1: 2.0, 2: 8.0, 3: 15.0, 4: 20.0}
        result = analyze_trace(hops, baseline)
        self.assertEqual(result["max_increase_ms"], 0.0)
        self.assertIsNone(result["first_bad_hop"])

    def test_analyze_single_lost_probe_at_destination_is_not_bad(self):
        hops = [hop(1, 2), hop(2, 8), hop(3, 20, 33.3)]
        result = analyze_trace(hops, {})
        self.assertEqual(result["loss_pct_from_hop"], 0.0)
        self.assertIsNone(result["first_bad_hop"])

    def test_analyze_two_of_three_lost_at_destination_counts(self):
        hops = [hop(1, 2), hop(2, 8), hop(3, 20, 66.7)]
        result = analyze_trace(hops, {})
        self.assertAlmostEqual(result["loss_pct_from_hop"], 66.7)
        self.assertEqual(result["first_bad_hop"], 3)

    def test_analyze_rate_limited_tail_router_is_not_bad(self):
        # hedefe ulaşılamadı; son yanıt veren yönlendirici tek paket kaybetti
        hops = [hop(1, 2), hop(2, 8, 33.3), hop(3, None, 100.0), hop(4, None, 100.0)]
        self.assertEqual(analyze_trace(hops, {})["loss_pct_from_hop"], 0.0)

    def test_analyze_increase_at_destination_only_is_not_bad(self):
        hops = [hop(1, 2), hop(2, 8), hop(3, 120)]
        baseline = {1: 2.0, 2: 8.0, 3: 20.0}
        result = analyze_trace(hops, baseline)
        self.assertEqual(result["max_increase_ms"], 0.0)
        self.assertIsNone(result["first_bad_hop"])

    def test_analyze_increase_on_last_two_hops_counts(self):
        hops = [hop(1, 2), hop(2, 108), hop(3, 120)]
        baseline = {1: 2.0, 2: 8.0, 3: 20.0}
        result = analyze_trace(hops, baseline)
        self.assertAlmostEqual(result["max_increase_ms"], 100.0)
        self.assertEqual(result["first_bad_hop"], 2)

    def test_analyze_without_data(self):
        self.assertEqual(analyze_trace([], {}), {
            "max_increase_ms": None, "loss_pct_from_hop": None, "first_bad_hop": None})
        # temel çizgi yok: artış bilinmez, kayıp yine ölçülür
        result = analyze_trace([hop(1, 2)], {})
        self.assertIsNone(result["max_increase_ms"])
        self.assertEqual(result["loss_pct_from_hop"], 0.0)

    def test_analyze_truncated_trace_with_reach_history_is_total_loss_from_next_hop(self):
        hops = [hop(1, 2), hop(2, 8), hop(3, 15), hop(4, None, 100.0), hop(5, None, 100.0)]
        result = analyze_trace(hops, {}, reached=False, baseline_reached=3)
        self.assertEqual(result["first_bad_hop"], 4)
        self.assertEqual(result["loss_pct_from_hop"], 100.0)

    def test_analyze_truncated_trace_without_enough_history_is_unchanged(self):
        hops = [hop(1, 2), hop(2, 8), hop(3, 15), hop(4, None, 100.0)]
        for history in (0, 2):
            result = analyze_trace(hops, {}, reached=False, baseline_reached=history)
            self.assertEqual(result["loss_pct_from_hop"], 0.0)
            self.assertIsNone(result["first_bad_hop"])

    def test_analyze_reached_trace_ignores_reach_history(self):
        hops = [hop(1, 2), hop(2, 8), hop(3, 15)]
        result = analyze_trace(hops, {}, reached=True, baseline_reached=10)
        self.assertEqual(result["loss_pct_from_hop"], 0.0)
        self.assertIsNone(result["first_bad_hop"])

    def test_analyze_truncated_trace_overrides_earlier_partial_loss_region(self):
        hops = [hop(1, 2), hop(2, 8, 66.7), hop(3, 15, 66.7), hop(4, None, 100.0)]
        result = analyze_trace(hops, {}, reached=False, baseline_reached=5)
        self.assertEqual((result["first_bad_hop"], result["loss_pct_from_hop"]), (4, 100.0))


class TracerTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Database(Path(self._tmp.name) / "izleyici.db")
        self.addCleanup(self.db.close)
        self.reds = []
        self.alerts = AlertTracker(self.db, on_red=lambda *a: self.reds.append(a))
        self.calls = []
        self.game_ips = set()
        self.clock_s = 1_700_000_000.0
        self.hops = [RouteHop(1, "192.168.1.1", 2.0, 0.0), RouteHop(2, DEST, 20.0, 0.0)]
        self.resolved = {host: f"198.51.100.{i}" for i, (_l, host) in enumerate(ROUTE_TARGETS, 1)}

    def fake_trace(self, dest_ip, **_kwargs):
        self.calls.append(dest_ip)
        return list(self.hops), True

    def make(self, tracer=None):
        class Resolver:
            def resolve(_self, host):
                return self.resolved.get(host)

        return RouteTracer(self.db, self.alerts, lambda: set(self.game_ips), Resolver(),
                           lambda: "connected", tracer=tracer or self.fake_trace,
                           clock=lambda: self.clock_s)

    def stored(self, label=None):
        return self.db.route_traces_between(0, 2 ** 62, label)

    def test_targets_are_frankfurt_and_turkiye(self):
        self.assertEqual([label for label, _ in ROUTE_TARGETS], ["frankfurt", "turkiye"])
        self.assertEqual(ROUTE_INTERVAL_S, 300)
        self.assertEqual(ROUTE_EXTRA_MIN_GAP_S, 60)

    def test_periodic_every_300s(self):
        tracer = self.make()
        tracer.step(0.0)
        self.assertEqual(len(self.calls), 2)
        traces = self.stored()
        self.assertEqual({t["label"] for t in traces}, {"frankfurt", "turkiye"})
        self.assertTrue(all(t["trigger"] == "periodic" and t["warp"] == "connected"
                            and t["reached"] == 1 for t in traces))
        self.assertEqual(len(traces[0]["hops"]), 2)
        tracer.step(299.0)
        self.assertEqual(len(self.calls), 2)
        tracer.step(300.0)
        self.assertEqual(len(self.calls), 4)

    def test_game_ip_target_is_skipped(self):
        self.game_ips = {self.resolved[ROUTE_TARGETS[0][1]]}
        self.make().step(0.0)
        self.assertEqual(self.calls, [self.resolved[ROUTE_TARGETS[1][1]]])
        self.assertEqual([t["label"] for t in self.stored()], [ROUTE_TARGETS[1][0]])
        self.game_ips = set(self.resolved.values())
        self.calls.clear()
        self.make().step(0.0)
        self.assertEqual(self.calls, [])

    def test_unresolved_target_is_skipped(self):
        self.resolved.pop(ROUTE_TARGETS[0][1])
        self.make().step(0.0)
        self.assertEqual(len(self.calls), 1)

    def test_extra_trace_rate_limited_60s(self):
        tracer = self.make()
        tracer.step(100.0)
        self.assertEqual(len(self.calls), 2)
        tracer.request_extra(1, 1000, "main")
        tracer.step(130.0)
        self.assertEqual(len(self.calls), 2)
        tracer.step(160.0)
        self.assertEqual(len(self.calls), 4)
        self.assertEqual([t["trigger"] for t in self.stored()],
                         ["periodic", "periodic", "alert", "alert"])
        # istek tüketildi: aynı istek bir daha takip yapmaz
        tracer.step(165.0)
        self.assertEqual(len(self.calls), 4)
        # art arda iki istek tek takip olur ve yine 60 sn aralık beklenir
        tracer.request_extra(2, 1000, "host")
        tracer.request_extra(3, 1000, "nic")
        tracer.step(160.0 + 59.0)
        self.assertEqual(len(self.calls), 4)
        tracer.step(160.0 + 61.0)
        self.assertEqual(len(self.calls), 6)

    def test_route_layer_alerts_do_not_request_extra(self):
        tracer = self.make()
        tracer.step(0.0)
        tracer.request_extra(1, 1000, "route")
        tracer.step(100.0)
        self.assertEqual(len(self.calls), 2)

    def test_request_extra_never_blocks_on_trace(self):
        started = threading.Event()
        release = threading.Event()

        def slow(dest_ip, **_kw):
            started.set()
            release.wait(5)
            return [], False

        tracer = self.make(tracer=slow)
        worker = threading.Thread(target=tracer.step, args=(0.0,))
        worker.start()
        self.assertTrue(started.wait(5))
        done = threading.Event()
        threading.Thread(target=lambda: (tracer.request_extra(1, 1, "main"), done.set())).start()
        self.assertTrue(done.wait(1))
        release.set()
        worker.join(5)

    def test_route_alerts_fed_with_increase_and_loss(self):
        label = ROUTE_TARGETS[0][0]
        base = [RouteHop(1, "192.168.1.1", 2.0, 0.0), RouteHop(2, "10.0.0.1", 20.0, 0.0),
                RouteHop(3, DEST, 30.0, 0.0)]
        for i in range(3):
            self.db.insert_route_trace(
                int((self.clock_s - 3600 + i) * 1000), label, "x", "connected", "periodic",
                True, base)
        # 24 saatten eski takip temel çizgiye girmez
        self.db.insert_route_trace(int((self.clock_s - 90000) * 1000), label, "x", "connected",
                                   "periodic", True,
                                   [RouteHop(1, "a", 900.0, 0.0), RouteHop(2, "b", 900.0, 0.0),
                                    RouteHop(3, "c", 900.0, 0.0)])
        self.hops = [RouteHop(1, "192.168.1.1", 2.0, 0.0), RouteHop(2, "10.0.0.1", 110.0, 50.0),
                     RouteHop(3, DEST, 125.0, 33.3)]
        self.make().step(0.0)
        rows = {(a["layer"], a["metric"], a["key"]): a for a in self.db.alerts_between(0, 2 ** 62)}
        increase = rows[("route", "hop_increase_ms", label)]
        self.assertEqual(increase["level"], "red")
        self.assertAlmostEqual(increase["worst_value"], 95.0)
        loss = rows[("route", "hop_loss_pct", label)]
        self.assertEqual(loss["level"], "red")
        self.assertAlmostEqual(loss["worst_value"], 50.0)
        # kırmızı uyarı geri çağrısı yine de çalışır; ek takip istemez (katman route)
        self.assertEqual({r[2] for r in self.reds}, {"route"})
        # temiz iki takip uyarıyı kapatır
        self.hops = base
        tracer = self.make()
        tracer.step(0.0)
        tracer.step(ROUTE_INTERVAL_S)
        rows = {(a["layer"], a["metric"], a["key"]): a for a in self.db.alerts_between(0, 2 ** 62)}
        self.assertIsNotNone(rows[("route", "hop_increase_ms", label)]["end_ms"])
        self.assertIsNotNone(rows[("route", "hop_loss_pct", label)]["end_ms"])

    def test_truncated_trace_after_reach_history_raises_route_alert(self):
        label = ROUTE_TARGETS[0][0]
        base = [RouteHop(1, "192.168.1.1", 2.0, 0.0), RouteHop(2, "10.0.0.1", 20.0, 0.0),
                RouteHop(3, DEST, 30.0, 0.0)]
        for i in range(3):
            self.db.insert_route_trace(
                int((self.clock_s - 3600 + i) * 1000), label, "x", "connected", "periodic",
                True, base)
        # ulaşılamayan eski takipler "ulaştı" sayısına girmez
        self.db.insert_route_trace(int((self.clock_s - 1800) * 1000), label, "x", "connected",
                                   "periodic", False, base[:2])

        def truncated(dest_ip, **_kw):
            return [RouteHop(1, "192.168.1.1", 2.0, 0.0), RouteHop(2, "10.0.0.1", 20.0, 0.0),
                    RouteHop(3, None, None, 100.0), RouteHop(4, None, None, 100.0)], False

        self.make(tracer=truncated).step(0.0)
        rows = {(a["layer"], a["metric"], a["key"]): a for a in self.db.alerts_between(0, 2 ** 62)}
        loss = rows[("route", "hop_loss_pct", label)]
        self.assertEqual(loss["level"], "red")
        self.assertAlmostEqual(loss["worst_value"], 100.0)
        self.assertIn("3. duraktan itibaren", loss["detail"])

    def test_truncated_trace_without_reach_history_raises_no_loss_alert(self):
        def truncated(dest_ip, **_kw):
            return [RouteHop(1, "192.168.1.1", 2.0, 0.0), RouteHop(2, "10.0.0.1", 20.0, 0.0),
                    RouteHop(3, None, None, 100.0)], False

        self.make(tracer=truncated).step(0.0)
        self.assertEqual([a for a in self.db.alerts_between(0, 2 ** 62)
                          if a["layer"] == "route"], [])

    def test_tracer_receives_should_continue_and_runs_normally_when_true(self):
        received = []

        def tracer_fn(dest_ip, **kwargs):
            received.append(kwargs.get("should_continue"))
            return list(self.hops), True

        self.make(tracer=tracer_fn).step(0.0, should_continue=lambda: True)
        self.assertEqual(len(received), 2)
        self.assertTrue(all(callable(r) and r() for r in received))
        self.assertEqual(len(self.stored()), 2)

    def test_paused_during_trace_writes_no_row_and_touches_no_alerts(self):
        paused = {"value": False}

        def pausing(dest_ip, **_kw):
            paused["value"] = True              # iz sürerken ölçüm duraklatıldı
            return [RouteHop(1, "192.168.1.1", 2.0, 0.0),
                    RouteHop(2, "10.0.0.1", 300.0, 90.0)], False

        tracer = self.make(tracer=pausing)
        with mock.patch.object(self.alerts, "observe") as observe, \
                mock.patch.object(self.alerts, "close_key") as close_key:
            tracer.step(0.0, should_continue=lambda: not paused["value"])
        self.assertEqual(self.stored(), [])
        observe.assert_not_called()
        close_key.assert_not_called()
        self.assertEqual(self.db.alerts_between(0, 2 ** 62), [])

    def test_paused_before_first_target_traces_nothing(self):
        tracer = self.make()
        tracer.step(0.0, should_continue=lambda: False)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.stored(), [])

    def open_loss_alert(self, label):
        self.hops = [RouteHop(1, "192.168.1.1", 2.0, 0.0), RouteHop(2, "10.0.0.1", 10.0, 50.0),
                     RouteHop(3, DEST, 20.0, 33.3)]
        self.make().step(0.0)
        rows = [a for a in self.db.alerts_between(0, 2 ** 62)
                if a["layer"] == "route" and a["key"] == label]
        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0]["end_ms"])
        self.calls.clear()

    def route_alerts(self, label):
        return [a for a in self.db.alerts_between(0, 2 ** 62)
                if a["layer"] == "route" and a["key"] == label]

    def test_single_lost_probe_at_destination_opens_no_alert(self):
        self.hops = [RouteHop(1, "192.168.1.1", 2.0, 0.0), RouteHop(2, DEST, 20.0, 33.3)]
        self.make().step(0.0)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual([a for a in self.db.alerts_between(0, 2 ** 62)
                          if a["layer"] == "route"], [])

    def test_open_alert_closes_when_target_is_skipped_as_game_ip(self):
        label, host = ROUTE_TARGETS[0]
        self.open_loss_alert(label)
        self.game_ips = {self.resolved[host]}
        self.clock_s += 400
        self.make().step(0.0)
        self.assertNotIn(self.resolved[host], self.calls)
        self.assertIsNotNone(self.route_alerts(label)[0]["end_ms"])

    def test_open_alert_closes_when_target_is_unresolved(self):
        label, host = ROUTE_TARGETS[0]
        self.open_loss_alert(label)
        self.resolved.pop(host)
        self.clock_s += 400
        self.make().step(0.0)
        self.assertIsNotNone(self.route_alerts(label)[0]["end_ms"])

    def test_open_alert_closes_when_tracer_raises(self):
        label, _host = ROUTE_TARGETS[0]
        self.open_loss_alert(label)
        self.clock_s += 400

        def broken(dest_ip, **_kw):
            raise RuntimeError("takip bozuldu")

        with self.assertLogs("aion2_ag_izleyici", level="WARNING"):
            self.make(tracer=broken).step(0.0)
        self.assertIsNotNone(self.route_alerts(label)[0]["end_ms"])

    def test_open_alert_closes_when_every_hop_is_silent(self):
        label, _host = ROUTE_TARGETS[0]
        self.open_loss_alert(label)
        self.clock_s += 400
        self.hops = [RouteHop(1, None, None, 100.0), RouteHop(2, None, None, 100.0)]
        self.make().step(0.0)
        self.assertIsNotNone(self.route_alerts(label)[0]["end_ms"])

    def test_tracer_exception_does_not_kill_thread(self):
        stop = threading.Event()
        attempts = []

        def flaky(dest_ip, **_kw):
            attempts.append(dest_ip)
            if len(attempts) >= 4:
                stop.set()
            raise RuntimeError("takip bozuldu")

        ticks = iter(range(0, 10_000, 400))
        tracer = RouteTracer(self.db, self.alerts, lambda: set(), type(
            "R", (), {"resolve": lambda _s, h: self.resolved[h]})(),
            lambda: "unknown", tracer=flaky, clock=lambda: self.clock_s,
            mono=lambda: next(ticks))
        tracer.POLL_S = 0.01
        with self.assertLogs("aion2_ag_izleyici", level="WARNING"):
            worker = threading.Thread(target=tracer.run_forever, args=(stop,))
            worker.start()
            worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertGreaterEqual(len(attempts), 4)
        self.assertEqual(self.stored(), [])


if __name__ == "__main__":
    unittest.main()
