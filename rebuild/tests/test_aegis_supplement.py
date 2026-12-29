"""Supplement verification is offline. The title alone never closes a position."""

from base64 import b64encode
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
import json
from types import SimpleNamespace as NS
from uuid import UUID

import pytest

from deploy import aegis_context as context, aegis_supplement as extra
from stocker_batch import aegis_exchange as source
from test_aegis_context import DAY, PRIOR, CLOSE, STAMP, _bar

KEY = "ECA2026-99"
TITLE = "(UPDATED: Closed) Information Regarding the Merger of An Example Inc. (ABC)"
CODE = "037833100"
ID = UUID(int=72)
FEED = f"""<rss><channel><title>NASDAQTrader.com</title><item><title>{KEY} - {TITLE}</title>
<link>http://www.nasdaqtrader.com/TraderNews.aspx?id={KEY}</link>
<pubDate>Thu, 24 Dec 2026 15:00:00 GMT</pubDate></item></channel></rss>""".encode()
PAGE = f"""<title>Equity Corporate Actions Alert #2026 - 99 {TITLE}</title>
<p>The merger closed prior to the market open on December 28, 2026.</p>
<table><tr><th>CUSIP#:</th><td>{CODE}</td></tr><tr><th>Symbol:</th><td>ABC</td></tr>
<tr><th>Last Trading Date:</th><td>December 24, 2026</td></tr>
<tr><th>Merger Consideration:</th><td>$32.40 for each share held.</td></tr></table>""".encode()


def _data(data):
    return b64encode(data if isinstance(data, bytes) else json.dumps(data).encode()).decode()


SPECIAL = (b"<p>In addition, each shareholder at the effective time of the merger "
           b"will receive a special cash dividend of $2.00 per share.</p>")


def test_strict_alert_requires_all_cash_terms(monkeypatch):
    from stocker_batch import aegis_delivery, paper_morning

    assert source.components(KEY, TITLE, PAGE, PRIOR, DAY) == ("ABC", CODE, Decimal("32.40"), 0)
    both = PAGE + SPECIAL
    assert source.components(KEY, TITLE, both, PRIOR, DAY) == ("ABC", CODE, Decimal("32.40"), 2)
    # Offline cross-check of the actual execution adapter.
    monkeypatch.setattr(paper_morning, "utcnow", lambda: STAMP)
    def fetch(host, path, headers):
        assert not headers and host == source.HOST
        return {source.FEED: FEED, source.ALERT + KEY: both}[path]
    monkeypatch.setattr(context, "_get", fetch)
    proof = aegis_delivery.corroborate(NS(session=DAY, symbol="ABC", asset=ID))
    assert proof.principal == Decimal("32.40") and proof.additional == 2


def test_exchange_listing_total_is_not_consideration():
    footer = (b"<p>Nasdaq (Nasdaq: NDAQ) is a leading global provider. The exchange has 2,000 total "
              b"listings with a market value of approximately $12 trillion.</p>")
    assert source.components(KEY, TITLE, PAGE + footer, PRIOR, DAY)[2:] == (Decimal("32.40"), 0)
    with pytest.raises(ValueError):
        source.components(KEY, TITLE, PAGE + footer.replace(b"</p>", b" Plus $4 per share.</p>"), PRIOR, DAY)


@pytest.mark.parametrize("ambiguity", [
    SPECIAL * 2, SPECIAL.replace(b"effective time", b"record date"),
    b"<li>Plus another payment of $3</li>", b"<p>A distribution may be due.</p>",
    b"<div>Additional consideration applies</div>", b"<td>$0.50</td>",
])
def test_unverified_extra_payment_never_proves_simple_price(ambiguity):
    page = PAGE + ambiguity
    with pytest.raises(ValueError):
        source.components(KEY, TITLE, page, PRIOR, DAY)
    data = dict(feed=_data(FEED), pages={KEY: _data(page)})
    assert extra._alerts(data, PRIOR, DAY, STAMP, components=True) == {}
    assert extra._alerts(data, PRIOR, DAY, STAMP) == {"ABC": (CODE, Decimal("32.40"))}


def test_discovery_is_fixed_host_and_dated():
    assert source.candidates(FEED, STAMP) == {KEY: TITLE}
    assert source.candidates(FEED.replace(b"www.nasdaqtrader.com", b"elsewhere.org"), STAMP) == {}
    with pytest.raises(ValueError):
        source.candidates(FEED, datetime(2026, 12, 1, tzinfo=timezone.utc))
    with pytest.raises(ValueError):
        source.candidates(b"<!DOCTYPE rss>" + FEED, STAMP)
    for host, path in [(source.HOST, source.FEED), (source.HOST, source.ALERT + KEY),
                       (extra.PAPER, extra.ASSET + CODE + "?more")]:
        with pytest.raises(ValueError):
            context._get(host, path, {"secret": "test"})


