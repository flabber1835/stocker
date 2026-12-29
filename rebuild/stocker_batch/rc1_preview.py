"""Build a non-dispatchable preview for testing the PAPER execution boundary."""

from datetime import date
from hashlib import sha256

from . import paper_coordination, postgres, rc1_funding, rc1_posted, rc1_targets
from .alpaca_paper import PaperReadBlocked
from .execution import OpeningPlan
from .qualification_plan import QualificationPlan
from .planning import PlanningRefused


def preview(db, closing_day, account: rc1_targets.Account, *, bind_account: bool):
    return _compile(rc1_targets.propose(db, closing_day, account), bind_account=bind_account)


def _current(db, closing_day, account: rc1_targets.Account):
    """Read the current panel here, including for a formation without continuing identities."""
    proposal, capture = rc1_targets._propose(db, closing_day, account, require_panel=True)
    return _compile(proposal, bind_account=False).saved, capture


def _compile(proposal, *, bind_account):
    if bind_account and "aegis_max" in proposal:
        raise PlanningRefused("AEGIS_MAX_PREVIEW_ONLY", "Aegis Max cannot bind an account")
    rows = proposal["legs"]
    sizes = {r["symbol"]: r["shares"] for r in rows if "shares" in r}
    buys = {r["symbol"]: r["notional"] for r in rows if "notional" in r}
    if len(sizes.keys() | buys.keys()) != len(rows) or sizes.keys() & buys.keys():
        raise PlanningRefused("RC1_PREVIEW_AMBIGUOUS", "One account leg per symbol is required")
    plan = OpeningPlan(target_session=proposal["session"], exits=sizes, buys=buys)
    if "testudo_band" in proposal and proposal.get("funding") != rc1_posted.POLICY:
        raise PlanningRefused("RC1_PREVIEW_MISMATCH", "Testudo rebalances require posted proceeds")
    if proposal.get("funding") == rc1_posted.POLICY:
        try:
            rc1_posted.validate(proposal, plan.buys)
        except PaperReadBlocked:
            raise PlanningRefused("RC1_PREVIEW_MISMATCH", "Check the gross budgets and purchase order") from None
    elif "funding" in proposal and (proposal["funding"] != rc1_funding.POLICY or not sizes or not buys
                                   or any(n * 100 % 1 for n in plan.buys.values())):
        raise PlanningRefused("RC1_PREVIEW_MISMATCH", "Check the reviewed maximum purchase amounts")
    key = sha256(b"rc1-paper-preview-1\0" + postgres.canonical_json(proposal)).hexdigest()
    saved = dict(request_id=key, status="preview", proposal=proposal, plan=plan.model_dump(mode="json"))
    return QualificationPlan(saved, plan, bind_account, None)


def supervised(reviewed, close: date):
    """Give a reviewed opening a distinct identity from its rehearsal."""
    return _supervised(reviewed, close)


def _supervised(reviewed, close, *, original=None):
    if "aegis_max" in reviewed["proposal"]:
        raise PlanningRefused("AEGIS_MAX_PREVIEW_ONLY", "Aegis Max cannot enter a supervised session")
    migration = reviewed["proposal"]["account"].get("migration")
    if migration is not None and migration.get("mode") != "handover":
        raise PlanningRefused("RC1_MIGRATION_REHEARSAL", "A rehearsal cannot authorize trading")
    if original is None:
        original = _compile(reviewed["proposal"], bind_account=False)
    if original.saved != reviewed:
        raise PlanningRefused("RC1_PREVIEW_MISMATCH", "Review the exact current proposal")
    material = ["rc1-supervised/1", str(close), reviewed["request_id"]]
    key = sha256(postgres.canonical_json(material)).hexdigest()
    saved = dict(reviewed, request_id=key, reviewed_close=str(close),
                 preview_digest=reviewed["request_id"], status="rc1_supervised")
    return QualificationPlan(saved, original.plan, False, None)


def verified_legs(coordinator, account_id, session, selected, approval_id):
    approval = paper_coordination.find_approval(coordinator, approval_id)
    return approved_legs(approval, account_id, session, selected)


def approved_legs(approval, account_id, session, selected):
    """Revalidate the exact stored approval, including its nonce and ordered legs."""
    if not approval or not paper_coordination.approval_matches(approval, selected.saved, account_id, session):
        return None
    proposal = selected.saved["proposal"]
    if "aegis_max" in proposal:
        return None
    rebuilt = _compile(proposal, bind_account=selected.bind_account)
    if selected.saved.get("status") == "rc1_supervised":
        rebuilt = _supervised(rebuilt.saved, date.fromisoformat(selected.saved["reviewed_close"]), original=rebuilt)
    if (rebuilt != selected or list(rebuilt.plan.buys) != list(selected.plan.buys)
            or proposal["account"]["account"] != str(account_id) or selected.plan.target_session != session):
        return None
    return {leg["symbol"]: leg for leg in proposal["legs"]}
