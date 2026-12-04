"""The execution projection, and the loop that drives an account toward it.

Two orderings are the substance of this suite, and both encode the same
asymmetry: selling late is dangerous, buying late is opportunity cost.

    reductions are emitted before increases, and a failed purchase never
        prevents a sale;
    a plan whose execution window has passed may still de-risk, but may not buy.

The missed-open rule is the one that stops a three-day outage turning into a
replay of orders that could never have been placed.

Contract: docs/sentinel-execution-contract.md §13, invariants 25-26.
"""
from __future__ import annotations

import asyncio
import sys
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "shared"))

from tests.support.postgres import (  # noqa: E402
    _EphemeralPostgres,
    drop_public_tables,
)

from sentinel import binding as B, schema  # noqa: E402
from sentinel.execution import (  # noqa: E402
    commands as C, executor, journal, projection as PJ)
from sentinel.execution.contract import (  # noqa: E402
    BrokerAccountIdentity, BrokerInstrument, Side)
from sentinel.execution.identity import DeploymentIdentity  # noqa: E402
from sentinel.execution.plan import ExecutionPlan  # noqa: E402
from sentinel.execution.simulator import FaultKind as F, SimulatedBroker  # noqa: E402
from sentinel.execution.states import CommandState as S, RuntimeState  # noqa: E402
from sentinel.feed import store as feed_store  # noqa: E402

DEPLOY = DeploymentIdentity("nas-1", "sim", "SIM-ACCOUNT", 1)
AAA = BrokerInstrument(security_id="SEC-AAA", symbol="AAA", broker_id="b-AAA")
BBB = BrokerInstrument(security_id="SEC-BBB", symbol="BBB", broker_id="b-BBB")
BIL = BrokerInstrument(security_id="SEC-BIL", symbol="BIL", broker_id="b-BIL")
INSTRUMENTS = {i.security_id: i for i in (AAA, BBB, BIL)}


def run(coro):
    return asyncio.run(coro)


def D(x):
    return Decimal(str(x))


# ---------------------------------------------------------------------------
# Projection — pure
# ---------------------------------------------------------------------------

class TestProjection:
    def test_full_exposure_buys_whole_shares(self):
        p = PJ.project(shadow_weights={"SEC-AAA": D("0.5"), "SEC-BBB": D("0.5")},
                       exposure=D(1), nav=D(10_000),
                       marks={"SEC-AAA": D(100), "SEC-BBB": D(200)})
        assert p.quantities == {"SEC-AAA": D(50), "SEC-BBB": D(25)}

    def test_half_exposure_halves_every_holding(self):
        """Sentinel scales HOW MUCH, never WHAT. Invariant 9."""
        p = PJ.project(shadow_weights={"SEC-AAA": D("0.5"), "SEC-BBB": D("0.5")},
                       exposure=D("0.5"), nav=D(10_000),
                       marks={"SEC-AAA": D(100), "SEC-BBB": D(200)})
        assert p.quantities == {"SEC-AAA": D(25), "SEC-BBB": D(12)}
        assert set(p.quantities) == {"SEC-AAA", "SEC-BBB"}, "membership unchanged"

    def test_zero_exposure_holds_nothing_of_the_core(self):
        p = PJ.project(shadow_weights={"SEC-AAA": D(1)}, exposure=D(0),
                       nav=D(10_000), marks={"SEC-AAA": D(100)})
        assert p.quantities == {}

    def test_rounding_is_DOWN_never_nearest(self):
        """Rounding to nearest can OVERSHOOT the exposure the controller asked
        for, and overshoot is the wrong direction in exactly the state where the
        controller is cutting."""
        p = PJ.project(shadow_weights={"SEC-AAA": D(1)}, exposure=D(1),
                       nav=D(199), marks={"SEC-AAA": D(100)})
        assert p.quantities == {"SEC-AAA": D(1)}

    def test_realised_exposure_is_reported_SEPARATELY_from_the_target(self):
        """Conflating them is how a book that rounded to 96% gets recorded as
        having been ASKED for 96%, after which nobody can tell an execution
        shortfall from a decision."""
        p = PJ.project(shadow_weights={"SEC-AAA": D(1)}, exposure=D(1),
                       nav=D(1050), marks={"SEC-AAA": D(100)})
        assert p.target_exposure == D(1)
        assert p.realised_exposure < D(1)

    def test_an_unpriced_security_is_NAMED_not_guessed_and_not_renormalised(self):
        """Renormalising would silently redistribute its weight, making the
        realised exposure look right while the book was concentrated somewhere
        nobody chose."""
        p = PJ.project(shadow_weights={"SEC-AAA": D("0.5"), "SEC-BBB": D("0.5")},
                       exposure=D(1), nav=D(10_000),
                       marks={"SEC-AAA": D(100)})
        assert p.unpriced == ("SEC-BBB",)
        assert p.quantities == {"SEC-AAA": D(50)}, "AAA is NOT scaled up"

    def test_the_defensive_sleeve_absorbs_what_the_core_did_not_take(self):
        """A 0.55 exposure is not '45% idle cash', it is '45% in the sleeve' —
        that IS the mechanism."""
        p = PJ.project(shadow_weights={"SEC-AAA": D(1)}, exposure=D("0.5"),
                       nav=D(10_000), marks={"SEC-AAA": D(100), "SEC-BIL": D(100)},
                       defensive_security="SEC-BIL")
        assert p.quantities == {"SEC-AAA": D(50)}
        assert p.defensive_quantity == D(50)
        assert p.cash_residual == D(0)

    def test_leverage_is_refused_rather_than_clamped(self):
        with pytest.raises(PJ.ProjectionRefused, match=r"\[0, 1\]"):
            PJ.project(shadow_weights={"SEC-AAA": D(1)}, exposure=D("1.5"),
                       nav=D(10_000), marks={"SEC-AAA": D(100)})

    def test_floats_are_refused(self):
        with pytest.raises(TypeError):
            PJ.project(shadow_weights={"SEC-AAA": 1.0}, exposure=D(1),
                       nav=D(10_000), marks={"SEC-AAA": D(100)})

    def test_desired_basket_includes_the_sleeve(self):
        p = PJ.project(shadow_weights={"SEC-AAA": D(1)}, exposure=D("0.5"),
                       nav=D(10_000), marks={"SEC-AAA": D(100), "SEC-BIL": D(100)},
                       defensive_security="SEC-BIL")
        assert PJ.desired_basket(p) == {"SEC-AAA": D(50), "SEC-BIL": D(50)}


