-- =============================================================================
-- Parameterized SQL Evidence Queries for Multi-Agent RCA Tools & Parity Checks
-- =============================================================================

-- name: get_benchmark_flight_evidence
SELECT
    flight_id,
    split,
    exchange,
    flight_seq,
    requests,
    spend,
    budget_cap,
    pacing_ratio,
    budget_util,
    win_rate,
    floor_blocked_rate,
    budget_blocked_rate,
    mean_price,
    p75_price,
    mean_pctr,
    mean_bid,
    bid_to_price_ratio,
    obs_bid_ratio,
    won_clicks,
    won_expected_clicks,
    ctr_to_pctr_ratio,
    price_zscore_vs_ex,
    price_ratio_vs_ex,
    pctr_ratio_vs_ex,
    win_rate_zscore_vs_ex,
    spend_ratio_vs_ex,
    ex_train_price_mean,
    ex_train_pctr_mean,
    ex_train_spend_mean,
    ex_train_win_rate_mean
FROM v_benchmark_rca_evidence
WHERE flight_id = ?;

-- name: get_live_flight_evidence
SELECT
    flight_id,
    split,
    exchange,
    flight_seq,
    requests,
    spend,
    budget_cap,
    pacing_ratio,
    budget_util,
    win_rate,
    floor_blocked_rate,
    budget_blocked_rate,
    mean_price,
    p75_price,
    mean_pctr,
    mean_bid,
    bid_to_price_ratio,
    obs_bid_ratio,
    won_clicks,
    won_expected_clicks,
    ctr_to_pctr_ratio,
    price_zscore_vs_ex,
    price_ratio_vs_ex,
    pctr_ratio_vs_ex,
    win_rate_zscore_vs_ex,
    spend_ratio_vs_ex,
    ex_train_price_mean,
    ex_train_pctr_mean,
    ex_train_spend_mean,
    ex_train_win_rate_mean
FROM v_live_test_rca_evidence
WHERE flight_id = ?;

-- name: get_exchange_drift_summary
SELECT
    exchange,
    train_requests,
    test_requests,
    train_avg_price,
    test_avg_price,
    price_inflation_pct,
    train_avg_pctr,
    test_avg_pctr,
    pctr_drift_pct,
    train_realized_ctr,
    test_realized_ctr,
    realized_ctr_drift_pct,
    test_ctr_calibration_ratio,
    train_avg_win_rate,
    test_avg_win_rate,
    win_rate_change_pct,
    test_floor_blocked_rate,
    primary_exchange_regime_shift
FROM v_exchange_delivery_health_drift
ORDER BY exchange;

-- name: get_top_at_risk_live_flights
SELECT
    flight_id,
    exchange,
    flight_seq,
    spend,
    pacing_ratio,
    win_rate,
    floor_blocked_rate,
    mean_price,
    mean_pctr,
    price_ratio_vs_ex,
    pctr_ratio_vs_ex,
    ctr_to_pctr_ratio
FROM v_live_test_rca_evidence
ORDER BY spend_ratio_vs_ex ASC, win_rate ASC
LIMIT ?;
