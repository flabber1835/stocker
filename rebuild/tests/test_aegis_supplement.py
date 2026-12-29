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
