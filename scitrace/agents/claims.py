"""LLM stages of citation verification (plan 4.6, M4b): split citation sentences into claims,
judge each claim against the cited work's text, and verify every quoted passage by string match.

The LLM produces codes, quotes and rationale; it never produces numbers. Codes are capped by
deterministic rules when the evidence is only an abstract or a quote cannot be verified.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from scitrace.engines.sources import Passage, SourceText, verify_quote
from scitrace.llm import LLMClient
from scitrace.schemas.document import CitationContext

ClaimKind = Literal["empirical", "method", "background", "self"]
JudgeCode = Literal["C0", "C1", "C2", "C3", "C4"]
ScopeNote = Literal[
    "association_vs_causation",
    "human_vs_animal",
    "in_vitro_vs_in_vivo",
    "gene_vs_pathway",
    "review_vs_primary",
    "prediction_vs_validation",
    "different_population_or_condition",
    "magnitude_or_direction_differs",
]


class Claim(BaseModel):
    text: str = Field(description="Verbatim span of the sentence, or the sentence itself")
    ref_indices: list[int] = Field(description="Reference numbers this claim is attributed to")
    kind: ClaimKind


class ContextClaims(BaseModel):
    context_id: str
    claims: list[Claim]


class ClaimSplitBatch(BaseModel):
    contexts: list[ContextClaims]


class Judgement(BaseModel):
    code: JudgeCode
    quote: str | None = Field(
        default=None,
        description="Passage copied character for character from the source text that supports "
        "or contradicts the claim; null for C3",
    )
    passage_id: str | None = None
    direct: bool = Field(description="The source states the claim in nearly the same terms")
    scope_notes: list[ScopeNote] = Field(default_factory=list)
    rationale: str = Field(description="One or two sentences; no numbers beyond those quoted")
    confidence: Literal["low", "moderate", "high"]


SPLIT_SYSTEM = """You are the claim extractor of a scientific citation audit.
For each citation sentence, list the distinct claims it attributes to cited references.
Rules:
- A claim is a verbatim span of the sentence (you may drop the citation markers). Do not paraphrase
  and do not add words. If the whole sentence is one claim, return the sentence.
- Attribute each claim only to the reference numbers whose markers follow it. If markers appear
  at the end of the sentence, they apply to the whole sentence.
- kind: 'empirical' for a result or fact stated as established by the sources; 'method' for a
  tool, protocol, reagent, animal model, dataset or software taken from the source; 'background'
  for general statements (prevalence, definitions); 'self' when the sentence cites the authors'
  own earlier work ("our previous studies").
- At most four claims per sentence. Never invent references that are not in the markers."""

JUDGE_SYSTEM = """You are the citation judge of a scientific audit. You receive one claim from a
manuscript, the sentence it came from, and text from the work the manuscript cites for it.
Decide whether the cited text supports the claim:
- C0 Directly supported: the source states the claim (same finding, same scope).
- C1 Indirectly supported: the source supports it with a change of scope or an inference
  (e.g. animal versus human, association versus causation, a review summarizing others).
- C2 Partially supported: part of the claim is supported, another part is not addressed or
  differs (magnitude, direction, population, condition).
- C3 Unsupported: the provided text does not address the claim at all.
- C4 Contradicted: the source states the opposite or a result incompatible with the claim.
For 'method' claims, C0 means the source describes that tool, model, reagent or protocol.
Rules:
- quote: copy the most relevant passage character for character from the text you were given.
  Never alter, shorten inside, or compose it; you may join two passages with " ... ". Give the
  passage id it came from. For C3 leave quote null.
