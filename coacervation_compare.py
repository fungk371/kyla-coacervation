"""Join %T, Lasentec, ILS, PTL and lather data by Nexus Batch ID and correlate them."""
from __future__ import annotations

import math
import re

import numpy as np

import coacervation_ils as cils
import coacervation_perf as cperf

GROUPS = ["%T", "Lasentec", "ILS", "PTL", "Lather"]
SPIKED_RE = re.compile(r"\bHG\b|hexylene", re.I)
DOSE_RE = re.compile(r"(?<!\d)(\d{2})\s*C980", re.I)


def perf_label(kind: str, attr: str) -> str:
    if kind == "ils":
        return attr if attr.startswith(("Wet:", "Dry:")) else "ILS: " + attr
    if kind == "lather":
        return attr if attr.lower().startswith("lather") else "Lather: " + attr
    return "PTL: " + attr


def dose_from_text(*texts) -> float | None:
    for t in texts:
        m = DOSE_RE.search(str(t or ""))
        if m:
            return int(m.group(1)) / 10.0
    return None


def is_spiked(*texts) -> bool:
    return bool(SPIKED_RE.search(" ".join(str(t or "") for t in texts)))


def mean_dicts(dicts: list) -> dict:
    keys = []
    for d in dicts:
        for k in d:
            if k not in keys:
                keys.append(k)
    out = {}
    for k in keys:
        vals = [d[k] for d in dicts if isinstance(d.get(k), (int, float)) and math.isfinite(d[k])]
        if vals:
            out[k] = sum(vals) / len(vals)
    return out


def build_rows(batch_ids: list, pct_by_batch: dict, las_by_batch: dict) -> tuple[list, dict]:
    """One row per batch with every measurement; returns (rows, {group: [columns]})."""
    groups = {g: [] for g in GROUPS}
    rows = []
    for b in batch_ids:
        pct = pct_by_batch.get(b, {})
        las = las_by_batch.get(b, [])
        row = {"batch_id": b, "name": pct.get("name", ""), "polymer": pct.get("polymer", ""),
               "chassis": pct.get("chassis", ""), "c980_pct": pct.get("dose"),
               "n_pct": pct.get("n", 0), "n_las": len(las)}
        for k, v in (pct.get("values") or {}).items():
            row[k] = v
            if k not in groups["%T"]:
                groups["%T"].append(k)
        for k, v in las_values(las).items():
            row[k] = v
            if k not in groups["Lasentec"]:
                groups["Lasentec"].append(k)
        for kind, g in (("ils", "ILS"), ("ptl", "PTL"), ("lather", "Lather")):
            vals, n = cperf.batch_values(kind, b)
            row["n_" + kind] = n
            for attr, v in vals.items():
                lab = perf_label(kind, attr)
                row[lab] = v
                if lab not in groups[g]:
                    groups[g].append(lab)
            if n:
                srcs = [r for r in cperf.all_rows(kind) if cperf._norm_batch(r.get("batch_id")) == cperf._norm_batch(b)]
                if not row["name"]:
                    row["name"] = next((r.get("name") for r in srcs if r.get("name")), "")
                if not row["polymer"]:
                    row["polymer"] = next((r.get("polymer") for r in srcs if r.get("polymer")), "")
                if row["c980_pct"] is None:
                    row["c980_pct"] = next((r.get("c980_pct") for r in srcs if r.get("c980_pct") is not None), None)
        if not row["name"]:
            row["name"] = b
        rows.append(row)
    return rows, groups


def las_values(records: list) -> dict:
    """Lasentec metrics per batch, split by water type when the record says so."""
    buckets = {}
    for rec in records:
        chassis = str(rec.get("chassis") or "") + " " + str(rec.get("name") or "")
        water = " (7 gpg)" if "7 gpg" in chassis else (" (DI water)" if re.search(r"\bDI\b", chassis) else "")
        m = rec.get("metrics") or {}
        d = buckets.setdefault(water, [])
        d.append({"% counts > 30 \u00b5m": m.get("frac_gt30"), "% counts > 10 \u00b5m": m.get("frac_gt10"),
                  "mode chord (\u00b5m)": m.get("peak_um")})
    out = {}
    for water, ds in buckets.items():
        for k, v in mean_dicts(ds).items():
            out[f"Lasentec{water}: {k}"] = v
    return out


# ---------------------------------------------------------------- correlation
def _num(v):
    return cils._num(v)


def transform(rows: list, cols: list, mode: str) -> list:
    """raw | delta (dose minus own 0% control) | centered (polymer mean removed)."""
    if mode == "raw":
        return rows
    by_poly = {}
    for r in rows:
        by_poly.setdefault(r.get("polymer") or "?", []).append(r)
    out = []
    for grp in by_poly.values():
        ctrl = next((g for g in grp if g.get("c980_pct") == 0), None)
        for g in grp:
            n = dict(g)
            if mode == "delta":
                if ctrl is None or g is ctrl:
                    continue
                for c in cols:
                    a, b = _num(g.get(c)), _num(ctrl.get(c))
                    n[c] = a - b if a is not None and b is not None else None
            else:
                if len(grp) < 2:
                    continue
                for c in cols:
                    vals = [_num(x.get(c)) for x in grp if _num(x.get(c)) is not None]
                    a = _num(g.get(c))
                    n[c] = a - sum(vals) / len(vals) if vals and a is not None else None
            out.append(n)
    return out


def available_modes(rows: list) -> dict:
    by_poly = {}
    for r in rows:
        by_poly.setdefault(r.get("polymer") or "?", []).append(r)
    delta = sum(1 for grp in by_poly.values() if any(g.get("c980_pct") == 0 for g in grp)
                for g in grp if g.get("c980_pct") not in (None, 0)) >= 4
    centered = sum(len(grp) for grp in by_poly.values() if len(grp) >= 2) >= 4
    return {"raw": True, "delta": delta, "centered": centered}


def correlation_cells(rows: list, x_cols: list, y_cols: list, mode: str) -> list:
    t = transform(rows, x_cols + y_cols, mode)
    cells = []
    for xc in x_cols:
        for yc in y_cols:
            if xc == yc:
                continue
            pts = [(_num(r.get(xc)), _num(r.get(yc))) for r in t]
            pts = [p for p in pts if p[0] is not None and p[1] is not None]
            rho, p = cils._spearman([a for a, _ in pts], [b for _, b in pts]) if pts else (None, None)
            cells.append({"x": xc, "y": yc, "rho": rho, "p": p, "n": len(pts)})
    return cells
