# SciTRACE prior-art survey: reusable skills, libraries, models and benchmarks

Date: 2026-12-28. Compiled from six parallel web surveys, each verifying repositories by fetching their pages or the GitHub/PyPI/CRAN APIs. Items marked *(unverified)* were seen only in search results. "Maintained" is approximate (last release / push year).

Fit codes: **READY** = pip/CRAN installable and usable as-is; **ADAPT** = usable code or algorithm but needs porting, wrapping or licence work; **EVAL** = dataset or benchmark for testing SciTRACE; **REF** = design reference only.

---

## 1. Summary: what to reuse per SciTRACE module

| SciTRACE module | Ready-to-use now | Adapt / port | Benchmarks for evaluation | We must build |
|---|---|---|---|---|
| Ingestion & evidence mapping | GROBID (+ python client), Docling, pdfplumber, openpyxl, Camelot | pdffigures2, s2orc-doc2json schema, DocLayout-YOLO (figure boxes), K-Dense `LiteParse` skill | — | Panel label <-> legend <-> data-series linker; claim-figure-data-code mapping table |
| 4.1 Computational reproducibility | repo2docker, SWE-ReX, Docker + gVisor, pytest-regressions, datacompy, statsmodels TOST, Semgrep, Tree-sitter | Inspect-evals `core_bench` + `paperbench` harnesses, PaperBench rubric-tree judge, PaperRepro (R/Stata) | CORE-Bench, PaperBench, SciReplicate-Bench, LMR-Bench, MLR-Bench | Published-number <-> code-output mapper; hard-coded-result / plotting-only static detector; LLM env-repair loop |
| 4.2 Figure reconstruction | pdfplumber / PyMuPDF vector primitives, lifelines (KM), scikit-learn metrics, DePlot or northlight chart-to-table (raster fallback) | pdfgraph2csv (auto axis calibration, `--errbars`), WebPlotDigitizer `errorBarFinder`, AutoExtract (error-bar aware), ChartDete (axis/tick detection) | ChartQA / PlotQA / ChartNet (point values only) | Error-bar-aware vector digitizer with uncertainty; SD vs SEM inference from legends |
| 4.3 Randomness forensics | benford_py, pypcurve, randcrack (MT19937), scipy.stats | scrutiny (R), reappraised (R: Carlisle/Bolland, summary-stat matching), digitTests / terminaldigits (R), zcurve (R), tidychain (calcChain, R) | Hartgerink fabricated-vs-genuine data, simdistr Saitoh tables, scrutiny `pigs` sets | Excel RAND/NORMINV and NumPy/R seed-recovery for suspected synthetic blocks; Simonsohn excessive-similarity test; exact-target mean/SD detector |
| 4.4 Data integrity | pandas, datasketch (MinHash/LSH), splink, openpyxl (formulas + cached values), `formulas` (dependency graph), LibreOffice headless recalc | scrutiny `duplicate_count_colpair`, TaCLe constraint learning (research code) | FabTab / TAB-AUDIT *(release URL not found)* | Cross-sheet / cross-file rolling-window numeric-sequence matcher; derived-column inference without formulas; Python calcChain parser |
| 4.5 Image integrity | imagededup, ImageHash, OpenCV SIFT/ORB + RANSAC, DINOv2 + FAISS/hnswlib, Docling / DocLayout-YOLO for figure crops | sciint/SILA pipeline (panel split, copy-move, provenance), RSIIL forgery synthesiser, SimCFS panel splitter, CAT-Net (JPEG only) | RSIID (CC BY), BioFors (by author request), PoliMi western-blot sets | Permissively licensed deep forgery localiser (TruFor/Noiseprint are non-commercial); pip-installable panel splitter |
| 4.6 Citation verification | RefChecker, habanero (Crossref incl. retraction filter), pyalex, Bio.Entrez / metapub, Europe PMC REST, Unpaywall, paperscraper, `paper-search-mcp` | SemanticCite (Qwen3 checker, Supported/Partial/Unsupported), Citation-Integrity (MultiVerS), SciCite intent filter, HalluCiteChecker | HALLMARK (hallucinated refs), Citation-Integrity corpus, Zhang & Abernethy, SciCiteVal, SciFact-Open | Clean-licence end-to-end existence + retraction + full-text support pipeline (Hallucinator does it but is AGPL) |
| 4.7 Statistical audit | scipy, statsmodels, pingouin, lifelines, scikit-learn | statcheck (R; Python port is stale), scrutiny GRIM/GRIMMER/DEBIT/RIVETS, rsprite2, effectsize (R) | statcheck validation sets | Sample-size consistency cross-checker (text vs legend vs df) |
| 4.8 Claim-evidence consistency | PaperQA2 (`contracrow`), SciBERT claim-detection models | PaperAudit (planner/retriever/specialist agents), Black Spatula error taxonomy, Skepthical pipeline | FLAWS (713 paper-error pairs), PaperAudit-Bench, WithdrarXiv-Check, Skepthical injected errors (357) | Claim dependency graph; overclaim detector |
| 5 Independent verification | — | PaperBench judge pattern, MLR-Judge fabrication rubric | — | Second-implementation verification of each finding |

