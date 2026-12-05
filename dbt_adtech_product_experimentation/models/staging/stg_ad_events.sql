{{ config(materialized='view') }}

WITH campaign_experiment_events AS (
    SELECT
        'exp_' || CAST(source_row_id AS TEXT) AS event_id,
        'campaign_experiment' AS source_stream,
        segment AS cohort_arm,
        channel AS channel_group,
        history_segment AS segment_bucket,
        zip_code AS geo_or_exchange,
        {{ binary_flag('visit') }} AS engagement_flag,
        {{ binary_flag('conversion') }} AS conversion_flag,
        CAST(spend AS REAL) AS revenue_usd,
        0.0 AS media_cost_units,
        CAST(NULL AS REAL) AS predicted_ctr,
        CAST(recency AS REAL) AS baseline_recency_months,
        CAST(history AS REAL) AS baseline_history_usd,
        CAST(newbie AS INTEGER) AS is_new_user
    FROM {{ source('adtech_raw', 'raw_hillstrom_experiments') }}
),

rtb_auction_events AS (
    SELECT
        'rtb_' || split || '_' || CAST(source_row_id AS TEXT) AS event_id,
        'rtb_auction' AS source_stream,
        CASE
            WHEN split = 'train' THEN 'rtb_train_auction'
            ELSE 'rtb_test_auction'
        END AS cohort_arm,
        'exch_' || exchange AS channel_group,
        CASE
            WHEN pctr >= 0.0020 THEN 'high_propensity'
            WHEN pctr >= 0.0005 THEN 'mid_propensity'
            ELSE 'low_propensity'
        END AS segment_bucket,
        exchange AS geo_or_exchange,
        {{ binary_flag('click') }} AS engagement_flag,
        {{ binary_flag('click') }} AS conversion_flag,
        0.0 AS revenue_usd,
        CAST(market_price AS REAL) AS media_cost_units,
        CAST(pctr AS REAL) AS predicted_ctr,
        CAST(NULL AS REAL) AS baseline_recency_months,
        CAST(NULL AS REAL) AS baseline_history_usd,
        CAST(NULL AS INTEGER) AS is_new_user
    FROM {{ source('adtech_raw', 'raw_ipinyou_auctions') }}
)

SELECT * FROM campaign_experiment_events
UNION ALL
SELECT * FROM rtb_auction_events
