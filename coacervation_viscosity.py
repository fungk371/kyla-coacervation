"""Optional viscosity measurements keyed to a plate, sheet and trough."""

from __future__ import annotations

import datetime
import math
import sqlite3
from contextlib import closing

from coacervation_storage import DATA_DIR

DB_PATH = DATA_DIR / "viscosity.db"


def connect():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE IF NOT EXISTS viscosity (
        id INTEGER PRIMARY KEY,
        filename TEXT NOT NULL,
        sheet TEXT NOT NULL,
        trough INTEGER NOT NULL,
        value_cp REAL NOT NULL,
        measured_date TEXT NOT NULL,
        temperature_c REAL,
        method TEXT NOT NULL,
        notes TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS pending_viscosity (
        id INTEGER PRIMARY KEY,
        sample_label TEXT NOT NULL,
        value_cp REAL NOT NULL,
        measured_date TEXT NOT NULL,
        temperature_c REAL,
        method TEXT NOT NULL,
        notes TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""")
    return conn


def measurements(sources):
    with closing(connect()) as conn:
        return [
            [dict(row) for row in conn.execute(
                """SELECT id, value_cp, measured_date, temperature_c, method, notes
                   FROM viscosity WHERE filename = ? AND sheet = ? AND trough = ?
                   ORDER BY measured_date DESC, id DESC""",
                (source["filename"], source["sheet"], source["trough"]),
            )]
            for source in sources
        ]


def _validate_measurement(data):
    try:
        value = float(data.get("value_cp", ""))
    except (TypeError, ValueError) as exc:
        raise ValueError("Enter a viscosity in cP greater than zero.") from exc
    if not math.isfinite(value) or value <= 0:
        raise ValueError("Enter a viscosity in cP greater than zero.")
    temperature = data.get("temperature_c")
    if temperature in (None, ""):
        temperature = None
    else:
        try:
            temperature = float(temperature)
        except (TypeError, ValueError) as exc:
            raise ValueError("Enter a valid temperature in °C.") from exc
        if not math.isfinite(temperature):
            raise ValueError("Enter a valid temperature in °C.")
    date = str(data.get("measured_date") or "").strip()
    if date:
        try:
            datetime.date.fromisoformat(date)
        except ValueError as exc:
            raise ValueError("Enter a valid measurement date.") from exc
    method = str(data.get("method") or "").strip()
    notes = str(data.get("notes") or "").strip()
    if len(method) > 200 or len(notes) > 2000:
        raise ValueError("Method or notes are too long.")
    return value, date, temperature, method, notes


def add(source, data):
    value, date, temperature, method, notes = _validate_measurement(data)
    with closing(connect()) as conn, conn:
        conn.execute(
            """INSERT INTO viscosity
               (filename, sheet, trough, value_cp, measured_date, temperature_c, method, notes)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (source["filename"], source["sheet"], source["trough"], value, date, temperature, method, notes),
        )


def pending_measurements():
    with closing(connect()) as conn:
        return [dict(row) for row in conn.execute(
            """SELECT id, sample_label, value_cp, measured_date, temperature_c, method, notes
               FROM pending_viscosity ORDER BY id"""
        )]


def add_pending(data):
    label = data.get("sample_label")
    if not isinstance(label, str) or not label.strip() or len(label.strip()) > 300:
        raise ValueError("Enter a sample description of up to 300 characters.")
    value, date, temperature, method, notes = _validate_measurement(data)
    with closing(connect()) as conn, conn:
        conn.execute(
            """INSERT INTO pending_viscosity
               (sample_label, value_cp, measured_date, temperature_c, method, notes)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (label.strip(), value, date, temperature, method, notes),
        )


def link_pending(record_id, source):
    with closing(connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM pending_viscosity WHERE id = ?", (record_id,)).fetchone()
        if row is None:
            return False
        note = f"Pending sample: {row['sample_label']}"
        if row["notes"]:
            note += f". {row['notes']}"
        conn.execute(
            """INSERT INTO viscosity
               (filename, sheet, trough, value_cp, measured_date, temperature_c, method, notes)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (source["filename"], source["sheet"], source["trough"], row["value_cp"],
             row["measured_date"], row["temperature_c"], row["method"], note),
        )
        conn.execute("DELETE FROM pending_viscosity WHERE id = ?", (record_id,))
        return True


def delete_pending(record_id):
    with closing(connect()) as conn, conn:
        return bool(conn.execute("DELETE FROM pending_viscosity WHERE id = ?", (record_id,)).rowcount)


def delete(record_id):
    with closing(connect()) as conn, conn:
        return bool(conn.execute("DELETE FROM viscosity WHERE id = ?", (record_id,)).rowcount)


def has_records(filename):
    if not DB_PATH.exists():
        return False
    with closing(connect()) as conn:
        return bool(conn.execute("SELECT 1 FROM viscosity WHERE filename = ? LIMIT 1", (filename,)).fetchone())


def rename_file(old, new):
    if not DB_PATH.exists():
        return
    with closing(connect()) as conn, conn:
        conn.execute("UPDATE viscosity SET filename = ? WHERE filename = ?", (new, old))
