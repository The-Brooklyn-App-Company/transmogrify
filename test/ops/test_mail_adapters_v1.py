#!/usr/bin/python3
"""Source contracts with controlled process/socket boundaries, never native proof."""
import datetime as dt
import hashlib
import json
import os
os.environ['TRANSMOGRIFY_MAIL_TEST'] = '1'
from pathlib import Path
import socket
import stat
from types import SimpleNamespace
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.dont_write_bytecode=True
SRC=Path(__file__).resolve().parents[2]/'ops/lib';sys.path.insert(0,str(SRC))
import mail_adapters as A
import mail_lanes as L
import mail_check as C
ID='22222222-2222-4222-8222-222222222222'
BRIDGE='33333333-3333-4333-8333-333333333333'
LOCAL='local_11111111-1111-4111-8111-111111111111'
CBRIDGE='local_44444444-4444-4444-8444-444444444444'
RING_TEXT='You have mail. Run: env AO_PROFILE=/synthetic/profile /synthetic/mail next --lane alpha --gen 7 --provider codex --address '+ID+' --ring 9'


class Adapters(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix='mail-adapters-');self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve()
        self.socket_env=patch.dict(os.environ,{'AO_MAIL_CLAUDE_SOCKET':'socket'});self.socket_env.start();self.addCleanup(self.socket_env.stop)
        self.profile=self.root/'profile'
        self.profile.write_text('oracle_home='+str(self.root)+'\nmailroom_version=1\nstate_dir='+str(self.root/'fixture-state')+'\nhooks_dir='+str(self.root/'fixture-hooks')+'\nbridge_dir='+str(self.root/'fixture-bridge')+'\n')
        self.prior_profile=os.environ.get('AO_PROFILE');os.environ['AO_PROFILE']=str(self.profile)
        self.addCleanup(lambda: os.environ.pop('AO_PROFILE',None) if self.prior_profile is None else os.environ.__setitem__('AO_PROFILE',self.prior_profile))
        self.state=self.root/'fixture-state'
        self.state_env=patch.dict(os.environ,{'AO_MAIL_LEGACY_STATE':str(self.state),
            'AO_MAIL_LEGACY_HOOKS':str(self.root/'fixture-hooks'),
            'AO_MAIL_INBOX':str(self.root/'inbox'),
            'AO_MAIL_LANES':str(self.root/'operators/LANES.tsv')})
        self.state_env.start();self.addCleanup(self.state_env.stop)
        for p in ('operators','fixture-state','inbox/logs','sessions'):(self.root/p).mkdir(parents=True)
        A.helper_folder(self.root,create=True)
        self.rows={}
        for key,role,provider,address in (('alpha','operator','claude',LOCAL),('bridge-codex','bridge','codex',BRIDGE),('bridge-claude','bridge','claude',CBRIDGE)):
            row=dict(zip(L.FIELDS,(key,key,'/synthetic/'+key,role,provider,'','','',7)))
            row[provider+'_address']=address;self.rows[key]=row
        (self.root/'operators/LANES.tsv').write_bytes(L.encode_lanes(self.rows))
        self.calls=[]
    def runner(self,argv,timeout):self.calls.append((argv,timeout));return 0
    def test_helper_transport_uses_profile_state_with_private_child(self):
        directory=A.helper_folder(self.root)
        self.assertEqual(directory,self.state/'codex-mail')
        self.assertEqual(stat.S_IMODE(directory.stat().st_mode),0o700)
        directory.rmdir()
        os.chmod(self.state,0o755)
        self.assertEqual(A.helper_folder(self.root,create=True),directory)
        self.assertEqual(stat.S_IMODE(self.state.stat().st_mode),0o755)
    def test_helper_transport_refuses_writable_or_linked_parents_and_child(self):
        directory=A.helper_folder(self.root)
        for parent in (self.root,self.state):
            for mode in (0o775,0o777):
                os.chmod(parent,mode)
                with self.assertRaises(A.TransportError):A.helper_folder(self.root)
            os.chmod(parent,0o700)
        os.chmod(directory,0o755)
        with self.assertRaises(A.TransportError):A.helper_folder(self.root)
        os.chmod(directory,0o700)
        directory.rmdir()
        alias=self.root/'linked-state';alias.symlink_to(self.state)
        with patch.dict(os.environ,{'AO_MAIL_LEGACY_STATE':str(alias)}):
            with self.assertRaises(ValueError):A.helper_folder(self.root,create=True)
        self.assertFalse(directory.exists())
    def test_helper_transport_refuses_state_inside_producer_inbox(self):
        inside=self.root/'inbox/state-private';inside.mkdir()
        with patch.dict(os.environ,{'AO_MAIL_LEGACY_STATE':str(inside)}):
            with self.assertRaises(A.TransportError):A.helper_folder(self.root,create=True)
        self.assertFalse((inside/'codex-mail').exists())
        alias=self.root/'inbox-alias';alias.symlink_to(self.state)
        with patch.dict(os.environ,{'AO_MAIL_INBOX':str(alias)}):
            with self.assertRaises(A.TransportError):A.helper_folder(self.root)
    def test_claude_private_socket_requires_explicit_optin_before_metadata_access(self):
        resolver=__import__('unittest.mock',fromlist=['Mock']).Mock()
        with patch.dict(os.environ,{'AO_MAIL_CLAUDE_SOCKET':'off'}):
            with self.assertRaises(A.TransportError):A.claude_ring(self.root,LOCAL,'queue','nudge',1,resolver=resolver)
        resolver.assert_not_called()
    def test_helper_symlink_root_is_canonical_and_spaced_argv_is_unattested(self):
        now=dt.datetime.now(C.UTC)
        row=L.resolve(L.read_lanes(self.root/'operators/LANES.tsv'),'bridge-codex')
        heartbeat=A.helper_folder(self.root)/'helper.json'
        heartbeat.write_text(json.dumps({'root':str(self.root),'bridge':BRIDGE,'generation':7,'pid':12345,'heartbeat':C.iso(now)}))
        alias=self.root.parent/(self.root.name+'-alias');alias.symlink_to(self.root);self.addCleanup(alias.unlink)
        import shlex
        argv=[str(Path(__import__('shutil').which(A.NODE) or A.NODE).resolve()),str(A.config.helper().resolve()),'--root',str(self.root)]
        with patch.object(A.os,'kill'),patch.object(A.subprocess,'run',return_value=SimpleNamespace(returncode=0,stdout=' '.join(argv).encode())):
            self.assertTrue(A.helper_alive(alias,row,now=now))
        with patch.object(A.config,'helper',return_value=Path('/synthetic/path with space/helper.cjs')),patch.object(A.os,'kill'),patch.object(A.subprocess,'run',return_value=SimpleNamespace(returncode=0,stdout=b'unattested')):
            with self.assertRaises(A.TransportError):A.helper_alive(self.root,row,now=now)

    def no_effect(self,*a,**kw):self.fail('effect')
    def test_codex_operator_without_bridge_table_is_typed_not_sent_no_cli_or_gui(self):
        (self.root/'operators/LANES.tsv').unlink()
        for mode in ('queue','steer'):
            result=A.codex_ring(self.root,ID,mode,RING_TEXT,1,runner=self.runner,alive=self.no_effect,publish=self.no_effect)
            self.assertEqual(result,{'path':'codex-native','reason':'helper-unavailable','fallback_count':0,'outcome':'unavailable'})
        self.assertEqual(self.calls,[])
        self.assertFalse(hasattr(A,'OPEN'))
    def test_codex_queue_and_steer_prefer_healthy_native_helper_with_exact_ring(self):
        for mode,attempt in (('queue',1),('steer',1),('queue',2)):
            published=[]
            result=A.codex_ring(self.root,ID,mode,RING_TEXT,attempt,runner=self.runner,
                 alive=lambda *a:True,publish=lambda *a:published.append(a))
            self.assertEqual(result['path'],'codex-native');self.assertEqual(result['outcome'],'submitted')
            self.assertEqual(result['reason'],'requested' if attempt==1 else 'second-path')
            self.assertEqual(published[0][-3:],(ID,RING_TEXT,9))
        self.assertEqual(self.calls,[])
    def test_codex_missing_or_unattested_helper_is_typed_not_sent_never_cli(self):
        def unattested(*a):raise A.TransportError('helper-identity-unattested')
        for alive in (lambda *a:False,unattested,lambda *a:1):
            for mode,attempt in (('queue',1),('steer',1),('queue',2)):
                result=A.codex_ring(self.root,ID,mode,RING_TEXT,attempt,runner=self.runner,alive=alive,publish=self.no_effect)
                self.assertEqual(result,{'path':'codex-native','reason':'helper-unavailable','fallback_count':0,'outcome':'unavailable'})
        self.assertEqual(self.calls,[])
    def test_codex_queue_is_one_cli_call_without_activation_or_resume(self):
        def run(argv,timeout):self.calls.append(argv);return 2
        self.assertFalse(A.codex_queue(ID,'fetch',run))
        self.assertEqual(self.calls,[[A.CODEX,'queue','--thread',ID,'--message','fetch']])
    def test_bridge_target_keeps_cli_queue_only_and_timeout_never_requeues(self):
        text=RING_TEXT.replace(ID,BRIDGE)
        result=A.codex_ring(self.root,BRIDGE.upper(),'steer',text,1,runner=self.runner,alive=self.no_effect,publish=self.no_effect)
        self.assertEqual(result,{'path':'codex-queue','reason':'requested','fallback_count':0,'outcome':'returned-zero'})
        self.assertEqual([c[0] for c in self.calls],[[A.CODEX,'queue','--thread',BRIDGE.upper(),'--message',text]])
        self.calls.clear()
        def runner(argv,timeout):self.calls.append(argv);raise A.TransportError('process-timeout')
        result=A.codex_ring(self.root,BRIDGE,'queue',text,1,runner=runner,alive=self.no_effect,publish=self.no_effect)
        self.assertEqual(len(self.calls),1);self.assertEqual(result['reason'],'process-timeout')
        self.assertEqual(result['outcome'],'unavailable');self.assertEqual(result['fallback_count'],0)
    def test_ring_mismatch_or_malformed_refuses_before_any_effect(self):
        base=RING_TEXT[:-len(' --ring 9')]
        for text in (base,base+' --ring 0',base+' --ring 09',base+' --ring -9',base+' --ring 9.5',
                     base+' --ring '+str(A.RING_LIMIT+1),base+' --ring 99999999999',base+' --ring 9\n',
                     base+' --ring 9 ',base+' --ring  9',base+' --ring=9',base+' --ring ９'):
            with self.assertRaisesRegex(A.TransportError,'^invalid-ring$'):
                A.codex_ring(self.root,ID,'queue',text,1,runner=self.no_effect,alive=self.no_effect,publish=self.no_effect)
        self.assertEqual(A.ring_number(base+' --ring '+str(A.RING_LIMIT)),A.RING_LIMIT)
        row=A.bridge(self.root,'codex')
        for ring in (None,0,-1,True,9.0,'9',A.RING_LIMIT+1):
            with self.assertRaisesRegex(A.TransportError,'^invalid-ring$'):A.publish_native(self.root,row,ID,RING_TEXT,ring)
        self.assertEqual(list(A.helper_folder(self.root).iterdir()),[])
    def test_dispatcher_canonical_ring_command_reaches_envelope_exactly(self):
        import mail_dispatch as D
        route={'key':'alpha','generation':7,'provider':'codex','address':ID}
        text='You have mail. Run: '+D.command(self.root,route,9)
        result=A.codex_ring(self.root,ID,'queue',text,1,runner=self.no_effect,alive=lambda *a:True)
        self.assertEqual(result['outcome'],'submitted')
        files=list(A.helper_folder(self.root).iterdir());self.assertEqual(len(files),1)
        data=json.loads(files[0].read_text())
        self.assertEqual((data['ring'],data['text'],data['address']),(9,text,ID))
    def test_prelink_failure_is_not_sent_and_leaves_nothing_scannable(self):
        with patch.object(A.os,'link',side_effect=OSError('fixture')):
            result=A.codex_ring(self.root,ID,'queue',RING_TEXT,1,runner=self.no_effect,alive=lambda *a:True)
        self.assertEqual(result,{'path':'codex-native','reason':'helper-unavailable','fallback_count':0,'outcome':'unavailable'})
        self.assertEqual(list(A.helper_folder(self.root).iterdir()),[])
    def test_publication_unknown_never_falls_back_or_resends(self):
        with patch.object(A.check,'sync_dir',side_effect=OSError('fixture')):
            result=A.codex_ring(self.root,ID,'steer',RING_TEXT,1,runner=self.no_effect,alive=lambda *a:True)
        self.assertEqual(result,{'path':'codex-native','reason':'unknown','fallback_count':0,'outcome':'unknown'})
        files=list(A.helper_folder(self.root).iterdir())
        self.assertEqual(len(files),1);self.assertRegex(files[0].name,r'^[0-9a-f]{32}\.json$')
        published=[]
        def unknown(*a):published.append(a);raise A.TransportError('publication-unknown')
        result=A.codex_ring(self.root,ID,'queue',RING_TEXT,1,runner=self.no_effect,alive=lambda *a:True,publish=unknown)
        self.assertEqual(result['outcome'],'unknown');self.assertEqual(len(published),1)
    def test_unknown_outcome_exits_nonzero_and_returned_zero_is_not_consumption(self):
        import contextlib,io
        for outcome,code in (('unknown',2),('unavailable',2),('submitted',0)):
            report={'path':'codex-native','reason':'unknown','fallback_count':0,'outcome':outcome}
            out=io.StringIO()
            with patch.object(A.config,'root',return_value=self.root),patch.object(A,'codex_ring',return_value=report),contextlib.redirect_stdout(out):
                self.assertEqual(A.main('codex',['ring',ID,'queue',RING_TEXT,'1']),code)
            self.assertEqual(json.loads(out.getvalue()),report)

    def test_codex_rearm_exact_bridge_only_no_lane_target(self):
        result=A.codex_ensure(self.root,runner=self.runner,alive=lambda *a:False)
        self.assertEqual(self.calls[0][0][3],BRIDGE)
        self.assertIn('directly managed exec session',self.calls[0][0][-1])
        self.assertEqual(result['reason'],'helper-rearm-request')
        self.calls.clear();A.codex_ensure(self.root,runner=self.runner,alive=lambda *a:True)
        self.assertEqual(self.calls,[])
    def test_wrong_bridge_role_refuses_rearm(self):
        self.rows['bridge-codex']['role']='operator'
        (self.root/'operators/LANES.tsv').write_bytes(L.encode_lanes(self.rows))
        with self.assertRaises(A.TransportError):A.codex_ensure(self.root,runner=self.runner)
        self.assertEqual(self.calls,[])
    def test_transient_publication_contains_no_note_state_and_is_atomic(self):
        row=A.bridge(self.root,'codex');A.publish_native(self.root,row,ID,'exact request',9)
        files=list(A.helper_folder(self.root).iterdir())
        self.assertEqual(len(files),1)
        data=json.loads(files[0].read_text());self.assertEqual(set(data),{'version','bridge','generation','address','ring','text'})
        self.assertEqual(data['text'],'exact request');self.assertEqual(data['ring'],9)
    def test_helper_identity_fresh_matching_pid_metadata_only(self):
        row=A.bridge(self.root,'codex');now=dt.datetime.now(C.UTC)
        p=A.helper_folder(self.root)/'helper.json'
        data={'root':str(self.root),'bridge':BRIDGE,'generation':7,'pid':123,'heartbeat':C.iso(now)}
        p.write_text(json.dumps(data));self.assertTrue(A.helper_alive(self.root,row,now=now,pid_check=lambda p:p==123))
        data['generation']=6;p.write_text(json.dumps(data));self.assertFalse(A.helper_alive(self.root,row,now=now,pid_check=lambda p:True))
        data['generation']=7;data['heartbeat']=C.iso(now-dt.timedelta(seconds=120));p.write_text(json.dumps(data))
        self.assertFalse(A.helper_alive(self.root,row,now=now,pid_check=lambda p:True))
    def test_claude_warm_direct_only(self):
        sends=[]
        result=A.claude_ring(self.root,LOCAL,'steer','exact',1,resolver=lambda a:{'address':a},sender=lambda r,t,**k:sends.append((r,t)))
        self.assertEqual(result['path'],'claude-socket');self.assertEqual(sends,[({'address':LOCAL},'exact')])
    def ring_attempt(self,ring=9):
        """The dispatcher's existing reservation row, recorded before any adapter effect."""
        import mail_dispatch as D
        (self.root/'inbox/bridge-claude').mkdir(exist_ok=True)
        D.record(self.root,dt.datetime.now(C.UTC),'alpha','ring-attempt','20260101T000000Z-'+'a'*32,
            {'class':'first','episode':'e'*64,'provider':'claude','generation':7,'mode':'queue','attempt':1,
             'ring':ring,'lease_seconds':900,'target':D.native_target('claude',LOCAL)})
        return 'You have mail. Run: '+D.command(self.root,L.resolve(L.read_lanes(self.root/'operators/LANES.tsv'),'alpha'),ring)
    def ledger(self,kind):
        import mail_dispatch as D
        return [e for e in D.bounded_events(self.root) if e['event']==kind]
    def test_claude_cold_and_attempt_two_commission_own_bridge_lane_with_zero_bridge_sends(self):
        for attempt,ring in ((1,9),(2,10)):
            text=self.ring_attempt(ring);resolved=[]
            def resolve(a):
                resolved.append(a)
                if a==LOCAL:raise A.TransportError('cold-target')
                self.fail('bridge resolved')
            result=A.claude_ring(self.root,LOCAL,'queue',text,attempt,resolver=resolve,sender=self.no_effect)
            # The durable commission request only: no bridge wake, target delivery or ACK.
            self.assertEqual(result,{'path':'claude-bridge','reason':'cold-target' if attempt==1 else 'second-path',
                                     'fallback_count':1,'outcome':'submitted'})
            self.assertEqual(resolved,[LOCAL] if attempt==1 else [])
            # Staged only: the adapter takes no bridge-lane lock; the post-lock seam publishes.
            self.assertEqual(len(list((self.root/'inbox/bridge-claude').iterdir())),attempt-1)
            self.assertEqual(A.relay.publish_reserved(self.root,'alpha'),'published')
        notes=sorted((self.root/'inbox/bridge-claude').iterdir())
        self.assertEqual(len(notes),2)
        body=notes[0].read_text()
        self.assertIn('From: Mail transport\n',body);self.assertIn('Mail-Relay: v1\n',body);self.assertIn(' relay claim ',body)
        for secret in (LOCAL,'--lane alpha','SendMessage with to'):self.assertNotIn(secret,body)
        self.assertEqual(len(self.ledger('relay-commission')),2)
    def test_claude_ambiguous_write_never_falls_to_second_send(self):
        sends=[]
        def send(r,t,**k):sends.append(t);raise A.TransportError('socket-write-unknown')
        with self.assertRaisesRegex(A.TransportError,'socket-write-unknown'):
            A.claude_ring(self.root,LOCAL,'queue','exact',1,resolver=lambda a:{},sender=send)
        self.assertEqual(len(sends),1)
    def test_claude_prewrite_connect_failure_commissions_bridge_never_raw_instruction(self):
        text=self.ring_attempt();sends=[]
        def send(r,t,**k):
            sends.append(t)
            if len(sends)==1:raise A.TransportError('socket-connect')
        result=A.claude_ring(self.root,LOCAL,'queue',text,1,resolver=lambda a:{'address':a},sender=send)
        self.assertEqual(result['reason'],'warm-unavailable')
        # Only the refused-before-write target attempt; the fallback sends no bridge input.
        self.assertEqual(sends,[text])
        A.relay.publish_reserved(self.root,'alpha')
        self.assertEqual(len(list((self.root/'inbox/bridge-claude').iterdir())),1)
    def test_claude_steer_commission_is_steer_note_and_sends_nothing(self):
        text=self.ring_attempt();cold=lambda a:(_ for _ in ()).throw(A.TransportError('cold-target'))
        result=A.claude_ring(self.root,LOCAL,'steer',text,1,resolver=cold,sender=self.no_effect)
        self.assertEqual(result,{'path':'claude-bridge','reason':'cold-target','fallback_count':1,'outcome':'submitted'})
        A.relay.publish_reserved(self.root,'alpha')
        [note]=(self.root/'inbox/bridge-claude').iterdir()
        self.assertTrue(note.name.endswith('--steer.md'))
    def test_claude_fallback_refuses_arbitrary_text_or_unreserved_ring_before_any_write(self):
        text=self.ring_attempt()
        cold=lambda a:(_ for _ in ()).throw(A.TransportError('cold-target'))
        for bad in ('exact',text.replace('--lane alpha','--lane bridge-claude'),text.replace('--ring 9','--ring 8'),
                    'Use SendMessage now. '+text,text.replace('--gen 7','--gen 6')):
            with self.assertRaisesRegex(A.TransportError,'^invalid-ring$'):
                A.claude_ring(self.root,LOCAL,'queue',bad,1,resolver=cold,sender=self.no_effect)
        self.assertEqual(self.ledger('relay-commission'),[])
        self.assertEqual(list((self.root/'inbox/bridge-claude').iterdir()),[])
    def test_claude_fallback_bridge_hold_is_not_sent_and_repeat_ring_keeps_reservation(self):
        text=self.ring_attempt();cold=lambda a:(_ for _ in ()).throw(A.TransportError('cold-target'))
        (self.root/'inbox/logs/hold-bridge-claude').write_text('held')
        with self.assertRaisesRegex(A.TransportError,'^helper-refused$'):
            A.claude_ring(self.root,LOCAL,'queue',text,1,resolver=cold,sender=self.no_effect)
        self.assertEqual(self.ledger('relay-commission'),[])
        (self.root/'inbox/logs/hold-bridge-claude').unlink()
        A.claude_ring(self.root,LOCAL,'queue',text,1,resolver=cold,sender=lambda r,t:None)
        with self.assertRaisesRegex(A.TransportError,'^transport-refused$'):
            A.claude_ring(self.root,LOCAL,'queue',text,1,resolver=cold,sender=self.no_effect)
        self.assertEqual(len(self.ledger('relay-commission')),1)
    def test_claude_commission_publication_unknown_never_frees_or_sends(self):
        text=self.ring_attempt();cold=lambda a:(_ for _ in ()).throw(A.TransportError('cold-target'))
        real=C.append_ledger_unlocked
        def crash(root,now,lane,event,*rest):
            real(root,now,lane,event,*rest)
            if event=='relay-commission':raise OSError('fixture after reservation')
        with patch.object(C,'append_ledger_unlocked',side_effect=crash):
            result=A.claude_ring(self.root,LOCAL,'queue',text,1,resolver=cold,sender=self.no_effect)
        self.assertEqual(result,{'path':'claude-bridge','reason':'unknown','fallback_count':1,'outcome':'unknown'})
        self.assertEqual(len(self.ledger('relay-commission')),1)
        # The surviving reservation publishes its one reserved Note-ID, idempotently.
        [commission]=[json.loads(e['detail'])['commission'] for e in self.ledger('relay-commission')]
        self.assertEqual(A.relay.publish_reserved(self.root,'alpha'),'published')
        self.assertIsNone(A.relay.publish_reserved(self.root,'alpha'))
        self.assertEqual([p.name for p in (self.root/'inbox/bridge-claude').iterdir()],[commission+'--queue.md'])
    def test_claude_kill_switch_no_session_or_key_read(self):
        (self.root/'inbox/logs/claude-socket-off').write_text('held')
        with self.assertRaisesRegex(A.TransportError,'socket-held'):
            A.claude_ring(self.root,LOCAL,'queue','exact',1,resolver=lambda a:self.fail('resolver called'))
    def test_claude_metadata_socket_protocol_and_duplicate_identity(self):
        sock=self.root/'fixture.sock';sock.touch()
        real=Path.lstat
        self.addCleanup(patch.stopall)
        patcher=patch.object(Path,'lstat',lambda path:SimpleNamespace(st_mode=stat.S_IFSOCK|0o600,st_uid=os.getuid()) if path==sock else real(path));patcher.start()
        sessions=self.root/'sessions';record={'hostSessionId':LOCAL,'pid':123,'peerProtocol':1,'messagingSocketPath':str(sock)}
        (sessions/'123.json').write_text(json.dumps(record))
        self.assertEqual(A.claude_record(LOCAL,sessions=sessions,alive=lambda p:True)['pid'],123)
        record['pid']=124;(sessions/'124.json').write_text(json.dumps(record))
        with self.assertRaisesRegex(A.TransportError,'session-ambiguous'):A.claude_record(LOCAL,sessions=sessions,alive=lambda p:True)
    def test_claude_metadata_only_record_does_not_require_or_open_peer_socket(self):
        sessions=self.root/'sessions';record={'hostSessionId':LOCAL,'sessionId':'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',
            'cwd':'/synthetic/alpha','pid':123}
        (sessions/'123.json').write_text(json.dumps(record))
        self.assertEqual(A.claude_record(LOCAL,sessions=sessions,alive=lambda p:True,metadata_only=True),record)
        with self.assertRaisesRegex(A.TransportError,'session-protocol'):
            A.claude_record(LOCAL,sessions=sessions,alive=lambda p:True)
    def test_claude_socket_frame_matches_existing_protocol_no_history(self):
        sessions=self.root/'sessions';sock=str(self.root/'fixture.sock');record={'pid':123,'messagingSocketPath':sock}
        key=sessions/('123.'+hashlib.sha256(os.path.abspath(sock).encode()).hexdigest()+'.key')
        key.write_text(json.dumps({'peerToken':'SYNTHETIC_TEST_TOKEN'}))
        class Channel:
            data=None;closed=False
            def settimeout(self,n):self.timeout=n
            def connect(self,p):self.path=p
            def sendall(self,b):self.data=b
            def shutdown(self,n):pass
            def close(self):self.closed=True
        ch=Channel()
        with patch.dict(os.environ,{},clear=True):
            A.claude_send(record,'exact approval',sessions=sessions,socket_factory=lambda *a:ch,sleep=lambda n:None)
        auth,msg=map(json.loads,ch.data.splitlines())
        self.assertEqual(auth,{'type':'auth','token':'SYNTHETIC_TEST_TOKEN'})
        self.assertEqual(msg['priority'],'next');self.assertEqual(msg['msgV'],1)
        self.assertIn('exact approval',msg['message']['content']);self.assertTrue(ch.closed)
        self.assertIn('from-name="Mail (direct)"',msg['message']['content']);self.assertNotIn('Mailroom',msg['message']['content'])
        self.assertNotIn('from',msg)
    def framed(self,**kw):
        sessions=self.root/'sessions';sock=str(self.root/'fixture.sock');record={'pid':123,'messagingSocketPath':sock}
        (sessions/('123.'+hashlib.sha256(os.path.abspath(sock).encode()).hexdigest()+'.key')).write_text(json.dumps({'peerToken':'SYNTHETIC_TEST_TOKEN'}))
        class Channel:
            data=None
            def settimeout(self,n):pass
            def connect(self,p):pass
            def sendall(self,b):self.data=b
            def shutdown(self,n):pass
            def close(self):pass
        ch=Channel()
        with patch.dict(os.environ,{},clear=True):
            A.claude_send(record,'You have mail.',sessions=sessions,socket_factory=lambda *a:ch,sleep=lambda n:None,**kw)
        return json.loads(ch.data.splitlines()[1])
    def test_direct_ring_label_names_single_known_sender(self):
        for lanes in (('alpha',),['alpha','alpha'],{'alpha'}):
            with self.subTest(lanes=lanes):
                msg=self.framed(from_lanes=lanes);content=msg['message']['content']
                self.assertTrue(content.startswith('<cross-session-message from-name="Mail from alpha (direct)">\n'))
                for word in ('Mailroom','Bridge','bridge'):self.assertNotIn(word,content)
                self.assertEqual(msg['priority'],'next');self.assertNotIn('from',msg)
    def test_direct_ring_label_neutral_for_several_or_unknown_senders(self):
        # Not single, not a lane key, or not a trusted collection: never guessed.
        for lanes in (None,(),('alpha','beta'),'alpha',('Bad Lane',),('"><x',),('alpha\n',),(None,),('state',),(1,)):
            with self.subTest(lanes=lanes):
                content=self.framed(from_lanes=lanes)['message']['content']
                self.assertTrue(content.startswith('<cross-session-message from-name="Mail (direct)">\n'),content)
                self.assertNotIn('<x',content)
        self.assertIn('from-name="Mail (direct)"',self.framed()['message']['content'])  # default: unknown sender
    def test_direct_ring_label_steer_queue_and_ambiguous_write_unchanged(self):
        results=[]
        for mode in ('steer','queue'):
            sends=[]
            results.append(A.claude_ring(self.root,LOCAL,mode,'exact',1,resolver=lambda a:{'address':a},
                                         sender=lambda r,t,**k:sends.append((r,t,k)),from_lanes=('alpha',)))
            self.assertEqual(sends,[({'address':LOCAL},'exact',{'from_lanes':('alpha',)})])
        self.assertEqual(results,[{'path':'claude-socket','reason':'requested','fallback_count':0,'outcome':'submitted'}]*2)
        sends=[]
        def unknown(r,t,**k):sends.append(k);raise A.TransportError('socket-write-unknown')
        with self.assertRaisesRegex(A.TransportError,'socket-write-unknown'):
            A.claude_ring(self.root,LOCAL,'queue','exact',1,resolver=lambda a:{},sender=unknown,from_lanes=('alpha',))
        self.assertEqual(sends,[{'from_lanes':('alpha',)}])  # one send, no relabelled retry
    def test_bridge_fallback_never_stamps_a_direct_label(self):
        # The fallback is the staged relay commission; no direct send (so no direct label) here.
        text=self.ring_attempt();cold=lambda a:(_ for _ in ()).throw(A.TransportError('cold-target'))
        result=A.claude_ring(self.root,LOCAL,'queue',text,1,resolver=cold,sender=self.no_effect,from_lanes=('alpha',))
        self.assertEqual(result,{'path':'claude-bridge','reason':'cold-target','fallback_count':1,'outcome':'submitted'})
        self.assertEqual(A.relay.publish_reserved(self.root,'alpha'),'published')
        [note]=(self.root/'inbox/bridge-claude').iterdir();body=note.read_text()
        self.assertIn('From: Mail transport\n',body);self.assertNotIn('(direct)',body)
    def test_dispatched_direct_ring_is_neutral_and_keeps_ledger_and_receipt(self):
        # The dispatcher passes no sender to the adapter (a note's From: line is note content),
        # so its direct ring is neutral even when the only note names a sender.
        import io
        import mail_cli as M
        import mail_dispatch as D
        for p in ('inbox/alpha','inbox/sent/alpha','inbox/state'):(self.root/p).mkdir(parents=True,exist_ok=True)
        M.send(self.root,'alpha','beta','topic','synthetic body')
        seen=[]
        def send(record,text,**k):seen.append((text,A.direct_label(k.get('from_lanes'))))
        root=self.root
        class Adapter:
            max_ring_bytes=24*1024
            def ring(self,address,mode,text,attempt):
                report=A.claude_ring(root,address,mode,text,attempt,resolver=lambda a:{'address':a},sender=send)
                return {**D.transport_report(report),'outcome':'returned-zero'}
        lane=D.dispatch(self.root,lane='alpha',adapter_factory=lambda *a:Adapter())['lanes'][0]
        [item]=lane['attempts']
        self.assertEqual((item['mode'],item['ring'],item['path'],item['submission']),('queue',1,'claude-socket','submitted'))
        self.assertEqual(len(seen),1);self.assertTrue(seen[0][0].endswith(' --ring 1'));self.assertEqual(seen[0][1],'Mail (direct)')
        self.assertEqual([json.loads(e['detail']).get('path') for e in self.ledger('ring-outcome')],['claude-socket'])
        self.assertEqual(len(self.ledger('ring-attempt')),1)
        M.next_mail(self.root,'alpha',7,'claude',LOCAL,io.BytesIO(),ring=1)
        self.assertEqual(list((self.root/'inbox/alpha').iterdir()),[])
        self.assertEqual(len(list((self.root/'inbox/sent/alpha').iterdir())),1)  # archive receipt
        self.assertNotIn('Mail (direct)',(self.root/'inbox/mail-ledger.tsv').read_text())
    def test_bounds_refuse_before_any_effect(self):
        with self.assertRaises(A.TransportError):A.codex_ring(self.root,ID,'queue','x'*(A.TEXT_LIMIT+1),1,runner=lambda *a,**kw:self.fail('effect'))
        for address in ('--bad','wrong',ID+';open'):
            with self.assertRaises(A.TransportError):A.validate(address,'queue','x',1,'codex')
    def test_process_timeout_reaps_direct_child(self):
        with patch.object(A.config,'fixture_guard',return_value=False), patch.object(A.subprocess,'run',side_effect=subprocess.TimeoutExpired('fixture-mock',.05)) as called:
            with self.assertRaisesRegex(A.TransportError,'process-timeout'):
                A.run(['fixture-mock'],timeout=.05)
        self.assertEqual(called.call_count,1)
if __name__=='__main__':unittest.main()
