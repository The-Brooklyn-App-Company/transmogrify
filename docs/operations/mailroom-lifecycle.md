# Mailroom lifecycle through the switch checklist

Source procedure and controller design for commission-based operator (`version 4`)
and paired primary (`version 5`) switches in [`ops/lib/mail_switch.py`](../../ops/lib/mail_switch.py).
This document describes implemented source behavior and explicit gaps; it is
neither an installed grant nor a claim of native acceptance. Public `v2.0.1`
remains unchanged ([operations overview](README.md)).

## Ownership and boundaries

The active primary Oracle owns authorization, approved creation plans, native
readback verification and grant publication. Mailrooms execute only their
installed fixed commissions in their own native app under actual installed duty
and native tool admission.

- `ops/lib/mail_switch.py` makes no native app, UI, provider CLI or network
  calls. It writes only the existing resumable checklist
  (`inbox/logs/switch-<lane>.state`) and, after an inverse, its archived sibling
  (`inbox/logs/switch-<lane>.inversed-<gen>-<digest>.state`), the strict route table (`LANES.tsv`), the
  Oracle keeper (`ORACLE-LOCK`) during paired primary switches, durable retired
  address custody (`inbox/logs/retired-addresses.tsv`) and canonical mail
  envelopes (`ops/lib/mail_cli.py`).
- Plan files, checklist state, executor references and cooperative terminal
  results are bounded metadata only—never caller authentication or human
  approval ([K-01](../../kit/KIT.md), [K-08](../../kit/KIT.md)).
- Existing already-created operator switches (`version 1`) remain supported
  unchanged. Opt-in `--mailrooms` migrates an open `version 1` operator
  checklist to `version 4` while preserving every existing field and observation.
