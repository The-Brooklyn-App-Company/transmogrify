"""File mail API. Files prove sent/read; rings and handling are separate stages."""
import mail_config as config
import argparse
from contextlib import contextmanager
import datetime as dt
import ctypes
import json
import os
from pathlib import Path
import re
import stat
import sys
import uuid

import mail_check as check
from mail_lanes import read_lanes, validate_caller, fetch_admitted, PROVIDERS, directory_lock

BUDGET = 24 * 1024
READ_CHUNK = 16 * 1024
MODES = ('queue', 'steer')
NOTE_MAX = 1200
HOLD_MAX_REVIEW = dt.timedelta(days=14)
SHOW_MAX = 1024 * 1024  # Explicit single-note legacy lookup; never a bulk export.
# Oracle header preview reads at most this prefix (envelope included) to find
# the first three body lines; past it, metadata-only fallback. Finite and well
# under SHOW_MAX; large enough for long legacy topics and the bounded switch-in.
PREVIEW_MAX = 64 * 1024
LEGACY_SUFFIXES = ('approve','inline')  # immutable filename compatibility, never authority
# Ambiguous separators/controls: C0 except TAB/LF, DEL, C1, U+2028, U+2029.
# CR is allowed only as the CR of a CRLF line ending (normalised by note_lines).
AMBIGUOUS = re.compile('[\x00-\x08\x0b-\x1f\x7f-\x9f  ]')


def note_lines(text):
    """Split on actual LF only; one CR before LF is a CRLF ending, any other CR refused."""
    if text.endswith('\r'):
        raise ValueError('note contains a bare carriage return')
    lines = [line[:-1] if line.endswith('\r') else line for line in text.split('\n')]
    if any(AMBIGUOUS.search(line) for line in lines):
        raise ValueError('note contains an ambiguous line separator or control character')
    return lines


def note_headers(lines):
    """Header SYNTAX of the first three lines (KIT K-09); no body or size rules."""
    if len(lines) < 3 or any(AMBIGUOUS.search(line) for line in lines[:3]):
        raise ValueError('invalid note format')
    if not re.fullmatch(r'[^→]+ → [^:→]+: \S.*', lines[0]):
        raise ValueError('note requires from → to: summary')
    if not re.fullmatch(r'Needs: (?:none|(?:decision|unblock): \S.*)', lines[1]):
        raise ValueError('note requires Needs header')
    if not re.fullmatch(r'Stage: (?:requested|received|working|returned|merged|deployed|accepted) — (?:seen|inferred): \S.*', lines[2]):
        raise ValueError('note requires Stage and evidence qualifier')
    return lines[:3]


def validate_note_body(body):
    """Operator CLI note format (KIT K-09), enforced only by public `mail send`.
    Library send() keeps arbitrary bodies for typed producers. Claims in a note
    supply no authority."""
    if not isinstance(body, str) or len(body.encode('utf-8')) > NOTE_MAX:
        raise ValueError('note exceeds 1200 UTF-8 bytes')
    lines = note_lines(body)
    if lines and lines[-1] == '':
        lines.pop()  # trailing newline ends the last line; it is not a line
    if len(lines) < 4:
        raise ValueError('invalid note format')
    note_headers(lines)
    evidence = [line for line in lines if line.startswith('Evidence:')]
    if len(evidence) != 1 or not re.fullmatch(r'Evidence: \S+', evidence[0]):
        raise ValueError('note requires one Evidence path')
    bullets = [line for line in lines[3:] if re.match(r'^(?:[-*+] |[0-9]+[.)] )', line)]
    if len(bullets) > 6:
        raise ValueError('note permits at most six top-level bullets')
    return lines[:3]


def send_selector(lanes, selector):
    """Public CLI send convenience only; library send() keeps exact keys, so
    programmatic and automation identities never become aliases."""
    if selector in lanes:
        return selector
    folded = selector.casefold()
    exact = [k for k, row in lanes.items() if row['name'].casefold() == folded]
    matches = exact or [k for k, row in lanes.items()
                        if folded and (k.casefold().startswith(folded) or row['name'].casefold().startswith(folded))]
    if len(matches) == 1:
        return matches[0]
    valid = ', '.join(k + ' (' + row['name'] + ')' for k, row in sorted(lanes.items()))
    raise ValueError(('ambiguous' if matches else 'unknown') + ' destination; valid lanes: ' + valid)


def oracle_preview(raw, size, lane, token):
    """Emit the first three body lines verbatim when they are standard headers
    and lie wholly within `raw` (a PREVIEW_MAX prefix, or the whole note when
    len(raw) == size). Header syntax only: a library-published body larger than
    the operator CLI limit still previews. Never truncates a header line;
    otherwise metadata only, never a generated digest."""
    pointer = 'mail show ' + token + ' --lane ' + lane + ' --gen N --provider PROVIDER --address ADDRESS'
    try:
        body = raw.split(b'\n\n', 2)[2]
        parts = body.split(b'\n', 3)
        if len(parts) < 4 and not (len(raw) == size and len(parts) == 3):
            raise ValueError('header lines not wholly inside preview bound')
        selected = b'\n'.join(parts[:3]) + (b'\n' if len(parts) == 4 else b'')
        headers = note_headers(note_lines(selected.decode('utf-8')))
        return ('Note: ' + token + '\n' + '\n'.join(headers) + '\n').encode()
    except (ValueError, IndexError, UnicodeError):
        return ('Legacy or nonconforming note; bytes: ' + str(size) + '\nLookup: ' + pointer + '\n').encode()


def key(value):
    if not check.KEY.fullmatch(value) or value in check.RESERVED:
        raise ValueError('invalid lane')
    return value


