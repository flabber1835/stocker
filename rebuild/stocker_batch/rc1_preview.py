"""Build a non-dispatchable preview for testing the PAPER execution boundary."""

from hashlib import sha256

from . import paper_coordination, postgres, rc1_targets
from .execution import OpeningPlan
from .paper_open import QualificationPlan
from .planning import PlanningRefused


def preview(db, closing_day, account: rc1_targets.Account, *, bind_account: bool):
    return _compile(rc1_targets.propose(db, closing_day, account), bind_account=bind_account)


def _compile(proposal, *, bind_account):
    rows = proposal["legs"]
    sizes = {r["symbol"]: r["shares"] for r in rows if "shares" in r}
    buys = {r["symbol"]: r["notional"] for r in rows if "notional" in r}
    if len(sizes.keys() | buys.keys()) != len(rows) or sizes.keys() & buys.keys():
        raise PlanningRefused("RC1_PREVIEW_AMBIGUOUS", "One account leg per symbol is required")
    plan = OpeningPlan(target_session=proposal["session"], exits=sizes, buys=buys)
    key = sha256(b"rc1-paper-preview-1\0" + postgres.canonical_json(proposal)).hexdigest()
    saved = dict(request_id=key, status="preview", proposal=proposal, plan=plan.model_dump(mode="json"))
    return QualificationPlan(saved, plan, bind_account, None)


def verified_legs(coordinator, account_id, session, selected, approval_id):
    approval = paper_coordination.find_approval(coordinator, approval_id)
    if not approval or not paper_coordination.approval_matches(approval, selected.saved, account_id, session):
        return None
    proposal = selected.saved["proposal"]
    rebuilt = _compile(proposal, bind_account=selected.bind_account)
    if (rebuilt != selected or list(rebuilt.plan.buys) != list(selected.plan.buys)
            or proposal["account"]["account"] != str(account_id) or selected.plan.target_session != session):
        return None
    return {leg["symbol"]: leg for leg in proposal["legs"]}
