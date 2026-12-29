"""Study conclusions report: Word, Excel and PDF built from a study's samples.

Samples are grouped by polymer so conditions are compared within each polymer.
Observations are generated from the data only; the conclusions are left blank.
"""

from __future__ import annotations

import base64
import datetime
import io
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from matplotlib.figure import Figure
from matplotlib.patches import Patch

AUC_WINDOW = (1, 20)
CONTROL_GROUP = "Controls and references (no polymer)"


def _key(text):
    return re.sub(r"[^a-z0-9]+", "", str(text or "").lower())


def _whole(values):
    return "; ".join(f"{round(float(v['value_cp'])):,}" for v in values) if values else "Not recorded"


def _png(figure):
    buffer = io.BytesIO()
    figure.savefig(buffer, format="png", dpi=150, bbox_inches="tight")
    return buffer.getvalue()


def collect(plate, study, timepoint):
    """Gather sample details, viscosity, per-polymer analysis and observations."""
    props = plate.load_properties()
    library = {(r["file"], r.get("sheet") or "", int(r["trough"])): r
               for r in plate._build_library(timepoint, None, props, include_incomplete=True)}
    sources = [{"filename": m["filename"], "sheet": m["sheet"] or "", "trough": int(m["trough"])}
               for m in study["members"]]
    viscosity = plate.cvis.measurements(sources)
    samples = []
    for source, records in zip(sources, viscosity):
        row = library.get((source["filename"], source["sheet"], source["trough"]))
        sample = {**source, "viscosity": records, "has_data": row is not None}
        if row is None:
            sample.update(title=f"{Path(source['filename']).stem} T{source['trough']}", description="",
                          batch_id="", chassis="", polymer="", concentration="", original_name="")
        else:
            sample.update(
                title=row.get("custom_title") or plate.sample_display_name(row),
                description=row.get("sample_description", ""), batch_id=row.get("sample_key", ""),
                chassis=row.get("chassis", ""), polymer=row.get("polymer", ""),
                concentration=row.get("concentration", ""), original_name=row.get("original_sample_name", ""))
        samples.append(sample)

    groups = {}
    for sample in samples:
        name = (sample["polymer"] or "").strip() or CONTROL_GROUP
        group = groups.setdefault(_key(name), {"name": name, "samples": []})
        group["samples"].append(sample)
    ordered = sorted(groups.values(), key=lambda g: g["name"] == CONTROL_GROUP)
    for group in ordered:
        analyse(plate, group, timepoint)
    generated = datetime.date.today().isoformat()
    return {"study": study, "timepoint": timepoint, "samples": samples, "groups": ordered,
            "generated": generated, "settings": settings_rows(samples, timepoint, generated),
            "overall": overall_observations(ordered),
            "auc_chart": auc_chart(ordered)}


def app_version():
    """Short git hash of the running code, or 'unversioned' when git is not available."""
    try:
        done = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=Path(__file__).resolve().parent,
                              capture_output=True, text=True, timeout=5)
        return done.stdout.strip() if done.returncode == 0 and done.stdout.strip() else "unversioned"
    except Exception:  # noqa: BLE001
        return "unversioned"


def settings_rows(samples, timepoint, generated):
    """The settings that produced this report, so the numbers can be reproduced later."""
    plates = {s["filename"] for s in samples}
    return [
        ("Report date", generated),
        ("%T read time (min)", f"{timepoint:g} (nearest available read per sample)"),
        ("AUC mode / window", f"Consumer window, dilution 1:{AUC_WINDOW[0]} to 1:{AUC_WINDOW[1]}, fitted curve (spline)"),
        ("Clear / turbid thresholds", "None used in this report"),
        ("App version", app_version()),
        ("Dataset size", f"{len(samples)} samples from {len(plates)} plates"),
    ]


