"""Bounded file-mail dispatcher. A ring attempt is not a delivery receipt."""
import mail_config as config
import datetime as dt
import hashlib
import json
import math
import os
from pathlib import Path
import shlex
import stat
import subprocess
import tempfile

import mail_cli as mail
import mail_check as check
from mail_lanes import read_lanes, resolve, fetch_admitted

# Ring custody: at most ONE reserved ordinary input per exact native target, across
# lanes and fetch epochs, plus at most ONE distinct urgent STEER ring (existing class
# 'urgent') when unheld urgent mail would otherwise coalesce behind a reserved QUEUE
# ring on a steer-capable provider. The steer never replaces, frees or replays the
# queue ring; each urgent note identity buys at most one such ring (a later different
# urgent note may buy its own once no steer ring is reserved); later notes of any
# urgency coalesce behind a reserved steer ring. Queue-only transports never send a
# second queue ring. The lease only times the existing not-consuming alarm;
# it never buys a second ring by itself. Evidence-gated unclaimed G1 cancellation
# records proven not-sent custody; expiry alone never releases a ring.
# Release: an exact cooperative fetch ack, a proven
# refused-before-write outcome, or the committed route transition (LANES generation
# CAS) that ended the ring's route. A release is never native consumption.
STEER_LEASE = 5 * 60
QUEUE_LEASE = 15 * 60
DRAIN_GRACE = 180
NOT_SENT_RETRY = 60       # retry a refused-before-write ring on the next tick
NOT_SENT_FAST = 6         # after this many consecutive refusals, slow retries to
NOT_SENT_SLOW = 15 * 60   # bound ledger growth while a path stays down
# Freed custody classes live in the outcome row's 'custody' field; the process
# outcome stays in the existing metrics vocabulary.
FREED = {'not-started', 'not-sent'}
LEDGER_LIMIT = 1024 * 1024
DIRECTORY_LIMIT = 10000


TRANSPORT_PATHS = {'antigravity-file','none','codex-native','codex-queue','claude-socket','claude-bridge'}
TRANSPORT_REASONS = {'unknown','unsupported-steer','agy-binding-unavailable','agy-route-parked','agy-held','agy-publication-unknown','agy-rearm-held','requested','second-path','helper-unavailable','second-path-unavailable',
    'cold-target','warm-unavailable','process-timeout','process-unavailable','bridge-identity',
    'invalid-address','invalid-ring','text-limit','option-shaped-payload','session-scan-limit','session-identity',
    'session-ambiguous','session-protocol','socket-identity','peer-key','socket-connect',
    'socket-write-unknown','socket-held','bridge-cold','target-identity','transport-refused','socket-not-opted-in','helper-identity-unattested','helper-refused'}
TRANSPORT_OUTCOMES = {'submitted','returned-zero','returned-nonzero','unavailable','unknown'}
# Adapter refusals proven to happen before any write (submission 'unavailable').
# Ambiguous classes (socket-write-unknown, process-timeout, transport-refused,
# unknown) are never here: they keep the reservation instead.
NOT_SENT_REASONS = {'helper-unavailable','agy-binding-unavailable','agy-route-parked','agy-held','socket-held',
    'cold-target','bridge-cold','bridge-identity','session-scan-limit','session-identity','session-ambiguous',
    'session-protocol','socket-identity','peer-key','socket-connect','target-identity','invalid-address',
    'invalid-ring','text-limit','option-shaped-payload','process-unavailable','helper-refused','socket-not-opted-in'}


def transport_report(value):
    # Default-deny provider stdout. A process outcome never proves arrival.
    if (not isinstance(value,dict) or set(value) != {'path','reason','fallback_count','outcome'}
            or value.get('path') not in TRANSPORT_PATHS
            or value.get('reason') not in TRANSPORT_REASONS
            or value.get('outcome') not in TRANSPORT_OUTCOMES
            or type(value.get('fallback_count')) is not int or value['fallback_count'] not in (0,1)):
        return {'path':'none','reason':'unknown','fallback_count':0,'submission':'unknown'}
    return {'path':value['path'],'reason':value['reason'],'fallback_count':value['fallback_count'],
            'submission':value['outcome']}


class AdapterNotStarted(OSError):
    """Typed not-installed: validation/exec failed before the adapter program started.

    Never wraps an error from a running adapter. No other provider or CLI queue is
    tried instead; the reservation is freed and retried only after the cooldown.
    """


