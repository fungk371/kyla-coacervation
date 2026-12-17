"""VOC (voice of consumer) vs lab mini-study.

Four steps, each its own function so the UI can run them one at a time:

  1. voc_benefit_sentiment  - benefit sentiment per product group from cdl_beauty_prod.silver_voc
  2. find_market_samples    - find Nexus batches (and the tests they have) for a market product
  3. lab_summary            - wide lab table (SACS, DRF, ILS) for the chosen batches
  4. correlate              - Spearman rank correlation, product-level, VOC benefit vs lab metric

Every user-supplied value (regexes, product names, batch ids, sub-topics) reaches Databricks as a bound
query parameter, never inside the SQL text. correlate() is pure maths on rows the UI already holds, so it
needs no database access. The study definition (product groups and the group -> batch mapping) is kept
in voc_study.json next to the app.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

import coacervation_nexus as cnx

_VOC = "cdl_beauty_prod.silver_voc"
_NX = cnx._BNX
STORE = Path("voc_study.json")
MAX_GROUPS = 12
MAX_BATCHES = 200

# name, brand regex, title regex (case-insensitive). match_version: title regex may also match p.version.
DEFAULT_GROUPS: list[dict[str, Any]] = [
    {"name": "MONDAY Volume SH", "brand_re": "^monday", "title_re": "volume"},
    {"name": "MONDAY Moisture SH", "brand_re": "^monday", "title_re": "moist"},
    {"name": "Crown Affair Volumizing SH", "brand_re": "^crown affair", "title_re": "volum"},
    {"name": "Herbal Essences Shine SH", "brand_re": "^herbal essences", "title_re": "shine", "match_version": True},
    {"name": "L'Oreal Hyaluron SH", "brand_re": "l'?or[e\u00e9]al|elvive|elseve", "title_re": "hyalur"},
    {"name": "Pantene Miracles SH", "brand_re": "^pantene", "title_re": "miracle"},
]
DEFAULT_SUB_TOPICS = [
    "Soft/smooth", "Detangling/Overall Cd", "Moisturized", "Shiny/Beautiful", "Healthy",
    "Manageable/Frizz Free", "Volume/body", "Scalp fresh/ clean", "Residue", "Lather", "Cleaning Overall",
]
# column, label, paramlistid, paramid (or prefix when like=True), like, better
LAB_METRICS: list[dict[str, Any]] = [
    {"col": "wet_detangling", "label": "Wet detangling (SACS)", "list": "ST SACS - Wet", "param": "Detangling", "like": False, "better": "lower"},
    {"col": "wet_friction", "label": "Wet friction (SACS)", "list": "ST SACS - Wet", "param": "Friction", "like": False, "better": "lower"},
    {"col": "dry_detangling", "label": "Dry detangling (SACS)", "list": "ST SACS - Dry", "param": "Detangling", "like": False, "better": "lower"},
    {"col": "dry_friction", "label": "Dry friction (SACS)", "list": "ST SACS - Dry", "param": "Friction", "like": False, "better": "lower"},
    {"col": "drf_final_rinse_friction", "label": "DRF final rinse friction", "list": "DRF - Summary Calculations", "param": "Final Rinse Friction", "like": True, "better": "lower"},
    {"col": "ils_moisturized", "label": "ILS moisturized / soft feel", "list": "ST In Lab Screening (ILS) v1", "param": "Moisturized/ Soft Feel ILS", "like": False, "better": "higher"},
    {"col": "ils_residue", "label": "ILS coating / residue feel", "list": "ST In Lab Screening (ILS) v1", "param": "Coating/ Residue feel ILS", "like": False, "better": None},
    {"col": "ils_volume", "label": "ILS volume / fullness", "list": "ST In Lab Screening (ILS) v1", "param": "Volume/ Fullness ILS", "like": False, "better": "higher"},
    {"col": "ils_shine", "label": "ILS amount of shine", "list": "ST In Lab Screening (ILS) v1", "param": "Amount of Shine ILS", "like": False, "better": "higher"},
]
_BATCH_ID_OK = re.compile(r"^[A-Za-z0-9._\- ]{1,40}$")


class VocError(ValueError):
    """A problem with user input (shown to the user as-is)."""


# --------------------------------------------------------------------------- #
# Input validation
# --------------------------------------------------------------------------- #
def _regex(value: Any, field: str, max_len: int = 200) -> str:
    s = str(value or "").strip()
    if not s:
        raise VocError(f"{field} is required.")
    if len(s) > max_len:
        raise VocError(f"{field} is too long (max {max_len} characters).")
    try:
        re.compile(s)
    except re.error as e:
        raise VocError(f"{field} is not a valid regular expression: {e}")
    return s


def normalize_groups(groups: Any) -> list[dict[str, Any]]:
    if not isinstance(groups, list) or not groups:
        raise VocError("Add at least one product group.")
    if len(groups) > MAX_GROUPS:
        raise VocError(f"At most {MAX_GROUPS} product groups.")
    out, seen = [], set()
    for i, g in enumerate(groups, 1):
        if not isinstance(g, dict):
            raise VocError(f"Product group {i} is malformed.")
        name = str(g.get("name") or "").strip()
        if not name or len(name) > 60:
            raise VocError(f"Product group {i}: name is required (max 60 characters).")
        if name.lower() in seen:
            raise VocError(f"Duplicate product group name: {name}")
        seen.add(name.lower())
        out.append({
            "name": name,
            "brand_re": _regex(g.get("brand_re"), f"'{name}' brand pattern"),
            "title_re": _regex(g.get("title_re"), f"'{name}' title pattern"),
            "match_version": bool(g.get("match_version")),
        })
    return out


def _sub_topics(values: Any) -> list[str]:
    vals = DEFAULT_SUB_TOPICS if values in (None, "", []) else values
    if not isinstance(vals, list) or len(vals) > 40:
        raise VocError("Pick up to 40 benefit sub-topics.")
    out = list(dict.fromkeys(str(v).strip() for v in vals if str(v).strip()))
    if not out or any(len(v) > 80 for v in out):
        raise VocError("Pick at least one benefit sub-topic.")
    return out


def _batch_ids(values: Any) -> list[str]:
    ids = list(dict.fromkeys(str(v).strip() for v in (values or []) if str(v).strip()))
    if not ids:
        raise VocError("Map at least one Nexus batch first.")
    if len(ids) > MAX_BATCHES:
        raise VocError(f"At most {MAX_BATCHES} batches at once.")
    bad = [b for b in ids if not _BATCH_ID_OK.match(b)]
    if bad:
        raise VocError(f"Invalid batch id: {bad[0]}")
    return ids


def friendly_error(e: Exception) -> str:
    msg = str(e)
    low = msg.lower()
    if "invalid access token" in low or ("401" in low and "token" in low):
        return ("Databricks rejected the access token (invalid or expired). Paste a fresh DATABRICKS_ACCESS_TOKEN "
                "into Gamsky_Coacervation/.env; no restart is needed.")
    if "table_or_view_not_found" in low or ("silver_voc" in low and "not found" in low):
        return "The VOC tables (cdl_beauty_prod.silver_voc) were not found or are not readable with this token."
    if "insufficient_permissions" in low or "permission_denied" in low or ("does not have" in low and "privilege" in low):
        return "This token cannot read the VOC tables (cdl_beauty_prod.silver_voc). Ask for SELECT access."
    return msg


# --------------------------------------------------------------------------- #
# SQL
# --------------------------------------------------------------------------- #
def _query(sql: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Run one parameterized query and return plain records."""
    conn = cnx._connect()
    try:
        cur = conn.cursor()
        try:
            cur.execute(sql, params or None)
            rows = cur.fetchall()
            cols = [d[0] for d in cur.description]
        finally:
            cur.close()
    finally:
        try:
            conn.close()
        except Exception:
            pass
    return [dict(zip(cols, r)) for r in rows]