def analyse(plate, group, timepoint):
    usable = [s for s in group["samples"] if s["has_data"]]
    group.update(image=None, rows=[], flags=[], skipped=[], error="")
    if not usable:
        group["error"] = "No usable %T data for the samples in this group."
        group["observations"] = [group["error"]]
        return
    body = {"sources": [{"filename": s["filename"], "sheet": s["sheet"], "trough": s["trough"], "name": s["title"]}
                        for s in usable],
            "mode": "single", "timepoint": timepoint, "view": "pct", "kind": "spline",
            "auc_dil_1": AUC_WINDOW[0], "auc_dil_2": AUC_WINDOW[1],
            "title": f"{group['name']} - %T dilution profile"}
    with plate.app.test_request_context("/analyze", method="POST", json=body):
        payload = json.loads(plate.analyze().get_data())
    if not payload.get("ok"):
        group["error"] = payload.get("error", "Analysis failed.")
        group["observations"] = [group["error"]]
        return
    group["image"] = base64.b64decode(payload["image"])
    group["flags"] = [f["label"] for f in payload.get("flags", [])]
    group["skipped"] = payload.get("skipped_sources", [])
    for result in payload["results"]:
        sample = usable[result["source_index"]]
        group["rows"].append({**result, "sample": sample, "title": sample["title"],
                              "points": curve_points(plate, sample, result["read_time"])})
    group["observations"] = observations(group)


def curve_points(plate, sample, read_time):
    frame = plate.parse_and_annotate(plate.resolve_file(sample["filename"]), sample["sheet"] or None)
    subset = frame[frame["trough"] == sample["trough"]].dropna(subset=["formula_fraction"])
    times = subset["timepoint_minutes"].unique()
    nearest = min(times, key=lambda t: abs(t - read_time))
    current = subset[subset["timepoint_minutes"] == nearest].sort_values("formula_fraction", ascending=False)
    return [(str(r.well), round(float(plate.dilution_ratio(r.formula_fraction)), 3),
             round(float(r.transmission_pct), 3)) for r in current.itertuples()]


def observations(group):
    rows = [r for r in group["rows"] if r.get("min_pct") is not None]
    notes = []
    if len(group["samples"]) == 1:
        notes.append("Only one sample is in this group, so there is no within-polymer comparison.")
    if len(rows) > 1:
        low, high = min(rows, key=lambda r: r["min_pct"]), max(rows, key=lambda r: r["min_pct"])
        notes.append(f"Lowest measured %T: {low['title']} ({low['min_pct']:g}% at 1:{low['min_dilution']:g}).")
        notes.append(f"Highest minimum %T: {high['title']} ({high['min_pct']:g}% at 1:{high['min_dilution']:g}).")
        big, small = max(rows, key=lambda r: r["auc"]), min(rows, key=lambda r: r["auc"])
        notes.append(f"Largest AUC (1:{AUC_WINDOW[0]} to 1:{AUC_WINDOW[1]}): {big['title']} ({big['auc']:g}); "
                     f"smallest: {small['title']} ({small['auc']:g}).")
    elif rows:
        r = rows[0]
        notes.append(f"{r['title']}: minimum %T {r['min_pct']:g}% at 1:{r['min_dilution']:g}, AUC {r['auc']:g}.")
    recorded = [(s, max(float(v["value_cp"]) for v in s["viscosity"])) for s in group["samples"] if s["viscosity"]]
    if recorded:
        top = max(recorded, key=lambda item: item[1])
        notes.append(f"Viscosity is recorded for {len(recorded)} of {len(group['samples'])} samples; "
                     f"the highest recorded value is {round(top[1]):,} cP ({top[0]['title']}).")
    else:
        notes.append("No viscosity is recorded for this group.")
    if group["flags"]:
        notes.append("Curves flagged as noisy (interpret with caution): " + "; ".join(group["flags"]) + ".")
    if group["skipped"]:
        notes.append("No %T data for: " + "; ".join(group["skipped"]) + ".")
    return notes


