#!/usr/bin/python3
"""Synthetic explicit non-primary switch inverse fixtures.

No native app, provider CLI, live grants, live task store, or acceptance claim.
"""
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

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'ops/lib'))
import mail_cli as M
import mail_config as config
import mail_dispatch as D
import mail_health as H
import mail_lanes as L
import mail_switch as S

NOW = dt.datetime(2020, 1, 2, 17, tzinfo=dt.timezone.utc)
CL = 'local_11111111-1111-4111-8111-111111111111'
CX = '22222222-2222-4222-8222-222222222222'
NEW = '33333333-3333-4333-8333-333333333333'
ORACLE_ID = '99999999-9999-4999-8999-999999999999'
EXEC_ID = 'local_77777777-7777-4777-8777-777777777777'
MARKS = ['old-pin=obs', 'new-pin=obs', 'model-readback=gap:synthetic']

ISOLATED_ENV = (
    'AO_PROFILE', 'AO_ORACLE_KEY', 'AO_MAIL_INBOX', 'AO_MAIL_SENT',
    'AO_MAIL_LANES', 'AO_MAIL_KEEPER', 'AO_MAIL_GRANT_READER',
    'AO_MAIL_PRIMARY_GATE', 'AO_MAIL_PRIMARY_DOCS', 'AO_MAIL_TASK_CLI',
)


def _bridge_rows(base_row):
    rows = {}
    for n, provider in enumerate(L.PROVIDERS, 4):
        identity = (str(n) * 8 + '-' + str(n) * 4 + '-4' + str(n) * 3
                    + '-8' + str(n) * 3 + '-' + str(n) * 12)
        if provider == 'claude':
            identity = 'local_' + identity
        row = dict(base_row, key='bridge-' + provider, name='Bridge ' + provider,
                   role='bridge', active_provider=provider,
                   claude_address='', codex_address='', antigravity_address='')
        row[provider + '_address'] = identity
        rows[row['key']] = row
    return rows


def _git(home, *args):
    return subprocess.check_output(
        ['git', '-C', str(home), *args], stderr=subprocess.DEVNULL
    ).decode('utf-8')


class _EnvMixin:
    def _isolate_env(self):
        saved = {k: os.environ.get(k) for k in ISOLATED_ENV}
        for k in ISOLATED_ENV:
            os.environ.pop(k, None)

        def restore():
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

        self.addCleanup(restore)