def sentiment_sql(groups: list[dict[str, Any]], sub_topics: list[str],
                  include_incentivized: bool = False) -> tuple[str, dict[str, Any]]:
    params: dict[str, Any] = {}
    whens = []
    for i, g in enumerate(groups):
        params[f"b{i}"] = "(?i)" + g["brand_re"]
        params[f"t{i}"] = "(?i)" + g["title_re"]
        title = (f"(p.version RLIKE :t{i} OR c.retailer_product_title RLIKE :t{i})"
                 if g.get("match_version") else f"c.retailer_product_title RLIKE :t{i}")
        whens.append(f"WHEN p.brand RLIKE :b{i} AND {title} THEN {i}")
    for j, topic in enumerate(sub_topics):
        params[f"s{j}"] = topic
    topics = ", ".join(f":s{j}" for j in range(len(sub_topics)))
    incentive = "" if include_incentivized else "AND COALESCE(c.is_incentivized, 0) = 0"
    sql = f"""
        WITH c AS (
          SELECT c.comment_id,
                 CASE {' '.join(whens)} END AS group_idx
          FROM {_VOC}.voc_product p
          JOIN {_VOC}.voc_comment c ON p.product_id = c.product_id
          WHERE p.category = 'Hair Care' AND p.global_form = 'Shampoo'
            {incentive}
        )
        SELECT c.group_idx, i.sub_topic,
               COUNT(*) AS n_mentions,
               ROUND(AVG(i.sentiment_score_5_point_scale), 2) AS avg_sentiment_5pt,
               AVG(i.sentiment_score_5_point_scale) AS avg_raw
        FROM c
        JOIN {_VOC}.voc_insight i ON c.comment_id = i.comment_id
        WHERE c.group_idx IS NOT NULL
          AND i.vector = 'Product'
          AND i.sub_topic IN ({topics})
        GROUP BY c.group_idx, i.sub_topic
        ORDER BY c.group_idx, n_mentions DESC
    """
    return sql, params


