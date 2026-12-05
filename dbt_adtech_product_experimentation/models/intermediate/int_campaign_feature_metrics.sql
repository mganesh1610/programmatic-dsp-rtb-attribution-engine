{{ config(materialized='table') }}

WITH staged AS (
    SELECT *
    FROM {{ ref('stg_ad_events') }}
),

aggregated AS (
    SELECT
        source_stream || '|' || cohort_arm || '|' || channel_group || '|' || segment_bucket AS cohort_key,
        source_stream,
        cohort_arm,
        channel_group,
        segment_bucket,
        COUNT(*) AS event_count,
        SUM(engagement_flag) AS engagement_count,
        SUM(conversion_flag) AS conversion_count,
        ROUND(SUM(revenue_usd), 2) AS total_revenue_usd,
        ROUND(SUM(media_cost_units), 2) AS total_media_cost_units,
        {{ safe_divide('SUM(engagement_flag)', 'COUNT(*)') }} AS engagement_rate,
        {{ safe_divide('SUM(conversion_flag)', 'COUNT(*)') }} AS conversion_rate,
        {{ safe_divide('SUM(revenue_usd)', 'COUNT(*)') }} AS revenue_per_event_usd,
        {{ safe_divide('SUM(media_cost_units)', 'COUNT(*)') }} AS avg_media_cost_units,
        COALESCE(AVG(predicted_ctr), 0.0) AS mean_predicted_ctr,
        COALESCE(AVG(baseline_recency_months), 0.0) AS avg_recency_months,
        COALESCE(AVG(baseline_history_usd), 0.0) AS avg_history_usd,
        COALESCE(AVG(is_new_user), 0.0) AS new_user_share
    FROM staged
    GROUP BY
        source_stream,
        cohort_arm,
        channel_group,
        segment_bucket
)

SELECT * FROM aggregated
