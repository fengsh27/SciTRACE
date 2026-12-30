# SciTRACE Phase I: design and implementation plan (revision 2)

Status: approved 2026-12-28; M0, M1, S2, M2 and M3 implemented 2026-12-29 (see section 12 for what changed during implementation).

Revision history
- Rev 1 (2026-12-28, morning): figure reconstruction + data integrity, R bridge, Docker with GROBID.
- Rev 2 (2026-12-28, evening): scope changed by the project owner to randomness forensics, data duplication and mathematical relationships, image duplication and citation verification. Python-only stack. No R runtime and no Docker in Phase I. Tests whose reference implementations are R packages are wanted but deferred (section 11).

Decisions taken by the project owner
- R runtime: not a Phase I dependency. The forensic tests with R reference implementations are deferred, and will be implemented as Python ports validated against the R packages' test vectors.
- Academic use: AGPL and GPL components are acceptable.
- Execution: local only. Docker is not needed for any Phase I module and is reintroduced with computational reproducibility (Phase III).
- Bundle layout: one directory per manuscript with `manuscript.pdf`, optional `supplementary/`, `source_data/`.
- GROBID: acceptable as a Docker service, but not needed by the Phase I modules; it becomes an optional upgrade for reference and section parsing when Docker arrives.
- LLM access: through the institution's gateway configured in `.env.claude` (section 2.2).

---

## 1. Scope

**In scope for Phase I**

| # | Capability | Plan reference |
|---|---|---|
| S1 | Register an input bundle: manuscript PDF, supplementary PDF(s) and image files, source-data XLSX/CSV. Manifest with SHA-256, read-only originals, coverage inventory. | 3, 6.4 |
| S2 | Parse the manuscript with pure-Python tools into one format-agnostic Document: section text, figure captions with panel labels, embedded raster images with page coordinates, reference list, in-text citation markers and their sentences. Formats: PDF (PyMuPDF heuristics), JATS XML (PubMed Central / Europe PMC full text, structured), DOCX (python-docx). When several formats are present the most structured one is primary and the PDF supplies the images. **Done 2026-12-29** (`scitrace parse`). | 2.1 |
| S3 | Parse workbooks into a cell-level table preserving formulas, cached values, precision and missing-value markers; detect rectangular numeric blocks. | 2.2 |
| S4 | Data duplication: exact, contiguous-sequence, reordered, transposed and near/affine duplicates within and across sheets and files; sample and identifier integrity (duplicate IDs, replicate inflation, sample counts vs methods). | 4.4 |
| S5 | Mathematical relationships: formula dependency graph, stale cached values via recalculation with the pure-Python `formulas` package, inference of undeclared derived columns with held-out validation. | 4.4 |
| S6 | Randomness forensics with Python-native tests: distribution and precision screening, exact-target mean/SD screen, standardized-sequence reuse, bounded RNG seed recovery for Python, NumPy and R generators. Codes F0 to F4. | 4.3 |
| S7 | Image duplication: embedded-image extraction, panel splitting, exact, perceptual, geometric (rotation, flip, scale, crop) and within-image copy-move matching; aligned overlays. | 4.5 (duplication part) |
| S8 | Citation verification: reference parsing, identity resolution (DOI, PMID, OpenAlex), metadata matching, correction and retraction status, then claim-level support assessment for citations whose source text is obtainable. Codes C0 to C6. | 4.6 |
| S9 | Light evidence map: claim to data location, claim to citation, panel to caption; declared shared controls and declared derived or simulated variables, used as exclusion lists. | 3 |
| S10 | Finding records with severity and confidence independent; interpreter and verifier LLM stages; TSV, XLSX and HTML export in the plan's directory layout. | 5, 6 |
| S11 | Synthetic benchmark with injected, labelled anomalies and per-detector precision and recall; recorded API responses for the citation tests. | 10 |

**Deferred** (section 11 lists each with its re-entry point): computational reproducibility (4.1), figure reconstruction (4.2), the R-reference statistical tests (GRIM, GRIMMER, DEBIT, SPRITE, statcheck, digit tests, z-curve), statistical recalculation from source data (4.7), claim dependency graph (4.8), image forgery localization and cross-publication image search, GROBID, Docker.

---

## 2. Architecture

```
bundle/ (read-only)                        audit/ (written)
  manuscript.pdf                            manifest.json, file_checksums.sha256
  supplementary/*.pdf|*.tif|*.png           parsed/   document.json  cells.parquet  images/*.png
  source_data/*.xlsx|*.csv                  evidence_map.tsv
                                             engine_results/*.json
        |                                    findings.tsv  audit_findings.xlsx  full_audit_report.html
        v                                    image_comparisons/  forensic_evidence/  citation_evidence/
 [1] Ingest  ->  [2] Map  ->  [3] Engines  ->  [4] Interpret  ->  [5] Verify  ->  [6] Report
   deterministic   LLM (light)   deterministic    LLM               LLM + engines    deterministic
```

**Boundary rule (plan 7.1).** Deterministic Python produces every number. The LLM is used in four bounded places, each with a structured-output schema: (a) the light evidence mapper, (b) reference-string parsing when regex parsing fails, (c) claim-support judgement against retrieved source text, (d) the interpreter and verifier that write and challenge findings. Code copies numbers from engine JSON into findings; LLM output whose numeric fields differ is rejected.

**Fail-open on coverage.** Any stage that cannot run for a block, image or citation records `UNASSESSABLE` with a reason. Missing material is never a finding.

**Network.** Outbound traffic is limited to the LLM gateway and the scholarly APIs in section 4.5. Every API response is cached on disk under `audit/cache/` so a run can be replayed offline and tests never hit the network.

### 2.1 Components

