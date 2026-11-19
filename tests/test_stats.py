import unittest

from aion2_ag_izleyici.stats import (
    JITTER_WINDOW,
    LOSS_WINDOW,
    classify,
    jitter_ms,
    loss_pct,
    passive_loss_pct,
    worst_tier,
)


class StatsTests(unittest.TestCase):
    def test_windows(self):
        self.assertEqual(LOSS_WINDOW, 20)
        self.assertEqual(JITTER_WINDOW, 10)

    def test_jitter(self):
        self.assertEqual(jitter_ms([10, 20, 15]), 7.5)
        self.assertIsNone(jitter_ms([10]))

    def test_jitter_empty_and_constant(self):
        self.assertIsNone(jitter_ms([]))
        self.assertEqual(jitter_ms([5, 5, 5]), 0.0)

    def test_loss(self):
        self.assertEqual(loss_pct([True, True, False, True]), 25.0)
        self.assertIsNone(loss_pct([]))

    def test_loss_extremes(self):
        self.assertEqual(loss_pct([True, True]), 0.0)
        self.assertEqual(loss_pct([False, False]), 100.0)

    def test_passive_loss(self):
        self.assertEqual(passive_loss_pct([(1, 100), (0, 100)]), 0.5)

    def test_passive_loss_no_traffic(self):
        self.assertEqual(passive_loss_pct([(0, 0)]), 0.0)
        self.assertIsNone(passive_loss_pct([]))

    def test_passive_loss_capped(self):
        self.assertEqual(passive_loss_pct([(5, 1)]), 100.0)

    def test_classify(self):
        self.assertEqual(
            [classify(v, 100, 200) for v in (None, 50, 100, 199.9, 200)],
            ["unknown", "ok", "yellow", "yellow", "red"],
        )

    def test_worst_tier(self):
        self.assertEqual(worst_tier(["ok", "yellow", "unknown"]), "yellow")
        self.assertEqual(worst_tier([]), "unknown")

    def test_worst_tier_order(self):
        self.assertEqual(worst_tier(["ok", "red", "yellow"]), "red")
        self.assertEqual(worst_tier(["unknown", "ok"]), "ok")
        self.assertEqual(worst_tier(iter(["unknown", "unknown"])), "unknown")


if __name__ == "__main__":
    unittest.main()
