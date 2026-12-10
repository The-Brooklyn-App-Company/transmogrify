#!/usr/bin/python3
"""Note deadline watchdog. No ledger, routing, adapter or provider-history dependency."""
import mail_config as config
import argparse
from contextlib import contextmanager
import datetime as dt
import fcntl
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
from zoneinfo import ZoneInfo

UTC = dt.timezone.utc
ET = ZoneInfo(os.environ.get('AO_MAIL_TIMEZONE', 'UTC'))
KEY = re.compile(r'^[a-zA-Z0-9][a-zA-Z0-9._-]{0,99}$')
RESERVED = {'state', 'logs', 'sent', 'doorbell'}
# Filename mode suffixes mail_cli may put on a note identity (MODES plus legacy suffixes); keep in step.
NOTE_SUFFIXES = ('queue', 'steer', 'approve', 'inline')
# Minimum open-episode duration before any phone push; self-clearing episodes under this never push.
EPISODE_PUSH_SECONDS = 600


def iso(value):
    return value.astimezone(UTC).isoformat().replace('+00:00', 'Z')


def instant(value):
    if not isinstance(value, str):
        raise ValueError('invalid timestamp')
    value = dt.datetime.fromisoformat(value.replace('Z', '+00:00'))
    if value.tzinfo is None:
        raise ValueError('timezone required')
    return value.astimezone(UTC)


def basename(value):
    return (isinstance(value, str) and 0 < len(value.encode('utf-8')) <= 255
            and value not in ('.', '..') and '/' not in value and '\x00' not in value
            and value.endswith('.md'))


def urgent(name):
    """Only exact terminal metadata tokens; --inline is urgent overnight too."""
    stem = name[:-3] if name.endswith('.md') else name
    return stem.endswith('--steer') or stem.endswith('--inline') or stem.endswith('--approve')


def regular(path):
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode):
        raise ValueError('not regular')
    return st


def json_file(path, limit=65536):
    st = regular(path)
    if st.st_size > limit:
        raise ValueError('metadata too large')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError('not regular')
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('metadata too large')
    return json.loads(raw)


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.' + path.name + '-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(value, stream, sort_keys=True)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        sync_dir(path.parent)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def publish_note(root, lane, text, *, note_id):
    """No-replace publication of an already assigned watchdog note identity."""
    if not KEY.fullmatch(lane) or lane in RESERVED:
        raise ValueError('invalid lane')
    name = note_id
    if not basename(name):
        raise ValueError('invalid note id')
    folder = config.inbox(root) / lane
    folder.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.mail-', dir=folder)
    try:
        with os.fdopen(fd, 'w') as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(tmp, folder / name)  # no replacement, including same-second sends
        sync_dir(folder)
    finally:
        os.unlink(tmp)
    return name


def hold_metadata(path):
    """A present invalid hold remains a hold. Never expose its raw reason/text."""
    try:
        if path.suffix == '.json':
            data = json_file(path)
        else:
            raise ValueError('unrecognized hold metadata; preserve the hold')
        if not isinstance(data, dict) or not isinstance(data.get('owner'), str) or not data['owner'].strip() or not isinstance(data.get('reason'), str) or not data['reason'].strip():
            raise ValueError('hold metadata invalid')
        review = instant(data.get('review_at'))
        exceptions = data.get('except', [])
        if not isinstance(exceptions, list) or any(not basename(n) for n in exceptions):
            raise ValueError('hold exceptions invalid')
        return {'review': review, 'except': set(exceptions), 'valid': True, 'owner': data['owner'].strip()}
    except (OSError, ValueError, TypeError):
        return {'review': None, 'except': set(), 'valid': False, 'owner': None}


