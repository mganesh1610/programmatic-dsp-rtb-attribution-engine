#!/usr/bin/env python3
"""Unit and end-to-end verification tests for live_event_revenue_fan_ltv_bi."""
from __future__ import annotations

import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

MODULE_DIR = Path(__file__).resolve().parents[1]
if str(MODULE_DIR) not in sys.path:
    sys.path.insert(0, str(MODULE_DIR))

import run_pipeline as rp


class TestArtifactsAndSemanticSpecs(unittest.TestCase):
    def test_required_files_exist(self) -> None:
        required = [
            MODULE_DIR / ".gitignore",
            MODULE_DIR / "README.md",
            MODULE_DIR / "run_pipeline.py",
            MODULE_DIR / "sql" / "snowflake_semantic_views.sql",
            MODULE_DIR / "sql" / "sqlite_semantic_views.sql",
            MODULE_DIR / "dax" / "powerbi_semantic_measures.dax",
            MODULE_DIR / "outputs" / "validation_summary.json",
        ]
        for path in required:
            self.assertTrue(path.exists(), f"Missing required artifact: {path}")

    def test_snowflake_semantic_views_and_governance_clauses(self) -> None:
        sql_text = (MODULE_DIR / "sql" / "snowflake_semantic_views.sql").read_text(
            encoding="utf-8"
        )
        expected_clauses = [
            "CREATE OR REPLACE MASKING POLICY",
            "CREATE OR REPLACE ROW ACCESS POLICY",
            "SEM_TICKETING_ATTENDANCE_PACE",
            "SEM_STADIUM_SEASON_RENEWAL",
            "SEM_GA4_WEB_CONVERSION_FUNNEL",
            "SEM_CRM_CAMPAIGN_ATTRIBUTION_LTV",
            "SEM_EXECUTIVE_REVENUE_FAN_LTV_HUB",
            "TICKETING_GROSS_PARITY",
            "CRM_HOLDOUT_RANDOMIZATION_BALANCE",
            "GA4_DOMAIN_CONTRACT_CHECK",
        ]
        for clause in expected_clauses:
            self.assertIn(clause, sql_text, f"Missing SQL clause: {clause}")

    def test_powerbi_dax_measure_catalog(self) -> None:
        dax_text = (MODULE_DIR / "dax" / "powerbi_semantic_measures.dax").read_text(
            encoding="utf-8"
        )
        expected_measures = [
            "MEASURE _Measures[Ticket Revenue]",
            "MEASURE _Measures[Attendance Pace]",
            "MEASURE _Measures[Season Renewal Rate]",
            "MEASURE _Measures[Fan Lifetime Value (LTV)]",
            "MEASURE _Measures[Segment Conversion Rate]",
            "MEASURE _Measures[Campaign Attribution ROI]",
            "SAMEPERIODLASTYEAR",
            "DIVIDE",
            "CALCULATE",
            "Raw vs Semantic Revenue Variance ($)",
        ]
        for token in expected_measures:
            self.assertIn(token, dax_text, f"Missing DAX measure/token: {token}")


class TestStatisticalAndMLPrimitives(unittest.TestCase):
    def test_standardized_ridge_recovers_linear_signal(self) -> None:
        X = [[float(i), float(i % 7)] for i in range(1, 201)]
        y = [3.5 + 2.0 * r[0] - 1.5 * r[1] for r in X]
        model = rp.fit_ridge_standardized(X, y, lam=1e-6)
        preds = rp.predict_ridge_standardized(X, model)
        mae = rp.compute_mae(y, preds)
        self.assertLess(mae, 1e-4)

    def test_irls_logistic_separates_signal_and_ranks_lift(self) -> None:
        X = []
        y = []
        for i in range(-100, 100):
            x1 = i / 20.0
            x2 = math.sin(i * 0.3)
            X.append([x1, x2])
            y.append(1 if x1 + 0.4 * x2 > 1.2 else 0)
        model = rp.fit_logistic_irls(X, y, lam=0.5)
        probs = rp.predict_proba_logistic(X, model)
        auc = rp.compute_roc_auc(y, probs)
        lift = rp.compute_top_decile_lift(y, probs)
        self.assertGreater(auc, 0.98)
        self.assertGreater(lift["lift_multiplier"], 2.5)

    def test_roc_auc_tie_handling(self) -> None:
        y = [0, 0, 1, 1]
        scores_tied = [0.5, 0.5, 0.5, 0.5]
        scores_perfect = [0.1, 0.2, 0.8, 0.9]
        self.assertAlmostEqual(rp.compute_roc_auc(y, scores_tied), 0.5, places=6)
        self.assertAlmostEqual(rp.compute_roc_auc(y, scores_perfect), 1.0, places=6)


