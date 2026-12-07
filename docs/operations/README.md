# Transmogrify operations layer

The operations layer of Transmogrify runs your persistent **Oracle**,
long-running **project operators** (each with a repo-backed home that can
switch between first-party apps via `ops/switch.sh`), inexpensive native
**Mailrooms**, approvals, recovery digests and scheduled checks on your own
always-on machine. It is plain files—rules with stable IDs, short docs,
templates, thin skills and POSIX `sh` scripts run by the OS scheduler—and is
distinct from short-lived, exact-owned **worker lanes**
(`scripts/lane.js`, [SKILL.md](../../SKILL.md)). It is not a framework, a
hosted service, a daemon or an agent runtime.

Public `v2.2.0` covers Claude Code and Codex in any seat (kit 0.3.1 imported;
[Changelog](../../CHANGELOG.md)). Optional modules let an adopter enable only
what they need, and installing or upgrading changes no authority, live client
settings, grant policy, hooks or schedules.

The [product contract](../PRODUCT.md) and
[release boundary](../../README.md#design-target-and-release-boundary) define
the broader design target across Claude Code, Codex and Antigravity (including
cross-app native capabilities and fourth-adapter seams). As opt-in source and
contracts (all synthetic/unit-tested only until live acceptance passes):

- **`v2.2.0` additions:** owner opt-in holder-approval envelopes, distinct
  urgent native-steer custody with queue-only coalescing, and concise operator
  notes with send-target aliases, Oracle previews and explicit `ops/mail show`
  lookup ([mailroom](mailroom.md)); lossless citation-based Codex grant
  projection into project `AGENTS.md` and `.codex/config.toml` `[auto_review]`
  (14,336-byte warning, hard 28,672-byte combined instruction cap) with exact
  repeated-restriction factoring, typed lifecycle fields, explicit legacy
  source/provider readers (foreign marker migration remains owner-reviewed),
  weekly consolidation metadata reporting, bounded reads, transient preimage
  cleanup and structured `grants.sh probe` observed-load comparison
  ([grants](grants.md)).
- **`v2.1.0` additions:** registry `agy`/model-family separation, canonical
  mail envelopes, the opt-in [history module](../../modules/history/README.md),
  local [session helpers](file-delivery.md), portable skill sync
  (`ops/skills-sync.py`) and experimental Antigravity grants projection
  (`grants.sh render-agy`). Antigravity remains experimental source and
  contracts, not managed worker or lifecycle parity.

The [four active native requirements](../../README.md#four-active-native-requirements)
and other declared fresh-machine/native acceptance gaps remain open under the
release owner's dated exception.

## Capability routing and replacement target

This is a design target, not implemented specialist routing or new recovery
support. An instance's approved configuration would select any specialist
worker role for authorized defensive work at creation, within the task's
scope. The operator's own model stays unchanged; missing roles or access
follow [K-26](../../kit/KIT.md), without model, provider or billing fallback.

The target carries existing tasks, results, refusal evidence, restrictions
and unresolved operation ownership through a checkpointed replacement.
Unknown outcomes remain unknown; replacement supplies no replay or expanded
scope. A single failure flag is not a permanent usability verdict. Any
diagnostic or recovery still needs its own authorization and evidence.

## Who it is for

A person, or a team of up to about five, who already use coding agents and
want them to behave like a small, accountable team:

- one persistent main session per person, the **Oracle**, that holds
  priorities, approvals and follow-through;
- one persistent **operator** per outcome, each with a home repository that
  holds everything needed to resume it;
- inexpensive native **Mailrooms** that handle cross-app delivery (and, as a
  design target, commissioned native capabilities) without becoming another
  project operator;
- disposable **workers** (cheap read-only headless runs via `ops/worker-run.sh`
  or isolated coding lanes via `scripts/lane.js`), plus an independent
  **reviewer** from another model family;
- a free scheduled **tick** that notices stalls and delivers notes, so no
  expensive session ever polls.

## Three layers

| Layer | Holds |
| --- | --- |
| **Kit** (Transmogrify, public) | [The rules](../../kit/KIT.md) (`K-01`...), [docs](./), [templates](../../ops/templates/), [scripts](../../ops/), [skills](../../skills/). No one's choices or identities |
| **Team** (private repository) | The kit pin, `TEAM.md`, `PROJECTS.tsv`, team adapters ([templates](../../ops/templates/team/)) |
| **Personal** (private) | The Oracle home, operator homes, the machine's profile |

Overlays hold deltas only: a parameter, an added rule, or
`override K-nn: reason`. A few rules are fixed. See
[architecture](architecture.md).

## Defaults worth knowing

- **Claim only what is proven** ([K-10](../../kit/KIT.md)): requested, received,
  working, returned, merged, deployed, accepted.
- **Approvals go through the Oracle** ([K-08](../../kit/KIT.md)); money, trades,
  sending as you, deletes and force-pushes are never relayed
  ([K-03](../../kit/KIT.md)).
- **Cross-model accountability, on by default** ([K-22](../../kit/KIT.md)):
  every week the other model family reviews each operator's last seven
  days (commits, notes, mandate, leftovers), and an operator that moves to
  the other family gets a switch-in audit by the incoming family, which its
  session triages and records before new work. Findings go to the
  operator; a digest goes to the Oracle.
- **Mail is a notification, never authority.** The relay tells a session
  where its new notes are; it never puts note text in front of a model.
- **Mailroom, experimental:** same-app messages can use native channels
  directly; cross-app and script notes prefer the cheapest verified
  model-free watcher, supported CLI queue or cheap bridge turn
  ([K-37](../../kit/KIT.md)). Headless or CLI queue submission is permitted
  where verified and remains distinct from native observation, fetch and
  recipient acceptance. Live restart recovery, under-3-second latency,
  automatic full fast-path restoration, independent native consumption and
  queue absence remain unverified. Canonical `ops/mail` keeps one ordinary ring
  reservation per exact native target plus at most one distinct urgent steer
  ring behind a reserved queue ring where steer is supported (coalescing on
  queue-only transports), settles reservations explicitly, never replays an
  unknown send, enforces concise operator notes with Oracle header previews and
  `ops/mail show` lookup, and offers explicit opt-in holder-approval envelopes
  ([mailroom](mailroom.md#canonical-mail-dispatch-and-claude-relay),
  [concise notes](mailroom.md#concise-canonical-notes-and-explicit-lookup),
  [grants](grants.md#standing-release-authority-and-one-off-approvals)).
- **Opt-in local modules:** local conversation history
  ([modules/history](../../modules/history/README.md)) and session helpers
  ([file delivery](file-delivery.md)) have shipped inactive since `v2.1.0`;
  origin and lane labels in history are evidence about records, not fresh
  authority.
- **Turnkey host:** `install.sh host --apply` sets App Nap, folders, both
  launchd units and both bridge homes, then lists the few in-app steps a
  person must do ([hosts](hosts-and-ci.md#always-on-host)).
- **One active side** ([K-13](../../kit/KIT.md)): one client runs each operator,
  one client holds the Oracle (a lock file); `switch.sh switch` moves an
  operator by a scripted checklist with a verifier, and `operator.sh`
  creates, archives, recovers and changes the model of one the same way
  ([conventions](conventions.md#operator-routines)).
- **Models are decided once**: an operator's model and effort, for both
  clients, are chosen with you at creation; it never changes its own
  ([client capabilities](client-capabilities.md#models)).
- **Codex relay queues by default** for Codex rows with actual thread IDs.
  Set `relay_codex=off` for passive pickup. One live isolated round trip was
  observed on an existing macOS account/machine (versions and limits below);
  resume is not guaranteed. `doorbell_codex=queue` is a separate opt-in,
  still fakes only; live unrun.
- **Agents act as the authorized user** ([K-30](../../kit/KIT.md)): no agent
  or model attribution in commits, pull requests, comments or messages,
  worker lanes included, unless the profile sets `attribution=disclose`.

## Quick start

Prerequisites: macOS (Linux is best effort for the `sh` layer), git, `jq`,
and Claude Code and/or Codex signed in. The operations layer installs with
the rest of Transmogrify, pinned to a release tag (the start prompt, or
`./install.sh` from a tagged checkout; see the [README](../../README.md#install)).
`SKILL_ROOT` is the installed copy, for example
`~/.agents/skills/transmogrify`.

```sh
sh "$SKILL_ROOT/ops/bootstrap.sh"               # guided first run, then a checklist
sh "$SKILL_ROOT/ops/operator.sh" create web     # first operator; models decided now
```

`bootstrap.sh` explains each step, asks only for your choices (client,
Oracle home, timezone, models, the Oracle lock, and writing your grants into
the clients' settings) and does the rest; it ends with the few in-app steps
a person must do, each with its check
([first run](hosts-and-ci.md#first-run)). The same by hand:

```sh
K=$SKILL_ROOT
sh "$K/ops/install.sh" --dry-run oracle ~/ops/oracle    # lists every file
sh "$K/ops/install.sh" oracle ~/ops/oracle              # creates and commits
$EDITOR ~/.config/agent-operations/profile              # replace every CHANGE-ME
sh "$K/ops/install.sh" operator web --owns git@git.example.com:me/app.git
sh "$K/ops/check.sh" home ~/ops/oracle ~/ops/web && sh "$K/ops/status.sh"
sh "$K/ops/install.sh" host --apply                     # App Nap, units, bridges; then in-app steps
```

The profile and state paths keep their 0.3 names
(`~/.config/agent-operations/profile`, `~/.local/state/agent-operations`),
so an existing setup keeps working. Then start and name a session in each
home, and apply each home's `settings/` pattern in your client yourself. The
full walkthrough is
[install and bootstrap](operators-and-repos.md#install-and-bootstrap); a
worked example is [two operators](../../ops/examples/two-operators/README.md);
a second person on their own machine follows [adopting](adopting.md).

Start-to-finish setup: [docs/operations/manual.md](manual.md). Guided
cross-host onboarding for both layers: [docs/ONBOARDING.md](../ONBOARDING.md).

## Reading order

1. [docs/PRODUCT.md](../PRODUCT.md): the product design and acceptance contract.
2. [kit/KIT.md](../../kit/KIT.md): the rules, about ten minutes.
3. [docs/operations/architecture.md](architecture.md): roles, layers, moving
   parts, teams, upgrading from 0.1.x.
4. [docs/operations/operators-and-repos.md](operators-and-repos.md): homes,
   shared repositories, install, backup.
5. As needed: [profiles and integrations](profiles-and-integrations.md),
   [review and release](review-and-release.md),
   [hosts and CI](hosts-and-ci.md),
   [conventions](conventions.md) (two apps, one active side),
   [mailroom](mailroom.md),
   [grants](grants.md) (approvals that follow an operator),
   [adopting](adopting.md) (a second person, their own machine),
   [continuity](continuity.md),
   [file delivery and session helpers](file-delivery.md),
   [history module](../../modules/history/README.md), and the
   [scripts reference](../../ops/README.md).

## What is proven

Highest stage reached for each piece, with the client, version and date.
"Fakes" means the test suite's stand-in CLIs: no network, no model.

| Piece | Status | Evidence |
| --- | --- | --- |
| Test suite | Passes under bash's `sh` and dash, macOS | `test/ops/run.sh`, 2026-11-19 |
| `tick.sh --dry-run`, `status.sh` against a real registry | Proven, macOS | 2026-11-17 |
| Relay to a named Claude Code desktop session | Proven, macOS, Claude Code 2.1.322 | Pointer delivered and confirmed from the event stream, 2026-11-17; recorded stream in `test/ops/fixtures/` |
| `worker-run.sh` on Codex (`NOTHING`, a note, a failure note) | Proven, codex-cli 0.169 | 2026-11-17 |
| `review-run.sh` on Codex | Proven, codex-cli 0.169 | Toy diff, 2026-11-17 |
| Claude `--restricted` delivery run with only `ListAgents`, `SendMessage` | Proven, Claude Code 2.1.322 | 2026-11-17 |
| `worker-run.sh` and `review-run.sh` on Claude | Fakes only | |
| `cross-review.sh` | Switch-in report by a real Codex reviewer, sandboxed; weekly review: fakes only | codex-cli 0.169.0-alpha.11, 2026-11-17 |
| `install.sh` | Fresh isolated HOME with real client binaries for version checks, Oracle + embedded operator install/home checks, and real macOS worktree helper passed; no sign-in | Claude Code 2.1.322, codex-cli 0.169.0-alpha.11.1, 2026-11-18; not a separate clean machine/account |
| `install.sh sync`, `status.sh --drift` | Fakes only (test suite); not yet run against a real two-client setup | |
| launchd units (tick, relay) | Rendered by `install.sh`; loading them is your step | |
| `install.sh host`, `check.sh host` | Test suite with a fake `defaults`; `check.sh host` read-only on a real macOS host | 2026-11-19 |
| `recover-context.sh` digest under 8 KB, current-state block, Codex sources | Test suite; Claude Code hook registration used; Codex trust, `hooks/list` reporting `trusted`, and one digest-quoting `codex exec` run observed on one macOS host; real operator compaction/resume delivery **unverified** | Codex: codex-cli 0.169.1, 2026-11-20 ([client capabilities](client-capabilities.md#operations)); the 10 KB hook-output limit was observed, not documented, 2026-11-19 |
| `bootstrap.sh`, `operator.sh` (create, archive, model, session, recover) | Test suite with fakes; `bootstrap.sh` run live once, guided, in a scratch home on the maintainer host with the real CLIs (host apply declined, in-app steps not walked); no clean account yet | 2026-11-20 |
| **Experimental:** mailroom (ladders, tier telemetry, supervisor, fingerprint and canaries, both tier-1 watchers, unknown-send reconciliation, thread recovery), `switch.sh`, `hygiene.sh`, `install.sh host --apply` | Test suite with fakes; live restart recovery and Claude tier 1 against a real client **unverified** | [Mailroom](mailroom.md#what-is-proven), 2026-11-19 |
| systemd units, Linux hosts | **Untested** | |
| Codex relay delivery | Live isolated kit relay → existing native app thread → recipient acknowledgement, macOS; negative cases use fakes | codex-cli 0.169.0-alpha.11.1, 2026-11-18; queue/resume warning observed before a later recipient turn; not a fresh account/machine |
| **Experimental:** lease, standby redirect, forward, cold takeover, asks ledger ([handoff](handoff.md)) | Test suite; sandboxed end-to-end with both real CLIs, headless, `file-only` registry (validation table in [handoff](handoff.md#per-client-validation)) | Claude Code 2.1.322, codex-cli 0.169.0-alpha.11, 2026-11-17. **Not yet** the live test on a real operator ([docs/operations/testing.md](testing.md)) |
| **Experimental:** switch-in audit gate (`audit=pending` until `lease.sh audit-done` records the committed report) | Lease path end-to-end in the sandbox above, report by a real reviewer; registry path: fakes only | 2026-11-17 |
| **Experimental:** human takeover, `settle`, `unlock` on a terminal | Driven through a pseudo-terminal (`script(1)`) only; a human at a real terminal and the clients' interactive permission prompts are **unverified** | |
| **Experimental:** Claude doorbell | Fakes only; live unrun | See [handoff](handoff.md); ordinary Claude relay proof does not verify the doorbell |
| **Experimental:** Codex doorbell | Fakes only; live unrun | Separate `doorbell_codex=queue` opt-in, default `off`; see [handoff](handoff.md) |
| **New in 2.0:** `grants.sh` (grants file, Claude and Codex renderers, three-state check, switch gate) | Test suite with a fixture settings file and a fake Codex CLI only; never run against a real client config. The Codex mechanism (`[auto_review].policy` replaces the default; `config/read` readback) is from Codex 0.169.1 source and docs, not a live probe | 2026-11-20 |
| `ops/examples/tracker-linear` | **Untested** sketch | |
| **Shipped in 2.1.0 (opt-in source):** registry `agy`/model-family separation, canonical mail envelopes, opt-in `history` module, local session helpers (`for-owner`, `for-owner-guard`, `clock-stamp.sh`, `journal-add`), `skills-sync.py`, `grants.sh render-agy` | Synthetic fixtures and unit tests only | Live native format, hook uptake, restart recovery and all-three acceptance **unverified** ([history](../../modules/history/README.md), [file delivery](file-delivery.md), [grants](grants.md)) |
| **Shipped in 2.2.0 (opt-in source):** opt-in holder-approval envelopes, distinct urgent native-steer custody and queue-only coalescing, concise notes/send aliases/Oracle previews/`ops/mail show`, citation-based Codex grant projection into `AGENTS.md` + `[auto_review]`, exact repeated-restriction factoring, typed lifecycle fields, weekly consolidation report, explicit legacy readers, bounded reads, transient preimage cleanup, `grants.sh probe` | Synthetic fixtures and unit tests only | Fresh native instruction uptake, real grant-covered action admission, fresh-desktop provenance, independent native consumption, queue absence and all-three acceptance **unverified** ([mailroom](mailroom.md), [grants](grants.md), [Changelog](../../CHANGELOG.md)) |
| **Design target:** all-three (Claude Code, Codex, Antigravity) messaging, lifecycle, recovery and cross-app native-capability publication | **Open** | [Product contract](../PRODUCT.md); not claimed from configuration or tests |

## Repository layout

```
kit/KIT.md         the rules, stable IDs
docs/operations/   the operations guides (this folder)
ops/               bootstrap, install, operator, switch, tick, relay, mailroom,
                   mail, worker-run, review-run, cross-review, status, inbox-put,
                   check, drift-check, recover-context, grants, hist,
                   skills-sync.py, for-owner, clock-stamp.sh, journal-add,
                   lib/, units/
ops/templates/     home/, oracle/, team/, packets/, skills/
ops/profiles/      claude-only, codex-only, both, custom
ops/adapters/      CONTRACT.md, none.sh, git-gh.sh
ops/examples/      two-operators/, tracker-linear/, security-auto-ship.md, hooks/
modules/history/   opt-in local archive, SQLite FTS5 index and `hist` CLI
skills/            operator-setup, review-handoff, release-closeout,
                   transmogrify-catch-up, model-bakeoff
test/ops/          sh test suite with fake agent CLIs
```

## Contributing and license

See [CONTRIBUTING.md](contributing.md). [MIT](../../LICENSE-agent-operations). Client products and
linked sources keep their own terms.