def scan_lane(root, lane, now):
    night = now.astimezone(ET).hour >= 23 or now.astimezone(ET).hour < 7
    inbox = config.inbox(root)
    holds = []
    for folder, suffix in [(inbox / 'state', '.json'), (inbox / 'logs', '')]:
        path = folder / ('hold-' + lane + suffix)
        if os.path.lexists(path):
            holds.append((None, hold_metadata(path)))
        for path in folder.glob('note-hold-' + lane + '--*' + suffix):
            name = path.name[len('note-hold-' + lane + '--'):]
            if suffix:
                name = name[:-len(suffix)]
            if basename(name):
                holds.append((name, hold_metadata(path)))
    holds.extend((None,{'review':None,'except':set(),'valid':False}) for path in config.legacy_hold_paths(root,lane) if os.path.lexists(path))
    finding = {'unread': 0, 'held': 0, 'overdue': 0, 'urgent': False, 'push_due': False,
               'hold_review': 0, 'hold_metadata': 0, 'scan_errors': 0, 'unknown_urgent': False,
               'hold_owners': []}
    threshold = 900 if lane == config.oracle_key() else 1800
    for _, hold in holds:
        if not hold['valid']:
            finding['hold_metadata'] += 1
        elif hold['review'] <= now:
            # A due review is housekeeping: owner and Oracle notes, never a phone push.
            finding['hold_review'] += 1
            if KEY.fullmatch(hold['owner']) and hold['owner'] not in finding['hold_owners']:
                finding['hold_owners'].append(hold['owner'])  # lane-shaped owners only; free text never emitted
    folder = inbox / lane
    try:
        if folder.is_symlink():
            raise ValueError('unsafe lane folder')
        notes = [p for p in folder.iterdir() if p.name.endswith('.md')] if folder.exists() else []
        for path in notes:
            if not basename(path.name):
                finding['scan_errors'] += 1
                continue
            try:
                st = regular(path)  # note contents are never opened
            except FileNotFoundError:
                continue  # concurrent mail next/archive is a normal disappearance, never a false alarm
            except (OSError, ValueError):
                finding['scan_errors'] += 1
                finding['unknown_urgent'] |= urgent(path.name)
                continue
            finding['unread'] += 1
            applicable = [h for name, h in holds if (name is None and path.name not in h['except']) or name == path.name]
            if applicable:
                finding['held'] += 1
                # Expired or unknown holds alert for review, never permit fetching/ringing.
                if urgent(path.name) and any(not h['valid'] or h['review'] <= now for h in applicable):
                    finding['urgent'] = True
                    finding['unknown_urgent'] |= any(not h['valid'] for h in applicable)
                continue
            written = min(st.st_mtime, getattr(st, 'st_birthtime', st.st_mtime))
            age = max(0, now.timestamp() - written)
            if age >= 900:
                finding['overdue'] += 1
                finding['urgent'] |= urgent(path.name)
                finding['push_due'] |= age >= threshold and (not night or urgent(path.name))
    except (OSError, ValueError):
        finding['scan_errors'] += 1
    finding['active'] = bool(finding['overdue'] or finding['hold_review'] or finding['hold_metadata'] or finding['scan_errors'])
    return finding


def publish_once(root, lane, name, text):
    """Publish a fixed note identity unless that lane already holds or archived it under any alias."""
    if not KEY.fullmatch(lane) or lane in RESERVED or not basename(name):
        raise ValueError('invalid note publication')
    directory = config.inbox(root) / lane
    directory.mkdir(parents=True, exist_ok=True)
    if directory.is_symlink():
        raise ValueError('note directory unsafe')
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)  # same inode lock as that lane's fetch
        archive = config.sent(root) / lane
        stem = name[:-3]
        bucket = hashlib.sha256(stem.encode()).hexdigest()[:2]
        # mail steer renames <stem>.md to <stem>--steer.md in place; the exact name stays a no-replace link.
        aliases = [stem + '--' + suffix + '.md' for suffix in NOTE_SUFFIXES]
        paths = [directory/alias for alias in aliases]
        for alias in [name] + aliases:
            paths += [archive/alias, archive/'.receipts-v1'/bucket/alias]
        for path in paths:
            if os.path.lexists(path):
                regular(path)
                return False
        publish_note(root, lane, text, note_id=name)
        return True
    finally:
        os.close(fd)


def publish_diagnostic_note(root, name, text):
    return publish_once(root, config.oracle_key(), name, text)


