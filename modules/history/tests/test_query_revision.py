"""Synthetic revision/snapshot proof. No live config, corpus or ingestion is used."""
import io
import json
import os
import shutil
import sqlite3
import sys
import types
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_history import Base, make, cli, retrieve, schema, Ingester, rebuild


class TestQueryRevision(Base):
    SID = "99999999-9999-4999-8999-999999999999"

    def setUp(self):
        super().setUp()
        self.source = os.path.join(self.claude, "-home-demo-alpha", self.SID + ".jsonl")
        make._w(self.source, [self.record(i) for i in range(1, 5)])
        self.assertEqual(self.ingest()["errors"], 0)

    def record(self, i, text="revisionbeacon alpha beta gamma"):
        return dict(type="user", uuid=make._u(600000 + i), sessionId=self.SID,
                    cwd="/workspace/demo/alpha", timestamp="2030-01-05T10:00:%02dZ" % i,
                    origin={"kind": "human"}, message=dict(role="user", content=text))

    def token(self, path=None):
        with self.db(path) as db:
            return schema.query_revision(db)

    def first_page(self):
        rc, out = self.hist("search", "revisionbeacon", "--limit", "2", "--json")
        self.assertEqual(rc, 0, out)
        result = json.loads(out)
        self.assertTrue(result["next_cursor"])
        return result

    def stale(self, cursor, db=None):
        args = ("search", "revisionbeacon", "--limit", "2", "--cursor", cursor, "--json")
        if db:
            with mock.patch.object(cli.config_mod, "load", return_value=self.cfg(db)):
                rc, out = self.hist(*args)
        else:
            rc, out = self.hist(*args)
        self.assertEqual(rc, 2, out)
        self.assertEqual(json.loads(out)["code"], "stale_cursor")
        self.assertLessEqual(len(out.encode()), 32768)

    def remove_tracking(self):
        with self.db() as db:
            for name in schema.QUERY_REVISION_TRIGGERS:
                db.execute("DROP TRIGGER " + name)
            db.execute("DELETE FROM meta WHERE k IN (?,?)", (schema.QUERY_UUID_KEY, schema.QUERY_REVISION_KEY))

    def test_migrated_search_has_constant_token_no_hash_scan_and_releases_snapshot(self):
        h = cli.Hist(self.cfg(), out=io.StringIO())
        statements = []
        h.db.set_trace_callback(statements.append)
        try:
            with mock.patch.object(retrieve, "fts_corpus_fingerprint", side_effect=AssertionError("unexpected corpus hash")):
                self.assertEqual(h.search(cli.build_parser().parse_args(
                    ["search", "revisionbeacon", "--limit", "2", "--json"])), 0)
            self.assertFalse(h.db.in_transaction)
            result = json.loads(h.out.getvalue())
            token = retrieve.decode_cursor(result["next_cursor"])["fp"]
            self.assertTrue(token.startswith("r1:"))
            self.assertLessEqual(len(token), 55)
            # FTS MATCH may read individual shadow pages internally. It must not
            # perform the old fingerprint's ordered full-table enumeration.
            for sql in statements:
                for table in ("fts_data", "fts_docsize", "fts_config"):
                    self.assertNotIn("FROM %s ORDER BY" % table, sql)
                self.assertNotIn("SELECT (SELECT COUNT(*) FROM event)", sql)
            self.assertIn("BEGIN", statements)
            self.assertIn("ROLLBACK", statements)
        finally:
            h.db.close()

    def test_writer_commit_between_token_and_ranking_stays_in_one_snapshot(self):
        expected = self.first_page()
        before = self.token()
        original = cli.ranked_corpus_token
        calls = []
        def token_then_commit(db):
            value = original(db)  # establishes the reader snapshot
            self.assertTrue(db.in_transaction)
            make._w(self.source, [self.record(5, "revisionbeacon")], mode="a")
            stats = self.ingest()  # separate WAL writer commits before ranking
            self.assertEqual(stats["errors"], 0)
            self.assertEqual(stats["events"], 1)
            calls.append(value)
            return value
        with mock.patch.object(cli, "ranked_corpus_token", side_effect=token_then_commit):
            page = self.first_page()
        self.assertEqual(calls, [before])
        self.assertEqual([hit["event_id"] for hit in page["hits"]],
                         [hit["event_id"] for hit in expected["hits"]])
        self.assertNotEqual(self.token(), before)
        self.assertEqual(retrieve.decode_cursor(page["next_cursor"])["fp"], before)
        self.stale(page["next_cursor"])

    def test_rollback_and_noop_writes_do_not_advance_revision(self):
        before = self.token()
        with self.db() as db:
            db.execute("UPDATE event SET lane=lane")
            self.assertEqual(schema.query_revision(db), before)
            db.execute("UPDATE event SET lane='changed-synthetic-lane' WHERE id=(SELECT MIN(id) FROM event)")
            self.assertNotEqual(schema.query_revision(db), before)
            db.rollback()
        self.assertEqual(self.token(), before)
        self.assertEqual(self.ingest()["events"], 0)
        self.assertEqual(self.token(), before)
        shutil.copyfile(self.source, os.path.join(os.path.dirname(self.source), "copy.jsonl"))
        self.assertEqual(self.ingest()["events"], 0)
        self.assertEqual(self.token(), before)
        rc, out = self.hist("relabel")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.token(), before)
        Ingester(self.cfg()).db.close()  # repeated normal initialization preserves lineage
        self.assertEqual(self.token(), before)

    def test_failed_ingest_generation_rolls_back_revision(self):
        before = self.token()
        make._w(self.source, [self.record(5)], mode="a")
        def fail(name):
            if name == "before_commit":
                raise ValueError("synthetic interrupted generation")
        with mock.patch("history.ingest.fault", side_effect=fail):
            self.assertEqual(self.ingest()["errors"], 1)
        self.assertEqual(self.token(), before)
        self.assertEqual(self.ingest()["events"], 1)
        self.assertNotEqual(self.token(), before)

    def test_alias_and_actual_relabel_invalidate_cursors(self):
        old = self.first_page()["next_cursor"]
        before = self.token()
        with self.db() as db:
            db.execute("UPDATE event SET alias_of=(SELECT MIN(id) FROM event) WHERE id=(SELECT MAX(id) FROM event)")
        self.assertNotEqual(self.token(), before)
        self.stale(old)
        old = self.first_page()["next_cursor"]
        before = self.token()
        cfg = self.cfg()
        cfg._conversations[("claude-code", self.SID)] = cfg.lane_names()[1]
        with mock.patch.object(cli.config_mod, "load", return_value=cfg):
            rc, out = self.hist("relabel")
        self.assertEqual(rc, 0, out)
        self.assertNotEqual(self.token(), before)
        self.stale(old)

    def test_session_sender_recipient_and_delete_are_transactional(self):
        old = self.first_page()["next_cursor"]
        with self.db() as db:
            db.execute("UPDATE sess SET sender='recorded-sender', recipient='recorded-recipient'")
        self.stale(old)
        before = self.token()
        with self.db() as db:
            db.execute("DELETE FROM event WHERE id=(SELECT MAX(id) FROM event)")
            self.assertNotEqual(schema.query_revision(db), before)
            db.rollback()
        self.assertEqual(self.token(), before)

    def test_unmigrated_read_only_index_hashes_then_writer_migrates(self):
        self.remove_tracking()
        self.assertIsNone(self.token())
        with mock.patch.object(retrieve, "fts_corpus_fingerprint", wraps=retrieve.fts_corpus_fingerprint) as legacy:
            old = self.first_page()["next_cursor"]
            self.assertEqual(legacy.call_count, 1)
        self.assertFalse(retrieve.decode_cursor(old)["fp"].startswith("r1:"))
        self.assertIsNone(self.token(), "read-only search must not migrate")
        self.assertEqual(self.ingest()["events"], 0)
        self.assertTrue(self.token().startswith("r1:"))
        self.stale(old)

    def test_partial_malformed_or_untracked_revision_fails_closed_bounded(self):
        with self.db() as db:
            original = dict(db.execute("SELECT k,v FROM meta WHERE k IN (?,?)",
                                       (schema.QUERY_UUID_KEY, schema.QUERY_REVISION_KEY)))
        cases = [
            {schema.QUERY_UUID_KEY: original[schema.QUERY_UUID_KEY]},
            {schema.QUERY_REVISION_KEY: "0"},
            {schema.QUERY_UUID_KEY: "x" * 1000000, schema.QUERY_REVISION_KEY: "0"},
            {schema.QUERY_UUID_KEY: original[schema.QUERY_UUID_KEY], schema.QUERY_REVISION_KEY: "-1"},
            {schema.QUERY_UUID_KEY: original[schema.QUERY_UUID_KEY], schema.QUERY_REVISION_KEY: "01"},
            {schema.QUERY_UUID_KEY: original[schema.QUERY_UUID_KEY], schema.QUERY_REVISION_KEY: "9223372036854775808"},
        ]
        for values in cases:
            with self.subTest(keys=tuple(values)):
                with self.db() as db:
                    db.execute("DELETE FROM meta WHERE k IN (?,?)", (schema.QUERY_UUID_KEY, schema.QUERY_REVISION_KEY))
                    db.executemany("INSERT INTO meta(k,v) VALUES(?,?)", values.items())
                with mock.patch.object(retrieve, "fts_corpus_fingerprint", side_effect=AssertionError("unsafe fallback")):
                    rc, out = self.hist("search", "revisionbeacon", "--json")
                self.assertEqual(rc, 2, out)
                self.assertEqual(json.loads(out)["code"], "retrieval_error")
                self.assertLessEqual(len(out.encode()), 32768)
        with self.db() as db:
            db.executemany("INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)", original.items())
            db.execute("DROP TRIGGER " + next(iter(schema.QUERY_REVISION_TRIGGERS)))
        rc, out = self.hist("search", "revisionbeacon", "--json")
        self.assertEqual(rc, 2, out)
        with self.db() as db:
            with self.assertRaises(schema.QueryRevisionError):
                schema.init(db)

    def test_migration_keys_and_triggers_publish_atomically_or_rollback(self):
        self.remove_tracking()
        observed = []
        observer = schema.connect(self.cfg().db_path, readonly=True)
        class FailingInit(sqlite3.Connection):
            trigger_calls = 0
            def execute(connection, sql, args=()):
                if sql.startswith("CREATE TRIGGER"):
                    connection.trigger_calls += 1
                    observed.append(schema.query_revision(observer))
                    if connection.trigger_calls == 2:
                        raise sqlite3.OperationalError("synthetic migration failure")
                return super(FailingInit, connection).execute(sql, args)
        failing = sqlite3.connect(self.cfg().db_path, factory=FailingInit)
        try:
            with self.assertRaises(sqlite3.OperationalError):
                schema.init(failing)
            self.assertFalse(failing.in_transaction)
            self.assertEqual(observed, [None, None])
            self.assertIsNone(schema.query_revision(observer))
            with self.db() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='trigger'").fetchone()[0], 0)
                schema.init(db)
            self.assertTrue(schema.query_revision(observer).startswith("r1:"))
        finally:
            failing.close()
            observer.close()

    def test_fresh_rebuild_identity_rejects_an_identical_old_index_cursor(self):
        old = self.first_page()["next_cursor"]
        before = self.token()
        dest = os.path.join(self.tmp, "rebuilt-query.db")
        self.assertEqual(rebuild(self.cfg(), dest)["errors"], 0)
        after = self.token(dest)
        self.assertNotEqual(before.split(":")[1], after.split(":")[1])
        self.assertEqual(self.ids(), self.ids(dest))
        self.stale(old, dest)
        with self.db() as db:
            schema.init(db)
        self.assertEqual(self.token(), before)

    def test_existing_caller_snapshot_survives_success_and_owned_snapshot_releases_error(self):
        old = self.first_page()["next_cursor"]
        h = cli.Hist(self.cfg(), out=io.StringIO())
        parser = cli.build_parser()
        try:
            h.db.execute("BEGIN")
            self.assertEqual(h.search(parser.parse_args(["search", "revisionbeacon", "--json"])), 0)
            self.assertTrue(h.db.in_transaction)
            h.db.rollback()
            with self.assertRaises(retrieve.StaleCursorError):
                h.search(parser.parse_args(["search", "wrong-query", "--cursor", old, "--json"]))
            self.assertFalse(h.db.in_transaction)
        finally:
            h.db.close()

    def test_failed_rebuild_generation_does_not_advance_committed_revision(self):
        clean = os.path.join(self.tmp, "clean-revision.db")
        self.assertEqual(rebuild(self.cfg(), clean)["errors"], 0)
        clean_revision = self.token(clean).rsplit(":", 1)[1]
        from history.archive import Archive
        from history.adapters.mail import Mail
        note = "20300301T123456Z-" + "d" * 32
        raw = ("# Synthetic invalid generation\n\nFrom: synthetic-sender\n"
               "Written: 2030-03-01T12:34:56Z\nNote-ID: " + note + "\n\nlate-parse-failure").encode()
        archive = Archive(self.cfg().raw_dir)
        rows = []
        archive.append("mail", note, 1, raw,
                       dict(path=os.path.join(self.tmp, note + "--queue.md"), src_start=0, recipient="synthetic"),
                       rows, complete_file=True)
        original_parse = Mail.parse
        def fail_after_rows(adapter, records, state, ctx):
            yield from original_parse(adapter, records, state, ctx)
            raise ValueError("synthetic failed rebuild generation")
        partial = os.path.join(self.tmp, "failed-generation-revision.db")
        with mock.patch.object(Mail, "parse", fail_after_rows):
            stats = rebuild(self.cfg(), partial)
        self.assertEqual(stats["errors"], 1)
        self.assertEqual(self.token(partial).rsplit(":", 1)[1], clean_revision)
        self.assertEqual(self.ids(partial), self.ids(clean))

    def test_bound_relabel_second_run_is_noop_for_cwd_and_default_rows(self):
        cfg = self.cfg()
        bound_lane = cfg.lane_names()[1]
        cfg._conversations[("claude-code", self.SID)] = bound_lane
        with self.db() as db:
            db.execute("UPDATE event SET cwd=NULL WHERE id=(SELECT MIN(id) FROM event)")
        original = self.token()
        with mock.patch.object(cli.config_mod, "load", return_value=cfg):
            rc, out = self.hist("relabel")
        self.assertEqual(rc, 0, out)
        self.assertNotEqual(self.token(), original)
        with self.db() as db:
            self.assertEqual({row[0] for row in db.execute("SELECT lane FROM event")}, {bound_lane})
        after_binding = self.token()
        cursor = self.first_page()["next_cursor"]
        with mock.patch.object(cli.config_mod, "load", return_value=cfg):
            rc, out = self.hist("relabel")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.token(), after_binding)
        rc, out = self.hist("search", "revisionbeacon", "--limit", "2", "--cursor", cursor, "--json")
        self.assertEqual(rc, 0, out)

    def test_snapshot_copy_rotates_uuid_without_changing_source_or_rows(self):
        before = self.token()
        old = self.first_page()["next_cursor"]
        dest = os.path.join(self.tmp, "snapshot-new-lineage.db")
        rc, out = self.hist("snapshot", "--into", dest)
        self.assertEqual(rc, 0, out)
        copied = self.token(dest)
        self.assertNotEqual(copied.split(":")[1], before.split(":")[1])
        self.assertEqual(copied.rsplit(":", 1)[1], before.rsplit(":", 1)[1])
        self.assertEqual(self.token(), before)
        self.assertEqual(self.ids(dest), self.ids())
        self.assertEqual(os.stat(dest).st_mode & 0o777, 0o600)
        self.stale(old, dest)
        with mock.patch.object(cli.config_mod, "load", return_value=self.cfg(dest)):
            copied_cursor = self.first_page()["next_cursor"]
        self.stale(copied_cursor)

    def test_unmigrated_snapshot_copy_gets_tracking_without_source_migration(self):
        self.remove_tracking()
        old = self.first_page()["next_cursor"]
        dest = os.path.join(self.tmp, "legacy-snapshot-new-lineage.db")
        rc, out = self.hist("snapshot", "--into", dest)
        self.assertEqual(rc, 0, out)
        copied = self.token(dest)
        self.assertTrue(copied and copied.startswith("r1:"))
        self.assertIsNone(self.token())
        self.assertEqual(self.ids(dest), self.ids())
        self.stale(old, dest)

    def test_snapshot_after_backup_init_or_rotation_failure_removes_owned_copy(self):
        before = self.token()
        before_ids = self.ids()
        real_connect = sqlite3.connect
        for stage in ("init", "rotation"):
            for error in (ValueError("synthetic snapshot failure"), KeyboardInterrupt()):
                with self.subTest(stage=stage, error=type(error).__name__):
                    dest = os.path.join(self.tmp, "failed-%s-%s.db" % (stage, type(error).__name__))
                    connections = []
                    class Tracked(sqlite3.Connection):
                        closed = False
                        def close(connection):
                            connection.closed = True
                            return super(Tracked, connection).close()
                        def execute(connection, sql, args=()):
                            if stage == "rotation" and sql.startswith("UPDATE meta SET v=lower(hex(randomblob(16)))"):
                                self.assertEqual(connection.execute("SELECT COUNT(*) FROM event").fetchone()[0], 4)
                                raise error
                            return super(Tracked, connection).execute(sql, args)
                    def connect(*args, **kwargs):
                        kwargs["factory"] = Tracked
                        connection = real_connect(*args, **kwargs)
                        connections.append(connection)
                        return connection
                    def fail_init(connection):
                        self.assertEqual(connection.execute("SELECT COUNT(*) FROM event").fetchone()[0], 4)
                        raise error
                    with mock.patch.object(cli.sqlite3, "connect", side_effect=connect):
                        if stage == "init":
                            with mock.patch.object(schema, "init", side_effect=fail_init):
                                with self.assertRaises(type(error)) as caught:
                                    cli.cmd_snapshot(self.cfg(), types.SimpleNamespace(into=dest))
                        else:
                            with self.assertRaises(type(error)) as caught:
                                cli.cmd_snapshot(self.cfg(), types.SimpleNamespace(into=dest))
                    self.assertIs(caught.exception, error)
                    self.assertEqual(len(connections), 2)
                    self.assertTrue(all(connection.closed for connection in connections))
                    for suffix in ("", "-wal", "-shm", "-journal"):
                        self.assertFalse(os.path.lexists(dest + suffix), dest + suffix)
        self.assertEqual(self.token(), before)
        self.assertEqual(self.ids(), before_ids)

    def test_snapshot_refuses_preexisting_destination_or_sidecars_without_touching_them(self):
        before = self.token()
        for suffix in ("", "-wal", "-shm", "-journal"):
            with self.subTest(suffix=suffix):
                dest = os.path.join(self.tmp, "preexisting-%s.db" % (suffix or "main"))
                path = Path(dest + suffix)
                path.write_bytes(b"foreign preexisting sentinel")
                with mock.patch.object(schema, "connect", side_effect=AssertionError("source must not be opened")):
                    with self.assertRaises(SystemExit):
                        cli.cmd_snapshot(self.cfg(), types.SimpleNamespace(into=dest))
                self.assertEqual(path.read_bytes(), b"foreign preexisting sentinel")
                if suffix:
                    self.assertFalse(os.path.lexists(dest))
        dest = os.path.join(self.tmp, "preexisting-link.db")
        os.symlink("missing-foreign-target", dest)
        with mock.patch.object(schema, "connect", side_effect=AssertionError("source must not be opened")):
            with self.assertRaises(SystemExit):
                cli.cmd_snapshot(self.cfg(), types.SimpleNamespace(into=dest))
        self.assertEqual(os.readlink(dest), "missing-foreign-target")
        self.assertEqual(self.token(), before)

    def test_failed_snapshot_preserves_replaced_foreign_destination_and_unknown_sidecar(self):
        before = self.token()
        before_ids = self.ids()
        dest = os.path.join(self.tmp, "replaced-failed-snapshot.db")
        replacement = Path(self.tmp) / "foreign-replacement"
        replacement.write_bytes(b"foreign replacement sentinel")
        def fail_init(connection):
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM event").fetchone()[0], 4)
            os.replace(str(replacement), dest)
            sidecar = Path(self.tmp) / "foreign-later-sidecar"
            sidecar.write_bytes(b"foreign later sidecar")
            os.replace(str(sidecar), dest + "-journal")
            raise KeyboardInterrupt()
        with mock.patch.object(schema, "init", side_effect=fail_init):
            with self.assertRaises(KeyboardInterrupt):
                cli.cmd_snapshot(self.cfg(), types.SimpleNamespace(into=dest))
        self.assertEqual(Path(dest).read_bytes(), b"foreign replacement sentinel")
        self.assertEqual(Path(dest + "-journal").read_bytes(), b"foreign later sidecar")
        self.assertEqual(self.token(), before)
        self.assertEqual(self.ids(), before_ids)

    def test_snapshot_publication_sync_failure_cleans_only_its_own_final_link(self):
        before = self.token()
        before_ids = self.ids()
        for replaced in (False, True):
            with self.subTest(replaced=replaced):
                dest = os.path.join(self.tmp, "sync-failed-%s.db" % replaced)
                error = OSError("synthetic publication sync failure")
                def fail_sync(parent):
                    self.assertTrue(os.path.exists(dest))
                    if replaced:
                        foreign = Path(self.tmp) / "foreign-after-publication"
                        foreign.write_bytes(b"foreign published replacement")
                        os.replace(str(foreign), dest)
                    raise error
                with mock.patch.object(cli, "fsync_dir", side_effect=fail_sync):
                    with self.assertRaises(OSError) as caught:
                        cli.cmd_snapshot(self.cfg(), types.SimpleNamespace(into=dest))
                self.assertIs(caught.exception, error)
                if replaced:
                    self.assertEqual(Path(dest).read_bytes(), b"foreign published replacement")
                else:
                    self.assertFalse(os.path.lexists(dest))
                self.assertEqual(list(Path(self.tmp).glob(".hist-snapshot-*")), [])
        self.assertEqual(self.token(), before)
        self.assertEqual(self.ids(), before_ids)


if __name__ == "__main__":
    import unittest
    unittest.main()
