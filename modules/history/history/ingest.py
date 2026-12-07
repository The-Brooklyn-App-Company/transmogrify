"""Archive-then-index ingest.

Per source file, per run:
  1. read from the committed archive end to the last complete line (an unterminated tail
     stays pending);
  2. append those bytes to the raw archive, fsync, write + fsync the manifest row;
  3. in ONE SQLite transaction insert the index rows and advance the cursor.
Truncation, a checksum mismatch or a new inode starts a new archive generation and
re-reads the whole file; event identity keeps the index free of duplicates.
"""

import fcntl
import hashlib
import json
import os
import stat
import time
from contextlib import contextmanager

from . import adapters, post, schema
from .adapters.base import Ctx
from .archive import TAIL, Archive, fault
from .schema import CHAT_KINDS, CHAT_ROLES
from .util import chash, strip_private

TOOL_KINDS = ("tool_call", "tool_result")
ZST_IN_MEMORY = 16 * 1024 * 1024   # compressed bytes; larger objects stream through zstd


class Locked(Exception):
    pass


def src_tailsum(f, end):
    if end <= 0:
        return ""
    s = max(0, end - TAIL)
    f.seek(s)
    b = f.read(end - s)
    if len(b) != end - s:
        return None
    return hashlib.sha256(b).hexdigest()


@contextmanager
def open_source(root, path, expected):
    """Open a scanned regular file beneath a configured root without following child links.

    The configured root itself is a trusted binding and may be a symlink. Each
    component below it is opened relative to the preceding directory descriptor.
    """
    root = os.path.abspath(root)
    path = os.path.abspath(path)
    if os.path.commonpath((root, path)) != root or path == root:
        raise ValueError("source path is outside configured root")
    parts = os.path.relpath(path, root).split(os.sep)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in parts[:-1]:
            next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        source_fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        try:
            st = os.fstat(source_fd)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError("source is not a regular file")
            # An active transcript may grow after discovery. The descriptor's
            # stat is authoritative for ingest; only inode replacement is a race.
            if (st.st_dev, st.st_ino) != (expected.st_dev, expected.st_ino):
                raise ValueError("source changed since discovery")
            with os.fdopen(source_fd, "rb") as f:
                source_fd = -1
                yield f, st
        finally:
            if source_fd != -1:
                os.close(source_fd)
    finally:
        os.close(fd)


