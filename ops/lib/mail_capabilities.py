"""Bounded native-capability mail schema serializer; never executes native operations."""
# Validation here is structural transport shape only: strict JSON, exact known
# fields, closed enums, and bounded UTF-8 strings without control characters.
# Reference strings (paths, opaque provider IDs, served URLs, versions, grant
# selectors) are carried literally; they are never opened, resolved,
# normalized, or judged by wording here. Legality and authority stay with the
# owning native Mailroom's current grants, holds, admission, and full reads.
import argparse
import json
from pathlib import Path
import re
import sys

import mail_cli as M
import mail_config as config
import mail_lanes as L

SCHEMA_VERSION = 1
MAX_STDIN_BYTES = 16 * 1024
MAX_REF_BYTES = 1024

AUDIENCES = ('owner-only', 'private', 'team', 'unlisted', 'public')
OPERATIONS = ('publish', 'update')
RESULT_STATUSES = ('published', 'unknown', 'refused', 'failed')
OWNER_ROLES = ('operator', 'oracle')

NOTE_ID_RE = re.compile(r'[0-9]{8}T[0-9]{6}Z-[0-9a-f]{32}')

SUPPORTED_CAPABILITIES = {
    'claude-artifact': {
        'provider': 'claude',
        'bridge_lane': 'bridge-claude',
        'operations': OPERATIONS,
    },
    'codex-sites': {
        'provider': 'codex',
        'bridge_lane': 'bridge-codex',
        'operations': OPERATIONS,
    },
}

REASON_CLASSES = {
    'refused': (
        'base-version-mismatch',
        'file-limit-exceeded',
        'grant-missing',
        'grant-scope-mismatch',
        'hold-active',
        'native-admission-refused',
        'policy-refused',
        'read-budget-exceeded',
        'source-read-incomplete',
        'target-mismatch',
        'unsupported-capability',
    ),
    'failed': (
        'native-tool-failed',
        'provider-rejected',
        'readback-verification-failed',
        'source-unavailable',
        'target-unavailable',
    ),
    'unknown': (
        'bridge-interrupted',
        'outcome-unknown',
        'provider-response-ambiguous',
        'readback-unavailable',
        'timeout-after-submit',
    ),
}

# Reference fields share one rule (_ref); enum fields are exact closed choices.
REQUEST_REF_FIELDS = ('target_id', 'source_manifest_ref', 'source_version', 'result_owner', 'grant_selector')
REQUEST_FIELDS = frozenset({'schema_version', 'capability', 'operation', 'audience', *REQUEST_REF_FIELDS})
UPDATE_REF_FIELDS = ('base_version',)

RESULT_REF_FIELDS = ('target_id', 'source_version', 'result_owner')
RESULT_FIELDS = frozenset({'schema_version', 'capability', 'operation', 'audience', 'status', *RESULT_REF_FIELDS})
RESULT_PUBLISHED_REF_FIELDS = ('provider_operation_ref', 'provider_version_ref', 'served_readback_ref')
RESULT_NON_PUBLISHED_FIELDS = ('reason_class',)


class CapabilityError(ValueError):
    """Typed safe refusal class only; never wraps raw payload or exception text."""

    def __init__(self, reason, *, provider=None):
        super().__init__(reason)
        self.reason = reason
        self.provider = provider


def provider_descriptor(provider):
    if provider == 'claude':
        return {
            'provider': 'claude',
            'bridge_lane': 'bridge-claude',
            'native_publication': 'supported-serialization',
            'serialization_implemented': True,
            'configured': 'unknown',
            'accepted': 'unknown',
            'native_admission': 'unknown',
            'runtime_probed': False,
            'capabilities': {
                'claude-artifact': {
                    'operations': list(OPERATIONS),
                    'responsibility': 'owning native Claude Mailroom publishes or updates Claude artifacts under native grants, holds, and tool admission',
                    'declared_tool_constraints': {
                        'full_read_required_for_unwritten_files': True,
                        'hash_summary_copy_never_counts': True,
                        'max_files': 256,
                        'max_file_bytes': 32 * 1024 * 1024,
                        'max_call_bytes': 64 * 1024 * 1024,
                        'update_requires': ['list_files', 'current_base_version'],
                        'read_budget_gap_disposition': 'refuse-explicitly-no-magic-chunking',
                    },
                },
            },
            'live_both_ways_proof': 'open-unverified',
        }
    if provider == 'codex':
        return {
            'provider': 'codex',
            'bridge_lane': 'bridge-codex',
            'native_publication': 'supported-serialization',
            'serialization_implemented': True,
            'configured': 'unknown',
            'accepted': 'unknown',
            'native_admission': 'unknown',
            'runtime_probed': False,
            'capabilities': {
                'codex-sites': {
                    'operations': list(OPERATIONS),
                    'responsibility': 'owning native Codex Mailroom publishes or updates Codex Sites under native grants, holds, and tool admission',
                },
            },
            'live_both_ways_proof': 'open-unverified',
        }
    if provider == 'antigravity':
        return {
            'provider': 'antigravity',
            'bridge_lane': None,
            'native_publication': 'unsupported',
            'serialization_implemented': False,
            'configured': 'unknown',
            'accepted': 'unknown',
            'native_admission': 'unknown',
            'runtime_probed': False,
            'capabilities': {},
            'unsupported_reason': 'unsupported-native-publication',
            'responsibility': 'native publication unsupported; requests fail closed without writing mail or substituting providers',
            'live_both_ways_proof': 'not-supported',
        }
    raise CapabilityError('unknown-provider')


