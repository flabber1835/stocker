from dataclasses import replace
from decimal import Decimal
from uuid import UUID

import psycopg
import pytest

from test_rc1_rehearsal_actions import ID, Rehearsal, restart


def test_reviewed_cash_retirement_cancels_a_queued_purchase_only(disposable_database, tmp_path, monkeypatch):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        r = Rehearsal(db, disposable_database, tmp_path, monkeypatch)
        r.next()
        state = r.plan["measurement_state"]
        sid = min(state["prices"].keys() & {lot["security_id"] for lot in r.plan["shadow_book"]["entries"]})
        listing = r.directory[sid]
        ticker = listing["ticker"]
        listing["cusip"] = "594918104"
        deal = dict(id=ID, effective_date=str(r.day), process_date=str(r.day),
                    acquiree_symbol=ticker, acquiree_cusip=listing["cusip"], rate=Decimal("420"))
        r.actions = dict(cash_mergers=[deal])
        review = dict(reference="confirmed retirement", effective=str(r.day),
                      terms=dict(kind="cash", security_id=sid, cash_per_share="420", delay=1))
        r.review["settlement"] = dict(reviews=[review])
        assert r.run()["status"] == "blocked"  # Still listed.
        entries = r.catalog.entries.copy()
        del entries[UUID(sid)], r.prices.equities[ticker]
        r.catalog = r.catalogs[r.day] = replace(r.catalog, entries=entries)
        assert r.run(settlement={})["status"] == "blocked"
        listing["asset_id"] = str(UUID(int=987))
        assert r.run()["status"] == "blocked"
        listing["asset_id"] = sid
        listing["cusip"] = deal["acquiree_cusip"] = "594918105"
        assert r.run()["status"] == "blocked"  # Both supplied identifiers have the wrong check digit.
        listing["cusip"] = deal["acquiree_cusip"] = "594918104"
        deal["rate"] = Decimal("421")
        assert r.run()["status"] == "blocked"
        deal["rate"] = Decimal("420")
        movement = dict(account=str(r.account), security_id=sid, session=str(r.day),
                        action_id=ID, before="1", after="0", status="confirmed")
        assert r.run(settlement=dict(reviews=[review], movements=[movement]))["status"] == "blocked"
        assert db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (0,)
        r.close()  # Includes idempotent retry.
        assert sid not in r.plan["action_tickers"]
        assert len(r.plan["shadow_book"]["holdings"]) == 19
        assert not r.plan["shadow_book"]["claims"]
        assert db.execute("SELECT 1 FROM stocker_sim.quotes WHERE security_id=%s", (sid,)).fetchone() is None
        assert db.execute("SELECT count(*) FROM stocker_sim.claims").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (19,)
        assert r.cash() == Decimal("6250")
        marks = state["prices"]
        growth = sum((420 if key == sid else 400) / price for key, price in marks.items()) / len(marks)
        assert r.plan["measurement_state"]["levels"][-1] == pytest.approx(state["levels"][-1] * growth)
        r.next()
        r.close()
        assert sid not in r.plan["action_tickers"]
        assert restart(r)["status"] == "ready"
        assert db.execute("SELECT count(*) FROM stocker_sim.claims").fetchone() == (0,)
