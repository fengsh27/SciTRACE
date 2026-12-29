"""Register an input bundle: validate layout, hash files, copy read-only, write manifest.

Bundle convention (confirmed 2026-12-28): one directory per manuscript containing
``manuscript.pdf`` (or ``manuscript.xml`` JATS, ``manuscript.docx``; several may coexist),
optional ``supplementary/`` and ``source_data/``. An optional ``bundle.yaml``
overrides file roles::

    manuscript: paper.pdf
    supplementary: [si.pdf, figures/FigS1.tif]
    source_data: [data/Source_Data.xlsx]
"""

from __future__ import annotations

import hashlib
import os
import platform
import shutil
import stat
import sys
from datetime import UTC, datetime
from pathlib import Path

import yaml

from scitrace import __version__
from scitrace.schemas.manifest import Coverage, FileEntry, FileKind, Manifest

PDF_EXT = {".pdf"}
MANUSCRIPT_EXT = {".pdf", ".xml", ".nxml", ".docx"}
IMAGE_EXT = {".tif", ".tiff", ".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp"}
WORKBOOK_EXT = {".xlsx", ".xlsm", ".xls"}
TABULAR_EXT = WORKBOOK_EXT | {".csv", ".tsv", ".txt"}
SKIP_NAMES = {".DS_Store", "Thumbs.db"}


class BundleLayoutError(ValueError):
    """The bundle directory does not match the convention and has no bundle.yaml override."""


