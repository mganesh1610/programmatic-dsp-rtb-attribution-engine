# FinTech Acquisition Funnel, Lifecycle Retention & Redshift / dbt Analytics

End-to-end financial-services acquisition funnel, lifecycle retention/churn, SQL audience segmentation, A/B holdout experimentation, and traffic anomaly detection pipeline built on **Amazon Redshift DDL**, **dbt Cloud SQL models**, **Apache Superset BI specs**, **Python / SQLite local execution**, and **Excel (`.xlsx`) / CSV weekly reporting**.

---

## 1. Architecture & Repository Layout

```text
fintech_lifecycle_redshift_dbt_analytics/
├── dbt_project.yml                        # dbt Cloud project config targeting Amazon Redshift
├── sql/
│   └── redshift_ddl.sql                   # Redshift schemas, DISTKEY/SORTKEY tables, suppression registry & views
├── dbt_models/
│   ├── schema.yml                         # Sources, generic tests (unique, not_null, accepted_values) & docs
│   ├── stg_fintech_campaigns.sql          # Deduplication (ROW_NUMBER), opt-out suppression QA & NULLIF unit economics
│   ├── mart_acquisition_ltv_cohorts.sql   # Monthly channel/cohort funnel, Subscriber CAC, retention & 12M LTV mart
│   └── mart_audience_segments.sql         # Reusable suppression-compliant SQL audience segmentation mart
├── superset/
│   └── dashboard_spec.json                # Apache Superset Redshift dataset, metrics, filters & chart export spec
├── run_pipeline.py                        # Zero-dependency pipeline: SHA-256 verify, dbt SQL runner, QA, stats, XLSX/CSV
├── outputs/
│   ├── mart_acquisition_ltv_cohorts.csv   # 64 cohort-channel rows
│   ├── mart_audience_segments.csv         # 6 audience segments (5 eligible + 1 excluded audit bucket)
│   ├── weekly_marketing_summary.csv       # 135 weekly channel reporting rows
│   ├── weekly_marketing_summary.xlsx      # 5-sheet OpenXML Excel workbook for business reporting
│   └── validation_summary.json            # Full machine-readable verification & statistical metrics
└── tests/
    └── test_fintech_lifecycle.py          # Unit and end-to-end integration test suite
```

---

## 2. Verified Public Dataset (SHA-256 Pinned)

