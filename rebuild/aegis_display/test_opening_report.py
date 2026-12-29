"""Offline observer checks with no credentials, server or trading dependencies."""

from contextlib import nullcontext
from datetime import date, datetime, timezone
from decimal import Decimal
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch


spec = importlib.util.spec_from_file_location("opening_report", Path(__file__).with_name("opening_report.py"))
report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(report)


checks = Path(__file__).resolve().parents[1] / "stocker_batch/aegis_inspection.py"
spec = importlib.util.spec_from_file_location("aegis_inspection", checks)
inspection = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inspection)


def require(ok):
    if not ok:
        raise ValueError("held")


class OpeningReport(unittest.TestCase):
    def setUp(self):
        self.prior, self.day = date(2025, 4, 2), date(2025, 4, 3)
        self.db = Mock()
        self.db.execute.return_value.fetchone.return_value = ("on",)
        self.client = object()
        self.close = NS(lineage="lineage", reading=NS(session=self.prior, next_open=self.day, target=.5),
                        marks={"A": NS(symbol="AAA", asset_id="asset", raw_close=100)})
        self.mandate = NS(first=self.day, paper="paper", bill="bill")
        self.actual = NS(cash=Decimal(10), last_equity=Decimal(10), buying_power=Decimal("9.50"), multiplier=1)
        self.account = NS(cash=self.actual.cash, model_dump=lambda **_: {"account": "private"})
        self.verified = NS(account=self.account, buying_power=self.actual.buying_power)
        self.proposal = dict(testudo_origin="seal", request_id=self.close.lineage, exposure="0.5",
                             account={"account": "private"})
        self.saved = dict(proposal=self.proposal, status="preview")
        self.plan = NS(target_session=self.day, exits={}, buys={"AAA": Decimal(10), "BBB": Decimal(1)})
        self.selected = NS(saved=self.saved, plan=self.plan)
        self.guard = Mock()
        self.paper = NS(
            _require=require, _authority=Mock(return_value=("seal", self.guard)),
            disputes=NS(paper_held=Mock(return_value=False)),
            rc1_budget=NS(limited=Mock(side_effect=lambda _: nullcontext())),
            rc1_paper_check=NS(planning_guard=Mock(side_effect=lambda *_: nullcontext()), verify_assets=Mock()),
            testudo_rehearsal=NS(_clock=Mock(), _account=Mock(return_value=self.actual)),
            rc1_approval=NS(_journal=Mock(return_value=False)),
            rc1_fractional_power=NS(_check_power=Mock()),
            rc1_targets=NS(Account=Mock(return_value=self.account)),
            testudo_account=NS(_inventory=Mock(return_value=self.account), Verified=Mock(return_value=self.verified)),
            _formation=Mock(return_value=self.saved),
            paper_morning=NS(utcnow=lambda: datetime(2025, 4, 3, 12, tzinfo=timezone.utc)),
            paper_orders=NS(MARKET_ZONE=timezone.utc),
            v3_broker=NS(observe=Mock(return_value=NS(activity=[], positions=[], cash=Decimal(10)))),
            continuation=NS(observe=Mock(return_value=(self.verified, "parent"))),
            _proposal=Mock(return_value=self.saved),
            rc1_preview=NS(_compile=Mock(return_value=self.selected)),
            rc1_posted=NS(_decisions=Mock(return_value=[dict(symbol="AAA", notional="8.5"),
                                                        dict(symbol="BBB", notional="0")])),
            decimal_text=lambda value: format(value, "f"))

    def preview(self):
        with patch.dict(sys.modules, stocker_batch=NS(aegis_paper=self.paper, aegis_inspection=inspection)):
            return report.preview(self.db, self.client, self.mandate, lambda _: self.mandate, self.close, "source")

    def test_formation_uses_posted_principal_omits_unfunded_and_hides_private_terms(self):
        self.assertEqual(self.preview(), [
            dict(symbol="AAA", side="BUY", amount="8.5", unit="USD", conditional=False)])
        p = self.paper
        p.rc1_budget.limited.assert_called_once_with(self.client)
        p.rc1_paper_check.planning_guard.assert_called_once_with("source", self.day)
        p.rc1_paper_check.verify_assets.assert_called_once_with(self.client, self.account)
        p.rc1_fractional_power._check_power.assert_called_once_with(self.actual)
        p._formation.assert_called_once_with(self.mandate, self.close, self.verified, "seal")
        p.rc1_preview._compile.assert_called_once_with(self.proposal, bind_account=False)
        p.rc1_posted._decisions.assert_called_once_with(self.proposal, self.plan.buys, Decimal(10), Decimal("9.50"))
        self.assertEqual(p.testudo_rehearsal._clock.call_count, 2)
        self.assertEqual(p.testudo_rehearsal._account.call_count, 2)
        self.guard.assert_called_once_with()

    def test_continuation_uses_exact_sales_then_conditional_caps_in_priority_order(self):
        self.mandate.first = self.prior
        self.plan.exits = {"ZZZ": Decimal("1.000000001"), "YYY": Decimal("0.000000001")}
        self.plan.buys = {"BBB": Decimal(8), "AAA": Decimal(9)}
        self.paper.rc1_posted._decisions.return_value = [dict(symbol="BBB", notional="7"),
                                                       dict(symbol="AAA", notional="8")]
        self.assertEqual(self.preview(), [
            dict(symbol="YYY", side="SELL", amount="0.000000001", unit="SHARES", conditional=False),
            dict(symbol="ZZZ", side="SELL", amount="1.000000001", unit="SHARES", conditional=False),
            dict(symbol="BBB", side="BUY", amount="7", unit="USD", conditional=True),
            dict(symbol="AAA", side="BUY", amount="8", unit="USD", conditional=True)])
        self.paper.continuation.observe.assert_called_once_with(
            self.db, self.client, self.mandate, self.close, preflight=True)
        self.paper._proposal.assert_called_once_with(self.mandate, self.close, self.verified, "seal", "parent")
        self.paper.rc1_posted._decisions.assert_called_once_with(self.proposal, self.plan.buys, 17, 17)
        self.paper._formation.assert_not_called()

    def test_conditional_ceiling_includes_the_group_reserve_only_for_sales(self):
        self.mandate.first = self.prior
        self.proposal["aegis_rounding"] = "gross/1"
        self.plan.buys = {"AAA": Decimal(100), "BBB": Decimal(2)}
        self.plan.exits = {"ZZZ": Decimal(1)}
        posted = self.paper.rc1_posted
        posted.rounding_buffer = Mock(return_value=Decimal(".01"))
        posted._decisions.return_value = [dict(symbol="AAA", notional="99"), dict(symbol="BBB", notional="1")]
        self.assertEqual(self.preview()[-1],
                         dict(symbol="BBB", side="BUY", amount="1", unit="USD", conditional=True))
        posted.rounding_buffer.assert_called_once_with(self.plan.buys, Decimal(102))
        ceiling = Decimal("102.01")
        posted._decisions.assert_called_once_with(self.proposal, self.plan.buys, ceiling, ceiling)

        self.plan.exits = {}
        posted._decisions.return_value = [dict(symbol="AAA", notional="8.5"), dict(symbol="BBB", notional="0")]
        self.assertEqual(self.preview(), [
            dict(symbol="AAA", side="BUY", amount="8.5", unit="USD", conditional=False)])
        posted.rounding_buffer.assert_called_once()
        posted._decisions.assert_called_with(self.proposal, self.plan.buys, Decimal(10), Decimal("9.50"))

    def test_rebalance_does_not_publish_prior_equity_as_trade_size(self):
        self.mandate.first = self.prior
        self.plan.exits = {"ZZZ": Decimal("2")}
        self.proposal["testudo_band"] = {"AAA": "5000", "BBB": "1"}
        self.plan.buys = {"AAA": Decimal(5000), "BBB": Decimal(1)}
        self.paper.rc1_posted._decisions.return_value[0]["notional"] = "4999"
        self.assertEqual(self.preview()[1:], [
            dict(symbol="AAA", side="BUY", amount=None, unit="USD", conditional=True)])

    def test_verified_quiet_day(self):
        self.mandate.first = self.prior
        self.plan.buys = {}
        self.assertEqual(self.preview(), [])
        self.guard.assert_called_once_with()

    def test_blocked_or_unverified_must_never_be_reported_as_quiet(self):
        for obj, name, bad in [
            (self.db.execute.return_value.fetchone, "return_value", ("off",)),
            (self.paper.disputes.paper_held, "return_value", True),
            (self.paper.rc1_approval._journal, "return_value", True),
            (self.paper.v3_broker.observe.return_value, "activity", [object()]),
            (self.paper.v3_broker.observe.return_value, "positions", [object()]),
            (self.paper.v3_broker.observe.return_value, "cash", Decimal(11)),
            (self.paper.testudo_rehearsal._account, "side_effect", [self.actual, object()]),
            (self.paper.testudo_rehearsal._clock, "side_effect", [None, ValueError("open")]),
            (self.paper._formation, "side_effect", ValueError("issuer")),
            (self.selected, "saved", dict(self.saved, status="other")),
            (self.plan, "target_session", self.prior),
            (self.plan, "exits", {str(i): Decimal(1) for i in range(63)}),
            (self.close, "lineage", "stale"),
            (self.close.reading, "target", .25),
            (self.paper._authority, "return_value", ("changed", self.guard)),
            (self.account, "model_dump", lambda **_: {"account": "other"}),
            (self.guard, "side_effect", ValueError("revoked")),
        ]:
            with self.subTest(field=name, value=bad):
                # Mock.return_value is a descriptor. Restore its exact value
                # and reprove the good case after every individual rejection.
                original = getattr(obj, name)
                try:
                    setattr(obj, name, bad)
                    with self.assertRaises(ValueError):
                        self.preview()
                finally:
                    setattr(obj, name, original)
                self.assertTrue(self.preview())


if __name__ == "__main__":
    unittest.main()
