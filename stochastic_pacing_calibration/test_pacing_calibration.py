import math
import random
import unittest

import pacing_calibration as pc


class CalibrationTests(unittest.TestCase):
    def test_platt_recovers_known_miscalibration(self):
        rng = random.Random(7)
        pairs = []
        for _ in range(20000):
            raw = rng.uniform(0.01, 0.2)
            true_p = pc.sigmoid(-0.5 + 0.8 * pc.logit(raw))
            pairs.append((1 if rng.random() < true_p else 0, raw))
        a, b = pc.fit_platt(pairs)
        self.assertAlmostEqual(a, -0.5, delta=0.25)
        self.assertAlmostEqual(b, 0.8, delta=0.1)
        clicks = [c for c, _ in pairs]
        raw = [p for _, p in pairs]
        cal = [pc.calibrate(p, a, b) for p in raw]
        self.assertLess(pc.ece(clicks, cal), pc.ece(clicks, raw))
        self.assertLess(pc.log_loss(clicks, cal), pc.log_loss(clicks, raw))

    def test_auc_bounds_and_ties(self):
        self.assertEqual(pc.auc([0, 0, 1, 1], [0.1, 0.2, 0.8, 0.9]), 1.0)
        self.assertEqual(pc.auc([0, 1], [0.5, 0.5]), 0.5)
        with self.assertRaises(ValueError):
            pc.auc([1, 1], [0.1, 0.2])


class SimulationTests(unittest.TestCase):
    def setUp(self):
        rng = random.Random(3)
        self.rows = [(1 if rng.random() < 0.02 else 0, rng.randint(1, 100), rng.uniform(0.005, 0.05))
                     for _ in range(4800)]

    def test_poisson_mean(self):
        rng = random.Random(11)
        for lam in (4.0, 80.0):
            draws = [pc.poisson(rng, lam) for _ in range(4000)]
            self.assertAlmostEqual(sum(draws) / len(draws), lam, delta=lam * 0.05 + 0.2)

    def test_budget_never_exceeded(self):
        rng = random.Random(5)
        slots = pc.build_slots(self.rows)
        budget = pc.daily_budget(self.rows, 0.5)
        for _ in range(10):
            day, _ = pc.draw_day(rng, slots, 0.5, 0.3)
            for policy in pc.POLICIES:
                out = pc.run_policy(day, policy, 300, 0.02, budget)
                self.assertLessEqual(out["spend"], budget)
                self.assertGreaterEqual(out["pacing_rmse"], 0)

    def test_feedback_paces_closer_to_plan_than_overbidding_greedy(self):
        rng = random.Random(9)
        slots = pc.build_slots(self.rows)
        budget = pc.daily_budget(self.rows, 0.5)
        days = [pc.draw_day(rng, slots, 0.5, 0.3)[0] for _ in range(20)]
        greedy = pc.summarize([pc.run_policy(d, "greedy", 300, 0.02, budget) for d in days], budget, 20)
        feedback = pc.summarize([pc.run_policy(d, "feedback", 300, 0.02, budget) for d in days], budget, 20)
        self.assertLess(feedback["mean_pacing_rmse"], greedy["mean_pacing_rmse"])
        self.assertLessEqual(feedback["early_exhaustion_rate"], greedy["early_exhaustion_rate"])

    def test_percentile(self):
        self.assertEqual(pc.percentile([1, 2, 3, 4, 5], 0.5), 3)
        self.assertTrue(math.isclose(pc.percentile([0, 10], 0.25), 2.5))


if __name__ == "__main__":
    unittest.main()
