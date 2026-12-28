"""Daily market parity and refusals without fetching data or opening a journal."""

from datetime import date

import pytest

from stocker_batch import aegis_market as market
from stocker_batch.planning import closing_calendar

DAY = date(2026, 12, 24)
RECENT = date(2026, 12, 22)
EARLY = date(2026, 6, 24)
RATES = {RECENT: 485, EARLY: 411}
OBS = market.Observation(session=DAY, prior_spy_close=734.44, prior_bil_close=91.28,
                         spy_close=740.23, spy_cash=0., bil_open=91.325,
                         bil_close=91.32, bil_cash=0., bil_ratio=1.)


def rows():
    # Reviewed v7 SPY window ending one close before the boundary.
    levels = (8.145054660923021, 8.277112056151045, 8.32938951037212, 8.399054900453686,
              8.396895614301078, 8.400532306768632, 8.274384536800381, 8.195513768910322,
              8.232107986865076, 8.236540205809908, 7.995041096636454, 8.01538384512683,
              7.926057586392555, 7.825366663697178, 7.911510816522344, 8.172784440988119,
              8.293096740128941, 8.33972752370739, 8.30803227227754, 8.373474985661476)
    days = closing_calendar(DAY).sessions_in_range("2026-11-25", "2026-12-23")
    items = [dict(session=str(d.date()), spy_level=str(v)) for d, v in zip(days, levels, strict=True)]
    items[-1].update(spy_ohlc="734.44", bil_close="91.28")
    return items


def test_v7_boundary_and_first_rate_warning_after_christmas():
    state = market.seed(iter(rows()))
    inputs = {**RATES, date(2026, 12, 23): 486, date(2026, 6, 25): 409, DAY: 999}
    r = market.advance(state, OBS, inputs)
    assert r == market.advance(state, OBS, RATES)
    assert r.spy_index == 8.439487757524365
    assert r.spy == 0.036148694988374475
    assert r.vol == -0.5002812596472419
    assert r.gap == 1.0004929886064855
    assert r.safe == 0.9999452504790582
    assert r.state.levels == state.levels[1:] + (r.spy_index,)
    assert (r.rate_asof, r.prior_asof, r.rise_bp, r.rates) == (RECENT, EARLY, 74, False)
    # Synthetic Monday prices. The two Treasury endpoints were already observable.
    next_day = OBS.model_copy(update=dict(session=date(2026, 12, 28), prior_spy_close=OBS.spy_close,
                                          prior_bil_close=OBS.bil_close))
    result = market.advance(market.State.model_validate_json(r.state.model_dump_json()), next_day, inputs)
    assert (result.rise_bp, result.rates) == (77, True)
    assert result.gap == next_day.bil_open / OBS.bil_close


def test_cash_and_share_units_change_once_and_threshold_is_inclusive():
    state = market.seed(rows())
    obs = OBS.model_copy(update=dict(spy_cash=2., bil_cash=.3, bil_ratio=.5))
    r = market.advance(state, obs, {RECENT: 486, EARLY: 411})
    assert r.rates and r.rise_bp == 75
    assert r.spy_index == state.levels[-1] * ((740.23 + 2.) / 734.44)
    assert r.gap == .5 * (91.325 + .3) / 91.28
    assert r.safe == 91.32 / 91.325


@pytest.mark.parametrize("close,prior,asof,earlier", [
    ("2026-10-14", "2026-10-13", "2026-10-09", "2026-04-13"),
    ("2026-11-13", "2026-11-12", "2026-11-10", "2026-05-13"),
])
def test_treasury_holiday_uses_previous_observation(close, prior, asof, earlier):
    state = market.seed(rows()).model_copy(update={"session": date.fromisoformat(prior)})
    obs = OBS.model_copy(update={"session": date.fromisoformat(close)})
    rates = {date.fromisoformat(asof): 450, date.fromisoformat(earlier): 400}
    assert market.advance(state, obs, rates).rate_asof == date.fromisoformat(asof)


def test_csv_treats_two_year_yields_as_decimal_percent():
    raw = b'\xef\xbb\xbfDate,"1 Mo","2 Yr"\r\n12/22/2026,4.30,4.85\r\n06/24/2026,3.91,4.11\r\n'
    assert market.treasury_csv(raw + b"06/23/2026,4.1,N/A\n") == RATES
    for malformed in (raw + raw.splitlines()[1], raw + b'"partial', raw.replace(b"2 Yr", b"1 Mo"),
                      raw.replace(b"4.85", b"4.859"), raw.replace(b"4.85", b"NaN")):
        with pytest.raises(ValueError):
            market.treasury_csv(malformed)


def test_missing_or_invalid_observations_never_fall_back_to_stale_or_later_data():
    state = market.seed(rows())
    for rates in ({RECENT: 485}, {EARLY: 411, date(2026, 12, 21): 486, DAY: 500},
                  {EARLY: 411, RECENT: True}, {EARLY: 411, RECENT: 4.85}):
        with pytest.raises(ValueError, match="Treasury"):
            market.advance(state, OBS, rates)
    for change in (dict(spy_close=float("nan")), dict(bil_cash=-1.), dict(bil_open=0.),
                   dict(bil_ratio=0.), dict(session=state.session), dict(session=date(2026, 12, 28))):
        with pytest.raises(ValueError):
            market.advance(state, OBS.model_copy(update=change), RATES)
    flat = state.model_copy(update=dict(levels=(1.,) * 20))
    with pytest.raises(ValueError, match="volatility"):
        market.advance(flat, OBS.model_copy(update=dict(spy_close=state.spy_close)), RATES)
    for malformed in (rows()[1:], rows()[:2] + rows()[1:2] + rows()[3:]):
        with pytest.raises(ValueError):
            market.seed(malformed)


@pytest.mark.parametrize("change", [{"prior_spy_close": 734.45}, {"prior_bil_close": 91.29}])
def test_prior_raw_close_revisions_require_review(change):
    with pytest.raises(ValueError, match="Previous raw"):
        market.advance(market.seed(rows()), OBS.model_copy(update=change), RATES)
