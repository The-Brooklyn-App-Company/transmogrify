#!/usr/bin/python3
"""Native-capability mail schema contract tests; fictional temp profile only."""
import datetime as dt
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

SRC = Path(__file__).resolve().parents[2] / 'ops/lib'
sys.path.insert(0, str(SRC))
import mail_capabilities as C
import mail_cli as M
import mail_lanes as L

NOW = dt.datetime(2020, 1, 2, 17, 0, tzinfo=dt.timezone.utc)
CL_ORACLE = 'local_11111111-1111-4111-8111-111111111111'
CX_STANDBY = '22222222-2222-4222-8222-222222222222'
CL_ALPHA = 'local_33333333-3333-4333-8333-333333333333'
CX_ALPHA = '44444444-4444-4444-8444-444444444444'
CL_BRIDGE = 'local_55555555-5555-4555-8555-555555555555'
CX_BRIDGE = '66666666-6666-4666-8666-666666666666'
REV_SHA = '0123456789abcdef0123456789abcdef01234567'


def make_row(key, role, provider, *, cl='', cx='', agy='', generation=1):
    return dict(zip(L.FIELDS, (key, key.title(), '/synthetic/' + key, role, provider, cl, cx, agy, generation)))


def sample_request(**overrides):
    data = {
        'schema_version': 1,
        'capability': 'claude-artifact',
        'operation': 'publish',
        'target_id': 'example-report-artifact',
        'source_manifest_ref': 'manifest:example-report@v1',
        'source_version': REV_SHA,
        'audience': 'private',
        'result_owner': 'alpha',
        'grant_selector': 'grant:example-artifact-publish',
    }
    data.update(overrides)
    return data


def sample_published_result(**overrides):
    data = {
        'schema_version': 1,
        'capability': 'claude-artifact',
        'operation': 'publish',
        'target_id': 'example-report-artifact',
        'source_version': REV_SHA,
        'audience': 'private',
        'result_owner': 'alpha',
        'status': 'published',
        'provider_operation_ref': 'op:claude-artifact-publish-001',
        'provider_version_ref': 'ver:1',
        'served_readback_ref': 'https://artifacts.example.test/example-report-artifact/v1',
    }
    data.update(overrides)
    return data


def sample_status_result(status='unknown', reason_class='timeout-after-submit', **overrides):
    data = {
        'schema_version': 1,
        'capability': 'claude-artifact',
        'operation': 'publish',
        'target_id': 'example-report-artifact',
        'source_version': REV_SHA,
        'audience': 'private',
        'result_owner': 'alpha',
        'status': status,
        'reason_class': reason_class,
    }
    data.update(overrides)
    return data


def note_envelope(text):
    """Parse the fenced JSON envelope of the single note in fetched mail text."""
    start = text.index('```json\n') + len('```json\n')
    return json.loads(text[start:text.index('\n```', start)])


