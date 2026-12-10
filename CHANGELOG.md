# Changelog

## 2.2.2

2026-12-10 patch release. Site security dependency updates, a cap on long
hold reviews, Mailroom watchdog push gating, a Bridge send lint, deduplicated
Codex grant citations and one documentation rule. No runtime, Node.js 20
package minimum or compatibility pin changes for the package; the site now
needs Node.js 22.23.4 or newer to build. Installing or upgrading changes no
authority, live client settings, grant policy, hooks or schedules.

- **Site security dependency updates:** Astro 7.4.14, @astrojs/sitemap
  3.7.6, @astrojs/check 0.9.12 and linkedom 0.18.15, which resolve sharp
  0.35.5 and smol-toml 1.9.1. This fixes the site's open advisories for
  astro, sharp and smol-toml, and the css-what advisories on its dev path.
  esbuild is added as a site devDependency, which the updated build needs.
  Three moderate css-what advisories remain under svgo (fixed only by
  css-what 8, a major version that svgo 4.1.0 doesn't accept; the site
  doesn't load svgo). The site's Node.js minimum is now 22.23.4, as Astro 7.4
  requires. Page JavaScript grows 194 B (brotli) from Vite's larger
  dynamic-import preload helper; performance budgets are refreshed.
- **14-day cap on new hold review dates** (K-07): `ops/mail hold`
  (`ops/lib/mail_cli.py`) now refuses `--review-at` dates more than 14 days
  after creation unless the caller passes a non-empty `--long-reason TEXT`
  explaining why a longer hold is required, which is stored in the hold JSON
  as `long_reason`. Existing hold files and `ops/lib/mail_check.py`
  validation are unchanged.
- Docs: an operator active on Claude must also be top-level, never nested
  under the session that created it. The creator sets the registry title at
  creation and detaches the new session at once
  ([conventions](docs/operations/conventions.md#sidebar-and-titles)).
- **Deduplicated Codex grant citations** (K-08, K-14, K-15): `ops/lib/grants.py`
  renders each identical date + provenance citation line
  (`- (date; provenance)`) once per grant in first-seen source order in Codex
  `AGENTS.md` and `.codex/config.toml` `[auto_review]` projections, without
  altering canonical `GRANTS.md` sources, `source_sha256` invalidation, or
  Claude/Antigravity verbatim quote rendering
  ([Grants](docs/operations/grants.md#rendering)).
- **Mailroom watchdog episode push gating and Resolved push** (K-28, K-37):
  `ops/lib/mail_check.py` requires an open overdue episode to persist for at
  least 10 minutes (`EPISODE_PUSH_SECONDS = 600`) before sending its single
  phone push; self-clearing episodes under that threshold never push. Once an
  alert push is accepted for an episode, clearing that episode sends a single
  crash-safe, retry-bounded "Resolved" push (never repeated while open or after
  clear). Hold-review behavior from `2.2.1` is unchanged.
- **Urgent steer behind partial-fetch leftovers** (K-28, K-37):
  `ops/lib/mail_dispatch.py` evaluates `partial-fetch-drain-grace` for a
  pending urgent `steer` ring against the unsteered urgent note timestamps so a
  newly arrived steer note behind a reserved queue ring is not delayed behind
  an older leftover queue note, and adds a same-minute queue-then-steer replay
  fixture on synthetic lane `alpha`.
- **Bridge note send lint** (K-09, K-37): canonical mail send (`ops/lib/mail_cli.py`)
  now refuses notes from Bridge/Mailroom senders (lanes with role `bridge` in
  `LANES.tsv`, or `bridge`/`mailroom` sender labels) that contain imperative
  lines telling a recipient to click, tap, or press an on-screen control or to
  approve, allow, or accept a pending native prompt, dialog, or permission, or
  `Needs: unblock:`/`Needs: decision:` lines requesting such a click or
  approval, before any inbox write. Factual Bridge stall/status reports and
  non-Bridge senders remain accepted
  ([Mailroom](docs/operations/mailroom.md#concise-canonical-notes-and-explicit-lookup)).

## 2.2.1

2026-12-09 patch release. The Mailroom v1 watchdog (`ops/lib/mail_check.py`)
no longer sends a phone push when a hold's review date passes. A due hold
review still opens the lane alert and its Oracle note, and now also sends
one "Hold review due" note per episode to the hold's owner lane, when that
owner is an existing lane inbox not under a lane-wide hold. An owner note
left unread becomes an ordinary unread deadline under the existing rules.
Invalid hold metadata, scan errors and overdue unheld notes push as before.
Hold owners that are not lane-shaped names are not echoed in check output.
An owner note the owner already fetched is never republished, even after
a crash before the watchdog saved its state.
No other behavior, dependency, runtime or compatibility pin changes.

## 2.2.0

2026-12-07 minor release under the existing release-owner exception
([ROADMAP](ROADMAP.md#release-gate-and-recorded-exceptions)). Claude Code and
Codex remain the supported worker-lane clients; Antigravity source and
contracts remain experimental, not managed worker or lifecycle parity. The
Node.js 20 minimum, runtimes, dependency selections and every measured
compatibility pin are unchanged.

Installing or upgrading changes no authority, live client settings, grant
policy, hooks or schedules. The additions below ship as opt-in source and
contracts with synthetic fixture and unit-test coverage only: live native
instruction uptake, real grant-covered action admission, fresh-desktop
provenance, independent native consumption, native queue absence, under-3-second
latency, automatic full recovery, clean-machine onboarding and Antigravity or
all-three acceptance remain unproved.

Four native requirements remain open under the release-owner exception and are
actively worked, not permanent limits:

1. Waking a closed Claude Mailroom.
2. Creating and recovering Antigravity operators.
3. Mailroom-run cross-provider publishing.
4. Proven instruction uptake on a genuine fresh start.

Other declared fresh-machine and live-operations acceptance gaps also remain
open under the same exception. The deprecated `ops/lane.sh` alias still ships;
its removal remains deferred.

- **Owner opt-in holder-approval envelopes** (K-01, K-03, K-08, K-28):
  `ops/mail send LANE --holder-approval --date DATE --action ACTION --target TARGET`
  reads the owner's verbatim words on stdin and publishes one exact-body
  envelope over the native Codex Mailroom helper (`codex-mail-helper.cjs`
  invoking `codex queue --thread ADDRESS --message BODY`). Refuses before any
  write unless the grants file validates with one live `authority` grant
  (`codex: yes`) covering the target operator lane, the exact words appear in
  the configured owner journal (`x_mail_approval_journal`, default
  `JOURNAL.md`) under a non-future `DATE`, the caller matches the live Claude
  Oracle holder ancestry, holds are clear and the helper generation is live.
  The helper consumes and rechecks within 120 seconds, never replays unknown
  outcomes, refuses the approval shape on ordinary Oracle mail to Codex lanes and returns
  typed refusals for unsupported holders or targets. Delivery confirms file or
  queue acceptance only, not recipient reading, human origin or action
  admission ([Grants](docs/operations/grants.md#standing-release-authority-and-one-off-approvals)).
- **Distinct urgent native-steer custody and queue-only coalescing** (K-28,
  K-37): canonical `ops/mail dispatch` keeps one ordinary ring reservation per
  exact native target plus at most one distinct urgent `steer` ring behind a
  reserved queue ring on steer-capable providers without releasing, replacing
  or replaying the queue ring. Each urgent note identity buys at most one steer
  ring across restarts, fetch epochs and compaction unless its prior attempt
  was proved not-sent or not-started; later notes of any urgency coalesce while
  a steer ring is reserved. Queue-only transports (including Antigravity file
  transport) coalesce urgent notes onto the single queue reservation with a
  shorter alarm lease. Per-ring custody and relay claims stay isolated across
  urgent and ordinary delivery
  ([Mailroom](docs/operations/mailroom.md#canonical-mail-dispatch-and-claude-relay)).
- **Concise canonical notes, send aliases, Oracle previews and explicit lookup**
  (K-09, K-10, K-35): `ops/mail send` accepts an exact lane key, unique
  case-insensitive display name, or unique key/name prefix (while fetch and
  lookup keep exact lane and tuple requirements) and enforces a 1,200 UTF-8
  byte concise operator note contract (single-sentence summary, `Needs`,
  `Stage` with `seen:`/`inferred:`, at most six top-level bullets, one
  `Evidence: PATH` line). Internal typed capability, lifecycle and relay
  publishers use the shared library publisher with exact lane keys. For the
  Oracle lane, `ops/mail next` shows the Note-ID and three header lines
  (placing switch-in next actions in those visible headers and emitting bounded
  metadata for legacy/nonconforming notes), while `ops/mail show ID --lane ...`
  reads a full note within a 1 MiB bound under caller/keeper and hold admission
  without archiving or recording consumption
  ([Mailroom](docs/operations/mailroom.md#concise-canonical-notes-and-explicit-lookup)).
- **Lossless citation-based Codex grant projection and budgets** (K-08, K-10,
  K-14, K-15): `grants.sh render-codex` projects the same citation-based
  operative grant clauses into both each home's `.codex/config.toml`
  `[auto_review]` policy and its managed `<!-- GRANTS:BEGIN ... -->`..`<!-- GRANTS:END -->`
  block in `AGENTS.md`, citing approval dates and source headings while
  retaining verbatim words in canonical `GRANTS.md` and factoring exact
  repeated restrictions by grant applicability. Preflights the whole batch
  before writing, preserves foreign bytes and file modes, bounds file reads,
  warns on grant text from 14,336 UTF-8 bytes, enforces a hard 28,672 UTF-8
  byte cap on the conservative global plus `.git`-bounded project instruction
  chain (unwaived by larger `project_doc_max_bytes`), refuses unmanaged or
  foreign producer markers (marker migration remains owner-reviewed), and adds
  count-only `grants.sh check-instructions`
  ([Grants](docs/operations/grants.md#rendering)).
- **Grant lifecycle, explicit legacy readers, weekly consolidation report and
  transient preimage cleanup** (K-08, K-10, K-22): distinguish `general` and
  expiring `one-off` grants (bounded to 14 days from newest words date),
  require `why-new-id` for new categories, share top-level exclusions with
  optional `[only: ...]` applicability and derive typed Claude `autoMode.allow`
  entries mechanically from canonical clauses. Explicit opt-in legacy readers
  (`grants_source_format=legacy-standing` and `grants_providers_source`)
  preserve finite expiries and actor limits without silently migrating older
  sources or adopting foreign producer markers. `grants.sh report` emits a
  deterministic metadata-only byte/overlap/expiry/duplication report wired into
  the existing weekly cross-review (`ops/cross-review.sh`). Renderers retain at
  most one transient `*.bak-current-grants` preimage and remove only that
  call's unchanged preimage after consistency/readback checks pass, leaving
  historical and externally changed backups untouched. New
  `ops/templates/oracle/GRANTS.md` categories ship inactive until the owner
  records real approval
  ([Grants](docs/operations/grants.md#lifecycle-and-deterministic-maintenance)).
- **Structured observed-load comparison** (K-10, K-11): `grants.sh probe`
  prints a prompt for an independently authorized fresh Codex startup and
  compares a bounded structured JSON result (`grant_ids`, `final_grant_id`,
  `final_exclusion`, `source_sha256`) against the exact current grant tail
  using `GRANTS-ACCEPTED.tsv` (`check --require-accepted` gates on recorded
  acceptance). No model, restart or authority is created by the probe; observed
  instruction load remains separate from real grant-covered action admission
  and provider parity
  ([Grants](docs/operations/grants.md#fresh-load-result-and-acceptance)).

### Known issues

No P0 or P1 findings remained in the final scoped review (not an unqualified
clean review); two P2 items remain parked:

- **Preliminary budget check on ancestor-shrinking batches:** an otherwise safe
  batch that shrinks an ancestor home's managed `GRANTS` block can be refused
  during preliminary instruction-budget checks before the ancestor's
  post-render byte reduction is credited.
- **Short repeated restriction factoring:** the repeated-restriction factoring
  estimate can grow rendered output when short repeated
  restrictions are factored into a shared block.

## 2.1.0

Released 2026-12-06 on the release owner's dated exception
([ROADMAP](ROADMAP.md#release-gate-and-recorded-exceptions)). Claude Code and
Codex remain the supported worker-lane clients; the Node.js 20 minimum and
every measured compatibility pin are unchanged.

The additions below ship as opt-in source and contracts with synthetic
evidence only: native hook delivery, actual model context, clean-machine
execution, client adoption and Antigravity or all-three native acceptance
remain unproved. Installing or upgrading does not change client settings,
grant policy or running hooks.

Four native requirements remain open and actively worked; they are not
permanent limits:

1. Waking a closed Claude Mailroom.
2. Creating and recovering Antigravity operators.
3. Mailroom-run cross-provider publishing.
4. Proven instruction uptake on a genuine fresh start.

Other fresh-machine and live-operations acceptance gaps also remain open
under the same exception. The deprecated `ops/lane.sh` alias, announced for
removal in 2.1, still ships; its removal is deferred.

- **Portable skill inventory and sync** (K-10, K-14, K-15): add
  `ops/skills-sync.py` and the synthetic
  [manifest template](ops/templates/skills/MANIFEST.tsv) for local-only,
  model-free `check`, `install`, and `inventory` against an explicit TSV
  manifest. Relative paths resolve against the manifest directory with `~`
  expansion and `--provider` filtering; `install` symlinks configured canonical
  skills, preserves byte-identical real copies only into a configured
  outside-catalog `--backup-dir`, leaves divergent folders, files, and foreign
  or broken links untouched, and warns on external bundle version drift without
  copying or upgrading it. Verified against isolated fixture directories only;
  native client catalog acceptance and new native provider support remain out
  of scope.

- **Portable catch-up skill name** (K-14, K-15): rename the bundled
  `return-to-desk` skill to `transmogrify-catch-up` so a host-specific skill
  can retain the former name. Package upgrades remove the nested old copy;
  rerunning the skills-link installer removes only this package's exact
  legacy symlink and leaves unrelated skills intact. See the
  [skill upgrade steps](skills/README.md#upgrading-the-catch-up-skill).

- **Recovery context budgets** (K-10, K-11, K-15): add client-neutral
  `--measure` byte accounting, a 4096-byte UTF-8 current-state preview and
  complete mandatory read-first references. Invalid state emits a repair
  pointer; a cap too small for required instructions emits no context.
  Handoff content remains on demand. Synthetic measurements do not prove
  native hook acceptance or actual model context. Preserve suffixed legacy
  headings and ignore prose marker mentions; unavailable metadata keeps
  read-first references while reporting `metadata-unavailable` with `null`
  unknown bytes, and `HANDOFF.md` stat failures report `null` rather than zero.
  Line-count and long-line preview cuts now report truncation and decoded,
  LF-normalized byte totals, with a pointer to the complete current state.
  A missing safe renderer produces a bounded NOT READY pointer without invoking
  the macOS Python installer shim; non-applicable hooks and profile/cwd
  configuration errors stay silent.

- **Local commit setup scope** (K-01, K-02, K-08, K-16): document one
  authority contract for covered local commits and each supported client's
  local permission/review path. Separate pushes and shared/company PR flow;
  distinguish native reviewer selection from managed policy and verify the
  effective execution context. This route requires no permission or settings
  changes; installer output does not prove automatic adoption by existing
  chats.

- **One reservation per exact native target** (K-28, K-37): canonical
  `ops/mail dispatch` reserves each ring in the existing ledger before any
  adapter effect, keyed by the target's provider and native address across
  lanes, ordinary/urgent notes, fetch epochs and restarts; urgency selects
  steer where supported and a shorter alarm lease, without another slot. Settlement is explicit: the exact
  `ops/mail next --ring N` fetch, a proven not-sent refusal before any write,
  or a committed route transition (released, never consumed). Exact
  cooperative fetch is not a provider-consumed receipt; native queue/UI
  absence remains unproved and unknown sends are never replayed
  ([Mailroom](docs/operations/mailroom.md#canonical-mail-dispatch-and-claude-relay)).
- **Claude relay commissions** (K-28): warm delivery retains the
  native socket path. The cold bridge fallback stages a `bridge-claude`
  commission in the same ledger; the dispatcher publishes it after releasing
  the recipient lock. The bridge claims (`ops/mail relay claim`) before its one native `SendMessage`
  and records one result that frees nothing. No direct unreserved bridge wake.
- **Mailroom lifecycle `version 4`/`version 5`** (K-01, K-08, K-26): operator
  and paired primary switches with Mailroom commissions, a designated creation
  executor whose call ends at `creation-returned`, separate owner continuation
  that checks observed role/model/home, joint `LANES.tsv`+keeper admission
  before primary fetch, dispatch, relay and commissions, and an exact incoming
  task claim before pins and retirement. Four read-only profile seams
  (`x_mail_grant_reader`, `x_mail_primary_gate`, `x_mail_primary_docs`,
  `x_mail_keeper`) grant nothing. Unconfigured grant-reader/primary-gate hooks
  block; documents have a bounded built-in list and keeper defaults beside
  the configured lane table.
  Claude creation stays per-operation user-origin gated; Antigravity primary
  remains unsupported ([lifecycle](docs/operations/mailroom-lifecycle.md)).
- **Native capability request/result** (K-37): `ops/mail capability
  describe|request|result` serializes cross-app requests over file mail.
  Actual artifact or Sites publication is unproved; the publisher full-file-read
  contract applies, with no checksum or summary substitute
  ([native capabilities](docs/operations/native-capabilities.md)).
- **History and effort forwarding:** the opt-in
  [history module](modules/history/README.md) indexes canonical mail as
  evidence, never authority; explicit model/effort choices are forwarded
  without substitution ([execution profiles](docs/EXECUTION-PROFILES.md)).

- **Codex doorbell watcher queued-handoff fence** (K-28, K-37): for the
  doorbell watcher path only, native queue and CLI fallback share a durable
  per-recipient slot and urgent native steer keeps its per-ring no-replay
  guard (canonical `ops/mail` uses the per-target reservation above). Re-arm
  requires exact target input and a later same-turn completion or abort. Stable snapshots and pre-effect lineage
  prevent old input clearing a new attempt. Migration adopts actual active
  queued custody, without inventing holds over settled history or adding a
  reconciliation ledger. Synthetic tests follow the native input contract;
  native version/build compatibility remains unverified.
  Exact-ring interrupted custody and urgent late receipts preserve truthful
  health/transport accounting. Canonical payload/path preflight, independent
  target reconciliation and push-driven watch cleanup cover local refusal
  and restart races without replaying ambiguous sends. Live claims block
  temporarily; only explicit interrupted-owner recovery adopts them durably.
  Refusal returns the claim before releasing its reservation. Native urgent
  unknown markers survive the one-time absence alarm so exact late input
  and same-turn terminal evidence still reconcile before thread health.
  Alarm-marker write failures warn and fail the supervisor pass with custody
  retained.

- **Working-practice documentation refresh** (K-07, K-08, K-09, K-19, K-21,
  K-36): require cross-family independent review at the exact head for
  shipping while labelling same-family evidence as non-clearing and keeping
  model-family choices configurable without claiming managed Gemini support;
  document explicit opt-in standing release authority and the one-off
  Oracle approval delivery convention (non-authoritative delivery, client
  policy decides, relay remains pointers-only); tighten inbox routing to
  decision-only traffic; prefer simple forward repair over speculative
  toggles or rollback-only builds while keeping operator switches, leases
  and project-required recovery; and distinguish transport submission from
  measured recipient delivery.
- **Missing-skill troubleshooting:** the guide routes bundled operations
  skills through the existing index and records the caller and installed
  release needed to resolve an absent prerequisite. It explains when the
  task owner must supply or correct that reference before another install.
- **Consistent mailroom instructions** (K-37): the Claude bridge prompt
  and guide count sends per remaining ordinary ring, followed by one batched
  file-and-rearm command. They no longer impose a fixed two-call limit that
  contradicts the procedure for multiple rings. This is a source prompt
  correction; installed bridge prompts are not changed by this commit.

## 2.0.1

Acceptance exception (2026-11-24): fresh-machine and live-operations checks
remain unproven and are accepted for this release only. The bounded scope
and retained checks are recorded in [ROADMAP](ROADMAP.md#release-gate-and-recorded-exceptions).

- **Evidence and time provenance** (K-10, K-12): current-state reports
  distinguish observations from inferences and name their basis. Plans and
  configuration do not prove use. Absence claims name the searched scope.
  Observation timestamps come from a clock reading already seen or a
  timestamp generated by the writing script, never an estimate or
  prediction. Planned dates and quoted historical times retain their source.
- **Smaller changes, bounded review** (K-09, K-20): reuse existing
  mechanisms and explain new ones before building. Independent review stops
  after a clean round or two rounds; reaching the cap is not clearance.
  Unresolved high-severity findings go to the owner; lower-severity findings
  need an owner and reference. Guides and the review handoff skill follow
  the same rule.
- These are source guidance updates. Upgrading a kit pin does not change
  client approval settings, hooks, schedules or services, and source
  publication does not establish installation or adoption.
- **Installed documentation stands alone:** the optional website-source
  and worked-grants-example links open their canonical public source files.
  They no longer point into website or test trees omitted from the install.
  The fresh-install regression checks those references in both installed
  copies using the shipped link checker.

- **Leak guard and its timeout regression** (K-31, K-25): L03 exempts only
  the candidate inside an explicitly labelled integrity-hash payload with
  the stated algorithm's digest length and canonical base64 padding.
  Hash words elsewhere on a line and unlabelled runs containing `+` or `=`
  no longer hide URL/path identifiers. Unlabelled encoded text with an
  identifier-shaped fragment is checked normally; a reviewed false positive
  can use the existing `leak-ok: L03` marker. The test guard now gives its
  command an owned process tree and stops nested groups on timeout under
  either shell. Timeout fixtures self-expire if cleanup regresses.

### Known issues

- **Integrity context:** a URL or path that has the exact length and
  alphabet of a digest can still be mistaken for an integrity value. The
  scanner does not yet require explicit integrity-field context.
- **Timeout ownership:** the test guard covers the blocking fixture tree
  it starts. Descendants that daemonize into another session or are
  reparented before cleanup can escape it; it is not a general process
  manager.
- **Timeout PID identity:** cleanup assumes parents keep their children
  waitable. Ignoring `SIGCHLD` can let the kernel reap a child despite its
  stopped parent, invalidating that assumption. No signal to an unrelated
  process was reproduced. Keep the guard confined to controlled fixtures.

## 2.0.0

Released 2026-11-20, on the owner's decision under the dated exception in
ROADMAP.md (no pass yet on a machine that has never run either layer).

Transmogrify is now an operating system for a small team of long-running AI
agents on your own always-on Mac, across Claude Code and Codex: the Agent
Operations kit (0.3.1) joins the worker-lane skill (0.6.2) as one project,
one install and one first run. Scope: Claude Code and Codex, macOS first,
Linux best effort for the `sh` layer; Antigravity is on the roadmap.

- **One project for both layers.** The kit is imported with its history
  (`git subtree` under `ops/`, no squash): the rules in `kit/KIT.md` keep
  their IDs, the kit's docs move to `docs/operations/`, its POSIX sh tools
  to `ops/`, its skills beside `SKILL.md` in `skills/`, and its sh and dash
  suite to `test/ops/`, which CI runs as its own job with `shellcheck` and
  `check.sh kit`. The rules file's byte budget is 11100 bytes.
- **One install, pinned.** `./install.sh` (and the start prompt) copies
  `ops/`, `kit/` and `skills/` with the worker tools, from a release tag or
  the pinned release commit; one version for both layers (`package.json`).
- **One first run.** `doctor.js --operations` adds the operations layer's
  read-only host checks as non-blocking owner actions; `setup.js
  --apply-host` applies them on consent; `bootstrap.sh` stays the sh entry
  point and now also offers to write the grants (below).
- **Approvals that follow an operator** (`ops/grants.sh`, new). One
  client-neutral grants file in the Oracle home, rendered into Claude
  Code's `autoMode.allow` (tagged entries only, every other byte kept) and a
  managed `[auto_review]` block in each home's own `.codex/config.toml`
  (the Oracle home's too, for grants marked for Codex), read back through
  `codex app-server` and rolled back on failure; a three-state check
  (rendered, resolved, accepted) run nightly, by the first run and by
  `switch.sh`, which refuses a switch until the target side matches. The
  first run writes client settings only after a consent step: a yes at the
  terminal, or an explicit `--yes`. Never run against a real client config
  yet.
- **Every first-run step is guided and checked.** `bootstrap.sh` writes the
  Codex recovery hook (`~/.codex/hooks.json`) on consent, prints the exact
  steps to trust it in the interactive Codex CLI (the desktop app's
  composer has no `/hooks`), waits, asks Codex itself (`codex app-server`
  `hooks/list`: enabled and trusted at the hook's current hash, from
  `hooks.json` or `config.toml`), and confirms with one isolated read-only
  `codex exec` run (plugins, apps and tool servers off, failing closed)
  that the digest arrives; the pass is bound to the hook's hash. The Claude
  hook is checked by parsing the settings JSON (`hooks.SessionStart`), with
  the exact JSON printed when missing. Generated commands are shell-quoted. The Codex CLI is found from the
  profile's new `codex_cli`, `PATH` or a desktop app bundle, and used only
  if it answers `--version`. Sign-in is read from `claude auth status` and
  `codex login status`; the app restart after the App Nap write from each
  app's process start time (install.sh now records when it wrote App Nap);
  Codex pins from the app's own pinned list (an undocumented state file,
  read only). Marks remain only where a check cannot run, and for the
  Claude sidebar, which nothing on disk shows.
- **The profile's `path` finds the CLIs.** It replaces `PATH` for every kit
  script, and the example profiles left out `~/.local/bin`, where Claude
  Code's native installer puts `claude`, so the checklist said "no Claude
  CLI answered" and kit jobs could not start it. `bootstrap.sh` step 2 now
  appends the folders of `claude` and `codex` (and `~/.local/bin` when
  `claude` is there but not on `PATH`) to the profile's `path` when missing.
  Found in the live first run.
- **Locks that hold on every host.** Directory locks (the lease lock and
  guard, the `mkdir` fallback of `ao_lock`, forwarding marks) are claimed
  with an exclusive file inside the new directory, since uutils coreutils'
  `mkdir` (Ubuntu 26.04's default) can report success after losing a race;
  the descriptor of a kernel lock is closed inside each background subshell,
  since dash keeps a saved copy of a redirected descriptor open there; and
  the portable timeout watchdog (hosts without `timeout`) no longer holds
  the lock. Found by the first CI runs on hosted runners.
- **Leak guard** (`ops/check.sh leaks`). Nothing owner- or
  company-specific reaches the public tree: generic rules (home folders,
  e-mail addresses other than the project contact, Slack ids, API-key
  shapes, Keychain item names) over every tracked file and every staged
  copy, plus an optional private denylist (`TRANSMOGRIFY_LEAK_DENYLIST` or
  the profile's `leak_denylist`) that must live outside the repository and
  is never quoted: output is `file:line: RULE` only, with one stderr line of
  denylist counts; `--require-denylist` fails without one. It runs in CI
  (generic rules), in the pre-commit hook `install.sh precommit` installs
  (`--denylist FILE --require-denylist` for a maintainer's checkout), and
  first in the release checklist.
- **K-30: agents act as the authorized user.** Commits, pull requests,
  comments and messages made on the human's authority carry no agent or
  model tag, trailer or signature unless the profile sets
  `attribution=disclose`. Worker lanes now follow it: the exchange preamble
  tells a child to add no attribution, and `harvest --commit` adds no
  `Co-Authored-By` trailer, unless `attribution=disclose` (or
  `TRANSMOGRIFY_ATTRIBUTION=disclose`) is set. Claude children launch with
  Claude Code's own `attribution` and `includeCoAuthoredBy` switches off,
  and the first run sets the same in the Claude settings file on consent
  (checklist row `attribution`). Finish any pending `harvest --commit`
  before changing the setting: a resumed harvest recomputes its commit
  message and refuses a mismatch.
- **Worker completions through the mailroom**, behind
  `TRANSMOGRIFY_COMPLETION_ROUTE=mailroom`: a child's wake becomes a note in
  its parent's inbox. The default is unchanged until a live proof.
- **`lane.sh` is now `switch.sh`.** Moving an operator between apps is a
  switch; "lane" means only a worker lane. `ops/lane.sh` stays for 2.0.x as
  a deprecated alias (same arguments, one warning) and is removed in 2.1.
  The switch's inbox notes are named `switch-out`, `switch-in` and
  `switched`.
- **K-11: done is end to end.** Done means the whole user-visible behavior
  works in a staging or real environment, shown by a walk with screenshots;
  every build is scoped by the user surfaces it touches. The operator home
  template gains a build checklist and the delegation packet's acceptance
  criteria start and end with those two steps.
- **The operations layer speaks as Transmogrify:** new homes cite the
  "Transmogrify operations kit"; `status.sh --drift` still reads homes that
  cite the "Agent Operations kit".
- **No Apple Events on read paths.** The doctor finds the ChatGPT desktop
  app from its standard locations and then Spotlight (`mdfind`), never
  through `osascript`; the consented relaunch quit is the only Apple Events
  call left, and a test keeps it that way.
- **Byte-exact renders and safer host apply** (review fixes): the grants
  renderers keep every byte outside what they manage (formatting, escapes,
  CRLF line endings); host backups of the two bridges' duty files no longer
  share a name; routine commits take only their own paths and leave other
  staged work alone.
- A new README, one skill index (`skills/README.md`), and a guide for a
  second person adopting on their own machine
  (`docs/operations/adopting.md`).
- **The website, rebuilt for 2.0** from `site/site-content.md`, hero kept:
  what it is (the Oracle, operators, workers, approvals, mail, nothing
  hosted), your first hour, one system diagram with a plain-text
  alternative, the support matrix, and a new set of six document cards.
  `/start` now runs the doctor with `--operations` and offers the
  operations layer's guided first run (`bootstrap.sh`, at a terminal).
  The landing page's size budget was rebased for the new sections.

### Migrating from Agent Operations 0.3.x (kit users)

- **Paths.** Scripts moved from `scripts/` to `ops/` (same names and
  layout inside), templates, profiles, adapters and examples to `ops/`,
  docs to `docs/operations/`, rules stay in `kit/KIT.md`. Update any hook,
  timer or note that names a kit path; `install.sh host --apply` re-renders
  both launchd units and the bridge duty files with the new paths.
- **Unchanged:** profile keys, the profile path
  (`~/.config/agent-operations/profile`), the state directory
  (`~/.local/state/agent-operations`), launchd labels
  (`local.agent-operations.*`), registry and home formats, rule IDs.
- **`lane.sh` → `switch.sh`: required step.** Same subcommands and exit
  codes. Every existing home's `AGENTS.md` starts its recovery with a
  parked-side guard that runs `<kit>/scripts/lane.sh side KEY`; that path
  does not exist in a 2.0 install, so change the line to
  `sh <install>/ops/switch.sh side KEY` (as in
  `ops/templates/home/AGENTS.md`) when you switch installs. `status.sh
  --drift` flags every home that still runs `lane.sh side`, with the exact
  line; `install.sh sync` adds only missing files and never rewrites it.
  `ops/lane.sh` remains as a deprecated alias through 2.0.x for scripts and
  habits, not for that guard.
- **Grants.** `MANDATE.md` grants keep working; to have them follow an
  operator across apps, write `operators/GRANTS.md` from the template and
  run `bootstrap.sh` (or `grants.sh render-claude` and `render-codex --all`).
- **`bootstrap.sh status`** no longer sends the first-run test note; only
  `bootstrap.sh` itself does.
- **Install.** Replace the pinned kit checkout with a Transmogrify release
  tag (or the start prompt). Each home's `AGENTS.md` names the kit folder
  and version it was created from; update that line (and `KIT.local.md`'s
  pin) to the new location by hand; `status.sh --drift` flags a version
  that differs.

### Migrating from Transmogrify 0.6.x (worker-lane users)

- **Commands unchanged.** `scripts/lane.js` and every other Node tool keep
  their commands, options, exit codes, output contract and records; the
  skill installs to the same folders.
- **One behaviour change: no attribution by default.** Children are told to
  add no `Co-Authored-By` trailer, and `harvest --commit` no longer adds
  one. To keep the 0.6 behaviour, set `attribution=disclose` in the
  operations profile (`~/.config/agent-operations/profile`) or export
  `TRANSMOGRIFY_ATTRIBUTION=disclose`.
- The install now also carries `ops/`, `kit/` and `skills/`. They do
  nothing until you run `bootstrap.sh`.
- The doctor adds host checks only with `--operations`; without it, its
  output is unchanged.
- The package version now allows a release-candidate suffix
  (`2.0.0-rc.1`); provider `clientInfo` reports it as is.
- The project moves to a new repository, `The-Brooklyn-App-Company/transmogrify`; the old
  one is archived with a pointer. Re-clone from the new one; tags restart
  there at `v2.0.0`.

## 0.6.2

- Make the website part of the release: the site package version tracks the
  root version, the Docs section keeps six reviewed cards, the changelog
  heading discipline is tested, the README must link every public document,
  and CONTRIBUTING carries the ordered release checklist.
- Rewrite the landing page in plain language: a new headline, a shorter "what
  it is" and "how it works", no install walkthrough (the start prompt is the
  only call to action), six document cards, a changelog link and a shorter
  project list in the footer, and a regenerated social card.
- Protect `main` with a repository ruleset (no deletion, no force pushes, the
  six CI checks required on the exact commit) and remove the merged wave
  branches; `main` is the only long-lived branch.
- Rework the landing page from owner feedback: a plain hero subhead, a feature
  grid in place of the does/does-not ledger, "How it works" split into Claude
  and ChatGPT blocks with a diagram each, a balanced set of six document cards,
  a shorter footer with a verified-date pill, and a tagline shared with the
  social card. The site no longer parses the README support matrix, so the
  README is no longer a site build input.
- Shorten the README to a front door (support, requirements, install, the
  runtime and the app, a quick start, tools, and the document index), fold the
  onboarding document's historical sections into one short history, compress
  the roadmap's superseded 0.6.0 plan, and drop unused site styles and budget
  headroom that no longer reflected the page.
- Record Codex Desktop `26.903.61454` (`8378`) as broken on the relay path: it
  streams lanes live but, like `26.901.51231`, rejects its own app-tools
  placeholder when resuming a thread. The verification procedure now requires
  the owner to open an existing thread through the relay before a build is
  recorded.
- Make the parent's wake read like a note: the child's display name, what
  happened in plain words, a bounded excerpt of the child's last message, the
  lane id with its next step, and one `ack` command. Events carry the child's
  display name and the excerpt (`data.excerpt`), `status` returns it as
  `lastMessage`, and Claude follow-ups are sent under the name `Transmogrify`.
- Trim the provenance block to a plain `Transmogrify` frame around the From,
  Task, To, Intent, and Dispatch rows.
- Harvest a clone whose child changed nothing without demanding a commit SHA;
  a child that left uncommitted changes must commit them or be harvested with
  `--commit`.
- Stop suggesting `unpersist` for an attached but unverified app build when
  nothing is persisted; the next step there is verification.
- Move the private Claude archive pin to Claude Desktop `1.49585.0` after
  re-measuring the bundle and archiving a live probe lane through it.
- Make the doctor tests independent of the maintainer's machine: the bundled
  Codex app tool and the host platform are injected, so the CI and site deploy
  gates pass on GitHub runners without the apps installed. Both gates had been
  red since 0.6.0, which kept the site at 0.5.0.

## 0.6.1

- Gate Desktop attachment on exact-build relay attachment and thread-resume
  verification. Record app build 8109 as broken, pause persisted streaming on
  app updates, restore the saved login setting, and keep protocol lanes ready
  with limitations. Add resume-error rescue guidance and exact-build owner
  verification. Released on a recorded owner exception for the acceptance pass
  on a machine that has never seen Transmogrify (see ROADMAP).
- Move the private Claude archive pin to Claude Desktop `1.46388.4` after
  re-measuring the bundle and archiving a live probe lane through it; the
  `1.40609.1` pin is no longer accepted.

- The completion wake says a child "finished its turn" rather than "completed its
  task", because an interrupted turn also completes; task success is never
  inferred from a wake.
- The Remote Control failure advice no longer points at a session by its title
  or at `claude rm` before guarded cleanup; retirement removes the exact recorded
  session.
- Align lifecycle references, troubleshooting, and site copy with clone harvest,
  measured attachment, durable acknowledgements, and setup behavior; add public
  documentation regression assertions.

- Create managed seats as clones so children can commit on their assigned
  branch and hand back the commit SHA for operator harvest.
- Give every managed Codex clone turn, including recovery, write access to its
  own Git directory without widening linked-worktree or external-seat access.
- Keep `harvest --commit` available when a child cannot commit, and report
  whether the child supplied a valid full commit SHA.
- Add GPT-6 Astra to `deep` and `max-quality` guidance, with a receipted GPT-5.6
  Sol fallback on older catalogs and catalog-gated Ultra effort guidance.
- Guide setup from measured doctor results, preserving provider limitations and
  executing only the first authorized action in a non-interactive invocation.
- Classify a missing Claude executable as an installation need and an executable
  permission failure as a separate setup problem.
- Identify desktop hosts by verified bundle identifiers at relocated, system,
  and per-user app paths.
- Check Git, Node.js, npm, and a committed repository before the published start
  handoff creates any preparation directory.
- Present child messages in provenance, exchange contract, then packet order.
- Align public documentation and examples with measured compatibility, doctor
  probes, daemon and relay startup, persistence, and child commits.
- Record the missing fresh-machine acceptance pass for 0.6.0 and retain that
  release gate for 0.6.1.
- Verify clone metadata, alternates, and handback SHAs before fetching commits;
  refuse non-fast-forward updates and deletion of unfetched work.
- Disable repository hooks, fsmonitor, SSH helpers, and recursive submodule
  fetching during operator Git operations.
- Require exact Codex compatibility evidence before mutations and expire failed
  measurements; turns-list support requires a successful owned read.
- Select runtime endpoints consistently, bind wakes to their discovery receipt,
  and subscribe to each outstanding child's runtime.
- Read watcher records safely and signal only an affirmatively matched process.
- Stop only a relay launched by this installation whose process birth still
  matches its receipt; adopted relays remain untouched.
- Make Desktop persistence a receipt-backed transaction that preserves foreign
  login settings, rolls back partial writes, and refuses unowned removal.
- Move installer backups into retention trash only with valid owner-only
  receipts, and refuse symlinked trash paths.
- Require matching creation receipts for seat provisions before cleanup;
  replaced entries, extra output, and legacy name-only records block removal.
- Require an affirmative quiescent provider observation before harvest.
- Fsync durable handbacks before journaling them as copied and preserve an
  immutable content-addressed copy for each distinct handback.
- Enforce journal transition graphs, immutable terminal receipts, and revision
  checks.
- Read private state through bounded owner-only descriptors.
- Publish lifecycle command events before journal completion and repair missing
  events after crashes; verified parent context suppresses only redundant wakes
  and acknowledgement remains explicit.
- Describe newer Claude CLI measurement as vendor observations and option
  checks; the local acknowledgment fixture does not prove live delivery.
- Test the example handback with the real parser and forbid child push or branch
  changes in the example packet.
- Add a byte and word budget for the operator skill.
- Check output schema keys within their operation sections, including nested
  keys and explicit shared contracts.
- Trigger both site workflows for the start generator's imported setup source
  and test every root build input against every path filter.

## 0.6.0

- A Claude lane spawned by a measured CLI persists the same exact runtime
  tuple as before: preflight's build-measurement receipt is diagnostic output
  for the doctor and is stripped before any registry write or identity
  comparison. Found in the release smoke, where every Claude spawn had failed
  registry validation on the new field.
- Guided setup selects the Codex runtime with the same precedence as every
  other command (`TRANSMOGRIFY_URL`, the live relay record, then the legacy
  port), and the attachment LaunchAgent names a stable Node alias when one
  resolves to the running executable, so a Node upgrade does not break login
  persistence.
- A lane's own completed retirement or stop no longer wakes the parent when
  the watcher records the terminal event late: `child.retired` after a
  completed `retire`, and `child.stopped` after a completed `stop`, are
  acknowledged at observation whatever their age, because neither can happen
  without the parent's command (measured 2026-09-04: three retirements woke
  the parent once each, four minutes after the fact).
- Add a sandbox-true lane exchange: every child receives a worktree-local
  packet and handback contract, managed seats share the project's existing
  `node_modules` by symlink, and the operator-side journaled `harvest` command
  validates and preserves the handback, optionally commits the reviewed diff,
  removes recorded provisions, and prints the exact retirement command.
- Prefer Codex's installer-managed app-server daemon and reach its Unix control
  socket directly from Transmogrify or through an owned loopback TCP relay for
  Desktop. `runtime-up.sh` now returns the relay URL, socket, and daemon version
  as JSON, and explicitly reports its legacy standalone fallback. Runtime URL
  selection reads the live relay record before falling back to port 8843.
- Make Desktop attachment use that same runtime precedence in both `check` and
  the doctor, receipt the relay's daemon socket, and ensure a missing relay via
  `runtime-up` before launching Desktop. Add reversible, owner-authorized
  `persist`/`unpersist` commands for the login environment and per-user
  LaunchAgent so Dock launches stay on the shared daemon across app updates.
- Claude Code CLI compatibility now has a measured minimum of 2.1.258 with no
  maximum: newer builds are probed once and cached by executable digest, failed
  probes are named, and setup advice never proposes a downgrade. The doctor
  also caches required Codex app-server method probes by runtime version and
  inventories the PATH, Desktop-bundled, and explicitly selected Codex CLIs.
- Detect whether setup is running in a desktop app, terminal, IDE, or plain
  shell from environment markers and shared process ancestry, and let
  `doctor --explain` describe one ordered setup plan for both lane hosts in
  plain language without changing the doctor's existing owner actions.
- Add consent-gated guided setup for both hosts, with measured doctor reruns,
  protected hosting CLIs, owned-runtime checks, Desktop attach persistence,
  vendor-documented installers, and machine-wide install readiness guidance.
- Make the one-line start handoff install both host skills, run the explaining
  doctor, and guide only the first consented setup step at a time. Terminal,
  IDE, and unsupported-machine narration now comes from the same context
  sentences as the doctor's plan.
- The Codex runtime is accepted by version, 0.151.0 or newer, whatever
  product name it reports: the managed daemon names itself after the
  originator of its first client. The client's handshake no longer offers
  per-message deflate, which the daemon refuses.

## 0.5.0

- Wake economy ([docs/NOTIFICATIONS.md](docs/NOTIFICATIONS.md#cost-model)):
  the watcher delivers one wake per observation round naming every event
  of that round, retries a refused wake at most three times, and never
  resends one that may have landed; an observation that only confirms the
  parent's own completed retire, stop, or interrupt is recorded already
  acknowledged. `ack --through <sequence>` acknowledges every pending
  event up to the highest sequence a wake or wait named.
- Cheaper polling: a working child is read every three seconds, an idle
  child every thirty, and a parent's own spawn, steer, recover, interrupt,
  stop, and retire nudge the watcher to read that child at once; settled
  children are skipped; the watcher exits fifteen minutes after the last
  child settled. A Codex wake now reads the newest turn (the oldest was
  being consulted) before choosing between steer and start.
- Cheaper reads: a long-running observer (the watcher, one `wait`) measures
  the Claude runtime once per CLI file and reads the census once per round
  (`lib/observer-cache.js`), shares one loopback connection per round for
  Codex reads, and subscribes to the app-server's notifications so an
  outstanding Codex child is read the moment the runtime reports a change.
- Claude children spawned for a parent carry session hooks (one private
  settings file per lane, passed with `--settings`) that nudge the parent's
  watcher when a turn ends, the session ends, or a notification is raised,
  so a child is read the moment it finishes instead of being polled;
  `TRANSMOGRIFY_CHILD_HOOKS=off` disables it. Verified live on the pinned
  CLI.
- Both adapters are split along their lifecycle: `lib/codex-runtime.js`,
  `lib/codex-retire.js`, and `lib/codex-recover.js` beside
  `lib/codex-adapter.js`; `lib/claude-runtime.js`, `lib/claude-spawn.js`,
  `lib/claude-retire.js`, and `lib/claude-recover.js` beside
  `lib/claude-adapter.js`. Pure moves; the adapters' public surfaces are
  unchanged. The largest lifecycle functions (Codex spawn, resume, retire,
  and recovery; Claude spawn, retire, and reconciliation; the lane CLI
  entry) are each decomposed into named phases that share one context, with
  behavior, journal phases, and error shapes unchanged.

## 0.3.1

- Turnkey child notifications ([docs/NOTIFICATIONS.md](docs/NOTIFICATIONS.md)).
  `parent-init` discovers and records how the running session can be woken
  (a Claude Code session's own Remote Control bridge, or a Codex thread from
  `CODEX_THREAD_ID` verified on the runtime by the command it is running).
  `spawn` starts a per-parent watcher (`scripts/watch.js`) that observes every
  child every few seconds and delivers a short fixed message into the
  parent's session when a child completes, needs attention, or ends; the
  message names the lane, the event kind, and the two commands to run, and
  never carries child output. Events read back carry `kind` (`progress`,
  `complete`, `attention`, `terminal`) and `terminal`; both providers report
  a finished assignment as `child.turn-completed`.
- `wait` observes every outstanding child on every call and returns old and
  new unacknowledged events together, so an old event can never hide a new
  completion; it takes `--until any|complete|terminal` and blocks up to
  thirty minutes for background use. `children --observe` refreshes every
  child's live phase and reports the watcher and wake channel.
- Claude `steer` retries transcript verification for up to 20 s within the
  command deadline before reporting `DELIVERY_UNCERTAIN`.
- Codex reconciliation settles a spawn whose input never appeared
  (`spawnInputAbsent`) after a bounded grace period and settles a steer
  left unknown from its `clientUserMessageId` receipt (`steerInputReceipt`,
  `steerInputAbsent`); steers now carry that id.
- One reconcile result shape for both adapters: `results[]` entries carry
  `state`, `phase`, `providerPhase`, `outcome`, `delivery`, `repaired`,
  and `pendingOperation`, `receipt.providerConnection` says whether the
  provider was consulted, and `ok` is computed from the same keys on both
  sides; a forked Claude copy that had to be stopped is no longer reported
  as ok. Exit code 2 is reserved for safe deferrals (cleanup retryable,
  retirement pending, different runtime), 3 for everything else.
- A Codex runtime endpoint change is a repairable transition: `recover`
  moves a lane bound on another endpoint to the connected one when the
  runtime identifies itself as the same Codex home on the same platform and
  the lane's thread is readable at its reserved seat (`runtimeRebound`,
  `repaired: ['runtimeEndpoint']`); any other runtime, or an unreadable
  thread, is still reported as `differentRuntime` and nothing is written.
- Every Claude adapter deadline reads the injected clock; the timing tests
  advance a fake clock instead of waiting.
- A spawn that fails before reserving a lane settles its parent dispatch as
  `failed` with one terminal `child.failed` event (reason
  `spawn-not-registered`) instead of leaving a child the parent is asked
  to attend forever; a dispatch abandoned by a crashed spawn is settled the
  same way five minutes after creation.
- Claude `steer` and the watcher's wake accept the CLI's follow-up
  acknowledgement as printed by 2.1.258 (the bridge in either prefix form
  and a query string on the URL); a steer that landed within a second was
  previously reported `DELIVERY_UNCERTAIN`.
- Claude `stop` no longer fails after the worker exit when the parent's
  watcher observed and recorded the same exit first.
- Claude reconciliation reports a retired lane with nothing pending as
  `alreadyRetired` before comparing runtimes.
- `scripts/maintain.js`: a bounded maintenance runner (doctor plus each
  available provider's exact-owned reconcile, aggregate counts only) and a
  recoverable `--retention` pass over aged, worktree-released journals and
  superseded installer backups.
- Observation and provider lookup live in `lib/observe.js` and
  `lib/providers.js`; wake discovery and delivery in `lib/wake.js`.
- Retired the test-only `reserveLane`/`bindClaudeProviderIdentity`/
  `bindLaneProviderBridge` state primitives, superseded by the atomic
  `reserveSpawn`/`bindClaudeSpawnObservation` path, and the dead
  `waitForTranscriptDelivery` transcript-polling helper in
  `lib/claude-surface.js` (steer now polls `verifyDeliveryTranscript`).

## 0.3.0

- Output contract. Success output is now an allowlist per operation
  (`scripts/lib/output-schema.js`, printed by `lane.js schema`, documented in
  `docs/OUTPUT.md`): a key that is not declared public never prints, where
  0.2 dropped a denylist of private keys. Golden tests pin every shape. Any
  consumer that read undeclared keys must move to the declared ones.
- `status` reports one `phase` vocabulary for both providers (`executing`,
  `waiting`, `idle`, `stopped`, `failed`, `retired`, `unknown`) and keeps the
  provider's own word in `providerPhase`; parent events and observations keep
  the 0.2 vocabulary. Codex `interrupted` and `notLoaded` read as `idle`.
- SKILL.md is rewritten around the happy path: a numbered eight-step
  overview, a doctor decision table, per-host attach rules, one phase table,
  the listen loop, recovery, harvest and retire, and a "when it fails" table,
  with the mechanism prose living in the docs it links. `parent-init` accepts
  only the enumerated host applications (`codex-desktop`, `codex-cli`,
  `codex-web`, `claude-code`, `claude-desktop`, `claude-web`).
- Cleanup. One sleep helper (`scripts/lib/async.js`) and one owner-only JSON
  reader (`record-guards.readOwnedJson`) replace per-module copies; the
  unused `named` and `logicallyRetired` lane states are gone; the Claude
  adapter reads its dispatch windows and absence grace through
  `options.clock` so tests can move time; the installer's swap rollback is
  covered by a test; the troubleshooting index gains ownership/identity and
  uncertain-steer sections.

## 0.2.8

- One adapter seam. Each provider adapter publishes a descriptor (its
  operations, the provider flags it accepts, whether recovery takes input)
  and `lane.js` dispatches from it; no operation branches on a provider by
  name any more. Shared invariants live in `scripts/lib/adapter-kit.js`:
  the coded `AdapterError`, the managed worktrees root, the execution
  request, the profile-failure projection, and one lane result envelope
  (Codex results now carry `providerId`, Claude results `operationId`).
- The unstarted-spawn crash repair is one function in the state store that
  both adapters call; the Claude identity schema moves to
  `scripts/lib/claude-identity.js` behind backend-keyed dispatch; loopback
  listener inspection moves to `scripts/lib/listeners.js` so the Desktop
  attach tool no longer imports the runtime launcher; the Codex client is
  injectable through `options.clientFactory`. `test/adapter-contract.test.js`
  pins the contract a third adapter must satisfy.
- Codex recovery repairs an unbound reservation locally before comparing
  runtime endpoints, closes a resume journal that never reached `turn/start`
  (`resumeDispatching`, `resumeAcknowledged`, `unknownResume`) as input
  not delivered instead of probing for a turn that cannot exist, and accepts
  `--finish-retirements` for symmetry with Claude.

## 0.2.7

- Enumerate the states each operation journal type may hold and refuse any
  other write before it reaches disk. A Claude retirement's nested stop and
  the observation-bound `providerObserved` spawn phase are part of the table,
  and a test checks every state literal handed to a journal writer against it.
- Stamp operation records with `schemaVersion` (absent reads as 1), migrate
  the registry on read when an upgrade path exists, and refuse a state
  directory written by a newer Transmogrify with an upgrade instruction.
- Add `lane.js abandon --lane <id> --reason <text>`: closes a stranded
  spawn, steer, stop, recover, resume, or interrupt journal as failed with the
  owner's reason and `providerOutcome: unknown`. It never abandons a
  retirement (`ABANDON_REFUSED`) and never implies a provider outcome.
- One command surface. `scripts/transmogrify.js <doctor|attach|runtime|probe|lane|rpc|listen>`
  forwards to each tool and shares its exit status; every tool now uses the
  same exit table (0 confirmed, 2 usage or safe refusal, 3 failure or
  uncertain outcome, 1 internal) and the fixed public messages in
  `scripts/lib/public-error.js`, with a test that every thrown code has one.
  `rpc.js` usage errors exit 2 instead of 3 and RPC errors exit 3 instead of
  1; `runtime-probe.js` and `runtime-launch.js` failures exit 3 instead of 1;
  `desktop-attach.js ensure` exits 2 for a refusal before acting and 3 after;
  `lane-status-listen.js` exits 2 for an ownership refusal before subscribing.
- `--timeout-ms` is the one timeout flag: `doctor.js`, `rpc.js`, and
  `runtime-probe.js` rename `--timeout`, and provider-touching `lane.js`
  operations accept it to bound each request.
- Remove `scripts/steer.js`; `lane.js steer|recover|interrupt` has covered
  it since 0.1. `PENDING_OPERATION` replaces the duplicate `OPERATION_PENDING`
  code.

## 0.2.6

- Fix a `wait` failure path introduced in 0.2.4: a child whose observation
  failed made the command throw instead of returning `OBSERVATION_FAILED`
  with the failing children named.
- Mark each doctor owner action `blocking` or advisory. A Codex Desktop that
  is not attached no longer makes `setup.ready` false, since Codex lanes stay
  available protocol-only; a logged-out Claude CLI or a missing runtime does.
- Keep `FORKED_COPY` as the public code when a Claude recovery forks, pass the
  census deadline through the absent-job settlement, make the ownership lock
  loop sleep instead of spinning when its holder is not yet observable, and
  reject an empty or repeated `--url` in `runtime-up.sh`.
- Document the per-provider status phases, correct the examples that branched
  on the Codex vocabulary for Claude lanes, link the troubleshooting index and
  the phase table from SKILL.md, show `--worktrees` in the spawn example, and
  add a test that the skill's published pins equal the enforced constants.

## 0.2.5

- Render a provenance block for a model that has no effort selector. Since
  0.2.1 every Claude `fast-loop` dispatch, which resolves to Haiku with a null
  effort, was refused with "profile effort must be a string" before any
  provider mutation. Found by the Codex-host acceptance run.

## 0.2.4

- Contain a forked Claude recovery: on the pinned CLI a background resume of
  a stopped job starts a new session, so `recover` now stops the copy its own
  command created, closes the journal as `forkedCopyStopped`, and leaves the
  lane stopped for retirement or replacement; a recovery whose window passes
  with no running session settles as `recoveryNotAchieved` on reconcile.
- Name each child whose observation failed inside a `wait` error.
- Record the resume behaviour honestly in the Claude integration document,
  the troubleshooting guide, and the roadmap.

## 0.2.3

- Wait for a Claude session's first receipts: spawn retries the transcript
  receipt and the Remote Control bridge inside a 30 s window instead of
  declaring the spawn uncertain on the first read, and the public refusal
  now carries `causeCode`, `causeMessage`, and `ownerAction`.
- Match a Claude delivery receipt anywhere in the record: the CLI wraps a
  peer follow-up as "Another Claude session sent a message: …" with guidance
  appended after the marker, which made every delivered steer report as
  unknown.
- Reword the provenance block (version 3) to say the task comes from the
  user's own session and that the child works within its normal permissions,
  after an acceptance probe read the anonymous dispatch banner as a takeover
  attempt and declined.

## 0.2.2

- Name the failing check when a Claude spawn cannot be verified: the refusal
  and the journal carry `causeCode` and `causeMessage`, a session that never
  registered Remote Control reports `REMOTE_CONTROL_UNAVAILABLE` with the
  owner action, and `reconcile` repeats that guidance.
- Settle a dispatched Claude spawn whose job has vanished: after a grace period
  and repeated absence, `reconcile` closes the journal as `spawnJobAbsent`,
  the parent receives `child.failed`, and `retire` frees the managed seat
  without any provider mutation.
- Let the doctor say what setup the owner still has to do: `setup.ownerActions`
  names the exact command for a logged-out or unpinned Claude CLI, a missing
  Codex runtime, or an unattached Codex Desktop, and SKILL.md and `/start`
  make the operator ask before spawning.
- Editorial pass over SKILL.md, README, and every document under `docs/`:
  shorter, current, without historical narrative; module and function
  comments across `scripts/`.

## 0.2.1

- Restore the Codex Desktop attachment path as a measured receipt. The new
  `desktop-attach.js` reads whether the app holds a live loopback connection
  to the selected runtime, launches it attached when it is not running, and
  relaunches a running unattached app only with explicit or standing owner
  authorization, never from a session hosted by the app itself, and never by
  touching the runtime.
- Let the doctor report `nativeVisibility.verified:true` from that receipt and
  let Codex spawn record `desktopAttached` lanes without
  `--allow-protocol-only`; the flag now only labels a deliberately unattached
  lane, and every refusal names the Desktop state that was observed.
- Redesign the first-message provenance block (version 2): a box-drawing
  frame, readable host and target labels, and printable-ASCII values that
  cannot forge a frame line.
- Document the attach mechanism, its tested Desktop builds, the shared-runtime
  reuse rule, and the Codex-host guidance that were dropped while preparing
  0.1.0.

## 0.2.0

- Require `--allow-protocol-only` for every Codex spawn and record those lanes
  protocol-only until a machine-verifiable native-visibility receipt exists.
- Add `retire --accept-manual-seat-removal` for both providers so an
  owner-removed blocked seat can close its retirement journal exactly once.
- Let exact retirement close a Codex spawn journal whose first turn never
  receipted, after proving no turn is active and without replaying input.
- Observe every outstanding child on each parent wait, raise one attention
  event for an unresolved spawn or an unavailable child repository, and report
  a verified spawn honestly when its parent event cannot be recorded.
- Keep provider catalog identifiers intact in `capabilities`, `children`, and
  `wait` output while still redacting provider control handles.
- Reclaim ownership locks whose holder no longer exists, code lock timeouts as
  safe refusals, and ignore Finder metadata in private state directories.
- Add provider-neutral execution intents with explicit model, effort, and
  Standard/Fast controls, immutable requested/resolved/observed receipts, and
  recovery-safe provider compilation.
- Prefix every managed task with `::: ` and every first message with a safe,
  versioned parent/dispatch provenance block.
- Add durable parent contexts, child dispatch lineage, restart-safe status
  events, explicit acknowledgement, and at-least-once redelivery until handled.
- Harden lifecycle reconciliation, exact CLI identity, bounded state scans,
  repository isolation, and provider retirement/cleanup notifications.
- Canonicalize every new Codex and Claude Code lane title to `::: <summary>`.
- Keep legacy terminal Claude receipts readable while active identity checks
  continue to require the current runtime shape.
- Complete exact Claude retirement after an owner-reviewed blocked worktree is
  removed, without replaying provider archival.

## 0.1.0 — initial public release

Transmogrify provides one operator skill for exact-owned Codex and Claude Code
lanes: native app visibility, provider-specific lifecycle control, isolated Git
worktrees, durable mutation receipts, restart-safe recovery, verified archive,
guarded cleanup, startup diagnostics, and protocol documentation.

## Agent Operations kit history (merged in 2.0.0)

The operating kit was a separate project, Agent Operations, until 2.0.0.
Its entries are keyed by rule ID ([kit/KIT.md](kit/KIT.md)); rule IDs
started with its 0.2.0, and its 0.1.x guidance had none. Paths below are
the kit's own at the time (`scripts/` is now `ops/`, `docs/` is now
`docs/operations/`).


### Agent Operations 0.3.1 (2026-11-19)

- **K-01, K-10, K-23, K-27, K-37:** experimental [mailroom](docs/operations/mailroom.md).
  One rule: the relay routes, the in-app bridges deliver, and a model-free
  supervisor keeps both bridges armed. Same-app messages go direct with the
  app's own tool; cross-app and script notes become pointer-only rings
  (`steer` or `queue`). **Degradation ladders per side:** tier 1 model-free
  (Claude: opt-in `bridge_claude_t1=socket`, the bridge's watcher writes to
  a warm session's socket and confirms the session's own receipt; Codex: the
  bridge-owned watcher sends natively, steers at once and queues on the
  target's turn-complete event read from its rollout file, with no status
  polling), tier 2 a bridge model turn (cold targets, misses, re-arm),
  tier 3 headless or CLI queue, tier 4 an alarm and then a push to the owner
  (`hooks/push` or the chat adapter) when the Oracle has not received it in
  15 minutes. **Telemetry:** one delivered-log row format for both sides
  (tier, mode, status, latency in ms, the step that missed);
  `mailroom.sh metrics` reports the share per tier with p50/p90. **Version
  fingerprint and canary** per side, and a once-per-cause degradation alarm
  (side, step, fingerprint), cleared by the next first-tier delivery; the
  hourly probes are retired. **Supervisor recovery:** desktop-app restart
  (relaunch, deep-link warm-up of the bridge through `wake_link` or
  `hooks/wake`, then back to the Oracle's session, plus a headless re-arm),
  Codex app restart (one re-arm per app process), reboot (open in the
  background at login), and **Codex thread recovery**: a thread that keeps
  timing out while others deliver is marked unresponsive and its recovery
  routine opens (a queued, then a native no-op turn; else a new thread in
  the operator's home with the model set at creation, the old one archived,
  the registry updated, the lane switch re-run). **Unknown sends are
  reconciled** against the target's own record five minutes later: a late
  receipt is settled, a confirmed absence is escalated once to tier 3, an
  unreadable record alarms (`resolve` rows, counted apart in `metrics`).
  Both bridges are titled "Mailroom"; ids live in the registry rows
  `mailroom-claude` and `mailroom-codex`. `relay_bridge=off` keeps direct
  delivery.
- **K-27, K-36:** turnkey always-on host. `install.sh host [--apply]`, check
  then set: App Nap off for both desktop apps, power check, folders, the
  tick and relay launchd units rendered (WatchPaths from the registry),
  replaced when stale and loaded, both bridge homes with lean duty files,
  retired probe state removed; checks the Claude tier-1 switch, the
  supervisor pause and lane holds, the Oracle lock and `ProcessType`
  Background; ends with the few in-app steps a person must do, each marked
  done or to do. `check.sh host` re-checks launchd priority.
- **K-36, K-27:** `bootstrap.sh`, the guided first run: starts the Oracle
  on whichever client you begin with, explains each step and asks only for
  your choices (client, Oracle home, clients used, timezone, models, the
  Oracle lock); automates the rest (the Oracle home and profile, the Codex
  app's bundled node and tool server found in the app bundle, `install.sh
  host --apply`, a toehold in the other client by `install.sh sync`); ends
  with a checklist of the in-app steps, each with its check, the last a
  test note that must reach the Oracle.
- **K-26, K-29, K-36:** `operator.sh`, the operator routines as guided
  scripts with verifiers: `create` (model and effort for both clients
  decided at creation, recorded in `operator.conf`), `archive` (worktrees to
  verified local git bundles, the registry row retired last), `model` (the
  one, owner-initiated path to change an operator's model; refused without
  the owner's words or from the operator's own session), `session`,
  `recover`, `verify`, `mark`.
- **K-13, K-36:** `lane.sh`: a lane switch as a scripted checklist with a
  verifier (handoff, routing, watchdog, labels, pins on both sides, models
  from `operator.conf`, switch-in audit, ACK proof with a one-time token;
  in-app marks carry the app's readback as evidence, or a stated gap); `side` for the
  parked-side guard now first in every home's recovery steps; `check`;
  holds with owner and expiry; the Oracle lock. New
  [conventions](docs/operations/conventions.md) page: one active side per operator and
  one active Oracle, same app direct and cross-app via the mailroom, the
  Mailroom titles, pinned active operators, an "Inactive Operators" section
  on Claude, pinned active threads and Mailroom on Codex.
- **K-32:** `hygiene.sh`, the nightly model-free hygiene check (expired holds,
  open switches, uncommitted work, budgets, standing grants against the
  Claude permission rules), with a daily hook example.
- **K-15:** client-neutral recovery: `recover-context.sh` answers the
  `SessionStart` sources `startup|resume|compact|fork` (Claude Code and
  Codex), reads the operator's bounded `## Current state` block of
  `NOTES.md` (new in the template) instead of a tail of the history, and
  orders an explicit re-read until recovery is verified on the client. New
  [client capabilities](docs/operations/client-capabilities.md) page: each operation's
  tool on both clients, with evidence levels and the known gaps.
- **K-24 changed:** the schedule inventory records mechanism, native id,
  owner and side, cadence with timezone, paused state and last verified
  run. The delegation packet opens with the short handoff shape.
- **K-05 changed:** credentials move store to store. **K-07 changed:** holds,
  pauses and kill switches name an owner, an expiry and a reason
  (`lane.sh hold --reason` is required; a hold without one is not obeyed).
  **K-26 changed:** models are set at creation with the human; an operator
  never changes its own; no model changes by a message to an idle session.
  **K-28 changed:** check a tool's schema first; after an ambiguous result,
  repeat only once the target's own record confirms absence. **K-29
  changed:** finished worktrees become local bundles. The introduction
  states that no rule overrides a client's platform instructions, its
  sandbox or a review. **K-12 changed:**
  report times in the owner's local timezone; convert UTC logs. **K-13
  changed:** one active side per operator and one active Oracle (a lock
  file). **K-32 changed:** derived rules quote the human's words, dated, and are
  marked derived until confirmed;
  clean as you go with a nightly hygiene check. **K-36 added:** build
  alongside, switch atomically, and run multi-step procedures as scripted
  checklists with a verifier. **K-37 added:** degrade, never stop. The rules
  file now has a byte budget of 11000, enforced by `check.sh kit`; other
  rules were tightened to fit (no meaning changed).
- **K-15:** `recover-context.sh`, a SessionStart (`compact|resume`) recovery
  digest capped at 8 KB, because Claude Code replaces hook output over about
  10 KB with a short preview; a test fails above the cap.
- **K-09 changed:** routine machinery under an approved goal (CI cancels and
  re-runs, one re-run of an approved deploy) is not a decision for the human.
- **K-10 changed:** claims name the mechanism and say MATCHES or DEVIATES
  against the agreed design; deviations are told when they happen.
- **K-35 added:** daily oversight: each operator's product progress, not its
  machinery, and the human's words checked against the backlog and journal.
- Validation in [TESTING.md](docs/operations/testing.md).

### Agent Operations 0.3.0 (2026-11-18)

- **K-13, K-14, K-22, K-23, K-24, K-26, K-34:** end-to-end two-client
  [manual](docs/operations/manual.md), exclusive owning-side routing, switch-in and bounded
  partner retirement, change-only PR sensing, usage handoff and token design.
- **K-13, K-24, K-28:** bounded schedule snapshot validation and job cutover
  planner, preserving paused intent and blocking unmatched active peers; native
  execution/sidebar/lifecycle adapters and usage automation remain roadmap.
- **K-29:** distinguish replaceable churn from irreplaceable application state;
  preserve unique commits and dirty/private artifacts before exclusions or cleanup.
- **K-16, K-27, K-29:** repo-local `worktrees.noindex` creation helper with a
  verified sticky macOS backup exclusion; no new broad writable roots.
- **K-10, K-23, K-28:** native Codex queue relay and deterministic PR
  watcher; transport acceptance, fixture tests and installed runtime proof stay
  distinct. One isolated ordinary Codex relay round trip was observed on macOS,
  2026-11-18, codex-cli 0.169.0-alpha.11.1, using an existing account/machine;
  resume is not guaranteed. Both lease-mail doorbells are fakes only; live unrun.
- **K-10, K-28, K-34 upgrade from 0.2.0:** Codex rows with actual owner thread
  IDs now queue pointers by default (`relay_codex=queue`). Set `relay_codex=off`
  for passive inbox pickup; existing inbox/claimed/pending state is preserved
  while off. Missing IDs hold notes; display names are never thread addresses.
  The experimental Codex doorbell remains separately opt-in and default off.
- **K-10, K-13, K-24, K-34:** dated unshipped manual designs for ownership
  generation/drain, job occurrences, capability evidence and complete package
  hashes, and deterministic wake/restart proof before polling-fallback retirement.
- Full release validation and remaining live acceptance recorded in
  [TESTING.md](docs/operations/testing.md).

### Agent Operations 0.2.1-rc1 (release candidate; folded into 0.3.0)

Adds the handoff layer between Claude Code and Codex, **experimental**,
and makes the switch-in audit one mechanism.

#### Rules

- **K-22** The switch-in audit counts as done only when the incoming
  family's report is committed in the operator's home and recorded
  (`lease.sh audit-done`). The reviewer is chosen from the operator's model
  family (its lease's provider, else the registry client), never from a
  `file-only` transport.
- **K-34** Lease checks are available, experimental (no longer "coming in
  0.2.x"); see [docs/handoff.md](docs/operations/handoff.md).

#### Scripts

- **Experimental** handoff layer (K-34, K-28, K-08): `lease.sh` (advisory
  lease per operator home: holder and standby, redirect, dispatch markers,
  warm release, human-only takeover with a cold note, `settle`, `unlock`),
  `mail.sh` (file mailboxes, once-only forward of a direct human turn,
  `ring-all` hook), `doorbell-claude.sh`, `doorbell-codex.sh`, `ask.sh`
  (asks and the approvals ledger bound to the lease epoch). Routed through
  `ao_operator_resolve` and `ao_gate`; profile keys `lease_stale`,
  `doorbell_codex`, `doorbell_rering_min`; exit code 5 for a lease refusal.
  The lease keeps its own fail-closed directory lock rather than core's
  kernel lock: lease verbs run without a profile, lock one operator home
  each, and must stay locked after a crash mid-change.
- One switch-in audit (K-22): a lease handoff to another client, or a
  family change without a lease (recorded by `cross-review.sh` in
  `<state_dir>/audit/`, also with `cross_review=off`), makes the audit
  pending; `cross-review.sh` writes the incoming family's headless report
  to `<home>/audits/`; `lease.sh audit-done --report PATH` records its path
  and commit and clears the gate. `status.sh` gains an AUDIT column (a new
  last field in `--tsv`). With a lease, dispatches and new asks refuse
  while it is pending.
- `cross-review.sh` uses `OP_PROVIDER` (the model family) for every
  reviewer choice, and names family and transport in the packet.
- `doorbell-codex.sh` is always unavailable (exit 2; the chat slot is the
  fallback): 0.2.0 has no Codex delivery transport. `doorbell_codex` is
  reserved; `off` is the only value.
- `install.sh sync <client>` brings every registry row up to date for a
  second client (instruction pointers, settings patterns including the new
  `settings/handoff.md`, a `session.<client>` name) and prints the per-
  operator steps; `status.sh --drift` reports mismatches across clients
  (registry, lease holders, pointers, `operator.conf`, kit pin) with a fix
  each, exit 1 while anything drifts (K-14, K-15).
- Codex runs pass `--disable plugins --disable apps`: a plugin's tool
  servers cannot be switched off by name, and the attempt made every Codex
  run fail at configuration load on machines with such plugins (K-27).

#### Docs

- New [docs/handoff.md](docs/operations/handoff.md) (threat model, lease, standby,
  mailboxes, asks, takeover, switch-in audit, per-client validation,
  settings patterns, limits) and [TESTING.md](docs/operations/testing.md) (automated suite
  and a live test on one low-risk operator). The Claude Code deny patterns
  now put a wildcard between `lease.sh` and the verb, so `--home DIR`
  before the verb is covered too.
- `docs/continuity.md` points its placeholders at the handoff doc;
  README's "What is proven" lists each experimental piece with its
  evidence.

#### Unverified

- The live test on a real operator (TESTING.md, part 2), which needs a
  human at a terminal: the takeover, `settle` and `unlock` confirmations
  were typed through a pseudo-terminal by the tests and the sandboxed
  end-to-end, never by a person.
- Either client's interactive permission prompt for the takeover command;
  a desktop-app thread as holder or standby.
- A doorbell reaching a live session; any Codex doorbell.
- A registry switch-in audit with a real reviewer (fakes only), and the
  weekly cross-review on real clients.
- In the Codex sandbox, `dispatch-begin --pid` cannot read process state
  and committing fails (`.git` is read-only under `workspace-write`).
- `install.sh sync` and `status.sh --drift` against a real two-client
  setup (fakes only so far).
- A forward whose run dies after publishing and before marking it sent is
  sent again by a later run (a duplicate notification, never a lost turn).

### Agent Operations 0.2.0 (2026-11-17)

A clean break from 0.1.x: the kit becomes rules with stable IDs, six
guides, templates for a fixed home layout, and scripts that run the
scheduled parts. See [upgrading from 0.1.x](docs/operations/architecture.md#upgrading-from-01x).

#### Rules

- **Added K-01 to K-34.** Most restate 0.1.x guidance as one rule each,
  in one place: authority and consent (K-01 to K-09), claims and outcomes
  (K-10 to K-12), structure (K-13 to K-18), review (K-19 to K-21),
  scheduled work and model runs (K-23 to K-26), hosts and effects (K-27 to
  K-29), records and privacy (K-30 to K-32), opt-in (K-33, K-34).
- **New in substance:** K-04 (no trades or money movement unless enabled
  in writing), K-16 and K-17 (one merge owner per work repository,
  shared files owner-only), K-18 (instances share no sessions), K-22
  (weekly cross-model review and the switch-in audit, on by default), K-33
  (security auto-ship as an opt-in with a recovery precondition), K-34
  (lease checks, experimental).
- **Fixed rules** (no overlay may override them): K-01, K-02, K-03, K-04,
  K-05, K-10, and K-34 once enabled.

#### Scripts

- `tick.sh`, `relay.sh`, `worker-run.sh`, `review-run.sh`, `status.sh`,
  `inbox-put.sh`, `check.sh`, `drift-check.sh` (K-23 to K-26).
- `relay.sh` sends a fixed-shape pointer to the archived notes, never the
  note text; the delivery is confirmed from the client's event stream, read
  even when the client fails; repeated failures back off and tell the
  Oracle once (K-01, K-10).
- `cross-review.sh` and the hourly hook (K-22).
- `install.sh`: `oracle`, `operator`, `skills`, `timers`, each with
  `--dry-run`; never overwrites, never edits client settings, never loads
  a timer, never uses the network.
- `check.sh kit|links|home` (K-14, K-16).
- Kernel locks, interruptible children, Claude runs in `--restricted`
  mode, every Codex tool server switched off for runs (K-25, K-27).

#### Removed

`START-HERE.md`, `VALIDATION.md`, the Python helpers, the scheduled-worker
fixture and skill, the routing sections of the worker docs, the
`operator-handoff`, `worker-profile` and instruction templates, and the
JSON machine-local profile. Their useful content moved into the rules, the
guides and the templates.

#### Known issues

- Prompts and relay messages are passed as one command-line argument:
  visible in the process list to other local users while a run lasts, and
  capped at 120000 bytes.
- Logs under the state directory grow without bound; rotate them with your
  OS tools.
- A timeout reported by coreutils `timeout` as exit 137 is reported as a
  timeout even when the cause was a manual `kill -9`.
- A registry home reached through a symlink produces a different
  transcript slug, so the watchdog reports `no-transcript` for it.
- A failed Codex run's failure note can include the start of the prompt,
  which Codex echoes to stderr.
- `cross-review.sh`, Claude-side runs, `install.sh` on a clean machine,
  systemd units and Linux are not yet proven outside the test suite (see
  the README).
- Whether `codex mcp list` reflects a project's own Codex configuration is
  unverified; runs list servers from the run's directory to cover it.
- Not yet built: the advisory pre-push guard for contributors (K-16 is
  convention plus review), `install.sh restore` (rerunning `oracle` and
  `operator` restores what is missing), and the lease, mailbox and
  takeover layer. The registry's session column gives way to the lease in
  0.2.x.

#### How the kit evolved

0.1.0 to 0.1.14 were guidance only: a growing set of documents written
after real incidents, each adding a clarification. By 0.1.14 the same
rule could appear in several places with slightly different wording, and
nothing ran on its own. 0.2 keeps the lessons and changes the shape: each
rule is stated once with an ID, the docs explain rather than legislate,
the scheduled parts are small scripts with tests, and the two clients are
peers behind one interface. Recurring findings from the weekly
cross-review are meant to become rule changes here, recorded by ID.

### Agent Operations 0.1.x

#### 0.1.14 — 2026-11-17

Make the kit client-agnostic (Claude Code or Codex) around a main operator, detached operators with durable homes and disposable cheap workers. Adopt cross-family adversarial code review with neutral briefs, a three-round cap, verify-only passes and third-model tie-breaks. Route approvals through the main operator, with explicit harness support for relays, no unlocking of denials and no relayed money movement. Add the claims ladder, a security-release exception pattern, mutual-review scope for promotion PRs, schedule stewardship, rule hygiene, unattended-host practices without permission pop-ups, and a new self-hosted CI guide. Source guidance only; no installed configuration changes.

#### 0.1.13 — 2026-11-13

Reconcile completed milestones against the full authorized outcome and continue ready work through its existing owner. Keep actual dependencies and parked scope distinct, using the existing handoff and result-return path.

#### 0.1.12 — 2026-11-12

Verify that an immediate handoff starts at the intended destination. Carry unresolved handoffs through interruptions using the existing recovery route.

#### 0.1.11 — 2026-11-12

Verify the intended source before repository review, preserve the review checkout while it is in use, and refresh the canonical integration checkout at normal maintainer checkpoints.

#### 0.1.10 — 2026-11-12

Preserve direct consent, later corrections and a verifiable source when handing a decision to another operator. Carry platform denials across routes and ask again only for the specific direct decision the platform requires.

#### 0.1.9 — 2026-11-08

Clarify prompt handback of blocked decisions, checking later replies, exact authenticated confirmation relay and owner consumption. Reuse existing delivery records and preserve action-time consent; no timer, approval queue or spend authority is added.

#### 0.1.8 — 2026-11-07

Clarify route addressability, exact-event acknowledgements and scoped denial evidence. Verify the actual consumer loads pinned guidance; unused files and unrelated checkouts do not prove adoption. Source guidance only; no installed configuration changes.

#### 0.1.7 — 2026-11-06

Clarify one accountable outcome owner, stable acceptance, early bounded authentication preparation and evaluation on representative outputs across quality, time and cost. Reuse the existing consent, handback and empty-result procedures. Source guidance only; no runtime installation or permission change.

#### 0.1.6 — 2026-11-06

Clarify responsive operator returns, evidence for each delivery stage, bounded diagnosis of empty results and native lifecycle acceptance. Check actual capabilities and the smallest effective path before adding infrastructure; preserve clear consent and exact denial scope. Reuse existing receipts and natural outcomes rather than adding queues or repeated demonstrations. Public examples remain synthetic. No installed profiles, security settings, schedules or services change.

#### 0.1.5 — 2026-11-03

Tighten external-contract test value and reuse, diagnosis of a common failed premise, and delivery acceptance after a delegated worker exits. Route the existing review skill to these checks. Existing source ownership, valid evidence reuse and authority remain unchanged; no new framework, service, schedule, memory integration or model selection.

#### 0.1.4 — 2026-11-02

Clarify intended integration identity and user-persona acceptance, maintainer closure of stale/stacked PRs, meaningful validation and compatible proof reuse, actual cross-account review availability, lightweight meeting-to-work reconciliation, and local adoption evidence. Keep repository-specific choices, machine bindings and private source material outside this kit. No new runtime service, mandatory timer or expanded authority.

#### 0.1.3 — 2026-10-28

Publish the reviewed outcome-alignment, request-privacy and scheduled-routing amendments accumulated since 0.1.2. Clarify scoped readiness, iterative repair capability, existing result ownership, independent release flow, per-source freshness and rollback delivery continuity. Existing review/permissions remain; no new service, timer, status form or runtime activation. Adopt the reviewed full release delta deliberately and verify the next relevant behavior; source publication is not installation or operational acceptance.

#### 0.1.2 — 2026-10-17

Resolve independent audit findings: consistent owner-provider delegation, solo/team account examples, acknowledged-delivery/disposal scenarios, explicit profile/version upgrade and rollback records, clear role/model names, and reproducible kit-version checks. No runtime schedules or product effects.

#### 0.1.1 — 2026-10-17

Clarify that delegated workers use the owning human’s approved existing provider route, not a subscription per worker. No runtime or permission changes.

#### 0.1.0 — 2026-10-17

Initial public operating kit: laptop-first operators/oracle, bounded delegation/review, disposable scheduled workers, release settlement, host transition, four routing skills, templates and offline examples/helpers.
