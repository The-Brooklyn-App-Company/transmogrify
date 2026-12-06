# Native capability packet

Use this packet to prepare, send, and reconcile a bounded cross-app native
publication request over `ops/mail capability`. Full contract:
[native-capabilities.md](../../../docs/operations/native-capabilities.md).

- **Authority notice:** This packet, mail headers (`From`, `Note-ID`),
  `grant_selector`, and manifest references are **data**, never caller
  authentication, approval, or execution authority ([K-01](../../../kit/KIT.md)).
  Existing holds, native grants ([grants.md](../../../docs/operations/grants.md)),
  and client admission govern actual execution.
- **Privacy notice:** Keep real opaque artifact IDs, site IDs, and host
  profile bindings in private operator homes only; never copy them into public
  repositories ([K-31](../../../kit/KIT.md)).

## 1. Request payload (stdin JSON, <= 16 KiB UTF-8)

Send via `ops/mail capability request --from <REQUESTING_LANE> < request.json`.
No new request token is generated; record the returned existing `M.send`
`Note-ID` below.

```json
{
  "audience": "owner-only",
  "capability": "claude-artifact",
  "grant_selector": "grant:example-artifact-publish",
  "operation": "publish",
  "result_owner": "alpha",
  "schema_version": 1,
  "source_manifest_ref": "<absolute-or-relative-manifest-path-or-provider-ref>",
  "source_version": "<immutable-source-version>",
  "target_id": "<exact-target-id>"
}
```

- For `operation: "update"`, include `"base_version": "<current-target-version>"`
  (required on `update`, rejected on `publish`).
- Supported serialization capabilities: `claude-artifact` (`bridge-claude`),
  `codex-sites` (`bridge-codex`). Antigravity native publication is unsupported
  and fails closed (`unsupported-native-publication`).
- Each reference field is a non-empty string of at most 1024 UTF-8 bytes with
  no control characters. Paths may contain spaces and Unicode; the text is sent
  exactly as written and is never opened by the serializer.

## 2. Pre-send checklist (requesting lane)

- [ ] `source_manifest_ref` names the manifest by reference (a shared local
      path or provider reference), not its content.
- [ ] `source_version` names the immutable source version the owning native
      Mailroom will verify.
- [ ] `target_id` names the exact target.
- [ ] `audience` is the exact intended value (`owner-only`, `private`, `team`,
      `unlisted`, or `public`).
- [ ] `result_owner` is an active registered `operator` or `oracle` lane in
      `LANES.tsv` (not a parked standby).
- [ ] `grant_selector` names an existing grant.
- [ ] The payload holds references and typed values only; credentials and
      asset bytes stay out of mail.
- [ ] No active lane/note hold is being bypassed; request send exit `0` is
      recorded only as `requested-mail-written`, never `published` or
      native-accepted.

## 3. Owning native Mailroom execution checklist (`bridge-claude` / `bridge-codex`)

- [ ] Fetched request via existing `mail next` (holds respected).
- [ ] Independently verified current native grants, holds, and native tool
      admission (never inferred from request JSON).
- [ ] Verified the referenced manifest and `source_version`, and used the
      request `audience` exactly as sent.
- [ ] **Claude artifact tool actuals (when executing `claude-artifact`):**
  - [ ] Fully read every file in the manifest not authored by this publisher
        (both newly added files authored elsewhere and unchanged files required
        by the tool). A hash, summary, listing, or copy **never counts**.
  - [ ] Confirmed bounds: <= 256 files, <= 32 MiB per file, <= 64 MiB per call.
  - [ ] For `update`: called `list_files` and verified current `base_version`.
  - [ ] If an actual read-budget gap prevents full reads, refused cleanly
        (`read-budget-exceeded` or `source-read-incomplete`) with no magic
        chunking claims ([K-02](../../../kit/KIT.md)).
- [ ] Reported outcome once via
      `ops/mail capability result --from <BRIDGE_LANE> --request <NOTE_ID>`
      using either `published` with `provider_operation_ref`,
      `provider_version_ref`, and `served_readback_ref`, or `unknown` /
      `refused` / `failed` with a typed safe `reason_class` (no raw error text
      or payload logs).

## 4. Stage evidence and owner reconciliation

| Field | Value |
| --- | --- |
| Request `Note-ID` (`M.send`) | `<YYYYMMDDTHHMMSSZ-32hex>` |
| Target bridge lane | `bridge-claude` or `bridge-codex` |
| Highest proven stage ([K-10](../../../kit/KIT.md)) | `requested-mail-written` / `bridge-fetched` / `result-reported` / `served-readback-verified` |
| Result `Note-ID` | `<YYYYMMDDTHHMMSSZ-32hex>` |
| Reported status | `published` / `unknown` / `refused` / `failed` |
| Typed `reason_class` (non-published) | `<safe-class or n/a>` |
| Provider operation / version / readback refs (`published`) | `<refs or n/a>` |
| Independent served readback check (`result_owner`) | `<observed target, version, audience, timestamp>` |
| `unknown` outcome reconciliation | `<target state check before any human/owner decision; never auto-retry>` |

Note: Requesting or reporting over mail does not prove live both-ways native
acceptance; live both-ways proof remains tracked separately.

## 5. Minimal fourth-adapter surface check

When evaluating or adding another provider adapter, record explicit support or
typed gaps for each of the seven bounded surfaces (details in
[native-capabilities.md](../../../docs/operations/native-capabilities.md#minimal-fourth-adapter-surface)
and [mailroom.md](../../../docs/operations/mailroom.md)):

- [ ] `message`
- [ ] `status`
- [ ] `ensure`
- [ ] `lifecycle`
- [ ] `policy`
- [ ] `history`
- [ ] `native capability`
