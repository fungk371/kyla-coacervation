"""Input-sheet planners for the lab computers.

1. Phase diagram: turn target final concentrations + stock concentrations into the
   ``Volumes`` / ``Test Solutions`` workbook used by the phase-diagram robot method
   and by ``ingest_experiment.py``.
2. %T (CDP): build the Hamilton input sheet and compute the trough water volume
   from the weighed shampoo mass.

The phase-diagram maths was reverse-engineered from the lab template
"20261116 Phase Diagram template.xlsx" (reproduced to < 1e-8 uL) and matches the
36 experiments already stored in phase_diagrams.db:

    volume_i = c_final_i * V_total / c_stock_i      (one stock per axis level)
    SW1      = V_total - sum(all other volumes)
"""
from __future__ import annotations

import io
import math
import re
from datetime import date, datetime

import numpy as np
from openpyxl import Workbook

ROW_LETTERS = "ABCDEFGH"
VOLUME_COLUMNS = ["SW1", "PS1", "PS2", "AS1", "AS2", "AS3", "ADD1"]
SOLUTION_ORDER = ["SW1", "PS1", "PS2", "AS1", "AS2", "AS3", "ADD1"]

# ---------------------------------------------------------------------------
# Phase diagram
# ---------------------------------------------------------------------------
PHASE_DEFAULTS = {
    "experiment_name": "",
    "total_volume_uL": 250.0,
    "hardness_gpg": 7.0,
    "surf_name": "13/2 SLS/CAPB pH 5.5",
    "surf_min_pct": 0.14,
    "surf_max_pct": 5.0,
    "surf_levels": 16,
    "surf_spacing": "log",
    "surf_low_levels": None,      # default: first half uses the dilute stock (AS1)
    "AS1_pct": 7.0,
    "AS2_pct": 15.0,
    "poly_name": "",
    "poly_min_pct": 0.004,
    "poly_max_pct": 0.1,
    "poly_levels": 12,
    "poly_spacing": "log",
    "poly_low_levels": None,      # default: first half uses the dilute stock (PS1)
    "PS1_pct": 0.2,
    "PS2_pct": 0.25,
    "min_pipette_uL": 4.0,
    "target_min_uL": 5.0,         # smallest volume the low stock is sized for
    "target_max_uL": 100.0,       # largest volume the high stock is sized for
    "overage_pct": 20.0,
    "poly_parent_pct": 1.2,
    "recipe_batch_g": 50.0,
}


STOCK_LABELS = {"SW1": "Water", "PS1": "Polymer stock 1", "PS2": "Polymer stock 2",
                "AS1": "Surfactant stock 1", "AS2": "Surfactant stock 2",
                "AS3": "Surfactant stock 3", "ADD1": "Additive"}
# FIS/Nexus batch or sample ids, e.g. B-20260929-01693 or S-20260828-07042
BATCH_ID_RE = re.compile(r"^[A-Z]{1,3}-\d{8}-\d{4,6}$")


def normalize_batch_id(value) -> str:
    return re.sub(r"\s+", "", str(value or "")).upper()


def _num(spec, key, minimum=None, allow_none=False):
    value = spec.get(key, PHASE_DEFAULTS.get(key))
    if value in (None, ""):
        if allow_none:
            return None
        raise ValueError(f"'{key}' is required.")
    try:
        value = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"'{key}' must be a number.") from None
    if not math.isfinite(value):
        raise ValueError(f"'{key}' must be a finite number.")
    if minimum is not None and value < minimum:
        raise ValueError(f"'{key}' must be at least {minimum:g}.")
    return value


def _levels(lo: float, hi: float, n: int, spacing: str) -> np.ndarray:
    if n < 1:
        raise ValueError("Number of levels must be at least 1.")
    if n == 1:
        return np.array([lo])
    if hi <= lo:
        raise ValueError("Maximum concentration must be larger than the minimum.")
    if spacing == "linear":
        return np.linspace(lo, hi, n)
    if lo <= 0:
        raise ValueError("Log spacing needs a minimum concentration above 0.")
    return np.geomspace(lo, hi, n)


