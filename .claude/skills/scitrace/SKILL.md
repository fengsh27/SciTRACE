---
name: scitrace
description: Run and interpret SciTRACE, the Scientific Traceability and Reproducibility Assessment agent, from Claude Code. Use this skill whenever the user wants to audit, check, verify or assess a scientific paper or manuscript against its own source data, figures or references; mentions duplicated data, generated or fabricated numbers, image reuse, retracted or mis-cited references, claim support, reproducibility or traceability; names a bundle directory, an audit directory, a PMCID, or any of the finding ids DATA-, RNG-, IMG-, CIT-, MAP-; or asks what a SciTRACE finding, code (F0-F4, C0-C6), status or report means. Also use it to run the benchmark, fetch an open-access paper as a bundle, or explain the pipeline. Prefer it even when the user only says "check this paper" or "is this reference real".
---

# SciTRACE

SciTRACE checks whether a published paper's claims are supported by the paper's own
evidence: source data workbooks, figure panels, and the reference list. Deterministic
engines compute every number. Four bounded reasoning stages (evidence mapper, citation
claim judge, interpreter, verifier) are performed by this Claude Code session, each behind
a guard that rejects answers introducing numbers the engines did not produce. Missing
material is reported as unassessable, never as a finding. No API key and no external model
service are involved; the session is the model.

## Prerequisites

The engines live in the SciTRACE Python package. Until the package is installable on its
own, the skill runs it from a checkout.

- Checkout root: `~/projects/github/SciTRACE` unless `SCITRACE_HOME` is set or the user
  names another clone. Verify with `test -f <root>/scitrace.toml`. The user's own project
  folder is not the root, even when it holds `data/` and `audit/` trees.
- Run every package command as `cd <root> && uv run scitrace ...`, because `scitrace.toml`
  and the package's response cache `audit/cache/` resolve relative to the working directory
  (the cache belongs in the checkout). Bundles and audit directories live anywhere: always
  pass them as absolute paths, never as `audit/<name>` relative to the checkout.
- Before the first pipeline command in a session, run `bash <skill>/scripts/env_check.sh`.
  It checks the checkout, uv, the package, network access to the bibliographic services
  and the optional NCBI key, and prints key names only. Questions answered from an existing
  audit need no check.
- Never print, echo, cat or commit any `.env*` file. Never send the user's email address
  to any service. `audit/`, `data/` and `benchmarks/results/` are git-ignored and stay
  out of commits.

## How an audit runs

An audit has two parts, always in this order:

1. **Baseline** (deterministic, about 1 minute): ingest, parse, the DATA, RNG, IMG and
   CIT-identity engines, and the report. Command:
   `scitrace run <bundle> --out <audit> --no-llm`. The flag means "engines only"; it is the
   first step of every audit, not a separate mode. Citations still query four public
   services. Run it in the foreground without asking.
2. **Session rounds** (the reasoning stages, done by you): follow
   `references/session-pipeline.md`. Repeat `uv run python <skill>/scripts/llm_pipeline.py
   <audit> run [caps]`, answering the packets it writes under `<audit>/llm_work/pending/`
   (fan the large stages out to subagents), until it prints `complete`. Then the report
   carries the evidence map, claim-support findings, interpreted prose and verifier verdicts.

Any request to run the skill on a paper or bundle, or to audit, check or assess a paper,
means both parts. After the baseline, tell the user what it found (counts from
`digest_audit.py`), the caps you will use for the rounds (`--max-contexts`,
`--max-findings`; see the reference for defaults and timings) and the expected session
time, and continue straight into round 1 in the same turn; do not wait for a reply. The
user can interrupt and change the caps. Keep the same caps for every round of one audit. When the user asks only for a quick, deterministic or
engines-only check, stop after the baseline and say which stages did not run (evidence
declarations, claim support, interpretation, verification).

Other commands:

| User wants | Command | Time |
|---|---|---|
| Re-run engines on an existing audit | `scitrace audit <audit> --no-llm [--offline] [--skip-citations]` | about 1 min |
| References only | `scitrace cite <audit> [--offline] [--all]` | 1 to 3 min |
| Rebuild report files | `scitrace report <audit>` | seconds |
| Detector benchmark | `scitrace bench [--n 5] [--seed 0]` | 1 to 3 min |
| Fetch an open-access paper | `python3 <skill>/scripts/make_bundle.py <dir> --pmcid <PMCID>` | 1 to 5 min |

