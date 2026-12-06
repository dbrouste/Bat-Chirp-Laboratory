"""Single-worker D04 window grid. Run with Python 3.13 -B."""
import argparse
import ast
import csv
import hashlib
import importlib.util
import inspect
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from collections import defaultdict
from unittest.mock import patch

os.environ.update(OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1")
import numpy as np
import scipy
from scipy.interpolate import RegularGridInterpolator
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
DSP_COMMIT = "a8b367e0340670e1d54ddc55df170c97c3a9e9dc"
BASE_COMMIT = "93ffbad"
LEFT = (6, 8, 10, 12, 14, 16)
RIGHT = (10, 20, 30, 40, 50, 60)
HORIZONS = range(1, 9)
CONTROLS = ("baseline", "d04-window-10", "W10_anchor06")
SEALS = {
    "frozen": "7f0cbcc9810165d3826e023b80479c4e50429e3cb50084eb2ff7bb9066c1a449",
    "window": "5d149fe38fd65618d71b02d6fbec29d90c9f8036fa7b5c85c8a1b58b49e7b28a",
    "guard": "5855d00b6e9f47072a50959ff7b2abc1df311297e49e4c7bba7c489ffe3c85db",
}
OPTIONS = dict(n_fft=None, hop=None, use_broad_seed=True, complete_ends=True,
               trim_echo_rebound=True, subbin_refine=True, refine_endpoints=False)
PROBE = dict(OPTIONS, experimental_endpoints=True, trim_weak_tail=False)
METRICS = ("start_distance_khz_eq", "end_distance_khz_eq", "coverage_fraction", "score_follow")


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save(path, value):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, allow_nan=False, separators=(",", ":")), encoding="utf-8")
    try:
        tmp.replace(path)
    except PermissionError:
        time.sleep(.1)
        tmp.replace(path)


def resume_protocol(args, protocol):
    """Accept an older checkpoint namespace after progress-only code changes."""
    if args.resume_worker is None:
        return protocol
    old = load(args.output / "protocol.json")

    def scientific_source(path):
        nodes = ast.parse(path.read_text(encoding="utf-8-sig")).body
        return {n.name: ast.dump(n) for n in nodes
                if isinstance(n, ast.FunctionDef) and n.name not in
                {"main", "save", "resume_protocol", "run"}}

    require(sha(args.resume_worker) == old["source"][0] and
            scientific_source(args.resume_worker) == scientific_source(Path(__file__)) and
            dict(protocol, source=old["source"]) == old and
            protocol["source"][1:] == old["source"][1:],
            "Checkpoint resume source changed")
    return old


def inside(root, name):
    path = (root / name).resolve()
    require(path.is_relative_to(root), "Path escapes declared input root")
    return path


def bind(name, file, *, package=False):
    search = [str(file.parent)] if package else None
    spec = importlib.util.spec_from_file_location(name, file, submodule_search_locations=search)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def verify_sources(args):
    for label, folder, name in (
        ("frozen", args.frozen, "sealed_results.json"),
        ("window", args.window, "seal.json"),
        ("guard", args.guard, "seal.json"),
    ):
        path = folder / name
        require(sha(path) == SEALS[label], f"{label} seal mismatch")
        manifest = load(path)
        files = manifest["files"] if label == "frozen" else manifest
        for file, expected in files.items():
            if label == "frozen" and (file.endswith(".log") or file.endswith(".pid")):
                continue  # Execution traces are outside the frozen data inputs.
            require(sha(inside(folder, file)) == expected, f"{label} sealed file mismatch")
    require(load(args.frozen / "COMPLETE.json")["sealed_results_sha256"] == SEALS["frozen"],
            "Frozen completion seal mismatch")

    def git(*command):
        return subprocess.check_output(
            ["git", "-c", f"safe.directory={args.dsp.as_posix()}", "-C", str(args.dsp), *command],
            text=True).strip()

    require(git("rev-parse", "HEAD") == DSP_COMMIT, "Incorrect DSP commit")
    require(not git("status", "--porcelain", "--untracked-files=all",
                    "--", "bat_analysis", "benchmark"), "Modified DSP package")
    for name in ("bat_analysis", "benchmark"):
        bind(name, args.dsp / name / "__init__.py", package=True)
    current = ROOT / "laboratory/chirp_scores.py"
    prior = args.prior / "laboratory/chirp_scores.py"
    require(current.read_text(encoding="utf-8").rstrip() ==
            prior.read_text(encoding="utf-8").rstrip(), "A02 scoring source changed")
    for name in ("__init__.py", "geometry.py"):
        path = ROOT / "chirp_geometry" / name
        if path.exists():
            require(path.read_text(encoding="utf-8").rstrip() ==
                    (args.prior / "chirp_geometry" / name).read_text(encoding="utf-8").rstrip(),
                    "A02 geometry source changed")


