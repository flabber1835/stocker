"""Keep service-only test DSNs separate from fresh native proof connections."""
from sentinel.feed import store


def route_fixture_connection(monkeypatch, dsn, factory):
    original = store.connect

    def connect(target, **kwargs):
        if target == dsn:
            return factory(target, **kwargs)
        return original(target, **kwargs)

    monkeypatch.setattr(store, 'connect', connect)
