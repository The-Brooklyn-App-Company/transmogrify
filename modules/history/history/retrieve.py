"""Bounded history retrieval, generation-bound continuations, and streamed private export.

Reuses the existing SQLite index and append-only raw archive; no new tables or daemons.
All normal read responses (including metadata, errors, and cursors) are bounded to at most
MAX_RECORDS (50) records and MAX_BYTES (32768) UTF-8 bytes.
"""

import base64
import hashlib
import json
import os
import re
import secrets
import time

from .archive import Archive, ArchiveError
from .schema import QueryRevisionError, query_revision, read_snapshot
from .util import fmt_ts, fsync_dir

MAX_RECORDS = 50
MAX_BYTES = 32768
CURSOR_VERSION = 1
PREVIEW_CHARS = 512
SQL_TEXT_CHUNK_BYTES = 28672
EXPORT_BATCH_SIZE = 100
EXPORT_TEXT_CHUNK_BYTES = 65536
META_FIELD_MAX_BYTES = 512
QUERY_FIELD_MAX_BYTES = 1024
SAID_NORM_SCAN_CANDIDATES = 500
SAID_NORM_SCAN_BYTES = 4 * 1024 * 1024
SAID_NORM_CHUNK_BYTES = 32768
FTS_FP_CHUNK_BYTES = 65536
BOUNDED_EID_SQL = (
    "substr(s.client, 1, 128) || ':' || substr(s.sid, 1, %d) || ':' || "
    "substr(e.native, 1, %d) || ':' || e.block"
    % (META_FIELD_MAX_BYTES, META_FIELD_MAX_BYTES)
)

NORM = {"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-", "…": "...", "\xa0": " "}

_PRESERVE_RECOVERY_KEYS = frozenset({
    "archive_ref", "raw_cursor", "record_cursor", "next_cursor", "prev_cursor",
    "chunk_sha256", "sha256", "content_sha256", "code", "command", "mode",
    "content_state", "origin", "private", "envelope", "byte_range",
    "has_more", "has_prev", "has_next", "complete", "truncated",
    "incomplete", "scan_incomplete", "incomplete_reason", "envelope_truncated",
})


class RetrievalError(Exception):
    pass


class StaleCursorError(RetrievalError):
    pass


class ExportError(RetrievalError):
    pass


def norm(s):
    for a, b in NORM.items():
        if a in s:
            s = s.replace(a, b)
    return re.sub(r"\s+", " ", s).strip().lower()


def clamp_limit(limit, default=20):
    if limit is None:
        limit = default
    limit = int(limit)
    if limit < 1:
        limit = 1
    clamped = limit > MAX_RECORDS
    return min(limit, MAX_RECORDS), clamped


def utf8_len(s):
    return len(s.encode("utf-8"))


def trim_utf8_boundary(b, at_eof=False):
    """Trim up to 3 trailing bytes if `b` ends mid-UTF-8 codepoint (unless `at_eof`)."""
    if not b or at_eof:
        return b
    n = len(b)
    i = n - 1
    while i >= max(0, n - 4) and (b[i] & 0xC0) == 0x80:
        i -= 1
    if i < 0:
        return b""
    lead = b[i]
    if lead < 0x80:
        return b
    if (lead & 0xE0) == 0xC0:
        need = 2
    elif (lead & 0xF0) == 0xE0:
        need = 3
    elif (lead & 0xF8) == 0xF0:
        need = 4
    else:
        return b[:i]
    return b if (n - i) >= need else b[:i]


def truncate_utf8_str(text, max_bytes, suffix="…"):
    """Truncate `text` cleanly on a UTF-8 codepoint boundary so encoded length <= max_bytes."""
    if text is None:
        return None, False
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text, False
    suf = suffix.encode("utf-8")
    if max_bytes <= len(suf):
        return trim_utf8_boundary(suf[: max(0, max_bytes)], at_eof=False).decode("utf-8", "ignore"), True
    keep = trim_utf8_boundary(raw[: max_bytes - len(suf)], at_eof=False)
    return keep.decode("utf-8", "strict") + suffix, True


