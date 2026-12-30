# Testing SciTRACE on real papers

Status: first run 2026-12-29 with the M1 DATA engines. Results are appended at the bottom.

## Where the files come from

Open-access papers in PubMed Central are mirrored by Europe PMC, whose REST API serves the
article PDF and a zip of every supplementary file (Source Data workbooks, supplementary PDFs,
and the figure images). No key is needed. The NCBI E-utilities key in `.env` is used for
metadata only; the PMC Open Access web service that used to serve article packages was retired
in August 2026, and Nature's own site refuses scripted downloads.

Finding candidates (Nature Communications, 2024, open access, with supplementary files):

```bash
curl -sS "https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=JOURNAL%3A%22Nat%20Commun%22%20AND%20OPEN_ACCESS%3Ay%20AND%20HAS_SUPPL%3Ay%20AND%20PUB_YEAR%3A2024&format=json&pageSize=25&resultType=lite" \
  | python3 -c "import json,sys; [print(r['pmcid'], r['doi'], r['title'][:80]) for r in json.load(sys.stdin)['resultList']['result']]"
```

Check what a paper's supplement contains before downloading (the zip can hold large videos):

```bash
curl -sS "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC11686150/fullTextXML" | grep -o 'xlink:href="[^"]*\.\(xlsx\|csv\|avi\|mov\)"'
```

## Building bundles

```bash
uv run python scripts/fetch_europepmc.py PMC11686150 PMC11615295 PMC11526104 --out data/real
```

This writes `data/real/<PMCID>/` with `manuscript.pdf`, `source_data/` (every workbook and CSV
from the supplement), `supplementary/` (supplementary PDFs and figure images) and a
`bundle.yaml` with title, DOI and the file roles. `data/` is git-ignored. Downloads are slow
(Europe PMC serves the archive at roughly 100 KB/s), so expect a few minutes per paper.

## Running the audit

```bash
for id in PMC11686150 PMC11615295 PMC11526104; do
  uv run scitrace ingest data/real/$id --out audit/$id
  uv run scitrace audit  audit/$id --no-llm
done
```

Read `audit/<PMCID>/findings.tsv`. For every finding, decide one of:

- **true**: the data really are duplicated or derived, and the paper does not say so;
- **legitimate**: the paper explains it (shared control, normalization, a derived variable
  described in the methods, the same measurement shown in two panels);
- **false**: the detector is wrong about the data.

The ratio of legitimate to true is what the M5 mapper exists to fix; the false count is a bug
report for the engine. Record both below.

## Results log

(appended per run)

### Run 1, 2026-12-29, M1 DATA engines, two Nature Communications papers

Fetched with `scripts/fetch_europepmc.py`. The third paper (PMC11526104) was still downloading
when this was written.

**First pass (engines as shipped at M1):** 47 findings on PMC11686150 and 257,077 on
PMC11615295. The blow-up came from the affine detector pairing sparse proteomics rows that share
zero patterns, and from R^2 alone being a poor criterion on real tables. Fixes made before the
second pass: affine matches must be exact to stored precision; sparse and low-entropy vectors are
skipped; sequence runs need at least half their values distinct; monotone axis columns are
labelled and not counted; simple fractions (k/17, percentages of small counts) are not treated
as rare values; affine matches are aggregated per block pair; the reordered detector needs 60 %
distinct values.

**Second pass:** 13 findings on PMC11686150 (4 reportable), 77 on PMC11615295 (75 reportable).
Manual classification of the reportable ones:

