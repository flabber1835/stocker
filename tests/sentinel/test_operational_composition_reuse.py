"""Stable component reuse never borrows clocks from volatile liveness."""
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime,timedelta,timezone
from copy import deepcopy
from threading import Event
import time
import uuid

import pytest

from sentinel.panel import composition, model, projection_service as producer


@pytest.fixture
def component(monkeypatch,tmp_path):
    monkeypatch.setenv('SENTINEL_PUBLICATION_RECEIPT_KEY','qualification-only-'+'x'*40)
    now=datetime.now(timezone.utc)
    class MemoryReceipt:
        row = None
        writes = 0

        def execute(self, statement, params):
            assert statement.startswith('INSERT INTO')
            scope, digest, observed, expiry, doc, signature = params
            assert scope == composition.HEAD_SCOPE
            self.writes += 1
            self.row = (digest, signature, str(self.writes), '(0,1)', observed, expiry, deepcopy(doc.obj))

        def commit(self):
            pass

    db = MemoryReceipt()

    @contextmanager
    def fence(url, owner):
        yield db, now + timedelta(seconds=60), now

    def head(conn, *, document=False):
        assert conn is db
        return deepcopy(conn.row if document else conn.row[:6]) if conn.row is not None else None

    monkeypatch.setattr(composition, '_replacement_fence', fence)
    monkeypatch.setattr(composition, '_head', head)
    panel=model.Panel(now=now,rows=[
        model.Row('book','book','VERIFIED',model.OK,as_of=now,valid_until=now+timedelta(seconds=300)),
        model.Row('automation_leader','leader','CURRENT',model.OK,as_of=now,valid_until=now+timedelta(seconds=9)),
        model.Row('alert_dispatcher','sender','CURRENT',model.OK,as_of=now,valid_until=now+timedelta(seconds=20))])
    coordinates=('a'*64,{'SHADOW':'b'*64,'PAPER':'c'*64})
    calls=[]
    monkeypatch.setattr(producer,'_coordinates',lambda *_:coordinates)
    # This fixture exercises legacy composition reuse without a native cause
    # witness. Database-backed dependency admission is qualified separately.
    monkeypatch.setattr(producer,'_display_coordinates',lambda *_:(*coordinates,{}))
    from sentinel.panel import segment_disclosure,sources
    monkeypatch.setattr(segment_disclosure,'disclose',lambda panel,*_:panel)
    def collect(**_):calls.append(True);return panel
    monkeypatch.setattr(sources,'build_panel',collect)
    return now,panel,coordinates,calls,str(uuid.uuid4()),db


def test_twenty_unchanged_liveness_reads_do_not_recompose_or_renew_financial_clocks(component):
    now,panel,coordinates,calls,instance,db=component
    result=composition.collect('private-db','owner','/private',instance)
    for second in range(20):
        page,context,subjects,expiry=composition.read(db,'owner',instance,now=now+timedelta(seconds=second))
        assert page==panel and (context,subjects)==coordinates
        assert page.display_basis=={}
        assert expiry==now+timedelta(seconds=30)
        assert page.rows[0].valid_until==panel.rows[0].valid_until
    assert calls==[True] and result['valid_until']==(now+timedelta(seconds=30)).isoformat()


def test_warm_worker_reads_only_metadata_and_never_leaks_mutations(component, monkeypatch):
    now, panel, _, _, instance, db = component
    composition.collect('private-db', 'owner', '/private', instance)
    native = composition._head
    documents = []
    def read_row(conn, *, document=False):
        documents.append(document)
        return native(conn, document=document)
    monkeypatch.setattr(composition, '_head', read_row)
    memo = composition.ReadMemo()
    def read(at=now):
        return composition.read(db, 'owner', instance, now=at, memo=memo)
    first = read()
    first[0].rows.clear()
    first[2]['PAPER'] = 'changed'
    assert read()[0] == panel and read()[2]['PAPER'] != 'changed'
    assert documents == [True, False, False]
    with pytest.raises(composition.Pending, match='expired'):
        read(now + timedelta(seconds=30))
    composition.failure('private-db', 'owner', instance, TimeoutError())
    with pytest.raises(composition.Failed):
        read()
    assert documents[-2:] == [False, True]
    # A fresh collector reads the same committed failure immediately.
    with pytest.raises(composition.Failed):
        composition.read(db, 'owner', instance, now=now, memo=composition.ReadMemo())


