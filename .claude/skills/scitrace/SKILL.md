---
name: scitrace
description: Run and interpret SciTRACE, the Scientific Traceability and Reproducibility Assessment agent, from Claude Code. Use this skill whenever the user wants to audit, check, verify or assess a scientific paper or manuscript against its own source data, figures or references; mentions duplicated data, generated or fabricated numbers, image reuse, retracted or mis-cited references, claim support, reproducibility or traceability; names a bundle directory, an audit directory, a PMCID, or any of the finding ids DATA-, RNG-, IMG-, CIT-, MAP-; or asks what a SciTRACE finding, code (F0-F4, C0-C6), status or report means. Also use it to run the benchmark, fetch an open-access paper as a bundle, or explain the pipeline. Prefer it even when the user only says "check this paper" or "is this reference real".
---

# SciTRACE

SciTRACE checks whether a published paper's claims are supported by the paper's own
evidence: source data workbooks, figure panels, and the reference list. Deterministic
engines compute every number; the LLM is used only in four bounded places (evidence
mapper, citation claim judge, interpreter, verifier), each with a guard. Missing material
is reported as unassessable, never as a finding.

## Prerequisites

The CLI runs from the repository root, because `scitrace.toml`, `.env.claude`, `.env`
and the response cache `audit/cache/` resolve relative to the working directory.

- Repository root: `~/projects/github/SciTRACE` unless the user says otherwise, or the
  environment variable `SCITRACE_HOME` is set. Verify with `test -f <root>/scitrace.toml`.
- Run every command as `cd <root> && uv run scitrace ...`. Absolute paths for bundles and
  audit directories may live anywhere outside the repo.
- Before the first command that runs a pipeline stage in a session, run
  `bash <skill>/scripts/env_check.sh <root>`. It reports whether uv, the env files and
  the LLM gateway are usable and never prints key values. If the gateway is unreachable,
  offer `--no-llm`. Questions answered from an existing audit need no check.
- Never print, echo, cat or commit `.env`, `.env.claude` or `.env.scitrace`. Never send
  the user's email address to any service. `audit/`, `data/` and `benchmarks/results/`
  are git-ignored and stay out of commits.

## Choose the mode

| User wants | Command | Time, cost | Confirm first? |
|---|---|---|---|
| Quick deterministic check | `scitrace run <bundle> --out <audit> --no-llm` | about 1 min; free; citations still query four public services | No |
| Full audit, LLM stages done in this session (no gateway, no API tokens) | baseline `--no-llm`, then the round loop of `scripts/llm_pipeline.py` | 1 min baseline; then rounds driven by you and subagents, 1 to 3 hours of session work per paper | Yes: agree the caps first |
| Full audit through the gateway (unattended) | `scitrace run <bundle> --out <audit>` | 60 to 80 min; 130 to 170 gateway calls, about 0.7 M input tokens | Yes, once per run |
| Re-run stages on an existing audit | `scitrace audit <audit> [--no-llm] [--offline] [--skip-citations]` | as above | Yes if LLM |
| References only | `scitrace cite <audit> [--offline] [--all]` | 1 to 3 min | No |
| Claim support only | `scitrace claims <audit> [--limit N] [--offline]` | about 10 s per LLM call | Yes |
| Rebuild report files | `scitrace report <audit>` | seconds | No |
| Detector benchmark | `scitrace bench [--n 5] [--seed 0]` | 1 to 3 min; never calls the gateway | No |
| Fetch an open-access paper | `uv run python scripts/fetch_europepmc.py <PMCID> --out <dir>` | 1 to 5 min | No |

Session mode is the default when the user wants the LLM stages: it costs no API tokens.
Use the gateway only when the user asks for it or wants an unattended run.
Confirmation for an LLM run means: say what will run, the expected duration and the
rough token cost, and wait for a yes. A clear instruction in the user's message such as
"run the full pipeline on X" counts as that yes. Cost caps live in `scitrace.toml`
(`claims.max_contexts`, `agents.max_findings_per_stage`) and can be set per run with
environment variables, for example `SCITRACE_AGENTS__MAX_FINDINGS_PER_STAGE=20`.
See `references/cli.md` for every flag and override.

## Workflow

1. **Locate or build the bundle.** A bundle is one directory per manuscript with
   `manuscript.pdf`, `manuscript.xml` (JATS) or `manuscript.docx`, plus optional
   `source_data/` and `supplementary/`. From a PMCID, use `scripts/make_bundle.py` or the
   repo's `scripts/fetch_europepmc.py`. From loose files, `scripts/make_bundle.py` lays
   them out. Details in `references/bundle-format.md`.
2. **Agree on the audit directory.** Default `<root>/audit/<bundle-name>`; the user may
   put it anywhere. Say where it will be written. If it already exists, ask whether to
   reuse it (`scitrace audit`) or overwrite.
3. **Run.** Deterministic runs in the foreground. For session mode, follow
   `references/session-pipeline.md`: baseline `--no-llm`, then repeat
   `uv run python <skill>/scripts/llm_pipeline.py <audit> run`, answering the packets it
   writes under `<audit>/llm_work/pending/` (fan the large stages out to subagents) until it
   prints `complete`. Gateway runs go in the background
   (`run_in_background`), then poll instead of waiting: the number of lines in
   `<audit>/llm_calls.jsonl` grows about one per 10 s, `engine_results/` appears after
   the engines, and `full_audit_report.html` marks completion. Report progress in those
   terms when asked. Do not kill a slow run; the verifier stage is sequential and long.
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

## When something fails

- `has no manifest.json`: the path is a bundle, not an audit; use `scitrace run`, or
  `scitrace ingest` then `audit`.
- `BundleLayoutError` or "no manuscript": add `manuscript.pdf`, or a `bundle.yaml` with a
  `manuscript:` key (see `references/bundle-format.md`).
- Gateway errors or `LLMUnavailable`: run `scitrace llm-probe`; if still failing, offer
  `--no-llm` and say which stages are skipped (mapper, claim judge, interpreter, verifier).
- Citation routes failing (HTTP 5xx, timeouts): the run continues; such references are
  `unavailable` or `review`, not `not_found`. `--offline` replays from the cache.
- Very large finding counts on a first real paper usually mean tool-export tables with
  columns equal by construction; see `docs/TODO/001-tool-export-header-lexicon.md`.

## Reference files

- `references/cli.md`: commands, flags, config keys and env overrides, timings.
- `references/bundle-format.md`: bundle layout, bundle.yaml, formats, fetching from Europe PMC.
- `references/audit-layout.md`: every artifact, the finding schema, codes and statuses.
- `references/reporting.md`: wording rules and the summary template.
- `references/session-pipeline.md`: the round loop, packet and response formats, stage
  notes, subagent fan-out and brief, for LLM stages without the gateway.
