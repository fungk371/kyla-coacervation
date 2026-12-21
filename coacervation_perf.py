"""Performance-data store (ILS, PTL, Lather) keyed by Nexus Batch ID.

Every row carries a canonical ``batch_id`` plus a stable ``_id`` and the ``_source`` file it came
from, so several uploads (for example the six-polymer tRL screen and the Carbopol 980 study) live
side by side. Rows can be re-linked to a different Batch ID, renamed or deleted, and Batch IDs are
what tie a formula's ILS / PTL / lather data to its %T curve, Lasentec records and experimental sets.
"""
from __future__ import annotations

import io
import json
import math
import uuid
from pathlib import Path

import pandas as pd

STORE = Path("perf_data_store.json")
KINDS = ("ils", "ptl", "lather", "consumer")
META = ("_id", "_source")

_BATCH_HINTS = ["batch_id", "batch id", "batchid", "batch #", "batch", "nexus_id",
                "nexus id", "sample_id", "sample id", "formula", "formula_id"]
_NAME_HINTS = ["name", "sample name", "product name", "product_name", "product", "sample", "description", "formula"]

TEMPLATES = {
    "ils": ["Batch ID", "Sample name", "Wet: Slip / conditioned feel", "Wet: Ease of lathering", "Wet: Lather creaminess",
            "Wet: Lather amount", "Wet: Rinse drag count", "Wet: Clean feel", "Wet: Visual alignment",
            "Wet: Detangling, wide tooth", "Wet: Detangling, fine tooth", "Dry: Hair clumping", "Dry: Ease of combing (body)",
            "Dry: Ease of combing (tips)", "Dry: Smooth look", "Dry: Smooth surface feel", "Dry: Smooth inter-fiber feel",
            "Dry: Volume / fullness", "Dry: Clean shine", "Dry: Clean feel", "Dry: Moisturized feel", "Notes"],
    "ptl": ["Batch ID", "Sample name", "SACS dry friction", "SACS wet friction", "DRF initial", "DRF middle", "DRF final",
            "IFF", "Notes"],
    "lather": ["Batch ID", "Sample name", "Lather height (cm)", "Lather amount (oz)", "Mounding (1-5)", "Bubble size (1-5)",
               "Creaminess visual (1-5)", "Creaminess feel (1-5)", "Notes"],
    "consumer": ["Batch ID", "Sample name", "Score", "Notes"],
}


# ------------------------------------------------------------------ storage
def _uid() -> str:
    return uuid.uuid4().hex[:10]


def _upgrade(d: dict) -> bool:
    """Give legacy rows stable ids / sources / batch ids (older stores kept one dataset per kind)."""
    changed = False
    for kind, ds in d.items():
        if not isinstance(ds, dict):
            continue
        legacy_bc = ds.get("batch_col") or ""
        for r in ds.get("rows", []):
            if "batch_id" not in r:
                r["batch_id"] = (r.get(legacy_bc) if legacy_bc else "") or ""
                changed = True
            if "name" not in r:
                r["name"] = r.get("product_name") or ""
                changed = True
            if "_id" not in r:
                r["_id"] = _uid()
                changed = True
            if "_source" not in r:
                r["_source"] = ds.get("filename") or "earlier upload"
                changed = True
    return changed


def _load() -> dict:
    if STORE.exists():
        try:
            d = json.loads(STORE.read_text(encoding="utf-8"))
            if not isinstance(d, dict):
                return {}
            if _upgrade(d):
                _save(d)
            return d
        except Exception:  # noqa: BLE001
            return {}
    return {}


def _save(d: dict) -> None:
    STORE.write_text(json.dumps(d, indent=1), encoding="utf-8")


def _isnum(v) -> bool:
    if isinstance(v, bool):
        return False
    try:
        return math.isfinite(float(v))
    except (TypeError, ValueError):
        return False


def _norm_batch(v) -> str:
    return str(v or "").strip().lower()


def detect_batch_col(columns: list) -> str:
    low = {str(c).lower().strip(): c for c in columns}
    for hint in _BATCH_HINTS:
        if hint in low:
            return low[hint]
    for c in columns:
        if "batch" in str(c).lower():
            return c
    return ""


def _detect_name_col(columns: list, skip: str) -> str:
    low = {str(c).lower().strip(): c for c in columns if c != skip}
    for hint in _NAME_HINTS:
        if hint in low:
            return low[hint]
    return ""


