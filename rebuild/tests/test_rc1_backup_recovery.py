"""Back up an interrupted simulation and protect the original verified generation."""

from datetime import datetime, timedelta
import errno
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import psycopg
import pytest

from deploy import provision, rc1_backup as local, rc1_database as database, rc1_files as files
from deploy import recovery, shadow_host
from stocker_batch import execution, rc1_daily, rc1_qualify, rc1_restart
from test_rc1_backup import FIRST, REV, generation, meta
from test_rc1_restart import counts, recover, sealed_history


def _repeat(pg, state, due, expected, monkeypatch):
    with monkeypatch.context() as unchanged:
        unchanged.setattr(database, "export", Mock(side_effect=AssertionError("duplicate export")))
        unchanged.setattr(files, "copy_inputs", Mock(side_effect=AssertionError("duplicate copy")))
        unchanged.setattr(local, "_drill", Mock(side_effect=AssertionError("duplicate drill")))
        assert local.backup(pg, state, REV, due) == expected


def test_backup_prepared_next_opening_and_recover_original(monkeypatch):
    pg = Path(os.environ.get("STOCKER_TEST_PG_BIN", "/usr/lib/postgresql/16/bin"))
    if not (pg / "initdb").exists():
        pytest.skip("Local PostgreSQL 16 binaries unavailable")
    for name in ("PGHOSTADDR", "PGSERVICE", "PGOPTIONS"):
        monkeypatch.delenv(name, raising=False)
    with TemporaryDirectory() as private:
        home = Path(private)
        home.chmod(0o750)
        state = home / "state"
        provision.provision(pg, state)
        path = state / "shadow.env"
        env = shadow_host.settings(path)
        original = env["STOCKER_RC1_SHADOW_ACCOUNT"]
        path.write_text(path.read_text().replace(original, str(UUID(int=891))))
        dsn = env["STOCKER_PLANNING_DSN"]
        with database._temporary(pg, state), sealed_history(dsn, state / "captures", monkeypatch) as r:
            clock = Mock(wraps=datetime)
            clock.now.return_value = r.now()
            monkeypatch.setattr(rc1_restart, "datetime", clock)
            with monkeypatch.context() as mp:
                mp.setattr(execution, "run_simulated_open", Mock(return_value={"status": "unknown"}))
                assert recover(r, True)["reason"] == "RC1_OPENING_UNRESOLVED"
            assert counts(r) == (1, 1, 0)
            assert recover(r, through=r.origin)["status"] == "blocked"
            # The opening can be staged before the independent collection receipt.
            receipt = rc1_daily.receipt_path(r.root, r.days[0])
            original_receipt = receipt.read_bytes()
            receipt.unlink()
            # A refused evening qualification leaves an operator receipt on the host.
            assert rc1_qualify.main(["--retain"], {"STOCKER_RC1_DIRECTORY": str(r.root)}) == 1
            note, = state.glob("evening.*")
            assert note.stat().st_mode & 0o777 == 0o600
            assert json.loads(note.read_text())["reason"] == "RC1_PLANNING_DSN_REQUIRED"
            early = local.backup(pg, state, REV, r.day)
            assert early["published"] == str(r.origin) and not receipt.exists()
            assert recover(r, True)["reason"] == "RC1_DAILY_INVALID"
            receipt.write_bytes(b"damaged")
            with pytest.raises(ValueError):
                local.backup(pg, state, REV, r.day)
            receipt.write_bytes(original_receipt)
            stale = local.backup(pg, state, REV, r.day)
            assert early["sha256"] != stale["sha256"]
            assert stale["published"] == str(r.origin) and stale["captured"]
            folder = state / "backups"
            saved = folder / f"{r.day}-{stale['sha256']}"
            assert saved.is_dir() and counts(r) == (1, 1, 0)
            assert home.stat().st_mode & 0o777 == 0o750
            pin = r.db.execute("SELECT review FROM stocker_rebuild.rc1_rehearsal").fetchone()
            r.db.execute("UPDATE stocker_rebuild.rc1_rehearsal SET review=%s", (b"x"*32,))
            with pytest.raises(ValueError, match="original contiguous"):
                local.backup(pg, state, REV, r.day)
            r.db.execute("UPDATE stocker_rebuild.rc1_rehearsal SET review=%s", pin)
            assert list(folder.iterdir()) == [saved]
            parent = home / "isolated"
            parent.mkdir(mode=0o700)
            new = parent / "copy"
            assert local.restore(pg, saved, REV, stale["sha256"], new)["status"] == "restored-stopped"
            assert note.exists() and not list(new.rglob("evening.*"))
            other = shadow_host.settings(new / "shadow.env")["STOCKER_PLANNING_DSN"]
            with database._temporary(pg, new), psycopg.connect(other) as db:
                assert db.execute("SELECT review FROM stocker_rebuild.rc1_rehearsal").fetchone() == pin
                assert recover(r, dsn=other, root=new / "captures")["status"] == "blocked"
                assert db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (0,)
            assert recover(r, True)["replayed"] == 4
            current = local.backup(pg, state, REV, r.day)
            good = folder / f"{r.day}-{current['sha256']}"
            assert current["published"] == str(r.day) and list(folder.iterdir()) == [good]
            _repeat(pg, state, r.day, current, monkeypatch)
            with monkeypatch.context() as tight:
                disk = SimpleNamespace(free=local.RESERVE - 1)
                tight.setattr(local.shutil, "disk_usage", lambda path: disk)
                with pytest.raises(OSError) as denied:
                    local.backup(pg, state, REV, r.day)
                assert denied.value.errno == errno.ENOSPC
                disk.free = local.RESERVE
                _repeat(pg, state, r.day, current, monkeypatch)
            # Same captures, close and table rows. A sequence change still needs a new generation.
            r.db.execute(f"SELECT nextval('{database.SEQUENCE}')")
            with monkeypatch.context() as tight:
                tight.setattr(local.shutil, "disk_usage", lambda path: SimpleNamespace(free=local.RESERVE))
                tight.setattr(database, "export", Mock(side_effect=AssertionError("unsafe export")))
                with pytest.raises(OSError) as denied:
                    local.backup(pg, state, REV, r.day)
                assert denied.value.errno == errno.ENOSPC
                assert list(folder.iterdir()) == [good]
            changed = local.backup(pg, state, REV, r.day)
            assert changed["sha256"] != current["sha256"] and not good.exists()
            good = folder / f"{r.day}-{changed['sha256']}"
            _repeat(pg, state, r.day, changed, monkeypatch)
            # Commit the damage in this disposable database so the backup connection sees it.
            r.db.execute("UPDATE stocker_sim.cash SET balance=balance+1")
            with pytest.raises(ValueError, match="original simulator"):
                local.backup(pg, state, REV, r.day)
            assert list(folder.iterdir()) == [good]
            r.db.execute("UPDATE stocker_sim.cash SET balance=balance-1")
            r.db.execute("DELETE FROM stocker_sim.fills WHERE ctid=(SELECT ctid FROM stocker_sim.fills LIMIT 1)")
            with pytest.raises(ValueError, match="original simulator"):
                local.backup(pg, state, REV, r.day)
            assert list(folder.iterdir()) == [good]


