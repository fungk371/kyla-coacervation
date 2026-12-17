"""Manual per-well exclusions (artifact wells), shared by the web app and the analysis scripts.

Stored in well_exclusions.json next to this file as {"<file>|<sheet>": {"1": ["A1", ...], "2": [...]}}.
A well listed here is dropped at every timepoint for that file.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

STORE = Path(__file__).with_name("well_exclusions.json")
ROWS = {1: "ABCD", 2: "EFGH"}


def _load() -> dict:
    if STORE.exists():
        try:
            return json.loads(STORE.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return {}
    return {}


def key(filename, sheet=None) -> str:
    name = Path(str(filename)).name
    return f"{name}|{sheet}" if sheet else name


def get(filename, sheet=None) -> dict[int, set[str]]:
    rec = _load().get(key(filename, sheet), {})
    return {int(t): set(w) for t, w in rec.items() if w}


def has_manual(filename, sheet=None) -> bool:
    return bool(get(filename, sheet))


def set_wells(filename, sheet, trough: int, wells) -> None:
    store = _load()
    k = key(filename, sheet)
    rec = store.get(k, {})
    rec[str(int(trough))] = sorted(set(wells), key=lambda w: (w[0], int(w[1:])))
    rec = {t: w for t, w in rec.items() if w}
    if rec:
        store[k] = rec
    else:
        store.pop(k, None)
    STORE.write_text(json.dumps(store, indent=2), encoding="utf-8")


def drop(df, filename, sheet=None):
    """Return df without the excluded wells (all timepoints). df needs 'trough' and 'well' columns."""
    ex = get(filename, sheet)
    if not ex:
        return df
    bad = np.zeros(len(df), bool)
    for t, wells in ex.items():
        bad |= ((df["trough"] == t) & df["well"].isin(wells)).to_numpy()
    return df.loc[~bad].copy()


def mask48(filename, trough: int, sheet=None) -> np.ndarray:
    """Bool array over the 48 wells of a trough in plate order (True = excluded by hand)."""
    wells = get(filename, sheet).get(int(trough), set())
    order = [f"{r}{c}" for r in ROWS[int(trough)] for c in range(1, 13)]
    return np.array([w in wells for w in order])
