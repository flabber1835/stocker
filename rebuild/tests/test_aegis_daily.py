"""Use a real synthetic launch, first independent daily close and restart."""
from datetime import date, timedelta
from decimal import Decimal
import gzip
import json
from types import SimpleNamespace as NS
from uuid import UUID

import pytest

from deploy import aegis_daily as daily
from stocker_batch import aegis_books as books, aegis_journal as log, aegis_market as market, aegis_max as am
from stocker_batch import ranking, rc1_actions, testudo, wealth_v3
from stocker_batch.planning import closing_calendar

CAL = closing_calendar(am.START)
DAY = CAL.next_session(am.START).date()
ANCHOR = "a" * 64
RECEIPT = "b" * 64
OBS = "c" * 64


def controller():
    c = am.Controller([1.] * 251)
    r = c.advance(am.Close(session=am.START, op=50000., nav=50000., gap=1., safe=1., dam=0.,
                           green=1., stops=0, spy=.01, vol=0., l20=.01, l40=.01,
                           spy_index=1., rates=False, helpers={}))
    return c, r


def actions(day):
    return rc1_actions.Capture(day - timedelta(days=7), day + timedelta(days=90), {})


def decode(payload, day, obs):
    if payload != b"market":
        raise ValueError("unexpected synthetic context")
    assert day == DAY and obs.digest == OBS
    o = market.Observation(session=day, prior_spy_close=100., prior_bil_close=90., spy_close=101.,
                           spy_cash=0., bil_open=90., bil_close=90., bil_cash=0., bil_ratio=1.)
    return o, {CAL.session_offset(day, -n).date(): 410 for n in (2, 128)}


@pytest.fixture
def launch(tmp_path):
    for name in ("context", "history"):
        (tmp_path / name).mkdir()
    assets, eligible, equities = {}, {}, {}
    for i in range(25):
        k = UUID(int=1 + i)
        name = f"T{i}"
        closes = [100. + i + j * .25 + j % 3 for j in range(254)]
        assets[str(k)] = dict(sid=f"S{i}", issuer=f"I{i}", ticker=name, raw=closes[-1], closes=closes,
                              dollars=[25e6] * 20, scale=1., figi=["co", "cl"])
        eligible[k] = NS(asset=NS(asset_id=k, ticker=name), decision=NS(composite="co", share_class="cl"))
        price = Decimal(str(closes[-1] + 2))
        bar = NS(raw_close=price, signal_close=float(price), session=DAY, volume=150000.)
        equities[name] = NS(raw_open=price, signal_open=price, bars=(bar,))
    obs = NS(receipt=NS(session=DAY, version="rc1-daily-1"), receipt_sha256=RECEIPT, digest=OBS,
             catalog=NS(missing=(), session=DAY), prices=NS(sessions=(DAY,), equities=equities),
             eligible=eligible, actions=actions(DAY))
    order = ranking.durable_leadership(books.ranked(assets, am.START))
    history = tuple(ranking.RankDay(session=str(d.date()), order=order)
                    for d in CAL.sessions_window(am.START, -4))
    book = wealth_v3.Book(session=am.START, initialized=False, formation_started=False,
                          cash=Decimal(50000), history=history)
    main = testudo.Portfolio(profile="testudo/1", book=book, groups=(), band=None)
    ctx = market.State(session=am.START, spy_close=100., bil_close=90., levels=(1.,) * 20)
    state = dict(assets=assets, session=str(am.START), context=ctx.model_dump(mode="json"),
                 books={books.MAIN: main}, prices={a["sid"]: a["raw"] for a in assets.values()},
                 spy=[1.] * 253, levels=[1.] * 41, delayed={}, stops=[0] * 19)
    return gzip.compress(log.serialize(state)), obs


def restart(root, seed):
    return log.restore(root, seed, ANCHOR, *controller(), {DAY: RECEIPT}, {DAY: OBS})


def first(root, launch):
    seed, obs = launch
    c, r = controller()
    tip = log.restore(root, seed, ANCHOR, c, r, {}, {})
    return log.append(root, tip, c, obs, actions(am.START), b"market", decode)


