"""Real public entry points with fictional profiles; never provider/runtime proof."""
import io
import json
import os
os.environ['TRANSMOGRIFY_MAIL_TEST'] = '1'
from pathlib import Path
import subprocess
import shlex
import sys
import tempfile
import unittest
from unittest.mock import patch
SRC=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(SRC/'ops/lib'))
import mail_lanes as L
import mail_migrate as G
import mail_check as C

CX='22222222-2222-4222-8222-222222222222'
CL='local_11111111-1111-4111-8111-111111111111'

def note(payload):
    # Public `mail send` is the operator note interface (KIT K-09).
    return ('sender → alpha: Synthetic fixture.\nNeeds: none\nStage: returned — seen: fixture\n'
            'Evidence: records/fixture.json\n'+payload+'\n').encode()

def row(key,home,role='operator',provider='codex'):
    return dict(zip(L.FIELDS,(key,key,str(home),role,provider,CL if key=='oracle' else '',CX if key=='alpha' else '', '',1)))

class Profile(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix='public-mail-');self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve();(self.root/'operators').mkdir()
        self.profile=self.root/'profile';self.profile.write_text('oracle_home='+str(self.root)+'\nstate_dir='+str(self.root/'fixture-state')+'\nhooks_dir='+str(self.root/'fixture-hooks')+'\nbridge_dir='+str(self.root/'fixture-bridge')+'\n')
        self.env={**os.environ,'AO_PROFILE':str(self.profile)}
        self.lanes={'oracle':row('oracle',self.root/'primary','oracle','claude'),
                    'alpha':row('alpha',self.root/'alpha')}
        for r in self.lanes.values():Path(r['home']).mkdir()
        self.proposed=self.root/'proposed.tsv';self.proposed.write_bytes(L.encode_lanes(self.lanes))
        self.registry=self.root/'operators/REGISTRY.tsv'
        self.registry.write_text('oracle\toracle\t'+str(self.root/'primary')+'\t'+CL+'\tclaude\nalpha\talpha\t'+str(self.root/'alpha')+'\t'+CX+'\tcodex\n')
    def mail(self,*args,body=b'',code=0):
        p=subprocess.run([str(SRC/'ops/mail'),*args],input=body,capture_output=True,env=self.env,timeout=15)
        self.assertEqual(p.returncode,code,p.stderr.decode());return p
    def activate(self):
        packet=self.mail('migrate','plan','--lanes',str(self.proposed)).stdout
        plan=self.root/'plan.json';plan.write_bytes(packet)
        self.mail('migrate','apply','--plan',str(plan),'--quiesced')
    def test_plan_is_read_only_apply_requires_quiescence_and_exact_preimages(self):
        packet=self.mail('migrate','plan','--lanes',str(self.proposed)).stdout
        self.assertFalse((self.root/'operators/LANES.tsv').exists())
        plan=self.root/'plan.json';plan.write_bytes(packet)
        self.mail('migrate','apply','--plan',str(plan),code=2)
        self.registry.write_text(self.registry.read_text()+'# new metadata\n')
        self.mail('migrate','apply','--plan',str(plan),'--quiesced',code=2)
        self.assertNotIn('mailroom_version=1',self.profile.read_text())
    def test_migration_cannot_change_provider_at_plan_or_locked_apply(self):
        packet=json.loads(self.mail('migrate','plan','--lanes',str(self.proposed)).stdout)
        original=self.profile.read_bytes()
        changed={k:dict(v) for k,v in self.lanes.items()}
        changed['oracle']['active_provider']='antigravity'
        changed['oracle']['antigravity_address']='fictional-session'
        self.proposed.write_bytes(L.encode_lanes(changed))
        self.mail('migrate','plan','--lanes',str(self.proposed),code=2)
        packet['lanes']=list(changed.values())
        packet['lanes_sha256']=G.signature(L.encode_lanes(changed))
        plan=self.root/'changed-plan.json';plan.write_text(json.dumps(packet))
        self.mail('migrate','apply','--plan',str(plan),'--quiesced',code=2)
        self.assertEqual(self.profile.read_bytes(),original)
        self.assertFalse((self.root/'operators/LANES.tsv').exists())
        self.proposed.write_bytes(L.encode_lanes(self.lanes))
        self.activate()
        self.assertEqual(L.read_lanes(self.root/'operators/LANES.tsv'),self.lanes)
    def test_migration_refuses_unsupported_or_absent_legacy_provider(self):
        original=self.registry.read_text()
        for replacement in (CL+'\tunsupported',CL):
            with self.subTest(provider=replacement):
                self.registry.write_text(original.replace(CL+'\tclaude',replacement))
                self.mail('migrate','plan','--lanes',str(self.proposed),code=2)
                self.assertNotIn('mailroom_version=1',self.profile.read_text())
                self.assertFalse((self.root/'operators/LANES.tsv').exists())
        self.registry.write_text(original)
    def test_activation_one_route_custom_paths_fetch_preserves_held_payload(self):
        box=self.root/'custom-mail';table=self.root/'operators/routes.tsv'
        self.profile.write_text(self.profile.read_text()+'inbox_dir='+str(box)+'\nlanes_file='+str(table)+'\n')
        self.activate();self.assertEqual(L.read_lanes(table),self.lanes)
        held=json.loads(self.mail('send','alpha','--from','sender','--topic','topic',body=note('first')).stdout)
        self.mail('hold','alpha','--note',held['id'],'--owner','owner','--reason','pause','--review-at','2000-01-01T00:00:00Z')
        other=json.loads(self.mail('send','alpha','--from','sender','--topic','topic',body=note('second')).stdout)
        fetched=self.mail('next','--lane','alpha','--gen','1','--provider','codex','--address',CX)
        self.assertIn(b'second',fetched.stdout);self.assertNotIn(b'first',fetched.stdout)
        self.assertTrue((box/'alpha'/held['filename']).exists())
        self.assertTrue((box/'sent/alpha'/other['filename']).exists())
        stale=self.mail('next','--lane','alpha','--gen','2','--provider','codex','--address',CX,code=3)
        self.assertIn(b'parked',stale.stdout)
        self.assertFalse((self.root/'inbox').exists())
    def test_maintenance_supports_custom_archive_name_and_exact_retained_lookup(self):
        archive=self.root/'custom-receipts'
        self.profile.write_text(self.profile.read_text()+'sent_dir='+str(archive)+'\n')
        self.activate()
        sent=json.loads(self.mail('send','alpha','--from','sender','--topic','topic',body=note('fictional content')).stdout)
        self.mail('next','--lane','alpha','--gen','1','--provider','codex','--address',CX)
        preview=json.loads(self.mail('maintain','--lane','alpha').stdout)
        self.assertEqual(preview['move_count'],1)
        self.assertTrue((archive/'alpha'/sent['filename']).exists())
        changed=json.loads(self.mail('maintain','--lane','alpha','--apply').stdout)
        self.assertEqual(changed['archive_offset'],1)
        self.assertFalse((archive/'alpha'/sent['filename']).exists())
        status=json.loads(self.mail('status',sent['id'],'--lane','alpha').stdout)
        self.assertEqual(len(status['notes']),1);self.assertTrue(status['notes'][0]['read'])
        self.assertEqual(status['archive_scope'],'hot flat receipts; retained v1 receipts available by exact note ID')

    def test_all_retired_public_sender_and_route_entrypoints_refuse(self):
        self.activate()
        for name,args in [('relay.sh',[]),('mailroom.sh',['supervise']),('mail.sh',['send','alpha','--kind','notice','--from','sender/codex']),
                          ('switch.sh',['switch','alpha','claude']),
                          ('lease.sh',['status']),('operator.sh',['session','alpha','codex',CX])]:
            p=subprocess.run(['/bin/sh',str(SRC/'ops'/name),*args],input=b'no replay',capture_output=True,env=self.env,timeout=15)
            self.assertEqual(p.returncode,2,(name,p.stderr))
            self.assertIn(b'legacy',p.stderr)
        self.assertFalse(any((self.root/'inbox/alpha').iterdir()))
    def test_roles_grants_and_hygiene_use_strict_reader_not_stale_legacy_table(self):
        self.activate()
        self.registry.write_text('malformed legacy metadata is inert\n')
        shell='AO_SCRIPTS=$1; . "$1/lib/core.sh"; . "$1/lib/registry.sh"; ao_load --no-state; ao_registry_each show'
        shell='show(){ printf "%s:%s:%s:%s\n" "$OP_KEY" "$OP_CLIENT" "$OP_PROVIDER" "$OP_FAMILY"; }; '+shell
        p=subprocess.run(['/bin/sh','-c',shell,'_',str(SRC/'ops')],capture_output=True,env=self.env,timeout=15)
        self.assertEqual(p.returncode,0,p.stderr)
        self.assertIn(b'oracle:claude:claude:claude',p.stdout)
        self.assertIn(b'alpha:codex:codex:codex',p.stdout)
        with patch.dict(os.environ,{'GRANTS_LANES':str(self.root/'operators/LANES.tsv')}):
            import grants
            self.assertIn('alpha',grants.registry())
        agy_lanes=dict(self.lanes)
        agy_lanes['gamma']=dict(zip(L.FIELDS,('gamma','gamma',str(self.root/'gamma'),'operator','antigravity','','','fictional-agy-1',1)))
        (self.root/'gamma').mkdir()
        (self.root/'operators/LANES.tsv').write_bytes(L.encode_lanes(agy_lanes))
        p=subprocess.run(['/bin/sh','-c',shell,'_',str(SRC/'ops')],capture_output=True,env=self.env,timeout=15)
        self.assertEqual(p.returncode,0,p.stderr)
        self.assertIn(b'gamma:agy:agy:unknown',p.stdout)
        self.registry.unlink()
        (self.root/'alpha/AGENTS.md').write_text('x'*8001)
        hy=subprocess.run(['/bin/sh',str(SRC/'ops/hygiene.sh')],capture_output=True,env=self.env,timeout=15)
        self.assertEqual(hy.returncode,1,hy.stderr)
        self.assertIn(str(self.root/'alpha/AGENTS.md').encode(),hy.stdout)
        (self.root/'operators/LANES.tsv').write_text('broken\n')
        p=subprocess.run(['/bin/sh','-c',shell,'_',str(SRC/'ops')],capture_output=True,env=self.env,timeout=15)
        self.assertEqual(p.returncode,2);self.assertEqual(p.stdout,b'')
        hy_bad=subprocess.run(['/bin/sh',str(SRC/'ops/hygiene.sh')],capture_output=True,env=self.env,timeout=15)
        self.assertEqual(hy_bad.returncode,2)
    def test_watchdog_wrapper_stays_independent_when_table_and_ledger_missing(self):
        self.activate();(self.root/'operators/LANES.tsv').unlink()
        p=self.mail('check','--lane','alpha')
        self.assertTrue(json.loads(p.stdout)['ok'])
        self.assertTrue((self.root/'inbox/state/mail-check.heartbeat').exists())
        self.assertFalse((self.root/'inbox/mail-ledger.tsv').exists())
    def test_recovery_exposes_exact_fetch_and_bounded_route_failure_pointer(self):
        table=self.root/'operators/configured-routes.tsv'
        self.profile.write_text(self.profile.read_text()+'lanes_file='+str(table)+'\n')
        self.activate()
        home=self.root/'alpha'
        (home/'NOTES.md').write_text('<!-- CURRENT-STATE:BEGIN -->\nFictional bounded current action.\n<!-- CURRENT-STATE:END -->\nold history must not be injected')
        (home/'AGENTS.md').write_text('Synthetic instructions')
        (home/'MANDATE.md').write_text('Synthetic mandate')
        argv=['/bin/sh',str(SRC/'ops/recover-context.sh'),str(home)]
        marker=home/'shadow-ran';shadow_path=self.root/'hostile-pythonpath';shadow_path.mkdir()
        planted='from pathlib import Path\nPath('+repr(str(marker))+').write_text("ran")\nraise RuntimeError("shadow import ran")\n'
        for path in (home/'json.py',home/'pathlib.py',shadow_path/'sitecustomize.py'):path.write_text(planted)
        good=subprocess.run(argv,input=b'',capture_output=True,cwd=home,
            env={**self.env,'CODEX_THREAD_ID':CX,'PYTHONPATH':str(shadow_path)},timeout=15)
        self.assertEqual(good.returncode,0,good.stderr)
        self.assertIn(b'--gen',good.stdout);self.assertIn(CX.encode(),good.stdout)
        import mail_dispatch as dispatch
        with patch.dict(os.environ,{'AO_PROFILE':str(self.profile)}):
            expected=dispatch.command(self.root,L.resolve(self.lanes,'alpha'))
        self.assertIn(expected.encode(),good.stdout)
        self.assertFalse(marker.exists())
        self.assertIn(('Active side: '+str(table)+' (K-13).').encode(),good.stdout)
        self.assertNotIn(b'old history must not be injected',good.stdout)
        absent=subprocess.run(argv,input=b'',capture_output=True,env={**self.env,'CODEX_THREAD_ID':''},timeout=15)
        self.assertEqual(absent.returncode,0,absent.stderr)
        self.assertIn(b'Parked: exact hook identity unavailable',absent.stdout)
        self.assertNotIn(b' next --lane ',absent.stdout)
        self.assertIn(str(table).encode(),absent.stdout)
        table.write_text('broken schema\n')
        failed=subprocess.run(argv,input=b'',capture_output=True,env={**self.env,'CODEX_THREAD_ID':CX},timeout=15)
        self.assertEqual(failed.returncode,0,failed.stderr)
        self.assertIn(b'FIRST, before any other action',failed.stdout)
        self.assertIn(str(table).encode(),failed.stdout)
        self.assertIn(b'NOT READY',failed.stdout)
        self.assertNotIn(CX.encode(),failed.stdout)
        self.assertLessEqual(len(failed.stdout),8000)

    def test_recovery_claude_fetch_requires_exact_hook_session_and_cwd_metadata(self):
        self.profile.write_text(self.profile.read_text()+'bridge_claude_t1=socket\n')
        self.activate()
        home=self.root/'primary';session_id='aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
        for name,text in (('NOTES.md','<!-- CURRENT-STATE:BEGIN -->\nFictional current state.\n<!-- CURRENT-STATE:END -->\n'),
                          ('AGENTS.md','Synthetic instructions\n'),('MANDATE.md','Synthetic mandate\n')):
            (home/name).write_text(text)
        fixture_home=self.root/'fixture-home';sessions=fixture_home/'.claude/sessions';sessions.mkdir(parents=True)
        nested=home/'nested';nested.mkdir()
        record={'hostSessionId':CL,'sessionId':session_id,'cwd':str(home),'pid':os.getpid()}
        (sessions/(str(os.getpid())+'.json')).write_text(json.dumps(record))
        argv=['/bin/sh',str(SRC/'ops/recover-context.sh'),'--client','claude']
        def recover(hook_id=session_id,cwd=home):
            payload=json.dumps({'source':'compact','cwd':str(cwd),'session_id':hook_id}).encode()
            return subprocess.run(argv,input=payload,capture_output=True,
                env={**self.env,'HOME':str(fixture_home),'TRANSMOGRIFY_MAIL_TEST':'1'},timeout=15)
        good=recover();self.assertEqual(good.returncode,0,good.stderr)
        self.assertIn(b' next --lane oracle',good.stdout)
        self.assertIn(b'AO_PROFILE=',good.stdout)
        pointer=('Active side: '+str(self.root/'operators/LANES.tsv')+' (K-13).').encode()
        self.assertIn(pointer,good.stdout)
        for bad_id,bad_cwd in ((None,home),('bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb',home),(session_id,nested)):
            with self.subTest(hook_id=bad_id,cwd=bad_cwd):
                bad=recover(bad_id,bad_cwd);self.assertEqual(bad.returncode,0,bad.stderr)
                self.assertIn(b'Parked:',bad.stdout);self.assertNotIn(b' next --lane ',bad.stdout)
                self.assertIn(pointer,bad.stdout)
        (sessions/(str(os.getpid())+'.json')).unlink()
        missing=recover();self.assertIn(b'Parked: exact local session metadata unavailable',missing.stdout)
        self.assertNotIn(b' next --lane ',missing.stdout);self.assertIn(pointer,missing.stdout)
        mismatch=subprocess.run(['/bin/sh',str(SRC/'ops/recover-context.sh'),'--client','codex'],
            input=json.dumps({'source':'compact','cwd':str(home),'session_id':CX}).encode(),capture_output=True,
            env={**self.env,'HOME':str(fixture_home),'TRANSMOGRIFY_MAIL_TEST':'1'},timeout=15)
        self.assertIn(b'Parked: active provider differs',mismatch.stdout)
        self.assertNotIn(b' next --lane ',mismatch.stdout);self.assertIn(pointer,mismatch.stdout)

    def test_recovery_without_python_keeps_configured_active_side_pointer(self):
        table=self.root/'operators/configured-routes.tsv'
        self.profile.write_text(self.profile.read_text()+'lanes_file='+str(table)+'\n')
        self.activate()
        home=self.root/'alpha'
        tools=self.root/'synthetic-tools';tools.mkdir()
        uname=tools/'uname';uname.write_text('#!/bin/sh\nprintf "Unknown\\n"\n');uname.chmod(0o755)
        result=subprocess.run(['/bin/sh',str(SRC/'ops/recover-context.sh'),str(home)],
            input=b'',capture_output=True,
            env={**self.env,'CODEX_THREAD_ID':CX,'PATH':str(tools)+os.pathsep+os.environ.get('PATH','')},timeout=15)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn(b'NOT READY: safe recovery renderer unavailable',result.stdout)
        self.assertIn(('Active side: '+str(table)+' (K-13).').encode(),result.stdout)
        self.assertNotIn(b' next --lane ',result.stdout)

    def test_migration_refuses_all_v0_holds_gates_and_custody_at_plan_and_apply(self):
        paths=[self.root/'fixture-state/holds/alpha',self.root/'fixture-state/mailroom-pause',
               self.root/'fixture-hooks/gate',self.root/'fixture-bridge/codex/ring.md',
               self.root/'fixture-bridge/codex/.watcher/fence/active.json',
               self.root/'fixture-bridge/claude/.watcher/handing/ring.md',
               self.root/'fixture-bridge/codex/.watcher/unknown/ring.md',
               self.root/'alpha/.operator/inbox/new/note.md',self.root/'alpha/.operator/inbox/cur/note.md']
        for path in paths:
            with self.subTest(path=path):
                packet=self.mail('migrate','plan','--lanes',str(self.proposed)).stdout
                plan=self.root/'plan.json';plan.write_bytes(packet)
                path.parent.mkdir(parents=True,exist_ok=True)
                path.write_text('owner=fixture\nuntil=1999-01-01\nreason=still held; expiry never authorizes')
                self.mail('migrate','plan','--lanes',str(self.proposed),code=2)
                self.mail('migrate','apply','--plan',str(plan),'--quiesced',code=2)
                self.assertNotIn('mailroom_version=1',self.profile.read_text())
                path.unlink()
                # Empty holds directory is not itself a lane hold; gate itself is.
                if path.name=='gate':path.parent.mkdir(exist_ok=True)
    def test_migration_refuses_existing_legacy_lease_custody_at_plan_and_locked_apply(self):
        # v0 ao_operator_resolve lets .operator/lease override (held) or fence
        # (assigned/released/invalid) the raw registry row; migration has no
        # lease disposition, so any presence refuses and nothing is mutated.
        lease=self.root/'alpha/.operator/lease'
        fields='operator=alpha\nsession=fixture-other\nsession_id=-\ngeneration=a1\nepoch=1\nheartbeat_epoch=1\naudit=-\n'
        cases={'held-other-provider':fields+'provider=claude\nstate=held\ninstance=ab12\n',
               'assigned':fields+'provider=claude\nstate=assigned\ninstance=-\n',
               'released':fields+'provider=codex\nstate=released\ninstance=-\n',
               'invalid':'not a lease record\n','directory':None,'broken-link':None}
        def snapshot():
            if os.path.islink(lease):return ('link',os.readlink(lease))
            if lease.is_dir():return ('dir',sorted(p.name for p in lease.iterdir()))
            return ('file',lease.read_bytes())
        original=self.profile.read_bytes()
        for name,content in cases.items():
            with self.subTest(lease=name):
                # Plan is clean before the lease appears; the lease appears after plan.
                packet=self.mail('migrate','plan','--lanes',str(self.proposed)).stdout
                plan=self.root/'plan.json';plan.write_bytes(packet)
                lease.parent.mkdir(parents=True,exist_ok=True)
                if name=='directory':lease.mkdir()
                elif name=='broken-link':os.symlink(self.root/'absent-lease-target',lease)
                else:lease.write_text(content)
                before=snapshot()
                refused=self.mail('migrate','plan','--lanes',str(self.proposed),code=2)
                self.assertIn(b'legacy-lease-custody',refused.stderr)
                self.assertIn(b'ops/lease.sh',refused.stderr)
                refused=self.mail('migrate','apply','--plan',str(plan),'--quiesced',code=2)
                self.assertIn(b'legacy-lease-custody',refused.stderr)
                self.assertEqual(self.profile.read_bytes(),original)
                self.assertFalse(os.path.lexists(self.root/'operators/LANES.tsv'))
                self.assertFalse(os.path.lexists(self.root/'inbox/alpha'))
                self.assertEqual(snapshot(),before)
                if name=='directory':lease.rmdir()
                else:lease.unlink()
        # Normal no-lease migration still activates.
        self.activate()
        self.assertIn('mailroom_version=1',self.profile.read_text())
        self.assertEqual(L.read_lanes(self.root/'operators/LANES.tsv'),self.lanes)
    def test_dispatched_fetch_keeps_exact_profile_without_recipient_environment(self):
        self.activate()
        self.mail('send','alpha','--from','sender','--topic','topic',body=note('profile-bound payload'))
        import mail_dispatch as dispatch
        with patch.dict(os.environ,{'AO_PROFILE':str(self.profile)}):
            command=dispatch.command(self.root,L.resolve(self.lanes,'alpha'))
        self.assertIn('AO_PROFILE=',command)
        result=subprocess.run(shlex.split(command),capture_output=True,env={'PATH':os.environ['PATH'],'HOME':str(self.root)},timeout=15)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn(b'profile-bound payload',result.stdout)
    def test_v1_unit_renderer_and_help_do_not_load_jobs_or_use_legacy_routing(self):
        self.activate()
        for name in ('install.sh','operator.sh','inbox-put.sh','relay.sh'):
            result=subprocess.run(['/bin/sh',str(SRC/'ops'/name),'--help'],capture_output=True,env=self.env)
            self.assertEqual(result.returncode,0,(name,result.stderr))
        units=self.root/'unit-output'
        result=subprocess.run(['/bin/sh',str(SRC/'ops/install.sh'),'mail-units','--out-dir',str(units),'--label-prefix','org.example.fixture'],capture_output=True,env=self.env)
        self.assertEqual(result.returncode,0,result.stderr)
        files=list(units.glob('*.plist'));self.assertEqual(len(files),2)
        import plistlib
        for path in files:
            data=plistlib.loads(path.read_bytes())
            self.assertEqual(data['EnvironmentVariables']['AO_PROFILE'],str(self.profile))
            self.assertIn(data['ProgramArguments'][-1],('check','tick'))
            self.assertEqual(path.stat().st_mode & 0o777,0o600)
        delivered=subprocess.run(['/bin/sh',str(SRC/'ops/inbox-put.sh'),'alpha','hook'],input=b'one hook',capture_output=True,env=self.env)
        self.assertEqual(delivered.returncode,0,delivered.stderr)
        self.assertEqual(json.loads(delivered.stdout)['mode'],'queue')
    def test_tick_optional_sources_are_not_alarm_or_native_calls(self):
        self.activate()
        import mail_tick as tick
        def forbidden(*args,**kwargs):raise AssertionError('optional/native source should not run')
        result=tick.tick(self.root,dispatch=lambda root:{'ok':True},health=forbidden,adapter_factory=forbidden)
        self.assertTrue(result['ok'])
        self.assertTrue(all(r['outcome']=='not-configured' for r in result['ensure']))
        self.assertEqual(list((self.root/'inbox/oracle').iterdir()),[])
    def test_missing_optional_push_records_unconfigured_without_retry_or_ledger_churn(self):
        self.activate()
        path=self.root/'inbox/alpha/old--queue.md';path.write_text('old fixture')
        now=C.dt.datetime(2020,1,2,17,tzinfo=C.UTC);old=now.timestamp()-3600;os.utime(path,(old,old))
        with patch.dict(os.environ,{'AO_MAIL_PUSH':''}), patch.object(C.subprocess,'run') as native:
            a=C.check(self.root,now=now,lane='alpha')
            b=C.check(self.root,now=now+C.dt.timedelta(minutes=10),lane='alpha')
        native.assert_not_called()
        self.assertEqual(a['lanes'][0]['push'],'unconfigured');self.assertEqual(b['lanes'][0]['push'],'unconfigured')
        self.assertFalse((self.root/'inbox/mail-ledger.tsv').exists())

    def test_recovery_parked_provider_or_usable_hook_id_has_no_fetch(self):
        self.activate()
        home=self.root/'alpha'
        (home/'NOTES.md').write_text('## Current state\nfixture')
        for client,identity in [('claude',''),('codex','77777777-7777-4777-8777-777777777777')]:
            result=subprocess.run(['/bin/sh',str(SRC/'ops/recover-context.sh'),'--client',client,str(home)],input=b'',capture_output=True,env={**self.env,'CODEX_THREAD_ID':identity},timeout=15)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn(b'Parked',result.stdout)
            self.assertNotIn(b' next ',result.stdout)
        result=subprocess.run(['/bin/sh',str(SRC/'ops/recover-context.sh'),'--client','codex',str(home)],input=b'',capture_output=True,env={**self.env,'CODEX_THREAD_ID':''},timeout=15)
        self.assertIn(b'Parked: exact hook identity unavailable',result.stdout)
        self.assertNotIn(b' next ',result.stdout)

    def test_generic_hook_publisher_reuses_mail_cli_after_activation(self):
        v0=subprocess.run(['/bin/sh',str(SRC/'ops/inbox-put.sh'),'oracle','V0 topic','--from','v0-source'],input=b'v0 bytes',capture_output=True,env=self.env,timeout=15)
        self.assertEqual(v0.returncode,0,v0.stderr)
        v0_path=Path(v0.stdout.decode().strip())
        self.assertTrue(v0_path.name.endswith('--queue.md'))
        self.assertEqual(v0_path.parent,self.root/'inbox/oracle')
        v0_raw=v0_path.read_bytes()
        v0_head,v0_meta,v0_body=v0_raw.split(b'\n\n',2)
        self.assertEqual(v0_head,b'# V0 topic')
        self.assertTrue(v0_meta.startswith(b'From: v0-source\nWritten: '))
        self.assertTrue(v0_meta.endswith(('Note-ID: '+v0_path.name[:-len('--queue.md')]).encode()))
        self.assertEqual(v0_body,b'v0 bytes')
        v0_path.unlink()
        self.activate()
        command='AO_SCRIPTS=$1; . "$1/lib/core.sh"; . "$1/lib/registry.sh"; ao_load --no-state; ao_inbox_put alpha event'
        p=subprocess.run(['/bin/sh','-c',command,'_',str(SRC/'ops')],input=b'fictional result',capture_output=True,env=self.env,timeout=15)
        self.assertEqual(p.returncode,0,p.stderr)
        published=json.loads(p.stdout)
        self.assertEqual(published['mode'],'queue')
        self.assertTrue((self.root/'inbox/alpha'/published['filename']).exists())
        body=b'line one\nFrom: forged\nexact tail'
        canon=subprocess.run(['/bin/sh',str(SRC/'ops/inbox-put.sh'),'alpha','Build report','--from','ci-hook'],input=body,capture_output=True,env=self.env,timeout=15)
        self.assertEqual(canon.returncode,0,canon.stderr)
        cnote=json.loads(canon.stdout)
        self.assertEqual(cnote['mode'],'queue')
        self.assertEqual(cnote['filename'],cnote['id']+'--queue.md')
        cpath=self.root/'inbox/alpha'/cnote['filename']
        self.assertTrue(cpath.exists())
        craw=cpath.read_bytes()
        chead,cmeta,cbody=craw.split(b'\n\n',2)
        self.assertEqual(chead,b'# Build report')
        self.assertTrue(cmeta.startswith(b'From: ci-hook\nWritten: '))
        self.assertTrue(cmeta.endswith(('Note-ID: '+cnote['id']).encode()))
        self.assertEqual(cbody,body)
        fetched=self.mail('next','--lane','alpha','--gen','1','--provider','codex','--address',CX)
        self.assertIn(body,fetched.stdout)
        self.assertIn(cnote['id'].encode(),fetched.stdout)
        # Deterministic producers use library send: exact keys only (a prefix of
        # 'alpha' never resolves), raw bodies kept; the operator CLI refuses the
        # same raw body and resolves its alias only after format passes.
        for put in ('ao_inbox_put alph event','ao_inbox_put_canonical alph Report ci-hook'):
            with self.subTest(put=put):
                p=subprocess.run(['/bin/sh','-c',command.replace('ao_inbox_put alpha event',put),'_',str(SRC/'ops')],
                                 input=b'fictional result',capture_output=True,env=self.env,timeout=15)
                self.assertEqual(p.returncode,1,p.stderr)
                self.assertFalse((self.root/'inbox/alph').exists())
        self.assertEqual(list((self.root/'inbox/alpha').glob('*.md')),[])
        self.mail('send','alpha','--from','ci-hook','--topic','Build report',body=body,code=1)
        self.assertEqual(list((self.root/'inbox/alpha').glob('*.md')),[])
        aliased=json.loads(self.mail('send','alph','--from','ci-hook','--topic','Build report',body=note('alias ok')).stdout)
        self.assertEqual(aliased['lane'],'alpha')
        alias_fetch=self.mail('next','--lane','alpha','--gen','1','--provider','codex','--address',CX)
        self.assertIn(b'alias ok',alias_fetch.stdout)
        archived=self.root/'inbox/sent/alpha'/cnote['filename']
        self.assertTrue(archived.exists())
        self.assertEqual(archived.read_bytes(),craw)
        status=json.loads(self.mail('status',cnote['id'],'--lane','alpha').stdout)
        self.assertEqual(len(status['notes']),1)
        self.assertTrue(status['notes'][0]['read'])
        bad_meta=subprocess.run(['/bin/sh',str(SRC/'ops/inbox-put.sh'),'alpha','bad\ntopic','--from','ci-hook'],input=b'refused',capture_output=True,env=self.env,timeout=15)
        self.assertEqual(bad_meta.returncode,2)
        bad_lane=subprocess.run(['/bin/sh',str(SRC/'ops/inbox-put.sh'),'unknown','Build report','--from','ci-hook'],input=b'refused',capture_output=True,env=self.env,timeout=15)
        self.assertEqual(bad_lane.returncode,2)
        self.assertEqual(list((self.root/'inbox/alpha').iterdir()),[])

    def test_optional_history_tool_preserves_arguments_and_has_no_fallback(self):
        # Without hist_cli the bundled frontend runs: fixture HOME and no
        # Continuity config, so it never reads or writes real history data.
        home=self.root/'history-home';home.mkdir()
        env={k:v for k,v in self.env.items() if k!='CONTINUITY_CONFIG'};env['HOME']=str(home)
        helped=subprocess.run([str(SRC/'ops/hist'),'--help'],capture_output=True,env=env,timeout=15)
        self.assertEqual(helped.returncode,0,helped.stderr)
        self.assertIn(b'usage: hist',helped.stdout)
        unconfigured=subprocess.run([str(SRC/'ops/hist'),'search','fictional phrase'],capture_output=True,env=env,timeout=15)
        self.assertEqual(unconfigured.returncode,1,unconfigured.stderr)
        self.assertIn(b'no index at',unconfigured.stderr)
        self.assertNotIn(b'fictional phrase',unconfigured.stderr+unconfigured.stdout)
        self.assertEqual(list(home.iterdir()),[])
        tool=self.root/'history-tool'
        tool.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n');tool.chmod(0o755)
        self.profile.write_text(self.profile.read_text()+'hist_cli='+str(tool)+'\n')
        found=subprocess.run([str(SRC/'ops/hist'),'search','fictional phrase','--limit','3'],capture_output=True,env=env,timeout=15)
        self.assertEqual(found.returncode,0,found.stderr)
        self.assertEqual(found.stdout,b'search\nfictional phrase\n--limit\n3\n')
        self.assertEqual(list(home.iterdir()),[])

    def test_v1_sender_refuses_before_activation_and_no_unknown_provider_fallback(self):
        self.mail('send','alpha','--from','sender','--topic','topic',code=2)
        self.assertFalse((self.root/'inbox').exists())
        self.activate();self.mail('adapter-antigravity','status','synthetic')
        p=self.mail('adapter-antigravity','ensure',code=2)
        self.assertEqual(json.loads(p.stdout)['reason'],'agy-rearm-held')
if __name__=='__main__':unittest.main()
