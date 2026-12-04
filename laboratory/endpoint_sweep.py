"""D04 deterministic endpoint sweep over fixed detector associations.

Use only explicitly exported development references. The reserved test is never
discovered. Inference uses the existing DSP evaluator and tracker; manual curves
are used solely for matching and A02 scoring. Execution is serial: scoped capture
patches are not safe to share between concurrent threads.
"""
from __future__ import annotations

import argparse
import copy
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import sys
import tempfile
from unittest.mock import patch

import numpy as np

from .chirp_scores import build_exchange, export_exchange
from .dataset import sha256_file, stable_hash

VERSION = "d04_endpoint_sweep_v1"
LEFT_GRID = tuple(range(8, 25))
RIGHT_GRID = tuple(range(10, 91, 5))
BASE_OPTIONS = dict(n_fft=None, hop=None, use_broad_seed=True,
                    complete_ends=True, trim_echo_rebound=True,
                    geometry_mode="square_normals_v1")


def configurations(left=LEFT_GRID, right=RIGHT_GRID):
    from bat_analysis.asymmetric_endpoints import validate_thresholds
    left, right = tuple(left), tuple(right)
    pairs = sorted({validate_thresholds(l, r) for l in left for r in right})
    if not pairs:
        raise ValueError("empty threshold grid")
    return [dict(configuration_id="baseline", parameters={"experimental_endpoints": False}),
            *[dict(configuration_id=f"L{l:g}_R{r:g}", parameters={
                "experimental_endpoints": True, "experimental_left_snr_db": l,
                "experimental_right_evidence_pct": r}) for l, r in pairs]]


