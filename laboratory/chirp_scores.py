"""A02 scoring and exchange for already matched chirp trajectories."""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path, PurePosixPath, PureWindowsPath

import numpy as np
from scipy.interpolate import PchipInterpolator

from chirp_geometry import PROTOCOL, compare_normal_curves, square_time_scale
from laboratory.dataset import sha256_file, stable_hash

VERSION = "chirp_scores_v1"
NORMAL_COUNT = 20
TIME_SCALE = 10.0

FIELDS = (
    "schema_version", "wav_id", "wav_path", "session_id", "partition",
    "manual_id", "manual_start_ms", "auto_id", "configuration_id",
    "harmonic_group_id", "harmonic_order", "harmonic_confidence",
    "manual_snr_db", "fragment_count", "match_status", "match_reason",
    "score_follow", "score_follow_with_extension", "coverage_fraction",
    "covered_normal_count", "quality_covered",
    "normal_median_khz_eq", "normal_p90_khz_eq", "normal_bias_khz_eq",
    "same_time_mae_khz", "score_start", "score_end",
    "start_dt_ms", "start_df_khz", "start_distance_khz_eq",
    "end_dt_ms", "end_df_khz", "end_distance_khz_eq",
    "early_extension_ms", "late_extension_ms", "late_extension_khz_eq",
    "invalid_late_extension_khz_eq", "extension_penalty",
    "evidence_peak_status", "evidence_peak_ms", "evidence_peak_manual_khz",
    "evidence_peak_auto_khz", "evidence_peak_df_khz",
)


def _curve(points):
    t, f = np.asarray(points, dtype=float).T
    square_time_scale(t, f)  # Validate order, shape and finiteness.
    return t, f


def _evidence_peak(samples, manual_t, manual_f):
    if not samples:
        return {}
    times, values = np.asarray(samples, dtype=float).T
    if (times.ndim != 1 or not np.isfinite(times).all()
            or np.any(times < manual_t[0]) or np.any(times > manual_t[-1])
            or np.isinf(values).any() or np.any(values < 0)):
        raise ValueError("invalid samples along manual evidence trajectory")
    valid = np.isfinite(values)
    if not valid.any() or np.max(values[valid]) == 0:
        return {}
    peak = float(np.min(times[values == np.max(values[valid])]))
    return {"evidence_peak_ms": peak,
            "evidence_peak_manual_khz": float(PchipInterpolator(manual_t, manual_f)(peak))}


def _late_extension(mt, mf, at, af, scale, tolerance):
    end = mt[-1]
    if at[-1] <= end:
        return dict(late_extension_khz_eq=0.0, invalid_late_extension_khz_eq=0.0,
                    extension_penalty=0.0)
    # An automatic curve beginning after the reference has no segment at end.
    start = max(end, at[0])
    x = (np.r_[start, at[at > start]] - end) * scale
    y = np.r_[np.interp(start, at, af), af[at > start]] - mf[-1]
    # Sample the spline for arc length, retaining every knot.
    curve = PchipInterpolator(mt, mf)
    mt = np.unique(np.r_[mt, np.linspace(mt[0], end, 501)])
    mf = curve(mt)
    reference_lengths = np.hypot(np.diff(mt) * scale, np.diff(mf))
    length = float(reference_lengths.sum())
    distance_from_end = np.r_[0, np.cumsum(reference_lengths[::-1])]
    anchor_t = np.interp(0.15 * length, distance_from_end, mt[::-1])
    anchor_f = float(curve(anchor_t))
    u, v = (end - anchor_t) * scale, mf[-1] - anchor_f
    u, v = np.asarray([u, v]) / np.hypot(u, v)
    progress = x * u + y * v
    transverse = np.abs(x * v - y * u)
    steps = np.hypot(np.diff(x), np.diff(y))
    aligned = np.diff(progress) >= steps * np.cos(np.deg2rad(20))
    admissible = ((progress >= -1e-9) & (transverse <= tolerance))
    invalid = float(steps[~(aligned & admissible[:-1] & admissible[1:])].sum())
    tail_length = float(steps.sum())
    return dict(late_extension_khz_eq=tail_length, invalid_late_extension_khz_eq=invalid,
                extension_penalty=invalid / (length + tail_length))


