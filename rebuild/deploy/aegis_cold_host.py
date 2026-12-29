"""Cold bootstrap of the isolated Aegis Max PAPER application, never a broker writer."""

import argparse
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import fcntl
import json
import os
from pathlib import Path
import pwd
import re
import sys
from tempfile import TemporaryDirectory
from uuid import UUID

import psycopg

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from deploy import aegis_cold_journal as journal, aegis_cold_parity as parity, aegis_cold_seed as seed
from deploy import aegis_cold_switch as switch, aegis_daily as daily, aegis_paper_host as host
from deploy import aegis_paper_source as pins, testudo_host
from stocker_batch import aegis_journal as log, alpaca_paper, disputes, paper_orders, rc1_approval
from stocker_batch import rc1_budget, rc1_fractional_power, rc1_paper_check, testudo_rehearsal
from stocker_batch.aegis_books import require
from stocker_batch.json_fields import unique_keys
from stocker_batch.planning import closing_calendar

BASE = daily.BASE
SOURCE = BASE / "cold-inputs-v7"
RECOVERY = BASE / "cold-previous-v7"


def _window():
    now = datetime.now(timezone.utc)
    cal = closing_calendar(host.DAY)
    previous = cal.previous_session(host.DAY)
    require(now.astimezone(paper_orders.MARKET_ZONE).date() == previous.date()
            and now < cal.session_close(previous).to_pydatetime() - timedelta(hours=1)
            and testudo_host._due(now) == daily.FIRST)


def _runtime():
    require(sys.flags.isolated and sys.flags.dont_write_bytecode and Path(sys.executable) == daily.RUNTIME
            and os.getuid() == os.geteuid() == 1002 and pwd.getpwuid(1002).pw_name == "stocker-testudo"
            and not any(k.startswith(("PG", "APCA_", "STOCKER_", "ALPACA_")) for k in os.environ))
    for root in (BASE, daily.RESEARCH, host.STATE):
        switch.private(root)
    _window()
    cfg = testudo_host._disabled(host.STATE)
    require(cfg["revision"] == host.COLLECTOR and cfg["certified_for_trading"] is False)


def _package(stage, releases, fresh, actions, policy):
    (stage / "research").mkdir(mode=0o700)
    switch.materialize(releases / "daily.zip", stage / switch.DAILY_DIR, pins._REVISION, pins._APP)
    switch.materialize(releases / "paper.zip", stage / switch.PAPER_DIR, switch.PAPER, switch.PAPER_APP)
    log.write(stage / switch.DAILY_DIR / "seed.json.gz", fresh)
    log.write(stage / switch.DAILY_DIR / "initial-actions.json", actions)
    (stage / "paper-state").mkdir(mode=0o700)
    log.write(stage / "paper-state/mandate.json", policy)


def _authority(policy, pin):
    require(re.fullmatch("[0-9a-f]{64}", pin) and log.digest(policy) == pin)
    data = json.loads(policy, object_pairs_hook=unique_keys)
    cfg = testudo_host._disabled(host.STATE)
    shadow, cluster = host.shadow_host.inspect(BASE / "release-0a1c5525d", host.STATE, host.COLLECTOR,
                                                expected_application=cfg["application_sha256"])
    paper, bill = UUID(data["paper"]), UUID(data["bill"])
    require(paper.int and bill.int and len({paper, bill, UUID(shadow["STOCKER_RC1_SHADOW_ACCOUNT"])}) == 3
            and data == dict(mode="AEGIS_MAX_PAPER_FIRST_V1", revision=switch.PAPER, app=switch.PAPER_APP,
                             collector=cluster, paper=str(paper), bill=str(bill),
                             first=str(host.DAY), last=str(host.DAY), cash="124999.68"))
    mandate = host.paper.Mandate(paper, bill, host.DAY, host.DAY, Decimal(data["cash"]))
    dsn, market = host.paper_host._settings(host.STATE, mandate)
    return mandate, shadow, dsn, market


def _account(client, mandate):
    """Only the isolated, empty and unlevered first-opening account is eligible."""
    require(alpaca_paper.PAPER_ORIGIN == "https://paper-api.alpaca.markets"
            and client.account_id == mandate.paper)
    host._lookup_only(client)
    with rc1_budget.limited(client):
        actual = testudo_rehearsal._account(client, mandate.paper)
        rc1_fractional_power._check_power(actual)
        require(actual.cash == actual.equity == actual.last_equity == mandate.cash)
        now = datetime.now(timezone.utc)
        clock = client.request("/v2/clock")
        cal = closing_calendar(mandate.first)
        require(abs(datetime.fromisoformat(clock["timestamp"]) - now) <= timedelta(seconds=90)
                and datetime.fromisoformat(clock["next_open"]) == cal.session_open(mandate.first).to_pydatetime())
        today = cal.previous_session(mandate.first).date()
        require(client.request(f"/v2/account/activities?date={today}&page_size=100") == [])
        bill = client.request(f"/v2/assets/{pins.BILL}")
        require(bill["id"] == str(mandate.bill) and bill["symbol"] == pins.BILL and bill["class"] == "us_equity"
                and bill["status"] == "active" and bill["tradable"] is True and bill["fractionable"] is True)