class MailCapabilities(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mail-capabilities-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.profile = self.root / 'profile'
        self.profile.write_text(
            'oracle_home=' + str(self.root) + '\n'
            'mailroom_version=1\n'
            'state_dir=' + str(self.root / 'fixture-state') + '\n'
            'hooks_dir=' + str(self.root / 'fixture-hooks') + '\n'
            'bridge_dir=' + str(self.root / 'fixture-bridge') + '\n'
        )
        self.prior_profile = os.environ.get('AO_PROFILE')
        os.environ['AO_PROFILE'] = str(self.profile)
        self.addCleanup(
            lambda: os.environ.pop('AO_PROFILE', None)
            if self.prior_profile is None
            else os.environ.__setitem__('AO_PROFILE', self.prior_profile)
        )
        for lane in ('oracle', 'alpha', 'bridge-claude', 'bridge-codex'):
            (self.root / 'inbox' / lane).mkdir(parents=True)
            (self.root / 'inbox/sent' / lane).mkdir(parents=True)
        for folder in ('inbox/state', 'inbox/logs', 'operators'):
            (self.root / folder).mkdir(parents=True)
        self.table = self.root / 'operators/LANES.tsv'
        self.lanes = {
            'oracle': make_row('oracle', 'oracle', 'claude', cl=CL_ORACLE, generation=2),
            'oracle-standby': make_row('oracle-standby', 'standby-oracle', 'codex', cx=CX_STANDBY, generation=1),
            'alpha': make_row('alpha', 'operator', 'codex', cl=CL_ALPHA, cx=CX_ALPHA, agy='agy-alpha-synthetic', generation=7),
            'bridge-claude': make_row('bridge-claude', 'bridge', 'claude', cl=CL_BRIDGE, generation=3),
            'bridge-codex': make_row('bridge-codex', 'bridge', 'codex', cx=CX_BRIDGE, generation=4),
        }
        self.write_lanes()
        # Faithful fictional keeper preimage: primary fetch needs LANES+keeper joint match.
        (self.root / 'operators/ORACLE-LOCK').write_bytes(L.encode_keeper(dict(
            holder='claude', session=CL_ORACLE, since=NOW.isoformat(), note='Synthetic settled holder')))

    def write_lanes(self):
        self.table.write_bytes(L.encode_lanes(self.lanes))

    def snapshot_files(self):
        return sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob('*') if p.is_file())

    def cli(self, *args, body=None, check=True, env=None):
        proc = subprocess.run(
            ['/bin/sh', str(SRC.parent / 'mail'), *args],
            input=body,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        if check:
            self.assertEqual(proc.returncode, 0, proc.stderr.decode())
        return proc

    def test_help_header_lists_capability_without_profile_or_probe(self):
        env = {k: v for k, v in os.environ.items() if k != 'AO_PROFILE'}
        proc = self.cli('--help', env=env)
        self.assertIn(b'capability', proc.stdout)

    def test_describe_all_three_providers_truth_and_no_runtime_probe(self):
        proc = self.cli('capability', 'describe')
        data = json.loads(proc.stdout)
        self.assertTrue(data['ok'])
        self.assertEqual(data['schema_version'], 1)
        self.assertEqual(data['execution'], 'none-serialization-only')
        self.assertEqual(data['authority'], 'data-only-never-authority')
        self.assertEqual(data['configured'], 'unknown')
        self.assertEqual(data['accepted'], 'unknown')
        self.assertFalse(data['runtime_probed'])
        self.assertEqual(data['limits']['max_stdin_bytes'], 16384)
        self.assertEqual(data['limits']['max_ref_bytes'], 1024)
        self.assertIn('owner-only', data['audiences'])
        self.assertEqual(set(data['providers']), {'claude', 'codex', 'antigravity'})

        claude = data['providers']['claude']
        self.assertEqual(claude['bridge_lane'], 'bridge-claude')
        self.assertTrue(claude['serialization_implemented'])
        self.assertEqual(claude['native_publication'], 'supported-serialization')
        self.assertEqual((claude['configured'], claude['accepted'], claude['native_admission']), ('unknown', 'unknown', 'unknown'))
        self.assertFalse(claude['runtime_probed'])
        self.assertEqual(claude['capabilities']['claude-artifact']['operations'], ['publish', 'update'])
        constraints = claude['capabilities']['claude-artifact']['declared_tool_constraints']
        self.assertTrue(constraints['full_read_required_for_unwritten_files'])
        self.assertTrue(constraints['hash_summary_copy_never_counts'])
        self.assertEqual(constraints['max_files'], 256)
        self.assertEqual(constraints['max_file_bytes'], 32 * 1024 * 1024)
        self.assertEqual(constraints['max_call_bytes'], 64 * 1024 * 1024)
        self.assertEqual(constraints['update_requires'], ['list_files', 'current_base_version'])

        codex = data['providers']['codex']
        self.assertEqual(codex['bridge_lane'], 'bridge-codex')
        self.assertTrue(codex['serialization_implemented'])
        self.assertEqual(codex['native_publication'], 'supported-serialization')
        self.assertEqual((codex['configured'], codex['accepted'], codex['native_admission']), ('unknown', 'unknown', 'unknown'))
        self.assertFalse(codex['runtime_probed'])
        self.assertEqual(codex['capabilities']['codex-sites']['operations'], ['publish', 'update'])

        agy = data['providers']['antigravity']
        self.assertIsNone(agy['bridge_lane'])
        self.assertFalse(agy['serialization_implemented'])
        self.assertEqual(agy['native_publication'], 'unsupported')
        self.assertEqual(agy['unsupported_reason'], 'unsupported-native-publication')
        self.assertEqual(agy['capabilities'], {})
        self.assertEqual((agy['configured'], agy['accepted'], agy['native_admission']), ('unknown', 'unknown', 'unknown'))
        self.assertFalse(agy['runtime_probed'])

        single = json.loads(self.cli('capability', 'describe', '--provider', 'antigravity').stdout)
        self.assertEqual(list(single['providers']), ['antigravity'])

    def test_entrypoint_request_send_next_and_published_result_correlation_both_bridges(self):
        # Direction 1: Codex-seated operator -> Claude Mailroom (claude-artifact publish)
        req_body = json.dumps(sample_request()).encode('utf-8')
        req = json.loads(self.cli('capability', 'request', '--from', 'alpha', body=req_body).stdout)
        self.assertTrue(req['ok'])
        self.assertEqual(req['lane'], 'bridge-claude')
        self.assertEqual(req['provider'], 'claude')
        self.assertEqual(req['request_id'], req['note_id'])
        self.assertIsNotNone(C.NOTE_ID_RE.fullmatch(req['note_id']))
        self.assertEqual(req['stage'], 'requested-mail-written')
        self.assertEqual(req['execution'], 'not-executed')
        self.assertEqual(req['authority'], 'data-only-never-authority')
        self.assertEqual(req['rung'], 'unknown')
        self.assertFalse(req['target_held'])

        fetched_req = self.cli(
            'next', '--lane', 'bridge-claude', '--gen', '3', '--provider', 'claude', '--address', CL_BRIDGE
        ).stdout.decode('utf-8')
        self.assertIn('Note-ID: ' + req['note_id'], fetched_req)
        self.assertIn('From: alpha', fetched_req)
        self.assertIn('"capability": "claude-artifact"', fetched_req)
        self.assertIn('"source_manifest_ref": "manifest:example-report@v1"', fetched_req)
        self.assertIn('"target_bridge": "bridge-claude"', fetched_req)
        self.assertNotIn(CL_BRIDGE, fetched_req)
        self.assertTrue((self.root / 'inbox/sent/bridge-claude' / req['filename']).exists())

        res_body = json.dumps(sample_published_result()).encode('utf-8')
        res = json.loads(
            self.cli(
                'capability', 'result', '--from', 'bridge-claude', '--request', req['note_id'], body=res_body
            ).stdout
        )
        self.assertTrue(res['ok'])
        self.assertEqual(res['lane'], 'alpha')
        self.assertEqual(res['request_note_id'], req['note_id'])
        self.assertNotEqual(res['note_id'], req['note_id'])
        self.assertEqual(res['producer_bridge'], 'bridge-claude')
        self.assertEqual(res['producer_generation'], 3)
        self.assertEqual(res['status'], 'published')
        self.assertEqual(res['authentication'], 'unattested-route-binding-only')
        self.assertFalse(res['readback_verified'])
        self.assertFalse(res['reconciliation_required'])
        self.assertFalse(res['auto_retry'])

        fetched_res = self.cli(
            'next', '--lane', 'alpha', '--gen', '7', '--provider', 'codex', '--address', CX_ALPHA
        ).stdout.decode('utf-8')
        self.assertIn('"request_note_id": "' + req['note_id'] + '"', fetched_res)
        self.assertIn('"served_readback_ref": "https://artifacts.example.test/example-report-artifact/v1"', fetched_res)
        self.assertIn('"provider_operation_ref": "op:claude-artifact-publish-001"', fetched_res)
        self.assertIn('"provider_version_ref": "ver:1"', fetched_res)
        self.assertTrue((self.root / 'inbox/sent/alpha' / res['filename']).exists())

        # Direction 2: Claude-seated Oracle -> Codex Mailroom (codex-sites update with base_version)
        codex_req_body = json.dumps(
            sample_request(
                capability='codex-sites',
                operation='update',
                target_id='example-portal-site',
                source_manifest_ref='manifests/example-portal/v2.json',
                result_owner='oracle',
                grant_selector='grant:example-sites-update',
                base_version='ver:1',
            )
        ).encode('utf-8')
        codex_req = json.loads(self.cli('capability', 'request', '--from', 'oracle', body=codex_req_body).stdout)
        self.assertEqual(codex_req['lane'], 'bridge-codex')
        self.assertEqual(codex_req['provider'], 'codex')
        codex_fetched = self.cli(
            'next', '--lane', 'bridge-codex', '--gen', '4', '--provider', 'codex', '--address', CX_BRIDGE
        ).stdout.decode('utf-8')
        self.assertIn('"base_version": "ver:1"', codex_fetched)
        self.assertIn('"capability": "codex-sites"', codex_fetched)

        codex_res_body = json.dumps(
            sample_published_result(
                capability='codex-sites',
                operation='update',
                target_id='example-portal-site',
                result_owner='oracle',
                provider_operation_ref='op:codex-sites-update-002',
                provider_version_ref='ver:2',
                served_readback_ref='readback:codex-sites/example-portal-site@ver:2',
            )
        ).encode('utf-8')
        codex_res = json.loads(
            self.cli(
                'capability', 'result', '--from', 'bridge-codex', '--request', codex_req['note_id'], body=codex_res_body
            ).stdout
        )
        self.assertEqual(codex_res['lane'], 'oracle')
        self.assertEqual(codex_res['producer_bridge'], 'bridge-codex')
        oracle_fetched = self.cli(
            'next', '--lane', 'oracle', '--gen', '2', '--provider', 'claude', '--address', CL_ORACLE
        ).stdout.decode('utf-8')
        self.assertNotIn('"request_note_id":', oracle_fetched)
        self.assertIn(codex_res['note_id'], oracle_fetched)
        oracle_shown = self.cli('show', codex_res['note_id'], '--lane', 'oracle',
            '--gen', '2', '--provider', 'claude', '--address', CL_ORACLE).stdout.decode('utf-8')
        self.assertIn('"request_note_id": "' + codex_req['note_id'] + '"', oracle_shown)
        self.assertIn('"served_readback_ref": "readback:codex-sites/example-portal-site@ver:2"', oracle_shown)

    def test_absolute_unicode_manifest_path_owner_only_literal_roundtrip(self):
        # Absolute local manifest path with spaces and Unicode is carried literally;
        # the serializer neither creates, opens, nor normalizes it.
        manifest = str(self.root / 'Shared Manifests' / 'Résumé – 報告 v2' / 'manifest final.json')
        target = 'site 01 – Ünïcode'
        version = 'tag report-v2 (owner pinned)'
        req_payload = sample_request(
            capability='codex-sites',
            operation='update',
            target_id=target,
            source_manifest_ref=manifest,
            source_version=version,
            audience='owner-only',
            grant_selector='grant: example sites update',
            base_version='ver:1',
        )
        req = json.loads(
            self.cli('capability', 'request', '--from', 'alpha', body=json.dumps(req_payload).encode('utf-8')).stdout
        )
        self.assertEqual(req['lane'], 'bridge-codex')
        self.assertEqual(req['audience'], 'owner-only')
        self.assertEqual(req['target_id'], target)
        self.assertEqual(req['source_version'], version)
        req_envelope = note_envelope(self.cli(
            'next', '--lane', 'bridge-codex', '--gen', '4', '--provider', 'codex', '--address', CX_BRIDGE
        ).stdout.decode('utf-8'))
        for field, value in req_payload.items():
            self.assertEqual(req_envelope[field], value, field)
        self.assertFalse(Path(manifest).parent.exists())

        res_payload = sample_published_result(
            capability='codex-sites',
            operation='update',
            target_id=target,
            source_version=version,
            audience='owner-only',
            provider_operation_ref='op/Ω 42',
            provider_version_ref='ver:2',
            served_readback_ref='https://sites.example.test/p/example-portal?rev=2#top',
        )
        res = json.loads(self.cli(
            'capability', 'result', '--from', 'bridge-codex', '--request', req['note_id'],
            body=json.dumps(res_payload).encode('utf-8'),
        ).stdout)
        self.assertEqual(res['audience'], 'owner-only')
        self.assertEqual(res['served_readback_ref'], res_payload['served_readback_ref'])
        self.assertFalse(res['readback_verified'])
        res_envelope = note_envelope(self.cli(
            'next', '--lane', 'alpha', '--gen', '7', '--provider', 'codex', '--address', CX_ALPHA
        ).stdout.decode('utf-8'))
        for field, value in res_payload.items():
            self.assertEqual(res_envelope[field], value, field)
        self.assertEqual(res_envelope['request_note_id'], req['note_id'])

    def test_exact_bridge_route_role_provider_and_agy_unsupported(self):
        before = self.snapshot_files()
        for agy_cap in ('antigravity', 'antigravity-publication', 'agy-sites'):
            proc = self.cli(
                'capability', 'request', '--from', 'alpha',
                body=json.dumps(sample_request(capability=agy_cap)).encode('utf-8'),
                check=False,
            )
            self.assertEqual(proc.returncode, 2)
            self.assertEqual(
                json.loads(proc.stderr),
                {'ok': False, 'error': 'unsupported-native-publication', 'provider': 'antigravity'},
            )
        self.assertEqual(self.snapshot_files(), before)

        # Producer route mismatch and non-bridge sender on result
        fake_note = '20200102T170000Z-' + 'a' * 32
        for bad_from in ('bridge-codex', 'alpha', 'oracle', 'oracle-standby', 'missing'):
            proc = self.cli(
                'capability', 'result', '--from', bad_from, '--request', fake_note,
                body=json.dumps(sample_published_result(capability='claude-artifact')).encode('utf-8'),
                check=False,
            )
            self.assertEqual(proc.returncode, 2)
            self.assertEqual(json.loads(proc.stderr)['error'], 'producer-route-mismatch')
        self.assertEqual(self.snapshot_files(), before)

        # Standby / bridge / unregistered result_owner or sender refused before write
        for bad_owner in ('oracle-standby', 'bridge-claude', 'bridge-codex', 'ghost'):
            proc = self.cli(
                'capability', 'request', '--from', 'alpha',
                body=json.dumps(sample_request(result_owner=bad_owner)).encode('utf-8'),
                check=False,
            )
            self.assertEqual(proc.returncode, 2)
            self.assertEqual(json.loads(proc.stderr)['error'], 'invalid-result-owner')
        for bad_sender in ('oracle-standby', 'ghost'):
            proc = self.cli(
                'capability', 'request', '--from', bad_sender,
                body=json.dumps(sample_request()).encode('utf-8'),
                check=False,
            )
            self.assertEqual(proc.returncode, 2)
            self.assertEqual(json.loads(proc.stderr)['error'], 'invalid-sender-lane')
        self.assertEqual(self.snapshot_files(), before)

        # Bridge lane with wrong role (operator instead of bridge) or missing fails closed
        self.lanes['bridge-claude']['role'] = 'operator'
        self.write_lanes()
        proc = self.cli(
            'capability', 'request', '--from', 'alpha',
            body=json.dumps(sample_request()).encode('utf-8'),
            check=False,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(json.loads(proc.stderr)['error'], 'bridge-route-unavailable')
        del self.lanes['bridge-claude']
        self.write_lanes()
        proc = self.cli(
            'capability', 'request', '--from', 'alpha',
            body=json.dumps(sample_request()).encode('utf-8'),
            check=False,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(json.loads(proc.stderr)['error'], 'bridge-route-unavailable')
        self.assertEqual(list((self.root / 'inbox/bridge-claude').glob('*.md')), [])

    def test_existing_holds_block_capability_request_and_result_fetch(self):
        # Lane hold on bridge-claude keeps capability request unread and unopened
        self.cli(
            'hold', 'bridge-claude', '--owner', 'owner', '--reason', 'bridge pause',
            '--review-at', '2020-01-03T00:00:00Z',
        )
        req1 = json.loads(
            self.cli('capability', 'request', '--from', 'alpha', body=json.dumps(sample_request()).encode('utf-8')).stdout
        )
        self.assertTrue(req1['target_held'])
        req1_path = self.root / 'inbox/bridge-claude' / req1['filename']
        real_open = os.open

        def guard_req1(path, *args, **kwargs):
            self.assertNotEqual(Path(path), req1_path, 'held capability request opened')
            return real_open(path, *args, **kwargs)

        with patch.object(M.os, 'open', side_effect=guard_req1):
            fetched = M.next_mail(self.root, 'bridge-claude', 3, 'claude', CL_BRIDGE, io.BytesIO())
        self.assertEqual(fetched['read'], [])
        self.assertEqual(fetched['held'], 1)
        self.assertTrue(req1_path.exists())

        # Remove lane hold, send second request, and hold exact req2 by Note-ID
        (self.root / 'inbox/state/hold-bridge-claude.json').unlink()
        req2 = json.loads(
            self.cli('capability', 'request', '--from', 'alpha', body=json.dumps(sample_request()).encode('utf-8')).stdout
        )
        self.assertFalse(req2['target_held'])
        self.cli(
            'hold', 'bridge-claude', '--note', req2['note_id'], '--owner', 'owner',
            '--reason', 'single request hold', '--review-at', '2020-01-03T00:00:00Z',
        )
        req2_path = self.root / 'inbox/bridge-claude' / req2['filename']

        def guard_req2(path, *args, **kwargs):
            self.assertNotEqual(Path(path), req2_path, 'note-held capability request opened')
            return real_open(path, *args, **kwargs)

        with patch.object(M.os, 'open', side_effect=guard_req2):
            fetched2 = M.next_mail(self.root, 'bridge-claude', 3, 'claude', CL_BRIDGE, io.BytesIO())
        self.assertEqual(fetched2['read'], [req1['note_id']])
        self.assertEqual(fetched2['held'], 1)
        self.assertTrue(req2_path.exists())

        # Lane hold on result_owner holds the result note unopened
        self.cli(
            'hold', 'alpha', '--owner', 'owner', '--reason', 'owner pause',
            '--review-at', '2020-01-03T00:00:00Z',
        )
        res = json.loads(
            self.cli(
                'capability', 'result', '--from', 'bridge-claude', '--request', req1['note_id'],
                body=json.dumps(sample_published_result()).encode('utf-8'),
            ).stdout
        )
        self.assertTrue(res['target_held'])
        res_path = self.root / 'inbox/alpha' / res['filename']

        def guard_res(path, *args, **kwargs):
            self.assertNotEqual(Path(path), res_path, 'held capability result opened')
            return real_open(path, *args, **kwargs)

        with patch.object(M.os, 'open', side_effect=guard_res):
            fetched_res = M.next_mail(self.root, 'alpha', 7, 'codex', CX_ALPHA, io.BytesIO())
        self.assertEqual(fetched_res['read'], [])
        self.assertEqual(fetched_res['held'], 1)
        self.assertTrue(res_path.exists())

    def test_unknown_refused_failed_safe_classes_and_unknown_retained_once(self):
        req = json.loads(
            self.cli('capability', 'request', '--from', 'alpha', body=json.dumps(sample_request()).encode('utf-8')).stdout
        )
        self.cli('next', '--lane', 'bridge-claude', '--gen', '3', '--provider', 'claude', '--address', CL_BRIDGE)
        before_unknown = self.snapshot_files()

        # Unknown outcome: written once to result_owner, never auto-retried, no extra store
        unk = json.loads(
            self.cli(
                'capability', 'result', '--from', 'bridge-claude', '--request', req['note_id'],
                body=json.dumps(sample_status_result('unknown', 'timeout-after-submit')).encode('utf-8'),
            ).stdout
        )
        self.assertEqual(unk['status'], 'unknown')
        self.assertEqual(unk['reason_class'], 'timeout-after-submit')
        self.assertTrue(unk['reconciliation_required'])
        self.assertFalse(unk['auto_retry'])
        self.assertEqual(list((self.root / 'inbox/bridge-claude').glob('*.md')), [])
        self.assertEqual(
            set(self.snapshot_files()) - set(before_unknown),
            {'inbox/alpha/' + unk['filename']},
        )

        out = self.cli(
            'next', '--lane', 'alpha', '--gen', '7', '--provider', 'codex', '--address', CX_ALPHA
        ).stdout.decode('utf-8')
        self.assertIn('"status": "unknown"', out)
        self.assertIn('"reason_class": "timeout-after-submit"', out)
        self.assertIn('"reconciliation_required": true', out)
        self.assertIn('"auto_retry": false', out)
        self.assertEqual(list((self.root / 'inbox/alpha').glob('*.md')), [])
        self.assertEqual(len(list((self.root / 'inbox/sent/alpha').glob('*.md'))), 1)
        self.assertEqual(list((self.root / 'inbox/bridge-claude').glob('*.md')), [])

        # Refused (read-budget-exceeded) and failed (native-tool-failed) safe classes work
        for status, reason in (('refused', 'read-budget-exceeded'), ('failed', 'native-tool-failed')):
            res = json.loads(
                self.cli(
                    'capability', 'result', '--from', 'bridge-claude', '--request', req['note_id'],
                    body=json.dumps(sample_status_result(status, reason)).encode('utf-8'),
                ).stdout
            )
            self.assertEqual((res['status'], res['reason_class']), (status, reason))
            self.assertFalse(res['reconciliation_required'])
            self.assertFalse(res['auto_retry'])

        # Reject raw error text, cross-status reason class, and mixed published/reason fields
        before_bad = self.snapshot_files()
        raw_sentinel = 'RAW_PROVIDER_TRACEBACK_DO_NOT_LOG'
        bad_results = [
            sample_status_result('unknown', raw_sentinel),
            sample_status_result('unknown', 'grant-missing'),
            sample_status_result('refused', 'timeout-after-submit'),
            {**sample_status_result('unknown', 'outcome-unknown'), 'served_readback_ref': 'readback:x'},
            {**sample_published_result(), 'reason_class': 'outcome-unknown'},
            {k: v for k, v in sample_published_result().items() if k != 'served_readback_ref'},
        ]
        for bad in bad_results:
            proc = self.cli(
                'capability', 'result', '--from', 'bridge-claude', '--request', req['note_id'],
                body=json.dumps(bad).encode('utf-8'),
                check=False,
            )
            self.assertEqual(proc.returncode, 2)
            self.assertNotIn(raw_sentinel.encode('utf-8'), proc.stderr)
            self.assertNotIn(raw_sentinel.encode('utf-8'), proc.stdout)
        self.assertEqual(self.snapshot_files(), before_bad)

    def test_malformed_payloads_never_write_and_never_leak(self):
        before = self.snapshot_files()
        valid_note = '20200102T170000Z-' + 'b' * 32

        raw_bad_bodies = [
            (b'', 'payload-empty'),
            (b' ' * (C.MAX_STDIN_BYTES + 1), 'payload-too-large'),
            (b'\xff\xfe', 'invalid-utf8'),
            (b'[]', 'json-object-required'),
            (b'"text"', 'json-object-required'),
            (b'123', 'json-object-required'),
            (b'null', 'json-object-required'),
            (b'{"schema_version": NaN}', 'invalid-json'),
            (b'{not-json', 'invalid-json'),
            # Keep this malformed even when a decoder handles deep valid JSON.
            (b'{"deep":' + b'[' * 2000 + b'0' + b']' * 1999 + b'}', 'invalid-json'),
            (
                (
                    '{"schema_version":1,"schema_version":1,"capability":"claude-artifact","operation":"publish",'
                    '"target_id":"t","source_manifest_ref":"manifest:a@v1","source_version":"v1",'
                    '"audience":"private","result_owner":"alpha","grant_selector":"grant:a"}'
                ).encode('utf-8'),
                'duplicate-json-key',
            ),
        ]
        for raw, expected_err in raw_bad_bodies:
            with self.subTest(raw_err=expected_err):
                proc = self.cli('capability', 'request', '--from', 'alpha', body=raw, check=False)
                self.assertEqual(proc.returncode, 2)
                self.assertEqual(json.loads(proc.stderr)['error'], expected_err)

        bad_requests = [
            ({k: v for k, v in sample_request().items() if k != 'grant_selector'}, 'missing-fields'),
            (sample_request(operation='update'), 'missing-fields'),
            ({**sample_request(), 'extra': 'ambiguous'}, 'unexpected-fields'),
            ({**sample_request(), 'request_id': valid_note}, 'unexpected-fields'),
            ({**sample_request(), 'provider': 'claude'}, 'unexpected-fields'),
            ({**sample_request(), 'credentials': 'x'}, 'unexpected-fields'),
            ({**sample_request(), 'assets': ['index.html']}, 'unexpected-fields'),
            ({**sample_request(), 'base_version': 'ver:1'}, 'unexpected-fields'),
            (sample_request(schema_version=2), 'invalid-schema-version'),
            (sample_request(schema_version=True), 'invalid-schema-version'),
            (sample_request(schema_version='1'), 'invalid-schema-version'),
            (sample_request(operation='delete'), 'unsupported-operation'),
            (sample_request(capability='unknown-cap'), 'unknown-capability'),
            (sample_request(audience='everyone'), 'invalid-audience'),
            (sample_request(audience='Owner-Only'), 'invalid-audience'),
            (sample_request(audience='owner_only'), 'invalid-audience'),
            (sample_request(audience=['owner-only']), 'invalid-audience'),
            (sample_request(target_id='bad\nline'), 'control-character-refused'),
            (sample_request(target_id='bad\x00nul'), 'control-character-refused'),
            (sample_request(target_id='bad\x1besc'), 'control-character-refused'),
            (sample_request(source_manifest_ref='/tmp/bad\x7fdel.json'), 'control-character-refused'),
            (sample_request(source_manifest_ref='/tmp/bad\x85nel.json'), 'control-character-refused'),
            ({**sample_request(), 'bad\nkey': 'x'}, 'control-character-refused'),
            (sample_request(source_manifest_ref={'files': ['index.html']}), 'invalid-field'),
            (sample_request(source_manifest_ref=7), 'invalid-field'),
            (sample_request(source_manifest_ref=''), 'invalid-field'),
            (sample_request(source_manifest_ref='a' * (C.MAX_REF_BYTES + 1)), 'invalid-field'),
            (sample_request(source_manifest_ref='é' * (C.MAX_REF_BYTES // 2 + 1)), 'invalid-field'),
            (sample_request(source_manifest_ref='\ud800'), 'invalid-field'),
            (sample_request(source_version=None), 'invalid-field'),
        ]
        for payload, expected_err in bad_requests:
            with self.subTest(err=expected_err, payload=repr(payload)):
                proc = self.cli(
                    'capability', 'request', '--from', 'alpha',
                    body=json.dumps(payload).encode('utf-8'),
                    check=False,
                )
                self.assertEqual(proc.returncode, 2)
                self.assertEqual(json.loads(proc.stderr), {'ok': False, 'error': expected_err})
                self.assertEqual(proc.stdout, b'')

        # Invalid request Note-ID and malformed published fields on result
        for bad_req_id in ('not-a-note-id', valid_note + '--queue.md', '../bad', ''):
            proc = self.cli(
                'capability', 'result', '--from', 'bridge-claude', '--request', bad_req_id,
                body=json.dumps(sample_published_result()).encode('utf-8'),
                check=False,
            )
            self.assertEqual(proc.returncode, 2)
            self.assertEqual(json.loads(proc.stderr)['error'], 'invalid-request-id')

        for bad_result, expected_err in (
            (sample_published_result(served_readback_ref=''), 'invalid-field'),
            (sample_published_result(served_readback_ref={'url': 'https://artifacts.example.test/v1'}), 'invalid-field'),
            (sample_published_result(provider_version_ref='ver\n2'), 'control-character-refused'),
            (sample_published_result(audience='owner_only'), 'invalid-audience'),
            ({**sample_published_result(), 'assets': ['index.html']}, 'unexpected-fields'),
            ({**sample_published_result(), 'base_version': 'ver:1'}, 'unexpected-fields'),
        ):
            with self.subTest(err=expected_err, payload=repr(bad_result)):
                proc = self.cli(
                    'capability', 'result', '--from', 'bridge-claude', '--request', valid_note,
                    body=json.dumps(bad_result).encode('utf-8'),
                    check=False,
                )
                self.assertEqual(proc.returncode, 2)
                self.assertEqual(json.loads(proc.stderr), {'ok': False, 'error': expected_err})

        self.assertEqual(self.snapshot_files(), before)

    def test_no_native_calls_or_manifest_path_reads(self):
        # A real file at the absolute referenced path is never opened; the reference is carried literally.
        manifest_file = self.root / 'Shared Manifests' / 'Résumé 報告' / 'manifest v1.json'
        manifest_file.parent.mkdir(parents=True)
        manifest_file.write_text('{"never_read": true}\n')
        guarded = manifest_file.resolve()
        real_os_open, real_io_open = os.open, io.open

        def check(path):
            if not isinstance(path, int):
                self.assertNotEqual(Path(os.fsdecode(path)).resolve(), guarded, 'manifest reference must never be opened')

        def guard_os_open(path, *args, **kwargs):
            check(path)
            return real_os_open(path, *args, **kwargs)

        def guard_io_open(file, *args, **kwargs):
            check(file)
            return real_io_open(file, *args, **kwargs)

        with patch.object(subprocess, 'Popen', side_effect=AssertionError('no subprocess allowed')), \
             patch.object(subprocess, 'run', side_effect=AssertionError('no subprocess allowed')), \
             patch.object(os, 'execvp', side_effect=AssertionError('no exec allowed')), \
             patch.object(os, 'open', side_effect=guard_os_open), \
             patch.object(io, 'open', side_effect=guard_io_open), \
             patch('builtins.open', side_effect=guard_io_open):
            desc = C.describe()
            self.assertTrue(desc['ok'])
            req = C.send_request(
                self.root, 'alpha',
                sample_request(source_manifest_ref=str(manifest_file), audience='owner-only'),
                now=NOW,
            )
            self.assertEqual(req['lane'], 'bridge-claude')
            self.assertEqual(req['audience'], 'owner-only')
            res = C.send_result(
                self.root, 'bridge-claude', req['note_id'],
                sample_published_result(audience='owner-only'),
                now=NOW,
            )
            self.assertEqual(res['lane'], 'alpha')
            self.assertEqual(res['request_note_id'], req['note_id'])

        envelope = note_envelope((self.root / 'inbox/bridge-claude' / req['filename']).read_text(encoding='utf-8'))
        self.assertEqual(envelope['source_manifest_ref'], str(manifest_file))
        self.assertEqual(envelope['audience'], 'owner-only')
        self.assertEqual(manifest_file.read_text(), '{"never_read": true}\n')


if __name__ == '__main__':
    unittest.main()
