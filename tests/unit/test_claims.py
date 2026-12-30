"""Claim support (M4b) without network or gateway: passage selection, quote verification,
deterministic caps, splitting fallbacks and finding grading through a fake LLM client."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
from pydantic import BaseModel

from scitrace.agents import claims as agent
from scitrace.config import load_settings
from scitrace.engines import sources as src
from scitrace.engines.claim_runner import _Ids, claim_findings, run_claim_audit
from scitrace.engines.scholarly import Http
from scitrace.schemas.document import CitationContext

JATS = """<article><front><article-meta><abstract><p>Hypoxia inhibits IFN-gamma production in
T cells through HIF1a.</p></abstract></article-meta></front><body>
<sec><title>Results</title><p>Under 1% oxygen, IFN-gamma secretion by CD4+ T cells fell by half
compared with normoxic controls, and deletion of HIF1a restored it to control levels in all mice.</p>
<sec><title>Mice</title><p>Hif1a floxed mice were crossed with CD4-Cre animals to delete HIF1a in T
cells; littermates lacking Cre served as wild-type controls <xref rid="r1">1</xref>.</p></sec></sec>
<sec><title>Discussion</title><p>These data argue against a role for HIF2a in this setting, since
HIF2a-deficient cells behaved like controls across every condition tested here.</p></sec>
</body><back><ref-list><ref id="r1"><mixed-citation>Smith 2001</mixed-citation></ref></ref-list></back></article>"""


def test_jats_passages_and_selection() -> None:
    abstract, passages = src.passages_from_jats(JATS)
    assert abstract.startswith("Hypoxia inhibits")
    assert [p.section for p in passages] == ["Results", "Results / Mice", "Discussion"]
    assert "1" not in passages[1].text.split()[-1]  # xref marker dropped
    source = src.SourceText("full_text", "test", abstract, passages)
    chosen = src.select_passages(
        source, "HIF2a deficient cells controls", max_passages=1, max_chars=500
    )
    assert len(chosen) == 1 and chosen[0].section == "Discussion"
    assert src.select_passages(source, "x", 10, 2000) == passages  # few passages: all kept


def test_quote_verification_rules() -> None:
    text = "Under 1% oxygen, IFN-γ secretion fell by half — compared with “normoxic” controls."
    assert src.verify_quote("IFN-γ secretion fell by half", text)
    assert src.verify_quote('secretion fell by half - compared with "normoxic" controls', text)
    assert src.verify_quote("Under 1% oxygen ... normoxic controls", text)
    assert not src.verify_quote("secretion rose by half", text)
    assert not src.verify_quote("oxygen", text)  # too short to mean anything
    assert not src.verify_quote(None, text) and not src.verify_quote("", text)


def test_postprocess_caps() -> None:
    full = src.SourceText(
        "full_text",
        "t",
        "abstract words here",
        src.passages_from_text(
            "A long paragraph of source text that says hypoxia inhibits interferon gamma production in T cells."
        ),
    )
    abstract_only = src.SourceText(
        "abstract", "t", "Hypoxia inhibits interferon gamma production in T cells.", []
    )
    none = src.SourceText("none", "none", None, [])
    j = agent.Judgement(
        code="C0",
        quote="hypoxia inhibits interferon gamma production",
        direct=False,
        rationale="r",
        confidence="high",
    )
    assert agent.postprocess(j, full)["final_code"] == "C0"
    assert agent.postprocess(j, abstract_only) == {
        "llm_code": "C0",
        "final_code": "C1",
        "reason": "abstract_only_cap",
        "quote_ok": True,
    }
    j_direct = j.model_copy(update={"direct": True})
    assert agent.postprocess(j_direct, abstract_only)["final_code"] == "C0"
    bad = j.model_copy(update={"quote": "hypoxia promotes interferon gamma production"})
    assert agent.postprocess(bad, full) == {
        "llm_code": "C0",
        "final_code": "C6",
        "reason": "quote_unverified",
        "quote_ok": False,
    }
    c3 = agent.Judgement(code="C3", quote=None, direct=False, rationale="r", confidence="high")
    assert agent.postprocess(c3, abstract_only)["final_code"] == "C6"
    assert agent.postprocess(c3, full)["final_code"] == "C3"
    assert agent.postprocess(j, none)["reason"] == "no_source_text"


class FakeClient:
    """Answers claim_split and claim_judge from canned rules; records every call."""

    def __init__(self, judge_by_ref: dict[int, dict]) -> None:
        self.judge_by_ref = judge_by_ref
        self.calls: list[str] = []
        self.last_user = ""

    def complete_structured(
        self,
        *,
        stage: str,
        system: str,
        user: str,
        schema: type[BaseModel],
        effort="medium",
        max_tokens=None,
    ):
        self.calls.append(stage)
        self.last_user = user
        if stage == "claim_split":
            contexts = []
            for block in user.split("context_id: ")[1:]:
                cid = block.split("\n", 1)[0].strip()
                markers = json.loads(block.split("markers: ")[1].split("\n", 1)[0])
                sentence = block.split("sentence: ")[1].strip()
                if len(markers) > 1:
                    half = sentence.split(";")
                    claims = [
                        agent.Claim(
                            text=half[0].strip(), ref_indices=[markers[0]], kind="empirical"
                        ),
                        agent.Claim(
                            text=(half[1] if len(half) > 1 else half[0]).strip(),
                            ref_indices=markers[1:],
                            kind="method",
                        ),
                    ]
                else:
                    claims = [agent.Claim(text=sentence, ref_indices=markers, kind="empirical")]
                contexts.append(agent.ContextClaims(context_id=cid, claims=claims))
            return agent.ClaimSplitBatch(contexts=contexts)
        for ref, spec in self.judge_by_ref.items():
            if f"doi:{ref}" in user or f"REF{ref}" in user:
                return agent.Judgement(**spec)
        return agent.Judgement(
            code="C3", quote=None, direct=False, rationale="not addressed", confidence="high"
        )


def _audit(tmp_path: Path, contexts: list[dict], works: dict[int, dict]) -> Path:
    audit = tmp_path / "audit"
    (audit / "parsed").mkdir(parents=True)
    (audit / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "1",
                "bundle_id": "0" * 16,
                "bundle_path": str(tmp_path),
                "created_at": "2026-12-29T00:00:00Z",
                "files": [],
            }
        )
    )
    (audit / "parsed" / "document.json").write_text(
        json.dumps(
            {
                "source_path": "manuscript.xml",
                "format": "jats",
                "sections": [],
                "captions": [],
                "images": [],
                "references": [{"index": i, "raw": f"REF{i}"} for i in works],
                "citations": contexts,
            }
        )
    )
    (audit / "parsed" / "references_resolved.json").write_text(
        json.dumps(
            {
                "n_references": len(works),
                "counts": {},
                "routes": [],
                "resolutions": [
                    {
                        "index": i,
                        "raw": f"REF{i}",
                        "status": w.pop("_status", "resolved"),
                        "work": w,
                    }
                    for i, w in works.items()
                ],
            }
        )
    )
    return audit


def _transport(request: httpx.Request) -> httpx.Response:
    if "PMC777" in str(request.url):
        return httpx.Response(200, text=JATS)
    return httpx.Response(404)


def test_claim_stage_end_to_end(tmp_path: Path) -> None:
    works = {
        1: {
            "title": "REF1 title",
            "authors": ["Smith"],
            "year": 2001,
            "journal": "J",
            "doi": "10.1/1",
            "pmcid": "PMC777",
            "abstract": None,
        },
        2: {
            "title": "REF2 title",
            "authors": ["Jones"],
            "year": 2002,
            "journal": "J",
            "doi": "10.1/2",
            "pmcid": None,
            "abstract": "Hypoxia inhibits IFN-gamma production in T cells through HIF1a.",
        },
        3: {
            "title": "REF3 title",
            "authors": ["Lee"],
            "year": 2003,
            "journal": "J",
            "doi": "10.1/3",
            "pmcid": None,
            "abstract": None,
        },
        4: {
            "title": "REF4",
            "authors": [],
            "year": None,
            "journal": None,
            "doi": None,
            "_status": "not_found",
        },
    }
    contexts = [
        {
            "id": "cit0001",
            "ref_indices": [1],
            "sentence": "Hypoxia inhibits IFN-gamma production in T cells [1].",
            "section_id": "introduction",
        },
        {
            "id": "cit0002",
            "ref_indices": [2, 3],
            "sentence": "HIF1a drives this effect in human T cells; cells were cultured at 1% oxygen [2,3].",
            "section_id": "results",
        },
        {
            "id": "cit0003",
            "ref_indices": [4],
            "sentence": "Earlier work found the opposite [4].",
            "section_id": "discussion",
        },
    ]
    audit = _audit(tmp_path, contexts, {k: dict(v) for k, v in works.items()})
    client = FakeClient(
        {
            1: {
                "code": "C4",
                "quote": "deletion of HIF1a restored it to control levels in all mice",
                "passage_id": "P1",
                "direct": False,
                "rationale": "source says deletion restores IFN-gamma, i.e. HIF1a inhibits; claim agrees? judge says contradicted",
                "confidence": "high",
            },
            2: {
                "code": "C0",
                "quote": "Hypoxia inhibits IFN-gamma production in T cells through HIF1a",
                "passage_id": None,
                "direct": False,
                "scope_notes": ["human_vs_animal"],
                "rationale": "abstract",
                "confidence": "high",
            },
        }
    )
    settings = load_settings(environ={})
    http = Http(tmp_path / "cache", {}, transport=httpx.MockTransport(_transport))
    findings, result, out = run_claim_audit(audit, settings, client=client, http=http)
    assert out is not None and result is not None
    by = {(r.context_id, r.ref_index): r for r in out.records}
    assert by[("cit0001", 1)].source_kind == "full_text" and by[("cit0001", 1)].final_code == "C4"
    assert by[("cit0001", 1)].quote_ok is True
    assert (
        by[("cit0002", 2)].final_code == "C1" and by[("cit0002", 2)].reason == "abstract_only_cap"
    )
    assert by[("cit0002", 3)].final_code == "C6" and by[("cit0002", 3)].reason == "no_source_text"
    assert (
        by[("cit0003", 4)].final_code == "C6"
        and by[("cit0003", 4)].reason == "reference_unresolved"
    )
    dets = [f.detector for f in findings]
    assert dets.count("claim_contradicted") == 1
    assert "claim_scope" in dets  # C1 with human_vs_animal on an empirical claim
    assert sum(1 for f in findings if f.status == "unassessable") == 2  # two C6 reasons
    summary = [f for f in findings if f.status == "consistent"][0]
    assert "1 of 4 claim-reference pairs supported" in summary.title
    assert (audit / "citation_evidence" / "claims.json").exists()
    assert client.calls.count("claim_split") == 1 and client.calls.count("claim_judge") == 2
    c4 = [f for f in findings if f.detector == "claim_contradicted"][0]
    assert c4.code == "C4" and c4.severity == "major" and c4.verification == "unverified"
    assert "Source passage (P1)" in c4.description


def test_no_llm_gives_one_aggregated_c6(tmp_path: Path) -> None:
    works = {
        1: {
            "title": "t",
            "authors": ["A"],
            "year": 2000,
            "journal": "J",
            "doi": "10.1/1",
            "abstract": "x",
        }
    }
    contexts = [
        {"id": "cit0001", "ref_indices": [1], "sentence": "S [1].", "section_id": "results"}
    ]
    audit = _audit(tmp_path, contexts, works)
    settings = load_settings(environ={})
    settings.llm.enabled = False
    findings, result, out = run_claim_audit(audit, settings)
    assert out is None and result is None
    assert [f.code for f in findings] == ["C6"] and "LLM disabled" in findings[0].title


def test_quote_retry_then_c6(tmp_path: Path) -> None:
    class Stubborn(FakeClient):
        def complete_structured(
            self, *, stage, system, user, schema, effort="medium", max_tokens=None
        ):
            self.calls.append(stage)
            return agent.Judgement(
                code="C0",
                quote="words that are not in the source at all",
                direct=True,
                rationale="r",
                confidence="high",
            )

    source = src.SourceText(
        "full_text",
        "t",
        None,
        src.passages_from_text(
            "A long paragraph of real source text about hypoxia and interferon gamma in T cells."
        ),
    )
    client = Stubborn({})
    claim = agent.Claim(text="c", ref_indices=[1], kind="empirical")
    j, post = agent.judge_claim(client, claim, "s", "w", source, source.passages)
    assert post["final_code"] == "C6" and post["reason"] == "quote_unverified"
    assert client.calls == ["claim_judge", "claim_judge_retry"]


def test_split_fallback_for_skipped_sentence() -> None:
    class Skipper(FakeClient):
        def complete_structured(
            self, *, stage, system, user, schema, effort="medium", max_tokens=None
        ):
            return agent.ClaimSplitBatch(
                contexts=[
                    agent.ContextClaims(
                        context_id="cit0001",
                        claims=[agent.Claim(text="x", ref_indices=[9], kind="empirical")],
                    )
                ]
            )  # 9 not in markers

    ctx = [
        CitationContext(
            id="cit0001", ref_indices=[1, 2], sentence="S [1,2].", section_id="results"
        ),
        CitationContext(id="cit0002", ref_indices=[3], sentence="T [3].", section_id="results"),
    ]
    out = agent.split_contexts(Skipper({}), ctx)
    assert out["cit0001"] == [agent.Claim(text="S [1,2].", ref_indices=[1, 2], kind="empirical")]
    assert out["cit0002"][0].ref_indices == [3]


def test_findings_without_records() -> None:
    from scitrace.engines.claim_runner import ClaimsOutput

    out = ClaimsOutput([], 0, 0, {}, {}, {}, 0)
    f = claim_findings(out, "rid", _Ids("CIT"), "m.pdf")
    assert len(f) == 1 and f[0].status == "consistent"
