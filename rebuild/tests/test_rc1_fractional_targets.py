"""Translate synthetic close allocations without a broker or journal."""

from decimal import Decimal as D, localcontext
from uuid import UUID

import pytest

from stocker_batch import rc1_posted
from stocker_batch.planning import PlanningRefused
from stocker_batch.rc1_fractional_targets import build
from stocker_batch.rc1_targets import Account, Inventory
from test_rc1_fractional_sizing import book, entry, lot


def case(target="1", *, prior="1", intended="100", balances=None, cash="400"):
    shadow = book([lot(0, "held", "8"), lot(2, "sold", "1", "stop")], entry(7, "new", intended))
    tickers = {"held": "X", "sold": "Z", "new": "A", "BIL": "BIL"}
    assets = {name: UUID(int=i) for i, name in enumerate(tickers.values(), 1)}
    plan = dict(shadow_book=shadow.model_dump(mode="json"), shadow_nav="1000",
                action_tickers={k: v for k, v in tickers.items() if k != "BIL"},
                target_session="2026-12-21", close_session=str(shadow.session),
                target_core_exposure=target, prior_exposure=D(prior),
                resize_snapshot="verified" if D(prior) != D(target) else None)
    account = Account(account=UUID(int=10), session=plan["target_session"], prior_equity="2000", cash=cash,
                      assets=assets, balances={"X": "15", "Z": "1"} if balances is None else balances,
                      quotes=dict.fromkeys(assets, "100"), price_session=plan["close_session"])
    return dict(plan=plan, account=account, tickers=tickers, carry={}, omitted=set(), reviewed_outside=set())


def test_resize_preserves_exact_share_terms_and_slot_priority():
    terms = case(".55")
    with localcontext() as ctx:
        ctx.prec = 2
        result = build(**terms)
    assets = terms["account"].assets
    assert result["legs"] == [
        dict(symbol="X", asset_id=str(assets["X"]), starting_shares="15", shares="6.2", retain="8.8"),
        dict(symbol="Z", asset_id=str(assets["Z"]), starting_shares="1", shares="1", retain="0"),
        dict(symbol="A", asset_id=str(assets["A"]), starting_shares="0", notional="110"),
        dict(symbol="BIL", asset_id=str(assets["BIL"]), starting_shares="0", notional="900")]
    assert result["entry_slots"] == {"A": 7}
    assert result["ownership"].keys() == {"X", "A", "BIL"}
    assert result["ownership"]["A"]["episodes"][0]["entry_session"] == "2026-12-21"
    assert result["funding"] == rc1_posted.POLICY and "fractional_residuals" not in result
    proposal = result | {"account": terms["account"].model_dump(mode="json")}
    rc1_posted.validate(proposal, {r["symbol"]: D(r["notional"]) for r in result["legs"] if "notional" in r})
    parked = build(**case("0"))
    assert parked["legs"][-1]["notional"] == "2000" and parked["legs"][-1]["symbol"] == "BIL"
    assert not parked["entry_slots"] and "fractional_residuals" not in parked


def test_missing_shares_need_evidence_and_a_never_funded_exit_needs_no_sale():
    terms = case(balances={}, cash="2000")
    with pytest.raises(PlanningRefused):
        build(**terms)
    terms.update(omitted={"sold"}, carry={"held": D(45)})
    result = build(**terms)
    assert [(r["symbol"], r["notional"]) for r in result["legs"]] == [("A", "200"), ("X", "45")]
    assert result["entry_slots"] == {"A": 7}
    zero = build(**(terms | dict(carry={"held": D(0)})))
    assert zero["fractional_residuals"] == {"X": "0"}
    assert [r["symbol"] for r in zero["legs"]] == ["A"]
    skipped = build(**(terms | dict(carry={}, omitted={"held", "sold"})))
    assert "fractional_residuals" not in skipped and skipped["legs"] == zero["legs"]


