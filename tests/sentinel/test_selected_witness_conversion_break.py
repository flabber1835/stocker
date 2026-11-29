"""A source-proven same-symbol merger may clear its provisional identity break."""
from datetime import date
from types import SimpleNamespace

from sentinel.feed import alpaca_identity, operational_snapshot, price_completion, rolling_store
from sentinel.feed.alpaca_source import IdentityBreak, IDENTITY_BREAK_POLICY, SOURCE
from sentinel.feed.rolling_contract import CanonicalBar, PriceWindow, digest


DAY = '2026-09-15'
PRIOR = '2026-09-14'
ORIGIN = digest('prior published source')


def _bar(sid):
    return CanonicalBar(security_id=sid, session=date.fromisoformat(DAY),
        ticker='AAA' if sid == 'new-aaa' else 'OTHER', close_signal=10.,
        close_unadjusted=10., open_unadjusted=10., volume=1_000_000,
        split_ratio=1., dividend_per_share=0.)


def test_new_same_symbol_conversion_clears_only_its_provisional_break(monkeypatch):
    merger = dict(id='same-symbol', acquiree_symbol='AAA', acquirer_symbol='AAA',
        acquiree_cusip='111111111', acquirer_cusip='999999999',
        acquiree_rate='1', acquirer_rate='1', process_date=DAY,
        effective_date=DAY)
    conversion, = alpaca_identity.merger_conversions(
        selected=[dict(ticker='AAA', asset_id='new-aaa')],
        previous_identity=dict(previous_selected=[dict(ticker='AAA', asset_id='old-aaa')],
            previous_bindings=[], previous_session=PRIOR, previous_snapshot_id=ORIGIN),
        bindings_raw=[], records=[('stock_mergers', merger)], target_session=DAY)
    old_break = IdentityBreak(ticker='AAA', old_provider_asset_id='old-aaa',
        new_provider_asset_id='new-aaa', origin_snapshot_id=ORIGIN,
        origin_session=date.fromisoformat(PRIOR),
        first_affected_session=date.fromisoformat(DAY),
        floor_session=date.fromisoformat(DAY), split=None).model_dump(mode='json')
    other_ticker = dict(permaticker='other', ticker='OTHER',
        firstpricedate=PRIOR, lastpricedate=DAY)
    new_ticker = dict(permaticker='new-aaa', ticker='AAA',
        firstpricedate=DAY, lastpricedate=DAY)
    old_ref = dict(schema=operational_snapshot._MERGER_ALPACA_POLICY[1],
        identity_bindings=[], merger_conversions=[], tickers=[other_ticker],
        actions=[], cash_observations=[], pending_cash=[])
    new_ref = {**old_ref, 'merger_conversions': [conversion],
               'tickers': [other_ticker, new_ticker]}
    sep = 'SEP.2026-09-01.2026-09-15'
    old_components = [dict(component='TICKERS', content_sha256='t' * 64, rows=2),
        dict(component='ACTIONS', content_sha256='a' * 64, rows=0),
        dict(component='SFP', content_sha256='s' * 64, rows=300),
        dict(component=sep, content_sha256='p' * 64, rows=1)]
    new_components = [{**row, 'content_sha256':
        ('b' * 64 if row['component'] == 'ACTIONS' else
         'q' * 64 if row['component'] == sep else row['content_sha256'])}
        for row in old_components]
    old_source = dict(schema=SOURCE, provider='ALPACA_OPENFIGI',
        selected_count=2, admitted_count=1, components=old_components,
        sfp_sha256='s' * 64, selection_sha256='t' * 64,
        action_quarantine={'merger_conversion_rows': 0},
        identity_bindings_sha256=digest([]), merger_conversions_sha256=digest([]),
        identity_break_policy=IDENTITY_BREAK_POLICY, identity_breaks=[old_break],
        post_event_reset_sha256=digest({}), dividends_sha256=digest([]))
    new_source = {**old_source, 'components': new_components, 'admitted_count': 2,
        'merger_conversions_sha256': digest([conversion]), 'identity_breaks': [],
        'action_quarantine': {'merger_conversion_rows': 1}}
    window = PriceWindow.through(DAY)
    old_manifest = SimpleNamespace(window=window, calendar_version='calendar',
        benchmarks_sha256='b' * 64, reference_sha256='r' * 64,
        source_evidence_sha256='o' * 64)
    new_manifest = SimpleNamespace(**{**vars(old_manifest),
        'reference_sha256': 'n' * 64, 'source_evidence_sha256': 'u' * 64})
    evidence = {'r' * 64: old_ref, 'n' * 64: new_ref,
                'o' * 64: old_source, 'u' * 64: new_source}
    monkeypatch.setattr(operational_snapshot, '_alpaca_policy',
                        lambda *_args: operational_snapshot._MERGER_ALPACA_POLICY)
    monkeypatch.setattr(rolling_store, 'load_evidence',
                        lambda _conn, sha: evidence[sha])
    monkeypatch.setattr(rolling_store, 'read_bars',
                        lambda _conn, candidate: iter([_bar('other')]
                            if candidate == 'old' else [_bar('other'), _bar('new-aaa')]))

    price_completion._recovery_price_change(None, old_candidate='old',
        new_candidate='new', old_manifest=old_manifest, new_manifest=new_manifest,
        session=DAY, selected={'old-aaa'})
