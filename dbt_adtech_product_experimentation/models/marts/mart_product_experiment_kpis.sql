{{ config(materialized='table') }}

WITH cohort_metrics AS (
    SELECT *
    FROM {{ ref('int_campaign_feature_metrics') }}
),

control_baselines AS (
    SELECT
        source_stream,
        channel_group,
        segment_bucket,
        MAX(CASE WHEN cohort_arm IN ('No E-Mail', 'rtb_train_auction') THEN conversion_rate END) AS baseline_conversion_rate,
        MAX(CASE WHEN cohort_arm IN ('No E-Mail', 'rtb_train_auction') THEN engagement_rate END) AS baseline_engagement_rate
    FROM cohort_metrics
    GROUP BY
        source_stream,
        channel_group,
        segment_bucket
)

SELECT
    m.cohort_key AS experiment_kpi_key,
    m.source_stream,
    m.cohort_arm,
    m.channel_group,
    m.segment_bucket,
    m.event_count,
    m.engagement_count,
    m.conversion_count,
    m.total_revenue_usd,
    m.total_media_cost_units,
    m.engagement_rate,
    {{ rate_pct('m.engagement_count', 'm.event_count') }} AS engagement_rate_pct,
    m.conversion_rate,
    {{ rate_pct('m.conversion_count', 'm.event_count') }} AS conversion_rate_pct,
    m.revenue_per_event_usd,
    m.avg_media_cost_units,
    m.mean_predicted_ctr,
    COALESCE(b.baseline_conversion_rate, m.conversion_rate) AS baseline_conversion_rate,
    ROUND((m.conversion_rate - COALESCE(b.baseline_conversion_rate, m.conversion_rate)) * 100.0, 4) AS conversion_lift_pp,
    COALESCE(b.baseline_engagement_rate, m.engagement_rate) AS baseline_engagement_rate,
    ROUND((m.engagement_rate - COALESCE(b.baseline_engagement_rate, m.engagement_rate)) * 100.0, 4) AS engagement_lift_pp,
    {{ spend_efficiency_index('m.conversion_count * 1000.0', 'm.total_media_cost_units') }} AS click_cost_efficiency,
    CASE
        WHEN m.cohort_arm IN ('Mens E-Mail', 'Womens E-Mail', 'rtb_test_auction') THEN 1
        ELSE 0
    END AS is_treatment_arm
FROM cohort_metrics AS m
LEFT JOIN control_baselines AS b
    ON m.source_stream = b.source_stream
   AND m.channel_group = b.channel_group
   AND m.segment_bucket = b.segment_bucket