| Component | Responsibility | Key libraries |
|---|---|---|
| `ingest.manifest` | Copy bundle as read-only, hash files, record tool versions, coverage inventory | hashlib, pydantic |
| `ingest.manuscript` (+ `pdf`, `jats`, `docx`, `text`) | Format dispatcher. PDF: body-font statistics, heading lines by bold/size and known names, captions by pattern, superscript citation markers by size and baseline, running headers removed, figure text inside image rectangles removed, numbered reference splitting. JATS: sections, fig/table-wrap captions, graphics matched to media files, structured references, bibr xrefs. DOCX: styles, superscript runs, package images. Author-year citations as fallback everywhere | PyMuPDF, xml.etree, python-docx |
| `ingest.tabular` | XLSX via openpyxl twice (formulas and cached values), CSV via pandas with inference off; long-format cell table; block detection | openpyxl, pandas, pyarrow |
| `ingest.images` | Panel splitting by whitespace and border detection; label/axes/scale-bar masking; content-type guess (micrograph, blot, gel, plot, flow) | OpenCV, numpy |
| `mapping.mapper` | Light LLM pass over captions and methods: caption to sheet, declared shared controls, declared derived or simulated variables, sample sizes stated in methods | LLM client |
| `engines.duplication` | Exact, sequence, reordered, transposed, near and affine duplicates; identifier and replicate integrity | numpy, pandas, datasketch |
| `engines.relationships` | Dependency graph; recalculation diff; derived-column inference | openpyxl, formulas |
| `engines.randomness` | Distribution and precision screens, exact-target screen, standardized-sequence reuse, RNG seed recovery | numpy, scipy, numba (optional) |
| `engines.imagedup` | Hash, perceptual, SIFT plus RANSAC, copy-move; overlay rendering | imagehash, OpenCV, scikit-image |
| `engines.citations` | Reference parsing, resolution, metadata match, retraction status, full-text retrieval, claim-support judgement | habanero, pyalex, Biopython Entrez, httpx, LLM client |
| `agents.interpreter` | Engine JSON to finding prose, alternative explanations, recommended action, proposed severity and confidence | LLM client, structured outputs |
| `agents.verifier` | Re-run with alternative parameters or a second implementation, challenge, final confidence | LLM client with read-only tools |
| `report` | TSV per module, `audit_findings.xlsx`, `full_audit_report.html`, executive summary | pandas, openpyxl, Jinja2 |
| `llm` | One client wrapper over the gateway: protocol detection, structured output with validation and retry, caching, cost log | anthropic SDK or openai-compatible client |
| `cli` | `scitrace ingest | map | audit | report | bench` | typer |

### 2.2 LLM layer specifics

- Credentials and endpoint come from `.env.claude` (`CATION_BASE_URL`, `CATION_API_KEY`, `CATION_MODEL`, currently `claude-opus-5`). The file is never committed and is listed in `.gitignore`. Probed 2026-12-29: the gateway serves both the Anthropic Messages route and the OpenAI-compatible chat route, and it forwards `output_config.format`, so native structured outputs work. The Anthropic SDK appends `/v1/messages` itself, so the client strips the trailing `/v1` from the gateway URL (`GatewayConfig.anthropic_base_url`).
- Client: Anthropic Python SDK with `base_url` set to the gateway if the `/messages` route works, which keeps native structured outputs and the tool runner; otherwise an OpenAI-compatible client. Both sit behind the same `llm` wrapper, so engines never see the difference. Beta features that a proxy may strip (server-side fallbacks, `output_config.format`) are probed once at startup; when absent, structured output is enforced by validating the returned JSON against the pydantic schema with one retry.
- Effort: `high` for the verifier and the claim-support judge, `medium` for the mapper and interpreter. Adaptive thinking stays on. Every call logs tokens and cost to `audit/llm_log.jsonl`.
- Read-only verifier tools: `list_files`, `list_sheets`, `peek_range`, `get_caption`, `get_image`, `get_reference`, `get_citation_context`, `search_text`. No tool writes or executes.
- `--no-llm` runs stages 1, 3 and 6 only: engine results and template findings, no prose, no claim-support judgement (those citations are reported as C6 unable to verify, reason "LLM disabled"). This mode is used for unit tests and for manuscripts that may not be sent to a third party.
- Claude Agent SDK and Managed Agents are not used in Phase I.

---

## 3. Core data model (pydantic v2)

```
Manifest        bundle_id, created_at, files[FileEntry(path, sha256, bytes, kind)],
                tool_versions{python, scitrace, libs}, coverage{sheets, blocks, images, references, citations}

Document        sections[Section(id, title, text, page_spans)], captions[Caption(fig_id, text, panel_labels[])],
                images[EmbeddedImage(id, page, bbox, path, width, height, colorspace, fig_id?)],
                references[Reference(index, raw, parsed: ParsedRef?, doi?, pmid?, openalex_id?)],
                citations[CitationContext(id, ref_indices[], sentence, section_id, page, claim_text?)]

CellTable       long-format rows: file, sheet, cell, row, col, value, dtype, formula?, cached_value?, decimals,
                is_header, block_id                       (parquet)
Block           block_id, file, sheet, range, shape, header_row?, numeric_fraction, id_columns[]

EvidenceMap     rows[EvidenceRow(kind: caption_sheet|shared_control|derived_var|simulated_var|sample_size,
                fig_id?, panel?, file?, sheet?, range?, text, status: confirmed|inferred|unresolved, rationale)]

EngineResult    engine, version, params, inputs[], outputs (engine JSON), n_comparisons_tested, runtime_s, log_path

Finding         finding_id (DATA-003, RNG-001, IMG-002, CIT-014), module: DATA|RNG|IMG|CIT|MAP,
                title, status: discrepancy|review|unassessable|consistent,
                locations[Location(file?, sheet?, range?, fig_id?, panel?, image_id?, ref_index?, section?, page?)],
                quantitative_evidence (typed, copied from EngineResult),
                code: F0..F4 | C0..C6 | none,
                verification: unverified|confirmed_independent|refuted|partial,
                alternative_explanations[], recommended_action,
                severity: informational|minor|moderate|major|critical,
                confidence: low|moderate|high|confirmed,
                evidence_artifacts[paths], engine_result_ids[]
```

