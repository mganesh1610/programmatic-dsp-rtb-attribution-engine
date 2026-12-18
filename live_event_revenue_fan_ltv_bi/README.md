# Live-Event Revenue, Attendance Pacing, Digital Funnel & Fan LTV BI Suite

End-to-end business intelligence semantic layer, data governance verification harness, and predictive revenue/fan-LTV modeling module built with **Snowflake SQL, Power BI DAX, SQLite parity execution, and pure-stdlib Python**.

Ingests **135,338 SHA-256 verified public records** across live-event box-office ticketing, pro sports stadium attendance & season standings, GA4-style digital storefront sessions, and CRM randomized email marketing campaigns to deliver governed executive KPIs and out-of-sample forecasting & propensity benchmarks.

---

## 1. System Architecture

```text
  5 SHA-256 Verified Public Datasets (135,338 Records)
  ├── Playbill Weekly Box Office Grosses (47,524 rows, 1985-2020)
  ├── Pro-Football-Reference Stadium Attendance (10,846 rows) + Standings (638 rows)
  ├── UCI Online Shoppers GA4-Style Web Sessions (12,330 rows)
  └── Hillstrom CRM & Randomized Email Campaign Experiment (64,000 rows)
                                   │
                                   ▼
  ┌──────────────────────────────────────────────────────────────────────┐
  │ Governed Semantic Warehouse (Snowflake SQL + Local SQLite Parity)    │
  │  • SEM_TICKETING_ATTENDANCE_PACE      • SEM_STADIUM_SEASON_RENEWAL   │
  │  • SEM_GA4_WEB_CONVERSION_FUNNEL      • SEM_CRM_CAMPAIGN_ATTRIB_LTV  │
  │  • Dynamic Masking / Row Access Policies + 10 Automated Audit Checks │
  └──────────────────────────────────────────────────────────────────────┘
                 │                                      │
                 ▼                                      ▼
  ┌─────────────────────────────┐      ┌──────────────────────────────────┐
  │ Power BI Semantic Layer     │      │ Predictive Analytics & Scoring   │
  │ dax/powerbi_semantic_       │      │  • Seasonal Log-Delta Ridge      │
  │   measures.dax              │      │    Revenue & Attendance Forecast │
  │  • Ticket Revenue & RevPAS  │      │  • L2 IRLS Logistic Conversion   │
  │  • Attendance Pace          │      │    Propensity & Cohort Tiers     │
  │  • Season Renewal Rate      │      │  • Randomized ITT Campaign ROI   │
  │  • Fan Lifetime Value (LTV) │      │    & Two-Part Hurdle Fan LTV     │
  │  • Segment Conversion Rate  │      └──────────────────────────────────┘
  │  • Campaign Attribution ROI │                       │
  └─────────────────────────────┘                       ▼
                                        outputs/validation_summary.json
```

---

## 2. Dataset Provenance & SHA-256 Integrity

All source files are downloaded on demand into the gitignored `data/` directory and verified against pinned SHA-256 cryptographic digests before any table load or model training executes.

| Key | Public Source | Rows | SHA-256 Digest |
| :--- | :--- | :---: | :--- |
| `broadway_grosses` | Playbill Weekly Live-Event Box Office & Ticketing Grosses (1985–2020, TidyTuesday commit-pinned) | 47,524 | `1e383807947d11121737abe21c3b134011b878c5bd8a8cc4c6bc4e7cc7b04e4d` |
| `nfl_attendance` | Pro-Football-Reference Weekly Stadium Attendance (2000–2019, TidyTuesday commit-pinned) | 10,846 | `7577b6ff7a80bd16d6bbac0d4bc9ca87dace64c1a75998206bc9769ec75ba9aa` |
| `nfl_standings` | Pro-Football-Reference Franchise Season Standings (2000–2019, TidyTuesday commit-pinned) | 638 | `b4aefa9b334cf32239044f0d3372f188c535856f9b4a595b9bb793808e6edf14` |
| `uci_online_shoppers` | UCI Online Shoppers Purchasing Intention (GA4-Style Web Sessions) | 12,330 | `b3055ee355f59134d851d32641183cb4a8b45def7124d2f50442a042f358e0d9` |
| `hillstrom` | Hillstrom MineThatData CRM & Randomized Email Campaign Experiment | 64,000 | `0e5893329d8b93cefecc571777672028290ab69865718020c78c7284f291aece` |
| **Total** | **5 Verified Public Datasets** | **135,338** | — |

---

## 3. Snowflake Semantic Views & Power BI DAX Measure Catalog

### Snowflake Semantic & Governance Layer (`sql/snowflake_semantic_views.sql`)
- **Semantic Views:** `SEM_TICKETING_ATTENDANCE_PACE`, `SEM_STADIUM_SEASON_RENEWAL`, `SEM_GA4_WEB_CONVERSION_FUNNEL`, `SEM_CRM_CAMPAIGN_ATTRIBUTION_LTV`, and `SEM_EXECUTIVE_REVENUE_FAN_LTV_HUB`.
- **Governance & Compliance:** Tag-based data classification (`DATA_CLASSIFICATION`, `KPI_CERTIFICATION_TIER`), Dynamic Data Masking Policy (`PII_MEMBER_TOKEN_MASK`), Row Access Policy (`RAP_GEO_SEGMENT_ACCESS`), SHA-256 pseudonymized surrogate keys, and cross-layer reconciliation/randomization audit queries.
- **Local Parity Verification (`sql/sqlite_semantic_views.sql`):** Exact ANSI/SQLite mirror executed locally on all 135,338 ingested rows inside `run_pipeline.py`.

