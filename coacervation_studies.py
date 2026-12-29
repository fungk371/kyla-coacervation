"""Persistent study sets of individual file/sheet/trough measurements."""

import sqlite3
from contextlib import closing

from coacervation_storage import DATA_DIR

DB_PATH = DATA_DIR / "study_sets.db"


def connect():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS studies (
            id INTEGER PRIMARY KEY,
            title TEXT NOT NULL,
            objective TEXT NOT NULL,
            notes TEXT NOT NULL,
            worksheet_id TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS study_samples (
            study_id INTEGER NOT NULL REFERENCES studies(id) ON DELETE CASCADE,
            filename TEXT NOT NULL,
            sheet TEXT NOT NULL,
            trough INTEGER NOT NULL CHECK (trough IN (1, 2)),
            PRIMARY KEY (study_id, filename, sheet, trough)
        );
        CREATE TABLE IF NOT EXISTS study_batches (
            study_id INTEGER NOT NULL REFERENCES studies(id) ON DELETE CASCADE,
            batch_id TEXT NOT NULL,
            PRIMARY KEY (study_id, batch_id)
        );
    """)
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(studies)")}
    if "worksheet_id" not in columns:
        conn.execute("ALTER TABLE studies ADD COLUMN worksheet_id TEXT NOT NULL DEFAULT ''")
    for extra in ("conclusions", "contacts"):
        if extra not in columns:
            conn.execute(f"ALTER TABLE studies ADD COLUMN {extra} TEXT NOT NULL DEFAULT ''")
    conn.commit()
    return conn


def list_studies():
    with closing(connect()) as conn:
        result = []
        for study in conn.execute("SELECT * FROM studies ORDER BY title, id").fetchall():
            members = conn.execute(
                "SELECT filename, sheet, trough FROM study_samples WHERE study_id = ? ORDER BY rowid",
                (study["id"],),
            ).fetchall()
            batches = conn.execute(
                "SELECT batch_id FROM study_batches WHERE study_id = ? ORDER BY rowid", (study["id"],)).fetchall()
            result.append({**dict(study), "members": [dict(m) for m in members],
                           "batches": [b["batch_id"] for b in batches]})
        return result


def add_batches(study_id, batch_ids):
    ids = [str(b).strip() for b in batch_ids if str(b).strip()]
    with closing(connect()) as conn, conn:
        if not conn.execute("SELECT 1 FROM studies WHERE id = ?", (study_id,)).fetchone():
            raise ValueError("Experimental set not found.")
        conn.executemany("INSERT OR IGNORE INTO study_batches (study_id, batch_id) VALUES (?, ?)",
                         [(study_id, b) for b in ids])


def remove_batch(study_id, batch_id):
    with closing(connect()) as conn, conn:
        conn.execute("DELETE FROM study_batches WHERE study_id = ? AND batch_id = ?", (study_id, str(batch_id).strip()))


def create(title, objective, notes, worksheet_id="", conclusions="", contacts=""):
    with closing(connect()) as conn, conn:
        cur = conn.execute(
            "INSERT INTO studies (title, objective, notes, worksheet_id, conclusions, contacts) VALUES (?, ?, ?, ?, ?, ?)",
            (title, objective, notes, worksheet_id, conclusions, contacts))
        return cur.lastrowid


def update(study_id, title, objective, notes, worksheet_id="", conclusions="", contacts=""):
    with closing(connect()) as conn, conn:
        return conn.execute(
            "UPDATE studies SET title = ?, objective = ?, notes = ?, worksheet_id = ?, conclusions = ?, contacts = ? "
            "WHERE id = ?",
            (title, objective, notes, worksheet_id, conclusions, contacts, study_id)).rowcount > 0


def delete(study_id):
    with closing(connect()) as conn, conn:
        return conn.execute("DELETE FROM studies WHERE id = ?", (study_id,)).rowcount > 0


def exists(study_id):
    with closing(connect()) as conn:
        return conn.execute("SELECT 1 FROM studies WHERE id = ?", (study_id,)).fetchone() is not None


def add(study_id, sources):
    with closing(connect()) as conn, conn:
        if not conn.execute("SELECT 1 FROM studies WHERE id = ?", (study_id,)).fetchone():
            raise ValueError("Study not found.")
        conn.executemany(
            "INSERT OR IGNORE INTO study_samples (study_id, filename, sheet, trough) VALUES (?, ?, ?, ?)",
            [(study_id, s["filename"], s["sheet"], s["trough"]) for s in sources],
        )


def remove(study_id, source):
    with closing(connect()) as conn, conn:
        conn.execute("DELETE FROM study_samples WHERE study_id = ? AND filename = ? AND sheet = ? AND trough = ?",
                     (study_id, source["filename"], source["sheet"], source["trough"]))


def has_file(filename):
    if not DB_PATH.exists():
        return False
    with closing(connect()) as conn:
        return conn.execute("SELECT 1 FROM study_samples WHERE filename = ? LIMIT 1", (filename,)).fetchone() is not None


def rename_file(old, new):
    if not DB_PATH.exists() or old == new:
        return
    with closing(connect()) as conn, conn:
        conn.execute("UPDATE study_samples SET filename = ? WHERE filename = ?", (new, old))