Severity and confidence are never collapsed into one score (plan 6.3). F and C codes are copied from the plan verbatim.

---

## 4. Engine specifications

### 4.1 Tabular ingestion and blocks
- Load each workbook with `data_only=False` and `data_only=True`; join on cell address. Record `decimals` from the shortest round-trip repr of the stored float, and the cell number format.
- Blocks: connected components of numeric cells allowing one blank row or column gap; header row is the first non-numeric row above. Identifier columns are detected by uniqueness and type (text, integer sequence, accession pattern).
- `.xlsm` and `.xls` are read as data only; macros are never evaluated.

### 4.2 Duplication engine (plan 4.4)
- **Exact multiset**: values repeated across blocks beyond the frequency expected from the block's own value distribution; exclude 0, 1, small integers, identifier columns, derived columns from 4.3, and declared shared controls from the evidence map.
- **Contiguous sequences**: rolling hash over normalized values (rounded to block decimals) for window k in {5, 8, 12}, indexed across all vectors (columns, rows) in all files; report maximal shared runs with both A1 ranges, length, max |diff| and the number of windows compared.
- **Reordered and transposed**: sorted-multiset hash per vector of length >= 6; submatrix hash of sorted rows for transposition.
- **Near and affine**: MinHash candidates on coarsely rounded values; least-squares fit y = a x + b; report a, b, R^2, max residual; flag when R^2 > 0.999 and labels differ. Sign flip and rank identity (Spearman = 1) tested too. This output feeds the randomness engine's standardized-sequence test.
- **Sample and identifier integrity**: duplicate IDs across conditions, IDs renamed but with identical measurement vectors, replicate counts exceeding the n stated in methods or captions, train/test overlap when split columns exist.
- Every match carries multiplicity (comparisons tested) so the verifier can judge chance.

### 4.3 Mathematical relationships (plan 4.4, formula-derived data)
- Parse formulas with openpyxl's tokenizer into a dependency graph; classify columns as raw, formula-derived or mixed.
- Recalculate every formula cell with the pure-Python `formulas` package and diff against the cached values stored in the file; stale cached values are findings. Files written without cached values (openpyxl, pandas) are reported as not applicable rather than stale. LibreOffice is no longer needed.
- Value-based inference for columns without formulas: candidates C = A + B, A - B, A * k, A / B, (A - B) / B, mean(A..), k * A + b with k, b of at most three significant digits; fit on 70% of rows, require exact match to stored precision on the held-out 30%, report only the simplest fitting form. A derived column that the methods describe as independently measured is a finding; one declared derived is recorded as consistent.

### 4.4 Randomness forensics (plan 4.3), Python-native subset
- **Distribution and precision screening** per block: moments, skewness, kurtosis; KS and Anderson-Darling against normal, uniform, log-normal and gamma; decimal-place histogram and rounding consistency; floating-point pattern test (fraction of values that are exact binary fractions or have > 12 significant digits, which suggests unrounded generator output rather than instrument readings). Each screen outputs a statistic, a p-value under the stated null, and a plain-language note; alone they never exceed F1.
- **Exact-target screen**: flag blocks whose mean, sample SD or population SD equals a value with <= 2 significant digits to 10 or more decimal places, after checking documented normalization. Many such blocks together raise to F2.
- **Standardized-sequence reuse**: compare blocks after centering and scaling, sign reversal, sorting, rounding and truncation; reuse of the same underlying sequence with different target statistics is F2 or F3 depending on length and residual. Multiplicity is reported.
- **RNG seed recovery**: for flagged blocks only, test bounded hypotheses: Python `random` (MT19937), NumPy legacy `RandomState` and `default_rng` (PCG64), R `set.seed` with Mersenne-Twister and inversion normals (reimplemented in Python and verified against stored R outputs), with transformations round, scale, shift. Seed range 0 to 10^6 by default, configurable; held-out validation on blocks not used to select the hypothesis. A match reports generator, version, seed, transformation, coverage, residual and search space. Only an independently validated match reaches F4. Spreadsheet and MATLAB generators are deferred.
- Never infers a generator from distribution shape alone; negative results are reported as "no generator matched within the searched space".

### 4.5 Image duplication (plan 4.5, duplication part)
- **Extraction**: embedded raster images from the manuscript and supplementary PDFs via PyMuPDF with page and bbox, plus any TIFF/PNG/JPG in `supplementary/`. Vector-only figures are recorded as not applicable for this module.
- **Panel splitting**: whitespace projection profiles and border detection; text, axes and scale bars masked with a simple text detector before matching. Content-type guess by simple features (colour histogram, edge density) to choose thresholds, for example gels versus micrographs.
- **Matching tiers**: (1) byte and pixel hash for exact duplicates; (2) pHash, dHash and wavelet hash at several scales for compression and resize, confirmed by aligned SSIM; (3) SIFT keypoints with ratio test and RANSAC similarity or affine model for rotation, flip (tested on mirrored copies), scale, crop and partial overlap; reported with inlier count, inlier ratio and the transformation matrix; (4) within-image copy-move by SIFT self-matching with spatial-offset clustering, and block matching for low-texture regions.
- **Output**: for each candidate pair, the two panels, an aligned overlay and a difference image in `image_comparisons/`, the transformation parameters, the matched region coordinates and the image quality limits. Disclosed reuse (same caption says "same control as") is labelled, not hidden.
- Deferred: splice and background-inconsistency models, cross-publication search.