def score_pair(manual_points, auto_points, *, peak=None, tolerance_khz_eq=3.0):
    """Score a single association with times in ms and frequencies in kHz."""
    if not np.isfinite(tolerance_khz_eq) or tolerance_khz_eq <= 0:
        raise ValueError("score tolerance must be finite and positive")
    mt, mf = _curve(manual_points)
    peak = peak or {}
    result = dict(peak, evidence_peak_status="unmatched" if peak else "unavailable")
    if auto_points is None:
        return dict(result, score_follow=0.0, score_follow_with_extension=0.0,
                    coverage_fraction=0.0, covered_normal_count=0)
    at, af = _curve(auto_points)
    samples = np.linspace(mt[0], mt[-1], NORMAL_COUNT)
    normals = compare_normal_curves(mt, mf, at, af, samples)
    covered = normals["covered"]
    coverage = normals["coverage_fraction"]
    result.update(coverage_fraction=coverage, covered_normal_count=int(covered.sum()),
                  score_follow=0.0)
    if covered.any():
        signed = normals["signed_normal_khz_eq"][covered]
        absolute = np.abs(signed)
        quality = float(np.mean(np.exp(-(absolute / tolerance_khz_eq) ** 2)))
        result.update(
            quality_covered=quality, score_follow=100 * coverage * quality,
            normal_median_khz_eq=float(np.median(absolute)),
            normal_p90_khz_eq=float(np.percentile(absolute, 90)),
            normal_bias_khz_eq=float(np.median(signed)),
        )
    left, right = max(mt[0], at[0]), min(mt[-1], at[-1])
    if left <= right:
        equal_times = np.linspace(left, right, NORMAL_COUNT)
        errors = np.interp(equal_times, at, af) - PchipInterpolator(mt, mf)(equal_times)
        result["same_time_mae_khz"] = float(np.mean(np.abs(errors)))
    for endpoint, index in (("start", 0), ("end", -1)):
        dt, df = float(at[index] - mt[index]), float(af[index] - mf[index])
        distance = float(np.hypot(TIME_SCALE * dt, df))
        result.update({f"{endpoint}_dt_ms": dt, f"{endpoint}_df_khz": df,
                       f"{endpoint}_distance_khz_eq": distance,
                       f"score_{endpoint}": float(100 * np.exp(
                           -(distance / tolerance_khz_eq) ** 2))})
    result.update(early_extension_ms=max(0.0, float(mt[0] - at[0])),
                  late_extension_ms=max(0.0, float(at[-1] - mt[-1])))
    result.update(_late_extension(mt, mf, at, af, normals["time_scale_khz_per_ms"],
                                  tolerance_khz_eq))
    result["score_follow_with_extension"] = (
        result["score_follow"] * (1 - result["extension_penalty"]))
    if peak:
        time = peak["evidence_peak_ms"]
        result["evidence_peak_status"] = "hors_couverture"
        if at[0] <= time <= at[-1]:
            frequency = float(np.interp(time, at, af))
            result.update(evidence_peak_status="covered", evidence_peak_auto_khz=frequency,
                          evidence_peak_df_khz=frequency - peak["evidence_peak_manual_khz"])
    return result