def folder(path, *, create=False):
    # Refuse symlink components even when the final component is absent.
    path = Path(path).absolute()
    for part in reversed([path, *path.parents]):
        if part.exists() or part.is_symlink():
            if part.is_symlink() or not part.is_dir():
                raise ValueError('unsafe mail folder')
        elif create:
            part.mkdir(mode=0o700)
        else:
            raise FileNotFoundError('mail folder missing')
    return path


@contextmanager
def lane_lock(root, lane, *, create=False):
    directory = folder(config.inbox(root) / key(lane), create=create)
    with directory_lock(directory):
        yield directory


def identity(name):
    if not check.basename(name):
        raise ValueError('invalid note name')
    stem = name[:-3]
    for mode in MODES + LEGACY_SUFFIXES:
        if stem.endswith('--' + mode):
            return stem[:-len(mode)-2]
    return stem


def mode(name):
    return next((m for m in MODES if name.endswith('--' + m + '.md')), 'queue')


def display_mode(name):
    return 'untrusted-legacy-suffix' if any(name.endswith('--'+suffix+'.md') for suffix in LEGACY_SUFFIXES) else mode(name)


def notes(directory):
    return sorted((p for p in directory.iterdir() if check.basename(p.name)), key=lambda p: (p.lstat().st_mtime_ns, p.name))


def find(directory, value):
    if not value or '/' in value or '\x00' in value:
        raise ValueError('invalid note identity')
    if config.is_archive_lane(directory):
        # v1 receipts: flat compatibility plus deterministic retained bucket.
        names = {value, value+'.md', *(value+'--'+m+'.md' for m in MODES + LEGACY_SUFFIXES)}
        names = {n for n in names if check.basename(n) and (n == value or identity(n) == value)}
        retained_root=directory/'.receipts-v1'
        if os.path.lexists(retained_root):folder(retained_root)
        matches = []
        for name in names:
            token = identity(name)
            bucket = __import__('hashlib').sha256(token.encode()).hexdigest()[:2]
            for path in (directory/name, directory/'.receipts-v1'/bucket/name):
                if os.path.lexists(path):
                    folder(path.parent)
                    check.regular(path)
                    matches.append(path)
    else:
        matches = [p for p in notes(directory) if p.name == value or identity(p.name) == value]
    if len(matches) > 1:
        raise ValueError('duplicate note identity')
    return matches[0] if matches else None


def holds(root, lane, name):
    result = []
    for path in config.legacy_hold_paths(root,lane):
        if os.path.lexists(path):
            result.append({'path':str(path),'valid':False,'owner':None,'review_at':None})
    for directory, suffix in ((config.inbox(root) / 'state', '.json'), (config.inbox(root) / 'logs', '')):
        for held_name in (None, name):
            path = directory / (('hold-' + lane) if held_name is None else ('note-hold-' + lane + '--' + held_name))
            path = path.with_name(path.name + suffix)
            if os.path.lexists(path):
                data = check.hold_metadata(path)
                if held_name is None and name in data['except']:
                    continue
                owner = review = None
                if data['valid']:
                    review = check.iso(data['review'])
                    # Only valid metadata is exposed, never held payload.
                    if suffix:
                        owner = check.json_file(path).get('owner')
                result.append({'path': str(path.relative_to(root)), 'valid': data['valid'],
                               'owner': owner, 'review_at': review})
    return result


# Holder-approval relay. One builder for the emitted body and its template tests:
# the whole body is exactly these five parts, no header, footer or preamble.
APPROVAL_PREFIX = "The owner's words (verbatim):\n"
APPROVAL_DATE, APPROVAL_ACTION, APPROVAL_TARGET = '\nDecision date: ', '\nAction: ', '\nTarget: '
APPROVAL_TTL = 120
APPROVAL_KEYS = frozenset({'version', 'kind', 'snapshot', 'created_at', 'date', 'action', 'target', 'text'})
APPROVAL_ERRORS = frozenset({
    'approval mode arguments refused', 'approval input refused', 'approval words not in journal',
    'approval relay not granted', 'approval route refused', 'approval holder unsupported',
    'approval target unsupported', 'approval route changed', 'approval caller refused',
    'approval held', 'approval native helper unavailable', 'approval envelope refused'})


def approval_suffix(date, action, target):
    return APPROVAL_DATE + date + APPROVAL_ACTION + action + APPROVAL_TARGET + target


def approval_text(words, date, action, target, *, today=None):
    if not all(isinstance(v, str) for v in (words, date, action, target)) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', date):
        raise ValueError('approval input refused')
    try:
        decision = dt.date.fromisoformat(date)
    except ValueError:
        raise ValueError('approval input refused') from None
    if (decision > (today or dt.date.today()) or not words.strip() or not action.strip()
            or not target.strip() or len(action.encode()) > 1024 or len(target.encode()) > 1024
            or any((ord(c) < 32 and c not in '\n\r\t') or 127 <= ord(c) <= 159 for c in words)
            or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in action + target)):
        raise ValueError('approval input refused')
    text = APPROVAL_PREFIX + words + approval_suffix(date, action, target)
    if len(text.encode('utf-8')) > BUDGET:
        raise ValueError('approval input refused')
    return text


def approval_words(text, date, action, target, *, today=None):
    """Inverse of approval_text; refuses any body the builder would not emit."""
    if not all(isinstance(v, str) for v in (text, date, action, target)):
        raise ValueError('approval envelope refused')
    suffix = approval_suffix(date, action, target)
    if not text.startswith(APPROVAL_PREFIX) or not text.endswith(suffix) or len(text) < len(APPROVAL_PREFIX) + len(suffix):
        raise ValueError('approval envelope refused')
    words = text[len(APPROVAL_PREFIX):len(text) - len(suffix)]
    try:
        if approval_text(words, date, action, target, today=today) != text:
            raise ValueError()
    except ValueError:
        raise ValueError('approval envelope refused') from None
    return words


