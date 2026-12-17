import io

import pytest

import app as phase_app
import coacervation_app as plate_app
import coacervation_replicates as replicates
import coacervation_viscosity as viscosity
import coacervation_studies as studies
import well_exclusions


def kinetic(minutes=0):
    wells = [f"{row}{col}" for row in "ABCDEFGH" for col in range(1, 13)]
    return ("\t".join(["Time", "Temperature(C)", *wells]) + "\n"
            + "\t".join([f"00:{minutes:02}:00", "37", *(["90"] * 96)]) + "\n").encode()


def endpoint():
    lines = [
        "##BLOCKS= 1",
        "Plate:\tPlate1\t1.3\tPlateFormat\tEndpoint\tAbsorbance\tRaw",
        "\tTemperature(°C)\t" + "\t".join(str(i) for i in range(1, 13)),
    ]
    for row in range(8):
        prefix = "\t37\t" if row == 0 else "\t\t"
        lines.append(prefix + "\t".join(str(0.1 + (row * 12 + col) / 1000) for col in range(12)))
    return "\n".join(lines + ["", "~End"]).encode("utf-16")


@pytest.fixture
def clients(tmp_path, monkeypatch):
    raw = tmp_path / "raw_data"
    raw.mkdir()
    (raw / "original.txt").write_bytes(kinetic())
    monkeypatch.setattr(plate_app, "RAW_DIR", raw)
    monkeypatch.setattr(plate_app, "INTAKE_STORE", tmp_path / "intake.json")
    monkeypatch.setattr(plate_app, "DETAILS_STORE", tmp_path / "details.json")
    monkeypatch.setattr(plate_app, "NAMES_STORE", tmp_path / "names.json")
    monkeypatch.setattr(plate_app, "SAMPLE_METADATA_STORE", tmp_path / "sample_metadata.json")
    monkeypatch.setattr(plate_app, "PLATE_MODE_STORE", tmp_path / "modes.json")
    monkeypatch.setattr(replicates, "DB_PATH", tmp_path / "replicates.db")
    monkeypatch.setattr(viscosity, "DB_PATH", tmp_path / "viscosity.db")
    monkeypatch.setattr(studies, "DB_PATH", tmp_path / "studies.db")
    monkeypatch.setattr(well_exclusions, "STORE", tmp_path / "exclusions.json")
    plate_app.save_intake_store({"original": {
        "1": {"name": "3196", "batch_id": "batch-1", "chassis": "SLS/CAPB",
              "polymer": "3196", "concentration": "0.4%", "variable": "polymer"},
        "2": {"name": "JR30M", "batch_id": "batch-2", "chassis": "SLS/CAPB",
              "polymer": "JR30M", "concentration": "0.4%", "variable": "polymer"},
    }})
    plate_app.set_plate_timepoint_mode("original.txt", "fast")
    return plate_app.app.test_client(), phase_app.app.test_client(), raw


def create_group(client):
    response = client.post("/replicates/api/groups", json={
        "original": "original.txt", "title": "SLS/CAPB",
        "samples": {"1": "3196", "2": "JR30M"},
    })
    assert response.status_code == 200, response.get_json()
    return response.get_json()["group"]["id"]


def upload(client, group_id, contents, mode="fast"):
    return client.post(f"/replicates/api/groups/{group_id}/runs", data={
        "file": (io.BytesIO(contents), "repeat.txt"),
        "mode": mode, "date": "2026-12-08", "notes": "repeat measurement",
    })


