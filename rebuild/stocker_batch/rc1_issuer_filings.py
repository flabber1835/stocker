"""Independently reviewed SEC filing groups for execution-only issuer evidence."""

from datetime import timedelta
from hashlib import sha256
from html.parser import HTMLParser
import re
from typing import Annotated, Literal
from unicodedata import normalize

from pydantic import AwareDatetime, Field, RootModel, model_validator

from .planning import Contract


Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
CIK = Annotated[str, Field(pattern=r"^[0-9]{10}$")]
Archive = Annotated[str, Field(pattern=(
    r"^https://www\.sec\.gov/Archives/edgar/data/[1-9][0-9]{0,9}/[0-9]{18}/[A-Za-z0-9_-]{1,128}\.html?$"))]
Ticker = Annotated[str, Field(pattern=r"^[A-Z0-9]+(?:-[A-Z])?$", max_length=16)]
MAX_AGE = timedelta(days=30)


def _text(value):
    return " ".join(normalize("NFC", value).casefold().split())


class _Visible(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = []
        self.row = False

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        style = attributes.get("style") or ""
        if (tag in {"script", "style", "template", "noscript", "ix:hidden"} or "hidden" in attributes
                or attributes.get("aria-hidden") == "true" or self.hidden and self.hidden[-1] == tag
                or re.search(r"display\s*:\s*none|visibility\s*:\s*hidden", style, re.I)):
            self.hidden.append(tag)
        elif not self.hidden and (tag == "tr" or tag == "p" and not self.row):
            self.row = tag == "tr"
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self.hidden:
            if tag == self.hidden[-1]:
                self.hidden.pop()
        elif tag == "tr" or tag == "p" and not self.row:
            self.row = False
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(" ".join(data.split()))


class Review(Contract):
    cik: CIK
    issuer: str = Field(min_length=2, max_length=256)
    url: Archive
    sha256: Digest
    reviewed: AwareDatetime
    kind: Literal["ADR", "GDR", "NY Reg Shrs"]
    exchange: Literal["NYSE", "Nasdaq", "CBOE", "TXSE"]
    symbols: tuple[Ticker, ...] = Field(min_length=1, max_length=20)
    statement: str = Field(min_length=16, max_length=512)

    @model_validator(mode="after")
    def scope(self):
        if (not int(self.cik) or self.url.split("/")[-3] != str(int(self.cik))
                or self.reviewed.utcoffset() != timedelta(0) or not self.issuer.strip()
                or len({s.replace("-", "") for s in self.symbols}) != len(self.symbols)):
            raise ValueError("Invalid filing scope")
        return self

    def confirms(self, raw):
        if sha256(raw).hexdigest() != self.sha256:
            return False
        parser = _Visible()
        parser.feed(raw.decode("utf-8"))
        parser.close()
        text = " ".join(parser.parts)
        statement = " ".join(self.statement.split())
        if (not re.search(r"(?<!\w)" + re.escape(_text(self.issuer)) + r"(?!\w)", _text(text))
                or not any(re.fullmatch(r"(?:[IVX]+\. )?" + re.escape(statement), " ".join(line.split()))
                           for line in text.splitlines())
                or re.search(r"\b(?:not|no|never|formerly|terminated|delisted)\b", statement, re.I)):
            return False
        if self.kind == "NY Reg Shrs":
            kind = r"new york registered shares?"
        else:
            kind = ("american" if self.kind == "ADR" else "global")
            kind += r" depositary (?:shares?|receipts?)\b.{0,96}?\brepresent(?:s|ing)?\b.{0,96}?\b(?:shares?|stock)"
        match = re.match(kind + r"\b", statement, re.I)
        if not match:
            return False
        tokens = re.split(r"[ /,]+", statement[match.end():].strip())
        return (tokens[-1] == self.exchange and len(tokens) == len(self.symbols) + 1 and all(
            token in (s, s.replace("-", ""), s.replace("-", ".")) for token, s in zip(tokens, self.symbols)))


class Reviews(RootModel):
    root: tuple[Review, ...] = Field(max_length=64)

    @model_validator(mode="after")
    def unique(self):
        symbols = [symbol for review in self.root for symbol in review.symbols]
        if len({r.cik for r in self.root}) != len(self.root) or len(symbols) != len(set(symbols)):
            raise ValueError("Ambiguous filing review")
        return self


class Confirmation(Contract):
    review: Review
    fetched: AwareDatetime | None

    def current(self, now):
        return (self.fetched is not None and self.fetched.utcoffset() == timedelta(0)
                and self.review.reviewed <= self.fetched <= now < self.review.reviewed + MAX_AGE)