def describe(provider=None):
    selected = (provider,) if provider is not None else L.PROVIDERS
    return {
        'ok': True,
        'kind': 'native-capability-descriptors',
        'schema_version': SCHEMA_VERSION,
        'execution': 'none-serialization-only',
        'authority': 'data-only-never-authority',
        'configured': 'unknown',
        'accepted': 'unknown',
        'runtime_probed': False,
        'limits': {'max_stdin_bytes': MAX_STDIN_BYTES, 'max_ref_bytes': MAX_REF_BYTES},
        'audiences': list(AUDIENCES),
        'result_statuses': list(RESULT_STATUSES),
        'reason_classes': {k: list(v) for k, v in REASON_CLASSES.items()},
        'providers': {name: provider_descriptor(name) for name in selected},
    }


def read_stdin_bytes(stream):
    raw = stream.read(MAX_STDIN_BYTES + 1)
    if isinstance(raw, str):
        raw = raw.encode('utf-8')
    if not raw:
        raise CapabilityError('payload-empty')
    if len(raw) > MAX_STDIN_BYTES:
        raise CapabilityError('payload-too-large')
    return raw


def parse_json_bytes(raw):
    if not isinstance(raw, (bytes, bytearray)):
        raise CapabilityError('invalid-utf8')
    if not raw:
        raise CapabilityError('payload-empty')
    if len(raw) > MAX_STDIN_BYTES:
        raise CapabilityError('payload-too-large')
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError:
        raise CapabilityError('invalid-utf8') from None

    def no_duplicates(pairs):
        obj = {}
        for k, v in pairs:
            if k in obj:
                raise CapabilityError('duplicate-json-key')
            obj[k] = v
        return obj

    def no_constants(_value):
        raise CapabilityError('invalid-json')

    try:
        data = json.loads(text, object_pairs_hook=no_duplicates, parse_constant=no_constants)
    except CapabilityError:
        raise
    except (ValueError, TypeError, RecursionError):
        raise CapabilityError('invalid-json') from None
    if not isinstance(data, dict):
        raise CapabilityError('json-object-required')
    return data


def _has_control(value):
    return any(ord(c) < 32 or 0x7f <= ord(c) <= 0x9f for c in value)


def _ref(value):
    """The one reference-string rule: non-empty str, no control characters,
    encodable UTF-8 of at most MAX_REF_BYTES. Returned unchanged, never read."""
    if not isinstance(value, str) or not value:
        raise CapabilityError('invalid-field')
    if _has_control(value):
        raise CapabilityError('control-character-refused')
    try:
        size = len(value.encode('utf-8'))
    except UnicodeEncodeError:
        raise CapabilityError('invalid-field') from None
    if size > MAX_REF_BYTES:
        raise CapabilityError('invalid-field')
    return value


def _choice(value, allowed, error):
    if not isinstance(value, str) or value not in allowed:
        raise CapabilityError(error)
    return value


def _keys(data):
    if not isinstance(data, dict):
        raise CapabilityError('json-object-required')
    for k in data:
        if not isinstance(k, str) or _has_control(k):
            raise CapabilityError('control-character-refused')
    return set(data)


def _require_exact_keys(keys, expected):
    if expected - keys:
        raise CapabilityError('missing-fields')
    if keys - expected:
        raise CapabilityError('unexpected-fields')


def _check_schema_version(value):
    if type(value) is not int or value != SCHEMA_VERSION:
        raise CapabilityError('invalid-schema-version')


