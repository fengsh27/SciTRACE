# Session rounds: the reasoning stages

The Claude Code session performs the four reasoning stages of an audit: evidence
declarations, claim splitting and judging, interpretation, verification. The package code
for those stages is unchanged; `scripts/llm_pipeline.py` feeds it a replay client that
serves answers from files. Every answer passes the stage's guards (verbatim declarations,
quotation verification, number guard, verdict application), so the boundary rule holds: no
number enters a finding that the engines did not produce.

```
<root>$ uv run scitrace run <bundle> --out <audit> --no-llm          deterministic baseline (about 1 min)
<root>$ uv run python <skill>/scripts/llm_pipeline.py <audit> run     round 1: packets for mapper and claim_split
   ... answer every packet (write <audit>/llm_work/responses/<key>.json) ...
<root>$ uv run python <skill>/scripts/llm_pipeline.py <audit> run     round 2: claim_judge packets
   ... answer ...                                                      round 3: claim_judge_retry (if any)
<root>$ ... run                                                       round 4: interpreter packets
   ... answer ...
<root>$ ... run                                                       round 5: verifier packets
   ... answer (tools + verdict) ...
<root>$ ... run                                                       "complete": findings, summary, report
```

Exit code 2 means packets are pending; 0 means complete. `status` prints the last round's
pending counts. `reset --yes` deletes `llm_work/` (responses included). Rounds are cheap to
repeat: each one starts from `llm_work/findings_base.json` and re-applies the answers.

Source texts of the cited works are fetched once per audit and memoized in
`llm_work/sources_memo.json`, so every round judges the same text even when a service was
failing at the time (the memo records the notes, for example Europe PMC HTTP 500 or a
publisher 403). `--refetch-sources` drops the memo; use it only before the judge packets
have been answered, since new text means new packets.

Caps: `--max-contexts N` (citation sentences judged), `--max-findings N` (findings per stage
for interpreter and verifier), `--no-claims`, `--no-verifier`, `--no-interpreter`,
`--no-mapper`.

Default caps, unless the user sets others: no cap when the baseline shows at most 40
citation contexts and at most 10 discrepancies; otherwise `--max-contexts 30 --max-findings 8`.
Tell the user the caps and the expected time before round 1, then proceed. Raising a cap
later is possible: the driver asks only the new packets, since answered ones are served from
`llm_work/responses/`. Lowering `--max-findings` or changing the verifier statuses rebatches
and asks again.

Measured on PMC11526104 with `--max-contexts 24 --max-findings 6`: 1 mapper packet, 3 split,
35 judge, 2 interpreter, 6 verifier packets; 56 answers; five driver rounds; about 40 minutes
of session work with subagents. Round 2 and 3 took six minutes each only because Europe PMC's
full-text endpoint was down and every attempt timed out; with the memo that cost is paid once.

Two settings to decide before round 1:

- By default the verifier examines `discrepancy` findings only. When the mapper demotes every
  data discrepancy to `review` (a declared shared control does that), the verifier has nothing
  to do. To verify review findings too, pass a config file:
  `printf '[agents]\nverifier_statuses = ["discrepancy", "review"]\n' > verify_review.toml`
  and add `--config verify_review.toml` to every round.
- Keep the same caps and config for every round of one audit: changing `--max-findings` or the
  verifier statuses changes the batches, and answered packets of that stage are asked again.

## Packets and responses

`<audit>/llm_work/pending/INDEX.json` gives the pending counts. Each packet
`pending/<stage>/<key>.json` holds:

| Field | Meaning |
|---|---|
| `stage` | mapper, claim_split, claim_judge, claim_judge_retry, interpreter, verifier |
| `what` | one-line reminder of the task |
| `system` | the instructions for this stage; follow them |
| `user` | the input |
| `response_schema` | JSON schema of the answer |
| `response_path` | where to write the answer, as plain JSON (no markdown fence) |
| `validation_error` | present when a previous answer did not validate; fix and rewrite |
| `finding_id`, `tools`, `tool_log` | verifier packets only |

An answer that does not validate comes back in the next round with `validation_error`.
Every packet must be answered; a neutral answer is better than none:

| Stage | Neutral answer when nothing applies |
|---|---|
| mapper | `{"rows": []}` |
| claim_split | `{"contexts": []}` (every sentence becomes one claim for all its markers) |
| claim_judge | `{"code": "C3", "quote": null, "passage_id": null, "direct": false, "scope_notes": [], "rationale": "...", "confidence": "low"}` |
| claim_judge_retry | same as above when no exact passage exists |
| interpreter | `{"items": []}` (template prose stays) |
| verifier | verdict `unverified` with a note saying what could not be tested |

