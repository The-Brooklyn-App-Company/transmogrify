"""history.db schema. The index is rebuildable from the raw archive alone."""

import os
import re
import sqlite3
from contextlib import contextmanager

SCHEMA_VERSION = 1

DDL = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);

-- one row per (client, native session id)
CREATE TABLE IF NOT EXISTS sess(
  id INTEGER PRIMARY KEY,
  client TEXT NOT NULL,
  sid TEXT NOT NULL,
  parent_sid TEXT,          -- declared parent (fork / resume / subagent spawn)
  parent_kind TEXT,         -- fork | subagent | resume
  fork_end INTEGER,         -- parent ordinal bound for a fork replay, if declared
  source TEXT,              -- client-declared source / entrypoint
  thread_source TEXT,
  sender TEXT,              -- recorded mail envelope claim, never authenticated authorship
  recipient TEXT,           -- explicit source binding, not inferred from current routing
  title TEXT,
  cwd TEXT,
  lane TEXT,
  scope TEXT,
  first_ts INTEGER,
  last_ts INTEGER,
  alias_state TEXT,         -- NULL | pending | done
  post_dirty INTEGER NOT NULL DEFAULT 0,   -- new events not yet through post.py (survives a killed run)
  UNIQUE(client, sid)
);

CREATE TABLE IF NOT EXISTS cwd(id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL);

-- archive objects: raw/<client>/<stream>/<gen file>
CREATE TABLE IF NOT EXISTS obj(id INTEGER PRIMARY KEY, rel TEXT UNIQUE NOT NULL, zst INTEGER NOT NULL DEFAULT 0);

-- one row per content block (or one per record when the record has no blocks)
-- event_id = client : sid : native : block
CREATE TABLE IF NOT EXISTS event(
  id INTEGER PRIMARY KEY,
  sess INTEGER NOT NULL,
  native TEXT NOT NULL,      -- Claude uuid, Codex ordinal, or h:<sha1 of raw line> when the record has none
  block INTEGER NOT NULL,
  g INTEGER NOT NULL DEFAULT 0,   -- 1 when native is globally unique (Claude uuid)
  thread TEXT,               -- sub-thread inside a session (Claude agentId)
  turn TEXT,                 -- Claude promptId / Codex turn_id (receipt join key, phase 3)
  ts INTEGER,                -- epoch ms UTC
  role TEXT,                 -- user | assistant | tool | developer | system | agent | queue | meta
  kind TEXT,                 -- text | thinking | reasoning | tool_call | tool_result | enqueue | ... | <record type> when unsupported
  origin TEXT NOT NULL DEFAULT 'unknown',   -- human | agent | unknown
  scope TEXT NOT NULL DEFAULT 'unknown',    -- company | private | public | unknown
  lane TEXT,
  cwd INTEGER,
  content_state TEXT NOT NULL,              -- readable | encrypted | truncated | unsupported
  text TEXT,
  text_len INTEGER,
  private INTEGER NOT NULL DEFAULT 0,
  chash INTEGER,             -- similarity key only
  tool TEXT,
  call_id TEXT,
  parent TEXT,               -- native parent id (Claude parentUuid)
  relates_to INTEGER,        -- enqueue -> later user record with the same text
  alias_of INTEGER,          -- replay of an earlier event (ancestry only)
  obj INTEGER NOT NULL,
  off INTEGER NOT NULL,      -- byte offset in the (decompressed) archive object
  len INTEGER NOT NULL,
  UNIQUE(sess, native, block)
);
CREATE INDEX IF NOT EXISTS event_sess_ts ON event(sess, ts);
CREATE INDEX IF NOT EXISTS event_ts ON event(ts);
CREATE INDEX IF NOT EXISTS event_turn ON event(turn) WHERE turn IS NOT NULL;
CREATE INDEX IF NOT EXISTS event_call ON event(call_id) WHERE call_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS event_gnative ON event(native, block) WHERE g = 1;
CREATE INDEX IF NOT EXISTS event_alias ON event(alias_of) WHERE alias_of IS NOT NULL;
DROP INDEX IF EXISTS event_chash;
CREATE INDEX IF NOT EXISTS event_sess_chash ON event(sess, chash) WHERE kind IN ('text','enqueue','queued_command');

CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(text, content='event', content_rowid='id',
  tokenize='porter unicode61 remove_diacritics 2');
CREATE VIRTUAL TABLE IF NOT EXISTS tri USING fts5(text, content='', contentless_delete=1,
  tokenize='trigram');

-- ingest cursor per source path; committed in the same transaction as its index rows
CREATE TABLE IF NOT EXISTS cursor(
  path TEXT PRIMARY KEY,
  client TEXT NOT NULL,
  stream TEXT NOT NULL,
  gen INTEGER NOT NULL,
  ino INTEGER, dev INTEGER,
  off INTEGER NOT NULL,       -- source byte offset consumed (compressed size for .zst)
  tailsum TEXT,               -- sha256 of the 4 KB before off
  size INTEGER, mtime_ns INTEGER,
  zst INTEGER NOT NULL DEFAULT 0,
  state TEXT,                 -- adapter carry-over state (JSON)
  updated INTEGER
);
CREATE INDEX IF NOT EXISTS cursor_stream ON cursor(client, stream);

CREATE TABLE IF NOT EXISTS run_log(
  id INTEGER PRIMARY KEY, kind TEXT, started INTEGER, finished INTEGER, detail TEXT);
