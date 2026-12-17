"""QC step for %T plates: Accept (cloud + Nexus push + verify) or Reject (delete).

Routes (registered by init_app):
  GET  /api/qc/log                       every recorded QC decision
  GET  /api/qc/<plate>/status            current status (re-checks Nexus lazily)
  POST /api/qc/<plate>/preview           the exact Nexus payload, nothing sent
  POST /api/qc/<plate>/accept            cloud upload -> Nexus push -> verify job
  POST /api/qc/<plate>/reject            delete the plate (body must have confirm=true)

Statuses: Unreviewed, Stored, Push failed, Verified in Nexus, Rejected. A plate is
"Stored" only when the Nexus push returned ok.
"""
from __future__ import annotations

import datetime as _dt
import json
import math
import threading
import time
import traceback
from pathlib import Path

from flask import jsonify, request

import coacervation_blob as cblob
import nexus_client
import nexus_fingerprint
from nexus_params import METRIC_KEYS, normalize_mode, timepoints_for
from nexus_payload import WellResult, build_nexus_payload
from nexus_verify import verify_in_nexus

STATUS_FILE = Path("qc_status.json")
STATUS_UNREVIEWED = "Unreviewed"
STATUS_STORED = "Stored"
STATUS_FAILED = "Push failed"
STATUS_VERIFIED = "Verified in Nexus"
STATUS_REJECTED = "Rejected"

VERIFY_DELAY_S = 60          # background job: poll Nexus this often...
VERIFY_ATTEMPTS = 60         # ...for up to an hour
VERIFY_MIN_GAP_S = 30        # minimum gap between status-triggered checks

_deps = None
_lock = threading.RLock()
_verifying: set[str] = set()


# --------------------------------------------------------------------------- #
# status store
# --------------------------------------------------------------------------- #
def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")


def _load() -> dict:
    if STATUS_FILE.exists():
        try:
            return json.loads(STATUS_FILE.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return {}
    return {}


def _update(plate: str, **fields) -> dict:
    with _lock:
        data = _load()
        key = _deps.norm_plate(plate)
        rec = data.get(key, {"plate": plate})
        rec.update(fields)
        rec["updated"] = _now()
        data[key] = rec
        STATUS_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return rec


def get_record(plate: str) -> dict:
    return _load().get(_deps.norm_plate(plate)) or {"plate": plate, "status": STATUS_UNREVIEWED}


# --------------------------------------------------------------------------- #
# wells + payload
# --------------------------------------------------------------------------- #
def _num(v):
    try:
        f = float(v)
        return None if math.isnan(f) else f
    except (TypeError, ValueError):
        return None


def _py(v):
    """numpy / NaN -> plain float or None so values never turn into 0 or blank."""
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) else f


def experiment_id(plate: str) -> str:
    return Path(plate).stem


def file_url(plate: str) -> str:
    container = ""
    try:
        container = cblob.AzureBlobClient().container_name or ""
    except Exception:  # noqa: BLE001
        pass
    rel = f"QC/{experiment_id(plate)}/curves.csv"
    return f"{container}/{rel}" if container else rel


def plate_wells(plate: str) -> list[dict]:
    """Organized troughs on the plate (empty troughs are skipped)."""
    rec = _deps.intake_for(plate)
    wells = []
    for t in ("1", "2"):
        r = rec.get(t) or {}
        if not any(str(r.get(k, "")).strip() for k in ("batch_id", "sample_id", "name", "description")):
            continue
        wells.append({
            "trough": int(t),
            "name": r.get("name") or r.get("description") or f"Trough {t}",
            "batch_id": str(r.get("batch_id", "")).strip(),
            "sample_id": str(r.get("sample_id", "")).strip(),
            "sample_weight": _num(r.get("sample_weight")),
            "water_weight": _num(r.get("water_weight")),
        })
    return wells


