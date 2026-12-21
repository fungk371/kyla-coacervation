# Phase Diagram Database System

## Coacervation App on BeautyFast

The current coacervation application is `coacervation_app.py`, served locally at
`http://localhost:5001`. BeautyFast starts `coacervation_app:app` on port 5000.
Its approved catalog tags are All Beauty and Beauty Revealed.

The standalone local app (`python app.py`, port 5003) lets you search analysis
experiments by name, ID, polymer, surfactant, or co-surfactant. Select an
experiment and choose **Rename selected experiment** to update its shared
display name. The experiment ID and measurements stay unchanged; the new name
also appears in the coacervation app when it uses the same database.

For repeat measurements, open **Replicate runs** below the four workflow steps
in **Manage data** on port 5001 or in **Data Ingestion** on port 5003. It supports repeat measurements of the same
two-sample %T plate. Select an existing original, confirm the two sample names
and their trough order, and upload each new .txt file with its read mode. Existing
sample details are copied without overwriting the original, and each upload has
its own measurements and well exclusions. The optional graph compares runs only
at a read time present in every included run and both troughs; it never
substitutes a nearby time. Untimed endpoints are assigned 0 minutes only when
Fast is explicitly selected. Removing a replicate from a group keeps its raw
file and copied sample details as a standalone plate. These measurement repeats
are not independent batches, and they use the shared %T plate files rather than
the standalone phase-diagram experiment database.

In **Manage data → Organize Samples → Remove artifact wells**, search by file name, sample name, or
replicate group. The list refreshes when the section opens or the browser
regains focus; use **Refresh file list** to find newly uploaded files on demand.
Selecting a file does not change the raw data; save any well exclusions before
switching files.

In **Manage data → Experimental studies**, create a study with an objective
and optional notes, then search for and add existing samples. A study can also
be linked to a Nexus worksheet ID (for example `WS-20261208-02357`); **Check in
Nexus** looks it up, but the link can be saved even before Nexus has results for
a new worksheet. **Report for the Nexus worksheet
conclusions** (in Manage data, or in Analyze once a study is chosen) builds a
Word report, an Excel data sheet, or a PDF (converted with Microsoft Word, so
Windows with Word only). Samples are grouped by polymer, with one %T plot and
table per polymer, an AUC chart, data-only observations, and a blank
Conclusions section to complete before uploading to the worksheet. The read
time defaults to 3 minutes (the nearest available read per sample is used).
Imported `processed_curve_*.csv` files contain one processed sample each, not
raw plate data. Their point numbers are dilution positions, not original well
IDs, so well exclusions are unavailable. Check sample descriptions and study
notes for source limitations before interpreting them.
A sample may be in multiple studies. To add new runs during upload, choose the study in Step 2
and upload the raw files and input sheets in their separate fields. Matching
uses unambiguous date/run identifiers or matching filenames; unmatched sheets
are reported for review. In **Analyze**, choose a study under **Search within**
to restrict the sample search to that study's samples. With a study chosen, an
empty search lists every sample in it, and **+ add all shown** adds them (or
the filtered subset) to the comparison. Choose **All samples** to search
everything again. Removing a
sample or deleting a study does not delete the underlying data. File renames
preserve study membership, and a member file cannot be deleted or overwritten
until its study memberships are removed.

In **Manage data → Sample titles & descriptions**, search by title, original
name, description, or filename, select the file, sheet, and trough, and save
an optional short title and full description. Existing names and formulation
fields are not overwritten. Use **Refresh samples** after uploading files.
Descriptions are searchable in Analyze and can be included in the comparison
table and CSV using **Include sample descriptions**. These details belong to a
specific file, sheet and trough; new replicates receive a copy. Renaming a file
preserves its details, and files with saved details cannot be overwritten.

In **Manage data**, below the four workflow steps, use **Viscosity measurements**
to search for a file and trough and
record one or more cP values, optionally including date, temperature, method
and notes. Measurements belong to that specific file, sheet and trough, not
automatically to other replicate runs. Pending measurements without a matching
%T run are listed in the same section; select the correct sample and use
**Link** when its run is available. Pending values do not appear in Analyze
until linked. In **Analyze**, use the arrows beside
selected samples to set their order, then click **Analyze** to update the plot
and table. The comparison table includes the lowest retained measured %T and
its dilution, estimated onset, and AUC. The onset uses the fitted curve, or
measured points if fitting fails; it is not a phase boundary. Select **Include
viscosity measurements in the comparison table** to show all saved values for
each run, rounded to whole cP; samples with no value are marked not recorded.
Original values and dates remain available in Manage data. The
CSV download includes the displayed columns. Delete individual measurements in Manage data. A plate
with saved viscosity measurements cannot be deleted or overwritten until those
measurements are removed; renaming the plate preserves them.