class TestOrderOfOperations:
    def _delta(self, security_id, remaining):
        return C.Delta(security_id=security_id, desired=D(0), held=D(0),
                       committed=D(0), remaining=D(remaining),
                       classification=C.DeltaClass.ACTIONABLE)

    def test_reductions_come_before_increases(self):
        ordered = executor.order_of_operations([
            self._delta("SEC-BUY", 10), self._delta("SEC-SELL", -10)])
        assert [d.security_id for d in ordered] == ["SEC-SELL", "SEC-BUY"]

    def test_it_is_deterministic_within_each_group(self):
        ordered = executor.order_of_operations([
            self._delta("SEC-B", -1), self._delta("SEC-A", -1),
            self._delta("SEC-D", 1), self._delta("SEC-C", 1)])
        assert [d.security_id for d in ordered] == ["SEC-A", "SEC-B",
                                                    "SEC-C", "SEC-D"]


# ---------------------------------------------------------------------------
# Executor — against the simulator and a real database
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def pg():
    try:
        server = _EphemeralPostgres()
        server.start()
    except Exception as exc:                                  # noqa: BLE001
        pytest.skip(f"ephemeral Postgres unavailable: {exc}")
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture()
def conn(pg):
    c = feed_store.connect(pg.sync_dsn)
    drop_public_tables(c)
    schema.ensure_schema(c)
    B.bind(c, deployment_id="nas-1", broker="sim",
           broker_account_id="SIM-ACCOUNT")
    yield c
    c.close()


TODAY = date(2026, 8, 11)


def plan(effective=TODAY, plan_id="plan-1"):
    return ExecutionPlan(plan_id=plan_id, decision_session=date(2026, 8, 10),
                         effective_session=effective,
                         target_exposure=D(1), data_version=1)


def broker():
    return SimulatedBroker(account=BrokerAccountIdentity("sim", "SIM-ACCOUNT"))


def go(b, conn, desired, *, p=None, today=TODAY, **options):
    """`desired` is folded INTO the plan — the executor has no other
    source of economics, which is the point of R3."""
    base = replace(p or plan(), target_basket=desired)
    executor.adopt_plan(conn, base)
    return run(executor.execute_session(
        broker=b, conn=conn, deployment=DEPLOY, plan=base,
        instruments=INSTRUMENTS, today=today, **options))


