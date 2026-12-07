#!/usr/bin/python3
"""Synthetic commission-based operator (v4) and primary (v5) lifecycle fixtures.

No native app, provider CLI, live grants, live task store, or acceptance claim.
"""
import datetime as dt
import io
import json
import os
os.environ['TRANSMOGRIFY_MAIL_TEST'] = '1'
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'ops/lib'))
import mail_cli as M
import mail_config as config
import mail_lanes as L
import mail_switch as S
import mail_dispatch as D
import mail_relay as R

NOW = dt.datetime(2020, 1, 2, 17, tzinfo=dt.timezone.utc)
CL = 'local_11111111-1111-4111-8111-111111111111'
CX = '22222222-2222-4222-8222-222222222222'
NEW = '33333333-3333-4333-8333-333333333333'
ORACLE_ID = '99999999-9999-4999-8999-999999999999'
EXEC_ID = 'local_77777777-7777-4777-8777-777777777777'

ISOLATED_ENV = (
    'AO_PROFILE', 'AO_ORACLE_KEY', 'AO_MAIL_INBOX', 'AO_MAIL_SENT',
    'AO_MAIL_LANES', 'AO_MAIL_KEEPER', 'AO_MAIL_GRANT_READER',
    'AO_MAIL_PRIMARY_GATE', 'AO_MAIL_PRIMARY_DOCS', 'AO_MAIL_TASK_CLI',
)


def _bridge_rows(base_row):
    rows, addresses = {}, {}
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
        addresses[provider] = identity
    return rows, addresses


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


