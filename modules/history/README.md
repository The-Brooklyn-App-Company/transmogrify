# history

Opt-in module: a local, append-only archive of the transcripts that Claude Code, Codex and
Antigravity write to disk (plus canonical mail notes), with a SQLite FTS5 index over it and the
`hist` CLI. No daemon, no network.

## Enable the frontend

The code is bundled, inactive until invoked. From the installed kit, run
`sh ops/install.sh --dry-run history`, then `sh ops/install.sh history` to
expose `hist` in `~/.local/bin` (or pass `--target DIR`). This creates only a
frontend link; it does not create configuration/data, ingest, install a timer,
change backup policy or start a provider. An occupied frontend is preserved.

`ops/hist` uses this bundled backend unless the existing private profile sets
`hist_cli` to another executable. Configuration remains outside the package:
`~/.continuity/config.toml`, `CONTINUITY_CONFIG`, or explicit `--config PATH`.
No source roots are configured by default. With no configuration or index,
`hist stats` and `hist search` return a no-index diagnostic and create no
configuration, data directory or database (text: exit 1 on stderr; `--json`: exit 2
on stdout). Existing indexes are opened read-only.
The default timezone is UTC; backup verification flags default to false.
Copy/edit the example only when you
choose to index local data; `hist ingest` is an explicit action, never an
installation side effect. Never publish your configuration, index or archive.

Claude Code, Codex, Antigravity and canonical mail adapters are implemented in source and
verified on synthetic fixtures. Native format/build compatibility, hook injection, live
three-provider acceptance, archive read-stability (H7) and remaining native provenance/runtime
holds (H1, H8-H10) remain unproved.

The public module calls the generic command/filter `human`. `human` is an
origin label, not authenticated identity or fresh approval.

Highest proved stage for this module is synthetic archive/query/frontend tests.
Native format/build compatibility, hook injection and fresh-adopter installation
remain unverified; synthetic tests do not establish live three-provider acceptance.

## Promise

The record each client persisted, verbatim, with an explicit `content_state` per block:
`readable`, `encrypted` (for example Codex reasoning stored only encrypted), `truncated`
(tool text capped in the index; the archive keeps it all) or `unsupported` (a record type
kept raw and not parsed). Not "everything the model thought".

## Layout

```
bin/hist                    CLI (supported Python 3, isolated -I -B, stdlib only)
history/archive.py          raw archive: <raw>/<client>/<stream>/g<gen>.s<seg>.jsonl | g<gen>.jsonl.zst + manifest.jsonl
history/retrieve.py         bounded <=50 / <=32 KiB retrieval helpers, generation-bound cursors, streamed export
history/ingest.py           archive-then-index, cursors, generations
history/adapters/           claude_code.py, codex.py, antigravity.py, mail.py
history/post.py             relates_to, alias_of (ancestry only)
history/verify.py           daily re-checksum, source comparison, Time Machine coverage
history/rebuild.py          index from the archive alone
templates/                  local config example; no timer installer
tests/                      synthetic fixtures only
```

## Ingest contract (per file, per run)

1. Read from the committed archive end to the last complete line. An unterminated tail stays pending.
2. Append those bytes to the archive, fsync, then append and fsync a manifest row
   (source path, inode, byte range, sha256, archive offset).
3. In one SQLite transaction, insert the index rows and advance the cursor
   (path, inode, offset, sha256 of the 4 KB before the offset).

A plain generation is split into segments of `segment_bytes` (default 4 MiB) at line
boundaries; concatenated, they equal the source prefix. Backup tools that copy whole changed
files (Time Machine) therefore re-copy only the newest segment of each active session.

Ingest accepts regular source files beneath each configured root. Source files and
directory components beneath the root must not be symlinks; a configured root may
itself resolve through a symlink. A file replaced after discovery waits for a later run.

A smaller file, a checksum mismatch or a new inode starts a new generation and re-reads the
file; event identity prevents duplicates. A moved file (same inode, same stream) keeps its
cursor. Compressed `.jsonl.zst` sources are copied verbatim as one generation and indexed by
decompressed offset. A killed run leaves either a torn archive tail (cut back to the manifest
next run) or archived-but-unindexed bytes (indexed next run, after checking the source still
holds them). The skip-if-unchanged stat is only recorded once a file is fully consumed.

## Identity

