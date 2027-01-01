"""Held-only announcement evidence using synthetic model and capture data."""

from contextlib import contextmanager
from copy import deepcopy
from decimal import Decimal
from types import SimpleNamespace as NS
from uuid import UUID

import pytest

from aegis_capture import notices, rate_rule, replay
from stocker_batch import aegis_amendments, aegis_panel, testudo_collection
from stocker_batch.planning import PlanningRefused
from test_aegis_actions import OTHER
from test_aegis_amendments import CASH, NATIVE, Observation, _capture, _cash
from test_aegis_books import KEY, asset, frame
from test_roth_rate_replay import DAY, PRIOR, guest_home, trial
import test_roth_rate_replay as sample


SECOND = str(UUID(int=42))
EXPECTED = b"R553|T1:cash_dividends:2027-01-05:P:CHANGED:0001:rate=0.50>0.25"


def _row(n=2, **changes):
    return _cash(n, "2027-01-05", "2027-01-12", symbol="T1", cusip=OTHER) | changes


def _case(old, current, carried=()):
    # Keep the real earlier overlap, ESLT projection, actual panel and scope.
    state, raw = frame(owned=False)
    state["session"] = str(PRIOR)
    state["assets"][str(KEY)]["ticker"] = raw.eligible[KEY].asset.ticker = "ESLT"
    state["assets"][SECOND] = dict(asset(1), cusip=OTHER, figi=["second", "other"])
    state["prices"] = {"S0": 50., "S1": 51.}
    book = next(iter(state["books"].values())).book.model_copy(update={"session": PRIOR})
    state["books"] = {str(i): NS(book=book) for i in range(63)}
    state["announcements"] = {SECOND: [
        testudo_collection._announcement(CASH, row, row["ex_date"]).model_dump(mode="json")
        for row in carried]}
    raw.receipt.session = raw.catalog.session = DAY
    raw.catalog.entries = raw.eligible
    raw.prices = NS(sessions=(DAY,))
    rate = _cash(1, "2026-12-21", "2027-01-04", rate=Decimal("1"), symbol="ESLT", currency=None)
    raw.actions = _capture(DAY, [dict(rate, rate=Decimal(".832")), *current])
    return state, Observation(**vars(raw)), _capture(PRIOR, [rate, *old])


def install_notice(trial, patch):
    """Also used by the synthetic pipe after the sixth reviewed helper is loaded."""
    case = _case([_row()], [_row(rate=Decimal(".25"))])

    def build(*args):
        return aegis_amendments.screen(*case, NATIVE, unheld=lambda *_: True)

    patch.setattr(replay, "rate_screen", rate_rule.rate_screen)
    patch.setattr(sample, "_append", build)
    return case


def _refusal(case):
    before = deepcopy(case)
    with pytest.raises(PlanningRefused) as caught:
        replay._comparison(*case, NATIVE, lambda *_: True, [])
    assert (replay._substep(caught.value), replay._phase(caught.value)) == ("69", "07")
    assert case == before
    return caught.value


def _report(case):
    return notices.report(_refusal(case), replay._comparison)


def test_real_trace_is_held_on_original_replay_and_separate_protocol_reports(trial, monkeypatch, capsys):
    case = install_notice(trial, monkeypatch)
    original = deepcopy(case)
    assert replay.rehearse(*trial.args) == "C548.24.69.07"
    assert not trial.scratch.pop().exists()
    assert replay.announcements(*trial.args) == EXPECTED
    assert not trial.scratch.pop().exists()
    with pytest.raises(ValueError, match=r"C548[.]24[.]69[.]07"):
        replay.witness(*trial.args, expected=sample.ONE)
    assert trial.stages == ["strict", "build"] * 3
    assert not trial.advances and not trial.scratch.pop().exists()
    assert aegis_amendments.screen is trial.original and case == original
    assert capsys.readouterr() == ("", "")


def test_ordinary_success_cannot_become_an_announcement_report(trial):
    assert replay.announcements(*trial.args) == b"C553.24"
    assert trial.stages == ["strict", "build", "dual"]
    assert all(not path.exists() for path in trial.scratch)


@pytest.mark.parametrize("fault", ["earlier", "report", "source", "frame", "hold", "scratch", "cleanup"])
def test_only_exact_refusal_and_unchanged_inputs_after_cleanup(trial, monkeypatch, fault, capsys):
    _, _, frame, root, _ = trial.args
    _, observation, _ = install_notice(trial, monkeypatch)
    scratch = replay.recovery._scratch

    @contextmanager
    def changed():
        try:
            with scratch() as work:
                yield work
        finally:
            if fault == "source":
                replay.log.write(root / "shared/extra", b"private")
            elif fault == "frame":
                (frame / "context.json").write_bytes(b"private")
            elif fault == "hold":
                (root / "HOLD").unlink()
            elif fault == "scratch":
                work.mkdir(mode=0o700)
            elif fault == "cleanup":
                raise OSError("private")

    monkeypatch.setattr(replay.recovery, "_scratch", changed)
    if fault == "earlier":
        observation.actions.groups[CASH][0]["special"] = True
    elif fault == "report":
        trial.report = "private"
    result = replay.announcements(*trial.args)
    assert result == (b"C553.21" if fault == "report" else b"C553.24")
    assert aegis_amendments.screen is trial.original and capsys.readouterr() == ("", "")


