-- =============================================================================
-- Snowflake Semantic Layer Views & Data Governance / Compliance Audit Suite
-- Module: live_event_revenue_fan_ltv_bi
-- Target Engine: Snowflake Enterprise SQL Dialect
-- Grain Coverage:
--   1. Live-Event Box Office Ticketing & Weekly Attendance Pacing
--   2. Pro Sports Stadium Season Attendance & Renewal Retention
--   3. GA4-Style Digital Funnel Engagement & Session Conversion
--   4. CRM Member Profiles, Braze-Style Email Campaign Attribution & Fan LTV
--   5. Unified Executive Revenue & Fan LTV Hub + Governance / Compliance Audits
-- =============================================================================

-- -----------------------------------------------------------------------------
-- SECTION 0: SCHEMA & GOVERNANCE TAG / POLICY DEFINITIONS
-- -----------------------------------------------------------------------------
CREATE SCHEMA IF NOT EXISTS ANALYTICS_RAW;
CREATE SCHEMA IF NOT EXISTS ANALYTICS_SEMANTIC;
CREATE SCHEMA IF NOT EXISTS ANALYTICS_GOVERNANCE;

CREATE TAG IF NOT EXISTS ANALYTICS_GOVERNANCE.DATA_CLASSIFICATION
    ALLOWED_VALUES ('PUBLIC_AGGREGATE', 'INTERNAL_COMMERCIAL', 'CONFIDENTIAL_CRM', 'RESTRICTED_PII');

CREATE TAG IF NOT EXISTS ANALYTICS_GOVERNANCE.KPI_CERTIFICATION_TIER
    ALLOWED_VALUES ('GOLD_CERTIFIED', 'SILVER_CURATED', 'BRONZE_RAW');

-- Dynamic Data Masking Policy for member identifiers / email hashes
CREATE OR REPLACE MASKING POLICY ANALYTICS_GOVERNANCE.PII_MEMBER_TOKEN_MASK AS (val STRING)
RETURNS STRING ->
    CASE
        WHEN CURRENT_ROLE() IN ('BI_GOVERNANCE_ADMIN', 'CRM_DATA_STEWARD') THEN val
        ELSE CONCAT('MASKED_', SUBSTR(SHA2(COALESCE(val, ''), 256), 1, 12))
    END;

-- Row Access Policy restricting regional CRM exposure by business-unit role
CREATE OR REPLACE ROW ACCESS POLICY ANALYTICS_GOVERNANCE.RAP_GEO_SEGMENT_ACCESS AS (geo_tier STRING)
RETURNS BOOLEAN ->
    CASE
        WHEN CURRENT_ROLE() IN ('BI_GOVERNANCE_ADMIN', 'EXEC_REVENUE_ANALYST', 'MARKETING_BI_ROLE') THEN TRUE
        WHEN CURRENT_ROLE() = 'REGIONAL_TICKETING_VIEWER' AND geo_tier IN ('Urban', 'Suburban') THEN TRUE
        ELSE FALSE
    END;


-- -----------------------------------------------------------------------------
-- SECTION 1: SEMANTIC VIEW — LIVE-EVENT TICKETING & ATTENDANCE PACE
-- Source: ANALYTICS_RAW.RAW_LIVE_EVENT_BOX_OFFICE (47,524 weekly venue records)
-- -----------------------------------------------------------------------------
CREATE OR REPLACE VIEW ANALYTICS_SEMANTIC.SEM_TICKETING_ATTENDANCE_PACE
    COMMENT = 'Gold-certified weekly live-event ticketing revenue, yield, capacity utilization, and rolling pace.'
