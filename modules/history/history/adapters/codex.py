"""Codex rollouts: ~/.codex/sessions/**/rollout-*.jsonl and ~/.codex/archived_sessions
(plain or .jsonl.zst). Identity uses the record `ordinal`, unique per rollout file.

A forked thread's file starts with its own session_meta, then replays the parent's
history with new ordinals and re-stamped timestamps; replays are aliased afterwards by
ancestry (see post.py), never here.
"""

import os
import posixpath
import re
import shlex

from ..util import flatten_text, jdump
from .base import load, occ_native, parse_ts, unparseable

# Mailroom doorbell transport text: the whole message is exactly the prefix followed by one
# canonical mail-next command. Parsed as data only: never executed, no path is read or
# resolved, no lane, grant or identity table is consulted. The producer serializes the
# command with shlex.join, so the command must round-trip to the identical string (no
# unquoted expansion, operators, comments, extra spacing or trailing text).
DOORBELL_PREFIX = "You have mail. Run: "
DOORBELL_MAX = 8192
DOORBELL_PROVIDERS = {"claude", "codex", "antigravity"}
DOORBELL_KEY_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
DOORBELL_RESERVED_KEYS = {"state", "logs", "sent", "doorbell"}
DOORBELL_PLACEHOLDERS = {"none", "pending", "-", "null", "unknown"}
DOORBELL_INT_RE = re.compile(r"[1-9][0-9]{0,9}")
DOORBELL_INT_MAX = 2147483647
_UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
DOORBELL_ADDRESS_RE = {
    "codex": re.compile(_UUID),
    "claude": re.compile("local_" + _UUID),
    # Opaque native ids; only characters shlex never quotes, so nothing here can be shell syntax.
    "antigravity": re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@+=-]{0,199}"),
}
DOORBELL_NEXT_FLAGS = ["next", "--lane", "--gen", "--provider", "--address"]

AGENT_THREAD_SOURCES = {"automation", "guardian_review", "subagent"}
COMPOSER_TRIGGERS = {"composer"}   # what started the turn; not per-message human proof
AGENT_TRIGGERS = {"exec", "guardian_review"}
UUID_RE = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})(?:_[0-9a-f-]+)?$")
TOOL_CALLS = {"function_call", "custom_tool_call", "local_shell_call", "web_search_call",
              "image_generation_call", "tool_search_call", "computer_call", "mcp_call"}


def _stem(path):
    b = os.path.basename(path)
    for suf in (".jsonl.zst", ".jsonl"):
        if b.endswith(suf):
            return b[: -len(suf)]
    return b


def _doorbell_path(v, suffix=""):
    """Absolute, already-normalized path text without control characters (data only)."""
    return (isinstance(v, str) and 1 < len(v) <= 4096 and v.startswith("/") and posixpath.normpath(v) == v
            and not any(ord(c) < 32 or ord(c) == 127 for c in v) and v.endswith(suffix))


def _doorbell_int(v):
    return bool(DOORBELL_INT_RE.fullmatch(v)) and int(v) <= DOORBELL_INT_MAX


def _doorbell_next(a):
    """next --lane KEY --gen N --provider P --address A [--ring N], in exactly that order."""
    if len(a) not in (9, 11) or [a[0], a[1], a[3], a[5], a[7]] != DOORBELL_NEXT_FLAGS:
        return False
    key, gen, provider, address = a[2], a[4], a[6], a[8]
    if not DOORBELL_KEY_RE.fullmatch(key) or key in DOORBELL_RESERVED_KEYS or not _doorbell_int(gen):
        return False
    if provider not in DOORBELL_PROVIDERS or address.lower() in DOORBELL_PLACEHOLDERS:
        return False
    if not DOORBELL_ADDRESS_RE[provider].fullmatch(address):
        return False
    return len(a) == 9 or (a[9] == "--ring" and _doorbell_int(a[10]))


