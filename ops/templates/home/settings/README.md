# Client permission patterns

Placeholders for the human to adapt and apply in each client's own
settings. Agents do not apply these. The kit writes a client's settings
only in the first run and only on the human's yes: the grants and the
Codex recovery hook. A local-commit grant alone never authorizes widening
settings; preserve managed-policy boundaries.

## Local commit authority

Where the owner's recorded grant covers local commits, the operator owns
preparation, the reviewed scoped diff, execution and result readback in its
own lane home and personal work repositories explicitly classified by that
owner's recorded grant. Preserve unrelated work and normal repository gates.
WORK-REPOS or `operator.conf` membership alone is not authority or personal
classification: unknown or shared/company repositories retain their existing
authority and PR/review flow. A local-commit grant does not authorize a push.

Use the current client's supported local approval or elevation path when
the execution harness requires it for that exact covered operation. Do not
ask the Oracle to become the committer for a covered local write. Genuinely
uncovered scope, unavailable capabilities and actual refusals still go to
the Oracle under K-02/K-08; required native human consent stays separate.
The goal is the verified commit, not broadly writable raw `.git` metadata.
This route requires no permission or settings changes. Keep existing
protections, reviewer policy, network limits and denials.
Configuration text never supplies authority (K-01 in `<kit>/kit/KIT.md`).

- **Codex:** use exact-operation native execution approval/elevation with
  Auto-review where configured. An automatic-review rejection stops the
  action; report the rejection to the Oracle, and do not retry by another
  route, weaken policy or ask the Oracle to perform it.
- **Claude Code:** use its configured local permission/review path for the
  same covered operation. Do not add blanket Git allow rules or treat an
  allow rule as a grant.
- **Antigravity:** use its actual native permission workflow only where
  supported. Native policy parity is not assumed; the existing admission
  guard stays intact. Report an unsupported capability instead of copying
  another client's approval policy or claiming parity.

## Claude Code

Applied in the client's settings for this home (for example a local
settings file next to the project). Fill in the paths and commands.

```json
{
  "permissions": {
    "allow": ["Bash(git status:*)", "Bash(git diff:*)", "Bash(<kit-dir>/ops/status.sh:*)"],
    "ask": ["Bash(git push:*)"],
    "deny": ["Bash(git push --force:*)", "Read(<secrets-dir>/**)"]
  }
}
```

### No agent tags (K-30)

Agents act as the user: Claude Code's own commit trailer and pull-request
footer stay off unless the profile sets `attribution=disclose`.
`bootstrap.sh` sets this on your yes; by hand, add to the settings file:

```json
{ "attribution": { "commit": "", "pr": "" }, "includeCoAuthoredBy": false }
```

### Compaction recovery hook

Claude Code cuts SessionStart hook output over about 10 KB to a short
preview, so the kit's hook prints a capped digest (under 8 KB) that orders
the session to read the full files first. Register it for this home:

```json
{
  "hooks": {
    "SessionStart": [
      { "matcher": "compact|resume",
        "hooks": [{ "type": "command", "command": "<kit-dir>/ops/recover-context.sh" }] }
    ]
  }
}
```

On Codex, `bootstrap.sh` writes the hook for you, on your yes, into
`~/.codex/hooks.json` (or `$CODEX_HOME/hooks.json`). Codex also reads hooks
from `[hooks]` in `config.toml` and loads both, with a warning, so keep one;
if yours live in `config.toml`, add the hook there instead:

```json
{
  "hooks": {
    "SessionStart": [
      { "matcher": "startup|resume|compact|fork",
        "hooks": [{ "type": "command", "command": "<kit-dir>/ops/recover-context.sh",
                    "statusMessage": "Loading recovery digest", "timeout": 10 }] }
    ]
  }
}
```

Then trust it once in the interactive Codex CLI (the desktop app has no
`/hooks`): run `codex -C <oracle-home>`, type `/hooks`, choose SessionStart,
Trust, and `/exit`. `bootstrap.sh` asks Codex (`codex app-server`
`hooks/list`) whether the hook is enabled and trusted at its current hash,
and checks with one isolated read-only run that the digest arrives. The
digest stays under about 2,000 tokens. Re-trust after any edit to the file.

### Mailroom home

