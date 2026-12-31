# Audit directory layout

```
<audit>/
  manifest.json                 bundle id, files with roles and hashes, coverage counts, notes
  file_checksums.sha256         for `scitrace verify`
  originals/                    read-only copies of the bundle files
  parsed/
    document.json               sections, captions (with panel labels), images, references, citation contexts
    cells.parquet, blocks.json  every numeric cell and the rectangular blocks found in the workbooks
    panels.json, panels/, images/   figure images split into panels
    references_resolved.json    dict {n_references, counts, routes, resolutions}; each entry of `resolutions`
                                has index, status, score, match, work, routes_queried/failed/agreeing,
                                retracted, retraction_sources, notices, candidates, doi_problem
    evidence_map.json           mapper output (LLM); also evidence_map.tsv at top level
  engine_results/*.json         raw detector output with parameters; the source of every number
  findings.json, findings.tsv   all findings (schema below)
  data_duplication_report.tsv   DATA findings
  random_pattern_report.tsv     RNG findings
  image_similarity_report.tsv   IMG findings
  citation_verification_report.tsv   CIT findings
  claim_evidence_mapping.tsv    MAP findings and claim-to-evidence rows
  audit_findings.xlsx           everything in one workbook
  full_audit_report.html        the human-readable report
  executive_summary.md          short summary; read this first
  audit_summary.json            counts, notes, and per-stage records (mapper, interpreter, verifier)
  image_comparisons/            side-by-side overlay PNG for every image match
  citation_evidence/claims.json each claim: codes, quotation, passage id, source kind, quote verification
  citations_only/, claims_only/ findings written by `cite` and `claims` when run alone
  llm_calls.jsonl               one line per reasoning-stage answer: timestamp, stage, protocol (`skill` for
                                session rounds), token counts when known, ok. No prompts, responses or tool
                                results are stored; what an agent checked is in the finding's `llm_review`
```

`audit_summary.json` fields: `n_files`, `n_blocks`, `n_vectors`, `n_findings`, `notes`,
and `stages` with `mapper` (rows, declarations, changes applied), `interpreter`
(interpreted, rejected_numbers, missing, calls) and `verifier` (examined, verdicts). A stage
that did not run says `skipped` with the reason. The engines (DATA, RNG, IMG, CIT identity)
always run and have no stage record; the mapper's sheet-to-figure links are deterministic
and always run, its `declarations` come from the session rounds (0 after the baseline
alone); the claim judge has no stage record: it ran if `citation_evidence/claims.json`
exists. After the baseline alone there are no claim findings, so "claim pairs judged" is
"none (LLM disabled)"; the session rounds replace that.

Image counts differ by source on purpose: `manifest.coverage.images` counts supplementary
image files; `parsed/panels.json` (`images`, `panels`) counts the figure images actually
split, including those extracted from the PDF; `executive_summary.md` uses the latter. The file is written at the end of a run;
while a run is in progress, use `llm_calls.jsonl` line count as the progress signal.

## Finding schema (findings.json)

| Field | Values and meaning |
|---|---|
| `finding_id` | `DATA-001`, `RNG-002`, `IMG-003`, `CIT-004`, `MAP-005` |
| `module` | DATA, RNG, IMG, CIT, MAP |
| `detector` | deterministic detector that produced it: sequence, reorder, affine, rare_value, duplicate_record, formula, derived_column, precision, exact_target, standardized, seed, exact, perceptual, geometric, copy_move, reference_not_found, doi_mismatch, reference_mismatch, retraction_status, correction_notice, claim_support, and others |
| `status` | `discrepancy` (reportable), `review` (needs a human look), `unassessable` (material missing or unreadable), `consistent` (checked and fine; kept so the report shows what was checked) |
| `severity` | informational, minor, moderate, major, critical: how much it matters if true |
| `confidence` | low, moderate, high, confirmed: how sure the evidence is. Independent of severity |
| `verification` | `unverified`, `confirmed_independent`, `partial`, `refuted` (set by the verifier) |
| `code` | F0 to F4 for randomness, C0 to C6 for citations, `none` otherwise |
| `title`, `description`, `alternative_explanations`, `recommended_action` | prose; LLM prose is accepted only if it introduces no number absent from the engine output, otherwise template prose stays |
| `locations` | file, sheet, cell range, figure and panel, or reference index |
| `quantitative_evidence` | the numbers, copied from engine results |
| `evidence_artifacts` | overlay images, claim records |
| `engine_result_ids` | pointers into `engine_results/` |
| `llm_review` | interpreter proposal and verifier record: checks made, verdict, reasoning; never numbers |

### Randomness codes

| Code | Meaning |
|---|---|
| F0 | No clear anomaly within the assessed scope |
| F1 | Distributional or precision pattern merits review (screens alone never go above F1) |
| F2 | Several blocks show unexplained standardization or transformation relationships |
| F3 | Strong underlying sequence or generation-pattern agreement |
| F4 | A specific computational generation hypothesis matches substantial data and is independently validated (for example a recovered seed) |

### Citation codes

| Code | Meaning |
|---|---|
| C0 | Directly supported by the cited work |
| C1 | Indirectly supported (abstract-only evidence is capped here unless the quote is direct) |
| C2 | Partially supported, scope differs |
| C3 | Unsupported: the cited work does not say it |
| C4 | Contradicted by the cited work |
| C5 | Invalid reference: nobody indexes it, or the DOI points elsewhere |
| C6 | Unable to verify: no source text, quotation failed verification, reference unresolved |

Reference identity statuses in `references_resolved.json`: resolved, mismatch,
doi_mismatch, ambiguous, not_found, unparsed, unavailable. A `not_found` with a failed
route becomes `review`, not a discrepancy. `retracted` true means at least one of
OpenAlex, PubMed, Europe PMC or Crossref carries a retraction notice.

### How the stages change findings

- Mapper: a declared shared control demotes a DATA duplicate to `review`; a declared
  derivation marks it `consistent`; simulated data lowers RNG severity. Declarations only
  lower findings, never raise them.
- Interpreter: rewrites prose; numbers guarded; proposals recorded in `llm_review`.
- Verifier: `refuted` moves a discrepancy to `review` or `consistent` and lowers severity;
  `confirmed_independent` sets confidence to `confirmed`; `partial` leaves severity and
  records what was checked. After a refutation the confidence field describes how sure the
  refutation is (often `confirmed`), not how sure the original finding was; say "refuted,
  with confirmed confidence in the refutation" rather than "confirmed". The `description`
  and `recommended_action` keep their pre-verification text; the verifier's `note` and
  `checks` in `llm_review.verifier` supersede them. A note ending in
  `[numbers not traceable to tools: [...]]` is the number guard flagging a figure the
  verifier quoted that did not appear in a tool result (often a row number taken from a
  range argument); the verdict still stands, but do not repeat that figure as evidence.
