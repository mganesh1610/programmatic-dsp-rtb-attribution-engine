# Programmatic DSP Delivery Diagnostics, Multi-Agent RCA & Statistical Experimentation

End-to-end programmatic advertising data science submodule combining **SQL bid-event telemetry**, **out-of-time calibrated ML delivery-shortfall detection**, a **deterministic 3-agent LangGraph Root-Cause Analysis (RCA) workflow** benchmarked against a fixed threshold-rule baseline, and **Base-R (`Rscript`) + Python (`NumPy`/`SciPy`) statistical A/B, CUPED, and HTE spend-expansion analysis** on **264,000 SHA-256 verified public records**.

---

## 1. Verified Public Datasets (264,000 Records)

Raw datasets are fetched on demand into gitignored `data/` and verified against pinned SHA-256 digests prior to ingestion:

| Dataset Key | Public Source | Rows | SHA-256 Checksum |
| :--- | :--- | :---: | :--- |
| `ipinyou_train` | Authors' iPinYou Campaign 1458 RTB Sample (Train) | 100,000 | `db0ecc0f49626993a2bbadab0561ddb3307926abc161f823e07b707c10aacefd` |
| `ipinyou_test` | Authors' iPinYou Campaign 1458 RTB Sample (Test) | 100,000 | `ba3dc59962ec8f58ffb0ca3de5c833d4b589fc7215857f4ad7beb92726f24798` |
| `hillstrom` | Hillstrom MineThatData Randomized Campaign Experiment | 64,000 | `0e5893329d8b93cefecc571777672028290ab69865718020c78c7284f291aece` |

---

## 2. Architecture

```text
dsp_delivery_diagnostics_multiagent_rca/
├── sql/
│   ├── 01_bid_telemetry_views.sql      # Exchange baselines, drift, causal window-lag ML view, RCA evidence views
│   └── 02_rca_evidence_queries.sql     # Parameterized SQL tool queries & parity verifier queries
├── r_statistical_analysis.R            # Base-R (stats) SRM, Welch, Holm, CUPED, 3-arm ANOVA, HTE analysis
├── run_pipeline.py                     # End-to-end orchestrator (SQL + ML + LangGraph 3-Agent RCA + R/Python parity)
├── requirements.txt                    # numpy, scipy, scikit-learn, langgraph
├── outputs/
│   ├── validation_summary.json         # Complete machine-readable validation results
│   ├── ml_delivery_shortfall_metrics.csv
│   ├── rca_fault_benchmark_summary.csv
│   ├── rca_live_holdout_diagnoses.json
│   ├── r_statistical_results.json
│   └── r_python_parity_report.json
└── tests/
    └── test_dsp_delivery_diagnostics_multiagent_rca.py
```

### Multi-Agent RCA State Graph (`langgraph.graph.StateGraph`)
1. **`telemetry_diagnostics_agent`** — Executes parameterized SQL queries (`sql/02_rca_evidence_queries.sql`) over `v_benchmark_rca_evidence` / `v_live_test_rca_evidence` to compute exchange-normalized telemetry deltas against strictly TRAIN-only exchange baselines and emits structured anomaly flags.
2. **`causal_attribution_agent`** — Evaluates five delivery root-cause hypotheses (`HEALTHY_ON_PACE`, `BID_FLOOR_SUPPRESSION`, `PCTR_MODEL_UNDER_CALIBRATION`, `PACING_BUDGET_THROTTLING`, `INVENTORY_QUALITY_CTR_DECAY`) using a TRAIN-calibrated multi-factor causal attribution ensemble with zero test-split leakage.
3. **`spend_recovery_remediation_agent`** — Maps the diagnosed root cause to grounded playbook citations (`PB-01` through `PB-05`), outputs ranked remediation actions, and executes an independent **SQL Evidence Parity Verifier** re-querying SQLite to confirm every cited metric matches SQL within `1e-9` tolerance.

---

## 3. Verified Validation Results

### A. Exchange-Level Delivery Health Drift (`v_exchange_delivery_health_drift`, Train vs. Holdout Test)

| Exchange | Clearing Price Shift | Upstream pCTR Drift | Realized CTR Drift | Win-Rate Change | Detected Regime Shift |
| :---: | :---: | :---: | :---: | :---: | :--- |
| **Exchange 1** | **+13.29%** (`60.95 -> 69.05`) | **-31.33%** | -0.19% | **-16.20%** | `PCTR_DEFLATION_AND_PRICE_INFLATION` |
| **Exchange 2** | **+9.29%** (`73.92 -> 80.79`) | +5.50% | -10.93% | **-9.69%** | `CLEARING_PRICE_INFLATION` |
| **Exchange 3** | -1.71% (`60.08 -> 59.05`) | -0.11% | **-35.60%** | **-13.80%** | `REALIZED_CTR_DECAY` |