@pytest.mark.parametrize("old,new", [
    (b"December 24", b"December 23"), (b"December 28", b"December 29"), (b"closed", b"may close"),
    (b"$32.40", b"up to $32.40"), (b"held.", b"held, plus stock."), (b"held.", b"held. Plus a CVR."),
    (b"037833100", b"037833101"), (b"<td>ABC", b"<td>XYZ"), (b"99", b"98"),
    (b"</table>", b"<th>Symbol:</th><td>ABC</td></table>"),
])
def test_incomplete_or_wrong_terms_cannot_supply_price(old, new):
    assert source.completed(KEY, TITLE, PAGE, PRIOR, DAY) == ("ABC", CODE, Decimal("32.40"))
    assert not source.completed(KEY, TITLE, PAGE.replace(old, new), PRIOR, DAY)


def sample():
    item = NS(asset=NS(asset_id=ID, ticker="ABC", exchange="NASDAQ"))
    quote = NS(bars=(NS(session=DAY, raw_close=Decimal(102)),))
    record = NS(receipt=NS(session=DAY), catalog=NS(entries={ID: item}),
                actions=NS(groups={"cash_dividends": [dict(symbol="DEF", ex_date=str(DAY))]}),
                prices=NS(equities={"DEF": quote}))
    prices = {path: _data(dict(bars={"DEF": [_bar(PRIOR, value), _bar(DAY, 102)]}, next_page_token=None))
              for path, value in zip(extra._targets(["DEF"], PRIOR, CLOSE), (100, 99), strict=True)}
    listing = {"symbol": "ABC", "exchange": "NASDAQ", "id": str(ID), "class": "us_equity", "status": "active"}
    data = dict(exchange=dict(feed=_data(FEED), pages={KEY: _data(PAGE)}),
                reference=None, listings={CODE: _data(listing)}, prices=dict(names=["DEF"], bars=prices))
    return record, data


def test_offline_recheck_uses_both_price_domains_and_listing():
    record, data = sample()
    decoded = extra.verify(data, record, PRIOR, CLOSE, STAMP)
    assert decoded == dict(completed={"ABC": (CODE, Decimal("32.40"))}, reference=None,
                           cusips={str(ID): CODE}, adjustments={"DEF": (100, 102, 99, 102)})
    for field in ("exchange", "prices", "listings"):
        bad = deepcopy(data)
        if field == "exchange":
            bad[field]["pages"].clear()
        elif field == "prices":
            bad[field]["bars"].popitem()
        else:
            bad[field]["111111111"] = bad[field].pop(CODE)
        with pytest.raises(ValueError):
            extra.verify(bad, record, PRIOR, CLOSE, STAMP)
    record.prices.equities["DEF"].bars[0].raw_close = Decimal(99)
    with pytest.raises(ValueError):
        extra.verify(data, record, PRIOR, CLOSE, STAMP)


def test_no_partial_data_or_disallowed_identity():
    record, data = sample()
    record.catalog.entries[ID].asset.exchange = "NYSE"
    with pytest.raises(ValueError):
        extra.verify(data, record, PRIOR, CLOSE, STAMP)
    record, data = sample()
    url = next(iter(data["prices"]["bars"]))
    data["prices"]["bars"][url] = _data(dict(bars={}, next_page_token="next"))
    with pytest.raises(ValueError):
        extra.verify(data, record, PRIOR, CLOSE, STAMP)


@pytest.mark.parametrize("more", [
    b"<td>Each holder at closing will receive a special cash dividend of $2.00 per share."
    b"<p>Payment will be made separately.</p></td>",
    b"<p>Holders will also receive USD 2.00 per share in cash at closing.</p>",
    b"<p>At closing each holder will also receive 0.25 shares of the buyer per share held.</p>",
    b"<li>Each recipient is entitled to a unit in the new entity.</li>",
    b"<p>The stated payment is optional.</p>", b"<td>unclosed",
])
def test_unrecognized_economics_never_settle_as_principal_alone(monkeypatch, more):
    from stocker_batch import aegis_delivery, paper_morning
    from stocker_batch.alpaca_paper import PaperReadBlocked

    raw = PAGE + more
    data = dict(feed=_data(FEED), pages={KEY: _data(raw)})
    assert extra._alerts(data, PRIOR, DAY, STAMP, components=True) == {}
    monkeypatch.setattr(paper_morning, "utcnow", lambda: STAMP)
    monkeypatch.setattr(context, "_get", lambda host, path, headers: {source.FEED: FEED, source.ALERT + KEY: raw}[path])
    with pytest.raises(PaperReadBlocked, match="AEGIS_DELIVERY_UNPROVEN"):
        aegis_delivery.corroborate(NS(session=DAY, symbol="ABC", asset=ID))


