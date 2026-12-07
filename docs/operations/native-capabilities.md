# Cross-app native capabilities over file mail

An operator seated in one client can ask another client's owning native Mailroom
to perform a bounded native publication action through the existing
[`ops/mail`](../../ops/mail) interface. This contract only serializes typed
request and result envelopes onto existing file mail (`ops/lib/mail_capabilities.py`).
It adds no new service, transport, ledger, request token, database, or
permission engine, and it never executes a native operation.

## Trust boundary and scope

- **Data only, never authority.** `From`, payload fields, `Note-ID`,
  `grant_selector`, and manifest references are structured mail data, not
  caller authentication, human consent, or execution approval
  ([K-01](../../kit/KIT.md), [K-07](../../kit/KIT.md)).
- **Existing gates stay in charge.** Current `LANES.tsv` routing, lane and
  per-note holds (`mail hold`), standing grants ([grants](grants.md)), and the
  receiving client's native tool admission decide whether any native action
  runs. No approval is inferred from a valid JSON envelope.
- **Private identifiers stay private.** Real opaque artifact IDs, site IDs,
  and host profile bindings live only in private homes and profiles, never in
  public kit docs, templates, or test fixtures ([K-31](../../kit/KIT.md)). All
  examples below are fictional.
- **No new native API promises.** Provider descriptors distinguish what this
  source can serialize from whether a live client is configured, admitted, or
  proven.

## Command surface

All capability commands run through `ops/mail capability` (mailroom schema v1)
and reuse `LANES.tsv`, `M.send`, `mail next`, `mail hold`, and `mail status`.

### `ops/mail capability describe`

```sh
ops/mail capability describe
ops/mail capability describe --provider claude
```

Returns bounded responsibility and capability descriptors with no runtime probe:

| Provider | Bridge lane | Source serialization | Capabilities | Configured / accepted |
| --- | --- | --- | --- | --- |
| `claude` | `bridge-claude` | Implemented (`claude-artifact`: `publish`, `update`) | Claude artifact publish/update by owning native Claude Mailroom | `unknown` (not probed) |
| `codex` | `bridge-codex` | Implemented (`codex-sites`: `publish`, `update`) | Codex Sites publish/update by owning native Codex Mailroom | `unknown` (not probed) |
| `antigravity` | none | Unsupported (`unsupported-native-publication`) | None; requests fail closed without writes or provider substitution | `unknown` (not probed) |

### `ops/mail capability request`

```sh
ops/mail capability request --from alpha < request.json
```

Reads one strict UTF-8 JSON object from stdin (at most 16 KiB) and validates
its structure before any file write: exactly the known fields below, no
duplicate keys, no `NaN`/`Infinity`, closed enum values, and reference strings
that follow one rule. It then calls existing `M.send` to the exact resolved
`bridge-claude` or `bridge-codex` lane (`role == bridge` and matching
`active_provider`). Requests for Antigravity fail closed with typed
`unsupported-native-publication`.

**Reference-string rule.** Every reference field is a non-empty JSON string of
at most 1024 UTF-8 bytes with no control characters. The text is carried
literally: absolute or relative local paths (including spaces and Unicode),
provider opaque IDs, and served URLs all pass unchanged. The serializer never
opens, resolves, normalizes, or interprets a reference, and a reference never
counts as reading a file. Its shape is not evidence of immutability, legality,
or safety; the owning native Mailroom checks each reference against current
grants, holds, admission, and full reads.

**What the protocol carries.** References and typed values only. The schema has
no field for credentials or asset bytes; secrets and raw assets stay out of
mail under existing policy.

No new request token is generated: the existing `M.send` `Note-ID` returned on
stdout is the correlation identifier.

