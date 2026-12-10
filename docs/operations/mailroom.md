# Mailroom

**Experimental since 0.3.1.** This page describes the released two-client
mailroom, including headless and CLI fallbacks. It does not establish the
full [design target](../../README.md#design-target-and-release-boundary),
Antigravity support, universal delivery or live restart recovery.
Commands: `ops/mailroom.sh --help`. Conventions (titles, pins, one
active side): [conventions](conventions.md). Which tool does what on each
client: [client capabilities](client-capabilities.md).

The default Claude duty template in local source uses the existing canonical
v1 own-lane commission flow [below](#canonical-mail-dispatch-and-claude-relay),
not the legacy ring-directory waiter described in the released ladders here.
It requires the configured v1 profile and admitted `bridge-claude` route;
installing the template alone neither configures nor proves that path. The
legacy waiter remains a legacy mechanism, not an automatic fallback. An
explicit/current v0 profile (including the default version 0) selects the
unchanged `claude-legacy-AGENTS.md`; configured version 1 selects the v1 duty.
Installer and host duty comparison use the same selection. This changes no
profile, legacy supervisor/job or activation automatically.

For configured v1, `install.sh host --apply` does not provision legacy ring
folders, load/reload legacy tick/relay units, manage the legacy supervisor or
remove probe state. Existing legacy jobs are left untouched, not retired.
It reports `TODO: manual-v1-unit-adoption` and a separate native-helper gap.
The existing `install.sh mail-units --out-dir DIR [--label-prefix LABEL]`
renders profile-bound v1 dispatch/watchdog units offline only. The authorized
owner must compare/adopt those units and retire any legacy producers under
their own scope, then prove canonical delivery. Neither a rendered duty nor
the host checklist claims v1 jobs are loaded or ready.

The v1 watchdog (`mail check`) owns unread and hold deadlines. An overdue
unheld note opens an Oracle note and, once both past its threshold and open for
at least 10 minutes, one push, followed by a single "Resolved" push when that
episode clears; self-clearing episodes under 10 minutes never push. A hold
whose review date has passed opens the same Oracle note and, once per
episode, a "Hold review due" note to the hold's owner lane (an existing lane
inbox not under a lane-wide hold); it never pushes. An owner note left unread
becomes an ordinary unread deadline. Invalid hold metadata is still a fault
that can push. Holds never auto-release. New holds created with `ops/mail hold`
cap `--review-at` at 14 days from creation unless `--long-reason TEXT` is
provided (stored in the hold JSON as `long_reason`); existing hold files are
untouched and remain valid in `mail check` regardless of review date.

For v1 the owner must review/migrate routing with the existing
`ops/mail migrate plan --lanes FILE` and
`ops/mail migrate apply --plan FILE --quiesced` flow, honoring its exact
preimages, quiescence and legacy-lease refusals. It is not a session-creation
or authorization command. Required configured state: `mailroom_version=1`,
explicit `bridge_claude_t1=socket` opt-in, a provisioned `inbox/bridge-claude`,
and the reviewed LANES.tsv `bridge-claude` row (role `bridge`, provider
`claude`, exact native session address, home and generation). Keep that native
Mailroom warm and admit its native SendMessage tool: the current adapter
cannot wake a cold bridge without a supported path. The installed duty binds
its absolute profile path and requires the native tool environment's
`CLAUDE_CODE_HOST_SESSION_ID`; absence is a typed identity gap, never a reason
to trust message/claim routing as authentication. Native metadata is not a grant.

The default v1 Claude role only relays canonical transport commissions. Other
fetched capability/lifecycle requests receive bounded BLOCKED results naming
their Note-IDs on the existing owner return path; they are not silently dropped
or executed beyond this role. Existing legacy setup/re-arm descriptions below
apply only to v0; v1's canonical fetch/claim/native-send/result proof remains
separate from legacy ring-directory checks and native acceptance is unproved.

## One rule

**The relay routes, the bridges deliver, and one model-free supervisor
keeps both bridges armed.**

| Sender and recipient | Path |
| --- | --- |
| Same app (Claude to Claude, Codex to Codex) | Direct, in real time, with the app's own tool (Claude Code `SendMessage`; Codex `send_message_to_thread`). No file, no bridge |
| Different apps, or a script, hook or timer as the sender | A note in the recipient's inbox (`inbox-put.sh`), then the relay, a ring, and the receiving app's bridge |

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
first wake. Only the two bridges, both titled **Mailroom**, are kept warm.

## Degradation ladders

The released implementation attempts its side's ladder
([K-37](../../kit/KIT.md)) and records each fallback
([degradation reporting](#degradation-reporting)). An unsupported path or
unknown outcome can remain unresolved. An alarm is an escalation attempt,
not proof that a recipient received or handled the original note.

| Tier | Claude target | Codex target | Drops to the next tier when |
| --- | --- | --- | --- |
| 1, model-free | `t1-socket` (opt-in, `bridge_claude_t1=socket`): the bridge's watcher writes the message to a **warm** session's local socket and confirms the session's own receipt in its transcript within 10 s | `t1-native`: the bridge-owned watcher sends with the app's native `send_message_to_thread`; urgent `steer` immediately after route/hold checks, `queue` after its prior handed-off input turn ends and the target is idle (it tails the target's rollout file) | Claude: a cold target, no or several session records, another peer protocol, no transcript, the rate limit, a connect or write error, no receipt, the kill switch. Codex: before dispatch only, no rollout to tail, a queue target still busy at 10 min, the watcher down |
| 2, bridge model turn | `t2-bridge`: the watcher hands the ring to the bridge session (cheapest model), which sends with `SendMessage`; this also reaches **cold** sessions | `t2-bridge`: the supervisor's one "Re-arm doorbell watcher" turn of the bridge chat; the re-armed watcher's catch-up delivers what waited | The ring still waits 3 minutes |
| 3, headless or CLI | `t3-headless`: the supervisor wakes the target ([restart recovery](#restart-recovery)) and makes one confined headless `SendMessage` run, confirmed from its event stream | `t3-cli-queue`: one CLI queue straight to the target thread (no steering), sharing the native watcher's per-target fence; ambiguous sends are never replayed | The ring still waits 10 minutes, or the escalation is itself unconfirmed |
| 4, alarm | One note to the Oracle per ring or outage | Same | The Oracle has not received the alarm in 15 minutes: one push to the owner (`hooks/push`, else the chat adapter's `notify high`) per outage |

**Transport filing.** A ring leaves its folder only into `delivered/`,
with a row. Tier 1 on Claude counts only the session's own receipt (its
enqueue record or the user turn it became), never text that merely
mentions the ring. Every sender claims a ring by an atomic rename before
sending, so two paths never send it at the same moment. The relay ID stays
stable for receiver deduplication. A Codex transport result is not recipient
receipt; ambiguous outcomes may remain unconfirmed and require owner diagnosis.

**Codex queued handoffs share one durable fence per recipient** ([K-28](../../kit/KIT.md)).
This section covers the doorbell watcher only; canonical `ops/mail` rings use
one reservation per exact native target
([below](#canonical-mail-dispatch-and-claude-relay)).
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

## Canonical mail dispatch and Claude relay

Released in 2.1.0, with distinct urgent-steer custody added in 2.2.0, as opt-in
source; synthetic tests only, no native acceptance. The canonical
file-mail path ([`ops/lib/mail_dispatch.py`](../../ops/lib/mail_dispatch.py),
[`mail_relay.py`](../../ops/lib/mail_relay.py)) sits beside the Codex watcher
fence above and composes as follows:

- **One ordinary reservation plus at most one urgent steer per exact native
  target.** `ops/mail dispatch` records a `ring-attempt` in the existing ledger
  before any adapter effect, keyed by a digest of the target's provider and
  native address, and looks it up across every lane. Ordinary notes, fetch
  epochs and restarts share the one ordinary reservation; an unheld urgent note
  behind a reserved queue ring on a steer-capable provider may buy at most one
  distinct `steer` ring (`class` `urgent`) without releasing, replacing or
  replaying the queue ring, and all later notes of any urgency coalesce while a
  steer ring is reserved. Each urgent note identity buys at most one such steer
  ring across restarts, fetch epochs and compaction unless its prior attempt was
  proved not-sent or not-started; a later distinct urgent note may buy its own
  only once no steer ring is reserved. Antigravity file transport is queue-only,
  so urgent notes behind a reserved queue ring coalesce there and shorten the
  alarm lease without sending a second queue ring.
- **Explicit settlement.** A reservation is `settled` only by a later
  `ops/mail next --ring N` from the same lane, ring, target, provider and route
  generation; `freed` only by a proven not-sent refusal before any write; and
  `released-by-transition` only by a committed `LANES.tsv` generation change.
  Release never claims the old input was consumed or absent. An elapsed lease
  alarms the Oracle once and frees nothing; a target-less legacy attempt stays
  parked unknown. The exact cooperative fetch is not a provider-consumed
  receipt.
- **Claude relay (G1).** Warm delivery retains the direct native socket path.
  The cold bridge fallback stages a fixed-schema commission in the same ledger;
  the dispatcher publishes it to `bridge-claude` after releasing the recipient
  lock; that lane is
  rung through its own reservation. The bridge runs `ops/mail relay claim
  <COMMISSION>` before its one native `SendMessage` (the claim reconstructs
  target and fetch text from live routes, never from the note), then
  `ops/mail relay result <COMMISSION> --result sent|not-sent|unknown` once.
  A recorded result frees nothing; the target ring stays reserved until the
  settlement rules above. There is no direct unreserved bridge wake.
- **Primary admission.** An Oracle-role lane whose `LANES.tsv` route and
  keeper do not jointly match parks dispatch, relay and fetch
  (`primary-holder-unpaired`) with mail left unread
  ([lifecycle](mailroom-lifecycle.md#crash-gap-custody-and-stated-limitation)).

## Moving parts

| Part | What it is |
| --- | --- |
| Relay unit | launchd job running `mailroom.sh cycle`: on any change in a registry inbox folder (WatchPaths), every 60 s, and at login. `cycle` runs `relay.sh`, then `mailroom.sh supervise`, each under its own lock |
| Relay | `relay.sh`: archives new notes and writes one **ring** per hand-off into `<bridge_dir>/<client>/` (default `inbox/.mailroom/`). No model |
| Ring | `<session>--<key>-<stamp>-<random>.md` (Codex: `...--steer.md` or `--queue.md`; a doorbell's key is `.doorbell`), body = the pointer message. Names are never reused. Canaries: `echo--canary-<stamp>.md` |
| Claude Mailroom | A session on the cheapest model in its own home (`install.sh bridge claude`), whose whole duty is its short `AGENTS.md`. It keeps `mailroom.sh wait claude` running as a background task: a kqueue push watch, zero CPU, one watcher per folder. With tier 1 on, the watcher delivers warm targets itself and exits only with the rings it leaves; the bridge sends each remaining ordinary ring once. One command files successful sends and canaries, logs and re-arms; failed sends stay for tier 3. Canary rings need no send. With no eligible rings to file, re-arm without ring paths |
| Codex Mailroom | A chat in its own home (`install.sh bridge codex`) that only keeps the Codex watcher armed. No model turn per message |
| Codex watcher | `mailroom-codex-watcher.cjs`, started by the bridge chat with `mailroom.sh arm-codex` from its own command session (not detached), run by the app's bundled node under a kernel lock. Opens an MCP connection to the app's bundled `codex-app-tools` server, checks it, records a fingerprint of its tool list, then watches the ring folder. Queued handoffs to one target share the input/terminal fence; urgent native steer stays immediate; queue rings also wait for idle state after a turn completes |
| Supervisor | `mailroom.sh supervise`, every minute and from the tick: the timed tiers, re-arms, the version fingerprint and canaries, degradation alarms, tier 4. A model runs only when something is down, and then once |
| Registry rows | The bridges are rows with the reserved keys `mailroom-claude` and `mailroom-codex`: the one file every script reads for their ids. Never relayed to, watched for stalls or cross-reviewed |

## Telemetry

Both `delivered/log.tsv` files share one row format, written by whatever
delivered the ring:

```
ISO-time  epoch  ring  tier  mode  status  latency-ms  step
```

`tier` is `t1-socket`, `t1-native`, `t2-bridge`, `t3-headless` or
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

The reporting mechanisms below record fallback attempts and outages;
they do not establish continued delivery. No hourly model probes: these
checks cost nothing.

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

| Failure | Detection | Recovery |
| --- | --- | --- |
| Claude desktop app restart | The Claude watcher's pid is dead and was not renewed for 2 min | Once per app process (its pid, from `lsappinfo`): relaunch if needed; warm the bridge session by deep link (`hooks/wake`, else `wake_link`); 2 s later open the Oracle's own session link, so the window lands back on the Oracle; then one confined headless "Re-arm" to the bridge (no mail). Still down 2 min later: one alarm |
| Codex desktop app restart | Once the watcher is deployed: its heartbeat is older than 3 min, or its pid is dead | Once per app process: one CLI queue "Re-arm doorbell watcher" to the bridge chat; the re-armed watcher catches up. Still down 2 min later: one alarm |
| Reboot or login | `lsappinfo` finds no app process; the units run at load | The supervisor opens the app in the background (`open -g -b <bundle id>`, at most once an hour), then re-arms as above |
| Watcher crash | As for an app restart, with the app running | As for an app restart. A tier-1 claim the dead watcher left is filed if the target's receipt is there, else put back (never resent after a receipt) |
| Bridge stuck | A ring older than 3 min while its watcher looks armed | Tier 3 |
| Codex thread unresponsive | Two sends in a row to one thread end `unknown` while other threads deliver | [Thread recovery](#thread-recovery), started by the supervisor |
| Relay crash | Nothing to detect | launchd runs the cycle again; its kernel lock dies with the process |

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

A closed recovery writes a `resolve` row, so the old unknown sends no longer
count against the thread. Prevention: models are set only at creation or
through the app's own setting, never by a message to an idle thread
([K-26](../../kit/KIT.md)); the mailroom sends only pointers, never
configuration.

`wake_link` is the desktop app's own link to a session, with `{session}`
where the id goes; such links are undocumented, so the kit ships none and
leaves the setting empty. `hooks/wake <client> <session>` replaces it with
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
every note wakes a full session, so follow the decision-only inbox
convention ([K-09](../../kit/KIT.md), [conventions](conventions.md#messages))—batch
routine script alerts and keep routine plans, progress, ACKs and readbacks
in operator notes or task records while preserving explicit delivery
promises and urgent safety events.

## Set it up

On a new host, `bootstrap.sh` does all of this and walks you through the
in-app steps ([first run](hosts-and-ci.md#first-run)). By hand:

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

`relay_bridge=off` turns the mailroom off: the relay then delivers through
the transports directly, as tier 3 does. Rows on `custom` clients and rows
without a session id always do.

## What is proven

| Piece | Status |
| --- | --- |
| Relay rings, ladders, telemetry rows, metrics, supervisor (re-arm per app process, relaunch, deep-link wake and return, fingerprint, canary, degradation alarm, tier 4, unknown-send reconciliation, thread recovery), both watchers, installer, first run | Test suite (`test/ops/t_mailroom.sh`, `t_operator.sh`, `t_switch.sh`, `t_install.sh`, `t_bootstrap.sh`) against fakes: a fake peer socket, a fake app tool server, fake rollouts, `lsappinfo`, `open`, `launchctl`; macOS, 2026-11-19 |
| Codex queued-handoff fence, additive state v2, input/terminal matching and conservative legacy adoption | Synthetic app/CLI/rollout fixtures in `test/ops/t_mailroom.sh`; native receipt compatibility **UNVERIFIED** |
| Live restart recovery, `SendMessage` to a cold session, deep-link wake, Codex queue on a real turn-complete event, thread recovery on a real thread | **Unverified**: the live acceptance tests in [docs/operations/testing.md](testing.md#mailroom-live-acceptance) |
| Linux | No push watch (kqueue is macOS); the relay timer runs every minute. **Untested** |

## Concise canonical notes and explicit lookup

The v1 `mail send DESTINATION --from SOURCE --topic TOPIC` accepts an exact
lane key, a unique case-insensitive display name, or a unique key/name prefix.
Ambiguity reports valid keys and display names. Selection is a sending
convenience; fetch and lookup still require the exact lane and current tuple.

The operator CLI enforces this concise note contract, within
[K-09](../../kit/KIT.md#authority-and-consent). Each operator note is at
most **1,200 UTF-8 bytes** and starts with:

```text
source → destination: One sentence describing the result or request.
Needs: none
Stage: returned — seen: receipt or observation
- One short supporting point
Evidence: records/result.json
```

`Needs` also accepts `decision: ...` or `unblock: ...`. Stages are `requested`,
`received`, `working`, `returned`, `merged`, `deployed`, and `accepted`, with
`seen: ...` or `inferred: ...`. Include exactly one `Evidence: PATH` line and
at most six top-level bullets. Validation checks structure and byte bounds;
a source tuple, header or body claim supplies no authentication or authority.
The complete original body remains in the durable note and receipt.

Bridge and Mailroom senders (rows with role `bridge` in `LANES.tsv`, or
`bridge` / `mailroom` sender labels) pass an additional send-path lint before
publication: notes containing imperative lines that tell the recipient to
click, tap, or press an on-screen control or to approve, allow, or accept a
pending native prompt, dialog, or permission—or `Needs: unblock:` /
`Needs: decision:` lines asking for such a click or approval—are refused before
any inbox write. Factual Bridge status and stall reports (for example, that a
lane could not open an app, is waiting on an approval prompt, or had its
session window closed, with `Needs: none` or a non-click decision) and notes
from non-Bridge senders remain accepted. This lint is a mechanical send-path
guard, not sender authentication or a semantic classifier.

For the configured Oracle lane, `mail next` prints the stable Note-ID and only
the first three body lines. Legacy/nonconforming notes print bounded factual
metadata and an explicit lookup pointer. It still flushes before archiving,
preserves holds and records cooperative fetch only, never native consumption.
Other lanes retain full-note fetch output.

Use `mail show ID --lane KEY --gen N --provider PROVIDER --address ADDRESS`
for explicit full-note lookup from unread notes or retained receipts. It uses
the same current caller/keeper admission, refuses held bodies before opening,
rejects duplicate identities and unsafe files, and does not archive or append
consumption evidence. Explicit single-note lookup has a 1 MiB output bound; oversized
legacy notes require an owner-scoped archival inspection outside this command.

The operator CLI validates format and offers aliases. Internal typed capability,
lifecycle and relay publishers use the same library publisher with exact lane
keys and their existing bodies; deterministic shell hooks call that library too.
Their fields are mechanical data, never approval. Switch-in producers place the
complete next action in the three visible headers; full original data follows in
the retained body. A source tuple or archive receipt never supplies authority.
