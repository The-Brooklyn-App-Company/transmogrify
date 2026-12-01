# Grants: approvals that follow an operator

An operator that moves between Claude Code and Codex keeps the same standing
approvals. The owner's grants live in one client-neutral file in the Oracle
home; [`ops/grants.sh`](../../ops/grants.sh) renders them into each client's
own approval layer and checks that both supported renderers match.
Antigravity transport support has a separate
[activation boundary](#antigravity-boundary). Approvals still go through
the Oracle ([K-08](../../kit/KIT.md)); rendering never creates or
widens a grant.

## The grants file

`operators/GRANTS.md` in the Oracle home (profile key `grants_file`); start
from [the template](../../ops/templates/oracle/GRANTS.md). It has three
marked blocks:

- **Known Codex baselines** (`<!-- baselines:begin -->`): one table row per
  Codex reviewer policy a person has read: CLI version, policy SHA-256,
  bytes, when it was verified.
- **Codex preamble** (`<!-- preamble:begin -->`): the text rendered once
  per home before the grant clauses; `{key}`, `{name}` and `{home}` come
  from the registry.
- **Grants** (`<!-- grants:begin -->`): one `### grant: <id>` section each:

| Line | Meaning |
| --- | --- |
| `- title:` | The name; the Claude entry starts with it |
| `- actors:` | `oracle`, `operators` (every non-Oracle registry key) or registry keys, comma-separated |
| `- codex:` | `yes`, or `no (reason)` for a grant that has no Codex form |
| `- expires:` | `YYYY-MM-DD` or `never`; an expired grant stops rendering |
| `- words:` | `date \| provenance \| the owner's verbatim words`; one or more. Each quote must appear verbatim in the Claude text |
| `Allowed:`, `Limits:`, `Does NOT cover:` | Bullet lists for the Codex reviewer (required with `codex: yes`). `[only: key,...]` limits a bullet to those actors; `@include <id>` repeats that grant's Does-NOT-cover list, except bullets marked `[no-include]` |
| `Claude:` | A `~~~text` fence holding the one-line `autoMode.allow` entry, as the owner approved it |

The Codex clauses restate the Claude text for the Codex reviewer and may
only be narrower where Codex lacks a Claude mechanism (a Claude session id
is not a Codex identity). A worked, fictional example is
[the source fixture](https://github.com/The-Brooklyn-App-Company/transmogrify/blob/main/test/ops/fixtures/GRANTS.example.md).

## Rendering

The renderers write client settings, so the first run asks before it runs
them: `bootstrap.sh` shows both dry runs and writes only on a yes at the
terminal or an explicit `--yes` (running without a terminal is not
consent). Afterwards, re-render by hand whenever the grants file changes.

- **Claude Code:** `grants.sh render-claude` writes one `autoMode.allow`
  entry per live grant into the settings file (profile key
  `grants_claude_settings`; default `settings.json` in `CLAUDE_CONFIG_DIR`
  or `~/.claude`), the Claude text plus a ` [grant:<id>]` tag. Only tagged
  entries change; an untagged entry byte-identical to a grant's text gains
  its tag; an edited untagged copy is refused for a person to reconcile.
  Every other key and entry stays byte for byte, a backup is written first,
  and `--prune` removes tagged entries no longer in the file.
- **Codex:** `grants.sh render-codex --all` writes a managed root
  `[auto_review]` table into each home's own `.codex/config.toml`, the
  Oracle home's included when a `codex: yes` grant names the Oracle (never
  the user config, whose `[projects]` tables take only `trust_level`):
  `policy` is the bundled default reviewer policy verbatim, then the
  preamble and the clauses of the grants that name that actor. A local
  policy replaces the default rather than adding to it (observed in the
  Codex 0.169.1 source, 2026-11-19), so the baseline is kept whole. The
  baseline is `model_messages.auto_review.policy` of the `codex-auto-review`
  row in `codex debug models --bundled`; rendering refuses unless its hash
  is a known baseline, and refuses when the cached catalog carries a
  different policy. An unmanaged `auto_review` setting, a symlinked
  `.codex` or a path into the Codex user folder is refused. After writing,
  `codex app-server` `config/read` must show the rendered policy coming
  from that home's `.codex` layer; otherwise, or when the render is
  interrupted, the previous file is restored. Markers, keys and tables count
  only outside TOML strings, and the text outside the managed block must
  survive byte for byte, line endings included.

## Antigravity boundary

The 2.1 candidate adds AGY transport, not native grant-policy parity.
There is no AGY renderer, accepted native policy preset, or supported
readback that proves the effective App approval policy matches the grants
file. With a grants file configured, AGY activation/session changes,
switches and lease/takeover admission stay refused. Keep the existing grants file and current supported
route; removing the file or loosening approval settings is not a setup step.

Installing shared instructions, recording a conversation/model, receiving a
note or returning a result does not transfer account access, permissions or
grant acceptance. Owner-observed App settings and native consent remain
separate evidence. A future parity path needs a supported effective-policy
contract before this guard can change; this release supplies no workaround.

## Three states

`grants.sh check` reports each side:

| State | Claude | Codex |
| --- | --- | --- |
| rendered | the tagged entries match the file | the home's managed block decodes to the current rendering |
| resolved | the settings parse | `config/read` shows that policy from the home's own `.codex`, the layer is trusted, no managed layer sets `auto_review`, and `configRequirements/read` answers with no managed requirement a person has not checked (profile key `grants_managed_requirements_ok`) |
| accepted | a fresh session passed a harmless probe, recorded with `grants.sh accept` | the same, per home |

A file check alone does not prove what a live reviewer loaded: Codex
resolves configuration when a session starts, and a managed policy wins
over a local one. Accepted is recorded per policy hash, so any change makes
the probe pending again.

## Approval routing and client settings

The operator's instruction path is [K-08](../../kit/KIT.md): approval needs
and questions go to the Oracle, where the human's decisions are collected.
A configuration pattern can reduce interactive request categories; it
cannot make that instruction a guarantee about every app dialog. The
[Codex settings example](../../ops/templates/home/settings/README.md#codex)
keeps the workspace sandbox, Auto-review, the generated reviewer policy and
existing rules. It is a manually applied example, not a renderer default or
an installation step.

The three states above describe grant-policy evidence. They do not certify
that all approval categories are non-interactive or that an existing chat
selected a new permission mode. Check the exact chat's effective settings
separately. A direct native-consent requirement remains blocked for the
Oracle to resolve through a supported path; neither a grant nor a Mailroom
relay overrides client policy or the never-relayed limits in
[K-03](../../kit/KIT.md). Application-access and authentication consent stay
separate from release authority.

## Standing release authority and one-off approvals

**Standing release authority** is an explicit opt-in written with its exact
scope and date in `GRANTS.md` or the operator's `MANDATE.md`
([K-07](../../kit/KIT.md)); nothing in the kit auto-grants it or changes
client approval files on its own. For an already approved plan inside that
written scope, production promotion may proceed once independent
cross-family review ([K-19](../../kit/KIT.md)), required checks, staging
verification, and any human-requested product walk
([K-11](../../kit/KIT.md)) are complete, without re-typing consent in each
operator chat ([review and release](review-and-release.md#release)).
Repeating grants remain in one source ([K-14](../../kit/KIT.md)), and exact
scope limits, separate UI, auth, spend, account, destructive and
outbound-send boundaries ([K-03](../../kit/KIT.md),
[K-06](../../kit/KIT.md)), denied-action stop ([K-02](../../kit/KIT.md))
and active holds all stay in force.

**One-off approval delivery** ([K-08](../../kit/KIT.md)). When a single
action falls outside a standing grant, an owner-authorized Oracle may
deliver the human's exact words together with the action, target, exact
revision and clearly labelled Oracle source/date context as the recipient's
own turn text over the existing supported transport, instead of only asking
the recipient to open a note file. Treat this strictly as a delivery
convention:

- It is **not** proof of human origin and does **not** guarantee permission
  acceptance or an automatic bypass. Ordinary API `User` origin is not
  authenticated human input; the receiving client's own policy decides actual
  authorization.
- Never forge roles or origin, rewrite transcript history, mark
  agent-written text as human, disable review, claim automatic approval, or
  retry a refused action over another route ([K-02](../../kit/KIT.md)). If
  the receiving client refuses, report the exact refusal to the Oracle and
  stop; use the supported path only after the stated gap is resolved. Do not
  prescribe having the human re-type consent in the receiving session as the
  universal next step when the owner already provided a standing grant;
  direct human consent may still remain required where client policy or
  [K-03](../../kit/KIT.md) demands it.
- A signed message store is out of scope for this kit. Ordinary relayed
  notes remain pointers-only by default ([mailroom](mailroom.md#one-rule));
  `relay.sh` does not automatically inject approval text.

## Where it runs

- **Switch refusal:** `switch.sh switch` and `switch.sh verify` call
  `grants.sh check --gate KEY CLIENT` and refuse to route an operator to a
  side that is not rendered and resolved.
- **Nightly hygiene** reports `grants.sh check --findings`.
- **First run:** `bootstrap.sh` lists the grants check among the steps.

Read commands (`validate`, `check`, the gate) and dry runs create nothing.
The renderers write only these two files, only when run, and only after a
person adds a baseline they have read. Approval configuration changes are
the owner's call; nothing in the kit runs a renderer on a schedule.
