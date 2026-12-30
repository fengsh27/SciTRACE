# 003: Declarations without a figure id neutralize findings they do not describe

**Area:** evidence mapper (`apply_evidence_map`) · **Status:** open · **Found:** 2026-12-30, PMC11526104, session-mode run

## Issue

In the session-mode audit of PMC11526104 the mapper returned 33 verbatim declarations, 11 of
them `derived_var`, 8 of those with `fig_id` null (methods sentences such as "The glucose
consumption was calculated by subtracting the remaining glucose in the culture ..." and
"tumor volumes (mm3) were calculated using the formula (0.52 × length × width2)"). Because a
declaration with no figure id is treated as applying to every finding, all 17 undeclared
derived-column findings of the DATA engine became `consistent` with the text "The manuscript
declares the derivation: ..." quoting a formula that has nothing to do with the column in
question. The same rule demoted every data duplication finding to `review` through a
shared-control declaration ("IFN-γ production in cells from (A)") that belongs to one panel
of Fig. 1, and lowered every RNG finding through the 13C-MFA simulation statements, which
concern one supplementary workbook.

The gateway run of PMC11615295 showed the same rule at smaller scale (five changes) because
the gateway model returned fewer and more figure-bound declarations. A more thorough declarer,
as the session model was, turns the exclusion list into a blanket.

## Analysis

`apply_evidence_map` matches a declaration to a finding when `r.fig_id is None or r.fig_id in
figs`. The `None` branch was meant for methods-level statements ("all data are normalized to
..."), but most methods sentences describe one quantity. The declaration row carries no
information about which sheet, column header or quantity it describes, so the matcher cannot
be more specific than figure level, and at figure level `None` means "everywhere".

## Proposed fix

1. Narrow the `None` rule: a declaration without a figure id applies only when the finding
   has no linked figure either, or when the declaration text shares a content word with the
   finding's column headers or sheet name (headers are available from `blocks.json`; the
   verifier's `peek_range` already reads them).
2. Record the match basis in `llm_review.evidence_map` (figure match, header match, general)
   and show it in the report, so a reader sees why a finding was neutralized.
3. For `derived_var`, require the header match: a derivation declaration should only clear a
   derived-column finding whose header names the declared quantity (fold change, ratio,
   normalized, percent, gMFI, volume).
4. For `simulated_var`, apply only to sheets linked to the declaring figure or whose names
   contain "simulat", "model" or "MFA"; never globally.
5. Ask the mapper prompt for a `scope` field (figure, sheet or quantity named in the span) and
   keep spans with no scope as informational rows that do not change findings.
6. Re-run the three test papers with both the gateway and the session declarer and compare the
   mapper `changes` lists before and after; the PMC11615295 changes should be unchanged.

## Acceptance

On PMC11526104, the tumor-volume and glucose-consumption declarations change no finding; the
"IFN-γ production in cells from (A)" declaration demotes only findings on sheets linked to
Fig. 1; the 13C-MFA statements lower only RNG findings on the MFA workbook. Unit test
`test_apply_evidence_map_uses_declarations_as_exclusions` extended with a general declaration
that must not match a header-unrelated finding.

## Effort

Half a day including the header lookup and tests.