class NonPrimaryInverseTest(_EnvMixin, unittest.TestCase):
    """Explicit inverse of open non-primary switches through the existing switch guards."""

    def setUp(self):
        self._isolate_env()
        self.tmp = tempfile.TemporaryDirectory(prefix='mail-switch-inv-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.home = self.root / 'home'
        for p in ('inbox/alpha', 'inbox/sent/alpha', 'inbox/oracle', 'inbox/sent/oracle',
                  'inbox/logs', 'inbox/state', 'operators', 'home'):
            (self.root / p).mkdir(parents=True)
        self.profile = self.root / 'profile'
        self.profile.write_text('oracle_home=' + str(self.root) + '\nmailroom_version=1\n')
        os.environ['AO_PROFILE'] = str(self.profile)

        self.row = dict(zip(L.FIELDS, ('alpha', 'Alpha', str(self.home), 'operator',
                                       'claude', CL, CX, 'agy-native', 1)))
        rows = {
            'alpha': self.row,
            'oracle': dict(self.row, key='oracle', name='Oracle', role='oracle',
                           active_provider='codex', claude_address='',
                           codex_address=ORACLE_ID, antigravity_address=''),
        }
        rows.update(_bridge_rows(self.row))
        self.table = self.root / 'operators/LANES.tsv'
        self.table.write_bytes(L.encode_lanes(rows))
        (self.root / 'operators/ORACLE-LOCK').write_bytes(S.encode_keeper(dict(
            holder='codex', session=ORACLE_ID, since=NOW.isoformat(), note='Synthetic settled holder')))

        _git(self.home, 'init', '-q')
        (self.home / 'NOTES.md').write_text(
            '<!-- CURRENT-STATE:BEGIN -->\nSafe current handoff\n<!-- CURRENT-STATE:END -->\n'
            + 'OLD HISTORY\n' * 1000)
        _git(self.home, 'add', 'NOTES.md')
        _git(self.home, '-c', 'user.name=Synthetic', '-c', 'user.email=synthetic@example.invalid',
             'commit', '-qm', 'Save handoff')
        self.sha = _git(self.home, 'rev-parse', 'HEAD').strip()

        self.rows = []
        self.gates = []
        self.released = []
        self.plan = dict(key='alpha', role='operator', home=str(self.home), provider='codex',
                         model='approved-test-model', effort='high', handoff=self.sha,
                         settled=True, custody='synthetic owner retains prior creation custody')
        self.executor = dict(provider='claude', address=EXEC_ID,
                             authorization='synthetic original human authorization reference')

    def tasks(self, lane, ready=False):
        return [r for r in self.rows if not ready or r['status'] == 'open']

    def gate(self, root, key, to):
        self.gates.append((key, to))

    def release(self, lane, by):
        self.released.append((lane, by))
        return 1

    def claimed(self, by=CL, seconds=20):
        self.rows = [dict(id='t-work', owner='alpha', status='working', claimed_by=by,
                          hold=None, claimed_at=(NOW + dt.timedelta(seconds=seconds)).isoformat())]

    def live(self):
        r = L.resolve(L.read_lanes(self.table), 'alpha')
        return (r['provider'], r['address'], r['generation'])

    def archives(self):
        return sorted((self.root / 'inbox/logs').glob('switch-alpha.inversed-*.state'))

    def snapshot(self):
        return (self.table.read_bytes(), S.state_path(self.root, 'alpha').read_bytes(), self.archives())

    def forward(self, target='codex', **kwargs):
        args = dict(apply=True, handoff=self.sha, next_action='Continue on Codex',
                    now=NOW, tasks=self.tasks, grants=self.gate, release=self.release)
        args.update(kwargs)
        return S.run_switch(self.root, 'alpha', target, **args)

    def inverse(self, target='claude', **kwargs):
        args = dict(address=CL, apply=True, handoff=self.sha,
                    next_action='Resume on Claude after inverse',
                    now=NOW + dt.timedelta(seconds=5), tasks=self.tasks,
                    grants=self.gate, release=self.release, inverse=True)
        args.update(kwargs)
        return S.run_switch(self.root, 'alpha', target, **args)

    def resume(self, **kwargs):
        """Ordinary continuation of the reverse switch: no --inverse."""
        return self.inverse(inverse=False, **kwargs)

    def test_post_cas_inverse_runs_existing_switch_path_with_exact_checks(self):
        opened = self.forward()
        self.assertEqual(opened['steps'], ['done', 'done', 'open', 'open', 'open'])
        self.assertEqual(self.live(), ('codex', CX, 2))
        prior_bytes = S.state_path(self.root, 'alpha').read_bytes()

        # Without --inverse a switch back stays refused, as before.
        with self.assertRaisesRegex(S.Refused, 'different-switch-open'):
            self.resume()

        # Dry-run inverse is read-only and archives nothing.
        before = self.snapshot()
        dry = self.inverse(apply=False)
        self.assertTrue(dry['dry_run'])
        self.assertEqual(dry['checklist']['from'], dict(provider='codex', address=CX, generation=2))
        self.assertEqual(dry['checklist']['to'], dict(provider='claude', address=CL, generation=3))
        self.assertEqual(self.snapshot(), before)

        # Apply: existing CAS 2 -> 3, claim release and retirement of the aborted address.
        inv = self.inverse()
        self.assertFalse(inv['complete'])
        self.assertEqual(inv['steps'], ['done', 'done', 'open', 'open', 'open'])
        self.assertEqual(self.live(), ('claude', CL, 3))
        self.assertEqual(self.released, [('alpha', CL), ('alpha', CX)])
        self.assertIn(('codex', CX), S.retired_rows(self.root))
        self.assertEqual(self.gates, [('alpha', 'codex'), ('alpha', 'claude')])
        self.assertEqual(inv['checklist']['version'], 1)
        self.assertNotIn('inverse', inv['checklist'])
        # The prior checklist is kept verbatim in exactly one sibling.
        [archive] = self.archives()
        self.assertEqual(archive.read_bytes(), prior_bytes)
        self.assertIn('.inversed-2-', archive.name)

        # Repeating --inverse on the now-open reverse switch is refused, nothing written.
        before = self.snapshot()
        with self.assertRaisesRegex(S.Refused, 'inverse-target-mismatch'):
            self.inverse()
        self.assertEqual(self.snapshot(), before)

        health_open = H.health(self.root, now=NOW + dt.timedelta(seconds=610), tasks=self.tasks,
                               lane='alpha', adapter_factory=lambda *a: None)
        self.assertEqual(health_open['observations'][0]['switch'], 'open')

        # Ordinary continuation: marks -> reserved switch-in note at generation 3.
        sent = self.resume(now=NOW + dt.timedelta(seconds=10), marks=MARKS)
        note = sent['checklist']['note']
        self.assertIsNotNone(note)

        # Exact admission: stale gen 1, aborted gen 2 and a wrong address at gen 3 all park.
        for gen, provider, addr in ((1, 'claude', CL), (2, 'codex', CX), (3, 'claude', EXEC_ID)):
            res = M.next_mail(self.root, 'alpha', gen, provider, addr, io.BytesIO())
            self.assertTrue(res['parked'], (gen, provider, addr))
            self.assertEqual(res['read'], [])
        out = io.BytesIO()
        fetched = M.next_mail(self.root, 'alpha', 3, 'claude', CL, out)
        self.assertFalse(fetched['parked'])
        self.assertEqual(fetched['read'], [note['id']])
        self.assertIn(b'claude/' + CL.encode() + b'/3', out.getvalue())

        self.claimed(by=CL, seconds=20)
        done = self.resume(now=NOW + dt.timedelta(seconds=25))
        self.assertTrue(done['complete'])
        self.assertEqual(done['steps'], ['done'] * 5)
        self.assertEqual(archive.read_bytes(), prior_bytes)  # never overwritten

        # A completed checklist cannot be inversed; a fresh forward switch starts cleanly.
        with self.assertRaisesRegex(S.Refused, 'no-open-switch-to-inverse'):
            self.inverse(target='codex', address=CX)
        self.forward(next_action='Fresh forward switch', now=NOW + dt.timedelta(seconds=40))
        self.assertEqual(self.live(), ('codex', CX, 4))

    def test_v4_inverse_keeps_held_and_unknown_custody(self):
        # Fresh creation switch CL (gen 1) -> NEW (gen 2), owner continuation to CAS.
        c1 = self.forward(next_action='Continue on fresh Codex', mailrooms=True,
                          create_plan=self.plan, executor=self.executor, grant_reader=lambda *a: True)
        create_req = c1['checklist']['lifecycle']['requests'][0]
        created_rb = dict(address=NEW, home=str(self.home), role='operator', model=self.plan['model'],
                          effort='high', preflight=True, created=True, bootstrap_only=True, pinned=True)
        self.forward(next_action='Continue on fresh Codex', mailrooms=True, executor=self.executor,
                     mailroom_result=S.terminal(create_req, 'RETURNED', 'verified', created_rb),
                     verify_result=lambda *a: True, grant_reader=lambda *a: True)
        post_cas = self.forward(next_action='Continue on fresh Codex', mailrooms=True,
                                grant_reader=lambda *a: True)['checklist']
        self.assertEqual(self.live(), ('codex', NEW, 2))
        pin_reqs = [r for r in post_cas['lifecycle']['requests'] if r['stage'] == 'pins']
        self.assertEqual(len(pin_reqs), 2)
        # Prior pins commissions end BLOCKED (terminal), so none is in flight.
        for req in pin_reqs:
            self.forward(next_action='Continue on fresh Codex', mailrooms=True, grant_reader=lambda *a: True,
                         mailroom_result=S.terminal(req, 'BLOCKED', 'native-pin-unavailable', {}))
        prior_bytes = S.state_path(self.root, 'alpha').read_bytes()
        pin_files = [self.root / 'inbox' / r['bridge'] / r['note']['filename'] for r in pin_reqs]
        pin_bytes = [p.read_bytes() for p in pin_files]

        # Unread U1 (with an unknown ring), held H1 (valid hold) and H2 (legacy hold).
        u1 = M.send(self.root, 'alpha', 'oracle', 'Ordinary', 'ORDINARY-UNREAD-BODY\n', now=NOW)
        h1 = M.send(self.root, 'alpha', 'oracle', 'Held valid', 'HELD-VALID-BODY\n', now=NOW)
        h2 = M.send(self.root, 'alpha', 'oracle', 'Held legacy', 'HELD-LEGACY-BODY\n', now=NOW)
        M.hold(self.root, 'alpha', 'oracle', 'waiting on owner', '2030-01-01T00:00:00Z', note=h1['id'])
        legacy_hold = self.root / 'inbox/logs' / ('note-hold-alpha--' + h2['filename'])
        legacy_hold.write_text('malformed legacy hold stays in force\n')
        h1_path = self.root / 'inbox/alpha' / h1['filename']
        h2_path = self.root / 'inbox/alpha' / h2['filename']
        h1_bytes, h2_bytes = h1_path.read_bytes(), h2_path.read_bytes()
        h1_hold = self.root / 'inbox/state' / ('note-hold-alpha--' + h1['filename'] + '.json')
        h1_hold_bytes = h1_hold.read_bytes()

        class UnknownAdapter:
            max_ring_bytes = 24576
            def status(self, address): return 'unknown'
            def ring(self, *args):
                return dict(outcome='returned-nonzero', path='none', reason='unknown',
                            fallback_count=0, submission='unknown')

        self.assertEqual(len(D.dispatch_lane(self.root, 'alpha', lambda *a: UnknownAdapter(), NOW)['attempts']), 1)
        ledger = self.root / 'inbox/mail-ledger.tsv'
        ledger_before = ledger.read_bytes()

        # Inverse back to (claude, CL): held note bodies are never opened.
        real_open = os.open
        def guard_held_open(path, *a, **kw):
            self.assertNotIn(Path(path), (h1_path, h2_path), 'held note body opened during inverse')
            return real_open(path, *a, **kw)
        with patch.object(os, 'open', side_effect=guard_held_open):
            inv = self.inverse(next_action='Resume on Claude with custody preserved',
                               grant_reader=lambda *a: True)
        state = inv['checklist']
        self.assertEqual(state['version'], 4)
        self.assertEqual(self.live(), ('claude', CL, 3))

        # Prior checklist kept verbatim: create readback NEW, both BLOCKED pins requests.
        [archive] = self.archives()
        self.assertEqual(archive.read_bytes(), prior_bytes)
        kept = json.loads(archive.read_bytes())
        self.assertEqual(kept['lifecycle']['requests'][0]['result']['readback']['address'], NEW)
        self.assertEqual([r['note']['id'] for r in kept['lifecycle']['requests'][1:]],
                         [r['note']['id'] for r in pin_reqs])
        # Nothing deleted, archived, unheld or replayed.
        self.assertEqual((h1_path.read_bytes(), h2_path.read_bytes()), (h1_bytes, h2_bytes))
        self.assertEqual(h1_hold.read_bytes(), h1_hold_bytes)
        self.assertTrue(legacy_hold.exists())
        self.assertTrue((self.root / 'inbox/alpha' / u1['filename']).exists())
        self.assertEqual([p.read_bytes() for p in pin_files], pin_bytes)
        self.assertEqual(ledger.read_bytes(), ledger_before)

        # The gen-2 unknown ring is released by transition; H1 and H2 stay held and excluded.
        g3 = D.dispatch_lane(self.root, 'alpha', lambda *a: UnknownAdapter(), NOW + dt.timedelta(seconds=6))
        self.assertEqual(g3['transition']['disposition'], 'released-by-transition')
        self.assertEqual(g3['transition']['prior_native_input'], 'unknown')
        self.assertEqual(g3['unread'], 1)

        # Ordinary v4 continuation: pins results, marks, switch-in, exact-address claim.
        kw = dict(next_action='Resume on Claude with custody preserved', mailrooms=True,
                  grant_reader=lambda *a: True)
        for req in [r for r in state['lifecycle']['requests'] if r['stage'] == 'pins']:
            side = 'from' if req['actor']['provider'] == 'codex' else 'to'
            proof = dict(address=state[side]['address'], pinned=(side == 'to'))
            if side == 'from':
                proof.update(archived=True, enumeration_complete=True)
            state = self.resume(now=NOW + dt.timedelta(seconds=10), verify_result=lambda *a: True,
                                mailroom_result=S.terminal(req, 'RETURNED', 'verified', {side: proof}),
                                **kw)['checklist']
        inv_note = self.resume(now=NOW + dt.timedelta(seconds=12), marks=MARKS, **kw)['checklist']['note']
        out = io.BytesIO()
        fetched = M.next_mail(self.root, 'alpha', 3, 'claude', CL, out)
        self.assertEqual(sorted(fetched['read']), sorted([u1['id'], inv_note['id']]))
        self.assertEqual(fetched['held'], 2)
        self.assertNotIn(b'HELD-VALID-BODY', out.getvalue())
        self.assertNotIn(b'HELD-LEGACY-BODY', out.getvalue())
        for note in (h1, h2):
            with self.assertRaisesRegex(ValueError, 'note held'):
                M.show_mail(self.root, 'alpha', 3, 'claude', CL, note['id'], io.BytesIO())
        for by, seconds in ((NEW, 20), (CL, 10)):
            self.claimed(by=by, seconds=seconds)
            self.assertFalse(self.resume(now=NOW + dt.timedelta(seconds=25), **kw)['complete'])
        self.claimed(by=CL, seconds=20)
        done = self.resume(now=NOW + dt.timedelta(seconds=25), **kw)
        self.assertTrue(done['complete'])
        self.assertEqual(done['checklist']['work'][0]['claimed_by'], CL)
        self.assertEqual(archive.read_bytes(), prior_bytes)

    def test_held_and_unknown_prior_switch_in_notes_keep_custody(self):
        # A: the prior switch-in note is held unread.
        fwd_note = self.forward(marks=MARKS)['checklist']['note']
        M.hold(self.root, 'alpha', 'oracle', 'hold prior switch-in', '2030-01-01T00:00:00Z', note=fwd_note['id'])
        fwd_path = self.root / 'inbox/alpha' / fwd_note['filename']
        fwd_hold = self.root / 'inbox/state' / ('note-hold-alpha--' + fwd_note['filename'] + '.json')
        fwd_bytes, hold_bytes = fwd_path.read_bytes(), fwd_hold.read_bytes()

        inv_note = self.inverse(marks=MARKS)['checklist']['note']
        self.assertNotEqual(inv_note['id'], fwd_note['id'])
        self.assertEqual(json.loads(self.archives()[0].read_bytes())['note'], fwd_note)
        self.assertEqual((fwd_path.read_bytes(), fwd_hold.read_bytes()), (fwd_bytes, hold_bytes))
        fetched = M.next_mail(self.root, 'alpha', 3, 'claude', CL, io.BytesIO())
        self.assertEqual(fetched['read'], [inv_note['id']])
        self.assertEqual(fetched['held'], 1)
        self.assertTrue(fwd_path.exists())

        # B: the prior switch-in was reserved but its send is unknown (crashed).
        self.claimed(by=CL, seconds=20)
        self.assertTrue(self.resume(now=NOW + dt.timedelta(seconds=25))['complete'])
        with patch.object(M, 'send', side_effect=OSError('uncertain switch-in send')):
            with self.assertRaises(OSError):
                self.forward(now=NOW + dt.timedelta(seconds=40), marks=MARKS)
        crashed = S.load_state(self.root, 'alpha')['note']
        self.assertIsNotNone(crashed)
        self.inverse(now=NOW + dt.timedelta(seconds=50))
        self.assertEqual(self.live(), ('claude', CL, 5))
        kept = [json.loads(p.read_bytes()) for p in self.archives()]
        self.assertIn(crashed, [k['note'] for k in kept])
        for folder in ('inbox/alpha', 'inbox/sent/alpha'):
            self.assertIsNone(M.find(M.folder(self.root / folder), crashed['id']))  # never replayed

    def test_pre_cas_inverse_closes_without_route_change(self):
        # Crash during the creation send: publication unknown, LANES still (claude, CL, 1).
        with patch.object(M, 'send', side_effect=OSError('uncertain create send')):
            with self.assertRaises(OSError):
                self.forward(next_action='Create fresh Codex', mailrooms=True, create_plan=self.plan,
                             executor=self.executor, grant_reader=lambda *a: True)
        before = self.snapshot()
        with self.assertRaisesRegex(S.Refused, 'inverse-prior-commission-in-flight'):
            self.inverse()
        self.assertEqual(self.snapshot(), before)

        # The unknown request is resolved first through the existing result import.
        req = S.load_state(self.root, 'alpha')['lifecycle']['requests'][0]
        self.forward(next_action='Create fresh Codex', mailrooms=True, executor=self.executor,
                     grant_reader=lambda *a: True,
                     mailroom_result=S.terminal(req, 'BLOCKED', 'native-create-unavailable', {}))
        h1 = M.send(self.root, 'alpha', 'oracle', 'Held pre-CAS', 'HELD-PRE-CAS\n', now=NOW)
        M.hold(self.root, 'alpha', 'oracle', 'owner hold', '2030-01-01T00:00:00Z', note=h1['id'])
        prior_bytes = S.state_path(self.root, 'alpha').read_bytes()
        table_before = self.table.read_bytes()

        before = self.snapshot()
        self.assertTrue(self.inverse(apply=False)['dry_run'])
        with self.assertRaisesRegex(S.Refused, 'inverse-close-takes-no-marks'):
            self.inverse(marks=MARKS)
        self.assertEqual(self.snapshot(), before)

        with patch.object(M, 'send', side_effect=AssertionError('pre-CAS inverse never sends')):
            done = self.inverse()
        self.assertTrue(done['complete'])
        self.assertEqual(done['claims_released'], 0)
        closed = done['checklist']
        self.assertEqual(closed['from'], closed['to'])
        self.assertEqual(closed['to'], dict(provider='claude', address=CL, generation=1))
        self.assertEqual(closed['lifecycle'], {'plan': None, 'requests': [], 'executor': None})
        self.assertEqual(self.table.read_bytes(), table_before)
        self.assertEqual((self.released, S.retired_rows(self.root)), ([], set()))
        [archive] = self.archives()
        self.assertEqual(archive.read_bytes(), prior_bytes)
        self.assertTrue((self.root / 'inbox/alpha' / h1['filename']).exists())
        self.assertTrue(M.holds(self.root, 'alpha', h1['filename']))
        health = H.health(self.root, now=NOW + dt.timedelta(seconds=700), tasks=self.tasks,
                          lane='alpha', adapter_factory=lambda *a: None)
        self.assertEqual(health['observations'][0]['switch'], 'complete')

        # Pre-CAS after creation RETURNED: the created address survives only in the archive.
        S.state_path(self.root, 'alpha').unlink()
        c1 = self.forward(next_action='Create fresh Codex', now=NOW + dt.timedelta(seconds=20),
                          mailrooms=True, create_plan=self.plan, executor=self.executor,
                          grant_reader=lambda *a: True)
        req = c1['checklist']['lifecycle']['requests'][0]
        created_rb = dict(address=NEW, home=str(self.home), role='operator', model=self.plan['model'],
                          effort='high', preflight=True, created=True, bootstrap_only=True, pinned=True)
        stopped = self.forward(next_action='Create fresh Codex', now=NOW + dt.timedelta(seconds=20),
                               mailrooms=True, executor=self.executor, verify_result=lambda *a: True,
                               mailroom_result=S.terminal(req, 'RETURNED', 'verified', created_rb),
                               grant_reader=lambda *a: True)
        self.assertEqual(stopped['steps'], ['creation-returned'])
        self.assertTrue(self.inverse(now=NOW + dt.timedelta(seconds=25))['complete'])
        self.assertEqual(self.table.read_bytes(), table_before)
        kept = [json.loads(p.read_bytes()) for p in self.archives()]
        self.assertIn(NEW, [r['result']['readback'].get('address') for k in kept
                            for r in k['lifecycle']['requests'] if r['result']])

        # A closed checklist is replaced by the next ordinary switch.
        self.forward(now=NOW + dt.timedelta(seconds=30))
        self.assertEqual(self.live(), ('codex', CX, 2))

    def test_in_flight_prior_pins_commission_refused(self):
        post_cas = self.forward(mailrooms=True, grant_reader=lambda *a: True)['checklist']
        self.assertEqual(self.live(), ('codex', CX, 2))
        pins = [r for r in post_cas['lifecycle']['requests'] if r['stage'] == 'pins']
        self.assertTrue(pins and all(r['publication'] == 'published' and r['result'] is None for r in pins))
        before = self.snapshot()
        with self.assertRaisesRegex(S.Refused, 'inverse-prior-commission-in-flight'):
            self.inverse(grant_reader=lambda *a: True)
        self.assertEqual(self.snapshot(), before)
        # A terminal UNKNOWN result keeps the inverse refused.
        for req in pins:
            self.forward(mailrooms=True, grant_reader=lambda *a: True,
                         mailroom_result=S.terminal(req, 'UNKNOWN', 'native-readback-timeout', {}))
        before = self.snapshot()
        with self.assertRaisesRegex(S.Refused, 'inverse-prior-commission-in-flight'):
            self.inverse(grant_reader=lambda *a: True)
        self.assertEqual(self.snapshot(), before)

    def test_same_provider_rollover_inverse(self):
        self.forward(marks=MARKS)
        M.next_mail(self.root, 'alpha', 2, 'codex', CX, io.BytesIO())
        self.claimed(by=CX, seconds=10)
        self.assertTrue(self.forward(now=NOW + dt.timedelta(seconds=15))['complete'])
        self.forward(address=NEW, next_action='Rollover to NEW', now=NOW + dt.timedelta(seconds=20))
        self.assertEqual(self.live(), ('codex', NEW, 3))

        before = self.snapshot()
        for target, addr in (('codex', None), ('codex', NEW), ('claude', CL)):
            with self.assertRaisesRegex(S.Refused, 'inverse-target-mismatch'):
                self.inverse(target=target, address=addr, now=NOW + dt.timedelta(seconds=25))
        self.assertEqual(self.snapshot(), before)

        self.inverse(target='codex', address=CX, now=NOW + dt.timedelta(seconds=25))
        self.assertEqual(self.live(), ('codex', CX, 4))
        with self.assertRaisesRegex(S.Refused, 'inverse-target-mismatch'):
            self.inverse(target='codex', address=CX, now=NOW + dt.timedelta(seconds=30))

    def test_existing_guards_refuse_before_any_write(self):
        with self.assertRaisesRegex(S.Refused, 'no-open-switch-to-inverse'):
            self.inverse()
        self.forward()
        before = self.snapshot()

        def unchanged():
            self.assertEqual(self.snapshot(), before)
            self.assertEqual(self.archives(), [])

        # Existing lane-hold guard.
        hold_file = self.root / 'inbox/state/hold-alpha.json'
        hold_file.write_text(json.dumps({'owner': 'oracle', 'reason': 'paused',
                                         'review_at': '2030-01-01T00:00:00Z'}))
        with self.assertRaisesRegex(ValueError, 'lane held'):
            self.inverse()
        unchanged()
        hold_file.unlink()

        # Existing next-action bound.
        with self.assertRaisesRegex(S.Refused, 'bounded-next-action-required'):
            self.inverse(next_action=None)
        unchanged()

        # Lifecycle inputs are not part of an inverse.
        for extra in (dict(create_plan=self.plan), dict(executor=self.executor),
                      dict(mailroom_result={'request_id': 'x'})):
            with self.assertRaisesRegex(S.Refused, 'inverse-takes-no-lifecycle-input'):
                self.inverse(**extra)
        unchanged()

        # Route moved outside the checklist.
        rows = L.read_lanes(self.table)
        rows['alpha']['generation'] = 9
        self.table.write_bytes(L.encode_lanes(rows))
        with self.assertRaisesRegex(S.Refused, 'inverse-route-drifted'):
            self.inverse()
        self.table.write_bytes(before[0])
        unchanged()

        # A different sibling under the archive name is never overwritten.
        prior = S.state_path(self.root, 'alpha').read_bytes()
        clash = (self.root / 'inbox/logs'
                 / ('switch-alpha.inversed-2-' + hashlib.sha256(prior).hexdigest()[:16] + '.state'))
        clash.write_bytes(b'other bytes\n')
        with self.assertRaisesRegex(S.Refused, 'inverse-archive-conflict'):
            self.inverse()
        self.assertEqual(clash.read_bytes(), b'other bytes\n')
        self.assertEqual(self.table.read_bytes(), before[0])
        clash.unlink()

        # Interrupted after the archive: the retry reuses the same archive.
        with patch.object(S, 'save_state', side_effect=OSError('synthetic crash after archive')):
            with self.assertRaises(OSError):
                self.inverse()
        self.assertEqual(len(self.archives()), 1)
        self.assertEqual(self.table.read_bytes(), before[0])
        self.inverse()
        [archive] = self.archives()
        self.assertEqual(archive.read_bytes(), prior)
        self.assertEqual(self.live(), ('claude', CL, 3))

    def test_crash_after_inverse_cas_resumes_through_ordinary_continuation(self):
        self.forward()
        real_publish = L.publish_lanes
        def crash_publish(*a, **kw):
            real_publish(*a, **kw)
            raise OSError('synthetic crash after inverse CAS')
        with patch.object(L, 'publish_lanes', side_effect=crash_publish):
            with self.assertRaises(OSError):
                self.inverse()
        self.assertEqual(self.live(), ('claude', CL, 3))
        resumed = self.resume()
        self.assertEqual(resumed['steps'][:2], ['done', 'done'])
        self.assertEqual(len(self.archives()), 1)

    def test_unauthorized_inverse_refused_by_existing_guards(self):
        """No target grant or no committed handoff: refused, nothing written."""
        self.forward()
        before = self.snapshot()
        def no_grant(*a):
            raise ValueError('target grant refused')
        with self.assertRaisesRegex(ValueError, 'target grant refused'):
            self.inverse(grants=no_grant)
        for handoff in (None, 'a' * 40):
            with self.assertRaises(ValueError):
                self.inverse(handoff=handoff)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.archives(), [])

        # CLI: apply without a committed handoff exits 2; dry-run exits 0; nothing written.
        err = io.StringIO()
        with patch.object(sys, 'stderr', err):
            rc = S.main(['--root', str(self.root), 'alpha', 'claude', '--address', CL, '--inverse',
                         '--apply', '--next-action', 'Inverse without handoff'])
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(err.getvalue())['error'], 'switch-refused')
        out = io.StringIO()
        with patch.object(sys, 'stdout', out):
            rc = S.main(['--root', str(self.root), 'alpha', 'claude', '--address', CL, '--inverse',
                         '--next-action', 'Dry run inverse'])
        self.assertEqual(rc, 0)
        self.assertTrue(json.loads(out.getvalue())['dry_run'])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.archives(), [])

    def test_unsupported_antigravity_target_stays_refused(self):
        rows = L.read_lanes(self.table)
        rows['alpha']['active_provider'] = 'antigravity'
        self.table.write_bytes(L.encode_lanes(rows))
        self.forward()
        before = self.snapshot()
        with self.assertRaisesRegex(S.Refused, 'target approvals gate unsupported'):
            self.inverse(target='antigravity', address='agy-native', grants=S.gate)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.archives(), [])


