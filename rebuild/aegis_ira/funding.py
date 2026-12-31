"""One held, cash-only comparison. Never grant or infer authority to spend."""
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import re

from . import evidence, observer
from .observer import _require


_SELECTION = ("close", "next", "shared_sha256", "lineage")
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _confirmation(owner, model):
    _require(type(owner) is dict and owner.keys() == {"cash", "settled", "clear", "confirmed", *_SELECTION})
    _require(owner["settled"] is True and owner["clear"] is True)
    _require(all(type(owner[k]) is str and owner[k] == model[k] for k in _SELECTION))
    text = owner["cash"]
    _require(type(text) is str and re.fullmatch(r"(?:0|[1-9][0-9]{0,15})\.[0-9]{2}", text))
    cash = Decimal(text)
    confirmed, deadline = owner["confirmed"], model["deadline"]
    _require(cash > 0 and type(confirmed) is int and type(deadline) is int
             and 0 < confirmed < deadline <= confirmed + 300_000)
    return cash, _EPOCH + timedelta(milliseconds=confirmed), _EPOCH + timedelta(milliseconds=deadline)


def _window(schedule, at):
    if schedule.prior + timedelta(minutes=45) <= at < schedule.start:
        return "preopen"
    _require(schedule.window(at) == "opening")
    return "opening"


def _missing(items):
    _require(tuple(k for k, _ in items) == observer._OBLIGATIONS)
    mask = 0
    for bit, (key, value) in enumerate(items):
        if value is None:
            _require(key in ("pending_transfer_in", "pending_transfer_out"))
            mask |= 1 << bit
        else:
            _require(type(value) is Decimal and value == 0)
    _require(mask in (0, 2, 4, 6))
    return mask


def _compare(provider, expected, owner, model):
    cash, confirmed, expires = _confirmation(owner, model)
    assets = observer._inputs(provider, expected, model)
    schedule = evidence._Schedule(model)
    marks = evidence._marks(model, assets, schedule.day)
    lineage, shared, receipt = model["lineage"], model["shared_sha256"], model["receipt"]
    start = evidence._now()
    _require(schedule.prior + timedelta(minutes=45) <= confirmed <= start < expires)
    window = _window(schedule, start)
    _require(_window(schedule, confirmed) == window)

    identities = []
    report, sample = evidence.inspect(provider, expected, model, on_identity=identities.append)
    if report["issue"] == "identity":
        return {"conflict": True}
    _require(type(sample) is evidence.Observations and identities == [sample.account])
    _require(sample.close == schedule.day and sample.opening == schedule.opening and sample.marks == marks
             and (sample.lineage, sample.shared_sha256, sample.receipt) == (lineage, shared, receipt))
    _require(sample.settled is sample.approved_cap is None and sample.trading is False)
    _require(sample.multiplier == sample.max_multiplier == 1 and sample.cash == sample.equity == sample.power == cash)
    _require(sample.positions == sample.orders == sample.activities == ())
    missing = _missing(sample.obligations)
    opening = window == "opening"
    _require(sample.is_open is opening and sample.next_close == schedule.end
             and sample.next_open == (schedule.later_open if opening else schedule.start))
    _require(report["held"] is True and report["trading"] is report["bound"] is False and report["identity"] is True
             and report["roth"] in ("broker", "owner") and report["marks"] == report["assets"] == len(marks)
             and report["positions"] == report["orders"] == report["activities"] == 0
             and report["clock"] == ("opening" if opening else "closed")
             and report["missing"] == missing and report["obligations"] == ("unknown" if missing else "clear")
             and report["funding"] == ("unknown" if missing else "observed")
             and report["issue"] == ("obligations" if missing else "none" if opening else "window"))

    final = evidence._now()
    _require(start <= sample.observed <= sample.received <= final < expires and sample.broker < expires
             and final - sample.observed <= evidence._FRESH and abs(final - sample.broker) <= evidence._FRESH)
    _require(all(_window(schedule, at) == window for at in (sample.observed, sample.received, sample.broker, final)))
    return {"matched": True, "missing": missing, "window": window}


def compare(provider: dict, expected: str, owner: dict, model: dict) -> dict:
    """Return a categorical held result or fail without exposing private inputs or provider text."""
    try:
        return _compare(provider, expected, owner, model)
    except Exception:
        pass
    raise ValueError("Funding rehearsal blocked")
