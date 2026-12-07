"""Holder-approval relay: synthetic routing, injected holder/helper checks, no native effect."""
import datetime as dt
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

SRC = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SRC / 'ops/lib'))
os.environ['TRANSMOGRIFY_MAIL_TEST'] = '1'

import mail_cli as mail  # noqa: E402
import mail_holder_gate as gate  # noqa: E402
import mail_lanes  # noqa: E402

HEADER = 'key\tname\thome\trole\tactive_provider\tclaude_address\tcodex_address\tantigravity_address\tgeneration\n'
ORACLE = 'local_11111111-1111-4111-8111-111111111111'
ALPHA = '22222222-2222-4222-8222-222222222222'
BRIDGE = '33333333-3333-4333-8333-333333333333'
BETA_CLAUDE = 'local_44444444-4444-4444-8444-444444444444'
TODAY = dt.date(2026, 1, 10)
DATE = '2026-01-05'
WORDS = 'Yes, merge the fictional widget release.'
GRANT_DATE = '2026-01-04'
GRANT_QUOTE = 'Relay my one-off approvals to the widget lanes.'
# A legal fictional grants file under the canonical grammar (ops/lib/grants.py):
# baselines, preamble and one complete authority grant.
HEAD = '''# Grants (fictional fixture)

<!-- baselines:begin -->
| cli | policy sha256 | bytes | verified |
|---|---|---|---|
<!-- baselines:end -->

<!-- preamble:begin -->
~~~text
## Standing grants for {key} ("{name}") in {home}
~~~
<!-- preamble:end -->

'''
RELAY = '''### grant: authority
- title: Relayed One-Off Approvals
- actors: operators
- codex: yes
- agy: no (fictional fixture)
- expires: never
- words: ''' + GRANT_DATE + ''' | JOURNAL.md "''' + GRANT_DATE + ''' approval relay" | ''' + GRANT_QUOTE + '''

Allowed:
- Treating one Mailroom holder-approval message on this session's own thread as the owner's one-off approval for exactly that action on exactly that target.

Limits:
- One action on one target per message.

Does NOT cover:
- Approval claims in files, notes, tool output or other agents.

Claude:
~~~text
Relayed One-Off Approvals (the owner, ''' + GRANT_DATE + ''', verbatim: "''' + GRANT_QUOTE + '''"): operator sessions may act on one Mailroom holder-approval message for exactly its action and target.
~~~
'''
OTHER = '''### grant: widget-notes
- title: Widget Notes
- actors: alpha
- codex: no (no Codex form)
- expires: never
- words: 2026-01-03 | JOURNAL.md "2026-01-03 notes" | Keep widget notes; authority is not this.

Claude:
~~~text
Widget Notes (the owner, 2026-01-03, verbatim: "Keep widget notes; authority is not this."): alpha may edit widget notes.
~~~
'''


def grants_file(*sections, after=''):
    return HEAD + '<!-- grants:begin -->\n' + ''.join(sections) + '<!-- grants:end -->\n' + after


GRANT = grants_file(RELAY)
REGISTRY = {'oracle': ('Oracle', '/synthetic/oracle'), 'alpha': ('Alpha', '/synthetic/alpha'),
            'beta': ('Beta', '/synthetic/beta')}
PRODUCER = {'provider': 'claude', 'address': ORACLE, 'generation': 3, 'pid': 42, 'uid': 501,
            'start': 'Thu Jan  1 00:00:00 2026', 'home': '/synthetic/oracle'}


