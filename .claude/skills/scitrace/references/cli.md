# SciTRACE command line

All commands: `cd <repo-root> && uv run scitrace <command> ...`. Every command accepts
`--config PATH` (`-c`) with a user `scitrace.toml` that overrides the defaults.

## Commands

| Command | Arguments and options | What it does |
|---|---|---|
| `run BUNDLE --out AUDIT [--no-llm]` | bundle dir, audit dir to create | One shot: ingest, parse, every audit stage, report. `--no-llm` keeps the deterministic stages and template prose. |
| `ingest BUNDLE [--out AUDIT] [--no-copy]` | | Validate layout, hash files, copy read-only originals, write `manifest.json`. Default audit dir: `audit/<bundle-name>`. |
| `verify AUDIT` | | Re-hash `originals/` against `file_checksums.sha256`; exit 1 if anything changed. |
| `parse AUDIT [--show] [--prefer xml\|docx\|pdf]` | | Parse the manuscript: sections, captions, images, references, citation contexts. Most structured format wins; the PDF supplies images. |
| `map AUDIT [--no-llm]` | | Light evidence map: captions to sheets, declared shared controls, derived or simulated variables. Writes `evidence_map.tsv`. |
| `audit AUDIT [--no-llm] [--offline] [--skip-citations]` | | Engines, evidence map, claim judge, interpreter, verifier, report, on an ingested audit dir. |
| `cite AUDIT [--offline] [--all]` | | Resolve the reference list on Crossref, OpenAlex, PubMed, Europe PMC; retraction and correction notices. Writes `parsed/references_resolved.json` and `citations_only/findings.tsv`. |
| `claims AUDIT [--limit N] [--offline]` | | Judge each citation sentence against the cited full text or abstract (needs the gateway and `cite` first). Writes `citation_evidence/claims.json` and `claims_only/findings.tsv`. |
| `report AUDIT` | | Rebuild TSVs, `audit_findings.xlsx`, `full_audit_report.html`, `executive_summary.md` from `findings.json`. |
| `bench [--out DIR] [--n 5] [--seed 0] [--keep]` | | Synthetic bundles with injected anomalies; precision and recall per detector. Never calls the gateway. Results in `benchmarks/results/latest/benchmark_results.json`. |
| `llm-probe [--env .env.claude] [--json]` | | Check the gateway and which protocol it serves. Never prints the key. |
| `version` | | Print the version. |

Exit code 1 with a red message on a missing manifest, a bundle layout error, a missing
parsed manuscript, or a gateway that cannot be reached by `llm-probe`.

## Typical timings (Apple Silicon laptop, three Nature Communications papers)

| Stage | Time |
|---|---|
| ingest + parse | seconds |
| DATA, RNG, IMG engines | 10 s to 1 min |
| CIT identity (four services, cached afterwards) | 1 to 3 min |
| claim judge | about 10 s per LLM call; 60 to 130 citation sentences per paper |
| interpreter | batches of 5 findings per call |
| verifier | sequential, up to 6 tool turns per discrepancy; the longest stage |
| whole run with LLM | 60 to 80 min, 130 to 170 calls, about 0.7 M input tokens |
| whole run `--no-llm` | about 1 min |

## Configuration

Defaults are in `scitrace.toml` at the repo root. Override with `--config` or with
environment variables named `SCITRACE_<SECTION>__<KEY>` (two underscores), for example:

```
SCITRACE_AGENTS__MAX_FINDINGS_PER_STAGE=20 uv run scitrace run <bundle> --out <audit>
SCITRACE_CLAIMS__MAX_CONTEXTS=30 uv run scitrace claims <audit>
SCITRACE_LLM__ENABLED=false uv run scitrace audit <audit>
```

Keys that matter most when driving the tool:

| Key | Default | Meaning |
|---|---|---|
| `general.audit_dir` | `audit` | where `ingest` writes when `--out` is omitted |
| `citations.enabled` | true | query bibliographic services |
| `citations.offline` | false | cache only; misses become unassessable |
| `citations.cache_dir` | `audit/cache` | every API response, keyed without credentials |
| `citations.routes` | crossref, openalex, pubmed, europepmc | order of services |
| `claims.enabled` | true | claim support; under `--no-llm` the stage does not run at all: no claim findings, no `citation_evidence/` |
| `claims.max_contexts` | unset | cap on citation sentences judged; the main cost control |
| `claims.full_text` | true | Europe PMC full text and open-access PDFs, else abstract |
| `agents.mapper`, `agents.interpreter`, `agents.verifier` | true | switch each LLM stage |
| `agents.verifier_statuses` | ["discrepancy"] | which findings the verifier challenges |
| `agents.verifier_min_severity` | minor | ignore lower severities |
| `agents.verifier_max_turns` | 6 | tool turns per finding |
| `agents.max_findings_per_stage` | unset | cap for interpreter and verifier |
| `llm.enabled` | true | master switch for every LLM stage |
| `llm.env_file` | `.env.claude` | CATION_BASE_URL, CATION_API_KEY, CATION_MODEL |
| `llm.protocol` | auto | anthropic or openai, detected by probe |
| `llm.effort_*` | medium/high | effort per stage |

Credentials: `.env.claude` holds the gateway settings; `.env` holds `NCBI_API_KEY` and
`NCBI_EMAIL` for PubMed; `.env.scitrace` is optional and may be absent. Nothing in these
files is ever printed or logged; `llm_calls.jsonl` records prompts and responses only.
