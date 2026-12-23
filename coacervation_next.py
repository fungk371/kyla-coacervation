"""'What to run next': which batches would teach the %T -> result line the most.

Pure functions (no Flask). Uses the same straight-line fit as the prediction card.
"""
from __future__ import annotations

import numpy as np

import coacervation_compare as ccmp

MIN_BATCHES = 5
TESTS = ("n_pct", "n_las", "n_ils", "n_ptl", "n_lather")


def _num(v):
    return ccmp._num(v)


def leverage(xs, x_new) -> float | None:
    """Prediction variance factor of a straight-line fit: 1/n + (x - xbar)^2 / Sxx."""
    x = np.asarray(xs, float)
    sxx = float(np.sum((x - x.mean()) ** 2))
    if len(x) < 2 or sxx == 0:
        return None
    return 1.0 / len(x) + (float(x_new) - float(x.mean())) ** 2 / sxx


def measure_next(rows: list[dict], x: str, y: str) -> list[dict]:
    """Batches with the %T value but no result for y, most informative first."""
    train = [r for r in rows if _num(r.get(x)) is not None and _num(r.get(y)) is not None]
    xs = [r[x] for r in train]
    lo, hi = (min(xs), max(xs)) if xs else (None, None)
    out = []
    for r in rows:
        xv = _num(r.get(x))
        if xv is None or _num(r.get(y)) is not None:
            continue
        lev = leverage(xs, xv) if len(xs) >= MIN_BATCHES else None
        where = ""
        if lev is not None:
            where = "above the measured range" if xv > hi else ("below the measured range" if xv < lo else "inside the measured range")
        out.append({"batch_id": r["batch_id"], "name": r.get("name", ""), "polymer": r.get("polymer") or "",
                    "x": xv, "leverage": lev, "where": where})
    out.sort(key=lambda c: (c["leverage"] is None, -(c["leverage"] or 0), c["batch_id"]))
    return out


def coverage_gaps(rows: list[dict]) -> list[dict]:
    """Batches with no test of any kind (%T, Lasentec, ILS, PTL or lather)."""
    return [{"batch_id": r["batch_id"], "name": r.get("name", ""), "polymer": r.get("polymer") or ""}
            for r in rows if not any(r.get(k) for k in TESTS)]


def learning_curve(points: list[tuple[str, float, float]]) -> list[dict]:
    """Held-out error as batches are added in Batch ID order (IDs start with the date)."""
    pts = sorted(points, key=lambda p: p[0])
    out = []
    for k in range(MIN_BATCHES, len(pts) + 1):
        xs, ys = [p[1] for p in pts[:k]], [p[2] for p in pts[:k]]
        if np.ptp(xs) == 0:
            continue
        rmse = ccmp.loo_line(xs, ys)[3]
        out.append({"n": k, "rmse": float(rmse)})
    return out


def build_plan(rows: list[dict], x: str, y: str) -> dict:
    train = [r for r in rows if _num(r.get(x)) is not None and _num(r.get(y)) is not None]
    n = len(train)
    plan = {"n_train": n, "x": x, "y": y, "gaps": coverage_gaps(rows), "enough": n >= MIN_BATCHES,
            "rmse": None, "r2_heldout": None, "curve": [], "next": measure_next(rows, x, y)}
    if n < MIN_BATCHES:
        plan["message"] = f"Not enough data yet ({n} batch{'es' if n != 1 else ''} with both): run any {MIN_BATCHES} to start."
        return plan
    xs, ys = [r[x] for r in train], [r[y] for r in train]
    if np.ptp(xs) == 0:
        plan["enough"] = False
        plan["message"] = "The %T measure is identical for every batch, so there is nothing to rank yet."
        plan["next"] = [{**c, "leverage": None, "where": ""} for c in plan["next"]]
        return plan
    _a, _b, _loo, rmse, r2, _r2f = ccmp.loo_line(xs, ys)
    plan["rmse"] = float(rmse)
    plan["r2_heldout"] = None if r2 != r2 else float(r2)
    plan["curve"] = learning_curve([(str(r["batch_id"]), r[x], r[y]) for r in train])
    return plan