### 4.6 Citation verification (plan 4.6)
- **Reference parsing**: regex and heuristic parser for common numbered and author-year styles (authors, year, title, journal, volume, pages, DOI, PMID). Strings that fail are parsed by the LLM with a structured schema. Each parsed reference is also submitted to Crossref `query.bibliographic` as an independent resolution route.
- **Identity resolution**: DOI check via Crossref; PMID via NCBI E-utilities; OpenAlex for a third opinion and open-access location; Europe PMC for full text. Metadata match score from title similarity (normalized token set ratio), first-author surname, year within one, journal match. Scores below threshold on all routes give C5 only when title search also returns nothing plausible; otherwise "unresolved, review".
- **Status**: Crossref `update-to` and `relation` fields plus the Retraction Watch data available through Crossref give retraction and correction notices; these are findings with their own severity regardless of claim support.
- **Citation contexts**: each in-text marker is linked to its sentence and section; compound sentences are split into independently testable claims by the LLM (structured output, verbatim spans only).
- **Claim support**: the cited work's abstract (always, from Crossref, OpenAlex or PubMed) and full text when open access (Europe PMC XML, Unpaywall PDF converted to text). The LLM judge receives the claim, the citation sentence and the source text, and returns a C code, the supporting or contradicting passage quoted verbatim, its location, and the scope distinctions the plan lists (association versus causation, human versus animal, in vitro versus in vivo, gene versus pathway, review versus primary, prediction versus validation). Quoted passages are verified by exact string match against the source text before the finding is accepted. Abstract-only evidence caps the code at C1 or C2 unless the abstract states the claim directly; no text gives C6.
- **Coverage audit** (plan 4.6 last paragraph): sentences in the introduction and discussion that assert externally verifiable facts without a citation are listed as informational findings. Deferred until the claim extractor is validated.
- **Rate limits and keys**: Crossref polite pool via `mailto` (50 requests per second nominal, use 10; the anonymous pool also works); OpenAlex accepts a free API key (announced as required from February 2026, but keyless requests were still served in December 2026); NCBI 3 per second without a key, 10 with; Europe PMC 10 per second; Unpaywall needs an email. Keys live in `.env.scitrace`, never committed; NCBI values are also read from `.env`. Every response is cached under `audit/cache/` keyed without credentials, and `--offline` replays the cache.

---

## 5. Repository layout

```
SciTRACE/
  pyproject.toml              uv-managed; Python 3.12 pinned
  README.md
  .env.claude                 LLM gateway (exists; git-ignored)
  .env.scitrace               scholarly API keys and contact email (git-ignored)
  docs/                       prior_art_survey.md, phase1_design.md
  scitrace/
    cli.py  config.py  llm.py  schemas/  ingest/  mapping/  engines/  agents/  report/
  templates/                  report.html.j2  executive_summary.md.j2
  tests/
    unit/                     per engine, in-memory data, no network
    integration/              LibreOffice recalculation, recorded API cassettes, recorded LLM responses
    fixtures/                 synthetic bundles, R-generated RNG reference vectors
  benchmarks/
    synthetic/generate.py     fake manuscript PDF, workbooks, figure images, reference list from known data
    synthetic/inject.py       labelled anomalies; writes ground_truth.json
    evaluate.py               precision, recall, localization per detector
```

Config (`scitrace.toml`): tolerances, minimum sequence length, affine R^2 threshold, seed search range, image match thresholds per content type, metadata match threshold, LLM on/off, effort per stage, API rate limits.

---

## 6. Runtime

- Native macOS. `uv sync` installs everything; Python 3.12 is pinned because 3.14 is too new for OpenCV, pyarrow and numba wheels.
- No external binaries: recalculation is pure Python (`formulas`). No R, no Java, no LibreOffice, no Docker.
- Network egress: LLM gateway host, `api.crossref.org`, `api.openalex.org`, `eutils.ncbi.nlm.nih.gov`, `www.ebi.ac.uk` (Europe PMC), `api.unpaywall.org`, and publisher hosts for open-access PDFs. All responses cached under `audit/cache/`.
- Credentials: `.env.claude` and `.env.scitrace`, loaded with python-dotenv, never logged. The key is never printed; the cost log records token counts only.
- When Docker returns (Phase III), the same package runs inside a container with the bundle read-only at `/bundle` and this egress list enforced by the network layer rather than by convention.

---

## 7. Testing and benchmark

1. **Synthetic bundle generator**: known group data written to `Source_Data_N.xlsx`, a fake methods section and captions, figure images rendered by matplotlib plus synthetic micrograph-like textures, a reference list drawn from real open-access papers (recorded metadata) so resolution tests are realistic.
2. **Anomaly injector** with ground truth: duplicated sequence across sheets; affine copy; reordered copy; transposed block; derived column described as measured; stale cached value; blocks generated from a known seed with rounding; blocks with exact-target mean and SD; duplicated image panel (exact, resized, rotated, flipped, cropped) and a copy-move patch; references with wrong year, wrong DOI, swapped authors, and wholly fabricated entries; one citation context whose claim the cited abstract contradicts. Clean bundles are negative controls.
3. **Metrics**: per-detector precision, recall and F1; localization accuracy (A1 range, image region, reference index); false-positive rate on clean bundles; fraction unassessable. Written to `benchmarks/results/*.json`.
4. **Reference vectors**: R outputs for `set.seed(s); runif(n)` and `rnorm(n)` over a seed grid, generated once on any machine with R and stored as fixtures, so the Python reimplementation is tested without an R runtime.
5. **Recorded responses**: Crossref, OpenAlex, PubMed, Europe PMC and LLM responses recorded as cassettes; CI never touches the network.
6. **Golden end-to-end**: one synthetic bundle through the full pipeline; report diffed against a snapshot (numbers exact, prose excluded).

---

## 8. Milestones

