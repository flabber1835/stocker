"""Consecutive RC1 startup and restore through real local receipts and simulator tables."""

from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta, timezone
from decimal import Decimal
import json
import shutil
from unittest.mock import Mock
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb
import pytest

from stocker_batch import disputes, execution, rc1_actions, rc1_collect, rc1_daily, rc1_prices, rc1_rehearsal
from stocker_batch import rc1_qualify, rc1_restart, sentinel_checkpoints
from stocker_batch.planning import PlanningRefused
from test_rc1_rehearsal_actions import Rehearsal


@pytest.fixture
def sealed(disposable_database, tmp_path, monkeypatch):
    with sealed_history(disposable_database, tmp_path, monkeypatch) as history:
        yield history


@contextmanager
def sealed_history(disposable_database, tmp_path, monkeypatch, *, sessions=4):
    prices, actions = rc1_prices.capture, rc1_actions.capture
    with psycopg.connect(disposable_database, autocommit=True) as db:
        r = Rehearsal(db, disposable_database, tmp_path, monkeypatch)
        monkeypatch.setattr(rc1_prices, "capture", prices)
        monkeypatch.setattr(rc1_actions, "capture", actions)
        provider = Mock()
        provider._get_json.return_value = dict(corporate_actions={}, next_page_token=None)
        provider.historical_rows.side_effect = lambda symbols, days, adjustment, close: {
            t: {d: dict(o=Decimal(400), c=Decimal(400), v=Decimal(1000000)) for d in days} for t in symbols}
        monkeypatch.setattr(rc1_daily, "MarketData", Mock(return_value=provider))
        r.origin = r.day
        r.days = []
        (tmp_path / "reviews").mkdir(exist_ok=True)
        for _ in range(sessions):
            r.next()
            r.days.append(r.day)
            rc1_daily.capture_day(db, tmp_path, r.day, r.now(), clock=r.now)
            (tmp_path / "reviews" / f"{r.day}.json").write_text(json.dumps(r.review))
        forbidden = Mock(side_effect=AssertionError("recovery cannot download"))
        for module in rc1_daily, rc1_collect, rc1_rehearsal:
            monkeypatch.setattr(module, "MarketData", forbidden)
        r.observe.side_effect = AssertionError("recovery cannot refresh listings")
        yield r
        forbidden.assert_not_called()
        r.observe.assert_not_called()


def recover(r, apply=False, **changes):
    args = dict(dsn=r.dsn, root=r.root, account=r.account, through=r.day, apply=apply, now=r.now())
    return rc1_restart.recover(**(args | changes))


def counts(r):
    return tuple(r.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in (
        "stocker_rebuild.rc1_publication", "stocker_rebuild.rc1_rehearsal", "stocker_sim.fills"))


def test_inspect_then_replay_across_weekend_and_repeat(sealed, monkeypatch):
    r = sealed
    files = {p: p.stat().st_mtime_ns for p in r.root.rglob("*")}
    verify = rc1_daily.verify_day

    def checked(db, root, day):
        assert db.execute("SHOW transaction_read_only").fetchone() == ("on",)
        return verify(db, root, day)

    with monkeypatch.context() as mp:
        mp.setattr(rc1_daily, "verify_day", checked)
        assert recover(r) == dict(status="ready", reason=None, through=str(r.day), session=str(r.day),
                                  last_verified=str(r.origin), pending=4, replayed=0, evidence_only=True)
    assert counts(r) == (1, 0, 0)
    assert (r.days[-1] - r.days[-2]).days == 3
    result = recover(r, True)
    assert result == dict(status="ready", reason=None, through=str(r.day), session=str(r.day),
                          last_verified=str(r.day), pending=0, replayed=4)
    assert counts(r) == (5, 4, 20)
    assert recover(r, True) == recover(r) == result | dict(replayed=0)
    assert counts(r) == (5, 4, 20)
    assert {p: p.stat().st_mtime_ns for p in r.root.rglob("*")} == files


def test_replay_checks_new_plans_between_two_full_history_checks(sealed, monkeypatch):
    r = sealed
    history = rc1_restart._history
    checked = []

    def observe(db, publications, *args, **kwargs):
        assert db.execute("SHOW transaction_read_only").fetchone() == ("on",)
        checked.append([row[0] for row in publications])
        return history(db, publications, *args, **kwargs)

    monkeypatch.setattr(rc1_restart, "_history", observe)
    assert recover(r, True)["status"] == "ready"
    complete = [r.origin, *r.days]
    assert checked == [[r.origin], *[[day] for day in r.days[:-1]], complete]
    checked.clear()
    assert recover(r, True)["replayed"] == 0
    assert checked == [complete]