For an untimed SoftMax raw-absorbance endpoint plate, select **Fast (0 min
only)** in Manage data only when 0 minutes is appropriate. Analyze converts
absorbance to % transmission and labels the single read as 0 minutes; the
original upload is not modified.

The deployment uses one Gunicorn worker and a writable `/tmp/coacervation`
directory. JSON stores, both SQLite databases, raw plate uploads, Lasentec files,
and microscopy images are restored from the app's private Azure container before
requests and saved before responses finish. An Azure lease serializes requests
across deployments. Storage failures return HTTP 503 instead of reporting a
successful save. Exports are temporary and can be regenerated. Local runs keep
using their existing files beside the source code.

Provision storage with `bf storage create --json` after the first deployment has
created `beautyfast.yaml`. Then migrate the existing local files once:

```powershell
python -c "from coacervation_storage import prepare_runtime, seed_storage; prepare_runtime(); seed_storage()"
```

Migration never overwrites existing cloud files. Keep `.env`, databases, uploads,
and JSON state out of Git. BeautyFast provides its storage credentials directly;
other nonempty `.env` settings are supplied by `bf deploy --json` as secrets.
The existing Azure SAS data connection remains separate from private app storage.
Databricks host and warehouse are set in the build config; authentication uses
the signed-in user's forwarded token when available, otherwise the `.env` token.

## Closing out an experimental set

In **Manage data → %T → Step 4**, **Close out an experimental set** downloads one zip for a set
(admin only): the Word %T report with plots, an Excel workbook (summary, samples, results,
curves, every raw %T read, plots) and the plot PNGs. Tick Lasentec, ILS, PTL or lather to add an
"All tests by Batch ID" sheet to the workbook. Attach the files to the Nexus worksheet after
completing the conclusions section of the report.

## Reports

### Rhamnolipid Water-Hardness Study (March 2026)

**[View the compiled PDF](Reports/rhamnolipid_hardness_report/main.pdf)**

This report characterises the effect of water hardness (0 gpg soft water vs. 7 gpg hard water) on coacervation and precipitation between rhamnolipid and five conditioning polymers (AMT/PQ-76, DADMAC/PQ-6, Excel Guar, JR-30M, KG-30M) and a no-polymer baseline. It includes transmission contour maps, dilution curves, kinetic profiles, a hardness-effect summary, and a data quality section discussing liquid-handling artifacts.

**To read the report:** Click the PDF link above — GitHub will render it in the browser.

