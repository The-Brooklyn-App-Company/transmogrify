# Grants: approvals that follow an operator

An operator that moves between Claude Code and Codex keeps the same standing
approvals. The owner's grants live in one client-neutral file in the Oracle
home; [`ops/grants.sh`](../../ops/grants.sh) renders them into each client's
own approval layer and checks that both sides match. Approvals still go
through the Oracle ([K-08](../../kit/KIT.md)); rendering never creates or
widens a grant.

## The grants file

`operators/GRANTS.md` in the Oracle home (profile key `grants_file`); start
from [the template](../../ops/templates/oracle/GRANTS.md). Its marked sections are:

- **Known Codex baselines** (`<!-- baselines:begin -->`): one table row per
  Codex reviewer policy a person has read: CLI version, policy SHA-256,
  bytes, when it was verified.
- **Codex preamble** (`<!-- preamble:begin -->`): the text rendered once
  per home before the grant clauses; `{key}`, `{name}` and `{home}` come
  from the registry.
- **Antigravity preamble** (optional, `<!-- agy-preamble:begin -->`): the
  owner-supplied preamble rendered once per configured actor home before
  Antigravity grant clauses; `{key}`, `{name}` and `{home}` come from the
  registry. Omit it in two-provider grants files; it is required whenever
  any grant sets `- agy: yes`.
- **Grants** (`<!-- grants:begin -->`): one `### grant: <id>` section each:

| Line | Meaning |
| --- | --- |
| `- title:` | The name; the Claude entry starts with it |
| `- actors:` | `oracle`, `operators` (every non-Oracle registry key) or registry keys, comma-separated |
| `- codex:` | `yes`, or `no (reason)` for a grant that has no Codex form |
| `- agy:` | Optional. `yes`, or `no (reason)` for Antigravity projection (omit in legacy two-provider files; never inferred from Claude or Codex clauses) |
| `- kind:` | `general` or `one-off`; new grants require explicit lifecycle metadata |
| `- expires:` | `standing` or a real `YYYY-MM-DD`; a one-off expires at most 14 days after its newest words date |
| `- why-new-id:` | Explain why an existing general grant cannot absorb a new category; required for new IDs before rendering |
| `- words:` | `date \| provenance \| the owner's verbatim words`; one or more. Each quote must appear verbatim in the Claude text |
| `Allowed:`, `Limits:`, `Does NOT cover:` | Canonical operative clauses for typed grants. `[only: key,...]` limits a bullet to those exact actors. New typed grants do not use `@include`; factor shared exclusions into their top-level section |
| `Claude:` | Legacy-only hand-maintained text. Typed grants derive each independent allow entry from the canonical clauses, verbatim owner words and inline shared exclusions |
| `Antigravity:` | Optional `~~~text` fence (required with `agy: yes`, forbidden otherwise) holding explicit owner-supplied Antigravity instruction text; must not contain managed markers or `@[...](...)` includes |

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
  or `~/.claude`), plus a ` [grant:<id>]` tag. For typed grants the text is
  generated from the exact owner quotes and canonical clauses, with actor
  qualifiers retained and shared exclusions repeated inline in each entry.
  No separately maintained Claude wording can override typed clauses. Only tagged
  entries change; an untagged entry byte-identical to a grant's text gains
  its tag; an edited untagged copy is refused for a person to reconcile.
  Every other key and entry stays byte for byte, a transient backup is written first,
  and `--prune` removes tagged entries no longer in the file.