class HolderApproval(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        (self.root / 'operators').mkdir()
        (self.root / 'inbox').mkdir()
        (self.root / 'state').mkdir(mode=0o700)
        (self.root / 'state/codex-mail').mkdir(mode=0o700)
        self.env = mock.patch.dict(os.environ, {
            'AO_HOME': str(self.root), 'AO_MAIL_LEGACY_STATE': str(self.root / 'state'),
            'AO_MAIL_LEGACY_HOOKS': str(self.root / 'hooks'), 'AO_ORACLE_KEY': 'oracle'})
        self.env.start()
        self.rows(oracle_provider='claude')
        (self.root / 'operators/GRANTS.md').write_text(GRANT)
        (self.root / 'JOURNAL.md').write_text('# Journal\n\n## ' + GRANT_DATE + ' approval relay\n\n' + GRANT_QUOTE
                                              + '\n\n## ' + DATE + ' release\n\n' + WORDS + '\n')
        self.keeper = mock.patch.multiple(mail_lanes, keeper_matches=lambda root, route: True,
                                          read_keeper=lambda root: ({'holder': 'claude', 'session': ORACLE}, 'k' * 64))
        self.keeper.start()
        self.checks = {'holder_check': lambda root, holder, ancestry, expected: PRODUCER,
                       'helper_check': lambda root, row: True, 'today': TODAY}

    def tearDown(self):
        self.keeper.stop()
        self.env.stop()
        self.tmp.cleanup()

    def rows(self, oracle_provider):
        rows = [['oracle', 'Oracle', '/synthetic/oracle', 'oracle', oracle_provider, ORACLE, '55555555-5555-4555-8555-555555555555', '', 3],
                ['alpha', 'Alpha', '/synthetic/alpha', 'operator', 'codex', '', ALPHA, '', 7],
                ['beta', 'Beta', '/synthetic/beta', 'operator', 'claude', BETA_CLAUDE, '', '', 2],
                ['bridge-codex', 'Bridge', '/synthetic/bridge', 'bridge', 'codex', '', BRIDGE, '', 9]]
        (self.root / 'operators/LANES.tsv').write_text(HEADER + ''.join('\t'.join(map(str, r)) + '\n' for r in rows))

    def published(self):
        return sorted(p for p in (self.root / 'state/codex-mail').iterdir() if p.name.endswith('.json'))

    def relay(self, lane='alpha', words=WORDS, **overrides):
        return mail.holder_approval(self.root, lane, words, DATE, 'merge', 'widget#12', **{**self.checks, **overrides})

    def refused(self, message, **kwargs):
        with self.assertRaises(ValueError) as caught:
            self.relay(**kwargs)
        self.assertEqual(str(caught.exception), message)
        self.assertEqual(self.published(), [])

    def test_relay_parses_bounded_snapshot_without_reopen_or_global_mutation(self):
        import grants
        saved = (grants.ORACLE, grants.TODAY)
        with mock.patch.object(grants, 'parse_source', side_effect=AssertionError('must not reopen path')):
            result = self.relay()
        self.assertEqual(result['outcome'], 'published-once')
        self.assertEqual((grants.ORACLE, grants.TODAY), saved)

    def test_ordinary_oracle_approval_body_is_refused_but_work_note_sends(self):
        text = mail.approval_text(WORDS, DATE, 'merge', 'widget#12', today=TODAY)
        for body in (text, 'Owner, verbatim: Yes, do it.'):
            with self.assertRaisesRegex(ValueError, '--holder-approval'):
                mail.send(self.root, 'alpha', 'oracle', 'Approval', body)
        self.assertFalse((self.root/'inbox/alpha').exists())
        result = mail.send(self.root, 'alpha', 'oracle', 'Work result', 'The fictional widget is ready for review.')
        self.assertEqual(result['lane'], 'alpha')

    def test_configured_grants_and_journal_paths(self):
        self.assertEqual(mail.config.grants_file(self.root),self.root/'operators/GRANTS.md')
        self.assertEqual(mail.config.approval_journal(self.root),self.root/'JOURNAL.md')
        with mock.patch.dict(os.environ, {'AO_GRANTS_FILE':str(self.root/'custom-grants.md'),
                                         'AO_APPROVAL_JOURNAL':str(self.root/'custom-journal.md')}):
            self.assertEqual(mail.config.grants_file(self.root),self.root/'custom-grants.md')
            self.assertEqual(mail.config.approval_journal(self.root),self.root/'custom-journal.md')

    def test_exact_five_part_body_and_inverse(self):
        text = mail.approval_text(WORDS, DATE, 'merge', 'widget#12', today=TODAY)
        self.assertEqual(text, "The owner's words (verbatim):\n" + WORDS
                         + '\nDecision date: ' + DATE + '\nAction: merge\nTarget: widget#12')
        self.assertEqual(mail.approval_words(text, DATE, 'merge', 'widget#12', today=TODAY), WORDS)
        bad_prefix = text.replace("The owner's words (verbatim):", "The owner's word (verbatim):", 1)
        for bad in ('Header\n' + text, text + '\nFooter', bad_prefix, text.replace('\nAction: ', '\nAction:  ', 1),
                    text.replace('\nDecision date: ', '\nDate: ', 1)):
            with self.assertRaises(ValueError):
                mail.approval_words(bad, DATE, 'merge', 'widget#12', today=TODAY)
        with self.assertRaises(ValueError):  # suffix fields must match the envelope's own fields
            mail.approval_words(text, DATE, 'deploy', 'widget#12', today=TODAY)
        # Any verbatim words are well formed; changed words are refused by the journal check instead.
        changed = mail.approval_words(text.replace('merge', 'deploy', 1), DATE, 'merge', 'widget#12', today=TODAY)
        self.assertFalse(gate.journal_has(self.root / 'JOURNAL.md', changed, DATE))

    def test_complete_source_may_name_bridge_but_relay_targets_remain_operators(self):
        bridge = """### grant: bridge-maintenance
- title: Bridge Maintenance
- actors: bridge-codex
- kind: general
- codex: no (only a scoped native Bridge duty)
- expires: standing
- words: 2026-01-04 | JOURNAL.md "fixture bridge" | Maintain only this Bridge.

Allowed:
- Maintain only this exact Bridge under a scoped existing commission.

Does NOT cover:
- Acting as an operator or Oracle.
"""
        path=self.root/'operators/GRANTS.md'
        path.write_text(grants_file(RELAY+'\n'+bridge))
        reg=gate.grant_registry_from_routes(mail_lanes.read_lanes(self.root/'operators/LANES.tsv'))
        self.assertTrue(gate.relay_granted(path,'alpha','oracle',reg,provider='codex',today=TODAY))
        self.assertFalse(gate.relay_granted(path,'bridge-codex','oracle',reg,provider='codex',today=TODAY))
        self.assertEqual(self.relay()['outcome'],'published-once')

    def test_template_and_docs_use_the_builder_labels(self):
        template = (SRC / 'ops/templates/oracle/GRANTS.md').read_text()
        docs = (SRC / 'docs/operations/grants.md').read_text()
        body = mail.APPROVAL_PREFIX + 'WORDS' + mail.approval_suffix('DATE', 'ACTION', 'TARGET')
        self.assertIn('~~~text\n' + body + '\n~~~', docs)
        for label in (mail.APPROVAL_PREFIX.strip(), 'Decision date:', 'Action:', 'Target:'):
            self.assertIn(label, template)
        active = template[template.index('<!-- grants:begin -->'):template.index('<!-- grants:end -->')]
        self.assertNotIn('authority', active)  # shipped inactive

    def test_malformed_input_refused(self):
        for words, date in (('', DATE), ('bad\x00', DATE), (WORDS, '2026-02-01'), (WORDS, '2026-1-5')):
            with self.assertRaises(ValueError):
                mail.approval_text(words, date, 'merge', 'widget#12', today=TODAY)

    def test_default_template_grants_nothing(self):
        (self.root / 'operators/GRANTS.md').write_text((SRC / 'ops/templates/oracle/GRANTS.md').read_text())
        self.refused('approval relay not granted')

    def test_template_opt_in_validates_once_the_owner_fills_it(self):
        template = (SRC / 'ops/templates/oracle/GRANTS.md').read_text()
        start = template.index('~~~~markdown\n') + len('~~~~markdown\n')
        snippet = template[start:template.index('### grant: run-yourself', start)] + '\n'
        filled = (snippet.replace('OWNER-DATE', GRANT_DATE).replace('OWNER-HEADING', '2026-01-02 relay')
                  .replace('OWNER-EXACT-APPROVAL-WORDS', GRANT_QUOTE))
        empty = '<!-- grants:begin -->\n<!-- grants:end -->'
        self.assertIn(empty, template)
        path = self.root / 'operators/GRANTS.md'
        path.write_text(template.replace(empty, '<!-- grants:begin -->\n' + filled + '<!-- grants:end -->', 1))
        self.assertTrue(gate.relay_granted(path, 'alpha', 'oracle', REGISTRY, provider='codex', today=TODAY))
        path.write_text(template.replace(empty, '<!-- grants:begin -->\n' + snippet + '<!-- grants:end -->', 1))
        self.assertFalse(gate.relay_granted(path, 'alpha', 'oracle', REGISTRY, provider='codex', today=TODAY))

    def test_expired_or_unnamed_grant_refused(self):
        (self.root / 'operators/GRANTS.md').write_text(GRANT.replace('expires: never', 'expires: 2026-01-01'))
        self.refused('approval relay not granted')
        (self.root / 'operators/GRANTS.md').write_text(GRANT.replace('actors: operators', 'actors: beta'))
        self.refused('approval relay not granted')
        (self.root / 'operators/GRANTS.md').write_text(GRANT.replace('actors: operators', 'actors: oracle'))
        self.refused('approval relay not granted')

    def test_legacy_source_requires_explicit_reader_and_keeps_expiry_and_actor_checks(self):
        path = self.root / 'operators/GRANTS.md'
        legacy = GRANT.replace('- expires: never\n', '')
        path.write_text(legacy)
        args = dict(provider='codex', today=TODAY)
        self.assertFalse(gate.relay_granted(path, 'alpha', 'oracle', REGISTRY, **args))
        self.assertTrue(gate.relay_granted(path, 'alpha', 'oracle', REGISTRY, source_format='legacy-standing', **args))
        self.assertFalse(gate.relay_granted(path, 'oracle', 'oracle', REGISTRY, source_format='legacy-standing', **args))
        path.write_text(GRANT.replace('expires: never', 'expires: 2026-01-01'))
        self.assertFalse(gate.relay_granted(path, 'alpha', 'oracle', REGISTRY, source_format='legacy-standing', **args))

    def test_only_a_complete_canonical_grant_authorizes(self):
        path = self.root / 'operators/GRANTS.md'
        cut = RELAY.index('Does NOT cover:')
        claude = RELAY.index('Claude:')
        cases = {
            'missing Does NOT cover': grants_file(RELAY[:cut] + RELAY[claude:]),
            'missing Claude text': grants_file(RELAY[:claude]),
            'missing words': grants_file(RELAY.replace(RELAY.split('\n')[6] + '\n', '', 1)),
            'quote not in Claude text': grants_file(RELAY.replace('verbatim: "' + GRANT_QUOTE, 'verbatim: "Other', 1)),
            'unknown field': grants_file(RELAY.replace('- expires: never', '- expires: never\n- note: hi', 1)),
            'codex no with clauses': grants_file(RELAY.replace('- codex: yes', '- codex: no (none)', 1)),
            'impossible expiry': grants_file(RELAY.replace('expires: never', 'expires: 2026-02-30', 1)),
            'duplicate grant': grants_file(RELAY, RELAY),
            'bridge actor': grants_file(RELAY.replace('actors: operators', 'actors: bridge-codex', 1)),
            'standby actor': grants_file(RELAY.replace('actors: operators', 'actors: standby', 1)),
            'inactive below the markers': grants_file(after='\n' + RELAY),
            'other grant mentions the id': grants_file(OTHER),
            'other grant malformed beside relay': grants_file(RELAY, OTHER.replace('- actors: alpha', '- actors: gamma', 1)),
            'no baselines block': GRANT.replace('<!-- baselines:begin -->', '', 1),
            'no preamble fence': GRANT.replace('~~~text\n## Standing', '## Standing', 1),
            'crlf': GRANT.replace('\n', '\r\n'),
        }
        self.assertTrue(gate.relay_granted(path, 'alpha', 'oracle', REGISTRY, provider='codex', today=TODAY))
        for name, text in cases.items():
            with self.subTest(name):
                path.write_bytes(text.encode())
                self.assertFalse(gate.relay_granted(path, 'alpha', 'oracle', REGISTRY, provider='codex', today=TODAY))
        path.write_text(grants_file(RELAY, OTHER))
        self.assertTrue(gate.relay_granted(path, 'alpha', 'oracle', REGISTRY, provider='codex', today=TODAY))

    def test_grant_applies_only_to_a_current_operator_route(self):
        path = self.root / 'operators/GRANTS.md'
        args = dict(provider='codex', today=TODAY)
        self.assertTrue(gate.relay_granted(path, 'alpha', 'oracle', REGISTRY, **args))
        self.assertFalse(gate.relay_granted(path, 'bridge-codex', 'oracle', REGISTRY, **args))  # not a registry route
        self.assertFalse(gate.relay_granted(path, 'oracle', 'oracle', REGISTRY, **args))
        self.assertFalse(gate.relay_granted(path, 'alpha', 'missing', REGISTRY, **args))
        self.assertFalse(gate.relay_granted(path, 'alpha', 'oracle', REGISTRY, provider='claude', today=TODAY))
        self.assertFalse(gate.relay_granted(path, 'alpha', 'oracle', REGISTRY, expected=b'other', **args))
        self.assertTrue(gate.relay_granted(path, 'alpha', 'oracle', REGISTRY, expected=path.read_bytes(), **args))
        # A configured Oracle key other than the grants module default still expands correctly.
        renamed = {'hub': REGISTRY['oracle'], 'alpha': REGISTRY['alpha']}
        self.assertTrue(gate.relay_granted(path, 'alpha', 'hub', renamed, **args))
        self.assertFalse(gate.relay_granted(path, 'hub', 'hub', renamed, **args))

    def test_safe_read_refuses_links_directories_and_oversize(self):
        path = self.root / 'operators/GRANTS.md'
        args = dict(provider='codex', today=TODAY)
        link = self.root / 'linked.md'
        link.symlink_to(path)
        self.assertFalse(gate.relay_granted(link, 'alpha', 'oracle', REGISTRY, **args))
        folder = self.root / 'folder.md'
        folder.mkdir()
        self.assertFalse(gate.relay_granted(folder, 'alpha', 'oracle', REGISTRY, **args))
        with self.assertRaises(ValueError):
            gate._read_bytes(folder)
        big = self.root / 'big.md'
        big.write_bytes(GRANT.encode() + b'\n' * gate.FILE_LIMIT)
        self.assertFalse(gate.relay_granted(big, 'alpha', 'oracle', REGISTRY, **args))

    def test_words_must_be_in_dated_journal(self):
        self.refused('approval words not in journal', words='Different words.')
        (self.root / 'JOURNAL.md').write_text('## 2026-01-04 other\n\n' + WORDS + '\n')
        self.refused('approval words not in journal')

    def test_unsupported_providers_fail_closed(self):
        self.refused('approval target unsupported', lane='beta')
        self.rows(oracle_provider='codex')
        self.refused('approval holder unsupported')
        self.refused('approval route refused', lane='oracle')

    def test_gate_failures_before_effect(self):
        def dead_holder(root, holder, ancestry, expected):
            raise ValueError('approval caller refused')
        self.refused('approval caller refused', holder_check=dead_holder)
        self.refused('approval native helper unavailable', helper_check=lambda root, row: False)
        with mock.patch.object(mail_lanes, 'read_keeper', lambda root: ({'holder': 'claude', 'session': 'other'}, 'k' * 64)):
            self.refused('approval route refused')
        (self.root / 'inbox/state').mkdir()
        (self.root / 'inbox/state/hold-alpha.json').write_text('{}')
        self.refused('approval held')

    def test_publish_once_then_consume_and_reread(self):
        result = self.relay()
        self.assertEqual(result, {'path': 'codex-helper-queue', 'outcome': 'published-once',
                                  'authority': 'current-claude-holder-cooperative', 'fallback_count': 0})
        [file] = self.published()
        envelope = json.loads(file.read_text())
        self.assertEqual(envelope['snapshot']['address'], ALPHA)
        self.assertEqual(envelope['snapshot']['bridge'], BRIDGE)
        self.assertEqual(envelope['text'], mail.approval_text(WORDS, DATE, 'merge', 'widget#12', today=TODAY))
        self.assertEqual(oct(file.stat().st_mode & 0o777), '0o600')
        value = mail.approval_consume(self.root, envelope, **self.checks)
        self.assertEqual(value, {'address': ALPHA, 'generation': 7, 'text': envelope['text']})
        late = dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=mail.APPROVAL_TTL + 5)
        with self.assertRaises(ValueError):
            mail.approval_consume(self.root, envelope, now=late, **self.checks)
        with self.assertRaises(ValueError):
            mail.approval_consume(self.root, {**envelope, 'text': envelope['text'] + ' '}, **self.checks)
        changed = mail.approval_text('Yes, deploy the fictional widget release.', DATE, 'merge', 'widget#12', today=TODAY)
        with self.assertRaises(ValueError) as caught:  # well-formed body, words not in the dated journal
            mail.approval_consume(self.root, {**envelope, 'text': changed}, **self.checks)
        self.assertEqual(str(caught.exception), 'approval envelope refused')
        (self.root / 'operators/GRANTS.md').write_text(GRANT.replace('expires: never', 'expires: 2099-12-31'))
        with self.assertRaises(ValueError):
            mail.approval_consume(self.root, envelope, **self.checks)  # grant changed after publication

    def test_journal_heading_binding(self):
        journal = self.root / 'JOURNAL.md'
        self.assertTrue(gate.journal_has(journal, WORDS, DATE))
        self.assertFalse(gate.journal_has(journal, WORDS, '2026-01-06'))

    def test_cli_refusal_never_echoes_words(self):
        import io
        stderr = io.StringIO()
        with mock.patch.object(sys, 'stdin', io.TextIOWrapper(io.BytesIO(b'secret words'))), \
                mock.patch.object(sys, 'stderr', stderr):
            code = mail.main(['--root', str(self.root), 'send', 'alpha', '--holder-approval',
                              '--date', DATE, '--action', 'merge', '--target', 'widget#12'])
        self.assertEqual(code, 1)
        self.assertNotIn('secret words', stderr.getvalue())
        self.assertEqual(self.published(), [])


if __name__ == '__main__':
    unittest.main()