def _rows(kind: str) -> list:
    """Rows for a kind; the older single-dataset store format is upgraded on the fly."""
    ds = _load().get(kind) or {}
    legacy_bc = ds.get("batch_col") or ""
    out = []
    for r in ds.get("rows", []):
        r = dict(r)
        if "batch_id" not in r and legacy_bc and legacy_bc in r:
            r["batch_id"] = r.get(legacy_bc) or ""
        if "name" not in r and r.get("product_name"):
            r["name"] = r["product_name"]
        r.setdefault("batch_id", "")
        r.setdefault("name", "")
        r.setdefault("_id", _uid())
        r.setdefault("_source", ds.get("filename") or "earlier upload")
        out.append(r)
    return out


def _write(kind: str, rows: list) -> None:
    d = _load()
    d[kind] = {"kind": kind, "rows": rows}
    _save(d)


def all_rows(kind: str) -> list:
    return _rows(kind)


def sources(kind: str) -> list:
    seen = {}
    for r in _rows(kind):
        seen[r["_source"]] = seen.get(r["_source"], 0) + 1
    return [{"source": k, "n": v} for k, v in seen.items()]


def attributes(kind: str, rows: list | None = None) -> list:
    """Numeric column names across rows (excludes ids, Batch ID and name)."""
    rows = _rows(kind) if rows is None else rows
    cols = []
    for r in rows:
        for k in r:
            if k not in META and k not in ("batch_id", "name", "c980_pct") and k not in cols:
                cols.append(k)
    out = []
    for c in cols:
        vals = [r.get(c) for r in rows if r.get(c) not in (None, "")]
        if vals and sum(_isnum(v) for v in vals) >= max(1, 0.6 * len(vals)):
            out.append(c)
    return out


def get_dataset(kind: str) -> dict:
    rows = _rows(kind)
    cols = []
    for r in rows:
        for k in r:
            if k not in META and k not in cols:
                cols.append(k)
    return {"kind": kind, "columns": cols, "rows": rows, "n": len(rows), "batch_col": "batch_id",
            "numeric_columns": attributes(kind, rows), "sources": sources(kind)}


def all_datasets() -> dict:
    return {k: get_dataset(k) for k in KINDS}


# ------------------------------------------------------------------ import
def add_rows(kind: str, rows: list, source: str, batch_col: str = "") -> dict:
    """Replace the rows that came from ``source`` with ``rows`` (re-importing a file refreshes it)."""
    if kind not in KINDS:
        raise ValueError(f"unknown kind '{kind}'")
    if not rows:
        raise ValueError("The file has no data rows.")
    columns = []
    for r in rows:
        for c in r:
            if c not in columns:
                columns.append(c)
    bc = batch_col or detect_batch_col(columns)
    nc = _detect_name_col(columns, bc)
    new = []
    for raw in rows:
        r = {str(k).strip(): v for k, v in raw.items() if k is not None and str(k).strip()}
        if bc and bc != "batch_id" and bc in r:
            r["batch_id"] = r.pop(bc)
        r["batch_id"] = str(r.get("batch_id") or "").strip()
        if nc and nc != "name" and nc in r and not r.get("name"):
            r["name"] = r.pop(nc)
        r["name"] = str(r.get("name") or "").strip()
        r["_id"] = _uid()
        r["_source"] = source
        new.append(r)
    keep = [r for r in _rows(kind) if r["_source"] != source]
    _write(kind, keep + new)
    return {"ok": True, "kind": kind, "source": source, "n": len(new),
            "linked": sum(1 for r in new if r["batch_id"]), "unlinked": sum(1 for r in new if not r["batch_id"]),
            "batch_col": bc or "(none found)"}


def read_table(stream, filename: str) -> list:
    """First sheet of an .xlsx/.csv as a list of dict rows (header = first row with 2+ filled cells)."""
    name = (filename or "").lower()
    if name.endswith((".xlsx", ".xlsm", ".xls")):
        df = pd.read_excel(stream, header=None)
    else:
        df = pd.read_csv(stream, header=None)
    df = df.dropna(how="all").dropna(axis=1, how="all").reset_index(drop=True)
    head = 0
    for i in range(min(10, len(df))):
        if df.iloc[i].notna().sum() >= 2:
            head = i
            break
    cols = [str(c).strip() if pd.notna(c) else "" for c in df.iloc[head]]
    body = df.iloc[head + 1:].copy()
    body.columns = [c or f"column {i + 1}" for i, c in enumerate(cols)]
    body = body.dropna(how="all")
    return json.loads(body.to_json(orient="records"))


