"""Five-step lane switch with opt-in fixed Mailroom commissions; no native calls."""
import argparse
from contextlib import ExitStack
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import uuid

import mail_check as C
import mail_cli as M
import mail_config as config
import mail_lanes as L

MAX_RESULT = 1024 * 1024
TASK_CLI = os.environ.get('AO_MAIL_TASK_CLI', '')
JOURNAL_TAIL_LIMIT = 16 * 1024
LIFECYCLE_VERSIONS = (4, 5)  # 4 operator Mailroom lifecycle; 5 paired primary lifecycle
KEEPER_NOTE = 'One active Oracle: holder/session jointly match LANES; change only on human authorization.'
CREATION_FIELDS = {'address', 'home', 'role', 'model', 'effort', 'preflight', 'created', 'bootstrap_only', 'pinned'}
COMMISSION_GRANTS = ('mailroom-create-role', 'mailroom-switch-pins')


class Refused(ValueError):
    """Fixed safe CLI reason; never provider output or incidental exception text."""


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
            chunk = os.read(proc.stdout.fileno(), min(16384, limit + 1))
            if not chunk:
                break
            size += len(chunk)
            if stop_marker is not None:
                prefix = b''.join(chunks) + chunk
                end = prefix.find(stop_marker)
                if end >= 0 and end + len(stop_marker) <= limit:
                    return prefix[:end + len(stop_marker)]
            if size > limit:
                raise ValueError('local metadata exceeds bound')
            chunks.append(chunk)
        if proc.wait(timeout=max(0.01, deadline - time.monotonic())):
            raise ValueError('local metadata unavailable')
        return b''.join(chunks)
    finally:
        selector.close()
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        proc.stdout.close()


def _read_bytes(path, limit=L.MAX_TABLE):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > limit:
            raise ValueError('metadata is not a bounded regular file')
        chunks, total = [], 0
        while True:
            chunk = stream.read(16 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                raise ValueError('metadata exceeds size bound')
            chunks.append(chunk)
        data = b''.join(chunks)
        after = os.fstat(stream.fileno())
        signature = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
        if len(data) > limit or signature(before) != signature(after):
            raise ValueError('metadata changed during read')
        return data


def _resolve_task_cli(task_cli=None):
    cli = (os.environ.get('AO_MAIL_TASK_CLI') or TASK_CLI) if task_cli is None else task_cli
    if not cli:
        raise ValueError('task cli not configured')
    return cli


def task_rows(lane, *, ready=False, task_cli=None):
    cli = _resolve_task_cli(task_cli)
    rows = json.loads(local_output([cli, 'ready' if ready else 'list', '--owner', lane, '--json']))
    if not isinstance(rows, list) or len(rows) > 10000:
        raise ValueError('invalid task metadata')
    fields = ('id', 'owner', 'status', 'claimed_by', 'claimed_at', 'hold')
    result = []
    for row in rows:
        if not isinstance(row, dict) or row.get('owner') != lane:
            raise ValueError('task owner mismatch')
        result.append({k: row.get(k) for k in fields})
    return result


def release_claims(lane, by, *, task_cli=None):
    """Step 2: free the outgoing identity's claims on this lane's tasks (one audit row each).

    Idempotent: a resumed switch releases nothing new. The incoming identity can
    then claim the lane's existing work, which step 5 needs as its witness.
    """
    cli = _resolve_task_cli(task_cli)
    out = json.loads(local_output([cli, '--actor', 'switch-lane', 'unclaim', '--owner', lane,
                                   '--by', by, '--note', 'lane switch generation bump', '--json']))
    released = out.get('released') if isinstance(out, dict) else None
    if (out.get('owner') if isinstance(out, dict) else None) != lane or not isinstance(released, list) \
            or not all(isinstance(t, str) for t in released):
        raise ValueError('invalid unclaim metadata')
    return len(released)


def actionable_ready(rows):
    return [r for r in rows if r['status'] in ('inbox', 'open', 'working') and not r['hold']]


def working_tasks(rows, after):
    return [{k: r[k] for k in ('id', 'owner', 'status', 'claimed_at', 'claimed_by')} for r in rows
            if r['status'] == 'working' and not r['hold']
            and isinstance(r['claimed_at'], str)
            and C.instant(r['claimed_at']) > C.instant(after)]


# ONE keeper parser/predicate, shared with canonical fetch admission (mail_lanes).
parse_keeper = L.parse_keeper
encode_keeper = L.encode_keeper
read_keeper = L.read_keeper
keeper_matches = L.keeper_matches


def journal_tail(path):
    """Bounded final 16 KiB journal headings; never reads full history."""
    path = Path(path)
    signature = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise ValueError('journal must be a regular file')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        opened = os.fstat(stream.fileno())
        if signature(before) != signature(opened):
            raise ValueError('journal changed before bounded read')
        start = max(0, opened.st_size - JOURNAL_TAIL_LIMIT)
        stream.seek(start)
        raw = stream.read(JOURNAL_TAIL_LIMIT)
        if (len(raw) != opened.st_size - start
                or signature(os.fstat(stream.fileno())) != signature(opened)
                or signature(path.lstat()) != signature(opened)):
            raise ValueError('journal changed during bounded read')
    body = raw.split(b'\n', 1)[1] if start and b'\n' in raw else b'' if start else raw
    headings = [line[:120] for line in body.decode('utf-8').splitlines() if re.match(r'^#{2,3} ', line)][-12:]
    return {'headings': headings, 'bytes_read': len(raw), 'tail_sha256': hashlib.sha256(raw).hexdigest(),
            'coverage': 'bounded-tail' if start else 'whole-small-current-file',
            'partial': bool(start)}


def retired_path(root):
    return config.inbox(root) / 'logs' / 'retired-addresses.tsv'


def retired_rows(root):
    path = retired_path(root)
    if not os.path.lexists(path):
        return set()
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError('retired address ledger is not regular')
        raw = stream.read()
    rows = set()
    for line in raw.decode('utf-8', 'replace').splitlines():
        parts = line.split('\t')
        if len(parts) >= 2 and parts[0] in L.PROVIDERS and parts[1]:
            rows.add((parts[0], parts[1]))
    return rows


def retire_address(root, provider, address, lane, generation, now=None):
    """Append-only custody of every address a switch moved away from (idempotent).

    The switch checklist is overwritten by the next switch of the same lane, so it
    alone forgets A after A->B->C; this list never does. Caller holds the switch lock.
    """
    if provider not in L.PROVIDERS or not address or not L.clean(address) or not L.clean(lane):
        raise ValueError('invalid retired address')
    path = retired_path(root)
    M.folder(path.parent)
    if (provider, address) in retired_rows(root):
        return False
    line = '\t'.join((provider, address, lane, str(generation), C.iso(now or dt.datetime.now(C.UTC)))) + '\n'
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, line.encode('utf-8'))
        os.fsync(fd)
    finally:
        os.close(fd)
    return True


def state_path(root, key):
    # Reuse switch-lane's existing resumable checklist, NOT mail lifecycle state.
    return config.inbox(root) / 'logs' / ('switch-' + M.key(key) + '.state')


def save_state(root, state):
    if len((json.dumps(state, sort_keys=True) + '\n').encode('utf-8')) > 65536:
        raise ValueError('switch checklist exceeds its read bound')
    C.atomic_json(state_path(root, state['key']), state)