def test_shared_group_upload_comparison_and_safe_removal(clients):
    plate, phase, raw = clients
    sources = phase.get("/replicates/api/sources").get_json()["sources"]
    assert sources[0]["names"] == {"1": "3196", "2": "JR30M"}
    group_id = create_group(plate)
    assert phase.get("/replicates/api/groups").get_json()["groups"][0]["id"] == group_id
    response = upload(phase, group_id, endpoint())
    assert response.status_code == 200, response.get_json()
    run = response.get_json()["group"]["runs"][0]
    assert run["number"] == 1
    assert (raw / run["filename"]).exists()
    files = plate.get("/clean_files").get_json()
    entry = next(item for item in files["entries"] if item["filename"] == run["filename"])
    assert entry["label"] == "SLS/CAPB - replicate 1 (2026-12-08)"
    assert entry["sample_names"] == ["3196", "JR30M"]
    assert entry["uploaded_name"] == "repeat.txt"
    assert plate_app.intake_for(run["filename"])["1"]["batch_id"] == "batch-1"
    assert plate_app.resolve_details(run["filename"], None)["2"]["polymer"] == "JR30M"
    organized = next(p for p in plate.get("/pt_plates").get_json()["plates"] if p["plate"] == run["filename"])
    assert organized["troughs"]["1"]["name"] == "3196"
    assert organized["troughs"]["2"]["name"] == "JR30M"
    assert plate_app.endpoint_timepoint(run["filename"]) == 0
    assert plate.get(f"/replicates/api/groups/{group_id}/times").get_json()["timepoints"] == [0]
    plot = phase.get(f"/replicates/api/groups/{group_id}/plot?timepoint=0").get_json()
    assert plot["ok"] and plot["image"].startswith("iVBOR")
    assert not plate.post("/pt_delete", json={"plate": run["filename"]}).get_json()["ok"]
    removed = plate.post(f"/replicates/api/groups/{group_id}/runs/{run['id']}/remove")
    assert removed.get_json()["group"]["runs"] == []
    assert (raw / run["filename"]).exists()
    entry = next(item for item in plate.get("/clean_files").get_json()["entries"]
                 if item["filename"] == run["filename"])
    assert "removed from group" in entry["label"]
    assert (raw / "original.txt").exists()
    assert plate_app.intake_for(run["filename"])["1"]["batch_id"] == "batch-1"
    assert len(plate_app.parse_and_annotate(raw / run["filename"])) == 96
    assert phase.post(f"/replicates/api/groups/{group_id}/runs/{run['id']}/remove").status_code == 400


def test_rejects_bad_upload_and_requires_explicit_fast_for_untimed_endpoint(clients):
    plate, _, raw = clients
    group_id = create_group(plate)
    response = upload(plate, group_id, endpoint(), mode="full")
    assert response.status_code == 400
    assert "Fast" in response.get_json()["error"]
    assert [p.name for p in raw.iterdir()] == ["original.txt"]
    assert plate.get("/replicates/api/groups").get_json()["groups"][0]["runs"] == []
    assert upload(plate, group_id, b"not plate data", mode="fast").status_code == 400
    assert [p.name for p in raw.iterdir()] == ["original.txt"]


def test_comparison_does_not_substitute_different_read_times(clients):
    plate, _, _ = clients
    group_id = create_group(plate)
    result = upload(plate, group_id, kinetic(minutes=3), mode="full")
    assert result.status_code == 200, result.get_json()
    assert plate.get(f"/replicates/api/groups/{group_id}/times").get_json()["timepoints"] == []
    assert plate.get(f"/replicates/api/groups/{group_id}/plot?timepoint=0").status_code == 400


def test_group_validation_and_rename_preserve_links(clients):
    plate, phase, raw = clients
    group_id = create_group(plate)
    assert phase.post("/replicates/api/groups", json={
        "original": "original.txt", "title": "Duplicate", "samples": {"1": "a", "2": "b"}
    }).status_code == 400
    result = upload(plate, group_id, (raw / "original.txt").read_bytes())
    run = result.get_json()["group"]["runs"][0]
    renamed = plate.post("/pt_rename", json={"old": run["filename"], "name": "renamed-repeat"})
    assert renamed.get_json()["ok"]
    name = renamed.get_json()["filename"]
    assert plate_app.intake_for(name)["2"]["polymer"] == "JR30M"
    assert phase.get("/replicates/api/groups").get_json()["groups"][0]["runs"][0]["filename"] == name
    assert phase.get(f"/replicates/api/groups/{group_id}/plot?timepoint=0").status_code == 200


