"""Public-identity doubles for new positions. No contact settings or external requests."""

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest

from stocker_batch import rc1_admission as admission, rc1_approval, rc1_preview, rc1_targets
from stocker_batch.alpaca_paper import PaperReadBlocked
from stocker_batch.planning import PlanningRefused
from test_rc1_issuer_reference import ADR, COMMON, asset, client, EMAIL, REVIEW, ref, reviewed_file
from test_rc1_panel import start
from test_rc1_targets import A, N, account, projection
import test_rc1_rehearsal_actions as rehearsal


def common_start():
    catalog, prices, verified = start()
    for key, entry in catalog.entries.items():
        if entry.decision.status == "eligible":
            catalog.entries[key] = replace(entry, decision=COMMON)
    return catalog, prices, verified


@pytest.fixture
def common_catalog(monkeypatch):
    monkeypatch.setattr(rehearsal, "start", common_start)


def reference(monkeypatch, symbols, opened, *, collision=False):
    """Keep a real snapshot and deterministic, synthetic common-stock classifications."""
    rows = tuple((s, "NYSE", f"{(1 if collision and i == 2 else i):010d}")
                 for i, s in enumerate(sorted(set(symbols) - {"BIL"}), start=1))
    snapshot = ref.Snapshot(observed=opened, source_sha256="a" * 64, adr_sha256=None, rows=rows,
                            anchors=ref._update(rows, ()))
    monkeypatch.setattr(ref, "_now", lambda: opened)
    monkeypatch.setattr(admission, "_reference", lambda: snapshot)


local_read = admission._reference


def setup(monkeypatch, held=(), new=("PBR", "PBR.A", "AA")):
    listing = {s: asset(s, number=i) for i, s in enumerate(("PBR", "PBR.A", "AA", "BIL"), 1)}
    data = ref.refresh(EMAIL, reviews=[REVIEW])
    monkeypatch.setattr(admission, "_reference", lambda: data)
    day = data.observed.astimezone(admission.cache.MARKET).date()
    evidence = {s: (item, ADR if s.startswith("PBR") else COMMON, day) for s, item in listing.items()}
    assets = {s: item.asset_id for s, item in listing.items()}
    actual = account(assets=assets, balances=dict.fromkeys(held, "1"), quotes={})
    legs = [dict(symbol=s, asset_id=str(assets[s]), notional="100", starting_shares="1" if s in held else "0")
            for s in new]
    return dict(account=actual.model_dump(mode="json"), session=str(actual.session), legs=legs), evidence


@pytest.mark.parametrize("a,b", [("PBR", "PBR.A"), ("PBR.A", "PBR")])
def test_keep_first_class_in_proposed_order_and_cash_for_second(monkeypatch, client, a, b):
    proposal, evidence = setup(monkeypatch, new=(a, b, "AA", "BIL"))
    before = proposal["legs"].copy()
    admission.admit(proposal, evidence, {}, set())
    assert proposal["legs"] == [before[0], *before[2:]]
    proof = proposal["issuer_admission"]
    assert proof["withheld"] == [dict(leg=before[1], issuer="SEC_CIK:0001119639", conflict=a)]
    assert proof["omitted"] == {b: before[1]["asset_id"]}
    assert admission.summary(proposal) == dict(issuer_omissions=[b])
    admission.check_positions(proposal, a, [])
    admission.check_positions(proposal, "AA", [SimpleNamespace(symbol=a, asset_id=evidence[a][0].asset_id)])
    with pytest.raises(PaperReadBlocked):
        admission.check_positions(proposal, a, [SimpleNamespace(symbol="AA", asset_id=evidence["AA"][0].asset_id)])
    with pytest.raises(PaperReadBlocked):
        admission.check_positions(proposal, "AA", [])
    digest = rc1_preview._compile(proposal, bind_account=False).saved["request_id"]
    proposal["legs"].insert(1, before[1])
    proof["omitted"].clear()
    assert digest != rc1_preview._compile(proposal, bind_account=False).saved["request_id"]
    with pytest.raises(PaperReadBlocked):
        admission.check_positions(proposal, b, [])


