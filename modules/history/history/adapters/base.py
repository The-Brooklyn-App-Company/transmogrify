import json

from ..util import line_hash, parse_ts


class Ctx:
    """Per-file parse context."""

    def __init__(self, fallback_sid, agent_patterns=(), injected_patterns=(), file_tag=None, recipient=None):
        self.fallback_sid = fallback_sid
        self.recipient = recipient
        self.file_tag = file_tag          # e.g. a Codex continuation segment id from the file name
        self.agent_patterns = agent_patterns
        self.injected_patterns = injected_patterns

    def matches(self, pats, text):
        if not text:
            return False
        head = text[:4000]
        return any(p.search(head) for p in pats)


def occ_native(state, raw):
    """Identity for a record with no native id: hash of its raw bytes plus its occurrence
    number among identical lines earlier in the same source file. Stable across appends,
    rewrites (re-read from offset 0) and rebuilds, and two separate identical-looking
    records stay two events."""
    h = line_hash(raw)
    occ = state.setdefault("occ", {})
    n = occ.get(h, 0)
    occ[h] = n + 1
    return h if n == 0 else "%s#%d" % (h, n)


def unparseable(sid, raw, off, state):
    return ("ev", dict(sid=sid, native=occ_native(state, raw), block=0, g=0, ts=None, role="meta",
                       kind="unparseable", origin="unknown", content_state="unsupported",
                       text=None, off=off, len=len(raw), hsrc=raw))


def load(raw):
    try:
        d = json.loads(raw)
    except ValueError:
        return None
    return d if isinstance(d, dict) else None


__all__ = ["Ctx", "unparseable", "load", "line_hash", "occ_native", "parse_ts"]