def test_viscosity_is_optional_multiple_and_specific_to_run_and_trough(clients):
    plate, _, _ = clients
    group_id = create_group(plate)
    repeat = upload(plate, group_id, endpoint()).get_json()["group"]["runs"][0]
    original = {"filename": "original.txt", "sheet": "", "trough": 1}
    other_trough = {"filename": "original.txt", "sheet": "", "trough": 2}
    repeat_sample = {"filename": repeat["filename"], "sheet": "", "trough": 1}
    for value, date in [(3461.54, "2026-12-01"), (3500, "")]:
        response = plate.post("/viscosity/add", json={
            "source": original, "value_cp": value, "measured_date": date,
            "temperature_c": 25, "method": "Spindle 3, 10 rpm", "notes": "Rested",
        })
        assert response.status_code == 200
    values = plate.post("/viscosity/list", json={"sources": [original, other_trough, repeat_sample]}).get_json()["measurements"]
    assert sorted(row["value_cp"] for row in values[0]) == [3461.54, 3500]
    assert values[1:] == [[], []]
    assert values[0][0]["method"] == "Spindle 3, 10 rpm"
    record_id = values[0][0]["id"]
    assert plate.post("/viscosity/delete", json={"id": record_id}).status_code == 200
    assert len(plate.post("/viscosity/list", json={"sources": [original]}).get_json()["measurements"][0]) == 1
    assert plate.post("/viscosity/delete", json={"id": record_id}).status_code == 404


@pytest.mark.parametrize("value", ["", -1, 0, "nan", "inf", "not a number"])
def test_viscosity_rejects_invalid_values(clients, value):
    plate, _, _ = clients
    source = {"filename": "original.txt", "sheet": "", "trough": 1}
    assert plate.post("/viscosity/add", json={"source": source, "value_cp": value}).status_code == 400
    assert plate.post("/viscosity/list", json={"sources": [source]}).get_json()["measurements"] == [[]]


def test_viscosity_follows_rename_and_prevents_overwrite_or_deletion(clients):
    plate, _, raw = clients
    source = {"filename": "original.txt", "sheet": "", "trough": 1}
    assert plate.post("/viscosity/add", json={"source": source, "value_cp": 1000}).status_code == 200
    replacement = plate.post("/upload", data={"file": (io.BytesIO(kinetic()), "original.txt")})
    assert replacement.status_code == 409
    assert not plate.post("/pt_delete", json={"plate": "original.txt"}).get_json()["ok"]
    renamed = plate.post("/pt_rename", json={"old": "original.txt", "name": "new-plate"})
    assert renamed.get_json()["ok"]
    source["filename"] = renamed.get_json()["filename"]
    assert plate.post("/viscosity/list", json={"sources": [source]}).get_json()["measurements"][0][0]["value_cp"] == 1000
    assert (raw / source["filename"]).exists()


