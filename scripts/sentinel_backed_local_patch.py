"""Explicit owner-authorized backed PAPER application roll; no broker writes.

Reuse the qualified source-layer builder and the existing digest-linked drain /
application handoff. The historical archive-off command retains its own guards.
"""
from contextlib import contextmanager, ExitStack
from datetime import date
from decimal import Decimal, InvalidOperation
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from types import SimpleNamespace

from sentinel_local_delivery import builder, checks, cli, environment, evidence
from sentinel_local_delivery.coordinator import Delivery
from sentinel_local_delivery.host import Host, SERVICES, RUNTIME_KEYS
from sentinel_local_delivery.model import (ACCESS_PATH_SCHEMA, SCHEMA, DeliveryRefused,
    Journal, read_json, require, digest)
from sentinel_local_delivery.qualification import sha256_file
from sentinel_lock_ownership import owns_exclusive_flock

COMPOSE = ('docker-compose.sentinel.yml', 'docker-compose.sentinel-backup.yml',
           'docker-compose.sentinel-automation.yml')
IMAGE_SERVICES = (*SERVICES, 'sentinel', 'sentinel-authorized-cli')
_AUTOMATION_ENTRY = b'    entrypoint: ["python", "-m", "sentinel.automation_supervisor"]\n'
_AUTOMATION_SERVICE = re.compile(rb'(?m)^  sentinel-automation:\n(?:^(?:    [^\n]*|)\n)*')
_DISPATCHER_SERVICE = re.compile(rb'(?m)^  sentinel-alert-dispatcher:\n(?:^(?:    [^\n]*|)\n)*')
_DISPATCHER_NO_BROKER_KEYS = b'      ALPACA_API_KEY: ""\n      ALPACA_SECRET_KEY: ""\n'
_DISPATCHER_PREVIEW_POLICY = (
    b'      SENTINEL_PAPER_BUY_POLICY: ${SENTINEL_PAPER_BUY_POLICY:-}\n'
    b'      SENTINEL_PAPER_BUY_CAP_BPS: ${SENTINEL_PAPER_BUY_CAP_BPS:-}\n'
)
_AUTOMATION_CPU_CONTEXT = (
    b'    mem_limit: 2g\n'
    b'    cpus: 1.0\n'
    b'    cap_drop: ["ALL"]\n'
    b'    security_opt: ["no-new-privileges:true"]\n' + _AUTOMATION_ENTRY
)
_WORKER_READ_MOUNT = b'    volumes:\n      - sentinel_state:/var/lib/sentinel:ro\n'
_VERIFIER_PROBE = (
    b'    healthcheck:\n'
    b'      test: ["CMD", "python", "-m", "sentinel.panel.verification_service", "--health"]\n'
    b'      interval: 10s\n'
    b'      timeout: 5s\n'
    b'      retries: 2\n'
)
_VERIFIER_CONFIG_PREDECESSOR_SHA256 = 'fa94441022dc618ef598d3d1f08b117b3d8c609b77a4168967882f7274cb5dde'
_VERIFIER_CONFIG_CANDIDATE_SHA256 = '768bfbf7a4beb4ee37ccc21cc750aa9fec8945ef932ed15e55889b4d6e7e4029'
_LIVE_OBSERVER_COMPOSE_SHA256 = '2a432cce312c0e59cff9953da77a0b727a546bf0e47ddef9b4a91629fe952058'
_VERIFIER_THREADS_CANDIDATE_SHA256 = '9ba729db9934e033be7ecce2e5628f61bb1b5320d2a4a745ef99d4b9ccfa0328'
_NUMERIC_ROLES_CANDIDATE_SHA256 = 'a2c77bb085f05e4320c97715b9acffd7e8147ff0b51330745d427342bc4970f8'
_IDLE_PROBE_PREDECESSOR_SHA256 = 'b604f3fa21c8efb6395b90acbd484b938705653458f89a0e828dd5bd268e3be6'
_IDLE_PROBE_CANDIDATE_SHA256 = '6b4dd36ea366febff867a32720f87a14cde2235e7e0df5a3f4ebcf2c6e594933'
_PARKED_PROBE_CANDIDATE_SHA256 = '661d1756d17726f52d0be8c20a453fc4841ee42d28e26146fb63c5188f9c6ede'
_AUTOMATION_THREADS_ENV = (
    b'      OPENBLAS_NUM_THREADS: "1"\n'
    b'      OMP_NUM_THREADS: "1"\n'
    b'      MKL_NUM_THREADS: "1"\n'
    b'      NUMEXPR_NUM_THREADS: "1"\n'
)
_VERIFIER_THREADS_ENV = (
    b'      # Each warm/spawned verifier shares 0.5 CPU. Avoid per-process BLAS pools.\n'
    b'      OPENBLAS_NUM_THREADS: "1"\n'
    b'      OMP_NUM_THREADS: "1"\n'
    b'      MKL_NUM_THREADS: "1"\n'
    b'      NUMEXPR_NUM_THREADS: "1"\n'
)
_VERIFIER_CONFIG_FORWARDING = b'''      # Read-only continuity needs the worker's non-secret scheduling identity.
      # Keep broker credentials and authorized-worker capability out of here.
      SENTINEL_PAPER_DEBUG_WINDOW: ${SENTINEL_PAPER_DEBUG_WINDOW:-}
      SENTINEL_AUTOMATION_PUBLICATION_TIMING_POLICY: ${SENTINEL_AUTOMATION_PUBLICATION_TIMING_POLICY:-ALPACA_OPENFIGI_VALIDATED_CLOSED_SESSION_V2}
      SENTINEL_AUTOMATION_PUBLICATION_DELAY_SECONDS: ${SENTINEL_AUTOMATION_PUBLICATION_DELAY_SECONDS:-900}
      SENTINEL_AUTOMATION_EXECUTION_DELAY_SECONDS: ${SENTINEL_AUTOMATION_EXECUTION_DELAY_SECONDS:-60}
      SENTINEL_AUTOMATION_LEASE_SECONDS: ${SENTINEL_AUTOMATION_LEASE_SECONDS:-12}
      SENTINEL_AUTOMATION_HEARTBEAT_SECONDS: ${SENTINEL_AUTOMATION_HEARTBEAT_SECONDS:-3}
      SENTINEL_AUTOMATION_CALLBACK_DEADLINE_SECONDS: ${SENTINEL_AUTOMATION_CALLBACK_DEADLINE_SECONDS:-900}
      SENTINEL_AUTOMATION_CONTROL_POLL_SECONDS: ${SENTINEL_AUTOMATION_CONTROL_POLL_SECONDS:-3}
      SENTINEL_AUTOMATION_RETRY_BASE_SECONDS: ${SENTINEL_AUTOMATION_RETRY_BASE_SECONDS:-5}
      SENTINEL_AUTOMATION_RETRY_MAX_SECONDS: ${SENTINEL_AUTOMATION_RETRY_MAX_SECONDS:-900}
      SENTINEL_AUTOMATION_REFRESH_MAX_ATTEMPTS: ${SENTINEL_AUTOMATION_REFRESH_MAX_ATTEMPTS:-8}
      SENTINEL_AUTOMATION_PREFLIGHT_RECOVER_MAX_ATTEMPTS: ${SENTINEL_AUTOMATION_PREFLIGHT_RECOVER_MAX_ATTEMPTS:-8}
      SENTINEL_AUTOMATION_PREPARE_MAX_ATTEMPTS: ${SENTINEL_AUTOMATION_PREPARE_MAX_ATTEMPTS:-8}
      SENTINEL_AUTOMATION_EXECUTE_MAX_ATTEMPTS: ${SENTINEL_AUTOMATION_EXECUTE_MAX_ATTEMPTS:-8}
      SENTINEL_AUTOMATION_RECOVER_MAX_ATTEMPTS: ${SENTINEL_AUTOMATION_RECOVER_MAX_ATTEMPTS:-8}
      SENTINEL_AUTOMATION_ALERT_CLAIM_SECONDS: ${SENTINEL_AUTOMATION_ALERT_CLAIM_SECONDS:-60}
      SENTINEL_AUTOMATION_ALERT_MAX_ATTEMPTS: ${SENTINEL_AUTOMATION_ALERT_MAX_ATTEMPTS:-8}
'''
_VERIFIER_CONFIG_BEFORE = b'      SENTINEL_PAPER_BUY_CAP_BPS: ${SENTINEL_PAPER_BUY_CAP_BPS:-}\n'
_VERIFIER_CONFIG_AFTER = b'      SENTINEL_REVIEWED_DEPLOYMENT_MODE: ${SENTINEL_REVIEWED_DEPLOYMENT_MODE:-}\n'
_VERIFIER_CONFIG_ANCHOR = _VERIFIER_CONFIG_BEFORE + _VERIFIER_CONFIG_AFTER
_VERIFIER_SERVICE = re.compile(rb'(?m)^  sentinel-verifier:\n(?:^(?:    [^\n]*|)\n)*')
_CANONICAL_PROGRAM_FILES = ('scripts/sentinel_local_delivery/checks.py',
    'scripts/sentinel_local_delivery/evidence.py')