| Paper | Finding | Classification | Note |
|---|---|---|---|
| PMC11686150 | Supp Fig. 6c, two WT columns identical for 15 rows | **true candidate** | two displacement-response columns with identical values; to check against the figure |
| PMC11686150 | Supp Fig. 7d, P21 and P42 thresholds identical for 5 animals | review | plausible for 5 dB-step thresholds; minor |
| PMC11686150 | Supp Fig. 7d vs 7e, same 8 thresholds in a different order | review | same animals shown in two panels, two values swapped |
| PMC11686150 | Fig. 6b, shifted repeats of threshold rows | review | low-entropy threshold data (95 = no response) |
| PMC11615295 | Fig. 2, columns fl/fl 4 = fl/fl 9 and fl/fl 5 = fl/fl 10 over 22 time points | **true candidate** | two animals' entire glucose time series duplicated |
| PMC11615295 | Fig. 2 vs Supp Fig. 10, same glucose values | legitimate (shared data) | same measurements shown in main and supplementary panels; needs the M5 mapper |
| PMC11615295 | Fig. 3b, "upload (expected)" = k x "REFLIST" | legitimate (derived) | PANTHER enrichment export; expected count is reflist x list size / genome |
| PMC11615295 | Fig. 3c, "normalize to Wt" = 0.5076 x "L/H", and F = E / D | legitimate (derived) | normalization columns, named as such |
| PMC11615295 | Supp Fig. 7, 44 identical records under two protein IDs | legitimate (structure) | STRING-style pair table; each interaction appears in both directions |
| PMC11615295 | peptide sheets, "MS/MS IDs" = "Best MS/MS", "Intensity" = "Intensity L" | legitimate (structure) | MaxQuant export columns equal by construction when the heavy channel is 0 |
| PMC11615295 | Fig. 3b, 117 identical six-value rows | legitimate (structure) | GO terms with identical gene sets have identical statistics |
| PMC11615295 | Fig. 3c, protein "PKM" listed twice | review | duplicate entry in a protein list |

**What this says.** The detectors find real duplications (two strong candidates in two papers)
and localize them exactly. Most other reportable findings are true statements about the data
that have a legitimate structural or declared explanation: tool exports, normalization columns,
data reused across panels. Separating those from the candidates is the job of the M5 mapper
(captions, headers, methods) and interpreter; the engines should keep reporting them, but as
"consistent" once the explanation is known. No finding was factually wrong about the cells.

**Engine follow-ups noted:** header-aware explanations (identical or suffix-related headers such
as "Intensity" and "Intensity L"); mark large tables with many identical rows as structural;
noisy near-duplicates remain undetected.

### Run 2, 2026-12-29, all three papers, after the second round of hardening

Third paper added: PMC11526104 (HIF1α, T cells; 5 workbooks, 106 sheets, RNA-seq and ChIP
tables of up to 19,000 rows). Its first pass gave 945 findings in 460 s, almost all identifier
issues reported one by one on gene tables. Fixes: row vectors are skipped in blocks taller than
500 rows (the record hash covers rows in linear time); window extension on long identical
columns is linear instead of quadratic; rare-value screening is vectorized; identifier issues are
aggregated per block and kind, and twenty or more repeats are labelled structural; every shared
run carries a chance estimate (windows / distinct^length) and is dropped above 0.05; whole or
subset duplicates with identical column headers are explained as "same table supplied twice";
re-sorted columns with identical headers are review-level.

| Paper | Findings | Reportable | Duplication engine time |
|---|---|---|---|
| PMC11686150 | 12 | 6 | 0.1 s |
| PMC11615295 | 28 | 26 | 1.4 s |
| PMC11526104 | 69 | 52 | 3.3 s (was 460 s) |

Classification of the reportable findings not already covered in Run 1:

| Paper | Finding | Classification | Note |
|---|---|---|---|
| PMC11526104 | Fig. 2G vs Fig. S3D, two 12-value columns identical (twice) | legitimate (shared data) or **candidate** | same group shown in main and supplementary panel; the caption decides |
| PMC11526104 | Fig. 7A vs 7E, Fig. 7B vs 7F, Fig. 3C vs 3D shared values | legitimate (shared data) | data reused across panels; mapper territory |
| PMC11526104 | 13C-MFA results, rows 17 = 18, 20 = 21 (18 values) | legitimate (structure) | reactions in a linear pathway carry the same flux |
| PMC11526104 | pathway tables, identical six-value rows | legitimate (structure) | GO terms with the same gene overlap have the same statistics |
| PMC11526104 | Top 50 DEGs vs Fig. S2B, same columns re-sorted | legitimate (same table) | now review-level with the header note |
| PMC11526104 | 17 derived columns (DESeq2 stat = lfc / lfcSE, interval length = end - start + 1) | legitimate (tool output) | candidate for a known-tool-column list in the interpreter |
| PMC11526104 | 17 identifier groups (duplicate ENSMUSG ids, gene ratios turned into Excel dates) | legitimate (structure), one real curiosity | "6/1969"-style gene ratios stored as dates is a classic Excel artefact worth a note in the report |
| PMC11686150 | Fig. 9b, shifted repeats of threshold rows; Supp Fig. 7d/7e shared P42 values | review | low-entropy ABR data reused across panels |

