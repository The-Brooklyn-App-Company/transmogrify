#!/usr/bin/python3 -I
"""Shared Codex doorbell reservation and fixture-backed receipt reconciliation.

Version 2 records live in .watcher/fence/<target>.json. A per-target kernel
lock serializes reservation/reconciliation across the watcher and fallback.
Only actual queued in-flight artifacts are adopted; closed delivery history
is not a new hold. Native steer keeps its separate per-ring journal. No clock value releases a reservation.
Native version/build compatibility is UNVERIFIED; see mailroom.md.
"""
import argparse
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import time

SAFE = re.compile(r'^[A-Za-z0-9._-]+$')
TRANSPORTS = ('t1-native', 't2-bridge', 't3-cli-queue', 'legacy')
LIMIT = 128 * 1024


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


class Fence:
    def __init__(self, directory, target, home):
        self.directory, self.target, self.home = Path(directory), target, home
        self.root = self.directory / '.watcher' / 'fence'
        self.path = self.root / (target + '.json')

    def load(self):
        if not os.path.lexists(self.path):
            return None
        raw = read_file(self.path, 16 * 1024 * 1024)
        record = json.loads(raw) if raw is not None else None
        if (not isinstance(record, dict) or record.get('version') not in (1, 2)
                or record.get('target') != self.target or not record.get('attempt_id')
                or record.get('state') not in ('reserved', 'accepted', 'unknown', 'ambiguous')):
            raise ValueError('malformed fence')
        for item in self.items(record):
            if not valid_ring(item.get('ring', '')) or not item['ring'].startswith(self.target + '--'):
                raise ValueError('malformed ring identity')
            if item.get('transport') not in TRANSPORTS:
                raise ValueError('malformed transport')
        return record

    @staticmethod
    def items(record):
        items = record.get('records') if record['state'] == 'ambiguous' else [record]
        if not isinstance(items, list) or not items or not all(isinstance(i, dict) for i in items):
            raise ValueError('malformed records')
        return items

    def settle(self, record, remove=True):
        """A terminal queued input releases only its exact queued reservation."""
        for item in self.items(record):
            print('RELEASED\t%s\t%s\t%s\t%s\t%s' % (
                self.target, item.get('state', record['state']), item['transport'], item['ring'], record['attempt_id']))
        if remove and os.path.lexists(self.path):
            self.path.unlink()
            sync_dir(self.root)

    def legacy(self, exclude=None):
        # Only actual queued in-flight custody is pending work. Historical
        # successes and native steer outcomes do not invent a queue hold.
        found = {}
        transports = {}
        origins = (('.watcher/sending', 't1-native'), ('.claimed', 't3-cli-queue'),
                   ('.watcher/unknown', 'legacy'), ('.watcher/escalating', 'legacy'))
        candidates = [(sub, transport, path) for sub, transport in origins
                      for path in (self.directory / sub).glob('*.md')
                      if (exclude is None or str(path) != str(exclude))
                      and (sub != '.watcher/sending' or path.name.endswith('--queue.md'))]
        if not candidates:
            return []  # Closed history alone never becomes a migration gate.
        log = self.directory / 'delivered' / 'log.tsv'
        if os.path.lexists(log):
            raw = read_file(log, 32 * 1024 * 1024)
            if raw is None:
                raise ValueError('unreadable active-attempt provenance')
            for line in raw.splitlines():
                cols = line.split('\t')
                if len(cols) >= 6 and cols[4] not in ('resolve', 'canary', 'echo', 'rerouted'):
                    transports[cols[2]] = cols[3]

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
            sources = [self.directory / sub / item['ring'] for sub in
                       ('.watcher/sending', '.claimed', '.watcher/escalating', 'delivered')]
            # Legacy escalating/ contains an empty unknown-outcome marker, not
            # another copy of the preserved delivered message body.
            bodies = [normalized(raw) for path in sources if (raw := read_file(path)) is not None
                      and (path.parent.name != 'escalating' or normalized(raw))]
            # Conflicting preserved sources are ambiguous, never choose one.
            body = bodies[0] if bodies and len(set(bodies)) == 1 else None
            item.update(source_body=body, source_digest=digest(body) if body else None)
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
            items = self.legacy(exclude)
            if not items:
                return None
            record = self.make(items)
            write_record(self.path, record)
        items = self.items(record)
        received = [item for item in items if receipt(self.home, self.target, item)]
        if not received:
            return record
        remaining = [item for item in items if item not in received]
        received_record = self.make(received)
        received_record['attempt_id'] = record['attempt_id']
        self.settle(received_record, remove=not remaining)
        if not remaining:
            return None
        # Exact receipts settle only their own records. Every unproved legacy
        # attempt remains in the barrier; no age or absence removes one.
        pending = self.make(remaining)
        pending['attempt_id'] = record['attempt_id']
        write_record(self.path, pending)
        return pending