def test_warm_worker_refuses_replaced_signing_key(component, monkeypatch):
    now, _, _, _, instance, db = component
    composition.collect('private-db', 'owner', '/private', instance)
    memo = composition.ReadMemo()
    composition.read(db, 'owner', instance, now=now, memo=memo)
    monkeypatch.setenv('SENTINEL_PUBLICATION_RECEIPT_KEY', 'new-private-key-' + 'z'*40)
    with pytest.raises(ValueError, match='authentication'):
        composition.read(db, 'owner', instance, now=now, memo=memo)


@pytest.mark.parametrize('fault',['expired','future','owner','tampered','negative','financial_expiry'])
def test_component_refuses_stale_cross_owner_or_failed_reuse(component,fault):
    now,panel,_,_,instance,db=component
    if fault=='financial_expiry':
        panel=replace(panel,rows=[replace(panel.rows[0],valid_until=now+timedelta(seconds=3)),*panel.rows[1:]])
        assert composition.stable_boundary(panel)==now+timedelta(seconds=3)
        return
    composition.collect('private-db','owner','/private',instance)
    if fault=='tampered':
        db.row[-1]['panel']['rows'][0]['value']='FORGED'
        import hashlib
        digest = hashlib.sha256(composition.review_store.canonical(db.row[-1])).hexdigest()
        db.row = (digest, *db.row[1:])
    elif fault=='negative':composition.failure('private-db','owner',instance,TimeoutError())
    instant=now+timedelta(seconds=30) if fault=='expired' else now-timedelta(seconds=1) if fault=='future' else now
    expected=composition.Pending if fault in {'expired','future'} else composition.Failed if fault=='negative' else ValueError
    with pytest.raises(expected):
        composition.read(db,'other' if fault=='owner' else 'owner',instance,now=instant)


def test_component_authentication_guard_has_executed_falsifier(component,monkeypatch):
    monkeypatch.setattr(composition.hmac,'compare_digest',lambda *_:True)
    with pytest.raises(pytest.fail.Exception,match='DID NOT RAISE'):
        test_component_refuses_stale_cross_owner_or_failed_reuse(component,'tampered')


def test_fast_publication_keeps_running_while_next_full_collection_waits(monkeypatch,tmp_path):
    monkeypatch.setattr(producer,'HEARTBEAT',tmp_path/'heartbeat')
    full_started,release=Event(),Event()
    full_calls=[];fast_calls=[]
    class Full:
        def start(self,*,timeout):assert timeout==20
        def call(self,failed,*,timeout):
            assert timeout==20;full_calls.append(True)
            if len(full_calls)==2:
                full_started.set();assert release.wait(2)
            return dict(outcome='PUBLISHED',valid_until=(datetime.now(timezone.utc)+timedelta(seconds=30)).isoformat())
        def close(self):pass
    class Fast:
        def start(self,*,timeout):assert timeout==20
        def call(self,failed,*,timeout):
            assert timeout==5;fast_calls.append(True)
            return dict(outcome='PUBLISHED',valid_until=(datetime.now(timezone.utc)+timedelta(seconds=12)).isoformat())
        def close(self):pass
    publisher=producer.Publisher('private-db','owner')
    publisher.worker=Fast();publisher.composition_worker=Full()
    monkeypatch.setattr(producer,'refresh_delay',lambda *_,**__:0.005)
    publisher.start()
    try:
        deadline=time.monotonic()+1
        while not full_calls and time.monotonic()<deadline:time.sleep(.005)
        publisher.composition_wake.set()
        assert full_started.wait(1)
        before=len(fast_calls)
        deadline=time.monotonic()+1
        while len(fast_calls)<before+4 and time.monotonic()<deadline:time.sleep(.005)
        assert len(fast_calls)>=before+4 and full_calls==[True,True]
    finally:
        release.set();publisher.close()
    assert not publisher.thread.is_alive() and not publisher.composition_thread.is_alive()