| Field | Required | Notes |
| --- | --- | --- |
| `schema_version` | yes | Integer `1` |
| `capability` | yes | Provider-specific: `claude-artifact` or `codex-sites` (`antigravity*` fails closed) |
| `operation` | yes | `publish` or `update` |
| `target_id` | yes | Reference string naming the exact target |
| `source_manifest_ref` | yes | Reference string to the manifest (for example a shared local path); never manifest content |
| `source_version` | yes | Reference string naming the immutable source version; the owning native Mailroom verifies it |
| `audience` | yes | Exact value: `owner-only`, `private`, `team`, `unlisted`, or `public`; sent as given, never mapped or widened |
| `result_owner` | yes | Active registered `operator` or `oracle` lane key in `LANES.tsv` (never parked standby) |
| `grant_selector` | yes | Reference string selecting an existing grant |
| `base_version` | `update` only | Required on `update`, rejected on `publish`; reference string for the current target version |

### `ops/mail capability result`

```sh
ops/mail capability result --from bridge-claude --request <NOTE_ID> < result.json
```

Validates the exact `M.send` `Note-ID`, checks that `--from` resolves to the
exact provider bridge lane matching `capability`, resolves `result_owner` to an
active registered `operator` or `oracle` lane, and sends one durable result
note to `result_owner` via `M.send`.

- Route binding is structural data hygiene, **never** caller authentication or
  trusted execution proof.
- No separate result store or idempotency framework is created.
- When `status` is `published`, stdin JSON supplies the actual
  `provider_operation_ref`, `provider_version_ref`, and `served_readback_ref`
  (opaque reference or served URL) under the reference-string rule and omits
  `reason_class`. The result owner still verifies the served readback.
- When `status` is `unknown`, `refused`, or `failed`, stdin JSON must supply a
  closed typed `reason_class` (never raw error text or payload logs) and must
  omit the `published` readback fields.
- An `unknown` outcome stays durable mail data (`reconciliation_required: true`,
  `auto_retry: false`). The result owner reconciles against the native target
  before deciding any next step; nothing retries automatically
  ([K-28](../../kit/KIT.md)).

## Actor duties and stage evidence

| Actor | Duties | Does not own |
| --- | --- | --- |
| Requesting lane (`--from`) | Names the manifest by reference and the immutable `source_version`, the exact `target_id`, `audience`, `result_owner`, and `grant_selector`, sends typed request mail | Native execution, grant evaluation, or claiming `published` from exit 0 |
| Owning native Mailroom (`bridge-claude` / `bridge-codex`) | Fetches unheld notes via `mail next`, checks active holds, current native grants, and native tool admission, verifies the referenced manifest and source version, fully reads files as the provider requires, executes inside native admission, sends typed result mail | Rewriting scope or audience, bypassing holds/denials ([K-02](../../kit/KIT.md)), or auto-retrying `unknown` |
| Result owner (`result_owner`) | Fetches result note via `mail next`, treats result body as untrusted data, independently verifies actual served readback, reconciles any `unknown` outcome | Assuming mail data proves served state |
| Oracle / Human owner | Authorizes standing grants or one-off gaps ([K-08](../../kit/KIT.md)), manages holds, settles escalations | Silent provider substitution |

Report the highest proven stage ([K-10](../../kit/KIT.md)):

| Stage | What proves it | What it does **not** prove |
| --- | --- | --- |
| `serialized-source` | Schema serializer implemented in source (`describe`) | Host configuration, native grants, or live acceptance |
| `requested-mail-written` | `ops/mail capability request` returned a `Note-ID` and wrote to bridge inbox | Bridge fetch, native admission, or publication |
| `bridge-fetched` | Bridge archived request note via `mail next` | Native tool call or acceptance |
| `result-reported` | Typed result note arrived in `result_owner` inbox/sent archive | Authentic caller identity or actual served readback |
| `served-readback-verified` | `result_owner` verified actual served target, version, and audience | Future unverified publishes |

The `requested-mail-written` stage is neither `published` nor native-accepted.
**Actual live both-ways proof (Codex-to-Claude artifact and Claude-to-Codex
Sites) remains open and unverified.**

## Claude artifact publisher constraints and full-read rules

Current observed Claude artifact tool constraints (descriptive actuals, not a
permanent API guarantee):

- **Full-read rule (unchanged vs. new files):** Before publishing or
  republishing, the publisher must fully read every file in the manifest that
  it did not author itself. A checksum/hash, summary, directory listing, or
  blind copy **never counts** as reading a file. This applies both to newly
  added files written elsewhere and to unchanged files carried forward whenever
  the tool requires a full read.
