"""Synthetic issuer evidence and data-quality failures. No broker or external HTTP."""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
import json
from urllib.error import HTTPError
from uuid import UUID

import pytest

from stocker_batch import figi, rc1_issuer_reference as ref
from stocker_batch.planning import PlanningRefused

EMAIL = "rc1@example.test"
URL = "https://www.sec.gov/Archives/edgar/data/1119639/000129281426002168/ex2-4.htm"
DISCLOSURE = b"""<p>As of December 31, 2025, Petr&oacute;leo Brasileiro S.A. &ndash; Petrobras</p>
<table><tr><td>I. Our common and preferred shares without par value*</td><td>PBR/PBRA</td><td>NYSE</td></tr>
<tr><td>II. American Depositary Shares, or ADSs,<sup>**</sup> each representing two of our common or preferred
shares</td><td>PBR/PBRA</td><td>NYSE</td></tr></table>"""
REVIEW = dict(cik="0001119639", issuer="Petróleo Brasileiro S.A. – Petrobras", url=URL,
              sha256=sha256(DISCLOSURE).hexdigest(), reviewed="2026-10-01T00:00:00Z", kind="ADR",
              exchange="NYSE", symbols=["PBR", "PBR-A"],
              statement="American Depositary Shares, or ADSs, ** each representing two of our common or "
                        "preferred shares PBR/PBRA NYSE")
DIRECTORY = [
    [1119639, REVIEW["issuer"], "PBR", "NYSE"], [1119639, REVIEW["issuer"], "PBR-A", "NYSE"],
    [1, "Same", "AA", "NYSE"], [2, "Same", "AA-A", "NYSE"],
    [3, "Third", "X", "Nasdaq"], [3, "Third", "YYY", "Nasdaq"],
]
COMMON = figi.Decision(status="eligible", composite="ABCDEFGHIJKL", share_class="ZYXWVUTSRQPO",
                       kind="Common Stock", broad="Common Stock")
ADR = COMMON.model_copy(update={"kind": "ADR", "broad": "Depositary Receipt"})


def payload(rows):
    return json.dumps({"fields": ["cik", "name", "ticker", "exchange"], "data": rows}).encode()


def reviewed_file(root, *reviews):
    path = root / "issuer-reviews.json"
    path.write_text(json.dumps(reviews or [REVIEW]))
    path.chmod(0o600)
    return path


class Reply(BytesIO):
    status = 200

    def geturl(self):
        return self.url


class Client:
    def __init__(self):
        self.reads = []
        self.responses = {ref.DIRECTORY: payload(DIRECTORY), URL: DISCLOSURE}

    def open(self, req, timeout):
        self.reads.append(req.full_url)
        assert timeout == 4 and req.get_method() == "GET" and EMAIL in req.get_header("User-agent")
        value = self.responses[req.full_url]
        if isinstance(value, Exception):
            raise value
        result = Reply(value)
        result.url = req.full_url
        return result


@pytest.fixture
def client(monkeypatch):
    fake = Client()
    clock = iter(datetime(2026, 10, day, tzinfo=timezone.utc) for day in range(1, 10))
    monkeypatch.setattr(ref, "_now", lambda: next(clock))

    def build(proxy, redirects):
        assert proxy.proxies == {} and isinstance(redirects, ref.RefuseRedirects)
        return fake

    monkeypatch.setattr(ref, "build_opener", build)
    return fake


def asset(symbol, exchange="NYSE", number=1):
    return figi.Identity(asset_id=UUID(int=number), ticker=symbol, exchange=exchange)


def unresolved(snapshot, identity, decision=COMMON, *, now=None):
    with pytest.raises(PlanningRefused) as failure:
        snapshot.resolve(identity, decision, snapshot.observed if now is None else now)
    assert failure.value.reason == "RC1_ISSUER_UNRESOLVED"


