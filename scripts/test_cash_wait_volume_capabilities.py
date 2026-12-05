#!/usr/bin/env python3
"""Exercise actual Compose mount rights without credentials or financial data."""
from __future__ import annotations

import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import uuid

ROOT = Path(__file__).resolve().parents[1]
STATE, CASH, AUTHORITY = '/var/lib/sentinel', '/var/lib/sentinel-cash-wait', '/var/lib/sentinel-authority'
ROLES = ('sentinel-panel', 'sentinel-automation', 'sentinel-verifier', 'sentinel-authorized-cli')
LABEL = 'sentinel.cash-wait-capability-probe'
PROBE = r'''
import errno, os, sys, tempfile
from pathlib import Path
from sentinel import activation_fee_wait as wait
assert (os.getuid(),os.getgid()) == (10001,10001), 'WRONG_RUNTIME_UID'
legacy=wait._target(None).parent
cash=wait._target(None,scheduler_owned=True).parent
assert str(legacy)=='/var/lib/sentinel' and str(cash)=='/var/lib/sentinel-cash-wait'
assert all((path.stat().st_uid,path.stat().st_gid)==(10001,10001) for path in (legacy,cash)), 'VOLUME_INITIAL_OWNER'
def refused(path, failure):
    target=path/'.cash-capability-forbidden'
    try:
        fd=os.open(target,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    except OSError as exc:
        assert exc.errno in {errno.EROFS,errno.EACCES,errno.EPERM}, str(exc)
    else:
        os.close(fd); target.unlink()
        raise RuntimeError(failure)
mode=sys.argv[1]
if sys.argv[2]!='cli':
    refused(legacy,'LEGACY_WRITE_ALLOWED')
refused(Path('/var/lib/sentinel-authority'),'AUTHORITY_WRITE_ALLOWED')
target=cash/'.cash-capability-probe'
if mode=='writer':
    try:
        fd,name=tempfile.mkstemp(dir=cash,prefix='.cash-capability-')
        with os.fdopen(fd,'wb') as stream:
            stream.write(b'isolated-mount-probe'); stream.flush(); os.fsync(stream.fileno())
        os.replace(name,target)
    except OSError as exc:
        raise RuntimeError('PROOF_WRITE_REQUIRED') from exc
else:
    if mode!='initialize':
        assert target.read_bytes()==b'isolated-mount-probe', 'PROOF_READER_CANNOT_READ'
    refused(cash,'PROOF_READER_WRITE_ALLOWED')
print('CASH_MOUNT_CAPABILITY_PASS')
'''


def call(argv, *, env=None, check=True):
    return subprocess.run(argv,cwd=ROOT,env=env,text=True,capture_output=True,
                          timeout=60,check=check)


def docker(*args, **kwargs):
    return call(['docker','--context','default',*args],**kwargs)


def graph(folder):
    authority=folder/'authority'
    authority.mkdir(mode=0o777); authority.chmod(0o777)
    (authority/'operator-progress').mkdir()
    backup=folder/'backup'; backup.mkdir()
    fixture=folder/'fixture.env'
    fixture.write_text('\n'.join([
        'SENTINEL_GIT_COMMIT='+'1'*40,
        'SENTINEL_RUNTIME_IMAGE_REPOSITORY=sentinel-fixture',
        'SENTINEL_RUNTIME_IMAGE_DIGEST=sha256:'+'2'*64,
        'SENTINEL_TEST_IMAGE_DIGEST=sha256:'+'2'*64,
        'SENTINEL_LOCAL_PAPER_IMAGE=sentinel-fixture:local',
        'SENTINEL_LOCAL_PAPER_MODE=OWNER_AUTHORIZED_FUNCTION_FIRST_V1',
        'SENTINEL_LOCAL_PAPER_ACCOUNT_ID=PAFIXTURE',
        'SENTINEL_LOCAL_PAPER_BACKUP_POLICY=REQUIRED_V1',
        'SENTINEL_POSTGRES_PASSWORD=isolated-fixture-not-a-secret',
        'SENTINEL_PUBLICATION_RECEIPT_KEY=isolated-fixture-receipt-key-only-32-bytes',
        'SENTINEL_AUTHORITY_ARTIFACTS_DIR='+str(authority),
        'SENTINEL_BACKUP_DIR='+str(backup),
    ])+'\n')
    clean={key:value for key,value in os.environ.items()
           if key in {'PATH','HOME','DOCKER_CONFIG','XDG_RUNTIME_DIR','SYSTEMROOT'}}
    result=call(['docker','--context','default','compose','--env-file',str(fixture),
        '--project-name','cash-capability-fixture','--profile','automation','--profile','authorized-cli',
        '-f','docker-compose.sentinel.yml','-f','docker-compose.sentinel-backup.yml',
        '-f','docker-compose.sentinel-install-progress.yml','-f','docker-compose.sentinel-automation.yml',
        'config','--format','json'],env=clean,check=False)
    assert result.returncode==0, result.stderr
    value=json.loads(result.stdout)
    selected={role:{mount['target']:mount for mount in value['services'][role]['volumes']}
              for role in ROLES}
    cash_sources, state_sources=set(),set()
    for role,mounts in selected.items():
        assert {STATE,CASH,AUTHORITY} <= set(mounts), role+' lacks the isolated evidence mount'
        assert mounts[STATE]['type']==mounts[CASH]['type']=='volume'
        assert mounts[AUTHORITY]['type']=='bind' and mounts[AUTHORITY].get('read_only') is True
        assert mounts[CASH].get('read_only',False) is (role!='sentinel-automation')
        assert mounts[STATE].get('read_only',False) is (role!='sentinel-authorized-cli')
        cash_sources.add(mounts[CASH]['source']); state_sources.add(mounts[STATE]['source'])
    assert len(cash_sources)==len(state_sources)==1 and cash_sources.isdisjoint(state_sources)
    return selected,authority


