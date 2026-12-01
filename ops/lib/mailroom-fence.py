#!/usr/bin/python3 -I
"""Shared per-target mailroom reservation and receipt reconciliation.

Version 2 records live in .watcher/fence/<target>.json. A per-target kernel
lock serializes reservation/reconciliation across watchers and fallbacks.
Only actual queued in-flight artifacts are adopted; closed delivery history
is not a new hold. Codex uses rollout receipt verification; AGY (`t1-agy-file`)
observes bound project-mailbox terminal receipts via `mailroom-agy-adapter.py`
without touching Codex rollouts or asserting native input. No clock value
releases a reservation.
"""
import argparse
import contextlib
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import time

SAFE = re.compile(r'^[A-Za-z0-9._-]+$')
RESERVABLE_TRANSPORTS = ('t1-native', 't2-bridge', 't3-cli-queue', 't1-agy-file')
TRANSPORTS = RESERVABLE_TRANSPORTS + ('legacy',)
LIMIT = 128 * 1024
_AGY_ADAPTER_MOD = None


def _load_agy_adapter():
    """Load sibling mailroom-agy-adapter.py cleanly under isolated Python (-I)."""
    global _AGY_ADAPTER_MOD
    if _AGY_ADAPTER_MOD is None:
        mod_path = Path(__file__).resolve().parent / 'mailroom-agy-adapter.py'
        spec = importlib.util.spec_from_file_location('mailroom_agy_adapter', str(mod_path))
        if spec is None or spec.loader is None:
            raise ValueError('cannot load mailroom-agy-adapter.py')
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _AGY_ADAPTER_MOD = mod
    return _AGY_ADAPTER_MOD


def valid_target(value):
    return bool(value and SAFE.fullmatch(value) and not value.startswith('.')
                and '--' not in value and value != 'echo')


def valid_ring(value):
    return bool(value and SAFE.fullmatch(value) and value.endswith('.md')
                and not value.startswith('.'))


def digest(body):
    return hashlib.sha256(body.encode('utf-8')).hexdigest()