`event_id = client : session : native id : block`. Claude: record `uuid`. Codex: record
`ordinal`. Antigravity: `step_index`, scoped to the conversation directory ID. Canonical mail:
exact `Note-ID` (filename and envelope must agree). A record with no native id uses `h:<sha1 of its raw line>` plus `#n` for the n-th
identical line earlier in the same file, so two separate identical records stay two events
and a re-read after truncation maps to the same ids. `content_hash` (`chash`) is a similarity
key only.

Aliases (`alias_of`, always the root): the same Claude uuid in several sessions; or a Codex
session that declares `forked_from_id` and replays the parent's history (matched in order by
content key while the turn id belongs to the parent).

## Columns of note

`origin` = human | agent | unknown, metadata first (Claude `origin.kind`, `turnOrigin`,
`isSidechain`, `isMeta`, `promptSource`; Codex `thread_source`, `turn_attribution.turn_trigger`,
incoming inter-agent metadata; Antigravity `USER_INPUT` `source`; canonical mail always `unknown`),
configured wording patterns only as a tiebreak,
`unknown` by default. `agent` means any known nonhuman source (agent, system, hook, relay).
`scope` and `lane` come from the configured lane map (`hist relabel`
recomputes them). `turn` holds Claude `promptId` / Codex `turn_id` for receipt binding.
`<private>…</private>` spans are archived but never stored in the index or FTS.

`human` is a label inferred from the client's persisted metadata, not proof of authorship:

- Claude: human only when the record's own origin fields say human and nothing on the record
  contradicts it (a nonhuman flag, an unrecognised origin value or a matching pattern gives
  `unknown`). An unrecognised origin kind alone is `unknown`, not `agent`; a supplied
  non-string value (including null or an empty list/object) counts as unrecognised.
  These are labels under the adapter's reading of those fields, as pinned by the synthetic
  fixtures, not protected authorship.
- Codex: never `human`, only `agent` or `unknown`. The rollout fields the adapter reads carry
  no per-message author. `turn_trigger` (for example `composer`) names what started a turn,
  not who wrote each user-shaped message in it, so neither a composer turn, a message being
  the turn's only candidate, nor the absence of machine indicators proves a typed human
  message. Known nonhuman evidence (agent thread, agent path or trigger bound to the
  message's own turn, incoming inter-agent metadata, injected wording) still gives
  `agent`; composer against such evidence gives `unknown`. This is an intentional
  downgrade: earlier versions labelled composer-turn messages `human`; now
  `hist said --who human` lists no Codex match as human, only under "unknown origin (not
  proven human)" (agent matches stay hidden). It describes the current adapter, which has no proven per-message origin to
  read; it is not a claim that a client can never record one.
  MCP attribution is not verified message-authorship evidence and supplies no
  `agent` inference. Native per-item `user` provenance also supplies no `human` inference:
  that same observed shape occurs on machine-queued inputs. Independent machine evidence
  keeps its existing precedence; absent proof remains `unknown`.
  `app_tool_*` turn triggers supply no per-message inference: direct user inputs can join
  a turn begun by `app_tool_send_message`. Inter-agent metadata binds the next user input
  only with explicit `trigger_turn=true` and a matching valid turn; outgoing
  `trigger_turn=false` and missing/invalid flags bind nothing. Old pending cursor markers
  without this explicit evidence are ignored. These corrections yield `unknown`, not
  proof of human authorship.
- Antigravity: `USER_INPUT` with `source=USER_EXPLICIT` is labelled `human`, unless configured
  machine wording contradicts it (`unknown`); other known machine sources give `agent`, and
  missing/unrecognised sources give `unknown`. This is a client metadata label, as with Claude,
  not authenticated identity or fresh approval.
- Canonical mail: always `unknown`. Recorded `sender` is an envelope claim and `recipient` is
  a configured binding; neither envelope fields nor body text confer authority.
- A queued input (enqueue / queued_command) keeps its own origin; matching a later user
  record's text sets `relates_to` only.

Indexed rows are never rewritten by a later ingest, so an existing index keeps the labels it
was built with until `hist rebuild`. This also applies to earlier MCP-derived `agent` labels,
false `agent` labels from `app_tool_*` turn triggers or outgoing inter-agent metadata, and
older Codex `human` labels from composer turns (and queued inputs that copied a later record's
origin); `hist rebuild` into a new file is needed to drop them.

### Antigravity source

