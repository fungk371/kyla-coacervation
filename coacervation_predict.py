"""Reference-library prediction: %T curve -> expected consumer (VOC) benefit profile.

Core of the v2 prediction design, adapted to this Flask app with local JSON storage:

  1. Library growth     - candidate finder (Databricks VOC, read-only), local queue, coverage meter
  2. Whole-curve print  - fingerprint(): fitted dip, turbid window, AUC and depositable-zone turbidity
  7. Honest metrics     - rank agreement + Kendall tau while the library is small, R2 only at n >= 15
  8. Target hierarchy   - blind CLT first, else VOC adjusted for price tier and shrunk by review count

Predictions are nearest-neighbour in standardized fingerprint space (ridge unlocks at 15 products).
All Databricks access goes through coacervation_voc._query with bound parameters. Everything else is
local: the library lives in predict_library.json next to the other app stores.
"""
from __future__ import annotations

import datetime
import json
import math
import re
import threading
from typing import Any

import numpy as np
import pandas as pd
from scipy.optimize import curve_fit
from scipy.stats import kendalltau, rankdata, spearmanr

import coacervation_voc as cvoc
from coacervation_storage import DATA_DIR

STORE = DATA_DIR / "predict_library.json"
_LOCK = threading.RLock()

REGRESSION_MIN_N = 15
ONSET_T = 90.0                      # %T must also be this far below the curve's clear baseline to count as turbid
DIP_MARGIN = 5.0
DEPOSIT_F = (0.10, 0.33)            # product fraction on hair while rinsing
CONSUMER_DIL = (1.0, 20.0)          # 1:1 to 1:20, the app's consumer window
K_SHRINK = 300                      # reviews at which VOC gets 50% weight against the topic mean
CLT_BAND = (2.5, 4.5)               # CLT values rescale into this 1-5 band (starting assumption)
TIER_OFFSET = {"mass": 0.0, "prestige": -0.15, "salon": -0.20}   # premium buyers rate harder (assumption)
TIERS = list(TIER_OFFSET)
KINDS = ["in_market", "competitor", "internal"]
STATUSES = ["proposed", "sample_requested", "in_nexus", "pct_t_done", "lab_done"]
CLT_TO_TOPIC = {
    "Leaves My Hair Feeling Moisturized TB": "Moisturized",
    "Overall Hair Health TB": "Healthy",
    "Not Weighing My Hair Down TB": "Residue",
    "Overall Conditioning T1B": "Soft/smooth",
}
FEATURES = ["min_t", "dil_at_min_log", "turbid_from_log", "turbid_to_log", "window_width_log",
            "auc_turbidity", "auc_consumer", "fit_depth", "fit_center_log", "fit_width",
            "deposit_zone_turbidity"]
FEATURE_LABELS = {
    "min_t": "Minimum %T", "dil_at_min_log": "log10 dilution at minimum", "turbid_from_log": "log10 dilution, turbid from",
    "turbid_to_log": "log10 dilution, turbid to", "window_width_log": "Turbid window width (decades)",
    "auc_turbidity": "Mean turbidity, full curve", "auc_consumer": "Mean turbidity, 1:1 to 1:20",
    "fit_depth": "Fitted dip depth", "fit_center_log": "Fitted dip centre (log10 dilution)",
    "fit_width": "Fitted dip width", "deposit_zone_turbidity": "Turbidity at in-use dilution (1:2 to 1:9)",
}


class PredictError(ValueError):
    """A problem with user input (shown to the user as-is)."""


# --------------------------------------------------------------------------- #
# Store
# --------------------------------------------------------------------------- #
def _empty() -> dict[str, Any]:
    return {"products": [], "queue": []}


def load() -> dict[str, Any]:
    with _LOCK:
        try:
            d = json.loads(STORE.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                d.setdefault("products", [])
                d.setdefault("queue", [])
                return d
        except (OSError, ValueError):
            pass
        return _empty()


def _save(d: dict[str, Any]) -> None:
    with _LOCK:
        tmp = STORE.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, indent=1, default=str), encoding="utf-8")
        tmp.replace(STORE)


def slug(*parts: Any) -> str:
    s = "_".join(str(p or "") for p in parts).lower()
    return re.sub(r"[^a-z0-9]+", "_", s).strip("_")[:80]


