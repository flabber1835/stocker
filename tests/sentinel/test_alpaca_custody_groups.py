"""Current custody equations remain restricted across partial and multi-asset groups."""
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
from fractions import Fraction
from itertools import permutations
from types import SimpleNamespace

import pytest

from sentinel.execution import alpaca_stock_mergers as mergers
from sentinel.execution.alpaca_custody import CustodyGroup
from sentinel.execution.contract import BrokerPosition
from sentinel.execution.states import CommandState
from tests.sentinel.test_alpaca_stock_merger_receipts import (
    OLD, NEW, FOREIGN, DAY, NOW, legs, prior_command, position_view, conn, pg)


def reorganization(*, kind="REO", subtype="REOS"):
    outgoing, incoming = deepcopy(legs())
    for row in (outgoing, incoming):
        row.update(activity_type=kind, activity_subtype=subtype)
        row["details"] = dict(ca_id="reorg", group_id="group", position_date=DAY.isoformat(),
            effective_date=DAY.isoformat(), source_qty="0.25", source_rate="2")
    outgoing["details"]["removed_qty"] = "0.25"
    incoming["details"].update(qty="0.375", new_rate="3")
    third = deepcopy(incoming)
    third.update(ref_id="00000000-0000-4000-8000-000000000003", event_id=f"01{3:024d}", qty="0.125",
        asset=dict(id=FOREIGN.broker_id, symbol=FOREIGN.symbol))
    third["details"].update(qty="0.125", new_rate="1")
    return outgoing, incoming, third


def restrictions(rows, observation, *, command=None, eligible=True):
    groups = mergers.movements(rows, observed_at=NOW, extended=True)
    return mergers.explain(movements=groups, commands=(command or prior_command(),),
        expected={OLD.security_id: Decimal("0.25")}, observation=observation,
        eligible=lambda *_: eligible)


@pytest.mark.parametrize("kind,subtype", [("REO", "REOS"), ("REO", "REOC"), ("REO", "REOSC"), ("REORG", "WRM"),
    ("VOF", "VTND"), ("VOF", "VWRT"), ("VOF", "VRGT"), ("VOF", "VEXH")])
def test_multi_destination_postings_restrict_every_asset_in_any_delivery_order(kind, subtype):
    rows = reorganization(kind=kind, subtype=subtype)
    observation = position_view(add=(BrokerPosition(FOREIGN, Decimal("0.125")),))
    for order in permutations(rows):
        movement, = mergers.movements(order, observed_at=NOW, extended=True)
        assert isinstance(movement, CustodyGroup)
        assert movement.changes == tuple(sorted(((OLD.broker_id, Fraction("-0.25")),
            (NEW.broker_id, Fraction("0.375")), (FOREIGN.broker_id, Fraction("0.125")))))
        assert set(restrictions(order, observation)) == {"old", "new", "foreign"}
    assert mergers.movements(rows, observed_at=NOW) == ()  # Extended policy is explicit.


def test_partial_group_explains_only_observed_custody_and_next_posting_rechecks_every_quantity():
    old, first, later = reorganization()
    assert set(restrictions((old, first), position_view())) == {"old", "new"}
    assert restrictions((old, first, later), position_view()) == {}
    complete = position_view(add=(BrokerPosition(FOREIGN, Decimal("0.125")),))
    assert set(restrictions((old, first, later), complete)) == {"old", "new", "foreign"}
    assert restrictions((first, later), complete) == {}


@pytest.mark.parametrize("damage", ["asset", "amount", "settlement", "ratio", "quantity", "future", "revision"])
def test_incomplete_or_contradictory_custody_never_explains_holdings(damage):
    rows = list(reorganization())
    if damage == "asset": rows[1]["asset"] = None
    elif damage == "amount": rows[1]["net_amount"] = "1"
    elif damage == "settlement": rows[1]["settle_date"] = "2027-01-01"
    elif damage == "ratio": rows[1]["details"]["new_rate"] = "2"
    elif damage == "quantity": rows[1]["details"]["qty"] = "9"
    elif damage == "future": rows[1]["executed_at"] = "2027-01-01T00:00:00Z"
    else: rows[1]["previous_id"] = rows[0]["ref_id"]
    observation = position_view(add=(BrokerPosition(FOREIGN, Decimal("0.125")),))
    assert restrictions(rows, observation) == {}


@pytest.mark.parametrize("damage", ["inflight", "working", "old_present", "bad_actual", "source_conflict"])
def test_order_ownership_and_source_guards_survive_generic_groups(damage):
    rows = reorganization()
    command = prior_command()
    observation = position_view(add=(BrokerPosition(FOREIGN, Decimal("0.125")),))
    if damage == "inflight": command.state = CommandState.UNKNOWN
    elif damage == "working":
        observation = replace(observation, orders=(SimpleNamespace(is_working=True, instrument=OLD, broker_order_id="working", client_key="working"),))
    elif damage == "old_present": observation = replace(observation, positions=observation.positions + (BrokerPosition(OLD, Decimal("0.25")),))
    elif damage == "bad_actual": observation = replace(observation, positions=(BrokerPosition(NEW, Decimal("0.376")),))
    assert restrictions(rows, observation, command=command, eligible=damage != "source_conflict") == {}


