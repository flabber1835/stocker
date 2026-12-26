"""Bind Testudo's fractional opening preview to read-only PAPER verification."""

from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from time import monotonic
from uuid import UUID

from psycopg.errors import LockNotAvailable, QueryCanceled
from psycopg.pq import TransactionStatus

from . import disputes, execution, rc1_budget, testudo_account as inventory, testudo_execution as sizing
from .alpaca_paper import REQUEST_TIMEOUT, PaperClient, PaperReadBlocked
from .rc1_targets import Account
from .testudo_daily import Snapshot
from .testudo_scaling import Mark
from .wealth_v3 import Market


@dataclass(frozen=True, repr=False)
class Receipt:
    approval_id: str
    expected_digest: str


@dataclass(frozen=True, repr=False)
class Result:
    proposal: sizing.Proposal
    funded: execution.OpeningPlan | None


def _require(condition):
    if not condition:
        raise PaperReadBlocked("TESTUDO_VALIDATION_UNAVAILABLE")


class _Budget(rc1_budget.OpeningBudget):
    def __init__(self):
        super().__init__()
        self.deadline = monotonic() + 120

    def require_available(self):
        super().require_available()
        _require(monotonic() + REQUEST_TIMEOUT <= self.deadline)


@contextmanager
def _bounded(client):
    _require(client.opening_budget is None)
    client.opening_budget = budget = _Budget()
    try:
        yield
        _require(monotonic() < budget.deadline)
    except (LockNotAvailable, QueryCanceled):
        raise PaperReadBlocked("TESTUDO_VALIDATION_UNAVAILABLE") from None
    finally:
        client.opening_budget = None


@contextmanager
def _guard(db, client, expected_account, expected_bill):
    _require(isinstance(client, PaperClient) and isinstance(expected_account, UUID) and expected_account.int
             and client.account_id == expected_account and isinstance(expected_bill, UUID) and expected_bill.int
             and db.info.transaction_status == TransactionStatus.IDLE)
    with _bounded(client), db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED, READ ONLY")
        # In pg_settings zero disables the timeout. Keep stricter session limits.
        limits = db.execute("""
            SELECT set_config(name, least(nullif(setting::bigint, 0), cap)::text, true)
            FROM pg_settings JOIN (VALUES ('lock_timeout', 1000), ('statement_timeout', 10000))
                AS limits(name, cap) USING (name)
            WHERE unit = 'ms'
        """).fetchall()
        _require(len(limits) == 2)
        _require(db.execute(f"""
            SELECT {execution.PAPER_INITIALIZED_SQL} AND NOT ({execution.SIMULATOR_SQL})
               AND to_regnamespace('testudo_research') IS NULL
        """).fetchone()[0])
        bound = db.execute(f"SELECT account_id FROM {execution.PAPER_ACCOUNT}").fetchall()
        _require(bound in ([], [(expected_account,)]))
        _require(db.execute("SELECT pg_try_advisory_xact_lock(%s, %s)", execution.ACCOUNT_LOCK).fetchone()[0])
        for key in (disputes.LOCAL_REPORT_LOCK, disputes.REVIEW_LOCK):
            _require(db.execute("SELECT pg_try_advisory_xact_lock_shared(%s, %s)", key).fetchone()[0])
        yield dict(expected_account=expected_account, expected_bill=expected_bill)


def _fund(proposal, verified, digest):
    return sizing.funding(proposal, expected_digest=digest, account=verified.account,
                          multiplier=verified.multiplier, buying_power=verified.buying_power)


def validate(db, client: PaperClient, snapshot: Snapshot, market: Market, marks: dict[str, Mark],
             account: Account, *, expected_account: UUID, expected_bill: UUID, shadow_nav: Decimal,
             previous: Receipt | None = None) -> Result:
    """Use only a fully reconciled observation. Leave sale-dependent funding unresolved."""
    with _guard(db, client, expected_account, expected_bill) as pins:
        if previous is None:
            verified = inventory.first(db, client, account, **pins)
        else:
            verified = inventory.continuation(db, client, account, **pins, approval_id=previous.approval_id,
                                              expected_digest=previous.expected_digest)
        proposal = sizing.prepare(snapshot, market, marks, verified.account, expected_account=expected_account,
                                  shadow_nav=shadow_nav, prior_exposure=verified.prior_exposure,
                                  multiplier=verified.multiplier, buying_power=verified.buying_power)
        return Result(proposal, None if proposal.plan.exits else _fund(proposal, verified, proposal.digest))


def posted(db, client: PaperClient, proposal: sizing.Proposal, *, expected_account: UUID,
           expected_bill: UUID, receipt: Receipt) -> execution.OpeningPlan:
    """Only the exact approved sale prefix can support a mixed or band funding preview."""
    _require(proposal.digest == receipt.expected_digest)
    with _guard(db, client, expected_account, expected_bill) as pins:
        verified = inventory.sale_proceeds(db, client, **pins, session=proposal.plan.target_session,
                                           approval_id=receipt.approval_id, expected_digest=receipt.expected_digest)
        return _fund(proposal, verified, receipt.expected_digest)
