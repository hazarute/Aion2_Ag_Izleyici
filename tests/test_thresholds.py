import tempfile
import unittest
from pathlib import Path

from aion2_ag_izleyici.db import Database
from aion2_ag_izleyici.thresholds import (
    LAYER_THRESHOLDS, PCAP_GAP_MS, AlertTracker, layer_tier)


class ThresholdTableTest(unittest.TestCase):
    def test_threshold_values_match_spec(self):
        self.assertEqual(LAYER_THRESHOLDS, {
            ("main", "latency_ms"): (80, 150),
            ("main", "silence_ms"): (1500, 3000),
            ("main", "jitter_ms"): (30, 50),
            ("main", "loss_pct"): (1, 10),
            ("router", "latency_ms"): (5, 20),
            ("router", "jitter_ms"): (30, 50),
            ("router", "loss_pct"): (1, 10),
            ("internet", "latency_ms"): (60, 150),
            ("internet", "jitter_ms"): (30, 50),
            ("internet", "loss_pct"): (1, 10),
            ("nic", "errors_per_min"): (1, 11),
            ("host", "cpu_psi"): (20, 50),
            ("host", "mem_psi"): (5, 20),
            ("host", "disk_busy_pct"): (80, 95),
            ("host", "gpu_temp_c"): (80, 88),
            ("route", "hop_increase_ms"): (30, 80),
            ("route", "hop_loss_pct"): (5, 20),
        })
        self.assertEqual(PCAP_GAP_MS, (1500, 3000))

    def test_layer_tier(self):
        self.assertEqual(layer_tier("main", "latency_ms", 79.9), "ok")
        self.assertEqual(layer_tier("main", "latency_ms", 80), "yellow")
        self.assertEqual(layer_tier("main", "latency_ms", 149.9), "yellow")
        self.assertEqual(layer_tier("main", "latency_ms", 150), "red")
        self.assertEqual(layer_tier("main", "latency_ms", None), "unknown")
        self.assertEqual(layer_tier("main", "latency_ms", float("nan")), "unknown")
        self.assertEqual(layer_tier("nope", "latency_ms", 5), "unknown")


class AlertTrackerTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Database(Path(self._tmp.name) / "izleyici.db")
        self.addCleanup(self.db.close)
        self.reds = []
        self.tr = AlertTracker(self.db, on_red=lambda *a: self.reds.append(a))

    def _alerts(self):
        return sorted(self.db.alerts_between(0, 10_000_000), key=lambda a: a["id"])

    def test_opens_on_first_breach_and_escalates_to_red_once(self):
        self.tr.observe(1000, "main", "latency_ms", "A", 50)
        self.assertEqual(self._alerts(), [])
        self.tr.observe(2000, "main", "latency_ms", "A", 90)
        [a] = self._alerts()
        self.assertEqual((a["level"], a["start_ms"], a["worst_value"], a["threshold"]),
                         ("yellow", 2000, 90, 80))
        self.assertIsNone(a["end_ms"])
        self.assertEqual(self.reds, [])
        self.tr.observe(3000, "main", "latency_ms", "A", 100)
        self.tr.observe(4000, "main", "latency_ms", "A", 200)
        self.tr.observe(5000, "main", "latency_ms", "A", 300)
        self.tr.observe(6000, "main", "latency_ms", "A", 90)   # seviye düşmez
        [a] = self._alerts()
        self.assertEqual((a["level"], a["worst_value"], a["threshold"]), ("red", 300, 150))
        self.assertEqual(self.reds, [(a["id"], 4000, "main")])

    def test_opens_directly_red(self):
        self.tr.observe(1000, "main", "silence_ms", "A", 3200)
        [a] = self._alerts()
        self.assertEqual((a["level"], a["threshold"]), ("red", 3000))
        self.assertEqual(self.reds, [(a["id"], 1000, "main")])

    def test_closes_after_two_clear_samples_not_one(self):
        self.assertEqual(AlertTracker.CLOSE_AFTER_CLEAR, 2)
        self.tr.observe(1000, "main", "latency_ms", "A", 90)
        self.tr.observe(2000, "main", "latency_ms", "A", 10)
        self.assertIsNone(self._alerts()[0]["end_ms"])
        self.tr.observe(3000, "main", "latency_ms", "A", 90)   # sayaç sıfırlanır
        self.tr.observe(4000, "main", "latency_ms", "A", 10)
        self.assertIsNone(self._alerts()[0]["end_ms"])
        self.tr.observe(5000, "main", "latency_ms", "A", 10)
        [a] = self._alerts()
        self.assertEqual(a["end_ms"], 4000)   # eşiğin altındaki ilk örnek
        # kapandıktan sonra yeni ihlal yeni satır açar
        self.tr.observe(6000, "main", "latency_ms", "A", 90)
        self.assertEqual(len(self._alerts()), 2)

    def test_none_value_neither_opens_nor_clears(self):
        self.tr.observe(1000, "main", "latency_ms", "A", None)
        self.assertEqual(self._alerts(), [])
        self.tr.observe(2000, "main", "latency_ms", "A", 90)
        self.tr.observe(3000, "main", "latency_ms", "A", 10)
        self.tr.observe(4000, "main", "latency_ms", "A", None)
        self.tr.observe(5000, "main", "latency_ms", "A", None)
        self.assertIsNone(self._alerts()[0]["end_ms"])
        self.tr.observe(6000, "main", "latency_ms", "A", 10)
        self.assertEqual(self._alerts()[0]["end_ms"], 3000)

    def test_on_red_called_once_and_errors_swallowed(self):
        calls = []

        def boom(*args):
            calls.append(args)
            raise ValueError("kırık")

        tr = AlertTracker(self.db, on_red=boom)
        with self.assertLogs("aion2_ag_izleyici", level="WARNING"):
            tr.observe(1000, "router", "latency_ms", "gw", 25)
        tr.observe(2000, "router", "latency_ms", "gw", 30)
        tr.observe(3000, "router", "latency_ms", "gw", 40)
        self.assertEqual(len(calls), 1)
        self.assertEqual(self._alerts()[0]["level"], "red")

    def test_separate_keys_separate_rows(self):
        self.tr.observe(1000, "main", "latency_ms", "A", 90, target_id=None, detail="x")
        self.tr.observe(1000, "main", "latency_ms", "B", 90)
        self.tr.observe(1000, "main", "jitter_ms", "A", 40)
        self.tr.observe(2000, "main", "latency_ms", "A", 95)
        alerts = self._alerts()
        self.assertEqual(len(alerts), 3)
        self.assertEqual({(a["metric"], a["key"]) for a in alerts},
                         {("latency_ms", "A"), ("latency_ms", "B"), ("jitter_ms", "A")})
        self.assertEqual(alerts[0]["detail"], "x")

    def test_unknown_metric_ignored(self):
        self.tr.observe(1000, "zzz", "latency_ms", "A", 9999)
        self.assertEqual(self._alerts(), [])

    def test_close_all(self):
        self.tr.observe(1000, "main", "latency_ms", "A", 90)
        self.tr.observe(1000, "router", "latency_ms", "gw", 30)
        self.tr.close_all(5000)
        self.assertEqual([a["end_ms"] for a in self._alerts()], [5000, 5000])
        self.tr.close_all(6000)   # tekrar çağrı zararsız
        self.assertEqual([a["end_ms"] for a in self._alerts()], [5000, 5000])
        self.tr.observe(7000, "main", "latency_ms", "A", 90)
        self.assertEqual(len(self._alerts()), 3)

    def test_close_key_closes_one_metric_or_all_metrics_of_a_key(self):
        self.tr.observe(1000, "main", "latency_ms", "ana", 90)
        self.tr.observe(1000, "main", "silence_ms", "ana", 2000)
        self.tr.observe(1000, "main", "latency_ms", "baska", 90)
        self.tr.observe(1000, "router", "latency_ms", "ana", 30)
        self.tr.close_key(2000, "main", "latency_ms", "ana")
        ends = {(a["layer"], a["metric"], a["key"]): a["end_ms"] for a in self._alerts()}
        self.assertEqual(ends, {("main", "latency_ms", "ana"): 2000,
                                ("main", "silence_ms", "ana"): None,
                                ("main", "latency_ms", "baska"): None,
                                ("router", "latency_ms", "ana"): None})
        self.tr.close_key(3000, "main", None, "ana")     # metric None: anahtarın hepsi
        ends = {(a["layer"], a["metric"], a["key"]): a["end_ms"] for a in self._alerts()}
        self.assertEqual(ends[("main", "silence_ms", "ana")], 3000)
        self.assertEqual(ends[("main", "latency_ms", "ana")], 2000)   # zaten kapalıydı, değişmez
        self.assertIsNone(ends[("main", "latency_ms", "baska")])
        self.assertIsNone(ends[("router", "latency_ms", "ana")])
        self.tr.close_key(4000, "main", None, "ana")     # tekrar çağrı zararsız
        self.tr.observe(5000, "main", "latency_ms", "ana", 90)   # kapanan anahtar yeniden açılır
        self.assertEqual(len(self._alerts()), 5)


if __name__ == "__main__":
    unittest.main()