def test_nested_formatting_keeps_the_entire_cell():
    formatted = PAGE.replace(b"$32.40 for each share held.", b"<p><b>$32.40</b> for each share held.</p>")
    assert source.components(KEY, TITLE, formatted + SPECIAL, PRIOR, DAY)[2:] == (Decimal("32.40"), 2)
    for bad in (formatted.replace(b"<p><b>", b"USD 2.00 plus <p><b>"),
                formatted.replace(b"held.</p>", b"held.</p> plus a stock component")):
        assert source.components(KEY, TITLE, bad, PRIOR, DAY) is None


def _two(symbol):
    other = FEED[FEED.index(b"<item>"):FEED.index(b"</item>") + 7]
    other = other.replace(b"ABC", symbol).replace(KEY.encode(), b"ECA2026-100")
    return FEED.replace(b"</channel>", other + b"</channel>")


@pytest.mark.parametrize("other", [b"ABC", b"XYZ"])
def test_record_failed_page_and_scope_conflict_before_consuming_price(monkeypatch, other):
    record, data = sample()
    feed = _two(other)
    path = source.ALERT + "ECA2026-100"
    calls, parsed = [], []
    real = source._Table.feed

    def count(self, markup):
        parsed.append(markup)
        real(self, markup)

    def fetch(host, url):
        calls.append(url)
        if url == path:
            raise OSError("temporarily unavailable")
        return {source.FEED: _data(feed), source.ALERT + KEY: _data(PAGE),
                extra.ASSET + CODE: data["listings"][CODE]}[url]

    monkeypatch.setattr(extra.rc1_issuer_cache, "read", lambda *_: None)
    monkeypatch.setattr(source._Table, "feed", count)
    captured = extra.acquire(None, record, PRIOR, CLOSE, STAMP, fetch, {"ABC": CODE})
    assert path in calls and captured["exchange"]["missing"] == ["ECA2026-100"]
    assert captured["exchange"]["pages"] == {KEY: _data(PAGE)}
    result = extra.verify(captured, record, PRIOR, CLOSE, STAMP, components=True)
    if other == b"ABC":
        assert not result["completed"]
    else:
        assert result["completed"] == {"ABC": (CODE, Decimal("32.40"))}
        assert parsed == [PAGE.decode()] * 2
    for invalid in ([], [KEY], [KEY, "ECA2026-100"], ["ECA2026-100"] * 2):
        captured["exchange"]["missing"] = invalid
        with pytest.raises(ValueError):
            extra.verify(captured, record, PRIOR, CLOSE, STAMP, components=True)


@pytest.mark.parametrize("amendment", [b"UPDATED: Closed", b"Amended"])
def test_amendment_cannot_disappear_before_the_conflict_check(monkeypatch, amendment):
    from stocker_batch import aegis_delivery, paper_morning
    from stocker_batch.alpaca_paper import PaperReadBlocked

    feed = _two(b"ABC").replace(b"100 - (UPDATED: Closed)", b"100 - (" + amendment + b")")
    later = PAGE.replace(b"2026 - 99", b"2026 - 100").replace(b"$32.40", b"$34.40")
    later = later.replace(b"UPDATED: Closed", amendment) + b"<p>The price has been amended.</p>"
    pages = {KEY: PAGE, "ECA2026-100": later}
    for items in (pages, dict(reversed(pages.items()))):
        data = dict(feed=_data(feed), pages={k: _data(page) for k, page in items.items()})
        assert extra._alerts(data, PRIOR, DAY, STAMP, components=True) == {}
    monkeypatch.setattr(paper_morning, "utcnow", lambda: STAMP)
    monkeypatch.setattr(context, "_get", lambda host, url, headers:
                        feed if url == source.FEED else pages[url.removeprefix(source.ALERT)])
    with pytest.raises(PaperReadBlocked, match="AEGIS_DELIVERY_UNPROVEN"):
        aegis_delivery.corroborate(NS(session=DAY, symbol="ABC", asset=ID))