def test_sample_titles_descriptions_search_and_replicate_copy(clients):
    plate, _, _ = clients
    sources = [{"filename": "original.txt", "sheet": "", "trough": tr} for tr in (1, 2)]
    for source, description in zip(sources, ("Formula alpha fragrance", "Formula beta salt")):
        response = plate.post("/sample_metadata/save", json={
            "source": source, "title": "Same title", "description": description,
        })
        assert response.status_code == 200
    rows = plate.get("/samples").get_json()["samples"]
    samples = [r for r in rows if r["file"] == "original.txt"]
    assert [r["name"] for r in samples] == ["Same title", "Same title"]
    assert [r["description"] for r in samples] == ["Formula alpha fragrance", "Formula beta salt"]
    assert "3196" in samples[0]["search"] and "formula alpha fragrance" in samples[0]["search"]
    assert "original" in samples[0]["search"] and ".txt" not in samples[0]["search"]
    assert "jr30m" in samples[1]["search"] and "formula beta salt" in samples[1]["search"]
    assert plate_app.intake_for("original.txt")["1"]["name"] == "3196"
    group = create_group(plate)
    repeat = upload(plate, group, endpoint()).get_json()["group"]["runs"][0]
    assert plate_app.sample_metadata_for(repeat["filename"], None)["1"]["description"] == "Formula alpha fragrance"
    assert plate.post("/sample_metadata/save", json={"source": sources[0], "title": "Changed", "description": "New"}).status_code == 200
    assert plate_app.sample_metadata_for(repeat["filename"], None)["1"]["title"] == "Same title"


def test_sample_metadata_sheet_identity_rename_overwrite_and_deletion(clients, monkeypatch):
    plate, _, raw = clients
    (raw / "Sample Info book.xlsx").write_bytes(b"placeholder")
    monkeypatch.setattr(plate_app, "list_run_sheets", lambda path: ["Run A", "Run B"])
    monkeypatch.setattr(plate_app, "has_plate1", lambda path: False)
    monkeypatch.setattr(plate_app, "parse_and_annotate", lambda path, sheet=None, apply_exclusions=True:
                        plate_app.pd.DataFrame({"trough": [1, 2]}))
    for sheet in ("Run A", "Run B"):
        response = plate.post("/sample_metadata/save", json={
            "source": {"filename": "Sample Info book.xlsx", "sheet": sheet, "trough": 1},
            "title": "Title", "description": sheet,
        })
        assert response.status_code == 200
    assert plate_app.sample_metadata_for("Sample Info book.xlsx", "Run A")["1"]["description"] == "Run A"
    assert plate_app.sample_metadata_for("Sample Info book.xlsx", "Run B")["1"]["description"] == "Run B"
    assert plate.post("/upload", data={"file": (io.BytesIO(b"new"), "Sample Info book.xlsx"),
                                       "name": "Sample Info book.xlsx"}).status_code == 409
    result = plate.post("/pt_rename", json={"old": "Sample Info book.xlsx", "name": "new-book"}).get_json()
    assert result["ok"]
    renamed = result["filename"]
    assert plate_app.sample_metadata_for(renamed, "Run B")["1"]["description"] == "Run B"
    assert renamed in plate_app.list_raw_txt()
    assert plate.post("/pt_delete", json={"plate": renamed}).get_json()["ok"]
    assert renamed not in plate_app.load_sample_metadata_store()


def test_sample_metadata_rejects_bad_source_and_text(clients):
    plate, _, _ = clients
    source = {"filename": "original.txt", "sheet": "", "trough": 1}
    for bad in ({"source": {**source, "filename": "missing.txt"}, "title": "x"},
                {"source": source, "title": 123}, {"source": source, "title": "x" * 201}):
        assert plate.post("/sample_metadata/save", json=bad).status_code == 400
    assert plate_app.load_sample_metadata_store() == {}


def test_organizer_save_preserves_source_and_preparation_metadata(clients):
    plate, _, _ = clients
    store = plate_app.load_intake_store()
    store["original"]["1"].update({"source_description": "Original input", "hardness": "Tap water"})
    plate_app.save_intake_store(store)
    response = plate.post("/pt_save", json={"plate_id": "original.txt", "trough": 1,
                                             "name": "Edited", "comp_type": "polymer", "component": "3196"})
    assert response.get_json()["ok"]
    record = plate_app.intake_for("original.txt")["1"]
    assert record["name"] == "Edited"
    assert record["source_description"] == "Original input"
    assert record["hardness"] == "Tap water"


