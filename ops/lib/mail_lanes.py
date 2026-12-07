"""One strict LANES.tsv resolver. Legacy parsing exists only in the offline migrator.

Python calls read_lanes/resolve; shell and Node call this file's JSON/field API.
No resolver fallback, provider calls, model state, history reads or table dual-write.
"""
import mail_config as config
import argparse
from contextlib import contextmanager, ExitStack
import csv
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
from mail_check import KEY, RESERVED, instant

FIELDS = ('key', 'name', 'home', 'role', 'active_provider', 'claude_address',
          'codex_address', 'antigravity_address', 'generation')
PROVIDERS = ('claude', 'codex', 'antigravity')
ROLES = ('operator', 'oracle', 'standby-oracle', 'bridge')
UUID = r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}'
PLACEHOLDERS = {'none', 'pending', '-', 'null', 'unknown'}
MAX_TABLE = 1024 * 1024


def safe_key(key):
    if not isinstance(key, str) or not KEY.fullmatch(key) or key in RESERVED:
        raise ValueError('invalid lane key')
    return key


def clean(value):
    return isinstance(value, str) and not any(ord(c) < 32 or ord(c) == 127 for c in value) and value == value.strip()


def validate_rows(rows):
    lanes, addresses = {}, set()
    primary = standby = 0
    for source in rows:
        if set(source) != set(FIELDS):
            raise ValueError('invalid lane fields')
        row = dict(source)
        if any(not isinstance(row[f], str) or not clean(row[f]) for f in FIELDS if f != 'generation'):
            raise ValueError('invalid lane cell')
        key = safe_key(row['key'])
        if key in lanes:
            raise ValueError('duplicate lane key')
        provider, role = row['active_provider'], row['role']
        if provider not in PROVIDERS or role not in ROLES:
            raise ValueError('invalid provider or role')
        if role == 'bridge' and key != 'bridge-' + provider:
            raise ValueError('each bridge has its own provider-specific key')
        if isinstance(row['generation'], bool) or not re.fullmatch(r'[1-9][0-9]*', str(row['generation'])):
            raise ValueError('invalid generation')
        if not row['name'] or row['name'].lower() in PLACEHOLDERS:
            raise ValueError('lane name required')
        home = row['home']
        if not home.startswith('/') or '..' in Path(home).parts or os.path.normpath(home) != home:
            raise ValueError('absolute normalized lane home required')
        for family in PROVIDERS:
            address = row[family + '_address']
            if not isinstance(address, str) or not clean(address):
                raise ValueError('invalid address cell')
            if not address:
                continue
            if address.lower() in PLACEHOLDERS or any(c.isspace() for c in address):
                raise ValueError('placeholder or whitespace address')
            if family == 'codex' and not re.fullmatch(UUID, address):
                raise ValueError('Codex address must be an exact UUID')
            if family == 'claude' and not re.fullmatch('local_' + UUID, address):
                raise ValueError('Claude address must be an exact local UUID')
            # Antigravity addresses are opaque native identifiers, not inferred UUIDs.
            identity = (family, address.lower() if family != 'antigravity' else address)
            if identity in addresses:
                raise ValueError('ambiguous provider address')
            addresses.add(identity)
        if not row[provider + '_address']:
            raise ValueError('active provider address required')
        if role == 'oracle':
            primary += 1
        if role == 'standby-oracle':
            standby += 1
        if primary > 1 or standby > 1:
            raise ValueError('ambiguous Oracle role')
        row['generation'] = int(row['generation'])
        lanes[key] = row
    if not lanes:
        raise ValueError('empty lane table')
    return lanes


def read_bytes(path, limit=MAX_TABLE):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > limit:
            raise ValueError('lane metadata is not a bounded regular file')
        chunks, total = [], 0
        while True:
            chunk = stream.read(16 * 1024)
            if not chunk: break
            total += len(chunk)
            if total > limit: raise ValueError('lane metadata exceeds size bound')
            chunks.append(chunk)
        data = b''.join(chunks)
        after = os.fstat(stream.fileno())
        signature = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
        if len(data) > limit or signature(before) != signature(after):
            raise ValueError('lane metadata changed during read')
        return data


def parse_lanes(data):
    reader = csv.reader(io.StringIO(data.decode('utf-8'), newline=''), delimiter='\t', strict=True)
    if tuple(next(reader, ())) != FIELDS:
        raise ValueError('LANES.tsv header does not match version-one schema')
    rows = []
    for cells in reader:
        if len(cells) != len(FIELDS):
            raise ValueError('invalid lane row width')
        rows.append(dict(zip(FIELDS, cells)))
    return validate_rows(rows)


