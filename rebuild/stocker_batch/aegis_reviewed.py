"""Historical comparisons authorized by an independent, reviewed release only."""

from dataclasses import dataclass
from datetime import date
from typing import Final
import re

from .aegis_books import require


def _rule():
    from aegis_capture.rate_rule import rate_screen

    require(callable(rate_screen))
    return rate_screen


@dataclass(frozen=True, slots=True)
class Close:
    day: date
    previous: str
    receipt: str
    observation: str
    supplement: str
    reviews: str
    lineage: str

    def __post_init__(self):
        require(type(self.day) is date)
        for value in (self.previous, self.receipt, self.observation, self.supplement,
                      self.reviews, self.lineage):
            require(type(value) is str and re.fullmatch("[0-9a-f]{64}", value) and value != "0" * 64)

    def inputs(self, previous, receipt, observation, supplement):
        require((previous, receipt, observation, supplement) ==
                (self.previous, self.receipt, self.observation, self.supplement))

    def outcome(self, audit, reviews, lineage):
        require(type(audit) is list and len(audit) in (1, 2)
                and all(isinstance(row, dict) and row.get("symbol") for row in audit)
                and audit[0].get("rule") == "unowned-rate")
        if len(audit) == 2:
            require(audit[1].get("rule") in ("foreign-special", "unowned-window")
                    and audit[0]["symbol"] != audit[1]["symbol"])
        require((reviews, lineage) == (self.reviews, self.lineage))

    def compare(self, state, observation, previous, terms, *, unheld):
        require(observation.receipt.session == self.day and unheld is not None)
        actual, reference, audit = _rule()(state, observation, previous, terms, unheld=unheld)
        require(actual is not None and reference is not actual and reference == actual)
        return actual, reference, audit, None


def _spin_rule():
    from aegis_capture.spin import reconstruct

    require(callable(reconstruct))
    return reconstruct


@dataclass(frozen=True, slots=True)
class SpinClose(Close):
    """Only the paired ESLT and FLEX correction, with an independently reviewed field mask."""

    match: str

    def __post_init__(self):
        from aegis_capture.spin import Review

        Close.__post_init__(self)
        require(self.day == date(2026, 12, 31))
        Review.check_match(self.match)

    def compare(self, state, observation, previous, terms, *, unheld):
        return _spin_rule()(state, observation, previous, terms, unheld=unheld, match=self.match)

    def outcome(self, audit, reviews, lineage):
        require(type(audit) is list and len(audit) == 2)
        expected = (("unowned-rate", "ESLT", "2026-12-21"), ("spin-identity", "FLEX", "2027-01-04"))
        for row, terms in zip(audit, expected, strict=True):
            require(type(row) is dict and row.keys() == {"rule", "symbol", "ex_date", "prior", "current"}
                    and (row["rule"], row["symbol"], row["ex_date"]) == terms
                    and row["prior"] != row["current"])
            for key in ("prior", "current"):
                require(type(row[key]) is str and re.fullmatch("[0-9a-f]{64}", row[key])
                        and row[key] != "0" * 64)
        require((reviews, lineage) == (self.reviews, self.lineage))


# Never load this from the archive, a task receipt or a rehearsal response.
CLOSES: Final[tuple[Close, ...]] = ()


def lookup(day: date) -> Close | None:
    require(type(CLOSES) is tuple and all(type(record) in (Close, SpinClose) for record in CLOSES))
    if not CLOSES:
        return None
    by_day = {record.day: record for record in CLOSES}
    require(len(by_day) == len(CLOSES))
    if day in by_day:
        _rule()  # Even a warm restart needs a complete release.
        if isinstance(by_day[day], SpinClose):
            _spin_rule()
    return by_day.get(day)
