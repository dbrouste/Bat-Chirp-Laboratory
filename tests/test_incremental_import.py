import csv
import json
from pathlib import Path

import pytest

from laboratory.incremental_import import import_references, main
from laboratory.dataset_builder import sha256_file


def session(root, name="night", entry=None, audio=b"audio"):
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "a.wav").write_bytes(audio)
    if entry is None:
        entry = {"chirps": [{"source": "manual", "status": "validated", "chirp_id": 1,
                             "points": [{"t_ms": 1, "f_khz": 80}, {"t_ms": 2, "f_khz": 60}]}]}
    path = folder / f"{name}.json"
    path.write_text(json.dumps({"schema_version": 1,
                               "units": {"time": "ms", "frequency": "kHz"},
                               "files": {"a.wav": entry}}), encoding="utf-8")
    return path


def test_incremental_identity_correction_and_sources_untouched(tmp_path):
    root = tmp_path / "src"
    annotation = session(root)
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    first = import_references(root, [annotation])
    second = import_references(root, [annotation, annotation], previous=first)
    assert second["summary"]["unchanged"] == 1
    assert second["records"] == first["records"]
    assert first["records"][0]["coverage"] == "partial"
    assert all(p.read_bytes() == content for p, content in before.items())
    data = json.loads(annotation.read_text())
    data["files"]["a.wav"]["chirps"][0]["points"][1]["f_khz"] = 55
    annotation.write_text(json.dumps(data))
    updated = import_references(root, [annotation], previous=first)
    assert updated["summary"]["modified"] == 1
    a, b = first["records"][0], updated["records"][0]
    assert a["wav_id"] == b["wav_id"]
    assert a["references"][0]["reference_id"] == b["references"][0]["reference_id"]
    assert a["annotation_revision"] != b["annotation_revision"]
    assert import_references(root, [], previous=updated)["records"] == updated["records"]


def test_duplicates_keep_provenance_and_distinct_annotations(tmp_path):
    root = tmp_path / "src"
    a = session(root, "one")
    b = session(root, "two")
    result = import_references(root, [a, b])
    assert len(result["records"]) == 2
    assert result["summary"]["duplicate_audio"] == 1
    assert len({r["wav_id"] for r in result["records"]}) == 2
    assert result["duplicates"][0]["duplicate_of"] in {r["wav_id"] for r in result["records"]}


@pytest.mark.parametrize("entry,coverage", [
    ({"review_status": "no_chirp", "chirps": []}, "negative"),
    ({"annotation_exhaustive": True, "chirps": []}, "exhaustive"),
])
def test_explicit_coverage(tmp_path, entry, coverage):
    root = tmp_path / "src"
    result = import_references(root, [session(root, entry=entry)])
    assert result["records"][0]["coverage"] == coverage


@pytest.mark.parametrize("mutation", ["nan", "units", "duplicate", "backwards", "conflict", "empty", "missing_id"])
def test_invalid_references_reported(tmp_path, mutation):
    root = tmp_path / "src"
    path = session(root)
    data = json.loads(path.read_text())
    entry = data["files"]["a.wav"]
    if mutation == "nan":
        entry["chirps"][0]["points"][0]["f_khz"] = float("nan")
    elif mutation == "units":
        data["units"]["time"] = "s"
    elif mutation == "duplicate":
        entry["chirps"] *= 2
    elif mutation == "backwards":
        entry["chirps"][0]["points"].reverse()
    elif mutation == "conflict":
        entry["review_status"] = "no_chirp"
    elif mutation == "empty":
        entry["chirps"] = []
    elif mutation == "missing_id":
        del entry["chirps"][0]["chirp_id"]
    path.write_text(json.dumps(data))
    result = import_references(root, [path])
    assert not result["records"]
    assert result["summary"]["rejected"] == 1


def test_reserved_session_is_not_opened_and_hash_duplicates_excluded(tmp_path):
    root = tmp_path / "src"
    reserved = session(root, "reserved")
    alias = session(root, "alias")
    manifest = tmp_path / "manifest.csv"
    with manifest.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["partition", "session", "source_wav", "wav_sha256"])
        writer.writeheader()
        writer.writerow({"partition": "test", "session": "reserved",
                         "source_wav": str(root / "reserved/a.wav"),
                         "wav_sha256": sha256_file(root / "reserved/a.wav")})
    reserved.write_text("invalid json must never be read")
    result = import_references(root, [reserved, alias], excluded_manifest=manifest)
    assert result["summary"]["excluded"] == 2
    assert not result["records"] and not result["rejected"]


def test_audio_change_rejected_and_old_revision_retained(tmp_path):
    root = tmp_path / "src"
    path = session(root)
    first = import_references(root, [path])
    (root / "night/a.wav").write_bytes(b"changed")
    next_import = import_references(root, [path], previous=first)
    assert next_import["records"] == first["records"]
    assert "WAV bytes changed" in next_import["rejected"][0]["reason"]


def test_cli_preserves_previous_and_refuses_output_replacement(tmp_path):
    root = tmp_path / "src"
    path = session(root)
    output = tmp_path / "inventory.json"
    args = ["--source", str(root), "--annotation", str(path), "--output", str(output)]
    assert main(args) == 0
    content = output.read_bytes()
    with pytest.raises(SystemExit):
        main(args)
    assert output.read_bytes() == content


def test_missing_wav_and_path_escape(tmp_path):
    root = tmp_path / "src"
    path = session(root)
    (root / "night/a.wav").unlink()
    assert import_references(root, [path])["summary"]["rejected"] == 1
    data = json.loads(path.read_text())
    data["files"]["../../outside.wav"] = data["files"].pop("a.wav")
    path.write_text(json.dumps(data))
    assert "outside source root" in import_references(root, [path])["rejected"][0]["reason"]


def test_multiple_json_claims_are_not_arbitrarily_selected(tmp_path):
    root = tmp_path / "src"
    path = session(root)
    data = json.loads(path.read_text())
    data["created_by"] = "Bat-Acoustic-Analyser"
    other = path.with_name("other.json")
    other.write_text(json.dumps(data))
    result = import_references(root, [path, other])
    assert not result["records"]
    assert result["summary"]["added"] == 0
    assert result["summary"]["rejected"] == 1


def test_previous_reserved_inventory_is_refused(tmp_path):
    root = tmp_path / "src"
    path = session(root)
    previous = import_references(root, [path])
    manifest = tmp_path / "reserved.csv"
    manifest.write_text("partition,session,source_wav,wav_sha256\n"
                        f"test,night,{root / 'night/a.wav'},{previous['records'][0]['wav_sha256']}\n")
    with pytest.raises(ValueError, match="previous inventory contains reserved"):
        import_references(root, [], previous=previous, excluded_manifest=manifest)