class ProcessAdapter:
    """Fixed installed adapter commands; no implicit provider fallback."""
    # Declared source ceiling; this is not measured native admission capacity.
    max_ring_bytes = 24 * 1024

    def __init__(self, root, provider):
        self.path = config.adapters() / provider

    def call(self, *args, capture=False):
        # No shell, inherited stdin, provider output, address or payload in logs.
        if config.fixture_guard() and self.path.parent.resolve() == config.real_adapters().resolve():
            raise ValueError('real adapters forbidden in fixture execution')
        try:
            mail.folder(self.path.parent)
            check.regular(self.path)
        except (OSError, ValueError):
            raise AdapterNotStarted('adapter-not-installed') from None
        with tempfile.TemporaryFile() as out:
            try:
                child = subprocess.Popen([str(self.path), *args], stdin=subprocess.DEVNULL,
                    stdout=out if capture else subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                raise AdapterNotStarted('adapter-not-installed') from None
            try:
                child.communicate(timeout=20)
            except BaseException:
                child.kill(); child.wait()
                raise
            result = subprocess.CompletedProcess(child.args, child.returncode)
            if capture:
                if out.tell() > 4096:
                    raise ValueError('adapter metadata bound')
                out.seek(0)
                result.stdout = out.read(4097)
            return result

    def status(self, address):
        # Advisory. 'waiting' is a generic contract (an explicit native step waits,
        # e.g. on approval); no provider is assumed to supply it. Never a receipt.
        result = self.call('status', address, capture=True)
        if result.returncode != 0:
            return 'unknown'
        try:
            data = json.loads(result.stdout)
        except (ValueError, TypeError):
            return 'unknown'
        if not isinstance(data, dict):
            return 'unknown'
        if data.get('state') == 'waiting':
            return 'waiting' if data.get('reason') == 'native-step-waiting' else 'unknown'
        return data['state'] if data.get('state') in ('busy', 'idle', 'unknown') else 'unknown'

    def ring(self, address, mode, text, attempt):
        result = self.call('ring', address, mode, text, str(attempt), capture=True)
        try:
            report = transport_report(json.loads(result.stdout))
        except (ValueError,TypeError):
            report = transport_report(None)
        return {'outcome':'returned-zero' if result.returncode == 0 else 'returned-nonzero', **report}


def target_waiting(adapter, address):
    """Only an explicit adapter 'waiting' counts; missing/failed status is unknown."""
    probe = getattr(adapter, 'status', None)
    if not callable(probe):
        return False
    try:
        return probe(address) == 'waiting'
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return False


def digest(parts):
    return hashlib.sha256(json.dumps(parts, separators=(',', ':'), sort_keys=True).encode()).hexdigest()


def record(root, now, lane, event, note, detail):
    # Detail is constructed here from classes, integer route generation and hashes.
    # Never write adapter output, exception strings, addresses, commands or bodies.
    check.append_ledger(root, now, lane, event, note, json.dumps(detail, separators=(',', ':'), sort_keys=True))


def bounded_notes(directory):
    paths = []
    for number, path in enumerate(directory.iterdir(), 1):
        if number > DIRECTORY_LIMIT:
            raise ValueError('mail metadata scan bound')
        if check.basename(path.name):
            if any(ord(c) < 32 or ord(c) == 127 for c in path.name):
                raise ValueError('unsafe note identity')
            paths.append(path)
    return sorted(paths, key=lambda p: (p.lstat().st_mtime_ns, p.name))


def bounded_events(root):
    with check.ledger_lock(root, shared=True):
        return bounded_events_unlocked(root)


def bounded_events_unlocked(root, *, limit=None):
    limit = LEDGER_LIMIT if limit is None else limit
    path = config.inbox(root) / 'mail-ledger.tsv'
    if not os.path.lexists(path):
        return []
    before = check.regular(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        opened = os.fstat(stream.fileno())
        if mail.signature(before) != mail.signature(opened):
            raise ValueError('ledger changed before read')
        # No all-history fallback. A truncated tail cannot prove old attempts
        # absent, so refuse rings and let the independent watchdog alert.
        if opened.st_size > limit:
            raise ValueError('ledger-evidence-gap')
        raw = stream.read(limit + 1)
        if mail.signature(opened) != mail.signature(os.fstat(stream.fileno())):
            raise ValueError('ledger changed during read')
    if mail.signature(check.regular(path)) != mail.signature(opened):
        raise ValueError('ledger replaced during read')
    if len(raw) > limit or (raw and not raw.endswith(b'\n')):
        raise ValueError('ledger-evidence-gap')
    if raw:
        first, _, suffix = raw.partition(b'\n')
        fields = first.decode().split('\t')
        if len(fields)==5 and fields[2]=='maintenance-checkpoint':
            checkpoint=json.loads(fields[4]);n=checkpoint.get('kept_bytes')
            if type(n) is not int or n<0 or n>len(suffix) or hashlib.sha256(suffix[:n]).hexdigest()!=checkpoint.get('kept_sha256'):
                raise ValueError('maintenance checkpoint mismatch')
    events = []
    for line in raw.decode('utf-8').splitlines():
        parts = line.split('\t')
        if len(parts) != 5:
            raise ValueError('malformed ledger')
        check.instant(parts[0])
        events.append(dict(zip(('at', 'lane', 'event', 'note', 'detail'), parts)))
    return events


def receipt_ids(root, lane):
    archive = config.sent(root) / lane
    if not archive.exists():
        return {}
    mail.folder(archive)
    found = {}
    for path in bounded_notes(archive):
        token = mail.identity(path.name)
        if token in found:
            raise ValueError('duplicate archive identity')
        found[token] = (path, check.regular(path))
    return found


def read_observations(root, lane, events, receipts, now):
    # Receipt folders are append-only in normal operation. Persist a high-water
    # count, not a historical set. Same/lower count cannot buy extra rings even
    # after manual removal/replacement. Restoration may conservatively delay a
    # reset until count exceeds the prior high-water; watchdog remains separate.
    observed = {'archive_count': 0, 'archive_digest': digest([]), 'receipt_epoch': 'initial'}
    observed_at = None
    pending_through = drain_before = None
    for event in events:
        if event['event'] in ('read-observed', 'ring-attempt'):
            data = json.loads(event['detail'])
            if not isinstance(data, dict):
                raise ValueError('invalid dispatcher metadata')
            if event['event'] == 'ring-attempt':
                pending_through = data.get('pending_observed_through', check.instant(event['at']).timestamp())
                if type(pending_through) not in (int,float) or not math.isfinite(pending_through):
                    raise ValueError('invalid pending file-time watermark')
            if not isinstance(data, dict):
                raise ValueError('invalid dispatcher metadata')
            if all(k in data for k in observed):
                if (not isinstance(data['archive_count'], int) or data['archive_count'] < observed['archive_count']
                        or not all(isinstance(data[k], str) for k in ('archive_digest', 'receipt_epoch'))):
                    raise ValueError('invalid receipt observation')
                observed = {k: data[k] for k in observed}
                observed_at = data.get('read_observed_at', observed_at)
                drain_before = data.get('drain_pending_before', drain_before)
                if drain_before is not None and (type(drain_before) not in (int,float) or not math.isfinite(drain_before)):
                    raise ValueError('invalid drain file-time watermark')
    from mail_maintenance import archive_offset
    total_receipts = archive_offset(events) + len(receipts)
    if total_receipts > observed['archive_count']:
        fingerprint = digest([total_receipts,sorted(receipts)])
        observed = {'archive_count': total_receipts, 'archive_digest': fingerprint,
                    'receipt_epoch': digest([total_receipts, fingerprint])}
        observed_at = check.iso(now)
        drain_before = pending_through
        record(root, now, lane, 'read-observed', '-', {'class': 'archive-addition-observed', **observed, 'read_observed_at': observed_at, 'drain_pending_before': drain_before})
    return {**observed, 'read_observed_at': observed_at, 'drain_pending_before': drain_before}


def command(root, route, ring=None):
    argv = ['env','AO_PROFILE='+str(config.profile()),str(config.command()), 'next', '--lane', route['key'],
            '--gen', str(route['generation']), '--provider', route['provider'], '--address', route['address']]
    if ring is not None:
        # One integer the ledger already holds; the fetch proves this doorbell was used.
        argv += ['--ring', str(ring)]
    return shlex.join(argv)


def same_route(root, route):
    current = resolve(read_lanes(config.lanes(root)), route['key'])
    return all(current[k] == route[k] for k in ('provider', 'address', 'generation', 'role'))


def own_codex_bridge(route):
    """The one lane whose ring may report the bridge-only Codex queue path."""
    return route['key'] == 'bridge-codex' and route['role'] == 'bridge' and route['provider'] == 'codex'


def native_target(provider, address):
    """Exact native address identity for ledger metadata: a digest, never the raw address.

    Normalized exactly as LANES address uniqueness is (case-insensitive except opaque AGY ids).
    """
    return digest(['native-target', provider, address if provider == 'antigravity' else address.lower()])


def _ring_detail(event):
    d = json.loads(event['detail'])
    if not isinstance(d, dict):
        raise ValueError('invalid dispatcher metadata')
    number = d.get('ring')
    if number is not None and (type(number) is not int or number < 1):
        raise ValueError('invalid ring number')
    target = d.get('target')
    if target is not None and (not isinstance(target, str) or len(target) != 64
                               or any(c not in '0123456789abcdef' for c in target)):
        raise ValueError('invalid ring target')
    return d


def ring_settlement(events):
    """Exact per-attempt ledger state from the existing rows (any number of lanes).

    Returns ({attempt index: {'state','outcome','outcome_index','ack_index'}}, {lane: next ring}).
    'settled' only by a LATER ring-consumed for the same lane, ring number, target, provider
    and generation. A higher-numbered ack settles nothing else. 'freed' only for
    refused-before-write custody. A target-less (legacy) attempt is otherwise
    'legacy-parked-unknown': its native target is unknowable, so it is never settled,
    released, replayed or counted against a target. Everything else (unknown,
    returned-zero, crash with no outcome row) is 'outstanding'; whether a committed
    route transition has since released it is decided by route_transition.
    """
    attempts, outcomes, acks, next_ring = {}, {}, {}, {}
    for i, event in enumerate(events):
        if event['event'] not in ('ring-attempt', 'ring-outcome', 'ring-consumed'):
            continue
        d = _ring_detail(event)
        lane, number = event['lane'], d.get('ring')
        if number is not None:
            next_ring[lane] = max(next_ring.get(lane, 1), number + 1)
        if event['event'] == 'ring-consumed':
            if number is not None:
                acks.setdefault((lane, number), []).append((i, d))
            continue
        # Outcome rows copy their attempt's detail, so ring and episode narrow the match.
        key = (lane, event['at'], event['note'], d.get('class'), d.get('attempt'), d.get('ring'), d.get('episode'))
        if event['event'] == 'ring-attempt':
            attempts[i] = (key, d)
        else:
            outcomes[key] = (i, d.get('custody'), d.get('outcome'))
    states = {}
    for i, (key, d) in attempts.items():
        outcome_index, custody, outcome = outcomes.get(key, (None, None, None))
        ack_index = None
        if d.get('target') is None:
            state = 'freed' if custody in FREED else 'legacy-parked-unknown'
        else:
            if d.get('ring') is not None:
                for j, a in acks.get((key[0], d['ring']), ()):
                    if (j > i and a.get('target') == d['target'] and a.get('provider') == d.get('provider')
                            and a.get('generation') == d.get('generation')):
                        ack_index = j
                        break
            state = 'settled' if ack_index is not None else 'freed' if custody in FREED else 'outstanding'
        states[i] = {'state': state, 'outcome': outcome, 'custody': custody,
                     'outcome_index': outcome_index, 'ack_index': ack_index}
    return states, next_ring


def route_transition(lanes, lane, detail):
    """Did a COMMITTED route publication end this outstanding targeted ring's route?

    Canonical LANES is custody data: publish_lanes (the only routing writer) bumps a
    changed lane's generation exactly once and never lowers it, so a later generation
    proves the commit. A switch checklist alone is intent-before-effect and never proves
    a commit. Returns 'live', 'released-by-transition' or 'transition-witness-unproven'
    (typed gap: the reservation stays). There is no public retired-address list, so an
    absent or regressed lane stays unproven. Released is never consumption.
    """
    generation = detail.get('generation')
    if type(generation) is not int or generation < 1:
        raise ValueError('invalid ring generation')
    row = lanes.get(lane)
    if row is None:
        return 'transition-witness-unproven'
    if row['generation'] > generation:
        return 'released-by-transition'
    provider = row['active_provider']
    if (row['generation'] == generation and provider == detail.get('provider')
            and native_target(provider, row[provider + '_address']) == detail['target']):
        return 'live'
    return 'transition-witness-unproven'


def fresh_creation(root, route):
    """Fresh native isolation of the current route: always unknown in this source.

    The validated lifecycle contract that could prove a fresh native creation is not
    public, and no parallel schema is defined here; so this never claims absence of a
    prior native input.
    """
    return False


def ring_history(events, route, *, lanes=None):
    """Custody for the route's exact native target, looked up across every ledger lane.

    'reserved':  live outstanding rings for this exact target (any urgency or epoch).
    'gap':       'transition-witness-unproven' when an outstanding ring for this target has
                 neither a live route nor a committed transition; it keeps the reservation.
    'released':  outstanding rings for this target (any lane) or on this lane (any target)
                 ended by a committed transition: released-by-transition, never consumed.
    'legacy_parked_unknown': this lane's target-less unresolved rows; they block nothing.
    'candidates': this target's unsettled rings (for the not-sent cooldown).
    'steered':   note identities that already bought a distinct urgent steer ring on this
                 lane for this exact target (any state except proven not-sent/not-started),
                 so an unchanged urgent note never buys a second one.
    """
    lane = route['key']
    if lanes is None:
        lanes = {lane: route}
    states, next_ring = ring_settlement(events)
    target = native_target(route['provider'], route['address'])
    reserved, unproven, released, candidates, legacy, steered = [], [], [], [], 0, set()
    for i, s in states.items():
        event = events[i]
        d = json.loads(event['detail'])
        if d.get('target') is None:
            legacy += s['state'] == 'legacy-parked-unknown' and event['lane'] == lane
            continue
        mine = d['target'] == target
        if not mine and event['lane'] != lane:
            continue
        lease = d.get('lease_seconds')
        if type(lease) is not int or lease < 1:
            raise ValueError('invalid ring lease')
        item = {'at': check.instant(event['at']), 'ring': d.get('ring') or 0, 'lease': lease, 'lane': event['lane'],
                'generation': d.get('generation'), 'outcome': s['outcome'], 'custody': s['custody'],
                'state': s['state'], 'same_target': mine, 'mode': d.get('mode')}
        if mine and event['lane'] == lane and d.get('class') == 'urgent' and s['state'] != 'freed':
            steered.add(event['note'])
        if s['state'] == 'outstanding':
            witness = route_transition(lanes, event['lane'], d)
            if witness == 'released-by-transition':
                item['state'] = witness
                released.append(item)
            elif mine:
                (reserved if witness == 'live' else unproven).append(item)
        if mine and item['state'] != 'settled':
            candidates.append(item)
    return {'reserved': reserved, 'unproven': unproven, 'released': released, 'candidates': candidates,
            'gap': 'transition-witness-unproven' if unproven else None,
            'legacy_parked_unknown': legacy, 'next_ring': next_ring.get(lane, 1), 'steered': steered}


def transition_report(root, route, released):
    """Metadata for rings a committed transition released; never consumption or absence."""
    if any(r['same_target'] for r in released):
        prior = 'unknown'  # the old doorbell may still be pending in this same native target
    else:
        prior = 'none-fresh-native-creation' if fresh_creation(root, route) else 'unknown'
    return {'disposition': 'released-by-transition', 'prior_native_input': prior,
            'released': sorted([r['lane'], r['ring'], r['generation']] for r in released)}


def dispatch_lane(root, lane, adapter_factory, now):
    alarm, recovery = [], []
    result = _dispatch_lane_locked(root, lane, adapter_factory, now, alarm, recovery)
    if recovery:
        # Expired G1 candidate: cancel only now, with the recipient lane lock released
        # (mail_relay.cancel_unclaimed: bridge lane -> ledger, serialized with publication),
        # then ONE bounded ordinary re-entry that rereads route, holds, custody and lease
        # under the lane lock and never cancels again. A refusal re-enters to the alarm.
        route, ring = recovery[0]
        from mail_relay import cancel_unclaimed
        try:
            cancelled = cancel_unclaimed(root, route, ring, now=now)
        except (OSError, ValueError, TypeError, KeyError):
            cancelled = None
        result = _dispatch_lane_locked(root, lane, adapter_factory, now, alarm, None)
        if cancelled:
            result['relay_cancelled'] = {'ring': ring, 'custody': 'not-sent'}
    if result.get('parked'):
        return result
    if alarm:
        # notify takes the Oracle inbox lock: publish only after the lane lock is released,
        # or dispatching the oracle lane itself would wait on its own lock forever.
        result['oracle_note'] = consumption_alarm(root, now, lane, *alarm)
    # Same seam for the Claude relay: a commission reserved while this lane's lock was
    # held is published to the bridge lane only now, with no lane lock held (never nested
    # cross-lane locks), also completing one interrupted before publication. Unknown
    # keeps the reservation; it never replays a native effect or dispatches the bridge.
    from mail_relay import publish_reserved
    try:
        published = publish_reserved(root, lane)
    except (OSError, ValueError, TypeError, KeyError):
        published = 'unknown'
    if published:
        result['relay_commission'] = published
    return result


def _dispatch_lane_locked(root, lane, adapter_factory, now, alarm, recovery=None):
    with mail.lane_lock(root, lane) as directory:
        lanes = read_lanes(config.lanes(root))
        route = resolve(lanes, lane)
        # A primary parked in the paired-publication gap must not acquire an
        # input it cannot acknowledge; use the same admission as canonical fetch.
        if route['role'] == 'oracle' and not fetch_admitted(
                root, lanes, lane, route['generation'], route['provider'], route['address']):
            return {'lane': lane, 'unread': None, 'attempts': [], 'parked': True,
                    'reason': 'primary-holder-unpaired'}
        receipts = receipt_ids(root, lane)
        # Custody is per exact native target across every ledger lane; observations stay per lane.
        everything = bounded_events(root)
        events = [e for e in everything if e['lane'] == lane]
        observed = read_observations(root, lane, events, receipts, now)
        episode = digest([route['provider'], route['generation'], observed['receipt_epoch']])
        pending, pending_ids = [], set()
        for path in bounded_notes(directory):
            # Holds are checked before any payload open, even malformed/expired ones.
            if mail.holds(root, lane, path.name):
                continue
            before = check.regular(path)
            token = mail.identity(path.name)
            retained = mail.find(config.sent(root)/lane, token) if (config.sent(root)/lane).exists() else None
            if token in receipts or retained is not None:
                archived = receipts[token][1] if token in receipts else check.regular(retained)
                if (before.st_dev, before.st_ino) != (archived.st_dev, archived.st_ino):
                    raise ValueError('unread archive conflict')
                continue  # fetch flushed and linked receipt; no duplicate approval ring
            if token in pending_ids:
                raise ValueError('duplicate unread identity')
            pending_ids.add(token)
            pending.append((path, before))
        result = {'lane': lane, 'attempts': [], 'unread': len(pending)}
        if not pending:
            return result
        adapter = adapter_factory(root, route['provider'])
        # Urgency is note content: it changes the requested mode and the alarm lease, and
        # (below) may buy ONE distinct steer ring instead of coalescing behind a queue ring
        # on steer-capable providers. Only unheld pending notes count: a held urgent note
        # can never buy it.
        urgent_ids = [mail.identity(p.name) for p, _ in pending if check.urgent(p.name)]
        urgent = bool(urgent_ids)
        base = STEER_LEASE if urgent else QUEUE_LEASE
        requested_mode = 'steer' if urgent else 'queue'
        # Typed capability gap: the public Antigravity file adapter and the Codex bridge's
        # own CLI queue path are queue-only. A steer request is recorded as requested and
        # never upgraded or rerouted.
        queue_only = route['provider'] == 'antigravity' or own_codex_bridge(route)
        mode = 'queue' if queue_only else requested_mode
        capability = 'queue-only-no-steer-or-approval-turn' if queue_only else 'provider-native-contract'
        custody = ring_history(everything, route, lanes=lanes)
        next_ring = custody['next_ring']
        if custody['legacy_parked_unknown']:
            result['legacy_parked_unknown'] = custody['legacy_parked_unknown']
        if custody['released']:
            result['transition'] = transition_report(root, route, custody['released'])
        target = native_target(route['provider'], route['address'])

        def attempt(kind, number, lease, token=None):
            if not same_route(root, route):
                raise ValueError('lane route changed')
            for path, before in pending:
                if mail.holds(root, lane, path.name) or mail.signature(check.regular(path)) != mail.signature(before):
                    raise ValueError('note or hold changed before ring')
            # The row's note is the dedup identity: the oldest pending note, or for a
            # distinct steer ring the urgent note that bought it.
            token = token or mail.identity(pending[0][0].name)
            text = 'You have mail. Run: ' + command(root, route, next_ring)
            limit = getattr(adapter, 'max_ring_bytes', None)
            if not isinstance(limit, int) or limit < 1:
                raise ValueError('ring-text-limit')
            if len(text.encode('utf-8')) > limit:
                raise ValueError('ring-text-limit')
            detail = {'class': kind, 'episode': episode, 'provider': route['provider'],
                      'generation': route['generation'], 'mode': mode, 'attempt': number, **observed,
                      'ring': next_ring, 'lease_seconds': lease, 'target': target,
                      'pending_observed_through': max(min(st.st_mtime, getattr(st,'st_birthtime',st.st_mtime)) for _,st in pending),
                      'requested_mode': requested_mode, 'capability': capability}
            # Reserve BEFORE adapter effects: a crash may lose a harmless nudge,
            # but cannot produce unbounded rings. Watchdog alarms independently.
            record(root, now, lane, 'ring-attempt', token, detail)
            freed = None
            try:
                ring = getattr(adapter, 'ring', None)
                if not callable(ring):
                    raise ValueError('adapter-ring-unavailable')
                report = ring(route['address'], mode, text, 1)
                outcome = report['outcome'] if isinstance(report,dict) and report.get('outcome') in ('returned-zero','returned-nonzero') else 'unknown'
                # Revalidate injected adapters too; never copy arbitrary detail.
                transport = transport_report({'path':report.get('path'),'reason':report.get('reason'),
                    'fallback_count':report.get('fallback_count'),'outcome':report.get('submission')}) if isinstance(report,dict) else transport_report(None)
                if transport['path'] == 'codex-queue' and not own_codex_bridge(route):
                    # No CLI-queue fallback for operators/Oracle: never trust or free this claim.
                    transport = transport_report(None)
                if transport['submission'] == 'unavailable' and transport['reason'] in NOT_SENT_REASONS:
                    freed = 'not-sent'  # adapter refused before any write; retry is safe
            except AdapterNotStarted:
                outcome = 'unavailable'; transport = transport_report(None); freed = 'not-started'
            except subprocess.TimeoutExpired:
                outcome = 'timeout'; transport = transport_report(None)
            except (OSError, ValueError, TypeError, KeyError):
                outcome = 'unavailable'; transport = transport_report(None)
            row = {**detail, 'outcome': outcome, **transport}
            if freed:
                row['custody'] = freed
            record(root, now, lane, 'ring-outcome', token, row)
            item = {'class': kind, 'mode': mode, 'requested_mode': requested_mode, 'capability': capability,
                    'attempt': number, 'ring': next_ring, 'lease_seconds': lease, 'outcome': outcome, **transport}
            if freed:
                item['custody'] = freed
                if freed == 'not-started':
                    item['gap'] = 'adapter-not-installed'
            result['attempts'].append(item)

        def waiting():
            # Probed only where a ring would otherwise be sent or the cap reached.
            # Advisory metadata, never a receipt; it reserves and clears nothing.
            if not target_waiting(adapter, route['address']):
                return False
            result['target_state'] = 'waiting'
            return True

        # Age, urgency, a new fetch epoch, a manual fetch or a higher-numbered ack
        # never release a reservation.
        reserved = custody['reserved']
        # Distinct urgent delivery: unheld urgent mail whose note never bought a steer ring
        # does not coalesce behind live reserved QUEUE rings on steer-capable providers. It
        # gets one native steer ring of its own (class 'urgent'); every reserved ring keeps
        # its custody, lease and unknown outcome untouched, and the gap, not-sent cooldown,
        # drain grace and waiting checks below still apply. With a steer ring already
        # reserved for this target (or on a queue-only transport), everything coalesces
        # exactly as before.
        unsteered = [t for t in urgent_ids if t not in custody['steered']]
        steer_due = bool(not queue_only and reserved and unsteered and not any(r['mode'] == 'steer' for r in reserved))
        if reserved and not steer_due:
            last = max(reserved, key=lambda r: (r['at'], r['ring']))
            # Lease times only the existing alarm; later urgency may shorten it.
            expires = last['at'] + dt.timedelta(seconds=min(last['lease'], base))
            if now < expires:
                result['reason'] = 'ring-lease-active'
                result['lease_expires'] = check.iso(expires)
                return result
            # Expired: only this lane's one reserved ring, if the ledger proves it a
            # pre-target-write, still-unclaimed G1 commission, may be invalidated, and
            # only by dispatch_lane after this lane lock is released (never nested with
            # the bridge lane). Its recorded not-sent custody frees that ring for the one
            # ordinary re-entry. Anything else keeps the alarm only.
            if (recovery is not None and len(reserved) == 1 and last['lane'] == route['key']
                    and route['provider'] == 'claude'):
                recovery.append((route, last['ring']))
                return result
            result['reason'] = 'lane-not-consuming-input'
            waiting()
            alarm.extend((route, episode, sorted(r['ring'] for r in reserved)))
            return result
        if custody['gap']:
            # Outstanding ring for this target with no live route and no committed
            # transition: fail closed. The independent watchdog keeps the deadline.
            result['reason'] = custody['gap']
            return result
        # Refusal cooldown: while this target's newest ring was refused before any
        # write, wait 60 s, or 15 min after six in a row.
        rings = sorted(custody['candidates'], key=lambda r: (r['at'], r['ring']), reverse=True)
        if rings and rings[0]['custody'] in FREED:
            streak = 0
            for r in rings:
                if r['custody'] not in FREED:
                    break
                streak += 1
            cooldown = NOT_SENT_RETRY if streak < NOT_SENT_FAST else NOT_SENT_SLOW
            if (now - rings[0]['at']).total_seconds() < cooldown:
                result['reason'] = 'not-sent-retry-cooldown'
                return result
        oldest = min(min(st.st_mtime, getattr(st, 'st_birthtime', st.st_mtime)) for _, st in pending)
        # File-time evidence of leftovers, not an authenticated/actual read time.
        # A brand-new unsteered urgent note arriving after the prior ring is not a leftover.
        unsteered_set = set(unsteered)
        unsteered_times = [(mail.identity(p.name), min(st.st_mtime, getattr(st, 'st_birthtime', st.st_mtime)))
                           for p, st in pending if mail.identity(p.name) in unsteered_set]
        watermark_time = max(t for _, t in unsteered_times) if (steer_due and unsteered_times) else oldest
        leftover = (observed['read_observed_at'] is not None and observed['drain_pending_before'] is not None
                    and watermark_time < check.instant(observed['read_observed_at']).timestamp()
                    and watermark_time <= observed['drain_pending_before'])
        if leftover and (now-check.instant(observed['read_observed_at'])).total_seconds() < DRAIN_GRACE:
            result['reason'] = 'partial-fetch-drain-grace'
            return result
        if waiting():
            result['reason'] = 'target-waiting'
            return result
        if steer_due:
            # Same canonical fetch text with the next ring number; its exact ack settles only
            # this ring. The queue ring stays reserved until its own exact ack, a proven
            # not-sent/not-started outcome or a committed transition.
            steer_token = unsteered[0]
            if observed['drain_pending_before'] is not None:
                newer = [token for token, written in unsteered_times if written > observed['drain_pending_before']]
                if newer:
                    steer_token = newer[0]
            attempt('urgent', 1, STEER_LEASE, steer_token)
            return result
        # One fetch drains all pending notes; every arrival coalesces into this ring.
        attempt('first', 1, base)
        return result


def consumption_alarm(root, now, lane, route, episode, numbers):
    """Existing deduped Oracle health note; the watchdog keeps deadline and push."""
    from mail_health import notify
    identity = 'not-consuming:' + lane + ':' + route['provider'] + ':' + str(route['generation']) + ':' + episode
    status = notify(root, identity, '# Lane not consuming input\n\nLane: ' + lane + '\nProvider: ' + route['provider']
        + '\nGeneration: ' + str(route['generation']) + '\nDoorbells ' + ', '.join(str(n) for n in numbers)
        + ' were rung and not consumed before their leases expired. Ringing has stopped for this lane'
          ' until it fetches with the doorbell command. Unread notes remain; mail check still owns'
          ' the deadline and push. Inspect the session: waiting for input, wedged or not running.\n')
    if status == 'published':
        record(root, now, lane, 'consumption-alarm', '-', {'class': 'not-consuming-input', 'provider': route['provider'],
               'generation': route['generation'], 'episode': episode, 'rings': numbers})
    return status


def dispatch(root, *, lane=None, now=None, adapter_factory=ProcessAdapter):
    root = Path(root).absolute()
    now = now or dt.datetime.now(check.UTC)
    if now.tzinfo is None:
        raise ValueError('timezone required')
    lanes = read_lanes(config.lanes(root))
    keys = [mail.key(lane)] if lane else sorted(k for k, r in lanes.items() if r['role'] != 'standby-oracle')
    result = {'ok': True, 'lanes': []}
    for key in keys:
        try:
            # A metadata table alone doesn't provision inboxes or activate standby.
            route = resolve(lanes, key)
            if not (config.inbox(root) / key).exists():
                continue
            result['lanes'].append(dispatch_lane(root, key, adapter_factory, now))
        except (OSError, ValueError, TypeError, KeyError) as exc:
            result['ok'] = False
            reason = str(exc) if isinstance(exc, ValueError) and str(exc) in ('ledger-evidence-gap', 'ring-text-limit') else 'dispatch-refused'
            result['lanes'].append({'lane': key, 'error': reason})
    try:
        from mail_metrics import aggregates
        from mail_health import notify
        summaries = aggregates(bounded_events(root))
        result['providers'] = summaries
        for provider, data in summaries.items():
            streak = data['degradation']
            if streak:
                fingerprint = digest(streak)
                outcome = notify(root, 'provider:' + provider + ':' + fingerprint,
                    '# Mail provider degradation\n\nProvider: ' + provider
                    + '\nThree consecutive ring episodes had a first attempt that ended in a process'
                      ' failure (nonzero exit, timeout or unavailable adapter). This is attempt metadata,'
                      ' not proof of failed delivery or of native consumption. Inspect the adapter;'
                      ' no reroute, retry, model change or recovery was performed.\n')
                if outcome == 'published':
                    record(root, now, config.oracle_key(), 'provider-degradation', '-',
                           {'class': 'three-firsts-process-failed', 'provider': provider, 'streak': fingerprint})
    except (OSError, ValueError, TypeError, KeyError):
        result['ok'] = False
        result['provider_summary'] = 'bounded-evidence-unavailable'
    return result


def ensure_provider(root, provider, adapter_factory=ProcessAdapter, *, now=None):
    """Dispatcher owns bounded bridge rearm requests in its existing ledger."""
    now = now or dt.datetime.now(check.UTC)
    row = {'provider': provider, 'outcome': 'unavailable', 'reason': 'unknown'}
    if provider == 'antigravity':
        return {**row,'outcome':'not-configured','reason':'agy-native-waiter-owned'}
    lanes=read_lanes(config.lanes(root))
    if 'bridge-'+provider not in lanes:
        return {**row,'outcome':'not-configured','reason':'bridge-not-configured'}
    if provider == 'claude' and os.environ.get('AO_MAIL_CLAUDE_SOCKET') != 'socket':
        return {**row,'outcome':'not-configured','reason':'socket-not-opted-in'}
    if provider == 'codex':
        route = resolve(lanes, 'bridge-codex')
        if mail.holds(root,'bridge-codex','ensure--queue.md'):
            return {**row,'reason':'bridge-held'}
        fingerprint = digest([provider, route['address'], route['generation']])
        with check.ledger_lock(root):
            events = bounded_events_unlocked(root)
            prior = [e for e in events if e['event'] == 'ensure-attempt'
                     and json.loads(e['detail']).get('bridge') == fingerprint]
            if prior and (now-check.instant(prior[-1]['at'])).total_seconds() < 3600:
                return {**row, 'outcome': 'returned-zero', 'reason': 'rearm-cooldown'}
            check.append_ledger_unlocked(root, now, 'bridge-codex', 'ensure-attempt', '-',
                json.dumps({'class':'rearm-request-reserved','provider':provider,'generation':route['generation'],'bridge':fingerprint},sort_keys=True))
    process = adapter_factory(root, provider).call('ensure', capture=True)
    data = json.loads(process.stdout)
    allowed = {'helper-running','helper-rearm-request','no-helper-required','bridge-cold','agy-rearm-held'} | TRANSPORT_REASONS
    reason = data.get('reason') if isinstance(data, dict) else None
    return {**row, 'outcome':'returned-zero' if process.returncode == 0 else 'returned-nonzero',
            'reason':reason if reason in allowed else 'unknown'}
