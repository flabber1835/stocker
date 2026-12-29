"""Recognize a narrow completed USD cash exit in public Nasdaq evidence."""

from decimal import Decimal
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
import re
from xml.etree import ElementTree

from .aegis_books import require
from .rc1_evidence import valid_cusip

HOST = "www.nasdaqtrader.com"
FEED = "/rss.aspx?feed=currentheadlines&categorylist=105"
ALERT = "/TraderNews.aspx?id="
LINK = r"https?://www\.nasdaqtrader\.com/TraderNews\.aspx\?id=(ECA[0-9]{4}-[0-9]{1,5})"


def candidates(raw, stamp):
    """A headline is a discovery hint only. Never follow links from a document."""
    require(len(raw) <= 256 * 1024 and b"<!DOCTYPE" not in raw.upper() and b"<!ENTITY" not in raw.upper())
    feed = ElementTree.fromstring(raw.decode("utf-8-sig"))
    require(feed.tag == "rss" and feed.findtext("channel/title") == "NASDAQTrader.com")
    results = {}
    for item in feed.findall("channel/item"):
        link = re.fullmatch(LINK, item.findtext("link", ""))
        title = item.findtext("title", "")
        if link and re.search(r"\bclosed\b", title, re.I) and re.search(r"\bmerger\b", title, re.I):
            key = link[1]
            require(key not in results and title.startswith(key + " - ")
                    and parsedate_to_datetime(item.findtext("pubDate")) <= stamp)
            results[key] = title.split(" - ", 1)[1]
    require(len(results) <= 12)
    return results


class _Table(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.title = ""
        self.text = []
        self.outside = []
        self.tag = None

    def handle_starttag(self, tag, attrs):
        if tag in ("title", "td", "th", "p"):
            self.tag, self.parts = tag, []

    def handle_data(self, data):
        if self.tag:
            self.parts.append(data)
        else:
            self.outside.append(data)

    def handle_endtag(self, tag):
        if self.tag != tag:
            return
        value = " ".join("".join(self.parts).split())
        if tag in ("td", "th"):
            self.rows.append(value)
        elif tag == "title":
            require(not self.title)
            self.title = value
        else:
            self.text.append(value)
        self.tag = None


def completed(key, headline, page, prior, day):
    """Return no evidence unless every term is explicit. No date or price inference."""
    table = _Table()
    table.feed(page.decode("utf-8-sig"))
    table.close()
    number = key.removeprefix("ECA").replace("-", " - ")
    if table.title != f"Equity Corporate Actions Alert #{number} {headline}":
        return None
    rows = table.rows
    terms = {}
    for label in ("CUSIP#:", "Symbol:", "Last Trading Date:", "Merger Consideration:"):
        if rows.count(label) != 1 or rows.index(label) + 1 == len(rows):
            return None
        terms[label] = rows[rows.index(label) + 1]
    last = terms["Last Trading Date:"]
    ticker = terms["Symbol:"]
    cusip = terms["CUSIP#:"]
    price = re.fullmatch(r"\$([0-9]{1,7}(?:\.[0-9]{1,6})?) (?:for each share held|per share)(?: in cash)?\.?",
                         terms["Merger Consideration:"])
    if not (valid_cusip(cusip) and re.fullmatch("[A-Z][A-Z0-9.]{0,9}", ticker)
            and f"({ticker})" in headline and price and Decimal(price[1]) > 0
            and last == f"{prior:%B} {prior.day}, {prior.year}"):
        return None
    body = " ".join(table.text)
    phrases = re.findall(r"\bthe merger closed (?:prior to (?:the )?market open|before (?:the )?market open) on "
                         r"([A-Z][a-z]+ [0-9]{1,2}, [0-9]{4})\.", body, re.I)
    if (phrases != [f"{day:%B} {day.day}, {day.year}"]
            or re.search(r"\b(contingent|CVR|election|rescinded|canceled|cancelled|amended)\b", body, re.I)):
        return None
    return ticker, cusip, Decimal(price[1])


def components(key, headline, page, prior, day):
    """Strict completion with either one cash price or one separately quantified extra right."""
    terms = completed(key, headline, page, prior, day)
    if not terms:
        return None
    table = _Table()
    table.feed(page.decode("utf-8-sig"))
    table.close()
    price = r"\$([0-9]{1,7}(?:\.[0-9]{1,6})?)"
    # Do not infer entitlement from a record date for a different population of holders.
    pattern = (r"(?:In addition(?: to (?:the )?merger consideration)?,? )?"
               r"(?:each (?:shareholder|holder)|(?:shareholders|holders)) (?:at|immediately prior to) "
               r"(?:the )?(?:effective time|closing)(?: of the merger)? (?:will receive|is entitled to) "
               r"(?:an? )?(?:additional )?special cash dividend of " + price + r" (?:per share|for each share held)\.")
    extras, rest = [], [headline, *table.rows, *table.outside]
    for line in table.text:
        # An exchange footer quotes the total value of its listings. Exempt
        # only that aggregate, never any additional text in the paragraph.
        if re.match(r"^Nasdaq \(Nasdaq: [A-Z]{1,5}\) is a leading global provider\b", line):
            line = re.sub(r"total listings with a market value of approximately \$[0-9.]+ trillion\.",
                          "", line, count=1)
        match = re.fullmatch(pattern, line, re.I)
        if match:
            extras.append(Decimal(match[1]))
        else:
            rest.append(line)
    residual = " ".join(rest)
    if (len(extras) > 1 or any(value <= 0 for value in extras)
            or len(re.findall(r"\$\s*\d", residual)) != 1
            or re.search(r"\b(dividends?|distributions?|additional|plus|contingent|CVR|election|amended|"
                         r"rescind\w*|cancel\w*|withholding|escrow|proration|warrants?)\b", residual, re.I)):
        raise ValueError("Unresolved additional merger consideration")
    return (*terms, extras[0] if extras else Decimal(0))
