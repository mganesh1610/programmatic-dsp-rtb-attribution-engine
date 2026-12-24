{{ config(
    materialized='table',
    dist='audience_segment',
    sort=['is_suppression_eligible', 'audience_segment']
) }}

WITH staged AS (
    SELECT * FROM {{ ref('stg_fintech_campaigns') }}
),

segmented AS (
    SELECT
        *,
        CASE
            WHEN is_suppressed = 1 THEN 'Suppressed_OptOut_Excluded'
            WHEN is_subscribed = 1 AND avg_yearly_balance_usd >= 1500 THEN 'High_Balance_Retained_VIP'
            WHEN previous_touches > 0 AND prev_campaign_outcome = 'success' THEN 'Repeat_Responder_Winback'
            WHEN channel_group = 'mobile_push_sms' AND avg_yearly_balance_usd >= 500 AND has_housing_loan = 'no' THEN 'Mobile_First_Prime_Prospects'
            WHEN is_engaged = 1 AND is_subscribed = 0 THEN 'Engaged_NonSubscriber_Retarget'
            ELSE 'Standard_InApp_Nurture'
        END AS audience_segment
    FROM staged
)

SELECT
    audience_segment,
    MAX(is_suppression_eligible) AS is_suppression_eligible,
    COUNT(*) AS segment_size,
    SUM(is_engaged) AS engaged_users,
    SUM(is_subscribed) AS subscribers,
    SUM(is_retained_active) AS retained_subscribers,
    ROUND(AVG(avg_yearly_balance_usd), 2) AS avg_balance_usd,
    ROUND(AVG(campaign_touches), 2) AS avg_touches,
    ROUND(100.0 * SUM(is_subscribed) / NULLIF(COUNT(*), 0), 2) AS subscription_cvr_pct,
    ROUND(100.0 * SUM(is_retained_active) / NULLIF(SUM(is_subscribed), 0), 2) AS retention_rate_pct,
    ROUND(SUM(acquisition_cost_usd) / NULLIF(SUM(is_subscribed), 0), 2) AS subscriber_cac_usd,
    ROUND(SUM(projected_12m_ltv_usd) / NULLIF(SUM(is_subscribed), 0), 2) AS avg_12m_ltv_usd,
    ROUND(
        (SUM(projected_12m_ltv_usd) / NULLIF(SUM(is_subscribed), 0))
        / NULLIF(SUM(acquisition_cost_usd) / NULLIF(SUM(is_subscribed), 0), 0),
        2
    ) AS ltv_to_cac_ratio
FROM segmented
GROUP BY audience_segment
ORDER BY segment_size DESC
