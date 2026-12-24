#!/usr/bin/env python3
"""Unit and end-to-end verification tests for fintech_lifecycle_redshift_dbt_analytics."""
from __future__ import annotations

import csv
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

MODULE_DIR = Path(__file__).resolve().parents[1]
if str(MODULE_DIR) not in sys.path:
    sys.path.insert(0, str(MODULE_DIR))

import run_pipeline as rp


class TestSpecsAndArtifacts(unittest.TestCase):
    def test_required_files_exist(self) -> None:
        required = [
            MODULE_DIR / ".gitignore",
            MODULE_DIR / "README.md",
            MODULE_DIR / "dbt_project.yml",
            MODULE_DIR / "run_pipeline.py",
            MODULE_DIR / "sql" / "redshift_ddl.sql",
            MODULE_DIR / "dbt_models" / "schema.yml",
            MODULE_DIR / "dbt_models" / "stg_fintech_campaigns.sql",
            MODULE_DIR / "dbt_models" / "mart_acquisition_ltv_cohorts.sql",
            MODULE_DIR / "dbt_models" / "mart_audience_segments.sql",
            MODULE_DIR / "superset" / "dashboard_spec.json",
            MODULE_DIR / "outputs" / "validation_summary.json",
            MODULE_DIR / "outputs" / "weekly_marketing_summary.csv",
            MODULE_DIR / "outputs" / "weekly_marketing_summary.xlsx",
            MODULE_DIR / "outputs" / "mart_acquisition_ltv_cohorts.csv",
            MODULE_DIR / "outputs" / "mart_audience_segments.csv",
        ]
        for path in required:
            self.assertTrue(path.exists(), f"Missing required artifact: {path}")

    def test_redshift_ddl_and_dbt_sql_contracts(self) -> None:
        ddl_text = (MODULE_DIR / "sql" / "redshift_ddl.sql").read_text(encoding="utf-8")
        for clause in [
            "DISTSTYLE KEY",
            "DISTKEY (subscriber_key)",
            "COMPOUND SORTKEY",
            "opt_out_suppression_registry",
            "vw_campaign_duplicate_audit",
            "NULLIF(",
        ]:
            self.assertIn(clause, ddl_text)

        stg_sql = (MODULE_DIR / "dbt_models" / "stg_fintech_campaigns.sql").read_text(encoding="utf-8")
        for clause in ["ROW_NUMBER() OVER", "is_suppressed", "is_suppression_eligible", "holdout_arm"]:
            self.assertIn(clause, stg_sql)

        mart_sql = (MODULE_DIR / "dbt_models" / "mart_acquisition_ltv_cohorts.sql").read_text(encoding="utf-8")
        self.assertIn("NULLIF(SUM(is_subscribed), 0)", mart_sql)
        self.assertIn("ltv_to_cac_ratio", mart_sql)

    def test_superset_spec_structure(self) -> None:
        spec = json.loads((MODULE_DIR / "superset" / "dashboard_spec.json").read_text(encoding="utf-8"))
        self.assertEqual(spec["metadata"]["tool"], "Apache Superset")
        self.assertEqual(spec["metadata"]["warehouse"], "Amazon Redshift")
        self.assertGreaterEqual(len(spec["datasets"]), 2)
        self.assertGreaterEqual(len(spec["charts"]), 5)
        self.assertGreaterEqual(len(spec["native_filters"]), 3)

    def test_xlsx_workbook_valid_openxml(self) -> None:
        xlsx_path = MODULE_DIR / "outputs" / "weekly_marketing_summary.xlsx"
        with zipfile.ZipFile(xlsx_path, "r") as zf:
            names = set(zf.namelist())
            self.assertIn("[Content_Types].xml", names)
            self.assertIn("xl/workbook.xml", names)
            self.assertIn("xl/worksheets/sheet1.xml", names)
            self.assertIn("xl/worksheets/sheet5.xml", names)
            wb_xml = zf.read("xl/workbook.xml").decode("utf-8")
            for sheet in ["Weekly_Summary", "Channel_Funnel_LTV", "Audience_Segments", "Holdout_Experiment_QA", "Anomaly_Alerts"]:
                self.assertIn(sheet, wb_xml)


class TestStatisticsAndPipelineReconciliation(unittest.TestCase):
    def test_two_proportion_and_power_helpers(self) -> None:
        n_req = rp.required_sample_per_arm(0.12, 0.015, alpha=0.05, power=0.80)
        self.assertGreater(n_req, 5000)
        self.assertLess(n_req, 10000)

        res = rp.two_proportion_test(1000, 150, 1000, 100)
        self.assertAlmostEqual(res["absolute_lift_pp"], 5.0, places=4)
        self.assertLess(res["p_value"], 0.001)

    def test_validation_summary_and_reconciliation(self) -> None:
        summary = json.loads((MODULE_DIR / "outputs" / "validation_summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["dataset"]["rows"], 45211)
        self.assertEqual(summary["dataset"]["sha256"], rp.RAW_CSV_SHA256)
        self.assertTrue(summary["warehouse_and_dbt"]["qa_gate"]["all_passed"])
        self.assertEqual(summary["warehouse_and_dbt"]["qa_gate"]["passed_checks"], 10)

        overall = summary["overall_funnel_unit_economics"]
        self.assertEqual(overall["total_reached"], 45211)
        self.assertEqual(overall["total_eligible"] + overall["total_suppressed"], 45211)
        self.assertEqual(overall["total_retained"] + overall["total_early_churned"], overall["total_subscribers"])

        exp = summary["ab_holdout_experiments"]
        self.assertTrue(exp["power_analysis"]["power_sufficient"])
        self.assertTrue(exp["holdout_80_20_srm_check"]["srm_passed"])
        self.assertGreater(exp["repeat_lifecycle_vs_fresh_acquisition"]["absolute_lift_pp"], 10.0)

        # Verify CSV export row counts match summary
        with (MODULE_DIR / "outputs" / "mart_audience_segments.csv").open("r", encoding="utf-8") as f:
            seg_rows = list(csv.DictReader(f))
        self.assertEqual(sum(int(r["segment_size"]) for r in seg_rows), 45211)

    def test_end_to_end_pipeline_in_temp_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            res = rp.run_pipeline(output_dir=Path(tmp), data_dir=MODULE_DIR / "data")
            self.assertEqual(res["dataset"]["rows"], 45211)
            self.assertTrue(res["warehouse_and_dbt"]["qa_gate"]["all_passed"])
            self.assertTrue((Path(tmp) / "weekly_marketing_summary.xlsx").exists())
            self.assertTrue((Path(tmp) / "validation_summary.json").exists())


if __name__ == "__main__":
    unittest.main()