def capture_profile(refiner, curve, **kwargs):
    grids = kwargs["freqs_hz"], kwargs["times_s"]
    points = curve[:, [1, 0]]
    evidence, snr = (RegularGridInterpolator(grids, kwargs[name], bounds_error=False,
                                             fill_value=np.nan)(points)
                     for name in ("evidence", "snr_db"))
    finite = evidence[np.isfinite(evidence)]
    maximum = float(finite.max()) if len(finite) else 0.0
    anchor = kwargs["anchor_time_s"]
    result, diag = refiner(curve, **kwargs)
    if diag["evidence_max"] is not None:
        require(diag["evidence_max"] == maximum, "Evidence denominator mismatch")
    return (curve, evidence, snr, anchor, kwargs["min_points"],
            kwargs["min_duration_s"], maximum), result, diag


def replay(module, profile, left, right):
    """Use the exact sealed refiner with its original bilinear samples."""
    curve, evidence, snr, anchor, minimum, duration, maximum = profile
    axes = np.array([0., 1.])
    placeholder = np.zeros((2, 2))
    profiles = iter((evidence, snr))
    with patch.object(module, "RegularGridInterpolator",
                      lambda *a, **kw: lambda points: next(profiles)):
        return module.refine_asymmetric_endpoints(
            curve, times_s=axes, freqs_hz=axes, evidence=placeholder, snr_db=placeholder,
            anchor_time_s=anchor, left_snr_db=left, right_evidence_pct=right,
            min_points=minimum, min_duration_s=duration)


def probe(track, module, y, sr, candidate, horizon, verify):
    profile = None
    original = module.refine_asymmetric_endpoints

    def hook(curve, **kwargs):
        nonlocal profile
        profile, result, diag = capture_profile(original, curve, **kwargs)
        return result, diag

    def direct(left, right):
        diag = {}
        result = track(y, sr, candidate, **PROBE, right_lookahead_frames=horizon,
                       experimental_left_snr_db=left, experimental_right_evidence_pct=right,
                       diagnostics=diag)
        return result, diag

    with patch.object(module, "refine_asymmetric_endpoints", hook):
        result, diag = direct(LEFT[0], RIGHT[0])
    if profile is not None:
        replayed, replay_diag = replay(module, profile, LEFT[0], RIGHT[0])
        require(np.array_equal(result, replayed) and
                replay_diag == diag["experimental_endpoint_refinement"], "Replay mismatch")
    if verify:
        for left in LEFT:
            for right in RIGHT:
                result, diag = direct(left, right)
                if profile is None:
                    require(result is None and "experimental_endpoint_refinement" not in diag,
                            "Unexpected direct pre-threshold path")
                else:
                    replayed, replay_diag = replay(module, profile, left, right)
                    require(np.array_equal(result, replayed) and
                            replay_diag == diag["experimental_endpoint_refinement"],
                            "Direct tracker disagrees with replay")
    return profile


def points(curve):
    return None if curve is None else (curve[:, :2] * [1000., .001]).tolist()