def test_study_links_validated_nexus_worksheet(clients):
    plate, _, _ = clients
    created = plate.post("/studies", json={"title": "Linked", "worksheet_id": " ws-20261208-02357 "})
    assert created.status_code == 200
    study_id = created.get_json()["id"]
    assert plate.get("/studies").get_json()["studies"][0]["worksheet_id"] == "WS-20261208-02357"
    assert plate.put(f"/studies/{study_id}", json={"title": "Linked", "worksheet_id": ""}).status_code == 200
    assert plate.get("/studies").get_json()["studies"][0]["worksheet_id"] == ""
    for bad in ("R-20261120-00123", "WS-1", "WS-20261208-02357; DROP", 5):
        assert plate.put(f"/studies/{study_id}", json={"title": "Linked", "worksheet_id": bad}).status_code == 400


def test_study_database_migrates_missing_worksheet_column(tmp_path, monkeypatch):
    import sqlite3

    path = tmp_path / "old_studies.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE studies (id INTEGER PRIMARY KEY, title TEXT NOT NULL, objective TEXT NOT NULL, notes TEXT NOT NULL)")
        conn.execute("INSERT INTO studies (title, objective, notes) VALUES ('Old', 'Goal', 'Note')")
    conn.close()
    monkeypatch.setattr(studies, "DB_PATH", path)
    assert studies.list_studies()[0]["worksheet_id"] == ""
    assert studies.update(1, "Old", "Goal", "Note", "WS-20261208-02357")
    assert studies.list_studies()[0]["worksheet_id"] == "WS-20261208-02357"


def test_study_report_groups_by_polymer_and_builds_documents(clients):
    from docx import Document
    from openpyxl import load_workbook

    plate, _, _ = clients
    study_id = plate.post("/studies", json={"title": "Report study", "objective": "Compare",
                                            "worksheet_id": "WS-20261208-02357"}).get_json()["id"]
    sources = [{"filename": "original.txt", "sheet": "", "trough": tr} for tr in (1, 2)]
    assert plate.post(f"/studies/{study_id}/members", json={"sources": sources}).status_code == 200
    assert plate.post("/viscosity/add", json={"source": sources[0], "value_cp": 2468.61}).status_code == 200

    word = plate.get(f"/studies/{study_id}/report?format=docx")
    assert word.status_code == 200 and "WS-20261208-02357" in word.headers["Content-Disposition"]
    document = Document(io.BytesIO(word.data))
    headings = [p.text for p in document.paragraphs if p.style.name.startswith("Heading")]
    assert {"3196", "JR30M", "Conclusions"} <= set(headings)
    assert "2,469" in " ".join(cell.text for table in document.tables for row in table.rows for cell in row.cells)

    sheet = plate.get(f"/studies/{study_id}/report?format=xlsx&timepoint=0")
    assert sheet.status_code == 200
    workbook = load_workbook(io.BytesIO(sheet.data))
    assert {"Summary", "Samples", "Results", "Curves"} <= set(workbook.sheetnames)
    assert workbook["Results"].max_row == 3 and workbook["Curves"].max_row > 10

    assert plate.get(f"/studies/{study_id}/report?format=zip").status_code == 400
    assert plate.get(f"/studies/{study_id}/report?timepoint=abc").status_code == 400
    assert plate.get("/studies/999/report").status_code == 404
    empty = plate.post("/studies", json={"title": "Empty"}).get_json()["id"]
    assert plate.get(f"/studies/{empty}/report").status_code == 400


