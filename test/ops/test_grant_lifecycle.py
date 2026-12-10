"""Canonical lifecycle and report tests; synthetic sources and disposable homes only."""
import contextlib
import copy
import importlib.util
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('projection_fixture', HERE / 'test_grants_projection.py')
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)
g = fixture.g


class LifecycleTests(unittest.TestCase):
    setUp = fixture.ProjectionTests.setUp
    home = fixture.ProjectionTests.home

    def typed(self):
        src = copy.deepcopy(self.src)
        src['grants'] = src['grants'][:2]
        for grant in src['grants']:
            grant.update(kind='general', expires='standing', why_new_id='Distinct general scope cannot fit the other category.')
            for section in grant['sections']:
                section['bullets'] = [b for b in section['bullets'] if not b.startswith('@include')]
        return src

    def test_general_and_generated_claude_preserve_quotes_and_clauses(self):
        src = self.typed()
        g.validate(src, self.reg)
        for grant in src['grants']:
            grant['claude'] = 'obsolete hand-maintained text must not select scope'
            text = g.claude_entry(grant, src)
            self.assertNotIn('obsolete hand-maintained', text)
            for words in grant['words']:
                self.assertIn(words['quote'], text)
                self.assertIn(words['date'], text)
                self.assertIn(words['prov'], text)
            for section in grant['sections']:
                for b in section['bullets']:
                    if not b.startswith('['):
                        self.assertIn(b, text)
        self.assertIn('(only actor keys beta)', g.claude_entry(src['grants'][0], src))

    def test_typed_grant_dedupes_codex_citations_while_keeping_all_claude_quotes(self):
        single = self.typed()
        g.validate(single, self.reg)
        triple = self.typed()
        first = triple['grants'][0]['words'][0]
        triple['grants'][0]['words'].extend([
            dict(first, quote='Second synthetic quote from the same citation.'),
            dict(first, quote='Third synthetic quote from the same citation.'),
        ])
        g.validate(triple, self.reg)

        claude = g.claude_entry(triple['grants'][0], triple)
        for words in triple['grants'][0]['words']:
            self.assertIn(words['quote'], claude)

        cit_line = '- (%s; %s)\n' % (first['date'], first['prov'])
        codex_single, _ = g.codex_grants_text(single, self.reg, 'alpha')
        codex_triple, _ = g.codex_grants_text(triple, self.reg, 'alpha')
        self.assertEqual(codex_triple.count(cit_line.rstrip('\n')), 1)
        self.assertEqual(len(codex_triple.encode('utf-8')), len(codex_single.encode('utf-8')))

        rep_single = g.build_report(single, self.reg, state_dir=str(self.root / 'no-state'))
        rep_triple = g.build_report(triple, self.reg, state_dir=str(self.root / 'no-state'))
        self.assertEqual(
            rep_triple['lanes']['alpha']['codex_grant_text_bytes'],
            rep_single['lanes']['alpha']['codex_grant_text_bytes'],
        )
        self.assertGreater(
            rep_triple['lanes']['alpha']['claude_grant_text_bytes'],
            rep_single['lanes']['alpha']['claude_grant_text_bytes'],
        )

    def test_one_off_expiry_uses_newest_words_and_fourteen_day_inclusive(self):
        src = self.typed()
        grant = src['grants'][0]
        grant['kind'] = 'one-off'
        grant['words'].append(dict(grant['words'][0], date='2026-01-04'))
        grant['expires'] = '2026-01-18'
        g.validate(src, self.reg)
        for bad in ('2026-01-19', '2026-01-03', '2026-02-30', 'standing', 'never', None):
            with self.subTest(expiry=bad):
                grant['expires'] = bad
                with self.assertRaises(g.Fail):
                    g.validate(src, self.reg)

    def test_expired_grant_drops_without_journal_write(self):
        src = self.typed()
        grant = src['grants'][0]
        grant.update(kind='one-off', expires='2026-01-10')
        self.assertNotIn(grant, g.live(src, today='2026-01-11'))
        lines = g.expired_journal_lines(src, today='2026-01-11')
        self.assertEqual(len(lines), 1)
        self.assertIn('own-merges', lines[0])
        self.assertFalse((self.root / 'JOURNAL.md').exists())

    def test_shared_exclusions_render_once_codex_inline_per_claude_entry(self):
        src = self.typed()
        src['shared_exclusions'] = g.parse_shared_exclusions('- No credential disclosure.\n- [only: beta] No beta publication.\n')
        src['shared_exclusions_raw'] = 'present'
        g.validate(src, self.reg)
        alpha = g.codex_grants_text(src, self.reg, 'alpha')[0]
        beta = g.codex_grants_text(src, self.reg, 'beta')[0]
        self.assertEqual(alpha.count('No credential disclosure.'), 1)
        self.assertNotIn('No beta publication.', alpha)
        self.assertEqual(beta.count('No beta publication.'), 1)
        for grant in src['grants']:
            text = g.claude_entry(grant, src)
            self.assertIn('No credential disclosure.', text)
            self.assertIn('(only actor keys beta) No beta publication.', text)
        src['shared_exclusions'][1]['only'] = ['missing']
        with self.assertRaises(g.Fail):
            g.validate(src, self.reg)

    def test_typed_include_refuses_legacy_retains_explicit_migration_gap(self):
        g.validate(self.src, self.reg)
        self.assertIn('legacy_include', g.grant_legacy_reasons(self.src['grants'][1]))
        src = self.typed()
        src['grants'][1]['sections'][-1]['bullets'].append('@include own-merges')
        with self.assertRaises(g.Fail):
            g.validate(src, self.reg)

    def test_unknown_baseline_requires_reason_before_any_render_write(self):
        src = self.typed()
        src['grants'][0]['why_new_id'] = None
        a = self.home() / 'AGENTS.md'
        before = a.read_bytes()
        with patch.object(g, 'load', return_value=(src, self.reg)), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(g.main(['render-codex', '--all']), g.E_FAIL)
        self.assertEqual(a.read_bytes(), before)
        self.assertFalse((self.root / 'state').exists())

    def test_report_read_only_counts_no_bodies_or_private_paths(self):
        src = self.typed()
        (self.home() / 'NOTES.md').write_text('<!-- CURRENT-STATE:BEGIN -->\ncurrent\n<!-- CURRENT-STATE:END -->\nHISTORY SECRET\n')
        state = str(self.root / 'absent-state')
        before = sorted(str(p.relative_to(self.root)) for p in self.root.rglob('*'))
        report = g.build_report(src, self.reg, state_dir=state)
        self.assertEqual(report['counts']['total_grants'], 2)
        self.assertFalse(report['baseline']['known'])
        self.assertIsNone(report['new_ids_since_last_report'])
        rendered = json.dumps(report)
        for forbidden in ('HISTORY SECRET', str(self.root), src['grants'][0]['words'][0]['quote']):
            self.assertNotIn(forbidden, rendered)
        self.assertEqual(before, sorted(str(p.relative_to(self.root)) for p in self.root.rglob('*')))
        lane = report['lanes']['alpha']
        self.assertTrue(lane['conservative_global_plus_project_bytes']['measured'])
        self.assertGreater(lane['surfaces']['current_state']['bytes'], 0)

    def test_record_uses_existing_log_and_detects_new_id(self):
        src = self.typed()
        state = str(self.root / 'state')
        g.record_report_snapshot(src, state_dir=state)
        baseline = g.last_report_baseline(state)
        self.assertTrue(baseline['known'])
        self.assertEqual(g.check_new_id_rationales(src, baseline), [])
        extra = copy.deepcopy(src['grants'][0])
        extra.update(id='extra', why_new_id=None)
        src['grants'].append(extra)
        self.assertEqual(len(g.check_new_id_rationales(src, baseline)), 1)
        self.assertEqual(g.build_report(src, self.reg, state_dir=state)['new_ids_since_last_report'], ['extra'])
        self.assertEqual({p.name for p in Path(state).iterdir()}, {'grants.log', 'grants.lock'})

    def test_required_acceptance_refuses_pending_native_proof(self):
        src = self.typed()
        state = {'rendered': (True, 'fixture'), 'resolved': (True, 'fixture'), 'sha': 'a' * 64}
        with patch.object(g, 'codex_state', return_value=state), patch.object(g, 'accepted', return_value=(False, 'pending')), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(g.cmd_check(['--side','codex','--actor','alpha','--require-accepted'], src, self.reg), g.E_FINDINGS)
        with patch.object(g, 'codex_state', return_value=state), patch.object(g, 'accepted', return_value=(True, 'recorded')), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(g.cmd_check(['--side','codex','--actor','alpha','--require-accepted'], src, self.reg), g.E_OK)

    def test_generated_backup_removed_after_checks_and_unknown_preimage_preserved(self):
        src = self.typed()
        g.render_codex(src, self.reg, 'alpha', readback=False)
        self.assertFalse(list(self.home().glob('.codex/*.bak-*-grants')))
        path = self.home() / '.codex/config.toml'
        before = path.read_bytes()
        backup = Path(str(path) + '.bak-current-grants')
        backup.write_text('unknown preimage')
        changed = copy.deepcopy(src)
        changed['sha'] = 'c' * 64
        with self.assertRaises(g.Fail):
            g.render_codex(changed, self.reg, 'alpha', readback=False)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(backup.read_text(), 'unknown preimage')

    def test_probe_compares_exact_output_and_records_only_observed_stage(self):
        src = self.typed()
        expected = g.expected_load_probe(src, self.reg, 'alpha')
        result = self.root / 'probe.json'
        result.write_text(json.dumps(expected))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(g.cmd_probe(['--actor','alpha','--result',str(result)], src, self.reg), g.E_OK)
        with patch.object(g, 'cmd_accept') as record, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(g.cmd_probe(['--actor','alpha','--result',str(result),'--record','--startup-kind','fresh-cli','--startup-id','fixture-process'], src, self.reg), g.E_OK)
            self.assertEqual(record.call_count, 1)
            note = json.loads(record.call_args.args[0][2])
            self.assertEqual(note['kind'], 'instruction-load')
            self.assertEqual(note['native_action_admission'], 'not measured')
        result.write_text(json.dumps(dict(expected, grant_ids=list(reversed(expected['grant_ids'])))))
        with patch.object(g, 'cmd_accept') as record:
            with self.assertRaises(g.Fail):
                g.cmd_probe(['--actor','alpha','--result',str(result),'--record'], src, self.reg)
            record.assert_not_called()
        result.write_text(json.dumps(expected))
        with self.assertRaises(g.Fail):
            g.cmd_probe(['--actor','alpha','--result',str(result),'--record','--startup-kind','continuation','--startup-id','fixture'], src, self.reg)

    def test_probe_prompt_does_not_supply_its_expected_answers(self):
        src = self.typed()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            g.cmd_probe(['--actor','alpha'], src, self.reg)
        prompt = json.loads(out.getvalue())['prompt']
        expected = g.expected_load_probe(src, self.reg, 'alpha')
        self.assertNotIn(expected['final_exclusion'], prompt)
        self.assertNotIn(expected['source_sha256'], prompt)

    def test_all_targets_includes_the_oracle_home(self):
        src = self.typed()
        self.assertIn('oracle', g.codex_targets(src, self.reg))
        g.render_codex_batch(src, self.reg, g.codex_targets(src, self.reg), readback=False)
        self.assertIn('client=codex actor=oracle', (self.home('oracle')/'AGENTS.md').read_text())

    def test_shipped_template_is_valid_and_has_no_active_grants(self):
        template = (fixture.ROOT/'ops/templates/oracle/GRANTS.md').read_text()
        src = g.validate(g.parse_text(template), self.reg)
        self.assertEqual(src['grants'], [])

    def test_verified_roles_keep_explicit_bridge_out_of_operator_expansion_and_all(self):
        rows={k:{'name':v[0],'home':v[1],'role':'oracle' if k=='oracle' else 'operator'} for k,v in self.reg.items()}
        bridge=self.root/'bridge'
        bridge.mkdir()
        rows['bridge-codex']={'name':'Bridge','home':str(bridge),'role':'bridge'}
        rows['standby']={'name':'Standby','home':str(self.root/'standby'),'role':'standby-oracle'}
        reg=g.registry_from_lanes(rows)
        self.assertNotIn('standby',reg)
        self.assertEqual(g.expand(['operators'],reg),['alpha','beta'])
        self.assertEqual(g.expand(['lanes'],reg),['alpha','beta'])
        self.assertEqual(g.expand(['bridge-codex'],reg),['bridge-codex'])
        src=self.typed()
        extra=copy.deepcopy(src['grants'][0])
        extra.update(id='bridge-only',actors=['bridge-codex'])
        for section in extra['sections']:
            section['bullets']=[b for b in section['bullets'] if not b.startswith('[only:')]
        src['grants'].append(extra)
        g.validate(src,reg)
        self.assertIn('oracle',g.codex_targets(src,reg))
        self.assertNotIn('bridge-codex',g.codex_targets(src,reg))
        self.assertEqual([x['id'] for x in g.codex_grants(src,reg,'bridge-codex')],['bridge-only'])

    def test_legacy_standing_import_is_explicit_and_preserves_finite_expiry(self):
        text=(fixture.ROOT/'test/ops/fixtures/GRANTS.example.md').read_text().replace('- expires: never\n','')
        with self.assertRaises(g.Fail):
            g.validate(g.parse_text(text),self.reg)
        src=g.validate(g.parse_text(text,source_format='legacy-standing'),self.reg)
        self.assertEqual(src['grants'][0]['expires'],'standing')
        self.assertIn('legacy_implicit_standing',g.grant_legacy_reasons(src['grants'][0]))
        self.assertEqual(src['grants'][1]['expires'],'2099-12-31')
        self.assertIsNone(src['grants'][0]['kind'])
        typed=text.replace('- title: Own Reviewed Merges','- kind: one-off\n- title: Own Reviewed Merges',1)
        with self.assertRaises(g.Fail):
            g.validate(g.parse_text(typed,source_format='legacy-standing'),self.reg)

    def test_provider_references_use_one_configured_source_and_change_digest(self):
        p=self.root/'providers.md'
        p.write_text('<!-- providers:begin -->\nFictional Pool One\n<!-- providers:end -->\n<!-- data-limits:begin -->\nFictional data limit.\n<!-- data-limits:end -->\n')
        text='Providers: {providers}; limits: {data_limits}'
        first=g.expand_provider_references(text,str(p))
        self.assertEqual(first,'Providers: Fictional Pool One; limits: Fictional data limit.')
        p.write_text(p.read_text().replace('Fictional Pool One','~~~text\nFictional Pool One\n~~~'))
        self.assertEqual(g.expand_provider_references(text,str(p)),first)
        p.write_text(p.read_text().replace('Pool One','Pool Two'))
        self.assertNotEqual(g.sha(first),g.sha(g.expand_provider_references(text,str(p))))
        with self.assertRaises(g.Fail):
            g.expand_provider_references(text,'')
        p.write_text(p.read_text()+'<!-- providers:begin -->\nDuplicate\n<!-- providers:end -->\n')
        with self.assertRaises(g.Fail):
            g.expand_provider_references(text,str(p))

    def test_five_column_baseline_metadata_remains_readable(self):
        text=(fixture.ROOT/'test/ops/fixtures/GRANTS.example.md').read_text()
        digest=next(iter(self.src['baselines']))
        text=text.replace('| '+digest+' |','| '+'a'*64+' | '+digest+' |',1)
        parsed=g.parse_text(text)
        self.assertEqual(parsed['baselines'][digest]['cli_sha'],'a'*64)

    def test_parser_handles_new_fields_and_shared_section(self):
        text = (fixture.ROOT / 'test/ops/fixtures/GRANTS.example.md').read_text()
        text = text.replace('## Grants\n', '## Shared exclusions\n\n<!-- exclusions:begin -->\n- One shared limit.\n<!-- exclusions:end -->\n\n## Grants\n')
        text = text.replace('- title: Own Reviewed Merges', '- kind: general\n- why-new-id: Separate scope.\n- title: Own Reviewed Merges').replace('- expires: never', '- expires: standing', 1)
        src = g.parse_text(text)
        g.validate(src, self.reg)
        self.assertEqual(src['grants'][0]['kind'], 'general')
        self.assertEqual(g.shared_exclusions_for(src, 'alpha'), ['One shared limit.'])


if __name__ == '__main__':
    unittest.main()