def test_offline_lookup_and_bound_disclosure(client):
    snapshot = ref.refresh(EMAIL, reviews=[REVIEW])
    issued = snapshot.observed
    assert snapshot.source_sha256 == sha256(payload(DIRECTORY)).hexdigest()
    assert snapshot.filings[0].review.sha256 == sha256(DISCLOSURE).hexdigest()
    assert EMAIL not in snapshot.model_dump_json()
    saved = ref.restore(snapshot.model_dump(mode="json"), snapshot.digest)
    assert saved.resolve(asset("PBR"), ADR, issued) == "SEC_CIK:0001119639"
    assert saved.resolve(asset("PBR.A", number=2), ADR, issued) == "SEC_CIK:0001119639"
    assert saved.resolve(asset("X", "NASDAQ"), COMMON, issued) == saved.resolve(
        asset("YYY", "NASDAQ"), COMMON, issued)
    assert saved.resolve(asset("AA"), COMMON, issued) != saved.resolve(asset("AA.A"), COMMON, issued)
    assert client.reads == [ref.DIRECTORY, URL]


def test_no_guessing_on_unknown_or_unsupported_assets(client):
    snapshot = ref.refresh(EMAIL)
    for listing in (asset("AA.B"), asset("AA.AA"), asset("AA", "BATS"), asset("AA", "OTC"),
                    asset("AA", number=0), asset("PBR-A"), asset("AA/A"), None):
        unresolved(snapshot, listing)
    for decision in (None, ADR, COMMON.model_copy(update={"status": "unresolved"}),
                     COMMON.model_copy(update={"kind": "Closed-End Fund", "broad": "Mutual Fund"}),
                     COMMON.model_copy(update={"broad": "Mutual Fund"}),
                     COMMON.model_copy(update={"composite": None}), COMMON.model_copy(update={"share_class": ""})):
        unresolved(snapshot, asset("AA"), decision)


def test_other_sec_spellings_do_not_disable_or_alias_supported_listings(client):
    unsupported = ["Z/A", "Abc", "Z^A", "Z+A", "Z$", "Z BB"]
    client.responses[ref.DIRECTORY] = payload(DIRECTORY + [[8, "Unrelated", t, "NYSE"] for t in unsupported])
    saved = ref.refresh(EMAIL)
    assert [row[0] for row in saved.rows[-len(unsupported):]] == unsupported
    assert saved.resolve(asset("AA"), COMMON, saved.observed) == "SEC_CIK:0000000001"
    for ticker in [*unsupported, "Z", "Z.A", "ABC"]:
        unresolved(saved, asset(ticker))


def test_short_directory_never_renews_observation_even_if_json_parses(client, monkeypatch):
    prior = ref.refresh(EMAIL)
    monkeypatch.setattr(Reply, "length", 9, raising=False)
    with pytest.raises(PlanningRefused) as blocked:
        ref.refresh(EMAIL, prior)
    assert blocked.value.reason == "RC1_ISSUER_SOURCE_UNAVAILABLE"


def test_reference_has_a_closed_start_and_open_expiry(client):
    snapshot = ref.refresh(EMAIL)
    expiry = snapshot.observed + timedelta(days=30)
    assert snapshot.valid_at(expiry - timedelta(microseconds=1))
    for now in (expiry, snapshot.observed - timedelta(microseconds=1), snapshot.observed.replace(tzinfo=None)):
        assert not snapshot.valid_at(now)
        unresolved(snapshot, asset("AA"), now=now)


@pytest.mark.parametrize("change", ["source", "observed", "rows", "anchors", "digest", "adr_sha256"])
def test_cannot_rebind_saved_evidence(client, change):
    snapshot = ref.refresh(EMAIL)
    data = snapshot.model_dump(mode="json")
    digest = snapshot.digest
    if change == "digest":
        digest = "a" * 64
    elif change == "source":
        data["source"] = "https://example.test"
    elif change == "observed":
        data["observed"] = (snapshot.observed + timedelta(days=1)).isoformat()
    elif change == "adr_sha256":
        data["adr_sha256"] = "0" * 64
    else:
        data[change].pop()
    with pytest.raises(PlanningRefused) as failure:
        ref.restore(data, digest)
    assert failure.value.reason == "RC1_ISSUER_REFERENCE_INVALID"