def test_review_correction_survives_rotation_and_restore(monkeypatch):
    pg = Path(os.environ.get("STOCKER_TEST_PG_BIN", "/usr/lib/postgresql/16/bin"))
    if not (pg / "initdb").exists():
        pytest.skip("Local PostgreSQL 16 binaries unavailable")
    for name in ("PGHOSTADDR", "PGSERVICE", "PGOPTIONS"):
        monkeypatch.delenv(name, raising=False)
    with TemporaryDirectory() as private:
        state = Path(private) / "state"
        provision.provision(pg, state)
        path = state / "shadow.env"
        env = shadow_host.settings(path)
        path.write_text(path.read_text().replace(env["STOCKER_RC1_SHADOW_ACCOUNT"], str(UUID(int=891))))
        with database._temporary(pg, state), sealed_history(
                env["STOCKER_PLANNING_DSN"], state / "captures", monkeypatch) as r:
            clock = Mock(wraps=datetime)
            clock.now.return_value = r.now() + timedelta(days=1)
            monkeypatch.setattr(rc1_restart, "datetime", clock)
            day = r.days[0]
            active = r.root / "reviews" / f"{day}.json"
            good = active.read_bytes()
            unresolved = json.dumps(json.loads(good) | {"unresolved": ["requires review"]}).encode()
            active.write_bytes(unresolved)
            assert recover(r, True)["reason"] == "RC1_DISTRIBUTION_DISCREPANCY"
            early = local.backup(pg, state, REV, r.day)
            assert early["status"] == "verified" and early["published"] == str(r.origin)
            store = state / "backups"
            first = store / f"{r.day}-{early['sha256']}"
            active.write_bytes(good)
            assert recover(r, True)["replayed"] == 4
            # No replacement can differ from the correction actually used by replay.
            active.write_text(json.dumps(json.loads(good) | {"reference": "different"}))
            with pytest.raises(ValueError):
                local.backup(pg, state, REV, r.day)
            assert list(store.iterdir()) == [first]
            active.write_bytes(good)
            previous = Path("captures/reviews") / f"{day}.{sha256(unresolved).hexdigest()}.unresolved.json"
            for due in (r.day, r.day + timedelta(days=1)):
                result = local.backup(pg, state, REV, due)
                assert result["status"] == "verified" and result["published"] == str(r.day)
                saved = store / f"{due}-{result['sha256']}"
                assert (saved / previous).read_bytes() == unresolved and not first.exists()
                assert not (state / previous).exists()
            _repeat(pg, state, due, result, monkeypatch)
            new = Path(private) / "copy"
            assert local.restore(pg, saved, REV, result["sha256"], new)["status"] == "restored-stopped"
            assert (new / previous).read_bytes() == unresolved
            assert (new / active.relative_to(state)).read_bytes() == good
            (saved / previous).write_bytes(good)
            with pytest.raises(ValueError):
                local.backup(pg, state, REV, due)
            assert saved.exists()