def seed_held(conn, b, instrument, qty, *, plan_id="plan-0"):
    """A holding Sentinel KNOWS it owns: broker position AND journal entry.

    Seeding only the broker side is a different scenario entirely — an
    unexplained position is foreign activity, and the appliance correctly
    refuses to increase exposure while one exists. Getting this wrong in a
    fixture makes a test look like it is exercising ordering when it is really
    exercising the foreign-activity block.
    """
    from sentinel.execution.commands import Command
    from sentinel.execution.identity import CommandIdentity

    b.seed_position(instrument, str(qty))
    journal.save_command(conn, Command(
        identity=CommandIdentity(deployment=DEPLOY, plan_id=plan_id,
                                 security_id=instrument.security_id),
        instrument=instrument, side=Side.BUY, quantity=D(qty),
        state=S.FILLED, filled_quantity=D(qty)))


class TestExecuteSession:
    def test_it_submits_a_buy_and_journals_every_transition(self, conn):
        b = broker()
        result = go(b, conn, {"SEC-AAA": D(10)})

        assert len(result.submitted) == 1
        key = result.submitted[0].client_key
        assert [h["to"] for h in journal.command_history(conn, key)] == \
            ["PLANNED", "SEND_PENDING", "ACKNOWLEDGED"]

    def test_SEND_PENDING_is_written_BEFORE_the_broker_call(self, conn):
        """The crash-safety property. A crash after this write and before the
        outcome leaves a row with a DERIVED key — exactly enough for the next
        reconciliation to ask the broker what happened."""
        b = broker()
        order_of_writes = []
        real = journal.save_command

        def spy(c, command, previous=None):
            order_of_writes.append(("save", command.state.value))
            return real(c, command, previous=previous)

        real_submit = b.submit

        async def watched_submit(**kw):
            order_of_writes.append(("submit", None))
            return await real_submit(**kw)

        journal.save_command = spy
        b.submit = watched_submit
        try:
            go(b, conn, {"SEC-AAA": D(10)})
        finally:
            journal.save_command = real

        assert order_of_writes[:3] == [("save", "PLANNED"),
                                       ("save", "SEND_PENDING"),
                                       ("submit", None)]

    def test_an_UNKNOWN_outcome_is_journalled_and_blocks_the_security(self, conn):
        from sentinel.execution.recovery import blocked_securities
        b = broker()
        b.schedule_submit(F.ACCEPT_THEN_TIMEOUT)
        result = go(b, conn, {"SEC-AAA": D(10)})

        assert result.submitted[0].state is S.UNKNOWN
        stored = journal.in_flight_commands(conn, DEPLOY)
        assert [c.state for c in stored] == [S.UNKNOWN]
        assert blocked_securities(stored) == {"SEC-AAA"}

    @pytest.mark.parametrize(
        ("fault", "state"),
        [(F.REJECT, S.REJECTED),
         (F.ACCEPT_THEN_TIMEOUT, S.UNKNOWN)],
        ids=["rejected", "unknown"])
    def test_a_non_ack_stops_the_rest_of_the_same_buy_batch(
            self, conn, fault, state):
        """A failed first name cannot leave an avoidable partial basket."""
        b = broker()
        b.schedule_submit(fault)

        result = go(
            b, conn, {"SEC-AAA": D(10), "SEC-BBB": D(10)})

        assert [(item.security_id, item.state)
                for item in result.submitted] == [("SEC-AAA", state)]
        assert "SEC-BBB" in result.deferred
        assert len([call for call in b.calls
                    if call.startswith("submit:")]) == 1

    def test_the_NEXT_session_resolves_it_rather_than_double_submitting(self, conn):
        """The safety property that matters more than the block itself.

        `execute_session` reconciles first, so the UNKNOWN is resolved against
        the broker before any sizing happens — and the now-visible working order
        counts as committed, leaving nothing to do. A second submit here would
        be the doubled position.
        """
        b = broker()
        b.schedule_submit(F.ACCEPT_THEN_TIMEOUT)
        go(b, conn, {"SEC-AAA": D(10)})

        again = go(b, conn, {"SEC-AAA": D(10)}, p=plan(plan_id="plan-2"))
        assert again.submitted == ()
        assert len([c for c in b.calls if c.startswith("submit:")]) == 1
        assert journal.load_commands(conn, DEPLOY)[0].state is S.ACKNOWLEDGED

    def test_an_UNRESOLVABLE_UNKNOWN_stops_the_session_entirely(self, conn):
        """When the evidence cannot resolve it, the appliance does not proceed
        to size anything — it stays RECONCILING."""
        b = broker()
        b.schedule_submit(F.NEVER_RECEIVED)
        go(b, conn, {"SEC-AAA": D(10)})

        b.schedule_observe(F.TRUNCATED_ORDERS)
        again = go(b, conn, {"SEC-AAA": D(10)}, p=plan(plan_id="plan-2"))
        assert again.runtime_state is RuntimeState.RECONCILING
        assert again.submitted == ()

    def test_nothing_is_submitted_while_the_broker_is_down(self, conn):
        b = broker()
        b.schedule_observe(F.OUTAGE)
        result = go(b, conn, {"SEC-AAA": D(10)})
        assert result.runtime_state is RuntimeState.BROKER_DEGRADED
        assert result.submitted == ()

    def test_reductions_are_sent_before_increases(self, conn):
        """The ordering, which is now the FIRST half of a two-phase contract.

        The sale has to actually SETTLE for the purchase to be sized at all —
        see tests/sentinel/test_two_phase.py. Without the hook the sale rests
        forever and the increase is correctly deferred, which is a different
        (also correct) behaviour and not the one this test is about.
        """
        b = broker()
        seed_held(conn, b, BBB, 20)

        def settle(sim):
            for order in list(sim._orders.values()):
                if order.client_key and order.remaining > 0:
                    sim.fill(order.client_key)
        b.observe_hooks = [None, settle]

        go(b, conn, {"SEC-AAA": D(10), "SEC-BBB": D(0)})

        submits = [c for c in b.calls if c.startswith("submit:")]
        assert len(submits) == 2
        first = b._by_key(submits[0].split(":", 1)[1])
        assert first.side is Side.SELL, "the sale goes first"

    def test_a_rejected_sale_defers_the_purchase_it_would_fund(self, conn):
        """The sale is attempted first; rejection creates no buy authority."""
        b = broker()
        seed_held(conn, b, BBB, 20)
        b.schedule_submit(F.REJECT)          # hits the FIRST submit = the sale
        result = go(b, conn, {"SEC-AAA": D(10), "SEC-BBB": D(0)})

        assert len(result.submitted) == 1
        assert result.submitted[0].side is Side.SELL
        assert result.submitted[0].state is S.REJECTED
        assert result.deferred == ("SEC-AAA",)

    def test_purchase_evidence_is_read_after_independent_sales(self, conn):
        b = broker()
        seed_held(conn, b, AAA, 20)
        deferrals = {}

        def settle(sim):
            for order in list(sim._orders.values()):
                if order.client_key and order.remaining:
                    sim.fill(order.client_key)

        b.observe_hooks = [None, settle]

        async def prepare_purchases(candidates, reconciled):
            assert [candidate.security_id for candidate in candidates] == [BIL.security_id]
            assert reconciled.clean
            assert len([call for call in b.calls if call.startswith("submit:")]) == 1
            deferrals[BIL.security_id] = "native BIL evidence unavailable"

        result = go(b, conn, {BIL.security_id: D(10)}, buy_deferrals=deferrals,
                    prepare_increases=prepare_purchases)

        assert [(c.side, c.security_id) for c in result.submitted] == [(Side.SELL, AAA.security_id)]
        assert result.deferral_reasons == deferrals

    def test_sale_only_recovery_skips_the_refused_sale_and_finishes_another(self, conn):
        b = broker()
        seed_held(conn, b, AAA, 20)
        seed_held(conn, b, BIL, 20)
        b.schedule_submit(F.REJECT)
        desired = {BBB.security_id: D(10)}

        first = go(b, conn, desired)
        assert [(c.security_id, c.state) for c in first.submitted] == [(AAA.security_id, S.REJECTED)]

        recovered = go(b, conn, desired, reductions_only=True)

        assert [(c.side, c.security_id) for c in recovered.submitted] == [(Side.SELL, BIL.security_id)]
        assert len(journal.load_commands(conn, DEPLOY, plan_id=plan().plan_id,
                                         security_id=AAA.security_id)) == 1
        assert BBB.security_id in recovered.deferred

    def test_FOREIGN_ACTIVITY_blocks_buying_but_not_selling(self, conn):
        b = broker()
        b.seed_foreign_order(BIL, side=Side.BUY, qty="1")
        seed_held(conn, b, BBB, 20)
        result = go(b, conn, {"SEC-AAA": D(10), "SEC-BBB": D(0)})

        assert result.runtime_state is RuntimeState.FOREIGN_ACTIVITY
        sides = {c.side for c in result.submitted}
        assert sides == {Side.SELL}, "the sale went; the purchase did not"
        assert "SEC-AAA" in result.refused

    def test_an_UNEXPLAINED_broker_position_is_itself_foreign_activity(self, conn):
        """Seeding the broker WITHOUT the journal is a different scenario, and
        it is worth pinning: the appliance refuses to add exposure while it
        holds something it cannot account for."""
        b = broker()
        b.seed_position(BBB, "20")          # no journal entry: unexplained
        result = go(b, conn, {"SEC-AAA": D(10)})
        assert result.runtime_state is RuntimeState.FOREIGN_ACTIVITY
        assert "SEC-AAA" in result.refused


