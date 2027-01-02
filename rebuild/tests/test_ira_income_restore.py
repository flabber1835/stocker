"""Rehash synthetic corruptions so a valid outer checksum alone cannot pass recovery."""
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
import json

import psycopg
from psycopg.types.json import Jsonb
import pytest

from aegis_ira import daily_statement, execution as ex, guard_recovery, inventory
from stocker_batch.planning import closing_calendar
from stocker_batch.postgres import canonical_json
from test_ira_income_carry import _earn, _reject, carry, paid
from test_ira_paired_dispatch import midday_transfers
from test_ira_reentry_reads import _body


def _recompute(r, data, *events):
    """Refresh both the opening's local pin and the derived-state digest."""
    with r.db.transaction(force_rollback=True):
        ledger = ex._Ledger(r.db)
        ledger.execute("SET LOCAL TIME ZONE 'UTC'")
        for event in events:
            proof = event["statement"]
            assert ledger.execute("""
                UPDATE roth_execution.history SET event=jsonb_set(event,'{statement}',%s)
                WHERE event->'statement'->>'effective'=%s
            """, (Jsonb(proof), proof["effective"])).rowcount == 1
            assert ledger.execute("""
                UPDATE roth_execution.openings SET statement_hash=%s WHERE opening=%s
            """, (sha256(canonical_json(proof)).hexdigest(), event["plan"]["opening"])).rowcount == 1
        data["history"] = json.loads(guard_recovery._capture(ledger, r.binding.account))
    return canonical_json(data)


def _damage(r, data, fault):
    first, second, event = (item for item in data["history"]["history"] if item.get("statement"))
    if fault == "partial":
        first["statement"]["income"]["fills"].pop()
        first["statement"]["income"]["activities"] -= 1
        second["statement"]["income"]["activities"] -= 1
        return first, second
    if fault == "pages":
        current = first["statement"]["income"]
        template = current["fills"][0]
        while len(current["fills"]) < 199:
            current["fills"].append(dict(template, key=f'fill::{len(current["fills"])}'))
        return (first,)
    saved = event["statement"]["income"]
    if fault in ("anchor", "fee_hash", "projection"):
        saved[fault] = "a"*64
    elif fault == "terms":
        saved["terms"] = []
    elif fault == "payment":
        saved["payments"] = []
    elif fault == "second":
        saved["second"] = []
    elif fault == "order":
        saved["second_at"] = saved["first_at"]
    elif fault == "opening":
        bell = closing_calendar(r.plan.close).session_open(r.plan.opening)
        saved["received"] = bell.isoformat().replace("+00:00", "Z")
        saved["observed"] = (bell - timedelta(seconds=1)).isoformat().replace("+00:00", "Z")
    else:
        assert fault in ("shares", "fee_id", "early")
        row = json.loads(saved["first"][0])
        if fault == "shares":
            row["qty"] = "1249.98"
        elif fault == "fee_id":
            row["id"] = first["statement"]["debits"][0]["key"]
        else:
            row["created_at"] = f'{row["date"]}T14:30:00Z'
        raw = canonical_json(row)
        saved["first"] = saved["second"] = [raw.decode()]
        saved["payments"] = [sha256(raw).hexdigest()]
    return (event,)


def test_recovery_rejects_resealed_dividend_history_and_rolls_back(carry):
    r = paid(carry)
    source = ex.capture(r.db, r.binding)
    control = json.loads(source)
    event = control["history"]["history"][-1]
    claim = daily_statement.Carry.model_validate_json(canonical_json(event["statement"]["income"]))
    with pytest.raises(ValueError):
        daily_statement.Carry.model_validate(claim.model_copy(update={"activities": 200}))
    assert _recompute(r, control, event) == source
    with psycopg.connect(r.disposable_databases(), autocommit=True) as cold:
        ex.initialize(cold, r.binding)
        empty = ex.capture(cold, r.binding)
        for fault in ("partial", "pages", "anchor", "fee_hash", "projection", "terms", "payment", "second",
                      "order", "opening", "shares", "fee_id", "early"):
            data = json.loads(source)
            damaged = _recompute(r, data, *_damage(r, data, fault))
            assert damaged != source
            with pytest.raises(ValueError):
                ex.restore(cold, r.binding, damaged, sha256(damaged).hexdigest())
            assert ex.capture(cold, r.binding) == empty, fault
        assert ex.restore(cold, r.binding, source, sha256(source).hexdigest()) == {
            "held": True, "restored": True, "trading": False}
        assert ex.capture(cold, r.binding) == ex.capture(r.db, r.binding) == source


@pytest.mark.parametrize("reason", ["transfer_review", "transfer_unknown"])
def test_posted_transfer_stop_survives_a_clean_retry_and_restore(carry, reason):
    r = carry
    r.load(0, ("0",))
    r.stage("buy", 1)
    with r.advance():
        pair = deepcopy(r.posted.pair)
        if reason == "transfer_review":
            midday_transfers(pair, r.plan.close)
        else:
            for batch in pair.first, pair.second:
                _body(batch, "account").pop("pending_transfer_out")
        assert r.begin(replace(r.posted, pair=pair)) is None
        assert ex.halted(r.db, r.binding) == reason
        with pytest.raises(ValueError):
            r.begin(r.posted)
        assert ex.halted(r.posted.cold, r.binding) is None
        data = ex.capture(r.db, r.binding)
        with psycopg.connect(r.disposable_databases(), autocommit=True) as restored:
            ex.initialize(restored, r.binding)
            ex.restore(restored, r.binding, data, sha256(data).hexdigest())
            assert ex.halted(restored, r.binding) == reason
        assert r.calls.count("POST") == 1


def test_expired_ids_count_against_admission_limit_and_empty_pages_are_mandatory(carry, monkeypatch):
    r = carry
    row = _earn(r)
    with r.advance(payments=(row,)):
        first = r.posted.first
        _reject(r, replace(r.posted, first=replace(first, pages=first.pages[1:])))
        # Two expired partial/final fill IDs and their fee already consumed three slots.
        monkeypatch.setattr(inventory, "_MAX_IDS", 3)
        _reject(r, r.posted)
        monkeypatch.setattr(inventory, "_MAX_IDS", 4)
        assert r.stage("idle", 0) == ()
        with r.publish() as cold:
            assert ex.capture(cold, r.binding) == ex.capture(r.db, r.binding)


def test_income_policy_requires_the_paired_disposable_ledger(carry):
    binding = carry.binding
    for field in ("paired_daily", "compound", "order_protocol"):
        other = binding.model_copy(update={field: False if field == "compound" else None})
        with pytest.raises(ValueError):
            ex.Binding.model_validate(other)
    assert "income_policy" not in binding.model_copy(update={"income_policy": None}).model_dump(mode="json")