Opt in an approved `brain/<conversation-id>/.system_generated/logs` directory with
`client = "antigravity"`, `include = ["transcript.jsonl"]`, `recursive = false` (see the
commented config example). Do not enable unrelated conversations containing sensitive payloads.
The supported JSONL shape provides `USER_INPUT`, `PLANNER_RESPONSE`, `created_at`,
`content`, `thinking`, `tool_calls` (`name`, `args`), `model` and token counts. Text, thinking
and tool calls use existing event kinds; source/status/model/token metadata is a separate
`metadata` event visible with `hist thread --all`, `hist show` and `hist search`.
Block slots are stable: content 0, thinking 1, metadata 2, calls 3 onward, then media.
System, checkpoint, generic and error records stay traceable as meta events; generic records
do not prove a tool-result linkage. Unknown types and media remain unsupported with raw
archive pointers. Native `truncated_fields` is preserved as `content_state=truncated`;
the archive cannot restore text the client had already truncated. Missing step indices
use the existing hash/occurrence identity. Existing first-record-wins identity rules apply
if a client repeats a step with changed content; both lines remain archived.

## Commands

```
hist recent [--session S] [--direction older|newer] [--limit N] [--cursor C] [--role --kind --origin --scope --client --sender --recipient --lane --since --until] [--all] [--thinking] [--full] [--json]
hist said "<exact words>" [--who human] [--since D] [--lane L] [--client C] [--sender S] [--recipient R] [--limit N] [--cursor C] [--json]
hist search "<terms>" [--timeline] [--full] [--role --kind --origin --scope --client --sender --recipient --lane --since --until] [--limit N] [--cursor C] [--json]
hist thread <session> [--around <event>] [-n 40] [--sender S] [--recipient R] [--cursor C] [--direction forward|backward] [--all] [--thinking] [--full] [--json]
hist show <event> [--cursor C | --byte-offset N --byte-length N] [--json]
hist trace <event> [--pretty] [--cursor C | --byte-offset N --byte-length N] [--json]
hist human --day YYYY-MM-DD [--lane L] [--client C] [--with-unknown] [--limit N] [--cursor C] [--json]
hist export --into <new-private-path> [--session S | --event E] [--client --sender --recipient --lane --role --kind --origin --scope --since --until] [--aliases]
hist ingest | verify | stats | relabel | rebuild --into X | compare A B | snapshot --into X
```

### Bounded retrieval contract

Every normal read command (`recent`, `said`, `search`, `thread`, `show`, `trace`, `human`, plus `stats`
and `export` stdout summaries and error responses) enforces a hard response envelope of at most
**50 records** and **32,768 UTF-8 bytes** including metadata, headers, errors, and continuation
cursors, across both text and `--json` (and `--full`) paths:

- List queries apply SQL `LIMIT`, keyset ordering, and `substr(...)` / `length(CAST(... AS BLOB))`
  projections before materialization, avoiding whole-thread or giant-row loading for previews.
- Oversized non-text metadata fields are explicitly truncated (`truncated_metadata`) while keeping
  reconstructable `archive_ref` and `raw_cursor` references so callers can recover full unmodified
  records from the archive. Final JSON/text serialization enforces the 32,768-byte ceiling directly.
- Continuation cursors (`--cursor`) are O(1) in size and bound to the query filter hash and the
  boundary event's immutable archive generation, byte range, and manifest SHA-256 (plus corpus
  revision/lineage token for BM25-ranked `search`, or the full corpus fingerprint on an
  unmigrated read-only index). Archive verification stream-checksums the actual on-disk
  bytes of every covering manifest range for plain segments (and the full compressed `.zst` object
  for compressed generations) in bounded memory (256 KiB chunks), caching verified ranges per
  invocation so multi-event reads and exports do not re-hash the same range repeatedly. Each fresh
  CLI invocation re-verifies the covering manifest range(s) it references (bounded by the covering
  manifest range size, normally <= `segment_bytes` 4 MiB for plain segments or the compressed file
  size for `.zst`). Stale, mismatched, or corrupted cursors are refused (exit code 2,
  `code: "stale_cursor"`).
- `hist said` normalized fallback streams `event.text` in bounded UTF-8 chunks with exact
  boundary-preserving normalization so long quotes in giant records are never dropped, and exposes
  explicit `incomplete` / `scan_incomplete` + `next_cursor` continuation when the candidate scan
  budget (500 candidates / 4 MiB streamed text per call) is exhausted rather than reporting a false
  no-match.
- Oversized single records return bounded UTF-8-aligned slices, `content_state`, exact `archive_ref`,
  and `next_cursor` so callers can reconstruct indexed text (`hist show --cursor`) or raw archive
  bytes (`hist trace --cursor`) byte-for-byte without silent omission.
