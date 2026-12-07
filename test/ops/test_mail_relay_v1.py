#!/usr/bin/python3
"""Claude bridge relay source contracts with injected sockets. Never native proof."""
from concurrent.futures import ThreadPoolExecutor
import contextlib
import datetime as dt
import io
import json
import os
os.environ['TRANSMOGRIFY_MAIL_TEST'] = '1'
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2]/'ops/lib'))
import mail_adapters as A
import mail_check as C
import mail_cli as M
import mail_dispatch as D
import mail_lanes as L
import mail_maintenance as MT
import mail_relay as R

LOCAL = 'local_11111111-1111-4111-8111-111111111111'
CBRIDGE = 'local_44444444-4444-4444-8444-444444444444'


class Adapter:
    """The real Claude adapter function behind the dispatcher's process contract."""
    max_ring_bytes = 24 * 1024
    def __init__(self, root): self.root, self.sends = root, []
    def status(self, address): return 'unknown'
    def ring(self, address, mode, text, attempt):
        def resolve(a):
            if a != CBRIDGE: raise A.TransportError('cold-target')  # only the bridge is warm
            return {'address': a}
        def send(record, body):
            self.sends.append((record['address'], body))
        try:
            r = A.claude_ring(self.root, address, mode, text, attempt, resolver=resolve, sender=send)
        except A.TransportError as error:
            r = {'path': 'none', 'outcome': 'unavailable', 'reason': A.error_reason(error), 'fallback_count': 0}
        ok = r['outcome'] not in ('unavailable', 'unknown')
        return {'outcome': 'returned-zero' if ok else 'returned-nonzero', 'path': r['path'], 'reason': r['reason'],
                'fallback_count': r['fallback_count'], 'submission': r['outcome']}