def publish_diagnostic(root, lane, path, now, *, recovered=False):
    directory = False
    try:
        st = path.lstat()
        if stat.S_ISDIR(st.st_mode):
            directory = True
            identity = (st.st_dev, st.st_ino)
            stamp = '19700101T000000Z'  # stable identity prefix, not a claimed event time
        else:
            identity = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
            stamp = dt.datetime.fromtimestamp(st.st_mtime, UTC).strftime('%Y%m%dT%H%M%SZ')
    except OSError:
        identity = ('unavailable', str(path.relative_to(root)))
        stamp = '19700101T000000Z'
    key = hashlib.sha256(repr(identity).encode()).hexdigest()[:24]
    name = stamp + '-mail-check-metadata-error-' + lane + '-' + key + '.md'
    marker = None
    tracked = True
    if directory:
        marker = config.inbox(root) / 'state' / ('.mail-diagnostic-' + lane + '-' + key + '.json')
        try:
            if os.path.lexists(marker):
                episode = json_file(marker)
                prefix = name[:-3] + '-'
                if (not isinstance(episode, dict) or type(episode.get('published')) is not bool
                        or not isinstance(episode.get('note_id'), str)
                        or not episode['note_id'].startswith(prefix)
                        or not re.fullmatch(r'[0-9a-f]{32}\.md', episode['note_id'][len(prefix):])):
                    raise ValueError('diagnostic marker invalid')
                name = episode['note_id']
                if episode['published']:
                    return 'already-published'
            else:
                name = name[:-3] + '-' + uuid.uuid4().hex + '.md'
                atomic_json(marker, {'note_id': name, 'published': False})
        except (OSError, ValueError, TypeError):
            # Loss of marker storage cannot silence the Oracle alert; degraded dedupe is visible.
            marker = None
            tracked = False
    try:
        published = publish_diagnostic_note(root, name, '# Mail watchdog metadata unavailable\n\nLane: ' + lane
                     + ('. Bad alarm evidence was preserved as .bad-*; a fresh lane episode will be scanned and a duplicate push may occur. Holds remain in force.\n' if recovered else '. Checker metadata could not be verified. This diagnostic does not release holds or authorize mailbox actions.\n'))
        if marker:
            atomic_json(marker, {'note_id': name, 'published': True})
        return ('published' if published else 'already-published') if tracked else 'published-untracked'
    except FileExistsError:
        try:
            regular(config.inbox(root) / config.oracle_key() / name)
            if marker:
                atomic_json(marker, {'note_id': name, 'published': True})
            return 'already-published' if tracked else 'published-untracked'
        except (OSError, ValueError):
            return 'publication-failed'
    except (OSError, ValueError):
        return 'publication-failed'



def clear_directory_diagnostic(root):
    directory = config.inbox(root) / 'state'
    st = directory.lstat()
    key = hashlib.sha256(repr((st.st_dev, st.st_ino)).encode()).hexdigest()[:24]
    marker = directory / ('.mail-diagnostic-watchdog-' + key + '.json')
    try:
        marker.unlink()
        sync_dir(directory)
    except FileNotFoundError:
        pass


def push_existing(root, message):
    return subprocess.run([str(config.push_command()), 'mail-check', message],
                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60).returncode




@contextmanager
def ledger_lock(root, *, shared=False):
    # Stable existing directory inode serializes append/read/atomic compaction.
    directory = config.inbox(root)
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError('ledger directory unsafe')
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def ledger_row(now, lane, event, note, detail):
    return ('\t'.join((iso(now), lane, event, note, detail)) + '\n').encode('utf-8')


