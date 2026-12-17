"""Shared two-sample plate rerun workflow."""

from __future__ import annotations

import base64
import io
import json
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path

from flask import Blueprint, current_app, jsonify, render_template, request
from matplotlib.figure import Figure
from matplotlib.ticker import FixedLocator, FuncFormatter

from coacervation_storage import DATA_DIR

DB_PATH = DATA_DIR / "replicate_runs.db"


def connect():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS replicate_groups (
            id INTEGER PRIMARY KEY,
            original TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL,
            samples_json TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS replicate_runs (
            id INTEGER PRIMARY KEY,
            group_id INTEGER NOT NULL REFERENCES replicate_groups(id),
            filename TEXT NOT NULL UNIQUE,
            original_filename TEXT NOT NULL,
            number INTEGER NOT NULL,
            mode TEXT NOT NULL,
            run_date TEXT NOT NULL,
            notes TEXT NOT NULL,
            metadata_json TEXT NOT NULL,
            linked INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(group_id, number)
        );
    """)
    return conn


def run_metadata(filename):
    """Keep copied metadata and the read mode even after a run is unlinked."""
    if not DB_PATH.exists():
        return None
    with closing(connect()) as conn:
        row = conn.execute(
            "SELECT metadata_json, mode FROM replicate_runs WHERE filename = ?",
            (filename,),
        ).fetchone()
    if not row:
        return None
    return {**json.loads(row["metadata_json"]), "mode": row["mode"]}


def run_search_index():
    if not DB_PATH.exists():
        return {}
    with closing(connect()) as conn:
        rows = conn.execute(
            """SELECT r.filename, r.original_filename, r.number, r.run_date,
                      r.metadata_json, r.linked, g.title
               FROM replicate_runs r JOIN replicate_groups g ON g.id = r.group_id"""
        ).fetchall()
    return {
        row["filename"]: {
            "title": row["title"], "original_filename": row["original_filename"],
            "number": row["number"], "run_date": row["run_date"],
            "linked": bool(row["linked"]), **json.loads(row["metadata_json"]),
        }
        for row in rows
    }


def is_linked(filename):
    if not DB_PATH.exists():
        return False
    with closing(connect()) as conn:
        return bool(conn.execute(
            """SELECT 1 FROM replicate_groups WHERE original = ?
               UNION ALL SELECT 1 FROM replicate_runs WHERE filename = ? AND linked = 1""",
            (filename, filename),
        ).fetchone())


def rename_plate(old, new):
    if not DB_PATH.exists():
        return
    with closing(connect()) as conn, conn:
        conn.execute("UPDATE replicate_groups SET original = ? WHERE original = ?", (new, old))
        conn.execute("UPDATE replicate_runs SET filename = ? WHERE filename = ?", (new, old))
        conn.execute("UPDATE replicate_runs SET original_filename = ? WHERE original_filename = ?", (new, old))


def forget_unlinked(filename):
    if not DB_PATH.exists():
        return
    with closing(connect()) as conn, conn:
        conn.execute("DELETE FROM replicate_runs WHERE filename = ? AND linked = 0", (filename,))


def create_blueprint(plate):
    bp = Blueprint("replicates", __name__, url_prefix="/replicates")

    @bp.errorhandler(ValueError)
    def invalid(error):
        return jsonify(ok=False, error=str(error)), 400

    def group_for(conn, group_id):
        group = conn.execute("SELECT * FROM replicate_groups WHERE id = ?", (group_id,)).fetchone()
        if not group:
            raise ValueError("That replicate group was not found.")
        return group

    def available_plate(name):
        if not isinstance(name, str) or name not in plate.list_raw_txt() or Path(name).suffix.lower() != ".txt":
            raise ValueError("Choose an existing two-sample .txt plate.")
        return plate.resolve_file(name)

    def group_data(conn, group):
        runs = conn.execute(
            "SELECT id, filename, original_filename, number, run_date, notes, mode FROM replicate_runs "
            "WHERE group_id = ? AND linked = 1 ORDER BY number", (group["id"],)
        ).fetchall()
        return {
            "id": group["id"], "original": group["original"], "title": group["title"],
            "samples": json.loads(group["samples_json"]),
            "runs": [dict(row) for row in runs],
        }

    @bp.get("/")
    def page():
        return render_template("replicates.html")

    @bp.get("/api/sources")
    def sources():
        query = request.args.get("q", "").strip().lower()
        out = []
        for name in plate.list_raw_txt():
            if Path(name).suffix.lower() != ".txt":
                continue
            names = plate.resolve_names(name, None)
            intake = plate.intake_for(name)
            names = {t: (intake.get(t, {}).get("name") or names[t]) for t in ("1", "2")}
            if query and query not in " ".join((name, names["1"], names["2"])).lower():
                continue
            out.append({"filename": name, "names": names})
        return jsonify(ok=True, sources=out)

    @bp.get("/api/groups")
    def groups():
        with closing(connect()) as conn:
            rows = conn.execute("SELECT * FROM replicate_groups ORDER BY created_at DESC, id DESC").fetchall()
            return jsonify(ok=True, groups=[group_data(conn, row) for row in rows])

    @bp.post("/api/groups")
    def create_group():
        data = request.get_json() or {}
        filename = data.get("original", "")
        path = available_plate(filename)
        df = plate.parse_and_annotate(path)
        if set(df["trough"].unique()) != {1, 2}:
            raise ValueError("The original plate must contain both troughs.")
        title = str(data.get("title", "")).strip()
        samples = {str(t): str((data.get("samples") or {}).get(str(t), "")).strip() for t in (1, 2)}
        if not title or not all(samples.values()):
            raise ValueError("Enter a group name and a name for each sample.")
        with closing(connect()) as conn, conn:
            if conn.execute("SELECT 1 FROM replicate_groups WHERE original = ?", (filename,)).fetchone():
                raise ValueError("This original plate already has a replicate group.")
            cur = conn.execute(
                "INSERT INTO replicate_groups (original, title, samples_json) VALUES (?, ?, ?)",
                (filename, title, json.dumps(samples)),
            )
            group = group_for(conn, cur.lastrowid)
            return jsonify(ok=True, group=group_data(conn, group))

    @bp.post("/api/groups/<int:group_id>/runs")
    def add_run(group_id):
        upload = request.files.get("file")
        mode = request.form.get("mode", "")
        date = request.form.get("date", "").strip()
        notes = request.form.get("notes", "").strip()
        if not upload or not upload.filename or Path(upload.filename).suffix.lower() != ".txt":
            raise ValueError("Choose a plate-reader .txt file.")
        if mode not in ("fast", "full"):
            raise ValueError("Choose Fast or Full for the new run.")
        if len(date) > 40 or len(notes) > 2000:
            raise ValueError("Date or notes are too long.")

        with closing(connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            group = group_for(conn, group_id)
            available_plate(group["original"])
            samples = json.loads(group["samples_json"])
            details = plate.resolve_details(group["original"], None)
            intake = plate.intake_for(group["original"])
            number = conn.execute(
                "SELECT COALESCE(MAX(number), 0) + 1 FROM replicate_runs WHERE group_id = ?",
                (group_id,),
            ).fetchone()[0]
            name = f"replicate_{uuid.uuid4().hex}.txt"
            plate.RAW_DIR.mkdir(parents=True, exist_ok=True)
            path = plate.RAW_DIR / name
            created = False
            try:
                with path.open("xb") as target:
                    created = True
                    upload.save(target)
                raw = plate.parse_kinetic_plate_file(path, endpoint_timepoint_minutes=0.0 if mode == "fast" else None)
                df = plate.annotate_concentration(raw)
                if set(df["trough"].unique()) != {1, 2}:
                    raise ValueError("The uploaded file must contain measurements for both troughs.")
                copied = {}
                for t in ("1", "2"):
                    copied[t] = {
                        **details.get(t, {}), **intake.get(t, {}),
                        "plate_id": name, "trough": t, "name": samples[t],
                        "replicate": number,
                    }
                metadata = {"intake": copied, "names": samples,
                            "sample_metadata": plate.sample_metadata_for(group["original"], None)}
                conn.execute(
                    """INSERT INTO replicate_runs
                       (group_id, filename, original_filename, number, mode, run_date, notes, metadata_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (group_id, name, upload.filename, number, mode, date, notes, json.dumps(metadata)),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                if created:
                    path.unlink(missing_ok=True)
                raise
            return jsonify(ok=True, group=group_data(conn, group))

    @bp.post("/api/groups/<int:group_id>/runs/<int:run_id>/remove")
    def remove_run(group_id, run_id):
        with closing(connect()) as conn, conn:
            group = group_for(conn, group_id)
            result = conn.execute(
                "UPDATE replicate_runs SET linked = 0 WHERE id = ? AND group_id = ? AND linked = 1",
                (run_id, group_id),
            )
            if not result.rowcount:
                raise ValueError("That linked replicate was not found.")
            return jsonify(ok=True, group=group_data(conn, group))

    def curves(group_id):
        with closing(connect()) as conn:
            group = group_for(conn, group_id)
            group_dict = group_data(conn, group)
        runs = [{"filename": group_dict["original"], "label": "Original"}]
        runs.extend({
            "filename": r["filename"],
            "label": f"Replicate {r['number']}" + (f" ({r['run_date']})" if r["run_date"] else ""),
        } for r in group_dict["runs"])
        frames = []
        for run in runs:
            try:
                df = plate.parse_and_annotate(available_plate(run["filename"]))
                allowed = plate.explicit_timepoints(run["filename"])
                if allowed is not None:
                    df = df[df["timepoint_minutes"].isin(allowed)]
            except (FileNotFoundError, ValueError) as exc:
                raise ValueError(f"Cannot read {run['label']} ({run['filename']}): {exc}") from exc
            frames.append((run, df))
        shared = None
        for run, df in frames:
            for trough in (1, 2):
                sub = df[df["trough"] == trough].dropna(subset=["formula_fraction", "transmission_pct"])
                times = set(float(x) for x in sub["timepoint_minutes"].dropna().unique())
                shared = times if shared is None else shared & times
        return group_dict, frames, sorted(shared or [])

    @bp.get("/api/groups/<int:group_id>/times")
    def times(group_id):
        _, _, shared = curves(group_id)
        return jsonify(ok=True, timepoints=shared)

    @bp.get("/api/groups/<int:group_id>/plot")
    def plot(group_id):
        group, frames, shared = curves(group_id)
        try:
            timepoint = float(request.args.get("timepoint", ""))
        except ValueError as exc:
            raise ValueError("Choose an available read time.") from exc
        if timepoint not in shared:
            raise ValueError("That read time is not available in every run and trough.")
        fig = Figure(figsize=(12, 4.8), layout="constrained")
        axes = fig.subplots(1, 2, sharey=True)
        for trough, ax in enumerate(axes, 1):
            ymax = 100.0
            for run, df in frames:
                sub = df[(df["trough"] == trough) & (df["timepoint_minutes"] == timepoint)]
                sub = sub.dropna(subset=["formula_fraction", "transmission_pct"]).copy()
                sub = sub[(sub["formula_fraction"] > 0) & (sub["formula_fraction"] < 1)]
                sub["dilution"] = 1 / sub["formula_fraction"] - 1
                sub = sub.sort_values("dilution")
                if sub.empty:
                    raise ValueError(f"No valid dilution points in {run['label']}, trough {trough}.")
                ymax = max(ymax, float(sub["transmission_pct"].max()) + 2)
                ax.plot(sub["dilution"], sub["transmission_pct"], marker="o", markersize=3,
                        linewidth=1.2, label=run["label"])
            ax.set_xscale("log")
            ax.set_ylim(0, ymax)
            ax.xaxis.set_major_locator(FixedLocator([1, 2, 5, 10, 50, 100, 500]))
            ax.xaxis.set_major_formatter(FuncFormatter(lambda value, _: f"1:{value:g}"))
            ax.tick_params(axis="x", rotation=35)
            ax.set_title(f"Trough {trough}: {group['samples'][str(trough)]}")
            ax.set_xlabel("1 part product : X parts diluent")
            ax.grid(True, alpha=0.25)
            ax.legend(fontsize=8)
        axes[0].set_ylabel("Transmittance (%T)")
        fig.suptitle(f"{group['title']} — {timepoint:g} min")
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=130)
        return jsonify(ok=True, image=base64.b64encode(buf.getvalue()).decode("ascii"))

    return bp
