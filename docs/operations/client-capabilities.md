# Client capabilities

The rules ([kit/KIT.md](../../kit/KIT.md)) say what must happen, in words that
fit the configured clients. This page records each supported operation and
its evidence; a client without a measured counterpart remains a gap. When
a client changes, fix its row here, not the rules.

**Evidence levels.** *Used*: the kit's scripts or tests exercise it.
*Schema*: seen in the client's tool schemas or documentation on the date
given, not exercised by the kit. *Gap*: no supported way; the routine says
so instead of guessing.

## Operations

| Operation | Claude Code | Codex | Evidence (2026-11-19) |
| --- | --- | --- | --- |
| Message a session in the same app | `SendMessage` to the session id | `send_message_to_thread` (no mode: the caller decides steer or queue) | Used (mailroom tier 1 and 2) |
| Model-free delivery to a warm session | The session's local peer socket (opt-in tier 1, [mailroom](mailroom.md)) | The bridge-owned watcher on the app's tool server | Used against fakes; undocumented interfaces |
| Wait for another session's turn to end | A peer message is absorbed at the session's next tool boundary | `wait_threads` (a bounded native completion wait, allowed by [K-23](../../kit/KIT.md); recurring checks stay in scripts) | Schema |
| List and read sessions | The desktop app's session tools | `list_threads`, `read_thread` | Schema; `read_thread` used by the watcher |
| Create a session with its model | Create the session with the model and effort chosen then | `create_thread` with `model` and `thinking` | Schema |
| Change an existing session's model | The app's own model setting | **Gap**: no silent setter or readback; per-message overrides also send a prompt, so the kit never uses them. Create a new thread with the model and switch | Schema |
| Pin, or move to a sidebar section | The desktop app's sidebar tools (pin; section "Inactive Operators") | `move_thread_to_sidebar_section`; read back with `list_threads` | Schema |
| Read files | `Read` | Shell reads | Used |
| Recovery after compaction | `SessionStart` hook, matcher `compact\|resume` | `SessionStart` hook in `~/.codex/hooks.json`, sources `startup\|resume\|compact\|fork`; trusted once in the interactive CLI's `/hooks` (the desktop app's composer has none), recorded in `config.toml` under `[hooks.state."<file>:session_start:..."]` (`trusted_hash`; `enabled` omitted means enabled) and read back with app-server `hooks/list` (`trustStatus`, `currentHash`) | Claude: used; Codex: trust, `hooks/list` reporting `trusted` (codex-cli 0.169.1) and a digest-quoting `codex exec` run observed on one macOS host, 2026-11-20 |
| Recovery output limit | Output over about 10 KB becomes a short preview (observed, not documented) | Guide asks for about 2,500 tokens | The kit's digest is capped at 8000 bytes (about 2,000 tokens) |
| Instructions loaded | `CLAUDE.md` (the kit's imports `AGENTS.md`) at session start | `AGENTS.md` discovered at run start, about 32 KiB combined by default; linked files are not imported | Schema |
| Timed jobs | OS timers; the app's scheduled tasks; session crons (gone with the session) | OS timers; automations: a thread heartbeat or a standalone cron with its own model and effort, inspected with `automation_update` in view mode | Schema; OS timers used |
| Permissions | `permissions` allow, ask, deny in settings | Sandbox mode, approval policy, separate approval reviewer and rules | Existing patterns used; see dated configuration limits below |

## Antigravity operations client

**2.1 candidate, 2026-11-30; installed acceptance pending.** Client `agy`
uses a project file queue within the existing Mailroom. This is an
operations transport, not an additional Node worker-lane provider.

| Operation | Antigravity | Evidence / limit |
| --- | --- | --- |
| Receive queued work | Bound project/workspace/mailbox, exact conversation, immutable request, exclusive started marker and matching terminal receipt | Source and synthetic fixtures; full installed route remains open |
| Same-app native create/send | App-owned helper in its injected native context | Bounded maintainer cases only; no arbitrary busy-target guarantee or unattended-approval claim |
| Active steering, native history, interrupt | Unsupported by the file transport | Refuse; never silently convert a steer into queue |
| Create/select a model and effort | Owner selects a known model and records it in `operator.conf` | No reliable native model-name readback; opaque identifiers and ACKs do not establish a model |
| Switch/activate or take a lease with grants configured | Refused | No AGY grants renderer or supported effective-policy parity readback; see [grants](grants.md#antigravity-boundary) |
| Recover receiver or restart App | Owner restores the exact conversation, re-reads duty/context and re-arms one waiter after reconciling custody | Automatic native context bootstrap/restart and standalone supervisor wake unproven |
| Read back pins, approval mode or compaction hook | Gap | Owner-observed evidence remains distinct from registration/configuration |

File `queued` proves publication. A matching terminal receipt proves the
receiver's reported handling, not native input or human approval. A result
must still be checked against the requested outcome. A supervisor submission
or CLI resume returning zero does not prove owner wake, a new native turn,
or watcher re-arm. Use the [adoption journey](mailroom.md#release-pinned-adoption)
to test the configured host instead of inferring readiness from these rows.

## Approval routing and native consent

[K-08](../../kit/KIT.md) supplies the operator behavior in every client:
needs go to the Oracle. The app still controls its own approval UI and can
require direct human consent. The kit has no universal no-prompt switch.
A Mailroom relay conveys an ask or an authorized answer, not a client
permission override ([grants](grants.md#standing-release-authority-and-one-off-approvals)).

The [Codex configuration example](../../ops/templates/home/settings/README.md#codex)
uses documented granular approval categories with Auto-review and
`workspace-write` (documentation basis, 2026-11-30). One maintainer
CLI `0.171.0-alpha.13` canary read one project's strict configuration and
completed one harmless command with stdin closed. Existing Desktop-chat
adoption and behavior across every dialog category remain **unverified**.
Rejected categories do not become authorized by routing an ask to the Oracle. Existing generated reviewer policy and
command rules remain separate from those category settings. `never`
disables approval requests rather than preserving Auto-review.

Effective settings must be checked for the exact chat; file contents and
app restart alone do not establish them. Computer Use app access can still
need direct human approval. Stop and report such a requirement; do not
trigger a native consent dialog as an operator or substitute another route
following a refusal ([K-02](../../kit/KIT.md)).

## Recovery on both clients

One renderer, `ops/recover-context.sh`, prints the same bounded digest
for the configured client: the read-first order, the rule titles, and the
operator's `## Current state` block of `NOTES.md` (never a tail of the
history). Claude and Codex register it their own way
([settings patterns](../../ops/templates/home/settings/README.md)). A registered
hook is not proof; AGY has no measured automatic hook. Until the live
recovery test passes on a client
([docs/operations/testing.md](testing.md#mailroom-live-acceptance)), the session re-reads
the read-first files itself after every compaction or resume.

## Models

The model and effort of an operator are decided once, at creation, with the
human, for every configured client, and recorded in its `operator.conf`
(`model.<client>`, `effort.<client>`); the profile's `implementer_*` values
are only the defaults offered then. The registry is the one routing source
(which client and session run an operator); `operator.conf` holds the
models. An operator spawns cheaper or stronger subagents as its work needs
but never changes its own model; the one path to change it is
`operator.sh model`, on the human's words ([K-26](../../kit/KIT.md)).

For AGY, record `model.agy` and `effort.agy` from the owner's known selection,
and `family.agy` separately for review/audit policy. Client `agy` describes
the transport; it is not itself a model family. Do not infer family from a
model-name substring or treat a Google-hosted Claude model as an
Anthropic-only data destination. Data-specific provider restrictions stay
with the host's policy, independently of cross-family review eligibility.

## Evidence for app settings

A switch or a routine marks an in-app step with the app's own readback (a
sidebar listing, the model as the app shows it), or with `gap: <why>` where
the row above says there is none. A receipt or an acknowledgement proves
that a message arrived, not that the app is set up
([K-36](../../kit/KIT.md)).
