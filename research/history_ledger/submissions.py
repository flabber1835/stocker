"""Resumable collection of public SEC submission indexes. No account access."""
import argparse
from contextlib import closing
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time
from datetime import UTC, date, datetime
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


class _Direct(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _url(cik, page=None):
    if not re.fullmatch(r"[1-9][0-9]{0,9}", cik):
        raise ValueError("Expected SEC issuer number")
    prefix = f"CIK{int(cik):010d}"
    name = prefix + ".json" if page is None else page["name"]
    if page is not None and not re.fullmatch(prefix + r"-submissions-[0-9]{3,}\.json", name):
        raise ValueError("Invalid SEC page name")
    return "https://data.sec.gov/submissions/" + name


def _filings(cik, data, page=None):
    doc = json.loads(data)
    if page is None and str(int(doc["cik"])) != cik:
        raise ValueError("SEC issuer mismatch")
    recent = doc["filings"]["recent"] if page is None else doc
    keys = ["accessionNumber", "form", "filingDate", "acceptanceDateTime", "primaryDocument"]
    if not recent["filingDate"] or not all(isinstance(recent[k], list) for k in keys):
        raise ValueError("Invalid SEC filing arrays")
    if page is not None and (len(recent["filingDate"]), min(recent["filingDate"]), max(recent["filingDate"])) != (
        page["filingCount"], page["filingFrom"], page["filingTo"]
    ):
        raise ValueError("SEC page does not match pinned index")
    for accession, form, day, stamp, filename in zip(*(recent[k] for k in keys), strict=True):
        accepted = datetime.fromisoformat(stamp)
        if accepted.tzinfo is None or not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession):
            raise ValueError("Missing filing identity or time")
        yield cik, accession, form, date.fromisoformat(day).isoformat(), accepted.astimezone(UTC).isoformat(), filename


def _write(path, data, *, mutable=False):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete_on_close=False) as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
        out.close()
        if mutable:
            os.replace(out.name, path)
        else:
            try:
                publish = os.rename if os.name == "nt" else os.link
                publish(out.name, path)
            except FileExistsError:
                if path.read_bytes() != data:
                    raise ValueError("Conflicting immutable SEC record")


def _checked(cache, cik, receipt, page=None):
    sha = receipt["sha256"]
    if not re.fullmatch("[0-9a-f]{64}", sha) or receipt["url"] != _url(cik, page):
        raise ValueError("Invalid SEC receipt")
    data = (cache / sha).read_bytes()
    if hashlib.sha256(data).hexdigest() != sha:
        raise ValueError("SEC digest mismatch")
    return data


def _plan(cache, roots, since, through):
    through = through or max(r["retrieved"][:10] for r in roots.values())
    if date.fromisoformat(since) > date.fromisoformat(through):
        raise ValueError("Reversed SEC coverage window")
    pages = {}
    for cik, receipt in roots.items():
        doc = json.loads(_checked(cache, cik, receipt))
        for page in doc["filings"]["files"]:
            _url(cik, page)
            first, last = date.fromisoformat(page["filingFrom"]), date.fromisoformat(page["filingTo"])
            if first > last or page["name"] in pages or type(page["filingCount"]) is not int or page["filingCount"] < 1:
                raise ValueError("Invalid SEC page metadata")
            if first <= date.fromisoformat(through) and last >= date.fromisoformat(since):
                pages[page["name"]] = (cik, page)
    return pages, through


