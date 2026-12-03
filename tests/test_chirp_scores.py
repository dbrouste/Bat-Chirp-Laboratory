import csv
import json
from pathlib import Path

import pytest

from laboratory.chirp_scores import build_exchange, export_exchange, score_pair
from laboratory.dataset import sha256_file, stable_hash


FIXTURE = Path(__file__).parent / "fixtures" / "a02_scores.json"
MANUAL = [[0, 50], [2, 50]]


def test_identity_and_shifted_curves():
    exact = score_pair(MANUAL, MANUAL)
    assert exact["score_follow"] == exact["score_start"] == exact["score_end"] == 100
    assert exact["covered_normal_count"] == 20
    assert exact["normal_bias_khz_eq"] == 0

    shifted = score_pair(MANUAL, [[0.2, 53], [2.2, 53]])
    assert shifted["start_dt_ms"] == pytest.approx(0.2)
    assert shifted["end_dt_ms"] == pytest.approx(0.2)
    assert shifted["start_distance_khz_eq"] == pytest.approx(13 ** 0.5)
    assert shifted["normal_median_khz_eq"] == pytest.approx(3)
    assert shifted["same_time_mae_khz"] == pytest.approx(3)
    assert shifted["coverage_fraction"] == 0.9
    assert shifted["score_follow"] < 40


def test_endpoint_scale_remains_fixed_for_steep_reference():
    score = score_pair([[0, 90], [2, 50]], [[0.5, 90], [1.5, 50]])
    assert score["start_distance_khz_eq"] == score["end_distance_khz_eq"] == 5
    assert score["start_dt_ms"] == 0.5
    assert score["end_dt_ms"] == -0.5


def test_truncation_and_aligned_or_invalid_extension():
    truncated = score_pair(MANUAL, [[0.5, 50], [1.5, 50]])
    assert truncated["score_follow"] == 50
    assert truncated["quality_covered"] == 1
    assert truncated["end_dt_ms"] == -0.5
    aligned = score_pair(MANUAL, [[0, 50], [3, 50]])
    assert aligned["late_extension_ms"] == 1
    assert aligned["extension_penalty"] == 0
    assert aligned["score_follow_with_extension"] == 100
    bent = score_pair(MANUAL, [[0, 50], [2, 50], [3, 60]])
    assert bent["score_follow"] == 100
    assert bent["invalid_late_extension_khz_eq"] == pytest.approx(200 ** 0.5)
    assert bent["score_follow_with_extension"] < 100


def test_uncovered_matched_trajectory_has_endpoint_distances():
    score = score_pair(MANUAL, [[3, 50], [4, 50]])
    assert score["score_follow"] == score["coverage_fraction"] == 0
    assert "quality_covered" not in score
    assert score["end_distance_khz_eq"] == 20


def test_round_trip_with_shared_peak_and_distinct_harmonics(tmp_path):
    data = json.loads(FIXTURE.read_text())
    export_exchange(data, tmp_path)
    csv_path = tmp_path / "chirp_scores.csv"
    with csv_path.open(newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    meta = json.loads((tmp_path / "chirp_trajectories.json").read_text())
    assert len(rows) == 4
    assert meta["csv_sha256"] == sha256_file(csv_path)
    assert meta["trajectory_fingerprint"] == stable_hash(meta["trajectories"])
    assert meta["summary"]["candidate"]["match_rate"] == 0.5
    keyed = {(r["manual_id"], r["configuration_id"]): r for r in rows}
    baseline = keyed["h1", "baseline"]
    candidate = keyed["h1", "candidate"]
    missed = keyed["h2", "candidate"]
    assert baseline["evidence_peak_ms"] == candidate["evidence_peak_ms"] == "10.5"
    assert baseline["evidence_peak_df_khz"] == "0.0"
    assert candidate["evidence_peak_status"] == "hors_couverture"
    assert candidate["evidence_peak_df_khz"] == ""
    assert float(missed["score_follow"]) == 0 and missed["score_end"] == ""
    assert next(t for t in meta["trajectories"] if t["manual_id"] == "h1"
                and t["configuration_id"] == "candidate")["auto_points"] == [
                    [11, 40], [12, 40], [13, 48]]
    first_output = csv_path.read_bytes()
    data["references"].reverse()
    data["associations"].reverse()
    export_exchange(data, tmp_path)
    assert first_output == csv_path.read_bytes()


def test_peak_linear_interpolation():
    score = score_pair(MANUAL, [[0, 48], [2, 54]], peak={
        "evidence_peak_ms": 1.5, "evidence_peak_manual_khz": 50,
    })
    assert score["evidence_peak_auto_khz"] == 52.5
    assert score["evidence_peak_df_khz"] == 2.5


@pytest.mark.parametrize(("change", "message"), [
    ("duplicate_reference", "duplicate identity"),
    ("duplicate_auto", "duplicate identity"),
    ("cross_harmonic", "harmonic orders"),
    ("missing_evaluation", "missing explicit"),
])
def test_reject_ambiguous_pairs(change, message):
    data = json.loads(FIXTURE.read_text())
    if change == "duplicate_reference":
        data["references"].append(data["references"][0])
    elif change == "duplicate_auto":
        data["associations"][2]["auto_id"] = "auto-1"
    elif change == "cross_harmonic":
        data["associations"][2]["auto_harmonic_order"] = 1
    else:
        data["associations"].pop()
    with pytest.raises(ValueError, match=message):
        build_exchange(data)


def test_evaluation_failure_does_not_count_as_a_miss():
    data = json.loads(FIXTURE.read_text())
    data["associations"][-1].update(match_status="evaluation_failed", match_reason="worker")
    rows, metadata = build_exchange(data)
    assert metadata["summary"]["candidate"]["match_rate"] is None
    assert rows[-1]["score_follow"] is None
