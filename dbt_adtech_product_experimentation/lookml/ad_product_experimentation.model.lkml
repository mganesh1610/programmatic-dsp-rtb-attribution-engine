connection: "adtech_analytics_warehouse"

include: "/lookml/*.view.lkml"

datagroup: adtech_gold_mart_refresh {
  sql_trigger: SELECT MAX(experiment_kpi_key) FROM analytics_gold.mart_product_experiment_kpis ;;
  max_cache_age: "4 hours"
  description: "Invalidates Looker cache when dbt gold mart pipeline completes."
}

persist_with: adtech_gold_mart_refresh

explore: ad_experiment_gold_mart {
  label: "Ad-Tech Product Experimentation & Funnel KPIs"
  description: "Gold-layer experimentation metrics across randomized campaign arms and RTB auction propensity cohorts."

  always_filter: {
    filters: [ad_experiment_gold_mart.source_stream: "campaign_experiment,rtb_auction"]
  }
}
