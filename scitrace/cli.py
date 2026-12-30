"""Command line: scitrace run | ingest | parse | map | audit | cite | claims | report | bench."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from scitrace import __version__
from scitrace.config import load_settings

app = typer.Typer(
    name="scitrace",
    help="SciTRACE: Scientific Traceability and Reproducibility Assessment.",
    no_args_is_help=True,
)
console = Console()
err = Console(stderr=True)

ConfigOpt = Annotated[
    Path | None, typer.Option("--config", "-c", help="User scitrace.toml overriding defaults")
]


@app.command()
def version() -> None:
    """Print the SciTRACE version."""
    console.print(__version__)


@app.command()
def ingest(
    bundle: Annotated[Path, typer.Argument(help="Bundle directory (one manuscript)")],
    out: Annotated[Path | None, typer.Option("--out", "-o", help="Audit output directory")] = None,
    config: ConfigOpt = None,
    no_copy: Annotated[bool, typer.Option("--no-copy", help="Do not copy originals")] = False,
) -> None:
    """Register a bundle: validate layout, hash files, copy read-only originals, write manifest."""
    from scitrace.ingest.manifest import BundleLayoutError, register_bundle

    settings = load_settings(config)
    audit = out or Path(settings.general.audit_dir) / bundle.resolve().name
    try:
        manifest = register_bundle(
            bundle, audit, copy_originals=settings.general.copy_originals and not no_copy
        )
    except BundleLayoutError as exc:
        err.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    table = Table(title=f"Bundle {manifest.bundle_id}")
    table.add_column("kind")
    table.add_column("files", justify="right")
    for kind, n in sorted(manifest.coverage.files_by_kind.items()):
        table.add_row(kind, str(n))
    console.print(table)
    cov = manifest.coverage
    console.print(
        f"PDF pages {cov.pdf_pages} | workbooks {cov.workbooks} | sheets {cov.sheets} | "
        f"CSV {cov.csv_files} | images {cov.images}"
    )
    for note in manifest.notes:
        console.print(f"[yellow]note:[/yellow] {note}")
    console.print(f"manifest written to {audit / 'manifest.json'}")


@app.command()
def verify(
    audit: Annotated[Path, typer.Argument(help="Audit directory written by ingest")],
) -> None:
    """Re-hash the read-only originals against file_checksums.sha256."""
    from scitrace.ingest.manifest import verify_checksums

    bad = verify_checksums(audit)
    if bad:
        err.print(f"[red]{len(bad)} file(s) changed since ingest:[/red] " + ", ".join(bad))
        raise typer.Exit(code=1)
    console.print("[green]all checksums match[/green]")


@app.command()
def parse(
    audit_dir: Annotated[Path, typer.Argument(help="Audit directory written by ingest")],
    show: Annotated[bool, typer.Option("--show", help="Print a summary to eyeball")] = False,
    prefer: Annotated[
        str | None, typer.Option("--prefer", help="Manuscript format to use: xml, docx or pdf")
    ] = None,
) -> None:
    """Parse the manuscript (PDF, JATS XML or DOCX): sections, captions, images, references,
    citation contexts. With several formats present the most structured one is used and the
    PDF supplies the images."""
    from scitrace.ingest.manuscript import parse_bundle_manuscript, summarize
    from scitrace.schemas.manifest import Manifest

    manifest = Manifest.model_validate_json((audit_dir / "manifest.json").read_text())
    try:
        document = parse_bundle_manuscript(audit_dir, manifest, prefer=prefer)
    except (FileNotFoundError, ValueError) as exc:
        err.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(
        f"{document.format}: sections {len(document.sections)} | "
        f"captions {len(document.captions)} | images {len(document.images)} | "
        f"references {len(document.references)} | citation contexts {len(document.citations)}"
    )
    if show:
        print(summarize(document))
    console.print(f"document written to {audit_dir / 'parsed' / 'document.json'}")


@app.command("map")
def map_(
    audit_dir: Annotated[Path, typer.Argument(help="Audit directory with a parsed manuscript")],
    config: ConfigOpt = None,
    no_llm: Annotated[bool, typer.Option("--no-llm", help="Sheet links only")] = False,
) -> None:
    """Build the light evidence map: captions to sheets, declared controls, derived variables."""
    from scitrace.mapping.mapper import build_evidence_map, sheets_from_blocks, write_evidence_map
    from scitrace.schemas.document import Document

    settings = load_settings(config)
    doc_path = audit_dir / "parsed" / "document.json"
    if not doc_path.exists():
        err.print("[red]no parsed manuscript; run `scitrace parse` first[/red]")
        raise typer.Exit(code=1)
    document = Document.model_validate_json(doc_path.read_text())
    client = None
    if not no_llm and settings.llm.enabled:
        from scitrace.llm import make_client

        client = make_client(settings.llm, log_path=audit_dir / "llm_calls.jsonl")
    emap = build_evidence_map(
        document, sheets_from_blocks(audit_dir), client, effort=settings.llm.effort_mapper
    )
    write_evidence_map(emap, audit_dir)
    table = Table(title=f"Evidence map ({len(emap.rows)} rows)")
    for col in ("kind", "fig", "panel", "sheet", "status", "text"):
        table.add_column(col)
    for r in emap.rows:
        table.add_row(r.kind, r.fig_id or "", r.panel or "", r.sheet or "", r.status, r.text[:80])
    console.print(table)
    console.print(f"written to {audit_dir / 'evidence_map.tsv'}")


@app.command()
def audit(
    audit_dir: Annotated[Path, typer.Argument(help="Audit directory written by ingest")],
    config: ConfigOpt = None,
    no_llm: Annotated[bool, typer.Option("--no-llm", help="Engines only, no LLM stages")] = False,
    offline: Annotated[
        bool, typer.Option("--offline", help="Citations from the response cache only")
    ] = False,
    skip_citations: Annotated[
        bool, typer.Option("--skip-citations", help="Do not query bibliographic services")
    ] = False,
) -> None:
    """Run every stage: engines, evidence map, claim judge, interpreter, verifier, report."""
    from scitrace.pipeline import run_pipeline

    settings = load_settings(config)
    if offline:
        settings.citations.offline = True
    if skip_citations:
        settings.citations.enabled = False
    if no_llm:
        settings.llm.enabled = False
    if not (audit_dir / "manifest.json").exists():
        err.print(f"[red]{audit_dir} has no manifest.json; run `scitrace ingest` first[/red]")
        raise typer.Exit(code=1)
    result = run_pipeline(audit_dir, settings)
    summary = result.summary
    counts: dict[str, int] = {}
    for f in result.findings:
        counts[f.status] = counts.get(f.status, 0) + 1
    console.print(
        f"files {summary.n_files} | blocks {summary.n_blocks} | vectors {summary.n_vectors} | "
        f"findings {len(result.findings)} {counts}"
    )
    table = Table(title="Findings")
    for col in ("id", "detector", "status", "severity", "confidence", "verified", "title"):
        table.add_column(col)
    for f in result.findings:
        if f.status == "consistent":
            continue
        table.add_row(
            f.finding_id,
            f.detector or "",
            f.status,
            f.severity,
            f.confidence,
            f.verification.replace("_", " "),
            f.title[:70],
        )
    console.print(table)
    for name, info in result.stages.items():
        console.print(f"[cyan]{name}:[/cyan] {info}")
    for note in result.notes:
        console.print(f"[yellow]note:[/yellow] {note}")
    for name, path in result.report_paths.items():
        console.print(f"  {name}: {path}")


@app.command()
def cite(
    audit_dir: Annotated[Path, typer.Argument(help="Audit directory written by ingest")],
    config: ConfigOpt = None,
    offline: Annotated[bool, typer.Option("--offline", help="Response cache only")] = False,
    show_all: Annotated[bool, typer.Option("--all", help="List resolved references too")] = False,
) -> None:
    """Resolve the reference list against Crossref, OpenAlex, PubMed and Europe PMC (M4a)."""
    from scitrace.engines.citation_runner import run_citation_audit
    from scitrace.report.findings_io import write_findings

    settings = load_settings(config)
    if offline:
        settings.citations.offline = True
    if not (audit_dir / "manifest.json").exists():
        err.print(f"[red]{audit_dir} has no manifest.json; run `scitrace ingest` first[/red]")
        raise typer.Exit(code=1)
    findings, result, out = run_citation_audit(audit_dir, settings)
    if out is None:
        for f in findings:
            console.print(f"[yellow]{f.title}:[/yellow] {f.description}")
        raise typer.Exit(code=0)
    table = Table(title=f"References ({out.n_references}) {out.counts}")
    for col in ("ref", "status", "score", "routes", "work"):
        table.add_column(col)
    for r in out.resolutions:
        if r.status == "resolved" and not r.retracted and not show_all:
            continue
        work = r.work or {}
        label = (
            f"{(work.get('authors') or [''])[0]} {work.get('year') or ''} {work.get('doi') or ''}"
        )
        flag = " [red]RETRACTED[/red]" if r.retracted else ""
        table.add_row(
            str(r.index),
            r.status + flag,
            f"{r.score:.2f}" if r.score is not None else "",
            ",".join(r.routes_agreeing),
            label.strip()[:70],
        )
    console.print(table)
    write_findings(findings, audit_dir / "citations_only")
    console.print(
        f"{len(findings)} findings; details in {audit_dir / 'parsed' / 'references_resolved.json'}"
        f" and {audit_dir / 'citations_only' / 'findings.tsv'}"
        f" (runtime {result.runtime_s}s)"
    )


@app.command()
def claims(
    audit_dir: Annotated[Path, typer.Argument(help="Audit directory with references resolved")],
    config: ConfigOpt = None,
    limit: Annotated[
        int | None, typer.Option("--limit", help="Judge only the first N citation contexts")
    ] = None,
    offline: Annotated[
        bool, typer.Option("--offline", help="Source texts from cache only")
    ] = False,
) -> None:
    """Judge whether each citation sentence is supported by the cited work (M4b, needs LLM)."""
    from scitrace.engines.claim_runner import run_claim_audit
    from scitrace.report.findings_io import write_findings

    settings = load_settings(config)
    if limit:
        settings.claims.max_contexts = limit
    if offline:
        settings.citations.offline = True
    if not (audit_dir / "parsed" / "references_resolved.json").exists():
        err.print("[red]run `scitrace cite` first: references_resolved.json is missing[/red]")
        raise typer.Exit(code=1)
    findings, result, out = run_claim_audit(audit_dir, settings)
    if out is None:
        for f in findings:
            console.print(f"[yellow]{f.title}:[/yellow] {f.description}")
        raise typer.Exit(code=0)
    table = Table(title=f"Claims ({out.n_claims}) {out.counts}")
    for col in ("ctx", "ref", "kind", "llm", "final", "src", "quote ok", "rationale"):
        table.add_column(col)
    for r in out.records:
        if r.final_code in ("C0",) and not r.scope_notes:
            continue
        table.add_row(
            r.context_id,
            str(r.ref_index),
            r.kind,
            r.llm_code or "",
            r.final_code,
            r.source_kind[:4],
            "" if r.quote_ok is None else ("yes" if r.quote_ok else "NO"),
            (r.rationale or r.reason or "")[:80],
        )
    console.print(table)
    write_findings(findings, audit_dir / "claims_only")
    console.print(
        f"{len(findings)} findings; {out.llm_calls} LLM calls; details in "
        f"{audit_dir / 'citation_evidence' / 'claims.json'} (runtime {result.runtime_s}s)"
    )


@app.command()
def report(audit_dir: Path, config: ConfigOpt = None) -> None:
    """Export findings as per-module TSV, XLSX, HTML and an executive summary."""
    from scitrace.report.build import build_report

    if not (audit_dir / "findings.json").exists():
        err.print("[red]no findings.json; run `scitrace audit` first[/red]")
        raise typer.Exit(code=1)
    for name, path in build_report(audit_dir).items():
        console.print(f"  {name}: {path}")


@app.command()
def run(
    bundle: Annotated[Path, typer.Argument(help="Bundle directory (manuscript + data)")],
    out: Annotated[Path, typer.Option("--out", help="Audit directory to write")],
    config: ConfigOpt = None,
    no_llm: Annotated[bool, typer.Option("--no-llm", help="Deterministic stages only")] = False,
) -> None:
    """One shot: ingest, parse, audit and report."""
    from scitrace.ingest.manifest import register_bundle
    from scitrace.pipeline import run_pipeline

    settings = load_settings(config)
    if no_llm:
        settings.llm.enabled = False
    manifest = register_bundle(bundle, out, copy_originals=settings.general.copy_originals)
    console.print(f"ingested {len(manifest.files)} files -> {out}")
    if manifest.by_kind("manuscript"):
        from scitrace.ingest.manuscript import parse_bundle_manuscript

        parse_bundle_manuscript(out, manifest)
        console.print("manuscript parsed")
    result = run_pipeline(out, settings)
    counts: dict[str, int] = {}
    for f in result.findings:
        counts[f.status] = counts.get(f.status, 0) + 1
    console.print(f"findings {len(result.findings)} {counts}")
    for note in result.notes:
        console.print(f"[yellow]note:[/yellow] {note}")
    console.print(f"report: {result.report_paths.get('full_audit_report.html')}")


@app.command()
def bench(
    out: Annotated[Path, typer.Option("--out", "-o", help="Working directory")] = Path(
        "benchmarks/results/latest"
    ),
    n: Annotated[int, typer.Option("--n", help="Bundles per arm (clean and injected)")] = 5,
    seed: Annotated[int, typer.Option("--seed")] = 0,
    keep: Annotated[bool, typer.Option("--keep", help="Keep generated bundles and audits")] = False,
    config: ConfigOpt = None,
) -> None:
    """Generate synthetic bundles with injected anomalies and score the detectors."""
    from scitrace.bench.evaluate import run_benchmark

    settings = load_settings(config)
    result = run_benchmark(out, settings, n_bundles=n, seed=seed, keep=keep)
    table = Table(
        title=f"Detector scores ({result.injected_bundles} injected, "
        f"{result.clean_bundles} clean bundles)"
    )
    for col in ("detector", "tp", "fp", "fn", "precision", "recall"):
        table.add_column(col, justify="right" if col != "detector" else "left")
    for det, s in sorted(result.per_detector.items()):
        fmt = lambda x: "-" if x is None else f"{x:.2f}"  # noqa: E731
        table.add_row(det, str(s.tp), str(s.fp), str(s.fn), fmt(s.precision), fmt(s.recall))
    console.print(table)
    console.print(f"reportable findings on clean bundles: {result.clean_findings}")
    if result.missed:
        console.print(f"[yellow]missed: {len(result.missed)}[/yellow] (see benchmark_results.json)")
    console.print(f"results written to {out / 'benchmark_results.json'}")


@app.command("llm-probe")
def llm_probe(
    env_file: Annotated[
        Path, typer.Option("--env", help="Env file with the gateway settings")
    ] = Path(".env.claude"),
    as_json: Annotated[bool, typer.Option("--json", help="Machine-readable output")] = False,
) -> None:
    """Check which protocol the LLM gateway serves. Never prints the key."""
    from scitrace.llm import GatewayConfig, LLMUnavailable, probe_gateway

    try:
        cfg = GatewayConfig.from_env(env_file)
    except LLMUnavailable as exc:
        err.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    result = probe_gateway(cfg)
    if as_json:
        console.print_json(
            json.dumps({**cfg.redacted(), **result.__dict__, "protocol": result.protocol})
        )
        return
    console.print(f"gateway  {cfg.base_url}")
    console.print(f"model    {cfg.model}")
    console.print(f"reachable: {result.reachable}  /models HTTP {result.models_status}")
    console.print(f"anthropic /messages: {result.anthropic_messages}")
    console.print(f"openai /chat/completions: {result.openai_chat}")
    if result.models:
        console.print(f"models advertised: {', '.join(result.models[:20])}")
    for name, msg in result.errors.items():
        console.print(f"[yellow]{name}:[/yellow] {msg}")
    if result.protocol:
        console.print(f"[green]protocol to use: {result.protocol}[/green]")
    else:
        console.print("[red]no usable protocol detected[/red]")
        raise typer.Exit(code=1)


if __name__ == "__main__":
    app()
