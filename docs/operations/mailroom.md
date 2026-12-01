# Mailroom

**Experimental since 0.3.1; three-client support is a 2.1 candidate.**
Messages reach configured Claude Code, Codex and Antigravity sessions
through the existing registry and Mailroom. This guide distinguishes
submission, handling and returned results, including the recovery steps
that still need live verification.
Commands: `ops/mailroom.sh --help`. Conventions (titles, pins, one
active side): [conventions](conventions.md). Which tool does what on each
client: [client capabilities](client-capabilities.md).

## One rule

**The relay routes, client transports deliver, and one model-free
supervisor observes delivery and requests recovery.** A recovery request
is not proof that a bridge woke or re-armed.

| Sender and recipient | Path |
| --- | --- |
| Same app | Use the supported native tool: Claude Code `SendMessage`, Codex `send_message_to_thread`, or Antigravity's App-owned helper only in its native injected context. Actual delivery still needs recipient evidence |
| Different apps, or a script, hook or timer as the sender | A note in the recipient's inbox (`inbox-put.sh`), then the relay, a ring, and the configured receiving transport |
| Antigravity recipient | Durable, queue-only project mailbox through the same host custody; see [AGY delivery](#antigravity-delivery) |

Ordinary relayed messages remain pointers only by default: `relay.sh` writes
a fixed-shape pointer naming the archived note files and a relay id, never
the note text, and does not automatically inject approval text
([K-01](../../kit/KIT.md); [relay trust boundary](../../ops/README.md#clients)).
For one-off approvals, an owner-authorized Oracle may separately pass the
human's exact words with labelled context over an existing supported
transport; receiving client policy still decides acceptance and no signed
message store is implemented
([grants](grants.md#standing-release-authority-and-one-off-approvals)).
A Codex ring is `steer` when a note's file name says `urgent` or `steer`,
otherwise `queue`. Operators are never pre-woken: a message is an operator's
first wake. Configured bridges are titled **Mailroom**; warm or re-armed
status must be measured, including after an app restart.

## Degradation ladders

Claude and Codex rings use the ladders below ([K-37](../../kit/KIT.md)).
A broken tier can fall back to the next tier; a possible dispatch with an
unknown outcome retains custody instead of being replayed. Degradation
is logged and flagged once per cause ([reporting](#degradation-reporting)).
AGY has the separate queue-only path below, with no invented native/CLI
fallback.

| Tier | Claude target | Codex target | Drops to the next tier when |
| --- | --- | --- | --- |
| 1, model-free | `t1-socket` (opt-in, `bridge_claude_t1=socket`): the bridge's watcher writes the message to a **warm** session's local socket and confirms the session's own receipt in its transcript within 10 s | `t1-native`: the bridge-owned watcher sends with the app's native `send_message_to_thread`; urgent `steer` immediately after route/hold checks, `queue` after its prior handed-off input turn ends and the target is idle (it tails the target's rollout file) | Claude: a cold target, no or several session records, another peer protocol, no transcript, the rate limit, a connect or write error, no receipt, the kill switch. Codex: before dispatch only, no rollout to tail, a queue target still busy at 10 min, the watcher down |
| 2, bridge model turn | `t2-bridge`: the watcher hands the ring to the bridge session (cheapest model), which sends with `SendMessage`; this also reaches **cold** sessions | `t2-bridge`: the supervisor's one "Re-arm doorbell watcher" turn of the bridge chat; the re-armed watcher's catch-up delivers what waited | The ring still waits 3 minutes |
| 3, headless or CLI | `t3-headless`: the supervisor wakes the target ([restart recovery](#restart-recovery)) and makes one confined headless `SendMessage` run, confirmed from its event stream | `t3-cli-queue`: one CLI queue straight to the target thread (no steering), then a same-thread activation request after acceptance, sharing the native watcher's per-target fence; ambiguous sends are never replayed | The ring still waits 10 minutes, or the escalation is itself unconfirmed |
| 4, alarm | One note to the Oracle per ring or outage | Same | The Oracle has not received the alarm in 15 minutes: one push to the owner (`hooks/push`, else the chat adapter's `notify high`) per outage |

**Transport filing.** A ring leaves its folder only into `delivered/`,
with a row. Tier 1 on Claude counts only the session's own receipt (its
enqueue record or the user turn it became), never text that merely
mentions the ring. Every sender claims a ring by an atomic rename before
sending, so two paths never send it at the same moment. The relay ID stays
stable for receiver deduplication. A Codex transport result is not recipient
receipt; ambiguous outcomes may remain unconfirmed and require owner diagnosis.

**Codex queued handoffs share one durable fence per recipient** ([K-28](../../kit/KIT.md)).
Both paths claim every ring before dispatch. Native queue and CLI fallback
share the queued reservation; CLI fallback is queued even when the original
ring name said steer. Urgent native steer does not wait for or modify that
slot: it retains its own durable per-ring claim, routing/hold gates and
unknown-outcome no-replay guard. Other recipients continue independently.
Unknown native steer is reconciled per ring with the same exact input/terminal
parser, without creating or clearing a queued reservation. Resolution telemetry
is flushed before custody is released and before thread-health accounting.
Absent or ambiguous receipt never permits replay.
 The reservation stores an attempt ID,
recipient, transport, ring name, normalized source body and SHA-256 digest.
Routing, leases, operator holds, the gate hook and the mailroom pause are
checked again at dispatch. An explicitly direct `.doorbell` pins its recipient by session ID rather
than an operator key; it needs no registry enrollment and is never rerouted.
If that exact recipient has a current registry row, its gate and holds apply.

Tool success and CLI acceptance describe transport submission, not recipient
input. They keep the fence occupied. Only the exact recipient's structured
input of the exact doorbell/body AND a later terminal event for that same
input turn re-arm it. A terminal event is `task_complete` or `turn_aborted`;
an empty completion reply is sufficient for this handoff boundary. Idle
state, unrelated turn completion, elapsed time and a missing substring do
not release it. Timeout, crash, tool error or missing diagnostics after a
possible dispatch remains unknown and is never replayed. A local refusal
before dispatch returns its claim before releasing only its matching reserved
attempt; a failed return retains the reservation. An overdue
unknown alarms once; the alarm cannot clear the fence.

### Input/terminal contract and migration v2

The additive version-2 queued reservation lives at
`<bridge_dir>/codex/.watcher/fence/<target>.json`, with a per-target kernel
lock in `.locks/`. Existing ring claims and delivery logs
remain intact. No separate reconciliation ledger or history index is used;
any prototype ledger is left untouched and supplies no clearance.
`mailroom.sh fence status [TARGET]` inspects queued reservations; age never
clears an outstanding handoff.

Interrupted custody binds the exact ring and preserved source. A different
stranded ring joins the barrier without borrowing accepted state or replacing
another attempt's identity, anchor or outcome. No version-1 prototype fence
was installed; actual pre-fence active artifacts still migrate.

The watcher observes queued rollout and reservation changes by push. It closes
its rollout watch on own or external terminal clearance, even with no next
ring waiting; no extra polling timer or session crawl is required. Canonical
CLI messages normalize the body and validate the entire payload byte limit
before the dispatch marker and vendor invocation. A local refusal first
returns its claim, then releases only its own undispatched attempt.

The target rollout must be a stable regular non-symlink snapshot with a
basename ending in the exact target ID. FD and path device/inode/size/mtime/
ctime must remain unchanged across reading. Every complete line must parse,
the final line must be complete, and the FIRST JSON record must be
`session_meta` with `payload.id` equal to the recipient. `session_id` and
cwd never substitute for that identity. Reads are bounded to 64 MiB; larger
rollouts fail closed. This is a practical gap from reference readers with a
1 GiB bound, not a claim of compatibility with every real operator history.

Native input is a `response_item` whose payload is `function_call_output`,
named `send_message_to_thread` or `create_thread`, with an output beginning
(after leading whitespace) in `<codex_delegation>` and exact `<input>` text.
CLI input is a `response_item` message with role `user` and `input_text`.
If `content_item_kinds` is an array it must include `user.text`; absent kinds
metadata is allowed. In both cases a nonempty passthrough `turn_id` must
identify a LATER `event_msg` of type `task_complete` or `turn_aborted` with
the SAME turn ID. Input alone, `event_msg user_message` alone, arbitrary tool
outputs, output quotations and unrelated/earlier completions do not re-arm.

Matching uses the full normalized doorbell and source body, including the
ordinary, historical fallback and current CLI queued envelopes. Source
namespace and source-thread fields are not authenticated by this contract.
Delivery text and terminal events are never human approval. This handoff
boundary allows an empty reply; it does not implement recovery's stronger
reply receipt.

New reservations preserve the pre-effect stable rollout's file identity,
byte length, line count and prefix hash when a rollout exists. Only an
append extending that unchanged prefix in the same file can supply new
input/terminal evidence. Old same-name input before the anchor cannot clear
a new attempt; a replacement or rewritten prefix cannot supply lineage.
If no pre-effect rollout exists, no anchor can be claimed; a later exact
snapshot still needs the matching input and terminal turn.

**Native version/build compatibility remains UNVERIFIED.** The parser follows
an existing source contract, and synthetic fixtures exercise it; this work
performed no live native delivery, account or rollout probe. Inherited
release acceptance still applies. There is no sender/human authentication
or new approval authority in this receipt.

Ordinary reconciliation treats live sending/fallback claims as temporary
blockers, without persisting an unknown send. The claim owner excludes only
its canonical own path when reserving. Existing locked recovery paths adopt
only the exact interrupted claim; unrelated live claims remain temporary.
Unresolved queued markers, escalations and attempt records remain durable
barriers. Native steer's per-ring unknown outcome never becomes a
queue reservation. Closed historical `ok`/`accepted` rows alone do not invent
a new pending operation or block upgrades after rollout retention.

Every adopted queued attempt still requires preserved exact source and a
matching input/terminal turn. Multiple actual attempts and missing source
remain conservative barriers; no age or history inference clears them.
Legacy attempts lack pre-effect anchors, so they cannot prove new attempts'
temporal lineage. Upgrade cannot undo already-dispatched duplicates. Preserve
durable records on rollback; older code does not understand the corrected
queued fence.

Claude's existing tier-1 transcript reconciliation remains separate. Its
receipt files a ring, a readable transcript without a receipt returns it to
the next tier, and an unreadable transcript alarms once and preserves it.
An alarm counts as received only when the ring listing its note is delivered
(`ok`, not bare CLI acceptance).

## Antigravity delivery

The 2.1 operations client `agy` uses a canonical project/workspace/mailbox
binding from `operator.conf` and an exact registry conversation. It reuses
the host's per-recipient reservation and route/hold checks. The receiver
runs one model-free waiter in its own App conversation; no extra spool
consumer or polling model is needed. Instructions are installed in
`ops/templates/mailroom/agy-AGENTS.md`; installation does not start that
conversation or copy its native runtime context.

A file submission is `accepted`/queued at tier `t1-agy-file`. It is not
native input. Before effects, the receiver validates identity and digest
and exclusively records that the request started. It returns a matching
terminal receipt under the exact input basename, preserving input and
existing output. The host observes the same attempt and records a separate
settlement. A `completed` receipt reports receiver handling; verify the
requested result before calling the task successful.

Only queue is supported. Active steering, native history and interrupt are
unavailable; a steer request refuses instead of silently becoming queue.
Timeout, observer loss, App restart or an ambiguous/partial receipt does
not authorize replay or unblock a later request. Preserve the original
attempt and diagnose it with `mailroom.sh fence status --side agy`.
A started request without a conclusive receipt remains unresolved for the
owner. Receipt publication failure stops automatic waiter re-arm. The
owner restores the exact receiver, reads its duty and current state,
reconciles custody, then re-arms one waiter without repeating uncertain
work. Automatic native context bootstrap/restart and standalone supervisor
wake have not passed live acceptance.

STOP, expiry, provider limits, required human consent and paid-overage
limits apply before starting work. Native helpers run only inside their
App's injected context; never copy authentication or environment into a
host-side proxy. Model/family and native approvals remain separate from
transport ([capabilities](client-capabilities.md#antigravity-operations-client),
[grants](grants.md#antigravity-boundary)).

## Moving parts

| Part | What it is |
| --- | --- |
| Relay unit | launchd job running `mailroom.sh cycle`: on any change in a registry inbox folder (WatchPaths), every 60 s, and at login. `cycle` runs `relay.sh`, then `mailroom.sh supervise`, each under its own lock |
| Relay | `relay.sh`: archives new notes and writes one **ring** per hand-off into `<bridge_dir>/<client>/` (default `inbox/.mailroom/`). No model |
| Ring | `<session>--<key>-<stamp>-<random>.md` (Codex: `...--steer.md` or `--queue.md`; a doorbell's key is `.doorbell`), body = the pointer message. Names are never reused. Canaries: `echo--canary-<stamp>.md` |
| Claude Mailroom | A session on the cheapest model in its own home (`install.sh bridge claude`), whose whole duty is its short `AGENTS.md`. It keeps `mailroom.sh wait claude` running as a background task: a kqueue push watch, zero CPU, one watcher per folder. With tier 1 on, the watcher delivers warm targets itself and exits only with the rings it leaves; the bridge sends each remaining ordinary ring once. One command files successful sends and canaries, logs and re-arms; failed sends stay for tier 3. Canary rings need no send. With no eligible rings to file, re-arm without ring paths |
| Codex Mailroom | A chat in its own home (`install.sh bridge codex`) that only keeps the Codex watcher armed. No model turn per message |
| Codex watcher | `mailroom-codex-watcher.cjs`, started by the bridge chat with `mailroom.sh arm-codex` from its own command session (not detached), run by the app's bundled node under a kernel lock. Opens an MCP connection to the app's bundled `codex-app-tools` server, checks it, records a fingerprint of its tool list, then watches the ring folder. Queued handoffs to one target share the input/terminal fence; urgent native steer stays immediate; queue rings also wait for idle state after a turn completes |
| AGY Mailroom | Configured receiver duty and one App-owned model-free waiter; queued project-mailbox requests and matching terminal receipts. Native history/interrupt/active steering are unavailable |
| Supervisor | `mailroom.sh supervise`, every minute and from the tick: timed tiers, recovery requests, fingerprint/canaries, alarms and AGY same-attempt observations. Submission alone does not prove bridge wake |
| Registry rows | Reserved keys `mailroom-claude`, `mailroom-codex`, `mailroom-agy` identify configured bridges. One registry supplies routes; AGY's extra binding stays in its `operator.conf`. Bridge rows are never ordinary relay, stall or cross-review targets |

## Telemetry

Configured clients' `delivered/log.tsv` files share one row format,
written by the transport that delivered the ring:

```
ISO-time  epoch  ring  tier  mode  status  latency-ms  step
```

`tier` is `t1-socket`, `t1-native`, `t1-agy-file`, `t2-bridge`, `t3-headless` or
`t3-cli-queue` (`none` for a reroute or an unattributed legacy receipt); `mode` is `send`, `steer`, `queue`,
`canary`, or `resolve` (a later row settling an `unknown` one, counted
apart from deliveries); `status` is `ok`, `accepted` or `unknown`; `latency-ms` runs
from the ring's publication; `step` names why an earlier tier missed (for
example `cold-target`, `no-receipt`, `watcher-down`, `queue-cap`), `-` when
none. Events (rings, fallbacks, re-arms, alarms, canaries, pushes) go to
`<state_dir>/mailroom.tsv`.

Late receipts retain a known transport, or use `none` when legacy evidence
cannot establish it. Metrics count these receipt resolutions separately from
new deliveries; other resolution records do not imply an absence-based retry.

Preserve delivery rows and ring sources while any native or queued custody is
unconfirmed; rotate the log only after that custody settles, because receipt
reconciliation needs full provenance.

- `mailroom.sh status`: per side, the watcher, the first tier and its
  health, waiting rings, the last delivery.
- `mailroom.sh metrics [HOURS]`: per side, the share of deliveries per tier
  with p50 and p90 latency (for example "t1-native 92% (p50 0.4s, p90
  1.9s), t2-bridge 6%, t3-cli-queue 2%"), the first tier's health,
  fallbacks, re-arms, canaries, alarms and pushes. Put the 24-hour line in
  the daily digest and the 168-hour line in the weekly review
  ([example hook](../../ops/examples/hooks/weekly/55-mailroom-review)).

## Degradation reporting

"The whole system keeps working with slightly higher latency, and you get
a flag." No hourly model probes: these checks cost nothing.

- **Version fingerprint**, every supervisor pass, no model: Claude, the CLI
  version and peer protocol of the newest live session record plus the
  desktop app's version; Codex, the watcher's hash of the app tool server's
  tool list plus the app's version. History:
  `<state_dir>/mailroom-versions.tsv`.
- **Canary**: on a fingerprint change, one canary ring through the side's
  normal path (Claude: tier 1 to the bridge's own session, or the bridge
  model with tier 1 off; Codex: the watcher reads its own chat). Confirmed
  by its row from the first tier; any other row, or none in 10 minutes,
  alarms once per side and version.
- **Once-per-cause alarm**: two deliveries in a row that miss a side's
  first tier at a real failure (a cold target, the kill switch, the rate
  limit, a busy queue target and rings that waited out a watcher restart
  do not count; the bridge-down alarm reports a restart) write one note to the Oracle
  with the failing step, the fingerprint and the last first-tier delivery.
  Deduplicated by side, step and fingerprint; the next first-tier delivery
  clears it, so the same cause can alarm again later.

## Restart recovery

The following table describes implemented Claude/Codex recovery paths,
covered by fakes; their live recovery acceptance remains open. AGY uses the
owner recovery above. A CLI queue/resume exit status of zero is submission
evidence. After acceptance, Codex fallback and bridge recovery request
`open -g -b com.openai.codex codex://threads/<same-thread-UUID>` with a
five-second deadline. This targets the existing chat and may navigate the
displayed chat. A successful URI request is not Desktop wake, a new native
turn or watcher re-arm evidence. Test that whole path on the configured host before relying on it.

| Failure | Detection | Recovery |
| --- | --- | --- |
| Claude desktop app restart | The Claude watcher's pid is dead and was not renewed for 2 min | Once per app process (its pid, from `lsappinfo`): relaunch if needed; warm the bridge session by deep link (`hooks/wake`, else `wake_link`); 2 s later open the Oracle's own session link, so the window lands back on the Oracle; then one confined headless "Re-arm" to the bridge (no mail). Still down 2 min later: one alarm |
| Codex desktop app restart | Once the watcher is deployed: its heartbeat is older than 3 min, or its pid is dead | Once per app process and dead watcher pid: record one attempt, queue "Re-arm doorbell watcher" to the exact registered bridge, then request its same-thread URI only after acceptance; the re-armed watcher catches up. Still down 2 min later: one alarm |
| Reboot or login | `lsappinfo` finds no app process; the units run at load | The supervisor opens the app in the background (`open -g -b <bundle id>`, at most once an hour), then re-arms as above |
| Watcher crash | As for an app restart, with the app running | As for an app restart. A tier-1 claim the dead watcher left is filed if the target's receipt is there, else put back (never resent after a receipt) |
| Bridge stuck | A ring older than 3 min while its watcher looks armed | Tier 3 |
| Codex thread unresponsive | Two sends in a row to one thread end `unknown` while other threads deliver | [Thread recovery](#thread-recovery), started by the supervisor |
| Relay crash | Nothing to detect | launchd runs the cycle again; its kernel lock dies with the process |

Codex operator activation takes the existing registry-writer lock with at
most three tries and rechecks route, leases, holds, the gate hook and the
mailroom pause before requesting the URI. Bridge activation and recovery
are independent of that operator lock: exactly one `mailroom-codex` row
must name the same UUID and Codex client. The bridge keeps only its watcher
armed; its working directory never assigns it an operator or Oracle role.
An invalid bridge identity refuses recovery before queue submission.

Activation uses the existing mailroom library, timeout, telemetry and alarm
path; no separately sourced wake helper is required. A missing or failing
OS `open` command raises a separate activation alarm while other client
supervision and tier 4 continue. Queue failure or timeout never activates;
activation failure never requeues accepted input. Accepted or unknown
custody remains until its existing exact-input/terminal reconciliation.
The later watcher-down alarm is independent of the activation alarm.
Synthetic fixtures cover these paths; installed public-host acceptance and
compatibility with an exact Desktop build remain **unverified**.

### Thread recovery

One Codex thread can stop answering while the app and every other thread
work. The supervisor marks it (`<state_dir>/mailroom/unhealthy/<thread>`),
writes one note to the Oracle and opens the operator's recovery routine,
`operator.sh recover KEY`, which it advances on every pass:

1. **Revive, queued:** one no-op turn by the CLI queue. A new turn-complete
   event in the thread's rollout within 3 minutes means it is back; the
   routine closes.
2. **Revive, native:** one no-op through the Codex watcher, steered. Same
   check.
3. **Replace:** the Oracle (or the human) creates a new thread in the
   operator's home with the same title and with the model and effort from
   `operator.conf` set at creation, sends it the start message the routine
   prints, and records it: `operator.sh recover KEY --replaced THREAD`.
4. **Archive the old thread** in the app (`operator.sh mark KEY archive-old`).
5. **Switch:** the routine opens `switch.sh switch` to the new thread with a
   cold handoff; `switch.sh verify` finishes it as for any switch.

A closed recovery writes a `resolve` row for thread health. It does not
settle an original unknown attempt without its matching receipt or authorize
replaying it. Prevention: models are set only at creation or
through the app's own setting, never by a message to an idle thread
([K-26](../../kit/KIT.md)); the mailroom sends only pointers, never
configuration.

`wake_link` is the optional Claude session link, with `{session}` where
the id goes; that link is undocumented, so the kit leaves the setting
empty. Codex same-thread activation above uses its separate URI. `hooks/wake <client> <session>` replaces it with
your own executable. Whether `SendMessage` to a cold session's id starts
it is **unverified**.

Pause the supervisor for maintenance with an owner, an expiry and a reason:
`switch.sh hold mailroom --owner <you> --until <date> --reason <why>`
([conventions](conventions.md#holds-pauses-and-switches)).

## Efficiency

No model where a script will do ([K-23](../../kit/KIT.md)): the relay, the
supervisor, the fingerprint, the canaries and both tier-1 watchers run no
model. With tier 1 working, the Claude Mailroom takes a turn only for cold
targets and misses; the Codex Mailroom only to re-arm. A headless model run
happens only at tier 3. The largest cost left is the recipients' own turns:
a delivered note can start a recipient turn, so follow the decision-only inbox
convention ([K-09](../../kit/KIT.md), [conventions](conventions.md#messages))—batch
routine script alerts and keep routine plans, progress, ACKs and readbacks
in operator notes or task records while preserving explicit delivery
promises and urgent safety events.

## Set it up

On a new host, `bootstrap.sh` prepares the configured paths and lists
remaining in-app steps; completed checklist rows do not replace delivery
and result acceptance ([first run](hosts-and-ci.md#first-run)). For
Claude/Codex, by hand:

1. `install.sh host --apply`: App Nap, folders, both launchd units
   (generated and loaded), both bridge homes with their duty files, then a
   table and the few in-app steps a person must do
   ([hosts](hosts-and-ci.md#always-on-host)).
2. In the apps, as it lists them: start the Claude Mailroom and create the
   Codex Mailroom (both titled "Mailroom", cheapest model set at creation),
   record their ids (`operator.sh session mailroom-claude ID`, and the same
   for `mailroom-codex`), pin per the [conventions](conventions.md#sidebar-and-titles).
3. For Codex, set `bridge_codex_node` (the node binary bundled in the
   desktop app) and `bridge_codex_server` (its `codex-app-tools/server.mjs`;
   `bootstrap.sh` finds both inside the app bundle), then send the bridge
   "Re-arm doorbell watcher".
4. Optional: `bridge_claude_t1=socket` for Claude tier 1; `wake_link` for
   the deep-link warm-up; `hooks/push` or the `chat` adapter for tier 4.
5. Check: `install.sh host` again (all rows done), `mailroom.sh status`,
   then drop a test note with `inbox-put.sh` and watch it arrive.

For Claude/Codex, `relay_bridge=off` bypasses the bridges and uses the
direct transports, as tier 3 does. It does not add an AGY native fallback.
Rows on `custom` clients and rows without a session id always use direct
transport.

## Release-pinned adoption

**2.1.0 is an unreleased candidate.** Use this journey once its tag and
served `/start` pin have been published and checked; do not substitute a
working branch for a release. On an existing host, inspect the dry run
first and preserve foreign configuration, current routes and open attempts.

Start with the canonical [pinned installation](adopting.md#1-install-the-pinned-release)
and [first run](adopting.md#2-run-the-first-run-with-the-both-clients-profile).
Those steps define `SKILL_ROOT` and the two shared installation roots.
Continue below only for the AGY and multi-client extensions to that flow;
AGY uses the installed ops path directly, with no assumed AGY skill root.

1. **Confirm recipient and model.** Create/select each conversation with
   your chosen known model and effort. Confirm the exact project, workspace
   and conversation in the App. For an AGY operator, create its home with
   the explicit model, effort and family you chose:

   ```sh
   sh "$SKILL_ROOT/ops/operator.sh" create KEY --client agy --model-agy MODEL --effort-agy EFFORT --family-agy FAMILY
   ```

   This records `model.agy`, `effort.agy` and `family.agy`; do not derive
   family from a model name. Configure `agy.project` and the canonical
   workspace/mailbox binding in that home's `operator.conf` before
   recording its session. The mailbox and its `inbox/` and `outbox/`
   directories must already exist; optional `agy.conversation` must match
   the exact conversation. After the binding and native-policy guard pass:

   ```sh
   sh "$SKILL_ROOT/ops/operator.sh" session KEY ID --client agy
   ```

   An id or bootstrap ACK proves neither activation nor model selection.
   Shared instructions grant no native App consent. These commands require
   the integrated 2.1 client/family contract; earlier installs lack it.
2. **Prepare configured clients.** Follow the checklist for the bridges
   you use. `install.sh sync agy` prepares shared AGY home files and
   `install.sh bridge agy` prepares its receiver duty; the owner reads the
   duty in the exact App conversation and arms one waiter there. With a
   grants file configured, AGY activation, switch and lease/takeover
   admission stay refused because native policy parity is unsupported;
   retain the supported route. Do not remove
   grants or relax policy to complete setup.
3. **Send a harmless test note and inspect the result.** For a synthetic
   operator key `web`, publish:

   ```sh
   printf '%s\n' 'Return the test phrase: orchard ready.' |
     sh "$SKILL_ROOT/ops/inbox-put.sh" web adoption-test
   ```

   Check `mailroom.sh status` and `mailroom.sh metrics`, then verify the
   exact recipient handled the note and returned `orchard ready` through
   the configured return path. Record version/build, transport and outcome.
   Queued/accepted alone is incomplete. For AGY, check the matching
   terminal receipt and actual returned result; do not label them native
   input. Repeat for each configured directed cross-client pair and
   same-app path before claiming that host's complete journey works.

If a step remains open, retain its exact attempt and report that gap.
Recovery and FIFO/failure acceptance are separate from a successful test
note. Maintainer rehearsal does not establish another adopter's acceptance;
the [roadmap](../../ROADMAP.md#21-three-client-mailroom-candidate) retains
release-wide open checks.

## What is proven

| Piece | Status |
| --- | --- |
| Relay rings, ladders, telemetry rows, metrics, supervisor (re-arm per app process, relaunch, deep-link wake and return, fingerprint, canary, degradation alarm, tier 4, unknown-send reconciliation, thread recovery), both watchers, installer, first run | Test suite (`test/ops/t_mailroom.sh`, `t_operator.sh`, `t_switch.sh`, `t_install.sh`, `t_bootstrap.sh`) against fakes: a fake peer socket, a fake app tool server, fake rollouts, `lsappinfo`, `open`, `launchctl`; macOS, 2026-11-19 |
| Codex queued-handoff fence, additive state v2, input/terminal matching and conservative legacy adoption | Synthetic app/CLI/rollout fixtures in `test/ops/t_mailroom.sh`; native receipt compatibility **UNVERIFIED** |
| 2.1 AGY routing, queue/receipt, FIFO and failure guards | Candidate source and synthetic fixtures; real installed host route, all cross-client pairs, crash/recovery, owner wake and second-adopter acceptance **OPEN** |
| AGY App-native helper primitives | Bounded maintainer create/send/file-result observations, 2026-11-30; not proof of arbitrary busy delivery, no-prompt operation or installed Mailroom handling |
| Live restart recovery, `SendMessage` to a cold session, deep-link wake, Codex queue on a real turn-complete event, thread recovery on a real thread | **Unverified**: the live acceptance tests in [docs/operations/testing.md](testing.md#mailroom-live-acceptance) |
| Linux | No push watch (kqueue is macOS); the relay timer runs every minute. **Untested** |