def test_crash_first_publication_restores_only_matching_cache(tmp_path, launch, monkeypatch):
    write = log.write

    def crash(path, payload, **kw):
        if path.name == "latest.gz":
            raise OSError("unexpected shutdown")
        write(path, payload, **kw)

    monkeypatch.setattr(log, "write", crash)
    with pytest.raises(OSError, match="shutdown"):
        first(tmp_path, launch)
    assert not (tmp_path / "latest.gz").exists()
    monkeypatch.setattr(log, "write", write)
    with pytest.raises(ValueError):
        log.restore(tmp_path, launch[0], ANCHOR, *controller(), {DAY: RECEIPT}, {DAY: OBS}, repair=False)
    assert not (tmp_path / "latest.gz").exists()
    tip = restart(tmp_path, launch[0])
    assert tip.reading.session == DAY and len(tip.state["books"][books.MAIN].book.entries) == 20
    assert restart(tmp_path, launch[0]).lineage == tip.lineage
    assert len(list((tmp_path / "history").iterdir())) == 1


@pytest.mark.parametrize("field", ["ballot", "positions", "receipt", "previous", "observation",
                                   "checkpoint", "decision", "supplement", "rise_bp"])
def test_tampering_refused_even_on_last_record(tmp_path, launch, field):
    first(tmp_path, launch)
    path = tmp_path / "history" / f"{DAY}.json"
    row = json.loads(path.read_bytes())
    row[field] = "tampered"
    path.write_bytes(log.encode(row))
    with pytest.raises(ValueError):
        restart(tmp_path, launch[0])


def test_immutable_date_and_supplement(tmp_path, launch, monkeypatch):
    first(tmp_path, launch)
    path = tmp_path / "context" / f"{DAY}.json"
    monkeypatch.setattr(log.tempfile, "mkstemp", lambda **kw: pytest.fail("redundant write"))
    log.write(path, b"market")
    with pytest.raises(ValueError):
        log.write(path, b"changed")
    path.write_bytes(b"changed")
    with pytest.raises(ValueError):
        restart(tmp_path, launch[0])


def test_no_gap_filling_failed_run_marks_attention(tmp_path, monkeypatch):
    monkeypatch.setattr(daily, "BASE", tmp_path)
    db = NS(read_only=True, autocommit=True, execute=lambda q: NS(fetchone=lambda: ("on",)))
    monkeypatch.setattr(daily.testudo_ingest, "sessions", lambda db: {})
    monkeypatch.setattr(daily.aegis_max, "checked", lambda snapshot: (None, None))
    monkeypatch.setattr(daily.ledger, "restore", lambda *a: NS(reading=NS(
        session=daily.FIRST, next_open=date(2026, 12, 28))))

    def fail(*args):
        daily.process(db, tmp_path, due=date(2026, 12, 29), seed=b"", prior_actions=None,
                      anchor=ANCHOR, snapshot=None, acquire=pytest.fail, check_only=False)

    monkeypatch.setattr(daily, "WORK", tmp_path)
    log.write(tmp_path / ".writer.lock", b"")
    monkeypatch.setattr(daily, "_guard", lambda: None)
    monkeypatch.setattr(daily, "_installed", fail)
    with pytest.raises(ValueError):
        fail()
    assert daily.main("close") == 1
    assert {p.name for p in tmp_path.iterdir()} == {"ATTENTION", ".writer.lock", "max-incident.json"}


def test_runtime_refuses_broker_environment(monkeypatch):
    monkeypatch.setenv("APCA_API_KEY_ID", "forbidden")
    with pytest.raises(ValueError):
        daily._guard()


def test_autocommit_client_flag_never_suffices(monkeypatch, tmp_path):
    db = NS(read_only=True, autocommit=True, execute=lambda q: NS(fetchone=lambda: ("off",)))
    monkeypatch.setattr(daily.testudo_ingest, "sessions", lambda db: pytest.fail("server permits writes"))
    with pytest.raises(ValueError):
        daily.process(db, tmp_path, due=daily.FIRST, seed=b"", prior_actions=None,
                      anchor=ANCHOR, snapshot=None, acquire=pytest.fail, check_only=True)


