"""Test a complete synthetic close stream without broker state or archived files."""

from datetime import date
from hashlib import sha256

import pytest

from deploy import aegis_max as cli
from stocker_batch import aegis_max as am


def controller():
    return am.Controller([1.] * 251)


def observation(state, **updates):
    session = (am.closing_calendar(am.START).next_session(state.native.session).date()
               if state.native else am.START)
    helpers = {h.start: am.Marks(op=h.nav, nav=h.nav) for h in state.expected(session)}
    nav = am.SEED if not state.navs else (50_200. if state.navs[-1] == am.SEED else am.SEED)
    values = dict(session=session, op=am.SEED, nav=nav, helpers=helpers, gap=1., safe=1.,
                  spy_index=1., rates=False, spy=.01, vol=0., dam=0., green=1., stops=0,
                  l20=.01, l40=.01)
    return am.Close(**{**values, **updates})


def test_first_mature_vote_after_sixty_prior_closes_and_lag():
    state = controller()
    while True:
        close = observation(state)
        r = state.advance(close)
        if r.voters:
            break
        assert len(state.helpers) == 0 or state.helpers[0].prior <= 60
    assert state.helpers[0].start == date(2016, 8, 1)
    assert state.helpers[0].prior == 61 and r.voters == 1
    r = state.advance(observation(state, rates=True))
    assert r.warned and not r.peer_active and r.exposure == 1 and r.target == .55
    t = state.advance(observation(state, rates=False))
    assert t.exposure == .55 and not t.warned
    assert t.level == pytest.approx(r.level * (1 - .001 * .45)
                                    * (.55 * state.navs[-1] / am.SEED + .45))


def test_monthly_rotation_and_warming_are_distinct():
    days = [date(2017 + i // 12, i % 12 + 1, 1) for i in range(63)]
    helpers = [am.Helper(day, 70 - i // 6) for i, day in enumerate(days)]
    helpers[-1] = am.Helper(days[-1], 59)
    roster = am.roster(helpers, date(2022, 4, 1), date(2022, 3, 31))
    assert len(roster) == 62 and roster[0].start == days[2]
    assert roster[-2] == helpers[-1] and roster[-1].prior == 0


def stressed(state, index=1.):
    close = observation(state, spy_index=index)
    marks = {h.start: am.Marks(op=.97 * h.nav if h.prior >= 60 else h.nav, nav=h.nav)
             for h in state.expected(close.session)}
    return state.advance(close.model_copy(update={"helpers": marks}))


def test_five_open_gaps_renew_twenty_closes_and_spy_can_block():
    state = controller()
    while sum(h.prior >= 60 for h in state.helpers) < 5:
        state.advance(observation(state))
    r = stressed(state, .89)
    assert r.affected == r.voters == 5 and not r.gated and not r.warned
    for _ in range(4):
        renewed = state.advance(observation(state))
        assert renewed.gated and renewed.warned
    for _ in range(19):
        t = state.advance(observation(state))
        assert not t.gated and t.peer_active
    assert not state.advance(observation(state)).warned


def test_bad_or_duplicate_session_does_not_shift_replay():
    state = controller()
    first = observation(state)
    with pytest.raises(ValueError):
        state.advance(observation(state, nav=125000.))
    r = state.advance(first)
    with pytest.raises(ValueError):
        state.advance(first)
    with pytest.raises(ValueError):
        state.advance(observation(state, session=date(2016, 7, 13)))
    assert state.native.session == r.session
    with pytest.raises(ValueError):
        observation(state, spy_index=float("nan"))
    with pytest.raises(ValueError):
        am.Controller([1.] * 250)


def test_incomplete_roster_rejection_preserves_prior_and_retry():
    state = controller()
    while True:
        next_day = observation(state)
        if next_day.helpers:
            break
        state.advance(next_day)
    prior = state.native
    with pytest.raises(ValueError, match="helper"):
        state.advance(next_day.model_copy(update={"helpers": {}}))
    with pytest.raises(ValueError, match="launch"):
        state.advance(observation(state, helpers={next_day.session: am.Marks(op=1., nav=1.)}))
    assert state.native == prior
    assert state.advance(next_day).session == next_day.session


def test_pinned_continuation_and_duplicate_json_keys(tmp_path):
    state = controller()
    for _ in range(22):
        line = observation(state).model_dump_json().encode()
        r = cli.extend(state, line, sha256(line).hexdigest())
    assert r.session == state.native.session
    with pytest.raises(ValueError, match="pinned"):
        cli.extend(state, line, "0" * 64)
    line = b'{"rates":true,"rates":false}'
    with pytest.raises(ValueError, match="duplicate"):
        cli.extend(state, line, sha256(line).hexdigest())
    bad = tmp_path / "tampered.zip"
    bad.write_bytes(b"wrong")
    with pytest.raises(ValueError, match="baseline"):
        cli.run(bad)
    with pytest.raises(ValueError, match="both"):
        cli.run(bad, extra=bad)


def test_reference_is_an_independent_check():
    state = controller()
    actual = state.advance(observation(state))
    row = dict(date=am.START.isoformat(), voters=0, affected=0, gated=0, peer_active=0,
               combined=0, target=1., exposure=1., wealth=100000.)
    cli.verify(actual, row, row, row)
    for field in ("target", "exposure", "wealth", "affected", "gated"):
        changed = {**row, field: .1 if field in ("target", "exposure", "wealth") else 1}
        with pytest.raises(ValueError, match="parity"):
            cli.verify(actual, row, changed, changed)
