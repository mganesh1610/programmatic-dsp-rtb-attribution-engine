-- =============================================================================
-- Executable ANSI/SQLite Parity Views for Local Pipeline Verification
-- Mirrors sql/snowflake_semantic_views.sql KPI definitions with 1:1 parity
-- =============================================================================

DROP VIEW IF EXISTS sem_executive_kpi_reconciliation;
DROP VIEW IF EXISTS sem_crm_campaign_attribution_ltv;
DROP VIEW IF EXISTS sem_ga4_web_conversion_funnel;
DROP VIEW IF EXISTS sem_stadium_season_renewal;
DROP VIEW IF EXISTS sem_ticketing_attendance_pace;

-- 1. Live-Event Ticketing & Attendance Pace View
CREATE VIEW sem_ticketing_attendance_pace AS
WITH base AS (
    SELECT
        row_id,
        week_ending                                                         AS week_date,
        CAST(SUBSTR(week_ending, 1, 4) AS INTEGER)                          AS calendar_year,
        season_week_number,
        production_venue_sk,
        weekly_gross_usd,
        potential_gross_usd,
        seats_sold,
        seats_in_venue,
        performances,
        previews,
        (performances + previews)                                           AS total_scheduled_events,
        (seats_in_venue * (performances + previews))                        AS available_seat_capacity,
        reported_avg_ticket_price_usd,
        reported_capacity_pct
    FROM raw_live_event_box_office
    WHERE week_ending IS NOT NULL
)
SELECT
    row_id,
    week_date,
    calendar_year,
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
    COALESCE(
        reported_avg_ticket_price_usd,
        CASE WHEN seats_sold > 0 THEN weekly_gross_usd * 1.0 / seats_sold ELSE NULL END
    )                                                                       AS avg_ticket_price_usd,
    CASE WHEN available_seat_capacity > 0
         THEN weekly_gross_usd * 1.0 / available_seat_capacity ELSE NULL END AS rev_per_available_seat_usd,
    COALESCE(
        reported_capacity_pct,
        CASE WHEN available_seat_capacity > 0 THEN seats_sold * 1.0 / available_seat_capacity ELSE NULL END
    )                                                                       AS capacity_utilization_pct,
    LAG(weekly_gross_usd, 1) OVER (
        PARTITION BY production_venue_sk
        ORDER BY week_date
    )                                                                       AS prior_week_gross_usd,
    AVG(weekly_gross_usd) OVER (
        PARTITION BY production_venue_sk
        ORDER BY week_date
        ROWS BETWEEN 4 PRECEDING AND 1 PRECEDING
    )                                                                       AS trailing_4w_avg_gross_usd,
    SUM(seats_sold) OVER (
        PARTITION BY production_venue_sk, calendar_year
        ORDER BY week_date
        ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
    )                                                                       AS ytd_seats_sold,
    SUM(weekly_gross_usd) OVER (
        PARTITION BY production_venue_sk, calendar_year
        ORDER BY week_date
        ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
    )                                                                       AS ytd_ticket_revenue_usd
FROM base;