def build_plate_payload(plate: str) -> dict:
    """Fingerprints for the plate's mode only, validated into a Nexus payload."""
    mode = _deps.plate_timepoint_mode(plate)
    tps = timepoints_for(mode)
    wells = plate_wells(plate)
    result = {"plate": plate, "mode": mode, "timepoints": list(tps), "wells": [],
              "rows": [], "errors": [], "warnings": [], "summary": "", "can_accept": False,
              "file_url": file_url(plate)}
    if not wells:
        result["errors"].append("No organized samples on this plate. Name the troughs in Organize Samples first.")
        return result
    try:
        path = _deps.resolve_file(plate)
    except Exception as e:  # noqa: BLE001
        result["errors"].append(f"Plate file not found: {e}")
        return result

    results = []
    for w in wells:
        fps, err = {}, ""
        try:
            fps = nexus_fingerprint.fingerprint_by_metric(
                path, w["trough"], tps, endpoint_timepoint_minutes=_deps.endpoint_timepoint(plate))
            fps = {t: {k: _py(v) for k, v in d.items()} for t, d in fps.items()}
        except Exception as e:  # noqa: BLE001
            err = f"Could not compute fingerprint for trough {w['trough']}: {e}"
            result["errors"].append(err)
        results.append(WellResult(sample_id=w["sample_id"], batch_id=w["batch_id"],
                                  sample_weight=w["sample_weight"], water_weight=w["water_weight"],
                                  fingerprints=fps, file_url=result["file_url"]))
        n_missing = sum(1 for t in tps for k in METRIC_KEYS if fps.get(t, {}).get(k) is None)
        result["wells"].append({**w, "n_missing": n_missing if not err else None,
                                "sample_id_ok": bool(_valid_sid(w["sample_id"]))})

    payload = build_nexus_payload(results, mode)
    result["errors"] += payload["errors"]
    result["warnings"] = payload["warnings"]
    result["rows"] = payload["rows"]
    result["summary"] = payload["summary"]
    result["can_accept"] = not result["errors"]
    return result


def _valid_sid(sid: str) -> bool:
    import re
    return bool(re.match(r"^S-\d{8}-\d+$", sid or ""))


# --------------------------------------------------------------------------- #
# cloud step
# --------------------------------------------------------------------------- #
def _upload_cloud(plate: str, payload: dict) -> None:
    """Raw curves + fingerprint JSON to cloud storage via the existing cloud tool.
    Safe to repeat: blobs overwrite and an already-uploaded experiment is skipped."""
    client = cblob.AzureBlobClient()
    if not client.configured:
        raise RuntimeError("Cloud storage is not configured (see the Store Data step).")
    exp_id = experiment_id(plate)
    window = (1.0 / 21.0, 1.0 / 2.0)
    well_df, sample_df = _deps.experiment_frames(plate, None, 3.0, window, _deps.load_properties())
    if well_df is None or well_df.empty:
        raise RuntimeError("No curves could be read from the plate file.")
    base = f"QC/{exp_id}"
    client.upload_blob(f"{base}/curves.csv", well_df.to_csv(index=False).encode("utf-8"))
    fp_doc = {
        "plate": plate, "experiment_id": exp_id, "timepointMode": payload["mode"],
        "timepoints": payload["timepoints"], "generated_utc": _now(),
        "wells": [{"trough": w["trough"], "sample_id": w["sample_id"], "batch_id": w["batch_id"],
                   "name": w["name"]} for w in payload["wells"]],
        "rows": payload["rows"],
    }
    client.upload_blob(f"{base}/fingerprints.json",
                       json.dumps(fp_doc, indent=2, default=str).encode("utf-8"))
    cblob.merge_and_upload_experiment(
        exp_id, well_df, sample_df,
        {"source_file": plate, "purpose": "Nexus QC accept", "samples": ", ".join(
            w["sample_id"] for w in payload["wells"])},
        client=client)


def _remove_cloud(plate: str) -> None:
    """Best-effort cleanup of anything an earlier Accept attempt left in cloud storage."""
    try:
        client = cblob.AzureBlobClient()
        if not client.configured:
            return
        exp_id = experiment_id(plate)
        for name in ("curves.csv", "fingerprints.json"):
            client.delete_blob(f"QC/{exp_id}/{name}")
        cblob.delete_experiment(exp_id, client=client)
    except Exception:  # noqa: BLE001
        pass


# --------------------------------------------------------------------------- #
# verification
# --------------------------------------------------------------------------- #
def _verify_once(plate: str) -> dict:
    rec = get_record(plate)
    if rec.get("status") != STATUS_STORED:
        return rec
    key = _deps.norm_plate(plate)
    with _lock:
        if key in _verifying:
            return rec
        _verifying.add(key)
    try:
        res = verify_in_nexus(rec.get("sample_ids") or [], rec.get("mode"))
        info = {"checked": _now(), "ok": res.get("ok", False), "error": res.get("error"),
                "missing": res.get("missing", [])}
        if res.get("ok") and res.get("verified"):
            return _update(plate, status=STATUS_VERIFIED, verify=info, verified=_now())
        return _update(plate, verify=info)
    except Exception as e:  # noqa: BLE001
        return _update(plate, verify={"checked": _now(), "ok": False, "error": str(e), "missing": []})
    finally:
        with _lock:
            _verifying.discard(key)


def _verify_job(plate: str) -> None:
    for _ in range(VERIFY_ATTEMPTS):
        time.sleep(VERIFY_DELAY_S)
        if _verify_once(plate).get("status") != STATUS_STORED:
            return