AS
WITH cleaned_box_office AS (
    SELECT
        TRY_TO_DATE(week_ending)                                            AS week_date,
        YEAR(TRY_TO_DATE(week_ending))                                      AS calendar_year,
        WEEKISO(TRY_TO_DATE(week_ending))                                   AS iso_week,
        CAST(week_number AS NUMBER(10, 0))                                  AS season_week_number,
        SHA2(CONCAT(TRIM(show_name), '|', TRIM(venue_name)), 256)           AS production_venue_sk,
        CAST(weekly_gross AS NUMBER(18, 2))                                 AS weekly_gross_usd,
        CAST(potential_gross AS NUMBER(18, 2))                              AS potential_gross_usd,
        CAST(seats_sold AS NUMBER(18, 0))                                   AS seats_sold,
        CAST(seats_in_venue AS NUMBER(18, 0))                               AS seats_in_venue,
        CAST(performances AS NUMBER(10, 0))                                 AS performances,
        CAST(previews AS NUMBER(10, 0))                                     AS previews,
        CAST(performances + previews AS NUMBER(10, 0))                      AS total_scheduled_events,
        CAST(seats_in_venue * NULLIF(performances + previews, 0) AS NUMBER(18, 0))
                                                                            AS available_seat_capacity,
        CAST(avg_ticket_price AS NUMBER(12, 2))                             AS reported_avg_ticket_price_usd,
        CAST(pct_capacity AS NUMBER(10, 6))                                 AS reported_capacity_pct
    FROM ANALYTICS_RAW.RAW_LIVE_EVENT_BOX_OFFICE
    WHERE TRY_TO_DATE(week_ending) IS NOT NULL
),
windowed_pace AS (
    SELECT
        c.*,
        DIVIDE(c.weekly_gross_usd, NULLIF(c.seats_sold, 0))                 AS calc_avg_ticket_price_usd,
        DIVIDE(c.weekly_gross_usd, NULLIF(c.available_seat_capacity, 0))    AS rev_per_available_seat_usd,
        DIVIDE(c.seats_sold, NULLIF(c.available_seat_capacity, 0))          AS calc_capacity_utilization_pct,
        DIVIDE(c.weekly_gross_usd, NULLIF(c.potential_gross_usd, 0))        AS gross_yield_realization_pct,
        LAG(c.weekly_gross_usd, 1) OVER (
            PARTITION BY c.production_venue_sk
            ORDER BY c.week_date
        )                                                                   AS prior_week_gross_usd,
        AVG(c.weekly_gross_usd) OVER (
            PARTITION BY c.production_venue_sk
            ORDER BY c.week_date
            ROWS BETWEEN 4 PRECEDING AND 1 PRECEDING
        )                                                                   AS trailing_4w_avg_gross_usd,
        SUM(c.seats_sold) OVER (
            PARTITION BY c.production_venue_sk, c.calendar_year
            ORDER BY c.week_date
            ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
        )                                                                   AS ytd_seats_sold,
        SUM(c.weekly_gross_usd) OVER (
            PARTITION BY c.production_venue_sk, c.calendar_year
            ORDER BY c.week_date
            ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
        )                                                                   AS ytd_ticket_revenue_usd
    FROM cleaned_box_office c
)
SELECT
    week_date,
    calendar_year,
    iso_week,
    season_week_number,
    production_venue_sk,
    weekly_gross_usd,
    potential_gross_usd,
    seats_sold,
    seats_in_venue,
    performances,
    previews,
    total_scheduled_events,
    available_seat_capacity,
    COALESCE(reported_avg_ticket_price_usd, calc_avg_ticket_price_usd)      AS avg_ticket_price_usd,
    rev_per_available_seat_usd,
    COALESCE(reported_capacity_pct, calc_capacity_utilization_pct)          AS capacity_utilization_pct,
    gross_yield_realization_pct,
    prior_week_gross_usd,
    trailing_4w_avg_gross_usd,
    DIVIDE(weekly_gross_usd, NULLIF(trailing_4w_avg_gross_usd, 0))          AS revenue_pace_index,
    ytd_seats_sold,
    ytd_ticket_revenue_usd
FROM windowed_pace;


-- -----------------------------------------------------------------------------
-- SECTION 2: SEMANTIC VIEW — STADIUM SEASON ATTENDANCE & RENEWAL RETENTION
-- Sources: ANALYTICS_RAW.RAW_STADIUM_ATTENDANCE (10,846 weekly rows)
--        + ANALYTICS_RAW.RAW_TEAM_SEASON_STANDINGS (638 franchise-seasons)
-- -----------------------------------------------------------------------------
CREATE OR REPLACE VIEW ANALYTICS_SEMANTIC.SEM_STADIUM_SEASON_RENEWAL
    COMMENT = 'Gold-certified franchise season home attendance, win performance, playoff cohort flag, and YoY renewal proxy.'