def test_lookalike_refusal_wrong_path_and_inconsistent_reconstruction_rejected():
    unrelated = PlanningRefused("TESTUDO_ANNOUNCEMENT_CONFLICT", "private")
    with pytest.raises(ValueError):
        notices.report(unrelated, replay._comparison)
    case = _case([_row()], [])
    rate = rate_rule._rate_proof(*case, NATIVE, lambda *_: True)
    with pytest.raises(PlanningRefused) as direct:
        aegis_panel.roll(*case, _amendments=rate.edits, **NATIVE)
    assert direct.value.reason == unrelated.reason
    with pytest.raises(ValueError):
        notices.report(direct.value, replay._comparison)
    failure = _refusal(case)
    case[1].actions.groups[CASH].append(_row(rate=Decimal(".8")))
    with pytest.raises(ValueError):
        notices.report(failure, replay._comparison)


def test_prior_carry_rollover_revision_and_due_in_original_order():
    rollover = _row(8, process_date="2026-12-23")
    due = _row(9, process_date="2026-12-23", ex_date=str(DAY))
    previous = [rollover, _row(), _row(3), _row(4), due]
    current = [_row(rate=Decimal(".25")), _row(4, symbol="OTHER", cusip="untracked"), _row(7)]
    carry = [rollover, _row(), _row(), _row(5), dict(rollover, special=True)]
    assert _report(_case(previous, current, carry)) == (
        EXPECTED.replace(b":P:", b":B:") +
        b"|T1:cash_dividends:2027-01-05:P:MISSING:0001:none"
        b"|T1:cash_dividends:2027-01-05:P:FILTERED:0001:cusip,symbol"
        b"|T1:cash_dividends:2026-12-31:P:MISSING:0001:none"
        b"|T1:unknown:2027-01-05:C:MISSING:0001:none"
        b"|T1:unknown:2027-01-05:C:CARRIED:0001:none")


def test_carry_only_distinct_revisions_keep_separate_rows_and_no_guessed_terms():
    case = _case([], [_row()], [_row(rate=Decimal("2")), _row(rate=Decimal("3"))])
    assert _report(case) == b"R553" + 2 * b"|T1:unknown:2027-01-05:C:CHANGED:0001:none"


def test_dependencies_across_books_and_ambiguous_attribution():
    case = _case([_row()], [])
    state = case[0]
    del state["prices"]["S1"]
    for index, field in enumerate(("holdings", "entries", "claims"), 60):
        portfolio = state["books"][str(index)]
        portfolio.book = portfolio.book.model_copy(update={field: (NS(security_id="S1"),)})
    assert _report(case) == b"R553|T1:cash_dividends:2027-01-05:P:MISSING:1110:none"
    state["assets"]["third"] = dict(asset(2), cusip="other", figi=["a", "b"])
    state["prices"]["S2"] = 10.
    case[2].groups[CASH][-1]["old_symbol"] = "T2"
    assert _report(case) == b"R553|UNKNOWN:cash_dividends:2027-01-05:P:MISSING:????:none"


def test_public_terms_only_with_no_private_text_or_unbounded_numbers():
    before = _row(currency=None, payable_date=None)
    after = _row(special=True, foreign=False, currency="CAD", payable_date="2027-01-08",
                 rate=Decimal("0.500"), effective_date="2027-01-05", note="private|MORE")
    assert _report(_case([before], [after])) == (
        b"R553|T1:cash_dividends:2027-01-05:P:CHANGED:0001:currency=N>CAD,effective_date=X>2027-01-05,"
        b"foreign=T>F,other,payable_date=N>2027-01-08,rate=0.50>0.500,special=F>T")
    hostile = _row(rate=Decimal("1e100000"), foreign=1, currency="abc", note="private|MORE",
                   payable_date="wrong", special="T", symbol="T1:private")
    assert _report(_case([_row()], [hostile])) == (
        b"R553|T1:cash_dividends:2027-01-05:P:CHANGED:0001:currency,foreign,other,payable_date,rate,special,symbol")


@pytest.mark.parametrize("n,long", [(32, False), (33, False), (32, True)])
def test_limit_never_splits_a_row(n, long):
    values = dict(rate=Decimal("12345678.123456789012345678"), old_rate=Decimal("12345678.123456789012345678"),
                  new_rate=Decimal("12345678.123456789012345678"))
    old = [_row(i, **values) for i in range(2, n+2)]
    current = ([dict(r, **{k: v+1 for k, v in values.items()}, special=True, currency="EUR", foreign=False,
                     payable_date="2027-01-23", record_date="2027-01-09") for r in old] if long else [])
    report = _report(_case(old, current))
    rows = report.split(b"|")[1:]
    assert len(report) <= 8192 and report.endswith(b"|MORE") == (long or n > 32)
    if long or n > 32:
        rows.pop()
    assert 0 < len(rows) <= 32 and all(row.count(b":") == 6 for row in rows)
    assert len(rows) < 32 if long else len(rows) == 32
