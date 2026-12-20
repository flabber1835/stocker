"""The restored publication and balances must share one full, locked verification."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deploy import rc1_backup as local
from stocker_batch import rc1_collect, rc1_daily, rc1_integrity
from test_rc1_receipt_history import installation
from test_rc1_restart import counts, recover


def _manifest(r):
    assert recover(r, True)["replayed"] == 4
    return SimpleNamespace(database=SimpleNamespace(account=str(r.account), session=str(r.day)), due=r.day,
                           publication=local._observed(r.dsn, r.day), captures={}, formation=None)


def test_isolated_recheck_replays_every_opening_once_per_attempt(installation, monkeypatch):
    _, state, r = installation
    manifest = _manifest(r)
    replay = Mock(wraps=rc1_integrity._replay)
    panel = Mock(wraps=rc1_collect.latest)
    receipt = Mock(wraps=rc1_daily.verify_day)
    opening = rc1_integrity._Claims.opening
    dates = []

    def checked(claims, day, *args, **kwargs):
        assert claims.db.execute("SHOW transaction_read_only").fetchone() == ("on",)
        dates.append(day)
        return opening(claims, day, *args, **kwargs)

    monkeypatch.setattr(rc1_integrity, "_replay", replay)
    monkeypatch.setattr(rc1_collect, "latest", panel)
    monkeypatch.setattr(rc1_daily, "verify_day", receipt)
    monkeypatch.setattr(rc1_integrity._Claims, "opening", checked)
    # Exercise both the recent pin window and the older retained receipts.
    monkeypatch.setattr(rc1_daily, "PUBLISHED_WINDOW", 2)
    for attempt in (1, 2):
        assert local._recheck(state, manifest) is None
        assert dates == r.days * attempt
        assert replay.call_count == panel.call_count == attempt
        assert replay.call_args.kwargs["scheduled"]
        assert [call.args[2] for call in receipt.call_args_list] == (r.days[-2:] + r.days[:-2]) * attempt
    assert counts(r) == (5, 4, 20)


def test_recheck_refuses_changed_publication_panel_and_old_fill(installation):
    _, state, r = installation
    manifest = _manifest(r)
    original = manifest.publication
    for invalid in (None, "0" * 64):
        manifest.publication = invalid
        with pytest.raises(ValueError):
            local._recheck(state, manifest)
    manifest.publication = original
    assert local._recheck(state, manifest) is None
    panel = rc1_collect.latest(r.db)
    day, initial, evidence, digest, raw = panel
    r.db.execute("UPDATE stocker_rebuild.rc1_panel SET payload=payload || 'x'::bytea")
    with pytest.raises(ValueError, match="collection"):
        local._recheck(state, manifest)
    # Even an internally valid panel must be the exact one that was published.
    _, rolling = rc1_collect.restore(r.db, panel)
    other, payload = rc1_collect.encode(day, initial, evidence + "x", rolling)
    update = "UPDATE stocker_rebuild.rc1_panel SET evidence=%s, digest=%s, payload=%s"
    r.db.execute(update, (evidence + "x", other, payload))
    with pytest.raises(ValueError, match="publication"):
        local._recheck(state, manifest)
    r.db.execute(update, (evidence, digest, raw))
    assert local._recheck(state, manifest) is None
    r.db.execute("DELETE FROM stocker_sim.fills WHERE ctid=(SELECT ctid FROM stocker_sim.fills LIMIT 1)")
    with pytest.raises(ValueError, match="original simulator"):
        local._recheck(state, manifest)