def report(record, target):
    if record is None:
        print('CLEAR\t' + target)
        return 0
    print('BLOCKED\t%s\t%s\t%s\t%s\t%s\tawaiting-exact-receipt' % (
        target, record['state'], record.get('outcome', record['state']),
        Fence.items(record)[0]['ring'], record['attempt_id']))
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
            return report(fence.reconcile(), target)
        if args.command == 'reserve':
            if not valid_ring(args.ring) or not args.ring.startswith(target + '--') or args.transport not in TRANSPORTS[:3]:
                raise ValueError('invalid attempt identity')
            # This new per-ring claim is not an old send. All OTHER artifacts,
            # including same-ring delivered/unknown evidence, remain candidates.
            if fence.reconcile(exclude=args.ring_file) is not None:
                return 10
            raw = read_file(args.ring_file)
            if raw is None or not normalized(raw):
                raise ValueError('missing source')
            body = normalized(raw)
            item = dict(ring=args.ring, source_body=body, source_digest=digest(body),
                        transport=args.transport, state='reserved', anchor=capture_anchor(args.codex_home, target))
            record = fence.make([item], 'reserved')
            write_record(fence.path, record)
            print('RESERVED\t%s\t%s' % (record['attempt_id'], item['source_digest']))
            return 0
        record = fence.load()
        if args.command == 'mark-interrupted':
            # Adopt ALL legacy outstanding artifacts, not just the first ring.
            if record is None:
                items = fence.legacy()
                if not items:
                    raise ValueError('interrupted source missing')
                record = fence.make(items)
            elif record['state'] == 'reserved' and record.get('ring') == args.ring:
                record['state'] = 'unknown'
            write_record(fence.path, record)
            print('INTERRUPTED\t' + record['state'])
            return 0
        if record is None or record['attempt_id'] != args.attempt or record['state'] == 'ambiguous':
            raise ValueError('attempt mismatch')
        if args.command == 'release-refused':
            if record['state'] != 'reserved':
                raise ValueError('attempt already dispatched')
            fence.path.unlink()
            sync_dir(fence.root)
            return 0
        if args.command == 'record-outcome':
            if record['state'] != 'reserved' or args.outcome not in ('accepted', 'unknown'):
                raise ValueError('invalid outcome transition')
            record['state'] = args.outcome
            write_record(fence.path, record)
            return 0
    raise ValueError('unknown operation')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('reconcile', 'reconcile-all', 'reserve', 'record-outcome', 'release-refused', 'mark-interrupted', 'status'))
    parser.add_argument('--dir', required=True)
    parser.add_argument('--codex-home', default=os.environ.get('CODEX_HOME', str(Path.home() / '.codex')))
    for name in ('target', 'ring', 'ring-file', 'transport', 'mode', 'attempt', 'outcome', 'detail'):
        parser.add_argument('--' + name)
    args = parser.parse_args()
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
