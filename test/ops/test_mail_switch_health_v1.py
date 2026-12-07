#!/usr/bin/python3
"""Temporary source journeys only; no native switch or acceptance claim."""
import datetime as dt
import io
import os
os.environ['TRANSMOGRIFY_MAIL_TEST'] = '1'
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2]/'ops/lib'))
import mail_cli as M
import mail_lanes as L
import mail_switch as S
import mail_health as H
import mail_dispatch as D
import mail_metrics as A

NOW = dt.datetime(2020, 1, 2, 17, tzinfo=dt.timezone.utc)
CX = '22222222-2222-4222-8222-222222222222'
CL = 'local_11111111-1111-4111-8111-111111111111'
NEW = '33333333-3333-4333-8333-333333333333'


class Adapter:
    max_ring_bytes = 24576
    def __init__(self): self.state = 'idle'
    def status(self, address): return self.state
    def ring(self, *args): return 'returned-zero'


class Journey(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mail-switch-health-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.profile=self.root/'profile'
        self.profile.write_text('oracle_home='+str(self.root)+'\nmailroom_version=1\nstate_dir='+str(self.root/'fixture-state')+'\nhooks_dir='+str(self.root/'fixture-hooks')+'\nbridge_dir='+str(self.root/'fixture-bridge')+'\n')
        self.prior_profile=os.environ.get('AO_PROFILE');os.environ['AO_PROFILE']=str(self.profile)
        self.addCleanup(lambda: os.environ.pop('AO_PROFILE',None) if self.prior_profile is None else os.environ.__setitem__('AO_PROFILE',self.prior_profile))
        self.home = self.root / 'home'
        for p in ('inbox/alpha', 'inbox/sent/alpha', 'inbox/logs', 'inbox/state', 'operators', 'home'):
            (self.root/p).mkdir(parents=True)
        self.row = dict(zip(L.FIELDS, ('alpha', 'Alpha', str(self.home), 'operator', 'claude', CL, CX, 'agy-native', 1)))
        self.table = self.root/'operators/LANES.tsv'
        self.table.write_bytes(L.encode_lanes({'alpha': self.row}))
        self.git('init', '-q')
        (self.home/'NOTES.md').write_text('<!-- CURRENT-STATE:BEGIN -->\nSafe current handoff\n<!-- CURRENT-STATE:END -->\n'+'OLD HISTORY\n'*10000)
        self.git('add', 'NOTES.md')
        self.git('-c', 'user.name=Synthetic', '-c', 'user.email=synthetic@example.invalid', 'commit', '-qm', 'Save handoff')
        self.sha = self.git('rev-parse', 'HEAD').strip()
        self.rows = []
        self.adapter = Adapter()
        self.gates = []
    def git(self, *args):
        return subprocess.check_output(['git','-C',str(self.home),*args], stderr=subprocess.DEVNULL).decode()
    def tasks(self, lane, ready=False):
        return [r for r in self.rows if not ready or r['status'] == 'open']
    def gate(self, root, key, to): self.gates.append((key,to))
    def switch(self, **kwargs):
        args = dict(apply=True,handoff=self.sha,next_action='Continue existing synthetic task',now=NOW,
                    tasks=self.tasks,grants=self.gate)
        args.update(kwargs)
        return S.run_switch(self.root,'alpha','codex',**args)
    def fetch(self, gen=2, address=CX):
        return M.next_mail(self.root,'alpha',gen,'codex',address,io.BytesIO())
    def claimed(self, seconds=10):
        self.rows = [dict(id='t-existing',owner='alpha',status='working',claimed_by='alpha',hold=None,
                         claimed_at=(NOW+dt.timedelta(seconds=seconds)).isoformat())]
    def test_five_steps_require_pins_fetch_and_post_switch_claim(self):
        result = self.switch()
        self.assertEqual(result['steps'],['done','done','open','open','open'])
        self.assertEqual(L.resolve(L.read_lanes(self.table),'alpha')['generation'],2)
        self.assertEqual(list((self.root/'inbox/alpha').iterdir()),[])
        result = self.switch(marks=['old-pin=old unpinned observed','new-pin=new pinned observed','model-readback=gap:synthetic metadata only'])
        self.assertFalse(result['complete'])
        note = result['checklist']['note']; path = self.root/'inbox/alpha'/note['filename']
        text = path.read_text(); self.assertIn('same turn',text);self.assertIn('Continue existing synthetic task',text)
        self.assertNotIn('ACK',text)
        self.claimed();self.assertFalse(self.switch()['complete'])  # claim alone is not fetch
        self.fetch();self.assertTrue(self.switch()['complete'])
        self.assertEqual([r['id'] for r in self.switch()['checklist']['work']],['t-existing'])
    def test_old_generation_parks_without_payload_open(self):
        self.switch();M.send(self.root,'alpha','test','topic','PRIVATE',now=NOW)
        with patch.object(M,'emit',wraps=M.emit):
            result=M.next_mail(self.root,'alpha',1,'claude',CL,io.BytesIO())
        self.assertTrue(result['parked']);self.assertEqual(result['read'],[])
    def test_refused_gate_handoff_and_hold_leave_table_untouched(self):
        original=self.table.read_bytes()
        with self.assertRaises(ValueError): self.switch(grants=lambda *a: (_ for _ in ()).throw(ValueError('gate')))
        with self.assertRaises(ValueError): self.switch(handoff='a'*40)
        (self.root/'inbox/logs/hold-alpha').write_text('held')
        with self.assertRaises(ValueError): self.switch()
        self.assertEqual(self.table.read_bytes(),original)
        self.assertFalse(S.state_path(self.root,'alpha').exists())
    def test_grants_agy_unsupported_without_running_live_config(self):
        with self.assertRaisesRegex(ValueError,'unsupported'): S.gate(self.root,'alpha','antigravity')
    def test_dirty_or_uncommitted_handoff_refuses(self):
        (self.home/'NOTES.md').write_text('changed')
        with self.assertRaises(ValueError):self.switch()
    def test_dry_run_is_read_only_and_bad_marks_refuse_before_route(self):
        before=self.table.read_bytes()
        self.switch(apply=False)
        self.assertFalse(S.state_path(self.root,'alpha').exists())
        with self.assertRaises(ValueError):self.switch(marks=['ack=fake'])
        self.assertEqual(self.table.read_bytes(),before)
    def test_route_cas_resume_after_publish_before_state_update(self):
        real=L.publish_lanes
        def crash(*args,**kwargs):
            real(*args,**kwargs);raise OSError('crash')
        with patch.object(L,'publish_lanes',side_effect=crash):
            with self.assertRaises(OSError):self.switch()
        self.assertEqual(self.switch()['steps'][:2],['done','done'])
        self.assertEqual(L.read_lanes(self.table)['alpha']['generation'],2)
    def test_crash_after_switch_note_publish_never_duplicates(self):
        real=M.send
        def crash(*a,**kw):real(*a,**kw);raise OSError('crash')
        with patch.object(M,'send',side_effect=crash):
            with self.assertRaises(OSError):self.switch(marks=['old-pin=observed','new-pin=observed','model-readback=gap:synthetic metadata only'])
        self.assertEqual(len(list((self.root/'inbox/alpha').iterdir())),1)
        self.switch(now=NOW+dt.timedelta(seconds=30))
        self.assertEqual(len(list((self.root/'inbox/alpha').iterdir())),1)
    def test_crash_fetch_before_checklist_resume_does_not_resurrect(self):
        real=M.send
        def fetch_then_crash(*a,**kw):
            result=real(*a,**kw);self.fetch();raise OSError('crash')
        with patch.object(M,'send',side_effect=fetch_then_crash):
            with self.assertRaises(OSError):self.switch(marks=['old-pin=observed','new-pin=observed','model-readback=gap:synthetic metadata only'])
        self.claimed();self.assertTrue(self.switch()['complete'])
        self.assertEqual(list((self.root/'inbox/alpha').iterdir()),[])
        self.assertEqual(len(list((self.root/'inbox/sent/alpha').iterdir())),1)
    def test_reserved_collision_or_route_drift_refuses(self):
        token='20200102T170000Z-'+'a'*32
        M.send(self.root,'alpha','test','topic','first',now=NOW,reserved_identity=token)
        with self.assertRaisesRegex(ValueError,'collision'):
            M.send(self.root,'alpha','test','topic','other',now=NOW,reserved_identity=token)
        with self.assertRaisesRegex(ValueError,'route changed'):
            M.send(self.root,'alpha','test','topic','body',now=NOW,reserved_identity='20200102T170000Z-'+'b'*32,
                   route_claim={'generation':2,'provider':'codex','address':CX})
    def test_same_provider_new_address_is_same_switch_and_idle_ok_requires_no_tasks(self):
        self.switch(marks=['old-pin=observed','new-pin=observed','model-readback=gap:synthetic metadata only']);self.fetch()
        self.claimed();self.assertTrue(self.switch()['complete'])
        self.rows=[]
        result=self.switch(address=NEW,now=NOW+dt.timedelta(seconds=20),marks=['old-pin=observed','new-pin=observed','model-readback=gap:synthetic metadata only'])
        self.assertEqual(result['checklist']['to']['generation'],3)
        self.assertEqual(result['checklist']['to']['address'],NEW)
        self.fetch(gen=3,address=NEW)
        self.claimed(30)
        with self.assertRaises(ValueError):self.switch(address=NEW,marks=['idle-ok=no work'])
        self.rows=[]
        self.assertTrue(self.switch(address=NEW,marks=['idle-ok=owner confirmed no work'])['complete'])
    def health(self, **kwargs):
        args=dict(now=NOW+dt.timedelta(seconds=601),tasks=self.tasks,adapter_factory=lambda *a:self.adapter)
        args.update(kwargs)
        return H.health(self.root,**args)
    def test_health_open_switch_at_ten_minutes_unknown_size_without_pointer(self):
        self.switch()
        result=self.health();self.assertIn('switch-open-over-10m',[f['reason'] for f in result['findings']])
        self.assertEqual(result['observations'][0]['session_size'],'unknown-no-owner-supplied-pointer')
    def test_health_stat_only_size_is_info_and_activity_alert_dedup(self):
        self.claimed();session=self.root/'session.jsonl'
        with session.open('wb') as out:out.truncate(H.SIZE_LIMIT+1)
        os.utime(session,(NOW.timestamp()-H.INACTIVE_SECONDS-1,NOW.timestamp()-H.INACTIVE_SECONDS-1))
        real=os.open
        def guard(path,*a,**kw):
            self.assertNotEqual(Path(path),session);return real(path,*a,**kw)
        with patch.object(H.os,'open',side_effect=guard):
            result=self.health(session_files={'alpha':session},alarm=True)
            self.health(session_files={'alpha':session},alarm=True)
        self.assertEqual(len(result['findings']),1)
        self.assertIn('INFO-ONLY',result['observations'][0]['size_info'])
        self.assertEqual(len(list((self.root/'inbox/oracle').iterdir())),1)
        alias=self.root/'alias';alias.symlink_to(session)
        self.assertEqual(self.health(session_files={'alpha':alias})['observations'][0]['session_size'],'unknown-invalid-owner-pointer')
    def test_three_failed_firsts_one_degradation_note_zero_second_paths_unknown_latency(self):
        # A manual fetch does not settle unknown ordinary custody. One distinct urgent
        # steer may coexist with it; later urgency coalesces and each exact ack settles
        # only its own ring. These process failures do not prove native delivery failure.
        self.row['active_provider']='codex';self.row['generation']=2
        self.table.write_bytes(L.encode_lanes({'alpha':self.row}))
        failed={'outcome':'returned-nonzero','path':'none','reason':'unknown','fallback_count':0,'submission':'unavailable'}
        report=[failed]
        self.adapter.ring=lambda *a:dict(report[0])
        def mail(body,at,steer=False):
            sent=M.send(self.root,'alpha','test','topic',body,now=at,steer=steer)
            os.utime(self.root/'inbox/alpha'/sent['filename'],(at.timestamp(),at.timestamp()))
        def dispatch(at):
            return D.dispatch(self.root,lane='alpha',now=at,adapter_factory=lambda *a:self.adapter)['lanes'][0]
        for episode in range(3):
            at=NOW+dt.timedelta(seconds=episode*1000)
            mail('body',at)
            [first]=dispatch(at)['attempts']
            self.assertEqual(first['class'],'first');self.assertNotIn('custody',first)  # process failure: slot kept
            self.fetch()  # manual fetch without --ring is never an ack
            mail('urgent after manual fetch',at+dt.timedelta(seconds=90),steer=True)
            [urgent]=dispatch(at+dt.timedelta(seconds=120))['attempts']
            self.assertEqual((urgent['class'],urgent['mode']),('urgent','steer'))
            self.assertNotEqual(urgent['ring'],first['ring'])
            kept=dispatch(at+dt.timedelta(seconds=121))
            self.assertEqual((kept['attempts'],kept['reason']),([],'ring-lease-active'))
            M.next_mail(self.root,'alpha',2,'codex',CX,io.BytesIO(),ring=first['ring'])
            self.assertEqual(dispatch(at+dt.timedelta(seconds=122))['attempts'],[])
            M.next_mail(self.root,'alpha',2,'codex',CX,io.BytesIO(),ring=urgent['ring'])
        self.assertEqual(len(list((self.root/'inbox/oracle').iterdir())),1)
        # Proven refused-before-write firsts are freed custody, not degradation or a second path.
        report[0]={**failed,'reason':'helper-unavailable'}
        at=NOW+dt.timedelta(seconds=3000)
        mail('refused',at)
        [first]=dispatch(at)['attempts'];self.assertEqual(first['custody'],'not-sent')
        self.assertEqual(dispatch(at+dt.timedelta(seconds=30))['reason'],'not-sent-retry-cooldown')
        [retry]=dispatch(at+dt.timedelta(seconds=61))['attempts']
        self.assertEqual((retry['class'],retry['custody']),('first','not-sent'))
        self.assertEqual(len(list((self.root/'inbox/oracle').iterdir())),1)
        summary=M.status(self.root,lane='alpha',now=at+dt.timedelta(seconds=62))
        codex=summary['provider_summary']['codex']
        # Each urgent attempt follows a manual fetch, so it opens a new observed
        # episode without representing a fallback path or native consumption.
        self.assertEqual((codex['first_episodes'],codex['second_path_attempts'],codex['urgent_attempts']),(7,0,3))
        self.assertEqual(codex['process_outcomes'],{'returned-nonzero':8})
        self.assertIsNone(codex['degradation'])
        self.assertEqual(summary['ring_to_read_latency'],'unknown')
        self.assertTrue(all(r['read_at']=='unknown' for r in summary['notes']))
    def test_model_gap_is_explicit_and_held_or_blocked_work_never_idle_signal(self):
        result=self.switch(marks=['old-pin=observed','new-pin=observed'])
        self.assertEqual(result['steps'][2],'open')
        self.assertEqual(list((self.root/'inbox/alpha').iterdir()),[])
        self.claimed()
        self.rows[0]['hold']='owner hold'
        self.assertFalse(any(f['reason']=='session-file-inactive-with-ready-or-working-owned-tasks' for f in self.health()['findings']))
        self.rows[0]['hold']=None;self.rows[0]['status']='blocked'
        self.assertFalse(any(f['reason']=='session-file-inactive-with-ready-or-working-owned-tasks' for f in self.health()['findings']))
        self.rows[0]['status']='working'
        (self.root/'inbox/logs/hold-alpha').write_text('owner=oracle\nreason=held\nreview_at=2020-01-01T00:00:00Z\n')
        with patch.object(self.adapter,'status',side_effect=AssertionError('held adapter must not be called')):
            result=self.health()
        self.assertFalse(any(f['reason']=='session-file-inactive-with-ready-or-working-owned-tasks' for f in result['findings']))
        self.assertEqual(result['observations'][0]['state'],'unknown')

    def test_unknown_adapter_stale_file_infers_inactivity_recent_and_holds_suppress(self):
        self.adapter.state='unknown';self.claimed()
        session=self.root/'activity.jsonl';session.write_bytes(b'not opened')
        stale=NOW.timestamp()-H.INACTIVE_SECONDS-1
        os.utime(session,(stale,stale))
        real=os.open
        def guard(path,*a,**kw):
            self.assertNotEqual(Path(path),session);return real(path,*a,**kw)
        with patch.object(H.os,'open',side_effect=guard):
            result=self.health(session_files={'alpha':session})
        reasons=[r['reason'] for r in result['findings']]
        reason='session-file-inactive-with-ready-or-working-owned-tasks'
        self.assertIn(reason,reasons)
        item=next(r for r in result['findings'] if r['reason']==reason)
        self.assertIn('no session-file activity for ',item['inference'])
        self.assertIn('not native busy/idle',item['inference'])
        self.assertEqual(result['observations'][0]['state'],'unknown')
        os.utime(session,(NOW.timestamp(),NOW.timestamp()))
        self.assertNotIn(reason,[r['reason'] for r in self.health(session_files={'alpha':session})['findings']])
        os.utime(session,(stale,stale));self.rows[0]['status']='parked'
        self.assertNotIn(reason,[r['reason'] for r in self.health(session_files={'alpha':session})['findings']])
        self.rows[0]['status']='working';self.rows[0]['hold']='held task'
        self.assertNotIn(reason,[r['reason'] for r in self.health(session_files={'alpha':session})['findings']])
        self.rows[0]['hold']=None
        (self.root/'inbox/logs/hold-alpha').write_text('held lane')
        self.assertNotIn(reason,[r['reason'] for r in self.health(session_files={'alpha':session})['findings']])

    def test_missing_or_ambiguous_session_pointer_is_unknown_not_healthy(self):
        self.claimed();result=self.health()
        self.assertFalse(result['ok'])
        self.assertIn('session-activity-evidence-unavailable',[r['reason'] for r in result['findings']])
        session=self.root/'activity.jsonl';session.write_bytes(b'not opened')
        result=self.health(session_files={'alpha':session,'other':session})
        self.assertFalse(result['ok'])
        self.assertEqual(result['observations'][0]['session_activity'],'unknown-invalid-or-ambiguous-owner-pointer')

    def test_primary_oracle_switch_is_refused_without_holder_or_route_effect(self):
        self.row['role']='oracle';self.table.write_bytes(L.encode_lanes({'alpha':self.row}))
        before=self.table.read_bytes()
        with self.assertRaisesRegex(ValueError,'only operator lanes switch'):
            self.switch()
        self.assertEqual(self.table.read_bytes(),before)
        self.assertFalse(S.state_path(self.root,'alpha').exists())

    def test_status_ledger_bound_has_no_unbounded_fallback(self):
        (self.root/'inbox/mail-ledger.tsv').write_bytes(b'x'*(D.LEDGER_LIMIT+1))
        with self.assertRaisesRegex(ValueError,'ledger-evidence-gap'):M.status(self.root)


if __name__=='__main__':unittest.main()
