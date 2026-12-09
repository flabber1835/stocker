"""Positive lifecycle and independent bounded-generation/WAL retention oracles."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

from sentinel import backup_retention as retention

ROOT = Path(os.environ.get("SENTINEL_REPO_ROOT", Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(ROOT / "scripts"))
import sentinel_backup_maintenance as coordinator

SYSTEM = "7377777777777777777"
IMAGE = "sha256:" + "d" * 64
SEGMENT = 16 * 1024 * 1024
NOW = int(datetime(2026, 9, 19, 12, tzinfo=timezone.utc).timestamp())


def position(index):
    value = index * SEGMENT
    return f"{value >> 32:X}/{value & 0xffffffff:X}"


def make_base(root, name, index=10, timeline=1):
    path = root / "base" / name
    path.mkdir()
    (path / "backup_manifest").write_text(json.dumps({"WAL-Ranges": [
        {"Timeline": timeline, "Start-LSN": position(index), "End-LSN": position(index + 1)}]}))
    (path / "backup_label").write_text("independent synthetic metadata; no physical proof claimed\n")
    (path / "sentinel-recovery-marker").write_text(
        f"marker=sentinel-backup-{name[5:]}-42\nlsn={position(index + 2)}\n"
        f"wal={timeline:08X}0000000000000010\nsystem_identifier={SYSTEM}\n")
    (path / "sentinel-pitr-base-identity").write_text(
        f"schema=sentinel.base-backup-pitr/2\nsystem_identifier={SYSTEM}\n")
    (path / "relation-data").write_bytes(b"preserve or unlink this file; never use it as restore authority")
    return path


def select(root, name):
    (root / "base" / f".sentinel-runtime-base-{SYSTEM}-v1").write_text(
        f"schema=sentinel.runtime-base/1\nsystem_identifier={SYSTEM}\nbase_backup={name}\n")


def receipt(item):
    return {"base_backup": item["name"], "metadata_sha256": item["metadata_sha256"],
            "marker": item["marker"], "target_lsn": item["target_lsn"],
            "system_identifier": SYSTEM, "runtime_image": IMAGE, "physical_only": False}


@pytest.fixture
def media(tmp_path):
    for part in ("base", "wal"):
        (tmp_path / part).mkdir()
        (tmp_path / part / retention.MARKER).write_text(retention.MARKER[1:] + "\n")
    (tmp_path / "wal" / ("cluster-" + SYSTEM)).mkdir()
    first = datetime(2026, 8, 15, tzinfo=timezone.utc)
    for day in range(36):
        for hour in (0, 12):
            stamp = first + timedelta(days=day, hours=hour)
            make_base(tmp_path, stamp.strftime("base-%Y%m%dT%H%M%SZ"), 100 + day * 2 + hour // 12)
    select(tmp_path, "base-20260919T120000Z")
    return retention.Media(tmp_path, SYSTEM)


def apply(media):
    with retention.media_lock(media.base):
        return retention.retain(media, receipt(media.selected()), IMAGE, NOW, SEGMENT)


def test_bounded_retention_and_exact_start_segment_boundary(media):
    namespace = media.wal / ("cluster-" + SYSTEM)
    for name in ("0000000100000000000000A9", "0000000100000000000000AA",
                 "000000020000000000000001", "00000002.history", "unknown.keep"):
        (namespace / name).write_bytes(b"archived fixture")
        (namespace / (name + ".sha256")).write_text("fixture")
    result = apply(media)
    expected = {"base-20260919T120000Z", "base-20260919T000000Z"}
    assert set(media.inventory()) == expected
    assert result["base_removed"] == 70
    assert result["wal_floor_segment"] == 170
    assert not (namespace / "0000000100000000000000A9").exists()
    assert not (namespace / "0000000100000000000000A9.sha256").exists()
    for name in ("0000000100000000000000AA", "000000020000000000000001",
                 "00000002.history", "unknown.keep"):
        assert (namespace / name).read_bytes() == b"archived fixture"
    assert apply(media)["base_removed"] == 0


@pytest.mark.parametrize("field,value", [
    ("physical_only", True), ("physical_only", 0), ("metadata_sha256", "a" * 64),
    ("runtime_image", "sha256:" + "b" * 64), ("system_identifier", "123"),
    ("base_backup", "base-20260919T000000Z"), ("marker", "wrong"), ("target_lsn", "0/1"),
])
def test_bad_restore_evidence_never_deletes(media, field, value):
    proof = receipt(media.selected())
    proof[field] = value
    with pytest.raises(retention.Refused, match="receipt identity"):
        retention.retain(media, proof, IMAGE, NOW, SEGMENT)
    assert len(media.inventory()) == 72


def base_chain_receipt(item):
    return dict(schema='sentinel.verified-base-chain/1',base_backup=item['name'],
        metadata_sha256=item['metadata_sha256'],marker=item['marker'],
        target_lsn=item['target_lsn'],system_identifier=SYSTEM,
        physical_verified=True,wal_integrity='sha256-sidecar-v1')


def test_verified_daily_base_and_chain_allow_bounded_retention_without_restore(media):
    with retention.media_lock(media.base):
        result=retention.retain(media,base_chain_receipt(media.selected()),IMAGE,NOW,SEGMENT)
    assert result['base_removed']==70 and len(media.inventory())==2


@pytest.mark.parametrize('key,value', [('physical_verified',False),('physical_verified',1),
    ('metadata_sha256','a'*64),('base_backup','base-20260919T000000Z'),('marker','foreign'),
    ('target_lsn','0/1'),('system_identifier','123'),('wal_integrity','unchecked'),
    ('extra','not permitted')])
def test_unverified_or_foreign_daily_base_never_deletes(media,key,value):
    proof=base_chain_receipt(media.selected());proof[key]=value
    with retention.media_lock(media.base),pytest.raises(retention.Refused,match='receipt identity'):
        retention.retain(media,proof,IMAGE,NOW,SEGMENT)
    assert len(media.inventory())==72


def test_removed_verified_base_identity_guard_is_detected(media,monkeypatch):
    original=retention.require
    monkeypatch.setattr(retention,'require',lambda ok,reason:
        None if reason=='verified base-chain receipt identity mismatch' else original(ok,reason))
    with pytest.raises(pytest.fail.Exception,match='DID NOT RAISE'):
        test_unverified_or_foreign_daily_base_never_deletes(media,'system_identifier','123')


def test_every_manifest_range_contributes_to_retention_floor(media):
    path = media.base / "base-20260919T000000Z" / "backup_manifest"
    value = json.loads(path.read_text())
    value["WAL-Ranges"].insert(0, {"Timeline": 1, "Start-LSN": "0/1000000", "End-LSN": "0/2000000"})
    path.write_text(json.dumps(value))
    assert apply(media)["wal_floor_segment"] == 1


def test_mixed_timelines_keep_all_wal(media):
    path = media.base / "base-20260919T000000Z" / "backup_manifest"
    value = json.loads(path.read_text())
    value["WAL-Ranges"][0]["Timeline"] = 2
    path.write_text(json.dumps(value))
    namespace = media.wal / ("cluster-" + SYSTEM)
    old = namespace / "000000010000000000000001"
    old.write_bytes(b"old timeline")
    assert apply(media)["wal_policy"] == "mixed_timelines_preserved"
    assert old.exists()


@pytest.mark.parametrize("fault", ["alias", "foreign", "incomplete", "future", "duplicate"])
def test_ambiguous_inventory_never_deletes(media, fault):
    path = media.base / "base-20260815T000000Z"
    if fault == "alias":
        (path / "backup_label").unlink()
        (path / "backup_label").symlink_to(media.base / "base-20260919T120000Z" / "backup_label")
    elif fault == "foreign":
        (path / "sentinel-pitr-base-identity").write_text("system_identifier=123\n")
    elif fault == "incomplete":
        (media.base / ".base-20260919T120000Z.part-1").mkdir()
    elif fault == "future":
        make_base(media.base.parent, "base-20260920T120000Z")
    else:
        (path / "backup_manifest").write_text('{"WAL-Ranges":[],"WAL-Ranges":[]}')
    with pytest.raises((retention.Refused, OSError)):
        apply(media)
    assert (media.base / "base-20260816T000000Z").is_dir()
    assert not (media.base / retention.JOURNAL).exists()


def test_restart_after_partial_quarantine_deletion(media, monkeypatch):
    real = retention.shutil.rmtree
    def interrupted(path):
        (path / "backup_manifest").unlink()
        raise OSError("simulated power loss during removal")
    interrupted.avoids_symlink_attacks = True
    monkeypatch.setattr(retention.shutil, "rmtree", interrupted)
    with pytest.raises(OSError, match="power loss"):
        apply(media)
    assert (media.base / retention.JOURNAL).exists()
    assert list(media.base.glob(".sentinel-prune-*"))
    monkeypatch.setattr(retention.shutil, "rmtree", real)
    assert apply(media)["retention_ready"]
    assert len(media.inventory()) == 2
    assert not (media.base / retention.JOURNAL).exists()


def test_retention_deadline_survives_restart_and_responds_to_changed_admission(media, monkeypatch):
    high_space = type('Space', (), {'f_bavail': 9 * 1024**3, 'f_frsize': 1})()
    monkeypatch.setattr(retention.os, 'statvfs', lambda _: high_space)
    selected = media.selected()
    assert retention.retention_due(media, selected, SEGMENT, NOW)
    with retention.media_lock(media.base):
        retention.retain(media, receipt(selected), IMAGE, NOW, SEGMENT, record_schedule=True)

    reopened = retention.Media(media.base.parent, SYSTEM)
    deadline = NOW + retention.RETENTION_INTERVAL_SECONDS
    assert not retention.retention_due(reopened, selected, SEGMENT, deadline - 1)
    assert retention.retention_due(reopened, selected, SEGMENT, deadline)
    assert retention.retention_due(reopened, selected, SEGMENT, NOW - 1)
    assert retention.retention_due(reopened, selected, SEGMENT * 2, NOW + 1)
    assert retention.retention_due(reopened, dict(selected, metadata_sha256='b' * 64), SEGMENT, NOW + 1)
    journal = reopened.base / retention.JOURNAL
    journal.write_text('partial record')
    assert retention.retention_due(reopened, selected, SEGMENT, NOW + 1)
    journal.unlink()
    high_space.f_bavail = 0
    assert retention.retention_due(reopened, selected, SEGMENT, NOW + 1)
    high_space.f_bavail = 9 * 1024**3
    (reopened.base / retention.LAST_RETENTION).write_text('{"schema": "wrong"}')
    assert retention.retention_due(reopened, selected, SEGMENT, NOW + 1)


def test_restart_revalidates_every_protected_identity(media, monkeypatch):
    real = retention.os.rename
    monkeypatch.setattr(retention.os, "rename", lambda *_: (_ for _ in ()).throw(OSError("crash")))
    with pytest.raises(OSError):
        apply(media)
    monkeypatch.setattr(retention.os, "rename", real)
    (media.base / "base-20260919T000000Z" / "backup_label").write_text("changed")
    with pytest.raises(retention.Refused, match="protected backup changed"):
        apply(media)
    assert (media.base / "base-20260815T000000Z").is_dir()


def test_metadata_digest_matches_external_sha256sum(media):
    item = media.selected()
    directory = media.base / item["name"]
    raw = subprocess.check_output(["sha256sum", *retention.FIELDS], cwd=directory)
    assert hashlib.sha256(raw).hexdigest() == item["metadata_sha256"]


def test_worker_lock_survives_parent_death(media, tmp_path):
    ready = tmp_path / "worker.ready"
    command = (f'. "{ROOT}/scripts/sentinel-backup-media-lock.sh"; '
               f'sentinel_media_lock "{media.base}" shared; '
               f'sleep 30 & child=$!; echo "$child" > "{ready}"; wait')
    parent = subprocess.Popen(["sh", "-ceu", command])
    child = None
    try:
        until = time.monotonic() + 5
        while not ready.exists() and time.monotonic() < until:
            time.sleep(.01)
        assert ready.exists()
        child = int(ready.read_text())
        parent.kill()
        parent.wait(timeout=5)
        with pytest.raises(BlockingIOError):
            with retention.media_lock(media.base):
                pytest.fail("lost-worker lock was not inherited")
    finally:
        if child:
            os.kill(child, signal.SIGKILL)
        if parent.poll() is None:
            parent.kill()
        parent.wait(timeout=5)
    until = time.monotonic() + 5
    while True:
        try:
            with retention.media_lock(media.base):
                break
        except BlockingIOError:
            assert time.monotonic() < until
            time.sleep(.01)


class Boundary:
    """Only process/provider boundaries are doubled; production policy executes."""
    def __init__(self):
        self.name = "base-20260919T120000Z"
        self.calls = []
        self.restored = False
        self.base_verified = True
        self.fail = None
        self.old = False
        self.selected_override = None
        self.published = []
        self.close_work = False

    def selected(self):
        return {"name": self.selected_override or self.name, "metadata_sha256": "a" * 64,
                "timestamp": NOW - (90000 if self.old else 0),
                "ranges": [{"timeline": 1, "start": 10 * SEGMENT, "end": 11 * SEGMENT}],
                "marker": "sentinel-backup-20260919T120000Z-42", "target_lsn": "0/D000000"}

    def __call__(self, command, **kwargs):
        self.calls.append(command)
        joined = " ".join(command)
        if len(command) == 5 and command[3] == 'sentinel-maintenance-media':
            return command[4]
        if self.fail and self.fail in joined:
            raise coordinator.Refused("injected boundary failure")
        if command == ["git", "rev-parse", "HEAD"]:
            return "f" * 40
        if command[:3] == ["git", "status", "--porcelain"]:
            return ""
        if command[:3] == ["docker", "image", "inspect"]:
            return "f" * 40
        if command[:3] == ["docker", "rm", "-f"]:
            assert any("observe-current" in call and "--name" in call
                       and call[call.index("--name") + 1] == command[3] for call in self.calls)
            return ""
        if command[:3] in (["docker", "volume", "ls"], ["docker", "network", "ls"]):
            return ""
        if "'publication_frontier'" in joined:
            return json.dumps(dict(base=dict(base_backup=self.name,system_identifier=SYSTEM),base_current=True))
        if "WHERE kind='BASE_BACKUP'" in joined:
            if not self.base_verified:return ''
            item=self.selected()
            return json.dumps(dict(authentic=True,proof=dict(schema='sentinel.verified-base/1',
                physical_verified=True,metadata_sha256=item['metadata_sha256'],base_backup=item['name'],
                marker=item['marker'],marker_lsn=item['target_lsn'],system_identifier=SYSTEM)))
        if "WHERE kind='MAINTENANCE_PROGRESS'" in joined:
            return json.dumps(dict(authentic=True,
                proof=next(value for value in reversed(self.published) if 'attempt' in value)))
        if "json_build_object" in joined and 'INSERT INTO sentinel_backup_evidence' not in joined:
            return json.dumps({"system_id": SYSTEM, "now": NOW, "timeline": "00000001",
                               "postmaster_start_us": 1790000000000000,
                               "lsn": "0/D000000", "segment_size": SEGMENT,
                               "callback_tables": True, "publication_tables": True})
        if command[-1].startswith('SELECT EXISTS (SELECT FROM sentinel_automation_lease'):
            return 't' if self.close_work else 'f'
        if "INSERT INTO sentinel_backup_evidence" in joined:
            value = json.loads(command[-1].split("WITH evidence AS (SELECT '", 1)[1]
                               .split("'::jsonb AS proof)", 1)[0])
            self.published.append(value)
            return json.dumps({'proof':value,'observed_at':datetime.now(timezone.utc).isoformat()}) if (
                "SELECT 'RUNTIME_CHAIN'" in joined) else json.dumps(value)
        if "SELECT proof::text" in joined:
            return json.dumps(receipt(self.selected())) if self.restored else ""
        if "sentinel.backup_retention" in command:
            if "observe" in command or 'observe-current' in command:
                if '--market-at' in command:
                    now = int(command[command.index('--market-at') + 1])
                    if '--retention-segment-bytes' in command:
                        reserved, boundary = retention.market_reservation_observation(now)
                        return json.dumps(dict(selected=self.selected(), market_reserved=reserved,
                                               market_observation_until=boundary, retention_due=True))
                    reserved, limit = retention.market_reservation_observation(now)
                    return json.dumps(dict(selected=self.selected(), market_reserved=reserved,
                                           market_observation_until=limit))
                return json.dumps(self.selected())
            request = json.loads(kwargs["stdin"])
            retention.valid_receipt(request["receipt"], self.selected(), SYSTEM, request['image'])
            return '{"retention_ready":true}'
        if command[:2] == ["bash", "scripts/sentinel-base-backup.sh"]:
            self.old = False
            if '--maintenance-progress' in command:
                value = json.loads(command[command.index('--maintenance-progress') + 1])
                self.published.append(dict(value, base_backup=self.name, phase='VERIFY_CHAIN'))
            return "verified_base_backup:/media/base/" + self.name
        if command[:2] == ["bash", "scripts/sentinel-restore-drill.sh"]:
            assert command == ["bash", "scripts/sentinel-restore-drill.sh", "--backup", "/media/base/" + self.name]
            self.restored = True
            return "full restore succeeded"
        if command[:2] == ["bash", "scripts/sentinel-backup-status.sh"]:
            assert command[-1] == "/media/base/" + self.name
            return ("wal_chain_ready:true start_index=11 end=00000001000000000000000D "
                    "segments=3 marker=00000001000000000000000C history=none\n"
                    "backup_ready:true base=/media/base/" + self.name
                    + " age_hours=0 wal_age_hours=0 system_id=" + SYSTEM)
        raise AssertionError("unmodeled command: " + repr(command))


@pytest.fixture
def boundary(monkeypatch, tmp_path):
    monkeypatch.setattr(coordinator, "ROOT", tmp_path)
    monkeypatch.setenv("SENTINEL_RUNTIME_IMAGE_REF", IMAGE)
    return Boundary()


def test_production_tick_renews_verified_base_and_retains_without_restore(boundary):
    boundary.old = True
    assert coordinator.tick("/media", boundary)["retention_ready"]
    calls = [" ".join(call) for call in boundary.calls]
    create = next(i for i, call in enumerate(calls) if "scripts/sentinel-base-backup.sh" in call)
    verify = next(i for i, call in enumerate(calls) if "scripts/sentinel-backup-status.sh" in call)
    delete = next(i for i, call in enumerate(calls) if "sentinel.backup_retention retain" in call)
    assert create < verify < delete
    assert sum('scripts/sentinel-backup-status.sh' in call for call in calls)==1
    assert not any('scripts/sentinel-restore-drill.sh' in call for call in calls)
    boundary.calls.clear()
    assert coordinator.tick("/media", boundary)["retention_ready"]
    assert not any("scripts/sentinel-base-backup.sh" in call or "scripts/sentinel-restore-drill.sh" in call
                   for call in boundary.calls)


class RuntimeTransition:
    """A predecessor marker lacks the replacement executable admission."""
    def __init__(self, boundary, fault=None):
        self.boundary = boundary
        boundary.base_verified = False
        self.predecessor = boundary.name
        self.old_proof = {**receipt(boundary.selected()), "runtime_image": "sha256:" + "e" * 64}
        if fault is not None:
            self.old_proof[fault[0]] = fault[1]
        self.fail_successor_restore = False

    def __call__(self, command, **kwargs):
        joined = " ".join(command)
        if "WHERE kind='RESTORE_DRILL'" in joined and self.boundary.name == self.predecessor:
            self.boundary.calls.append(command)
            return json.dumps(self.old_proof)
        if command[:2] == ["bash", "scripts/sentinel-base-backup.sh"]:
            self.boundary.calls.append(command)
            self.boundary.name = "base-20260919T120100Z"
            self.boundary.restored = False
            if '--maintenance-progress' in command:
                value = json.loads(command[command.index('--maintenance-progress') + 1])
                self.boundary.published.append(dict(value, base_backup=self.boundary.name, phase='VERIFY_CHAIN'))
            return "verified_base_backup:/media/base/" + self.boundary.name
        if command[:2] == ["bash", "scripts/sentinel-restore-drill.sh"]:
            if self.boundary.name == self.predecessor or self.fail_successor_restore:
                self.boundary.calls.append(command)
                raise coordinator.Refused("RETAINED_RUNTIME_ADMISSION_REQUIRED")
        return self.boundary(command, **kwargs)


def test_runtime_transition_reuses_genuine_base_proof_without_copy_or_restore(boundary):
    runtime = RuntimeTransition(boundary)
    assert coordinator.tick("/media", runtime)["retention_ready"]
    calls = [" ".join(call) for call in boundary.calls]
    assert not any('scripts/sentinel-base-backup.sh' in call or 'restore-drill.sh' in call for call in calls)
    assert boundary.name == runtime.predecessor
    assert runtime.old_proof["runtime_image"] != IMAGE
    boundary.calls.clear()
    assert coordinator.tick("/media", runtime)["retention_ready"]
    assert not any("scripts/sentinel-base-backup.sh" in call or "scripts/sentinel-restore-drill.sh" in call
                   for call in boundary.calls)


def test_missing_proof_refuses_retention_without_starting_a_restore(boundary):
    boundary.base_verified=False
    for _ in range(2):
        with pytest.raises(coordinator.Refused,match='neither verified producer nor genuine restore'):
            coordinator.tick('/media',boundary)
    assert not any('scripts/sentinel-base-backup.sh' in call or 'restore-drill.sh' in call
        or 'retain' in call for call in boundary.calls)


@pytest.mark.parametrize('key,value',[('authentic',False),('physical_verified',False),
    ('physical_verified',1),('metadata_sha256','b'*64),('system_identifier','123'),
    ('base_backup','base-20260919T000000Z'),('marker','foreign'),('marker_lsn','0/1')])
def test_unverified_producer_never_reaches_retention_or_restore(boundary,key,value):
    def runner(command,**kwargs):
        raw=boundary(command,**kwargs)
        if "WHERE kind='BASE_BACKUP'" in ' '.join(command):
            record=json.loads(raw)
            if key=='authentic':record[key]=value
            else:record['proof'][key]=value
            return json.dumps(record)
        return raw
    with pytest.raises(coordinator.Refused,match='producer evidence'):
        coordinator.tick('/media',runner)
    assert not any('retain' in call or 'restore-drill.sh' in call for call in boundary.calls)


def test_missing_proof_cannot_start_automatic_restore_even_on_image_change(boundary):
    runtime=RuntimeTransition(boundary)
    runtime.old_proof['physical_only']=True
    with pytest.raises(coordinator.Refused):coordinator.tick('/media',runtime)
    assert not any('restore-drill.sh' in call or 'sentinel-base-backup.sh' in call for call in boundary.calls)


def test_runtime_transition_accepts_digest_qualified_registry_predecessor(boundary):
    runtime = RuntimeTransition(boundary)
    runtime.old_proof["runtime_image"] = "ghcr.io/example/sentinel@sha256:" + "e" * 64
    assert coordinator.tick("/media", runtime)["retention_ready"]
    assert not any('scripts/sentinel-base-backup.sh' in call or 'restore-drill.sh' in call for call in boundary.calls)


@pytest.mark.parametrize("field,value", [
    ("physical_only", True), ("physical_only", 0), ("metadata_sha256", "b" * 64),
    ("base_backup", "base-20260919T000000Z"), ("marker", "foreign-marker"),
    ("target_lsn", "0/1"), ("system_identifier", "123"),
    ("runtime_image", ""), ("runtime_image", "sentinel:latest"), ("runtime_image", 123),
])
def test_runtime_renewal_requires_exact_bound_full_receipt(boundary, field, value):
    runtime = RuntimeTransition(boundary, (field, value))
    with pytest.raises(coordinator.Refused, match='neither verified producer nor genuine restore'):
        coordinator.tick("/media", runtime)
    assert not any("scripts/sentinel-base-backup.sh" in call or "retain" in call for call in boundary.calls)


def test_recurring_renewal_allows_copy_cleanup_and_publication(boundary):
    boundary.old = True
    budgets = {}

    def run(command, **kwargs):
        if command[:1] == ['bash']:
            budgets[command[1]] = kwargs['timeout']
        return boundary(command, **kwargs)

    assert coordinator.tick('/media', run)['retention_ready']
    assert budgets['scripts/sentinel-base-backup.sh'] == 900
    assert 'scripts/sentinel-restore-drill.sh' not in budgets


@pytest.mark.parametrize("failure", ["scripts/sentinel-base-backup.sh", "scripts/sentinel-backup-status.sh",
                                     "WHERE kind='BASE_BACKUP'"])
def test_failed_boundary_never_reaches_retention(boundary, failure):
    boundary.old = True
    boundary.fail = failure
    with pytest.raises(coordinator.Refused):
        coordinator.tick("/media", boundary)
    assert not any("retain" in call for call in boundary.calls)


def test_successful_restore_without_durable_receipt_refuses(boundary):
    boundary.base_verified=False
    real = boundary.__call__
    def lost_receipt(command, **kwargs):
        result = real(command, **kwargs)
        return "" if "WHERE kind='RESTORE_DRILL'" in " ".join(command) else result
    with pytest.raises(coordinator.Refused, match='neither verified producer nor genuine restore'):
        coordinator.tick("/media", lost_receipt)
    assert not any("retain" in call for call in boundary.calls)


@pytest.mark.parametrize("segments,due", [(510, False), (511, True), (512, True)])
def test_proactive_wal_boundary_is_independent_of_age(boundary, segments, due):
    item = boundary.selected()
    observation = {"now": NOW, "timeline": "00000001", "segment_size": SEGMENT,
                   "lsn": position(10 + segments)}
    assert coordinator.renewal_due(item, observation) is due


@pytest.mark.parametrize('utc,allowed', [
    ('2026-07-13T12:29:59',True), ('2026-07-13T12:30:00',False),
    ('2026-07-13T20:59:59',False), ('2026-07-13T21:00:00',True),
    ('2026-11-19T13:29:59',True), ('2026-11-19T13:30:00',False),
    ('2026-11-19T21:00:00',False), ('2026-11-19T21:59:59',False), ('2026-11-19T22:00:00',True),
    ('2026-11-27T18:59:59',False), ('2026-11-27T19:00:00',True),
    ('2026-11-26T16:00:00',True), ('2026-11-28T16:00:00',True),
])
def test_exchange_reservation_controls_actual_bulk_tick(boundary, monkeypatch, utc, allowed):
    now = int(datetime.fromisoformat(utc).replace(tzinfo=timezone.utc).timestamp())
    monkeypatch.setitem(globals(), 'NOW', now)
    result = coordinator.tick('/media', boundary)
    assert ('retention_ready' in result) == allowed
    assert len(boundary.published) == 1


def test_live_close_job_after_window_releases_discretionary_work_only_at_completion(boundary):
    boundary.close_work = True
    assert coordinator.tick('/media', boundary)['maintenance_deferred']
    boundary.close_work = False
    assert coordinator.tick('/media', boundary)['retention_ready']


def test_checkpoint_crossing_market_boundary_defers_retention(boundary, monkeypatch):
    import sentinel_backup_capacity

    edge = int(datetime(2026, 11, 19, 13, 30, tzinfo=timezone.utc).timestamp())
    monkeypatch.setitem(globals(), 'NOW', edge - 1)

    def checkpoint(*args):
        monkeypatch.setitem(globals(), 'NOW', edge)

    monkeypatch.setattr(sentinel_backup_capacity, 'checkpoint', checkpoint)
    result = coordinator.tick('/media', boundary)
    assert result['maintenance_deferred'] and result['runtime_chain_current']
    assert not any('retain' in command for command in boundary.calls)


def test_calendar_unavailability_keeps_freshness_and_defers_discretionary_work(boundary, monkeypatch):
    from sentinel.feed import calendar
    def unavailable(day):
        raise calendar.CalendarUnavailable('missing calendar')
    monkeypatch.setattr(calendar, 'session_window', unavailable)
    result = coordinator.tick('/media', boundary)
    assert result['maintenance_deferred'] and result['runtime_chain_current']
    assert not any('retain' in command for command in boundary.calls)


def test_live_close_work_requires_native_owner_and_unexpired_lease():
    import psycopg
    from tests.support.postgres import _EphemeralPostgres
    server = _EphemeralPostgres()
    try:
        server.start()
        with psycopg.connect(server.sync_dsn, autocommit=True) as conn:
            def runner(command, **kwargs):
                value = conn.execute(command[-1]).fetchone()[0]
                return json.dumps(value) if isinstance(value, dict) else ('t' if value else 'f')
            conn.execute("""CREATE TEMP TABLE sentinel_backup_evidence(kind text, observed_at timestamptz,
                proof jsonb, evidence_sha256 text, seq bigint)""")
            def allowed():
                observation = coordinator.observe_primary(runner)
                return coordinator.heavy_work_allowed(observation, False, runner)
            assert allowed()  # Base backups can run before the rest of the schema exists.
            conn.execute("""
                CREATE TEMP TABLE sentinel_automation_lease(id int, holder_id text, expires_at timestamptz);
                CREATE TEMP TABLE sentinel_automation_service_instances(instance_id text, state text,
                    heartbeat_at timestamptz, callback_started_at timestamptz, callback_deadline_at timestamptz);
                INSERT INTO sentinel_automation_lease VALUES (1,'leader',now()+interval '1 hour');
                INSERT INTO sentinel_automation_service_instances VALUES
                    ('leader','PREPARE_CALLBACK',now(),now(),now()+interval '1 minute')
                """)
            assert not allowed()
            conn.execute("UPDATE sentinel_automation_service_instances SET callback_deadline_at=now()")
            assert allowed()
            conn.execute("""
                CREATE TEMP TABLE sentinel_operational_snapshot_jobs(job_id int);
                CREATE TEMP TABLE sentinel_snapshot_workers(job_id int, owner text);
                CREATE TEMP TABLE sentinel_snapshot_jobs(job_id int, owner text, fence int, state text,
                    publication_version int, lease_until timestamptz, deadline timestamptz);
                INSERT INTO sentinel_operational_snapshot_jobs VALUES(1);
                INSERT INTO sentinel_snapshot_jobs VALUES(1,'worker',1,'VALIDATING',NULL,
                    now()+interval '1 minute',now()+interval '5 minutes')
                """)
            assert allowed()
            conn.execute("INSERT INTO sentinel_snapshot_workers VALUES(1,'worker')")
            assert not allowed()
            conn.execute("UPDATE sentinel_snapshot_jobs SET lease_until=now()")
            assert allowed()
    finally:
        server.stop()


@pytest.mark.parametrize('reason', ['timeline','wal','age_limit','small_segment_count'])
def test_urgent_base_runs_inside_market_reservation_without_retention(boundary, monkeypatch, reason):
    stamp = int(datetime(2026,11,19,21,0,tzinfo=timezone.utc).timestamp())
    monkeypatch.setitem(globals(), 'NOW', stamp)
    initial = boundary.selected()
    ordinary = coordinator.observe_primary
    def observe(runner):
        value = ordinary(runner)
        if boundary.old and reason == 'timeline':
            value['timeline'] = '00000002'
        if boundary.old and reason in ('wal','small_segment_count'):
            if reason == 'small_segment_count':
                value['segment_size'] = 1024**2
            lsn = initial['ranges'][0]['end'] + 512 * value['segment_size']
            value['lsn'] = f'{lsn >> 32:X}/{lsn & 0xffffffff:X}'
        return value
    previous = boundary.selected
    def selected():
        value = previous()
        if boundary.old and reason == 'age_limit':
            value['timestamp'] = stamp - (30*3600-1200)
        return value
    monkeypatch.setattr(boundary,'selected',selected)
    monkeypatch.setattr(coordinator,'observe_primary',observe)
    boundary.old = True
    result = coordinator.tick('/media', boundary)
    assert result['base_renewed_for'] == ('wal' if reason=='small_segment_count' else reason)
    assert sum('scripts/sentinel-base-backup.sh' in call for call in boundary.calls) == 1
    assert result['runtime_chain_current'] and result['maintenance_deferred']
    phases = [proof['phase'] for proof in boundary.published if 'phase' in proof]
    assert phases == ['BASE_BACKUP', 'VERIFY_CHAIN', 'COMPLETE']
    assert not any('retain' in call for call in boundary.calls)


def test_daily_preopen_slot_and_installation_result_reuse(boundary):
    stamp=int(datetime(2026,10,15,9,tzinfo=timezone.utc).timestamp())
    observation=dict(now=stamp,timeline='00000001',segment_size=SEGMENT,lsn='0/D000000')
    selected=boundary.selected()
    selected['timestamp']=stamp-15*3600
    assert coordinator.renewal_due(selected,observation)
    selected['timestamp']=stamp-3600
    assert not coordinator.renewal_due(selected,observation)


@pytest.mark.parametrize('renewal_due', [False, True])
def test_market_deferral_publishes_current_chain_without_allocation_or_deletion(
        boundary, monkeypatch, renewal_due):
    stamp=int(datetime(2026,10,15,13,31,tzinfo=timezone.utc).timestamp())
    original=coordinator.observe_primary
    monkeypatch.setattr(coordinator,'observe_primary',lambda runner:{**original(runner),'now':stamp})
    selected = boundary.selected()
    selected['timestamp'] = stamp - (90000 if renewal_due else 0)
    monkeypatch.setattr(boundary, 'selected', lambda: dict(selected))
    result=coordinator.tick('/media',boundary)
    assert result.get('maintenance_deferred') is True
    assert result.get('renewal_due') is renewal_due
    assert result.get('runtime_chain_current') is True
    assert not any('scripts/sentinel-base-backup.sh' in c or 'scripts/sentinel-restore-drill.sh' in c
                   or 'retain' in c for c in boundary.calls)
    assert not any(c[:3] in (['docker', 'volume', 'ls'], ['docker', 'network', 'ls'])
                   for c in boundary.calls)
    assert sum('scripts/sentinel-backup-status.sh' in c for c in boundary.calls) == 1
    chains = [proof for proof in boundary.published if proof.get('wal_integrity')]
    assert len(chains) == 1
    assert chains[0]['base_backup'] == boundary.name
    assert chains[0]['integrity_read_passes'] == 1


@pytest.mark.parametrize('fault', ['status', 'base-proof', 'interval', 'write', 'readback'])
def test_market_deferral_never_excuses_a_failed_chain_or_evidence(
        boundary, monkeypatch, capsys, fault):
    stamp=int(datetime(2026,10,15,13,31,tzinfo=timezone.utc).timestamp())
    monkeypatch.setitem(globals(), 'NOW', stamp)
    if fault == 'base-proof':
        boundary.base_verified = False
    def runner(command, **kwargs):
        if fault == 'status' and 'scripts/sentinel-backup-status.sh' in command:
            raise coordinator.Refused('unverified chain')
        if "INSERT INTO sentinel_backup_evidence" in ' '.join(command):
            if fault == 'write':
                raise coordinator.Refused('evidence write failed')
            if fault == 'readback':
                return '{}'
        result = boundary(command, **kwargs)
        if fault == 'interval' and 'scripts/sentinel-backup-status.sh' in command:
            return result.replace('segments=3', 'segments=2')
        return result
    with pytest.raises(coordinator.Refused):
        coordinator.tick('/media', runner)
    assert not any('retain' in c or 'scripts/sentinel-base-backup.sh' in c
                   or 'scripts/sentinel-restore-drill.sh' in c for c in boundary.calls)
    output = capsys.readouterr().out
    assert 'maintenance_ready' not in output and 'maintenance_deferred' not in output


def test_removed_market_chain_publication_is_detected_by_executed_acceptance(
        boundary, monkeypatch):
    monkeypatch.setattr(coordinator, 'publish_runtime_chain', lambda *args,**kwargs: None)
    with pytest.raises(ValueError,match='success without publication'):
        test_market_deferral_publishes_current_chain_without_allocation_or_deletion(
            boundary, monkeypatch, True)


def test_removed_market_deferral_is_detected_by_executed_acceptance(boundary, monkeypatch):
    import inspect
    source = inspect.getsource(coordinator._tick)
    assert 'if deferred:' in source
    broken = source.replace('if deferred:', 'if False:', 1)
    namespace = {}
    exec(compile(broken, 'market-deferral-falsifier', 'exec'), coordinator.__dict__, namespace)
    monkeypatch.setattr(coordinator, '_tick', namespace['_tick'])
    with pytest.raises(AssertionError):
        test_market_deferral_publishes_current_chain_without_allocation_or_deletion(
            boundary, monkeypatch, True)


def test_timeline_advance_renews_and_regression_refuses(boundary):
    observation = {"now": NOW, "timeline": "00000002", "segment_size": SEGMENT, "lsn": "0/D000000"}
    assert coordinator.renewal_due(boundary.selected(), observation)
    observation["timeline"] = "00000000"
    with pytest.raises(coordinator.Refused, match="regressed"):
        coordinator.renewal_due(boundary.selected(), observation)


def test_selected_historical_generation_is_never_pruned(media):
    select(media.base.parent, "base-20260815T000000Z")
    result = apply(media)
    assert "base-20260815T000000Z" in result["kept"]
    assert result["wal_floor_segment"] == 100
    assert set(result["kept"]) == {
        "base-20260815T000000Z", "base-20260919T000000Z", "base-20260919T120000Z"}


def test_many_intraday_renewals_do_not_expand_hot_retention(media):
    for minute in range(1, 60):
        make_base(media.base.parent, f"base-20260919T11{minute:02}00Z", 170)
    result = apply(media)
    assert set(result["kept"]) == {"base-20260919T120000Z", "base-20260919T115900Z"}
    assert result["base_removed"] == 129


@pytest.mark.parametrize('verified_producer',[False,True])
def test_healthy_tick_reclaims_only_after_verified_chain_and_base_evidence(boundary,verified_producer):
    boundary.restored = True
    boundary.base_verified=verified_producer
    coordinator.tick("/media", boundary)
    calls = [" ".join(call) for call in boundary.calls]
    proof = next(i for i, call in enumerate(calls) if
        ("WHERE kind='BASE_BACKUP'" if verified_producer else "WHERE kind='RESTORE_DRILL'") in call)
    verify = next(i for i, call in enumerate(calls) if "scripts/sentinel-backup-status.sh" in call)
    retain = next(i for i, call in enumerate(calls) if "sentinel.backup_retention retain" in call)
    assert verify < proof < retain
    assert sum("sentinel.backup_retention retain" in call for call in calls) == 1
    assert sum("scripts/sentinel-backup-status.sh" in call for call in calls) == 1
    assert not any("scripts/sentinel-base-backup.sh" in call or "scripts/sentinel-restore-drill.sh" in call
                   for call in calls)


@pytest.mark.parametrize("renewed", [False, True])
def test_maintenance_publishes_verified_current_chain_before_ready_or_retention(
        boundary, renewed, capsys):
    boundary.restored = not renewed
    boundary.old = renewed
    coordinator.tick("/media", boundary)
    chains = [proof for proof in boundary.published if proof.get('wal_integrity')]
    assert len(chains) == 1
    proof = chains[0]
    assert proof["base_backup"] == boundary.name
    assert proof["system_identifier"] == SYSTEM
    assert proof["recoverable_from_wal"] == "00000001000000000000000B"
    assert proof["recoverable_through_wal"] == "00000001000000000000000D"
    assert proof["recovery_marker_wal"] == "00000001000000000000000C"
    assert proof["wal_segments"] == 3 and proof["integrity_read_passes"] == 1
    progress = [proof for proof in boundary.published if proof.get('schema') == 'sentinel.backup-maintenance-progress/1']
    if renewed:
        assert [proof['phase'] for proof in progress] == ['BASE_BACKUP', 'VERIFY_CHAIN', 'COMPLETE']
        assert len({proof['attempt'] for proof in progress}) == 1
        assert len({(proof['started_at'],proof['deadline']) for proof in progress}) == 1
        assert progress[0]['deadline']-progress[0]['started_at'] == 3600
    else:
        assert not progress
    calls = [" ".join(call) for call in boundary.calls]
    publication = next(i for i, call in enumerate(calls) if "SELECT 'RUNTIME_CHAIN'" in call)
    retain = next(i for i, call in enumerate(calls) if "sentinel.backup_retention retain" in call)
    assert publication < retain
    assert '"maintenance_ready": true' in capsys.readouterr().out


@pytest.mark.parametrize("fault", ["missing", "duplicate", "base", "cluster", "count",
    "start", "marker", "history", "unverified", "write", "readback"])
@pytest.mark.parametrize("renewed", [False, True])
def test_missing_or_contradictory_chain_never_reports_healthy_or_retains(
        boundary, fault, renewed, capsys):
    boundary.restored = not renewed
    boundary.old = renewed
    def runner(command, **kwargs):
        if "INSERT INTO sentinel_backup_evidence" in " ".join(command):
            if fault == "write":
                raise coordinator.Refused("evidence write failed")
            if fault == "readback":
                return '{}'
        result = boundary(command, **kwargs)
        if command[:2] == ["bash", "scripts/sentinel-backup-status.sh"]:
            if fault == "missing": return "backup_ready:true"
            if fault == "duplicate": return result + '\n' + result
            if fault == "base": return result.replace(boundary.name, "base-20260919T000000Z")
            if fault == "cluster": return result.replace(SYSTEM, "123")
            if fault == "count": return result.replace("segments=3", "segments=2")
            if fault == "start": return result.replace("start_index=11", "start_index=10")
            if fault == "marker": return result.replace("marker=00000001000000000000000C", "marker=00000001000000000000000E")
            if fault == "history": return result.replace("history=none", "history=00000001.history")
            if fault == "unverified": return result.replace("wal_chain_ready:true", "wal_chain_ready:false")
        return result
    with pytest.raises(coordinator.Refused):
        coordinator.tick("/media", runner)
    assert not any("retain" in call for call in boundary.calls)
    assert "maintenance_ready" not in capsys.readouterr().out


def test_removed_chain_publication_is_detected_by_actual_tick_acceptance(
        boundary, capsys, monkeypatch):
    monkeypatch.setattr(coordinator, "publish_runtime_chain", lambda *args,**kwargs: None)
    with pytest.raises(ValueError,match='success without publication'):
        test_maintenance_publishes_verified_current_chain_before_ready_or_retention(
            boundary, False, capsys)


def test_removed_interval_guard_is_detected_by_actual_refusal_acceptance(
        boundary, capsys, monkeypatch):
    import inspect
    source = inspect.getsource(coordinator.runtime_chain_proof)
    assert "or count != last-start+1" in source
    broken = source.replace("or count != last-start+1", "or False", 1)
    namespace = {}
    exec(compile(broken, 'runtime-chain-guard-falsifier', 'exec'), coordinator.__dict__, namespace)
    monkeypatch.setattr(coordinator, 'runtime_chain_proof', namespace['runtime_chain_proof'])
    with pytest.raises(pytest.fail.Exception):
        test_missing_or_contradictory_chain_never_reports_healthy_or_retains(
            boundary, 'count', False, capsys)


@pytest.mark.parametrize("size,start,first,end,marker,target,count", [
    (1024*1024, 4095, "0000000000000FFF", "0000000100000001",
     "0000000100000000", "1/1", 3),
    (16*1024*1024, 255, "00000000000000FF", "0000000100000001",
     "00000000000000FF", "1/0", 3),
    (1024**3, 4, "0000000100000000", "0000000100000000",
     "0000000100000000", "1/1", 1),
])
@pytest.mark.parametrize("timeline", [1, 2])
def test_chain_geometry_log_rollover_boundary_marker_and_timeline_history(
        boundary, size, start, first, end, marker, target, count, timeline):
    selected = boundary.selected()
    selected.update(target_lsn=target,
                    ranges=[dict(timeline=timeline, start=0, end=start*size)])
    observation = dict(system_id=SYSTEM, segment_size=size,
                       timeline=f"{timeline:08X}")
    history = "none" if timeline == 1 else "00000002.history"
    report = (f"wal_chain_ready:true start_index={start} end={timeline:08X}{end} "
              f"segments={count} marker={timeline:08X}{marker} history={history}\n"
              f"backup_ready:true base=/media/base/{boundary.name} "
              f"age_hours=0 wal_age_hours=0 system_id={SYSTEM}")
    proof = coordinator.publish_runtime_chain(report, selected, observation, "/media", boundary)
    assert proof["recoverable_from_wal"] == f"{timeline:08X}{first}"
    assert proof["wal_segments"] == count
    assert proof["timeline_history"] == (None if timeline == 1 else history)
    assert proof["integrity_objects_hashed"] == count + (timeline == 2)


def test_expired_proven_base_is_replaced_before_any_chain_or_retention_check(boundary):
    boundary.restored = True
    boundary.old = True
    coordinator.tick("/media", boundary)
    calls = [" ".join(call) for call in boundary.calls]
    producer = next(i for i, call in enumerate(calls) if "scripts/sentinel-base-backup.sh" in call)
    verify = next(i for i, call in enumerate(calls) if "scripts/sentinel-backup-status.sh" in call)
    assert producer < verify


def test_successor_identity_mismatch_refuses_before_status_or_retention(boundary):
    boundary.old = True
    boundary.selected_override = "base-20260919T110000Z"
    with pytest.raises(coordinator.Refused, match="successor differs"):
        coordinator.tick("/media", boundary)
    assert not any("scripts/sentinel-backup-status.sh" in call or "retain" in call
                   for call in boundary.calls)


@pytest.mark.parametrize('interrupted', [False, True])
def test_promoted_backup_without_runtime_selection_cannot_be_healthy(
        tmp_path, boundary, interrupted, capsys, monkeypatch):
    from test_shell_lifecycle import ShellLab
    lab = ShellLab(tmp_path)
    # Extend the shell fixture's minimal manifest with the start LSN required
    # by the retention worker; this remains synthetic media, not restore proof.
    adapter = tmp_path / 'bin' / 'pg_basebackup'
    adapter.write_text(adapter.read_text().replace(
        '"Timeline": 1, "End-LSN": CHECKPOINT_LSN',
        '"Timeline": 1, "Start-LSN": "0/1000000", "End-LSN": CHECKPOINT_LSN'))
    if interrupted:
        lab.env['BACKUP_LAB_FAULT'] = 'selection-publish:before'
    initial = lab.run()
    assert (initial.returncode != 0) is interrupted
    base = lab.base / 'base-20260910T120000Z'
    os.utime(base / 'backup_manifest', (1789041600, 1789041600))
    lab.env.pop('BACKUP_LAB_FAULT', None)
    # Reproduce the audit's misleading discovery result using the real shell.
    status = lab.run('sentinel-backup-status.sh')
    assert status.returncode == 0, status.stdout + status.stderr
    for part in ('base', 'wal'):
        (lab.media / part / retention.MARKER).write_text(retention.MARKER[1:] + '\n')
    disk = retention.Media(lab.media, SYSTEM)
    boundary.name = base.name
    boundary.restored = True
    def runner(command, **kwargs):
        if 'observe' in command:
            # Use the canonical worker's actual selection read, not a fabricated
            # successful observation. Other external services remain fixtures.
            with retention.media_lock(disk.base):
                item = disk.selected()
            item['timestamp'] = NOW  # Control fixture age; selection bytes are real.
            if '--market-at' in command:
                reserved, limit = retention.market_reservation_observation(NOW)
                return json.dumps(dict(selected=item, market_reserved=reserved,
                                       market_observation_until=limit))
            return json.dumps(item)
        return boundary(command, **kwargs)
    if interrupted:
        with pytest.raises(FileNotFoundError):
            coordinator.tick(str(lab.media), runner)
        real_tick = coordinator.tick
        monkeypatch.setattr(coordinator, 'tick', lambda root,**kwargs: real_tick(root, runner,**kwargs))
        monkeypatch.setattr(coordinator, 'lock_is_held', lambda: True)
        monkeypatch.setenv('SENTINEL_BASE_BACKUP_LOCK_ROOT', str(lab.media))
        assert coordinator.main([]) == 4
        assert 'maintenance_ready' not in capsys.readouterr().out
        assert not any('retain' in call or 'scripts/sentinel-restore-drill.sh' in call
                       for call in boundary.calls)
    else:
        # A valid selection makes it through observation to exact-path status.
        # Stop at that external boundary rather than claim a physical restore.
        def stop_at_status(command, **kwargs):
            if 'scripts/sentinel-backup-status.sh' in command:
                assert command[-1] == str(base)
                raise coordinator.Refused('reached exact selected status')
            return runner(command, **kwargs)
        with pytest.raises(coordinator.Refused, match='reached exact selected status'):
            coordinator.tick(str(lab.media), stop_at_status)


def test_reaper_keeps_active_recent_foreign_and_unlabeled_resources():
    old = "sentinel-restore-drill-20260918T120000Z-42-" + "a" * 32
    recent = "sentinel-restore-drill-20260919T113000Z-42-" + "b" * 32
    active = "sentinel-restore-drill-20260918T120000Z-43-" + "c" * 32
    removed = []
    def runner(command, **_):
        kind = command[1]
        if command[1:3] == ["volume", "ls"]:
            return "\n".join([old, recent, active])
        if command[1:3] == ["network", "ls"]:
            return old
        if command[2] == "inspect":
            name = command[-1]
            return json.dumps({"Name": name, "Labels": {"sentinel.restore-drill": "v1"},
                               "CreatedAt" if kind == "volume" else "Created":
                                   "2026-09-19T11:30:00.123456789Z" if name == recent else "2026-09-18T12:00:00.987654321Z",
                               "Containers": {"active": {}} if kind == "network" else None})
        if command[1] == "ps":
            return "running-container" if "volume=" + active in command else ""
        if command[2] == "rm":
            removed.append((kind, command[-1]))
            return ""
        raise AssertionError(command)
    assert coordinator.reap_restore_resources(NOW, runner) == 1
    assert removed == [("volume", old)]
    def changed_label(command, **kwargs):
        raw = runner(command, **kwargs)
        if command[2] == "inspect":
            value = json.loads(raw)
            value["Labels"] = {}
            return json.dumps(value)
        return raw
    removed.clear()
    with pytest.raises(coordinator.Refused, match="identity changed"):
        coordinator.reap_restore_resources(NOW, changed_label)
    assert removed == []


@pytest.mark.parametrize("bases_first", [True, False])
def test_bounds_are_checked_before_deletion(media, monkeypatch, bases_first):
    # Receipt acquisition precedes the retention operation and has its own
    # selected-base read. Do not charge that fixture setup to inventory reads.
    proof = receipt(media.selected())
    monkeypatch.setattr(retention, "MAX_BASES", 3)
    scandir = os.scandir
    @contextmanager
    def ordered(path):
        with scandir(path) as entries:
            if Path(path) == media.base:
                values = sorted(entries, key=lambda entry: (
                    entry.name.startswith("base-") != bases_first, entry.name))
                yield iter(values)
            else:
                yield entries
    monkeypatch.setattr(retention.os, "scandir", ordered)
    original, reads = retention.metadata, []
    def counted(*args):
        reads.append(args[1])
        return original(*args)
    monkeypatch.setattr(retention, "metadata", counted)
    with retention.media_lock(media.base):
        with pytest.raises(retention.Refused, match="base inventory limit exceeded"):
            retention.retain(media, proof, IMAGE, NOW, SEGMENT)
    assert len(reads) <= 4, "inventory ceiling must stop reads before spending the full scan budget"
    assert (media.base / "base-20260815T000000Z").is_dir()
    assert not (media.base / retention.JOURNAL).exists()


def test_renewal_refuses_future_clock_and_regressed_wal(boundary):
    item = boundary.selected()
    observation = {"now": NOW - 1, "timeline": "00000001", "lsn": "0/D000000", "segment_size": SEGMENT}
    with pytest.raises(coordinator.Refused, match="future-dated"):
        coordinator.renewal_due(item, observation)
    observation.update(now=NOW, lsn="0/1000000")
    with pytest.raises(coordinator.Refused, match="WAL regressed"):
        coordinator.renewal_due(item, observation)


def test_journal_clock_regression_preserves_obsolete_and_protected_bases(media, monkeypatch):
    real = retention.os.rename
    monkeypatch.setattr(retention.os, "rename", lambda *_: (_ for _ in ()).throw(OSError("crash")))
    with pytest.raises(OSError):
        retention.retain(media, receipt(media.selected()), IMAGE, NOW + 600, SEGMENT)
    monkeypatch.setattr(retention.os, "rename", real)
    with pytest.raises(retention.Refused, match="journal clock regressed"):
        apply(media)
    assert len(media.inventory()) == 72


def test_private_wal_alias_refuses_before_any_base_deletion(media):
    outside = media.base.parent / "untouched"
    outside.write_bytes(b"outside retained data")
    os.link(outside, media.wal / ("cluster-" + SYSTEM) / "000000010000000000000001")
    with pytest.raises(retention.Refused):
        apply(media)
    assert len(media.inventory()) == 72
    assert outside.read_bytes() == b"outside retained data"


def test_loop_has_one_owner_retries_failed_tick_and_releases_lock(tmp_path, monkeypatch):
    import types
    monkeypatch.setenv("SENTINEL_BASE_BACKUP_LOCK_ROOT", str(tmp_path))
    monkeypatch.setattr(coordinator,'_latest_publication',lambda:None)
    calls = []
    active = []
    def child(command, **kwargs):
        assert not active, "a second supervisor launched a concurrent tick"
        active.append(True)
        assert command == ["bash", "scripts/sentinel-backup-maintenance.sh"]
        assert len(kwargs["pass_fds"]) == 1
        os.fstat(kwargs["pass_fds"][0])
        assert coordinator.supervise() == 0
        active.clear()
        calls.append(command)
        return types.SimpleNamespace(returncode=4)
    def stop(delay):
        assert 299 <= delay <= 300
        raise KeyboardInterrupt()
    monkeypatch.setattr(coordinator.subprocess, "run", child)
    monkeypatch.setattr(coordinator.time, "sleep", stop)
    for _ in range(2):
        with pytest.raises(KeyboardInterrupt):
            coordinator.supervise()
    assert len(calls) == 2


def test_real_postgres_semantic_bootstrap_and_durable_receipt_query(media):
    import psycopg
    from psycopg.types.json import Jsonb
    from tests.support.postgres import _EphemeralPostgres
    from sentinel import schema, restore_validation
    from sentinel.feed import store

    server = _EphemeralPostgres()
    try:
        server.start()
        with psycopg.connect(server.sync_dsn) as conn:
            schema.ensure_schema(conn)
            store.migrate_schema(conn)
            report = restore_validation.validate_restored_database(conn)
            assert report["transaction_read_only"] is True
            assert report["command_count"] == 0
            assert report["account_bound"] is False
        item = media.selected()
        proof = receipt(item)
        with psycopg.connect(server.sync_dsn) as conn:
            conn.execute("""WITH evidence AS (SELECT %s::jsonb AS proof)
                INSERT INTO sentinel_backup_evidence(kind,evidence_sha256,proof)
                SELECT 'RESTORE_DRILL',encode(sha256(convert_to(proof::text,'UTF8')),'hex'),proof
                FROM evidence""", (Jsonb(proof),))
            conn.commit()
            def database_boundary(command, **_):
                assert command[:2] == ["docker", "compose"]
                row = conn.execute(command[-1]).fetchone()
                return row[0] if row else ""
            observation = {"system_id": SYSTEM}
            assert coordinator._selected_full_restore_receipt(item, observation, database_boundary) == proof
            assert proof['runtime_image']==IMAGE  # Original attribution is never rewritten.
    finally:
        server.stop()


def test_progress_migration_and_database_guard_preserve_state_and_original_deadline():
    import psycopg
    from psycopg.types.json import Jsonb
    from tests.support.postgres import _EphemeralPostgres
    from sentinel import schema
    server = _EphemeralPostgres()
    try:
        server.start()
        with psycopg.connect(server.sync_dsn) as conn:
            schema.ensure_schema(conn)
            conn.execute('DROP TRIGGER sentinel_backup_progress_guard ON sentinel_backup_evidence')
            conn.execute('ALTER TABLE sentinel_backup_evidence DROP CONSTRAINT sentinel_backup_evidence_kind_check')
            conn.execute("ALTER TABLE sentinel_backup_evidence ADD CONSTRAINT sentinel_backup_evidence_kind_check CHECK (kind IN ('BASE_BACKUP','RUNTIME_CHAIN','RESTORE_DRILL'))")
            conn.execute("INSERT INTO sentinel_backup_evidence(kind,evidence_sha256,proof) VALUES ('BASE_BACKUP',%s,%s)", ('a'*64, Jsonb({'retained':'unchanged'})))
            conn.commit()
            old_control = conn.execute('SELECT * FROM sentinel_automation_control').fetchall()
            old_proof = conn.execute('SELECT * FROM sentinel_backup_evidence').fetchall()
            conn.rollback()
            conn.execute("UPDATE sentinel_automation_control SET enabled=true,kill_switch_engaged=false,"
                " deployment_id='diagnostic',broker='alpaca-paper',broker_account_id='diagnostic',"
                " takeover_epoch=1,certificate_sha256=%s,rollout_mode='PINNED_1_00',rollout_version=1,config_sha256=%s"
                " WHERE id=1", ('f'*64, 'c'*64))
            with pytest.raises(schema.SchemaMigrationRefused, match='requires fenced'):
                schema.ensure_schema(conn)
            assert conn.execute('SELECT * FROM sentinel_automation_control').fetchall() == old_control
            conn.rollback()
            with pytest.raises(schema.SchemaMigrationRefused):
                schema.require_runtime_schema(conn)
            schema.ensure_schema(conn)
            schema.require_runtime_schema(conn)
            assert conn.execute('SELECT * FROM sentinel_automation_control').fetchall() == old_control
            assert conn.execute('SELECT * FROM sentinel_backup_evidence').fetchall() == old_proof
            proof = dict(schema='sentinel.backup-maintenance-progress/1', attempt='a'*32,
                started_at=NOW, deadline=NOW+3600, image=IMAGE, system_identifier=SYSTEM,
                predecessor_base='base-20260919T000000Z', base_backup='base-20260919T000000Z', phase='BASE_BACKUP')
            def append(value):
                conn.execute("INSERT INTO sentinel_backup_evidence(kind,evidence_sha256,proof) VALUES ('MAINTENANCE_PROGRESS',%s,%s)", ('b'*64, Jsonb(value)))
            append(proof)
            conn.commit()
            bad = dict(proof, phase='VERIFY_RESTORE', deadline=proof['deadline']+1)
            with pytest.raises(psycopg.errors.RaiseException):
                append(bad)
            conn.rollback()
            good = dict(proof, phase='VERIFY_RESTORE', base_backup='base-20260919T120000Z')
            append(good)
            conn.commit()
            with pytest.raises(psycopg.errors.RaiseException):
                conn.execute("DELETE FROM sentinel_backup_evidence WHERE kind='MAINTENANCE_PROGRESS'")
            conn.rollback()
            # Falsifier: removing the actual trigger admits the very same bad deadline.
            conn.execute('DROP TRIGGER sentinel_backup_progress_guard ON sentinel_backup_evidence')
            append(bad)
            conn.rollback()
    finally:
        server.stop()