## Stage notes

**mapper** (one packet, captions and methods up to 30k characters). Copy spans exactly;
the guard drops any span not found verbatim. Kinds: shared_control, derived_var,
simulated_var, sample_size. `fig_id` like `Fig2`, `FigS1`, or null.

**claim_split** (one packet per eight sentences). Claims are verbatim spans; attribute each
only to the markers that follow it; at most four claims per sentence.

**claim_judge** (one packet per claim-reference pair; 2k to 10k tokens each). The `user`
text holds the claim, the sentence, the cited work, and the source passages with ids. Codes
C0 to C4; `quote` copied character for character from the given text, joined with " ... "
if two passages; `passage_id` of the quote; `direct` true only when the source states the
claim in nearly the same terms; `scope_notes` from the schema's list. With an abstract only,
C0 becomes C1 unless `direct`, and C3 becomes C6: say so in the rationale rather than
guessing.

**interpreter** (one packet per five findings). For each finding: two to five sentences of
description, two to four concrete alternatives, a recommended action, proposed severity and
confidence, a one-line justification. Use no number that is absent from the finding block;
one new number rejects that item and leaves the template prose.

**verifier** (one packet per discrepancy). Run the tools from the repo root:

```
uv run python <skill>/scripts/tool.py <audit> <tool> key=value ... --log <FINDING_ID>
uv run python <skill>/scripts/tool.py <audit> list              # tools and their arguments
```

Start with the packet's hint (`compare_ranges` for DATA, `compare_panels` for IMG,
`get_reference` and `get_citation_context` for CIT, captions and `search_text` for RNG).
`--log` appends each call and result to `tool_log`; the driver uses that log as the
transcript. Then write the response:

```json
{"prose": "what you did and found",
 "verdict": {"verdict": "confirmed_independent|refuted|partial|unverified",
             "severity": "...", "confidence": "...",
             "note": "two to four sentences naming the checks; numbers only from the finding or tool results",
             "checks": ["compare_ranges ...", "get_caption ..."],
             "alternatives_tested": ["shared control", "tool export"]}}
```

`confirmed` confidence only after an independent recomputation agreed. Never infer intent.

## Fan-out: keep the session small

Packets add up: a Nature Communications paper gives about 10 split packets, 100 to 300
judge packets, 15 to 25 interpreter packets and 5 to 25 verifier packets. Do not read them
all in the main session. Use subagents (the Agent tool), each with a narrow brief and a
fixed list of packet paths, and let their contexts be discarded:

| Stage | Who | Batch per subagent | Parallel |
|---|---|---|---|
| mapper | main session | 1 | |
| claim_split | main session or one subagent | all | |
| claim_judge | subagents | 8 packets | 4 to 6 at a time |
| interpreter | subagents | 5 packets | 3 to 4 |
| verifier | subagents | 2 to 3 findings | 3 to 4 |

Subagent brief (fill the angle brackets; keep the rest):

```
You are doing the <stage> step of a SciTRACE audit (scientific integrity check). Packets:
<list of absolute packet paths>. For each packet: read it; treat its "system" field as your
instructions and its "user" field as the input; write a JSON object that validates against
"response_schema" to "response_path" (plain JSON, no markdown). Rules: use only numbers that
appear in the input; copy quotations character for character; describe technical evidence
only, never intent; if nothing applies, write the neutral answer: <neutral answer for the
stage>. <verifier only: run tools with `cd <root> && uv run python <skill>/scripts/tool.py
<audit> <tool> key=value --log <FINDING_ID>`; do not open audit files any other way; then
write {"prose": ..., "verdict": {...}} as the packet's response_schema describes.>
Report back only: the response files written, and any packet you could not answer and why.
```

After the subagents finish, run the driver again; it reports validation errors as new
packets, which you answer the same way. Record progress for the user as rounds: which stage,
how many packets, how many answered.

## What the audit records

`audit_summary.json` gets `llm_mode: "claude-code-skill"`, the stage records (claims counts,
mapper declarations and changes, interpreter accepted and rejected, verifier verdicts) and a
note that the LLM stages ran in a Claude Code session, with the verifier being the same
model in a separate step. `llm_calls.jsonl` gets one line per served response with protocol
`skill`. Findings carry `llm_review` with the interpreter and verifier records. The report
says nothing different, apart from that note.