Running tally over three papers: 2 strong candidates, about 10 review items, roughly 70
legitimate structural or declared duplications, 0 findings wrong about the cells. The legitimate
class is what the M5 mapper and interpreter must absorb; the engines now carry the facts they need
(headers, coverage, chance, structure flags) to do so.


### S2 manuscript parser on the three papers, 2026-12-29

`scripts/fetch_europepmc.py` now also saves the JATS full text as `manuscript.xml` (Europe PMC
returned HTTP 500 for PMC11526104's XML at the time; retry later). `scitrace parse <audit> --show`
prints the summary used for this check.

| Paper | Format | Sections | Captions (panels right) | Images linked | References split / parsed | Citation sentences (refs covered) |
|---|---|---|---|---|---|---|
| PMC11686150 | PDF | 11 | 10 / 10 | 28 / 28 | 76 / 76 | 59 (57) |
| PMC11686150 | JATS | 18 | 10 / 10 | 20 (from XML graphics) | 76 / 76 | 57 (≈ all) |
| PMC11615295 | PDF | 10 | 8 / 8 | 8 / 8 | 66 / 66 | 56 (57) |
| PMC11615295 | JATS | 18 | 8 / 8 | 16 | 66 / 66 | 61 (66) |
| PMC11526104 | PDF | 10 | 7 / 7 (upper-case panels) | 7 / 7 | 84 / 84 | 86 |

Problems found and fixed during the check: headings embedded in the first line of a text block;
genotype superscripts (-/-) and subscripts (O2) taken for citation numbers; author affiliation
numbers counted as citations; images on pages without a caption left unlinked; a reference
starting with a lower-case surname ("van der Windt") stopping the numbered split; upper-case
panel letters; running headers and footers in section text; figure axis labels inside image
rectangles counted as prose; journal and volume glued together in JATS mixed citations.


### Run 3, 2026-12-29, M2 randomness engine on the three papers

| Paper | RNG findings | Of which | Randomness stage time |
|---|---|---|---|
| PMC11686150 | 8 | 7 F1 precision screens, 1 F2 standardized reuse (P21 vs P42 thresholds, same sorted sequence shifted by 10 dB) | 5 s |
| PMC11615295 | 12 | 11 F1 screens, 1 F1 exact-target (a glucose column with mean exactly 0.072, chance 0.4 %) | 6 s |
| PMC11526104 | 7 | 6 F1 screens, 1 F1 exact-target (two GC-MS columns with mean exactly 20.0 at 9 decimals: normalized data) | 6 s |

No seed was recovered for any column in the three papers (search space 2,000 or 20,000 seeds
per generator across 9 generators), which is the expected result for measured data and is
reported as such, not as evidence of authenticity. First-pass problems fixed before these
numbers: the distribution-fit flag firing on integer count columns and large tables (removed);
full-precision flags on DESeq2 and MaxQuant statistic columns (header lexicon); standardized
reuse re-reporting plain copies and time axes (excluded); 90 s runtime from spurious seed
candidates on integer columns (candidate cap and staged validation).

### Run 4, 2026-12-29, M3 image duplication on the three papers

Images come from two sources per paper: the rasters embedded in the PDF (high resolution) and
the publisher figure JPGs from the Europe PMC archive. Panels are cut along white gutters.

| Paper | Images | Panels | IMG findings | Consistent (same figure, two sources) | Review | Discrepancy | Time |
|---|---|---|---|---|---|---|---|
| PMC11686150 | 38 | 126 | 36 | 25 | 5 | 6 | 6 s |
| PMC11615295 | 16 | 249 | 39 | 28 | 11 | 0 | 11 s |
| PMC11526104 | 14 | 217 | 1 | 1 | 0 | 0 | 0.7 s |

The six remaining discrepancies in PMC11686150 are geometric matches with correlation above 0.9
after alignment (Fig. 4 panels under a scale change, and tiles of the Fig. 6 montage that are
shifted copies of each other) plus two Fig. 6 tiles that are near-identical (SSIM 0.99). They
are candidates for a human look, with overlays in `audit/PMC11686150/image_comparisons/`; the
likeliest benign explanation is one field shown in several channels or at two magnifications. Both have overlays in `audit/PMC11686150/image_comparisons/`. The review items are
adjacent same-figure panels that are similar but not pixel-identical (fields in several
channels or conditions), possible insets, plot panels that share axes, and repeated strips
inside panels that pass the correlation check. No image finding was wrong about the pixels; the
question in every case is the caption's explanation, which the M5 mapper will read.

First-pass problems fixed on these papers: hundreds of geometric "matches" from keypoint geometry
alone (repetitive tissue, shared axes) until an appearance check after alignment was added; the
warp was applied in the wrong direction for scaled copies; images from the PDF and from the XML
graphics were both labelled with the XML name so the "same figure, two sources" explanation never
fired; text labels and border strips produced copy-move hits; fluorescence channels of one field
look identical in greyscale (now a review with a colour-channel note); a panel resembling three or
more others in its own figure is reported once as a grid of similar fields; the first panel
splitter cut at every white run at once and lost whole rows when a bar plot's gaps fragmented
them below the minimum size (replaced by a grid XY-cut); white fill around rotated crops was
counted against dark image content in the correlation (now excluded); luminance greyscale
nearly erased blue (DAPI-like) channels, destroying keypoints and correlation (matching now
uses the brightest channel).

### Run 5, 2026-12-29, M4a citation identity on the three papers

Every entry of each reference list was resolved against Crossref, OpenAlex, PubMed and Europe
PMC (`scitrace cite audit/<PMCID>`; no API keys were set). Cold runs took 108, 139 and 184 s;
from the response cache under `audit/cache/` each paper takes under 30 s.

| Paper | Source | References | Resolved | On 2+ services | CIT findings | What they are |
|---|---|---|---|---|---|---|
| PMC11615295 | JATS | 66 | 66 | 66 | 2 | ref 19 cites a **retracted** article (Iwaoka & Kataoka, J. Biol. Chem. 2018; flagged by OpenAlex, PubMed, Europe PMC and the Crossref update index); ref 33 gives volume 22 where PNAS 117 is indexed (title also misspells "browning") |
| PMC11686150 | JATS | 76 | 76 | 76 | 5 | correction notices on refs 41, 48, 50, 66, 68 (review, minor) |
| PMC11526104 | PDF | 84 | 84 | 83 | 4 | correction notices on refs 11, 37, 53, 55 (review, minor) |

Plus one consistent summary finding per paper. No reference was reported as not found or as a
DOI mismatch, so on this set the detector's precision for C5 cannot be measured; the synthetic
benchmark (fabricated entries, wrong DOIs) covers that case at 1.00.

First-pass problems fixed on these papers: two references were reported as not found because
the parser had mis-split them (hyphenated initials "Jin, J.-O." broke the author pattern; a
single-author entry "Ong, S. E. The expanding field of SILAC" had no "&" or "et al." to anchor
on), and one fragment "Ong, S" then matched an unrelated OpenAlex record at 0.85 through the
containment rule; "Liberman, M. C. Auditory‐nerve response" lost its Unicode hyphen in ASCII
folding and scored 0.68 on the title. Phrase title searches on OpenAlex, PubMed and Europe PMC
returned nothing for an indexed Frontiers paper; AND-ed title words find it. A transient
Crossref 5xx left one reference unresolved once; failed routes are now retried and a "not found"
with an unreachable service is a review, not a discrepancy. The resolver also accepts a candidate
whose title is contained in the raw reference string, so a parser failure on its own no longer
produces a false "not found". The PDF-parsed paper resolved as completely as the JATS ones.

### Run 6, 2026-12-29, M4b claim support on the three papers

Every citation sentence was split into claims and each claim-reference pair judged against the
cited work's text (`scitrace claims audit/<PMCID>`, model claude-opus-5 through the gateway,
four calls in parallel). Sources: Europe PMC full text when the cited work has a PMCID, else the
abstract; publisher PDFs behind bot protection (jbc.org, cell.com) returned 403 and were skipped.

