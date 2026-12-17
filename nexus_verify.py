"""Check that pushed values have landed in Nexus (port of server/nexus/verify.ts)."""
from __future__ import annotations

import warnings

from nexus_params import PARAMLIST_ID, expected_value_count, normalize_mode, timepoints_for


def verify_sql(sample_ids: list[str], mode) -> str:
    suffixes = ",".join(f"'{t}Min'" for t in timepoints_for(mode))
    ids = ",".join("'" + s.replace("'", "") + "'" for s in sample_ids)
    return f"""
SELECT keyid1,
       COUNT(enteredvalue) AS n_values,
       {expected_value_count(mode)} AS n_expected,
       MAX(datacaptureid) AS datacaptureid, MAX(createtool) AS createtool, MAX(moddt) AS last_mod
FROM cdl_stc_prod.silver_nexus.sdidataitem
WHERE paramlistid = '{PARAMLIST_ID}'
  AND variantid = 'Reportable'
  AND regexp_extract(paramid, '(\\\\d+Min)$', 1) IN ({suffixes})
  AND keyid1 IN ({ids})
  AND NOT coalesce(_deleted, false)
GROUP BY keyid1"""


def verify_in_nexus(sample_ids: list[str], mode) -> dict:
    """Verified when every sample has n_values >= n_expected (fast = 10, full = 50)."""
    import pandas as pd
    import coacervation_nexus as cnx

    mode = normalize_mode(mode)
    if not sample_ids:
        return {"ok": False, "verified": False, "error": "No sample IDs to verify."}
    if not cnx.status().get("ready"):
        return {"ok": False, "verified": False, "error": "Databricks/Nexus not configured (no token)."}
    conn = cnx._connect()
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            df = pd.read_sql(verify_sql(sample_ids, mode), conn)
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
    expected = expected_value_count(mode)
    got = {str(r["keyid1"]): int(r["n_values"] or 0) for r in df.to_dict("records")}
    per_sample = [{"sample_id": s, "n_values": got.get(s, 0), "n_expected": expected}
                  for s in sample_ids]
    missing = [p["sample_id"] for p in per_sample if p["n_values"] < expected]
    return {"ok": True, "verified": not missing, "per_sample": per_sample, "missing": missing}
