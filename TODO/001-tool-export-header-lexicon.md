# TODO 001: Nested tool-export columns reported as duplicated data

Status: open. Raised 2026-12-30 after the M5 verifier run on PMC11615295 (docs/real_data_testing.md, run 7).
Area: `scitrace/engines/duplication.py` (DATA module), with a shared lexicon usable by `randomness.py`.

## Issue

The duplication engine reported two major discrepancies, DATA-001 and DATA-002, on the MaxQuant
proteomics tables in `41467_2024_54927_MOESM3_ESM.xlsx`: columns M, N and O of the "protein wt"
and "protein KO" sheets hold identical values over runs of 147 and 131 rows (242 and 241 shared
runs per block, 13 to 14 percent of each block).

The verifier recomputed the equalities (147/147 and 131/131 equal, slope 1.0, intercept 0.0),
then read the header row and refuted both findings. The columns are

- `Sequence coverage [%]`
- `Unique + razor sequence coverage [%]`
- `Unique sequence coverage [%]`

three definitions of one quantity, from broadest to strictest. For any protein group whose
peptides are all unique the three coincide by construction. Equal values are the expected output
of the tool, not repeated measurements.

## Analysis

- The engine was right about the cells and wrong about their meaning. It compares numeric
  vectors and has no notion that two headers describe nested or derived versions of one metric.
- This is the same family of false positive that produced the first 257,077-finding run
  (docs/real_data_testing.md, run 1): tool-export columns equal by construction (MaxQuant
  `Intensity` versus `Intensity L`, PANTHER `expected`, DESeq2 `stat = lfc / lfcSE`). The fixes
  so far (exactness to stored precision, sparse and low-entropy filters, aggregation per block
  pair, `same_header` and `axis_like` flags) addressed the arithmetic, not the header meaning.
- The verifier is not an adequate fix: it runs only on discrepancies, costs two to eight LLM
  calls per finding, and its verdicts vary slightly between runs. A predictable pattern should
  never reach it, and until it does the finding stands as a false alarm in `findings.tsv`.
- The randomness engine already has the right mechanism: `TOOL_STATISTIC_HEADERS` and
  `looks_like_tool_statistic` in `scitrace/engines/randomness.py` keep full-precision screens
  off DESeq2 and MaxQuant statistic columns. The duplication engine has no equivalent.

## Proposed fix

1. **Shared header lexicon** in a new `scitrace/engines/export_lexicon.py`:
   - groups of header patterns that are *nested or equal by definition* within one tool export,
     e.g. MaxQuant `Sequence coverage [%]` / `Unique + razor sequence coverage [%]` /
     `Unique sequence coverage [%]`; `Intensity` / `Intensity L` / `Intensity H` (single-label
     runs); `Peptides` / `Razor + unique peptides` / `Unique peptides`; `MS/MS count` variants;
   - pairs that are *derived by definition*, e.g. DESeq2 `stat` from `log2FoldChange` and
     `lfcSE`; `padj` from `pvalue`; PANTHER `expected` and `fold enrichment`; edgeR `logCPM`;
   - a tool-detection rule from the set of headers in a block (MaxQuant proteinGroups, DESeq2
     results, PANTHER overrepresentation, limma topTable) so that a pattern only fires for the
     tool it belongs to.
   - Move `TOOL_STATISTIC_HEADERS` there and have `randomness.py` import it.
2. **Use it in `duplication.py`**: before a column pair enters the sequence, reordered or affine
   detectors, look up both headers; a pair in one nested group (or a derived pair) is recorded
   in the engine output as `equal_by_construction` with the lexicon entry, and the template
   finding becomes `consistent` at informational severity ("MaxQuant nested coverage columns;
   equal whenever all peptides are unique"), never a discrepancy. Keep the numbers so the report
   still shows what was compared.
3. **Row-level check as a guard**: for nested groups the inequality direction is known
   (`Sequence coverage >= Unique + razor >= Unique`). If the data violate the ordering anywhere,
   do not apply the exemption and say why in the note; that keeps a mislabelled column visible.
4. **Mapper hook**: a `derived_var` declaration from the evidence map that names the two headers
   should have the same effect as a lexicon hit (already partly done for the `derived` detector;
   extend to `affine` and `sequence`).
5. **Tests and benchmark**: unit test with a synthetic MaxQuant-like sheet (three coverage
   columns, some rows equal, ordering respected) expecting a consistent finding and no
   discrepancy; a negative test where the ordering is violated expecting the discrepancy to
   stay; add `maxquant_coverage_columns` as a *clean* pattern to the benchmark generator so the
   precision check covers it. Re-run the three real audits and record the before/after counts
   in docs/real_data_testing.md.

## Acceptance

- DATA-001 and DATA-002 on PMC11615295 are `consistent` from the engine alone, with the lexicon
  entry quoted, without the verifier.
- Zero new misses on the synthetic benchmark (`scitrace bench --n 4 --seed 100`).
- `looks_like_tool_statistic` behaviour in the randomness engine unchanged (existing tests).

## Effort

About half a day: lexicon and detection rule (2 h), duplication integration and templates (2 h),
tests, real-data re-run and docs (2 h).