class OperatorLifecycleJourney(_EnvMixin, unittest.TestCase):
    """v4 operator Mailroom lifecycle: synthetic commissions only."""

    def setUp(self):
        self._isolate_env()
        self.tmp = tempfile.TemporaryDirectory(prefix='mail-switch-lc-op-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.home = self.root / 'home'
        for p in ('inbox/alpha', 'inbox/sent/alpha', 'inbox/logs', 'inbox/state', 'operators', 'home'):
            (self.root / p).mkdir(parents=True)
        self.row = dict(zip(L.FIELDS, ('alpha', 'Alpha', str(self.home), 'operator', 'claude', CL, CX, 'agy-native', 1)))
        rows = {'alpha': self.row}
        bridges, self.bridge_addresses = _bridge_rows(self.row)
        rows.update(bridges)
        rows['oracle'] = dict(self.row, key='oracle', name='Oracle', role='oracle', active_provider='codex',
                              claude_address='', codex_address=ORACLE_ID, antigravity_address='')
        self.table = self.root / 'operators/LANES.tsv'
        self.table.write_bytes(L.encode_lanes(rows))
        self.lock = self.root / 'operators/ORACLE-LOCK'
        self.lock.write_bytes(S.encode_keeper(dict(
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
                         settled=True, custody='synthetic owner retains old results')
        self.executor = dict(provider='claude', address=EXEC_ID,
                             authorization='synthetic original human authorization reference')

    def tasks(self, lane, ready=False):
        return [r for r in self.rows if not ready or r['status'] == 'open']

    def gate(self, root, key, to):
        self.gates.append((key, to))

    def release(self, lane, by):
        self.released.append((lane, by))
        return 1 if len(self.released) == 1 else 0

    def claimed(self, by=NEW, seconds=10):
        self.rows = [dict(id='t-existing', owner='alpha', status='working', claimed_by=by,
                          hold=None, claimed_at=(NOW + dt.timedelta(seconds=seconds)).isoformat())]

    def lc(self, **kwargs):
        args = dict(apply=True, handoff=self.sha, next_action='Continue existing synthetic task',
                    now=NOW, tasks=self.tasks, grants=self.gate, release=self.release,
                    mailrooms=True, grant_reader=lambda *a: True)
        saved = S.load_state(self.root, 'alpha')
        if 'create_plan' in kwargs or (saved and saved['version'] == 4 and not saved['to']['address']
                                       and not S.creation_returned(saved)):
            args['executor'] = self.executor
        args.update(kwargs)
        return S.run_switch(self.root, 'alpha', 'codex', **args)

    def response(self, request, status='RETURNED', readback=None):
        return S.terminal(request, status, 'synthetic-owner-readback', readback or {})

    def created(self):
        return dict(address=NEW, home=str(self.home), role='operator', model=self.plan['model'],
                    effort='high', preflight=True, created=True, bootstrap_only=True, pinned=True)

    def import_creation(self, request, **kwargs):
        table, keeper = self.table.read_bytes(), self.lock.read_bytes()
        result = self.lc(mailroom_result=self.response(request, readback=self.created()),
                         verify_result=lambda *a: True, **kwargs)
        self.assertEqual(result['steps'], ['creation-returned'])
        self.assertEqual(result['checklist']['to']['address'], '')
        self.assertEqual((self.table.read_bytes(), self.lock.read_bytes()), (table, keeper))
        return result

    def test_operator_creation_stop_boundary_then_owner_continuation_and_close(self):
        before, keeper = self.table.read_bytes(), self.lock.read_bytes()
        first = self.lc(create_plan=self.plan)
        self.assertEqual(first['steps'], ['creation-open'])
        self.assertEqual((self.table.read_bytes(), self.lock.read_bytes()), (before, keeper))
        self.assertEqual(self.gates, [])
        self.assertEqual(self.released, [])
        self.assertIsNone(first['checklist']['note'])

        request = first['checklist']['lifecycle']['requests'][0]
        reply = self.response(request, readback=self.created())
        with self.assertRaisesRegex(S.Refused, 'owner-verified'):
            self.lc(mailroom_result=reply)
        bad_effort = self.response(request, readback=dict(self.created(), effort='low'))
        with self.assertRaisesRegex(S.Refused, 'creation-readback'):
            self.lc(mailroom_result=bad_effort, verify_result=lambda *a: True)
        bad_pin = self.response(request, readback=dict(self.created(), pinned=False))
        with self.assertRaisesRegex(S.Refused, 'creation-readback'):
            self.lc(mailroom_result=bad_pin, verify_result=lambda *a: True)

        stopped = self.import_creation(request)
        self.assertEqual(stopped['created_address'], NEW)
        self.assertEqual(self.gates, [])
        self.assertEqual(self.released, [])
        with self.assertRaisesRegex(S.Refused, 'creation-stage-only'):
            self.lc(executor=self.executor)

        # Separate ordinary owner continuation (no executor).
        continued = self.lc()
        state = continued['checklist']
        self.assertEqual(state['to']['address'], NEW)
        self.assertEqual(L.resolve(L.read_lanes(self.table), 'alpha')['address'], NEW)
        self.assertEqual(self.released, [('alpha', CL)])
        self.assertIn(('claude', CL), S.retired_rows(self.root))
        self.assertIsNone(state['note'])
        self.assertEqual(len(state['lifecycle']['requests']), 3)

        for req in [r for r in state['lifecycle']['requests'] if r['stage'] == 'pins']:
            side = 'from' if req['actor']['provider'] == 'claude' else 'to'
            proof = dict(address=state[side]['address'], pinned=(side == 'to'))
            if side == 'from':
                proof.update(archived=True, enumeration_complete=True)
            state = self.lc(mailroom_result=self.response(req, readback={side: proof}),
                            verify_result=lambda *a: True)['checklist']
        self.assertIsNone(state['note'])
        sent = self.lc(marks=['old-pin=owner observed', 'new-pin=owner observed', 'model-readback=gap:synthetic'])
        self.assertIsNotNone(sent['checklist']['note'])
        self.assertFalse(sent['complete'])
        M.next_mail(self.root, 'alpha', 2, 'codex', NEW, io.BytesIO())
        # v4 completion binds to a post-switch-in claim by the exact incoming address.
        for by, seconds in ((CL, 10), (ORACLE_ID, 10), ('alpha', 10), (NEW, -1)):
            self.claimed(by=by, seconds=seconds)
            pending = self.lc()
            self.assertFalse(pending['complete'])
            self.assertEqual(pending['checklist']['work'], [])
            self.assertIsNone(pending['checklist']['done_at'])
        # Guarded idle stays refused while actual (foreign) working work remains.
        self.claimed(by=CL)
        with self.assertRaisesRegex(ValueError, 'idle-ok refused'):
            self.lc(marks=['idle-ok=nothing'])
        self.rows = [dict(r, claimed_by=CL) for r in self.rows] + [
            dict(id='t-new', owner='alpha', status='working', claimed_by=NEW, hold=None,
                 claimed_at=(NOW + dt.timedelta(seconds=10)).isoformat())]
        done = self.lc()
        self.assertTrue(done['complete'])
        self.assertEqual([(r['id'], r['claimed_by']) for r in done['checklist']['work']], [('t-new', NEW)])
        self.assertEqual(self.lock.read_bytes(), keeper)

    def test_ordinary_operator_fetch_needs_no_primary_keeper(self):
        self.lock.unlink()
        note = M.send(self.root, 'alpha', 'synthetic-sender', 'Ordinary', 'OPERATOR-BODY\n')
        out = io.BytesIO()
        result = M.next_mail(self.root, 'alpha', 1, 'claude', CL, out)
        self.assertFalse(result['parked'])
        self.assertEqual(result['read'], [note['id']])
        self.assertIn(b'OPERATOR-BODY', out.getvalue())
        # The primary tuple in the same table parks without a keeper, before any folder use.
        out = io.BytesIO()
        self.assertTrue(M.next_mail(self.root, 'oracle', 1, 'codex', ORACLE_ID, out)['parked'])
        self.assertEqual(out.getvalue(), b'lane moved, you are parked\n')

    def test_executor_validation_and_changed_context_refuse_without_effects(self):
        before = self.table.read_bytes()
        with self.assertRaisesRegex(S.Refused, 'designated-lifecycle-executor-required'):
            self.lc(create_plan=self.plan, executor=None)
        bridge = dict(self.executor, provider='codex', address=self.bridge_addresses['codex'])
        with self.assertRaisesRegex(S.Refused, 'mailroom-cannot-be-lifecycle-executor'):
            self.lc(create_plan=self.plan, executor=bridge)
        self.assertFalse(S.state_path(self.root, 'alpha').exists())

        first = self.lc(create_plan=self.plan)['checklist']
        reply = self.response(first['lifecycle']['requests'][0], readback=self.created())
        for wrong in (None, dict(self.executor, address=ORACLE_ID, provider='codex'),
                      dict(self.executor, authorization='other ref')):
            with self.assertRaisesRegex(S.Refused, 'lifecycle-executor-mismatch'):
                self.lc(executor=wrong, mailroom_result=reply, verify_result=lambda *a: True)

        keeper_before = self.lock.read_bytes()
        self.lock.write_bytes(S.encode_keeper(dict(
            holder='codex', session=ORACLE_ID,
            since=(NOW + dt.timedelta(seconds=1)).isoformat(), note='Re-issued keeper')))
        with patch.object(M, 'send', side_effect=AssertionError('no commission after context change')):
            with self.assertRaisesRegex(S.Refused, 'authorization-context-changed'):
                self.lc(mailroom_result=reply, verify_result=lambda *a: True)
        self.assertEqual(self.table.read_bytes(), before)
        self.assertIsNone(S.load_state(self.root, 'alpha')['lifecycle']['requests'][0]['result'])
        self.lock.write_bytes(keeper_before)

    def test_grant_absent_native_refusal_unknown_and_crash_never_replay(self):
        first = self.lc(create_plan=self.plan, grant_reader=lambda *a: False)['checklist']
        request = first['lifecycle']['requests'][0]
        self.assertEqual(request['publication'], 'blocked')
        self.assertEqual(request['result']['status'], 'BLOCKED')
        with patch.object(M, 'send', side_effect=AssertionError('no retry of blocked creation')):
            self.lc(create_plan=self.plan)

        # Simulate native refusal on an admitted creation request.
        request['result'] = None
        request['publication'] = 'published'
        S.save_state(self.root, first)
        refused = self.response(request, 'BLOCKED')
        refused['reason'] = 'native-user-origin-required'
        self.lc(mailroom_result=refused)
        self.assertEqual(L.resolve(L.read_lanes(self.table), 'alpha')['address'], CL)

        # Fresh state: UNKNOWN terminal preserves custody and never replays.
        S.state_path(self.root, 'alpha').unlink()
        state = self.lc(create_plan=self.plan)['checklist']
        req = state['lifecycle']['requests'][0]
        self.lc(mailroom_result=self.response(req, 'UNKNOWN'))
        with patch.object(M, 'send', side_effect=AssertionError('no second create')):
            self.lc()
        saved = S.load_state(self.root, 'alpha')
        self.assertEqual(saved['lifecycle']['plan']['custody'], self.plan['custody'])
        self.assertEqual(saved['lifecycle']['requests'][0]['result']['status'], 'UNKNOWN')

        # Fresh state: crash during send leaves publication=unknown and never republishes.
        S.state_path(self.root, 'alpha').unlink()
        with patch.object(M, 'send', side_effect=OSError('uncertain publication')):
            with self.assertRaises(OSError):
                self.lc(create_plan=self.plan)
        with patch.object(M, 'send', side_effect=AssertionError('unknown missing envelope never replays')):
            self.lc()
        self.assertEqual(S.load_state(self.root, 'alpha')['lifecycle']['requests'][0]['publication'], 'unknown')

    def test_archived_commission_held_target_partial_enum_and_explicit_v1_migration(self):
        first = self.lc(create_plan=self.plan)['checklist']
        req = first['lifecycle']['requests'][0]
        bridge = req['bridge']
        M.next_mail(self.root, bridge, 1, 'codex', self.bridge_addresses['codex'], io.BytesIO())
        self.lc()
        self.assertIsNone(M.find(self.root / 'inbox' / bridge, req['note']['id']))
        self.assertIsNotNone(M.find(self.root / 'inbox/sent' / bridge, req['note']['id']))

        # Lane hold refuses before commission/route.
        (self.root / 'inbox/logs/hold-alpha').write_text('owner=oracle\nreason=held\nreview_at=2030-01-01T00:00:00Z\n')
        with self.assertRaisesRegex(S.Refused, 'held'):
            self.lc()
        (self.root / 'inbox/logs/hold-alpha').unlink()

        # Reset and test explicit v1 -> v4 migration + partial enumeration refusal.
        S.state_path(self.root, 'alpha').unlink()
        legacy = S.run_switch(self.root, 'alpha', 'codex', apply=True, handoff=self.sha,
                              next_action='Continue existing synthetic task', now=NOW,
                              tasks=self.tasks, grants=self.gate, release=self.release)['checklist']
        self.assertEqual(legacy['version'], 1)
        migrated = self.lc(marks=['old-pin=obs', 'new-pin=obs', 'model-readback=gap:synthetic'])['checklist']
        self.assertEqual(migrated['version'], 4)
        self.assertEqual(migrated['started_at'], legacy['started_at'])
        self.assertIsNone(migrated['note'])  # marks alone do not replace terminal pin results

        old_req = next(r for r in migrated['lifecycle']['requests'] if r['actor']['provider'] == 'claude')
        partial = self.response(old_req, readback={'from': dict(
            address=CL, pinned=False, archived=True, enumeration_complete=False)})
        with self.assertRaisesRegex(S.Refused, 'pin-archive-readback'):
            self.lc(mailroom_result=partial, verify_result=lambda *a: True)


class PrimaryLifecycleJourney(_EnvMixin, unittest.TestCase):
    """v5 paired primary lifecycle, synthetic only: no native app, grants or task DB."""

    def setUp(self):
        self._isolate_env()
        self.tmp = tempfile.TemporaryDirectory(prefix='mail-switch-lc-pri-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.home = self.root / 'home'
        for p in ('inbox/oracle', 'inbox/sent/oracle', 'inbox/logs', 'inbox/state', 'operators', 'home'):
            (self.root / p).mkdir(parents=True)
        for name in config.DEFAULT_PRIMARY_DOCUMENTS:
            path = self.home / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('Synthetic current primary ' + name + '\n')
        (self.home / 'JOURNAL.md').write_text('OLDER BODY NOT LOADED\n' * 3000 + '\n## Latest synthetic decision\n')
        _git(self.home, 'init', '-q')
        _git(self.home, 'add', '-A')
        _git(self.home, '-c', 'user.name=Synthetic', '-c', 'user.email=synthetic@example.invalid',
             'commit', '-qm', 'Save primary checkpoint')
        self.sha = _git(self.home, 'rev-parse', 'HEAD').strip()

        base = dict(zip(L.FIELDS, ('oracle', 'Oracle', str(self.home), 'oracle', 'claude', CL, '', '', 1)))
        rows = {'oracle': base}
        bridges, self.bridge_addresses = _bridge_rows(base)
        rows.update(bridges)
        self.table = self.root / 'operators/LANES.tsv'
        self.table.write_bytes(L.encode_lanes(rows))
        self.lock = self.root / 'operators/ORACLE-LOCK'
        self.old_keeper = dict(holder='claude', session=CL, since=NOW.isoformat(),
                               note='Synthetic keeper; only the human authorizes transfer.')
        self.lock.write_bytes(S.encode_keeper(self.old_keeper))
        self.rows = []
        self.gates = []
        self.released = []
        self.plan = dict(key='oracle', role='oracle', home=str(self.home), provider='codex',
                         model='approved-test-model', effort='high', handoff=self.sha,
                         settled=True, custody='synthetic owner retains old results')
        self.executor = dict(provider='claude', address=EXEC_ID,
                             authorization='synthetic original human authorization reference')
        self.proof = dict(authorization='synthetic exact old-to-new approval reference',
                          quiescence='synthetic old owner safe checkpoint, no outstanding effects',
                          target=dict(home=str(self.home), provider='codex', address=NEW))
        self.marks = ['old-pin=synthetic old readback', 'new-pin=synthetic new readback',
                      'model-readback=gap:synthetic no native readback']

    def tasks(self, lane, ready=False):
        return [r for r in self.rows if not ready or r['status'] == 'open']

    def gate(self, root, key, to):
        self.gates.append((key, to))

    def release(self, lane, by):
        self.released.append((lane, by))
        return 1

    def run_lc(self, **kwargs):
        args = dict(apply=True, handoff=self.sha, next_action='Continue existing primary task',
                    now=NOW, tasks=self.tasks, grants=self.gate, release=self.release,
                    primary_evidence=self.proof, mailrooms=True, grant_reader=lambda *a: True)
        saved = S.load_state(self.root, 'oracle')
        if 'create_plan' in kwargs or (saved and saved['version'] == 4 and not saved['to']['address']
                                       and not S.creation_returned(saved)):
            args['executor'] = self.executor
        args.update(kwargs)
        return S.run_switch(self.root, 'oracle', 'codex', **args)

    def created(self):
        return dict(address=NEW, home=str(self.home), role='oracle', model=self.plan['model'],
                    effort='high', preflight=True, created=True, bootstrap_only=True, pinned=False)

    def open_creation(self):
        return self.run_lc(create_plan=self.plan)['checklist']['lifecycle']['requests'][0]

    def import_creation(self, request, **kwargs):
        reply = S.terminal(request, 'RETURNED', 'synthetic-owner-readback', self.created())
        result = self.run_lc(mailroom_result=reply, verify_result=lambda *a: True, **kwargs)
        self.assertEqual(result['steps'], ['creation-returned'])
        return result

    def create(self, **kwargs):
        self.import_creation(self.open_creation())
        return self.run_lc(**kwargs)

    def fetch(self, gen=2, provider='codex', address=NEW):
        return M.next_mail(self.root, 'oracle', gen, provider, address, io.BytesIO())

    def claimed(self, by=NEW, seconds=10):
        self.rows = [dict(id='t-existing', owner='oracle', status='working', claimed_by=by,
                          hold=None, claimed_at=(NOW + dt.timedelta(seconds=seconds)).isoformat())]

    def pins(self, state):
        return [r for r in state['lifecycle']['requests'] if r['stage'] == 'pins']

    def pin_reply(self, state, request):
        side = 'to' if request['actor']['provider'] == state['to']['provider'] else 'from'
        proof = dict(address=state[side]['address'], pinned=(side == 'to'))
        if side == 'from':
            proof.update(archived=True, enumeration_complete=True)
        return S.terminal(request, 'RETURNED', 'synthetic-owner-readback', {side: proof})

    def inbox(self, lane='oracle'):
        return sorted(p.name for p in (self.root / 'inbox' / lane).iterdir() if p.name.endswith('.md'))

    def test_executor_import_stops_at_creation_returned_then_owner_pairs_once(self):
        request = self.open_creation()
        table, keeper = self.table.read_bytes(), self.lock.read_bytes()
        record = S.load_state(self.root, 'oracle')['lifecycle']['executor']
        reply = S.terminal(request, 'RETURNED', 'synthetic-owner-readback', self.created())

        def forbidden(obj, name):
            return patch.object(obj, name, side_effect=AssertionError('post-creation effect in executor call'))

        with forbidden(L, 'publish_lanes'), forbidden(S, '_publish_primary_lanes'), forbidden(S, 'prepare_pair'), \
                forbidden(S, '_write_keeper'), forbidden(S, 'finish_keeper'), forbidden(S, 'retire_address'), \
                forbidden(S, 'send_switch_note'), forbidden(M, 'send'), forbidden(S, 'primary_checkpoint'):
            result = self.run_lc(mailroom_result=reply, verify_result=lambda *a: True,
                                 release=lambda *a: self.fail('claim release in executor call'))
        self.assertEqual((result['steps'], result['created_address'], result['complete']),
                         (['creation-returned'], NEW, False))
        self.assertEqual((self.table.read_bytes(), self.lock.read_bytes()), (table, keeper))
        self.assertEqual(self.released, [])
        self.assertEqual(S.retired_rows(self.root), set())
        self.assertEqual(self.inbox(), [])
        self.assertEqual(self.gates, [])

        # Re-presenting executor after creation RETURNED refuses.
        with self.assertRaisesRegex(S.Refused, 'designated-executor-creation-stage-only'):
            self.run_lc(executor=self.executor)

        # Separate ordinary owner continuation pairs once.
        continued = self.run_lc(now=NOW + dt.timedelta(seconds=5))
        state = continued['checklist']
        self.assertEqual((state['version'], state['to']['address'], state['lifecycle']['executor']), (5, NEW, record))
        self.assertEqual(S.keeper_phase(self.root, state), 'new')
        self.assertEqual(self.gates, [('oracle', 'codex')])
        self.assertEqual(L.read_lanes(self.table)['oracle']['generation'], 2)
        self.assertEqual(self.released, [('oracle', CL)])
        self.assertIn(('claude', CL), S.retired_rows(self.root))
        self.assertEqual(self.inbox(), [state['note']['filename']])
        self.assertEqual(self.pins(state), [])

    def test_primary_creation_must_report_unpinned_and_pins_only_post_claim(self):
        request = self.open_creation()
        raw = S.state_path(self.root, 'oracle').read_bytes()
        missing = self.created()
        del missing['pinned']
        for readback, reason in (
            (dict(self.created(), pinned=True), 'primary-creation-pin-precedes-post-claim-stage'),
            (dict(self.created(), pinned='false'), 'fresh-native-creation-readback-required'),
            (missing, 'fresh-native-creation-readback-required'),
        ):
            reply = S.terminal(request, 'RETURNED', 'synthetic-owner-readback', readback)
            with self.assertRaisesRegex(S.Refused, reason):
                self.run_lc(mailroom_result=reply, verify_result=lambda *a: True)
            self.assertEqual(S.state_path(self.root, 'oracle').read_bytes(), raw)

    def test_route_cas_and_keeper_are_adjacent_with_no_effect_between(self):
        request = self.open_creation()
        events = []
        real_replace, real_send, real_comm, real_retire = os.replace, M.send, S.commission, S.retire_address

        def replace(src, dst, *a, **k):
            events.append(('replace', Path(dst).name))
            return real_replace(src, dst, *a, **k)

        def send(root, lane, *a, **k):
            events.append(('send', lane))
            return real_send(root, lane, *a, **k)

        def commission(root, state, lanes, provider, stage, *a):
            events.append(('commission', stage))
            return real_comm(root, state, lanes, provider, stage, *a)

        def retire(*a, **k):
            events.append(('retire',))
            return real_retire(*a, **k)

        release = lambda lane, by: events.append(('release',)) or 0
        with patch.object(os, 'replace', side_effect=replace), patch.object(M, 'send', side_effect=send), \
                patch.object(S, 'commission', side_effect=commission), patch.object(S, 'retire_address', side_effect=retire):
            self.import_creation(request, release=release)
        self.assertEqual([e for e in events if e != ('replace', S.state_path(self.root, 'oracle').name)],
                         [('commission', 'create')])
        events.clear()
        with patch.object(os, 'replace', side_effect=replace), patch.object(M, 'send', side_effect=send), \
                patch.object(S, 'commission', side_effect=commission), patch.object(S, 'retire_address', side_effect=retire):
            result = self.run_lc(release=release)
        lanes_at = events.index(('replace', 'LANES.tsv'))
        self.assertEqual(events[lanes_at + 1], ('replace', 'ORACLE-LOCK'))
        self.assertEqual(events.count(('replace', 'LANES.tsv')), 1)
        self.assertEqual(events.count(('replace', 'ORACLE-LOCK')), 1)
        before = events[:lanes_at]
        self.assertNotIn(('release',), before)
        self.assertNotIn(('retire',), before)
        self.assertNotIn(('send', 'oracle'), before)
        self.assertNotIn(('commission', 'pins'), events)
        self.assertLess(lanes_at + 1, events.index(('release',)))
        self.assertLess(events.index(('release',)), events.index(('send', 'oracle')))
        self.assertEqual(result['steps'], ['done', 'done', 'done', 'open', 'open'])

    def test_crash_between_route_cas_and_keeper_resumes_same_intent_only(self):
        self.import_creation(self.open_creation())
        with patch.object(S, '_write_keeper', side_effect=OSError('synthetic crash after route CAS')):
            with self.assertRaises(OSError):
                self.run_lc()
        crashed = S.load_state(self.root, 'oracle')
        self.assertEqual(L.resolve(L.read_lanes(self.table), 'oracle')['address'], NEW)
        self.assertEqual(S.read_keeper(self.root)[0], self.old_keeper)
        self.assertFalse(S.keeper_matches(self.root, L.resolve(L.read_lanes(self.table), 'oracle')))
        self.assertEqual(self.inbox(), [])
        self.assertEqual(self.released, [])
        self.assertEqual(S.retired_rows(self.root), set())
        with self.assertRaisesRegex(S.Refused, 'switch-in-requires-joint-new-match'):
            S.send_switch_note(self.root, crashed, NOW)
        with self.assertRaisesRegex(S.Refused, 'pins-require-joint-new-oracle'):
            S.commission(self.root, crashed, L.read_lanes(self.table), 'codex', 'pins', NOW, lambda *a: True)

        # Strict LANES digest limitation: unrelated row change refuses gap resume.
        table_saved, keeper_saved = self.table.read_bytes(), self.lock.read_bytes()
        rows = L.read_lanes(self.table)
        rows['bridge-antigravity']['name'] = 'Changed Elsewhere'
        self.table.write_bytes(L.encode_lanes(rows))
        with self.assertRaisesRegex(S.Refused, 'paired-route-preimage-changed'):
            self.run_lc()
        self.assertEqual(self.lock.read_bytes(), keeper_saved)
        self.table.write_bytes(table_saved)

        # Hold refuses gap resume.
        (self.root / 'inbox/logs/hold-oracle').write_text('owner=oracle\nreason=held\nreview_at=2030-01-01T00:00:00Z\n')
        with self.assertRaisesRegex(S.Refused, 'paired-keeper-lane-held'):
            self.run_lc()
        (self.root / 'inbox/logs/hold-oracle').unlink()

        # Clean resume completes the exact recorded pair once.
        with patch.object(M, 'send', wraps=M.send):
            resumed = self.run_lc(now=NOW + dt.timedelta(seconds=5))
        state = resumed['checklist']
        self.assertEqual(S.keeper_phase(self.root, state), 'new')
        self.assertEqual(state['primary']['new_keeper'], crashed['primary']['new_keeper'])
        self.assertEqual(state['lifecycle']['pair'], crashed['lifecycle']['pair'])
        self.assertEqual(state['note']['id'], crashed['note']['id'])
        self.assertEqual(self.inbox(), [crashed['note']['filename']])

    def custody(self):
        ledger = config.inbox(self.root) / 'mail-ledger.tsv'
        return (self.inbox(), sorted(p.name for p in (self.root / 'inbox/sent/oracle').iterdir()),
                ledger.read_bytes() if ledger.exists() else None)

    def assert_parked(self, gen, provider, address):
        out = io.BytesIO()
        result = M.next_mail(self.root, 'oracle', gen, provider, address, out, ring=5)
        self.assertTrue(result['parked'])
        self.assertEqual(result['read'], [])
        self.assertNotIn('ring_consumed', result)
        self.assertEqual(out.getvalue(), b'lane moved, you are parked\n')

    def test_primary_dispatch_reserves_nothing_until_pair_is_joint(self):
        self.import_creation(self.open_creation())
        M.send(self.root, 'oracle', 'synthetic-sender', 'Unread', 'Queued work')
        with patch.object(S, '_write_keeper', side_effect=OSError('synthetic pair gap')):
            with self.assertRaises(OSError):
                self.run_lc()
        before = self.custody()
        result = D.dispatch_lane(self.root, 'oracle', lambda *_: self.fail('adapter during pair gap'), NOW)
        self.assertTrue(result['parked'])
        self.assertEqual(result['attempts'], [])
        self.assertEqual(self.custody(), before)
        self.run_lc(now=NOW + dt.timedelta(seconds=5))
        class NotSent:
            max_ring_bytes = 24 * 1024
            def status(self, address): return 'unknown'
            def ring(self, *args):
                return dict(outcome='returned-nonzero', path='none', reason='helper-unavailable',
                            fallback_count=0, submission='unavailable')
        profile = self.root / 'dispatch-profile'
        profile.write_text('oracle_home=' + str(self.root) + '\n')
        with patch.dict(os.environ, {'AO_PROFILE': str(profile)}):
            result = D.dispatch_lane(self.root, 'oracle', lambda *_: NotSent(), NOW + dt.timedelta(seconds=6))
        self.assertEqual(len(result['attempts']), 1)
        self.assertEqual(result['attempts'][0]['ring'], 1)

    def test_primary_relay_claim_waits_for_joint_keeper(self):
        (self.root / 'inbox/bridge-claude').mkdir()
        profile = self.root / 'relay-profile'
        profile.write_text('oracle_home=' + str(self.root) + '\n')
        M.send(self.root, 'oracle', 'synthetic-sender', 'Unread', 'Queued work')
        root = self.root
        class CommissionOnly:
            max_ring_bytes = 24 * 1024
            def status(self, address): return 'unknown'
            def ring(self, address, mode, text, attempt):
                R.commission(root, address, mode, text, 1, now=NOW)
                return dict(outcome='returned-zero', path='claude-bridge', reason='cold-target',
                            fallback_count=1, submission='submitted')
        with patch.dict(os.environ, {'AO_PROFILE': str(profile)}):
            dispatched = D.dispatch_lane(root, 'oracle', lambda *_: CommissionOnly(), NOW)
            self.assertEqual(dispatched['attempts'][0]['submission'], 'submitted', dispatched)
            events = D.bounded_events(root)
            commission = next(json.loads(e['detail'])['commission'] for e in events
                              if e['event'] == 'relay-commission')
            bridge = L.resolve(L.read_lanes(self.table), 'bridge-claude')
            M.next_mail(root, 'bridge-claude', bridge['generation'], bridge['provider'], bridge['address'], io.BytesIO())
            self.lock.write_bytes(S.encode_keeper(dict(self.old_keeper, session=EXEC_ID)))
            before = D.bounded_events(root)
            with self.assertRaisesRegex(R.RelayRefused, 'target-stale'):
                R.claim(root, commission, now=NOW + dt.timedelta(seconds=1))
            self.assertEqual(D.bounded_events(root), before)
            self.lock.write_bytes(S.encode_keeper(self.old_keeper))
            claimed = R.claim(root, commission, now=NOW + dt.timedelta(seconds=2))
            self.assertEqual(claimed['send_message']['to'], CL)

    def test_canonical_fetch_parks_both_tuples_in_route_keeper_gap(self):
        self.import_creation(self.open_creation())
        unread = M.send(self.root, 'oracle', 'synthetic-sender', 'Unread', 'GAP-BODY-MARKER\n')
        # Actual writer crash after the LANES rename, before the keeper rename.
        with patch.object(S, '_write_keeper', side_effect=OSError('synthetic crash after route CAS')):
            with self.assertRaises(OSError):
                self.run_lc()
        crashed = S.load_state(self.root, 'oracle')
        self.assertEqual(S.route_of(L.resolve(L.read_lanes(self.table), 'oracle')), crashed['to'])
        self.assertEqual(S.read_keeper(self.root)[0], self.old_keeper)
        before = self.custody()
        self.assertEqual(before[0], [unread['filename']])

        old_tuple, new_tuple = (1, 'claude', CL), (2, 'codex', NEW)
        self.assert_parked(*old_tuple)   # LANES moved
        self.assert_parked(*new_tuple)   # LANES moved but keeper still names old
        self.assertEqual(self.custody(), before)

        # Missing, malformed or mismatched keeper also fails closed for the new tuple.
        keeper_saved = self.lock.read_bytes()
        for variant in (None, b'holder=codex\nsession=' + NEW.encode() + b'\n',
                        b'not a keeper\n',
                        L.encode_keeper(dict(holder='codex', session=ORACLE_ID,
                                             since=NOW.isoformat(), note='Other holder'))):
            if variant is None:
                self.lock.unlink()
            else:
                self.lock.write_bytes(variant)
            self.assert_parked(*new_tuple)
            self.assertEqual(self.custody(), before)
        self.lock.write_bytes(keeper_saved)

        # Joint recheck under the lane lock and again immediately before any body open.
        for verdicts in ([True, False], [True, True, False]):
            with patch.object(L, 'keeper_matches', side_effect=verdicts):
                self.assert_parked(*new_tuple)
            self.assertEqual(self.custody(), before)

        # Only the controller's exact recorded pair publication opens the new tuple.
        resumed = self.run_lc(now=NOW + dt.timedelta(seconds=5))['checklist']
        self.assertEqual(S.keeper_phase(self.root, resumed), 'new')
        self.assert_parked(*old_tuple)
        out = io.BytesIO()
        fetched = M.next_mail(self.root, 'oracle', *new_tuple, out)
        self.assertFalse(fetched['parked'])
        self.assertEqual(sorted(fetched['read']), sorted([unread['id'], resumed['note']['id']]))
        self.assertNotIn(b'GAP-BODY-MARKER', out.getvalue())
        self.assertIn(resumed['next_action'].encode(), out.getvalue())
        shown = io.BytesIO()
        M.show_mail(self.root, 'oracle', *new_tuple, unread['id'], shown)
        self.assertIn(b'GAP-BODY-MARKER', shown.getvalue())
        self.assertEqual(self.inbox(), [])

    def test_claim_before_pins_and_results_route_to_new_joint_oracle(self):
        self.create()
        real_send = M.send
        def no_bridge_commission(root, lane, *args, **kwargs):
            # The switch-in is required before fetch; only native bridge work is forbidden here.
            if lane.startswith('bridge-'):
                raise AssertionError('no bridge commission before fetch and claim')
            return real_send(root, lane, *args, **kwargs)
        with patch.object(M, 'send', side_effect=no_bridge_commission):
            self.claimed()
            self.assertEqual(self.pins(self.run_lc()['checklist']), [])  # claim without fetch
            with self.assertRaisesRegex(ValueError, 'idle-ok follows'):
                self.run_lc(marks=['idle-ok=nothing'])
            self.fetch()
            for by, seconds in ((CL, 10), (NEW, -1)):
                self.claimed(by=by, seconds=seconds)
                self.assertEqual(self.pins(self.run_lc()['checklist']), [])
        self.claimed()
        result = self.run_lc()
        state = result['checklist']
        self.assertEqual(result['steps'][3], 'done')
        self.assertEqual([r['actor']['provider'] for r in self.pins(state)], ['codex', 'claude'])
        holder = L.resolve(L.read_lanes(self.table), 'oracle')
        self.assertEqual(S.route_of(holder), state['to'])
        self.assertTrue(S.keeper_matches(self.root, holder))

        # Restoring old keeper bytes after switch-in refuses instead of rewriting keeper.
        new_keeper = self.lock.read_bytes()
        self.lock.write_bytes(S.encode_keeper(self.old_keeper))
        with self.assertRaisesRegex(S.Refused, 'switch-in-published-before-paired-keeper'):
            self.run_lc()
        self.lock.write_bytes(new_keeper)

        # Complete both pin commissions + marks -> close.
        for req in self.pins(state):
            state = self.run_lc(mailroom_result=self.pin_reply(state, req),
                                verify_result=lambda *a: True)['checklist']
        self.assertIsNone(state['done_at'])
        done = self.run_lc(marks=self.marks)
        self.assertTrue(done['complete'])
        self.assertEqual(done['steps'], ['done'] * 5)

    def test_guarded_idle_disposition_after_fetch_opens_pins_when_no_work(self):
        self.create()
        self.fetch()
        self.rows = [dict(id='t-ready', owner='oracle', status='open', claimed_by=None, hold=None, claimed_at=None)]
        with self.assertRaisesRegex(ValueError, 'idle-ok refused'):
            self.run_lc(marks=['idle-ok=nothing'])
        self.rows = []
        result = self.run_lc(marks=['idle-ok=synthetic no owned work'])
        self.assertEqual(len(self.pins(result['checklist'])), 2)

    def test_legacy_v3_checklist_is_refused_without_migration(self):
        S.state_path(self.root, 'oracle').write_text(json.dumps({'version': 3, 'key': 'oracle'}))
        with self.assertRaisesRegex(S.Refused, 'primary-legacy-checklist-not-migrated'):
            S.load_state(self.root, 'oracle')

    def test_custom_oracle_key_and_custom_config_paths(self):
        custom = self.root / 'custom-seat'
        inbox = custom / 'mail-box'
        sent = custom / 'mail-archive'
        routing = custom / 'routing'
        home = custom / 'chief-home'
        for p in (inbox / 'chief', inbox / 'logs', inbox / 'state', sent / 'chief', routing, home):
            p.mkdir(parents=True)
        (home / 'AGENTS.md').write_text('Synthetic custom chief agents\n')
        (home / 'CHARTER.md').write_text('Synthetic custom chief charter\n')
        (home / 'JOURNAL.md').write_text('## Custom journal entry\n')
        _git(home, 'init', '-q')
        _git(home, 'add', '-A')
        _git(home, '-c', 'user.name=Synthetic', '-c', 'user.email=synthetic@example.invalid',
             'commit', '-qm', 'Save custom checkpoint')
        sha = _git(home, 'rev-parse', 'HEAD').strip()

        base = dict(zip(L.FIELDS, ('chief', 'Chief Oracle', str(home), 'oracle', 'claude', CL, '', '', 1)))
        rows = {'chief': base}
        bridges, _ = _bridge_rows(base)
        rows.update(bridges)
        table = routing / 'LANES.tsv'
        table.write_bytes(L.encode_lanes(rows))
        lock = routing / 'ORACLE-LOCK'
        lock.write_bytes(S.encode_keeper(dict(holder='claude', session=CL, since=NOW.isoformat(), note='Custom keeper')))

        env = {
            'AO_ORACLE_KEY': 'chief',
            'AO_MAIL_INBOX': str(inbox),
            'AO_MAIL_SENT': str(sent),
            'AO_MAIL_LANES': str(table),
            'AO_MAIL_KEEPER': str(lock),
            'AO_MAIL_PRIMARY_DOCS': 'AGENTS.md:8192,CHARTER.md:4096',
        }
        with patch.dict(os.environ, env):
            plan = dict(key='chief', role='oracle', home=str(home), provider='codex',
                        model='approved-custom-model', effort='high', handoff=sha,
                        settled=True, custody='custom owner custody')
            proof = dict(authorization='custom approval ref', quiescence='custom quiescence',
                         target=dict(home=str(home), provider='codex', address=NEW))
            r1 = S.run_switch(self.root, 'chief', 'codex', apply=True, handoff=sha,
                              next_action='Continue custom chief work', now=NOW,
                              tasks=self.tasks, grants=self.gate, release=self.release,
                              primary_evidence=proof, mailrooms=True, create_plan=plan,
                              executor=self.executor, grant_reader=lambda *a: True)
            self.assertEqual(r1['steps'], ['creation-open'])
            self.assertTrue((inbox / 'logs' / 'switch-chief.state').exists())
            self.assertFalse((self.root / 'inbox/logs/switch-chief.state').exists())
            req = r1['checklist']['lifecycle']['requests'][0]
            self.assertIn('From: chief\n', (inbox / 'bridge-codex' / req['note']['filename']).read_text())

            created = dict(address=NEW, home=str(home), role='oracle', model='approved-custom-model',
                           effort='high', preflight=True, created=True, bootstrap_only=True, pinned=False)
            r2 = S.run_switch(self.root, 'chief', 'codex', apply=True, handoff=sha,
                              next_action='Continue custom chief work', now=NOW,
                              tasks=self.tasks, grants=self.gate, release=self.release,
                              primary_evidence=proof, mailrooms=True, executor=self.executor,
                              mailroom_result=S.terminal(req, 'RETURNED', 'verified', created),
                              verify_result=lambda *a: True, grant_reader=lambda *a: True)
            self.assertEqual(r2['steps'], ['creation-returned'])

            r3 = S.run_switch(self.root, 'chief', 'codex', apply=True, handoff=sha,
                              next_action='Continue custom chief work', now=NOW,
                              tasks=self.tasks, grants=self.gate, release=self.release,
                              primary_evidence=proof, mailrooms=True, grant_reader=lambda *a: True)
            st = r3['checklist']
            self.assertEqual(set(st['primary']['handoff_evidence']['documents']), {'AGENTS.md', 'CHARTER.md'})
            self.assertTrue((inbox / 'logs' / 'retired-addresses.tsv').exists())
            self.assertIn('From: chief\n', (inbox / 'chief' / st['note']['filename']).read_text())

            # Canonical fetch reads the CUSTOM keeper path (the default-path keeper
            # still names the old holder) and the configured custom Oracle key.
            unread = sorted(p.name for p in (inbox / 'chief').iterdir() if p.name.endswith('.md'))
            self.assertEqual(unread, [st['note']['filename']])
            keeper_saved = lock.read_bytes()
            for variant in (None, b'garbage\n'):
                if variant is None:
                    lock.unlink()
                else:
                    lock.write_bytes(variant)
                out = io.BytesIO()
                self.assertTrue(M.next_mail(self.root, 'chief', 2, 'codex', NEW, out, ring=3)['parked'])
                self.assertEqual(out.getvalue(), b'lane moved, you are parked\n')
            lock.write_bytes(keeper_saved)
            with patch.dict(os.environ, {'AO_ORACLE_KEY': 'oracle'}):
                self.assertTrue(M.next_mail(self.root, 'chief', 2, 'codex', NEW, io.BytesIO())['parked'])
            self.assertEqual(sorted(p.name for p in (inbox / 'chief').iterdir() if p.name.endswith('.md')), unread)
            self.assertFalse((inbox / 'mail-ledger.tsv').exists() and b'ring-consumed' in (inbox / 'mail-ledger.tsv').read_bytes())
            fetched = M.next_mail(self.root, 'chief', 2, 'codex', NEW, io.BytesIO())
            self.assertFalse(fetched['parked'])
            self.assertEqual(fetched['read'], [st['note']['id']])
            self.rows = [dict(id='t-chief', owner='chief', status='working', claimed_by=NEW,
                              hold=None, claimed_at=(NOW + dt.timedelta(seconds=10)).isoformat())]
            r4 = S.run_switch(self.root, 'chief', 'codex', apply=True, handoff=sha,
                              next_action='Continue custom chief work', now=NOW,
                              tasks=self.tasks, grants=self.gate, release=self.release,
                              primary_evidence=proof, mailrooms=True, grant_reader=lambda *a: True)
            pin_reqs = [r for r in r4['checklist']['lifecycle']['requests'] if r['stage'] == 'pins']
            self.assertEqual(len(pin_reqs), 2)
            for pr in pin_reqs:
                side = 'to' if pr['actor']['provider'] == 'codex' else 'from'
                pproof = dict(address=r4['checklist'][side]['address'], pinned=(side == 'to'))
                if side == 'from':
                    pproof.update(archived=True, enumeration_complete=True)
                S.run_switch(self.root, 'chief', 'codex', apply=True, handoff=sha,
                             next_action='Continue custom chief work', now=NOW,
                             tasks=self.tasks, grants=self.gate, release=self.release,
                             primary_evidence=proof, mailrooms=True,
                             mailroom_result=S.terminal(pr, 'RETURNED', 'verified', {side: pproof}),
                             verify_result=lambda *a: True, grant_reader=lambda *a: True)
            r5 = S.run_switch(self.root, 'chief', 'codex', apply=True, handoff=sha,
                              next_action='Continue custom chief work', now=NOW,
                              tasks=self.tasks, grants=self.gate, release=self.release,
                              primary_evidence=proof, mailrooms=True, marks=self.marks,
                              grant_reader=lambda *a: True)
            self.assertTrue(r5['complete'])


class GrantReaderGatesAndHelpersTest(_EnvMixin, unittest.TestCase):
    """Verify configured read-only hooks, primary/AGY gate refusals, journal tail, and CLI."""

    def setUp(self):
        self._isolate_env()
        self.tmp = tempfile.TemporaryDirectory(prefix='mail-switch-lc-hooks-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        for p in ('inbox/oracle', 'inbox/logs', 'operators'):
            (self.root / p).mkdir(parents=True)
        row = dict(zip(L.FIELDS, ('oracle', 'Oracle', str(self.root), 'oracle', 'claude', CL, CX, 'agy-native', 1)))
        self.table = self.root / 'operators/LANES.tsv'
        self.table.write_bytes(L.encode_lanes({'oracle': row}))

    def _write_script(self, name, body):
        path = self.root / name
        path.write_text('#!' + sys.executable + '\n' + body)
        path.chmod(0o700)
        return path

    def test_default_grant_reader_unavailable_and_configured_hook_contract(self):
        with self.assertRaisesRegex(ValueError, 'grant-reader-unconfigured'):
            S.commission_grant(self.root, 'bridge-codex', 'mailroom-create-role')

        allow = self._write_script('reader-allow.py', (
            'import json, sys\n'
            'assert sys.argv[1:] == ["--root", ' + repr(str(self.root)) + ', "--bridge", "bridge-codex", "--grant", "mailroom-create-role"]\n'
            'print(json.dumps({"applicable": True, "bridge": "bridge-codex", "grant": "mailroom-create-role"}))\n'
        ))
        deny = self._write_script('reader-deny.py', 'import json; print(json.dumps({"applicable": False}))\n')
        bad = self._write_script('reader-bad.py', 'import json; print(json.dumps({"applicable": "yes"}))\n')
        with patch.dict(os.environ, {'AO_MAIL_GRANT_READER': str(allow)}):
            self.assertTrue(S.commission_grant(self.root, 'bridge-codex', 'mailroom-create-role'))
        with patch.dict(os.environ, {'AO_MAIL_GRANT_READER': str(deny)}):
            self.assertFalse(S.commission_grant(self.root, 'bridge-codex', 'mailroom-create-role'))
        with patch.dict(os.environ, {'AO_MAIL_GRANT_READER': str(bad)}):
            with self.assertRaisesRegex(ValueError, 'grant-reader-invalid-shape'):
                S.commission_grant(self.root, 'bridge-codex', 'mailroom-create-role')
        alias = self.root / 'reader-link.py'
        alias.symlink_to(allow)
        with patch.dict(os.environ, {'AO_MAIL_GRANT_READER': str(alias)}):
            with self.assertRaises(ValueError):
                S.commission_grant(self.root, 'bridge-codex', 'mailroom-create-role')
        with patch.dict(os.environ, {'AO_MAIL_GRANT_READER': 'relative/reader.py'}):
            with self.assertRaises(ValueError):
                S.commission_grant(self.root, 'bridge-codex', 'mailroom-create-role')

    def test_primary_and_agy_gates_fail_closed_and_optional_primary_gate_checks_preconditions(self):
        with patch.object(S, 'local_output', side_effect=AssertionError('no live probe')):
            for target in ('claude', 'codex'):
                with self.assertRaisesRegex(S.Refused, 'primary-policy-contract-unsupported'):
                    S.gate(self.root, 'oracle', target)
            with self.assertRaisesRegex(S.Refused, 'unsupported'):
                S.gate(self.root, 'oracle', 'antigravity')

        gate_script = self._write_script('primary-gate.py', 'import sys; print("ok")\n')
        with patch.dict(os.environ, {'AO_MAIL_PRIMARY_GATE': str(gate_script)}):
            # Missing AGENTS.md managed block fails before calling script.
            with patch.object(S, 'local_output', side_effect=AssertionError('precondition must run first')):
                with self.assertRaisesRegex(S.Refused, 'primary-policy-contract-unavailable'):
                    S.gate(self.root, 'oracle', 'codex')
            (self.root / 'AGENTS.md').write_text('<!-- GRANTS:BEGIN synthetic -->\n<!-- GRANTS:END -->\n')
            (self.root / '.codex').mkdir()
            (self.root / '.codex/config.toml').write_text(
                '# lane=oracle policy_sha256=' + 'a' * 64 + ' baseline_sha256=' + 'b' * 64 + ' cli=synthetic\n')
            with patch.object(S, 'local_output', return_value=b'ok') as called:
                S.gate(self.root, 'oracle', 'codex')
            self.assertEqual([str(x) for x in called.call_args.args[0]],
                             [str(gate_script), '--gate', 'oracle', 'codex'])

    def test_journal_tail_and_release_claims_and_cli_safe_refusal(self):
        journal = self.root / 'JOURNAL.md'
        journal.write_bytes(b'## OLD HEADING\n' + b'x' * 40000 + b'\n## Latest bounded heading\n')
        tail = S.journal_tail(journal)
        self.assertEqual(tail['bytes_read'], S.JOURNAL_TAIL_LIMIT)
        self.assertTrue(tail['partial'])
        self.assertEqual(tail['headings'], ['## Latest bounded heading'])
        alias = self.root / 'journal-link.md'
        alias.symlink_to(journal)
        with self.assertRaises(ValueError):
            S.journal_tail(alias)

        seen = []

        def fake_output(argv, **kw):
            seen.append([str(x) for x in argv])
            return json.dumps({'owner': 'alpha', 'released': ['t-1']}).encode('utf-8')

        with patch.object(S, 'local_output', fake_output):
            self.assertEqual(S.release_claims('alpha', CL, task_cli='/fake/task'), 1)
        self.assertEqual(seen[0], ['/fake/task', '--actor', 'switch-lane', 'unclaim', '--owner', 'alpha',
                                   '--by', CL, '--note', 'lane switch generation bump', '--json'])
        with self.assertRaisesRegex(ValueError, 'task cli not configured'):
            S.release_claims('alpha', CL, task_cli='')

        err = io.StringIO()
        with patch.object(sys, 'stderr', err):
            rc = S.main(['--root', str(self.root), 'oracle', 'codex', '--next-action', 'Check refusal'])
        self.assertEqual(rc, 2)
        payload = json.loads(err.getvalue())
        self.assertEqual(payload['error'], 'switch-refused')
        self.assertIn('only operator lanes switch', payload['reason'])


if __name__ == '__main__':
    unittest.main()