| Paper | Contexts | Claim-ref pairs | C0 | C1 | C2 | C3 | C4 | C6 | Full text / abstract / none | LLM calls | Input tokens | Time |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| PMC11615295 | 61 | 91 | 26 | 27 | 23 | 0 | 2 | 13 | 26 / 40 / 0 | 99 | 0.54 M | 20 min |
| PMC11686150 | 57 | 127 | 17 | 31 | 61 | 2 | 1 | 15 | 23 / 52 / 1 | 134 | 0.57 M | 14 min |
| PMC11526104 (PDF) | 80 | 127 | 20 | 46 | 31 | 1 | 2 | 27 | 15 / 44 / 3 | 131 | 0.53 M | 13 min |

Contradictions (C4), each with a quotation verified against the source text:

- PMC11615295 ref 15: the manuscript says the hypothalamus "has been found to express Pdx1";
  the cited mouse paper reports endogenous Pdx1 undetectable in the hypothalamus and calls the
  transgene expression there ectopic.
- PMC11615295 ref 19: cited for PDX1 and NEUROD1 rising as MAFA falls; the cited abstract says
  those two factors did not change. This is also the retracted source found in run 5.
- PMC11686150 ref 24: Lypd1 and Grm8 are cited as type IC spiral ganglion neuron markers; the
  cited work assigns them to type Ib and lists other markers for type Ic.
