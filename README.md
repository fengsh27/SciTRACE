# SciTRACE

Scientific Traceability and Reproducibility Assessment: an agent that checks whether published
scientific claims are supported by the corresponding figures, source data, code, datasets and
references, documents discrepancies with evidence, and identifies results that cannot be assessed.

Phase I scope (see `docs/phase1_design.md`): data duplication and mathematical relationships,
randomness forensics, image duplication, citation verification. Python only; no R, no Docker.

## Setup

```bash
uv sync                      # Python 3.12 environment with dev tools
cp .env.example .env.claude  # then fill in the LLM gateway values
uv run scitrace --help
```

Citation checks query Crossref, OpenAlex, PubMed and Europe PMC. They work without any key;
optional values in a git-ignored `.env.scitrace` (see `.env.example`) move Crossref to its polite
pool (`CROSSREF_MAILTO`), add an OpenAlex key, and raise the NCBI rate limit (`NCBI_API_KEY`,
also read from `.env`). Every response is cached under `audit/cache/` with credentials stripped,
so a re-run of the same manuscript is free and `--offline` replays it without network.

## Usage

```bash
uv run scitrace ingest path/to/bundle --out audit/bundle_name   # manifest, checksums, read-only copy
uv run scitrace parse audit/bundle_name --show                   # manuscript -> parsed/document.json
uv run scitrace audit audit/bundle_name                          # all engines + LLM claim judge -> findings.tsv / .json
uv run scitrace audit audit/bundle_name --no-llm                 # deterministic engines only (no gateway calls)
uv run scitrace cite audit/bundle_name                           # reference identity only, as a table
uv run scitrace claims audit/bundle_name --limit 10              # LLM judge: is each citation sentence supported?
uv run scitrace verify audit/bundle_name                         # re-check the read-only originals
uv run scitrace bench --n 10                                     # synthetic benchmark, scores per detector
uv run scitrace llm-probe                                        # which protocol the gateway serves
uv run pytest                                                     # unit and integration tests
```

Audit directory layout after `audit`: `manifest.json`, `file_checksums.sha256`, `originals/`,
`parsed/cells.parquet` + `parsed/blocks.json`, `engine_results/*.json`, `findings.json`,
`findings.tsv`, `audit_summary.json`.

Detectors available: shared sequences (incl. transposed), reordered copies, affine and
sign-flipped copies, scattered high-precision shared values, duplicate identifiers and identical
records, formula graph and stale cached values, undeclared derived columns (M1); precision
screens, exact-target means and SDs, standardized-sequence reuse, and seed recovery for R,
Python and NumPy generators with F0 to F4 codes (M2); image panel duplication across and within
figures: identical, resized, flipped or rotated, cropped or shifted copies, and copy-move patches,
each with a side-by-side overlay under `image_comparisons/` (M3); reference identity: every
entry of the reference list resolved on up to four bibliographic services, with findings for
references nobody indexes (C5), DOIs that point elsewhere, wrong years, first authors, volumes or
pages, and retraction, correction and expression-of-concern notices (M4a); claim support: each
citation sentence is split into claims and judged against the cited work's full text (Europe PMC)
or abstract by the LLM, with every quoted passage verified by string match and codes C0 to C6
(M4b; needs the gateway, skipped under `--no-llm`). Manuscripts are parsed from PDF, JATS XML or
DOCX (S2).

A bundle is one directory per manuscript: `manuscript.pdf` and/or `manuscript.xml` (JATS) or
`manuscript.docx`, optional `supplementary/`, `source_data/`, and an optional `bundle.yaml`
that overrides file roles. With several manuscript formats present the most structured one is
parsed and the PDF supplies the embedded images.

Guiding principle: a discrepancy, an unexplained numerical pattern or an image similarity is
technical evidence with alternative explanations, never a statement about intent. Missing
material is reported as not assessable, not as a finding.
