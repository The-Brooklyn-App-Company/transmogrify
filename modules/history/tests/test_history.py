import base64
import datetime as dt
import fcntl
import hashlib
import io
import json
import os
import random
import re
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
MOD = os.path.dirname(HERE)
sys.path.insert(0, MOD)
sys.path.insert(0, os.path.join(HERE, "fixtures"))

import make  # noqa: E402
from history import cli, config, retrieve, schema, tomlmini  # noqa: E402
from history.adapters import claude_code  # noqa: E402
from history.adapters.base import Ctx  # noqa: E402
from history.adapters.claude_code import ClaudeCode  # noqa: E402
from history.adapters.codex import Codex, mail_doorbell  # noqa: E402
from history.adapters.antigravity import Antigravity  # noqa: E402
from history.ingest import Ingester  # noqa: E402
from history.rebuild import rebuild  # noqa: E402
from history.verify import verify  # noqa: E402
import history.verify as verify_mod  # noqa: E402

ZSTD = next((p for p in ("/opt/homebrew/bin/zstd", "/usr/local/bin/zstd", "/usr/bin/zstd") if os.path.exists(p)), "")
HIST = os.path.join(MOD, "bin", "hist")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="hist-test-", dir=os.environ.get("CONTINUITY_TEST_TMP"))
        self.claude = os.path.join(self.tmp, "src", "claude")
        self.codex = os.path.join(self.tmp, "src", "codex")
        os.makedirs(self.claude)
        os.makedirs(self.codex)
        self.cfgpath = os.path.join(self.tmp, "config.toml")
        with open(self.cfgpath, "w") as f:
            f.write(make.config_text(self.tmp, ZSTD))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cfg(self, db=None):
        c = config.load(self.cfgpath)
        if db:
            c.db_path = db
        return c

    def ingest(self):
        ing = Ingester(self.cfg())
        st = ing.run()
        ing.db.close()
        return st

    def db(self, path=None):
        return sqlite3.connect(path or self.cfg().db_path)

    def ids(self, path=None):
        c = self.db(path)
        return set(r[0] for r in c.execute("SELECT %s FROM event e JOIN sess s ON s.id=e.sess" % cli.EID))

    def hist(self, *args):
        out = io.StringIO()
        old = sys.stdout
        sys.stdout = out
        try:
            rc = cli.main(["--config", self.cfgpath] + list(args))
        finally:
            sys.stdout = old
        return rc, out.getvalue()

    def ev(self, where, args=()):
        c = self.db()
        c.row_factory = sqlite3.Row
        return c.execute("SELECT e.*, s.sid, s.client FROM event e JOIN sess s ON s.id=e.sess WHERE " + where, args).fetchall()


class TestToml(unittest.TestCase):
    def test_subset(self):
        d = tomlmini.loads("""
# c
a = "x\\ty"  # trailing
b = 'lit\\eral'
n = 1_000
f = 1.5
t = true
arr = [
  "one", # c
  'two',
]
[tab]
k = -3
[[lst]]
name = "p"
[[lst]]
name = "q"
""")
        self.assertEqual(d["a"], "x\ty")
        self.assertEqual(d["b"], "lit\\eral")
        self.assertEqual(d["n"], 1000)
        self.assertEqual(d["arr"], ["one", "two"])
        self.assertEqual(d["tab"]["k"], -3)
        self.assertEqual([x["name"] for x in d["lst"]], ["p", "q"])
        with self.assertRaises(ValueError):
            tomlmini.loads("a.b = 1")


class TestClaude(Base):
    def setUp(self):
        super().setUp()
        self.path = make.claude_session(self.claude)
        make.claude_subagent(self.claude)
        self.ingest()

    def test_multiblock_identity(self):
        rows = self.ev("e.native=?", (make._u(1002),))
        self.assertEqual(sorted(r["block"] for r in rows), [0, 1, 2])
        self.assertEqual({r["kind"] for r in rows}, {"thinking", "text", "tool_call"})
        self.assertTrue(all(r["sid"] == "11111111-1111-4111-8111-111111111111" for r in rows))

    def test_tool_call_and_result_linked(self):
        rows = self.ev("e.call_id='toolu_A1' ORDER BY e.ts")
        self.assertEqual([r["kind"] for r in rows], ["tool_call", "tool_result"])
        self.assertEqual(rows[1]["text"], "pelicans: 42")

    def test_queue_enqueue_relates_without_inheriting_origin(self):
        # Intentional change: equal text proves a relation, not who queued it. The enqueue
        # used to copy the later human record's origin; it now keeps its own (unknown).
        q = self.ev("e.kind='enqueue'")[0]
        self.assertEqual(q["text"], "also check the flamingo budget")
        target = self.ev("e.id=?", (q["relates_to"],))[0]
        self.assertEqual(target["native"], make._u(1005))
        self.assertEqual(target["origin"], "human")
        self.assertEqual(q["origin"], "unknown")

    def test_queued_command_attachment_is_agent(self):
        q = self.ev("e.kind='queued_command'")[0]
        self.assertEqual(q["origin"], "agent")

    def test_origin(self):
        self.assertEqual(self.ev("e.native=?", (make._u(1001),))[0]["origin"], "human")
        self.assertEqual(self.ev("e.native=?", (make._u(1006),))[0]["origin"], "agent")      # isMeta
        self.assertEqual(self.ev("e.native=?", (make._u(1007),))[0]["origin"], "unknown")    # no metadata
        self.assertEqual(self.ev("e.native=?", (make._u(5001),))[0]["origin"], "agent")      # sidechain
        self.assertEqual(self.ev("e.native=?", (make._u(5001),))[0]["thread"], "a123")

    def test_encrypted_thinking_flagged(self):
        r = self.ev("e.native=?", (make._u(1004),))[0]
        self.assertEqual((r["kind"], r["content_state"], r["text"]), ("thinking", "encrypted", None))

    def test_private_never_indexed(self):
        r = self.ev("e.native=?", (make._u(1007),))[0]
        self.assertEqual(r["private"], 1)
        self.assertNotIn("9911", r["text"])
        c = self.db()
        self.assertEqual(c.execute("SELECT COUNT(*) FROM fts WHERE fts MATCH '9911'").fetchone()[0], 0)
        self.assertEqual(c.execute("SELECT COUNT(*) FROM tri WHERE tri MATCH '\"9911\"'").fetchone()[0], 0)
        rc, out = self.hist("trace", "claude-code:11111111-1111-4111-8111-111111111111:%s:0" % make._u(1007))
        self.assertIn("9911", out)   # the archive keeps the raw record

    def test_idless_records_keep_each_occurrence(self):
        modes = self.ev("e.kind='mode'")
        self.assertEqual(len(modes), 2)
        self.assertEqual(len({r["native"] for r in modes}), 2)

    def test_unknown_type_unsupported(self):
        r = self.ev("e.kind='brand-new-record-type'")[0]
        self.assertEqual(r["content_state"], "unsupported")

    def test_tool_text_capped(self):
        r = self.ev("e.kind='tool_call'")[0]
        self.assertLessEqual(len(r["text"]), 50)

    def test_said_long_message_last_paragraph(self):
        rc, out = self.hist("said", make.LONG_LAST, "--who", "human")
        self.assertEqual(rc, 0, out)
        self.assertIn("== human: 1", out)
        self.assertIn(make._u(1008), out)
        r = self.ev("e.native=?", (make._u(1008),))[0]
        self.assertGreater(len(r["text"]), 4000)       # stored whole, never capped

    def test_said_separates_unknown(self):
        rc, out = self.hist("said", "between us", "--who", "human")
        self.assertIn("unknown origin (not proven human): 1", out)
        self.assertNotIn("== human", out)

    def test_two_yes_are_two_events(self):
        rc, out = self.hist("said", "yes", "--json")
        hits = json.loads(out)["hits"]
        self.assertEqual(len([h for h in hits if h["role"] == "assistant"]), 2)

    def test_search_thread_show(self):
        rc, out = self.hist("search", "pelicans")
        self.assertEqual(rc, 0)
        self.assertIn("claude-code:11111111", out.splitlines()[1])
        rc, out = self.hist("search", "pelicans", "--timeline")
        self.assertIn("11111111-1111-4111-8111-111111111111", out)
        rc, out = self.hist("thread", "11111111")
        self.assertIn("queue/enqueue", out)
        self.assertIn("flamingo", out)
        rc, out = self.hist("show", "claude-code:11111111-1111-4111-8111-111111111111:%s:2" % make._u(1002))
        self.assertIn("call_partners", out)
        rc, out = self.hist("human", "--day", "2030-01-02")
        # human: 1001, 1005, 1008; unknown: 1007 and the enqueue (no longer inherits 1005's origin)
        self.assertIn("3 human, 2 unknown", out)

    def test_lane_scope(self):
        r = self.ev("e.native=?", (make._u(1001),))[0]
        self.assertEqual((r["lane"], r["scope"]), ("alpha", "private"))

    def test_fork_alias_by_native_id(self):
        make.claude_fork(self.claude, self.path)
        self.ingest()
        rows = self.ev("e.native=? AND e.block=0 ORDER BY s.sid", (make._u(1001),))
        self.assertEqual(len(rows), 2)
        self.assertIsNone(rows[0]["alias_of"])
        self.assertEqual(rows[1]["alias_of"], rows[0]["id"])
        rc, out = self.hist("said", "purple pelicans")
        self.assertIn("(+1 replay alias)", out)


class TestCodex(Base):
    def setUp(self):
        super().setUp()
        self.path, self.recs = make.codex_session(self.codex)
        self.ingest()

    def test_identity_is_ordinal(self):
        r = self.ev("e.kind='function_call' OR e.kind='tool_call'")[0]
        self.assertEqual(r["native"], "8")
        self.assertEqual(r["turn"], "turn-0001-1")

    def test_origin_codex(self):
        # Intentional change: a composer turn used to make its message human; the rollout
        # holds no per-message author, so it is now unknown, and `said --who human` cannot
        # list it as human.
        user = {r["text"][:10]: r["origin"] for r in self.ev("e.role='user'")}
        self.assertEqual(user["Draft the "], "unknown")
        self.assertEqual(user["# AGENTS.m"], "agent")
        self.assertEqual(self.ev("s.client='codex' AND e.origin='human'"), [])
        rc, out = self.hist("said", "capybara itinerary for March", "--who", "human")
        self.assertIn("unknown origin (not proven human): 1", out)
        self.assertNotIn("== human", out)

    def test_automation_thread_is_agent(self):
        make.codex_session(self.codex, tid="0a000000-0000-7000-8000-000000000002", thread_source="automation",
                           trigger=None)
        self.ingest()
        r = self.ev("s.sid='0a000000-0000-7000-8000-000000000002' AND e.role='user' AND e.text LIKE 'Draft%'")[0]
        self.assertEqual(r["origin"], "agent")

    def test_reasoning_states(self):
        rs = self.ev("e.kind='reasoning' ORDER BY e.native")
        self.assertEqual([r["content_state"] for r in rs], ["encrypted", "readable"])

    def test_tool_pair_and_compacted_and_unknown(self):
        self.assertEqual([r["kind"] for r in self.ev("e.call_id='call_X1' ORDER BY e.native")], ["tool_call", "tool_result"])
        self.assertEqual(self.ev("e.kind='compacted'")[0]["content_state"], "readable")
        self.assertEqual(self.ev("e.kind='mystery_record'")[0]["content_state"], "unsupported")

    def test_fork_replay_aliased(self):
        make.codex_fork(self.codex, self.recs)
        self.ingest()
        child = self.ev("s.sid='0a000000-0000-7000-8000-0000000000f1' ORDER BY CAST(e.native AS INT), e.block")
        aliased = [r for r in child if r["alias_of"] is not None]
        own = [r for r in child if r["role"] == "user" and "wombats" in (r["text"] or "")]
        self.assertGreaterEqual(len(aliased), 10)
        self.assertIsNone(own[0]["alias_of"])
        self.assertEqual(own[0]["origin"], "unknown")
        rc, out = self.hist("said", "capybara itinerary for March")
        self.assertIn("(+1 replay alias)", out)

    def test_continuation_file_keeps_both_branches(self):
        make.codex_continuation(self.codex, self.recs, branch_at=10)
        self.ingest()
        orig = self.ev("s.sid='0a000000-0000-7000-8000-000000000001' AND e.native IN ('10','11','12')")
        cont = self.ev("s.sid='0a000000-0000-7000-8000-000000000001_0b000000-0000-7000-8000-0000000000c1'")
        self.assertEqual(len(orig), 3)          # the original file's own records at those ordinals
        self.assertEqual(len(cont), 3)          # and the continuation's, under its own session id
        self.assertTrue(all(r["alias_of"] is None for r in cont))
        c = self.db()
        self.assertEqual(c.execute("SELECT parent_sid, parent_kind FROM sess WHERE sid LIKE '%_0b000000%'").fetchone(),
                         ("0a000000-0000-7000-8000-000000000001", "continuation"))
        self.assertEqual(c.execute("SELECT COUNT(*) FROM event WHERE alias_of=id").fetchone()[0], 0)
        rc, out = self.hist("thread", "0a000000-0000-7000-8000-000000000001")
        self.assertIn("okapi", out)

    @unittest.skipUnless(ZSTD, "zstd not installed")
    def test_zst_source(self):
        p, _ = make.codex_session(self.codex, tid="0a000000-0000-7000-8000-00000000000z", name="rollout-z.jsonl")
        subprocess.run([ZSTD, "-q", "--rm", p], check=True)
        st = self.ingest()
        self.assertEqual(st["errors"], 0)
        rows = self.ev("s.sid='0a000000-0000-7000-8000-00000000000z'")
        self.assertEqual(len(rows), len(self.recs))
        rc, out = self.hist("trace", "codex:0a000000-0000-7000-8000-00000000000z:5:0")
        self.assertIn("capybara", out)
        st = self.ingest()
        self.assertEqual(st["files_changed"], 0)


class TestRunRollbackAndForkRefresh(Base):
    ALPHA = "0a000000-0000-7000-8000-000000000001"
    BETA = "0a000000-0000-7000-8000-000000000002"
    CHILD = "0a000000-0000-7000-8000-0000000000f1"

    def _attribution(self, path=None):
        c = self.db(path)
        try:
            return sorted(c.execute(
                "SELECT %s, COALESCE(c.path, ''), COALESCE(o.rel, '') FROM event e JOIN sess s ON s.id=e.sess "
                "LEFT JOIN cwd c ON c.id=e.cwd LEFT JOIN obj o ON o.id=e.obj" % cli.EID).fetchall())
        finally:
            c.close()

    def _sessions(self, path=None):
        c = self.db(path)
        try:
            return sorted(c.execute("SELECT client, sid, cwd, lane, scope FROM sess").fetchall())
        finally:
            c.close()

    def _malformed_then_valid(self, order):
        """A file whose transaction fails after its session/cwd/object rows were inserted,
        followed in the same run by valid files."""
        bad, recs = make.codex_session(self.codex, tid=self.ALPHA, name="rollout-a.jsonl")
        with open(bad, "w") as f:
            f.write(json.dumps(recs[0]) + "\n")
            f.write(json.dumps(dict(timestamp="2030-02-03T08:00:05.000Z", ordinal=100, type="turn_context",
                                    payload={"turn_id": "bad-turn", "cwd": ["invalid-path-value"]})) + "\n")
        beta, _ = make.codex_session(self.codex, tid=self.BETA, name="rollout-b.jsonl")
        alpha, _ = make.codex_session(self.codex, tid=self.ALPHA, name="rollout-c.jsonl")
        paths = dict(bad=bad, beta=beta, alpha=alpha)
        ing = Ingester(self.cfg())
        st = ing.run(ing.resolve([paths[k] for k in order]))
        ing.db.close()
        self.assertEqual(st["errors"], 1)
        self.assertEqual(st.get("identity_conflicts", 0), 0)
        self.assertEqual((st["events"], st["dup_events"]), (2 * len(recs), 0))

        c = self.db()
        per = dict(c.execute("SELECT s.sid, COUNT(*) FROM event e JOIN sess s ON s.id=e.sess GROUP BY s.sid"))
        self.assertEqual(per, {self.ALPHA: len(recs), self.BETA: len(recs)})
        for sql in ("SELECT COUNT(*) FROM event e LEFT JOIN sess s ON s.id=e.sess WHERE s.id IS NULL",
                    "SELECT COUNT(*) FROM event e LEFT JOIN cwd c ON c.id=e.cwd WHERE e.cwd IS NOT NULL AND c.id IS NULL",
                    "SELECT COUNT(*) FROM event e LEFT JOIN obj o ON o.id=e.obj WHERE e.obj IS NOT NULL AND o.id IS NULL",
                    "SELECT COUNT(*) FROM sess WHERE post_dirty=1"):
            self.assertEqual(c.execute(sql).fetchone()[0], 0, sql)
        rels = dict(c.execute("SELECT s.sid, GROUP_CONCAT(DISTINCT o.rel) FROM event e JOIN sess s ON s.id=e.sess "
                              "JOIN obj o ON o.id=e.obj GROUP BY s.sid"))
        self.assertTrue(rels[self.ALPHA].startswith("codex/rollout-c/"), rels)
        self.assertTrue(rels[self.BETA].startswith("codex/rollout-b/"), rels)
        self.assertEqual(c.execute("SELECT DISTINCT c.path FROM event e JOIN cwd c ON c.id=e.cwd").fetchall(),
                         [("/workspace/demo/beta",)])
        c.close()

        # The failed file keeps its raw bytes and no cursor, so it is retried and fails the
        # same way; the earlier valid rows are untouched.
        ing = Ingester(self.cfg())
        self.assertTrue(ing.archive.read_manifest("codex", "rollout-a", repair=False))
        self.assertIsNone(ing._cursor(bad))
        before = self._attribution()
        st = ing.run(ing.resolve([paths[k] for k in order]))
        self.assertIsNone(ing._cursor(bad))
        ing.db.close()
        self.assertEqual((st["errors"], st["events"]), (1, 0))
        self.assertEqual(self._attribution(), before)

        # The same valid files indexed into a fresh database from the shared archive agree.
        clean = os.path.join(self.tmp, "clean.db")
        ing = Ingester(self.cfg(db=clean))
        st = ing.run(ing.resolve([beta, alpha]))
        ing.db.close()
        self.assertEqual(st["errors"], 0)
        self.assertEqual(self._attribution(clean), before)
        self.assertEqual(self._sessions(clean), self._sessions())

    def test_failed_file_rollback_does_not_misattribute_later_files(self):
        self._malformed_then_valid(("bad", "beta", "alpha"))

    def test_failed_file_after_success_keeps_earlier_commit(self):
        self._malformed_then_valid(("beta", "bad", "alpha"))

    def _fork_aliases(self, path=None):
        c = self.db(path)
        try:
            return sorted(c.execute(
                "SELECT e.native, e.block, rs.sid || ':' || r.native || ':' || r.block FROM event e "
                "JOIN sess s ON s.id=e.sess JOIN event r ON r.id=e.alias_of JOIN sess rs ON rs.id=r.sess "
                "WHERE s.sid=?", (self.CHILD,)).fetchall())
        finally:
            c.close()

    def test_parent_growth_refreshes_existing_fork_aliases(self):
        parent, recs = make.codex_session(self.codex, tid=self.ALPHA)
        with open(parent, "w") as f:
            f.write(json.dumps(recs[0]) + "\n")
        child = make.codex_fork(self.codex, recs, parent=self.ALPHA)
        self.assertEqual(self.ingest()["errors"], 0)
        child_mtime = os.stat(child).st_mtime_ns
        with open(parent, "a") as f:
            for r in recs[1:]:
                f.write(json.dumps(r) + "\n")
        st = self.ingest()
        self.assertEqual((st["errors"], st["files_changed"]), (0, 1))   # the child is not re-read
        self.assertEqual(os.stat(child).st_mtime_ns, child_mtime)
        newdb = os.path.join(self.tmp, "rebuilt.db")
        self.assertEqual(rebuild(self.cfg(), newdb)["errors"], 0)
        incremental = self._fork_aliases()
        self.assertEqual(incremental, self._fork_aliases(newdb))
        self.assertEqual(len(incremental), len(recs))
        self.assertTrue(all(target.startswith(self.ALPHA + ":") for _, _, target in incremental))
        own = self.ev("s.sid=? AND e.text LIKE 'In the fork%'", (self.CHILD,))
        self.assertEqual([r["alias_of"] for r in own], [None])
        self.assertEqual(self.db().execute("SELECT alias_state FROM sess WHERE sid=?", (self.CHILD,)).fetchone(),
                         ("done",))


AGENT_PATS = [re.compile(r"^\s*<task-notification>", re.S)]
INJECTED_PATS = [re.compile(r"^\s*<system-reminder>", re.S), re.compile(r"^# AGENTS\.md instructions for ", re.S)]


def _ctx():
    return Ctx("fallback-sid", AGENT_PATS, INJECTED_PATS)


def _lines(recs):
    off = 0
    for r in recs:
        raw = json.dumps(r).encode()
        yield off, raw
        off += len(raw) + 1


def _user_origins(items):
    """{text: origin} for user-role text events (block 0) from adapter output."""
    return {ev["text"]: ev["origin"] for tag, ev in (i for i in items if i[0] == "ev")
            if ev.get("role") == "user" and ev.get("kind") == "text" and ev.get("block") == 0}


BELL_CX = "11111111-1111-4111-8111-111111111111"
BELL_PREFIX = "You have mail. Run: "


def _bell_argv(form="public", root=True, ring=None, lane="alpha", gen="7", provider="codex", address=BELL_CX,
               profile="/synthetic/profiles/demo", mail=None, home="/synthetic/home"):
    """Fictional Mailroom doorbell argv in the producer's shapes (public profile / legacy)."""
    if form == "public":
        argv = ["env", "AO_PROFILE=" + profile, mail or "/synthetic/checkout/ops/mail"]
        argv += ["--root", home] if root else []
    else:
        argv = [mail or "/synthetic/private/scripts/mail", "--root", home]
    argv += ["next", "--lane", lane, "--gen", gen, "--provider", provider, "--address", address]
    return argv + (["--ring", ring] if ring is not None else [])


def _bell(*a, **kw):
    return BELL_PREFIX + shlex.join(_bell_argv(*a, **kw))


def _bell_negatives():
    """Doorbell look-alikes that are not one exact canonical doorbell message."""
    good = _bell(ring="9")
    cmd = good[len(BELL_PREFIX):]
    argv = _bell_argv(ring="9")
    j = lambda v: BELL_PREFIX + shlex.join(v)
    neg = {
        "bare": "You have mail", "prose": "You have mail. Run the mail command when you get a chance.",
        "empty command": BELL_PREFIX, "env only": BELL_PREFIX + "env", "suffix": good + " thanks",
        "trailing newline": good + "\n", "leading space": " " + good, "prefix": "FYI: " + good,
        "quoted": '"%s"' % good, "fenced": "```\n%s\n```" % good, "blockquote": "> " + good,
        "inline code": BELL_PREFIX + "`%s`" % cmd, "lowercase": "you" + good[3:],
        "and": good + " && echo done", "semicolon": good + "; echo done", "pipe": good + " | cat",
        "substitution": good.replace(BELL_CX, "$(id)"), "backtick": good.replace(BELL_CX, "`id`"),
        "variable": good.replace("/synthetic/profiles/demo", "$HOME/profile"),
        "double space": good.replace(" next ", "  next "), "unclosed quote": good + " '",
        "status verb": good.replace(" next ", " status "), "send verb": good.replace(" next ", " send "),
        "unknown flag": j(argv + ["--max-bytes", "10"]),
        "reordered": j(argv[:6] + ["--gen", "7", "--lane", "alpha"] + argv[10:]),
        "extra env": j(argv[:1] + ["EXTRA=1"] + argv[1:]),
        "legacy without root": j(_bell_argv("legacy")[:1] + _bell_argv("legacy")[3:]),
        "public root without value": j(argv[:3] + ["--root"] + argv[5:]),
        "relative mail": _bell(mail="ops/mail"), "other program": _bell(mail="/synthetic/checkout/ops/mailer"),
        "public legacy program": _bell(mail="/synthetic/checkout/scripts/mail"),
        "legacy public program": _bell("legacy", mail="/synthetic/checkout/ops/mail"),
        "relative profile": _bell(profile="profiles/demo"), "empty profile": _bell(profile=""),
        "unnormalized root": _bell(home="/synthetic/../home"),
        "ring without value": j(argv[:-1]), "oversized": _bell(home="/synthetic/" + "h" * 9000),
    }
    for g in ("0", "07", "-1", "x", "", "2147483648", "99999999999"):
        neg["gen " + g] = _bell(gen=g)
        neg["ring " + g] = _bell(ring=g)
    for p in ("gemini", "Codex", ""):
        neg["provider " + p] = _bell(provider=p)
    for p, a in (("codex", "not-a-uuid"), ("codex", "local_" + BELL_CX), ("claude", BELL_CX),
                 ("antigravity", "pending"), ("antigravity", "a b"), ("antigravity", "$(id)"),
                 ("antigravity", "-flag"), ("codex", "")):
        neg["address %s %r" % (p, a)] = _bell(provider=p, address=a)
    for k in ("doorbell", "-x", "a/b", ""):
        neg["lane %r" % k] = _bell(lane=k)
    return neg