AS
WITH weekly_rollup AS (
    SELECT
        SHA2(CONCAT(TRIM(market_code), '|', TRIM(club_code)), 256)          AS franchise_sk,
        CAST(season_year AS NUMBER(4, 0))                                   AS season_year,
        MAX(CAST(home_attendance AS NUMBER(18, 0)))                         AS season_home_attendance,
        MAX(CAST(away_attendance AS NUMBER(18, 0)))                         AS season_away_attendance,
        MAX(CAST(total_attendance AS NUMBER(18, 0)))                        AS season_total_attendance,
        COUNT(CASE WHEN weekly_attendance IS NOT NULL THEN 1 END)           AS played_game_weeks,
        AVG(CAST(weekly_attendance AS NUMBER(18, 2)))                       AS avg_weekly_game_attendance
    FROM ANALYTICS_RAW.RAW_STADIUM_ATTENDANCE
    GROUP BY 1, 2
),
joined_performance AS (
    SELECT
        w.franchise_sk,
        w.season_year,
        w.season_home_attendance,
        w.season_away_attendance,
        w.season_total_attendance,
        w.played_game_weeks,
        w.avg_weekly_game_attendance,
        CAST(s.wins AS NUMBER(4, 0))                                        AS season_wins,
        CAST(s.losses AS NUMBER(4, 0))                                      AS season_losses,
        DIVIDE(CAST(s.wins AS NUMBER(10, 4)), NULLIF(s.wins + s.losses, 0)) AS win_pct,
        CAST(s.points_differential AS NUMBER(10, 2))                        AS points_differential,
        IFF(s.playoffs_flag = 'Playoffs', 1, 0)                             AS made_playoffs_flag,
        IFF(s.championship_flag = 'Won Superbowl', 1, 0)                    AS won_championship_flag,
        LAG(w.season_home_attendance, 1) OVER (
            PARTITION BY w.franchise_sk
            ORDER BY w.season_year
        )                                                                   AS prior_season_home_attendance,
        LAG(IFF(s.playoffs_flag = 'Playoffs', 1, 0), 1) OVER (
            PARTITION BY w.franchise_sk
            ORDER BY w.season_year
        )                                                                   AS prior_season_playoffs_flag,
        LAG(w.season_year, 1) OVER (
            PARTITION BY w.franchise_sk
            ORDER BY w.season_year
        )                                                                   AS prior_season_year
    FROM weekly_rollup w
    INNER JOIN ANALYTICS_RAW.RAW_TEAM_SEASON_STANDINGS s
        ON w.franchise_sk = SHA2(CONCAT(TRIM(s.market_code), '|', TRIM(s.club_code)), 256)
       AND w.season_year = CAST(s.season_year AS NUMBER(4, 0))
)
SELECT
    franchise_sk,
    season_year,
    season_home_attendance,
    season_away_attendance,
    season_total_attendance,
    played_game_weeks,
    avg_weekly_game_attendance,
    season_wins,
    season_losses,
    win_pct,
    points_differential,
    made_playoffs_flag,
    won_championship_flag,
    prior_season_home_attendance,
    prior_season_playoffs_flag,
    CASE
        WHEN prior_season_year = season_year - 1
         AND prior_season_home_attendance > 0
         AND DIVIDE(season_home_attendance, prior_season_home_attendance) BETWEEN 0.60 AND 1.50
        THEN DIVIDE(season_home_attendance, prior_season_home_attendance)
        ELSE NULL
    END                                                                     AS season_attendance_renewal_ratio
FROM joined_performance;


-- -----------------------------------------------------------------------------
-- SECTION 3: SEMANTIC VIEW — GA4-STYLE WEB SESSION CONVERSION FUNNEL
-- Source: ANALYTICS_RAW.RAW_GA4_WEB_SESSIONS (12,330 sessions)
-- -----------------------------------------------------------------------------
CREATE OR REPLACE VIEW ANALYTICS_SEMANTIC.SEM_GA4_WEB_CONVERSION_FUNNEL
    COMMENT = 'Gold-certified digital storefront funnel KPIs segmented by visitor lifecycle, seasonality, and intent tier.'
