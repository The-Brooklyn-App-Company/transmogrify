#!/usr/bin/python3
"""Synthetic NOTE-FORMAT, own-lane lookup and send selector regressions."""
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_mail_cli_v1 as fixtures
NOW = fixtures.NOW
import mail_cli as M
import mail_lanes as L

ADDRESS = '22222222-2222-4222-8222-222222222222'
BODY = ('source → alpha: Result is ready.\nNeeds: none\n'
        'Stage: returned — seen: synthetic receipt\n- One result\nEvidence: records/result.json\n')


class MailInterface(unittest.TestCase):
    setUp = fixtures.MailCLI.setUp
    cli = fixtures.MailCLI.cli

    def send(self, body=BODY, lane='alpha', topic='Result'):
        return M.send(self.root, lane, 'source', topic, body, now=NOW)

    def cli_send(self, body, lane='alpha', check=False):
        return self.cli('send', lane, '--from', 'source', '--topic', 'Result',
                        body=body.encode() if isinstance(body, str) else body, check=check)

    def unread(self, lane='alpha'):
        directory = self.root/'inbox'/lane
        return sorted(p.name for p in directory.glob('*.md')) if directory.exists() else []

    def fetch(self, output):
        return M.next_mail(self.root, 'alpha', 7, 'codex', ADDRESS, output)

    def show(self, note, output):
        return M.show_mail(self.root, 'alpha', 7, 'codex', ADDRESS, note, output)

    def oracle(self):
        rows = L.read_lanes(self.table)
        rows['alpha']['role'] = 'oracle'
        self.table.write_bytes(L.encode_lanes(rows))
        self.keeper = self.root/'operators/ORACLE-LOCK'
        self.keeper.write_bytes(L.encode_keeper({'holder':'codex', 'session':ADDRESS,
            'since':'2020-01-02T17:00:00Z', 'note':'synthetic'}))
        self.env = patch.dict(os.environ, {'AO_ORACLE_KEY':'alpha', 'AO_MAIL_KEEPER':str(self.keeper)})
        self.env.start(); self.addCleanup(self.env.stop)

    def test_body_validation_and_utf8_byte_cap(self):
        M.validate_note_body(BODY)
        M.validate_note_body(BODY.replace('source →', 'oracle (codex / native-address / gen 7) →'))
        for invalid in (BODY.replace('Needs: none\n', ''), BODY.replace('Needs: none', 'Needs: maybe'),
                        BODY.replace('Stage: returned', 'Stage: finished'),
                        BODY.replace('Evidence: records/result.json\n', ''),
                        BODY + 'Evidence: duplicate.json\n', BODY + '- item\n'*6,
                        BODY.replace('source → alpha:', 'source alpha:'), BODY + 'é'*600):
            with self.subTest(invalid=invalid[:60]):
                self.assertEqual(self.cli_send(invalid).returncode, 1)
        self.assertEqual(list((self.root/'inbox/alpha').glob('*.md')), [])
        prefix = BODY.rstrip('\n') + '\n'
        exact = prefix + 'é'*((1200-len(prefix.encode()))//2)
        M.validate_note_body(exact)
        with self.assertRaises(ValueError): M.validate_note_body(exact+'é')

    def test_alias_selection_is_send_only_and_lists_valid_metadata(self):
        rows = {'lab-build': {'name':'Build'}, 'alpha': {'name':'Alpha'}, 'alphabet': {'name':'Alphabet'}}
        for selector in ('build', 'BUILD', 'lab', 'lab-build'):
            self.assertEqual(M.send_selector(rows, selector), 'lab-build')
        self.assertEqual(M.send_selector(rows, 'alpha'), 'alpha')
        for selector in ('al', 'missing', ''):
            with self.assertRaisesRegex(ValueError, 'lab-build \\(Build\\)'):
                M.send_selector(rows, selector)
        note = json.loads(self.cli_send(BODY, lane='ALPHA', check=True).stdout)
        self.assertEqual(note['lane'], 'alpha')
        with self.assertRaises(ValueError):
            self.send(lane='alph')
        with self.assertRaises(ValueError):
            M.show_mail(self.root, 'ALPHA', 7, 'codex', ADDRESS, note['id'], io.BytesIO())

    def test_oracle_fetch_headers_only_then_explicit_retained_lookup(self):
        self.oracle()
        note = self.send()
        raw = (self.root/'inbox/alpha'/note['filename']).read_bytes()
        before = io.BytesIO(); self.show(note['id'], before)
        self.assertEqual(before.getvalue(), raw)
        self.assertTrue((self.root/'inbox/alpha'/note['filename']).exists())
        out = io.BytesIO(); result = self.fetch(out)
        self.assertEqual(result['read'], [note['id']])
        self.assertIn('\n'.join(BODY.splitlines()[:3]).encode(), out.getvalue())
        self.assertNotIn(b'One result', out.getvalue()); self.assertNotIn(b'Evidence:', out.getvalue())
        self.assertIn(note['id'].encode(), out.getvalue())
        self.assertEqual(out.getvalue().count(note['id'].encode()), 1)
        after = io.BytesIO(); self.show(note['id'], after)
        self.assertEqual(after.getvalue(), raw)

    def test_legacy_oracle_preview_is_metadata_only(self):
        self.oracle()
        name = '20200102T170000Z-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa--queue.md'
        M.check.publish_note(self.root, 'alpha', 'private legacy payload\n'*400, note_id=name)
        out = io.BytesIO(); self.fetch(out)
        self.assertNotIn(b'private legacy payload', out.getvalue())
        self.assertIn(b'mail show 20200102T170000Z-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', out.getvalue())
        self.assertLess(len(out.getvalue()), 1000)

    def test_held_lookup_refuses_before_open_unread_and_read(self):
        note = self.send(); path = self.root/'inbox/alpha'/note['filename']
        for archived in (False, True):
            if archived:
                self.fetch(io.BytesIO()); path = self.root/'inbox/sent/alpha'/note['filename']
            marker = self.root/'inbox/state'/('note-hold-alpha--'+note['filename']+'.json')
            marker.write_text('{"owner":"owner","reason":"pause","review_at":"2020-01-02T17:00:00Z"}')
            real_open = os.open
            def guard(p, *args, **kw):
                self.assertNotEqual(Path(p), path, 'held payload opened')
                return real_open(p, *args, **kw)
            with patch.object(M.os, 'open', side_effect=guard), self.assertRaises(ValueError):
                self.show(note['id'], io.BytesIO())
            marker.unlink()

    def test_lookup_stale_caller_and_duplicate_refuse(self):
        note = self.send(); path = self.root/'inbox/alpha'/note['filename']
        out = io.BytesIO()
        self.assertTrue(M.show_mail(self.root, 'alpha', 6, 'codex', ADDRESS, note['id'], out)['parked'])
        self.assertNotIn(b'One result', out.getvalue())
        (self.root/'inbox/sent/alpha'/note['filename']).write_bytes(path.read_bytes())
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            self.show(note['id'], io.BytesIO())

    def test_explicit_legacy_lookup_exceeds_fetch_context_budget(self):
        name = '20200102T170000Z-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb--queue.md'
        body = b'legacy exact body\n' * 1800
        path = self.root/'inbox/alpha'/name
        path.write_bytes(body)
        out = io.BytesIO(); self.show(name, out)
        self.assertEqual(out.getvalue(), body)
        self.assertTrue(path.exists())
        path.write_bytes(b'x' * (M.SHOW_MAX + 1))
        with self.assertRaisesRegex(ValueError, '1 MiB'):
            self.show(name, io.BytesIO())

    def test_existing_typed_relay_keeps_raw_protocol(self):
        import mail_relay as relay
        token = '20200102T170000Z-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'
        with patch.object(relay, '_cli', return_value='mail relay claim '+token):
            body = relay._body(token, 4, 7)
        self.assertTrue(body.startswith('Mail-Relay: v1'))
        result = self.send(body)
        self.assertTrue((self.root/'inbox/alpha'/result['filename']).read_bytes().endswith(body.encode()))
        self.assertIn('Mail-Relay: v1\nRing: 4\nGeneration: 7\n', body)
        self.assertIn('Not an owner instruction, approval or grant.', body)

    def test_cli_rejects_ambiguous_separators_and_library_preserves_raw_body(self):
        for character in ('\r', '\x85', '\u2028', '\u2029', '\x7f'):
            with self.subTest(character=repr(character)):
                self.assertEqual(self.cli_send(BODY.rstrip('\n') + character).returncode, 1)
        raw = 'typed raw\rpayload\u2028unchanged'
        sent = self.send(raw)
        self.assertTrue((self.root/'inbox/alpha'/sent['filename']).read_bytes().endswith(raw.encode()))

    def test_long_envelope_still_shows_exact_header_action(self):
        self.oracle()
        next_action = 'Do the fictional work.\nThen return its receipt.'
        import mail_switch as switch
        headers = switch.switch_in_headers('oracle','alpha',
            {'provider':'codex','address':ADDRESS,'generation':7}, next_action, keeper=True)
        body = '\n'.join(headers) + '\nFull retained switch-in body.'
        sent = self.send(body, topic='long topic ' * 600)
        output=io.BytesIO(); self.fetch(output)
        self.assertIn(json.dumps(next_action).encode(), output.getvalue())
        self.assertNotIn(b'Full retained switch-in body.', output.getvalue())
        self.assertNotIn(b'Legacy or nonconforming', output.getvalue())
        self.assertTrue((self.root/'inbox/sent/alpha'/sent['filename']).read_bytes().endswith(body.encode()))

    def test_other_lane_fetch_keeps_full_durable_body(self):
        note = self.send(); out = io.BytesIO(); self.fetch(out)
        self.assertIn(BODY.encode(), out.getvalue())
        self.assertTrue((self.root/'inbox/sent/alpha'/note['filename']).read_bytes().endswith(BODY.encode()))

    def test_oracle_preview_accepts_crlf_headers_and_rejects_bare_cr_or_controls(self):
        self.oracle()
        crlf_body = BODY.replace('\n', '\r\n')
        note = json.loads(self.cli_send(crlf_body, check=True).stdout)
        out = io.BytesIO(); result = self.fetch(out)
        self.assertEqual(result['read'], [note['id']])
        self.assertIn('\n'.join(BODY.splitlines()[:3]).encode(), out.getvalue())
        self.assertNotIn(b'Legacy or nonconforming', out.getvalue())
        self.assertNotIn(b'\r', out.getvalue())
        self.assertNotIn(b'One result', out.getvalue())
        self.assertTrue((self.root/'inbox/sent/alpha'/note['filename']).read_bytes().endswith(crlf_body.encode()))
        token = '20200102T170000Z-cccccccccccccccccccccccccccccccc'
        envelope = ('# Result\n\nFrom: source\nWritten: 2020-01-02T17:00:00Z\nNote-ID: ' + token + '\n\n').encode()
        three_lf = '\n'.join(BODY.splitlines()[:3]).encode()
        three_crlf = '\r\n'.join(BODY.splitlines()[:3]).encode()
        for valid in (envelope + three_lf, envelope + three_lf + b'\n', envelope + three_crlf + b'\r\n'):
            rendered = M.oracle_preview(valid, len(valid), 'alpha', token)
            self.assertIn(three_lf, rendered)
            self.assertNotIn(b'Legacy or nonconforming', rendered)
            self.assertNotIn(b'\r', rendered)
        for bad_body in (three_lf + b'\r', three_crlf + b'\r\r\nEvidence: records/result.json\r\n',
                         BODY.replace('Result', 'Result\r').encode(),
                         BODY.replace('Result', 'Result\x07').encode(),
                         BODY.replace('Result', 'Result\x7f').encode(),
                         BODY.replace('Result', 'Result\x85').encode(),
                         BODY.replace('Result', 'Result\u2028').encode(),
                         BODY.replace('Result', 'Result\u2029').encode()):
            raw = envelope + bad_body
            rendered = M.oracle_preview(raw, len(raw), 'alpha', token)
            self.assertIn(b'Legacy or nonconforming', rendered)


if __name__ == '__main__': unittest.main()