class PrimaryInverseRefusedTest(_EnvMixin, unittest.TestCase):
    """Inverse of a primary switch stays refused."""

    def setUp(self):
        self._isolate_env()
        self.tmp = tempfile.TemporaryDirectory(prefix='mail-switch-inv-pri-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.home = self.root / 'home'
        for p in ('inbox/oracle', 'inbox/sent/oracle', 'inbox/logs', 'inbox/state', 'operators', 'home'):
            (self.root / p).mkdir(parents=True)
        for name in config.DEFAULT_PRIMARY_DOCUMENTS:
            path = self.home / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('Synthetic primary ' + name + '\n')
        (self.home / 'JOURNAL.md').write_text('## Latest synthetic entry\n')
        _git(self.home, 'init', '-q')
        _git(self.home, 'add', '-A')
        _git(self.home, '-c', 'user.name=Synthetic', '-c', 'user.email=synthetic@example.invalid',
             'commit', '-qm', 'Save primary checkpoint')
        self.sha = _git(self.home, 'rev-parse', 'HEAD').strip()
        base = dict(zip(L.FIELDS, ('oracle', 'Oracle', str(self.home), 'oracle', 'claude', CL, '', '', 1)))
        rows = {'oracle': base}
        rows.update(_bridge_rows(base))
        self.table = self.root / 'operators/LANES.tsv'
        self.table.write_bytes(L.encode_lanes(rows))
        self.lock = self.root / 'operators/ORACLE-LOCK'
        self.lock.write_bytes(S.encode_keeper(dict(
            holder='claude', session=CL, since=NOW.isoformat(), note='Synthetic primary keeper')))
        self.plan = dict(key='oracle', role='oracle', home=str(self.home), provider='codex',
                         model='approved-test-model', effort='high', handoff=self.sha,
                         settled=True, custody='synthetic primary custody')
        self.executor = dict(provider='claude', address=EXEC_ID,
                             authorization='synthetic original human authorization reference')
        self.proof = dict(authorization='synthetic primary approval reference',
                          quiescence='synthetic primary safe checkpoint',
                          target=dict(home=str(self.home), provider='codex', address=NEW))

    def run_primary(self, target, **kwargs):
        args = dict(apply=True, handoff=self.sha, next_action='Switch primary', now=NOW,
                    tasks=lambda *a, **k: [], grants=lambda *a: None, release=lambda *a: 0)
        args.update(kwargs)
        return S.run_switch(self.root, 'oracle', target, **args)

    def frozen(self):
        return (self.table.read_bytes(), self.lock.read_bytes(),
                sorted(p.name for p in (self.root / 'inbox/logs').glob('switch-*')))

    def test_primary_inverse_refused_without_switch_pre_cas_and_post_cas(self):
        before = self.frozen()
        with self.assertRaisesRegex(S.Refused, 'only operator lanes switch here'):
            self.run_primary('claude', address=CL, inverse=True)
        self.assertEqual(self.frozen(), before)

        c1 = self.run_primary('codex', primary_evidence=self.proof, mailrooms=True, create_plan=self.plan,
                              executor=self.executor, grant_reader=lambda *a: True)
        before = self.frozen()
        state_pre = S.state_path(self.root, 'oracle').read_bytes()
        with self.assertRaisesRegex(S.Refused, 'primary-switch-inverse-refused'):
            self.run_primary('claude', address=CL, mailrooms=True, inverse=True)
        self.assertEqual(self.frozen(), before)
        self.assertEqual(S.state_path(self.root, 'oracle').read_bytes(), state_pre)

        req = c1['checklist']['lifecycle']['requests'][0]
        created_rb = dict(address=NEW, home=str(self.home), role='oracle', model=self.plan['model'],
                          effort='high', preflight=True, created=True, bootstrap_only=True, pinned=False)
        self.run_primary('codex', primary_evidence=self.proof, mailrooms=True, executor=self.executor,
                         mailroom_result=S.terminal(req, 'RETURNED', 'verified', created_rb),
                         verify_result=lambda *a: True, grant_reader=lambda *a: True)
        v5 = self.run_primary('codex', primary_evidence=self.proof, mailrooms=True,
                              grant_reader=lambda *a: True)['checklist']
        self.assertEqual(v5['version'], 5)
        before = self.frozen()
        state_v5 = S.state_path(self.root, 'oracle').read_bytes()
        with self.assertRaisesRegex(S.Refused, 'primary-switch-inverse-refused'):
            self.run_primary('claude', address=CL, mailrooms=True, inverse=True)
        self.assertEqual(self.frozen(), before)
        self.assertEqual(S.state_path(self.root, 'oracle').read_bytes(), state_v5)

        err = io.StringIO()
        with patch.object(sys, 'stderr', err):
            rc = S.main(['--root', str(self.root), 'oracle', 'claude', '--address', CL,
                         '--mailrooms', '--inverse', '--apply', '--handoff', self.sha,
                         '--next-action', 'Inverse primary via CLI'])
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(err.getvalue())['reason'], 'primary-switch-inverse-refused')
        self.assertEqual(self.frozen(), before)


if __name__ == '__main__':
    unittest.main()
