"""Carry one verified primary health cutover through the backed receipt chain."""
from datetime import datetime
from pathlib import Path
import re

from .model import read_json, require
from .qualification import sha256_file

SCHEMA = 'sentinel.primary-health-predecessor/1'
CUTOVER_SCHEMA = 'sentinel.primary-health-maintenance/1'
_DIGEST = re.compile('[a-f0-9]{64}')
_PHASES = ('preflight','drained','stopped','primary_replaced','verified')
_POSTGRES_KEYS = {'container','image','started','volume','source','command'}


def load(path, document):
    require(path.name=='primary-predecessor.json'
            and path.parent.name=='primary-health-cutover'
            and set(document)=={'schema','application_receipt_sha256','phase_sha256'}
            and set(document['phase_sha256'])==set(_PHASES)
            and _DIGEST.fullmatch(document['application_receipt_sha256'])
            and path.stat().st_uid == 0 and not path.stat().st_mode & 0o022
            and not path.parent.stat().st_mode & 0o022,
            'BACKED_PRIMARY_MAINTENANCE_ANCHOR_INVALID')
    phases = {}
    for phase in _PHASES:
        target = path.parent/(phase+'.json')
        require(not target.is_symlink() and target.is_file()
                and target.stat().st_uid == path.stat().st_uid
                and not target.stat().st_mode & 0o022
                and sha256_file(target)==document['phase_sha256'][phase],
                'BACKED_PRIMARY_MAINTENANCE_PHASE_CHANGED')
        phases[phase]=read_json(target)
        require(phases[phase].get('phase')==phase and phases[phase].get('schema')==CUTOVER_SCHEMA,
                'BACKED_PRIMARY_MAINTENANCE_PHASE_INVALID')
    first, final = phases['preflight'], phases['verified']
    require(all(row['application']==first['application']
                and row['application_image']==first['application_image'] for row in phases.values()),
            'BACKED_PRIMARY_MAINTENANCE_APPLICATION_CHANGED')
    recorded = [datetime.fromisoformat(phases[name]['recorded_at']) for name in _PHASES]
    require(all(value.utcoffset() is not None for value in recorded)
            and all(a<=b for a,b in zip(recorded,recorded[1:])),
            'BACKED_PRIMARY_MAINTENANCE_CLOCK_INVALID')
    require(first['app_ids']==final['app_ids']
            and first['parked_financial_sha256']==final['unchanged_parked_financial_sha256']
            and final['health']==first['required_health']
            and final['health']!=first['prior_health']
            and phases['primary_replaced']['postgres']==final['postgres']
            and phases['primary_replaced']['previous_container']==first['previous_postgres']['container']
            and _DIGEST.fullmatch(first['parked_financial_sha256']),
            'BACKED_PRIMARY_MAINTENANCE_PRESERVATION_CHANGED')
    overlay = path.parent/'postgres-health.yml'
    require(not overlay.is_symlink() and str(overlay)==final['durable_override'] and overlay.is_file(),
            'BACKED_PRIMARY_MAINTENANCE_OVERRIDE_MISSING')
    health=read_json(overlay)['services']['sentinel-postgres']['healthcheck']
    expected = dict(Test=health['test'],Interval=20_000_000_000,Timeout=5_000_000_000,
                    StartPeriod=30_000_000_000,StartInterval=5_000_000_000,Retries=5)
    require(health==dict(test=['CMD','/usr/lib/postgresql/16/bin/pg_isready','-U','sentinel','-h','127.0.0.1'],
                         timeout='5s',interval='20s',start_period='30s',start_interval='5s',retries=5)
            and final['health']==expected,
            'BACKED_PRIMARY_MAINTENANCE_HEALTH_CHANGED')
    return (path.parent.parent/'delivery'/'receipt.json',
            document['application_receipt_sha256'],first,final)


def apply(anchor, first, final):
    before, after = first['previous_postgres'],final['postgres']
    require(before==anchor['postgres'] and set(before)==set(after)==_POSTGRES_KEYS
            and first['system']==final['system']==anchor['system']
            and first['application']==anchor['git_commit']
            and first['application_image']==anchor['runtime_image']
            and all(before[k]==after[k] for k in _POSTGRES_KEYS-{'container','started'})
            and after['container']!=before['container']
            and _DIGEST.fullmatch(after['container'])
            and datetime.fromisoformat(before['started'])<datetime.fromisoformat(after['started'])
            and 'archive_mode=on' in after['command'],
            'BACKED_PRIMARY_MAINTENANCE_STORAGE_CHANGED')
    return dict(anchor,postgres=after,postgres_health=final['health'])
