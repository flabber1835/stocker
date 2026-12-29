"""Confirm the reviewed prices before supervised PAPER approval and opening."""

from decimal import Decimal

from . import paper_orders, rc1_paper_inputs, rc1_supervised
from .alpaca_paper import PaperReadBlocked
from .planning import PlanningRefused, closing_calendar


def verify(account, proposal, client):
    if account.price_session is not None:
        if account.recover_from or account.reduce_only:
            raise PaperReadBlocked("RC1_RECOVERY_UNPROVEN")
    elif not account.recover_from and not account.migration:
        if not account.reduce_only or Decimal(proposal["exposure"]) != Decimal("0.55"):
            return
        # A bad price can turn a proportional sale into an apparent full exit.
        try:
            prior = Decimal(proposal["basis"]["exposure"])
        except (KeyError, TypeError, ArithmeticError):
            raise PaperReadBlocked("RC1_RECOVERY_UNPROVEN") from None
        if prior == Decimal("0.55"):
            return
        if prior != 1:
            raise PaperReadBlocked("RC1_RECOVERY_UNPROVEN")

    handover = (account.migration is not None and account.migration.mode == "handover"
                and account.price_session == account.migration.close)
    quiet = False
    if proposal.get("aegis_paper") == "continuation/1":
        from . import aegis_quiet
        quiet = type(client) is aegis_quiet.Reads
    if quiet:
        client.validate(account, proposal)
        deadline = client.clock()
    else:
        deadline = rc1_supervised._deadline(account.session, handover_read=handover)
        opened = closing_calendar(account.session).session_open(account.session).to_pydatetime()
        try:
            rc1_paper_inputs._check_clock(client, account.session, opened, resize=True, handover_read=handover)
        except (ValueError, TypeError, KeyError):
            raise PaperReadBlocked("PAPER_MARKET_NOT_OPEN_FOR_SESSION") from None
    if account.price_session is not None:
        # The planning read reconstructed the proposal from the pinned capture.
        valuation = proposal.get("valuation", {})
        if (valuation.get("source") != "prior-close-v1" or valuation.get("session") != str(account.price_session)
                or proposal.get("account") != account.model_dump(mode="json")
                or account.quotes.keys() != account.assets.keys()):
            raise PaperReadBlocked("RC1_OPENING_PRICES_CHANGED")
        if paper_orders.past_deadline(deadline):
            raise PaperReadBlocked("PAPER_MARKET_WINDOW_ELAPSED")
        return
    try:
        raw = rc1_paper_inputs._opening_prices(account.assets, opened)
        prices = {name: Decimal(value) for name, value in raw.items()}
    except PlanningRefused as error:
        raise PaperReadBlocked(error.reason) from None
    except (ValueError, TypeError, KeyError, ArithmeticError):
        raise PaperReadBlocked("RC1_OPENING_PRICES_INCOMPLETE") from None
    if paper_orders.past_deadline(deadline):
        raise PaperReadBlocked("PAPER_MARKET_WINDOW_ELAPSED")
    if prices != account.quotes:
        raise PaperReadBlocked("RC1_OPENING_PRICES_CHANGED")