def overall_observations(groups):
    rows = [r for g in groups for r in g["rows"] if r.get("min_pct") is not None]
    total = sum(len(g["samples"]) for g in groups)
    notes = [f"{len(rows)} of {total} samples have usable %T data at the selected read time."]
    if rows:
        low = min(rows, key=lambda r: r["min_pct"])
        notes.append(f"Lowest measured %T across the study: {low['title']} ({low['min_pct']:g}% at 1:{low['min_dilution']:g}).")
    notes.append("Lower %T means more turbidity. This can reflect coacervate formation, but it is not by itself "
                 "proof of deposition. These observations describe the data only; conclusions are for the study team.")
    return notes


def auc_chart(groups):
    rows = [(g["name"], r) for g in groups for r in g["rows"]]
    if not rows:
        return None
    figure = Figure(figsize=(8, max(2.5, 0.38 * len(rows) + 1)))
    axes = figure.subplots()
    palette = ["#1F4E78", "#C00000", "#2E7D32", "#7B1FA2", "#E67E22", "#00838F", "#8D99AE"]
    names = list(dict.fromkeys(name for name, _ in rows))
    colors = [palette[names.index(name) % len(palette)] for name, _ in rows]
    labels = [r["title"][:48] for _, r in rows]
    axes.barh(range(len(rows)), [r["auc"] for _, r in rows], color=colors)
    axes.set_yticks(range(len(rows)), labels, fontsize=7)
    axes.invert_yaxis()
    axes.set_xlabel(f"AUC, consumer window 1:{AUC_WINDOW[0]} to 1:{AUC_WINDOW[1]}")
    axes.set_title("AUC by sample (colored by polymer)", fontsize=10)
    handles = [Patch(color=palette[i % len(palette)], label=n) for i, n in enumerate(names)]
    axes.legend(handles=handles, fontsize=7, loc="lower right")
    return _png(figure)


def _table_rows(data):
    for group in data["groups"]:
        for row in group["rows"]:
            yield group, row


