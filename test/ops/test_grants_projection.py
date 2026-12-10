"""Projection invariants in disposable repositories; no native clients or live homes."""
import copy
import contextlib
import importlib.util
import io
import os
import re
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('projection_grants', ROOT / 'ops/lib/grants.py')
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)


class ProjectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='grant-projection-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / '.git').mkdir()
        self.user = self.root / 'user'
        self.user.mkdir()
        self.reg = {}
        for key in ('oracle', 'alpha', 'beta'):
            home = self.root / key
            (home / '.codex').mkdir(parents=True)
            (home / 'AGENTS.md').write_bytes(b'# Local\r\n\r\nForeign tail\r\n')
            (home / 'AGENTS.md').chmod(0o640)
            (home / '.codex/config.toml').write_text('model = "fixture"\n')
            self.reg[key] = (key.title(), str(home))
        self.src = g.parse_text((ROOT / 'test/ops/fixtures/GRANTS.example.md').read_text())
        self.base = {'text': 'Fictional complete baseline.\n', 'sha': g.sha('Fictional complete baseline.\n'), 'cli': 'fixture', 'warn': []}
        self.stack = []
        for obj, attr, val in ((g, 'CODEX_HOME', str(self.user)), (g, 'STATE', ''), (g, 'baseline', lambda src: self.base)):
            p = patch.object(obj, attr, val)
            p.start()
            self.addCleanup(p.stop)

    def home(self, key='alpha'):
        return Path(self.reg[key][1])

    def test_citations_preserve_every_applicable_clause_and_canonical_quotes(self):
        before = copy.deepcopy(self.src)
        text, ids = g.codex_grants_text(self.src, self.reg, 'alpha')
        self.assertEqual(self.src, before)
        self.assertIn('JOURNAL.md "2026-01-02 merges"', text)
        self.assertNotIn(self.src['grants'][0]['words'][0]['quote'], text)
        self.assertNotIn('Merging the release branch', text)
        self.assertIn('Merging the release branch', g.codex_grants_text(self.src, self.reg, 'beta')[0])
        self.assertIn('Repositories the operator does not own.', text)
        self.assertEqual(len(g.verify_codex_clauses(self.src, self.reg, 'alpha', text)), len(ids))
        with self.assertRaises(g.Fail):
            g.verify_codex_clauses(self.src, self.reg, 'alpha', text.replace('- Production deploys.', '- Unreviewed change.', 1))

    def test_source_word_change_invalidates_policy_even_when_citations_are_equal(self):
        original = (ROOT / 'test/ops/fixtures/GRANTS.example.md').read_text()
        changed = original.replace('and tell me after.', 'and tell me tomorrow.')
        other = g.parse_text(changed)
        old, _ = g.codex_policy(self.src, self.reg, 'alpha', self.base)
        new, _ = g.codex_policy(other, self.reg, 'alpha', self.base)
        self.assertNotEqual(g.sha(old), g.sha(new))
        self.assertNotIn('and tell me tomorrow.', new)

    def test_identical_citations_dedupe_once_per_grant_preserving_order(self):
        base_text = (ROOT / 'test/ops/fixtures/GRANTS.example.md').read_text()
        word_a = '2026-01-02 | JOURNAL.md "2026-01-02 merges"'
        word_b = '2026-01-05 | JOURNAL.md "2026-01-05 followup"'
        word_c = '2026-01-08 | JOURNAL.md "2026-01-08 release"'
        cit_a = '2026-01-02; JOURNAL.md "2026-01-02 merges"'
        cit_b = '2026-01-05; JOURNAL.md "2026-01-05 followup"'
        cit_c = '2026-01-08; JOURNAL.md "2026-01-08 release"'
        old_word = '- words: %s | Merge your own reviewed pull requests once checks are green, and tell me after.' % word_a
        new_words = '\n'.join([
            old_word,
            '- words: %s | Keep one reviewed pull request per merge.' % word_b,
            '- words: %s | Report each completed merge in your next note.' % word_a,
            '- words: %s | Release merges still wait for an explicit yes.' % word_c,
            '- words: %s | Never skip green checks before merging.' % word_a,
        ])
        text_fixture = base_text.replace(old_word, new_words, 1)
        old_claude = 'each at its reviewed head. Does NOT cover:'
        new_claude = (
            'each at its reviewed head ("Keep one reviewed pull request per merge."; '
            '"Report each completed merge in your next note."; '
            '"Release merges still wait for an explicit yes."; '
            '"Never skip green checks before merging."). Does NOT cover:'
        )
        text_fixture = text_fixture.replace(old_claude, new_claude, 1)
        # Add the same citation A to cheap-calls to prove dedupe is per grant, not global.
        old_cheap = '- words: 2026-01-03 | JOURNAL.md "2026-01-03 spend" | You can run paid calls under a dollar each without asking, as long as you report them.'
        text_fixture = text_fixture.replace(
            old_cheap,
            old_cheap + '\n- words: %s | Small fixture runs stay under a dollar too.' % word_a,
            1,
        ).replace(
            'reported in the next brief. Does NOT cover: one dollar',
            'reported in the next brief ("Small fixture runs stay under a dollar too."). Does NOT cover: one dollar',
            1,
        )
        src = g.validate(g.parse_text(text_fixture), self.reg)
        before = copy.deepcopy(src)
        rendered, _ = g.codex_grants_text(src, self.reg, 'alpha')
        block, _, _ = g.codex_agents_block(src, self.reg, 'alpha')
        policy, _ = g.codex_policy(src, self.reg, 'alpha', self.base)
        self.assertEqual(src, before)
        self.assertEqual(len(src['grants'][0]['words']), 5)

        chunks = re.split(r'^### Grant `([^`]+)`: [^\n]+\n', rendered, flags=re.M)
        by_grant = dict(zip(chunks[1::2], chunks[2::2]))
        def cited_lines(chunk):
            lines = chunk.splitlines()
            start = lines.index("The owner's words (cited):") + 1
            out = []
            for line in lines[start:]:
                if not line:
                    break
                out.append(line)
            return out

        want_merges = ['- (' + cit_a + ')', '- (' + cit_b + ')', '- (' + cit_c + ')']
        self.assertEqual(cited_lines(by_grant['own-merges']), want_merges)
        self.assertEqual(
            cited_lines(by_grant['cheap-calls']),
            ['- (2026-01-03; JOURNAL.md "2026-01-03 spend")', '- (' + cit_a + ')'],
        )
        self.assertEqual(block.count('- (' + cit_a + ')'), 2)
        self.assertEqual(policy.count('- (' + cit_a + ')'), 2)
        self.assertEqual(g.codex_expected_clauses(src, self.reg, 'alpha')[0]['citations'], [cit_a, cit_b, cit_c])

        # Verifier refuses reinserted duplicate or reordered citation lines.
        duplicated = rendered.replace('- (' + cit_a + ')\n', '- (' + cit_a + ')\n- (' + cit_a + ')\n', 1)
        with self.assertRaises(g.Fail):
            g.verify_codex_clauses(src, self.reg, 'alpha', duplicated)
        reordered = rendered.replace(
            '- (' + cit_b + ')\n- (' + cit_c + ')',
            '- (' + cit_c + ')\n- (' + cit_b + ')',
            1,
        )
        with self.assertRaises(g.Fail):
            g.verify_codex_clauses(src, self.reg, 'alpha', reordered)

    def test_citation_dedupe_byte_savings_and_sha_invalidation(self):
        base_text = (ROOT / 'test/ops/fixtures/GRANTS.example.md').read_text()
        word_a = '2026-01-02 | JOURNAL.md "2026-01-02 merges"'
        cit_a = '2026-01-02; JOURNAL.md "2026-01-02 merges"'
        old_word = '- words: %s | Merge your own reviewed pull requests once checks are green, and tell me after.' % word_a
        triple_words = '\n'.join([
            old_word,
            '- words: %s | Second quote from the same journal entry.' % word_a,
            '- words: %s | Third quote from the same journal entry.' % word_a,
        ])
        triple_text_src = base_text.replace(old_word, triple_words, 1).replace(
            'each at its reviewed head. Does NOT cover:',
            'each at its reviewed head ("Second quote from the same journal entry."; '
            '"Third quote from the same journal entry."). Does NOT cover:',
            1,
        )
        single_src = g.validate(g.parse_text(base_text), self.reg)
        triple_src = g.validate(g.parse_text(triple_text_src), self.reg)

        single_rendered, _ = g.codex_grants_text(single_src, self.reg, 'alpha')
        triple_rendered, _ = g.codex_grants_text(triple_src, self.reg, 'alpha')
        dup_line = '- (' + cit_a + ')\n'
        expected_saving = 2 * len(dup_line.encode('utf-8'))
        undeduplicated = triple_rendered.replace(dup_line, dup_line * 3, 1)

        self.assertEqual(triple_rendered.count('- (' + cit_a + ')'), 1)
        self.assertEqual(len(undeduplicated.encode('utf-8')) - len(triple_rendered.encode('utf-8')), expected_saving)
        self.assertEqual(len(triple_rendered.encode('utf-8')), len(single_rendered.encode('utf-8')))
        self.assertEqual(
            g.plan_codex_target(triple_src, self.reg, 'alpha')['grants_bytes'],
            len(single_rendered.encode('utf-8')),
        )
        self.assertEqual(
            g.build_report(triple_src, self.reg)['lanes']['alpha']['codex_grant_text_bytes'],
            len(single_rendered.encode('utf-8')),
        )
        with self.assertRaises(g.Fail):
            g.verify_codex_clauses(triple_src, self.reg, 'alpha', undeduplicated)

        # Source digest still invalidates rendered policy and AGENTS block when a deduplicated quote changes.
        single_policy, _ = g.codex_policy(single_src, self.reg, 'alpha', self.base)
        triple_policy, _ = g.codex_policy(triple_src, self.reg, 'alpha', self.base)
        single_block, _, _ = g.codex_agents_block(single_src, self.reg, 'alpha')
        triple_block, _, _ = g.codex_agents_block(triple_src, self.reg, 'alpha')
        self.assertNotEqual(g.sha(triple_policy), g.sha(single_policy))
        self.assertNotEqual(g.sha(triple_block), g.sha(single_block))

        edited_src = g.validate(
            g.parse_text(triple_text_src.replace('Third quote from the same journal entry.', 'Third quote revised for audit.')),
            self.reg,
        )
        edited_rendered, _ = g.codex_grants_text(edited_src, self.reg, 'alpha')
        edited_policy, _ = g.codex_policy(edited_src, self.reg, 'alpha', self.base)
        edited_block, _, _ = g.codex_agents_block(edited_src, self.reg, 'alpha')
        self.assertEqual(len(edited_rendered.encode('utf-8')), len(triple_rendered.encode('utf-8')))
        self.assertNotEqual(g.sha(edited_policy), g.sha(triple_policy))
        self.assertNotEqual(g.sha(edited_block), g.sha(triple_block))

    def test_factoring_preserves_each_actor_clause_order_and_reference_applicability(self):
        src = copy.deepcopy(self.src)
        repeated = 'Keep this exact synthetic restriction and its exceptions. ' * 12
        for grant in src['grants'][:2]:
            grant['sections'][-1]['bullets'].append(repeated.rstrip())
        for key in ('alpha', 'beta'):
            text, _ = g.codex_grants_text(src, self.reg, key)
            common = {m[0]: (m[1], m[2], m[3].split(', ')) for m in re.findall(
                r'### (C\d+)\n([^\n]+)\n- ([^\n]+)\nApplies only to grants: ([^\n]+)\.', text)}
            self.assertTrue(common)
            chunks = re.split(r'^### Grant `([^`]+)`: [^\n]+\n', text, flags=re.M)
            rendered = dict(zip(chunks[1::2], chunks[2::2]))
            for item in g.codex_expected_clauses(src, self.reg, key):
                body = rendered[item['id']].splitlines()
                for header, wanted in item['sections']:
                    start = body.index(header) + 1
                    actual = []
                    for line in body[start:]:
                        if not line:
                            break
                        if line.startswith('- Shared constraints above: '):
                            refs = line.removeprefix('- Shared constraints above: ').removesuffix('.').split(', ')
                            for ref in refs:
                                shared_header, bullet, applies = common[ref]
                                self.assertEqual(shared_header, header)
                                self.assertIn(item['id'], applies)
                                actual.append(bullet)
                        else:
                            self.assertTrue(line.startswith('- '))
                            actual.append(line[2:])
                    self.assertEqual(actual, wanted)
            with self.assertRaises(g.Fail):
                g.verify_codex_clauses(src, self.reg, key, text.replace('Applies only to grants:', 'Other grants:', 1))

    def test_grant_warning_does_not_replace_the_instruction_chain_limit(self):
        original = g.codex_grants_text
        for size in (14335, 14336, 14337):
            with self.subTest(size=size), patch.object(g, 'codex_grants_text', return_value=('é' * (size // 2) + 'x' * (size % 2), ['test'])):
                self.assertEqual(g.plan_codex_target(self.src, self.reg, 'alpha')['grants_bytes'], size)
        self.assertIs(g.codex_grants_text, original)

    def test_chain_limit_below_at_above_and_larger_client_cap_no_waiver(self):
        p = self.home() / '.codex/config.toml'
        p.write_text('project_doc_max_bytes = 65536\n')
        for size in (28671, 28672, 28673):
            with self.subTest(size=size):
                measured = g.instruction_chain_budget(str(self.home()), planned_agents='é' * (size // 2) + 'x' * (size % 2))
                self.assertEqual(measured['total_bytes'], size)
                self.assertEqual(measured['ok'], size <= 28672)
        (self.user / 'AGENTS.md').write_text('g' * 28000)
        with self.assertRaises(g.Fail):
            g.plan_codex_target(self.src, self.reg, 'alpha')

    def test_grant_warning_boundary_is_visible_but_not_a_hard_failure(self):
        for size in (14335, 14336, 14337):
            with self.subTest(size=size), patch.object(g, 'codex_grants_text', return_value=('x' * size, ['test'])):
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    self.assertEqual(g.render_codex(self.src, self.reg, 'alpha', dry=True), g.E_OK)
                self.assertEqual('codex: warning:' in output.getvalue(), size >= 14336)
                self.assertEqual((self.home() / '.codex/config.toml').read_text(), 'model = "fixture"\n')

    def test_counts_global_and_project_ancestors_without_parent_crawl(self):
        (self.user / 'AGENTS.md').write_text('global')
        (self.root / 'AGENTS.md').write_text('ancestor')
        m = g.instruction_chain_budget(str(self.home()), planned_agents='tail')
        self.assertEqual(m['total_bytes'], len('globalancestortail'))
        self.assertEqual(len(m['layers']), 3)
        self.assertEqual(m['git_root'], str(self.root))

    def test_render_preserves_foreign_bytes_mode_and_whole_baseline(self):
        old = (self.home() / 'AGENTS.md').read_bytes()
        g.render_codex(self.src, self.reg, 'alpha', readback=False)
        after = (self.home() / 'AGENTS.md').read_bytes()
        self.assertIn(b'Foreign tail\r\n', after)
        self.assertEqual((self.home() / 'AGENTS.md').stat().st_mode & 0o777, 0o640)
        _, block = g.split_managed((self.home() / '.codex/config.toml').read_text())
        self.assertTrue(g.block_policy(block).startswith(self.base['text']))
        self.assertIn(b'# Local\r\n', after)
        self.assertNotEqual(old, after)
        snapshot = after
        g.render_codex(self.src, self.reg, 'alpha', readback=False)
        self.assertEqual((self.home() / 'AGENTS.md').read_bytes(), snapshot)

    def test_codex_state_refuses_header_drift_and_rerender_repairs_it(self):
        g.render_codex(self.src, self.reg, 'alpha', readback=False)
        path = self.home() / '.codex/config.toml'
        original = path.read_text()
        agents = (self.home() / 'AGENTS.md').read_bytes()
        _, block = g.split_managed(original)
        policy = g.block_policy(block)
        header = block.split('\n')[1]
        mutations = {
            'stale source hash': header.replace(self.src['sha'], '0' * 64),
            'missing source hash': re.sub(r' source_sha256=\S+', '', header),
            'malformed source hash': re.sub(r'source_sha256=\S+', 'source_sha256=invalid', header),
            'wrong actor': header.replace('actor=alpha', 'actor=beta'),
            'stale policy hash': header.replace(g.sha(policy), '1' * 64),
            'stale baseline hash': header.replace(self.base['sha'], '2' * 64),
            'missing cli': re.sub(r' cli=\S+', '', header),
            'missing header': None,
        }
        self.assertTrue(g.codex_state(self.src, self.reg, 'alpha', resolve=False)['rendered'][0])
        for label, changed_header in mutations.items():
            with self.subTest(label=label):
                changed = original.replace(header + '\n', '' if changed_header is None else changed_header + '\n', 1)
                self.assertNotEqual(changed, original)
                path.write_text(changed)
                self.assertEqual(g.block_policy(g.split_managed(changed)[1]), policy)
                self.assertEqual((self.home() / 'AGENTS.md').read_bytes(), agents)
                with patch.object(g, 'app_server_read') as readback:
                    for resolve in (False, True):
                        state = g.codex_state(self.src, self.reg, 'alpha', resolve=resolve)
                        self.assertFalse(state['rendered'][0])
                        self.assertIn('stale header', state['rendered'][1])
                        self.assertEqual(state['resolved'][0], False if resolve else None)
                    readback.assert_not_called()
                g.render_codex(self.src, self.reg, 'alpha', readback=False)
                self.assertEqual(path.read_text(), original)
                self.assertEqual((self.home() / 'AGENTS.md').read_bytes(), agents)
                self.assertTrue(g.codex_state(self.src, self.reg, 'alpha', resolve=False)['rendered'][0])
        # A CLI-only difference (every Codex update) is not stale: same policy, baseline and source.
        path.write_text(original.replace(header + '\n', header.replace('cli=fixture', 'cli=other') + '\n', 1))
        self.assertTrue(g.codex_state(self.src, self.reg, 'alpha', resolve=False)['rendered'][0])
        path.write_text(original)

    def test_rerender_preserves_comment_and_table_after_managed_config_block(self):
        g.render_codex(self.src, self.reg, 'alpha', readback=False)
        path = self.home() / '.codex/config.toml'
        suffix = '\n# Owner comment after the block.\r\n[local_preferences]\r\nkeep = "exact"\r\n'
        original = path.read_bytes() + suffix.encode()
        path.write_bytes(original)
        path.chmod(0o640)
        outside_before = g.split_managed(original.decode())[0]
        changed = copy.deepcopy(self.src)
        changed['sha'] = 'b' * 64
        g.render_codex(changed, self.reg, 'alpha', readback=False)
        after = path.read_bytes()
        self.assertTrue(after.endswith(suffix.encode()))
        self.assertEqual(g.split_managed(after.decode())[0], outside_before)
        self.assertEqual(path.stat().st_mode & 0o777, 0o640)

    def test_agy_no_applicable_grants_does_not_remove_codex_instructions(self):
        g.render_codex(self.src, self.reg, 'alpha', readback=False)
        p = self.home() / 'AGENTS.md'
        before = p.read_bytes()
        other = copy.deepcopy(self.src)
        for grant in other['grants']:
            grant['agy'] = False
        self.assertNotIn('alpha', g.agy_targets(other, self.reg))
        g.render_agy(other, self.reg, 'alpha')
        self.assertEqual(p.read_bytes(), before)
        self.assertTrue(g.agy_state(other, self.reg, 'alpha')['rendered'][0])

    def test_agy_cleanup_removes_stale_continuation_and_preserves_codex_block(self):
        g.render_codex(self.src, self.reg, 'alpha', readback=False)
        agents = self.home() / 'AGENTS.md'
        before = agents.read_bytes()
        cont = self.home() / g.AGY_CONTINUED
        cont.parent.mkdir(parents=True)
        cont.write_text(g.AGY_FRONTMATTER + g.AGY_CONTINUED_BEGIN + '\n' +
                        g.AGY_CONTINUED_HEADING + '\nold instructions\n' + g.AGY_CONTINUED_END + '\n')
        self.assertTrue(g.is_managed_continued(cont.read_text()))
        other = copy.deepcopy(self.src)
        for grant in other['grants']:
            grant['agy'] = False
        g.render_agy(other, self.reg, 'alpha')
        self.assertEqual(agents.read_bytes(), before)
        self.assertFalse(cont.exists())
        self.assertTrue(g.agy_state(other, self.reg, 'alpha')['rendered'][0])

    def test_nested_batch_budgets_use_all_postimages_before_any_write(self):
        nested = self.home('beta') / 'child'
        self.home('alpha').rename(nested)
        self.reg['alpha'] = ('Alpha', str(nested))
        (self.user / 'AGENTS.md').write_text('g' * 8000)
        files = [self.home(k) / f for k in ('alpha', 'beta') for f in ('AGENTS.md', '.codex/config.toml')]
        before = {p: p.read_bytes() for p in files}
        with patch.object(g, 'codex_grants_text', return_value=('x' * 11000, ['test'])):
            for order in (['alpha', 'beta'], ['beta', 'alpha']):
                with self.subTest(order=order), self.assertRaisesRegex(g.Fail, 'composed instruction chain'):
                    g.render_codex_batch(self.src, self.reg, order, readback=False)
                self.assertEqual(before, {p: p.read_bytes() for p in files})

    def test_instruction_measurement_refuses_fifo_and_bounds_oversized_projection(self):
        agents = self.home() / 'AGENTS.md'
        agents.unlink()
        os.mkfifo(agents)
        with self.assertRaises(g.Fail):
            g.instruction_chain_budget(str(self.home()))
        report = g.conservative_projection_bytes(self.src, self.reg, 'alpha')
        self.assertFalse(report['measured'])
        agents.unlink()
        agents.write_bytes(b'x' * (g.CODEX_INSTRUCTIONS_MAX_BYTES + 1))
        self.assertFalse(g.conservative_projection_bytes(self.src, self.reg, 'alpha')['measured'])
        self.assertGreater(g.instruction_chain_budget(str(self.home()))['total_bytes'], g.CODEX_INSTRUCTIONS_MAX_BYTES)
        (self.user / 'AGENTS.md').unlink(missing_ok=True)
        os.mkfifo(self.user / 'AGENTS.md')
        with self.assertRaises(g.Fail):
            g.instruction_chain_budget(str(self.home()))

    def test_second_target_failure_preflights_without_first_write(self):
        files = [self.home(k) / f for k in ('alpha', 'beta') for f in ('AGENTS.md', '.codex/config.toml')]
        before = {p: p.read_bytes() for p in files}
        (self.home('beta') / 'AGENTS.override.md').write_text('override')
        with self.assertRaises(g.Fail):
            g.render_codex_batch(self.src, self.reg, ['alpha', 'beta'], readback=False)
        self.assertEqual(before, {p: p.read_bytes() for p in files})
        self.assertEqual(list(self.root.rglob('*.bak-*-grants')), [])

    def test_symlink_and_home_alias_refuse(self):
        target = self.home() / 'AGENTS.md'
        target.unlink()
        target.symlink_to(self.home('beta') / 'AGENTS.md')
        with self.assertRaises(g.Fail):
            g.plan_codex_target(self.src, self.reg, 'alpha')
        reg = dict(self.reg, beta=self.reg['alpha'])
        with self.assertRaises(g.Fail):
            g.check_codex_home_aliases(self.src, reg, ['alpha'])

    def test_readback_failure_keeps_agents_and_restores_config(self):
        a = self.home() / 'AGENTS.md'
        c = self.home() / '.codex/config.toml'
        old_a, old_c = a.read_bytes(), c.read_bytes()
        with patch.object(g, 'app_server_read', return_value={}), patch.object(g, 'resolve_verdict', return_value=(False, 'fixture mismatch')):
            with self.assertRaises(g.Fail):
                g.render_codex(self.src, self.reg, 'alpha')
        self.assertEqual(a.read_bytes(), old_a)
        self.assertEqual(c.read_bytes(), old_c)

    def test_dry_run_and_outdir_do_not_change_live_homes(self):
        a = self.home() / 'AGENTS.md'
        c = self.home() / '.codex/config.toml'
        before = (a.read_bytes(), c.read_bytes())
        g.render_codex_batch(self.src, self.reg, ['alpha'], dry=True)
        self.assertEqual(before, (a.read_bytes(), c.read_bytes()))
        g.render_codex_batch(self.src, self.reg, ['alpha'], out_dir=str(self.root / 'prepared'))
        self.assertEqual(before, (a.read_bytes(), c.read_bytes()))
        self.assertTrue((self.root / 'prepared/alpha/AGENTS.md').is_file())


if __name__ == '__main__':
    unittest.main()
