"""Snapshot-local work counts and independent evidence checks on disposable planning journals."""

import gzip
from hashlib import sha256
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import rc1_collect, rc1_paper_check as check, rc1_paper_inputs as inputs, rc1_preview
from stocker_batch.planning import PlanningRefused, closing_calendar
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_rc1_handover import CASH, DAY, OPEN, SIM, account, database, environment, handover, prepare
from test_rc1_paper_inputs import broker, market
from test_rc1_rehearsal_actions import rehearsal


def test_panel_binary_fetch_and_compatible_capture(rehearsal):
    db = Mock(wraps=rehearsal.db)
    row = rc1_collect.latest(db)
    assert db.execute.call_args.kwargs.get("binary") is True
    _, state = rc1_collect.restore(rehearsal.db, row)
    day, initial, evidence = row[:3]
    data = gzip.compress(state.model_dump_json().encode(), compresslevel=1, mtime=0)
    digest = sha256(f"{day}|{initial}|{evidence}".encode() + data).digest()
    assert rc1_collect.encode(day, initial, evidence, state) == (digest, data)


def test_checked_bill_requires_the_same_connection_day_and_capture(rehearsal):
    db, day = rehearsal.db, rehearsal.day
    panel = rc1_collect.CurrentPanel(db, day)
    assert panel.bill(db, day, panel.digest) > 0
    for source, session, digest in ((Mock(wraps=db), day, panel.digest),
                                    (db, None, panel.digest), (db, day, b"other")):
        with pytest.raises(PlanningRefused) as refusal:
            panel.bill(source, session, digest)
        assert refusal.value.reason == "RC1_COLLECTION_CONFLICT"


def _broker(r, monkeypatch):
    opening = closing_calendar(r.day).next_session(r.day).date()
    assets = {ticker: UUID(sid) for sid, ticker in r.plan["action_tickers"].items()}
    return broker(monkeypatch, opening, assets | {"BIL": UUID(int=999)},
                  cash="44.55", balances=dict.fromkeys(assets, "1.123456789"))[:2]


@pytest.mark.parametrize("damage", ["owner", "staged", "prior"])
def test_supervised_read_rechecks_the_predecessor_even_if_the_proposal_is_unchanged(
        rehearsal, monkeypatch, damage):
    r = rehearsal
    client, _ = _broker(r, monkeypatch)
    actual, digest = inputs.build(r.dsn, r.day, client, shadow_account=r.account)
    assert check.review(r.dsn, r.day, actual, client, digest)["request_id"] == digest
    client.request.reset_mock()
    if damage == "owner":
        r.db.execute("UPDATE stocker_rebuild.rc1_publication SET account=%s WHERE session<%s",
                     (UUID(int=55), r.day))
    elif damage == "staged":
        r.db.execute("UPDATE stocker_rebuild.rc1_rehearsal SET plan_digest=%s WHERE session=%s",
                     ("a"*64, r.day))
    else:
        r.db.execute("UPDATE stocker_rebuild.rc1_publication SET plan_digest=%s WHERE session<%s",
                     ("b"*64, r.day))
    with pytest.raises(PaperReadBlocked, match="RC1_PREDECESSOR_MISMATCH"):
        check._read(r.dsn, r.day, actual)
    client.request.assert_not_called()


def test_each_independent_snapshot_reads_and_hashes_the_panel_once(rehearsal, monkeypatch):
    r = rehearsal
    client, _ = _broker(r, monkeypatch)
    latest = Mock(wraps=rc1_collect.latest)
    verify = Mock(wraps=rc1_collect.verify_capture)
    monkeypatch.setattr(rc1_collect, "latest", latest)
    monkeypatch.setattr(rc1_collect, "verify_capture", verify)
    actual, digest = inputs.build(r.dsn, r.day, client, shadow_account=r.account)
    assert latest.call_count == verify.call_count == 2
    reviewed = check.review(r.dsn, r.day, actual, client, digest)
    assert latest.call_count == verify.call_count == 4
    assert check._read(r.dsn, r.day, actual) == reviewed
    assert latest.call_count == verify.call_count == 5
    assert len({id(call.args[0]) for call in latest.call_args_list}) == 5
    assert rc1_preview._current(r.db, r.day, actual)[0] == reviewed
    assert reviewed["proposal"]["ownership"] and reviewed["proposal"]["legs"] == []
    assert latest.call_count == verify.call_count == 6


@pytest.mark.parametrize("phase", ["build", "review"])
def test_panel_change_during_broker_observation_blocks_the_next_snapshot(rehearsal, monkeypatch, phase):
    r = rehearsal
    client, rows = _broker(r, monkeypatch)
    if phase == "review":
        actual, digest = inputs.build(r.dsn, r.day, client)

    def read(path):
        if path == "/v2/assets/BIL":
            # Leave the publication and digest unchanged. The second read must hash the bytes again.
            r.db.execute("UPDATE stocker_rebuild.rc1_panel SET payload = payload || 'x'::bytea")
        return rows[path]

    client.request.side_effect = read
    with pytest.raises(PlanningRefused) as refusal:
        if phase == "build":
            inputs.build(r.dsn, r.day, client)
        else:
            check.review(r.dsn, r.day, actual, client, digest)
    assert refusal.value.reason == "RC1_COLLECTION_CONFLICT"


def test_formation_requires_current_bytes_even_without_dated_identities(
        database, disposable_database, environment, monkeypatch):
    root, _, digest = prepare(environment, monkeypatch)
    handover.publish(database, root, DAY, CASH, SIM, digest)
    plan = inputs.v3_cycle.approved(database, OPEN, *database.execute(
        "SELECT request_id, plan_digest FROM stocker_rebuild.rc1_publication").fetchone())
    expected = account(plan)
    client, rows, opened = broker(monkeypatch, OPEN, expected.assets)
    market(monkeypatch, expected.assets, opened)

    def read(path):
        if path == "/v2/assets/BIL":
            database.execute("UPDATE stocker_rebuild.rc1_panel SET payload = payload || 'x'::bytea")
        return rows[path]

    client.request.side_effect = read
    with pytest.raises(PlanningRefused) as refusal:
        inputs.build(disposable_database, DAY, client)
    assert refusal.value.reason == "RC1_COLLECTION_CONFLICT"
    with pytest.raises(PlanningRefused) as refusal:
        check._read(disposable_database, DAY, expected)
    assert refusal.value.reason == "RC1_COLLECTION_CONFLICT"
