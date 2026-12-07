# File delivery and local session helpers

Four optional, model-free utilities under `ops/` keep local session file links,
system-clock stamps, and journal entries deterministic without daemons,
network calls, uploads, or correspondence sends:

- `ops/for-owner` — stage accessible local files inside an explicit session root.
- `ops/for-owner-guard` — fail-open Claude Code hook guard for the file-root invariant only.
- `ops/clock-stamp.sh` — print the observed actual system clock in configured local time and UTC.
- `ops/journal-add` — append a system-timestamped entry to an existing configured journal file.

All four share [ops/lib/session-helpers.py](../../ops/lib/session-helpers.py),
the shared `ao_python` chooser, and the existing profile parser in
[ops/lib/core.sh](../../ops/lib/core.sh). Nothing activates hooks, client
settings, grants, schedules, or background services; adopting any helper is an
explicit local choice.

## Optional profile keys

These helpers reuse `owner_tz` (already known to the profile parser) and
`x_*` local keys so no core profile schema change is required. Every write
helper requires explicit root or path configuration before writing.

| Key | Default | Meaning |
| --- | --- | --- |
| `x_session_root` | none (required before `for-owner` writes unless `--root` is passed) | Absolute or `~/` path to the local session root directory; must exist and must not be a symlink |
| `x_delivery_dir` | `for-owner` (relative to `x_session_root`) | Staging subdirectory strictly inside `x_session_root`; symlinks and escapes outside the root are refused |
| `x_journal_path` | none (required before `journal-add` writes unless `--file` is passed) | Path to an existing regular journal file owned by the current user (absolute, `~/`, or relative to `x_session_root`) |
| `owner_tz` | `UTC` | IANA timezone name (for example `Europe/Paris`) used for local clock display, dated staging folders, and journal headings |

The human chooses the native workspace binding in their client. Setting
`x_session_root` in the profile configures a local path boundary for these
scripts; the config value itself is not an authenticated native session root.

## Staging files (`ops/for-owner`)

```sh
ops/for-owner /path/to/report.pdf
ops/for-owner --root ~/workspace/example-session --delivery-dir staged ~/exports/summary.md
```

- Preserves every original file untouched; copies external regular files into
  `<delivery_dir>/<YYYY-MM-DD>/<basename>` (directory mode `0700`, file mode
  `0600`) through a private temporary file, `fsync`, and a no-clobber link so
  an interrupted run (`HUP`, `INT`, or `TERM`) cleans up its temporary file and
  leaves no partial destination file.
- Leaves a regular file already strictly inside `x_session_root` in place. For
  both staged and in-place files, prints an escaped absolute local Markdown
  link (`link: [name](/canonical/path)`) and canonical path (`send:`, matching
  Claude Code's documented `SendUserFile` file argument).
- Reuses an existing regular destination only when bytes are identical.
- Refuses conflicting filename collisions (preserving both the existing staged
  file and the source), symlinks (source, destination, session root, or
  delivery-path components), non-regular files (directories, FIFOs, devices),
  foreign paths outside `x_session_root`, and secrets-looking filenames
  (`.env`, `*.pem`, `*.key`, `id_ed25519*`, `*secret*`, `*password*`,
  `*credential*`, `*keychain*`). That filename glob list is a limited inherited
  heuristic only — not content inspection, permission evidence, or
  authorization; it can refuse ordinary names such as
  `secret-sharing-paper.pdf` or `password-reset-design.md`, and passing it does
  not prove a file's contents are safe to share.

## File-root guard (`ops/for-owner-guard`)

```sh
ops/for-owner-guard pretool < payload.json
ops/for-owner-guard stop < payload.json
```

`for-owner-guard` enforces **only** the objective file-root invariant on
documented Claude Code hook JSON payloads:

- `pretool` (`PreToolUse`, `SendUserFile`): emits
  `hookSpecificOutput.permissionDecision = "deny"` when any `tool_input.files`
  entry resolves (after symlink and `..` resolution) outside the configured
  session root.
- `stop` (`Stop`): emits `decision = "block"` when `stop_hook_active` is false
  and the assistant reply (or bounded regular-file transcript tail fallback)
  contains a local Markdown link or `file:` URI resolving outside the
  configured session root. Code fences, inline code, web URLs, and anchors are
  ignored.

Safety and authority boundaries:

- **Never approves or grants authority.** When all targets stay inside the root
  (or the tool is not `SendUserFile`), the guard emits no output and exits `0`,
  deferring to the client's own permission controls. It is not a general text
  or permission classifier.
- **Fail-open on errors or unknown payloads.** Malformed JSON, unknown modes,
  missing roots, or oversized payloads emit nothing and exit `0`. When
  `state_dir` is set in the profile, optional logging appends only a UTC
  timestamp, mode, and reason class to `<state_dir>/for-owner-guard.log` —
  never paths or message text. Logging refuses symlinks and non-regular
  targets (including FIFOs) with non-blocking open and descriptor checks so
  log errors never delay or block the hook result.

### Client coverage and gaps

| Client | File-root guard status | Evidence |
| --- | --- | --- |
| Claude Code (`PreToolUse` `SendUserFile`, `Stop`) | Implemented for documented hook payload shapes | Synthetic fixture tests in `test/ops/t_session_helpers.sh` only; live native file opening and hook uptake **unverified** |
| Codex | **Gap (unverified)** | No proven native file-delivery tool schema or hook boundary; no guessed schema or global hook install shipped |
| Antigravity | **Gap (unverified)** | No proven native file-delivery tool schema or hook boundary; no guessed schema or global hook install shipped |

Do not claim universal native file opening or policy uptake from a file hash or
a synthetic test fixture ([K-10](../../kit/KIT.md)).

## System clock stamp (`ops/clock-stamp.sh`)

```sh
ops/clock-stamp.sh           # plain stdout (Claude UserPromptSubmit)
ops/clock-stamp.sh --codex   # Codex UserPromptSubmit JSON (hookSpecificOutput.additionalContext)
ops/clock-stamp.sh --agy     # Antigravity PreInvocation JSON (injectSteps[].systemMessage)
```

Reads the observed actual system clock once in UTC and formats it in `owner_tz`
(default `UTC`) plus UTC with generic prompt text only. It drains piped stdin
without parsing or logging it, makes no Bridge recovery or inbox calls, and
makes no caller-identity claims. Valid modes fail open (exit `0`) if the
profile or clock cannot be read; unknown CLI flags exit `2`.

Synthetic tests check output shapes and actual system-clock timezone formatting
only; native client prompt-hook uptake remains separate from script output.

## Journal append (`ops/journal-add`)

```sh
printf -- '- Verified local build output.\n' | ops/journal-add "Release prep check"
printf -- '- Note quoting 14:30 log line.\n' | ops/journal-add --file ~/workspace/example-session/JOURNAL.md "Log review"
```

- Reads the actual system clock in `owner_tz` (default `UTC`) and appends
  `### YYYY-MM-DD HH:MM <TZ> — <Heading>` plus the optional body under an
  exclusive `flock` with `O_APPEND | O_NOFOLLOW` and `fsync`.
- Appends only to an existing, regular, current-user-owned file; refuses
  missing paths (without creating files), symlinks, directories, FIFOs, and
  files owned by another user.
- Validates inputs before opening the target: rejects empty headings, leading
  flags (including `--help` and `-h`, which print help and exit `0` with no
  writes), headings containing `HH:MM` clock times, leading `#` or ISO dates,
  control characters, invalid UTF-8, headings over 240 UTF-8 bytes, and stdin
  bodies over 65536 bytes or containing NUL or invalid UTF-8 bytes.