def _validate_capability(value, operation):
    value = _ref(value)
    lower = value.lower()
    if lower in ('antigravity', 'agy') or lower.startswith(('antigravity-', 'agy-')):
        raise CapabilityError('unsupported-native-publication', provider='antigravity')
    if value not in SUPPORTED_CAPABILITIES:
        raise CapabilityError('unknown-capability')
    spec = SUPPORTED_CAPABILITIES[value]
    if operation not in spec['operations']:
        raise CapabilityError('unsupported-operation')
    return value, spec


def validate_request_payload(data):
    keys = _keys(data)
    if REQUEST_FIELDS - keys:
        raise CapabilityError('missing-fields')
    _check_schema_version(data['schema_version'])
    operation = _choice(data['operation'], OPERATIONS, 'unsupported-operation')
    ref_fields = REQUEST_REF_FIELDS + (UPDATE_REF_FIELDS if operation == 'update' else ())
    _require_exact_keys(keys, REQUEST_FIELDS | set(ref_fields))
    normalized = {'schema_version': SCHEMA_VERSION, 'operation': operation}
    for field in ref_fields:
        normalized[field] = _ref(data[field])
    normalized['audience'] = _choice(data['audience'], AUDIENCES, 'invalid-audience')
    capability, spec = _validate_capability(data['capability'], operation)
    normalized['capability'] = capability
    return normalized, spec


def validate_result_payload(data):
    keys = _keys(data)
    if RESULT_FIELDS - keys:
        raise CapabilityError('missing-fields')
    _check_schema_version(data['schema_version'])
    status = _choice(data['status'], RESULT_STATUSES, 'invalid-status')
    published = status == 'published'
    status_fields = RESULT_PUBLISHED_REF_FIELDS if published else RESULT_NON_PUBLISHED_FIELDS
    _require_exact_keys(keys, RESULT_FIELDS | set(status_fields))
    operation = _choice(data['operation'], OPERATIONS, 'unsupported-operation')
    normalized = {'schema_version': SCHEMA_VERSION, 'operation': operation, 'status': status}
    for field in RESULT_REF_FIELDS + (RESULT_PUBLISHED_REF_FIELDS if published else ()):
        normalized[field] = _ref(data[field])
    normalized['audience'] = _choice(data['audience'], AUDIENCES, 'invalid-audience')
    if not published:
        normalized['reason_class'] = _choice(data['reason_class'], REASON_CLASSES[status], 'invalid-reason-class')
    capability, spec = _validate_capability(data['capability'], operation)
    normalized['capability'] = capability
    return normalized, spec


def _read_lanes(root, *, error_class):
    try:
        return L.read_lanes(config.lanes(root))
    except (OSError, ValueError):
        raise CapabilityError(error_class) from None


def _resolve_lane(lanes, key, *, error_class):
    try:
        return L.resolve(lanes, key)
    except ValueError:
        raise CapabilityError(error_class) from None


def _resolve_owner(lanes, key):
    row = _resolve_lane(lanes, key, error_class='invalid-result-owner')
    if row['role'] not in OWNER_ROLES:
        raise CapabilityError('invalid-result-owner')
    return row


def _resolve_bridge(lanes, bridge_lane, provider, *, error_class):
    row = _resolve_lane(lanes, bridge_lane, error_class=error_class)
    if (row['key'] != bridge_lane or row['role'] != 'bridge'
            or row['provider'] != provider or row['active_provider'] != provider):
        raise CapabilityError(error_class)
    return row


def _route_claim(row):
    return {'generation': row['generation'], 'provider': row['provider'], 'address': row['address']}


def _format_body(preamble_lines, envelope):
    return '\n'.join(preamble_lines) + '\n\n```json\n' + json.dumps(envelope, indent=2, sort_keys=True) + '\n```\n'


def _sent_fields(sent):
    return {k: sent[k] for k in ('filename', 'lane', 'sent_at', 'mode', 'rung')}


def send_request(root, sender, payload, *, steer=False, now=None):
    root = Path(root).absolute()
    sender = _ref(sender)
    normalized, spec = validate_request_payload(payload)
    lanes = _read_lanes(root, error_class='bridge-route-unavailable')
    _resolve_lane(lanes, sender, error_class='invalid-sender-lane')
    _resolve_owner(lanes, normalized['result_owner'])
    bridge_row = _resolve_bridge(lanes, spec['bridge_lane'], spec['provider'], error_class='bridge-route-unavailable')
    envelope = {
        'kind': 'native-capability-request',
        'provider': spec['provider'],
        'target_bridge': bridge_row['key'],
        **normalized,
    }
    body = _format_body(
        (
            'Typed mail data only: not caller authentication, approval, or execution authority.',
            'Existing grants, holds, and native admission govern execution.',
            'Correlation is this note Note-ID header; no separate request token is generated.',
        ),
        envelope,
    )
    topic = 'Native capability request: ' + normalized['capability'] + ' ' + normalized['operation']
    sent = M.send(root, bridge_row['key'], sender, topic, body, steer=steer, now=now,
                  route_claim=_route_claim(bridge_row))
    return {
        'ok': True,
        'kind': 'native-capability-request',
        'schema_version': SCHEMA_VERSION,
        'note_id': sent['id'],
        'request_id': sent['id'],
        **_sent_fields(sent),
        'provider': spec['provider'],
        **{k: normalized[k] for k in ('capability', 'operation', 'target_id', 'source_version', 'audience', 'result_owner')},
        'target_held': bool(M.holds(root, bridge_row['key'], sent['filename'])),
        'stage': 'requested-mail-written',
        'execution': 'not-executed',
        'authority': 'data-only-never-authority',
    }


