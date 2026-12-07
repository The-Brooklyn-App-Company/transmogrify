"""Configuration: every machine-specific binding comes from a TOML file outside
the package (default ~/.continuity/config.toml, or $CONTINUITY_CONFIG)."""

import os
import re

from . import tomlmini

DEFAULT_PATH = "~/.continuity/config.toml"

DEFAULTS = {
    "data_dir": "~/.continuity",
    "raw_dir": "",          # default <data_dir>/raw
    "db_path": "",          # default <data_dir>/history.db
    "display_tz": "UTC",
    "ingest": {
        "tool_cap": 8000,       # chars of tool call/output text kept in the index
        "instructions_cap": 8000,
        "chunk_bytes": 32 * 1024 * 1024,
        "verify_after_hour": 3,  # local hour after which the daily verify may run
        "verify_every_hours": 20,
        "segment_bytes": 4 * 1024 * 1024,   # archive segment size: backups re-copy only the newest segment
    },
    "tools": {"zstd": ""},
    "origin": {"agent_patterns": [], "injected_patterns": []},
    "lanes": {"operator_homes": "", "default_scope": "unknown", "worktree_roots": []},
    "lane": [],
    "source": [],
    "conversation": [],
    "backup": {
        "time_machine": False,          # verify checks TM inclusion and backup freshness
        "max_backup_age_hours": 26,
        "exclude_index": False,         # keep the live index dir out of the backup (rebuildable)
    },
    "verify": {"findings_dir": "", "keep_days": 30},
}


def _x(p):
    return os.path.abspath(os.path.expanduser(p)) if p else p


def _merge(base, over):
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            out[k] = _merge(base[k], v)
        else:
            out[k] = v
    return out


class Config:
    def __init__(self, data, path=None):
        self.path = path
        d = _merge(DEFAULTS, data)
        self.d = d
        self.data_dir = _x(d["data_dir"])
        self.raw_dir = _x(d["raw_dir"]) or os.path.join(self.data_dir, "raw")
        self.db_path = _x(d["db_path"]) or os.path.join(self.data_dir, "history.db")
        self.display_tz = d["display_tz"]
        self.ingest = d["ingest"]
        self.zstd = _x(d["tools"].get("zstd", ""))
        self.backup = dict(d["backup"])
        self.verify = dict(d["verify"])
        self.verify["findings_dir"] = _x(self.verify.get("findings_dir", ""))
        self.sources = []
        for s in d["source"]:
            self.sources.append({
                "client": s["client"],
                "root": _x(s["root"]),
                "include": list(s.get("include", ["*.jsonl"])),
                "recursive": bool(s.get("recursive", True)),
                "recipient": s.get("recipient"),
            })
        o = d["origin"]
        self.agent_patterns = [re.compile(p, re.S) for p in o.get("agent_patterns", [])]
        self.injected_patterns = [re.compile(p, re.S) for p in o.get("injected_patterns", [])]
        self._lanes = []
        for ln in d["lane"]:
            self._lanes.append({
                "name": ln["name"],
                "paths": [_x(p) for p in ln.get("paths", [])],
                "repos": list(ln.get("repos", [])),
                "scope": ln.get("scope", d["lanes"]["default_scope"]),
            })
        self._conversations = {}
        for binding in d["conversation"]:
            key = (binding["client"], binding["id"])
            if not all(isinstance(value, str) and value for value in key):
                raise ValueError("conversation bindings need nonempty client and id")
            if key in self._conversations:
                raise ValueError("duplicate conversation binding")
            if self._by_name(binding["lane"]) is None:
                raise ValueError("conversation binding names an unconfigured lane")
            self._conversations[key] = binding["lane"]
        mail_sources = []
        for source in self.sources:
            if source["client"] != "mail":
                continue
            recipient = source["recipient"]
            if not (isinstance(recipient, str) and recipient.strip()):
                raise ValueError("mail sources require an explicit recipient")
            real_root = os.path.realpath(source["root"])
            recursive = source["recursive"]
            for prev_root, prev_recursive, prev_recipient in mail_sources:
                if prev_recipient == recipient:
                    continue
                if real_root == prev_root:
                    raise ValueError("conflicting mail source recipients for root")
                try:
                    common = os.path.commonpath((real_root, prev_root))
                except ValueError:
                    common = None
                if (common == prev_root and prev_recursive) or (common == real_root and recursive):
                    raise ValueError("overlapping mail source roots have conflicting recipients")
            mail_sources.append((real_root, recursive, recipient))
        self.operator_homes = _x(d["lanes"].get("operator_homes", ""))
        self.worktree_roots = [_x(p) for p in d["lanes"].get("worktree_roots", [])]
        self.default_scope = d["lanes"]["default_scope"]
        self._lane_cache = {}

    # ---- lane / scope -------------------------------------------------
    def lane_for(self, cwd):
        """(lane, scope) for a working directory; (None, default_scope) if unmapped."""
        if not cwd:
            return (None, self.default_scope)
        hit = self._lane_cache.get(cwd)
        if hit is not None:
            return hit
        res = self._resolve_lane(cwd)
        self._lane_cache[cwd] = res
        return res

    def _by_name(self, name):
        for ln in self._lanes:
            if ln["name"] == name:
                return ln
        return None

    def _resolve_lane(self, cwd):
        best = None
        for ln in self._lanes:
            for p in ln["paths"]:
                if cwd == p or cwd.startswith(p.rstrip("/") + "/"):
                    if best is None or len(p) > best[0]:
                        best = (len(p), ln)
        if best:
            return (best[1]["name"], best[1]["scope"])
        if self.operator_homes and cwd.startswith(self.operator_homes.rstrip("/") + "/"):
            name = cwd[len(self.operator_homes.rstrip("/")) + 1:].split("/")[0]
            ln = self._by_name(name)
            return (name, ln["scope"] if ln else self.default_scope)
        for root in self.worktree_roots:
            if cwd.startswith(root.rstrip("/") + "/"):
                parts = cwd[len(root.rstrip("/")) + 1:].split("/")
                for part in parts[:3]:
                    for ln in self._lanes:
                        if part in ln["repos"]:
                            return (ln["name"], ln["scope"])
        return (None, self.default_scope)

    def session_lane(self, client, sid, cwd=None, recipient=None):
        """Explicit bindings win; unknown conversations are never assigned by wording."""
        name = self._conversations.get((client, sid))
        if name is None and client == "mail":
            name = recipient
        lane = self._by_name(name) if name else None
        if lane:
            return lane["name"], lane["scope"]
        return self.lane_for(cwd)

    def lane_names(self):
        return [ln["name"] for ln in self._lanes]


def load(path=None):
    path = path or os.environ.get("CONTINUITY_CONFIG") or DEFAULT_PATH
    path = _x(path)
    data = tomlmini.load(path) if os.path.exists(path) else {}
    return Config(data, path if os.path.exists(path) else None)
