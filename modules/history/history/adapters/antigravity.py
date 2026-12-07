"""Native brain/<conversation>/.system_generated/logs/transcript.jsonl records.

step_index is the native record identity. Unknown shapes remain archived and traceable;
model/usage metadata shares the existing meta-event representation, without a schema fork.
"""

import os

from ..util import jdump
from .base import load, occ_native, parse_ts, unparseable


class Antigravity:
    client = "antigravity"

    def fallback_sid(self, path):
        logs = os.path.dirname(path)
        system = os.path.dirname(logs)
        if os.path.basename(logs) == "logs" and os.path.basename(system) == ".system_generated":
            return os.path.basename(os.path.dirname(system))
        return os.path.basename(logs)

    def stream_key(self, root, path):
        # Every conversation's source has the same basename; keep archives separate.
        return self.fallback_sid(path)

    def accepts_path(self, root, path):
        # Config approves either a brain root or one exact native logs directory.
        # A nested import/copy is not another conversation at this root's depth.
        parts = os.path.relpath(path, root).split(os.sep)
        if (os.path.basename(root) == "logs"
                and os.path.basename(os.path.dirname(root)) == ".system_generated"):
            return parts == ["transcript.jsonl"]
        return (len(parts) == 4 and parts[0] not in ("", ".", "..")
                and parts[1:] == [".system_generated", "logs", "transcript.jsonl"])

    def parse(self, lines, state, ctx):
        sid = ctx.fallback_sid
        if not state.get("session_seen"):
            yield ("sess", sid, dict(source="antigravity"))
            state["session_seen"] = True
        for off, raw in lines:
            d = load(raw)
            if d is None:
                yield unparseable(sid, raw, off, state)
                continue
            step = d.get("step_index")
            native = str(step) if type(step) is int and step >= 0 else occ_native(state, raw)
            t = d.get("type")
            base = dict(sid=sid, native=native, g=0, ts=parse_ts(d.get("created_at")),
                        off=off, len=len(raw))
            truncated = d.get("truncated_fields")
            truncated = truncated if isinstance(truncated, list) else []
            source = d.get("source")
            if t == "USER_INPUT":
                role, kind = "user", "text"
                text = d.get("content") if isinstance(d.get("content"), str) else ""
                if source == "USER_EXPLICIT":
                    origin = "unknown" if (not text or ctx.matches(ctx.injected_patterns, text) or
                                           ctx.matches(ctx.agent_patterns, text)) else "human"
                else:
                    origin = "agent" if source in ("MODEL", "SYSTEM", "SYSTEM_SDK") else "unknown"
            elif t == "PLANNER_RESPONSE":
                role, kind, origin = "assistant", "text", "agent"
            elif t in ("SYSTEM_MESSAGE", "CHECKPOINT", "ERROR_MESSAGE", "GENERIC"):
                role, kind, origin = "meta", t, "agent"
            else:
                yield ("ev", dict(base, block=0, role="meta", kind=t if isinstance(t, str) else "unknown",
                                  origin="unknown", content_state="unsupported", text=None, hsrc=jdump(d)))
                continue

            def event(block, role, kind, value, field, **extra):
                readable = isinstance(value, str) and bool(value)
                return ("ev", dict(base, block=block, role=role, kind=kind, origin=origin if block == 0 else "agent",
                                   content_state=("truncated" if field in truncated else "readable")
                                   if readable else "unsupported", text=value if readable else None,
                                   hsrc=jdump(d) if not readable else None, **extra))

            content = d.get("content") if t != "ERROR_MESSAGE" else d.get("error")
            # Fixed slots keep text identity stable whether optional fields are present or absent.
            yield event(0, role, kind, content, "content" if t != "ERROR_MESSAGE" else "error")
            if "thinking" in d:
                yield event(1, "assistant", "thinking", d["thinking"], "thinking")
            metadata = {k: d[k] for k in ("source", "status", "model", "input_tokens",
                        "cache_read_tokens", "output_tokens") if k in d}
            if metadata:
                # Metadata is machine-produced even on a USER_EXPLICIT record.
                yield ("ev", dict(base, block=2, role="meta", kind="metadata", origin="agent",
                                  content_state="readable", text=jdump(metadata)))
            calls = d.get("tool_calls")
            calls = calls if isinstance(calls, list) else ([calls] if calls is not None else [])
            for i, call in enumerate(calls):
                if isinstance(call, dict) and isinstance(call.get("name"), str):
                    args = call.get("args")
                    text = call["name"] + " " + (args if isinstance(args, str) else jdump(args))
                    call_id = call.get("id") or call.get("call_id")
                    yield event(3 + i, "assistant", "tool_call", text, "tool_calls",
                                tool=call["name"], call_id=call_id if isinstance(call_id, str) else None)
                else:
                    yield event(3 + i, "meta", "tool_call", None, "tool_calls")
            if d.get("media"):
                yield event(3 + len(calls), role, "media", None, "media")