_REVIEWED_CANONICAL_PROGRAMS = (
    ('8186821a440ab620b7da37ba43196174a69aeff9594a13d0026b641df548847e',
     'b1b600232d364a3b7072419834d85cc7519db2e154512c60e19e98d4ff49285d'),
    ('4c74570ef82d1c5022d9d947ae9f4179139cfa857c16abc6ab260cdfdf4c38d5',
     'c56aefa4c013c0bdd81bd7cfafc97d694a894616581962c34e1abd498533c840'),
)
_REVIEWED_CANONICAL_COORDINATOR = '435a4e5e65d38a0920fbbfd2d58316494b76a1f6340ae0545a22672d253940e6'
# Complete qualified Sentinel file maps bind transitive runtime readers as
# well as the origin and daily foreign-lineage checks.
_REVIEWED_CANONICAL_RUNTIME_MAPS = {
    '3b57b1fc09f7404a1a0cdc94cc429ada8c0aff641437ffb4de3798939178c5a0',  # 42d775b
    'd1c279f5a1d7b0edb7592541ba10499039b4b236aaf9c2e3be35fc3b832883a8',  # 3f7a8eb
    '3d06bd4ba2e833e90299774cc08442c07d14da37f33df93d23e9e877b017563e',  # Routed successor
}


def _without_issuer_evidence(state):
    return {key:value for key,value in state.items() if key!='issuer_evidence'}


def _allowed_compose_change(name, previous, candidate):
    """Admit the documented byte-for-byte automation Compose changes."""
    if name != 'docker-compose.sentinel-automation.yml':
        return False
    if (hashlib.sha256(previous).hexdigest() == '661d1756d17726f52d0be8c20a453fc4841ee42d28e26146fb63c5188f9c6ede'
            and hashlib.sha256(candidate).hexdigest() == 'a4b134cfe98d7317fce2179ef6251514aaa12a98da4699653dc59066dbe40b40'):
        return True
    if (hashlib.sha256(previous).hexdigest() == _IDLE_PROBE_CANDIDATE_SHA256
            and hashlib.sha256(candidate).hexdigest() == _PARKED_PROBE_CANDIDATE_SHA256):
        return True
    if (hashlib.sha256(previous).hexdigest() == _IDLE_PROBE_PREDECESSOR_SHA256
            and hashlib.sha256(candidate).hexdigest() == _IDLE_PROBE_CANDIDATE_SHA256):
        return True
    if (hashlib.sha256(candidate).hexdigest() == _NUMERIC_ROLES_CANDIDATE_SHA256
            and hashlib.sha256(previous).hexdigest() in {
                _LIVE_OBSERVER_COMPOSE_SHA256, _VERIFIER_THREADS_CANDIDATE_SHA256}):
        workers = list(_AUTOMATION_SERVICE.finditer(candidate))
        if len(workers) == 1 and workers[0].group().count(_AUTOMATION_THREADS_ENV) == 1:
            worker = workers[0]
            prior = candidate[:worker.start()] + worker.group().replace(
                _AUTOMATION_THREADS_ENV, b'', 1) + candidate[worker.end():]
            if prior == previous or _allowed_compose_change(name, previous, prior):
                return True
    # One verifier-only numeric pool limit edge; historical bytes stay pinned.
    if (hashlib.sha256(previous).hexdigest() == _LIVE_OBSERVER_COMPOSE_SHA256
            and hashlib.sha256(candidate).hexdigest() == _VERIFIER_THREADS_CANDIDATE_SHA256):
        verifiers = list(_VERIFIER_SERVICE.finditer(candidate))
        if (len(verifiers) == 1 and verifiers[0].group().count(_VERIFIER_THREADS_ENV) == 1
                and candidate.replace(_VERIFIER_THREADS_ENV, b'', 1) == previous):
            return True
    # Exact LIVE observer file wiring and matching non-secret alert settings.
    if (hashlib.sha256(previous).hexdigest() == _VERIFIER_CONFIG_CANDIDATE_SHA256
            and hashlib.sha256(candidate).hexdigest() == _LIVE_OBSERVER_COMPOSE_SHA256):
        return True
    # Only the reviewed 420a predecessor may gain this verifier-only public
    # configuration block. The complete before/after bytes remain pinned.
    if (hashlib.sha256(previous).hexdigest() == _VERIFIER_CONFIG_PREDECESSOR_SHA256
            and hashlib.sha256(candidate).hexdigest() == _VERIFIER_CONFIG_CANDIDATE_SHA256):
        verifiers = list(_VERIFIER_SERVICE.finditer(previous))
        if len(verifiers) == 1 and verifiers[0].group().count(_VERIFIER_CONFIG_ANCHOR) == 1:
            verifier = verifiers[0]
            updated = verifier.group().replace(
                _VERIFIER_CONFIG_ANCHOR,
                _VERIFIER_CONFIG_BEFORE + _VERIFIER_CONFIG_FORWARDING
                + _VERIFIER_CONFIG_AFTER, 1)
            if previous[:verifier.start()] + updated + previous[verifier.end():] == candidate:
                return True
    dispatchers = list(_DISPATCHER_SERVICE.finditer(previous))
    if len(dispatchers) == 1:
        dispatcher = dispatchers[0]
        if dispatcher.group().count(_DISPATCHER_NO_BROKER_KEYS) == 1:
            updated = dispatcher.group().replace(
                _DISPATCHER_NO_BROKER_KEYS,
                _DISPATCHER_NO_BROKER_KEYS + _DISPATCHER_PREVIEW_POLICY, 1)
            if previous[:dispatcher.start()] + updated + previous[dispatcher.end():] == candidate:
                return True
    services = list(_AUTOMATION_SERVICE.finditer(previous))
    if len(services) == 1:
        worker = services[0]
        worker_bytes = worker.group()
        if worker_bytes.count(_AUTOMATION_CPU_CONTEXT) == 1:
            approved = _AUTOMATION_CPU_CONTEXT.replace(b'cpus: 1.0', b'cpus: 2.0', 1)
            updated_worker = worker_bytes.replace(_AUTOMATION_CPU_CONTEXT, approved, 1)
            if previous[:worker.start()] + updated_worker + previous[worker.end():] == candidate:
                return True
    previous_probe = _VERIFIER_PROBE + b'      start_period: 20s\n'
    next_probe = _VERIFIER_PROBE + b'      start_period: 120s\n'
    if (previous.count(_VERIFIER_PROBE) == 1 and previous_probe in previous
            and previous.replace(previous_probe, next_probe, 1) == candidate):
        return True
    return (previous.count(_AUTOMATION_ENTRY)==candidate.count(_AUTOMATION_ENTRY)==1
        and candidate.count(_AUTOMATION_ENTRY+_WORKER_READ_MOUNT)==1
        and candidate.replace(_AUTOMATION_ENTRY+_WORKER_READ_MOUNT,_AUTOMATION_ENTRY,1)==previous)


