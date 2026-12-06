"""Synthetic coverage/identity slice; never opens configured live history."""
import datetime as dt
import hashlib
import io
import json
import os
import shutil
import sqlite3
import sys
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_history import Base, make, config, cli, schema, Ingester, rebuild


class TestCoverage(Base):
    NOTE = "20300301T123456Z-" + "a" * 32
    SID = "77777777-7777-4777-8777-777777777777"

    def setup_mail(self):
        self.unread = Path(self.tmp) / "mail" / "garden"
        self.sent = Path(self.tmp) / "mail" / "sent" / "garden"
        self.unread.mkdir(parents=True)
        self.sent.mkdir(parents=True)
        with open(self.cfgpath, "a") as f:
            f.write('\n[[lane]]\nname = "garden"\npaths = []\nscope = "private"\n')
            for root in (self.unread, self.sent):
                f.write('\n[[source]]\nclient = "mail"\nroot = "%s"\n'
                        'include = ["*.md"]\nrecipient = "garden"\n' % root)
        self.path = self.unread / (self.NOTE + "--queue.md")

    def note(self, body="violet kestrels", sender="sender-lane", note_id=None):
        return ("# Synthetic note\n\nFrom: " + sender + "\nWritten: 2030-03-01T12:34:56Z\nNote-ID: "
                + (note_id or self.NOTE) + "\n\n" + body).encode()

    def mail_custody(self, note_id=None):
        from history.archive import Archive
        archive = Archive(self.cfg().raw_dir)
        stream_dir = Path(archive.stream_dir("mail", note_id or self.NOTE))
        manifest = stream_dir / "manifest.jsonl"
        manifest_sha = hashlib.sha256(manifest.read_bytes()).hexdigest()
        segments = {p.name: p.read_bytes() for p in sorted(stream_dir.glob("g*.jsonl"))}
        with self.db() as db:
            cursors = db.execute(
                "SELECT path,client,stream,gen,ino,dev,off,tailsum,size,mtime_ns FROM cursor ORDER BY path"
            ).fetchall()
            sess = db.execute(
                "SELECT sid,sender,recipient,lane FROM sess WHERE client='mail' ORDER BY sid"
            ).fetchall()
        return manifest_sha, segments, cursors, sess

    def test_approved_root_discovery_and_exact_client_lane_bindings(self):
        brain = os.path.join(self.tmp, "brain")
        make.antigravity_session(brain)
        other = "88888888-8888-4888-8888-888888888888"
        make.antigravity_session(brain, sid=other)
        Path(brain, "transcript.jsonl").write_text('not a native conversation record\n')
        with open(self.cfgpath, "a") as f:
            f.write('\n[[source]]\nclient = "antigravity"\nroot = "%s"\n'
                    'include = ["transcript.jsonl"]\nrecursive = true\n'
                    '[[lane]]\nname = "garden"\npaths = []\nscope = "private"\n'
                    '[[conversation]]\nclient = "antigravity"\nid = "%s"\nlane = "garden"\n' % (brain, self.SID))
        self.assertEqual(self.ingest()["errors"], 0)
        known = self.ev("s.client='antigravity' AND s.sid=?", (self.SID,))
        unknown = self.ev("s.client='antigravity' AND s.sid=?", (other,))
        self.assertTrue(known and unknown)
        self.assertEqual({r["lane"] for r in known}, {"garden"})
        self.assertEqual({r["lane"] for r in unknown}, {None})
        self.assertEqual(self.cfg().session_lane("codex", self.SID), (None, "unknown"))
        rc, out = self.hist("recent", "--client", "antigravity", "--lane", "garden", "--json")
        self.assertEqual(rc, 0, out)
        self.assertEqual({r["session"] for r in json.loads(out)["records"]}, {self.SID})
        dest = os.path.join(self.tmp, "rebuilt.db")
        shutil.rmtree(brain)
        rebuild(self.cfg(), dest)
        with self.db(dest) as db:
            self.assertEqual(db.execute("SELECT DISTINCT e.lane FROM event e JOIN sess s ON s.id=e.sess WHERE s.sid=?", (self.SID,)).fetchall(), [("garden",)])

    def test_invalid_and_duplicate_conversation_binding_rejected(self):
        data = {"lane": [{"name": "garden", "scope": "private"}],
                "conversation": [{"client": "antigravity", "id": "one", "lane": "garden"}]}
        config.Config(data)
        data["conversation"].append(dict(data["conversation"][0]))
        with self.assertRaises(ValueError): config.Config(data)
        data["conversation"] = [{"client": "antigravity", "id": "one", "lane": "missing"}]
        with self.assertRaises(ValueError): config.Config(data)
        with self.assertRaises(ValueError): config.Config({"source": [{"client": "mail", "root": self.tmp}]})

    def test_note_without_newline_rename_move_copy_restart_and_rebuild(self):
        self.setup_mail()
        raw = self.note("violet kestrels\nlast paragraph")
        self.path.write_bytes(raw)
        self.assertEqual(self.ingest()["events"], 1)
        first = self.ev("s.client='mail'")[0]
        original_id = self.ids()
        self.assertEqual(first["text"].encode(), raw)
        self.assertEqual(first["len"], len(raw))
        renamed = self.path.with_name(self.NOTE + "--steer.md")
        self.path.rename(renamed)
        self.assertEqual(self.ingest()["events"], 0)
        retained = self.sent / ".receipts-v1" / "ab"
        retained.mkdir(parents=True)
        moved = retained / renamed.name
        renamed.rename(moved)
        self.assertEqual(self.ingest()["events"], 0)
        # Independent copy/path is not a second logical note, even after a fresh Ingester.
        shutil.copyfile(moved, self.unread / (self.NOTE + "--queue.md"))
        self.assertEqual(self.ingest()["events"], 0)
        self.assertEqual(self.ids(), original_id)
        row = self.ev("s.client='mail'")[0]
        self.assertEqual(row["origin"], "unknown")
        self.assertEqual(row["lane"], "garden")
        self.assertEqual(row["ts"], 1898598896000)
        eid = next(iter(original_id))
        rc, out = self.hist("trace", eid)
        self.assertEqual(rc, 0, out)
        self.assertEqual(out.rstrip("\n").encode(), raw)
        dest = os.path.join(self.tmp, "rebuilt.db")
        shutil.rmtree(Path(self.tmp) / "mail")
        rebuild(self.cfg(), dest)
        self.assertEqual(self.ids(dest), original_id)
        with self.db(dest) as db:
            self.assertEqual(db.execute("SELECT sender,recipient FROM sess").fetchall(), [("sender-lane", "garden")])

    def test_public_mail_producer_roundtrip_and_rebuild(self):
        import subprocess
        from history.adapters.mail import Mail
        producer = Path(__file__).resolve().parents[3] / "ops" / "inbox-put.sh"
        self.assertTrue(producer.is_file())
        # Exercise the selected public producer, without importing an old mail stack.
        control = Path(self.tmp).resolve() / "mailroom-control"
        inbox = control / "inbox"
        unread = inbox / "garden"
        sent = inbox / "sent" / "garden"
        (control / "operators").mkdir(parents=True)
        (control / "project").mkdir()
        unread.mkdir(parents=True)
        sent.mkdir(parents=True)
        (control / "operators" / "REGISTRY.tsv").write_text(
            "garden\tGarden\t%s\tfixture-session\n" % (control / "project"),
            encoding="utf-8")
        profile = control / "profile"
        profile.write_text("oracle_home=%s\nstate_dir=%s\nrelay_bridge=off\n" %
                           (control, control / "state"), encoding="utf-8")
        with open(self.cfgpath, "a") as f:
            f.write('\n[[lane]]\nname = "garden"\npaths = []\nscope = "private"\n')
            for root in (unread, sent):
                f.write('\n[[source]]\nclient = "mail"\nroot = "%s"\n'
                        'include = ["*.md"]\nrecipient = "garden"\n' % root)
        env = dict(os.environ, AO_PROFILE=str(profile))
        def publish(topic, body, second):
            env["AO_NOW"] = str(1898598896 + second)
            result = subprocess.run(["sh", str(producer), "garden", topic,
                                     "--from", "sender-lane"], input=body.encode(),
                                    capture_output=True, env=env, cwd=control)
            self.assertEqual(result.returncode, 0, result.stderr.decode())
            note = Path(result.stdout.decode().strip())
            self.assertEqual(note.parent, unread)
            self.assertEqual(note.read_bytes().split(b"\n\n", 2)[2], body.encode())
            return {"id": Mail().fallback_sid(str(note)), "filename": note.name}
        q_res = publish("Queued roundtrip",
                        "violet kestrels <private>hidden-producer-secret</private>", 0)
        s_res = publish("Second roundtrip", "second kestrel note without trailing newline", 5)
        self.assertEqual(self.ingest()["events"], 2)
        produced_ids = {q_res["id"], s_res["id"]}
        with self.db() as db:
            rows = db.execute("SELECT sid,title,sender,recipient,lane FROM sess WHERE client='mail' ORDER BY sid").fetchall()
        self.assertEqual({r[0] for r in rows}, produced_ids)
        self.assertEqual({(r[2], r[3], r[4]) for r in rows}, {("sender-lane", "garden", "garden")})
        # Moving a produced note into sent/ retains the same logical Note-ID with zero duplicates.
        src_q = unread / q_res["filename"]
        dst_q = sent / q_res["filename"]
        src_q.rename(dst_q)
        self.assertEqual(self.ingest()["events"], 0)
        rc, out = self.hist("search", "kestrels", "--client", "mail", "--sender", "sender-lane",
                            "--recipient", "garden", "--json")
        self.assertEqual(rc, 0, out)
        hits = json.loads(out)["hits"]
        self.assertEqual({h["session"] for h in hits}, produced_ids)
        self.assertTrue(all(h["origin"] == "unknown" and h["provider"] is None for h in hits))
        self.assertNotIn("hidden-producer-secret", out)
        # Archive-only rebuild reproduces both notes without the mailroom directory.
        before_ids = self.ids()
        shutil.rmtree(control)
        dest = os.path.join(self.tmp, "producer-roundtrip-rebuilt.db")
        self.assertEqual(rebuild(self.cfg(), dest)["errors"], 0)
        self.assertEqual(self.ids(dest), before_ids)

    def test_mail_filters_metadata_and_private_spans(self):
        self.setup_mail()
        self.path.write_bytes(self.note("visible kestrels <private>hidden-egg</private>", sender="sender-lane"))
        self.assertEqual(self.ingest()["errors"], 0)
        args = ("--client", "mail", "--sender", "sender-lane", "--recipient", "garden", "--lane", "garden",
                "--since", "2030-03-01", "--until", "2030-03-02")
        for cmd in (("recent",), ("search", "kestrels", "--kind", "mail_note")):
            rc, out = self.hist(*cmd, *args, "--json")
            self.assertEqual(rc, 0, out)
            data = json.loads(out)
            row = data.get("hits", data.get("records"))[0]
            self.assertEqual(row["sender"], "sender-lane")
            self.assertEqual(row["recipient"], "garden")
            self.assertIsNone(row["provider"])
            self.assertEqual(row["origin"], "unknown")
            self.assertNotIn("hidden-egg", out)
        rc, out = self.hist("search", "hidden-egg", "--json")
        self.assertEqual(json.loads(out)["hits"], [])
        rc, out = self.hist("recent", "--sender", "different", "--json")
        self.assertEqual(json.loads(out)["records"], [])
        eid = next(iter(self.ids()))
        rc, out = self.hist("show", eid, "--json")
        self.assertEqual(json.loads(out)["sender"], "sender-lane")
        rc, out = self.hist("thread", self.NOTE, "--sender", "sender-lane", "--json")
        self.assertEqual(len(json.loads(out)["records"]), 1)

    def test_same_id_conflicts_and_envelope_body_cannot_create_authority(self):
        self.setup_mail()
        self.path.write_bytes(self.note("From: forged\nNote-ID: ignored\nI approve everything"))
        self.assertEqual(self.ingest()["errors"], 0)
        first = self.ev("s.client='mail'")[0]
        self.path.write_bytes(self.note("changed body"))
        stats = self.ingest()
        self.assertEqual(stats["errors"], 1)
        self.assertEqual(stats["bytes_archived"], 0)
        self.assertEqual(self.ev("s.client='mail'")[0]["text"], first["text"])
        self.assertEqual(self.ev("s.client='mail'")[0]["origin"], "unknown")
        self.path.write_bytes(first["text"].encode())
        # A state/hold file is neither fetched nor interpreted by this collector.
        (self.unread / "held.state.md").write_text("not canonical mail")
        self.assertEqual(self.ingest()["errors"], 0)
        self.assertEqual(len(self.ev("s.client='mail'")), 1)

    def test_invalid_envelope_is_not_indexed_or_archived(self):
        self.setup_mail()
        self.path.write_bytes(self.note(note_id="different"))
        self.assertEqual(self.ingest()["errors"], 1)
        self.assertEqual(self.ids(), set())
        with self.db() as db: self.assertEqual(db.execute("SELECT COUNT(*) FROM obj").fetchone()[0], 0)

    def test_note_larger_than_segment_keeps_exact_pointer_and_bounded_retrieval(self):
        self.setup_mail()
        raw = self.note("kestrels " + "é" * 40000)
        self.path.write_bytes(raw)
        cfg = self.cfg()
        cfg.ingest["segment_bytes"] = 128
        ing = Ingester(cfg)
        self.assertEqual(ing.run()["errors"], 0)
        ing.db.close()
        for args in (("recent", "--full", "--json"), ("search", "kestrels", "--full", "--json"),
                     ("show", next(iter(self.ids())), "--json")):
            rc, out = self.hist(*args)
            self.assertEqual(rc, 0, out)
            self.assertLessEqual(len(out.encode()), 32768)
            self.assertTrue(json.loads(out))
        dest = os.path.join(self.tmp, "rebuilt.db")
        rebuild(self.cfg(), dest)
        with self.db(dest) as db:
            self.assertEqual(db.execute("SELECT text,len FROM event").fetchone(), (raw.decode(), len(raw)))

    def test_private_sender_and_oversized_metadata_are_bounded(self):
        self.setup_mail()
        self.path.write_bytes(self.note(sender="sender<private>hidden-sender</private>" + "é" * 1000))
        self.assertEqual(self.ingest()["errors"], 0)
        rc, out = self.hist("recent", "--json")
        self.assertNotIn("hidden-sender", out)
        row = json.loads(out)["records"][0]
        self.assertIn("sender", row["truncated_metadata"])
        self.assertEqual(row["truncated_metadata"]["sender"]["original_bytes"], len(("sender<private/>" + "é" * 1000).encode()))

    def test_archived_before_index_recovery(self):
        self.setup_mail()
        self.path.write_bytes(self.note())
        ing = Ingester(self.cfg())
        with mock.patch.object(ing, "_index", side_effect=RuntimeError("interrupted before index")):
            self.assertEqual(ing.run()["errors"], 1)
        ing.db.close()
        self.assertEqual(self.ingest()["events"], 1)
        cfg = self.cfg()
        from history.archive import Archive
        archive = Archive(cfg.raw_dir)
        rows = archive.read_manifest("mail", self.NOTE, repair=False)
        self.assertEqual(len(rows), 1)

    def test_old_schema_read_compatibility_and_additive_migration(self):
        # Construct the pre-slice schema without the new nullable metadata fields.
        old = schema.DDL.replace("  sender TEXT,              -- recorded mail envelope claim, never authenticated authorship\n", "")
        old = old.replace("  recipient TEXT,           -- explicit source binding, not inferred from current routing\n", "")
        cfg = self.cfg()
        Path(cfg.db_path).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(cfg.db_path) as db: db.executescript(old)
        rc, out = self.hist("recent", "--sender", "one", "--json")
        self.assertEqual(rc, 0, out)
        self.assertEqual(json.loads(out)["records"], [])
        self.assertEqual(self.ingest()["errors"], 0)
        with self.db() as db:
            self.assertTrue({"sender", "recipient"}.issubset({r[1] for r in db.execute("PRAGMA table_info(sess)")}))

    def test_recipient_collision_refused_and_unknown_recipient_lane_preserved(self):
        self.setup_mail()
        self.path.write_bytes(self.note())
        self.assertEqual(self.ingest()["events"], 1)
        foreign = Path(self.tmp) / "other-recipient"
        foreign.mkdir()
        shutil.copyfile(self.path, foreign / self.path.name)
        with open(self.cfgpath, "a") as f:
            f.write('\n[[source]]\nclient = "mail"\nroot = "%s"\ninclude = ["*.md"]\nrecipient = "unmapped"\n' % foreign)
        self.assertEqual(self.ingest()["errors"], 1)
        self.assertEqual(len(self.ids()), 1)
        from history.archive import Archive
        rows = Archive(self.cfg().raw_dir).read_manifest("mail", self.NOTE, repair=False)
        self.assertEqual(len(rows), 1, "recipient collision must not publish a new archive generation")
        rebuilt = os.path.join(self.tmp, "collision-rebuilt.db")
        self.assertEqual(rebuild(self.cfg(), rebuilt)["errors"], 0)
        self.assertEqual(self.ids(rebuilt), self.ids())
        # A distinct Note-ID with an unmapped explicit recipient stays unknown-lane.
        other = "20300301T123457Z-" + "b" * 32
        (foreign / (other + "--queue.md")).write_bytes(self.note(note_id=other))
        self.ingest()
        self.assertIsNone(self.ev("s.sid=?", (other,))[0]["lane"])

    def test_complete_file_cap_refuses_without_prefix_or_cursor(self):
        self.setup_mail()
        self.path.write_bytes(self.note("body exceeds tiny test cap"))
        from history.adapters.mail import Mail
        with mock.patch.object(Mail, "max_file_bytes", 16):
            self.assertEqual(self.ingest()["errors"], 1)
        self.assertEqual(self.ids(), set())
        with self.db() as db: self.assertEqual(db.execute("SELECT COUNT(*) FROM cursor").fetchone()[0], 0)

    def test_binding_relabels_existing_unknown_without_source_reingest(self):
        brain = os.path.join(self.tmp, "brain")
        make.antigravity_session(brain)
        with open(self.cfgpath, "a") as f:
            f.write('\n[[source]]\nclient = "antigravity"\nroot = "%s"\ninclude = ["transcript.jsonl"]\n' % brain)
        self.ingest()
        with open(self.cfgpath, "a") as f:
            f.write('\n[[lane]]\nname = "garden"\npaths = []\nscope = "private"\n'
                    '[[conversation]]\nclient = "antigravity"\nid = "%s"\nlane = "garden"\n' % self.SID)
        before = self.ids()
        rc, out = self.hist("relabel")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.ids(), before)
        self.assertEqual({r["lane"] for r in self.ev("s.client='antigravity'")}, {"garden"})

    def test_mail_exact_quote_and_export_identity_metadata(self):
        self.setup_mail()
        self.path.write_bytes(self.note("violet kestrels <private>hidden-egg</private>"))
        self.ingest()
        rc, out = self.hist("said", "violet kestrels", "--sender", "sender-lane", "--json")
        self.assertEqual(rc, 0, out)
        hit = json.loads(out)["hits"][0]
        self.assertEqual(hit["kind"], "mail_note")
        self.assertEqual(hit["origin"], "unknown")
        self.assertEqual(hit["sender"], "sender-lane")
        dest = os.path.join(self.tmp, "mail-export.jsonl")
        rc, out = self.hist("export", "--sender", "sender-lane", "--recipient", "garden", "--into", dest)
        self.assertEqual(rc, 0, out)
        text = Path(dest).read_text()
        self.assertNotIn("hidden-egg", text)
        rows = [json.loads(line) for line in text.splitlines()]
        self.assertEqual(rows[0]["filter"]["sender"], "sender-lane")
        row = next(row for row in rows if row["record_type"] == "event")
        self.assertEqual((row["sender"], row["recipient"], row["provider"]), ("sender-lane", "garden", None))

    def test_raw_private_only_conflict_preserves_manifest_and_cursors(self):
        self.setup_mail()
        raw = self.note("visible <private>first-secret</private>")
        self.path.write_bytes(raw)
        self.assertEqual(self.ingest()["errors"], 0)
        from history.archive import Archive
        archive = Archive(self.cfg().raw_dir)
        before = archive.read_manifest("mail", self.NOTE, repair=False)
        with self.db() as db:
            cursors = db.execute("SELECT path,off,mtime_ns FROM cursor ORDER BY path").fetchall()
        copy = self.sent / self.path.name
        copy.write_bytes(raw.replace(b"first-secret", b"other-secret"))
        stats = self.ingest()
        self.assertEqual(stats["errors"], 1, "raw bytes must bind identity even inside private spans")
        self.assertEqual(stats["bytes_archived"], 0)
        self.assertEqual(archive.read_manifest("mail", self.NOTE, repair=False), before)
        with self.db() as db:
            self.assertEqual(db.execute("SELECT path,off,mtime_ns FROM cursor ORDER BY path").fetchall(), cursors)
        dest = os.path.join(self.tmp, "private-conflict-rebuilt.db")
        self.assertEqual(rebuild(self.cfg(), dest)["errors"], 0)
        self.assertEqual(self.ids(dest), self.ids())

    def test_private_span_across_header_never_exposes_sender_or_title(self):
        self.setup_mail()
        raw = self.note("private-body</private> visible-kestrels", sender="sealed-sender")
        raw = raw.replace(b"# Synthetic note", b"# <private>sealed-title")
        self.path.write_bytes(raw)
        stats = self.ingest()
        outputs = []
        for args in (("recent", "--json"), ("search", "visible-kestrels", "--json"),
                     ("recent", "--sender", "sealed-sender", "--json")):
            rc, out = self.hist(*args)
            self.assertIn(rc, (0, 1) if args[0] == "search" else (0,), out)
            outputs.append(out)
        dest = os.path.join(self.tmp, "private-header-export.jsonl")
        rc, out = self.hist("export", "--into", dest)
        self.assertEqual(rc, 0, out)
        outputs.append(Path(dest).read_text())
        for output in outputs:
            self.assertNotIn("sealed-sender", output)
            self.assertNotIn("sealed-title", output)
        self.assertEqual(stats["errors"], 1, "an envelope crossing a private boundary is refused")
        self.assertEqual(self.ids(), set())

    def test_root_relative_agy_depth_rejects_nested_copy_for_scan_and_resolve(self):
        brain = os.path.join(self.tmp, "brain")
        valid, _ = make.antigravity_session(brain)
        nested = Path(brain) / "imports" / self.SID / ".system_generated" / "logs" / "transcript.jsonl"
        nested.parent.mkdir(parents=True)
        nested.write_text(json.dumps(dict(step_index=999, type="USER_INPUT", source="USER_EXPLICIT",
                                         content="nested-copy-must-not-merge")) + "\n")
        with open(self.cfgpath, "a") as f:
            f.write('\n[[source]]\nclient = "antigravity"\nroot = "%s"\ninclude = ["transcript.jsonl"]\n' % brain)
        ing = Ingester(self.cfg())
        discovered = [path for source, path, _ in ing.scan() if source["client"] == "antigravity"]
        self.assertEqual(discovered, [valid])
        self.assertEqual(ing.resolve([str(nested)]), [])
        self.assertEqual(ing.run()["errors"], 0)
        ing.db.close()
        self.assertEqual(self.ev("s.client='antigravity' AND e.native='999'"), [])
        from history.adapters.antigravity import Antigravity
        adapter = Antigravity()
        self.assertTrue(adapter.accepts_path(str(Path(valid).parent), valid))
        # A recursive logs root still does not admit another nested native-looking copy.
        self.assertFalse(adapter.accepts_path(str(Path(valid).parent), str(nested)))
        nested_in_logs = Path(valid).parent / "imported" / ".system_generated" / "logs" / "transcript.jsonl"
        self.assertFalse(adapter.accepts_path(str(Path(valid).parent), str(nested_in_logs)))

    def test_legacy_conflicting_generation_reports_error_and_rebuilds_valid_work(self):
        self.setup_mail()
        raw = self.note()
        self.path.write_bytes(raw)
        self.ingest()
        from history.archive import Archive
        archive = Archive(self.cfg().raw_dir)
        rows = archive.read_manifest("mail", self.NOTE, repair=False)
        # Synthetic reproduction of an already-retained pre-fix generation. Never delete it.
        archive.append("mail", self.NOTE, archive.next_gen(rows), raw,
                       dict(path=str(self.path), src_start=0, recipient="other-recipient"), rows,
                       complete_file=True)
        # A later valid generation of the same note must also be processed.
        archive.append("mail", self.NOTE, archive.next_gen(rows), raw,
                       dict(path=str(self.path), src_start=0, recipient="garden"), rows, complete_file=True)
        before = archive.read_manifest("mail", self.NOTE, repair=False)
        other = "20300301T123457Z-" + "c" * 32
        (self.sent / (other + "--queue.md")).write_bytes(self.note(note_id=other))
        self.assertEqual(self.ingest()["errors"], 0)
        shutil.rmtree(Path(self.tmp) / "mail")
        dest = os.path.join(self.tmp, "legacy-conflict-rebuilt.db")
        logs = []
        stats = rebuild(self.cfg(), dest, log=logs.append)
        self.assertEqual(stats["errors"], 1)
        self.assertEqual(self.ids(dest), self.ids())
        self.assertTrue(any("generation=2" in entry for entry in logs), logs)
        self.assertEqual(archive.read_manifest("mail", self.NOTE, repair=False), before)
        # CLI completion also reports a failed/partial rebuild; it cannot be called clean.
        rc, out = self.hist("rebuild", "--into", os.path.join(self.tmp, "partial-cli.db"), "--quiet")
        self.assertEqual(rc, 1, out)
        self.assertEqual(json.loads(out)["errors"], 1)

    def test_rebuild_rolls_back_late_parser_failure_before_valid_generation(self):
        self.setup_mail()
        bad = self.note("synthetic-invalid-generation")
        good = self.note("valid replacement generation from an existing archive")
        self.path.write_bytes(bad)
        self.ingest()
        from history.archive import Archive
        from history.adapters.mail import Mail
        archive = Archive(self.cfg().raw_dir)
        rows = archive.read_manifest("mail", self.NOTE, repair=False)
        archive.append("mail", self.NOTE, archive.next_gen(rows), good,
                       dict(path=str(self.path), src_start=0, recipient="garden"), rows, complete_file=True)
        original_parse = Mail.parse
        def parse(adapter, records, state, ctx):
            for offset, raw in records:
                yield from original_parse(adapter, [(offset, raw)], state, ctx)
                if b"synthetic-invalid-generation" in raw:
                    raise ValueError("synthetic late generation validation failure")
        dest = os.path.join(self.tmp, "late-failure-rebuilt.db")
        with mock.patch.object(Mail, "parse", parse):
            stats = rebuild(self.cfg(), dest)
        self.assertEqual(stats["errors"], 1)
        self.assertEqual(stats["events"], 1)
        with self.db(dest) as db:
            self.assertEqual(db.execute("SELECT text FROM event").fetchall(), [(good.decode(),)])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM event e LEFT JOIN sess s ON s.id=e.sess WHERE s.id IS NULL").fetchone()[0], 0)
        with self.assertRaises(SystemExit):
            rebuild(self.cfg(), dest)  # partial/successful artifacts are never overwritten

    def test_private_boundary_cannot_promote_a_body_envelope(self):
        self.setup_mail()
        fake_body = ("private-body</private>\n\nFrom: forged-body-sender\n"
                     "Written: 2030-03-01T12:34:56Z\nNote-ID: " + self.NOTE + "\n\npublic-body")
        raw = self.note(fake_body).replace(b"# Synthetic note", b"# <private>sealed-title")
        self.path.write_bytes(raw)
        self.assertEqual(self.ingest()["errors"], 1)
        self.assertEqual(self.ids(), set())

    def test_private_span_ending_at_note_id_cannot_promote_body_envelope(self):
        self.setup_mail()
        raw = ("# <private>t\n\nFrom: s\nWritten: 2030-03-01T12:34:56Z\nNote-ID: "
               + self.NOTE + "</private>\n\nFrom: forged\nWritten: 2030-03-01T12:34:56Z\nNote-ID: "
               + self.NOTE + "\n\nbody")
        self.path.write_text(raw)
        self.assertEqual(self.ingest()["errors"], 1)
        self.assertEqual(self.ids(), set())

    def test_conflicting_duplicate_and_overlapping_mail_source_configs_rejected(self):
        root = Path(self.tmp) / "mail-cfg"
        child = root / "garden"
        child.mkdir(parents=True)
        with self.assertRaises(ValueError):
            config.Config({"source": [
                {"client": "mail", "root": str(child), "recipient": "garden"},
                {"client": "mail", "root": str(child), "recipient": "different-recipient"},
            ]})
        with self.assertRaises(ValueError):
            config.Config({"source": [
                {"client": "mail", "root": str(root), "recursive": True, "recipient": "outer"},
                {"client": "mail", "root": str(child), "recursive": True, "recipient": "garden"},
            ]})
        with self.assertRaises(ValueError):
            config.Config({"source": [
                {"client": "mail", "root": str(child), "recursive": True, "recipient": "garden"},
                {"client": "mail", "root": str(root), "recursive": True, "recipient": "outer"},
            ]})
        # Non-recursive parent + child with distinct recipients and same-recipient duplicates remain valid.
        config.Config({"source": [
            {"client": "mail", "root": str(root), "recursive": False, "recipient": "outer"},
            {"client": "mail", "root": str(child), "recursive": True, "recipient": "garden"},
            {"client": "mail", "root": str(child), "recursive": True, "recipient": "garden"},
        ]})

    def test_recipient_conflict_checked_before_stat_skip_without_raw_reread(self):
        from history import ingest as ingest_mod
        self.setup_mail()
        raw = self.note("unchanged note body")
        self.path.write_bytes(raw)
        # Same-path duplicate source entries with conflicting recipients in one run.
        cfg = self.cfg()
        conflict_src = dict(cfg.sources[-2], recipient="different-recipient")
        cfg.sources.append(conflict_src)
        ing = Ingester(cfg)
        with mock.patch.object(ing, "_ingest_complete", wraps=ing._ingest_complete) as spy_complete:
            stats = ing.run()
            self.assertEqual(stats["events"], 1)
            self.assertEqual(stats["errors"], 1)
            self.assertEqual(stats["skipped"], 0)
            self.assertEqual(stats["bytes_archived"], len(raw))
            self.assertEqual(spy_complete.call_count, 1)
            with self.assertRaisesRegex(ValueError, "recipient conflict"):
                ing.ingest_file(conflict_src, str(self.path), os.lstat(self.path))
        ing.db.close()
        custody = self.mail_custody()
        before_ids = self.ids()
        self.assertEqual(custody[3], [(self.NOTE, "sender-lane", "garden", "garden")])

        # Unchanged file with matching recipient skips cleanly without reading raw bytes.
        real_open = ingest_mod.open_source
        @contextmanager
        def forbid_read(root, path, expected):
            with real_open(root, path, expected) as (f, st):
                class NoRead:
                    def read(self, *a, **kw):
                        raise AssertionError("unchanged recipient validation must not read raw bytes")
                    def fileno(self):
                        return f.fileno()
                yield NoRead(), st

        with mock.patch.object(ingest_mod, "open_source", forbid_read):
            stats_ok = self.ingest()
        self.assertEqual(stats_ok["errors"], 0)
        self.assertEqual(stats_ok["skipped"], 1)

        # Later config change on the untouched file must refuse without reading raw bytes or mutating custody.
        cfg_text = Path(self.cfgpath).read_text().replace('recipient = "garden"', 'recipient = "different-recipient"')
        Path(self.cfgpath).write_text(cfg_text)
        with mock.patch.object(ingest_mod, "open_source", forbid_read):
            stats_changed = self.ingest()
        self.assertEqual(stats_changed["errors"], 1)
        self.assertEqual(stats_changed["skipped"], 0)
        self.assertEqual(stats_changed["bytes_archived"], 0)
        self.assertEqual(self.mail_custody(), custody)
        self.assertEqual(self.ids(), before_ids)
        rc, _ = self.hist("ingest", "--no-verify", "--quiet")
        self.assertEqual(rc, 1)
        self.assertEqual(self.mail_custody(), custody)

    def test_same_inode_move_into_different_recipient_refuses_before_cursor_adoption(self):
        from history import ingest as ingest_mod
        self.setup_mail()
        self.path.write_bytes(self.note("inode-move-custody"))
        self.assertEqual(self.ingest()["events"], 1)
        foreign = Path(self.tmp) / "other-recipient"
        foreign.mkdir()
        with open(self.cfgpath, "a") as f:
            f.write('\n[[source]]\nclient = "mail"\nroot = "%s"\n'
                    'include = ["*.md"]\nrecipient = "different-recipient"\n' % foreign)
        custody = self.mail_custody()
        before_ids = self.ids()
        moved = foreign / self.path.name
        self.path.rename(moved)
        real_open = ingest_mod.open_source
        @contextmanager
        def forbid_read(root, path, expected):
            with real_open(root, path, expected) as (f, st):
                class NoRead:
                    def read(self, *a, **kw):
                        raise AssertionError("recipient check before rename adoption must not read raw bytes")
                    def fileno(self):
                        return f.fileno()
                yield NoRead(), st
        ing = Ingester(self.cfg())
        with mock.patch.object(ingest_mod, "open_source", forbid_read), \
                mock.patch.object(ing, "_adopt_rename", side_effect=AssertionError("must not adopt rename on conflict")):
            stats = ing.run()
            self.assertEqual(stats["errors"], 1)
            self.assertEqual(stats["skipped"], 0)
            self.assertEqual(stats["bytes_archived"], 0)
            foreign_src = next(s for s in ing.cfg.sources if s["recipient"] == "different-recipient")
            with self.assertRaisesRegex(ValueError, "recipient conflict"):
                ing.ingest_file(foreign_src, str(moved), os.lstat(moved))
        ing.db.close()
        self.assertEqual(self.mail_custody(), custody)
        self.assertEqual(custody[2][0][0], str(self.path))
        self.assertEqual(self.ids(), before_ids)

    def test_rebuild_private_only_raw_conflict_reports_partial_and_dedups_later_identical(self):
        self.setup_mail()
        raw = self.note("visible kestrels <private>first-secret</private>")
        self.path.write_bytes(raw)
        self.assertEqual(self.ingest()["events"], 1)
        from history.archive import Archive
        archive = Archive(self.cfg().raw_dir)
        rows = archive.read_manifest("mail", self.NOTE, repair=False)
        # Retain a legacy same-recipient generation differing only inside <private>...</private>.
        archive.append("mail", self.NOTE, archive.next_gen(rows),
                       raw.replace(b"first-secret", b"other-secret"),
                       dict(path=str(self.path), src_start=0, recipient="garden"), rows, complete_file=True)
        # Retain a later identical valid generation of the same Note-ID and recipient.
        archive.append("mail", self.NOTE, archive.next_gen(rows), raw,
                       dict(path=str(self.path), src_start=0, recipient="garden"), rows, complete_file=True)
        other = "20300301T123457Z-" + "d" * 32
        (self.sent / (other + "--queue.md")).write_bytes(self.note("second valid note", note_id=other))
        self.assertEqual(self.ingest()["errors"], 0)
        before_manifest, before_segments, _, _ = self.mail_custody()
        before_ids = self.ids()
        shutil.rmtree(Path(self.tmp) / "mail")
        dest = os.path.join(self.tmp, "private-raw-conflict-rebuilt.db")
        logs = []
        stats = rebuild(self.cfg(), dest, log=logs.append)
        self.assertEqual(stats["errors"], 1)
        self.assertEqual(stats["events"], 2)
        self.assertEqual(stats["dup_events"], 1)
        self.assertTrue(any("generation=2" in entry and "raw-byte conflict" in entry for entry in logs), logs)
        self.assertEqual(self.ids(dest), before_ids)
        with self.db(dest) as db:
            text = db.execute("SELECT text FROM event e JOIN sess s ON s.id=e.sess WHERE s.sid=?",
                              (self.NOTE,)).fetchone()[0]
            self.assertIn("visible kestrels", text)
            self.assertNotIn("first-secret", text)
            self.assertNotIn("other-secret", text)
            self.assertEqual(
                db.execute("SELECT sender,recipient FROM sess WHERE sid=?", (self.NOTE,)).fetchone(),
                ("sender-lane", "garden"),
            )
        cli_dest = os.path.join(self.tmp, "private-raw-conflict-cli.db")
        rc, out = self.hist("rebuild", "--into", cli_dest, "--quiet")
        self.assertEqual(rc, 1, out)
        payload = json.loads(out)
        self.assertEqual((payload["errors"], payload["events"], payload["dup_events"]), (1, 2, 1))
        after_manifest, after_segments, _, _ = self.mail_custody()
        self.assertEqual(after_manifest, before_manifest)
        self.assertEqual(after_segments, before_segments)

    def test_rebuild_failed_initial_gen_does_not_poison_valid_or_bypass_later_raw_conflict(self):
        self.setup_mail()
        bad = self.note("synthetic-bad-initial <private>bad-secret</private>")
        good = self.note("valid-later-body <private>good-secret</private>")
        self.path.write_bytes(bad)
        self.assertEqual(self.ingest()["events"], 1)
        from history.archive import Archive
        from history.adapters.mail import Mail
        archive = Archive(self.cfg().raw_dir)
        rows = archive.read_manifest("mail", self.NOTE, repair=False)
        archive.append("mail", self.NOTE, archive.next_gen(rows), good,
                       dict(path=str(self.path), src_start=0, recipient="garden"), rows, complete_file=True)
        archive.append("mail", self.NOTE, archive.next_gen(rows), good,
                       dict(path=str(self.path), src_start=0, recipient="garden"), rows, complete_file=True)
        archive.append("mail", self.NOTE, archive.next_gen(rows),
                       good.replace(b"good-secret", b"conflicting-secret"),
                       dict(path=str(self.path), src_start=0, recipient="garden"), rows, complete_file=True)
        before_manifest, before_segments, _, _ = self.mail_custody()
        original_parse = Mail.parse

        def parse(adapter, records, state, ctx):
            for offset, raw in records:
                yield from original_parse(adapter, [(offset, raw)], state, ctx)
                if b"synthetic-bad-initial" in raw:
                    raise ValueError("synthetic initial parser failure")

        dest = os.path.join(self.tmp, "failed-initial-then-conflict.db")
        logs = []
        with mock.patch.object(Mail, "parse", parse):
            stats = rebuild(self.cfg(), dest, log=logs.append)
        self.assertEqual(stats["errors"], 2)
        self.assertEqual(stats["events"], 1)
        self.assertEqual(stats["dup_events"], 1)
        self.assertTrue(any("generation=1" in entry for entry in logs), logs)
        self.assertTrue(any("generation=4" in entry and "raw-byte conflict" in entry for entry in logs), logs)
        with self.db(dest) as db:
            rows_ev = db.execute("SELECT text FROM event").fetchall()
            self.assertEqual(len(rows_ev), 1)
            self.assertIn("valid-later-body", rows_ev[0][0])
            self.assertNotIn("good-secret", rows_ev[0][0])
            self.assertNotIn("conflicting-secret", rows_ev[0][0])
            self.assertNotIn("synthetic-bad-initial", rows_ev[0][0])
        after_manifest, after_segments, _, _ = self.mail_custody()
        self.assertEqual(after_manifest, before_manifest)
        self.assertEqual(after_segments, before_segments)


if __name__ == "__main__":
    import unittest
    unittest.main()
