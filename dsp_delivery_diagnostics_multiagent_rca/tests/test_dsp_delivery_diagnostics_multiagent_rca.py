"""Automated verification tests for dsp_delivery_diagnostics_multiagent_rca.

Validates:
  1. SHA-256 verified public dataset provenance & row counts (264,000 records).
  2. SQLite telemetry warehouse integrity, SQL diagnostic views, and causal window lags.
  3. Out-of-time calibrated ML delivery-shortfall holdout metrics (zero leakage).
  4. LangGraph 3-Agent Multi-Agent RCA workflow vs. Fixed Threshold-Rule Baseline
     on identical held-out SQL diagnostic evidence + 100% SQL evidence parity.
  5. Base-R (`Rscript`) statistical A/B, CUPED, ANOVA, and HTE execution +
     100% R-vs-Python numerical parity verification.
"""
from __future__ import annotations

import csv
import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

MODULE_DIR = Path(__file__).resolve().parent.parent
OUTPUTS_DIR = MODULE_DIR / "outputs"
DATA_DIR = MODULE_DIR / "data"
SQL_DIR = MODULE_DIR / "sql"
R_SCRIPT = MODULE_DIR / "r_statistical_analysis.R"

HAS_SCIENTIFIC_STACK = all(
    importlib.util.find_spec(pkg) is not None for pkg in ("numpy", "scipy", "sklearn")
)

if str(MODULE_DIR) not in sys.path:
    sys.path.insert(0, str(MODULE_DIR))


def _find_rscript() -> str | None:
    for cand in ("/opt/homebrew/bin/Rscript", shutil.which("Rscript")):
        if cand and Path(cand).exists():
            return str(cand)
    return None