class TestEndToEndPipelineAndBenchmarks(unittest.TestCase):
    def test_end_to_end_pipeline_reproducibility_and_benchmarks(self) -> None:
        committed = json.loads(
            (MODULE_DIR / "outputs" / "validation_summary.json").read_text(encoding="utf-8")
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            live = rp.run_full_pipeline(data_dir=rp.DATA_DIR, outputs_dir=Path(tmpdir))

        # 1. Dataset provenance & exact deterministic parity with committed summary
        self.assertEqual(live["total_verified_public_records"], 135338)
        self.assertEqual(len(live["datasets"]), 5)
        self.assertEqual(live, committed)

        # 2. SQLite semantic warehouse reconciliation & governance checks
        gov = live["sql_semantic_warehouse_and_governance"]
        self.assertEqual(gov["checks_total"], 10)
        self.assertEqual(gov["checks_passed"], 10)
        self.assertEqual(gov["pass_rate_pct"], 100.0)
        self.assertEqual(gov["dollar_variance_usd"], 0.0)
        self.assertEqual(gov["unit_variance_total"], 0)

        # 3. Out-of-sample live-event revenue & attendance forecasting beats baselines
        fc = live["attendance_and_ticket_revenue_forecasting"]
        rev = fc["ticket_revenue_holdout"]
        seats = fc["attendance_seats_holdout"]
        self.assertLess(rev["model_mape_pct"], rev["lag1_baseline_mape_pct"])
        self.assertLess(rev["model_mape_pct"], rev["ma4_baseline_mape_pct"])
        self.assertGreater(rev["mape_reduction_vs_lag1_pct"], 20.0)
        self.assertGreater(rev["model_r2"], 0.94)

        self.assertLess(seats["model_mape_pct"], seats["lag1_baseline_mape_pct"])
        self.assertLess(seats["model_mape_pct"], seats["ma4_baseline_mape_pct"])
        self.assertGreater(seats["mape_reduction_vs_lag1_pct"], 10.0)
        self.assertGreater(seats["model_r2"], 0.94)

        # Stadium playoff renewal lift positive
        ren = fc["stadium_season_renewal_benchmark"]
        self.assertGreater(
            ren["prior_playoff_cohort_renewal_pct"],
            ren["prior_non_playoff_cohort_renewal_pct"],
        )

        # 4. GA4 web session propensity & monotonic cohort separation
        ga4 = live["fan_cohort_propensity_and_ltv"]["ga4_web_propensity_holdout"]
        self.assertGreater(ga4["roc_auc"], 0.90)
        self.assertGreater(ga4["top_decile_lift_multiplier"], 4.5)
        tier_rates = [t["actual_outcome_mean"] for t in ga4["cohort_tiers"]]
        self.assertEqual(tier_rates, sorted(tier_rates, reverse=True))

        # 5. CRM randomized campaign attribution & hurdle Fan LTV lift
        crm_att = live["fan_cohort_propensity_and_ltv"]["crm_randomized_campaign_attribution"]
        self.assertGreater(crm_att["incremental_revenue_per_1k_sends_usd"], 500.0)
        self.assertLess(crm_att["spend_p_value"], 1e-5)

        crm_ltv = live["fan_cohort_propensity_and_ltv"]["crm_propensity_and_fan_ltv_holdout"]
        self.assertGreater(crm_ltv["conversion_roc_auc"], 0.62)
        self.assertGreater(crm_ltv["hurdle_ltv_top_decile_lift_multiplier"], 2.0)
        ltv_tier_means = [t["actual_outcome_mean"] for t in crm_ltv["cohort_tiers"]]
        self.assertEqual(ltv_tier_means, sorted(ltv_tier_means, reverse=True))


if __name__ == "__main__":
    unittest.main()