@pytest.mark.parametrize("change", ["snapshot", "mark", "checkpoint", "rehearsal", "final"])
def test_replay_refuses_changed_or_replaced_prefix_before_advancing_again(sealed, monkeypatch, change):
    r = sealed
    rehearse = rc1_rehearsal.rehearse_locked

    def competing_writer(db, dsn, day, *args, **kwargs):
        saved = rehearse(db, dsn, day, *args, **kwargs)
        if day != r.days[1]:
            return saved
        # A separate connection commits between publication and the next locked verification.
        prior = (r.days[0],)
        if change == "snapshot":
            r.db.execute("""
                UPDATE stocker_rebuild.close_runs
                SET frozen_input=jsonb_build_object('snapshot', (frozen_input->>'snapshot') || ' ')
                WHERE target_session=%s
            """, prior)
        elif change == "mark":
            with r.db.transaction():
                row = r.db.execute("DELETE FROM stocker_sim.closing_equity WHERE session=%s RETURNING *", prior)
                r.db.execute("INSERT INTO stocker_sim.closing_equity VALUES (%s,%s,%s)", row.fetchone())
        elif change == "checkpoint":
            r.db.execute(f"UPDATE {sentinel_checkpoints.TABLE} SET payload=payload WHERE session=%s", prior)
        elif change == "rehearsal":
            r.db.execute("UPDATE stocker_rebuild.rc1_rehearsal SET review=review WHERE session=%s", prior)
        else:
            r.db.execute("UPDATE stocker_rebuild.rc1_publication SET capture=capture WHERE session=%s", prior)
        return saved

    monkeypatch.setattr(rc1_rehearsal, "rehearse_locked", competing_writer)
    result = recover(r, True, through=r.days[1] if change == "final" else r.day)
    assert result["status"] == "blocked" and result["reason"] == "RC1_RESTART_CONFLICT"
    assert result["last_verified"] == str(r.days[0]) and result["replayed"] == 1
    assert counts(r) == (3, 2, 20)
    # A retry checks actual content from scratch, even after an identical replacement.
    assert recover(r)["status"] == ("blocked" if change == "snapshot" else "ready")


def test_replay_observes_new_dispute_between_closes(sealed, monkeypatch):
    r = sealed
    rehearse = rc1_rehearsal.rehearse_locked

    def dispute(db, dsn, day, *args, **kwargs):
        saved = rehearse(db, dsn, day, *args, **kwargs)
        if day == r.days[0]:
            with r.db.transaction():
                disputes.record(r.db, r.days[1], saved["request_id"], "0" * 64, {})
        return saved

    monkeypatch.setattr(rc1_rehearsal, "rehearse_locked", dispute)
    result = recover(r, True)
    assert result["reason"] == "RC1_OPENING_UNRESOLVED"
    assert result["last_verified"] == str(r.days[0]) and result["replayed"] == 1
    assert counts(r) == (2, 2, 20)


def test_catch_up_matches_all_four_ordinary_simulated_closes(sealed, disposable_databases, monkeypatch):
    r = sealed
    other = disposable_databases()
    with psycopg.connect(other, autocommit=True) as reference:
        # Seed the same origin. Both paths then see identical dated input files.
        with monkeypatch.context() as mp:
            Rehearsal(reference, other, r.root, mp)
        for day in r.days:
            observed = rc1_rehearsal.run(other, day, str(r.account), r.root,
                                         r.root / "reviews" / f"{day}.json", now=r.now())
            assert observed["status"] == "projected", observed
        assert recover(r, True)["replayed"] == 4
        for table in ("stocker_rebuild.rc1_publication", "stocker_rebuild.rc1_rehearsal",
                      "stocker_rebuild.rc1_panel", "stocker_rebuild.close_runs", sentinel_checkpoints.TABLE,
                      "stocker_sim.cash", "stocker_sim.positions", "stocker_sim.fills", "stocker_sim.closing_equity"):
            query = f"SELECT * FROM {table} ORDER BY 1"
            assert reference.execute(query).fetchall() == r.db.execute(query).fetchall(), table