def _instant(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z', value):
        raise ValueError('approval envelope refused')
    try:
        return dt.datetime.strptime(value, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=dt.timezone.utc)
    except ValueError:
        raise ValueError('approval envelope refused') from None


def approval_fresh(value, *, now=None):
    age = ((now or dt.datetime.now(dt.timezone.utc)) - _instant(value)).total_seconds()
    if not 0 <= age <= APPROVAL_TTL:
        raise ValueError('approval envelope refused')


def approval_snapshot(root, lane, *, ancestry, expected_producer=None, holder_check=None,
                      helper_check=None, today=None):
    """Current route, keeper, holder process, opt-in grant, holds and native helper."""
    from mail_lanes import read_bytes, parse_lanes, read_keeper, keeper_matches, digest, resolve
    import mail_adapters as adapters
    import mail_holder_gate as gate
    root = Path(root).resolve(strict=True)
    raw = read_bytes(config.lanes(root))
    rows = parse_lanes(raw)
    oracles = [r for r in rows.values() if r['role'] == 'oracle']
    if len(oracles) != 1 or oracles[0]['key'] != config.oracle_key():
        raise ValueError('approval route refused')
    holder = resolve(rows, oracles[0]['key'])
    route = resolve(rows, key(lane))
    if route['role'] not in ('operator', 'oracle') or route['key'] == holder['key']:
        raise ValueError('approval route refused')
    if holder['provider'] != 'claude':
        raise ValueError('approval holder unsupported')  # no verified holder process record
    if route['provider'] != 'codex':
        raise ValueError('approval target unsupported')  # no verified native exact-body path
    if not keeper_matches(root, holder):
        raise ValueError('approval route refused')
    keeper, keeper_sha = read_keeper(root)
    if keeper.get('session') != holder['address'] or keeper.get('holder', holder['provider']) != holder['provider']:
        raise ValueError('approval route refused')
    grants_raw = read_bytes(config.grants_file(root)) if config.grants_file(root).exists() else b''
    registry = gate.grant_registry_from_routes(rows)
    if route['role'] != 'operator' or not gate.relay_granted(
            config.grants_file(root), route['key'], holder['key'], registry,
            provider=route['provider'], today=today, expected=grants_raw,
            source_format=os.environ.get('AO_GRANTS_SOURCE_FORMAT', 'canonical'),
            providers_source=os.environ.get('AO_GRANTS_PROVIDERS_SOURCE', '')):
        raise ValueError('approval relay not granted')
    try:
        producer = (holder_check or gate.current)(root, holder, ancestry=ancestry, expected=expected_producer)
    except Exception:
        raise ValueError('approval caller refused') from None
    if expected_producer is not None and producer != expected_producer:
        raise ValueError('approval caller refused')
    if holds(root, holder['key'], '') or holds(root, route['key'], '') or holds(root, 'bridge-codex', ''):
        raise ValueError('approval held')
    try:
        bridge_row = adapters.bridge(root, 'codex')
        if (helper_check or adapters.helper_alive)(root, bridge_row) is not True:
            raise ValueError()
    except Exception:
        raise ValueError('approval native helper unavailable') from None
    if (read_bytes(config.lanes(root)) != raw or read_keeper(root)[1] != keeper_sha
            or (read_bytes(config.grants_file(root)) if config.grants_file(root).exists() else b'') != grants_raw):
        raise ValueError('approval route changed')
    return {'lanes': digest(raw), 'keeper': keeper_sha, 'grants': digest(grants_raw), 'producer': producer,
            'lane': route['key'], 'provider': route['provider'], 'address': route['address'],
            'generation': route['generation'], 'bridge': bridge_row['address'],
            'bridge_generation': bridge_row['generation']}


def _publish_approval(root, envelope):
    import tempfile
    import mail_adapters as adapters
    directory = adapters.helper_folder(root)
    data = json.dumps(envelope, separators=(',', ':'), sort_keys=True).encode()
    if len(data) > adapters.TRANSPORT_LIMIT:
        raise ValueError('approval input refused')
    fd, tmp = tempfile.mkstemp(prefix='.approval-', dir=directory)
    target = directory / (uuid.uuid4().hex + '.json')
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data); stream.flush(); os.fsync(stream.fileno())
        os.link(tmp, target)
    except BaseException:
        os.unlink(tmp)  # never linked under a helper-scanned name: not published
        raise
    # Visible to the helper from here on: any later failure is unknown, never retried.
    try:
        check.sync_dir(directory); os.unlink(tmp)
    except OSError:
        return 'published-unknown'
    return 'published-once'


def holder_approval(root, lane, words, date, action, target, **checks):
    """Current Claude Oracle holder relays the owner's dated words to one Codex lane.

    Exactly one helper envelope, no inbox note, ordinary ring or fallback. Published
    is not native uptake, admission or proof of human origin.
    """
    import mail_holder_gate as gate
    text = approval_text(words, date, action, target, today=checks.get('today'))
    if not gate.journal_has(config.approval_journal(root), words, date):
        raise ValueError('approval words not in journal')
    before = approval_snapshot(root, lane, ancestry=True, **checks)
    with directory_lock(config.lanes(root).parent), lane_lock(root, lane, create=True):
        if approval_snapshot(root, lane, ancestry=True, **checks) != before:
            raise ValueError('approval route changed')
        envelope = {'version': 2, 'kind': 'holder-approval', 'snapshot': before,
                    'created_at': dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
                    'date': date, 'action': action, 'target': target, 'text': text}
        try:
            outcome = _publish_approval(root, envelope)
        except (OSError, TypeError):
            raise ValueError('approval native helper unavailable') from None
    return {'path': 'codex-helper-queue', 'outcome': outcome, 'authority': 'current-claude-holder-cooperative',
            'fallback_count': 0}