| Milestone | Deliverable | Needs | Acceptance |
|---|---|---|---|
| M0 Skeleton | Package, pyproject, schemas, config, CLI stubs, manifest, `llm` wrapper with protocol probe, test harness | Python | **Done 2026-12-29.** `scitrace ingest bundle/` writes manifest and checksums; unit tests run; gateway probed |
| M1 Tabular, duplication, relationships | Cell table, blocks, all duplication modes, identifier integrity, formula graph, recalculation diff, derived-column inference, generator and injector | Python | **Done 2026-12-29.** Recall 1.00, precision 1.00 for all six detectors over 40 injected bundles (4 seeds); zero reportable findings on 40 clean bundles |
| M2 Randomness | Screens, exact-target, standardized-sequence reuse, seed recovery for Python, NumPy, R; F codes | Python | **Done 2026-12-29.** Seeded blocks recovered with the correct generator and seed (R rnorm, NumPy MT19937, Python gauss), exact-target and standardized-reuse injections found, 1.00/1.00 over 16 injected bundles; zero reportable findings on 16 clean bundles; R `runif`/`rnorm` reproduce published reference values for seeds 1, 42, 123 to 7 digits |
| M3 Images | Extraction, panel splitting, four matching tiers, overlays | plus OpenCV | **Done 2026-12-29.** Exact, resized, flipped, rotated and partial panel copies and copy-move patches all found at 1.00 recall and precision over 18 injected bundles (3 seeds); zero reportable findings on 18 clean bundles |
| M4a Citations: identity | Reference parsing, resolution, metadata match, retraction status | network, cassettes | **Done 2026-12-29.** Wrong year, swapped first author, wrong DOI, fabricated entry and retracted source all found at 1.00 recall and precision over 8 injected bundles (2 seeds) against the fixed registry; zero reportable findings on clean bundles; on the three real papers all 226 references resolve, 225 on two or more services, with one retracted source, one wrong volume and nine correction notices found (docs/real_data_testing.md run 5) |
| M4b Citations: claim support | Context extraction, claim splitting, source retrieval, LLM judge with quote verification; C codes | LLM gateway | **Done 2026-12-29.** Against one real abstract, a constructed contradicted claim is C4 with a verified quote, a restated claim is C0 (direct), an unrelated claim is C3 from full text and C6 from the abstract alone, an in-vivo/human reframing of an in-vitro result is C2 with the two scope notes; quotes with ellipses verify piecewise; live run on the three papers in docs/real_data_testing.md run 6 |
| M5 Interpret, verify, report, benchmark | Mapper, interpreter, verifier, TSV/XLSX/HTML export, executive summary, benchmark script | LLM gateway | **Done 2026-12-30.** Interpreter prose with any number absent from the engine output is rejected (unit-tested; live: 2 of 3 interpreter rewrites accepted on PMC11615295, the third rejected for quoting a row count only present inside an A1 range, after which digit runs inside ranges were added to the allowed set); `scitrace run --no-llm` on an injected synthetic bundle writes the per-module TSVs, `audit_findings.xlsx`, `full_audit_report.html` and `executive_summary.md`; live verifier run: on PMC11615295 the verifier recomputed two "repeated sequence" discrepancies with compare_ranges (147/147 and 131/131 equal), then read the header rows and refuted both as MaxQuant's three nested sequence-coverage columns, which are equal whenever all peptides are unique; it confirmed the retracted citation after checking the match on four routes, the citing sentence and a full-text search for 'retract'; benchmark results under `benchmarks/results/` (git-ignored; numbers in §7 and docs/real_data_testing.md) |

M0 to M3 and M4a need no LLM. If the gateway is still unavailable at M4b, that milestone is built against recorded responses and the live check happens later.

---

## 9. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Randomness screens produce false positives on legitimate normalized or simulated data | Screens alone never exceed F1; declared simulations and normalizations from the evidence map lower severity; multiplicity reported; benchmark thresholds set on clean bundles |
| Seed search is slow at large ranges | Vectorized NumPy and optional numba; default range 10^6; only flagged blocks searched; search space recorded |
| Publisher PDFs re-encode or downsample embedded images | Report image quality limits; prefer author-supplied originals in `supplementary/` |
| Panel splitting fails on composite figures | Fall back to whole-figure matching and mark panel localization as approximate |
| Reference parsing without GROBID is weaker | Three resolution routes plus LLM fallback parse; GROBID is a drop-in upgrade later |
| Claim-support judgements are subjective | Verbatim quote required and string-verified; scope distinctions enumerated; verifier re-judges a sample with a second prompt; abstract-only capped |
| Sending manuscripts and citation contexts to the gateway | `--no-llm`; document consent requirement; no automatic publication |
| Gateway protocol unknown | `llm` wrapper supports both protocols; startup probe; recorded responses for CI |

---

## 10. Assumptions to confirm

1. **Confirmed.** Bundle convention: one directory per manuscript with `manuscript.pdf`, optional `supplementary/`, `source_data/`. A `bundle.yaml` may override file roles.
2. **Confirmed, not used in Phase I.** GROBID as a Docker service is acceptable when Docker arrives.
3. **Confirmed 2026-12-29.** LLM access through the gateway in `.env.claude`; it serves both protocols and the Anthropic one is used. A structured-output smoke test (M0) returned a validated object on the first attempt.
4. **Resolved.** No container engine needed in Phase I.
5. Scholarly API keys: a Crossref contact email, an OpenAlex key and optionally an NCBI key will be placed in `.env.scitrace` before M4a.
6. Reports are for the project owner's review, not published automatically.

---

## 11. Deferred work and re-entry points