def read_lanes(path):
    return parse_lanes(read_bytes(path))


def encode_lanes(lanes):
    rows = validate_rows(lanes.values())
    out = io.StringIO(newline='')
    writer = csv.writer(out, delimiter='\t', lineterminator='\n')
    writer.writerow(FIELDS)
    writer.writerows([row[f] for f in FIELDS] for row in rows.values())
    return out.getvalue().encode('utf-8')


def resolve(lanes, key, *, include_standby=False):
    row = lanes.get(safe_key(key))
    if row is None:
        raise ValueError('unknown lane')
    if row['role'] == 'standby-oracle' and not include_standby:
        raise ValueError('standby Oracle is parked')
    return {**row, 'provider': row['active_provider'],
            'address': row[row['active_provider'] + '_address'],
            'dispatchable': row['role'] != 'standby-oracle'}


def validate_caller(lanes, key, generation, provider, address):
    """Routing claims, not authentication. Standby never activates by matching claims."""
    if key not in lanes:
        raise ValueError('unknown lane')
    row = lanes[key]
    return (row['role'] != 'standby-oracle' and provider in PROVIDERS
            and row['generation'] == generation and row['active_provider'] == provider
            and row[provider + '_address'] == address)


KEEPER_FIELDS = ('holder', 'session', 'since', 'note')
KEEPER_MAX = 4096


def parse_keeper(raw):
    """The existing four-line configured Oracle keeper (ORACLE-LOCK) format."""
    if len(raw) > KEEPER_MAX:
        raise ValueError('Oracle keeper exceeds bound')
    lines = raw.decode('utf-8').splitlines()
    if len(lines) != len(KEEPER_FIELDS) or not raw.endswith(b'\n'):
        raise ValueError('invalid Oracle keeper')
    keeper = {}
    for name, line in zip(KEEPER_FIELDS, lines):
        key, sep, value = line.partition('=')
        if key != name or not sep or not value or not clean(value):
            raise ValueError('invalid Oracle keeper')
        keeper[key] = value
    if keeper['holder'] not in PROVIDERS:
        raise ValueError('invalid Oracle keeper provider')
    address = keeper['session']
    if (any(c.isspace() for c in address) or address.lower() in PLACEHOLDERS
            or (keeper['holder'] == 'codex' and not re.fullmatch(UUID, address))
            or (keeper['holder'] == 'claude' and not re.fullmatch('local_' + UUID, address))):
        raise ValueError('invalid Oracle keeper address')
    instant(keeper['since'])
    return keeper


def encode_keeper(keeper):
    if not isinstance(keeper, dict) or set(keeper) != set(KEEPER_FIELDS):
        raise ValueError('invalid Oracle keeper fields')
    raw = ''.join(k + '=' + keeper[k] + '\n' for k in KEEPER_FIELDS).encode('utf-8')
    parse_keeper(raw)
    return raw


def read_keeper(root):
    """Existing keeper at the configured path; never a routing projection or approval."""
    raw = read_bytes(config.keeper(root), KEEPER_MAX)
    return parse_keeper(raw), digest(raw)


def keeper_matches(root, route):
    """Joint role/route/keeper check, NOT caller or native authentication.

    Shared by the switch controller and canonical fetch admission so both use
    one predicate. Non-Oracle roles never read the keeper; missing, malformed or
    mismatched keeper fails closed for the primary role.
    """
    if route['role'] == 'standby-oracle':
        return False
    if route['role'] != 'oracle':
        return True
    try:
        keeper, _ = read_keeper(root)
        return keeper['holder'] == route['provider'] and keeper['session'] == route['address']
    except (OSError, ValueError, UnicodeError):
        return False


def fetch_admitted(root, lanes, key, generation, provider, address):
    """Canonical fetch admission: exact LANES routing claim, plus, for the primary
    role only, the configured Oracle key and an exact keeper provider/address match.

    Metadata consistency only; never caller authentication, approval or native
    authority. Ordinary operator/bridge admission is exactly validate_caller.
    """
    if not validate_caller(lanes, key, generation, provider, address):
        return False
    row = lanes[key]
    if row['role'] != 'oracle':
        return True
    if key != config.oracle_key():
        return False
    return keeper_matches(root, resolve(lanes, key))