- **Codex:** `grants.sh render-codex --all` writes both:
  1. a managed root `[auto_review]` table into each home's own
     `.codex/config.toml` (the Oracle home's included when a `codex: yes`
     grant names the Oracle; never the user config under `$CODEX_HOME`,
     whose `[projects]` tables take only `trust_level`): `policy` is the
     bundled default reviewer policy verbatim, followed by the preamble, a
     concise citation note stating that verbatim owner quotes remain in the
     canonical grants file, and the citation-only operative clauses (with exact repeated restrictions factored by grant applicability)
     (`Allowed:`, `Limits:`, `Does NOT cover:`) of the live grants that name
     that actor. Full owner quote bodies stay verbatim in `GRANTS.md` (and
     remain validated verbatim in each `Claude:` entry); Codex renders each
     distinct date + provenance citation once per grant in source order
     (`The owner's words (cited): ...`) instead of repeating quote bodies or
     identical citation lines, while keeping every applicable clause,
     `[only: ...]` qualifier, and `@include` / `[no-include]` exclusion
     unchanged. A local policy replaces the default rather than adding to it
     (observed in the Codex 0.169.1 source, 2026-11-19), so the baseline is
     kept whole.
  2. the same operative citation-only grant text inside the managed
     `<!-- GRANTS:BEGIN ... -->` .. `<!-- GRANTS:END -->` block in each
     target home's `AGENTS.md`, preserving every byte outside that block
     (including line endings, fenced blocks, and unmanaged tail) and the
     file mode, with no edits to `$CODEX_HOME` or user/global files.

  Before any target write (including `--all` batches), `render-codex`
  preflights every target's baseline, paths, markers, preimages, and the hard
  UTF-8 instruction budget:
  - **Known baseline:** `model_messages.auto_review.policy` of the
    `codex-auto-review` row in `codex debug models --bundled` must match a
    known baseline hash, and the cached catalog must not carry a different
    policy.
  - **Path, marker, and shadowing safety:** unmanaged `auto_review`
    settings, unmanaged or ambiguous `GRANTS:BEGIN`/`GRANTS:END` markers
    outside fenced code blocks, symlinked targets or `.git`-bounded parent
    directories, paths into `$CODEX_HOME`, unexpected `<home>/AGENTS.override.md`
    shadowing, and registry keys aliasing the same home directory are all
    refused before any write.
  - **Instruction budget:** grant text warns from **14,336 UTF-8 bytes**
    for the existing weekly consolidation pass; there is no separate grant-block
    hard stop. The conservative global + `.git`-bounded
    project instruction chain (`$CODEX_HOME` selection plus each project
    layer from the nearest `.git` root down to the actor home, counting full
    `AGENTS.md` / `AGENTS.override.md` bytes including unmanaged tails and
    counting each position independently even when aliased) must fit within
    **28,672 UTF-8 bytes**. A larger `project_doc_max_bytes` setting does
    not waive this cap.

  After writing `.codex/config.toml`, `codex app-server` `config/read` must
  show the rendered policy coming from that home's `.codex` layer before
  `AGENTS.md` is mutated; otherwise, or on failure or interruption, written
  files are restored and any partial or rollback failure is reported
  honestly without claiming cross-file atomicity or synchronization.
  `--dry-run` and `--out-dir DIR` never touch live homes. Markers, keys and
  tables count only outside TOML strings (or Markdown fenced blocks), and
  text outside managed blocks must survive byte for byte.

  Use `grants.sh check-instructions [--actor KEY | --all] [--findings]` for
  a count-only check of rendered grant text bytes and global+project
  instruction chain bytes across registered homes (no crawling beyond the
  `.git`-bounded ancestor chain and registered homes; never prints policy or
  instruction text).