### B. Out-of-Time Calibrated ML Delivery-Shortfall Classifier (`n_train = 989 -> n_test = 989`)

Predicts next-flight delivery shortfall (`< 80%` of TRAIN median pacing spend) strictly from causal SQL window lags (`t-1..t-3`, zero future overlap):

| Model | Holdout ROC-AUC | Holdout PR-AUC | Brier Score | Top-Decile Precision | Top-Decile Capture Lift |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `CalibratedLogisticRegression` | 0.8712 | 0.6930 | 0.1425 | 80.61% | 2.90x |
| `CalibratedGradientBoosting` | 0.8695 | 0.6897 | 0.1410 | 74.49% | 2.68x |
| **`CalibratedEnsemble` (Selected)** | **0.8739** | **0.7114** | **0.1388** | **82.65%** | **2.97x** |

### C. Held-Out Multi-Agent RCA Benchmark vs. Fixed Threshold-Rule Baseline (`N = 249` Holdout Flights)

Both systems evaluate the **exact same SQL diagnostic evidence table** (`v_benchmark_rca_evidence`, `split = 'test'`) across 5 delivery root-cause classes calibrated strictly on `ipinyou_train`:

| Diagnostic System | Held-Out Accuracy | Correct / Total | Macro-F1 | Accuracy Gain | McNemar Paired Test |
| :--- | :---: | :---: | :---: | :---: | :---: |
| Fixed Threshold-Rule Baseline (TRAIN-calibrated global rules) | 64.26% | 160 / 249 | 0.6184 | — | — |
| **LangGraph 3-Agent Multi-Agent RCA (`StateGraph`)** | **91.57%** | **228 / 249** | **0.9146** | **+27.31 pp** | $\chi^2 = 59.07,\; p = 1.52 \times 10^{-14}$ |

- **SQL Evidence Parity Verification:** **100.00%** (`5,478 / 5,478` emitted numeric claims verified across all `498` workflow executions — `249` benchmark flights + `249` live unperturbed holdout flights — with **0 hallucinated claims**).
- **Live Unperturbed Holdout Diagnostics (`249` real flights):** Automatically flagged `35/83` Exchange 1 flights as `BID_FLOOR_SUPPRESSION` (`24`) or `PCTR_MODEL_UNDER_CALIBRATION` (`11`), directly mirroring the observed Exchange 1 clearing-price and pCTR regime shift.

### D. Base-R Statistical Experiment Analysis & Python Parity (`64,000` Randomized Customers)

Executed natively via `Rscript` (`R version 4.6.1`, base `stats` only) and independently verified against Python (`NumPy` + `SciPy`):

- **R vs. Python Numerical Parity:** **254 / 254 checks passed (`100.0%`)**, `max_rel_diff = 2.82e-09`, `max_abs_diff = 7.51e-07`.
- **Randomization Balance (SRM):** $\chi^2 = 0.2025,\; p = 0.9037$ across equal 3-arm assignment (`21,307` / `21,387` / `21,306`).
- **Overall Treatment Impact (Any E-Mail vs. Control):** Visit **+6.09 pp** (`+57.35%`), Conversion **+0.50 pp** (`+86.53%`), Spend **+$0.597/customer** (`+91.42%`).
- **CUPED Pre-Treatment Covariate Adjustment:** Reduced visit-rate treatment-effect variance by **2.76%** via pre-assignment OLS regression adjustment.
- **3-Arm Interaction ANOVA F-Tests:** Confirmed significant heterogeneous treatment effects on visit ($F = 10.27,\; p = 1.37 \times 10^{-23}$), conversion ($p = 0.0073$), and spend ($p = 0.0164$).
- **Advertiser Spend-Expansion HTE Leaders:**
  - **Multichannel cohort (`n = 7,762`):** **+$1.183** incremental spend per customer ($p = 4.86 \times 10^{-4}$), **2.99x** the spend lift of Phone-only customers.
  - **High-History tier `$350+` (`n = 14,487`):** **+$1.047** incremental spend per customer ($p = 1.48 \times 10^{-4}$), **2.88x** Mid-Tier lift.
  - **Newbie vs. Retained tenure:** Newbie cohort achieved **2.44x** the incremental spend lift of retained customers.

---

## 4. Quick Start & Verification

```bash
pip install -r dsp_delivery_diagnostics_multiagent_rca/requirements.txt
python3 dsp_delivery_diagnostics_multiagent_rca/run_pipeline.py
python3 -m unittest discover -s dsp_delivery_diagnostics_multiagent_rca/tests -v
```
