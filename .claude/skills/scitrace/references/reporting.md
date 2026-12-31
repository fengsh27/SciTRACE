# Reporting SciTRACE results to a person

## Wording rules

- Technical evidence only. Write "columns M and N are identical over 147 rows", never
  "the data was fabricated" or "the authors copied". Do not use misconduct, fraud,
  manipulation, fabrication, falsification, plagiarism, dishonest, or intent.
- Severity and confidence stay separate: "major, confidence high", never "a serious
  problem" or a single merged score.
- Every number comes from an artifact. Quote finding ids. Do not compute new statistics.
- Unassessable items are coverage gaps: "the DATA module could not assess sheet X because
  it holds no numeric block", not "sheet X is suspicious".
- Refuted findings are reported as refuted, with the verifier's reason, so the reader
  learns what the engine flagged and why it does not hold. The finding's
  `recommended_action` was written before verification; when the verifier refuted the
  finding, give the verifier's conclusion instead and say that the original action no
  longer applies.
- Quote numbers as the artifact gives them (a fraction stays a fraction unless the
  finding's own description states it as a percentage). Cite the finding id next to it.
- Consistent findings exist so the report shows what was checked. Mention their count.
- Every finding has alternative explanations; name the main one when presenting a
  discrepancy (shared control, tool export, standard reference image, preprint version of
  the cited work, and so on).
- The decision is the reader's. End with what a human should look at, not a verdict on
  the paper.

## Summary template

Use this shape for a first report on a finished audit. Fill it from
`executive_summary.md`, `audit_summary.json` and `digest_audit.py`.

```
Audit of <bundle name>: <audit path>

Coverage: <n files>, <n blocks> numeric blocks, <n images> images in <n panels> panels,
<n refs> references (<resolved> resolved), <n> claim pairs judged. Stages run: <list>;
skipped: <list with reason>.

Findings: <total>: <discrepancy> discrepancy, <review> review, <unassessable> unassessable,
<consistent> consistent. Verified independently: <n>; refuted: <n>.

Discrepancies to look at first (severity, confidence, verification):
- CIT-004 (major, high, confirmed independent): Reference 27 cites a retracted article. ...
  (illustrative ids; take the real ones from the digest)
- ...

Refuted by the verifier: <n>; the main pattern was <reason, for example MaxQuant nested
coverage columns equal by construction>.

Not assessable: <what and why>.

Where to look: full_audit_report.html; <module tsv> for <module>; image_comparisons/ for
overlays; citation_evidence/claims.json for quotations.
```

Keep it under 300 words unless asked for more. Offer the per-module detail as a follow-up.

## Explaining one finding

For "what does DATA-003 mean", run `digest_audit.py <audit> --finding DATA-003` (for a
citation finding add `--reference N` to see the resolution record with notices and routes)
and answer:

1. What the detector measured (from `quantitative_evidence` and `locations`).
2. Why that is worth a look (the `description`).
3. The alternative explanations the report lists.
4. What the verifier did, if it ran, and its verdict.
5. The recommended action: what a person should open or ask the authors.

## Comparing papers or runs

When the user asks to compare audits, build a small table from each
`audit_summary.json` and `executive_summary.md`: coverage, findings by status, by
severity, verified and refuted counts, stage records. Say which runs were baseline only,
capped, or offline; counts are not comparable across those.