- **Antigravity (experimental/target):** `grants.sh render-agy (--actor KEY | --all)`
  projects only explicit owner-supplied `Antigravity:` grant text (plus the
  `agy-preamble` and verbatim owner words) into a canonical managed block
  (`<!-- GRANTS:BEGIN ... -->` .. `<!-- GRANTS:END -->`) in each configured
  actor home's `AGENTS.md`. It never reinterprets Claude or Codex clauses as
  universal, never builds a command-string permission classifier or default
  allow/deny policy, and leaves native app auto mode and native permissions
  in charge. Because Antigravity caps each always-on rule file (`AGENTS.md`,
  `.agents/rules/*.md`) at 24,000 bytes truncated on line boundaries,
  `render-agy` enforces a 23,000-byte safe budget: when `AGENTS.md` through
  `GRANTS:END` exceeds 23,000 bytes, the unloaded lines through `GRANTS:END`
  are projected verbatim into `.agents/rules/AGENTS-continued.md` with
  `trigger: always_on` frontmatter and a generic pointer to the remaining
  lines of `AGENTS.md`. `@[...](...)` includes before `GRANTS:END`,
  continuations exceeding 23,000 bytes, symlinks, paths inside `$HOME/.agents`,
  unmanaged `.agents/rules/AGENTS-continued.md` files, and stale preimages
  are all refused before writes. Unmanaged bytes (including line endings and
  fenced blocks) and file modes stay intact; `--dry-run` and `--out-dir DIR`
  never touch live homes.

## Three states

`grants.sh check` checks the two released sides (`claude` and `codex`) by
default (`--side all`); pass `--side agy` explicitly for the experimental
Antigravity projection:

| State | Claude | Codex | Antigravity (experimental/target) |
| --- | --- | --- | --- |
| rendered | the tagged entries match the file | the home's managed `.codex/config.toml` block decodes to the current rendering and its provenance header matches the current actor, policy hash, baseline hash and source hash (the CLI version must be present; a CLI-only difference is not stale); the managed `AGENTS.md` block matches the same operative grant text (with no `<home>/AGENTS.override.md` shadowing), and the hard instruction-chain budget (`<= 28,672` bytes) holds; grant text at 14,336 bytes or more produces a consolidation warning | the home's `AGENTS.md` managed block (and `.agents/rules/AGENTS-continued.md` when needed) match the grants file |
| resolved | the settings parse | `config/read` shows that policy from the home's own `.codex`, the layer is trusted, no managed layer sets `auto_review`, and `configRequirements/read` answers with no managed requirement a person has not checked (profile key `grants_managed_requirements_ok`) | structurally native-loadable within the 23,000-byte safe / 24,000-byte native rule cap (valid UTF-8, no symlinks, no `@[...](...)` includes through `GRANTS:END`, valid `always_on` frontmatter and exact line coverage when continued); **no live Antigravity runtime readback** |
| accepted | a fresh session passed a harmless probe, recorded with `grants.sh accept` | the same, per home | a fresh-session probe recorded with `grants.sh accept agy KEY NOTE` for that projection hash; invalidated by any source or prefix-cap change |

Rendered bytes, structurally native-loadable projection, and actual accepted
native behavior are distinct states. A file check alone does not prove what
a live reviewer loaded: Codex resolves configuration when a session starts,
and a managed policy wins over a local one. On Antigravity, neither hash
equality nor a recorded `accept` row proves native authentication, native
runtime loading, or permission enforcement. Accepted is recorded per
projection hash, so any source change makes the probe pending again.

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

**Holder-approval relay (owner opt-in).** `mail send LANE --holder-approval
--date DATE --action ACTION --target TARGET` reads the owner's exact words
on stdin and publishes one envelope whose whole body is exactly:

~~~text
The owner's words (verbatim):
WORDS
Decision date: DATE
Action: ACTION
Target: TARGET
~~~

No header, footer, filename or preamble is added; `approval_text` in
`ops/lib/mail_cli.py` is the one builder for the sent body and its tests.
It is refused, before any write, unless all of these hold:

- the whole grants file is valid under the one grants grammar (what
  `grants.sh validate` checks) and carries exactly one live `authority`
  grant with `codex: yes` whose actors cover the lane, an operator route
  (never a bridge or standby); the template ships it inactive, below the
  grants markers, and rendering and bootstrap never add it;
- the words appear verbatim in the owner's journal (`x_mail_approval_journal`, default
  `JOURNAL.md`) under a heading carrying DATE, and DATE is not in the future;
  retrieved words alone are not approval;
- the caller is the current Claude Oracle holder: the only Oracle route, the
  keeper session, the existing session record and a stable process ancestry
  from the caller to that process (cooperative, not authentication);