def code_fingerprint(processing_root):
    """Content, dependencies and Python, not merely a mutable Git branch name."""
    root = Path(processing_root)
    sources = sorted([*root.joinpath("bat_analysis").glob("*.py"),
                      *root.joinpath("benchmark").glob("*.py")])
    if not sources:
        raise ValueError("missing processing sources")
    dependencies = {}
    for package in ("numpy", "scipy", "soundfile", "librosa", "shapely", "pandas", "numba"):
        try:
            dependencies[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            dependencies[package] = None
    return stable_hash(dict(
        sources=[(str(p.relative_to(root)).replace("\\", "/"), sha256_file(p)) for p in sources],
        laboratory=[(p.name, sha256_file(p)) for p in [Path(__file__),
            Path(__file__).with_name("chirp_scores.py"),
            Path(__file__).with_name("dataset.py"),
            Path(__file__).parents[1] / "chirp_geometry" / "__init__.py"]],
        python=platform.python_version(), dependencies=dependencies, protocol=VERSION))


def cache_key(wav, references, fingerprint):
    return stable_hash(dict(audio_sha256=sha256_file(Path(wav)), references=references,
                            code=fingerprint, baseline=BASE_OPTIONS, protocol=VERSION))


def _pack(value, arrays):
    if isinstance(value, np.ndarray):
        name = f"array_{len(arrays)}"
        arrays[name] = value
        return {"__array__": name}
    if isinstance(value, dict):
        return {k: _pack(v, arrays) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_pack(v, arrays) for v in value]
    if isinstance(value, np.generic):
        return value.item()
    return value


def _unpack(value, arrays):
    if isinstance(value, dict):
        if set(value) == {"__array__"}:
            return arrays[value["__array__"]].copy()
        return {k: _unpack(v, arrays) for k, v in value.items()}
    if isinstance(value, list):
        return [_unpack(v, arrays) for v in value]
    return value


def save_cache(folder, key, prepared):
    """No pickle; checksum verified before loading numerical payloads."""
    folder = Path(folder); folder.mkdir(parents=True, exist_ok=True)
    arrays = {}
    metadata = _pack(prepared, arrays)
    arrays["metadata"] = np.asarray(json.dumps(metadata, allow_nan=False))
    target = folder / f"{key}.npz"
    with tempfile.NamedTemporaryFile(dir=folder, suffix=".npz", delete=False) as stream:
        temporary = Path(stream.name)
    try:
        np.savez_compressed(temporary, **arrays)
        digest = sha256_file(temporary)
        os.replace(temporary, target)
        receipt = folder / f"{key}.json"
        receipt.write_text(json.dumps(dict(key=key, sha256=digest, version=VERSION)), encoding="utf-8")
    finally:
        temporary.unlink(missing_ok=True)


def load_cache(folder, key):
    try:
        target = Path(folder) / f"{key}.npz"
        receipt = json.loads(target.with_suffix(".json").read_text(encoding="utf-8"))
        if (receipt.get("version") != VERSION or receipt.get("key") != key
                or receipt.get("sha256") != sha256_file(target)):
            return None
        with np.load(target, allow_pickle=False) as arrays:
            return _unpack(json.loads(str(arrays["metadata"])), arrays)
    except (OSError, ValueError, KeyError, EOFError):
        return None


def assert_same_preparation(cached, fresh):
    left, right = {}, {}
    a, b = _pack(cached, left), _pack(fresh, right)
    if (a != b or left.keys() != right.keys() or any(
            not np.array_equal(left[k], right[k], equal_nan=True) for k in left)):
        raise RuntimeError("cache/recalculation preparation mismatch")


def _points(curve):
    return None if curve is None else (np.asarray(curve)[:, :2] * [1000., .001]).tolist()


def prepare_wave(wav, references):
    """Capture the exact baseline and one threshold-independent probe per seed.

    Instrumentation wraps the existing evaluator, without rewriting detection,
    matching or tracking. Scope restoration is guaranteed, including exceptions.
    Full local grids are cached deliberately: replay calls the unmodified DSP
    refiner with the exact inputs rather than reconstructing an approximate map.
    """
    import soundfile as sf
    from scipy.interpolate import RegularGridInterpolator
    import benchmark.reassignment_detector_seeds as evaluator
    import bat_analysis.asymmetric_endpoints as asymmetric
    from benchmark.endpoint_statistics import evidence_map

    wav = Path(wav)
    y, sr = sf.read(wav, always_2d=False)
    if y.ndim == 2:
        y = y.mean(axis=1)
    record = dict(chirps=[dict(chirp_id=r["manual_id"], source="manual", status="validated",
        points=[dict(t_ms=p[0], f_khz=p[1]) for p in r["manual_points"]]) for r in references])
    captured = []
    detected = []
    original_track = evaluator.track_reassigned_candidate
    original_detect = evaluator.detect_candidates_snr_blobs

    def capture_detect(*args, **kwargs):
        result = original_detect(*args, **kwargs)
        detected.extend(result)
        return result

    def capture_track(audio, rate, candidate, **kwargs):
        slot = dict(candidate=copy.deepcopy(candidate), kwargs=copy.deepcopy(
            {k: v for k, v in kwargs.items() if k != "diagnostics"}), baseline=None)
        captured.append(slot)
        curve = original_track(audio, rate, candidate, **kwargs)
        slot["baseline"] = None if curve is None else curve.copy()
        return curve

    with tempfile.TemporaryDirectory(prefix="d04_") as directory:
        annotation = Path(directory) / "references.json"
        annotation.write_text(json.dumps({"files": {wav.name: record}}), encoding="utf-8")
        with patch.object(evaluator, "track_reassigned_candidate", capture_track):
            with patch.object(evaluator, "detect_candidates_snr_blobs", capture_detect):
                report = evaluator.evaluate(annotation, wav.parent, **BASE_OPTIONS)
    if any("error" in item for item in report["per_file"]):
        raise RuntimeError("baseline WAV evaluation failed")
    matched = sorted((d for d in report["details"] if d["detector_matched"]),
                     key=lambda d: d["candidate_index"])
    if not references:
        # Only explicitly confirmed negative WAVs use this path. Unmatched
        # candidates on partially annotated positives are never false positives.
        options = {k: v for k, v in BASE_OPTIONS.items() if k != "geometry_mode"}
        for index, candidate in enumerate(detected):
            diag = {}
            try:
                capture_track(y, int(sr), candidate, diagnostics=diag, **options)
            except Exception as exc:
                diag["error"] = f"{type(exc).__name__}: {exc}"
            matched.append(dict(chirp_id=f"negative-candidate-{index}",candidate_index=index,
                                diagnostics=diag))
    if len(matched) != len(captured):
        raise RuntimeError("baseline capture identity mismatch")
    slots = {}
    original_refine = asymmetric.refine_asymmetric_endpoints
    for detail, slot in zip(matched, captured, strict=True):
        probe = {}

        def capture_probe(curve, **kwargs):
            probe.update(curve=curve.copy(), kwargs=copy.deepcopy({k: v for k, v in kwargs.items()
                if k not in ("left_snr_db", "right_evidence_pct")}))
            return original_refine(curve, **kwargs)

        diagnostics = {}
        with patch.object(asymmetric, "refine_asymmetric_endpoints", capture_probe):
            original_track(y, int(sr), slot["candidate"], **slot["kwargs"],
                experimental_endpoints=True, experimental_left_snr_db=0.,
                experimental_right_evidence_pct=1e-12, diagnostics=diagnostics)
        slots[detail["chirp_id"]] = dict(
            auto_id=f"candidate-{detail['candidate_index']}", baseline=slot["baseline"],
            probe=probe or None, baseline_error=detail.get("diagnostics", {}).get("error"),
            probe_reason=diagnostics.get("stop_reason", "experimental_probe_unavailable"))
    enriched = copy.deepcopy(references)
    details = {d["chirp_id"]: d for d in report["details"]}
    for ref in enriched:
        ref["manual_snr_db"] = details[ref["manual_id"]].get("snr_max_db")
        t, f = np.asarray(ref["manual_points"], dtype=float).T
        times, freqs, evidence, _ = evidence_map(y, int(sr), t / 1000.)
        sample_t = np.unique(np.r_[t, np.linspace(t[0], t[-1],
                                      max(2, int(np.ceil((t[-1]-t[0]) * sr / 28000)) + 1))])
        values = RegularGridInterpolator((freqs, times), evidence, bounds_error=False,
            fill_value=np.nan)(np.column_stack([np.interp(sample_t, t, f)*1000, sample_t/1000]))
        ref["evidence_samples"] = [[float(a), float(b) if np.isfinite(b) else None]
                                   for a, b in zip(sample_t, values)]
    return dict(references=enriched, slots=slots, candidates=report["per_file"][0]["candidates"])


def _replay_slot(slot, config):
    from bat_analysis.asymmetric_endpoints import refine_asymmetric_endpoints
    reason = None
    if config["configuration_id"] == "baseline":
        return slot["baseline"], slot["baseline_error"], reason
    probe = slot["probe"]
    if not probe:
        return None, None, slot["probe_reason"]
    p = config["parameters"]
    curve, diag = refine_asymmetric_endpoints(probe["curve"], **probe["kwargs"],
        left_snr_db=p["experimental_left_snr_db"],
        right_evidence_pct=p["experimental_right_evidence_pct"])
    return curve, None, diag["stop_reason"]


def replay(prepared, config):
    items = []
    for ref in prepared["references"]:
        slot = prepared["slots"].get(ref["manual_id"])
        item = dict(wav_id=ref["wav_id"], manual_id=ref["manual_id"],
                    configuration_id=config["configuration_id"], match_status="unmatched",
                    match_reason="no_detector_candidate")
        if slot:
            curve, error, reason = _replay_slot(slot, config)
            if error:
                item.update(match_status="evaluation_failed", match_reason=error)
            else:
                item.update(auto_id=slot["auto_id"], match_status="matched" if curve is not None
                    else "tracking_failed", match_reason=reason if curve is None else None)
                if curve is not None:
                    item["auto_points"] = _points(curve)
        items.append(item)
    return items


def negative_counts(prepared, configs):
    result = {}
    for config in configs:
        outputs = [_replay_slot(slot, config) for slot in prepared["slots"].values()]
        result[config["configuration_id"]] = dict(
            false_tracks=sum(curve is not None for curve, error, reason in outputs),
            evaluation_failed=sum(error is not None for curve, error, reason in outputs))
    return result


def summarize(rows):
    """Compare every candidate on baseline-matched common references, report losses."""
    keys = lambda r: (r["wav_id"], r["manual_id"])
    baseline = {keys(r): r for r in rows if r["configuration_id"] == "baseline"}
    result = {}
    for config in sorted({r["configuration_id"] for r in rows}):
        selected = [r for r in rows if r["configuration_id"] == config]
        common = [r for r in selected if r["match_status"] == "matched"
                  and baseline[keys(r)]["match_status"] == "matched"]
        losses = sum(baseline[keys(r)]["match_status"] == "matched"
                     and r["match_status"] != "matched" for r in selected)
        failures = sum(r["match_status"] == "evaluation_failed" for r in selected)
        gains = sum(baseline[keys(r)]["match_status"] != "matched"
                    and r["match_status"] == "matched" for r in selected)
        group = dict(references=len(selected), matched=sum(r["match_status"] == "matched" for r in selected),
            common_matched=len(common), lost_matches=losses, new_matches=gains,
            evaluation_failed=failures, eligible=not losses and not failures and bool(common))
        for edge in ("start", "end"):
            field = f"{edge}_distance_khz_eq"
            values = [r[field] for r in common]
            base = [baseline[keys(r)][field] for r in common]
            group[edge] = dict(mean=float(np.mean(values)) if values else None,
                baseline_common_mean=float(np.mean(base)) if base else None,
                mean_delta=float(np.mean(np.asarray(values)-base)) if values else None,
                percentiles={str(q): float(np.percentile(values, q)) for q in (50,90,95,99,100)}
                    if values else {})
        group["mean_coverage_delta"] = float(np.mean([r["coverage_fraction"] -
            baseline[keys(r)]["coverage_fraction"] for r in common])) if common else None
        group["mean_follow_delta"] = float(np.mean([r["score_follow"] -
            baseline[keys(r)]["score_follow"] for r in common])) if common else None
        group["eligible"] = bool(group["eligible"] and group["mean_coverage_delta"] >= -1e-12
                                 and group["mean_follow_delta"] >= -1e-12)
        result[config] = group
    return result


def shortlist(summary):
    candidates = {k: v for k, v in summary.items() if k != "baseline" and v["eligible"]}
    def best(edge):
        return min(candidates, key=lambda k: (candidates[k][edge]["mean"], k)) if candidates else None
    pareto = [k for k, v in candidates.items() if not any(
        w["start"]["mean"] <= v["start"]["mean"] and w["end"]["mean"] <= v["end"]["mean"]
        and (w["start"]["mean"] < v["start"]["mean"] or w["end"]["mean"] < v["end"]["mean"])
        for w in candidates.values())]
    return dict(best_start=best("start"), best_end=best("end"), pareto=sorted(pareto),
                rule="no match loss/evaluation error or mean coverage/following regression")


def run(data, wav_root, output, processing_root, *, left=LEFT_GRID, right=RIGHT_GRID,
        use_cache=True, verify_cache=False):
    """No automatic validation/test discovery; only development is admissible."""
    from .chirp_scores import _relative_wav
    references = data["references"]
    negatives = data.get("negatives", [])
    if not references or any(r.get("partition") != "development" for r in references):
        raise ValueError("sweep accepts only explicitly frozen development references")
    identity = [(r["wav_id"], r["manual_id"]) for r in references]
    if len(set(identity)) != len(identity):
        raise ValueError("duplicate manual identity")
    if any(n.get("partition") != "development" or n.get("review_status") != "no_chirp"
           for n in negatives):
        raise ValueError("negatives require explicit development/no_chirp provenance")
    build_exchange(dict(source=data["source"], references=references,
        configurations=[dict(configuration_id="baseline")], associations=[dict(
            wav_id=r["wav_id"], manual_id=r["manual_id"], configuration_id="baseline",
            match_status="unmatched") for r in references]))
    root, output = Path(wav_root).resolve(), Path(output).resolve()
    if output == root or output.is_relative_to(root):
        raise ValueError("output must be outside the input WAV root")
    fingerprint = code_fingerprint(processing_root)
    configs = configurations(left, right)
    for config in configs:
        config.update(detector_version=fingerprint, baseline_options=BASE_OPTIONS)
    groups = {}
    for ref in references:
        path = _relative_wav(ref["wav_path"])
        full = (root / path).resolve()
        if not full.is_relative_to(root):
            raise ValueError("WAV escapes input root")
        groups.setdefault(path, []).append(ref)
    negative_paths = {}
    for negative in negatives:
        path = _relative_wav(negative["wav_path"])
        if path in groups or path in negative_paths:
            raise ValueError("duplicate or contradictory negative WAV")
        full = (root / path).resolve()
        if not full.is_relative_to(root):
            raise ValueError("negative WAV escapes input root")
        negative_paths[path] = negative
        groups[path] = []
    all_refs, associations, receipts = [], [], []
    negative_results = []
    for path, refs in sorted(groups.items()):
        refs = sorted(refs, key=lambda r: (r["wav_id"], r["manual_id"]))
        key = cache_key(root / path, refs or [negative_paths[path]], fingerprint)
        prepared = load_cache(output / "cache", key) if use_cache else None
        hit = prepared is not None
        if prepared is None:
            prepared = prepare_wave(root / path, refs)
            if cache_key(root / path, refs or [negative_paths[path]], fingerprint) != key:
                raise RuntimeError("input WAV changed during preparation")
            if use_cache:
                save_cache(output / "cache", key, prepared)
        elif verify_cache:
            fresh = prepare_wave(root / path, refs)
            assert_same_preparation(prepared, fresh)
            for config in configs:
                if replay(prepared, config) != replay(fresh, config):
                    raise RuntimeError("cache/recalculation trajectory mismatch")
        all_refs.extend(prepared["references"])
        if refs:
            for config in configs:
                associations.extend(replay(prepared, config))
        else:
            negative_results.append(dict(**negative_paths[path],
                configurations=negative_counts(prepared, configs)))
        receipts.append(dict(wav_path=path, key=key, cache_hit=hit,
                             detector_candidates=prepared["candidates"]))
    exchange = dict(source=dict(data["source"], sweep_version=VERSION,
        matching_policy="DSP square_normals_v1 candidate matching; fixed before trimming",
        code_fingerprint=fingerprint), references=all_refs, configurations=configs,
        associations=associations)
    rows, _ = build_exchange(exchange)
    export_exchange(exchange, output)
    metrics = summarize(rows)
    for config, metric in metrics.items():
        metric["negative_false_tracks"] = sum(n["configurations"][config]["false_tracks"]
                                              for n in negative_results)
        metric["negative_evaluation_failed"] = sum(n["configurations"][config]["evaluation_failed"]
                                                   for n in negative_results)
    baseline_negative = metrics["baseline"]["negative_false_tracks"]
    for metric in metrics.values():
        metric["eligible"] = bool(metric["eligible"] and not metric["negative_evaluation_failed"]
                                  and metric["negative_false_tracks"] <= baseline_negative)
    summary = dict(version=VERSION, configurations=metrics, shortlist=shortlist(metrics), cache=receipts,
                   negatives=negative_results, negative_wav_count=len(negative_results),
                   configuration_count=len(configs), reference_count=len(all_refs),
                   selection="exploratory; no production threshold selected")
    (output / "sweep_summary.json").write_text(json.dumps(summary, indent=2, allow_nan=False), encoding="utf-8")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("wav_root", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--processing-root", type=Path, required=True)
    parser.add_argument("--no-cache", action="store_true")
    parser.add_argument("--verify-cache", action="store_true")
    args = parser.parse_args()
    sys.path.insert(0, str(args.processing_root.resolve()))
    run(json.loads(args.source.read_text(encoding="utf-8")), args.wav_root, args.output,
        args.processing_root, use_cache=not args.no_cache, verify_cache=args.verify_cache)


if __name__ == "__main__":
    main()