def mail_doorbell(text):
    """True only when text is, in its entirety, a canonical Mailroom doorbell:
    'You have mail. Run: ' + one of
      env AO_PROFILE=/abs/profile /abs/.../ops/mail [--root /abs/root] next <args>
      /abs/.../scripts/mail --root /abs/root next <args>            (retained legacy)
    This classifies transport input as machine-delivered. It is not a verified sender, an
    approval, proof of consumption, or evidence about any other message."""
    if not isinstance(text, str) or len(text) > DOORBELL_MAX or not text.startswith(DOORBELL_PREFIX):
        return False
    cmd = text[len(DOORBELL_PREFIX):]
    try:
        argv = shlex.split(cmd)
    except ValueError:
        return False
    if len(argv) < 3 or shlex.join(argv) != cmd:
        return False
    if argv[0] == "env":
        profile = argv[1]
        if not (profile.startswith("AO_PROFILE=") and _doorbell_path(profile[len("AO_PROFILE="):])
                and _doorbell_path(argv[2], "/ops/mail")):
            return False
        rest = argv[3:]
        if rest[:1] == ["--root"]:
            if len(rest) < 2 or not _doorbell_path(rest[1]):
                return False
            rest = rest[2:]
    else:
        if not (_doorbell_path(argv[0], "/scripts/mail") and argv[1] == "--root" and _doorbell_path(argv[2])):
            return False
        rest = argv[3:]
    return _doorbell_next(rest)