- the lane, the Oracle and `bridge-codex` carry no hold, and the Codex
  Mailroom helper is live for the current bridge generation.

The helper consumes the envelope before any check, rereads route, keeper,
grant, journal, holder process, holds and helper within 120 seconds of
publication, and then runs only `codex queue --thread ADDRESS --message BODY`
with the configured CLI (`AO_MAIL_CODEX_CLI`), no other flags. Ordinary rings
and standby are unchanged. A nonzero exit or timeout is reported as unknown
and never replayed. `published-once` and `codex-queue accepted` mean the file
or queue took it, not that the thread read it or that the receiving client
admitted the action; the item arrives as a queued message on that thread, so
describe it by the label the client shows, never as the owner typing.

Unsupported, with a typed refusal and no substitute route: a Codex or
Antigravity Oracle holder (`approval holder unsupported`), and Claude or
Antigravity target lanes (`approval target unsupported`), because no
verified native exact-body path exists for them in this kit.

## Where it runs

- **Switch refusal:** `switch.sh switch` and `switch.sh verify` call
  `grants.sh check --gate KEY CLIENT` and refuse to route an operator to a
  side that is not rendered and resolved. `grants.sh check --gate KEY agy`
  (and `antigravity`) always refuses until a concrete supported native
  Antigravity readback gate and cross-app acceptance exist; existing switch
  and operator refusals stay intact.
- **Nightly hygiene** reports `grants.sh check --findings`.
- **First run:** `bootstrap.sh` lists the grants check among the steps.

Read commands (`validate`, `check`, `check-instructions`, the gate) and dry
runs create nothing. The released renderers write only Claude settings, each
Codex target home's `.codex/config.toml`, and the managed `GRANTS` block in
each Codex target home's `AGENTS.md`; the experimental `render-agy` writes
only the managed `GRANTS` block in each configured home's `AGENTS.md` and
(when over the 23,000-byte safe budget) `.agents/rules/AGENTS-continued.md`,
only when run explicitly. Approval configuration changes are the owner's
call; nothing in the kit runs a renderer on a schedule.

## Lifecycle and deterministic maintenance

The proposed baseline template groups authority, self-operation, shipping,
spending/sharing, access and Oracle-only stewardship. These are inactive
suggestions until the adopter supplies their own actual approval words,
dates and provenance through the existing consent process. Nothing in the
template supplies authority. `authority` is the explicit holder-relay opt-in
ID; an unrelated category or a mention of that word does not grant relaying.

New typed grants use `kind: general|one-off` and `expires: standing|YYYY-MM-DD`.
A one-off expires no later than 14 calendar days after its newest words date;
impossible dates, missing metadata and extensions beyond that window refuse.
Expired grants leave the live projection, and actual renders print a
journal-ready line without writing any journal. Keep useful evidence in the
canonical source. Prefer adding approval evidence to an existing general
grant; a genuinely new ID needs `why-new-id` before any render. The previous
ID baseline is the last bounded report record in the existing `grants.log`.
Without a prior baseline every new typed ID needs the explanation.

A top-level `## Shared exclusions` section uses `<!-- exclusions:begin -->`
and `<!-- exclusions:end -->` around exact bullet text. Optional
`[only: key,...]` prefixes apply only to those registry keys. Codex and
Antigravity render the applicable shared list once after their preamble;
Claude repeats it inside each independent tagged allow entry. Grant-specific
exclusions remain in that grant. Legacy untyped `never`, hand-written
Claude entries and `@include` remain readable to avoid silently changing
older sources, but the report flags them as migration-needed. They are not
the new lifecycle format.