def anchor06(curve, anchor_ms, grids):
    """Reproduce the sealed Anchor06 weak-tail variant before rebound trim."""
    if len(curve) < 12:
        return curve
    t, f = grids["times_s"], grids["freqs_hz"]

    def nearest(axis, positions):
        idx = np.clip(np.searchsorted(axis, positions), 0, len(axis) - 1)
        prev = np.maximum(idx - 1, 0)
        return np.where(abs(axis[prev] - positions) < abs(axis[idx] - positions), prev, idx)

    rows = nearest(f, curve[:, 1])
    cols = nearest(t, curve[:, 0])
    neighbors = np.clip(rows[:, None] + [-1, 0, 1], 0, len(f) - 1)
    p = np.max(grids["stft_power"][neighbors, cols[:, None]], axis=1)
    snr = np.max(grids["snr_db"][neighbors, cols[:, None]], axis=1)
    weak = 10 * np.log10(np.maximum(p, 1e-30) / max(float(p.max()), 1e-30)) < -22
    supported = np.flatnonzero((snr >= 10) & ~weak)
    n = len(curve)
    minimum = max(8, int(np.ceil(n * (1. - .45))))
    last = int(supported[-1]) + 1 if len(supported) else 0
    keep = max(last, minimum) if n - last >= 4 else n
    late = max(minimum, int(np.argmax(p)) + 1,
               int(np.searchsorted(curve[:, 0] * 1000, anchor_ms + .6 - 1e-9)))
    for i in range(late, n - 4):
        if np.all(weak[i:i+4]) and np.any(~weak[i+4:]):
            keep = min(keep, i)
            break
    return curve[:keep]


def witnesses(track, confidence, y, sr, candidate, historical):
    dense = {}
    original = confidence.trim_weak_right_tail

    def capture(curve, **kwargs):
        dense.update(curve=curve, grids=kwargs)
        return original(curve, **kwargs)

    global_curve = points(track(y, sr, candidate, **OPTIONS, right_lookahead_frames=None))
    diag = {}
    with patch.object(confidence, "trim_weak_right_tail", capture):
        window = points(track(y, sr, candidate, **OPTIONS, right_lookahead_frames=4,
                              diagnostics=diag))
    require(global_curve == historical["baseline"] and window == historical["local"],
            "Exact global or W10 trajectory mismatch")
    anchor = None
    if dense:
        seed = candidate["time_mid"]
        coarse = candidate.get("coarse_seed_time_s")
        frequency = candidate.get("broad_fm_seed_freq_hz")
        if coarse is not None and frequency is not None and np.isfinite([coarse, frequency]).all():
            seed = coarse
        anchor_ms = seed * 1000 + diag["anchor_time_offset_ms"]
        anchor = points(confidence.trim_rebound_echo_tail(
            anchor06(dense["curve"], anchor_ms, dense["grids"])))
    require((anchor is None) == (window is None), "Anchor06 witness support mismatch")
    return global_curve, window, anchor


def write_profiles(path, profiles):
    arrays = {}
    for aid, profile in profiles.items():
        if profile is None:
            continue
        curve, evidence, snr, anchor, minimum, duration, maximum = profile
        arrays[aid] = np.column_stack((curve, evidence, snr))
        arrays[aid + "_meta"] = np.array([anchor, minimum, duration, maximum])
    tmp = path.with_suffix(".tmp")
    with tmp.open("wb") as stream:
        np.savez_compressed(stream, **arrays)
    tmp.replace(path)


def read_profiles(path):
    with np.load(path, allow_pickle=False) as arrays:
        for aid in arrays.files:
            if aid.endswith("_meta"):
                continue
            x = arrays[aid]
            anchor, minimum, duration, maximum = arrays[aid + "_meta"]
            yield aid, (x[:, :3], x[:, 3], x[:, 4], anchor, int(minimum), duration, maximum)


def read_tables(folder):
    with (folder / "chirp_scores.csv").open(encoding="utf-8", newline="") as stream:
        rows = {(r["wav_id"], r["manual_id"], r["configuration_id"]): r
                for r in csv.DictReader(stream)}
    exchange = load(folder / "chirp_trajectories.json")
    curves = {(r["wav_id"], str(r["manual_id"]), r["configuration_id"]): r
              for r in exchange["trajectories"]}
    return rows, curves, exchange


def identity(ref):
    return ref["wav_id"], str(ref["manual_id"])


def duration_ms(curve):
    return 0. if curve is None else curve[-1][0] - curve[0][0]


def verify_score(scores, ref, curve, old):
    peak = scores._evidence_peak(ref.get("evidence_samples"), *scores._curve(ref["manual_points"]))
    calculated = scores.score_pair(ref["manual_points"], curve, peak=peak)
    for field in METRICS:
        val = calculated.get(field)
        require((val is None and old[field] == "") or
                (val is not None and old[field] != "" and abs(val - float(old[field])) < 1e-10),
                "Historical A02 metric mismatch")