def _identifier(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("identifiers must be nonempty strings")
    return value


def _add_unique(mapping, key, value):
    if key in mapping:
        raise ValueError(f"duplicate identity: {key!r}")
    mapping[key] = value


def _relative_wav(path):
    windows = PureWindowsPath(path)
    posix = PurePosixPath(path)
    if (windows.drive or windows.root or "\\" in path or ".." in posix.parts
            or posix.as_posix() != path or posix.suffix.lower() != ".wav"):
        raise ValueError("expected a normalized relative WAV path")
    return path


def build_exchange(data):
    """Export every reference/configuration pair using explicit benchmark associations."""
    references, configurations, matches, used_auto = {}, {}, {}, {}
    wav_paths, wav_ids = {}, {}
    for ref in data["references"]:
        wav_id = _identifier(ref["wav_id"])
        manual_id = _identifier(ref["manual_id"])
        path = _relative_wav(ref["wav_path"])
        if (wav_paths.setdefault(wav_id, path) != path
                or wav_ids.setdefault(path.casefold(), wav_id) != wav_id):
            raise ValueError("inconsistent WAV identity or path")
        _add_unique(references, (wav_id, manual_id), ref)
    for configuration in data["configurations"]:
        _add_unique(configurations, _identifier(configuration["configuration_id"]), configuration)
    for item in data["associations"]:
        reference = item["wav_id"], item["manual_id"]
        config = item["configuration_id"]
        if reference not in references or config not in configurations:
            raise ValueError("association references unknown identity")
        status = item["match_status"]
        auto_id = item.get("auto_id")
        points = item.get("auto_points")
        if status not in ("matched", "unmatched", "tracking_failed", "evaluation_failed"):
            raise ValueError("unknown match status")
        if (points is not None) != (status == "matched"):
            raise ValueError("trajectory presence disagrees with match status")
        if status in ("matched", "tracking_failed"):
            _add_unique(used_auto, (reference[0], config, _identifier(auto_id)), reference)
            order = references[reference].get("harmonic_order")
            auto_order = item.get("auto_harmonic_order")
            if order is not None and auto_order is not None and order != auto_order:
                raise ValueError("association crosses known harmonic orders")
        elif auto_id is not None:
            raise ValueError("unexpected automatic identity")
        _add_unique(matches, (*reference, config), item)

    rows, trajectories = [], []
    tolerance = data.get("tolerance_khz_eq", 3.0)
    identity_fields = ("wav_id", "wav_path", "session_id", "partition", "manual_id",
                       "harmonic_group_id", "harmonic_order", "harmonic_confidence",
                       "manual_snr_db")
    for key, ref in sorted(references.items()):
        manual = ref["manual_points"]
        peak = _evidence_peak(ref.get("evidence_samples"), *_curve(manual))
        for config in sorted(configurations):
            item = matches.get((*key, config))
            if item is None:
                raise ValueError(f"missing explicit evaluation status: {(*key, config)!r}")
            auto = item.get("auto_points")
            status = item["match_status"]
            row = {field: ref.get(field) for field in identity_fields}
            row.update(schema_version=VERSION, configuration_id=config,
                       auto_id=item.get("auto_id"), match_status=status,
                       match_reason=item.get("match_reason"), manual_start_ms=manual[0][0],
                       fragment_count=item.get("fragment_count"))
            row.update(score_pair(manual, auto, peak=peak, tolerance_khz_eq=tolerance))
            if status == "evaluation_failed":
                row.update(score_follow=None, score_follow_with_extension=None,
                           coverage_fraction=None, covered_normal_count=None,
                           evidence_peak_status="evaluation_failed")
            rows.append(row)
            trajectories.append(dict(wav_id=key[0], manual_id=key[1],
                                     configuration_id=config, auto_id=item.get("auto_id"),
                                     manual_points=manual, auto_points=auto))
    rows.sort(key=lambda row: (row["score_follow"] is None, row["score_follow"] or 0,
                               row["wav_id"], row["manual_id"], row["configuration_id"]))
    summary = {}
    for config in configurations:
        selected = [row for row in rows if row["configuration_id"] == config]
        total = len(selected)
        matched = sum(row["match_status"] == "matched" for row in selected)
        seeded = matched + sum(row["match_status"] == "tracking_failed" for row in selected)
        failed = sum(row["match_status"] == "evaluation_failed" for row in selected)
        summary[config] = dict(reference_count=total, matched=matched, detector_matched=seeded,
                               evaluation_failed=failed,
                               match_rate=matched / total if total and not failed else None,
                               detector_match_rate=seeded / total if total and not failed else None)
    metadata = dict(schema_version=VERSION, point_units=["ms", "kHz"],
                    normal_count=NORMAL_COUNT, normal_protocol=PROTOCOL, manual_interpolation='pchip',
                    endpoint_time_scale_khz_per_ms=TIME_SCALE, tolerance_khz_eq=tolerance,
                    source=data["source"], source_fingerprint=stable_hash(data["source"]),
                    configurations=[configurations[key] for key in sorted(configurations)],
                    summary=summary, trajectories=trajectories)
    return rows, metadata


def export_exchange(data, output):
    rows, metadata = build_exchange(data)
    metadata["trajectory_fingerprint"] = stable_hash(metadata["trajectories"])
    stable_hash({"rows": rows, "metadata": metadata})  # Validate before writing files.
    output.mkdir(parents=True, exist_ok=True)
    csv_path = output / "chirp_scores.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    metadata["csv_sha256"] = sha256_file(csv_path)
    (output / "chirp_trajectories.json").write_text(
        json.dumps(metadata, ensure_ascii=False, allow_nan=False, indent=2) + "\n",
        encoding="utf-8",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    export_exchange(json.loads(args.source.read_text(encoding="utf-8")), args.output)


if __name__ == "__main__":
    main()
