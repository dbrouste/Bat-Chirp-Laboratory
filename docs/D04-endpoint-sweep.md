# D04.1b — Reproducible endpoint sweep

Requires A02 and DSP D04.1a (`059d1082` or a compatible descendant).
No production default changes. The command only accepts explicitly exported
development references; it does not discover annotation directories or partitions.

```powershell
python -m laboratory.endpoint_sweep development.json WAV_ROOT OUTPUT --processing-root DSP_CHECKOUT
```

`OUTPUT` must be outside `WAV_ROOT`. `development.json` contains A02 `source`
and `references` (WAV/session/manual identities, normalized relative WAV path,
`partition: "development"`, exact manual points in ms/kHz, harmonic provenance).
The D04.1c producer must verify the frozen manifest, eligibility mask, independence
and input hashes before creating this export. Changing a label is not proof of
independence. No validation or reserved-test reference is admissible in this run.

An optional `negatives` list contains WAV/session identities and paths, partition
`development` and explicit `review_status: "no_chirp"`. These recordings are
exhaustively negative human controls. Positive WAV annotations remain partial:
unmatched candidates on them are never counted as false positives.

## Frozen computation and cache

Run the unchanged DSP detector and benchmark one-to-one candidate matcher once
per WAV. Baseline tracking uses the existing defaults (adaptive FFT/hop, broad
seed, completion and echo protections; square-normal matching). Associations are
fixed before threshold trimming, so disappearance cannot improve matching.
Manual annotations never seed tracking. Harmonics retain independent reference
identities and their A03/human provenance; no rank is inferred from a match.

Scoped instrumentation captures exact baseline trajectories and the inputs of
D04.1a's refiner after the fixed permissive probe and legacy guards. One probe is
built per automatically matched seed. Confirmed negative WAVs process all detector
seeds. Replay calls the same DSP refiner with the full original grids and dense
trajectory, not a reconstructed approximation. Instrumentation is always restored;
execution is serial, never concurrent threads in the same Python process.

Cache keys contain WAV bytes, reference/provenance content, all DSP/benchmark
source files, sweep/scoring/geometry source, dependency/Python versions and fixed
baseline options. Thresholds are excluded because the provisional inputs do not
depend on them. Compressed NPZ arrays use no pickle, with checksummed receipts.
Corrupt/missing caches are recomputed. `--verify-cache` rebuilds and compares all
captured arrays/metadata exactly, then compares replayed trajectories. `--no-cache`
disables reuse. Full local grids trade disk space for exact reproducibility.

Left 8–24 dB at 1 dB steps × right 10–90% at 5-point steps = 289 experiments plus
baseline. The crossed grid is deliberate: seed acceptance and minimum retained
support couple the two thresholds. Sorting is deterministic, including ties.

## Exports and interpretation

- A02 `chirp_scores.csv` and `chirp_trajectories.json`: every reference/configuration,
  exact curves, explicit unmatched/failed status, versions and CSV SHA-256.
- `sweep_summary.json`: common-reference mean start/end distances and deltas,
  median/P90/P95/P99/max, match losses/gains, coverage/following deltas and separate
  false-track counts on confirmed negatives, with cache receipts.
- Exploratory shortlist: best start, best end and Pareto configurations among
  variants without lost matches, evaluation errors, mean coverage/following loss
  or increased negative false-track count. No threshold is applied to production.
  Session/stratum analysis, uncertainty and visual review remain D04.1c/D04.2.

The A02 diagnostic Evidence peak uses one fixed D03-v1 map per manual reference
(Flattop 512/hop 28), sampled on its linear polyline at a uniform step no larger
than one hop plus original vertices. Earliest finite positive maximum wins ties;
missing samples remain missing. This diagnostic is independent of the D04 stopping
denominator, which uses each provisional automatic trajectory's own frozen maximum.
Inference stays entirely automatic.

Synthetic tests cover grid order, invalidation/corruption, cache/recalculation
equivalence, non-development rejection, explicit negatives versus partial labels,
lost references, shortlist selection and exact replay versus direct DSP tracking.
No real corpus result is implied by these tests.
