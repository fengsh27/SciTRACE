# Bundle format

One directory per manuscript. File roles are inferred from names and folders; an optional
`bundle.yaml` overrides them.

```
<bundle>/
  manuscript.pdf          required unless .xml or .docx is present (the PDF also supplies images)
  manuscript.xml          JATS full text; preferred for parsing when present
  manuscript.docx         Word manuscript; preferred over PDF, below JATS
  source_data/            .xlsx .xls .xlsm .csv .tsv  (Source Data workbooks, tables)
  supplementary/          PDFs, images (.tif .tiff .png .jpg), any other supplement
  bundle.yaml             optional: title, doi, journal and role overrides
```

`bundle.yaml` keys (all optional):

```yaml
title: ...
doi: 10.1038/...
journal: Nature Communications
manuscript: paper/main_text.pdf          # when the PDF is not named manuscript.pdf
supplementary: [si.pdf, figures/FigS1.tif]
source_data: [data/Source_Data.xlsx]
```

Rules the ingest step applies:

- With several manuscript formats, the most structured one is parsed (XML, then DOCX, then
  PDF) and the PDF supplies the embedded figure images.
- Tabular files anywhere under `supplementary/` are also treated as source data.
- No supplementary images means the IMG module relies on images embedded in the PDFs; the
  manifest notes this.
- Originals are copied read-only into `<audit>/originals/` and hashed into
  `file_checksums.sha256`; `scitrace verify <audit>` re-checks them.
- Downloaded files are untrusted input: nothing in a bundle is executed, only read.

## Building a bundle

From an open-access paper in Europe PMC (needs the PMCID, for example PMC11615295):

```
cd <repo-root> && uv run python scripts/fetch_europepmc.py PMC11615295 --out <dir>
uv run python scripts/fetch_europepmc.py PMC11615295 --list      # supplementary file names only
```

This writes `<dir>/PMC11615295/` with `manuscript.pdf`, `manuscript.xml` when Europe PMC
has the JATS, `source_data/`, `supplementary/` and a `bundle.yaml`. Papers without Source
Data give an audit with the DATA and RNG modules unassessable; say so before running.

From loose files the user already has:

```
python3 <skill>/scripts/make_bundle.py <out-dir> --manuscript paper.pdf \
    --data Source_Data.xlsx tables/*.csv --supp si.pdf figures/*.tif
```

`make_bundle.py` copies files into the layout above and writes a minimal `bundle.yaml`.
With `--pmcid` it delegates to `scripts/fetch_europepmc.py` instead.

## Where the three test papers live

The user's real bundles are under `~/temp/chore/SciTRACE/data/real/` (PMC11615295,
PMC11686150, PMC11526104) with audits under `~/temp/chore/SciTRACE/data/audit/`. Copies of
the bundles may also exist under `<repo-root>/data/real/`. Both locations are git-ignored.
