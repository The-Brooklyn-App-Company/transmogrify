#!/usr/bin/python3
"""Permanent resolver and publication-contract tests; real temporary files only."""
import copy
import hashlib
import io
import json
import os
os.environ['TRANSMOGRIFY_MAIL_TEST'] = '1'
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[2]/'ops/lib'
sys.path.insert(0, str(SRC))
import mail_lanes as L
import mail_cli as M

CX = '11111111-1111-4111-8111-111111111111'
CL = 'local_22222222-2222-4222-8222-222222222222'
CX2 = '33333333-3333-4333-8333-333333333333'
CL2 = 'local_44444444-4444-4444-8444-444444444444'


def row(key='alpha', role='operator', provider='codex', cx=CX, cl=CL):
    return dict(zip(L.FIELDS, (key, 'Quoted "Alpha"; $(false)', '/synthetic/' + key, role,
                              provider, cl, cx, '', 1)))


class Lanes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mail-lanes-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.profile=self.root/'profile'
        self.profile.write_text('oracle_home='+str(self.root)+'\nmailroom_version=1\nstate_dir='+str(self.root/'fixture-state')+'\nhooks_dir='+str(self.root/'fixture-hooks')+'\nbridge_dir='+str(self.root/'fixture-bridge')+'\n')
        self.prior_profile=os.environ.get('AO_PROFILE');os.environ['AO_PROFILE']=str(self.profile)
        self.addCleanup(lambda: os.environ.pop('AO_PROFILE',None) if self.prior_profile is None else os.environ.__setitem__('AO_PROFILE',self.prior_profile))
        for d in ('operators', 'inbox/alpha', 'inbox/sent', 'inbox/logs', 'inbox/state'):
            (self.root / d).mkdir(parents=True)
        self.table = self.root / 'operators/LANES.tsv'
        self.lanes = {'alpha': row()}
        self.write()

    def write(self):
        self.table.write_bytes(L.encode_lanes(self.lanes))

    def command(self, *args):
        return subprocess.run([sys.executable, '-B', str(SRC/'mail_lanes.py'), '--root', str(self.root), *args],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)

    def test_malformed_duplicate_and_ambiguous_tables_fail_closed(self):
        bads = []
        for field, value in [('key','../oops'),('home','relative'),('home','/a/../b'),('role','helper'),('active_provider','other'),
                             ('generation',0),('generation',True),('generation','01'),('codex_address','none'),
                             ('codex_address','not-a-uuid'),('claude_address','pending'),('antigravity_address','a b'),
                             ('name','a\nb'),('name',None)]:
            bad = row();bad[field]=value;bads.append([bad])
        bads += [[row('bridge-codex',role='bridge',provider='claude')], [row(), row()], [row(),row('beta',cx=CX.upper(),cl=CL2)],
                 [row(),row('beta',cx=CX2,cl=CL)], [row(role='oracle'),row('beta',role='oracle',cx=CX2,cl=CL2)]]
        for bad in bads:
            with self.subTest(bad=bad), self.assertRaises(ValueError): L.validate_rows(bad)
        data = self.table.read_bytes()
        for bad in (data.replace(b'key\t',b'wrong\t',1), data+b'\n', data+b'extra\trow\n'):
            with self.assertRaises(ValueError): L.parse_lanes(bad)

    def test_missing_table_no_legacy_fallback(self):
        self.table.unlink()
        (self.root/'operators/REGISTRY.tsv').write_text('alpha\tAlpha\t/synthetic\t'+CL+'\n')
        proc=self.command('resolve','alpha')
        self.assertEqual(proc.returncode,2);self.assertEqual(proc.stdout,b'')

    def test_roles_primary_standby_and_both_bridges_are_distinct(self):
        rows=[row('oracle',role='oracle'),row('oracle-codex',role='standby-oracle',cx=CX2,cl=''),
              row('bridge-claude',role='bridge',provider='claude',cx='',cl=CL2),
              row('bridge-codex',role='bridge',cx='55555555-5555-4555-8555-555555555555',cl='')]
        lanes=L.validate_rows(rows)
        with self.assertRaisesRegex(ValueError,'parked'): L.resolve(lanes,'oracle-codex')
        standby=L.resolve(lanes,'oracle-codex',include_standby=True)
        self.assertFalse(standby['dispatchable'])
        self.assertFalse(L.validate_caller(lanes,'oracle-codex',1,'codex',CX2))
        self.assertEqual(L.resolve(lanes,'bridge-claude')['provider'],'claude')
        self.assertEqual(L.resolve(lanes,'bridge-codex')['provider'],'codex')
        self.assertTrue(all(not r['antigravity_address'] for r in lanes.values()))

    def test_stale_generation_and_standby_park_before_body_open(self):
        M.send(self.root,'alpha','test','topic','BODY_NEVER_OPENED')
        real_open=M.os.open
        def guarded(path,*args,**kwargs):
            if str(path).endswith('.md'): self.fail('stale fetch opened note body')
            return real_open(path,*args,**kwargs)
        for standby in (False,True):
            if standby:
                self.lanes['alpha']['role']='standby-oracle';self.write()
            out=io.BytesIO()
            with patch.object(M.os,'open',side_effect=guarded):
                result=M.next_mail(self.root,'alpha',1 if standby else 9,'codex',CX,out)
            self.assertTrue(result['parked']);self.assertIn(b'parked',out.getvalue())
        self.assertEqual(len(list((self.root/'inbox/alpha').glob('*.md'))),1)

    def test_atomic_writer_generation_cas_and_readback(self):
        before=L.read_bytes(self.table);new=copy.deepcopy(self.lanes)
        new['alpha']['active_provider']='claude';new['alpha']['generation']=2
        result=L.publish_lanes(self.root,new,L.digest(before))
        self.assertEqual(result['changed'],['alpha']);self.assertTrue(result['readback'])
        self.assertEqual(L.read_lanes(self.table),new)
        with self.assertRaisesRegex(ValueError,'stale'):L.publish_lanes(self.root,new,L.digest(before))
        self.assertFalse(list(self.table.parent.glob('.LANES-*')))

    def test_writer_refuses_identity_change_missing_generation_and_symlinks(self):
        before=L.read_bytes(self.table)
        for field,value in [('home','/changed'),('role','bridge'),('name','Changed'),('codex_address',CX2)]:
            new=copy.deepcopy(self.lanes);new['alpha'][field]=value
            if field != 'codex_address':new['alpha']['generation']=2
            with self.assertRaises(ValueError): L.publish_lanes(self.root,new,L.digest(before))
            self.assertEqual(self.table.read_bytes(),before)
        linked=self.root/'linked.tsv';linked.symlink_to(self.table)
        with self.assertRaises(OSError): L.read_lanes(linked)

    def test_route_publication_waits_for_actual_fetch_directory_lock(self):
        M.send(self.root,'alpha','test','topic','actual synthetic note')
        fetch_code='''import sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import mail_cli as M
class Sink:
    def __init__(self): self.first=True
    def write(self, data):
        if self.first:
            self.first=False
            print('fetch-locked',flush=True)
            sys.stdin.buffer.read(1)
        return len(data)
    def flush(self): pass
M.next_mail(Path(sys.argv[2]),'alpha',1,'codex',sys.argv[3],Sink())
print('fetch-done',flush=True)
'''
        fetch=subprocess.Popen([sys.executable,'-B','-c',fetch_code,str(SRC),str(self.root),CX],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        self.addCleanup(lambda: fetch.kill() if fetch.poll() is None else None)
        self.assertTrue(select.select([fetch.stdout],[],[],5)[0]);self.assertEqual(fetch.stdout.readline().strip(),b'fetch-locked')
        before=self.table.read_bytes()
        writer_code='''import sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import mail_lanes as L
root=Path(sys.argv[2]);p=root/'operators/LANES.tsv';data=L.read_bytes(p);rows=L.parse_lanes(data)
rows['alpha']['generation']=2;rows['alpha']['active_provider']='claude'
print('writer-starting',flush=True)
L.publish_lanes(root,rows,L.digest(data))
print('writer-done',flush=True)
'''
        writer=subprocess.Popen([sys.executable,'-B','-c',writer_code,str(SRC),str(self.root)],stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        self.addCleanup(lambda: writer.kill() if writer.poll() is None else None)
        self.assertTrue(select.select([writer.stdout],[],[],5)[0]);self.assertEqual(writer.stdout.readline().strip(),b'writer-starting')
        self.assertFalse(select.select([writer.stdout],[],[],0.2)[0]);self.assertEqual(self.table.read_bytes(),before)
        fetch.stdin.write(b'x');fetch.stdin.flush()
        output,err=fetch.communicate(timeout=5);self.assertEqual(fetch.returncode,0,err);self.assertIn(b'fetch-done',output)
        output,err=writer.communicate(timeout=5);self.assertEqual(writer.returncode,0,err);self.assertIn(b'writer-done',output)
        self.assertEqual(L.read_lanes(self.table)['alpha']['generation'],2)
        self.assertEqual(len(list((self.root/'inbox/sent/alpha').glob('*.md'))),1)


if __name__ == '__main__':unittest.main()
