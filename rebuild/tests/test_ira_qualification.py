"""Network-free PostgreSQL qualification and restore falsifiers."""
from contextlib import ExitStack
from hashlib import sha256
from uuid import UUID

import psycopg
import pytest

from aegis_ira import broker, execution as ex, qualification as q, vault
from test_ira_sizing import model


@pytest.mark.parametrize("target", [0., .375, 1.])
def test_complete_held_path(disposable_databases, target):
    with ExitStack() as stack:
        group = [stack.enter_context(psycopg.connect(disposable_databases(), autocommit=True)) for _ in range(4)]
        assert q.exercise(model(target), *group) == dict(held=True, trading=False, scenarios=27)


def test_envelope_requires_exact_market_binding_and_monotone_history(disposable_databases):
    p, e, b, m = q.formation(model())
    with (psycopg.connect(disposable_databases(), autocommit=True) as db,
          psycopg.connect(disposable_databases(), autocommit=True) as restore):
        for conn in db, restore:
            ex.initialize(conn, b)
        with pytest.raises(ValueError):
            vault.seal(db, b, m)
        peer = q._Peer(p, e, True)
        adapter = broker.synthetic(b.account, peer.transport)
        group = ex.run(db, b, p, e, e.observed, adapter)
        first = vault.seal(db, b, m)
        assert vault.seal(db, b, m, previous=first) == first
        assert ex.recover(db, b, group[0], adapter) == "filled"
        second = vault.seal(db, b, m, previous=first)
        assert second[0].tip.events == first[0].tip.events + 1
        assert second[0].tip.prior == first[0].digest
        with pytest.raises(ValueError):
            vault.seal(db, b, m.model_copy(update=dict(shared_sha256="1" * 64)), previous=second)
        for other in [m.model_copy(update=dict(shared_sha256="1" * 64)),
                      m.model_copy(update=dict(lineage="0" * 64))]:
            with pytest.raises(ValueError):
                vault.recover(restore, b, other, *second)
        with pytest.raises(ValueError):
            vault.recover(restore, b.model_copy(update=dict(account=UUID(int=11))), m, *second)
        anchor, data = second
        assert sha256(data).hexdigest() == anchor.digest and data.startswith(vault.MAGIC)
        for body in (data[1:], data + b" ", first[1]):
            with pytest.raises(ValueError):
                vault.recover(restore, b, m, anchor, body)
        with pytest.raises(ValueError):
            vault.recover(restore, b, m, anchor.model_copy(update=dict(tip=first[0].tip)), data)
        assert vault.recover(restore, b, m, *second)["held"]
        with pytest.raises(ValueError):
            vault.recover(restore, b, m, *second)
        assert ex.status(restore, b, group[0]) == "filled"
        assert ex.status(restore, b, group[1]) == "ready"
        assert ex.reconcile(db, b, group[0], b"malformed") == "conflict"
        third = vault.seal(db, b, m, previous=second)
        img, _ = vault._open(b, *third)
        assert img.incidents and img.incidents[-1].raw_sha256 == sha256(b"malformed").hexdigest()
        with pytest.raises(ValueError):
            vault._continues(img.model_copy(update={"incidents": ()}), img)
