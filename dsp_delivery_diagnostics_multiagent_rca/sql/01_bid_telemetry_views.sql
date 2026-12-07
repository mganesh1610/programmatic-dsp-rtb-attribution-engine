-- =============================================================================
-- Programmatic DSP Bid-Event Telemetry & Delivery-Health Diagnostic Views
-- ANSI / SQLite-compatible SQL using CTEs and causal window functions
-- =============================================================================

DROP VIEW IF EXISTS v_exchange_train_baselines;
DROP VIEW IF EXISTS v_exchange_delivery_health_drift;
DROP VIEW IF EXISTS v_flight_delivery_diagnostics;
DROP VIEW IF EXISTS v_benchmark_rca_evidence;
DROP VIEW IF EXISTS v_live_test_rca_evidence;
DROP VIEW IF EXISTS v_campaign_experiment_arm_summary;

-- 1. Strictly TRAIN-only per-exchange baseline distributions (zero holdout leakage)
CREATE VIEW v_exchange_train_baselines AS
WITH raw_train_stats AS (
    SELECT
        exchange,
        COUNT(*) AS train_requests,
        AVG(market_price) AS train_mean_price,
        SQRT(MAX(0.0, AVG(market_price * market_price) - AVG(market_price) * AVG(market_price))) AS train_std_price,
        AVG(pctr) AS train_mean_pctr,
        AVG(click) AS train_realized_ctr,
        SUM(click) AS train_clicks
    FROM raw_rtb_auctions
    WHERE split = 'train'
    GROUP BY exchange
),
flight_train_stats AS (
    SELECT
        exchange,
        COUNT(*) AS train_flights_400,
        AVG(spend) AS base_flight_spend_mean,
        SQRT(MAX(0.0, AVG(spend * spend) - AVG(spend) * AVG(spend))) + 1e-6 AS base_flight_spend_std,
        AVG(win_rate) AS base_win_rate_mean,
        SQRT(MAX(0.0, AVG(win_rate * win_rate) - AVG(win_rate) * AVG(win_rate))) + 1e-6 AS base_win_rate_std,
        AVG(mean_price) AS base_flight_price_mean,
        SQRT(MAX(0.0, AVG(mean_price * mean_price) - AVG(mean_price) * AVG(mean_price))) + 1e-6 AS base_flight_price_std,
        AVG(mean_pctr) AS base_flight_pctr_mean,
        SQRT(MAX(0.0, AVG(mean_pctr * mean_pctr) - AVG(mean_pctr) * AVG(mean_pctr))) + 1e-6 AS base_flight_pctr_std,
        AVG(floor_blocked_rate) AS base_floor_blocked_mean
    FROM live_flight_telemetry
    WHERE split = 'train'
    GROUP BY exchange
)
SELECT
    r.exchange,
    r.train_requests,
    r.train_mean_price,
    r.train_std_price,
    r.train_mean_pctr,
    r.train_realized_ctr,
    r.train_clicks,
    f.train_flights_400,
    f.base_flight_spend_mean,
    f.base_flight_spend_std,
    f.base_win_rate_mean,
    f.base_win_rate_std,
    f.base_flight_price_mean,
    f.base_flight_price_std,
    f.base_flight_pctr_mean,
    f.base_flight_pctr_std,
    f.base_floor_blocked_mean
FROM raw_train_stats r
INNER JOIN flight_train_stats f
    ON r.exchange = f.exchange;

-- 2. Exchange-level delivery health drift comparing TRAIN vs TEST holdout logs
CREATE VIEW v_exchange_delivery_health_drift AS
WITH by_split AS (
    SELECT
        split,
        exchange,
        COUNT(*) AS bid_requests,
        AVG(market_price) AS avg_clearing_price,
        AVG(pctr) AS avg_pctr,
        AVG(click) AS realized_ctr,
        SUM(click) AS total_clicks,
        CASE WHEN AVG(pctr) > 0 THEN AVG(click) / AVG(pctr) ELSE 0.0 END AS ctr_to_pctr_calibration
    FROM raw_rtb_auctions
    GROUP BY split, exchange
),
flight_by_split AS (
    SELECT
        split,
        exchange,
        AVG(win_rate) AS avg_win_rate,
        AVG(spend) AS avg_flight_spend,
        AVG(floor_blocked_rate) AS avg_floor_blocked_rate
    FROM live_flight_telemetry
    GROUP BY split, exchange
)
SELECT
    tr.exchange,
    tr.bid_requests AS train_requests,
    te.bid_requests AS test_requests,
    ROUND(tr.avg_clearing_price, 4) AS train_avg_price,
    ROUND(te.avg_clearing_price, 4) AS test_avg_price,
    ROUND(100.0 * (te.avg_clearing_price - tr.avg_clearing_price) / tr.avg_clearing_price, 2) AS price_inflation_pct,
    ROUND(tr.avg_pctr, 6) AS train_avg_pctr,
    ROUND(te.avg_pctr, 6) AS test_avg_pctr,
    ROUND(100.0 * (te.avg_pctr - tr.avg_pctr) / tr.avg_pctr, 2) AS pctr_drift_pct,
    ROUND(tr.realized_ctr, 6) AS train_realized_ctr,
    ROUND(te.realized_ctr, 6) AS test_realized_ctr,
    ROUND(100.0 * (te.realized_ctr - tr.realized_ctr) / tr.realized_ctr, 2) AS realized_ctr_drift_pct,
    ROUND(te.ctr_to_pctr_calibration, 4) AS test_ctr_calibration_ratio,
    ROUND(ftr.avg_win_rate, 4) AS train_avg_win_rate,
    ROUND(fte.avg_win_rate, 4) AS test_avg_win_rate,
    ROUND(100.0 * (fte.avg_win_rate - ftr.avg_win_rate) / ftr.avg_win_rate, 2) AS win_rate_change_pct,
    ROUND(fte.avg_floor_blocked_rate, 4) AS test_floor_blocked_rate,
    CASE
        WHEN (te.avg_pctr - tr.avg_pctr) / tr.avg_pctr < -0.15
             AND (te.avg_clearing_price - tr.avg_clearing_price) / tr.avg_clearing_price > 0.08
            THEN 'PCTR_DEFLATION_AND_PRICE_INFLATION'
        WHEN (te.avg_clearing_price - tr.avg_clearing_price) / tr.avg_clearing_price > 0.08
            THEN 'CLEARING_PRICE_INFLATION'
        WHEN (te.realized_ctr - tr.realized_ctr) / tr.realized_ctr < -0.20
            THEN 'REALIZED_CTR_DECAY'
        ELSE 'STABLE'
    END AS primary_exchange_regime_shift