def _text(v: Any, field: str, max_len: int = 120, required: bool = False) -> str:
    s = str(v or "").strip()
    if required and not s:
        raise PredictError(f"{field} is required.")
    if len(s) > max_len:
        raise PredictError(f"{field} is too long (max {max_len} characters).")
    return s


def _rx(v: Any, field: str) -> str:
    s = _text(v, field, 200)
    if s:
        try:
            re.compile(s)
        except re.error as e:
            raise PredictError(f"{field} is not a valid regular expression: {e}")
    return s


def default_patterns(brand: str, version: str) -> tuple[str, str]:
    """Starting-point review patterns: brand tolerant of apostrophes and e/é, title from the first two words."""
    def tolerant(word: str) -> str:
        return re.escape(word).replace("'", "'?").replace("e", "[e\u00e9]")
    brand_words = [w for w in re.split(r"\s+", brand.lower().strip()) if w]
    words = [w for w in re.split(r"\s+", version.lower().strip()) if w][:2]
    return "^" + r"\ ".join(tolerant(w) for w in brand_words), ".*".join(re.escape(w) for w in words)


def _find(d: dict[str, Any], key: str) -> dict[str, Any] | None:
    return next((p for p in d["products"] if p["product_key"] == key), None)


def upsert_product(f: Any) -> dict[str, Any]:
    if not isinstance(f, dict):
        raise PredictError("Malformed product.")
    brand = _text(f.get("brand"), "Brand", 60)
    version = _text(f.get("version"), "Version", 80)
    label = _text(f.get("label"), "Label", 100) or f"{brand} {version}".strip()
    if not label:
        raise PredictError("Give the product a label (or a brand and version).")
    form = _text(f.get("form"), "Form", 20) or "Shampoo"
    key = _text(f.get("product_key"), "Key", 80) or slug(brand or label, version, form)
    kind = f.get("kind") or "competitor"
    tier = f.get("price_tier") or "mass"
    if kind not in KINDS:
        raise PredictError("Kind must be in_market, competitor or internal.")
    if tier not in TIERS:
        raise PredictError("Price tier must be mass, prestige or salon.")
    b_re, t_re = default_patterns(brand, version) if (brand and version) else ("", "")
    b_re = _rx(f.get("voc_brand_re"), "VOC brand pattern") or b_re
    t_re = _rx(f.get("voc_title_re"), "VOC title pattern") or t_re
    with _LOCK:
        d = load()
        p = _find(d, key)
        if p is None:
            p = {"product_key": key, "curve": None, "voc": {}, "clt": {}, "s_batchids": []}
            d["products"].append(p)
        else:   # keep patterns the user already edited
            b_re = _rx(f.get("voc_brand_re"), "VOC brand pattern") or p.get("voc_brand_re") or b_re
            t_re = _rx(f.get("voc_title_re"), "VOC title pattern") or p.get("voc_title_re") or t_re
        p.update({"label": label, "brand": brand, "version": version, "form": form, "kind": kind,
                  "price_tier": tier, "voc_brand_re": b_re, "voc_title_re": t_re,
                  "voc_match_version": bool(f.get("voc_match_version"))})
        ids = f.get("s_batchids")
        if isinstance(ids, list):
            p["s_batchids"] = [str(b).strip() for b in ids if str(b).strip()][:50]
        _save(d)
        return p


def delete_product(key: str) -> None:
    with _LOCK:
        d = load()
        d["products"] = [p for p in d["products"] if p["product_key"] != key]
        _save(d)


def _clean_curve(x: Any, y: Any) -> tuple[list[float], list[float]]:
    try:
        xa = np.asarray(x, float)
        ya = np.asarray(y, float)
    except (TypeError, ValueError):
        raise PredictError("Curve values must be numbers.")
    m = np.isfinite(xa) & np.isfinite(ya) & (xa > 0)
    xa, ya = xa[m], ya[m]
    if len(xa) < 6 or len(xa) > 2000:
        raise PredictError("A curve needs 6 to 2000 valid points (dilution 1:X and %T).")
    o = np.argsort(xa)
    return [round(float(v), 6) for v in xa[o]], [round(float(v), 4) for v in ya[o]]