**To edit the report text:**
1. Clone this repo and open it in VS Code (`Git: Clone` → paste the repo URL)
2. Edit `Reports/rhamnolipid_hardness_report/main.tex`
3. Recompile: open a terminal in that folder and run:
   ```
   pdflatex main.tex && biber main && pdflatex main.tex && pdflatex main.tex
   ```
   (requires [MiKTeX](https://miktex.org/download) installed)
4. Commit and push your changes

**To regenerate all figures and tables** from the database (requires Python + repo dependencies):
```
python Reports/build_rhamnolipid_hardness_report.py
```
This regenerates all figures, tables, and `main.tex` from the database, then attempts to compile the PDF.

---

### Single-Surfactant Phase Diagrams at 7 gpg (March 2026)

**[View the compiled PDF](Reports/single_surfactant_7gpg_report/main.pdf)**

This report characterises coacervation behaviour across 15 surfactant–polymer systems at 7 gpg hard water (Rhamnolipid, SCG, SLESS, SLS × DADMAC, AMT, KG30M, Excel + no-polymer control). It includes transmission contour maps, representative kinetics, and coacervation ranking tables.

**To read the report:** Click the PDF link above — GitHub will render it in the browser.

**To edit the report text:**
1. Clone this repo and open it in VS Code (`Git: Clone` → paste the repo URL)
2. Edit `Reports/single_surfactant_7gpg_report/main.tex`
3. Recompile: open a terminal in that folder and run:
   ```
   pdflatex main.tex && biber main && pdflatex main.tex && pdflatex main.tex
   ```
   (requires [MiKTeX](https://miktex.org/download) installed)
4. Commit and push your changes

**To regenerate figures or tables** from the database (requires Python + repo dependencies):
```
python Reports/build_single_surfactant_report.py
```
This will update all figures and tables but will **not** overwrite `main.tex`.

---

Transportable code package for ingesting phase diagram experiments into a SQLite database and analysing them via a web application. Designed for scalability across multiple surfactant-polymer-cosurfactant experiments with the same data format.

## Overview

This system reads Excel-based experimental designs and transmission measurements, stores them in a structured SQLite database, and exposes analysis via a Flask web application.

## Features

- **Single flat table design**: All metadata, compositions, and measurements in one queryable table
- **Automatic name extraction**: Parses surfactant, co-surfactant, and polymer names from the Excel Description column
- **Co-surfactant support**: Tracks surfactant:co-surfactant ratio in experiment IDs and names; stores `cosurfactant_pct` per well
- **Water hardness tracking**: Automatically extracts water hardness (gpg) from filenames (e.g., `0gpg` or `7gpg`)
- **Replicate experiment support**: Automatically handles duplicate experiments with `_rep1`, `_rep2`, `_rep3` suffixes
- **Column-wise well assignment**: Preserves exact logic from working analysis code
- **UTF-16 transmission parsing**: Handles instrument output files correctly
- **Concentration calculations**: Computes final surfactant, co-surfactant, and polymer percentages from volumes and stock concentrations
- **Scalable querying**: Filter by experiment, surfactant, polymer, cosurfactant, timepoint, or water hardness

## Web Application

Start the app with:

```bash
python app.py
```

Then open `http://localhost:5000` in a browser.

### Ingest tab
Upload an Excel layout file and transmission text files to ingest a new experiment. The app auto-detects surfactant, co-surfactant, polymer, and water hardness from the file contents and names, generates a structured experiment ID, and stores all well-level data in the database.

### Query tab
Query stored experiments by surfactant/polymer/hardness and download results as CSV.

### Analysis tab
Interactive analysis of stored phase diagrams:
- **Phase diagram** — GP-interpolated transmission contour map with 75% precipitation threshold
- **Dilution curves** — %T vs. concentration at fixed surfactant:polymer ratios (inverted log x-axis, high→low concentration)
- **Kinetic analysis** — Mean plate transmission vs. time; reports t₉₅
- **Absorbance plot** — Well-level %T vs. [surfactant] at a chosen timepoint
- **3D surface plot** — Transmission surface over the full composition grid
- **Transmission vs. concentration** — 1-D concentration-response curves

### Export tab
- **Database summary** — Counts and ranges for all stored experiments
- **Filtered export** — Download a subset of the database as CSV (filter by surfactant, polymer, hardness, timepoint range)
- **ML-ready export** — Pivot-formatted dataset with equilibrium metrics (precipitate fraction, AUC, t₉₅, coacervation strength) suitable for downstream modelling

## Installation

```bash
pip install -r requirements.txt
```

## Replicate Experiments

When ingesting replicate experiments (same surfactant, polymer, water hardness, and date), the system automatically detects duplicates and assigns unique IDs:

- **First experiment**: `exp_20260212_rl_excel_7gpg` → "Rhamnolipid-Excel 7gpg (2026-02-12)"
- **First replicate**: `exp_20260212_rl_excel_7gpg_rep1` → "Rhamnolipid-Excel 7gpg Rep1 (2026-02-12)"
- **Second replicate**: `exp_20260212_rl_excel_7gpg_rep2` → "Rhamnolipid-Excel 7gpg Rep2 (2026-02-12)"

This allows you to store multiple replicates of the same experimental conditions without conflicts. The GUI automatically detects and numbers replicates when you select files.

## Database Schema

Single table: `measurements`

| Column | Type | Description |
|--------|------|-------------|
| id | INTEGER | Auto-increment primary key |
| experiment_id | TEXT | Unique experiment identifier |
| experiment_name | TEXT | Human-readable name |
| date_created | TEXT | ISO timestamp |
| plate | INTEGER | Plate number (1 or 2) |
| well | TEXT | Well ID (A1-H12) |
| row | TEXT | Row letter (A-H) |
| column | INTEGER | Column number (1-12) |
| surfactant_name | TEXT | Extracted from Description |
| polymer_name | TEXT | Extracted from Description |
| water_hardness_gpg | REAL | Water hardness (grains per gallon) |
| volume_SW1...ADD1 | REAL | Individual volumes (μL) |
| total_volume_uL | REAL | Total well volume |
| solution_concentrations_json | TEXT | Stock concentrations (JSON) |
| surfactant_pct | REAL | Final surfactant concentration (%) |
| polymer_pct | REAL | Final polymer concentration (%) |
| timepoint_minutes | REAL | Measurement time |
| transmission_pct | REAL | Light transmission (%) |
| excel_filename | TEXT | Source Excel file |
| transmission_filename | TEXT | Source transmission file |

**Unique constraint**: `(experiment_id, well, timepoint_minutes)`

**Indices**: 
- experiment_id
- (surfactant_name, polymer_name)
- timepoint_minutes

## Well Assignment Logic

Wells are assigned **column-wise** for 192 wells (2 plates × 96 wells):

```
Plate 1 (rows 1-96):
  A1, B1, C1, D1, E1, F1, G1, H1 (column 1)
  A2, B2, C2, D2, E2, F2, G2, H2 (column 2)
  ...
  A12, B12, C12, D12, E12, F12, G12, H12 (column 12)

Plate 2 (rows 97-192):
  A1, B1, C1, D1, E1, F1, G1, H1 (column 1)
  ...
```

This matches the instrument's dispensing order.

## Files

### Core
- `schema.py` — Database schema definition and creation
- `ingest_experiment.py` — Core ingestion and query functions (single-surfactant)
- `ingest_cosurfactant_experiment.py` — Ingestion for surfactant+co-surfactant experiments
- `app.py` — Flask web application (ingest, query, analysis, export)
- `requirements.txt` — Python dependencies

### Analysis scripts
- `phase_plotting.py` — GP interpolation and contour plotting utilities
- `cosurfactant_utils.py` — Shared utilities for co-surfactant experiment analysis
- `analyze_capb_cosurfactant.py` — Analysis of CAPB co-surfactant series
- `analyze_polymers.py` — Cross-polymer comparison analysis
- `rhamnolipid_analysis.py` — Rhamnolipid-specific analysis helpers

### Report builders
- `Reports/build_rhamnolipid_hardness_report.py` — Generates figures, tables, and `main.tex` for the rhamnolipid water-hardness report
- `Reports/build_single_surfactant_report.py` — Generates figures and tables for the 7 gpg multi-surfactant report

### Migration scripts
- `migrate_add_water_hardness.py` — Adds `water_hardness_gpg` column to databases created before that feature
- `migrate_add_cosurfactant.py` — Adds cosurfactant columns to older databases
- `migrate_add_cosurfactant_volumes.py` — Backfills cosurfactant volume columns
- `migrate_add_new_volume_columns.py` — Adds any new volume columns to existing databases

## Notes

- **Column-wise well assignment**: This is critical — do not change without verifying against instrument dispensing order.
- **UTF-16 encoding**: Transmission files must be read with UTF-16 encoding (instrument default).
- **Unique constraint**: The database prevents duplicate entries for the same well/timepoint in an experiment.
- **Missing data**: Wells without transmission data are excluded (inner join).
- **Timepoint filtering**: Quasi-equilibrium analysis typically uses t ≥ 10 minutes.

## Contact

For questions or issues with this code package, contact the original developer.

## Access control (BeautyFast)

`coacervation_access.py` checks the signed-in user (the `X-User-Email` header BeautyFast sends, the same identity
`GET /auth/user` reports) before every request.

- **Admin** (`COACERVATION_ADMINS`, default `fung.k.1@pg.com`): everything, including Manage data, uploads, deletes,
  QC and Nexus export.
- **Viewer** (`COACERVATION_VIEWERS`): read-only plotting and comparison (Analyze, Sample Lookup, Performance Library).
  Empty by default, so only admins can open the app. Set it to a comma-separated list of emails, or `*` for every
  signed-in user, under `env:` in `build-config.yaml`.
- Anyone else gets 403. `GET /api/me` returns the current email and role. Local runs on 127.0.0.1 count as admin.

## Linking %T, Lasentec, ILS, PTL and lather

Everything joins on the Nexus **Batch ID**.

- **Manage data -> ILS / PTL / Lather** (admin): import an Excel or CSV file (templates at `/perf_template?kind=ils|ptl|lather`),
  link rows to Batch IDs, and add their batches to an experimental set. Rows are stored in `perf_data_store.json`
  (`coacervation_perf.py`); re-importing a file replaces its rows. The Carbopol-style ILS workbook (Product Information +
  Wet ILS + Dry ILS sheets) is recognised automatically.
- **Experimental sets** are the existing studies. A set's batches are its %T samples plus any batches added from the
  ILS/PTL/Lather tabs (`study_batches` table in `study_sets.db`).
- **Performance Library**: ILS, PTL and Lather tabs show imported data by set; **Compare & Correlate** builds one table per set
  (`/compare_table`), a Spearman heatmap between any two groups of measurements (`/compare_correlate`) and a scatter
  (`/compare_scatter`). Modes: as measured, change vs the 0% control, or within polymer.
- %T samples whose name or description contains `HG` or `hexylene` (spiked samples) are only used in a set that lists them
  explicitly, and are never joined to ILS / PTL / lather, which were measured on the unspiked formulas.
- The six tRL polymers (batch IDs B-20260728-01467 ... B-20260731-01931) have ILS and blender-lather data from the
  "Cationic Polymer Exploration" deck; import `tRL_six_polymer_ILS.xlsx` and `tRL_six_polymer_lather.xlsx` to load them.
