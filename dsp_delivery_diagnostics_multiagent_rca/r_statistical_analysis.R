#!/usr/bin/env Rscript
# =============================================================================
# Randomized A/B Experimentation, CUPED Covariate Adjustment, Interaction ANOVA,
# and Heterogeneous Treatment Effect (HTE) Spend-Expansion Analysis in Base R
#
# Uses strictly base R (`stats`, `utils`) with zero external CRAN dependencies
# to guarantee deterministic, portable execution and numerical parity verification
# against Python (NumPy + SciPy).
# =============================================================================

args <- commandArgs(trailingOnly = TRUE)
input_csv <- if (length(args) >= 1) args[1] else "data/hillstrom.csv"
output_json <- if (length(args) >= 2) args[2] else "outputs/r_statistical_results.json"

# -----------------------------------------------------------------------------
# Minimal deterministic JSON serializer in pure Base R
# -----------------------------------------------------------------------------
json_escape <- function(s) {
  s <- gsub("\\\\", "\\\\\\\\", s)
  s <- gsub("\"", "\\\\\"", s)
  s <- gsub("\n", "\\\\n", s)
  s <- gsub("\r", "\\\\r", s)
  s <- gsub("\t", "\\\\t", s)
  paste0("\"", s, "\"")
}

to_json <- function(x, indent = 0) {
  pad <- paste(rep("  ", indent), collapse = "")
  pad_in <- paste(rep("  ", indent + 1), collapse = "")
  if (is.null(x)) {
    return("null")
  }
  if (is.logical(x) && length(x) == 1) {
    return(if (is.na(x)) "null" else if (x) "true" else "false")
  }
  if (is.numeric(x) && length(x) == 1) {
    if (is.na(x) || !is.finite(x)) return("null")
    return(sprintf("%.17g", x))
  }
  if (is.character(x) && length(x) == 1) {
    return(json_escape(x))
  }
  if (is.list(x)) {
    nms <- names(x)
    if (!is.null(nms) && all(nzchar(nms))) {
      if (length(x) == 0) return("{}")
      items <- vapply(seq_along(x), function(i) {
        paste0(pad_in, json_escape(nms[i]), ": ", to_json(x[[i]], indent + 1))
      }, character(1))
      return(paste0("{\n", paste(items, collapse = ",\n"), "\n", pad, "}"))
    } else {
      if (length(x) == 0) return("[]")
      items <- vapply(seq_along(x), function(i) {
        paste0(pad_in, to_json(x[[i]], indent + 1))
      }, character(1))
      return(paste0("[\n", paste(items, collapse = ",\n"), "\n", pad, "]"))
    }
  }
  if (length(x) > 1) {
    items <- vapply(seq_along(x), function(i) to_json(x[i], indent + 1), character(1))
    return(paste0("[", paste(items, collapse = ", "), "]"))
  }
  stop("Unsupported type for JSON serialization")
}

# -----------------------------------------------------------------------------
# Load & Validate Real Public Hillstrom Randomized Campaign Dataset
# -----------------------------------------------------------------------------
d <- read.csv(input_csv, stringsAsFactors = FALSE)
expected_cols <- c(
  "recency", "history_segment", "history", "mens", "womens",
  "zip_code", "newbie", "channel", "segment", "visit", "conversion", "spend"
)
if (!identical(names(d), expected_cols) || nrow(d) != 64000L) {
  stop("Unexpected Hillstrom schema or row count")
}

d$treated_any <- ifelse(d$segment == "No E-Mail", 0L, 1L)
d$log_history <- log1p(d$history)
d$is_multichannel <- ifelse(d$channel == "Multichannel", 1L, 0L)
d$is_web <- ifelse(d$channel == "Web", 1L, 0L)
d$is_urban <- ifelse(d$zip_code == "Urban", 1L, 0L)
d$is_suburban <- ifelse(d$zip_code == "Surburban", 1L, 0L)
d$spend_tier <- ifelse(
  d$history >= 350.0, "High_Spend_350plus",
  ifelse(d$history >= 100.0, "Mid_Spend_100_349", "Low_Spend_Under100")
)