def test_stop_at_first_missing_date_and_resume_without_duplicating_open(sealed):
    r = sealed
    missing = rc1_daily.receipt_path(r.root, r.days[1])
    data = missing.read_bytes()
    missing.unlink()
    review = r.root / "reviews" / f"{r.days[2]}.json"
    review.unlink()
    probe = recover(r)
    assert probe["status"] == "blocked" and probe["session"] == str(r.days[1])
    assert counts(r) == (1, 0, 0)
    result = recover(r, True)
    assert result["status"] == "blocked" and result["reason"] == "RC1_DAILY_INVALID"
    assert result["last_verified"] == str(r.days[0]) and result["pending"] == 3
    assert counts(r) == (2, 1, 20)
    missing.write_bytes(data)
    held = r.root / "reviews" / f"{r.days[1]}.json"
    original = held.read_bytes()
    fields = json.loads(original)
    fields["listings"].popitem()
    held.write_text(json.dumps(fields))
    assert recover(r)["reason"] == "RC1_RESTART_CONFLICT"
    assert counts(r) == (2, 1, 20)
    held.write_bytes(original)
    next_stop = recover(r, True)
    assert next_stop["reason"] == "RC1_DISTRIBUTION_REVIEW_REQUIRED"
    assert next_stop["last_verified"] == str(r.days[1]) and next_stop["replayed"] == 1
    assert counts(r) == (3, 2, 20)


def test_prepared_open_requires_original_review_and_prices(sealed, monkeypatch):
    r = sealed
    with monkeypatch.context() as mp:
        mp.setattr(execution, "run_simulated_open", Mock(return_value={"status": "unknown"}))
        assert recover(r, True)["reason"] == "RC1_OPENING_UNRESOLVED"
    assert counts(r) == (1, 1, 0)
    review = r.root / "reviews" / f"{r.days[0]}.json"
    previous = review.read_bytes()
    review.write_text(json.dumps(json.loads(previous) | dict(reference="different")))
    assert recover(r)["reason"] == "RC1_RESTART_CONFLICT"
    assert recover(r, True)["status"] == "blocked"
    review.write_bytes(previous)
    moved = r.root / "relocated"
    for part in ("reviews", "daily"):
        shutil.copytree(r.root / part, moved / part)
    for batch in r.root.glob("*.gz"):
        shutil.copyfile(batch, moved / batch.name)
    assert recover(r, True, root=moved)["status"] == "blocked"
    assert counts(r) == (1, 1, 0)
    batches = list(r.root.glob("*.gz"))
    for p in batches:
        p.rename(p.with_suffix(".tmp"))
    assert recover(r, True)["status"] == "blocked"
    assert counts(r) == (1, 1, 0)
    for p in batches:
        p.with_suffix(".tmp").rename(p)
    assert recover(r, True)["replayed"] == 4
    assert counts(r) == (5, 4, 20)


def test_too_early_wrong_account_contention_and_corruption_block(sealed):
    r = sealed
    assert recover(r, True, now=r.now() - timedelta(hours=3))["reason"] == "ALPACA_CLOSE_NOT_READY"
    assert recover(r, True, account=UUID(int=5))["status"] == "blocked"
    assert recover(r, True, through=r.origin - timedelta(days=1))["status"] == "blocked"
    with psycopg.connect(r.dsn, autocommit=True) as owner:
        rc1_rehearsal.lock_rehearsal(owner)
        assert recover(r, True)["reason"] == "RC1_SHADOW_BUSY"
    r.db.execute(f"UPDATE {sentinel_checkpoints.TABLE} SET payload='broken'")
    assert recover(r, True)["reason"] == "SENTINEL_CHECKPOINT_INVALID"
    assert counts(r) == (1, 0, 0)