class Ingester:
    def __init__(self, cfg, db=None, log=None):
        self.cfg = cfg
        os.makedirs(cfg.data_dir, exist_ok=True)
        self.archive = Archive(cfg.raw_dir, cfg.zstd, cfg.ingest.get("segment_bytes"))
        self.db = db or schema.connect(cfg.db_path)
        schema.init(self.db)
        self.log = log or (lambda *a: None)
        self._sess = {}
        self._cwd = {}
        self._obj = {}
        self.touched = set()
        self.stats = dict(files_seen=0, files_changed=0, bytes_archived=0, events=0, dup_events=0,
                          new_generations=0, pending_tails=0, zst_pending=0, skipped=0, errors=0)

    # ---- lock -----------------------------------------------------------
    def lock(self, wait=False):
        self._lockf = open(os.path.join(self.cfg.data_dir, "ingest.lock"), "w")
        try:
            fcntl.flock(self._lockf, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except OSError:
            raise Locked()

    # ---- id caches --------------------------------------------------------
    def sess_id(self, client, sid):
        k = (client, sid)
        v = self._sess.get(k)
        if v is None:
            c = self.db.execute("SELECT id FROM sess WHERE client=? AND sid=?", (client, sid)).fetchone()
            if c:
                v = c[0]
            else:
                v = self.db.execute("INSERT INTO sess(client,sid) VALUES(?,?)", (client, sid)).lastrowid
            self._sess[k] = v
        return v

    def cwd_id(self, path):
        if not path:
            return None
        v = self._cwd.get(path)
        if v is None:
            c = self.db.execute("SELECT id FROM cwd WHERE path=?", (path,)).fetchone()
            v = c[0] if c else self.db.execute("INSERT INTO cwd(path) VALUES(?)", (path,)).lastrowid
            self._cwd[path] = v
        return v

    def obj_id(self, rel):
        v = self._obj.get(rel)
        if v is None:
            c = self.db.execute("SELECT id FROM obj WHERE rel=?", (rel,)).fetchone()
            v = c[0] if c else self.db.execute("INSERT INTO obj(rel,zst) VALUES(?,?)",
                                                (rel, 1 if rel.endswith(".zst") else 0)).lastrowid
            self._obj[rel] = v
        return v

    # ---- scanning -----------------------------------------------------------
    def scan(self):
        import fnmatch
        for src in self.cfg.sources:
            root = src["root"]
            if not os.path.isdir(root):
                continue
            pats = src["include"]
            ad = adapters.get(src["client"])
            if src["recursive"]:
                walker = os.walk(root)
            else:
                walker = [(root, [], os.listdir(root))]
            for dirpath, dirnames, filenames in walker:
                dirnames.sort()
                for fn in sorted(filenames):
                    if any(fnmatch.fnmatch(fn, p) for p in pats):
                        p = os.path.join(dirpath, fn)
                        if not getattr(ad, "accepts_path", lambda root, p: True)(root, p):
                            continue
                        try:
                            st = os.lstat(p)
                        except OSError:
                            continue
                        if stat.S_ISREG(st.st_mode):
                            yield src, p, st

    def resolve(self, paths):
        """(src, path, stat) for explicit paths that belong to a configured source (hook pokes)."""
        import fnmatch
        out = []
        for p in paths:
            p = os.path.abspath(os.path.expanduser(p))
            for src in self.cfg.sources:
                root = src["root"].rstrip("/") + "/"
                if not p.startswith(root):
                    continue
                if not src["recursive"] and os.path.dirname(p) != src["root"].rstrip("/"):
                    continue
                if (any(fnmatch.fnmatch(os.path.basename(p), pat) for pat in src["include"])
                        and getattr(adapters.get(src["client"]), "accepts_path", lambda root, p: True)(src["root"], p)):
                    try:
                        st = os.lstat(p)
                    except OSError:
                        pass
                    else:
                        if stat.S_ISREG(st.st_mode):
                            out.append((src, p, st))
                    break
        return out

    # ---- run --------------------------------------------------------------
    def run(self, paths=None):
        t0 = time.time()
        for src, path, st in (paths if paths is not None else self.scan()):
            self.stats["files_seen"] += 1
            try:
                self.ingest_file(src, path, st)
            except Exception as e:  # one bad file must not stop the run
                self.db.rollback()
                # As in rebuild: IDs inserted by the failed transaction rolled back, so a
                # later file must not reuse them from the caches.
                self._sess.clear()
                self._cwd.clear()
                self._obj.clear()
                self.touched.clear()  # durable post_dirty also covers earlier successes
                self.stats["errors"] += 1
                self.log("error %s: %s: %s" % (path, type(e).__name__, e))
        fault("before_post")
        post.run(self.db, self.touched, self.log)
        self.stats["seconds"] = round(time.time() - t0, 2)
        self.db.execute("INSERT INTO run_log(kind,started,finished,detail) VALUES('ingest',?,?,?)",
                        (int(t0), int(time.time()), json.dumps(self.stats)))
        self.db.commit()
        return self.stats

    def _cursor(self, path):
        r = self.db.execute("SELECT client,stream,gen,ino,dev,off,tailsum,size,mtime_ns,zst,state FROM cursor WHERE path=?",
                            (path,)).fetchone()
        if not r:
            return None
        keys = ("client", "stream", "gen", "ino", "dev", "off", "tailsum", "size", "mtime_ns", "zst", "state")
        return dict(zip(keys, r))

    def _find_rename(self, client, stream, path, st, zst):
        rows = self.db.execute("SELECT path FROM cursor WHERE client=? AND stream=? AND ino=? AND dev=? AND zst=?",
                               (client, stream, st.st_ino, st.st_dev, 1 if zst else 0)).fetchall()
        for (old,) in rows:
            if old != path and not os.path.exists(old):
                return old, self._cursor(old)
        return None, None

    def _adopt_rename(self, client, stream, path, st, zst):
        """A source moved (same inode, same stream) keeps its cursor."""
        old, _ = self._find_rename(client, stream, path, st, zst)
        if old is not None:
            self.db.execute("UPDATE cursor SET path=? WHERE path=?", (path, old))
            self.db.commit()
            self.log("adopted cursor %s -> %s" % (old, path))
            return self._cursor(path)
        return None

    def _validate_complete_recipient(self, client, ad, stream, path, recipient, cur=None):
        """Check explicit recipient identity against retained custody without reading raw bytes."""
        if client == "mail" and not (isinstance(recipient, str) and recipient.strip()):
            raise ValueError("canonical mail identity, timestamp or recipient missing/mismatched")
        rows = self.archive.read_manifest(client, stream, repair=False)
        check_rows = [r for r in rows if r["gen"] == cur["gen"]] if cur else rows
        if not check_rows:
            check_rows = rows
        for row in check_rows:
            if row.get("recipient") != recipient:
                raise ValueError("canonical mail Note-ID recipient conflict")
        if client == "mail":
            sid = ad.fallback_sid(path)
            prev = self.db.execute("SELECT recipient FROM sess WHERE client=? AND sid=?",
                                   (client, sid)).fetchone()
            if prev is not None and prev[0] is not None and prev[0] != recipient:
                raise ValueError("canonical mail Note-ID recipient conflict")

    def ingest_file(self, src, path, st):
        with open_source(src["root"], path, st) as (f, st):
            return self._ingest_open_file(src, path, f, st)

    def _ingest_open_file(self, src, path, f, st):
        client = src["client"]
        ad = adapters.get(client)
        zst = path.endswith(".zst")
        stream = ad.stream_key(src["root"], path)
        cur = self._cursor(path)
        if getattr(ad, "complete_file", False):
            cand = cur if (cur and cur["client"] == client and cur["stream"] == stream) else None
            if cand is None:
                _, cand = self._find_rename(client, stream, path, st, zst)
            self._validate_complete_recipient(client, ad, stream, path, src.get("recipient"), cand)
        cur = cur or self._adopt_rename(client, stream, path, st, zst)
        if cur and cur["ino"] == st.st_ino and cur["size"] == st.st_size and cur["mtime_ns"] == st.st_mtime_ns:
            self.stats["skipped"] += 1
            return
        self.stats["files_changed"] += 1
        ctx = Ctx(ad.fallback_sid(path), self.cfg.agent_patterns, self.cfg.injected_patterns,
                  getattr(ad, "file_tag", lambda p: None)(path), recipient=src.get("recipient"))
        if getattr(ad, "complete_file", False):
            return self._ingest_complete(client, ad, stream, path, f, st, cur, ctx)
        if zst:
            return self._ingest_zst(client, ad, stream, path, f, st, cur, ctx)
        return self._ingest_plain(client, ad, stream, path, f, st, cur, ctx)

    def _ingest_complete(self, client, ad, stream, path, f, st, cur, ctx):
        """Atomically published file records, including EOF without a newline.

        A single note occupies one segment so existing archive pointers remain exact.
        A bounded read refuses oversized/changing files rather than indexing a prefix.
        """
        cap = ad.max_file_bytes
        data = f.read(cap + 1)
        after = os.fstat(f.fileno())
        if len(data) > cap:
            raise ValueError("complete-file source exceeds supported byte limit")
        signature = lambda value: (value.st_dev, value.st_ino, value.st_size,
                                   value.st_mtime_ns, value.st_ctime_ns)
        if signature(st) != signature(after) or len(data) != st.st_size:
            raise ValueError("complete-file source changed while reading")
        # Validate before archiving. The archive retains the original bytes unchanged.
        list(ad.parse([(0, data)], {}, ctx))
        A = self.archive
        rows = A.read_manifest(client, stream)
        digest = hashlib.sha256(data).hexdigest()
        # Complete files occupy one manifest range per generation. Identity binds the
        # exact raw bytes and recipient before any append or cursor/index mutation.
        # Include every retained generation, not only the last one: a pre-fix conflict
        # remains explicit evidence and is never silently overwritten or legitimized.
        for row in rows:
            if row.get("recipient") != ctx.recipient:
                raise ValueError("canonical mail Note-ID recipient conflict")
            if row["sha256"] != digest:
                raise ValueError("canonical mail Note-ID raw-byte conflict")
        gen = rows[-1]["gen"] if rows else A.next_gen(rows)
        # Resume archived-but-unindexed bytes when a previous run died after its manifest.
        A.prepare_gen(client, stream, gen, rows)
        if A.committed(rows, gen) == 0:
            pieces = A.append(client, stream, gen, data,
                              dict(path=path, ino=st.st_ino, dev=st.st_dev, src_start=0,
                                   recipient=ctx.recipient), rows, complete_file=True)
            self.stats["bytes_archived"] += len(data)
        else:
            pieces = A.pieces(client, stream, rows, gen, 0)
        self._index(client, ad, pieces, {}, ctx, path, stream, gen, st, len(data),
                    A.tailsum_src(client, stream, rows, gen, len(data)))
        self.db.execute("UPDATE cursor SET size=?, mtime_ns=? WHERE path=?", (st.st_size, st.st_mtime_ns, path))
        self.db.commit()

    # ---- plain JSONL ---------------------------------------------------------
    def _ingest_plain(self, client, ad, stream, path, f, st, cur, ctx):
        A = self.archive
        rows = A.read_manifest(client, stream)
        rewrite = False
        if cur:
            gen, C, state = cur["gen"], cur["off"], json.loads(cur["state"] or "{}")
            if st.st_ino != cur["ino"] or st.st_size < C or src_tailsum(f, C) != cur["tailsum"]:
                rewrite = True
        else:
            gen, C, state = None, 0, {}
            # a generation archived by a run that died before its first commit
            for r in reversed(rows):
                if r["src"] == path and r.get("ino") == st.st_ino and not r.get("zst"):
                    gen = r["gen"]
                    break
            if gen is None:
                gen = A.next_gen(rows)
        if rewrite:
            gen, C, state = A.next_gen(rows), 0, {}
        M = A.committed(rows, gen)
        A.prepare_gen(client, stream, gen, rows)
        if M > C:
            # archived but not indexed: only valid if the source still holds those bytes
            if st.st_size < M or src_tailsum(f, M) != A.tailsum_src(client, stream, rows, gen, M):
                gen, C, state = A.next_gen(rows), 0, {}
                M = 0
                rewrite = True
        if rewrite:
            self.stats["new_generations"] += 1
        tsum = lambda end: A.tailsum_src(client, stream, rows, gen, end)
        if M > C:
            self._index(client, ad, A.pieces(client, stream, rows, gen, C), state, ctx, path, stream, gen, st, M, tsum(M))
            C = M
        chunk = int(self.cfg.ingest["chunk_bytes"])
        wrote = False
        f.seek(M)
        pos = M
        carry = b""
        while True:
            b = f.read(chunk)
            if not b:
                break
            buf = carry + b
            nl = buf.rfind(b"\n")
            if nl < 0:
                carry = buf
                continue
            complete, carry = buf[: nl + 1], buf[nl + 1:]
            pieces = A.append(client, stream, gen, complete,
                              dict(path=path, ino=st.st_ino, dev=st.st_dev, src_start=pos), rows)
            self.stats["bytes_archived"] += len(complete)
            pos += len(complete)
            self._index(client, ad, pieces, state, ctx, path, stream, gen, st, pos, tsum(pos))
            C = pos
            wrote = True
        if carry:
            self.stats["pending_tails"] += 1
        if not wrote and (not cur or gen != cur["gen"] or C != cur["off"]):
            # make sure a cursor row exists even when nothing complete arrived (empty file, partial line)
            self._index(client, ad, [], state, ctx, path, stream, gen, st, C, tsum(C))
        # Only now, with the file consumed to its last complete line, record the stat that
        # lets later runs skip it. Chunk commits leave size NULL, so a run killed half way
        # through a file never makes the next run skip the rest.
        self.db.execute("UPDATE cursor SET ino=?, size=?, mtime_ns=? WHERE path=?",
                        (st.st_ino, st.st_size, st.st_mtime_ns, path))
        self.db.commit()

    # ---- .jsonl.zst ----------------------------------------------------------
    def _ingest_zst(self, client, ad, stream, path, f, st, cur, ctx):
        A = self.archive
        if not A.zstd or not os.path.exists(A.zstd):
            self.stats["zst_pending"] += 1
            return
        tsum = src_tailsum(f, st.st_size)
        if cur and cur["zst"] and cur["off"] == st.st_size and cur["tailsum"] == tsum:
            self.db.execute("UPDATE cursor SET ino=?, size=?, mtime_ns=? WHERE path=?",
                            (st.st_ino, st.st_size, st.st_mtime_ns, path))
            self.db.commit()
            return
        rows = A.read_manifest(client, stream)
        rel = None
        for r in reversed(rows):
            # copied and committed by a run that died before indexing it
            if r.get("zst") and r["src"] == path and r["src_end"] == st.st_size and r.get("ino") == st.st_ino:
                cand = A.rel_of(client, stream, r["obj"])
                if A.tailsum(cand, r["arch_end"]) == tsum:
                    rel, gen = cand, r["gen"]
                break
        mem = None
        if rel is None:
            gen = A.next_gen(rows)
            srcd = dict(path=path, ino=st.st_ino, dev=st.st_dev)
            if st.st_size <= ZST_IN_MEMORY:
                # small object: one read, one zstd process (validates and decompresses), index from memory
                f.seek(0)
                data = f.read()
                plain = A.decompress_bytes(data)
                res = A.store_zst_bytes(client, stream, gen, data, srcd) if plain is not None else None
                mem = plain
            else:
                f.seek(0)
                res = A.copy_zst(client, stream, gen, f, srcd)
            if res is None:
                self.stats["zst_pending"] += 1
                return
            rel, size = res
            self.stats["bytes_archived"] += size
            if rows:
                self.stats["new_generations"] += 1
        st2 = os.fstat(f.fileno())
        size = os.path.getsize(A.abspath(rel))
        self._index(client, ad, [(rel, 0, None, 0, size)], {}, ctx, path, stream, gen, st2, size,
                    A.tailsum(rel, size), zst=True, mem=mem)
        self.db.execute("UPDATE cursor SET size=?, mtime_ns=? WHERE path=?", (st2.st_size, st2.st_mtime_ns, path))
        self.db.commit()

    # ---- one transaction: index rows + cursor -----------------------------------
    def _index(self, client, ad, pieces, state, ctx, path, stream, gen, st, src_end, tsum, zst=False, mem=None):
        """Index archived pieces [(rel, arch_start, arch_end, ...)] and move the cursor to
        src_end, all in one transaction. path=None (rebuild) skips the cursor."""
        db = self.db
        cap_tool = int(self.cfg.ingest["tool_cap"])
        cap_instr = int(self.cfg.ingest["instructions_cap"])
        sess_ts = {}
        new_sess = set()
        n_new = 0
        n = 0

        def lines():
            for rel, a, b, _s, _e in pieces:
                oid = self.obj_id(rel)
                if mem is not None:     # decompressed bytes of the object just archived verbatim
                    pos = 0
                    while True:
                        nl = mem.find(b"\n", pos)
                        if nl < 0:
                            break
                        yield oid, pos, mem[pos:nl]
                        pos = nl + 1
                    continue
                if getattr(ad, "complete_file", False):
                    yield oid, a, self.archive.read(rel, a, b)
                    continue
                for off, raw in self.archive.iter_lines(rel, a, b):
                    yield oid, off, raw
        cur_oid = [None]

        def plain(it):
            for oid, off, raw in it:
                cur_oid[0] = oid
                yield off, raw
        for item in ad.parse(plain(lines()), state, ctx):
            if item[0] == "sess":
                _, sid, meta = item
                self._sess_meta(client, sid, meta)
                continue
            ev = item[1]
            sid_id = self.sess_id(client, ev["sid"])
            text = ev.get("text")
            priv = 0
            text_len = None
            cs = ev["content_state"]
            kind = ev["kind"]
            if text is not None:
                text, had = strip_private(text)
                priv = 1 if had else 0
                text_len = len(text)
                cap = cap_tool if kind in TOOL_KINDS else cap_instr if kind == "instructions" else 0
                if cap and len(text) > cap:
                    text = text[:cap]
                    if cs == "readable":
                        cs = "truncated"
            if text and kind in CHAT_KINDS:
                h = chash(text.strip())
            else:
                h = chash(kind, ev.get("hsrc") if ev.get("hsrc") is not None else text)
            lane, scope = self.cfg.session_lane(client, ev["sid"], ev.get("cwd"), ev.get("recipient"))
            c = db.execute(
                "INSERT OR IGNORE INTO event(sess,native,block,g,thread,turn,ts,role,kind,origin,scope,lane,cwd,"
                "content_state,text,text_len,private,chash,tool,call_id,parent,obj,off,len) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (sid_id, ev["native"], ev["block"], ev.get("g", 0), ev.get("thread"), ev.get("turn"), ev.get("ts"),
                 ev.get("role"), kind, ev.get("origin") or "unknown", scope, lane, self.cwd_id(ev.get("cwd")),
                 cs, text, text_len, priv, h, ev.get("tool"), ev.get("call_id"), ev.get("parent"),
                 cur_oid[0], ev["off"], ev["len"]))
            n += 1
            if c.rowcount == 0 and text is not None:
                # same identity seen before: fine if it is the same content (a re-read or a copy;
                # metadata records copied into sibling subagent files differ only in agentId)
                prev = db.execute("SELECT chash FROM event WHERE sess=? AND native=? AND block=?",
                                  (sid_id, ev["native"], ev["block"])).fetchone()
                if prev and prev[0] != h:
                    self.stats["identity_conflicts"] = self.stats.get("identity_conflicts", 0) + 1
                    if self.stats["identity_conflicts"] <= 10:
                        self.log("identity conflict %s:%s:%s:%s (kept the first; both stay in the archive)"
                                 % (client, ev["sid"], ev["native"], ev["block"]))
            if c.rowcount == 1:
                n_new += 1
                rid = c.lastrowid
                if text:
                    db.execute("INSERT INTO fts(rowid,text) VALUES(?,?)", (rid, text))
                    if kind in CHAT_KINDS and ev.get("role") in CHAT_ROLES:
                        db.execute("INSERT INTO tri(rowid,text) VALUES(?,?)", (rid, text))
                ts = ev.get("ts")
                if ts is not None:
                    a = sess_ts.get(sid_id)
                    sess_ts[sid_id] = (min(a[0], ts), max(a[1], ts)) if a else (ts, ts)
                self.touched.add(sid_id)
                new_sess.add(sid_id)
            if n == 20:
                fault("mid_txn")
        for sid_id, (a, b) in sess_ts.items():
            db.execute("UPDATE sess SET first_ts=MIN(COALESCE(first_ts,?),?), last_ts=MAX(COALESCE(last_ts,?),?) WHERE id=?",
                       (a, a, b, b, sid_id))
        for sid_id in new_sess:
            db.execute("UPDATE sess SET post_dirty=1 WHERE id=?", (sid_id,))
        if path is not None:
            db.execute(
                "INSERT INTO cursor(path,client,stream,gen,ino,dev,off,tailsum,size,mtime_ns,zst,state,updated) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET client=excluded.client, "
                "stream=excluded.stream, gen=excluded.gen, ino=excluded.ino, dev=excluded.dev, off=excluded.off, "
                "tailsum=excluded.tailsum, size=excluded.size, mtime_ns=excluded.mtime_ns, zst=excluded.zst, "
                "state=excluded.state, updated=excluded.updated",
                (path, client, stream, gen, st.st_ino, st.st_dev, src_end, tsum, None, None,
                 1 if zst else 0, json.dumps(state), int(time.time())))
        fault("before_commit")
        db.commit()
        self.stats["events"] += n_new
        self.stats["dup_events"] += n - n_new

    def _sess_meta(self, client, sid, meta):
        sid_id = self.sess_id(client, sid)
        sets, vals = [], []
        if client == "mail" and meta.get("recipient"):
            previous = self.db.execute("SELECT recipient FROM sess WHERE id=?", (sid_id,)).fetchone()[0]
            if previous is not None and previous != meta["recipient"]:
                raise ValueError("canonical mail Note-ID recipient conflict")
        for k in ("parent_sid", "parent_kind", "fork_end", "source", "thread_source", "title", "cwd", "sender", "recipient"):
            v = meta.get(k)
            if v is None:
                continue
            if k == "title" and client != "mail":
                sets.append("title=?")       # latest title wins
            else:
                sets.append("%s=COALESCE(%s,?)" % (k, k))
            vals.append(v)
        if meta.get("cwd") or client in ("antigravity", "mail"):
            lane, scope = self.cfg.session_lane(client, sid, meta.get("cwd"), meta.get("recipient"))
            sets.append("lane=COALESCE(lane,?)")
            vals.append(lane)
            sets.append("scope=COALESCE(scope,?)")
            vals.append(scope)
        if meta.get("parent_kind") == "fork":
            sets.append("alias_state=COALESCE(alias_state,'pending')")
        if sets:
            self.db.execute("UPDATE sess SET %s WHERE id=?" % ", ".join(sets), vals + [sid_id])