def voc_benefit_sentiment(groups: Any, sub_topics: Any = None, include_incentivized: bool = False) -> dict[str, Any]:
    """Step 1: average benefit sentiment (5-point) and mention counts per product group."""
    groups = normalize_groups(groups)
    topics = _sub_topics(sub_topics)
    sql, params = sentiment_sql(groups, topics, bool(include_incentivized))
    rows = []
    for r in _query(sql, params):
        try:
            gi = int(r["group_idx"])
        except (TypeError, ValueError):
            continue
        if not 0 <= gi < len(groups):
            continue
        rows.append({
            "product_group": groups[gi]["name"], "sub_topic": str(r.get("sub_topic") or ""),
            "n_mentions": int(r.get("n_mentions") or 0),
            "avg_sentiment_5pt": cnx._num(r.get("avg_sentiment_5pt")),
            "avg_raw": _finite(r.get("avg_raw")),
        })
    return {"ok": True, "rows": rows, "groups": [g["name"] for g in groups], "sub_topics": topics}


def find_market_samples(search_regex: Any, limit: int = 100) -> dict[str, Any]:
    """Step 2: Nexus batches whose batch or sample description matches the regex, with the tests they have."""
    rx = _regex(search_regex, "Search pattern")
    lim = max(1, min(int(limit or 100), 300))
    sql = f"""
        WITH cand AS (
          SELECT DISTINCT b.s_batchid, b.batchdesc, s.sampledesc, b.createdt
          FROM {_NX}.nexus_batch_dim b
          LEFT JOIN {_NX}.nexus_sample_dim s ON s.batchid = b.s_batchid
          WHERE CONCAT_WS(' ', b.batchdesc, s.sampledesc) RLIKE :rx
        )
        SELECT c.s_batchid, c.batchdesc, FIRST(c.sampledesc) AS sampledesc, c.createdt,
               COLLECT_SET(tr.paramlistid) AS test_types
        FROM cand c
        LEFT JOIN {_NX}.nexus_all_test_results_dim tr
          ON tr.batchid = c.s_batchid AND tr.enteredvalue IS NOT NULL
        GROUP BY c.s_batchid, c.batchdesc, c.createdt
        ORDER BY c.createdt DESC
        LIMIT {lim}
    """
    out = []
    for r in _query(sql, {"rx": "(?i)" + rx}):
        tl = r.get("test_types")
        tests = [str(t) for t in (list(tl) if tl is not None else []) if t]
        out.append({
            "batch_id": str(r.get("s_batchid") or ""), "batchdesc": str(r.get("batchdesc") or ""),
            "sampledesc": str(r.get("sampledesc") or ""), "createdt": str(r.get("createdt") or "")[:10],
            "badges": cnx._badges_for(set(tests)), "n_test_types": len(tests),
        })
    return {"ok": True, "results": out, "truncated": len(out) >= lim}