def test_studies_allow_shared_samples_and_follow_rename(clients):
    plate, _, _ = clients
    ids = [plate.post("/studies", json={"title": title, "objective": "Compare"}).get_json()["id"]
           for title in ("Study one", "Study two")]
    source = {"filename": "original.txt", "sheet": "", "trough": 1}
    for study_id in ids:
        assert plate.post(f"/studies/{study_id}/members", json={"sources": [source]}).status_code == 200
        assert plate.post(f"/studies/{study_id}/members", json={"sources": [source]}).status_code == 200
    all_studies = plate.get("/studies").get_json()["studies"]
    assert [len(study["members"]) for study in all_studies] == [1, 1]
    assert not plate.post("/pt_delete", json={"plate": "original.txt"}).get_json()["ok"]
    result = plate.post("/pt_rename", json={"old": "original.txt", "name": "renamed"}).get_json()
    assert result["ok"]
    renamed = result["filename"]
    assert all(study["members"][0]["filename"] == renamed for study in plate.get("/studies").get_json()["studies"])
    assert plate.delete(f"/studies/{ids[0]}").status_code == 200
    assert (plate_app.RAW_DIR / renamed).exists()
    assert studies.has_file(renamed)


def test_study_upload_matches_workbook_and_input_without_cross_date_guessing(clients):
    from openpyxl import Workbook

    plate, _, _ = clients
    study_id = plate.post("/studies", json={"title": "Experiment"}).get_json()["id"]
    wb = Workbook()
    ws = wb.active
    ws.title = "Plate 1"
    ws.append(["Time", "Temperature", *[f"{row}{col}" for row in "ABCDEFGH" for col in range(1, 13)]])
    ws.append(["00:00:00", 37, *([90] * 96)])
    raw = io.BytesIO()
    wb.save(raw)
    wb.close()
    wb = Workbook()
    ws = wb.active
    ws.append(["Trough Position", "BatchID", "Description"])
    ws.append(["Trough_01", "batch-1", "GH150 XL R35"])
    ws.append(["Trough_02", "batch-2", "GH150 SQB R35"])
    sheet = io.BytesIO()
    wb.save(sheet)
    wb.close()
    raw.seek(0)
    sheet.seek(0)
    response = plate.post("/ingest_pt", data={
        "raw_files": (raw, "2025 1024 11 (1).xlsm"),
        "input_files": (sheet, "in 20251024 11 (1).xlsx"),
        "study_id": str(study_id), "timepoint_mode": "full", "comp_type": "polymer",
    })
    result = response.get_json()
    assert result["ok"], result
    assert result["n_raw"] == 1 and len(result["review"]) == 2
    assert result["review"][0]["raw_file"] == "2025 1024 11 (1).xlsm"
    assert len(plate.get("/studies").get_json()["studies"][0]["members"]) == 2
    assert plate_app.intake_for("2025 1024 11 (1).xlsm")["1"]["batch_id"] == "batch-1"
    assert plate_app._match_study_input("in 20251023 11.xlsx", ["2025 1024 11.xlsm"]) is None
    assert plate_app._match_study_input("in 20251024 11.xlsx", ["2025 1024 11 (1).xlsm", "2025 1024 11 (2).xlsm"]) is None


def test_study_upload_rejects_normalized_filename_collision(clients):
    plate, _, _ = clients
    response = plate.post("/ingest_pt", data={
        "raw_files": (io.BytesIO(kinetic()), "original (1).txt"),
    })
    assert response.status_code == 409
    assert "same plate identity" in response.get_json()["error"]
    assert plate_app.intake_for("original.txt")["1"]["name"] == "3196"


def test_pending_viscosity_can_be_linked_without_losing_metadata(clients):
    plate, _, _ = clients
    data = {"sample_label": "AOS/CAPB 3196, 0.5% added NaCl", "value_cp": 11000,
            "notes": "Aerated", "measured_date": "2026-12-01", "temperature_c": 25}
    assert plate.post("/viscosity/pending/add", json=data).status_code == 200
    pending = plate.post("/viscosity/pending/list", json={}).get_json()["measurements"]
    record_id = pending[0]["id"]
    source = {"filename": "original.txt", "sheet": "", "trough": 1}
    bad_source = {**source, "filename": "missing.txt"}
    assert plate.post("/viscosity/pending/link", json={"id": record_id, "source": bad_source}).status_code == 400
    assert len(plate.post("/viscosity/pending/list", json={}).get_json()["measurements"]) == 1
    assert plate.post("/viscosity/pending/link", json={"id": record_id, "source": source}).status_code == 200
    assert plate.post("/viscosity/pending/link", json={"id": record_id, "source": source}).status_code == 404
    assert plate.post("/viscosity/pending/list", json={}).get_json()["measurements"] == []
    records = plate.post("/viscosity/list", json={"sources": [source]}).get_json()["measurements"][0]
    assert len(records) == 1
    assert records[0]["value_cp"] == 11000
    assert records[0]["measured_date"] == "2026-12-01"
    assert records[0]["temperature_c"] == 25
    assert "Aerated" in records[0]["notes"] and data["sample_label"] in records[0]["notes"]


