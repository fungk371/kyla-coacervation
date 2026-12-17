"""Nexus 'Beauty ANA PercentT Coacervation Profile' parameter definitions.

Port of server/nexus/params.ts. The paramid strings are the exact strings
stored in Nexus (checked against cdl_stc_prod.silver_nexus.nexus_all_test_results_dim);
do not reword them.
"""
from __future__ import annotations

PARAMLIST_ID = "Beauty ANA PercentT Coacervation Profile"
REPORTABLE = {"variantId": "Reportable", "paramListVersionId": "2"}
PREPARATION = {"variantId": "Preparation", "paramListVersionId": "1"}

ALL_TIMEPOINTS = (0, 3, 5, 10, 15)

# "fast" = single read (0 min); "full" = kinetics (0, 3, 5, 10, 15 min)
TIMEPOINTS_BY_MODE = {"fast": (0,), "full": ALL_TIMEPOINTS}
DEFAULT_MODE = "fast"

# app fingerprint key -> Nexus paramid prefix
METRICS = {
    "auc_1_10": "AUC (1:1 to 1:10 dilution window)",
    "auc_1_20": "AUC (1:1 to 1:20 dilution window)",
    "auc_full": "Full AUC",
    "breadth": "Coacervation Breadth (clear onset)",
    "onset_ratio": "Dilution ratio Coacervation Onset",
    "clear_ratio": "Dilution ratio Coacervation Cl Dil",
    "min_t_ratio": "Dilution ratio at minimum %T",
    "min_t": "Minimum %T",
    "max_abs": "Maximum Absorbance",
    "max_abs_ratio": "Dilution Ratio Maximum Absorbance",
}
METRIC_KEYS = tuple(METRICS)


def normalize_mode(mode) -> str:
    """Return 'fast' or 'full'; anything unknown falls back to the default."""
    m = str(mode or "").strip().lower()
    return m if m in TIMEPOINTS_BY_MODE else DEFAULT_MODE


def timepoints_for(mode) -> tuple:
    return TIMEPOINTS_BY_MODE[normalize_mode(mode)]


def param_id(metric: str, t: int) -> str:
    return f"{METRICS[metric]} {t}Min"


def expected_value_count(mode) -> int:
    """fast = 10, full = 50."""
    return len(METRIC_KEYS) * len(timepoints_for(mode))