def test_fresh_leader_confirmation_only_on_same_day_outside_recovery(
        disposable_database, tmp_path, monkeypatch):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        r = Rehearsal(db, disposable_database, tmp_path, monkeypatch)
        r.next()
        sid = sorted(r.plan["measurement_state"]["prices"].keys() - r.directory.keys())[0]
        entries = r.catalog.entries.copy()
        retiring = entries.pop(UUID(sid))
        key = UUID(int=902)
        ticker = retiring.asset.ticker
        entries[key] = replace(retiring, asset=retiring.asset.model_copy(update={"asset_id": key, "ticker": "NEW"}),
                               observed=r.day, since=r.day)
        r.catalogs[r.day] = replace(r.catalog, entries=entries)
        r.prices.equities["NEW"] = r.prices.equities.pop(ticker)
        r.actions = dict(stock_mergers=[dict(
            id=str(UUID(int=910)), process_date=str(r.day), effective_date=str(r.day), payable_date=str(r.day),
            acquiree_symbol=ticker, acquiree_cusip="000000222", acquiree_rate=Decimal(1),
            acquirer_symbol="NEW", acquirer_cusip="000000111", acquirer_rate=Decimal(1))])
        (tmp_path / "reviews").mkdir()
        (tmp_path / "reviews" / f"{r.day}.json").write_text(json.dumps(r.review))
        monkeypatch.setattr(rc1_daily, "MarketData", Mock())
        rc1_daily.capture_day(db, tmp_path, r.day, r.now(), clock=r.now)
        assert recover(r, True)["reason"] == "RC1_LEADER_EXCHANGE_UNRESOLVED"
        rc1_rehearsal.MarketData.assert_not_called()
        assert counts(r) == (1, 0, 0)
        lookup = rc1_rehearsal.MarketData.return_value._get_json
        saved = rc1_daily.receipt_path(tmp_path, r.day)
        body = saved.read_bytes()
        saved.unlink()
        late = rc1_rehearsal.run(r.dsn, r.day, str(r.account), r.root,
                                 r.root / "reviews" / f"{r.day}.json", now=r.now() + timedelta(days=1))
        assert late["reason"] == "RC1_LEADER_EXCHANGE_UNRESOLVED"
        lookup.assert_not_called()
        saved.write_bytes(body)
        responses = [
            {"class": "us_equity", "id": sid, "symbol": ticker, "status": "inactive"},
            {"class": "us_equity", "id": str(key), "symbol": "NEW", "status": "active"}]
        clock = Mock()
        monkeypatch.setattr(rc1_rehearsal.rc1_leaders, "datetime", clock)
        local = r.now().astimezone(rc1_rehearsal.MARKET_ZONE)
        last = local.replace(hour=23, minute=59, second=59).astimezone(timezone.utc)
        midnight = last + timedelta(seconds=1)
        clock.now.return_value = midnight
        assert r.run()["reason"] == "RC1_LEADER_EXCHANGE_UNRESOLVED"
        lookup.assert_not_called()

        def late_response(*args):
            if lookup.call_count == 1:
                return responses[0]
            clock.now.return_value = midnight
            return responses[1]

        clock.now.return_value = last
        lookup.side_effect = late_response
        with monkeypatch.context() as late:
            late.setattr(rc1_rehearsal.v3_posting, "prepare", Mock(side_effect=AssertionError))
            assert r.run()["reason"] == "RC1_LEADER_EXCHANGE_UNRESOLVED"
        assert lookup.call_count == 2 and counts(r) == (1, 0, 0)
        lookup.reset_mock()
        clock.now.return_value = last
        lookup.side_effect = responses
        with monkeypatch.context() as slow:
            prepare = rc1_rehearsal.v3_posting.prepare

            def delayed_prepare(*args, **kwargs):
                result = prepare(*args, **kwargs)
                clock.now.return_value = midnight
                return result

            slow.setattr(rc1_rehearsal.v3_posting, "prepare", delayed_prepare)
            assert r.run()["reason"] == "RC1_LEADER_EXCHANGE_UNRESOLVED"
        assert lookup.call_count == 2 and counts(r) == (1, 0, 0)
        lookup.reset_mock()
        clock.now.return_value = last
        lookup.side_effect = responses
        with monkeypatch.context() as crash:
            crash.setattr(execution, "run_simulated_open", Mock(return_value={"status": "unknown"}))
            assert r.run()["reason"] == "RC1_OPENING_UNRESOLVED"
        assert lookup.call_count == 2 and counts(r) == (1, 1, 0)
        forbidden = Mock(side_effect=AssertionError("a retry must reuse the original confirmation"))
        monkeypatch.setattr(rc1_rehearsal, "MarketData", forbidden)
        marks, confirmation, digest, plan = db.execute("""
            SELECT leader_marks, leader_confirmation, input_digest, plan_digest FROM stocker_rebuild.rc1_rehearsal
        """).fetchone()
        assert confirmation["confirmed_at"] == last.isoformat()
        clock.now.return_value = midnight
        assert digest == rc1_collect.input_digest(*rc1_daily.verify_day(db, tmp_path, r.day))
        assert recover(r, True)["reason"] == "RC1_LEADER_REVIEW_REQUIRED"
        simulate = execution.run_simulated_open
        with monkeypatch.context() as checking:
            checking.setattr(execution, "run_simulated_open", forbidden)
            for prices, proof in (({sid: marks[sid] + 1}, confirmation), (marks, None), ({}, None), (None, None),
                                  (marks, dict(confirmation, confirmed_at="changed"))):
                db.execute("UPDATE stocker_rebuild.rc1_rehearsal SET leader_marks=%s, leader_confirmation=%s",
                           (Jsonb(prices), Jsonb(proof) if proof else None))
                assert r.run()["reason"] == "RC1_LEADER_REVIEW_REQUIRED"
                assert simulate(r.dsn, r.day, v3_digest=plan)["reason"] == "RC1_LEADER_REVIEW_REQUIRED"
                assert counts(r) == (1, 1, 0)
            db.execute("UPDATE stocker_rebuild.rc1_rehearsal SET leader_marks=%s, leader_confirmation=%s",
                       (Jsonb(marks), Jsonb(confirmation)))
            evidence, = db.execute("SELECT evidence FROM stocker_sim.opening_actions").fetchone()
            db.execute("UPDATE stocker_sim.opening_actions SET evidence=evidence-'terminal_pin'")
            assert r.run()["reason"] == "RC1_LEADER_REVIEW_REQUIRED"
            assert simulate(r.dsn, r.day, v3_digest=plan)["reason"] == "RC1_LEADER_REVIEW_REQUIRED"
            db.execute("UPDATE stocker_sim.opening_actions SET evidence=%s", (Jsonb(evidence),))
        result = r.run()
        assert result["status"] == "projected" and r.run() == result
        assert recover(r, True)["replayed"] == 0
        # Completed publications from before the additional proof remain readable.
        db.execute("UPDATE stocker_sim.opening_actions SET evidence=evidence-'terminal_pin'")
        rc1_restart.verify_backup(db, r.account, r.day, r.day, source_root=tmp_path)
        forbidden.assert_not_called()


