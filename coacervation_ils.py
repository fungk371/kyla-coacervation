"""Carbopol 980 ILS workbook import + correlation of ILS attributes with lab descriptors.

The workbook has a Product Information sheet (product name -> Nexus batch #), Wet ILS and Dry ILS
sheets (one row per product, 0-10 scores) and several summary sheets. Rows are stored in the
performance store as kind "ils", keyed by batch_id, so they join to %T samples and Lasentec
records that carry the same Nexus batch id.
"""
from __future__ import annotations

import math
import re

import numpy as np

import coacervation_perf as cperf

_trapz = getattr(np, "trapezoid", None) or np.trapz

POLYMERS = {"J": "JR30M", "T": "AM:Triquat", "R": "C500", "X": "Excel guar"}
_NAME_RE = re.compile(r"BC128M\s+([JTRX])(\d+)s\s+(\d\d)C980", re.I)

_WET = [
    ("thickness in hand", "Wet: Thickness in hand"),
    ("spreading in hand", "Wet: Ease of spreading (hand)"),
    ("spreading on hair", "Wet: Ease of spreading (hair)"),
    ("opacity", "Wet: Opacity"),
    ("ease of lathering", "Wet: Ease of lathering"),
    ("creaminess", "Wet: Lather creaminess"),
    ("amount of lather", "Wet: Lather amount"),
    ("rinse drag", "Wet: Rinse drag count"),
    ("clean feel", "Wet: Clean feel"),
    ("wet slip", "Wet: Slip / conditioned feel"),
    ("visual alignment", "Wet: Visual alignment"),
    ("wide tooth", "Wet: Detangling, wide tooth"),
    ("fine tooth", "Wet: Detangling, fine tooth"),
]
_DRY = [
    ("clumping", "Dry: Hair clumping"),
    ("combing body", "Dry: Ease of combing (body)"),
    ("combing tips", "Dry: Ease of combing (tips)"),
    ("smooth look", "Dry: Smooth look"),
    ("smooth surface", "Dry: Smooth surface feel"),
    ("inter fiber", "Dry: Smooth inter-fiber feel"),
    ("volume", "Dry: Volume / fullness"),
    ("clean shine", "Dry: Clean shine"),
    ("clean feel", "Dry: Clean feel"),
    ("moisturized", "Dry: Moisturized feel"),
]


def _short(header, table):
    h = re.sub(r"\s+", " ", str(header or "")).lower()
    for key, name in table:
        if key in h:
            return name
    return None


def _num(v):
    try:
        f = float(v)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def parse_workbook(src) -> list[dict]:
    import openpyxl

    wb = openpyxl.load_workbook(src, read_only=True, data_only=True)
    batch = {}
    for r in wb["Product Information"].iter_rows(values_only=True):
        if r and isinstance(r[1], str) and isinstance(r[2], str) and r[2].startswith("B-"):
            batch[r[1].strip()] = r[2].strip()
    rows = {}

    def sheet(name, table, name_col, first_col):
        ws = wb[name]
        header = None
        for r in ws.iter_rows(values_only=True):
            if header is None:
                if r and isinstance(r[0], str) and r[0].strip().lower().startswith("product"):
                    header = [_short(c, table) for c in r]
                continue
            prod = (r[name_col] or "")
            prod = prod.strip() if isinstance(prod, str) else ""
            if prod not in batch:
                continue
            row = rows.setdefault(prod, {})
            for i, col in enumerate(header):
                if col and i < len(r):
                    v = _num(r[i])
                    if v is not None:
                        row[col] = v
            if name == "Wet ILS" and len(r) > 1 and isinstance(r[1], str):
                row["Wet tress #"] = r[1].strip()

    sheet("Wet ILS", _WET, 0, 2)
    sheet("Dry ILS", _DRY, 0, 1)
    out = []
    for prod, vals in rows.items():
        m = _NAME_RE.search(prod)
        rec = {"batch_id": batch[prod], "product_name": prod,
               "polymer": POLYMERS.get(m.group(1).upper(), "") if m else "",
               "c980_pct": {"00": 0.0, "01": 0.1, "02": 0.2}.get(m.group(3), None) if m else None}
        rec.update(vals)
        out.append(rec)
    return out


def ingest_workbook(src, filename="") -> dict:
    rows = parse_workbook(src)
    if not rows:
        raise ValueError("No ILS products found: expected Product Information + Wet ILS + Dry ILS sheets.")
    return cperf.ingest_rows("ils", rows, filename=filename, batch_col="batch_id")


# --------------------------------------------------------------------------- #
# Lab descriptors per batch id
# --------------------------------------------------------------------------- #
def curve_descriptors(x, y) -> dict:
    """%T-vs-dilution descriptors from one curve (x = dilution 1:X, y = %T)."""
    x = np.asarray(x, float)
    y = np.asarray(y, float)
    ok = np.isfinite(x) & np.isfinite(y) & (x >= 1)
    x, y = x[ok], y[ok]
    if len(x) < 4:
        return {}
    o = np.argsort(x)
    x, y = x[o], y[o]
    lx = np.log10(x)
    out = {"%T: minimum %T": float(y.min())}

    def at(d):
        return float(np.interp(np.log10(d), lx, y)) if lx[0] <= np.log10(d) <= lx[-1] else None

    for d in (2, 5, 10, 20):
        v = at(d)
        if v is not None:
            out[f"%T at 1:{d}"] = v

    def area(lo, hi):
        m = (x >= lo) & (x <= hi)
        if m.sum() < 3:
            return None
        return float(_trapz((100 - y[m]) / 100, np.log10(x[m])))

    for lo, hi in ((1, 20), (4.5, 21)):
        v = area(lo, hi)
        if v is not None:
            out[f"%T: turbidity area 1:{lo:g}-1:{hi:g}"] = v
    for thr in (50, 70):
        clear = np.where(y >= thr)[0]
        if len(clear):
            out[f"%T: dilution to reach {thr}%T"] = float(x[clear[0]])
    return out


def _spearman(x, y):
    from scipy import stats

    x = np.asarray(x, float)
    y = np.asarray(y, float)
    if len(x) < 4 or np.ptp(x) == 0 or np.ptp(y) == 0:
        return None, None
    r, p = stats.spearmanr(x, y)
    return (float(r), float(p)) if math.isfinite(r) else (None, None)