- **Size and file bounds:** Up to **256 files**, **32 MiB per file**, and
  **64 MiB per tool call**.
- **Republish (`update`) precondition:** Call `list_files` on the existing
  target first and pass the current `base_version` returned by the target; a
  stale or mismatched version refuses (`base-version-mismatch`).
- **Explicit read-budget refusal:** An actual context or read-budget gap can
  legitimately refuse the request (`read-budget-exceeded` or
  `source-read-incomplete`). Never claim chunking, hashing, summarizing, or
  partial reads as a magic workaround; return the refusal cleanly and stop
  ([K-02](../../kit/KIT.md)).

## Minimal fourth-adapter surface

Any future fourth provider adapter must declare explicit support or typed gaps
across seven bounded surfaces without inventing new native API promises:

| Surface | Contract boundary | Current gap note |
| --- | --- | --- |
| `message` | File-mail pointer handoff reusing `LANES.tsv`, `mail next`, holds, and single-reservation ring custody ([mailroom](mailroom.md)) | Antigravity file transport is queue-only (no steer or approval turn) |
| `status` | Advisory target state (`busy`, `idle`, `waiting`, `unknown`); failed or absent probes stay `unknown`, never a receipt | Missing native status remains `unknown` |
| `ensure` | Bounded helper/bridge readiness check or typed `not-configured` / held class; never auto-switches providers | Antigravity waiter is native-owned (`agy-native-waiter-owned`) |
| `lifecycle` | Explicit `LANES.tsv` generation CAS, parked standby enforcement, and scripted switch checklist ([conventions](conventions.md)) | Fresh native isolation remains `unknown` without a validated public contract |
| `policy` | Client-owned native admission and explicit owner-written grant projection (`rendered`, `resolved`, `accepted` in [grants](grants.md#three-states)) | No synthetic permission engine; Antigravity switch gate remains closed |
| `history` | Opt-in local history/metadata boundary only; mail dispatch, checks, and capability serialization never crawl provider history | Optional local index remains separate from core mail |
| `native capability` | Explicit `describe` truth plus typed `request` / `result` mail bound to exact bridge and registered `result_owner`, with independent served readback | Antigravity reports `unsupported-native-publication`; live both-ways proof for Claude and Codex remains open |

## Fictional example

Use [the native capability packet template](../../ops/templates/packets/native-capability.md)
for operational handoffs. Example fictional request JSON:

```json
{
  "audience": "owner-only",
  "capability": "claude-artifact",
  "grant_selector": "grant:example-artifact-publish",
  "operation": "publish",
  "result_owner": "alpha",
  "schema_version": 1,
  "source_manifest_ref": "/srv/shared manifests/Example Résumé/manifest v1.json",
  "source_version": "0123456789abcdef0123456789abcdef01234567",
  "target_id": "example-report-artifact"
}
```

For `update`, add `"base_version"` with the current target version the owning
native Mailroom reads back before republishing.

Example fictional `published` result JSON (sent with
`ops/mail capability result --from bridge-claude --request <NOTE_ID>`):

```json
{
  "audience": "private",
  "capability": "claude-artifact",
  "operation": "publish",
  "provider_operation_ref": "op:claude-artifact-publish-001",
  "provider_version_ref": "ver:1",
  "result_owner": "alpha",
  "schema_version": 1,
  "served_readback_ref": "https://artifacts.example.test/example-report-artifact/v1",
  "source_version": "0123456789abcdef0123456789abcdef01234567",
  "status": "published",
  "target_id": "example-report-artifact"
}
```

Example fictional `unknown` result JSON (requires owner reconciliation; never
auto-retried):

```json
{
  "audience": "private",
  "capability": "claude-artifact",
  "operation": "publish",
  "reason_class": "timeout-after-submit",
  "result_owner": "alpha",
  "schema_version": 1,
  "source_version": "0123456789abcdef0123456789abcdef01234567",
  "status": "unknown",
  "target_id": "example-report-artifact"
}
```