@pytest.mark.parametrize("change", ["digest", "frozen", "rehearsal"])
def test_earlier_publication_damage_blocks_before_next_simulated_open(sealed, change):
    r = sealed
    assert recover(r, True, through=r.days[1])["replayed"] == 2
    assert recover(r)["status"] == "ready"
    day = r.days[0]
    if change == "digest":
        r.db.execute("UPDATE stocker_rebuild.rc1_publication SET plan_digest=%s WHERE session=%s",
                     ("0" * 64, day))
    elif change == "frozen":
        r.db.execute("""
            UPDATE stocker_rebuild.close_runs c
            SET frozen_input=jsonb_build_object('snapshot', (c.frozen_input->>'snapshot') || ' ')
            FROM stocker_rebuild.rc1_publication p
            WHERE c.request_id=p.request_id AND p.session=%s
        """, (day,))
    else:
        r.db.execute("DELETE FROM stocker_rebuild.rc1_rehearsal WHERE session=%s", (day,))
    before = counts(r)
    for apply in (False, True):
        failed = recover(r, apply)
        assert failed["status"] == "blocked" and failed["replayed"] == 0
        assert counts(r) == before


@pytest.mark.parametrize("change", ["BIL", "marks", "confirmation"])
def test_prepared_quote_tampering_or_unverifiable_leader_stops_recovery(sealed, change, monkeypatch):
    r = sealed
    with monkeypatch.context() as mp:
        mp.setattr(execution, "run_simulated_open", Mock(return_value={"status": "unknown"}))
        assert recover(r, True)["reason"] == "RC1_OPENING_UNRESOLVED"
    assert recover(r)["status"] == "ready"
    if change == "BIL":
        # The two local copies agree with each other and disagree with the sealed raw open.
        r.db.execute("UPDATE stocker_sim.quotes SET price=401 WHERE security_id='BIL'")
        r.db.execute("""UPDATE stocker_rebuild.rc1_rehearsal
                        SET quotes=jsonb_set(quotes, '{BIL}', to_jsonb('401'::text))""")
        reason = "RC1_PREPARED_QUOTE_CHANGED"
    else:
        if change == "marks":
            r.db.execute("""UPDATE stocker_rebuild.rc1_rehearsal SET leader_marks='{"other":1}'""")
        else:
            r.db.execute("UPDATE stocker_rebuild.rc1_rehearsal SET leader_confirmation='{}'")
        reason = "RC1_LEADER_REVIEW_REQUIRED"
    for apply in (False, True):
        assert recover(r, apply)["reason"] == reason
        assert counts(r) == (1, 1, 0)