@contextmanager
def directory_lock(directory):
    """Flock the directory inode, also used by mail next; no extra state file."""
    directory = Path(directory).absolute()
    for part in [directory, *directory.parents]:
        if part.is_symlink() or not part.is_dir():
            raise ValueError('unsafe lock directory')
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield directory
    finally:
        os.close(fd)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def publish_lanes(root, proposed, expected_sha256):
    """Compare-and-swap routing writer; no provider mutation.

    Serialize whole-table writers on operators/, then changed lane inboxes in
    sorted order. Fetch takes only its lane lock and rereads the table under it.
    CAS rejects stale plans, and every changed existing row bumps generation once.
    Provisioning/removing identities is deliberately outside this routing writer.
    """
    root = Path(root)
    table = config.lanes(root)
    proposed = validate_rows(proposed.values())
    data = encode_lanes(proposed)
    with directory_lock(table.parent), ExitStack() as stack:
        before = read_bytes(table)
        if digest(before) != expected_sha256:
            raise ValueError('stale lane table; regenerate the plan')
        current = parse_lanes(before)
        if set(current) != set(proposed):
            raise ValueError('routing writer cannot add or remove identities')
        changed = [k for k in current if current[k] != proposed[k]]
        for key in changed:
            old, new = current[key], proposed[key]
            if any(old[f] != new[f] for f in ('key', 'name', 'home', 'role')):
                raise ValueError('routing writer cannot change lane ownership or role')
            if new['generation'] != old['generation'] + 1:
                raise ValueError('route change requires exactly one generation increment')
            if all(old[f] == new[f] for f in FIELDS if f != 'generation'):
                raise ValueError('generation-only update is not a route change')
        for key in sorted(changed):
            stack.enter_context(directory_lock(config.inbox(root) / key))
        # Detect non-cooperating edits while waiting for a fetch to finish.
        if read_bytes(table) != before:
            raise ValueError('lane table changed while waiting for fetch')
        if not changed:
            return {'changed': [], 'sha256': digest(before), 'readback': True}
        tmp = None
        try:
            fd, tmp = tempfile.mkstemp(prefix='.LANES-', dir=table.parent)
            with os.fdopen(fd, 'wb') as stream:
                stream.write(data); stream.flush(); os.fsync(stream.fileno())
            os.replace(tmp, table); tmp = None
            fd = os.open(table.parent, os.O_RDONLY | os.O_DIRECTORY)
            try: os.fsync(fd)
            finally: os.close(fd)
            if read_bytes(table) != data:
                raise ValueError('lane publication readback mismatch')
        finally:
            if tmp is not None: os.unlink(tmp)
        return {'changed': sorted(changed), 'sha256': digest(data), 'readback': True}



def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=config.root())
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('resolve'); p.add_argument('key'); p.add_argument('--field', choices=FIELDS + ('provider', 'address', 'dispatchable'))
    p.add_argument('--include-standby', action='store_true')
    p = sub.add_parser('list'); p.add_argument('--role', choices=ROLES, action='append'); p.add_argument('--provider', choices=PROVIDERS)
    p.add_argument('--format', choices=('json', 'tsv', 'keys'), default='json'); p.add_argument('--fields', default=','.join(FIELDS))
    sub.add_parser('compat')
    p = sub.add_parser('find'); p.add_argument('provider', choices=PROVIDERS); p.add_argument('address'); p.add_argument('--field', choices=FIELDS + ('provider', 'address', 'dispatchable'))
    args = parser.parse_args(argv)
    try:
        lanes = read_lanes(config.lanes(args.root))
        if args.command == 'compat':
            for row in lanes.values():
                if row['role'] in ('bridge','standby-oracle'): continue
                route = resolve(lanes,row['key'])
                print('\t'.join((row['key'],row['name'],row['home'],route['address'],route['provider'])))
        elif args.command == 'resolve':
            row = resolve(lanes, args.key, include_standby=args.include_standby)
            print(row[args.field] if args.field else json.dumps(row, sort_keys=True))
        elif args.command == 'find':
            hits = [r for r in lanes.values() if r[args.provider + '_address'] == args.address]
            if len(hits) != 1: raise ValueError('address missing or ambiguous')
            row = resolve(lanes, hits[0]['key'], include_standby=True)
            print(row[args.field] if args.field else json.dumps(row, sort_keys=True))
        else:
            selected = [r for r in lanes.values() if (not args.role or r['role'] in args.role)
                        and (not args.provider or r['active_provider'] == args.provider)]
            if args.format == 'keys': print('\n'.join(r['key'] for r in selected))
            elif args.format == 'tsv':
                fields = args.fields.split(',')
                if not fields or len(set(fields)) != len(fields) or set(fields) - set(FIELDS):
                    raise ValueError('invalid output fields')
                print('\t'.join(fields))
                for row in selected: print('\t'.join(str(row[f]) for f in fields))
            else: print(json.dumps(selected, sort_keys=True))
        return 0
    except (OSError, ValueError, csv.Error) as exc:
        print('lanes: ' + str(exc), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
