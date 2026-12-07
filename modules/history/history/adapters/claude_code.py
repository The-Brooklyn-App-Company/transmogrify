"""Claude Code transcripts: ~/.claude/projects/<project>/<session>.jsonl and
<project>/<session>/subagents/agent-*.jsonl."""

import os

from ..util import flatten_text, jdump
from .base import load, occ_native, parse_ts, unparseable

AGENT_ORIGIN_KINDS = {"peer", "coordinator", "task-notification", "channel", "hook", "scheduled", "system"}
AGENT_TURN_ORIGINS = {"peer", "task_notification", "scheduled", "coordinator", "system", "hook"}
MALFORMED = "\x00malformed"   # stands in for a supplied non-string origin value; matches no known value


def _origin_field(m, key):
    """A supplied origin value: the string as given; absent -> None; any other supplied value
    (null, [], {}, numbers, booleans, a non-object container) -> MALFORMED, which reads as an
    unrecognised value (a conflict), never as human or agent."""
    if not isinstance(m, dict) or key not in m:
        return None
    v = m[key]
    return v if isinstance(v, str) else MALFORMED


class ClaudeCode:
    client = "claude-code"

    def stream_key(self, root, path):
        rel = os.path.relpath(path, root)
        return rel[:-6] if rel.endswith(".jsonl") else rel

    def fallback_sid(self, path):
        base = os.path.basename(path)
        stem = base[:-6] if base.endswith(".jsonl") else base
        if stem.startswith("agent-"):
            # subagent file: <session>/subagents/agent-x.jsonl
            return os.path.basename(os.path.dirname(os.path.dirname(path))) or stem
        return stem

    # ---- origin -----------------------------------------------------------
    def user_origin(self, d, text, ctx):
        """human only when the record's own origin fields say human and nothing on the
        record contradicts it; a contradiction (a nonhuman flag, an unrecognised origin
        value or a matching wording pattern) gives unknown, never human. Nonhuman metadata
        alone gives agent; wording patterns alone are a tiebreak to agent."""
        human = conflict = machine = False
        o = d.get("origin")
        if isinstance(o, dict):
            kind = _origin_field(o, "kind")
        else:                               # origin not the documented object, even "human": no claim
            kind = MALFORMED if "origin" in d else None
        to = _origin_field(d, "turnOrigin")
        if kind == "human":
            human = True
        elif kind in AGENT_ORIGIN_KINDS:
            machine = True
        elif kind:
            conflict = True                 # unrecognised origin kind: no semantics established
        if to == "human":
            human = True
        elif to in AGENT_TURN_ORIGINS:
            machine = True
        elif to:
            conflict = True
        if d.get("isSidechain") or d.get("isMeta") or d.get("promptSource") == "system":
            machine = True
        if d.get("isCompactSummary") or d.get("isVisibleInTranscriptOnly"):
            machine = True
        worded = ctx.matches(ctx.injected_patterns, text) or ctx.matches(ctx.agent_patterns, text)
        if human:
            return "unknown" if (machine or conflict or worded) else "human"
        if machine or worded:
            return "agent"
        return "unknown"

    # ---- parse --------------------------------------------------------------
    def parse(self, lines, state, ctx):
        for off, raw in lines:
            d = load(raw)
            if d is None:
                yield unparseable(state.get("sid") or ctx.fallback_sid, raw, off, state)
                continue
            t = d.get("type") or "unknown"
            sid = d.get("sessionId") or state.get("sid") or ctx.fallback_sid
            if d.get("sessionId") and not state.get("sid"):
                state["sid"] = d["sessionId"]
            if d.get("cwd"):
                state["cwd"] = d["cwd"]
            uuid = d.get("uuid")
            base = dict(sid=sid, native=uuid or occ_native(state, raw), g=1 if uuid else 0,
                        thread=d.get("agentId"), turn=d.get("promptId"),
                        ts=parse_ts(d.get("timestamp")), cwd=d.get("cwd") or state.get("cwd"),
                        parent=d.get("parentUuid"), off=off, len=len(raw))
            meta = {}
            if d.get("cwd"):
                meta["cwd"] = d["cwd"]
            if d.get("entrypoint"):
                meta["source"] = d["entrypoint"]
            if t == "custom-title" and d.get("customTitle"):
                meta["title"] = d["customTitle"]
            if meta and d.get("sessionId"):
                yield ("sess", sid, meta)

            if t in ("user", "assistant"):
                yield from self._message(t, d, base, ctx)
            elif t == "queue-operation":
                op = d.get("operation")
                if op in ("enqueue", "remove") and d.get("content") is not None:
                    text = flatten_text(d.get("content"))
                    origin = "agent" if (ctx.matches(ctx.injected_patterns, text) or
                                         ctx.matches(ctx.agent_patterns, text)) else "unknown"
                    yield ("ev", dict(base, block=0, role="queue",
                                      kind="enqueue" if op == "enqueue" else "queue_remove",
                                      origin=origin, content_state="readable", text=text))
                else:
                    yield ("ev", dict(base, block=0, role="meta", kind="queue-operation/%s" % op,
                                      origin="agent", content_state="unsupported", text=None, hsrc=raw))
            elif t == "attachment" and isinstance(d.get("attachment"), dict) and \
                    d["attachment"].get("type") == "queued_command":
                a = d["attachment"]
                text = flatten_text(a.get("prompt"))
                origin = self.user_origin(a, text, ctx) if isinstance(a.get("origin"), dict) else (
                    "agent" if (ctx.matches(ctx.injected_patterns, text) or ctx.matches(ctx.agent_patterns, text))
                    else "unknown")
                yield ("ev", dict(base, block=0, role="queue", kind="queued_command", origin=origin,
                                  content_state="readable", text=text))
            else:
                st = d.get("subtype")
                if t == "attachment" and isinstance(d.get("attachment"), dict):
                    st = d["attachment"].get("type")
                kind = t + ("/" + st if isinstance(st, str) else "")
                yield ("ev", dict(base, block=0, role="meta", kind=kind, origin="agent",
                                  content_state="unsupported", text=None, hsrc=raw))

    def _message(self, t, d, base, ctx):
        m = d.get("message") if isinstance(d.get("message"), dict) else {}
        ct = m.get("content")
        if isinstance(ct, str):
            ct = [{"type": "text", "text": ct}]
        if not isinstance(ct, list) or not ct:
            yield ("ev", dict(base, block=0, role=t, kind="empty", origin="agent" if t == "assistant" else "unknown",
                              content_state="unsupported", text=None, hsrc=jdump(m)))
            return
        utext = None
        for i, b in enumerate(ct):
            if not isinstance(b, dict):
                b = {"type": "text", "text": str(b)}
            bt = b.get("type")
            ev = dict(base, block=i)
            if bt == "text":
                text = b.get("text") or ""
                if t == "user":
                    if utext is None:
                        utext = flatten_text(ct)
                    origin = self.user_origin(d, utext, ctx)
                else:
                    origin = "agent"
                ev.update(role=t, kind="text", origin=origin, content_state="readable", text=text)
            elif bt == "thinking":
                text = b.get("thinking") or ""
                ev.update(role=t, kind="thinking", origin="agent",
                          content_state="readable" if text.strip() else "encrypted",
                          text=text if text.strip() else None, hsrc=b.get("signature"))
            elif bt == "redacted_thinking":
                ev.update(role=t, kind="thinking", origin="agent", content_state="encrypted", text=None,
                          hsrc=b.get("data"))
            elif bt in ("tool_use", "server_tool_use", "mcp_tool_use"):
                name = b.get("name") or ""
                ev.update(role=t, kind="tool_call", origin="agent", content_state="readable",
                          text=(name + " " + jdump(b.get("input"))).strip(), tool=name, call_id=b.get("id"))
            elif bt in ("tool_result", "web_search_tool_result", "mcp_tool_result") or bt.endswith("_tool_result"):
                ev.update(role="tool", kind="tool_result", origin="agent", content_state="readable",
                          text=flatten_text(b.get("content")), call_id=b.get("tool_use_id"))
            else:
                ev.update(role=t, kind=bt or "block", origin="agent" if t == "assistant" else "unknown",
                          content_state="unsupported", text=None, hsrc=jdump(b)[:100000])
            yield ("ev", ev)