def test_pending_viscosity_validation_and_delete(clients):
    plate, _, _ = clients
    assert plate.post("/viscosity/pending/add", json={"sample_label": "", "value_cp": 2}).status_code == 400
    assert plate.post("/viscosity/pending/add", json={"sample_label": "sample", "value_cp": 0}).status_code == 400
    assert plate.post("/viscosity/pending/add", json={"sample_label": "sample", "value_cp": 2}).status_code == 200
    record_id = plate.post("/viscosity/pending/list", json={}).get_json()["measurements"][0]["id"]
    assert plate.post("/viscosity/pending/delete", json={"id": record_id}).status_code == 200
    assert plate.post("/viscosity/pending/delete", json={"id": record_id}).status_code == 404


def test_comparison_uses_retained_measurements_and_source_indices(clients, monkeypatch):
    plate, _, raw = clients
    fields = kinetic().decode().splitlines()
    values = fields[1].split("\t")
    values[2], values[3] = "20", "40"
    (raw / "original.txt").write_text(fields[0] + "\n" + "\t".join(values) + "\n")
    well_exclusions.set_wells("original.txt", None, 1, ["A1"])
    monkeypatch.setattr(plate_app.cfp, "record_and_match", lambda *args, **kwargs: [])
    sources = [
        {"filename": "original.txt", "trough": 3, "name": "missing"},
        {"filename": "original.txt", "trough": 2, "name": "same"},
        {"filename": "original.txt", "trough": 1, "name": "same"},
    ]
    result = plate.post("/analyze", json={"sources": sources, "timepoint": 0}).get_json()
    assert result["ok"], result
    assert result["skipped_sources"] == ["missing"]
    assert [r["source_index"] for r in result["results"]] == [1, 2]
    assert [r["label"] for r in result["results"]] == ["same", "same"]
    assert result["results"][0]["min_pct"] == 90
    assert result["results"][0]["onset_dilution"] is None
    assert result["results"][1]["min_pct"] == 40
    data = plate_app.parse_and_annotate(raw / "original.txt")
    concentration = data.loc[data["well"] == "A2", "formula_fraction"].iloc[0]
    assert result["results"][1]["min_dilution"] == round(float(plate_app.dilution_ratio(concentration)), 1)


@pytest.mark.parametrize("mode", ["timecourse", "3d"])
def test_comparison_time_modes_keep_run_identity(clients, mode):
    plate, _, raw = clients
    first = kinetic().decode().splitlines()
    second = kinetic(minutes=3).decode().splitlines()[1]
    (raw / "original.txt").write_text("\n".join([*first, second]) + "\n")
    sources = [
        {"filename": "original.txt", "trough": 3, "name": "missing"},
        {"filename": "original.txt", "trough": 1, "name": "kept"},
    ]
    result = plate.post("/analyze", json={"sources": sources, "mode": mode, "timepoints": [0, 3]}).get_json()
    assert result["ok"], result
    assert result["skipped_sources"] == ["missing"]
    assert all(r["source_index"] == 1 and r["min_pct"] == 90 for r in result["results"])
    assert {r["read_time"] for r in result["results"]} == ({0, 3} if mode == "timecourse" else {3})