def append_ledger_unlocked(root, now, lane, event, note, detail):
    row = ledger_row(now, lane, event, note, detail)
    fd = os.open(config.inbox(root) / 'mail-ledger.tsv', os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError('ledger not regular')
        if os.write(fd, row) != len(row):
            raise OSError('ledger short append')
        os.fsync(fd)
    finally:
        os.close(fd)


def append_ledger(root, now, lane, event, note, detail):
    """One append under the existing inbox directory lock; never gates a push."""
    with ledger_lock(root):
        append_ledger_unlocked(root, now, lane, event, note, detail)


def recent_bad_state(state_dir, lane, now):
    for path in state_dir.glob(lane + '.check.json.bad-*'):
        try:
            st = path.lstat()
            suffix = path.name.rsplit('.bad-', 1)[1]
            archived_at = int(suffix) / 1_000_000_000 if suffix.isdigit() else st.st_mtime
            if now.timestamp() - archived_at < 300:
                return True
        except OSError:
            continue
    return False


def validate_state(value, lane):
    if not isinstance(value, dict) or type(value.get('version')) is not int or value['version'] != 1 or type(value.get('active')) is not bool:
        raise ValueError('state schema')
    if not value['active']:
        return
    episode = value.get('episode')
    if not isinstance(episode, str) or not re.fullmatch('[0-9a-f]{32}', episode):
        raise ValueError('episode invalid')
    instant(value.get('opened_at'))
    notified = value.get('owners_notified', [])
    if not isinstance(notified, list) or any(not isinstance(o, str) or not KEY.fullmatch(o) for o in notified):
        raise ValueError('owner notification custody invalid')
    if type(value.get('oracle_notified')) is not bool:
        raise ValueError('notification custody invalid')
    expected = r'\d{8}T\d{6}Z-mail-check-overdue-' + re.escape(lane) + '-' + episode + r'\.md'
    if not isinstance(value.get('oracle_note'), str) or not basename(value['oracle_note']) or not re.fullmatch(expected, value['oracle_note']):
        raise ValueError('notification id invalid')
    status = value.get('push_status')
    if status not in ('none', 'attempting', 'accepted', 'failed', 'unknown', 'unconfigured'):
        raise ValueError('push custody invalid')
    for field in ('push_at', 'push_attempt_at', 'resolved_at', 'resolved_attempt_at'):
        if field in value:
            instant(value[field])
    resolved_status = value.get('resolved_status', 'none')
    if resolved_status not in ('none', 'attempting', 'failed', 'unknown'):
        raise ValueError('resolved push custody invalid')


def check(root, *, now=None, push=None, lane=None, clock=None):
    root = Path(root)
    requested_lane = lane
    if requested_lane is not None and (not KEY.fullmatch(requested_lane) or requested_lane in RESERVED):
        raise ValueError('invalid lane')
    fixed_now = now
    clock = clock or ((lambda: fixed_now) if fixed_now is not None else (lambda: dt.datetime.now(UTC)))
    def moment():
        value = clock()
        if value.tzinfo is None:
            raise ValueError('timezone required')
        return value.astimezone(UTC)
    now = moment()
    if now.tzinfo is None:
        raise ValueError('timezone required')
    now = now.astimezone(UTC)
    state_dir = config.inbox(root) / 'state'
    state_dir.mkdir(parents=True, exist_ok=True)
    lock_fd = os.open(state_dir / '.mail-check.lock', os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(lock_fd)
        return {'ok': False, 'error': 'check-busy', 'lanes': []}
    try:
        atomic_json(state_dir / 'mail-check.heartbeat', {'checked_at': iso(moment())})
        lanes = {p.name for p in (config.inbox(root)).iterdir() if p.is_dir() and KEY.fullmatch(p.name) and p.name not in RESERVED}
        for path in state_dir.glob('*.check.json'):
            discovered_lane = path.name[:-len('.check.json')]
            if KEY.fullmatch(discovered_lane):
                lanes.add(discovered_lane)
        # A lane hold with no inbox/notes still has its review obligation.
        for folder, suffix in [(state_dir, '.json'), (config.inbox(root) / 'logs', '')]:
            for path in folder.glob('hold-*' + suffix):
                discovered_lane = path.name[5:]
                if suffix:
                    discovered_lane = discovered_lane[:-len(suffix)]
                if KEY.fullmatch(discovered_lane) and discovered_lane not in RESERVED and (suffix or '.' not in discovered_lane):
                    lanes.add(discovered_lane)
        if requested_lane is not None:
            lanes = {requested_lane}
        result = {'ok': True, 'checked_at': iso(now), 'lanes': []}
        for lane in sorted(lanes):
            now = moment()
            path = state_dir / (lane + '.check.json')
            try:
                state = json_file(path) if os.path.lexists(path) else {'version': 1, 'active': False}
                validate_state(state, lane)
            except (OSError, ValueError, TypeError):
                result['ok'] = False
                archived_ns = int(moment().timestamp() * 1_000_000_000)
                bad = path.with_name(path.name + '.bad-' + str(archived_ns))
                while os.path.lexists(bad):
                    archived_ns += 1
                    bad = path.with_name(path.name + '.bad-' + str(archived_ns))
                try:
                    if os.path.lexists(bad):
                        raise FileExistsError('archive collision')
                    path.rename(bad)
                    sync_dir(state_dir)
                    diagnostic = publish_diagnostic(root, lane, bad, now, recovered=True)
                    state = {'version': 1, 'active': False}
                except OSError:
                    result['lanes'].append({'lane': lane, 'error': 'check-state-unreadable',
                                            'diagnostic': publish_diagnostic(root, lane, path, now)})
                    continue
            else:
                diagnostic = None
            for unused in ('steer_request', 'push_tries', 'counts', 'last_check_at'):
                state.pop(unused, None)
            current = scan_lane(root, lane, now)
            row = {'lane': lane, **current}
            if diagnostic:
                row['diagnostic'] = diagnostic
                row['state_recovered'] = True
            def record_push(event, detail, at):
                try:
                    append_ledger(root, at, lane, event, state['oracle_note'], detail)
                except (OSError, ValueError):
                    result['ok'] = False
                    row['ledger'] = 'append-failed'
                    row['ledger_diagnostic'] = publish_diagnostic(root, lane, config.inbox(root) / 'mail-ledger.tsv', now)
            configured_push = push is not None or bool(os.environ.get('AO_MAIL_PUSH'))
            if not current['active']:
                # Only open-alarm markers persist. Fetch/read is evidenced by the inbox becoming clear.
                # An episode whose alert push was accepted sends one Resolved push on clear.
                if state.get('active') and state.get('push_status') == 'accepted':
                    resolved_status = state.get('resolved_status', 'none')
                    if resolved_status != 'none' and 'resolved_attempt_at' not in state:
                        state['resolved_attempt_at'] = state.get('resolved_at', iso(now))
                    if resolved_status == 'attempting':
                        state['resolved_status'] = 'unknown'
                        atomic_json(path, state)
                        record_push('push-outcome', 'resolved-unknown-interrupted', moment())
                        resolved_status = 'unknown'
                    stamps = [instant(state[k]) for k in ('resolved_attempt_at', 'resolved_at') if k in state]
                    last_resolved = max(stamps) if stamps else None
                    attempt_at = moment()
                    interval_ready = last_resolved is None or (attempt_at - last_resolved).total_seconds() >= 300
                    if not configured_push:
                        if os.path.lexists(path):
                            path.unlink()
                            sync_dir(state_dir)
                        row.update(alarm='clear', push='unconfigured',
                                   push_configuration='not-configured; no outbound attempt or retry')
                        result['lanes'].append(row)
                        continue
                    if resolved_status in ('none', 'failed', 'unknown') and interval_ready:
                        state['resolved_status'] = 'attempting'
                        state['resolved_attempt_at'] = iso(attempt_at)
                        atomic_json(path, state)  # attempt timestamp survives a crash BEFORE the outbound call
                        record_push('push-attempt', 'resolved-started', attempt_at)
                        try:
                            rc = (push or (lambda message: push_existing(root, message)))('Resolved: mail deadline cleared for lane ' + lane + '.')
                        except Exception:
                            rc = 3
                        outcome_at = moment()
                        if rc == 0:
                            if os.path.lexists(path):
                                path.unlink()
                                sync_dir(state_dir)
                            record_push('push-outcome', 'resolved-accepted', outcome_at)
                            row.update(alarm='clear', push='resolved')
                            result['lanes'].append(row)
                            continue
                        state['resolved_status'] = 'failed' if rc in (2, 4) else 'unknown'
                        state['resolved_at'] = iso(outcome_at)
                        atomic_json(path, state)
                        record_push('push-outcome', 'resolved-' + state['resolved_status'], outcome_at)
                        result['ok'] = False
                        row.update(alarm='clear', push='resolved-' + state['resolved_status'])
                        result['lanes'].append(row)
                        continue
                    if resolved_status in ('failed', 'unknown') and not interval_ready:
                        row['push_retry_at'] = iso(last_resolved + dt.timedelta(minutes=5))
                    result['ok'] = False
                    row.update(alarm='clear', push='resolved-' + resolved_status)
                    result['lanes'].append(row)
                    continue
                if os.path.lexists(path):
                    path.unlink()
                    sync_dir(state_dir)
                row.update(alarm='clear', push='none')
                result['lanes'].append(row)
                continue
            for field in ('resolved_status', 'resolved_attempt_at', 'resolved_at'):
                state.pop(field, None)
            if not state.get('active'):
                episode = uuid.uuid4().hex
                state = {'version': 1, 'active': True, 'episode': episode, 'opened_at': iso(now),
                         'oracle_note': now.strftime('%Y%m%dT%H%M%SZ') + '-mail-check-overdue-' + lane + '-' + episode + '.md',
                         'oracle_notified': lane == config.oracle_key(), 'push_status': 'none'}
                atomic_json(path, state)  # durable identities BEFORE any outbound operation
            if not state.get('oracle_notified'):
                try:
                    publish_note(root, config.oracle_key(), '# Mail deadline: ' + lane + '\n\n'
                                 + 'Unread overdue: ' + str(current['overdue']) + '; hold reviews: ' + str(current['hold_review'])
                                 + '; unknown hold metadata: ' + str(current['hold_metadata']) + '; scan errors: ' + str(current['scan_errors'])
                                 + '. Check mail status for this lane. Holds remain in force; nothing was replayed or unparked.\n',
                                 note_id=state['oracle_note'])
                    state['oracle_notified'] = True
                except FileExistsError:
                    # The episode-specific no-replace publication survived a crash before its state update.
                    try:
                        regular(config.inbox(root) / config.oracle_key() / state['oracle_note'])
                        state['oracle_notified'] = True
                    except (OSError, ValueError):
                        result['ok'] = False
                except (OSError, ValueError):
                    result['ok'] = False
            # Owner note: exact existing lane inbox (no case aliasing), not already told this
            # episode, and not under a lane-wide hold (a held note would page on unhold).
            inboxes = {p.name for p in config.inbox(root).iterdir()
                       if KEY.fullmatch(p.name) and p.name not in RESERVED and p.is_dir() and not p.is_symlink()}
            for owner in current['hold_owners']:
                if (owner not in inboxes or owner in state.get('owners_notified', [])
                        or (owner == config.oracle_key() and lane != config.oracle_key())
                        or os.path.lexists(state_dir / ('hold-' + owner + '.json'))
                        or os.path.lexists(config.inbox(root) / 'logs' / ('hold-' + owner))
                        or any(os.path.lexists(p) for p in config.legacy_hold_paths(root, owner))):
                    continue
                owner_note = state['oracle_note'].replace('-mail-check-overdue-', '-mail-hold-review-', 1)
                try:
                    # An already-archived receipt means the owner fetched it before a crash; never republish.
                    publish_once(root, owner, owner_note, '# Hold review due: ' + lane + '\n\n'
                                 + 'A hold you own on lane ' + lane + ' passed its review time. Retire it, or extend it '
                                 + 'with a dated reason in your NOTES. The hold stays in force; nothing was replayed or unparked.\n')
                except FileExistsError:
                    try:
                        regular(config.inbox(root) / owner / owner_note)  # same episode note survived a crash
                    except (OSError, ValueError):
                        result['ok'] = False
                        row['owner_note'] = 'publication-failed'
                        continue
                except (OSError, ValueError):
                    result['ok'] = False
                    row['owner_note'] = 'publication-failed'
                    continue
                state.setdefault('owners_notified', []).append(owner)
                atomic_json(path, state)
            night = now.astimezone(ET).hour >= 23 or now.astimezone(ET).hour < 7

            status = state.get('push_status')
            if status not in ('none','unconfigured') and 'push_attempt_at' not in state:
                # Pre-policy markers may not have a pre-call timestamp. Wait conservatively if it is unknown.
                state['push_attempt_at'] = state.get('push_at', iso(now))
            if status == 'attempting':
                state['push_status'] = 'unknown'
                atomic_json(path, state)
                record_push('push-outcome', 'unknown-interrupted', moment())
                status = 'unknown'
            stamps = [instant(state[k]) for k in ('push_attempt_at', 'push_at') if k in state]
            last_attempt = max(stamps) if stamps else None
            attempt_at = moment()
            # Recheck source authority and night eligibility at this lane's actual attempt, not pass start.
            source_now = scan_lane(root, lane, attempt_at)
            attempt_night = attempt_at.astimezone(ET).hour >= 23 or attempt_at.astimezone(ET).hour < 7
            episode_age = (attempt_at - instant(state['opened_at'])).total_seconds()
            unknown_due = (source_now['scan_errors'] or source_now['hold_metadata']) and episode_age >= (900 if lane == config.oracle_key() else 1800) and (not attempt_night or source_now['unknown_urgent'])
            due = source_now['push_due'] or unknown_due
            persisted = episode_age >= EPISODE_PUSH_SECONDS
            eligible = due and persisted
            interval_ready = last_attempt is None or (attempt_at - last_attempt).total_seconds() >= 300
            recovery_grace = recent_bad_state(state_dir, lane, attempt_at)
            if due and recovery_grace:
                row['push_deferred'] = 'recent-state-recovery'
            elif due and not persisted:
                row['push_deferred'] = 'episode-persistence'
            if status == 'unconfigured' and configured_push:
                status=state['push_status']='none'
            if due and not configured_push:
                state['push_status']='unconfigured'
                row['push_configuration']='not-configured; no outbound attempt or retry'
            elif eligible and not recovery_grace and status in ('none', 'failed', 'unknown') and interval_ready:
                state['push_status'] = 'attempting'
                state['push_attempt_at'] = iso(attempt_at)
                atomic_json(path, state)  # attempt timestamp survives a crash BEFORE the outbound call
                record_push('push-attempt', 'started', attempt_at)
                try:
                    rc = (push or (lambda message: push_existing(root, message)))('Mail deadline unresolved for lane ' + lane + '; check the configured host. Holds remain in force.')
                except Exception:
                    rc = 3
                state['push_status'] = 'accepted' if rc == 0 else 'failed' if rc in (2, 4) else 'unknown'
                outcome_at = moment()
                state['push_at'] = iso(outcome_at)
                atomic_json(path, state)  # accepted custody survives a later ledger failure
                record_push('push-outcome', state['push_status'], outcome_at)
            elif eligible and status in ('failed', 'unknown') and not interval_ready:
                row['push_retry_at'] = iso(last_attempt + dt.timedelta(minutes=5))
            if state['push_status'] in ('failed', 'unknown', 'attempting'):
                result['ok'] = False
            atomic_json(path, state)
            row.update(alarm='open' if state.get('oracle_notified') else 'publication-failed', push=state['push_status'],
                       night_deferred=bool(night and not current['push_due'] and not current['unknown_urgent']))
            result['lanes'].append(row)
        if requested_lane is None:
            clear_directory_diagnostic(root)  # a completed full storage scan proves this error recovered
        return result
    except (OSError, ValueError, TypeError, KeyError):
        return {'ok': False, 'error': 'check-storage-unreadable', 'lanes': [],
                'diagnostic': publish_diagnostic(root, 'watchdog', state_dir, now)}
    finally:
        try:
            atomic_json(state_dir / 'mail-check.heartbeat', {'checked_at': iso(moment())})
        finally:
            os.close(lock_fd)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['check'])
    parser.add_argument('--lane')
    parser.add_argument('--root', type=Path, default=config.root())
    args = parser.parse_args(argv)
    root = args.root.absolute()
    try:
        summary = check(root, lane=args.lane)
    except Exception:
        summary = {'ok': False, 'error': 'check-failed',
                   'diagnostic': publish_diagnostic(root, 'watchdog',
                                                    config.inbox(root) / 'state', dt.datetime.now(UTC))}  # no raw exception text
    print(json.dumps(summary, sort_keys=True))
    if not summary['ok']:
        print(json.dumps(summary, sort_keys=True), file=sys.stderr)
    return 0 if summary['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
