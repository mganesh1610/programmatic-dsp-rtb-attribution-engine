#!/usr/bin/env python3
"""End-to-end dbt-style SQL pipeline, QA test suite, and statistical impact engine.

Pure Python standard-library implementation (no external runtime dependencies).
Ingests two SHA-256 verified public ad-tech & experimentation datasets:
1. Hillstrom MineThatData randomized email campaign experiment (64,000 rows)
2. iPinYou Campaign 1458 RTB auction logs (200,000 rows: 100,000 train + 100,000 test)

Compiles and executes dbt SQL models (staging -> intermediate -> gold mart)
using macros from ``macros/kpi_macros.sql``, validates every schema & integrity
test declared in ``models/schema.yml``, and runs frequentist hypothesis tests,
OLS regression, and multivariate logistic regression impact analyses.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import re
import sqlite3
import urllib.request
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
DATA_DIR = HERE / "data"
OUTPUTS_DIR = HERE / "outputs"

DATASETS = {
    "hillstrom": {
        "name": "Hillstrom MineThatData E-Mail Analytics Experiment",
        "filename": "hillstrom.csv",
        "url": "http://www.minethatdata.com/Kevin_Hillstrom_MineThatData_E-MailAnalytics_DataMiningChallenge_2008.03.20.csv",
        "sha256": "0e5893329d8b93cefecc571777672028290ab69865718020c78c7284f291aece",
    },
    "ipinyou_train": {
        "name": "Authors' iPinYou Campaign 1458 RTB Sample (Train)",
        "filename": "ipinyou_train.txt",
        "url": "https://raw.githubusercontent.com/wnzhang/rtbcontrol/56f8aea7b9f67eaf6d8d731fc091016f22f2739d/exp-data/train.txt",
        "sha256": "db0ecc0f49626993a2bbadab0561ddb3307926abc161f823e07b707c10aacefd",
    },
    "ipinyou_test": {
        "name": "Authors' iPinYou Campaign 1458 RTB Sample (Test)",
        "filename": "ipinyou_test.txt",
        "url": "https://raw.githubusercontent.com/wnzhang/rtbcontrol/56f8aea7b9f67eaf6d8d731fc091016f22f2739d/exp-data/test.txt",
        "sha256": "ba3dc59962ec8f58ffb0ca3de5c833d4b589fc7215857f4ad7beb92726f24798",
    },
}


# ---------------------------------------------------------------------------
# Data acquisition & SHA-256 verification
# ---------------------------------------------------------------------------
def ensure_verified_datasets(data_dir: Path = DATA_DIR) -> dict[str, dict[str, Any]]:
    """Download public datasets if missing and verify exact SHA-256 digests."""
    data_dir.mkdir(parents=True, exist_ok=True)
    provenance: dict[str, dict[str, Any]] = {}
    for key, spec in DATASETS.items():
        path = data_dir / spec["filename"]
        if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != spec["sha256"]:
            with urllib.request.urlopen(spec["url"], timeout=60) as resp:
                raw = resp.read()
            digest = hashlib.sha256(raw).hexdigest()
            if digest != spec["sha256"]:
                raise ValueError(f"SHA-256 mismatch for {key}: got {digest}, expected {spec['sha256']}")
            path.write_bytes(raw)
        else:
            raw = path.read_bytes()
        provenance[key] = {
            "name": spec["name"],
            "url": spec["url"],
            "sha256": spec["sha256"],
            "bytes": len(raw),
            "path": str(path),
        }
    return provenance


def load_hillstrom_rows(path: Path) -> list[dict[str, Any]]:
    expected_cols = [
        "recency", "history_segment", "history", "mens", "womens",
        "zip_code", "newbie", "channel", "segment", "visit", "conversion", "spend",
    ]
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != expected_cols:
            raise ValueError(f"Unexpected Hillstrom schema: {reader.fieldnames}")
        for idx, r in enumerate(reader, 1):
            rows.append({
                "source_row_id": idx,
                "recency": int(r["recency"]),
                "history_segment": r["history_segment"],
                "history": float(r["history"]),
                "mens": int(r["mens"]),
                "womens": int(r["womens"]),
                "zip_code": r["zip_code"],
                "newbie": int(r["newbie"]),
                "channel": r["channel"],
                "segment": r["segment"],
                "visit": int(r["visit"]),
                "conversion": int(r["conversion"]),
                "spend": float(r["spend"]),
            })
    if len(rows) != 64000:
        raise ValueError(f"Expected 64000 Hillstrom rows, got {len(rows)}")
    return rows


def load_ipinyou_rows(path: Path, split: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as f:
        for idx, fields in enumerate(csv.reader(f, delimiter="\t"), 1):
            if len(fields) != 4:
                raise ValueError(f"{path}:{idx}: expected 4 tab-delimited fields")
            click = int(fields[0])
            price = int(fields[1])
            pctr = float(fields[2])
            exchange = fields[3]
            if click not in (0, 1) or price < 0 or not math.isfinite(pctr) or not (0.0 <= pctr <= 1.0):
                raise ValueError(f"{path}:{idx}: invalid auction values")
            rows.append({
                "split": split,
                "source_row_id": idx,
                "click": click,
                "market_price": price,
                "pctr": pctr,
                "exchange": exchange,
            })
    if len(rows) != 100000:
        raise ValueError(f"Expected 100000 iPinYou {split} rows, got {len(rows)}")
    return rows


# ---------------------------------------------------------------------------
# dbt Macro & SQL Compiler
# ---------------------------------------------------------------------------
def parse_dbt_macros(macros_path: Path) -> dict[str, tuple[list[str], str]]:
    """Parse {% macro name(args) %}...{% endmacro %} definitions."""
    text = macros_path.read_text(encoding="utf-8")
    pattern = re.compile(
        r"\{%\s*macro\s+([a-zA-Z0-9_]+)\(([^)]*)\)\s*-?%\}(.*?)\{%-?\s*endmacro\s*%\}",
        re.DOTALL,
    )
    macros: dict[str, tuple[list[str], str]] = {}
    for name, raw_args, body in pattern.findall(text):
        args = [a.strip() for a in raw_args.split(",") if a.strip()]
        macros[name] = (args, body.strip())
    return macros


def _split_top_level_args(arg_str: str) -> list[str]:
    args: list[str] = []
    buf: list[str] = []
    depth = 0
    quote: str | None = None
    for ch in arg_str:
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
        else:
            if ch in ("'", '"'):
                quote = ch
                buf.append(ch)
            elif ch == "(":
                depth += 1
                buf.append(ch)
            elif ch == ")":
                depth -= 1
                buf.append(ch)
            elif ch == "," and depth == 0:
                args.append("".join(buf).strip())
                buf = []
            else:
                buf.append(ch)
    if buf:
        args.append("".join(buf).strip())
    return [a.strip("'\"") for a in args]


def compile_dbt_sql(model_path: Path, macros: dict[str, tuple[list[str], str]]) -> str:
    """Compile a dbt Jinja-SQL model into executable ANSI/SQLite SQL."""
    sql = model_path.read_text(encoding="utf-8")
    sql = re.sub(r"\{\{\s*config\([^}]*\)\s*\}\}", "", sql)

    def _replace_expr(match: re.Match[str]) -> str:
        expr = match.group(1).strip()
        m_source = re.fullmatch(r"source\(\s*['\"][^'\"]+['\"]\s*,\s*['\"]([^'\"]+)['\"]\s*\)", expr)
        if m_source:
            return m_source.group(1)
        m_ref = re.fullmatch(r"ref\(\s*['\"]([^'\"]+)['\"]\s*\)", expr)
        if m_ref:
            return m_ref.group(1)
        m_macro = re.fullmatch(r"([a-zA-Z0-9_]+)\((.*)\)", expr, re.DOTALL)
        if m_macro and m_macro.group(1) in macros:
            name = m_macro.group(1)
            arg_names, body = macros[name]
            passed = _split_top_level_args(m_macro.group(2))
            if len(passed) != len(arg_names):
                raise ValueError(f"Macro {name} expected {len(arg_names)} args, got {len(passed)}")
            rendered = body
            for aname, aval in zip(arg_names, passed):
                rendered = re.sub(r"\{\{\s*" + re.escape(aname) + r"\s*\}\}", aval, rendered)
            return rendered
        raise ValueError(f"Unrecognized Jinja expression in {model_path.name}: {expr}")

    compiled = re.sub(r"\{\{(.*?)\}\}", _replace_expr, sql, flags=re.DOTALL)
    return compiled.strip()


# ---------------------------------------------------------------------------
# dbt schema.yml parser & QA Test Runner
# ---------------------------------------------------------------------------
def parse_schema_tests(schema_path: Path) -> list[dict[str, Any]]:
    """Parse column-level dbt tests from models/schema.yml without PyYAML."""
    lines = schema_path.read_text(encoding="utf-8").splitlines()
    tests: list[dict[str, Any]] = []
    in_models = False
    cur_model: str | None = None
    cur_col: str | None = None
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent == 0:
            in_models = stripped.startswith("models:")
            i += 1
            continue
        if not in_models:
            i += 1
            continue
        if indent == 2 and stripped.startswith("- name:"):
            cur_model = stripped.split(":", 1)[1].strip().strip("'\"")
            cur_col = None
        elif indent == 6 and stripped.startswith("- name:"):
            cur_col = stripped.split(":", 1)[1].strip().strip("'\"")
        elif indent == 10 and stripped.startswith("- ") and cur_model and cur_col:
            item = stripped[2:].strip()
            if item in ("unique", "not_null"):
                tests.append({"model": cur_model, "column": cur_col, "test": item})
            elif item == "accepted_values:":
                values: list[Any] = []
                j = i + 1
                while j < len(lines):
                    nline = lines[j]
                    nindent = len(nline) - len(nline.lstrip(" "))
                    nstripped = nline.strip()
                    if nindent <= 10 and nstripped:
                        break
                    if nstripped.startswith("values:"):
                        raw_list = nstripped.split(":", 1)[1].strip()
                        values = json.loads(raw_list)
                    j += 1
                tests.append({
                    "model": cur_model,
                    "column": cur_col,
                    "test": "accepted_values",
                    "values": values,
                })
                i = j
                continue
            elif item == "relationships:":
                to_model = None
                to_field = None
                j = i + 1
                while j < len(lines):
                    nline = lines[j]
                    nindent = len(nline) - len(nline.lstrip(" "))
                    nstripped = nline.strip()
                    if nindent <= 10 and nstripped:
                        break
                    if nstripped.startswith("to:"):
                        m = re.search(r"ref\(['\"]([^'\"]+)['\"]\)", nstripped)
                        if m:
                            to_model = m.group(1)
                    elif nstripped.startswith("field:"):
                        to_field = nstripped.split(":", 1)[1].strip().strip("'\"")
                    j += 1
                tests.append({
                    "model": cur_model,
                    "column": cur_col,
                    "test": "relationships",
                    "to_model": to_model,
                    "to_field": to_field,
                })
                i = j
                continue
        i += 1
    return tests


def run_dbt_qa_tests(db: sqlite3.Connection, schema_path: Path) -> dict[str, Any]:
    """Execute all schema.yml dbt tests and singular reconciliation checks."""
    declared = parse_schema_tests(schema_path)
    results: list[dict[str, Any]] = []

    for spec in declared:
        model = spec["model"]
        col = spec["column"]
        tname = spec["test"]
        if tname == "unique":
            sql = f"SELECT COUNT(*) FROM (SELECT {col} FROM {model} GROUP BY {col} HAVING COUNT(*) > 1)"
            failures = db.execute(sql).fetchone()[0]
        elif tname == "not_null":
            sql = f"SELECT COUNT(*) FROM {model} WHERE {col} IS NULL"
            failures = db.execute(sql).fetchone()[0]
        elif tname == "accepted_values":
            vals = spec["values"]
            placeholders = ", ".join("?" for _ in vals)
            sql = f"SELECT COUNT(*) FROM {model} WHERE {col} NOT IN ({placeholders}) OR {col} IS NULL"
            failures = db.execute(sql, vals).fetchone()[0]
        elif tname == "relationships":
            to_m = spec["to_model"]
            to_f = spec["to_field"]
            sql = (
                f"SELECT COUNT(*) FROM {model} AS child "
                f"LEFT JOIN {to_m} AS parent ON child.{col} = parent.{to_f} "
                f"WHERE child.{col} IS NOT NULL AND parent.{to_f} IS NULL"
            )
            failures = db.execute(sql).fetchone()[0]
        else:
            raise ValueError(f"Unsupported schema test: {tname}")

        results.append({
            "name": f"{tname}__{model}__{col}",
            "category": "schema_test",
            "failures": int(failures),
            "passed": failures == 0,
        })

    # Singular cross-layer data quality & reconciliation tests
    singular_checks = [
        (
            "row_count_staging_equals_264000",
            "SELECT ABS((SELECT COUNT(*) FROM stg_ad_events) - 264000)",
        ),
        (
            "row_count_mart_reconciles_to_staging",
            "SELECT ABS((SELECT SUM(event_count) FROM mart_product_experiment_kpis) - (SELECT COUNT(*) FROM stg_ad_events))",
        ),
        (
            "conversions_reconcile_mart_vs_staging",
            "SELECT ABS((SELECT SUM(conversion_count) FROM mart_product_experiment_kpis) - (SELECT SUM(conversion_flag) FROM stg_ad_events))",
        ),
        (
            "engagements_reconcile_mart_vs_staging",
            "SELECT ABS((SELECT SUM(engagement_count) FROM mart_product_experiment_kpis) - (SELECT SUM(engagement_flag) FROM stg_ad_events))",
        ),
        (
            "non_negative_revenue_and_media_cost",
            "SELECT COUNT(*) FROM stg_ad_events WHERE revenue_usd < 0 OR media_cost_units < 0",
        ),
        (
            "conversion_le_engagement_campaign_experiment",
            "SELECT COUNT(*) FROM mart_product_experiment_kpis WHERE source_stream = 'campaign_experiment' AND conversion_count > engagement_count",
        ),
    ]
    for name, sql in singular_checks:
        failures = int(db.execute(sql).fetchone()[0])
        results.append({
            "name": name,
            "category": "singular_qa_test",
            "failures": failures,
            "passed": failures == 0,
        })

    integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
    results.append({
        "name": "sqlite_pragma_integrity_check",
        "category": "warehouse_integrity",
        "failures": 0 if integrity == "ok" else 1,
        "passed": integrity == "ok",
    })

    passed = sum(1 for r in results if r["passed"])
    failed = len(results) - passed
    return {
        "total_tests": len(results),
        "passed": passed,
        "failed": failed,
        "pass_rate_pct": round(100.0 * passed / len(results), 4) if results else 0.0,
        "tests": results,
    }


# ---------------------------------------------------------------------------
# Frequentist Hypothesis Testing & Multiple-Comparison Adjustment
# ---------------------------------------------------------------------------
def normal_two_sided_p(z: float) -> float:
    return float(math.erfc(abs(z) / math.sqrt(2.0)))


def difference_of_proportions(succ_t: int, n_t: int, succ_c: int, n_c: int) -> dict[str, Any]:
    if min(n_t, n_c) <= 0:
        raise ValueError("Sample sizes must be positive")
    if not (0 <= succ_t <= n_t and 0 <= succ_c <= n_c):
        raise ValueError("Invalid success count")
    p_t = succ_t / n_t
    p_c = succ_c / n_c
    diff = p_t - p_c
    z_95 = 1.959963984540054

    def wilson(s: int, n: int) -> tuple[float, float]:
        r = s / n
        denom = 1.0 + z_95 * z_95 / n
        center = (r + z_95 * z_95 / (2.0 * n)) / denom
        half = z_95 * math.sqrt(r * (1.0 - r) / n + z_95 * z_95 / (4.0 * n * n)) / denom
        return center - half, center + half

    lt, ut = wilson(succ_t, n_t)
    lc, uc = wilson(succ_c, n_c)
    ci_low = diff - math.sqrt((p_t - lt) ** 2 + (uc - p_c) ** 2)
    ci_high = diff + math.sqrt((ut - p_t) ** 2 + (p_c - lc) ** 2)

    pooled = (succ_t + succ_c) / (n_t + n_c)
    se_null = math.sqrt(pooled * (1.0 - pooled) * (1.0 / n_t + 1.0 / n_c))
    z_stat = diff / se_null if se_null > 0 else 0.0
    p_val = normal_two_sided_p(z_stat) if se_null > 0 else 1.0
    rel_lift_pct = ((p_t - p_c) / p_c * 100.0) if p_c > 0 else 0.0
    return {
        "treatment_rate": round(p_t, 6),
        "control_rate": round(p_c, 6),
        "absolute_lift_pp": round(diff * 100.0, 4),
        "relative_lift_pct": round(rel_lift_pct, 4),
        "wilson_newcombe_95_ci_pp": [round(ci_low * 100.0, 4), round(ci_high * 100.0, 4)],
        "z_statistic": round(z_stat, 4),
        "two_sided_p_value": p_val,
    }


def holm_bonferroni(p_values: list[float]) -> list[float]:
    m = len(p_values)
    order = sorted(range(m), key=lambda i: p_values[i])
    adjusted = [0.0] * m
    running = 0.0
    for rank, idx in enumerate(order):
        running = max(running, (m - rank) * p_values[idx])
        adjusted[idx] = min(1.0, running)
    return adjusted


def welch_t_test(a: list[float], b: list[float]) -> dict[str, Any]:
    na, nb = len(a), len(b)
    if na < 2 or nb < 2:
        raise ValueError("Need at least 2 observations per group")
    ma = sum(a) / na
    mb = sum(b) / nb
    va = sum((x - ma) ** 2 for x in a) / (na - 1)
    vb = sum((x - mb) ** 2 for x in b) / (nb - 1)
    se = math.sqrt(va / na + vb / nb)
    diff = ma - mb
    t_stat = diff / se if se > 0 else 0.0
    # Large-sample normal approximation is accurate to <1e-5 for n > 20,000
    p_val = normal_two_sided_p(t_stat) if se > 0 else 1.0
    z_95 = 1.959963984540054
    return {
        "treatment_mean": round(ma, 4),
        "control_mean": round(mb, 4),
        "mean_difference": round(diff, 4),
        "approximate_95_ci": [round(diff - z_95 * se, 4), round(diff + z_95 * se, 4)],
        "t_statistic": round(t_stat, 4),
        "two_sided_p_value": p_val,
    }


def chi_square_srm(counts: list[int]) -> dict[str, Any]:
    total = sum(counts)
    k = len(counts)
    expected = total / k
    chi2 = sum((c - expected) ** 2 / expected for c in counts)
    # Exact survival function for chi-square with df = 2 is exp(-chi2 / 2)
    p_val = math.exp(-chi2 / 2.0) if k == 3 else None
    return {
        "observed_counts": counts,
        "expected_per_arm": round(expected, 2),
        "chi_square_stat": round(chi2, 4),
        "df": k - 1,
        "p_value": round(p_val, 6) if p_val is not None else None,
        "srm_detected_alpha_0_01": bool(p_val is not None and p_val < 0.01),
    }


# ---------------------------------------------------------------------------
# Pure-Python Linear Algebra, OLS Regression & Logistic Regression (IRLS)
# ---------------------------------------------------------------------------
def invert_matrix(matrix: list[list[float]]) -> list[list[float]]:
    """Gauss-Jordan matrix inversion with partial pivoting."""
    n = len(matrix)
    aug = [row[:] + [1.0 if i == j else 0.0 for j in range(n)] for i, row in enumerate(matrix)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(aug[r][col]))
        if abs(aug[pivot][col]) < 1e-12:
            raise ValueError("Singular matrix encountered in regression")
        aug[col], aug[pivot] = aug[pivot], aug[col]
        scale = aug[col][col]
        aug[col] = [v / scale for v in aug[col]]
        for r in range(n):
            if r != col and aug[r][col] != 0.0:
                factor = aug[r][col]
                aug[r] = [aug[r][c] - factor * aug[col][c] for c in range(2 * n)]
    return [row[n:] for row in aug]


def fit_ols_hc1(
    X: list[list[float]], y: list[float], feature_names: list[str]
) -> dict[str, Any]:
    """Fit OLS regression with HC1 heteroskedasticity-robust standard errors."""
    n = len(y)
    p = len(feature_names)
    xtx = [[0.0] * p for _ in range(p)]
    xty = [0.0] * p

    for row, yi in zip(X, y):
        for i in range(p):
            ri = row[i]
            xty[i] += ri * yi
            for j in range(i, p):
                xtx[i][j] += ri * row[j]
    for i in range(p):
        for j in range(i):
            xtx[i][j] = xtx[j][i]

    xtx_inv = invert_matrix(xtx)
    beta = [sum(xtx_inv[i][j] * xty[j] for j in range(p)) for i in range(p)]

    y_mean = sum(y) / n
    tss = sum((yi - y_mean) ** 2 for yi in y)
    rss = 0.0
    meat = [[0.0] * p for _ in range(p)]
    hc1_scale = n / max(n - p, 1)

    for row, yi in zip(X, y):
        pred = sum(beta[j] * row[j] for j in range(p))
        resid = yi - pred
        r2_i = resid * resid
        rss += r2_i
        w = r2_i * hc1_scale
        for i in range(p):
            w_ri = w * row[i]
            for j in range(i, p):
                meat[i][j] += w_ri * row[j]
    for i in range(p):
        for j in range(i):
            meat[i][j] = meat[j][i]

    # Sandwich variance: (X'X)^-1 * meat * (X'X)^-1
    tmp = [[sum(xtx_inv[i][k] * meat[k][j] for k in range(p)) for j in range(p)] for i in range(p)]
    cov = [[sum(tmp[i][k] * xtx_inv[k][j] for k in range(p)) for j in range(p)] for i in range(p)]

    r_squared = 1.0 - rss / tss if tss > 0 else 0.0
    adj_r_squared = 1.0 - (1.0 - r_squared) * (n - 1) / max(n - p, 1)
    rmse = math.sqrt(rss / n)

    coefs: dict[str, dict[str, float]] = {}
    for idx, name in enumerate(feature_names):
        se = math.sqrt(max(cov[idx][idx], 0.0))
        t_stat = beta[idx] / se if se > 0 else 0.0
        coefs[name] = {
            "estimate": round(beta[idx], 6),
            "hc1_se": round(se, 6),
            "t_stat": round(t_stat, 4),
            "p_value": normal_two_sided_p(t_stat),
        }

    return {
        "n_observations": n,
        "n_parameters": p,
        "r_squared": round(r_squared, 6),
        "adjusted_r_squared": round(adj_r_squared, 6),
        "rmse": round(rmse, 6),
        "coefficients": coefs,
    }


def _sigmoid(z: float) -> float:
    if z >= 0.0:
        return 1.0 / (1.0 + math.exp(-min(z, 60.0)))
    e = math.exp(max(z, -60.0))
    return e / (1.0 + e)


def compute_rank_auc(labels: list[int], scores: list[float]) -> float:
    """Compute exact Mann-Whitney AUC-ROC handling score ties."""
    order = sorted(range(len(scores)), key=lambda i: scores[i])
    n_pos = sum(labels)
    n_neg = len(labels) - n_pos
    if n_pos == 0 or n_neg == 0:
        return 0.5
    rank_sum = 0.0
    i = 0
    n = len(order)
    while i < n:
        j = i + 1
        while j < n and scores[order[j]] == scores[order[i]]:
            j += 1
        avg_rank = 0.5 * (i + 1 + j)
        for k in range(i, j):
            if labels[order[k]] == 1:
                rank_sum += avg_rank
        i = j
    return (rank_sum - n_pos * (n_pos + 1) / 2.0) / (n_pos * n_neg)


def compute_ece(labels: list[int], probs: list[float], bins: int = 10) -> float:
    order = sorted(range(len(probs)), key=lambda i: probs[i])
    n = len(order)
    total = 0.0
    for b in range(bins):
        idx = order[b * n // bins : (b + 1) * n // bins]
        if not idx:
            continue
        emp = sum(labels[i] for i in idx) / len(idx)
        pred = sum(probs[i] for i in idx) / len(idx)
        total += (len(idx) / n) * abs(emp - pred)
    return total


def fit_logistic_irls(
    X: list[list[float]],
    y: list[int],
    feature_names: list[str],
    max_iter: int = 25,
    l2_ridge: float = 1e-6,
) -> dict[str, Any]:
    """Fit binary logistic regression via Newton-Raphson IRLS."""
    n = len(y)
    p = len(feature_names)
    beta = [0.0] * p
    p_bar = min(max(sum(y) / n, 1e-6), 1.0 - 1e-6)
    beta[0] = math.log(p_bar / (1.0 - p_bar))

    cov = [[0.0] * p for _ in range(p)]
    for _ in range(max_iter):
        grad = [0.0] * p
        hess = [[l2_ridge if i == j else 0.0 for j in range(p)] for i in range(p)]
        for row, yi in zip(X, y):
            eta = sum(beta[j] * row[j] for j in range(p))
            prob = _sigmoid(eta)
            err = yi - prob
            w = max(prob * (1.0 - prob), 1e-12)
            for i in range(p):
                ri = row[i]
                grad[i] += err * ri
                w_ri = w * ri
                for j in range(i, p):
                    hess[i][j] += w_ri * row[j]
        for i in range(p):
            for j in range(i):
                hess[i][j] = hess[j][i]
        cov = invert_matrix(hess)
        step = [sum(cov[i][j] * grad[j] for j in range(p)) for i in range(p)]
        beta = [b + s for b, s in zip(beta, step)]
        if max(abs(s) for s in step) < 1e-7:
            break

    probs = [_sigmoid(sum(beta[j] * row[j] for j in range(p))) for row in X]
    eps = 1e-12
    ll_model = sum(
        yi * math.log(max(pi, eps)) + (1 - yi) * math.log(max(1.0 - pi, eps))
        for yi, pi in zip(y, probs)
    )
    ll_null = sum(
        yi * math.log(p_bar) + (1 - yi) * math.log(1.0 - p_bar)
        for yi in y
    )
    mcfadden_r2 = 1.0 - (ll_model / ll_null) if ll_null != 0.0 else 0.0
    auc = compute_rank_auc(y, probs)

    coefs: dict[str, dict[str, float]] = {}
    for idx, name in enumerate(feature_names):
        se = math.sqrt(max(cov[idx][idx], 0.0))
        z_stat = beta[idx] / se if se > 0 else 0.0
        coefs[name] = {
            "log_odds": round(beta[idx], 6),
            "odds_ratio": round(math.exp(min(beta[idx], 20.0)), 4),
            "se": round(se, 6),
            "z_stat": round(z_stat, 4),
            "p_value": normal_two_sided_p(z_stat),
        }

    return {
        "n_observations": n,
        "positive_events": int(sum(y)),
        "log_likelihood": round(ll_model, 4),
        "mcfadden_pseudo_r2": round(mcfadden_r2, 6),
        "in_sample_auc_roc": round(auc, 6),
        "beta": beta,
        "coefficients": coefs,
    }


def evaluate_binary_predictions(labels: list[int], probs: list[float]) -> dict[str, float]:
    eps = 1e-12
    n = len(labels)
    ll = -sum(
        yi * math.log(min(max(pi, eps), 1.0 - eps))
        + (1 - yi) * math.log(min(max(1.0 - pi, eps), 1.0 - eps))
        for yi, pi in zip(labels, probs)
    ) / n
    brier = sum((pi - yi) ** 2 for yi, pi in zip(labels, probs)) / n
    return {
        "auc_roc": round(compute_rank_auc(labels, probs), 6),
        "log_loss": round(ll, 6),
        "brier_score": round(brier, 6),
        "ece_10_bins": round(compute_ece(labels, probs, bins=10), 6),
    }


# ---------------------------------------------------------------------------
# Main Pipeline Execution
# ---------------------------------------------------------------------------
def run_pipeline(
    data_dir: Path = DATA_DIR,
    outputs_dir: Path = OUTPUTS_DIR,
) -> dict[str, Any]:
    outputs_dir.mkdir(parents=True, exist_ok=True)
    provenance = ensure_verified_datasets(data_dir)

    hillstrom = load_hillstrom_rows(data_dir / DATASETS["hillstrom"]["filename"])
    ipinyou_train = load_ipinyou_rows(data_dir / DATASETS["ipinyou_train"]["filename"], "train")
    ipinyou_test = load_ipinyou_rows(data_dir / DATASETS["ipinyou_test"]["filename"], "test")

    db_path = outputs_dir / "adtech_dbt_warehouse.sqlite"
    if db_path.exists():
        db_path.unlink()

    macros = parse_dbt_macros(HERE / "macros" / "kpi_macros.sql")
    stg_sql = compile_dbt_sql(HERE / "models" / "staging" / "stg_ad_events.sql", macros)
    int_sql = compile_dbt_sql(HERE / "models" / "intermediate" / "int_campaign_feature_metrics.sql", macros)
    mart_sql = compile_dbt_sql(HERE / "models" / "marts" / "mart_product_experiment_kpis.sql", macros)

    with sqlite3.connect(db_path) as db:
        db.execute(
            """CREATE TABLE raw_hillstrom_experiments (
                source_row_id INTEGER PRIMARY KEY,
                recency INTEGER NOT NULL,
                history_segment TEXT NOT NULL,
                history REAL NOT NULL,
                mens INTEGER NOT NULL,
                womens INTEGER NOT NULL,
                zip_code TEXT NOT NULL,
                newbie INTEGER NOT NULL,
                channel TEXT NOT NULL,
                segment TEXT NOT NULL,
                visit INTEGER NOT NULL,
                conversion INTEGER NOT NULL,
                spend REAL NOT NULL
            )"""
        )
        db.executemany(
            "INSERT INTO raw_hillstrom_experiments VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    r["source_row_id"], r["recency"], r["history_segment"], r["history"],
                    r["mens"], r["womens"], r["zip_code"], r["newbie"], r["channel"],
                    r["segment"], r["visit"], r["conversion"], r["spend"],
                )
                for r in hillstrom
            ],
        )

        db.execute(
            """CREATE TABLE raw_ipinyou_auctions (
                split TEXT NOT NULL,
                source_row_id INTEGER NOT NULL,
                click INTEGER NOT NULL,
                market_price INTEGER NOT NULL,
                pctr REAL NOT NULL,
                exchange TEXT NOT NULL,
                PRIMARY KEY (split, source_row_id)
            )"""
        )
        db.executemany(
            "INSERT INTO raw_ipinyou_auctions VALUES (?,?,?,?,?,?)",
            [
                (r["split"], r["source_row_id"], r["click"], r["market_price"], r["pctr"], r["exchange"])
                for r in (ipinyou_train + ipinyou_test)
            ],
        )

        db.execute(f"CREATE VIEW stg_ad_events AS {stg_sql}")
        db.execute(f"CREATE TABLE int_campaign_feature_metrics AS {int_sql}")
        db.execute(f"CREATE TABLE mart_product_experiment_kpis AS {mart_sql}")
        db.commit()

        qa_summary = run_dbt_qa_tests(db, HERE / "models" / "schema.yml")
        if qa_summary["failed"] != 0:
            raise AssertionError(f"dbt QA gate failed: {qa_summary}")

        # Export gold mart table to CSV
        cur = db.execute("SELECT * FROM mart_product_experiment_kpis ORDER BY source_stream, cohort_arm, channel_group, segment_bucket")
        mart_cols = [d[0] for d in cur.description]
        mart_rows = cur.fetchall()
        with (outputs_dir / "mart_product_experiment_kpis.csv").open("w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(mart_cols)
            writer.writerows(mart_rows)

        stream_counts = dict(db.execute("SELECT source_stream, COUNT(*) FROM stg_ad_events GROUP BY source_stream").fetchall())
        int_rows_count = db.execute("SELECT COUNT(*) FROM int_campaign_feature_metrics").fetchone()[0]
        mart_rows_count = len(mart_rows)

    # 1. Frequentist randomized experiment testing (Hillstrom 64,000 rows)
    by_arm = {arm: [r for r in hillstrom if r["segment"] == arm] for arm in ("No E-Mail", "Mens E-Mail", "Womens E-Mail")}
    control = by_arm["No E-Mail"]
    any_email = by_arm["Mens E-Mail"] + by_arm["Womens E-Mail"]
    srm = chi_square_srm([len(by_arm["No E-Mail"]), len(by_arm["Mens E-Mail"]), len(by_arm["Womens E-Mail"])])

    contrasts_list = [
        ("Mens E-Mail vs No E-Mail", by_arm["Mens E-Mail"], control),
        ("Womens E-Mail vs No E-Mail", by_arm["Womens E-Mail"], control),
        ("Combined E-Mail vs No E-Mail", any_email, control),
    ]
    hypothesis_tests: list[dict[str, Any]] = []
    conv_p_vals: list[float] = []
    visit_p_vals: list[float] = []
    for label, treat, ctrl in contrasts_list:
        conv_res = difference_of_proportions(
            sum(r["conversion"] for r in treat), len(treat),
            sum(r["conversion"] for r in ctrl), len(ctrl),
        )
        visit_res = difference_of_proportions(
            sum(r["visit"] for r in treat), len(treat),
            sum(r["visit"] for r in ctrl), len(ctrl),
        )
        spend_res = welch_t_test([r["spend"] for r in treat], [r["spend"] for r in ctrl])
        conv_p_vals.append(conv_res["two_sided_p_value"])
        visit_p_vals.append(visit_res["two_sided_p_value"])
        hypothesis_tests.append({
            "contrast": label,
            "treatment_n": len(treat),
            "control_n": len(ctrl),
            "conversion": conv_res,
            "visit": visit_res,
            "spend_per_assigned": spend_res,
        })

    for row, cp, vp in zip(hypothesis_tests, holm_bonferroni(conv_p_vals), holm_bonferroni(visit_p_vals)):
        row["conversion"]["holm_adjusted_p_value"] = cp
        row["visit"]["holm_adjusted_p_value"] = vp

    # 2. OLS Regression Impact Analysis (Hillstrom spend, n=64,000)
    ols_features = [
        "intercept", "is_mens_email", "is_womens_email", "recency",
        "log_history", "is_newbie", "mens_affinity", "womens_affinity",
        "zip_urban", "zip_suburban",
    ]
    X_hill_ols = [
        [
            1.0,
            1.0 if r["segment"] == "Mens E-Mail" else 0.0,
            1.0 if r["segment"] == "Womens E-Mail" else 0.0,
            float(r["recency"]),
            math.log1p(r["history"]),
            float(r["newbie"]),
            float(r["mens"]),
            float(r["womens"]),
            1.0 if r["zip_code"] == "Urban" else 0.0,
            1.0 if r["zip_code"] in ("Surburban", "Suburban") else 0.0,
        ]
        for r in hillstrom
    ]
    y_spend = [r["spend"] for r in hillstrom]
    ols_spend_model = fit_ols_hc1(X_hill_ols, y_spend, ols_features)

    # 3. Multivariate Logistic Regression Impact Analysis
    # 3a. Hillstrom Visit propensity (n=64,000)
    logit_features = [
        "intercept", "is_mens_email", "is_womens_email", "recency",
        "log_history", "is_newbie", "mens_affinity", "womens_affinity",
    ]
    X_hill_logit = [row[:8] for row in X_hill_ols]
    y_visit = [r["visit"] for r in hillstrom]
    y_conv = [r["conversion"] for r in hillstrom]

    visit_logit_full = fit_logistic_irls(X_hill_logit, y_visit, logit_features)
    visit_logit = {k: v for k, v in visit_logit_full.items() if k != "beta"}

    conv_logit_full = fit_logistic_irls(X_hill_logit, y_conv, logit_features)
    conv_logit = {k: v for k, v in conv_logit_full.items() if k != "beta"}

    # 3b. iPinYou RTB Click Logistic Calibration (fit on TRAIN=100k, evaluate on TEST=100k)
    def _logit_pctr(p: float) -> float:
        p = min(max(p, 1e-6), 1.0 - 1e-6)
        return math.log(p / (1.0 - p))

    rtb_features = ["intercept", "logit_pctr", "log1p_market_price"]
    X_rtb_train = [[1.0, _logit_pctr(r["pctr"]), math.log1p(r["market_price"])] for r in ipinyou_train]
    y_rtb_train = [r["click"] for r in ipinyou_train]
    rtb_logit_full = fit_logistic_irls(X_rtb_train, y_rtb_train, rtb_features)
    rtb_beta = rtb_logit_full["beta"]

    X_rtb_test = [[1.0, _logit_pctr(r["pctr"]), math.log1p(r["market_price"])] for r in ipinyou_test]
    y_rtb_test = [r["click"] for r in ipinyou_test]
    raw_test_probs = [r["pctr"] for r in ipinyou_test]
    cal_test_probs = [_sigmoid(sum(rtb_beta[j] * row[j] for j in range(len(rtb_features)))) for row in X_rtb_test]

    raw_eval = evaluate_binary_predictions(y_rtb_test, raw_test_probs)
    cal_eval = evaluate_binary_predictions(y_rtb_test, cal_test_probs)
    ece_reduction_pct = (1.0 - cal_eval["ece_10_bins"] / raw_eval["ece_10_bins"]) * 100.0 if raw_eval["ece_10_bins"] > 0 else 0.0
    logloss_reduction_pct = (1.0 - cal_eval["log_loss"] / raw_eval["log_loss"]) * 100.0 if raw_eval["log_loss"] > 0 else 0.0

    summary = {
        "module": "dbt_adtech_product_experimentation",
        "warehouse_compatibility": ["snowflake", "databricks", "bigquery", "sqlite"],
        "datasets": [
            {
                "key": "hillstrom",
                "name": provenance["hillstrom"]["name"],
                "url": provenance["hillstrom"]["url"],
                "sha256": provenance["hillstrom"]["sha256"],
                "rows": len(hillstrom),
            },
            {
                "key": "ipinyou_train",
                "name": provenance["ipinyou_train"]["name"],
                "url": provenance["ipinyou_train"]["url"],
                "sha256": provenance["ipinyou_train"]["sha256"],
                "rows": len(ipinyou_train),
            },
            {
                "key": "ipinyou_test",
                "name": provenance["ipinyou_test"]["name"],
                "url": provenance["ipinyou_test"]["url"],
                "sha256": provenance["ipinyou_test"]["sha256"],
                "rows": len(ipinyou_test),
            },
        ],
        "dbt_pipeline_metrics": {
            "total_staged_events": sum(stream_counts.values()),
            "stream_row_counts": stream_counts,
            "intermediate_cohorts": int_rows_count,
            "gold_mart_cohorts": mart_rows_count,
            "macros_compiled": sorted(macros.keys()),
        },
        "dbt_qa_summary": qa_summary,
        "experiment_hypothesis_testing": {
            "sample_ratio_mismatch": srm,
            "contrasts": hypothesis_tests,
        },
        "ols_regression_spend_impact": ols_spend_model,
        "logistic_regression_impact": {
            "campaign_visit_propensity": visit_logit,
            "campaign_conversion_propensity": conv_logit,
            "rtb_click_calibration_holdout": {
                "train_rows": len(ipinyou_train),
                "test_rows": len(ipinyou_test),
                "coefficients": rtb_logit_full["coefficients"],
                "test_raw_pctr_metrics": raw_eval,
                "test_calibrated_logistic_metrics": cal_eval,
                "test_ece_reduction_pct": round(ece_reduction_pct, 4),
                "test_log_loss_reduction_pct": round(logloss_reduction_pct, 4),
            },
        },
    }

    (outputs_dir / "validation_summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


if __name__ == "__main__":
    out = run_pipeline()
    print(json.dumps({
        "total_staged_events": out["dbt_pipeline_metrics"]["total_staged_events"],
        "gold_mart_cohorts": out["dbt_pipeline_metrics"]["gold_mart_cohorts"],
        "qa_passed": f"{out['dbt_qa_summary']['passed']}/{out['dbt_qa_summary']['total_tests']}",
        "pass_rate_pct": out["dbt_qa_summary"]["pass_rate_pct"],
        "mens_email_conversion_lift_pp": out["experiment_hypothesis_testing"]["contrasts"][0]["conversion"]["absolute_lift_pp"],
        "mens_email_visit_lift_pp": out["experiment_hypothesis_testing"]["contrasts"][0]["visit"]["absolute_lift_pp"],
        "ols_mens_email_spend_beta": out["ols_regression_spend_impact"]["coefficients"]["is_mens_email"]["estimate"],
        "rtb_test_ece_reduction_pct": out["logistic_regression_impact"]["rtb_click_calibration_holdout"]["test_ece_reduction_pct"],
        "rtb_test_auc_roc": out["logistic_regression_impact"]["rtb_click_calibration_holdout"]["test_calibrated_logistic_metrics"]["auc_roc"],
    }, indent=2))