def approval_consume(root, envelope, *, now=None, **checks):
    """The native helper's final check, after it has consumed the envelope."""
    import mail_holder_gate as gate
    if (not isinstance(envelope, dict) or set(envelope) != APPROVAL_KEYS
            or type(envelope['version']) is not int or envelope['version'] != 2
            or envelope['kind'] != 'holder-approval' or not isinstance(envelope['snapshot'], dict)):
        raise ValueError('approval envelope refused')
    approval_fresh(envelope['created_at'], now=now)
    words = approval_words(envelope['text'], envelope['date'], envelope['action'], envelope['target'],
                           today=checks.get('today'))
    if not gate.journal_has(config.approval_journal(root), words, envelope['date']):
        raise ValueError('approval envelope refused')
    before = envelope['snapshot']
    now_snapshot = approval_snapshot(root, before.get('lane'), ancestry=False,
                                     expected_producer=before.get('producer'), **checks)
    if now_snapshot != before:
        raise ValueError('approval route changed')
    return {'address': now_snapshot['address'], 'generation': now_snapshot['generation'], 'text': envelope['text']}


BRIDGE_SENDER = re.compile(r'(?i)^(?:bridge|mailroom)(?:[-_/\s].*)?$')
_IMPERATIVE_LEAD = (
    r'(?im)^[ \t]*'
    r'(?:[^→\n]+ → [^:→\n]+:[ \t]+|(?:[-*+]|[0-9]+[.)])[ \t]+)?'
    r'(?:[A-Za-z0-9_-]+,[ \t]+)?(?:please[ \t]+)?'
)
_CLICK_CONTROL = (
    r'(?:click|tap|press)[ \t]+(?:on[ \t]+)?(?:the[ \t]+)?'
    r'(?:(?:native|pending|approval|permission|confirmation|in-app|desktop|ui|on-screen)[ \t]+)*'
    r'(?:["\'`][^"\'`\n]{1,32}["\'`]'
    r'|(?:approve|allow|accept|confirm|continue|proceed|run|ok|yes|deny|reject|dismiss|cancel)\b'
    r'|(?:[A-Za-z0-9_-]+[ \t]+)?(?:button|control|prompt|dialog|modal|popup|banner|checkbox|toggle)\b)'
)
_APPROVE_PROMPT = (
    r'(?:approve|allow|accept)[ \t]+(?:(?:the|this|that|a)[ \t]+)?'
    r'(?:(?:pending|native|in-app|desktop|ui|approval|permission|confirmation|tool|command)[ \t]+)*'
    r'(?:prompt|dialog|modal|permission)\b'
)
BRIDGE_NATIVE_ACTION_PATTERNS = (
    re.compile(_IMPERATIVE_LEAD + _CLICK_CONTROL),
    re.compile(_IMPERATIVE_LEAD + _APPROVE_PROMPT),
    re.compile(r'(?im)^Needs:[ \t]*(?:unblock|decision):[^\n]*\b(?:' + _CLICK_CONTROL + '|' + _APPROVE_PROMPT + ')'),
)


def is_bridge_sender(lanes, sender):
    """Identify Bridge/Mailroom senders by lane role or bridge/mailroom prefix."""
    label = sender.strip() if isinstance(sender, str) else ''
    if not label:
        return False
    folded = label.casefold()
    for row in (lanes or {}).values():
        if row.get('role') == 'bridge' and folded in (row['key'].casefold(), row['name'].casefold()):
            return True
    return bool(BRIDGE_SENDER.fullmatch(label))


def lint_bridge_note(sender, body, *, topic='', lanes=None):
    """Refuse Bridge notes explicitly asking a lane for non-mail native actions."""
    if not is_bridge_sender(lanes, sender):
        return
    combined = ((topic + '\n' + body) if topic else body).replace('\r\n', '\n')
    if any(pattern.search(combined) for pattern in BRIDGE_NATIVE_ACTION_PATTERNS):
        raise ValueError('bridge notes may not ask a lane for non-mail native actions')


def refuse_file_approval(root, lane, sender, body, *, lanes=None):
    """Keep the documented owner-approval shape off ordinary Oracle file mail.

    This is a routing guard, never sender authentication or a semantic permission classifier.
    The dedicated holder mode validates authority independently.
    """
    from mail_lanes import resolve
    route = resolve(read_lanes(config.lanes(root)) if lanes is None else lanes, lane)
    if (sender.strip().casefold() == config.oracle_key().casefold() and route['provider'] == 'codex'
            and re.search(r"(?i)(?:the owner's words\s*\(verbatim\)|owner[ ,(]+verbatim)", body)):
        raise ValueError('owner approvals require --holder-approval; ordinary file mail refused')


def send(root, lane, sender, topic, body, *, steer=False, now=None, reserved_identity=None, route_claim=None):
    """Library publisher: EXACT lane key and arbitrary body for typed producers
    (capability, lifecycle, relay, switch, registry). Public `mail send` adds the
    operator note format and alias resolution in main(), never here."""
    key(lane)
    refuse_file_approval(root, lane, sender, body)
    if not sender.strip() or not topic.strip() or any('\n' in x or '\r' in x for x in (sender, topic)):
        raise ValueError('from and topic must be nonempty single lines')
    if reserved_identity is not None and not re.fullmatch(r'[0-9]{8}T[0-9]{6}Z-[0-9a-f]{32}', reserved_identity):
        raise ValueError('invalid reserved note identity')
    with lane_lock(root, lane, create=True):
        return _send_locked(root, lane, sender, topic, body, steer=steer, now=now,
                            reserved_identity=reserved_identity, route_claim=route_claim)