def read_file(path, limit=LIMIT):
    """Reject nonregular/symlink/oversized/unreadable input, including FIFOs."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as source:
            st = os.fstat(source.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
                return None
            data = source.read(limit + 1)
            return data.decode('utf-8') if len(data) <= limit else None
    except (OSError, UnicodeError):
        return None


def canonical_file(path):
    # Canonicalize parents/separators without following a final-file symlink.
    absolute = os.path.abspath(path)
    return Path(os.path.realpath(os.path.dirname(absolute))) / os.path.basename(absolute)


def provenance(directory, rings):
    if not rings:
        return {}
    path = directory / 'delivered' / 'log.tsv'
    if not os.path.lexists(path):
        return {}
    raw = read_file(path, 32 * 1024 * 1024)
    if raw is None:
        raise ValueError('unreadable active-attempt provenance')
    result = {}
    for line in raw.splitlines():
        cols = line.split('\t')
        if len(cols) >= 8 and cols[2] in rings:
            entry = result.setdefault(cols[2], {})
            entry['latest'] = cols
            if cols[4] == 'resolve':
                entry.setdefault('resolves', []).append(cols)
            elif cols[4] not in ('canary', 'echo', 'rerouted'):
                entry['delivery'] = cols
    return result


def normalized(body):
    return body.replace('\r\n', '\n').strip()


def write_record(path, record):
    tmp = path.with_name('.tmp-' + secrets.token_hex(12))
    try:
        fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, 'w') as dest:
            json.dump(record, dest, sort_keys=True, separators=(',', ':'))
            dest.write('\n')
            dest.flush()
            os.fsync(dest.fileno())
        os.replace(tmp, path)
        sync_dir(path.parent)
    finally:
        tmp.unlink(missing_ok=True)


def sync_dir(directory):
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextlib.contextmanager
def target_lock(root, target):
    locks = root / '.locks'
    locks.mkdir(parents=True, exist_ok=True)
    fd = os.open(locks / (target + '.lk'), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def rollout_paths(home, target):
    return sorted((Path(home) / 'sessions').glob('*/*/*/rollout-*-' + target + '.jsonl'), reverse=True)


def snapshot(path, target):
    """One stable, complete, exact-target snapshot; bounded to 64 MiB.

    A changed FD/path identity, incomplete final line, or ANY malformed record
    rejects the whole snapshot. Session identity comes only from the first
    complete record's session_meta.payload.id.
    """
    if not path.name.endswith('-' + target + '.jsonl'):
        return None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as source:
            before = os.fstat(source.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_size > 64 * 1024 * 1024:
                return None
            data = source.read(before.st_size + 1)
            after = os.fstat(source.fileno())
        current = os.lstat(path)
        keys = ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns')
        if (not stat.S_ISREG(current.st_mode) or len(data) != before.st_size
                or any(getattr(other, key) != getattr(before, key)
                       for other in (after, current) for key in keys)
                or not data or not data.endswith(b'\n')):
            return None
        lines = [json.loads(line) for line in data.decode('utf-8').split('\n') if line]
        first = lines[0] if lines else None
        if (not isinstance(first, dict) or first.get('type') != 'session_meta'
                or not isinstance(first.get('payload'), dict) or first['payload'].get('id') != target):
            return None
        return dict(path=str(path), data=data, lines=lines, dev=before.st_dev, ino=before.st_ino)
    except (OSError, UnicodeError, ValueError):
        return None


def capture_anchor(home, target):
    paths = rollout_paths(home, target)
    if not paths:
        return None  # No pre-effect rollout exists; not a fabricated lineage proof.
    snap = snapshot(paths[0], target)
    if snap is None:
        raise ValueError('cannot anchor existing target rollout')
    return dict(path=snap['path'], dev=snap['dev'], ino=snap['ino'], size=len(snap['data']),
                lines=len(snap['lines']), prefix_sha256=hashlib.sha256(snap['data']).hexdigest())


def input_records(event):
    """Recognize target input records, never sender/human authentication."""
    if not isinstance(event, dict) or event.get('type') != 'response_item':
        return []
    payload = event.get('payload')
    if not isinstance(payload, dict):
        return []
    meta = payload.get('internal_chat_message_metadata_passthrough')
    meta = meta if isinstance(meta, dict) else {}
    turn = meta.get('turn_id')
    if not isinstance(turn, str) or not turn.strip():
        return []
    if (payload.get('type') == 'function_call_output'
            and payload.get('name') in ('send_message_to_thread', 'create_thread')
            and isinstance(payload.get('output'), str)):
        output = payload['output'].lstrip()
        match = re.match(r'<codex_delegation>[\s\S]*?<input>([\s\S]*?)</input>', output)
        return [(match.group(1), turn, 'native')] if match else []
    if payload.get('type') == 'message' and payload.get('role') == 'user':
        kinds = meta.get('content_item_kinds')
        if isinstance(kinds, list) and 'user.text' not in kinds:
            return []
        content = payload.get('content')
        if isinstance(content, list):
            return [(item['text'], turn, 'cli') for item in content
                    if isinstance(item, dict) and item.get('type') == 'input_text'
                    and isinstance(item.get('text'), str)]
    return []


def prefixes(ring, kind):
    native = 'Doorbell [%s]: ' % ring
    historical = 'Doorbell [%s] (mailroom fallback): ' % ring
    queued = 'Doorbell [%s] (mailroom fallback, queued): ' % ring
    # A public CLI fallback can follow a failed native attempt. Input shape
    # establishes the observed delivery path; stored transport is not authority.
    return (native, historical) if kind == 'native' else (native, historical, queued)


def receipt(home, target, item):
    """Exact input AND a later same-turn terminal event, under known lineage.

    Unlike recovery replies, this boundary allows empty completion text and
    turn_aborted. Native/source namespace fields do not authenticate anyone.
    """
    body = item.get('source_body')
    if not isinstance(body, str) or not body or digest(body) != item.get('source_digest'):
        return False
    anchor = item.get('anchor')
    if anchor is not None and not isinstance(anchor, dict):
        return False
    for path in rollout_paths(home, target):
        snap = snapshot(path, target)
        if snap is None:
            continue
        start = 0
        if anchor is not None:
            size, start = anchor.get('size'), anchor.get('lines')
            if (not isinstance(size, int) or size < 0 or not isinstance(start, int) or start < 1
                    or snap['path'] != anchor.get('path') or snap['dev'] != anchor.get('dev')
                    or snap['ino'] != anchor.get('ino') or len(snap['data']) < size
                    or hashlib.sha256(snap['data'][:size]).hexdigest() != anchor.get('prefix_sha256')
                    or start > len(snap['lines'])):
                continue
        lines = snap['lines']
        for index in range(start, len(lines)):
            for text, turn, kind in input_records(lines[index]):
                if normalized(text) not in [prefix + body for prefix in prefixes(item['ring'], kind)]:
                    continue
                for event in lines[index + 1:]:
                    payload = event.get('payload') if isinstance(event, dict) else None
                    if (isinstance(event, dict) and event.get('type') == 'event_msg'
                            and isinstance(payload, dict) and payload.get('turn_id') == turn
                            and payload.get('type') in ('task_complete', 'turn_aborted')):
                        return True
    return False


def _valid_agy_binding(agy, target):
    if not isinstance(agy, dict):
        return False
    if not (all(isinstance(agy.get(k), str) and bool(agy.get(k).strip())
                for k in ('workspace', 'mailbox', 'projectId', 'conversationId'))
            and agy.get('conversationId') == target):
        return False
    pins = agy.get('pins')
    if pins is not None:
        if (not isinstance(pins, list) or len(pins) != 4
                or not all(isinstance(p, list) and len(p) == 2
                           and not isinstance(p[0], bool) and not isinstance(p[1], bool)
                           and isinstance(p[0], int) and isinstance(p[1], int)
                           and p[0] >= 0 and p[1] >= 0 for p in pins)):
            return False
    return True


def agy_receipt(target, item, attempt_id):
    """Observe one bound AGY project-mailbox attempt; never assert native input."""
    body = item.get('source_body')
    source_digest = item.get('source_digest')
    agy = item.get('agy')
    if (not isinstance(body, str) or not body or not source_digest
            or digest(body) != source_digest or not _valid_agy_binding(agy, target)
            or not isinstance(attempt_id, str) or not attempt_id):
        return False, None, 'binding-or-source-missing'
    try:
        mod = _load_agy_adapter()
        adapter = mod.AGYFileClientAdapter(
            agy['workspace'], agy['mailbox'], target, agy['projectId'],
            expected_pins=agy.get('pins'),
        )
        ev = adapter.observe(attempt_id, body, source_digest)
    except (OSError, ValueError):
        return False, None, 'observation-unknown'
    handling = ev.get('handling')
    if handling is not None and ev.get('reason') == 'terminal-receipt':
        return True, handling, 'terminal-receipt'
    return False, None, ev.get('reason') or 'observation-unknown'


def observe_receipt(home, target, item, attempt_id):
    """Dispatch receipt observation by transport without crossing client parsers."""
    if item.get('transport') == 't1-agy-file':
        return agy_receipt(target, item, attempt_id)
    ok = receipt(home, target, item)
    return ok, None, ('late-receipt' if ok else 'awaiting-exact-receipt')


class Fence:
    def __init__(self, directory, target, home):
        self.directory, self.target, self.home = Path(directory).resolve(), target, home
        self.root = self.directory / '.watcher' / 'fence'
        self.path = self.root / (target + '.json')

    def load(self):
        if not os.path.lexists(self.path):
            return None
        raw = read_file(self.path, 16 * 1024 * 1024)
        record = json.loads(raw) if raw is not None else None
        if (not isinstance(record, dict) or record.get('version') != 2
                or record.get('target') != self.target or not record.get('attempt_id')
                or record.get('state') not in ('reserved', 'accepted', 'unknown', 'ambiguous')):
            raise ValueError('malformed fence')
        for item in self.items(record):
            if not valid_ring(item.get('ring', '')) or not item['ring'].startswith(self.target + '--'):
                raise ValueError('malformed ring identity')
            if item.get('transport') not in TRANSPORTS:
                raise ValueError('malformed transport')
            if item.get('transport') == 't1-agy-file' and item.get('agy') is not None:
                if not _valid_agy_binding(item.get('agy'), self.target):
                    raise ValueError('malformed agy binding')
        return record

    @staticmethod
    def items(record):
        items = record.get('records') if record['state'] == 'ambiguous' else [record]
        if not isinstance(items, list) or not items or not all(isinstance(i, dict) for i in items):
            raise ValueError('malformed records')
        return items

    def _append_resolve_row(self, ring, tier, status, step, attempt=None):
        """Append and fsync one durable resolution row under the active target lock."""
        epoch = int(os.environ.get('AO_NOW', time.time()))
        iso = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(epoch))
        if attempt is not None:
            row = '%s\t%d\t%s\t%s\tresolve\t%s\t-\t%s\t%s\n' % (iso, epoch, ring, tier, status, step, attempt)
        else:
            row = '%s\t%d\t%s\t%s\tresolve\t%s\t-\t%s\n' % (iso, epoch, ring, tier, status, step)
        (self.directory / 'delivered').mkdir(parents=True, exist_ok=True)
        fd = os.open(self.directory / 'delivered' / 'log.tsv',
                     os.O_CREAT | os.O_APPEND | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        try:
            os.write(fd, row.encode('utf-8'))
            os.fsync(fd)
        finally:
            os.close(fd)

    def resolve_ring(self, item, attempt, handling=None):
        """Persist truthful idempotent exact-attempt telemetry before releasing custody."""
        marker = self.directory / '.watcher' / 'unknown' / item['ring']
        unknown = item.get('state') == 'unknown' or os.path.lexists(marker)
        ring_prov = provenance(self.directory, {item['ring']}).get(item['ring'], {})
        if item['transport'] == 't1-agy-file':
            hstatus = handling.get('status') if isinstance(handling, dict) else 'completed'
            row_status = 'ok' if hstatus == 'completed' else 'failed'
            step = 'terminal-receipt' if row_status == 'ok' else 'terminal-failed'
            already = any(
                len(cols) >= 9 and cols[3] == 't1-agy-file' and cols[4] == 'resolve'
                and cols[8] == attempt
                for cols in ring_prov.get('resolves', ())
            )
            if not already:
                self._append_resolve_row(item['ring'], 't1-agy-file', row_status, step, attempt=attempt)
            marker.unlink(missing_ok=True)
            print('RELEASED\t%s\t%s\tt1-agy-file\t%s\t%s\t%s' % (
                self.target, 'unknown' if unknown else item['state'], item['ring'], attempt, hstatus))
            return
        if unknown:
            latest = ring_prov.get('latest')
            if latest is None or latest[5] == 'unknown':
                tier = item['transport'] if item['transport'] in RESERVABLE_TRANSPORTS else 'none'
                self._append_resolve_row(item['ring'], tier, 'ok', 'late-receipt')
        marker.unlink(missing_ok=True)
        print('RELEASED\t%s\t%s\t%s\t%s\t%s' % (
            self.target, 'unknown' if unknown else item['state'], item['transport'], item['ring'], attempt))

    def settle(self, record, remove=True, handlings=None):
        handlings = handlings or {}
        for item in self.items(record):
            attempt = item.get('attempt_id', record['attempt_id'])
            self.resolve_ring(item, attempt, handlings.get(item['ring']))
        if remove and os.path.lexists(self.path):
            self.path.unlink()
            sync_dir(self.root)

    def source(self, ring):
        paths = [self.directory / sub / ring for sub in
                 ('.watcher/sending', '.claimed', '.watcher/escalating', 'delivered')]
        bodies = [normalized(raw) for path in paths if (raw := read_file(path)) is not None
                  and (path.parent.name != 'escalating' or normalized(raw))]
        body = bodies[0] if bodies and len(set(bodies)) == 1 else None
        return dict(source_body=body, source_digest=digest(body) if body else None)

    def reconcile_steers(self):
        markers = [p for p in (self.directory / '.watcher/unknown').glob('*--steer.md')
                   if p.name.startswith(self.target + '--') and valid_ring(p.name)]
        rows = provenance(self.directory, {p.name for p in markers})
        for marker in markers:
            delivery = rows.get(marker.name, {}).get('delivery')
            if not delivery or delivery[3] not in ('t1-native', 't2-bridge'):
                continue
            item = dict(ring=marker.name, state='unknown', transport=delivery[3], **self.source(marker.name))
            if receipt(self.home, self.target, item):
                self.resolve_ring(item, 'per-ring')

    def transient(self, exclude=None):
        # A live actor has not established an outcome. Wait without converting
        # its claim into an unknown send; only explicit interruption may do so.
        for sub in ('.watcher/sending', '.claimed'):
            for path in sorted((self.directory / sub).glob('*.md')):
                if (valid_ring(path.name) and path.name.startswith(self.target + '--')
                        and (sub != '.watcher/sending' or path.name.endswith('--queue.md'))
                        and (exclude is None or canonical_file(path) != canonical_file(exclude))):
                    return dict(state='transient', outcome='live-claim', ring=path.name, attempt_id='-')
        return None

    def legacy(self, interrupted=None, claimed_transport=None):
        # Only actual queued in-flight custody is pending work. Historical
        # successes and native steer outcomes do not invent a queue hold.
        found = {}
        transports = {}
        origins = (('.watcher/unknown', 'legacy'), ('.watcher/escalating', 'legacy'))
        if interrupted is not None:
            ct = claimed_transport if claimed_transport in RESERVABLE_TRANSPORTS else 't3-cli-queue'
            origins += (('.watcher/sending', 't1-native'), ('.claimed', ct))
        candidates = [(sub, transport, path) for sub, transport in origins
                      for path in (self.directory / sub).glob('*.md')
                      if valid_ring(path.name) and path.name.startswith(self.target + '--')
                      and (sub not in ('.watcher/sending', '.claimed') or path.name == interrupted)
                      and (sub != '.watcher/sending' or path.name.endswith('--queue.md'))]
        if not candidates:
            return []  # Closed history alone never becomes a migration gate.
        rows = provenance(self.directory, {path.name for _, _, path in candidates})
        for ring, row in rows.items():
            if 'delivery' in row:
                transports[ring] = row['delivery'][3]

        def add(ring, transport):
            if not valid_ring(ring) or not ring.startswith(self.target + '--'):
                return
            found.setdefault(ring, dict(ring=ring, state='unknown', transport=transport))

        for sub, transport, path in candidates:
            observed = transports.get(path.name, transport)
            if (sub == '.watcher/unknown' and not path.name.endswith('--queue.md')
                    and observed in ('t1-native', 't2-bridge')):
                continue
            add(path.name, observed if observed in TRANSPORTS else 'legacy')
        for item in found.values():
            item.update(self.source(item['ring']))
        return list(found.values())

    def make(self, items, state=None):
        epoch = int(time.time())
        record = {'version': 2, 'target': self.target, 'attempt_id': secrets.token_hex(16), 'created_epoch': epoch}
        if len(items) == 1 and items[0].get('source_body'):
            record.update(items[0])
            record['state'] = state or items[0]['state']
        else:
            record.update(state='ambiguous', records=items,
                          outcome='legacy-missing-source' if any(not i.get('source_body') for i in items) else 'legacy-multiple')
        return record

    def reconcile(self, exclude=None):
        record = self.load()
        if record is None:
            items = self.legacy()
            if not items:
                return self.transient(exclude)
            record = self.make(items)
            write_record(self.path, record)
        items = self.items(record)
        received = []
        handlings = {}
        last_reason = None
        for item in items:
            if any(os.path.lexists(self.directory / sub / item['ring'])
                   for sub in ('.watcher/sending', '.claimed')):
                continue
            item_attempt = item.get('attempt_id', record['attempt_id'])
            ok, handling, reason = observe_receipt(self.home, self.target, item, item_attempt)
            if ok:
                received.append(item)
                if handling is not None:
                    handlings[item['ring']] = handling
            elif item.get('transport') == 't1-agy-file':
                last_reason = reason
        if not received:
            if last_reason:
                view = dict(record)
                view['_wait_reason'] = 'awaiting-terminal-receipt:' + last_reason
                return view
            return record
        remaining = [item for item in items if item not in received]
        received_record = self.make(received)
        received_record['attempt_id'] = record['attempt_id']
        self.settle(received_record, remove=not remaining, handlings=handlings)
        if not remaining:
            return self.transient(exclude)
        # Exact receipts settle only their own records. Every unproved legacy
        # attempt remains in the barrier; no age or absence removes one.
        pending = self.make(remaining)
        write_record(self.path, pending)
        return pending


def report(record, target):
    if record is None:
        print('CLEAR\t' + target)
        return 0
    waiting = record.get('_wait_reason') or (
        'awaiting-claim-return' if record['state'] == 'transient' else 'awaiting-exact-receipt'
    )
    print('BLOCKED\t%s\t%s\t%s\t%s\t%s\t%s' % (
        target, record['state'], record.get('outcome', record['state']),
        Fence.items(record)[0]['ring'], record['attempt_id'], waiting))
    return 10


def operate(args, target):
    if not valid_target(target):
        raise ValueError('invalid target')
    fence = Fence(args.dir, target, args.codex_home)
    with target_lock(fence.root, target):
        if args.command == 'status':
            record = fence.load()
            if record:
                print('%s\t%s\t%s\t%s' % (target, record['state'], record.get('outcome', record['state']), record['attempt_id']))
            return 0
        if args.command in ('reconcile', 'reconcile-all'):
            if args.command == 'reconcile-all':
                fence.reconcile_steers()
            return report(fence.reconcile(), target)
        if args.command == 'reserve':
            if not valid_ring(args.ring) or not args.ring.startswith(target + '--') or args.transport not in RESERVABLE_TRANSPORTS:
                raise ValueError('invalid attempt identity')
            # This new per-ring claim is not an old send. All OTHER artifacts,
            # including same-ring delivered/unknown evidence, remain candidates.
            if fence.reconcile(exclude=args.ring_file) is not None:
                return 10
            raw = read_file(args.ring_file)
            if raw is None or not normalized(raw):
                raise ValueError('missing source')
            body = normalized(raw)
            if args.transport == 't1-agy-file':
                if not all((args.agy_workspace, args.agy_mailbox, args.agy_project)):
                    raise ValueError('agy binding flags required')
                mod = _load_agy_adapter()
                adapter = mod.AGYFileClientAdapter(args.agy_workspace, args.agy_mailbox, target, args.agy_project)
                pins = [[dev, ino] for dev, ino in adapter.pins]
                item = dict(
                    ring=args.ring,
                    source_body=body,
                    source_digest=digest(body),
                    transport='t1-agy-file',
                    state='reserved',
                    anchor=None,
                    agy=dict(
                        workspace=args.agy_workspace,
                        mailbox=args.agy_mailbox,
                        conversationId=target,
                        projectId=args.agy_project,
                        pins=pins,
                    ),
                )
            else:
                item = dict(ring=args.ring, source_body=body, source_digest=digest(body),
                            transport=args.transport, state='reserved', anchor=capture_anchor(args.codex_home, target))
            record = fence.make([item], 'reserved')
            write_record(fence.path, record)
            if args.transport == 't1-agy-file':
                print('RESERVED\t%s\t%s\t%s' % (
                    record['attempt_id'], item['source_digest'], json.dumps(item['agy']['pins'], separators=(',', ':'))
                ))
            else:
                print('RESERVED\t%s\t%s' % (record['attempt_id'], item['source_digest']))
            return 0
        record = fence.load()
        if args.command == 'mark-interrupted':
            if not valid_ring(args.ring) or not args.ring.startswith(target + '--'):
                raise ValueError('invalid interrupted ring')
            existing = [dict(item) for item in fence.items(record)] if record else []
            incoming = fence.legacy(interrupted=args.ring, claimed_transport=args.transport)
            if not any(item['ring'] == args.ring for item in incoming):
                raise ValueError('interrupted custody not found')
            for item in incoming:
                same = [old for old in existing if old['ring'] == item['ring']
                        and old.get('source_digest') and old.get('source_digest') == item.get('source_digest')]
                if len(same) == 1:
                    if item['ring'] == args.ring and same[0]['state'] == 'reserved':
                        same[0]['state'] = 'unknown'
                elif not same:
                    item['attempt_id'] = secrets.token_hex(16)
                    existing.append(item)
                else:
                    raise ValueError('ambiguous interrupted identity')
            own = [item for item in existing if item['ring'] == args.ring
                   and item.get('source_digest') == fence.source(args.ring)['source_digest']]
            # Never borrow another ring's state, including accepted state.
            own_state = own[0]['state'] if len(own) == 1 and own[0].get('source_digest') else 'unknown'
            own_transport = own[0]['transport'] if len(own) == 1 else args.transport
            packed = fence.make(existing)
            if record:
                packed['attempt_id'] = record['attempt_id']
                packed['created_epoch'] = record['created_epoch']
            write_record(fence.path, packed)
            print('INTERRUPTED\t%s\t%s\t%s' % (args.ring, own_state, own_transport))
            return 0
        if record is None:
            raise ValueError('attempt missing')
        items = [dict(item) for item in fence.items(record)]
        matching = [item for item in items if item.get('attempt_id') == args.attempt]
        if len(matching) != 1:
            raise ValueError('attempt mismatch')
        own = matching[0]
        if args.command == 'release-refused':
            if own['state'] != 'reserved':
                raise ValueError('attempt already dispatched')
            remaining = [item for item in items if item is not own]
            if remaining:
                write_record(fence.path, fence.make(remaining))
            else:
                fence.path.unlink()
                sync_dir(fence.root)
            return 0
        if args.command == 'record-outcome':
            if own['state'] != 'reserved' or args.outcome not in ('accepted', 'unknown'):
                raise ValueError('invalid outcome transition')
            own['state'] = args.outcome
            packed = fence.make(items)
            packed['attempt_id'] = record['attempt_id']
            write_record(fence.path, packed)
            return 0
    raise ValueError('unknown operation')


def _write_text_atomic(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name('.tmp-' + secrets.token_hex(12))
    try:
        fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as dest:
            dest.write(text)
            dest.flush()
            os.fsync(dest.fileno())
        os.replace(tmp, path)
        sync_dir(path.parent)
    finally:
        tmp.unlink(missing_ok=True)


def _parse_ring_meta(meta_path):
    """Parse .watcher/meta/<ring> conservatively; corrupt or unreadable meta fails closed."""
    if not os.path.lexists(meta_path):
        return None, None, None
    raw = read_file(meta_path, 4096)
    if raw is None:
        return None, None, 'corrupt-meta'
    lines = raw.splitlines()
    if not lines:
        return None, None, 'corrupt-meta'
    cols = lines[0].split('\t')
    if not cols[0].isdigit():
        return None, None, 'corrupt-meta'
    pub_ms = int(cols[0])
    seq = None
    if len(cols) >= 3 and cols[2] != '-':
        if not cols[2].isdigit() or int(cols[2]) < 1:
            return None, None, 'corrupt-meta'
        seq = int(cols[2])
    return pub_ms, seq, None


def publish_ring(directory, ring_file, stem, ext, epoch_ms):
    """Atomically prepare sequence/meta and expose an AGY ring under the shared publication lock.

    All fallible metadata writes complete BEFORE the ring becomes visible in
    `directory`, serialized with `order_rings`. Once the ring link succeeds,
    custody may transfer and this helper never reports a retryable refusal.
    """
    if not stem or not ext or not valid_ring(stem + ext):
        raise ValueError('invalid ring name')
    if not isinstance(epoch_ms, int) or isinstance(epoch_ms, bool) or epoch_ms < 0:
        raise ValueError('invalid epoch_ms')
    src_path = Path(ring_file)
    fd = os.open(str(src_path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError('ring source must be a regular file')
        os.fsync(fd)
    finally:
        os.close(fd)
    root = Path(directory).resolve()
    fence_root = root / '.watcher' / 'fence'
    meta_dir = root / '.watcher' / 'meta'
    seq_path = root / '.watcher' / 'seq'
    with target_lock(fence_root, '_pub'):
        if os.path.lexists(seq_path):
            raw = read_file(seq_path, 64)
            if raw is None:
                raise ValueError('corrupt publication sequence')
            lines = raw.splitlines()
            if len(lines) != 1 or not lines[0].isdigit() or int(lines[0]) < 1:
                raise ValueError('corrupt publication sequence')
            seq = int(lines[0])
        else:
            if meta_dir.is_dir():
                for entry in root.iterdir():
                    if entry.name.startswith('.') or not entry.name.endswith('.md'):
                        continue
                    _, existing_seq, err = _parse_ring_meta(meta_dir / entry.name)
                    if err is not None or existing_seq is not None:
                        raise ValueError('missing publication sequence')
            seq = 0
        ring_name = None
        for idx in range(1, 1000):
            cand = (stem + ext) if idx == 1 else ('%s-%d%s' % (stem, idx, ext))
            if not valid_ring(cand):
                raise ValueError('invalid ring name')
            if not os.path.lexists(root / cand) and not os.path.lexists(meta_dir / cand):
                ring_name = cand
                break
        if ring_name is None:
            raise ValueError('cannot allocate unique ring name')
        next_seq = seq + 1
        meta_path = meta_dir / ring_name
        _write_text_atomic(meta_path, '%d\t-\t%d\n' % (epoch_ms, next_seq))
        try:
            _write_text_atomic(seq_path, '%d\n' % next_seq)
        except OSError:
            meta_path.unlink(missing_ok=True)
            raise
        dest_path = root / ring_name
        try:
            os.link(str(src_path), str(dest_path))
        except OSError:
            meta_path.unlink(missing_ok=True)
            raise
        # Ring is now visible and custody may transfer; never fail after link.
        try:
            os.unlink(str(src_path))
        except OSError:
            pass
        try:
            sync_dir(root)
        except OSError:
            pass
        return str(dest_path)


def _compare_rings(a, b):
    """Compare two rings for the same target conservatively; never guess across conflicts or ties."""
    if a['seq'] is not None and b['seq'] is not None:
        if a['seq'] == b['seq']:
            return 0, 'duplicate-seq'
        if a['seq'] < b['seq']:
            if a['mtime_ns'] > b['mtime_ns']:
                return 0, 'order-conflict'
            if a['pub_ms'] is not None and b['pub_ms'] is not None and a['pub_ms'] > b['pub_ms']:
                return 0, 'order-conflict'
            return -1, None
        if a['mtime_ns'] < b['mtime_ns']:
            return 0, 'order-conflict'
        if a['pub_ms'] is not None and b['pub_ms'] is not None and a['pub_ms'] < b['pub_ms']:
            return 0, 'order-conflict'
        return 1, None
    # One or both rings lack a sequence number: never prefer a newer sequenced ring over an older unsequenced ring.
    if a['mtime_ns'] < b['mtime_ns']:
        if a['pub_ms'] is not None and b['pub_ms'] is not None and a['pub_ms'] > b['pub_ms']:
            return 0, 'order-conflict'
        return -1, None
    if a['mtime_ns'] > b['mtime_ns']:
        if a['pub_ms'] is not None and b['pub_ms'] is not None and a['pub_ms'] < b['pub_ms']:
            return 0, 'order-conflict'
        return 1, None
    if (a['seq'] is None and b['seq'] is None
            and a['pub_ms'] is not None and b['pub_ms'] is not None and a['pub_ms'] != b['pub_ms']):
        return (-1, None) if a['pub_ms'] < b['pub_ms'] else (1, None)
    reason = 'mixed-meta-same-mtime' if (a['seq'] is not None) != (b['seq'] is not None) else 'same-mtime-tie'
    return 0, reason


def order_rings(directory):
    """List waiting *.md ring paths in conservative per-target publication order.

    Targets whose waiting rings have corrupt metadata, conflicting seq/mtime,
    or indistinguishable same-mtime ties emit `AMBIGUOUS<TAB><target><TAB><reason>`
    so only that target is held while unambiguous targets still progress.
    """
    root = Path(directory)
    if not root.is_dir():
        return []
    resolved = root.resolve()
    fence_root = resolved / '.watcher' / 'fence'
    meta_dir = root / '.watcher' / 'meta'
    by_target = {}
    with target_lock(fence_root, '_pub'):
        for entry in root.iterdir():
            if entry.name.startswith('.') or not entry.name.endswith('.md'):
                continue
            try:
                st = entry.lstat()
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            pub_ms, seq, err = _parse_ring_meta(meta_dir / entry.name)
            target = entry.name.split('--')[0]
            by_target.setdefault(target, []).append(dict(
                path=str(entry),
                name=entry.name,
                mtime_ns=st.st_mtime_ns,
                pub_ms=pub_ms,
                seq=seq,
                err=err,
            ))
    ambiguous = []
    ordered_groups = []
    for target in sorted(by_target):
        group = by_target[target]
        corrupt = next((item['err'] for item in group if item['err'] is not None), None)
        if corrupt is not None:
            ambiguous.append('AMBIGUOUS\t%s\t%s' % (target, corrupt))
            continue
        if len(group) == 1:
            ordered_groups.append((group[0]['mtime_ns'], target, group))
            continue
        n = len(group)
        before_count = [0] * n
        reason = None
        for i in range(n):
            for j in range(i + 1, n):
                cmp_val, cmp_reason = _compare_rings(group[i], group[j])
                if cmp_val == 0:
                    reason = cmp_reason
                    break
                if cmp_val < 0:
                    before_count[j] += 1
                else:
                    before_count[i] += 1
            if reason is not None:
                break
        if reason is not None:
            ambiguous.append('AMBIGUOUS\t%s\t%s' % (target, reason))
            continue
        if sorted(before_count) != list(range(n)):
            ambiguous.append('AMBIGUOUS\t%s\torder-cycle' % target)
            continue
        ranked = [None] * n
        for idx, pos in enumerate(before_count):
            ranked[pos] = group[idx]
        ordered_groups.append((ranked[0]['mtime_ns'], target, ranked))
    ordered_groups.sort(key=lambda item: (item[0], item[1]))
    lines = list(ambiguous)
    for _, _, ranked in ordered_groups:
        lines.extend(item['path'] for item in ranked)
    return lines


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('reconcile', 'reconcile-all', 'reserve', 'record-outcome', 'release-refused', 'mark-interrupted', 'status', 'message', 'body', 'order-rings', 'publish-ring'))
    parser.add_argument('--dir', required=True)
    parser.add_argument('--codex-home', default=os.environ.get('CODEX_HOME', str(Path.home() / '.codex')))
    for name in ('target', 'ring', 'ring-file', 'transport', 'attempt', 'outcome',
                 'agy-workspace', 'agy-mailbox', 'agy-project', 'epoch-ms', 'ext'):
        parser.add_argument('--' + name)
    args = parser.parse_args()
    if args.command == 'order-rings':
        for line in order_rings(args.dir):
            print(line)
        return 0
    if args.command == 'publish-ring':
        if not args.ring_file or not args.ring or not args.ext or args.epoch_ms is None or not args.epoch_ms.isdigit():
            raise ValueError('ring-file, ring, ext, and non-negative --epoch-ms required')
        print(publish_ring(args.dir, args.ring_file, args.ring, args.ext, int(args.epoch_ms)))
        return 0
    if args.command in ('message', 'body'):
        raw = read_file(args.ring_file) if args.ring_file else None
        if not valid_ring(args.ring) or raw is None or not normalized(raw):
            raise ValueError('invalid message source')
        if args.command == 'body':
            sys.stdout.write(normalized(raw))
        else:
            print('Doorbell [%s] (mailroom fallback, queued): %s' % (args.ring, normalized(raw)))
        return 0
    if args.target:
        return operate(args, args.target)
    if args.command not in ('reconcile-all', 'status'):
        parser.error('--target required')
    directory = Path(args.dir)
    targets = {p.stem for p in (directory / '.watcher/fence').glob('*.json')}
    for sub in ('.watcher/unknown', '.watcher/sending', '.claimed', '.watcher/escalating'):
        targets.update(p.name.split('--')[0] for p in (directory / sub).glob('*.md'))
    failed = False
    for target in sorted(targets):
        try:
            operate(args, target)
        except (OSError, ValueError, TypeError, KeyError) as error:
            print('BLOCKED\t%s\tmalformed\t%s' % (target, error), file=sys.stderr)
            failed = True
    return 1 if failed else 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, TypeError, KeyError) as error:
        print('fence blocked: %s' % error, file=sys.stderr)
        sys.exit(1)
