# Transmogrify

Work directly in first-party AI desktop and mobile apps and move project
orchestration between them without losing context, approved scope, tasks or
unfinished work.

Transmogrify gives a solo builder or small team (up to about five people)
**one primary Oracle** that holds your priorities, approvals and
follow-through, long-running **project operators** with repo-backed homes that
can switch between apps, inexpensive native **Mailrooms**, and short-lived
disposable **workers**. Everything runs locally on hardware you control—no
hosted service, no extra account, no daemon you trust with credentials, and no
stored secrets.

Two layers ship in one install, with modular adoption so you only enable what
you need:

- **Operations** (`ops/`, `kit/`, `docs/operations/`, `skills/`; POSIX `sh`,
  `jq`, system Python): rules with stable IDs ([kit/KIT.md](kit/KIT.md)),
  persistent Oracle and operator homes, cross-app switches (`ops/switch.sh`),
  approvals rendering, recovery digests, scheduled checks, and the
  experimental Mailroom.
- **Workers** (`scripts/`, `SKILL.md`, `docs/`; Node.js): disposable,
  exact-owned **worker lanes** in isolated repository clones (`lane.js`), with
  durable operation journals and "never replay an unknown outcome". Moving an operator between apps is a switch; worker lanes are disposable.
- **Optional modules:** adopt worker lanes alone, operations rules and homes
  alone, experimental Mailroom or grants rendering, or opt-in local modules
  such as conversation history ([modules/history](modules/history/README.md))
  and local session helpers ([file delivery and session helpers](docs/operations/file-delivery.md))
  without activating everything at once.