---

## 2. Claude Code skills, MCP servers and agent frameworks

| Name | What it does | Licence | URL | Fit |
|---|---|---|---|---|
| anthropics/skills | Official `pdf`, `xlsx`, `docx`, `pptx` document skills (already available in this session) | Apache-2.0 | https://github.com/anthropics/skills | READY (ingestion, report export) |
| K-Dense-AI scientific-agent-skills | 177 skills. Relevant: Paper Lookup (PubMed/OpenAlex/bioRxiv/S2/Crossref), LiteParse (PDF with bounding boxes + OCR), Statistical Analysis, Statistical Power, Peer Review, Scientific Critical Thinking, Citation Management, DataLad. Install: `npx skills add K-Dense-AI/scientific-agent-skills` | MIT | https://github.com/K-Dense-AI/scientific-agent-skills | READY |
| openags/paper-search-mcp | One MCP server / CLI / skill covering arXiv, PubMed, bioRxiv, S2, Crossref, OpenAlex, Europe PMC, Unpaywall (3.4k stars) | MIT | https://github.com/openags/paper-search-mcp | READY (citation module) |
| cyanheads/pubmed-mcp-server | PubMed + Europe PMC, iCite, DOI/PMID/PMCID conversion | Apache-2.0 | https://github.com/cyanheads/pubmed-mcp-server | READY |
| oksure/openalex-research-mcp | 31 OpenAlex tools | MIT | https://github.com/oksure/openalex-research-mcp | READY |
| blazickjp/arxiv-mcp-server | Reads arXiv LaTeX source section by section | Apache-2.0 | https://github.com/blazickjp/arxiv-mcp-server | READY (arXiv papers) |
| liyux3/scholar-mcp | Federated search, page-aware reading | PolyForm Noncommercial | https://github.com/liyux3/scholar-mcp | Licence blocks commercial use |
| Session connectors already present | PubMed, bioRxiv, Clinical Trials, ChEMBL MCP connectors; `deep-research`, `pdf`, `xlsx`, `dataviz` skills | — | — | READY |
| Claude Agent SDK | Subagents, hooks, MCP, skills auto-loaded from `.claude/`, permissions, sessions (Python/TS) | Anthropic ToS | https://code.claude.com/docs/en/agent-sdk/overview | Recommended orchestrator for LLM layers |
| LangGraph / CrewAI | Stateful graph orchestration; AutoGen is archived | MIT | — | Alternative |

### LLM paper-checking projects (architecture references and eval sets)