- direct: true only if the source states the claim in nearly the same terms.
- scope_notes: every distinction that applies between claim and source.
- Judge only from the text given. Do not use outside knowledge about the cited paper.
- Be conservative: when the text supports the claim with a different scope, choose C1 or C2
  and name the scope difference rather than C0 or C4."""


def split_contexts(
    client: LLMClient,
    contexts: list[CitationContext],
    *,
    effort: str = "medium",
    batch_size: int = 8,
) -> dict[str, list[Claim]]:
    out: dict[str, list[Claim]] = {}
    for start in range(0, len(contexts), batch_size):
        batch = contexts[start : start + batch_size]
        lines = []
        for c in batch:
            lines.append(
                f"context_id: {c.id}\nsection: {c.section_id}\nmarkers: {c.ref_indices}\n"
                f"sentence: {c.sentence}\n"
            )
        result = client.complete_structured(
            stage="claim_split",
            system=SPLIT_SYSTEM,
            user="Citation sentences:\n\n" + "\n".join(lines),
            schema=ClaimSplitBatch,
            effort=effort,  # type: ignore[arg-type]
        )
        allowed = {c.id: set(c.ref_indices) for c in batch}
        for cc in result.contexts:
            if cc.context_id not in allowed:
                continue
            claims = []
            for cl in cc.claims[:4]:
                refs = [r for r in cl.ref_indices if r in allowed[cc.context_id]]
                if refs and cl.text.strip():
                    claims.append(Claim(text=cl.text.strip(), ref_indices=refs, kind=cl.kind))
            out[cc.context_id] = claims
        for c in batch:  # a sentence the model skipped is one claim for all its references
            if c.id not in out or not out[c.id]:
                out[c.id] = [
                    Claim(text=c.sentence, ref_indices=list(c.ref_indices), kind="empirical")
                ]
    return out


def _source_block(source: SourceText, passages: list[Passage]) -> str:
    parts = []
    if source.abstract:
        parts.append(f"[ABSTRACT] {source.abstract}")
    for p in passages:
        parts.append(f"[{p.id}] ({p.section}) {p.text}")
    return "\n\n".join(parts)


def judge_claim(
    client: LLMClient,
    claim: Claim,
    sentence: str,
    work_label: str,
    source: SourceText,
    passages: list[Passage],
    *,
    effort: str = "high",
) -> tuple[Judgement, dict]:
    """Returns the judgement and a deterministic post-processing record (final code, reasons)."""
    extent = "the full text" if source.kind == "full_text" else "only the abstract"
    user = (
        f"Claim ({claim.kind}): {claim.text}\n"
        f"Sentence in the manuscript: {sentence}\n"
        f"Cited work: {work_label}\n"
        f"You are given {extent} of the cited work.\n\n"
        f"Source text:\n{_source_block(source, passages)}"
    )
    judgement = client.complete_structured(
        stage="claim_judge",
        system=JUDGE_SYSTEM,
        user=user,
        schema=Judgement,
        effort=effort,  # type: ignore[arg-type]
    )
    post = postprocess(judgement, source)
    if post["final_code"] == "C6" and post["reason"] == "quote_unverified":
        retry = client.complete_structured(
            stage="claim_judge_retry",
            system=JUDGE_SYSTEM,
            user=user
            + "\n\nYour previous quote was not found verbatim in the source text. Copy an exact "
            "passage, or answer C3 with quote null if none supports or contradicts the claim.",
            schema=Judgement,
            effort=effort,  # type: ignore[arg-type]
        )
        post2 = postprocess(retry, source)
        if post2["reason"] != "quote_unverified":
            return retry, post2
    return judgement, post


def postprocess(j: Judgement, source: SourceText) -> dict:
    """Deterministic caps: quotes must verify; abstracts cannot establish C0 or C3."""
    record: dict = {"llm_code": j.code, "final_code": j.code, "reason": None, "quote_ok": None}
    if source.kind == "none":
        record.update(final_code="C6", reason="no_source_text")
        return record
    if j.code in ("C0", "C1", "C2", "C4"):
        ok = verify_quote(j.quote, source.text)
        record["quote_ok"] = ok
        if not ok:
            record.update(final_code="C6", reason="quote_unverified")
            return record
    if source.kind == "abstract":
        if j.code == "C0" and not j.direct:
            record.update(final_code="C1", reason="abstract_only_cap")
        elif j.code == "C3":
            record.update(final_code="C6", reason="abstract_only_unsupported")
    return record