FROM by_split tr
INNER JOIN by_split te
    ON tr.exchange = te.exchange
    AND tr.split = 'train'
    AND te.split = 'test'
INNER JOIN flight_by_split ftr
    ON tr.exchange = ftr.exchange AND ftr.split = 'train'
INNER JOIN flight_by_split fte
    ON te.exchange = fte.exchange AND fte.split = 'test';

-- 3. Causal lagged flight-level SQL telemetry view for ML delivery-shortfall prediction
--    Every lag feature uses strictly prior completed flights (t-1, t-2, t-3) on the same exchange.
CREATE VIEW v_flight_delivery_diagnostics AS
WITH lagged AS (
    SELECT
        flight_id,
        split,
        exchange,
        flight_seq,
        requests,
        full_spend,
        full_win_rate,
        full_price_mean,
        full_pctr_mean,
        full_floor_supp,
        full_clicks,
        shortfall_label,
        LAG(full_spend, 1) OVER (PARTITION BY split, exchange ORDER BY flight_seq) AS lag1_spend,
        LAG(full_win_rate, 1) OVER (PARTITION BY split, exchange ORDER BY flight_seq) AS lag1_win_rate,
        LAG(full_price_mean, 1) OVER (PARTITION BY split, exchange ORDER BY flight_seq) AS lag1_price_mean,
        LAG(full_pctr_mean, 1) OVER (PARTITION BY split, exchange ORDER BY flight_seq) AS lag1_pctr_mean,
        LAG(full_floor_supp, 1) OVER (PARTITION BY split, exchange ORDER BY flight_seq) AS lag1_floor_supp,
        LAG(full_spend, 3) OVER (PARTITION BY split, exchange ORDER BY flight_seq) AS lag3_spend,
        LAG(full_price_mean, 3) OVER (PARTITION BY split, exchange ORDER BY flight_seq) AS lag3_price_mean,
        AVG(full_spend) OVER (
            PARTITION BY split, exchange ORDER BY flight_seq
            ROWS BETWEEN 3 PRECEDING AND 1 PRECEDING
        ) AS roll3_spend,
        AVG(full_win_rate) OVER (
            PARTITION BY split, exchange ORDER BY flight_seq
            ROWS BETWEEN 3 PRECEDING AND 1 PRECEDING
        ) AS roll3_win_rate,
        AVG(full_price_mean) OVER (
            PARTITION BY split, exchange ORDER BY flight_seq
            ROWS BETWEEN 3 PRECEDING AND 1 PRECEDING
        ) AS roll3_price_mean,
        AVG(full_pctr_mean) OVER (
            PARTITION BY split, exchange ORDER BY flight_seq
            ROWS BETWEEN 3 PRECEDING AND 1 PRECEDING
        ) AS roll3_pctr_mean,
        AVG(full_floor_supp) OVER (
            PARTITION BY split, exchange ORDER BY flight_seq
            ROWS BETWEEN 3 PRECEDING AND 1 PRECEDING
        ) AS roll3_floor_supp,
        COUNT(*) OVER (
            PARTITION BY split, exchange ORDER BY flight_seq
            ROWS BETWEEN 3 PRECEDING AND 1 PRECEDING
        ) AS prior_flight_count
    FROM ml_flight_windows
)
SELECT
    l.*,
    (l.lag1_spend - l.lag3_spend) AS spend_trend_3,
    (l.lag1_price_mean - l.lag3_price_mean) AS price_trend_3,
    CASE WHEN l.full_win_rate < 0.40 THEN 1 ELSE 0 END AS win_rate_collapse_flag,
    CASE WHEN l.shortfall_label = 1 THEN 1 ELSE 0 END AS pacing_underdelivery_flag,
    CASE WHEN l.full_floor_supp > 0.60 THEN 1 ELSE 0 END AS bid_floor_suppression_flag,
    CASE WHEN l.full_pctr_mean < b.train_mean_pctr * 0.75 THEN 1 ELSE 0 END AS pctr_deflation_flag
