#!/usr/bin/env python3
"""pCTR calibration and Monte Carlo budget-pacing simulation on public auction logs.

Standard library only. Reuses the pinned, hash-checked iPinYou advertiser 1458
sample from ``public_replay`` (100,000 TRAIN + 100,000 TEST requests).

Stage 1 - Ranking-signal calibration
    Platt recalibration  logit(p_cal) = a + b * logit(pCTR), fit on TRAIN only by
    Newton-Raphson, evaluated on TEST with log loss, Brier score, expected
    calibration error (ECE, 10 equal-frequency bins), rank AUC and top-decile lift.

Stage 2 - Stochastic delivery simulation
    TEST requests are split into 24 contiguous request-order slots (the sample has
    no timestamps, so a slot is a traffic-order proxy, not a clock hour). Each
    simulated day draws a day-level lognormal traffic shock and Poisson arrival
    counts per slot, then bootstraps requests from that slot. Three policies share
    the same seeded days and daily budget: greedy (no pacing), probabilistic
    throttling and a multiplicative bid-multiplier feedback controller.
"""
import argparse
import csv
import json
import math
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "public_replay"))
import auction_diagnostics as replay_mod  # noqa: E402

SLOTS = 24
GRID_BIDS = (10, 20, 30, 50, 70, 90, 120, 150, 200, 300)
EPS = 1e-6


# ---------------------------------------------------------------- calibration
def logit(p):
    p = min(max(p, EPS), 1 - EPS)
    return math.log(p / (1 - p))


def sigmoid(z):
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    e = math.exp(z)
    return e / (1.0 + e)


def fit_platt(pairs, iterations=50):
    """Fit logit(p_cal) = a + b*logit(p) by Newton-Raphson on (click, pctr) pairs."""
    a, b = 0.0, 1.0
    xs = [(c, logit(p)) for c, p in pairs]
    for _ in range(iterations):
        ga = gb = haa = hab = hbb = 0.0
        for c, x in xs:
            q = sigmoid(a + b * x)
            r = c - q
            w = q * (1 - q)
            ga += r
            gb += r * x
            haa += w
            hab += w * x
            hbb += w * x * x
        det = haa * hbb - hab * hab
        if abs(det) < 1e-12:
            break
        da = (hbb * ga - hab * gb) / det
        db = (haa * gb - hab * ga) / det
        a += da
        b += db
        if abs(da) < 1e-10 and abs(db) < 1e-10:
            break
    return a, b


def calibrate(p, a, b):
    return sigmoid(a + b * logit(p))


def log_loss(clicks, probs):
    total = 0.0
    for c, p in zip(clicks, probs):
        p = min(max(p, EPS), 1 - EPS)
        total -= c * math.log(p) + (1 - c) * math.log(1 - p)
    return total / len(clicks)


def brier(clicks, probs):
    return sum((p - c) ** 2 for c, p in zip(clicks, probs)) / len(clicks)