def sha256_file(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def _rel(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def _load_overrides(bundle: Path) -> dict:
    cfg = bundle / "bundle.yaml"
    if not cfg.exists():
        return {}
    data = yaml.safe_load(cfg.read_text()) or {}
    if not isinstance(data, dict):
        raise BundleLayoutError("bundle.yaml must contain a mapping")
    return data


def _classify(path: Path, bundle: Path, overrides: dict) -> FileKind:
    rel = _rel(path, bundle)
    ext = path.suffix.lower()
    if rel == "bundle.yaml":
        return "bundle_config"
    declared = overrides.get("manuscript")
    declared_set = (
        set(declared) if isinstance(declared, list) else ({declared} if declared else set())
    )
    if rel in declared_set or (
        not declared_set and Path(rel).stem == "manuscript" and ext in MANUSCRIPT_EXT
    ):
        return "manuscript"
    if rel in set(overrides.get("source_data", [])) or rel.startswith("source_data/"):
        return "source_data" if ext in TABULAR_EXT else "other"
    if rel in set(overrides.get("supplementary", [])) or rel.startswith("supplementary/"):
        if ext in PDF_EXT:
            return "supplementary_pdf"
        if ext in IMAGE_EXT:
            return "supplementary_image"
        if ext in TABULAR_EXT:
            return "source_data"
        return "supplementary_other"
    return "other"


def _pdf_pages(path: Path) -> int | None:
    try:
        import pymupdf

        with pymupdf.open(path) as doc:
            return doc.page_count
    except Exception:  # noqa: BLE001 - a broken PDF is a note, not a crash
        return None


def _sheet_names(path: Path) -> list[str] | None:
    if path.suffix.lower() not in {".xlsx", ".xlsm"}:
        return None
    try:
        from openpyxl import load_workbook

        wb = load_workbook(path, read_only=True, data_only=True, keep_links=False)
        try:
            return list(wb.sheetnames)
        finally:
            wb.close()
    except Exception:  # noqa: BLE001
        return None


def _tool_versions() -> dict[str, str]:
    versions = {
        "scitrace": __version__,
        "python": sys.version.split()[0],
        "platform": platform.platform(),
    }
    for mod in ("pydantic", "openpyxl", "pandas", "numpy", "scipy", "pymupdf", "pdfplumber"):
        try:
            m = __import__(mod)
            versions[mod] = getattr(m, "__version__", "?")
        except Exception:  # noqa: BLE001
            pass
    return versions


def _make_read_only(path: Path) -> None:
    mode = stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH
    os.chmod(path, mode)


def register_bundle(
    bundle_dir: Path | str,
    audit_dir: Path | str,
    *,
    copy_originals: bool = True,
) -> Manifest:
    """Validate, hash and register a bundle. Writes manifest.json and file_checksums.sha256.

    Raises BundleLayoutError when no manuscript PDF can be identified.
    """
    bundle = Path(bundle_dir).resolve()
    audit = Path(audit_dir).resolve()
    if not bundle.is_dir():
        raise BundleLayoutError(f"bundle directory not found: {bundle}")
    overrides = _load_overrides(bundle)

    files: list[FileEntry] = []
    notes: list[str] = []
    coverage = Coverage()
    hashes: list[str] = []

    for path in sorted(p for p in bundle.rglob("*") if p.is_file()):
        if path.name in SKIP_NAMES or path.name.startswith("._"):
            continue
        kind = _classify(path, bundle, overrides)
        entry = FileEntry(
            path=_rel(path, bundle),
            sha256=sha256_file(path),
            bytes=path.stat().st_size,
            kind=kind,
        )
        if path.suffix.lower() in PDF_EXT:
            entry.pages = _pdf_pages(path)
            if entry.pages is None:
                entry.note = "PDF could not be opened"
                notes.append(f"{entry.path}: PDF could not be opened")
            else:
                coverage.pdf_pages += entry.pages
        if kind == "source_data":
            ext = path.suffix.lower()
            if ext in WORKBOOK_EXT:
                coverage.workbooks += 1
                entry.sheets = _sheet_names(path)
                if entry.sheets is not None:
                    coverage.sheets += len(entry.sheets)
                elif ext == ".xls":
                    entry.note = "legacy .xls: sheet listing deferred to tabular ingest"
                else:
                    entry.note = "workbook could not be opened"
                    notes.append(f"{entry.path}: workbook could not be opened")
            else:
                coverage.csv_files += 1
        if kind == "supplementary_image":
            coverage.images += 1
        coverage.files_by_kind[kind] = coverage.files_by_kind.get(kind, 0) + 1
        files.append(entry)
        hashes.append(entry.sha256)

    if not any(f.kind == "manuscript" for f in files):
        raise BundleLayoutError(
            f"no manuscript found in {bundle}: expected manuscript.pdf / .xml / .docx "
            "or a 'manuscript:' key in bundle.yaml"
        )
    if coverage.workbooks + coverage.csv_files == 0:
        notes.append("no source data files: DATA and RNG modules will report UNASSESSABLE")
    if coverage.images == 0:
        notes.append("no supplementary image files: IMG module relies on images embedded in PDFs")

    bundle_id = hashlib.sha256("".join(hashes).encode()).hexdigest()[:16]
    manifest = Manifest(
        bundle_id=bundle_id,
        bundle_path=str(bundle),
        created_at=datetime.now(UTC),
        files=files,
        tool_versions=_tool_versions(),
        coverage=coverage,
        notes=notes,
    )

    audit.mkdir(parents=True, exist_ok=True)
    if copy_originals:
        originals = audit / "originals"
        for entry in files:
            dst = originals / entry.path
            dst.parent.mkdir(parents=True, exist_ok=True)
            if dst.exists():
                os.chmod(dst, stat.S_IRUSR | stat.S_IWUSR)
            shutil.copy2(bundle / entry.path, dst)
            _make_read_only(dst)
    (audit / "manifest.json").write_text(manifest.model_dump_json(indent=2))
    (audit / "file_checksums.sha256").write_text("".join(f"{f.sha256}  {f.path}\n" for f in files))
    return manifest


def verify_checksums(audit_dir: Path | str) -> list[str]:
    """Re-hash the read-only originals against file_checksums.sha256. Returns mismatches."""
    audit = Path(audit_dir)
    mismatches: list[str] = []
    for line in (audit / "file_checksums.sha256").read_text().splitlines():
        digest, rel = line.split("  ", 1)
        path = audit / "originals" / rel
        if not path.exists() or sha256_file(path) != digest:
            mismatches.append(rel)
    return mismatches
