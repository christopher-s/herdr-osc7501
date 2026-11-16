"""Activity uses the exact live CLI transport without starting a gateway."""
import asyncio
import json
import os
import threading
import time
import types
import unittest
from typing import Any
from unittest.mock import patch
from test_plugin import load_plugin
from hermes_cli.gateway_connection import GatewayConnection, SessionState


class LiveFixture:
    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        self.calls = []
        self.responses = {'subagent.list': {'subagents': []}, 'process.list': {'processes': []},
                          'subagent.tail': {'available': True, 'text': 'hello'}}
        self.before: Any = None
        async def rpc(method, **params):
            self.calls.append((method, params))
            if self.before:
                await self.before(method)
            value = self.responses[method]
            if isinstance(value, Exception):
                raise value
            return value
        self.client = types.SimpleNamespace(rpc=rpc)
        self.connection = GatewayConnection()
        self.connection.loop = self.loop
        self.connection._live = (self.client, 1)
        self.connection.epoch = 1
        self.connection.states['session-one'] = SessionState('session-one')
        self.connection.states['session-one'].info = {'profile_id': 'profile-one'}
        def forbidden(*a, **k):
            raise AssertionError('Activity dialed the gateway')
        self.connection.start = forbidden
        self.connection.call = forbidden
        self.connection.call_tagged = forbidden
        self.cli = types.SimpleNamespace(session_id='session-one',
                                         _session_db=types.SimpleNamespace(connection=self.connection))
    def close(self):
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(2)
        self.loop.close()


