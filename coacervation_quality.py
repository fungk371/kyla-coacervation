"""Data-quality helpers: missing sample details, test-file detection and a 0-100 curve score.

Pure functions only (no Flask) so they can be tested on their own.
"""
from __future__ import annotations

import math
import re

# (label shown to the user, keys that can hold the value)
REQUIRED_FIELDS = (
    ("Chassis", ("chassis",)),
    ("Polymer / component", ("polymer", "component")),
    ("Concentration", ("concentration",)),
    ("Batch ID", ("batch_id", "sample_key")),
)
TEST_FILE_RE = re.compile(r"(?i)(^|[^a-z])test|xml|replicate_")
MIN_POINTS = 8


def missing_fields(sample: dict) -> list[str]:
    """Labels of the required details that are empty for one sample row."""
    return [label for label, keys in REQUIRED_FIELDS
            if not any(str(sample.get(k) or "").strip() for k in keys)]


def missing_summary(samples: list[dict]) -> dict:
    """Counts per missing detail plus one row for every sample that lacks something."""
    counts = {label: 0 for label, _ in REQUIRED_FIELDS}
    rows = []
    for s in samples:
        miss = missing_fields(s)
        for m in miss:
            counts[m] += 1
        if miss:
            rows.append({"id": s.get("id", ""), "file": s.get("file", ""), "sheet": s.get("sheet", ""),
                         "trough": s.get("trough"), "title": s.get("name", ""), "missing": miss})
    return {"n_samples": len(samples), "n_incomplete": len(rows), "counts": counts, "rows": rows}


def upload_warnings(samples: list[dict], files: list[str]) -> list[str]:
    """Plain-language warnings for freshly uploaded plates whose samples lack details."""
    out = []
    for f in files:
        mine = [s for s in samples if s.get("file") == f]
        bad = [s for s in mine if missing_fields(s)]
        if not bad:
            continue
        labels = sorted({m for s in bad for m in missing_fields(s)})
        out.append(f"{f}: {len(bad)} of {len(mine)} samples are missing {', '.join(labels)}. "
                   "The data is saved, but fill these in (Manage data > Organize samples) so the samples can be found and compared.")
    return out


def looks_like_test(filename: str) -> bool:
    return bool(TEST_FILE_RE.search(str(filename or "")))


def suggest_archive(files: list[str], archived) -> list[str]:
    return [f for f in files if f not in archived and looks_like_test(f)]


def auto_flag(x, y, k=4.5, floor=6.0, win=5) -> list[int]:
    """Points that jump away from their neighbours (same rule as the artifact-well suggestion)."""
    n, half = len(y), win // 2
    if n == 0:
        return []
    med = [sorted(y[max(0, i - half):min(n, i + half + 1)])[len(y[max(0, i - half):min(n, i + half + 1)]) // 2]
           for i in range(n)]
    r = [a - b for a, b in zip(y, med)]
    rm = sorted(r)[n // 2]
    mad = sorted(abs(v - rm) for v in r)[n // 2]
    sig = 1.4826 * mad if mad > 0 else 1e-9
    return [i for i, v in enumerate(r) if abs(v) > max(k * sig, floor)]


def _scatter(y: list[float], skip: set[int]) -> float:
    """Robust spread of each point around the median of its neighbours (flagged points ignored)."""
    keep = [v for i, v in enumerate(y) if i not in skip]
    if len(keep) < 5:
        return 0.0
    half = 2
    res = []
    for i, v in enumerate(keep):
        win = sorted(keep[max(0, i - half):i + half + 1])
        res.append(v - win[len(win) // 2])
    m = sorted(res)[len(res) // 2]
    mad = sorted(abs(v - m) for v in res)[len(res) // 2]
    return 1.4826 * mad


def band(score: float) -> str:
    return "green" if score >= 80 else ("amber" if score >= 50 else "red")


def score_curve(x, y, n_excluded: int = 0) -> dict:
    """Score one %T-vs-dilution curve 0-100 (100 = clean) and say why points were lost.

    x is the dilution ratio, y the %T of each well that is still in use;
    n_excluded is the number of wells already removed by hand.
    """
    pts = sorted((float(a), float(b)) for a, b in zip(x, y)
                 if a is not None and b is not None and math.isfinite(a) and math.isfinite(b))
    n = len(pts)
    reasons: list[str] = []
    if n < 3:
        return {"score": 0, "band": "red", "reasons": [f"only {n} usable wells"], "n_points": n}
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    penalty = 0.0

    if n < MIN_POINTS:
        penalty += min(30, (MIN_POINTS - n) * 6)
        reasons.append(f"only {n} wells with data (expect {MIN_POINTS} or more)")

    flagged = auto_flag(xs, ys) if n > 5 else []
    if flagged:
        penalty += min(40, 8 * len(flagged))
        reasons.append(f"{len(flagged)} outlier well{'s' if len(flagged) != 1 else ''}")

    tail = sorted(ys[-3:])
    baseline = tail[len(tail) // 2]
    if baseline < 90:
        penalty += min(30, (92 - baseline) * 2)
        reasons.append(f"baseline {baseline:.0f} %T at highest dilution (expect near 100)")

    sigma = _scatter(ys, set(flagged))
    if sigma > 3:
        penalty += min(20, (sigma - 3) * 4)
        reasons.append(f"noisy curve (about \u00b1{sigma:.0f} %T scatter between neighbouring wells)")

    if n_excluded:
        penalty += min(15, 3 * n_excluded)
        reasons.append(f"{n_excluded} well{'s' if n_excluded != 1 else ''} already excluded")

    score = max(0, round(100 - penalty))
    return {"score": score, "band": band(score), "reasons": reasons, "n_points": n}