"""

CHAT_KINDS = ("text", "enqueue", "queued_command", "queue_remove", "agent_message", "mail_note")
CHAT_ROLES = ("user", "assistant", "queue", "agent")


# One logical index lineage and a transactional change counter. These are query
# continuation guards, not credentials or authenticated evidence.
QUERY_UUID_KEY = "query_index_uuid_v1"
QUERY_REVISION_KEY = "query_revision_v1"
QUERY_REVISION_MAX = 9223372036854775807


class QueryRevisionError(ValueError):
    pass


# Event fields consumed by search filtering, ordering, projection and cursors.
# WHEN avoids revision churn from no-op relabeling and derived-link updates.
_EVENT_QUERY_FIELDS = (
    "id", "sess", "native", "block", "ts", "role", "kind", "origin", "scope",
    "lane", "content_state", "text", "text_len", "private", "tool", "turn",
    "alias_of", "obj", "off", "len", "call_id", "parent", "relates_to",
)
_SESSION_QUERY_FIELDS = ("id", "client", "sid", "sender", "recipient")


def _revision_triggers():
    bump = ("UPDATE meta SET v=CAST(v AS INTEGER)+1 WHERE k='%s';" % QUERY_REVISION_KEY)
    definitions = {}
    for table, fields in (("event", _EVENT_QUERY_FIELDS), ("sess", _SESSION_QUERY_FIELDS)):
        for action in ("INSERT", "DELETE", "UPDATE"):
            name = "history_query_%s_%s_v1" % (table, action.lower())
            when = (" WHEN " + " OR ".join("OLD.%s IS NOT NEW.%s" % (field, field)
                                             for field in fields)) if action == "UPDATE" else ""
            definitions[name] = ("CREATE TRIGGER IF NOT EXISTS %s AFTER %s ON %s%s "
                                 "BEGIN %s END" % (name, action, table, when, bump))
    return definitions


QUERY_REVISION_TRIGGERS = _revision_triggers()


def query_revision(c):
    """Constant-size token, or None for a wholly unmigrated index.

    Partial/malformed metadata or missing tracking triggers is never treated as
    revision zero or an old index. SQL bounds metadata before Python sees it.
    """
    rows = c.execute(
        "SELECT k,typeof(v),length(CAST(v AS BLOB)),substr(v,1,64) FROM meta WHERE k IN (?,?)",
        (QUERY_UUID_KEY, QUERY_REVISION_KEY)).fetchall()
    if not rows:
        return None
    values = {key: (typ, size, value) for key, typ, size, value in rows}
    if set(values) != {QUERY_UUID_KEY, QUERY_REVISION_KEY}:
        raise QueryRevisionError("partial history query revision metadata")
    uuid_type, uuid_size, uuid = values[QUERY_UUID_KEY]
    rev_type, rev_size, revision = values[QUERY_REVISION_KEY]
    if (uuid_type != "text" or uuid_size != 32 or not isinstance(uuid, str)
            or re.fullmatch(r"[0-9a-f]{32}", uuid) is None
            or rev_type != "text" or not isinstance(revision, str)
            or not 1 <= (rev_size or 0) <= 19
            or re.fullmatch(r"0|[1-9][0-9]*", revision) is None
            or int(revision) > QUERY_REVISION_MAX):
        raise QueryRevisionError("malformed history query revision metadata")
    placeholders = ",".join("?" for _ in QUERY_REVISION_TRIGGERS)
    installed = {row[0] for row in c.execute(
        "SELECT name FROM sqlite_master WHERE type='trigger' AND name IN (%s)" % placeholders,
        tuple(QUERY_REVISION_TRIGGERS)).fetchall()}
    if installed != set(QUERY_REVISION_TRIGGERS):
        raise QueryRevisionError("incomplete history query revision tracking")
    return "r1:%s:%s" % (uuid, revision)


def connect(path, readonly=False):
    if readonly:
        c = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=30)
    else:
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        new = not os.path.exists(path)
        c = sqlite3.connect(path, timeout=60)
        if new:
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")
    c.execute("PRAGMA foreign_keys=OFF")
    c.execute("PRAGMA cache_size=-65536")
    c.execute("PRAGMA temp_store=MEMORY")
    return c


@contextmanager
def read_snapshot(c):
    """Keep one read view; nested callers do not end a caller-owned transaction."""
    owned = not c.in_transaction
    if owned:
        c.execute("BEGIN")
    try:
        yield
    finally:
        if owned:
            c.rollback()


def init(c):
    c.executescript(DDL)
    cols = [r[1] for r in c.execute("PRAGMA table_info(sess)")]
    if "post_dirty" not in cols:
        c.execute("ALTER TABLE sess ADD COLUMN post_dirty INTEGER NOT NULL DEFAULT 0")
    for col in ("sender", "recipient"):
        if col not in cols:
            c.execute("ALTER TABLE sess ADD COLUMN %s TEXT" % col)
    # Publish the lineage, counter and all triggers atomically. A concurrent
    # old-index reader sees either the old hash path or complete revision tracking.
    c.execute("BEGIN IMMEDIATE")
    try:
        if query_revision(c) is None:
            c.execute("INSERT INTO meta(k,v) VALUES(?,lower(hex(randomblob(16))))", (QUERY_UUID_KEY,))
            c.execute("INSERT INTO meta(k,v) VALUES(?,'0')", (QUERY_REVISION_KEY,))
        for statement in QUERY_REVISION_TRIGGERS.values():
            c.execute(statement)
        c.execute("INSERT OR IGNORE INTO meta(k,v) VALUES('schema_version',?)", (str(SCHEMA_VERSION),))
        c.commit()
    except Exception:
        c.rollback()
        raise


def event_id_sql():
    """SQL expression producing the textual event id for alias e / session s."""
    return "s.client || ':' || s.sid || ':' || e.native || ':' || e.block"
