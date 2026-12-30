#!/usr/bin/env python3
"""Run the LLM stages of a SciTRACE audit from a Claude Code session, without the gateway.

    cd <repo-root> && uv run python .claude/skills/scitrace/scripts/llm_pipeline.py <audit> run
    ... answer the packets under <audit>/llm_work/pending/ by writing <audit>/llm_work/responses/<key>.json
    ... run again; repeat until it prints "complete"
    uv run python .../llm_pipeline.py <audit> status        last round's pending summary
    uv run python .../llm_pipeline.py <audit> reset --yes   forget responses and start over

How it works. The stage code of the package (evidence mapper, claim splitter and judge,
interpreter, verifier) is unchanged; it is given a replay client instead of the gateway client.
Every request the stages would have sent to the LLM is looked up in llm_work/responses/ by a
key derived from the stage and the prompt. A request with a response is served from the file,
validated against the stage's schema, and goes through the same guards as a gateway reply
(verbatim spans, quotation verification, the number guard, verdict application). A request
without a response is written as a packet under llm_work/pending/ and the round stops at that
stage. Each round starts from the deterministic findings (llm_work/findings_base.json, captured
from the --no-llm run), so rounds are repeatable and a session can stop at any point.

Prerequisite: `scitrace run <bundle> --out <audit> --no-llm` (or `scitrace audit <audit> --no-llm`).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

GROUP_FIRST = {"mapper", "claim_split"}  # independent of each other; may be pending together
STAGE_HELP = {
    "mapper": "Read the captions and methods; list verbatim declarations (shared controls, derived or simulated variables, sample sizes). An empty list is valid.",
    "claim_split": "Split each citation sentence into the claims attributed to its reference markers (verbatim spans).",
    "claim_judge": "Judge one claim against the cited work's text. Quote must be copied character for character from the given text; it is verified by string match.",
    "claim_judge_retry": "The previous quote was not found verbatim. Copy an exact passage, or answer C3 with quote null.",
    "interpreter": "Rewrite the prose of up to five findings. Use only numbers that appear in the input; any new number rejects the whole item.",
    "verifier": "Challenge one finding with the read-only tools (scripts/tool.py), then give the verdict. Numbers in the note must come from the finding or from tool results.",
}


class PendingLLM(RuntimeError):
    """Raised when a stage needs a response that has not been written yet."""


def key_for(stage: str, user: str) -> str:
    return f"{stage}-{hashlib.sha1(user.encode('utf-8')).hexdigest()[:12]}"


def _placeholder(stage: str, schema: type[BaseModel]) -> BaseModel:
    """A neutral reply for a request that has no response yet. It keeps the stage code running so
    every request of the stage gets collected in one round; the round's results are discarded."""
    name = schema.__name__
    if name == "Declarations":
        return schema.model_validate({"rows": []})
    if name == "InterpretationBatch":
        return schema.model_validate({"items": []})
    if name == "ClaimSplitBatch":
        return schema.model_validate({"contexts": []})
    if name == "Judgement":
        if stage == "claim_judge_retry":  # must stay 'quote_unverified' so the first answer is kept
            data = {
                "code": "C0",
                "quote": "\u0000pending\u0000",
                "direct": False,
                "rationale": "pending",
                "confidence": "low",
            }
        else:
            data = {
                "code": "C3",
                "quote": None,
                "direct": False,
                "rationale": "pending",
                "confidence": "low",
            }
        return schema.model_validate(data)
    raise PendingLLM(f"no placeholder for {name} ({stage})")


