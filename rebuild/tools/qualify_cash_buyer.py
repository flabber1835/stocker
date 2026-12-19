"""Retrospective studies only. No online source, active reader or publication path."""

from collections import Counter
from dataclasses import replace
from datetime import date
from decimal import Decimal
from math import isfinite
from pathlib import Path

from stocker_batch import postgres, rc1_action_index, rc1_actions, rc1_buyer_evidence, rc1_cash_continuity
from stocker_batch import rc1_cold_start as cold, rc1_formation as formation, rc1_formation_inputs as inputs
from stocker_batch import alpaca_paper, rc1_evidence, rc1_history, rc1_reference
from stocker_batch.alpaca_data import action_window
from stocker_batch.planning import PlanningRefused, closing_calendar, session_input


STUDY = "retrospective-cash-buyer-1"
ORIGIN_STUDY = "retrospective-cash-buyer-2"


def _invalid():
    return PlanningRefused("RC1_BUYER_SCOPE_UNPROVEN", "Review cash buyer roles, identity and both sessions")


def _interval(panel, key, day, *, study=STUDY):
    """Panel creation has checked dated listing evidence and each primary auction."""
    stock = panel.stocks[key]
    first_return = 260 if study == ORIGIN_STUDY else 300
    if (study not in (STUDY, ORIGIN_STUDY) or day not in panel.days[first_return:]
            or len(stock.bars) != len(panel.days)):
        raise _invalid()
    end = panel.days.index(day)
    prior = panel.days[end - 1]
    if (stock.first > prior or prior != closing_calendar(day).previous_session(day).date()
            or str(stock.asset.asset_id) != key or panel.events.get((day, key))
            or (day, key) in panel.continuing):
        raise _invalid()
    before, today = stock.bars[end - 1:end + 1]
    for when, bar in ((prior, before), (day, today)):
        if (not bar or bar.session != when or not all(
                x and isfinite(x) and x > 0 for x in (bar.raw_close, bar.signal_close, bar.volume))):
            raise _invalid()
    # Existing leadership code also checks this at consumption against the saved mark.
    ratio = (today.signal_close / float(today.raw_close)) / (before.signal_close / float(before.raw_close))
    if not isfinite(ratio) or abs(ratio - 1) > rc1_history.TOLERANCE:
        raise _invalid()
    return prior


def _original(root, last, asset, code):
    """An absent file can be supplemented. A conflicting saved answer cannot."""
    path = rc1_cash_continuity.lookup_path(root, code)
    if path.exists():
        answer = inputs._load(path).get("response")
        if not rc1_evidence.matches(answer, asset, code) or {"error", "errors"} & answer.keys():
            raise _invalid()
    request = (alpaca_paper.PAPER_ORIGIN, "/v2/assets/" + code, None)
    for directory in ("event-links", "reference"):
        reader = rc1_reference.Reader(root / directory, last, None, None)
        _, path = reader.location(*request)
        if path.exists():
            answer = reader.read(*request)
            if (not rc1_evidence.matches(answer, asset, code)
                    or "error" in answer or "errors" in answer):
                raise _invalid()


def _scope(index, row, day, prior, fingerprint, previous):
    index.require_complete_roles(day)
    index.require_complete_roles(prior)
    ticker, code = row["acquirer_symbol"], row["acquirer_cusip"]
    for party in ("acquirer", "acquiree"):
        matches = index.related(day, row[party + "_symbol"], row[party + "_cusip"])
        if (len(matches) != 1 or matches[0].kind != "cash_mergers"
                or matches[0].fingerprint != fingerprint):
            raise _invalid()
    # A different listing under the same name, or a second name under the same
    # code, cannot establish a continuous pair. Never bridge a rename.
    known = {rc1_actions.fingerprint(kind, record) for kind, record, matched in previous
             if matched is True and kind == "cash_dividends"}
    adjacent = index.related(prior, ticker, code)
    if len(previous) != len(known) or known != {e.fingerprint for e in adjacent}:
        raise _invalid()
    for event in adjacent:
        if event.kind != "cash_dividends" or any(
                p.symbol != ticker or p.cusip != code or
                (p.isin and p.isin.startswith("US") and p.isin[2:11] != code)
                for p in event.participants):
            raise _invalid()