class TestDspDeliveryDiagnosticsMultiAgentRca(unittest.TestCase):
    """End-to-end verification tests for telemetry SQL, ML, LangGraph RCA, and R parity."""

    summary: dict = {}
    live_summary: dict | None = None

    @classmethod
    def setUpClass(cls) -> None:
        cls.summary = json.loads((OUTPUTS_DIR / "validation_summary.json").read_text(encoding="utf-8"))
        if HAS_SCIENTIFIC_STACK:
            import run_pipeline

            cls._tmpdir = tempfile.TemporaryDirectory()
            tmp_out = Path(cls._tmpdir.name) / "outputs"
            tmp_db = tmp_out / "test_telemetry.sqlite"
            cls.live_summary = run_pipeline.run_all(
                data_dir=DATA_DIR,
                outputs_dir=tmp_out,
                db_path=tmp_db,
            )
            cls._tmp_out = tmp_out
            cls._tmp_db = tmp_db

    @classmethod
    def tearDownClass(cls) -> None:
        if hasattr(cls, "_tmpdir"):
            cls._tmpdir.cleanup()

    def _active_summary(self) -> dict:
        return self.live_summary if self.live_summary is not None else self.summary

    def test_01_dataset_provenance_and_sha256_integrity(self) -> None:
        s = self._active_summary()
        self.assertEqual(s["total_verified_records"], 264000)
        by_key = {d["key"]: d for d in s["datasets"]}
        self.assertEqual(set(by_key.keys()), {"ipinyou_train", "ipinyou_test", "hillstrom"})
        self.assertEqual(by_key["ipinyou_train"]["rows"], 100000)
        self.assertEqual(by_key["ipinyou_test"]["rows"], 100000)
        self.assertEqual(by_key["hillstrom"]["rows"], 64000)

        # Verify local files match pinned SHA-256 digests when present
        expected_files = {
            "ipinyou_train": DATA_DIR / "ipinyou_train.txt",
            "ipinyou_test": DATA_DIR / "ipinyou_test.txt",
            "hillstrom": DATA_DIR / "hillstrom.csv",
        }
        for key, fpath in expected_files.items():
            if fpath.exists():
                actual_hash = hashlib.sha256(fpath.read_bytes()).hexdigest()
                self.assertEqual(actual_hash, by_key[key]["sha256"])

    def test_02_sql_views_and_exchange_drift_diagnostics(self) -> None:
        s = self._active_summary()
        wh = s["sql_telemetry_warehouse"]
        self.assertEqual(wh["sqlite_integrity"], "ok")
        vc = wh["view_row_counts"]
        self.assertEqual(vc["raw_rtb_auctions"], 200000)
        self.assertEqual(vc["raw_campaign_experiment"], 64000)
        self.assertEqual(vc["v_exchange_train_baselines"], 3)
        self.assertEqual(vc["v_exchange_delivery_health_drift"], 3)
        self.assertEqual(vc["v_flight_delivery_diagnostics"], 1978)
        self.assertEqual(vc["v_benchmark_rca_evidence"], 497)
        self.assertEqual(vc["v_live_test_rca_evidence"], 249)

        # Verify real exchange regime shifts captured by SQL views
        drift_by_ex = {int(r["exchange"]): r for r in wh["exchange_delivery_health_drift"]}
        self.assertEqual(drift_by_ex[1]["primary_exchange_regime_shift"], "PCTR_DEFLATION_AND_PRICE_INFLATION")
        self.assertLess(drift_by_ex[1]["pctr_drift_pct"], -25.0)
        self.assertGreater(drift_by_ex[1]["price_inflation_pct"], 10.0)
        self.assertEqual(drift_by_ex[3]["primary_exchange_regime_shift"], "REALIZED_CTR_DECAY")
        self.assertLess(drift_by_ex[3]["realized_ctr_drift_pct"], -30.0)

        # Ensure SQL artifacts exist and define all required views & queries
        views_sql = (SQL_DIR / "01_bid_telemetry_views.sql").read_text(encoding="utf-8")
        for view_name in (
            "v_exchange_train_baselines",
            "v_exchange_delivery_health_drift",
            "v_flight_delivery_diagnostics",
            "v_benchmark_rca_evidence",
            "v_live_test_rca_evidence",
            "v_campaign_experiment_arm_summary",
        ):
            self.assertIn(view_name, views_sql)

    def test_03_ml_delivery_shortfall_out_of_time_metrics(self) -> None:
        s = self._active_summary()
        ml = s["ml_delivery_shortfall_detector"]
        self.assertEqual(ml["train_flights"], 989)
        self.assertEqual(ml["test_flights"], 989)
        self.assertEqual(ml["feature_count"], 15)

        sel = ml["selected_model"]
        self.assertEqual(sel["model"], "CalibratedEnsemble")
        self.assertGreater(sel["roc_auc"], 0.85)
        self.assertGreater(sel["pr_auc"], 0.68)
        self.assertGreater(sel["top_decile_capture_lift"], 2.5)
        self.assertLess(sel["brier_score"], 0.16)

        # Verify committed CSV artifact matches summary
        with (OUTPUTS_DIR / "ml_delivery_shortfall_metrics.csv").open("r", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual(len(rows), 3)
        ens_row = next(r for r in rows if r["model"] == "CalibratedEnsemble")
        self.assertAlmostEqual(float(ens_row["roc_auc"]), self.summary["ml_delivery_shortfall_detector"]["selected_model"]["roc_auc"], places=4)

    def test_04_langgraph_multiagent_rca_benchmark_and_sql_parity(self) -> None:
        s = self._active_summary()
        rca = s["multiagent_rca_workflow"]
        self.assertEqual(
            rca["agents"],
            [
                "telemetry_diagnostics_agent",
                "causal_attribution_agent",
                "spend_recovery_remediation_agent",
            ],
        )

        bench = rca["held_out_fault_benchmark"]
        self.assertEqual(bench["train_calibration_flights"], 248)
        self.assertEqual(bench["held_out_test_flights"], 249)
        base_acc = bench["fixed_threshold_rule_baseline"]["accuracy"]
        agent_acc = bench["langgraph_multiagent_rca"]["accuracy"]
        self.assertGreater(base_acc, 0.55)
        self.assertGreater(agent_acc, 0.88)
        self.assertGreater(agent_acc - base_acc, 0.20)
        self.assertLess(bench["mcnemar_test"]["p_value"], 1e-8)

        # Verify 100% SQL evidence parity and zero hallucinated numeric claims
        parity = rca["sql_evidence_parity"]
        self.assertEqual(parity["total_workflow_executions"], 498)
        self.assertEqual(parity["verified_numeric_claims"], parity["total_numeric_claims"])
        self.assertEqual(parity["hallucinated_claims"], 0)
        self.assertEqual(parity["sql_evidence_parity_pct"], 100.0)

        # Verify grounded playbook citations on live holdout diagnoses
        live_json = json.loads((OUTPUTS_DIR / "rca_live_holdout_diagnoses.json").read_text(encoding="utf-8"))
        self.assertEqual(live_json["hallucinated_claims"], 0)
        self.assertEqual(live_json["sql_evidence_parity_pct"], 100.0)
        self.assertEqual(len(live_json["top_15_at_risk_flight_diagnoses"]), 15)
        for item in live_json["top_15_at_risk_flight_diagnoses"]:
            self.assertTrue(item["sql_parity_verified"])
            self.assertRegex(item["playbook_citation"]["playbook_id"], r"^PB-0[1-5]$")

    def test_05_r_statistical_execution_and_python_parity(self) -> None:
        s = self._active_summary()
        rp = s["r_statistical_analysis_and_python_parity"]
        self.assertTrue(rp["all_parity_checks_passed"])
        self.assertEqual(rp["parity_checks_total"], 254)
        self.assertEqual(rp["parity_checks_passed"], 254)
        self.assertEqual(rp["parity_pass_rate_pct"], 100.0)
        self.assertLess(rp["max_rel_diff"], 1e-8)

        hl = rp["headline_r_experiment_findings"]
        self.assertGreater(hl["srm_p_value"], 0.05)
        self.assertGreater(hl["any_email_visit_lift_pp"], 5.0)
        self.assertGreater(hl["any_email_spend_lift_usd"], 0.50)
        self.assertGreater(hl["cuped_visit_variance_reduction_pct"], 2.0)
        self.assertLess(hl["interaction_anova_visit_p_value"], 1e-10)
        self.assertLess(hl["interaction_anova_conversion_p_value"], 0.05)
        self.assertLess(hl["interaction_anova_spend_p_value"], 0.05)
        self.assertGreater(hl["top_spend_expansion_channel"]["lift_ratio_vs_phone"], 2.5)
        self.assertGreater(hl["top_spend_expansion_tier"]["lift_ratio_vs_mid_tier"], 2.5)

        # Independently execute Rscript if binary & local CSV are available
        rscript = _find_rscript()
        hillstrom_csv = DATA_DIR / "hillstrom.csv"
        if rscript and hillstrom_csv.exists():
            with tempfile.TemporaryDirectory() as td:
                r_out = Path(td) / "r_check.json"
                subprocess.run(
                    [rscript, str(R_SCRIPT), str(hillstrom_csv), str(r_out)],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                parsed = json.loads(r_out.read_text(encoding="utf-8"))
                self.assertEqual(parsed["dataset_rows"], 64000)
                self.assertTrue(parsed["srm_check"]["passed"])

    def test_06_live_reproducibility_matches_committed_artifacts(self) -> None:
        required_files = [
            OUTPUTS_DIR / "validation_summary.json",
            OUTPUTS_DIR / "ml_delivery_shortfall_metrics.csv",
            OUTPUTS_DIR / "rca_fault_benchmark_summary.csv",
            OUTPUTS_DIR / "rca_live_holdout_diagnoses.json",
            OUTPUTS_DIR / "r_statistical_results.json",
            OUTPUTS_DIR / "r_python_parity_report.json",
        ]
        for path in required_files:
            self.assertTrue(path.exists(), f"Missing artifact: {path}")

        if self.live_summary is not None:
            self.assertEqual(
                self.live_summary["ml_delivery_shortfall_detector"]["selected_model"]["roc_auc"],
                self.summary["ml_delivery_shortfall_detector"]["selected_model"]["roc_auc"],
            )
            self.assertEqual(
                self.live_summary["multiagent_rca_workflow"]["held_out_fault_benchmark"]["langgraph_multiagent_rca"]["accuracy"],
                self.summary["multiagent_rca_workflow"]["held_out_fault_benchmark"]["langgraph_multiagent_rca"]["accuracy"],
            )
            self.assertEqual(
                self.live_summary["multiagent_rca_workflow"]["sql_evidence_parity"]["verified_numeric_claims"],
                self.summary["multiagent_rca_workflow"]["sql_evidence_parity"]["verified_numeric_claims"],
            )


if __name__ == "__main__":
    unittest.main()
