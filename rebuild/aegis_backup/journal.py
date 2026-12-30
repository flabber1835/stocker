"""Check the restored execution journal without binding, approving or submitting anything."""

from datetime import timedelta
from decimal import Decimal
from pathlib import Path
import re
from uuid import UUID

from aegis_backup.capture import read_json
from deploy import aegis_cold_switch as switch, aegis_paper_host as host
from stocker_batch import aegis_continuation as continuation, aegis_journal as log
from stocker_batch import aegis_evidence, aegis_paper, disputes, execution, paper_coordination as coord
from stocker_batch import rc1_account_basis, rc1_approval, rc1_fractional_history, rc1_opening_cash
from stocker_batch import rc1_reconcile, rc1_resolution, rc1_targets
from stocker_batch.aegis_books import require
from stocker_batch.planning import closing_calendar, decimal_text
from stocker_batch.v3_allocation import BILL


def mandate(folder, digest):
    path = folder / "mandate.json"
    require(log.digest(log.read(path)) == digest)
    data = read_json(path)
    account, bill = UUID(data["paper"]), UUID(data["bill"])
    require(account.int and bill.int and account != bill and re.fullmatch("[a-f0-9]{64}", data["collector"]))
    require(data == dict(mode=host.RECURRING, revision=switch.PAPER, app=switch.PAPER_APP,
                         collector=data["collector"], paper=str(account), bill=str(bill),
                         first=str(host.DAY), last=None, cash="124999.68"))
    return aegis_paper.Mandate(account, bill, host.DAY, host.CALENDAR_END - timedelta(days=1),
                               Decimal(data["cash"]), recurring=True)


def _sessions(rows, mandate, reading):
    require(rows and rows[-1][0] in (reading.session, reading.next_open))
    last = rows[-1][0]
    require(mandate.first <= last <= mandate.last)
    days = closing_calendar(last).sessions_in_range(mandate.first, last)
    require([r[0] for r in rows] == [day.date() for day in days])
    require(all(account == mandate.paper and verified and clean for _, _, account, verified, clean in rows))
    return last


def _approval(history, mandate, day, selected, previous):
    prior = closing_calendar(day).previous_session(day).date()
    path = history / f"{prior}.json"
    row = read_json(path)
    saved = selected.saved
    terms = saved["proposal"]
    account = terms["account"]
    first = day == mandate.first
    require(saved["status"] == "rc1_supervised" and selected.plan.target_session == day
            and saved["reviewed_close"] == str(prior) == row["session"]
            and terms["session"] == str(day) == row["decision"]["next_open"]
            and terms["aegis_paper"] == ("formation/1" if first else "continuation/1")
            and terms["aegis_series"] == continuation.series(mandate)
            and terms.get("aegis_parent") == previous and first == (previous is None)
            and terms["request_id"] == log.digest(log.read(path))
            and terms["predecessor"] == row["previous"]
            and re.fullmatch("[a-f0-9]{64}", terms["testudo_origin"])
            and terms["exposure"] == decimal_text(Decimal(str(row["decision"]["target"])))
            and account["account"] == str(mandate.paper) and account["assets"][BILL] == str(mandate.bill)
            and terms["valuation"] == dict(source="prior-close-v1", session=str(prior), capture=row["receipt"]))
    if first:
        require(Decimal(account["cash"]) == mandate.cash and not account["balances"])
    return saved["request_id"]


def _grants(records, receipts):
    markers = [r["max_completion"] for r in receipts if "max_completion" in r]
    if not markers and not any(records.glob("max-consumed-*.json")):
        return
    require(len(markers) == 18)
    first = None
    for permit, count in ((aegis_evidence._PERMIT, 10), (aegis_evidence._PERMIT2, 8)):
        path = records / f"max-consumed-{permit}.json"
        grant = read_json(path)
        require(grant["permit"] == permit and grant["day"] == str(host.DAY)
                and grant.get("first_consumed") == first)
        require(sum(m["start"] == grant["start"] and m["session"] == grant["day"]
                    and aegis_evidence._digest({k: v for k, v in m.items() if k != "start"}) == permit
                    for m in markers) == count)
        first = log.digest(log.read(path))


def _identities(db, requests, records):
    receipts = [row[0] for row in db.execute(f"SELECT result FROM {execution.INTENTS}")]
    require(all(r["status"] == "reconciled" and r["broker_status"] == "filled"
                and r["plan_request_id"] in requests and r["broker_order_id"] for r in receipts))
    require(rc1_reconcile.distinct_orders(receipts)
            and len({r["client_order_id"] for r in receipts}) == len(receipts)
            and db.execute(f"SELECT count(*) FROM {coord.CLAIMS}").fetchone() == (len(receipts),))
    require(all(key in requests for key, in db.execute(f"SELECT plan_request_id FROM {execution.PREFLIGHT}")))
    _grants(records, receipts)
    return len(receipts)


def _basis(db, selected):
    terms = selected.saved["proposal"]
    account = rc1_targets.Account.model_validate(terms["account"])
    require(not (account.recover_from or account.reduce_only or account.migration))
    if terms["aegis_paper"] == "formation/1":
        require(not account.balances and not account.cash_review and not account.max_delivery
                and not account.max_rights and account.fractional_history is None)
        return
    # Verify only historical inventory. New purchase admission would require
    # today's issuer reference and cannot establish historical holdings.
    prior = closing_calendar(account.session).previous_session(account.session).date()
    approval = coord.find_session_approval(db, account.account, prior)
    require(approval is not None)
    key = approval.approval_id
    parent = rc1_approval.load(db, account.account, prior, key)
    require(terms["aegis_parent"] == parent.saved["request_id"])
    rc1_account_basis.continuation(db, account, prior, parent, key, None, None)
    require(account.fractional_history == rc1_fractional_history.verified(db, parent, key))
    if account.cash_review:
        rc1_opening_cash.basis(db, account)


def verify(db, folder, binding, reading, *, history: Path | None = None):
    """Use a detached replay when supplied. Grants always belong to the account."""
    if history is None:
        history = folder / "history"
    bound, pending = rc1_approval.journal_state(db, binding.paper)
    require(bound and not pending and coord.dedicated(db))
    rows = db.execute(f"""
        SELECT target_session, approval_id, account_id, isfinite(rc1_verified_at),
               rc1_review IS NULL AND rc1_cash_digest IS NULL
        FROM {coord.APPROVALS} ORDER BY target_session
    """).fetchall()
    last = _sessions(rows, binding, reading)
    require(not disputes.paper_held(db, db, reading.next_open))
    previous, requests = None, set()
    for day, key, *_ in rows:
        selected = rc1_approval.load(db, binding.paper, day, key)
        previous = _approval(history, binding, day, selected, previous)
        _basis(db, selected)
        require(previous and previous not in requests)
        requests.add(previous)
        # Proves the claim sequence, fills and cash, including the explicit
        # no-trade receipt when the approved plan has no legs.
        cash, positions = rc1_resolution.closing(db, selected, key)
    count = _identities(db, requests, folder / "records")
    require(cash >= 0 and all(shares > 0 for shares in positions.values()))
    return dict(opening=str(last), approvals=len(rows), orders=count, positions=len(positions))