# -----------------------------------------------------------------------------
# 1. Sample Ratio Mismatch (SRM) & Baseline Covariate Balance Checks
# -----------------------------------------------------------------------------
arm_order <- c("Mens E-Mail", "Womens E-Mail", "No E-Mail")
arm_counts <- as.integer(vapply(arm_order, function(a) sum(d$segment == a), integer(1)))
srm_test <- chisq.test(arm_counts, p = rep(1 / 3, 3))

smd_check <- function(x, treat_mask) {
  xt <- x[treat_mask]
  xc <- x[!treat_mask]
  pooled_sd <- sqrt((var(xt) + var(xc)) / 2.0)
  (mean(xt) - mean(xc)) / pooled_sd
}

balance_smds <- list(
  recency = smd_check(d$recency, d$treated_any == 1L),
  history = smd_check(d$history, d$treated_any == 1L),
  mens = smd_check(d$mens, d$treated_any == 1L),
  womens = smd_check(d$womens, d$treated_any == 1L),
  newbie = smd_check(d$newbie, d$treated_any == 1L)
)

# -----------------------------------------------------------------------------
# Helper: Welch Two-Sample Contrast
# -----------------------------------------------------------------------------
run_welch <- function(y_treat, y_ctrl) {
  tt <- t.test(y_treat, y_ctrl, var.equal = FALSE, conf.level = 0.95)
  m_t <- mean(y_treat)
  m_c <- mean(y_ctrl)
  diff <- m_t - m_c
  rel_pct <- if (abs(m_c) > 0) 100.0 * diff / m_c else NA_real_
  list(
    treatment_n = as.integer(length(y_treat)),
    control_n = as.integer(length(y_ctrl)),
    treatment_mean = as.numeric(m_t),
    control_mean = as.numeric(m_c),
    diff = as.numeric(diff),
    relative_lift_pct = as.numeric(rel_pct),
    se = as.numeric(tt$stderr),
    t_stat = as.numeric(unname(tt$statistic)),
    df = as.numeric(unname(tt$parameter)),
    p_value = as.numeric(tt$p.value),
    ci_low = as.numeric(tt$conf.int[1]),
    ci_high = as.numeric(tt$conf.int[2])
  )
}

# -----------------------------------------------------------------------------
# 2. Randomized A/B Hypothesis Tests + Holm-Bonferroni Family Correction
# -----------------------------------------------------------------------------
contrasts_def <- list(
  Any_Email_vs_Control = list(t_mask = d$segment != "No E-Mail", c_mask = d$segment == "No E-Mail"),
  Mens_Email_vs_Control = list(t_mask = d$segment == "Mens E-Mail", c_mask = d$segment == "No E-Mail"),
  Womens_Email_vs_Control = list(t_mask = d$segment == "Womens E-Mail", c_mask = d$segment == "No E-Mail")
)
outcomes <- c("visit", "conversion", "spend")

ab_tests <- list()
for (metric in outcomes) {
  metric_res <- list()
  p_raw <- numeric(length(contrasts_def))
  c_names <- names(contrasts_def)
  for (i in seq_along(c_names)) {
    cn <- c_names[i]
    cm <- contrasts_def[[cn]]
    res <- run_welch(d[[metric]][cm$t_mask], d[[metric]][cm$c_mask])
    metric_res[[cn]] <- res
    p_raw[i] <- res$p_value
  }
  p_holm <- p.adjust(p_raw, method = "holm")
  for (i in seq_along(c_names)) {
    metric_res[[c_names[i]]]$holm_p_value <- as.numeric(p_holm[i])
  }
  ab_tests[[metric]] <- metric_res
}