- Compatibility notes: `hist thread --json` and `hist human --json` now emit bounded envelope objects
  (`{"records": [...], "envelope": {...}, ...}`) instead of unbounded bare arrays; `hist said --json`
  and `hist search --json` retain their `hits` field while adding `envelope` and `next_cursor`;
  `hist trace` preserves direct raw output for records that fit within 32 KiB and switches to bounded
  byte-range slices for larger records.
- `hist export --into <path>` streams all matching events to a new caller-owned private (`0600`)
  JSONL artifact without overwriting any existing path, verifies actual archive bytes against their
  manifests (plain and `.zst`) before committing, preserves `origin` labels and the `<private>`
  non-indexing boundary, emits explicit `gap` descriptors for `encrypted` / `truncated` /
  `unsupported` records, and reports exact written bytes and SHA-256 integrity hashes.
  Session/filter selection, alias counts, metadata and text chunks share one SQLite read
  transaction through publication. Incomplete text or missing selected records refuses publication;
  `omitted: 0` means all selected records were written (excluded aliases are counted
  separately). Success, refusal and interruption release the export-owned transaction. A long export
  can retain WAL pages and delay checkpoint truncation; cancel it to release the reader or export
  from an existing `hist snapshot` backup for long offline work. Ranked search also keeps its
  token, cursor validation, ranking, snippets and projections in one database read snapshot.
  This does not resolve archive-file verification/extraction races (H7).
- Supported clients are `claude-code`, `codex`, `antigravity` and `mail`.

## Coverage and canonical mail

An explicitly approved Antigravity brain root can use the existing recursive source
scanner with `include = ["transcript.jsonl"]`. Approval remains a configuration
choice; the collector does not expand an approved single-conversation root itself.
Use `[[conversation]]` with exact `client`, `id`, and an existing `lane` name to
bind conversations lacking cwd metadata. Discovery accepts only
`<id>/.system_generated/logs/transcript.jsonl` relative to an approved brain root,
or `transcript.jsonl` relative to its exact native logs directory; nested copies
are excluded from both discovery and explicit-path ingestion.
Unlisted conversations stay unknown;
no lane or provider is guessed from message text. Bindings affect newly indexed
rows and archive rebuilds; `hist relabel` applies current bindings to existing
lane/scope labels without replaying transcript ingestion.

The `mail` source adapter reads canonical Markdown notes whose filename and fixed
`Note-ID` envelope agree (matching `ops/mail` output). Configure each unread and sent/retained
root with its explicit `recipient`. Note-ID, independent of path or urgency suffix, identifies
one logical note across moves, copies and restarts. A conflicting recipient or
any difference in raw bytes under an existing Note-ID is refused before an archive
append or cursor update, including changes wholly inside private spans. Existing
archive evidence is never rewritten or deleted. A legacy conflicting generation
that raises `ValueError` during rebuild is rolled back, counted and reported while
valid generations continue; the CLI returns nonzero for this partial result.
Archive integrity errors and overwrite refusal retain their existing hard stops.
Historical formats that lack the canonical envelope are refused, not silently
assigned fabricated identities.

The collector reads complete atomically published note files, including EOF
without a newline, and retains their exact bytes in one archive segment per file.
Files over 32 MiB or changing during the bounded read are refused explicitly.
Rejected files do not receive a new cursor, so each ingest run may re-read up to
32 MiB plus one sentinel byte per rejected file and report the error again.
This exception to line segmentation preserves existing single-object archive
pointers and supports archive-only rebuild without live mailbox files. The
recipient binding is retained in the manifest for rebuild. Collection neither
fetches nor acknowledges mail and never alters holds, delivery, queues or approval
state. Configure source roots only within authorized collection scope.

`hist recent`, `said`, `search`, `thread` and `export` support recorded mail `--sender`
and `--recipient` filters alongside existing lane/client/time/kind filters.
Use `--client mail --kind mail_note` where those filters are available. JSON list,
search and show records expose `sender`, `recipient` and `provider: null`: canonical
notes do not record a historical model provider. Sender is an envelope claim,
recipient a configured binding, and `origin=unknown` preserves authorship
uncertainty. Neither fields nor body instructions confer authority. Existing
private-span filtering and bounded output still apply. Mail metadata is parsed
from the whole-record private-redacted text; a private span crossing and removing
required envelope fields causes refusal, so sender/title cannot escape that
boundary or be replaced by a body envelope. The first normal ingest adds nullable
mail metadata columns; old indexes remain readable before that migration.

## Ranked query revision