def _send_locked(root, lane, sender, topic, body, *, steer=False, now=None, reserved_identity=None, route_claim=None):
    key(lane)
    lanes = read_lanes(config.lanes(root))
    refuse_file_approval(root, lane, sender, body, lanes=lanes)
    if not sender.strip() or not topic.strip() or any('\n' in x or '\r' in x for x in (sender, topic)):
        raise ValueError('from and topic must be nonempty single lines')
    lint_bridge_note(sender, body, topic=topic, lanes=lanes)
    now = now or dt.datetime.now(check.UTC)
    token = reserved_identity or now.strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex
    if reserved_identity is not None and not re.fullmatch(r'[0-9]{8}T[0-9]{6}Z-[0-9a-f]{32}', reserved_identity):
        raise ValueError('invalid reserved note identity')
    urgency = 'steer' if steer else 'queue'
    name = token + '--' + urgency + '.md'
    text = ('# ' + topic + '\n\nFrom: ' + sender + '\nWritten: ' + check.iso(now) + '\nNote-ID: ' + token + '\n\n' + body)
    directory = folder(config.inbox(root) / lane)
    if route_claim is not None and not validate_caller(read_lanes(config.lanes(root)), lane,
            route_claim['generation'], route_claim['provider'], route_claim['address']):
        raise ValueError('route changed before publication')
    archive = config.sent(root) / lane
    if archive.exists():
        folder(archive)
    existing = [p for p in (find(directory, token), find(archive, token) if archive.exists() else None) if p]
    if existing:
        if reserved_identity is None:
            raise FileExistsError('note identity already exists')
        # An existing reserved publication, including a fetched archive, is
        # idempotent only for the exact envelope; never resurrect it unread.
        for path in existing:
            if path.parent == directory and holds(root, lane, path.name):
                raise ValueError('reserved publication held')
            if path.name != name or check.regular(path).st_size != len(text.encode()):
                raise ValueError('reserved identity collision')
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, 'rb') as stream:
                opened = os.fstat(stream.fileno())
                if not stat.S_ISREG(opened.st_mode) or stream.read(len(text.encode())+1) != text.encode():
                    raise ValueError('reserved identity collision')
                if signature(opened) != signature(os.fstat(stream.fileno())):
                    raise ValueError('reserved identity changed')
            if signature(check.regular(path)) != signature(opened):
                raise ValueError('reserved identity replaced')
    else:
        if reserved_identity is not None and holds(root, lane, name):
            raise ValueError('reserved publication held')
        check.publish_note(root, lane, text, note_id=name)
    return {'id': token, 'filename': name, 'lane': lane, 'sent_at': check.iso(now), 'mode': urgency,
            'rung': 'unknown'}


def rename_no_replace(source, target):
    """One urgency transition; concurrent/crashed upgrades cannot leave aliases."""
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == 'darwin':
        rc = libc.renamex_np(os.fsencode(source), os.fsencode(target), 4)  # RENAME_EXCL
    elif hasattr(libc, 'renameat2'):
        rc = libc.renameat2(-100, os.fsencode(source), -100, os.fsencode(target), 1)
    else:
        raise OSError('atomic no-replace rename unavailable')
    if rc:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def steer(root, lane, note):
    with lane_lock(root, lane) as directory:
        path = find(directory, note)
        if path is None:
            return {'ok': False, 'error': 'note-not-unread'}
        check.regular(path)
        if holds(root, lane, path.name):
            return {'ok': False, 'error': 'note-held-no-change'}
        if mode(path.name) == 'steer':
            return {'ok': True, 'id': identity(path.name), 'filename': path.name, 'mode': mode(path.name)}
        target = path.with_name(identity(path.name) + '--steer.md')
        rename_no_replace(path, target)
        check.sync_dir(directory)
        return {'ok': True, 'id': identity(target.name), 'filename': target.name, 'mode': 'steer'}


def emit(output, value):
    data = value.encode() if isinstance(value, str) else value
    result = output.write(data)
    if result != len(data):
        raise OSError('mail output short write')
    output.flush()


def signature(st):
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def unread_counts(root, lane, directory):
    pending = notes(directory)
    held = sum(bool(holds(root, lane, p.name)) for p in pending)
    return {'total_unread': len(pending), 'held': held, 'remaining': len(pending) - held}


