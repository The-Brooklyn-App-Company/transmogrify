"""Append-only raw archive.

Layout: <raw>/<client>/<stream>/
          manifest.jsonl                 one row per committed range
          g000001.s000001.jsonl ...      a plain generation, split into segments
          g000002.jsonl.zst              a compressed source, copied verbatim

Invariants
- The segments of a plain generation, concatenated in order, are byte-identical to the
  source's prefix [0, committed end). Records never straddle segments; a segment is closed
  once it reaches `segment_bytes`, so a backup tool that copies whole changed files only
  re-copies the newest, small segment of each active session.
- A .zst generation is a verbatim copy of an immutable compressed source.
- A range is committed once its manifest row is fsynced. Bytes past a segment's committed
  end (or a segment file with no committed row) are a torn write from a killed run and are
  cut back before the next append. Committed bytes are never rewritten or deleted.
"""

import hashlib
import json
import os
import subprocess
import time

from .util import fsync_dir

TAIL = 4096
DEFAULT_SEGMENT = 4 * 1024 * 1024
VERIFY_CHUNK_BYTES = 262144


class ArchiveError(Exception):
    pass


def sha256_range(path, start, end, chunk_size=VERIFY_CHUNK_BYTES):
    """Stream-hash byte range [start, end) of `path` in bounded memory.
    Returns (hex_digest, complete_bool)."""
    if start < 0 or end < start:
        return "", False
    h = hashlib.sha256()
    with open(path, "rb") as f:
        f.seek(start)
        left = end - start
        while left > 0:
            b = f.read(min(left, chunk_size))
            if not b:
                break
            h.update(b)
            left -= len(b)
    return h.hexdigest(), left == 0


def safe_stream(stream):
    parts = [p for p in stream.replace("\\", "/").split("/") if p not in ("", ".", "..")]
    return "/".join(parts)