def _split(spec, key, n, stock_low, stock_high):
    """How many of the first levels use the dilute stock."""
    value = spec.get(key)
    if value in (None, ""):
        value = n // 2
    value = int(value)
    if not 0 <= value <= n:
        raise ValueError(f"'{key}' must be between 0 and {n}.")
    if stock_high is None:
        value = n
    if stock_low is None:
        value = 0
    return value


def plan_phase(spec: dict) -> dict:
    """Calculate every well's volumes. Returns rows, warnings, errors and prep info."""
    spec = {**PHASE_DEFAULTS, **{k: v for k, v in (spec or {}).items() if v is not None}}
    errors, warnings = [], []

    total = _num(spec, "total_volume_uL", 1)
    n_surf = int(_num(spec, "surf_levels", 1))
    n_poly = int(_num(spec, "poly_levels", 1))
    surf = _levels(_num(spec, "surf_min_pct", 0), _num(spec, "surf_max_pct", 0),
                   n_surf, spec["surf_spacing"])
    poly = _levels(_num(spec, "poly_min_pct", 0), _num(spec, "poly_max_pct", 0),
                   n_poly, spec["poly_spacing"])

    stocks = {}
    for key in ("PS1", "PS2", "AS1", "AS2"):
        value = _num(spec, f"{key}_pct", 0, allow_none=True)
        stocks[key] = value if value and value > 0 else None

    surf_low = _split(spec, "surf_low_levels", n_surf, stocks["AS1"], stocks["AS2"])
    poly_low = _split(spec, "poly_low_levels", n_poly, stocks["PS1"], stocks["PS2"])

    def stock_for(index, n_low, low_key, high_key):
        key = low_key if index < n_low else high_key
        if not stocks[key]:
            raise ValueError(f"{key} concentration is needed for level {index + 1}.")
        return key

    rows = []
    for pi, c_poly in enumerate(poly):
        pkey = stock_for(pi, poly_low, "PS1", "PS2")
        for si, c_surf in enumerate(surf):
            skey = stock_for(si, surf_low, "AS1", "AS2")
            vol = dict.fromkeys(VOLUME_COLUMNS, 0.0)
            vol[pkey] = c_poly * total / stocks[pkey]
            vol[skey] = c_surf * total / stocks[skey]
            vol["SW1"] = total - sum(v for k, v in vol.items() if k != "SW1")
            index = len(rows)
            col, row = divmod(index % 96, 8)
            rows.append({
                "plate": index // 96 + 1,
                "well": f"{ROW_LETTERS[row]}{col + 1}",
                "surf_pct": float(c_surf), "poly_pct": float(c_poly),
                "surf_stock": skey, "poly_stock": pkey, **vol,
            })

    negative = [r for r in rows if r["SW1"] < -1e-9]
    if negative:
        errors.append(f"{len(negative)} well(s) need more than {total:g} uL of stock "
                      f"(water would be negative). Use more concentrated stocks.")
    small = sorted({round(r[k], 3) for r in rows for k in ("PS1", "PS2", "AS1", "AS2")
                    if 0 < r[k] < spec["min_pipette_uL"]})
    if small:
        warnings.append(f"Smallest stock volumes are below {spec['min_pipette_uL']:g} uL "
                        f"({', '.join(f'{v:g}' for v in small[:4])} ...). Use a more dilute "
                        "low stock or raise the minimum concentration.")

    target_min = _num(spec, "target_min_uL", 0.1)
    target_max = _num(spec, "target_max_uL", 1)
    suggestions = {
        "AS1_pct": round(surf[0] * total / target_min, 4),
        "PS1_pct": round(poly[0] * total / target_min, 4),
        "AS2_pct_min": round(surf[-1] * total / target_max, 4),
        "PS2_pct_min": round(poly[-1] * total / target_max, 4),
        "note": (f"Low stock sized so the first level is {target_min:g} uL; high stock "
                 f"must be at least this concentration to keep the last level <= {target_max:g} uL."),
    }
    for key, minimum in (("AS2", "AS2_pct_min"), ("PS2", "PS2_pct_min")):
        if stocks[key] and stocks[key] < suggestions[minimum]:
            warnings.append(f"{key} is {stocks[key]:g}% but at least "
                            f"{suggestions[minimum]:g}% keeps volumes <= {target_max:g} uL.")

    ids = {k: normalize_batch_id(spec.get(f"{k}_id")) for k in SOLUTION_ORDER}
    used = {k for k in VOLUME_COLUMNS if k != "SW1" and any(r[k] > 0 for r in rows)}
    for key in sorted(used):
        if not ids[key]:
            warnings.append(f"{key} ({STOCK_LABELS[key]}) has no Batch ID. Paste the FIS/Nexus "
                            "batch so the stock is traceable.")
    for key, value in ids.items():
        if value and not BATCH_ID_RE.match(value):
            warnings.append(f"{key}: '{value}' does not look like a batch id (expected e.g. "
                            "B-20260929-01693).")
    seen = {}
    for key, value in ids.items():
        if value:
            seen.setdefault(value, []).append(key)
    for value, keys in seen.items():
        if len(keys) > 1 and set(keys) != {"PS1", "PS2"} and set(keys) != {"AS1", "AS2"}:
            warnings.append(f"{' and '.join(keys)} share the same Batch ID {value}.")

    totals = {k: sum(r[k] for r in rows) for k in VOLUME_COLUMNS}
    overage = 1 + _num(spec, "overage_pct", 0) / 100
    prep = {k: {"total_uL": round(v, 1), "with_overage_mL": round(v * overage / 1000, 2)}
            for k, v in totals.items() if v > 0}

    return {
        "rows": rows, "errors": errors, "warnings": warnings, "suggestions": suggestions,
        "stocks": stocks, "ids": ids, "surf_levels": surf.tolist(), "poly_levels": poly.tolist(),
        "surf_low_levels": surf_low, "poly_low_levels": poly_low,
        "n_wells": len(rows), "n_plates": math.ceil(len(rows) / 96),
        "total_volume_uL": total, "prep": prep, "recipes": stock_recipes(spec, stocks),
        "spec": spec,
    }


