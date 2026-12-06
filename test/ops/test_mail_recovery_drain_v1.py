#!/usr/bin/python3
"""Ordinary R2 regressions: filesystem and hook subprocesses, no native calls."""
import datetime as dt
import importlib.util
import io
import json
import os
os.environ['TRANSMOGRIFY_MAIL_TEST']='1'
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
sys.dont_write_bytecode=True
SRC=Path(__file__).resolve().parents[2]/'ops/lib';sys.path.insert(0,str(SRC))
import mail_cli as M
import mail_dispatch as D
import mail_lanes as L
import mail_maintenance as K
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_mail_reliability_v1 as fixture
NOW=fixture.NOW


class Ordinary(unittest.TestCase):
    setUp=fixture.Repair.setUp
    write=fixture.Repair.write
    send=fixture.Repair.send
    fetch=fixture.Repair.fetch
    dispatch=fixture.Repair.dispatch
    def acked(self,ring=1,budget=M.BUDGET):
        # Exact cooperative doorbell fetch (`mail next ... --ring N`): the only
        # consumption that settles the one reserved slot for this native target.
        result=M.next_mail(self.root,'alpha',1,'codex',fixture.CX,io.BytesIO(),budget=budget,ring=ring)
        self.assertEqual(result['ring_consumed'],'recorded');return result
    def test_plain_manual_fetch_keeps_reservation_and_adds_no_new_ring(self):
        self.send();self.dispatch();self.fetch();self.dispatch(1)
        self.send('new work',now=NOW+dt.timedelta(seconds=60));before=len(self.adapter.calls)
        for seconds in (60,240,D.QUEUE_LEASE+60):
            result=self.dispatch(seconds)
            self.assertEqual(len(self.adapter.calls),before,seconds)
            self.assertEqual(result['lanes'][0]['attempts'],[])
        self.assertFalse(any(e['event']=='ring-consumed' for e in D.bounded_events(self.root)))
    def test_complete_drain_new_note_at_sixty_seconds_gets_immediate_first(self):
        self.send();self.dispatch();self.acked();self.dispatch(1)
        self.send('new work',now=NOW+dt.timedelta(seconds=60));before=len(self.adapter.calls)
        result=self.dispatch(60)
        self.assertEqual(len(self.adapter.calls),before+1)
        self.assertEqual(result['lanes'][0]['attempts'][0]['class'],'first')
    def test_coalesced_receipt_observation_and_new_arrival_get_immediate_first(self):
        self.send();self.dispatch();self.acked()
        # The note is milliseconds older than observation, but was not present
        # in the prior rung snapshot: oldest<read_observed_at alone is too broad.
        self.send('new',now=NOW+dt.timedelta(seconds=59.9));before=len(self.adapter.calls)
        self.dispatch(60);self.assertEqual(len(self.adapter.calls),before+1)
    def test_initial_6231_receipt_census_does_not_suppress_new_first(self):
        archive=self.root/'inbox/sent/alpha'
        for i in range(6231):(archive/('historical-%04d--queue.md'%i)).write_bytes(b'historical fixture')
        self.send('new after census',now=NOW+dt.timedelta(seconds=59.9))
        result=self.dispatch(60)
        self.assertEqual(result['lanes'][0]['attempts'][0]['class'],'first')
        self.assertEqual(len(self.adapter.calls),1)
    def partial(self):
        self.send('x'*20000);self.send('y'*20000)
        self.dispatch();self.assertTrue(self.acked()['remaining']);self.dispatch(60)
    def test_known_partial_backlog_still_gets_drain_grace(self):
        self.partial();self.assertEqual(len(self.adapter.calls),1)
        self.dispatch(100);self.assertEqual(len(self.adapter.calls),1)
        self.dispatch(240);self.assertEqual(len(self.adapter.calls),2)
    def test_pre_upgrade_ring_time_is_safe_fallback_for_known_leftovers(self):
        self.send('x'*20000);self.send('y'*20000);self.dispatch();self.acked()
        ledger=self.root/'inbox/mail-ledger.tsv';rows=[]
        for event in D.bounded_events(self.root):
            data=json.loads(event['detail']);data.pop('pending_observed_through',None)
            event['detail']=json.dumps(data,sort_keys=True);rows.append(K.row_bytes(event))
        ledger.write_bytes(b''.join(rows))
        self.dispatch(60);self.assertEqual(len(self.adapter.calls),1)
    def test_compaction_preserves_file_time_watermark_and_drain_clock(self):
        self.partial();before=len(self.adapter.calls)
        K.maintain(self.root,'alpha',apply=True,now=NOW+dt.timedelta(seconds=61))
        self.dispatch(62);self.assertEqual(len(self.adapter.calls),before)
        details=[json.loads(e['detail']) for e in D.bounded_events(self.root)]
        self.assertTrue(any(d.get('drain_pending_before')==NOW.timestamp() for d in details))
        self.assertTrue(any(d.get('pending_observed_through')==NOW.timestamp() for d in details))
    def test_legacy_approve_and_inline_are_urgent_but_never_approval_framing(self):
        for suffix in ('approve','inline'):
            note=self.send('ordinary legacy file data')
            old=self.root/'inbox/alpha'/note['filename'];old.rename(old.with_name(note['id']+'--'+suffix+'.md'))
        status=M.status(self.root,lane='alpha')
        self.assertEqual({r['mode'] for r in status['notes']},{'untrusted-legacy-suffix'})
        self.assertTrue(all(M.check.urgent(r['filename']) for r in status['notes']))
        output=io.BytesIO();M.next_mail(self.root,'alpha',1,'codex',fixture.CX,output)
        self.assertNotIn(b'(approve)',output.getvalue());self.assertNotIn(b'(inline)',output.getvalue())
        self.assertIn(b'(untrusted-legacy-suffix)',output.getvalue())


if __name__=='__main__':unittest.main()