class Archive:
    def __init__(self, raw_dir, zstd=None, segment_bytes=DEFAULT_SEGMENT, readonly=False):
        self.raw = raw_dir
        self.zstd = zstd
        self.segment_bytes = int(segment_bytes or DEFAULT_SEGMENT)
        self._readonly = bool(readonly)
        self._manifest_cache = {}
        self._verified_ranges = {}
        if not readonly:
            os.makedirs(raw_dir, exist_ok=True)

    # ---- paths ----------------------------------------------------------
    def stream_dir(self, client, stream):
        return os.path.join(self.raw, client, safe_stream(stream))

    @staticmethod
    def seg_name(gen, seg):
        return "g%06d.s%06d.jsonl" % (gen, seg)

    @staticmethod
    def zst_name(gen):
        return "g%06d.jsonl.zst" % gen

    def rel_of(self, client, stream, name):
        return "%s/%s/%s" % (client, safe_stream(stream), name)

    def abspath(self, rel):
        return os.path.join(self.raw, rel)

    # ---- manifest -------------------------------------------------------
    def manifest_path(self, client, stream):
        return os.path.join(self.stream_dir(client, stream), "manifest.jsonl")

    def read_manifest(self, client, stream, repair=True):
        p = self.manifest_path(client, stream)
        if not os.path.exists(p):
            return []
        with open(p, "rb") as f:
            data = f.read()
        rows, good, pos = [], 0, 0
        while True:
            nl = data.find(b"\n", pos)
            if nl < 0:
                break
            try:
                rows.append(json.loads(data[pos:nl]))
                good = nl + 1
            except ValueError:
                break
            pos = nl + 1
        if good < len(data) and repair:
            # torn manifest append from a killed run: that range was never committed
            with open(p, "r+b") as f:
                f.truncate(good)
                f.flush()
                os.fsync(f.fileno())
        return rows

    @staticmethod
    def committed(rows, gen):
        """Committed source offset of a generation (for .zst: the compressed size)."""
        return max([r["src_end"] for r in rows if r["gen"] == gen] or [0])

    @staticmethod
    def next_gen(rows):
        return max([r["gen"] for r in rows] or [0]) + 1

    def pieces(self, client, stream, rows, gen, from_src=0):
        """[(rel, arch_start, arch_end, src_start, src_end)] for committed ranges at or after from_src."""
        return [(self.rel_of(client, stream, r["obj"]), r["arch_start"], r["arch_end"], r["src_start"], r["src_end"])
                for r in rows if r["gen"] == gen and r["src_start"] >= from_src and not r.get("zst")]

    def _append_manifest(self, client, stream, row):
        d = self.stream_dir(client, stream)
        p = os.path.join(d, "manifest.jsonl")
        new = not os.path.exists(p)
        with open(p, "ab") as f:
            f.write((json.dumps(row, sort_keys=True) + "\n").encode())
            f.flush()
            os.fsync(f.fileno())
        if new:
            os.chmod(p, 0o600)
            fsync_dir(d)

    # ---- plain generations ---------------------------------------------
    def prepare_gen(self, client, stream, gen, rows):
        """Cut torn tails back to each segment's committed end; empty uncommitted segments."""
        d = self.stream_dir(client, stream)
        if not os.path.isdir(d):
            return
        ends = {}
        for r in rows:
            if r["gen"] == gen and not r.get("zst"):
                ends[r["obj"]] = max(ends.get(r["obj"], 0), r["arch_end"])
        prefix = "g%06d.s" % gen
        for name in sorted(os.listdir(d)):
            if not (name.startswith(prefix) and name.endswith(".jsonl")):
                continue
            p = os.path.join(d, name)
            size = os.path.getsize(p)
            end = ends.get(name, 0)
            if size < end:
                raise ArchiveError("archive segment %s shorter than its manifest (%d < %d)" % (p, size, end))
            if size > end:
                with open(p, "r+b") as f:
                    f.truncate(end)
                    f.flush()
                    os.fsync(f.fileno())
        for name, end in ends.items():
            if not os.path.exists(os.path.join(d, name)):
                raise ArchiveError("missing archive segment %s/%s" % (d, name))

    def append(self, client, stream, gen, data, src, rows, complete_file=False):
        """Append source bytes [src_start, src_start+len) to generation `gen`.
        Normally data holds complete lines; complete_file keeps a published file
        (including EOF without newline) together as one record/segment.
        `rows` (this stream's manifest) is extended in place. Returns the new pieces."""
        d = self.stream_dir(client, stream)
        os.makedirs(d, exist_ok=True)
        grows = [r for r in rows if r["gen"] == gen and not r.get("zst")]
        if grows:
            last = grows[-1]
            seg, seg_end = last["seg"], last["arch_end"]
            if self.committed(rows, gen) != src["src_start"]:
                raise ArchiveError("source offset %d is not the committed end %d" % (src["src_start"], self.committed(rows, gen)))
        else:
            seg, seg_end = 1, 0
            if src["src_start"] != 0:
                raise ArchiveError("a new generation must start at source offset 0")
        out = []
        pos = 0
        src_pos = src["src_start"]
        while pos < len(data):
            if seg_end >= self.segment_bytes:
                seg, seg_end = seg + 1, 0
            room = self.segment_bytes - seg_end
            end = pos + room
            if complete_file or end >= len(data):
                end = len(data)
            else:
                nl = data.rfind(b"\n", pos, end)
                if nl < 0:                      # one line longer than the room left
                    if seg_end > 0:
                        seg, seg_end = seg + 1, 0
                        continue
                    nl = data.find(b"\n", end)  # a single huge line gets its own segment
                end = nl + 1
            piece = data[pos:end]
            name = self.seg_name(gen, seg)
            p = os.path.join(d, name)
            new = not os.path.exists(p)
            with open(p, "ab") as f:
                start = f.tell()
                if start != seg_end:
                    raise ArchiveError("segment %s at %d, expected %d" % (p, start, seg_end))
                fault("before_append")
                if _FAULT == "mid_append":
                    f.write(piece[: max(1, len(piece) // 2)])
                    f.flush()
                    os.fsync(f.fileno())
                    os._exit(137)
                f.write(piece)
                f.flush()
                os.fsync(f.fileno())
                aend = f.tell()
            if new:
                os.chmod(p, 0o600)
                fsync_dir(d)
            fault("before_manifest")
            row = {"gen": gen, "seg": seg, "obj": name, "src": src["path"], "ino": src.get("ino"),
                   "dev": src.get("dev"), "src_start": src_pos, "src_end": src_pos + len(piece),
                   "arch_start": start, "arch_end": aend, "sha256": hashlib.sha256(piece).hexdigest(),
                   "ts": int(time.time())}
            if src.get("recipient") is not None:
                row["recipient"] = src["recipient"]
            self._append_manifest(client, stream, row)
            rows.append(row)
            fault("after_manifest")
            out.append((self.rel_of(client, stream, name), start, aend, src_pos, src_pos + len(piece)))
            src_pos += len(piece)
            seg_end = aend
            pos = end
        return out

    def read(self, rel, start, end):
        with open(self.abspath(rel), "rb") as f:
            f.seek(start)
            return f.read(end - start)

    def read_src(self, client, stream, rows, gen, start, end):
        """Bytes of the generation at source offsets [start, end)."""
        out = []
        for r in rows:
            if r["gen"] != gen or r.get("zst") or r["src_end"] <= start or r["src_start"] >= end:
                continue
            a = r["arch_start"] + max(0, start - r["src_start"])
            b = r["arch_end"] - max(0, r["src_end"] - end)
            out.append((r["src_start"], self.read(self.rel_of(client, stream, r["obj"]), a, b)))
        out.sort()
        return b"".join(x[1] for x in out)

    def tailsum_src(self, client, stream, rows, gen, end):
        if end <= 0:
            return ""
        s = max(0, end - TAIL)
        return hashlib.sha256(self.read_src(client, stream, rows, gen, s, end)).hexdigest()

    def tailsum(self, rel, end):
        if end <= 0:
            return ""
        s = max(0, end - TAIL)
        return hashlib.sha256(self.read(rel, s, end)).hexdigest()

    # ---- compressed generations -----------------------------------------
    def zstd_ok(self, path):
        if not self.zstd or not os.path.exists(self.zstd):
            return False
        r = subprocess.run([self.zstd, "-q", "-t", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return r.returncode == 0

    def decompress_bytes(self, data):
        """Decompress an in-memory .zst object with one zstd process; None if incomplete."""
        if not self.zstd or not os.path.exists(self.zstd):
            return None
        r = subprocess.run([self.zstd, "-q", "-dc"], input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        return r.stdout if r.returncode == 0 else None

    def store_zst_bytes(self, client, stream, gen, data, src):
        """Commit an already-validated compressed object held in memory. Returns (rel, size)."""
        d = self.stream_dir(client, stream)
        os.makedirs(d, exist_ok=True)
        name = self.zst_name(gen)
        final = os.path.join(d, name)
        tmp = final + ".partial"
        with open(tmp, "wb") as fo:
            fo.write(data)
            fo.flush()
            os.fsync(fo.fileno())
        os.chmod(tmp, 0o600)
        os.rename(tmp, final)
        fsync_dir(d)
        self._append_manifest(client, stream, {
            "gen": gen, "obj": name, "src": src["path"], "ino": src.get("ino"), "dev": src.get("dev"),
            "src_start": 0, "src_end": len(data), "arch_start": 0, "arch_end": len(data),
            "sha256": hashlib.sha256(data).hexdigest(), "ts": int(time.time()), "zst": 1,
        })
        return self.rel_of(client, stream, name), len(data)

    def copy_zst(self, client, stream, gen, fi, src):
        """Copy an immutable .zst source verbatim; commit only after the copy tests clean.
        Returns (rel, size) or None when the copy is not a complete zstd stream yet."""
        d = self.stream_dir(client, stream)
        os.makedirs(d, exist_ok=True)
        name = self.zst_name(gen)
        final = os.path.join(d, name)
        tmp = final + ".partial"
        h = hashlib.sha256()
        with open(tmp, "wb") as fo:
            while True:
                b = fi.read(1 << 20)
                if not b:
                    break
                h.update(b)
                fo.write(b)
            fo.flush()
            os.fsync(fo.fileno())
        if not self.zstd_ok(tmp):
            os.unlink(tmp)
            return None
        os.chmod(tmp, 0o600)
        os.rename(tmp, final)
        fsync_dir(d)
        size = os.path.getsize(final)
        self._append_manifest(client, stream, {
            "gen": gen, "obj": name, "src": src["path"], "ino": src.get("ino"), "dev": src.get("dev"),
            "src_start": 0, "src_end": size, "arch_start": 0, "arch_end": size,
            "sha256": h.hexdigest(), "ts": int(time.time()), "zst": 1,
        })
        return self.rel_of(client, stream, name), size

    # ---- reading records -------------------------------------------------
    def iter_lines(self, rel, start=0, end=None):
        """Yield (offset, line_without_newline) for complete lines in [start, end).
        For .zst objects offsets are into the decompressed stream."""
        p = self.abspath(rel)
        if rel.endswith(".zst"):
            if not self.zstd:
                raise ArchiveError("zstd is not configured; cannot read %s" % rel)
            proc = subprocess.Popen([self.zstd, "-q", "-dc", p], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            try:
                yield from _lines(proc.stdout, 0, None)
            finally:
                proc.stdout.close()
                rc = proc.wait()
            if rc != 0:
                raise ArchiveError("zstd failed on %s" % rel)
            return
        with open(p, "rb") as f:
            f.seek(start)
            yield from _lines(f, start, end)

    def read_record(self, rel, off, length):
        if rel.endswith(".zst"):
            for o, line in self.iter_lines(rel):
                if o == off:
                    return line
                if o > off:
                    break
            return None
        return self.read(rel, off, off + length)

    @staticmethod
    def split_rel(rel):
        client, rest = rel.split("/", 1)
        stream, name = rest.rsplit("/", 1)
        return client, stream, name

    def stream_max_gen(self, client, stream):
        rows = self.read_manifest(client, stream, repair=False)
        return max([r["gen"] for r in rows] or [0])

    def _manifest_rows_ro(self, client, stream):
        key = (client, stream)
        if self._readonly and key in self._manifest_cache:
            return self._manifest_cache[key]
        rows = self.read_manifest(client, stream, repair=False)
        if self._readonly:
            self._manifest_cache[key] = rows
        return rows

    def _verify_manifest_range(self, rel, path, st, row):
        """Stream-verify actual disk bytes [arch_start, arch_end) against manifest sha256.
        Caches verified ranges per Archive instance in readonly mode (keyed with stat identity)
        so multi-event reads/exports do not re-hash the same committed range repeatedly."""
        try:
            start = int(row["arch_start"])
            end = int(row["arch_end"])
        except (KeyError, TypeError, ValueError):
            raise ArchiveError("malformed manifest range for %s" % rel)
        expected = row.get("sha256")
        if start < 0 or end < start or not isinstance(expected, str) or not expected:
            raise ArchiveError("malformed manifest checksum entry for %s" % rel)
        stat_sig = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
        cache_key = (rel, start, end, expected)
        if self._readonly and self._verified_ranges.get(cache_key) == stat_sig:
            return
        try:
            actual, ok = sha256_range(path, start, end)
        except OSError as e:
            raise ArchiveError("unable to read archive object %s: %s" % (rel, e))
        if not ok or actual != expected:
            raise ArchiveError("archive checksum mismatch for %s [%d,%d)" % (rel, start, end))
        if self._readonly:
            self._verified_ranges[cache_key] = stat_sig

    @staticmethod
    def _assert_contiguous_coverage(rows, target_start, target_end, rel):
        covered = target_start
        for r in rows:
            rs, re_ = int(r["arch_start"]), int(r["arch_end"])
            if rs > covered:
                raise ArchiveError("record range %d..%d has uncovered gap at %d in manifest for %s"
                                   % (target_start, target_end, covered, rel))
            if re_ > covered:
                covered = re_
        if covered < target_end:
            raise ArchiveError("record range %d..%d not fully covered by manifest for %s"
                               % (target_start, target_end, rel))

    def object_info(self, rel, off=0, length=0):
        """Read-only generation and bounded-memory real-byte manifest verification for an archive object."""
        client, stream, name = self.split_rel(rel)
        rows = self._manifest_rows_ro(client, stream)
        obj_rows = [r for r in rows if r.get("obj") == name]
        if not obj_rows:
            raise ArchiveError("archive object %s missing from manifest" % rel)
        gens = {r.get("gen") for r in obj_rows}
        if len(gens) != 1:
            raise ArchiveError("inconsistent manifest generations for %s" % rel)
        gen = obj_rows[0]["gen"]
        zst = bool(obj_rows[0].get("zst") or rel.endswith(".zst"))
        arch_end = max(r["arch_end"] for r in obj_rows)
        p = self.abspath(rel)
        try:
            st = os.stat(p)
        except OSError:
            raise ArchiveError("missing archive object %s" % rel)
        size = st.st_size
        if zst:
            if size != arch_end:
                raise ArchiveError("zst archive size mismatch for %s (%d != %d)" % (rel, size, arch_end))
            sig_rows = sorted(obj_rows, key=lambda x: (x["arch_start"], x["arch_end"]))
            self._assert_contiguous_coverage(sig_rows, 0, size, rel)
            for r in sig_rows:
                self._verify_manifest_range(rel, p, st, r)
        else:
            if off < 0 or length < 0:
                raise ArchiveError("invalid archive record range %d+%d for %s" % (off, length, rel))
            if size < arch_end or size < off + length:
                raise ArchiveError("archive segment %s shorter than committed range (%d < %d)"
                                   % (rel, size, max(arch_end, off + length)))
            if length > 0:
                covering = sorted(
                    [r for r in obj_rows if r["arch_end"] > off and r["arch_start"] < off + length],
                    key=lambda x: (x["arch_start"], x["arch_end"]),
                )
                if not covering:
                    raise ArchiveError("record range %d+%d not covered by manifest for %s" % (off, length, rel))
                self._assert_contiguous_coverage(covering, off, off + length, rel)
                sig_rows = covering
            else:
                covering = sorted(
                    [r for r in obj_rows if r["arch_start"] <= off <= r["arch_end"]],
                    key=lambda x: (x["arch_start"], x["arch_end"]),
                )
                if not covering:
                    raise ArchiveError("record offset %d not covered by manifest for %s" % (off, rel))
                sig_rows = [covering[0]]
            for r in sig_rows:
                self._verify_manifest_range(rel, p, st, r)
        h = hashlib.sha256()
        for r in sig_rows:
            h.update(("%d:%d:%d:%s\n" % (r["gen"], r["arch_start"], r["arch_end"], r["sha256"])).encode())
        manifest_sha256 = h.hexdigest()
        return {
            "client": client,
            "stream": stream,
            "obj": rel,
            "gen": gen,
            "zst": zst,
            "arch_end": arch_end,
            "file_size": size,
            "manifest_sha256": manifest_sha256,
            "stream_max_gen": max(r["gen"] for r in rows),
        }

    def read_record_range(self, rel, off, length, start=0, max_bytes=16384):
        """Read bytes [start, min(length, start + max_bytes)) of the record at [off, off+length)
        without materializing the whole record."""
        if start < 0 or start > length:
            raise ArchiveError("byte offset %d out of record bounds 0..%d" % (start, length))
        want = min(max(0, int(max_bytes)), length - start)
        if want == 0:
            return b""
        p = self.abspath(rel)
        if not rel.endswith(".zst"):
            with open(p, "rb") as f:
                f.seek(off + start)
                data = f.read(want)
            if len(data) != want:
                raise ArchiveError("short read from archive %s at %d+%d" % (rel, off + start, want))
            return data
        if not self.zstd:
            raise ArchiveError("zstd is not configured; cannot read %s" % rel)
        proc = subprocess.Popen([self.zstd, "-q", "-dc", p], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        out = bytearray()
        to_skip = off + start
        early = False
        try:
            while to_skip > 0:
                chunk = proc.stdout.read(min(65536, to_skip))
                if not chunk:
                    raise ArchiveError("unexpected EOF skipping to %d in %s" % (off + start, rel))
                to_skip -= len(chunk)
            rem = want
            while rem > 0:
                chunk = proc.stdout.read(min(65536, rem))
                if not chunk:
                    raise ArchiveError("unexpected EOF reading %d bytes at %d in %s" % (want, off + start, rel))
                out.extend(chunk)
                rem -= len(chunk)
            early = True
        finally:
            try:
                proc.stdout.close()
            except OSError:
                pass
            if early and proc.poll() is None:
                proc.terminate()
            rc = proc.wait()
        if not early and rc != 0:
            raise ArchiveError("zstd failed on %s" % rel)
        return bytes(out)

    def walk_streams(self):
        """Yield (client, stream) for every stream that has a manifest."""
        for client in sorted(os.listdir(self.raw)):
            base = os.path.join(self.raw, client)
            if not os.path.isdir(base):
                continue
            for dirpath, dirnames, filenames in os.walk(base):
                dirnames.sort()
                if "manifest.jsonl" in filenames:
                    yield client, os.path.relpath(dirpath, base)


def _lines(f, start, end):
    pos = start
    buf = b""
    remaining = None if end is None else end - start
    while True:
        n = 1 << 20
        if remaining is not None:
            if remaining <= 0:
                break
            n = min(n, remaining)
        b = f.read(n)
        if not b:
            break
        if remaining is not None:
            remaining -= len(b)
        buf += b
        i = 0
        while True:
            nl = buf.find(b"\n", i)
            if nl < 0:
                break
            yield pos, buf[i:nl]
            pos += nl + 1 - i
            i = nl + 1
        buf = buf[i:]
    # an unterminated tail is never yielded: it is pending by definition


# ---- fault injection for the kill tests (no-op unless the env var names the point) ----
_FAULT = os.environ.get("CONTINUITY_FAULT", "")


def fault(point):
    if _FAULT and _FAULT == point:
        os._exit(137)