def dilution_recipe(parent_pct: float, target_pct: float, batch_g: float) -> dict:
    """Grams of parent solution + diluent for one stock (w/w, aqueous)."""
    if parent_pct <= 0 or target_pct <= 0:
        raise ValueError("Concentrations must be above 0.")
    if target_pct > parent_pct:
        raise ValueError(f"Target {target_pct:g}% is stronger than the parent {parent_pct:g}%.")
    parent_g = batch_g * target_pct / parent_pct
    return {"parent_g": round(parent_g, 3), "diluent_g": round(batch_g - parent_g, 3)}


def stock_recipes(spec: dict, stocks: dict) -> list[dict]:
    batch = _num(spec, "recipe_batch_g", 0.1)
    out = []
    parents = {"AS2": None, "AS1": stocks.get("AS2"),
               "PS1": spec.get("poly_parent_pct"), "PS2": spec.get("poly_parent_pct")}
    for key in ("AS2", "AS1", "PS1", "PS2"):
        target = stocks.get(key)
        if not target:
            continue
        parent = parents[key]
        entry = {"stock": key, "target_pct": target, "batch_g": batch}
        if parent in (None, ""):
            entry["note"] = "Use as supplied / neat blend (no dilution)."
        else:
            try:
                entry.update(dilution_recipe(float(parent), target, batch), parent_pct=float(parent))
            except ValueError as exc:
                entry["note"] = str(exc)
        out.append(entry)
    return out