def lab_sql(batch_ids: list[str]) -> tuple[str, dict[str, Any]]:
    params = {f"id{i}": b for i, b in enumerate(batch_ids)}
    cols = []
    for m in LAB_METRICS:  # metric definitions are module constants; their quotes are escaped anyway
        lst, par = m["list"].replace("'", "''"), m["param"].replace("'", "''")
        cond = f"tr.paramid LIKE '{par}%'" if m["like"] else f"tr.paramid = '{par}'"
        cols.append(f"AVG(CASE WHEN tr.paramlistid = '{lst}' AND {cond} THEN tr.enteredvalue END) AS {m['col']}")
    ids = ", ".join(f":id{i}" for i in range(len(batch_ids)))
    sql = f"""
        SELECT b.s_batchid, b.batchdesc,
               {', '.join(cols)}
        FROM {_NX}.nexus_all_test_results_dim tr
        JOIN {_NX}.nexus_batch_dim b ON tr.batchid = b.s_batchid
        WHERE b.s_batchid IN ({ids})
          AND tr.enteredvalue IS NOT NULL
        GROUP BY b.s_batchid, b.batchdesc
    """
    return sql, params


def lab_summary(batch_ids: Any) -> dict[str, Any]:
    """Step 3: one row per batch with the lab metrics side by side."""
    ids = _batch_ids(batch_ids)
    sql, params = lab_sql(ids)
    rows = []
    for r in _query(sql, params):
        row = {"batch_id": str(r.get("s_batchid") or ""), "batchdesc": str(r.get("batchdesc") or "")}
        for m in LAB_METRICS:
            row[m["col"]] = cnx._num(r.get(m["col"]))
        rows.append(row)
    found = {r["batch_id"] for r in rows}
    return {"ok": True, "rows": rows, "metrics": [{k: m[k] for k in ("col", "label", "better")} for m in LAB_METRICS],
            "missing": [b for b in ids if b not in found]}


# --------------------------------------------------------------------------- #
# Step 4: correlation (pure maths)
# --------------------------------------------------------------------------- #
def _int(v: Any, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(v)))
    except (TypeError, ValueError):
        return default