-- 2. Stadium Season Attendance & Renewal Retention View
CREATE VIEW sem_stadium_season_renewal AS
WITH weekly_rollup AS (
    SELECT
        franchise_sk,
        season_year,
        MAX(home_attendance)                                                AS season_home_attendance,
        MAX(away_attendance)                                                AS season_away_attendance,
        MAX(total_attendance)                                               AS season_total_attendance,
        SUM(CASE WHEN weekly_attendance IS NOT NULL THEN 1 ELSE 0 END)      AS played_game_weeks,
        AVG(weekly_attendance)                                              AS avg_weekly_game_attendance
    FROM raw_stadium_attendance
    GROUP BY franchise_sk, season_year
),
joined_perf AS (
    SELECT
        w.franchise_sk,
        w.season_year,
        w.season_home_attendance,
        w.season_away_attendance,
        w.season_total_attendance,
        w.played_game_weeks,
        w.avg_weekly_game_attendance,
        s.wins                                                              AS season_wins,
        s.losses                                                            AS season_losses,
        CASE WHEN (s.wins + s.losses) > 0
             THEN s.wins * 1.0 / (s.wins + s.losses) ELSE NULL END          AS win_pct,
        s.points_differential,
        s.made_playoffs_flag,
        s.won_championship_flag,
        LAG(w.season_home_attendance, 1) OVER (
            PARTITION BY w.franchise_sk
            ORDER BY w.season_year
        )                                                                   AS prior_season_home_attendance,
        LAG(s.made_playoffs_flag, 1) OVER (
            PARTITION BY w.franchise_sk
            ORDER BY w.season_year
        )                                                                   AS prior_season_playoffs_flag,
        LAG(w.season_year, 1) OVER (
            PARTITION BY w.franchise_sk
            ORDER BY w.season_year
        )                                                                   AS prior_season_year
    FROM weekly_rollup w
    INNER JOIN raw_team_season_standings s
        ON w.franchise_sk = s.franchise_sk
       AND w.season_year = s.season_year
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
         AND (season_home_attendance * 1.0 / prior_season_home_attendance) BETWEEN 0.60 AND 1.50
        THEN season_home_attendance * 1.0 / prior_season_home_attendance
        ELSE NULL
    END                                                                     AS season_attendance_renewal_ratio
FROM joined_perf;

-- 3. GA4-Style Web Session Conversion Funnel View
CREATE VIEW sem_ga4_web_conversion_funnel AS
WITH enriched AS (
    SELECT
        session_id,
        session_month,
        visitor_type,
        CASE WHEN is_weekend = 1 THEN 'Weekend' ELSE 'Weekday' END          AS day_type,
        product_pages,
        bounce_rate,
        exit_rate,
        page_value,
        revenue_converted,
        CASE
            WHEN page_value >= 15.0 THEN 'Tier_1_High_Intent'
            WHEN page_value > 0.0   THEN 'Tier_2_Warm_Prospect'
            WHEN bounce_rate <= 0.02 AND product_pages >= 15 THEN 'Tier_3_Engaged_Browser'
            ELSE 'Tier_4_Low_Intent_Bounce_Risk'
        END                                                                 AS funnel_intent_tier,
        CASE WHEN product_pages >= 2 AND bounce_rate < 0.05 THEN 1 ELSE 0 END AS engaged_session_flag
    FROM raw_ga4_web_sessions
)
SELECT
    session_month,
    visitor_type,
    day_type,
    funnel_intent_tier,
    COUNT(*)                                                                AS session_count,
    SUM(engaged_session_flag)                                               AS engaged_sessions,
    SUM(revenue_converted)                                                  AS converting_sessions,
    SUM(engaged_session_flag) * 1.0 / COUNT(*)                              AS engaged_session_rate,
    SUM(revenue_converted) * 1.0 / COUNT(*)                                 AS segment_conversion_rate,
    AVG(bounce_rate)                                                        AS avg_bounce_rate,
    AVG(exit_rate)                                                          AS avg_exit_rate,
    AVG(page_value)                                                         AS avg_page_value,
    AVG(product_pages)                                                      AS avg_product_pages_viewed
FROM enriched
GROUP BY session_month, visitor_type, day_type, funnel_intent_tier;

-- 4. CRM Profiles, Email Campaign Attribution & Fan LTV View
CREATE VIEW sem_crm_campaign_attribution_ltv AS
WITH scored AS (
    SELECT
        member_id,
        campaign_segment,
        CASE WHEN campaign_segment = 'No E-Mail' THEN 0 ELSE 1 END          AS is_email_treated,
        acquisition_channel,
        geo_tier,
        CASE WHEN is_new_member = 1 THEN 'New_Member' ELSE 'Returning_Member' END AS tenure_cohort,
        recency_months,
        historical_spend_usd,
        site_visit_flag,
        conversion_flag,
        campaign_spend_usd,
        CASE
            WHEN historical_spend_usd >= 500.0 THEN 'Platinum_VIP'
            WHEN historical_spend_usd >= 200.0 THEN 'Gold_Core'
            WHEN historical_spend_usd >= 75.0  THEN 'Silver_Growth'
            ELSE 'Developing_Entry'
        END                                                                 AS rfm_value_tier,
        ROUND(
            (historical_spend_usd + campaign_spend_usd)
            * MAX(0.55, 1.00 - 0.03 * recency_months)
            + historical_spend_usd,
            2
        )                                                                   AS est_24m_fan_ltv_usd
    FROM raw_crm_campaign_profiles
),
ctrl AS (
    SELECT
        AVG(site_visit_flag * 1.0)                                          AS ctrl_visit_rate,
        AVG(conversion_flag * 1.0)                                          AS ctrl_conversion_rate,
        AVG(campaign_spend_usd)                                             AS ctrl_spend_per_member
    FROM scored
    WHERE campaign_segment = 'No E-Mail'
)
SELECT
    s.campaign_segment,
    s.is_email_treated,
    s.rfm_value_tier,
    s.acquisition_channel,
    s.tenure_cohort,
    COUNT(*)                                                                AS member_count,
    SUM(s.site_visit_flag)                                                  AS total_site_visits,
    SUM(s.conversion_flag)                                                  AS total_conversions,
    SUM(s.historical_spend_usd)                                             AS total_historical_spend_usd,
    SUM(s.campaign_spend_usd)                                               AS total_campaign_spend_usd,
    AVG(s.est_24m_fan_ltv_usd)                                              AS avg_est_24m_fan_ltv_usd,
    SUM(s.site_visit_flag) * 1.0 / COUNT(*)                                 AS visit_rate,
    SUM(s.conversion_flag) * 1.0 / COUNT(*)                                 AS conversion_rate,
    SUM(s.campaign_spend_usd) * 1.0 / COUNT(*)                              AS revenue_per_member_usd,
    ((SUM(s.campaign_spend_usd) * 1.0 / COUNT(*)) - b.ctrl_spend_per_member) * COUNT(*)
                                                                            AS incremental_campaign_revenue_usd,
    ((SUM(s.campaign_spend_usd) * 1.0 / COUNT(*)) - b.ctrl_spend_per_member) * 1000.0
                                                                            AS incremental_rev_per_1k_sends_usd
FROM scored s
CROSS JOIN ctrl b
GROUP BY
    s.campaign_segment,
    s.is_email_treated,
    s.rfm_value_tier,
    s.acquisition_channel,
    s.tenure_cohort,
    b.ctrl_spend_per_member;

-- 5. Unified Executive KPI Reconciliation Surface
CREATE VIEW sem_executive_kpi_reconciliation AS
SELECT
    'LIVE_EVENT_TICKETING'                                                  AS domain_pillar,
    COUNT(*)                                                                AS record_count,
    ROUND(SUM(weekly_gross_usd), 2)                                         AS primary_revenue_usd,
    SUM(seats_sold)                                                         AS primary_volume_units,
    AVG(capacity_utilization_pct)                                           AS primary_rate_kpi
FROM sem_ticketing_attendance_pace
UNION ALL
SELECT
    'STADIUM_SEASON_RETENTION'                                              AS domain_pillar,
    COUNT(*)                                                                AS record_count,
    0.00                                                                    AS primary_revenue_usd,
    SUM(season_home_attendance)                                             AS primary_volume_units,
    AVG(season_attendance_renewal_ratio)                                    AS primary_rate_kpi
FROM sem_stadium_season_renewal
UNION ALL
SELECT
    'GA4_WEB_FUNNEL'                                                        AS domain_pillar,
    SUM(session_count)                                                      AS record_count,
    0.00                                                                    AS primary_revenue_usd,
    SUM(converting_sessions)                                                AS primary_volume_units,
    SUM(converting_sessions) * 1.0 / SUM(session_count)                     AS primary_rate_kpi
FROM sem_ga4_web_conversion_funnel
UNION ALL
SELECT
    'CRM_CAMPAIGN_LTV'                                                      AS domain_pillar,
    SUM(member_count)                                                       AS record_count,
    ROUND(SUM(total_campaign_spend_usd), 2)                                 AS primary_revenue_usd,
    SUM(total_conversions)                                                  AS primary_volume_units,
    SUM(total_conversions) * 1.0 / SUM(member_count)                        AS primary_rate_kpi
FROM sem_crm_campaign_attribution_ltv;
