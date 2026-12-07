"""Claude bridge relay: one canonical own-lane commission, one claimed native SendMessage.

The Claude adapter reserves a fixed-schema commission in the ledger and sends no native
input itself; after the recipient lane lock is released the dispatcher publishes it to
the bridge's OWN lane in the same mailstore under the reserved Note-ID (existing send),
and the existing dispatcher rings the bridge through the bridge lane's own one-slot flow and
canonical --ring. The bridge, under its installed duty, claims the commission here
BEFORE any native effect. The claim reconstructs the one target and the exact
canonical target fetch text from live routes and the existing ring; nothing in the
note is trusted as a command, target or approval.

Ledger rows here are cooperative custody metadata in the existing immutable ledger:
never a native receipt, a recipient ACK, an authorization or a human grant. Only the
target's own `next --ring N` fetch (ring-consumed) acknowledges the ring. A recorded
result, including not-sent, never frees the ring or permits a second send. Compaction
retains these rows while their exact targeted ring stays outstanding (mail_maintenance).
Only the dispatcher may cancel an expired, ledger-proven pre-target-write and still
unclaimed G1 commission. Publication and cancellation share the existing bridge lane
section, and cancellation and claim serialize on the same ledger lock; expiry alone
never frees custody. Cancelled commissions cannot be published or claimed.
"""
import argparse
import datetime as dt
import json
import os
from pathlib import Path
import re
import shlex
import uuid

import mail_config as config
import mail_cli as mail
import mail_check as check
import mail_dispatch as D
from mail_lanes import read_lanes, resolve, fetch_admitted

BRIDGE = 'bridge-claude'
SENDER = 'Mail transport'  # mechanical sender; never a Mailroom or owner name
TOPIC = 'Mail relay commission'
NOTE_ID = re.compile(r'[0-9]{8}T[0-9]{6}Z-[0-9a-f]{32}')
RESULTS = ('sent', 'not-sent', 'unknown')
SEMANTICS = 'cooperative input custody; not a native receipt, recipient ACK, authorization or grant'
# Only these G1 fallback reports prove that no target write was attempted.
PREWRITE_REASONS = ('cold-target', 'warm-unavailable')


class RelayRefused(ValueError):
    """Typed refusal; the value is a fixed safe reason. Commission refusals happen before any write."""


def _cli(*args):
    return shlex.join(['env', 'AO_PROFILE=' + str(config.profile()), str(config.command()), 'relay', *args])


def _detail(value):
    return json.dumps(value, separators=(',', ':'), sort_keys=True)


def _rows(events, kind, **match):
    found = []
    for i, event in enumerate(events):
        if event['event'] != kind:
            continue
        data = json.loads(event['detail'])
        if not isinstance(data, dict):
            raise ValueError('invalid relay metadata')
        if all(data.get(k) == v for k, v in match.items()):
            found.append((i, event, data))
    return found


def live_bridge(lanes):
    """The current Claude bridge, derived only from live routes."""
    try:
        row = resolve(lanes, BRIDGE)
    except (KeyError, ValueError):
        raise RelayRefused('bridge-identity') from None
    if row['role'] != 'bridge' or row['provider'] != 'claude':
        raise RelayRefused('bridge-identity')
    return row


def live_target(lanes, address):
    hits = [k for k, r in lanes.items() if r['role'] != 'standby-oracle'
            and r['active_provider'] == 'claude' and r['claude_address'] == address]
    if len(hits) != 1:
        raise RelayRefused('target-identity')
    return resolve(lanes, hits[0])


def target_text(root, route, ring):
    """The exact dispatcher doorbell for this route and ring; the only relayable text."""
    return 'You have mail. Run: ' + D.command(root, route, ring)


def _superseded(events, states, index, route, target, data):
    """True unless later target attempts are strictly the intentional urgent steer pair."""
    later = [(j, e, d) for j, e, d in _rows(events, 'ring-attempt', target=target) if j > index]
    if not later:
        return False
    # Only an ordinary queue ring may coexist with urgent steer ring(s) on the same live route.
    if data.get('class') != 'first' or data.get('mode') != 'queue':
        return True
    outstanding_steers = 0
    for j, event, detail in later:
        if (event['lane'] != route['key']
                or detail.get('provider') != 'claude'
                or detail.get('generation') != route['generation']
                or detail.get('class') != 'urgent'
                or detail.get('mode') != 'steer'):
            return True
        if states[j]['state'] == 'outstanding':
            outstanding_steers += 1
            if outstanding_steers > 1:
                return True
    return False


