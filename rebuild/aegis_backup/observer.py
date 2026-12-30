"""Optional same-evening PAPER comparison. The offline restore never needs broker credentials."""

from datetime import datetime, timezone

from aegis_backup import capture, database
from aegis_display import paper_snapshot
from deploy import aegis_daily as daily, aegis_paper_host as host
from stocker_batch import aegis_continuation, aegis_journal as log, alpaca_paper, rc1_budget
from stocker_batch.aegis_books import require


def _current(binding, close, pin, expected):
    with capture.guarded():
        settings = capture._settings(pin)
        require(settings[0] == binding and not any(capture._stops().values())
                and close.reading.session == datetime.now(timezone.utc).astimezone(paper_snapshot.paper_view.NY).date()
                and capture.read_json(daily.WORK / "status.json")["lineage"] == close.lineage
                and log.digest(log.read(daily.WORK / "history" / f"{close.reading.session}.json")) == close.lineage)
        with database._connect(database.SOCKET, "paper", "rc1_paper") as active, active.transaction():
            active.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            require(database._proof(active, "paper") == expected)
    return settings[3]


def check(restored, binding, close, pin):
    require(restored.read_only is True and restored.info.user == database.READER)
    fingerprint = database._proof(restored, "paper")
    market = _current(binding, close, pin, fingerprint)
    client = paper_snapshot.client_for(alpaca_paper, market, binding.paper)
    host._lookup_only(client)
    require(client.account_id == binding.paper and alpaca_paper.PAPER_ORIGIN == "https://paper-api.alpaca.markets")
    with rc1_budget.limited(client):
        host.paper.testudo_rehearsal._clock(client, close.reading.session, close.reading.next_open)
        verified, _ = aegis_continuation.observe(restored, client, binding, close, preflight=True)
        require(verified.account.account == binding.paper and verified.multiplier == 1 and not client.open_orders())
        host.paper.testudo_rehearsal._clock(client, close.reading.session, close.reading.next_open)
    require(_current(binding, close, pin, fingerprint) == market)