def ece(clicks, probs, bins=10):
    order = sorted(range(len(probs)), key=lambda i: probs[i])
    n = len(order)
    total = 0.0
    for k in range(bins):
        idx = order[k * n // bins:(k + 1) * n // bins]
        if not idx:
            continue
        mean_p = sum(probs[i] for i in idx) / len(idx)
        mean_c = sum(clicks[i] for i in idx) / len(idx)
        total += len(idx) / n * abs(mean_p - mean_c)
    return total


def auc(clicks, scores):
    """Mann-Whitney rank AUC with average ranks for ties."""
    order = sorted(range(len(scores)), key=lambda i: scores[i])
    ranks = [0.0] * len(scores)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and scores[order[j + 1]] == scores[order[i]]:
            j += 1
        avg = (i + j) / 2 + 1
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    pos = sum(clicks)
    neg = len(clicks) - pos
    if pos == 0 or neg == 0:
        raise ValueError("AUC needs both classes")
    rank_sum = sum(r for r, c in zip(ranks, clicks) if c == 1)
    return (rank_sum - pos * (pos + 1) / 2) / (pos * neg)


def top_decile_lift(clicks, scores):
    order = sorted(range(len(scores)), key=lambda i: -scores[i])
    top = order[: len(order) // 10]
    base = sum(clicks) / len(clicks)
    return (sum(clicks[i] for i in top) / len(top)) / base


# ---------------------------------------------------------------- simulation
def poisson(rng, lam):
    """Knuth for small lambda, normal approximation (continuity-corrected) otherwise."""
    if lam <= 0:
        return 0
    if lam < 30:
        limit, k, p = math.exp(-lam), 0, 1.0
        while True:
            p *= rng.random()
            if p <= limit:
                return k
            k += 1
    return max(0, int(round(rng.gauss(lam, math.sqrt(lam)))))


def build_slots(rows, slots=SLOTS):
    n = len(rows)
    return [rows[s * n // slots:(s + 1) * n // slots] for s in range(slots)]


def draw_day(rng, slot_rows, scale, shock_sigma):
    shock = math.exp(rng.gauss(-shock_sigma ** 2 / 2, shock_sigma))
    return [[rng.choice(pool) for _ in range(poisson(rng, len(pool) * scale * shock))]
            for pool in slot_rows], shock


def run_policy(day, policy, base_bid, mean_ctr, budget, gain=0.6):
    """Replay one simulated day. Rows are (click, price, pctr_cal). Strict second-price win."""
    spend = clicks = wins = 0
    plan_per_slot = budget / len(day)
    multiplier, throttle = 1.0, 1.0
    exhausted_slot = None
    cumulative_error = 0.0
    rng = random.Random(len(day[0]) * 7919 + sum(len(s) for s in day))
    for s, requests in enumerate(day):
        slot_spend = 0
        for click, price, pctr in requests:
            if policy == "throttle" and rng.random() > throttle:
                continue
            bid = min(300.0, base_bid * (pctr / mean_ctr) * (multiplier if policy == "feedback" else 1.0))
            if bid > price and spend + price <= budget:
                spend += price
                slot_spend += price
                wins += 1
                clicks += click
        if exhausted_slot is None and spend >= 0.98 * budget:
            exhausted_slot = s + 1
        planned_cum = plan_per_slot * (s + 1)
        cumulative_error += ((spend - planned_cum) / budget) ** 2
        if policy == "throttle":
            # Participation probability tracks the remaining plan; floor keeps exploration alive.
            remaining_slots = len(day) - s - 1
            if remaining_slots:
                target = (budget - spend) / remaining_slots
                throttle = max(0.05, min(1.0, throttle * (target / slot_spend if slot_spend else 1.5)))
        elif policy == "feedback":
            # Multiplicative bid adjustment toward the remaining per-slot plan.
            remaining_slots = len(day) - s - 1
            if remaining_slots:
                target = (budget - spend) / remaining_slots
                error = (target - slot_spend) / max(target, 1.0)
                multiplier = max(0.2, min(3.0, multiplier * math.exp(gain * max(-1.0, min(1.0, error)))))
    return {"spend": spend, "clicks": clicks, "wins": wins,
            "exhausted_slot": exhausted_slot,
            "pacing_rmse": math.sqrt(cumulative_error / len(day))}


def percentile(values, q):
    values = sorted(values)
    pos = (len(values) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    return values[lo] + (values[hi] - values[lo]) * (pos - lo)


POLICIES = ("greedy", "throttle", "feedback")


def summarize(rows, budget, early_slot):
    days = len(rows)
    clicks = [r["clicks"] for r in rows]
    spend = sum(r["spend"] for r in rows)
    early = sum(1 for r in rows if r["exhausted_slot"] is not None and r["exhausted_slot"] <= early_slot)
    return {
        "mean_clicks": sum(clicks) / days,
        "clicks_p05": percentile(clicks, 0.05),
        "clicks_p95": percentile(clicks, 0.95),
        "mean_budget_utilization": spend / (budget * days),
        "cpc_units": spend / sum(clicks) if sum(clicks) else None,
        "early_exhaustion_rate": early / days,
        "mean_pacing_rmse": sum(r["pacing_rmse"] for r in rows) / days,
    }


def daily_budget(rows, scale, share=0.25):
    return int(sum(r[1] for r in rows) * scale * share)


def select_bids(train_rows, mean_ctr, days, scale, shock_sigma, seed, early_slot=20):
    """Each policy picks its own base bid on TRAIN-only simulated days (max mean clicks)."""
    slot_rows = build_slots(train_rows)
    budget = daily_budget(train_rows, scale)
    rng = random.Random(seed)
    sim_days = [draw_day(rng, slot_rows, scale, shock_sigma)[0] for _ in range(days)]
    table, chosen = [], {}
    for policy in POLICIES:
        best = None
        for bid in GRID_BIDS:
            stats = summarize([run_policy(d, policy, bid, mean_ctr, budget) for d in sim_days], budget, early_slot)
            table.append({"policy": policy, "base_bid": bid, **stats})
            key = (stats["mean_clicks"], -bid)
            if best is None or key > best[0]:
                best = (key, bid)
        chosen[policy] = best[1]
    return chosen, table


def simulate(test_rows, bids, mean_ctr, days, scale, shock_sigma, seed, early_slot=20):
    slot_rows = build_slots(test_rows)
    budget = daily_budget(test_rows, scale)
    rng = random.Random(seed)
    outcomes = {p: [] for p in POLICIES}
    shocks = []
    for _ in range(days):
        day, shock = draw_day(rng, slot_rows, scale, shock_sigma)
        shocks.append(shock)
        for p in POLICIES:
            outcomes[p].append(run_policy(day, p, bids[p], mean_ctr, budget))
    return {"daily_budget_units": budget, "days": days, "slots": SLOTS, "scale": scale,
            "shock_sigma": shock_sigma, "seed": seed, "base_bids_selected_on_train": bids,
            "early_exhaustion_definition": f"spend >= 98% of budget by slot {early_slot} of {SLOTS}",
            "mean_requests_per_day": round(sum(len(s) for s in slot_rows) * scale, 1),
            "shock_p05": percentile(shocks, 0.05), "shock_p95": percentile(shocks, 0.95),
            "policies": {p: summarize(rows, budget, early_slot) for p, rows in outcomes.items()}}


# ---------------------------------------------------------------- pipeline
def load_samples(data_dir):
    data_dir.mkdir(parents=True, exist_ok=True)
    samples = {}
    for split in ("train", "test"):
        path = data_dir / f"{split}.txt"
        if not path.exists():
            import urllib.request
            urllib.request.urlretrieve(f"{replay_mod.BASE}/{split}.txt", path)
        import hashlib
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != replay_mod.EXPECTED_HASHES[split]:
            raise ValueError(f"Unexpected {split} hash {digest}")
        samples[split] = replay_mod.load_rows(path)
    return samples


def run(data_dir, output_dir, days, scale, shock_sigma, seed, train_days=15):
    output_dir.mkdir(parents=True, exist_ok=True)
    samples = load_samples(data_dir)
    train, test = samples["train"], samples["test"]
    a, b = fit_platt([(r[0], r[2]) for r in train])
    clicks = [r[0] for r in test]
    raw = [r[2] for r in test]
    cal = [calibrate(p, a, b) for p in raw]
    calibration = {
        "platt_intercept": a, "platt_slope": b,
        "test_observed_ctr": sum(clicks) / len(clicks),
        "test_mean_raw_pctr": sum(raw) / len(raw),
        "test_mean_calibrated_pctr": sum(cal) / len(cal),
        "raw": {"log_loss": log_loss(clicks, raw), "brier": brier(clicks, raw), "ece": ece(clicks, raw)},
        "calibrated": {"log_loss": log_loss(clicks, cal), "brier": brier(clicks, cal), "ece": ece(clicks, cal)},
        "auc": auc(clicks, raw),
        "top_decile_click_lift": top_decile_lift(clicks, raw),
    }
    calibration["ece_reduction_pct"] = (1 - calibration["calibrated"]["ece"] / calibration["raw"]["ece"]) * 100
    calibration["log_loss_reduction_pct"] = (1 - calibration["calibrated"]["log_loss"] / calibration["raw"]["log_loss"]) * 100

    train_ctr = sum(r[0] for r in train) / len(train)
    train_cal = [(r[0], r[1], calibrate(r[2], a, b)) for r in train]
    test_cal = [(r[0], r[1], c) for r, c in zip(test, cal)]
    bids, sweep = select_bids(train_cal, train_ctr, train_days, scale, shock_sigma, seed + 1)
    simulation = simulate(test_cal, bids, train_ctr, days, scale, shock_sigma, seed)
    g, f = simulation["policies"]["greedy"], simulation["policies"]["feedback"]
    simulation["feedback_vs_greedy"] = {
        "click_lift_pct": (f["mean_clicks"] / g["mean_clicks"] - 1) * 100,
        "cpc_change_pct": (f["cpc_units"] / g["cpc_units"] - 1) * 100,
        "early_exhaustion_rate_greedy": g["early_exhaustion_rate"],
        "early_exhaustion_rate_feedback": f["early_exhaustion_rate"],
        "pacing_rmse_reduction_pct": (1 - f["mean_pacing_rmse"] / g["mean_pacing_rmse"]) * 100,
    }
    with (output_dir / "train_bid_selection.csv").open("w", newline="") as stream:
        w = csv.DictWriter(stream, fieldnames=list(sweep[0]))
        w.writeheader()
        w.writerows(sweep)
    with (output_dir / "policy_comparison.csv").open("w", newline="") as stream:
        w = csv.writer(stream)
        keys = list(g)
        w.writerow(["policy", *keys])
        for name, vals in simulation["policies"].items():
            w.writerow([name, *[vals[k] for k in keys]])
    summary = {"dataset": "iPinYou advertiser 1458 sample (wnzhang/rtbcontrol)",
               "upstream_commit": replay_mod.UPSTREAM,
               "rows": {"train": len(train), "test": len(test)},
               "calibration": calibration, "simulation": simulation}
    (output_dir / "validation_summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))
    return summary


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", type=Path, default=HERE.parent / "public_replay" / "data")
    ap.add_argument("--output-dir", type=Path, default=HERE / "results")
    ap.add_argument("--days", type=int, default=300)
    ap.add_argument("--train-days", type=int, default=15)
    ap.add_argument("--scale", type=float, default=0.5)
    ap.add_argument("--shock-sigma", type=float, default=0.3)
    ap.add_argument("--seed", type=int, default=20261126)
    args = ap.parse_args()
    run(args.data_dir, args.output_dir, args.days, args.scale, args.shock_sigma, args.seed, args.train_days)
