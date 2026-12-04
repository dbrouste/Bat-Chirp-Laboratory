"""D03.1a: read-only, explicit-source reference inventory; no cohort assignment."""
from __future__ import annotations

import argparse
from collections import Counter
import json
import hashlib
from pathlib import Path

from .dataset import stable_hash
from .dataset_builder import (chirp_counts, sha256_file, validate_manual_curves,
                              verify_annotation_format, wav_path_for_entry)

SCHEMA = "d03-inventory-v1"


def import_references(root: Path, annotations: list[Path], *, previous: dict | None = None,
                      excluded_manifest: Path | None = None) -> dict:
    """Inventory only explicitly supplied JSONs under root; never mutate inputs.

    Existing records absent from a later selection are retained. An optional old
    manifest excludes reserved sessions/paths before hashing audio, and excludes
    audio duplicates by its stored hash. It never opens reserved dataset files.
    """
    root = root.resolve()
    if not root.is_dir():
        raise ValueError("source root must be a directory")
    if previous is not None and previous.get("schema") != SCHEMA:
        raise ValueError("unsupported previous inventory schema")
    if previous is not None and previous.get("source_root") != str(root):
        raise ValueError("source root changed; explicit relocation reconciliation required")
    old = {r["wav_id"]: r for r in (previous or {}).get("records", [])}
    records = dict(old)
    rejected, duplicates, excluded = [], [], []
    reserved_paths, reserved_sessions, reserved_hashes = set(), set(), set()
    if excluded_manifest is not None:
        import csv
        with excluded_manifest.open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                if row.get("partition") != "test":
                    continue
                reserved_paths.add(Path(row["source_wav"]).resolve())
                reserved_sessions.add(row["session"])
                reserved_hashes.add(row["wav_sha256"])
    if any(r["session"] in reserved_sessions or r["wav_sha256"] in reserved_hashes
           or (root / r["relative_wav"]).resolve() in reserved_paths
           for r in old.values()):
        raise ValueError("previous inventory contains reserved references; reconcile separately")
    # A JSON/source path identifies a recording; content hashes identify copies.
    claimed = {}
    conflicting = set()
    counts = Counter()
    for annotation in sorted({p.resolve() for p in annotations}):
        if not annotation.is_relative_to(root):
            raise ValueError("annotation outside source root")
        session = annotation.parent.relative_to(root).as_posix()
        if session in reserved_sessions:
            excluded.append({"path": annotation.relative_to(root).as_posix(),
                             "reason": "reserved session"})
            continue
        try:
            raw = annotation.read_bytes()
            payload = json.loads(raw.decode("utf-8-sig"))
            verify_annotation_format(payload, annotation)
        except (ValueError, OSError, UnicodeError) as exc:
            rejected.append({"path": annotation.relative_to(root).as_posix(), "reason": str(exc)})
            continue
        for name, entry in sorted(payload["files"].items()):
            label = f"{annotation.relative_to(root).as_posix()}:{name}"
            try:
                if not isinstance(entry, dict):
                    raise ValueError("WAV entry must be an object")
                wav = wav_path_for_entry(annotation.parent, name, root)
                if wav in reserved_paths:
                    excluded.append({"path": label, "reason": "reserved WAV path"})
                    continue
                manual, pending, automatic = chirp_counts(entry)
                validate_manual_curves(entry, name)
                refs, ids = [], set()
                for chirp in entry.get("chirps", []):
                    if not isinstance(chirp, dict) or chirp.get("source") != "manual" or chirp.get("status") != "validated":
                        continue
                    cid = chirp.get("chirp_id")
                    if isinstance(cid, bool) or not isinstance(cid, (int, str)) or cid == "":
                        raise ValueError("validated manual chirp needs stable chirp_id")
                    identity = stable_hash(cid)
                    if identity in ids:
                        raise ValueError("duplicate chirp_id")
                    ids.add(identity)
                    points = [{"t_ms": float(p["t_ms"]), "f_khz": float(p["f_khz"])}
                              for p in chirp["points"]]
                    if any(p["t_ms"] < 0 or p["f_khz"] <= 0 for p in points):
                        raise ValueError("negative time or non-positive frequency")
                    if any(b["t_ms"] <= a["t_ms"] for a, b in zip(points, points[1:])):
                        raise ValueError("manual trajectory times must strictly increase")
                    refs.append({"chirp_id": cid, "points": points})
                negative = entry.get("review_status") == "no_chirp"
                if negative and (manual or pending):
                    raise ValueError("no_chirp conflicts with manual annotations")
                exhaustive = entry.get("annotation_exhaustive", False)
                if not isinstance(exhaustive, bool):
                    raise ValueError("annotation_exhaustive must be boolean")
                if not manual and not negative and not exhaustive:
                    raise ValueError("no validated manual reference or explicit coverage")
                relative = wav.relative_to(root).as_posix()
                wid = stable_hash(relative)
                if wid in claimed:
                    conflicting.add(wid)
                    raise ValueError("WAV claimed by multiple JSONs")
                audio_hash = sha256_file(wav)
                if audio_hash in reserved_hashes:
                    excluded.append({"path": label, "reason": "reserved audio duplicate"})
                    continue
                coverage = "negative" if negative else "exhaustive" if exhaustive else "partial"
                revision = stable_hash({"references": refs, "coverage": coverage})
                for ref in refs:
                    ref["reference_id"] = stable_hash([wid, ref["chirp_id"]])
                record = {"wav_id": wid, "relative_wav": relative, "session": session,
                          "source_json": annotation.relative_to(root).as_posix(),
                          "json_sha256": hashlib.sha256(raw).hexdigest(),
                          "wav_sha256": audio_hash, "annotation_revision": revision,
                          "coverage": coverage, "validated_manual": manual,
                          "manual_not_validated": pending, "automatic_proposals": automatic,
                          "references": refs, "partition": "unassigned"}
                prior = old.get(wid)
                if prior and prior["wav_sha256"] != audio_hash:
                    raise ValueError("WAV bytes changed at stable source path")
                claimed[wid] = annotation
                records[wid] = record
            except (ValueError, TypeError, KeyError, OSError, OverflowError) as exc:
                rejected.append({"path": label, "reason": str(exc)})
    # Refuse all competing claims rather than choosing a JSON by sort order.
    for wid in conflicting:
        records.pop(wid, None)
        if wid in old:
            records[wid] = old[wid]
    for wid in set(claimed) - conflicting:
        prior = old.get(wid)
        status = ("added" if prior is None else "unchanged"
                  if prior["annotation_revision"] == records[wid]["annotation_revision"] else "modified")
        counts[status] += 1
    # Keep aliases and their annotations: conflicting labels must never disappear
    # by choosing one copy. Cohort construction later keeps duplicate audio together.
    first = {}
    for record in sorted(records.values(), key=lambda r: r["relative_wav"]):
        digest = record["wav_sha256"]
        if digest in first:
            duplicates.append({"wav_id": record["wav_id"], "duplicate_of": first[digest]})
        else:
            first[digest] = record["wav_id"]
    return {"schema": SCHEMA, "source_root": str(root),
            "records": sorted(records.values(), key=lambda r: r["relative_wav"]),
            "summary": {**{k: counts[k] for k in ("added", "modified", "unchanged")},
                        "retained_unselected": len(set(old) - (set(claimed) - conflicting)),
                        "duplicate_audio": len(duplicates), "rejected": len(rejected),
                        "excluded": len(excluded)},
            "duplicates": duplicates, "rejected": rejected, "excluded": excluded}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--annotation", type=Path, action="append", required=True)
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--excluded-manifest", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    # A fresh output keeps every previous inventory and source intact.
    if args.output.resolve().is_relative_to(args.source.resolve()):
        parser.error("output must be outside source")
    try:
        previous = json.loads(args.previous.read_text(encoding="utf-8")) if args.previous else None
        result = import_references(args.source, args.annotation, previous=previous,
                                   excluded_manifest=args.excluded_manifest)
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(result, stream, indent=2, ensure_ascii=False, allow_nan=False)
            stream.write("\n")
    except (ValueError, OSError, KeyError, TypeError) as exc:
        parser.exit(2, f"Error: {exc}\n")
    print(json.dumps(result["summary"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
