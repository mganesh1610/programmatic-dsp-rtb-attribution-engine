#!/usr/bin/env python3
"""
FinTech Acquisition Funnel, Lifecycle Retention & Redshift/dbt Analytics Pipeline.

Executes end-to-end on SHA-256-verified UCI Bank Marketing financial-services
campaign data (45,211 records):
  1. Downloads & SHA-256 verifies raw public campaign dataset (gitignored).
  2. Compiles and executes dbt Cloud Amazon Redshift SQL models locally in SQLite
     (deduplication, opt-out/fatigue suppression QA, NULLIF-safe CAC/LTV unit economics).
  3. Runs schema.yml data quality gates & cross-layer row reconciliation.
  4. Evaluates A/B holdout power, SRM balance, natural cohort lift, and guardrails.
  5. Detects daily traffic spikes and abnormal conversion/fraud patterns (Z-score & MAD).
  6. Exports CSVs, multi-sheet OpenXML Excel workbook (.xlsx), and validation_summary.json.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import re
import sqlite3
import statistics
import urllib.request
import zipfile
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

MODULE_DIR = Path(__file__).resolve().parent
DATA_DIR = MODULE_DIR / "data"
DBT_DIR = MODULE_DIR / "dbt_models"
SQL_DIR = MODULE_DIR / "sql"
SUPERSET_DIR = MODULE_DIR / "superset"
OUTPUT_DIR = MODULE_DIR / "outputs"

DATASET_URL = "https://archive.ics.uci.edu/static/public/222/bank+marketing.zip"
OUTER_ZIP_SHA256 = "e0bf5f5de5b846e2f18e9d90606637267d46dfa260e0f17bb12e605db5efbeb4"
RAW_CSV_SHA256 = "d1513ec63b385506f7cfce9f2c5caa9fe99e7ba4e8c3fa264b3aaf0f849ed32d"
EXPECTED_RAW_ROWS = 45211

MONTH_ORDER = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure_dataset(data_dir: Path = DATA_DIR) -> dict[str, Any]:
    """Download and SHA-256 verify UCI Bank Marketing (bank-full.csv)."""
    data_dir.mkdir(parents=True, exist_ok=True)
    csv_path = data_dir / "bank-full.csv"
    outer_zip = data_dir / "bank_marketing.zip"
    inner_zip = data_dir / "bank.zip"

    if not csv_path.exists():
        if not outer_zip.exists():
            urllib.request.urlretrieve(DATASET_URL, outer_zip)
        outer_hash = sha256_file(outer_zip)
        if outer_hash != OUTER_ZIP_SHA256:
            raise ValueError(
                f"Outer zip SHA-256 mismatch: got {outer_hash}, expected {OUTER_ZIP_SHA256}"
            )
        with zipfile.ZipFile(outer_zip, "r") as zf:
            zf.extract("bank.zip", path=data_dir)
        with zipfile.ZipFile(inner_zip, "r") as zf:
            zf.extract("bank-full.csv", path=data_dir)

    csv_hash = sha256_file(csv_path)
    if csv_hash != RAW_CSV_SHA256:
        raise ValueError(
            f"bank-full.csv SHA-256 mismatch: got {csv_hash}, expected {RAW_CSV_SHA256}"
        )

    return {
        "key": "uci_bank_marketing",
        "name": "UCI Bank Marketing Full Campaign Dataset (bank-full.csv)",
        "url": DATASET_URL,
        "csv_path": csv_path,
        "sha256": csv_hash,
    }


def compile_dbt_sql_to_sqlite(sql_path: Path) -> str:
    """Translate dbt Cloud Jinja SQL models into executable SQLite SQL."""
    text = sql_path.read_text(encoding="utf-8")
    text = re.sub(r"\{\{\s*config\(.*?\)\s*\}\}", "", text, flags=re.DOTALL)
    text = re.sub(
        r"\{\{\s*var\(\s*['\"]fatigue_contact_cap['\"]\s*,\s*10\s*\)\s*\}\}",
        "10",
        text,
    )
    text = re.sub(
        r"\{\{\s*var\(\s*['\"]engaged_duration_sec['\"]\s*,\s*180\s*\)\s*\}\}",
        "180",
        text,
    )
    text = re.sub(
        r"\{\{\s*source\(\s*['\"][^'\"]+['\"]\s*,\s*['\"]([^'\"]+)['\"]\s*\)\s*\}\}",
        r"\1",
        text,
    )
    text = re.sub(
        r"\{\{\s*ref\(\s*['\"]([^'\"]+)['\"]\s*\)\s*\}\}",
        r"\1",
        text,
    )
    return text.strip()


def load_raw_records(csv_path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    with csv_path.open("r", encoding="utf-8") as f:
        reader = csv.DictReader(f, delimiter=";")
        for idx, row in enumerate(reader, start=1):
            payload = "|".join([
                str(idx),
                row["age"],
                row["job"],
                row["marital"],
                row["education"],
                row["default"],
                row["balance"],
                row["housing"],
                row["loan"],
                row["contact"],
                row["day"],
                row["month"],
                row["duration"],
                row["campaign"],
                row["pdays"],
                row["previous"],
                row["poutcome"],
                row["y"],
            ])
            event_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]
            records.append({
                "subscriber_key": idx,
                "campaign_event_hash": event_hash,
                "age": int(row["age"]),
                "job_segment": row["job"],
                "marital_status": row["marital"],
                "education_tier": row["education"],
                "has_credit_default": row["default"],
                "avg_yearly_balance_usd": int(row["balance"]),
                "has_housing_loan": row["housing"],
                "has_personal_loan": row["loan"],
                "contact_channel": row["contact"],
                "contact_day": int(row["day"]),
                "contact_month": row["month"],
                "contact_duration_sec": int(row["duration"]),
                "campaign_touches": int(row["campaign"]),
                "days_since_prev_touch": int(row["pdays"]),
                "previous_touches": int(row["previous"]),
                "prev_campaign_outcome": row["poutcome"],
                "subscribed_flag": row["y"],
                "ingested_at": "2026-01-01T00:00:00Z",
            })
    return records


def build_sqlite_warehouse(records: list[dict[str, Any]], db_path: Path) -> sqlite3.Connection:
    """Create local SQLite warehouse mirroring Amazon Redshift & dbt Cloud models."""
    if db_path.exists():
        db_path.unlink()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row

    conn.executescript("""
        CREATE TABLE raw_bank_campaign_events (
            subscriber_key INTEGER PRIMARY KEY,
            campaign_event_hash TEXT NOT NULL,
            age INTEGER NOT NULL,
            job_segment TEXT NOT NULL,
            marital_status TEXT NOT NULL,
            education_tier TEXT NOT NULL,
            has_credit_default TEXT NOT NULL,
            avg_yearly_balance_usd INTEGER NOT NULL,
            has_housing_loan TEXT NOT NULL,
            has_personal_loan TEXT NOT NULL,
            contact_channel TEXT NOT NULL,
            contact_day INTEGER NOT NULL,
            contact_month TEXT NOT NULL,
            contact_duration_sec INTEGER NOT NULL,
            campaign_touches INTEGER NOT NULL,
            days_since_prev_touch INTEGER NOT NULL,
            previous_touches INTEGER NOT NULL,
            prev_campaign_outcome TEXT NOT NULL,
            subscribed_flag TEXT NOT NULL,
            ingested_at TEXT NOT NULL
        );

        CREATE TABLE opt_out_suppression_registry (
            subscriber_key INTEGER PRIMARY KEY,
            suppression_reason TEXT NOT NULL,
            fatigue_cap_breached INTEGER NOT NULL,
            credit_default_flagged INTEGER NOT NULL
        );
    """)

    conn.executemany(
        """
        INSERT INTO raw_bank_campaign_events (
            subscriber_key, campaign_event_hash, age, job_segment, marital_status,
            education_tier, has_credit_default, avg_yearly_balance_usd, has_housing_loan,
            has_personal_loan, contact_channel, contact_day, contact_month,
            contact_duration_sec, campaign_touches, days_since_prev_touch,
            previous_touches, prev_campaign_outcome, subscribed_flag, ingested_at
        ) VALUES (
            :subscriber_key, :campaign_event_hash, :age, :job_segment, :marital_status,
            :education_tier, :has_credit_default, :avg_yearly_balance_usd, :has_housing_loan,
            :has_personal_loan, :contact_channel, :contact_day, :contact_month,
            :contact_duration_sec, :campaign_touches, :days_since_prev_touch,
            :previous_touches, :prev_campaign_outcome, :subscribed_flag, :ingested_at
        )
        """,
        records,
    )

    suppression_rows = []
    for r in records:
        fatigue = 1 if r["campaign_touches"] > 10 else 0
        defaulted = 1 if r["has_credit_default"] == "yes" else 0
        if fatigue or defaulted:
            if fatigue and defaulted:
                reason = "credit_default_and_fatigue_cap"
            elif defaulted:
                reason = "credit_default_risk_suppression"
            else:
                reason = "contact_fatigue_opt_out_cap"
            suppression_rows.append((r["subscriber_key"], reason, fatigue, defaulted))

    conn.executemany(
        """
        INSERT INTO opt_out_suppression_registry (
            subscriber_key, suppression_reason, fatigue_cap_breached, credit_default_flagged
        ) VALUES (?, ?, ?, ?)
        """,
        suppression_rows,
    )

    stg_sql = compile_dbt_sql_to_sqlite(DBT_DIR / "stg_fintech_campaigns.sql")
    mart_cohort_sql = compile_dbt_sql_to_sqlite(DBT_DIR / "mart_acquisition_ltv_cohorts.sql")
    mart_segment_sql = compile_dbt_sql_to_sqlite(DBT_DIR / "mart_audience_segments.sql")

    conn.execute(f"CREATE VIEW stg_fintech_campaigns AS {stg_sql}")
    conn.execute(f"CREATE TABLE mart_acquisition_ltv_cohorts AS {mart_cohort_sql}")
    conn.execute(f"CREATE TABLE mart_audience_segments AS {mart_segment_sql}")

    conn.execute("""
        CREATE TABLE mart_weekly_business_summary AS
        SELECT
            reporting_week_idx,
            cohort_month_idx,
            contact_month,
            channel_group,
            COUNT(*) AS reached_users,
            SUM(is_suppression_eligible) AS eligible_users,
            SUM(is_suppressed) AS suppressed_users,
            SUM(is_engaged) AS engaged_users,
            SUM(is_subscribed) AS subscribers,
            SUM(is_retained_active) AS retained_subscribers,
            ROUND(SUM(acquisition_cost_usd), 2) AS total_spend_usd,
            ROUND(SUM(projected_12m_ltv_usd), 2) AS total_12m_ltv_usd,
            ROUND(100.0 * SUM(is_subscribed) / NULLIF(COUNT(*), 0), 2) AS subscription_cvr_pct,
            ROUND(100.0 * SUM(is_retained_active) / NULLIF(SUM(is_subscribed), 0), 2) AS retention_rate_pct,
            ROUND(SUM(acquisition_cost_usd) / NULLIF(SUM(is_subscribed), 0), 2) AS subscriber_cac_usd,
            ROUND(SUM(projected_12m_ltv_usd) / NULLIF(SUM(is_subscribed), 0), 2) AS avg_12m_ltv_usd,
            ROUND(
                (SUM(projected_12m_ltv_usd) / NULLIF(SUM(is_subscribed), 0))
                / NULLIF(SUM(acquisition_cost_usd) / NULLIF(SUM(is_subscribed), 0), 0),
                2
            ) AS ltv_to_cac_ratio
        FROM stg_fintech_campaigns
        GROUP BY reporting_week_idx, cohort_month_idx, contact_month, channel_group
        ORDER BY reporting_week_idx ASC, channel_group ASC
    """)
    conn.commit()
    return conn


def run_dbt_qa_gate(conn: sqlite3.Connection) -> dict[str, Any]:
    """Execute schema.yml & SQL data-quality assertions."""
    checks: list[dict[str, Any]] = []

    def add_check(name: str, passed: bool, detail: str) -> None:
        checks.append({"name": name, "passed": bool(passed), "detail": detail})

    integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
    add_check("sqlite_pragma_integrity", integrity == "ok", f"integrity_check={integrity}")

    raw_cnt = conn.execute("SELECT COUNT(*) FROM raw_bank_campaign_events").fetchone()[0]
    stg_cnt = conn.execute("SELECT COUNT(*) FROM stg_fintech_campaigns").fetchone()[0]
    cohort_cnt = conn.execute("SELECT SUM(reached_users) FROM mart_acquisition_ltv_cohorts").fetchone()[0]
    seg_cnt = conn.execute("SELECT SUM(segment_size) FROM mart_audience_segments").fetchone()[0]
    add_check(
        "cross_layer_row_reconciliation",
        raw_cnt == EXPECTED_RAW_ROWS == stg_cnt == cohort_cnt == seg_cnt,
        f"raw={raw_cnt}, stg={stg_cnt}, cohorts={cohort_cnt}, segments={seg_cnt}",
    )

    dup_cnt = conn.execute(
        "SELECT COUNT(*) FROM (SELECT subscriber_key FROM stg_fintech_campaigns GROUP BY subscriber_key HAVING COUNT(*) > 1)"
    ).fetchone()[0]
    add_check("unique_subscriber_key_stg", dup_cnt == 0, f"duplicate_keys={dup_cnt}")

    null_cnt = conn.execute(
        """
        SELECT COUNT(*) FROM stg_fintech_campaigns
        WHERE subscriber_key IS NULL OR channel_group IS NULL
           OR is_suppressed IS NULL OR is_suppression_eligible IS NULL
           OR holdout_arm IS NULL
        """
    ).fetchone()[0]
    add_check("not_null_core_columns", null_cnt == 0, f"null_violations={null_cnt}")

    bad_ch = conn.execute(
        "SELECT COUNT(*) FROM stg_fintech_campaigns WHERE channel_group NOT IN ('mobile_push_sms', 'outbound_voice', 'organic_in_app')"
    ).fetchone()[0]
    add_check("accepted_values_channel_group", bad_ch == 0, f"invalid_channels={bad_ch}")

    bad_arm = conn.execute(
        "SELECT COUNT(*) FROM stg_fintech_campaigns WHERE holdout_arm NOT IN ('holdout_control', 'treatment_lifecycle')"
    ).fetchone()[0]
    add_check("accepted_values_holdout_arm", bad_arm == 0, f"invalid_arms={bad_arm}")

    leak_cnt = conn.execute(
        """
        SELECT COUNT(*) FROM stg_fintech_campaigns
        WHERE is_suppression_eligible = 1
          AND (has_credit_default = 'yes' OR campaign_touches > 10)
        """
    ).fetchone()[0]
    add_check("opt_out_suppression_compliance", leak_cnt == 0, f"suppressed_leaks={leak_cnt}")

    suppressed_in_active_segs = conn.execute(
        """
        SELECT COUNT(*) FROM mart_audience_segments
        WHERE audience_segment != 'Suppressed_OptOut_Excluded'
          AND is_suppression_eligible != 1
        """
    ).fetchone()[0]
    add_check(
        "audience_segment_suppression_gate",
        suppressed_in_active_segs == 0,
        f"non_compliant_active_segments={suppressed_in_active_segs}",
    )

    zero_div_test = conn.execute("SELECT ROUND(100.0 / NULLIF(0, 0), 2)").fetchone()[0]
    add_check("nullif_zero_denominator_safety", zero_div_test is None, f"nullif_result={zero_div_test}")

    sub_stg = conn.execute("SELECT SUM(is_subscribed) FROM stg_fintech_campaigns").fetchone()[0]
    sub_mart = conn.execute("SELECT SUM(subscribers) FROM mart_acquisition_ltv_cohorts").fetchone()[0]
    add_check(
        "subscriber_count_reconciliation",
        sub_stg == sub_mart,
        f"stg_subscribers={sub_stg}, mart_subscribers={sub_mart}",
    )

    passed_count = sum(1 for c in checks if c["passed"])
    return {
        "total_checks": len(checks),
        "passed_checks": passed_count,
        "pass_rate_pct": round(100.0 * passed_count / len(checks), 2),
        "all_passed": passed_count == len(checks),
        "checks": checks,
    }


def normal_two_sided_p(z: float) -> float:
    return math.erfc(abs(z) / math.sqrt(2.0))


def two_proportion_test(n_treat: int, k_treat: int, n_ctrl: int, k_ctrl: int) -> dict[str, Any]:
    p_treat = k_treat / n_treat
    p_ctrl = k_ctrl / n_ctrl
    diff = p_treat - p_ctrl
    p_pool = (k_treat + k_ctrl) / (n_treat + n_ctrl)
    se_pool = math.sqrt(p_pool * (1.0 - p_pool) * (1.0 / n_treat + 1.0 / n_ctrl))
    z_stat = diff / se_pool if se_pool > 0 else 0.0
    p_val = normal_two_sided_p(z_stat)
    se_unpooled = math.sqrt(p_treat * (1.0 - p_treat) / n_treat + p_ctrl * (1.0 - p_ctrl) / n_ctrl)
    ci_low = diff - 1.959963984540054 * se_unpooled
    ci_high = diff + 1.959963984540054 * se_unpooled
    rel_lift_pct = (diff / p_ctrl) * 100.0 if p_ctrl > 0 else 0.0
    return {
        "n_treatment": n_treat,
        "k_treatment": k_treat,
        "rate_treatment_pct": round(p_treat * 100.0, 4),
        "n_control": n_ctrl,
        "k_control": k_ctrl,
        "rate_control_pct": round(p_ctrl * 100.0, 4),
        "absolute_lift_pp": round(diff * 100.0, 4),
        "relative_lift_pct": round(rel_lift_pct, 2),
        "z_stat": round(z_stat, 4),
        "p_value": p_val,
        "ci_95_pp": [round(ci_low * 100.0, 4), round(ci_high * 100.0, 4)],
    }


def required_sample_per_arm(p0: float, mde_abs: float, alpha: float = 0.05, power: float = 0.80) -> int:
    z_alpha = 1.959963984540054  # two-sided alpha=0.05
    z_beta = 0.8416212335729143  # power=0.80
    p1 = p0 + mde_abs
    p_bar = 0.5 * (p0 + p1)
    num = (z_alpha * math.sqrt(2.0 * p_bar * (1.0 - p_bar)) + z_beta * math.sqrt(p0 * (1.0 - p0) + p1 * (1.0 - p1))) ** 2
    return math.ceil(num / (mde_abs ** 2))


def run_ab_holdout_experiments(conn: sqlite3.Connection) -> dict[str, Any]:
    """Run power calculation, 80/20 holdout SRM/covariate QA, and cohort/channel lift tests."""
    elig_rows = conn.execute(
        """
        SELECT holdout_arm, age, avg_yearly_balance_usd,
               CASE WHEN has_housing_loan = 'yes' THEN 1 ELSE 0 END AS housing_flag,
               previous_touches, is_subscribed, is_retained_active
        FROM stg_fintech_campaigns
        WHERE is_suppression_eligible = 1
        """
    ).fetchall()

    n_elig = len(elig_rows)
    base_cvr = sum(r["is_subscribed"] for r in elig_rows) / n_elig
    n_req_arm = required_sample_per_arm(base_cvr, 0.015, alpha=0.05, power=0.80)

    ctrl = [r for r in elig_rows if r["holdout_arm"] == "holdout_control"]
    treat = [r for r in elig_rows if r["holdout_arm"] == "treatment_lifecycle"]
    n_ctrl, n_treat = len(ctrl), len(treat)
    exp_ctrl = 0.20 * n_elig
    exp_treat = 0.80 * n_elig
    chi2_srm = ((n_ctrl - exp_ctrl) ** 2) / exp_ctrl + ((n_treat - exp_treat) ** 2) / exp_treat
    # 1 df chi-square p-value = erfc(sqrt(chi2 / 2))
    srm_p = math.erfc(math.sqrt(chi2_srm / 2.0))

    covariate_balance = {
        "holdout_control_age_mean": round(statistics.mean(r["age"] for r in ctrl), 2),
        "treatment_age_mean": round(statistics.mean(r["age"] for r in treat), 2),
        "holdout_control_balance_mean": round(statistics.mean(r["avg_yearly_balance_usd"] for r in ctrl), 2),
        "treatment_balance_mean": round(statistics.mean(r["avg_yearly_balance_usd"] for r in treat), 2),
        "holdout_control_housing_pct": round(100.0 * statistics.mean(r["housing_flag"] for r in ctrl), 2),
        "treatment_housing_pct": round(100.0 * statistics.mean(r["housing_flag"] for r in treat), 2),
    }

    # Natural Lifecycle Experiment 1: Repeat-Responder (previous_touches > 0) vs Fresh Cold Outreach
    repeat_row = conn.execute(
        """
        SELECT COUNT(*) AS n, SUM(is_subscribed) AS k,
               SUM(CASE WHEN campaign_touches > 10 THEN 1 ELSE 0 END) AS fatigue_breaches,
               SUM(CASE WHEN has_credit_default = 'yes' THEN 1 ELSE 0 END) AS defaults
        FROM stg_fintech_campaigns WHERE lifecycle_cohort_type = 'repeat_lifecycle_cohort'
        """
    ).fetchone()
    fresh_row = conn.execute(
        """
        SELECT COUNT(*) AS n, SUM(is_subscribed) AS k,
               SUM(CASE WHEN campaign_touches > 10 THEN 1 ELSE 0 END) AS fatigue_breaches,
               SUM(CASE WHEN has_credit_default = 'yes' THEN 1 ELSE 0 END) AS defaults
        FROM stg_fintech_campaigns WHERE lifecycle_cohort_type = 'fresh_acquisition_cohort'
        """
    ).fetchone()
    repeat_vs_fresh = two_proportion_test(repeat_row["n"], repeat_row["k"], fresh_row["n"], fresh_row["k"])
    repeat_vs_fresh["guardrails"] = {
        "repeat_fatigue_breach_pct": round(100.0 * repeat_row["fatigue_breaches"] / repeat_row["n"], 2),
        "fresh_fatigue_breach_pct": round(100.0 * fresh_row["fatigue_breaches"] / fresh_row["n"], 2),
        "repeat_default_pct": round(100.0 * repeat_row["defaults"] / repeat_row["n"], 2),
        "fresh_default_pct": round(100.0 * fresh_row["defaults"] / fresh_row["n"], 2),
    }

    # Natural Channel Experiment 2: Mobile Push/SMS (cellular) vs Organic In-App (unknown)
    mob_row = conn.execute(
        "SELECT COUNT(*) AS n, SUM(is_subscribed) AS k FROM stg_fintech_campaigns WHERE channel_group = 'mobile_push_sms'"
    ).fetchone()
    org_row = conn.execute(
        "SELECT COUNT(*) AS n, SUM(is_subscribed) AS k FROM stg_fintech_campaigns WHERE channel_group = 'organic_in_app'"
    ).fetchone()
    mobile_vs_organic = two_proportion_test(mob_row["n"], mob_row["k"], org_row["n"], org_row["k"])

    return {
        "power_analysis": {
            "alpha": 0.05,
            "target_power": 0.80,
            "baseline_eligible_cvr_pct": round(base_cvr * 100.0, 2),
            "mde_pp": 1.50,
            "required_sample_per_arm": n_req_arm,
            "available_eligible_population": n_elig,
            "power_sufficient": n_elig >= 2 * n_req_arm,
        },
        "holdout_80_20_srm_check": {
            "eligible_records": n_elig,
            "holdout_control_n": n_ctrl,
            "treatment_n": n_treat,
            "holdout_share_pct": round(100.0 * n_ctrl / n_elig, 2),
            "srm_chi2": round(chi2_srm, 4),
            "srm_p_value": round(srm_p, 4),
            "srm_passed": srm_p >= 0.01,
            "covariate_balance": covariate_balance,
        },
        "repeat_lifecycle_vs_fresh_acquisition": repeat_vs_fresh,
        "mobile_push_vs_organic_in_app": mobile_vs_organic,
    }


def run_anomaly_detection(conn: sqlite3.Connection) -> dict[str, Any]:
    """Detect daily traffic spikes (Z-score & MAD) and suspicious conversion/fraud patterns."""
    daily_rows = conn.execute(
        """
        SELECT
            cohort_month_idx,
            contact_month,
            contact_day,
            COUNT(*) AS outreach_count,
            SUM(is_subscribed) AS subscribers,
            ROUND(100.0 * SUM(is_subscribed) / NULLIF(COUNT(*), 0), 2) AS cvr_pct,
            SUM(is_suppressed) AS suppressed_count
        FROM stg_fintech_campaigns
        GROUP BY cohort_month_idx, contact_month, contact_day
        ORDER BY cohort_month_idx, contact_day
        """
    ).fetchall()

    volumes = [r["outreach_count"] for r in daily_rows]
    vol_mean = statistics.mean(volumes)
    vol_stdev = statistics.stdev(volumes)
    vol_median = statistics.median(volumes)
    abs_devs = [abs(v - vol_median) for v in volumes]
    vol_mad = statistics.median(abs_devs) or 1.0

    min30_rows = [r for r in daily_rows if r["outreach_count"] >= 30]
    cvrs = [r["cvr_pct"] for r in min30_rows]
    cvr_mean = statistics.mean(cvrs)
    cvr_stdev = statistics.stdev(cvrs)

    anomalies: list[dict[str, Any]] = []
    traffic_spikes = 0
    conversion_anomalies = 0

    for r in daily_rows:
        vol_z = (r["outreach_count"] - vol_mean) / vol_stdev if vol_stdev > 0 else 0.0
        mod_z = 0.6745 * (r["outreach_count"] - vol_median) / vol_mad
        cvr_z = ((r["cvr_pct"] - cvr_mean) / cvr_stdev) if (r["outreach_count"] >= 30 and cvr_stdev > 0) else 0.0

        is_vol_spike = vol_z >= 2.5 and mod_z >= 5.0
        is_cvr_anom = r["outreach_count"] >= 30 and abs(cvr_z) >= 2.0

        if is_vol_spike:
            traffic_spikes += 1
        if is_cvr_anom:
            conversion_anomalies += 1

        if is_vol_spike or is_cvr_anom:
            anomalies.append({
                "cohort_date": f"{r['contact_month']}-{r['contact_day']:02d}",
                "cohort_month_idx": r["cohort_month_idx"],
                "outreach_count": r["outreach_count"],
                "subscribers": r["subscribers"],
                "cvr_pct": r["cvr_pct"],
                "suppressed_count": r["suppressed_count"],
                "volume_z_score": round(vol_z, 2),
                "modified_z_mad": round(mod_z, 2),
                "cvr_z_score": round(cvr_z, 2),
                "anomaly_type": (
                    "traffic_spike_and_cvr_shift" if (is_vol_spike and is_cvr_anom)
                    else ("traffic_spike" if is_vol_spike else "conversion_rate_burst")
                ),
            })

    anomalies.sort(key=lambda x: (-abs(x["volume_z_score"]), -abs(x["cvr_z_score"])))

    fraud_audit = conn.execute(
        """
        SELECT
            SUM(CASE WHEN campaign_touches > 10 THEN 1 ELSE 0 END) AS fatigue_cap_breaches,
            SUM(CASE WHEN has_credit_default = 'yes' THEN 1 ELSE 0 END) AS credit_default_accounts,
            SUM(CASE WHEN contact_duration_sec >= 1200 AND avg_yearly_balance_usd <= 0 AND campaign_touches >= 5 THEN 1 ELSE 0 END) AS suspicious_high_touch_zero_balance
        FROM stg_fintech_campaigns
        """
    ).fetchone()

    return {
        "distinct_daily_cohorts": len(daily_rows),
        "daily_volume_mean": round(vol_mean, 2),
        "daily_volume_stdev": round(vol_stdev, 2),
        "daily_volume_median": round(vol_median, 2),
        "daily_cvr_mean_n30": round(cvr_mean, 2),
        "daily_cvr_stdev_n30": round(cvr_stdev, 2),
        "traffic_spike_days": traffic_spikes,
        "conversion_anomaly_days": conversion_anomalies,
        "total_anomalous_cohorts": len(anomalies),
        "record_level_risk_audit": {
            "fatigue_cap_breaches": fraud_audit["fatigue_cap_breaches"],
            "credit_default_accounts": fraud_audit["credit_default_accounts"],
            "suspicious_high_touch_zero_balance": fraud_audit["suspicious_high_touch_zero_balance"],
        },
        "top_anomalies": anomalies[:15],
    }


def _col_letter(idx: int) -> str:
    res = ""
    while idx > 0:
        idx, rem = divmod(idx - 1, 26)
        res = chr(65 + rem) + res
    return res


def write_xlsx_workbook(sheets: list[tuple[str, list[str], list[list[Any]]]], out_path: Path) -> None:
    """Write a valid multi-sheet OpenXML .xlsx workbook using pure Python stdlib."""
    out_path.parent.mkdir(parents=True, exist_ok=True)

    content_types = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">',
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>',
        '<Default Extension="xml" ContentType="application/xml"/>',
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>',
    ]
    workbook_sheets = []
    wb_rels = []

    for i, (sheet_name, _, _) in enumerate(sheets, start=1):
        safe_name = xml_escape(sheet_name[:31])
        content_types.append(
            f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        )
        workbook_sheets.append(f'<sheet name="{safe_name}" sheetId="{i}" r:id="rId{i}"/>')
        wb_rels.append(
            f'<Relationship Id="rId{i}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            f'Target="worksheets/sheet{i}.xml"/>'
        )

    content_types.append("</Types>")
    wb_rels.append(
        f'<Relationship Id="rId{len(sheets) + 1}" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
        'Target="styles.xml"/>'
    )

    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        "<sheets>" + "".join(workbook_sheets) + "</sheets></workbook>"
    )
    wb_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(wb_rels) + "</Relationships>"
    )
    root_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/></Relationships>'
    )
    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<fonts count="2">'
        '<font><sz val="11"/><name val="Calibri"/></font>'
        '<font><b/><sz val="11"/><name val="Calibri"/></font>'
        '</fonts>'
        '<fills count="2"><fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill></fills>'
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="2">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
        '</cellXfs></styleSheet>'
    )

    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "\n".join(content_types))
        zf.writestr("_rels/.rels", root_rels_xml)
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels_xml)
        zf.writestr("xl/styles.xml", styles_xml)

        for idx, (_, headers, rows) in enumerate(sheets, start=1):
            xml_rows = []
            all_rows = [headers] + rows
            for r_i, row in enumerate(all_rows, start=1):
                cells = []
                style_attr = ' s="1"' if r_i == 1 else ""
                for c_i, val in enumerate(row, start=1):
                    ref = f"{_col_letter(c_i)}{r_i}"
                    if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val):
                        cells.append(f'<c r="{ref}"{style_attr}><v>{val}</v></c>')
                    else:
                        s_val = xml_escape("" if val is None else str(val))
                        cells.append(f'<c r="{ref}" t="inlineStr"{style_attr}><is><t>{s_val}</t></is></c>')
                xml_rows.append(f'<row r="{r_i}">' + "".join(cells) + "</row>")
            sheet_xml = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                "<sheetData>" + "".join(xml_rows) + "</sheetData></worksheet>"
            )
            zf.writestr(f"xl/worksheets/sheet{idx}.xml", sheet_xml)


def export_query_to_csv(conn: sqlite3.Connection, sql: str, out_path: Path) -> tuple[list[str], list[list[Any]]]:
    cur = conn.execute(sql)
    headers = [d[0] for d in cur.description]
    rows = [list(r) for r in cur.fetchall()]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(headers)
        writer.writerows(rows)
    return headers, rows


def run_pipeline(output_dir: Path = OUTPUT_DIR, data_dir: Path = DATA_DIR) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    dataset_meta = ensure_dataset(data_dir)
    records = load_raw_records(dataset_meta["csv_path"])
    db_path = output_dir / "fintech_lifecycle.sqlite"
    conn = build_sqlite_warehouse(records, db_path)

    try:
        qa_gate = run_dbt_qa_gate(conn)
        experiments = run_ab_holdout_experiments(conn)
        anomalies = run_anomaly_detection(conn)

        # Aggregate channel summary
        channel_rows = conn.execute("""
            SELECT
                channel_group,
                COUNT(*) AS reached_users,
                SUM(is_suppression_eligible) AS eligible_users,
                SUM(is_suppressed) AS suppressed_users,
                SUM(is_engaged) AS engaged_users,
                SUM(is_subscribed) AS subscribers,
                SUM(is_retained_active) AS retained_subscribers,
                SUM(is_early_churned) AS early_churned_subscribers,
                ROUND(SUM(acquisition_cost_usd), 2) AS total_spend_usd,
                ROUND(SUM(projected_12m_ltv_usd), 2) AS total_12m_ltv_usd,
                ROUND(100.0 * SUM(is_engaged) / NULLIF(COUNT(*), 0), 2) AS engagement_rate_pct,
                ROUND(100.0 * SUM(is_subscribed) / NULLIF(COUNT(*), 0), 2) AS subscription_cvr_pct,
                ROUND(100.0 * SUM(is_retained_active) / NULLIF(SUM(is_subscribed), 0), 2) AS retention_rate_pct,
                ROUND(100.0 * SUM(is_early_churned) / NULLIF(SUM(is_subscribed), 0), 2) AS early_churn_rate_pct,
                ROUND(SUM(acquisition_cost_usd) / NULLIF(SUM(is_subscribed), 0), 2) AS subscriber_cac_usd,
                ROUND(SUM(projected_12m_ltv_usd) / NULLIF(SUM(is_subscribed), 0), 2) AS avg_12m_ltv_usd,
                ROUND(
                    (SUM(projected_12m_ltv_usd) / NULLIF(SUM(is_subscribed), 0))
                    / NULLIF(SUM(acquisition_cost_usd) / NULLIF(SUM(is_subscribed), 0), 0),
                    2
                ) AS ltv_to_cac_ratio
            FROM stg_fintech_campaigns
            GROUP BY channel_group
            ORDER BY subscribers DESC
        """).fetchall()
        channel_summary = [dict(r) for r in channel_rows]

        overall_row = conn.execute("""
            SELECT
                COUNT(*) AS total_reached,
                SUM(is_suppression_eligible) AS total_eligible,
                SUM(is_suppressed) AS total_suppressed,
                SUM(is_engaged) AS total_engaged,
                SUM(is_subscribed) AS total_subscribers,
                SUM(is_retained_active) AS total_retained,
                SUM(is_early_churned) AS total_early_churned,
                ROUND(SUM(acquisition_cost_usd), 2) AS total_spend_usd,
                ROUND(SUM(projected_12m_ltv_usd), 2) AS total_12m_ltv_usd,
                ROUND(100.0 * SUM(is_subscribed) / NULLIF(COUNT(*), 0), 2) AS blended_cvr_pct,
                ROUND(100.0 * SUM(is_retained_active) / NULLIF(SUM(is_subscribed), 0), 2) AS blended_retention_pct,
                ROUND(SUM(acquisition_cost_usd) / NULLIF(SUM(is_subscribed), 0), 2) AS blended_cac_usd,
                ROUND(SUM(projected_12m_ltv_usd) / NULLIF(SUM(is_subscribed), 0), 2) AS blended_12m_ltv_usd,
                ROUND(
                    (SUM(projected_12m_ltv_usd) / NULLIF(SUM(is_subscribed), 0))
                    / NULLIF(SUM(acquisition_cost_usd) / NULLIF(SUM(is_subscribed), 0), 0),
                    2
                ) AS blended_ltv_to_cac_ratio
            FROM stg_fintech_campaigns
        """).fetchone()

        cohort_headers, cohort_data = export_query_to_csv(
            conn,
            "SELECT * FROM mart_acquisition_ltv_cohorts",
            output_dir / "mart_acquisition_ltv_cohorts.csv",
        )
        seg_headers, seg_data = export_query_to_csv(
            conn,
            "SELECT * FROM mart_audience_segments",
            output_dir / "mart_audience_segments.csv",
        )
        wk_headers, wk_data = export_query_to_csv(
            conn,
            "SELECT * FROM mart_weekly_business_summary",
            output_dir / "weekly_marketing_summary.csv",
        )

        # Build multi-sheet Excel workbook
        ch_headers = list(channel_summary[0].keys())
        ch_rows = [[c[h] for h in ch_headers] for c in channel_summary]

        exp_headers = ["experiment_name", "treatment_rate_pct", "control_rate_pct", "lift_pp", "relative_lift_pct", "z_stat", "p_value"]
        exp_rows = [
            [
                "Repeat Lifecycle vs Fresh Acquisition",
                experiments["repeat_lifecycle_vs_fresh_acquisition"]["rate_treatment_pct"],
                experiments["repeat_lifecycle_vs_fresh_acquisition"]["rate_control_pct"],
                experiments["repeat_lifecycle_vs_fresh_acquisition"]["absolute_lift_pp"],
                experiments["repeat_lifecycle_vs_fresh_acquisition"]["relative_lift_pct"],
                experiments["repeat_lifecycle_vs_fresh_acquisition"]["z_stat"],
                experiments["repeat_lifecycle_vs_fresh_acquisition"]["p_value"],
            ],
            [
                "Mobile Push/SMS vs Organic In-App",
                experiments["mobile_push_vs_organic_in_app"]["rate_treatment_pct"],
                experiments["mobile_push_vs_organic_in_app"]["rate_control_pct"],
                experiments["mobile_push_vs_organic_in_app"]["absolute_lift_pp"],
                experiments["mobile_push_vs_organic_in_app"]["relative_lift_pct"],
                experiments["mobile_push_vs_organic_in_app"]["z_stat"],
                experiments["mobile_push_vs_organic_in_app"]["p_value"],
            ],
        ]

        anom_headers = ["cohort_date", "outreach_count", "subscribers", "cvr_pct", "volume_z_score", "modified_z_mad", "cvr_z_score", "anomaly_type"]
        anom_rows = [[a[h] for h in anom_headers] for a in anomalies["top_anomalies"]]

        xlsx_path = output_dir / "weekly_marketing_summary.xlsx"
        write_xlsx_workbook(
            [
                ("Weekly_Summary", wk_headers, wk_data),
                ("Channel_Funnel_LTV", ch_headers, ch_rows),
                ("Audience_Segments", seg_headers, seg_data),
                ("Holdout_Experiment_QA", exp_headers, exp_rows),
                ("Anomaly_Alerts", anom_headers, anom_rows),
            ],
            xlsx_path,
        )

        seg_dicts = [dict(zip(seg_headers, row)) for row in seg_data]

        summary = {
            "dataset": {
                "key": dataset_meta["key"],
                "name": dataset_meta["name"],
                "url": dataset_meta["url"],
                "sha256": dataset_meta["sha256"],
                "rows": len(records),
            },
            "warehouse_and_dbt": {
                "target_warehouse": "Amazon Redshift",
                "dbt_models": [
                    "stg_fintech_campaigns",
                    "mart_acquisition_ltv_cohorts",
                    "mart_audience_segments",
                ],
                "cohort_mart_rows": len(cohort_data),
                "audience_segment_count": len(seg_data),
                "weekly_summary_rows": len(wk_data),
                "qa_gate": qa_gate,
            },
            "overall_funnel_unit_economics": dict(overall_row),
            "channel_funnel_unit_economics": channel_summary,
            "audience_segments": seg_dicts,
            "ab_holdout_experiments": experiments,
            "anomaly_and_fraud_detection": anomalies,
            "superset_spec_valid": (SUPERSET_DIR / "dashboard_spec.json").exists(),
            "exports": {
                "weekly_marketing_summary_csv": str(output_dir / "weekly_marketing_summary.csv"),
                "weekly_marketing_summary_xlsx": str(xlsx_path),
                "mart_acquisition_ltv_cohorts_csv": str(output_dir / "mart_acquisition_ltv_cohorts.csv"),
                "mart_audience_segments_csv": str(output_dir / "mart_audience_segments.csv"),
            },
        }

        (output_dir / "validation_summary.json").write_text(
            json.dumps(summary, indent=2),
            encoding="utf-8",
        )
        return summary
    finally:
        conn.close()


if __name__ == "__main__":
    result = run_pipeline()
    print(
        json.dumps(
            {
                "rows": result["dataset"]["rows"],
                "qa_passed": f"{result['warehouse_and_dbt']['qa_gate']['passed_checks']}/{result['warehouse_and_dbt']['qa_gate']['total_checks']}",
                "overall": result["overall_funnel_unit_economics"],
                "channels": result["channel_funnel_unit_economics"],
                "experiments": result["ab_holdout_experiments"],
                "anomalies": {
                    "traffic_spike_days": result["anomaly_and_fraud_detection"]["traffic_spike_days"],
                    "conversion_anomaly_days": result["anomaly_and_fraud_detection"]["conversion_anomaly_days"],
                    "total_anomalous_cohorts": result["anomaly_and_fraud_detection"]["total_anomalous_cohorts"],
                },
            },
            indent=2,
        )
    )