def exercise(image, selected, authority, prefix):
    volumes={STATE:prefix+'-state',CASH:prefix+'-cash'}
    containers=[]
    created=[]
    try:
        for name in volumes.values():
            assert docker('volume','inspect',name,check=False).returncode!=0
            docker('volume','create','--label',LABEL+'='+prefix,name)
            created.append(name)

        def run(role, mode, *, expected=None, change=None, remove_cash=False):
            mounts=deepcopy(selected[role])
            if change is not None:
                target,readonly=change; mounts[target]['read_only']=readonly
            if remove_cash:
                del mounts[CASH]
            name=prefix+'-'+str(len(containers))
            containers.append(name)
            command=['run','--rm','--name',name,'--label',LABEL+'='+prefix,
                '--read-only','--network','none','--cap-drop','ALL',
                '--security-opt','no-new-privileges:true','--cpus','0.5',
                '--memory','256m','--memory-swap','256m','--pids-limit','64',
                '--env','OPENBLAS_NUM_THREADS=1','--env','OMP_NUM_THREADS=1',
                '--env','MKL_NUM_THREADS=1','--env','NUMEXPR_NUM_THREADS=1']
            for target in (STATE,CASH,AUTHORITY):
                if target not in mounts:
                    continue
                source=str(authority) if target==AUTHORITY else volumes[target]
                spec=('type=bind' if target==AUTHORITY else 'type=volume')+',src='+source+',dst='+target
                if mounts[target].get('read_only',False):
                    spec+=',readonly'
                command+=['--mount',spec]
            command+=['--entrypoint','python',image,'-B','-c',PROBE,mode,
                      'cli' if role=='sentinel-authorized-cli' else 'observer']
            result=docker(*command,check=False)
            if expected is None:
                assert result.returncode==0 and 'CASH_MOUNT_CAPABILITY_PASS' in result.stdout, result.stderr
            else:
                assert result.returncode!=0 and expected in result.stderr, 'falsifier failed: '+result.stderr
            print(json.dumps(dict(role=role,mode=mode,falsifier=expected,result='PASS')),flush=True)

        # A read-only first consumer must inherit the image's fixed ownership.
        run('sentinel-panel','initialize')
        run('sentinel-automation','writer')
        for role in ('sentinel-panel','sentinel-verifier','sentinel-authorized-cli'):
            run(role,'reader')
        run('sentinel-automation','writer',change=(CASH,True),expected='PROOF_WRITE_REQUIRED')
        run('sentinel-automation','writer',remove_cash=True,expected='PROOF_WRITE_REQUIRED')
        run('sentinel-automation','writer',change=(STATE,False),expected='LEGACY_WRITE_ALLOWED')
        run('sentinel-automation','writer',change=(AUTHORITY,False),expected='AUTHORITY_WRITE_ALLOWED')
        run('sentinel-verifier','reader',change=(CASH,False),expected='PROOF_READER_WRITE_ALLOWED')
    finally:
        for name in containers:
            inspected=docker('inspect',name,check=False)
            if inspected.returncode==0:
                item=json.loads(inspected.stdout)[0]
                assert item['Config']['Labels'].get(LABEL)==prefix
                docker('rm','-f',name)
        for name in created:
            item=json.loads(docker('volume','inspect',name).stdout)[0]
            assert item['Labels'].get(LABEL)==prefix
            docker('volume','rm',name)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('image')
    parser.add_argument('--config-only',action='store_true')
    args=parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='sentinel-cash-capability-') as directory:
        folder=Path(directory).resolve()
        assert folder.parent==Path(tempfile.gettempdir()).resolve()
        selected,authority=graph(folder)
        if args.config_only:
            print(json.dumps(dict(status='COMPOSE_MOUNT_CONTRACT_PASS',roles=list(selected))))
            return 0
        from sentinel_local_delivery import memory
        memory.require_headroom(384*1024**2,memory.observe())
        exercise(args.image,selected,authority,'sentinel-cash-probe-'+uuid.uuid4().hex[:16])
    print('CASH_WAIT_VOLUME_CAPABILITIES_PASS')
    return 0


if __name__=='__main__':
    raise SystemExit(main())