def test_process_retries_are_exact_and_missing_predecessor_preserves_current_data(monkeypatch, tmp_path, launch):
    seed, obs = launch
    receipts = {DAY: RECEIPT}
    db = NS(read_only=True, autocommit=True, execute=lambda q: NS(fetchone=lambda: ("on",))
            if q.startswith("SHOW") else [(day, OBS) for day in receipts])
    monkeypatch.setattr(daily, "_guard", lambda: None)
    monkeypatch.setattr(daily, "FIRST", am.START)
    monkeypatch.setattr(daily.testudo_ingest, "sessions", lambda db: receipts)
    observations = {DAY: obs}
    loads = []
    monkeypatch.setattr(daily.testudo_ingest, "lookup", lambda db, day: loads.append(day) or observations[day])
    monkeypatch.setattr(daily.aegis_max, "checked", lambda snapshot: controller())
    monkeypatch.setattr(daily.aegis_context, "decode", decode)
    calls = []

    def acquire(directory, day, observation, state):
        assert state["session"] in (str(am.START), str(DAY))
        calls.append(day)
        return b"market"

    def run(due, check=False):
        return daily.process(db, tmp_path, due=due, seed=seed, prior_actions=actions(am.START),
                             anchor=ANCHOR, snapshot=None, acquire=acquire, check_only=check)

    tip = run(DAY)
    assert tip.lineage == run(DAY).lineage == run(DAY, True).lineage
    assert loads == [DAY, DAY, DAY]
    assert calls == [DAY] and len(list((tmp_path / "history").iterdir())) == 1
    later = CAL.next_session(tip.reading.next_open).date()
    (tmp_path / "reviews").mkdir(exist_ok=True)
    receipts[later] = RECEIPT
    observations[later] = NS(receipt=NS(session=later, version="rc1-daily-1"), receipt_sha256=RECEIPT)
    with pytest.raises(ValueError):
        run(later)
    assert calls == [DAY, later] and (tmp_path / "reviews" / f"capture-{later}.json").read_bytes() == b"market"
    assert not (tmp_path / "context" / f"{later}.json").exists()
    assert not (tmp_path / "history" / f"{later}.json").exists()


@pytest.mark.parametrize("case", ["repair", "pending", "absent", "conflict", "active", "retained_history"])
def test_existing_history_repairs_only_missing_proven_context(monkeypatch, tmp_path, launch, case):
    seed, obs = launch
    monkeypatch.setattr(daily, "WORK", tmp_path)
    monkeypatch.setattr(daily, "RECOVERY", tmp_path / "retained")
    monkeypatch.setattr(daily, "FIRST", am.START)
    monkeypatch.setattr(daily, "_guard", lambda: None)
    monkeypatch.setattr(daily.testudo_ingest, "sessions", lambda db: {DAY: RECEIPT})
    monkeypatch.setattr(daily.testudo_ingest, "lookup", lambda db, day: obs)
    monkeypatch.setattr(daily.aegis_max, "checked", lambda snapshot: controller())
    monkeypatch.setattr(daily.aegis_context, "decode", decode)
    db = NS(read_only=True, autocommit=True, execute=lambda q: NS(fetchone=lambda: ("on",))
            if q.startswith("SHOW") else [(DAY, OBS)])

    def process(check=False):
        return daily.process(db, tmp_path, due=DAY, seed=seed, prior_actions=actions(am.START),
                             anchor=ANCHOR, snapshot=None, acquire=pytest.fail, check_only=check)

    tip = first(tmp_path, launch)
    daily._archive(tmp_path, tip)
    active = tmp_path / "context" / f"{DAY}.json"
    retained = daily.RECOVERY / "context" / active.name
    approved = log.read(active)
    if case == "active":
        active.write_bytes(b"changed")
    else:
        active.unlink()
    if case == "pending":
        (tmp_path / "latest.gz").unlink()
        (daily.RECOVERY / "history" / active.name).unlink()
    elif case == "absent":
        retained.unlink()
    elif case == "conflict":
        retained.write_bytes(b"changed")
        monkeypatch.setattr(daily.aegis_context, "decode", lambda *args: None)  # force digest check
    elif case == "retained_history":
        (daily.RECOVERY / "history" / active.name).write_bytes(b"changed")
    with pytest.raises((FileNotFoundError, ValueError)):
        process(check=True)
    assert active.exists() == (case == "active")
    if case in ("repair", "pending"):
        assert process().lineage == process().lineage == process(check=True).lineage == tip.lineage
        assert log.read(active) == approved == log.read(retained)
        assert log.read(tmp_path / "latest.gz") == log.read(tmp_path / "pending.gz")
        assert daily._inventory() == 1
    else:
        with pytest.raises(ValueError):
            process()
        assert active.exists() == (case == "active")
        if active.exists():
            assert log.read(active) == b"changed"