class Codex:
    client = "codex"

    def stream_key(self, root, path):
        return _stem(path)

    def fallback_sid(self, path):
        m = UUID_RE.search(_stem(path))
        return m.group(1) if m else _stem(path)

    def file_tag(self, path):
        """Continuation segment id: rollout-<ts>-<thread>_<segment>.jsonl -> <segment>."""
        m = re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}_([0-9a-f-]{36})$", _stem(path))
        return m.group(1) if m else None

    def user_origin(self, d, p, text, turn, state, ctx):
        """Returns agent or unknown, never human. The rollout fields this adapter reads carry
        no per-message author: `turn_trigger` says what started a turn, not who wrote each
        user-shaped message in it, so neither composer, being the turn's only candidate, nor
        the absence of machine indicators proves a typed human message. (Intentional
        change: composer used to give human here.) So:
        - per-message machine evidence (injected wording, or a message that is in its
          entirety one exact canonical Mailroom doorbell, see mail_doorbell) gives agent,
          whatever the turn's trigger or thread source; a doorbell mentioned, quoted, fenced
          or altered in any way is not evidence. This classifies that one transport message,
          nothing about other messages in the turn or thread. So does pending inter-agent metadata for the next user-shaped message of the metadata's
          own turn (state["iacm"] = [turn, "trigger_turn"]); only explicit trigger_turn=true
          marks incoming communication. Outgoing trigger_turn=false metadata binds nothing.
          It is dropped when that turn completes or another
          turn's context appears, and a message bound to a different turn neither uses nor
          clears it. A record's turn is its own supplied id (an invalid one is no turn) or
          else the current turn, which a completion or a context without a valid id clears
          and only a task_started or a valid turn_context id sets;
        - turn-level attribution applies only to messages of the turn whose task_started
          carried it, until that turn completes or another turn's context appears; an agent
          thread (automation, guardian_review, subagent), agent path or agent trigger gives
          agent. Thread creation source agent_created_thread records who created the chat, not
          who authored every later user input, so it supplies no blanket per-message
          inference; native user inputs remain unknown unless actual machine evidence applies;
        - composer against such machine attribution is a conflict: unknown;
        - composer otherwise, and any unrecognised trigger (including any remote_*): unknown,
          unless a configured agent pattern matches. app_tool_* starts a turn, but direct
          user inputs can join that same turn, so it supplies no per-message inference.
          MCP attribution is not verified
          message-author evidence, so it supplies no origin inference.
          Native per-item user provenance and client_authored are not treated as proof of a
          human either."""
        if ctx.matches(ctx.injected_patterns, text) or self._doorbell(p):
            return "agent"
        if self._iacm_for(state, turn):
            return "agent"
        bound = turn is not None and turn == state.get("trig_turn")
        trig = state.get("trig") if bound else None
        trig = trig if isinstance(trig, str) else None
        tsrc = state.get("tsrc")
        machine = ((isinstance(tsrc, str) and tsrc in AGENT_THREAD_SOURCES) or bool(bound and state.get("iap")) or
                   trig in AGENT_TRIGGERS)
        if machine:
            # composer against an agent path / agent thread: conflict, not agent
            return "unknown" if trig in COMPOSER_TRIGGERS else "agent"
        if ctx.matches(ctx.agent_patterns, text):
            return "agent"
        return "unknown"

    @staticmethod
    def _doorbell(p):
        """The message's whole content is one text item that is an exact doorbell."""
        ct = p.get("content")
        if isinstance(ct, list) and len(ct) == 1 and isinstance(ct[0], dict) and \
                ct[0].get("type") in ("input_text", "text"):
            ct = ct[0].get("text")
        return isinstance(ct, str) and mail_doorbell(ct)

    @staticmethod
    def _iacm_for(state, turn):
        """Pending inter-agent metadata recorded in this message's turn. Binding needs a turn
        id string on both sides: a missing or invalid turn proves no same-turn binding, so a
        marker recorded without one ([None]) or a legacy cursor's unbound True is not used."""
        # Old cursors stored [turn] even for outgoing metadata; do not trust that marker.
        return isinstance(turn, str) and bool(turn) and state.get("iacm") == [turn, "trigger_turn"]

    @staticmethod
    def _end_turn(state):
        """The current turn identity, its turn-level attribution and pending inter-agent
        metadata stop applying; later records without their own turn id belong to no turn,
        and messages get no attribution until a task_started."""
        state["turn"] = state["trig"] = state["iap"] = state["trig_turn"] = state["iacm"] = None

    @staticmethod
    def _valid_turn(v):
        return v if isinstance(v, str) and v else None

    @classmethod
    def _record_turn(cls, p, state):
        """The record's own turn id when it supplies one (passthrough first, then payload);
        a supplied but empty, null or non-string id is no turn, never the current turn.
        Only a record that supplies none belongs to the current turn, if there is one."""
        passthru = p.get("internal_chat_message_metadata_passthrough")
        if isinstance(passthru, dict) and "turn_id" in passthru:
            return cls._valid_turn(passthru["turn_id"])
        if "turn_id" in p:
            return cls._valid_turn(p["turn_id"])
        return cls._valid_turn(state.get("turn"))

    def parse(self, lines, state, ctx):
        for off, raw in lines:
            d = load(raw)
            sid = state.get("sid") or ctx.fallback_sid
            if d is None:
                yield unparseable(sid, raw, off, state)
                continue
            t = d.get("type") or "unknown"
            p = d.get("payload") if isinstance(d.get("payload"), dict) else {}
            o = d.get("ordinal")
            native = str(o) if isinstance(o, int) else occ_native(state, raw)
            pt = p.get("type") if isinstance(p.get("type"), str) else None
            turn = self._record_turn(p, state)
            base = dict(sid=sid, native=native, g=0, thread=None, turn=turn, ts=parse_ts(d.get("timestamp")),
                        cwd=state.get("cwd"), parent=None, off=off, len=len(raw))

            if t == "session_meta":
                if not state.get("sid"):
                    sid = p.get("id") or sid
                    src = p.get("source")
                    hb = p.get("history_base") if isinstance(p.get("history_base"), dict) else {}
                    parent, pkind, fend = None, None, None
                    if (hb.get("thread_id") == sid or p.get("forked_from_id") == sid) and ctx.file_tag:
                        # A continuation file of the same thread: it continues the ordinal sequence
                        # but can branch from an ordinal the earlier file also kept writing, so
                        # (thread, ordinal) is not unique across files. Its events get their own
                        # session id: <thread>_<segment>, as in the file name. Not a replay.
                        parent, pkind = sid, "continuation"
                        fend = hb.get("end_ordinal_exclusive") or p.get("forked_from_ordinal_exclusive")
                        sid = "%s_%s" % (sid, ctx.file_tag)
                    state["sid"] = sid
                    state["tsrc"] = p.get("thread_source")
                    if p.get("cwd"):
                        state["cwd"] = p["cwd"]
                    if pkind == "continuation":
                        pass
                    elif p.get("forked_from_id") or hb.get("thread_id"):
                        parent = p.get("forked_from_id") or hb.get("thread_id")
                        pkind = "fork"
                        fend = p.get("forked_from_ordinal_exclusive") or hb.get("end_ordinal_exclusive")
                    elif p.get("parent_thread_id"):
                        parent, pkind = p.get("parent_thread_id"), "subagent"
                    yield ("sess", sid, dict(cwd=p.get("cwd"), source=src if isinstance(src, str) else jdump(src),
                                             thread_source=p.get("thread_source"), parent_sid=parent,
                                             parent_kind=pkind, fork_end=fend))
                    base.update(sid=sid, cwd=state.get("cwd"))
                summary = "session_meta id=%s cwd=%s source=%s thread_source=%s forked_from=%s" % (
                    p.get("id"), p.get("cwd"), jdump(p.get("source"))[:200], p.get("thread_source"), p.get("forked_from_id"))
                yield ("ev", dict(base, block=0, role="meta", kind="session_meta", origin="agent",
                                  content_state="readable", text=summary, hsrc=jdump({k: v for k, v in p.items() if k != "timestamp"})))
                state["prev"] = t
                continue

            if t == "turn_context":
                if p.get("cwd"):
                    state["cwd"] = p["cwd"]
                    base["cwd"] = p["cwd"]
                    yield ("sess", sid, dict(cwd=p["cwd"]))
                ctid = self._valid_turn(p.get("turn_id"))
                if ctid is None or ctid != self._valid_turn(state.get("turn")):
                    # another turn's context, or one naming no valid turn: the old turn ends;
                    # a valid id becomes the current turn, without attribution until its task_started
                    self._end_turn(state)
                    state["turn"] = base["turn"] = ctid
            elif t == "event_msg" and pt == "task_started":
                tid = self._valid_turn(p.get("turn_id"))
                state["turn"] = tid
                ta = p.get("turn_attribution") if isinstance(p.get("turn_attribution"), dict) else {}
                state["trig"] = ta.get("turn_trigger")
                state["iap"] = ta.get("initiating_agent_path")
                state["trig_turn"] = tid
                state["iacm"] = None
                base["turn"] = tid
            elif t == "event_msg" and pt == "task_complete":
                self._end_turn(state)

            if t == "response_item":
                yield from self._response_item(d, p, pt, base, state, ctx, raw)
                if pt == "message" and p.get("role") == "user" and self._iacm_for(state, turn):
                    state["iacm"] = None        # consumed by its turn's next user-shaped message only
            elif t == "compacted":
                text = p.get("message") if isinstance(p.get("message"), str) else ""
                yield ("ev", dict(base, block=0, role="system", kind="compacted", origin="agent",
                                  content_state="readable" if text.strip() else "unsupported",
                                  text=text or None, hsrc=jdump(p)[:200000]))
            elif t == "inter_agent_communication_metadata":
                # Outgoing communication is not provenance for the next user input.
                state["iacm"] = ([turn, "trigger_turn"] if turn and p.get("trigger_turn") is True else None)
                yield ("ev", dict(base, block=0, role="meta", kind=t, origin="agent",
                                  content_state="unsupported", text=None, hsrc=jdump(p)))
            else:
                kind = t + ("/" + pt if pt else "")
                yield ("ev", dict(base, block=0, role="meta", kind=kind, origin="agent",
                                  content_state="unsupported", text=None, hsrc=jdump(p)[:200000]))
            state["prev"] = t

    def _response_item(self, d, p, pt, base, state, ctx, raw):
        if pt == "message":
            role = p.get("role") or "unknown"
            ct = p.get("content")
            if isinstance(ct, str):
                ct = [{"type": "input_text", "text": ct}]
            if not isinstance(ct, list) or not ct:
                enc = bool(p.get("encrypted_content"))
                yield ("ev", dict(base, block=0, role=role, kind="text", origin="agent" if role != "user" else "unknown",
                                  content_state="encrypted" if enc else "unsupported", text=None,
                                  hsrc=p.get("encrypted_content") or jdump(p)))
                return
            full = flatten_text(ct)
            for i, b in enumerate(ct):
                if not isinstance(b, dict):
                    b = {"type": "input_text", "text": str(b)}
                bt = b.get("type")
                ev = dict(base, block=i)
                if bt in ("input_text", "output_text", "text"):
                    text = b.get("text") or ""
                    if role == "user":
                        origin = self.user_origin(d, p, full, base.get("turn"), state, ctx)
                        kind = "text"
                    elif role == "developer" or role == "system":
                        origin, kind = "agent", "instructions"
                    else:
                        origin, kind = "agent", "text"
                    ev.update(role=role, kind=kind, origin=origin, content_state="readable", text=text)
                else:
                    ev.update(role=role, kind=bt or "block", origin="agent" if role != "user" else "unknown",
                              content_state="unsupported", text=None, hsrc=jdump(b)[:100000])
                yield ("ev", ev)
        elif pt == "reasoning":
            parts = []
            for key in ("summary", "content"):
                v = p.get(key)
                if isinstance(v, list):
                    for b in v:
                        if isinstance(b, dict) and isinstance(b.get("text"), str) and b["text"].strip():
                            parts.append(b["text"])
            if parts:
                yield ("ev", dict(base, block=0, role="assistant", kind="reasoning", origin="agent",
                                  content_state="readable", text="\n\n".join(parts)))
            else:
                yield ("ev", dict(base, block=0, role="assistant", kind="reasoning", origin="agent",
                                  content_state="encrypted" if p.get("encrypted_content") else "unsupported",
                                  text=None, hsrc=p.get("encrypted_content") or jdump(p)))
        elif pt in TOOL_CALLS:
            name = p.get("name") or pt
            if p.get("namespace"):
                name = "%s.%s" % (p["namespace"], name)
            args = p.get("arguments")
            if args is None:
                args = p.get("input")
            if args is None:
                args = p.get("action")
            if not isinstance(args, str):
                args = jdump(args)
            yield ("ev", dict(base, block=0, role="assistant", kind="tool_call", origin="agent",
                              content_state="readable", text=(name + " " + args).strip(), tool=name,
                              call_id=p.get("call_id") or p.get("id")))
        elif isinstance(pt, str) and pt.endswith("_output"):
            out = p.get("output")
            text = out if isinstance(out, str) else flatten_text(out) if isinstance(out, list) else jdump(out)
            yield ("ev", dict(base, block=0, role="tool", kind="tool_result", origin="agent",
                              content_state="readable", text=text, call_id=p.get("call_id"), tool=p.get("name")))
        elif pt == "agent_message":
            text = flatten_text(p.get("content"))
            yield ("ev", dict(base, block=0, role="agent", kind="agent_message", origin="agent",
                              content_state="readable", text=text,
                              tool="%s>%s" % (p.get("author"), p.get("recipient"))))
        elif pt == "compaction":
            yield ("ev", dict(base, block=0, role="system", kind="compaction", origin="agent",
                              content_state="encrypted" if p.get("encrypted_content") else "unsupported",
                              text=None, hsrc=p.get("encrypted_content") or jdump(p)))
        else:
            yield ("ev", dict(base, block=0, role="meta", kind="response_item/%s" % pt, origin="agent",
                              content_state="unsupported", text=None, hsrc=jdump(p)[:200000]))