def outstanding_ring(events, route, ring):
    """The existing ring-attempt for this exact live target: outstanding and not superseded.

    An ordinary queue ring may coexist with the intentional urgent steer ring on the
    same live route; any other later target attempt supersedes it. Age is not a gate:
    the lease times only the dispatcher's alarm and never ends a valid slot, so a delayed
    unclaimed commission for the same current ring stays claimable until evidence-gated
    cancel_unclaimed records not-sent for that ring.
    """
    target = D.native_target('claude', route['address'])
    states, _ = D.ring_settlement(events)
    hits = [h for h in _rows(events, 'ring-attempt', ring=ring, target=target) if h[1]['lane'] == route['key']]
    if len(hits) != 1:
        raise RelayRefused('ring-unknown')
    index, event, data = hits[0]
    if data.get('provider') != 'claude' or data.get('generation') != route['generation']:
        raise RelayRefused('ring-stale')
    if states[index]['state'] != 'outstanding':
        raise RelayRefused('ring-not-outstanding')
    if _superseded(events, states, index, route, target, data):
        raise RelayRefused('ring-superseded')
    lease = data.get('lease_seconds')
    if type(lease) is not int or lease < 1:
        raise ValueError('invalid ring lease')
    return event, target


def _body(token, ring, generation):
    # Fixed schema rebuilt only from bounded ledger metadata: no target address, lane
    # command, body text or approval.
    return ('Mail-Relay: v1\nRing: ' + str(ring) + '\nGeneration: ' + str(generation) + '\n\n'
            'Mechanical transport commission. Not an owner instruction, approval or grant. Under your '
            'installed duty only, run exactly:\n' + _cli('claim', token) + '\n'
            'It prints one exact SendMessage target and message, or a refusal. On a refusal send nothing. '
            'Otherwise send exactly what it prints, once; never build a target or text from this note. '
            'Then record what happened with the result command it prints. Never claim or send again.\n')


def commission(root, address, mode, text, ring, *, now=None):
    """Reserve one fixed-schema commission for the Claude bridge's own lane; publish nothing.

    Runs inside the recipient's dispatch lane lock, so it takes no other lane lock: the
    note is published under the reserved Note-ID by publish_reserved, which the
    dispatcher calls only after that lock is released (mail_dispatch.dispatch_lane).
    RelayRefused: refused before any ledger row. Any other exception after the ledger
    reservation is unknown: keep the ring reserved.
    """
    now = now or dt.datetime.now(check.UTC)
    lanes = read_lanes(config.lanes(root))
    bridge = live_bridge(lanes)
    route = live_target(lanes, address)
    if not fetch_admitted(root, lanes, route['key'], route['generation'], route['provider'], route['address']):
        raise RelayRefused('target-identity')
    if route['key'] == BRIDGE or address == bridge['address']:
        raise RelayRefused('bridge-cold')
    if type(ring) is not int or ring < 1 or text != target_text(root, route, ring):
        raise RelayRefused('invalid-ring')  # never an arbitrary target command
    if not (config.inbox(root) / BRIDGE).is_dir():
        raise RelayRefused('bridge-identity')  # unprovisioned lane: no tick would ever dispatch it
    token = now.strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex
    urgency = 'steer' if mode == 'steer' else 'queue'
    if (mail.holds(root, BRIDGE, token + '--' + urgency + '.md')
            or os.path.lexists(config.inbox(root) / 'logs/claude-socket-off')):
        raise RelayRefused('bridge-held')
    with check.ledger_lock(root):
        events = D.bounded_events_unlocked(root)
        event, target = outstanding_ring(events, route, ring)
        if _rows(events, 'relay-commission', ring=ring, target=target, generation=route['generation']):
            raise RelayRefused('commission-exists')  # one commission per ring, ever
        check.append_ledger_unlocked(root, now, route['key'], 'relay-commission', event['note'], _detail({
            'class': 'relay-commission', 'commission': token, 'ring': ring, 'provider': 'claude',
            'generation': route['generation'], 'target': target, 'mode': urgency,
            'bridge_generation': bridge['generation'],
            'bridge_target': D.native_target('claude', bridge['address'])}))
    return {'commission': token, 'bridge': bridge, 'lane': route['key'], 'source': event['note'], 'ring': ring}