def test_incomplete_capture_is_retained_but_can_retry(monkeypatch, tmp_path):
    monkeypatch.setattr(daily, "WORK", tmp_path)
    monkeypatch.setattr(daily, "RECOVERY", tmp_path / "secondary")
    monkeypatch.setattr(daily, "_guard", lambda: None)
    for name in ("reviews", "context"):
        (tmp_path / name).mkdir()
    day = date(2026, 12, 28)
    obs = NS(receipt=NS(session=day))
    state = {"session": str(daily.FIRST)}
    monkeypatch.setattr(daily.aegis_context, "decode", lambda data, *a: (None, None, dict(completed=data)))
    monkeypatch.setattr(log, "market_context", lambda *args: None)

    def screen(snapshot, observation, previous, *, completed):
        assert (snapshot, observation, previous) == (state, obs, "before")
        if completed != b"complete":
            raise ValueError("waiting for corroboration")

    monkeypatch.setattr(log.aegis_panel, "roll", screen)
    for data in (b"missing", b"missing"):
        with pytest.raises(ValueError, match="waiting"):
            daily._screen(None, state, "before", obs, data)
    assert not list((tmp_path / "context").iterdir())
    saved, = (tmp_path / "reviews").iterdir()
    assert log.read(saved) == b"missing"
    daily._screen(None, state, "before", obs, b"complete")


@pytest.mark.parametrize("field", ["prior_bil_close", "prior_spy_close"])
def test_prior_close_mismatch_quarantined_before_write_once_publication(tmp_path, monkeypatch, launch, field):
    seed, obs = launch
    monkeypatch.setattr(daily, "FIRST", am.START)
    monkeypatch.setattr(daily, "WORK", tmp_path)
    monkeypatch.setattr(daily, "RECOVERY", tmp_path / "retained")
    monkeypatch.setattr(daily, "_guard", lambda: None)
    (tmp_path / "reviews").mkdir()
    state = log.unpack(seed)
    prices, rates = decode(b"market", DAY, obs)
    bad = prices.model_copy(update={field: getattr(prices, field) + .01})
    monkeypatch.setattr(daily.aegis_context, "decode",
                        lambda raw, *a: (bad if raw == b"bad" else prices, rates, {}))
    attempts = iter((b"bad", b"market"))

    def acquire(directory, day, observation):
        raw = next(attempts)
        daily._screen(None, state, actions(am.START), observation, raw)
        return raw

    name = f"{DAY}.json"
    with pytest.raises(ValueError, match="Previous raw"):
        daily._supplement(tmp_path, obs, acquire)
    assert log.read(tmp_path / "reviews" / f"{DAY}-{log.digest(b'bad')}.json") == b"bad"
    for root in (daily.WORK, daily.RECOVERY):
        assert not (root / "context" / name).exists()
    assert daily._supplement(tmp_path, obs, acquire) == b"market"
    for root in (daily.WORK, daily.RECOVERY):
        assert log.read(root / "context" / name) == b"market"


def test_failure_receipt_preserves_first_attempt_and_omits_error_text(monkeypatch, tmp_path):
    monkeypatch.setattr(daily, "BASE", tmp_path)
    monkeypatch.setattr(daily, "WORK", tmp_path)
    monkeypatch.setattr(daily.testudo_host, "_due", lambda now: DAY)
    folder = tmp_path / "reviews"
    folder.mkdir()

    def fail(*args):
        raise ValueError("private details")

    log.write(tmp_path / ".writer.lock", b"")
    monkeypatch.setattr(daily, "_guard", lambda: None)
    monkeypatch.setattr(daily, "_installed", fail)
    assert daily.main("close") == 1
    path = folder / f"{DAY}.json"
    raw = path.read_bytes()
    assert json.loads(raw)["due"] == str(DAY) and b"private details" not in raw
    assert daily.main("close") == 1 and path.read_bytes() == raw