AS
WITH enriched_sessions AS (
    SELECT
        session_id,
        session_month,
        visitor_type,
        IFF(is_weekend = 1, 'Weekend', 'Weekday')                           AS day_type,
        CAST(admin_pages AS NUMBER(10, 0))                                  AS admin_pages,
        CAST(info_pages AS NUMBER(10, 0))                                   AS info_pages,
        CAST(product_pages AS NUMBER(10, 0))                                AS product_pages,
        CAST(product_duration_sec AS NUMBER(18, 2))                         AS product_duration_sec,
        CAST(bounce_rate AS NUMBER(10, 6))                                  AS bounce_rate,
        CAST(exit_rate AS NUMBER(10, 6))                                    AS exit_rate,
        CAST(page_value AS NUMBER(12, 4))                                   AS page_value,
        CAST(special_day_proximity AS NUMBER(6, 4))                         AS special_day_proximity,
        CAST(revenue_converted AS NUMBER(1, 0))                             AS revenue_converted,
        CASE
            WHEN page_value >= 15.0 THEN 'Tier_1_High_Intent'
            WHEN page_value > 0.0   THEN 'Tier_2_Warm_Prospect'
            WHEN bounce_rate <= 0.02 AND product_pages >= 15 THEN 'Tier_3_Engaged_Browser'
            ELSE 'Tier_4_Low_Intent_Bounce_Risk'
        END                                                                 AS funnel_intent_tier,
        IFF(product_pages >= 2 AND bounce_rate < 0.05, 1, 0)                AS engaged_session_flag
    FROM ANALYTICS_RAW.RAW_GA4_WEB_SESSIONS
)
SELECT
    session_month,
    visitor_type,
    day_type,
    funnel_intent_tier,
    COUNT(*)                                                                AS session_count,
    SUM(engaged_session_flag)                                               AS engaged_sessions,
    SUM(revenue_converted)                                                  AS converting_sessions,
    DIVIDE(SUM(engaged_session_flag), NULLIF(COUNT(*), 0))                  AS engaged_session_rate,
    DIVIDE(SUM(revenue_converted), NULLIF(COUNT(*), 0))                     AS segment_conversion_rate,
    AVG(bounce_rate)                                                        AS avg_bounce_rate,
    AVG(exit_rate)                                                          AS avg_exit_rate,
    AVG(page_value)                                                         AS avg_page_value,
    AVG(product_pages)                                                      AS avg_product_pages_viewed
FROM enriched_sessions
GROUP BY 1, 2, 3, 4;


-- -----------------------------------------------------------------------------
-- SECTION 4: SEMANTIC VIEW — CRM PROFILES, BRAZE-STYLE CAMPAIGN ATTRIBUTION & LTV
-- Source: ANALYTICS_RAW.RAW_CRM_CAMPAIGN_PROFILES (64,000 randomized CRM profiles)
-- -----------------------------------------------------------------------------
CREATE OR REPLACE VIEW ANALYTICS_SEMANTIC.SEM_CRM_CAMPAIGN_ATTRIBUTION_LTV
    COMMENT = 'Gold-certified CRM member valuation, randomized email campaign attribution, and projected 24-month Fan LTV.'