> **Status: 2.2.2.** Public `v2.2.2` supports Claude Code and Codex worker
> lanes. The workers layer carries measured receipts; much of the operations
> layer, along with the `v2.1.0` and `v2.2.0` opt-in source additions, is
> proven only against test-suite fakes or synthetic fixtures. Antigravity and
> all-three native acceptance remain open, including the
> [four active native requirements](#four-active-native-requirements). See the
> [support matrix](#support-matrix) and
> [What is proven](docs/operations/README.md#what-is-proven).

## Design target and release boundary

Transmogrify separates its **design target** from what a release has actually
proven ([Product contract](docs/PRODUCT.md)):

- **Released (`v2.2.0`, two clients):** Claude Code and Codex worker lanes,
  operations core, and experimental two-client mailroom, leases and grants as
  recorded in the [support matrix](#support-matrix). Installing or upgrading
  changes no authority, live client settings, grant policy, hooks or schedules.
- **Shipped in `v2.2.0` as opt-in source and contracts (synthetic evidence
  only):** opt-in holder-approval envelopes over native helper delivery,
  distinct urgent native-steer custody with queue-only coalescing, and concise
  operator notes with send-target aliases, Oracle header previews and explicit
  full-note lookup ([Mailroom](docs/operations/mailroom.md)); lossless
  citation-based Codex grant projection into project instructions and reviewer
  policy (14,336-byte warning, hard 28,672-byte combined instruction cap) with
  exact repeated-restriction factoring, typed lifecycle fields, explicit legacy
  source/provider readers (foreign producer markers refused; migration remains
  owner-reviewed),
  weekly metadata consolidation reporting, bounded reads, transient preimage
  cleanup and structured observed-load comparison
  ([Grants](docs/operations/grants.md)).
- **Shipped in `v2.1.0` as opt-in source and contracts (synthetic evidence
  only):** registry `agy` client support and model-family vs client
  distinction, canonical mail note envelopes (`inbox-put.sh --from`), the
  opt-in local history module (`modules/history/`), optional local session
  helpers (`for-owner`, `for-owner-guard`, `clock-stamp.sh`, `journal-add`),
  portable skill manifest sync (`skills-sync.py`), and experimental
  Antigravity grants projection (`grants.sh render-agy`). Neither the `v2.1.0`
  nor `v2.2.0` additions widen managed worker-lane or lifecycle parity beyond
  Claude Code and Codex, or establish live native acceptance.
- **Open acceptance (target):** live all-three-client (Claude Code, Codex,
  Antigravity) messaging, lifecycle, recovery and cross-app native-capability
  publication journeys, plus fresh-machine onboarding, live mailroom restart
  recovery, real-config grants probes, fresh desktop/CLI instruction uptake and
  real grant-covered action admission. Tests, configuration and source
  contracts do not prove under-3-second latency, automatic full recovery,
  all-three acceptance, fresh desktop or action admission, independent native
  consumption, or native queue absence ([K-10](kit/KIT.md)).

### Four active native requirements

`v2.2.0` continues under the existing release-owner exception
([Roadmap](ROADMAP.md#release-gate-and-recorded-exceptions)) with these four
native requirements still open. They are actively worked, not permanent
limits:

1. Waking a closed Claude Mailroom.
2. Creating and recovering Antigravity operators.
3. Mailroom-run cross-provider publishing.
4. Proven instruction uptake on a genuine fresh start.

**Three ownership layers:** the public **Kit** (this package) holds reusable
rules, scripts, templates and synthetic fixtures; an optional private **Team**
repository pins a kit tag and holds shared conventions (`TEAM.md`,
`PROJECTS.tsv`); your private **Personal** layer holds your Oracle home,
operator homes, grants, machine profile and local state. Nothing here depends
on any maintainer machine or private infrastructure.

## How it works

The full design and acceptance contract lives in
[docs/PRODUCT.md](docs/PRODUCT.md); the implemented operations mechanics live
in [Architecture](docs/operations/architecture.md) and
[Mailroom](docs/operations/mailroom.md).

- **Native conversation first, cheap delivery by default:** same-app messages
  can bypass the Mailroom and use native channels directly (Claude Code
  `SendMessage`, Codex `send_message_to_thread`). Across apps—or from hooks
  and timers—one durable mail interface prefers the cheapest verified
  model-free watcher, supported CLI queue, or inexpensive native-Mailroom turn
  available. Watching consumes no idle model turns, and a Mailroom supplies a
  needed native capability without becoming another project operator. Supported
  CLI queues are permitted as a fast path or fallback where verified (there is
  no blanket ban on CLI queues), while keeping queue submission distinct from
  native observation, fetch and recipient acceptance.
- **Near-real-time target, bounded degradation and automatic restoration
  (design target, unverified live):** the design target is pickup within three
  seconds on a healthy path (or the earliest supported boundary for a busy
  recipient), bounded fallback pickup when a faster path fails, automatic
  restoration of the fast path once healthy, and an explicit alarm and owner
  when a capability cannot recover ([K-37](kit/KIT.md),
  [Product contract](docs/PRODUCT.md#the-experience)). Neither under-3-second
  latency nor automatic full recovery is proven live.
- **Coalescing, concise notes and lookup (shipped source, synthetic
  evidence):** the canonical mail dispatcher (`ops/mail dispatch`) keeps one
  ordinary ring reservation per exact native target across fetch epochs,
  restarts and lanes, plus at most one distinct urgent `steer` ring behind a
  reserved queue ring on steer-capable providers without releasing, replacing
  or replaying the queue ring; later notes coalesce while a steer ring is
  reserved, and queue-only transports (including Antigravity file transport)
  coalesce urgent notes on the single queue reservation with a shorter alarm
  lease. A reservation ends only by the target's exact `ops/mail next --ring N`
  fetch, a proven not-sent refusal before any write, or a committed route
  transition (released, never "consumed"); an elapsed lease alarms but frees
  nothing. That exact cooperative fetch is not a provider-consumed receipt,
  native queue/UI absence remains unproved, and unknown sends are never
  replayed ([K-28](kit/KIT.md),
  [Mailroom](docs/operations/mailroom.md#canonical-mail-dispatch-and-claude-relay),
  [Protocol](docs/PROTOCOL.md)). Operator mail also supports send-target
  aliases, a 1,200-byte concise note format, three-line Oracle header previews
  and bounded explicit full-note lookup (`ops/mail show`;
  [Concise canonical notes](docs/operations/mailroom.md#concise-canonical-notes-and-explicit-lookup)).
- **Supported lifecycle and approvals:** operators are created, assigned
  per-client models chosen with you at creation and never silently substituted
  ([K-26](kit/KIT.md)), recovered, archived and switched across apps via
  verifier-backed scripts (`bootstrap.sh`, `operator.sh`, `switch.sh`;
  [Conventions](docs/operations/conventions.md)). Standing approvals flow
  through the Oracle ([K-08](kit/KIT.md)) from one canonical grants file into
  each client's approval layer, including citation-based Codex projection into
  project instructions and reviewer policy with typed lifecycle fields,
  explicit legacy source/provider readers, weekly consolidation reporting,
  structured observed-load comparison and owner opt-in holder-approval
  envelopes ([Grants](docs/operations/grants.md)); money, trades, sending as
  you, deletes and force-pushes are never relayed ([K-03](kit/KIT.md)). Worker
  lanes run through `scripts/lane.js` in isolated clones with durable journals
  and harvest-before-retire custody ([SKILL.md](SKILL.md)).
- **History as accurate evidence, not authority:** the opt-in local
  [history module](modules/history/README.md) (shipped in `v2.1.0`, inactive
  until installed and configured) archives local transcripts and canonical mail for
  bounded exact-source lookup. Origin and lane labels are evidence about
  records, never fresh authentication or approval authority; recovery loads a
  bounded current-state digest and retrieves more on demand
  ([Continuity](docs/operations/continuity.md)).
- **Provider-native capabilities and new-adapter boundaries (target):**
  cross-app native capabilities—starting with publishing or updating a Claude
  artifact through the Claude Mailroom or a ChatGPT Site through the Codex
  Mailroom—reuse the same existing mail request/result interface, commissioned
  approval scope and served readback instead of building per-platform
  messaging services ([Product contract](docs/PRODUCT.md#native-capabilities-through-mailrooms)).
  Adding a fourth provider adapter reuses the existing seams and must supply
  verified evidence across seven responsibilities—native identity/role/home/model,
  submission/queue/steer with unknown custody, observation/wake/health with
  fallback and fast-path restoration, lifecycle, separated policy states
  (rendered, resolved, admitted), history/recovery, and native capabilities—returning
  typed gaps where unsupported
  ([Shared core and provider boundaries](docs/PRODUCT.md#shared-core-and-provider-boundaries)).

## Install

Paste one line into Claude Code or Codex (the ChatGPT desktop app):

```text
Fetch https://transmogrify.sh/start and follow its instructions.
```

CI generates `/start` from one exact published release commit, refuses to
install without that pin and never falls back to a branch.

From a source checkout instead, pinned to a release tag:

```bash
git clone https://github.com/The-Brooklyn-App-Company/transmogrify.git
cd transmogrify
git checkout v2.2.2          # a release tag, never a branch
npm ci --ignore-scripts
./install.sh --dry-run
./install.sh
```

`./install.sh` copies both layers to `~/.claude/skills/transmogrify` and
`~/.agents/skills/transmogrify`, backs up recognized prior installs, and
refuses unrelated occupied targets or unsafe parents (`--target codex|claude`
installs one host; the package is not published to npm). Upgrades, rollback
and removal: [Troubleshooting](docs/TROUBLESHOOTING.md#installation-and-upgrades).

### Requirements

- **Operations layer:** macOS (launchd units, desktop apps). Linux is best
  effort for the `sh` layer (CI runs the suite on Ubuntu; no live Linux host
  yet). Windows is not supported. Needs Git, `jq`, system Python
  (`/usr/bin/python3`), and signed-in Claude Code and/or Codex.
- **Worker lanes:** [Node.js](https://nodejs.org/en/download) 20+, Bash, `ps`
  and `lsof`; Codex CLI/app-server `0.151.0` or newer; for Claude lanes, Apple
  Silicon macOS and Claude Code CLI `2.1.258` or newer. Compatibility is a
  measured minimum plus probes with no maximum version; the optional
  private archive step separately pins the exact CLI hash and Claude Desktop build
  ([Claude compatibility](docs/CLAUDE-CODE.md#compatibility-receipts)). Live
  streaming in the ChatGPT app also requires an exact app build verified for
  relay attachment and thread resume (none passes yet).

### First run

Run the setup doctor first. It checks compatibility and may initialize local
registry and compatibility receipts or clean up obsolete attachment settings.
Then follow only the layers you want, one consented step at a time:

```bash
export SKILL_ROOT="$HOME/.agents/skills/transmogrify"   # Claude-only: $HOME/.claude/skills/transmogrify
export REPO_ROOT=/absolute/path/to/repository
node "$SKILL_ROOT/scripts/doctor.js" --repo-root "$REPO_ROOT" --target all --operations --explain
node "$SKILL_ROOT/scripts/setup.js" --repo-root "$REPO_ROOT"   # worker lanes (optional)
sh "$SKILL_ROOT/ops/bootstrap.sh"                               # operations layer (optional)
```

Walkthroughs: [Onboarding](docs/ONBOARDING.md) (doctor, host detection and
guided setup), [First run](docs/operations/hosts-and-ci.md#first-run) and the
[Setup manual](docs/operations/manual.md) (Oracle, operators, Mailrooms,
grants, recovery hooks), [Examples](examples/README.md) and
[SKILL.md](SKILL.md) (running a worker lane), and
[Adopting on a second machine](docs/operations/adopting.md) (joining a team).

## Support matrix

Dated receipts; anything not listed is unverified.

| Piece | Status | Evidence |
| --- | --- | --- |
| Codex worker lanes (from Codex or Claude Code) | Supported | App-server `0.151.0` or newer, measured by the doctor; CI on macOS and Linux |
| Claude Code worker lanes (from Codex or Claude Code) | Supported, Apple Silicon macOS | CLI `2.1.258` or newer; live-verified on Desktop and Claude for iOS `1.260828.1`, 2026-09-09 |
| Codex lanes live in the ChatGPT desktop app | Conditional: no verified build | `26.901.51231` and `26.903.61454` fail to resume threads on the relay path; owner records a passing build via `desktop-attach.js persist --authorize --verified-build <version> <build>` ([Protocol](docs/PROTOCOL.md#native-app-visibility)) |
| Codex lanes on mobile | Measured | ChatGPT for iOS `1.2026.230`, 2026-09-09 |
| Relay to a named Claude Code desktop session | Proven, macOS | Claude Code 2.1.322, 2026-11-17 |
| Relay to an existing Codex thread | One live isolated round trip, macOS | codex-cli 0.169, 2026-11-18; exit 0 is queue submission only, resume not guaranteed |
| Mailroom ladders, supervisor, restart recovery | Experimental; fakes only | Test suite with fakes; live restart recovery **unverified**, 2026-11-19 |
| Grants renderers (Claude Code, Codex) | Test suite only | Fixture settings and fake Codex CLI; never run against real client config, 2026-11-20 |
| First run (`bootstrap.sh`), operator routines, switches | Test suite + partial scratch run | Test suite with fakes; one live guided scratch-home run on maintainer host (host apply declined, in-app steps not walked); no clean account yet, 2026-11-20 |
| macOS host setup (`install.sh host`) / Linux `sh` layer | macOS test + read-only check; Linux best effort | macOS read-only host check, 2026-11-19; Linux CI suite only, systemd units untested |
| 2.1.0 source additions (registry `agy`/family distinction, canonical mail envelopes and per-target dispatch, Claude relay commissions, `version 4`/`5` Mailroom lifecycle, `ops/mail capability`, effort forwarding, opt-in `history` module, local session helpers, `skills-sync.py`, Antigravity grants projection) | Shipped in `v2.1.0`, opt-in source and contracts | Synthetic fixtures and unit tests only; live native acceptance **unverified** ([Changelog](CHANGELOG.md)) |
| 2.2.0 source additions (opt-in holder-approval envelopes, distinct urgent native-steer custody and queue-only coalescing, concise notes/send aliases/Oracle previews/`ops/mail show`, citation-based Codex grant projection into `AGENTS.md` + `[auto_review]`, exact repeated-restriction factoring, typed lifecycle fields, weekly consolidation report, explicit legacy readers, bounded reads, transient preimage cleanup, `grants.sh probe`) | Shipped in `v2.2.0`, opt-in source and contracts | Synthetic fixtures and unit tests only; live native uptake, real action admission, independent consumption, queue absence and all-three acceptance **unverified** ([Mailroom](docs/operations/mailroom.md), [Grants](docs/operations/grants.md), [Changelog](CHANGELOG.md)) |
| Antigravity and all-three messaging, lifecycle, recovery, and native-capability publication | Design target | Live acceptance **open**, including the [four active native requirements](#four-active-native-requirements) ([Product contract](docs/PRODUCT.md), [Roadmap](ROADMAP.md)) |

Full proof tables: [What is proven](docs/operations/README.md#what-is-proven),
[Protocol contract](docs/PROTOCOL.md) and
[Claude Code integration](docs/CLAUDE-CODE.md).

## Security and custody limits

- **Local control planes only:** the Codex runtime listens on loopback or a
  Unix socket without authentication; any program running as your OS user can
  connect.
- **Opt-in undocumented interfaces:** Claude tier 1 reads a warm session's
  peer key in memory only, never logs it, sends only mailroom rings, and has a
  kill switch; the Codex watcher uses the app's bundled tool server from the
  bridge chat. Either can break on a client update; slower tiers are bounded
  fallbacks, and live restart recovery remains unverified.
- **Exact worker ownership and no blind replay:** every worker-lane mutation
  is journaled before dispatch and confirmed by exact receipt; nothing adopts
  a session by name, removes an unharvested or dirty seat, or replays an
  unknown outcome.
- **Grants write boundary:** released renderers write only tagged entries in
  Claude Code's `autoMode.allow`, one managed `[auto_review]` block in each
  home's `.codex/config.toml`, and one managed `GRANTS` block in each Codex
  target home's `AGENTS.md` (never user `$CODEX_HOME` config). They preflight
  batches against the 14,336-byte warning and hard 28,672-byte combined
  instruction cap, preserve foreign bytes and file modes, refuse unmanaged or
  foreign producer markers (marker migration is owner-reviewed), remove only
  their own verified transient preimage, and read Codex back through
  `config/read` ([Grants](docs/operations/grants.md#rendering)).
- **Notes and history are data, never authority** ([K-01](kit/KIT.md)):
  relayed pointers name archived files and never inject note text; opt-in
  holder-approval envelopes require explicit owner opt-in and never prove human
  origin or action admission; retrieved history never grants approval.
- **Credentials and attribution:** no secrets are stored ([K-05](kit/KIT.md));
  optional Claude private archival reads one named Keychain item only during
  explicitly authorized retirement and never prints it. Agents act as the
  authorized user by default ([K-30](kit/KIT.md)); set `attribution=disclose`
  to opt in.

Report vulnerabilities privately through [SECURITY.md](SECURITY.md).

## Documentation

For repository checks, use the short private scratch-directory setup in
[Contributing: Verification](CONTRIBUTING.md#verification); it keeps socket,
Git-boundary and permission fixtures representative.

Follow the path that matches what you need:

- **Start here:** [Product contract](docs/PRODUCT.md) ·
  [Onboarding](docs/ONBOARDING.md) · [Setup manual](docs/operations/manual.md) ·
  [Adopting on a second machine](docs/operations/adopting.md) ·
  [Examples](examples/README.md)
- **Operations layer:** [Overview & proof table](docs/operations/README.md) ·
  [Kit rules](kit/KIT.md) · [Architecture](docs/operations/architecture.md) ·
  [Operators and repos](docs/operations/operators-and-repos.md) ·
  [Conventions](docs/operations/conventions.md) ·
  [Mailroom](docs/operations/mailroom.md) · [Grants](docs/operations/grants.md) ·
  [Hosts and CI](docs/operations/hosts-and-ci.md) ·
  [Client capabilities](docs/operations/client-capabilities.md) ·
  [Review and release](docs/operations/review-and-release.md) ·
  [Continuity](docs/operations/continuity.md) ·
  [File delivery & session helpers](docs/operations/file-delivery.md) ·
  [Testing](docs/operations/testing.md) · [Scripts reference](ops/README.md) ·
  [History module](modules/history/README.md)
- **Workers layer:** [SKILL.md](SKILL.md) · [Protocol contract](docs/PROTOCOL.md) ·
  [Claude Code integration](docs/CLAUDE-CODE.md) ·
  [Execution profiles](docs/EXECUTION-PROFILES.md) ·
  [Dispatch and parent notification](docs/DISPATCH.md) ·
  [Child notifications](docs/NOTIFICATIONS.md) ·
  [Output contract](docs/OUTPUT.md) · [Troubleshooting](docs/TROUBLESHOOTING.md)
- **Project:** [Skill index](skills/README.md) · [Roadmap](ROADMAP.md) ·
  [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) ·
  [Code of Conduct](CODE_OF_CONDUCT.md) · [Security](SECURITY.md) ·
  [Website source](https://github.com/The-Brooklyn-App-Company/transmogrify/blob/main/site/README.md)

Questions go to
[GitHub Discussions](https://github.com/The-Brooklyn-App-Company/transmogrify/discussions)
and reproducible defects to
[GitHub Issues](https://github.com/The-Brooklyn-App-Company/transmogrify/issues).
Never post credentials, transcripts, session identifiers or exploit details
publicly.

## License

MIT. The workers layer is under [LICENSE](LICENSE); the operations layer,
imported from Agent Operations, keeps its own notice in
[LICENSE-agent-operations](LICENSE-agent-operations).
