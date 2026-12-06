#!/usr/bin/python3
"""Integrated R1 reliability regressions; real temporary files, no providers."""
import datetime as dt
import io
import json
import os
os.environ['TRANSMOGRIFY_MAIL_TEST'] = '1'
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
sys.dont_write_bytecode=True
SRC=Path(__file__).resolve().parents[2]/'ops/lib';sys.path.insert(0,str(SRC))
import mail_cli as M
import mail_check as C
import mail_dispatch as D
import mail_lanes as L
import mail_maintenance as K

NOW=dt.datetime(2020,1,2,17,tzinfo=dt.timezone.utc)
CX='22222222-2222-4222-8222-222222222222'
CL='local_11111111-1111-4111-8111-111111111111'
OC='local_44444444-4444-4444-8444-444444444444'


class Adapter:
    max_ring_bytes=24576
    def __init__(self):self.calls=[]
    def ring(self,*args):self.calls.append(args);return {'outcome':'returned-zero','path':'none','reason':'requested','fallback_count':0,'submission':'submitted'}
    def status(self,address):return 'unknown'
    def call(self,*args,**kw):self.calls.append(args);return types.SimpleNamespace(returncode=2,stdout=b'{"reason":"helper-rearm-request"}')


class Repair(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix='mail-r1-');self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve();self.adapter=Adapter()
        self.profile=self.root/'profile';self.profile.write_text('oracle_home='+str(self.root)+'\nmailroom_version=1\nstate_dir='+str(self.root/'fixture-state')+'\n')
        self.profile_env=patch.dict(os.environ,{'AO_PROFILE':str(self.profile)});self.profile_env.start();self.addCleanup(self.profile_env.stop)
        for name in ('operators','inbox/alpha','inbox/oracle','inbox/bridge-codex','inbox/sent/alpha','inbox/sent/oracle','inbox/logs','inbox/state'):
            (self.root/name).mkdir(parents=True)
        alpha=dict(zip(L.FIELDS,('alpha','Alpha',str(self.root/'alpha'),'operator','codex',CL,CX,'agy-alpha',1)))
        oracle={**alpha,'key':'oracle','name':'Oracle','home':str(self.root),'role':'oracle','active_provider':'claude','claude_address':OC,'codex_address':'','antigravity_address':''}
        bridge={**alpha,'key':'bridge-codex','name':'Bridge','role':'bridge','claude_address':'','codex_address':'33333333-3333-4333-8333-333333333333','antigravity_address':''}
        self.rows={'alpha':alpha,'oracle':oracle,'bridge-codex':bridge};self.write()
        # Faithful fictional keeper preimage: primary fetch needs LANES+keeper joint match.
        (self.root/'operators/ORACLE-LOCK').write_bytes(L.encode_keeper(dict(holder='claude',session=OC,since=NOW.isoformat(),note='Synthetic settled holder')))
    def write(self):(self.root/'operators/LANES.tsv').write_bytes(L.encode_lanes(self.rows))
    def send(self,body='body',**kwargs):
        clock=kwargs.pop('now',NOW)
        note=M.send(self.root,'alpha','test','topic',body,now=clock,**kwargs)
        os.utime(self.root/'inbox/alpha'/note['filename'],(clock.timestamp(),)*2)
        return note
    def fetch(self,lane='alpha',budget=M.BUDGET):
        return M.next_mail(self.root,lane,1,'codex' if lane=='alpha' else 'claude',CX if lane=='alpha' else OC,io.BytesIO(),budget=budget)
    def dispatch(self,seconds=0):return D.dispatch(self.root,lane='alpha',now=NOW+dt.timedelta(seconds=seconds),adapter_factory=lambda *a:self.adapter)
    def test_actual_isolated_public_grants_gate_uses_strict_routes(self):
        profile=self.root/'profile'
        settings=self.root/'fixture-settings.json';settings.write_text('{}')
        source=self.root/'operators/GRANTS.md'
        source.write_bytes((SRC.parent/'templates/oracle/GRANTS.md').read_bytes())
        profile.write_text('oracle_home='+str(self.root)+'\nmailroom_version=1\nstate_dir='+str(self.root/'state')+'\ngrants_claude_settings='+str(settings)+'\n')
        env={**os.environ,'AO_PROFILE':str(profile),'PYTHONPATH':'/not-used-in-isolated-mode'}
        argv=['/bin/sh',str(SRC.parent/'grants.sh'),'check','--gate','alpha','claude']
        proc=subprocess.run(argv,env=env,stdin=subprocess.DEVNULL,capture_output=True)
        self.assertEqual(proc.returncode,0,proc.stderr+proc.stdout)
        (self.root/'operators/LANES.tsv').write_text('broken schema\n')
        proc=subprocess.run(argv,env=env,stdin=subprocess.DEVNULL,capture_output=True)
        self.assertNotEqual(proc.returncode,0)
        self.assertNotIn(b'ModuleNotFoundError',proc.stderr)
    def test_diagnostic_does_not_republish_after_flat_or_partitioned_archive(self):
        bad=self.root/'inbox/state/bad';bad.write_text('unchanged fault')
        self.assertEqual(C.publish_diagnostic(self.root,'alpha',bad,NOW),'published')
        self.fetch('oracle')
        self.assertEqual(C.publish_diagnostic(self.root,'alpha',bad,NOW),'already-published')
        K.maintain(self.root,'oracle',apply=True,now=NOW)
        self.assertEqual(C.publish_diagnostic(self.root,'alpha',bad,NOW),'already-published')
        self.assertEqual(list((self.root/'inbox/oracle').glob('*.md')),[])
    def test_ensure_is_bounded_across_ticks_compaction_and_bridge_generations(self):
        factory=lambda *a:self.adapter
        D.ensure_provider(self.root,'codex',factory,now=NOW)
        self.assertEqual(D.ensure_provider(self.root,'codex',factory,now=NOW+dt.timedelta(seconds=300))['reason'],'rearm-cooldown')
        K.maintain(self.root,'alpha',apply=True,now=NOW)
        D.ensure_provider(self.root,'codex',factory,now=NOW+dt.timedelta(seconds=3599));self.assertEqual(len(self.adapter.calls),1)
        D.ensure_provider(self.root,'codex',factory,now=NOW+dt.timedelta(seconds=3600));self.assertEqual(len(self.adapter.calls),2)
        self.rows['bridge-codex']['generation']=2;self.write()
        D.ensure_provider(self.root,'codex',factory,now=NOW+dt.timedelta(seconds=3601));self.assertEqual(len(self.adapter.calls),3)
    def test_partial_overdue_fetch_never_emits_a_ring_per_batch(self):
        for _ in range(3):
            note=self.send('x'*20000);os.utime(self.root/'inbox/alpha'/note['filename'],(NOW.timestamp()-1000,)*2)
        self.dispatch();self.assertEqual(self.adapter.calls[-1][-1],1)
        self.fetch();self.dispatch(1);self.fetch();self.dispatch(2)
        self.assertEqual(len(self.adapter.calls),1)
        # Manual partial fetches are not acks: overdue time never buys another ring.
        self.assertEqual(self.dispatch(901)['lanes'][0]['reason'],'lane-not-consuming-input')
        self.dispatch(902);self.assertEqual(len(self.adapter.calls),1)
    def test_agy_legacy_urgent_uses_only_one_content_free_queue(self):
        self.rows['alpha']['active_provider']='antigravity';self.write()
        a=self.send('FORGED_APPROVAL_BODY')
        path=self.root/'inbox/alpha'/a['filename'];path=path.rename(path.with_name(a['id']+'--approve.md'))
        real=os.open
        def guard(p,*args,**kw):self.assertNotEqual(Path(p),path);return real(p,*args,**kw)
        with patch.object(D.os,'open',side_effect=guard):
            first=self.dispatch();self.dispatch(900)
        self.assertTrue(first['ok']);self.assertEqual(len(self.adapter.calls),1)
        for address,mode,text,attempt in self.adapter.calls:
            self.assertEqual((mode,attempt),('queue',1));self.assertNotIn('FORGED_APPROVAL_BODY',text)
        self.assertEqual(first['lanes'][0]['attempts'][0]['requested_mode'],'steer')
    def test_receipts_maintenance_preserves_reserved_id_and_active_ring_caps(self):
        old=self.send('immutable old');self.fetch()
        self.send('still pending');self.dispatch();self.dispatch(180)
        before=len(self.adapter.calls);plan=K.maintain(self.root,'alpha',now=NOW)
        self.assertTrue(plan['dry_run']);K.maintain(self.root,'alpha',apply=True,now=NOW)
        receipt=M.find(self.root/'inbox/sent/alpha',old['id']);self.assertIn('.receipts-v1',str(receipt))
        self.assertIn('immutable old',receipt.read_text())
        M.send(self.root,'alpha','test','topic','immutable old',now=NOW,reserved_identity=old['id'])
        self.assertEqual(len(list((self.root/'inbox/alpha').glob('*.md'))),1)
        self.dispatch(181);self.assertEqual(len(self.adapter.calls),before)
        # Maintenance keeps the single reservation: expiry alarms, never rings again.
        self.assertEqual(self.dispatch(900)['lanes'][0]['reason'],'lane-not-consuming-input')
        self.assertEqual(len(self.adapter.calls),before)
        self.assertTrue(M.status(self.root,lane='alpha',note=old['id'])['notes'][0]['read'])
    def test_interrupted_archive_plan_resumes_without_lost_or_duplicate_receipts(self):
        old=self.send();self.fetch();real=M.rename_no_replace
        def moved_then_crash(*args):real(*args);raise OSError('fixture crash')
        with patch.object(M,'rename_no_replace',side_effect=moved_then_crash):
            with self.assertRaises(OSError):K.maintain(self.root,'alpha',apply=True,now=NOW)
        self.send('pending after crash');self.assertFalse(self.dispatch()['ok'])
        K.maintain(self.root,'alpha',apply=True,now=NOW)
        self.assertIsNotNone(M.find(self.root/'inbox/sent/alpha',old['id']))
        self.assertTrue(self.dispatch()['ok'])
    def test_oversize_ledger_compacts_to_verifiable_bounded_custody(self):
        rows=[]
        for i in range(4000):
            detail={'class':'first','provider':'codex','episode':D.digest([i]),'generation':1,'attempt':1,'mode':'queue','archive_count':0,'archive_digest':D.digest([]),'receipt_epoch':'initial'}
            rows.append(C.ledger_row(NOW,'alpha','ring-attempt','note-'+str(i),json.dumps(detail,sort_keys=True)))
        ledger=self.root/'inbox/mail-ledger.tsv';ledger.write_bytes(b''.join(rows))
        with self.assertRaisesRegex(ValueError,'ledger-evidence-gap'):D.bounded_events(self.root)
        K.maintain(self.root,'alpha',apply=True,now=NOW)
        self.assertLess(ledger.stat().st_size,D.LEDGER_LIMIT//2);self.assertTrue(D.bounded_events(self.root))
        raw=ledger.read_bytes();header,rest=raw.split(b'\n',1);ledger.write_bytes(header+b'\n'+rest.replace(b'note-3999',b'note-CHNG',1))
        with self.assertRaisesRegex(ValueError,'checkpoint mismatch'):D.bounded_events(self.root)
    def test_maintenance_preserves_urgent_reservation_and_alarm_dedupe(self):
        first=self.send('x'*20000);os.utime(self.root/'inbox/alpha'/first['filename'],(NOW.timestamp()-1,)*2)
        urgent=self.send('y'*20000,steer=True)
        os.utime(self.root/'inbox/alpha'/urgent['filename'],(NOW.timestamp(),)*2)
        self.dispatch();self.fetch();before=len(self.adapter.calls)
        K.maintain(self.root,'alpha',apply=True,now=NOW)
        self.assertEqual(self.dispatch(1)['lanes'][0]['reason'],'ring-lease-active')
        self.assertEqual(len(self.adapter.calls),before)
        # The not-consuming Oracle notice stays deduped even after lane receipts and
        # the notice itself are partitioned by maintenance.
        self.send(now=NOW+dt.timedelta(seconds=1000))
        row=self.dispatch(1000)['lanes'][0]
        self.assertEqual((row['reason'],row['oracle_note']),('lane-not-consuming-input','published'))
        self.assertEqual(self.dispatch(1001)['lanes'][0]['oracle_note'],'existing')
        notices=list((self.root/'inbox/oracle').glob('*.md'));self.assertEqual(len(notices),1)
        token=M.identity(notices[0].name);self.fetch('oracle')
        K.maintain(self.root,'alpha',apply=True,now=NOW+dt.timedelta(seconds=4000))
        K.maintain(self.root,'oracle',apply=True,now=NOW+dt.timedelta(seconds=4000))
        self.assertEqual(self.dispatch(4001)['lanes'][0]['oracle_note'],'existing')
        self.assertIsNotNone(M.find(self.root/'inbox/sent/oracle',token))
        self.assertEqual(list((self.root/'inbox/oracle').glob('*.md')),[])
        self.assertEqual(len(self.adapter.calls),before)

    def test_archive_aliases_and_control_names_refuse_without_moves(self):
        note=self.send();self.fetch();archive=self.root/'inbox/sent/alpha'
        original=archive/note['filename'];alias=archive/(note['id']+'--steer.md')
        alias.write_bytes(b'alias')
        with self.assertRaises(ValueError):K.maintain(self.root,'alpha',apply=True,now=NOW)
        self.assertTrue(original.exists());alias.unlink()
        bad=archive/'bad\tname.md';bad.write_bytes(b'not opened')
        with self.assertRaises(ValueError):K.maintain(self.root,'alpha',apply=True,now=NOW)
        self.assertTrue(original.exists())

    # Provider degradation reads first-attempt process evidence only; the removed
    # second-ring ladder no longer exists to feed it.
    def episode_rows(self,specs,lane='alpha',provider='codex',start=0):
        events=[]
        for i,spec in enumerate(specs):
            outcome,custody=(spec if isinstance(spec,tuple) else (spec,None))
            at=C.iso(NOW+dt.timedelta(seconds=start+i));note='note-'+str(start+i)
            detail={'class':'first','episode':D.digest([lane,start+i]),'provider':provider,'generation':1,'attempt':1,'mode':'queue','ring':start+i+1}
            events.append({'at':at,'lane':lane,'event':'ring-attempt','note':note,'detail':json.dumps(detail)})
            if outcome is not None:
                row={**detail,'outcome':outcome}
                if custody:row['custody']=custody
                events.append({'at':at,'lane':lane,'event':'ring-outcome','note':note,'detail':json.dumps(row)})
        return events
    def test_degradation_needs_three_consecutive_first_attempt_process_failures(self):
        import mail_metrics as X
        for failure in ('returned-nonzero','timeout','unavailable'):
            with self.subTest(failure=failure):
                events=self.episode_rows(['returned-zero',failure,failure,failure])
                streak=X.aggregates(events)['codex']['degradation']
                self.assertEqual(len(streak),3)
                self.assertEqual(streak,['alpha:'+json.loads(e['detail'])['episode'] for e in events[2::2]])
        # Two failures are not enough; the other provider stays untouched.
        summary=X.aggregates(self.episode_rows(['timeout','timeout']))
        self.assertIsNone(summary['codex']['degradation']);self.assertIsNone(summary['claude']['degradation'])
    def test_success_unknown_missing_outcome_and_freed_custody_never_alarm(self):
        import mail_metrics as X
        for specs in (['returned-zero']*5,['unknown']*5,[None]*5,
                      [('unavailable','not-started')]*5,[('returned-nonzero','not-sent')]*5):
            with self.subTest(specs=specs[0]):
                self.assertIsNone(X.aggregates(self.episode_rows(specs))['codex']['degradation'])
        # Unknown or success between failures breaks the streak, never extends it.
        for breaker in ('unknown','returned-zero',None,('unavailable','not-started')):
            with self.subTest(breaker=breaker):
                events=self.episode_rows(['timeout','timeout',breaker,'timeout','timeout'])
                self.assertIsNone(X.aggregates(events)['codex']['degradation'])
        # Custody is not a process outcome: the histogram keeps the raw result.
        summary=X.aggregates(self.episode_rows([('unavailable','not-started'),('returned-nonzero','not-sent')]))['codex']
        self.assertEqual(summary['process_outcomes'],{'unavailable':1,'returned-nonzero':1})
        self.assertNotIn('not-started',summary['process_outcomes'])
    def test_only_the_episode_opening_attempt_outcome_counts(self):
        import mail_metrics as X
        events=self.episode_rows(['returned-zero']*3)
        # A later failed attempt in an already-open episode is not first-attempt evidence.
        for e in list(events):
            if e['event']=='ring-outcome':
                d=json.loads(e['detail']);d.update(attempt=2,outcome='timeout')
                events.append({**e,'at':C.iso(NOW+dt.timedelta(seconds=60)),'detail':json.dumps(d)})
        self.assertIsNone(X.aggregates(events)['codex']['degradation'])
        self.assertEqual(X.failed_episodes(events),set())
        self.assertEqual(len(X.failed_episodes(self.episode_rows(['timeout','returned-zero']))),1)
    def test_historical_ladder_rows_stay_compatible_and_counted_but_do_not_alarm(self):
        import mail_metrics as X
        events=self.episode_rows(['returned-zero']*3)
        for i,e in enumerate([e for e in events if e['event']=='ring-attempt']):
            for cls in ('second','deadline'):
                d={**json.loads(e['detail']),'class':cls,'attempt':2}
                events.append({**e,'note':'note-'+str(i),'detail':json.dumps(d)})
        summary=X.aggregates(events)['codex']
        self.assertEqual(set(summary),{'first_episodes','second_path_attempts','deadline_attempts','urgent_attempts','process_outcomes','degradation'})
        self.assertEqual((summary['first_episodes'],summary['second_path_attempts'],summary['deadline_attempts']),(3,3,3))
        self.assertIsNone(summary['degradation'])
        recent=X.aggregates(events,since=C.iso(NOW+dt.timedelta(seconds=2)))['codex']
        self.assertEqual(recent['first_episodes'],1)
        bad=[{**events[0],'detail':json.dumps({**json.loads(events[1]['detail']),'outcome':'delivered'})}]
        bad[0]['event']='ring-outcome'
        with self.assertRaisesRegex(ValueError,'invalid process outcome'):X.aggregates(bad)
    def test_compaction_keeps_degradation_streak_and_its_breaker(self):
        import mail_metrics as X
        specs=['returned-zero']*40+['timeout']+['returned-zero']+['timeout']*3
        events=self.episode_rows(specs)
        ledger=self.root/'inbox/mail-ledger.tsv'
        ledger.write_bytes(b''.join(C.ledger_row(C.instant(e['at']),e['lane'],e['event'],e['note'],e['detail']) for e in events))
        before=X.aggregates(D.bounded_events(self.root))['codex']['degradation']
        self.assertEqual(len(before),3)
        K.maintain(self.root,'alpha',apply=True,now=NOW+dt.timedelta(hours=1))
        kept=D.bounded_events(self.root)
        self.assertLess(len([e for e in kept if e['event']=='ring-attempt']),len(specs))
        self.assertEqual(X.aggregates(kept)['codex']['degradation'],before)
    def test_integrated_dispatch_failure_is_counted_once_without_notice(self):
        self.adapter.ring=lambda *a:(self.adapter.calls.append(a),{'outcome':'returned-nonzero','path':'none','reason':'requested','fallback_count':0,'submission':'submitted'})[1]
        self.send('pending');result=self.dispatch()
        self.assertEqual(result['providers']['codex']['process_outcomes'],{'returned-nonzero':1})
        self.assertIsNone(result['providers']['codex']['degradation'])
        self.assertEqual(list((self.root/'inbox/oracle').glob('*.md')),[])

    def test_unknown_send_lane_refuses_without_inbox_creation(self):
        with self.assertRaises(ValueError):M.send(self.root,'typo','test','topic','body',now=NOW)
        self.assertFalse((self.root/'inbox/typo').exists())


if __name__=='__main__':unittest.main()
