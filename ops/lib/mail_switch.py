"""Five-step lane switch. Checklist only; no session creation, UI or recovery."""
import mail_config as config
import argparse
import datetime as dt
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid

import mail_check as C
import mail_cli as M
import mail_lanes as L

MAX_RESULT = 1024 * 1024
TASK_CLI = os.environ.get('AO_MAIL_TASK_CLI', '')


def local_output(argv, limit=MAX_RESULT, stop_marker=None):
    """Fixed local commands only; closed stdin, bounded output and wall time."""
    import selectors
    proc = subprocess.Popen([str(a) for a in argv], stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    chunks, size = [], 0
    selector = selectors.DefaultSelector()
    selector.register(proc.stdout, selectors.EVENT_READ)
    import time
    deadline = time.monotonic() + 20
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not selector.select(remaining):
                raise ValueError('local metadata timeout')
            chunk = os.read(proc.stdout.fileno(), min(16384, limit+1))
            if not chunk:
                break
            size += len(chunk)
            if stop_marker is not None:
                prefix = b''.join(chunks) + chunk
                end = prefix.find(stop_marker)
                if end >= 0 and end + len(stop_marker) <= limit:
                    return prefix[:end+len(stop_marker)]
            if size > limit:
                raise ValueError('local metadata exceeds bound')
            chunks.append(chunk)
        if proc.wait(timeout=max(0.01, deadline-time.monotonic())):
            raise ValueError('local metadata unavailable')
        return b''.join(chunks)
    finally:
        selector.close()
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        proc.stdout.close()


def task_rows(lane, *, ready=False, task_cli=TASK_CLI):
    rows = json.loads(local_output([task_cli, 'ready' if ready else 'list', '--owner', lane, '--json']))
    if not isinstance(rows, list) or len(rows) > 10000:
        raise ValueError('invalid task metadata')
    fields = ('id', 'owner', 'status', 'claimed_by', 'claimed_at', 'hold')
    result = []
    for row in rows:
        if not isinstance(row, dict) or row.get('owner') != lane:
            raise ValueError('task owner mismatch')
        result.append({k: row.get(k) for k in fields})
    return result


def actionable_ready(rows):
    return [r for r in rows if r['status'] in ('inbox', 'open', 'working') and not r['hold']]


def working_tasks(rows, after):
    return [{k: r[k] for k in ('id', 'owner', 'status', 'claimed_at', 'claimed_by')} for r in rows if r['status'] == 'working' and not r['hold']
            and isinstance(r['claimed_at'], str)
            and C.instant(r['claimed_at']) > C.instant(after)]


def state_path(root, key):
    # Reuse switch-lane's existing resumable checklist, NOT mail lifecycle state.
    return config.inbox(root) / 'logs' / ('switch-' + M.key(key) + '.state')


def load_state(root, key):
    path = state_path(root, key)
    if not os.path.lexists(path):
        return None
    state = C.json_file(path)
    required = {'version', 'key', 'started_at', 'from', 'to', 'base_sha256', 'handoff',
                'next_action', 'old_pin', 'new_pin', 'model_readback', 'note', 'done_at', 'idle_ok', 'work'}
    if not isinstance(state, dict) or set(state) != required or state['version'] != 1 or state['key'] != key:
        raise ValueError('unsupported switch checklist; owner must retire legacy state')
    C.instant(state['started_at'])
    for k in ('from', 'to'):
        if set(state[k]) != {'provider', 'address', 'generation'}:
            raise ValueError('invalid switch route')
        if state[k]['provider'] not in L.PROVIDERS or not isinstance(state[k]['generation'], int):
            raise ValueError('invalid switch route')
    for k in ('old_pin', 'new_pin', 'model_readback'):
        if state[k] is not None:
            if set(state[k]) != {'at', 'evidence'} or not L.clean(state[k]['evidence']) or not state[k]['evidence']:
                raise ValueError('invalid pin evidence')
            C.instant(state[k]['at'])
    if state['note'] is not None:
        if set(state['note']) != {'id', 'filename', 'sent_at'} or M.identity(state['note']['filename']) != state['note']['id']:
            raise ValueError('invalid switch note')
        C.instant(state['note']['sent_at'])
    return state


def route_of(route):
    return {k: route[k] for k in ('provider', 'address', 'generation')}


def verify_handoff(home, sha):
    if not re.fullmatch('[0-9a-f]{40}', sha):
        raise ValueError('exact full handoff commit required')
    home = Path(home)
    head = local_output(['git', '-C', home, 'rev-parse', 'HEAD'], 128).decode().strip()
    if head != sha:
        raise ValueError('handoff must be current home HEAD')
    local_output(['git', '-C', home, 'diff', '--quiet', 'HEAD', '--', 'NOTES.md'], 128)
    # Read only the bounded current-state opening, never the remainder/history.
    raw = local_output(['git', '-C', home, 'show', sha + ':NOTES.md'], 8192, b'CURRENT-STATE:END')
    marker, end = b'CURRENT-STATE:BEGIN', b'CURRENT-STATE:END'
    first, last = raw.find(marker), raw.find(end)
    if first < 0 or first > 512 or last < first or last > 8192:
        raise ValueError('bounded committed current-state block required')
    return sha


def gate(root, key, target):
    # The existing gate has only these provider contracts; never invent AGY parity.
    if target not in ('claude', 'codex'):
        raise ValueError('target approvals gate unsupported')
    local_output([config.grants_command(), 'check', '--gate', key, target], 65536)


def send_switch_note(root, state, now):
    """Reserve identity/expected envelope in existing checklist before mail send."""
    note = state['note']
    lane = state['key']
    target = state['to']
    if route_of(L.resolve(L.read_lanes(config.lanes(root)), lane)) != target:
        raise ValueError('route changed before switch-in')
    with M.lane_lock(root, lane) as directory:
        archive = config.sent(root) / lane
        present = M.find(directory, note['id']) or (archive.exists() and M.find(archive, note['id']))
        if not present:
            # The identity timestamp may precede publication. Written is the
            # actual publication attempt clock; the watchdog uses untouched mtime.
            note['sent_at'] = C.iso(now)
            C.atomic_json(state_path(root, lane), state)
    body = ('You are active at generation ' + str(target['generation']) + '. Read only the governing'
            ' instructions and bounded current handoff first. Preserve every hold, grant and model.'
            '\nNext action: ' + state['next_action']
            + '\nContinue that action in this same turn. Claim its existing task using your exact active'
            ' address; do not stop after acknowledging. If no work remains, return that disposition to the Oracle.\n')
    return M.send(root, lane, config.oracle_key(), 'Switch-in', body, steer=True,
                  now=C.instant(note['sent_at']), reserved_identity=note['id'], route_claim=target)


def run_switch(root, key, target, *, address=None, apply=False, handoff=None,
               next_action=None, marks=(), now=None, tasks=task_rows, grants=gate):
    moment = (lambda: now) if now is not None else (lambda: dt.datetime.now(C.UTC))
    now = moment()
    table = config.lanes(root)
    # Serialize checklist writers on existing logs directory; route writer has its
    # own operators->lane lock order, shared with dispatch/fetch.
    M.folder(config.inbox(root) / 'logs', create=apply)
    with L.directory_lock(config.inbox(root) / 'logs'):
        raw = L.read_bytes(table)
        lanes = L.parse_lanes(raw)
        route = L.resolve(lanes, key)
        if route['role'] != 'operator':
            raise ValueError('only operator lanes switch here; Oracle holder unchanged')
        desired_address = address or route[target + '_address']
        if not desired_address:
            raise ValueError('target has no approved native address')
        state = load_state(root, key)
        if state and state['done_at'] and state['to']['provider'] == target and state['to']['address'] == desired_address:
            if route_of(route) != state['to']:
                raise ValueError('completed switch route changed')
            return {'complete': True, 'checklist': state, 'steps': ['done']*5}
        if state and state['done_at']:
            state = None  # Completed checklist is replaced only by a new approved switch.
        if state:
            if state['to']['provider'] != target or state['to']['address'] != desired_address:
                raise ValueError('different switch is open')
            if next_action and state['next_action'] != next_action:
                raise ValueError('next action differs from open switch')
        else:
            if route['provider'] == target and route['address'] == desired_address:
                raise ValueError('already routed; no adopt mode or inferred switch')
            if not next_action or not next_action.strip() or len(next_action.encode()) > 4096:
                raise ValueError('bounded next action required')
            proposed = {k: dict(v) for k, v in lanes.items()}
            proposed[key][target + '_address'] = desired_address
            proposed[key]['active_provider'] = target
            proposed[key]['generation'] += 1
            L.validate_rows(proposed.values())
            state = dict(version=1, key=key, started_at=C.iso(now), **{'from': route_of(route)},
                         to=route_of(L.resolve(proposed, key)), base_sha256=L.digest(raw),
                         handoff=None, next_action=next_action, old_pin=None, new_pin=None, model_readback=None,
                         note=None, done_at=None, idle_ok=None, work=[])
        if not apply:
            return {'complete': False, 'dry_run': True, 'checklist': state,
                    'steps': ['committed handoff + target grants', 'generation CAS',
                              'unpin old / pin new (explicit evidence)', 'mail send --steer',
                              'post-switch task claim or explicit idle-ok']}
        # Validate requested marks before any routing/publication effect.
        for mark in marks:
            kind, sep, evidence = mark.partition('=')
            if kind not in ('old-pin', 'new-pin', 'model-readback', 'idle-ok') or not sep or not evidence.strip() or len(evidence) > 1024 or not L.clean(evidence):
                raise ValueError('mark requires old-pin/new-pin/model-readback/idle-ok and bounded evidence')
            if kind == 'idle-ok' and not state['note']:
                raise ValueError('idle-ok follows switch-in publication')
        # Every mutation, including pin marks, keeps the target grants gate.
        grants(root, key, target)
        if handoff:
            if state['handoff'] and state['handoff'] != handoff:
                raise ValueError('handoff differs from checklist')
            if not state['handoff']:
                state['handoff'] = verify_handoff(route['home'], handoff)
        if not state['handoff']:
            raise ValueError('committed old-side handoff required before route publication')
        if route_of(route) == state['from']:
            verify_handoff(route['home'], state['handoff'])
            if M.holds(root, key, 'switch-in--steer.md'):
                raise ValueError('lane held; no routing or direct queue')
            C.atomic_json(state_path(root, key), state)
            proposed = {k: dict(v) for k, v in lanes.items()}
            proposed[key][target + '_address'] = state['to']['address']
            proposed[key]['active_provider'] = target
            proposed[key]['generation'] = state['to']['generation']
            L.publish_lanes(root, proposed, state['base_sha256'])
        elif route_of(route) != state['to']:
            raise ValueError('route moved outside this checklist')
        for mark in marks:
            kind, sep, evidence = mark.partition('=')
            if not sep or not evidence.strip() or len(evidence) > 1024 or not L.clean(evidence):
                raise ValueError('mark requires bounded single-line evidence')
            if kind in ('old-pin', 'new-pin', 'model-readback'):
                state[kind.replace('-', '_')] = {'at': C.iso(now), 'evidence': evidence}
            elif kind == 'idle-ok':
                if not state['note']:
                    raise ValueError('idle-ok follows switch-in publication')
                if actionable_ready(tasks(key, ready=True)) or any(r['status'] == 'working' and not r['hold'] for r in tasks(key)):
                    raise ValueError('idle-ok refused: ready or working owned tasks remain')
                state['idle_ok'] = {'at': C.iso(now), 'reason': evidence}
            else:
                raise ValueError('unknown mark; only old-pin, new-pin, model-readback, idle-ok')
        C.atomic_json(state_path(root, key), state)
        steps = ['done', 'done', 'open', 'open', 'open']
        if state['old_pin'] and state['new_pin'] and state['model_readback']:
            steps[2] = 'done'
            if not state['note']:
                token = now.strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex
                state['note'] = {'id': token, 'filename': token + '--steer.md', 'sent_at': C.iso(now)}
                C.atomic_json(state_path(root, key), state)
            # Resolve again before note placement; no adapter/native call here.
            if route_of(L.resolve(L.read_lanes(table), key)) != state['to']:
                raise ValueError('route changed before switch-in')
            send_switch_note(root, state, moment())
            steps[3] = 'done'
            archive = config.sent(root) / key
            fetched = archive.exists() and M.find(archive, state['note']['id']) is not None
            state['work'] = working_tasks(tasks(key), state['note']['sent_at']) if fetched else []
            if fetched and (state['work'] or state['idle_ok']):
                steps[4] = 'done'
                state['done_at'] = C.iso(now)
            C.atomic_json(state_path(root, key), state)
        return {'complete': bool(state['done_at']), 'checklist': state, 'steps': steps,
                'pins': {'unpin': state['from'], 'pin': state['to']},
                'evidence': 'marks attest app observations; no UI/model readback is inferred'}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('key'); p.add_argument('provider', choices=L.PROVIDERS)
    p.add_argument('--root', type=Path, default=config.root())
    p.add_argument('--address', help='already-created exact target; same provider means rollover')
    p.add_argument('--apply', action='store_true'); p.add_argument('--handoff')
    p.add_argument('--next-action'); p.add_argument('--mark', action='append', default=[])
    a = p.parse_args(argv)
    try:
        result = run_switch(a.root.absolute(), a.key, a.provider, address=a.address,
                            apply=a.apply, handoff=a.handoff, next_action=a.next_action, marks=a.mark)
        print(json.dumps(result, sort_keys=True))
        return 0 if result.get('dry_run') or result['complete'] else 3
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        print(json.dumps({'ok': False, 'error': 'switch-refused',
                          'detail': 'required guard or evidence unavailable; inspect the five-step checklist; no guard waiver'}), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