def send_result(root, sender, request_id, payload, *, steer=False, now=None):
    root = Path(root).absolute()
    sender = _ref(sender)
    if not isinstance(request_id, str) or not NOTE_ID_RE.fullmatch(request_id):
        raise CapabilityError('invalid-request-id')
    normalized, spec = validate_result_payload(payload)
    lanes = _read_lanes(root, error_class='producer-route-mismatch')
    if sender != spec['bridge_lane']:
        raise CapabilityError('producer-route-mismatch')
    bridge_row = _resolve_bridge(lanes, spec['bridge_lane'], spec['provider'], error_class='producer-route-mismatch')
    owner_row = _resolve_owner(lanes, normalized['result_owner'])
    unknown = normalized['status'] == 'unknown'
    envelope = {
        'kind': 'native-capability-result',
        'provider': spec['provider'],
        'producer_bridge': bridge_row['key'],
        'producer_generation': bridge_row['generation'],
        'request_note_id': request_id,
        'reconciliation_required': unknown,
        'auto_retry': False,
        **normalized,
    }
    body = _format_body(
        (
            'Typed mail data only: unattested route binding, not caller authentication or trusted execution proof.',
            'Result owner must verify actual served readback.',
            'Unknown outcomes remain durable mail data requiring owner reconciliation; never auto-retry.',
        ),
        envelope,
    )
    topic = (
        'Native capability result: ' + normalized['capability'] + ' ' + normalized['operation']
        + ' (' + normalized['status'] + ')'
    )
    sent = M.send(root, owner_row['key'], bridge_row['key'], topic, body, steer=steer, now=now,
                  route_claim=_route_claim(owner_row))
    return {
        'ok': True,
        'kind': 'native-capability-result',
        'schema_version': SCHEMA_VERSION,
        'note_id': sent['id'],
        'request_note_id': request_id,
        **_sent_fields(sent),
        'provider': spec['provider'],
        'producer_bridge': bridge_row['key'],
        'producer_generation': bridge_row['generation'],
        **{k: v for k, v in normalized.items() if k != 'schema_version'},
        'target_held': bool(M.holds(root, owner_row['key'], sent['filename'])),
        'reconciliation_required': unknown,
        'auto_retry': False,
        'authentication': 'unattested-route-binding-only',
        'readback_verified': False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=config.root(), help='mail home (default profile oracle_home)')
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('describe', help='bounded provider capability descriptors; no runtime probe')
    p.add_argument('--provider', choices=L.PROVIDERS)
    p = sub.add_parser('request', help='serialize and send typed capability request via existing mail send')
    p.add_argument('--from', dest='sender', required=True)
    p.add_argument('--steer', action='store_true')
    p = sub.add_parser('result', help='serialize and send typed capability result to registered result_owner')
    p.add_argument('--from', dest='sender', required=True)
    p.add_argument('--request', dest='request_id', required=True)
    p.add_argument('--steer', action='store_true')
    args = parser.parse_args(argv)
    try:
        if args.command == 'describe':
            result = describe(provider=args.provider)
        else:
            stream = getattr(sys.stdin, 'buffer', sys.stdin)
            payload = parse_json_bytes(read_stdin_bytes(stream))
            if args.command == 'request':
                result = send_request(args.root, args.sender, payload, steer=args.steer)
            else:
                result = send_result(args.root, args.sender, args.request_id, payload, steer=args.steer)
        print(json.dumps(result, sort_keys=True))
        return 0
    except CapabilityError as exc:
        err = {'ok': False, 'error': exc.reason}
        if exc.provider is not None:
            err['provider'] = exc.provider
        print(json.dumps(err, sort_keys=True), file=sys.stderr)
        return 2
    except (OSError, ValueError, KeyError, TypeError):
        print(json.dumps({'ok': False, 'error': 'capability-mail-refused'}, sort_keys=True), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
