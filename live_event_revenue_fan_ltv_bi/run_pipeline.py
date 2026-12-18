#!/usr/bin/env python3
"""Live-Event Ticketing Revenue, Stadium Attendance Retention, Digital Funnel
Conversion Propensity, and CRM Fan LTV BI Pipeline.

Pure Python standard-library implementation (zero external runtime dependencies).
Ingests five SHA-256 verified public datasets totaling 135,338 records:
  1. Playbill Weekly Live-Event Box Office & Ticketing Grosses (47,524 rows, 1985-2020)
  2. Pro-Football-Reference Weekly Stadium Attendance (10,846 rows, 2000-2019)
  3. Pro-Football-Reference Franchise Season Standings (638 rows, 2000-2019)
  4. UCI Online Shoppers Purchasing Intention GA4-Style Sessions (12,330 rows)
  5. Hillstrom MineThatData CRM & Randomized Email Campaign Experiment (64,000 rows)

Pipeline stages:
  1. SHA-256 dataset acquisition & cryptographic integrity verification.
  2. SQLite semantic warehouse materialization mirroring Snowflake semantic
     views (`sql/snowflake_semantic_views.sql` / `sql/sqlite_semantic_views.sql`)
     with 10 automated reconciliation, domain-contract, and governance checks.
  3. Strictly causal out-of-sample live-event ticket revenue and attendance
     forecasting (ISO-week seasonal log-delta Ridge model tuned on 2014-2016
     validation and evaluated on strict future 2017-2020 holdout vs. Lag-1
     persistence and Trailing 4-Week rolling baselines), plus pro sports
     stadium season renewal/retention analysis.
  4. Predictive buyer/fan cohort segmentation, GA4 session conversion propensity
     (L2 IRLS logistic regression), CRM randomized email attribution ROI, and
     two-part hurdle Fan LTV scoring on held-out test splits.
  5. Compact, reproducible JSON benchmark summary (`outputs/validation_summary.json`).
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import sqlite3
import urllib.request
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
DATA_DIR = HERE / "data"
OUTPUTS_DIR = HERE / "outputs"
SQL_DIR = HERE / "sql"
DAX_DIR = HERE / "dax"

DATASETS: dict[str, dict[str, Any]] = {
    "broadway_grosses": {
        "name": "Playbill Weekly Live-Event Box Office & Ticketing Grosses (1985-2020)",
        "filename": "broadway_grosses.csv",
        "url": (
            "https://raw.githubusercontent.com/rfordatascience/tidytuesday/"
            "d7649cd9dfa98f74490bc547acd31dac69269d86/data/2020/2020-04-28/grosses.csv"
        ),
        "sha256": "1e383807947d11121737abe21c3b134011b878c5bd8a8cc4c6bc4e7cc7b04e4d",
        "expected_rows": 47524,
    },
    "nfl_attendance": {
        "name": "Pro-Football-Reference Weekly Stadium Attendance (2000-2019)",
        "filename": "nfl_attendance.csv",
        "url": (
            "https://raw.githubusercontent.com/rfordatascience/tidytuesday/"
            "408c6efd8a6fa7105c4a6f9be080625ffeeab425/data/2020/2020-02-04/attendance.csv"
        ),
        "sha256": "7577b6ff7a80bd16d6bbac0d4bc9ca87dace64c1a75998206bc9769ec75ba9aa",
        "expected_rows": 10846,
    },
    "nfl_standings": {
        "name": "Pro-Football-Reference Franchise Season Standings (2000-2019)",
        "filename": "nfl_standings.csv",
        "url": (
            "https://raw.githubusercontent.com/rfordatascience/tidytuesday/"
            "408c6efd8a6fa7105c4a6f9be080625ffeeab425/data/2020/2020-02-04/standings.csv"
        ),
        "sha256": "b4aefa9b334cf32239044f0d3372f188c535856f9b4a595b9bb793808e6edf14",
        "expected_rows": 638,
    },
    "uci_online_shoppers": {
        "name": "UCI Online Shoppers Purchasing Intention (GA4-Style Web Sessions)",
        "filename": "uci_online_shoppers.csv",
        "url": (
            "https://archive.ics.uci.edu/ml/machine-learning-databases/"
            "00468/online_shoppers_intention.csv"
        ),
        "sha256": "b3055ee355f59134d851d32641183cb4a8b45def7124d2f50442a042f358e0d9",
        "expected_rows": 12330,
    },
    "hillstrom": {
        "name": "Hillstrom MineThatData CRM & Randomized Email Campaign Experiment",
        "filename": "hillstrom.csv",
        "url": (
            "http://www.minethatdata.com/"
            "Kevin_Hillstrom_MineThatData_E-MailAnalytics_DataMiningChallenge_2008.03.20.csv"
        ),
        "sha256": "0e5893329d8b93cefecc571777672028290ab69865718020c78c7284f291aece",
        "expected_rows": 64000,
    },
}

EMAIL_CPM_USD = 3.50  # Enterprise ESP / Braze delivery benchmark ($3.50 per 1,000 sends)


# =============================================================================
# Core Pure-Stdlib Math, Statistics & ML Primitives
# =============================================================================


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_token(raw_value: str) -> str:
    return hashlib.sha256(raw_value.encode("utf-8")).hexdigest()


def parse_opt_float(val: str | None) -> float | None:
    if val is None:
        return None
    s = val.strip()
    if s == "" or s.upper() == "NA":
        return None
    return float(s)


def parse_opt_int(val: str | None) -> int | None:
    f = parse_opt_float(val)
    return int(round(f)) if f is not None else None


def median(values: list[float]) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    n = len(s)
    mid = n // 2
    return s[mid] if n % 2 == 1 else 0.5 * (s[mid - 1] + s[mid])


def solve_linear_system(A: list[list[float]], b: list[float]) -> list[float]:
    """Gaussian elimination with partial pivoting for dense square systems."""
    n = len(b)
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(M[r][col]))
        M[col], M[piv] = M[piv], M[col]
        diag = M[col][col]
        if abs(diag) < 1e-12:
            diag = 1e-12
        inv_diag = 1.0 / diag
        for j in range(col, n + 1):
            M[col][j] *= inv_diag
        for r in range(n):
            if r != col:
                factor = M[r][col]
                if factor != 0.0:
                    row_r = M[r]
                    row_c = M[col]
                    for j in range(col, n + 1):
                        row_r[j] -= factor * row_c[j]
    return [M[i][n] for i in range(n)]


def standardize_fit(X: list[list[float]]) -> tuple[list[float], list[float]]:
    n = len(X)
    p = len(X[0])
    means = [sum(row[j] for row in X) / n for j in range(p)]
    stds = []
    for j in range(p):
        m = means[j]
        var = sum((row[j] - m) ** 2 for row in X) / n
        sd = math.sqrt(var)
        stds.append(sd if sd > 1e-12 else 1.0)
    return means, stds


def standardize_apply(
    X: list[list[float]], means: list[float], stds: list[float]
) -> list[list[float]]:
    p = len(means)
    return [[1.0] + [(row[j] - means[j]) / stds[j] for j in range(p)] for row in X]


def fit_ridge_standardized(
    X_raw: list[list[float]], y: list[float], lam: float = 10.0
) -> dict[str, Any]:
    means, stds = standardize_fit(X_raw)
    X = standardize_apply(X_raw, means, stds)
    p = len(X[0])
    XtX = [[0.0] * p for _ in range(p)]
    Xty = [0.0] * p
    for row, yi in zip(X, y):
        for j in range(p):
            rj = row[j]
            Xty[j] += rj * yi
            for k in range(j, p):
                XtX[j][k] += rj * row[k]
    for j in range(p):
        for k in range(j):
            XtX[j][k] = XtX[k][j]
        if j > 0:
            XtX[j][j] += lam
    weights = solve_linear_system(XtX, Xty)
    return {"weights": weights, "means": means, "stds": stds, "lam": lam}


def predict_ridge_standardized(
    X_raw: list[list[float]], model: dict[str, Any]
) -> list[float]:
    X = standardize_apply(X_raw, model["means"], model["stds"])
    w = model["weights"]
    return [sum(a * b for a, b in zip(w, row)) for row in X]


def fit_logistic_irls(
    X_raw: list[list[float]],
    y: list[int],
    lam: float = 5.0,
    max_iter: int = 18,
    tol: float = 1e-5,
) -> dict[str, Any]:
    """L2-regularized Logistic Regression via Newton-Raphson / IRLS."""
    means, stds = standardize_fit(X_raw)
    X = standardize_apply(X_raw, means, stds)
    n = len(X)
    p = len(X[0])
    w = [0.0] * p
    base_p = min(max(sum(y) / n, 1e-6), 1.0 - 1e-6)
    w[0] = math.log(base_p / (1.0 - base_p))

    for _ in range(max_iter):
        H = [[0.0] * p for _ in range(p)]
        g = [0.0] * p
        for row, yi in zip(X, y):
            z = sum(a * b for a, b in zip(w, row))
            z = max(-30.0, min(30.0, z))
            pr = 1.0 / (1.0 + math.exp(-z))
            wt = max(pr * (1.0 - pr), 1e-6)
            diff = yi - pr
            for j in range(p):
                rj = row[j]
                g[j] += rj * diff
                w_rj = wt * rj
                for k in range(j, p):
                    H[j][k] += w_rj * row[k]
        for j in range(p):
            for k in range(j):
                H[j][k] = H[k][j]
            if j > 0:
                H[j][j] += lam
                g[j] -= lam * w[j]
        step = solve_linear_system(H, g)
        w = [wi + si for wi, si in zip(w, step)]
        if max(abs(s) for s in step) < tol:
            break

    return {"weights": w, "means": means, "stds": stds, "lam": lam}


def predict_proba_logistic(
    X_raw: list[list[float]], model: dict[str, Any]
) -> list[float]:
    X = standardize_apply(X_raw, model["means"], model["stds"])
    w = model["weights"]
    probs: list[float] = []
    for row in X:
        z = sum(a * b for a, b in zip(w, row))
        z = max(-30.0, min(30.0, z))
        probs.append(1.0 / (1.0 + math.exp(-z)))
    return probs


def compute_mape(y_true: list[float], y_pred: list[float]) -> float:
    pairs = [(a, b) for a, b in zip(y_true, y_pred) if a > 0.0]
    return 100.0 * sum(abs(a - b) / a for a, b in pairs) / len(pairs)


def compute_mae(y_true: list[float], y_pred: list[float]) -> float:
    return sum(abs(a - b) for a, b in zip(y_true, y_pred)) / len(y_true)


def compute_rmse(y_true: list[float], y_pred: list[float]) -> float:
    return math.sqrt(sum((a - b) ** 2 for a, b in zip(y_true, y_pred)) / len(y_true))


def compute_r2(y_true: list[float], y_pred: list[float]) -> float:
    mean_y = sum(y_true) / len(y_true)
    ss_res = sum((a - b) ** 2 for a, b in zip(y_true, y_pred))
    ss_tot = sum((a - mean_y) ** 2 for a in y_true)
    return 1.0 - (ss_res / ss_tot) if ss_tot > 0 else 0.0


def compute_roc_auc(y_true: list[int], scores: list[float]) -> float:
    """Exact tie-aware Mann-Whitney U / ROC-AUC."""
    pairs = sorted(zip(scores, y_true), key=lambda t: t[0])
    n_pos = sum(y_true)
    n_neg = len(y_true) - n_pos
    if n_pos == 0 or n_neg == 0:
        return 0.5
    rank_sum = 0.0
    i = 0
    n = len(pairs)
    while i < n:
        j = i
        while j < n and pairs[j][0] == pairs[i][0]:
            j += 1
        avg_rank = 0.5 * (i + 1 + j)
        pos_in_tie = sum(pairs[k][1] for k in range(i, j))
        rank_sum += pos_in_tie * avg_rank
        i = j
    return (rank_sum - n_pos * (n_pos + 1) / 2.0) / (n_pos * n_neg)


def compute_brier(y_true: list[int], probs: list[float]) -> float:
    return sum((yi - pi) ** 2 for yi, pi in zip(y_true, probs)) / len(y_true)


def compute_log_loss(y_true: list[int], probs: list[float]) -> float:
    eps = 1e-12
    total = 0.0
    for yi, pi in zip(y_true, probs):
        p = min(max(pi, eps), 1.0 - eps)
        total += -(yi * math.log(p) + (1 - yi) * math.log(1.0 - p))
    return total / len(y_true)


def compute_top_decile_lift(
    y_true: list[float] | list[int], scores: list[float]
) -> dict[str, float]:
    n = len(y_true)
    k = max(1, n // 10)
    ranked = sorted(range(n), key=lambda i: scores[i], reverse=True)
    overall = sum(y_true) / n
    top_mean = sum(y_true[i] for i in ranked[:k]) / k
    capture_share = (
        sum(y_true[i] for i in ranked[:k]) / sum(y_true) if sum(y_true) > 0 else 0.0
    )
    return {
        "top_decile_n": k,
        "overall_mean": overall,
        "top_decile_mean": top_mean,
        "lift_multiplier": (top_mean / overall) if overall > 0 else 0.0,
        "top_decile_capture_share": capture_share,
    }


def normal_two_sided_p(z: float) -> float:
    return math.erfc(abs(z) / math.sqrt(2.0))


def two_sample_mean_test(a: list[float], b: list[float]) -> dict[str, float]:
    """Welch difference-of-means test (treatment a minus control b)."""
    na, nb = len(a), len(b)
    ma = sum(a) / na
    mb = sum(b) / nb
    va = sum((x - ma) ** 2 for x in a) / max(na - 1, 1)
    vb = sum((x - mb) ** 2 for x in b) / max(nb - 1, 1)
    se = math.sqrt(va / na + vb / nb)
    diff = ma - mb
    z = diff / se if se > 0 else 0.0
    return {
        "treatment_mean": ma,
        "control_mean": mb,
        "abs_lift": diff,
        "rel_lift_pct": (diff / mb * 100.0) if mb > 0 else 0.0,
        "z_stat": z,
        "p_value": normal_two_sided_p(z),
    }


# =============================================================================
# Stage 1: SHA-256 Verified Dataset Ingestion
# =============================================================================


def ensure_datasets(data_dir: Path = DATA_DIR) -> list[dict[str, Any]]:
    data_dir.mkdir(parents=True, exist_ok=True)
    provenance: list[dict[str, Any]] = []
    for key, spec in DATASETS.items():
        path = data_dir / spec["filename"]
        if not path.exists():
            req = urllib.request.Request(
                spec["url"], headers={"User-Agent": "Mozilla/5.0"}
            )
            with urllib.request.urlopen(req, timeout=45) as resp:
                path.write_bytes(resp.read())
        digest = sha256_file(path)
        if digest != spec["sha256"]:
            raise ValueError(
                f"SHA-256 mismatch for {key}: expected {spec['sha256']}, got {digest}"
            )
        with path.open("r", encoding="utf-8", errors="replace", newline="") as f:
            row_count = sum(1 for _ in csv.DictReader(f))
        if row_count != spec["expected_rows"]:
            raise ValueError(
                f"Row count mismatch for {key}: expected {spec['expected_rows']}, got {row_count}"
            )
        provenance.append(
            {
                "key": key,
                "name": spec["name"],
                "url": spec["url"],
                "sha256": digest,
                "rows": row_count,
            }
        )
    return provenance


def load_csv_rows(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", errors="replace", newline="") as f:
        return list(csv.DictReader(f))


# =============================================================================
# Stage 2: SQLite Semantic Warehouse Materialization & Governance Audit
# =============================================================================


def run_sqlite_semantic_warehouse(
    broadway_rows: list[dict[str, str]],
    nfl_att_rows: list[dict[str, str]],
    nfl_stand_rows: list[dict[str, str]],
    uci_rows: list[dict[str, str]],
    hillstrom_rows: list[dict[str, str]],
    db_path: Path,
) -> dict[str, Any]:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()

    conn = sqlite3.connect(str(db_path))
    cur = conn.cursor()

    # Create raw tables using SHA-256 pseudonymized surrogate keys
    cur.executescript(
        """
        CREATE TABLE raw_live_event_box_office (
            row_id INTEGER PRIMARY KEY,
            week_ending TEXT NOT NULL,
            season_week_number INTEGER,
            production_venue_sk TEXT NOT NULL,
            weekly_gross_usd REAL,
            potential_gross_usd REAL,
            reported_avg_ticket_price_usd REAL,
            seats_sold INTEGER,
            seats_in_venue INTEGER,
            reported_capacity_pct REAL,
            performances INTEGER,
            previews INTEGER
        );

        CREATE TABLE raw_stadium_attendance (
            row_id INTEGER PRIMARY KEY,
            franchise_sk TEXT NOT NULL,
            season_year INTEGER NOT NULL,
            week_number INTEGER NOT NULL,
            total_attendance INTEGER,
            home_attendance INTEGER,
            away_attendance INTEGER,
            weekly_attendance INTEGER
        );

        CREATE TABLE raw_team_season_standings (
            franchise_sk TEXT NOT NULL,
            season_year INTEGER NOT NULL,
            wins INTEGER NOT NULL,
            losses INTEGER NOT NULL,
            points_differential REAL,
            made_playoffs_flag INTEGER NOT NULL,
            won_championship_flag INTEGER NOT NULL,
            PRIMARY KEY (franchise_sk, season_year)
        );

        CREATE TABLE raw_ga4_web_sessions (
            session_id INTEGER PRIMARY KEY,
            session_month TEXT NOT NULL,
            visitor_type TEXT NOT NULL,
            is_weekend INTEGER NOT NULL,
            admin_pages INTEGER NOT NULL,
            info_pages INTEGER NOT NULL,
            product_pages INTEGER NOT NULL,
            product_duration_sec REAL NOT NULL,
            bounce_rate REAL NOT NULL,
            exit_rate REAL NOT NULL,
            page_value REAL NOT NULL,
            special_day_proximity REAL NOT NULL,
            revenue_converted INTEGER NOT NULL
        );

        CREATE TABLE raw_crm_campaign_profiles (
            member_id INTEGER PRIMARY KEY,
            recency_months INTEGER NOT NULL,
            historical_spend_usd REAL NOT NULL,
            mens_affinity INTEGER NOT NULL,
            womens_affinity INTEGER NOT NULL,
            geo_tier TEXT NOT NULL,
            is_new_member INTEGER NOT NULL,
            acquisition_channel TEXT NOT NULL,
            campaign_segment TEXT NOT NULL,
            site_visit_flag INTEGER NOT NULL,
            conversion_flag INTEGER NOT NULL,
            campaign_spend_usd REAL NOT NULL
        );
        """
    )

    cur.executemany(
        "INSERT INTO raw_live_event_box_office VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            (
                idx + 1,
                r["week_ending"].strip(),
                parse_opt_int(r["week_number"]),
                sha256_token(f"{r['show'].strip()}|{r['theatre'].strip()}"),
                parse_opt_float(r["weekly_gross"]) or 0.0,
                parse_opt_float(r["potential_gross"]),
                parse_opt_float(r["avg_ticket_price"]),
                parse_opt_int(r["seats_sold"]) or 0,
                parse_opt_int(r["seats_in_theatre"]) or 0,
                parse_opt_float(r["pct_capacity"]),
                parse_opt_int(r["performances"]) or 0,
                parse_opt_int(r["previews"]) or 0,
            )
            for idx, r in enumerate(broadway_rows)
        ],
    )

    cur.executemany(
        "INSERT INTO raw_stadium_attendance VALUES (?,?,?,?,?,?,?,?)",
        [
            (
                idx + 1,
                sha256_token(f"{r['team'].strip()}|{r['team_name'].strip()}"),
                int(r["year"]),
                int(r["week"]),
                parse_opt_int(r["total"]),
                parse_opt_int(r["home"]),
                parse_opt_int(r["away"]),
                parse_opt_int(r["weekly_attendance"]),
            )
            for idx, r in enumerate(nfl_att_rows)
        ],
    )

    cur.executemany(
        "INSERT INTO raw_team_season_standings VALUES (?,?,?,?,?,?,?)",
        [
            (
                sha256_token(f"{r['team'].strip()}|{r['team_name'].strip()}"),
                int(r["year"]),
                int(r["wins"]),
                int(r["loss"]),
                float(r["points_differential"]),
                1 if r["playoffs"].strip() == "Playoffs" else 0,
                1 if r["sb_winner"].strip() == "Won Superbowl" else 0,
            )
            for r in nfl_stand_rows
        ],
    )

    cur.executemany(
        "INSERT INTO raw_ga4_web_sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            (
                idx + 1,
                r["Month"].strip(),
                r["VisitorType"].strip(),
                1 if r["Weekend"].strip().upper() == "TRUE" else 0,
                int(float(r["Administrative"])),
                int(float(r["Informational"])),
                int(float(r["ProductRelated"])),
                float(r["ProductRelated_Duration"]),
                float(r["BounceRates"]),
                float(r["ExitRates"]),
                float(r["PageValues"]),
                float(r["SpecialDay"]),
                1 if r["Revenue"].strip().upper() == "TRUE" else 0,
            )
            for idx, r in enumerate(uci_rows)
        ],
    )

    cur.executemany(
        "INSERT INTO raw_crm_campaign_profiles VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            (
                idx + 1,
                int(r["recency"]),
                float(r["history"]),
                int(r["mens"]),
                int(r["womens"]),
                r["zip_code"].strip(),
                int(r["newbie"]),
                r["channel"].strip(),
                r["segment"].strip(),
                int(r["visit"]),
                int(r["conversion"]),
                float(r["spend"]),
            )
            for idx, r in enumerate(hillstrom_rows)
        ],
    )

    # Execute semantic views SQL
    views_sql = (SQL_DIR / "sqlite_semantic_views.sql").read_text(encoding="utf-8")
    cur.executescript(views_sql)
    conn.commit()

    # Run deterministic reconciliation & governance checks
    checks: list[dict[str, Any]] = []

    raw_bw_gross, raw_bw_seats = cur.execute(
        "SELECT ROUND(SUM(weekly_gross_usd), 2), SUM(seats_sold) FROM raw_live_event_box_office"
    ).fetchone()
    sem_bw_gross, sem_bw_seats = cur.execute(
        "SELECT ROUND(SUM(weekly_gross_usd), 2), SUM(seats_sold) FROM sem_ticketing_attendance_pace"
    ).fetchone()
    bw_gross_var = round(abs(raw_bw_gross - sem_bw_gross), 2)
    bw_seats_var = abs(raw_bw_seats - sem_bw_seats)
    checks.append(
        {
            "check_name": "ticketing_gross_revenue_parity",
            "status": "PASS" if bw_gross_var == 0.0 else "FAIL",
            "variance_usd": bw_gross_var,
            "raw_total_usd": raw_bw_gross,
            "semantic_total_usd": sem_bw_gross,
        }
    )
    checks.append(
        {
            "check_name": "ticketing_seats_sold_parity",
            "status": "PASS" if bw_seats_var == 0 else "FAIL",
            "variance_units": bw_seats_var,
            "raw_seats": raw_bw_seats,
            "semantic_seats": sem_bw_seats,
        }
    )

    sem_nfl_rows, sem_nfl_home = cur.execute(
        "SELECT COUNT(*), SUM(season_home_attendance) FROM sem_stadium_season_renewal"
    ).fetchone()
    raw_nfl_home = cur.execute(
        "SELECT SUM(mx) FROM (SELECT franchise_sk, season_year, MAX(home_attendance) AS mx "
        "FROM raw_stadium_attendance GROUP BY franchise_sk, season_year)"
    ).fetchone()[0]
    checks.append(
        {
            "check_name": "stadium_standings_join_completeness",
            "status": "PASS" if sem_nfl_rows == len(nfl_stand_rows) else "FAIL",
            "expected_seasons": len(nfl_stand_rows),
            "joined_seasons": sem_nfl_rows,
        }
    )
    checks.append(
        {
            "check_name": "stadium_home_attendance_parity",
            "status": "PASS" if abs(raw_nfl_home - sem_nfl_home) == 0 else "FAIL",
            "variance_units": abs(raw_nfl_home - sem_nfl_home),
            "raw_home_attendance": raw_nfl_home,
            "semantic_home_attendance": sem_nfl_home,
        }
    )

    raw_ga4_n, raw_ga4_conv = cur.execute(
        "SELECT COUNT(*), SUM(revenue_converted) FROM raw_ga4_web_sessions"
    ).fetchone()
    sem_ga4_n, sem_ga4_conv = cur.execute(
        "SELECT SUM(session_count), SUM(converting_sessions) FROM sem_ga4_web_conversion_funnel"
    ).fetchone()
    checks.append(
        {
            "check_name": "ga4_session_and_conversion_parity",
            "status": (
                "PASS"
                if (raw_ga4_n == sem_ga4_n and raw_ga4_conv == sem_ga4_conv)
                else "FAIL"
            ),
            "session_variance": abs(raw_ga4_n - sem_ga4_n),
            "conversion_variance": abs(raw_ga4_conv - sem_ga4_conv),
        }
    )

    ga4_violations = cur.execute(
        "SELECT COUNT(*) FROM raw_ga4_web_sessions "
        "WHERE session_id IS NULL OR bounce_rate < 0 OR bounce_rate > 1 "
        "OR exit_rate < 0 OR exit_rate > 1 OR page_value < 0"
    ).fetchone()[0]
    checks.append(
        {
            "check_name": "ga4_rate_domain_contract",
            "status": "PASS" if ga4_violations == 0 else "FAIL",
            "violations": ga4_violations,
        }
    )

    raw_crm_spend, raw_crm_conv = cur.execute(
        "SELECT ROUND(SUM(campaign_spend_usd), 2), SUM(conversion_flag) FROM raw_crm_campaign_profiles"
    ).fetchone()
    sem_crm_spend, sem_crm_conv = cur.execute(
        "SELECT ROUND(SUM(total_campaign_spend_usd), 2), SUM(total_conversions) FROM sem_crm_campaign_attribution_ltv"
    ).fetchone()
    crm_spend_var = round(abs(raw_crm_spend - sem_crm_spend), 2)
    crm_conv_var = abs(raw_crm_conv - sem_crm_conv)
    checks.append(
        {
            "check_name": "crm_spend_and_conversion_parity",
            "status": (
                "PASS" if (crm_spend_var == 0.0 and crm_conv_var == 0) else "FAIL"
            ),
            "variance_usd": crm_spend_var,
            "conversion_variance": crm_conv_var,
            "raw_spend_usd": raw_crm_spend,
            "semantic_spend_usd": sem_crm_spend,
        }
    )

    arm_counts = dict(
        cur.execute(
            "SELECT campaign_segment, COUNT(*) FROM raw_crm_campaign_profiles GROUP BY campaign_segment"
        ).fetchall()
    )
    total_crm = sum(arm_counts.values())
    max_arm_dev = max(abs((cnt / total_crm) - (1.0 / 3.0)) for cnt in arm_counts.values())
    checks.append(
        {
            "check_name": "crm_randomization_arm_balance",
            "status": "PASS" if max_arm_dev <= 0.01 else "FAIL",
            "max_share_deviation_from_third": round(max_arm_dev, 6),
        }
    )

    hub_rows = cur.execute(
        "SELECT domain_pillar, record_count, primary_revenue_usd, primary_volume_units, primary_rate_kpi "
        "FROM sem_executive_kpi_reconciliation"
    ).fetchall()
    hub_by_pillar = {
        r[0]: {
            "record_count": r[1],
            "primary_revenue_usd": round(float(r[2]), 2),
            "primary_volume_units": int(r[3]),
            "primary_rate_kpi": round(float(r[4]), 6) if r[4] is not None else None,
        }
        for r in hub_rows
    }
    hub_rev_var = round(
        abs(
            (
                hub_by_pillar["LIVE_EVENT_TICKETING"]["primary_revenue_usd"]
                + hub_by_pillar["CRM_CAMPAIGN_LTV"]["primary_revenue_usd"]
            )
            - (raw_bw_gross + raw_crm_spend)
        ),
        2,
    )
    checks.append(
        {
            "check_name": "executive_hub_cross_domain_parity",
            "status": "PASS" if hub_rev_var == 0.0 else "FAIL",
            "variance_usd": hub_rev_var,
        }
    )

    bad_sk_bw = cur.execute(
        "SELECT COUNT(*) FROM sem_ticketing_attendance_pace WHERE LENGTH(production_venue_sk) != 64"
    ).fetchone()[0]
    bad_sk_nfl = cur.execute(
        "SELECT COUNT(*) FROM sem_stadium_season_renewal WHERE LENGTH(franchise_sk) != 64"
    ).fetchone()[0]
    checks.append(
        {
            "check_name": "surrogate_key_pseudonymization",
            "status": "PASS" if (bad_sk_bw == 0 and bad_sk_nfl == 0) else "FAIL",
            "unhashed_key_count": bad_sk_bw + bad_sk_nfl,
        }
    )

    # Extract semantic KPI snapshots directly from SQL views
    playoff_renewal = cur.execute(
        """
        SELECT
            prior_season_playoffs_flag,
            COUNT(*) AS seasons,
            ROUND(SUM(season_home_attendance) * 1.0 / SUM(prior_season_home_attendance), 6) AS weighted_renewal_rate,
            ROUND(AVG(season_attendance_renewal_ratio), 6) AS mean_renewal_ratio
        FROM sem_stadium_season_renewal
        WHERE season_attendance_renewal_ratio IS NOT NULL
        GROUP BY prior_season_playoffs_flag
        ORDER BY prior_season_playoffs_flag
        """
    ).fetchall()

    ga4_tiers = cur.execute(
        """
        SELECT
            funnel_intent_tier,
            SUM(session_count) AS sessions,
            SUM(converting_sessions) AS conversions,
            ROUND(SUM(converting_sessions) * 1.0 / SUM(session_count), 6) AS conv_rate,
            ROUND(SUM(engaged_sessions) * 1.0 / SUM(session_count), 6) AS engaged_rate
        FROM sem_ga4_web_conversion_funnel
        GROUP BY funnel_intent_tier
        ORDER BY conv_rate DESC
        """
    ).fetchall()

    crm_rfm_tiers = cur.execute(
        """
        SELECT
            rfm_value_tier,
            SUM(member_count) AS members,
            ROUND(SUM(total_historical_spend_usd) / SUM(member_count), 2) AS avg_hist_spend,
            ROUND(SUM(total_campaign_spend_usd) / SUM(member_count), 4) AS avg_campaign_spend,
            ROUND(SUM(avg_est_24m_fan_ltv_usd * member_count) / SUM(member_count), 2) AS avg_est_24m_ltv,
            ROUND(SUM(total_conversions) * 1.0 / SUM(member_count), 6) AS conv_rate
        FROM sem_crm_campaign_attribution_ltv
        GROUP BY rfm_value_tier
        ORDER BY avg_est_24m_ltv DESC
        """
    ).fetchall()

    conn.close()

    passed = sum(1 for c in checks if c["status"] == "PASS")
    return {
        "checks_total": len(checks),
        "checks_passed": passed,
        "pass_rate_pct": round(100.0 * passed / len(checks), 2),
        "dollar_variance_usd": round(bw_gross_var + crm_spend_var + hub_rev_var, 2),
        "unit_variance_total": int(
            bw_seats_var
            + abs(raw_nfl_home - sem_nfl_home)
            + abs(raw_ga4_n - sem_ga4_n)
            + abs(raw_ga4_conv - sem_ga4_conv)
            + crm_conv_var
        ),
        "checks": checks,
        "executive_hub_pillars": hub_by_pillar,
        "stadium_renewal_by_prior_playoffs": [
            {
                "prior_playoffs_flag": int(r[0]),
                "consecutive_seasons": int(r[1]),
                "weighted_renewal_rate": float(r[2]),
                "mean_renewal_ratio": float(r[3]),
            }
            for r in playoff_renewal
        ],
        "ga4_semantic_funnel_tiers": [
            {
                "tier": r[0],
                "sessions": int(r[1]),
                "conversions": int(r[2]),
                "conversion_rate": float(r[3]),
                "engaged_session_rate": float(r[4]),
            }
            for r in ga4_tiers
        ],
        "crm_semantic_rfm_tiers": [
            {
                "tier": r[0],
                "members": int(r[1]),
                "avg_historical_spend_usd": float(r[2]),
                "avg_campaign_spend_usd": float(r[3]),
                "avg_est_24m_ltv_usd": float(r[4]),
                "conversion_rate": float(r[5]),
            }
            for r in crm_rfm_tiers
        ],
    }


# =============================================================================
# Stage 3: Out-of-Sample Live-Event Ticket Revenue & Attendance Forecasting
# =============================================================================


def _build_box_office_panels(
    broadway_rows: list[dict[str, str]],
) -> dict[str, list[dict[str, Any]]]:
    by_show: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in broadway_rows:
        gross = parse_opt_float(r["weekly_gross"])
        seats = parse_opt_float(r["seats_sold"])
        cap = parse_opt_float(r["seats_in_theatre"])
        perf = parse_opt_float(r["performances"]) or 0.0
        prev = parse_opt_float(r["previews"]) or 0.0
        tot_shows = perf + prev
        if (
            gross is None
            or seats is None
            or cap is None
            or gross <= 0
            or seats <= 0
            or cap <= 0
            or tot_shows <= 0
        ):
            continue
        dt = date.fromisoformat(r["week_ending"].strip())
        iso_wk = min(52, dt.isocalendar()[1])
        pct_cap = parse_opt_float(r["pct_capacity"])
        if pct_cap is None:
            pct_cap = seats / (cap * tot_shows)
        atp = parse_opt_float(r["avg_ticket_price"])
        if atp is None or atp <= 0:
            atp = gross / seats
        sk = sha256_token(f"{r['show'].strip()}|{r['theatre'].strip()}")
        by_show[sk].append(
            {
                "date": r["week_ending"].strip(),
                "year": dt.year,
                "iso_wk": iso_wk,
                "gross": gross,
                "seats": seats,
                "cap": cap,
                "pct_cap": pct_cap,
                "atp": atp,
                "perf": perf,
                "prev": prev,
                "tot_shows": tot_shows,
            }
        )
    for sk in by_show:
        by_show[sk].sort(key=lambda x: x["date"])
    return by_show


def _compute_iso_week_seasonal_medians(
    by_show: dict[str, list[dict[str, Any]]], max_train_year: int
) -> tuple[dict[int, float], dict[int, float]]:
    wk_dg: dict[int, list[float]] = defaultdict(list)
    wk_ds: dict[int, list[float]] = defaultdict(list)
    for rows in by_show.values():
        for i in range(1, len(rows)):
            cur, l1 = rows[i], rows[i - 1]
            if cur["year"] <= max_train_year:
                wk_dg[cur["iso_wk"]].append(
                    math.log((cur["gross"] / cur["tot_shows"]) / (l1["gross"] / l1["tot_shows"]))
                )
                wk_ds[cur["iso_wk"]].append(
                    math.log((cur["seats"] / cur["tot_shows"]) / (l1["seats"] / l1["tot_shows"]))
                )
    return (
        {w: median(v) for w, v in wk_dg.items()},
        {w: median(v) for w, v in wk_ds.items()},
    )


def _extract_forecast_dataset(
    by_show: dict[str, list[dict[str, Any]]],
    med_dg: dict[int, float],
    med_ds: dict[int, float],
    min_year: int,
    max_year: int,
) -> dict[str, list[Any]]:
    X: list[list[float]] = []
    target_dg: list[float] = []
    target_ds: list[float] = []
    actual_g: list[float] = []
    actual_s: list[float] = []
    base_g: list[float] = []
    base_s: list[float] = []
    lag1_g: list[float] = []
    lag1_s: list[float] = []
    ma4_g: list[float] = []
    ma4_s: list[float] = []

    for rows in by_show.values():
        for i in range(4, len(rows)):
            cur = rows[i]
            if not (min_year <= cur["year"] <= max_year):
                continue
            l1, l2, l3, l4 = rows[i - 1], rows[i - 2], rows[i - 3], rows[i - 4]
            m4_g = (l1["gross"] + l2["gross"] + l3["gross"] + l4["gross"]) / 4.0
            m4_s = (l1["seats"] + l2["seats"] + l3["seats"] + l4["seats"]) / 4.0
            l1_gps = l1["gross"] / l1["tot_shows"]
            m4_gps = sum(x["gross"] / x["tot_shows"] for x in (l1, l2, l3, l4)) / 4.0
            l1_sps = l1["seats"] / l1["tot_shows"]
            m4_sps = sum(x["seats"] / x["tot_shows"] for x in (l1, l2, l3, l4)) / 4.0

            bg = l1_gps * cur["tot_shows"]
            bs = l1_sps * cur["tot_shows"]
            wn = cur["iso_wk"]

            feats = [
                med_dg.get(wn, 0.0),
                med_ds.get(wn, 0.0),
                math.log(m4_gps / l1_gps),
                math.log(m4_sps / l1_sps),
                math.log(l1["gross"] / max(l2["gross"], 1.0)),
                math.log(l1["seats"] / max(l2["seats"], 1.0)),
                math.log(cur["tot_shows"] / l1["tot_shows"]),
                (cur["prev"] / cur["tot_shows"]) - (l1["prev"] / l1["tot_shows"]),
                cur["prev"] / cur["tot_shows"],
                l1["pct_cap"],
                math.log(l1["atp"]),
                math.log(cur["cap"]),
                math.sin(2.0 * math.pi * wn / 52.0),
                math.cos(2.0 * math.pi * wn / 52.0),
                math.sin(4.0 * math.pi * wn / 52.0),
                math.cos(4.0 * math.pi * wn / 52.0),
                1.0 / (i + 1.0),
            ]
            X.append(feats)
            target_dg.append(math.log(cur["gross"] / bg))
            target_ds.append(math.log(cur["seats"] / bs))
            actual_g.append(cur["gross"])
            actual_s.append(cur["seats"])
            base_g.append(bg)
            base_s.append(bs)
            lag1_g.append(l1["gross"])
            lag1_s.append(l1["seats"])
            ma4_g.append(m4_g)
            ma4_s.append(m4_s)

    return {
        "X": X,
        "target_dg": target_dg,
        "target_ds": target_ds,
        "actual_g": actual_g,
        "actual_s": actual_s,
        "base_g": base_g,
        "base_s": base_s,
        "lag1_g": lag1_g,
        "lag1_s": lag1_s,
        "ma4_g": ma4_g,
        "ma4_s": ma4_s,
    }


def run_attendance_revenue_forecast(
    broadway_rows: list[dict[str, str]],
    nfl_att_rows: list[dict[str, str]],
    nfl_stand_rows: list[dict[str, str]],
) -> dict[str, Any]:
    by_show = _build_box_office_panels(broadway_rows)

    # Train-only hyperparameter selection (inner train <= 2013 -> val 2014-2016)
    val_med_dg, val_med_ds = _compute_iso_week_seasonal_medians(by_show, max_train_year=2013)
    inner_tr = _extract_forecast_dataset(by_show, val_med_dg, val_med_ds, 1985, 2013)
    inner_val = _extract_forecast_dataset(by_show, val_med_dg, val_med_ds, 2014, 2016)

    lam_grid = (1.0, 5.0, 10.0, 25.0, 50.0)
    best_lam_g, best_val_mape_g = 10.0, float("inf")
    best_lam_s, best_val_mape_s = 10.0, float("inf")
    for lam in lam_grid:
        mg_v = fit_ridge_standardized(inner_tr["X"], inner_tr["target_dg"], lam=lam)
        pg_v = [
            bg * math.exp(d)
            for bg, d in zip(inner_val["base_g"], predict_ridge_standardized(inner_val["X"], mg_v))
        ]
        vg = compute_mape(inner_val["actual_g"], pg_v)
        if vg < best_val_mape_g:
            best_val_mape_g, best_lam_g = vg, lam

        ms_v = fit_ridge_standardized(inner_tr["X"], inner_tr["target_ds"], lam=lam)
        ps_v = [
            bs * math.exp(d)
            for bs, d in zip(inner_val["base_s"], predict_ridge_standardized(inner_val["X"], ms_v))
        ]
        vs = compute_mape(inner_val["actual_s"], ps_v)
        if vs < best_val_mape_s:
            best_val_mape_s, best_lam_s = vs, lam

    # Final refit strictly on training years <= 2016 -> untouched future holdout 2017-2020
    tr_med_dg, tr_med_ds = _compute_iso_week_seasonal_medians(by_show, max_train_year=2016)
    tr_ds = _extract_forecast_dataset(by_show, tr_med_dg, tr_med_ds, 1985, 2016)
    te_ds = _extract_forecast_dataset(by_show, tr_med_dg, tr_med_ds, 2017, 2020)

    mod_gross = fit_ridge_standardized(tr_ds["X"], tr_ds["target_dg"], lam=best_lam_g)
    mod_seats = fit_ridge_standardized(tr_ds["X"], tr_ds["target_ds"], lam=best_lam_s)

    pred_gross = [
        bg * math.exp(d)
        for bg, d in zip(te_ds["base_g"], predict_ridge_standardized(te_ds["X"], mod_gross))
    ]
    pred_seats = [
        bs * math.exp(d)
        for bs, d in zip(te_ds["base_s"], predict_ridge_standardized(te_ds["X"], mod_seats))
    ]

    gross_mape = compute_mape(te_ds["actual_g"], pred_gross)
    gross_lag1_mape = compute_mape(te_ds["actual_g"], te_ds["lag1_g"])
    gross_ma4_mape = compute_mape(te_ds["actual_g"], te_ds["ma4_g"])

    seats_mape = compute_mape(te_ds["actual_s"], pred_seats)
    seats_lag1_mape = compute_mape(te_ds["actual_s"], te_ds["lag1_s"])
    seats_ma4_mape = compute_mape(te_ds["actual_s"], te_ds["ma4_s"])

    # Stadium Season Retention & Renewal Benchmark (2000-2019, 638 franchise-seasons)
    att_map = {
        (sha256_token(f"{r['team'].strip()}|{r['team_name'].strip()}"), int(r["year"])): float(
            r["home"]
        )
        for r in nfl_att_rows
    }
    by_franchise: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in nfl_stand_rows:
        sk = sha256_token(f"{r['team'].strip()}|{r['team_name'].strip()}")
        yr = int(r["year"])
        by_franchise[sk].append(
            {
                "year": yr,
                "home": att_map[(sk, yr)],
                "wins": int(r["wins"]),
                "playoffs": 1 if r["playoffs"].strip() == "Playoffs" else 0,
            }
        )
    playoff_ratios: list[float] = []
    non_playoff_ratios: list[float] = []
    all_ratios: list[float] = []
    for rows in by_franchise.values():
        rows.sort(key=lambda x: x["year"])
        for i in range(1, len(rows)):
            cur, prev = rows[i], rows[i - 1]
            if cur["year"] == prev["year"] + 1 and prev["home"] > 0:
                ratio = cur["home"] / prev["home"]
                if 0.60 <= ratio <= 1.50:
                    all_ratios.append(ratio)
                    if prev["playoffs"] == 1:
                        playoff_ratios.append(ratio)
                    else:
                        non_playoff_ratios.append(ratio)

    playoff_mean = sum(playoff_ratios) / len(playoff_ratios)
    non_playoff_mean = sum(non_playoff_ratios) / len(non_playoff_ratios)
    overall_renewal = sum(all_ratios) / len(all_ratios)

    return {
        "box_office_split": {
            "train_years": "1985-2016",
            "validation_tuning_years": "2014-2016",
            "holdout_test_years": "2017-2020",
            "train_production_weeks": len(tr_ds["actual_g"]),
            "holdout_production_weeks": len(te_ds["actual_g"]),
            "selected_ridge_lambda_revenue": best_lam_g,
            "selected_ridge_lambda_seats": best_lam_s,
            "validation_mape_revenue_pct": round(best_val_mape_g, 4),
            "validation_mape_seats_pct": round(best_val_mape_s, 4),
        },
        "ticket_revenue_holdout": {
            "model_mape_pct": round(gross_mape, 4),
            "lag1_baseline_mape_pct": round(gross_lag1_mape, 4),
            "ma4_baseline_mape_pct": round(gross_ma4_mape, 4),
            "mape_reduction_vs_lag1_pct": round(
                (gross_lag1_mape - gross_mape) / gross_lag1_mape * 100.0, 2
            ),
            "mape_reduction_vs_ma4_pct": round(
                (gross_ma4_mape - gross_mape) / gross_ma4_mape * 100.0, 2
            ),
            "model_mae_usd": round(compute_mae(te_ds["actual_g"], pred_gross), 2),
            "model_rmse_usd": round(compute_rmse(te_ds["actual_g"], pred_gross), 2),
            "model_r2": round(compute_r2(te_ds["actual_g"], pred_gross), 4),
            "lag1_baseline_r2": round(compute_r2(te_ds["actual_g"], te_ds["lag1_g"]), 4),
        },
        "attendance_seats_holdout": {
            "model_mape_pct": round(seats_mape, 4),
            "lag1_baseline_mape_pct": round(seats_lag1_mape, 4),
            "ma4_baseline_mape_pct": round(seats_ma4_mape, 4),
            "mape_reduction_vs_lag1_pct": round(
                (seats_lag1_mape - seats_mape) / seats_lag1_mape * 100.0, 2
            ),
            "mape_reduction_vs_ma4_pct": round(
                (seats_ma4_mape - seats_mape) / seats_ma4_mape * 100.0, 2
            ),
            "model_mae_seats": round(compute_mae(te_ds["actual_s"], pred_seats), 2),
            "model_rmse_seats": round(compute_rmse(te_ds["actual_s"], pred_seats), 2),
            "model_r2": round(compute_r2(te_ds["actual_s"], pred_seats), 4),
            "lag1_baseline_r2": round(compute_r2(te_ds["actual_s"], te_ds["lag1_s"]), 4),
        },
        "stadium_season_renewal_benchmark": {
            "consecutive_franchise_seasons_evaluated": len(all_ratios),
            "overall_yoy_attendance_renewal_pct": round(overall_renewal * 100.0, 2),
            "prior_playoff_cohort_renewal_pct": round(playoff_mean * 100.0, 2),
            "prior_non_playoff_cohort_renewal_pct": round(non_playoff_mean * 100.0, 2),
            "playoff_renewal_lift_bps": round((playoff_mean - non_playoff_mean) * 10000.0, 1),
        },
    }


# =============================================================================
# Stage 4: Predictive Buyer/Fan Cohort Segmentation, Propensity & Fan LTV
# =============================================================================


def _uci_feature_vector(r: dict[str, str]) -> list[float]:
    pv = float(r["PageValues"])
    return [
        math.log1p(float(r["Administrative"])),
        math.log1p(float(r["Administrative_Duration"])),
        math.log1p(float(r["Informational"])),
        math.log1p(float(r["Informational_Duration"])),
        math.log1p(float(r["ProductRelated"])),
        math.log1p(float(r["ProductRelated_Duration"])),
        float(r["BounceRates"]),
        float(r["ExitRates"]),
        math.log1p(pv),
        1.0 if pv > 0.0 else 0.0,
        float(r["SpecialDay"]),
        1.0 if r["VisitorType"] == "Returning_Visitor" else 0.0,
        1.0 if r["VisitorType"] == "New_Visitor" else 0.0,
        1.0 if r["Weekend"].upper() == "TRUE" else 0.0,
        1.0 if r["Month"] in ("Nov", "Dec") else 0.0,
        1.0 if r["Month"] in ("Mar", "May") else 0.0,
    ]


def _hillstrom_feature_vector(r: dict[str, str]) -> list[float]:
    return [
        float(r["recency"]),
        math.log1p(float(r["history"])),
        float(r["mens"]),
        float(r["womens"]),
        float(r["newbie"]),
        1.0 if r["channel"] == "Multichannel" else 0.0,
        1.0 if r["channel"] == "Web" else 0.0,
        1.0 if r["zip_code"] == "Rural" else 0.0,
        1.0 if r["zip_code"] == "Urban" else 0.0,
        1.0 if r["segment"] == "Mens E-Mail" else 0.0,
        1.0 if r["segment"] == "Womens E-Mail" else 0.0,
    ]


def _build_propensity_tiers(
    scores: list[float],
    outcomes: list[float] | list[int],
    aux_values: list[float],
) -> list[dict[str, Any]]:
    n = len(scores)
    ranked = sorted(range(n), key=lambda i: scores[i], reverse=True)
    overall_rate = sum(outcomes) / n
    bounds = [
        ("Tier_1_Top_Decile_VIP", 0, int(0.10 * n)),
        ("Tier_2_Warm_Prospects_D2_D3", int(0.10 * n), int(0.30 * n)),
        ("Tier_3_Mid_Funnel_D4_D6", int(0.30 * n), int(0.60 * n)),
        ("Tier_4_Low_Intent_D7_D10", int(0.60 * n), n),
    ]
    tiers: list[dict[str, Any]] = []
    for label, start, end in bounds:
        idxs = ranked[start:end]
        cnt = len(idxs)
        mean_y = sum(outcomes[i] for i in idxs) / cnt
        mean_score = sum(scores[i] for i in idxs) / cnt
        mean_aux = sum(aux_values[i] for i in idxs) / cnt
        tiers.append(
            {
                "cohort_tier": label,
                "records": cnt,
                "mean_predicted_score": round(mean_score, 4),
                "actual_outcome_mean": round(mean_y, 4),
                "lift_vs_overall": round(mean_y / overall_rate, 2) if overall_rate > 0 else 0.0,
                "avg_aux_metric": round(mean_aux, 2),
            }
        )
    return tiers


def run_fan_propensity_and_ltv(
    uci_rows: list[dict[str, str]],
    hillstrom_rows: list[dict[str, str]],
) -> dict[str, Any]:
    # --- 4A. GA4-Style Web Session Conversion Propensity (UCI 12,330 sessions) ---
    uci_tr_X, uci_tr_y = [], []
    uci_te_X, uci_te_y, uci_te_pv = [], [], []
    for idx, r in enumerate(uci_rows):
        fv = _uci_feature_vector(r)
        yv = 1 if r["Revenue"].strip().upper() == "TRUE" else 0
        if idx % 4 == 3:
            uci_te_X.append(fv)
            uci_te_y.append(yv)
            uci_te_pv.append(float(r["PageValues"]))
        else:
            uci_tr_X.append(fv)
            uci_tr_y.append(yv)

    mod_uci = fit_logistic_irls(uci_tr_X, uci_tr_y, lam=5.0)
    uci_probs = predict_proba_logistic(uci_te_X, mod_uci)
    uci_auc = compute_roc_auc(uci_te_y, uci_probs)
    uci_brier = compute_brier(uci_te_y, uci_probs)
    uci_ll = compute_log_loss(uci_te_y, uci_probs)
    uci_lift = compute_top_decile_lift(uci_te_y, uci_probs)
    uci_tiers = _build_propensity_tiers(uci_probs, uci_te_y, uci_te_pv)

    # Secondary strict seasonal out-of-time check: train Feb-Oct -> holdout peak Nov-Dec
    q4_tr_X, q4_tr_y, q4_te_X, q4_te_y = [], [], [], []
    for r in uci_rows:
        fv = _uci_feature_vector(r)[:-2]  # exclude month indicators on seasonal split
        yv = 1 if r["Revenue"].strip().upper() == "TRUE" else 0
        if r["Month"] in ("Nov", "Dec"):
            q4_te_X.append(fv)
            q4_te_y.append(yv)
        else:
            q4_tr_X.append(fv)
            q4_tr_y.append(yv)
    mod_uci_q4 = fit_logistic_irls(q4_tr_X, q4_tr_y, lam=5.0)
    q4_probs = predict_proba_logistic(q4_te_X, mod_uci_q4)
    q4_auc = compute_roc_auc(q4_te_y, q4_probs)
    q4_lift = compute_top_decile_lift(q4_te_y, q4_probs)

    # --- 4B. CRM Randomized Campaign Attribution & Two-Part Fan LTV (Hillstrom 64,000) ---
    by_arm: dict[str, list[dict[str, str]]] = defaultdict(list)
    for r in hillstrom_rows:
        by_arm[r["segment"].strip()].append(r)

    ctrl_rows = by_arm["No E-Mail"]
    ctrl_visits = [float(r["visit"]) for r in ctrl_rows]
    ctrl_convs = [float(r["conversion"]) for r in ctrl_rows]
    ctrl_spends = [float(r["spend"]) for r in ctrl_rows]

    treated_rows = by_arm["Mens E-Mail"] + by_arm["Womens E-Mail"]
    treated_visits = [float(r["visit"]) for r in treated_rows]
    treated_convs = [float(r["conversion"]) for r in treated_rows]
    treated_spends = [float(r["spend"]) for r in treated_rows]

    itt_visit = two_sample_mean_test(treated_visits, ctrl_visits)
    itt_conv = two_sample_mean_test(treated_convs, ctrl_convs)
    itt_spend = two_sample_mean_test(treated_spends, ctrl_spends)

    inc_rev_total = itt_spend["abs_lift"] * len(treated_rows)
    inc_rev_per_1k = itt_spend["abs_lift"] * 1000.0
    delivery_cost_usd = len(treated_rows) * (EMAIL_CPM_USD / 1000.0)
    campaign_roi_pct = ((inc_rev_total - delivery_cost_usd) / delivery_cost_usd) * 100.0

    arm_breakdown: dict[str, dict[str, Any]] = {}
    for arm_name in ("Mens E-Mail", "Womens E-Mail", "No E-Mail"):
        rows_a = by_arm[arm_name]
        sp_a = [float(r["spend"]) for r in rows_a]
        cv_a = [float(r["conversion"]) for r in rows_a]
        vs_a = [float(r["visit"]) for r in rows_a]
        arm_breakdown[arm_name] = {
            "contacts": len(rows_a),
            "visit_rate_pct": round(100.0 * sum(vs_a) / len(rows_a), 2),
            "conversion_rate_pct": round(100.0 * sum(cv_a) / len(rows_a), 3),
            "spend_per_contact_usd": round(sum(sp_a) / len(rows_a), 4),
            "total_campaign_spend_usd": round(sum(sp_a), 2),
        }

    # Predictive CRM Visit, Conversion & Two-Part Hurdle Fan LTV (70/30 holdout)
    htr_X, htr_v, htr_c, htr_s = [], [], [], []
    hte_X, hte_v, hte_c, hte_s, hte_hist = [], [], [], [], []
    for idx, r in enumerate(hillstrom_rows):
        fv = _hillstrom_feature_vector(r)
        v = int(r["visit"])
        c = int(r["conversion"])
        s = float(r["spend"])
        if idx % 10 >= 7:
            hte_X.append(fv)
            hte_v.append(v)
            hte_c.append(c)
            hte_s.append(s)
            hte_hist.append(float(r["history"]))
        else:
            htr_X.append(fv)
            htr_v.append(v)
            htr_c.append(c)
            htr_s.append(s)

    mod_hv = fit_logistic_irls(htr_X, htr_v, lam=10.0)
    mod_hc = fit_logistic_irls(htr_X, htr_c, lam=10.0)
    prob_v = predict_proba_logistic(hte_X, mod_hv)
    prob_c = predict_proba_logistic(hte_X, mod_hc)

    # Conditional positive spend model E[spend | conversion=1, X]
    pos_X = [x for x, c in zip(htr_X, htr_c) if c == 1]
    pos_log_s = [math.log(s) for s, c in zip(htr_s, htr_c) if c == 1]
    mod_cond_spend = fit_ridge_standardized(pos_X, pos_log_s, lam=25.0)
    pred_cond_spend = [math.exp(v) for v in predict_ridge_standardized(hte_X, mod_cond_spend)]
    pred_hurdle_spend = [p * cs for p, cs in zip(prob_c, pred_cond_spend)]

    crm_visit_auc = compute_roc_auc(hte_v, prob_v)
    crm_conv_auc = compute_roc_auc(hte_c, prob_c)
    crm_visit_lift = compute_top_decile_lift(hte_v, prob_v)
    crm_conv_lift = compute_top_decile_lift(hte_c, prob_c)
    crm_hurdle_lift = compute_top_decile_lift(hte_s, pred_hurdle_spend)
    crm_ltv_tiers = _build_propensity_tiers(pred_hurdle_spend, hte_s, hte_hist)

    return {
        "ga4_web_propensity_holdout": {
            "train_sessions": len(uci_tr_y),
            "holdout_sessions": len(uci_te_y),
            "roc_auc": round(uci_auc, 4),
            "brier_score": round(uci_brier, 4),
            "log_loss": round(uci_ll, 4),
            "overall_conversion_rate_pct": round(uci_lift["overall_mean"] * 100.0, 2),
            "top_decile_conversion_rate_pct": round(uci_lift["top_decile_mean"] * 100.0, 2),
            "top_decile_lift_multiplier": round(uci_lift["lift_multiplier"], 2),
            "top_decile_conversion_capture_pct": round(
                uci_lift["top_decile_capture_share"] * 100.0, 2
            ),
            "cohort_tiers": uci_tiers,
            "seasonal_q4_holdout_check": {
                "train_sessions_feb_oct": len(q4_tr_y),
                "holdout_sessions_nov_dec": len(q4_te_y),
                "roc_auc": round(q4_auc, 4),
                "top_decile_lift_multiplier": round(q4_lift["lift_multiplier"], 2),
            },
        },
        "crm_randomized_campaign_attribution": {
            "treated_contacts": len(treated_rows),
            "control_contacts": len(ctrl_rows),
            "visit_rate_abs_lift_pts": round(itt_visit["abs_lift"] * 100.0, 2),
            "visit_rate_rel_lift_pct": round(itt_visit["rel_lift_pct"], 2),
            "visit_z_stat": round(itt_visit["z_stat"], 4),
            "visit_p_value": float(f"{itt_visit['p_value']:.4e}"),
            "conversion_rate_abs_lift_pts": round(itt_conv["abs_lift"] * 100.0, 3),
            "conversion_rate_rel_lift_pct": round(itt_conv["rel_lift_pct"], 2),
            "conversion_z_stat": round(itt_conv["z_stat"], 4),
            "conversion_p_value": float(f"{itt_conv['p_value']:.4e}"),
            "spend_per_contact_lift_usd": round(itt_spend["abs_lift"], 4),
            "spend_rel_lift_pct": round(itt_spend["rel_lift_pct"], 2),
            "spend_z_stat": round(itt_spend["z_stat"], 4),
            "spend_p_value": float(f"{itt_spend['p_value']:.4e}"),
            "incremental_campaign_revenue_usd": round(inc_rev_total, 2),
            "incremental_revenue_per_1k_sends_usd": round(inc_rev_per_1k, 2),
            "assumed_esp_cpm_usd": EMAIL_CPM_USD,
            "estimated_delivery_cost_usd": round(delivery_cost_usd, 2),
            "campaign_attribution_roi_pct": round(campaign_roi_pct, 1),
            "arm_summary": arm_breakdown,
        },
        "crm_propensity_and_fan_ltv_holdout": {
            "train_members": len(htr_c),
            "holdout_members": len(hte_c),
            "visit_roc_auc": round(crm_visit_auc, 4),
            "visit_top_decile_lift_multiplier": round(crm_visit_lift["lift_multiplier"], 2),
            "conversion_roc_auc": round(crm_conv_auc, 4),
            "conversion_top_decile_lift_multiplier": round(crm_conv_lift["lift_multiplier"], 2),
            "hurdle_ltv_overall_spend_usd": round(crm_hurdle_lift["overall_mean"], 2),
            "hurdle_ltv_top_decile_spend_usd": round(crm_hurdle_lift["top_decile_mean"], 2),
            "hurdle_ltv_top_decile_lift_multiplier": round(crm_hurdle_lift["lift_multiplier"], 2),
            "hurdle_ltv_top_decile_revenue_capture_pct": round(
                crm_hurdle_lift["top_decile_capture_share"] * 100.0, 2
            ),
            "cohort_tiers": crm_ltv_tiers,
        },
    }


# =============================================================================
# Main Orchestrator
# =============================================================================


def run_full_pipeline(
    data_dir: Path = DATA_DIR,
    outputs_dir: Path = OUTPUTS_DIR,
) -> dict[str, Any]:
    outputs_dir.mkdir(parents=True, exist_ok=True)
    provenance = ensure_datasets(data_dir)

    broadway_rows = load_csv_rows(data_dir / DATASETS["broadway_grosses"]["filename"])
    nfl_att_rows = load_csv_rows(data_dir / DATASETS["nfl_attendance"]["filename"])
    nfl_stand_rows = load_csv_rows(data_dir / DATASETS["nfl_standings"]["filename"])
    uci_rows = load_csv_rows(data_dir / DATASETS["uci_online_shoppers"]["filename"])
    hillstrom_rows = load_csv_rows(data_dir / DATASETS["hillstrom"]["filename"])

    db_path = outputs_dir / "live_event_semantic_warehouse.sqlite"
    governance_summary = run_sqlite_semantic_warehouse(
        broadway_rows=broadway_rows,
        nfl_att_rows=nfl_att_rows,
        nfl_stand_rows=nfl_stand_rows,
        uci_rows=uci_rows,
        hillstrom_rows=hillstrom_rows,
        db_path=db_path,
    )
    forecast_summary = run_attendance_revenue_forecast(
        broadway_rows=broadway_rows,
        nfl_att_rows=nfl_att_rows,
        nfl_stand_rows=nfl_stand_rows,
    )
    propensity_ltv_summary = run_fan_propensity_and_ltv(
        uci_rows=uci_rows,
        hillstrom_rows=hillstrom_rows,
    )

    total_records = sum(d["rows"] for d in provenance)
    summary = {
        "module": "live_event_revenue_fan_ltv_bi",
        "total_verified_public_records": total_records,
        "datasets": provenance,
        "bi_semantic_artifacts": {
            "snowflake_sql": "sql/snowflake_semantic_views.sql",
            "sqlite_parity_sql": "sql/sqlite_semantic_views.sql",
            "powerbi_dax_measures": "dax/powerbi_semantic_measures.dax",
        },
        "sql_semantic_warehouse_and_governance": governance_summary,
        "attendance_and_ticket_revenue_forecasting": forecast_summary,
        "fan_cohort_propensity_and_ltv": propensity_ltv_summary,
    }

    summary_path = outputs_dir / "validation_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


if __name__ == "__main__":
    result = run_full_pipeline()
    fc = result["attendance_and_ticket_revenue_forecasting"]
    pr = result["fan_cohort_propensity_and_ltv"]
    gov = result["sql_semantic_warehouse_and_governance"]
    print(
        f"Verified {result['total_verified_public_records']:,} records across "
        f"{len(result['datasets'])} SHA-256 public datasets."
    )
    print(
        f"SQL Semantic Governance: {gov['checks_passed']}/{gov['checks_total']} PASS "
        f"(${gov['dollar_variance_usd']:.2f} variance, {gov['unit_variance_total']} unit variance)"
    )
    print(
        f"Ticket Revenue Holdout MAPE: {fc['ticket_revenue_holdout']['model_mape_pct']:.2f}% "
        f"(-{fc['ticket_revenue_holdout']['mape_reduction_vs_lag1_pct']:.1f}% vs Lag-1, "
        f"-{fc['ticket_revenue_holdout']['mape_reduction_vs_ma4_pct']:.1f}% vs MA-4, "
        f"R2={fc['ticket_revenue_holdout']['model_r2']:.4f})"
    )
    print(
        f"Attendance Seats Holdout MAPE: {fc['attendance_seats_holdout']['model_mape_pct']:.2f}% "
        f"(-{fc['attendance_seats_holdout']['mape_reduction_vs_lag1_pct']:.1f}% vs Lag-1, "
        f"R2={fc['attendance_seats_holdout']['model_r2']:.4f})"
    )
    print(
        f"GA4 Web Propensity Holdout: ROC-AUC={pr['ga4_web_propensity_holdout']['roc_auc']:.4f}, "
        f"Top-Decile Lift={pr['ga4_web_propensity_holdout']['top_decile_lift_multiplier']:.2f}x"
    )
    print(
        f"CRM Campaign Attribution & LTV: Inc Rev/1K=${pr['crm_randomized_campaign_attribution']['incremental_revenue_per_1k_sends_usd']:.2f}, "
        f"Hurdle LTV Top-Decile Lift={pr['crm_propensity_and_fan_ltv_holdout']['hurdle_ltv_top_decile_lift_multiplier']:.2f}x"
    )