class TestClaudeOriginTable(unittest.TestCase):
    """Claude origin from the record's own fields, under the fixture schema. A human label
    survives only without contradiction; contradiction gives unknown, never human."""

    H = {"origin": {"kind": "human"}}

    def check(self, rec, text, want):
        got = ClaudeCode().user_origin(rec, text, _ctx())
        self.assertEqual(got, want, (rec, text))

    def test_table(self):
        H = self.H
        cases = [
            (H, "count the pelicans", "human"),
            ({"turnOrigin": "human"}, "count the pelicans", "human"),
            (dict(H, turnOrigin="human"), "count the pelicans", "human"),
            # human plus any nonhuman structural evidence: never human
            (dict(H, turnOrigin="scheduled"), "count the pelicans", "unknown"),
            (dict(H, isMeta=True), "count the pelicans", "unknown"),
            (dict(H, isSidechain=True), "count the pelicans", "unknown"),
            (dict(H, promptSource="system"), "count the pelicans", "unknown"),
            (dict(H, isCompactSummary=True), "count the pelicans", "unknown"),
            (dict(H, isVisibleInTranscriptOnly=True), "count the pelicans", "unknown"),
            ({"origin": {"kind": "peer"}, "turnOrigin": "human"}, "count the pelicans", "unknown"),
            # human plus a matching wording pattern: vetoed, but wording alone does not make it agent
            (H, "<system-reminder>internal</system-reminder>", "unknown"),
            (H, "<task-notification>done</task-notification>", "unknown"),
            # quoting a relay inside a human message is not a match (patterns are anchored)
            (H, "please forward this: <task-notification>done</task-notification>", "human"),
            # unrecognised / malformed metadata: no semantics established
            ({"origin": {"kind": "brand_new_kind"}}, "count the pelicans", "unknown"),
            ({"origin": {"kind": "brand_new_kind"}, "turnOrigin": "human"}, "count the pelicans", "unknown"),
            (dict(H, turnOrigin="brand_new_turn"), "count the pelicans", "unknown"),
            ({"turnOrigin": "brand_new_turn"}, "count the pelicans", "unknown"),
            ({"origin": {"kind": ["odd"]}}, "count the pelicans", "unknown"),
            ({"origin": {"kind": {"odd": 1}}, "turnOrigin": "human"}, "count the pelicans", "unknown"),
            ({"origin": "human"}, "count the pelicans", "unknown"),           # not the documented shape
            ({"origin": "human", "turnOrigin": "human"}, "count the pelicans", "unknown"),
            # supplied non-string values, including empty containers: unknown, never agent or an error
            ({"origin": {"kind": []}}, "count the pelicans", "unknown"),
            ({"origin": {"kind": {}}}, "count the pelicans", "unknown"),
            ({"origin": {"kind": False}}, "count the pelicans", "unknown"),
            ({"origin": {"kind": 0}}, "count the pelicans", "unknown"),
            ({"origin": {"kind": None}}, "count the pelicans", "unknown"),
            ({"origin": {"kind": []}, "turnOrigin": "human"}, "count the pelicans", "unknown"),
            ({"origin": {"kind": {}}, "turnOrigin": "human"}, "count the pelicans", "unknown"),
            ({"origin": {"kind": False}, "turnOrigin": "human"}, "count the pelicans", "unknown"),
            ({"origin": {"kind": None}, "turnOrigin": "human"}, "count the pelicans", "unknown"),
            ({"origin": [], "turnOrigin": "human"}, "count the pelicans", "unknown"),
            ({"origin": {}, "turnOrigin": []}, "count the pelicans", "unknown"),
            ({"turnOrigin": []}, "count the pelicans", "unknown"),
            ({"turnOrigin": {}}, "count the pelicans", "unknown"),
            ({"turnOrigin": ["human"]}, "count the pelicans", "unknown"),
            (dict(H, turnOrigin=[]), "count the pelicans", "unknown"),
            (dict(H, turnOrigin={}), "count the pelicans", "unknown"),
            (dict(H, turnOrigin=False), "count the pelicans", "unknown"),
            (dict(H, turnOrigin=0), "count the pelicans", "unknown"),
            (dict(H, turnOrigin=None), "count the pelicans", "unknown"),
            (dict(H, turnOrigin=["human"]), "count the pelicans", "unknown"),
            # a malformed value does not cancel real nonhuman evidence
            ({"origin": {"kind": []}, "isMeta": True}, "count the pelicans", "agent"),
            ({"origin": {"kind": "peer"}, "turnOrigin": []}, "count the pelicans", "agent"),
            # nonhuman evidence without a human claim: agent; nothing at all: unknown
            ({"origin": {"kind": "brand_new_kind"}, "isMeta": True}, "count the pelicans", "agent"),
            ({"isMeta": True}, "count the pelicans", "agent"),
            ({}, "<task-notification>done</task-notification>", "agent"),
            ({}, "count the pelicans", "unknown"),
        ]
        for kind in sorted(claude_code.AGENT_ORIGIN_KINDS):
            cases.append(({"origin": {"kind": kind}}, "count the pelicans", "agent"))
            cases.append(({"origin": {"kind": kind}, "turnOrigin": "human"}, "count the pelicans", "unknown"))
        for to in sorted(claude_code.AGENT_TURN_ORIGINS):
            cases.append(({"turnOrigin": to}, "count the pelicans", "agent"))
            cases.append((dict(H, turnOrigin=to), "count the pelicans", "unknown"))
        for rec, text, want in cases:
            with self.subTest(rec=rec, text=text):
                self.check(rec, text, want)

    def test_nonhuman_blocks_ignore_a_human_label(self):
        sid = "55555555-5555-4555-8555-555555555555"
        recs = [
            dict(type="user", uuid=make._u(70001), sessionId=sid, origin={"kind": "human"},
                 message={"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "42"}]}),
            dict(type="assistant", uuid=make._u(70002), sessionId=sid, origin={"kind": "human"},
                 message={"role": "assistant", "content": [{"type": "text", "text": "assistant words"},
                                                           {"type": "thinking", "thinking": "hm"}]}),
            dict(type="system", uuid=make._u(70003), sessionId=sid, origin={"kind": "human"}, content="sys"),
        ]
        evs = [e for t, e in ClaudeCode().parse(_lines(recs), {}, _ctx()) if t == "ev"]
        self.assertEqual(len(evs), 4)
        self.assertTrue(all(e["origin"] == "agent" for e in evs), [(e["kind"], e["origin"]) for e in evs])


class TestCodexOriginSequence(unittest.TestCase):
    """Codex turn-level attribution, adapter only. The adapter gives agent or unknown,
    never human (no per-message author in the fields it reads)."""

    def parse(self, recs, state=None, lines=None):
        state = {} if state is None else state
        return list(Codex().parse(lines if lines is not None else _lines(recs), state, _ctx())), state

    def test_turn_attribution_binding(self):
        b, exp, _ = make.codex_origin_cases()
        items, _ = self.parse(b.recs)
        got = _user_origins(items)
        self.assertEqual(got, exp)
        self.assertNotIn("human", got.values())

    def test_composer_never_gives_human(self):
        # composer turn, the turn's only user message, no machine indicator of any kind
        b = make.CodexRecs("0c000000-0000-7000-8000-0000000000b4")
        b.meta()
        b.started("t1")
        b.context("t1")
        b.user("typed or not, the rollout cannot say", turn="t1")
        items, _ = self.parse(b.recs)
        evs = [i[1] for i in items if i[0] == "ev"]
        self.assertEqual(_user_origins(items), {"typed or not, the rollout cannot say": "unknown"})
        self.assertTrue(all(e["origin"] != "human" for e in evs))

    @staticmethod
    def attributed_user(builder, text, turn, sources=8):
        # Synthetic native shape shared by typed and machine-queued witnesses.
        row = builder.user(text, turn=turn)
        row["payload"]["id"] = "synthetic-message"
        row["payload"]["internal_chat_message_metadata_passthrough"].update(
            content_item_kinds=["user.text"],
            content_item_metadata=[{"provenance": {"type": "user"}}])
        row["metadata"] = {
            "retained_source": {"id": {"message_id": "synthetic-message", "turn_id": turn,
                                       "role": "user"}, "revision": 1, "complete": True},
            "client_authored": False,
            "mcp_attribution": {"status": "complete", "sources": [
                {"first_turn_id": "synthetic-prior", "plugin_id": "synthetic-plugin",
                 "server_name": "synthetic-server", "tool_name": "synthetic-tool"}
                for _ in range(sources)]}}
        return row

    def test_native_item_and_mcp_shapes_do_not_prove_typed_or_machine_origin(self):
        for trigger, count in (("composer", 8), ("queue", 8), ("queue", 5)):
            with self.subTest(trigger=trigger, sources=count):
                b = make.CodexRecs("0c000000-0000-7000-8000-0000000000c1")
                b.meta(); b.started("current", trigger=trigger)
                self.attributed_user(b, "synthetic request", "current", count)
                items, _ = self.parse(b.recs)
                self.assertEqual(_user_origins(items), {"synthetic request": "unknown"})

    def test_app_tool_turn_and_outgoing_metadata_do_not_label_direct_inputs(self):
        # The witness's later direct inputs join a turn started by an app-tool relay.
        # Outgoing communication occurs before the third input in that same turn.
        b = make.CodexRecs("0c000000-0000-7000-8000-0000000000c4")
        b.meta(); b.started("relay-turn", trigger="app_tool_send_message")
        self.attributed_user(b, "first direct request", "relay-turn")
        b.tool("call-one")
        self.attributed_user(b, "second direct request", "relay-turn")
        b.inter_agent()["payload"] = {"trigger_turn": False}
        b.assistant("working after sending an outgoing message")
        self.attributed_user(b, "third direct request", "relay-turn")
        whole, _ = self.resumed_everywhere(b.recs)
        self.assertEqual(_user_origins(whole), {text: "unknown" for text in
                         ("first direct request", "second direct request", "third direct request")})

    def test_inter_agent_flag_requires_explicit_true_and_legacy_marker_is_ignored(self):
        for flag in (False, None, "true", 1, [], {}):
            with self.subTest(flag=flag):
                b = make.CodexRecs("0c000000-0000-7000-8000-0000000000c5")
                b.meta(); b.started("current")
                b.inter_agent()["payload"] = {"trigger_turn": flag}
                b.user("later input")
                whole, _ = self.resumed_everywhere(b.recs)
                self.assertEqual(_user_origins(whole), {"later input": "unknown"})
        b.inter_agent()["payload"] = {}
        b.user("after a missing flag")
        items, _ = self.parse(b.recs)
        self.assertEqual(_user_origins(items)["after a missing flag"], "unknown")
        legacy = {"sid": b.tid, "turn": "current", "trig_turn": "current",
                  "trig": "app_tool_send_message", "tsrc": "user", "iacm": ["current"]}
        items, _ = self.parse(None, legacy, lines=list(_lines(b.recs[-1:])))
        self.assertEqual(_user_origins(items), {"after a missing flag": "unknown"})

    def test_app_tool_keeps_independent_machine_evidence(self):
        for evidence in ("thread", "path", "incoming", "wording"):
            with self.subTest(evidence=evidence):
                b = make.CodexRecs("0c000000-0000-7000-8000-0000000000c6")
                b.meta(thread_source="automation" if evidence == "thread" else "user")
                b.started("current", trigger="app_tool_send_message",
                          iap="/synthetic/worker" if evidence == "path" else None)
                if evidence == "incoming": b.inter_agent()
                text = "<task-notification>done</task-notification>" if evidence == "wording" else "machine input"
                b.user(text)
                items, _ = self.parse(b.recs)
                self.assertEqual(_user_origins(items), {text: "agent"})

    def test_agent_created_thread_does_not_label_later_remote_inputs(self):
        # Thread creation source agent_created_thread records who started the chat, not
        # authorship of every later user input. Kickoff machine evidence and same-turn
        # programmatic send_message_to_thread tool outputs stay agent; later remote_ios
        # direct inputs stay unknown (never human).
        b = make.CodexRecs("0c000000-0000-7000-8000-0000000000c7")
        b.meta(thread_source="agent_created_thread")
        b.started("kickoff-turn", trigger="queue", iap="/synthetic/coordinator")
        b.context("kickoff-turn")
        b.user("# AGENTS.md instructions for /workspace/demo/beta\ncheck harbor", turn="kickoff-turn")
        b.user("kickoff harbor checklist from coordinator", turn="kickoff-turn")
        b.assistant("harbor checklist started")
        b.done("kickoff-turn")
        b.started("remote-turn", trigger="remote_ios")
        b.context("remote-turn")
        row1 = self.attributed_user(b, "first remote harbor update", "remote-turn", sources=0)
        row1["metadata"].pop("mcp_attribution", None)
        b.rec("response_item", {"type": "function_call", "namespace": "codex_app",
                                "name": "send_message_to_thread",
                                "arguments": "{\"thread_id\":\"synthetic-peer-1\",\"message\":\"status ping\"}",
                                "call_id": "call-send-1"})
        b.rec("response_item", {"type": "function_call_output", "name": "codex_app.send_message_to_thread",
                                "call_id": "call-send-1",
                                "output": "{\"ok\":true,\"delivered\":\"synthetic-peer-1\"}"})
        b.rec("response_item", {"type": "function_call", "namespace": "codex_app",
                                "name": "send_message_to_thread",
                                "arguments": "{\"thread_id\":\"synthetic-peer-2\",\"message\":\"second ping\"}",
                                "call_id": "call-send-2"})
        b.rec("response_item", {"type": "function_call_output", "name": "codex_app.send_message_to_thread",
                                "call_id": "call-send-2",
                                "output": "{\"ok\":true,\"delivered\":\"synthetic-peer-2\"}"})
        row2 = self.attributed_user(b, "second remote harbor follow-up", "remote-turn", sources=0)
        row2["metadata"].pop("mcp_attribution", None)
        b.assistant("both remote updates noted")
        b.done("remote-turn")
        whole, _ = self.resumed_everywhere(b.recs)
        self.assertEqual(self.user_turns(whole), [
            ("# AGENTS.md instructions for /workspace/demo/beta\ncheck harbor", "agent", "kickoff-turn"),
            ("kickoff harbor checklist from coordinator", "agent", "kickoff-turn"),
            ("first remote harbor update", "unknown", "remote-turn"),
            ("second remote harbor follow-up", "unknown", "remote-turn"),
        ])
        tool_outputs = [e for e in self.evs(whole) if e.get("kind") == "tool_result"]
        self.assertEqual(
            [(e["call_id"], e["tool"], e["role"], e["origin"], e["turn"]) for e in tool_outputs],
            [("call-send-1", "codex_app.send_message_to_thread", "tool", "agent", "remote-turn"),
             ("call-send-2", "codex_app.send_message_to_thread", "tool", "agent", "remote-turn")],
        )
        sess = [i[2] for i in whole if i[0] == "sess"][0]
        self.assertEqual(sess["thread_source"], "agent_created_thread")
        self.assertTrue(all(e["origin"] != "human" for e in self.evs(whole)))

    def test_agent_created_thread_preserves_explicit_machine_evidence_and_other_agent_threads(self):
        cases = [
            ("injected", "<system-reminder>synthetic notice</system-reminder>"),
            ("pattern", "<task-notification>synthetic done</task-notification>"),
            ("incoming_iacm", "relayed notice"),
            ("path", "path initiated notice"),
            ("exec", "exec initiated notice"),
            ("guardian_trigger", "guardian trigger notice"),
        ]
        for kind, text in cases:
            with self.subTest(evidence=kind):
                b = make.CodexRecs("0c000000-0000-7000-8000-0000000000c8")
                b.meta(thread_source="agent_created_thread")
                trigger = ("exec" if kind == "exec" else
                           "guardian_review" if kind == "guardian_trigger" else "remote_ios")
                b.started("current", trigger=trigger,
                          iap="/synthetic/worker" if kind == "path" else None)
                if kind == "incoming_iacm":
                    b.inter_agent()
                self.attributed_user(b, text, "current", sources=0)
                exp = {text: "agent"}
                if kind == "incoming_iacm":
                    self.attributed_user(b, "after relay notice", "current", sources=0)
                    exp["after relay notice"] = "unknown"
                whole, _ = self.resumed_everywhere(b.recs)
                self.assertEqual(_user_origins(whole), exp)
                self.assertTrue(all(e["origin"] != "human" for e in self.evs(whole)))
        for tsrc in ("automation", "guardian_review", "subagent"):
            with self.subTest(agent_thread_source=tsrc):
                b = make.CodexRecs("0c000000-0000-7000-8000-0000000000c9")
                b.meta(thread_source=tsrc)
                b.started("t1", trigger="remote_ios")
                self.attributed_user(b, "agent thread input", "t1", sources=0)
                b.started("t2", trigger="composer")
                self.attributed_user(b, "composer conflict input", "t2", sources=0)
                whole, _ = self.resumed_everywhere(b.recs)
                self.assertEqual(_user_origins(whole), {
                    "agent thread input": "agent",
                    "composer conflict input": "unknown",
                })
                self.assertTrue(all(e["origin"] != "human" for e in self.evs(whole)))
        for trigger in ("remote_ios", "composer", "queue", None):
            with self.subTest(creation_only_trigger=trigger):
                b = make.CodexRecs("0c000000-0000-7000-8000-0000000000ca")
                b.meta(thread_source="agent_created_thread")
                b.started("t1", trigger=trigger)
                self.attributed_user(b, "creation-only input", "t1", sources=0)
                whole, _ = self.resumed_everywhere(b.recs)
                self.assertEqual(_user_origins(whole), {"creation-only input": "unknown"})
                self.assertTrue(all(e["origin"] != "human" for e in self.evs(whole)))

    def test_mail_doorbell_recognizes_only_exact_canonical_forms(self):
        positives = [
            _bell(), _bell(ring="9"), _bell(root=False, ring="9"), _bell("legacy"),
            _bell("legacy", ring="2147483647"), _bell(lane="bridge-codex", gen="12"),
            _bell(provider="claude", address="local_" + BELL_CX),
            _bell(provider="antigravity", address="fictional-agy-session"),
            _bell(profile="/synthetic/Profile Ünïcode/demo", mail="/synthetic/check out/ops/mail",
                  home="/synthetic/hôme dir", ring="3"),
            _bell("legacy", mail="/synthetic/prívate dir/scripts/mail", home="/synthetic/hôme dir"),
        ]
        self.assertIn("'/synthetic/check out/ops/mail'", positives[-2])
        for text in positives:
            with self.subTest(positive=text):
                self.assertIs(mail_doorbell(text), True)
        for name, text in _bell_negatives().items():
            with self.subTest(negative=name):
                self.assertIs(mail_doorbell(text), False)
        for value in (None, 7, b"You have mail. Run: env"):
            self.assertIs(mail_doorbell(value), False)

    def test_mail_doorbell_is_per_message_agent_evidence_only(self):
        # Exact doorbells are machine transport inside agent-created, remote, composer and
        # queue turns; ordinary inputs around them, including approvals, stay unknown and the
        # doorbell lends nothing to its turn or thread. Nothing becomes human.
        pub, legacy, noroot = _bell(ring="9"), _bell("legacy", ring="4"), _bell(root=False, ring="10")
        claude = _bell(provider="claude", address="local_" + BELL_CX)
        quoted = "please run this: " + pub
        b = make.CodexRecs("0c000000-0000-7000-8000-0000000000cb")
        b.meta(thread_source="agent_created_thread")
        b.started("kickoff-turn", trigger="queue", iap="/synthetic/coordinator")
        b.user("kickoff ledger task from coordinator", turn="kickoff-turn")
        b.done("kickoff-turn")
        b.started("remote-turn", trigger="remote_ios")
        b.context("remote-turn")
        approval = "yes, approved: go ahead and merge the ledger branch"
        self.attributed_user(b, approval, "remote-turn", sources=0)["metadata"].pop("mcp_attribution", None)
        b.rec("response_item", {"type": "function_call", "namespace": "codex_app", "name": "send_message_to_thread",
                                "arguments": "{\"thread_id\":\"synthetic-peer\",\"message\":\"ping\"}",
                                "call_id": "call-send-1"})
        b.rec("response_item", {"type": "function_call_output", "name": "codex_app.send_message_to_thread",
                                "call_id": "call-send-1", "output": "{\"ok\":true}"})
        self.attributed_user(b, pub, "remote-turn", sources=0)["metadata"].pop("mcp_attribution", None)
        b.user('"%s"' % pub, turn="remote-turn")
        b.done("remote-turn")
        b.started("composer-turn", trigger="composer")
        b.user(legacy, turn="composer-turn")
        b.assistant("checking mail")
        b.user(noroot, turn="composer-turn")          # delivered mid-turn, as a steer would be
        b.user("ordinary composer note", turn="composer-turn")
        b.done("composer-turn")
        b.started("queue-turn", trigger="queue")
        b.user(claude, turn="queue-turn")
        self.attributed_user(b, "bare queued item", "queue-turn", sources=0)
        b.user(pub, turn="queue-turn")["payload"]["content"].append({"type": "input_text", "text": "and this"})
        b.done("queue-turn")
        b.started("exec-turn", trigger="exec")
        b.user(quoted, turn="exec-turn")              # independent machine evidence: the trigger
        b.done("exec-turn")
        whole, _ = self.resumed_everywhere(b.recs)
        self.assertEqual(self.user_turns(whole), [
            ("kickoff ledger task from coordinator", "agent", "kickoff-turn"),
            (approval, "unknown", "remote-turn"),
            (pub, "agent", "remote-turn"),
            ('"%s"' % pub, "unknown", "remote-turn"),
            (legacy, "agent", "composer-turn"),
            (noroot, "agent", "composer-turn"),
            ("ordinary composer note", "unknown", "composer-turn"),
            (claude, "agent", "queue-turn"),
            ("bare queued item", "unknown", "queue-turn"),
            (pub, "unknown", "queue-turn"),
            (quoted, "agent", "exec-turn"),
        ])
        tools = [(e["call_id"], e["origin"], e["turn"]) for e in self.evs(whole) if e.get("kind") == "tool_result"]
        self.assertEqual(tools, [("call-send-1", "agent", "remote-turn")])
        self.assertTrue(all(e["origin"] != "human" for e in self.evs(whole)))

    def test_mail_doorbell_lookalikes_stay_unknown(self):
        negatives = [t for t in _bell_negatives().values() if t.strip()]
        for trigger, tsrc in (("remote_ios", "agent_created_thread"), ("composer", "user"), ("queue", "user")):
            with self.subTest(trigger=trigger):
                b = make.CodexRecs("0c000000-0000-7000-8000-0000000000cc")
                b.meta(thread_source=tsrc)
                b.started("t1", trigger=trigger)
                for text in negatives:
                    b.user(text, turn="t1")
                items, _ = self.parse(b.recs)
                self.assertEqual(_user_origins(items), {t: "unknown" for t in negatives})

    def test_mcp_does_not_remove_independent_machine_precedence(self):
        cases = [("injected", "<system-reminder>synthetic</system-reminder>"),
                 ("pattern", "<task-notification>synthetic</task-notification>"),
                 ("inter-agent", "synthetic request"), ("thread", "synthetic request"),
                 ("path", "synthetic request"), ("trigger", "synthetic request")]
        for kind, text in cases:
            with self.subTest(evidence=kind):
                b = make.CodexRecs("0c000000-0000-7000-8000-0000000000c2")
                b.meta(thread_source="automation" if kind == "thread" else "user")
                b.started("current", trigger="exec" if kind == "trigger" else None,
                          iap="/synthetic/worker" if kind == "path" else None)
                if kind == "inter-agent": b.inter_agent()
                self.attributed_user(b, text, "current")
                items, _ = self.parse(b.recs)
                self.assertEqual(_user_origins(items), {text: "agent"})

    def test_mcp_and_mixed_item_metadata_do_not_promote_adjacent_items(self):
        b = make.CodexRecs("0c000000-0000-7000-8000-0000000000c3")
        b.meta(); b.started("current")
        row = self.attributed_user(b, "synthetic first", "current")
        row["payload"]["content"].append({"type": "input_text", "text": "synthetic second"})
        passthrough = row["payload"]["internal_chat_message_metadata_passthrough"]
        passthrough["content_item_kinds"].append("user.text")
        passthrough["content_item_metadata"].append({"provenance": {"type": "agent"}})
        items, _ = self.parse(b.recs)
        users = [i[1] for i in items if i[0] == "ev" and i[1].get("role") == "user"]
        self.assertEqual([(ev["block"], ev["origin"]) for ev in users], [(0, "unknown"), (1, "unknown")])

    def test_resume_at_every_record_boundary(self):
        b, _, _ = make.codex_origin_cases()
        L = list(_lines(b.recs))
        whole, _ = self.parse(None, lines=L)
        for k in range(1, len(L)):
            with self.subTest(split=k):
                a, st = self.parse(None, lines=L[:k])
                st = json.loads(json.dumps(st))          # as stored in the cursor row
                c, _ = self.parse(None, st, lines=L[k:])
                self.assertEqual(a + c, whole)

    def test_state_from_before_turn_binding_does_not_promote(self):
        # a cursor written by the previous parser has trig/turn but no trig_turn
        legacy = {"sid": "0c000000-0000-7000-8000-0000000000b1", "trig": "composer", "iap": None,
                  "turn": "t-old", "tsrc": "user"}
        b = make.CodexRecs("0c000000-0000-7000-8000-0000000000b1")
        b.user("resumed after an upgrade")
        items, _ = self.parse(b.recs, legacy)
        self.assertEqual(_user_origins(items), {"resumed after an upgrade": "unknown"})

    def test_unbound_inter_agent_flag_from_before_binding_does_not_promote(self):
        # a cursor written by the previous parser carries a pending flag bound to no turn
        legacy = {"sid": "0c000000-0000-7000-8000-0000000000b5", "turn": "t-old", "trig_turn": "t-old",
                  "trig": "composer", "iap": None, "tsrc": "user", "iacm": True}
        b = make.CodexRecs("0c000000-0000-7000-8000-0000000000b5")
        b.user("resumed with an old pending flag")
        items, _ = self.parse(b.recs, legacy)
        self.assertEqual(_user_origins(items), {"resumed with an old pending flag": "unknown"})

    def test_pending_inter_agent_boundaries_across_a_cursor(self):
        # each boundary case, split right after the metadata and resumed from serialized state
        for boundary, tail_turn, want in (("done", None, "unknown"), ("context", None, "unknown"),
                                          ("none", "t-other", "unknown"), ("none", "t1", "agent"),
                                          ("none", None, "agent")):
            with self.subTest(boundary=boundary, turn=tail_turn):
                b = make.CodexRecs("0c000000-0000-7000-8000-0000000000b6")
                b.meta()
                b.started("t1")
                b.inter_agent()
                split = len(b.recs)
                b.assistant("an assistant reply in between")
                if boundary == "done":
                    b.done("t1")
                elif boundary == "context":
                    b.context("t2")
                b.user("the next user-shaped message", turn=tail_turn)
                L = list(_lines(b.recs))
                whole, _ = self.parse(None, lines=L)
                a, st = self.parse(None, lines=L[:split])
                c, _ = self.parse(None, json.loads(json.dumps(st)), lines=L[split:])
                self.assertEqual(a + c, whole)
                self.assertEqual(_user_origins(whole), {"the next user-shaped message": want})

    def test_inter_agent_without_turn_identity_binds_nothing(self):
        # metadata recorded with no turn id, then a turn-less user message, split right after
        # the metadata and resumed from serialized state: a missing turn is not the same turn
        b = make.CodexRecs("0c000000-0000-7000-8000-0000000000b7")
        b.meta()
        b.inter_agent()
        split = len(b.recs)
        b.assistant("an assistant reply in between")
        b.user("no turn on either side")
        L = list(_lines(b.recs))
        whole, _ = self.parse(None, lines=L)
        a, st = self.parse(None, lines=L[:split])
        st = json.loads(json.dumps(st))
        self.assertIsNone(st.get("iacm"))
        c, _ = self.parse(None, st, lines=L[split:])
        self.assertEqual(a + c, whole)
        self.assertEqual(_user_origins(whole), {"no turn on either side": "unknown"})
        # a cursor already holding an unbound [None] marker does not promote either
        legacy = {"sid": "0c000000-0000-7000-8000-0000000000b7", "tsrc": "user", "iacm": [None]}
        items, _ = self.parse(None, legacy, lines=list(_lines(b.recs[-1:])))
        self.assertEqual(_user_origins(items), {"no turn on either side": "unknown"})

    def resumed_everywhere(self, recs):
        """Whole-file output; split at every record boundary and resumed from serialized
        state gives the same events (same pointers, turns, origins) and the same end state."""
        L = list(_lines(recs))
        whole, end = self.parse(None, lines=L)
        end = json.loads(json.dumps(end))
        for k in range(1, len(L)):
            with self.subTest(split=k):
                a, st = self.parse(None, lines=L[:k])
                c, st2 = self.parse(None, json.loads(json.dumps(st)), lines=L[k:])
                self.assertEqual(a + c, whole)
                self.assertEqual(json.loads(json.dumps(st2)), end)
        return whole, end

    @staticmethod
    def evs(items):
        return [i[1] for i in items if i[0] == "ev"]

    def user_turns(self, items):
        return [(e["text"], e["origin"], e["turn"]) for e in self.evs(items)
                if e.get("role") == "user" and e.get("block") == 0]

    def test_completed_turn_is_not_borrowed_by_later_metadata(self):
        b = make.CodexRecs("0c000000-0000-7000-8000-0000000000b8")
        b.meta()
        b.started("old")
        b.done("old")
        b.inter_agent()
        b.user("unbound later input")
        b.user("names the completed turn", turn="old")
        whole, end = self.resumed_everywhere(b.recs)
        self.assertEqual(self.user_turns(whole), [("unbound later input", "unknown", None),
                                                  ("names the completed turn", "unknown", "old")])
        meta = [e for e in self.evs(whole) if e["kind"] == "inter_agent_communication_metadata"]
        self.assertEqual([e["turn"] for e in meta], [None])
        self.assertIsNone(end.get("turn"))
        self.assertIsNone(end.get("iacm"))

    def test_new_context_replaces_the_old_turn_identity(self):
        # metadata and a turn-less input after another turn's context belong to that turn,
        # never to the old one; the old turn's attribution does not carry over
        for repeat in (False, True):
            with self.subTest(repeated_context=repeat):
                b = make.CodexRecs("0c000000-0000-7000-8000-0000000000b9")
                b.meta()
                b.started("old", trigger="exec")
                b.context("new")
                b.inter_agent()
                if repeat:
                    b.context("new")                    # the same context again is not a new turn
                b.user("input after the new context")
                b.user("second input, marker consumed")
                b.user("names the replaced turn", turn="old")
                whole, end = self.resumed_everywhere(b.recs)
                self.assertEqual(self.user_turns(whole), [("input after the new context", "agent", "new"),
                                                          ("second input, marker consumed", "unknown", "new"),
                                                          ("names the replaced turn", "unknown", "old")])
                after = [e for e in self.evs(whole) if e["kind"] != "session_meta"][1:]
                self.assertEqual({e["turn"] for e in after if e.get("text") != "names the replaced turn"}, {"new"})
                self.assertEqual(end.get("turn"), "new")
                self.assertIsNone(end.get("trig_turn"))

    def test_repeated_same_turn_context_keeps_pending_metadata(self):
        b = make.CodexRecs("0c000000-0000-7000-8000-0000000000ba")
        b.meta()
        b.started("t1")
        b.context("t1")
        b.inter_agent()
        b.context("t1")
        b.user("same turn after a repeated context")
        whole, _ = self.resumed_everywhere(b.recs)
        self.assertEqual(self.user_turns(whole), [("same turn after a repeated context", "agent", "t1")])

    def test_explicit_invalid_turn_ids_do_not_fall_back(self):
        for bad in ("", None, 0, [], {}):
            with self.subTest(turn_id=bad):
                # a user message supplying an invalid id is no turn: not the pending marker's
                b = make.CodexRecs("0c000000-0000-7000-8000-0000000000bb")
                b.meta()
                b.started("old")
                b.inter_agent()
                r = b.user("supplies an invalid turn id")
                r["payload"]["internal_chat_message_metadata_passthrough"] = {"turn_id": bad}
                b.user("turn-less, still in old")
                whole, _ = self.resumed_everywhere(b.recs)
                self.assertEqual(self.user_turns(whole), [("supplies an invalid turn id", "unknown", None),
                                                          ("turn-less, still in old", "agent", "old")])
                # metadata supplying an invalid id binds nothing
                b = make.CodexRecs("0c000000-0000-7000-8000-0000000000bc")
                b.meta()
                b.started("old")
                b.inter_agent()["payload"]["turn_id"] = bad
                b.user("after metadata with an invalid id")
                whole, end = self.resumed_everywhere(b.recs)
                self.assertEqual(self.user_turns(whole), [("after metadata with an invalid id", "unknown", "old")])
                self.assertIsNone(end.get("iacm"))
                # a context supplying an invalid id (or none) ends the old turn and sets none
                for ctx_payload in ({"turn_id": bad, "cwd": "/workspace/demo/beta"}, {"cwd": "/workspace/demo/beta"}):
                    b = make.CodexRecs("0c000000-0000-7000-8000-0000000000bd")
                    b.meta()
                    b.started("old", trigger="exec")
                    b.inter_agent()
                    b.rec("turn_context", ctx_payload)
                    b.inter_agent()
                    b.user("after a context with no valid id")
                    whole, end = self.resumed_everywhere(b.recs)
                    self.assertEqual(self.user_turns(whole), [("after a context with no valid id", "unknown", None)])
                    self.assertEqual([e["turn"] for e in self.evs(whole)][-4:], ["old", None, None, None])
                    self.assertIsNone(end.get("turn"))
                    self.assertIsNone(end.get("iacm"))
                # a task_started supplying an invalid id establishes no turn
                b = make.CodexRecs("0c000000-0000-7000-8000-0000000000be")
                b.meta()
                b.started("old")
                b.rec("event_msg", {"type": "task_started", "turn_id": bad,
                                    "turn_attribution": {"turn_trigger": "exec"}})
                b.inter_agent()
                b.user("after a start with an invalid id")
                whole, end = self.resumed_everywhere(b.recs)
                self.assertEqual(self.user_turns(whole), [("after a start with an invalid id", "unknown", None)])
                self.assertIsNone(end.get("turn"))

    def test_agent_thread_against_composer_is_not_human(self):
        b = make.CodexRecs("0c000000-0000-7000-8000-0000000000b2")
        b.meta(thread_source="automation")
        b.started("t1")
        b.user("composer in an automation thread")
        b.started("t2", trigger=None)
        b.user("automation thread, no trigger")
        items, _ = self.parse(b.recs)
        self.assertEqual(_user_origins(items), {"composer in an automation thread": "unknown",
                                                "automation thread, no trigger": "agent"})

    def test_inter_agent_flag_is_bounded_by_the_turn(self):
        b = make.CodexRecs("0c000000-0000-7000-8000-0000000000b3")
        b.meta()
        b.started("t1")
        b.inter_agent()
        b.assistant("no user message follows in this turn")
        b.done("t1")
        b.started("t2")
        b.user("next turn's composer text")
        items, _ = self.parse(b.recs)
        # not carried into the next turn as agent; composer does not make it human either
        self.assertEqual(_user_origins(items), {"next turn's composer text": "unknown"})


class TestOriginEndToEnd(Base):
    """Synthetic fixture ingest -> query -> append -> rebuild, in a disposable data dir."""

    TID = "0c000000-0000-7000-8000-0000000000a1"

    def test_app_tool_outgoing_witness_ingest_said_and_rebuild(self):
        b = make.CodexRecs(self.TID)
        b.meta(); b.started("relay-turn", trigger="app_tool_send_message")
        b.user("witness avocet first request", turn="relay-turn")
        b.user("witness avocet second request", turn="relay-turn")
        b.write(self.codex)
        self.assertEqual(self.ingest()["errors"], 0)
        split = len(b.recs)
        b.inter_agent()["payload"]["trigger_turn"] = False
        b.assistant("outgoing message already delivered")
        b.user("witness avocet third request", turn="relay-turn")
        b.write(self.codex, recs=b.recs[split:], mode="a")
        self.assertEqual(self.ingest()["errors"], 0)
        rows = self.ev("s.sid=? AND e.role='user'", (self.TID,))
        self.assertEqual([r["origin"] for r in rows], ["unknown"] * 3)
        rc, out = self.hist("said", "witness avocet", "--client", "codex", "--json")
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(json.loads(out)["hits"]), 3)
        dest = os.path.join(self.tmp, "rebuilt.db")
        self.assertEqual(rebuild(self.cfg(), dest)["errors"], 0)
        with self.db(dest) as c:
            self.assertEqual(c.execute("SELECT origin FROM event WHERE role='user'").fetchall(),
                             [("unknown",)] * 3)

    def test_agent_created_thread_remote_input_said_and_rebuild(self):
        tid = "0c000000-0000-7000-8000-0000000000a2"
        b = make.CodexRecs(tid)
        b.meta(thread_source="agent_created_thread")
        b.started("kickoff-turn", trigger="queue", iap="/synthetic/coordinator")
        b.user("kickoff harbour beacon task", turn="kickoff-turn")
        b.done("kickoff-turn")
        b.started("remote-turn", trigger="remote_ios")
        row1 = TestCodexOriginSequence.attributed_user(b, "harbour lantern memo first", "remote-turn", sources=0)
        row1["metadata"].pop("mcp_attribution", None)
        b.write(self.codex)
        self.assertEqual(self.ingest()["errors"], 0)
        split = len(b.recs)
        b.rec("response_item", {"type": "function_call", "namespace": "codex_app",
                                "name": "send_message_to_thread",
                                "arguments": "{\"thread_id\":\"synthetic-peer-1\",\"message\":\"ping\"}",
                                "call_id": "call-send-1"})
        b.rec("response_item", {"type": "function_call_output", "name": "codex_app.send_message_to_thread",
                                "call_id": "call-send-1", "output": "{\"ok\":true}"})
        b.rec("response_item", {"type": "function_call", "namespace": "codex_app",
                                "name": "send_message_to_thread",
                                "arguments": "{\"thread_id\":\"synthetic-peer-2\",\"message\":\"ping\"}",
                                "call_id": "call-send-2"})
        b.rec("response_item", {"type": "function_call_output", "name": "codex_app.send_message_to_thread",
                                "call_id": "call-send-2", "output": "{\"ok\":true}"})
        row2 = TestCodexOriginSequence.attributed_user(b, "harbour lantern memo second", "remote-turn", sources=0)
        row2["metadata"].pop("mcp_attribution", None)
        b.write(self.codex, recs=b.recs[split:], mode="a")
        self.assertEqual(self.ingest()["errors"], 0)
        self.assertEqual(self.ev("s.sid=? AND e.origin='human'", (tid,)), [])
        self.assertEqual(self.origins(tid), {
            "kickoff harbour beacon task": "agent",
            "harbour lantern memo first": "unknown",
            "harbour lantern memo second": "unknown",
        })
        tool_rows = self.ev("s.sid=? AND e.kind='tool_result' ORDER BY CAST(e.native AS INT)", (tid,))
        self.assertEqual(
            [(r["call_id"], r["tool"], r["origin"]) for r in tool_rows],
            [("call-send-1", "codex_app.send_message_to_thread", "agent"),
             ("call-send-2", "codex_app.send_message_to_thread", "agent")],
        )
        rc, out = self.hist("said", "harbour lantern memo", "--who", "human", "--client", "codex")
        self.assertEqual(rc, 0, out)
        self.assertIn("unknown origin (not proven human): 2", out)
        self.assertNotIn("== human", out)
        rc, out = self.hist("said", "harbour lantern memo", "--who", "human", "--client", "codex", "--json")
        self.assertEqual(rc, 0, out)
        hits = json.loads(out)["hits"]
        self.assertEqual([(h["origin"], h["role"]) for h in hits], [("unknown", "user"), ("unknown", "user")])
        rc, out = self.hist("said", "kickoff harbour beacon task", "--who", "human", "--client", "codex")
        self.assertEqual(rc, 1, out)
        self.assertIn("1 agent-origin match(es) hidden", out)
        self.assertNotIn("== human", out)
        dest = os.path.join(self.tmp, "rebuilt-agent-created.db")
        self.assertEqual(rebuild(self.cfg(), dest)["errors"], 0)
        rc, out = self.hist("compare", self.cfg().db_path, dest)
        self.assertEqual(rc, 0, out)
        res = json.loads(out)
        self.assertEqual(res["only_a"] + res["only_b"] + res["attr_diff"], 0, out)

    def test_mail_doorbell_ingest_said_and_rebuild(self):
        tid = "0c000000-0000-7000-8000-0000000000a3"
        bell = _bell(lane="harbourlane", ring="9")
        mention = "harbourlane note, quoted: " + _bell(lane="harbourlane")
        approval = "harbour approval: yes go ahead"
        b = make.CodexRecs(tid)
        b.meta(thread_source="agent_created_thread")
        b.started("remote-turn", trigger="remote_ios")
        b.user(approval, turn="remote-turn")
        b.write(self.codex)
        self.assertEqual(self.ingest()["errors"], 0)
        split = len(b.recs)
        b.user(bell, turn="remote-turn")
        b.user(mention, turn="remote-turn")
        b.done("remote-turn")
        b.write(self.codex, recs=b.recs[split:], mode="a")
        self.assertEqual(self.ingest()["errors"], 0)
        self.assertEqual(self.ev("s.sid=? AND e.origin='human'", (tid,)), [])
        self.assertEqual(self.origins(tid), {approval: "unknown", bell: "agent", mention: "unknown"})
        rc, out = self.hist("said", "harbour approval", "--who", "human", "--client", "codex")
        self.assertEqual(rc, 0, out)
        self.assertIn("unknown origin (not proven human): 1", out)
        self.assertNotIn("== human", out)
        rc, out = self.hist("said", "harbourlane", "--who", "human", "--client", "codex")
        self.assertEqual(rc, 0, out)
        self.assertIn("1 agent-origin match(es) hidden", out)
        self.assertIn("unknown origin (not proven human): 1", out)
        self.assertNotIn("== human", out)
        rc, out = self.hist("said", "harbourlane", "--who", "human", "--client", "codex", "--json")
        self.assertEqual(rc, 0, out)
        self.assertEqual([(h["origin"], h["role"]) for h in json.loads(out)["hits"]], [("unknown", "user")])
        dest = os.path.join(self.tmp, "rebuilt-doorbell.db")
        self.assertEqual(rebuild(self.cfg(), dest)["errors"], 0)
        rc, out = self.hist("compare", self.cfg().db_path, dest)
        self.assertEqual(rc, 0, out)
        res = json.loads(out)
        self.assertEqual(res["only_a"] + res["only_b"] + res["attr_diff"], 0, out)

    def origins(self, sid):
        return {r["text"]: r["origin"] for r in self.ev(
            "s.sid=? AND e.role IN ('user','queue') AND e.block=0 AND e.text IS NOT NULL", (sid,))}

    def test_codex_cases_append_query_rebuild(self):
        b, exp, split = make.codex_origin_cases(self.TID)
        b.write(self.codex, b.recs[:split])
        self.ingest()
        first = self.origins(self.TID)
        self.assertEqual(first["solo heron waits by the reeds"], "unknown")
        self.assertEqual(first["first pangolin note"], "unknown")    # the turn's only candidate so far: not proof
        ids1 = self.ids()

        b.write(self.codex, b.recs[split:], mode="a")
        st = self.ingest()
        self.assertEqual(st["errors"], 0)
        self.assertEqual(self.origins(self.TID), exp)
        self.assertLessEqual(ids1, self.ids())
        before = {r["id"]: (r["origin"], r["turn"], r["off"], r["obj"]) for r in self.ev("1=1")}
        self.assertEqual(self.ingest()["events"], 0)
        self.assertEqual({r["id"]: (r["origin"], r["turn"], r["off"], r["obj"]) for r in self.ev("1=1")}, before)

        humans = {r["text"] for r in self.ev("s.client='codex' AND e.origin='human'")}
        self.assertEqual(humans, set())                    # intentional: no invented Codex humans

        for words in ("solo heron waits", "composer lemur request", "mcp delivered okapi"):
            rc, out = self.hist("said", words, "--who", "human")
            self.assertIn("unknown origin (not proven human): 1", out)
            self.assertNotIn("== human", out)
        rc, out = self.hist("said", "first pangolin note", "--who", "human")
        self.assertIn("unknown origin (not proven human): 1", out)
        self.assertNotIn("== human", out)
        rc, out = self.hist("said", "queued by agent walrus", "--who", "human")
        self.assertIn("1 agent-origin match(es) hidden", out)
        self.assertNotIn("== human", out)
        rc, out = self.hist("search", "pangolin", "--origin", "human", "--json")
        self.assertEqual(rc, 1, out)
        rc, out = self.hist("search", "heron", "--origin", "human", "--json")
        self.assertEqual(rc, 1, out)
        rc, out = self.hist("search", "heron", "--origin", "unknown", "--json")
        self.assertEqual([h["origin"] for h in json.loads(out)["hits"]], ["unknown"])
        pang = self.ev("s.sid=? AND e.text='second pangolin note'", (self.TID,))[0]
        eid = "codex:%s:%s:0" % (self.TID, pang["native"])
        rc, out = self.hist("show", eid)
        self.assertIn("second pangolin note", out)
        rc, out = self.hist("trace", eid)
        self.assertIn("second pangolin note", out)        # raw record pointer intact

        newdb = os.path.join(self.tmp, "rebuilt.db")
        rebuild(self.cfg(), newdb)                         # one-shot parse of the archive
        rc, out = self.hist("compare", self.cfg().db_path, newdb)
        res = json.loads(out)
        self.assertEqual(res["only_a"] + res["only_b"] + res["attr_diff"], 0, out)

    def test_codex_fork_replay_makes_no_new_author_claim(self):
        b, exp, _ = make.codex_origin_cases(self.TID)
        b.write(self.codex)
        make.codex_fork(self.codex, b.recs, parent=self.TID)
        self.ingest()
        child = self.ev("s.sid='0a000000-0000-7000-8000-0000000000f1' AND e.alias_of IS NOT NULL")
        self.assertGreater(len(child), 20)
        for r in child:
            root = self.ev("e.id=?", (r["alias_of"],))[0]
            self.assertEqual(r["origin"], root["origin"], r["text"])
        own = self.ev("s.sid='0a000000-0000-7000-8000-0000000000f1' AND e.role='user' AND e.alias_of IS NULL "
                      "AND e.text LIKE 'In the fork%'")
        self.assertEqual([r["origin"] for r in own], ["unknown"])
        rc, out = self.hist("said", "solo heron waits", "--who", "human")
        self.assertIn("unknown origin (not proven human): 1", out)
        self.assertNotIn("== human", out)
        self.assertIn("(+1 replay alias)", out)

    def test_claude_queue_relation_does_not_set_origin(self):
        path, exp = make.claude_queue_cases(self.claude)
        self.ingest()
        sid = "44444444-4444-4444-8444-444444444444"
        q = {r["text"]: r for r in self.ev("s.sid=? AND e.role='queue'", (sid,))}
        self.assertEqual({t: r["origin"] for t, r in q.items()}, exp)
        for text in ("queue matches a human line", "queue matches a meta line", "giraffe twice over",
                     "queued with no origin at all"):
            target = self.ev("e.id=?", (q[text]["relates_to"],))[0]
            self.assertEqual(target["text"], text)
        self.assertEqual(self.ev("e.id=?", (q["queue matches a meta line"]["relates_to"],))[0]["origin"], "agent")
        rc, out = self.hist("said", "giraffe twice over", "--who", "human")
        self.assertIn("== human: 1", out)                  # the typed record, not the queue entry
        self.assertIn("unknown origin (not proven human): 1", out)
        newdb = os.path.join(self.tmp, "rebuilt.db")
        rebuild(self.cfg(), newdb)
        rc, out = self.hist("compare", self.cfg().db_path, newdb)
        self.assertEqual(rc, 0, out)

    def test_claude_malformed_origin_indexes_as_unknown(self):
        path, exp = make.claude_malformed_origin_cases(self.claude)
        sid = "66666666-6666-4666-8666-666666666666"
        st = self.ingest()
        self.assertEqual(st["errors"], 0)
        self.assertEqual(self.origins(sid), exp)         # the whole file indexed, no rollback
        self.assertEqual(self.ingest()["events"], 0)
        rc, out = self.hist("said", "empty list kind against human turn", "--who", "human")
        self.assertIn("unknown origin (not proven human): 1", out)
        self.assertNotIn("== human", out)
        newdb = os.path.join(self.tmp, "rebuilt.db")
        rebuild(self.cfg(), newdb)
        rc, out = self.hist("compare", self.cfg().db_path, newdb)
        self.assertEqual(rc, 0, out)
        c = self.db(newdb)
        got = dict(c.execute("SELECT e.text, e.origin FROM event e JOIN sess s ON s.id=e.sess WHERE s.sid=? "
                             "AND e.role IN ('user','queue') AND e.block=0 AND e.text IS NOT NULL", (sid,)))
        c.close()
        self.assertEqual(got, exp)


class TestZstPaths(Base):
    @unittest.skipUnless(ZSTD, "zstd not installed")
    def test_streaming_and_in_memory_agree(self):
        from history import ingest as ingest_mod
        p, _ = make.codex_session(self.codex, tid="0a000000-0000-7000-8000-00000000000z", name="rollout-z.jsonl")
        subprocess.run([ZSTD, "-q", "--rm", p], check=True)
        self.ingest()
        mem_ids = self.ids()
        shutil.rmtree(os.path.join(self.tmp, "data"))
        old = ingest_mod.ZST_IN_MEMORY
        ingest_mod.ZST_IN_MEMORY = 0
        try:
            self.ingest()
        finally:
            ingest_mod.ZST_IN_MEMORY = old
        self.assertEqual(self.ids(), mem_ids)
        offs = [r["off"] for r in self.ev("1=1 ORDER BY e.off")]
        self.assertEqual(offs[0], 0)


class TestSourceBoundary(Base):
    def canary_archive_bytes(self):
        raw = self.cfg().raw_dir
        out = bytearray()
        for d, _, names in os.walk(raw):
            for name in names:
                with open(os.path.join(d, name), "rb") as f:
                    out.extend(f.read())
        return out

    def test_symlink_file_is_excluded_from_scan_and_explicit_import(self):
        outside = os.path.join(self.tmp, "outside.jsonl")
        marker = b"SYMLINK_SOURCE_CANARY"
        with open(outside, "wb") as f:
            f.write(b'{"canary":"' + marker + b'"}\n')
        linked = os.path.join(self.claude, "linked.jsonl")
        os.symlink(outside, linked)
        ing = Ingester(self.cfg())
        self.assertEqual(list(ing.scan()), [])
        self.assertEqual(ing.resolve([linked]), [])
        self.assertEqual(ing.run()["files_seen"], 0)
        self.assertNotIn(marker, self.canary_archive_bytes())
        ing.db.close()

    def test_explicit_parent_link_is_rejected_but_regular_file_imports(self):
        outside_dir = os.path.join(self.tmp, "outside")
        os.makedirs(outside_dir)
        marker = b"PARENT_LINK_CANARY"
        target = os.path.join(outside_dir, "linked.jsonl")
        with open(target, "wb") as f:
            f.write(b'{"canary":"' + marker + b'"}\n')
        linked_dir = os.path.join(self.claude, "linked-dir")
        os.symlink(outside_dir, linked_dir)
        linked = os.path.join(linked_dir, "linked.jsonl")
        regular = make.claude_session(self.claude)
        ing = Ingester(self.cfg())
        self.assertEqual([p for _, p, _ in ing.scan()], [regular])
        self.assertEqual(len(ing.resolve([linked, regular])), 2)
        result = ing.run(ing.resolve([linked, regular]))
        self.assertEqual(result["errors"], 1)
        self.assertGreater(result["events"], 0)
        self.assertNotIn(marker, self.canary_archive_bytes())
        ing.db.close()

    def test_replacement_after_discovery_is_not_archived(self):
        original = make.claude_session(self.claude)
        outside = os.path.join(self.tmp, "outside.jsonl")
        marker = b"REPLACEMENT_CANARY"
        with open(outside, "wb") as f:
            f.write(b'{"canary":"' + marker + b'"}\n')
        ing = Ingester(self.cfg())
        discovered = ing.resolve([original])
        os.unlink(original)
        os.symlink(outside, original)
        self.assertEqual(ing.run(discovered)["errors"], 1)
        self.assertNotIn(marker, self.canary_archive_bytes())
        os.unlink(original)
        regular = make.claude_session(self.claude)
        self.assertEqual(regular, original)
        ing2 = Ingester(self.cfg())
        result = ing2.run(ing2.resolve([regular]))
        self.assertEqual(result["errors"], 0)
        self.assertGreater(result["events"], 0)
        ing.db.close()
        ing2.db.close()

    def test_same_inode_append_after_discovery_is_ingested(self):
        original = make.claude_session(self.claude)
        ing = Ingester(self.cfg())
        discovered = ing.resolve([original])
        self.assertEqual(len(discovered), 1)
        before = discovered[0][2]
        marker = b'SAME_INODE_APPEND_CANARY'
        with open(original, "ab") as f:
            f.write(b'{"type":"brand-new-record-type","canary":"' + marker + b'"}\n')
        after = os.stat(original)
        self.assertEqual((after.st_dev, after.st_ino), (before.st_dev, before.st_ino))
        self.assertGreater(after.st_size, before.st_size)
        result = ing.run(discovered)
        self.assertEqual(result["errors"], 0)
        self.assertIn(marker, self.canary_archive_bytes())
        self.assertEqual(ing._cursor(original)["size"], after.st_size)
        ing.db.close()

    def test_regular_replacement_after_discovery_is_not_archived(self):
        original = make.claude_session(self.claude)
        replacement = os.path.join(self.tmp, "replacement.jsonl")
        marker = b"REGULAR_REPLACEMENT_CANARY"
        with open(replacement, "wb") as f:
            f.write(b'{"canary":"' + marker + b'"}\n')
        ing = Ingester(self.cfg())
        discovered = ing.resolve([original])
        os.replace(replacement, original)
        self.assertEqual(ing.run(discovered)["errors"], 1)
        self.assertNotIn(marker, self.canary_archive_bytes())
        ing.db.close()

    def test_configured_root_link_is_supported_and_retarget_is_detected(self):
        original = make.claude_session(self.claude)
        root_link = os.path.join(self.tmp, "configured-root")
        os.symlink(self.claude, root_link)
        cfg = self.cfg()
        cfg.sources[0]["root"] = root_link
        via_root = os.path.join(root_link, os.path.relpath(original, self.claude))
        ing = Ingester(cfg)
        discovered = ing.resolve([via_root])
        self.assertEqual(len(discovered), 1)
        other = os.path.join(self.tmp, "other-root")
        shutil.copytree(self.claude, other)
        os.unlink(root_link)
        os.symlink(other, root_link)
        self.assertEqual(ing.run(discovered)["errors"], 1)
        self.assertEqual(ing.stats["bytes_archived"], 0)
        os.unlink(root_link)
        os.symlink(self.claude, root_link)
        ing2 = Ingester(cfg)
        result = ing2.run(ing2.resolve([via_root]))
        self.assertEqual(result["errors"], 0)
        self.assertGreater(result["events"], 0)
        ing.db.close()
        ing2.db.close()

    @unittest.skipUnless(ZSTD, "zstd not installed")
    def test_zst_replacement_is_rejected_in_both_copy_paths(self):
        from history import ingest as ingest_mod
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                suffix = "stream" if streaming else "memory"
                tid = "0a000000-0000-7000-8000-0000000000" + ("b" if streaming else "a")
                plain, _ = make.codex_session(self.codex, tid=tid,
                                              name="rollout-" + suffix + ".jsonl")
                subprocess.run([ZSTD, "-q", "--rm", plain], check=True)
                source = plain + ".zst"
                with open(source, "rb") as f:
                    original_bytes = f.read()
                ing = Ingester(self.cfg())
                discovered = ing.resolve([source])
                self.assertEqual(len(discovered), 1)
                replacement = os.path.join(self.tmp, "replacement-" + suffix + ".jsonl")
                with open(replacement, "wb") as f:
                    f.write(b'{"canary":"ZST_REPLACEMENT_CANARY"}\n')
                subprocess.run([ZSTD, "-q", "--rm", replacement], check=True)
                os.replace(replacement + ".zst", source)
                limit = 0 if streaming else ingest_mod.ZST_IN_MEMORY
                archive_before = self.canary_archive_bytes()
                with mock.patch.object(ingest_mod, "ZST_IN_MEMORY", limit):
                    result = ing.run(discovered)
                self.assertEqual(result["errors"], 1)
                self.assertEqual(result["bytes_archived"], 0)
                self.assertEqual(self.canary_archive_bytes(), archive_before)
                ing.db.close()

                with open(source, "wb") as f:
                    f.write(original_bytes)
                ing2 = Ingester(self.cfg())
                with mock.patch.object(ingest_mod, "ZST_IN_MEMORY", limit):
                    result = ing2.run(ing2.resolve([source]))
                self.assertEqual(result["errors"], 0)
                self.assertGreater(result["events"], 0)
                self.assertEqual(result["bytes_archived"], len(original_bytes))
                ing2.db.close()

    @unittest.skipUnless(ZSTD, "zstd not installed")
    def test_zst_symlink_source_is_excluded(self):
        plain, _ = make.codex_session(self.codex, name="rollout-linked.jsonl")
        subprocess.run([ZSTD, "-q", "--rm", plain], check=True)
        outside = plain + ".zst"
        linked = os.path.join(self.codex, "linked.jsonl.zst")
        os.symlink(outside, linked)
        ing = Ingester(self.cfg())
        self.assertNotIn(linked, [p for _, p, _ in ing.scan()])
        self.assertEqual(ing.resolve([linked]), [])
        self.assertEqual(ing.run()["errors"], 0)
        ing.db.close()


class TestFaults(Base):
    """Each scenario ends with no loss, no duplicate events and a valid cursor."""

    def expected_ids(self, files):
        """Event ids from a clean ingest of the given final source files."""
        t2 = tempfile.mkdtemp(prefix="hist-clean-", dir=os.environ.get("CONTINUITY_TEST_TMP"))
        try:
            for src in files:
                rel = os.path.relpath(src, self.tmp)
                dst = os.path.join(t2, rel)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy(src, dst)
            cp = os.path.join(t2, "config.toml")
            with open(cp, "w") as f:
                f.write(make.config_text(t2, ZSTD))
            ing = Ingester(config.load(cp))
            ing.run()
            return set(r[0] for r in ing.db.execute("SELECT %s FROM event e JOIN sess s ON s.id=e.sess" % cli.EID))
        finally:
            shutil.rmtree(t2, ignore_errors=True)

    def assert_clean(self, files):
        got = self.ids()
        want = self.expected_ids(files)
        self.assertEqual(got - want, set(), "unexpected events")
        self.assertEqual(want - got, set(), "lost events")
        r = verify(self.cfg(), schema.connect(self.cfg().db_path), behind_grace_s=-1)
        self.assertEqual(r["mismatches"], [])
        self.assertEqual(r["cursors"]["beyond_archive"], 0)
        self.assertEqual(r["sources"]["behind"], 0, r["findings"])

    def test_half_written_last_line(self):
        p = make.claude_session(self.claude)
        with open(p) as f:
            full = f.read()
        lines = full.splitlines(True)
        head = "".join(lines[:-1])
        half = lines[-1][: len(lines[-1]) // 2]
        with open(p, "w") as f:
            f.write(head + half)
        st = self.ingest()
        self.assertEqual(st["pending_tails"], 1)
        self.assertEqual(len(self.ev("e.kind='brand-new-record-type'")), 0)
        with open(p, "a") as f:
            f.write(lines[-1][len(half):])
        self.ingest()
        self.assertEqual(len(self.ev("e.kind='brand-new-record-type'")), 1)
        self.assert_clean([p])

    def test_append_incremental(self):
        p = make.claude_session(self.claude)
        self.ingest()
        n1 = len(self.ids())
        make._w(p, [dict(type="user", uuid=make._u(7777), sessionId="11111111-1111-4111-8111-111111111111",
                         timestamp="2030-01-02T12:00:00.000Z", message={"role": "user", "content": "late ostrich"})],
                mode="a")
        st = self.ingest()
        self.assertEqual(st["events"], 1)
        self.assertEqual(len(self.ids()), n1 + 1)
        self.assert_clean([p])

    def test_targeted_path_ingest(self):
        p = make.claude_session(self.claude)
        q, _ = make.codex_session(self.codex)
        rc = subprocess.run([HIST, "--config", self.cfgpath, "ingest", "--quiet", "--path", p]).returncode
        self.assertEqual(rc, 0)
        c = self.db()
        self.assertEqual([r[0] for r in c.execute("SELECT DISTINCT client FROM sess")], ["claude-code"])
        outside = os.path.join(self.tmp, "outside-source.jsonl")
        shutil.copyfile(p, outside)  # valid synthetic JSONL, present before the boundary check
        self.assertTrue(os.path.isfile(outside))
        for source in self.cfg().sources:
            self.assertNotEqual(os.path.commonpath([outside, source["root"]]), source["root"])
        with open(outside) as stream:
            self.assertEqual(json.loads(stream.readline())["type"], "user")
        subprocess.run([HIST, "--config", self.cfgpath, "ingest", "--quiet", "--path", outside], check=True)
        self.assertEqual(c.execute("SELECT COUNT(*) FROM cursor").fetchone()[0], 1)

    def test_truncate_new_generation(self):
        p = make.claude_session(self.claude, n_extra=20)
        self.ingest()
        before = self.ids()
        with open(p) as f:
            lines = f.readlines()
        with open(p, "w") as f:
            f.writelines(lines[:10])
        st = self.ingest()
        self.assertEqual(st["new_generations"], 1)
        self.assertEqual(st["events"], 0)                     # identity prevents duplicates
        self.assertEqual(self.ids(), before)                   # nothing archived is lost
        A = os.path.join(self.cfg().raw_dir, "claude-code", "-home-demo-alpha", "11111111-1111-4111-8111-111111111111")
        self.assertTrue(os.path.exists(os.path.join(A, "g000001.s000001.jsonl")))
        self.assertTrue(os.path.exists(os.path.join(A, "g000002.s000001.jsonl")))
        # growing again after truncation continues in generation 2
        make._w(p, [dict(type="user", uuid=make._u(8888), sessionId="11111111-1111-4111-8111-111111111111",
                         timestamp="2030-01-02T12:00:00.000Z", message={"role": "user", "content": "after truncate"})],
                mode="a")
        st = self.ingest()
        self.assertEqual(st["events"], 1)
        self.assertEqual(st["new_generations"], 0)

    def test_same_inode_replace(self):
        p = make.claude_session(self.claude, n_extra=6)
        self.ingest()
        before = self.ids()
        ino = os.stat(p).st_ino
        with open(p) as f:
            data = f.read()
        changed = data.replace("otters", "beavers")
        self.assertEqual(len(changed), len(data) + data.count("otters"))
        with open(p, "r+") as f:      # rewrite in place: same inode, different bytes
            f.seek(0)
            f.write(changed)
            f.truncate()
        self.assertEqual(os.stat(p).st_ino, ino)
        st = self.ingest()
        self.assertEqual(st["new_generations"], 1)
        self.assertEqual(self.ids(), before)       # same uuids -> same events, first content kept

    def test_source_delete_after_ingest(self):
        p = make.claude_session(self.claude)
        self.ingest()
        before = self.ids()
        os.unlink(p)
        self.ingest()
        self.assertEqual(self.ids(), before)
        rc, out = self.hist("said", "purple pelicans")
        self.assertEqual(rc, 0)
        r = verify(self.cfg(), schema.connect(self.cfg().db_path))
        self.assertEqual(r["sources"]["deleted_after_ingest"], 1)
        self.assertEqual(r["mismatches"], [])

    def test_rename_keeps_cursor(self):
        p, _ = make.codex_session(self.codex)
        self.ingest()
        newp = os.path.join(self.codex, "archived", os.path.basename(p))
        os.makedirs(os.path.dirname(newp))
        os.rename(p, newp)
        st = self.ingest()
        self.assertEqual(st["bytes_archived"], 0)
        self.assertEqual(st["new_generations"], 0)
        self.assert_clean([newp])

    def _kill_at(self, point, files):
        env = dict(os.environ, CONTINUITY_FAULT=point)
        r = subprocess.run([HIST, "--config", self.cfgpath, "ingest", "--quiet", "--no-verify"], env=env)
        self.assertEqual(r.returncode, 137, point)
        r = subprocess.run([HIST, "--config", self.cfgpath, "ingest", "--quiet", "--no-verify"])
        self.assertEqual(r.returncode, 0)
        self.assert_clean(files)

    def test_kill_points(self):
        for point in ("before_append", "mid_append", "before_manifest", "after_manifest", "mid_txn", "before_commit"):
            with self.subTest(point=point):
                shutil.rmtree(os.path.join(self.tmp, "data"), ignore_errors=True)
                shutil.rmtree(self.claude, ignore_errors=True)
                p = make.big_claude(self.claude, n=600)
                self._kill_at(point, [p])

    def test_kill_before_post_pass_is_recovered(self):
        p = make.claude_session(self.claude)
        env = dict(os.environ, CONTINUITY_FAULT="before_post")
        r = subprocess.run([HIST, "--config", self.cfgpath, "ingest", "--quiet", "--no-verify"], env=env)
        self.assertEqual(r.returncode, 137)
        self.assertIsNone(self.ev("e.kind='enqueue'")[0]["relates_to"])
        self.assertGreater(self.db().execute("SELECT COUNT(*) FROM sess WHERE post_dirty=1").fetchone()[0], 0)
        r = subprocess.run([HIST, "--config", self.cfgpath, "ingest", "--quiet", "--no-verify"])   # nothing new
        self.assertIsNotNone(self.ev("e.kind='enqueue'")[0]["relates_to"])
        self.assertEqual(self.db().execute("SELECT COUNT(*) FROM sess WHERE post_dirty=1").fetchone()[0], 0)

    def test_kill_points_on_append(self):
        """Kill while appending to an already-indexed file."""
        for point in ("mid_append", "after_manifest", "mid_txn"):
            with self.subTest(point=point):
                shutil.rmtree(os.path.join(self.tmp, "data"), ignore_errors=True)
                shutil.rmtree(self.claude, ignore_errors=True)
                p = make.big_claude(self.claude, n=300)
                self.ingest()
                with open(p) as f:
                    lines = f.readlines()
                more = make.big_claude(os.path.join(self.tmp, "x"), n=900)
                with open(more) as f:
                    extra = f.readlines()[300:]
                with open(p, "a") as f:
                    f.writelines(extra)
                self._kill_at(point, [p])

    def test_random_sigkill(self):
        p = make.big_claude(self.claude, n=6000)
        rnd = random.Random(int(os.environ.get("CONTINUITY_KILL_SEED", "7")))
        for i in range(8):
            proc = subprocess.Popen([HIST, "--config", self.cfgpath, "ingest", "--quiet", "--no-verify"])
            time.sleep(rnd.uniform(0.05, 0.6))
            proc.send_signal(signal.SIGKILL)
            proc.wait()
            if i % 3 == 0:
                make._w(p, [dict(type="user", uuid=make._u(900000 + i), sessionId="33333333-3333-4333-8333-333333333333",
                                 timestamp="2030-03-02T00:00:00.000Z", message={"role": "user", "content": "kill %d" % i})],
                        mode="a")
        r = subprocess.run([HIST, "--config", self.cfgpath, "ingest", "--quiet", "--no-verify"])
        self.assertEqual(r.returncode, 0)
        self.assert_clean([p])


class TestSegments(Base):
    def test_segments_concatenate_to_source_prefix(self):
        p = make.big_claude(self.claude, n=300)
        make._w(p, [dict(type="user", uuid=make._u(31337), sessionId="33333333-3333-4333-8333-333333333333",
                         timestamp="2030-03-02T00:00:00.000Z",
                         message={"role": "user", "content": "huge " * 9000})], mode="a")   # one line > segment
        self.ingest()
        d = os.path.join(self.cfg().raw_dir, "claude-code", "-home-demo-gamma", "33333333-3333-4333-8333-333333333333")
        segs = sorted(f for f in os.listdir(d) if f.startswith("g000001.s"))
        self.assertGreater(len(segs), 5)
        blob = b"".join(open(os.path.join(d, f), "rb").read() for f in segs)
        with open(p, "rb") as f:
            self.assertEqual(blob, f.read())
        for f in segs[:-2]:
            self.assertLessEqual(os.path.getsize(os.path.join(d, f)), 20000)
        for f in segs:   # records never straddle segments
            self.assertTrue(open(os.path.join(d, f), "rb").read().endswith(b"\n"))
        # appends touch only the newest segment
        before = {f: os.path.getmtime(os.path.join(d, f)) for f in segs}
        make._w(p, [dict(type="user", uuid=make._u(31338), sessionId="33333333-3333-4333-8333-333333333333",
                         timestamp="2030-03-02T00:01:00.000Z", message={"role": "user", "content": "tiny"})], mode="a")
        time.sleep(0.01)
        self.ingest()
        changed = [f for f in segs if os.path.getmtime(os.path.join(d, f)) != before[f]]
        self.assertLessEqual(len(changed), 1)


class TestRebuild(Base):
    def test_rebuild_identical_ids(self):
        p = make.claude_session(self.claude, n_extra=10)
        make.claude_subagent(self.claude)
        make.claude_fork(self.claude, p)
        cp, recs = make.codex_session(self.codex, extra_turns=3)
        make.codex_fork(self.codex, recs)
        if ZSTD:
            z, _ = make.codex_session(self.codex, tid="0a000000-0000-7000-8000-00000000000z", name="rollout-z.jsonl")
            subprocess.run([ZSTD, "-q", "--rm", z], check=True)
        self.ingest()
        # a truncation generation, then more appends, to make the archive non-trivial
        with open(p) as f:
            lines = f.readlines()
        with open(p, "w") as f:
            f.writelines(lines[:5])
        self.ingest()
        newdb = os.path.join(self.tmp, "rebuilt.db")
        rebuild(self.cfg(), newdb)
        rc, out = self.hist("compare", self.cfg().db_path, newdb)
        res = json.loads(out)
        self.assertEqual(rc, 0, out)
        self.assertEqual(res["only_a"] + res["only_b"] + res["attr_diff"], 0)
        self.assertGreater(res["a"], 40)


class TestTimeMachine(Base):
    def setUp(self):
        super().setUp()
        self.old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "Etc/GMT+5"
        time.tzset()
        self.cfg_tm = self.cfg()
        self.memo = os.path.join(self.cfg_tm.data_dir, "verify", "last-tm-backup.txt")
        os.makedirs(os.path.dirname(self.memo), exist_ok=True)
        with open(self.memo, "w") as f:
            f.write("2026-11-22T12:34:00")   # 41 hours before the reported verify
        now = dt.datetime(2026, 11, 24, 10, 34, tzinfo=dt.timezone.utc)

        class Clock(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return now.astimezone(tz) if tz else now.astimezone().replace(tzinfo=None)

        patch = mock.patch.object(verify_mod.datetime, "datetime", Clock)
        patch.start()
        self.addCleanup(patch.stop)

    def tearDown(self):
        if self.old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self.old_tz
        time.tzset()
        super().tearDown()

    def run_tm(self, latest="", snapshots="", rc=0):
        def run(cmd, **kw):
            if cmd == [verify_mod.TMUTIL, "latestbackup"]:
                return subprocess.CompletedProcess(cmd, rc, latest, "")
            self.assertEqual(cmd, ["/usr/bin/defaults", "read", "/Library/Preferences/com.apple.TimeMachine"])
            return subprocess.CompletedProcess(cmd, 0, snapshots, "")
        with mock.patch.object(verify_mod.subprocess, "run", side_effect=run), \
                mock.patch.object(verify_mod, "_tm_isexcluded", return_value=False):
            ts = dt.datetime(2026, 11, 24, 10, 8, 54, tzinfo=dt.timezone.utc).timestamp()
            return verify_mod.time_machine(self.cfg_tm, None, [ts - 1, ts + 1])

    def test_latestbackup_beats_41_hour_memo(self):
        for path in ("/Volumes/.timemachine/id/2026-11-24-050854.backup/2026-11-24-050854.backup",
                     "/Volumes/Backups/Backups.backupdb/Mac/2026-11-24-050854"):
            with self.subTest(path=path):
                result = self.run_tm(path + "\n")
                self.assertEqual(result["backup_age_hours"], 0.4)
                self.assertEqual(result["findings"], [])
                self.assertEqual(result["ranges_newer_than_backup"], 1)
                self.assertNotIn("last seen", result["latest_backup"])

    def test_newest_completed_snapshot_when_latestbackup_unavailable(self):
        snapshots = '''{
            AttemptDates = ("2026-11-24 10:33:00 +0000");
            SnapshotDates = ("2026-11-24 10:08:54 +0000", "2026-11-22 17:34:00 +0000");
            SnapshotDates = ("2026-11-23 20:00:00 +0000");
        }'''
        result = self.run_tm(snapshots=snapshots, rc=1)
        self.assertEqual(result["backup_age_hours"], 0.4)
        self.assertEqual(result["findings"], [])
        with open(self.memo) as f:
            self.assertEqual(dt.datetime.fromisoformat(f.read()).timestamp(),
                             dt.datetime(2026, 11, 24, 10, 8, 54, tzinfo=dt.timezone.utc).timestamp())

    def test_older_preferences_cannot_overwrite_newer_memo(self):
        with open(self.memo, "w") as f:
            f.write("2026-11-24T05:08:54")
        result = self.run_tm(snapshots='SnapshotDates = ("2026-11-22 17:34:00 +0000");', rc=1)
        self.assertEqual(result["backup_age_hours"], 0.4)
        self.assertEqual(result["findings"], [])

    def test_older_tmutil_cannot_overwrite_newer_memo(self):
        newer = "2026-11-24T05:08:54-05:00"
        with open(self.memo, "w") as f:
            f.write(newer)
        self.run_tm("/Volumes/Backups/2026-11-22-050854.backup\n")
        with open(self.memo) as f:
            self.assertEqual(f.read(), newer)
        # A later unavailable read must still use the newer persisted evidence.
        result = self.run_tm(rc=1)
        self.assertEqual(result["backup_age_hours"], 0.4)
        self.assertEqual(result["findings"], [])

    def test_memo_update_waits_for_lock_before_reading(self):
        code = '''import datetime, sys
sys.path.insert(0, sys.argv[1])
from history.verify import _tm_remember
print("ready", flush=True)
_tm_remember(sys.argv[2], datetime.datetime.fromisoformat("2026-11-23T10:00:00+00:00"))
'''
        with open(self.memo + ".lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            proc = subprocess.Popen([sys.executable, "-I", "-B", "-c", code, MOD, self.memo],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                self.assertEqual(proc.stdout.readline(), "ready\n")
                with self.assertRaises(subprocess.TimeoutExpired):
                    proc.wait(timeout=0.2)
                newer = "2026-11-24T10:08:54+00:00"
                with open(self.memo, "w") as f:
                    f.write(newer)
                fcntl.flock(lock, fcntl.LOCK_UN)
                _, err = proc.communicate(timeout=5)
                self.assertEqual(proc.returncode, 0, err)
                with open(self.memo) as f:
                    self.assertEqual(f.read(), newer)
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.communicate()

    def test_failed_atomic_replace_preserves_memo(self):
        with open(self.memo) as f:
            before = f.read()
        observed = dt.datetime(2026, 11, 24, 10, 8, 54, tzinfo=dt.timezone.utc)
        with mock.patch.object(verify_mod.os, "replace", side_effect=OSError("fixture failure")):
            self.assertEqual(verify_mod._tm_remember(self.memo, observed), observed)
        with open(self.memo) as f:
            self.assertEqual(f.read(), before)
        self.assertEqual(sorted(os.listdir(os.path.dirname(self.memo))),
                         ["last-tm-backup.txt", "last-tm-backup.txt.lock"])

    def test_offset_memo_survives_a_timezone_change(self):
        with open(self.memo, "w") as f:
            f.write("2026-11-24T05:08:54-05:00")
        os.environ["TZ"] = "UTC"
        time.tzset()
        result = self.run_tm(rc=1)
        self.assertEqual(result["backup_age_hours"], 0.4)
        self.assertEqual(result["findings"], [])

    def test_failed_or_incomplete_backup_is_not_freshness_evidence(self):
        for path, rc in (("/Volumes/2026-11-24-050854.backup", 1),
                         ("/Volumes/2026-11-24-050854.inprogress", 0),
                         ("/Volumes/2026-99-24-050854.backup", 0)):
            with self.subTest(path=path, rc=rc):
                result = self.run_tm(path, rc=rc)
                self.assertEqual(result["backup_age_hours"], 41.0)
                self.assertTrue(any("41 h old" in f for f in result["findings"]))


class TestVerify(Base):
    def test_tamper_detected(self):
        make.claude_session(self.claude)
        self.ingest()
        g = os.path.join(self.cfg().raw_dir, "claude-code", "-home-demo-alpha",
                         "11111111-1111-4111-8111-111111111111", "g000001.s000001.jsonl")
        with open(g, "r+b") as f:
            f.seek(10)
            b = f.read(1)
            f.seek(10)
            f.write(bytes([b[0] ^ 1]))
        r = verify(self.cfg(), schema.connect(self.cfg().db_path))
        self.assertEqual(len(r["mismatches"]), 1)
        self.assertTrue(any("checksum" in x for x in r["findings"]))


class TestFtsFingerprintCount(unittest.TestCase):
    def test_external_content_count_preserves_fingerprint(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE event(id INTEGER PRIMARY KEY, text TEXT);
            CREATE VIRTUAL TABLE fts USING fts5(text, content='event', content_rowid='id');
        """)
        db.executemany("INSERT INTO event VALUES(?,?)", [
            (2, "topaz beacon"), (17, "topaz amber"), (30, None),
        ])
        db.execute("INSERT INTO fts(rowid,text) SELECT id,text FROM event WHERE id<30")

        class LegacyCount:
            def execute(self, sql, args=()):
                return db.execute(sql.replace(
                    "SELECT (SELECT COUNT(*) FROM event),",
                    "SELECT (SELECT COUNT(*) FROM fts),",
                ), args)

        def check_equivalent():
            # The external-content view includes the unindexed row, whereas a
            # MATCH query does not. Sparse row IDs must not become a row count.
            self.assertEqual(db.execute("SELECT COUNT(*) FROM fts").fetchone()[0], 3)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM event").fetchone()[0], 3)
            old = retrieve.fts_corpus_fingerprint(LegacyCount())
            new = retrieve.fts_corpus_fingerprint(db)
            self.assertEqual(new, old)
            return new

        initial = check_equivalent()
        db.execute("INSERT INTO fts(fts,rowid,text) VALUES('delete',17,'topaz amber')")
        db.execute("UPDATE event SET text='topaz ochre' WHERE id=17")
        db.execute("INSERT INTO fts(rowid,text) VALUES(17,'topaz ochre')")
        self.assertNotEqual(check_equivalent(), initial)
        db.execute("INSERT INTO fts(fts) VALUES('rebuild')")
        check_equivalent()

        # Check the execution mechanism, not a machine-dependent timing budget.
        direct_ops = {row[1] for row in db.execute("EXPLAIN SELECT COUNT(*) FROM event")}
        virtual_ops = {row[1] for row in db.execute("EXPLAIN SELECT COUNT(*) FROM fts")}
        self.assertIn("Count", direct_ops)
        self.assertIn("VNext", virtual_ops)


class TestBoundedRetrievalAndExport(Base):
    """Verify 50-record / 32 KiB envelope, SQL projection, UTF-8 giant rows, keyset paging/around/search/filter
    continuity, stale continuation refusal, byte-exact reconstruction, streamed private export, and
    preservation of encrypted/truncated/unsupported/<private>/origin semantics."""

    SID = "11111111-1111-4111-8111-111111111111"
    CODEX_SID = "0a000000-0000-7000-8000-000000000001"

    def _make_giant_utf8(self, target_bytes=95000):
        # Mix 1-, 2-, 3-, and 4-byte UTF-8 characters plus JSON-escapable punctuation.
        unit = 'Line %04d: café 漢字 🚀 "quoted" \\ slash \n'
        parts = []
        i = 0
        total = 0
        while total < target_bytes:
            s = unit % i
            parts.append(s)
            total += len(s.encode("utf-8"))
            i += 1
        return "".join(parts) + "GIANT_UTF8_TAIL_MARKER_END"

    def _seed_corpus(self, n_extra=75, with_giant=True):
        self.claude_path = make.claude_session(self.claude, sid=self.SID, n_extra=n_extra)
        self.giant_text = None
        self.giant_eid = None
        if with_giant:
            self.giant_text = self._make_giant_utf8(95000)
            self.giant_uuid = make._u(99001)
            make._w(self.claude_path, [
                dict(
                    type="user", uuid=self.giant_uuid, parentUuid=make._u(1000 + 100 + max(0, n_extra - 1)),
                    sessionId=self.SID, cwd="/workspace/demo/alpha", promptId="p-giant",
                    timestamp="2030-01-02T11:30:00.000Z", origin={"kind": "human"},
                    message={"role": "user", "content": self.giant_text},
                ),
                dict(
                    type="assistant", uuid=make._u(99004), parentUuid=self.giant_uuid,
                    sessionId=self.SID, cwd="/workspace/demo/alpha",
                    timestamp="2030-01-02T11:30:05.000Z",
                    message={"role": "assistant", "id": "msg_tool_cap", "content": [
                        {"type": "tool_use", "id": "toolu_CAP1", "name": "Bash",
                         "input": {"command": "echo " + ("pelican-cap-payload-" * 10)}}]},
                ),
            ], mode="a")
            self.giant_eid = "claude-code:%s:%s:0" % (self.SID, self.giant_uuid)
        self.codex_path, self.codex_recs = make.codex_session(self.codex, tid=self.CODEX_SID, extra_turns=4)
        self.ingest()

    def _assert_envelope(self, out, is_json=False, max_records=50, max_bytes=32768):
        raw_len = len(out.encode("utf-8"))
        self.assertLessEqual(raw_len, max_bytes, "response exceeded %d UTF-8 bytes: got %d" % (max_bytes, raw_len))
        if is_json:
            data = json.loads(out)
            if isinstance(data.get("records"), list):
                self.assertLessEqual(len(data["records"]), max_records)
            if isinstance(data.get("hits"), list):
                self.assertLessEqual(len(data["hits"]), max_records)
            return data
        return None

    def test_envelope_50_records_and_32kib_across_all_commands(self):
        self._seed_corpus(n_extra=75, with_giant=True)
        # Test every read command in both text and JSON, including --full and excessive --limit / -n
        cmds = [
            (["recent", "--limit", "100"], False),
            (["recent", "--limit", "100", "--json"], True),
            (["recent", "--limit", "100", "--full"], False),
            (["recent", "--limit", "100", "--full", "--json"], True),
            (["thread", self.SID, "-n", "100"], False),
            (["thread", self.SID, "-n", "100", "--json"], True),
            (["thread", self.SID, "-n", "100", "--full"], False),
            (["thread", self.SID, "-n", "100", "--full", "--json"], True),
            (["search", "otters", "--limit", "100"], False),
            (["search", "otters", "--limit", "100", "--json"], True),
            (["search", "otters", "--limit", "100", "--full"], False),
            (["search", "otters", "--limit", "100", "--full", "--json"], True),
            (["search", "otters", "--timeline", "--limit", "100"], False),
            (["search", "otters", "--timeline", "--limit", "100", "--json"], True),
            (["said", "otters", "--limit", "100"], False),
            (["said", "otters", "--limit", "100", "--json"], True),
            (["human", "--day", "2030-01-02", "--limit", "100", "--with-unknown"], False),
            (["human", "--day", "2030-01-02", "--limit", "100", "--json"], True),
            (["show", self.giant_eid], False),
            (["show", self.giant_eid, "--json"], True),
            (["trace", self.giant_eid], False),
            (["trace", self.giant_eid, "--pretty"], False),
            (["trace", self.giant_eid, "--json"], True),
        ]
        for args, is_json in cmds:
            with self.subTest(args=args):
                rc, out = self.hist(*args)
                self.assertEqual(rc, 0, (args, out[:200]))
                data = self._assert_envelope(out, is_json=is_json)
                if is_json and "envelope" in data:
                    self.assertLessEqual(data["envelope"]["bytes"], 32768)
                    self.assertLessEqual(data["envelope"]["records"], 50)

    def test_byte_exact_giant_utf8_reconstruction_show_and_trace(self):
        self._seed_corpus(n_extra=10, with_giant=True)
        # 1. Reconstruct indexed text byte-exactly via `hist show --json --cursor`
        chunks = []
        cursor = None
        expected_offset = 0
        pages = 0
        while True:
            args = ["show", self.giant_eid, "--json"]
            if cursor:
                args += ["--cursor", cursor]
            rc, out = self.hist(*args)
            self.assertEqual(rc, 0, out)
            data = self._assert_envelope(out, is_json=True)
            pages += 1
            br = data["byte_range"]
            self.assertEqual(br["start"], expected_offset)
            chunk_bytes = data["text"].encode("utf-8")
            self.assertEqual(br["end"], br["start"] + len(chunk_bytes))
            self.assertEqual(hashlib.sha256(chunk_bytes).hexdigest(), data["chunk_sha256"])
            self.assertIn("archive_ref", data)
            self.assertEqual(data["archive_ref"]["gen"], 1)
            chunks.append(data["text"])
            expected_offset = br["end"]
            if data["complete"]:
                self.assertIsNone(data["next_cursor"])
                self.assertEqual(expected_offset, br["total"])
                break
            self.assertIsNotNone(data["next_cursor"])
            cursor = data["next_cursor"]
        self.assertGreaterEqual(pages, 4)
        reconstructed = "".join(chunks)
        self.assertEqual(reconstructed, self.giant_text)
        self.assertEqual(
            hashlib.sha256(reconstructed.encode("utf-8")).hexdigest(),
            hashlib.sha256(self.giant_text.encode("utf-8")).hexdigest(),
        )

        # 2. Reconstruct raw archived JSONL record byte-exactly via `hist trace --json --cursor`
        raw_parts = []
        cursor = None
        expected_offset = 0
        trace_pages = 0
        while True:
            args = ["trace", self.giant_eid, "--json"]
            if cursor:
                args += ["--cursor", cursor]
            rc, out = self.hist(*args)
            self.assertEqual(rc, 0, out)
            data = self._assert_envelope(out, is_json=True)
            trace_pages += 1
            br = data["byte_range"]
            self.assertEqual(br["start"], expected_offset)
            b = data["data"].encode("utf-8") if data["encoding"] == "utf-8" else base64.b64decode(data["data"])
            self.assertEqual(br["end"], br["start"] + len(b))
            self.assertEqual(hashlib.sha256(b).hexdigest(), data["chunk_sha256"])
            raw_parts.append(b)
            expected_offset = br["end"]
            if data["complete"]:
                self.assertIsNone(data["next_cursor"])
                break
            cursor = data["next_cursor"]
        self.assertGreaterEqual(trace_pages, 4)
        raw_reconstructed = b"".join(raw_parts)
        with open(self.claude_path, "rb") as f:
            giant_line = [ln for ln in f.read().splitlines() if self.giant_uuid.encode() in ln][0]
        self.assertEqual(raw_reconstructed, giant_line)

    @unittest.skipUnless(ZSTD, "zstd not installed")
    def test_zst_trace_byte_range_reconstruction(self):
        tid = "0a000000-0000-7000-8000-00000000009z"
        p, _ = make.codex_session(self.codex, tid=tid, name="rollout-zst-giant.jsonl")
        # Append a large multi-byte UTF-8 user record (> 40 KiB) before compressing
        giant = self._make_giant_utf8(42000)
        make._w(p, [dict(
            timestamp="2030-02-03T08:50:00.000Z", ordinal=99, type="response_item",
            payload={"type": "message", "role": "user", "content": [{"type": "input_text", "text": giant}]},
        )], mode="a")
        with open(p, "rb") as f:
            expected_raw = f.read().splitlines()[-1]
        subprocess.run([ZSTD, "-q", "--rm", p], check=True)
        self.ingest()
        eid = "codex:%s:99:0" % tid
        parts = []
        cursor = None
        while True:
            args = ["trace", eid, "--json"] + (["--cursor", cursor] if cursor else [])
            rc, out = self.hist(*args)
            self.assertEqual(rc, 0, out)
            data = self._assert_envelope(out, is_json=True)
            b = data["data"].encode("utf-8") if data["encoding"] == "utf-8" else base64.b64decode(data["data"])
            parts.append(b)
            if data["complete"]:
                break
            cursor = data["next_cursor"]
        self.assertGreater(len(parts), 1)
        self.assertEqual(b"".join(parts), expected_raw)

    def test_paging_around_search_filter_continuity_no_missing_or_duplicates(self):
        self._seed_corpus(n_extra=75, with_giant=True)

        # Ground truth for default thread view of SID
        c = self.db()
        gt_thread = [
            r[0] for r in c.execute(
                "SELECT %s FROM event e JOIN sess s ON s.id=e.sess "
                "WHERE s.sid=? AND e.content_state<>'unsupported' "
                "AND e.kind NOT IN ('session_meta','instructions','thinking','reasoning') "
                "AND e.alias_of IS NULL "
                "ORDER BY COALESCE(e.ts,0) ASC, e.obj ASC, e.off ASC, e.block ASC, e.id ASC" % cli.EID,
                (self.SID,),
            ).fetchall()
        ]
        self.assertGreater(len(gt_thread), 75)

        # 1. Walk thread backward from tail using prev_cursor
        pages_rev = []
        cursor = None
        while True:
            args = ["thread", self.SID, "-n", "17", "--json"]
            if cursor:
                args += ["--cursor", cursor, "--direction", "backward"]
            rc, out = self.hist(*args)
            self.assertEqual(rc, 0, out)
            data = self._assert_envelope(out, is_json=True)
            ids = [r["event_id"] for r in data["records"]]
            pages_rev.append(ids)
            if not data["has_prev"]:
                self.assertIsNone(data["prev_cursor"])
                break
            cursor = data["prev_cursor"]
        walked_thread = [eid for page in reversed(pages_rev) for eid in page]
        self.assertEqual(walked_thread, gt_thread)

        # 2. Slice --around a middle event, then walk backward + forward to reconstruct exact full thread
        mid_eid = gt_thread[len(gt_thread) // 2]
        rc, out = self.hist("thread", self.SID, "--around", mid_eid, "-n", "8", "--json")
        self.assertEqual(rc, 0, out)
        mid_data = self._assert_envelope(out, is_json=True)
        mid_ids = [r["event_id"] for r in mid_data["records"]]
        self.assertIn(mid_eid, mid_ids)
        self.assertTrue(mid_data["has_prev"])
        self.assertTrue(mid_data["has_next"])

        left_pages = []
        pcur = mid_data["prev_cursor"]
        while pcur:
            rc, out = self.hist("thread", self.SID, "-n", "13", "--cursor", pcur, "--direction", "backward", "--json")
            self.assertEqual(rc, 0, out)
            d = self._assert_envelope(out, is_json=True)
            left_pages.append([r["event_id"] for r in d["records"]])
            pcur = d["prev_cursor"] if d["has_prev"] else None

        right_pages = []
        ncur = mid_data["next_cursor"]
        while ncur:
            rc, out = self.hist("thread", self.SID, "-n", "13", "--cursor", ncur, "--direction", "forward", "--json")
            self.assertEqual(rc, 0, out)
            d = self._assert_envelope(out, is_json=True)
            right_pages.append([r["event_id"] for r in d["records"]])
            ncur = d["next_cursor"] if d["has_next"] else None

        rebuilt_around = (
            [eid for page in reversed(left_pages) for eid in page]
            + mid_ids
            + [eid for page in right_pages for eid in page]
        )
        self.assertEqual(rebuilt_around, gt_thread)

        # 3. Walk `recent` with filter (--session + --role user) older -> complete exact set, no dupes
        gt_recent_user = [
            r[0] for r in c.execute(
                "SELECT %s FROM event e JOIN sess s ON s.id=e.sess "
                "WHERE s.sid=? AND e.role='user' AND e.content_state<>'unsupported' "
                "AND e.kind NOT IN ('session_meta','instructions','thinking','reasoning') "
                "AND e.alias_of IS NULL "
                "ORDER BY COALESCE(e.ts,0) DESC, e.id DESC" % cli.EID,
                (self.SID,),
            ).fetchall()
        ]
        got_recent = []
        cur = None
        while True:
            args = ["recent", "--session", self.SID, "--role", "user", "--limit", "11", "--json"]
            if cur:
                args += ["--cursor", cur]
            rc, out = self.hist(*args)
            self.assertEqual(rc, 0, out)
            d = self._assert_envelope(out, is_json=True)
            got_recent.extend(r["event_id"] for r in d["records"])
            if not d["has_more"]:
                break
            cur = d["next_cursor"]
        self.assertEqual(got_recent, gt_recent_user)

        # 4. Walk ranked `search` AND `--timeline` search with paging -> exact 75 otter hits, no dupes
        for extra in ([], ["--timeline"]):
            got_hits = []
            cur = None
            while True:
                args = ["search", "otters", "--limit", "14", "--json"] + extra + (["--cursor", cur] if cur else [])
                rc, out = self.hist(*args)
                self.assertEqual(rc, 0, out)
                d = self._assert_envelope(out, is_json=True)
                got_hits.extend(h["event_id"] for h in d["hits"])
                if not d["has_more"]:
                    break
                cur = d["next_cursor"]
            self.assertEqual(len(got_hits), 75, extra)
            self.assertEqual(len(set(got_hits)), 75, extra)

    def test_stale_continuation_refusal(self):
        self._seed_corpus(n_extra=30, with_giant=True)

        # Capture valid cursors for show, trace, thread, recent, and ranked search
        rc, out = self.hist("show", self.giant_eid, "--json")
        self.assertEqual(rc, 0)
        show_cur = json.loads(out)["next_cursor"]
        self.assertIsNotNone(show_cur)

        rc, out = self.hist("trace", self.giant_eid, "--json")
        self.assertEqual(rc, 0)
        trace_cur = json.loads(out)["next_cursor"]
        self.assertIsNotNone(trace_cur)

        rc, out = self.hist("thread", self.SID, "-n", "10", "--json")
        self.assertEqual(rc, 0)
        thread_cur = json.loads(out)["prev_cursor"]
        self.assertIsNotNone(thread_cur)

        rc, out = self.hist("search", "otters", "--limit", "5", "--json")
        self.assertEqual(rc, 0)
        search_cur = json.loads(out)["next_cursor"]
        self.assertIsNotNone(search_cur)

        # 1. Malformed cursor refused
        rc, out = self.hist("show", self.giant_eid, "--cursor", "not-valid-cursor!!!", "--json")
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(out)["code"], "stale_cursor")

        # 2. Wrong query filter refused
        rc, out = self.hist("thread", self.SID, "-n", "10", "--role", "user", "--cursor", thread_cur, "--json")
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(out)["code"], "stale_cursor")

        # 3. Wrong event target refused
        other_eid = "claude-code:%s:%s:0" % (self.SID, make._u(1001))
        rc, out = self.hist("show", other_eid, "--cursor", show_cur, "--json")
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(out)["code"], "stale_cursor")

        # 4. Corpus growth refuses stale BM25 ranked search cursor
        make._w(self.claude_path, [dict(
            type="user", uuid=make._u(99050), sessionId=self.SID, cwd="/workspace/demo/alpha",
            timestamp="2030-01-02T11:31:00.000Z", origin={"kind": "human"},
            message={"role": "user", "content": "another brand new otter observation"},
        )], mode="a")
        self.ingest()
        rc, out = self.hist("search", "otters", "--limit", "5", "--cursor", search_cur, "--json")
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(out)["code"], "stale_cursor")

        # Normal append in same generation keeps show_cur valid
        rc, out = self.hist("show", self.giant_eid, "--cursor", show_cur, "--json")
        self.assertEqual(rc, 0, out)

        # 5. Source truncation/rewrite creating generation 2 refuses gen-1 show/trace/thread cursors
        with open(self.claude_path, "r") as f:
            lines = f.readlines()
        with open(self.claude_path, "w") as f:
            f.writelines(lines[:5])
        st = self.ingest()
        self.assertEqual(st["new_generations"], 1)

        for cmd in (
            ["show", self.giant_eid, "--cursor", show_cur, "--json"],
            ["trace", self.giant_eid, "--cursor", trace_cur, "--json"],
            ["thread", self.SID, "-n", "10", "--cursor", thread_cur, "--json"],
        ):
            with self.subTest(cmd=cmd):
                rc, out = self.hist(*cmd)
                self.assertEqual(rc, 2, out)
                self.assertEqual(json.loads(out)["code"], "stale_cursor")

        # 6. Direct archive segment byte tamper refuses trace cursor
        rc, out = self.hist("trace", self.giant_eid, "--json")
        self.assertEqual(rc, 0)
        fresh = json.loads(out)
        fresh_cur = fresh["next_cursor"]
        seg_path = os.path.join(self.cfg().raw_dir, fresh["archive_ref"]["obj"])
        with open(seg_path, "r+b") as f:
            f.seek(fresh["archive_ref"]["off"])
            b0 = f.read(1)
            f.seek(fresh["archive_ref"]["off"])
            f.write(bytes([b0[0] ^ 0xFF]))
        rc, out = self.hist("trace", self.giant_eid, "--cursor", fresh_cur, "--json")
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(out)["code"], "stale_cursor")

    def test_streamed_private_export_integrity_no_overwrite_and_semantics(self):
        self._seed_corpus(n_extra=12, with_giant=True)
        out_path = os.path.join(self.tmp, "exports", "complete-export.jsonl")
        rc, out = self.hist("export", "--into", out_path)
        self.assertEqual(rc, 0, out)
        summary = self._assert_envelope(out, is_json=True)
        self.assertEqual(summary["path"], os.path.abspath(out_path))
        self.assertEqual(summary["mode"], "0600")
        self.assertEqual(summary["category"], "explicit_export")
        self.assertEqual(summary["omitted"], 0)
        self.assertGreaterEqual(summary["archive_objects_checked"], 2)

        # File permissions, exact size, and exact SHA-256 integrity
        st = os.stat(out_path)
        self.assertEqual(st.st_mode & 0o777, 0o600)
        with open(out_path, "rb") as f:
            raw = f.read()
        self.assertEqual(len(raw), summary["bytes"])
        self.assertEqual(hashlib.sha256(raw).hexdigest(), summary["sha256"])

        # Parse JSONL and verify header, trailer, content_sha256, giant row, gaps, private, and origins
        lines = raw.decode("utf-8").splitlines()
        header = json.loads(lines[0])
        trailer = json.loads(lines[-1])
        self.assertEqual(header["record_type"], "export_header")
        self.assertEqual(trailer["record_type"], "export_trailer")
        self.assertEqual(trailer["records"], summary["records"])
        self.assertEqual(trailer["content_sha256"], summary["content_sha256"])

        ev_lines = lines[1:-1]
        self.assertEqual(len(ev_lines), summary["records"])
        ch = hashlib.sha256()
        for ln in ev_lines:
            ch.update((ln + "\n").encode("utf-8"))
        self.assertEqual(ch.hexdigest(), summary["content_sha256"])

        by_id = {}
        for ln in ev_lines:
            rec = json.loads(ln)
            by_id[rec["event_id"]] = rec
            self.assertIn("archive_ref", rec)
            self.assertGreaterEqual(rec["archive_ref"]["gen"], 1)
            # Codex must never claim human origin
            if rec["client"] == "codex":
                self.assertNotEqual(rec["origin"], "human")

        # Giant UTF-8 row exported complete and byte-exact
        self.assertEqual(by_id[self.giant_eid]["text"], self.giant_text)

        # Explicit gaps preserved for encrypted, truncated, unsupported
        self.assertGreaterEqual(summary["gaps"]["encrypted"], 2)    # Claude + Codex
        self.assertGreaterEqual(summary["gaps"]["truncated"], 1)    # capped tool call
        self.assertGreaterEqual(summary["gaps"]["unsupported"], 2)  # Claude + Codex
        self.assertGreaterEqual(summary["gaps"]["private_redacted"], 1)

        enc_eid = "claude-code:%s:%s:0" % (self.SID, make._u(1004))
        self.assertEqual(by_id[enc_eid]["content_state"], "encrypted")
        self.assertIsNone(by_id[enc_eid]["text"])
        self.assertEqual(by_id[enc_eid]["gap"]["reason"], "encrypted")

        # Truncated tool call preserves content_state + gap + raw_cursor via show
        tool_ev = self.ev("e.kind='tool_call' AND e.content_state='truncated'")[0]
        tool_eid = "%s:%s:%s:%d" % (tool_ev["client"], tool_ev["sid"], tool_ev["native"], tool_ev["block"])
        self.assertEqual(by_id[tool_eid]["gap"]["reason"], "truncated")
        rc, show_out = self.hist("show", tool_eid, "--json")
        self.assertEqual(rc, 0)
        show_d = json.loads(show_out)
        self.assertEqual(show_d["content_state"], "truncated")
        self.assertIn("raw_cursor", show_d)
        rc, tr_out = self.hist("trace", tool_eid, "--cursor", show_d["raw_cursor"], "--json")
        self.assertEqual(rc, 0)
        self.assertIn("pelican-cap-payload", json.loads(tr_out)["data"])

        # <private> boundary preserved: secret 9911 never leaks into export or index queries
        self.assertNotIn(b"9911", raw)
        priv_eid = "claude-code:%s:%s:0" % (self.SID, make._u(1007))
        self.assertTrue(by_id[priv_eid]["private"])
        self.assertIn("<private/>", by_id[priv_eid]["text"])

        # No overwrite: attempting to export to existing path fails and preserves original bytes
        rc, err_out = self.hist("export", "--into", out_path)
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(err_out)["code"], "export_error")
        with open(out_path, "rb") as f:
            self.assertEqual(f.read(), raw)

        # Missing archive object fails generation verification and leaves no partial file
        any_obj = by_id[self.giant_eid]["archive_ref"]["obj"]
        os.unlink(os.path.join(self.cfg().raw_dir, any_obj))
        bad_out = os.path.join(self.tmp, "exports", "should-not-exist.jsonl")
        rc, err_out = self.hist("export", "--into", bad_out)
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(err_out)["code"], "export_error")
        self.assertFalse(os.path.exists(bad_out))

    def test_export_snapshot_survives_concurrent_wal_writer(self):
        self._seed_corpus(n_extra=3, with_giant=True)
        cfg = self.cfg()
        writer = schema.connect(cfg.db_path)
        rid = writer.execute("SELECT id FROM event WHERE native=?", (self.giant_uuid,)).fetchone()[0]
        writer.execute("UPDATE event SET text=?, text_len=?, ts=0 WHERE id=?", ("A" * 131072, 131072, rid))
        writer.commit()
        expected = dict(writer.execute("SELECT id, lane FROM event WHERE alias_of IS NULL"))
        aliases = writer.execute("SELECT COUNT(*) FROM event WHERE alias_of IS NOT NULL").fetchone()[0]
        victim = next(i for i in expected if i != rid)
        db = schema.connect(cfg.db_path, readonly=True)
        original = retrieve.read_text_byte_range
        offsets = []
        transactions = []

        def interleave(conn, row_id, offset, size):
            result = original(conn, row_id, offset, size)
            if row_id == rid:
                offsets.append(offset)
                if offset == 0:
                    transactions.append(conn.in_transaction)
                    writer.execute("UPDATE event SET text=? WHERE id=?", ("B" * 131072, rid))
                    writer.execute("UPDATE event SET lane='after', alias_of=NULL")
                    writer.execute("DELETE FROM event WHERE id=?", (victim,))
                    writer.commit()
            return result

        path = os.path.join(self.tmp, "snapshot.jsonl")
        try:
            with mock.patch.object(retrieve, "read_text_byte_range", side_effect=interleave), \
                    mock.patch.object(retrieve, "EXPORT_BATCH_SIZE", 1):
                summary = retrieve.export_history(db, cfg, path, [], [], {})
            self.assertFalse(db.in_transaction)
            with open(path) as f:
                rows = [json.loads(line) for line in f]
            events = rows[1:-1]
            giant = next(e for e in events if e["event_id"] == self.giant_eid)
            self.assertEqual(giant["text"], "A" * 131072)
            self.assertEqual(transactions, [True])
            self.assertEqual(offsets, [0, 65536])
            self.assertEqual(summary["records"], len(expected))
            self.assertEqual(summary["excluded_aliases"], aliases)
            self.assertEqual(rows[0]["excluded_aliases"], aliases)
            self.assertEqual(rows[-1]["omitted"], 0)
            self.assertEqual(summary["omitted"], 0)
            self.assertEqual(writer.execute("SELECT text FROM event WHERE id=?", (rid,)).fetchone()[0], "B" * 131072)
            self.assertEqual({e["lane"] for e in events}, set(expected.values()))
        finally:
            db.close()
            writer.close()

    def test_export_selection_and_filters_share_snapshot(self):
        self._seed_corpus(n_extra=2, with_giant=False)
        writer = schema.connect(self.cfg().db_path)
        writer.execute("UPDATE event SET lane='before'")
        writer.commit()
        h = cli.Hist(self.cfg(), out=io.StringIO())
        resolve = h.resolve_sid

        def interleave(sid):
            result = resolve(sid)
            self.assertTrue(h.db.in_transaction)
            writer.execute("UPDATE event SET lane='after'")
            writer.commit()
            return result

        path = os.path.join(self.tmp, "selection.jsonl")
        try:
            with mock.patch.object(h, "resolve_sid", side_effect=interleave):
                args = cli.build_parser().parse_args([
                    "export", "--session", self.SID, "--lane", "before", "--into", path])
                self.assertEqual(h.export(args), 0)
            self.assertFalse(h.db.in_transaction)
            self.assertGreater(json.loads(h.out.getvalue())["records"], 0)
            with open(path) as f:
                events = [json.loads(line) for line in f][1:-1]
            self.assertTrue(all(e["lane"] == "before" for e in events))
        finally:
            h.db.close()
            writer.close()

    def test_export_refuses_short_or_interrupted_text_and_cleans_up(self):
        self._seed_corpus(n_extra=0, with_giant=True)
        cfg = self.cfg()
        original = retrieve.read_text_byte_range
        for failure in ("empty", "stalled", "length", "short-final", "short-small", "interrupted", "sqlite-interrupted"):
            with self.subTest(failure=failure):
                db = schema.connect(cfg.db_path, readonly=True)
                path = os.path.join(self.tmp, failure + ".jsonl")

                def broken(conn, row_id, offset, size):
                    chunk, end, total = original(conn, row_id, offset, size)
                    if failure != "short-small" and offset == 0:
                        return chunk, end, total
                    if failure == "interrupted":
                        raise KeyboardInterrupt("synthetic interruption")
                    if failure == "sqlite-interrupted":
                        raise sqlite3.OperationalError("synthetic interrupted query")
                    if failure == "empty":
                        return "", offset, total
                    if failure == "stalled":
                        return chunk, offset, total
                    if failure == "length":
                        return chunk, end, total + 1
                    if failure == "short-final":
                        short = chunk[:-4]
                        return short, offset + len(short.encode("utf-8")), total
                    return chunk[:-1], end - 1, total

                try:
                    error = (KeyboardInterrupt if failure == "interrupted" else
                             sqlite3.OperationalError if failure == "sqlite-interrupted" else retrieve.ExportError)
                    where = [] if failure == "short-small" else ["e.native=?"]
                    args = [] if failure == "short-small" else [self.giant_uuid]
                    with mock.patch.object(retrieve, "read_text_byte_range", side_effect=broken):
                        with self.assertRaises(error):
                            retrieve.export_history(db, cfg, path, where, args, {})
                    self.assertFalse(db.in_transaction)
                    self.assertFalse(os.path.lexists(path))
                    self.assertFalse(any(".export." in p for p in os.listdir(self.tmp)))
                finally:
                    db.close()

    def test_export_preserves_caller_snapshot_and_closes_failed_selection(self):
        self._seed_corpus(n_extra=0, with_giant=False)
        cfg = self.cfg()
        db = schema.connect(cfg.db_path, readonly=True)
        try:
            db.execute("BEGIN")
            retrieve.export_history(db, cfg, os.path.join(self.tmp, "nested.jsonl"), [], [], {})
            self.assertTrue(db.in_transaction)
            db.rollback()
        finally:
            db.close()
        h = cli.Hist(cfg, out=io.StringIO())
        try:
            args = cli.build_parser().parse_args([
                "export", "--session", "synthetic-no-such-session", "--into", os.path.join(self.tmp, "absent.jsonl")])
            with self.assertRaises(SystemExit):
                h.export(args)
            self.assertFalse(h.db.in_transaction)
        finally:
            h.db.close()

    def test_export_refuses_silent_join_omission(self):
        self._seed_corpus(n_extra=0, with_giant=False)
        writer = schema.connect(self.cfg().db_path)
        writer.execute("UPDATE event SET obj=999999 WHERE alias_of IS NULL")
        writer.commit()
        writer.close()
        db = schema.connect(self.cfg().db_path, readonly=True)
        path = os.path.join(self.tmp, "missing-object.jsonl")
        try:
            with self.assertRaises(retrieve.ExportError):
                retrieve.export_history(db, self.cfg(), path, [], [], {})
            self.assertFalse(db.in_transaction)
            self.assertFalse(os.path.lexists(path))
        finally:
            db.close()

    def test_sql_projection_avoids_whole_thread_and_full_text_materialization(self):
        self._seed_corpus(n_extra=60, with_giant=True)
        cfg = self.cfg()
        h = cli.Hist(cfg, out=io.StringIO())
        traced = []
        h.db.set_trace_callback(traced.append)
        try:
            args = cli.build_parser().parse_args(["thread", self.SID, "-n", "10", "--json"])
            rc = h.thread(args)
            self.assertEqual(rc, 0)
        finally:
            h.db.close()
        event_queries = [q for q in traced if "FROM event e" in q]
        self.assertTrue(event_queries)
        for q in event_queries:
            self.assertIn("LIMIT", q, "thread query missing SQL LIMIT: %s" % q)
            self.assertIn("substr(e.text", q, "thread query missing SQL substr projection: %s" % q)
            self.assertNotIn(", e.text,", q, "thread query materialized unbounded e.text: %s" % q)

    def test_around_giant_anchor_with_full_stays_bounded_with_continuation(self):
        self._seed_corpus(n_extra=20, with_giant=True)
        # Append a couple of messages after the giant row so both prev_cursor and next_cursor exist
        make._w(self.claude_path, [
            dict(type="assistant", uuid=make._u(99002), parentUuid=self.giant_uuid, sessionId=self.SID,
                 cwd="/workspace/demo/alpha", timestamp="2030-01-02T11:31:00.000Z",
                 message={"role": "assistant", "content": [{"type": "text", "text": "after giant one"}]}),
            dict(type="user", uuid=make._u(99003), parentUuid=make._u(99002), sessionId=self.SID,
                 cwd="/workspace/demo/alpha", timestamp="2030-01-02T11:32:00.000Z", origin={"kind": "human"},
                 message={"role": "user", "content": "after giant two"}),
        ], mode="a")
        self.ingest()
        rc, out = self.hist("thread", self.SID, "--around", self.giant_eid, "-n", "10", "--full", "--json")
        self.assertEqual(rc, 0, out)
        d = self._assert_envelope(out, is_json=True)
        anchors = [r for r in d["records"] if r["event_id"] == self.giant_eid]
        self.assertEqual(len(anchors), 1)
        self.assertTrue(anchors[0]["text_truncated"])
        self.assertIn("record_cursor", anchors[0])
        self.assertTrue(d["has_prev"])
        # Follow record_cursor via `hist show` to confirm continuation works directly
        rc, out2 = self.hist("show", self.giant_eid, "--cursor", anchors[0]["record_cursor"], "--json")
        self.assertEqual(rc, 0, out2)
        d2 = self._assert_envelope(out2, is_json=True)
        self.assertEqual(d2["byte_range"]["start"], len(anchors[0]["text"].encode("utf-8")))

        # Negative -n on --around is safely clamped (never produces SQLite LIMIT -N)
        rc, out3 = self.hist("thread", self.SID, "--around", self.giant_eid, "-n", "-5", "--json")
        self.assertEqual(rc, 0, out3)
        d3 = self._assert_envelope(out3, is_json=True)
        self.assertLessEqual(len(d3["records"]), 3)

    def _hist_both(self, *args):
        out = io.StringIO()
        err = io.StringIO()
        old_out, old_err = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = out, err
        try:
            rc = cli.main(["--config", self.cfgpath] + list(args))
        finally:
            sys.stdout, sys.stderr = old_out, old_err
        return rc, out.getvalue(), err.getvalue()

    def test_h1_giant_metadata_and_errors_bounded_json_and_text_with_raw_recovery(self):
        self._seed_corpus(n_extra=5, with_giant=True)
        enc_uuid = make._u(1004)
        enc_eid = "claude-code:%s:%s:0" % (self.SID, enc_uuid)
        # Inject oversized non-text metadata on giant event, encrypted null-text event, and session title
        c = self.db()
        c.execute(
            "UPDATE event SET tool=?, call_id=?, turn=?, lane=?, scope=? WHERE native=?",
            ("t" * 50000, "c" * 40000, "u" * 40000, "l" * 40000, "s" * 40000, self.giant_uuid),
        )
        c.execute("UPDATE event SET tool=? WHERE native=?", ("e" * 50000, enc_uuid))
        c.execute("UPDATE sess SET title=?, lane=? WHERE sid=?", ("T" * 50000, "L" * 40000, self.SID))
        c.commit()
        c.close()

        # 1. `hist show` JSON & text on giant text event with 50,000-byte metadata
        rc, out = self.hist("show", self.giant_eid, "--json")
        self.assertEqual(rc, 0, out[:200])
        d = self._assert_envelope(out, is_json=True)
        self.assertLessEqual(d["envelope"]["bytes"], 32768)
        self.assertIn("truncated_metadata", d)
        self.assertEqual(d["truncated_metadata"]["tool"]["original_bytes"], 50000)
        self.assertIn("archive_ref", d)
        self.assertIn("raw_cursor", d)
        self.assertTrue(d["text"])
        self.assertIsNotNone(d["next_cursor"])
        # Raw archive remains directly recoverable through raw_cursor
        rc, tr_out = self.hist("trace", self.giant_eid, "--cursor", d["raw_cursor"], "--json")
        self.assertEqual(rc, 0, tr_out[:200])
        tr = self._assert_envelope(tr_out, is_json=True)
        self.assertIn(self.giant_uuid, tr["data"])

        rc, out_txt = self.hist("show", self.giant_eid)
        self.assertEqual(rc, 0)
        self._assert_envelope(out_txt, is_json=False)
        self.assertIn("meta_cut:", out_txt)
        self.assertIn("raw_cursor:", out_txt)

        # 2. `hist show` JSON & text on encrypted null-text event with 50,000-byte tool metadata
        rc, out_enc_j = self.hist("show", enc_eid, "--json")
        self.assertEqual(rc, 0, out_enc_j[:200])
        de = self._assert_envelope(out_enc_j, is_json=True)
        self.assertEqual(de["content_state"], "encrypted")
        self.assertIsNone(de["text"])
        self.assertIn("gap", de)
        self.assertIn("raw_cursor", de)
        self.assertEqual(de["truncated_metadata"]["tool"]["original_bytes"], 50000)

        rc, out_enc_t = self.hist("show", enc_eid)
        self.assertEqual(rc, 0)
        self._assert_envelope(out_enc_t, is_json=False)

        # 3. All list/query commands stay <= 32768 bytes in JSON and text even with 50 KiB lane/title/query
        huge_q = "pelicans " + ("q" * 40000)
        for args, is_json, ok_rcs in (
            (["recent", "--limit", "50", "--json"], True, (0,)),
            (["recent", "--limit", "50"], False, (0,)),
            (["thread", self.SID, "-n", "50", "--json"], True, (0,)),
            (["thread", self.SID, "-n", "50"], False, (0,)),
            (["search", huge_q, "--json"], True, (0, 1)),
            (["search", huge_q], False, (0, 1)),
            (["said", huge_q, "--json"], True, (0, 1)),
            (["said", huge_q], False, (0, 1)),
            (["human", "--day", "2030-01-02", "--json"], True, (0,)),
            (["human", "--day", "2030-01-02", "--with-unknown"], False, (0,)),
        ):
            with self.subTest(args=args[:2], is_json=is_json):
                rc, out = self.hist(*args)
                self.assertIn(rc, ok_rcs)
                self._assert_envelope(out, is_json=is_json)

        # 4. Giant error inputs stay <= 32768 UTF-8 bytes in BOTH JSON stdout and text stderr
        giant_bad = "x" * 50000
        for args in (
            ["show", giant_bad, "--json"],
            ["show", giant_bad],
            ["show", "claude-code:%s:nonexistent:0" % giant_bad, "--json"],
            ["show", "claude-code:%s:nonexistent:0" % giant_bad],
            ["thread", giant_bad, "--json"],
            ["thread", giant_bad],
            ["human", "--day", giant_bad, "--json"],
            ["human", "--day", giant_bad],
        ):
            with self.subTest(err_args=args):
                rc, out, err = self._hist_both(*args)
                self.assertNotEqual(rc, 0)
                self.assertLessEqual(len(out.encode("utf-8")), 32768)
                self.assertLessEqual(len(err.encode("utf-8")), 32768)
                if "--json" in args:
                    ed = json.loads(out)
                    self.assertIn("error", ed)
                    self.assertIn("code", ed)

        # 5. Direct final serializer contract: never independently drops records; emits bounded error on overflow
        adv = {
            "command": "show",
            "event_id": self.giant_eid,
            "archive_ref": {"obj": "a/b/g000001.s000001.jsonl", "gen": 1, "off": 0, "len": 100,
                            "manifest_sha256": "0" * 64, "zst": False},
            "raw_cursor": "cursor-token",
            "tool": "z" * 60000,
            "extra_huge": "y" * 60000,
            "envelope": {"max_records": 1, "max_bytes": 32768, "records": 1, "bytes": 32768},
        }
        s, nb = retrieve.serialize_json_bounded(adv, 32768)
        self.assertLessEqual(nb, 32768)
        self.assertLessEqual(len((s + "\n").encode("utf-8")), 32768)
        parsed = json.loads(s)
        self.assertEqual(parsed["code"], "envelope_error")
        self.assertEqual(parsed["archive_ref"]["obj"], "a/b/g000001.s000001.jsonl")
        self.assertEqual(parsed["raw_cursor"], "cursor-token")
        self.assertTrue(parsed.get("envelope_truncated"))

        over_list = {
            "records": [{"event_id": "e:%d" % i} for i in range(60)],
            "envelope": {"max_records": 50, "max_bytes": 32768, "records": 60, "bytes": 32768},
        }
        s2, nb2 = retrieve.serialize_json_bounded(over_list, 32768)
        self.assertLessEqual(nb2, 32768)
        p2 = json.loads(s2)
        self.assertEqual(p2["code"], "envelope_error")
        self.assertNotIn("records", p2)

        over_bytes_list = {
            "records": [{"event_id": "e:1", "text": "a" * 20000}, {"event_id": "e:2", "text": "b" * 20000}],
            "next_cursor": "cursor-pointing-to-e2",
            "envelope": {"max_records": 50, "max_bytes": 32768, "records": 2, "bytes": 32768},
        }
        s3, nb3 = retrieve.serialize_json_bounded(over_bytes_list, 32768)
        self.assertLessEqual(nb3, 32768)
        p3 = json.loads(s3)
        self.assertEqual(p3["code"], "envelope_error")
        self.assertNotIn("records", p3)

        err_s = retrieve.bound_error_json("stale_cursor", "bad " + ("m" * 60000), 32768)
        self.assertLessEqual(len((err_s + "\n").encode("utf-8")), 32768)
        self.assertTrue(json.loads(err_s)["error_truncated"])

        # 6. Non-UTF-8 raw archive record (base64 trace path) stays <= 32768 bytes and reconstructs byte-exact
        raw_dir = os.path.join(self.cfg().raw_dir, "claude-code", "bin-stream")
        os.makedirs(raw_dir, exist_ok=True)
        seg_name = "g000001.s000001.jsonl"
        seg_path = os.path.join(raw_dir, seg_name)
        bin_rec = bytes([0x80, 0xFF, 0xFE, 0x00, 0xC3, 0x28]) * 4500  # 27,000 non-UTF-8 bytes
        with open(seg_path, "wb") as f:
            f.write(bin_rec + b"\n")
        with open(os.path.join(raw_dir, "manifest.jsonl"), "w") as f:
            f.write(json.dumps({
                "gen": 1, "seg": 1, "obj": seg_name, "src": "/tmp/bin.jsonl",
                "src_start": 0, "src_end": len(bin_rec) + 1,
                "arch_start": 0, "arch_end": len(bin_rec) + 1,
                "sha256": hashlib.sha256(bin_rec + b"\n").hexdigest(), "ts": 1,
            }) + "\n")
        c = self.db()
        obj_id = c.execute("INSERT INTO obj(rel, zst) VALUES(?,?)",
                           ("claude-code/bin-stream/" + seg_name, 0)).lastrowid
        sess_id = c.execute("SELECT id FROM sess WHERE sid=?", (self.SID,)).fetchone()[0]
        bin_uid = make._u(99955)
        c.execute(
            "INSERT INTO event(sess, native, block, ts, role, kind, origin, content_state, private, text, text_len, chash, obj, off, len) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (sess_id, bin_uid, 0, 1900000000000, "system", "raw_bin", "unknown", "unsupported", 0, None, 0, 0, obj_id, 0, len(bin_rec)),
        )
        c.commit()
        c.close()
        bin_eid = "claude-code:%s:%s:0" % (self.SID, bin_uid)
        rebuilt_bin = []
        bcur = None
        while True:
            bargs = ["trace", bin_eid, "--json"] + (["--cursor", bcur] if bcur else [])
            rc_b, out_b = self.hist(*bargs)
            self.assertEqual(rc_b, 0, out_b)
            dbin = self._assert_envelope(out_b, is_json=True)
            self.assertEqual(dbin["encoding"], "base64")
            rebuilt_bin.append(base64.b64decode(dbin["data"]))
            if dbin["complete"]:
                break
            bcur = dbin["next_cursor"]
        self.assertGreater(len(rebuilt_bin), 1)
        self.assertEqual(b"".join(rebuilt_bin), bin_rec)

    def test_h2_middle_archive_mutation_plain_and_export(self):
        self._seed_corpus(n_extra=0, with_giant=True)
        # Issue valid trace and show cursors on the ~140 KiB giant record
        rc, out = self.hist("trace", self.giant_eid, "--json")
        self.assertEqual(rc, 0, out)
        d = json.loads(out)
        trace_cur = d["next_cursor"]
        self.assertIsNotNone(trace_cur)

        rc, show_out = self.hist("show", self.giant_eid, "--json")
        self.assertEqual(rc, 0, show_out)
        show_cur = json.loads(show_out)["next_cursor"]
        self.assertIsNotNone(show_cur)

        obj_path = os.path.join(self.cfg().raw_dir, d["archive_ref"]["obj"])
        off = d["archive_ref"]["off"]
        length = d["archive_ref"]["len"]
        # Pick a byte strictly outside both 4 KiB edges and past first_returned_end
        mut_rel = d["byte_range"]["end"] + 1000
        self.assertGreater(mut_rel, 4096)
        self.assertLess(mut_rel, length - 4096)
        pos = off + mut_rel

        with open(obj_path, "r+b") as f:
            f.seek(pos)
            orig_byte = f.read(1)
            f.seek(pos)
            f.write(bytes([orig_byte[0] ^ 0x20]))

        try:
            # Old trace and show cursors MUST be refused as stale_cursor
            for cmd in (
                ["trace", self.giant_eid, "--cursor", trace_cur, "--json"],
                ["show", self.giant_eid, "--cursor", show_cur, "--json"],
            ):
                with self.subTest(cmd=cmd[:2]):
                    rc2, out2 = self.hist(*cmd)
                    self.assertEqual(rc2, 2, out2)
                    self.assertEqual(json.loads(out2)["code"], "stale_cursor")

            # Direct trace/show without cursor MUST also refuse corrupted archive bytes
            rc3, out3 = self.hist("trace", self.giant_eid, "--json")
            self.assertEqual(rc3, 2, out3)
            self.assertEqual(json.loads(out3)["code"], "archive_error")

            # Export referencing the corrupted middle range MUST fail and leave no output artifact
            bad_export = os.path.join(self.tmp, "exports", "corrupt-plain.jsonl")
            rc4, out4 = self.hist("export", "--into", bad_export)
            self.assertEqual(rc4, 2, out4)
            self.assertEqual(json.loads(out4)["code"], "export_error")
            self.assertFalse(os.path.exists(bad_export))
        finally:
            with open(obj_path, "r+b") as f:
                f.seek(pos)
                f.write(orig_byte)

        # Restoring exact bytes makes existing cursors and export succeed again
        rc5, out5 = self.hist("trace", self.giant_eid, "--cursor", trace_cur, "--json")
        self.assertEqual(rc5, 0, out5)
        ok_export = os.path.join(self.tmp, "exports", "restored-plain.jsonl")
        rc6, out6 = self.hist("export", "--into", ok_export)
        self.assertEqual(rc6, 0, out6)
        self.assertTrue(os.path.exists(ok_export))

        # Normal append in the same generation keeps existing trace_cur valid
        make._w(self.claude_path, [dict(
            type="user", uuid=make._u(99088), sessionId=self.SID, cwd="/workspace/demo/alpha",
            timestamp="2030-01-02T11:50:00.000Z", origin={"kind": "human"},
            message={"role": "user", "content": "normal same-generation append"},
        )], mode="a")
        st = self.ingest()
        self.assertEqual(st["new_generations"], 0)
        rc7, out7 = self.hist("trace", self.giant_eid, "--cursor", trace_cur, "--json")
        self.assertEqual(rc7, 0, out7)

    @unittest.skipUnless(ZSTD, "zstd not installed")
    def test_h2_middle_archive_mutation_compressed_zst_and_export(self):
        tid = "0a000000-0000-7000-8000-00000000008z"
        p, _ = make.codex_session(self.codex, tid=tid, name="rollout-zst-middle.jsonl")
        # High-entropy printable payload so the compressed .zst object itself exceeds 16 KiB
        rng = random.Random(20261201)
        alphabet = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789 "
        big_text = "".join(rng.choice(alphabet) for _ in range(48000))
        make._w(p, [dict(
            timestamp="2030-02-03T08:50:00.000Z", ordinal=99, type="response_item",
            payload={"type": "message", "role": "user", "content": [{"type": "input_text", "text": big_text}]},
        )], mode="a")
        subprocess.run([ZSTD, "-q", "--rm", p], check=True)
        self.ingest()

        eid = "codex:%s:99:0" % tid
        rc, out = self.hist("trace", eid, "--json")
        self.assertEqual(rc, 0, out)
        d = json.loads(out)
        zst_cur = d["next_cursor"]
        self.assertIsNotNone(zst_cur)
        self.assertTrue(d["archive_ref"]["zst"])
        zst_path = os.path.join(self.cfg().raw_dir, d["archive_ref"]["obj"])
        zst_size = os.path.getsize(zst_path)
        self.assertGreater(zst_size, 12000)

        # Case A: Direct middle-byte mutation in compressed .zst outside both 4 KiB edges
        mid = zst_size // 2
        self.assertGreater(mid, 4096)
        self.assertLess(mid, zst_size - 4096)
        with open(zst_path, "rb") as f:
            orig_zst = f.read()
        with open(zst_path, "r+b") as f:
            f.seek(mid)
            f.write(bytes([orig_zst[mid] ^ 0x55]))
        try:
            rc2, out2 = self.hist("trace", eid, "--cursor", zst_cur, "--json")
            self.assertEqual(rc2, 2, out2)
            self.assertEqual(json.loads(out2)["code"], "stale_cursor")

            bad_exp = os.path.join(self.tmp, "exports", "corrupt-zst-a.jsonl")
            rc3, out3 = self.hist("export", "--into", bad_exp)
            self.assertEqual(rc3, 2, out3)
            self.assertEqual(json.loads(out3)["code"], "export_error")
            self.assertFalse(os.path.exists(bad_exp))

            # Case B: Valid recompressed .zst with a single middle byte changed in decompressed record
            plain_raw = subprocess.run([ZSTD, "-q", "-dc"], input=orig_zst, stdout=subprocess.PIPE, check=True).stdout
            mut_plain = bytearray(plain_raw)
            mid_p = len(mut_plain) // 2
            mut_plain[mid_p] ^= 0x20
            recomp = subprocess.run([ZSTD, "-q", "-c"], input=bytes(mut_plain), stdout=subprocess.PIPE, check=True).stdout
            with open(zst_path, "wb") as f:
                f.write(recomp)

            rc4, out4 = self.hist("trace", eid, "--cursor", zst_cur, "--json")
            self.assertEqual(rc4, 2, out4)
            self.assertEqual(json.loads(out4)["code"], "stale_cursor")

            bad_exp2 = os.path.join(self.tmp, "exports", "corrupt-zst-b.jsonl")
            rc5, out5 = self.hist("export", "--into", bad_exp2)
            self.assertEqual(rc5, 2, out5)
            self.assertEqual(json.loads(out5)["code"], "export_error")
            self.assertFalse(os.path.exists(bad_exp2))
        finally:
            with open(zst_path, "wb") as f:
                f.write(orig_zst)

        # Restored .zst succeeds cleanly for both continuation and export
        rc6, out6 = self.hist("trace", eid, "--cursor", zst_cur, "--json")
        self.assertEqual(rc6, 0, out6)
        ok_exp = os.path.join(self.tmp, "exports", "restored-zst.jsonl")
        rc7, out7 = self.hist("export", "--into", ok_exp)
        self.assertEqual(rc7, 0, out7)
        self.assertTrue(os.path.exists(ok_exp))

    def test_h3_said_long_normalized_quote_giant_record_and_boundary_crossing(self):
        self._seed_corpus(n_extra=0, with_giant=False)
        # 1. Exact R1 repro shape: 80-word normalized quote embedded in >64 KiB text
        phrase = "alpha — beta " + " ".join("marker%03d" % i for i in range(80))
        query = phrase.replace(" — ", " - ")
        long_text = ("filler " * 9000) + phrase + (" tail" * 9000)
        u_long = make._u(99991)

        # 2. Boundary-crossing normalization: place multi-byte —, ’, …, mixed \xa0/\n/\t, and split word
        # right across the 32,768-byte chunk boundary!
        pad_len = 32760
        boundary_phrase = "crossword\xa0 \n\t  don’t — wait… splitboundaryword endmark"
        boundary_text = ("p" * pad_len) + " " + boundary_phrase + (" z" * 2000)
        boundary_query = "crossword don't - wait... splitboundaryword endmark"
        u_bound = make._u(99992)

        make._w(self.claude_path, [
            dict(type="user", uuid=u_long, sessionId=self.SID, cwd="/workspace/demo/alpha",
                 timestamp="2030-01-02T11:45:00.000Z", origin={"kind": "human"},
                 message={"role": "user", "content": long_text}),
            dict(type="user", uuid=u_bound, sessionId=self.SID, cwd="/workspace/demo/alpha",
                 timestamp="2030-01-02T11:46:00.000Z", origin={"kind": "human"},
                 message={"role": "user", "content": boundary_text}),
        ], mode="a")
        self.ingest()

        # Verify 80-word normalized quote in >64 KiB text (JSON + --who human + text)
        rc, out = self.hist("said", query, "--who", "any", "--json")
        self.assertEqual(rc, 0, out)
        q = self._assert_envelope(out, is_json=True)
        self.assertEqual(q["mode"], "normalized")
        self.assertFalse(q["incomplete"])
        self.assertEqual(len(q["hits"]), 1)
        self.assertEqual(q["hits"][0]["origin"], "human")
        self.assertIn(u_long, q["hits"][0]["event_id"])

        rc_n, out_n = self.hist("said", query, "--who", "human")
        self.assertEqual(rc_n, 0, out_n)
        self._assert_envelope(out_n, is_json=False)
        self.assertIn("== human: 1", out_n)
        self.assertIn(u_long, out_n)

        # Verify boundary-crossing normalization at 32 KiB chunk edge (and tiny 64-byte chunks directly)
        rc_b, out_b = self.hist("said", boundary_query, "--who", "any", "--json")
        self.assertEqual(rc_b, 0, out_b)
        qb = self._assert_envelope(out_b, is_json=True)
        self.assertEqual(qb["mode"], "normalized")
        self.assertEqual(len(qb["hits"]), 1)
        self.assertIn(u_bound, qb["hits"][0]["event_id"])

        c = self.db()
        rid, tb = c.execute(
            "SELECT id, length(CAST(text AS BLOB)) FROM event WHERE native=?", (u_bound,)
        ).fetchone()
        matched_64, exc_64, _ = retrieve.match_normalized_stream(
            c, rid, tb, retrieve.norm(boundary_query), chunk_bytes=64
        )
        c.close()
        self.assertTrue(matched_64)
        self.assertIn("splitboundaryword", exc_64)

    def test_h3_said_beyond_500_candidates_incomplete_and_lossless_continuation(self):
        self._seed_corpus(n_extra=0, with_giant=False)
        # Seed 530 FTS candidates containing words "amber" and "beacon"
        # Non-matching candidates have "amber" and "beacon" separated ("beacon ... amber")
        # True normalized hits use "amber — beacon" (so exact "amber - beacon" fails -> normalized branch)
        recs = []
        base_ts = dt.datetime(2030, 1, 2, 12, 0, 0, tzinfo=dt.timezone.utc)
        hit_indices = {512: "human", 522: "unknown", 525: "agent"}
        scatter_indices = {10: "human", 250: "unknown", 505: "human", 515: "agent", 526: "unknown"}

        for i in range(530):
            ts = (base_ts + dt.timedelta(seconds=i)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
            uid = make._u(200000 + i)
            if i in hit_indices:
                content = "late payload %03d amber — beacon confirmed" % i
                orig_kind = hit_indices[i]
            elif i in scatter_indices:
                content = "scatter %03d cobalt — lantern confirmed plus beacon and amber" % i
                orig_kind = scatter_indices[i]
            else:
                content = "decoy %03d beacon before amber and lantern before cobalt" % i
                orig_kind = "human"
            rec = dict(type="user", uuid=uid, sessionId=self.SID, cwd="/workspace/demo/alpha",
                       timestamp=ts, message={"role": "user", "content": content})
            if orig_kind == "human":
                rec["origin"] = {"kind": "human"}
            elif orig_kind == "agent":
                rec["isSidechain"] = True
            recs.append(rec)
        make._w(self.claude_path, recs, mode="a")
        self.ingest()

        # 1. Hits ONLY beyond candidate #500 (`--who human --json`):
        # Page 1 scans 500 candidates, returns exit 0 + incomplete=True + next_cursor (NOT false exit 1!)
        rc1, out1 = self.hist("said", "amber - beacon", "--who", "human", "--json")
        self.assertEqual(rc1, 0, out1)
        d1 = self._assert_envelope(out1, is_json=True)
        self.assertEqual(d1["mode"], "normalized")
        self.assertEqual(d1["hits"], [])
        self.assertTrue(d1["incomplete"])
        self.assertTrue(d1["scan_incomplete"])
        self.assertEqual(d1["incomplete_reason"], "scan_budget_exhausted")
        self.assertEqual(d1["candidates_scanned"], 500)
        self.assertTrue(d1["has_more"])
        self.assertIsNotNone(d1["next_cursor"])

        # Page 2 resumes past #500, finds exact human #512 and unknown #522, hides agent #525
        rc2, out2 = self.hist("said", "amber - beacon", "--who", "human", "--cursor", d1["next_cursor"], "--json")
        self.assertEqual(rc2, 0, out2)
        d2 = self._assert_envelope(out2, is_json=True)
        self.assertFalse(d2["incomplete"])
        self.assertFalse(d2["has_more"])
        self.assertIsNone(d2["next_cursor"])
        self.assertEqual(d2["hidden_agent"], 1)
        got_origins = [(h["event_id"].split(":")[2], h["origin"]) for h in d2["hits"]]
        self.assertEqual(got_origins, [(make._u(200512), "human"), (make._u(200522), "unknown")])

        # Text mode also reports incomplete scan with exit 0 and next_cursor, then completes
        rc_t1, out_t1 = self.hist("said", "amber - beacon", "--who", "human")
        self.assertEqual(rc_t1, 0, out_t1)
        self._assert_envelope(out_t1, is_json=False)
        self.assertIn("scan incomplete", out_t1)
        self.assertIn("next_cursor:", out_t1)
        tcur = [ln.split("next_cursor:", 1)[1].strip() for ln in out_t1.splitlines() if ln.startswith("next_cursor:")][0]
        rc_t2, out_t2 = self.hist("said", "amber - beacon", "--who", "human", "--cursor", tcur)
        self.assertEqual(rc_t2, 0, out_t2)
        self.assertIn("== human: 1", out_t2)
        self.assertIn("unknown origin (not proven human): 1", out_t2)
        self.assertIn("1 agent-origin match(es) hidden", out_t2)

        # 2. Scattered hits across #10, #250, #505, #515, #526 with small --limit 2 and --who any:
        # Full cursor walk collects exact 5 matches with ZERO missing and ZERO duplicates
        collected = []
        cur = None
        pages = 0
        while True:
            args = ["said", "cobalt - lantern", "--who", "any", "--limit", "2", "--json"]
            if cur:
                args += ["--cursor", cur]
            rc_s, out_s = self.hist(*args)
            self.assertEqual(rc_s, 0, out_s)
            ds = self._assert_envelope(out_s, is_json=True, max_records=2)
            pages += 1
            collected.extend((h["event_id"].split(":")[2], h["origin"]) for h in ds["hits"])
            if not ds["has_more"]:
                self.assertIsNone(ds["next_cursor"])
                self.assertFalse(ds["incomplete"])
                break
            cur = ds["next_cursor"]
        self.assertGreaterEqual(pages, 3)
        expected_scatter = [(make._u(200000 + idx), scatter_indices[idx]) for idx in sorted(scatter_indices)]
        self.assertEqual(collected, expected_scatter)

        # 3. 530 candidates with ZERO true matches anywhere: page 1 incomplete (exit 0), page 2 definitive no-match (exit 1)
        rc_z1, out_z1 = self.hist("said", "amber - cobalt", "--who", "any", "--json")
        self.assertEqual(rc_z1, 0, out_z1)
        dz1 = self._assert_envelope(out_z1, is_json=True)
        self.assertTrue(dz1["scan_incomplete"])
        self.assertEqual(dz1["hits"], [])
        rc_z2, out_z2 = self.hist("said", "amber - cobalt", "--who", "any", "--cursor", dz1["next_cursor"], "--json")
        self.assertEqual(rc_z2, 1, out_z2)
        dz2 = self._assert_envelope(out_z2, is_json=True)
        self.assertFalse(dz2["scan_incomplete"])
        self.assertFalse(dz2["has_more"])
        self.assertEqual(dz2["hits"], [])

        # 4. Exact-mode `said` paging across interleaved human/unknown/agent origins: zero missing, zero dupes
        exact_got = []
        ecur = None
        while True:
            eargs = ["said", "cobalt — lantern", "--who", "any", "--limit", "2", "--json"]
            if ecur:
                eargs += ["--cursor", ecur]
            rc_e, out_e = self.hist(*eargs)
            self.assertEqual(rc_e, 0, out_e)
            de = self._assert_envelope(out_e, is_json=True, max_records=2)
            self.assertEqual(de["mode"], "exact")
            exact_got.extend((h["event_id"].split(":")[2], h["origin"]) for h in de["hits"])
            if not de["has_more"]:
                break
            ecur = de["next_cursor"]
        self.assertEqual(exact_got, expected_scatter)

    def test_h4_timeline_text_interleaved_sessions_and_byte_limited_no_dupes_or_skips(self):
        # 1. Exact R2 fixture: 6 alternating-session hits walked with `--timeline --limit 3`
        sid_a = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        sid_b = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
        p_a = os.path.join(self.claude, "-home-demo-alpha", "%s.jsonl" % sid_a)
        p_b = os.path.join(self.claude, "-home-demo-alpha", "%s.jsonl" % sid_b)
        base_ts = dt.datetime(2030, 1, 3, 10, 0, 0, tzinfo=dt.timezone.utc)
        recs_a, recs_b = [], []
        for idx in range(1, 7):
            ts = (base_ts + dt.timedelta(seconds=idx * 10)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
            sid = sid_a if idx % 2 == 1 else sid_b
            rec = dict(
                type="user", uuid=make._u(400000 + idx), sessionId=sid, cwd="/workspace/demo/alpha",
                timestamp=ts, origin={"kind": "human"},
                message={"role": "user", "content": "quartzmarker interleaved item-%02d end" % idx},
            )
            (recs_a if idx % 2 == 1 else recs_b).append(rec)
        make._w(p_a, recs_a)
        make._w(p_b, recs_b)
        self.ingest()

        def walk_timeline_text(query, limit, expected_pattern):
            seen = []
            pages = 0
            cur = None
            while True:
                args = ["search", query, "--timeline", "--limit", str(limit)]
                if cur:
                    args += ["--cursor", cur]
                rc, out = self.hist(*args)
                self.assertEqual(rc, 0, out)
                self._assert_envelope(out, is_json=False)
                pages += 1
                found = re.findall(expected_pattern, out)
                seen.extend(found)
                nc_lines = [ln.split("next_cursor:", 1)[1].strip()
                            for ln in out.splitlines() if ln.startswith("next_cursor:")]
                if not nc_lines:
                    break
                cur = nc_lines[0]
            return seen, pages

        seen_6, pages_6 = walk_timeline_text("quartzmarker", 3, r"item-\d\d")
        self.assertEqual(pages_6, 2)
        self.assertEqual(len(seen_6), 6, seen_6)
        self.assertEqual(sorted(seen_6), ["item-%02d" % i for i in range(1, 7)])

        # 2. Byte-limited variant on the exact 6 alternating-session hits (tight envelope splits mid-batch)
        with mock.patch.object(cli, "MAX_BYTES", 950):
            seen_tight, pages_tight = walk_timeline_text("quartzmarker", 6, r"item-\d\d")
        self.assertGreaterEqual(pages_tight, 2)
        self.assertEqual(len(seen_tight), 6, seen_tight)
        self.assertEqual(sorted(seen_tight), ["item-%02d" % i for i in range(1, 7)])

        # 3. Real 32 KiB byte-limited alternating-session timeline walk (no monkeypatching):
        # 50 alternating sessions with 4-byte UTF-8 snippets (> 32 KiB combined) must split cleanly
        # across pages under the natural 32,768-byte ceiling with zero duplicates and zero skips.
        recs_big = {}
        big_ts = dt.datetime(2030, 1, 4, 10, 0, 0, tzinfo=dt.timezone.utc)
        n_big = 60
        for idx in range(1, n_big + 1):
            sid = "cc%06d-cccc-4ccc-8ccc-cccccccccccc" % (idx % 30)
            ts = (big_ts + dt.timedelta(seconds=idx)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
            # 120 4-byte emoji chars = 480 UTF-8 bytes per snippet line plus session header overhead
            payload = "zirconbyte tag-%03d %s" % (idx, "🚀" * 120)
            recs_big.setdefault(sid, []).append(dict(
                type="user", uuid=make._u(410000 + idx), sessionId=sid, cwd="/workspace/demo/alpha",
                timestamp=ts, origin={"kind": "human"},
                message={"role": "user", "content": payload},
            ))
        for sid, rlist in recs_big.items():
            make._w(os.path.join(self.claude, "-home-demo-alpha", "%s.jsonl" % sid), rlist)
        self.ingest()

        seen_big, pages_big = walk_timeline_text("zirconbyte", 50, r"tag-\d\d\d")
        self.assertGreaterEqual(pages_big, 2)
        self.assertEqual(len(seen_big), n_big, "expected %d hits, got %d" % (n_big, len(seen_big)))
        self.assertEqual(sorted(seen_big), ["tag-%03d" % i for i in range(1, n_big + 1)])

    def test_h5_ranked_search_fingerprint_rejects_same_cardinality_content_edits(self):
        # Exact R2 fixture: 4 equal documents, page 1 of limit 2, update doc 3 text keeping
        # identical FTS row count and max event id -> old ranked cursor MUST be rejected via CLI.
        sid = self.SID
        p = os.path.join(self.claude, "-home-demo-alpha", "%s.jsonl" % sid)
        base_ts = dt.datetime(2030, 1, 5, 10, 0, 0, tzinfo=dt.timezone.utc)
        orig_text = "topazbeacon alpha beta gamma"
        recs = []
        for i in range(1, 5):
            ts = (base_ts + dt.timedelta(seconds=i)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
            recs.append(dict(
                type="user", uuid=make._u(500000 + i), sessionId=sid, cwd="/workspace/demo/alpha",
                timestamp=ts, origin={"kind": "human"},
                message={"role": "user", "content": orig_text},
            ))
        make._w(p, recs)
        self.ingest()

        # Page 1 JSON and text cursors
        rc1, out1 = self.hist("search", "topazbeacon", "--limit", "2", "--json")
        self.assertEqual(rc1, 0, out1)
        d1 = self._assert_envelope(out1, is_json=True)
        self.assertEqual(len(d1["hits"]), 2)
        self.assertTrue(d1["has_more"])
        old_json_cur = d1["next_cursor"]
        self.assertIsNotNone(old_json_cur)

        rc1_t, out1_t = self.hist("search", "topazbeacon", "--limit", "2")
        self.assertEqual(rc1_t, 0, out1_t)
        old_txt_cur = [ln.split("next_cursor:", 1)[1].strip()
                       for ln in out1_t.splitlines() if ln.startswith("next_cursor:")][0]

        # Sanity: before mutation, old cursor continues cleanly to the remaining 2 hits
        rc_ok, out_ok = self.hist("search", "topazbeacon", "--limit", "2", "--cursor", old_json_cur, "--json")
        self.assertEqual(rc_ok, 0, out_ok)
        d_ok = self._assert_envelope(out_ok, is_json=True)
        self.assertEqual(len(d_ok["hits"]), 2)
        self.assertFalse(d_ok["has_more"])
        self.assertEqual(
            len({h["event_id"] for h in d1["hits"]} | {h["event_id"] for h in d_ok["hits"]}), 4
        )

        # Mutation A: update doc 3 indexed text to shift BM25 while preserving FTS count & MAX(event.id)
        c = self.db()
        cnt_before, max_before = c.execute(
            "SELECT (SELECT COUNT(*) FROM fts), (SELECT MAX(id) FROM event)"
        ).fetchone()
        doc3_id = c.execute("SELECT id FROM event WHERE native=?", (make._u(500003),)).fetchone()[0]
        new_text_a = "topazbeacon " + ("padding " * 25)
        c.execute("INSERT INTO fts(fts, rowid, text) VALUES('delete', ?, ?)", (doc3_id, orig_text))
        c.execute("UPDATE event SET text=?, text_len=? WHERE id=?", (new_text_a, len(new_text_a), doc3_id))
        c.execute("INSERT INTO fts(rowid, text) VALUES(?, ?)", (doc3_id, new_text_a))
        c.commit()
        cnt_after_a, max_after_a = c.execute(
            "SELECT (SELECT COUNT(*) FROM fts), (SELECT MAX(id) FROM event)"
        ).fetchone()
        c.close()
        self.assertEqual((cnt_after_a, max_after_a), (cnt_before, max_before))

        rc_mut_a, out_mut_a = self.hist("search", "topazbeacon", "--limit", "2", "--cursor", old_json_cur, "--json")
        self.assertEqual(rc_mut_a, 2, out_mut_a)
        dm_a = self._assert_envelope(out_mut_a, is_json=True)
        self.assertEqual(dm_a["code"], "stale_cursor")

        rc_mut_t, out_mut_t, err_mut_t = self._hist_both("search", "topazbeacon", "--limit", "2", "--cursor", old_txt_cur)
        self.assertEqual(rc_mut_t, 2, (out_mut_t, err_mut_t))
        self.assertIn("stale_cursor", err_mut_t)

        # Mutation B: capture fresh cursor, then do a same-length, same-token-count content edit + FTS rebuild
        rc2, out2 = self.hist("search", "topazbeacon", "--limit", "2", "--json")
        self.assertEqual(rc2, 0, out2)
        fresh_cur = json.loads(out2)["next_cursor"]
        self.assertIsNotNone(fresh_cur)

        c = self.db()
        doc4_id = c.execute("SELECT id FROM event WHERE native=?", (make._u(500004),)).fetchone()[0]
        new_text_b = "topazbeacon alpha beta omega"
        self.assertEqual(len(new_text_b), len(orig_text))
        c.execute("UPDATE event SET text=? WHERE id=?", (new_text_b, doc4_id))
        c.execute("INSERT INTO fts(fts) VALUES('rebuild')")
        c.commit()
        cnt_after_b, max_after_b = c.execute(
            "SELECT (SELECT COUNT(*) FROM fts), (SELECT MAX(id) FROM event)"
        ).fetchone()
        c.close()
        self.assertEqual((cnt_after_b, max_after_b), (cnt_before, max_before))

        rc_mut_b, out_mut_b = self.hist("search", "topazbeacon", "--limit", "2", "--cursor", fresh_cur, "--json")
        self.assertEqual(rc_mut_b, 2, out_mut_b)
        self.assertEqual(json.loads(out_mut_b)["code"], "stale_cursor")

        # Verify fts_corpus_fingerprint never materializes event.text
        c = self.db()
        traced = []
        c.set_trace_callback(traced.append)
        try:
            fp = retrieve.fts_corpus_fingerprint(c)
            self.assertEqual(len(fp), 32)
        finally:
            c.close()
        self.assertTrue(any("fts_data" in q for q in traced))
        for q in traced:
            self.assertNotIn("event.text", q)
            self.assertNotIn("SELECT text", q)

    def test_h6_sql_bounded_giant_token_snippet_and_giant_metadata(self):
        # Exact R2 repro: 1,000,006-char token ("needle" + "x"*1_000_000), match after 1M token,
        # and 1,000,000-char metadata (tool, lane, turn, scope, call_id, title).
        sid = self.SID
        p = os.path.join(self.claude, "-home-demo-alpha", "%s.jsonl" % sid)
        u1 = make._u(600001)
        u2 = make._u(600002)
        giant_tok1 = "needle" + ("x" * 1000000)
        giant_tok2 = ("a" * 1000000) + " needle " + ("b" * 1000000)
        make._w(p, [
            dict(
                type="user", uuid=u1, sessionId=sid, cwd="/workspace/demo/alpha",
                timestamp="2030-01-06T10:00:00.000Z", origin={"kind": "human"},
                message={"role": "user", "content": giant_tok1},
            ),
            dict(
                type="user", uuid=u2, sessionId=sid, cwd="/workspace/demo/alpha",
                timestamp="2030-01-06T10:00:05.000Z", origin={"kind": "human"},
                message={"role": "user", "content": giant_tok2},
            ),
        ])
        self.ingest()

        c = self.db()
        rid1 = c.execute("SELECT id FROM event WHERE native=?", (u1,)).fetchone()[0]
        rid2 = c.execute("SELECT id FROM event WHERE native=?", (u2,)).fetchone()[0]
        c.execute(
            "UPDATE event SET tool=?, lane=?, turn=?, scope=?, call_id=? WHERE id=?",
            ("t" * 1000000, "l" * 1000000, "u" * 1000000, "s" * 1000000, "c" * 1000000, rid1),
        )
        c.execute("UPDATE sess SET title=?, lane=? WHERE sid=?", ("T" * 1000000, "L" * 1000000, sid))
        c.commit()
        c.close()

        eid1 = "claude-code:%s:%s:0" % (sid, u1)
        eid2 = "claude-code:%s:%s:0" % (sid, u2)

        # 1. Direct helper checks: giant fields & giant tokens NEVER cross into Python whole
        cfg = self.cfg()
        h = cli.Hist(cfg, out=io.StringIO())
        try:
            rows = h.fetch_bounded([rid1])
            self.assertEqual(len(rows), 1)
            r1 = rows[0]
            self.assertLessEqual(len(r1["tool"]), 512)
            self.assertEqual(r1["tool_bytes"], 1000000)
            self.assertLessEqual(len(r1["lane"]), 512)
            self.assertEqual(r1["lane_bytes"], 1000000)
            self.assertLessEqual(len(r1["turn"]), 512)
            self.assertEqual(r1["turn_bytes"], 1000000)
            self.assertLessEqual(len(r1["scope"]), 512)
            self.assertEqual(r1["scope_bytes"], 1000000)
            self.assertLessEqual(len(r1["text"]), 512)
            self.assertEqual(r1["text_bytes"], 1000006)

            snips, sbytes = h._fetch_bounded_snippets("needle*", [rid1, rid2])
            self.assertLessEqual(len(snips[rid1]), 513)
            self.assertEqual(sbytes[rid1], 1000008)
            self.assertIn("[needle", snips[rid1])
            self.assertLessEqual(len(snips[rid2]), 513)
            self.assertEqual(sbytes[rid2], 2000010)
            self.assertIn("[needle]", snips[rid2])
        finally:
            h.db.close()

        # 2. Instrument SQLite cursor fetching across search/show/recent/thread to prove
        # NO single SQL column value transferred into Python exceeds a bounded chunk.
        max_seen_sql_val = [0]

        class GuardCursor(sqlite3.Cursor):
            def _scan(self, row):
                if row is not None:
                    for v in row:
                        if isinstance(v, (str, bytes, bytearray)):
                            n = len(v)
                            if n > max_seen_sql_val[0]:
                                max_seen_sql_val[0] = n
                return row

            def fetchone(self):
                return self._scan(super().fetchone())

            def fetchall(self):
                rows = super().fetchall()
                for row in rows:
                    self._scan(row)
                return rows

            def fetchmany(self, size=None):
                rows = super().fetchmany() if size is None else super().fetchmany(size)
                for row in rows:
                    self._scan(row)
                return rows

        class GuardConn(sqlite3.Connection):
            def cursor(self, *a, **kw):
                return super().cursor(GuardCursor)

        h2 = cli.Hist(cfg, out=io.StringIO())
        h2.db.close()
        h2.db = sqlite3.connect("file:%s?mode=ro" % cfg.db_path, uri=True, factory=GuardConn)
        try:
            ap = cli.build_parser()
            for argv in (
                ["search", "needle*", "--timeline", "--json"],
                ["search", "needle*", "--timeline"],
                ["recent", "--limit", "10", "--json"],
                ["thread", sid, "-n", "10", "--json"],
            ):
                h2.out = io.StringIO()
                rc = getattr(h2, argv[0])(ap.parse_args(argv))
                self.assertEqual(rc, 0, argv)
            self.assertLessEqual(
                max_seen_sql_val[0], 2048,
                "bounded list/timeline SQL value exceeded 2 KiB: %d" % max_seen_sql_val[0],
            )
            for argv in (
                ["search", "needle*", "--json"],
                ["show", eid1, "--json"],
            ):
                h2.out = io.StringIO()
                rc = getattr(h2, argv[0])(ap.parse_args(argv))
                self.assertEqual(rc, 0, argv)
        finally:
            h2.db.close()
        # show reads at most SQL_TEXT_CHUNK_BYTES (28672); fts_data blocks <= 32779; NEVER ~1,000,000!
        self.assertLess(max_seen_sql_val[0], 65536, "giant SQL value crossed into Python: %d" % max_seen_sql_val[0])

        # 3. End-to-end CLI assertions: no silent omission, preserved lengths/truncation/recovery refs
        for extra in ([], ["--timeline"]):
            rc, out = self.hist("search", "needle*", "--json", *extra)
            self.assertEqual(rc, 0, out)
            d = self._assert_envelope(out, is_json=True)
            by_eid = {hit["event_id"]: hit for hit in d["hits"]}
            self.assertIn(eid1, by_eid)
            self.assertIn(eid2, by_eid)
            h1 = by_eid[eid1]
            self.assertTrue(h1["snippet_truncated"])
            self.assertEqual(h1["snippet_original_bytes"], 1000008)
            self.assertEqual(h1["text_bytes"], 1000006)
            self.assertTrue(h1["text_truncated"])
            self.assertEqual(h1["truncated_metadata"]["lane"]["original_bytes"], 1000000)
            self.assertIn("record_cursor", h1)
            self.assertIn("raw_cursor", h1)
            self.assertIn("archive_ref", h1)
            h2_hit = by_eid[eid2]
            self.assertTrue(h2_hit["snippet_truncated"])
            self.assertEqual(h2_hit["snippet_original_bytes"], 2000010)
            self.assertIn("[needle]", h2_hit["snippet"])

        rc_s, out_s = self.hist("show", eid1, "--json")
        self.assertEqual(rc_s, 0, out_s)
        ds = self._assert_envelope(out_s, is_json=True)
        self.assertEqual(ds["truncated_metadata"]["tool"]["original_bytes"], 1000000)
        self.assertEqual(ds["truncated_metadata"]["call_id"]["original_bytes"], 1000000)
        self.assertEqual(ds["truncated_metadata"]["lane"]["original_bytes"], 1000000)
        self.assertEqual(ds["truncated_metadata"]["turn"]["original_bytes"], 1000000)
        self.assertEqual(ds["truncated_metadata"]["scope"]["original_bytes"], 1000000)
        self.assertIn("raw_cursor", ds)
        self.assertIn("archive_ref", ds)

        rc_th, out_th = self.hist("thread", sid, "-n", "10", "--json")
        self.assertEqual(rc_th, 0, out_th)
        dth = self._assert_envelope(out_th, is_json=True)
        self.assertEqual(dth["session"]["truncated_metadata"]["title"]["original_bytes"], 1000000)
        self.assertEqual(dth["session"]["truncated_metadata"]["lane"]["original_bytes"], 1000000)


class TestAntigravity(Base):
    SID = "77777777-7777-4777-8777-777777777777"

    def setUp(self):
        super().setUp()
        self.brain = os.path.join(self.tmp, "brain")
        self.path, self.records = make.antigravity_session(self.brain)
        with open(self.cfgpath, "a") as f:
            f.write('\n[[source]]\nclient = "antigravity"\nroot = "%s"\n'
                    'include = ["transcript.jsonl"]\n' % self.brain)

    def test_ingest_and_uniform_retrieval(self):
        make.claude_session(self.claude)
        make.codex_session(self.codex)
        st = self.ingest()
        self.assertEqual(st["errors"], 0)
        rc, out = self.hist("search", "kestrels", "--client", "antigravity", "--json")
        self.assertEqual(rc, 0, out)
        hits = json.loads(out)["hits"]
        self.assertEqual({h["role"] for h in hits}, {"user", "assistant"})
        rc, out = self.hist("said", "Please count the violet kestrels.", "--who", "human",
                            "--client", "antigravity", "--json")
        self.assertEqual(rc, 0, out)
        hit = json.loads(out)["hits"][0]
        self.assertEqual(hit["origin"], "human")
        self.assertEqual(hit["event_id"], "antigravity:%s:0:0" % self.SID)
        rc, out = self.hist("show", hit["event_id"], "--json")
        self.assertEqual(rc, 0, out)
        shown = json.loads(out)
        self.assertIn("<private/>", shown["text"])
        self.assertNotIn("hidden-aviary-code", out)
        rc, out = self.hist("thread", self.SID, "--all", "--thinking", "--json")
        self.assertEqual(rc, 0, out)
        events = json.loads(out)["records"]
        self.assertIn("thinking", {e["kind"] for e in events})
        self.assertIn("tool_call", {e["kind"] for e in events})
        self.assertIn("metadata", {e["kind"] for e in events})
        meta = self.ev("s.client='antigravity' AND e.native='1' AND e.kind='metadata'")[0]
        self.assertEqual(json.loads(meta["text"]), dict(source="MODEL", status="DONE", model="synthetic-model",
                         input_tokens=101, cache_read_tokens=41, output_tokens=23))
        self.assertEqual(meta["ts"], 1898598896123)
        tools = self.ev("s.client='antigravity' AND e.native='1' AND e.kind='tool_call'")
        self.assertEqual({e["tool"] for e in tools}, {"count_birds", "record_count"})
        rc, out = self.hist("trace", hit["event_id"])
        self.assertEqual(rc, 0, out)
        self.assertIn("hidden-aviary-code", out)  # verbatim archive, never indexed
        rc, out = self.hist("search", "hidden-aviary-code", "--json")
        self.assertEqual(json.loads(out)["hits"], [])
        with self.db() as c:
            self.assertEqual({r[0] for r in c.execute("SELECT DISTINCT client FROM sess")},
                             {"claude-code", "codex", "antigravity"})

    def test_native_truncation_and_unsupported_records(self):
        self.assertEqual(self.ingest()["errors"], 0)
        for step, block in ((3, 0), (8, 0), (8, 1), (8, 3)):
            row = self.ev("s.client='antigravity' AND e.native=? AND e.block=?", (str(step), block))[0]
            self.assertEqual(row["content_state"], "truncated")
        for step, kind in ((6, "media"), (7, "FUTURE_STEP")):
            row = self.ev("s.client='antigravity' AND e.native=? AND e.kind=?", (str(step), kind))[0]
            self.assertEqual(row["content_state"], "unsupported")
        self.assertEqual(self.ev("s.client='antigravity' AND e.native='4' AND e.block=0")[0]["text"],
                         "Synthetic tool error")

    def test_append_pending_tail_separate_archives_and_rebuild(self):
        self.assertEqual(self.ingest()["errors"], 0)
        before = self.ids()
        self.assertEqual(self.ingest()["events"], 0)
        new = dict(step_index=9, type="USER_INPUT", source="USER_EXPLICIT",
                   created_at="2030-03-01T12:35:00Z", content="One more kestrel.")
        raw = json.dumps(new).encode()
        with open(self.path, "ab") as f: f.write(raw)
        self.assertEqual(self.ingest()["pending_tails"], 1)
        self.assertEqual(self.ids(), before)
        with open(self.path, "ab") as f: f.write(b"\n")
        self.assertGreater(self.ingest()["events"], 0)
        other_sid = "88888888-8888-4888-8888-888888888888"
        make.antigravity_session(self.brain, sid=other_sid)
        self.assertEqual(self.ingest()["errors"], 0)
        one = self.ev("s.client='antigravity' AND s.sid=? AND e.native='0' AND e.block=0", (self.SID,))[0]
        two = self.ev("s.client='antigravity' AND s.sid=? AND e.native='0' AND e.block=0", (other_sid,))[0]
        self.assertNotEqual(one["obj"], two["obj"])
        dest = os.path.join(self.tmp, "rebuilt.db")
        shutil.rmtree(self.brain)  # rebuild must use archive alone
        stats = rebuild(self.cfg(), dest)
        self.assertEqual(stats["errors"], 0)
        self.assertEqual(self.ids(), self.ids(dest))
        with self.db() as a, self.db(dest) as b:
            query = ("SELECT s.sid,e.native,e.block,e.role,e.kind,e.origin,e.ts,e.content_state,e.text "
                     "FROM event e JOIN sess s ON s.id=e.sess ORDER BY s.sid,e.native,e.block")
            self.assertEqual(a.execute(query).fetchall(), b.execute(query).fetchall())

    def test_chunk_resume_origin_fallbacks_and_malformed_values(self):
        records = [dict(step_index=i, type="USER_INPUT", source=source, content=text)
                   for i, (source, text) in enumerate((
                       ("USER_EXPLICIT", "ordinary request"),
                       ("USER_EXPLICIT", "<system-reminder>context</system-reminder>"),
                       ("MODEL", "machine request"), ("UNKNOWN", "unattributed request"),
                       (None, "missing source"), ("USER_EXPLICIT", {"unexpected": "object"})))]
        records += [dict(type="PLANNER_RESPONSE", source="MODEL", content="duplicate text", tool_calls=[None]),
                    dict(type="PLANNER_RESPONSE", source="MODEL", content="duplicate text", tool_calls=[None])]
        raw_lines = [json.dumps(r).encode() for r in records] + [b"not json", b"[]"]
        lines = []; off = 0
        for raw in raw_lines:
            lines.append((off, raw)); off += len(raw) + 1
        ctx = _ctx()
        ctx.fallback_sid = self.SID
        whole = list(Antigravity().parse(lines, {}, ctx))
        self.assertEqual(_user_origins(whole), {"ordinary request": "human",
                         "<system-reminder>context</system-reminder>": "unknown", "machine request": "agent",
                         "unattributed request": "unknown", "missing source": "unknown", None: "unknown"})
        for split in range(1, len(lines)):
            state = {}
            first = list(Antigravity().parse(lines[:split], state, ctx))
            second = list(Antigravity().parse(lines[split:], json.loads(json.dumps(state)), ctx))
            self.assertEqual(first + second, whole)
        duplicates = [x[1]["native"] for x in whole if x[0] == "ev" and x[1].get("text") == "duplicate text"]
        self.assertEqual(len(set(duplicates)), 2)
        with open(self.path, "wb") as f: f.write(b"\n".join(raw_lines) + b"\n")
        self.assertEqual(self.ingest()["errors"], 0)


if __name__ == "__main__":
    unittest.main()
