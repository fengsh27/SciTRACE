"""Scholarly metadata routes: Crossref, OpenAlex, PubMed and Europe PMC behind one record type.

Every HTTP response is cached on disk (keyed without credentials) so a re-run is free and a test
can replay. A registry route answers from a fixed list of works for the benchmark and unit tests.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import quote, urlsplit

import httpx
from dotenv import dotenv_values

USER_AGENT = "SciTRACE/0.1 (academic reproducibility audit; https://github.com/fengsh27/SciTRACE)"
DOI_CLEAN_RE = re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", re.I)
RETRACTED_TITLE_RE = re.compile(r"^\s*(?:retracted|withdrawn|retraction)\b[:\s—-]*", re.I)
TAG_RE = re.compile(r"<[^>]+>")


def normalize_doi(doi: str | None) -> str | None:
    if not doi:
        return None
    d = DOI_CLEAN_RE.sub("", doi.strip()).rstrip(".,;)")
    if d.count("(") > d.count(")"):
        d += ")"  # a DOI such as 10.1016/S0140-6736(97)11096-0 loses its bracket to rstrip
    return d.lower() or None


def normalize_pmcid(pmcid: str | None) -> str | None:
    if not pmcid:
        return None
    digits = re.sub(r"\D", "", pmcid)
    return f"PMC{digits}" if digits else None


@dataclass
class Notice:
    type: str  # retraction | correction | erratum | expression_of_concern | comment | other
    doi: str | None = None
    pmid: str | None = None
    date: str | None = None
    source: str = ""


@dataclass
class WorkRecord:
    route: str
    doi: str | None = None
    pmid: str | None = None
    pmcid: str | None = None
    openalex_id: str | None = None
    title: str | None = None
    year: int | None = None
    authors: list[str] = field(default_factory=list)  # surnames in order
    journal: str | None = None
    journal_abbrev: str | None = None
    volume: str | None = None
    pages: str | None = None
    is_retracted: bool | None = None  # None: this route does not say
    notices: list[Notice] = field(default_factory=list)
    is_oa: bool | None = None
    oa_url: str | None = None
    abstract: str | None = None
    record_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class RouteError(RuntimeError):
    """The route could not answer (network, 5xx, offline cache miss)."""


class Route(Protocol):
    name: str

    def by_doi(self, doi: str) -> WorkRecord | None: ...

    def by_pmid(self, pmid: str) -> WorkRecord | None: ...

    def search(self, title: str | None, raw: str, first_author: str | None) -> list[WorkRecord]: ...

    def notices(self, doi: str) -> list[Notice]: ...


# -- HTTP with cache and rate limits ----------------------------------------------------


class _Bucket:
    def __init__(self, rps: float) -> None:
        self.interval = 1.0 / max(rps, 0.01)
        self.next_ok = 0.0
        self.lock = threading.Lock()

    def wait(self) -> None:
        with self.lock:
            now = time.monotonic()
            delay = self.next_ok - now
            self.next_ok = max(now, self.next_ok) + self.interval
        if delay > 0:
            time.sleep(delay)


class Http:
    """GET JSON with per-host rate limit, retries and an on-disk cache keyed without secrets."""

    def __init__(
        self,
        cache_dir: Path | str | None,
        rps: dict[str, float] | None = None,
        *,
        offline: bool = False,
        timeout_s: float = 30,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.offline = offline
        self.buckets = {host: _Bucket(r) for host, r in (rps or {}).items()}
        self.default_bucket = _Bucket(5)
        self.client = httpx.Client(
            timeout=timeout_s, headers={"User-Agent": USER_AGENT}, transport=transport
        )
        self.calls = 0
        self.cache_hits = 0

    def _key(self, url: str, params: dict[str, Any], secret: set[str]) -> Path | None:
        if self.cache_dir is None:
            return None
        public = {k: v for k, v in sorted(params.items()) if k not in secret}
        digest = hashlib.sha256(json.dumps([url, public], sort_keys=True).encode()).hexdigest()
        host = urlsplit(url).hostname or "host"
        return self.cache_dir / host / f"{digest[:24]}.json"

    def get_json(
        self, url: str, params: dict[str, Any] | None = None, *, secret: set[str] | None = None
    ) -> tuple[int, Any]:
        status, body = self._get(url, params, secret, "json")
        return status, body

    def get_text(
        self, url: str, params: dict[str, Any] | None = None, *, secret: set[str] | None = None
    ) -> tuple[int, str | None]:
        return self._get(url, params, secret, "text")

    def get_bytes(
        self, url: str, params: dict[str, Any] | None = None, *, secret: set[str] | None = None
    ) -> tuple[int, bytes | None]:
        return self._get(url, params, secret, "bytes")

    def _get(
        self, url: str, params: dict[str, Any] | None, secret: set[str] | None, kind: str
    ) -> tuple[int, Any]:
        params = {k: v for k, v in (params or {}).items() if v is not None}
        key = self._key(url, params, secret or set())
        if key is not None and kind == "bytes":
            key = key.with_suffix(".bin")
        if key is not None and key.exists():
            self.cache_hits += 1
            if kind == "bytes":
                data = key.read_bytes()
                return (404, None) if data == b"" else (200, data)
            cached = json.loads(key.read_text())
            return cached["status"], cached["body"]
        if self.offline:
            raise RouteError(f"offline and not cached: {url}")
        host = urlsplit(url).hostname or ""
        bucket = self.buckets.get(host, self.default_bucket)
        last: Exception | None = None
        for attempt in range(3):
            bucket.wait()
            try:
                self.calls += 1
                resp = self.client.get(url, params=params, follow_redirects=True)
            except httpx.HTTPError as exc:
                last = exc
                time.sleep(1.5 * (attempt + 1))
                continue
            if resp.status_code == 404:
                status, body = 404, None
            elif resp.status_code == 429 or resp.status_code >= 500:
                last = RouteError(f"HTTP {resp.status_code} from {host}")
                time.sleep(2.0 * (attempt + 1))
                continue
            elif resp.status_code >= 400:
                raise RouteError(f"HTTP {resp.status_code} from {host}: {resp.text[:200]}")
            elif kind == "json":
                try:
                    status, body = resp.status_code, resp.json()
                except ValueError as exc:
                    raise RouteError(f"non-JSON response from {host}") from exc
            elif kind == "text":
                status, body = resp.status_code, resp.text
            else:
                status, body = resp.status_code, resp.content
            if key is not None:
                key.parent.mkdir(parents=True, exist_ok=True)
                if kind == "bytes":
                    key.write_bytes(body or b"")
                else:
                    key.write_text(json.dumps({"url": url, "status": status, "body": body}))
            return status, body
        raise RouteError(f"{host} unavailable: {last}")


def _year(parts: Any) -> int | None:
    try:
        return int(parts["date-parts"][0][0])
    except (KeyError, IndexError, TypeError, ValueError):
        return None


def _strip_tags(text: str | None) -> str | None:
    if not text:
        return None
    return re.sub(r"\s+", " ", TAG_RE.sub(" ", text)).strip() or None


def _first(xs: Any) -> str | None:
    if isinstance(xs, list):
        return xs[0] if xs else None
    return xs or None


def title_words(title: str, n: int = 8) -> list[str]:
    """The longest words of a title, for services whose phrase search is brittle."""
    clean = re.sub(r"<[^>]+>", " ", title)
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9']*", clean)
    words = [w for w in words if len(w) > 3]
    return sorted(words, key=len, reverse=True)[:n]


def _notice_type(label: str) -> str:
    s = label.lower()
    if "retract" in s:
        return "retraction"
    if "concern" in s:
        return "expression_of_concern"
    if "erratum" in s or "correct" in s:
        return "correction"
    if "comment" in s:
        return "comment"
    return "other"


# -- Crossref ---------------------------------------------------------------------------


class CrossrefRoute:
    name = "crossref"
    base = "https://api.crossref.org/works"

    def __init__(self, http: Http, mailto: str | None = None) -> None:
        self.http, self.mailto = http, mailto

    def _params(self, **kw: Any) -> dict[str, Any]:
        kw["mailto"] = self.mailto
        return kw

    def _parse(self, m: dict[str, Any]) -> WorkRecord:
        title = _strip_tags(_first(m.get("title")))
        authors = [a["family"] for a in m.get("author", []) if a.get("family")]
        rec = WorkRecord(
            route=self.name,
            doi=normalize_doi(m.get("DOI")),
            title=title,
            year=_year(m.get("published-print") or m.get("published-online") or m.get("issued")),
            authors=authors,
            journal=_first(m.get("container-title")),
            journal_abbrev=_first(m.get("short-container-title")),
            volume=m.get("volume"),
            pages=m.get("page"),
            abstract=_strip_tags(m.get("abstract")),
            record_id=m.get("DOI"),
        )
        if title and RETRACTED_TITLE_RE.match(title):
            rec.is_retracted = True
            rec.notices.append(Notice(type="retraction", source="crossref-title"))
        return rec

    def by_doi(self, doi: str) -> WorkRecord | None:
        status, body = self.http.get_json(
            f"{self.base}/{quote(doi, safe='')}", self._params(), secret={"mailto"}
        )
        if status == 404 or not body:
            return None
        return self._parse(body["message"])

    def by_pmid(self, pmid: str) -> WorkRecord | None:
        return None

    def search(self, title: str | None, raw: str, first_author: str | None) -> list[WorkRecord]:
        params = self._params(**{"query.bibliographic": raw[:500], "rows": 5})
        _, body = self.http.get_json(self.base, params, secret={"mailto"})
        items = (body or {}).get("message", {}).get("items", [])
        return [self._parse(i) for i in items]

    def notices(self, doi: str) -> list[Notice]:
        params = self._params(filter=f"updates:{doi}", rows=10)
        _, body = self.http.get_json(self.base, params, secret={"mailto"})
        out: list[Notice] = []
        for item in (body or {}).get("message", {}).get("items", []):
            for upd in item.get("update-to", []):
                if normalize_doi(upd.get("DOI")) != doi:
                    continue
                date = upd.get("updated", {}).get("date-time")
                out.append(
                    Notice(
                        type=_notice_type(upd.get("type") or upd.get("label") or ""),
                        doi=normalize_doi(item.get("DOI")),
                        date=date[:10] if date else None,
                        source=f"crossref:{upd.get('source') or 'publisher'}",
                    )
                )
        return out


# -- OpenAlex ---------------------------------------------------------------------------


OPENALEX_SELECT = (
    "id,doi,title,publication_year,authorships,primary_location,biblio,ids,is_retracted,"
    "open_access,abstract_inverted_index"
)


def _inverted_to_text(index: dict[str, list[int]] | None) -> str | None:
    if not index:
        return None
    positions: list[tuple[int, str]] = []
    for word, pos in index.items():
        positions.extend((p, word) for p in pos)
    return " ".join(w for _, w in sorted(positions)) or None


class OpenAlexRoute:
    name = "openalex"
    base = "https://api.openalex.org/works"

    def __init__(self, http: Http, api_key: str | None = None) -> None:
        self.http, self.api_key = http, api_key

    def _params(self, **kw: Any) -> dict[str, Any]:
        kw["api_key"] = self.api_key
        return kw

    def _parse(self, w: dict[str, Any]) -> WorkRecord:
        ids = w.get("ids") or {}
        loc = (w.get("primary_location") or {}).get("source") or {}
        bib = w.get("biblio") or {}
        pages = None
        if bib.get("first_page"):
            pages = bib["first_page"]
            if bib.get("last_page") and bib["last_page"] != bib["first_page"]:
                pages += f"-{bib['last_page']}"
        authors = []
        for a in w.get("authorships") or []:
            name = (a.get("author") or {}).get("display_name") or a.get("raw_author_name") or ""
            if name:
                authors.append(name.split()[-1])
        oa = w.get("open_access") or {}
        retracted = w.get("is_retracted")
        rec = WorkRecord(
            route=self.name,
            doi=normalize_doi(w.get("doi")),
            pmid=(ids.get("pmid") or "").rsplit("/", 1)[-1] or None,
            pmcid=normalize_pmcid((ids.get("pmcid") or "").rsplit("/", 1)[-1]),
            openalex_id=(w.get("id") or "").rsplit("/", 1)[-1] or None,
            title=w.get("title"),
            year=w.get("publication_year"),
            authors=authors,
            journal=loc.get("display_name"),
            volume=bib.get("volume"),
            pages=pages,
            is_retracted=bool(retracted) if retracted is not None else None,
            is_oa=oa.get("is_oa"),
            oa_url=oa.get("oa_url"),
            abstract=_inverted_to_text(w.get("abstract_inverted_index")),
            record_id=w.get("id"),
        )
        if rec.is_retracted:
            rec.notices.append(Notice(type="retraction", source="openalex:is_retracted"))
        return rec

    def by_doi(self, doi: str) -> WorkRecord | None:
        status, body = self.http.get_json(
            f"{self.base}/doi:{quote(doi, safe='')}",
            self._params(select=OPENALEX_SELECT),
            secret={"api_key"},
        )
        if status == 404 or not body:
            return None
        return self._parse(body)

    def by_pmid(self, pmid: str) -> WorkRecord | None:
        status, body = self.http.get_json(
            f"{self.base}/pmid:{pmid}", self._params(select=OPENALEX_SELECT), secret={"api_key"}
        )
        if status == 404 or not body:
            return None
        return self._parse(body)

    def search(self, title: str | None, raw: str, first_author: str | None) -> list[WorkRecord]:
        params = self._params(search=(title or raw)[:300], select=OPENALEX_SELECT)
        params["per-page"] = 5
        _, body = self.http.get_json(self.base, params, secret={"api_key"})
        hits = [self._parse(w) for w in (body or {}).get("results", [])]
        if not hits and title:
            words = title_words(title)
            if words:
                params = self._params(
                    filter="title.search:" + " ".join(words), select=OPENALEX_SELECT
                )
                params["per-page"] = 5
                _, body = self.http.get_json(self.base, params, secret={"api_key"})
                hits = [self._parse(w) for w in (body or {}).get("results", [])]
        return hits

    def notices(self, doi: str) -> list[Notice]:
        return []


# -- PubMed (E-utilities) ---------------------------------------------------------------


class PubMedRoute:
    name = "pubmed"
    base = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"

    def __init__(self, http: Http, api_key: str | None = None, email: str | None = None) -> None:
        self.http, self.api_key, self.email = http, api_key, email

    def _params(self, **kw: Any) -> dict[str, Any]:
        kw.update(db="pubmed", retmode="json", tool="scitrace", api_key=self.api_key)
        kw["email"] = self.email
        return kw

    def _esearch(self, term: str, retmax: int) -> list[str]:
        _, body = self.http.get_json(
            f"{self.base}/esearch.fcgi",
            self._params(term=term, retmax=retmax),
            secret={"api_key", "email"},
        )
        return list((body or {}).get("esearchresult", {}).get("idlist", []))

    def _esummary(self, ids: list[str]) -> list[WorkRecord]:
        if not ids:
            return []
        _, body = self.http.get_json(
            f"{self.base}/esummary.fcgi",
            self._params(id=",".join(ids)),
            secret={"api_key", "email"},
        )
        result = (body or {}).get("result", {})
        return [self._parse(result[u]) for u in result.get("uids", []) if u in result]

    def _parse(self, d: dict[str, Any]) -> WorkRecord:
        ids = {a.get("idtype"): a.get("value") for a in d.get("articleids", [])}
        authors = [a["name"].rsplit(" ", 1)[0] for a in d.get("authors", []) if a.get("name")]
        m = re.match(r"(\d{4})", d.get("pubdate") or "")
        pubtypes = d.get("pubtype", [])
        notices = []
        for ref in d.get("references", []) or []:
            t = _notice_type(ref.get("reftype", ""))
            if t in ("retraction", "correction", "expression_of_concern"):
                notices.append(
                    Notice(type=t, pmid=str(ref.get("pmid") or "") or None, source="pubmed")
                )
        retracted = "Retracted Publication" in pubtypes or any(
            n.type == "retraction" for n in notices
        )
        rec = WorkRecord(
            route=self.name,
            doi=normalize_doi(ids.get("doi")),
            pmid=str(d.get("uid") or ids.get("pubmed") or "") or None,
            pmcid=normalize_pmcid(ids.get("pmc")),
            title=_strip_tags(d.get("title")),
            year=int(m.group(1)) if m else None,
            authors=authors,
            journal=d.get("fulljournalname"),
            journal_abbrev=d.get("source"),
            volume=d.get("volume") or None,
            pages=d.get("pages") or None,
            is_retracted=retracted,
            notices=notices,
            record_id=str(d.get("uid")),
        )
        return rec

    def by_doi(self, doi: str) -> WorkRecord | None:
        ids = self._esearch(f"{doi}[doi]", 3)
        recs = self._esummary(ids)
        for r in recs:
            if r.doi == doi:
                return r
        return recs[0] if len(recs) == 1 else None

    def by_pmid(self, pmid: str) -> WorkRecord | None:
        recs = self._esummary([pmid])
        return recs[0] if recs else None

    def search(self, title: str | None, raw: str, first_author: str | None) -> list[WorkRecord]:
        if not title:
            return []
        words = title_words(title, 6)
        if not words:
            return []
        term = " AND ".join(f"{w}[Title]" for w in words)
        ids = self._esearch(term + (f" AND {first_author}[Author]" if first_author else ""), 5)
        if not ids:
            ids = self._esearch(term, 5)
        if not ids and len(words) > 4:
            ids = self._esearch(" AND ".join(f"{w}[Title]" for w in words[:4]), 5)
        return self._esummary(ids)

    def notices(self, doi: str) -> list[Notice]:
        return []


# -- Europe PMC -------------------------------------------------------------------------


class EuropePmcRoute:
    name = "europepmc"
    base = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"

    def __init__(self, http: Http) -> None:
        self.http = http

    def _query(self, query: str, page_size: int) -> list[WorkRecord]:
        _, body = self.http.get_json(
            self.base,
            {"query": query, "format": "json", "resultType": "core", "pageSize": page_size},
        )
        results = (body or {}).get("resultList", {}).get("result", [])
        return [self._parse(r) for r in results]

    def _parse(self, r: dict[str, Any]) -> WorkRecord:
        ji = r.get("journalInfo") or {}
        journal = ji.get("journal") or {}
        authors = [
            a.get("lastName") or a.get("collectiveName") or ""
            for a in (r.get("authorList") or {}).get("author", [])
        ]
        authors = [a for a in authors if a]
        notices = []
        for cc in (r.get("commentCorrectionList") or {}).get("commentCorrection", []):
            t = _notice_type(cc.get("type", ""))
            if t in ("retraction", "correction", "expression_of_concern"):
                notices.append(Notice(type=t, pmid=cc.get("id"), source="europepmc"))
        pubtypes = (r.get("pubTypeList") or {}).get("pubType", [])
        retracted = any("retracted publication" in str(p).lower() for p in pubtypes) or any(
            n.type == "retraction" for n in notices
        )
        oa_url = None
        for u in (r.get("fullTextUrlList") or {}).get("fullTextUrl", []):
            if u.get("availability", "").lower().startswith("open") and u.get("url"):
                oa_url = u["url"]
                break
        year = r.get("pubYear")
        return WorkRecord(
            route=self.name,
            doi=normalize_doi(r.get("doi")),
            pmid=r.get("pmid"),
            pmcid=normalize_pmcid(r.get("pmcid")),
            title=_strip_tags(r.get("title")),
            year=int(year) if year and str(year).isdigit() else None,
            authors=authors,
            journal=journal.get("title"),
            journal_abbrev=journal.get("medlineAbbreviation") or journal.get("isoabbreviation"),
            volume=ji.get("volume"),
            pages=r.get("pageInfo"),
            is_retracted=retracted,
            notices=notices,
            is_oa=(r.get("isOpenAccess") == "Y") if "isOpenAccess" in r else None,
            oa_url=oa_url,
            abstract=_strip_tags(r.get("abstractText")),
            record_id=f"{r.get('source')}:{r.get('id')}",
        )

    def by_doi(self, doi: str) -> WorkRecord | None:
        recs = self._query(f'DOI:"{doi}"', 3)
        for r in recs:
            if r.doi == doi:
                return r
        return None

    def by_pmid(self, pmid: str) -> WorkRecord | None:
        recs = self._query(f"EXT_ID:{pmid} AND SRC:MED", 1)
        return recs[0] if recs else None

    def search(self, title: str | None, raw: str, first_author: str | None) -> list[WorkRecord]:
        if not title:
            return []
        words = title_words(title)
        if not words:
            return []
        return self._query("TITLE:(" + " AND ".join(words) + ")", 5)

    def notices(self, doi: str) -> list[Notice]:
        return []


# -- Registry route (benchmark, tests) ---------------------------------------------------


def _tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", text.lower()) if len(t) > 1}


class RegistryRoute:
    """Answers like a bibliographic service from a fixed list of records."""

    def __init__(self, name: str, works: list[WorkRecord]) -> None:
        self.name = name
        self.works = [WorkRecord(**{**w.to_dict(), "route": name}) for w in works]
        for w in self.works:
            w.notices = [Notice(**n) if isinstance(n, dict) else n for n in w.notices]

    def by_doi(self, doi: str) -> WorkRecord | None:
        return next((w for w in self.works if w.doi == normalize_doi(doi)), None)

    def by_pmid(self, pmid: str) -> WorkRecord | None:
        return next((w for w in self.works if w.pmid == pmid), None)

    def search(self, title: str | None, raw: str, first_author: str | None) -> list[WorkRecord]:
        # Crossref searches the whole bibliographic string; the others need a title
        q = _tokens(raw if self.name == "crossref" or not title else title)
        scored = []
        for w in self.works:
            t = _tokens(w.title or "")
            if not q or not t:
                continue
            overlap = len(q & t) / len(q | t)
            if overlap >= 0.3:
                scored.append((overlap, w))
        scored.sort(key=lambda x: -x[0])
        return [w for _, w in scored[:5]]

    def notices(self, doi: str) -> list[Notice]:
        w = self.by_doi(doi)
        return list(w.notices) if w else []


def registry_from_json(path: Path | str) -> list[WorkRecord]:
    works = []
    for d in json.loads(Path(path).read_text()):
        retracted = bool(d.get("is_retracted"))
        works.append(
            WorkRecord(
                route="registry",
                doi=normalize_doi(d["doi"]),
                pmid=d.get("pmid"),
                openalex_id=d.get("openalex_id"),
                title=d["title"],
                year=d.get("year"),
                authors=[a["family"] for a in d.get("authors", [])],
                journal=d.get("journal"),
                journal_abbrev=d.get("journal_abbrev"),
                volume=d.get("volume"),
                pages=d.get("pages"),
                is_retracted=retracted,
                notices=[Notice(type="retraction", source="registry")] if retracted else [],
            )
        )
    return works


# -- construction -----------------------------------------------------------------------


def load_scholarly_env(env_file: Path | str | None = ".env.scitrace") -> dict[str, str]:
    """Keys for the scholarly APIs. NCBI values fall back to .env, where the owner keeps them."""
    values: dict[str, str] = {}
    if Path(".env").exists():
        for k, v in dotenv_values(".env").items():
            if k.startswith("NCBI_") and v:
                values[k] = v
    if env_file is not None and Path(env_file).exists():
        values.update({k: v for k, v in dotenv_values(env_file).items() if v})
    return values


def make_http_routes(
    cfg: Any, env: dict[str, str] | None = None, *, cache_dir: Path | str | None = None
) -> list[Route]:
    env = env if env is not None else load_scholarly_env(cfg.env_file)
    ncbi_rps = cfg.ncbi_rps if not env.get("NCBI_API_KEY") else max(cfg.ncbi_rps, 8)
    http = Http(
        cache_dir if cache_dir is not None else cfg.cache_dir,
        {
            "api.crossref.org": cfg.crossref_rps,
            "api.openalex.org": cfg.openalex_rps,
            "eutils.ncbi.nlm.nih.gov": ncbi_rps,
            "www.ebi.ac.uk": cfg.europepmc_rps,
        },
        offline=cfg.offline,
        timeout_s=cfg.timeout_s,
    )
    available: dict[str, Route] = {
        "crossref": CrossrefRoute(http, env.get("CROSSREF_MAILTO")),
        "openalex": OpenAlexRoute(http, env.get("OPENALEX_API_KEY")),
        "pubmed": PubMedRoute(http, env.get("NCBI_API_KEY"), env.get("NCBI_EMAIL")),
        "europepmc": EuropePmcRoute(http),
    }
    return [available[n] for n in cfg.routes if n in available]
