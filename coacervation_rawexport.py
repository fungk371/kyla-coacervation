"""Raw %T points behind a plot: one row per well and read, for Excel or CSV."""

import io
import re

import numpy as np
import pandas as pd

BATCH_RE = re.compile(r"B-\d{8}-\d{3,6}")

COLUMNS = ["Sample", "Batch ID", "Source file", "Run tab", "Trough", "Well", "Dilution step",
           "Formula fraction", "Dilution (1:X)", "Time (min)", "Temperature (C)", "%T", "Absorbance",
           "Excluded from analysis"]

ABOUT = [
    ("What this is", "Every well and every read of the plotted samples, exactly as measured by the SpectraMax."),
    ("%T", "Percent transmittance at 600 nm."),
    ("Absorbance", "A = 2 - log10(%T)."),
    ("Dilution (1:X)", "Parts water per part solution. 1:1 is the most concentrated well."),
    ("Formula fraction", "Share of the well that is the diluted solution (0.5 = 1:1)."),
    ("Excluded from analysis", "Yes = a well flagged as bad in Manage data. It is kept here but left out of the plot, AUC and fingerprint."),
]


def batch_id_from(*texts):
    for text in texts:
        found = BATCH_RE.search(str(text or ""))
        if found:
            return found.group(0)
    return ""


def sample_rows(frame, sample, batch_id, filename, sheet, trough, excluded=()):
    """Raw rows of one sample (one trough of one run)."""
    sub = frame[frame["trough"] == trough]
    pct = pd.to_numeric(sub["transmission_pct"], errors="coerce")
    frac = pd.to_numeric(sub["formula_fraction"], errors="coerce")
    with np.errstate(divide="ignore", invalid="ignore"):
        absorbance = 2 - np.log10(pct.where(pct > 0))
        ratio = 1 / frac.where(frac > 0) - 1
    skipped = {str(w).strip().upper() for w in excluded}
    if "dilution_index" in sub.columns:
        step = sub["dilution_index"].to_numpy()
    else:  # processed curves (for example Dow CSVs) have no well plate: number the points from most concentrated
        step = (frac.groupby(sub["timepoint_minutes"]).rank(ascending=False, method="first") - 1).astype(int).to_numpy()
    out = pd.DataFrame({
        "Sample": sample, "Batch ID": batch_id, "Source file": filename, "Run tab": sheet or "",
        "Trough": int(trough), "Well": sub["well"].to_numpy(), "Dilution step": step,
        "Formula fraction": frac.round(6).to_numpy(), "Dilution (1:X)": ratio.round(3).to_numpy(),
        "Time (min)": sub["timepoint_minutes"].to_numpy(), "Temperature (C)": sub["temperature_c"].to_numpy(),
        "%T": pct.round(3).to_numpy(), "Absorbance": absorbance.round(4).to_numpy(),
        "Excluded from analysis": ["Yes" if str(w).strip().upper() in skipped else "" for w in sub["well"]],
    })
    return out.sort_values(["Time (min)", "Dilution step"], kind="stable")[COLUMNS]


def to_csv(table):
    return table.to_csv(index=False).encode("utf-8-sig")


def to_xlsx(table, samples, summary=None):
    """Workbook: raw data, one row per sample, optional summary table, and a short explanation."""
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        table.to_excel(writer, sheet_name="Raw data", index=False)
        pd.DataFrame(samples).to_excel(writer, sheet_name="Samples", index=False)
        if summary:
            pd.DataFrame(summary).to_excel(writer, sheet_name="Summary", index=False)
        pd.DataFrame(ABOUT, columns=["Item", "Detail"]).to_excel(writer, sheet_name="About", index=False)
        for name, sheet in writer.sheets.items():
            sheet.freeze_panes = "A2"
            for column in sheet.columns:
                width = max(len(str(cell.value)) if cell.value is not None else 0 for cell in column[:200])
                sheet.column_dimensions[column[0].column_letter].width = min(max(10, width + 2), 60)
    return buffer.getvalue()