def _finite(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def correlate(voc_rows: Any, lab_rows: Any, mapping: Any, min_mentions: int = 10, min_products: int = 5) -> dict[str, Any]:
    """Spearman rank correlation across products: VOC benefit sentiment vs each lab metric.

    A product's lab value is the mean over its mapped batches; a sentiment cell is used only when it has at
    least ``min_mentions`` mentions. A pair needs at least ``min_products`` products with both values.
    """
    if not isinstance(mapping, dict) or not mapping:
        raise VocError("Map each product group to at least one Nexus batch first.")
    min_mentions = _int(min_mentions, 10, 1, 10_000)
    min_products = _int(min_products, 5, 4, 50)
    lab_by_batch = {str(r.get("batch_id")): r for r in (lab_rows or []) if isinstance(r, dict)}
    metric_cols = [m["col"] for m in LAB_METRICS]
    labels = {m["col"]: m["label"] for m in LAB_METRICS}

    voc: dict[str, dict[str, dict[str, Any]]] = {}
    for r in voc_rows or []:
        if not isinstance(r, dict):
            continue
        n = int(_finite(r.get("n_mentions")) or 0)
        val = _finite(r.get("avg_raw"))
        if val is None:
            val = _finite(r.get("avg_sentiment_5pt"))
        if val is None or n < min_mentions:
            continue
        voc.setdefault(str(r.get("product_group")), {})[str(r.get("sub_topic"))] = {"avg": val, "n": n}

    products = []
    for group, batch_ids in mapping.items():
        batches = [lab_by_batch[b] for b in (batch_ids or []) if b in lab_by_batch]
        lab = {}
        for c in metric_cols:
            vals = [v for v in (_finite(b.get(c)) for b in batches) if v is not None]
            lab[c] = float(np.mean(vals)) if vals else None
        products.append({"product_group": str(group), "n_batches": len(batches), "lab": lab, "voc": voc.get(str(group), {})})

    topics = sorted({t for p in products for t in p["voc"]})
    try:
        from scipy.stats import spearmanr
    except Exception:  # pragma: no cover - scipy ships with the venv
        spearmanr = None

    matrix = []
    for t in topics:
        for c in metric_cols:
            pairs = [(p["voc"][t]["avg"], p["lab"][c]) for p in products if t in p["voc"] and p["lab"][c] is not None]
            n = len(pairs)
            rho = pval = None
            if n >= min_products and spearmanr is not None:
                x, y = zip(*pairs)
                if len(set(x)) > 1 and len(set(y)) > 1:
                    res = spearmanr(x, y)
                    rho, pval = _finite(res.statistic), _finite(res.pvalue)
            matrix.append({"topic": t, "metric": c, "rho": rho, "p": pval, "n": n})

    n_prod = sum(1 for p in products if p["n_batches"] and p["voc"])
    warnings = []
    if n_prod < min_products:
        warnings.append(f"Only {n_prod} product group(s) have both VOC and lab data; at least {min_products} are needed.")
    elif n_prod < 8:
        warnings.append(f"Only {n_prod} products: treat every correlation as exploratory. A single product can move rho a lot.")
    tested = sum(1 for m in matrix if m["rho"] is not None)
    if tested > 20:
        warnings.append(f"{tested} correlations were computed, so a few will look significant by chance. "
                        "Pre-pick the pairs you care about before reading the matrix.")
    if any(p["n_batches"] > 1 for p in products):
        warnings.append("Products with several mapped batches use the mean of those batches.")
    return {"ok": True, "products": products, "topics": topics, "metrics": [{"col": c, "label": labels[c]} for c in metric_cols],
            "matrix": matrix, "n_products": n_prod, "min_mentions": min_mentions, "min_products": min_products,
            "warnings": warnings}


# --------------------------------------------------------------------------- #
# Study definition store
# --------------------------------------------------------------------------- #
def load_study() -> dict[str, Any]:
    try:
        data = json.loads(STORE.read_text(encoding="utf-8"))
        groups = normalize_groups(data.get("groups"))
        mapping = {g["name"]: [str(b) for b in (data.get("mapping", {}).get(g["name"]) or [])] for g in groups}
        return {"groups": groups, "mapping": mapping}
    except Exception:
        return {"groups": [dict(g, match_version=bool(g.get("match_version"))) for g in DEFAULT_GROUPS],
                "mapping": {g["name"]: [] for g in DEFAULT_GROUPS}}


def save_study(groups: Any, mapping: Any) -> dict[str, Any]:
    groups = normalize_groups(groups)
    mapping = mapping if isinstance(mapping, dict) else {}
    clean = {}
    for g in groups:
        ids = [str(b).strip() for b in (mapping.get(g["name"]) or []) if str(b).strip()]
        bad = [b for b in ids if not _BATCH_ID_OK.match(b)]
        if bad:
            raise VocError(f"Invalid batch id: {bad[0]}")
        clean[g["name"]] = list(dict.fromkeys(ids))
    STORE.write_text(json.dumps({"groups": groups, "mapping": clean}, indent=2), encoding="utf-8")
    return {"groups": groups, "mapping": clean}


def config() -> dict[str, Any]:
    st = load_study()
    return {"ok": True, **st, "sub_topics": DEFAULT_SUB_TOPICS,
            "defaults": [dict(g, match_version=bool(g.get("match_version"))) for g in DEFAULT_GROUPS],
            "lab_metrics": [{k: m[k] for k in ("col", "label", "better")} for m in LAB_METRICS],
            "databricks_ready": bool(cnx.status().get("ready"))}
