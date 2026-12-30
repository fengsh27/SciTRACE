#!/usr/bin/env python3
"""Lay out a SciTRACE bundle directory.

From loose files:
    python3 make_bundle.py <out-dir> --manuscript paper.pdf [--xml paper.xml] [--docx paper.docx]
                           [--data Source_Data.xlsx tables/*.csv] [--supp si.pdf figures/*.tif]
                           [--title "..."] [--doi 10.1038/...] [--journal "..."]

From an open-access paper in Europe PMC (delegates to <repo>/scripts/fetch_europepmc.py):
    python3 make_bundle.py <out-dir> --pmcid PMC11615295 [--repo ~/projects/github/SciTRACE]

Files are copied, never executed. The resulting layout is what `scitrace run` expects:
manuscript.pdf / .xml / .docx, source_data/, supplementary/, bundle.yaml.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

TABULAR = {".xlsx", ".xls", ".xlsm", ".csv", ".tsv"}


def copy_into(src: Path, dest_dir: Path) -> str:
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / src.name
    if dest.exists():
        stem, suf = src.stem, src.suffix
        n = 2
        while (dest_dir / f"{stem}_{n}{suf}").exists():
            n += 1
        dest = dest_dir / f"{stem}_{n}{suf}"
    shutil.copy2(src, dest)
    return dest.name


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("out", type=Path, help="bundle directory to create")
    ap.add_argument("--pmcid", help="fetch this open-access paper from Europe PMC instead")
    ap.add_argument(
        "--repo",
        type=Path,
        default=Path(os.environ.get("SCITRACE_HOME", "~/projects/github/SciTRACE")).expanduser(),
    )
    ap.add_argument("--manuscript", type=Path, help="PDF manuscript")
    ap.add_argument("--xml", type=Path, help="JATS XML manuscript")
    ap.add_argument("--docx", type=Path, help="DOCX manuscript")
    ap.add_argument(
        "--data", type=Path, nargs="*", default=[], help="source data files (xlsx, csv, tsv)"
    )
    ap.add_argument(
        "--supp", type=Path, nargs="*", default=[], help="supplementary PDFs and images"
    )
    ap.add_argument("--title")
    ap.add_argument("--doi")
    ap.add_argument("--journal")
    a = ap.parse_args()

    if a.pmcid:
        script = a.repo / "scripts" / "fetch_europepmc.py"
        if not script.exists():
            print(f"fetch script not found: {script}; pass --repo", file=sys.stderr)
            return 1
        a.out.mkdir(parents=True, exist_ok=True)
        cmd = ["uv", "run", "python", str(script), a.pmcid, "--out", str(a.out.resolve())]
        print("+", " ".join(cmd))
        r = subprocess.run(cmd, cwd=a.repo)
        if r.returncode == 0:
            print(f"bundle: {a.out.resolve() / a.pmcid}")
        return r.returncode

    if not (a.manuscript or a.xml or a.docx):
        print("need --manuscript, --xml or --docx (or --pmcid)", file=sys.stderr)
        return 1
    out = a.out
    out.mkdir(parents=True, exist_ok=True)
    files: dict[str, list[str]] = {"source_data": [], "supplementary": []}
    for src, name in (
        (a.manuscript, "manuscript.pdf"),
        (a.xml, "manuscript.xml"),
        (a.docx, "manuscript.docx"),
    ):
        if src:
            if not src.exists():
                print(f"missing: {src}", file=sys.stderr)
                return 1
            shutil.copy2(src, out / name)
            print(f"  {name}  <- {src}")
    for src in a.data:
        if src.suffix.lower() not in TABULAR:
            print(f"  skipped (not tabular): {src}")
            continue
        files["source_data"].append(copy_into(src, out / "source_data"))
    for src in a.supp:
        files["supplementary"].append(copy_into(src, out / "supplementary"))
    lines = []
    if a.title:
        lines.append(f"title: {a.title!r}")
    if a.doi:
        lines.append(f"doi: {a.doi}")
    if a.journal:
        lines.append(f"journal: {a.journal!r}")
    for key in ("source_data", "supplementary"):
        if files[key]:
            lines.append(f"{key}:")
            lines += [f"  - {key}/{n}" for n in files[key]]
    (out / "bundle.yaml").write_text("\n".join(lines) + "\n")
    print(
        f"bundle: {out.resolve()}  (source_data {len(files['source_data'])}, supplementary {len(files['supplementary'])})"
    )
    if not files["source_data"]:
        print("note: no source data; the DATA and RNG modules will report unassessable")
    return 0


if __name__ == "__main__":
    sys.exit(main())