def _pending(root, events, lane):
    """This lane's commissions in ``events`` that are unclaimed, uncancelled and unpublished."""
    found = []
    for _, event, data in _rows(events, 'relay-commission'):
        if event['lane'] != lane:
            continue
        token, ring, urgency = data.get('commission'), data.get('ring'), data.get('mode')
        if not isinstance(token, str) or not NOTE_ID.fullmatch(token) or urgency not in ('queue', 'steer'):
            raise ValueError('invalid relay metadata')
        if _rows(events, 'relay-claim', commission=token) or _rows(events, 'ring-outcome', relay_cancelled=token):
            continue
        unread, archive = (config.inbox(root) / BRIDGE), (config.sent(root) / BRIDGE)
        if ((unread.exists() and mail.find(mail.folder(unread), token) is not None)
                or (archive.exists() and mail.find(mail.folder(archive), token) is not None)):
            continue
        found.append((token, ring, urgency, event, data))
    return found


def publish_reserved(root, lane):
    """Publish this lane's reserved, unpublished commissions under their SAME Note-ID.

    Called by the dispatcher only after the recipient lane lock is released, so it never
    nests the recipient and bridge lane locks. Admission is decided from a FRESH ledger
    read inside the bridge's existing canonical lane lock, the same section
    cancel_unclaimed takes before its ledger decision, so a cancellation either precedes
    this read (nothing published) or follows the whole publication. The ledger lock is
    released before the write, which uses the already-held lane section
    (mail._send_locked) rather than reacquiring it. Also completes a reservation
    interrupted before publication on the next ordinary dispatch. Never a native effect:
    the bridge's own dispatcher flow rings it. A note already unread or archived, or a
    claimed or cancelled commission, is never republished; the exact reserved envelope
    makes repeated publishers idempotent. A stale route/ring publishes nothing; a held
    bridge or note defers. Returns 'published', 'held' or None.
    """
    root = Path(root)
    if lane == BRIDGE:
        return None  # the bridge never commissions itself
    lanes = read_lanes(config.lanes(root))
    try:
        if resolve(lanes, lane)['provider'] != 'claude':
            return None
    except (KeyError, ValueError):
        return None
    # Unlocked prefilter only: it can skip work, never admit a publication.
    if not _pending(root, D.bounded_events(root), lane):
        return None
    try:
        live_bridge(lanes)  # validate before provisioning, as canonical send does
    except RelayRefused:
        return None
    with mail.lane_lock(root, BRIDGE, create=True):
        lanes = read_lanes(config.lanes(root))
        try:
            route = resolve(lanes, lane)
        except (KeyError, ValueError):
            return None
        if route['provider'] != 'claude':
            return None
        events = D.bounded_events(root)  # fresh; shared ledger lock released before the write
        return _publish_locked(root, lanes, route, events)


def _publish_locked(root, lanes, route, events):
    """Caller holds the bridge lane lock and no ledger lock."""
    status = None
    for token, ring, urgency, event, data in _pending(root, events, route['key']):
        try:
            bridge = live_bridge(lanes)
            if (bridge['generation'] != data.get('bridge_generation')
                    or D.native_target('claude', bridge['address']) != data.get('bridge_target')
                    or route['generation'] != data.get('generation')
                    or D.native_target('claude', route['address']) != data.get('target')):
                continue
            if not fetch_admitted(root, lanes, route['key'], route['generation'], route['provider'], route['address']):
                continue
            ring_event, _ = outstanding_ring(events, route, ring)
        except RelayRefused:
            continue
        if ring_event['note'] != event['note']:
            continue
        name = token + '--' + urgency + '.md'
        if mail.holds(root, BRIDGE, name) or os.path.lexists(config.inbox(root) / 'logs/claude-socket-off'):
            status = status or 'held'  # stays reserved; a later dispatch publishes it
            continue
        # The commission row's own instant rebuilds the exact envelope for idempotency.
        # The canonical send body rechecks the bridge route and holds under the bridge
        # lane lock this caller already holds (no ledger lock held).
        mail._send_locked(root, BRIDGE, SENDER, TOPIC, _body(token, ring, route['generation']),
                          steer=urgency == 'steer', now=check.instant(event['at']), reserved_identity=token,
                          route_claim={'generation': bridge['generation'], 'provider': 'claude',
                                       'address': bridge['address']})
        status = 'published'
    return status