def bound_str(value, max_bytes=META_FIELD_MAX_BYTES, suffix="…", original_bytes=None):
    """Bound a string metadata value to <= max_bytes UTF-8.
    When `original_bytes` is supplied (from SQL byte-length projection), SQL-side truncation
    is detected explicitly and the true original UTF-8 byte length is preserved.
    Returns (value_or_cut, truncation_info_or_None)."""
    if not isinstance(value, str):
        return value, None
    val_bytes = utf8_len(value)
    orig = max(val_bytes, int(original_bytes)) if original_bytes is not None else val_bytes
    if orig <= max_bytes:
        return value, None
    if val_bytes <= max_bytes:
        suf = suffix.encode("utf-8")
        if max_bytes <= len(suf):
            cut = trim_utf8_boundary(suf[: max(0, max_bytes)], at_eof=False).decode("utf-8", "ignore")
        else:
            keep = trim_utf8_boundary(value.encode("utf-8")[: max_bytes - len(suf)], at_eof=False)
            cut = keep.decode("utf-8", "strict") + suffix
        return cut, {"original_bytes": orig, "returned_bytes": utf8_len(cut)}
    cut, _ = truncate_utf8_str(value, max_bytes, suffix=suffix)
    return cut, {"original_bytes": orig, "returned_bytes": utf8_len(cut)}


def bound_metadata_dict(meta, field_limits=None, default_limit=META_FIELD_MAX_BYTES, original_bytes=None):
    """Bound string and list-of-string metadata fields in `meta` without touching recovery keys.
    Optional `original_bytes` maps field names to SQL-measured original byte lengths (or list of lengths).
    Returns (bounded_dict, truncated_metadata_map)."""
    limits = field_limits or {}
    orig_map = original_bytes or {}
    out = {}
    truncated = {}
    for k, v in meta.items():
        if k in _PRESERVE_RECOVERY_KEYS or k in ("gap", "truncated_metadata"):
            out[k] = v
            continue
        cap = limits.get(k, default_limit)
        if cap is None:
            out[k] = v
        elif isinstance(v, str):
            val, info = bound_str(v, cap, original_bytes=orig_map.get(k))
            out[k] = val
            if info is not None:
                truncated[k] = info
        elif isinstance(v, list):
            new_list = []
            list_trunc = False
            orig_total = 0
            ret_total = 0
            item_origs = orig_map.get(k) if isinstance(orig_map.get(k), list) else None
            for idx, item in enumerate(v):
                if isinstance(item, str):
                    i_orig = item_origs[idx] if (item_origs is not None and idx < len(item_origs)) else None
                    item_len = max(utf8_len(item), int(i_orig)) if i_orig is not None else utf8_len(item)
                    orig_total += item_len
                    val, info = bound_str(item, cap, original_bytes=i_orig)
                    ret_total += utf8_len(val)
                    if info is not None:
                        list_trunc = True
                    new_list.append(val)
                else:
                    new_list.append(item)
            out[k] = new_list
            if list_trunc:
                truncated[k] = {"original_bytes": orig_total, "returned_bytes": ret_total}
        else:
            out[k] = v
    return out, truncated


def _short_sha(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:32]


