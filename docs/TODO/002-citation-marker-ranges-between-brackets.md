# 002: Citation marker ranges written as `[43]–[45]` lose the middle references

**Area:** manuscript parser (citation contexts) · **Status:** open · **Found:** 2026-12-30, PMC11526104 (PDF), session-mode claim split

## Issue

In the PDF of PMC11526104 the sentence "Considering the essential role of IFN-γ in anti-tumor
responses[43]–[45], we evaluated ..." is parsed into a citation context with
`ref_indices = [43, 45]`. Reference 44 is never attributed to the sentence, so it is not
judged for claim support and is absent from the citation sentence counts. The subagent
performing the claim split noticed the discrepancy between the marker text and the
`markers` field and attributed the claim to 43 and 45 only, as the rules require.

## Analysis

`scitrace/ingest/text.py` expands ranges only inside one bracket pair: `BRACKET_RE` accepts
`[43–45]` and `[43, 45]`, and the expansion step turns `43–45` into 43, 44, 45. Superscript
markers extracted from PDFs are wrapped individually as `⟦43⟧–⟦45⟧`, and JATS cross-references
come as separate `xref` elements with a dash between them, so the dash that joins two markers is
outside both brackets and is never seen by the range expansion. Each marker is then kept alone.
The same happens for `[43]-[45]` and for superscript `43–45` where the PDF text layer splits the
superscript into two runs. The error is systematic for every range written in this style, which
Nature journals use throughout.

## Proposed fix

1. After collecting the markers of a sentence in order, look at the text between consecutive
   markers: when it is only whitespace plus one dash character (`-`, `–`, `—`) and the second
   number is larger than the first by at most 50, insert the missing numbers.
2. Apply the same rule to the JATS path, where `xref` elements are joined by the literal text
   between them.
3. Keep the existing limit `n_refs`: inserted numbers above the reference-list length are dropped.
4. Add unit tests with `[43]–[45]`, `⟦43⟧–⟦45⟧`, `[43]-[45]` and a JATS fragment, plus a negative
   test for `[43]–[12]` (not a range) and for `[43] – 45 mg` (dash followed by a non-marker).
5. Re-parse the three test papers and compare citation context counts before and after.

## Acceptance

The sentence above yields `ref_indices = [43, 44, 45]`; existing parser tests pass; the
citation sentence count of PMC11526104 does not decrease.

## Effort

About two hours including tests.