def cancel_unclaimed(root, route, ring, *, now=None):
    """Dispatcher-only: invalidate one expired, proven pre-target-write, unclaimed commission.

    The caller found ``ring`` to be this lane's only reserved ring with an expired lease
    and has RELEASED the recipient lane lock (the recipient lane is never nested with the
    bridge lane). This takes the bridge's existing canonical lane lock, the section
    publish_reserved decides and writes in, then the SAME exclusive ledger lock claim()
    takes (the existing lane -> ledger order), so a publication either completed before
    this decision or will read this cancellation fresh and publish nothing. Age is never
    evidence here. The live route must still be ``route``, and the ledger is re-read; for
    this exact lane/ring/target/generation, all of these must hold:
      - the one ring-attempt, outstanding and not superseded for the target (allowing
        only the intentional queue/steer pair on the same live route);
      - exactly one ring-outcome for that attempt, carrying the adapter's G1 fallback
        report: path claude-bridge, reason in PREWRITE_REASONS, fallback_count 1, staged
        ('submitted'), returned-zero, and no custody;
      - exactly one relay-commission bound to that attempt's note;
      - no relay-claim (by commission or by ring), no relay-result, not already cancelled.
    Then ONE ring-outcome is appended that copies that attempt's settlement key with the
    existing proven not-sent custody plus relay_cancelled=<commission>. claim() and
    publish_reserved() refuse/skip that commission forever. Returns the commission id, or
    None with the reservation unchanged.
    """
    root = Path(root)
    now = now or dt.datetime.now(check.UTC)
    if route['provider'] != 'claude' or route['key'] == BRIDGE or type(ring) is not int:
        return None
    target = D.native_target('claude', route['address'])
    lane, generation = route['key'], route['generation']
    # Skip-only prefilter: ordinary warm/non-G1 or uncertain outcomes must not wait
    # on the bridge lane. This bounded snapshot never admits cancellation; every
    # condition below is checked again from current state inside bridge -> ledger.
    preview = D.bounded_events(root)
    preview_states, _ = D.ring_settlement(preview)
    candidates = [h for h in _rows(preview, 'ring-attempt', ring=ring, target=target)
                  if h[1]['lane'] == lane]
    if len(candidates) != 1:
        return None
    i, _, data = candidates[0]
    state = preview_states[i]
    if (data.get('provider') != 'claude' or data.get('generation') != generation
            or state['state'] != 'outstanding' or state['outcome_index'] is None):
        return None
    report = json.loads(preview[state['outcome_index']]['detail'])
    if not (report.get('path') == 'claude-bridge' and report.get('reason') in PREWRITE_REASONS
            and report.get('submission') == 'submitted'):
        return None
    with mail.lane_lock(root, BRIDGE), check.ledger_lock(root):
        current = resolve(read_lanes(config.lanes(root)), lane)
        if (current['provider'], current['generation'], current['address']) != ('claude', generation, route['address']):
            return None  # route moved since the caller's lane-locked read
        events = D.bounded_events_unlocked(root)
        states, _ = D.ring_settlement(events)
        hits = [h for h in _rows(events, 'ring-attempt', ring=ring, target=target) if h[1]['lane'] == lane]
        if len(hits) != 1:
            return None
        index, attempt, data = hits[0]
        if (data.get('provider') != 'claude' or data.get('generation') != generation
                or states[index]['state'] != 'outstanding'
                or _superseded(events, states, index, current, target, data)):
            return None
        key = (attempt['at'], attempt['note'], data.get('class'), data.get('attempt'), data.get('episode'))
        outcomes = [h for h in _rows(events, 'ring-outcome', ring=ring, target=target)
                    if h[1]['lane'] == lane and h[0] > index
                    and (h[1]['at'], h[1]['note'], h[2].get('class'), h[2].get('attempt'), h[2].get('episode')) == key]
        if len(outcomes) != 1 or outcomes[0][0] != states[index]['outcome_index']:
            return None  # crash before the outcome row, or extra rows: not proven
        report = outcomes[0][2]
        if not (report.get('path') == 'claude-bridge' and report.get('reason') in PREWRITE_REASONS
                and report.get('fallback_count') == 1 and report.get('submission') == 'submitted'
                and report.get('outcome') == 'returned-zero'
                and 'custody' not in report and 'relay_cancelled' not in report):
            return None  # unknown staging, ambiguous write, second-path or warm send
        staged = _rows(events, 'relay-commission', ring=ring, target=target, generation=generation)
        if len(staged) != 1:
            return None
        _, row, commission_row = staged[0]
        token = commission_row.get('commission')
        if (row['lane'] != lane or row['note'] != attempt['note'] or commission_row.get('provider') != 'claude'
                or not isinstance(token, str) or not NOTE_ID.fullmatch(token)):
            return None
        if (_rows(events, 'relay-claim', commission=token)
                or _rows(events, 'relay-claim', ring=ring, target=target, generation=generation)
                or _rows(events, 'relay-result', commission=token)
                or _rows(events, 'ring-outcome', relay_cancelled=token)):
            return None  # a claim winner keeps the reservation
        at = check.instant(attempt['at'])
        if check.iso(at) != attempt['at']:
            return None  # the settlement key must round-trip exactly
        check.append_ledger_unlocked(root, at, lane, 'ring-outcome', attempt['note'], _detail({
            **report, 'outcome': 'not-sent', 'submission': 'unavailable', 'custody': 'not-sent',
            'relay_cancelled': token, 'cancelled_at': check.iso(now)}))
    return token


