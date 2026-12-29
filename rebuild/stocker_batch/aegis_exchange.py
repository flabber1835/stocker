"""Recognize a narrow completed USD cash exit in public Nasdaq evidence."""

from datetime import datetime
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
REVISION = r"\b(?:amend\w*|correct\w*|revis\w*|rescind\w*|cancel\w*|withdraw\w*|supersed\w*)\b"


def targets(headline):
    """Scope possible conflicts by the feed, before discarding unsuccessful pages."""
    return {name.upper() for name in re.findall(
        r"\(\s*(?:[A-Za-z]+:\s*)?([A-Za-z][A-Za-z0-9.-]{0,14})\s*\)", headline)
        if name.lower() not in {"closed", "updated", "amended", "corrected", "revised"}}


def candidates(raw, stamp, *, strict=False):
    """A headline is a discovery hint only. Never follow links from a document."""
    require(len(raw) <= 256 * 1024 and b"<!DOCTYPE" not in raw.upper() and b"<!ENTITY" not in raw.upper())
    feed = ElementTree.fromstring(raw.decode("utf-8-sig"))
    require(feed.tag == "rss" and feed.findtext("channel/title") == "NASDAQTrader.com")
    results = {}
    for item in feed.findall("channel/item"):
        link = re.fullmatch(LINK, item.findtext("link", ""))
        title = item.findtext("title", "")
        status = re.search(r"\bclosed\b", title, re.I) or strict and re.search(REVISION, title, re.I)
        if link and status and re.search(r"\bmerger\b", title, re.I):
            key = link[1]
            require(key not in results and title.startswith(key + " - ")
                    and parsedate_to_datetime(item.findtext("pubDate")) <= stamp)
            results[key] = title.split(" - ", 1)[1]
    require(len(results) <= 12 and (not strict or all(targets(title) for title in results.values())))
    return results


class _Table(HTMLParser):
    def __init__(self, strict=False):
        super().__init__()
        self.strict = strict
        self.rows = []
        self.title = ""
        self.text = []
        self.outside = []
        self.tag = None
        self.section = None
        self.sidebar = []

    def _article(self, tag, attrs):
        """A full Nasdaq page embeds the notice inside a separate layout table."""
        if tag == "html":
            require(not self.section and not self.tag and not self.title and not self.rows
                    and not self.text and not any(line.strip() for line in self.outside))
            self.section = "site"
        if not self.section:
            return True
        if tag == "div":
            fields = dict(attrs)
            if fields.get("id") == "MainContainer":
                require(self.section == "site" and self.title)
                self.section = "sidebar"
            if "newscontentbox2" in (fields.get("class") or "").split():
                require(self.section == "sidebar")
                sidebar = " ".join(" ".join(self.sidebar).split())
                require(not sidebar or re.fullmatch(
                    r"Category: Industry Announcement Markets Impacted: The Nasdaq Stock Market "
                    r"Contact Information: (?:Nasdaq (?:Corporate Data Operations|Trading Services) "
                    r"at \+1 \d{3} \d{3} \d{4} ){1,2}Resources: (?:SEC Filing|Press Release)", sidebar))
                self.section = "notice"
        if tag == "hr" and self.section == "notice":
            require(self.rows and not self.tag)
            self.section = "separator"
        if self.section == "sidebar":
            require(tag != "p")
        return self.section == "notice" or tag == "title"

    def handle_comment(self, data):
        if self.section and data.strip() == "Begin FooterHTAEmail.html":
            require(self.section == "separator")
            self.section = "footer"

    def handle_starttag(self, tag, attrs):
        if self.strict and not self._article(tag, attrs):
            return
        if tag in ("title", "td", "th", "p"):
            if self.strict and self.tag:
                # A paragraph can format content inside a cell. Never let it
                # replace preceding text or detach the rest of the cell.
                require(self.tag in ("td", "th") and tag == "p")
                self.parts.append(" ")
                return
            self.tag, self.parts = tag, []

    def handle_data(self, data):
        if self.tag:
            self.parts.append(data)
        elif self.section == "sidebar":
            self.sidebar.append(data)
        elif self.section in (None, "notice", "separator"):
            self.outside.append(data)

    def handle_endtag(self, tag):
        if self.tag != tag:
            if self.strict and tag == "p" and self.tag in ("td", "th"):
                self.parts.append(" ")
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


def _parse(page, *, strict=False):
    table = _Table(strict)
    table.feed(page.decode("utf-8-sig"))
    table.close()
    require(not strict or table.tag is None and table.section in (None, "footer"))
    return table


def completed(key, headline, page, prior, day):
    """Compatibility reader for sealed pre-component contexts."""
    return _completed(key, headline, _parse(page), prior, day)


LABELS = ("CUSIP#:", "Symbol:", "Last Trading Date:", "Merger Consideration:")
CLOSED = (r"\bthe merger closed (?:prior to (?:the )?market open|before (?:the )?market open) on "
          r"([A-Z][a-z]+ [0-9]{1,2}, [0-9]{4})\.")


