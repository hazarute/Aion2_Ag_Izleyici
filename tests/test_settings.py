import copy
import unittest

from aion2_ag_izleyici.settings import (
    DEFAULT_SETTINGS,
    PRESETS,
    WINDOW_OPTIONS,
    SettingsError,
    apply_update,
    merge_settings,
)

INTERVAL_MSG = "Ölçüm aralığı 1 ile 60 saniye arasında tam sayı olmalı."
WINDOW_MSG = "Süre penceresi 5, 15, 30 veya 60 dakika olmalı."
POSITIVE_MSG = "Eşik değerleri sıfırdan büyük sayı olmalı."
ORDER_MSG = "Sarı (dikkat) eşiği kırmızı (kötü) eşikten küçük olmalı."
MEAS_MSG = "Ölçüm saklama süresi 1 ile 90 gün arasında olmalı."
EVENT_MSG = "Olay saklama süresi 7 ile 365 gün arasında olmalı."


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self._default_snapshot = copy.deepcopy(DEFAULT_SETTINGS)

    def tearDown(self):
        self.assertEqual(DEFAULT_SETTINGS, self._default_snapshot)

    def assertRejects(self, update, message):
        current = merge_settings({})
        before = copy.deepcopy(current)
        with self.assertRaises(SettingsError) as ctx:
            apply_update(current, update)
        self.assertEqual(str(ctx.exception), message)
        self.assertEqual(current, before)

    def test_constants(self):
        self.assertEqual(
            DEFAULT_SETTINGS,
            {
                "interval_s": 2,
                "window_min": 15,
                "thresholds": {
                    "latency_ms": {"yellow": 100, "red": 200},
                    "loss_pct": {"yellow": 1, "red": 10},
                    "jitter_ms": {"yellow": 30, "red": 50},
                },
                "retention_days": {"measurements": 7, "events": 90},
                "game_process_names": ["GameThread"],
                "game_main_port": 13328,
                "auto_start": True,
            },
        )
        self.assertEqual(
            PRESETS,
            {
                "latency_ms": [100, 200, 500],
                "loss_pct": [1, 5, 10],
                "jitter_ms": [20, 30, 50],
            },
        )
        self.assertEqual(WINDOW_OPTIONS, (5, 15, 30, 60))
        self.assertTrue(issubclass(SettingsError, ValueError))

    def test_merge_defaults(self):
        self.assertEqual(merge_settings({}), DEFAULT_SETTINGS)

    def test_merge_nested(self):
        merged = merge_settings({"thresholds": {"latency_ms": {"red": 500}}})
        self.assertEqual(
            merged["thresholds"]["latency_ms"], {"yellow": 100, "red": 500}
        )
        self.assertEqual(merged["thresholds"]["loss_pct"], {"yellow": 1, "red": 10})
        self.assertEqual(DEFAULT_SETTINGS["thresholds"]["latency_ms"]["red"], 200)

    def test_merge_returns_new_objects(self):
        merged = merge_settings({})
        merged["thresholds"]["latency_ms"]["red"] = 999
        merged["retention_days"]["events"] = 1
        merged["game_process_names"].append("X")
        self.assertEqual(DEFAULT_SETTINGS, self._default_snapshot)
        self.assertEqual(merge_settings({}), self._default_snapshot)

    def test_merge_does_not_alias_stored(self):
        stored = {"thresholds": {"latency_ms": {"red": 500}}, "game_process_names": ["A"]}
        merged = merge_settings(stored)
        merged["thresholds"]["latency_ms"]["red"] = 999
        merged["game_process_names"].append("B")
        self.assertEqual(stored["thresholds"]["latency_ms"]["red"], 500)
        self.assertEqual(stored["game_process_names"], ["A"])

    def test_interval_bounds(self):
        for bad in (0, 61, 2.5, "3", True, None):
            with self.subTest(bad=bad):
                self.assertRejects({"interval_s": bad}, INTERVAL_MSG)
        for good in (1, 60):
            with self.subTest(good=good):
                result = apply_update(merge_settings({}), {"interval_s": good})
                self.assertEqual(result["interval_s"], good)

    def test_window_options(self):
        for bad in (10, "15", 15.0, True):
            with self.subTest(bad=bad):
                self.assertRejects({"window_min": bad}, WINDOW_MSG)
        for good in WINDOW_OPTIONS:
            with self.subTest(good=good):
                result = apply_update(merge_settings({}), {"window_min": good})
                self.assertEqual(result["window_min"], good)

    def test_yellow_below_red(self):
        self.assertRejects(
            {"thresholds": {"latency_ms": {"yellow": 300, "red": 200}}}, ORDER_MSG
        )
        self.assertRejects(
            {"thresholds": {"latency_ms": {"yellow": 200, "red": 200}}}, ORDER_MSG
        )

    def test_partial_red_below_existing_yellow_rejected(self):
        self.assertRejects({"thresholds": {"latency_ms": {"red": 50}}}, ORDER_MSG)

    def test_partial_threshold_merged(self):
        current = merge_settings({})
        result = apply_update(current, {"thresholds": {"latency_ms": {"red": 500}}})
        self.assertEqual(
            result["thresholds"]["latency_ms"], {"yellow": 100, "red": 500}
        )
        self.assertEqual(result["thresholds"]["loss_pct"], {"yellow": 1, "red": 10})
        self.assertEqual(current["thresholds"]["latency_ms"]["red"], 200)
        self.assertEqual(DEFAULT_SETTINGS["thresholds"]["latency_ms"]["red"], 200)

    def test_float_thresholds_accepted(self):
        result = apply_update(
            merge_settings({}), {"thresholds": {"loss_pct": {"yellow": 0.5, "red": 2.5}}}
        )
        self.assertEqual(result["thresholds"]["loss_pct"], {"yellow": 0.5, "red": 2.5})

    def test_threshold_positive(self):
        self.assertRejects({"thresholds": {"loss_pct": {"red": 0}}}, POSITIVE_MSG)
        self.assertRejects({"thresholds": {"loss_pct": {"yellow": -1}}}, POSITIVE_MSG)
        # Sıfır/negatif değer, sıra denetiminden önce yakalanır.
        self.assertRejects(
            {"thresholds": {"loss_pct": {"yellow": 5, "red": 0}}}, POSITIVE_MSG
        )

    def test_threshold_type(self):
        for bad in ("5", None, True, [5]):
            with self.subTest(bad=bad):
                self.assertRejects(
                    {"thresholds": {"latency_ms": {"red": bad}}}, POSITIVE_MSG
                )

    def test_threshold_nan_inf_rejected(self):
        for bad in (float("nan"), float("inf")):
            with self.subTest(bad=bad):
                self.assertRejects(
                    {"thresholds": {"latency_ms": {"red": bad}}}, POSITIVE_MSG
                )

    def test_threshold_unknown_names(self):
        self.assertRejects({"thresholds": {"fps": {"red": 5}}}, "Bilinmeyen ayar: fps")
        self.assertRejects(
            {"thresholds": {"latency_ms": {"orange": 5}}}, "Bilinmeyen ayar: orange"
        )

    def test_threshold_malformed_structure(self):
        self.assertRejects({"thresholds": 5}, POSITIVE_MSG)
        self.assertRejects({"thresholds": {"latency_ms": 5}}, POSITIVE_MSG)

    def test_retention_bounds(self):
        for key, bad, msg in (
            ("measurements", 0, MEAS_MSG),
            ("measurements", 91, MEAS_MSG),
            ("events", 6, EVENT_MSG),
            ("events", 366, EVENT_MSG),
        ):
            with self.subTest(key=key, bad=bad):
                self.assertRejects({"retention_days": {key: bad}}, msg)
        for key, good in (("measurements", 1), ("measurements", 90), ("events", 7), ("events", 365)):
            with self.subTest(key=key, good=good):
                result = apply_update(merge_settings({}), {"retention_days": {key: good}})
                self.assertEqual(result["retention_days"][key], good)

    def test_retention_types(self):
        for bad in (True, 1.5, "7", None):
            with self.subTest(bad=bad):
                self.assertRejects({"retention_days": {"measurements": bad}}, MEAS_MSG)
                self.assertRejects({"retention_days": {"events": bad}}, EVENT_MSG)

    def test_retention_unknown_key(self):
        self.assertRejects({"retention_days": {"logs": 5}}, "Bilinmeyen ayar: logs")

    def test_auto_start(self):
        result = apply_update(merge_settings({}), {"auto_start": False})
        self.assertIs(result["auto_start"], False)
        for bad in (1, "true", None):
            with self.subTest(bad=bad):
                with self.assertRaises(SettingsError):
                    apply_update(merge_settings({}), {"auto_start": bad})

    def test_unknown_key(self):
        self.assertRejects({"game_main_port": 1}, "Bilinmeyen ayar: game_main_port")
        self.assertRejects(
            {"game_process_names": ["x"]}, "Bilinmeyen ayar: game_process_names"
        )
        self.assertRejects({"foo": 1}, "Bilinmeyen ayar: foo")

    def test_update_is_atomic(self):
        current = merge_settings({})
        before = copy.deepcopy(current)
        with self.assertRaises(SettingsError):
            apply_update(current, {"interval_s": 5, "window_min": 10})
        self.assertEqual(current, before)

    def test_update_does_not_mutate_current(self):
        current = merge_settings({})
        before = copy.deepcopy(current)
        result = apply_update(
            current,
            {
                "interval_s": 5,
                "thresholds": {"latency_ms": {"red": 500}},
                "retention_days": {"events": 30},
            },
        )
        self.assertEqual(current, before)
        self.assertEqual(result["interval_s"], 5)
        self.assertEqual(result["thresholds"]["latency_ms"]["red"], 500)
        self.assertEqual(result["retention_days"], {"measurements": 7, "events": 30})
        # Sonuç current ile iç içe nesne paylaşmaz.
        result["thresholds"]["loss_pct"]["red"] = 77
        result["game_process_names"].append("X")
        self.assertEqual(current, before)

    def test_update_does_not_mutate_defaults(self):
        result = apply_update(
            merge_settings({}),
            {"thresholds": {"jitter_ms": {"yellow": 10}}, "retention_days": {"events": 30}},
        )
        result["thresholds"]["jitter_ms"]["red"] = 1
        self.assertEqual(DEFAULT_SETTINGS, self._default_snapshot)

    def test_update_does_not_mutate_update_arg(self):
        update = {"thresholds": {"latency_ms": {"red": 500}}}
        before = copy.deepcopy(update)
        result = apply_update(merge_settings({}), update)
        result["thresholds"]["latency_ms"]["yellow"] = 1
        self.assertEqual(update, before)

    def test_empty_update_returns_copy(self):
        current = merge_settings({})
        result = apply_update(current, {})
        self.assertEqual(result, current)
        self.assertIsNot(result, current)
        self.assertIsNot(result["thresholds"], current["thresholds"])


if __name__ == "__main__":
    unittest.main()