def _prepare(root, panel, capture, seal, sidecar, proofs, *, study=STUDY):
    """Caller must have reproduced this exact panel and capture under the same seal."""
    if not proofs or (capture.start, capture.end) != action_window(panel.days[0], panel.days[-1]):
        raise _invalid()
    index = rc1_action_index.build(capture.groups)
    symbols = {stock.asset.ticker: key for key, stock in panel.stocks.items()}
    if len(symbols) != len(panel.stocks):
        raise _invalid()
    events = {row["id"]: row for row in capture.groups.get("cash_mergers", ())}
    if not proofs.keys() <= events.keys():
        raise _invalid()
    approved = {}
    for identifier, digest in sorted(proofs.items()):
        row = events[identifier]
        key = symbols.get(row.get("acquirer_symbol"))
        if not key:
            raise _invalid()
        stock = panel.stocks[key]
        fingerprint = rc1_buyer_evidence.verify(sidecar, seal, row, stock.asset, digest)
        _original(root, panel.days[-1], stock.asset, row["acquirer_cusip"])
        day = session_input(row["effective_date"])
        prior = _interval(panel, key, day, study=study)
        _scope(index, row, day, prior, fingerprint, panel.events.get((prior, key), ()))
        boundaries = [b for b in panel.boundaries.get(stock.asset.ticker, ()) if b.session == day]
        if boundaries != [rc1_history.Boundary(day, identity=fingerprint)] or (day, key) in approved:
            raise _invalid()
        approved[day, key] = fingerprint
    return replace(panel, continuing=panel.continuing | approved), approved


def _consumed(result, approved, *, study=STUDY):
    if study not in (STUDY, ORIGIN_STUDY):
        raise _invalid()
    expected = Counter((str(d), key, fp) for (d, key), fp in approved.items())
    observed = Counter()
    for i, row in enumerate(result["trail"]):
        for mark in row["continued"]:
            if mark["action"] not in approved.values():
                continue
            session = row["session"]
            if study == ORIGIN_STUDY:
                if i == 0:
                    session = mark.get("session")
                    if not isinstance(session, str) or session > row["session"]:
                        raise _invalid()
                elif "session" in mark:
                    raise _invalid()
            observed[session, mark["security"], mark["action"]] += 1
    if expected != observed:
        raise _invalid()


def replay(root: Path, day: date, cash: Decimal, seal: str, sidecar: Path, proofs: dict[str, str], *, study=STUDY):
    """Reproduce a sealed 426-session panel and calculate twice without publishing."""
    if study not in (STUDY, ORIGIN_STUDY):
        raise _invalid()
    proofs = dict(proofs)
    with cold._locked(root):
        if cold._receipt(root) != seal:
            raise _invalid()
        cold._request(root, day, cash, False)
        universe = inputs.directory(root, day, None, resume=True)
        inputs.classify(root, universe, None)
        scope = "delivery-v2" if study == STUDY else rc1_actions.DELIVERY_SCOPE
        panel = formation.panel(root, day, universe, scope=scope)
        capture = rc1_actions.capture(root / "actions", None, panel.days[0], day)
        candidate, approved = _prepare(root, panel, capture, seal, sidecar, proofs, study=study)
        result = formation.replay(candidate, cash)
        _consumed(result, approved, study=study)
        repeated = formation.replay(candidate, cash)
        _, checked = _prepare(root, panel, capture, seal, sidecar, proofs, study=study)
        if (checked != approved or postgres.canonical_json(repeated)
                != postgres.canonical_json(result) or cold._receipt(root) != seal):
            raise _invalid()
        return dict(study=study, inputs=seal, receipts=proofs, result=result)