def next_mail(root, lane, generation, provider, address, output, *, budget=BUDGET, ring=None):
    if budget < 1:
        raise ValueError('byte budget must be positive')
    if ring is not None and (type(ring) is not int or ring < 1):
        raise ValueError('ring number must be a positive integer')
    table = config.lanes(root)
    # Primary role also needs the configured keeper to jointly match (route-CAS ->
    # keeper crash gap parks both tuples); operator/bridge admission is unchanged.
    admitted = lambda: fetch_admitted(root, read_lanes(table), lane, generation, provider, address)
    if not admitted():
        emit(output, 'lane moved, you are parked\n')
        return {'parked': True, 'read': [], 'remaining': None, 'total_unread': None, 'held': None}
    headers_only = lane == config.oracle_key()
    read, used = [], 0
    with lane_lock(root, lane) as directory:
        # Recheck routing after waiting for another fetch. Nothing opened before this.
        if not admitted():
            emit(output, 'lane moved, you are parked\n')
            return {'parked': True, 'read': [], 'remaining': None, 'total_unread': None, 'held': None}
        folder(config.sent(root))  # parent provisioned by owner, never by sandbox fetch
        archive = folder(config.sent(root) / lane, create=True)
        candidates = notes(directory)
        # Reserve both count lines conservatively; final counts can only use fewer digits.
        count = str(len(candidates))
        footer_size = len((count + ' held unread; holds remain in force\n'
                           + count + ' more unread: run mail next again\n').encode())
        for path in candidates:
            if holds(root, lane, path.name):
                continue
            # Archive conflicts are detected before the payload is opened or printed.
            dest = archive / path.name
            before = check.regular(path)
            existing = find(archive, identity(path.name))
            if existing is not None:
                archived = check.regular(existing)
                if (before.st_dev, before.st_ino) == (archived.st_dev, archived.st_ino):
                    # Prior fetch flushed output and published receipt, then crashed before unlink.
                    path.unlink()
                    check.sync_dir(directory)
                    continue
                raise FileExistsError('archive conflict; unread retained')
            token = identity(path.name)
            heading = '' if headers_only else '\n--- mail ' + token + ' (' + display_mode(path.name) + ') ---\n'
            ending = '\n' if headers_only else '\n--- end mail ' + token + ' ---\n'
            envelope = len(heading.encode()) + len(ending.encode())
            if read and used + before.st_size + envelope + footer_size > budget:
                break
            # Holds and identity are rechecked immediately before opening payload.
            if holds(root, lane, path.name):
                continue
            if not admitted():
                emit(output, 'lane moved, you are parked\n')
                return {'parked': True, 'read': read, **unread_counts(root, lane, directory)}
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, 'rb') as stream:
                opened = os.fstat(stream.fileno())
                if not stat.S_ISREG(opened.st_mode) or signature(before) != signature(opened):
                    raise ValueError('note changed before read')
                emit(output, heading)
                body_bytes = 0
                preview = bytearray()
                while True:
                    chunk = stream.read(READ_CHUNK)
                    if signature(opened) != signature(os.fstat(stream.fileno())):
                        raise ValueError('note changed during read; unread retained')
                    if not chunk:
                        break
                    body_bytes += len(chunk)
                    if headers_only:
                        if len(preview) < PREVIEW_MAX:
                            preview.extend(chunk[:PREVIEW_MAX-len(preview)])
                    else:
                        emit(output, chunk)
                if body_bytes != opened.st_size:
                    raise ValueError('note size changed during read; unread retained')
                if headers_only:
                    rendered = oracle_preview(bytes(preview), opened.st_size, lane, token)
                    emit(output, rendered)
            emit(output, ending)
            if signature(check.regular(path)) != signature(opened):
                raise ValueError('note changed before archive; unread retained')
            os.link(path, dest, follow_symlinks=False)  # never replace an existing receipt
            check.sync_dir(archive)
            path.unlink()
            check.sync_dir(directory)
            read.append(token)
            used += (len(rendered) if headers_only else body_bytes) + envelope
        counts = unread_counts(root, lane, directory)
        footer = (str(counts['held']) + ' held unread; holds remain in force\n'
                  + str(counts['remaining']) + ' more unread: run mail next again\n')
        emit(output, footer)
        result = {'parked': False, 'read': read, **counts, 'bytes': used + len(footer.encode()), 'budget': budget}
        if ring is not None:
            # Same lane-then-ledger lock order as the dispatcher.
            result['ring_consumed'] = record_consumed(root, lane, generation, provider, ring, address=address)
    return result


def show_mail(root, lane, generation, provider, address, note, output):
    """Explicit own-lane lookup; no archive, receipt or consumption side effects."""
    admitted = lambda: fetch_admitted(root, read_lanes(config.lanes(root)), lane, generation, provider, address)
    if not admitted():
        emit(output, 'lane moved, you are parked\n')
        return {'parked': True}
    with lane_lock(root, lane) as directory:
        if not admitted():
            emit(output, 'lane moved, you are parked\n')
            return {'parked': True}
        unread = find(directory, note)
        archive = config.sent(root) / lane
        retained = find(folder(archive), note) if archive.exists() else None
        if unread is not None and retained is not None:
            raise ValueError('duplicate note identity')
        path = unread or retained
        if path is None:
            raise ValueError('note not found')
        # Holds apply to retained lookup too, and are checked before payload open.
        if holds(root, lane, path.name):
            raise ValueError('note held; body not opened')
        before = check.regular(path)
        if before.st_size > SHOW_MAX:
            raise ValueError('note exceeds 1 MiB explicit lookup byte budget')
        if not admitted() or holds(root, lane, path.name):
            raise ValueError('lookup admission changed')
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode) or signature(before) != signature(opened):
                raise ValueError('note changed before lookup')
            raw = stream.read(SHOW_MAX + 1)
            if len(raw) != opened.st_size or signature(opened) != signature(os.fstat(stream.fileno())):
                raise ValueError('note changed during lookup')
        if signature(check.regular(path)) != signature(opened):
            raise ValueError('note replaced during lookup')
        emit(output, raw)
    return {'parked': False, 'id': identity(path.name), 'read': unread is None}


def record_consumed(root, lane, generation, provider, ring, now=None, *, address=None):
    """Doorbell N's fetch ran for the claim-checked route. Best effort: the fetch already succeeded.

    Cooperative fetch evidence only, never a provider receipt or authority. With the
    address it settles exactly ring N for that exact target (a digest, never the raw
    address); without it, it settles nothing.
    """
    try:
        data = {'class': 'ring-consumed', 'ring': ring, 'provider': provider, 'generation': generation}
        if address is not None:
            from mail_dispatch import native_target
            data['target'] = native_target(provider, address)
        detail = json.dumps(data, separators=(',', ':'), sort_keys=True)
        check.append_ledger(root, now or dt.datetime.now(check.UTC), lane, 'ring-consumed', '-', detail)
        return 'recorded'
    except (OSError, ValueError):
        return 'unrecorded'