# -----------------------------------------------------------------------------
# 3. CUPED Covariate-Adjusted Treatment Effect Estimation (Pre-Treatment OLS)
# -----------------------------------------------------------------------------
cuped_results <- list()
for (metric in outcomes) {
  form <- as.formula(paste(
    metric,
    "~ recency + I(recency^2) + log_history + history + mens * womens + newbie + is_multichannel + is_web + is_urban + is_suburban"
  ))
  fit <- lm(form, data = d)
  y_hat <- as.numeric(predict(fit))
  y_vec <- as.numeric(d[[metric]])
  theta <- as.numeric(cov(y_vec, y_hat) / var(y_hat))
  y_cuped <- y_vec - theta * (y_hat - mean(y_hat))
  r2_pre <- as.numeric(summary(fit)$r.squared)

  per_contrast <- list()
  for (cn in names(contrasts_def)) {
    cm <- contrasts_def[[cn]]
    raw_res <- run_welch(y_vec[cm$t_mask], y_vec[cm$c_mask])
    cup_res <- run_welch(y_cuped[cm$t_mask], y_cuped[cm$c_mask])
    var_red_pct <- (1.0 - (cup_res$se^2) / (raw_res$se^2)) * 100.0
    ci_red_pct <- (1.0 - ((cup_res$ci_high - cup_res$ci_low) / (raw_res$ci_high - raw_res$ci_low))) * 100.0
    per_contrast[[cn]] <- list(
      pre_model_r2 = r2_pre,
      theta = theta,
      raw_diff = raw_res$diff,
      cuped_diff = cup_res$diff,
      raw_se = raw_res$se,
      cuped_se = cup_res$se,
      variance_reduction_pct = as.numeric(var_red_pct),
      ci_width_reduction_pct = as.numeric(ci_red_pct),
      t_stat = cup_res$t_stat,
      df = cup_res$df,
      p_value = cup_res$p_value,
      ci_low = cup_res$ci_low,
      ci_high = cup_res$ci_high
    )
  }
  cuped_results[[metric]] <- per_contrast
}

# -----------------------------------------------------------------------------
# 4. 3-Arm Interaction ANOVA F-Tests for Treatment-Effect Heterogeneity
# -----------------------------------------------------------------------------
interaction_anova <- list()
for (metric in outcomes) {
  m0 <- lm(as.formula(paste(metric, "~ segment + mens + womens + channel + spend_tier + newbie")), data = d)
  m1 <- lm(as.formula(paste(metric, "~ segment * (mens + womens + channel + spend_tier + newbie)")), data = d)
  an <- anova(m0, m1)
  interaction_anova[[metric]] <- list(
    df_num = as.integer(an$Df[2]),
    df_den = as.integer(an$Res.Df[2]),
    f_stat = as.numeric(an$F[2]),
    p_value = as.numeric(an[["Pr(>F)"]][2]),
    rss_reduced = as.numeric(an$RSS[1]),
    rss_full = as.numeric(an$RSS[2])
  )
}

# -----------------------------------------------------------------------------
# 5. Heterogeneous Treatment Effects (HTE): Spend-Expansion & Retention Segments
# -----------------------------------------------------------------------------
eval_hte_group <- function(sub_df, seg_label, t_mask_sub, c_mask_sub) {
  v_res <- run_welch(sub_df$visit[t_mask_sub], sub_df$visit[c_mask_sub])
  c_res <- run_welch(sub_df$conversion[t_mask_sub], sub_df$conversion[c_mask_sub])
  s_res <- run_welch(sub_df$spend[t_mask_sub], sub_df$spend[c_mask_sub])
  list(
    segment = seg_label,
    n = as.integer(nrow(sub_df)),
    treatment_n = s_res$treatment_n,
    control_n = s_res$control_n,
    visit_lift = v_res$diff,
    visit_se = v_res$se,
    visit_p = v_res$p_value,
    conversion_lift = c_res$diff,
    conversion_se = c_res$se,
    conversion_p = c_res$p_value,
    spend_lift = s_res$diff,
    spend_se = s_res$se,
    spend_ci_low = s_res$ci_low,
    spend_ci_high = s_res$ci_high,
    spend_t = s_res$t_stat,
    spend_p = s_res$p_value
  )
}