| Item | Why deferred | Re-entry |
|---|---|---|
| R-reference statistical tests: GRIM, GRIMMER, DEBIT, SPRITE (rsprite2), statcheck, digit tests (Benford, terminal digit), z-curve | Wanted by the owner, but postponed to keep Phase I to the four chosen modules | Implement as Python ports in `engines.stats`, one test per module with the R package's published test vectors stored as fixtures; R runtime remains optional, never required. Natural slot: after M2, since they share the reported-statistics parser |
| Statistical recalculation from source data (plan 4.7) | Needs the claim-to-group evidence map that figure reconstruction would have built | With figure reconstruction |
| Figure reconstruction (plan 4.2) | Needs vector digitization and panel-caption linkage; publisher PDFs are often rasterized | Rev 1 section 4.5 and 4.6 of this document remain valid as the spec; GROBID helps |
| Computational reproducibility (plan 4.1) | Needs sandboxed execution of untrusted code | Docker with Colima, read-only bundle, no egress; Claude Agent SDK candidate for the environment-repair loop |
| Claim dependency graph (plan 4.8) | Depends on all other modules' findings | Phase IV |
| Image forgery localization, splice detection, cross-publication search | Needs trained models and a corpus; licence review for TruFor and Noiseprint | Phase II |
| Citation coverage audit | Needs a validated claim extractor | After M4b |
| GROBID | Docker only | Drop-in replacement for `ingest.pdf` reference and section parsing |

---

## 12. Implementation notes (what changed while building)