| Name | What it checks | Licence | URL | Fit |
|---|---|---|---|---|
| PaperAudit | Planner / Retriever / Specialist agents; 8 synthetic error categories; HF dataset + fine-tuned Qwen3/Llama | unstated | https://github.com/TU2021/PaperAudit | ADAPT + EVAL (closest to module 4.8) |
| Skepthical (arXiv 2611.17052) | Retrieves cited papers, CAS math checks, executes numeric code; 357 injected errors in 30 preprints; evaluates Claude Code configs | released | https://arxiv.org/abs/2611.17052 | REF + EVAL (nearest overall design) |
| FLAWS (arXiv 2511.21843) | 713 paper-error pairs with localisation metric | data | https://arxiv.org/abs/2511.21843 | EVAL |
| WithdrarXiv-Check | Reasoning LLMs on withdrawn arXiv papers; LLM-judge harness | code + data | https://github.com/tianmai-zhang/WithdrarXiv-Check | EVAL |
| "To Err Is Human" (arXiv 2512.05925) | GPT-5 correctness checker; 83.2% precision on 316 flags | no code | https://arxiv.org/abs/2512.05925 | REF |
| Black Spatula Project | Math / method / logic / figure / citation errors; 10-level severity scale | MIT (stale Dec 2024) | https://github.com/The-Black-Spatula-Project | REF (severity taxonomy) |
| PaperQA2 | Agentic RAG with grounded citations; `contracrow` contradiction detection | Apache-2.0 | https://github.com/Future-House/paper-qa | READY (claim-support checks) |
| Sakana AI-Scientist reviewer | Review prompts only | restrictive RAIL licence | https://github.com/SakanaAI/AI-Scientist | REF only |
| YesNoError, Elicit, Scite Assistant, Kosmos/Edison | Commercial comparators | closed | — | Comparators |

---

## 3. Manuscript parsing and figure digitization

### PDF to structured text
| Name | Notes | Licence | URL | Fit |
|---|---|---|---|---|
| GROBID + grobid-client-python | TEI XML: sections, figure/table captions with coordinates, parsed references (~0.87-0.90 F1); Java service, CPU-fast; active | Apache-2.0 | https://github.com/grobidOrg/grobid | READY (primary) |
| Docling (IBM) | Layout, reading order, tables, figure crops + captions, basic chart-to-table | MIT | https://github.com/docling-project/docling | READY (alternative backbone) |
| pdfplumber | chars / lines / rects / curves with coordinates; tables | MIT | https://github.com/jsvine/pdfplumber | READY |
| PyMuPDF / pymupdf4llm | Fast text, `get_drawings()`, image xref extraction | **AGPL-3.0** / commercial | https://github.com/pymupdf/PyMuPDF | READY, licence watch |
| Camelot / tabula-py | Table extraction to DataFrame | MIT | — | READY |
| Marker | PDF to Markdown, GPU | Apache code; weights OpenRAIL-M ($5M revenue cap) | https://github.com/datalab-to/marker | ADAPT |
| MinerU | PDF to Markdown/JSON | AGPL-3.0 + addendum (two surveys disagreed; verify) | https://github.com/opendatalab/MinerU | REF |
| pdffigures2 (AI2) | Figures, tables, captions; Scala; stale | Apache-2.0 | https://github.com/allenai/pdffigures2 | ADAPT |
| s2orc-doc2json | GROBID TEI to S2ORC JSON schema | Apache-2.0 | https://github.com/allenai/s2orc-doc2json | ADAPT (schema) |
| DocLayout-YOLO | Figure bounding boxes; weights Apache-2.0, code AGPL | mixed | https://github.com/opendatalab/DocLayout-YOLO | READY (weights) |

### Vector plot geometry from PDFs
| Name | Notes | Licence | URL | Fit |
|---|---|---|---|---|
| pdfgraph2csv | Vector PDF to CSV for scatter / line / bar / box / violin / heatmap; **auto axis calibration from tick labels** (linear/log/date); `--errbars`; 3 stars | MIT | https://github.com/Derek-Jones/pdfgraph2csv | ADAPT (closest match; small project) |
| figure-digger | Vector-lossless + VLM-assisted axis identification; overlay QA images | MIT | https://github.com/Jeff-920/figure-digger | REF (QA-overlay idea) |
| plotextract, pdf-curve-extract, svg2data | GUI or tiny projects | mixed | — | REF |

