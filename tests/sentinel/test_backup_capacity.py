"""Host capacity publication and lock naming remain independent of USB lifetime."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from sentinel import backup_continuity as continuity
# Host helpers are reviewed source fixtures, outside the immutable application's
# import path. Restore the caller's path after their transitive imports.
_import_path = sys.path[:]
try:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
    import sentinel_backup_lock as locks
    import sentinel_backup_capacity as capacity
    import sentinel_backup_transport as transport
    from sentinel_backup_maintenance import RuntimeBinding
finally:
    sys.path[:] = _import_path


@pytest.mark.parametrize('policy', ['', continuity.POLICY])
def test_missing_backup_directory_keeps_lock_namespace_without_creating_target(tmp_path, policy):
    root=tmp_path/'external'/'backup'
    env={locks.LOCK_ROOT_ENV:str(root), continuity.POLICY_ENV:policy}
    absent=locks._lock_path(env)
    assert absent is not None
    assert not root.exists()
    root.mkdir(parents=True)
    assert locks._lock_path(env)==absent


def test_lock_namespace_never_licenses_a_symlink(tmp_path):
    target=tmp_path/'real';target.mkdir()
    link=tmp_path/'alias';link.symlink_to(target,target_is_directory=True)
    assert locks._lock_path({locks.LOCK_ROOT_ENV:str(link),continuity.POLICY_ENV:continuity.POLICY}) is None


def test_lock_root_cli_accepts_strict_policy_without_creating_media(tmp_path,monkeypatch,capsys):
    root = tmp_path/'missing'/'backup'
    monkeypatch.setenv('SENTINEL_BACKUP_DIR',str(root))
    monkeypatch.delenv(continuity.POLICY_ENV,raising=False)
    monkeypatch.setattr(sys,'argv',['capacity','lock-root'])
    capacity.main()
    assert capsys.readouterr().out.strip() == str(root)
    assert not root.exists()


def test_lock_root_cli_keeps_unknown_policy_refusal(tmp_path,monkeypatch):
    monkeypatch.setenv('SENTINEL_BACKUP_DIR',str(tmp_path/'missing'))
    monkeypatch.setenv(continuity.POLICY_ENV,'UNKNOWN')
    monkeypatch.setattr(sys,'argv',['capacity','lock-root'])
    with pytest.raises(continuity.BackupConfigurationRefused,match='unsupported'):
        capacity.main()


def test_transport_availability_checks_no_broker_or_media_writer(monkeypatch):
    config=dict(backup='/mnt/fixture/backup',transport='/run/sentinel-backup-transport')
    monkeypatch.setattr(continuity,'selected',lambda:True)
    monkeypatch.setattr(transport,'configuration',lambda p:config)
    monkeypatch.setenv('SENTINEL_BACKUP_DIR',config['backup'])
    monkeypatch.setenv('SENTINEL_BACKUP_TRANSPORT_DIR',config['transport'])
    monkeypatch.setenv('SENTINEL_BACKUP_BIND_PROPAGATION','rslave')
    calls=[]
    capacity.transport_root(lambda args:calls.append(args) or '')
    assert calls==[['systemctl','is-active','--quiet','sentinel-backup-transport-root.service']]
    monkeypatch.setenv('SENTINEL_BACKUP_DIR','/mnt/foreign')
    with pytest.raises(RuntimeError,match='differs'):capacity.transport_root(lambda a:calls.append(a))
    assert len(calls)==1


def test_windows_backing_free_space_is_not_replaced_by_virtual_free(monkeypatch):
    monkeypatch.setattr(continuity,'selected',lambda:True)
    monkeypatch.setenv(continuity.KEY_ENV,'private-host-capacity-fixture-'*3)
    monkeypatch.setattr(capacity,'runtime_image',lambda runner:'ghcr.io/fixture@sha256:'+'a'*64)
    class NativePath:
        def __init__(self,path):self.path=str(path)
        def is_absolute(self):return True
        def is_dir(self):return True
        def stat(self):return SimpleNamespace(st_dev=123)
        def read_text(self):return 'microsoft-standard-WSL2'
    monkeypatch.setattr(capacity,'Path',NativePath)
    physical=5*1024**3
    windows=[]
    def backing(runner,**kwargs):
        windows.append(kwargs)
        return dict(distro_path=r'C:\Users\fixture\Ubuntu',free={'C:':physical})
    monkeypatch.setattr(capacity,'windows_storage',backing)
    monkeypatch.setattr(capacity.shutil,'disk_usage',lambda p:SimpleNamespace(free=1024**5))
    info=dict(ID='fixture-native-engine',DockerRootDir='/var/lib/docker',OperatingSystem='Ubuntu')
    sql=[]
    def query(statement,runner):
        sql.append(statement)
        return json.dumps(dict(system_identifier='42',postmaster_start_us=123,observed_at=100))
    monkeypatch.setattr(capacity,'sql',query)
    captured=[]
    original=continuity.seal
    def seal(kind,proof):captured.append((kind,proof));return original(kind,proof)
    monkeypatch.setattr(continuity,'seal',seal)
    capacity.publish(lambda args:json.dumps(info))
    assert windows==[{'docker_desktop':False}]
    assert captured==[('CAPACITY',dict(system_identifier='42',postmaster_start_us=123,
        observed_at=100,engine_id='fixture-native-engine',physical_free_bytes=physical))]
    assert len(sql)==2 and sql[-1].startswith('COPY')
    # Reporting unsafe space is honest; the runtime must not turn this into
    # permission to continue. It separately checks the real database filesystem.
    with pytest.raises(continuity.BackupUnavailable):
        continuity.validate_capacity(captured[0][1],dict(system_identifier='42',postmaster_start_us=123,now=100))


@pytest.mark.parametrize('changed', ['none', 'primary', 'archive', 'capacity'])
def test_continuity_checkpoint_combines_capacity_read_and_reuses_pass_image(monkeypatch, changed):
    monkeypatch.setattr(continuity, 'selected', lambda: True)
    monkeypatch.setenv(continuity.KEY_ENV, 'private-host-capacity-fixture-' * 3)
    monkeypatch.setenv('SENTINEL_LOCAL_PAPER_ACCOUNT_ID', 'PAfixture')
    sha = 'a' * 64
    runtime = RuntimeBinding('registry/repo@sha256:' + sha, 'b' * 40)
    archive = '000000010000000000000009'
    primary = dict(postmaster_start_us=123)
    capacity_value = dict(system_identifier='42', postmaster_start_us=123,
                          observed_at=100, engine_id='db-engine-id',
                          physical_free_bytes=continuity.RESERVE_BYTES)
    proof = dict(ownership_state='SENTINEL_OWNED', broker='alpaca', broker_account_id='PAfixture',
                 takeover_epoch=1, system_identifier='42', postmaster_start_us=123,
                 deployment_id='test-deployment', last_archive_at=99, now=101,
                 last_archived_wal=archive,
                 capacity=json.dumps(continuity.seal('CAPACITY', capacity_value)))
    if changed == 'primary':
        proof['postmaster_start_us'] += 1
    elif changed == 'archive':
        proof['last_archived_wal'] = '00000001000000000000000A'
    elif changed == 'capacity':
        proof['now'] = 100 + continuity.CAPACITY_MAX_AGE
    chain = dict(enabled=True, system_identifier='42', recoverable_through_wal=archive)
    statements = []
    records = []

    def query(statement, runner):
        statements.append(statement)
        return json.dumps(proof) if len(statements) == 1 else ''

    def publish(name, record):
        records.append((name, record))
        return 'publish'

    monkeypatch.setattr(capacity, 'sql', query)
    monkeypatch.setattr(continuity, 'publication_sql', publish)
    def no_spawn(command):
        pytest.fail('pass binding unexpectedly rechecked by ' + repr(command))
    assert capacity.checkpoint(chain, runtime, primary, no_spawn) is (changed == 'none')
    assert 'pg_stat_archiver' in statements[0] and 'pg_read_file' in statements[0]
    assert len(statements) == (2 if changed == 'none' else 1)
    if changed == 'none':
        [(name, record)] = records
        assert name == continuity.CHECKPOINT
        assert record['proof']['context']['git_commit'] == runtime.head
        assert record['proof']['context']['runtime_image_digest'] == 'sha256:' + sha
