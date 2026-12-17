"""Build the Nexus payload for one plate (port of server/nexus/payload.ts)."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from nexus_params import (
    METRIC_KEYS, PARAMLIST_ID, PREPARATION, REPORTABLE,
    normalize_mode, param_id, timepoints_for,
)

SAMPLE_ID_RE = re.compile(r"^S-\d{8}-\d+$")


@dataclass
class WellResult:
    sample_id: str
    file_url: str
    # {timepoint_min: {metric_key: value}}; fast plates carry only {0: {...}}
    fingerprints: dict = field(default_factory=dict)
    batch_id: str = ""
    sample_weight: float | None = None
    water_weight: float | None = None


def _missing(v) -> bool:
    return v is None or (isinstance(v, float) and math.isnan(v))


def build_nexus_payload(wells: list[WellResult], mode, dataset: int = 1) -> dict:
    """Return {rows, errors, warnings, summary}. Only the plate mode's timepoints
    are ever emitted; a missing value is an error, never a 0 or blank row."""
    mode = normalize_mode(mode)
    timepoints = timepoints_for(mode)
    rows: list[dict] = []
    errors: list[str] = []
    warnings: list[str] = []
    seen: set[str] = set()

    def row(base, variant, paramid, value):
        rows.append({**base, "variantid": variant["variantId"],
                     "paramlistversionid": variant["paramListVersionId"],
                     "paramid": paramid, "value": value})

    for w in wells:
        if not SAMPLE_ID_RE.match(w.sample_id or ""):
            errors.append(f"Bad sample ID: {w.sample_id or '(none)'}")
        if w.sample_id and w.sample_id in seen:
            errors.append(f"Duplicate sample ID: {w.sample_id}")
        seen.add(w.sample_id)
        base = {"sdcid": "Sample", "keyid1": w.sample_id, "paramlistid": PARAMLIST_ID,
                "dataset": dataset, "replicateid": 1}

        for t in timepoints:
            for m in METRIC_KEYS:
                v = (w.fingerprints.get(t) or {}).get(m)
                if _missing(v):
                    errors.append(f"{w.sample_id}: missing {param_id(m, t)}")
                    continue
                row(base, REPORTABLE, param_id(m, t), v)

        extra = sorted(int(t) for t in w.fingerprints if int(t) not in timepoints)
        if extra:
            warnings.append(f"{w.sample_id}: ignored timepoints {', '.join(map(str, extra))} min "
                            f"(plate mode = {mode})")

        row(base, REPORTABLE, "File Name", w.file_url)
        if w.sample_weight is not None:
            row(base, PREPARATION, "Sample Weight", w.sample_weight)
        if w.water_weight is not None:
            row(base, PREPARATION, "Water Weight", w.water_weight)

    summary = (f"{len(wells)} samples \u00d7 {len(METRIC_KEYS)} metrics \u00d7 "
               f"{len(timepoints)} timepoint(s)")
    return {"rows": rows, "errors": errors, "warnings": warnings, "summary": summary}