class TestMissedOpen:
    def test_a_STALE_plan_may_still_de_risk(self, conn):
        b = broker()
        b.seed_position(AAA, "10")
        stale = plan(effective=date(2026, 8, 8))
        result = go(b, conn, {"SEC-AAA": D(0)}, p=stale, today=TODAY)
        assert len(result.submitted) == 1
        assert result.submitted[0].side is Side.SELL

    def test_a_STALE_plan_may_NOT_buy(self, conn):
        """If the appliance was down through 100 -> 0 -> 55 -> 100 it does not
        replay orders it could never have placed."""
        b = broker()
        stale = plan(effective=date(2026, 8, 8))
        result = go(b, conn, {"SEC-AAA": D(10)}, p=stale, today=TODAY)
        assert result.submitted == ()
        assert result.deferred == ("SEC-AAA",)
        assert "DEFERRED" in result.detail

    def test_a_CURRENT_plan_buys_normally(self, conn):
        b = broker()
        result = go(b, conn, {"SEC-AAA": D(10)}, p=plan(effective=TODAY))
        assert len(result.submitted) == 1

    def test_the_window_predicate_is_inclusive_of_its_own_session(self):
        assert executor.is_execution_window_open(plan(effective=TODAY), TODAY)
        assert not executor.is_execution_window_open(
            plan(effective=date(2026, 8, 10)), TODAY)


