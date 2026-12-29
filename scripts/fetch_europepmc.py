"""Build SciTRACE bundles from open-access papers in Europe PMC.

    uv run python scripts/fetch_europepmc.py PMC11686150 PMC11607313 --out data/real

For each PMC id this downloads the article PDF and the supplementary-files archive from the
Europe PMC REST API, then lays them out as a bundle:

    data/real/<PMCID>/manuscript.pdf
    data/real/<PMCID>/manuscript.xml  JATS full text when Europe PMC has it
    data/real/<PMCID>/source_data/   every .xlsx / .xls / .csv / .tsv from the supplement
    data/real/<PMCID>/supplementary/ every supplementary PDF and image
    data/real/<PMCID>/bundle.yaml    title, DOI, journal, and the list of files

Downloaded files are untrusted input: nothing here is executed, only copied. Use --list to see
the supplementary file names without building a bundle.
"""

from __future__ import annotations

import argparse
import json
import sys
import zipfile
from pathlib import Path

import httpx
import yaml

API = "https://www.ebi.ac.uk/europepmc/webservices/rest"
UA = {"User-Agent": "scitrace-dev/0.1 (academic research tool)"}
TABULAR = {".xlsx", ".xls", ".xlsm", ".csv", ".tsv"}
IMAGES = {".tif", ".tiff", ".png", ".jpg", ".jpeg"}


def metadata(client: httpx.Client, pmcid: str) -> dict:
    r = client.get(
        f"{API}/search", params={"query": f"PMCID:{pmcid}", "format": "json", "resultType": "lite"}
    )
    r.raise_for_status()
    hits = r.json()["resultList"]["result"]
    return hits[0] if hits else {}


def download(client: httpx.Client, url: str, dest: Path, label: str, attempts: int = 4) -> bool:
    """Stream to ``dest``; Europe PMC drops long connections now and then, so retry whole."""
    for attempt in range(1, attempts + 1):
        try:
            return _download_once(client, url, dest, label)
        except (httpx.TransportError, httpx.RemoteProtocolError) as exc:
            print(
                f"\n  {label}: attempt {attempt} failed ({type(exc).__name__}); retrying",
                file=sys.stderr,
            )
            dest.unlink(missing_ok=True)
    return False


def _download_once(client: httpx.Client, url: str, dest: Path, label: str) -> bool:
    with client.stream("GET", url) as r:
        if r.status_code != 200:
            print(f"  {label}: HTTP {r.status_code}", file=sys.stderr)
            return False
        total = int(r.headers.get("content-length") or 0)
        done = 0
        with dest.open("wb") as fh:
            for chunk in r.iter_bytes(1 << 16):
                fh.write(chunk)
                done += len(chunk)
                if total:
                    print(
                        f"\r  {label}: {done / 1e6:.1f} / {total / 1e6:.1f} MB",
                        end="",
                        file=sys.stderr,
                    )
        print(f"\r  {label}: {done / 1e6:.1f} MB written{' ' * 20}", file=sys.stderr)
    return True


def fetch(pmcid: str, out_root: Path, *, list_only: bool, client: httpx.Client) -> Path | None:
    meta = metadata(client, pmcid)
    title = meta.get("title", "?")
    print(f"{pmcid}: {title[:100]}", file=sys.stderr)
    bundle = out_root / pmcid
    tmp = out_root / f".{pmcid}.download"
    tmp.mkdir(parents=True, exist_ok=True)

    zip_path = tmp / "supplementary.zip"
    if not zip_path.exists() or zip_path.stat().st_size == 0:
        if not download(
            client, f"{API}/{pmcid}/supplementaryFiles", zip_path, "supplementary archive"
        ):
            return None
    try:
        archive = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile:
        # A partial file from an interrupted run, or a non-zip error page: fetch once more.
        zip_path.unlink(missing_ok=True)
        if not download(
            client, f"{API}/{pmcid}/supplementaryFiles", zip_path, "supplementary archive"
        ):
            return None
        try:
            archive = zipfile.ZipFile(zip_path)
        except zipfile.BadZipFile:
            print(f"  {pmcid}: no supplementary archive available", file=sys.stderr)
            return None
    members = [m for m in archive.infolist() if not m.is_dir()]
    for m in members:
        print(f"    {m.filename}  ({m.file_size / 1e6:.2f} MB)", file=sys.stderr)
    if list_only:
        return None

    (bundle / "source_data").mkdir(parents=True, exist_ok=True)
    (bundle / "supplementary").mkdir(exist_ok=True)
    placed: dict[str, list[str]] = {"source_data": [], "supplementary": []}
    for m in members:
        name = Path(m.filename).name
        ext = Path(name).suffix.lower()
        if ext in TABULAR:
            folder = "source_data"
        elif ext == ".pdf" or ext in IMAGES:
            folder = "supplementary"
        else:
            continue
        dest = bundle / folder / name
        dest.write_bytes(archive.read(m))
        placed[folder].append(f"{folder}/{name}")

    pdf = bundle / "manuscript.pdf"
    if not pdf.exists():
        ok = download(
            client, f"https://europepmc.org/articles/{pmcid}?pdf=render", pdf, "article PDF"
        )
        if not ok or pdf.stat().st_size < 10_000 or not pdf.read_bytes().startswith(b"%PDF"):
            print(
                f"  {pmcid}: PDF render failed; download the PDF by hand to {pdf}", file=sys.stderr
            )
            pdf.unlink(missing_ok=True)

    xml = bundle / "manuscript.xml"
    if not xml.exists():
        if download(client, f"{API}/{pmcid}/fullTextXML", xml, "full-text XML (JATS)"):
            if xml.stat().st_size < 1000 or b"<article" not in xml.read_bytes()[:5000]:
                print(f"  {pmcid}: no JATS full text available", file=sys.stderr)
                xml.unlink(missing_ok=True)

    manuscripts = [p.name for p in (xml, pdf) if p.exists()]
    (bundle / "bundle.yaml").write_text(
        yaml.safe_dump(
            {
                "pmcid": pmcid,
                "doi": meta.get("doi"),
                "title": title,
                "journal": meta.get("journalTitle"),
                "year": meta.get("pubYear"),
                "source": f"{API}/{pmcid}/supplementaryFiles",
                "manuscript": manuscripts,
                "source_data": placed["source_data"],
                "supplementary": placed["supplementary"],
            },
            sort_keys=False,
        )
    )
    print(
        f"  bundle: {bundle}  ({len(placed['source_data'])} tabular, "
        f"{len(placed['supplementary'])} supplementary)",
        file=sys.stderr,
    )
    return bundle


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("pmcids", nargs="+", help="PMC identifiers, e.g. PMC11686150")
    ap.add_argument("--out", default="data/real", type=Path)
    ap.add_argument("--list", action="store_true", help="only list supplementary files")
    args = ap.parse_args()
    with httpx.Client(
        headers=UA, timeout=httpx.Timeout(60.0, read=600.0), follow_redirects=True
    ) as client:
        bundles = [
            fetch(p.strip(), args.out, list_only=args.list, client=client) for p in args.pmcids
        ]
    built = [str(b) for b in bundles if b]
    if built:
        print(json.dumps({"bundles": built}))


if __name__ == "__main__":
    main()