def _batch(cache, jobs, header=None):
    index = cache / "index.json"
    progress = cache / "partial.json"
    current = index if index.exists() else progress
    prior = json.loads(current.read_bytes()) if current.exists() else {}
    if header and prior and prior["coverage"] != header:
        raise ValueError("Different pinned SEC coverage")
    receipts = prior["pages"] if header and prior else prior
    if receipts.keys() - jobs.keys() or (index.exists() and receipts.keys() != jobs.keys()):
        raise ValueError("Wrong batch directory")

    def encoded():
        obj = dict(coverage=header, pages=receipts) if header else receipts
        return json.dumps(obj, sort_keys=True).encode()

    errors = {}
    opener = build_opener(_Direct)
    for key, (cik, page) in sorted(jobs.items()):
        url = _url(cik, page)
        if key in receipts:
            list(_filings(cik, _checked(cache, cik, receipts[key], page), page))
            continue
        for attempt in range(3):
            time.sleep(0.55 if not attempt else 2 ** attempt)
            try:
                req = Request(url, headers={"User-Agent": "Testudo Research historical records public-data client/1.0"})
                with opener.open(req, timeout=20) as response:
                    if response.status != 200 or response.url != url:
                        raise ValueError("Unexpected SEC response")
                    data = response.read(10_000_001)
                if len(data) > 10_000_000 or not list(_filings(cik, data, page)):
                    raise ValueError("Invalid SEC response")
                sha = hashlib.sha256(data).hexdigest()
                _write(cache / sha, data)
                receipts[key] = dict(url=url, sha256=sha, retrieved=datetime.now(UTC).isoformat())
                _write(progress, encoded(), mutable=True)
                break
            except HTTPError as exc:
                exc.close()
                if exc.code in (401, 403, 429):
                    raise
                if exc.code < 500 or attempt == 2:
                    errors[key] = exc.code
                    break
            except (URLError, TimeoutError, ConnectionError, HTTPException) as exc:
                if attempt == 2:
                    errors[key] = type(exc).__name__
    if not index.exists():
        _write(cache / "unavailable.json", json.dumps(errors, sort_keys=True).encode(), mutable=True)
        if not errors:
            _write(index, encoded())
    return errors


def collect(cache: Path, issuers: set[str], since="2015-01-01", through=None) -> dict:
    """Seal complete batches only. Keep the original recent index byte-for-byte intact."""
    if not issuers:
        raise ValueError("Empty issuer set")
    child = cache / "pages"
    child.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Cross-platform advisory lock, automatically released even after interruption.
    with closing(sqlite3.connect(child / ".lock", timeout=0)) as lock:
        lock.execute("BEGIN IMMEDIATE")
        errors = _batch(cache, {cik: (cik, None) for cik in issuers})
        if errors:
            return errors
        raw = (cache / "index.json").read_bytes()
        jobs, through = _plan(cache, json.loads(raw), since, through)
        header = dict(root_sha256=hashlib.sha256(raw).hexdigest(), since=since, through=through)
        return _batch(child, jobs, header)


def _pinned(db, cache, digest, name):
    raw = (cache / "index.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("SEC batch digest mismatch")
    db.execute("INSERT INTO source VALUES (?,?)", (name, digest))
    return json.loads(raw)


def load(db: sqlite3.Connection, cache: Path, digest: str, pages_digest: str | None = None) -> None:
    roots = _pinned(db, cache, digest, "submissions/index.json")
    if not roots:
        raise ValueError("Empty SEC batch")
    db.execute("""CREATE TABLE filing (
        cik TEXT, accession TEXT, form TEXT, filed TEXT, accepted_utc TEXT, document TEXT,
        PRIMARY KEY(cik,accession))""")

    def insert(directory, cik, receipt, page=None):
        data = _checked(directory, cik, receipt, page)
        db.execute("INSERT INTO source VALUES (?,?)", (receipt["url"], receipt["sha256"]))
        db.executemany("INSERT INTO filing VALUES (?,?,?,?,?,?)", _filings(cik, data, page))

    for cik, receipt in roots.items():
        insert(cache, cik, receipt)
    if pages_digest is not None:
        child = cache / "pages"
        batch = _pinned(db, child, pages_digest, "submissions/pages/index.json")
        header = batch["coverage"]
        jobs, _ = _plan(cache, roots, header["since"], header["through"])
        if header["root_sha256"] != digest or jobs.keys() != batch["pages"].keys():
            raise ValueError("Incomplete SEC page coverage")
        for name, (cik, page) in jobs.items():
            insert(child, cik, batch["pages"][name], page)
    db.execute("CREATE INDEX filing_time ON filing(cik,accepted_utc)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("issuers", type=Path, help="One numeric SEC issuer number per line")
    parser.add_argument("cache", type=Path)
    parser.add_argument("--since", default="2015-01-01")
    parser.add_argument("--through")
    args = parser.parse_args()
    os.umask(0o077)
    needed = set(args.issuers.read_text().splitlines())
    failed = collect(args.cache, needed, args.since, args.through)
    if failed:
        raise SystemExit("See unavailable.json in the root or pages directory for missing SEC files")
    print(f"Verified {len(needed)} SEC indexes and all selected pages")