def hold(root, lane, owner, reason, review_at, *, note=None, long_reason=None, now=None):
    if not owner.strip() or not reason.strip():
        raise ValueError('hold requires owner and reason')
    if long_reason is not None and not isinstance(long_reason, str):
        raise ValueError('hold long_reason must be a string')
    review = check.instant(review_at)
    review_at = check.iso(review)
    now = dt.datetime.now(check.UTC) if now is None else now
    if now.tzinfo is None:
        raise ValueError('timezone required')
    now = now.astimezone(check.UTC)
    long_reason_given = bool(long_reason and long_reason.strip())
    if review > now + HOLD_MAX_REVIEW and not long_reason_given:
        raise ValueError('hold review_at exceeds the 14-day cap; pass --long-reason to record why it must be longer')
    with lane_lock(root, lane, create=True) as directory:
        if note:
            path = find(directory, note)
            if path is None:
                raise ValueError('note not unread')
            name = 'note-hold-' + lane + '--' + path.name + '.json'
        else:
            name = 'hold-' + lane + '.json'
        state = folder(config.inbox(root) / 'state', create=True)
        target = state / name
        data = {'owner': owner, 'reason': reason, 'review_at': review_at}
        if long_reason_given:
            data['long_reason'] = long_reason
        # Explicit creation only; never overwrite or infer release from a past review.
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w') as stream:
            json.dump(data, stream, sort_keys=True)
            stream.write('\n'); stream.flush(); os.fsync(stream.fileno())
        check.sync_dir(state)
    return {'held': True, 'lane': lane, 'note': note, **data}


def ledger_events(root):
    # Share the dispatcher's existing 1 MiB evidence bound. No all-ledger read.
    from mail_dispatch import bounded_events
    if not os.path.lexists(config.inbox(root) / 'mail-ledger.tsv'):
        return None
    return bounded_events(root)