class TestRestartConvergence:
    def test_a_crash_after_SEND_PENDING_is_resolved_by_asking_the_broker(self, conn):
        """The whole design in one test.

        The command was accepted and the response never arrived. On restart the
        journal holds a derived key and nothing else — which is enough.
        """
        b = broker()
        b.schedule_submit(F.ACCEPT_THEN_TIMEOUT)
        go(b, conn, {"SEC-AAA": D(10)})
        assert journal.load_commands(conn, DEPLOY)[0].state is S.UNKNOWN

        resolved = run(executor.resolve_outstanding(
            broker=b, conn=conn, deployment=DEPLOY))
        assert [c.state for c in resolved] == [S.ACKNOWLEDGED]
        assert journal.load_commands(conn, DEPLOY)[0].state is S.ACKNOWLEDGED

    def test_a_command_that_NEVER_LANDED_remains_UNKNOWN(self, conn):
        b = broker()
        b.schedule_submit(F.NEVER_RECEIVED)
        go(b, conn, {"SEC-AAA": D(10)})

        resolved = run(executor.resolve_outstanding(
            broker=b, conn=conn, deployment=DEPLOY))
        assert [c.state for c in resolved] == [S.UNKNOWN]
        assert journal.in_flight_commands(conn, DEPLOY) == resolved

    def test_absence_does_not_authorize_a_replacement_under_a_new_plan(self, conn):
        b = broker()
        b.schedule_submit(F.NEVER_RECEIVED)
        go(b, conn, {"SEC-AAA": D(10)})
        original = journal.load_commands(conn, DEPLOY)[0]
        run(executor.resolve_outstanding(broker=b, conn=conn, deployment=DEPLOY))

        result = go(b, conn, {"SEC-AAA": D(10)}, p=plan(plan_id="plan-2"))
        assert result.submitted == ()
        retained = journal.load_commands(conn, DEPLOY)
        assert len(retained) == 1
        assert retained[0].state is S.UNKNOWN
        assert retained[0].client_key == original.client_key
        assert sum(call.startswith("submit:") for call in b.calls) == 1

    def test_a_completed_book_asks_for_nothing_further(self, conn):
        b = broker()
        result = go(b, conn, {"SEC-AAA": D(10)})
        b.fill(result.submitted[0].client_key)

        again = go(b, conn, {"SEC-AAA": D(10)}, p=plan(plan_id="plan-2"))
        assert again.submitted == () and not again.refused