def set_curve(key: str, x: Any, y: Any, source: dict[str, Any] | None = None) -> dict[str, Any]:
    cx, cy = _clean_curve(x, y)
    with _LOCK:
        d = load()
        p = _find(d, key)
        if p is None:
            raise PredictError("Unknown product.")
        p["curve"] = {"x": cx, "y": cy, "source": source or {}}
        for q in d["queue"]:
            if q["product_key"] == key and STATUSES.index(q["status"]) < STATUSES.index("pct_t_done"):
                q["status"] = "pct_t_done"
                q["updated_at"] = _now()
        _save(d)
        return p


def set_clt(key: str, measures: Any) -> dict[str, Any]:
    if not isinstance(measures, dict):
        raise PredictError("CLT values must be a {measure: value} object.")
    out = {}
    for m, v in measures.items():
        if m not in CLT_TO_TOPIC:
            raise PredictError(f"Unknown CLT measure: {m}")
        if v in (None, ""):
            continue
        fv = _finite(v)
        if fv is None:
            raise PredictError(f"CLT value for '{m}' is not a number.")
        out[m] = fv
    with _LOCK:
        d = load()
        p = _find(d, key)
        if p is None:
            raise PredictError("Unknown product.")
        p["clt"] = out
        _save(d)
        return p


def _now() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