`grants.sh report` is deterministic and read-only: counts, IDs, hashes and
bounded sizes, without quotes, clause bodies, config text or private paths.
It reports grant and planned global/project instruction bytes, own AGENTS
bytes, current-state and known memory-index sizes, expired grants, new IDs,
exact repeated clauses and shared-exclusion duplication candidates. Exact
matches are review findings, never automatic scope rewrites. Missing
measurements remain unknown. `--record` appends a compact baseline to the
existing log under its writer lock; it refuses unexplained new IDs.
The existing weekly cross-review path retains one report and error outcome
in its existing weekly directory and points to it from the digest. There is
no new scheduler, model, monitor or notification path.

### Explicit legacy source compatibility

The default `grants_source_format=canonical` requires explicit expiry metadata.
An owner migrating an existing untyped standing-grant source can set
`grants_source_format=legacy-standing` in the existing profile. Only an
untyped grant with no expiry receives its historical standing duration;
finite expiries, actor restrictions and all other validation remain intact.
Typed grants still require their lifecycle metadata. The report marks these
legacy entries as migration-needed; parsing them does not establish native
acceptance or adopt an unrelated producer's managed file markers.

If that source uses `{providers}` or `{data_limits}`, configure
`grants_providers_source` as the existing owner-maintained provider file.
Its `providers` and `data-limits` marker blocks must each contain one text
line, optionally in a `~~~text` fence. Missing, repeated or ambiguous blocks
refuse. No provider or customer scope is hardcoded in the kit. Both the
renderer and holder grant reader use these same explicit profile choices.
The optional fifth baseline column remains provenance metadata; accepting
its syntax does not prove the current CLI binary hash.

## Fresh load result and acceptance

`grants.sh probe --actor KEY` prints a prompt for an already-authorized fresh
Codex session. It does not start a model or lifecycle operation. The session
must answer from its actual trusted injected instructions, without reading
files: ordered grant IDs, the final grant ID, its last applicable exclusion
(or the final shared exclusion if it has no specific one), and the generated
source digest. Hook-injected final lines are not grant-tail evidence.

Preserve the real result as a bounded JSON object with `grant_ids`,
`final_grant_id`, `final_exclusion` and `source_sha256`. Then run:

```sh
ops/grants.sh probe --actor example --result /path/to/observed-result.json
ops/grants.sh probe --actor example --result /path/to/observed-result.json \
  --record --startup-kind fresh-desktop --startup-id OBSERVED-NATIVE-ID
ops/grants.sh check --side codex --actor example --require-accepted
```

Recording compares the exact current source result, requires rendered and
resolved policy, and uses the existing `GRANTS-ACCEPTED.tsv` ledger. Startup
provenance is the caller's recorded observation, not process authentication.
Use `fresh-cli` for a genuinely new CLI process and `fresh-desktop` only for
an observed new native desktop startup. The tool cannot infer either from
a matching file, compaction, resumed chat, route row or supplied JSON.
No existing chat should claim fresh uptake merely because it can read the
new source. Free-form older receipts remain evidence; do not parse a prose
answer with loose matching or silently upgrade it into structured proof.

This comparison proves instruction-load observations, not approval admission
or complete provider parity. A real, already-needed grant-covered action
must still provide its actual admission and result for the release acceptance
packet. The recording command is not that action. No arbitrary dummy action,
provider workaround or fabricated native origin is authorized. A changed
source digest invalidates the projected policy hash even when its citation
headings stay identical. `check --require-accepted` makes a pending probe a
nonzero result; ordinary rendered/resolved checks and the existing switch
gate retain their documented meanings.

## Generated backup lifecycle

A renderer keeps at most one new transient preimage at `*.bak-current-grants`.
It creates it exclusively and refuses to overwrite an unknown leftover.
After the exact requested file/readback consistency checks pass, it removes
only that call's unchanged preimage; it restores on a failed write/readback
where the destination still matches its own output. A `--no-readback` render
checks disk consistency only and never claims native resolution or acceptance.
An interrupted or externally changed artifact remains for owner diagnosis.
Historical backups are never glob-deleted or adopted as newly owned files;
clean them only through the authorized owner procedure. Native acceptance is
separate from transient file recovery.