def status(root, *, lane=None, note=None, hours=None, now=None):
    now = now or dt.datetime.now(check.UTC)
    ledger = ledger_events(root)
    lanes = [key(lane)] if lane else sorted({p.name for parent in (config.inbox(root), config.sent(root))
        if parent.exists() for p in parent.iterdir()
        if p.is_dir() and p.name not in check.RESERVED and check.KEY.fullmatch(p.name)})
    rows = []
    for lane in lanes:
        for read, directory in ((False, config.inbox(root) / lane), (True, config.sent(root) / lane)):
            if not directory.exists():
                continue
            folder(directory)
            from mail_dispatch import bounded_notes
            candidates = bounded_notes(directory)
            if read and note:
                retained = find(directory, note)
                if retained is not None and retained not in candidates:
                    candidates.append(retained)
            for path in candidates:
                token = identity(path.name)
                if note and note not in (token, path.name):
                    continue
                st = check.regular(path)
                if hours is not None and st.st_mtime < now.timestamp() - hours*3600:
                    continue
                events = [e for e in ledger or [] if e['lane'] == lane and e['note'] in (token, path.name)]
                held = holds(root, lane, path.name) if not read else []
                age = max(0, int(now.timestamp()-min(st.st_mtime, getattr(st, 'st_birthtime', st.st_mtime))))
                rows.append({'id': token, 'filename': path.name, 'lane': lane, 'sent': True,
                             'sent_at': check.iso(dt.datetime.fromtimestamp(min(st.st_mtime, getattr(st, 'st_birthtime', st.st_mtime)), check.UTC)),
                             'read': read, 'read_at': 'unknown', 'mode': display_mode(path.name),
                             'held': held,
                             'rung': [e for e in events if e['event'] in ('rung', 'ring', 'ring-attempt')],
                             'rung_evidence': 'recorded' if any(e['event'] in ('rung', 'ring', 'ring-attempt') for e in events) else 'unknown',
                             'events': events, 'handling': 'unknown', 'ring_semantics': 'attempt only; archive membership proves fetch',
                             'unread_age_seconds': None if read else age,
                             'overdue': not read and not held and age >= 900,
                             'hold_review_overdue': any(not h['valid'] or check.instant(h['review_at']) <= now for h in held)})
    merged = {}
    for row in rows:
        item = merged.setdefault((row['lane'], row['id']), row)
        if item is not row:
            item['file_conflict'] = True
            item['receipt_present'] = item['read'] or row['read']
            item['unread_present'] = not item['read'] or not row['read']
            item['read'] = item['receipt_present']
            item['held'] = item['held'] or row['held']
    rows = list(merged.values())
    alerts = {}
    for lane_key in lanes:
        alarm = config.inbox(root) / 'state' / (lane_key + '.check.json')
        if os.path.lexists(alarm):
            evidence = check.json_file(alarm)
            check.validate_state(evidence, lane_key)
            alerts[lane_key] = {k: evidence.get(k, 'unknown') for k in ('active', 'opened_at', 'oracle_notified', 'oracle_note', 'push_status', 'push_at')}
        else:
            alerts[lane_key] = 'unknown-no-open-alarm-marker'
    from mail_metrics import aggregates
    summary = aggregates(ledger, check.iso(now-dt.timedelta(hours=hours)) if hours is not None else None) if ledger is not None else 'unknown-missing-ledger'
    return {'ledger': 'available' if ledger is not None else 'missing-unknown', 'notes': rows, 'alerts': alerts,
            'counts': {'sent': len(rows), 'read': sum(r['read'] for r in rows),
                       'unread': sum(r.get('unread_present', not r['read']) for r in rows), 'held': sum(bool(r['held']) for r in rows)},
            'ring_to_read_latency': 'unknown', 'provider_summary': summary,
            'archive_scope': 'hot flat receipts; retained v1 receipts available by exact note ID',
            'summary_semantics': 'retained bounded custody rows; older counts unknown after maintenance; exact read times unknown'}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=config.root(), help='mail home (default profile oracle_home)')
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('check', help='independent deadline watchdog'); p.add_argument('--lane')
    p = sub.add_parser('maintain', help='explicit receipt-preserving maintenance; dry-run default'); p.add_argument('--lane', required=True); p.add_argument('--apply', action='store_true')
    p = sub.add_parser('dispatch', help='bounded rings via staged provider adapters'); p.add_argument('--lane')
    p = sub.add_parser('send', help='publish a note (body on stdin), or with --holder-approval relay the owner\'s exact dated words (stdin) to one Codex lane'); p.add_argument('lane'); p.add_argument('--from', dest='sender'); p.add_argument('--topic'); p.add_argument('--steer', action='store_true')
    p.add_argument('--holder-approval', action='store_true', help='current Claude Oracle holder only, owner opt-in grant required; needs --date, --action, --target; no inbox note or fallback'); p.add_argument('--date'); p.add_argument('--action'); p.add_argument('--target')
    p = sub.add_parser('steer', help='upgrade unread urgency, preserving stable note ID'); p.add_argument('note'); p.add_argument('--lane', required=True)
    p = sub.add_parser('next', help='fetch notes (Oracle headers only), flush before archive; --ring N records cooperative fetch'); p.add_argument('--lane', required=True); p.add_argument('--gen', type=int, required=True); p.add_argument('--provider', choices=PROVIDERS, required=True); p.add_argument('--address', required=True); p.add_argument('--max-bytes', type=int, default=BUDGET); p.add_argument('--ring', type=int)
    p = sub.add_parser('show', help='explicit own-lane full note lookup, held notes refused'); p.add_argument('note'); p.add_argument('--lane', required=True); p.add_argument('--gen', type=int, required=True); p.add_argument('--provider', choices=PROVIDERS, required=True); p.add_argument('--address', required=True)
    p = sub.add_parser('status', help='file stages and recorded ledger evidence; never provider history'); p.add_argument('note', nargs='?'); p.add_argument('--lane'); p.add_argument('--summary', nargs='?', type=float, const=24)
    p = sub.add_parser('hold', help='create hold; review date never releases it (14-day cap unless --long-reason is given)'); p.add_argument('lane'); p.add_argument('--note'); p.add_argument('--owner', required=True); p.add_argument('--reason', required=True); p.add_argument('--review-at', required=True); p.add_argument('--long-reason', help='why this hold needs a review date more than 14 days out')
    args = parser.parse_args(argv)
    root = args.root.absolute()
    try:
        if args.command == 'check':
            result = check.check(root, lane=args.lane)
            print(json.dumps(result, sort_keys=True))
            if not result['ok']:
                print(json.dumps(result, sort_keys=True), file=sys.stderr)
            return 0 if result['ok'] else 1
        elif args.command == 'maintain':
            from mail_maintenance import maintain
            result = maintain(root,args.lane,apply=args.apply)
        elif args.command == 'dispatch':
            from mail_dispatch import dispatch
            result = dispatch(root, lane=args.lane)
        elif args.command == 'send' and args.holder_approval:
            if args.sender or args.topic or args.steer or not all((args.date, args.action, args.target)):
                raise ValueError('approval mode arguments refused')
            raw = sys.stdin.buffer.read(BUDGET + 1)
            if len(raw) > BUDGET:
                raise ValueError('approval input refused')
            try:
                words = raw.decode('utf-8', 'strict')
            except UnicodeDecodeError:
                raise ValueError('approval input refused') from None
            result = holder_approval(root, args.lane, words, args.date, args.action, args.target)
        elif args.command == 'send':
            if args.date or args.action or args.target or not args.sender or not args.topic:
                raise ValueError('send arguments refused')
            body = sys.stdin.read()
            # Approvals have their separate holder gate; only ordinary operator notes use this grammar.
            lane = send_selector(read_lanes(config.lanes(root)), args.lane)
            refuse_file_approval(root, lane, args.sender, body)
            validate_note_body(body)
            result = send(root, lane, args.sender, args.topic, body, steer=args.steer)
        elif args.command == 'steer':
            result = steer(root, args.lane, args.note)
        elif args.command == 'next':
            result = next_mail(root, args.lane, args.gen, args.provider, args.address, sys.stdout.buffer, budget=args.max_bytes, ring=args.ring)
            return 0 if not result['parked'] else 3
        elif args.command == 'show':
            result = show_mail(root, args.lane, args.gen, args.provider, args.address, args.note, sys.stdout.buffer)
            return 3 if result['parked'] else 0
        elif args.command == 'hold':
            result = hold(root, args.lane, args.owner, args.reason, args.review_at, note=args.note, long_reason=args.long_reason)
        else:
            result = status(root, lane=args.lane, note=args.note, hours=args.summary)
        print(json.dumps(result, sort_keys=True))
        return 0 if result.get('ok', True) else 1
    except (OSError, ValueError, TypeError, KeyError) as error:
        message = 'mail operation refused'
        if args.command == 'send' and args.holder_approval:
            # Typed refusal class only; never the owner's words.
            message = str(error) if str(error) in APPROVAL_ERRORS else 'approval refused'
        elif args.command in ('send', 'hold') and isinstance(error, ValueError):
            message = str(error)
        print(json.dumps({'ok': False, 'error': type(error).__name__, 'message': message}), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
