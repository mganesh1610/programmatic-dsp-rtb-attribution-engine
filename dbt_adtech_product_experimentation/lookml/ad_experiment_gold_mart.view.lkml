view: ad_experiment_gold_mart {
  sql_table_name: analytics_gold.mart_product_experiment_kpis ;;
  drill_fields: [source_stream, cohort_arm, channel_group, segment_bucket, total_events, conversion_rate_pct, conversion_lift_pp]

  dimension: experiment_kpi_key {
    primary_key: yes
    type: string
    sql: ${TABLE}.experiment_kpi_key ;;
    description: "Unique cohort composite key from mart_product_experiment_kpis."
  }

  dimension: source_stream {
    type: string
    sql: ${TABLE}.source_stream ;;
    description: "Upstream ad-tech stream (campaign_experiment or rtb_auction)."
  }

  dimension: cohort_arm {
    type: string
    sql: ${TABLE}.cohort_arm ;;
    description: "Randomized assignment arm or RTB auction split."
  }

  dimension: channel_group {
    type: string
    sql: ${TABLE}.channel_group ;;
    description: "Acquisition channel or RTB exchange identifier."
  }

  dimension: segment_bucket {
    type: string
    sql: ${TABLE}.segment_bucket ;;
    description: "Customer historical spend tier or pCTR propensity tier."
  }

  dimension: is_treatment_arm {
    type: yesno
    sql: ${TABLE}.is_treatment_arm = 1 ;;
    description: "Indicates whether the cohort belongs to a treatment or holdout evaluation arm."
  }

  measure: total_events {
    type: sum
    sql: ${TABLE}.event_count ;;
    value_format_name: decimal_0
  }

  measure: total_engagements {
    type: sum
    sql: ${TABLE}.engagement_count ;;
    value_format_name: decimal_0
  }

  measure: total_conversions {
    type: sum
    sql: ${TABLE}.conversion_count ;;
    value_format_name: decimal_0
  }

  measure: total_revenue_usd {
    type: sum
    sql: ${TABLE}.total_revenue_usd ;;
    value_format_name: usd
  }

  measure: total_media_cost_units {
    type: sum
    sql: ${TABLE}.total_media_cost_units ;;
    value_format_name: decimal_0
  }

  measure: engagement_rate_pct {
    type: number
    sql: 100.0 * COALESCE(1.0 * ${total_engagements} / NULLIF(${total_events}, 0), 0.0) ;;
    value_format_name: percent_2
    description: "Engagement rate (visits or clicks per event) compiled via dbt safe_divide semantics."
  }

  measure: conversion_rate_pct {
    type: number
    sql: 100.0 * COALESCE(1.0 * ${total_conversions} / NULLIF(${total_events}, 0), 0.0) ;;
    value_format_name: percent_2
    description: "Conversion rate across staged product experiment and auction events."
  }

  measure: revenue_per_event_usd {
    type: number
    sql: COALESCE(1.0 * ${total_revenue_usd} / NULLIF(${total_events}, 0), 0.0) ;;
    value_format_name: usd
  }

  measure: weighted_conversion_lift_pp {
    type: number
    sql: COALESCE(SUM(${TABLE}.conversion_lift_pp * ${TABLE}.event_count) / NULLIF(${total_events}, 0), 0.0) ;;
    value_format_name: decimal_3
    description: "Event-weighted percentage-point conversion lift versus matched baseline control."
  }

  measure: weighted_mean_predicted_ctr {
    type: number
    sql: COALESCE(SUM(${TABLE}.mean_predicted_ctr * ${TABLE}.event_count) / NULLIF(${total_events}, 0), 0.0) ;;
    value_format_name: decimal_4
  }
}