class Relay(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mail-relay-'); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        profile = self.root/'profile'
        profile.write_text('oracle_home='+str(self.root)+'\nmailroom_version=1\nstate_dir='+str(self.root/'fixture-state')
                           +'\nhooks_dir='+str(self.root/'fixture-hooks')+'\nbridge_dir='+str(self.root/'fixture-bridge')+'\n')
        env = patch.dict(os.environ, {'AO_PROFILE': str(profile), 'AO_MAIL_CLAUDE_SOCKET': 'socket',
            'AO_MAIL_LEGACY_STATE': str(self.root/'fixture-state'), 'AO_MAIL_LEGACY_HOOKS': str(self.root/'fixture-hooks'),
            'AO_MAIL_INBOX': str(self.root/'inbox'), 'AO_MAIL_LANES': str(self.root/'operators/LANES.tsv')})
        env.start(); self.addCleanup(env.stop)
        for p in ('operators', 'fixture-state', 'inbox/alpha', 'inbox/bridge-claude', 'inbox/sent', 'inbox/logs', 'inbox/state'):
            (self.root/p).mkdir(parents=True)
        self.rows = {}
        for key, role, address, gen in (('alpha', 'operator', LOCAL, 7), ('bridge-claude', 'bridge', CBRIDGE, 3)):
            row = dict(zip(L.FIELDS, (key, key, '/synthetic/'+key, role, 'claude', address, '', '', gen)))
            self.rows[key] = row
        self.publish()
        self.now = dt.datetime.now(C.UTC).replace(microsecond=0)
        self.adapter = Adapter(self.root)
    def publish(self):
        (self.root/'operators/LANES.tsv').write_bytes(L.encode_lanes(self.rows))
    def route(self, key='alpha'):
        return L.resolve(L.read_lanes(self.root/'operators/LANES.tsv'), key)
    def mail(self, body='work', steer=False):
        return M.send(self.root, 'alpha', 'test', 'topic', body, steer=steer)
    def dispatch(self, seconds=0, lane='alpha'):
        result = D.dispatch(self.root, lane=lane, now=self.now+dt.timedelta(seconds=seconds),
                            adapter_factory=lambda *a: self.adapter)
        self.assertTrue(result['ok'], result)
        return result['lanes'][0]
    def bridge_fetch(self, ring=None):
        return M.next_mail(self.root, 'bridge-claude', 3, 'claude', CBRIDGE, io.BytesIO(), ring=ring)
    def compact(self):
        """The existing maintenance retain() over the live ledger, under the writer lock."""
        with C.ledger_lock(self.root):
            kept = MT.retain(D.bounded_events_unlocked(self.root), {})
            (self.root/'inbox/mail-ledger.tsv').write_bytes(b''.join(MT.row_bytes(e) for e in kept))
        return [e['event'] for e in kept]
    def claimed(self, commission):
        """Claim through the CLI; the target and message, or the refusal."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            R.main(['--root', str(self.root), 'claim', commission])
        value = json.loads(out.getvalue())
        return value['send_message']['to'] if value['ok'] else value['refused']
    def events(self, kind):
        return [e for e in D.bounded_events(self.root) if e['event'] == kind]
    def commissions(self):
        return [json.loads(e['detail'])['commission'] for e in self.events('relay-commission')]
    def bridge_unread(self):
        return sorted(p.name for p in (self.root/'inbox/bridge-claude').iterdir() if C.basename(p.name))
    def refused(self, reason, *args, **kwargs):
        with self.assertRaises(R.RelayRefused) as caught:
            R.claim(self.root, *args, **kwargs)
        self.assertEqual(str(caught.exception), reason)

    def test_durable_own_lane_commission_then_one_claim_rebuilds_exact_target(self):
        self.mail()
        lane = self.dispatch(); attempt = lane['attempts'][0]
        self.assertEqual((attempt['path'], attempt['submission'], attempt['ring']), ('claude-bridge', 'submitted', 1))
        self.assertEqual(lane['relay_commission'], 'published')  # post-lock, same reserved Note-ID
        self.assertNotIn('custody', attempt)  # durable commission is never freed
        self.assertEqual(len(self.bridge_unread()), 1)
        # The fallback itself makes ZERO native sends: no raw bridge wake, nothing to the target.
        self.assertEqual(self.adapter.sends, [])
        [commission] = self.commissions()
        self.refused('commission-unread', commission)  # bridge must read it through its own fetch
        # The existing dispatcher reserves and rings the bridge through its own one-slot flow.
        bridge_ring = self.dispatch(lane='bridge-claude')['attempts'][0]
        self.assertEqual((bridge_ring['path'], bridge_ring['ring']), ('claude-socket', 1))
        doorbell = (CBRIDGE, 'You have mail. Run: '+D.command(self.root, self.route('bridge-claude'), 1))
        self.assertEqual(self.adapter.sends, [doorbell])
        # A later bridge note coalesces under the same outstanding bridge slot.
        later = M.send(self.root, 'bridge-claude', 'test', 'topic', 'later')
        kept = self.dispatch(30, lane='bridge-claude')
        self.assertEqual((kept['attempts'], kept['reason']), ([], 'ring-lease-active'))
        self.assertEqual(self.adapter.sends, [doorbell])
        fetched = self.bridge_fetch(ring=1)
        self.assertEqual(fetched['ring_consumed'], 'recorded')
        self.assertIn(commission, fetched['read'])
        self.assertIn(M.identity(later['filename']), fetched['read'])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(R.main(['--root', str(self.root), 'claim', commission]), 0)
        claim = json.loads(out.getvalue())
        self.assertEqual(claim['send_message'], {'to': LOCAL, 'message': 'You have mail. Run: '+D.command(self.root, self.route(), 1)})
        self.assertEqual(claim['claim'], 'reserved')
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(R.main(['--root', str(self.root), 'claim', commission]), 2)
        self.assertEqual(json.loads(out.getvalue()), {'ok': False, 'refused': 'already-claimed', 'send': 'nothing'})
        self.assertEqual(len(self.events('relay-claim')), 1)
        self.refused('commission-unknown', '../'+commission)

    def test_concurrent_and_repeated_claims_permit_exactly_one_native_send(self):
        self.mail(); self.dispatch(); self.bridge_fetch()
        [commission] = self.commissions()
        def attempt(_):
            try: return R.claim(self.root, commission)['send_message']['to']
            except R.RelayRefused as error: return str(error)
        with ThreadPoolExecutor(8) as pool:
            outcomes = list(pool.map(attempt, range(16)))
        self.assertEqual(outcomes.count(LOCAL), 1)
        self.assertEqual(outcomes.count('already-claimed'), 15)
        self.assertEqual(len(self.events('relay-claim')), 1)

    def test_stale_target_bridge_held_or_superseded_refuse_without_claim(self):
        self.mail(); self.dispatch(); self.bridge_fetch()
        [commission] = self.commissions()
        late = self.now+dt.timedelta(seconds=D.QUEUE_LEASE+3600)
        self.rows['alpha']['generation'] = 8; self.publish()
        self.refused('target-stale', commission)
        self.refused('target-stale', commission, now=late)  # elapsed lease never revives a stale route
        self.rows['alpha']['generation'] = 7; self.rows['bridge-claude']['generation'] = 4; self.publish()
        self.refused('bridge-stale', commission)
        self.rows['bridge-claude']['generation'] = 3; self.publish()
        for hold in ('hold-alpha', 'claude-socket-off'):
            (self.root/'inbox/logs'/hold).write_text('held')
            self.refused('held', commission)
            self.refused('held', commission, now=late)
            (self.root/'inbox/logs'/hold).unlink()
        [ring] = self.events('ring-attempt')
        D.record(self.root, self.now, 'alpha', 'ring-attempt', ring['note'], {**json.loads(ring['detail']), 'ring': 2})
        self.refused('ring-superseded', commission)
        self.refused('ring-superseded', commission, now=late)
        self.assertEqual(self.events('relay-claim'), [])

    def test_delayed_unclaimed_current_commission_after_lease_claims_exactly_once(self):
        # The lease times only the dispatcher alarm; it never ends a valid slot.
        self.mail(); self.dispatch(); self.bridge_fetch()
        [commission] = self.commissions()
        late = self.now+dt.timedelta(seconds=D.QUEUE_LEASE+3600)
        claim = R.claim(self.root, commission, now=late)
        self.assertEqual(claim['send_message'], {'to': LOCAL, 'message': 'You have mail. Run: '+D.command(self.root, self.route(), 1)})
        self.refused('already-claimed', commission, now=late)
        self.refused('already-claimed', commission, now=late+dt.timedelta(days=1))
        self.assertEqual(len(self.events('relay-claim')), 1)
        self.assertEqual(self.adapter.sends, [])  # no automatic retry or replay of any effect

    def test_manual_fetch_urgency_and_not_sent_result_keep_the_original_slot(self):
        self.mail(); self.dispatch()
        M.next_mail(self.root, 'alpha', 7, 'claude', LOCAL, io.BytesIO())  # manual fetch: no ack
        later_ord = self.mail('ordinary')
        ts_ord = (self.now + dt.timedelta(seconds=30)).timestamp()
        os.utime(self.root/'inbox/alpha'/later_ord['filename'], (ts_ord, ts_ord))
        kept_ord = self.dispatch(30)
        self.assertEqual((kept_ord['attempts'], kept_ord['reason']), ([], 'ring-lease-active'))
        self.assertEqual(len(self.commissions()), 1)
        urgent = self.mail('urgent', steer=True)
        ts_urg = (self.now + dt.timedelta(seconds=60)).timestamp()
        os.utime(self.root/'inbox/alpha'/urgent['filename'], (ts_urg, ts_urg))
        later = self.dispatch(60)
        self.assertEqual([(a['class'], a['mode'], a['ring']) for a in later['attempts']], [('urgent', 'steer', 2)])
        self.assertEqual(len(self.commissions()), 2)
        self.bridge_fetch()
        commission, urgent_commission = self.commissions()
        self.assertTrue(R.claim(self.root, commission)['send_message']['message'].endswith(' --ring 1'))
        self.assertEqual(R.result(self.root, commission, 'not-sent')['recorded'], 'not-sent')
        with self.assertRaisesRegex(R.RelayRefused, '^result-exists$'): R.result(self.root, commission, 'sent')
        kept = self.dispatch(120)  # recorded not-sent frees nothing and replays nothing
        self.assertEqual((kept['attempts'], kept['reason']), ([], 'ring-lease-active'))
        self.assertEqual(len(self.commissions()), 2)
        # Only exact ring acks settle each slot: acking ring 1 alone leaves urgent ring 2 reserved.
        self.assertEqual(M.next_mail(self.root, 'alpha', 7, 'claude', LOCAL, io.BytesIO(), ring=1)['ring_consumed'], 'recorded')
        self.mail('next')
        self.assertEqual(self.dispatch(150)['reason'], 'ring-lease-active')
        self.assertEqual(M.next_mail(self.root, 'alpha', 7, 'claude', LOCAL, io.BytesIO(), ring=2)['ring_consumed'], 'recorded')
        after = self.mail('after')
        ts_after = (self.now + dt.timedelta(seconds=180)).timestamp()
        os.utime(self.root/'inbox/alpha'/after['filename'], (ts_after, ts_after))
        self.assertEqual(self.dispatch(180)['attempts'][0]['ring'], 3)
        self.assertEqual(len(self.commissions()), 3)
        self.refused('already-claimed', commission)
        self.refused('ring-not-outstanding', urgent_commission)

    def test_urgent_ring_alongside_ordinary_ring_allows_claim_and_leaves_ring2_unaffected(self):
        self.mail(); self.dispatch()
        urgent = self.mail('urgent', steer=True)
        ts = (self.now + dt.timedelta(seconds=10)).timestamp()
        os.utime(self.root/'inbox/alpha'/urgent['filename'], (ts, ts))
        second = self.dispatch(10)
        self.assertEqual([(a['class'], a['mode'], a['ring']) for a in second['attempts']], [('urgent', 'steer', 2)])
        self.bridge_fetch()
        c1, c2 = self.commissions()
        claim1 = R.claim(self.root, c1)
        self.assertEqual(claim1['send_message'], {'to': LOCAL, 'message': 'You have mail. Run: '+D.command(self.root, self.route(), 1)})
        self.refused('already-claimed', c1)
        # Urgent steer ring 2 remains unaffected and independently claimable once.
        claim2 = R.claim(self.root, c2)
        self.assertEqual(claim2['send_message'], {'to': LOCAL, 'message': 'You have mail. Run: '+D.command(self.root, self.route(), 2)})
        self.refused('already-claimed', c2)
        self.assertEqual(M.next_mail(self.root, 'alpha', 7, 'claude', LOCAL, io.BytesIO(), ring=1)['ring_consumed'], 'recorded')
        rows = L.read_lanes(self.root/'operators/LANES.tsv')
        self.assertEqual([r['ring'] for r in D.ring_history(D.bounded_events(self.root), self.route(), lanes=rows)['reserved']], [2])
        self.assertEqual(M.next_mail(self.root, 'alpha', 7, 'claude', LOCAL, io.BytesIO(), ring=2)['ring_consumed'], 'recorded')
        self.assertEqual(D.ring_history(D.bounded_events(self.root), self.route(), lanes=rows)['reserved'], [])

    def test_urgent_ring_alongside_unclaimed_ring1_allows_exact_cancel_and_refuses_superseded(self):
        self.mail(); self.dispatch()
        urgent = self.mail('urgent', steer=True)
        ts = (self.now + dt.timedelta(seconds=10)).timestamp()
        os.utime(self.root/'inbox/alpha'/urgent['filename'], (ts, ts))
        self.assertEqual([a['ring'] for a in self.dispatch(10)['attempts']], [2])
        c1, c2 = self.commissions()
        # Cancelling unclaimed ordinary ring 1 settles only ring 1 custody; urgent ring 2 stays reserved/claimable.
        self.assertEqual(R.cancel_unclaimed(self.root, self.route(), 1, now=self.now+dt.timedelta(seconds=D.QUEUE_LEASE+1)), c1)
        rows = L.read_lanes(self.root/'operators/LANES.tsv')
        self.assertEqual([r['ring'] for r in D.ring_history(D.bounded_events(self.root), self.route(), lanes=rows)['reserved']], [2])
        self.bridge_fetch()
        self.refused('commission-cancelled', c1)
        self.assertTrue(R.claim(self.root, c2)['send_message']['message'].endswith(' --ring 2'))
        # Settling ring 2 then verifying dispatcher recovery cancels expired unclaimed ordinary ring 3.
        self.assertEqual(M.next_mail(self.root, 'alpha', 7, 'claude', LOCAL, io.BytesIO(), ring=2)['ring_consumed'], 'recorded')
        n3 = self.mail('ordinary-3')
        ts3 = (self.now + dt.timedelta(seconds=D.QUEUE_LEASE + 20)).timestamp()
        os.utime(self.root/'inbox/alpha'/n3['filename'], (ts3, ts3))
        self.assertEqual([a['ring'] for a in self.dispatch(D.QUEUE_LEASE + 20)['attempts']], [3])
        u4 = self.mail('urgent-4', steer=True)
        ts4 = (self.now + dt.timedelta(seconds=D.QUEUE_LEASE + 30)).timestamp()
        os.utime(self.root/'inbox/alpha'/u4['filename'], (ts4, ts4))
        self.assertEqual([a['ring'] for a in self.dispatch(D.QUEUE_LEASE + 30)['attempts']], [4])
        self.assertEqual(M.next_mail(self.root, 'alpha', 7, 'claude', LOCAL, io.BytesIO(), ring=4)['ring_consumed'], 'recorded')
        n5 = self.mail('after-settled-urgent')
        ts5 = (self.now + dt.timedelta(seconds=2*D.QUEUE_LEASE + 21)).timestamp()
        os.utime(self.root/'inbox/alpha'/n5['filename'], (ts5, ts5))
        recovered = self.dispatch(2*D.QUEUE_LEASE + 21)
        self.assertEqual(recovered['relay_cancelled'], {'ring': 3, 'custody': 'not-sent'})
        self.assertEqual([a['ring'] for a in recovered['attempts']], [5])
        # Truly superseded ordinary ring 5 (by a later ordinary ring 6) still refuses both claim and cancel.
        self.bridge_fetch()
        c5 = self.commissions()[-1]
        ring5 = [e for e in self.events('ring-attempt') if json.loads(e['detail'])['ring'] == 5][0]
        D.record(self.root, self.now+dt.timedelta(seconds=2*D.QUEUE_LEASE+22), 'alpha', 'ring-attempt', ring5['note'],
                 {**json.loads(ring5['detail']), 'ring': 6})
        self.assertIsNone(R.cancel_unclaimed(self.root, self.route(), 5, now=self.now+dt.timedelta(seconds=3*D.QUEUE_LEASE+30)))
        self.refused('ring-superseded', c5)

    def test_bridge_hold_is_not_sent_before_write_and_retries_after_cooldown(self):
        (self.root/'inbox/logs/hold-bridge-claude').write_text('held')
        self.mail()
        attempt = self.dispatch()['attempts'][0]
        self.assertEqual((attempt['custody'], attempt['reason']), ('not-sent', 'helper-refused'))
        self.assertEqual((self.commissions(), self.bridge_unread(), self.adapter.sends), ([], [], []))
        (self.root/'inbox/logs/hold-bridge-claude').unlink()
        self.assertEqual(self.dispatch(30)['reason'], 'not-sent-retry-cooldown')
        self.assertEqual(self.dispatch(61)['attempts'][0]['ring'], 2)
        self.assertEqual(len(self.commissions()), 1)

    def test_unknown_after_commission_keeps_reservation_and_stays_at_most_once(self):
        real = C.append_ledger_unlocked
        def crash(root, now, lane, event, *rest):
            real(root, now, lane, event, *rest)
            if event == 'relay-commission': raise OSError('fixture after reservation')
        self.mail()
        with patch.object(C, 'append_ledger_unlocked', side_effect=crash):
            lane = self.dispatch()
        attempt = lane['attempts'][0]
        self.assertEqual(attempt['submission'], 'unknown'); self.assertNotIn('custody', attempt)
        self.assertEqual(lane['relay_commission'], 'published')  # the surviving reservation's own Note-ID
        self.assertEqual(self.adapter.sends, [])  # the fallback never sends bridge input
        kept = self.dispatch(61)
        self.assertEqual((kept['attempts'], kept['reason']), ([], 'ring-lease-active'))
        self.bridge_fetch()
        [commission] = self.commissions()
        R.claim(self.root, commission)
        self.refused('already-claimed', commission)

    def test_compaction_before_first_claim_preserves_commission_for_one_claim(self):
        self.mail(); self.dispatch(); self.bridge_fetch()
        [commission] = self.commissions()
        kept = self.compact()
        self.assertIn('relay-commission', kept); self.assertIn('ring-attempt', kept)
        self.assertEqual(self.claimed(commission), LOCAL)
        self.compact()
        self.assertEqual(self.claimed(commission), 'already-claimed')
        self.assertEqual(len(self.events('relay-claim')), 1)
        self.assertEqual(self.dispatch(61)['reason'], 'ring-lease-active')

    def test_compaction_after_claim_refuses_repeat_and_concurrent_claims(self):
        self.mail(); self.dispatch(); self.bridge_fetch()
        [commission] = self.commissions()
        R.claim(self.root, commission)
        R.result(self.root, commission, 'not-sent')
        kept = self.compact()
        self.assertEqual([k for k in kept if k.startswith('relay-')], ['relay-commission', 'relay-claim', 'relay-result'])
        self.assertEqual(self.claimed(commission), 'already-claimed')
        def attempt(_):
            try: return R.claim(self.root, commission)['send_message']['to']
            except R.RelayRefused as error: return str(error)
        with ThreadPoolExecutor(8) as pool:
            self.assertEqual(set(pool.map(attempt, range(16))), {'already-claimed'})
        with self.assertRaisesRegex(R.RelayRefused, '^result-exists$'): R.result(self.root, commission, 'sent')
        self.assertEqual(len(self.events('relay-claim')), 1)
        self.assertEqual(self.dispatch(61)['reason'], 'ring-lease-active')  # not-sent report frees nothing

    def test_exact_ack_then_compaction_cannot_resurrect_or_send(self):
        self.mail(); self.dispatch(); self.bridge_fetch()
        [commission] = self.commissions()
        R.claim(self.root, commission)
        self.assertEqual(M.next_mail(self.root, 'alpha', 7, 'claude', LOCAL, io.BytesIO(), ring=1)['ring_consumed'], 'recorded')
        kept = self.compact()
        self.assertFalse([k for k in kept if k.startswith('relay-')])  # settled: old relay rows may go
        self.assertEqual(self.claimed(commission), 'commission-unknown')
        text = 'You have mail. Run: '+D.command(self.root, self.route(), 1)
        with self.assertRaises(R.RelayRefused) as caught:
            R.commission(self.root, LOCAL, 'queue', text, 1)
        self.assertIn(str(caught.exception), ('ring-unknown', 'ring-not-outstanding'))
        self.assertEqual((self.commissions(), self.events('relay-claim')), ([], []))
        self.assertEqual(len(self.bridge_unread()), 0)
        self.assertEqual(self.adapter.sends, [])

    def test_bridge_lane_or_note_hold_after_fetch_refuses_claim_even_after_lease(self):
        self.mail(); self.dispatch(); self.bridge_fetch()
        [commission] = self.commissions()
        archived = M.find(R.config.sent(self.root)/R.BRIDGE, commission).name
        late = self.now+dt.timedelta(seconds=D.QUEUE_LEASE+3600)
        expired = json.dumps({'owner': 'test', 'reason': 'fixture', 'review_at': C.iso(self.now-dt.timedelta(days=1))})
        for hold, text in (('logs/hold-bridge-claude', 'held'),                       # invalid lane hold
                           ('logs/note-hold-bridge-claude--'+archived, 'held'),       # exact note hold
                           ('state/hold-bridge-claude.json', expired),                # expired, still held
                           ('state/note-hold-bridge-claude--'+archived+'.json', '{')):  # invalid, still held
            (self.root/'inbox'/hold).write_text(text)
            self.refused('bridge-held', commission)
            self.refused('bridge-held', commission, now=late)
            self.assertEqual(self.claimed(commission), 'bridge-held')
            (self.root/'inbox'/hold).unlink()
        self.assertEqual(self.events('relay-claim'), [])  # no claim row and no printed target
        self.assertEqual(R.claim(self.root, commission, now=late)['send_message']['to'], LOCAL)
        self.refused('already-claimed', commission, now=late)
        self.assertEqual(self.adapter.sends, [])

    def test_publication_interrupted_after_reservation_completes_same_note_id_once(self):
        self.mail()
        with patch.object(R.mail, '_send_locked', side_effect=OSError('fixture interrupted before publication')):
            lane = self.dispatch()
        self.assertEqual((lane['attempts'][0]['submission'], lane['relay_commission']), ('submitted', 'unknown'))
        self.assertNotIn('custody', lane['attempts'][0])
        [commission] = self.commissions()
        self.assertEqual(self.bridge_unread(), [])
        # The next ordinary dispatch publishes only the SAME reserved Note-ID; no new ring or effect.
        kept = self.dispatch(61)
        self.assertEqual((kept['attempts'], kept['reason'], kept['relay_commission']), ([], 'ring-lease-active', 'published'))
        self.assertEqual(self.bridge_unread(), [commission+'--queue.md'])
        self.assertNotIn('relay_commission', self.dispatch(62))
        self.assertEqual(self.bridge_unread(), [commission+'--queue.md'])
        self.bridge_fetch()
        self.assertNotIn('relay_commission', self.dispatch(63))  # already read: never republished
        self.assertEqual(self.bridge_unread(), [])
        self.assertEqual(self.claimed(commission), LOCAL)
        self.compact()
        self.assertEqual(self.claimed(commission), 'already-claimed')
        self.assertNotIn('relay_commission', self.dispatch(64))
        self.assertEqual((self.bridge_unread(), self.commissions(), len(self.events('relay-claim'))), ([], [commission], 1))
        self.assertEqual(self.adapter.sends, [])

    def test_held_bridge_at_publication_defers_and_keeps_reservation(self):
        self.mail()
        real = C.append_ledger_unlocked
        def hold_after(root, now, lane, event, *rest):
            real(root, now, lane, event, *rest)
            if event == 'relay-commission': (self.root/'inbox/logs/hold-bridge-claude').write_text('held')
        with patch.object(C, 'append_ledger_unlocked', side_effect=hold_after):
            lane = self.dispatch()
        self.assertEqual((lane['attempts'][0]['submission'], lane['relay_commission']), ('submitted', 'held'))
        self.assertEqual(self.bridge_unread(), [])
        (self.root/'inbox/logs/hold-bridge-claude').unlink()
        self.assertEqual(self.dispatch(61)['relay_commission'], 'published')
        self.assertEqual(self.bridge_unread(), [self.commissions()[0]+'--queue.md'])

    def test_recipient_after_bridge_releases_lock_before_publication_under_maintenance(self):
        # 'garden' sorts after 'bridge-claude': maintenance holds the bridge and waits on garden
        # while garden's adapter has reserved its commission. Finite waits; daemon threads.
        garden = 'local_55555555-5555-4555-8555-555555555555'
        self.rows['garden'] = dict(zip(L.FIELDS, ('garden', 'garden', '/synthetic/garden', 'operator', 'claude', garden, '', '', 5)))
        self.publish(); (self.root/'inbox/garden').mkdir()
        M.send(self.root, 'garden', 'test', 'topic', 'work')
        reserved, maint_waiting = threading.Event(), threading.Event()
        real_append, real_lock = C.append_ledger_unlocked, L.directory_lock
        def append(root, now, lane, event, *rest):
            real_append(root, now, lane, event, *rest)
            if event == 'relay-commission':
                reserved.set()
                maint_waiting.wait(10)  # maintenance now holds the bridge lane lock
        @contextlib.contextmanager
        def watched(directory):
            if threading.current_thread().name == 'maintain' and Path(directory).name == 'garden':
                maint_waiting.set()
            with real_lock(directory) as value:
                yield value
        out = {}
        def run_dispatch():
            out['dispatch'] = D.dispatch(self.root, lane='garden', now=self.now, adapter_factory=lambda *a: self.adapter)
        def run_maintain():
            out['maintain'] = MT.maintain(self.root, 'garden')
        with patch.object(C, 'append_ledger_unlocked', side_effect=append), patch.object(L, 'directory_lock', watched):
            dispatcher = threading.Thread(target=run_dispatch, name='dispatch', daemon=True); dispatcher.start()
            self.assertTrue(reserved.wait(10))
            maintainer = threading.Thread(target=run_maintain, name='maintain', daemon=True); maintainer.start()
            dispatcher.join(20); maintainer.join(20)
        self.assertFalse(dispatcher.is_alive() or maintainer.is_alive(), 'lock-order deadlock')
        self.assertTrue(maint_waiting.is_set())
        self.assertTrue(out['maintain']['dry_run'])
        result = out['dispatch']; self.assertTrue(result['ok'], result)
        [lane] = result['lanes']
        self.assertEqual((lane['attempts'][0]['path'], lane['attempts'][0]['submission'], lane['relay_commission']),
                         ('claude-bridge', 'submitted', 'published'))
        [commission] = self.commissions()
        self.assertEqual(self.bridge_unread(), [commission+'--queue.md'])  # exactly one source note
        self.assertEqual(self.adapter.sends, [])  # no native send, no bridge wake



    def test_expired_unclaimed_prewrite_commission_reenters_once_and_old_claim_refuses(self):
        self.mail(); self.dispatch(); [old] = self.commissions()
        lane = self.dispatch(D.QUEUE_LEASE + 1)
        self.assertEqual(lane['relay_cancelled'], {'ring': 1, 'custody': 'not-sent'})
        self.assertEqual([a['ring'] for a in lane['attempts']], [2])
        self.assertEqual(len(self.commissions()), 2)
        self.bridge_fetch()
        self.refused('commission-cancelled', old)
        history = D.ring_history(D.bounded_events(self.root), self.route(), lanes=L.read_lanes(self.root/'operators/LANES.tsv'))
        self.assertEqual([r['ring'] for r in history['reserved']], [2])
        self.assertEqual(self.adapter.sends, [])

    def test_claim_winner_keeps_expired_reservation_without_retry(self):
        self.mail(); self.dispatch(); self.bridge_fetch(); [token] = self.commissions()
        R.claim(self.root, token)
        lane = self.dispatch(D.QUEUE_LEASE + 1)
        self.assertEqual(lane['attempts'], [])
        self.assertNotIn('relay_cancelled', lane)
        self.assertEqual(lane['reason'], 'lane-not-consuming-input')
        self.assertEqual(self.commissions(), [token])

    def test_unknown_staging_is_not_cancelled_by_expiry(self):
        real = C.append_ledger_unlocked
        def uncertain(root, now, lane, event, *rest):
            real(root, now, lane, event, *rest)
            if event == 'relay-commission': raise OSError('fictional uncertain staging')
        self.mail()
        with patch.object(C, 'append_ledger_unlocked', side_effect=uncertain): self.dispatch()
        later = self.dispatch(D.QUEUE_LEASE + 1)
        self.assertEqual(later['attempts'], [])
        self.assertNotIn('relay_cancelled', later)
        self.assertEqual(len(self.commissions()), 1)

    def test_cancelled_unpublished_commission_never_publishes_from_stale_prefilter(self):
        self.mail()
        with patch.object(R.mail, '_send_locked', side_effect=OSError('fictional publication gap')):
            self.dispatch()
        [token] = self.commissions()
        self.assertEqual(self.bridge_unread(), [])
        old_events = D.bounded_events(self.root)
        self.assertEqual(R.cancel_unclaimed(self.root, self.route(), 1, now=self.now+dt.timedelta(seconds=D.QUEUE_LEASE+1)), token)
        # Even a stale unlocked prefilter cannot admit a write under the bridge lock.
        real_events = D.bounded_events
        calls = [old_events]
        def events(root): return calls.pop() if calls else real_events(root)
        with patch.object(D, 'bounded_events', side_effect=events):
            self.assertIsNone(R.publish_reserved(self.root, 'alpha'))
        self.assertEqual(self.bridge_unread(), [])
        self.refused('commission-cancelled', token)

    def test_claim_cancel_race_has_one_winner_and_no_native_send(self):
        self.mail(); self.dispatch(); self.bridge_fetch(); [token] = self.commissions()
        barrier = threading.Barrier(2)
        def claim():
            barrier.wait(5)
            try: return R.claim(self.root, token)['claim']
            except R.RelayRefused as error: return str(error)
        def cancel():
            barrier.wait(5)
            return R.cancel_unclaimed(self.root, self.route(), 1, now=self.now+dt.timedelta(seconds=D.QUEUE_LEASE+1))
        with ThreadPoolExecutor(2) as pool:
            a, b = pool.submit(claim), pool.submit(cancel)
            claimed, cancelled = a.result(10), b.result(10)
        self.assertIn((claimed, cancelled), [('reserved', None), ('commission-cancelled', token)])
        self.assertEqual(self.adapter.sends, [])

    def test_reentry_rechecks_hold_after_cancellation(self):
        self.mail(); self.dispatch()
        real = R.cancel_unclaimed
        def cancel(*args, **kwargs):
            value = real(*args, **kwargs)
            (self.root/'inbox/logs/hold-alpha').write_text('held')
            return value
        with patch.object(R, 'cancel_unclaimed', side_effect=cancel):
            lane = self.dispatch(D.QUEUE_LEASE+1)
        self.assertEqual(lane['attempts'], [])
        self.assertEqual(len(self.commissions()), 1)
        self.assertTrue((self.root/'inbox/logs/hold-alpha').exists())

    def test_publication_and_cancellation_share_bridge_section(self):
        self.mail()
        with patch.object(R.mail, '_send_locked', side_effect=OSError('fictional publication gap')): self.dispatch()
        [token] = self.commissions()
        entered, release, cancel_started, cancelled = (threading.Event() for _ in range(4))
        real = M._send_locked
        def send(*args, **kwargs):
            entered.set()
            if not release.wait(5): raise RuntimeError('fixture wait timed out')
            return real(*args, **kwargs)
        out = {}
        def publisher(): out['published'] = R.publish_reserved(self.root, 'alpha')
        def canceller():
            cancel_started.set()
            out['cancelled'] = R.cancel_unclaimed(self.root, self.route(), 1, now=self.now+dt.timedelta(seconds=D.QUEUE_LEASE+1))
            cancelled.set()
        with patch.object(M, '_send_locked', side_effect=send):
            p = threading.Thread(target=publisher, daemon=True); p.start()
            self.assertTrue(entered.wait(5))
            c = threading.Thread(target=canceller, daemon=True); c.start()
            self.assertTrue(cancel_started.wait(5))
            self.assertFalse(cancelled.is_set())
            release.set(); p.join(10); c.join(10)
        self.assertFalse(p.is_alive() or c.is_alive(), 'bridge publication/cancellation deadlock')
        self.assertEqual(out, {'published': 'published', 'cancelled': token})
        self.assertEqual(self.bridge_unread(), [token+'--queue.md'])
        self.assertIsNone(R.publish_reserved(self.root, 'alpha'))



    def test_send_prevalidation_refuses_before_provisioning_with_extracted_seam(self):
        self.rows['fresh'] = dict(zip(L.FIELDS, ('fresh', 'fresh', '/synthetic/fresh', 'operator', 'claude',
                                 'local_55555555-5555-4555-8555-555555555555', '', '', 1)))
        self.publish()
        for kwargs in ({'reserved_identity':'invalid'}, {}):
            with self.assertRaises(ValueError):
                M.send(self.root, 'fresh', '' if not kwargs else 'test', 'topic', 'work', **kwargs)
            self.assertFalse((self.root/'inbox/fresh').exists())


    def test_cancel_compact_restart_preserves_ring_two_and_pending_work(self):
        note = self.mail(); self.dispatch(); [old] = self.commissions()
        lane = self.dispatch(D.QUEUE_LEASE+1)
        self.assertEqual(lane['relay_cancelled'], {'ring': 1, 'custody': 'not-sent'})
        self.assertEqual([a['ring'] for a in lane['attempts']], [2])
        # Only the bridge reads its own fictional commission notes; target work stays unread.
        self.bridge_fetch()
        self.assertEqual(self.bridge_unread(), [])
        self.compact()
        self.refused('commission-unknown', old)
        self.assertIsNone(R.publish_reserved(self.root, 'alpha'))
        self.assertEqual(self.bridge_unread(), [])
        # Restart view: reconstruct every decision from canonical files/retained ledger.
        rows = L.read_lanes(self.root/'operators/LANES.tsv')
        history = D.ring_history(D.bounded_events(self.root), L.resolve(rows, 'alpha'), lanes=rows)
        self.assertEqual([r['ring'] for r in history['reserved']], [2])
        self.assertEqual(history['next_ring'], 3)
        again = self.dispatch(D.QUEUE_LEASE+2)
        self.assertEqual(again['attempts'], [])
        self.assertNotIn('relay_cancelled', again)
        self.assertIsNotNone(M.find(self.root/'inbox/alpha', note['id']))
        self.assertEqual(self.bridge_unread(), [])
        self.assertEqual(self.adapter.sends, [])

    def test_expired_warm_ring_skips_bridge_lock_before_alarm(self):
        class Warm:
            max_ring_bytes = 24*1024
            def status(self, address): return 'unknown'
            def ring(self, *args):
                return {'outcome':'returned-zero', 'path':'claude-socket', 'reason':'requested',
                        'submission':'submitted', 'fallback_count':0}
        self.mail()
        factory = lambda *args: Warm()
        D.dispatch_lane(self.root, 'alpha', factory, self.now)
        real_lock = M.lane_lock
        bridge_sections = []
        @contextlib.contextmanager
        def checked_lock(root, lane, **kwargs):
            if lane == 'bridge-claude':
                bridge_sections.append(lane)
                raise AssertionError('non-G1 recovery must not acquire bridge lane')
            with real_lock(root, lane, **kwargs) as value: yield value
        with patch.object(M, 'lane_lock', side_effect=checked_lock), patch.object(D, 'consumption_alarm', return_value='fixture-alarm'):
            result = D.dispatch_lane(self.root, 'alpha', factory, self.now+dt.timedelta(seconds=D.QUEUE_LEASE+1))
        self.assertEqual(result['attempts'], [])
        self.assertEqual(result['reason'], 'lane-not-consuming-input')
        self.assertNotIn('relay_cancelled', result)
        self.assertEqual(bridge_sections, [])
        self.assertEqual(self.commissions(), [])

if __name__ == '__main__':
    unittest.main()
