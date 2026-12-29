Synthetic benchmark. Code lives in `scitrace/bench/`; run it with `uv run scitrace bench`.

- `generate.py` builds bundles of workbooks with known group data and a short fake manuscript PDF.
- `inject.py` applies labelled anomalies (dup_sequence, affine_copy, reordered_copy,
  transposed_block, derived_column, renamed_sample, duplicate_id, stale_cached) and writes
  `ground_truth.json`.
- `evaluate.py` runs ingest and the engines, then scores each detector (precision, recall,
  localization by range overlap) and counts reportable findings on clean bundles.

Results land in `results/<run>/benchmark_results.json` (git-ignored).