def run(args, status):
    status("verify", 0, 396)
    verify_sources(args)
    from bat_analysis import asymmetric_endpoints as endpoints, ridge_confidence as confidence
    from bat_analysis.detection import detect_candidates_snr_blobs
    from bat_analysis.reassignment_tracking import track_reassigned_candidate as track, track_reassigned_ridge
    from laboratory import chirp_scores as scores
    from laboratory.endpoint_sweep import load_cache, code_fingerprint

    require(inspect.signature(track_reassigned_ridge).parameters["right_lookahead_frames"].default == 4,
            "Unexpected tracker default")
    frozen = load(args.frozen / "input_development.json")
    sweep = load(args.frozen / "results/sweep_summary.json")
    receipts = sweep["cache"]
    refs = defaultdict(list)
    require(len(frozen["references"]) == 795 and len(frozen["negatives"]) == 318,
            "Incorrect frozen counts")
    for ref in frozen["references"]:
        refs[ref["wav_path"]].append(ref)
    negative = {r["wav_path"]: r for r in frozen["negatives"]}
    require(all(r["partition"] == "development"
                for r in frozen["references"] + frozen["negatives"]) and
            all(r["review_status"] == "no_chirp" for r in negative.values()) and
            not set(refs) & set(negative) and len(negative) == 318 and
            len(receipts) == 396 and len({r["key"] for r in receipts}) == 396 and
            {r["wav_path"] for r in receipts} == set(refs) | set(negative),
            "Invalid frozen development scope")
    win_rows, win_curves, exchange = read_tables(args.window)
    guard_rows, guard_curves, _ = read_tables(args.guard)
    fp = code_fingerprint(args.dsp)
    require(exchange["source"]["processing_delivery"] == DSP_COMMIT and
            exchange["source"]["code_fingerprint"] ==
            load(args.window / "protocol.json")["source_fingerprint"] and
            SEALS["window"] in load(args.guard / "protocol.json")["source_seals"].values(),
            "Historical witness provenance mismatch")
    negative_counts = {r["wav_path"]: r["configurations"]
                       for r in load(args.window / "negative_counts.json")}
    keys = {}
    cache_root = args.output / "cache"
    cache_root.mkdir(exist_ok=True)
    source_files = [Path(__file__), ROOT / "laboratory/chirp_scores.py",
                    *sorted((ROOT / "chirp_geometry").glob("*.py"))]
    protocol = dict(dsp=DSP_COMMIT, fingerprint=fp,
                    historical_fingerprint=exchange["source"]["code_fingerprint"],
                    controls=OPTIONS, probe=PROBE,
                    source=[sha(p) for p in source_files], seals=SEALS,
                    python=sys.version, numpy=np.__version__, scipy=scipy.__version__,
                    soundfile=sf.__version__)
    checkpoint_protocol = resume_protocol(args, protocol)
    protocol_hash = hashlib.sha256(json.dumps(checkpoint_protocol, sort_keys=True).encode()).hexdigest()
    if args.resume_worker is None:
        save(args.output / "protocol.json", protocol)
    input_digests = exchange["source"]["wav_sha256"]
    for rec in receipts:
        path = rec["wav_path"]
        refs_here = [negative[path]] if path in negative else refs[path]
        digest = sha(inside(args.wav_root, path))
        require(all(r["wav_sha256"] == digest == input_digests[r["wav_id"]] for r in refs_here),
                "Frozen WAV checksum mismatch")
        keys[path] = hashlib.sha256(
            f"{rec['key']}:{digest}:{protocol_hash}".encode()).hexdigest()
        status("verify", len(keys), 396)
    first = [next(r for r in receipts if (r["wav_path"] in negative) == flag
                  and r["detector_candidates"] > 0) for flag in (False, True)]
    order = first + [r for r in receipts if r not in first]
    total_candidates = total_witnesses = completed = 0
    wave_records = []
    for index, rec in enumerate(order):
        path, key = rec["wav_path"], rec["key"]
        require(re.fullmatch("[0-9a-f]{64}", key), "Invalid frozen cache key")
        folder = cache_root / keys[path]
        folder.mkdir(exist_ok=True)
        prepared = load_cache(args.frozen / "results/cache", key)
        require(prepared is not None, "Invalid frozen cache receipt")
        saved = load(args.window / (key + ".json"))
        is_negative = path in negative
        references = [] if is_negative else prepared["references"]
        if not is_negative:
            require({identity(r) for r in references} == {identity(r) for r in refs[path]},
                    "Frozen reference identities changed")
        candidates = saved["scored_candidates"]
        slots = {str(k): v["auto_id"] for k, v in prepared["slots"].items()} if not is_negative else {}
        selected = set(candidates)
        count = rec["detector_candidates"]
        require(count == saved["detector_candidates"] == prepared["candidates"] and
                saved["negative"] == is_negative and selected ==
                ({f"candidate-{i}" for i in range(count)} if is_negative else set(slots.values())),
                "Frozen candidate IDs changed")
        total_candidates += count
        total_witnesses += len(selected)
        control_path = folder / "controls.json"
        horizon_paths = [folder / f"h{h}.npz" for h in HORIZONS]
        if not control_path.exists() or not all(p.exists() for p in horizon_paths):
            y, sr = sf.read(inside(args.wav_root, path), always_2d=True)
            y = y.mean(axis=1)
            detected = detect_candidates_snr_blobs(y, int(sr), slope_filter_mode="adaptive_v4")
            require(len(detected) == count, "Adaptive V4 candidate count mismatch")
            autos = {aid: detected[int(aid.removeprefix("candidate-"))] for aid in sorted(selected)}
        if control_path.exists():
            controls = load(control_path)
        else:
            controls = {aid: witnesses(track, confidence, y, int(sr), candidate, candidates[aid])
                        for aid, candidate in autos.items()}
            if is_negative:
                for j, label in enumerate(CONTROLS[:2]):
                    historical = negative_counts[path][label]
                    require(historical["evaluation_failed"] == 0 and
                            historical["false_tracks"] == sum(c[j] is not None for c in controls.values()),
                            "Historical confirmed-negative count mismatch")
            save(control_path, controls)
        for ref in references:
            aid = slots.get(str(ref["manual_id"]))
            for j, label in enumerate(CONTROLS):
                k = (*identity(ref), label)
                curves, rows = (guard_curves, guard_rows) if j == 2 else (win_curves, win_rows)
                old = curves[k]
                curve = controls[aid][j] if aid else None
                require(old["auto_points"] == curve and old["manual_points"] == ref["manual_points"]
                        and old["auto_id"] == aid, "Sealed control trajectory or match mismatch")
                verify_score(scores, ref, curve, rows[k])
        for h, target in zip(HORIZONS, horizon_paths):
            if not target.exists():
                pilot = next(iter(autos), None) if index < 2 and h in (1, 4, 8) else None
                write_profiles(target, {
                    aid: probe(track, endpoints, y, int(sr), candidate, h, aid == pilot)
                    for aid, candidate in autos.items()
                })
            completed += 1
            status("tracking", completed, 396 * 8)
        wave_records.append((references, slots, is_negative, controls, horizon_paths))
    require((total_candidates, total_witnesses) == (5069, 1679), "Frozen candidate totals mismatch")
    return wave_records, exchange, protocol_hash


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("frozen", "wav-root", "window", "guard", "dsp", "prior", "reader", "output"):
        parser.add_argument("--" + name, required=True, type=lambda p: Path(p).resolve())
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--resume-worker", type=Path)
    args = parser.parse_args()
    require(sys.version_info[:2] == (3, 13), "Python 3.13 required")
    args.output.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    previous = {}

    def status(stage, completed, total, failures=0):
        previous.update(stage=stage, completed=completed, total=total, failures=failures,
                        elapsed_s=round(time.monotonic() - started, 1))
        save(args.output / "grid-status.json", previous)
        if failures or completed == total or completed == 0 or completed % 128 == 0:
            with (args.output / "grid-progress.log").open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(previous) + "\n")

    with (args.output / "grid.lock").open("a+b") as lock:
        import msvcrt
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        try:
            records, exchange, protocol_hash = run(args, status)
            from d04_window_grid_report import finish
            finish(args, records, exchange, protocol_hash, status)
        except Exception:
            status(previous["stage"], previous["completed"], previous["total"], failures=1)
            raise


if __name__ == "__main__":
    sys.modules["d04_window_grid"] = sys.modules[__name__]
    main()