def _article_terms(table, headline, ticker, prior, day):
    """Validate the full closing paragraph before removing any administrative wording."""
    issue, suspend = "Company Name/Issue:", "Marketplace Effective Date for Suspension:"
    labels = {*LABELS, issue, suspend}
    require(len(table.rows) == 2 * len(labels) and set(table.rows[::2]) == labels)
    fields = dict(zip(table.rows[::2], table.rows[1::2], strict=True))
    issuer = re.fullmatch(r"(.{1,150}?) (?:Class [A-Z] )?Common Stock", fields[issue])
    require(issuer and headline.endswith(f"{issuer[1]} ({ticker})"))
    require(datetime.strptime(fields[suspend], "%B %d, %Y").date() > day)
    # A price, contingent right or other transfer cannot be part of a party name.
    party = r"[A-Za-z][A-Za-z .,&'-]{0,120}(?:Inc\.?|Corp\.?|Corporation|LLC|Ltd\.?)"
    target = re.escape(f"{issuer[1]} ({ticker})")
    buyer = party + r" \([A-Z][A-Z0-9.]{0,9}\)"
    meeting = (r"At a special meeting held on [A-Z][a-z]+ \d{1,2}, \d{4}, the shareholders of " + target
               + r" approved the proposed merger with (?:and into )?" + buyer + r"\. The merger")
    consent = (r"The merger of " + target + " with " + buyer + " and " + party
               + r", an indirect wholly owned subsidiary of " + party + " was approved by way of written consent and")
    date = f"{day:%B} {day.day}, {day.year}"
    closing = " closed prior to the market open on " + re.escape(date) + r"\."
    last = f"{prior:%B} {prior.day}, {prior.year}"
    halt = (r" (?:In anticipation of the closing, the|The) stock was halted immediately following the "
            r"after-hours session at or around \d{1,2}:\d{2} p\.m\. on " + re.escape(last)
            + r"\. The stock will remain halted on the day of closing \(" + re.escape(f"{day:%B} {day.day}")
            + r"(?:st|nd|rd|th)\) and will be suspended effective " + re.escape(fields[suspend])
            + r"\. The details are as follows:")
    for i, line in enumerate(table.text):
        if re.fullmatch("(?:" + meeting + "|" + consent + ")" + closing + halt, line):
            require(not re.search(r"\b(?:receive\w*|payments?|cash|stock|shares?|rights?|units?|consideration|USD)\b",
                                  line.split(" closed prior to the market open on ")[0], re.I))
            table.text[i] = "The merger closed prior to the market open on " + date + "."
    table.rows = [item for label in LABELS for item in (label, fields[label])]


def _completed(key, headline, table, prior, day):
    """Return no evidence unless every term is explicit. No date or price inference."""
    number = key.removeprefix("ECA").replace("-", " - ")
    if table.title != f"Equity Corporate Actions Alert #{number} {headline}":
        return None
    rows = table.rows
    terms = {}
    for label in LABELS:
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
    if table.section:
        _article_terms(table, headline, ticker, prior, day)
    body = " ".join(table.text)
    phrases = re.findall(CLOSED, body, re.I)
    if (phrases != [f"{day:%B} {day.day}, {day.year}"]
            or re.search(r"\b(contingent|CVR|election|rescinded|canceled|cancelled|amended)\b", body, re.I)):
        return None
    return ticker, cusip, Decimal(price[1])


def _complete_text(table, headline, ticker):
    """Require an accounted-for notice, including text outside paragraphs."""
    require(targets(headline) == {ticker} and re.search(r"\bclosed\b", headline, re.I)
            and not re.search(REVISION, headline, re.I))
    subject = re.sub(r"\b(?:all[ -])?cash merger\b", "merger", headline.replace(f"({ticker})", ""), flags=re.I)
    require(not re.search(r"[$€£]|\d[./]\d|\b(USD|shares?|cash|payments?|stock|rights?|units?|consideration)\b",
                          subject, re.I))
    # Permit formatting around a field but no orphan value, unknown term or
    # extra cell. All four label/value pairs have been validated by _completed.
    require(len(table.rows) == len(LABELS) * 2 and set(table.rows[::2]) == set(LABELS))
    require(all(not line.strip() or line.strip() in (headline, table.title) for line in table.outside))


def legacy_alert(key, headline, page, prior, day, *, components):
    """Preserve the original symbol reservation even when consideration is unsupported."""
    table = _parse(page)
    terms = _completed(key, headline, table, prior, day)
    if not terms:
        return None
    if components:
        try:
            terms = _consideration(table, headline, terms, legacy=True)
        except ValueError:
            return terms[0], None
    return terms[0], terms[1:]


def components(key, headline, page, prior, day, *, legacy=False):
    """Strict completion with either one cash price or one separately quantified extra right."""
    table = _parse(page, strict=not legacy)
    terms = _completed(key, headline, table, prior, day)
    if not terms:
        return None
    return _consideration(table, headline, terms, legacy=legacy)


def _consideration(table, headline, terms, *, legacy):
    if not legacy:
        _complete_text(table, headline, terms[0])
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
        if not legacy and re.fullmatch(
                r"Nasdaq \(Nasdaq: [A-Z]{1,5}\) is a leading global provider\. "
                r"(?:The exchange|Nasdaq) has [\d,]+ total listings with a market value of approximately "
                r"\$\d+(?:\.\d+)? trillion\.", line):
            continue
        if legacy and re.match(r"^Nasdaq \(Nasdaq: [A-Z]{1,5}\) is a leading global provider\b", line):
            line = re.sub(r"total listings with a market value of approximately \$[0-9.]+ trillion\.",
                          "", line, count=1)
        match = re.fullmatch(pattern, line, re.I)
        if match:
            extras.append(Decimal(match[1]))
        else:
            if not legacy:
                require(not line or re.fullmatch(CLOSED, line, re.I))
            rest.append(line)
    residual = " ".join(rest)
    if (len(extras) > 1 or any(value <= 0 for value in extras)
            or len(re.findall(r"\$\s*\d", residual)) != 1
            or re.search(r"\b(dividends?|distributions?|additional|plus|contingent|CVR|election|amended|"
                         r"rescind\w*|cancel\w*|withholding|escrow|proration|warrants?)\b", residual, re.I)):
        raise ValueError("Unresolved additional merger consideration")
    return (*terms, extras[0] if extras else Decimal(0))
