"""Citation identity: matching arithmetic, resolution decisions on a fixed registry, and the
HTTP route parsers against canned responses. No network."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from scitrace.bench.references import registry_routes
from scitrace.config import load_settings
from scitrace.engines import citations as cit
from scitrace.engines.citation_runner import _Ids, citation_findings
from scitrace.engines.scholarly import (
    CrossrefRoute,
    EuropePmcRoute,
    Http,
    OpenAlexRoute,
    PubMedRoute,
    RouteError,
    normalize_doi,
)
from scitrace.ingest.text import parse_reference_string, split_numbered_references
from scitrace.schemas.document import ParsedRef, Reference

CFG = load_settings(environ={}).citations


def ref(index: int, raw: str) -> Reference:
    from scitrace.ingest.text import DOI_RE, first

    return Reference(
        index=index, raw=raw, parsed=parse_reference_string(raw), doi=first(DOI_RE, raw)
    )


NUMPY = (
    "Harris, C. R. et al. Array programming with NumPy. Nature 585, 357-362 (2020). "
    "https://doi.org/10.1038/s41586-020-2649-2"
)
DESEQ = (
    "Love, M. I., Huber, W. & Anders, S. Moderated estimation of fold change and dispersion "
    "for RNA-seq data with DESeq2. Genome Biol 15, 550 (2014)."
)


# -- arithmetic ------------------------------------------------------------------------


def test_title_similarity_and_guards() -> None:
    assert (
        cit.title_similarity("Array programming with NumPy", "Array Programming with NumPy") == 1.0
    )
    assert cit.title_similarity("Array programming with NumPy", "Deep learning") < 0.3
    # a two-word fragment must not score as 'contained' in a long title
    assert cit.title_similarity("Ong, S", "Mercadillo solidario ONG,s. Centro Social") < 0.6
    # truncated title: prefix rule needs four words or more
    full = "Moderated estimation of fold change and dispersion for RNA-seq data with DESeq2"
    assert cit.title_similarity("Moderated estimation of fold change", full) == 1.0


def test_surnames_and_journals() -> None:
    assert cit.surname("Harris, C. R.") == "harris"
    assert cit.surname("van der Walt, S. J.") == "van der walt"
    assert cit.surname("Harris CR") == "harris"
    assert cit.surnames_match("van der walt", "walt") is True
    assert cit.surnames_match("harris", "smith") is False
    assert cit.journal_match("Nat. Methods", ["Nature Methods", "Nat Methods"]) is True
    assert cit.journal_match("Genome Biol", ["Genome Biology"]) is True
    assert cit.journal_match("Nature", ["Science"]) is False
    assert cit.journal_match(None, ["Science"]) is None


def test_score_match_components() -> None:
    parsed = ParsedRef(
        authors=["Harris, C. R."],
        year=2018,
        title="Array programming with NumPy",
        journal="Nature",
        volume="585",
        pages="357-362",
    )
    rec = registry_routes()[0].by_doi("10.1038/s41586-020-2649-2")
    ms = cit.score_match(parsed, rec, 1)
    assert ms.title == 1.0 and ms.author is True and ms.year is False and ms.year_diff == 2
    assert ms.mismatches == ["year"] and ms.score >= 0.85
    parsed.year = 2021  # online-first versus print: within tolerance
    assert cit.score_match(parsed, rec, 1).mismatches == []


def test_normalize_doi_keeps_balanced_brackets() -> None:
    assert (
        normalize_doi("https://doi.org/10.1016/S0140-6736(97)11096-0.")
        == "10.1016/s0140-6736(97)11096-0"
    )
    assert normalize_doi("doi:10.1038/NMETH.2019,") == "10.1038/nmeth.2019"


# -- resolution against the registry ----------------------------------------------------


def test_resolution_statuses() -> None:
    routes = registry_routes()
    ok = cit.resolve_reference(ref(1, NUMPY), routes, CFG)
    assert ok.status == "resolved" and ok.work["doi"] == "10.1038/s41586-020-2649-2"
    assert len(ok.routes_agreeing) == 4

    no_doi = cit.resolve_reference(ref(2, DESEQ), routes, CFG)
    assert no_doi.status == "resolved" and no_doi.work["pmid"] == "25516281"

    wrong_year = cit.resolve_reference(ref(3, DESEQ.replace("(2014)", "(2011)")), routes, CFG)
    assert wrong_year.status == "mismatch" and wrong_year.mismatches == ["year"]

    swapped = cit.resolve_reference(
        ref(
            4,
            DESEQ.replace(
                "Love, M. I., Huber, W. & Anders, S.", "Anders, S., Huber, W. & Love, M. I."
            ),
        ),
        routes,
        CFG,
    )
    assert swapped.status == "mismatch" and swapped.mismatches == ["first_author"]

    wrong_doi = cit.resolve_reference(
        ref(5, NUMPY.replace("10.1038/s41586-020-2649-2", "10.1038/nature14539")), routes, CFG
    )
    assert wrong_doi.status == "doi_mismatch" and wrong_doi.doi_problem == "different_work"
    assert wrong_doi.doi_work["title"] == "Deep learning"
    assert wrong_doi.work["doi"] == "10.1038/s41586-020-2649-2"

    dead_doi = cit.resolve_reference(
        ref(6, NUMPY.replace("10.1038/s41586-020-2649-2", "10.9999/not.a.doi")), routes, CFG
    )
    assert dead_doi.status == "doi_mismatch" and dead_doi.doi_problem == "not_resolving"

    fake = cit.resolve_reference(
        ref(
            7,
            "Okonkwo, T. R., Lindqvist, M. & Baradaran, S. Circadian modulation of hepatic lipid "
            "droplet turnover in zebrafish larvae. Nat. Commun. 9, 1021-1030 (2018).",
        ),
        routes,
        CFG,
    )
    assert fake.status == "not_found" and fake.work is None

    retracted = cit.resolve_reference(
        ref(
            8,
            "Wakefield, A. J. et al. Ileal-lymphoid-nodular hyperplasia, non-specific colitis, and "
            "pervasive developmental disorder in children. Lancet 351, 637-641 (1998).",
        ),
        routes,
        CFG,
    )
    assert retracted.status == "resolved" and retracted.retracted is True

    unparsed = cit.resolve_reference(Reference(index=9, raw="???", parsed=None), routes, CFG)
    assert unparsed.status == "unparsed"


def test_raw_containment_rescues_a_bad_author_split() -> None:
    raw = "Harris, C. R., Millman, K. J. Array programming with NumPy. Nature 585, 357-362 (2020)."
    bad = Reference(
        index=1, raw=raw, parsed=ParsedRef(title="Harris, C. R., Millman, K", year=2020)
    )
    res = cit.resolve_reference(bad, registry_routes(), CFG)
    assert res.status in ("resolved", "mismatch") and res.work["doi"] == "10.1038/s41586-020-2649-2"


def test_findings_grading() -> None:
    routes = registry_routes()
    refs = [
        ref(1, NUMPY),
        ref(2, DESEQ.replace("(2014)", "(2011)")),
        ref(
            3,
            "Okonkwo, T. R. & Varga, L. Oscillatory calcium signatures predict regenerative outcome "
            "in axolotl limb buds. J. Cell Biol. 12, 100-110 (2019).",
        ),
        ref(
            4,
            "Wakefield, A. J. et al. Ileal-lymphoid-nodular hyperplasia, non-specific colitis, and "
            "pervasive developmental disorder in children. Lancet 351, 637-641 (1998).",
        ),
    ]
    out = cit.run_citations(refs, routes, CFG)
    findings = citation_findings(out, "res-1", _Ids("CIT"), "manuscript.pdf")
    by_det = {f.detector: f for f in findings}
    assert by_det["reference_mismatch"].status == "discrepancy"
    assert by_det["reference_mismatch"].severity == "minor"
    assert by_det["reference_not_found"].code == "C5"
    assert by_det["reference_not_found"].confidence == "high"
    assert by_det["retraction_status"].severity == "major"
    assert by_det["reference_identity"].status == "consistent"
    assert "3 of 4 references" in by_det["reference_identity"].title
    for f in findings:
        for q in f.quantitative_evidence:
            assert all(isinstance(v, int | float | str) or v is None for v in q.values.values())


def test_splitter_ignores_numbers_inside_titles() -> None:
    t = (
        "1. Langmead, B. & Salzberg, S. L. Fast gapped-read alignment with Bowtie 2. Nat Methods 9, "
        "357-359 (2012). https://doi.org/10.1038/nmeth.1923 2. Love, M. I., Huber, W. & Anders, S. "
        "Moderated estimation of fold change and dispersion for RNA-seq data with DESeq2. Genome Biol "
        "15, 550 (2014). 3. Ong, S. E. The expanding field of SILAC. Anal. Bioanal. Chem. 404, "
        "967-976 (2012)."
    )
    refs = split_numbered_references(t)
    assert [r.index for r in refs] == [1, 2, 3]
    assert refs[0].parsed.title == "Fast gapped-read alignment with Bowtie 2"
    assert refs[2].parsed.authors == ["Ong, S. E."]
    assert refs[2].parsed.title == "The expanding field of SILAC"


# -- HTTP routes against canned responses --------------------------------------------------

CROSSREF_ITEM = {
    "DOI": "10.1038/s41586-020-2649-2",
    "title": ["Array programming with <i>NumPy</i>"],
    "author": [
        {"family": "Harris", "given": "Charles R."},
        {"family": "Millman", "given": "K. Jarrod"},
    ],
    "published-print": {"date-parts": [[2020, 9, 17]]},
    "container-title": ["Nature"],
    "short-container-title": ["Nature"],
    "volume": "585",
    "page": "357-362",
    "abstract": "<jats:p>Array programming provides...</jats:p>",
}
OPENALEX_WORK = {
    "id": "https://openalex.org/W3094087640",
    "doi": "https://doi.org/10.1038/s41586-020-2649-2",
    "title": "Array programming with NumPy",
    "publication_year": 2020,
    "authorships": [
        {"author": {"display_name": "Charles R. Harris"}},
        {"author": {"display_name": "Stéfan J. van der Walt"}},
    ],
    "primary_location": {"source": {"display_name": "Nature"}},
    "biblio": {"volume": "585", "first_page": "357", "last_page": "362"},
    "ids": {"pmid": "https://pubmed.ncbi.nlm.nih.gov/32939066"},
    "is_retracted": False,
    "open_access": {
        "is_oa": True,
        "oa_url": "https://www.nature.com/articles/s41586-020-2649-2.pdf",
    },
    "abstract_inverted_index": {"Array": [0], "programming": [1], "provides": [2]},
}
PUBMED_SUMMARY = {
    "result": {
        "uids": ["9500320"],
        "9500320": {
            "uid": "9500320",
            "title": "Ileal-lymphoid-nodular hyperplasia, non-specific colitis, and pervasive developmental disorder in children.",
            "pubtype": ["Journal Article", "Retracted Publication"],
            "source": "Lancet",
            "fulljournalname": "Lancet (London, England)",
            "pubdate": "1998 Feb 28",
            "volume": "351",
            "pages": "637-41",
            "authors": [{"name": "Wakefield AJ"}, {"name": "Murch SH"}],
            "articleids": [
                {"idtype": "pubmed", "value": "9500320"},
                {"idtype": "doi", "value": "10.1016/s0140-6736(97)11096-0"},
            ],
            "references": [
                {"reftype": "Retraction in", "pmid": 20137807},
                {"reftype": "Comment in", "pmid": 1},
            ],
        },
    }
}
EPMC_RESULT = {
    "resultList": {
        "result": [
            {
                "source": "MED",
                "id": "9500320",
                "pmid": "9500320",
                "doi": "10.1016/s0140-6736(97)11096-0",
                "title": "Ileal-lymphoid-nodular hyperplasia, non-specific colitis, and pervasive developmental disorder in children.",
                "pubYear": "1998",
                "pageInfo": "637-41",
                "authorList": {"author": [{"lastName": "Wakefield"}, {"lastName": "Murch"}]},
                "journalInfo": {
                    "volume": "351",
                    "journal": {
                        "title": "Lancet (London, England)",
                        "medlineAbbreviation": "Lancet",
                    },
                },
                "isOpenAccess": "N",
                "commentCorrectionList": {
                    "commentCorrection": [{"type": "Retraction in", "id": "20137807"}]
                },
                "abstractText": "We investigated...",
            }
        ]
    }
}


def _transport(log: list[str]):
    def handler(request: httpx.Request) -> httpx.Response:
        log.append(str(request.url))
        host, path = request.url.host, request.url.path
        q = dict(request.url.params)
        if host == "api.crossref.org":
            if path.startswith("/works/10.1038"):
                return httpx.Response(200, json={"message": CROSSREF_ITEM})
            if path.startswith("/works/"):
                return httpx.Response(404, json={})
            if "filter" in q:
                return httpx.Response(
                    200,
                    json={
                        "message": {
                            "items": [
                                {
                                    "DOI": "10.1016/s0140-6736(10)60175-4",
                                    "update-to": [
                                        {
                                            "DOI": "10.1016/S0140-6736(97)11096-0",
                                            "type": "retraction",
                                            "source": "retraction-watch",
                                            "updated": {"date-time": "2010-02-06T00:00:00Z"},
                                        }
                                    ],
                                }
                            ]
                        }
                    },
                )
            return httpx.Response(200, json={"message": {"items": [CROSSREF_ITEM]}})
        if host == "api.openalex.org":
            return httpx.Response(200, json=OPENALEX_WORK)
        if host == "eutils.ncbi.nlm.nih.gov":
            assert "api_key" not in str(request.url) or "secret" in q.get("api_key", "secret")
            if "esearch" in path:
                return httpx.Response(200, json={"esearchresult": {"idlist": ["9500320"]}})
            return httpx.Response(200, json=PUBMED_SUMMARY)
        if host == "www.ebi.ac.uk":
            return httpx.Response(200, json=EPMC_RESULT)
        return httpx.Response(500)

    return httpx.MockTransport(handler)


def test_http_routes_parse_canned_responses(tmp_path: Path) -> None:
    log: list[str] = []
    http = Http(tmp_path / "cache", {}, transport=_transport(log))
    cr = CrossrefRoute(http, mailto="x@example.org").by_doi("10.1038/s41586-020-2649-2")
    assert cr.title == "Array programming with NumPy" and cr.authors == ["Harris", "Millman"]
    assert cr.year == 2020 and cr.pages == "357-362" and cr.abstract.startswith("Array programming")
    assert CrossrefRoute(http).by_doi("10.9999/none") is None
    notices = CrossrefRoute(http).notices("10.1016/s0140-6736(97)11096-0")
    assert notices[0].type == "retraction" and notices[0].date == "2010-02-06"
    assert notices[0].source == "crossref:retraction-watch"

    oa = OpenAlexRoute(http, api_key="secret").by_doi("10.1038/s41586-020-2649-2")
    assert (
        oa.openalex_id == "W3094087640"
        and oa.pmid == "32939066"
        and oa.authors == ["Harris", "Walt"]
    )
    assert (
        oa.pages == "357-362" and oa.abstract == "Array programming provides" and oa.is_oa is True
    )

    pm = PubMedRoute(http, api_key="secret", email="x@example.org").by_pmid("9500320")
    assert pm.is_retracted is True and pm.authors == ["Wakefield", "Murch"] and pm.year == 1998
    assert pm.doi == "10.1016/s0140-6736(97)11096-0" and pm.notices[0].pmid == "20137807"

    ep = EuropePmcRoute(http).by_pmid("9500320")
    assert ep.is_retracted is True and ep.journal_abbrev == "Lancet" and ep.volume == "351"

    # credentials never reach the cache key or the cached body's URL
    for f in (tmp_path / "cache").rglob("*.json"):
        text = f.read_text()
        assert "secret" not in text and "example.org" not in text
    # the mailto/api_key parameters were sent on the wire
    assert any("mailto=x%40example.org" in u for u in log)
    assert any("api_key=secret" in u for u in log)


def test_http_cache_and_offline(tmp_path: Path) -> None:
    log: list[str] = []
    http = Http(tmp_path / "cache", {}, transport=_transport(log))
    route = CrossrefRoute(http)
    route.by_doi("10.1038/s41586-020-2649-2")
    route.by_doi("10.1038/s41586-020-2649-2")
    assert len(log) == 1 and http.cache_hits == 1
    offline = Http(tmp_path / "cache", {}, offline=True, transport=_transport(log))
    assert (
        CrossrefRoute(offline).by_doi("10.1038/s41586-020-2649-2").doi
        == "10.1038/s41586-020-2649-2"
    )
    with pytest.raises(RouteError):
        CrossrefRoute(offline).by_doi("10.1038/other")


def test_registry_file_is_well_formed() -> None:
    works = json.loads(Path("scitrace/bench/data/works.json").read_text())
    assert len(works) >= 15 and sum(w["is_retracted"] for w in works) == 1
    assert all(w["doi"] and w["title"] and w["year"] and w["authors"] for w in works)


def test_isotope_brackets_are_not_citations() -> None:
    from scitrace.ingest.text import citation_contexts
    from scitrace.schemas.document import Section

    text = (
        "Flux was traced with [13]C glucose as described [13]. Cells were labelled with "
        "[3H]thymidine [4,5]. Superscript ⟦13⟧C-glucose tracing followed ref ⟦7⟧."
    )
    ctx = citation_contexts([Section(id="methods", title="Methods", text=text)], 20)
    assert [c.ref_indices for c in ctx] == [[13], [4, 5], [7]]