def _site(consent=False):
    """Synthetic website wrapper, including the nested layout and article tables."""
    intro = (b"At a special meeting held on December 21, 2026, the shareholders of An Example Inc. (ABC) "
             b"approved the proposed merger with A Buyer Corp. (DDD). The merger")
    if consent:
        intro = (b"The merger of An Example Inc. (ABC) with A Buyer Corp. (DDD) and Sample Sub Inc., "
                 b"an indirect wholly owned subsidiary of A Buyer Corp. was approved by way of written consent and")
    body = (intro + b" closed prior to the market open on December 28, 2026. The stock was halted immediately "
            b"following the after-hours session at or around 7:50 p.m. on December 24, 2026. The stock will "
            b"remain halted on the day of closing (December 28th) and will be suspended effective December 29, "
            b"2026. The details are as follows:")
    title, fields = PAGE.split(b"</title>")
    fields = (b"<tr><th>Company Name/Issue:</th><td>An Example Inc. Class A Common Stock</td></tr>"
              b"<tr><th>Marketplace Effective Date for Suspension:</th><td>December 29, 2026</td></tr>"
              + fields.split(b"<table>")[1])
    return (b"<html><head>" + title + b"</title><script>var layout = true</script></head>"
            b'<body><p>Navigation</p><div id="MainContainer"><table><tr><th>Category: Industry Announcement '
            b"Markets Impacted: The Nasdaq Stock Market Contact Information: Nasdaq Trading Services at "
            b'+1 202 555 0123 Resources: SEC Filing</th><td><div class="newscontentbox2"><p>' + body
            + b"</p><div><table>" + fields + b"</div></td></tr></table></div><hr/>"
            b"<!-- Begin FooterHTAEmail.html --><div>Subscription preferences</div></body></html>")


@pytest.mark.parametrize("consent", [False, True])
def test_website_wrapper_checks_the_complete_article(consent):
    page = _site(consent)
    assert source.components(KEY, TITLE, page, PRIOR, DAY) == ("ABC", CODE, Decimal("32.40"), 0)
    both = page.replace(b"<hr/>", SPECIAL + b"<hr/>")
    assert source.components(KEY, TITLE, both, PRIOR, DAY)[3] == 2
    for before, after in (
        (b"Resources:", b"Plus a unit for each share. Resources:"),
        (b"closed prior", b"closed with an additional right prior"),
        (b"<hr/>", b"<p>One buyer share for each unit.</p><hr/>"),
        (b"<hr/>", b"<hr/><em>USD 2.00 at closing.</em>"),
        (b"<hr/>", b'<div class="newscontentbox2"></div><hr/>'),
        (b"Begin FooterHTAEmail.html", b"Unrecognized footer"),
        (b"December 29, 2026</td>", b"December 30, 2026</td>"),
    ):
        try:
            rejected = source.components(KEY, TITLE, page.replace(before, after), PRIOR, DAY)
        except ValueError:
            rejected = None
        assert rejected is None



def test_preseal_screen_uses_the_exact_checked_payload():
    from unittest.mock import patch
    from pathlib import Path
    from test_aegis_context import Context
    from deploy import aegis_daily as daily

    fixture = Context()
    fixture.setUp()
    received = []
    state = {"session": str(PRIOR)}

    def screen(raw, decoded):
        received.append((raw, decoded))
        daily._screen(None, state, "prior", fixture.obs, raw, decoded=decoded)

    try:
        with patch.object(extra, "acquire", return_value=dict(exchange={}, prices={}, reference=None, listings={})), \
                patch.object(context, "decode", wraps=context.decode) as decoder, \
                patch.object(daily.ledger, "market_context") as market, \
                patch.object(daily.ledger.aegis_panel, "roll") as panel:
            raw = context.acquire(Path("synthetic"), DAY, fixture.obs, tracked={}, screen=screen)
            assert decoder.call_count == 1 and len(received) == 1 and received[0][0] == raw
            prices, rates, terms = received[0][1]
            market.assert_called_once_with(state, DAY, prices, rates)
            panel.assert_called_once_with(state, fixture.obs, "prior", **terms)
            assert context.decode(raw, DAY, fixture.obs) == received[0][1]
            assert decoder.call_count == 2
    finally:
        fixture.doCleanups()


def test_legacy_component_alert_reuses_one_table_and_reserves_ambiguous_symbol(monkeypatch):
    parse = source._Table.feed
    seen = []

    def count(self, text):
        seen.append(text)
        return parse(self, text)

    monkeypatch.setattr(source._Table, "feed", count)
    data = dict(feed=_data(FEED), pages={KEY: _data(PAGE + SPECIAL)})
    assert extra._alerts(data, PRIOR, DAY, STAMP, components=True, legacy=True) == {
        "ABC": (CODE, Decimal("32.40"), Decimal("2"))}
    assert seen == [(PAGE + SPECIAL).decode()]
    data["pages"][KEY] = _data(PAGE + b"<p>Additional payment of $2.00.</p>")
    assert extra._alerts(data, PRIOR, DAY, STAMP, components=True, legacy=True) == {}
    second = "ECA2026-100"
    entry = FEED[FEED.index(b"<item>"):FEED.index(b"</item>")+7].replace(KEY.encode(), second.encode())
    data["feed"] = _data(FEED.replace(b"</channel>", entry+b"</channel>"))
    data["pages"][second] = _data(PAGE.replace(b"2026 - 99", b"2026 - 100"))
    with pytest.raises(ValueError):
        extra._alerts(data, PRIOR, DAY, STAMP, components=True, legacy=True)