# ── the unlevered envelope, ENFORCED ─────────────────────────────────────────

class TestTheUnleveredEnvelopeIsEnforcedNotDocumented:
    """`project`'s docstring said the weights "sum to at most 1". Nothing
    checked it, and nothing downstream could.

    ```text
    A 40%  B 40%  C 40%   exposure 1.0   ->  ~120% of NAV in equities
    ```

    `_assert_executable` at the execution gate sees the exposure scalar and the
    sign of each quantity. It has no NAV and no marks, so it cannot re-derive
    aggregate notional even in principle — this function is the last place the
    arithmetic exists, which makes it where the envelope has to hold.

    "Wealth Core always produces sane weights" is an assumption about another
    component. This is the membrane; its job is to disbelieve.
    """

    MARKS = {"A": D(10), "B": D(10), "C": D(10)}

    def project(self, weights, **kw):
        kw.setdefault("exposure", D(1))
        kw.setdefault("nav", D("10000"))
        kw.setdefault("marks", self.MARKS)
        return PJ.project(shadow_weights=weights, **kw)

    def test_120_percent_REFUSES(self):
        with pytest.raises(PJ.ProjectionRefused) as e:
            self.project({"A": D("0.4"), "B": D("0.4"), "C": D("0.4")})
        assert "leverage" in str(e.value).lower()

    def test_100_point_0001_percent_REFUSES(self):
        """The boundary is the interesting part of a bound. No tolerance is
        deliberate: 25 slots at 4% is exactly 1 in Decimal, so a legitimate
        shadow never needs slack, and a gate with an epsilon is a gate whose
        real limit is the epsilon."""
        with pytest.raises(PJ.ProjectionRefused):
            self.project({"A": D("1.000001")})

    def test_exactly_100_percent_is_ALLOWED(self):
        """Without this the guard could pass by refusing everything — and the
        certified book IS 25 x 4% = exactly 1."""
        p = self.project({"A": D("0.5"), "B": D("0.5")})
        assert p.invested_notional == D("10000")

    def test_the_certified_25_slot_book_at_4_percent_passes(self):
        weights = {f"S{i:02d}": D("0.04") for i in range(25)}
        marks = {k: D(10) for k in weights}
        p = PJ.project(shadow_weights=weights, exposure=D(1), nav=D("10000"),
                      marks=marks)
        assert sum(weights.values()) == D(1)
        assert len(p.quantities) == 25

    def test_a_NEGATIVE_weight_refuses_rather_than_vanishing(self):
        """The worst of the set, because it was silently ABSORBED. A negative
        weight produced a non-positive quantity, hit `qty <= 0: continue`, and
        disappeared — a short leg from a malformed shadow dropped on the way to
        the broker rather than stopping the appliance."""
        with pytest.raises(PJ.ProjectionRefused) as e:
            self.project({"A": D("0.9"), "B": D("-0.2")})
        assert "LONG ONLY" in str(e.value)

    def test_a_single_weight_above_1_refuses(self):
        with pytest.raises(PJ.ProjectionRefused):
            self.project({"A": D("1.5"), "B": D("-0.5")})

    @pytest.mark.parametrize("bad", ["NaN", "Infinity", "-Infinity", "sNaN"])
    def test_a_NON_FINITE_weight_refuses(self, bad):
        """`isinstance(x, Decimal)` is true for all of these. `Decimal("NaN")
        < 0` RAISES rather than returning False, and Infinity passes a range
        check and yields an infinite target notional — so a bounds check
        written without a finiteness test has two holes."""
        with pytest.raises((PJ.ProjectionRefused, ArithmeticError)):
            self.project({"A": D(bad)})

    @pytest.mark.parametrize("field,bad", [
        ("exposure", "NaN"), ("exposure", "Infinity"),
        ("nav", "NaN"), ("nav", "Infinity"), ("lot", "NaN"), ("lot", "0"),
        ("lot", "-1"),
    ])
    def test_a_NON_FINITE_or_impossible_scalar_refuses(self, field, bad):
        kw = {"exposure": D(1), "nav": D("10000"), "marks": self.MARKS}
        kw[field] = D(bad)
        with pytest.raises((PJ.ProjectionRefused, ArithmeticError)):
            PJ.project(shadow_weights={"A": D("0.5")}, **kw)

    @pytest.mark.parametrize("bad", ["NaN", "Infinity"])
    def test_a_NON_FINITE_mark_is_UNPRICED_not_a_price(self, bad):
        """Corrupt evidence about what a share is worth. The existing machinery
        for that names the security rather than guessing, and that is the right
        answer here too — Infinity passes `> 0` and silently yields a zero
        quantity, which reads as "we chose not to hold it"."""
        p = PJ.project(shadow_weights={"A": D("0.5"), "B": D("0.5")},
                      exposure=D(1), nav=D("10000"),
                      marks={"A": D(bad), "B": D(10)})
        assert "A" in p.unpriced
        assert "A" not in p.quantities

    def test_exposure_still_scales_a_LEGAL_book(self):
        """The envelope must not have broken the thing it guards."""
        p = self.project({"A": D("0.5"), "B": D("0.5")}, exposure=D("0.55"))
        assert p.invested_notional == D("5500")


