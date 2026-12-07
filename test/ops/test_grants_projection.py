"""Projection invariants in disposable repositories; no native clients or live homes."""
import copy
import importlib.util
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

    def test_grant_limit_below_at_above_uses_utf8(self):
        original = g.codex_grants_text
        for size in (8191, 8192, 8193):
            with self.subTest(size=size), patch.object(g, 'codex_grants_text', return_value=('é' * (size // 2) + 'x' * (size % 2), ['test'])):
                if size > 8192:
                    with self.assertRaises(g.Fail):
                        g.plan_codex_target(self.src, self.reg, 'alpha')
                else:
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