def build_docx(data):
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.shared import Inches, Pt

    study = data["study"]
    doc = Document()
    section = doc.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width, section.page_height = section.page_height, section.page_width
    for side in ("left_margin", "right_margin", "top_margin", "bottom_margin"):
        setattr(section, side, Inches(0.7))
    doc.styles["Normal"].font.size = Pt(10)

    def table(headers, rows, widths=None):
        t = doc.add_table(rows=1, cols=len(headers))
        t.style = "Table Grid"
        for cell, text in zip(t.rows[0].cells, headers):
            cell.text = ""
            cell.paragraphs[0].add_run(str(text)).bold = True
        for values in rows:
            cells = t.add_row().cells
            for cell, text in zip(cells, values):
                cell.text = str(text)
        if widths:
            for row in t.rows:
                for cell, width in zip(row.cells, widths):
                    cell.width = Inches(width)
        return t

    doc.add_heading("Coacervation %T Study Report", 0)
    doc.add_heading(study["title"], 1)
    table(["Item", "Detail"], [
        ("Nexus worksheet", study.get("worksheet_id") or "Not linked"),
        ("Objective", study.get("objective") or ""),
        ("Report date", data["generated"]),
        ("%T read time used", f"{data['timepoint']:g} min (nearest available read per sample)"),
        ("Samples", len(data["samples"])),
    ], [2.0, 7.5])

    doc.add_heading("Analysis settings", 1)
    table(["Setting", "Value"], data["settings"], [2.0, 7.5])

    if study.get("notes"):
        doc.add_heading("Experimental design and notes", 1)
        for line in study["notes"].splitlines():
            text = line.strip()
            if not text:
                continue
            if text.startswith("- "):
                doc.add_paragraph(text[2:], style="List Bullet")
            elif re.fullmatch(r"[A-Z][A-Z0-9 /().,%-]{3,60}", text):
                doc.add_paragraph().add_run(text).bold = True
            else:
                doc.add_paragraph(text)

    doc.add_heading("Samples", 1)
    table(["Sample", "Description", "Batch ID", "Polymer", "Viscosity (cP)"],
          [(s["title"], s["description"] or s["original_name"], s["batch_id"], s["polymer"],
            _whole(s["viscosity"])) for s in data["samples"]],
          [2.0, 4.2, 1.4, 1.1, 1.0])

    doc.add_heading("Results by polymer", 1)
    for group in data["groups"]:
        doc.add_heading(group["name"], 2)
        if group["image"]:
            doc.add_picture(io.BytesIO(group["image"]), width=Inches(8.5))
        if group["rows"]:
            table(["Sample", "Read time (min)", "Min measured %T", "Dilution at min", "Est. onset", "AUC",
                   "Viscosity (cP)"],
                  [(r["title"], f"{r['read_time']:g}", f"{r['min_pct']:g}" if r["min_pct"] is not None else "n/a",
                    f"1:{r['min_dilution']:g}" if r["min_dilution"] is not None else "n/a",
                    f"1:{r['onset_dilution']}" if r["onset_dilution"] is not None else "n/a",
                    f"{r['auc']:g}", _whole(r["sample"]["viscosity"])) for r in group["rows"]],
                  [3.0, 0.9, 1.1, 1.1, 0.9, 0.8, 1.2])
        doc.add_paragraph().add_run("Observations (data only)").bold = True
        for note in group["observations"]:
            doc.add_paragraph(note, style="List Bullet")

    if data["auc_chart"]:
        doc.add_heading("AUC comparison", 1)
        doc.add_picture(io.BytesIO(data["auc_chart"]), width=Inches(7.5))
    doc.add_heading("Overall observations (data only)", 1)
    for note in data["overall"]:
        doc.add_paragraph(note, style="List Bullet")

    doc.add_heading("Conclusions", 1)
    doc.add_paragraph("[Complete before uploading to the Nexus worksheet.]")
    for prompt in ("Conclusions:", "Recommendations / next steps:", "Prepared by / date:"):
        doc.add_paragraph().add_run(prompt).bold = True
        doc.add_paragraph("")

    doc.add_heading("Methods and notes", 1)
    for note in (
            "%T dilution profiles are shown at the selected read time. Minimum %T is the lowest value after well "
            "exclusions; estimated onset comes from the fitted curve, not a phase boundary.",
            f"AUC uses the consumer window 1:{AUC_WINDOW[0]} to 1:{AUC_WINDOW[1]}.",
            "Viscosity values are recorded per run and shown rounded to whole cP; multiple measurements are separated "
            "by semicolons. Unlinked pending measurements are not included."):
        doc.add_paragraph(note, style="List Bullet")

    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def build_xlsx(data, extras=None):
    from openpyxl import Workbook
    from openpyxl.drawing.image import Image
    from openpyxl.styles import Alignment, Font

    study = data["study"]
    wb = Workbook()
    summary = wb.active
    summary.title = "Summary"
    for row in (("Study", study["title"]), ("Nexus worksheet", study.get("worksheet_id") or "Not linked"),
                ("Objective", study.get("objective") or ""), ("Report date", data["generated"]),
                ("%T read time used (min)", data["timepoint"]), ("Notes", study.get("notes") or "")):
        summary.append(row)
    for cell in summary["A"]:
        cell.font = Font(bold=True)
    summary.column_dimensions["A"].width = 26
    summary.column_dimensions["B"].width = 110
    for cell in summary["B"]:
        cell.alignment = Alignment(wrap_text=True, vertical="top")

    settings = wb.create_sheet("Settings")
    settings.append(["Setting", "Value"])
    for row in data["settings"]:
        settings.append(list(row))
    settings.column_dimensions["A"].width = 28
    settings.column_dimensions["B"].width = 80
    for cell in settings[1]:
        cell.font = Font(bold=True)

    sheet = wb.create_sheet("Samples")
    sheet.append(["Sample", "Description", "Original name", "Batch ID", "Chassis", "Polymer", "Concentration",
                  "Viscosity (cP)", "File", "Sheet", "Trough"])
    for s in data["samples"]:
        sheet.append([s["title"], s["description"], s["original_name"], s["batch_id"], s["chassis"], s["polymer"],
                      s["concentration"], _whole(s["viscosity"]), s["filename"], s["sheet"], s["trough"]])

    results = wb.create_sheet("Results")
    results.append(["Polymer group", "Sample", "Read time (min)", "Min measured %T", "Dilution at min (1:X)",
                    "Est. onset (1:X)", f"AUC 1:{AUC_WINDOW[0]}-1:{AUC_WINDOW[1]}", "Total AUC", "Viscosity (cP)"])
    for group, r in _table_rows(data):
        results.append([group["name"], r["title"], r["read_time"], r["min_pct"], r["min_dilution"],
                        r["onset_dilution"], r["auc"], r.get("total_auc"), _whole(r["sample"]["viscosity"])])

    notes = wb.create_sheet("Observations")
    notes.append(["Group", "Observation (data only)"])
    for group in data["groups"]:
        for note in group["observations"]:
            notes.append([group["name"], note])
    for note in data["overall"]:
        notes.append(["Overall", note])
    notes.append(["Conclusions", "[Complete before uploading to the Nexus worksheet.]"])

    curves = wb.create_sheet("Curves")
    curves.append(["Sample", "Well", "Dilution (1:X)", "%T", "Read time (min)"])
    for _, r in _table_rows(data):
        for point in r.get("points", []):
            curves.append([r["title"], *point, r["read_time"]])

    plots = wb.create_sheet("Plots")
    row = 1
    for group in data["groups"]:
        if not group["image"]:
            continue
        plots.cell(row=row, column=1, value=group["name"]).font = Font(bold=True)
        image = Image(io.BytesIO(group["image"]))
        image.width, image.height = image.width * 0.45, image.height * 0.45
        plots.add_image(image, f"A{row + 1}")
        row += int(image.height / 20) + 4
    if data["auc_chart"]:
        plots.cell(row=row, column=1, value="AUC by sample").font = Font(bold=True)
        image = Image(io.BytesIO(data["auc_chart"]))
        image.width, image.height = image.width * 0.5, image.height * 0.5
        plots.add_image(image, f"A{row + 1}")

    for ws in wb.worksheets[2:6]:
        for cell in ws[1]:
            cell.font = Font(bold=True)
        for column in ws.columns:
            ws.column_dimensions[column[0].column_letter].width = min(
                60, max(10, max(len(str(c.value or "")) for c in column[:60]) + 2))
    for extra in extras or []:
        ws = wb.create_sheet(extra["title"][:31])
        ws.append(extra["header"])
        for values in extra["rows"]:
            ws.append(values)
        for cell in ws[1]:
            cell.font = Font(bold=True)
        ws.freeze_panes = "A2"
        for column in ws.columns:
            ws.column_dimensions[column[0].column_letter].width = min(
                40, max(10, max(len(str(c.value if c.value is not None else "")) for c in column[:60]) + 2))
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