def blend_recipe(components: list[dict], batch_g: float) -> dict:
    """Raw-material grams for a surfactant blend, e.g. 13% SLS + 2% CAPB actives."""
    lines, used = [], 0.0
    for comp in components:
        raw, target = float(comp["raw_active_pct"]), float(comp["target_active_pct"])
        if raw <= 0 or target <= 0:
            raise ValueError(f"{comp.get('name', 'Component')}: actives must be above 0.")
        grams = batch_g * target / raw
        used += grams
        lines.append({"name": comp.get("name", ""), "raw_g": round(grams, 3)})
    water = batch_g - used
    if water < 0:
        raise ValueError("The raw materials exceed the batch mass; use a larger batch or "
                         "more concentrated raw materials.")
    total_active = sum(float(c["target_active_pct"]) for c in components)
    return {"components": lines, "water_g": round(water, 3), "total_active_pct": total_active}


def phase_design_csv(plan: dict) -> str:
    cols = ["plate", "well", "surf_pct", "poly_pct", *VOLUME_COLUMNS]
    out = [",".join(cols)]
    for r in plan["rows"]:
        out.append(",".join(str(r[c]) if isinstance(r[c], str) else f"{r[c]:.6g}" for c in cols))
    return "\n".join(out) + "\n"


def build_phase_workbook(plan: dict) -> bytes:
    """Workbook with the exact two sheets of the lab template."""
    if plan["errors"]:
        raise ValueError(plan["errors"][0])
    spec = plan["spec"]
    wb = Workbook()
    ws = wb.active
    ws.title = "Volumes"
    ws.append(VOLUME_COLUMNS)
    for r in plan["rows"]:
        ws.append([r[c] for c in VOLUME_COLUMNS])

    sol = wb.create_sheet("Test Solutions")
    sol.append(["Solution", "Nexus_ID", "Description", "Concentration", "Units"])
    surf_desc = spec["surf_name"] or "Surfactant name"
    poly_desc = spec["poly_name"] or "Polymer name"
    stocks = plan["stocks"]
    entries = {
        "SW1": (f"water ({spec['hardness_gpg']:g} gpg)", spec["hardness_gpg"], "gpg"),
        "PS1": (poly_desc, stocks["PS1"], "%"), "PS2": (poly_desc, stocks["PS2"], "%"),
        "AS1": (surf_desc, stocks["AS1"], "%"), "AS2": (surf_desc, stocks["AS2"], "%"),
        "AS3": (None, None, None), "ADD1": (None, None, None),
    }
    for key in SOLUTION_ORDER:
        desc, conc, units = entries[key]
        sol.append([key, plan["ids"].get(key) or None, desc, conc, units])
    for sheet, widths in ((ws, 14), (sol, 22)):
        for col in sheet.columns:
            sheet.column_dimensions[col[0].column_letter].width = widths
    sol.column_dimensions["C"].width = 34
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# %T (CDP) Hamilton input sheet
# ---------------------------------------------------------------------------
PT_HEADERS = [
    "Trough Position", "BatchID", "SampleID", "Description", "Hardness", "Sample Key",
    "HHS Shake Speed (rpm)", "HHS Shake Time (sec)", "HHS Shake Temp (C)", "Plate",
    "Sample Weight (g)", "Sample Ratio", "Water Ratio", "Water Volume (mL)",
    "Sample plus Water ", "Formula Fraction", None, "SpectraMax Protocol",
    "SpectraMax Temperature (C)", "prep date", None, "SDA file", None, "Notes",
]
PT_MAX_TROUGHS = 12            # Loop_ReadingXLS loops over 12 troughs in the HSL
PT_TROUGH_LIMIT_ML = 40.0      # HSL aborts when sample weight + water volume >= 40
# 4 channels x 12 columns of the hard-coded formula_vol[] steps in the HSL (inferred)
PT_FORMULA_USE_ML = sum(12 * start - step * 66
                        for start, step in ((270, 13), (121, 6), (52, 3), (17.5, 1.5))) / 1000

PT_DEFAULTS = {"hardness": 7, "shake_rpm": 500, "shake_sec": 60, "shake_temp_c": 40,
               "plate": 1, "protocol": "600nm 37C single read", "read_temp_c": 37,
               "sample_ratio": 1.0, "water_ratio": 1.0}