AS
WITH scored_crm AS (
    SELECT
        member_id,
        campaign_segment,
        IFF(campaign_segment = 'No E-Mail', 0, 1)                           AS is_email_treated,
        acquisition_channel,
        geo_tier,
        IFF(is_new_member = 1, 'New_Member', 'Returning_Member')            AS tenure_cohort,
        CAST(recency_months AS NUMBER(6, 0))                                AS recency_months,
        CAST(historical_spend_usd AS NUMBER(14, 2))                         AS historical_spend_usd,
        CAST(site_visit_flag AS NUMBER(1, 0))                               AS site_visit_flag,
        CAST(conversion_flag AS NUMBER(1, 0))                               AS conversion_flag,
        CAST(campaign_spend_usd AS NUMBER(14, 2))                           AS campaign_spend_usd,
        CASE
            WHEN historical_spend_usd >= 500.0 THEN 'Platinum_VIP'
            WHEN historical_spend_usd >= 200.0 THEN 'Gold_Core'
            WHEN historical_spend_usd >= 75.0  THEN 'Silver_Growth'
            ELSE 'Developing_Entry'
        END                                                                 AS rfm_value_tier,
        -- Standardized 24M Fan LTV semantic definition: trailing 12M spend + observed campaign spend
        -- multiplied by recency-weighted retention factor (1.00 - 0.03 * recency_months, floor 0.55)
        ROUND(
            (historical_spend_usd + campaign_spend_usd)
            * GREATEST(0.55, 1.00 - 0.03 * recency_months)
            + historical_spend_usd,
            2
        )                                                                   AS est_24m_fan_ltv_usd
    FROM ANALYTICS_RAW.RAW_CRM_CAMPAIGN_PROFILES
),
control_baseline AS (
    SELECT
        AVG(CAST(site_visit_flag AS NUMBER(18, 6)))                         AS ctrl_visit_rate,
        AVG(CAST(conversion_flag AS NUMBER(18, 6)))                         AS ctrl_conversion_rate,
        AVG(campaign_spend_usd)                                             AS ctrl_spend_per_member
    FROM scored_crm
    WHERE campaign_segment = 'No E-Mail'
)
SELECT
    c.campaign_segment,
    c.is_email_treated,
    c.rfm_value_tier,
    c.acquisition_channel,
    c.tenure_cohort,
    COUNT(*)                                                                AS member_count,
    SUM(c.site_visit_flag)                                                  AS total_site_visits,
    SUM(c.conversion_flag)                                                  AS total_conversions,
    SUM(c.historical_spend_usd)                                             AS total_historical_spend_usd,
    SUM(c.campaign_spend_usd)                                               AS total_campaign_spend_usd,
    AVG(c.est_24m_fan_ltv_usd)                                              AS avg_est_24m_fan_ltv_usd,
    DIVIDE(SUM(c.site_visit_flag), NULLIF(COUNT(*), 0))                     AS visit_rate,
    DIVIDE(SUM(c.conversion_flag), NULLIF(COUNT(*), 0))                     AS conversion_rate,
    DIVIDE(SUM(c.campaign_spend_usd), NULLIF(COUNT(*), 0))                  AS revenue_per_member_usd,
    (DIVIDE(SUM(c.campaign_spend_usd), NULLIF(COUNT(*), 0)) - b.ctrl_spend_per_member)
        * COUNT(*)                                                          AS incremental_campaign_revenue_usd,
    (DIVIDE(SUM(c.campaign_spend_usd), NULLIF(COUNT(*), 0)) - b.ctrl_spend_per_member)
        * 1000.0                                                            AS incremental_rev_per_1k_sends_usd
FROM scored_crm c
CROSS JOIN control_baseline b
GROUP BY
    c.campaign_segment,
    c.is_email_treated,
    c.rfm_value_tier,
    c.acquisition_channel,
    c.tenure_cohort,
    b.ctrl_spend_per_member;


-- -----------------------------------------------------------------------------
-- SECTION 5: UNIFIED EXECUTIVE SEMANTIC HUB VIEW
-- Bridges all four enterprise pillars onto one KPI governance surface for BI
-- -----------------------------------------------------------------------------
CREATE OR REPLACE VIEW ANALYTICS_SEMANTIC.SEM_EXECUTIVE_REVENUE_FAN_LTV_HUB
    COMMENT = 'Executive cross-domain BI KPI hub unifying ticketing, stadium retention, digital conversion, and CRM attribution.'
AS
SELECT
    'LIVE_EVENT_TICKETING'                                                  AS domain_pillar,
    COUNT(*)                                                                AS record_count,
    SUM(weekly_gross_usd)                                                   AS primary_revenue_usd,
    SUM(seats_sold)                                                         AS primary_volume_units,
    AVG(capacity_utilization_pct)                                           AS primary_rate_kpi
FROM ANALYTICS_SEMANTIC.SEM_TICKETING_ATTENDANCE_PACE
UNION ALL
SELECT
    'STADIUM_SEASON_RETENTION'                                              AS domain_pillar,
    COUNT(*)                                                                AS record_count,
    0.00                                                                    AS primary_revenue_usd,
    SUM(season_home_attendance)                                             AS primary_volume_units,
    AVG(season_attendance_renewal_ratio)                                    AS primary_rate_kpi
FROM ANALYTICS_SEMANTIC.SEM_STADIUM_SEASON_RENEWAL
UNION ALL
SELECT
    'GA4_WEB_FUNNEL'                                                        AS domain_pillar,
    SUM(session_count)                                                      AS record_count,
    0.00                                                                    AS primary_revenue_usd,
    SUM(converting_sessions)                                                AS primary_volume_units,
    DIVIDE(SUM(converting_sessions), NULLIF(SUM(session_count), 0))         AS primary_rate_kpi