See `references/cli.md` for flags, config keys and timings.

## Workflow

1. **Locate or build the bundle.** A bundle is one directory per manuscript with
   `manuscript.pdf`, `manuscript.xml` (JATS) or `manuscript.docx`, plus optional
   `source_data/` and `supplementary/`. From a PMCID or from loose files, use
   `scripts/make_bundle.py`. Details in `references/bundle-format.md`.
2. **Choose the audit directory.** Default: an `audit/<bundle-name>` folder beside the
   bundle's data tree. For `~/x/data/real/PMC1` that is `~/x/audit/PMC1`; for a bundle not
   under a `data` folder, `<bundle-parent>/audit/<bundle-name>`. Never write into the
   SciTRACE checkout unless the bundle is there or the user asks. Say where the audit will
   be written. If it already exists, ask whether to reuse it (`scitrace audit`) or
   overwrite.
3. **Run** the baseline, then the session rounds, as described above. Report progress as
   rounds: which stage, how many packets, how many answered.
4. **Read the results.** Run `python3 <skill>/scripts/digest_audit.py <audit>` and read
   `<audit>/executive_summary.md`. Use `digest_audit.py <audit> --finding <ID>` for one
   finding with its evidence, prose and verifier record, and `--reference N` for a
   reference's resolution record (routes, score, notices). Open the per-module TSVs,
   `image_comparisons/`, `citation_evidence/claims.json` and
   `parsed/references_resolved.json` for detail. Layout in `references/audit-layout.md`.
5. **Report to the user** following `references/reporting.md`: lead with coverage and
   counts, then discrepancies by severity with finding ids, then what was refuted or is
   unassessable. Severity and confidence are separate; never merge them. Never describe
   a finding as misconduct, fraud or intent; the evidence has alternative explanations
   and the judgement is a person's.
6. **Answer follow-ups from the artifacts**, not by re-running. Re-run only when the
   user changes the bundle, the configuration or asks for a stage that was skipped.

## Rules the skill never breaks

- Every number you report comes from an artifact (findings, engine results, summary).
  Do not compute new statistics in prose; if the user wants one, quote the artifact or
  say it is not in the audit.
- "Unassessable" means the material was missing or unreadable; it is not evidence of a
  problem and must be presented as a coverage gap.
- A refuted finding stays in the report with verification `refuted`; tell the user why
  it was refuted (the verifier record in `llm_review`) rather than hiding it.
- Reports are local files. Do not publish, upload or email them unless asked.
- Do not edit files inside an audit directory by hand; regenerate with `scitrace report`.
- When answering packets, follow each packet's `system` instructions and its schema. Quote
  only text that exists in the input; invent no numbers. The guards reject the rest.

## When something fails

- `has no manifest.json`: the path is a bundle, not an audit; use `scitrace run`, or
  `scitrace ingest` then `audit`.
- `BundleLayoutError` or "no manuscript": add `manuscript.pdf`, or a `bundle.yaml` with a
  `manuscript:` key (see `references/bundle-format.md`).
- `has no findings.json` from the session driver: run the baseline first.
- `findings.json already carries LLM-stage results`: the audit was completed before; pass
  `--accept-baseline` to the driver to build on it, or re-run the baseline to start over.
- Citation routes failing (HTTP 5xx, timeouts): the run continues; such references are
  `unavailable` or `review`, not `not_found`. `--offline` replays from the cache.
- Europe PMC down while building a bundle: `make_bundle.py --pmcid` fails; fetch the PDF,
  the JATS XML (NCBI efetch) and the supplementary files from the publisher by hand and
  lay them out with `make_bundle.py` from loose files.
- Very large finding counts on a first real paper usually mean tool-export tables with
  columns equal by construction; see `docs/TODO/001-tool-export-header-lexicon.md`.

## Reference files

- `references/cli.md`: commands, flags, config keys and env overrides, timings.
- `references/bundle-format.md`: bundle layout, bundle.yaml, formats, fetching from Europe PMC.
- `references/audit-layout.md`: every artifact, the finding schema, codes and statuses.
- `references/reporting.md`: wording rules and the summary template.
- `references/session-pipeline.md`: the round loop, packet and response formats, stage
  notes, default caps, subagent fan-out and brief.
