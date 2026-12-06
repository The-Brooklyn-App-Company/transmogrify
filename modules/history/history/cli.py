"""hist: bounded read-only queries and streamed export over history.db, plus ingest / verify / rebuild / snapshot."""

import argparse
import base64
import datetime
import hashlib
import json
import os
import re
import sqlite3
import sys
import tempfile
import time

from . import config as config_mod
from . import schema
from .archive import Archive, ArchiveError
from .retrieve import (
    BOUNDED_EID_SQL,
    MAX_BYTES,
    MAX_RECORDS,
    META_FIELD_MAX_BYTES,
    NORM,
    PREVIEW_CHARS,
    QUERY_FIELD_MAX_BYTES,
    SAID_NORM_SCAN_BYTES,
    SAID_NORM_SCAN_CANDIDATES,
    SQL_TEXT_CHUNK_BYTES,
    ExportError,
    RetrievalError,
    StaleCursorError,
    archive_ref_from_info,
    bound_error_json,
    bound_metadata_dict,
    bound_str,
    clamp_limit,
    decode_cursor,
    encode_cursor,
    enforce_text_envelope,
    export_history,
    fit_string_budget,
    ranked_corpus_token,
    make_anchor_binding,
    make_gap,
    make_record_cursor,
    match_normalized_stream,
    measure_json,
    norm,
    query_hash,
    read_text_byte_range,
    serialize_json_bounded,
    trim_utf8_boundary,
    truncate_utf8_str,
    utf8_len,
    verify_anchor_binding,
    verify_record_cursor,
)
from .util import fmt_ts, fsync_dir

EID = "s.client || ':' || s.sid || ':' || e.native || ':' || e.block"
COLS = ("e.id, %s, e.ts, s.client, e.lane, e.role, e.kind, e.origin, e.content_state, e.text, e.alias_of, "
        "s.sid, e.sess, e.scope, e.tool, e.turn" % EID)
KEYS = ("id", "event_id", "ts", "client", "lane", "role", "kind", "origin", "content_state", "text", "alias_of",
        "sid", "sess", "scope", "tool", "turn")

SQL_META_CHARS = META_FIELD_MAX_BYTES
SQL_SNIPPET_CHARS = 512


def _sql_col_cut(col, chars=SQL_META_CHARS):
    return "CASE WHEN %s IS NULL THEN NULL ELSE substr(%s, 1, %d) END" % (col, col, chars)


def _sql_col_bytes(col):
    return "CASE WHEN %s IS NULL THEN 0 ELSE length(CAST(%s AS BLOB)) END" % (col, col)


B_EID = BOUNDED_EID_SQL
B_EID_BYTES = (
    "(length(CAST(s.client AS BLOB)) + 1 + length(CAST(s.sid AS BLOB)) + 1 + "
    "length(CAST(e.native AS BLOB)) + 1 + length(CAST(e.block AS TEXT)))"
)

# Bounded SQL projection: never materializes huge e.text or display metadata into Python,
# while retaining exact original UTF-8 byte lengths for truncation/recovery metadata.
B_COLS = (
    "e.id, %s, e.ts, %s, %s, %s, %s, %s, %s, "
    "CASE WHEN e.text IS NULL THEN NULL ELSE substr(e.text, 1, %d) END, "
    "e.alias_of, %s, e.sess, %s, %s, %s, "
    "o.rel, e.obj, e.off, e.len, e.text_len, e.private, e.chash, e.block, "
    "CASE WHEN e.text IS NULL THEN 0 ELSE length(e.text) END, "
    "CASE WHEN e.text IS NULL THEN 0 ELSE length(CAST(e.text AS BLOB)) END, "
    "%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s"
    % (
        B_EID,
        _sql_col_cut("s.client"), _sql_col_cut("e.lane"), _sql_col_cut("e.role"),
        _sql_col_cut("e.kind"), _sql_col_cut("e.origin"), _sql_col_cut("e.content_state"),
        PREVIEW_CHARS,
        _sql_col_cut("s.sid"), _sql_col_cut("e.scope"), _sql_col_cut("e.tool"), _sql_col_cut("e.turn"),
        B_EID_BYTES,
        _sql_col_bytes("s.client"), _sql_col_bytes("e.lane"), _sql_col_bytes("e.role"),
        _sql_col_bytes("e.kind"), _sql_col_bytes("e.origin"), _sql_col_bytes("e.content_state"),
        _sql_col_bytes("s.sid"), _sql_col_bytes("e.scope"), _sql_col_bytes("e.tool"), _sql_col_bytes("e.turn"),
    )
)
B_KEYS = (
    "id", "event_id", "ts", "client", "lane", "role", "kind", "origin", "content_state",
    "text", "alias_of", "sid", "sess", "scope", "tool", "turn",
    "rel", "obj", "off", "len", "text_len", "private", "chash", "block",
    "text_chars", "text_bytes",
    "event_id_bytes", "client_bytes", "lane_bytes", "role_bytes", "kind_bytes",
    "origin_bytes", "content_state_bytes", "sid_bytes", "scope_bytes", "tool_bytes", "turn_bytes",
)

CHAT = "('text','enqueue','queued_command','queue_remove','agent_message','mail_note')"


def rowdict(r):
    return dict(zip(KEYS, r))


def browdict(r):
    return dict(zip(B_KEYS, r))


def one_line(text, n=160):
    t = re.sub(r"\s+", " ", text or "").strip()
    return t if len(t) <= n else t[: n - 1] + "…"


def parse_eid(eid):
    if not isinstance(eid, str) or ":" not in eid:
        raise RetrievalError("invalid event id: %s" % bound_str(str(eid), 128)[0])
    try:
        client, rest = eid.split(":", 1)
        rest, block = rest.rsplit(":", 1)
        parts = rest.split(":")
        if len(parts) < 2:
            raise ValueError("missing session/native parts")
        blk = int(block)
    except ValueError:
        raise RetrievalError("invalid event id: %s" % bound_str(eid, 128)[0])
    if len(parts) >= 3 and parts[-2] == "h":
        return client, ":".join(parts[:-2]), "h:" + parts[-1], blk
    return client, ":".join(parts[:-1]), parts[-1], blk


def day_bounds(day, tz):
    from zoneinfo import ZoneInfo
    try:
        d = datetime.datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=ZoneInfo(tz))
    except (ValueError, TypeError):
        raise RetrievalError("invalid date (expected YYYY-MM-DD): %s" % bound_str(str(day), 64)[0])
    a = int(d.timestamp() * 1000)
    return a, a + 86400 * 1000


def since_ms(s, tz):
    if not s:
        return None
    if re.match(r"^\d+[dh]$", s):
        n = int(s[:-1]) * (86400 if s.endswith("d") else 3600)
        return int((time.time() - n) * 1000)
    return day_bounds(s, tz)[0]


def _filter_params(a):
    """Canonical dict of filter arguments for cursor query-hash binding."""
    keys = ("client", "lane", "session", "role", "kind", "origin", "scope", "sender", "recipient",
            "since", "until", "aliases", "all", "thinking", "who", "timeline", "full", "with_unknown")
    return {k: getattr(a, k, None) for k in keys if hasattr(a, k)}


