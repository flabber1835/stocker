"""Compare independent Aegis Max replays and cash-only rehearsals without broker access."""

from decimal import Decimal, localcontext
from uuid import UUID

from stocker_batch import aegis_books as books, aegis_journal as ledger, aegis_max as am
from stocker_batch import aegis_max_execution, rc1_targets
from stocker_batch.aegis_books import require
from stocker_batch.v3_allocation import BILL


_SIMULATED = UUID(int=13)


def _inspect(tip, controller):
    """Use the replayed controller for each helper's vote, including on a roster change."""
    require(type(tip) is ledger.Verified and type(controller) is am.Controller
            and type(tip.reading) is am.Reading and controller.native is not None)
    reading, state = tip.reading, tip.state
    require(reading.session == controller.native.session and reading.voters == am.SEATS
            and reading.target == controller.target and reading.exposure == controller.weight
            and reading.level == controller.level and reading.peer_active == bool(controller.remaining)
            and state["context"]["session"] == state["session"] and state["spy"][-1] == controller.index[-1])
    books.validate(state, controller)
    ballot = ledger._ballot(controller, reading)
    portfolios = state["books"]
    main = portfolios[books.MAIN].book
    # Preserve dictionary order. The previous leader basket is used in float summation.
    return dict(session=str(reading.session), next_open=str(reading.next_open), lineage=tip.lineage,
                books=len(portfolios), warming=sum(h.prior < am.MATURITY for h in controller.helpers),
                holdings=len(main.holdings), entries=len(main.entries),
                lots=sum(len(books.lots(p.book)) for p in portfolios.values()),
                claims=sum(len(p.book.claims) for p in portfolios.values()),
                groups=sum(len(p.groups) for p in portfolios.values()),
                voters=len(ballot), affected=sum(ballot.values()), warned=reading.warned,
                exposure=reading.exposure, target=reading.target,
                ballot_sha256=ledger.digest(ledger.encode(ballot)),
                decision_sha256=ledger.digest(ledger.encode(ledger.decision(reading))),
                state_sha256=ledger.digest(ledger.serialize(state)))


def _rehearse(tip, cash, bill):
    state, reading = tip.state, tip.reading
    ids = {lot.security_id for lot in books.lots(state["books"][books.MAIN].book)}
    assets, prices = {BILL: bill}, {BILL: str(state["context"]["bil_close"])}
    for key, value in state["assets"].items():
        if value["sid"] in ids:
            name = value["ticker"]
            require(name not in assets)
            assets[name], prices[name] = UUID(key), str(value["raw"])
    require(len(set(assets.values())) == len(assets) == len(ids) + 1)
    account = rc1_targets.Account(account=_SIMULATED, session=str(reading.next_open),
                                  price_session=str(reading.session), cash=str(cash), prior_equity=str(cash),
                                  balances={}, assets=assets, quotes=prices)
    terms = dict(multiplier=Decimal(1), buying_power=cash)
    preview = tip.preview(account, expected_account=_SIMULATED, prior_exposure=None, bill_id=bill, **terms)
    plan = aegis_max_execution.funding(preview, expected_digest=preview.digest, account=account, **terms)
    gross = preview.plan
    require(gross.target_session == plan.target_session == reading.next_open
            and not gross.exits and not plan.exits and plan.buys
            and plan.buys.keys() <= gross.buys.keys()
            and all(0 < amount <= gross.buys[name] for name, amount in plan.buys.items()))
    with localcontext() as ctx:
        ctx.prec = 64
        purchases = sum(plan.buys.values())
        require(purchases <= cash)
        return dict(cash=str(cash), legs=len(plan.buys), total_budget=str(purchases),
                    bill_budget=str(plan.buys.get(BILL, 0)), unallocated=str(cash - purchases),
                    preview_sha256=preview.digest, funded_sha256=ledger.digest(plan.model_dump_json().encode()))


def compare(old, new, *, cash: Decimal, bill: UUID, old_controller, new_controller) -> dict:
    """Fail on any divergence. Return only redacted counts, decisions and evidence digests."""
    require(isinstance(cash, Decimal) and cash.is_finite() and cash > 0
            and type(bill) is UUID and bill.int and bill != _SIMULATED
            and old is not new and old.state is not new.state and old_controller is not new_controller)
    before = _inspect(old, old_controller)
    after = _inspect(new, new_controller)
    require(before == after and vars(old_controller) == vars(new_controller))
    simulation = _rehearse(old, cash, bill)
    require(simulation == _rehearse(new, cash, bill))
    return dict(after, simulation=simulation)