- **Recalculation engine.** LibreOffice headless was replaced by the pure-Python `formulas` package, which evaluates the workbook's formulas directly and lets the stale-cached-value check run with no external binary. Workbooks saved by non-Excel writers carry no cached values; these are reported as "not applicable", never as stale.
- **Affine versus derived.** A column equal to `k * A + b` of one other column is reported once, by the duplication engine's affine detector (which gives R^2 and residuals). The derived-column detector only reports relations with two or more sources, and rejects two-source fits in which one coefficient is negligible.
- **Identifier integrity.** Record hashes ignore columns known to depend on another column (formula, inferred relation, or affine copy within the block), otherwise a pair `(x, 1.5 x + 10)` counts as two independent coincidences. Each finding carries an estimate of how many identical record pairs would be expected by chance; above 0.01 the confidence is lowered to moderate.
- **Rare-value overlap.** Values need at least 6 significant digits and at least 4 shared values between two blocks before a finding is raised; at 5 digits the synthetic clean bundles produced chance hits.
- **Reordered detector.** A pair is excluded from reordered matching only when a full-length identical sequence match already covers it; short chance runs no longer suppress a genuine permutation.
- **Benchmark injector.** Each anomaly is written to sheets no earlier anomaly touched, so ground truth stays exact; default bundles have 3 workbooks of 4 sheets to fit all eight anomaly types.
- **Real-data hardening (2026-12-29, see docs/real_data_testing.md).** Three Nature Communications papers changed the engines more than the benchmark did: affine matches must be exact to stored precision (R^2 is not evidence); sparse and low-entropy vectors are skipped; every shared run carries a chance estimate and is dropped above 0.05; monotone axis columns, same-header whole or subset table copies, formula and derived columns each explain runs individually; row vectors are only extracted for blocks of at most 500 rows; long identical columns are matched in linear time; identifier issues are aggregated per block and flagged as structural at twenty or more; rare values exclude simple fractions and need 6 significant digits. The largest paper went from 945 findings in 460 s to 69 findings in 3 s.
- **S2 manuscript parser (2026-12-29).** Built before M2 at the owner's request, as one component for three formats. On the three real papers the PDF parser finds every main-figure caption with correct panel letters (lower- and upper-case styles), links every embedded image to a figure, splits 76/66/84 references with year, journal and volume parsed for all of them, and recovers 59/56/86 citation sentences. The JATS parse of the same papers yields finer sections (a separate Introduction), fuller captions and 57/61 citation contexts covering nearly every reference, which is why XML is primary when available. Remaining PDF weaknesses: caption continuations that spill into a second block, and mixed-citation DOIs that only the XML or Crossref can supply.
- **M2 randomness (2026-12-29).** The R generator is a Python reimplementation (set.seed scrambling, one LCG word for the position slot, 624-word state, raw 32-bit words through NumPy's MT19937, rnorm by inversion with the 2^27 refinement) verified against R's published outputs for seeds 1, 42 and 123; stored R vectors should still be regenerated with R when a machine with R is available. Seed recovery runs in two tiers: a shallow sweep (2,000 seeds x 9 generators) over every usable column and a deep search (20,000 seeds) over columns flagged by the other detectors; the first-k-draw matrices are cached per generator so the per-vector cost is a batched least-squares fit. Candidates are validated on a 40-value stretch, then the full column, with the affine map refitted on all values; more than 50 prefix candidates for a generator marks it inconclusive (integer counts cannot identify a generator). Screens keep only the full-precision flag, and not on columns whose header names a computed statistic (p-value, log2FoldChange, mean, ratio...); family fit and mixed precision are recorded but never flagged, following the plan's rule that normality is never suspicious by itself. Exact-target hits need a chance estimate below 1 % given the data's rounding, and SD hits need at least four distinct values (two-valued data have exact population SDs by construction). Standardized reuse uses coarse sorted-quantile candidates with rounding-derived tolerances, skips plain copies, axis-like columns and low-entropy data, and excludes pairs the duplication engine already reported. On the three real papers the randomness stage adds 8, 12 and 7 findings (almost all F1 reviews) and runs in about 5 s each; the 90 s first attempt on the proteomics paper came from thousands of spurious prefix candidates on integer count columns.
- **M3 image duplication (2026-12-29).** Images come from the PDF rasters and from publisher figure files (JATS graphics or `supplementary/`), with the source file recorded so a figure present in both is explained as "same figure, two sources". Panels are cut by a grid XY-cut: white runs spanning the whole box define the grid, cells are trimmed and cut again, and nested cuts must use gaps at least as wide as the gutter that produced the cell, which keeps a bar plot's internal white space from fragmenting it. Four tiers: identical pixels under flips and right-angle rotations; perceptual hashes under the same transforms confirmed by SSIM; SIFT plus RANSAC similarity (flipped variants tried for size- and histogram-compatible pairs) accepted only if the warped overlap correlates at 0.70 or better (0.85 for plots and drawings), because keypoint geometry alone matched repetitive tissue and shared axes by the hundred; SIFT self-matching with one tight offset for copy-move, verified by shifted-patch correlation of 0.9 and rejecting border strips (labels, ladders) and text. Grading uses the evidence: correlation below 0.9, a strong scale change covering one panel (possible inset), different dominant colour channels (one field per channel) or a plot-type panel all demote a match to review; a panel resembling three or more others in its own figure is reported once as a grid of similar fields. Matching runs on the brightest colour channel (luminance nearly erases blue channels) and the correlation ignores saturated white fill. On the three papers: 36, 39 and 1 findings, of which 25, 28 and 1 are the two-source copies, 5 to 11 reviews, and 6 discrepancies in PMC11686150 with overlays to inspect.
- **M4a citation identity (2026-12-29).** `engines/scholarly.py` wraps Crossref, OpenAlex, PubMed and Europe PMC behind one record type (DOI, PMID, PMCID, OpenAlex id, title, year, author surnames, journal, volume, pages, retraction flag, notices, open-access location, abstract) with per-host rate limits, three retries and an on-disk cache keyed without credentials. `engines/citations.py` scores a candidate against the parsed reference with a weighted title similarity (token sequence, Jaccard, containment and prefix for truncated titles; character agreement for titles under four words), first-author surname, year within tolerance, journal (abbreviations matched token by token), volume and first page; it clusters records from different services by DOI (or PMID), takes the best cluster, and calls the work identified when the score clears 0.85 or the title is near-identical and two other fields agree, so that a wrong year or first author is reported as a mismatch of a resolved work rather than as an unknown one. Given DOIs are looked up on every service first; a DOI that resolves to a work scoring below 0.60 against the text is "DOI points at a different work" and the title search then names the work the text describes. Search order is Crossref's bibliographic query on the whole string first, then by-DOI confirmation on the other services, then title-word searches where Crossref fails. A reference with no plausible candidate anywhere is C5 "not found" at moderate severity (high confidence when three or more services answered; review rather than discrepancy when one was unreachable). Retraction evidence comes from OpenAlex `is_retracted`, PubMed publication type and "Retraction in" links, Europe PMC comment/correction lists, Crossref's update index (publisher and Retraction Watch) and a "RETRACTED:" title prefix; corrections and expressions of concern are review findings. The benchmark answers from a committed registry of 18 real works (`bench/data/works.json`, one retracted), with a registry route per service, so CI never touches the network; the HTTP parsers are tested against canned responses. The real papers changed the design in four places: phrase title searches on OpenAlex, PubMed and Europe PMC miss indexed papers (AND-ed longest words are used instead); parser failures (hyphenated initials `J.-O.`, single-author entries, a number inside a title such as `Bowtie 2.`) were the main cause of false "not found", so the splitter prefers entry starts that follow a period, bracket or URL and the resolver also accepts a candidate whose title is contained in the raw string; a fragment such as `Ong, S` scored 0.9 against an unrelated title through the containment rule (now guarded by word counts); a transient Crossref failure is retried and otherwise downgrades the verdict. Resolution takes 20 to 190 s per paper cold and seconds from the cache.
- **M4b claim support (2026-12-29).** Two LLM stages and one deterministic layer. `agents/claims.py` first splits each citation sentence into claims (verbatim spans, the reference numbers each is attributed to, and a kind: empirical, method, background or self; eight sentences per call, a skipped sentence becomes one claim for all its markers), then judges each claim-reference pair against the cited work's text and returns a code C0 to C4, a quotation, the passage id, whether the source states the claim directly, scope notes from the plan's list (association versus causation, human versus animal, in vitro versus in vivo, gene versus pathway, review versus primary, prediction versus validation, plus population/condition and magnitude/direction) and a rationale. `engines/sources.py` supplies the text: Europe PMC full-text XML when the work has a PMCID (body paragraphs with section titles, citation markers removed), otherwise an open-access PDF when the OpenAlex location ends in `pdf` and the host serves it (publisher hosts behind bot protection return 403 and are noted), otherwise the abstract the identity stage collected; Unpaywall is used only when `UNPAYWALL_EMAIL` is set. Long full texts are not sent whole: the twenty paragraphs sharing the most rare words with the claim are shown, in document order, with the abstract. Deterministic caps then apply: a quotation must be found verbatim in the source after whitespace, case and typographic normalization (ellipses split it into ordered pieces), otherwise the judge is asked once more for an exact passage and the pair ends as C6 "quote unverified"; with only an abstract, C0 becomes C1 unless the judge marked the statement as direct, and C3 becomes C6 because absence from an abstract is not evidence. Findings: C4 contradicted is a major discrepancy, C3 unsupported (full text available) a moderate one, C2 a minor review, C1 with a scope note on an empirical claim a review, C0/C1 go into one consistent summary, and every C6 reason (no source text, abstract-only unsupported, quote unverified, reference unresolved, LLM error) is one aggregated unassessable finding with the reference numbers. All claim findings carry `verification: unverified` until the M5 verifier reads them; their confidence is capped at moderate because the code is an LLM judgement. With `--no-llm` the stage emits one C6 finding counting the contexts. Unit tests drive the stage with a fake client; an autouse fixture makes the gateway configuration fail in every unit test so no test can spend tokens. Live acceptance on the gateway (Kirchhofer 2003 abstract, four constructed claims, each judged from the abstract and from the same text as paragraphs): "sHAI-1B does not inhibit matriptase" gave C4 with the quoted IC50 sentence; the restated finding gave C0 marked direct; "HAI-1 knockout mice develop spontaneous liver fibrosis" gave C3, which the abstract-only cap turned into C6; "HAI-1 inhibits matriptase in vivo in human liver" gave C2 with in-vitro-versus-in-vivo and population notes. Every quotation verified. Cost: one call per claim-reference pair at roughly 2 to 10 thousand input tokens, 5 to 12 s each, four in parallel; `claims.max_contexts` caps a run.
- **M5 mapper, interpreter, verifier, report (2026-12-30).** The pipeline (`scitrace/pipeline.py`, behind `scitrace audit` and the one-shot `scitrace run`) runs the deterministic engines, then four optional stages that fail open. *Mapper* (`mapping/mapper.py`): sheet names that name a figure ("Figure 3b", "Fig. S2a-c", "ED Fig. 3") are linked to captions deterministically; the LLM reads captions and methods only for declarations (shared control, derived variable, simulated variable, sample size) and every returned span must occur verbatim in the manuscript or it is kept as `unresolved` and ignored. Declarations act as exclusion lists: a duplication finding on a sheet whose figure declares a shared control becomes a minor review with the declaration quoted; a derived-column finding whose derivation is declared becomes consistent; randomness findings on declared simulations drop in severity. *Interpreter* (`agents/interpreter.py`): rewrites description, alternatives and recommended action for reportable findings in batches of five, with the captions and declarations of the figures involved; every number in the reply must already appear in the finding (title, template text, quantitative evidence, locations, small counts), otherwise the reply is rejected and the template prose stays; proposed severity and confidence are recorded, not applied. *Verifier* (`agents/verifier.py`, `agents/audit_tools.py`): for each discrepancy a tool-using agent that did not produce the finding challenges it with read-only tools (`list_files`, `list_sheets`, `peek_range`, `get_caption`, `get_image`, `get_reference`, `get_citation_context`, `search_text`) plus two independent recomputations written separately from the engines (`compare_ranges`: aligned equality count, maximum difference and affine fit; `compare_panels`: SSIM and correlation after resizing, for identity and flipped variants); it returns a verdict (confirmed independent, refuted, partial, unverified), final severity and confidence, and a note naming the checks; a refuted finding becomes a review (or consistent when informational). Numbers in the note must trace to the finding or to tool results. The tool loop works on both gateway protocols. *Report* (`report/build.py`, Jinja2 templates): the plan 6.4 layout with per-module TSVs, `audit_findings.xlsx` (summary, all findings, one sheet per module, colour by status), `full_audit_report.html` (executive summary with the discrepancies to read first, coverage table, per-module tables, finding-level evidence records with quantitative evidence, alternatives, verification notes and image overlays, evidence map, method and limits) and `executive_summary.md`; every number comes from findings and manifest. Deferred from the plan: `executive_summary.pdf` (Markdown is produced instead), `reproducibility_report.tsv`, `figure_reconstruction_report.tsv` and `statistical_audit_report.tsv` (modules 4.1, 4.2, 4.7 are Phase II). Cost: the interpreter spends one call per five findings; the verifier two to eight calls per discrepancy; `agents.max_findings_per_stage` caps both.
- **Claude Code skill (2026-12-30).** `.claude/skills/scitrace/` packages the operating knowledge for Claude Code: `SKILL.md` (triggers, prerequisites, a mode table with time and cost, the run-read-report workflow, rules that never bend), reference files for the CLI and configuration, the bundle format, the audit layout with the finding schema and codes, and the reporting rules with a summary template; scripts `env_check.sh` (prerequisites without printing secrets), `make_bundle.py` (bundle from loose files, or from a PMCID through `scripts/fetch_europepmc.py`) and `digest_audit.py` (deterministic digest of `findings.json` and `audit_summary.json`, or one finding with its evidence and verifier record). The skill confirms before any LLM run and runs it in the background, polling `llm_calls.jsonl`; deterministic runs start without asking. It is a project skill: the user copies it into other working folders by hand rather than linking it from the home directory.
- **Session mode for the LLM stages (2026-12-30).** The skill can perform the four LLM stages in the Claude Code session instead of through the gateway, so a full audit costs no API tokens. `.claude/skills/scitrace/scripts/llm_pipeline.py` runs the unchanged stage code (mapper, claim splitter and judge, interpreter, verifier) with a replay client in place of `LLMClient`: a request whose answer exists under `<audit>/llm_work/responses/<key>.json` (key = stage plus a hash of the prompt) is served from the file and validated against the stage's pydantic schema; a request without an answer is written as a packet under `llm_work/pending/<stage>/` with the system prompt, the input and the response schema, and the round stops at that stage. Unanswered requests receive neutral placeholders so that every request of a stage is collected in one round; stages are ordered (mapper and claim split first, then judge, retry, interpreter, verifier) and the claim split is requested before any source text is fetched. Each round restarts from `llm_work/findings_base.json`, the deterministic findings captured from the `--no-llm` run, so rounds are repeatable and idempotent. Every answer goes through the same guards as a gateway reply: verbatim declarations, quotation verification and abstract caps, the number guard, verdict application. The verifier's read-only tools are exposed as `scripts/tool.py`; with `--log <finding_id>` each call and result is appended to `llm_work/tool_log/`, which the driver uses as the transcript, so the number guard sees the tool results. The response for a verifier packet carries the verdict, served to the subsequent `verifier_verdict` request. On completion the driver writes findings, the stage records and `llm_mode: claude-code-skill` into `audit_summary.json`, one `protocol: skill` line per served response into `llm_calls.jsonl`, and builds the report. The skill's `references/session-pipeline.md` describes the round loop and a subagent fan-out so that the judge and verifier packets do not accumulate in the main session. Limits: the verifier is the same model as the interpreter in a separate step, which the summary note states; session time for a paper is one to three hours of model work rather than 60 to 80 minutes unattended. No package code changed; a unit test drives four rounds on a synthetic bundle offline.
- **Known gaps for later milestones.** Tolerance-aware near-duplicates (noise added to a copy) and affine matches between vectors of unequal length or with offsets are not detected yet. Declared shared controls filter duplication findings only when the mapper finds a verbatim declaration; undeclared legitimate reuse still needs the verifier or a human.
