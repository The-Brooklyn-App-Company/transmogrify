"""Existing Mailroom tick: dispatch, provider ensure, then lane-health metadata."""
import mail_config as config
import argparse
import json
from pathlib import Path
import subprocess
import sys

import mail_dispatch as D
import mail_health as H
from mail_lanes import PROVIDERS, read_lanes

ENSURE_REASONS = {'helper-running', 'helper-rearm-request', 'no-helper-required',
                 'bridge-cold', 'agy-rearm-held'} | D.TRANSPORT_REASONS


def tick(root, *, dispatch=D.dispatch, health=H.health, adapter_factory=D.ProcessAdapter):
    # The independent watchdog is deliberately NOT invoked here.
    result = {'dispatch': dispatch(root), 'ensure': []}
    configured = {r['active_provider'] for r in read_lanes(config.lanes(root)).values()
                  if r['role'] != 'standby-oracle'}
    for provider in (p for p in PROVIDERS if p in configured):
        row = {'provider': provider, 'outcome': 'unavailable', 'reason': 'unknown'}
        try:
            row = D.ensure_provider(root, provider, adapter_factory)
        except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
            pass  # Continue other providers and health; no raw provider output.
        result['ensure'].append(row)
    result['health'] = {'state':'not-configured','reason':'health-is-an-explicit-optional-command'}
    result['ok'] = bool(result['dispatch'].get('ok')
                        and all(r['outcome'] in ('returned-zero','not-configured') for r in result['ensure']))
    return result


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root', type=Path, default=config.root())
    a = p.parse_args(argv)
    try:
        result = tick(a.root.absolute())
        print(json.dumps(result, sort_keys=True))
        return 0 if result['ok'] else 1
    except (OSError, ValueError, TypeError, KeyError):
        print(json.dumps({'ok': False, 'error': 'mail-tick-unavailable'}), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