@pytest.mark.parametrize("bad", ["missing", "resolved", "name", "hash", "hardlink"])
def test_review_history_requires_original_unresolved_bytes_and_active_review(tmp_path, bad):
    reviews = tmp_path / "captures" / "reviews"
    reviews.mkdir(parents=True)
    review = dict(session=str(FIRST), reference="dated", listings={}, ordinary={}, unresolved=[])
    current = reviews / f"{FIRST}.json"
    if bad != "missing":
        current.write_text(json.dumps(review))
    if bad != "resolved":
        review["unresolved"] = ["pending"]
    data = json.dumps(review).encode()
    digest = "0"*64 if bad == "hash" else sha256(data).hexdigest()
    history = reviews / ("extra.json" if bad == "name" else f"{FIRST}.{digest}.unresolved.json")
    history.write_bytes(data)
    if bad == "hardlink":
        (tmp_path / "link").hardlink_to(history)
    with pytest.raises(ValueError):
        files.captures(reviews.parent, sealed=False)


def test_changed_history_blocks_promotion_before_pruning(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    state = home / "state"
    state.mkdir(mode=0o700)
    folder = state / "backups"
    folder.mkdir(mode=0o700)
    good, _ = generation(folder, FIRST)

    def damaged(pg, state, rev, day, work, dsn):
        manifest = meta(work, day)
        table = "stocker_sim.fills"
        data = b"changed"
        (work / "database" / f"planning.{table}.bin").write_bytes(data)
        manifest.database.journals["planning"].tables[table] = database.Table(rows=0, sha256=sha256(data).hexdigest())
        return manifest, [], None

    monkeypatch.setattr(local, "_prepare", damaged)
    monkeypatch.setattr(local, "_drill", lambda pg, src, rev, sha, parent: (files.verify(src, rev, sha), None))
    with pytest.raises(ValueError):
        local.backup(Path("/unused"), state, REV, FIRST)
    assert list(folder.iterdir()) == [good]
    home.chmod(0o770)
    monkeypatch.setattr(local, "_prepare", Mock(side_effect=AssertionError("unsafe home")))
    with pytest.raises(ValueError):
        local.backup(Path("/unused"), state, REV, FIRST)


@pytest.mark.parametrize("failure", [OSError(errno.ENOSPC, "private"), OSError(errno.EDQUOT, "private"),
                                     psycopg.errors.DiskFull("private"), None])
def test_disk_shortage_is_distinct_and_private(monkeypatch, tmp_path, capsys, failure):
    monkeypatch.setattr(local.shutil, "disk_usage", lambda path: SimpleNamespace(free=local.RESERVE))

    def run(*args):
        if failure is not None:
            raise failure
        local._space(tmp_path, 1)

    monkeypatch.setattr(recovery, "command", run)
    assert recovery.main(["backup", REV, str(tmp_path), "pin"]) == 1
    assert json.loads(capsys.readouterr().err) == dict(status="blocked", reason="RC1_LOCAL_LOW_SPACE")
