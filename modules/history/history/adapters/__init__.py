"""Client adapters. Each turns archived JSONL lines into index events.

An adapter's parse(lines, state, ctx) yields:
  ("sess", sid, {meta})   session metadata (first value wins for each field)
  ("ev", {...})           one event per content block; every record yields at least one

Event dict keys: sid, native, block, g, thread, turn, ts, role, kind, origin, cwd,
content_state, text, tool, call_id, parent, off, len, hsrc (optional content key for
similarity hashing when there is no text).
"""

from .claude_code import ClaudeCode
from .codex import Codex
from .antigravity import Antigravity
from .mail import Mail

ADAPTERS = {"claude-code": ClaudeCode, "codex": Codex, "antigravity": Antigravity, "mail": Mail}


def get(client):
    return ADAPTERS[client]()