def query_hash(cmd, params):
    payload = json.dumps({"cmd": cmd, "params": params}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def encode_cursor(obj):
    data = dict(obj)
    data["v"] = CURSOR_VERSION
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(token, expected_kind=None, expected_qhash=None):
    if not token or not isinstance(token, str):
        raise StaleCursorError("empty or invalid continuation cursor")
    try:
        pad = "=" * ((4 - len(token) % 4) % 4)
        raw = base64.urlsafe_b64decode((token + pad).encode("ascii"))
        obj = json.loads(raw.decode("utf-8"))
    except Exception:
        raise StaleCursorError("malformed continuation cursor")
    if not isinstance(obj, dict) or obj.get("v") != CURSOR_VERSION:
        raise StaleCursorError("unsupported continuation cursor version")
    if expected_kind is not None and obj.get("k") != expected_kind:
        raise StaleCursorError("continuation cursor kind mismatch (expected %s, got %s)"
                               % (expected_kind, obj.get("k")))
    if expected_qhash is not None and obj.get("qh") != expected_qhash:
        raise StaleCursorError("continuation cursor does not match current query filters")
    return obj


def archive_ref_from_info(info, off, length):
    return {
        "obj": info["obj"],
        "gen": info["gen"],
        "off": off,
        "len": length,
        "manifest_sha256": info["manifest_sha256"],
        "zst": bool(info["zst"]),
    }


def make_record_cursor(mode, ev, info, byte_offset):
    """Build an O(1)-size continuation cursor bound to verified archive generation, range, and checksum."""
    cur = {
        "k": mode,
        "eidh": _short_sha(ev["event_id"]),
        "objh": _short_sha(ev["rel"]),
        "gen": info["gen"],
        "off": ev["off"],
        "len": ev["len"],
        "msha": info["manifest_sha256"],
        "smg": info["stream_max_gen"],
        "bo": int(byte_offset),
    }
    if mode == "show":
        cur["tb"] = int(ev["text_bytes"])
        cur["ch"] = ev["chash"]
        cur["pr"] = bool(ev["private"])
    return encode_cursor(cur)


def verify_record_cursor(archive, ev, cur, mode):
    """Verify a record byte-range cursor against current index row and real archive byte checksums."""
    if cur.get("eidh") != _short_sha(ev["event_id"]):
        raise StaleCursorError("continuation cursor belongs to another event")
    if cur.get("objh") != _short_sha(ev["rel"]) or cur.get("off") != ev["off"] or cur.get("len") != ev["len"]:
        raise StaleCursorError("stale continuation: event archive reference changed")
    if mode == "show":
        if (cur.get("tb") != int(ev["text_bytes"]) or cur.get("ch") != ev["chash"]
                or bool(cur.get("pr")) != bool(ev["private"])):
            raise StaleCursorError("stale continuation: indexed event content changed")
    try:
        info = archive.object_info(ev["rel"], ev["off"], ev["len"])
    except ArchiveError as e:
        raise StaleCursorError("stale continuation: %s" % e)
    if (cur.get("gen") != info["gen"] or cur.get("msha") != info["manifest_sha256"]
            or cur.get("smg") != info["stream_max_gen"]):
        raise StaleCursorError("stale continuation: archive generation or integrity changed")
    bo = cur.get("bo")
    total = int(ev["text_bytes"]) if mode == "show" else int(ev["len"])
    if not isinstance(bo, int) or bo < 0 or bo > total:
        raise StaleCursorError("stale continuation: byte offset %r out of bounds 0..%d" % (bo, total))
    return info, bo


def make_anchor_binding(archive, ev):
    """O(1)-size anchor metadata tying a page continuation cursor to a verified archived event."""
    info = archive.object_info(ev["rel"], ev["off"], ev["len"])
    return {
        "id": int(ev["id"]),
        "eidh": _short_sha(ev["event_id"]),
        "objh": _short_sha(ev["rel"]),
        "gen": info["gen"],
        "off": ev["off"],
        "len": ev["len"],
        "msha": info["manifest_sha256"],
        "smg": info["stream_max_gen"],
    }


def verify_anchor_binding(db, archive, binding):
    """Verify that the cursor's boundary event and its actual archived bytes are intact."""
    if not isinstance(binding, dict):
        raise StaleCursorError("stale continuation: missing anchor metadata")
    rid = binding.get("id")
    if not isinstance(rid, int) or not binding.get("eidh") or not binding.get("objh"):
        raise StaleCursorError("stale continuation: malformed anchor metadata")
    r = db.execute(
        "SELECT e.id, %s, o.rel, e.off, e.len "
        "FROM event e JOIN sess s ON s.id=e.sess JOIN obj o ON o.id=e.obj WHERE e.id=?" % BOUNDED_EID_SQL,
        (rid,),
    ).fetchone()
    if not r:
        raise StaleCursorError("stale continuation: anchor event no longer exists")
    _, eid, rel, off, length = r
    if (_short_sha(eid) != binding.get("eidh") or _short_sha(rel) != binding.get("objh")
            or off != binding.get("off") or length != binding.get("len")):
        raise StaleCursorError("stale continuation: anchor event archive reference changed")
    try:
        info = archive.object_info(rel, off, length)
    except ArchiveError as e:
        raise StaleCursorError("stale continuation: %s" % e)
    if (info["gen"] != binding.get("gen") or info["manifest_sha256"] != binding.get("msha")
            or info["stream_max_gen"] != binding.get("smg")):
        raise StaleCursorError("stale continuation: archive generation or checksum changed")
    return info


def ranked_corpus_token(db):
    """Use the maintained revision; old read-only indexes keep their honest hash.

    The caller must hold one read_snapshot through ranking and cursor creation.
    No reader migration, corpus scan or silently invented lineage occurs here.
    """
    try:
        token = query_revision(db)
    except QueryRevisionError as error:
        raise RetrievalError(str(error)) from error
    return fts_corpus_fingerprint(db) if token is None else token


def fts_corpus_fingerprint(db, chunk_bytes=FTS_FP_CHUNK_BYTES):
    """Content-sensitive, bounded-memory SHA-256 fingerprint of the FTS5 corpus.
    Streams existing FTS5 shadow tables (fts_config, fts_docsize, fts_data) plus
    fts/event cardinality in fixed batches and bounded column chunks without
    materializing whole event texts or whole tables in Python."""
    h = hashlib.sha256()
    # fts uses content=event: an unqualified FTS scan enumerates the content
    # table, including rows with no postings. Count that same table directly so
    # SQLite can use its native Count opcode instead of visiting every FTS row.
    fts_cnt, max_eid = db.execute(
        "SELECT (SELECT COUNT(*) FROM event), (SELECT COALESCE(MAX(id), 0) FROM event)"
    ).fetchone()
    h.update(("meta:%d:%d\n" % (int(fts_cnt), int(max_eid))).encode("ascii"))
    cap = max(1024, int(chunk_bytes))
    for tbl, col_id, col_val in (
        ("fts_config", "k", "v"),
        ("fts_docsize", "id", "sz"),
        ("fts_data", "id", "block"),
    ):
        h.update(("tbl:%s\n" % tbl).encode("ascii"))
        cur = db.execute(
            "SELECT %s, typeof(%s), "
            "CASE WHEN %s IS NULL THEN 0 ELSE length(CAST(%s AS BLOB)) END, "
            "CASE WHEN %s IS NULL OR length(CAST(%s AS BLOB)) > ? THEN NULL ELSE %s END "
            "FROM %s ORDER BY %s"
            % (col_id, col_val, col_val, col_val, col_val, col_val, col_val, tbl, col_id),
            (cap,),
        )
        try:
            while True:
                batch = cur.fetchmany(256)
                if not batch:
                    break
                for row_key, vtype, vlen, val in batch:
                    vlen = int(vlen or 0)
                    h.update(("%r:%s:%d:" % (row_key, vtype, vlen)).encode("utf-8"))
                    if vtype == "null" or vlen == 0:
                        h.update(b"\n")
                        continue
                    if val is not None:
                        raw = bytes(val) if isinstance(val, (bytes, bytearray, memoryview)) else str(val).encode("utf-8")
                        h.update(raw)
                    else:
                        off = 1
                        while off <= vlen:
                            part = db.execute(
                                "SELECT substr(CAST(%s AS BLOB), ?, ?) FROM %s WHERE %s=?" % (col_val, tbl, col_id),
                                (off, cap, row_key),
                            ).fetchone()
                            if not part or not part[0]:
                                break
                            b = bytes(part[0])
                            h.update(b)
                            off += len(b)
                    h.update(b"\n")
        finally:
            cur.close()
    return h.hexdigest()[:32]


def read_text_byte_range(db, row_id, byte_offset, max_bytes):
    """Read a UTF-8 codepoint-aligned byte slice of event.text directly from SQLite.
    Returns (text_chunk, byte_end, total_bytes)."""
    row = db.execute(
        "SELECT CASE WHEN text IS NULL THEN NULL ELSE substr(CAST(text AS BLOB), ?, ?) END, "
        "CASE WHEN text IS NULL THEN 0 ELSE length(CAST(text AS BLOB)) END "
        "FROM event WHERE id=?",
        (int(byte_offset) + 1, int(max_bytes), int(row_id)),
    ).fetchone()
    if not row or row[0] is None:
        return None, 0, 0
    raw = bytes(row[0])
    total = int(row[1])
    at_eof = (byte_offset + len(raw)) >= total
    trimmed = trim_utf8_boundary(raw, at_eof=at_eof)
    text = trimmed.decode("utf-8", "strict")
    return text, byte_offset + len(trimmed), total


def _norm_stream_chunk(raw_chunk, started, pending_space):
    """Incrementally normalize one UTF-8 chunk so concatenating outputs across arbitrary
    UTF-8-aligned chunk boundaries is character-for-character identical to norm(full_text)."""
    c = raw_chunk
    for a, b in NORM.items():
        if a in c:
            c = c.replace(a, b)
    c = c.lower()
    parts = c.split()
    if not parts:
        if started:
            pending_space = True
        return "", started, pending_space
    prefix = " " if (started and (pending_space or c[0].isspace())) else ""
    started = True
    pending_space = c[-1].isspace()
    return prefix + " ".join(parts), started, pending_space


def match_normalized_stream(db, row_id, text_bytes, nq, chunk_bytes=SAID_NORM_CHUNK_BYTES, excerpt_width=220):
    """Stream event.text in bounded UTF-8 chunks to test `nq in norm(full_text)` without
    materializing giant rows or missing matches across chunk/normalization boundaries.
    Returns (matched, excerpt_or_None, bytes_read)."""
    if not nq or text_bytes <= 0:
        return False, None, 0
    nq_len = len(nq)
    keep_tail = nq_len + excerpt_width
    chunk_size = max(4, int(chunk_bytes))
    started = False
    pending_space = False
    carry = ""
    emitted_total = 0
    off = 0
    bytes_read = 0
    while off < text_bytes:
        raw_chunk, end_off, _ = read_text_byte_range(db, row_id, off, chunk_size)
        if raw_chunk is None or end_off <= off:
            break
        bytes_read += (end_off - off)
        off = end_off
        piece, started, pending_space = _norm_stream_chunk(raw_chunk, started, pending_space)
        if not piece:
            continue
        window = carry + piece
        idx = window.find(nq)
        if idx >= 0:
            after_need = (idx + nq_len + excerpt_width) - len(window)
            while after_need > 0 and off < text_bytes:
                nxt, nxt_end, _ = read_text_byte_range(
                    db, row_id, off, min(chunk_size, max(512, after_need * 4))
                )
                if not nxt or nxt_end <= off:
                    break
                bytes_read += (nxt_end - off)
                off = nxt_end
                npiece, started, pending_space = _norm_stream_chunk(nxt, started, pending_space)
                if npiece:
                    window += npiece
                    after_need = (idx + nq_len + excerpt_width) - len(window)
            s_pos = max(0, idx - excerpt_width)
            e_pos = min(len(window), idx + nq_len + excerpt_width)
            had_before = (emitted_total > len(carry)) or (s_pos > 0)
            has_after = (e_pos < len(window)) or (off < text_bytes)
            excerpt = ("…" if had_before else "") + window[s_pos:e_pos] + ("…" if has_after else "")
            return True, excerpt, bytes_read
        emitted_total += len(piece)
        carry = window[-keep_tail:] if len(window) > keep_tail else window
    return False, None, bytes_read


def measure_json(obj, max_bytes=MAX_BYTES):
    """Pure JSON serialization preferring indent=1 when <= max_bytes, else compact.
    Returns (json_str, utf8_byte_len_with_newline)."""
    pretty = json.dumps(obj, indent=1, ensure_ascii=False, default=str)
    pb = utf8_len(pretty) + 1
    if pb <= max_bytes:
        return pretty, pb
    compact = json.dumps(obj, separators=(",", ":"), ensure_ascii=False, default=str)
    return compact, utf8_len(compact) + 1


def _finalize_envelope_bytes(obj, max_bytes):
    if isinstance(obj, dict) and isinstance(obj.get("envelope"), dict):
        obj["envelope"]["bytes"] = max_bytes
        s, nb = measure_json(obj, max_bytes)
        for _ in range(3):
            if obj["envelope"]["bytes"] == nb:
                break
            obj["envelope"]["bytes"] = nb
            s, nb = measure_json(obj, max_bytes)
        return s, nb
    return measure_json(obj, max_bytes)


def _bound_error_payload(code, message, max_bytes=MAX_BYTES, extra=None):
    code_cut, _ = truncate_utf8_str(str(code), min(128, max(8, max_bytes // 8)), suffix="…")
    err_str = str(message)
    if extra:
        cand = dict(extra)
        cand["code"] = code_cut
        cand["error"] = err_str
        s, nb = measure_json(cand, max_bytes)
        if nb <= max_bytes:
            return s, nb

    def build_err(txt):
        payload = {"code": code_cut, "error": txt, "error_truncated": True}
        return json.dumps(payload, separators=(",", ":"), ensure_ascii=False)

    rendered, _, _, rb = fit_string_budget(build_err, err_str, max_bytes, suffix="…")
    if rb <= max_bytes:
        return rendered, rb
    fb = json.dumps({"code": code_cut, "error": "error truncated", "error_truncated": True}, separators=(",", ":"))
    return fb, utf8_len(fb) + 1


def serialize_json_bounded(obj, max_bytes=MAX_BYTES):
    """Serialize JSON enforcing the hard <= max_bytes UTF-8 (including newline) and <= MAX_RECORDS
    ceilings without independently dropping records. Page packers own record removal and cursor
    recomputation; this serializer either serializes a compliant payload or emits a bounded error.
    Returns (json_str, utf8_byte_len_with_newline)."""
    if isinstance(obj, dict):
        for list_key in ("records", "hits"):
            lst = obj.get(list_key)
            if isinstance(lst, list) and len(lst) > MAX_RECORDS:
                return _bound_error_payload(
                    "envelope_error",
                    "response %s count %d exceeded max_records %d" % (list_key, len(lst), MAX_RECORDS),
                    max_bytes=max_bytes,
                    extra={"envelope_truncated": True},
                )

    s, nb = _finalize_envelope_bytes(obj, max_bytes)
    if nb <= max_bytes:
        return s, nb

    if isinstance(obj, dict) and "error" in obj and "records" not in obj and "hits" not in obj:
        return _bound_error_payload(obj.get("code", "error"), obj.get("error", ""), max_bytes=max_bytes)

    extra = {"envelope_truncated": True}
    if isinstance(obj, dict):
        for k in ("command", "archive_ref", "raw_cursor", "record_cursor"):
            if obj.get(k) is not None:
                extra[k] = obj[k]
    return _bound_error_payload(
        "envelope_error",
        "response exceeded %d-byte envelope (%d bytes)" % (max_bytes, nb),
        max_bytes=max_bytes,
        extra=extra,
    )


def bound_error_json(code, message, max_bytes=MAX_BYTES):
    """Serialize a JSON error object strictly <= max_bytes UTF-8."""
    s, _ = serialize_json_bounded({"error": str(message), "code": str(code)}, max_bytes)
    return s


def fit_string_budget(build_fn, full_str, max_bytes=MAX_BYTES, suffix=""):
    """Binary-search the longest UTF-8-aligned prefix of `full_str` such that
    `build_fn(prefix + suffix_if_cut)` encodes to <= max_bytes UTF-8 bytes (including trailing newline).
    Returns (rendered_str, prefix_str, was_cut, final_bytes)."""
    rendered = build_fn(full_str)
    rb = utf8_len(rendered) + 1
    if rb <= max_bytes:
        return rendered, full_str, False, rb
    raw = full_str.encode("utf-8")
    lo, hi = 0, max(0, len(raw) - 1)
    best_rendered = None
    best_prefix = ""
    best_bytes = max_bytes + 1
    while lo <= hi:
        mid = (lo + hi) // 2
        trimmed = trim_utf8_boundary(raw[:mid], at_eof=False)
        cand_prefix = trimmed.decode("utf-8", "strict")
        cand_text = cand_prefix + suffix
        cand_rendered = build_fn(cand_text)
        cb = utf8_len(cand_rendered) + 1
        if cb <= max_bytes:
            best_rendered = cand_rendered
            best_prefix = cand_prefix
            best_bytes = cb
            lo = mid + 1
        else:
            hi = mid - 1
    if best_rendered is None:
        empty_rendered = build_fn("")
        eb = utf8_len(empty_rendered) + 1
        return empty_rendered, "", True, eb
    return best_rendered, best_prefix, True, best_bytes


def enforce_text_envelope(text, max_bytes=MAX_BYTES, note="... [bounded to 32 KiB envelope]"):
    """Final safety guard guaranteeing rendered text output + trailing newline <= max_bytes UTF-8."""
    if utf8_len(text) + 1 <= max_bytes:
        return text
    suffix = "\n" + note
    cut, _ = truncate_utf8_str(text, max_bytes - 1, suffix=suffix)
    return cut


def make_gap(row, archive_ref):
    """Explicit gap descriptor for non-readable or capped events (never silent omission)."""
    cs = row["content_state"]
    if cs == "encrypted":
        return {
            "reason": "encrypted",
            "detail": "client persisted encrypted content only; raw record retained in archive",
            "archive_ref": archive_ref,
        }
    if cs == "unsupported":
        return {
            "reason": "unsupported",
            "kind": row["kind"],
            "detail": "unparsed record type retained raw in archive",
            "archive_ref": archive_ref,
        }
    if cs == "truncated":
        return {
            "reason": "truncated",
            "detail": "indexed text capped at ingest; full raw record retained in archive",
            "indexed_chars": row["text_chars"],
            "original_chars": row["text_len"],
            "raw_bytes": row["len"],
            "archive_ref": archive_ref,
        }
    return None


def _stream_json_text_field(write_fn, db, row_id, text_bytes):
    """Stream-write a JSON string value for a large event.text in bounded SQLite byte chunks."""
    write_fn(b'"')
    off = 0
    while off < text_bytes:
        chunk, end_off = _export_text_chunk(db, row_id, off, text_bytes, EXPORT_TEXT_CHUNK_BYTES)
        escaped = json.dumps(chunk, ensure_ascii=False)[1:-1].encode("utf-8")
        write_fn(escaped)
        off = end_off
    write_fn(b'"')


def _export_text_chunk(db, row_id, off, text_bytes, size):
    chunk, end_off, total = read_text_byte_range(db, row_id, off, size)
    if (not chunk or total != text_bytes or not off < end_off <= text_bytes
            or len(chunk.encode("utf-8")) != end_off - off
            or (end_off < text_bytes and end_off - off < min(size, text_bytes - off) - 3)):
        raise ExportError("incomplete indexed text stream; export not published")
    return chunk, end_off


def export_history(db, cfg, into_path, where_clauses, args, filter_desc, include_aliases=False):
    """Export one SQLite snapshot, including alias counts, metadata and all text chunks."""
    with read_snapshot(db):
        return _export_history(db, cfg, into_path, where_clauses, args, filter_desc, include_aliases)


def _export_history(db, cfg, into_path, where_clauses, args, filter_desc, include_aliases):
    """Stream all matching events to a new caller-owned private (0600) JSONL artifact.
    Verifies actual archive bytes of every referenced manifest range (and compressed .zst object)
    in bounded memory before writing. Refuses to overwrite any existing file atomically."""
    if not into_path:
        raise ExportError("--into output path is required")
    dst = os.path.abspath(os.path.expanduser(into_path))
    if os.path.lexists(dst):
        raise ExportError("refusing to overwrite existing output artifact: %s" % dst)
    parent = os.path.dirname(dst)
    if parent:
        os.makedirs(parent, exist_ok=True)

    archive = Archive(cfg.raw_dir, cfg.zstd, readonly=True)
    mail_columns = {r[1] for r in db.execute("PRAGMA table_info(sess)")} >= {"sender", "recipient"}
    tz = cfg.display_tz

    # Count excluded aliases explicitly so nothing is silently omitted
    excluded_aliases = 0
    base_where = list(where_clauses)
    base_args = list(args)
    if not include_aliases:
        alias_where = base_where + ["e.alias_of IS NOT NULL"]
        excluded_aliases = db.execute(
            "SELECT COUNT(*) FROM event e JOIN sess s ON s.id=e.sess WHERE %s" % " AND ".join(alias_where),
            base_args,
        ).fetchone()[0]
        base_where.append("e.alias_of IS NULL")

    where_sql = " AND ".join(base_where) if base_where else "1=1"
    selected_records = db.execute(
        "SELECT COUNT(*) FROM event e JOIN sess s ON s.id=e.sess WHERE %s" % where_sql,
        base_args,
    ).fetchone()[0]

    verified_objs = set()
    checked_generations = {}

    def verify_object(rel, off, length):
        try:
            info = archive.object_info(rel, off, length)
        except ArchiveError as e:
            raise ExportError("archive integrity check failed: %s" % e)
        verified_objs.add(rel)
        checked_generations.setdefault("%s/%s" % (info["client"], info["stream"]), set()).add(info["gen"])
        return archive_ref_from_info(info, off, length)

    eid_sql = "s.client || ':' || s.sid || ':' || e.native || ':' || e.block"
    eid_cache = {}

    def lookup_eid(rowid):
        if rowid is None:
            return None
        if rowid not in eid_cache:
            r = db.execute("SELECT %s FROM event e JOIN sess s ON s.id=e.sess WHERE e.id=?" % eid_sql,
                           (rowid,)).fetchone()
            eid_cache[rowid] = r[0] if r else None
        return eid_cache[rowid]

    tmp_name = ".%s.export.%s.tmp" % (os.path.basename(dst), secrets.token_hex(8))
    tmp_path = os.path.join(parent, tmp_name)
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    file_hash = hashlib.sha256()
    content_hash = hashlib.sha256()
    total_bytes = 0
    records = 0
    gaps = {"encrypted": 0, "truncated": 0, "unsupported": 0, "private_redacted": 0}
    started = int(time.time())

    try:
        with os.fdopen(fd, "wb") as f:
            fd = None

            def write_raw(b, is_content=False):
                nonlocal total_bytes
                f.write(b)
                file_hash.update(b)
                if is_content:
                    content_hash.update(b)
                total_bytes += len(b)

            header = {
                "record_type": "export_header",
                "version": 1,
                "category": "explicit_export",
                "created_ts": started,
                "filter": filter_desc,
                "include_aliases": bool(include_aliases),
                "excluded_aliases": excluded_aliases,
                "private_boundary": "index_redacted_never_indexed",
            }
            write_raw((json.dumps(header, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8"))

            last_key = None
            while True:
                key_sql = ""
                q_args = list(base_args)
                if last_key is not None:
                    key_sql = (
                        " AND (COALESCE(e.ts,0) > ? OR (COALESCE(e.ts,0) = ? AND ("
                        "e.obj > ? OR (e.obj = ? AND (e.off > ? OR (e.off = ? AND ("
                        "e.block > ? OR (e.block = ? AND e.id > ?))))))))"
                    )
                    kts, kobj, koff, kblk, kid = last_key
                    q_args.extend([kts, kts, kobj, kobj, koff, koff, kblk, kblk, kid])
                q_args.append(EXPORT_BATCH_SIZE)
                batch = db.execute(
                    "SELECT e.id, %s, e.ts, s.client, s.sid, e.lane, e.scope, e.role, e.kind, e.origin, "
                    "e.content_state, e.private, e.text_len, "
                    "CASE WHEN e.text IS NULL THEN 0 ELSE length(e.text) END, "
                    "CASE WHEN e.text IS NULL THEN 0 ELSE length(CAST(e.text AS BLOB)) END, "
                    "e.turn, e.tool, e.call_id, e.alias_of, e.relates_to, "
                    "o.rel, e.obj, e.off, e.len "
                    "FROM event e JOIN sess s ON s.id=e.sess JOIN obj o ON o.id=e.obj "
                    "WHERE %s%s "
                    "ORDER BY COALESCE(e.ts,0) ASC, e.obj ASC, e.off ASC, e.block ASC, e.id ASC LIMIT ?"
                    % (eid_sql, where_sql, key_sql),
                    q_args,
                ).fetchall()
                if not batch:
                    break
                for r in batch:
                    (rid, eid, ts, client, sid, lane, scope, role, kind, origin,
                     cs, priv, text_len, text_chars, text_bytes,
                     turn, tool, call_id, alias_of, relates_to,
                     rel, obj_id, off, length) = r
                    last_key = (ts or 0, obj_id, off, int(eid.rsplit(":", 1)[1]), rid)
                    aref = verify_object(rel, off, length)
                    row_info = {
                        "content_state": cs,
                        "kind": kind,
                        "text_chars": text_chars,
                        "text_len": text_len,
                        "len": length,
                    }
                    gap = make_gap(row_info, aref)
                    if cs in ("encrypted", "truncated", "unsupported"):
                        gaps[cs] += 1
                    if priv:
                        gaps["private_redacted"] += 1

                    # Build record without materializing huge text when text_bytes > EXPORT_TEXT_CHUNK_BYTES
                    rec = {
                        "record_type": "event",
                        "event_id": eid,
                        "ts_ms": ts,
                        "time": fmt_ts(ts, tz),
                        "client": client,
                        "session": sid,
                        "lane": lane,
                        "scope": scope,
                        "role": role,
                        "kind": kind,
                        "origin": origin,
                        "content_state": cs,
                        "private": bool(priv),
                        "private_redacted": bool(priv),
                        "text_len": text_len,
                        "text_bytes": text_bytes,
                        "turn": turn,
                        "tool": tool,
                        "call_id": call_id,
                        "alias_of": lookup_eid(alias_of),
                        "relates_to": lookup_eid(relates_to),
                        "archive_ref": aref,
                    }
                    if client == "mail" and mail_columns:
                        sender, recipient = db.execute(
                            "SELECT sender,recipient FROM sess WHERE client=? AND sid=?", (client, sid)).fetchone()
                        rec.update(sender=sender, recipient=recipient, provider=None)
                    if gap is not None:
                        rec["gap"] = gap

                    if cs in ("encrypted", "unsupported") or text_bytes == 0:
                        is_null = db.execute("SELECT text IS NULL FROM event WHERE id=?", (rid,)).fetchone()[0]
                        rec["text"] = None if is_null else ""
                        line = (json.dumps(rec, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
                        write_raw(line, is_content=True)
                    elif text_bytes <= EXPORT_TEXT_CHUNK_BYTES:
                        txt, end_off = _export_text_chunk(db, rid, 0, text_bytes, text_bytes)
                        if end_off != text_bytes:
                            raise ExportError("incomplete indexed text stream; export not published")
                        rec["text"] = txt
                        line = (json.dumps(rec, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
                        write_raw(line, is_content=True)
                    else:
                        prefix = json.dumps(rec, sort_keys=True, separators=(",", ":"), ensure_ascii=False)[:-1]
                        write_raw((prefix + ',"text":').encode("utf-8"), is_content=True)
                        _stream_json_text_field(lambda b: write_raw(b, is_content=True), db, rid, text_bytes)
                        write_raw(b"}\n", is_content=True)
                    records += 1

            omitted = selected_records - records
            if omitted != 0:
                raise ExportError("incomplete export: %d selected record(s) omitted; export not published" % omitted)
            gen_summary = {k: sorted(v) for k, v in sorted(checked_generations.items())}
            trailer = {
                "record_type": "export_trailer",
                "records": records,
                "excluded_aliases": excluded_aliases,
                "omitted": omitted,
                "gaps": gaps,
                "archive_objects_checked": len(verified_objs),
                "generations_checked": gen_summary,
                "content_sha256": content_hash.hexdigest(),
            }
            write_raw((json.dumps(trailer, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())

        # Atomic non-overwriting commit
        try:
            os.link(tmp_path, dst)
        except FileExistsError:
            raise ExportError("refusing to overwrite existing output artifact: %s" % dst)
        finally:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        os.chmod(dst, 0o600)
        if parent:
            fsync_dir(parent)
    except BaseException:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise

    return {
        "path": dst,
        "mode": "0600",
        "category": "explicit_export",
        "bytes": total_bytes,
        "sha256": file_hash.hexdigest(),
        "content_sha256": content_hash.hexdigest(),
        "records": records,
        "excluded_aliases": excluded_aliases,
        "omitted": omitted,
        "gaps": gaps,
        "archive_objects_checked": len(verified_objs),
        "streams_checked": len(checked_generations),
        "generations_checked": {k: sorted(v) for k, v in sorted(checked_generations.items())},
    }