TEST_GROUPS = ("Lasentec", "ILS", "PTL", "Lather")


def raw_reads(plate, data):
    """Every well and every read for each sample: the raw %T data behind the curves."""
    rows = []
    for sample in data["samples"]:
        if not sample["has_data"]:
            continue
        frame = plate.parse_and_annotate(plate.resolve_file(sample["filename"]), sample["sheet"] or None)
        subset = frame[frame["trough"] == sample["trough"]].dropna(subset=["formula_fraction"])
        if "dilution_index" in subset.columns:
            subset = subset.sort_values(["timepoint_minutes", "dilution_index"])
        else:  # processed curves (for example Dow CSVs) have no well plate: order by dilution instead
            subset = subset.sort_values(["timepoint_minutes", "formula_fraction"], ascending=[True, False])
        for r in subset.itertuples():
            rows.append([sample["title"], sample["batch_id"], sample["filename"], int(sample["trough"]), str(r.well),
                         round(float(plate.dilution_ratio(r.formula_fraction)), 3),
                         float(r.timepoint_minutes), round(float(r.transmission_pct), 3)])
    return rows


def tests_sheet(plate, study, tests):
    """One row per Batch ID with the %T descriptors and the chosen tests joined by Batch ID."""
    compare = plate._compare_data({"set_id": study["id"]})
    columns = [c for g in ("%T", *tests) for c in compare["groups"].get(g, [])]
    header = ["Batch ID", "Sample", "Polymer", "C980 (%)", "%T samples", *[f"n {g}" for g in tests], *columns]
    counts = {"Lasentec": "n_las", "ILS": "n_ils", "PTL": "n_ptl", "Lather": "n_lather"}
    rows = []
    for r in compare["rows"]:
        rows.append([r["batch_id"], r["name"], r.get("polymer") or "", r.get("c980_pct"), r.get("n_pct"),
                     *[r.get(counts[g]) for g in tests], *[r.get(c) for c in columns]])
    return {"title": "All tests by Batch ID", "header": header, "rows": rows}


