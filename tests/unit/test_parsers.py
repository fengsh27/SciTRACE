"""Manuscript parsers on synthetic PDF, JATS XML and DOCX inputs with known content."""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest

from scitrace.ingest import text as T
from scitrace.ingest.docx import parse_docx
from scitrace.ingest.jats import parse_jats
from scitrace.ingest.manuscript import parse_bundle_manuscript, parse_manuscript
from scitrace.ingest.pdf import parse_pdf

REFS = [
    "Smith, J. & Doe, A. A first study of things. J. Test. Sci. 12, 100–110 (2020).",
    "Brown, K. L. et al. Second study with a longer title. Nature Testing 5, 1–9 (2019).",
    "Lee, M. Third. Another J. 3, 7–8 (2018). https://doi.org/10.1000/xyz123",
]


def _png(path: Path, w: int = 220, h: int = 180) -> Path:
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, w, h), False)
    pix.clear_with(90)
    pix.save(path)
    return path


def make_pdf(path: Path, img: Path) -> None:
    doc = pymupdf.open()
    page = doc.new_page()
    y = 60
    page.insert_text((60, y), "A synthetic manuscript about things", fontsize=18, fontname="hebo")
    y += 40
    page.insert_text((60, y), "Abstract", fontsize=12, fontname="hebo")
    y += 18
    page.insert_text((60, y), "We studied things [1]. Results were striking [2,3].", fontsize=9)
    y += 30
    page.insert_text((60, y), "Results", fontsize=12, fontname="hebo")
    y += 18
    page.insert_text(
        (60, y), "Things increased twofold (Fig. 1a). Earlier work agrees [1-3].", fontsize=9
    )
    y += 20
    page.insert_image(pymupdf.Rect(60, y, 280, y + 180), filename=str(img))
    y += 190
    page.insert_text(
        (60, y),
        "Fig. 1 | Things over time. a Mean values per group with error bars. b Individual data points.",
        fontsize=8,
    )
    page = doc.new_page()
    y = 60
    page.insert_text((60, y), "Methods", fontsize=12, fontname="hebo")
    y += 18
    page.insert_text((60, y), "Things were measured as described [2].", fontsize=9)
    y += 30
    page.insert_text((60, y), "References", fontsize=12, fontname="hebo")
    for i, r in enumerate(REFS, start=1):
        y += 16
        page.insert_text((60, y), f"{i}. {r}", fontsize=8)
    doc.save(path)
    doc.close()


JATS = """<?xml version="1.0"?>
<article xmlns:xlink="http://www.w3.org/1999/xlink">
<front><article-meta><title-group><article-title>A synthetic article</article-title></title-group>
<abstract><p>We studied things<xref ref-type="bibr" rid="CR1">1</xref>.</p></abstract></article-meta></front>
<body>
<sec><title>Results</title><p>Things increased (Fig. <xref ref-type="fig" rid="Fig1">1a</xref>). Earlier work agrees
<xref ref-type="bibr" rid="CR1">1</xref>–<xref ref-type="bibr" rid="CR3">3</xref>.</p>
<fig id="Fig1"><label>Fig. 1</label><caption><title>Things over time.</title><p><bold>a</bold> Mean values. <bold>b</bold> Points.</p></caption>
<graphic xlink:href="synthetic_Fig1_HTML"/></fig>
<sec><title>Subsection</title><p>Nested text citing<xref ref-type="bibr" rid="CR2">2</xref>.</p></sec></sec>
<sec sec-type="methods"><title>Methods</title><p>Measured as described<xref ref-type="bibr" rid="CR2">2</xref>.</p></sec>
</body>
<back><ref-list><title>References</title>
<ref id="CR1"><label>1.</label><element-citation publication-type="journal"><person-group person-group-type="author"><name><surname>Smith</surname><given-names>J</given-names></name><name><surname>Doe</surname><given-names>A</given-names></name></person-group><article-title>A first study of things</article-title><source>J. Test. Sci.</source><year>2020</year><volume>12</volume><fpage>100</fpage><lpage>110</lpage><pub-id pub-id-type="doi">10.1000/abc</pub-id></element-citation></ref>
<ref id="CR2"><label>2.</label><mixed-citation>Brown, K. L. et al. Second study. Nature Testing 5, 1–9 (2019).</mixed-citation></ref>
<ref id="CR3"><label>3.</label><element-citation><person-group><name><surname>Lee</surname><given-names>M</given-names></name></person-group><article-title>Third</article-title><source>Another J.</source><year>2018</year></element-citation></ref>
</ref-list></back></article>
"""


def test_text_helpers() -> None:
    assert T.fig_id_from_label("Supplementary Fig. 3") == "FigS3"
    assert T.fig_id_from_label("Fig. 10") == "Fig10"
    assert T.fig_id_from_label("Table 2") == "Table2"
    assert T.panel_labels("Things. a Mean values. b, c Points. (d) more") == ["a", "b", "c", "d"]
    assert T.panel_labels("Things. a Mean. c Points.") == ["a"]
    assert T.expand_numbers("14–17, 20") == [14, 15, 16, 17, 20]
    assert T.normalize_markers("⟦14⟧–⟦17⟧ and ⟦1⟧,⟦3⟧") == "⟦14–17⟧ and ⟦1,3⟧"
    p = T.parse_reference_string(REFS[0])
    assert p and p.year == 2020 and p.journal == "J. Test. Sci." and p.volume == "12"
    assert p.authors[0].startswith("Smith")