def archive_state(root, key, generation):
    """Keep an inversed checklist verbatim in a sibling that is never overwritten.

    Named by generation and content digest; an existing sibling with the same bytes
    (an interrupted earlier inverse of this same checklist) is accepted, never rewritten.
    """
    path = state_path(root, key)
    raw = _read_bytes(path, limit=65536)
    side = path.with_name('%s.inversed-%d-%s.state' % (path.stem, generation, hashlib.sha256(raw).hexdigest()[:16]))
    fd, tmp = tempfile.mkstemp(prefix='.' + side.name + '-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(tmp, side)  # atomic create-if-absent; never replaces
        except FileExistsError:
            if _read_bytes(side, limit=65536) != raw:
                raise Refused('inverse-archive-conflict') from None
        C.sync_dir(path.parent)
    finally:
        os.unlink(tmp)
    return side


def load_state(root, key):
    path = state_path(root, key)
    if not os.path.lexists(path):
        return None
    state = C.json_file(path)
    if isinstance(state, dict) and type(state.get('version')) is int and state.get('version') == 3:
        raise Refused('primary-legacy-checklist-not-migrated')
    required = {'version', 'key', 'started_at', 'from', 'to', 'base_sha256', 'handoff',
                'next_action', 'old_pin', 'new_pin', 'model_readback', 'note', 'done_at', 'idle_ok', 'work'}
    if isinstance(state, dict) and 'primary' in state:
        required.add('primary')
    if isinstance(state, dict) and state.get('version') in LIFECYCLE_VERSIONS:
        required.add('lifecycle')
    if (not isinstance(state, dict) or set(state) != required or type(state['version']) is not int
            or state['version'] not in (1, *LIFECYCLE_VERSIONS) or state['key'] != key):
        raise ValueError('unsupported switch checklist; owner must retire legacy state')
    # v1/v4 operator; v5 paired primary lifecycle. Legacy v3 keeper-last is refused above.
    if (state['version'] == 5) != ('primary' in state):
        raise Refused('switch-role-schema-mismatch')
    C.instant(state['started_at'])
    for k in ('from', 'to'):
        if not isinstance(state[k], dict) or set(state[k]) != {'provider', 'address', 'generation'}:
            raise ValueError('invalid switch route')
        if state[k]['provider'] not in L.PROVIDERS or type(state[k]['generation']) is not int:
            raise ValueError('invalid switch route')
    for k in ('old_pin', 'new_pin', 'model_readback'):
        if state[k] is not None:
            if (not isinstance(state[k], dict) or set(state[k]) != {'at', 'evidence'}
                    or not L.clean(state[k]['evidence']) or not state[k]['evidence']):
                raise ValueError('invalid pin evidence')
            C.instant(state[k]['at'])
    if state['note'] is not None:
        if (not isinstance(state['note'], dict) or set(state['note']) != {'id', 'filename', 'sent_at'}
                or M.identity(state['note']['filename']) != state['note']['id']):
            raise ValueError('invalid switch note')
        C.instant(state['note']['sent_at'])
    if 'primary' in state:
        p = state['primary']
        fields = {'proof', 'old_keeper_sha256', 'old_keeper', 'new_keeper', 'transfer', 'handoff_evidence', 'inverse'}
        if (not isinstance(p, dict) or set(p) != fields
                or not isinstance(p['old_keeper_sha256'], str)
                or not re.fullmatch('[0-9a-f]{64}', p['old_keeper_sha256'])):
            raise ValueError('invalid primary switch evidence')
        for field in ('old_keeper', 'new_keeper'):
            if p[field] is not None:
                encode_keeper(p[field])
        if p['old_keeper'] is None:
            raise ValueError('old keeper required')
        if p['inverse'] is not None or p['transfer'] is not None:
            raise Refused('invalid-lifecycle-checklist')
    if state['version'] in LIFECYCLE_VERSIONS:
        validate_lifecycle(state)
    return state


def route_of(route):
    return {k: route[k] for k in ('provider', 'address', 'generation')}


def lifecycle_binding(state):
    return {k: state[k] for k in ('key', 'started_at', 'from', 'to')}


def validate_lifecycle(state):
    lc = state['lifecycle']
    paired = state['version'] == 5
    fields = {'plan', 'requests', 'executor'} | ({'pair'} if paired else set())
    if (not isinstance(lc, dict) or set(lc) != fields or not isinstance(lc['requests'], list)
            or len(lc['requests']) > 3 or (lc['plan'] is None) != (lc['executor'] is None)):
        raise Refused('invalid-lifecycle-checklist')
    if paired:
        if state['primary']['inverse'] is not None:
            raise Refused('invalid-lifecycle-checklist')
        pair = lc['pair']
        if pair is not None and (
                not isinstance(pair, dict) or set(pair) != {'route_sha256', 'keeper_sha256'}
                or not all(isinstance(v, str) and re.fullmatch('[0-9a-f]{64}', v) for v in pair.values())
                or state['note'] is None or state['primary']['new_keeper'] is None
                or L.digest(encode_keeper(state['primary']['new_keeper'])) != pair['keeper_sha256']):
            raise Refused('invalid-paired-intent')
    if lc['executor'] is not None:
        record = lc['executor']
        if not isinstance(record, dict) or set(record) != {'identity', 'oracle', 'keeper_sha256'}:
            raise Refused('invalid-lifecycle-executor')
        executor_identity(record['identity'])
        if (not isinstance(record['oracle'], dict) or set(record['oracle']) != {'provider', 'address', 'generation'}
                or record['oracle']['provider'] not in L.PROVIDERS
                or not L.clean(record['oracle']['address']) or not record['oracle']['address']
                or type(record['oracle']['generation']) is not int or record['oracle']['generation'] < 1
                or not isinstance(record['keeper_sha256'], str) or not re.fullmatch('[0-9a-f]{64}', record['keeper_sha256'])):
            raise Refused('invalid-lifecycle-executor')
    seen = set()
    for request in lc['requests']:
        if not isinstance(request, dict) or not isinstance(request.get('actor'), dict) or not isinstance(request.get('binding'), dict):
            raise Refused('invalid-lifecycle-request')
        actor, binding = request['actor'], request['binding']
        if (set(actor) != {'provider', 'address', 'generation'} or actor['provider'] not in L.PROVIDERS
                or not L.clean(actor['address']) or not actor['address'] or type(actor['generation']) is not int or actor['generation'] < 1
                or set(binding) != {'key', 'started_at', 'from', 'to'}):
            raise Refused('invalid-lifecycle-binding')
        if (set(request) != {'note', 'bridge', 'actor', 'stage', 'binding', 'publication', 'result'}
                or request['stage'] not in ('create', 'pins') or request['publication'] not in ('reserved', 'unknown', 'published', 'blocked')
                or request['bridge'] != 'bridge-' + request['actor']['provider']
                or request['binding']['key'] != state['key'] or request['binding']['started_at'] != state['started_at']
                or request['binding']['from'] != state['from']):
            raise Refused('invalid-lifecycle-request')
        if request['stage'] == 'pins' and binding != lifecycle_binding(state):
            raise Refused('stale-lifecycle-pin-binding')
        if request['stage'] == 'create' and (lc['plan'] is None or binding['to'] != dict(state['to'], address='')):
            raise Refused('invalid-lifecycle-creation-binding')
        if (request['bridge'], request['stage']) in seen:
            raise Refused('duplicate-lifecycle-stage')
        seen.add((request['bridge'], request['stage']))
        note = request['note']
        if not isinstance(note, dict) or set(note) != {'id', 'filename', 'sent_at'} or M.identity(note['filename']) != note['id']:
            raise Refused('invalid-lifecycle-note')
        C.instant(note['sent_at'])
        if request['result'] is not None:
            validate_terminal(request, request['result'])


def lifecycle_plan(plan, route, target, handoff):
    fields = {'key', 'role', 'home', 'provider', 'model', 'effort', 'handoff', 'settled', 'custody'}
    if (not isinstance(plan, dict) or set(plan) != fields
            or any(plan[k] != route[k] for k in ('key', 'role', 'home'))
            or plan['provider'] != target or plan['handoff'] != handoff or plan['settled'] is not True
            or any(not L.clean(plan[k]) or not plan[k] or len(plan[k]) > 512 for k in ('model', 'effort', 'custody'))):
        raise Refused('approved-creation-plan-required')
    # Owner-selected approved-plan preimage, never approval from a file.
    return dict(plan)


def executor_identity(executor):
    """Explicit designated lifecycle executor: exact identity plus bounded REFERENCE
    to the original human authorization. Not native authentication or approval."""
    if (not isinstance(executor, dict) or set(executor) != {'provider', 'address', 'authorization'}
            or executor['provider'] not in L.PROVIDERS
            or any(not L.clean(executor[k]) or not executor[k] for k in ('address', 'authorization'))
            or len(executor['address']) > 512 or len(executor['authorization'].encode('utf-8')) > 1024):
        raise Refused('designated-lifecycle-executor-required')
    return dict(executor)


def designate_executor(root, lanes, executor):
    """Record executor with the CURRENT jointly matching holder and keeper digest.

    The designation never elects a holder or edits LANES/keeper. It only lets the
    same executor continue this same recorded pre-CAS creation stage under the
    original authorization. Its invocation ends at creation RETURNED; a separate
    ordinary owner controller invocation continues.
    """
    identity = executor_identity(executor)
    if any(identity['address'] == row[identity['provider'] + '_address']
           for row in lanes.values() if row['role'] == 'bridge'):
        raise Refused('mailroom-cannot-be-lifecycle-executor')
    try:
        holder = L.resolve(lanes, config.oracle_key())
        _, keeper_sha = read_keeper(root)
    except (OSError, ValueError, UnicodeError):
        raise Refused('lifecycle-holder-mismatch') from None
    if holder['role'] != 'oracle' or not keeper_matches(root, holder):
        raise Refused('lifecycle-holder-mismatch')
    return {'identity': identity, 'oracle': route_of(holder), 'keeper_sha256': keeper_sha}


def designated_continuation(root, lanes, state, executor):
    """Only the exact recorded executor continues the open pre-CAS creation stage,
    and only while the original holder/keeper context is byte-for-byte unchanged."""
    record = state['lifecycle']['executor']
    if executor != record['identity']:
        raise Refused('lifecycle-executor-mismatch')
    try:
        _, keeper_sha = read_keeper(root)
        holder = route_of(L.resolve(lanes, config.oracle_key()))
    except (OSError, ValueError, UnicodeError):
        raise Refused('lifecycle-authorization-context-changed') from None
    if keeper_sha != record['keeper_sha256'] or holder != record['oracle']:
        raise Refused('lifecycle-authorization-context-changed')


def commission_grant(root, bridge, grant):
    """Read-only commission applicability hook; defaults UNAVAILABLE/BLOCKED.

    Supplies commission applicability data ONLY, never native authority.
    Configured via profile `x_mail_grant_reader` -> `AO_MAIL_GRANT_READER`.
    Invoked directly without shell evaluation with exact `--root`, `--bridge`,
    `--grant` arguments; expects bounded JSON `{"applicable": true|false}`.
    """
    L.safe_key(bridge)
    if not bridge.startswith('bridge-') or grant not in COMMISSION_GRANTS:
        raise ValueError('invalid commission grant query')
    cmd = config.grant_reader_command()
    if cmd is None:
        raise ValueError('grant-reader-unconfigured')
    M.folder(cmd.parent)
    C.regular(cmd)
    try:
        raw = local_output([cmd, '--root', str(root), '--bridge', bridge, '--grant', grant], limit=4096)
    except subprocess.SubprocessError:
        raise ValueError('grant-reader-unavailable') from None
    try:
        data = json.loads(raw.decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
        raise ValueError('grant-reader-invalid-json') from None
    if (not isinstance(data, dict) or not set(data) <= {'applicable', 'bridge', 'grant', 'reason'}
            or 'applicable' not in data or type(data['applicable']) is not bool):
        raise ValueError('grant-reader-invalid-shape')
    if 'bridge' in data and data['bridge'] != bridge:
        raise ValueError('grant-reader-bridge-mismatch')
    if 'grant' in data and data['grant'] != grant:
        raise ValueError('grant-reader-grant-mismatch')
    return data['applicable']


def commission(root, state, lanes, provider, stage, now, grant_reader):
    lc = state['lifecycle']
    bridge = 'bridge-' + provider
    if state['version'] == 5 and stage == 'pins':
        # Phase 4 only: the NEW Oracle jointly matches LANES+keeper, so this
        # request and its result route to it. Never the old holder.
        holder = L.resolve(lanes, state['key'])
        if route_of(holder) != state['to'] or not keeper_matches(root, holder):
            raise Refused('pins-require-joint-new-oracle')
    request = next((r for r in lc['requests'] if r['bridge'] == bridge and r['stage'] == stage), None)
    if request is None:
        actor = L.resolve(lanes, bridge)
        if actor['role'] != 'bridge' or actor['provider'] != provider:
            raise Refused('mailroom-role-unavailable')
        holder = L.resolve(lanes, config.oracle_key())
        if holder['role'] != 'oracle' or not keeper_matches(root, holder):
            raise Refused('lifecycle-holder-mismatch')
        reserved = {'note': None}
        reserve_note(reserved, now)
        request = dict(note=reserved['note'], bridge=bridge, actor=route_of(actor), stage=stage,
                       binding=json.loads(json.dumps(lifecycle_binding(state))), publication='reserved', result=None)
        lc['requests'].append(request)
        save_state(root, state)  # reserve identity before any publication
    if request['result'] is not None:
        return request
    grant = 'mailroom-create-role' if stage == 'create' else 'mailroom-switch-pins'
    if request['publication'] == 'blocked':
        return request
    try:
        if route_of(L.resolve(lanes, bridge)) != request['actor'] or not grant_reader(root, bridge, grant):
            raise ValueError('grant-or-actor-unavailable')
    except (OSError, ValueError, subprocess.SubprocessError):
        request['publication'] = 'blocked'
        request['result'] = terminal(request, 'BLOCKED', 'grant-or-actor-unavailable', {})
        save_state(root, state)
        return request
    note = request['note']
    directory, archive = config.inbox(root) / bridge, config.sent(root) / bridge
    present = (directory.exists() and M.find(directory, note['id'])) or (archive.exists() and M.find(archive, note['id']))
    # Recover exact published envelopes; an unknown missing envelope is NEVER replayed.
    if request['publication'] != 'reserved' and not present:
        return request
    if M.holds(root, state['key'], 'switch-in--steer.md') or M.holds(root, bridge, note['filename']):
        raise Refused('lifecycle-commission-held')
    request['publication'] = 'unknown'
    save_state(root, state)
    M.send(root, bridge, config.oracle_key(), state['key'] + '-lifecycle', grant + '\n' + state['key'] + '\n',
           steer=True, now=C.instant(note['sent_at']), reserved_identity=note['id'], route_claim=request['actor'])
    request['publication'] = 'published'
    save_state(root, state)
    return request


def terminal(request, status, reason, readback):
    return dict(request_id=request['note']['id'], **request['binding'], actor=request['actor'],
                stage=request['stage'], status=status, reason=reason, readback=readback)


def validate_terminal(request, result):
    fields = {'request_id', 'key', 'started_at', 'from', 'to', 'actor', 'stage', 'status', 'reason', 'readback'}
    if (not isinstance(result, dict) or set(result) != fields
            or result['request_id'] != request['note']['id']
            or any(result[k] != request['binding'][k] for k in ('key', 'started_at', 'from', 'to'))
            or result['actor'] != request['actor'] or result['stage'] != request['stage']
            or result['status'] not in ('RETURNED', 'BLOCKED', 'UNKNOWN')
            or not L.clean(result['reason']) or not result['reason'] or len(result['reason']) > 256
            or not isinstance(result['readback'], dict)):
        raise Refused('lifecycle-result-binding-refused')
    if len(json.dumps(result).encode('utf-8')) > 8192:
        raise Refused('lifecycle-result-over-bound')


def accept_terminal(state, result, verified):
    if not isinstance(result, dict):
        raise Refused('lifecycle-result-binding-refused')
    request = next((r for r in state['lifecycle']['requests'] if r['note']['id'] == result.get('request_id')), None)
    if request is None or request['result'] is not None:
        raise Refused('unknown-or-duplicate-lifecycle-result')
    validate_terminal(request, result)
    # Cooperative correlation is not native identity/authentication. The owning
    # controller must independently verify native readback before RETURNED closes.
    if result['status'] == 'RETURNED' and (verified is None or verified(request, result) is not True):
        raise Refused('owner-verified-native-readback-required')
    if result['status'] == 'RETURNED':
        actual = result['readback']
        if request['stage'] == 'create':
            creation_readback(actual, state['lifecycle']['plan'])
        else:
            provider = request['actor']['provider']
            expected = {side for side in ('from', 'to') if state[side]['provider'] == provider}
            if set(actual) != expected:
                raise Refused('pin-readback-shape-refused')
            for side in expected:
                proof = actual[side]
                fields = {'address', 'pinned'} | ({'archived', 'enumeration_complete'} if side == 'from' else set())
                if (not isinstance(proof, dict) or set(proof) != fields or proof['address'] != state[side]['address']
                        or proof['pinned'] is not (side == 'to')
                        or (side == 'from' and (proof['archived'] is not True or proof['enumeration_complete'] is not True))):
                    raise Refused('native-pin-archive-readback-required')
    request['result'] = json.loads(json.dumps(result))


def lifecycle_done(state):
    return all(r['result'] is not None and r['result']['status'] == 'RETURNED'
               for r in state['lifecycle']['requests'] if r['stage'] == 'pins')


def creation_readback(actual, plan):
    """Exact creation readback. `pinned` is the truthfully OBSERVED pin state, never
    a default. Operator creation keeps its approved name/pin-at-creation sequence
    (pinned true). Primary creation is name/bootstrap/readback ONLY: the new
    Oracle's pin happens solely in phase 4 (after joint-new route/keeper, first
    fetch and claim), so a primary creation must report pinned exactly false; a
    pre-CAS primary pin is refused, not accepted, unpinned or replayed here."""
    if (not isinstance(actual, dict) or set(actual) != CREATION_FIELDS
            or any(actual[k] != plan[k] for k in ('home', 'role', 'model', 'effort'))
            or any(actual[k] is not True for k in ('preflight', 'created', 'bootstrap_only'))
            or type(actual['pinned']) is not bool
            or not L.clean(actual['address']) or not actual['address']):
        raise Refused('fresh-native-creation-readback-required')
    if plan['role'] == 'oracle':
        if actual['pinned'] is not False:
            raise Refused('primary-creation-pin-precedes-post-claim-stage')
    elif actual['pinned'] is not True:
        raise Refused('fresh-native-creation-readback-required')


def creation_returned(state):
    """The pre-CAS creation stage is closed by an accepted RETURNED result."""
    request = next((r for r in state['lifecycle']['requests'] if r['stage'] == 'create'), None)
    return bool(request and request['result'] is not None and request['result']['status'] == 'RETURNED')


def creation_address(state, lanes):
    request = next(r for r in state['lifecycle']['requests'] if r['stage'] == 'create')
    result = request['result']
    if result is None or result['status'] != 'RETURNED':
        return None
    actual, plan = result['readback'], state['lifecycle']['plan']
    creation_readback(actual, plan)
    if any(actual['address'] == row[plan['provider'] + '_address'] for row in lanes.values()):
        raise Refused('fresh-native-creation-readback-required')
    return actual['address']


def verify_handoff(home, sha, *, primary=False):
    if not re.fullmatch('[0-9a-f]{40}', sha):
        raise ValueError('exact full handoff commit required')
    home = Path(home)
    head = local_output(['git', '-C', home, 'rev-parse', 'HEAD'], 128).decode().strip()
    if head != sha:
        raise ValueError('handoff must be current home HEAD')
    if primary:
        return verify_primary_documents(home, sha)
    local_output(['git', '-C', home, 'diff', '--quiet', '--no-ext-diff', '--no-textconv', 'HEAD', '--', 'NOTES.md'], 128)
    # Read only the bounded current-state opening, never the remainder/history.
    raw = local_output(['git', '-C', home, 'show', sha + ':NOTES.md'], 8192, b'CURRENT-STATE:END')
    marker, end = b'CURRENT-STATE:BEGIN', b'CURRENT-STATE:END'
    first, last = raw.find(marker), raw.find(end)
    if first < 0 or first > 512 or last < first or last > 8192:
        raise ValueError('bounded committed current-state block required')
    return sha


def verify_primary_documents(home, sha):
    """Fixed existing Oracle home surfaces, not operator NOTES or a new store.

    Git supplies current commit/blob metadata. Only small governing/current
    documents (config.primary_documents()) are shown; the large journal uses
    the bounded 16 KiB tail. No provider call, raw task DB, hook execution or
    full journal read.
    """
    docs = config.primary_documents()
    paths = [*docs, 'JOURNAL.md']
    local_output(['git', '-C', home, 'diff', '--quiet', '--no-ext-diff', '--no-textconv', sha, '--', *paths], 128)
    result = {'commit': sha, 'documents': {}, 'journal': None}
    for name in paths:
        line = local_output(['git', '-C', home, 'ls-tree', '-z', sha, '--', name], 1024)
        metadata, sep, path = line.rstrip(b'\0').partition(b'\t')
        parts = metadata.split()
        if (not sep or path.decode('utf-8') != name or len(parts) != 3
                or parts[0] not in (b'100644', b'100755') or parts[1] != b'blob'):
            raise ValueError('required primary checkpoint document missing or not regular')
        # Refuse a symlink/replacement in the current tree as well.
        C.regular(Path(home) / name)
        if name == 'JOURNAL.md':
            tail = journal_tail(Path(home) / name)
            result['journal'] = {k: tail[k] for k in ('bytes_read', 'tail_sha256', 'coverage', 'partial')}
            result['journal']['blob'] = parts[2].decode('utf-8')
        else:
            raw = local_output(['git', '-C', home, 'show', sha + ':' + name], docs[name])
            result['documents'][name] = {'blob': parts[2].decode('utf-8'), 'bytes': len(raw), 'sha256': L.digest(raw)}
    if local_output(['git', '-C', home, 'rev-parse', 'HEAD'], 128).decode().strip() != sha:
        raise ValueError('primary checkpoint changed during verification')
    local_output(['git', '-C', home, 'diff', '--quiet', '--no-ext-diff', '--no-textconv', sha, '--', *paths], 128)
    return result


def gate(root, key, target, *, target_route=None):
    # Antigravity native approvals gate remains deliberately unsupported here.
    if target not in ('claude', 'codex'):
        raise Refused('target approvals gate unsupported')
    route = L.resolve(L.read_lanes(config.lanes(root)), key)
    if route['role'] == 'oracle':
        # Primary requires its own current native-projection contract; never
        # downgrade primary to an ordinary operator grants check by assumption.
        primary_cmd = config.primary_gate_command()
        if primary_cmd is None:
            raise Refused('primary-policy-contract-unsupported')
        try:
            M.folder(primary_cmd.parent)
            C.regular(primary_cmd)
            if route['home'] != str(root):
                raise ValueError('unsupported primary role contract')
            agents = _read_bytes(Path(route['home']) / 'AGENTS.md', 32768).decode('utf-8')
            if '<!-- GRANTS:BEGIN ' not in agents or '<!-- GRANTS:END -->' not in agents:
                raise ValueError('primary trusted grants block unavailable')
            if target == 'codex':
                codex_cfg = _read_bytes(Path(route['home']) / '.codex/config.toml', 65536).decode('utf-8')
                has_digest = bool(re.search(
                    r'^# lane=' + re.escape(key) + r' policy_sha256=[0-9a-f]{64} baseline_sha256=[0-9a-f]{64} ',
                    codex_cfg, re.M))
                has_managed = '# >>> transmogrify grants:' in codex_cfg
                if not (has_digest or has_managed):
                    raise ValueError('primary policy metadata unavailable')
        except (OSError, ValueError, UnicodeError):
            raise Refused('primary-policy-contract-unavailable') from None
        # File preconditions do NOT prove acceptance; the configured read-only
        # checker must prove current rendered/resolved primary projection.
        local_output([primary_cmd, '--gate', key, target], 65536)
        return
    local_output([config.grants_command(), 'check', '--gate', key, target], 65536)


def target_gate(grants, root, state):
    if grants is gate:
        gate(root, state['key'], state['to']['provider'], target_route=state['to'])
    else:
        grants(root, state['key'], state['to']['provider'])


def primary_proof(proof, home, target):
    """Bounded owner evidence REFERENCES, not authorization or native attestation."""
    fields = {'authorization', 'quiescence', 'target'}
    if not isinstance(proof, dict) or set(proof) != fields:
        raise Refused('primary-evidence-fields')
    for key in fields - {'target'}:
        value = proof[key]
        if not isinstance(value, str) or not value or not L.clean(value) or len(value.encode('utf-8')) > 1024:
            raise Refused('primary-evidence-text')
    if proof['target'] != {'home': home, 'provider': target['provider'], 'address': target['address']}:
        raise Refused('primary-evidence-target-mismatch')
    return proof


def keeper_phase(root, state):
    _, sha = read_keeper(root)
    p = state['primary']
    if sha == p['old_keeper_sha256']:
        return 'old'
    if p['new_keeper'] is not None and sha == L.digest(encode_keeper(p['new_keeper'])):
        return 'new'
    raise ValueError('keeper moved outside this checklist')


def primary_checkpoint(home, sha, key, tasks):
    evidence = verify_handoff(home, sha, primary=True)
    # Existing task DB remains authoritative. Keep only metadata digest/counts,
    # not a second task store, raw task bodies or an inferred worker settlement.
    rows = tasks(key)
    evidence['tasks'] = {'count': len(rows), 'sha256': L.digest(json.dumps(rows, sort_keys=True).encode('utf-8')),
                         'working': sum(r['status'] == 'working' for r in rows),
                         'held': sum(bool(r['hold']) for r in rows)}
    return evidence


def _plan_primary_route(lanes, key, target, address):
    old = lanes[key]
    if old['role'] != 'oracle':
        raise ValueError('primary route planner requires primary role')
    proposed = {k: dict(v) for k, v in lanes.items()}
    new = proposed[key]
    new[target + '_address'] = address
    new['active_provider'] = target
    new['generation'] += 1
    L.validate_rows(proposed.values())
    return proposed


def _publish_primary_lanes(root, proposed, expected_sha256, *, expected_keeper, complete=None):
    """Paired primary route CAS + adjacent keeper completion under shared locks.

    Holds table.parent (+ keeper.parent if distinct) then lane inbox lock so
    LANES.tsv rename and ORACLE-LOCK rename execute back-to-back with no
    intervening commission, switch-in, claim release, retirement or task write.
    """
    root = Path(root)
    table = config.lanes(root)
    lock = config.keeper(root)
    proposed = L.validate_rows(proposed.values())
    data = L.encode_lanes(proposed)
    with ExitStack() as stack:
        stack.enter_context(L.directory_lock(table.parent))
        if lock.parent.resolve() != table.parent.resolve():
            stack.enter_context(L.directory_lock(lock.parent))
        before = L.read_bytes(table)
        if L.digest(before) != expected_sha256:
            raise ValueError('stale lane table; regenerate the plan')
        current = L.parse_lanes(before)
        if set(current) != set(proposed):
            raise ValueError('routing writer cannot add or remove identities')
        changed = [k for k in current if current[k] != proposed[k]]
        primaries = [k for k in changed if current[k]['role'] == 'oracle']
        if len(primaries) != 1 or len(changed) != 1 or expected_keeper is None:
            raise ValueError('primary route requires exact single-primary keeper CAS')
        pkey = primaries[0]
        old, new = current[pkey], proposed[pkey]
        if any(old[f] != new[f] for f in ('key', 'name', 'home', 'role')):
            raise ValueError('routing writer cannot change lane ownership or role')
        if new['generation'] != old['generation'] + 1:
            raise ValueError('route change requires exactly one generation increment')
        if all(old[f] == new[f] for f in L.FIELDS if f != 'generation'):
            raise ValueError('generation-only update is not a route change')
        _, keeper_sha = read_keeper(root)
        if keeper_sha != expected_keeper or not keeper_matches(root, L.resolve(current, pkey)):
            raise ValueError('Oracle keeper changed before route publication')
        stack.enter_context(L.directory_lock(config.inbox(root) / pkey))
        if L.read_bytes(table) != before:
            raise ValueError('lane table changed while waiting for fetch')
        if read_keeper(root)[1] != expected_keeper:
            raise ValueError('Oracle keeper changed while waiting for fetch')
        tmp = None
        try:
            fd, tmp = tempfile.mkstemp(prefix='.LANES-', dir=table.parent)
            with os.fdopen(fd, 'wb') as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, table)
            tmp = None
            fd = os.open(table.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            if L.read_bytes(table) != data:
                raise ValueError('lane publication readback mismatch')
            if complete is not None:
                complete()
        finally:
            if tmp is not None:
                os.unlink(tmp)
        return {'changed': sorted(changed), 'sha256': L.digest(data), 'readback': True}


def finish_keeper(root, state, now, grants):
    # Read-only policy checker runs BEFORE flocks; it may use its own helpers.
    target_gate(grants, root, state)
    table = config.lanes(root)
    lock = config.keeper(root)
    with ExitStack() as stack:
        stack.enter_context(L.directory_lock(table.parent))
        if lock.parent.resolve() != table.parent.resolve():
            stack.enter_context(L.directory_lock(lock.parent))
        stack.enter_context(M.lane_lock(root, state['key']))
        _commit_keeper_locked(root, state, now)


def keeper_intent(state, since):
    return dict(state['primary']['old_keeper'], holder=state['to']['provider'],
                session=state['to']['address'], since=since, note=KEEPER_NOTE)


def approved_creation_matches(state):
    """Recorded RETURNED creation names exactly the routed target (no freshness
    re-scan: after the route CAS the created address is legitimately in LANES)."""
    request = next((r for r in state['lifecycle']['requests'] if r['stage'] == 'create'), None)
    result = request and request['result']
    return bool(result and result['status'] == 'RETURNED'
                and result['readback'].get('address') == state['to']['address']
                and state['lifecycle']['plan']['provider'] == state['to']['provider'])


def prepare_pair(root, state, proposed, now):
    """Phase-2 intent BEFORE any route effect: stable switch-in identity, exact
    keeper bytes and exact post-CAS LANES digest. Resume reuses, never re-derives."""
    p, lc = state['primary'], state['lifecycle']
    if p['new_keeper'] is None:
        p['new_keeper'] = keeper_intent(state, C.iso(now))
    elif p['new_keeper'] != keeper_intent(state, p['new_keeper']['since']):
        raise Refused('paired-keeper-intent-differs')
    pair = {'route_sha256': L.digest(L.encode_lanes(proposed)),
            'keeper_sha256': L.digest(encode_keeper(p['new_keeper']))}
    if lc['pair'] not in (None, pair):
        raise Refused('paired-intent-differs-from-checklist')
    lc['pair'] = pair
    reserve_note(state, now)
    save_state(root, state)


def _paired_keeper_gate(root, state, lanes_raw):
    """v5 predicate: exact recorded intent and preimages, switch-in NOT yet published.

    Stated limitation: if any unrelated LANES row changes during the narrow crash
    gap between LANES.tsv rename and ORACLE-LOCK rename, the strict LANES digest
    fails closed (`paired-route-preimage-changed`) for explicit owner recovery.
    """
    key, p, lc, note = state['key'], state['primary'], state['lifecycle'], state['note']
    pair = lc['pair']
    if pair is None or p['new_keeper'] is None or note is None or not state['handoff'] or p['handoff_evidence'] is None:
        raise Refused('paired-keeper-intent-missing')
    if (L.digest(encode_keeper(p['new_keeper'])) != pair['keeper_sha256']
            or p['new_keeper'] != keeper_intent(state, p['new_keeper']['since'])):
        raise Refused('paired-keeper-intent-differs')
    if L.digest(lanes_raw) != pair['route_sha256']:
        raise Refused('paired-route-preimage-changed')
    if lc['plan'] is not None and not approved_creation_matches(state):
        raise Refused('approved-creation-plan-required')
    if M.holds(root, key, note['filename']):
        raise Refused('paired-keeper-lane-held')
    archive = config.sent(root) / key
    if M.find(M.folder(config.inbox(root) / key), note['id']) or (archive.exists() and M.find(archive, note['id'])):
        raise Refused('switch-in-published-before-paired-keeper')
    return pair['route_sha256']


def _commit_keeper_locked(root, state, now):
    """The ONE keeper writer; caller already holds operators + affected inbox locks."""
    key, p = state['key'], state['primary']
    M.folder(config.inbox(root) / key)
    lanes_raw = L.read_bytes(config.lanes(root))
    lanes = L.parse_lanes(lanes_raw)
    route = L.resolve(lanes, key)
    if route['role'] != 'oracle' or route_of(route) != state['to']:
        raise ValueError('primary route changed before keeper publication')
    primary_proof(p['proof'], route['home'], state['to'])
    phase = keeper_phase(root, state)
    if phase == 'new':
        return
    if state['version'] != 5:
        raise Refused('primary-legacy-checklist-not-migrated')
    # Same transaction step as the route CAS (or exact resume of it).
    _write_keeper(root, state, _paired_keeper_gate(root, state, lanes_raw))


def _write_keeper(root, state, route_sha256):
    key = state['key']
    data = encode_keeper(state['primary']['new_keeper'])
    lock = config.keeper(root)
    M.folder(lock.parent)
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(prefix='.ORACLE-', dir=lock.parent)
        with os.fdopen(fd, 'wb') as stream:
            os.fchmod(stream.fileno(), C.regular(lock).st_mode & 0o777)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        raw = L.read_bytes(config.lanes(root))
        current = L.parse_lanes(raw)
        if (keeper_phase(root, state) != 'old'
                or route_of(L.resolve(current, key)) != state['to']
                or (route_sha256 is not None and L.digest(raw) != route_sha256)):
            raise ValueError('primary preimage changed before keeper rename')
        os.replace(tmp, lock)
        tmp = None
        fd = os.open(lock.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        if keeper_phase(root, state) != 'new':
            raise ValueError('keeper publication readback mismatch')
    finally:
        if tmp is not None:
            os.unlink(tmp)


def reserve_note(state, now):
    if state['note'] is None:
        token = now.strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex
        state['note'] = {'id': token, 'filename': token + '--steer.md', 'sent_at': C.iso(now)}


def note_fetched(root, state):
    """Actual first fetch = the exact reserved envelope is filed; never inferred
    from a successful send or transport exit status."""
    archive = config.sent(root) / state['key']
    return bool(state['note'] and archive.exists() and M.find(archive, state['note']['id']) is not None)


def idle_ready(root, state):
    return note_fetched(root, state) if state['version'] == 5 else bool(state['note'])


def send_switch_note(root, state, now):
    """Reserve identity/expected envelope in existing checklist before mail send."""
    note = state['note']
    lane = state['key']
    target = state['to']
    with M.lane_lock(root, lane) as directory:
        route = L.resolve(L.read_lanes(config.lanes(root)), lane)
        if route_of(route) != target:
            raise Refused('switch-route-changed-before-note')
        if state['version'] == 5 and not keeper_matches(root, route):
            # Phase 3 publishes switch-in ONLY after the paired joint new match.
            raise Refused('switch-in-requires-joint-new-match')
        archive = config.sent(root) / lane
        present = M.find(directory, note['id']) or (archive.exists() and M.find(archive, note['id']))
        if not present:
            # The identity timestamp may precede publication. Written is the
            # actual publication attempt clock; the watchdog uses untouched mtime.
            note['sent_at'] = C.iso(now)
            save_state(root, state)
    legacy = ('Ordinary switch-in data; act only if your actual active provider/address/gen matches '
              + target['provider'] + '/' + target['address'] + '/' + str(target['generation'])
              + '. Read only the governing instructions and bounded current handoff first.'
              ' Preserve every hold, grant and model.'
              '\nNext action: ' + state['next_action']
              + '\nContinue that action in this same turn. Claim its existing task using your exact active'
              ' address; do not stop after acknowledging. If no work remains, return that disposition to the Oracle.\n')
    # Header-only Oracle fetch shows just these three lines, so they carry the
    # COMPLETE next action; the full original data body follows unchanged.
    body = '\n'.join(switch_in_headers(config.oracle_key(), lane, target, state['next_action'],
                                       keeper=state['version'] == 5)) + '\n' + legacy
    send = lambda text: M.send(root, lane, config.oracle_key(), 'Switch-in', text, steer=True,
                               now=C.instant(note['sent_at']), reserved_identity=note['id'], route_claim=target)
    try:
        return send(body)
    except ValueError as error:
        # Exact replay of a switch-in published before the header format. The
        # Oracle lane fetches headers only, so its legacy envelope never counts.
        if str(error) != 'reserved identity collision' or lane == config.oracle_key():
            raise
        return send(legacy)


def switch_in_headers(sender, lane, target, next_action, *, keeper=False):
    """Standard KIT K-09 header lines; next action as one lossless ASCII JSON
    string (no line separators). Library-only: may exceed the operator CLI size."""
    route = target['provider'] + '/' + target['address'] + '/' + str(target['generation'])
    lines = [sender + ' → ' + lane + ': Switch-in; next action (JSON string): ' + json.dumps(next_action),
             'Needs: none',
             'Stage: requested — seen: ' + ('route and keeper matched ' if keeper else 'route matched ')
             + json.dumps(route)]
    M.note_headers(lines)
    if len('\n'.join(lines).encode()) + 1024 + len(sender.encode()) > M.PREVIEW_MAX:
        raise Refused('switch-in-header-exceeds-preview-bound')
    return lines


def run_switch(root, key, target, *, address=None, apply=False, handoff=None,
               next_action=None, marks=(), now=None, tasks=task_rows, grants=gate,
               primary_evidence=None, release=None, mailrooms=False, create_plan=None,
               mailroom_result=None, verify_result=None, grant_reader=commission_grant,
               executor=None, inverse=False):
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
        if route['role'] not in ('operator', 'oracle'):
            raise ValueError('standby and bridge roles never switch or activate here')
        primary = route['role'] == 'oracle'
        state = load_state(root, key)
        lifecycle_open = bool(state and state['version'] in LIFECYCLE_VERSIONS and not state['done_at'])
        if primary and not (mailrooms or create_plan is not None or lifecycle_open):
            raise Refused('only operator lanes switch here without mailrooms lifecycle; Oracle holder unchanged')
        if primary and key != config.oracle_key():
            raise Refused('primary-oracle-key-mismatch')
        inversed = None
        if inverse:
            # Explicit inverse of an open non-primary switch: keep the prior checklist
            # verbatim, then close it (pre-CAS) or start the reverse switch through the
            # unchanged new-switch path and its guards (post-CAS). Notes/holds untouched.
            if primary or (state and state['version'] == 5):
                raise Refused('primary-switch-inverse-refused')
            if state is None or state['done_at']:
                raise Refused('no-open-switch-to-inverse')
            if create_plan is not None or executor is not None or mailroom_result is not None:
                raise Refused('inverse-takes-no-lifecycle-input')
            if target != state['from']['provider'] or (address or route[target + '_address']) != state['from']['address']:
                raise Refused('inverse-target-mismatch')
            if any(r['result']['status'] == 'UNKNOWN' if r['result'] else r['publication'] in ('published', 'unknown')
                   for r in state.get('lifecycle', {}).get('requests', [])):
                raise Refused('inverse-prior-commission-in-flight')
            inversed = state
            if route_of(route) == state['from']:
                if marks:
                    raise Refused('inverse-close-takes-no-marks')
                state = dict(state, to=route_of(state['from']), old_pin=None, new_pin=None,
                             model_readback=None, done_at=C.iso(now))
                if 'lifecycle' in state:
                    state['lifecycle'] = {'plan': None, 'requests': [], 'executor': None}
                if not apply:
                    return {'complete': False, 'dry_run': True, 'checklist': state,
                            'steps': ['keep prior checklist verbatim', 'close without route change']}
                archive_state(root, key, inversed['to']['generation'])
                save_state(root, state)
                return {'complete': True, 'checklist': state, 'steps': ['done'] * 5, 'claims_released': 0,
                        'evidence': 'pre-CAS switch closed; route, notes, holds and ledgers unchanged'}
            if not state['to']['address'] or route_of(route) != state['to']:
                raise Refused('inverse-route-drifted')
            mailrooms = mailrooms or state['version'] == 4
            state, address = None, state['from']['address']
        pending_create = bool(state and state['version'] == 4 and not state['to']['address'])
        # The creation stage is open only while starting it (no checklist) or while
        # its pre-CAS checklist has no accepted RETURNED creation. Once RETURNED, the
        # stage is closed even though the route is not yet published.
        creation_open = (create_plan is not None and state is None) or (pending_create and not creation_returned(state))
        if executor is not None and not creation_open:
            # A designation is scoped to one open creation stage, never a general
            # switch authority or a continuation past creation RETURNED.
            raise Refused('designated-executor-creation-stage-only')
        prepared = None
        if state and state['version'] in LIFECYCLE_VERSIONS:
            mailrooms = True
            if create_plan is not None and create_plan != state['lifecycle']['plan']:
                raise Refused('creation-plan-differs-from-checklist')
            if creation_open:
                # Before any result import, commission or route effect.
                designated_continuation(root, lanes, state, executor)
            if mailroom_result is not None:
                if not apply:
                    raise Refused('result-import-needs-apply')
                actor = mailroom_result.get('actor') if isinstance(mailroom_result, dict) else None
                if (not isinstance(actor, dict) or actor.get('provider') not in L.PROVIDERS
                        or actor != route_of(L.resolve(lanes, 'bridge-' + actor['provider']))):
                    raise Refused('lifecycle-result-actor-stale')
                accept_terminal(state, mailroom_result, verify_result)
                if pending_create and creation_returned(state):
                    # Verify the fresh target BEFORE persisting the closing result.
                    creation_address(state, lanes)
                save_state(root, state)
        elif mailroom_result is not None:
            raise Refused('lifecycle-request-required')
        finalized_creation = bool(state and state['version'] in LIFECYCLE_VERSIONS and state['lifecycle']['plan'] and state['to']['address'])
        if (create_plan is not None and not finalized_creation) or pending_create:
            if address:
                raise Refused('fresh-creation-not-address')
            if pending_create:
                plan = state['lifecycle']['plan']
                if route_of(route) != state['from'] or L.digest(raw) != state['base_sha256']:
                    raise Refused('creation-source-preimage-changed')
            else:
                if state is not None:
                    raise Refused('creation-needs-no-open-switch')
                plan = lifecycle_plan(create_plan, route, target, handoff)
                if not next_action or not next_action.strip() or len(next_action.encode('utf-8')) > 4096:
                    raise Refused('bounded-next-action-required')
                designated = designate_executor(root, lanes, executor)
                state = dict(version=4, key=key, started_at=C.iso(now), **{'from': route_of(route)},
                             to=dict(provider=target, address='', generation=route['generation'] + 1),
                             base_sha256=L.digest(raw), handoff=handoff, next_action=next_action,
                             old_pin=None, new_pin=None, model_readback=None, note=None, done_at=None,
                             idle_ok=None, work=[],
                             lifecycle={'plan': plan, 'requests': [], 'executor': designated})
            if not apply:
                return {'complete': False, 'dry_run': True, 'checklist': state,
                        'steps': ['creation-returned: ordinary owner continuation without executor']
                        if pending_create and creation_returned(state) else ['native creation preflight required']}
            lifecycle_plan(plan, route, target, handoff or state['handoff'])
            verify_handoff(route['home'], state['handoff'], primary=primary)
            if M.holds(root, key, 'switch-in--steer.md'):
                raise Refused('creation-lane-held')
            commission(root, state, lanes, target, 'create', now, grant_reader)
            address = creation_address(state, lanes)
            if address is None:
                return {'complete': False, 'checklist': state, 'steps': ['creation-open'],
                        'evidence': 'No route, keeper, claims or activation changed; unknown creation is not retried'}
            if executor is not None:
                # The designated executor's call ENDS at creation RETURNED. The
                # persisted checklist (accepted, fresh-verified creation result,
                # same request/plan/custody) is the resumable handoff. No target
                # gate, route CAS, keeper, claim release, retirement, switch-in or
                # pin/archive commission in this executor-scoped call.
                return {'complete': False, 'checklist': state, 'steps': ['creation-returned'],
                        'created_address': address,
                        'continuation': 'separate owner controller invocation without --executor; '
                                        'ordinary target/handoff/primary/CAS gates apply',
                        'evidence': 'No route, keeper, claims, retirement, switch-in or pin commission changed'}
            prepared, state, mailrooms = state, None, True
            handoff, next_action = prepared['handoff'], prepared['next_action']
        if state and state['version'] in LIFECYCLE_VERSIONS and state['lifecycle']['plan']:
            address = state['to']['address']
        desired_address = address or route[target + '_address']
        if not desired_address:
            raise ValueError('target has no approved native address')
        if state and ('primary' in state) != primary:
            raise Refused('switch-role-checklist-mismatch')
        if state and state['done_at'] and state['to']['provider'] == target and state['to']['address'] == desired_address:
            if route_of(route) != state['to']:
                raise Refused('completed-route-changed')
            if primary and keeper_phase(root, state) != 'new':
                raise Refused('completed-keeper-changed')
            return {'complete': True, 'checklist': state, 'steps': ['done'] * 5}
        if state and state['done_at']:
            state = None  # Completed checklist is replaced only by a new approved switch.
        if state:
            if state['to']['provider'] != target or state['to']['address'] != desired_address:
                raise Refused('different-switch-open')
            if next_action and state['next_action'] != next_action:
                raise Refused('next-action-differs-from-open-switch')
        else:
            if route['provider'] == target and route['address'] == desired_address:
                raise Refused('already-routed-no-adopt')
            if not next_action or not next_action.strip() or len(next_action.encode('utf-8')) > 4096:
                raise Refused('bounded-next-action-required')
            if primary:
                proposed = _plan_primary_route(lanes, key, target, desired_address)
            else:
                proposed = {k: dict(v) for k, v in lanes.items()}
                proposed[key][target + '_address'] = desired_address
                proposed[key]['active_provider'] = target
                proposed[key]['generation'] += 1
                L.validate_rows(proposed.values())
            state = dict(version=1, key=key, started_at=C.iso(now), **{'from': route_of(route)},
                         to=route_of(L.resolve(proposed, key)), base_sha256=L.digest(raw),
                         handoff=None, next_action=next_action, old_pin=None, new_pin=None, model_readback=None,
                         note=None, done_at=None, idle_ok=None, work=[])
            if primary:
                try:
                    keeper, keeper_sha = read_keeper(root)
                except (OSError, ValueError, subprocess.SubprocessError):
                    raise Refused('primary-keeper-unavailable-or-malformed') from None
                if not keeper_matches(root, route):
                    raise Refused('primary-route-keeper-mismatch')
                state['version'] = 5
                state['primary'] = {'proof': primary_evidence, 'old_keeper_sha256': keeper_sha,
                                    'old_keeper': keeper, 'new_keeper': None, 'transfer': None,
                                    'handoff_evidence': None, 'inverse': None}
            if mailrooms:
                state['version'] = 5 if primary else 4
                state['lifecycle'] = prepared['lifecycle'] if prepared else {'plan': None, 'requests': [], 'executor': None}
                if primary:
                    # Explicit v4 creation checklist -> v5 paired primary checklist.
                    state['lifecycle'] = dict(state['lifecycle'], pair=None)
                if prepared:
                    state['started_at'] = prepared['started_at']
        if mailrooms and state['version'] not in LIFECYCLE_VERSIONS:
            if primary:
                raise Refused('primary-legacy-checklist-not-migrated')
            # Explicit opt-in migration preserves every old field/observation.
            state['version'] = 4
            state['lifecycle'] = {'plan': None, 'requests': [], 'executor': None}
        paired = state['version'] == 5
        if primary:
            p = state['primary']
            if primary_evidence is not None and primary_evidence != p['proof']:
                raise ValueError('primary owner evidence differs from open switch')
            if p['proof'] is not None:
                primary_proof(p['proof'], route['home'], state['to'])
            phase = keeper_phase(root, state)
            if route_of(route) == state['from'] and phase != 'old':
                raise ValueError('keeper published before primary route')
        if not apply and paired:
            return {'complete': False, 'dry_run': True, 'checklist': state,
                    'steps': ['committed handoff + target grants + reserved switch-in/keeper intent',
                              'route CAS then keeper write, same step',
                              'switch-in after joint new match',
                              'first fetch + post-switch task claim or guarded idle-ok',
                              'then Mailroom pin new / unpin+archive old (results to new Oracle)'],
                    'primary_policy': 'not checked by dry-run; apply requires installed primary role contract and rendered/resolved check'}
        if not apply:
            return {'complete': False, 'dry_run': True, 'checklist': state,
                    'steps': ['committed handoff + target grants', 'generation CAS',
                              'unpin old / pin new (explicit evidence)', 'mail send --steer',
                              'post-switch task claim or explicit idle-ok']}
        if primary:
            primary_proof(state['primary']['proof'], route['home'], state['to'])
        # Validate requested marks before any routing/publication effect.
        for mark in marks:
            kind, sep, evidence = mark.partition('=')
            if (kind not in ('old-pin', 'new-pin', 'model-readback', 'idle-ok') or not sep
                    or not evidence.strip() or len(evidence) > 1024 or not L.clean(evidence)):
                raise ValueError('mark requires old-pin/new-pin/model-readback/idle-ok and bounded evidence')
            if kind == 'idle-ok' and not idle_ready(root, state):
                raise ValueError('idle-ok follows switch-in publication')
        # Every mutation, including pin marks, keeps the target grants gate.
        target_gate(grants, root, state)
        if handoff:
            if state['handoff'] and state['handoff'] != handoff:
                raise ValueError('handoff differs from checklist')
            if not state['handoff']:
                if primary:
                    state['handoff'] = handoff
                else:
                    state['handoff'] = verify_handoff(route['home'], handoff)
        if not state['handoff']:
            raise ValueError('committed old-side handoff required before route publication')
        for mark in marks:
            kind, sep, evidence = mark.partition('=')
            if not sep or not evidence.strip() or len(evidence) > 1024 or not L.clean(evidence):
                raise ValueError('mark requires bounded single-line evidence')
            if kind in ('old-pin', 'new-pin', 'model-readback'):
                state[kind.replace('-', '_')] = {'at': C.iso(now), 'evidence': evidence}
            elif kind == 'idle-ok':
                if not idle_ready(root, state):
                    raise ValueError('idle-ok follows switch-in publication')
                if actionable_ready(tasks(key, ready=True)) or any(r['status'] == 'working' and not r['hold'] for r in tasks(key)):
                    raise ValueError('idle-ok refused: ready or working owned tasks remain')
                state['idle_ok'] = {'at': C.iso(now), 'reason': evidence}
            else:
                raise ValueError('unknown mark; only old-pin, new-pin, model-readback, idle-ok')
        if route_of(route) == state['from']:
            if primary:
                state['primary']['handoff_evidence'] = primary_checkpoint(route['home'], state['handoff'], key, tasks)
            else:
                verify_handoff(route['home'], state['handoff'])
            if M.holds(root, key, 'switch-in--steer.md'):
                raise ValueError('lane held; no routing or direct queue')
            if inversed is not None:
                archive_state(root, key, inversed['to']['generation'])
            save_state(root, state)
            if paired:
                proposed = _plan_primary_route(lanes, key, target, state['to']['address'])
                if route_of(L.resolve(proposed, key)) != state['to']:
                    raise Refused('primary-replan-differs-from-checklist')
                # Policy/handoff/preimage checks above; intent recorded HERE,
                # then route CAS and keeper write back-to-back under the SAME
                # operators+inbox locks. Nothing else runs between them.
                prepare_pair(root, state, proposed, now)
                _publish_primary_lanes(root, proposed, state['base_sha256'],
                                       expected_keeper=state['primary']['old_keeper_sha256'],
                                       complete=lambda: _commit_keeper_locked(root, state, moment()))
            else:
                proposed = {k: dict(v) for k, v in lanes.items()}
                proposed[key][target + '_address'] = state['to']['address']
                proposed[key]['active_provider'] = target
                proposed[key]['generation'] = state['to']['generation']
                L.publish_lanes(root, proposed, state['base_sha256'])
        elif route_of(route) != state['to']:
            raise ValueError('route moved outside this checklist')
        save_state(root, state)
        if paired:
            if keeper_phase(root, state) == 'old':
                # Interrupted route-CAS/keeper gap: complete ONLY the same recorded
                # pair with exact preimages before any other effect; else refuse.
                finish_keeper(root, state, moment(), grants)
            joint = L.resolve(L.read_lanes(table), key)
            if route_of(joint) != state['to'] or not keeper_matches(root, joint):
                raise Refused('joint-new-oracle-match-required')
        # Step 2 also frees the outgoing address's claims when task CLI or callback is configured.
        configured_cli = os.environ.get('AO_MAIL_TASK_CLI') or TASK_CLI
        if release is not None:
            released = release(key, state['from']['address'])
        elif configured_cli:
            released = release_claims(key, state['from']['address'], task_cli=configured_cli)
        else:
            released = 'not-configured'
        # Durable retired-address custody: the next switch overwrites this checklist.
        retire_address(root, state['from']['provider'], state['from']['address'], key,
                       state['from']['generation'], now)
        steps = ['done', 'done', 'open', 'open', 'open']
        if paired:
            # Phase 3: switch-in to the jointly matching new Oracle (reserved id).
            send_switch_note(root, state, moment())
            steps[2] = 'done'
            fetched = note_fetched(root, state)
            work = working_tasks(tasks(key), state['note']['sent_at']) if fetched else []
            state['work'] = [r for r in work if r['claimed_by'] == state['to']['address']][:1]
            if fetched and (state['work'] or state['idle_ok']):
                steps[3] = 'done'
                save_state(root, state)
                # Phase 4 only now: existing pins grant, results to the NEW Oracle.
                current_lanes = L.read_lanes(table)
                for provider in dict.fromkeys((state['to']['provider'], state['from']['provider'])):
                    commission(root, state, current_lanes, provider, 'pins', now, grant_reader)
                if lifecycle_done(state) and state['old_pin'] and state['new_pin'] and state['model_readback']:
                    steps[4] = 'done'
                    state['done_at'] = C.iso(now)
            save_state(root, state)
            return {'complete': bool(state['done_at']), 'checklist': state, 'steps': steps,
                    'claims_released': released,
                    'pins': {'unpin': state['from'], 'pin': state['to']},
                    'evidence': 'fetch is the filed reserved envelope; pins only after claim; no native readback inferred'}
        if mailrooms:
            current_lanes = L.read_lanes(table)
            for provider in dict.fromkeys((state['from']['provider'], state['to']['provider'])):
                commission(root, state, current_lanes, provider, 'pins', now, grant_reader)
        if (state['old_pin'] and state['new_pin'] and state['model_readback']
                and (not mailrooms or lifecycle_done(state))):
            steps[2] = 'done'
            if not state['note']:
                reserve_note(state, now)
                save_state(root, state)
            # Resolve again before note placement; no adapter/native call here.
            if route_of(L.resolve(L.read_lanes(table), key)) != state['to']:
                raise ValueError('route changed before switch-in')
            send_switch_note(root, state, moment())
            steps[3] = 'done'
            fetched = note_fetched(root, state)
            work = working_tasks(tasks(key), state['note']['sent_at']) if fetched else []
            if state['version'] == 4:
                # v4 completion: only a post-switch-in claim by the exact incoming
                # address; bounded witness like v5. Legacy v1 witness unchanged.
                work = [r for r in work if r['claimed_by'] == state['to']['address']][:1]
            state['work'] = work
            if fetched and (state['work'] or state['idle_ok']):
                steps[4] = 'done'
                state['done_at'] = C.iso(now)
            save_state(root, state)
        return {'complete': bool(state['done_at']), 'checklist': state, 'steps': steps,
                'claims_released': released,
                'pins': {'unpin': state['from'], 'pin': state['to']},
                'evidence': 'marks attest app observations; no UI/model readback is inferred'}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('key')
    p.add_argument('provider', choices=L.PROVIDERS)
    p.add_argument('--root', type=Path, default=config.root())
    p.add_argument('--address', help='already-created exact target; same provider means rollover')
    p.add_argument('--apply', action='store_true')
    p.add_argument('--handoff')
    p.add_argument('--next-action')
    p.add_argument('--mark', action='append', default=[])
    p.add_argument('--mailrooms', action='store_true', help='opt in to fixed pin/archive commissions; no native calls')
    p.add_argument('--create-plan', type=Path, help='owner-approved registered-role plan; requires installed create-role grant')
    p.add_argument('--mailroom-result', type=Path, help='bounded cooperative terminal result, never authority')
    p.add_argument('--attest-readback', help='exact request ID whose native readback the owner independently verified')
    p.add_argument('--executor', help='PROVIDER:ADDRESS designated lifecycle executor; creation stage only')
    p.add_argument('--executor-authorization', help='bounded reference to the original human authorization')
    p.add_argument('--primary-evidence', type=Path,
                   help='bounded owner evidence JSON; never waives the primary target policy gate')
    p.add_argument('--inverse', action='store_true',
                   help='inverse the open non-primary switch back to its exact from route; existing guards apply')
    a = p.parse_args(argv)
    try:
        evidence = None
        if a.primary_evidence:
            try:
                evidence = C.json_file(a.primary_evidence, limit=16384)
            except (OSError, ValueError, TypeError):
                raise Refused('primary-evidence-file-invalid') from None
        executor = None
        if a.executor or a.executor_authorization:
            provider, sep, address = (a.executor or '').partition(':')
            if not sep:
                raise Refused('designated-lifecycle-executor-required')
            executor = {'provider': provider, 'address': address, 'authorization': a.executor_authorization or ''}
        result = run_switch(a.root.absolute(), a.key, a.provider, address=a.address,
                            apply=a.apply, handoff=a.handoff, next_action=a.next_action, marks=a.mark,
                            primary_evidence=evidence, mailrooms=a.mailrooms,
                            create_plan=C.json_file(a.create_plan, limit=8192) if a.create_plan else None,
                            mailroom_result=C.json_file(a.mailroom_result, limit=8192) if a.mailroom_result else None,
                            verify_result=(lambda request, result: request['note']['id'] == a.attest_readback),
                            executor=executor, inverse=a.inverse)
        print(json.dumps(result, sort_keys=True))
        return 0 if result.get('dry_run') or result['complete'] else 3
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        print(json.dumps({'ok': False, 'error': 'switch-refused',
                          'reason': str(exc) if isinstance(exc, Refused) else 'guard-or-metadata-refused',
                          'detail': 'required guard or evidence unavailable; inspect the five-step checklist; no guard waiver'}), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