def build_package(plate, study, timepoint, options):
    """Zip for closing out an experimental set: Word report, Excel data + analysis, plots and a README."""
    import zipfile

    data = collect(plate, study, timepoint)
    tests = [g for g in TEST_GROUPS if options.get(g.lower())]
    want_xlsx = options.get("xlsx", True) or bool(tests)
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", study.get("worksheet_id") or study["title"])[:60].strip("_") or "study"
    files = {}
    if options.get("docx", True):
        files[f"{stem}_percentT_report.docx"] = build_docx(data)
    if want_xlsx:
        extras = [{"title": "Raw %T (all reads)",
                   "header": ["Sample", "Batch ID", "File", "Trough", "Well", "Dilution (1:X)", "Read time (min)", "%T"],
                   "rows": raw_reads(plate, data)}]
        if tests:
            extras.append(tests_sheet(plate, study, tests))
        files[f"{stem}_data_and_analysis.xlsx"] = build_xlsx(data, extras)
    if options.get("plots", True):
        for group in data["groups"]:
            if group["image"]:
                label = re.sub(r"[^A-Za-z0-9]+", "_", group["name"]).strip("_")[:40] or "group"
                files[f"plots/{label}_percentT_profile.png"] = group["image"]
        if data["auc_chart"]:
            files["plots/AUC_by_sample.png"] = data["auc_chart"]
    contents = "\n".join(f"- {name}" for name in files)
    readme = (f"Coacervation close-out package\nStudy: {study['title']}\n"
              f"Nexus worksheet: {study.get('worksheet_id') or 'not linked'}\nCreated: {data['generated']}\n"
              f"%T read time used for plots and AUC: {timepoint:g} min\n"
              + "".join(f"{k}: {v}\n" for k, v in data["settings"] if k not in ("Report date", "%T read time (min)"))
              + f"Other tests included: {', '.join(tests) if tests else 'none'}\n\nContents:\n{contents}\n\n"
              "Raw %T sheet lists every well and every read; well exclusions set in the site are applied.\n"
              "Complete the conclusions section of the Word report before attaching to the Nexus worksheet.\n")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("README.txt", readme)
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue(), stem


def docx_to_pdf(docx_bytes):
    """Convert with Microsoft Word (Windows only)."""
    if not sys.platform.startswith("win"):
        raise RuntimeError("PDF export needs Microsoft Word on Windows. Download the Word file and save it as PDF.")
    with tempfile.TemporaryDirectory() as folder:
        source, target = Path(folder) / "report.docx", Path(folder) / "report.pdf"
        source.write_bytes(docx_bytes)
        script = ("$ErrorActionPreference='Stop';$w=$null;try{$w=New-Object -ComObject Word.Application;"
                  "$w.Visible=$false;$w.DisplayAlerts=0;"
                  f"$d=$w.Documents.Open('{source}',$false,$true);$d.SaveAs([ref]'{target}',[ref]17);"
                  "$d.Close($false)}finally{if($w){$w.Quit()}}")
        try:
            done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                                  capture_output=True, text=True, timeout=180)
        except subprocess.TimeoutExpired as error:
            raise RuntimeError("Word took too long to create the PDF.") from error
        if done.returncode or not target.exists():
            raise RuntimeError("Could not create the PDF with Word. Download the Word file and save it as PDF. "
                               + (done.stderr or "").strip()[:300])
        return target.read_bytes()