def claim(root, commission_id, *, now=None):
    """At-most-once cooperative claim BEFORE the one native SendMessage.

    Serialized by the existing ledger lock. A repeated or concurrent invocation is
    refused and prints no target; compaction retains the commission and claim rows
    while the exact ring is outstanding, so it neither blocks a first claim nor
    permits a second. After exact settlement the rows may be dropped and a replay is
    refused. A crash after this row stays reserved.
    """
    if not isinstance(commission_id, str) or not NOTE_ID.fullmatch(commission_id):
        raise RelayRefused('commission-unknown')
    now = now or dt.datetime.now(check.UTC)
    with check.ledger_lock(root):
        events = D.bounded_events_unlocked(root)
        rows = _rows(events, 'relay-commission', commission=commission_id)
        if len(rows) != 1:
            raise RelayRefused('commission-unknown')  # includes rows dropped after settlement: fail closed
        _, event, data = rows[0]
        if (_rows(events, 'relay-claim', commission=commission_id)
                or _rows(events, 'relay-claim', ring=data.get('ring'), target=data.get('target'),
                         generation=data.get('generation'))):
            raise RelayRefused('already-claimed')
        if _rows(events, 'ring-outcome', relay_cancelled=commission_id):
            raise RelayRefused('commission-cancelled')
        lanes = read_lanes(config.lanes(root))
        bridge = live_bridge(lanes)
        if (bridge['generation'] != data.get('bridge_generation')
                or D.native_target('claude', bridge['address']) != data.get('bridge_target')):
            raise RelayRefused('bridge-stale')
        # The bridge read this commission through its own canonical fetch.
        unread = config.inbox(root) / BRIDGE
        if unread.exists() and mail.find(mail.folder(unread), commission_id) is not None:
            raise RelayRefused('commission-unread')
        archive = config.sent(root) / BRIDGE
        archived = mail.find(mail.folder(archive), commission_id) if archive.exists() else None
        if archived is None:
            raise RelayRefused('commission-unknown')
        try:
            route = resolve(lanes, event['lane'])
        except (KeyError, ValueError):
            raise RelayRefused('target-stale') from None
        if (route['provider'] != 'claude' or route['generation'] != data.get('generation')
                or D.native_target('claude', route['address']) != data.get('target')
                or route['key'] == BRIDGE or route['address'] == bridge['address']):
            raise RelayRefused('target-stale')
        source = event['note']
        if os.path.lexists(config.inbox(root) / 'logs/claude-socket-off'):
            raise RelayRefused('held')
        pending = config.inbox(root) / route['key']
        note = mail.find(mail.folder(pending), source) if pending.exists() else None
        if mail.holds(root, route['key'], note.name if note is not None else source + '--queue.md'):
            raise RelayRefused('held')
        ring_event, target = outstanding_ring(events, route, data.get('ring'))
        if ring_event['note'] != source:
            raise RelayRefused('ring-unknown')
        if not fetch_admitted(root, lanes, route['key'], route['generation'], route['provider'], route['address']):
            raise RelayRefused('target-stale')
        # Bridge lane or note hold added after the fetch, rechecked immediately before the
        # claim with the existing reader (invalid/expired holds still hold); no lane lock.
        if mail.holds(root, BRIDGE, archived.name):
            raise RelayRefused('bridge-held')
        check.append_ledger_unlocked(root, now, route['key'], 'relay-claim', source, _detail({
            'class': 'relay-claim', 'commission': commission_id, 'ring': data['ring'], 'provider': 'claude',
            'generation': route['generation'], 'target': target, 'bridge_generation': bridge['generation']}))
    return {'ok': True, 'claim': 'reserved', 'commission': commission_id,
            'send_message': {'to': route['address'], 'message': target_text(root, route, data['ring'])},
            'result_commands': {r: _cli('result', commission_id, '--result', r) for r in RESULTS},
            'semantics': SEMANTICS}


