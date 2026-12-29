"""Build a synthetic bundle: workbooks of group data plus a short fake manuscript PDF."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from openpyxl import Workbook


@dataclass
class SheetSpec:
    name: str
    n_rows: int
    groups: list[str]
    means: list[float]
    sd: float
    decimals: int
    formula_total: bool = False


@dataclass
class BundleSpec:
    seed: int
    workbooks: dict[str, list[SheetSpec]] = field(default_factory=dict)


def random_spec(seed: int, n_workbooks: int = 3, sheets_per_wb: int = 5) -> BundleSpec:
    rng = np.random.default_rng(seed)
    spec = BundleSpec(seed=seed)
    fig = 1
    for w in range(n_workbooks):
        sheets: list[SheetSpec] = []
        for _ in range(sheets_per_wb):
            n_groups = int(rng.integers(2, 5))
            sheets.append(
                SheetSpec(
                    name=f"Fig{fig}",
                    n_rows=int(rng.integers(12, 40)),
                    groups=[f"group_{chr(65 + g)}" for g in range(n_groups)],
                    means=[float(rng.uniform(5, 50)) for _ in range(n_groups)],
                    sd=float(rng.uniform(1, 6)),
                    decimals=int(rng.integers(2, 4)),
                    formula_total=bool(rng.random() < 0.3),
                )
            )
            fig += 1
        spec.workbooks[f"Source_Data_{w + 1}.xlsx"] = sheets
    return spec


def write_bundle(spec: BundleSpec, out_dir: Path | str) -> Path:
    bundle = Path(out_dir)
    (bundle / "source_data").mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(spec.seed)
    captions: list[str] = []
    for fname, sheets in spec.workbooks.items():
        wb = Workbook()
        wb.remove(wb.active)
        for sh in sheets:
            ws = wb.create_sheet(sh.name)
            header = ["sample", *sh.groups]
            if sh.formula_total:
                header.append("total")
            ws.append(header)
            for i in range(sh.n_rows):
                row: list[object] = [f"{sh.name}_S{i + 1:02d}"]
                for mu in sh.means:
                    row.append(round(float(rng.normal(mu, sh.sd)), sh.decimals))
                if sh.formula_total:
                    cols = "".join(chr(66 + k) for k in range(len(sh.groups)))
                    row.append("=" + "+".join(f"{c}{i + 2}" for c in cols))
                ws.append(row)
            captions.append(
                f"Figure {sh.name[3:]}. Measurements for {', '.join(sh.groups)} "
                f"(n = {sh.n_rows} per group). "
                f"Source data in {fname}, sheet {sh.name}."
            )
        wb.save(bundle / "source_data" / fname)
    from scitrace.bench.figures import write_figures
    from scitrace.bench.references import pick_references, write_manuscript

    references = pick_references(np.random.default_rng(spec.seed + 7))
    write_manuscript(bundle / "manuscript.pdf", captions, references)
    write_figures(bundle, spec.seed)
    (bundle / "bundle_spec.json").write_text(
        json.dumps(
            {
                "seed": spec.seed,
                "workbooks": {k: [s.__dict__ for s in v] for k, v in spec.workbooks.items()},
                "captions": captions,
                "references": references,
            },
            indent=2,
        )
    )
    return bundle