FROM ANALYTICS_SEMANTIC.SEM_GA4_WEB_CONVERSION_FUNNEL
UNION ALL
SELECT
    'CRM_CAMPAIGN_LTV'                                                      AS domain_pillar,
    SUM(member_count)                                                       AS record_count,
    SUM(total_campaign_spend_usd)                                           AS primary_revenue_usd,
    SUM(total_conversions)                                                  AS primary_volume_units,
    DIVIDE(SUM(total_conversions), NULLIF(SUM(member_count), 0))            AS primary_rate_kpi
FROM ANALYTICS_SEMANTIC.SEM_CRM_CAMPAIGN_ATTRIBUTION_LTV;


-- -----------------------------------------------------------------------------
-- SECTION 6: DATA GOVERNANCE, RECONCILIATION & COMPLIANCE AUDIT QUERIES
-- -----------------------------------------------------------------------------

-- Audit Query 1: Raw-to-Semantic Dollar & Unit Parity Reconciliation (Target: $0.00 / 0 units)
SELECT
    'TICKETING_GROSS_PARITY'                                                AS audit_check,
    ROUND(ABS(r.raw_gross - s.sem_gross), 2)                                AS abs_dollar_variance,
    ABS(r.raw_seats - s.sem_seats)                                          AS abs_unit_variance,
    IFF(ABS(r.raw_gross - s.sem_gross) < 0.01 AND r.raw_seats = s.sem_seats, 'PASS', 'FAIL')
                                                                            AS audit_status
FROM (
    SELECT SUM(weekly_gross) AS raw_gross, SUM(seats_sold) AS raw_seats
    FROM ANALYTICS_RAW.RAW_LIVE_EVENT_BOX_OFFICE
) r
CROSS JOIN (
    SELECT SUM(weekly_gross_usd) AS sem_gross, SUM(seats_sold) AS sem_seats
    FROM ANALYTICS_SEMANTIC.SEM_TICKETING_ATTENDANCE_PACE
) s
UNION ALL
SELECT
    'CRM_CAMPAIGN_SPEND_PARITY'                                             AS audit_check,
    ROUND(ABS(r.raw_spend - s.sem_spend), 2)                                AS abs_dollar_variance,
    ABS(r.raw_conv - s.sem_conv)                                            AS abs_unit_variance,
    IFF(ABS(r.raw_spend - s.sem_spend) < 0.01 AND r.raw_conv = s.sem_conv, 'PASS', 'FAIL')
                                                                            AS audit_status
FROM (
    SELECT SUM(campaign_spend_usd) AS raw_spend, SUM(conversion_flag) AS raw_conv
    FROM ANALYTICS_RAW.RAW_CRM_CAMPAIGN_PROFILES
) r
CROSS JOIN (
    SELECT SUM(total_campaign_spend_usd) AS sem_spend, SUM(total_conversions) AS sem_conv
    FROM ANALYTICS_SEMANTIC.SEM_CRM_CAMPAIGN_ATTRIBUTION_LTV
) s;

-- Audit Query 2: Referential Integrity & Randomized Experiment Balance Compliance
SELECT
    'CRM_HOLDOUT_RANDOMIZATION_BALANCE'                                     AS compliance_check,
    campaign_segment,
    COUNT(*)                                                                AS arm_members,
    ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 2)                      AS arm_share_pct,
    IFF(ABS((COUNT(*) / SUM(COUNT(*)) OVER ()) - (1.0 / 3.0)) <= 0.01, 'PASS', 'FAIL')
                                                                            AS compliance_status
FROM ANALYTICS_RAW.RAW_CRM_CAMPAIGN_PROFILES
GROUP BY campaign_segment;

-- Audit Query 3: Domain Contract & Zero-Null Key Verification
SELECT
    'GA4_DOMAIN_CONTRACT_CHECK'                                             AS compliance_check,
    COUNT(*)                                                                AS total_rows,
    SUM(IFF(session_id IS NULL OR bounce_rate < 0 OR bounce_rate > 1 OR exit_rate < 0 OR exit_rate > 1, 1, 0))
                                                                            AS contract_violations,
    IFF(SUM(IFF(session_id IS NULL OR bounce_rate < 0 OR bounce_rate > 1 OR exit_rate < 0 OR exit_rate > 1, 1, 0)) = 0, 'PASS', 'FAIL')
                                                                            AS compliance_status
FROM ANALYTICS_RAW.RAW_GA4_WEB_SESSIONS;