| Dataset Key | Source | Records | SHA-256 (`bank-full.csv`) |
| :--- | :--- | :---: | :--- |
| `uci_bank_marketing` | [UCI Bank Marketing (`bank+marketing.zip`)](https://archive.ics.uci.edu/static/public/222/bank+marketing.zip) | 45,211 | `d1513ec63b385506f7cfce9f2c5caa9fe99e7ba4e8c3fa264b3aaf0f849ed32d` |

> Raw downloaded ZIP/CSV files and generated `.sqlite` warehouses are excluded from git via `.gitignore` and auto-verified by SHA-256 on execution.

---

## 3. Exact Verified Results (`outputs/validation_summary.json`)

### A. Redshift & dbt Cloud Data Quality Gate
- **10 / 10 automated QA checks passed (100.0% pass rate)**: cross-layer row reconciliation (`45,211` raw = `45,211` staged = `45,211` cohort mart = `45,211` segment mart), zero duplicate `subscriber_key` values, zero null key/channel/arm fields, `100%` opt-out/fatigue suppression compliance (`1,978` suppressed records excluded from eligible audience segments), `NULLIF` divide-by-zero protection verified, and `PRAGMA integrity_check = ok`.

### B. Acquisition Funnel & Unit Economics by Channel
*Standardized channel touchpoint cost schedule (`cellular` = `$1.85`, `telephone` = `$4.50`, `unknown` = `$1.10`) and 12-month deposit/subscription margin proxy anchored to observed customer balance, default flag, and engagement duration (`>= 180s`).*

| Channel Group | Reached Users | Engaged (`>=180s`) | Subscribers | Subscription CVR (%) | Active Retention (%) | Subscriber CAC ($) | 12M LTV ($) | LTV : CAC |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`mobile_push_sms`** (`cellular`) | 29,285 | 14,952 | 4,369 | **14.92%** | 90.41% | **$33.36** | $146.09 | **4.38x** |
| **`organic_in_app`** (`unknown`) | 13,020 | 6,455 | 530 | 4.07% | 85.66% | $75.33 | $133.46 | 1.77x |
| **`outbound_voice`** (`telephone`) | 2,906 | 1,267 | 390 | 13.42% | **93.85%** | $114.03 | **$163.25** | 1.43x |
| **Blended Total** | **45,211** | **22,674** | **5,289** | **11.70%** | **90.19%** | **$43.51** | **$146.09** | **3.36x** |

### C. Reusable SQL Audience Segments (`mart_audience_segments`)
- **`High_Balance_Retained_VIP`**: `1,767` eligible users (`$4,498.18` avg balance, `$4.29` CAC, `$202.23` 12M LTV, **`47.19x` LTV:CAC**).
- **`Repeat_Responder_Winback`**: `1,159` eligible users (`54.18%` CVR, `92.36%` retention, `$6.81` CAC, **`18.62x` LTV:CAC**).
- **`Mobile_First_Prime_Prospects`**: `5,709` eligible users (`9.35%` CVR, `100.0%` retention, `$49.01` CAC, `2.92x` LTV:CAC).
- **`Engaged_NonSubscriber_Retarget`**: `14,882` eligible engaged non-subscribers queued for lifecycle retargeting (`NULLIF` safe null CAC/LTV).
- **`Standard_InApp_Nurture`**: `19,716` eligible nurture users (`11.47%` CVR, `$40.84` CAC, `2.73x` LTV:CAC).
- **`Suppressed_OptOut_Excluded`**: `1,978` suppressed records (`campaign_touches > 10` or `default = 'yes'`, `$412.16` CAC, `0.18x` LTV:CAC) isolated from outbound activation.

### D. A/B Holdout Experimentation & Guardrail QA
- **Pre-Experiment Power Analysis**: At $\alpha = 0.05$, $80\%$ power, `12.0%` baseline eligible CVR, and `+1.50 pp` MDE, required sample size is **`7,763` per arm** (`15,526` total) — easily satisfied by `43,233` suppression-eligible records.
- **80/20 Holdout SRM & Covariate Balance**: `8,674` holdout control (`20.06%`) vs. `34,559` treatment (`79.94%`), $\chi^2 = 0.1085$ ($p = 0.7418$, no SRM), balanced on age (`41.25` vs `40.90`), balance (`$1,430.69` vs `$1,386.57`), and housing-loan share (`56.28%` vs `55.60%`).
- **Lifecycle Repeat-Cohort Lift**: Repeat-contacted cohort (`n = 8,257`) converted at **`23.07%`** vs. **`9.16%`** for fresh cold outreach (`n = 36,954`), delivering **`+13.91 pp` (`+151.94%` relative)** lift ($z = 35.57$, $p = 4.87 \times 10^{-277}$, 95% CI `[12.96, 14.87] pp`) with lower fatigue breaches (`0.29%` vs `3.17%`) and lower credit-default rates (`0.69%` vs `2.05%`).
- **Mobile Push/SMS vs. Organic In-App Lift**: `14.92%` vs. `4.07%` (**`+10.85 pp` / `+266.50%` relative**, $z = 32.19$, $p = 2.83 \times 10^{-227}$), cutting Subscriber CAC by **55.7%** (`$33.36` vs `$75.33`).

### E. Anomaly & Fraud-Risk Detection
- Evaluated **318 distinct daily campaign cohorts** (mean `142.17` contacts/day, median `29.0`): flagged **`12` extreme traffic spike days** (dual parametric Z-score $\ge 2.5$ & MAD modified Z-score $\ge 5.0$, peaking at `may-15` with `1,126` contacts, $z = 4.59$) and **`10` conversion-rate anomaly days** (`22` total anomalous cohorts).
- Record-level compliance audit identified **`1,196` contact-fatigue cap breaches** (`>10` touches), **`815` credit-default accounts**, and **`12` suspicious high-touch zero-balance outliers** (`duration >= 1200s`, `balance <= 0`, `touches >= 5`).

---

## 4. Verification Commands

```bash
# Run full pipeline (SHA-256 verification, SQLite Redshift/dbt mirror, QA, stats, XLSX/CSV exports)
python3 fintech_lifecycle_redshift_dbt_analytics/run_pipeline.py

# Run unit & integration test suite
python3 -m unittest discover -s fintech_lifecycle_redshift_dbt_analytics/tests -v
```