class ActivityProjection(unittest.TestCase):
    def setUp(self):
        self.p = load_plugin()
        self.f = LiveFixture()
        self.addCleanup(self.f.close)
        setattr(self.p, "_active_cli", self.f.cli)
    def interest(self, **kwargs):
        row = dict(v=1, term='t7', request_id='request-one', expires_at=time.time()+6,
                   expected_generation=None, selected=None)
        row.update(kwargs)
        return row
    def collect(self, **kwargs):
        interest = self.interest(**kwargs)
        return self.p._activity_collect(self.f.connection, self.p._activity_identity(self.f.cli),
                                        interest, None, time.time())
    def test_interest_bounds_and_terminal_identity(self):
        parse = self.p._activity_parse_interest
        for text in ['{bad', ' '*4097, json.dumps(self.interest(term='../t7')),
                     json.dumps(self.interest(expires_at=100)), json.dumps(self.interest(expires_at=109)),
                     json.dumps(self.interest(expires_at=True)), json.dumps(self.interest(request_id=''))]:
            self.assertIsNone(parse(text, 't7', 100))
        self.assertIsNotNone(parse(json.dumps(self.interest(expires_at=106)), 't7', 100))
    def test_identity_uses_real_sdk_state_profile_and_epoch(self):
        self.assertEqual(self.p._activity_identity(self.f.cli)[2:5], ('profile-one','session-one',1))
        self.f.cli._session_db = None
        self.assertIsNone(self.p._activity_identity(self.f.cli))
    def test_collect_uses_read_methods_only(self):
        self.f.responses['subagent.list'] = {'subagents':[dict(subagent_id='sa-child', status='running', goal='review')]}
        result = self.collect(selected={'kind':'subagent','id':'sa-child'})
        self.assertEqual([m for m,p in self.f.calls], ['subagent.list','process.list','subagent.tail'])
        self.assertTrue(all(0 < p['_timeout'] <= 1 for m,p in self.f.calls))
        self.assertEqual(result['detail']['lines'], ['hello'])
    def test_explicit_live_states_unknown_states_and_completion(self):
        rows = [dict(subagent_id=str(i),status=s) for i,s in enumerate(['PENDING','starting','running','cancel_requested','succeeded','failed','cancelled','interrupted','waiting_to_resume','mystery'])]
        self.f.responses['subagent.list'] = {'subagents':rows}
        result = self.collect()['subagents']['rows']
        self.assertEqual([r['id'] for r in result], ['0','1','2','3','9'])
        self.assertEqual(result[-1]['state'], 'unknown')
    def test_limits_sanitation_and_process_filter(self):
        self.f.responses['subagent.list'] = {'subagents':[dict(subagent_id=str(i),status='running',goal='\x1b[31m'+('界'*400)) for i in range(102)]}
        self.f.responses['process.list'] = {'processes':[dict(session_id='p1',status='running',command='echo hi',output_tail='one\n\x1b[31mtwo'),dict(session_id='p2',status='exited')]}
        result = self.collect()
        self.assertEqual(len(result['subagents']['rows']),100)
        self.assertTrue(result['subagents']['truncated'])
        self.assertEqual(len(result['subagents']['rows'][0]['goal']),240)
        self.assertEqual([r['id'] for r in result['processes']['rows']],['p1'])
        self.assertEqual(result['processes']['rows'][0]['output_lines'],[])
        self.assertNotIn('output_tail',result['processes']['rows'][0])
    def test_detail_is_bounded_and_missing_selection_does_not_read(self):
        self.f.responses['subagent.list'] = {'subagents':[dict(subagent_id='child',status='running')]}
        self.f.responses['subagent.tail'] = {'available':True,'text':('x'*400+'\n')*100}
        detail = self.collect(selected={'kind':'subagent','id':'child'})['detail']
        self.assertEqual(len(detail['lines']),16)
        self.assertTrue(all(len(s)<=240 for s in detail['lines']))
        self.assertTrue(detail['truncated'])
        self.f.calls.clear()
        result = self.collect(selected={'kind':'subagent','id':'missing'})
        self.assertEqual(result['detail']['status'],'unavailable')
        self.assertNotIn('subagent.tail',[m for m,p in self.f.calls])
    def test_partial_failure_retains_only_same_identity(self):
        self.f.responses['process.list'] = {'processes':[dict(session_id='p',status='running')]}
        previous=self.collect()
        self.f.responses['process.list']=RuntimeError('unsupported_projection')
        same=self.p._activity_collect(self.f.connection,self.p._activity_identity(self.f.cli),self.interest(),previous,time.time())
        self.assertEqual(same['processes']['status'],'unsupported')
        self.assertEqual(same['subagents']['status'],'ok')
        self.assertEqual(len(same['processes']['rows']),1)
        previous['session_id']='different'
        new=self.p._activity_collect(self.f.connection,self.p._activity_identity(self.f.cli),self.interest(),previous,time.time())
        self.assertEqual(new['processes']['rows'],[])
    def test_malformed_api_reply_is_unavailable(self):
        self.f.responses['subagent.list']={'subagents':'bad'}
        self.assertEqual(self.collect()['subagents']['status'],'unavailable')
    def test_read_live_never_dials_when_disconnected_or_missing(self):
        identity=self.p._activity_identity(self.f.cli)
        self.f.connection._live=None
        with self.assertRaises(Exception):
            self.p._activity_read_live(self.f.connection,identity,self.interest(),'process.list',{})
        self.assertEqual(self.f.calls,[])
    def test_epoch_changes_before_send(self):
        identity=self.p._activity_identity(self.f.cli)
        self.f.connection.epoch=2
        with self.assertRaises(Exception):
            self.p._activity_read_live(self.f.connection,identity,self.interest(),'process.list',{})
        self.assertEqual(self.f.calls,[])
    def test_disconnect_during_sampling_never_starts_gateway(self):
        async def before(method):
            self.f.connection._live=None
            raise RuntimeError('disconnected')
        self.f.before=before
        self.assertEqual(self.collect()['processes']['status'],'unavailable')
        self.assertEqual(len(self.f.calls),1)
    def test_identity_changes_during_call_discard_results(self):
        async def before(method):
            self.f.cli.session_id='other'
        self.f.before=before
        with self.assertRaises(Exception):self.collect()
    def test_timeout_cancels_pending_read(self):
        cancelled=threading.Event()
        async def before(method):
            try:await asyncio.sleep(60)
            finally:cancelled.set()
        self.f.before=before
        start=time.monotonic()
        with self.assertRaises(Exception):
            self.p._activity_read_live(self.f.connection,self.p._activity_identity(self.f.cli),self.interest(),'process.list',{},timeout=.05)
        self.assertLess(time.monotonic()-start,.5)
        self.assertTrue(cancelled.wait(1))