- Legacy keeper-last primary checklists (`version 3`) are never migrated or
  reinterpreted (`primary-legacy-checklist-not-migrated`), and no automatic
  rollback is added; interrupted or failed states remain under explicit owner
  recovery. Primary (`oracle` / `version 5`) switches refuse `--inverse`
  (`primary-switch-inverse-refused`); an open non-primary switch can be
  explicitly inversed ([inverse](#explicit-inverse-of-an-open-non-primary-switch)).

## Pre-CAS creation and designated executor

Without `--create-plan`, a switch moves the role to an already-existing
address and requests no fresh creation. `--create-plan PATH` opts into fresh registered-role creation before any target
policy check, route CAS, keeper write, claim release, retirement or switch-in.
The plan JSON must carry exact fields: `key`, `role`, `home`, `provider`,
`model`, `effort`, `handoff`, `settled: true`, and bounded `custody`. The
controller checks plan shape and exact equality with registered `key`, `role`,
`home`, target `provider` and committed `handoff`; confirming that `model`,
`effort` and `settled` match the approved plan remains the owner's verified
responsibility.

Starting or continuing an open creation stage (`to.address` empty, no accepted
`RETURNED` creation) requires `--executor PROVIDER:ADDRESS` and
`--executor-authorization REF`:

- At creation start, the controller verifies that the configured Oracle key
  (`oracle_key`, default `oracle`) jointly matches `LANES.tsv` and
  `ORACLE-LOCK`, refuses any Mailroom bridge address as executor, and records
  `lifecycle.executor = {identity, oracle, keeper_sha256}` in the checklist.
- Every subsequent call while creation is open must present the exact recorded
  executor identity and reference, and the recorded Oracle route and keeper
  digest must be byte-for-byte unchanged (`lifecycle-executor-mismatch` or
  `lifecycle-authorization-context-changed`).
- When an owner-verified, fresh creation `RETURNED` result is imported
  (`--mailroom-result PATH --attest-readback NOTE_ID`), the executor-scoped
  call **ends immediately** with `steps: ["creation-returned"]` and
  `created_address`. It performs no target gate, route CAS, keeper write, claim
  release, address retirement, switch-in or pin/archive commission.
- Passing `--executor` outside an open creation stage—including after
  `creation-returned`—is refused (`designated-executor-creation-stage-only`).
  A separate ordinary owner controller invocation without `--executor`
  continues the persisted checklist through the ordinary target, handoff,
  primary and CAS gates.

Creation readback requires exact fields `address`, `home`, `role`, `model`,
`effort`, `preflight: true`, `created: true`, `bootstrap_only: true` and boolean
`pinned` (the truthfully observed pin state, never a default):

- `home`, `role`, `model` and `effort` must match the approved creation plan
  (never inheriting a cheap Mailroom model or dropping effort/home).
- `address` must not already be registered in any `LANES.tsv` column for the
  target provider; genuine freshness still rests on owner-verified native
  provenance.
- Operator creation requires `pinned: true`. Primary Oracle creation requires
  `pinned: false`; reporting `pinned: true` before the post-claim pin stage is
  refused (`primary-creation-pin-precedes-post-claim-stage`) without accepting,
  unpinning or replaying.

## Operator (`version 4`) and paired primary (`version 5`) order

### Operator lifecycle (`version 4`)

1. Optional pre-CAS creation (`--create-plan`, designated executor stops at
   `creation-returned`).
2. Ordinary owner continuation: target grants gate, committed `NOTES.md`
   current-state handoff, hold check, `LANES.tsv` generation CAS, outgoing claim
   release (when `task_cli` is configured) and durable retired-address custody.
3. Commission old and new providers' Mailrooms (`bridge-<provider>`) under
   `mailroom-switch-pins` (coalesced into one commission for same-provider
   rollovers).
4. Once all pin commissions are `RETURNED` with exact readback AND the existing
   `old-pin`, `new-pin` and `model-readback` marks are supplied, publish the
   reserved `--steer` switch-in note.
5. Close only after the exact reserved switch-in envelope is filed (fetched) AND
   either a post-switch owned working task claimed by the exact incoming
   address (`claimed_by == to.address`, bounded one-row witness) or a guarded
   `idle-ok` disposition (refused while any ready/working owned task remains) is
   observed. Claims by the outgoing or an unrelated identity, or from before the
   switch-in, never close the lifecycle. Legacy `version 1` checklists keep
   their original witness.

### Explicit inverse of an open non-primary switch

`--inverse` (`inverse=True` in `ops/lib/mail_switch.py`) turns an open
non-primary switch (`version 1` or `version 4`) back to its recorded `from`
route. It is never automatic: without `--inverse`, a switch back still refuses
with `different-switch-open`. It adds no caller identity check: as for any
switch, caller authorization remains external; `--apply` enables mutation under
the existing guards.

- **Refused cases:** a primary lane or `version 5` checklist
  (`primary-switch-inverse-refused`, or the existing operator-only refusal when
  no lifecycle is open); no open checklist or a completed one
  (`no-open-switch-to-inverse`); `--create-plan`, `--executor` or
  `--mailroom-result` with `--inverse` (`inverse-takes-no-lifecycle-input`); a
  target other than the exact `from` provider and address
  (`inverse-target-mismatch`; a same-provider rollover needs `--address`
  naming `from.address`); and a live route equal to neither `from` nor `to`
  (`inverse-route-drifted`).
- **Prior commissions first:** while any prior Mailroom request is published
  without a terminal result, or is `unknown` or `UNKNOWN`, the inverse refuses
  (`inverse-prior-commission-in-flight`). Import its result through the
  ordinary `--mailroom-result` path first.
- **Prior checklist kept verbatim:** before the live checklist is overwritten,
  its exact bytes are written once to
  `inbox/logs/switch-<key>.inversed-<G+1>-<digest>.state`, where `<digest>`
  is the first 16 hex digits of its SHA-256. The sibling is created with a
  hard link and never replaced; an existing sibling with the same bytes (an
  interrupted earlier inverse) is reused, and one with other bytes refuses
  (`inverse-archive-conflict`).
- **Post-CAS** (live route is `to` at `G+1`): the switch from `to` at `G+1`
  back to `from` at `G+2` runs through the unchanged new-switch path: dry-run,
  target grants gate, committed handoff, bounded `--next-action`, marks,
  lane-hold guard (`switch-in--steer.md`), route CAS, claim release for the
  aborted address, `retired-addresses.tsv`, `version 4` pin commissions,
  fresh switch-in note and claim or `idle-ok` completion. The sibling is
  written only after those guards pass, immediately before the checklist is
  replaced. Later steps continue as an ordinary open switch **without**
  `--inverse`; repeating `--inverse` refuses with `inverse-target-mismatch`.
- **Pre-CAS** (live route is still `from` at `G`, including an open or
  creation-returned `version 4` creation stage): with `--apply`, the sibling
  is written and the checklist is closed as a completed no-op (`to` set to
  `from`, pin marks cleared, `version 4` lifecycle emptied). `LANES.tsv`,
  claims, retired addresses and commissions are untouched; marks refuse
  (`inverse-close-takes-no-marks`). A created address appears only in the
  sibling.
- **Note custody:** the inverse never opens, deletes, archives, unholds or
  replays a note, hold or ledger row, including a held or unknown prior
  switch-in note, prior commission notes and unknown ring rows
  ([K-07](../../kit/KIT.md), [K-28](../../kit/KIT.md)).
- Synthetic unit and fixture coverage only; no native or runtime activation.

### Paired primary lifecycle (`version 5`)

Primary switches require `--mailrooms` (or `--create-plan`), exact
`--primary-evidence PATH` (`authorization`, `quiescence`, `target`), a
committed primary checkpoint of existing Oracle home documents plus a bounded
16 KiB `JOURNAL.md` tail (never full journal history), and an installed primary
policy gate contract:

1. Optional pre-CAS creation under the designated-executor rule above, with
   `pinned: false` readback. The executor call stops at `creation-returned`.
2. In a separate ordinary owner invocation: verify target policy gate, primary
   checkpoint, holds and preimages, then persist the paired intent in the same
   checklist (`primary.new_keeper`, `lifecycle.pair = {route_sha256,
   keeper_sha256}` and the reserved switch-in `note` identity). Then run the
   `LANES.tsv` generation CAS and the `ORACLE-LOCK` keeper write **adjacent
   under the same directory and lane locks**, with no commission, switch-in,
   claim release, retirement or task write between them.
3. Only after the joint new Oracle match (`LANES.tsv` and `ORACLE-LOCK` both
   name `to`): release outgoing claims (when `task_cli` is configured), record
   retired-address custody, and publish the reserved switch-in note to the new
   Oracle.
4. Only after actual first fetch (the exact reserved switch-in envelope is filed
   in the archive, never inferred from send success) AND a post-switch working
   task claim by the exact new address (or guarded `idle-ok` after fetch when no
   ready/working owned tasks exist): commission the new app's Mailroom (pin new
   Oracle) and the old app's Mailroom (unpin and archive old Oracle) under
   `mailroom-switch-pins`. Requests bind the new route and results route to the
   **new** jointly matching Oracle. Close requires all pin stages `RETURNED`
   plus the existing `old-pin`, `new-pin` and `model-readback` marks.

### Crash-gap custody and stated limitation

If a crash occurs between the `LANES.tsv` atomic rename and the `ORACLE-LOCK`
atomic rename (`LANES.tsv` equals `to`, `ORACLE-LOCK` still equals `old`), the
next resume completes only the exact recorded pair before any claim release,
retirement, switch-in or commission. It requires the exact recorded keeper
intent, old keeper digest, byte-identical post-CAS `LANES.tsv` digest, no hold
and an unpublished switch-in note.

- **Stated strict-digest limitation:** because resume checks the whole-file
  `LANES.tsv` SHA-256 against `lifecycle.pair.route_sha256`, any unrelated row
  edit during that narrow crash gap fails closed
  (`paired-route-preimage-changed`) and requires explicit owner recovery rather
  than re-deriving intent.
- A keeper restored to old bytes after the switch-in note was already published
  refuses (`switch-in-published-before-paired-keeper`).
- **Canonical fetch during the gap:** `mail next` for the primary role requires
  three things: the exact `LANES.tsv` claim, the configured `oracle_key`, and a
  configured keeper whose `holder`/`session` equals the current route's
  provider/address. This is checked before any note body is opened, again
  under the lane lock, and again before each body opens. So during the gap
  both the old and the incoming tuple park. No body is printed, no receipt is
  written and no ring is acknowledged; unread mail stays. A missing, malformed
  or mismatched keeper also parks. Fetch never creates or repairs the keeper;
  only the controller's exact recorded pair resume publishes it. `mail
  dispatch` and the Claude relay apply the same admission to the primary lane
  and park (`primary-holder-unpaired`) without ringing or commissioning.
  Operator and bridge fetch admission is unchanged and never reads the keeper.

## Commission custody and terminal results

- Every commission reserves its canonical `Note-ID` and switch/actor/stage
  binding in the checklist **before** checking grant applicability or publishing
  mail. The ordinary mail body carries only the exact grant ID
  (`mailroom-create-role` or `mailroom-switch-pins`) and registered lane key.
- Publication marks `unknown` before `mail send` and `published` after. An
  archived envelope is recognized without resurrecting unread mail; an `unknown`
  state with a missing envelope is **never** automatically republished.
- Terminal results carry exact fields `request_id`, `key`, `started_at`, `from`,
  `to`, `actor`, `stage`, `status` (`RETURNED`, `BLOCKED` or `UNKNOWN`),
  `reason` and `readback`. Wrong binding, stale bridge actor, duplicate import,
  missing owner readback attestation, or `enumeration_complete` not strictly
  `true` on archive readback are refused. `BLOCKED` and `UNKNOWN` terminals
  remain recorded without blind retry.

## Configuration seams

`ops/mail` and `ops/lib/mail_config.py` reuse the existing profile paths
(`oracle_home`, `oracle_key`, `inbox_dir`, `sent_dir`, `lanes_file`, `task_cli`)
and add four optional `x_*` profile seams (safe under `ops/lib/core.sh` without
unknown-key warnings). None of them create authority or weaken fail-closed
defaults:

| Profile key | Env var | Default | Contract |
| --- | --- | --- | --- |
| `x_mail_grant_reader` | `AO_MAIL_GRANT_READER` | Unset (BLOCKED) | Optional read-only executable (absolute regular file, no symlinks, no shell evaluation) invoked as `CMD --root ROOT --bridge BRIDGE --grant GRANT`. Must print bounded JSON (<= 4096 bytes) `{"applicable": true\|false}` (optional matching `bridge`/`grant`/`reason`). Supplies commission applicability data only, **never** native authority. Unset, non-zero exit, invalid JSON or `false` marks the commission terminal `BLOCKED`. |
| `x_mail_primary_gate` | `AO_MAIL_PRIMARY_GATE` | Unset (typed refusal) | Optional read-only primary policy checker (absolute regular file, no symlinks, no shell evaluation) invoked as `CMD --gate KEY TARGET` after verifying Oracle home `AGENTS.md` managed grants markers (and Codex policy metadata for `codex`). When unset, primary switches refuse `primary-policy-contract-unsupported`; primary is never downgraded to an ordinary operator check. |
| `x_mail_primary_docs` | `AO_MAIL_PRIMARY_DOCS` | `AGENTS.md:32768,BACKLOG.md:32768,SCHEDULES.md:32768,KIT.local.md:8192,MANDATE.md:16384` | Optional comma-separated repo-relative primary checkpoint files (each optional `:BYTES`, 1..65536, max 16 files; `JOURNAL.md` is always checked separately via the bounded 16 KiB tail). |
| `x_mail_keeper` | `AO_MAIL_KEEPER` | `<lanes_dir>/ORACLE-LOCK` | Optional path to the four-line Oracle keeper file when not alongside `LANES.tsv`. |

## Actual current gaps (design vs measured support)

- **No `version 5` primary lifecycle journey is natively accepted yet.** All
  coverage in this checkout is synthetic unit/fixture testing only.
- **Claude native creation is gated per operation by user origin:** it needs
  the owner's own user turn or acceptance of a proposal card for that
  operation; no standing delegation is currently established. Automated-origin
  creation is refused (`BLOCKED`). Do not relabel origin, proxy human origin,
  repeat archive/unarchive, hand-edit trust files, fall back to UI/CLI or
  replay a refused create.
- **Hooks are not authorization:** an unset or failing seam below yields
  `BLOCKED` or a typed `unsupported` refusal; a configured seam supplies data
  only. Codex and Antigravity grant applicability and actual native admission
  remain instance-specific and unproved.
- **Codex native creation and archive remain manual today:** full native
  commission execution, complete paginated enumeration and readback are not
  live-accepted.
- **Antigravity lifecycle and native gate remain unproved/held:**
  `grants.sh check --gate KEY antigravity` and `mail_switch.gate(...,
  'antigravity')` remain deliberately refused (`unsupported`); Antigravity
  creation, wake, steer, re-arm and primary adoption are not admitted.
- **Fetch-side keeper check is metadata consistency, not authority:** canonical
  `mail next` uses the same keeper parser/predicate as the controller
  (`ops/lib/mail_lanes.py`). This is a source-level fix with synthetic coverage
  only; no native acceptance. It does not authenticate the caller or grant
  anything. Before adoption, the live `ORACLE-LOCK` must already name the
  current `LANES.tsv` Oracle provider/address, or the Oracle's own fetch parks.
- **No new grants or live role adoption:** configuring a hook or porting this
  controller installs no grants and changes no live host or app configuration.
  The generic capability contract ([`ops/lib/mail_capabilities.py`](../../ops/lib/mail_capabilities.py))
  and this lifecycle controller represent implemented source design, not
  measured cross-app native acceptance.

## Existing host integrations

The portable CLI does not migrate an installation's custom approval-relay,
retired-address parking, standby-notice or Bridge-rearm adapters. Preserve
those host-owned interfaces during adoption; a profile is not a compatibility
shim for missing commands. This release supplies the documented portable
contracts and read-only seams only. Convergence of additional host adapters
remains separate work, with its own compatibility and native acceptance proof.