attach_holm_spend <- function(seg_list) {
  ps <- vapply(seg_list, function(x) x$spend_p, numeric(1))
  adj <- p.adjust(ps, method = "holm")
  for (i in seq_along(seg_list)) {
    seg_list[[i]]$spend_holm_p <- as.numeric(adj[i])
  }
  seg_list
}

hte_channel <- attach_holm_spend(lapply(c("Multichannel", "Web", "Phone"), function(ch) {
  sub <- d[d$channel == ch, ]
  eval_hte_group(sub, ch, sub$treated_any == 1L, sub$treated_any == 0L)
}))

hte_spend_tier <- attach_holm_spend(lapply(
  c("High_Spend_350plus", "Mid_Spend_100_349", "Low_Spend_Under100"),
  function(tier) {
    sub <- d[d$spend_tier == tier, ]
    eval_hte_group(sub, tier, sub$treated_any == 1L, sub$treated_any == 0L)
  }
))

hte_tenure <- attach_holm_spend(lapply(c(1L, 0L), function(nb) {
  sub <- d[d$newbie == nb, ]
  lbl <- if (nb == 1L) "Newbie_Customer" else "Retained_Customer"
  eval_hte_group(sub, lbl, sub$treated_any == 1L, sub$treated_any == 0L)
}))

# Affinity-targeted arm contrasts (Mens E-Mail for mens==1 vs mens==0; Womens E-Mail for womens==1 vs womens==0)
sub_m_yes <- d[d$mens == 1L & d$segment %in% c("Mens E-Mail", "No E-Mail"), ]
sub_m_no  <- d[d$mens == 0L & d$segment %in% c("Mens E-Mail", "No E-Mail"), ]
sub_w_yes <- d[d$womens == 1L & d$segment %in% c("Womens E-Mail", "No E-Mail"), ]
sub_w_no  <- d[d$womens == 0L & d$segment %in% c("Womens E-Mail", "No E-Mail"), ]
hte_affinity <- attach_holm_spend(list(
  eval_hte_group(sub_m_yes, "Mens_Arm_on_Mens_Affinity", sub_m_yes$segment == "Mens E-Mail", sub_m_yes$segment == "No E-Mail"),
  eval_hte_group(sub_m_no,  "Mens_Arm_on_NonMens",       sub_m_no$segment == "Mens E-Mail",  sub_m_no$segment == "No E-Mail"),
  eval_hte_group(sub_w_yes, "Womens_Arm_on_Womens_Affinity", sub_w_yes$segment == "Womens E-Mail", sub_w_yes$segment == "No E-Mail"),
  eval_hte_group(sub_w_no,  "Womens_Arm_on_NonWomens",       sub_w_no$segment == "Womens E-Mail",  sub_w_no$segment == "No E-Mail")
))

# -----------------------------------------------------------------------------
# Emit Full Results JSON
# -----------------------------------------------------------------------------
payload <- list(
  r_version = R.version.string,
  dataset_rows = as.integer(nrow(d)),
  arm_counts = list(
    mens_email = arm_counts[1],
    womens_email = arm_counts[2],
    no_email_control = arm_counts[3]
  ),
  srm_check = list(
    chi_square = as.numeric(unname(srm_test$statistic)),
    df = as.integer(unname(srm_test$parameter)),
    p_value = as.numeric(srm_test$p.value),
    passed = as.logical(srm_test$p.value > 0.01)
  ),
  baseline_balance_smds = balance_smds,
  ab_tests = ab_tests,
  cuped_results = cuped_results,
  interaction_anova = interaction_anova,
  hte_segments = list(
    by_channel = hte_channel,
    by_spend_tier = hte_spend_tier,
    by_tenure = hte_tenure,
    by_affinity_match = hte_affinity
  )
)

dir.create(dirname(output_json), recursive = TRUE, showWarnings = FALSE)
writeLines(to_json(payload), con = output_json)
cat(sprintf("R statistical analysis complete: %d rows -> %s\n", nrow(d), output_json))