def test_pdf_parser(tmp_path: Path) -> None:
    img = _png(tmp_path / "fig.png")
    pdf = tmp_path / "manuscript.pdf"
    make_pdf(pdf, img)
    doc = parse_pdf(pdf, tmp_path / "parsed")
    ids = [s.id for s in doc.sections]
    assert ids[:4] == ["front_matter", "abstract", "results", "methods"] and "references" in ids
    assert [c.fig_id for c in doc.captions] == ["Fig1"]
    assert doc.captions[0].panel_labels == ["a", "b"]
    assert len(doc.images) == 1 and doc.images[0].fig_id == "Fig1" and doc.images[0].page == 1
    assert Path(doc.images[0].path).exists()
    assert [r.index for r in doc.references] == [1, 2, 3]
    assert doc.references[2].doi == "10.1000/xyz123"
    assert all(r.parsed and r.parsed.year for r in doc.references)
    cited = {i for c in doc.citations for i in c.ref_indices}
    assert cited == {1, 2, 3}
    assert any(c.ref_indices == [1, 2, 3] for c in doc.citations)  # the [1-3] range
    assert (tmp_path / "parsed").exists()


def test_jats_parser(tmp_path: Path) -> None:
    media = tmp_path / "supplementary"
    media.mkdir()
    _png(media / "synthetic_Fig1_HTML.jpg")
    xml = tmp_path / "manuscript.xml"
    xml.write_text(JATS)
    doc = parse_jats(xml, tmp_path / "parsed", [media])
    assert doc.format == "jats"
    ids = [s.id for s in doc.sections]
    assert ids[:3] == ["front_matter", "abstract", "results"] and "methods" in ids
    assert "Subsection." in next(s.text for s in doc.sections if s.id == "results")
    assert doc.captions[0].fig_id == "Fig1" and doc.captions[0].panel_labels == ["a", "b"]
    assert doc.images[0].fig_id == "Fig1" and doc.images[0].width == 220
    assert [r.index for r in doc.references] == [1, 2, 3]
    assert doc.references[0].doi == "10.1000/abc"
    assert doc.references[0].parsed.authors == ["Smith, J", "Doe, A"]
    assert doc.references[1].parsed and doc.references[1].parsed.year == 2019
    by_sec: dict[str, set[int]] = {}
    for c in doc.citations:
        by_sec.setdefault(c.section_id, set()).update(c.ref_indices)
    assert by_sec["abstract"] == {1}
    assert by_sec["results"] == {1, 2, 3}  # the 1–3 range is expanded; nested text included
    assert by_sec["methods"] == {2}


def test_docx_parser(tmp_path: Path) -> None:
    from docx import Document as DocxDocument

    img = _png(tmp_path / "fig.png")
    d = DocxDocument()
    d.add_heading("A synthetic manuscript", level=0)
    d.add_heading("Abstract", level=1)
    para = d.add_paragraph("We studied things")
    run = para.add_run("1")
    run.font.superscript = True
    para.add_run(". Results were striking [2,3].")
    d.add_heading("Results", level=1)
    d.add_paragraph("Things increased twofold (Fig. 1a).")
    d.add_picture(str(img))
    d.add_paragraph("Figure 1. Things over time. a Mean values per group. b Individual points.")
    d.add_heading("References", level=1)
    for i, r in enumerate(REFS, start=1):
        d.add_paragraph(f"{i}. {r}")
    path = tmp_path / "manuscript.docx"
    d.save(str(path))
    doc = parse_docx(path, tmp_path / "parsed")
    assert doc.format == "docx"
    ids = [s.id for s in doc.sections]
    assert "abstract" in ids and "results" in ids and "references" in ids
    assert doc.captions[0].fig_id == "Fig1" and doc.captions[0].panel_labels == ["a", "b"]
    assert len(doc.images) == 1 and doc.images[0].fig_id == "Fig1" and doc.images[0].width == 220
    assert [r.index for r in doc.references] == [1, 2, 3]
    cited = {i for c in doc.citations for i in c.ref_indices}
    assert cited == {1, 2, 3}


def test_dispatcher_prefers_xml_and_takes_pdf_images(tmp_path: Path) -> None:
    from scitrace.ingest.manifest import register_bundle

    bundle = tmp_path / "bundle"
    (bundle / "source_data").mkdir(parents=True)
    img = _png(tmp_path / "fig.png")
    make_pdf(bundle / "manuscript.pdf", img)
    (bundle / "manuscript.xml").write_text(JATS)
    manifest = register_bundle(bundle, tmp_path / "audit", copy_originals=False)
    assert sorted(f.path for f in manifest.by_kind("manuscript")) == [
        "manuscript.pdf",
        "manuscript.xml",
    ]
    doc = parse_bundle_manuscript(tmp_path / "audit", manifest)
    assert doc.format == "jats"
    assert doc.images and doc.images[0].path.endswith(".png")  # from the PDF
    assert doc.secondary_sources and doc.secondary_sources[0].endswith("manuscript.pdf")
    assert (tmp_path / "audit" / "parsed" / "document.json").exists()
    pdf_doc = parse_bundle_manuscript(tmp_path / "audit", manifest, prefer="pdf")
    assert pdf_doc.format == "pdf"
    with pytest.raises(ValueError):
        parse_manuscript(tmp_path / "x.txt", tmp_path / "p")