def test_preserve_zero_budgets_only_for_eligible_episodes():
    tiny = build(**case(intended=".001"))
    assert tiny["fractional_residuals"] == {"A": "0"}
    assert "funding" not in tiny and not tiny["entry_slots"]
    dust = build(**case(intended=".99"))
    assert dust["legs"][-1]["notional"] == "1.98"
    assert dust["entry_slots"] == {"A": 7} and dust["funding"] == rc1_posted.POLICY
    terms = case(".55", prior=".55")
    with pytest.raises(PlanningRefused):
        build(**terms)
    terms["carry"] = {"BIL": D(0)}
    result = build(**terms)
    assert result["fractional_residuals"] == {"A": "0", "BIL": "0"}
    assert "funding" not in result and len(result["legs"]) == 1
    defensive = case("0", prior="0", balances={}, cash="1")
    defensive["carry"] = {"BIL": D(0)}
    quiet = build(**defensive)
    assert not quiet["legs"] and quiet["fractional_residuals"] == {"BIL": "0"}


def test_rounding_a_continuing_target_to_zero_records_the_sale_and_its_empty_episode():
    terms = case("0.55", balances={"X": "0.000000001", "Z": "0.000000001"}, cash="0")
    result = build(**terms)
    assert [(leg["symbol"], leg["retain"]) for leg in result["legs"]] == [("X", "0"), ("Z", "0")]
    assert result["fractional_residuals"] == {"X": "0", "A": "0", "BIL": "0"}
    assert "funding" not in result


def test_formation_requires_exact_cash_or_independent_migration_inventory():
    terms = case(balances={}, cash="2000")
    plan = terms["plan"]
    plan.update(resize_snapshot="verified", formation=dict(cash="2000", sha256="a" * 64))
    assert [r["symbol"] for r in build(**terms)["legs"]] == ["A", "X"]
    plan["formation"]["cash"] = "1999"
    with pytest.raises(PlanningRefused):
        build(**terms)

    original = terms["account"]
    assets = original.assets | {"O": UUID(int=12)}
    balances = {"A": D(1), "Z": D(1), "O": D(3), "X": D(15)}
    terms["tickers"]["outside"] = "O"
    plan.update(source="historical", action_account=str(UUID(int=11)))
    proof = Inventory(mode="rehearsal", close=plan["close_session"], paper=original.account,
                      shadow=UUID(int=11), bill=assets["BIL"], formation_sha256="a" * 64,
                      activity_sha256="b" * 64, prior_equity="2000", cash="400",
                      positions={name: dict(asset_id=assets[name], shares=str(q)) for name, q in balances.items()})
    terms["account"] = original.model_copy(update=dict(
        balances=balances, assets=assets, cash=D(400), migration=proof, quotes=dict.fromkeys(assets, D(100))))
    with pytest.raises(PlanningRefused):
        build(**terms)
    terms["reviewed_outside"] = {"outside", "new"}
    result = build(**terms)
    assert [leg["symbol"] for leg in result["legs"]] == ["O", "Z", "A", "X"]
    assert result["legs"][2]["notional"] == "140" and result["legs"][2]["starting_shares"] == "1"
    assert result["legs"][3]["notional"] == "420"
    terms["account"] = terms["account"].model_copy(update={"cash": D(401)})
    with pytest.raises(PlanningRefused):
        build(**terms)


@pytest.mark.parametrize("fault", ["symbols", "asset", "quote", "date", "exposure", "resize", "deferred", "unbound"])
def test_rejects_unverified_scope(fault):
    terms = case()
    account = terms["account"]
    if fault == "symbols":
        terms["tickers"].update(held="Z", sold="X")
    elif fault == "asset":
        account.assets["Z"] = account.assets["A"]
    elif fault == "quote":
        del account.quotes["A"]
    elif fault == "date":
        terms["account"] = account.model_copy(update={"price_session": account.session})
    elif fault == "exposure":
        terms["plan"]["prior_exposure"] = D(".25")
    elif fault == "resize":
        terms["plan"]["resize_snapshot"] = "unexpected"
    elif fault == "deferred":
        terms["plan"]["deferred"] = [{}]
    else:
        terms["account"] = account.model_copy(update={"account": UUID(int=0)})
    with pytest.raises(PlanningRefused):
        build(**terms)