def _as_number(value):
    """'7' -> 7, '37.5' -> 37.5; leaves non-numeric text unchanged."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return value
    return int(number) if number.is_integer() else number


def plan_pt(samples: list[dict], defaults: dict | None = None) -> dict:
    """Compute trough water volumes and validate. Water mL = shampoo g * water/sample ratio."""
    d = {**PT_DEFAULTS, **(defaults or {})}
    rows, errors, warnings = [], [], []
    if not samples:
        errors.append("Add at least one sample.")
    if len(samples) > PT_MAX_TROUGHS:
        errors.append(f"The method reads at most {PT_MAX_TROUGHS} troughs per run.")
    for i, s in enumerate(samples[:PT_MAX_TROUGHS], start=1):
        label = s.get("sample_id") or f"Trough_{i:02d}"
        try:
            weight = float(s.get("weight_g"))
            sr = float(s.get("sample_ratio") or d["sample_ratio"])
            wr = float(s.get("water_ratio") or d["water_ratio"])
        except (TypeError, ValueError):
            errors.append(f"{label}: sample weight (g) and ratios must be numbers.")
            continue
        if weight <= 0 or sr <= 0 or wr <= 0:
            errors.append(f"{label}: weight and ratios must be above 0.")
            continue
        water = round(weight * wr / sr, 3)
        total = weight + water
        if total >= PT_TROUGH_LIMIT_ML:
            errors.append(f"{label}: {total:.2f} mL in the trough; the method aborts at "
                          f"{PT_TROUGH_LIMIT_ML:g} mL.")
        elif total < PT_FORMULA_USE_ML * 1.5:
            warnings.append(f"{label}: only {total:.2f} mL prepared. The method draws about "
                            f"{PT_FORMULA_USE_ML:.2f} mL per sample (inferred from the HSL "
                            "volume steps), so dead volume may run short.")
        if not s.get("batch_id"):
            warnings.append(f"{label}: no BatchID (Nexus lookup needs one).")
        rows.append({
            "trough": f"Trough_{i:02d}", "batch_id": s.get("batch_id") or None,
            "sample_id": s.get("sample_id") or None, "description": s.get("description") or None,
            "hardness": _as_number(s.get("hardness", d["hardness"])),
            "shake_rpm": int(s.get("shake_rpm") or d["shake_rpm"]),
            "shake_sec": int(s.get("shake_sec") or d["shake_sec"]),
            "shake_temp_c": int(s.get("shake_temp_c") or d["shake_temp_c"]),
            "plate": int(s.get("plate") or d["plate"]), "weight_g": weight,
            "sample_ratio": sr, "water_ratio": wr, "water_ml": water, "total_ml": round(total, 3),
            "protocol": s.get("protocol") or d["protocol"],
            "read_temp_c": _as_number(s.get("read_temp_c") or d["read_temp_c"]),
            "prep_date": s.get("prep_date") or d.get("prep_date"), "notes": s.get("notes") or None,
        })
    return {"rows": rows, "errors": errors, "warnings": warnings}


def build_pt_workbook(plan: dict) -> bytes:
    if plan["errors"]:
        raise ValueError(plan["errors"][0])
    wb = Workbook()
    ws = wb.active
    ws.title = "Sheet1"          # the HSL opens "Sheet1$"
    ws.append(PT_HEADERS)
    for r in plan["rows"]:
        prep = r["prep_date"]
        if isinstance(prep, str) and prep:
            prep = datetime.strptime(prep, "%Y-%m-%d")
        ws.append([r["trough"], r["batch_id"], r["sample_id"], r["description"], r["hardness"],
                   None, r["shake_rpm"], r["shake_sec"], r["shake_temp_c"], r["plate"],
                   r["weight_g"], r["sample_ratio"], r["water_ratio"], r["water_ml"], None, None,
                   None, r["protocol"], r["read_temp_c"], prep or date.today(), None, None, None,
                   r["notes"]])
    for letter, width in (("A", 15), ("B", 18), ("C", 28), ("D", 42), ("R", 24), ("X", 60)):
        ws.column_dimensions[letter].width = width
    for cell in ws["T"][1:]:
        cell.number_format = "mm-dd-yy"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
