#!/usr/bin/env python3
"""Unit and integration tests for dbt_adtech_product_experimentation."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

MODULE_ROOT = Path(__file__).resolve().parents[1]
if str(MODULE_ROOT) not in sys.path:
    sys.path.insert(0, str(MODULE_ROOT))

import run_pipeline as rp  # noqa: E402


class TestDbtCompilerAndSchema(unittest.TestCase):
    def test_required_dbt_lookml_and_ci_artifacts_exist(self) -> None:
        required = [
            "dbt_project.yml",
            "macros/kpi_macros.sql",
            "models/staging/stg_ad_events.sql",
            "models/intermediate/int_campaign_feature_metrics.sql",
            "models/marts/mart_product_experiment_kpis.sql",
            "models/schema.yml",
            "lookml/ad_product_experimentation.model.lkml",
            "lookml/ad_experiment_gold_mart.view.lkml",
            "gitlab-ci.yml",
            "README.md",
        ]
        for rel in required:
            path = MODULE_ROOT / rel
            self.assertTrue(path.exists(), f"Missing artifact: {rel}")
            self.assertGreater(path.stat().st_size, 0, f"Empty artifact: {rel}")

    def test_macro_parsing_and_sql_compilation(self) -> None:
        macros = rp.parse_dbt_macros(MODULE_ROOT / "macros" / "kpi_macros.sql")
        self.assertEqual(
            set(macros.keys()),
            {"safe_divide", "rate_pct", "binary_flag", "spend_efficiency_index"},
        )
        for rel in (
            "models/staging/stg_ad_events.sql",
            "models/intermediate/int_campaign_feature_metrics.sql",
            "models/marts/mart_product_experiment_kpis.sql",
        ):
            compiled = rp.compile_dbt_sql(MODULE_ROOT / rel, macros)
            self.assertNotIn("{{", compiled)
            self.assertNotIn("}}", compiled)
            self.assertIn("SELECT", compiled.upper())

    def test_schema_parser_extracts_tests(self) -> None:
        tests = rp.parse_schema_tests(MODULE_ROOT / "models" / "schema.yml")
        self.assertGreaterEqual(len(tests), 20)
        kinds = {t["test"] for t in tests}
        self.assertEqual(kinds, {"unique", "not_null", "accepted_values", "relationships"})


class TestStatisticalPrimitives(unittest.TestCase):
    def test_difference_of_proportions_and_holm(self) -> None:
        res = rp.difference_of_proportions(25, 1000, 10, 1000)
        self.assertAlmostEqual(res["absolute_lift_pp"], 1.5, places=4)
        self.assertLess(res["two_sided_p_value"], 0.05)
        self.assertEqual(rp.holm_bonferroni([0.04, 0.01, 0.03]), [0.06, 0.03, 0.06])

    def test_ols_recovers_known_linear_relationship(self) -> None:
        # y = 2.0 + 3.0 * x1 - 1.5 * x2
        X = [
            [1.0, 0.0, 0.0],
            [1.0, 1.0, 0.0],
            [1.0, 0.0, 1.0],
            [1.0, 1.0, 1.0],
            [1.0, 2.0, 1.0],
            [1.0, 1.0, 2.0],
        ]
        y = [2.0 + 3.0 * r[1] - 1.5 * r[2] for r in X]
        fit = rp.fit_ols_hc1(X, y, ["intercept", "x1", "x2"])
        self.assertAlmostEqual(fit["coefficients"]["intercept"]["estimate"], 2.0, places=5)
        self.assertAlmostEqual(fit["coefficients"]["x1"]["estimate"], 3.0, places=5)
        self.assertAlmostEqual(fit["coefficients"]["x2"]["estimate"], -1.5, places=5)
        self.assertAlmostEqual(fit["r_squared"], 1.0, places=5)

    def test_logistic_regression_separates_signal(self) -> None:
        X = [[1.0, -2.0], [1.0, -1.5], [1.0, -1.0], [1.0, 1.0], [1.0, 1.5], [1.0, 2.0]]
        y = [0, 0, 0, 1, 1, 1]
        fit = rp.fit_logistic_irls(X, y, ["intercept", "signal"], l2_ridge=1e-3)
        self.assertGreater(fit["coefficients"]["signal"]["log_odds"], 1.0)
        self.assertGreater(fit["in_sample_auc_roc"], 0.99)


class TestEndToEndPipeline(unittest.TestCase):
    def test_full_pipeline_and_100_pct_qa_gate(self) -> None:
        summary = rp.run_pipeline()
        qa = summary["dbt_qa_summary"]
        self.assertEqual(qa["failed"], 0)
        self.assertEqual(qa["pass_rate_pct"], 100.0)
        self.assertEqual(summary["dbt_pipeline_metrics"]["total_staged_events"], 264000)

        # Validate LookML references match gold mart model
        model_lkml = (MODULE_ROOT / "lookml" / "ad_product_experimentation.model.lkml").read_text(encoding="utf-8")
        view_lkml = (MODULE_ROOT / "lookml" / "ad_experiment_gold_mart.view.lkml").read_text(encoding="utf-8")
        self.assertIn("ad_experiment_gold_mart", model_lkml)
        self.assertIn("mart_product_experiment_kpis", view_lkml)

        # Validate GitLab CI stages
        ci_text = (MODULE_ROOT / "gitlab-ci.yml").read_text(encoding="utf-8")
        self.assertIn("data_quality_tests", ci_text)
        self.assertIn("statistical_validation", ci_text)

        # Validate persisted validation_summary.json matches returned summary
        persisted = json.loads((MODULE_ROOT / "outputs" / "validation_summary.json").read_text(encoding="utf-8"))
        self.assertEqual(persisted["dbt_qa_summary"]["passed"], qa["passed"])
        self.assertGreater(persisted["experiment_hypothesis_testing"]["contrasts"][0]["conversion"]["absolute_lift_pp"], 0.5)
        self.assertGreater(persisted["ols_regression_spend_impact"]["coefficients"]["is_mens_email"]["estimate"], 0.5)
        self.assertGreater(persisted["logistic_regression_impact"]["rtb_click_calibration_holdout"]["test_ece_reduction_pct"], 30.0)


if __name__ == "__main__":
    unittest.main()
