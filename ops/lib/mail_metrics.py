"""Bounded safe dispatcher-event aggregates; no read-time or delivery inference."""
import json

from mail_lanes import PROVIDERS
from mail_check import instant

# Process outcomes of an episode's first attempt that count toward provider
# degradation. A successful queued request, an unknown result or a busy actor is
# not a transport failure. Freed custody (not-sent/not-started) lives in its own
# field: it is never counted as a process outcome, and it never counts as failure.
FAILED = ('returned-nonzero', 'timeout', 'unavailable')
OUTCOMES = ('returned-zero', 'returned-nonzero', 'timeout', 'unavailable', 'unknown', 'not-started', 'not-sent')


def _scan(events, since=None):
    providers = {p: {'first_episodes': 0, 'second_path_attempts': 0,
                     'deadline_attempts': 0, 'urgent_attempts': 0,
                     'process_outcomes': {}, 'degradation': None} for p in PROVIDERS}
    episodes = {}
    for e in events:
        if e['event'] not in ('ring-attempt', 'ring-outcome'):
            continue
        d = json.loads(e['detail'])
        if (not isinstance(d, dict) or d.get('provider') not in PROVIDERS
                or not isinstance(d.get('episode'), str) or len(d['episode']) != 64
                or d.get('class') not in ('first', 'urgent', 'second', 'deadline')):
            raise ValueError('invalid ring aggregate metadata')
        provider = d['provider']
        selected = since is None or instant(e['at']) >= instant(since)
        summary = providers[provider]
        key = (e['lane'], d['episode'])
        if e['event'] == 'ring-outcome':
            outcome = d.get('outcome')
            if outcome not in OUTCOMES:
                raise ValueError('invalid process outcome')
            if selected:
                summary['process_outcomes'][outcome] = summary['process_outcomes'].get(outcome, 0)+1
            # Only the outcome row of the exact attempt that opened the episode.
            # A proven refusal before any write or an adapter that never started is
            # a typed custody gap with its own retry/cooldown, not degradation;
            # the process histogram above still records the raw outcome.
            if (key in episodes and episodes[key]['first_outcome'] is None
                    and episodes[key]['first_event'] == (e['at'], e['note'], d['class'], d.get('attempt'))):
                episodes[key]['first_outcome'] = d['custody'] if d.get('custody') in ('not-sent', 'not-started') else outcome
            continue
        if d['class'] in ('first', 'urgent') and key not in episodes:
            episodes[key] = {'provider': provider, 'first_outcome': None,
                             'first_event': (e['at'], e['note'], d['class'], d.get('attempt'))}
            if selected:
                summary['first_episodes'] += 1
        # Historical ladder rows stay countable; they no longer drive degradation.
        if selected and d['class'] != 'first':
            field = {'second': 'second_path_attempts', 'deadline': 'deadline_attempts', 'urgent': 'urgent_attempts'}[d['class']]
            summary[field] += 1
    return providers, episodes


def failed_episodes(events):
    """(lane, episode) keys whose first attempt has observed process-failure evidence."""
    return {key for key, data in _scan(events)[1].items() if data['first_outcome'] in FAILED}


def aggregates(events, since=None):
    providers, episodes = _scan(events, since)
    for provider in PROVIDERS:
        streak, last_degradation = [], None
        # Insertion order follows ledger first-attempt order, even when clocks tie.
        for (lane, episode), data in episodes.items():
            if data['provider'] != provider:
                continue
            # Success, unknown or a missing outcome row breaks the streak: only
            # three consecutive first-attempt process failures raise the notice.
            # This never infers arrival, failed delivery or native consumption.
            if data['first_outcome'] not in FAILED:
                streak, last_degradation = [], None
            else:
                streak.append(lane + ':' + episode)
                if len(streak) >= 3:
                    last_degradation = streak[:3]
        providers[provider]['degradation'] = last_degradation
    return providers
