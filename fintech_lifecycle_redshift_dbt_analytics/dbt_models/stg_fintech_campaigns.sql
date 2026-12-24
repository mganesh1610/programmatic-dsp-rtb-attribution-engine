{{ config(
    materialized='view',
    bind=false
) }}

WITH deduplicated_events AS (
    SELECT
        raw.*,
        ROW_NUMBER() OVER (
            PARTITION BY raw.subscriber_key
            ORDER BY raw.ingested_at DESC, raw.campaign_touches ASC
        ) AS dedup_row_num
    FROM {{ source('raw_fintech', 'raw_bank_campaign_events') }} AS raw
),

suppression_enriched AS (
    SELECT
        d.subscriber_key,
        d.campaign_event_hash,
        d.age,
        d.job_segment,
        d.marital_status,
        d.education_tier,
        d.has_credit_default,
        d.avg_yearly_balance_usd,
        d.has_housing_loan,
        d.has_personal_loan,
        d.contact_channel,
        CASE
            WHEN d.contact_channel = 'cellular' THEN 'mobile_push_sms'
            WHEN d.contact_channel = 'telephone' THEN 'outbound_voice'
            ELSE 'organic_in_app'
        END AS channel_group,
        d.contact_day,
        d.contact_month,
        CASE d.contact_month
            WHEN 'jan' THEN 1
            WHEN 'feb' THEN 2
            WHEN 'mar' THEN 3
            WHEN 'apr' THEN 4
            WHEN 'may' THEN 5
            WHEN 'jun' THEN 6
            WHEN 'jul' THEN 7
            WHEN 'aug' THEN 8
            WHEN 'sep' THEN 9
            WHEN 'oct' THEN 10
            WHEN 'nov' THEN 11
            WHEN 'dec' THEN 12
            ELSE 0
        END AS cohort_month_idx,
        ((CASE d.contact_month
            WHEN 'jan' THEN 1 WHEN 'feb' THEN 2 WHEN 'mar' THEN 3
            WHEN 'apr' THEN 4 WHEN 'may' THEN 5 WHEN 'jun' THEN 6
            WHEN 'jul' THEN 7 WHEN 'aug' THEN 8 WHEN 'sep' THEN 9
            WHEN 'oct' THEN 10 WHEN 'nov' THEN 11 WHEN 'dec' THEN 12
            ELSE 1
        END - 1) * 4 + CASE
            WHEN d.contact_day <= 7 THEN 1
            WHEN d.contact_day <= 14 THEN 2
            WHEN d.contact_day <= 21 THEN 3
            ELSE 4
        END) AS reporting_week_idx,
        d.contact_duration_sec,
        d.campaign_touches,
        d.days_since_prev_touch,
        d.previous_touches,
        d.prev_campaign_outcome,
        d.subscribed_flag,
        CASE
            WHEN d.has_credit_default = 'yes'
              OR d.campaign_touches > {{ var('fatigue_contact_cap', 10) }}
              OR opt.subscriber_key IS NOT NULL
            THEN 1 ELSE 0
        END AS is_suppressed,
        CASE
            WHEN d.has_credit_default = 'yes' AND d.campaign_touches > {{ var('fatigue_contact_cap', 10) }}
                THEN 'credit_default_and_fatigue_cap'
            WHEN d.has_credit_default = 'yes'
                THEN 'credit_default_risk_suppression'
            WHEN d.campaign_touches > {{ var('fatigue_contact_cap', 10) }}
                THEN 'contact_fatigue_opt_out_cap'
            WHEN opt.subscriber_key IS NOT NULL
                THEN COALESCE(opt.suppression_reason, 'explicit_opt_out')
            ELSE 'eligible'
        END AS suppression_reason,
        CASE
            WHEN d.has_credit_default = 'no'
             AND d.campaign_touches <= {{ var('fatigue_contact_cap', 10) }}
             AND opt.subscriber_key IS NULL
            THEN 1 ELSE 0
        END AS is_suppression_eligible,
        1 AS is_reached,
        CASE WHEN d.contact_duration_sec >= {{ var('engaged_duration_sec', 180) }} THEN 1 ELSE 0 END AS is_engaged,
        CASE WHEN d.subscribed_flag = 'yes' THEN 1 ELSE 0 END AS is_subscribed,
        CASE
            WHEN d.subscribed_flag = 'yes'
             AND d.avg_yearly_balance_usd > 0
             AND d.has_credit_default = 'no'
            THEN 1 ELSE 0
        END AS is_retained_active,
        CASE
            WHEN d.subscribed_flag = 'yes'
             AND (d.avg_yearly_balance_usd <= 0 OR d.has_credit_default = 'yes')
            THEN 1 ELSE 0
        END AS is_early_churned,
        CASE
            WHEN d.previous_touches > 0 THEN 'repeat_lifecycle_cohort'
            ELSE 'fresh_acquisition_cohort'
        END AS lifecycle_cohort_type,
        ROUND(
            d.campaign_touches * CASE
                WHEN d.contact_channel = 'cellular' THEN 1.85
                WHEN d.contact_channel = 'telephone' THEN 4.50
                ELSE 1.10
            END,
            4
        ) AS acquisition_cost_usd,
        ROUND(
            CASE
                WHEN d.subscribed_flag = 'yes' THEN
                    (CASE
                        WHEN d.avg_yearly_balance_usd > 0 AND d.has_credit_default = 'no' THEN 12.0
                        ELSE 3.0
                    END) * (12.0 * (CASE WHEN d.avg_yearly_balance_usd > 0 THEN 0.88 ELSE 0.25 END))
                    + 12.0 * 0.0015 * (CASE
                        WHEN d.avg_yearly_balance_usd <= 0 THEN 0.0
                        WHEN d.avg_yearly_balance_usd > 15000 THEN 15000.0
                        ELSE 1.0 * d.avg_yearly_balance_usd
                    END)
                ELSE 0.0
            END,
            4
        ) AS projected_12m_ltv_usd,
        CASE WHEN (d.subscriber_key % 5) = 0 THEN 'holdout_control' ELSE 'treatment_lifecycle' END AS holdout_arm
    FROM deduplicated_events AS d
    LEFT JOIN {{ source('raw_fintech', 'opt_out_suppression_registry') }} AS opt
        ON d.subscriber_key = opt.subscriber_key
    WHERE d.dedup_row_num = 1
)

SELECT * FROM suppression_enriched