The Claude Mailroom (the kit's `docs/operations/mailroom.md`) needs `Bash(<kit-dir>/ops/mailroom.sh:*)` (or `Bash(sh <kit-dir>/ops/mailroom.sh:*)`)
in its allow list and nothing else beyond `SendMessage`.

## Codex

The operator's default behavior follows K-08 in `<kit>/kit/KIT.md`:
route approval needs and questions to the Oracle. This instruction does not
control the app's permission UI. The following is a configuration example
for Codex builds supporting granular approval policy and Auto-review, not a
promise that every native prompt is suppressed. The human chooses and
applies it; publishing this pattern installs nothing.

```toml
approval_policy = { granular = { sandbox_approval = true, rules = true, mcp_elicitations = false, request_permissions = false, skill_approval = false } }
approvals_reviewer = "auto_review"
sandbox_mode = "workspace-write"
```

These are top-level keys: place them before any TOML table, including a
managed `[auto_review]` table. Keep these three keys, the generated reviewer
policy and existing command rules. A managed `[auto_review]` policy block
alone does not select Auto-review: `approvals_reviewer` is a separate control.
This project-scoped example uses the existing legacy workspace-write path. If
preflight, approval or the effective execution path is unknown, report setup
as not ready. Keep tool servers that can act outside the home disabled unless
the operator's mandate needs them.

The approval policy leaves sandbox and command-rule requests eligible for
review, while rejecting MCP elicitation, request-permissions and
skill-approval categories. `approvals_reviewer` selects Auto-review
separately. Rejection is a blocked action, not permission to try another
route. `approval_policy = "never"` removes the requests Auto-review needs;
it does not preserve automatic review. Full access, blanket allow rules or
removing existing denials are not part of this pattern.

**Compatibility and proof.** The keys are documented in the
[Codex configuration reference](https://learn.chatgpt.com/docs/config-file/config-reference)
and [Auto-review documentation](https://learn.chatgpt.com/docs/sandboxing/auto-review)
(documentation basis, 2026-11-30). A maintainer canary on CLI
`0.171.0-alpha.13` passed strict configuration validation, supported
`config/read` for one project, and one harmless command with stdin closed.
The existing generated policy and global configuration remained unchanged.
The command's automatic-review decision was not exposed. This measured case
does not establish adoption by existing Desktop chats or suppression of
every native dialog. Check support with the installed client's strict
configuration validation and supported readback before effects; do not
assume an older build accepts it. Project trust, managed requirements, configuration layers
and saved per-chat settings can affect the result. A parsed file, renderer
receipt or app restart does not prove that an existing chat adopted it;
verify that exact chat's effective settings through a supported route.

**Native consent remains separate.** Computer Use app access and other
client requirements can still need the human directly. Stop the action and
report that requirement to the Oracle under K-08; a relay cannot replace
required direct consent or override a refusal. Do not open an app or invoke
a tool just to test whether it prompts. No supported setting suppressing
every human question or native dialog is established here, and this
pattern defines no `request_user_input` configuration key.

## Antigravity (experimental projection limits)

Antigravity support in the public package is experimental/target until
actual cross-app acceptance. Existing switch and admission refusals stay
intact.

- **Always-on instruction cap:** Antigravity caps each rule file
  (`AGENTS.md`, `.agents/rules/*.md`) at 24,000 bytes after `@[label](path)`
  includes, truncated on line boundaries. `ops/grants.sh render-agy` uses a
  23,000-byte safe budget: when `AGENTS.md` through `<!-- GRANTS:END -->`
  crosses 23,000 bytes, it projects the unloaded lines verbatim into one
  always-on rule file (`.agents/rules/AGENTS-continued.md`, with
  `trigger: always_on` frontmatter) and refuses oversized continuations or
  `@[...](...)` includes before writing.
- **Instruction context, not native policy:** projected grant text in
  `AGENTS.md` or `.agents/rules/AGENTS-continued.md` is context only. It is
  not a command-string permission classifier, default allow/deny engine, or
  caller authentication. Native app auto mode and native permission prompts
  remain native.
- **No unsupported identity or history hooks:** do not register hooks that
  claim unsupported native caller identity or read arbitrary transcript
  history. Rendered byte equality, structural native-loadability, and a
  recorded `grants.sh accept` probe remain distinct from native runtime
  enforcement.

## What a pattern allows, and never allows

| Allows | Never allows |
| --- | --- |
| Reading and editing this home and its work repositories | Anything on the never-relayed list (K-03) |
| Running the kit's read-only scripts and the repositories' tests | Reading secrets or printing credentials (K-05) |
| Committing and pushing to this operator's own branches | Force-pushing, or pushing to a branch it does not own (K-16) |
| Local commits only where the owner's recorded grant and repository classification permit | Pushing under that local-commit grant; shared/company PR bypass |
| | Changing its own permission settings |

The row above requires separate recorded authority for both committing and
pushing; the local-commit grant supplies no push authority. Shared/company
PR and review flow stays intact.
