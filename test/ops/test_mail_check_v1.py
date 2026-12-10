#!/usr/bin/python3
"""Permanent mail-check behavior tests: invented local notes, clock and notify callback."""
import datetime as dt
import importlib.util
import json
import os
os.environ['TRANSMOGRIFY_MAIL_TEST'] = '1'
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[2]/'ops/lib'
sys.path.insert(0, str(SRC))  # mail_check imports its sibling mail_config seam
spec =importlib.util.spec_from_file_location('mail_check', SRC / 'mail_check.py')
M = importlib.util.module_from_spec(spec)
spec.loader.exec_module(M)
UTC = dt.timezone.utc
NOW = dt.datetime(2020, 12, 2, 17, 0, tzinfo=UTC)


class MailCheck(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mail-check-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'scenario/control'
        for d in ('inbox/state', 'inbox/logs', 'inbox/oracle', 'inbox/alpha'):
            (self.root / d).mkdir(parents=True)
        self.pushes = []

    def note(self, age=901, name='20261202T000000Z-test-topic-abc.md', lane='alpha', now=NOW):
        p = self.root / 'inbox' / lane / name
        p.parent.mkdir(exist_ok=True)
        p.write_text('PRIVATE_NOTE_BODY_NEVER_USED_BY_CHECK\n')
        stamp = now.timestamp() - age
        os.utime(p, (stamp, stamp))
        return p

    def run_check(self, lane='alpha', now=NOW, rc=0):
        def push(message):
            self.pushes.append(message)
            return rc
        return M.check(self.root, now=now, push=push, lane=lane)

    def open_episode(self, lane='alpha', now=NOW):
        """Open an overdue episode 10 minutes before `now`; verify no premature push."""
        before = len(self.pushes)
        self.run_check(lane=lane, now=now - dt.timedelta(seconds=M.EPISODE_PUSH_SECONDS))
        self.assertEqual(len(self.pushes), before)

    def state(self, lane='alpha'):
        return json.loads((self.root / 'inbox/state' / (lane + '.check.json')).read_text())

    def hold(self, review, *, name='hold-alpha.json', exceptions=None):
        p = self.root / 'inbox/state' / name
        data = {'owner': 'test-owner', 'reason': 'test review hold', 'review_at': M.iso(review)}
        if exceptions is not None:
            data['except'] = exceptions
        p.write_text(json.dumps(data))
        return p

    def test_fifteen_minute_deadline_and_single_oracle_note(self):
        p = self.note(899)
        self.assertEqual(self.run_check()['lanes'][0]['alarm'], 'clear')
        os.utime(p, (NOW.timestamp()-900, NOW.timestamp()-900))
        a = self.run_check()['lanes'][0]
        self.assertEqual(a['overdue'], 1)
        self.run_check()
        self.note(1000, name='second.md')
        self.run_check()
        self.assertEqual(len(list((self.root/'inbox/oracle').glob('*.md'))), 1)
        self.assertEqual(self.pushes, [])

    def test_thirty_one_minute_note_works_without_dispatcher_helpers_ledger_or_history(self):
        self.note(1860)
        (self.root/'inbox/logs/supervise-pause').touch()
        self.open_episode()
        self.assertTrue(self.run_check()['ok'])
        self.assertEqual(len(self.pushes), 1)
        self.assertEqual(self.state()['push_status'], 'accepted')
        self.run_check()
        self.assertEqual(len(self.pushes), 1)
        self.assertTrue(all(len(r.split('\t'))==5 for r in (self.root/'inbox/mail-ledger.tsv').read_text().splitlines()))

    def test_read_clears_and_new_episode_can_alert(self):
        p = self.note(1860)
        self.open_episode()
        self.run_check()
        self.assertEqual(len(self.pushes), 1)
        sent = self.root/'inbox/sent/alpha'
        sent.mkdir(parents=True)
        p.rename(sent/p.name)
        a = self.run_check(now=NOW+dt.timedelta(minutes=1))['lanes'][0]
        self.assertEqual((a['alarm'], a['push']), ('clear', 'resolved'))
        self.assertFalse((self.root/'inbox/state/alpha.check.json').exists())
        self.assertEqual(len(self.pushes), 2)
        self.assertIn('Resolved', self.pushes[1])
        self.note(1860, name='new.md', now=NOW+dt.timedelta(minutes=2))
        self.run_check(now=NOW+dt.timedelta(minutes=2))
        self.assertEqual(len(self.pushes), 2)
        self.run_check(now=NOW+dt.timedelta(minutes=12))
        self.assertEqual(len(self.pushes), 3)

    def test_oracle_own_note_pushes_at_fifteen_without_recursive_note(self):
        self.note(900, lane='oracle')
        self.run_check(lane='oracle')
        self.assertEqual(self.pushes, [])
        self.run_check(lane='oracle', now=NOW+dt.timedelta(minutes=10))
        self.assertEqual(len(self.pushes), 1)
        self.assertEqual(len(list((self.root/'inbox/oracle').glob('*.md'))), 1)

    def test_night_boundaries_and_exact_urgency_suffixes(self):
        for hour, minute, expected in [(22,59,1),(23,0,0),(6,59,0),(7,0,1)]:
            for suffix, is_urgent in [('',False),('--steer',True),('--inline',True),('--approve',True),('--steer--inline',True),('--steer-not-terminal',False)]:
                with self.subTest(hour=hour, minute=minute, suffix=suffix):
                    with tempfile.TemporaryDirectory() as t:
                        root = Path(t)
                        (root/'inbox/alpha').mkdir(parents=True)
                        (root/'inbox/oracle').mkdir()
                        now = dt.datetime(2020,12,2,hour,minute,tzinfo=M.ET)
                        p = root/'inbox/alpha'/('note'+suffix+'.md')
                        p.write_text('private')
                        os.utime(p,(now.timestamp()-1860,now.timestamp()-1860))
                        pushes=[]
                        M.check(root,now=now-dt.timedelta(minutes=10),push=lambda m:pushes.append(m) or 0,lane='alpha')
                        self.assertEqual(pushes,[])
                        M.check(root,now=now,push=lambda m:pushes.append(m) or 0,lane='alpha')
                        self.assertEqual(len(pushes),1 if expected or is_urgent else 0)

    def test_night_deferred_routine_push_occurs_once_at_seven(self):
        night=dt.datetime(2020,12,2,6,50,tzinfo=M.ET)
        self.note(1860,now=night)
        self.run_check(now=night)
        self.run_check(now=dt.datetime(2020,12,2,6,59,tzinfo=M.ET))
        self.assertEqual(self.pushes,[])
        self.run_check(now=dt.datetime(2020,12,2,7,0,tzinfo=M.ET))
        self.assertEqual(len(self.pushes),1)

    def test_valid_hold_remains_held_and_except_is_explicit(self):
        p=self.note(1860)
        h=self.hold(NOW+dt.timedelta(hours=1))
        before=h.read_bytes()
        a=self.run_check()['lanes'][0]
        self.assertEqual((a['held'],a['overdue'],a['alarm']),(1,0,'clear'))
        self.hold(NOW+dt.timedelta(hours=1),exceptions=[p.name])
        self.assertEqual(self.run_check()['lanes'][0]['overdue'],1)
        self.assertNotEqual(h.read_bytes(),before) # changed only by this explicit test setup

    def test_existing_long_hold_sixty_days_out_scans_valid_without_alert(self):
        self.note(1860)
        # Pre-existing hold 60 days out with no long_reason stays valid in mail_check.
        self.hold(NOW+dt.timedelta(days=60))
        a=self.run_check()['lanes'][0]
        self.assertEqual((a['held'],a['overdue'],a['hold_review'],a['hold_metadata'],a['alarm']),(1,0,0,0,'clear'))
        self.assertEqual(self.pushes,[])
        self.assertEqual(list((self.root/'inbox/oracle').glob('*.md')),[])
        # A long hold with long_reason also scans valid and never emits its text.
        p=self.root/'inbox/state/hold-alpha.json'
        data=json.loads(p.read_text());data['long_reason']='PRIVATE_LONG_REASON';p.write_text(json.dumps(data))
        b=self.run_check()['lanes'][0]
        self.assertEqual((b['held'],b['overdue'],b['hold_review'],b['hold_metadata'],b['alarm']),(1,0,0,0,'clear'))
        self.assertNotIn('PRIVATE_LONG_REASON',json.dumps(b))

    def test_expired_hold_alerts_without_lifting_or_opening_note(self):
        self.note(1860)
        h=self.hold(NOW-dt.timedelta(hours=1));before=h.read_bytes()
        a=self.run_check()['lanes'][0]
        self.assertEqual((a['held'],a['overdue'],a['hold_review']),(1,0,1))
        self.assertEqual(h.read_bytes(),before)
        self.assertEqual(self.pushes,[])  # a due hold review never pages the owner's phone
        self.assertEqual(len(list((self.root/'inbox/oracle').glob('*.md'))),1)

    def hold_owned(self, owner, review, name):
        p=self.root/'inbox/state'/name
        p.write_text(json.dumps({'owner':owner,'reason':'test review hold','review_at':M.iso(review)}))
        return p

    def test_due_hold_review_notes_owner_and_oracle_once_without_push(self):
        p=self.note(1860)
        self.hold_owned('alpha',NOW-dt.timedelta(hours=1),'note-hold-alpha--'+p.name+'.json')
        for minutes in (0,10,20):
            self.run_check(now=NOW+dt.timedelta(minutes=minutes))
        owner=[n for n in (self.root/'inbox/alpha').glob('*.md') if '-mail-hold-review-alpha-' in n.name]
        self.assertEqual(len(owner),1)
        self.assertIn('passed its review time',owner[0].read_text())
        self.assertEqual(len(list((self.root/'inbox/oracle').glob('*.md'))),1)
        self.assertEqual(self.state()['owners_notified'],['alpha'])
        self.assertEqual(self.pushes,[])

    def owner_note_seen_before_state_saved(self, where, steered=False):
        p=self.note(1860)
        self.hold_owned('alpha',NOW-dt.timedelta(hours=1),'note-hold-alpha--'+p.name+'.json')
        self.run_check()
        owner=next(n for n in (self.root/'inbox/alpha').glob('*.md') if '-mail-hold-review-' in n.name)
        # Crash between publication and custody; the owner may steer and/or fetch the note first.
        path=self.root/'inbox/state/alpha.check.json';s=self.state();s['owners_notified']=[];path.write_text(json.dumps(s))
        stem=owner.name[:-3];final=stem+('--steer.md' if steered else '.md')
        bucket=M.hashlib.sha256(stem.encode()).hexdigest()[:2]
        folder={'unread':self.root/'inbox/alpha','flat':self.root/'inbox/sent/alpha',
                'retained':self.root/'inbox/sent/alpha/.receipts-v1'/bucket}[where]
        folder.mkdir(parents=True,exist_ok=True);owner.rename(folder/final)
        result=self.run_check(now=NOW+dt.timedelta(minutes=10))
        self.assertTrue(result['ok'])
        expected=[final] if where=='unread' else []
        self.assertEqual(sorted(n.name for n in (self.root/'inbox/alpha').glob('*.md') if '-mail-hold-review-' in n.name),expected)
        self.assertEqual(self.state()['owners_notified'],['alpha'])
        self.assertEqual(self.pushes,[])

    def test_owner_note_archived_flat_before_custody_is_not_republished(self):
        self.owner_note_seen_before_state_saved('flat')

    def test_owner_note_archived_retained_before_custody_is_not_republished(self):
        self.owner_note_seen_before_state_saved('retained')

    def test_steered_owner_note_unread_or_archived_is_not_republished(self):
        for where in ('unread','flat','retained'):
            with self.subTest(where=where):
                self.tearDown_scenario()
                self.owner_note_seen_before_state_saved(where,steered=True)

    def tearDown_scenario(self):
        shutil.rmtree(self.root);self.pushes=[]
        for d in ('inbox/state','inbox/logs','inbox/oracle','inbox/alpha'):
            (self.root/d).mkdir(parents=True)

    def test_publish_once_rejects_invalid_lane_or_name_before_touching_disk(self):
        for lane,name in (('state','x.md'),('../x','x.md'),('alpha','../x.md'),('alpha','x.txt')):
            with self.subTest(lane=lane,name=name), self.assertRaises(ValueError):
                M.publish_once(self.root,lane,name,'text')
        self.assertFalse((self.root/'x').exists())
        self.assertEqual(list((self.root/'inbox/alpha').iterdir()),[])

    def test_note_suffixes_match_mail_cli(self):
        import mail_cli
        self.assertEqual(set(M.NOTE_SUFFIXES),set(mail_cli.MODES)|set(mail_cli.LEGACY_SUFFIXES))

    def test_unread_owner_note_is_an_ordinary_unread_deadline(self):
        p=self.note(1860)
        self.hold_owned('alpha',NOW-dt.timedelta(hours=1),'note-hold-alpha--'+p.name+'.json')
        self.run_check()
        owner=next(n for n in (self.root/'inbox/alpha').glob('*.md') if '-mail-hold-review-' in n.name)
        stamp=NOW.timestamp()
        os.utime(owner,(stamp,stamp))
        self.run_check(now=NOW+dt.timedelta(minutes=29))
        self.assertEqual(self.pushes,[])
        self.run_check(now=NOW+dt.timedelta(minutes=31))
        self.assertEqual(len(self.pushes),1)  # the owner ignored the note: unread deadline

    def test_oracle_owned_or_unknown_owner_gets_only_the_oracle_note(self):
        p=self.note(1860)
        self.hold_owned('oracle',NOW-dt.timedelta(hours=1),'note-hold-alpha--'+p.name+'.json')
        self.hold_owned('no-such-lane',NOW-dt.timedelta(hours=1),'hold-alpha.json')
        self.run_check()
        self.assertEqual([n for n in (self.root/'inbox/alpha').glob('*.md') if '-mail-hold-review-' in n.name],[])
        self.assertFalse((self.root/'inbox/no-such-lane').exists())
        self.assertEqual(len(list((self.root/'inbox/oracle').glob('*.md'))),1)
        self.assertEqual(self.pushes,[])

    def test_owner_note_rules_case_lane_hold_staggered_and_oracle_lane(self):
        (self.root/'inbox/beta').mkdir();(self.root/'inbox/gamma').mkdir()
        p=self.note(1860)
        self.hold_owned('Oracle',NOW-dt.timedelta(hours=1),'note-hold-alpha--'+p.name+'.json')
        self.hold_owned('State',NOW-dt.timedelta(hours=1),'note-hold-alpha--x.md.json')
        self.hold_owned('beta',NOW-dt.timedelta(hours=1),'note-hold-alpha--y.md.json')
        self.hold_owned('gamma',NOW+dt.timedelta(minutes=10),'note-hold-alpha--z.md.json')
        self.hold_owned('gamma',NOW+dt.timedelta(hours=9),'hold-gamma.json')
        self.run_check()
        self.assertEqual(len(list((self.root/'inbox/beta').glob('*.md'))),1)
        self.assertEqual(list((self.root/'inbox/state').glob('*.md')),[])
        self.assertEqual(len(list((self.root/'inbox/oracle').glob('*.md'))),1)
        (self.root/'inbox/state/hold-gamma.json').unlink()
        self.run_check(now=NOW+dt.timedelta(minutes=11))  # gamma due later in the same episode
        self.assertEqual(len(list((self.root/'inbox/gamma').glob('*.md'))),1)
        self.run_check(now=NOW+dt.timedelta(minutes=12))
        self.assertEqual(len(list((self.root/'inbox/beta').glob('*.md'))),1)
        self.assertEqual(self.state()['owners_notified'],['beta','gamma'])
        self.assertEqual(self.pushes,[])

    def test_lane_wide_self_owned_hold_gets_no_trapped_owner_note(self):
        self.note(1860)
        self.hold_owned('alpha',NOW-dt.timedelta(hours=1),'hold-alpha.json')
        self.run_check()
        self.assertEqual([n for n in (self.root/'inbox/alpha').glob('*.md') if '-mail-hold-review-' in n.name],[])
        self.assertEqual(len(list((self.root/'inbox/oracle').glob('*.md'))),1)

    def test_oracle_lane_hold_owned_by_oracle_still_notes_oracle(self):
        p=self.note(1860,lane='oracle')
        self.hold_owned('oracle',NOW-dt.timedelta(hours=1),'note-hold-oracle--'+p.name+'.json')
        self.run_check(lane='oracle')
        self.assertEqual(len([n for n in (self.root/'inbox/oracle').glob('*.md') if '-mail-hold-review-oracle-' in n.name]),1)

    def test_held_urgent_note_with_due_review_does_not_page(self):
        p=self.note(1860,name='20261202T000000Z-test-topic-abc--steer.md')
        self.hold_owned('test-owner',NOW-dt.timedelta(hours=1),'note-hold-alpha--'+p.name+'.json')
        a=self.run_check()['lanes'][0]
        self.assertEqual((a['held'],a['hold_review'],a['urgent']),(1,1,True))
        self.assertEqual(self.pushes,[])

    def test_invalid_hold_metadata_still_pages_as_a_fault(self):
        self.note(1860,name='20261202T000000Z-test-topic-abc--steer.md')
        (self.root/'inbox/logs/hold-alpha').write_text('no owner or review')
        self.run_check()
        self.run_check(now=NOW+dt.timedelta(minutes=31))
        self.assertEqual(len(self.pushes),1)

    def test_unknown_hold_fails_held_and_alerts_metadata_without_payload(self):
        self.note(1860)
        p=self.root/'inbox/logs/hold-alpha';p.write_text('PRIVATE_HOLD_TEXT no review')
        before=p.read_bytes();a=self.run_check()
        self.assertEqual(a['lanes'][0]['held'],1)
        self.assertEqual(a['lanes'][0]['hold_metadata'],1)
        self.assertNotIn('PRIVATE',json.dumps(a))
        self.assertEqual(p.read_bytes(),before)

    def test_unrecognized_private_text_hold_stays_held_and_needs_review(self):
        self.note(1860)
        p=self.root/'inbox/logs/hold-alpha'
        p.write_text('Owner: test\nReview: '+M.iso(NOW+dt.timedelta(hours=1))+'\n')
        a=self.run_check()['lanes'][0]
        self.assertEqual((a['held'],a['hold_metadata'],a['alarm']),(1,1,'open'))

    def test_note_hold_and_lane_hold_both_apply(self):
        p=self.note(1860)
        self.hold(NOW+dt.timedelta(hours=1),exceptions=[p.name])
        h=self.hold(NOW+dt.timedelta(hours=1),name='note-hold-alpha--'+p.name+'.json')
        before=h.read_bytes()
        self.assertEqual(self.run_check()['lanes'][0]['held'],1)
        self.assertEqual(h.read_bytes(),before)

    def test_unknown_push_retries_after_five_minutes_until_accepted(self):
        self.note(1860)
        self.open_episode()
        self.assertFalse(self.run_check(rc=3)['ok'])
        self.assertEqual(self.state()['push_status'],'unknown')
        self.run_check(now=NOW+dt.timedelta(seconds=299))
        self.assertEqual(len(self.pushes),1)
        self.run_check(now=NOW+dt.timedelta(seconds=300))
        self.assertEqual(len(self.pushes),2)
        self.assertEqual(self.state()['push_status'],'accepted')
        self.run_check(now=NOW+dt.timedelta(minutes=10))
        self.assertEqual(len(self.pushes),2)

    def test_legacy_interrupted_attempt_waits_five_minutes(self):
        self.note(901,now=NOW-dt.timedelta(minutes=10));self.open_episode()
        p=self.root/'inbox/state/alpha.check.json';s=self.state();s['push_status']='attempting';p.write_text(json.dumps(s))
        self.note(1860,name='second.md')
        self.assertFalse(self.run_check()['ok'])
        self.assertEqual(self.state()['push_status'],'unknown')
        self.assertEqual(self.pushes,[])
        self.run_check(now=NOW+dt.timedelta(seconds=299))
        self.assertEqual(self.pushes,[])
        self.run_check(now=NOW+dt.timedelta(seconds=300))
        self.assertEqual(len(self.pushes),1)

    def test_explicit_failed_push_retries_every_five_minutes_until_accepted(self):
        self.note(1860)
        self.open_episode()
        for i in range(5):
            self.assertFalse(self.run_check(rc=2,now=NOW+dt.timedelta(minutes=5*i))['ok'])
        self.assertEqual(len(self.pushes),5)
        self.assertEqual(self.state()['push_status'],'failed')
        self.assertTrue(self.run_check(now=NOW+dt.timedelta(minutes=25))['ok'])
        self.assertEqual(len(self.pushes),6)
        self.run_check(now=NOW+dt.timedelta(minutes=30))
        self.assertEqual(len(self.pushes),6)

    def test_publication_failure_is_visible_and_not_cleared(self):
        self.note(901)
        with patch.object(M,'publish_note',side_effect=PermissionError()):
            a=self.run_check()
        self.assertFalse(a['ok']);self.assertFalse(self.state()['oracle_notified'])
        self.assertTrue(self.state()['active'])
        self.assertTrue(self.run_check()['ok'])
        self.assertEqual(len(list((self.root/'inbox/oracle').glob('*.md'))),1)

    def test_corrupt_state_is_preserved_bad_and_lane_gets_fresh_episode(self):
        self.note(1860)
        p=self.root/'inbox/state/alpha.check.json';p.write_text('{broken')
        a=self.run_check()
        self.assertFalse(a['ok'])
        bad=list((self.root/'inbox/state').glob('alpha.check.json.bad-*'))
        self.assertEqual(len(bad),1);self.assertEqual(bad[0].read_text(),'{broken')
        self.assertTrue(self.state()['active']);self.assertEqual(len(self.pushes),0)
        self.assertTrue(a['lanes'][0]['state_recovered'])
        self.assertEqual(a['lanes'][0]['push_deferred'],'recent-state-recovery')

    def test_no_replace_publisher(self):
        name='note--steer.md'
        M.publish_note(self.root,'alpha','first',note_id=name)
        with self.assertRaises(FileExistsError):M.publish_note(self.root,'alpha','second',note_id=name)
        self.assertEqual((self.root/'inbox/alpha'/name).read_text(),'first')

    def test_unfiltered_multiple_lanes_not_shadowed_by_state_and_holds(self):
        self.note(1860,lane='alpha')
        self.note(1860,lane='beta')
        self.run_check(lane='beta') # existing state must not restrict the next whole scan
        self.hold(NOW+dt.timedelta(hours=1),name='hold-gamma.json')
        a=self.run_check(lane=None)
        rows={r['lane']:r for r in a['lanes']}
        self.assertIn('alpha',rows)
        self.assertIn('beta',rows)
        self.assertIn('gamma',rows)
        self.assertEqual(rows['alpha']['overdue'],1)
        self.assertEqual(rows['beta']['overdue'],1)
        self.assertTrue((self.root/'inbox/state/alpha.check.json').exists())

    def test_requested_lane_not_overwritten_by_existing_state_or_holds(self):
        self.note(1860,lane='alpha')
        self.note(1860,lane='beta')
        self.run_check(lane='beta')
        self.hold(NOW+dt.timedelta(hours=1),name='hold-zeta.json')
        a=self.run_check(lane='alpha')
        self.assertEqual([r['lane'] for r in a['lanes']],['alpha'])
        self.assertEqual(a['lanes'][0]['overdue'],1)

    def test_long_existing_and_noncanonical_note_basenames_are_counted(self):
        self.note(1860,name='20261202T000000Z-'+('a'*220)+'.md')
        self.note(1860,name='legacy note with spaces.md')
        self.open_episode()
        a=self.run_check()['lanes'][0]
        self.assertEqual(a['unread'],2)
        self.assertEqual(a['overdue'],2)
        self.assertEqual(len(self.pushes),1)

    def test_unreadable_note_surfaces_scan_error_instead_of_disappearing(self):
        self.note(1860)
        regular=M.regular
        def denied(p):
            if p.parent==self.root/'inbox/alpha':raise PermissionError()
            return regular(p)
        with patch.object(M,'regular',side_effect=denied):a=self.run_check()
        self.assertEqual(a['lanes'][0]['scan_errors'],1)
        self.assertEqual(a['lanes'][0]['alarm'],'open')

    def test_corrupt_state_diagnostic_and_deadline_are_each_published_once(self):
        self.note(1860)
        p=self.root/'inbox/state/alpha.check.json';p.write_text('{broken')
        self.run_check();self.run_check()
        notes=list((self.root/'inbox/oracle').glob('*.md'))
        self.assertEqual(len(notes),2)
        self.assertEqual(sum('metadata unavailable' in p.read_text() for p in notes),1)
        self.assertEqual(len(self.pushes),0)

    def test_actual_json_read_remains_bounded_after_stat_growth(self):
        p=self.root/'inbox/state/growth.json';p.write_text('{'+' '*100000+'}')
        class Small:
            st_size=2
        with patch.object(M,'regular',return_value=Small()):
            with self.assertRaises(ValueError):M.json_file(p,limit=64)

    def test_bad_state_fields_recover_and_do_not_block_other_lanes(self):
        self.note(1860,lane='alpha');self.note(1860,lane='beta')
        self.run_check(lane='alpha')
        path=self.root/'inbox/state/alpha.check.json';valid=self.state()
        for field,value in [('opened_at','bad'),('oracle_note','../bad.md'),('episode','bad'),('oracle_notified','yes'),('push_attempt_at','bad')]:
            with self.subTest(field=field):
                damaged={**valid,field:value};path.write_text(json.dumps(damaged))
                a=self.run_check(lane=None)
                rows={r['lane']:r for r in a['lanes']}
                self.assertTrue(rows['alpha']['state_recovered'])
                self.assertEqual(rows['beta']['overdue'],1)
                self.assertTrue(any(json.loads(p.read_text())==damaged for p in path.parent.glob('alpha.check.json.bad-*')))

    def test_safe_push_exception_is_unknown_and_interval_limited(self):
        self.note(1860)
        self.open_episode()
        def boom(message):self.pushes.append(message);raise TimeoutError('private provider detail')
        a=M.check(self.root,now=NOW,push=boom,lane='alpha')
        self.assertFalse(a['ok']);self.assertEqual(self.state()['push_status'],'unknown')
        self.assertNotIn('private provider',json.dumps(a))
        self.run_check();self.assertEqual(len(self.pushes),1)


    def test_attempt_time_is_durable_before_call_and_crash_retry_is_rate_limited(self):
        self.note(1860)
        self.open_episode()
        def crash(message):
            s=self.state()
            self.assertEqual(s['push_status'],'attempting')
            self.assertEqual(s['push_attempt_at'],M.iso(NOW))
            raise SystemExit('simulated process exit')
        with self.assertRaises(SystemExit):M.check(self.root,now=NOW,push=crash,lane='alpha')
        self.run_check(now=NOW+dt.timedelta(seconds=299))
        self.assertEqual(self.pushes,[])
        self.run_check(now=NOW+dt.timedelta(seconds=300))
        self.assertEqual(len(self.pushes),1)
        self.assertEqual(self.state()['push_status'],'accepted')
        rows=(self.root/'inbox/mail-ledger.tsv').read_text().splitlines()
        self.assertTrue(any(r.endswith('unknown-interrupted') for r in rows))
        self.assertTrue(any(r.endswith('accepted') for r in rows))
        self.assertTrue(all(len(r.split('\t'))==5 for r in rows))

    def test_ledger_failure_never_blocks_push_or_resets_accepted_custody(self):
        self.note(1860)
        self.open_episode()
        with patch.object(M,'append_ledger',side_effect=PermissionError('private details')):
            a=self.run_check()
        self.assertFalse(a['ok'])
        self.assertEqual(len(self.pushes),1)
        self.assertEqual(self.state()['push_status'],'accepted')
        self.assertEqual(a['lanes'][0]['ledger'],'append-failed')
        self.assertNotIn('private details',json.dumps(a))
        self.run_check(now=NOW+dt.timedelta(minutes=10))
        self.assertEqual(len(self.pushes),1)

    def test_unknown_retry_obeys_night_urgency_and_resumes_in_daytime(self):
        night=dt.datetime(2020,12,2,22,55,tzinfo=M.ET)
        self.note(1860,now=night)
        self.open_episode(now=night)
        self.run_check(now=night,rc=3)
        self.run_check(now=night+dt.timedelta(minutes=5))
        self.assertEqual(len(self.pushes),1)
        morning=dt.datetime(2020,12,3,7,0,tzinfo=M.ET)
        self.run_check(now=morning)
        self.assertEqual(len(self.pushes),2)
        self.assertEqual(self.state()['push_status'],'accepted')


    def test_routine_31m_and_urgent_16m_do_not_aggregate_into_night_push(self):
        night=dt.datetime(2020,12,2,23,30,tzinfo=M.ET)
        self.note(1860,now=night,name='routine.md')
        self.note(960,now=night,name='young--steer.md')
        self.run_check(now=night)
        self.assertEqual(self.pushes,[])
        self.run_check(now=night+dt.timedelta(minutes=14))
        self.assertEqual(len(self.pushes),1)

    def test_touched_note_keeps_birthtime_deadline_and_missing_birthtime_falls_back(self):
        self.note(0)
        regular=M.regular
        def stat_with_birth(p):
            st=regular(p)
            if p.parent==self.root/'inbox/alpha':
                from types import SimpleNamespace
                return SimpleNamespace(st_mtime=NOW.timestamp()+600,st_birthtime=NOW.timestamp()-1860)
            return st
        with patch.object(M,'regular',side_effect=stat_with_birth):
            self.open_episode()
            a=self.run_check()
        self.assertEqual(a['lanes'][0]['overdue'],1)
        self.assertEqual(len(self.pushes),1)
        def stat_without_birth(p):
            st=regular(p)
            if p.parent==self.root/'inbox/alpha':
                from types import SimpleNamespace
                return SimpleNamespace(st_mtime=NOW.timestamp()-1860)
            return st
        with patch.object(M,'regular',side_effect=stat_without_birth):a=self.run_check()
        self.assertEqual(a['lanes'][0]['overdue'],1)

    def test_push_helper_timeout_is_bounded_and_becomes_retryable_unknown(self):
        self.note(1860)
        self.open_episode()
        with patch.dict(os.environ,{'AO_MAIL_PUSH':'/synthetic/push'}), patch.object(M.subprocess,'run',side_effect=subprocess.TimeoutExpired('helper',60)) as run:
            a=M.check(self.root,now=NOW,lane='alpha')
        self.assertFalse(a['ok']);self.assertEqual(self.state()['push_status'],'unknown')
        self.assertEqual(run.call_args.kwargs['timeout'],60)
        self.run_check(now=NOW+dt.timedelta(minutes=5))
        self.assertEqual(self.state()['push_status'],'accepted')

    def test_note_archived_between_listing_and_stat_is_clear_not_scan_error(self):
        note=self.note(1860)
        regular=M.regular
        def archived(p):
            if p==note:
                p.unlink()
                raise FileNotFoundError()
            return regular(p)
        with patch.object(M,'regular',side_effect=archived):a=self.run_check()
        self.assertEqual(a['lanes'][0]['scan_errors'],0)
        self.assertEqual(a['lanes'][0]['alarm'],'clear')
        self.assertEqual(list((self.root/'inbox/oracle').glob('*.md')),[])

    def test_legacy_hold_dot_suffix_does_not_create_phantom_lane(self):
        (self.root/'inbox/logs/hold-alpha.backup').write_text('old backup metadata')
        a=self.run_check(lane=None)
        self.assertNotIn('alpha.backup',[r['lane'] for r in a['lanes']])


    def test_actual_attempt_clock_is_per_lane_and_outcomes_are_actual_time(self):
        self.note(1860,lane='alpha');self.note(1860,lane='beta')
        self.open_episode(lane='alpha');self.open_episode(lane='beta')
        clock=[NOW];attempts=[]
        def push(message):
            lane='alpha' if 'lane alpha;' in message else 'beta'
            attempts.append((lane,clock[0]))
            clock[0]+=dt.timedelta(seconds=60)
            return 3
        M.check(self.root,clock=lambda:clock[0],push=push)
        self.assertEqual(attempts[:2],[('alpha',NOW),('beta',NOW+dt.timedelta(seconds=60))])
        self.assertEqual(self.state('beta')['push_attempt_at'],M.iso(NOW+dt.timedelta(seconds=60)))
        self.assertEqual(self.state('beta')['push_at'],M.iso(NOW+dt.timedelta(seconds=120)))
        clock[0]=NOW+dt.timedelta(seconds=300)
        M.check(self.root,clock=lambda:clock[0],push=push)
        self.assertEqual(len(attempts),2)
        clock[0]=NOW+dt.timedelta(seconds=360)
        M.check(self.root,clock=lambda:clock[0],push=push)
        self.assertEqual(attempts[2:],[('alpha',NOW+dt.timedelta(seconds=360)),('beta',NOW+dt.timedelta(seconds=420))])
        for lane in ('alpha','beta'):
            times=[t for k,t in attempts if k==lane]
            self.assertGreaterEqual((times[1]-times[0]).total_seconds(),300)
        outcomes=[r.split('\t') for r in (self.root/'inbox/mail-ledger.tsv').read_text().splitlines() if '\tpush-outcome\t' in r]
        self.assertEqual(outcomes[-1][0],M.iso(NOW+dt.timedelta(seconds=480)))

    def test_actual_attempt_clock_rechecks_night_boundary_after_previous_push(self):
        start=dt.datetime(2020,12,2,22,59,tzinfo=M.ET)
        self.note(1860,lane='alpha',name='first--steer.md',now=start)
        self.note(1860,lane='beta',name='routine.md',now=start)
        self.open_episode(lane='alpha',now=start);self.open_episode(lane='beta',now=start)
        clock=[start];calls=[]
        def push(message):
            calls.append(message);clock[0]+=dt.timedelta(minutes=1);return 3
        M.check(self.root,clock=lambda:clock[0],push=push)
        self.assertEqual(len(calls),1)
        self.assertIn('lane alpha;',calls[0])


    def test_directory_diagnostic_identity_and_stamp_survive_heartbeat_mutations(self):
        directory=self.root/'inbox/state'
        M.publish_diagnostic(self.root,'watchdog',directory,NOW)
        first=[p.name for p in (self.root/'inbox/oracle').glob('*.md')]
        for i in range(3):
            M.atomic_json(directory/'mail-check.heartbeat',{'checked_at':M.iso(NOW+dt.timedelta(minutes=i))})
            (directory/('extra-'+str(i))).touch()
            M.publish_diagnostic(self.root,'watchdog',directory,NOW+dt.timedelta(minutes=i))
        self.assertEqual([p.name for p in (self.root/'inbox/oracle').glob('*.md')],first)
        self.assertEqual(len(first),1)

    def test_repeated_corrupt_state_cannot_push_every_minute(self):
        self.note(1860)
        state=self.root/'inbox/state/alpha.check.json'
        for i in range(3):
            state.write_text('{broken')
            a=self.run_check(now=NOW+dt.timedelta(minutes=i))
            self.assertTrue(a['lanes'][0]['state_recovered'])
            self.assertEqual(self.pushes,[])
        self.run_check(now=NOW+dt.timedelta(minutes=6,seconds=59))
        self.assertEqual(self.pushes,[])
        self.run_check(now=NOW+dt.timedelta(minutes=11,seconds=59))
        self.assertEqual(self.pushes,[])
        self.run_check(now=NOW+dt.timedelta(minutes=12))
        self.assertEqual(len(self.pushes),1)
        self.assertEqual(len(list(state.parent.glob('alpha.check.json.bad-*'))),3)

    def test_heartbeat_exists_at_pass_start_before_slow_outbound_call(self):
        self.note(1860)
        self.open_episode()
        clock=[NOW]
        seen=[]
        def push(message):
            p=self.root/'inbox/state/mail-check.heartbeat'
            seen.append(json.loads(p.read_text())['checked_at'])
            clock[0]+=dt.timedelta(minutes=2)
            return 0
        M.check(self.root,clock=lambda:clock[0],push=push,lane='alpha')
        self.assertEqual(seen,[M.iso(NOW)])
        p=self.root/'inbox/state/mail-check.heartbeat'
        self.assertEqual(json.loads(p.read_text())['checked_at'],M.iso(NOW+dt.timedelta(minutes=2)))


    def test_directory_error_stays_deduped_after_oracle_archive_until_recovery(self):
        directory=self.root/'inbox/state'
        M.publish_diagnostic(self.root,'watchdog',directory,NOW)
        first=next((self.root/'inbox/oracle').glob('*.md'))
        first_name=first.name
        sent=self.root/'inbox/sent/oracle';sent.mkdir(parents=True)
        first.rename(sent/first.name)
        M.atomic_json(directory/'mail-check.heartbeat',{'checked_at':M.iso(NOW+dt.timedelta(minutes=1))})
        M.publish_diagnostic(self.root,'watchdog',directory,NOW+dt.timedelta(minutes=1))
        self.assertEqual(list((self.root/'inbox/oracle').glob('*.md')),[])
        self.assertTrue(M.check(self.root,now=NOW+dt.timedelta(minutes=2),push=lambda m:0)['ok'])
        M.publish_diagnostic(self.root,'watchdog',directory,NOW+dt.timedelta(minutes=3))
        notes=list((self.root/'inbox/oracle').glob('*.md'))
        self.assertEqual(len(notes),1)
        self.assertNotEqual(notes[0].name,first_name)


    def test_failed_diagnostic_publication_retries_while_error_is_open(self):
        directory=self.root/'inbox/state'
        with patch.object(M,'publish_note',side_effect=PermissionError()):
            self.assertEqual(M.publish_diagnostic(self.root,'watchdog',directory,NOW),'publication-failed')
        self.assertEqual(M.publish_diagnostic(self.root,'watchdog',directory,NOW),'published')
        self.assertEqual(len(list((self.root/'inbox/oracle').glob('*.md'))),1)
        self.assertEqual(M.publish_diagnostic(self.root,'watchdog',directory,NOW),'already-published')

    def test_filtered_query_does_not_claim_full_directory_error_recovery(self):
        directory=self.root/'inbox/state'
        M.publish_diagnostic(self.root,'watchdog',directory,NOW)
        first=next((self.root/'inbox/oracle').glob('*.md'))
        sent=self.root/'inbox/sent/oracle';sent.mkdir(parents=True)
        first.rename(sent/first.name)
        self.run_check(lane='alpha')
        M.publish_diagnostic(self.root,'watchdog',directory,NOW)
        self.assertEqual(list((self.root/'inbox/oracle').glob('*.md')),[])

    def test_short_overdue_episode_clearing_after_two_minutes_never_pushes(self):
        for lane, age in (('alpha', 1860), ('oracle', 900)):
            with self.subTest(lane=lane):
                self.tearDown_scenario()
                note = self.note(age, lane=lane)
                first = self.run_check(lane=lane, now=NOW)['lanes'][0]
                self.assertEqual((first['alarm'], first['push'], first['push_deferred']),
                                 ('open', 'none', 'episode-persistence'))
                self.run_check(lane=lane, now=NOW + dt.timedelta(minutes=1))
                self.assertEqual(self.pushes, [])
                sent = self.root / 'inbox/sent' / lane
                sent.mkdir(parents=True, exist_ok=True)
                note.rename(sent / note.name)
                cleared = self.run_check(lane=lane, now=NOW + dt.timedelta(minutes=2))['lanes'][0]
                self.assertEqual((cleared['alarm'], cleared['push']), ('clear', 'none'))
                self.assertEqual(self.pushes, [])
                self.assertFalse((self.root / 'inbox/state' / (lane + '.check.json')).exists())

    def test_persistent_episode_pushes_once_then_resolved_once_on_clear(self):
        note = self.note(1860, lane='alpha')
        self.run_check(lane='alpha', now=NOW)
        self.run_check(lane='alpha', now=NOW + dt.timedelta(minutes=2))
        self.run_check(lane='alpha', now=NOW + dt.timedelta(minutes=9, seconds=59))
        self.assertEqual(self.pushes, [])
        alert = self.run_check(lane='alpha', now=NOW + dt.timedelta(minutes=10))['lanes'][0]
        self.assertEqual((alert['alarm'], alert['push']), ('open', 'accepted'))
        self.assertEqual(len(self.pushes), 1)
        self.assertIn('unresolved for lane alpha', self.pushes[0])
        for minutes in (11, 20, 60):
            self.run_check(lane='alpha', now=NOW + dt.timedelta(minutes=minutes))
        self.assertEqual(len(self.pushes), 1)
        sent = self.root / 'inbox/sent/alpha'
        sent.mkdir(parents=True, exist_ok=True)
        note.rename(sent / note.name)
        cleared = self.run_check(lane='alpha', now=NOW + dt.timedelta(minutes=61))['lanes'][0]
        self.assertEqual((cleared['alarm'], cleared['push']), ('clear', 'resolved'))
        self.assertEqual(len(self.pushes), 2)
        self.assertIn('Resolved', self.pushes[1])
        self.assertIn('lane alpha', self.pushes[1])
        self.assertFalse((self.root / 'inbox/state/alpha.check.json').exists())
        for minutes in (62, 70):
            again = self.run_check(lane='alpha', now=NOW + dt.timedelta(minutes=minutes))['lanes'][0]
            self.assertEqual((again['alarm'], again['push']), ('clear', 'none'))
        self.assertEqual(len(self.pushes), 2)

    def test_resolved_push_retries_after_failure_or_crash_and_never_duplicates(self):
        note = self.note(1860, lane='alpha')
        self.open_episode()
        self.run_check(now=NOW)
        self.assertEqual(len(self.pushes), 1)
        note.unlink()
        # Crash mid-Resolved push leaves attempting custody durable and rate-limits retry.
        def crash(message):
            s = self.state()
            self.assertEqual(s['resolved_status'], 'attempting')
            raise SystemExit('simulated crash')
        with self.assertRaises(SystemExit):
            M.check(self.root, now=NOW + dt.timedelta(minutes=1), push=crash, lane='alpha')
        self.assertFalse(self.run_check(now=NOW + dt.timedelta(minutes=5, seconds=59))['ok'])
        self.assertEqual(len(self.pushes), 1)
        self.assertFalse(self.run_check(rc=2, now=NOW + dt.timedelta(minutes=6))['ok'])
        self.assertEqual(len(self.pushes), 2)
        self.assertEqual(self.state()['resolved_status'], 'failed')
        # Reopening before retry clears resolved_status without repeating the alert push.
        note2 = self.note(1860, name='reopened.md', now=NOW + dt.timedelta(minutes=7))
        self.run_check(now=NOW + dt.timedelta(minutes=7))
        self.assertEqual(len(self.pushes), 2)
        self.assertNotIn('resolved_status', self.state())
        note2.unlink()
        # Clearing again succeeds once; ledger failure after unlink never causes a repeat.
        with patch.object(M, 'append_ledger', side_effect=PermissionError('ledger down')):
            res = self.run_check(now=NOW + dt.timedelta(minutes=8))
        self.assertFalse(res['ok'])
        self.assertEqual(len(self.pushes), 3)
        self.assertIn('Resolved', self.pushes[2])
        self.assertFalse((self.root / 'inbox/state/alpha.check.json').exists())
        self.assertTrue(self.run_check(now=NOW + dt.timedelta(minutes=20))['ok'])
        self.assertEqual(len(self.pushes), 3)

    def test_hold_review_only_episode_persisting_and_clearing_never_pushes(self):
        note = self.note(1860)
        hold = self.hold_owned('test-owner', NOW - dt.timedelta(hours=1), 'hold-alpha.json')
        for minutes in (0, 10, 25):
            self.run_check(now=NOW + dt.timedelta(minutes=minutes))
        hold.unlink()
        note.unlink()
        cleared = self.run_check(now=NOW + dt.timedelta(minutes=26))['lanes'][0]
        self.assertEqual((cleared['alarm'], cleared['push']), ('clear', 'none'))
        self.assertEqual(self.pushes, [])


if __name__=='__main__':unittest.main(verbosity=2)