# Execution/scheduling composition under this existing simulator owner.
# Current-profile source, authority and service composition have separate GO CI.
def test_close_holiday_idle_partial_unknown_restart_open_and_early_close(conn):
    from sentinel.automation import schedule
    from sentinel.automation.model import AutomationConfig
    from sentinel.execution import reconcile
    from sentinel.feed import store

    timing = schedule.for_decision_session('2026-11-25', AutomationConfig())
    assert timing.effective_session == date(2026, 11, 27)
    assert timing.execution_close_at.hour == 18  # 13:00 New York early close.
    b = broker()
    opening = replace(plan(effective=timing.effective_session, plan_id='close-open'),
        decision_session=date(2026, 11, 25), target_basket={'SEC-AAA': D(10)})
    executor.adopt_plan(conn, opening)
    idle = asyncio.run(reconcile.reconcile(broker=b, conn=conn, binding=None, deployment=DEPLOY))
    assert idle.observation is not None and not journal.load_commands(conn, DEPLOY)
    assert not any(call.startswith('submit:') for call in b.calls)
    conn.rollback()

    def execute(connection, selected, today):
        return asyncio.run(executor.execute_session(broker=b, conn=connection,
            deployment=DEPLOY, plan=selected, instruments=INSTRUMENTS, today=today))

    b.schedule_submit(F.ACCEPT_THEN_TIMEOUT)
    opened = execute(conn, opening, timing.effective_session)
    assert len(opened.submitted) == 1 and opened.submitted[0].state is S.UNKNOWN
    key = opened.submitted[0].client_key
    conn.rollback()
    dsn = conn.info.dsn
    # A replacement process sees the same durable command identity and the
    # external broker's partial fill; it must not send a replacement purchase.
    restarted = store.connect(dsn)
    try:
        b.fill(key, '4')
        recovered = execute(restarted, opening, timing.effective_session)
        assert recovered.submitted == ()
        command = journal.load_commands(restarted, DEPLOY)[0]
        assert command.client_key == key and command.state is S.PARTIALLY_FILLED
        b.fill(key)
        assert execute(restarted, opening, timing.effective_session).submitted == ()
        assert journal.load_commands(restarted, DEPLOY)[0].state is S.FILLED
        restarted.rollback()

        following = schedule.for_decision_session('2026-11-27', AutomationConfig())
        assert following.effective_session == date(2026, 11, 30)
        closing = replace(opening, plan_id='early-close-next',
            decision_session=date(2026, 11, 27), effective_session=following.effective_session,
            target_basket={'SEC-AAA': D(5)})
        executor.adopt_plan(restarted, closing)
        reduced = execute(restarted, closing, date(2026, 11, 27))
        assert len(reduced.submitted) == 1
        assert reduced.submitted[0].side.value == 'SELL' and reduced.submitted[0].quantity == D(5)
        assert len([call for call in b.calls if call.startswith('submit:')]) == 2
        assert len(journal.load_commands(restarted, DEPLOY)) == 2
    finally:
        restarted.rollback()
        restarted.close()
