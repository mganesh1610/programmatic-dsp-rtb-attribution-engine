# dbt Ad-Tech Product Experimentation & Analytics Engineering Pipeline

Modular dbt-style analytics engineering, LookML semantic layer, GitLab CI/CD QA gate, and pure-Python statistical experimentation framework built on **264,000 SHA-256 verified public ad-tech and randomized campaign records**.

---

## 1. Architecture & Layering

```text
dbt_adtech_product_experimentation/
├── dbt_project.yml                              # dbt project config & dialect targets (Snowflake, Databricks, BigQuery, SQLite)
├── macros/
│   └── kpi_macros.sql                           # Cross-warehouse Jinja SQL macros (safe_divide, rate_pct, binary_flag, spend_efficiency_index)
├── models/
│   ├── staging/
│   │   └── stg_ad_events.sql                    # Unified 264,000-row staging view (64K Hillstrom + 200K iPinYou)
│   ├── intermediate/
│   │   └── int_campaign_feature_metrics.sql     # Feature-engineered cohort metrics table (75 cohorts)
│   ├── marts/
│   │   └── mart_product_experiment_kpis.sql     # Gold-tier KPI mart with control-arm lift & efficiency metrics
│   └── schema.yml                               # Source definitions & column-level dbt tests (unique, not_null, accepted_values, relationships)
├── lookml/
│   ├── ad_product_experimentation.model.lkml    # Looker semantic model & datagroup caching
│   └── ad_experiment_gold_mart.view.lkml        # LookML view mapped to mart_product_experiment_kpis
├── gitlab-ci.yml                                # 4-stage GitLab CI/CD pipeline (lint_sql -> build_models -> data_quality_tests -> statistical_validation)
├── run_pipeline.py                              # Zero-dependency dbt SQL compiler, SQLite warehouse runner, QA gate, OLS & logistic impact engine
├── outputs/
│   ├── mart_product_experiment_kpis.csv         # Gold mart export (75 cohorts)
│   └── validation_summary.json                  # Full machine-readable verification, QA, hypothesis testing, OLS & logistic regression results
└── tests/
    └── test_dbt_adtech_product_experimentation.py
```

---

## 2. Verified Public Datasets (SHA-256 Pinned)

| Dataset Key | Description | Rows | SHA-256 |
| :--- | :--- | :---: | :--- |
| `hillstrom` | Hillstrom MineThatData 3-Arm Randomized E-Mail Experiment | 64,000 | `0e5893329d8b93cefecc571777672028290ab69865718020c78c7284f291aece` |
| `ipinyou_train` | Authors' iPinYou Campaign 1458 RTB Sample (Train Split) | 100,000 | `db0ecc0f49626993a2bbadab0561ddb3307926abc161f823e07b707c10aacefd` |
| `ipinyou_test` | Authors' iPinYou Campaign 1458 RTB Sample (Test Split) | 100,000 | `ba3dc59962ec8f58ffb0ca3de5c833d4b589fc7215857f4ad7beb92726f24798` |

---

## 3. Exact Verified Results (`outputs/validation_summary.json`)

- **dbt SQL & Data Quality QA Gate**: **32 / 32 checks passed (100.0% pass rate)** across `schema.yml` generic tests (`unique`, `not_null`, `accepted_values`, `relationships`), cross-layer row/conversion/engagement reconciliation (`264,000` staged events -> `75` gold mart cohorts), and `PRAGMA integrity_check = ok`.
- **Randomized Experiment Hypothesis Testing (`64,000` Hillstrom assignments)**:
  - **Sample Ratio Mismatch (SRM)**: $\chi^2 = 0.2025$, $p = 0.9037$ (no assignment imbalance across `21,306` / `21,307` / `21,387` arms).
  - **Mens E-Mail vs. No E-Mail**: `+0.6805 pp` conversion lift (`1.2531%` vs. `0.5726%`, `+118.84%` relative, Holm $p = 4.57 \times 10^{-13}$); `+7.6590 pp` visit lift (`18.2757%` vs. `10.6167%`, Holm $p = 1.71 \times 10^{-111}$); `+$0.7698` incremental spend per assigned customer (Welch $t = 5.3001$, $p = 1.16 \times 10^{-7}$).
  - **Womens E-Mail vs. No E-Mail**: `+0.3111 pp` conversion lift (`0.8837%` vs. `0.5726%`, Holm $p = 0.000157$); `+4.5233 pp` visit lift (Holm $p = 3.18 \times 10^{-44}$); `+$0.4244` incremental spend per assigned customer ($p = 0.00113$).
- **Multivariate OLS Regression with HC1 Robust Standard Errors (`spend`, $n = 64,000$)**:
  - `is_mens_email`: `+$0.7695` (`HC1 SE = 0.1452`, $t = 5.3008$, $p = 1.15 \times 10^{-7}$).
  - `is_womens_email`: `+$0.4266` (`HC1 SE = 0.1303`, $t = 3.2750$, $p = 0.00106$).
- **Multivariate Logistic Regression (Newton-Raphson IRLS)**:
  - **Campaign Conversion Odds Ratios**: `is_mens_email` = `2.2053x` ($p = 5.88 \times 10^{-13}$), `is_womens_email` = `1.5502x` ($p = 0.00017$), `in_sample_auc_roc = 0.6397`.
  - **Out-of-Sample RTB Click Calibration (`100,000` TRAIN -> `100,000` TEST)**: AUC-ROC improved from `0.7349` to `0.7544`, Expected Calibration Error (ECE) reduced by **51.06%** (`0.000378` -> `0.000185`), and Log Loss reduced by **10.52%** (`0.005592` -> `0.005004`).

---

## 4. Verification Commands

```bash
# Run full dbt SQL compilation, QA suite, hypothesis tests, and regression models
python3 dbt_adtech_product_experimentation/run_pipeline.py

# Run all unit and end-to-end integration tests
python3 -m unittest discover -s dbt_adtech_product_experimentation/tests -v
```