- PMC11526104 refs 8 and 23: a transcriptomic role of HIF1α (the cited study found only Myc
  deletion mattered) and spleen and lymph nodes as "more oxygenated" (the cited abstract reports
  hypoxic germinal centres in lymphoid organs). Both judged from abstracts: candidates for the
  M5 verifier, not verdicts.

Unsupported (C3) with full text available: two references in PMC11686150 cited for Tmie
expression that never mention Tmie; in PMC11526104 the statement that checkpoint blockade is
limited "largely because of therapeutic resistance" cited to a long-term trial report that
discusses durable benefit and never resistance. Judgements are not perfectly stable between
runs of the same paper: a second pass on PMC11526104 (after the isotope fix changed six
contexts) moved one abstract-only pair from C4 to C2 and three pairs between C1 and C2, and
the number of unverifiable quotations varied from 3 to 11. The M5 verifier is the planned
answer; until then a C4 or C3 from an abstract is a candidate for a human read.

What the judge is not: a C2 "partially supported" is common (23 to 61 per paper), mostly
sentences that bundle several facts of which the cited work supports one, or that state a
result more broadly than the source. They are review items at minor severity and will need the
M5 interpreter to rank them; a reader should start with C4 and C3.

First-pass problems fixed on these papers: in the PDF-parsed paper the isotope notation
"¹³C glucose" (a superscript glued to a letter) was read as citation 13, which made reference 13
(a RORγ agonist paper) look "unsupported" for six metabolic-flux methods sentences (a superscript
or bracketed number followed directly by a letter is no longer a citation); quotations with internal ellipses failed verification until pieces
were matched in order; typographic quotes in the source broke exact matching (quotes are
ignored in comparison); a unit test accidentally reached the gateway through the default
settings, so an autouse fixture now disables gateway configuration in every unit test.

### Run 7, 2026-12-30, M5 pipeline on PMC11615295 (capped)

`scitrace audit` with the mapper, the claim judge capped at 2 contexts, and the interpreter and
verifier capped at 3 findings each (`SCITRACE_AGENTS__MAX_FINDINGS_PER_STAGE=3`), on a copy of
the PMC11615295 audit. The deterministic stages, `scitrace run --no-llm`, take 45 s from the raw
bundle to the HTML report.

| Stage | Result |
|---|---|
| Mapper | 10 sheet-to-figure links from sheet names ("Figure 3b" -> Fig3 panel b, "Supplementary Figure 10" -> FigS10); 30 declarations, all verbatim (derived variables such as islet mass = area percentage x pancreas weight, sample sizes, one shared control). No DATA finding sat on a sheet with a declared shared control, so nothing was demoted. |
| Interpreter | 3 findings: 2 rewrites accepted; 1 rejected because it quoted "1574", a row number present only inside the range `I2:AS1574` (fixed: digits inside ranges are now allowed). Proposed severities were lower than the templates (moderate or minor instead of major). |
| Verifier | 3 discrepancies. DATA-001 and DATA-002 ("repeated sequence within one block", major): `compare_ranges` reproduced the equalities exactly (147/147, 131/131, slope 1.0), then `peek_range` of the header rows showed columns M, N, O to be "Sequence coverage [%]", "Unique + razor sequence coverage [%]" and "Unique sequence coverage [%]", three nested MaxQuant metrics that coincide whenever every peptide is unique: **refuted**, informational. CIT-001 (retracted reference 19): record matched on four routes, the citing sentence uses the work as affirmative support, no "retract" anywhere in the manuscript: **confirmed independent**, severity moderate. |

The two refutations are the strongest result of the milestone: the duplication engine was right
about the cells and wrong about their meaning, and a second agent reading the headers caught it.
The same column-header reasoning should move into the deterministic engine (nested metric
columns in tool exports) so that the verifier is not needed for the common case.