@pytest.mark.parametrize("additional", [[2, "Alias", "AA.A", "NYSE"], [4, "Conflict", "AA-A", "Nasdaq"],
                                        [1, "Different", "AA-A", "NYSE"], DIRECTORY[3]])
def test_ambiguous_symbol_stays_blocked_after_another_observation(client, additional):
    client.responses[ref.DIRECTORY] = payload([*DIRECTORY, additional])
    prior = ref.refresh(EMAIL)
    unresolved(prior, asset("AA.A"))
    client.responses[ref.DIRECTORY] = payload(DIRECTORY)
    latest = ref.refresh(EMAIL, prior)
    unresolved(latest, asset("AA.A"))
    assert latest.resolve(asset("AA"), COMMON, latest.observed) == "SEC_CIK:0000000001"


def test_disappearance_expiry_and_changed_cik_do_not_reset_identity(client):
    old = ref.refresh(EMAIL)
    old = old.model_copy(update={"observed": old.observed - timedelta(days=60)})
    client.responses[ref.DIRECTORY] = payload([DIRECTORY[2]])
    missing = ref.refresh(EMAIL, old)
    unresolved(missing, asset("AA.A"))
    client.responses[ref.DIRECTORY] = payload([[5, "Replacement", "AA.A", "NYSE"]])
    unresolved(ref.refresh(EMAIL, missing), asset("AA.A"))


@pytest.mark.parametrize("fault", [OSError(), b"<style>" + DISCLOSURE + b"</style>", b"",
                                   DISCLOSURE.replace(b"two", b"one"), DISCLOSURE.replace(b"Petrobras", b"Other"),
                                   DISCLOSURE.replace(b"PBR/PBRA", b"X/Y", 1),
                                   DISCLOSURE.replace(b"II.", b"Unrelated content II.")],
                         ids=["unavailable", "style-only", "empty", "ratio", "issuer", "class", "unrelated"])
def test_depositary_receipts_require_fresh_complete_positive_evidence(client, fault):
    prior = ref.refresh(EMAIL)
    client.responses[URL] = fault
    snapshot = ref.refresh(EMAIL, prior, reviews=[REVIEW])
    assert snapshot.partial and snapshot.filings[0].fetched is None
    unresolved(snapshot, asset("PBR"), ADR)
    unresolved(snapshot, asset("PBR.A"), ADR)
    unresolved(snapshot, asset("PBR"), COMMON)
    assert snapshot.resolve(asset("AA"), COMMON, snapshot.observed)


@pytest.mark.parametrize("ads", [b"Other/PBRA</td><td>NYSE", b"PBR/PBRA</td><td>Nasdaq", b""])
def test_currency_text_cannot_substitute_for_the_ads_row(client, ads):
    first, last = DISCLOSURE.split(b"II.")
    last = last.replace(b"PBR/PBRA</td><td>NYSE", ads)
    client.responses[URL] = first + b"II." + last + b"<p>Currency is not convertible.</p>"
    changed = dict(REVIEW, sha256=sha256(client.responses[URL]).hexdigest())
    snapshot = ref.refresh(EMAIL, reviews=[changed])
    assert snapshot.partial
    unresolved(snapshot, asset("PBR"), ADR)
    unresolved(snapshot, asset("PBR.A"), ADR)


def test_no_disclosure_if_one_class_is_missing(client):
    client.responses[ref.DIRECTORY] = payload(DIRECTORY[1:])
    value = ref.refresh(EMAIL, reviews=[REVIEW])
    unresolved(value, asset("PBR.A"), ADR)
    assert client.reads == [ref.DIRECTORY]


