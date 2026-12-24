{{ config(
    materialized='table',
    dist='channel_group',
    sort=['cohort_month_idx', 'channel_group']
) }}

WITH staged AS (
    SELECT * FROM {{ ref('stg_fintech_campaigns') }}
),

cohort_agg AS (
    SELECT
        cohort_month_idx,
        contact_month,
        channel_group,
        lifecycle_cohort_type,
        COUNT(*) AS reached_users,
        SUM(is_suppression_eligible) AS eligible_users,
        SUM(is_suppressed) AS suppressed_users,
        SUM(is_engaged) AS engaged_users,
        SUM(is_subscribed) AS subscribers,
        SUM(is_retained_active) AS retained_subscribers,
        SUM(is_early_churned) AS early_churned_subscribers,
        ROUND(SUM(acquisition_cost_usd), 2) AS total_acquisition_spend_usd,
        ROUND(SUM(projected_12m_ltv_usd), 2) AS total_12m_ltv_usd,
        ROUND(100.0 * SUM(is_engaged) / NULLIF(COUNT(*), 0), 2) AS engagement_rate_pct,
        ROUND(100.0 * SUM(is_subscribed) / NULLIF(COUNT(*), 0), 2) AS subscription_cvr_pct,
        ROUND(100.0 * SUM(is_subscribed) / NULLIF(SUM(is_engaged), 0), 2) AS engaged_to_sub_cvr_pct,
        ROUND(100.0 * SUM(is_retained_active) / NULLIF(SUM(is_subscribed), 0), 2) AS retention_rate_pct,
        ROUND(100.0 * SUM(is_early_churned) / NULLIF(SUM(is_subscribed), 0), 2) AS early_churn_rate_pct,
        ROUND(100.0 * SUM(is_suppressed) / NULLIF(COUNT(*), 0), 2) AS suppression_rate_pct,
        ROUND(SUM(acquisition_cost_usd) / NULLIF(SUM(is_subscribed), 0), 2) AS subscriber_cac_usd,
        ROUND(SUM(acquisition_cost_usd) / NULLIF(SUM(is_retained_active), 0), 2) AS retained_subscriber_cac_usd,
        ROUND(SUM(projected_12m_ltv_usd) / NULLIF(SUM(is_subscribed), 0), 2) AS avg_12m_ltv_per_sub_usd,
        ROUND(
            (SUM(projected_12m_ltv_usd) / NULLIF(SUM(is_subscribed), 0))
            / NULLIF(SUM(acquisition_cost_usd) / NULLIF(SUM(is_subscribed), 0), 0),
            2
        ) AS ltv_to_cac_ratio
    FROM staged
    GROUP BY
        cohort_month_idx,
        contact_month,
        channel_group,
        lifecycle_cohort_type
)

SELECT *
FROM cohort_agg
ORDER BY cohort_month_idx ASC, channel_group ASC, lifecycle_cohort_type ASC
