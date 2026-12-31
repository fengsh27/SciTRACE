# SciTRACE

Scientific Traceability and Reproducibility Assessment: an agent that checks whether the
claims of a published paper are supported by the paper's own evidence (source data
workbooks, figure panels, reference list), documents every discrepancy with the evidence
behind it, and says plainly which results could not be assessed.

Phase I scope (`docs/phase1_design.md`): data duplication and mathematical relationships,
randomness forensics, image duplication, citation verification. Python only; no R, no Docker.

Guiding principle: a discrepancy, an unexplained numerical pattern or an image similarity is
technical evidence with alternative explanations, never a statement about intent. Missing
material is reported as not assessable, not as a finding.

## What it checks

| Module | Finding ids | What the deterministic engines look for |
|---|---|---|
| Data (DATA) | `DATA-nnn` | shared sequences (also transposed), reordered copies, affine and sign-flipped copies, scattered high-precision shared values, duplicate identifiers and identical records, formula graph and stale cached values, undeclared derived columns |
| Randomness (RNG) | `RNG-nnn` | precision screens, exact-target means and SDs, standardized-sequence reuse, seed recovery for R, Python and NumPy generators; codes F0 to F4 |
| Images (IMG) | `IMG-nnn` | panel duplication across and within figures: identical, resized, flipped or rotated, cropped or shifted copies, copy-move patches; each with a side-by-side overlay |
| Citations (CIT) | `CIT-nnn` | every reference resolved on Crossref, OpenAlex, PubMed and Europe PMC: references nobody indexes, DOIs that point elsewhere, wrong years, authors, volumes or pages, retraction and correction notices; then each citation sentence judged against the cited work's text, codes C0 to C6 |
| Evidence map (MAP) | `MAP-nnn` | which sheets feed which figure panels; declared shared controls, derived or simulated variables, which lower findings but never raise them |

Every number in a report comes from these engines. Four reasoning stages (evidence mapper,
citation claim judge, interpreter, verifier) add declarations, judgements, prose and an
independent challenge of each discrepancy; each stage sits behind a guard that rejects any
answer introducing a number the engines did not produce.

## Using SciTRACE from Claude Code (recommended)

The normal way to use SciTRACE is the `scitrace` skill for Claude Code. The Claude Code
session performs the reasoning stages itself, so no model API key and no LLM gateway are
needed. The only requirements are Python (installed for you by `uv`), network access to the
public bibliographic services, and a Claude Code subscription.

### 1. Install

```bash
git clone https://github.com/fengsh27/SciTRACE.git ~/projects/github/SciTRACE
cd ~/projects/github/SciTRACE
uv sync                      # creates the Python 3.12 environment with every dependency
uv run scitrace version      # prints the version when the install worked
```