### Raster digitizers and chart-to-table models
| Name | Notes | Licence | URL | Fit |
|---|---|---|---|---|
| WebPlotDigitizer v5 | `errorBarFinder` and box-plot tools; no CLI; AI Assist closed | AGPL-3.0 | https://github.com/automeris-io/WebPlotDigitizer | ADAPT (port algorithms) |
| AutoExtract (gordonzyxu fork) | Bar / dot / box / violin / line means **and error bars**; infers SD vs SEM from caption; RapidOCR + YOLOv5 | none stated | https://github.com/gordonzyxu/AutoExtract | ADAPT (only error-bar-aware OSS found; licence gap) |
| northlight-ai/chart-to-table-multilingual-small | 258M, CPU-friendly chart to Markdown table; beats DePlot | Apache-2.0 | Hugging Face | READY (raster fallback) |
| DePlot / MatCha (Google) | Chart to linearised table | Apache-2.0 | HF `google/deplot` | READY baseline |
| ChartDete / CACHED | 18 chart element classes (axes, ticks, legends) | MIT | https://github.com/pengyu965/ChartDete | ADAPT |
| UniChart (MIT), TinyChart-3B (Apache), OneChart (Apache), ChartGemma (GPL-3) | Chart VLMs; none output error bars | mixed | — | REF |

### Reference parsing and identifier resolution
GROBID (Apache) | AnyStyle (Ruby, BSD, active) | refextract (GPL-2, active) | habanero (MIT) | pyalex (MIT) | Crossref `update-type:retraction` filter + daily Retraction Watch CSV (gitlab.com/crossref/retraction-watch-data) | Semantic Scholar API | Europe PMC REST | Unpaywall.

---

## 4. Computational reproducibility and sandboxing

| Name | Notes | Licence | URL | Fit |
|---|---|---|---|---|
| repo2docker | Builds a Docker image from an arbitrary repo (requirements.txt, environment.yml, install.R, DESCRIPTION, Dockerfile, Julia); the only zero-authoring builder | BSD-3 | https://github.com/jupyterhub/repo2docker | READY |
| SWE-ReX | Backend-agnostic execution layer (Local, Docker, Modal, Fargate, Daytona); sessions and exit codes | MIT | https://github.com/SWE-agent/SWE-ReX | READY |
| Docker/Podman + gVisor | `--network none`, GPU via nvidia toolkit | Apache-2.0 | https://github.com/google/gvisor | READY (local default) |
| E2B | Hosted Firecracker; domain egress allowlists; **no GPU** | Apache infra, hosted | https://github.com/e2b-dev/infra | READY for CPU papers |
| Modal | `block_network`, outbound policy; GPU sandboxes with gVisor | proprietary hosted | https://modal.com/docs/guide/sandbox-networking | READY for GPU papers |
| Daytona | Hosted; OSS core archived Oct 2026 | AGPL (archived) | https://github.com/daytonaio/daytona | hosted only |
| Inspect-evals `core_bench` and `paperbench` | Working Docker harnesses, task format, rounding-aware numeric scorer, rubric-tree LLM judge | MIT | https://github.com/UKGovernmentBEIS/inspect_evals | READY (fork as eval skeleton) |
| PaperBench (OpenAI) | 20 ICML'24 papers, 8,316 rubric leaves, judge | MIT | https://github.com/openai/frontier-evals/tree/main/project/paperbench | EVAL + judge pattern |
| CORE-Bench | 270 tasks / 90 papers (Py + R, Code Ocean capsules); `report.json` scorer; original harness unmaintained | MIT | https://github.com/siegelz/core-bench | EVAL (task format reusable) |
| PaperRepro / REPRO-Bench | Social-science reproduction agents (Setup, Execution, Scoring, Summary); Stata/MATLAB | unstated | https://github.com/luolin101/PaperRepro | ADAPT (closest in spirit) |
| MLR-Bench | MLR-Judge finds ~80% fabricated agent results | MIT | https://github.com/chchenhui/mlrbench | ADAPT (fabrication rubric) |
| SciReplicate-Bench, LMR-Bench, ResearchCodeBench, SciCode, EXP-Bench/Curie, Paper2Code | Further benchmarks; LMR-Bench ships Dockerfiles + unit tests | mixed | — | EVAL / REF |
| pytest-regressions, datacompy, deepdiff, nbval | Tolerance-based numeric / DataFrame / notebook diffs | MIT / Apache / BSD | — | READY |
| statsmodels `ttost_ind`, pingouin `tost` | Equivalence testing for seed sweeps | BSD / GPL-3 | — | READY |
| Semgrep, Tree-sitter, Python `ast`, code2flow, nbQA, papermill | Static detection of hard-coded results, missing stages, plotting-only scripts | mixed OSS | — | READY primitives (rules must be written) |
| ReproZip | Traces a run to find missing inputs | BSD-3 | https://github.com/ViDA-NYU/reprozip | ADAPT (tracer) |