FROM lagged l
INNER JOIN v_exchange_train_baselines b
    ON l.exchange = b.exchange
WHERE l.prior_flight_count = 3;

-- 4. Shared SQL diagnostic evidence view for BOTH Fixed Threshold-Rule Baseline
--    and LangGraph 3-Agent Multi-Agent RCA Workflow (labeled fault benchmark)
CREATE VIEW v_benchmark_rca_evidence AS
SELECT
    t.flight_id,
    t.split,
    t.exchange,
    t.flight_seq,
    t.requests,
    t.spend,
    t.budget_cap,
    t.pacing_ratio,
    t.budget_util,
    t.win_rate,
    t.floor_blocked_rate,
    t.budget_blocked_rate,
    t.mean_price,
    t.p75_price,
    t.mean_pctr,
    t.mean_bid,
    t.bid_to_price_ratio,
    t.obs_bid_ratio,
    t.won_clicks,
    t.won_expected_clicks,
    t.ctr_to_pctr_ratio,
    t.true_fault_label,
    -- Exchange-normalized telemetry deltas strictly against TRAIN baselines
    (t.mean_price - b.base_flight_price_mean) / b.base_flight_price_std AS price_zscore_vs_ex,
    t.mean_price / b.base_flight_price_mean AS price_ratio_vs_ex,
    t.mean_pctr / b.base_flight_pctr_mean AS pctr_ratio_vs_ex,
    (t.win_rate - b.base_win_rate_mean) / b.base_win_rate_std AS win_rate_zscore_vs_ex,
    t.spend / b.base_flight_spend_mean AS spend_ratio_vs_ex,
    b.base_flight_price_mean AS ex_train_price_mean,
    b.base_flight_pctr_mean AS ex_train_pctr_mean,
    b.base_flight_spend_mean AS ex_train_spend_mean,
    b.base_win_rate_mean AS ex_train_win_rate_mean
FROM benchmark_flight_telemetry t
INNER JOIN v_exchange_train_baselines b
    ON t.exchange = b.exchange;

-- 5. Unperturbed live holdout telemetry evidence view (real test flights)
CREATE VIEW v_live_test_rca_evidence AS
SELECT
    t.flight_id,
    t.split,
    t.exchange,
    t.flight_seq,
    t.requests,
    t.spend,
    t.budget_cap,
    t.pacing_ratio,
    t.budget_util,
    t.win_rate,
    t.floor_blocked_rate,
    t.budget_blocked_rate,
    t.mean_price,
    t.p75_price,
    t.mean_pctr,
    t.mean_bid,
    t.bid_to_price_ratio,
    t.obs_bid_ratio,
    t.won_clicks,
    t.won_expected_clicks,
    t.ctr_to_pctr_ratio,
    (t.mean_price - b.base_flight_price_mean) / b.base_flight_price_std AS price_zscore_vs_ex,
    t.mean_price / b.base_flight_price_mean AS price_ratio_vs_ex,
    t.mean_pctr / b.base_flight_pctr_mean AS pctr_ratio_vs_ex,
    (t.win_rate - b.base_win_rate_mean) / b.base_win_rate_std AS win_rate_zscore_vs_ex,
    t.spend / b.base_flight_spend_mean AS spend_ratio_vs_ex,
    b.base_flight_price_mean AS ex_train_price_mean,
    b.base_flight_pctr_mean AS ex_train_pctr_mean,
    b.base_flight_spend_mean AS ex_train_spend_mean,
    b.base_win_rate_mean AS ex_train_win_rate_mean
FROM live_flight_telemetry t
INNER JOIN v_exchange_train_baselines b
    ON t.exchange = b.exchange
WHERE t.split = 'test';

-- 6. Campaign experiment arm & spend-tier SQL reconciliation view (Hillstrom 64,000 rows)
CREATE VIEW v_campaign_experiment_arm_summary AS
SELECT
    segment,
    channel,
    CASE
        WHEN history >= 350.0 THEN 'High_Spend_350plus'
        WHEN history >= 100.0 THEN 'Mid_Spend_100_349'
        ELSE 'Low_Spend_Under100'
    END AS spend_tier,
    newbie,
    COUNT(*) AS assigned_customers,
    SUM(visit) AS visits,
    AVG(visit) AS visit_rate,
    SUM(conversion) AS conversions,
    AVG(conversion) AS conversion_rate,
    SUM(spend) AS total_spend,
    AVG(spend) AS spend_per_customer
FROM raw_campaign_experiment
GROUP BY segment, channel, spend_tier, newbie;