def immutable_image_overlay(folder, image):
    require(re.fullmatch(r'sha256:[0-9a-f]{64}', image), 'BACKED_OVERLAY_IMAGE_INVALID')
    path = folder/('application-images-'+image.removeprefix('sha256:')+'.json')
    raw = (json.dumps({'services': {name: {'image': image, 'pull_policy': 'never'}
        for name in IMAGE_SERVICES}}, sort_keys=True, separators=(',', ':'))+'\n').encode()
    require(not path.is_symlink(), 'BACKED_IMAGE_OVERLAY_UNSAFE')
    if not path.exists():
        with path.open('xb') as stream:
            os.chmod(path, 0o600)
            stream.write(raw); stream.flush(); os.fsync(stream.fileno())
    require(path.read_bytes()==raw, 'BACKED_IMAGE_OVERLAY_CHANGED')
    return path


def postgres_facts(item):
    mounts = [m for m in item['Mounts'] if m['Destination']=='/var/lib/postgresql/data']
    require(item['State']['Running'] and len(mounts)==1
        and mounts[0]['Type']=='volume' and mounts[0]['Name']=='sentinel_sentinel_pgdata',
        'BACKED_POSTGRES_VOLUME_CHANGED')
    require('archive_mode=on' in item['Config']['Cmd'], 'BACKED_ARCHIVE_OFF_REFUSED')
    return dict(container=item['Id'], image=item['Image'], started=item['State']['StartedAt'],
        volume=mounts[0]['Name'], source=mounts[0]['Source'], command=item['Config']['Cmd'])


def require_same_postgres_storage(before, after):
    """An observed process restart cannot replace the database or its backing."""
    keys={'container','image','started','volume','source','command'}
    require(set(before)==set(after)==keys
        and all(before[k]==after[k] for k in keys-{'started'}),
        'BACKED_POSTGRES_STORAGE_CHANGED')
    if before['started'] != after['started']:
        from datetime import datetime, timezone, timedelta
        old, new = (datetime.fromisoformat(value.replace('Z','+00:00'))
                    for value in (before['started'],after['started']))
        require(old.utcoffset() is not None and new.utcoffset() is not None
            and old<new<=datetime.now(timezone.utc)+timedelta(seconds=5),
            'BACKED_POSTGRES_RESTART_TIME_INVALID')


def _require_access_path_completion(journal, record):
    if journal.request.get('schema') == ACCESS_PATH_SCHEMA:
        from sentinel_local_delivery.access_path_qualification import require_qualification
        require_qualification(journal.request,journal.subject,record['artifacts'])