def import_file(kind: str, stream, filename: str) -> dict:
    data = stream.read() if hasattr(stream, "read") else stream
    if kind == "ils" and (filename or "").lower().endswith((".xlsx", ".xlsm")):
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True)
        if "Product Information" in wb.sheetnames and "Wet ILS" in wb.sheetnames:
            import coacervation_ils as cils
            return add_rows("ils", cils.parse_workbook(io.BytesIO(data)), filename, batch_col="batch_id")
    return add_rows(kind, read_table(io.BytesIO(data), filename), filename)


def template_bytes(kind: str) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    wb = Workbook()
    ws = wb.active
    ws.title = kind.upper()
    for c, h in enumerate(TEMPLATES.get(kind, TEMPLATES["ils"]), 1):
        x = ws.cell(1, c, h)
        x.font = Font(bold=True, color="FFFFFF")
        x.fill = PatternFill("solid", fgColor="17324D")
        ws.column_dimensions[x.column_letter].width = max(14, len(h) + 2)
    ws.cell(2, 1, "B-YYYYMMDD-NNNNN")
    ws.cell(2, 2, "optional label")
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ------------------------------------------------------------------ edit
def update_row(kind: str, row_id: str, fields: dict) -> bool:
    rows = _rows(kind)
    hit = False
    for r in rows:
        if r["_id"] == row_id:
            for k in ("batch_id", "name"):
                if k in fields:
                    r[k] = str(fields[k] or "").strip()
            hit = True
    if hit:
        _write(kind, rows)
    return hit


def link_rows(kind: str, row_ids: list, batch_id: str) -> int:
    ids = set(row_ids)
    rows = _rows(kind)
    n = 0
    for r in rows:
        if r["_id"] in ids:
            r["batch_id"] = str(batch_id or "").strip()
            n += 1
    if n:
        _write(kind, rows)
    return n


def delete_rows(kind: str, row_ids: list) -> int:
    ids = set(row_ids)
    rows = _rows(kind)
    keep = [r for r in rows if r["_id"] not in ids]
    if len(keep) != len(rows):
        _write(kind, keep)
    return len(rows) - len(keep)


def delete_source(kind: str, source: str) -> int:
    rows = _rows(kind)
    keep = [r for r in rows if r["_source"] != source]
    if len(keep) != len(rows):
        _write(kind, keep)
    return len(rows) - len(keep)


def clear(kind: str) -> bool:
    d = _load()
    if kind in d:
        d.pop(kind, None)
        _save(d)
        return True
    return False


# ------------------------------------------------------------------ lookup
def batch_values(kind: str, batch_id: str) -> tuple[dict, int]:
    """Mean of each numeric attribute over all rows for a batch id, and how many rows were averaged."""
    key = _norm_batch(batch_id)
    rows = [r for r in _rows(kind) if _norm_batch(r.get("batch_id")) == key]
    if not rows:
        return {}, 0
    out = {}
    for a in attributes(kind, rows):
        vals = [float(r[a]) for r in rows if _isnum(r.get(a))]
        if vals:
            out[a] = sum(vals) / len(vals)
    return out, len(rows)


def joined_by_batch(kinds=KINDS) -> dict:
    """{batch_id: {kind: row, ...}} for coverage badges."""
    out = {}
    for k in kinds:
        for r in _rows(k):
            key = _norm_batch(r.get("batch_id"))
            if key:
                out.setdefault(key, {})[k] = r
    return out


def correlate(kind: str, x_col: str, y_col: str) -> dict:
    """Pearson r of two numeric columns within one dataset."""
    xs, ys, labels = [], [], []
    for r in _rows(kind):
        if _isnum(r.get(x_col)) and _isnum(r.get(y_col)):
            xs.append(float(r[x_col]))
            ys.append(float(r[y_col]))
            labels.append(str(r.get("batch_id", "")))
    if len(xs) < 3:
        return {"ok": False, "error": "Need at least 3 rows with both values."}
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    sx = math.sqrt(sum((v - mx) ** 2 for v in xs))
    sy = math.sqrt(sum((v - my) ** 2 for v in ys))
    if sx == 0 or sy == 0:
        return {"ok": False, "error": "A column has no variance."}
    r = sum((a - mx) * (b - my) for a, b in zip(xs, ys)) / (sx * sy)
    return {"ok": True, "r": round(r, 3), "n": len(xs), "xs": xs, "ys": ys, "labels": labels}


def ingest_rows(kind: str, rows: list, filename: str = "", batch_col: str = "") -> dict:
    """Older name used by the ILS workbook import."""
    return add_rows(kind, rows, filename or "upload", batch_col)
