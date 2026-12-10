#!/usr/bin/python3
"""File-mail contract tests using actual temporary folders and command entry point."""
import datetime as dt
import hashlib
import io
import json
import os
os.environ['TRANSMOGRIFY_MAIL_TEST'] = '1'
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[2]/'ops/lib'
sys.path.insert(0, str(SRC))
import mail_cli as M
import mail_lanes as L

NOW = dt.datetime(2020, 1, 2, 17, 0, tzinfo=dt.timezone.utc)


def note_body(payload):
    """Public `mail send` is the operator note interface (KIT K-09); only CLI
    call sites use this explicitly. Library M.send stays raw."""
    return ('test-owner → alpha: Synthetic fixture.\nNeeds: none\n'
            'Stage: returned — seen: synthetic fixture\nEvidence: records/fixture.json\n' + payload)


class MailCLI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='file-mail-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.profile=self.root/'profile'
        self.profile.write_text('oracle_home='+str(self.root)+'\nmailroom_version=1\nstate_dir='+str(self.root/'fixture-state')+'\nhooks_dir='+str(self.root/'fixture-hooks')+'\nbridge_dir='+str(self.root/'fixture-bridge')+'\n')
        self.prior_profile=os.environ.get('AO_PROFILE');os.environ['AO_PROFILE']=str(self.profile)
        self.addCleanup(lambda: os.environ.pop('AO_PROFILE',None) if self.prior_profile is None else os.environ.__setitem__('AO_PROFILE',self.prior_profile))
        for path in ('inbox/alpha', 'inbox/sent/alpha', 'inbox/state', 'inbox/logs', 'operators'):
            (self.root/path).mkdir(parents=True)
        self.table = self.root/'operators/LANES.tsv'
        self.table.write_text('\t'.join(L.FIELDS)+'\n'+'\t'.join(('alpha', 'Alpha', '/synthetic/alpha', 'operator', 'codex', 'local_11111111-1111-4111-8111-111111111111', '22222222-2222-4222-8222-222222222222', 'agy-test', '7'))+'\n')

    def cli(self, *args, body=None, check=True, env=None):
        proc = subprocess.run(['/bin/sh', str(SRC.parent/'mail'), *args], input=body,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        if check:
            self.assertEqual(proc.returncode, 0, proc.stderr.decode())
        return proc

    def send(self, body='synthetic payload', steer=False):
        return M.send(self.root, 'alpha', 'test-owner', 'topic', body, steer=steer, now=NOW)

    def fetch(self, output=None, **kw):
        return M.next_mail(self.root, 'alpha', kw.pop('generation', 7), kw.pop('provider', 'codex'),
                           kw.pop('address', '22222222-2222-4222-8222-222222222222'), output or io.BytesIO(), **kw)

    def test_entrypoint_next_ring_appends_only_the_exact_doorbell_ack(self):
        self.cli('send','alpha','--from','sender','--topic','topic',body=note_body('one').encode())
        address='22222222-2222-4222-8222-222222222222'
        out=self.cli('next','--lane','alpha','--gen','7','--provider','codex','--address',address,'--ring','4').stdout
        self.assertIn(b'one',out)
        rows=[line.split('\t') for line in (self.root/'inbox/mail-ledger.tsv').read_text().splitlines()]
        self.assertEqual([(r[1],r[2]) for r in rows],[('alpha','ring-consumed')])
        detail=json.loads(rows[0][4])
        self.assertEqual((detail['ring'],detail['provider'],detail['generation']),(4,'codex',7))
        self.assertEqual(len(detail['target']),64);self.assertNotIn(address,rows[0][4])
        bad=self.cli('next','--lane','alpha','--gen','7','--provider','codex','--address',address,'--ring','0',check=False)
        self.assertNotEqual(bad.returncode,0)
        self.assertEqual(len((self.root/'inbox/mail-ledger.tsv').read_text().splitlines()),1)

    def test_command_surface_send_fetch_and_status_no_state_writes(self):
        first = json.loads(self.cli('send','alpha','--from','sender','--topic','topic',body=note_body('one').encode()).stdout)
        before = sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob('*') if p.is_file())
        out = self.cli('next','--lane','alpha','--gen','7','--provider','codex','--address','22222222-2222-4222-8222-222222222222').stdout
        self.assertIn(b'one', out); self.assertIn(b'0 more unread: run mail next again', out)
        self.assertFalse((self.root/'inbox/alpha'/first['filename']).exists())
        after = sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob('*') if p.is_file())
        self.assertEqual(set(after)-set(before), {'inbox/sent/alpha/'+first['filename']})
        status = json.loads(self.cli('status', first['id']).stdout)
        self.assertEqual(status['counts']['read'],1)
        self.assertEqual(status['ledger'],'missing-unknown')
        self.assertEqual(status['notes'][0]['rung_evidence'],'unknown')
        self.assertEqual(status['notes'][0]['handling'],'unknown')

    def test_facade_send_preserves_crlf_and_bare_cr_body_bytes(self):
        # External contract through the real public facade, not the direct function.
        # The operator CLI keeps CRLF bytes; a bare CR is an ambiguous separator
        # there, refused before writing, while library send keeps it byte-exact.
        body=note_body('first\r\nsecond\r\nthird\n').encode()
        note=json.loads(self.cli('send','alpha','--from','sender','--topic','topic',body=body).stdout)
        written=(self.root/'inbox/alpha'/note['filename']).read_bytes()
        self.assertTrue(written.endswith(b'\nNote-ID: '+note['id'].encode()+b'\n\n'+body),written)
        out=self.cli('next','--lane','alpha','--gen','7','--provider','codex','--address','22222222-2222-4222-8222-222222222222').stdout
        self.assertIn(b'\n\n'+body,out)
        self.assertEqual((self.root/'inbox/sent/alpha'/note['filename']).read_bytes(),written)
        bare=self.cli('send','alpha','--from','sender','--topic','topic',body=note_body('second\rthird\n').encode(),check=False)
        self.assertEqual(bare.returncode,1);self.assertEqual(list((self.root/'inbox/alpha').glob('*.md')),[])
        raw=self.send('first\r\nsecond\rthird\n')
        self.assertTrue((self.root/'inbox/alpha'/raw['filename']).read_bytes().endswith(b'\n\nfirst\r\nsecond\rthird\n'))

    def test_facade_removes_its_private_scratch_dir_on_exec_paths(self):
        # Private TMPDIR: only this facade's own ao.* scratch is inspected.
        scratch=self.root/'private-tmp';scratch.mkdir(mode=0o700)
        env={**os.environ,'TMPDIR':str(scratch)}
        def leftover():return sorted(p.name for p in scratch.iterdir() if p.name.startswith('ao.'))
        self.cli('send','alpha','--from','sender','--topic','topic',body=note_body('one').encode(),env=env)
        self.assertEqual(leftover(),[])
        refused=self.cli('send','no-such-lane','--from','sender','--topic','topic',body=note_body('one').encode(),check=False,env=env)
        self.assertNotEqual(refused.returncode,0);self.assertEqual(leftover(),[])
        unknown=self.cli('no-such-verb',check=False,env=env)
        self.assertNotEqual(unknown.returncode,0);self.assertEqual(leftover(),[])
        self.cli('--help',env=env);self.assertEqual(leftover(),[])

    def test_same_second_sends_are_distinct_and_collision_never_replaces(self):
        a,b = self.send('first'),self.send('second')
        self.assertNotEqual(a['id'],b['id'])
        self.assertEqual(a['sent_at'], b['sent_at'])
        token = a['id'].split('-',1)[1]
        class FixedUUID:
            hex=token
        with patch.object(M.uuid,'uuid4',return_value=FixedUUID()):
            with self.assertRaises(FileExistsError): self.send('replacement')
        self.assertIn('first',(self.root/'inbox/alpha'/a['filename']).read_text())

    def test_approval_publication_refuses_without_attested_origin(self):
        with self.assertRaises(TypeError):
            M.send(self.root,'alpha','oracle','Approval','synthetic setting',words='Yes',now=NOW)
        result=self.cli('approve','alpha','Yes','synthetic setting',check=False)
        self.assertNotEqual(result.returncode,0)
        self.assertEqual(list((self.root/'inbox/alpha').glob('*.md')),[])

    def test_queue_outstanding_does_not_block_urgency_upgrade(self):
        a=self.send();(self.root/'inbox/mail-ledger.tsv').write_text('2020-01-02T17:00:00Z\talpha\tring\t'+a['id']+'\tqueue,primary,1\n')
        result=M.steer(self.root,'alpha',a['id'])
        self.assertEqual(result['id'],a['id']); self.assertEqual(result['mode'],'steer')
        self.assertFalse((self.root/'inbox/alpha'/a['filename']).exists())
        self.assertTrue(M.check.urgent(result['filename']))
        self.assertEqual(M.status(self.root,lane='alpha')['notes'][0]['rung_evidence'],'recorded')
        self.assertEqual(self.fetch()['read'],[a['id']])

    def test_stale_generation_provider_address_park_before_payload_open(self):
        a=self.send();path=self.root/'inbox/alpha'/a['filename']
        real_open=os.open
        def guard(p,*args,**kw):
            self.assertNotEqual(Path(p),path,'payload opened for parked caller')
            return real_open(p,*args,**kw)
        with patch.object(M.os,'open',side_effect=guard):
            for kw in ({'generation':6},{'provider':'claude','address':'local_11111111-1111-4111-8111-111111111111'},{'address':'wrong'}):
                self.assertTrue(self.fetch(**kw)['parked'])
        self.assertTrue(path.exists())

    def test_lane_note_legacy_invalid_and_expired_holds_prevent_open_and_steer(self):
        for name, content in [('hold-alpha.json',json.dumps({'owner':'owner','reason':'pause','review_at':'2000-01-01T00:00:00Z'})),
                              ('note-hold-alpha--NOTE.json', 'invalid'),
                              ('legacy','owner: owner\nreview: 2000-01-01T00:00:00Z\n')]:
            with self.subTest(name=name):
                a=self.send();path=self.root/'inbox/alpha'/a['filename']
                holdpath=(self.root/'inbox/logs'/'hold-alpha') if name=='legacy' else self.root/'inbox/state'/name.replace('NOTE',a['filename'])
                holdpath.write_text(content)
                real_open=os.open
                def guard(p,*args,**kw):
                    self.assertNotEqual(Path(p),path,'held payload opened')
                    return real_open(p,*args,**kw)
                with patch.object(M.os,'open',side_effect=guard):
                    self.assertEqual(self.fetch()['read'],[])
                    self.assertEqual(M.steer(self.root,'alpha',a['id'])['error'],'note-held-no-change')
                self.assertTrue(path.exists());holdpath.unlink();path.unlink()

    def test_hold_command_requires_metadata_and_does_not_overwrite(self):
        a=self.send()
        self.cli('hold','alpha','--note',a['id'],'--owner','owner','--reason','test pause','--review-at','2000-01-01T00:00:00Z')
        self.assertEqual(self.fetch()['held'],1)
        self.assertEqual(self.cli('hold','alpha','--owner','owner','--reason','test','--review-at','invalid',check=False).returncode,1)
        with self.assertRaises(ValueError):M.hold(self.root,'alpha','','why','2000-01-01T00:00:00Z')
        M.hold(self.root,'alpha','owner','test','2000-01-01T00:00:00Z')
        with self.assertRaises(FileExistsError):M.hold(self.root,'alpha','owner','replacement','2000-01-01T00:00:00Z')

    def test_hold_review_date_cap_and_long_reason(self):
        hold_file = self.root / 'inbox/state/hold-alpha.json'
        # Exact 14-day boundary is allowed without --long-reason.
        at_cap = M.check.iso(NOW + dt.timedelta(days=14))
        created = M.hold(self.root, 'alpha', 'owner', 'pause', at_cap, now=NOW)
        self.assertTrue(created['held'])
        self.assertNotIn('long_reason', created)
        stored = json.loads(hold_file.read_text())
        self.assertEqual(stored['review_at'], at_cap)
        self.assertNotIn('long_reason', stored)
        hold_file.unlink()

        # Exact boundary + 1 minute without --long-reason is refused with no file written.
        over_cap = M.check.iso(NOW + dt.timedelta(days=14, minutes=1))
        with self.assertRaises(ValueError) as ctx:
            M.hold(self.root, 'alpha', 'owner', 'pause', over_cap, now=NOW)
        self.assertIn('14-day', str(ctx.exception))
        self.assertIn('--long-reason', str(ctx.exception))
        self.assertFalse(hold_file.exists())

        # CLI path: 14 days + 1 minute past real now without --long-reason refused, no file written.
        real_now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        cli_over = M.check.iso(real_now + dt.timedelta(days=14, minutes=1))
        refused = self.cli('hold', 'alpha', '--owner', 'owner', '--reason', 'pause', '--review-at', cli_over, check=False)
        self.assertNotEqual(refused.returncode, 0)
        err = json.loads(refused.stderr)
        self.assertIn('14-day', err['message'])
        self.assertIn('--long-reason', err['message'])
        self.assertFalse(hold_file.exists())

        # Whitespace-only --long-reason counts as missing and is refused.
        for blank in ('', '   ', '\t\n'):
            with self.subTest(blank=blank):
                refused_blank = self.cli(
                    'hold', 'alpha', '--owner', 'owner', '--reason', 'pause',
                    '--review-at', cli_over, '--long-reason', blank, check=False,
                )
                self.assertNotEqual(refused_blank.returncode, 0)
                self.assertFalse(hold_file.exists())

        # Same past-cap date with --long-reason "x" succeeds and stores long_reason in JSON.
        accepted = json.loads(
            self.cli(
                'hold', 'alpha', '--owner', 'owner', '--reason', 'pause',
                '--review-at', cli_over, '--long-reason', 'x',
            ).stdout
        )
        self.assertEqual(accepted['long_reason'], 'x')
        self.assertTrue(hold_file.exists())
        stored_long = json.loads(hold_file.read_text())
        self.assertEqual(stored_long['long_reason'], 'x')
        self.assertEqual(stored_long['review_at'], cli_over)
        hold_file.unlink()

        # CLI path: review_at at now + 14 days (exact boundary) succeeds without --long-reason.
        cli_at_cap = M.check.iso(dt.datetime.now(dt.timezone.utc).replace(microsecond=0) + dt.timedelta(days=14))
        ok = json.loads(
            self.cli('hold', 'alpha', '--owner', 'owner', '--reason', 'pause', '--review-at', cli_at_cap).stdout
        )
        self.assertTrue(ok['held'])
        self.assertNotIn('long_reason', json.loads(hold_file.read_text()))

    def test_output_short_write_or_flush_failure_leaves_note_unread(self):
        a=self.send();path=self.root/'inbox/alpha'/a['filename']
        class Short(io.BytesIO):
            def write(self,b): return super().write(b[:-1])
        class FlushFail(io.BytesIO):
            def flush(self):raise OSError('test sink failed')
        class LateFlush(io.BytesIO):
            count=0
            def flush(self):
                self.count+=1
                if self.count==3:raise OSError('failure after full body')
        for output in (Short(),FlushFail(),LateFlush()):
            with self.assertRaises(OSError): self.fetch(output)
            self.assertTrue(path.exists());self.assertEqual(list((self.root/'inbox/sent/alpha').iterdir()),[])

    def test_process_crash_before_archive_keeps_unread(self):
        a=self.send()
        code='''import sys,os\nfrom pathlib import Path\nsys.path.insert(0,sys.argv[1])\nimport mail_cli as M\nclass Sink:\n def write(self,b):return len(b)\n def flush(self):os._exit(77)\nM.next_mail(Path(sys.argv[2]),'alpha',7,'codex','22222222-2222-4222-8222-222222222222',Sink())\n'''
        result=subprocess.run([sys.executable,'-c',code,str(SRC),str(self.root)])
        self.assertEqual(result.returncode,77)
        self.assertTrue((self.root/'inbox/alpha'/a['filename']).exists())
        self.assertEqual(self.fetch()['read'],[a['id']])

    def test_archive_conflict_same_logical_id_other_mode_preserves_unread(self):
        a=self.send();dest=self.root/'inbox/sent/alpha'/(a['id']+'--steer.md');dest.write_text('existing receipt')
        out=io.BytesIO()
        with self.assertRaises(FileExistsError):self.fetch(out)
        self.assertEqual(out.getvalue(),b'');self.assertEqual(dest.read_text(),'existing receipt')
        self.assertTrue((self.root/'inbox/alpha'/a['filename']).exists())

    def test_crash_after_receipt_link_reconciles_without_reprinting(self):
        a=self.send('approval already printed');path=self.root/'inbox/alpha'/a['filename']
        os.link(path,self.root/'inbox/sent/alpha'/a['filename'])
        out=io.BytesIO();self.fetch(out)
        self.assertNotIn(b'approval already printed',out.getvalue());self.assertFalse(path.exists())

    def test_budget_whole_notes_remainder_and_single_oversize(self):
        for _ in range(3): self.send('x'*10000)
        out=io.BytesIO();result=self.fetch(out)
        self.assertEqual(len(result['read']),2);self.assertEqual(result['remaining'],1);self.assertLessEqual(len(out.getvalue()),M.BUDGET)
        self.assertIn(b'1 more unread: run mail next again',out.getvalue())
        self.fetch()
        a=self.send('x'*(M.BUDGET+1000));b=self.send('tail')
        os.utime(self.root/'inbox/alpha'/a['filename'], (0, 0))
        result=self.fetch();self.assertEqual(result['read'],[a['id']]);self.assertEqual(result['remaining'],1)

    def test_all_held_reports_no_eligible_fetch_remainder(self):
        self.send('held one');self.send('held two')
        M.hold(self.root,'alpha','owner','pause','2000-01-01T00:00:00Z')
        out=io.BytesIO();result=self.fetch(out)
        self.assertEqual(result['read'],[])
        self.assertEqual((result['total_unread'],result['held'],result['remaining']),(2,2,0))
        self.assertEqual(out.getvalue(),b'2 held unread; holds remain in force\n0 more unread: run mail next again\n')
        self.assertNotIn(b'2 more unread',out.getvalue())

    def test_mixed_budget_held_remainder_counts_only_eligible_notes(self):
        sent=[self.send('x'*10000) for _ in range(4)]
        for i,a in enumerate(sent):os.utime(self.root/'inbox/alpha'/a['filename'],(i,i))
        M.hold(self.root,'alpha','owner','pause','2000-01-01T00:00:00Z',note=sent[0]['id'])
        out=io.BytesIO();result=self.fetch(out)
        self.assertEqual(len(result['read']),2)
        self.assertEqual((result['total_unread'],result['held'],result['remaining']),(2,1,1))
        self.assertLessEqual(len(out.getvalue()),M.BUDGET)
        self.assertTrue(out.getvalue().endswith(b'1 held unread; holds remain in force\n1 more unread: run mail next again\n'))
        out=io.BytesIO();result=self.fetch(out)
        self.assertEqual((result['total_unread'],result['held'],result['remaining']),(1,1,0))
        self.assertTrue(out.getvalue().endswith(b'1 held unread; holds remain in force\n0 more unread: run mail next again\n'))

    def test_oversized_body_is_streamed_in_bounded_chunks_without_truncation(self):
        a=self.send('start');path=self.root/'inbox/alpha'/a['filename']
        with path.open('ab') as stream:
            for _ in range(128):stream.write(b'x'*M.READ_CHUNK)
            stream.write(b'END_OF_WHOLE_BODY')
        expected=hashlib.sha256()
        expected.update(('\n--- mail '+a['id']+' (queue) ---\n').encode())
        with path.open('rb') as stream:
            for chunk in iter(lambda:stream.read(M.READ_CHUNK),b''):expected.update(chunk)
        expected.update(('\n--- end mail '+a['id']+' ---\n0 held unread; holds remain in force\n0 more unread: run mail next again\n').encode())
        class DigestSink:
            digest=hashlib.sha256()
            count=0
            def write(self,b):self.digest.update(b);self.count+=len(b);return len(b)
            def flush(self):pass
        requests=[];real_fdopen=os.fdopen
        class GuardedReader:
            def __init__(self,stream):self.stream=stream
            def __enter__(self):return self
            def __exit__(self,*args):return self.stream.__exit__(*args)
            def fileno(self):return self.stream.fileno()
            def read(self,n=-1):
                requests.append(n)
                self_test.assertGreater(n,0)
                self_test.assertLessEqual(n,M.READ_CHUNK)
                return self.stream.read(n)
        self_test=self
        def guard(fd,*args,**kwargs):
            stream=real_fdopen(fd,*args,**kwargs)
            return GuardedReader(stream) if args and args[0]=='rb' else stream
        out=DigestSink()
        with patch.object(M.os,'fdopen',side_effect=guard):result=self.fetch(out)
        self.assertEqual(out.digest.digest(),expected.digest())
        self.assertGreater(len(requests),128)
        self.assertEqual(result['read'],[a['id']]);self.assertEqual(result['bytes'],out.count)
        self.assertFalse(path.exists());self.assertTrue((self.root/'inbox/sent/alpha'/a['filename']).exists())

    def test_midstream_output_or_source_change_keeps_note_unread(self):
        a=self.send('x'*(M.READ_CHUNK*3));path=self.root/'inbox/alpha'/a['filename']
        class MidstreamFailure(io.BytesIO):
            chunks=0
            def write(self,b):
                if len(b)==M.READ_CHUNK:
                    self.chunks+=1
                    if self.chunks==2:raise OSError('midstream sink failed')
                return super().write(b)
        with self.assertRaises(OSError):self.fetch(MidstreamFailure())
        self.assertTrue(path.exists());self.assertEqual(list((self.root/'inbox/sent/alpha').iterdir()),[])
        class ChangeSource(io.BytesIO):
            changed=False
            def write(self,b):
                if len(b)==M.READ_CHUNK and not self.changed:
                    self.changed=True
                    with path.open('ab') as stream:stream.write(b'changed')
                return super().write(b)
        with self.assertRaises(ValueError):self.fetch(ChangeSource())
        self.assertTrue(path.exists());self.assertEqual(list((self.root/'inbox/sent/alpha').iterdir()),[])

    def test_concurrent_real_readers_print_once_and_lose_no_notes(self):
        sent=[self.send('body'+str(i)) for i in range(8)]
        cmd=['/bin/sh',str(SRC.parent/'mail'),'next','--lane','alpha','--gen','7','--provider','codex','--address','22222222-2222-4222-8222-222222222222']
        procs=[subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE) for _ in range(2)]
        outputs=[p.communicate(timeout=15) for p in procs]
        self.assertTrue(all(p.returncode==0 for p in procs),outputs)
        combined=b''.join(x[0] for x in outputs)
        for a in sent:self.assertEqual(combined.count(('--- mail '+a['id']+' (').encode()),1)
        self.assertEqual(len(list((self.root/'inbox/sent/alpha').glob('*.md'))),8)
        self.assertEqual(len(list((self.root/'inbox/alpha').glob('*.md'))),0)

    def test_identity_conflicts_report_one_id_and_never_overwrite(self):
        a=self.send();path=self.root/'inbox/alpha'/a['filename']
        os.link(path,self.root/'inbox/sent/alpha'/a['filename'])
        result=M.status(self.root,lane='alpha')
        self.assertEqual(len(result['notes']),1)
        self.assertTrue(result['notes'][0]['file_conflict'])
        self.assertEqual(result['counts']['read'],1);self.assertEqual(result['counts']['unread'],1)

    def test_generation_changes_between_notes_park_before_second_open(self):
        a=self.send('first');b=self.send('second')
        real=M.emit
        def mutate(output,data):
            real(output,data)
            if isinstance(data,str) and data.startswith('\n--- end mail'):
                self.table.write_text(self.table.read_text().replace('\t7\n','\t8\n'))
        with patch.object(M,'emit',side_effect=mutate):
            result=self.fetch()
        self.assertTrue(result['parked']);self.assertEqual(len(result['read']),1)
        self.assertEqual(len(list((self.root/'inbox/alpha').glob('*.md'))),1)

    def test_table_strict_no_fallback_or_duplicate_rows(self):
        original=self.table.read_text()
        self.table.write_text(original+original.splitlines(keepends=True)[1])
        with self.assertRaises(ValueError):self.fetch()
        self.table.write_text(original.replace('generation','revision'))
        with self.assertRaises(ValueError):self.fetch()
        self.table.unlink()
        with self.assertRaises(FileNotFoundError):self.fetch()

    def test_status_does_not_read_payload_and_reports_holds_missing_events(self):
        a=self.send();M.hold(self.root,'alpha','owner','reason','2000-01-01T00:00:00Z',note=a['id'])
        result=M.status(self.root,lane='alpha')
        row=result['notes'][0]
        self.assertEqual(row['held'][0]['owner'],'owner');self.assertEqual(row['read_at'],'unknown')
        self.assertFalse(row['overdue']);self.assertTrue(row['hold_review_overdue'])
        self.assertEqual(result['counts']['held'],1)
        self.assertEqual(row['rung_evidence'],'unknown')

    def test_symlink_note_and_lane_never_followed(self):
        outside=self.root/'outside';outside.write_text('private')
        (self.root/'inbox/alpha'/'bad.md').symlink_to(outside)
        with self.assertRaises(ValueError):self.fetch()
        self.assertEqual(outside.read_text(),'private')


if __name__=='__main__': unittest.main()