def test_keep_existing_even_on_scheduled_sale_and_reject_position_drift(client, monkeypatch):
    p, evidence = setup(monkeypatch, held=("PBR",), new=("PBR.A", "AA"))
    sell = dict(symbol="PBR", shares="1", starting_shares="1", retain="0", asset_id=str(A))
    p["legs"].insert(0, sell)
    admission.admit(p, evidence, {}, set())
    assert p["legs"] == [sell, dict(symbol="AA", notional="100", starting_shares="0", asset_id=str(UUID(int=3)))]
    existing = SimpleNamespace(symbol="PBR", asset_id=A)
    admission.check_positions(p, "AA", [])
    for positions in ([existing], [existing, existing], [SimpleNamespace(symbol="PBR", asset_id=N)],
                      [SimpleNamespace(symbol="PBR.A", asset_id=N)], [SimpleNamespace(symbol="NEW", asset_id=A)]):
        with pytest.raises(PaperReadBlocked):
            admission.check_positions(p, "AA", positions)


@pytest.mark.parametrize("change", ["uuid", "ticker", "venue", "missing", "late", "figi", "unverified"])
def test_refuse_incomplete_or_reassigned_evidence(client, monkeypatch, change):
    p, evidence = setup(monkeypatch, held=("PBR",), new=("PBR.A",))
    original, decision, since = evidence["PBR"]
    if change == "missing":
        del evidence["PBR"]
    else:
        bad = {"uuid": {"asset_id": N}, "ticker": {"ticker": "AA"}, "venue": {"exchange": "NASDAQ"}}
        evidence["PBR"] = (original.model_copy(update=bad.get(change, {})),
                           None if change == "figi" else decision, since + timedelta(days=change == "late"))
    if change == "unverified":
        monkeypatch.setattr(admission, "_reference", local_read)
        monkeypatch.delenv("STOCKER_RC1_DIRECTORY", raising=False)
    with pytest.raises(PlanningRefused):
        admission.admit(p, evidence, {}, set())


def test_new_buy_requires_valid_authority_at_dispatch(client, monkeypatch):
    p, evidence = setup(monkeypatch)
    with pytest.raises(PaperReadBlocked):
        admission.check_positions(p, "PBR", [])
    admission.admit(p, evidence, {}, set())
    original = admission._reference()
    for changes in (dict(digest="x"), dict(bindings={}), dict(version=0)):
        altered = dict(p, issuer_admission=p["issuer_admission"] | changes)
        with pytest.raises(PaperReadBlocked):
            admission.check_positions(altered, "PBR", [])
    monkeypatch.setattr(ref, "_now", lambda: original.observed + timedelta(days=30))
    with pytest.raises(PaperReadBlocked):
        admission.check_positions(p, "PBR", [])


def test_migration_verifies_inherited_issuers_even_without_trades(monkeypatch, client):
    p, evidence = setup(monkeypatch, held=("AA", "BIL"), new=())
    p["account"]["migration"] = {"mode": "rehearsal"}
    admission.admit(p, evidence, {}, set())
    assert set(admission.validate(p)) == {"AA"}
    assert not p["legs"]
    del p["issuer_admission"]
    with pytest.raises(PaperReadBlocked):
        admission.validate(p)
    with pytest.raises(PlanningRefused):
        admission.admit(p, {}, {}, set())


def test_migration_rejects_duplicate_inherited_issuers(monkeypatch, client):
    p, evidence = setup(monkeypatch, held=("PBR", "PBR.A"), new=("AA",))
    admission.admit(p, evidence, {}, set())
    p["account"]["migration"] = {"mode": "handover"}
    with pytest.raises(PaperReadBlocked):
        admission.validate(p)
    with pytest.raises(PlanningRefused):
        admission.admit(p, evidence, {}, set())


def test_sleeve_only_migration_needs_no_issuer_and_sale_rechecks_expiry(monkeypatch, client):
    p, evidence = setup(monkeypatch, held=("AA",), new=())
    p["account"]["migration"] = {"mode": "handover"}
    p["legs"] = [dict(symbol="AA", shares="1", retain="0")]
    admission.admit(p, evidence, {}, set())
    observed = admission._reference().observed
    monkeypatch.setattr(ref, "_now", lambda: observed + timedelta(days=30))
    with pytest.raises(PaperReadBlocked):
        admission.validate(p)
    monkeypatch.setattr(admission, "_reference", lambda: pytest.fail("unexpected reference read"))
    sleeve = dict(account=dict(migration={"mode": "handover"}, balances={"BIL": "1"}), legs=[])
    admission.admit(sleeve, {}, {}, set())
    assert not admission.validate(sleeve)