def predecessor_witness(path, *, inspect_image=None, trail=(), allow_started=False):
    """Consume completed receipts without asserting another activation."""
    from sentinel_local_delivery import primary_maintenance

    seen = set(trail)
    links = []
    expected_sha256 = None
    while True:
        path = Path(path)
        require(path.is_absolute() and '..' not in path.parts
            and not any(item.is_symlink() for item in (path,*path.parents)),
            'BACKED_PREDECESSOR_PATH_UNSAFE')
        selected = path.resolve()
        require(selected not in seen, 'BACKED_PREDECESSOR_CHAIN_INVALID')
        seen.add(selected)
        actual_sha256 = sha256_file(path)
        if links:
            require(actual_sha256==expected_sha256, 'BACKED_PREDECESSOR_ANCHOR_CHANGED')
        record = read_json(selected)
        if record.get('schema')==primary_maintenance.SCHEMA:
            path,expected_sha256,first,final=primary_maintenance.load(selected,record)
            links.append((None,(first,final),False))
            allow_started=False
            continue
        if record.get('schema')=='sentinel.activation-receipt/1':
            anchor = _activation_witness(selected, record, inspect_image)
            break
        unfinished=record.get('stage')=='APPLICATIONS_STARTED'
        require(selected.name=='receipt.json' and (record.get('stage')=='VERIFIED'
            or (allow_started and unfinished)), 'BACKED_VERIFIED_PREDECESSOR_REQUIRED')
        journal = Journal(selected.parent)
        require(journal.read()==record, 'BACKED_PREDECESSOR_JOURNAL_CHANGED')
        _require_access_path_completion(journal,record)
        request = journal.request
        if unfinished:
            require(record['artifacts'].get('successor_proof_sha256')
                ==digest(record['artifacts']['canonical_proof']), 'BACKED_STARTED_CANONICAL_PROOF_CHANGED')
        built = builder.operation_build(selected.parent)
        candidate = request['candidate']
        require(built.get('schema')==builder.BUILD_SCHEMA
            and built.get('commit')==candidate['commit'] and built.get('image')==candidate['image']
            and built.get('source_identity')==candidate['source_identity']
            and built.get('source')==request['source'] and built.get('deployment')==request['deployment']
            and built.get('foundation')==request['predecessor'], 'BACKED_PREDECESSOR_BUILD_CHANGED')
        qualification = built['qualification']
        require(qualification['report_path']==request['qualification']['report_path']
            and qualification['report_sha256']==request['qualification']['report_sha256']
            and sha256_file(qualification['report_path'])==qualification['report_sha256'],
            'BACKED_PREDECESSOR_QUALIFICATION_CHANGED')
        report = read_json(qualification['report_path'])
        require(report.get('commit')==candidate['commit'] and report.get('final') is True
            and report.get('source_files_unchanged') is True
            and report.get('source_files')==request['qualification']['source_files'],
            'BACKED_PREDECESSOR_QUALIFICATION_SUBJECT_CHANGED')
        links.append((request, record['artifacts'], unfinished))
        prior = built['predecessor_receipt']
        path, expected_sha256 = prior['path'], prior['sha256']
        allow_started = prior.get('allow_started') is True

    roots = dict.fromkeys(anchor['roots'])
    for request, artifacts, unfinished in reversed(links):
        if request is None:
            anchor=primary_maintenance.apply(anchor,*artifacts)
        else:
            health=anchor.get('postgres_health')
            anchor = _extend_predecessor(anchor, roots, request, artifacts, unfinished)
            if health is not None:
                anchor['postgres_health']=health
    anchor['roots'] = tuple(roots)
    return anchor


def _activation_witness(selected, record, inspect_image):
    require(selected.name=='activation-receipt.json'
        and record.get('operational_ready') is True
        and record.get('activation_mode')=='dual' and record.get('completed_at'),
        'BACKED_ACTIVE_PREDECESSOR_REQUIRED')
    root = selected.parents[5]
    require((root/'.git').exists(), 'BACKED_PREDECESSOR_ROOT_INVALID')
    image=record['runtime_image']
    if inspect_image is not None:
        inspected=inspect_image(image)
        require(inspected['Config']['Labels']['org.opencontainers.image.revision']==record['git_commit'],
            'BACKED_PREDECESSOR_RUNTIME_CHANGED')
        image=inspected['Id']
    return dict(git_commit=record['git_commit'],runtime_image=image,
        control_generation=record['control_generation'],certificate_sha256=record['certificate_sha256'],
        roots=(root,),postgres=None,system=None,foundation_reference=record['runtime_image'])


def _extend_predecessor(anchor, roots, request, artifacts, unfinished):
    foundation = request['predecessor']
    require(foundation['commit']==anchor['git_commit']
        and foundation['image']==anchor['runtime_image'], 'BACKED_PREDECESSOR_FOUNDATION_CHANGED')
    pg, preserved = artifacts['postgres'],artifacts['preserved']
    require(pg==foundation['postgres'] and preserved['system']==foundation['system']
        and 'archive_mode=on' in pg['command']
        and (anchor['postgres'] is None or preserved['system']==anchor['system']),
        'BACKED_PREDECESSOR_PRESERVATION_CHANGED')
    if anchor['postgres'] is not None and pg!=anchor['postgres']:
        require_same_postgres_storage(anchor['postgres'],pg)
    root=Path(request['source']).resolve()
    require((root/'.git').exists(), 'BACKED_PREDECESSOR_ROOT_INVALID')
    roots[root] = None
    observed=artifacts.get('verified_postgres',pg)
    if observed!=pg:
        require_same_postgres_storage(pg,observed)
    lineage={}
    if request.get('handoff_mode')=='BLOCKED_UNSENT':
        proof=artifacts['canonical_proof']
        kind=checks.blocked_unsent_kind(preserved['cycle'])
        require(artifacts.get('operational_ready') is False
            and artifacts.get('successor_proof_sha256')==digest(proof)
            and proof.get('operational_ready') is False and proof.get('plan') is None
            and isinstance(proof.get('recovery_predecessors'),dict)
            and kind is not None and proof.get('recovery_kind',checks.PUBLICATION_CHANGED_KIND)==kind
            and proof.get('cycle_id')==preserved['cycle']['cycle_id'],
            'BACKED_REPAIR_RECEIPT_MALFORMED')
        lineage=dict(repair_predecessor=dict(generation=preserved['control']['generation'],
            cycle_id=proof['cycle_id'],fingerprints=proof['recovery_predecessors'],
            kind=kind,
            binding={key:preserved['control'][key] for key in (
                'deployment_id','broker','broker_account_id','takeover_epoch','certificate_sha256',
                'rollout_mode','rollout_version','config_sha256')},
            decision=preserved['cycle']['decision_session'],effective=preserved['cycle']['effective_session']))
    candidate = request['candidate']
    return dict(anchor,git_commit=candidate['commit'],runtime_image=candidate['image'],
        control_generation=preserved.get('control',{}).get('generation',anchor['control_generation']),
        postgres=observed,system=preserved['system'],
        foundation_reference='sentinel-local-paper:'+candidate['commit'][:8],unfinished=unfinished,
        preserved=preserved,native_positions=artifacts['native_positions'],
        notification_history=artifacts['notification_history'],**lineage)