`uv` is the only tool you need beforehand (https://docs.astral.sh/uv/). Optional: an NCBI
API key in a git-ignored `.env` file (`NCBI_API_KEY=...`) raises the PubMed rate limit;
everything works without it.

### 2. Make the skill available to Claude Code

Either start Claude Code inside the checkout, where the skill is already a project skill,
or copy it into the project you work in:

```bash
cp -r ~/projects/github/SciTRACE/.claude/skills/scitrace  <your-project>/.claude/skills/
# or, for every session on this machine:
cp -r ~/projects/github/SciTRACE/.claude/skills/scitrace  ~/.claude/skills/
```

If the checkout is not at `~/projects/github/SciTRACE`, set `SCITRACE_HOME` to its path.

### 3. Prepare a bundle

A bundle is one directory per manuscript:

```
<bundle>/
  manuscript.pdf        required unless manuscript.xml (JATS) or manuscript.docx is present
  manuscript.xml        optional JATS full text; parsed in preference to the PDF
  source_data/          .xlsx .csv .tsv: Source Data workbooks and tables
  supplementary/        supplementary PDFs and figure images
  bundle.yaml           optional: title, doi, journal, and file-role overrides
```

For an open-access paper in Europe PMC, let the skill build it ("fetch PMC11615295 as a
bundle into ~/papers"), or run the helper yourself:

```bash
uv run python scripts/fetch_europepmc.py PMC11615295 --out ~/papers
```

For your own files, `.claude/skills/scitrace/scripts/make_bundle.py` lays them out:

```bash
python3 .claude/skills/scitrace/scripts/make_bundle.py ~/papers/my-paper \
    --manuscript paper.pdf --data Source_Data.xlsx --supp supplement.pdf
```

Papers without Source Data can still be audited; the DATA and RNG modules then report
their results as unassessable.

### 4. Run an audit

In Claude Code, ask in plain words, for example:

```
Use the scitrace skill to audit ~/papers/PMC11615295.
```

What happens:

1. A deterministic baseline runs first (about one minute): ingest, parse, the four engines,
   the reference resolution and a first report.
2. The skill tells you what the baseline found, the caps it will use for the reasoning
   stages and the expected time, then continues into the session rounds. In each round the
   session answers the pending prompts (evidence declarations, claim judgements,
   interpretations, verifications) and re-applies them through the guards. A Nature
   Communications paper takes roughly 45 to 60 minutes of session work with the default caps.
3. When the rounds are complete the final report is written to the audit directory, by
   default `audit/<bundle-name>` beside the folder that holds your bundles.

Ask for "a quick engines-only check" to stop after the baseline. Caps (`--max-contexts`,
`--max-findings`) limit how many citation sentences and findings the reasoning stages
handle; the skill proposes them and you can change them.

### 5. Read the results

Start with `executive_summary.md`, then `full_audit_report.html` in the audit directory.
`audit_findings.xlsx` has one sheet per module; the per-module TSVs
(`data_duplication_report.tsv`, `random_pattern_report.tsv`, `image_similarity_report.tsv`,
`citation_verification_report.tsv`, `claim_evidence_mapping.tsv`) hold the same findings
as tables. `image_comparisons/` holds the overlay images, `citation_evidence/claims.json`
the claim judgements, `parsed/references_resolved.json` the reference records.

Each finding carries four independent labels:

| Label | Values | Meaning |
|---|---|---|
| status | discrepancy, review, unassessable, consistent | what kind of result it is; `consistent` findings are kept so the report shows what was checked |
| severity | informational, minor, moderate, major, critical | how much it would matter if true |
| confidence | low, moderate, high, confirmed | how sure the evidence is |
| verification | unverified, confirmed_independent, partial, refuted | what the verifier concluded after challenging it with read-only tools and independent recomputation |

Follow-up questions ("explain DATA-003", "why was CIT-012 refuted", "is reference 27
retracted") are answered from the audit files without re-running anything.

## Command line (for developers and unattended runs)

The package behind the skill is also a CLI. It can run the reasoning stages itself through
an institutional LLM gateway configured in a git-ignored `.env.claude` (copy `.env.example`
and fill in the values); the skill never needs that file.

```bash
uv run scitrace run <bundle> --out <audit>             # one shot with the gateway: ingest, parse, audit, report
uv run scitrace run <bundle> --out <audit> --no-llm    # engines only; the baseline the skill starts from
uv run scitrace ingest <bundle> --out <audit>          # manifest, checksums, read-only copy of the originals
uv run scitrace parse <audit> --show                   # manuscript -> parsed/document.json
uv run scitrace audit <audit> [--no-llm] [--offline]   # every stage on an ingested audit dir
uv run scitrace cite <audit>                           # reference identity only
uv run scitrace claims <audit> --limit 10              # claim judge through the gateway
uv run scitrace map <audit>                            # evidence map
uv run scitrace report <audit>                         # rebuild TSVs, XLSX, HTML and the summary
uv run scitrace verify <audit>                         # re-hash the read-only originals
uv run scitrace bench --n 10                           # synthetic benchmark, precision and recall per detector
uv run scitrace llm-probe                              # which protocol the gateway serves; never prints the key
uv run pytest                                          # unit and integration tests; never reach the network or the gateway
```

Configuration lives in `scitrace.toml`; override keys with `--config my.toml` or with
environment variables `SCITRACE_<SECTION>__<KEY>`. Bibliographic responses are cached under
`audit/cache/` with credentials stripped, so a re-run is free and `--offline` replays it
without network. Optional `.env.scitrace` values move Crossref to its polite pool
(`CROSSREF_MAILTO`) and add an OpenAlex key.

Audit directory layout: `manifest.json`, `file_checksums.sha256`, `originals/`, `parsed/`
(document, cells, blocks, panels, references, evidence map), `engine_results/*.json`,
`findings.json` and `findings.tsv`, the per-module TSVs, `audit_findings.xlsx`,
`full_audit_report.html`, `executive_summary.md`, `image_comparisons/`,
`citation_evidence/`, `audit_summary.json`, and, after a skill run, `llm_work/` with the
prompts and answers of the session rounds.

## How the skill does the reasoning stages

`.claude/skills/scitrace/scripts/llm_pipeline.py` runs the unchanged stage code with a replay
client. A prompt whose answer exists under `<audit>/llm_work/responses/` is served from the
file and validated against the stage's schema; a prompt without an answer is written as a
packet under `llm_work/pending/<stage>/` and the round stops there. The session (and its
subagents) answer the packets as JSON files, and the next round applies them through the same
guards the package applies to any model reply. When the driver prints `complete`, the report
is built and `audit_summary.json` records `llm_mode: claude-code-skill`. The same skill
folder holds three more helpers: `tool.py` exposes the verifier's read-only tools from the
shell, `digest_audit.py` prints a compact digest of an audit or one finding in full, and
`env_check.sh` checks the prerequisites without printing any secret.

## Documentation

- `docs/phase1_design.md`: design, boundary rules, milestones and what each one delivered.
- `docs/real_data_testing.md`: results on real open-access papers.
- `docs/prior_art_survey.md`: the tools and methods SciTRACE builds on.
- `docs/TODO/`: known issues with analysis and proposed fixes.
- `.claude/skills/scitrace/references/`: the skill's own references (commands, bundle format,
  audit layout, reporting rules, session rounds).