### Power BI DAX Semantic Measures (`dax/powerbi_semantic_measures.dax`)
| KPI Folder | Certified DAX Measures |
| :--- | :--- |
| `01_Ticketing_Revenue` | `Ticket Revenue`, `Ticket Revenue PY`, `Ticket Revenue YoY %`, `Average Ticket Price (ATP)`, `Revenue Per Available Seat (RevPAS)`, `Forecast Ticket Revenue`, `Revenue Pace vs Forecast %` |
| `02_Attendance_Pace` | `Seats Sold`, `Available Seat Capacity`, `Venue Capacity Utilization %`, `Attendance Pace`, `YTD Seats Sold`, `Stadium Home Attendance` |
| `03_Season_Renewal` | `Season Renewal Rate`, `Playoff Cohort Renewal Rate`, `Non-Playoff Cohort Renewal Rate`, `Playoff Renewal Lift (bps)` |
| `04_Fan_LTV_Cohorts` | `CRM Member Count`, `Total Historical Member Spend`, `Fan Lifetime Value (LTV)`, `Top-Decile Predicted Fan Spend`, `Top-Decile Fan LTV Lift (x)`, `Platinum VIP Member Share %` |
| `05_Segment_Conversion` | `GA4 Sessions`, `GA4 Converting Sessions`, `Segment Conversion Rate`, `Engaged Session Rate %`, `Top-Decile Segment Conversion Rate`, `Segment Conversion Lift (x)` |
| `06_Campaign_Attribution_ROI` | `Campaign Attributed Revenue`, `Holdout Control Revenue Per Contact`, `Incremental Campaign Revenue`, `Incremental Revenue Per 1K Sends`, `Campaign Attribution ROI` |
| `07_Data_Governance` | `Raw vs Semantic Revenue Variance ($)`, `Governance Audit Pass Rate %` |

---

## 4. Verified Benchmark Results (`outputs/validation_summary.json`)

### A. Out-of-Sample Live-Event Revenue & Attendance Forecasting
Strictly causal ISO-week seasonal log-delta Ridge regression tuned on `2014–2016` validation, refit on `1985–2016` (`37,637` production-weeks), and evaluated once on strict future `2017–2020` holdout (`4,775` production-weeks):

| Forecast Target (2017–2020 Holdout, `n = 4,775`) | Model MAPE | Lag-1 Baseline MAPE | MA-4 Baseline MAPE | Error Reduction vs. Lag-1 | Error Reduction vs. MA-4 | Holdout $R^2$ |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **Weekly Ticket Revenue (`weekly_gross`)** | **8.31%** | 10.95% | 12.06% | **-24.1%** | **-31.1%** | **0.9515** |
| **Weekly Attendance (`seats_sold`)** | **5.22%** | 5.97% | 6.06% | **-12.5%** | **-13.8%** | **0.9503** |

- **Pro Sports Stadium Season Renewal Benchmark (`604` consecutive franchise-seasons, 2000–2019):** Overall YoY home attendance retention is **100.25%**; prior-season playoff cohorts retain **100.78%** vs. **99.92%** for non-playoff cohorts (**+85.5 bps** playoff renewal lift).

### B. Predictive Fan / Buyer Cohort Segmentation & LTV Scoring

| Propensity / LTV Model | Holdout Split | Holdout ROC-AUC | Baseline Outcome | Top-Decile Outcome | Top-Decile Lift | Top-Decile Capture Share |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **GA4 Web Session Conversion (`uci_online_shoppers`)** | 75/25 (`n = 3,082`) | **0.9154** | 14.93% CVR | **73.38% CVR** | **4.92x** | **49.13%** of conversions |
| **GA4 Seasonal Out-of-Time Check (Nov–Dec Q4)** | Feb–Oct → Nov–Dec (`n = 4,725`) | **0.8011** | — | — | **3.62x** | — |
| **CRM Email Conversion Propensity (`hillstrom`)** | 70/30 (`n = 19,200`) | **0.6397** | — | — | **2.24x** | — |
| **CRM Two-Part Hurdle Fan LTV / Spend (`hillstrom`)** | 70/30 (`n = 19,200`) | — | $1.01/member | **$2.22/member** | **2.20x** | **22.00%** of campaign revenue |

- **Randomized Email Campaign Attribution (`n = 64,000`; 42,694 Treated vs. 21,306 Holdout Control):** Treated email cohorts generated **+6.09 pts** site visit lift (`+57.35%` relative, $z = 21.92$, $p = 1.62 \times 10^{-106}$), **+0.495 pts** conversion lift (`+86.53%` relative, $z = 6.91$, $p = 4.99 \times 10^{-12}$), and **$596.80 incremental revenue per 1,000 sends** (`$25,479.61` total incremental revenue, $z = 5.30$, $p = 1.14 \times 10^{-7}$).

### C. SQL Semantic Reconciliation & Governance Parity
- **10/10 automated checks PASS (`100.0%` pass rate):** **$0.00** total revenue and CRM spend reconciliation variance across `$27.30B+` historical box-office gross and `$67,258.13` campaign spend, **0** unit variance across `375.1M+` seats sold, `344.8M+` stadium home attendance, `12,330` GA4 sessions, and `64,000` CRM contacts, `638/638` stadium-to-standings join completeness, balanced randomization (`max deviation 0.08%` from `33.33%`), and `0` unhashed surrogate keys.

---

## 5. Quick Start & Automated Tests

```bash
# Run end-to-end SHA-256 ingestion, SQLite semantic warehouse, forecasting, and Fan LTV pipeline
python3 live_event_revenue_fan_ltv_bi/run_pipeline.py

# Execute full unittest suite
python3 -m unittest discover -s live_event_revenue_fan_ltv_bi/tests -v
```
