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


def outstanding_ring(events, route, ring):
    """The existing ring-attempt for this exact live target: outstanding and newest.

    Age is not a gate: the lease times only the dispatcher's alarm and never ends a
    valid slot, so a delayed unclaimed commission for the same current ring stays claimable.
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
    if any(j > index for j, _, _ in _rows(events, 'ring-attempt', target=target)):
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


def publish_reserved(root, lane):
    """Publish this lane's reserved, unpublished commissions under their SAME Note-ID.

    Called by the dispatcher only after the recipient lane lock is released, and holds
    no ledger lock while publishing, so it never nests lane locks or inverts the
    lane->ledger order. It also completes a reservation interrupted before publication on
    the next ordinary dispatch. Never a native effect: the bridge's own dispatcher flow
    rings it. A note already unread or archived (read), or a claimed commission, is
    never republished; mail.send's exact reserved envelope makes concurrent publishers
    idempotent. A stale route/ring publishes nothing; a held bridge or note defers.
    Returns 'published', 'held' or None.
    """
    if lane == BRIDGE:
        return None  # the bridge never commissions itself; never dispatched from here
    lanes = read_lanes(config.lanes(root))
    try:
        route = resolve(lanes, lane)
    except (KeyError, ValueError):
        return None
    if route['provider'] != 'claude':
        return None
    events = D.bounded_events(root)  # shared ledger lock, released before any lane lock
    status = None
    for _, event, data in _rows(events, 'relay-commission'):
        if event['lane'] != lane:
            continue
        token, ring, urgency = data.get('commission'), data.get('ring'), data.get('mode')
        if not isinstance(token, str) or not NOTE_ID.fullmatch(token) or urgency not in ('queue', 'steer'):
            raise ValueError('invalid relay metadata')
        if _rows(events, 'relay-claim', commission=token):
            continue
        unread, archive = config.inbox(root) / BRIDGE, config.sent(root) / BRIDGE
        if ((unread.exists() and mail.find(mail.folder(unread), token) is not None)
                or (archive.exists() and mail.find(mail.folder(archive), token) is not None)):
            continue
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
        # mail.send rechecks the bridge route and holds under the bridge lane lock alone.
        mail.send(root, BRIDGE, SENDER, TOPIC, _body(token, ring, route['generation']), steer=urgency == 'steer',
                  now=check.instant(event['at']), reserved_identity=token,
                  route_claim={'generation': bridge['generation'], 'provider': 'claude', 'address': bridge['address']})
        status = 'published'
    return status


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