def _start_verify_job(plate: str) -> None:
    threading.Thread(target=_verify_job, args=(plate,), daemon=True,
                     name=f"nexus-verify-{experiment_id(plate)}").start()


def _stale(rec: dict) -> bool:
    last = (rec.get("verify") or {}).get("checked")
    if not last:
        return True
    try:
        age = (_dt.datetime.now(_dt.timezone.utc) - _dt.datetime.fromisoformat(last)).total_seconds()
    except ValueError:
        return True
    return age >= VERIFY_MIN_GAP_S


# --------------------------------------------------------------------------- #
# routes
# --------------------------------------------------------------------------- #
def _err(msg: str, code: int = 400, **extra):
    return jsonify({"ok": False, "error": msg, **extra}), code


def init_app(app, deps) -> None:
    """``deps`` supplies the app helpers (avoids importing the app module):
    norm_plate, resolve_file, load_intake_store, plate_timepoint_mode,
    delete_plate_files, experiment_frames, load_properties."""
    global _deps
    _deps = deps

    @app.route("/api/qc/log")
    def qc_log():
        recs = sorted(_load().values(), key=lambda r: r.get("updated", ""), reverse=True)
        return jsonify({"ok": True, "records": [{k: v for k, v in r.items() if k != "rows"} for r in recs]})

    @app.route("/api/qc/<path:plate_id>/status")
    def qc_status(plate_id):
        rec = get_record(plate_id)
        if rec.get("status") == STATUS_STORED and _stale(rec):
            rec = _verify_once(plate_id)
        return jsonify({"ok": True, **{k: v for k, v in rec.items() if k != "rows"}})

    @app.route("/api/qc/<path:plate_id>/preview", methods=["POST"])
    def qc_preview(plate_id):
        try:
            p = build_plate_payload(plate_id)
            return jsonify({"ok": True, **p})
        except Exception as e:  # noqa: BLE001
            return _err(str(e), 500, trace=traceback.format_exc())

    @app.route("/api/qc/<path:plate_id>/accept", methods=["POST"])
    def qc_accept(plate_id):
        try:
            rec = get_record(plate_id)
            if rec.get("status") in (STATUS_STORED, STATUS_VERIFIED):
                return _err(f"Already {rec['status']}.", 409)
            p = build_plate_payload(plate_id)
            if not p["can_accept"]:
                return _err("Blocked: fix these before accepting.", 400,
                            errors=p["errors"], summary=p["summary"])
            sample_ids = [w["sample_id"] for w in p["wells"]]
            base = {"mode": p["mode"], "sample_ids": sample_ids, "summary": p["summary"],
                    "file_url": p["file_url"], "verify": None}
            try:
                _upload_cloud(plate_id, p)
            except Exception as e:  # noqa: BLE001
                r = _update(plate_id, status=STATUS_FAILED, error=f"Cloud upload failed: {e}", **base)
                return jsonify({"ok": False, "error": r["error"], "status": STATUS_FAILED})
            res = nexus_client.push(p["rows"])
            if res.get("ok"):
                r = _update(plate_id, status=STATUS_STORED, error=None, stored=_now(),
                            n_rows=len(p["rows"]), **base)
                _start_verify_job(plate_id)
                return jsonify({"ok": True, "status": r["status"], "summary": p["summary"],
                                "n_rows": len(p["rows"])})
            r = _update(plate_id, status=STATUS_FAILED, error=res.get("error") or "Nexus push failed.", **base)
            return jsonify({"ok": False, "error": r["error"], "status": STATUS_FAILED})
        except Exception as e:  # noqa: BLE001
            return _err(str(e), 500, trace=traceback.format_exc())

    @app.route("/api/qc/<path:plate_id>/reject", methods=["POST"])
    def qc_reject(plate_id):
        try:
            body = request.get_json(silent=True) or {}
            if body.get("confirm") is not True:
                return _err("Reject must be confirmed.", 400)
            rec = get_record(plate_id)
            if rec.get("status") in (STATUS_STORED, STATUS_VERIFIED):
                return _err(f"This plate is already {rec['status']}; it can't be rejected here.", 409)
            try:
                _deps.delete_plate_files(plate_id)
            except ValueError as ve:
                return _err(str(ve), 404)
            if rec.get("file_url"):   # an earlier Accept attempt may have left cloud data
                _remove_cloud(plate_id)
            r = _update(plate_id, status=STATUS_REJECTED, error=None, rejected=_now())
            return jsonify({"ok": True, "status": r["status"]})
        except Exception as e:  # noqa: BLE001
            return _err(str(e), 500, trace=traceback.format_exc())