@pytest.mark.parametrize("conflict", ["shortened", "full", "alias"])
def test_quarantined_rows_cannot_shrink_a_class_group_or_hide_an_alias(client, conflict):
    review = REVIEW
    if conflict == "shortened":
        client.responses[ref.DIRECTORY] = payload([DIRECTORY[0]])
        body = DISCLOSURE.replace(b"PBR/PBRA", b"PBR")
        client.responses[URL] = body
        review = dict(REVIEW, symbols=["PBR"], sha256=sha256(body).hexdigest(),
                      statement=REVIEW["statement"].replace("PBR/PBRA", "PBR"))
    prior = ref.refresh(EMAIL, reviews=[review])
    assert prior.resolve(asset("PBR"), ADR, prior.observed)
    extra = [[9, "Other", "PBRA", "Nasdaq"]] * 2 if conflict == "alias" else [DIRECTORY[1]]
    client.responses[ref.DIRECTORY] = payload([*DIRECTORY, *extra])
    current = ref.refresh(EMAIL, prior, reviews=[review])
    assert current.partial and current.filings[0].fetched is None
    unresolved(current, asset("PBR"), ADR)
    assert client.reads == [ref.DIRECTORY, URL, ref.DIRECTORY]
    stale = current.model_dump(mode="json")
    stale["filings"] = prior.model_dump(mode="json")["filings"]
    with pytest.raises(ValueError, match="Invalid filing association"):
        ref.Snapshot.model_validate(stale)


def test_directory_alone_never_qualifies_receipts_and_old_cache_preserves_restrictions(client):
    unreviewed = ref.refresh(EMAIL)
    unresolved(unreviewed, asset("PBR"), ADR)
    legacy = unreviewed.model_copy(update=dict(version="rc1.sec-issuer/1", disclosure=URL, adr_sha256=REVIEW["sha256"]))
    restored = ref.restore(legacy.model_dump(mode="json"), legacy.digest)
    unresolved(restored, asset("PBR"), ADR)
    updated = ref.refresh(EMAIL, restored)
    unresolved(updated, asset("PBR"), COMMON)
    assert updated.resolve(asset("AA"), COMMON, updated.observed)


@pytest.mark.parametrize("failed_first", [False, True])
def test_two_issuers_verify_separately_and_keep_original_age(client, failed_first):
    other = "Global Depositary Receipts each representing one ordinary share X/YYY Nasdaq"
    body = f"<p>Third</p><p>{other}</p>".encode()
    second = dict(REVIEW, cik="0000000003", issuer="Third", symbols=["X", "YYY"], exchange="Nasdaq", kind="GDR",
                  url=URL.replace("/1119639/", "/3/"), sha256=sha256(body).hexdigest(), statement=other)
    client.responses[second["url"]] = body
    if failed_first:
        client.responses[URL] = TimeoutError()
    first = ref.refresh(EMAIL, reviews=[REVIEW, second])
    gdr = ADR.model_copy(update={"kind": "GDR"})
    assert first.partial
    unresolved(first, asset("X", "NASDAQ"), gdr)
    restored = ref.restore(first.model_dump(mode="json"), first.digest)
    second_pass = ref.refresh(EMAIL, restored, reviews=[REVIEW, second])
    assert second_pass.partial == failed_first
    assert client.reads == [ref.DIRECTORY, URL, ref.DIRECTORY, second["url"]]
    assert second_pass.filings[0].fetched == (None if failed_first else first.observed)
    if failed_first:
        unresolved(second_pass, asset("PBR"), ADR)
        client.responses[URL] = DISCLOSURE
        last = ref.refresh(EMAIL, second_pass, reviews=[REVIEW, second])
        assert not last.partial and client.reads[-2:] == [ref.DIRECTORY, URL]
        assert last.filings[1].fetched == second_pass.observed
    assert second_pass.resolve(asset("X", "NASDAQ"), gdr, second_pass.observed) == "SEC_CIK:0000000003"
    unresolved(second_pass, asset("X", "NASDAQ"), ADR)
    unresolved(second_pass, asset("X", "NASDAQ"), gdr, now=first.observed + timedelta(days=30))