def test_quantity_guard_falsifier_rejects_an_invented_successor_balance(monkeypatch):
    rows = reorganization()
    current = position_view(add=(BrokerPosition(FOREIGN, Decimal("0.125")),))
    assert set(restrictions(rows, current)) == {"old", "new", "foreign"}
    wrong = replace(current, positions=tuple(replace(position, quantity=Decimal("1"))
        if position.instrument == NEW else position for position in current.positions))
    assert restrictions(rows, wrong) == {}
    import inspect
    from sentinel.execution import alpaca_custody
    source = inspect.getsource(alpaca_custody.explain_group)
    guard = "if after < 0 or after != (Fraction(actual[0].quantity) if actual else 0):"
    assert source.count(guard) == 1
    namespace = {}
    exec(compile(source.replace(guard, "if False:"), "<removed-custody-quantity-guard>", "exec"),
         alpaca_custody.__dict__, namespace)
    monkeypatch.setattr(alpaca_custody, "explain_group", namespace["explain_group"])
    with pytest.raises(AssertionError):
        assert restrictions(rows, wrong) == {}


@pytest.mark.parametrize("kind,subtype", [("REO", "REOS"), ("REO", "REOC"), ("REO", "REOSC"), ("REORG", "WRM"),
    ("VOF", "VTND"), ("VOF", "VWRT"), ("VOF", "VRGT"), ("VOF", "VEXH")])
def test_native_reorganization_intake_reconciles_all_assets_and_survives_restore(conn, kind, subtype):
    from datetime import timedelta, date
    from sentinel.execution import broker_cash, journal, reconcile
    from sentinel.execution.alpaca_asset_id import AssetIdAlpacaExecutionBroker
    from sentinel.execution.contract import BrokerAccountIdentity, BrokerFill
    from sentinel.execution.identity import DeploymentIdentity
    from sentinel.execution.states import RuntimeState
    from tests.sentinel.test_alpaca_boundary_overlay import Httpx, Response, PAPER, sse, run
    from tests.sentinel.test_alpaca_stock_merger_receipts import NATIVE, CLOSE

    number = "PA-custody-proof"
    identity = BrokerAccountIdentity("alpaca", number, {"id":NATIVE})
    deployment = DeploymentIdentity("nas-1", "alpaca", number, 1)
    conn.execute("UPDATE sentinel_account_binding SET broker='alpaca',broker_account_id=%s,established_at=%s", (number,CLOSE))
    conn.commit()
    rows = [dict(row, at=(NOW-timedelta(minutes=1)).isoformat()) for row in reorganization(kind=kind, subtype=subtype)]
    http = Httpx(routes={"/v2/account":{"id":NATIVE,"account_number":number,"created_at":"2026-11-01T00:00:00Z"},
        "/v2beta1/events/activities":Response(text=sse(*rows))})
    broker = AssetIdAlpacaExecutionBroker(api_key="fixture",secret_key="fixture",base_url=PAPER,http_provider=lambda:http)
    state = run(broker_cash.ingest_account_cash(conn,broker_adapter=broker,broker="alpaca",account_id=number,through=NOW))
    conn.commit()
    assert state.stock_merger_proof["version"] == 2
    restored = broker_cash.load_activity_state(conn,broker="alpaca",account_id=number)
    assert restored == state
    mergers.verify_restored(conn,state=restored)
    journal.record_fills(conn,[BrokerFill(client_key="cmd",broker_order_id="old-order",quantity=Decimal("0.25"),price=Decimal(10),filled_at=CLOSE-timedelta(minutes=5))])
    observed = position_view(identity,add=(BrokerPosition(FOREIGN,Decimal("0.125")),))
    restricted = mergers.reconciled_restrictions(conn,state=restored,deployment=deployment,
        actions=reconcile.CorpusActionLookup(start=DAY,events={}),commands=(prior_command(),),
        expected={"old":Decimal("0.25")},observation=observed)
    assert set(restricted)=={"old","new","foreign"}
    result = reconcile.ReconciliationResult(RuntimeState.RUNNING,observation=observed,restricted_securities=restricted)
    assert result.transport_ready and not result.clean
    conn.execute("DELETE FROM sentinel_processed_sessions WHERE cursor_name LIKE %s", (mergers.PREFIX+"%"+rows[-1]["ref_id"],))
    with pytest.raises(mergers.StockMergerEvidenceRefused): mergers.verify_restored(conn,state=restored)


def test_optional_corporate_action_id_uses_only_the_real_provider_group():
    rows = reorganization()
    for row in rows: row["details"].pop("ca_id")
    observation = position_view(add=(BrokerPosition(FOREIGN, Decimal("0.125")),))
    assert set(restrictions(rows, observation)) == {"old", "new", "foreign"}
    for row in rows: row["details"].pop("group_id")
    assert restrictions(rows, observation) == {}