@contextmanager
def _guard(settings):
    mandate, shadow, dsn, market = settings
    key, secret, _ = (market[k] for k in alpaca_paper.PAPER_BINDINGS)
    with psycopg.connect(dsn, connect_timeout=5, autocommit=True) as db:
        host._database(db)
        db.autocommit = False
        db.read_only = True
        require(db.execute("SHOW transaction_read_only").fetchone() == ("on",))
        require(db.execute("SELECT pg_try_advisory_lock(%s,%s)", paper_orders.ACCOUNT_LOCK).fetchone() == (True,))
        with rc1_paper_check.planning_guard(shadow["STOCKER_PLANNING_DSN"], mandate.first):
            def confirm():
                _runtime()
                require(rc1_approval.journal_state(db, mandate.paper) == (None, [])
                        and not disputes.paper_held(db, db, mandate.first))
                _account(alpaca_paper.PaperClient(key, secret, mandate.paper), mandate)
            confirm()
            yield confirm


def _running(db, settings, pin):
    """Independent comparator. Never allow repair of an incumbent during a cold start."""
    require(host._settings(switch.PAPER, pin)[:4] == settings)
    require({p.name for p in host.timer.WORK.iterdir()} == {"mandate.json"})
    require({p.name for p in daily.WORK.iterdir()} == {
        "status.json", "identity.json", ".writer.lock", "reviews", "history", "context"})
    for name in ("reviews", "history", "context"):
        folder = daily.WORK / name
        switch.private(folder)
        require(not any(folder.iterdir()))
    installed = pins._collector()
    data, _, anchor = installed._installed()
    require(anchor == pins._ANCHOR and not daily.testudo_ingest.sessions(db))
    controller, reading = daily.aegis_max.checked(daily.SNAPSHOT)
    tip = log.restore(daily.WORK, data, anchor, controller, reading, {}, {})
    expected = dict(profile=log.VERSION, session=str(reading.session), next_open=str(reading.next_open),
                    lineage=anchor, voters=reading.voters, trading_enabled=False, target=reading.target, days=0)
    require(log.read(daily.WORK / "status.json") == log.encode(expected))
    return tip, controller


def _check(pair, fresh, mandate):
    return parity.compare(pair[0], fresh[0], old_controller=pair[1], new_controller=fresh[1],
                          cash=mandate.cash, bill=mandate.bill)


def _tree(stage, releases, epoch, evidence, policy, db):
    raw, actions = seed.build(epoch, daily.SNAPSHOT, evidence)
    _package(stage, releases, raw, actions, policy)
    contexts = stage / "contexts"
    contexts.mkdir(mode=0o700)
    return journal.build(stage / "research/max-state", db, daily.SNAPSHOT, raw, actions, contexts, daily.FIRST)


def application(action, epoch, releases, pin, authority):
    _runtime()
    require(action in ("qualify", "replace", "initialize"))
    replace = action != "initialize"
    writing = action != "qualify"
    require(not writing or not os.path.lexists(RECOVERY))
    require(replace == (authority is None))
    if not replace:
        require(all(not os.path.lexists(BASE / name) for name in switch.PATHS))
    policy = host._read(host.timer.WORK / "mandate.json" if replace else authority)
    settings = _authority(policy, pin)
    mandate = settings[0]
    switch.schedule(pin, running=replace)
    with TemporaryDirectory(prefix=".max-boot-", dir=BASE if writing else None) as folder, daily._reader() as db:
        db.read_only = True
        stage = Path(folder)
        evidence = SOURCE
        if not os.path.lexists(evidence):
            evidence = stage / "inputs"
            seed.capture(evidence, db)
        fresh = _tree(stage, releases, epoch, evidence, policy, db)
        prior = fresh[0].lineage
        require(prior == pins._ANCHOR)
        # The new tree was built without any read of its predecessor's book.
        with testudo_host._locked(stage / "research/max-state"), _guard(settings) as confirm:
            original = testudo_host._locked(daily.WORK) if replace else nullcontext()
            with original:
                previous = _running(db, settings, pin) if replace else None
                report = _check(previous, fresh, mandate) if replace else None
                if writing:
                    if evidence != SOURCE:
                        switch._move(evidence, SOURCE)
                        switch._sync(BASE)
                    # Neither a writer nor a dispatch can overlap the switch.
                    with switch.paused(pin, replace=replace):
                        require(_authority(policy, pin) == settings)
                        if replace:
                            require(host._settings(switch.PAPER, pin)[:4] == settings)
                        confirm()

                        def verify():
                            nonlocal report
                            installed = _running(db, settings, pin)
                            checked = _check(installed, fresh, mandate)
                            require(report is None or report == checked)
                            report = checked
                            require(_authority(policy, pin) == settings)
                            confirm()

                        switch.publish(BASE, stage, RECOVERY, verify, replace=replace)
    return dict(action=action, seed=seed.SEED, paper=switch.PAPER, daily=pins._REVISION,
                mode="PAPER", orders_submitted=0, verified=report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("qualify", "replace", "initialize"))
    parser.add_argument("--epoch", type=Path, required=True)
    parser.add_argument("--releases", type=Path, required=True)
    parser.add_argument("--pin", required=True)
    parser.add_argument("--authority", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        _runtime()
        fd = os.open(BASE, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = application(**vars(args))
        finally:
            os.close(fd)
        print(json.dumps(result, sort_keys=True))
        return 0
    except Exception as exc:
        tb = exc.__traceback__
        while tb.tb_next and tb.tb_next.tb_frame.f_code.co_name != "require":
            tb = tb.tb_next
        print(json.dumps(dict(status="held", source=Path(tb.tb_frame.f_code.co_filename).name, line=tb.tb_lineno)))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