@pytest.mark.parametrize("tail", [
    "A NYSE", "a NYSE", "A different listing NYSE", "OTHER A NYSE", "OTHER NYSE</tr><tr>A NYSE",
    "</tr><tr>A NYSE", "</p><p>A NYSE", "A NYSE</p><p>unrelated",
])
def test_same_document_cannot_lend_a_symbol_or_a_venue(client, tail):
    descriptor = "American Depositary Shares representing ordinary shares"
    statement = descriptor + " " + tail.replace("</tr><tr>", " ").replace("</p><p>", " ")
    tag = "tr" if "<tr>" in tail else "p"
    body = f"<p>Third</p><{tag}>{descriptor} {tail}</{tag}>".encode()
    review = dict(REVIEW, cik="0000000003", issuer="Third", symbols=["A"], statement=statement,
                  url=URL.replace("/1119639/", "/3/"), sha256=sha256(body).hexdigest())
    client.responses[ref.DIRECTORY] = payload([[3, "Third", "A", "NYSE"]])
    client.responses[review["url"]] = body
    snapshot = ref.refresh(EMAIL, reviews=[review])
    if tail == "A NYSE":
        assert snapshot.resolve(asset("A"), ADR, snapshot.observed) == "SEC_CIK:0000000003"
        return
    assert snapshot.partial
    unresolved(snapshot, asset("A"), ADR)


def test_misassociated_operating_company_cannot_supply_a_reviewed_class(client):
    client.responses[ref.DIRECTORY] = payload([[42, "Unrelated", "PBR", "NYSE"]])
    snapshot = ref.refresh(EMAIL, reviews=[REVIEW])
    assert snapshot.partial
    unresolved(snapshot, asset("PBR"), COMMON)


@pytest.mark.parametrize("change", [dict(issuer="Another issuer"), dict(exchange="Nasdaq"),
                                    dict(symbols=["PBR"]), dict(kind="GDR"),
                                    dict(reviewed="2026-10-01T01:00:00Z")])
def test_asserted_review_cannot_override_directory_or_filing(client, change):
    value = ref.refresh(EMAIL, reviews=[REVIEW | change])
    assert value.partial
    unresolved(value, asset("PBR"), ADR)


@pytest.mark.parametrize("url", [URL.replace("www.sec.gov", "example.test"), URL + "?other",
                                 URL.replace("/1119639/", "/2/"), URL.replace("ex2", "../ex2")])
def test_archive_origin_and_accession_are_restricted(client, url):
    with pytest.raises(PlanningRefused):
        ref.refresh(EMAIL, reviews=[dict(REVIEW, url=url)])
    assert client.reads == [ref.DIRECTORY]


@pytest.mark.parametrize("contact", [None, "", "user", "a.@example.test", "x@example.test\r\nX: injected"])
def test_bad_contact_never_reaches_the_source(client, contact):
    with pytest.raises(PlanningRefused):
        ref.refresh(contact)
    assert not client.reads


@pytest.mark.parametrize("error", [TimeoutError(), HTTPError(ref.DIRECTORY, 403, EMAIL, {}, None),
                                   b"bad", pytest.param(b" " * (ref.LIMIT + 1), id="oversized"),
                                   b'{"data":[],"data":[]}', payload([]),
                                   payload([[True, "Bad", "AA", "NYSE"]]), payload([[0, "Bad", "AA", "NYSE"]]),
                                   payload([[1, "Bad", "x\n", "NYSE"]]), payload([[1, "Bad", "AA", []]])])
def test_bad_source_cannot_renew_or_leak_contact(client, error):
    saved = ref.refresh(EMAIL)
    prior = saved.observed
    client.responses[ref.DIRECTORY] = error
    with pytest.raises(PlanningRefused) as failure:
        ref.refresh(EMAIL, saved)
    assert failure.value.reason == "RC1_ISSUER_SOURCE_UNAVAILABLE" and EMAIL not in str(failure.value)
    assert saved.observed == prior and client.reads[-1] == ref.DIRECTORY
