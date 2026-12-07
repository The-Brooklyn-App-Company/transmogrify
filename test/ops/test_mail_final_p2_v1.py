"""Default profile, recovery identity and retained urgent metadata contracts."""
import datetime as dt
import json
import os
os.environ['TRANSMOGRIFY_MAIL_TEST'] = '1'
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SRC/'ops/lib'))
import mail_adapters as A
import mail_config as config
import mail_dispatch as D
import mail_maintenance as K
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_mail_profile_v1 as P
import test_mail_reliability_v1 as R


class Profiles(unittest.TestCase):
    setUp = P.Profile.setUp
    mail = P.Profile.mail
    activate = P.Profile.activate

    def instructions(self, home):
        for name, body in [('AGENTS.md', 'Synthetic instructions'), ('MANDATE.md', 'Synthetic mandate'),
                           ('NOTES.md', '<!-- CURRENT-STATE:BEGIN -->\nFixture state.\n<!-- CURRENT-STATE:END -->')]:
            (home/name).write_text(body)

    def test_unset_default_profile_is_exported_for_real_dispatch_and_recovery(self):
        # core.sh ao_load already exports the resolved default: this guards that
        # existing contract instead of inventing a second default path.
        self.activate()
        adapters = self.root/'fixture-adapters'; adapters.mkdir()
        capture = self.root/'fake-ring-args'
        fake = adapters/'codex'
        fake.write_text('#!/bin/sh\ncase $1 in\nring) printf "%s\\n" "$@" > '+shlex.quote(str(capture))+
                        '; printf \'{"path":"codex-queue","reason":"requested","fallback_count":0,"outcome":"submitted"}\\n\';;\n'
                        'status) printf \'{"state":"unknown"}\\n\';;\nesac\n')
        fake.chmod(0o755)
        default = self.root/'.config/agent-operations/profile'; default.parent.mkdir(parents=True)
        default.write_text(self.profile.read_text()+'mail_fixture_mode=on\nmail_test_adapter_dir='+str(adapters)+'\n')
        env = {**self.env, 'HOME': str(self.root)}
        env.pop('AO_PROFILE', None); env.pop('XDG_CONFIG_HOME', None)
        send = subprocess.run([str(SRC/'ops/mail'), 'send', 'alpha', '--from', 'fixture', '--topic', 'default'],
                              input=P.note('fixture work'), capture_output=True, env=env, timeout=15)
        self.assertEqual(send.returncode, 0, send.stderr)
        run = subprocess.run([str(SRC/'ops/mail'), 'dispatch', '--lane', 'alpha'], capture_output=True, env=env, timeout=15)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertTrue(capture.exists(), 'fixture adapter must run; no installed provider path')
        self.assertIn('AO_PROFILE='+str(default.resolve()), capture.read_text())
        home = self.root/'alpha'; self.instructions(home)
        recovery = subprocess.run(['/bin/sh', str(SRC/'ops/recover-context.sh'), str(home)], input=b'',
            capture_output=True, env={**env, 'CODEX_THREAD_ID': P.CX}, timeout=15)
        self.assertEqual(recovery.returncode, 0, recovery.stderr)
        self.assertIn(('AO_PROFILE='+str(default.resolve())).encode(), recovery.stdout)
        self.assertIn(b'Fixture state.', recovery.stdout)
        self.assertNotIn(b'NOT READY: strict routing unavailable', recovery.stdout)
        units = self.root/'rendered-units'
        rendered = subprocess.run(['/bin/sh', str(SRC/'ops/install.sh'), 'mail-units', '--out-dir', str(units),
                                   '--label-prefix', 'org.example.fixture'], capture_output=True, env=env, timeout=15)
        self.assertEqual(rendered.returncode, 0, rendered.stderr)
        import plistlib
        self.assertEqual(len(list(units.glob('*.plist'))), 2)
        for unit in units.glob('*.plist'):
            self.assertEqual(plistlib.loads(unit.read_bytes())['EnvironmentVariables']['AO_PROFILE'], str(default))

    def test_profile_alias_has_identical_dispatch_helper_target_and_rearm_command(self):
        self.activate()
        alias = self.root/'profile alias'; alias.symlink_to(self.profile)
        with patch.dict(os.environ, {'AO_PROFILE': str(self.profile)}):
            expected = D.command(self.root, P.L.resolve(self.lanes, 'alpha'), ring=9)
        env = {**self.env, 'AO_PROFILE': str(alias), 'AO_MAIL_LANES': str(self.root/'operators/LANES.tsv'),
               'AO_MAIL_INBOX': str(self.root/'inbox'), 'AO_MAIL_LEGACY_STATE': str(self.root/'fixture-state'),
               'AO_MAIL_LEGACY_HOOKS': str(self.root/'fixture-hooks')}
        script = 'const h=require(process.argv[1]);process.stdout.write(JSON.stringify(h.target(process.argv[2],process.argv[3],9)));'
        result = subprocess.run(['node', '-e', script, str(SRC/'ops/lib/codex-mail-helper.cjs'), str(self.root), P.CX],
                                capture_output=True, env=env, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['text'], 'You have mail. Run: '+expected)
        calls = []
        def runner(argv, **kwargs): calls.append(argv); return 0
        with patch.dict(os.environ, {'AO_PROFILE': str(alias)}), patch.object(A, 'bridge', return_value={'address': P.CX}):
            A.codex_ensure(self.root, runner=runner, alive=lambda *args: False)
            self.assertEqual(config.profile(), self.profile.resolve())
        self.assertIn('AO_PROFILE='+str(self.profile.resolve()), calls[0][-1])
        self.assertNotIn(str(alias), calls[0][-1])

    def test_claude_recovery_metadata_needs_profile_optin_and_clear_kill_switch(self):
        self.activate()
        home = self.root/'primary'; self.instructions(home)
        fixture = self.root/'fixture-home'; sessions = fixture/'.claude/sessions'; sessions.mkdir(parents=True)
        hook = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
        (sessions/(str(os.getpid())+'.json')).write_text(json.dumps(
            {'hostSessionId': P.CL, 'sessionId': hook, 'cwd': str(home), 'pid': os.getpid()}))
        def recover():
            return subprocess.run(['/bin/sh', str(SRC/'ops/recover-context.sh'), '--client', 'claude'],
                input=json.dumps({'source':'compact','cwd':str(home),'session_id':hook}).encode(),
                capture_output=True, env={**self.env,'HOME':str(fixture)}, timeout=15)
        off = recover(); self.assertIn(b'not opted in', off.stdout); self.assertNotIn(b' next --lane ', off.stdout)
        self.profile.write_text(self.profile.read_text()+'bridge_claude_t1=socket\n')
        good = recover(); self.assertIn(b' next --lane oracle', good.stdout)
        held = self.root/'inbox/logs/claude-socket-off'; held.write_text('fixture hold')
        result = recover(); self.assertIn(b'Claude socket metadata held', result.stdout)
        self.assertNotIn(b' next --lane ', result.stdout)

    def test_codex_natural_identity_precedes_payload_id_and_agy_id_cannot_attest(self):
        self.activate(); home = self.root/'alpha'; self.instructions(home)
        other = '77777777-7777-4777-8777-777777777777'
        payload = {'source':'compact', 'cwd':str(home), 'session_id':other}
        result = subprocess.run(['/bin/sh', str(SRC/'ops/recover-context.sh'), '--client', 'codex'],
            input=json.dumps(payload).encode(), capture_output=True, env={**self.env,'CODEX_THREAD_ID':P.CX}, timeout=15)
        self.assertIn(b' next --lane alpha', result.stdout); self.assertNotIn(other.encode(), result.stdout)
        self.lanes['alpha']['active_provider']='antigravity'; self.lanes['alpha']['antigravity_address']='fixture-agy'
        (self.root/'operators/LANES.tsv').write_bytes(P.L.encode_lanes(self.lanes))
        for hook in ('arbitrary-hook', 'fixture-agy'):
            payload['session_id']=hook
            result = subprocess.run(['/bin/sh', str(SRC/'ops/recover-context.sh'), '--client', 'antigravity'],
                input=json.dumps(payload).encode(), capture_output=True, env=self.env, timeout=15)
            self.assertIn(b'Antigravity native hook identity mapping is unproved', result.stdout)
            self.assertNotIn(b' next --lane ', result.stdout)

    def test_hook_without_jq_parks_explicitly_instead_of_guessing_identity(self):
        self.activate(); home = self.root/'alpha'; self.instructions(home)
        tools = self.root/'tools-without-jq'; tools.mkdir()
        for name in ('head','sed','grep','tr','wc','dirname','date','uname','cat','cut','tail',
                     'awk','mktemp','rm','python3','xcode-select','mkdir','sh'):
            binary = shutil.which(name)
            if binary: (tools/name).symlink_to(binary)
        payload = {'source':'compact','cwd':str(home),'session_id':P.CX}
        result = subprocess.run(['/bin/sh', str(SRC/'ops/recover-context.sh'), '--client', 'codex'],
            input=json.dumps(payload).encode(), capture_output=True,
            env={**self.env,'PATH':str(tools),'CODEX_THREAD_ID':P.CX}, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(b'jq required to verify hook metadata', result.stdout)
        self.assertNotIn(b' next --lane ', result.stdout)


class Maintenance(unittest.TestCase):
    setUp = R.Repair.setUp
    write = R.Repair.write
    send = R.Repair.send
    dispatch = R.Repair.dispatch

    def test_unread_urgent_id_survives_observation_turnover_and_many_new_episodes(self):
        note = self.send(steer=True)
        rows = []
        for index in range(6):
            detail = {'class':'urgent' if index==0 else 'first', 'provider':'codex',
                      'episode':D.digest(['episode',index]), 'generation':1, 'attempt':1,
                      'mode':'steer' if index==0 else 'queue', 'archive_count':0,
                      'archive_digest':D.digest([]), 'receipt_epoch':'initial'}
            rows.append(R.C.ledger_row(R.NOW,'alpha','ring-attempt', note['id'] if index==0 else 'later-'+str(index),
                                       json.dumps(detail,sort_keys=True)))
        (self.root/'inbox/mail-ledger.tsv').write_bytes(b''.join(rows))
        before = self.dispatch(); self.assertNotIn('urgent', [a['class'] for a in before['lanes'][0]['attempts']])
        K.maintain(self.root,'alpha',apply=True,now=R.NOW)
        after = self.dispatch(1)
        self.assertNotIn('urgent', [a['class'] for a in after['lanes'][0]['attempts']])
        self.assertTrue(any(e['note']==note['id'] and json.loads(e['detail']).get('class')=='urgent'
                            for e in D.bounded_events(self.root)))


if __name__ == '__main__': unittest.main()
