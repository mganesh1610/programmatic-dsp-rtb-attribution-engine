{% macro safe_divide(numerator, denominator) -%}
COALESCE(1.0 * ({{ numerator }}) / NULLIF(({{ denominator }}), 0), 0.0)
{%- endmacro %}

{% macro rate_pct(numerator, denominator) -%}
ROUND(100.0 * COALESCE(1.0 * ({{ numerator }}) / NULLIF(({{ denominator }}), 0), 0.0), 4)
{%- endmacro %}

{% macro binary_flag(expr) -%}
CASE WHEN ({{ expr }}) > 0 THEN 1 ELSE 0 END
{%- endmacro %}

{% macro spend_efficiency_index(outcome_value, cost_value) -%}
ROUND(COALESCE(1.0 * ({{ outcome_value }}) / NULLIF(({{ cost_value }}), 0), 0.0), 4)
{%- endmacro %}
