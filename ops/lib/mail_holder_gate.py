"""Holder-approval gate: cooperative current-holder process join, the owner's
opt-in relay grant, and the dated source-journal check.

Cooperative filesystem and process metadata only; never a same-UID security
boundary, caller authentication or proof of human origin.
"""
import datetime as dt
import os
from pathlib import Path
import re
import stat
import subprocess

GRANT_ID = 'authority'
FILE_LIMIT = 1024 * 1024
HEADING_DATE = re.compile(r'^#{1,6}\s.*?(\d{4}-\d{2}-\d{2})', re.M)


def process(pid):
    try:
        result = subprocess.run(['/bin/ps', '-p', str(pid), '-o', 'ppid=,uid=,lstart='],
                                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                timeout=2, check=False, env={'LC_ALL': 'C', 'TZ': 'UTC'})
        fields = result.stdout.strip().split(None, 2)
        if result.returncode or len(fields) != 3:
            return None
        return int(fields[0]), int(fields[1]), fields[2]
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def _claude_record(address, metadata_only=True):
    from mail_adapters import claude_record
    return claude_record(address, metadata_only=metadata_only)


def current(root, holder, *, ancestry=True, expected=None, record_reader=None,
            process_reader=process, caller_pid=None, caller_uid=None, caller_cwd=None):
    """Current Claude holder: existing bounded host record plus stable process ancestry.

    Only a Claude holder has a verified local process record; other holder
    providers are refused by the caller as unsupported before this runs.
    """
    record_reader = record_reader or _claude_record
    try:
        if holder['role'] != 'oracle' or holder['provider'] != 'claude':
            raise ValueError()
        cwd = Path(caller_cwd or Path.cwd()).resolve(strict=True)
        home = Path(holder['home']).resolve(strict=True)
        if ancestry and cwd != home:
            raise ValueError()
        record = record_reader(holder['address'], metadata_only=True)
        pid = record['pid']
        if type(pid) is not int or pid < 1 or record.get('hostSessionId') != holder['address']:
            raise ValueError()
        if Path(record['cwd']).resolve(strict=True) != home:
            raise ValueError()
        uid = os.getuid() if caller_uid is None else caller_uid
        before = process_reader(pid)
        if before is None or before[1] != uid or before[2] == '':
            raise ValueError()
        if ancestry:
            seen, cursor = set(), os.getpid() if caller_pid is None else caller_pid
            for _ in range(24):
                if cursor == pid:
                    break
                if cursor < 1 or cursor in seen:
                    raise ValueError()
                seen.add(cursor)
                node = process_reader(cursor)
                if node is None or node[1] != uid:
                    raise ValueError()
                cursor = node[0]
            else:
                raise ValueError()
            if cursor != pid:
                raise ValueError()
        if process_reader(pid) != before:
            raise ValueError()
        again = record_reader(holder['address'], metadata_only=True)
        if again.get('pid') != pid or again.get('hostSessionId') != holder['address'] or again.get('cwd') != record['cwd']:
            raise ValueError()
        value = {'provider': 'claude', 'address': holder['address'],
                 'generation': holder['generation'], 'pid': pid, 'uid': uid,
                 'start': before[2], 'home': str(home)}
        if expected is not None and value != expected:
            raise ValueError()
        return value
    except (OSError, KeyError, TypeError, ValueError):
        raise ValueError('approval caller refused') from None


def _read_bytes(path):
    """Bounded, no-follow read of one regular file (type checked on the open fd)."""
    fd = os.open(Path(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError()
        stream = os.fdopen(fd, 'rb')
    except BaseException:
        os.close(fd)
        raise
    with stream:
        raw = stream.read(FILE_LIMIT + 1)
    if len(raw) > FILE_LIMIT:
        raise ValueError()
    return raw


def _read(path):
    return _read_bytes(path).decode('utf-8', 'strict')


def grant_registry_from_routes(rows):
    import grants
    return grants.registry_from_lanes(rows)


def relay_granted(grants_path, lane, oracle_key, registry, *, provider, today=None, expected=None,
                  source_format='canonical', providers_source=''):
    """True only when the owner's whole grants file is valid under the canonical
    grammar (ops/lib/grants.py parse_text/validate) and carries exactly one live
    `authority` grant with `codex: yes` whose actors expand to this operator.

    registry: configured keys and optional verified roles. Explicit Bridge actors may
    validate the complete source but never join operators/lanes or become relay targets. expected: the exact bytes the caller snapshotted.
    Read-only; never renders. The template ships the grant inactive.
    """
    try:
        raw = _read_bytes(grants_path)
        if expected is not None and raw != expected:
            return False
        text = raw.decode('utf-8', 'strict')
        if '\r' in text:  # Existing relay contract requires unambiguous LF source bytes
            return False
        import grants
        reg = grants.GrantRegistry({str(k): (str(v[0]), str(v[1])) for k, v in registry.items()},
                                   getattr(registry, 'roles', None))
        roles = getattr(reg, 'roles', None)
        if roles is not None and roles.get(lane) != 'operator':
            return False
        if provider != 'codex' or oracle_key not in reg or lane == oracle_key or lane not in reg:
            return False
        import grants  # canonical grammar; imports with empty defaults, renders nothing
        day = today or dt.date.today()
        expanded = grants.expand_provider_references(text, providers_source)
        src = grants.validate(grants.parse_text(expanded, source_format=source_format), reg, oracle=oracle_key)
        if src['sha'] != grants.sha(expanded):
            return False
        found = [g for g in src['grants'] if g['id'] == GRANT_ID]
        if len(found) != 1 or found[0]['codex'] is not True:
            return False
        expiry = found[0]['expires']
        if expiry not in ('never', 'standing') and dt.date.fromisoformat(expiry) < day:
            return False
        return lane in grants.expand(found[0]['actors'], reg, oracle=oracle_key)
    except Exception:  # noqa: BLE001 - any read, decode, grammar or validation failure grants nothing
        return False


def journal_has(journal_path, words, date):
    """The exact words appear in the owner's journal under a heading carrying DATE.

    Retrieved words are never approval on their own; this only refuses words the
    owner's dated source does not contain.
    """
    try:
        text = _read(journal_path)
    except (OSError, ValueError, UnicodeDecodeError):
        return False
    if not words.strip():
        return False
    start = text.find(words)
    while start != -1:
        headings = [m for m in HEADING_DATE.finditer(text, 0, start)]
        if headings and headings[-1].group(1) == date:
            return True
        start = text.find(words, start + 1)
    return False