Normal writer initialization atomically installs an index UUID, a nonnegative
revision counter in the existing `meta` table, and event/session change triggers.
Insertions, deletions and changes to query-relevant event/session fields advance
the counter in the same transaction; rollback rolls it back. No-op writes and
unchanged ingestion do not invalidate cursors. Alias and lane/scope relabel changes
are covered even though they occur outside the FTS insertion transaction. Existing
production FTS writes all accompany event insertion in that transaction; any future
FTS-only maintenance writer must explicitly advance revision in its transaction.
Unsupported out-of-band edits to FTS internals are not authenticated or monitored.

Ranked search reads this constant-size UUID/revision token within one SQLite read
snapshot held through cursor validation, ranking, bounded snippets/projections and
continuation construction. A later commit invalidates continuation; an in-flight
reader consistently finishes on its original snapshot. The snapshot is released
on success/error; an existing caller-owned transaction remains caller-owned.
Long archive verification can retain WAL pages or delay checkpoint truncation
while that read snapshot remains open. A fresh database or
archive-only rebuild gets a fresh UUID, so equal event IDs/counts cannot validate
an old index's ranked cursor. `hist snapshot` gives its new copied database a
fresh UUID before closing it, preserving source lineage and copied event rows.
For an unmigrated source it initializes tracking only in the new copy.
The copy and SQLite sidecars stay in a private temporary directory on the same
filesystem until handles close and the new lineage is ready. Publication uses a
non-overwriting hard link. Failure/interruption closes both connections and cleans
that staging directory; a later publication failure removes the final copy only
if its identity still matches. Existing or replaced final paths stay untouched.

Old read-only indexes without either key remain readable using the existing full
content-sensitive hash inside the same read snapshot. Readers do not migrate.
Normal writer initialization installs tracking; old hash cursors then become
stale. Partial/malformed metadata or missing tracking triggers fails closed; it is
never silently treated as revision zero or repaired by a reader. Metadata/token
reads are bounded. This changes no query filters, anchor checks or output ceilings.

Before reopening any restored index for queries or ingestion, establish fresh
lineage: rebuild from the raw archive into a new path, or produce a new-UUID copy
with `hist snapshot` before replacement. This applies to Time Machine and external
file copies as well as explicit snapshots; restoring old bytes can otherwise reuse
an old UUID/revision after different later writes. Partial/malformed tracking also
stops normal writers; recover with `hist rebuild --into <new-path>` and normal
index replacement.

This removes per-query FTS shadow-table hashing after migration; BM25 candidate
ranking/sorting, snippets and archive verification still cost work. No live latency
guarantee follows from synthetic tests. Archive verification/extraction read
stability (H7) and other native/provenance holds remain open.

## Backup

The data directory is meant to be included in the machine backup (Time Machine on macOS).
The archive is append-only and segmented, so each backup copies new bytes plus the newest
segment per active session. The live index (one SQLite file in WAL mode, rewritten by every ingest) is
rebuildable from the archive with `hist rebuild`. Backup policy remains an
explicit local choice: no bundled installer changes Time Machine exclusions.
When a separately authorized procedure excludes the index directory,
`[backup] exclude_index = true` tells verification to check that policy; the
archive and configuration should remain included. Each explicit ingest ends
with `wal_checkpoint(TRUNCATE)`; `hist snapshot` makes a consistent copy.
With `[backup] time_machine = true`, verify checks configured inclusion and
exclusion, recent backup metadata and archive ranges newer than the backup.

## Tests

`/usr/bin/python3 -I -B tests/test_history.py`, `/usr/bin/python3 -I -B tests/test_coverage.py`,
and `/usr/bin/python3 -I -B tests/test_query_revision.py` (set `CONTINUITY_TEST_TMP` to choose
the temp root). All shipped fixtures are generated synthetic records. No live-source acceptance
tool or schedule installer is included.

## Runtime and package boundaries

The frontend uses the same noninteractive Python chooser as recovery: on macOS,
only Python under the selected developer directory; on Linux, `/usr/bin/python3`.
No bare macOS installer stub is probed. If no supported interpreter is available,
the frontend refuses with exit 4; it never installs Python or opens a dialog.
An explicit `hist_cli` override remains available through `ops/hist`.

Generated bytecode, local config, SQLite files and raw JSONL archives are excluded
from npm packing and staged skill copies. These exclusions are not permission to
put private files in source: keep configuration and data outside the kit. The
installer’s existing symlink refusal is unchanged. Installation copies code or
links a frontend only; it is not a tested fresh-machine activation.

## License

The bundled module is covered by the repository’s [MIT license](../../LICENSE).
The operations wrapper layer retains [its MIT notice](../../LICENSE-agent-operations).