class Hist:
    def __init__(self, cfg, out=None):
        self.cfg = cfg
        self.out = out or sys.stdout
        self.tz = cfg.display_tz
        if not os.path.exists(cfg.db_path):
            raise SystemExit("no index at %s (run `hist ingest`)" % cfg.db_path)
        self.db = schema.connect(cfg.db_path, readonly=True)
        self.archive = Archive(cfg.raw_dir, cfg.zstd, readonly=True)
        self._info_cache = {}
        self._mail_columns = {r[1] for r in self.db.execute("PRAGMA table_info(sess)")} >= {"sender", "recipient"}

    def p(self, *a):
        print(*a, file=self.out)

    def _emit_json(self, obj):
        s, _ = serialize_json_bounded(obj, MAX_BYTES)
        self.p(s)

    def _obj_info(self, ev):
        key = (ev["rel"], ev["off"], ev["len"])
        if key not in self._info_cache:
            self._info_cache[key] = self.archive.object_info(ev["rel"], ev["off"], ev["len"])
        return self._info_cache[key]

    def _archive_meta(self, ev):
        """Return (archive_ref, info) or (unverified_ref, None) if archive unavailable or corrupt."""
        try:
            info = self._obj_info(ev)
            return archive_ref_from_info(info, ev["off"], ev["len"]), info
        except ArchiveError:
            return {"obj": ev["rel"], "off": ev["off"], "len": ev["len"], "verified": False}, None

    def filters(self, a, where, args, include_alias_default=False):
        if getattr(a, "client", None):
            where.append("s.client=?")
            args.append(a.client)
        if getattr(a, "lane", None):
            where.append("e.lane=?")
            args.append(a.lane)
        if getattr(a, "role", None):
            where.append("e.role=?")
            args.append(a.role)
        if getattr(a, "kind", None):
            where.append("e.kind=?")
            args.append(a.kind)
        if getattr(a, "origin", None):
            where.append("e.origin=?")
            args.append(a.origin)
        if getattr(a, "scope", None):
            where.append("e.scope=?")
            args.append(a.scope)
        for field in ("sender", "recipient"):
            value = getattr(a, field, None)
            if value:
                where.append("s.%s=?" % field if self._mail_columns else "0")
                if self._mail_columns:
                    args.append(value)
        s = since_ms(getattr(a, "since", None), self.tz)
        if s is not None:
            where.append("e.ts>=?")
            args.append(s)
        u = since_ms(getattr(a, "until", None), self.tz)
        if u is not None:
            where.append("e.ts<?")
            args.append(u)
        if not include_alias_default and not getattr(a, "aliases", False):
            where.append("e.alias_of IS NULL")

    def _mail_metadata(self, row):
        if not self._mail_columns or row["client"] != "mail":
            return {}
        sender, recipient, sender_bytes, recipient_bytes = self.db.execute(
            "SELECT substr(sender,1,512), substr(recipient,1,512), "
            "length(CAST(sender AS BLOB)), length(CAST(recipient AS BLOB)) FROM sess WHERE id=?",
            (row["sess"],)).fetchone()
        row["sender_bytes"], row["recipient_bytes"] = sender_bytes, recipient_bytes
        return {"sender": sender, "recipient": recipient, "provider": None}

    def fetch_bounded(self, ids):
        if not ids:
            return []
        q = ",".join("?" * len(ids))
        rows = self.db.execute(
            "SELECT %s FROM event e JOIN sess s ON s.id=e.sess JOIN obj o ON o.id=e.obj WHERE e.id IN (%s)"
            % (B_COLS, q),
            list(ids),
        ).fetchall()
        return [browdict(r) for r in rows]

    def alias_count(self, eid):
        return self.db.execute("SELECT COUNT(*) FROM event WHERE alias_of=?", (eid,)).fetchone()[0]

    @staticmethod
    def _row_orig_meta_bytes(r):
        return {
            "event_id": r.get("event_id_bytes"),
            "client": r.get("client_bytes"),
            "session": r.get("sid_bytes"),
            "lane": r.get("lane_bytes"),
            "scope": r.get("scope_bytes"),
            "role": r.get("role_bytes"),
            "kind": r.get("kind_bytes"),
            "origin": r.get("origin_bytes"),
            "content_state": r.get("content_state_bytes"),
            "tool": r.get("tool_bytes"),
            "turn": r.get("turn_bytes"),
            "sender": r.get("sender_bytes"),
            "recipient": r.get("recipient_bytes"),
        }

    def prev_line(self, ev):
        r = self.db.execute(
            "SELECT substr(e.role, 1, 128), substr(e.kind, 1, 128), substr(e.text, 1, 400) FROM event e "
            "WHERE e.sess=? AND e.ts<=? AND e.id<>? AND e.text IS NOT NULL "
            "AND e.kind IN ('text','enqueue','queued_command','agent_message') AND e.alias_of IS NULL "
            "ORDER BY e.ts DESC, e.id DESC LIMIT 1",
            (ev["sess"], ev["ts"] or 0, ev["id"]),
        ).fetchone()
        return r

    def _event_record_dict(self, r, full=False, preview_chars=220, full_budget=SQL_TEXT_CHUNK_BYTES):
        """Build a bounded JSON record dict for list commands without materializing giant rows."""
        aref, info = self._archive_meta(r)
        text_bytes = int(r["text_bytes"] or 0)
        text_truncated = False
        record_cursor = None
        raw_cursor = None
        if r["content_state"] in ("encrypted", "unsupported") or r["text"] is None:
            text_val = None
        elif full:
            want = min(text_bytes, max(64, int(full_budget)))
            chunk, end_off, total_b = read_text_byte_range(self.db, r["id"], 0, want)
            text_val = chunk
            if end_off < total_b:
                text_truncated = True
                if info is not None:
                    record_cursor = make_record_cursor("show", r, info, end_off)
        else:
            text_val = one_line(r["text"], preview_chars)
            if text_bytes > utf8_len(text_val or "") or r["text_chars"] > len(text_val or ""):
                text_truncated = True
                if info is not None:
                    record_cursor = make_record_cursor("show", r, info, 0)
        if info is not None and r["content_state"] in ("truncated", "encrypted", "unsupported"):
            raw_cursor = make_record_cursor("trace", r, info, 0)
        meta_fields = {
            "event_id": r["event_id"],
            "time": fmt_ts(r["ts"], self.tz),
            "ts_ms": r["ts"],
            "client": r["client"],
            "session": r["sid"],
            "lane": r["lane"],
            "scope": r["scope"],
            "role": r["role"],
            "kind": r["kind"],
            "origin": r["origin"],
            "content_state": r["content_state"],
            "private": bool(r["private"]),
        }
        meta_fields.update(self._mail_metadata(r))
        item, trunc_meta = bound_metadata_dict(
            meta_fields,
            field_limits={"event_id": 512, "session": 512},
            default_limit=256,
            original_bytes=self._row_orig_meta_bytes(r),
        )
        item["text"] = text_val
        item["text_len"] = r["text_len"]
        item["text_bytes"] = text_bytes
        item["text_truncated"] = text_truncated
        item["archive_ref"] = aref
        if trunc_meta:
            item["truncated_metadata"] = trunc_meta
            if raw_cursor is None and info is not None:
                raw_cursor = make_record_cursor("trace", r, info, 0)
        if record_cursor:
            item["record_cursor"] = record_cursor
        if raw_cursor:
            item["raw_cursor"] = raw_cursor
        gap = make_gap(r, aref)
        if gap:
            item["gap"] = gap
        return item

    def _shrink_single_item_json(self, build_envelope, item, row, info, text_field="text"):
        """If even a single record overflows MAX_BYTES, shrink its text on UTF-8 boundaries and attach continuation.
        If non-text metadata alone still exceeds MAX_BYTES, return an explicit bounded reference."""
        orig = item.get(text_field)
        placeholder_cur = make_record_cursor("show", row, info, int(row["text_bytes"] or 0)) if info else None
        if isinstance(orig, str):
            def make_with(txt):
                it = dict(item)
                it[text_field] = txt
                it["text_truncated"] = True
                if placeholder_cur:
                    it["record_cursor"] = placeholder_cur
                s, _ = measure_json(build_envelope([it]), MAX_BYTES)
                return s

            _, prefix, was_cut, final_b = fit_string_budget(make_with, orig, MAX_BYTES)
            if final_b <= MAX_BYTES:
                it = dict(item)
                it[text_field] = prefix
                if was_cut or utf8_len(prefix) < int(row["text_bytes"] or 0):
                    it["text_truncated"] = True
                    if info is not None:
                        bo = utf8_len(prefix) if text_field == "text" and row.get("_is_raw_prefix") else 0
                        it["record_cursor"] = make_record_cursor("show", row, info, bo)
                return build_envelope([it])

        # Fallback explicit bounded reference when metadata alone could not fit
        aref, info2 = self._archive_meta(row)
        info_use = info or info2
        ref_item = {
            "event_id": bound_str(row["event_id"], 256)[0],
            "content_state": row["content_state"],
            "origin": row["origin"],
            "private": bool(row["private"]),
            "text_truncated": True,
            "incomplete": True,
            "incomplete_reason": "metadata_exceeded_envelope",
            "archive_ref": aref,
        }
        if item.get("truncated_metadata"):
            ref_item["truncated_metadata"] = item["truncated_metadata"]
        if info_use is not None:
            ref_item["record_cursor"] = make_record_cursor("show", row, info_use, 0)
            ref_item["raw_cursor"] = make_record_cursor("trace", row, info_use, 0)
        return build_envelope([ref_item])

    def _pack_json_page(self, rows, item_fn, envelope_fn, full=False):
        """Pack up to min(len(rows), MAX_RECORDS) items into <= MAX_BYTES JSON envelope.
        Returns (accepted_rows, accepted_items, stopped_early)."""
        rows = rows[:MAX_RECORDS]
        accepted_rows = []
        accepted_items = []
        stopped_early = False
        for i, r in enumerate(rows):
            it = item_fn(r)
            if full:
                r["_is_raw_prefix"] = True
            cand_rows = accepted_rows + [r]
            cand_items = accepted_items + [it]
            env = envelope_fn(cand_rows, cand_items, i + 1 < len(rows))
            _, nbytes = measure_json(env, MAX_BYTES)
            if nbytes <= MAX_BYTES:
                accepted_rows = cand_rows
                accepted_items = cand_items
            elif i == 0:
                _, info = self._archive_meta(r)
                env_shrunk = self._shrink_single_item_json(
                    lambda its: envelope_fn([r], its, len(rows) > 1), it, r, info,
                    text_field=(
                        "text" if isinstance(it.get("text"), str)
                        else ("snippet" if isinstance(it.get("snippet"), str) else "excerpt")
                    ),
                )
                key = "records" if "records" in env_shrunk else "hits"
                accepted_rows = [r]
                accepted_items = list(env_shrunk[key])
                if len(rows) > 1:
                    stopped_early = True
                break
            else:
                stopped_early = True
                break
        return accepted_rows, accepted_items, stopped_early

    # ---- recent ----------------------------------------------------------------
    def recent(self, a):
        limit, clamped = clamp_limit(a.limit, default=20)
        direction = a.direction or "older"
        where, args = [], []
        self.filters(a, where, args)
        if a.session:
            sess_id, client, sid = self.resolve_sid(a.session)
            parts = [sess_id] + [r[0] for r in self.db.execute(
                "SELECT s2.id FROM sess s1 "
                "JOIN sess s2 ON s2.client=s1.client AND s2.parent_sid=s1.sid AND s2.parent_kind='continuation' "
                "WHERE s1.id=? ORDER BY s2.first_ts",
                (sess_id,))]
            where.append("e.sess IN (%s)" % ",".join("?" * len(parts)))
            args.extend(parts)
        if not a.all:
            where.append("e.content_state<>'unsupported' AND e.kind NOT IN ('session_meta','instructions')")
            if not a.thinking:
                where.append("e.kind NOT IN ('thinking','reasoning')")

        qh = query_hash("recent", dict(_filter_params(a), direction=direction))
        if a.cursor:
            cur = decode_cursor(a.cursor, expected_kind="recent", expected_qhash=qh)
            verify_anchor_binding(self.db, self.archive, cur.get("anc"))
            kts, kid = cur["key"]
            if direction == "older":
                where.append("(COALESCE(e.ts,0) < ? OR (COALESCE(e.ts,0) = ? AND e.id < ?))")
            else:
                where.append("(COALESCE(e.ts,0) > ? OR (COALESCE(e.ts,0) = ? AND e.id > ?))")
            args.extend([kts, kts, kid])

        order = "COALESCE(e.ts,0) DESC, e.id DESC" if direction == "older" else "COALESCE(e.ts,0) ASC, e.id ASC"
        where_sql = (" WHERE " + " AND ".join(where)) if where else ""
        sql = ("SELECT %s FROM event e JOIN sess s ON s.id=e.sess JOIN obj o ON o.id=e.obj%s "
               "ORDER BY %s LIMIT ?" % (B_COLS, where_sql, order))
        fetched = [browdict(r) for r in self.db.execute(sql, args + [limit + 1]).fetchall()]
        has_more_sql = len(fetched) > limit
        cands = fetched[:limit]

        def make_next_cur(last_row):
            return encode_cursor({
                "k": "recent",
                "qh": qh,
                "key": [last_row["ts"] or 0, last_row["id"]],
                "anc": make_anchor_binding(self.archive, last_row),
            })

        if a.json:
            def build_env(acc_rows, acc_items, more_in_batch):
                has_more = has_more_sql or more_in_batch
                nc = make_next_cur(acc_rows[-1]) if (has_more and acc_rows) else None
                return {
                    "command": "recent",
                    "direction": direction,
                    "records": acc_items,
                    "next_cursor": nc,
                    "has_more": bool(has_more),
                    "envelope": {
                        "max_records": MAX_RECORDS,
                        "max_bytes": MAX_BYTES,
                        "records": len(acc_items),
                        "bytes": MAX_BYTES,
                        "limit_clamped": clamped,
                    },
                }

            acc_rows, acc_items, stopped = self._pack_json_page(
                cands, lambda r: self._event_record_dict(r, full=a.full), build_env, full=a.full
            )
            env = build_env(acc_rows, acc_items, stopped)
            self._emit_json(env)
            return 0

        # Text mode bounded to MAX_BYTES
        lines = []
        acc_rows = []
        stopped = False
        header = "recent (%s, limit=%d%s)" % (direction, limit, " [clamped to 50]" if clamped else "")
        for i, r in enumerate(cands):
            body = self._format_list_body(r, full=a.full)
            lane_disp = bound_str(r["lane"] or "-", 128, original_bytes=r.get("lane_bytes") if r["lane"] else None)[0]
            eid_disp = bound_str(r["event_id"], 256, original_bytes=r.get("event_id_bytes"))[0]
            entry = "%s  %s  lane=%s  %-18s %s%s\n  %s" % (
                fmt_ts(r["ts"], self.tz),
                bound_str(r["client"] or "", 64, original_bytes=r.get("client_bytes"))[0], lane_disp,
                ("%s/%s" % (r["role"], r["kind"]))[:18],
                ("(%s) " % r["origin"]) if r["role"] in ("user", "queue") else "",
                body, eid_disp,
            )
            has_more = has_more_sql or (i + 1 < len(cands))
            footer = self._cursor_footer(next_cur=make_next_cur(r) if has_more else None)
            cand_out = "\n".join([header] + lines + [entry] + ([footer] if footer else []))
            if utf8_len(cand_out) + 1 <= MAX_BYTES:
                lines.append(entry)
                acc_rows.append(r)
            elif i == 0:
                _, info = self._archive_meta(r)
                rcur = make_record_cursor("show", r, info, 0) if info else None
                footer = self._cursor_footer(
                    next_cur=make_next_cur(r) if (has_more_sql or len(cands) > 1) else None,
                    rec_cur=rcur,
                )
                prefix_line = "%s  %s  lane=%s  %-18s " % (
                    fmt_ts(r["ts"], self.tz), bound_str(r["client"] or "", 64)[0], lane_disp,
                    ("%s/%s" % (r["role"], r["kind"]))[:18],
                )
                suffix_line = "\n  %s" % eid_disp
                rendered, _, _, _ = fit_string_budget(
                    lambda t: "\n".join([header, prefix_line + t + suffix_line] + ([footer] if footer else [])),
                    body, MAX_BYTES, suffix="… [truncated; use hist show]",
                )
                self.p(enforce_text_envelope(rendered, MAX_BYTES))
                return 0
            else:
                stopped = True
                break
        has_more = has_more_sql or stopped
        footer = self._cursor_footer(next_cur=make_next_cur(acc_rows[-1]) if (has_more and acc_rows) else None)
        out = "\n".join([header] + lines + ([footer] if footer else []))
        self.p(enforce_text_envelope(out, MAX_BYTES))
        return 0

    def _format_list_body(self, r, full=False, preview_chars=220):
        if r["content_state"] == "encrypted":
            return "[encrypted]"
        if r["content_state"] == "unsupported":
            return "[unsupported:%s]" % r["kind"]
        if full and r["kind"] in ("text", "enqueue", "queued_command", "agent_message", "mail_note"):
            chunk, end_off, total_b = read_text_byte_range(self.db, r["id"], 0, min(int(r["text_bytes"] or 0), SQL_TEXT_CHUNK_BYTES))
            if chunk is None:
                return ""
            return chunk + ("… [truncated; use hist show]" if end_off < total_b else "")
        return one_line(r["text"], preview_chars)

    @staticmethod
    def _cursor_footer(prev_cur=None, next_cur=None, rec_cur=None):
        parts = []
        if prev_cur:
            parts.append("prev_cursor: %s" % prev_cur)
        if next_cur:
            parts.append("next_cursor: %s" % next_cur)
        if rec_cur:
            parts.append("record_cursor: %s" % rec_cur)
        return "\n".join(parts)

    # ---- said ------------------------------------------------------------------
    def said(self, a):
        t0 = time.perf_counter()
        limit, clamped = clamp_limit(a.limit, default=20)
        q = a.quote
        q_disp, q_trunc = bound_str(q, QUERY_FIELD_MAX_BYTES)
        where, args = [], []
        self.filters(a, where, args)
        extra = (" AND " + " AND ".join(where)) if where else ""
        qh = query_hash("said", dict(_filter_params(a), quote=q))
        cursor_key = None
        cursor_mode = None
        if getattr(a, "cursor", None):
            cur = decode_cursor(a.cursor, expected_kind="said", expected_qhash=qh)
            verify_anchor_binding(self.db, self.archive, cur.get("anc"))
            cursor_key = cur["key"]
            cursor_mode = cur.get("m")

        allowed_origins = ("human", "unknown") if a.who == "human" else ("human", "unknown", "agent")
        ql = q.lower()
        qlen = len(q)
        mode = "exact"
        totals = {"human": 0, "unknown": 0, "agent": 0}
        hidden = 0
        flat = []
        has_more_rows = False
        scan_incomplete = False
        incomplete_reason = None
        candidates_scanned = 0
        last_scanned = None

        if len(q) >= 3 and cursor_mode != "normalized":
            fq = '"' + q.replace('"', '""') + '"'
            # Count per origin in SQL without transferring full e.text or giant origin
            cnt_sql = (
                "SELECT CASE WHEN e.origin IN ('human','agent','unknown') THEN e.origin ELSE substr(e.origin, 1, 64) END, "
                "COUNT(*) FROM tri JOIN event e ON e.id=tri.rowid JOIN sess s ON s.id=e.sess "
                "WHERE tri MATCH ? AND instr(lower(e.text), ?) > 0%s GROUP BY 1" % extra
            )
            for orig, cnt in self.db.execute(cnt_sql, [fq, ql] + args).fetchall():
                totals[orig] = cnt
            if a.who == "human":
                hidden = totals.get("agent", 0)
            if sum(totals.values()) > 0:
                key_sql = ""
                k_args = []
                if cursor_key is not None:
                    key_sql = " AND (COALESCE(e.ts,0) > ? OR (COALESCE(e.ts,0) = ? AND e.id > ?))"
                    k_args = [cursor_key[0], cursor_key[0], cursor_key[1]]
                orig_ph = ",".join("?" * len(allowed_origins))
                win_sql = (
                    "SELECT %s, CASE WHEN instr(lower(e.text), ?) > 0 THEN "
                    "substr(e.text, MAX(1, instr(lower(e.text), ?) - 220), ? + 440) "
                    "ELSE substr(e.text, 1, 512) END "
                    "FROM tri JOIN event e ON e.id=tri.rowid JOIN sess s ON s.id=e.sess JOIN obj o ON o.id=e.obj "
                    "WHERE tri MATCH ? AND instr(lower(e.text), ?) > 0 AND e.origin IN (%s)%s%s "
                    "ORDER BY COALESCE(e.ts,0) ASC, e.id ASC LIMIT ?"
                    % (B_COLS, orig_ph, extra, key_sql)
                )
                qargs = [ql, ql, min(qlen, 1024), fq, ql] + list(allowed_origins) + args + k_args + [limit + 1]
                fetched = []
                for r in self.db.execute(win_sql, qargs).fetchall():
                    d = browdict(r[: len(B_KEYS)])
                    d["excerpt_win"] = r[len(B_KEYS)]
                    fetched.append(d)
                has_more_rows = len(fetched) > limit
                flat = fetched[:limit]
                last_scanned = flat[-1] if flat else None

        if cursor_mode == "normalized" or sum(totals.values()) == 0:
            mode = "normalized"
            nq = norm(q)
            words = re.findall(r"\w+", nq)
            if words:
                uniq_words = list(dict.fromkeys(words))
                fts_words = uniq_words if len(uniq_words) <= 16 else (uniq_words[:8] + uniq_words[-8:])
                fq = " ".join('"%s"' % w for w in fts_words)
                key_sql = ""
                k_args = []
                if cursor_key is not None:
                    key_sql = " AND (COALESCE(e.ts,0) > ? OR (COALESCE(e.ts,0) = ? AND e.id > ?))"
                    k_args = [cursor_key[0], cursor_key[0], cursor_key[1]]
                sql = (
                    "SELECT %s "
                    "FROM fts JOIN event e ON e.id=fts.rowid JOIN sess s ON s.id=e.sess JOIN obj o ON o.id=e.obj "
                    "WHERE fts MATCH ? AND e.kind IN %s%s%s ORDER BY COALESCE(e.ts,0) ASC, e.id ASC LIMIT ?"
                    % (B_COLS, CHAT, extra, key_sql)
                )
                cand_rows = self.db.execute(
                    sql, [fq] + args + k_args + [SAID_NORM_SCAN_CANDIDATES + 1]
                ).fetchall()
                bytes_scanned = 0
                for idx, r in enumerate(cand_rows):
                    if len(flat) >= limit:
                        has_more_rows = True
                        break
                    if idx >= SAID_NORM_SCAN_CANDIDATES or (
                        candidates_scanned > 0 and bytes_scanned >= SAID_NORM_SCAN_BYTES
                    ):
                        scan_incomplete = True
                        incomplete_reason = "scan_budget_exhausted"
                        break
                    d = browdict(r)
                    matched, excerpt_win, b_read = match_normalized_stream(
                        self.db, d["id"], int(d["text_bytes"] or 0), nq
                    )
                    candidates_scanned += 1
                    bytes_scanned += b_read
                    last_scanned = d
                    if matched:
                        orig = d["origin"]
                        totals[orig] = totals.get(orig, 0) + 1
                        if orig in allowed_origins:
                            d["excerpt_win"] = excerpt_win
                            flat.append(d)
                        elif a.who == "human" and orig == "agent":
                            hidden += 1

        ms = (time.perf_counter() - t0) * 1000
        if a.who == "human":
            order = [("human", "human"), ("unknown", "unknown origin (not proven human)")]
        else:
            order = [("human", "human"), ("unknown", "unknown origin"), ("agent", "agent")]

        def make_next_cur(anchor_row):
            return encode_cursor({
                "k": "said",
                "qh": qh,
                "m": mode,
                "key": [anchor_row["ts"] or 0, anchor_row["id"]],
                "anc": make_anchor_binding(self.archive, anchor_row),
            })

        if a.json:
            def build_env(acc_rows, acc_items, more_in_batch):
                has_more = has_more_rows or more_in_batch or scan_incomplete
                if more_in_batch and acc_rows:
                    anchor = acc_rows[-1]
                elif has_more_rows or scan_incomplete:
                    anchor = last_scanned or (acc_rows[-1] if acc_rows else None)
                else:
                    anchor = None
                nc = make_next_cur(anchor) if (has_more and anchor is not None) else None
                env = {
                    "query": q_disp,
                    "mode": mode,
                    "ms": round(ms, 1),
                    "hits": acc_items,
                    "hidden_agent": hidden,
                    "next_cursor": nc,
                    "has_more": bool(has_more),
                    "incomplete": bool(scan_incomplete),
                    "scan_incomplete": bool(scan_incomplete),
                    "envelope": {
                        "max_records": MAX_RECORDS,
                        "max_bytes": MAX_BYTES,
                        "records": len(acc_items),
                        "bytes": MAX_BYTES,
                        "limit_clamped": clamped,
                    },
                }
                if q_trunc:
                    env["query_truncated"] = q_trunc
                if scan_incomplete:
                    env["incomplete_reason"] = incomplete_reason
                    env["candidates_scanned"] = candidates_scanned
                return env

            acc_rows, acc_items, stopped = self._pack_json_page(
                flat, lambda h: self._said_json(h, q), build_env, full=False
            )
            env = build_env(acc_rows, acc_items, stopped)
            self._emit_json(env)
            return 0 if (acc_items or scan_incomplete) else 1

        total = sum(totals.get(k, 0) for k, _ in order)
        incomp_note = (
            "; scan incomplete (%d candidates scanned; continue with --cursor)" % candidates_scanned
            if scan_incomplete else ""
        )
        lines = ["%d match(es) [%s, %.1f ms]%s%s" % (
            total, mode, ms,
            ("; %d agent-origin match(es) hidden" % hidden) if hidden else "",
            incomp_note,
        )]
        emitted_rows = []
        emitted_blocks = []
        stopped = False
        reserve_footer = 700
        sec_overhead = sum(utf8_len("\n== %s: %d" % (label, totals.get(k, len(flat)))) + 1 for k, label in order)
        budget_used = utf8_len(lines[0]) + 1 + sec_overhead
        for h in flat:
            blk = self._said_format(h, q)
            blk_b = utf8_len(blk) + 1
            if budget_used + blk_b + reserve_footer > MAX_BYTES:
                if not emitted_rows:
                    blk, _ = truncate_utf8_str(blk, max(128, MAX_BYTES - budget_used - reserve_footer - 1))
                    emitted_rows.append(h)
                    emitted_blocks.append((h, blk))
                stopped = True
                break
            emitted_rows.append(h)
            emitted_blocks.append((h, blk))
            budget_used += blk_b
        for k, label in order:
            g = [blk for h, blk in emitted_blocks if h["origin"] == k]
            if not g and totals.get(k, 0) == 0:
                continue
            lines.append("\n== %s: %d" % (label, totals.get(k, len(g))))
            lines.extend(g)
        if has_more_rows or stopped or scan_incomplete:
            anchor = emitted_rows[-1] if (stopped and emitted_rows) else (
                last_scanned or (emitted_rows[-1] if emitted_rows else None)
            )
            if anchor is not None:
                lines.append(self._cursor_footer(next_cur=make_next_cur(anchor)))
        self.p(enforce_text_envelope("\n".join(lines), MAX_BYTES))
        return 0 if (total or scan_incomplete) else 1

    def _excerpt(self, text, q, width=220):
        t = text or ""
        i = t.lower().find(q.lower())
        if i < 0:
            nq = norm(q)
            i = t.lower().find(nq) if nq else -1
        if i < 0:
            return one_line(t, width * 2)
        s = max(0, i - width)
        e = min(len(t), i + min(len(q), 400) + width)
        return ("…" if s else "") + re.sub(r"\s+", " ", t[s:e]) + ("…" if e < len(t) else "")

    def _said_format(self, h, q):
        n = self.alias_count(h["id"])
        out = [
            "%s  %s  lane=%s  %s/%s  origin=%s" % (
                fmt_ts(h["ts"], self.tz),
                bound_str(h["client"] or "", 64, original_bytes=h.get("client_bytes"))[0],
                bound_str(h["lane"] or "-", 128, original_bytes=h.get("lane_bytes") if h["lane"] else None)[0],
                bound_str(h["role"] or "", 64, original_bytes=h.get("role_bytes"))[0],
                bound_str(h["kind"] or "", 64, original_bytes=h.get("kind_bytes"))[0],
                bound_str(h["origin"] or "", 64, original_bytes=h.get("origin_bytes"))[0]),
            "  event %s%s" % (bound_str(h["event_id"], 256, original_bytes=h.get("event_id_bytes"))[0],
                              ("  (+%d replay alias%s)" % (n, "es" if n > 1 else "")) if n else ""),
        ]
        pv = self.prev_line(h)
        if pv:
            out.append("  before: [%s] %s" % (bound_str(pv[0] or "", 64)[0], one_line(pv[2], 200)))
        out.append("  said:   %s" % self._excerpt(h.get("excerpt_win") or h["text"], q))
        return "\n".join(out)

    def _said_json(self, h, q):
        pv = self.prev_line(h)
        aref, info = self._archive_meta(h)
        meta_fields = {
            "event_id": h["event_id"],
            "time": fmt_ts(h["ts"], self.tz),
            "ts_ms": h["ts"],
            "client": h["client"],
            "lane": h["lane"],
            "session": h["sid"],
            "role": h["role"],
            "kind": h["kind"],
            "origin": h["origin"],
            "content_state": h["content_state"],
            "private": bool(h["private"]),
            "before": one_line(pv[2], 300) if pv else None,
            "replay_aliases": self.alias_count(h["id"]),
        }
        meta_fields.update(self._mail_metadata(h))
        item, trunc_meta = bound_metadata_dict(
            meta_fields,
            field_limits={"event_id": 512, "session": 512, "before": 1024},
            default_limit=256,
            original_bytes=self._row_orig_meta_bytes(h),
        )
        item["excerpt"] = self._excerpt(h.get("excerpt_win") or h["text"], q)
        item["archive_ref"] = aref
        if trunc_meta:
            item["truncated_metadata"] = trunc_meta
            if info is not None:
                item["raw_cursor"] = make_record_cursor("trace", h, info, 0)
        return item

    # ---- search --------------------------------------------------------------
    def _fetch_bounded_snippets(self, match_expr, ids):
        """Fetch SQL-bounded FTS5 snippets (<= SQL_SNIPPET_CHARS + 1 chars) and true original
        UTF-8 byte lengths ONLY for the returned page rowids, never transferring giant tokens
        into Python."""
        if not ids or not match_expr:
            return {}, {}
        ph = ",".join("?" * len(ids))
        sql = (
            "WITH raw_s AS MATERIALIZED ("
            "SELECT fts.rowid AS id, snippet(fts, 0, char(1), char(2), '…', 14) AS raw_snip "
            "FROM fts WHERE fts MATCH ? AND fts.rowid IN (%s)) "
            "SELECT id, "
            "CASE "
            "WHEN raw_snip IS NULL THEN NULL "
            "WHEN length(raw_snip) <= %d THEN replace(replace(raw_snip, char(1), '['), char(2), ']') "
            "WHEN instr(raw_snip, char(1)) > 120 THEN "
            "'…' || replace(replace(substr(raw_snip, instr(raw_snip, char(1)) - 120, %d), char(1), '['), char(2), ']') "
            "ELSE replace(replace(substr(raw_snip, 1, %d), char(1), '['), char(2), ']') "
            "END, "
            "CASE WHEN raw_snip IS NULL THEN 0 ELSE length(CAST(raw_snip AS BLOB)) END "
            "FROM raw_s"
            % (ph, SQL_SNIPPET_CHARS, SQL_SNIPPET_CHARS, SQL_SNIPPET_CHARS)
        )
        snips = {}
        snip_bytes = {}
        for rid, snip, sb in self.db.execute(sql, [match_expr] + list(ids)).fetchall():
            snips[rid] = snip
            snip_bytes[rid] = int(sb or 0)
        return snips, snip_bytes

    def search(self, a):
        # The token, cursor validation, ranked rows, snippets, projections and
        # continuation belong to one SQLite snapshot. Archive files keep their
        # existing independent checks; this does not settle their read-stability gap.
        with schema.read_snapshot(self.db):
            return self._search(a)

    def _search(self, a):
        t0 = time.perf_counter()
        limit, clamped = clamp_limit(a.limit, default=20)
        where, args = [], []
        self.filters(a, where, args)
        extra = (" AND " + " AND ".join(where)) if where else ""
        qh = query_hash("search", dict(_filter_params(a), terms=a.terms))

        # Revision includes index lineage; legacy read-only indexes use a full hash.
        corpus_fp = None if a.timeline else ranked_corpus_token(self.db)

        cur_key = None
        if getattr(a, "cursor", None):
            cur = decode_cursor(a.cursor, expected_kind="search", expected_qhash=qh)
            verify_anchor_binding(self.db, self.archive, cur.get("anc"))
            if not a.timeline:
                if cur.get("fp") != corpus_fp:
                    raise StaleCursorError("stale continuation: search index corpus changed; restart search")
            cur_key = cur["key"]

        def run_query(match_expr):
            if a.timeline:
                k_sql = ""
                k_args = []
                if cur_key is not None:
                    k_sql = " AND (COALESCE(e.ts,0) > ? OR (COALESCE(e.ts,0) = ? AND e.id > ?))"
                    k_args = [cur_key[0], cur_key[0], cur_key[1]]
                sql = (
                    "SELECT e.id, COALESCE(e.ts,0) AS ord FROM fts "
                    "JOIN event e ON e.id=fts.rowid JOIN sess s ON s.id=e.sess "
                    "WHERE fts MATCH ?%s%s ORDER BY COALESCE(e.ts,0) ASC, e.id ASC LIMIT ?"
                    % (extra, k_sql)
                )
                return self.db.execute(sql, [match_expr] + args + k_args + [limit + 1]).fetchall()
            k_sql = ""
            k_args = []
            if cur_key is not None:
                k_sql = " WHERE (r > ? OR (r = ? AND id > ?))"
                k_args = [cur_key[0], cur_key[0], cur_key[1]]
            sql = (
                "WITH ranked AS ("
                "SELECT e.id AS id, bm25(fts) AS r "
                "FROM fts JOIN event e ON e.id=fts.rowid JOIN sess s ON s.id=e.sess "
                "WHERE fts MATCH ?%s) "
                "SELECT id, r FROM ranked%s ORDER BY r ASC, id ASC LIMIT ?"
                % (extra, k_sql)
            )
            return self.db.execute(sql, [match_expr] + args + k_args + [limit + 1]).fetchall()

        used_expr = a.terms
        try:
            rows = run_query(used_expr)
        except sqlite3.OperationalError:
            terms_clean = [w.replace('"', "") for w in a.terms.split()]
            safe = " ".join('"%s"' % w for w in terms_clean if w)
            used_expr = safe
            try:
                rows = run_query(safe) if safe else []
            except sqlite3.OperationalError:
                rows = []

        has_more_sql = len(rows) > limit
        rows = rows[:limit]
        row_ids = [r[0] for r in rows]
        snips, snip_bytes = self._fetch_bounded_snippets(used_expr, row_ids)
        ms = (time.perf_counter() - t0) * 1000
        evs = {e["id"]: e for e in self.fetch_bounded(row_ids)}
        ranks = {r[0]: r[1] for r in rows}
        ordered_evs = [evs[r[0]] for r in rows if r[0] in evs]
        q_disp, q_trunc = bound_str(a.terms, QUERY_FIELD_MAX_BYTES)

        def make_next_cur(last_ev):
            key = [last_ev["ts"] or 0, last_ev["id"]] if a.timeline else [ranks[last_ev["id"]], last_ev["id"]]
            c = {
                "k": "search",
                "qh": qh,
                "key": key,
                "anc": make_anchor_binding(self.archive, last_ev),
            }
            if not a.timeline:
                c["fp"] = corpus_fp
            return encode_cursor(c)

        if a.json:
            def hit_item(e):
                aref, info = self._archive_meta(e)
                text_val = None
                text_truncated = False
                rec_cur = None
                if a.full:
                    tb = int(e["text_bytes"] or 0)
                    chunk, end_off, total_b = read_text_byte_range(self.db, e["id"], 0, min(tb, SQL_TEXT_CHUNK_BYTES))
                    text_val = chunk
                    if end_off < total_b:
                        text_truncated = True
                        if info is not None:
                            rec_cur = make_record_cursor("show", e, info, end_off)
                elif int(e["text_bytes"] or 0) > 300:
                    text_truncated = True
                    if info is not None:
                        rec_cur = make_record_cursor("show", e, info, 0)
                meta_fields = {
                    "event_id": e["event_id"],
                    "time": fmt_ts(e["ts"], self.tz),
                    "ts_ms": e["ts"],
                    "client": e["client"],
                    "session": e["sid"],
                    "lane": e["lane"],
                    "role": e["role"],
                    "kind": e["kind"],
                    "origin": e["origin"],
                    "content_state": e["content_state"],
                    "private": bool(e["private"]),
                }
                meta_fields.update(self._mail_metadata(e))
                d, trunc_meta = bound_metadata_dict(
                    meta_fields,
                    field_limits={"event_id": 512, "session": 512},
                    default_limit=256,
                    original_bytes=self._row_orig_meta_bytes(e),
                )
                snip_disp = one_line(snips.get(e["id"]), 300)
                orig_snip_b = int(snip_bytes.get(e["id"], 0))
                if orig_snip_b > utf8_len(snip_disp):
                    d["snippet_truncated"] = True
                    d["snippet_original_bytes"] = orig_snip_b
                    if not a.full:
                        text_truncated = True
                        if rec_cur is None and info is not None:
                            rec_cur = make_record_cursor("show", e, info, 0)
                d["snippet"] = snip_disp
                d["text"] = text_val
                d["text_bytes"] = int(e["text_bytes"] or 0)
                d["text_truncated"] = text_truncated
                d["archive_ref"] = aref
                if trunc_meta:
                    d["truncated_metadata"] = trunc_meta
                    if info is not None:
                        d["raw_cursor"] = make_record_cursor("trace", e, info, 0)
                if rec_cur:
                    d["record_cursor"] = rec_cur
                return d

            def build_env(acc_rows, acc_items, more_in_batch):
                has_more = has_more_sql or more_in_batch
                nc = make_next_cur(acc_rows[-1]) if (has_more and acc_rows) else None
                env = {
                    "query": q_disp,
                    "ms": round(ms, 1),
                    "hits": acc_items,
                    "next_cursor": nc,
                    "has_more": bool(has_more),
                    "envelope": {
                        "max_records": MAX_RECORDS,
                        "max_bytes": MAX_BYTES,
                        "records": len(acc_items),
                        "bytes": MAX_BYTES,
                        "limit_clamped": clamped,
                    },
                }
                if q_trunc:
                    env["query_truncated"] = q_trunc
                return env

            acc_rows, acc_items, stopped = self._pack_json_page(ordered_evs, hit_item, build_env, full=a.full)
            env = build_env(acc_rows, acc_items, stopped)
            self._emit_json(env)
            return 0 if acc_items else 1

        header = "%d hit(s) [%.1f ms]" % (len(ordered_evs), ms)
        if a.timeline:
            def render_timeline(prefix_evs, more_after, single_line_override=None, rec_cur=None):
                hdr = "%d hit(s) [%.1f ms]" % (len(prefix_evs), ms)
                out_lines = [hdr]
                by = {}
                for ev in prefix_evs:
                    by.setdefault((ev["client"], ev["sid"]), []).append(ev)
                for (client, sid), es in sorted(by.items(), key=lambda kv: (kv[1][0]["ts"] or 0, kv[1][0]["id"])):
                    sh = "\n%s %s  lane=%s  %s .. %s" % (
                        bound_str(client or "", 64, original_bytes=es[0].get("client_bytes"))[0],
                        bound_str(sid or "", 256, original_bytes=es[0].get("sid_bytes"))[0],
                        bound_str(es[0]["lane"] or "-", 128,
                                  original_bytes=es[0].get("lane_bytes") if es[0]["lane"] else None)[0],
                        fmt_ts(es[0]["ts"], self.tz), fmt_ts(es[-1]["ts"], self.tz),
                    )
                    out_lines.append(sh)
                    for ev in es:
                        if single_line_override is not None:
                            out_lines.append(single_line_override)
                        else:
                            out_lines.append("  %s  %-9s %-12s %s" % (
                                fmt_ts(ev["ts"], self.tz)[11:19],
                                bound_str(ev["role"] or "", 64, original_bytes=ev.get("role_bytes"))[0],
                                bound_str(ev["kind"] or "", 64, original_bytes=ev.get("kind_bytes"))[0],
                                one_line(snips.get(ev["id"]), 140),
                            ))
                footer = self._cursor_footer(
                    next_cur=make_next_cur(prefix_evs[-1]) if (more_after and prefix_evs) else None,
                    rec_cur=rec_cur,
                )
                if footer:
                    out_lines.append(footer)
                return "\n".join(out_lines)

            if not ordered_evs:
                self.p(enforce_text_envelope(header, MAX_BYTES))
                return 1

            best_out = None
            for i in range(len(ordered_evs)):
                cand_prefix = ordered_evs[: i + 1]
                more_after = has_more_sql or (i + 1 < len(ordered_evs))
                cand_out = render_timeline(cand_prefix, more_after)
                if utf8_len(cand_out) + 1 <= MAX_BYTES:
                    best_out = cand_out
                elif i == 0:
                    ev0 = ordered_evs[0]
                    _, info = self._archive_meta(ev0)
                    rcur = make_record_cursor("show", ev0, info, 0) if info else None
                    ln0 = "  %s  %-9s %-12s %s" % (
                        fmt_ts(ev0["ts"], self.tz)[11:19],
                        bound_str(ev0["role"] or "", 64, original_bytes=ev0.get("role_bytes"))[0],
                        bound_str(ev0["kind"] or "", 64, original_bytes=ev0.get("kind_bytes"))[0],
                        one_line(snips.get(ev0["id"]), 140),
                    )
                    best_out, _, _, _ = fit_string_budget(
                        lambda t: render_timeline(
                            [ev0], has_more_sql or len(ordered_evs) > 1,
                            single_line_override=t, rec_cur=rcur,
                        ),
                        ln0, MAX_BYTES, suffix="… [truncated; use hist show]",
                    )
                    break
                else:
                    break
            self.p(enforce_text_envelope(best_out, MAX_BYTES))
            return 0

        lines = [header]
        acc_evs = []
        stopped = False
        reserve = 600
        used = utf8_len(header) + 1
        for i, e in enumerate(ordered_evs):
            head_ln = "%s  %s  %-12s %s/%s  %s" % (
                bound_str(e["event_id"], 256, original_bytes=e.get("event_id_bytes"))[0],
                fmt_ts(e["ts"], self.tz)[:16],
                bound_str(e["lane"] or "-", 128, original_bytes=e.get("lane_bytes") if e["lane"] else None)[0],
                bound_str(e["role"] or "", 64, original_bytes=e.get("role_bytes"))[0],
                bound_str(e["kind"] or "", 64, original_bytes=e.get("kind_bytes"))[0],
                one_line(snips.get(e["id"]), 140))
            if a.full:
                body = self._format_list_body(e, full=True)
                entry = head_ln + "\n" + body + "\n" + ("-" * 40)
            else:
                entry = head_ln
            eb = utf8_len(entry) + 1
            if used + eb + reserve <= MAX_BYTES:
                lines.append(entry)
                used += eb
                acc_evs.append(e)
            elif i == 0:
                _, info = self._archive_meta(e)
                rcur = make_record_cursor("show", e, info, 0) if info else None
                footer = self._cursor_footer(
                    next_cur=make_next_cur(e) if (has_more_sql or len(ordered_evs) > 1) else None,
                    rec_cur=rcur,
                )
                if a.full:
                    rendered, _, _, _ = fit_string_budget(
                        lambda t: "\n".join([header, head_ln, t, "-" * 40] + ([footer] if footer else [])),
                        body, MAX_BYTES, suffix="… [truncated; use hist show]",
                    )
                else:
                    rendered, _, _, _ = fit_string_budget(
                        lambda t: "\n".join([header, t] + ([footer] if footer else [])),
                        head_ln, MAX_BYTES, suffix="… [truncated; use hist show]",
                    )
                self.p(enforce_text_envelope(rendered, MAX_BYTES))
                return 0
            else:
                stopped = True
                break
        if (has_more_sql or stopped) and acc_evs:
            lines.append(self._cursor_footer(next_cur=make_next_cur(acc_evs[-1])))
        self.p(enforce_text_envelope("\n".join(lines), MAX_BYTES))
        return 0 if ordered_evs else 1

    # ---- thread -----------------------------------------------------------------
    def resolve_sid(self, sid):
        rows = self.db.execute(
            "SELECT id, %s, %s, CASE WHEN sid=? THEN 1 ELSE 0 END "
            "FROM sess WHERE sid=? OR (length(?)>0 AND substr(sid, 1, length(?))=?) LIMIT 5"
            % (_sql_col_cut("client"), _sql_col_cut("sid")),
            (sid, sid, sid, sid, sid),
        ).fetchall()
        exact = [r[:3] for r in rows if r[3]]
        if exact:
            return exact[0]
        if len(rows) == 1:
            return rows[0][:3]
        bases = set(r[2].split("_")[0] for r in rows)
        if len(bases) == 1:                      # a thread plus its continuation segments
            base = [r[:3] for r in rows if r[2] == bases.pop()]
            if base:
                return base[0]
        if not rows:
            raise SystemExit("no session matches %s" % sid)
        raise SystemExit("ambiguous session prefix %s: %s" % (sid, ", ".join(r[2] for r in rows)))

    @staticmethod
    def _thread_key(r):
        return [r["ts"] or 0, r["obj"], r["off"], r["block"], r["id"]]

    @staticmethod
    def _thread_key_cmp(op):
        if op == ">":
            return ("(COALESCE(e.ts,0) > ? OR (COALESCE(e.ts,0) = ? AND ("
                    "e.obj > ? OR (e.obj = ? AND (e.off > ? OR (e.off = ? AND ("
                    "e.block > ? OR (e.block = ? AND e.id > ?))))))))")
        return ("(COALESCE(e.ts,0) < ? OR (COALESCE(e.ts,0) = ? AND ("
                "e.obj < ? OR (e.obj = ? AND (e.off < ? OR (e.off = ? AND ("
                "e.block < ? OR (e.block = ? AND e.id < ?))))))))")

    @staticmethod
    def _thread_key_args(k):
        kts, kobj, koff, kblk, kid = k
        return [kts, kts, kobj, kobj, koff, koff, kblk, kblk, kid]

    def thread(self, a):
        sess_id, client, sid = self.resolve_sid(a.session)
        srow = self.db.execute(
            "SELECT %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s FROM sess WHERE id=?"
            % (
                _sql_col_cut("lane"), _sql_col_cut("scope"), _sql_col_cut("title"),
                _sql_col_cut("parent_sid"), _sql_col_cut("parent_kind"),
                _sql_col_bytes("client"), _sql_col_bytes("sid"),
                _sql_col_bytes("lane"), _sql_col_bytes("scope"), _sql_col_bytes("title"),
                _sql_col_bytes("parent_sid"), _sql_col_bytes("parent_kind"),
            ),
            (sess_id,),
        ).fetchone()
        parts = [sess_id] + [r[0] for r in self.db.execute(
            "SELECT s2.id FROM sess s1 "
            "JOIN sess s2 ON s2.client=s1.client AND s2.parent_sid=s1.sid AND s2.parent_kind='continuation' "
            "WHERE s1.id=? ORDER BY s2.first_ts",
            (sess_id,),
        )]
        where = ["e.sess IN (%s)" % ",".join("?" * len(parts))]
        args = list(parts)
        self.filters(a, where, args, include_alias_default=True)
        if not a.all:
            where.append("e.content_state<>'unsupported' AND e.kind NOT IN ('session_meta','instructions')")
            if not a.aliases:
                where.append("e.alias_of IS NULL")
            if not a.thinking:
                where.append("e.kind NOT IN ('thinking','reasoning')")

        limit, clamped = clamp_limit(a.n, default=20 if a.around else 40)
        where_sql = " AND ".join(where)
        asc = "COALESCE(e.ts,0) ASC, e.obj ASC, e.off ASC, e.block ASC, e.id ASC"
        desc = "COALESCE(e.ts,0) DESC, e.obj DESC, e.off DESC, e.block DESC, e.id DESC"
        base_select = "SELECT %s FROM event e JOIN sess s ON s.id=e.sess JOIN obj o ON o.id=e.obj WHERE %s" % (B_COLS, where_sql)
        qh = query_hash("thread", dict(_filter_params(a), client_sid="%s:%s" % (client, sid)))

        has_prev_sql = False
        has_next_sql = False
        anchor_eid = None
        mode = "tail"

        if a.cursor:
            cur = decode_cursor(a.cursor, expected_kind="thread", expected_qhash=qh)
            verify_anchor_binding(self.db, self.archive, cur.get("anc"))
            direction = a.direction or cur.get("dir") or "forward"
            k = cur["key"]
            if direction == "backward":
                mode = "backward"
                sql = "%s AND %s ORDER BY %s LIMIT ?" % (base_select, self._thread_key_cmp("<"), desc)
                fetched = [browdict(r) for r in self.db.execute(sql, args + self._thread_key_args(k) + [limit + 1]).fetchall()]
                has_prev_sql = len(fetched) > limit
                has_next_sql = True
                cands = fetched[:limit]  # newest-first; will reverse after byte packing
            else:
                mode = "forward"
                sql = "%s AND %s ORDER BY %s LIMIT ?" % (base_select, self._thread_key_cmp(">"), asc)
                fetched = [browdict(r) for r in self.db.execute(sql, args + self._thread_key_args(k) + [limit + 1]).fetchall()]
                has_next_sql = len(fetched) > limit
                has_prev_sql = True
                cands = fetched[:limit]  # oldest-first
        elif a.around:
            mode = "around"
            anchor_eid = a.around
            ac, asid, anative, ablock = parse_eid(a.around)
            arow = self.db.execute(
                "%s AND s.client=? AND s.sid=? AND e.native=? AND e.block=?" % base_select,
                args + [ac, asid, anative, ablock],
            ).fetchone()
            if not arow:
                raise SystemExit("event %s not in this view of the session" % a.around)
            anchor = browdict(arow)
            ak = self._thread_key(anchor)
            # Symmetric bounded window <= MAX_RECORDS centered on anchor
            half_before = min(limit, (MAX_RECORDS - 1) // 2)
            half_after = min(limit, MAX_RECORDS - 1 - half_before)
            bef = [browdict(r) for r in self.db.execute(
                "%s AND %s ORDER BY %s LIMIT ?" % (base_select, self._thread_key_cmp("<"), desc),
                args + self._thread_key_args(ak) + [half_before + 1],
            ).fetchall()]
            aft = [browdict(r) for r in self.db.execute(
                "%s AND %s ORDER BY %s LIMIT ?" % (base_select, self._thread_key_cmp(">"), asc),
                args + self._thread_key_args(ak) + [half_after + 1],
            ).fetchall()]
            has_prev_sql = len(bef) > half_before
            has_next_sql = len(aft) > half_after
            bef = bef[:half_before]
            aft = aft[:half_after]
            cands = (anchor, bef, aft)
        else:
            mode = "tail"
            sql = "%s ORDER BY %s LIMIT ?" % (base_select, desc)
            fetched = [browdict(r) for r in self.db.execute(sql, args + [limit + 1]).fetchall()]
            has_prev_sql = len(fetched) > limit
            has_next_sql = False
            cands = fetched[:limit]  # newest-first; will reverse after byte packing

        def make_cur(row, direction):
            return encode_cursor({
                "k": "thread",
                "qh": qh,
                "dir": direction,
                "key": self._thread_key(row),
                "anc": make_anchor_binding(self.archive, row),
            })

        session_meta_raw = {
            "client": client,
            "session": sid,
            "continuations": len(parts) - 1,
            "lane": srow[0],
            "scope": srow[1],
            "title": srow[2],
            "parent_sid": srow[3],
            "parent_kind": srow[4],
        }
        session_meta_orig_bytes = {
            "client": srow[5],
            "session": srow[6],
            "lane": srow[7],
            "scope": srow[8],
            "title": srow[9],
            "parent_sid": srow[10],
            "parent_kind": srow[11],
        }
        session_meta, sess_trunc = bound_metadata_dict(
            session_meta_raw,
            field_limits={"session": 512, "title": 512, "parent_sid": 512},
            default_limit=256,
            original_bytes=session_meta_orig_bytes,
        )
        if sess_trunc:
            session_meta["truncated_metadata"] = sess_trunc
        anchor_eid_disp = bound_str(anchor_eid, 512)[0] if anchor_eid else None

        if a.json:
            def build_env(ordered_rows, ordered_items, hp, hn):
                pc = make_cur(ordered_rows[0], "backward") if (hp and ordered_rows) else None
                nc = make_cur(ordered_rows[-1], "forward") if (hn and ordered_rows) else None
                return {
                    "command": "thread",
                    "mode": mode,
                    "session": session_meta,
                    "around": anchor_eid_disp,
                    "records": ordered_items,
                    "prev_cursor": pc,
                    "next_cursor": nc,
                    "has_prev": bool(hp),
                    "has_next": bool(hn),
                    "envelope": {
                        "max_records": MAX_RECORDS,
                        "max_bytes": MAX_BYTES,
                        "records": len(ordered_items),
                        "bytes": MAX_BYTES,
                        "limit_clamped": clamped,
                    },
                }

            if mode == "around":
                anchor, bef, aft = cands
                a_item = self._event_record_dict(anchor, full=a.full)
                if a.full:
                    anchor["_is_raw_prefix"] = True
                # Fit anchor first
                env0 = build_env([anchor], [a_item], bool(bef) or has_prev_sql, bool(aft) or has_next_sql)
                if measure_json(env0, MAX_BYTES)[1] > MAX_BYTES:
                    _, info = self._archive_meta(anchor)
                    env0 = self._shrink_single_item_json(
                        lambda its: build_env([anchor], its, bool(bef) or has_prev_sql, bool(aft) or has_next_sql),
                        a_item, anchor, info, text_field="text",
                    )
                    a_item = env0["records"][0]
                left_r, left_i = [], []
                right_r, right_i = [], []
                bi, ai = 0, 0
                hp, hn = has_prev_sql, has_next_sql
                while (bi < len(bef) or ai < len(aft)) and (1 + len(left_r) + len(right_r) < MAX_RECORDS):
                    progressed = False
                    if bi < len(bef):
                        r = bef[bi]
                        it = self._event_record_dict(r, full=a.full)
                        cand_r = list(reversed(left_r + [r])) + [anchor] + right_r
                        cand_i = list(reversed(left_i + [it])) + [a_item] + right_i
                        cand_env = build_env(cand_r, cand_i, hp or (bi + 1 < len(bef)), hn or (ai < len(aft)))
                        if measure_json(cand_env, MAX_BYTES)[1] <= MAX_BYTES:
                            left_r.append(r)
                            left_i.append(it)
                            bi += 1
                            progressed = True
                        else:
                            hp = True
                            bi = len(bef)
                    if ai < len(aft) and (1 + len(left_r) + len(right_r) < MAX_RECORDS):
                        r = aft[ai]
                        it = self._event_record_dict(r, full=a.full)
                        cand_r = list(reversed(left_r)) + [anchor] + right_r + [r]
                        cand_i = list(reversed(left_i)) + [a_item] + right_i + [it]
                        cand_env = build_env(cand_r, cand_i, hp or (bi < len(bef)), hn or (ai + 1 < len(aft)))
                        if measure_json(cand_env, MAX_BYTES)[1] <= MAX_BYTES:
                            right_r.append(r)
                            right_i.append(it)
                            ai += 1
                            progressed = True
                        else:
                            hn = True
                            ai = len(aft)
                    if not progressed:
                        break
                ord_r = list(reversed(left_r)) + [anchor] + right_r
                ord_i = list(reversed(left_i)) + [a_item] + right_i
                env = build_env(ord_r, ord_i, hp, hn)
            elif mode in ("tail", "backward"):
                # Pack newest-first, then reverse into chronological order
                def wrap_rev(acc_r, acc_i, more_older):
                    return build_env(list(reversed(acc_r)), list(reversed(acc_i)), has_prev_sql or more_older, has_next_sql)
                acc_r, acc_i, stopped = self._pack_json_page(
                    cands, lambda r: self._event_record_dict(r, full=a.full), wrap_rev, full=a.full
                )
                env = wrap_rev(acc_r, acc_i, stopped)
            else:
                def wrap_fwd(acc_r, acc_i, more_newer):
                    return build_env(acc_r, acc_i, has_prev_sql, has_next_sql or more_newer)
                acc_r, acc_i, stopped = self._pack_json_page(
                    cands, lambda r: self._event_record_dict(r, full=a.full), wrap_fwd, full=a.full
                )
                env = wrap_fwd(acc_r, acc_i, stopped)

            self._emit_json(env)
            return 0

        # Text mode (bounded <= MAX_BYTES)
        header = "%s %s%s  lane=%s scope=%s%s%s" % (
            session_meta["client"], session_meta["session"],
            ("  (+%d continuation file%s)" % (len(parts) - 1, "s" if len(parts) > 2 else "")) if len(parts) > 1 else "",
            session_meta["lane"] or "-", session_meta["scope"] or "-",
            ("  title=%s" % session_meta["title"]) if session_meta["title"] else "",
            ("  %s of %s" % (session_meta["parent_kind"], session_meta["parent_sid"])) if session_meta["parent_sid"] else "",
        )

        def fmt_row(r):
            mark = ">>" if anchor_eid and r["event_id"] == anchor_eid else "  "
            tag = r["role"] if r["kind"] in ("text",) else "%s/%s" % (r["role"], r["kind"])
            body = self._format_list_body(r, full=a.full)
            return "%s %s  %-22s %s%s" % (
                mark, fmt_ts(r["ts"], self.tz)[11:19], tag[:22],
                ("(%s) " % r["origin"]) if r["role"] in ("user", "queue") else "",
                body,
            )

        reserve = 1100
        used = utf8_len(header) + 1
        hp, hn = has_prev_sql, has_next_sql
        if mode == "around":
            anchor, bef, aft = cands
            a_ln = fmt_row(anchor)
            if used + utf8_len(a_ln) + 1 + reserve > MAX_BYTES:
                a_ln, _ = truncate_utf8_str(a_ln, max(128, MAX_BYTES - used - reserve - 1), suffix="… [use hist show]")
            used += utf8_len(a_ln) + 1
            left_r, left_l = [], []
            right_r, right_l = [], []
            bi, ai = 0, 0
            while (bi < len(bef) or ai < len(aft)) and (1 + len(left_r) + len(right_r) < MAX_RECORDS):
                progressed = False
                if bi < len(bef):
                    ln = fmt_row(bef[bi])
                    if used + utf8_len(ln) + 1 + reserve <= MAX_BYTES:
                        left_r.append(bef[bi])
                        left_l.append(ln)
                        used += utf8_len(ln) + 1
                        bi += 1
                        progressed = True
                    else:
                        hp = True
                        bi = len(bef)
                if ai < len(aft) and (1 + len(left_r) + len(right_r) < MAX_RECORDS):
                    ln = fmt_row(aft[ai])
                    if used + utf8_len(ln) + 1 + reserve <= MAX_BYTES:
                        right_r.append(aft[ai])
                        right_l.append(ln)
                        used += utf8_len(ln) + 1
                        ai += 1
                        progressed = True
                    else:
                        hn = True
                        ai = len(aft)
                if not progressed:
                    break
            ord_r = list(reversed(left_r)) + [anchor] + right_r
            ord_l = list(reversed(left_l)) + [a_ln] + right_l
        else:
            acc_r, acc_l = [], []
            for i, r in enumerate(cands):
                ln = fmt_row(r)
                lb = utf8_len(ln) + 1
                if used + lb + reserve <= MAX_BYTES:
                    acc_r.append(r)
                    acc_l.append(ln)
                    used += lb
                elif i == 0:
                    ln, _ = truncate_utf8_str(ln, max(128, MAX_BYTES - used - reserve - 1), suffix="… [use hist show]")
                    acc_r.append(r)
                    acc_l.append(ln)
                    if len(cands) > 1:
                        if mode in ("tail", "backward"):
                            hp = True
                        else:
                            hn = True
                    break
                else:
                    if mode in ("tail", "backward"):
                        hp = True
                    else:
                        hn = True
                    break
            if mode in ("tail", "backward"):
                ord_r = list(reversed(acc_r))
                ord_l = list(reversed(acc_l))
            else:
                ord_r = acc_r
                ord_l = acc_l

        footer = self._cursor_footer(
            prev_cur=make_cur(ord_r[0], "backward") if (hp and ord_r) else None,
            next_cur=make_cur(ord_r[-1], "forward") if (hn and ord_r) else None,
        )
        out = "\n".join([header] + ord_l + ([footer] if footer else []))
        self.p(enforce_text_envelope(out, MAX_BYTES))
        return 0

    # ---- show / trace -------------------------------------------------------------
    def _lookup_bounded(self, eid):
        client, sid, native, block = parse_eid(eid)
        r = self.db.execute(
            "SELECT %s, %s, %s, %s, %s, e.relates_to, (e.text IS NULL) "
            "FROM event e JOIN sess s ON s.id=e.sess JOIN obj o ON o.id=e.obj "
            "WHERE s.client=? AND s.sid=? AND e.native=? AND e.block=?"
            % (
                B_COLS,
                _sql_col_cut("e.call_id"), _sql_col_bytes("e.call_id"),
                _sql_col_cut("e.parent"), _sql_col_bytes("e.parent"),
            ),
            (client, sid, native, block),
        ).fetchone()
        if not r:
            raise SystemExit("no event %s" % eid)
        d = browdict(r[: len(B_KEYS)])
        (d["call_id"], d["call_id_bytes"], d["parent"], d["parent_bytes"],
         d["relates_to"], d["text_is_null"]) = r[len(B_KEYS):]
        return d

    def _eid_of_with_bytes(self, rowid):
        if rowid is None:
            return None, None
        r = self.db.execute(
            "SELECT %s, %s FROM event e JOIN sess s ON s.id=e.sess WHERE e.id=?" % (B_EID, B_EID_BYTES),
            (rowid,),
        ).fetchone()
        return (r[0], int(r[1] or 0)) if r else (None, None)

    def eid_of(self, rowid):
        return self._eid_of_with_bytes(rowid)[0]

    def show(self, a):
        d = self._lookup_bounded(a.event)
        mail_metadata = self._mail_metadata(d)
        if getattr(a, "cursor", None):
            cur = decode_cursor(a.cursor, expected_kind="show")
            info, byte_offset = verify_record_cursor(self.archive, d, cur, "show")
        else:
            info = self.archive.object_info(d["rel"], d["off"], d["len"])
            byte_offset = int(a.byte_offset or 0)
            if byte_offset < 0 or byte_offset > int(d["text_bytes"] or 0):
                raise StaleCursorError("byte offset %d out of bounds 0..%d" % (byte_offset, int(d["text_bytes"] or 0)))

        aref = archive_ref_from_info(info, d["off"], d["len"])
        alias_eid, alias_bytes = self._eid_of_with_bytes(d["alias_of"])
        rel_eid, rel_bytes = self._eid_of_with_bytes(d["relates_to"])
        orig_meta_bytes = self._row_orig_meta_bytes(d)
        orig_meta_bytes["call_id"] = d.get("call_id_bytes")
        if alias_bytes is not None:
            orig_meta_bytes["alias_of"] = alias_bytes
        if rel_bytes is not None:
            orig_meta_bytes["relates_to"] = rel_bytes
        meta = {
            "event_id": d["event_id"],
            "time": fmt_ts(d["ts"], self.tz),
            "client": d["client"],
            "session": d["sid"],
            "lane": d["lane"],
            "scope": d["scope"],
            "role": d["role"],
            "kind": d["kind"],
            "origin": d["origin"],
            "content_state": d["content_state"],
            "turn": d["turn"],
            "tool": d["tool"],
            "call_id": d["call_id"],
            "text_len": d["text_len"],
            "text_bytes": int(d["text_bytes"] or 0),
            "private": bool(d["private"]),
            "alias_of": alias_eid,
            "relates_to": rel_eid,
            "archive": "%s@%d+%d" % (d["rel"], d["off"], d["len"]),
            "archive_ref": aref,
        }
        meta.update(mail_metadata)
        if d["call_id"]:
            rel = self.db.execute(
                "SELECT %s, %s FROM event e0 "
                "JOIN event e ON e.sess=e0.sess AND e.call_id=e0.call_id AND e.id<>e0.id "
                "JOIN sess s ON s.id=e.sess "
                "WHERE e0.id=? LIMIT 3" % (B_EID, B_EID_BYTES),
                (d["id"],),
            ).fetchall()
            meta["call_partners"] = [x[0] for x in rel]
            orig_meta_bytes["call_partners"] = [int(x[1] or 0) for x in rel]

        gap = make_gap(d, aref)
        if gap:
            meta["gap"] = gap
        if d["content_state"] in ("truncated", "encrypted", "unsupported"):
            meta["raw_cursor"] = make_record_cursor("trace", d, info, 0)

        meta, trunc_meta = bound_metadata_dict(
            meta,
            field_limits={"archive": 1024, "event_id": 512, "session": 512, "call_partners": 512},
            default_limit=META_FIELD_MAX_BYTES,
            original_bytes=orig_meta_bytes,
        )
        if trunc_meta:
            meta["truncated_metadata"] = trunc_meta
            if not meta.get("raw_cursor"):
                meta["raw_cursor"] = make_record_cursor("trace", d, info, 0)

        def build_show_header_lines():
            lines_h = []
            for k, v in meta.items():
                if k in ("archive_ref", "gap", "raw_cursor", "truncated_metadata"):
                    continue
                if v not in (None, False, []):
                    lines_h.append("%-14s %s" % (k + ":", v))
            lines_h.append("%-14s gen=%d sha256=%s" % ("generation:", aref["gen"], aref["manifest_sha256"][:16]))
            if trunc_meta:
                desc = ", ".join(
                    "%s(%d->%dB)" % (k, v["original_bytes"], v["returned_bytes"])
                    for k, v in sorted(trunc_meta.items())
                )
                lines_h.append("%-14s %s; raw in archive" % ("meta_cut:", desc))
            if meta.get("raw_cursor"):
                lines_h.append("%-14s %s" % ("raw_cursor:", meta["raw_cursor"]))
            return lines_h

        total_bytes = int(d["text_bytes"] or 0)
        if d["text_is_null"]:
            text_chunk = None
            byte_end = 0
            complete = True
            next_cur = None
            chunk_sha = None
        else:
            want = SQL_TEXT_CHUNK_BYTES
            if getattr(a, "byte_length", None) is not None:
                want = max(4, min(int(a.byte_length), SQL_TEXT_CHUNK_BYTES))
            cand_text, _, _ = read_text_byte_range(self.db, d["id"], byte_offset, want)
            dummy_cur = make_record_cursor("show", d, info, total_bytes)

            if a.json:
                def build_json(txt):
                    bo_end = byte_offset + utf8_len(txt)
                    comp = bo_end >= total_bytes
                    out = dict(meta)
                    out["text"] = txt
                    out["byte_range"] = {"start": byte_offset, "end": bo_end, "total": total_bytes}
                    out["chunk_sha256"] = hashlib.sha256(txt.encode("utf-8")).hexdigest()
                    out["complete"] = comp
                    out["truncated"] = not comp
                    out["next_cursor"] = None if comp else dummy_cur
                    out["envelope"] = {"max_records": 1, "max_bytes": MAX_BYTES, "records": 1, "bytes": MAX_BYTES}
                    s, _ = measure_json(out, MAX_BYTES)
                    return s

                _, fitted, _, _ = fit_string_budget(build_json, cand_text or "", MAX_BYTES)
                text_chunk = fitted
                byte_end = byte_offset + utf8_len(fitted)
                complete = byte_end >= total_bytes
                next_cur = None if complete else make_record_cursor("show", d, info, byte_end)
                chunk_sha = hashlib.sha256(fitted.encode("utf-8")).hexdigest()
            else:
                hdr_block = "\n".join(build_show_header_lines())

                def build_txt(txt):
                    bo_end = byte_offset + utf8_len(txt)
                    comp = bo_end >= total_bytes
                    parts = [hdr_block]
                    if not comp or byte_offset > 0:
                        parts.append("%-14s %d..%d/%d" % ("byte_range:", byte_offset, bo_end, total_bytes))
                    if not comp:
                        parts.append("%-14s %s" % ("next_cursor:", dummy_cur))
                    parts.append("")
                    parts.append(txt)
                    return "\n".join(parts)

                _, fitted, _, _ = fit_string_budget(build_txt, cand_text or "", MAX_BYTES)
                text_chunk = fitted
                byte_end = byte_offset + utf8_len(fitted)
                complete = byte_end >= total_bytes
                next_cur = None if complete else make_record_cursor("show", d, info, byte_end)
                chunk_sha = hashlib.sha256(fitted.encode("utf-8")).hexdigest()

        if a.json:
            out = dict(meta)
            out["text"] = text_chunk
            out["byte_range"] = {"start": byte_offset, "end": byte_end, "total": total_bytes}
            out["chunk_sha256"] = chunk_sha
            out["complete"] = complete
            out["truncated"] = not complete
            out["next_cursor"] = next_cur
            out["envelope"] = {"max_records": 1, "max_bytes": MAX_BYTES, "records": 1, "bytes": MAX_BYTES}
            self._emit_json(out)
            return 0

        out_lines = build_show_header_lines()
        if not complete or byte_offset > 0:
            out_lines.append("%-14s %d..%d/%d" % ("byte_range:", byte_offset, byte_end, total_bytes))
        if next_cur:
            out_lines.append("%-14s %s" % ("next_cursor:", next_cur))
        out_lines.append("")
        if text_chunk is not None:
            out_lines.append(text_chunk)
        else:
            out_lines.append("[%s: no text in the index; `hist trace` shows the bounded raw record]" % meta["content_state"])
        self.p(enforce_text_envelope("\n".join(out_lines), MAX_BYTES))
        return 0

    def trace(self, a):
        d = self._lookup_bounded(a.event)
        if getattr(a, "cursor", None):
            cur = decode_cursor(a.cursor, expected_kind="trace")
            info, byte_offset = verify_record_cursor(self.archive, d, cur, "trace")
        else:
            info = self.archive.object_info(d["rel"], d["off"], d["len"])
            byte_offset = int(a.byte_offset or 0)
            if byte_offset < 0 or byte_offset > int(d["len"]):
                raise StaleCursorError("byte offset %d out of bounds 0..%d" % (byte_offset, int(d["len"])))

        total_bytes = int(d["len"])
        aref = archive_ref_from_info(info, d["off"], d["len"])
        trace_meta, trace_trunc = bound_metadata_dict(
            {
                "event_id": d["event_id"],
                "content_state": d["content_state"],
                "origin": d["origin"],
                "private": bool(d["private"]),
            },
            field_limits={"event_id": 512},
            default_limit=256,
            original_bytes=self._row_orig_meta_bytes(d),
        )
        if trace_trunc:
            trace_meta["truncated_metadata"] = trace_trunc

        # Preserve direct raw output for small records when not explicitly paging or requesting JSON
        if (not a.json and not getattr(a, "cursor", None)
                and getattr(a, "byte_offset", None) is None and getattr(a, "byte_length", None) is None
                and total_bytes < MAX_BYTES):
            raw = self.archive.read_record_range(d["rel"], d["off"], d["len"], 0, total_bytes)
            if a.pretty:
                try:
                    pretty = json.dumps(json.loads(raw), indent=1, ensure_ascii=False)
                    if utf8_len(pretty) + 1 <= MAX_BYTES:
                        self.p(pretty)
                        return 0
                except ValueError:
                    pass
            else:
                decoded = raw.decode("utf-8", "replace")
                if utf8_len(decoded) + 1 <= MAX_BYTES:
                    self.p(decoded)
                    return 0

        want = SQL_TEXT_CHUNK_BYTES
        if getattr(a, "byte_length", None) is not None:
            want = max(4, min(int(a.byte_length), SQL_TEXT_CHUNK_BYTES))
        raw_slice = self.archive.read_record_range(d["rel"], d["off"], d["len"], byte_offset, want)
        at_eof = (byte_offset + len(raw_slice)) >= total_bytes
        trimmed = trim_utf8_boundary(raw_slice, at_eof=at_eof)
        use_b64 = False
        try:
            cand_str = trimmed.decode("utf-8", "strict")
            if raw_slice and not trimmed:
                use_b64 = True
        except UnicodeDecodeError:
            use_b64 = True

        dummy_cur = make_record_cursor("trace", d, info, total_bytes)
        eid_disp = trace_meta["event_id"]

        if not use_b64:
            if a.json:
                def build_json(txt):
                    bo_end = byte_offset + utf8_len(txt)
                    comp = bo_end >= total_bytes
                    out = dict(trace_meta)
                    out.update({
                        "archive_ref": aref,
                        "encoding": "utf-8",
                        "data": txt,
                        "byte_range": {"start": byte_offset, "end": bo_end, "total": total_bytes},
                        "chunk_sha256": hashlib.sha256(txt.encode("utf-8")).hexdigest(),
                        "complete": comp,
                        "truncated": not comp,
                        "next_cursor": None if comp else dummy_cur,
                        "envelope": {"max_records": 1, "max_bytes": MAX_BYTES, "records": 1, "bytes": MAX_BYTES},
                    })
                    s, _ = measure_json(out, MAX_BYTES)
                    return s

                _, fitted, _, _ = fit_string_budget(build_json, cand_str, MAX_BYTES)
                emitted_bytes = fitted.encode("utf-8")
                byte_end = byte_offset + len(emitted_bytes)
                complete = byte_end >= total_bytes
                next_cur = None if complete else make_record_cursor("trace", d, info, byte_end)
                out = dict(trace_meta)
                out.update({
                    "archive_ref": aref,
                    "encoding": "utf-8",
                    "data": fitted,
                    "byte_range": {"start": byte_offset, "end": byte_end, "total": total_bytes},
                    "chunk_sha256": hashlib.sha256(emitted_bytes).hexdigest(),
                    "complete": complete,
                    "truncated": not complete,
                    "next_cursor": next_cur,
                    "envelope": {"max_records": 1, "max_bytes": MAX_BYTES, "records": 1, "bytes": MAX_BYTES},
                })
                self._emit_json(out)
                return 0

            def build_txt(txt):
                bo_end = byte_offset + utf8_len(txt)
                comp = bo_end >= total_bytes
                hdr = [
                    "event_id:      %s" % eid_disp,
                    "archive:       %s@%d+%d (gen=%d sha256=%s)" % (
                        aref["obj"], aref["off"], aref["len"], aref["gen"], aref["manifest_sha256"][:16]),
                    "byte_range:    %d..%d/%d" % (byte_offset, bo_end, total_bytes),
                ]
                if not comp:
                    hdr.append("next_cursor:   %s" % dummy_cur)
                hdr.append("")
                hdr.append(txt)
                return "\n".join(hdr)

            _, fitted, _, _ = fit_string_budget(build_txt, cand_str, MAX_BYTES)
            byte_end = byte_offset + utf8_len(fitted)
            complete = byte_end >= total_bytes
            next_cur = None if complete else make_record_cursor("trace", d, info, byte_end)
            hdr = [
                "event_id:      %s" % eid_disp,
                "archive:       %s@%d+%d (gen=%d sha256=%s)" % (
                    aref["obj"], aref["off"], aref["len"], aref["gen"], aref["manifest_sha256"][:16]),
                "byte_range:    %d..%d/%d" % (byte_offset, byte_end, total_bytes),
            ]
            if next_cur:
                hdr.append("next_cursor:   %s" % next_cur)
            hdr.append("")
            hdr.append(fitted)
            self.p(enforce_text_envelope("\n".join(hdr), MAX_BYTES))
            return 0

        # Non-UTF-8 raw bytes: binary-search exact raw byte count fitting base64 payload in <= MAX_BYTES
        def build_b64_payload(n_raw):
            chunk_raw = raw_slice[:n_raw]
            bo_end = byte_offset + len(chunk_raw)
            comp = bo_end >= total_bytes
            b64 = base64.b64encode(chunk_raw).decode("ascii")
            if a.json:
                out = dict(trace_meta)
                out.update({
                    "archive_ref": aref,
                    "encoding": "base64",
                    "data": b64,
                    "byte_range": {"start": byte_offset, "end": bo_end, "total": total_bytes},
                    "chunk_sha256": hashlib.sha256(chunk_raw).hexdigest(),
                    "complete": comp,
                    "truncated": not comp,
                    "next_cursor": None if comp else dummy_cur,
                    "envelope": {"max_records": 1, "max_bytes": MAX_BYTES, "records": 1, "bytes": MAX_BYTES},
                })
                return measure_json(out, MAX_BYTES)[1]
            hdr_lines = [
                "event_id:      %s" % eid_disp,
                "archive:       %s@%d+%d (gen=%d sha256=%s)" % (
                    aref["obj"], aref["off"], aref["len"], aref["gen"], aref["manifest_sha256"][:16]),
                "encoding:      base64",
                "byte_range:    %d..%d/%d" % (byte_offset, bo_end, total_bytes),
            ]
            if not comp:
                hdr_lines.append("next_cursor:   %s" % dummy_cur)
            hdr_lines.extend(["", b64])
            return utf8_len("\n".join(hdr_lines)) + 1

        lo, hi, best_n = 0, len(raw_slice), 0
        while lo <= hi:
            mid = (lo + hi) // 2
            if build_b64_payload(mid) <= MAX_BYTES:
                best_n = mid
                lo = mid + 1
            else:
                hi = mid - 1
        chunk_raw = raw_slice[:best_n]
        byte_end = byte_offset + len(chunk_raw)
        complete = byte_end >= total_bytes
        next_cur = None if complete else make_record_cursor("trace", d, info, byte_end)
        b64 = base64.b64encode(chunk_raw).decode("ascii")
        if a.json:
            out = dict(trace_meta)
            out.update({
                "archive_ref": aref,
                "encoding": "base64",
                "data": b64,
                "byte_range": {"start": byte_offset, "end": byte_end, "total": total_bytes},
                "chunk_sha256": hashlib.sha256(chunk_raw).hexdigest(),
                "complete": complete,
                "truncated": not complete,
                "next_cursor": next_cur,
                "envelope": {"max_records": 1, "max_bytes": MAX_BYTES, "records": 1, "bytes": MAX_BYTES},
            })
            self._emit_json(out)
            return 0
        hdr = [
            "event_id:      %s" % eid_disp,
            "archive:       %s@%d+%d (gen=%d sha256=%s)" % (
                aref["obj"], aref["off"], aref["len"], aref["gen"], aref["manifest_sha256"][:16]),
            "encoding:      base64",
            "byte_range:    %d..%d/%d" % (byte_offset, byte_end, total_bytes),
        ]
        if next_cur:
            hdr.append("next_cursor:   %s" % next_cur)
        hdr.append("")
        hdr.append(b64)
        self.p(enforce_text_envelope("\n".join(hdr), MAX_BYTES))
        return 0

    # ---- human --day -------------------------------------------------------------
    def human(self, a):
        s, e = day_bounds(a.day, self.tz)
        limit, clamped = clamp_limit(getattr(a, "limit", None), default=50)
        base_where = ["e.ts>=?", "e.ts<?", "e.origin IN ('human','unknown')", "e.role IN ('user','queue')",
                      "e.kind IN ('text','enqueue','queued_command')", "e.alias_of IS NULL"]
        base_args = [s, e]
        if a.lane:
            base_where.append("e.lane=?")
            base_args.append(a.lane)
        if a.client:
            base_where.append("s.client=?")
            base_args.append(a.client)

        # Count totals in SQL without loading full text or giant origin
        cnt_rows = self.db.execute(
            "SELECT CASE WHEN e.origin IN ('human','agent','unknown') THEN e.origin ELSE substr(e.origin, 1, 64) END, "
            "COUNT(*) FROM event e JOIN sess s ON s.id=e.sess WHERE %s GROUP BY 1"
            % " AND ".join(base_where),
            base_args,
        ).fetchall()
        counts = dict(cnt_rows)
        hum = counts.get("human", 0)
        unk = counts.get("unknown", 0)
        total_all = hum + unk

        where = list(base_where)
        args = list(base_args)
        if not a.json and not a.with_unknown:
            where.append("e.origin='human'")

        qh = query_hash("human", dict(_filter_params(a), day=a.day, json=bool(a.json)))
        if getattr(a, "cursor", None):
            cur = decode_cursor(a.cursor, expected_kind="human", expected_qhash=qh)
            verify_anchor_binding(self.db, self.archive, cur.get("anc"))
            kts, kid = cur["key"]
            where.append("(COALESCE(e.ts,0) > ? OR (COALESCE(e.ts,0) = ? AND e.id > ?))")
            args.extend([kts, kts, kid])

        fetched = [browdict(r) for r in self.db.execute(
            "SELECT %s FROM event e JOIN sess s ON s.id=e.sess JOIN obj o ON o.id=e.obj "
            "WHERE %s ORDER BY COALESCE(e.ts,0) ASC, e.id ASC LIMIT ?"
            % (B_COLS, " AND ".join(where)),
            args + [limit + 1],
        ).fetchall()]
        has_more_sql = len(fetched) > limit
        cands = fetched[:limit]

        def make_next_cur(last_row):
            return encode_cursor({
                "k": "human",
                "qh": qh,
                "key": [last_row["ts"] or 0, last_row["id"]],
                "anc": make_anchor_binding(self.archive, last_row),
            })

        if a.json:
            def build_env(acc_rows, acc_items, more_in_batch):
                has_more = has_more_sql or more_in_batch
                nc = make_next_cur(acc_rows[-1]) if (has_more and acc_rows) else None
                return {
                    "command": "human",
                    "day": a.day,
                    "human": hum,
                    "unknown": unk,
                    "records": acc_items,
                    "next_cursor": nc,
                    "has_more": bool(has_more),
                    "envelope": {
                        "max_records": MAX_RECORDS,
                        "max_bytes": MAX_BYTES,
                        "records": len(acc_items),
                        "bytes": MAX_BYTES,
                        "limit_clamped": clamped,
                    },
                }

            acc_rows, acc_items, stopped = self._pack_json_page(
                cands, lambda r: self._event_record_dict(r, full=False, preview_chars=240), build_env, full=False
            )
            env = build_env(acc_rows, acc_items, stopped)
            self._emit_json(env)
            return 0

        lines = ["%s: %d input(s): %d human, %d unknown origin" % (a.day, total_all, hum, unk)]
        used = utf8_len(lines[0]) + 1
        reserve = 600
        emitted = []
        stopped = False
        for i, r in enumerate(cands):
            entry = "%s  %-8s %-12s %-14s %s\n          %s" % (
                fmt_ts(r["ts"], self.tz)[11:19],
                bound_str(r["origin"] or "", 64, original_bytes=r.get("origin_bytes"))[0],
                bound_str(r["lane"] or "-", 128, original_bytes=r.get("lane_bytes") if r["lane"] else None)[0],
                bound_str(r["kind"] or "", 64, original_bytes=r.get("kind_bytes"))[0],
                one_line(r["text"], 200),
                bound_str(r["event_id"], 256, original_bytes=r.get("event_id_bytes"))[0],
            )
            if used + utf8_len(entry) + 1 + reserve <= MAX_BYTES:
                lines.append(entry)
                used += utf8_len(entry) + 1
                emitted.append(r)
            elif i == 0:
                entry, _ = truncate_utf8_str(entry, max(128, MAX_BYTES - used - reserve - 1))
                lines.append(entry)
                emitted.append(r)
                if len(cands) > 1:
                    stopped = True
                break
            else:
                stopped = True
                break
        if (has_more_sql or stopped) and emitted:
            lines.append(self._cursor_footer(next_cur=make_next_cur(emitted[-1])))
        self.p(enforce_text_envelope("\n".join(lines), MAX_BYTES))
        return 0

    # ---- export ------------------------------------------------------------------
    def export(self, a):
        # Include session resolution and filter construction in the export's read view.
        with schema.read_snapshot(self.db):
            return self._export(a)

    def _export(self, a):
        where, args = [], []
        filter_desc = {}
        if a.event:
            c, sid, nat, blk = parse_eid(a.event)
            where.extend(["s.client=?", "s.sid=?", "e.native=?", "e.block=?"])
            args.extend([c, sid, nat, blk])
            filter_desc["event"] = a.event
        if a.session:
            sess_id, client, sid = self.resolve_sid(a.session)
            parts = [sess_id] + [r[0] for r in self.db.execute(
                "SELECT s2.id FROM sess s1 "
                "JOIN sess s2 ON s2.client=s1.client AND s2.parent_sid=s1.sid AND s2.parent_kind='continuation' "
                "WHERE s1.id=? ORDER BY s2.first_ts",
                (sess_id,),
            )]
            where.append("e.sess IN (%s)" % ",".join("?" * len(parts)))
            args.extend(parts)
            filter_desc["session"] = "%s:%s" % (client, sid)
        self.filters(a, where, args, include_alias_default=True)
        for k in ("client", "lane", "role", "kind", "origin", "scope", "sender", "recipient", "since", "until"):
            v = getattr(a, k, None)
            if v:
                filter_desc[k] = v

        summary = export_history(
            self.db, self.cfg, a.into, where, args, filter_desc, include_aliases=bool(a.aliases)
        )
        # Keep stdout summary strictly bounded <= 32 KiB even if thousands of streams were exported
        _, nb = measure_json(summary, MAX_BYTES)
        if nb > MAX_BYTES:
            summary = dict(summary)
            summary["generations_checked"] = {"truncated_in_stdout": True, "streams": summary["streams_checked"]}
        self._emit_json(summary)
        return 0

    # ---- stats -------------------------------------------------------------------
    def stats(self, a):
        d = {}
        d["events"] = self.db.execute("SELECT COUNT(*) FROM event").fetchone()[0]
        d["sessions"] = dict(self.db.execute("SELECT substr(client, 1, 128), COUNT(*) FROM sess GROUP BY 1").fetchall())
        d["by_client_state"] = [list(r) for r in self.db.execute(
            "SELECT substr(s.client, 1, 128), substr(e.content_state, 1, 64), COUNT(*) FROM event e JOIN sess s ON s.id=e.sess GROUP BY 1,2")]
        d["origin_of_inputs"] = [list(r) for r in self.db.execute(
            "SELECT substr(s.client, 1, 128), substr(e.origin, 1, 64), COUNT(*) FROM event e JOIN sess s ON s.id=e.sess WHERE e.role IN ('user','queue') "
            "AND e.kind IN ('text','enqueue','queued_command') AND e.alias_of IS NULL GROUP BY 1,2")]
        d["aliases"] = self.db.execute("SELECT COUNT(*) FROM event WHERE alias_of IS NOT NULL").fetchone()[0]
        d["relates_to"] = self.db.execute("SELECT COUNT(*) FROM event WHERE relates_to IS NOT NULL").fetchone()[0]
        d["private_events"] = self.db.execute("SELECT COUNT(*) FROM event WHERE private=1").fetchone()[0]
        d["cursors"] = self.db.execute("SELECT COUNT(*) FROM cursor").fetchone()[0]
        d["last_ingest"] = self.db.execute("SELECT finished, substr(detail, 1, 2048) FROM run_log WHERE kind='ingest' ORDER BY id DESC LIMIT 1").fetchone()
        d["db_bytes"] = sum(os.path.getsize(self.cfg.db_path + x) for x in ("", "-wal") if os.path.exists(self.cfg.db_path + x))
        self._emit_json(d)
        return 0


# ---- write-side commands ---------------------------------------------------------------

def _logger(quiet):
    def log(msg):
        if not quiet:
            print(time.strftime("%Y-%m-%dT%H:%M:%S"), msg, file=sys.stderr, flush=True)
    return log


def checkpoint(db):
    """Fold the WAL back into the main file so the index at rest is one consistent file.
    Time Machine copies from an APFS snapshot, which is crash-consistent for SQLite anyway."""
    try:
        r = db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        return "truncate" if r and r[0] == 0 else "busy"
    except sqlite3.OperationalError:
        return "error"


def cmd_ingest(cfg, a):
    from .ingest import Ingester, Locked
    from . import verify as verify_mod
    log = _logger(a.quiet)
    ing = Ingester(cfg, log=log)
    try:
        ing.lock(wait=a.wait)
    except Locked:
        log("another ingest holds the lock; exiting")
        return 0
    st = ing.run(ing.resolve(a.path) if a.path else None)
    st["checkpoint"] = checkpoint(ing.db)
    log("ingest: %s" % json.dumps(st))
    if not a.no_verify and not a.path and verify_mod.due(cfg, ing.db):
        r = verify_mod.verify(cfg, ing.db, log=log)
        log("verify: ranges=%d findings=%d" % (r["ranges"], len(r["findings"])))
    return 1 if st["errors"] else 0


def cmd_verify(cfg, a):
    from .ingest import Ingester
    from . import verify as verify_mod
    ing = Ingester(cfg)
    r = verify_mod.verify(cfg, ing.db)
    out = {k: v for k, v in r.items() if k != "mismatches"}
    out["mismatches"] = r["mismatches"][:20]
    print(json.dumps(out, indent=1))
    return 1 if r["findings"] else 0


def cmd_snapshot(cfg, a):
    """Consistent new-lineage copy, privately staged and published without overwrite."""
    dst = os.path.abspath(a.into)
    parent = os.path.dirname(dst)
    paths = [dst + suffix for suffix in ("", "-wal", "-shm", "-journal")]
    if any(os.path.lexists(path) for path in paths):
        raise SystemExit("refusing to overwrite existing snapshot path: %s" % dst)
    t0 = time.time()
    # Same filesystem for atomic no-replace publication. SQLite auxiliaries stay
    # inside this call's private temporary directory, never beside a foreign DB.
    with tempfile.TemporaryDirectory(prefix=".hist-snapshot-", dir=parent) as stage:
        copied = os.path.join(stage, "history.db")
        src = out = None
        published = None
        try:
            src = schema.connect(cfg.db_path, readonly=True)
            out = sqlite3.connect(copied)
            os.chmod(copied, 0o600)
            src.backup(out)
            # Only the new copy is initialized/rotated. Equal revision values must
            # not revive a source index's old cursor after restore and divergence.
            schema.init(out)
            out.execute("UPDATE meta SET v=lower(hex(randomblob(16))) WHERE k=?", (schema.QUERY_UUID_KEY,))
            out.commit()
            out.close()
            out = None
            src.close()
            src = None
            if any(os.path.lexists(path) for path in paths):
                raise SystemExit("refusing to overwrite existing snapshot path: %s" % dst)
            original = os.stat(copied)
            os.link(copied, dst)  # exclusive publication; a concurrent final path wins
            published = (original.st_dev, original.st_ino)
            fsync_dir(parent)
        except BaseException:
            # Try both closes and preserve the original failure, including an
            # interruption. TemporaryDirectory removes this call's SQLite files.
            for connection in (out, src):
                if connection is not None:
                    try:
                        connection.close()
                    except BaseException:
                        pass
            if published is not None:
                try:
                    current = os.lstat(dst)
                    if (current.st_dev, current.st_ino) == published:
                        os.unlink(dst)
                except OSError:
                    pass
            raise
    print(json.dumps(dict(snapshot=dst, bytes=os.path.getsize(dst), seconds=round(time.time() - t0, 1))))
    return 0


def cmd_rebuild(cfg, a):
    from .rebuild import rebuild
    st = rebuild(cfg, os.path.abspath(a.into), log=_logger(a.quiet))
    print(json.dumps(st))
    return 1 if st["errors"] else 0


def cmd_compare(cfg, a):
    def ids(path):
        c = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
        q = ("SELECT %s, (SELECT s2.client||':'||s2.sid||':'||a.native||':'||a.block FROM event a JOIN sess s2 ON s2.id=a.sess "
             "WHERE a.id=e.alias_of), (SELECT s3.client||':'||s3.sid||':'||r.native||':'||r.block FROM event r JOIN sess s3 "
             "ON s3.id=r.sess WHERE r.id=e.relates_to), e.origin, e.chash FROM event e JOIN sess s ON s.id=e.sess" % EID)
        return {r[0]: r[1:] for r in c.execute(q)}
    A, B = ids(a.a), ids(a.b)
    ka, kb = set(A), set(B)
    diff_attr = [k for k in ka & kb if A[k] != B[k]]
    out = dict(a=len(ka), b=len(kb), only_a=len(ka - kb), only_b=len(kb - ka), attr_diff=len(diff_attr),
               sample_only_a=sorted(ka - kb)[:5], sample_only_b=sorted(kb - ka)[:5], sample_attr=sorted(diff_attr)[:5])
    print(json.dumps(out, indent=1))
    return 0 if not (out["only_a"] or out["only_b"] or out["attr_diff"]) else 1


def cmd_relabel(cfg, a):
    """Recompute lane/scope from the lane map in one pass over the index."""
    db = schema.connect(cfg.db_path)
    schema.init(db)
    db.execute("CREATE TEMP TABLE lanemap(id INTEGER PRIMARY KEY, lane TEXT, scope TEXT)")
    db.execute("CREATE TEMP TABLE convmap(id INTEGER PRIMARY KEY, lane TEXT, scope TEXT)")
    for cid, path in db.execute("SELECT id, path FROM cwd").fetchall():
        lane, scope = cfg.lane_for(path)
        db.execute("INSERT INTO lanemap VALUES(?,?,?)", (cid, lane, scope))
    for sid, client, native_sid, path, recipient in db.execute("SELECT id, client, sid, cwd, recipient FROM sess").fetchall():
        lane, scope = cfg.session_lane(client, native_sid, path, recipient)
        db.execute("UPDATE sess SET lane=?, scope=? WHERE id=?", (lane, scope, sid))
        if (client, native_sid) in cfg._conversations:
            db.execute("INSERT INTO convmap VALUES(?,?,?)", (sid, lane, scope))
    # Exact conversation bindings get one final assignment, never a transient cwd
    # assignment followed by a move back that spuriously advances query revision.
    n = db.execute("UPDATE event SET lane=(SELECT lane FROM lanemap m WHERE m.id=event.cwd), "
                   "scope=(SELECT scope FROM lanemap m WHERE m.id=event.cwd) "
                   "WHERE cwd IS NOT NULL AND sess NOT IN (SELECT id FROM convmap)").rowcount
    # records that carry no cwd of their own (queue operations, metadata) take their session's
    n += db.execute("UPDATE event SET lane=(SELECT lane FROM sess WHERE sess.id=event.sess), "
                    "scope=COALESCE((SELECT scope FROM sess WHERE sess.id=event.sess), '%s') "
                    "WHERE cwd IS NULL AND sess NOT IN (SELECT id FROM convmap)"
                    % cfg.default_scope.replace("'", "")).rowcount
    n += db.execute("UPDATE event SET lane=(SELECT lane FROM convmap m WHERE m.id=event.sess), "
                    "scope=(SELECT scope FROM convmap m WHERE m.id=event.sess) "
                    "WHERE sess IN (SELECT id FROM convmap)").rowcount
    db.commit()
    print("relabelled %d events" % n)
    return 0


def build_parser():
    ap = argparse.ArgumentParser(
        prog="hist",
        description="Bounded retrieval and export over archived Claude Code / Codex history (<=50 records, <=32 KiB per read).",
    )
    ap.add_argument("--config", help="config path (default $CONTINUITY_CONFIG or ~/.continuity/config.toml)")
    sp = ap.add_subparsers(dest="cmd")

    def common(p, filters=True, default_limit=20):
        p.add_argument("--json", action="store_true")
        if filters:
            p.add_argument("--client", help="source client: claude-code, codex, antigravity, mail")
            p.add_argument("--sender", help="recorded canonical mail sender claim")
            p.add_argument("--recipient", help="explicit canonical mail recipient binding")
            p.add_argument("--lane")
            p.add_argument("--since", help="YYYY-MM-DD (local) or 7d / 12h")
            p.add_argument("--until")
            p.add_argument("--aliases", action="store_true", help="include replayed copies")
            p.add_argument("--limit", type=int, default=default_limit, help="max records (clamped to <=50)")
            p.add_argument("--cursor", help="opaque generation-bound continuation cursor")

    p = sp.add_parser("recent", help="recent events in bounded pages (<=50 records, <=32 KiB)")
    p.add_argument("--session", help="restrict to one session (plus continuation segments)")
    p.add_argument("--role")
    p.add_argument("--kind")
    p.add_argument("--origin")
    p.add_argument("--scope")
    p.add_argument("--direction", choices=["older", "newer"], default="older")
    p.add_argument("--all", action="store_true", help="include unsupported/meta records")
    p.add_argument("--thinking", action="store_true")
    p.add_argument("--full", action="store_true", help="include fuller text (still bounded to 32 KiB)")
    common(p)

    p = sp.add_parser("said", help="verbatim check: who said these exact words, when")
    p.add_argument("quote")
    p.add_argument("--who", choices=["human", "any"], default="any")
    common(p)

    p = sp.add_parser("search", help="ranked full-text search (compact ids first, bounded <=50 / <=32 KiB)")
    p.add_argument("terms")
    p.add_argument("--role")
    p.add_argument("--kind")
    p.add_argument("--origin")
    p.add_argument("--scope")
    p.add_argument("--timeline", action="store_true", help="group hits by session in time order")
    p.add_argument("--full", action="store_true", help="include fuller text (still bounded to 32 KiB)")
    common(p)

    p = sp.add_parser("thread", help="a session slice in order, with keyset paging and --around")
    p.add_argument("session")
    p.add_argument("--sender")
    p.add_argument("--recipient")
    p.add_argument("--around")
    p.add_argument("-n", "--limit", dest="n", type=int, default=40, help="max records (clamped to <=50)")
    p.add_argument("--cursor", help="opaque generation-bound continuation cursor")
    p.add_argument("--direction", choices=["forward", "backward"])
    p.add_argument("--role")
    p.add_argument("--kind")
    p.add_argument("--origin")
    p.add_argument("--scope")
    p.add_argument("--since", help="YYYY-MM-DD (local) or 7d / 12h")
    p.add_argument("--until")
    p.add_argument("--all", action="store_true", help="include unsupported/meta records")
    p.add_argument("--thinking", action="store_true")
    p.add_argument("--full", action="store_true", help="include fuller text (still bounded to 32 KiB)")
    p.add_argument("--aliases", action="store_true")
    p.add_argument("--json", action="store_true")

    p = sp.add_parser("show", help="one event, bounded <=32 KiB with byte-range continuation")
    p.add_argument("event")
    p.add_argument("--cursor", help="byte-range continuation cursor tied to immutable archive generation")
    p.add_argument("--byte-offset", type=int, default=None)
    p.add_argument("--byte-length", type=int, default=None)
    p.add_argument("--json", action="store_true")

    p = sp.add_parser("trace", help="raw archived record, bounded <=32 KiB with byte-range continuation")
    p.add_argument("event")
    p.add_argument("--pretty", action="store_true")
    p.add_argument("--cursor", help="byte-range continuation cursor tied to immutable archive generation")
    p.add_argument("--byte-offset", type=int, default=None)
    p.add_argument("--byte-length", type=int, default=None)
    p.add_argument("--json", action="store_true")

    p = sp.add_parser("human", help="human (and unknown-origin) inputs on a day")
    p.add_argument("--day", required=True)
    p.add_argument("--lane")
    p.add_argument("--client")
    p.add_argument("--with-unknown", action="store_true")
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--cursor")
    p.add_argument("--json", action="store_true")

    p = sp.add_parser("export", help="stream complete matching history to a new caller-owned private artifact")
    p.add_argument("--into", required=True, help="new private output path (refuses overwrite)")
    p.add_argument("--session")
    p.add_argument("--event")
    p.add_argument("--sender")
    p.add_argument("--recipient")
    p.add_argument("--client")
    p.add_argument("--lane")
    p.add_argument("--role")
    p.add_argument("--kind")
    p.add_argument("--origin")
    p.add_argument("--scope")
    p.add_argument("--since")
    p.add_argument("--until")
    p.add_argument("--aliases", action="store_true", help="include replayed copies")
    p.add_argument("--json", action="store_true", help="emit JSON summary (default)")

    sp.add_parser("stats")
    p = sp.add_parser("ingest", help="archive then index new source bytes")
    p.add_argument("--quiet", action="store_true")
    p.add_argument("--wait", action="store_true", help="wait for the lock instead of exiting")
    p.add_argument("--no-verify", action="store_true")
    p.add_argument("--path", action="append", help="ingest only this source file (repeatable; for hook pokes)")
    sp.add_parser("verify", help="re-checksum the archive, compare sources, check Time Machine coverage")
    p = sp.add_parser("snapshot", help="consistent copy of the live index (SQLite online backup)")
    p.add_argument("--into", required=True)
    p = sp.add_parser("rebuild", help="build a fresh index from the archive alone")
    p.add_argument("--into", required=True)
    p.add_argument("--quiet", action="store_true")
    p = sp.add_parser("compare", help="compare event ids of two index files")
    p.add_argument("a")
    p.add_argument("b")
    sp.add_parser("relabel", help="recompute lane/scope from the lane map")
    return ap


def main(argv=None):
    ap = build_parser()
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 2
    cfg = config_mod.load(a.config)
    write = {"ingest": cmd_ingest, "verify": cmd_verify, "rebuild": cmd_rebuild, "compare": cmd_compare,
             "relabel": cmd_relabel, "snapshot": cmd_snapshot}
    if a.cmd in write:
        return write[a.cmd](cfg, a)
    h = None
    try:
        h = Hist(cfg)
        return getattr(h, a.cmd)(a)
    except (StaleCursorError, ExportError, ArchiveError, RetrievalError) as e:
        code = ("stale_cursor" if isinstance(e, StaleCursorError)
                else "export_error" if isinstance(e, ExportError)
                else "archive_error" if isinstance(e, ArchiveError)
                else "retrieval_error")
        if getattr(a, "json", False) or a.cmd == "export":
            print(bound_error_json(code, e, MAX_BYTES))
        else:
            print(enforce_text_envelope("error (%s): %s" % (code, e), MAX_BYTES), file=sys.stderr)
        return 2
    except SystemExit as e:
        if isinstance(e.code, str):
            if getattr(a, "json", False) or a.cmd == "export":
                print(bound_error_json("error", e.code, MAX_BYTES))
                return 2
            print(enforce_text_envelope(e.code, MAX_BYTES), file=sys.stderr)
            return 1
        raise
    except BrokenPipeError:
        return 0
    finally:
        if h is not None:
            h.db.close()
