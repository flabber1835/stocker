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
DISCLOSURE = b"""<p>As of December 31, 2025, Petr&oacute;leo Brasileiro S.A. &ndash; Petrobras</p>
<table><tr><td>I. Our common and preferred shares without par value*</td><td>PBR/PBRA</td><td>NYSE</td></tr>
<tr><td>II. American Depositary Shares, or ADSs,<sup>**</sup> each representing two of our common or preferred
shares</td><td>PBR/PBRA</td><td>NYSE</td></tr></table>"""
DIRECTORY = [
    [1119639, "Company", "PBR", "NYSE"], [1119639, "Company", "PBR-A", "NYSE"],
    [1, "Same", "AA", "NYSE"], [2, "Same", "AA-A", "NYSE"],
    [3, "Third", "X", "Nasdaq"], [3, "Third", "YYY", "Nasdaq"],
]
COMMON = figi.Decision(status="eligible", composite="ABCDEFGHIJKL", share_class="ZYXWVUTSRQPO",
                       kind="Common Stock", broad="Common Stock")
ADR = COMMON.model_copy(update={"kind": "ADR", "broad": "Depositary Receipt"})


def payload(rows):
    return json.dumps({"fields": ["cik", "name", "ticker", "exchange"], "data": rows}).encode()


class Reply(BytesIO):
    status = 200

    def geturl(self):
        return self.url


class Client:
    def __init__(self):
        self.reads = []
        self.responses = {ref.DIRECTORY: payload(DIRECTORY), ref.DISCLOSURE: DISCLOSURE}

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
    snapshot = ref.refresh(EMAIL)
    issued = snapshot.observed
    assert snapshot.source_sha256 == sha256(payload(DIRECTORY)).hexdigest()
    assert snapshot.adr_sha256 == sha256(DISCLOSURE).hexdigest()
    assert EMAIL not in snapshot.model_dump_json()
    saved = ref.restore(snapshot.model_dump(mode="json"), snapshot.digest)
    assert saved.resolve(asset("PBR"), ADR, issued) == "SEC_CIK:0001119639"
    assert saved.resolve(asset("PBR.A", number=2), ADR, issued) == "SEC_CIK:0001119639"
    assert saved.resolve(asset("X", "NASDAQ"), COMMON, issued) == saved.resolve(
        asset("YYY", "NASDAQ"), COMMON, issued)
    assert saved.resolve(asset("AA"), COMMON, issued) != saved.resolve(asset("AA.A"), COMMON, issued)
    assert client.reads == [ref.DIRECTORY, ref.DISCLOSURE]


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
    client.responses[ref.DISCLOSURE] = fault
    snapshot = ref.refresh(EMAIL, prior)
    assert snapshot.adr_sha256 is None
    unresolved(snapshot, asset("PBR"), ADR)
    unresolved(snapshot, asset("PBR.A"), ADR)
    unresolved(snapshot, asset("PBR"), COMMON)
    assert snapshot.resolve(asset("AA"), COMMON, snapshot.observed)


@pytest.mark.parametrize("ads", [b"Other/PBRA</td><td>NYSE", b"PBR/PBRA</td><td>Nasdaq", b""])
def test_currency_text_cannot_substitute_for_the_ads_row(client, ads):
    first, last = DISCLOSURE.split(b"II.")
    last = last.replace(b"PBR/PBRA</td><td>NYSE", ads)
    client.responses[ref.DISCLOSURE] = first + b"II." + last + b"<p>Currency is not convertible.</p>"
    snapshot = ref.refresh(EMAIL)
    assert snapshot.partial
    unresolved(snapshot, asset("PBR"), ADR)
    unresolved(snapshot, asset("PBR.A"), ADR)


def test_no_disclosure_if_one_class_is_missing(client):
    client.responses[ref.DIRECTORY] = payload(DIRECTORY[1:])
    value = ref.refresh(EMAIL)
    unresolved(value, asset("PBR.A"), ADR)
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
