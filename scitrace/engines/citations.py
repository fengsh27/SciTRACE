"""Citation identity (plan 4.6, M4a): does each reference point at a real, correctly described
work, and has that work been retracted or corrected?

Deterministic: metadata scores are arithmetic on strings and years; every route's answer is kept.
"""

from __future__ import annotations

import difflib
import re
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from typing import Any

from scitrace.engines.scholarly import Notice, Route, RouteError, WorkRecord, normalize_doi
from scitrace.ingest.text import parse_reference_string
from scitrace.schemas.document import ParsedRef, Reference

ENGINE = "citations"
VERSION = "0.1.0"

STOP = {"the", "of", "a", "an", "and", "in", "for", "on", "to", "with", "by", "from", "at", "j"}


DASHES = dict.fromkeys(map(ord, "\u2010\u2011\u2012\u2013\u2014\u2015\u2212"), "-")


def _ascii(text: str) -> str:
    text = text.translate(DASHES)  # typographic hyphens would otherwise vanish, fusing words
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()


def norm_title(text: str | None) -> str:
    if not text:
        return ""
    t = _ascii(text).lower()
    t = re.sub(r"^\s*(retracted|withdrawn)\b[:\s—-]*", "", t)
    t = re.sub(r"[^a-z0-9 ]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def title_similarity(a: str | None, b: str | None) -> float | None:
    """Token-set similarity in [0, 1]; a truncated title still scores well against the full one."""
    na, nb = norm_title(a), norm_title(b)
    if not na or not nb:
        return None
    ta = [t for t in na.split() if len(t) > 1]  # initials carry no information
    tb = [t for t in nb.split() if len(t) > 1]
    if min(len(ta), len(tb)) < 4:
        # short titles ('Deep learning') or fragments: character agreement of the whole string
        return round(difflib.SequenceMatcher(None, na, nb).ratio(), 4)
    seq = difflib.SequenceMatcher(None, ta, tb).ratio()
    sa, sb = set(ta), set(tb)
    jacc = len(sa & sb) / len(sa | sb)
    # containment and prefix rules exist for truncated titles; they need enough words to mean
    # anything ('ong s' is contained in many titles)
    contain = len(sa & sb) / min(len(sa), len(sb)) if min(len(sa), len(sb)) >= 4 else 0.0
    short, long_ = (na, nb) if len(na) <= len(nb) else (nb, na)
    prefix = 1.0 if long_.startswith(short) and len(short.split()) >= 4 else 0.0
    return round(max(seq, jacc, 0.9 * contain, prefix), 4)


def raw_containment(raw: str, title: str | None) -> float | None:
    """Share of the candidate title's words that occur in the raw reference string. Rescues
    references whose author/title split failed in the parser."""
    nt = norm_title(title)
    if not nt:
        return None
    tt = [t for t in nt.split() if len(t) > 1]
    if len(tt) < 4:
        return None
    rt = set(norm_title(raw).split())
    return round(sum(t in rt for t in tt) / len(tt), 4)


def surname(author: str | None) -> str:
    """'Harris, C. R.' -> 'harris'; 'van der Walt' -> 'van der walt'; 'Harris CR' -> 'harris'."""
    if not author:
        return ""
    a = _ascii(author).strip()
    a = re.sub(r"\bet al\.?$", "", a, flags=re.I).strip(" ,")
    if "," in a:
        a = a.split(",", 1)[0]
    else:
        parts = a.split()
        while len(parts) > 1 and re.fullmatch(r"(?:[A-Z]\.?)+", parts[-1]):
            parts.pop()
        a = " ".join(parts)
    return re.sub(r"[^a-z ]", "", a.lower()).strip()


def surnames_match(a: str, b: str) -> bool | None:
    if not a or not b:
        return None
    if a == b:
        return True
    la, lb = a.split()[-1], b.split()[-1]
    return la == lb or a.endswith(" " + lb) or b.endswith(" " + la)


def _journal_tokens(name: str | None) -> list[str]:
    if not name:
        return []
    return [t for t in re.findall(r"[a-z]+", _ascii(name).lower()) if t not in STOP]


def journal_match(given: str | None, found: list[str | None]) -> bool | None:
    """Abbreviated names count: every token of the shorter form prefixes a token of the longer."""
    g = _journal_tokens(given)
    if not g:
        return None
    for cand in found:
        f = _journal_tokens(cand)
        if not f:
            continue
        short, long_ = (g, f) if len(g) <= len(f) else (f, g)
        if all(any(lt.startswith(st) or st.startswith(lt) for lt in long_) for st in short):
            return True
    return False if any(_journal_tokens(c) for c in found) else None


def first_page(pages: str | None) -> str | None:
    if not pages:
        return None
    m = re.match(r"\s*([A-Za-z]?\d+)", pages.replace("\u2013", "-"))
    return m.group(1).lstrip("0") or "0" if m else pages.strip().lower() or None


@dataclass
class MatchScore:
    score: float
    title: float | None = None
    author: bool | None = None
    year: bool | None = None
    journal: bool | None = None
    volume: bool | None = None
    pages: bool | None = None
    year_diff: int | None = None
    agreements: int = 0  # components other than the title that agree
    mismatches: list[str] = field(default_factory=list)

    def identifies(self, threshold: float) -> bool:
        """The work is the one cited: the overall score clears the threshold, or the title is
        near-identical and two further fields corroborate it (then the wrong field is reported)."""
        return self.score >= threshold or ((self.title or 0) >= 0.95 and self.agreements >= 2)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


WEIGHTS = {
    "title": 0.60,
    "author": 0.15,
    "year": 0.10,
    "journal": 0.05,
    "volume": 0.05,
    "pages": 0.05,
}


def score_match(
    parsed: ParsedRef, rec: WorkRecord, year_tolerance: int = 1, raw: str | None = None
) -> MatchScore:
    comp: dict[str, float | None] = {}
    comp["title"] = title_similarity(parsed.title, rec.title)
    if raw and (comp["title"] is None or comp["title"] < 0.8):
        cont = raw_containment(raw, rec.title)
        if cont is not None and cont >= 0.9:
            comp["title"] = max(comp["title"] or 0.0, cont)
    ok = surnames_match(
        surname(parsed.authors[0]) if parsed.authors else "",
        surname(rec.authors[0]) if rec.authors else "",
    )
    comp["author"] = None if ok is None else float(ok)
    ydiff = None
    if parsed.year and rec.year:
        ydiff = rec.year - parsed.year
        comp["year"] = (
            1.0
            if abs(ydiff) <= year_tolerance
            else (0.5 if abs(ydiff) == year_tolerance + 1 else 0.0)
        )
    else:
        comp["year"] = None
    jm = journal_match(parsed.journal, [rec.journal, rec.journal_abbrev])
    comp["journal"] = None if jm is None else float(jm)
    if parsed.volume and rec.volume:
        comp["volume"] = float(parsed.volume.strip().lower() == rec.volume.strip().lower())
    else:
        comp["volume"] = None
    fp_given, fp_found = first_page(parsed.pages), first_page(rec.pages)
    comp["pages"] = float(fp_given == fp_found) if fp_given and fp_found else None
    present = {k: v for k, v in comp.items() if v is not None}
    if not present:
        score = 0.0
    else:
        wsum = sum(WEIGHTS[k] for k in present)
        score = sum(WEIGHTS[k] * v for k, v in present.items()) / wsum
    ms = MatchScore(
        score=round(score, 4),
        title=comp["title"],
        author=None if comp["author"] is None else bool(comp["author"]),
        year=None if comp["year"] is None else comp["year"] == 1.0,
        journal=None if comp["journal"] is None else bool(comp["journal"]),
        volume=None if comp["volume"] is None else bool(comp["volume"]),
        pages=None if comp["pages"] is None else bool(comp["pages"]),
        year_diff=ydiff,
    )
    ms.agreements = sum(1 for v in (ms.author, ms.year, ms.journal, ms.volume, ms.pages) if v)
    if ms.author is False:
        ms.mismatches.append("first_author")
    if ms.year is False:
        ms.mismatches.append("year")
    if ms.volume is False:
        ms.mismatches.append("volume")
    if ms.pages is False:
        ms.mismatches.append("pages")
    if ms.journal is False and (ms.volume is False or ms.pages is False):
        ms.mismatches.append("journal")  # alone, an abbreviation we failed to match is not news
    return ms


@dataclass
class Cluster:
    key: str
    records: list[WorkRecord]
    best: MatchScore
    routes: list[str]

    def merged(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for rec in self.records:
            for k, v in rec.to_dict().items():
                if k in ("route", "record_id", "notices"):
                    continue
                if out.get(k) in (None, [], "") and v not in (None, [], ""):
                    out[k] = v
        return out


@dataclass
class Resolution:
    index: int
    raw: str
    status: (
        str  # resolved | mismatch | doi_mismatch | ambiguous | not_found | unparsed | unavailable
    )
    score: float | None = None
    match: dict[str, Any] | None = None
    work: dict[str, Any] | None = None  # merged identity of the best cluster
    routes_queried: list[str] = field(default_factory=list)
    routes_failed: list[str] = field(default_factory=list)
    routes_agreeing: list[str] = field(default_factory=list)
    mismatches: list[str] = field(default_factory=list)
    doi_given: str | None = None
    doi_problem: str | None = None  # not_resolving | different_work
    doi_work: dict[str, Any] | None = None  # what the given DOI actually points at
    retracted: bool = False
    retraction_sources: list[str] = field(default_factory=list)
    notices: list[dict[str, Any]] = field(default_factory=list)
    candidates: list[dict[str, Any]] = field(default_factory=list)
    parsed: dict[str, Any] | None = None
    note: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _cluster_key(rec: WorkRecord) -> str | None:
    if rec.doi:
        return f"doi:{rec.doi}"
    if rec.pmid:
        return f"pmid:{rec.pmid}"
    if rec.openalex_id:
        return f"openalex:{rec.openalex_id}"
    return None


MIN_TITLE = 0.5  # below this the title does not support identity at all


def _clusters(
    records: list[WorkRecord],
    parsed: ParsedRef,
    tol: int,
    raw: str | None = None,
    keep: frozenset[str] = frozenset(),
) -> list[Cluster]:
    groups: dict[str, list[WorkRecord]] = {}
    for i, rec in enumerate(records):
        groups.setdefault(_cluster_key(rec) or f"anon:{i}", []).append(rec)
    # a record known only by PMID joins a DOI cluster that carries the same PMID
    by_pmid = {r.pmid: k for k, rs in groups.items() for r in rs if r.pmid and k.startswith("doi:")}
    for key in [k for k in groups if k.startswith("pmid:")]:
        pmid = key.split(":", 1)[1]
        if pmid in by_pmid and by_pmid[pmid] != key:
            groups[by_pmid[pmid]].extend(groups.pop(key))
    out = []
    for key, recs in groups.items():
        scores = [score_match(parsed, r, tol, raw) for r in recs]
        best = max(scores, key=lambda s: s.score)
        if (best.title or 0) < MIN_TITLE and key not in keep:
            continue  # year, journal and volume agreeing by coincidence is not a candidate
        out.append(Cluster(key, recs, best, sorted({r.route for r in recs})))
    out.sort(key=lambda c: -c.best.score)
    return out


def _consensus_mismatches(
    parsed: ParsedRef, cluster: Cluster, tol: int, raw: str | None = None
) -> list[str]:
    """A component counts as mismatched only when every record of the cluster disagrees."""
    per = [set(score_match(parsed, r, tol, raw).mismatches) for r in cluster.records]
    return sorted(set.intersection(*per)) if per else []


def resolve_reference(ref: Reference, routes: list[Route], cfg: Any) -> Resolution:
    parsed = ref.parsed or parse_reference_string(ref.raw) or ParsedRef()
    doi = normalize_doi(ref.doi or parsed.doi)
    pmid = ref.pmid or parsed.pmid
    res = Resolution(index=ref.index, raw=ref.raw, status="unparsed", doi_given=doi)
    res.parsed = parsed.model_dump(exclude_none=True)
    if not (doi or pmid or parsed.title):
        res.note = "no DOI, PMID or title could be parsed from the reference string"
        return res
    tol = cfg.year_tolerance
    first_author = surname(parsed.authors[0]) if parsed.authors else None
    records: list[WorkRecord] = []
    doi_records: list[WorkRecord] = []
    failed: set[str] = set()
    queried: set[str] = set()

    def call(route: Route, fn: str, *args: Any) -> Any:
        queried.add(route.name)
        try:
            return getattr(route, fn)(*args)
        except RouteError:
            failed.add(route.name)
            return None

    if doi:
        for route in routes:
            rec = call(route, "by_doi", doi)
            if rec is not None:
                doi_records.append(rec)
    if pmid and not doi_records:
        for route in routes:
            rec = call(route, "by_pmid", pmid)
            if rec is not None:
                doi_records.append(rec)
    records.extend(doi_records)
    doi_ok = any(
        score_match(parsed, r, tol, ref.raw).score >= cfg.plausible_threshold for r in doi_records
    )

    if not doi_ok and (parsed.title or not doi):
        # bibliographic search, Crossref first; a confident hit lets the other routes use its DOI
        found_doi: str | None = None
        for route in routes:
            hits = call(route, "search", parsed.title, ref.raw, first_author) or []
            records.extend(hits)
            good = [
                h
                for h in hits
                if score_match(parsed, h, tol, ref.raw).identifies(cfg.metadata_match_threshold)
            ]
            if good and good[0].doi and route.name == "crossref":
                found_doi = good[0].doi
                break
        if found_doi:
            for route in routes:
                if route.name == "crossref":
                    continue
                rec = call(route, "by_doi", found_doi)
                if rec is not None:
                    records.append(rec)

    res.routes_queried = sorted(queried)
    res.routes_failed = sorted(failed)
    keep = frozenset(k for k in (_cluster_key(r) for r in doi_records) if k)
    clusters = _clusters(records, parsed, tol, ref.raw, keep)
    res.candidates = [
        {
            "key": c.key,
            "score": c.best.score,
            "routes": c.routes,
            "title": c.records[0].title,
            "year": c.records[0].year,
        }
        for c in clusters[:3]
    ]
    if not clusters:
        if queried and failed >= queried:
            res.status, res.note = "unavailable", "every route failed"
        else:
            res.status = "not_found"
        return res

    best = clusters[0]
    res.score, res.match = best.best.score, best.best.to_dict()
    res.work = best.merged()
    res.routes_agreeing = best.routes

    if doi:
        doi_cluster = next((c for c in clusters if c.key == f"doi:{doi}"), None)
        if doi_cluster is None and not doi_records:
            res.doi_problem = "not_resolving"
        elif doi_cluster is not None and doi_cluster.best.score < cfg.plausible_threshold:
            res.doi_problem = "different_work"
            res.doi_work = doi_cluster.merged()
        if res.doi_problem:
            res.status = "doi_mismatch"
            if best.key == f"doi:{doi}":
                res.work = None  # the DOI's work is not the reference; keep the title match if any
                others = [c for c in clusters if c.key != best.key]
                if others and others[0].best.score >= cfg.plausible_threshold:
                    res.work, res.score = others[0].merged(), others[0].best.score
                    res.match, res.routes_agreeing = others[0].best.to_dict(), others[0].routes
                    best = others[0]
                else:
                    res.score, res.match, res.routes_agreeing = None, None, []
            _status_from(res, best)
            return res

    if best.best.identifies(cfg.metadata_match_threshold):
        res.mismatches = _consensus_mismatches(parsed, best, tol, ref.raw)
        res.status = "mismatch" if res.mismatches else "resolved"
    elif best.best.score >= cfg.plausible_threshold:
        res.status = "ambiguous"
        res.mismatches = _consensus_mismatches(parsed, best, tol, ref.raw)
    else:
        res.status = "not_found"
        res.work, res.routes_agreeing = None, []
        return res
    _status_from(res, best)
    return res


def _status_from(res: Resolution, cluster: Cluster) -> None:
    if res.work is None:
        return
    sources: list[str] = []
    notices: list[Notice] = []
    for rec in cluster.records:
        if rec.is_retracted:
            sources.append(rec.route)
        notices.extend(rec.notices)
    res.retracted = bool(sources)
    res.retraction_sources = sorted(set(sources))
    seen = set()
    for n in notices:
        key = (n.type, n.doi, n.pmid, n.source.split(":")[0])
        if key not in seen:
            seen.add(key)
            res.notices.append(asdict(n))


def fetch_notices(res: Resolution, routes: list[Route]) -> None:
    """Crossref's update index (publisher and Retraction Watch notices) for a resolved DOI."""
    if not res.work or not res.work.get("doi"):
        return
    for route in routes:
        if route.name != "crossref":
            continue
        try:
            for n in route.notices(res.work["doi"]):
                res.notices.append(asdict(n))
                if n.type == "retraction":
                    res.retracted = True
                    if "crossref" not in res.retraction_sources:
                        res.retraction_sources.append("crossref")
        except RouteError:
            res.routes_failed = sorted(set(res.routes_failed) | {"crossref:notices"})


@dataclass
class CitationsOutput:
    resolutions: list[Resolution]
    n_references: int
    counts: dict[str, int]
    routes: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "n_references": self.n_references,
            "counts": self.counts,
            "routes": self.routes,
            "resolutions": [r.to_dict() for r in self.resolutions],
        }


def run_citations(references: list[Reference], routes: list[Route], cfg: Any) -> CitationsOutput:
    def work(ref: Reference) -> Resolution:
        res = resolve_reference(ref, routes, cfg)
        if res.status in ("resolved", "mismatch", "ambiguous"):
            fetch_notices(res, routes)
        return res

    if cfg.max_workers > 1 and len(references) > 1:
        with ThreadPoolExecutor(max_workers=cfg.max_workers) as pool:
            resolutions = list(pool.map(work, references))
    else:
        resolutions = [work(r) for r in references]
    # a route that failed once (5xx, timeout) is tried again before a reference is given up on
    for i, res in enumerate(resolutions):
        if res.routes_failed and res.status in ("not_found", "unavailable", "ambiguous"):
            time.sleep(1.0)
            retry = work(references[i])
            if retry.status not in ("not_found", "unavailable") or not retry.routes_failed:
                resolutions[i] = retry
    counts: dict[str, int] = {}
    for r in resolutions:
        counts[r.status] = counts.get(r.status, 0) + 1
        if r.retracted:
            counts["retracted"] = counts.get("retracted", 0) + 1
    return CitationsOutput(resolutions, len(references), counts, [r.name for r in routes])
