"""Lane health, separate from the sole unread/hold deadline watchdog."""
import mail_config as config
import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import sys
import subprocess

import mail_check as C
import mail_cli as M
import mail_lanes as L
import mail_switch as S
from mail_dispatch import ProcessAdapter

SIZE_LIMIT = 256 * 1024 * 1024
# Inactivity is a configured file-activity inference, never a native busy state.
# This remains file-activity inference, never native busy/idle evidence.
INACTIVE_SECONDS = 180 * 60


def notify(root, identity, text):
    """Stable normal note, deduped by unread/archive membership; no new marker."""
    name = 'lane-health-' + hashlib.sha256(identity.encode()).hexdigest()[:32] + '--queue.md'
    with M.lane_lock(root, config.oracle_key(), create=True) as directory:
        archive = config.sent(root) / config.oracle_key()
        if archive.exists():
            M.folder(archive)
        if (directory/name).exists():
            C.regular(directory/name)
            return 'existing'
        if archive.exists() and M.find(archive,name) is not None:
            return 'existing'
        C.publish_note(root, config.oracle_key(), text, note_id=name)
        return 'published'


def health(root, *, now=None, alarm=False, session_files=None, tasks=S.task_rows,
           adapter_factory=ProcessAdapter, lane=None):
    now = now or dt.datetime.now(C.UTC)
    rows = L.read_lanes(config.lanes(root))
    findings, observations = [], []
    keys = [M.key(lane)] if lane else sorted(k for k, r in rows.items() if r['role'] == 'operator')
    for key in keys:
        route = L.resolve(rows, key)
        if route['role'] != 'operator':
            raise ValueError('health target must be operator')
        identity = key + ':' + str(route['generation'])
        def finding(reason, episode=identity, inference=None):
            item = {'lane': key, 'reason': reason, 'generation': route['generation']}
            if inference is not None:
                item['inference'] = inference
            if alarm:
                item['oracle_note'] = notify(root, episode + ':' + reason,
                    '# Lane health\n\nLane: ' + key + '\nFinding: ' + reason
                    + ('\nInference: ' + inference if inference is not None else '')
                    + '\nGeneration: ' + str(route['generation'])
                    + '\nInspect at the next safe point. Size is informational only; rollover requires actual app degradation;'
                      ' no routing, model, hold, recovery or session action was taken.\n')
            findings.append(item)
        observed = {'lane': key, 'provider': route['provider'], 'generation': route['generation'],
                    'session_size': 'unknown-no-owner-supplied-pointer', 'state': 'unknown',
                    'session_activity': 'unknown-no-owner-supplied-pointer',
                    'tasks': 'unknown', 'pins': 'unknown-no-supported-readback'}
        try:
            state = S.load_state(root, key)
            if state and not state['done_at']:
                observed['switch'] = 'open'
                if (now-C.instant(state['started_at'])).total_seconds() >= 600:
                    finding('switch-open-over-10m', identity + ':' + state['started_at'])
            else:
                observed['switch'] = 'complete' if state else 'none-recorded'
        except (OSError, ValueError, TypeError, KeyError):
            finding('switch-evidence-unavailable')
        eligible = False
        try:
            active_holds = M.holds(root, key, 'health-metadata--queue.md')
            observed['active_lane_holds'] = active_holds
            owned, ready = tasks(key), S.actionable_ready(tasks(key, ready=True))
            working = [r for r in owned if r['status'] == 'working' and not r['hold']]
            observed['tasks'] = {'ready': len(ready), 'working': len(working)}
            eligible = not active_holds and bool(ready or working)
        except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
            finding('task-metadata-unavailable')
        path = (session_files or {}).get(key)
        if path is not None:
            try:
                path = Path(path)
                if (not path.is_absolute() or '..' in path.parts or any(p.is_symlink() for p in (path, *path.parents))
                        or sum(Path(value).absolute() == path.absolute() for value in (session_files or {}).values()) != 1):
                    raise ValueError('unsafe session pointer')
                # stat only: never open the session or enumerate provider history.
                session_stat = C.regular(path)
                size = session_stat.st_size
                modified = session_stat.st_mtime
                inactive = max(0, int(now.timestamp() - modified))
                observed['session_size'] = size
                observed['session_activity'] = {'inactive_seconds': inactive, 'threshold_seconds': INACTIVE_SECONDS,
                    'inference': 'file timestamp only; native busy/idle remains unknown'}
                if eligible and inactive > INACTIVE_SECONDS:
                    finding('session-file-inactive-with-ready-or-working-owned-tasks',
                        inference='no session-file activity for ' + str(inactive)
                        + ' seconds with ready/working task; file metadata inference, not native busy/idle')
                if size > SIZE_LIMIT:
                    observed['size_info'] = 'over256MiB; INFO-ONLY, rollover only for actual observed app degradation'
            except (OSError, ValueError):
                observed['session_size'] = 'unknown-invalid-owner-pointer'
                observed['session_activity'] = 'unknown-invalid-or-ambiguous-owner-pointer'
                finding('session-activity-evidence-unavailable')
        else:
            finding('session-activity-evidence-unavailable')
        observations.append(observed)
    return {'ok': not findings, 'findings': findings, 'observations': observations,
            'scope': 'metadata observations only; unread and hold deadlines belong to mail check'}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root', type=Path, default=config.root())
    p.add_argument('--alarm', action='store_true'); p.add_argument('--lane')
    p.add_argument('--session-file', action='append', default=[], metavar='KEY=ABSOLUTE_PATH')
    a = p.parse_args(argv)
    try:
        pointers = {}
        for item in a.session_file:
            key, sep, value = item.partition('=')
            if not sep or not value or M.key(key) in pointers:
                raise ValueError('unique exact session pointers required')
            pointers[key] = value
        result = health(a.root.absolute(), alarm=a.alarm, lane=a.lane, session_files=pointers)
        print(json.dumps(result, sort_keys=True))
        return 0 if result['ok'] else 1
    except (OSError, ValueError, TypeError, KeyError):
        print(json.dumps({'ok': False, 'error': 'lane-health-evidence-unavailable'}), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