class BackedHost(Host):
    supports_verification_recovery = True
    supports_post_trade_verification_recovery = True
    supports_dashboard_ack_progress = True
    supports_post_trade = True
    supports_blocked_unsent = True
    supports_post_trade_successor = True
    supports_post_trade_reactivated = True
    supports_post_schema_access_path = True

    def preflight_environment(self, values):
        environment.install(self, values)

    def _paper_buy_policy_allowed(self, values):
        return (super()._paper_buy_policy_allowed(values)
                or (values.get('SENTINEL_LOCAL_PAPER_BACKUP_POLICY') == 'REQUIRED_V1'
                    and values.get('SENTINEL_PAPER_BUY_POLICY') in self.literal.PAPER_MARKET_BUY_POLICIES
                    and not values.get('SENTINEL_PAPER_BUY_CAP_BPS')))

    def __init__(self, request, operation_dir, *, predecessor_receipt=None, allow_started=False):
        super().__init__(request,operation_dir)
        present = any((self.operation_dir/name).exists() or (self.operation_dir/name).is_symlink()
            for name in ('build.json','build-reference.json'))
        built = builder.operation_build(self.operation_dir) if present else None
        self.predecessor_receipt = Path(predecessor_receipt or built['predecessor_receipt']['path'])
        self.allow_started_predecessor=(allow_started or (built is not None
            and built['predecessor_receipt'].get('allow_started') is True))
        witness=predecessor_witness(self.predecessor_receipt,
            inspect_image=lambda ref:builder._inspect(self,ref),allow_started=self.allow_started_predecessor)
        self.predecessor_roots=witness['roots']
        self.predecessor_root=self.predecessor_roots[0]

    def load_values(self):
        values = super().load_values()
        require(values.get('SENTINEL_LOCAL_PAPER_BACKUP_POLICY')=='REQUIRED_V1', 'BACKED_POLICY_REQUIRED')
        reference=values['SENTINEL_RUNTIME_IMAGE_REF']
        require(re.fullmatch(r'(?:[^\s]+@)?sha256:[0-9a-f]{64}',reference), 'BACKED_IMMUTABLE_IMAGE_REQUIRED')
        expected=values['SENTINEL_RUNTIME_IMAGE_DIGEST']
        require(isinstance(expected,str) and re.fullmatch(r'sha256:[0-9a-f]{64}',expected)
            and expected==values['SENTINEL_TEST_IMAGE_DIGEST'], 'BACKED_RUNTIME_FACTS_DIFFER')
        if reference.startswith('sha256:'):
            require(reference==expected,'BACKED_RUNTIME_FACTS_DIFFER')
        resolved=getattr(self,'_immutable_runtime_ids',{})
        if reference in resolved:
            actual=resolved[reference]
        else:
            metadata=builder._inspect(self,reference)
            actual=metadata['Id']
            require(isinstance(actual,str) and re.fullmatch(r'sha256:[0-9a-f]{64}',actual)
                and (actual==reference if reference.startswith('sha256:') else
                     isinstance(metadata.get('RepoDigests'),list) and reference in metadata['RepoDigests']),
                'BACKED_IMMUTABLE_IMAGE_RESOLUTION_CHANGED')
            require(actual==expected,'BACKED_RUNTIME_FACTS_DIFFER')
            self._immutable_runtime_ids={**resolved,reference:actual}
        require(actual==values['SENTINEL_RUNTIME_IMAGE_DIGEST']==values['SENTINEL_TEST_IMAGE_DIGEST'],
            'BACKED_RUNTIME_FACTS_DIFFER')
        # Resolve an immutable RepoDigest into its actual local image identity.
        # This field selects the same bytes; no certificate supplies the value.
        values.update(SENTINEL_RUNTIME_IMAGE_REF=actual,SENTINEL_LOCAL_PAPER_IMAGE=actual)
        return values

    def install_values(self, previous, candidate):
        """Canonical ACTIVE roots do not own archive-off installer metadata."""
        metadata = self.deployment/'local-delivery.json'
        if metadata.exists() or metadata.is_symlink():
            require(isinstance(read_json(metadata),dict), 'BACKED_ARCHIVE_METADATA_MALFORMED')
            return super().install_values(previous,candidate)
        require(getattr(self,'_values_install_owned',False) is True, 'BACKED_INSTALL_OWNER_REQUIRED')
        require((self.deployment/'.git').exists() and not (self.deployment/'.git').is_symlink(),
            'BACKED_CANONICAL_DEPLOYMENT_REQUIRED')
        require(not (self.deployment/'.env').is_symlink(), 'BACKED_ENVIRONMENT_PATH_UNSAFE')
        built=builder.operation_build(self.operation_dir)
        anchor=built['predecessor_receipt']
        require(Path(anchor['path'])==self.predecessor_receipt
            and sha256_file(self.predecessor_receipt)==anchor['sha256'], 'BACKED_PREDECESSOR_ANCHOR_CHANGED')
        require(Journal(self.operation_dir).request==self.request
            and built['foundation']==self.request['predecessor']
            and built['commit']==self.request['candidate']['commit']
            and built['image']==self.request['candidate']['image']
            and built['source_identity']==self.request['candidate']['source_identity']
            and Path(built['source']).resolve()==self.source
            and Path(built['deployment']).resolve()==self.deployment,
            'BACKED_INSTALL_BUILD_CHANGED')
        witness=predecessor_witness(self.predecessor_receipt,
            inspect_image=lambda ref:builder._inspect(self,ref),
            allow_started=self.allow_started_predecessor)
        require(witness['git_commit']==self.request['predecessor']['commit']
            and witness['runtime_image']==self.request['predecessor']['image'],
            'BACKED_INSTALL_ACTIVE_ANCHOR_CHANGED')
        require(candidate==self.candidate_values(previous)
            and all(previous.get(k)==candidate.get(k) for k in set(previous)|set(candidate)
                    if k not in RUNTIME_KEYS), 'NON_RUNTIME_CONFIGURATION_CHANGED')
        # The preceding failed host may already have atomically selected these
        # exact bytes before discovering that archive-only metadata was absent.
        if previous==candidate:
            environment.install(self,previous)
            return
        raw=''.join(k+'='+json.dumps(v,ensure_ascii=False)+'\n' for k,v in sorted(candidate.items()))
        require(self.literal.parse_bytes(raw.encode())==candidate, 'LITERAL_ENV_ROUNDTRIP_FAILED')
        environment.install(self,previous,raw.encode())

    def compose_paths(self, values):
        require(values['SENTINEL_GIT_COMMIT'] in {
            self.request['predecessor']['commit'],self.request['candidate']['commit']},
            'BACKED_COMPOSE_RUNTIME_OUTSIDE_REQUEST')
        role = ('candidate' if values['SENTINEL_GIT_COMMIT']==self.request['candidate']['commit']
                else 'predecessor')
        image = self.request[role]['image']
        require(values['SENTINEL_RUNTIME_IMAGE_DIGEST']==image
            and values['SENTINEL_LOCAL_PAPER_IMAGE']==image, 'BACKED_IMAGE_SELECTOR_CHANGED')
        overlay = immutable_image_overlay(self.operation_dir, image)
        return (*tuple(self.source/name for name in COMPOSE), overlay)

    def verify_compose(self, role):
        require(role in {'predecessor','candidate'},'BACKED_COMPOSE_ROLE_INVALID')
        for name in COMPOSE:
            original=self.git_bytes('show',self.request['predecessor']['commit']+':'+name)
            candidate=(self.source/name).read_bytes()
            if candidate!=original:
                require(_allowed_compose_change(name,original,candidate)
                    and name in self.request['allowed_delta']
                    and sha256_file(self.source/name)==self.request['qualification']['source_files'][name],
                    'BACKED_COMPOSITION_CHANGE_REFUSED')
            expected=original if role=='predecessor' else candidate
            colocated_addition=(role=='predecessor' and candidate!=original
                and self.source.resolve()==self.deployment.resolve())
            accepted=(original,candidate) if colocated_addition else (expected,)
            require((self.deployment/name).read_bytes() in accepted,'BACKED_COMPOSITION_CHANGE_REFUSED')

    def install_compose(self):
        # Resume accepts only the exact predecessor or qualified candidate file.
        for name in COMPOSE:
            original=self.git_bytes('show',self.request['predecessor']['commit']+':'+name)
            candidate=(self.source/name).read_bytes()
            target=self.deployment/name
            require(not target.is_symlink() and target.read_bytes() in (original,candidate),
                'BACKED_COMPOSITION_CHANGE_REFUSED')
            if candidate==original:
                continue
            require(_allowed_compose_change(name,original,candidate)
                and name in self.request['allowed_delta']
                and sha256_file(self.source/name)==self.request['qualification']['source_files'][name],
                'BACKED_COMPOSITION_CHANGE_REFUSED')
            fd,temporary=tempfile.mkstemp(prefix='.compose-delivery-',dir=self.deployment)
            try:
                with os.fdopen(fd,'wb') as stream:
                    stream.write(candidate);stream.flush();os.fsync(stream.fileno())
                os.replace(temporary,target)
            finally:
                Path(temporary).unlink(missing_ok=True)
        directory=os.open(self.deployment,os.O_RDONLY)
        try:os.fsync(directory)
        finally:os.close(directory)
        self.verify_compose('candidate')

    def postgres(self):
        actual=postgres_facts(self.container('sentinel-postgres'))
        require(actual==self.request['predecessor']['postgres'], 'BACKED_POSTGRES_IDENTITY_CHANGED')
        return actual

    def postgres_after_restart(self, expected):
        require(expected==self.request['predecessor']['postgres'], 'BACKED_POSTGRES_WITNESS_CHANGED')
        actual=postgres_facts(self.container('sentinel-postgres'))
        require_same_postgres_storage(expected,actual)
        return actual

    def repair_core_exposure(self, state):
        """Read one scalar from the exact already-verified current record."""
        require(self.request.get('handoff_mode')=='BLOCKED_UNSENT',
            'BLOCKED_UNSENT_EXPOSURE_SCOPE_REQUIRED')
        receipt=Journal(self.operation_dir).read()
        proof=receipt['artifacts']['canonical_proof']
        book=proof.get('book') or {}
        decision=state['cycle']['decision_session']
        require(receipt['stage']=='APPLICATIONS_STARTED'
            and receipt['artifacts'].get('successor_proof_sha256')==digest(proof)
            and evidence.same_preserved_state(state, receipt['artifacts']['preserved'])
            and isinstance(decision,str) and date.fromisoformat(decision).isoformat()==decision
            and book.get('session')==decision
            and book.get('state_sha256')==proof.get('book_state_sha256')
            and all(isinstance(book.get(key),str) and re.fullmatch('[0-9a-f]{64}',book[key])
                for key in ('record_sha256','state_sha256')),
            'BLOCKED_UNSENT_EXPOSURE_PROOF_CHANGED')
        observation=self.load_values().get('SENTINEL_SHADOW_OBSERVATION_ID','primary')
        require(isinstance(observation,str) and re.fullmatch('[A-Za-z0-9_.-]+',observation),
            'BLOCKED_UNSENT_EXPOSURE_OBSERVATION_INVALID')
        rows=self.sql("SELECT json_agg(x) FROM (SELECT session::text AS session,"
            "state->>'record_sha256' AS record_sha256,state->>'state_sha256' AS state_sha256,"
            "state->'state'->'last_decision'->>'session' AS decision_session,"
            "CASE WHEN length(state->'state'->'last_decision'->>'target_core_exposure')<=128 "
            "THEN state->'state'->'last_decision'->>'target_core_exposure' END AS core_exposure "
            "FROM sentinel_processed_sessions WHERE cursor_name LIKE 'shadow-observation:v1:"
            +observation+":%' AND session='"+decision+"' AND state->>'record_sha256'='"
            +book['record_sha256']+"' AND state->>'state_sha256'='"+book['state_sha256']+"' LIMIT 2) x")
        require(isinstance(rows,list) and len(rows)==1,'BLOCKED_UNSENT_EXPOSURE_RECORD_AMBIGUOUS')
        row=rows[0]
        require(row.get('session')==row.get('decision_session')==decision
            and all(row.get(key)==book[key] for key in ('record_sha256','state_sha256'))
            and isinstance(row.get('core_exposure'),str),
            'BLOCKED_UNSENT_EXPOSURE_RECORD_CHANGED')
        try:
            value=Decimal(row['core_exposure'])
        except (InvalidOperation,TypeError,KeyError) as exc:
            raise DeliveryRefused('BLOCKED_UNSENT_EXPOSURE_INVALID') from exc
        require(value.is_finite() and 0<=value<=1,'BLOCKED_UNSENT_EXPOSURE_INVALID')
        return str(value)

    def predecessor_canonical_proof(self, state):
        """Reuse an unchanged predecessor fact, never a candidate startup fact."""
        built=builder.operation_build(self.operation_dir)
        anchor=built['predecessor_receipt']
        require(str(self.predecessor_receipt)==anchor['path']
            and sha256_file(self.predecessor_receipt)==anchor['sha256'],
            'BACKED_PREDECESSOR_ANCHOR_CHANGED')
        if self.predecessor_receipt.name!='receipt.json':
            return None
        prior=Journal(self.predecessor_receipt.parent)
        record=prior.read()
        require(record['stage'] in ('VERIFIED','APPLICATIONS_STARTED'),
            'BACKED_PREDECESSOR_PROOF_STAGE_CHANGED')
        _require_access_path_completion(prior,record)
        selected=prior.request['candidate'];old=self.request['predecessor']
        require(selected['commit']==old['commit'] and selected['image']==old['image'],
            'BACKED_PREDECESSOR_PROOF_RUNTIME_CHANGED')
        artifacts=record['artifacts']
        preserved=artifacts['preserved']
        comparison=state
        if 'execution_recovery_evidence' in state and 'execution_recovery_evidence' not in preserved:
            # The new operation preserves recovery evidence outside the old receipt's scope.
            return None
        if 'issuer_evidence' not in preserved:
            issuer=state.get('issuer_evidence')
            if not (isinstance(issuer,dict) and set(issuer)=={'count','md5'}
                    and type(issuer['count']) is int and issuer['count']==0
                    and issuer['md5']==checks.EMPTY_ISSUER_EVIDENCE_MD5):
                return None
            # A predecessor cannot attest rows which its snapshot did not name.
            # Only their proven absence adds no old-image canonical fact.
            comparison=_without_issuer_evidence(state)
        elif not evidence.valid_cursor_evidence(preserved['issuer_evidence']):
            return None
        if preserved!=comparison and not self._issuer_only_change(prior.request,record,state):
            return None
        proof=artifacts['canonical_proof']
        require(isinstance(proof,dict) and proof and
            artifacts.get('successor_proof_sha256')==digest(proof),
            'BACKED_PREDECESSOR_CANONICAL_PROOF_CHANGED')
        return proof

    def _issuer_only_change(self, prior_request, record, current):
        mode=self.request.get('handoff_mode')
        if (record['stage']!='VERIFIED' or mode not in {'PRE_OPEN','POST_TRADE'}
                or prior_request.get('handoff_mode')!=mode
                or prior_request.get('schema')!=SCHEMA or self.request.get('schema')!=SCHEMA):
            return False
        files=prior_request['qualification']['source_files']
        runtime_files={name:sha for name,sha in files.items() if name.startswith('sentinel/')}
        if (digest(runtime_files) not in _REVIEWED_CANONICAL_RUNTIME_MAPS
                or tuple(files.get(name) for name in _CANONICAL_PROGRAM_FILES) not in _REVIEWED_CANONICAL_PROGRAMS
                or files.get('scripts/sentinel_local_delivery/coordinator.py')!=_REVIEWED_CANONICAL_COORDINATOR):
            return False
        artifacts=record['artifacts']
        proof=artifacts.get('canonical_proof')
        preserved=artifacts['preserved']
        issuer=current.get('issuer_evidence')
        if not (isinstance(proof,dict) and proof.get('transaction_read_only') is True
                and proof.get('plan')==current['plan']['plan_id']
                and (isinstance(proof.get('settled_native_positions'),dict) if mode=='POST_TRADE'
                    else 'settled_native_positions' not in proof)
                and evidence.valid_cursor_evidence(preserved.get('issuer_evidence'))
                and evidence.valid_cursor_evidence(issuer)
                and _without_issuer_evidence(preserved)==_without_issuer_evidence(current)):
            return False
        observed=self.sql(checks.ISSUER_LINEAGE_SQL)
        return (isinstance(observed,dict) and observed.get('lineage_overlap') is False
            and type(observed.get('count')) is int and observed==dict(issuer,lineage_overlap=False))

    def access_path_canonical_bootstrap(self, state, retained):
        from sentinel_local_delivery.access_path_bootstrap import preflight
        return preflight(self,state,retained)

    def verify_access_path_canonical_installation(self, state, contract):
        from sentinel_local_delivery.access_path_bootstrap import post_schema
        return post_schema(self,state,contract)

    @contextmanager
    def owned(self):
        values=self.load_values()
        authority=Path(values['SENTINEL_AUTHORITY_ARTIFACTS_DIR'])
        go_roots=tuple(dict.fromkeys((self.deployment,*self.predecessor_roots)))
        paths=[authority/'activation-coordinator.lock',authority/'autonomous-deploy.lock',
            *(root/'artifacts/sentinel/go-validation/go-validation.lock'
              for root in go_roots)]
        with ExitStack() as stack:
            for path in dict.fromkeys(paths):
                require(path.is_absolute() and not path.is_symlink(), 'BACKED_OWNER_LOCK_PATH')
                path.parent.mkdir(parents=True,exist_ok=True)
                handle=stack.enter_context(path.open('a+'))
                try:fcntl.flock(handle.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
                except BlockingIOError as exc:raise DeliveryRefused('ANOTHER_CANONICAL_OWNER_IS_ACTIVE') from exc
                require(owns_exclusive_flock(handle.fileno()), 'BACKED_OWNER_NOT_PROVEN')
            with super().owned():
                self._values_install_owned=True
                try:yield
                finally:self._values_install_owned=False


def require_started_state(host, record, values, pg, image):
    from sentinel_local_delivery import evidence
    require(record.get('unfinished') is True and getattr(host,'allow_started_predecessor',False),
        'BACKED_STARTED_PREDECESSOR_NOT_SELECTED')
    require_same_postgres_storage(record['postgres'],pg)
    host.request['predecessor'].update(postgres=pg,system=record['system'])
    require(evidence.same_preserved_state(evidence.snapshot(host), record['preserved']),
            'BACKED_STARTED_FINANCIAL_STATE_CHANGED')
    require(evidence.native_positions(host,values)==record['native_positions'],
        'BACKED_STARTED_NATIVE_POSITIONS_CHANGED')
    evidence.check_notification_history(host,record['notification_history'])
    applications=host.containers(SERVICES)
    for service in SERVICES:
        item=applications[service]
        require(item['Image']==image and item['State']['Running']
            and item['State'].get('Health',{}).get('Status')=='healthy'
            and not item['State']['OOMKilled'] and not item['State']['Restarting'],
            'BACKED_STARTED_APPLICATION_UNHEALTHY')


def recovered_baseline_generation(host, record, state):
    """Derive only the two-event recovery edge from a not-ready repair receipt."""
    from sentinel_local_delivery import evidence
    expected=dict(record.get('repair_predecessor') or {})
    require(bool(expected) and state['generation']==expected['generation']+2
        and state['certificate']==expected['binding']['certificate_sha256']
        and state.get('enabled') is True and state.get('killed') is False,
        'BACKED_REPAIR_RECOVERY_LINEAGE_REQUIRED')
    subject=SimpleNamespace(request=dict(host.request,handoff_mode='PRE_OPEN',
        predecessor=dict(host.request['predecessor'],system=record['system'],postgres=record['postgres'])),
        load_values=host.load_values,sql=host.sql)
    current=evidence.snapshot(subject)
    require(current['control']['generation']==state['generation']
        and current['cycle']['decision_session']==expected['decision']
        and current['cycle']['effective_session']==expected['effective'],
        'BACKED_REPAIR_RECOVERY_READY_SUBJECT_CHANGED')
    expected.update(ready_cycle_id=current['cycle']['cycle_id'],plan_id=current['plan']['plan_id'])
    result=host.compose(host.load_values(),'run','--rm','--no-deps','--pull','never',
        '--entrypoint','python','sentinel-authorized-cli','-B','-c',checks.RECOVERY_LINEAGE,
        json.dumps(expected,sort_keys=True),timeout=60)
    proof=json.loads(result.stdout)
    require(proof==dict(generation=state['generation'],blocked_cycle_id=expected['cycle_id'],
        certificate=expected['binding']['certificate_sha256'],fingerprints=expected['fingerprints'],
        kind=expected['kind'],binding=expected['binding']),
        'BACKED_REPAIR_RECOVERY_PROOF_CHANGED')
    return proof['generation']


def active_baseline(path, host, *, blocked_unsent=False):
    record=predecessor_witness(path,inspect_image=lambda ref:builder._inspect(host,ref),
        allow_started=getattr(host,'allow_started_predecessor',False))
    values=host.load_values()
    reference=record['runtime_image']
    image=builder._inspect(host,reference)
    require(image['Config']['Labels']['org.opencontainers.image.revision']==record['git_commit']
        and values['SENTINEL_GIT_COMMIT']==record['git_commit']
        and values['SENTINEL_RUNTIME_IMAGE_DIGEST']==image['Id'], 'BACKED_PREDECESSOR_RUNTIME_CHANGED')
    state=host.sql("SELECT json_build_object('system',(SELECT system_identifier::text FROM pg_control_system()),"
        "'generation',generation,'certificate',certificate_sha256,'enabled',enabled,'killed',kill_switch_engaged,"
        "'plain_kill',EXISTS(SELECT 1 FROM sentinel_automation_events e WHERE e.generation=c.generation "
        "AND e.action='KILL_ENGAGED' AND e.detail->>'schema' IS DISTINCT FROM 'sentinel.unsent-recovery/1')) "
        "FROM sentinel_automation_control c WHERE id=1")
    expected_generation=record['control_generation']+(1 if blocked_unsent else 0)
    if not blocked_unsent and state['generation']!=expected_generation and record.get('repair_predecessor'):
        expected_generation=recovered_baseline_generation(host,record,state)
    require(state['generation']==expected_generation
        and state['certificate']==record['certificate_sha256'], 'BACKED_PREDECESSOR_AUTHORITY_CHANGED')
    if blocked_unsent:
        require(not record.get('unfinished') and state.get('enabled') is True
            and state.get('killed') is True and state.get('plain_kill') is True,
            'BLOCKED_UNSENT_PLAIN_KILL_REQUIRED')
    primary=host.container('sentinel-postgres')
    pg=postgres_facts(primary)
    if 'postgres_health' in record:
        require(primary['Config']['Healthcheck']==record['postgres_health'],
                'BACKED_PRIMARY_MAINTENANCE_HEALTH_CHANGED')
    require(record['postgres'] is None or state['system']==record['system'],
        'BACKED_VERIFIED_POSTGRES_CHANGED')
    if record['postgres'] is not None and not record.get('unfinished'):
        require_same_postgres_storage(record['postgres'],pg)
    if record.get('unfinished'):
        require_started_state(host,record,values,pg,image['Id'])
    # The primary command must equal the unchanged canonical backed Compose graph.
    configuration=json.loads(host.compose(values,'config','--format','json').stdout)
    require(pg['command']==configuration['services']['sentinel-postgres']['command'],
        'BACKED_POSTGRES_COMPOSITION_CHANGED')
    return dict(commit=record['git_commit'],image=image['Id'],postgres=pg,system=state['system'])


def main(argv=None):
    args=cli.parser(backed=True).parse_args(argv)
    folder=Path(args.operation_dir).resolve()
    try:
        if args.command=='build':
            folder=builder.safe_directory(folder,create=True)
            def factory(request,op):return BackedHost(request,op,predecessor_receipt=args.predecessor_receipt,
                allow_started=args.allow_started_predecessor)
            draft=factory(dict(source=args.source,deployment=args.deployment,handoff_mode=args.handoff_mode),folder)
            witness=predecessor_witness(args.predecessor_receipt,
                inspect_image=lambda ref:builder._inspect(draft,ref),allow_started=args.allow_started_predecessor)
            # The draft graph needs only the two already bound source revisions.
            draft.request.update(predecessor=dict(commit=witness['git_commit'],
                image=builder._inspect(draft,witness['runtime_image'])['Id']),candidate=dict(commit=args.commit))
            result=builder.build(source=args.source,deployment=args.deployment,
                predecessor_receipt=args.predecessor_receipt,qualification=args.qualification,
                qualification_sha256=args.qualification_sha256,approved_delta=args.allowed_delta,
                approved_delta_sha256=args.allowed_delta_sha256,operation_dir=folder,commit=args.commit,
                host_type=factory,baseline_reader=lambda path:active_baseline(path,draft,
                    blocked_unsent=args.handoff_mode=='BLOCKED_UNSENT'),
                foundation_reference=witness['foundation_reference'],
                predecessor_receipt_options={'allow_started':True} if args.allow_started_predecessor else None)
            output=dict(build_record=str(folder/'build.json'),build_sha256=sha256_file(folder/'build.json'),
                commit=result['commit'],image=result['image'])
        elif args.command=='prepare':
            folder=builder.safe_directory(args.operation_dir,create=True)
            built=builder.pinned_build(args.build_record,args.build_sha256)
            host=BackedHost(dict(source=built['source'],deployment=built['deployment'],
                predecessor=built['foundation'],candidate=dict(commit=built['commit']),handoff_mode=args.handoff_mode),folder,
                predecessor_receipt=built['predecessor_receipt']['path'],
                allow_started=built['predecessor_receipt'].get('allow_started') is True)
            cli.prepare(operation_dir=folder,build_record=args.build_record,build_sha256=args.build_sha256,
                operation_id=args.operation_id,host_type=BackedHost,
                baseline_reader=lambda path:active_baseline(path,host,
                    blocked_unsent=args.handoff_mode=='BLOCKED_UNSENT'),handoff_mode=args.handoff_mode,
                canonical_proof_phase=args.canonical_proof_phase)
            output=cli.status(folder)
        elif args.command=='status':output=cli.status(folder)
        else:
            journal=Journal(folder);host=BackedHost(journal.request,folder)
            built=builder.operation_build(folder)
            require(sha256_file(built['predecessor_receipt']['path'])==built['predecessor_receipt']['sha256']
                and built['foundation']==journal.request['predecessor'], 'BACKED_WITNESS_CHANGED')
            delivery=Delivery(host,journal)
            if args.command=='abandon-drain':
                delivery.abandon_drain()
            elif args.command=='recover-fenced-preflight':
                from sentinel_local_delivery.fenced_recovery import recover
                recover(delivery, args.recovery_id)
            elif args.command=='recover-verification':
                from sentinel_local_delivery.verification_recovery import recover
                if args.host_qualification is not None or args.host_qualification_sha256 is not None:
                    from sentinel_local_delivery.recovery_host_tool import identify
                    tool=identify(__file__,args.host_qualification,args.host_qualification_sha256,journal.request)
                    recover(delivery,args.recovery_id,host_tool=tool)
                else:
                    recover(delivery,args.recovery_id)
            elif args.one_stage:
                with host.owned():delivery.step()
            else:delivery.advance()
            output=cli.status(folder)
        print(json.dumps(output,sort_keys=True));return 0
    except (DeliveryRefused,OSError,ValueError,KeyError,TypeError) as exc:
        print('Backed local patch refused: '+str(exc),file=sys.stderr);return 2


if __name__=='__main__':raise SystemExit(main())
