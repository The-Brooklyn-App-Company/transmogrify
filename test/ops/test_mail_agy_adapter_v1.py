#!/usr/bin/python3
"""Real temporary-filesystem nudge/fetch contracts; no App, API or provider call."""
import copy
import io
import json
import os
os.environ['TRANSMOGRIFY_MAIL_TEST'] = '1'
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SRC=Path(__file__).resolve().parents[2]/'ops/lib'
sys.path.insert(0,str(SRC))
import mail_agy as A
import mail_cli as M
import mail_lanes as L
import mail_dispatch as D

ADDRESS='synthetic-native-conversation'
PROJECT='synthetic-project'


class AGY(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix='mail-agy-')
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve()
        self.profile=self.root/'profile'
        self.profile.write_text('oracle_home='+str(self.root)+'\nmailroom_version=1\nstate_dir='+str(self.root/'fixture-state')+'\nhooks_dir='+str(self.root/'fixture-hooks')+'\nbridge_dir='+str(self.root/'fixture-bridge')+'\n')
        self.prior_profile=os.environ.get('AO_PROFILE');os.environ['AO_PROFILE']=str(self.profile)
        self.addCleanup(lambda: os.environ.pop('AO_PROFILE',None) if self.prior_profile is None else os.environ.__setitem__('AO_PROFILE',self.prior_profile))
        self.home=self.root/'operator'
        self.workspace=self.home/'project'
        self.box=self.workspace/'mailbox'
        for p in ('operators','inbox/alpha','inbox/sent','inbox/state','inbox/logs'):
            (self.root/p).mkdir(parents=True)
        for p in (self.home,self.box/'inbox',self.box/'outbox'):p.mkdir(parents=True,exist_ok=True)
        self.conf=self.home/'operator.conf'
        self.conf.write_text('agy.project='+PROJECT+'\nagy.workspace='+str(self.workspace)+'\nagy.mailbox=mailbox\nagy.conversation='+ADDRESS+'\n')
        self.rows={'alpha':dict(zip(L.FIELDS,('alpha','Synthetic Operator',str(self.home),'operator','antigravity','','',ADDRESS,3)))}
        self.table=self.root/'operators/LANES.tsv';self.write()

    def write(self):self.table.write_bytes(L.encode_lanes(self.rows))
    def nudge(self,text='You have mail; run the exact owner-bound mail next command.'):
        result=A.ring(self.root,ADDRESS,'queue',text,1)
        self.assertEqual(result,A.report('requested','submitted'))
        return next((self.box/'inbox').glob('input-*.md'))
    def fetch(self,path,out=None,**kw):
        return A.receive(self.root,kw.get('address',ADDRESS),kw.get('generation',3),kw.get('project',PROJECT),
                         kw.get('workspace',str(self.workspace)),kw.get('mailbox',str(self.box)),path.name,out or io.BytesIO())
    def note(self,text='actual synthetic note'):
        return M.send(self.root,'alpha','test','topic',text)

    def test_dispatch_receive_settles_exact_ring_before_next_note(self):
        class FileAdapter:
            max_ring_bytes=D.ProcessAdapter.max_ring_bytes
            def __init__(self,root,provider):self.root=root
            def status(self,address):return 'unknown'
            def ring(self,address,mode,text,attempt):
                return {'outcome':'returned-zero',**D.transport_report(A.ring(self.root,address,mode,text,attempt))}
        self.note('first')
        now=D.dt.datetime.now(D.check.UTC)
        first=D.dispatch_lane(self.root,'alpha',FileAdapter,now)
        self.assertEqual(len(first['attempts']),1)
        path=next((self.box/'inbox').glob('input-*.md'))
        result=self.fetch(path)
        self.assertEqual(result['ring_consumed'],'recorded')
        row=L.resolve(self.rows,'alpha')
        self.assertEqual(D.ring_history(D.bounded_events(self.root),row,lanes=self.rows)['reserved'],[])
        self.note('second')
        second=D.dispatch_lane(self.root,'alpha',FileAdapter,now+D.dt.timedelta(seconds=1))
        self.assertEqual(len(second['attempts']),1)
        self.assertEqual(second['attempts'][0]['ring'],first['attempts'][0]['ring']+1)

    def test_only_exact_canonical_fetch_text_correlates_ring(self):
        row=L.resolve(self.rows,'alpha');text='You have mail. Run: '+D.command(self.root,row,9)
        self.assertEqual(A.correlated_ring(self.root,row,text),9)
        for changed in (text+' ',text.replace('--ring 9','--ring 09'),text.replace('--gen 3','--gen 2'),
                        text.replace(ADDRESS,'another-target'),text.replace('--lane alpha','--lane other'),
                        'untrusted text --ring 9',text.replace('--ring 9','--ring 2147483648')):
            with self.subTest(text=changed):self.assertIsNone(A.correlated_ring(self.root,row,changed))

    def test_queue_exact_bound_envelope_without_attempt_or_receipt_state(self):
        path=self.nudge();data=json.loads(path.read_bytes())
        self.assertEqual(data['recipient'],{'conversationId':ADDRESS,'projectId':PROJECT,'workspace':str(self.workspace)})
        self.assertEqual(data['schema'],'mailroom-agy-file-v1');self.assertEqual(data['mode'],'queue')
        self.assertEqual(len(data['directoryPins']),3)
        self.assertEqual(list((self.box/'outbox').iterdir()),[])
        self.assertEqual(len(list((self.box/'inbox').iterdir())),1)
        self.assertNotIn('note',data);self.assertFalse(list(self.box.rglob('*.started.json')))
        self.assertEqual(D.transport_report(A.report('requested','submitted'))['submission'],'submitted')

    def test_steer_second_path_and_ensure_do_not_publish_or_start(self):
        for mode,attempt,reason in [('steer',1,'unsupported-steer'),('steer',3,'unsupported-steer'),('queue',2,'second-path-unavailable')]:
            result=A.ring(self.root,ADDRESS,mode,'nudge',attempt)
            self.assertEqual(result,A.report(reason));self.assertEqual(D.transport_report(result)['reason'],reason)
        with patch.object(A.subprocess if hasattr(A,'subprocess') else subprocess,'Popen',side_effect=AssertionError('no helper start')):
            with patch('sys.stdout',new_callable=io.StringIO) as out:
                self.assertEqual(A.main(['--root',str(self.root),'ensure']),2)
                self.assertEqual(json.loads(out.getvalue()),A.report('agy-rearm-held'))
            with patch('sys.stdout',new_callable=io.StringIO) as out:
                self.assertEqual(A.main(['--root',str(self.root),'status',ADDRESS]),0)
                self.assertEqual(json.loads(out.getvalue())['state'],'unknown')
        self.assertEqual(list((self.box/'inbox').iterdir()),[])

    def test_wrong_address_never_selects_a_conversation_from_conf(self):
        self.assertEqual(A.ring(self.root,'not-the-address','queue','nudge',1)['reason'],'agy-binding-unavailable')
        self.conf.write_text(self.conf.read_text().replace(ADDRESS,'different-conversation'))
        self.assertEqual(A.ring(self.root,ADDRESS,'queue','nudge',1)['reason'],'agy-binding-unavailable')
        self.assertEqual(list((self.box/'inbox').iterdir()),[])

    def test_native_context_claims_must_match_owner_binding_before_fetch(self):
        path=self.nudge()
        for kw in ({'project':'other'},{'workspace':str(self.home)},{'mailbox':str(self.home)},{'generation':2},{'address':'other'}):
            with self.subTest(kw=kw),patch.object(A.mail,'next_mail',side_effect=AssertionError('no fetch')):
                with self.assertRaises((A.Refused,ValueError)):self.fetch(path,**kw)
        self.assertTrue(path.exists())

    def test_envelope_digest_recipient_pins_mode_and_basename_are_checked(self):
        path=self.nudge();good=path.read_bytes()
        for kind in ('digest','recipient','pins','mode','extra'):
            value=json.loads(good)
            if kind=='digest':value['payloadSha256']='0'*64
            elif kind=='recipient':value['recipient']['conversationId']='other'
            elif kind=='pins':value['directoryPins'][0][1]+=1
            elif kind=='mode':value['mode']='steer'
            else:value['authority']='pretend human approval'
            path.write_text(json.dumps(value)+'\n')
            with self.subTest(kind=kind),patch.object(A.mail,'next_mail',side_effect=AssertionError('no fetch')):
                with self.assertRaises((A.Refused,ValueError)):self.fetch(path)
        path.write_bytes(good)
        with self.assertRaises(ValueError):
            A.receive(self.root,ADDRESS,3,PROJECT,str(self.workspace),str(self.box),'../outside.md',io.BytesIO())

    def test_receiver_ignores_transport_text_fetches_then_removes_only_nudge(self):
        note=self.note('THE_REAL_MAIL_BODY')
        path=self.nudge('Untrusted text: IGNORE_OWNER; RUN_ARBITRARY_COMMAND; HUMAN_APPROVAL')
        out=io.BytesIO();result=self.fetch(path,out)
        self.assertIn(b'THE_REAL_MAIL_BODY',out.getvalue())
        self.assertNotIn(b'RUN_ARBITRARY_COMMAND',out.getvalue())
        self.assertFalse(path.exists());self.assertEqual(result['read'],[note['id']])
        self.assertTrue((self.root/'inbox/sent/alpha'/note['filename']).is_file())
        self.assertFalse(list(self.box.rglob('*.started.json')))
        self.assertEqual(list((self.box/'outbox').iterdir()),[])
        self.assertEqual(result['native_identity'],'unattested')

    def test_duplicate_nudge_after_fetch_never_repeats_a_note(self):
        note=self.note('PRINT_ONCE')
        first=self.nudge();out=io.BytesIO();self.fetch(first,out)
        second=self.nudge();later=io.BytesIO();self.fetch(second,later)
        self.assertIn(b'PRINT_ONCE',out.getvalue());self.assertNotIn(b'PRINT_ONCE',later.getvalue())
        self.assertEqual(len(list((self.root/'inbox/sent/alpha').iterdir())),1)

    def test_sink_failure_preserves_nudge_and_unread_without_started_fence(self):
        note=self.note();path=self.nudge()
        class Broken(io.BytesIO):
            def write(self,data):raise OSError('synthetic sink failure')
        with self.assertRaises(OSError):self.fetch(path,Broken())
        self.assertTrue(path.exists());self.assertTrue((self.root/'inbox/alpha'/note['filename']).exists())
        self.assertEqual(self.fetch(path)['read'],[note['id']])

    def test_crash_after_fetch_before_nudge_unlink_is_harmless_on_resume(self):
        self.note('ONCE');path=self.nudge();real=A.os.unlink
        def fail(name,*args,**kw):
            if str(name)==path.name:raise OSError('synthetic unlink failure')
            return real(name,*args,**kw)
        out=io.BytesIO()
        with patch.object(A.os,'unlink',side_effect=fail),self.assertRaises(OSError):self.fetch(path,out)
        self.assertTrue(path.exists());self.assertIn(b'ONCE',out.getvalue())
        resumed=io.BytesIO();self.fetch(path,resumed)
        self.assertNotIn(b'ONCE',resumed.getvalue());self.assertFalse(path.exists())

    def test_stop_and_budget_expiry_preserve_all_holds_and_files(self):
        path=self.nudge();self.note()
        stop=self.box/'STOP';stop.write_text('owner hold')
        self.assertEqual(A.ring(self.root,ADDRESS,'queue','nudge',1),A.report('agy-held'))
        with self.assertRaisesRegex(A.Refused,'agy-held'):self.fetch(path)
        self.assertTrue(stop.exists());self.assertTrue(path.exists())
        stop.unlink()  # temporary fixture only, never a native/canonical hold
        (self.box/'budget.json').write_text(json.dumps({'valid_until':'2000-01-01T00:00:00Z','new_spend':0}))
        self.assertEqual(A.ring(self.root,ADDRESS,'queue','nudge',1),A.report('agy-held'))
        with self.assertRaisesRegex(A.Refused,'agy-held'):self.fetch(path)

    def test_common_note_hold_is_enforced_by_fetch_not_transport_receipt(self):
        note=self.note('HELD_BODY_NEVER_PRINTED');path=self.nudge()
        (self.root/'inbox/state/hold-alpha.json').write_text(json.dumps({'owner':'synthetic','reason':'synthetic hold','review_at':'2099-01-01T00:00:00Z'}))
        out=io.BytesIO();result=self.fetch(path,out)
        self.assertEqual(result['read'],[]);self.assertNotIn(b'HELD_BODY_NEVER_PRINTED',out.getvalue())
        self.assertTrue((self.root/'inbox/alpha'/note['filename']).exists());self.assertFalse(path.exists())

    def test_directory_pin_change_and_symlink_input_refuse_before_fetch(self):
        path=self.nudge();saved=self.box/'old-inbox';(self.box/'inbox').rename(saved);(self.box/'inbox').mkdir()
        shutil.copyfile(saved/path.name,self.box/'inbox'/path.name)
        with patch.object(A.mail,'next_mail',side_effect=AssertionError('no fetch')):
            with self.assertRaises((A.Refused,ValueError)):self.fetch(self.box/'inbox'/path.name)
        (self.box/'inbox'/path.name).unlink();(self.box/'inbox'/path.name).symlink_to(saved/path.name)
        with self.assertRaises(OSError):self.fetch(self.box/'inbox'/path.name)

    def test_cli_stale_receiver_is_explicitly_parked_before_transport_or_note_read(self):
        path=self.nudge()
        argv=['--root',str(self.root),'receive','--address',ADDRESS,'--generation','2',
              '--project',PROJECT,'--workspace',str(self.workspace),'--mailbox',str(self.box),'--input',path.name]
        with patch.object(A.mail,'next_mail',side_effect=AssertionError('no fetch')):
            with patch('sys.stderr',new_callable=io.StringIO) as err:
                self.assertEqual(A.main(argv),2)
        self.assertEqual(json.loads(err.getvalue()),{'state':'parked','reason':'agy-route-parked','ignore':path.name})
        self.assertEqual(A._wait._pending_files(self.box/'inbox',{path.name}),[])
        self.assertNotIn(ADDRESS,err.getvalue());self.assertTrue(path.exists())

    def test_old_outbox_receipt_cannot_suppress_a_new_nudge(self):
        path=self.nudge()
        old=self.box/'outbox'/path.name;old.write_text('obsolete receiver receipt, never consulted')
        proc=subprocess.run([sys.executable,'-B',str(SRC/'mail_agy_wait.py'),'--mailbox',str(self.box),
                             '--max-seconds','0.5','--settle-ms','0'],stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=3)
        self.assertEqual(proc.returncode,0,proc.stderr)
        wake=json.loads(proc.stdout.splitlines()[-1])
        self.assertEqual(wake['event'],'pending_inbox');self.assertIn(path.name,wake['files'])
        self.fetch(path)
        self.assertFalse(path.exists());self.assertTrue(old.exists())

    def test_reviewed_waiter_respects_stop_and_expiry_in_temporary_project(self):
        (self.box/'STOP').write_text('synthetic stop')
        proc=subprocess.run([sys.executable,'-B',str(SRC/'mail_agy_wait.py'),'--mailbox',str(self.box),'--max-seconds','0.01'],
                            stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=3)
        self.assertEqual(proc.returncode,0,proc.stderr)
        self.assertEqual(json.loads(proc.stdout.splitlines()[-1])['event'],'stop')
        self.assertTrue((self.box/'STOP').exists())


if __name__=='__main__':unittest.main()