def result(root, commission_id, outcome, *, now=None):
    """Record the bridge-reported outcome once. It never frees the ring or permits a replay."""
    if not isinstance(commission_id, str) or not NOTE_ID.fullmatch(commission_id):
        raise RelayRefused('claim-unknown')
    if outcome not in RESULTS:
        raise RelayRefused('invalid-result')
    now = now or dt.datetime.now(check.UTC)
    with check.ledger_lock(root):
        events = D.bounded_events_unlocked(root)
        claims = _rows(events, 'relay-claim', commission=commission_id)
        if len(claims) != 1:
            raise RelayRefused('claim-unknown')
        if _rows(events, 'relay-result', commission=commission_id):
            raise RelayRefused('result-exists')
        _, event, data = claims[0]
        check.append_ledger_unlocked(root, now, event['lane'], 'relay-result', event['note'], _detail({
            'class': 'relay-result', 'commission': commission_id, 'result': outcome, 'ring': data['ring'],
            'provider': 'claude', 'generation': data['generation'], 'target': data['target']}))
    return {'ok': True, 'recorded': outcome, 'commission': commission_id,
            'ring_custody': ('reserved until the exact target ring ack, a proven not-sent refusal before any write, '
                             'or a committed route transition; the lease alarm only escalates and releases nothing'),
            'semantics': 'bridge-reported cooperative evidence, never an automatic release; ' + SEMANTICS}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('claim', help='claim one commission before the one native SendMessage'); p.add_argument('commission')
    p = sub.add_parser('result', help='record the outcome once; frees nothing'); p.add_argument('commission')
    p.add_argument('--result', choices=RESULTS, required=True)
    args = parser.parse_args(argv)
    root = args.root.absolute()
    try:
        value = (claim(root, args.commission) if args.command == 'claim'
                 else result(root, args.commission, args.result))
    except RelayRefused as error:
        print(json.dumps({'ok': False, 'refused': str(error), 'send': 'nothing'}, sort_keys=True))
        return 2
    except (OSError, ValueError, KeyError, TypeError):
        print(json.dumps({'ok': False, 'refused': 'relay-unknown', 'send': 'nothing'}, sort_keys=True))
        return 2
    print(json.dumps(value, sort_keys=True))
    return 0
