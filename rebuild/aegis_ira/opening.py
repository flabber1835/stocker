"""Held cash-formation illustration. No broker writes or manufactured execution evidence."""
from datetime import date, timedelta
from decimal import localcontext
from http.client import HTTPException
from uuid import UUID

from pydantic import TypeAdapter

from . import guard, observer, sizing
from stocker_batch import rc1_fractional_sizing
from stocker_batch.planning import closing_calendar
from stocker_batch.v3_allocation import BILL

_MODEL = {"close", "next", "deadline", "lineage", "shared_sha256", "receipt", "target", "nav", "blocked",
          "assets", "portfolio", "marks", "source"}
_REASONS = {"input", "response", "stale", "missing", "identity", "subtype", "restriction", "obligations",
            "configuration", "positions", "orders", "incomplete", "changed", "asset", "transport", "funding"}
_MONEY = TypeAdapter(guard.Money)


def _window(day, model):
    """Host time only. No broker clock or quote evidence is available."""
    cal = closing_calendar(day)
    accepted = cal.session_close(day).to_pydatetime() + timedelta(minutes=45)
    begin, end = guard.opening_window(day, date.fromisoformat(model["next"]))
    now = observer.time_ns() // 1_000_000
    observer._require(int(accepted.timestamp() * 1000) <= now < model["deadline"], "stale")
    if now < int(begin.timestamp() * 1000):
        return "before"
    return "inside" if now < int(end.timestamp() * 1000) else "after"


def _basket(model, validated, capacity, cash, power):
    book, nav, prices, target, equities = validated
    required = equities | ({BILL} if target < 1 else set())
    observer._require(required and len(equities) <= 20, "funding")
    if not _MONEY.validate_python(capacity, strict=True):
        return "unfunded", []
    allocation = rc1_fractional_sizing._allocate(book, nav, target, cash=capacity, balances={}, quotes=prices,
                                               resize=True, carry={}, max_episodes=True)
    gross = allocation.budgets
    observer._require(not allocation.retain and gross.keys() <= required, "funding")
    if gross.keys() != required:
        return "insufficient", []
    gross = sizing._reserve_rounding(allocation, capacity, model["marks"]).budgets

    # Use actual checked instruments and the allocator's priority. A full Plan
    # would require an independent mandate and settlement evidence we lack.
    lines = {}
    for sid, budget in gross.items():
        mark = model["marks"][sid]
        lines[rc1_fractional_sizing._key(sid)] = guard.Line(
            asset=UUID(mark["asset_id"]), symbol=mark["symbol"], raw_close=prices[sid],
            start=guard.ZERO, sell=guard.ZERO, buy=budget)
    try:
        guard.check_exposure(gross, {True: guard.ZERO, False: guard.ZERO}, capacity, target)
        purchases = guard.funded_group({key: line.buy for key, line in lines.items()}, allocation.entry_slots,
                                       cash=cash, power=power, capacity=capacity)
    except guard._Hold as exc:
        if exc.args[0] in ("minimum", "funding"):
            return "insufficient", []
        raise
    observer._require([p.security_id for p in purchases] == list(lines), "funding")
    legs = [dict(id=str(line.asset), symbol=line.symbol, notional=format(purchase.notional, ".2f"))
            for line, purchase in zip(lines.values(), purchases, strict=True)]
    return "illustrated", legs


def _inspect(reader, expected, assets, report):
    # A number match alone is not a completed identity check. Do not publish
    # provisional identity on an interrupted or inconsistent second read.
    observed = {}
    initial = observer._snapshot(reader, expected, observed, permit_inventory=True)
    positions, orders = initial[3:]
    targets = {} if positions or orders else assets
    for uid, symbol in targets.items():
        observer._require(uid != initial[0]["id"] and symbol != expected, "asset")
        item = reader.get(observer._ASSET + uid)
        observer._required(item, "id", "symbol", "class", "status", "tradable", "fractionable")
        observer._require(item["id"] == uid and item["symbol"] == symbol and item["class"] == "us_equity"
                          and item["status"] == "active" and item["tradable"] is True
                          and item["fractionable"] is True, "asset")
        report["assets"] += 1
    observer._snapshot(reader, expected, observed, initial, permit_inventory=True)
    reader.remaining()
    report.update(observed)
    observer._require(not positions, "positions")
    observer._require(not orders, "orders")
    return initial[:3]


def observe(provider: dict, expected: str, model: dict) -> dict:
    """Illustrate an entire first opening or return no legs. Execution always remains held."""
    report = dict(version=1, held=True, trading=False, bound=False, result="blocked", reason="response",
                  identity=False, roth="unknown", obligations="unknown", funding="unchecked",
                  positions=-1, orders=-1, assets=0, window="unknown", legs=[])
    independent = type(model) is dict and model.get("source") == "independent"
    discrepancy = False
    try:
        with localcontext() as ctx:
            ctx.prec = 64
            assets = observer._inputs(provider, expected, model)
            observer._require(model.keys() == _MODEL and model["source"] in ("seed", "independent", "replay"),
                              "input")
            try:
                validated = sizing._read(model)
                observer._require(all(int(model[k], 16) for k in ("lineage", "shared_sha256", "receipt")), "funding")
            except Exception:
                raise observer._Blocked("funding") from None
            day = validated[0].session
            start = _window(day, model)
            with observer._Reader(provider, model["deadline"]) as reader:
                account, _, capacity = _inspect(reader, expected, assets, report)
            cash, power = observer._decimal(account["cash"]), observer._decimal(account["buying_power"])
            discrepancy = abs(cash - power) > 1
            observer._require(not discrepancy, "funding")
            try:
                status, legs = _basket(model, validated, capacity, cash, power)
            except Exception:
                raise observer._Blocked("funding") from None
            reader.remaining()
            end = _window(day, model)
            report.update(window=end if start == end else "unknown", funding=status)
            if status == "illustrated":
                report.update(result="illustrated", reason="none", legs=legs)
            else:
                report["reason"] = "funding"
    except observer._Blocked as exc:
        reason = exc.args[0]
        report["reason"] = reason if reason in _REASONS else "response"
        if reason == "funding":
            report["funding"] = "model_blocked"
        if reason == "obligations" and report["obligations"] == "clear":
            report["obligations"] = "unknown"
    except (HTTPException, OSError):
        report["reason"] = "transport"
    except Exception:
        report["reason"] = "response"

    # Never turn absent execution evidence into an affirmative simulation.
    blockers = ["emergency_hold", "authority", "settlement", "reconciliation", "broker_clock", "quotes"]
    if not independent:
        blockers.append("independent_close")
    if report["roth"] != "broker":
        blockers.append("roth")
    if report["obligations"] != "clear":
        blockers.append("obligations")
    if report["window"] != "inside":
        blockers.append("window")
    if discrepancy:
        blockers.append("cash_power")
    if report["result"] == "blocked":
        blockers.append("observation")
    report["blockers"] = blockers
    return report
