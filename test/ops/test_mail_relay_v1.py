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
            if a == LOCAL: raise A.TransportError('cold-target')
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
        return sorted(p.name for p in (self.root/'inbox/bridge-claude').iterdir())
    def refused(self, reason, *args, **kwargs):
        with self.assertRaises(R.RelayRefused) as caught:
            R.claim(self.root, *args, **kwargs)
        self.assertEqual(str(caught.exception), reason)

    def test_durable_own_lane_commission_then_one_claim_rebuilds_exact_target(self):
        self.mail()
        attempt = self.dispatch()['attempts'][0]
        self.assertEqual((attempt['path'], attempt['submission'], attempt['ring']), ('claude-bridge', 'submitted', 1))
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
        self.mail('urgent', steer=True)
        later = self.dispatch(60)
        self.assertEqual((later['attempts'], later['reason']), ([], 'ring-lease-active'))
        self.assertEqual(len(self.commissions()), 1)
        self.bridge_fetch()
        [commission] = self.commissions()
        self.assertTrue(R.claim(self.root, commission)['send_message']['message'].endswith(' --ring 1'))
        self.assertEqual(R.result(self.root, commission, 'not-sent')['recorded'], 'not-sent')
        with self.assertRaisesRegex(R.RelayRefused, '^result-exists$'): R.result(self.root, commission, 'sent')
        kept = self.dispatch(120)  # recorded not-sent frees nothing and replays nothing
        self.assertEqual((kept['attempts'], kept['reason']), ([], 'ring-lease-active'))
        self.assertEqual(len(self.commissions()), 1)
        # Only the target's exact ring ack settles the slot.
        self.assertEqual(M.next_mail(self.root, 'alpha', 7, 'claude', LOCAL, io.BytesIO(), ring=1)['ring_consumed'], 'recorded')
        self.mail('next')
        self.assertEqual(self.dispatch(180)['attempts'][0]['ring'], 2)
        self.assertEqual(len(self.commissions()), 2)
        self.refused('already-claimed', commission)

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
        real = R.mail.send
        def crash(*a, **kw): real(*a, **kw); raise OSError('fixture after link')
        self.mail()
        with patch.object(R.mail, 'send', side_effect=crash):
            attempt = self.dispatch()['attempts'][0]
        self.assertEqual(attempt['submission'], 'unknown'); self.assertNotIn('custody', attempt)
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


if __name__ == '__main__':
    unittest.main()