class ReplayClient:
    """Stands in for scitrace.llm.LLMClient. Serves responses from files, records the rest."""

    def __init__(self, work: Path) -> None:
        self.work = work
        self.pending_dir = work / "pending"
        self.resp_dir = work / "responses"
        self.log_dir = work / "tool_log"
        self.resp_dir.mkdir(parents=True, exist_ok=True)
        self.pending: dict[str, dict[str, Any]] = {}
        self.served: list[dict[str, Any]] = []
        self.blocked_stage: str | None = None
        self._verdict: dict[str, Any] | None = None
        self._lock = threading.Lock()

    # -- helpers -----------------------------------------------------------------------
    def _response(self, key: str) -> dict[str, Any] | None:
        p = self.resp_dir / f"{key}.json"
        if not p.exists():
            return None
        try:
            return json.loads(p.read_text())
        except json.JSONDecodeError as exc:
            return {"__invalid_json__": str(exc)}

    def _blocked(self, stage: str) -> bool:
        b = self.blocked_stage
        if b is None or b == stage:
            return False
        return not ({b, stage} <= GROUP_FIRST)

    def _record(self, stage: str, key: str, packet: dict[str, Any]) -> None:
        with self._lock:
            if self.blocked_stage is None or (
                stage in GROUP_FIRST
                and self.blocked_stage in GROUP_FIRST
                and stage < self.blocked_stage
            ):
                self.blocked_stage = stage if self.blocked_stage is None else self.blocked_stage
            self.pending[key] = packet

    # -- LLMClient surface used by the stages --------------------------------------------
    def complete_structured(
        self, *, stage: str, system: str, user: str, schema: type[BaseModel], **_: Any
    ) -> BaseModel:
        key = key_for(stage, user)
        if stage == "verifier_verdict" and self._verdict is not None:
            data, self._verdict = self._verdict, None
            obj = schema.model_validate(data)
            self.served.append({"stage": stage, "key": key, "embedded": True})
            return obj
        if self._blocked(stage):
            raise PendingLLM(f"{stage} waits for {self.blocked_stage}")
        data = self._response(key)
        packet = {
            "key": key,
            "stage": stage,
            "what": STAGE_HELP.get(stage, ""),
            "system": system,
            "user": user,
            "response_schema": schema.model_json_schema(),
            "response_path": str(self.resp_dir / f"{key}.json"),
        }
        if data is not None:
            if "__invalid_json__" in data:
                packet["validation_error"] = (
                    f"response is not valid JSON: {data['__invalid_json__']}"
                )
            else:
                try:
                    obj = schema.model_validate(data)
                    self.served.append({"stage": stage, "key": key})
                    return obj
                except ValidationError as exc:
                    packet["validation_error"] = str(exc)[:3000]
        self._record(stage, key, packet)
        return _placeholder(stage, schema)

    def run_tools(
        self,
        *,
        stage: str,
        system: str,
        user: str,
        tools: list[dict[str, Any]],
        handler: Any,
        **_: Any,
    ) -> tuple[str, list[dict[str, Any]]]:
        key = key_for(stage, user)
        if self._blocked(stage):
            raise PendingLLM(f"{stage} waits for {self.blocked_stage}")
        finding_id = _finding_id_from_prompt(user)
        log_path = self.log_dir / f"{finding_id or key}.jsonl"
        data = self._response(key)
        packet = {
            "key": key,
            "stage": stage,
            "finding_id": finding_id,
            "what": STAGE_HELP["verifier"],
            "system": system,
            "user": user,
            "tools": [
                {
                    "name": t["name"],
                    "description": t["description"],
                    "input": t["input_schema"].get("properties", {}),
                }
                for t in tools
            ],
            "tool_log": str(log_path),
            "response_schema": {
                "type": "object",
                "required": ["prose", "verdict"],
                "properties": {
                    "prose": {
                        "type": "string",
                        "description": "your analysis in prose, after the tool calls",
                    },
                    "transcript": {
                        "type": "array",
                        "description": "optional; taken from tool_log when absent",
                        "items": {
                            "type": "object",
                            "properties": {
                                "tool": {"type": "string"},
                                "args": {"type": "object"},
                                "result": {"type": "string"},
                            },
                        },
                    },
                    "verdict": {
                        "type": "object",
                        "required": ["verdict", "severity", "confidence", "note", "checks"],
                        "properties": {
                            "verdict": {
                                "enum": [
                                    "confirmed_independent",
                                    "refuted",
                                    "partial",
                                    "unverified",
                                ]
                            },
                            "severity": {
                                "enum": ["informational", "minor", "moderate", "major", "critical"]
                            },
                            "confidence": {"enum": ["low", "moderate", "high", "confirmed"]},
                            "note": {"type": "string"},
                            "checks": {"type": "array", "items": {"type": "string"}},
                            "alternatives_tested": {"type": "array", "items": {"type": "string"}},
                        },
                    },
                },
            },
            "response_path": str(self.resp_dir / f"{key}.json"),
        }
        if (
            data is not None
            and "__invalid_json__" not in data
            and isinstance(data.get("verdict"), dict)
        ):
            transcript = data.get("transcript")
            if transcript is None:
                transcript = _read_log(log_path)
            self._verdict = data["verdict"]
            self.served.append({"stage": stage, "key": key, "tool_calls": len(transcript)})
            return str(data.get("prose", "")), transcript
        if data is not None:
            packet["validation_error"] = (
                data.get("__invalid_json__") or "response needs a 'verdict' object (and 'prose')"
            )
        self._record(stage, key, packet)
        raise PendingLLM(f"{stage} pending for {finding_id or key}")