def test_existing_holdings_and_bills_are_not_new_issuers(monkeypatch):
    monkeypatch.setattr(admission, "_reference", lambda: pytest.fail("unexpected reference read"))
    p = dict(account=dict(balances={"PBR": "1", "PBR.A": "1"}),
             legs=[dict(symbol="PBR", notional="1"), dict(symbol="PBR.A", shares="1"),
                   dict(symbol="BIL", notional="50")])
    admission.admit(p, {}, {}, set())
    assert "issuer_admission" not in p and not admission.validate(p)


def test_read_verified_private_cache_without_a_network_lookup(tmp_path, monkeypatch, client):
    cache = admission.cache
    tmp_path.chmod(0o700)
    reviewed_file(tmp_path)
    monkeypatch.setenv("STOCKER_RC1_DIRECTORY", str(tmp_path / "captures"))
    assert cache.maintain(tmp_path, EMAIL, initialize=True) == "refreshed"
    monkeypatch.setattr(ref, "refresh", lambda *args: pytest.fail("unexpected network refresh"))
    assert local_read().resolve(asset("PBR"), ADR, ref._now()) == "SEC_CIK:0001119639"
    monkeypatch.setenv("STOCKER_RC1_DIRECTORY", str(tmp_path / "other"))
    with pytest.raises(PlanningRefused):
        local_read()


def test_carried_class_is_reconsidered_only_on_a_new_target(client, monkeypatch):
    p, evidence = setup(monkeypatch, held=("PBR",), new=("PBR.A",))
    missing = {"PBR.A": str(N)}
    admission.admit(p, evidence, missing, set(missing))
    assert not p["legs"] and admission.summary(p) == dict(issuer_omissions=["PBR.A"])
    admission.validate(p)
    p["issuer_admission"]["withheld"][0]["conflict"] = "AA"
    with pytest.raises(PaperReadBlocked):
        admission.validate(p)
    new, evidence = setup(monkeypatch, new=("PBR.A",))
    admission.admit(new, evidence, missing, set(missing))
    assert new["legs"][0]["symbol"] == "PBR.A" and not admission.summary(new)
    assert new["issuer_admission"]["previous"] == missing
    assert admission.validate(new) == {"PBR.A": "SEC_CIK:0001119639"}


def test_prior_verified_omission_expires_on_exit(monkeypatch):
    actual = account(balances={})
    case = projection("1", exit_reason="stop")
    missing = {}
    assert [leg["symbol"] for leg in rc1_targets._size(case, actual, carry=missing)] == ["N"]
    assert missing == {"A": str(A)}
    p = dict(account=actual.model_dump(mode="json"), legs=[])
    admission.admit(p, {}, missing, set())
    assert p["issuer_admission"]["omitted"] == {}
    prior = SimpleNamespace(approval_id="key")
    monkeypatch.setattr(rc1_approval.coord, "find_session_approval", lambda *args: prior)
    previous = dict(omitted=missing.copy())
    saved = dict(proposal=dict(issuer_admission=previous, account=p["account"], legs=[]))
    monkeypatch.setattr(rc1_approval.rc1_reconcile, "_receipts", lambda *args: None)
    monkeypatch.setattr(rc1_approval, "load", lambda *args: SimpleNamespace(saved=saved))
    monkeypatch.setattr(rc1_approval.disputes, "paper_held", lambda *args: False)
    verified = ()
    db = SimpleNamespace(execute=lambda *args: SimpleNamespace(fetchone=lambda: verified))
    rc1_approval.admission(db, actual, actual.session, p)
    for verified, prior, allowed in [(None, prior, missing), ((), prior, {"A": str(N)}),
                                     ((), prior, {}), ((), None, missing)]:
        previous["omitted"] = allowed
        with pytest.raises(PaperReadBlocked, match="HISTORY_REQUIRED"):
            rc1_approval.admission(db, actual, actual.session, p)
