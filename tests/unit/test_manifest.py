from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from scitrace.ingest.manifest import (
    BundleLayoutError,
    register_bundle,
    sha256_file,
    verify_checksums,
)
from scitrace.schemas.manifest import Manifest


def test_register_bundle_writes_manifest_and_checksums(tiny_bundle: Path, tmp_path: Path) -> None:
    audit = tmp_path / "audit"
    manifest = register_bundle(tiny_bundle, audit)

    assert (audit / "manifest.json").exists()
    assert (audit / "file_checksums.sha256").exists()
    reloaded = Manifest.model_validate_json((audit / "manifest.json").read_text())
    assert reloaded.bundle_id == manifest.bundle_id
    assert len(manifest.bundle_id) == 16

    kinds = {f.path: f.kind for f in manifest.files}
    assert kinds["manuscript.pdf"] == "manuscript"
    assert kinds["supplementary/SI.pdf"] == "supplementary_pdf"
    assert kinds["supplementary/FigS1.png"] == "supplementary_image"
    assert kinds["source_data/Source_Data_Fig1.xlsx"] == "source_data"
    assert kinds["source_data/Fig2.csv"] == "source_data"
    assert ".DS_Store" not in kinds

    cov = manifest.coverage
    assert cov.pdf_pages == 4
    assert cov.workbooks == 1
    assert cov.sheets == 2
    assert cov.csv_files == 1
    assert cov.images == 1
    wb = next(f for f in manifest.files if f.path.endswith(".xlsx"))
    assert wb.sheets == ["Fig1a", "Fig1b"]
    assert manifest.tool_versions["scitrace"]


def test_originals_are_read_only_and_checksums_verify(tiny_bundle: Path, tmp_path: Path) -> None:
    audit = tmp_path / "audit"
    register_bundle(tiny_bundle, audit)
    copy = audit / "originals" / "manuscript.pdf"
    assert copy.exists()
    assert not (copy.stat().st_mode & stat.S_IWUSR)
    assert sha256_file(copy) == sha256_file(tiny_bundle / "manuscript.pdf")
    assert verify_checksums(audit) == []

    os.chmod(copy, stat.S_IRUSR | stat.S_IWUSR)
    copy.write_bytes(b"tampered")
    assert verify_checksums(audit) == ["manuscript.pdf"]


def test_checksum_file_format(tiny_bundle: Path, tmp_path: Path) -> None:
    audit = tmp_path / "audit"
    register_bundle(tiny_bundle, audit, copy_originals=False)
    lines = (audit / "file_checksums.sha256").read_text().splitlines()
    assert all(len(line.split("  ", 1)[0]) == 64 for line in lines)
    assert not (audit / "originals").exists()


def test_missing_manuscript_raises(tmp_path: Path) -> None:
    bundle = tmp_path / "b"
    (bundle / "source_data").mkdir(parents=True)
    (bundle / "source_data" / "x.csv").write_text("a\n1\n")
    with pytest.raises(BundleLayoutError):
        register_bundle(bundle, tmp_path / "audit")


def test_bundle_yaml_overrides_roles(tmp_path: Path) -> None:
    from tests.conftest import make_pdf

    bundle = tmp_path / "b"
    (bundle / "data").mkdir(parents=True)
    make_pdf(bundle / "paper.pdf")
    (bundle / "data" / "d.csv").write_text("a\n1\n")
    (bundle / "bundle.yaml").write_text("manuscript: paper.pdf\nsource_data: [data/d.csv]\n")
    manifest = register_bundle(bundle, tmp_path / "audit", copy_originals=False)
    kinds = {f.path: f.kind for f in manifest.files}
    assert kinds["paper.pdf"] == "manuscript"
    assert kinds["data/d.csv"] == "source_data"
    assert kinds["bundle.yaml"] == "bundle_config"


def test_no_source_data_is_a_note_not_an_error(tmp_path: Path) -> None:
    from tests.conftest import make_pdf

    bundle = tmp_path / "b"
    bundle.mkdir()
    make_pdf(bundle / "manuscript.pdf")
    manifest = register_bundle(bundle, tmp_path / "audit", copy_originals=False)
    assert any("no source data" in n for n in manifest.notes)
    data = json.loads((tmp_path / "audit" / "manifest.json").read_text())
    assert data["coverage"]["workbooks"] == 0
