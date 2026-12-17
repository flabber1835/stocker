"""An ordinary simulated retry must honor the same opening bars as offline replay."""

from datetime import datetime
from unittest.mock import Mock

import pytest

from stocker_batch import execution, rc1_daily, rc1_rehearsal
from test_rc1_restart import counts, sealed


@pytest.mark.parametrize("receipted", [True, False])
def test_evening_retry_verifies_both_quote_copies_before_more_fills(sealed, monkeypatch, receipted):
    r = sealed
    day = r.days[0]
    env = dict(STOCKER_RC1_DIRECTORY=str(r.root), STOCKER_RC1_SHADOW_ACCOUNT=str(r.account))

    def evening():
        return rc1_rehearsal.evening(r.dsn, env, now=datetime.combine(day, r.now().timetz()))

    with monkeypatch.context() as mp:
        mp.setattr(execution, "run_simulated_open", Mock(return_value={"status": "unknown"}))
        assert evening()["reason"] == "RC1_OPENING_UNRESOLVED"
    if not receipted:
        rc1_daily.receipt_path(r.root, day).unlink()

    def set_quotes(sid, price):
        r.db.execute("UPDATE stocker_sim.quotes SET price=%s WHERE security_id=%s", (price, sid))
        r.db.execute("""UPDATE stocker_rebuild.rc1_rehearsal
                        SET quotes=jsonb_set(quotes, ARRAY[%s::text], to_jsonb(%s::text))
                        WHERE session=%s""", (sid, str(price), day))

    with monkeypatch.context() as mp:
        forbidden = Mock(side_effect=AssertionError("must check original prices first"))
        mp.setattr(execution, "run_simulated_open", forbidden)
        for sid in ("BIL", next(iter(r.plan["action_tickers"]))):
            set_quotes(sid, 401)
            assert evening()["reason"] == "RC1_PREPARED_QUOTE_CHANGED"
            assert counts(r) == (1, 1, 0)
            set_quotes(sid, 400)
        forbidden.assert_not_called()
    # The first download can keep more decimal places than the serialized bars.
    set_quotes("BIL", "400.00")
    assert evening()["status"] == "projected"
    assert counts(r) == (2, 1, 20)