def interrupt_publication(r, monkeypatch):
    staged = []

    def stop(self, db, day, account):
        staged.append(rc1_collect.latest(db))
        raise InterruptedError("private")

    with monkeypatch.context() as mp:
        mp.setattr(rc1_qualify.Observation, "project", stop)
        failed = recover(r, True)
        assert failed["status"] == "blocked" and "private" not in json.dumps(failed)
    assert len(staged) == 1 and staged[0][0] == r.days[0]
    assert counts(r) == (1, 1, 20)
    clock = Mock()
    clock.now.return_value = r.now()
    monkeypatch.setattr(rc1_restart, "datetime", clock)
    return staged[0]


def test_replay_refuses_replaced_prepared_rehearsal(sealed, monkeypatch):
    r = sealed
    interrupt_publication(r, monkeypatch)
    rehearse = rc1_rehearsal.rehearse_locked

    def replace_prepared(db, dsn, day, *args, **kwargs):
        saved = rehearse(db, dsn, day, *args, **kwargs)
        r.db.execute("UPDATE stocker_rebuild.rc1_rehearsal SET review=review WHERE session=%s", (day,))
        return saved

    monkeypatch.setattr(rc1_rehearsal, "rehearse_locked", replace_prepared)
    result = recover(r, True, through=r.days[0])
    assert result["reason"] == "RC1_RESTART_CONFLICT"
    assert result["last_verified"] == str(r.origin) and result["replayed"] == 0
    assert recover(r, True, through=r.days[0])["status"] == "ready"
    assert counts(r) == (2, 1, 20)


def test_interrupted_publication_keeps_verified_panel_and_reuses_opening(sealed, monkeypatch):
    r = sealed
    day = r.days[0]
    original = rc1_collect.latest(r.db)
    staged = interrupt_publication(r, monkeypatch)
    assert rc1_collect.latest(r.db) == original
    assert recover(r)["last_verified"] == str(r.origin)
    rc1_restart.verify_backup(r.db, r.account, r.origin, r.day, source_root=r.root)

    def opening():
        # Include row versions to detect an identical replacement of committed evidence.
        return [r.db.execute(f"SELECT xmin::text, * FROM {table} ORDER BY 2").fetchall() for table in (
            "stocker_sim.quotes", "stocker_sim.fills", "stocker_rebuild.open_intents",
            "stocker_rebuild.rc1_rehearsal")]

    saved = opening()
    forbidden = Mock(side_effect=AssertionError("completed opening"))
    monkeypatch.setattr(execution, "submit_simulated", forbidden)
    monkeypatch.setattr(execution, "reconcile", forbidden)
    assert recover(r, True, through=day)["replayed"] == 1
    assert rc1_collect.latest(r.db) == staged
    assert recover(r, True, through=day)["replayed"] == 0
    rc1_restart.verify_backup(r.db, r.account, day, day, source_root=r.root)
    assert counts(r) == (2, 1, 20) and opening() == saved
    forbidden.assert_not_called()


@pytest.mark.parametrize("damage", ["review", "quotes", "orphan_panel"])
def test_interrupted_publication_still_blocks_conflicts(sealed, monkeypatch, damage):
    r = sealed
    interrupt_publication(r, monkeypatch)
    if damage == "review":
        r.db.execute("UPDATE stocker_rebuild.rc1_rehearsal SET review=%s", (bytes(32),))
    elif damage == "quotes":
        r.db.execute("UPDATE stocker_sim.quotes SET price=401 WHERE security_id='BIL'")
    else:
        # A standalone collector wins the writer lock after opening verification.
        day = r.days[0]
        simulate = execution.run_simulated_open

        def competing_collection(*args, **kwargs):
            receipt = simulate(*args, **kwargs)
            rc1_collect.collect(r.dsn, r.root, day, r.now())
            return receipt

        with monkeypatch.context() as mp:
            mp.setattr(execution, "run_simulated_open", competing_collection)
            assert recover(r, True)["reason"] == "RC1_REHEARSAL_INVALID"
        assert rc1_collect.latest(r.db)[0] == day
        result = rc1_rehearsal.run(r.dsn, day, str(r.account), r.root,
                                   r.root / "reviews" / f"{day}.json", now=r.now())
        assert result["reason"] == "RC1_RESTART_PANEL_PENDING"
    for apply in False, True:
        result = recover(r, apply)
        assert result["status"] == "blocked" and result["replayed"] == 0
        if damage == "orphan_panel":
            assert result["reason"] == "RC1_RESTART_PANEL_PENDING"
    with pytest.raises(PlanningRefused):
        rc1_restart.verify_backup(r.db, r.account, r.origin, r.day, source_root=r.root)
    assert counts(r) == (1, 1, 20)