def _finite(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


# --------------------------------------------------------------------------- #
# 2. Whole-curve fingerprint
# --------------------------------------------------------------------------- #
_trapz = getattr(np, "trapezoid", getattr(np, "trapz", None))


def _dip(lx, t_top, depth, c, w):
    return t_top - depth * np.exp(-((lx - c) ** 2) / (2 * w ** 2))


def _mean_turb(lx: np.ndarray, turb: np.ndarray, lo: float, hi: float) -> float | None:
    m = (lx >= np.log10(lo)) & (lx <= np.log10(hi))
    if m.sum() >= 2:
        span = lx[m][-1] - lx[m][0]
        return float(_trapz(turb[m], lx[m]) / span) if span > 0 else float(turb[m].mean())
    if lo < hi and len(lx) >= 2:
        return float(np.interp(0.5 * (np.log10(lo) + np.log10(hi)), lx, turb))
    return None


def fingerprint(x_dil: Any, pct_t: Any) -> dict[str, float | None]:
    """Shape features of one dilution curve. x_dil is the dilution 1:X (X >= 1), pct_t the %T."""
    x = np.asarray(x_dil, float)
    t = np.asarray(pct_t, float)
    ok = np.isfinite(x) & np.isfinite(t) & (x > 0)
    x, t = x[ok], t[ok]
    if len(x) < 6:
        return {}
    df = pd.DataFrame({"x": x, "t": t}).groupby("x", as_index=False)["t"].mean().sort_values("x")
    x, t = df["x"].to_numpy(), df["t"].to_numpy()
    if len(x) < 6:
        return {}
    lx = np.log10(x)
    turb = np.clip(100.0 - t, 0.0, 100.0)
    i_min = int(np.argmin(t))
    thr = min(ONSET_T, float(np.percentile(t, 90)) - DIP_MARGIN)   # relative to the clear baseline
    below = np.where(t < thr)[0]
    span = lx[-1] - lx[0]
    out: dict[str, float | None] = {
        "min_t": float(t[i_min]), "dil_at_min_log": float(lx[i_min]),
        "turbid_from_log": float(lx[below[0]]) if len(below) else None,
        "turbid_to_log": float(lx[below[-1]]) if len(below) else None,
        "window_width_log": float(lx[below[-1]] - lx[below[0]]) if len(below) else 0.0,
        "auc_turbidity": float(_trapz(turb, lx) / span) if span > 0 else None,
        "auc_consumer": _mean_turb(lx, turb, *CONSUMER_DIL),
        "fit_depth": None, "fit_center_log": None, "fit_width": None,
        "deposit_zone_turbidity": _mean_turb(lx, turb, 1.0 / DEPOSIT_F[1] - 1.0, 1.0 / DEPOSIT_F[0] - 1.0),
    }
    try:
        p, _ = curve_fit(_dip, lx, t, p0=[float(t.max()), float(t.max() - t.min()), float(lx[i_min]), 0.3],
                         bounds=([0, 0, lx.min(), 0.05], [100, 100, lx.max(), 3.0]), maxfev=5000)
        out.update({"fit_depth": float(p[1]), "fit_center_log": float(p[2]), "fit_width": float(p[3])})
    except Exception:  # noqa: BLE001 - a failed fit just leaves the fitted features blank
        pass
    return out


# --------------------------------------------------------------------------- #
# 7. Metrics that stay honest at small n
# --------------------------------------------------------------------------- #
def kendall_tau(a: Any, b: Any) -> float | None:
    a, b = np.asarray(a, float), np.asarray(b, float)
    m = np.isfinite(a) & np.isfinite(b)
    if m.sum() < 3 or np.ptp(a[m]) == 0 or np.ptp(b[m]) == 0:
        return None
    return _finite(kendalltau(a[m], b[m])[0])


def rank_agreement(pred: Any, actual: Any, tol: int = 0) -> float:
    p, a = rankdata(pred), rankdata(actual)
    return float(np.mean(np.abs(p - a) <= tol))


def report(pred: Any, actual: Any, n_library: int) -> dict[str, Any]:
    pred, actual = np.asarray(pred, float), np.asarray(actual, float)
    tau = kendall_tau(pred, actual)
    if n_library < REGRESSION_MIN_N:
        return {"mode": "rank", "kendall_tau": tau, "rank_agreement": rank_agreement(pred, actual),
                "rank_agreement_pm1": rank_agreement(pred, actual, 1)}
    ss_res = float(np.sum((actual - pred) ** 2))
    ss_tot = float(np.sum((actual - actual.mean()) ** 2))
    return {"mode": "regression", "r2": (1 - ss_res / ss_tot) if ss_tot > 0 else None,
            "mae": float(np.mean(np.abs(actual - pred))), "kendall_tau": tau}


# --------------------------------------------------------------------------- #
# 8. Targets: CLT first, VOC adjusted for price tier and review count
# --------------------------------------------------------------------------- #
def adjusted_targets(voc_avg: pd.DataFrame, voc_n: pd.DataFrame, tiers: pd.Series,
                     clt: dict[str, dict[str, float]], k_shrink: float = K_SHRINK
                     ) -> tuple[pd.DataFrame, pd.DataFrame, list[str]]:
    """Returns (targets, source, notes) on a common 1-5 scale; source cells are 'voc' or 'clt'."""
    notes: list[str] = []
    t = voc_avg.astype(float).copy()
    for pk in t.index:
        t.loc[pk] = t.loc[pk] - TIER_OFFSET.get(str(tiers.get(pk, "mass")), 0.0)
    n = voc_n.reindex_like(t).fillna(0.0)
    mean = t.mean()
    w = n / (n + k_shrink)
    shrunk = (w * t.fillna(0.0) + (1 - w) * mean).where(t.notna())
    src = pd.DataFrame("voc", index=shrunk.index, columns=shrunk.columns)
    for meas, topic in CLT_TO_TOPIC.items():
        vals = {pk: m[meas] for pk, m in clt.items() if meas in m}
        if len(vals) < 3:
            if vals:
                notes.append(f"CLT '{meas}' has {len(vals)} product(s); it needs 3 to rescale, so VOC is used.")
            continue
        lo, hi = min(vals.values()), max(vals.values())
        if hi <= lo:
            continue
        if topic not in shrunk.columns:
            shrunk[topic] = np.nan
            src[topic] = "voc"
        for pk, v in vals.items():
            if pk not in shrunk.index:
                shrunk.loc[pk] = np.nan
                src.loc[pk] = "voc"
            shrunk.loc[pk, topic] = CLT_BAND[0] + (CLT_BAND[1] - CLT_BAND[0]) * (v - lo) / (hi - lo)
            src.loc[pk, topic] = "clt"
    return shrunk, src, notes


def build_targets(products: list[dict[str, Any]]) -> tuple[pd.DataFrame, pd.DataFrame, list[str]]:
    avg, cnt, tiers, clt = {}, {}, {}, {}
    for p in products:
        k = p["product_key"]
        tiers[k] = p.get("price_tier", "mass")
        if p.get("voc"):
            avg[k] = {t: v["avg"] for t, v in p["voc"].items() if v.get("avg") is not None}
            cnt[k] = {t: v.get("n", 0) for t, v in p["voc"].items()}
        if p.get("clt"):
            clt[k] = p["clt"]
    a = pd.DataFrame.from_dict(avg, orient="index").astype(float) if avg else pd.DataFrame()
    n = pd.DataFrame.from_dict(cnt, orient="index").reindex_like(a) if avg else pd.DataFrame()
    t, s, notes = adjusted_targets(a, n, pd.Series(tiers), clt)
    return t, s, notes


# --------------------------------------------------------------------------- #
# Models: nearest neighbours (always) and ridge (n >= 15)
# --------------------------------------------------------------------------- #
def library_fingerprints(products: list[dict[str, Any]]) -> pd.DataFrame:
    rows = {}
    for p in products:
        c = p.get("curve")
        if c:
            fp = fingerprint(c["x"], c["y"])
            if fp:
                rows[p["product_key"]] = fp
    return pd.DataFrame.from_dict(rows, orient="index").reindex(columns=FEATURES).astype(float) if rows else pd.DataFrame(columns=FEATURES)


def _standardize(ref: pd.DataFrame, new: pd.Series | None = None):
    cols = [c for c in FEATURES if c in ref.columns and ref[c].notna().sum() >= 2]
    X = ref[cols]
    med = X.median()
    Xf = X.fillna(med)
    mu, sd = Xf.mean(), Xf.std(ddof=0).replace(0, 1.0)
    Z = ((Xf - mu) / sd).to_numpy()
    zn, imputed = None, []
    if new is not None:
        nv = new.reindex(cols).astype(float)
        imputed = [c for c in cols if not np.isfinite(nv[c])]
        zn = ((nv.fillna(med) - mu) / sd).to_numpy()
    return cols, Z, zn, imputed


def _knn(Z: np.ndarray, zn: np.ndarray, k: int):
    d = np.sqrt(((Z - zn) ** 2).sum(axis=1))
    idx = np.argsort(d)[:k]
    w = 1.0 / (d[idx] + 1e-6)
    return idx, d[idx], w / w.sum(), d


def nearest_neighbours(ref_fp: pd.DataFrame, new_fp: pd.Series, targets: pd.DataFrame, k: int = 3) -> dict[str, Any]:
    keys = [p for p in ref_fp.index if p in targets.index and targets.loc[p].notna().any()]
    if len(keys) < 3:
        return {"status": "insufficient", "n": len(keys),
                "message": f"Need at least 3 library products with a %T curve and review targets (have {len(keys)})."}
    ref = ref_fp.loc[keys]
    cols, Z, zn, imputed = _standardize(ref, new_fp)
    if len(cols) < 2:
        return {"status": "insufficient", "n": len(keys), "message": "The curves share too few usable features."}
    k = min(k, len(keys))
    idx, dist, w, _ = _knn(Z, zn, k)
    nb = [{"product_key": keys[i], "distance": float(dd), "weight": float(ww)} for i, dd, ww in zip(idx, dist, w)]
    tg = targets.loc[keys]
    preds = {}
    for topic in tg.columns:
        col = tg[topic].to_numpy(float)
        sel = [(i, ww) for i, ww in zip(idx, w) if np.isfinite(col[i])]
        if not sel or np.isfinite(col).sum() < 3:
            continue
        ws = sum(ww for _, ww in sel)
        val = sum(col[i] * ww for i, ww in sel) / ws
        lib = col[np.isfinite(col)]
        preds[topic] = {"predicted": float(val), "rank": int(1 + (lib > val).sum()), "of": int(len(lib) + 1),
                        "library_min": float(lib.min()), "library_max": float(lib.max())}
    nn_gap = []
    for i in range(len(keys)):
        dd = np.sqrt(((Z - Z[i]) ** 2).sum(axis=1))
        dd[i] = np.inf
        nn_gap.append(dd.min())
    ref_gap = float(np.median(nn_gap)) if nn_gap else 0.0
    novelty = float(dist[0] / ref_gap) if ref_gap > 0 else None
    return {"status": "ok", "neighbours": nb, "predictions": preds, "novelty": novelty,
            "outside_library": bool(novelty is not None and novelty > 1.5), "imputed": imputed, "n": len(keys)}


def _ridge_fit(Z: np.ndarray, y: np.ndarray, alpha: float = 3.0):
    n, p = Z.shape
    ym = y.mean()
    A = Z.T @ Z + alpha * np.eye(p)
    beta = np.linalg.solve(A, Z.T @ (y - ym))
    h = 1.0 / n + np.einsum("ij,ji->i", Z, np.linalg.solve(A, Z.T))
    resid = (y - ym) - Z @ beta
    loo = y - resid / (1.0 - h)
    return ym, beta, loo


def ridge_predict(ref_fp: pd.DataFrame, new_fp: pd.Series, targets: pd.DataFrame) -> dict[str, Any]:
    keys = [p for p in ref_fp.index if p in targets.index]
    if len(keys) < REGRESSION_MIN_N:
        return {"status": "locked", "n": len(keys), "need": REGRESSION_MIN_N - len(keys)}
    cols, Z, zn, _ = _standardize(ref_fp.loc[keys], new_fp)
    out = {}
    for topic in targets.columns:
        y = targets.loc[keys, topic].to_numpy(float)
        m = np.isfinite(y)
        if m.sum() < REGRESSION_MIN_N:
            continue
        ym, beta, loo = _ridge_fit(Z[m], y[m])
        rmse = float(np.sqrt(np.mean((y[m] - loo) ** 2)))
        pred = float(ym + zn @ beta)
        out[topic] = {"predicted": pred, "lower": pred - 1.96 * rmse, "upper": pred + 1.96 * rmse,
                      "n": int(m.sum()), "validation": report(loo, y[m], int(m.sum()))}
    return {"status": "ok", "predictions": out}


def validate(products: list[dict[str, Any]]) -> dict[str, Any]:
    """Leave-one-out check: predict each library product's review targets from the other products' curves."""
    fps = library_fingerprints(products)
    targets, src, notes = build_targets(products)
    keys = [k for k in fps.index if k in targets.index]
    if len(keys) < 4:
        return {"ok": True, "n": len(keys), "topics": {}, "notes": notes,
                "message": f"Validation needs at least 4 products with a curve and review targets (have {len(keys)})."}
    out = {}
    for topic in targets.columns:
        rows = [k for k in keys if np.isfinite(targets.loc[k, topic])]
        if len(rows) < 4:
            continue
        preds, actual = [], []
        for hold in rows:
            ref = [r for r in rows if r != hold]
            cols, Z, zn, _ = _standardize(fps.loc[ref], fps.loc[hold])
            if len(cols) < 2:
                break
            idx, _, w, _ = _knn(Z, zn, min(3, len(ref)))
            col = targets.loc[ref, topic].to_numpy(float)
            preds.append(float(np.dot(col[idx], w)))
            actual.append(float(targets.loc[hold, topic]))
        if len(preds) == len(rows):
            out[topic] = {"n": len(rows), **report(preds, actual, len(rows)),
                          "points": [{"product_key": k, "predicted": p, "actual": a}
                                     for k, p, a in zip(rows, preds, actual)]}
    return {"ok": True, "n": len(keys), "topics": out, "notes": notes, "regression_unlocks_at": REGRESSION_MIN_N,
            "feature_corr": feature_correlations(fps, targets, keys), "feature_labels": FEATURE_LABELS}


def feature_correlations(fps: pd.DataFrame, targets: pd.DataFrame, keys: list[str], top: int = 8) -> dict[str, Any]:
    """Strongest single-feature Spearman correlations; with many tests some look good by chance alone."""
    rows = []
    for f in FEATURES:
        for t in targets.columns:
            m = [k for k in keys if np.isfinite(fps.loc[k, f]) and np.isfinite(targets.loc[k, t])]
            if len(m) < 8:
                continue
            a, b = fps.loc[m, f].to_numpy(float), targets.loc[m, t].to_numpy(float)
            if np.ptp(a) == 0 or np.ptp(b) == 0:
                continue
            r, p = spearmanr(a, b)
            if np.isfinite(r):
                rows.append({"feature": f, "topic": t, "rho": float(r), "p": float(p), "n": len(m)})
    rows.sort(key=lambda x: -abs(x["rho"]))
    n_tests = len(rows)
    for x in rows:
        x["p_adj"] = min(1.0, x["p"] * n_tests)   # Bonferroni
    return {"n_tests": n_tests, "top": rows[:top]}


def predict(x_dil: Any, pct_t: Any, products: list[dict[str, Any]]) -> dict[str, Any]:
    cx, cy = _clean_curve(x_dil, pct_t)
    fp = fingerprint(cx, cy)
    if not fp:
        raise PredictError("Could not build a fingerprint from this curve.")
    ref = library_fingerprints(products)
    targets, src, notes = build_targets(products)
    new = pd.Series(fp).reindex(FEATURES).astype(float)
    label = {p["product_key"]: p["label"] for p in products}
    nn = nearest_neighbours(ref, new, targets)
    for nb in nn.get("neighbours", []):
        nb["label"] = label.get(nb["product_key"], nb["product_key"])
        nb["clt_topics"] = [t for t in targets.columns if src.get(t, pd.Series()).get(nb["product_key"]) == "clt"]
    return {"ok": True, "fingerprint": fp, "feature_labels": FEATURE_LABELS, "consumer_nn": nn,
            "consumer_ridge": ridge_predict(ref, new, targets), "library_size": int(len(ref)),
            "notes": notes, "curve": {"x": cx, "y": cy}}


# --------------------------------------------------------------------------- #
# 1. Library growth: coverage, queue, candidate finder, VOC refresh
# --------------------------------------------------------------------------- #
def coverage(products: list[dict[str, Any]]) -> dict[str, Any]:
    rows = []
    for p in products:
        has_curve, has_voc = bool(p.get("curve")), bool(p.get("voc"))
        rows.append({
            "product_key": p["product_key"], "label": p["label"], "kind": p.get("kind"), "price_tier": p.get("price_tier"),
            "form": p.get("form"), "has_curve": has_curve, "has_voc": has_voc, "has_clt": bool(p.get("clt")),
            "has_batches": bool(p.get("s_batchids")), "n_reviews": sum(v.get("n", 0) for v in (p.get("voc") or {}).values()),
            "voc_fetched": p.get("voc_fetched"), "curve_source": (p.get("curve") or {}).get("source"),
            "complete": has_curve and has_voc,
        })
    return {"rows": rows, "complete": sum(r["complete"] for r in rows), "target": REGRESSION_MIN_N}


def queue_add(f: Any) -> dict[str, Any]:
    if not isinstance(f, dict):
        raise PredictError("Malformed queue entry.")
    brand = _text(f.get("brand"), "Brand", 60, True)
    version = _text(f.get("version"), "Version", 80, True)
    form = _text(f.get("form"), "Form", 20) or "Shampoo"
    key = slug(brand, version, form)
    with _LOCK:
        d = load()
        q = next((x for x in d["queue"] if x["product_key"] == key), None)
        if q is None:
            q = {"product_key": key, "label": f"{brand} {version} {form}", "brand": brand, "version": version,
                 "form": form, "n_reviews": int(_finite(f.get("n_reviews")) or 0),
                 "kind": f.get("kind") if f.get("kind") in KINDS else "competitor",
                 "status": "proposed", "s_batchid": "", "updated_at": _now()}
            d["queue"].append(q)
            _save(d)
        return q


def queue_update(key: str, status: Any = None, s_batchid: Any = None) -> dict[str, Any]:
    with _LOCK:
        d = load()
        q = next((x for x in d["queue"] if x["product_key"] == key), None)
        if q is None:
            raise PredictError("Unknown queue entry.")
        if status is not None:
            if status not in STATUSES:
                raise PredictError("Unknown status.")
            q["status"] = status
        if s_batchid is not None:
            q["s_batchid"] = _text(s_batchid, "Batch id", 40)
        q["updated_at"] = _now()
        _save(d)
        return q


def queue_remove(key: str) -> None:
    with _LOCK:
        d = load()
        d["queue"] = [q for q in d["queue"] if q["product_key"] != key]
        _save(d)


def queue_promote(key: str) -> dict[str, Any]:
    """Create the library entry for a queued product so a curve and reviews can be attached."""
    d = load()
    q = next((x for x in d["queue"] if x["product_key"] == key), None)
    if q is None:
        raise PredictError("Unknown queue entry.")
    ids = [q["s_batchid"]] if q.get("s_batchid") else []
    return upsert_product({"product_key": key, "label": q["label"], "brand": q["brand"], "version": q["version"],
                           "form": q["form"], "kind": q.get("kind", "competitor"), "s_batchids": ids})


def candidates(months: Any = 18, min_reviews: Any = 1000, limit: Any = 50) -> dict[str, Any]:
    """High-volume, recent, non-incentivized market products not yet in the library or queue."""
    m = max(1, min(int(_finite(months) or 18), 60))
    r = max(50, min(int(_finite(min_reviews) or 1000), 100000))
    lim = max(1, min(int(_finite(limit) or 50), 200))
    sql = f"""
        SELECT p.manufacturer, p.brand, p.version, p.global_form,
               COUNT(DISTINCT c.comment_id) AS n_reviews, ROUND(AVG(c.rating), 2) AS avg_star, MAX(c.date) AS last_review
        FROM {cvoc._VOC}.voc_product p
        JOIN {cvoc._VOC}.voc_comment c ON p.product_id = c.product_id
        WHERE p.category = 'Hair Care' AND p.global_form IN ('Shampoo', 'Conditioner')
          AND COALESCE(c.is_incentivized, 0) = 0 AND c.date >= add_months(current_date(), -CAST(:months AS INT))
          AND p.brand NOT IN ('Tbd', 'No Brand', 'Nobrand') AND p.version NOT IN ('Tbd', 'Base')
        GROUP BY p.manufacturer, p.brand, p.version, p.global_form
        HAVING COUNT(DISTINCT c.comment_id) >= CAST(:minr AS INT)
        ORDER BY n_reviews DESC
        LIMIT {lim + 100}
    """
    d = load()
    have = {x["product_key"] for x in d["products"]} | {x["product_key"] for x in d["queue"]}
    have_labels = [(p.get("brand", "").lower(), p.get("version", "").lower()) for p in d["products"] + d["queue"]]
    out = []
    for row in cvoc._query(sql, {"months": m, "minr": r}):
        brand, version, form = str(row["brand"] or ""), str(row["version"] or ""), str(row["global_form"] or "")
        key = slug(brand, version, form)
        if key in have or any(b and b == brand.lower() and v and v in version.lower() for b, v in have_labels):
            continue
        out.append({"product_key": key, "manufacturer": str(row["manufacturer"] or ""), "brand": brand,
                    "version": version, "form": form, "n_reviews": int(row["n_reviews"] or 0),
                    "avg_star": _finite(row["avg_star"]), "last_review": str(row["last_review"] or "")[:10],
                    "kind": "in_market" if str(row["manufacturer"]) == "Procter & Gamble" else "competitor"})
        if len(out) >= lim:
            break
    return {"ok": True, "results": out}


def refresh_voc(keys: list[str] | None = None) -> dict[str, Any]:
    """Pull review sentiment per library product (shampoo reviews only) and cache it in the library."""
    d = load()
    todo = [p for p in d["products"] if (not keys or p["product_key"] in keys)
            and p.get("voc_brand_re") and p.get("voc_title_re")]
    skipped = [p["label"] for p in d["products"] if (not keys or p["product_key"] in keys)
               and p.get("form", "Shampoo") != "Shampoo"]
    todo = [p for p in todo if p.get("form", "Shampoo") == "Shampoo"]
    if not todo:
        return {"ok": True, "updated": 0, "skipped_non_shampoo": skipped}
    updated = 0
    for i in range(0, len(todo), cvoc.MAX_GROUPS):
        chunk = todo[i:i + cvoc.MAX_GROUPS]
        groups = [{"name": f"g{j}", "brand_re": p["voc_brand_re"], "title_re": p["voc_title_re"],
                   "match_version": p.get("voc_match_version", False)} for j, p in enumerate(chunk)]
        res = cvoc.voc_benefit_sentiment(groups)
        by_group: dict[str, dict[str, Any]] = {}
        for r in res["rows"]:
            if r["avg_raw"] is not None:
                by_group.setdefault(r["product_group"], {})[r["sub_topic"]] = {"avg": r["avg_raw"], "n": r["n_mentions"]}
        with _LOCK:
            fresh = load()
            for j, p in enumerate(chunk):
                tgt = _find(fresh, p["product_key"])
                if tgt is not None:
                    tgt["voc"] = by_group.get(f"g{j}", {})
                    tgt["voc_fetched"] = _now()
                    updated += 1
            _save(fresh)
    return {"ok": True, "updated": updated, "skipped_non_shampoo": skipped}


def state() -> dict[str, Any]:
    d = load()
    prods = d["products"]
    light = [{k: v for k, v in p.items() if k != "curve"} | {"has_curve": bool(p.get("curve"))} for p in prods]
    return {"ok": True, "products": light, "queue": d["queue"], "coverage": coverage(prods),
            "options": {"tiers": TIERS, "kinds": KINDS, "statuses": STATUSES, "clt_measures": list(CLT_TO_TOPIC)},
            "assumptions": {"tier_offset": TIER_OFFSET, "k_shrink": K_SHRINK, "clt_band": list(CLT_BAND),
                            "regression_min_n": REGRESSION_MIN_N, "deposit_fraction": list(DEPOSIT_F)}}
