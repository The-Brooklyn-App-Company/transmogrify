"""Bounded recovery preview and byte accounting; no client state or history APIs."""
import json
import os
import re
import sys

STATE_CAP = 4096


def prefix(text, budget):
    return text.encode('utf-8')[:max(0, budget)].decode('utf-8', 'ignore')


def byte_count(text):
    return len(text.encode('utf-8'))


def valid_int(value):
    return type(value) is int and value >= 0


def collect_preview(preview, raw):
    # Sizes describe decoded, LF-normalised text, not raw source-file bytes.
    preview['bytes'] += byte_count(raw + '\n')
    preview['cut'] |= len(preview['lines']) >= 40 or len(raw) > 240
    if len(preview['lines']) < 40:
        preview['lines'].append(raw[:240] + '\n')


def state(notes, handoff, metadata):
    markers = []
    marked = dict(lines=[], bytes=0, cut=False)
    legacy = dict(lines=[], bytes=0, cut=False)
    in_marker = in_legacy = False
    headings = 0
    try:
        with open(notes, encoding='utf-8', errors='replace') as source:
            for line in source:
                label = line.strip()
                if label.startswith('<!-- CURRENT-STATE:'):
                    markers.append(label)
                if label == '<!-- CURRENT-STATE:BEGIN -->':
                    in_marker = True
                    continue
                if label == '<!-- CURRENT-STATE:END -->':
                    in_marker = False
                    continue
                if re.match(r'^##\s+Current state\b', label):
                    headings += 1
                    in_legacy = True
                    continue
                if line.startswith('## '):
                    in_legacy = False
                raw = line.rstrip('\r\n')
                if in_marker:
                    collect_preview(marked, raw)
                if in_legacy:
                    collect_preview(legacy, raw)
    except OSError:
        pass
    valid_markers = markers == ['<!-- CURRENT-STATE:BEGIN -->', '<!-- CURRENT-STATE:END -->']
    status = 'valid' if valid_markers or (not markers and headings == 1) else 'invalid' if markers or headings > 1 else 'missing'
    if status == 'valid':
        selected = marked if markers else legacy
        body = ''.join(selected['lines'])
    elif status == 'invalid':
        body = 'Invalid current-state block in NOTES.md: inspect and repair it; history is not injected.\n'
    else:
        body = "No '## Current state' block in NOTES.md: write one (goal, active side, exact heads, highest proven stage, holds with owner, expiry and reason, live jobs and who owns their results, next action, approval references).\n"
    generated = selected['bytes'] if status == 'valid' else byte_count(body)
    truncated = status == 'valid' and (selected['cut'] or byte_count(body) > STATE_CAP)
    suffix = '\n[Current state preview cut; read the complete block in NOTES.md before acting.]\n'
    if truncated:
        body = prefix(body, STATE_CAP - byte_count(suffix)) + suffix
    try:
        handoff_bytes = os.stat(handoff).st_size
    except FileNotFoundError:
        handoff_bytes = 0
    except OSError:
        handoff_bytes = None
    data = dict(current_state_bytes=byte_count(body) if notes else 0,
                generated_current_state_bytes=generated if notes else 0,
                current_state_status=status if notes else 'not-applicable',
                current_state_truncated=truncated if notes else False,
                handoff_bytes=handoff_bytes)
    try:
        with open(metadata, 'w', encoding='utf-8') as output:
            json.dump(data, output)
    except OSError:
        pass  # The read-first digest must survive unavailable metadata.
    if notes:
        sys.stdout.write(body)


def render(cap, measure, metadata):
    text = sys.stdin.buffer.read().decode('utf-8', 'replace')
    if not text:
        return
    lines = text.splitlines(keepends=True)
    required = next((line for line in lines if line.startswith('FIRST, before any other action,')), '')
    end = text.index(required) + len(required) if required else len(text) + 1
    output = prefix(text, cap) if required and byte_count(text[:end]) <= cap else ''
    data = dict(current_state_bytes=None, generated_current_state_bytes=None,
                current_state_status='metadata-unavailable', current_state_truncated=None,
                handoff_bytes=None)
    checks = dict(current_state_bytes=valid_int,
                  generated_current_state_bytes=valid_int,
                  current_state_status=lambda v: type(v) is str and bool(v),
                  current_state_truncated=lambda v: type(v) is bool,
                  handoff_bytes=lambda v: v is None or valid_int(v))
    try:
        with open(metadata, encoding='utf-8') as source:
            saved = json.load(source)
        if isinstance(saved, dict) and all(key in saved and check(saved[key]) for key, check in checks.items()):
            for key in checks:
                data[key] = saved[key]
    except (OSError, ValueError, TypeError):
        pass
    preview_bytes = data['current_state_bytes']
    if preview_bytes is None:
        emitted_state = None
    else:
        marker = text.find('\n## Current state (')
        start = text.find('\n', marker + 1) + 1 if marker >= 0 else len(text)
        emitted_state = min(preview_bytes, max(0, byte_count(output) - byte_count(text[:start])))
    data.update(current_state_bytes=emitted_state, current_state_preview_bytes=preview_bytes,
                generated_digest_bytes=byte_count(text), digest_bytes=byte_count(output),
                required_instruction_bytes=byte_count(required), required_instructions_present=bool(output),
                digest_cap_bytes=cap, current_state_cap_bytes=STATE_CAP)
    if measure:
        print(json.dumps(data, sort_keys=True))
    else:
        sys.stdout.write(output)


if __name__ == '__main__':
    if sys.argv[1] == 'state':
        state(*sys.argv[2:])
    else:
        render(int(sys.argv[2]), sys.argv[3] == '1', sys.argv[4])