class ActivityScheduling(ActivityProjection):
    def setUp(self):
        super().setUp()
        import tempfile
        from pathlib import Path
        self.tmp=tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR'))
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)/'data/hermes-activity'
        self.env=patch.dict(os.environ,{'HC_TERMINAL_ID':'t7','HERDR_APP_HOME':self.tmp.name})
        self.env.start();self.addCleanup(self.env.stop)
    def request(self, **kw):
        self.root.mkdir(parents=True,exist_ok=True)
        value=self.interest(**kw)
        (self.root/'t7.interest.json').write_text(json.dumps(value))
        return value
    def join(self):
        worker=getattr(self.p,'_activity_thread',None)
        if worker:worker.join(3)
    def tick(self, **kw):
        self.p._activity_tick(self.f.cli,**kw);self.join()
    def snapshot(self):
        return json.loads((self.root/'t7.json').read_text())
    def handshake(self):
        self.request();self.tick()
        snap=self.snapshot()
        self.request(expected_generation=snap['generation'])
        return snap
    def test_rapid_session_aba_invalidates_inflight_identity(self):
        class CLI(types.SimpleNamespace):
            pass
        self.p._wrap_cli_titles(types.SimpleNamespace(HermesCLI=CLI))
        cli=CLI();cli._session_db=self.f.cli._session_db;cli.session_id='session-one'
        self.f.cli=cli
        self.handshake()
        old_identity=self.p._activity_identity(cli)
        old_generation=self.snapshot()['generation']
        cli.session_id='session-two';cli.session_id='session-one'
        self.assertNotEqual(self.p._activity_identity(cli),old_identity)
        self.tick(now=time.time()+2.1)
        self.assertNotEqual(self.snapshot()['generation'],old_generation)
        self.assertEqual(self.snapshot()['subagents']['status'],'updating')
    def test_full_unicode_process_roster_publishes_with_explicit_budget(self):
        self.f.responses['process.list']={'processes':[dict(session_id=str(i),status='running',command='🐾'*240,output_tail=('🐾'*240+'\n')*16) for i in range(100)]}
        self.handshake();self.tick(now=time.time()+2.1)
        snap=self.snapshot()
        self.assertEqual(snap['processes']['status'],'ok')
        self.assertEqual(len(snap['processes']['rows']),100)
        self.assertTrue(all(not row['output_lines'] for row in snap['processes']['rows']))
        self.assertLessEqual(len((self.root/'t7.json').read_bytes()),262144)
    def test_combined_large_rosters_truncate_with_stable_revision(self):
        self.f.responses['subagent.list']={'subagents':[dict(subagent_id=str(i),status='running',goal='🐾'*240,model='🐾'*240,last_tool='🐾'*240) for i in range(100)]}
        self.handshake();self.tick(now=time.time()+2.1)
        first=self.snapshot()
        self.assertEqual(first['subagents']['status'],'ok')
        self.assertTrue(first['subagents']['truncated'])
        self.assertLessEqual(len((self.root/'t7.json').read_bytes()),262144)
        self.tick(now=time.time()+4.2)
        self.assertEqual(self.snapshot()['revision'],first['revision'])
    def test_selected_process_output_only_in_detail(self):
        self.f.responses['process.list']={'processes':[dict(session_id='proc',status='running',output_tail='selected output')]}
        snap=self.handshake()
        self.request(expected_generation=snap['generation'],selected={'kind':'process','id':'proc'})
        self.tick(now=time.time()+2.1)
        self.assertEqual(self.snapshot()['detail']['lines'],['selected output'])
        self.assertEqual(self.snapshot()['processes']['rows'][0]['output_lines'],[])
    def test_cleanup_preserves_replacement_producer_generation(self):
        self.handshake()
        replacement=dict(self.snapshot(),generation='replacement')
        (self.root/'t7.json').write_text(json.dumps(replacement))
        self.p._activity_cleanup()
        self.assertTrue((self.root/'t7.json').exists())
        self.assertEqual(self.snapshot()['generation'],'replacement')
    def test_no_lease_and_expired_lease_no_rpc(self):
        self.tick()
        self.request(expires_at=time.time()-1);self.tick()
        self.assertFalse((self.root/'t7.json').exists());self.assertEqual(self.f.calls,[])
    def test_generation_handshake_before_rows(self):
        self.request();self.tick()
        snap=self.snapshot();self.assertEqual(self.f.calls,[])
        self.assertEqual(snap['subagents']['status'],'updating')
        self.assertTrue(snap['generation'])
    def test_idle_parent_polled_two_second_spacing(self):
        self.handshake();self.tick(now=time.time()+2.1)
        self.assertEqual(len(self.f.calls),2)
        self.tick(now=time.time()+2.2);self.assertEqual(len(self.f.calls),2)
        self.assertEqual(self.snapshot()['processes']['status'],'ok')
    def test_one_worker_and_nonblocking_scheduler(self):
        self.handshake()
        entered=threading.Event();release=threading.Event()
        async def block(method):
            entered.set()
            await asyncio.to_thread(release.wait,.5)
        self.f.before=block
        start=time.monotonic();self.p._activity_tick(self.f.cli,now=time.time()+2.1)
        self.assertLess(time.monotonic()-start,.1)
        self.assertTrue(entered.wait(1))
        worker=self.p._activity_thread
        self.p._activity_tick(self.f.cli,now=time.time()+5)
        self.assertIs(self.p._activity_thread,worker)
        release.set();self.join()
    def test_request_changes_discard_inflight_result(self):
        self.handshake()
        async def changed(method):self.request(request_id='new')
        self.f.before=changed
        self.tick(now=time.time()+2.1)
        self.assertEqual(self.snapshot()['subagents']['status'],'updating')
    def test_expiry_between_calls_and_before_replace(self):
        self.handshake()
        async def changed(method):self.request(expires_at=time.time()-1)
        self.f.before=changed
        self.tick(now=time.time()+2.1)
        self.assertEqual(self.snapshot()['subagents']['status'],'updating')
    def test_exit_prevents_writer_resurrection_and_preserves_other_files(self):
        self.handshake()
        other=self.root/'t9.json';other.write_text('other')
        self.p._activity_cleanup();self.tick(now=time.time()+3)
        self.assertFalse((self.root/'t7.json').exists())
        self.assertEqual(other.read_text(),'other')
    def test_unchanged_content_liveness_and_owner_permissions(self):
        self.handshake();self.tick(now=time.time()+2.1)
        first=self.snapshot()
        interest=self.request(expected_generation=first['generation'])
        identity=self.p._activity_identity(self.f.cli)
        with patch.object(self.p.time,'time',return_value=first['checked_at']+2):
            self.assertFalse(self.p._activity_publish(dict(first),interest,identity))
        with patch.object(self.p.time,'time',return_value=first['checked_at']+4):
            self.assertTrue(self.p._activity_publish(dict(first),interest,identity))
        self.assertEqual(self.snapshot()['revision'],first['revision'])
        self.assertEqual((self.root/'t7.json').stat().st_mode&0o777,0o600)
    def test_directory_recovery_and_write_fail_open(self):
        self.handshake()
        with patch.object(self.p.os,'replace',side_effect=OSError('disk')):
            self.tick(now=time.time()+2.1)
        self.assertEqual(self.snapshot()['subagents']['status'],'updating')
        self.tick(now=time.time()+4.2)
        self.assertEqual(self.snapshot()['subagents']['status'],'ok')

    def test_delayed_loop_sends_nothing_after_deadline(self):
        entered=threading.Event();release=threading.Event()
        self.f.loop.call_soon_threadsafe(lambda:(entered.set(),release.wait(1)))
        entered.wait(1)
        with self.assertRaises(Exception):
            self.p._activity_read_live(self.f.connection,self.p._activity_identity(self.f.cli),self.interest(),'process.list',{},timeout=.03)
        release.set()
        barrier=asyncio.run_coroutine_threadsafe(asyncio.sleep(.02),self.f.loop);barrier.result(1)
        self.assertEqual(self.f.calls,[])