def _finding_id_from_prompt(user: str) -> str | None:
    import re

    m = re.search(r'"finding_id":\s*"([A-Z]+-\d+)"', user)
    return m.group(1) if m else None


def _read_log(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


# -- source memo ---------------------------------------------------------------------------


def install_source_memo(work: Path, *, refetch: bool = False) -> Path:
    """Memoize fetched source texts per audit, so every round judges the same text and transient
    failures (Europe PMC 5xx, publisher 403) are not retried on each round. The HTTP cache of the
    package keeps successful responses only."""
    from dataclasses import asdict

    import scitrace.engines.claim_runner as cr
    from scitrace.engines.sources import Passage, SourceText

    path = work / "sources_memo.json"
    memo: dict[str, Any] = {}
    if path.exists() and not refetch:
        memo = json.loads(path.read_text())
    real = getattr(cr, "_fetch_source_real", None) or cr.fetch_source
    cr._fetch_source_real = real  # type: ignore[attr-defined]
    lock = threading.Lock()

    def _key(w: dict[str, Any]) -> str:
        return str(w.get("doi") or w.get("pmcid") or w.get("pmid") or w.get("title") or id(w))

    def wrapped(w: dict[str, Any], http: Any, **kw: Any) -> SourceText:
        k = _key(w)
        with lock:
            hit = memo.get(k)
        if hit is not None:
            return SourceText(
                hit["kind"],
                hit["origin"],
                hit["abstract"],
                [Passage(**p) for p in hit["passages"]],
                list(hit["notes"]),
            )
        src = real(w, http, **kw)
        with lock:
            memo[k] = {
                "kind": src.kind,
                "origin": src.origin,
                "abstract": src.abstract,
                "passages": [asdict(p) for p in src.passages],
                "notes": src.notes,
            }
            path.write_text(json.dumps(memo))
        return src

    cr.fetch_source = wrapped  # type: ignore[assignment]
    return path


# -- the round -----------------------------------------------------------------------------


def _write_packets(client: ReplayClient) -> dict[str, int]:
    if client.pending_dir.exists():
        shutil.rmtree(client.pending_dir)
    counts: dict[str, int] = {}
    for key, packet in client.pending.items():
        d = client.pending_dir / packet["stage"]
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{key}.json").write_text(json.dumps(packet, indent=1, ensure_ascii=False))
        counts[packet["stage"]] = counts.get(packet["stage"], 0) + 1
    index = {
        "pending": counts,
        "responses_dir": str(client.resp_dir),
        "how": "For each packet: read it, act as its 'system' and 'user' say, write JSON that validates "
        "against 'response_schema' to 'response_path'. Then run this script again.",
    }
    client.pending_dir.mkdir(parents=True, exist_ok=True)
    (client.pending_dir / "INDEX.json").write_text(json.dumps(index, indent=1))
    return counts


def run_round(
    audit: Path,
    settings: Any,
    *,
    mapper: bool = True,
    claims: bool = True,
    interpreter: bool = True,
    verifier: bool = True,
    refetch_sources: bool = False,
) -> dict[str, Any]:
    from scitrace.agents.audit_tools import AuditTools
    from scitrace.agents.interpreter import interpret
    from scitrace.agents.verifier import select_for_verification, verify_finding
    from scitrace.mapping.mapper import (
        apply_evidence_map,
        build_evidence_map,
        sheets_from_blocks,
        write_evidence_map,
    )
    from scitrace.report.findings_io import write_engine_result, write_findings
    from scitrace.schemas.document import Document
    from scitrace.schemas.findings import Finding

    work = audit / "llm_work"
    work.mkdir(exist_ok=True)
    install_source_memo(work, refetch=refetch_sources)
    base = work / "findings_base.json"
    if not base.exists():
        src = audit / "findings.json"
        if not src.exists():
            sys.exit(
                f"{audit} has no findings.json; run `scitrace run <bundle> --out {audit} --no-llm` first"
            )
        summary = (
            json.loads((audit / "audit_summary.json").read_text())
            if (audit / "audit_summary.json").exists()
            else {}
        )
        st = summary.get("stages", {})
        if any(
            isinstance(v, dict) and "skipped" not in v and k in ("interpreter", "verifier")
            for k, v in st.items()
        ):
            sys.exit(
                "findings.json already carries LLM-stage results; re-run `scitrace audit <audit> --no-llm` to get a deterministic baseline, or pass --accept-baseline"
            )
        shutil.copy2(src, base)
    findings = [Finding.model_validate(d) for d in json.loads(base.read_text())]
    client = ReplayClient(work)
    doc_path = audit / "parsed" / "document.json"
    document = Document.model_validate_json(doc_path.read_text()) if doc_path.exists() else None
    stages: dict[str, Any] = {}
    notes: list[str] = []

    # 1. claim support (split + judge); replaces the --no-llm placeholder finding
    if (
        claims
        and settings.claims.enabled
        and settings.citations.enabled
        and (audit / "parsed" / "references_resolved.json").exists()
    ):
        from scitrace.engines.claim_runner import run_claim_audit

        findings = [
            f
            for f in findings
            if not (
                f.module == "CIT"
                and f.detector == "claim_support"
                and f.status == "unassessable"
                and "LLM" in f.title
            )
        ]
        n_cit = sum(1 for f in findings if f.module == "CIT")
        cl_findings, cl_result, out = [], None, None
        # ask for the claim split first; source texts are fetched only once the split is answered
        split_pending = False
        if document is not None and document.citations:
            from scitrace.agents.claims import split_contexts

            contexts = list(document.citations)
            if settings.claims.max_contexts:
                contexts = contexts[: settings.claims.max_contexts]
            try:
                split_contexts(client, contexts, batch_size=settings.claims.batch_size)
            except PendingLLM:
                pass
            split_pending = any(p["stage"] == "claim_split" for p in client.pending.values())
        if not split_pending:
            try:
                cl_findings, cl_result, out = run_claim_audit(
                    audit, settings, client=client, id_start=n_cit
                )
            except PendingLLM:
                cl_findings, cl_result, out = [], None, None
        if not client.pending and cl_result is not None:
            write_engine_result(cl_result, audit)
            findings.extend(cl_findings)
            stages["claims"] = {
                "n_contexts": out.n_contexts,
                "n_claims": out.n_claims,
                "counts": out.counts,
                "reasons": out.reasons,
            }
    elif claims:
        stages["claims"] = {"skipped": "citations disabled or references not resolved"}

    # 2. evidence map
    emap = None
    if mapper and document is not None:
        try:
            emap = build_evidence_map(document, sheets_from_blocks(audit), client)
        except PendingLLM:
            emap = build_evidence_map(document, sheets_from_blocks(audit), None)
        if not client.pending:
            write_evidence_map(emap, audit)
            changes = apply_evidence_map(findings, emap)
            stages["mapper"] = {
                "rows": len(emap.rows),
                "declarations": sum(1 for r in emap.rows if r.kind != "caption_sheet"),
                "changes": changes,
            }
    if client.pending:
        return _stop(client, "claims and mapper")

    captions = {c.fig_id: c.text for c in document.captions} if document else {}
    cap = settings.agents.max_findings_per_stage
    reportable = [f for f in findings if f.status in ("discrepancy", "review")]

    # 3. interpreter
    if interpreter and reportable:
        targets = reportable[:cap] if cap else reportable
        try:
            stages["interpreter"] = interpret(
                client, targets, captions, emap, batch_size=settings.agents.interpreter_batch
            )
        except PendingLLM:
            pass
    if client.pending:
        return _stop(client, "interpreter")

    # 4. verifier
    if verifier:
        chosen = select_for_verification(
            findings, settings.agents.verifier_statuses, settings.agents.verifier_min_severity, cap
        )
        tools = AuditTools(audit)
        verdicts: dict[str, int] = {}
        for f in chosen:
            try:
                rec = verify_finding(client, tools, f, max_turns=settings.agents.verifier_max_turns)
                verdicts[rec["verdict"]] = verdicts.get(rec["verdict"], 0) + 1
            except PendingLLM:
                continue
            except Exception as exc:  # noqa: BLE001
                notes.append(f"verifier failed on {f.finding_id}: {type(exc).__name__}: {exc}")
        stages["verifier"] = {"examined": len(chosen), "verdicts": verdicts}
    if client.pending:
        return _stop(client, "verifier")

    # 5. complete: findings, summary, call log, report
    write_findings(findings, audit)
    summary_path = audit / "audit_summary.json"
    data = json.loads(summary_path.read_text()) if summary_path.exists() else {}
    note = "LLM stages were performed in a Claude Code session through the scitrace skill (no gateway); the verifier is the same model in a separate step."
    old_notes = [n for n in data.get("notes", []) if not n.startswith("LLM stages were performed")]
    data.update(
        stages=stages,
        notes=old_notes + notes + [note],
        n_findings=len(findings),
        llm_mode="claude-code-skill",
    )
    summary_path.write_text(json.dumps(data, indent=2, default=str))
    with (audit / "llm_calls.jsonl").open("a") as fh:
        ts = time.strftime("%Y-%m-%dT%H:%M:%S")
        for s in client.served:
            fh.write(
                json.dumps(
                    {
                        "ts": ts,
                        "stage": s["stage"],
                        "model": "claude-code-session",
                        "protocol": "skill",
                        "key": s["key"],
                        "ok": True,
                    }
                )
                + "\n"
            )
    if client.pending_dir.exists():
        shutil.rmtree(client.pending_dir)
    from scitrace.report.build import build_report

    paths = build_report(audit)
    return {
        "status": "complete",
        "stages": stages,
        "served": len(client.served),
        "report": str(paths.get("full_audit_report.html")),
        "findings": len(findings),
    }


def _stop(client: ReplayClient, where: str) -> dict[str, Any]:
    counts = _write_packets(client)
    return {
        "status": "pending",
        "stopped_at": where,
        "pending": counts,
        "pending_dir": str(client.pending_dir),
        "responses_dir": str(client.resp_dir),
    }


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("audit", type=Path)
    ap.add_argument("command", choices=["run", "status", "reset"], nargs="?", default="run")
    ap.add_argument("--config", type=Path, help="user scitrace.toml")
    ap.add_argument(
        "--max-contexts", type=int, help="cap on citation sentences judged (cost control)"
    )
    ap.add_argument(
        "--max-findings", type=int, help="cap on findings per stage for interpreter and verifier"
    )
    ap.add_argument("--no-mapper", action="store_true")
    ap.add_argument("--no-claims", action="store_true")
    ap.add_argument("--no-interpreter", action="store_true")
    ap.add_argument("--no-verifier", action="store_true")
    ap.add_argument(
        "--accept-baseline",
        action="store_true",
        help="use the current findings.json as baseline even if LLM stages ran before",
    )
    ap.add_argument("--yes", action="store_true", help="confirm reset")
    ap.add_argument(
        "--refetch-sources",
        action="store_true",
        help="drop the per-audit memo of cited source texts and fetch them again (changes judge packets)",
    )
    a = ap.parse_args()
    audit = a.audit.resolve()
    work = audit / "llm_work"

    if a.command == "reset":
        if not a.yes:
            print(
                f"this deletes {work} (responses, packets, baseline). Re-run with --yes to confirm."
            )
            return 1
        shutil.rmtree(work, ignore_errors=True)
        print("reset")
        return 0
    if a.command == "status":
        idx = work / "pending" / "INDEX.json"
        if idx.exists():
            print(idx.read_text())
        else:
            n = (
                len(list((work / "responses").glob("*.json")))
                if (work / "responses").exists()
                else 0
            )
            print(
                json.dumps(
                    {
                        "pending": {},
                        "responses_written": n,
                        "note": "no pending packets; run `run` to compute the next round or finish",
                    },
                    indent=1,
                )
            )
        return 0

    from scitrace.config import load_settings

    settings = load_settings(a.config)
    if a.max_contexts:
        settings.claims.max_contexts = a.max_contexts
    if a.max_findings:
        settings.agents.max_findings_per_stage = a.max_findings
    if a.accept_baseline and not (work / "findings_base.json").exists():
        work.mkdir(exist_ok=True)
        shutil.copy2(audit / "findings.json", work / "findings_base.json")
    result = run_round(
        audit,
        settings,
        mapper=not a.no_mapper,
        claims=not a.no_claims,
        interpreter=not a.no_interpreter,
        verifier=not a.no_verifier,
        refetch_sources=a.refetch_sources,
    )
    print(json.dumps(result, indent=1, default=str))
    return 0 if result["status"] == "complete" else 2


if __name__ == "__main__":
    sys.exit(main())
