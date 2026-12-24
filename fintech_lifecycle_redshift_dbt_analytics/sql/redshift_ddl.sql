-- ============================================================================
-- Amazon Redshift DDL & Governance Layer
-- FinTech Acquisition Funnel, Lifecycle Retention & LTV Analytics
-- Target Warehouse: Amazon Redshift Serverless / RA3 Node Cluster
-- ============================================================================

CREATE SCHEMA IF NOT EXISTS raw_fintech;
CREATE SCHEMA IF NOT EXISTS analytics_fintech;

-- 1. Raw Financial-Services Campaign Event Landing Table (COPY from S3)
CREATE TABLE IF NOT EXISTS raw_fintech.raw_bank_campaign_events (
    subscriber_key          BIGINT          NOT NULL ENCODE az64,
    campaign_event_hash     VARCHAR(64)     NOT NULL ENCODE zstd,
    age                     SMALLINT        NOT NULL ENCODE az64,
    job_segment             VARCHAR(32)     NOT NULL ENCODE bytedict,
    marital_status          VARCHAR(16)     NOT NULL ENCODE bytedict,
    education_tier          VARCHAR(24)     NOT NULL ENCODE bytedict,
    has_credit_default      VARCHAR(8)      NOT NULL ENCODE bytedict,
    avg_yearly_balance_usd  INTEGER         NOT NULL ENCODE az64,
    has_housing_loan        VARCHAR(8)      NOT NULL ENCODE bytedict,
    has_personal_loan       VARCHAR(8)      NOT NULL ENCODE bytedict,
    contact_channel         VARCHAR(16)     NOT NULL ENCODE bytedict,
    contact_day             SMALLINT        NOT NULL ENCODE az64,
    contact_month           VARCHAR(8)      NOT NULL ENCODE bytedict,
    contact_duration_sec    INTEGER         NOT NULL ENCODE az64,
    campaign_touches        SMALLINT        NOT NULL ENCODE az64,
    days_since_prev_touch   INTEGER         NOT NULL ENCODE az64,
    previous_touches        SMALLINT        NOT NULL ENCODE az64,
    prev_campaign_outcome   VARCHAR(16)     NOT NULL ENCODE bytedict,
    subscribed_flag         VARCHAR(8)      NOT NULL ENCODE bytedict,
    ingested_at             TIMESTAMP       DEFAULT GETDATE() ENCODE az64,
    PRIMARY KEY (subscriber_key)
)
DISTSTYLE KEY
DISTKEY (subscriber_key)
COMPOUND SORTKEY (contact_month, contact_channel, contact_day);

-- 2. Opt-Out & Compliance Suppression Registry
CREATE TABLE IF NOT EXISTS raw_fintech.opt_out_suppression_registry (
    subscriber_key          BIGINT          NOT NULL ENCODE az64,
    suppression_reason      VARCHAR(64)     NOT NULL ENCODE bytedict,
    fatigue_cap_breached    SMALLINT        NOT NULL ENCODE az64,
    credit_default_flagged  SMALLINT        NOT NULL ENCODE az64,
    suppressed_at           TIMESTAMP       DEFAULT GETDATE() ENCODE az64,
    PRIMARY KEY (subscriber_key)
)
DISTSTYLE ALL
SORTKEY (subscriber_key);

-- 3. Duplicate Prevention & Row-Hash Audit View
CREATE OR REPLACE VIEW analytics_fintech.vw_campaign_duplicate_audit AS
SELECT
    campaign_event_hash,
    COUNT(*) AS occurrence_count,
    MIN(subscriber_key) AS canonical_subscriber_key,
    MAX(subscriber_key) AS latest_subscriber_key
FROM raw_fintech.raw_bank_campaign_events
GROUP BY campaign_event_hash
HAVING COUNT(*) > 1;

-- 4. Redshift BI Serving Layer: Channel Unit Economics & Lifecycle Funnel
CREATE OR REPLACE VIEW analytics_fintech.vw_channel_unit_economics_summary AS
SELECT
    channel_group,
    COUNT(*) AS total_reached,
    SUM(is_suppression_eligible) AS eligible_audience_count,
    SUM(is_suppressed) AS suppressed_count,
    SUM(is_engaged) AS engaged_count,
    SUM(is_subscribed) AS subscriber_count,
    SUM(is_retained_active) AS retained_active_count,
    ROUND(
        100.0 * SUM(is_subscribed) / NULLIF(COUNT(*), 0),
        2
    ) AS subscription_cvr_pct,
    ROUND(
        100.0 * SUM(is_retained_active) / NULLIF(SUM(is_subscribed), 0),
        2
    ) AS retention_rate_pct,
    ROUND(
        SUM(acquisition_cost_usd) / NULLIF(SUM(is_subscribed), 0),
        2
    ) AS subscriber_cac_usd,
    ROUND(
        SUM(projected_12m_ltv_usd) / NULLIF(SUM(is_subscribed), 0),
        2
    ) AS subscriber_12m_ltv_usd,
    ROUND(
        (SUM(projected_12m_ltv_usd) / NULLIF(SUM(is_subscribed), 0))
        / NULLIF(SUM(acquisition_cost_usd) / NULLIF(SUM(is_subscribed), 0), 0),
        2
    ) AS ltv_to_cac_ratio
FROM analytics_fintech.stg_fintech_campaigns
GROUP BY channel_group;