Reproducibility-rate studies that set expectations: Trisovic 2022 (74% of 9,078 Dataverse R files fail on re-run), Samuel & Mietchen 2024 (about 4% of 27,271 PMC notebooks run error-free), Saju 2025 (25.9% of OSF R supplements complete in Docker), CORE-Bench best agents 21% to 51% on Hard.

---

## 5. Statistical forensics and data integrity

| Name | Language | What it does | Licence | URL | Fit |
|---|---|---|---|---|---|
| scrutiny (Jung) | R | GRIM, GRIMMER, DEBIT, RIVETS; `grim_map`, `grimmer_map`, `debit_map`, `duplicate_count`, `duplicate_count_colpair`, `duplicate_tally`, `audit`, `seq_disperse`; CRAN 1.0.0 (2026-11). Known GRIMMER false-positive bug (issue #80) | MIT | https://github.com/lhdjung/scrutiny | ADAPT (port core to Python or call via rpy2) |
| statcheck (Nuijten) | R | Extracts APA test reports, recomputes p; CRAN 1.6.1, active | GPL-3 | https://github.com/MicheleNuijten/statcheck | ADAPT (wrap R; Python port on PyPI is stale) |
| rsprite2 | R | SPRITE + GRIM/GRIMMER | MIT | https://github.com/LukasWallrich/rsprite2 | ADAPT |
| pysprite, grim (PyPI) | Python | SPRITE / minimal GRIM | MIT | https://github.com/QuentinAndre/pysprite | READY (small) |
| CORVIDS | Python | Diophantine reconstruction of all datasets matching M/SD/n | unverified | https://github.com/katherinemwood/corvids | REF |
| reappraised (Bolland) | R | Carlisle-Stouffer baseline p distribution, `match_fn` / `cohort_fn` summary-stat matching across trials, final-digit tests; CRAN 0.2 | MIT | CRAN `reappraised` | ADAPT (only maintained Carlisle implementation) |
| digitTests / jfa (Derks) | R | Benford, terminal-digit, repeated-value tests (JASP Audit) | GPL-3 | CRAN | ADAPT |
| terminaldigits | R | Mosimann-style terminal digit uniformity/independence | MIT | CRAN | ADAPT |
| benford_py | Python | Benford first/second digit tests, MAD | BSD-3 | https://github.com/milcent/benford_py | READY |
| zcurve (Bartos) | R | z-curve replicability estimates | GPL-3 | https://github.com/FBartos/zcurve | ADAPT |
| pypcurve | Python | p-curve | MIT | PyPI `pypcurve` | READY |
| tidychain (Hagan) | R | Parses `xl/calcChain.xml` to reconstruct formula entry order (Data Colada 109 method) *(unverified)* | ? | usrbinr.codeberg.page/tidychain | REF (rebuild in Python) |
| randcrack | Python | Recovers Mersenne Twister state from 624 outputs (Python `random`) | MIT | PyPI `randcrack` | READY (narrow) |
| datasketch, splink, dedupe, recordlinkage | Python | Near-duplicate rows and record linkage at scale | MIT / BSD | — | READY |
| openpyxl, `formulas`, pycel, xlcalculator | Python | Formulas + cached values; formula dependency graph; recalculation | MIT / EUPL / GPL-3 / MIT | — | READY |
| LibreOffice headless | CLI | Recalculate workbooks to diff cached vs recomputed values | MPL-2 | — | READY |
| pingouin, statsmodels, scipy, lifelines, effectsize (R), esci (R), MBESS (R) | Py / R | Recalculate tests, effect sizes, CIs, survival from summary data | mixed | — | READY |

Methods papers: GRIM (Brown & Heathers 2017), GRIMMER (Allard 2018), SPRITE (Heathers et al. 2018), DEBIT (Heathers & Brown 2019), RIVETS (Brown & Heathers 2019), statcheck (Nuijten 2016), Carlisle (2017; Bolland 2019/2021), terminal digits (Mosimann 1995), excessive similarity (Simonsohn 2013), z-curve (Bartos & Schimmack 2022), calcChain (Data Colada 109, 2023).

Benchmark data: Hartgerink et al. fabricated-vs-genuine Many Labs data (PsyArXiv jkws4), simdistr Saitoh RCT tables, scrutiny `pigs1-5`, FabTab / TAB-AUDIT (arXiv 2603.19712; release URL not found), Data Colada case spreadsheets on OSF. **No curated, labelled multi-case benchmark of real fabricated datasets exists.**

---

## 6. Image integrity

| Name | What it does | Licence | URL | Fit |
|---|---|---|---|---|
| imagededup (idealo) | pHash / dHash / wHash / aHash + CNN embeddings; 0.3.3 (2025) | Apache-2.0 | https://github.com/idealo/imagededup | READY |
| ImageHash | Perceptual hashes incl. crop-resistant hash | BSD-2 | https://github.com/JohannesBuchner/imagehash | READY |
| OpenCV SIFT/ORB + RANSAC | Rotated / flipped / cropped partial reuse | Apache-2.0 | `opencv-python` | READY (write matcher) |
| DINOv2 + FAISS / hnswlib | Embedding + ANN for cross-paper search | Apache / MIT | — | READY |
| sciint / SILA (Moreira, Sci Rep 2022) | End-to-end: PDF extraction, panel segmentation, copy-move, provenance; modules on separate branches | MIT | https://github.com/danielmoreira/sciint | ADAPT (closest architectural match) |
| RSIIL / RSIID (Cardenuto & Rocha, Recod.ai) | Synthesises scientific-image forgeries with masks; 39k-image benchmark | code MIT, data CC BY 4.0 | https://github.com/phillipecardenuto/rsiil | ADAPT + EVAL (best source of labelled training data) |
| SimCFS (hrlblab) | YOLOv5 compound-figure panel splitter | none stated | https://github.com/hrlblab/ImageSeperation | ADAPT (licence gap) |
| HMS-IDAC ImageForensics | Siamese similarity net (TF1, dormant) | BSD-style | https://github.com/HMS-IDAC/ImageForensics | REF |
| BioFors (ICCV 2021) | 47,805 images / 1,031 papers; duplication and cut/sharp-transition tasks | README-only repo; data by author request | https://github.com/ISICV/BioFors | EVAL (if obtainable) |
| PoliMi western-blot manipulation localisation | Patch-wise EfficientNet; datasets + masks | none stated | https://github.com/polimi-ispl/western-blot-synthetic-manipulation-localization | ADAPT |
| TruFor, Noiseprint (GRIP-UNINA) | Strong generic splicing localisers | **non-commercial** | https://github.com/grip-unina/TruFor | Blocked for commercial use |
| CAT-Net v2 | JPEG-artifact splicing localiser; weights CC-BY 4.0 | Apache-2.0 | https://github.com/mjkwon2021/CAT-Net | ADAPT (JPEG only) |
| Acuna, Brookes & Kording 2018 | Keypoint reuse detection over 2M PMC figures | **no public code; US patent 10,997,232** | bioRxiv 10.1101/269415 | REF; patent risk |
| Proofig, ImageTwin, FigCheck | Commercial; ImageTwin has a public API | closed | — | Comparators |

---

## 7. Citation and claim verification

| Name | What it does | Licence | URL | Fit |
|---|---|---|---|---|
| RefChecker (Russinovich) | Extracts refs from PDF; verifies against S2, OpenAlex, Crossref, DBLP, ACL; LLM re-verification; CLI / HTTP / UI; active, 608 stars | MIT | https://github.com/markrussinovich/refchecker | READY (existence layer) |
| Hallucinator (Stringhini) | Rust + Python; many sources incl. PubMed, Europe PMC | **AGPL-3.0** | https://github.com/gianlucasb/hallucinator | READY but AGPL |
| HalluCiteChecker | `pip install hallucitechecker`; highlights suspect refs | Apache-2.0 | https://github.com/yusuke1997/HalluCiteChecker | ADAPT |
| HALLMARK | 2,525 entries, 14 hallucination types, 10 baselines, CI runs | MIT | https://github.com/rpatrik96/hallmark | EVAL |
| SemanticCite (arXiv 2511.16198) | Full-text citation verification: Supported / Partially / Unsupported / Uncertain; fine-tuned Qwen3 1B refiner + 4B checker via Ollama | open (licence to confirm) | https://github.com/sebhaan/SemanticCite | ADAPT (strongest direct match) |
| Citation-Integrity (Sarol 2024) | Citation-context vs cited-abstract accuracy; MultiVerS-based | MIT | https://github.com/ScienceNLP-Lab/Citation-Integrity | ADAPT + EVAL |
| SciFact + MultiVerS | SUPPORT / REFUTE / NEI with rationale; Longformer checkpoints | Apache-2.0 | https://github.com/dwadden/multivers | ADAPT (baseline) |
| Zhang & Abernethy ReferenceErrorDetection, SciCiteVal (LREC 2026), SciFact-Open | Quotation-error / citance-evidence datasets | open | https://github.com/tianmai-zhang/ReferenceErrorDetection | EVAL |
| SciCite | Citation intent (Method / Background / Result) | Apache-2.0 | https://github.com/allenai/scicite | ADAPT (filter claim-bearing citations) |
| SciBERT claim models (`atrytone/scibert_uncased_claim_id`, `biodatlab/score-claim-identification`) | Sentence-level claim detection | open weights | Hugging Face | ADAPT |
| paperscraper | Best-effort full-text retrieval by DOI (PMC, bioRxiv, publisher keys) | MIT | https://github.com/jannisborn/paperscraper | READY |
| PyPaperBot | Uses Sci-Hub | MIT | — | **Exclude** (copyright) |
| Feet of Clay / Problematic Paper Screener (Cabanac), Seek & Blastn, Papermill Alarm, Signals, Argos | Retracted-reference and papermill screens | free web / commercial, no public APIs | — | Rebuild retraction check on Crossref data |
| scite | Supporting / contrasting citations; Reference Check omits unmatched refs | commercial API | https://scite.ai | Optional signal |

### API access requirements
| API | Key / limits |
|---|---|
| Crossref | `mailto` polite pool: 10 rps single-record, 3 rps lists (since Jul 2026); retraction filter `update-type:retraction` |
| OpenAlex | **Free API key required since Feb 2026**; about 100k credits/day; list calls cost 10 credits |
| Semantic Scholar | Free key gives 1 rps; unauthenticated pool is throttled |
| NCBI E-utilities | 3 rps without key, 10 rps with free key |
| Europe PMC | No key; 10 rps per IP; `fullTextXML` for OA articles |
| Unpaywall | `email` parameter; about 100k/day (unverified) |
| S2ORC bulk | CC BY-NC; via S2 Datasets API |

---

## 8. Licence and legal watchlist

- **AGPL-3.0**: PyMuPDF (already installed), MinerU, Hallucinator, WebPlotDigitizer v5, DocLayout-YOLO code, Daytona. Fine for an academic tool; a problem for a hosted commercial service. pdfplumber (MIT) and Docling (MIT) are drop-in alternatives for most PyMuPDF uses.
- **Non-commercial only**: TruFor, Noiseprint, S2ORC bulk data, CiteWorth, scholar-mcp, Cell-DINO variants.
- **GPL**: statcheck, pingouin, ChartGemma, refextract, digitTests, zcurve. Calling an R package as a subprocess keeps SciTRACE's own code unaffected; linking pingouin in-process does not.
- **No licence file**: SimCFS, AutoExtract, PoliMi western-blot repo, PaperAudit, CORVIDS. Cannot be redistributed; use as design references or ask authors.
- **Patent**: Acuna et al. keypoint figure-reuse method (US 10,997,232). Review before commercial deployment of any SIFT-based cross-paper reuse detector.
- **Copyright**: never use Sci-Hub-backed downloaders; publisher text-and-data-mining APIs need institutional keys.

---

## 9. Gaps where nothing reusable exists (SciTRACE builds these)

1. Error-bar-aware digitization from vector PDFs with digitization uncertainty, and SD vs SEM inference from legends.
2. Cross-sheet and cross-file rolling-window matcher for repeated numeric sequences (including reordered, affine-transformed and rounded matches).
3. Derived-column inference when formulas are absent (column C = f(A, B)), with held-out validation.
4. Seed-recovery tests for Excel RAND/NORMINV, NumPy and R generators on suspected synthetic blocks; exact-target mean/SD detector; Simonsohn excessive-similarity test.
5. Mapping of published numbers (from PDF) to code outputs, and static detection of hard-coded results or plotting-only scripts.
6. Panel label to legend to data-series linking across multi-panel figures.
7. A permissively licensed deep forgery localiser and a pip-installable compound-figure panel splitter.
8. Clean-licence end-to-end citation pipeline: existence, retraction status, full-text support classification.
9. Python calcChain / xlsx metadata forensics (tidychain is R-only and off CRAN).
10. A curated, labelled benchmark of confirmed fabricated datasets and corrected source data with ground truth.

---

## 10. Recommended Phase I (MVP) stack

| Layer | Choice | Reason |
|---|---|---|
| Orchestration | Claude Agent SDK (Python) for LLM layers; plain Python for deterministic engines | Matches plan section 7.1; skills and MCP load natively |
| PDF parsing | GROBID service + pdfplumber; Docling as fallback | Apache/MIT; captions with coordinates; vector primitives |
| Spreadsheets | openpyxl (formulas and cached values) + `formulas` dependency graph + LibreOffice headless recalc | Detects formula-derived and stale cached values |
| Duplication | pandas + datasketch; custom rolling-window sequence matcher | Gap 2 is the core MVP deliverable |
| Statistics | scipy / statsmodels / lifelines; GRIM/GRIMMER/DEBIT ported from scrutiny; statcheck via Rscript subprocess | Keeps GPL code out of process |
| Figure reconstruction | pdfplumber geometry + pdfgraph2csv axis-calibration logic; northlight chart-to-table as raster fallback | Only vector path gives sub-pixel accuracy |
| Citation (early slice) | habanero + pyalex + Entrez + RefChecker; `paper-search-mcp` for agent-side lookups | All free; retraction filter included |
| Reporting | anthropics `xlsx` skill, Jinja HTML, TSVs per plan section 6.4 | Already available |
| Evaluation | Inspect-evals harness pattern; RSIID, HALLMARK, Citation-Integrity, FLAWS as external sets; own synthetic-anomaly injector | Plan section 10 |

### Decisions needed from the project owner
1. Is an R runtime acceptable as a dependency (unlocks scrutiny, statcheck, reappraised, zcurve directly), or should the core tests be ported to Python?
2. Academic / internal use or hosted commercial service? This decides whether AGPL components (PyMuPDF, WebPlotDigitizer algorithms, Hallucinator) are acceptable.
3. Where will untrusted author code run: local Docker + gVisor, or hosted (E2B for CPU, Modal for GPU)?
