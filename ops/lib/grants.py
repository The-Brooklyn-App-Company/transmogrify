#!/usr/bin/python3 -I
"""grants.py - one client-neutral grants file, native projections, one three-state check.

Run through ops/grants.sh, which loads the profile and passes every path in the environment:
  GRANTS_SOURCE           the grants file (Markdown; format in docs/operations/grants.md)
  GRANTS_REGISTRY         operators/REGISTRY.tsv (key, name, home, session, client)
  GRANTS_ORACLE_KEY       the Oracle's registry key
  GRANTS_ACCEPTED         the accepted-state ledger (TSV)
  GRANTS_CLAUDE_SETTINGS  the Claude Code settings file that holds autoMode.allow
  GRANTS_CODEX_BIN        the Codex CLI
  GRANTS_STATE            a state directory for the writer lock and the log
  CODEX_HOME              the Codex user folder (never written)

Never prints a config file, a policy or the model catalog: hashes, lengths and origins only. No network, no
Keychain, no Apple Events. Codex readback is a local `codex app-server` over stdio (initialize, config/read,
configRequirements/read). Antigravity projection is experimental/target: structural native-loadability within the
24000-byte always-on rule cap is checked locally; no live runtime readback or switch gate passes in this slice.
Standard library only.
"""
import datetime
import fcntl
import hashlib
import json
import os
import re
import select
import signal
import stat
import subprocess
import sys
import tempfile
import time

# The kit's exit codes: 0 ok; 1 findings or a failure (not synchronized); 2 usage or an invalid grants file;
# 3 busy (another render holds the writer lock).
E_OK, E_FINDINGS, E_FAIL, E_USAGE, E_BUSY = 0, 1, 1, 2, 3


class Fail(Exception):
    """A refusal or failure with a message for the person; code is the exit status."""

    def __init__(self, msg, code=E_FAIL):
        Exception.__init__(self, msg)
        self.code = code


def env(name, default=None):
    v = os.environ.get(name, default)
    if v is None:
        raise Fail("%s is not set (run through ops/grants.sh)" % name, E_USAGE)
    return v


SOURCE = env("GRANTS_SOURCE", "")
SOURCE_FORMAT = os.environ.get("GRANTS_SOURCE_FORMAT", "canonical")
PROVIDERS_SOURCE = os.environ.get("GRANTS_PROVIDERS_SOURCE", "")
REG = env("GRANTS_REGISTRY", "")
ORACLE = os.environ.get("GRANTS_ORACLE_KEY", "oracle")
ACCEPTED = env("GRANTS_ACCEPTED", "")
CLAUDE_SETTINGS = env("GRANTS_CLAUDE_SETTINGS", "")
CODEX = os.environ.get("GRANTS_CODEX_BIN", "codex")
CODEX_HOME = os.environ.get("CODEX_HOME") or os.path.join(os.environ.get("HOME", "/nonexistent"), ".codex")
STATE = env("GRANTS_STATE", "")
REVIEW_SLUG = os.environ.get("GRANTS_CODEX_REVIEW_SLUG", "codex-auto-review")
READBACK_TIMEOUT = int(os.environ.get("GRANTS_READBACK_TIMEOUT", "45"))
TODAY = os.environ.get("GRANTS_TODAY") or datetime.date.today().isoformat()
# Managed requirement keys a person has checked and found to set no reviewer policy (profile key
# grants_managed_requirements_ok, comma-separated).
REQUIREMENTS_OK = [k.strip() for k in os.environ.get("GRANTS_MANAGED_REQUIREMENTS_OK", "").split(",") if k.strip()]

BEGIN = "# >>> transmogrify grants: managed by ops/grants.sh from the grants file; do not edit by hand >>>"
END = "# <<< transmogrify grants <<<"
AGENTS_BEGIN = "<!-- GRANTS:BEGIN managed by ops/grants.sh from the grants file; do not edit by hand -->"
AGENTS_END = "<!-- GRANTS:END -->"
AGY_CONTINUED = os.path.join(".agents", "rules", "AGENTS-continued.md")
AGY_CONTINUED_BEGIN = "<!-- AGENTS-CONTINUED:BEGIN managed by ops/grants.sh from the grants file; do not edit by hand -->"
AGY_CONTINUED_END = "<!-- AGENTS-CONTINUED:END -->"
AGY_CONTINUED_HEADING = "# AGENTS.md, continued (Antigravity rule-size cap)"
AGY_FRONTMATTER = "---\ntrigger: always_on\n---\n"
AGY_RULE_CAP = 24000
AGY_RULE_SAFE = 23000
CODEX_GRANTS_WARN_BYTES = 14336
CODEX_INSTRUCTIONS_MAX_BYTES = 28672
CODEX_CITATION_NOTE = (
    "Citations below reference owner-approved standing grants; "
    "verbatim owner quotes and full source evidence remain in the canonical grants file."
)
AGY_INCLUDE_RE = re.compile(r"@\[[^\]\n]*\]\(")
TAG_RE = re.compile(r" \[grant:([a-z0-9][a-z0-9-]*)\]$")
SECTION_RE = re.compile(r"^(Allowed|Limits|Does NOT cover)\b[^\n]*:$")
MANAGED_LAYERS = ("mdm", "enterpriseManaged", "legacyManagedConfigTomlFromFile", "legacyManagedConfigTomlFromMdm")
ONE_OFF_MAX_DAYS = 14
LOG_READ_MAX = 1 << 20
SURFACE_READ_MAX = 1 << 20
MEMORY_INDEX_SURFACES = ("MEMORY.md", "memory/MEMORY.md")


def sha(text):
    return hashlib.sha256(text.encode("utf-8") if isinstance(text, str) else text).hexdigest()


def short(h):
    return (h or "none")[:12]


def log(*cols):
    if not STATE:
        return
    try:
        os.makedirs(STATE, exist_ok=True)
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with open(os.path.join(STATE, "grants.log"), "a", encoding="utf-8") as f:
            f.write("\t".join([stamp] + [str(c) for c in cols]) + "\n")
    except OSError:
        pass


_LOCK = None


def writer_lock():
    """One writer at a time; a second writer is refused, never queued."""
    global _LOCK
    if _LOCK or not STATE:
        return
    os.makedirs(STATE, exist_ok=True)
    fd = os.open(os.path.join(STATE, "grants.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise Fail("another grants render is running; try again", E_BUSY)
    _LOCK = fd


def write_temp(path, content, mode):
    """Write content to a temporary file beside path and return its name."""
    fd, tmp = tempfile.mkstemp(prefix=".grants.", dir=os.path.dirname(path) or ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:  # newline="": write the bytes as given
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
    except BaseException:
        os.unlink(tmp)
        raise
    return tmp


def generated_backup(path, before, mode):
    """One transient preimage for this render; an existing/unknown artifact is never overwritten."""
    if before is None:
        return None
    backup = path + ".bak-current-grants"
    tmp = write_temp(backup, before, mode)
    try:
        os.link(tmp, backup)  # exclusive creation, including a dangling-symlink collision
    except FileExistsError:
        raise Fail("pending generated backup already exists; preserve it and diagnose the interrupted render: %s" % backup)
    finally:
        os.unlink(tmp)
    return backup


def finish_generated_backup(backup, before, mode):
    """Remove only this call's exact preimage after its requested consistency checks passed."""
    if backup is None:
        return
    st = os.lstat(backup)
    if not stat.S_ISREG(st.st_mode) or stat.S_IMODE(st.st_mode) != mode or current(backup) != before:
        raise Fail("generated backup changed; preserved for owner disposition: %s" % backup)
    os.unlink(backup)


def current(path):
    """The file's text exactly as stored (no newline translation), or None."""
    try:
        with open(path, encoding="utf-8", newline="") as f:
            return f.read()
    except FileNotFoundError:
        return None


def replace_if_unchanged(tmp, path, expected):
    """Move tmp over path only if path still holds what the plan was made from."""
    if current(path) != expected:
        os.unlink(tmp)
        raise Fail("%s changed during the render; nothing written, run it again" % path)
    os.replace(tmp, path)


# ---- source and registry --------------------------------------------------------------------------------------------
class GrantRegistry(dict):
    """Existing registry entries plus verified role metadata; no independent registry or authority source."""
    def __init__(self, entries, roles=None):
        super().__init__(entries)
        self.roles = dict(roles) if roles is not None else None


def registry_from_lanes(rows):
    supported = {k: r for k, r in rows.items() if r["role"] in ("operator", "oracle", "bridge")}
    return GrantRegistry({k: (r["name"], r["home"]) for k, r in supported.items()},
                         {k: r["role"] for k, r in supported.items()})


def ordinary_actor_keys(reg):
    roles = getattr(reg, "roles", None)
    return [k for k in reg if roles is None or roles.get(k) in ("operator", "oracle")]


def registry():
    """{key: (name, home)} from REGISTRY.tsv, or the strict LANES table once schema v1 is active."""
    reg = {}
    lane_path = os.environ.get('GRANTS_LANES') or (
        os.environ.get('AO_LANES', '') if os.environ.get('AO_MAILROOM_VERSION') == '1' else '')
    if lane_path:
        # Isolated mode drops the script folder from sys.path; import the sibling
        # strict reader explicitly, never from PYTHONPATH or the working directory.
        here = os.path.dirname(os.path.abspath(__file__))
        if here not in sys.path:
            sys.path.insert(0, here)
        from mail_lanes import read_lanes
        try:
            rows = read_lanes(lane_path)
            reg = registry_from_lanes(rows)
        except (OSError, ValueError):
            raise Fail('strict LANES metadata unavailable', E_USAGE)
        if ORACLE not in reg or rows[ORACLE]['role'] != 'oracle':
            raise Fail('configured Oracle role mismatch', E_USAGE)
        return reg
    try:
        with open(REG, encoding="utf-8") as f:
            for line in f:
                if line.startswith("#") or not line.strip():
                    continue
                c = line.rstrip("\n").split("\t")
                if len(c) < 3:
                    continue
                home = c[2]
                if home == "~" or home.startswith("~/"):  # as the installer writes them
                    home = os.environ.get("HOME", "") + home[1:]
                if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", c[0]) and home.startswith("/"):
                    reg[c[0]] = (c[1], home)
    except OSError:
        raise Fail("registry: cannot read %s" % REG, E_USAGE)
    if ORACLE not in reg:
        raise Fail("registry: no row for the Oracle key '%s' in %s" % (ORACLE, REG), E_USAGE)
    return reg


def between(text, name):
    m = re.search(r"<!-- %s:begin[^>]*-->\n(.*?)<!-- %s:end -->" % (name, name), text, re.S)
    if not m:
        raise Fail("source: no <!-- %s:begin --> ... <!-- %s:end --> block" % (name, name), E_USAGE)
    return m.group(1)


def between_optional(text, name):
    nb = len(re.findall(r"<!-- %s:begin[^>]*-->" % name, text))
    ne = len(re.findall(r"<!-- %s:end -->" % name, text))
    if nb == 0 and ne == 0:
        return None
    if nb != 1 or ne != 1:
        raise Fail("source: <!-- %s:begin --> and <!-- %s:end --> must appear once as a pair" % (name, name), E_USAGE)
    return between(text, name)


def fence(lines, i, where):
    """lines[i] is '~~~text'; returns (content, index after the closing fence)."""
    j = i + 1
    while j < len(lines) and lines[j] != "~~~":
        j += 1
    if j >= len(lines):
        raise Fail("source: unclosed ~~~ fence in %s" % where, E_USAGE)
    return "\n".join(lines[i + 1:j]), j + 1


def expand_provider_references(text, path=None):
    """Resolve only explicit source placeholders from the adopter's one configured provider source."""
    placeholders = {"{providers}": "providers", "{data_limits}": "data-limits"}
    needed = [k for k in placeholders if k in text]
    if not needed:
        return text
    source = PROVIDERS_SOURCE if path is None else path
    if not source:
        raise Fail("source uses provider references but grants_providers_source is not configured", E_USAGE)
    try:
        with open(source, encoding="utf-8") as f:
            providers = f.read()
    except (OSError, UnicodeError):
        raise Fail("configured provider source is unreadable", E_USAGE)
    for token in needed:
        block = between_optional(providers, placeholders[token])
        if block is None:
            raise Fail("configured provider source lacks required reference block", E_USAGE)
        lines = block.strip().splitlines()
        if lines and lines[0] == "~~~text":
            value, end = fence(lines, 0, "provider reference")
            if end != len(lines):
                raise Fail("configured provider source has trailing reference content", E_USAGE)
        else:
            value = block.strip()
        if not value.strip() or "\n" in value.strip():
            raise Fail("configured provider source reference must contain one text line", E_USAGE)
        text = text.replace(token, value.strip())
    return text


def parse_source(path=None):
    path = path or SOURCE
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        raise Fail("source: cannot read %s" % path, E_USAGE)
    return parse_text(expand_provider_references(text), source_format=SOURCE_FORMAT)


def parse_iso_date(s):
    """Parse a strict calendar YYYY-MM-DD date, or return None if malformed/impossible."""
    if not isinstance(s, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return None
    try:
        return datetime.date(int(s[0:4]), int(s[5:7]), int(s[8:10]))
    except ValueError:
        return None


def parse_shared_exclusions(raw):
    """Parse top-level <!-- exclusions:begin --> ... <!-- exclusions:end --> bullets.

    Retains exact clause byte text and [only: keys] applicability; no macro syntax.
    """
    items = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        if not line.startswith("- "):
            raise Fail("source: shared exclusions must be '- ' bullet lines: %s" % line[:60], E_USAGE)
        body = line[2:].rstrip("\r")
        if not body.strip():
            raise Fail("source: empty bullet in shared exclusions", E_USAGE)
        only = None
        text = body
        if body.startswith("[only:"):
            m = re.match(r"^\[only:([^\]]*)\](.*)$", body)
            if not m:
                raise Fail("source: unclosed [only:] tag in shared exclusions: %s" % body[:60], E_USAGE)
            only = [x.strip() for x in m.group(1).split(",")]
            rest = m.group(2)
            text = rest[1:] if rest.startswith(" ") else rest.lstrip(" ")
        items.append({
            "raw": body,
            "text": text,
            "only": only,
            "bytes": len(text.encode("utf-8")),
        })
    return items


def shared_exclusions_for(src, key):
    """Exact shared exclusion clause texts applicable to registry key, in source order."""
    out = []
    for item in src.get("shared_exclusions") or []:
        if item["only"] is None or key in item["only"]:
            if item["text"] not in out:
                out.append(item["text"])
    return out


def grant_legacy_reasons(g):
    """Explicit compatibility gaps for a grant; empty list means typed lifecycle metadata is complete."""
    reasons = []
    if g.get("kind") is None:
        reasons.append("missing_kind")
    if g.get("expires") == "never":
        reasons.append("legacy_expires_never")
    if g.get("legacy_implicit_standing"):
        reasons.append("legacy_implicit_standing")
    if any("@include" in b for s in g.get("sections") or [] for b in s.get("bullets") or []):
        reasons.append("legacy_include")
    return reasons


def parse_text(text, *, source_format="canonical"):
    """Parse already-bounded source text without reopening a caller-owned path."""
    if not isinstance(text, str):
        raise Fail("source: expected text", E_USAGE)
    if source_format not in ("canonical", "legacy-standing"):
        raise Fail("source format must be canonical or explicitly opted-in legacy-standing", E_USAGE)
    src = {"source_format": source_format,
        "sha": sha(text),
        "baselines": {},
        "agy_preamble": None,
        "shared_exclusions": [],
        "shared_exclusions_raw": None,
        "grants": [],
    }
    for line in between(text, "baselines").splitlines():
        c = [x.strip() for x in line.strip().strip("|").split("|")]
        if len(c) == 4 and re.fullmatch(r"[0-9a-f]{64}", c[1]):
            src["baselines"][c[1]] = {"cli": c[0], "bytes": c[2], "verified": c[3]}
        elif len(c) == 5 and re.fullmatch(r"[0-9a-f]{64}", c[1]) and re.fullmatch(r"[0-9a-f]{64}", c[2]):
            src["baselines"][c[2]] = {"cli": c[0], "cli_sha": c[1], "bytes": c[3], "verified": c[4]}
    pre = between(text, "preamble").splitlines()
    if "~~~text" not in pre:
        raise Fail("source: the preamble block has no ~~~text fence", E_USAGE)
    src["preamble"], _ = fence(pre, pre.index("~~~text"), "preamble")
    agy_pre_raw = between_optional(text, "agy-preamble")
    if agy_pre_raw is not None:
        ap = agy_pre_raw.splitlines()
        if "~~~text" not in ap:
            raise Fail("source: the agy-preamble block has no ~~~text fence", E_USAGE)
        src["agy_preamble"], _ = fence(ap, ap.index("~~~text"), "agy-preamble")
    grants_raw = between(text, "grants")
    if re.search(r"<!-- exclusions:(?:begin|end)", grants_raw):
        raise Fail("source: shared exclusions block must be top-level, outside grants", E_USAGE)
    excl_raw = between_optional(text, "exclusions")
    if excl_raw is not None:
        src["shared_exclusions_raw"] = excl_raw
        src["shared_exclusions"] = parse_shared_exclusions(excl_raw)
    chunks = re.split(r"^### grant: *", grants_raw, flags=re.M)
    if chunks[0].strip():
        raise Fail("source: text before the first '### grant:' in the grants block", E_USAGE)
    for chunk in chunks[1:]:
        grant = parse_grant(chunk)
        if source_format == "legacy-standing" and grant.get("kind") is None and grant.get("expires") is None:
            # This explicitly selected older schema had implicit standing duration.
            # Preserve that old meaning as a reported migration gap; never classify it as a new general grant.
            grant["expires"] = "standing"
            grant["legacy_implicit_standing"] = True
        src["grants"].append(grant)
    return src


def parse_grant(chunk):
    lines = chunk.split("\n")
    gid = lines[0].strip()
    g = {
        "id": gid,
        "title": "",
        "actors": [],
        "kind": None,
        "codex": None,
        "codex_reason": "",
        "agy": None,
        "agy_reason": "",
        "agy_text": None,
        "words": [],
        "sections": [],
        "claude": None,
        "expires": None,
        "why_new_id": None,
    }
    i, cur = 1, None
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        if line == "Claude:":
            i += 1
            while i < len(lines) and not lines[i].strip():
                i += 1
            if i >= len(lines) or lines[i] != "~~~text":
                raise Fail("grant %s: 'Claude:' must be followed by a ~~~text fence" % gid, E_USAGE)
            g["claude"], i = fence(lines, i, "grant " + gid)
            cur = None
            continue
        if line == "Antigravity:":
            if g["agy_text"] is not None:
                raise Fail("grant %s: duplicate 'Antigravity:' block" % gid, E_USAGE)
            i += 1
            while i < len(lines) and not lines[i].strip():
                i += 1
            if i >= len(lines) or lines[i] != "~~~text":
                raise Fail("grant %s: 'Antigravity:' must be followed by a ~~~text fence" % gid, E_USAGE)
            g["agy_text"], i = fence(lines, i, "grant " + gid)
            cur = None
            continue
        if SECTION_RE.match(line):
            cur = {"kind": SECTION_RE.match(line).group(1), "header": line, "bullets": []}
            g["sections"].append(cur)
        elif line.startswith("- ") and cur is not None:
            cur["bullets"].append(line[2:].strip())
        elif line.startswith("- "):
            k, sep, v = line[2:].partition(":")
            if not sep:
                raise Fail("grant %s: field line without 'key:': %s" % (gid, line[:60]), E_USAGE)
            k, v = k.strip(), v.strip()
            if k == "title":
                g["title"] = v
            elif k == "actors":
                g["actors"] = [a.strip() for a in v.split(",") if a.strip()]
            elif k == "kind":
                if g["kind"] is not None:
                    raise Fail("grant %s: duplicate kind field" % gid, E_USAGE)
                g["kind"] = v
            elif k == "codex":
                g["codex"] = v.split()[0].lower() == "yes" if v else None
                g["codex_reason"] = v
            elif k == "agy":
                tok = v.split()[0].lower() if v else ""
                g["agy"] = True if tok == "yes" else (False if tok == "no" else "invalid")
                g["agy_reason"] = v
            elif k == "expires":
                if g["expires"] is not None:
                    raise Fail("grant %s: duplicate expires field" % gid, E_USAGE)
                g["expires"] = v
            elif k == "why-new-id":
                if g["why_new_id"] is not None:
                    raise Fail("grant %s: duplicate why-new-id field" % gid, E_USAGE)
                g["why_new_id"] = v
            elif k == "words":
                parts = [p.strip() for p in v.split(" | ", 2)]
                if len(parts) != 3:
                    raise Fail("grant %s: words must be 'date | provenance | quote'" % gid, E_USAGE)
                g["words"].append({"date": parts[0], "prov": parts[1], "quote": parts[2]})
            else:
                raise Fail("grant %s: unknown field '%s'" % (gid, k), E_USAGE)
        else:
            raise Fail("grant %s: unexpected line: %s" % (gid, line[:60]), E_USAGE)
        i += 1
    return g


def expired(g, today=None):
    exp = g.get("expires")
    if exp in (None, "never", "standing"):
        return False
    ref = TODAY if today is None else today
    return exp < ref


def live(src, today=None):
    """The grants that render: every grant that has not expired."""
    return [g for g in src["grants"] if not expired(g, today=today)]


def expired_journal_lines(src, today=None):
    """One journal-ready line per expired grant (printed at actual renders; never mutates any journal)."""
    ref = TODAY if today is None else today
    out = []
    for g in src["grants"]:
        if expired(g, today=ref):
            kind = g.get("kind") or "legacy"
            out.append(
                "journal: %s expired grant %s (%s; expired %s; dropped from live render)" % (
                    ref, g["id"], kind, g["expires"])
            )
    return out


def expand(actors, reg, *, oracle=None):
    oracle = ORACLE if oracle is None else oracle
    out = []
    for a in actors:
        if a in ("operators", "lanes"):
            out += [k for k in ordinary_actor_keys(reg) if k != oracle]
        elif a == "oracle":
            out.append(oracle)
        else:
            out.append(a)
    return sorted(set(out))


def validate(src, reg, *, oracle=None):
    ids = [g["id"] for g in src["grants"]]
    errs = []
    if len(set(ids)) != len(ids):
        errs.append("duplicate grant ids")
    ap = src.get("agy_preamble")
    if ap is not None:
        if not ap.strip():
            errs.append("agy-preamble must not be empty")
        if any(m in ap for m in (AGENTS_BEGIN, AGENTS_END, AGY_CONTINUED_BEGIN, AGY_CONTINUED_END)):
            errs.append("agy-preamble must not contain managed grants markers")
        if AGY_INCLUDE_RE.search(ap):
            errs.append("agy-preamble must not contain @[...](...) includes")
    if any(g["agy"] is True for g in src["grants"]) and ap is None:
        errs.append("agy: yes grants require an <!-- agy-preamble:begin --> ... <!-- agy-preamble:end --> block")
    for item in src.get("shared_exclusions") or []:
        if not item["text"].strip():
            errs.append("shared exclusions: bullet text must not be empty")
        if "@include" in item["raw"] or "[no-include]" in item["raw"]:
            errs.append("shared exclusions: @include and [no-include] are not allowed")
        if item["text"].startswith("[only:"):
            errs.append("shared exclusions: repeated [only:] prefix is not allowed")
        if item["only"] is not None:
            if not item["only"] or any(not k for k in item["only"]):
                errs.append("shared exclusions: [only:] must name one or more exact registry keys")
            else:
                for k in item["only"]:
                    if k not in reg:
                        errs.append("shared exclusions: [only: %s] names an unknown registry key" % k)
    byid = {g["id"]: g for g in src["grants"]}
    for g in src["grants"]:
        p = "grant %s: " % g["id"]
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", g["id"]):
            errs.append(p + "bad id (lowercase letters, digits and dashes)")
        if not g["title"]:
            errs.append(p + "no title")
        if not g["actors"]:
            errs.append(p + "no actors")
        for a in g["actors"]:
            if a not in ("operators", "lanes", "oracle") and a not in reg:
                errs.append(p + "actor '%s' is not operators, oracle or a registry key" % a)
        if g["codex"] is None:
            errs.append(p + "codex: must start with yes or no")
        if g["agy"] == "invalid":
            errs.append(p + "agy: must start with yes or no")
        elif g["agy"] is True:
            at = g["agy_text"]
            if not at or not at.strip():
                errs.append(p + "agy: yes needs an explicit non-empty Antigravity: ~~~text block")
            else:
                if any(m in at for m in (AGENTS_BEGIN, AGENTS_END, AGY_CONTINUED_BEGIN, AGY_CONTINUED_END)):
                    errs.append(p + "Antigravity text must not contain managed grants markers")
                if AGY_INCLUDE_RE.search(at):
                    errs.append(p + "Antigravity text must not contain @[...](...) includes")
        elif g["agy_text"] is not None:
            errs.append(p + "agy is not yes, so it must not carry an Antigravity block")
        if g.get("why_new_id") is not None and not g["why_new_id"].strip():
            errs.append(p + "why-new-id: must be a non-empty factual explanation")
        if not g["words"]:
            errs.append(p + "no words (the owner's verbatim grant)")
        word_dates = []
        words_dates_valid = True
        for w in g["words"]:
            wd = parse_iso_date(w["date"])
            if wd is None:
                errs.append(p + "words date '%s' is not a valid calendar YYYY-MM-DD date" % w["date"])
                words_dates_valid = False
            else:
                word_dates.append(wd)
        kind = g.get("kind")
        exp = g.get("expires")
        if kind is not None:
            if kind not in ("general", "one-off"):
                errs.append(p + "kind: must be general or one-off")
            if not exp:
                errs.append(p + "expires: must be standing or YYYY-MM-DD")
            elif exp == "never":
                errs.append(p + "expires: typed grant must use standing or YYYY-MM-DD (not legacy 'never')")
            elif exp == "standing":
                if kind == "one-off":
                    errs.append(p + "one-off grant requires a finite YYYY-MM-DD expires date (within %d calendar days of newest words date)" % ONE_OFF_MAX_DAYS)
            else:
                exp_date = parse_iso_date(exp)
                if exp_date is None:
                    errs.append(p + "expires: invalid or impossible YYYY-MM-DD date '%s'" % exp)
                elif kind == "one-off" and word_dates and words_dates_valid:
                    newest = max(word_dates)
                    delta = (exp_date - newest).days
                    if delta < 0:
                        errs.append(p + "one-off expires (%s) precedes newest words date (%s)" % (exp, newest.isoformat()))
                    elif delta > ONE_OFF_MAX_DAYS:
                        errs.append(p + "one-off expires (%s) is %d calendar days after newest words date (%s); max is %d" % (
                            exp, delta, newest.isoformat(), ONE_OFF_MAX_DAYS))
        else:
            # Explicit legacy read-compatibility: preserve finite dates and legacy 'never' without auto-classifying.
            if not exp:
                errs.append(p + "expires: must be YYYY-MM-DD or never")
            elif exp == "standing" and not (src.get("source_format") == "legacy-standing" and g.get("legacy_implicit_standing")):
                errs.append(p + "expires: standing requires '- kind: general'")
            elif exp not in ("never", "standing") and parse_iso_date(exp) is None:
                errs.append(p + "expires: must be YYYY-MM-DD or never (invalid date '%s')" % exp)
        c = claude_text(g, src) if kind in ("general", "one-off") else g["claude"]
        if not c:
            errs.append(p + "no Claude text")
            continue
        if "\n" in c or "[grant:" in c:
            errs.append(p + "Claude text must be one line without a [grant:] tag")
        for w in g["words"]:
            if w["quote"] not in c:
                errs.append(p + "quote not verbatim in the Claude text: %s..." % w["quote"][:40])
        kinds = [s["kind"] for s in g["sections"]]
        if g["codex"] or kind is not None:
            if not any(s["bullets"] for s in g["sections"] if s["kind"] == "Allowed"):
                errs.append(p + "codex: yes needs an Allowed list")
            if "Does NOT cover" not in kinds:
                errs.append(p + "codex: yes needs a Does NOT cover list")
            keys = expand(g["actors"], reg, oracle=oracle)
            for s in g["sections"]:
                for b in s["bullets"]:
                    m = re.match(r"\[only: *([^\]]*)\]", b)
                    if m:
                        only_keys = [x.strip() for x in m.group(1).split(",")]
                        if not only_keys or any(not k for k in only_keys):
                            errs.append(p + "[only:] must name one or more actor keys")
                        else:
                            for k in only_keys:
                                if k not in keys:
                                    errs.append(p + "[only: %s] names a key outside the actors" % k)
                    if "@include" in b:
                        if kind is not None:
                            errs.append(
                                p + "@include is retired for typed grants; move repeated exclusions to top-level "
                                "## Shared exclusions (<!-- exclusions:begin --> ... <!-- exclusions:end -->) "
                                "and keep only grant-specific items in Does NOT cover"
                            )
                            continue
                        if not re.fullmatch(r"@include +\S+", b):
                            errs.append(p + "'%s': @include stands alone (no [only:] or [no-include])" % b[:60])
                        else:
                            m = re.fullmatch(r"@include +(\S+)", b)
                            t = byid.get(m.group(1))
                            if not t or s["kind"] != "Does NOT cover":
                                errs.append(p + "@include %s: unknown grant or not in Does NOT cover" % m.group(1))
                            elif any(re.fullmatch(r"@include +\S+", x) for ts in t["sections"] for x in ts["bullets"]):
                                errs.append(p + "@include %s: nested includes are not supported" % m.group(1))
        elif g["sections"] and kind is None:
            errs.append(p + "codex: no, so it must not carry Codex clauses")
    if errs:
        raise Fail("source invalid:\n  " + "\n  ".join(errs), E_USAGE)
    return src


def load():
    reg = registry()
    return validate(parse_source(), reg), reg


# ---- Claude ---------------------------------------------------------------------------------------------------------
def claude_text(g, src):
    """Typed grants derive Claude's independent entry from the canonical clauses, never hand-maintained prose."""
    if g.get("kind") is None:
        return g["claude"]
    def labelled(bullet):
        b = re.sub(r"^\[no-include\] *", "", bullet)
        m = re.match(r"^\[only: *([^\]]+)\] *(.*)$", b)
        return ("(only actor keys %s) %s" % (m.group(1), m.group(2))) if m else b
    words = "; ".join('%s; %s: "%s"' % (w["date"], w["prov"], w["quote"]) for w in g["words"])
    actors = []
    for actor in g["actors"]:
        actors.append("operator-role actors in the configured registry, excluding the primary Oracle" if actor in ("operators", "lanes")
                      else "the jointly verified active primary Oracle" if actor == "oracle"
                      else "the exact configured actor key " + actor)
    parts = [g["title"] + " (the owner's verbatim words: " + words + ").",
             "Applies only to: " + "; ".join(actors) + "."]
    if g.get("expires") not in (None, "standing", "never"):
        parts.append("Expires: " + g["expires"] + ".")
    for section in g["sections"]:
        if section["bullets"]:
            parts.append(section["header"] + " " + " ".join("(%d) %s" % (i + 1, labelled(b))
                         for i, b in enumerate(section["bullets"])))
    shared = src.get("shared_exclusions") or []
    if shared:
        parts.append("Shared exclusions (also apply to this entry): " + " ".join(labelled(item["raw"]) for item in shared))
    return " ".join(parts)


def claude_entry(g, src):
    return "%s [grant:%s]" % (claude_text(g, src), g["id"])


def claude_head(text):
    m = re.match(r"^[^:(]+", text)
    return m.group(0).strip() if m else text


def claude_set_sha(src):
    return sha("\n".join(claude_entry(g, src) for g in live(src)))


def json_style(raw, data):
    """The json.dumps arguments that reproduce this file byte for byte, or a default."""
    for indent in (2, 4, "\t"):
        for ea in (True, False):
            out = json.dumps(data, indent=indent, ensure_ascii=ea)
            if out == raw:
                return indent, ea, ""
            if out + "\n" == raw:
                return indent, ea, "\n"
    return 2, False, None


# ---- Claude: splice autoMode.allow into the file's own text -------------------------------------------------------
# The file is rewritten only inside the autoMode.allow value (or where that key is added); every other byte, its
# formatting, key order, escapes and line endings, stays as it was. The scanner runs only on text json.loads accepted.
def _ws(t, i):
    while i < len(t) and t[i] in " \t\r\n":
        i += 1
    return i


def _value_end(t, i):
    """Index just after the JSON value that starts at t[i]."""
    if t[i] == '"':
        i += 1
        while t[i] != '"':
            i += 2 if t[i] == "\\" else 1
        return i + 1
    if t[i] in "[{":
        depth = 0
        while True:
            c = t[i]
            if c == '"':
                i = _value_end(t, i)
                continue
            if c in "[{":
                depth += 1
            elif c in "]}":
                depth -= 1
                if depth == 0:
                    return i + 1
            i += 1
    j = i
    while j < len(t) and t[j] not in ",]} \t\r\n":
        j += 1
    return j


def _members(t, i):
    """t[i] is '{': ([(key, key_start, value_start, value_end)], index of its closing '}')."""
    out = []
    i = _ws(t, i + 1)
    while t[i] != "}":
        ks, ke = i, _value_end(t, i)
        vs = _ws(t, _ws(t, ke) + 1)
        ve = _value_end(t, vs)
        out.append((json.loads(t[ks:ke]), ks, vs, ve))
        i = _ws(t, ve)
        if t[i] == ",":
            i = _ws(t, i + 1)
    return out, i


def _elements(t, i):
    """t[i] is '[': the raw text of each element, in order."""
    out = []
    i = _ws(t, i + 1)
    while t[i] != "]":
        ve = _value_end(t, i)
        out.append(t[i:ve])
        i = _ws(t, ve)
        if t[i] == ",":
            i = _ws(t, i + 1)
    return out


def _line_indent(t, pos):
    start = t.rfind("\n", 0, pos) + 1
    return re.match(r"[ \t]*", t[start:]).group(0)


def splice_allow(raw, data, new):
    """The settings text with autoMode.allow set to new and nothing else changed."""
    if raw is None:
        return json.dumps({"autoMode": {"allow": new}}, indent=2, ensure_ascii=False) + "\n"
    style = json_style(raw, data)
    ea = style[1] if style[2] is not None else False
    top = _ws(raw, 0)
    members, close = _members(raw, top)
    if style[2] is not None:
        unit = "\t" if style[0] == "\t" else " " * style[0]
    else:
        first = _line_indent(raw, members[0][1]) if members else ""
        unit = first if first and raw.rfind("\n", 0, members[0][1]) >= 0 else "  "
    nl = "\r\n" if "\r\n" in raw else "\n"

    kept = []  # (decoded, raw) of the entries already in the file: an entry kept as is keeps its own bytes

    def text(e):
        for k, (dec, rawe) in enumerate(kept):
            if dec == e:
                del kept[k]
                return rawe
        return json.dumps(e, ensure_ascii=ea)

    def arr(level):
        if not new:
            return "[]"
        inner = level + unit
        return "[" + nl + ("," + nl).join(inner + text(e) for e in new) + nl + level + "]"

    def obj(level):
        return "{" + nl + level + unit + '"allow": ' + arr(level + unit) + nl + level + "}"

    auto = [m for m in members if m[0] == "autoMode"]
    if auto:  # json.loads keeps the last of duplicate keys; so does this
        _, ks, vs, ve = auto[-1]
        level = _line_indent(raw, ks)
        if raw[vs] != "{":
            return raw[:vs] + obj(level) + raw[ve:]
        sub, sclose = _members(raw, vs)
        allow = [m for m in sub if m[0] == "allow"]
        if allow:
            _, aks, avs, ave = allow[-1]
            if raw[avs] == "[":
                kept.extend((json.loads(x), x) for x in _elements(raw, avs))
            return raw[:avs] + arr(_line_indent(raw, aks)) + raw[ave:]
        if sub:
            lv = _line_indent(raw, sub[0][1])
            return raw[:sub[0][1]] + '"allow": ' + arr(lv) + "," + nl + lv + raw[sub[0][1]:]
        return raw[:vs] + obj(level) + raw[ve:]
    if members:
        last, lv = members[-1][3], _line_indent(raw, members[0][1])
        return raw[:last] + "," + nl + lv + '"autoMode": ' + obj(lv) + raw[last:]
    return raw[:top] + "{" + nl + unit + '"autoMode": ' + obj(unit) + nl + "}" + raw[close + 1:]


def claude_plan(src, data, prune=False):
    """(new allow list, changes, problems). Untagged entries are never touched, except a byte-identical copy of a
    grant's text, which gains its tag. An expired grant's entry is removed."""
    auto = data.get("autoMode", {})
    allow = auto.get("allow", []) if isinstance(auto, dict) else None
    if not isinstance(allow, list) or not all(isinstance(x, str) for x in allow):
        return None, [], ["autoMode.allow is not a list of strings"]
    grants = live(src)
    byid = {g["id"]: g for g in grants}
    gone = {g["id"] for g in src["grants"] if expired(g)}
    legacy = {claude_text(g, src): g["id"] for g in grants}  # an expired grant's untagged copy is the owner's to remove
    heads = {claude_head(claude_text(g, src)): g["id"] for g in grants}
    seen, out, changes, problems = set(), [], [], []
    for e in allow:
        m = TAG_RE.search(e)
        gid = m.group(1) if m else legacy.get(e)
        if gid is None:
            h = claude_head(e)
            if h in heads:
                problems.append("untagged entry '%s' differs from grant %s: reconcile it by hand first" % (h, heads[h]))
            out.append(e)
            continue
        if gid in gone:
            changes.append("removed %s (expired)" % gid)
            continue
        if gid not in byid:
            if prune:
                changes.append("removed %s (no longer in the grants file)" % gid)
                continue
            problems.append("tagged entry [grant:%s] is not in the grants file (pass --prune to remove it)" % gid)
            out.append(e)
            continue
        if gid in seen:
            changes.append("dropped a duplicate of %s" % gid)
            continue
        seen.add(gid)
        want = claude_entry(byid[gid], src)
        if e != want:
            changes.append("tagged %s (identical untagged text)" % gid if not m else
                           "updated %s (live text sha %s differed)" % (gid, short(sha(e))))
        out.append(want)
    for g in grants:
        if g["id"] not in seen:
            out.append(claude_entry(g, src))
            changes.append("added %s" % g["id"])
    return out, changes, problems


def read_json(path):
    try:
        with open(path, encoding="utf-8", newline="") as f:
            raw = f.read()
    except FileNotFoundError:
        return None, {}
    try:
        data = json.loads(raw)
    except ValueError:
        raise Fail("%s does not parse" % path)
    if not isinstance(data, dict):
        raise Fail("%s is not a JSON object" % path)
    return raw, data


def render_claude(src, path, dry=False, prune=False):
    # A linked settings file (a dotfiles setup) is written through to its target, never replaced by a copy.
    path = os.path.realpath(path)
    raw, data = read_json(path)
    new, changes, problems = claude_plan(src, data, prune)
    if problems:
        raise Fail("claude: not rendered:\n  " + "\n  ".join(problems))
    if not changes:
        print("claude: rendered, no change (%d managed entries, set %s)" % (len(live(src)), short(claude_set_sha(src))))
        return E_OK
    for c in changes:
        print("claude: " + c)
    if dry:
        print("claude: dry run, nothing written")
        return E_OK
    out = splice_allow(raw, data, new)
    # Everything except autoMode.allow must be identical, and so must the non-grant entries, in order.
    a, b = json.loads(raw) if raw is not None else {}, json.loads(out)
    if b.get("autoMode", {}).get("allow") != new:
        raise Fail("claude: internal check failed (the spliced autoMode.allow differs); nothing written")
    if not isinstance(a.get("autoMode"), dict):
        a["autoMode"] = {}
    a["autoMode"].pop("allow", None)
    b["autoMode"].pop("allow")
    if not a.get("autoMode") and not b["autoMode"]:
        a.pop("autoMode", None)
        b.pop("autoMode", None)
    if a != b:
        raise Fail("claude: internal check failed (a key outside autoMode.allow would change); nothing written")
    texts = {claude_text(g, src) for g in src["grants"]}

    def keep(entries):
        return [e for e in entries if not TAG_RE.search(e) and e not in texts]
    if keep((data.get("autoMode") or {}).get("allow", [])) != keep(new):
        raise Fail("claude: internal check failed (a non-grant entry would change); nothing written")
    writer_lock()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    mode = os.stat(path).st_mode & 0o7777 if raw is not None else 0o600
    bak = None
    if raw is not None:
        bak = generated_backup(path, raw, mode)
    tmp = write_temp(path, out, mode)
    try:
        json.loads(current(tmp))
    except ValueError:
        os.unlink(tmp)
        raise Fail("claude: the new file does not parse; nothing written")
    try:
        replace_if_unchanged(tmp, path, raw)
        if current(path) != out or not side_ok(claude_state(src, path)):
            raise Fail("Claude written settings failed consistency readback")
    except BaseException:
        if current(path) == out:
            rollback(path, bak, raw, out)
        raise
    finish_generated_backup(bak, raw, mode)
    print("claude: written (checked; transient backup removed; set %s)" % short(claude_set_sha(src)))
    log("render-claude", "claude", "*", "written", claude_set_sha(src))
    return E_OK


def claude_state(src, path):
    """{'rendered': (ok, why), 'resolved': (ok, why)}"""
    try:
        raw, data = read_json(path)
    except Fail as e:
        return {"rendered": (False, str(e)), "resolved": (False, str(e))}
    if raw is None:
        why = "%s does not exist" % path
        if not live(src):
            return {"rendered": (True, "no grants to render"), "resolved": (True, "nothing to resolve")}
        return {"rendered": (False, why), "resolved": (False, why)}
    auto = data.get("autoMode", {})
    allow = auto.get("allow", []) if isinstance(auto, dict) else None
    ok = isinstance(allow, list) and all(isinstance(x, str) for x in allow)
    resolved = (True, "settings parse; autoMode.allow is a list of strings") if ok else (
        False, "autoMode.allow missing or malformed")
    new, changes, problems = claude_plan(src, data)
    if problems or changes:
        return {"rendered": (False, "; ".join(problems + ["render would: " + c for c in changes])), "resolved": resolved}
    return {"rendered": (True, "%d managed entries match the grants file" % len(live(src))), "resolved": resolved}


# ---- Codex: baseline ------------------------------------------------------------------------------------------------
def run_codex(args, timeout=120):
    try:
        return subprocess.run([CODEX] + args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Fail("codex: cannot run %s (%s): not synchronized" % (CODEX, type(e).__name__))


def catalog_policy(data):
    for m in data.get("models") or []:
        if isinstance(m, dict) and m.get("slug") == REVIEW_SLUG:
            return ((m.get("model_messages") or {}).get("auto_review") or {}).get("policy")
    return None


_BASE = None


def bundled_baseline():
    """The bundled reviewer policy as the CLI reports it, without checking it against the grants file."""
    r = run_codex(["debug", "models", "--bundled"])
    if r.returncode:
        raise Fail("codex: `codex debug models --bundled` failed (rc %d): not synchronized" % r.returncode)
    try:
        policy = catalog_policy(json.loads(r.stdout))
    except ValueError:
        policy = None
    if not isinstance(policy, str) or not policy:
        raise Fail("codex: no %s policy in the bundled catalog: not synchronized" % REVIEW_SLUG)
    v = run_codex(["--version"], 30).stdout.decode("utf-8", "replace").strip().split()
    return {"text": policy, "sha": sha(policy), "bytes": len(policy.encode("utf-8")), "cli": v[-1] if v else "?"}


def baseline(src):
    """The bundled reviewer policy, refused unless its hash is a known baseline in the grants file."""
    global _BASE
    if _BASE:
        return _BASE
    b = bundled_baseline()
    b["warn"] = []
    cache = os.path.join(CODEX_HOME, "models_cache.json")
    cache_sha = None
    if os.path.exists(cache):
        try:
            with open(cache, encoding="utf-8") as f:
                cp = catalog_policy(json.load(f))
            cache_sha = sha(cp) if isinstance(cp, str) else None
        except (OSError, ValueError):
            b["warn"].append("the cached model catalog is unreadable")
    known = src["baselines"].get(b["sha"])
    if not known:
        raise Fail("codex: unknown baseline policy sha256 %s (cli %s): not synchronized; a person reads it "
                   "(grants.sh baseline --write FILE) and adds it to Known Codex baselines" % (b["sha"], b["cli"]))
    if cache_sha and cache_sha != b["sha"]:
        raise Fail("codex: the cached catalog's reviewer policy (sha %s) differs from the bundled one (sha %s): the "
                   "live default may differ; not synchronized" % (short(cache_sha), short(b["sha"])))
    if known["cli"] != b["cli"]:
        b["warn"].append("CLI %s differs from the one this baseline was verified with (%s)" % (b["cli"], known["cli"]))
    _BASE = b
    return b


# ---- Codex: render --------------------------------------------------------------------------------------------------
def grant_bullets(src, g, section, key, included=False):
    byid = {x["id"]: x for x in src["grants"]}
    out = []
    for b in section["bullets"]:
        m = re.fullmatch(r"@include +(\S+)", b)
        if m:
            for s in byid[m.group(1)]["sections"]:
                if s["kind"] == "Does NOT cover":
                    out += [x for x in grant_bullets(src, byid[m.group(1)], s, key, True) if x not in out]
            continue
        if b.startswith("[no-include]"):
            if included:
                continue
            b = b[len("[no-include]"):].strip()
        m = re.match(r"\[only: *([^\]]+)\] *", b)
        if m:
            if key not in [x.strip() for x in m.group(1).split(",")]:
                continue
            b = b[m.end():]
        if b not in out:
            out.append(b)
    return out


def codex_grants(src, reg, key):
    return [g for g in live(src) if g["codex"] and key in expand(g["actors"], reg)]


def codex_citation(w):
    return "%s; %s" % (w["date"], w["prov"])


def codex_citations(words):
    """Distinct citation lines for a grant in first-seen source order."""
    out = []
    for w in words:
        c = codex_citation(w)
        if c not in out:
            out.append(c)
    return out


def shared_exclusions_text(src, key):
    bullets = shared_exclusions_for(src, key)
    return "\n".join(["## Shared exclusions", ""] + ["- " + b for b in bullets]) if bullets else ""


def codex_expected_clauses(src, reg, key):
    """Structured source-to-render clause map for key's applicable live Codex grants."""
    out = []
    for g in codex_grants(src, reg, key):
        sections = []
        for s in g["sections"]:
            bl = grant_bullets(src, g, s, key)
            if bl:
                sections.append((s["header"], list(bl)))
        out.append({
            "id": g["id"],
            "title": g["title"],
            "citations": codex_citations(g["words"]),
            "expires": g["expires"],
            "sections": sections,
        })
    return out


def codex_shared_constraints(expected):
    """Share only byte-identical, already actor-filtered restrictions; never Allowed clauses."""
    owners = {}
    for item in expected:
        for header, bullets in item["sections"]:
            if re.match(r"^(Limits|Does NOT cover)\b", header):
                for bullet in bullets:
                    ids = owners.setdefault((header, bullet), [])
                    if item["id"] not in ids:
                        ids.append(item["id"])
    common = {}
    for identity, ids in owners.items():
        label = "C%d" % (len(common) + 1)
        entry = "### " + label + "\n" + identity[0] + "\n- " + identity[1] + "\nApplies only to grants: " + ", ".join(ids) + "."
        if len(ids) > 1 and len(entry.encode()) + len(ids) * (len(label) + 5) < len(ids) * (len(identity[1].encode()) + 3):
            common[identity] = (label, entry)
    shared = ("## Shared constraints\n\nThese exact clauses apply only at the references in the grants below, "
              "with the same scope and precedence. Each applies only to its listed grants; each grant's own exceptions and qualifiers remain in force.\n\n" +
              "\n\n".join(entry for _, entry in common.values())) if common else ""
    return common, shared


def codex_section_lines(item, common):
    lines = []
    for header, bullets in item["sections"]:
        lines += ["", header]
        refs = []
        for bullet in bullets:
            shared = common.get((header, bullet))
            if shared:
                refs.append(shared[0])
            else:
                if refs:
                    lines.append("- Shared constraints above: " + ", ".join(refs) + ".")
                    refs = []
                lines.append("- " + bullet)
        if refs:
            lines.append("- Shared constraints above: " + ", ".join(refs) + ".")
    return lines


def verify_codex_clauses(src, reg, key, text):
    """Verify lossless source-to-render clause mapping for key's Codex grants text."""
    expected = codex_expected_clauses(src, reg, key)
    common, shared = codex_shared_constraints(expected)
    if shared and text.count(shared) != 1:
        raise Fail("codex %s: exact shared constraints differ from source" % key)
    if expected and CODEX_CITATION_NOTE not in text:
        raise Fail("codex %s: internal check failed (citation explanation missing)" % key)
    exclusions = shared_exclusions_text(src, key)
    if exclusions and exclusions not in text:
        raise Fail("codex %s: shared exclusions differ from source" % key)
    lines = text.split("\n")
    if "The owner's words (verbatim):" in lines:
        raise Fail("codex %s: internal check failed (verbatim quote header present in citation projection)" % key)
    rendered_ids = [m.group(1) for line in lines for m in [re.fullmatch(r"### Grant `([^`]+)`: .+", line)] if m]
    if rendered_ids != [item["id"] for item in expected]:
        raise Fail("codex %s: internal check failed (rendered grant list differs from source)" % key)
    heading_idx = [i for i, line in enumerate(lines) if re.fullmatch(r"### Grant `[^`]+`: .+", line)]
    for pos, item in enumerate(expected):
        start = heading_idx[pos]
        end = heading_idx[pos + 1] if pos + 1 < len(heading_idx) else len(lines)
        chunk = lines[start:end]
        want_chunk = [
            "### Grant `%s`: %s" % (item["id"], item["title"]),
            "",
            "The owner's words (cited):",
        ]
        want_chunk += ["- (" + citation + ")" for citation in item["citations"]]
        if item["expires"] not in ("never", "standing"):
            want_chunk += ["", "Expires: %s." % item["expires"]]
        want_chunk += codex_section_lines(item, common)
        trimmed = chunk[:]
        while trimmed and trimmed[-1] == "":
            trimmed.pop()
        if trimmed != want_chunk:
            raise Fail("codex %s: internal check failed (rendered clauses for grant %s differ from source)" % (
                key, item["id"]))
    return expected


def codex_grants_text(src, reg, key):
    name, home = reg[key]
    pre = src["preamble"].replace("{key}", key).replace("{name}", name).replace("{home}", home)
    expected = codex_expected_clauses(src, reg, key)
    common, shared = codex_shared_constraints(expected)
    parts = [pre.rstrip("\n")]
    if expected:
        parts.append(CODEX_CITATION_NOTE + "\nSource SHA256: " + src["sha"])
        exclusions = shared_exclusions_text(src, key)
        if exclusions:
            parts.append(exclusions)
        if shared:
            parts.append(shared)
    used = []
    for item in expected:
        used.append(item["id"])
        lines = [
            "### Grant `%s`: %s" % (item["id"], item["title"]),
            "",
            "The owner's words (cited):",
        ]
        lines += ["- (" + citation + ")" for citation in item["citations"]]
        if item["expires"] not in ("never", "standing"):
            lines += ["", "Expires: %s." % item["expires"]]
        lines += codex_section_lines(item, common)
        parts.append("\n".join(lines))
    text = "\n\n".join(parts) + "\n"
    verify_codex_clauses(src, reg, key, text)
    return text, used


def codex_agents_block(src, reg, key):
    body, used = codex_grants_text(src, reg, key)
    if any(m in body for m in (AGENTS_BEGIN, AGENTS_END)):
        raise Fail("codex %s: rendered grants text contains managed AGENTS markers" % key)
    block = "\n".join([
        AGENTS_BEGIN,
        "<!-- client=codex actor=%s grants_sha256=%s source_sha256=%s -->" % (key, sha(body), src["sha"]),
        body.rstrip("\n"),
        AGENTS_END,
    ])
    return block, body, used


def codex_policy(src, reg, key, base):
    text, used = codex_grants_text(src, reg, key)
    return base["text"] + ("" if base["text"].endswith("\n") else "\n") + "\n" + text, used


def toml_string(s):
    if "'''" not in s and not s.endswith("'") and not re.search(r"[\x00-\x08\x0b-\x1f\x7f]", s):
        return "'''\n" + s + "'''"
    return json.dumps(s, ensure_ascii=False).replace("\x7f", "\\u007f")


def toml_unstring(v):
    """Decode the two forms toml_string writes; None for anything else."""
    if v.startswith("'''\n") and v.endswith("'''"):
        return v[4:-3]
    if v.startswith('"') and v.endswith('"'):
        try:
            return json.loads(v)
        except ValueError:
            return None
    return None


def toplevel_lines(text):
    """For each line of text, whether it starts outside every TOML string, so that a marker, a key or a table
    header on it is real and not part of a (multi-line) string value."""
    out, state, i, n = [True], None, 0, len(text)
    while i < n:
        c = text[i]
        if state is None:
            if c == "#":
                j = text.find("\n", i)
                i = n if j < 0 else j
                continue
            for q in ('"""', "'''", '"', "'"):
                if text.startswith(q, i):
                    state = q
                    i += len(q)
                    break
            else:
                if c == "\n":
                    out.append(True)
                i += 1
            continue
        if state in ('"""', '"') and c == "\\":
            i += 1
            if i < n and text[i] == "\n":
                out.append(False)
            i += 1
            continue
        if text.startswith(state, i):
            if len(state) == 3:
                while text.startswith(state + state[0], i):
                    i += 1
            i += len(state)
            state = None
            continue
        if c == "\n":
            if len(state) == 1:
                state = None  # an unterminated one-line string ends with its line
            out.append(state is None)
        i += 1
    return out


def split_managed(text):
    """(text outside the managed block, block or None). Raises when the file can't be managed safely. Markers,
    keys and table headers count only on lines that start outside TOML strings."""
    lines = text.split("\n")
    top = toplevel_lines(text)
    begins = [i for i, line in enumerate(lines) if line == BEGIN and top[i]]
    ends = [i for i, line in enumerate(lines) if line == END and top[i]]
    if len(begins) > 1 or len(ends) > 1 or bool(begins) != bool(ends):
        raise Fail("managed markers are missing a pair or repeated")
    block = None
    if begins:
        b, e = begins[0], ends[0]
        if e < b:
            raise Fail("managed markers are out of order")
        block = "\n".join(lines[b:e + 1])
        for k in range(e + 1, len(lines)):
            st = lines[k].strip()
            if top[k] and st and not st.startswith("#"):
                if not st.startswith("["):
                    raise Fail("a key follows the managed block without a table header (it would join [auto_review])")
                break
        lines, top = lines[:b] + lines[e + 1:], top[:b] + top[e + 1:]
    for k, line in enumerate(lines):
        s = line.strip()
        if not top[k] or not s or s.startswith("#"):
            continue
        keypart = s if s.startswith("[") else s.split("=", 1)[0] if "=" in s else ""
        if re.search(r"auto.{0,12}review", keypart, re.I) or (keypart and "\\" in keypart):
            raise Fail("an unmanaged auto_review setting (or a key this renderer can't read safely) exists; refusing "
                       "to add a second one")
    return "\n".join(lines), block


def managed_header(key, policy, base, src):
    return "# actor=%s policy_sha256=%s baseline_sha256=%s cli=%s source_sha256=%s" % (
        key, sha(policy), base["sha"], base["cli"], src["sha"])


def header_matches(line, key, policy, base, src):
    """The provenance header names the current actor, policy, baseline and source. The CLI version is only
    required to be present: it changes on every Codex update while the policy does not, and baseline() treats CLI
    drift as a warning, so a CLI-only difference is not a stale grant (render still writes the current CLI)."""
    def cli_free(text):
        return re.sub(r" cli=\S+ ", " cli=* ", text, count=1)
    return cli_free(line) == cli_free(managed_header(key, policy, base, src))


def managed_block(key, policy, base, src):
    return "\n".join([
        BEGIN,
        managed_header(key, policy, base, src),
        "[auto_review]",
        "policy = " + toml_string(policy),
        END])


def block_policy(block):
    m = re.search(r"^policy = (.*)\n" + re.escape(END) + r"$", block, re.S | re.M)
    return toml_unstring(m.group(1)) if m else None


def managed_span(text):
    """(begin, end) line indexes of the managed block, or None; markers count only outside TOML strings."""
    lines, top = text.split("\n"), toplevel_lines(text)
    begins = [i for i, line in enumerate(lines) if line == BEGIN and top[i]]
    ends = [i for i, line in enumerate(lines) if line == END and top[i]]
    return (begins[0], ends[0]) if begins and ends else None


def compose(existing, block):
    """The new file: the existing managed block replaced in place (or the block appended after a blank line),
    every other byte kept as it was. Verified by splitting the result again."""
    rest, old = split_managed(existing)
    if old is not None:
        b, e = managed_span(existing)
        lines = existing.split("\n")
        new = "\n".join(lines[:b] + (block.split("\n") if block is not None else []) + lines[e + 1:])
        expect = rest
    elif block is None:
        return existing
    else:
        base = existing
        if base and not base.endswith("\n"):
            base += "\n"
        if base.strip():
            base += "\n"
        new, expect = base + block + "\n", base
    again, blk = split_managed(new)
    if again != expect or blk != block:
        raise Fail("internal check failed: the text outside the managed block would change")
    return new


def app_server_read(cwd, timeout=READBACK_TIMEOUT):
    """Readback through the documented app-server protocol: hashes and origins only."""
    try:
        p = subprocess.Popen([CODEX, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, cwd=cwd, start_new_session=True)
    except OSError:
        return {"error": "cannot start codex app-server"}
    res, buf = {}, b""

    def send(o):
        p.stdin.write((json.dumps(o) + "\n").encode())
        p.stdin.flush()

    try:
        send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"clientInfo": {"name": "transmogrify-grants", "version": "1"}}})
        deadline = time.time() + timeout
        while time.time() < deadline and not (2 in res and 3 in res):
            r, _, _ = select.select([p.stdout], [], [], 1)
            if not r:
                if p.poll() is not None:
                    break
                continue
            chunk = os.read(p.stdout.fileno(), 1 << 20)
            if not chunk:
                break
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                try:
                    m = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(m, dict):
                    continue
                if m.get("id") == 1:
                    if "error" in m:
                        return {"error": "initialize failed"}
                    send({"jsonrpc": "2.0", "method": "initialized"})
                    send({"jsonrpc": "2.0", "id": 2, "method": "config/read",
                          "params": {"cwd": cwd, "includeLayers": True}})
                    send({"jsonrpc": "2.0", "id": 3, "method": "configRequirements/read", "params": None})
                elif m.get("id") in (2, 3):
                    res[m["id"]] = m
    except (OSError, ValueError):
        pass
    finally:
        try:
            os.killpg(p.pid, signal.SIGTERM)
        except OSError:
            pass
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait()
    if 2 not in res or "error" in res[2] or not isinstance(res[2].get("result"), dict):
        return {"error": "config/read gave no result" if 2 not in res else "config/read error"}
    r = res[2]["result"]
    policy = ((r.get("config") or {}).get("auto_review") or {}).get("policy")
    origin = (r.get("origins") or {}).get("auto_review.policy") or {}
    layers = []
    for layer in r.get("layers") or []:
        n = layer.get("name") or {}
        layers.append({"type": n.get("type"),
                       "path": n.get("dotCodexFolder") or n.get("file") or n.get("domain") or "",
                       "disabled": bool(layer.get("disabledReason")),
                       "auto_review": isinstance(layer.get("config"), dict) and "auto_review" in layer["config"]})
    req = None
    if 3 in res and isinstance(res[3].get("result"), dict):
        rq = res[3]["result"].get("requirements")
        req = sorted(k for k, v in rq.items() if v is not None) if isinstance(rq, dict) else []
    return {"policy_sha": sha(policy) if isinstance(policy, str) else None,
            "origin_type": (origin.get("name") or {}).get("type"),
            "origin_path": (origin.get("name") or {}).get("dotCodexFolder") or (origin.get("name") or {}).get("file"),
            "origin_version": origin.get("version"), "layers": layers, "requirements": req}


def resolve_verdict(rb, home, want_sha):
    if rb.get("error"):
        return False, "readback: " + rb["error"]
    dot = os.path.realpath(os.path.join(home, ".codex"))
    proj = [x for x in rb["layers"] if x["type"] == "project" and os.path.realpath(x["path"] or "/") == dot]
    if not proj:
        return False, "the home's .codex layer is not loaded (no project layer for %s)" % dot
    if proj[0]["disabled"]:
        return False, "the home's .codex layer is disabled (is the project trusted?)"
    managed = [x["type"] for x in rb["layers"] if x["auto_review"] and x["type"] in MANAGED_LAYERS]
    if managed:
        return False, "a managed layer sets auto_review (%s): the local policy is not authoritative" % ",".join(managed)
    if rb["policy_sha"] != want_sha:
        return False, "effective auto_review.policy sha %s, rendered %s" % (short(rb["policy_sha"]), short(want_sha))
    if rb["origin_type"] != "project" or os.path.realpath(rb["origin_path"] or "/") != dot:
        return False, "auto_review.policy comes from %s %s, not the home's .codex" % (
            rb["origin_type"], rb["origin_path"])
    why = "config/read: policy %s from the home's .codex (%s)" % (short(rb["policy_sha"]), rb["origin_version"])
    if rb["requirements"] is None:
        return False, "configRequirements/read gave no answer: a managed reviewer policy can't be ruled out"
    unchecked = [k for k in rb["requirements"] if k not in REQUIREMENTS_OK]
    if unchecked:
        return False, ("managed requirements present (%s): a managed reviewer policy can't be ruled out; once a "
                       "person has checked them, list them in grants_managed_requirements_ok" % ",".join(unchecked))
    if rb["requirements"]:
        return True, why + "; managed requirements checked by a person (%s)" % ",".join(rb["requirements"])
    return True, why + "; no managed requirements"


def project_ancestors_info(home):
    """(directories from nearest .git root down to home, git_root_or_None).

    When no .git ancestor exists, returns ([abspath(home)], None) without crawling upward.
    """
    start = os.path.abspath(home)
    cur = start
    chain = []
    while True:
        chain.append(cur)
        if os.path.lexists(os.path.join(cur, ".git")):
            return list(reversed(chain)), cur
        parent = os.path.dirname(cur)
        if parent == cur:
            return [start], None
        cur = parent


def project_ancestors(home):
    return project_ancestors_info(home)[0]


def safe_codex_home(root, check_ancestors=True):
    """Ensure root itself (and any .git-bounded project ancestor) is not a symlink."""
    r = root.rstrip(os.sep) or os.sep
    if os.path.islink(r):
        raise Fail("refusing: %s is a symlink" % r)
    if check_ancestors:
        for d in project_ancestors(r):
            dp = d.rstrip(os.sep) or os.sep
            if os.path.islink(dp):
                raise Fail("refusing: %s is a symlink" % dp)


def safe_target(path, root, check_ancestors=True):
    """The config must be a plain file inside the home's own .codex, never a link into the Codex user folder."""
    safe_codex_home(root, check_ancestors=check_ancestors)
    rel = os.path.relpath(path, root)
    if rel.startswith("..") or os.path.isabs(rel):
        raise Fail("refusing: %s is outside %s" % (path, root))
    cur = root
    for part in rel.split(os.sep):
        cur = os.path.join(cur, part)
        if os.path.islink(cur):
            raise Fail("refusing: %s is a symlink" % cur)
    real = os.path.realpath(path)
    user = os.path.realpath(CODEX_HOME)
    if real == user or real.startswith(user + os.sep) or not real.startswith(os.path.realpath(root) + os.sep):
        raise Fail("refusing: %s resolves outside the home's .codex (%s)" % (path, real))


def safe_codex_agents_target(path, root, check_ancestors=True):
    """AGENTS.md must be a plain file inside root, with no symlink components and never under CODEX_HOME."""
    safe_codex_home(root, check_ancestors=check_ancestors)
    rel = os.path.relpath(path, root)
    if rel.startswith("..") or os.path.isabs(rel):
        raise Fail("refusing: %s is outside %s" % (path, root))
    cur = root
    for part in rel.split(os.sep):
        cur = os.path.join(cur, part)
        if os.path.islink(cur):
            raise Fail("refusing: %s is a symlink" % cur)
    real = os.path.realpath(path)
    user = os.path.realpath(CODEX_HOME)
    if real == user or real.startswith(user + os.sep):
        raise Fail("refusing: %s resolves inside the Codex user folder (%s)" % (path, user))
    if not real.startswith(os.path.realpath(root) + os.sep):
        raise Fail("refusing: %s resolves outside %s (%s)" % (path, root, real))


def _instruction_file(path):
    """Return size and bounded bytes of a regular instruction file; never block on a FIFO."""
    if not os.path.lexists(path):
        return None, None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            st = os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode):
                raise Fail("instruction path %s is not a regular file" % path)
            if st.st_size > CODEX_INSTRUCTIONS_MAX_BYTES:
                return st.st_size, None
            raw = f.read(CODEX_INSTRUCTIONS_MAX_BYTES + 1)
    except OSError as e:
        raise Fail("cannot read instruction file %s (%s)" % (path, type(e).__name__))
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError:
        raise Fail("instruction file %s is not valid UTF-8" % path)
    return len(raw), raw


def _read_instruction_bytes(path):
    return _instruction_file(path)[0]


def _read_instruction_text(path):
    size, raw = _instruction_file(path)
    if size is None:
        return ""
    if raw is None or size > CODEX_INSTRUCTIONS_MAX_BYTES:
        raise Fail("instruction file exceeds bounded projection read")
    return raw.decode("utf-8")


def _select_agents_layer(directory, position_kind):
    """Select the single AGENTS.override.md or AGENTS.md loaded at one directory position, or None."""
    ov = os.path.join(directory, "AGENTS.override.md")
    ag = os.path.join(directory, "AGENTS.md")
    ov_bytes = _read_instruction_bytes(ov)
    if ov_bytes is not None and ov_bytes > 0:
        return {"position": position_kind, "kind": position_kind + "-override", "path": ov, "bytes": ov_bytes}
    ag_bytes = _read_instruction_bytes(ag)
    if ag_bytes is not None:
        return {"position": position_kind, "kind": position_kind, "path": ag, "bytes": ag_bytes}
    if ov_bytes is not None:
        return {"position": position_kind, "kind": position_kind + "-override", "path": ov, "bytes": 0}
    return None


def instruction_chain_budget(home, planned_agents=None, *, codex_home=None, planned_files=None):
    """Measure global + .git-bounded project instruction chain UTF-8 bytes without printing policy text.

    Counts actual global AGENTS selection once at the global position and each project ancestor position
    independently (duplicate positions count even when aliased). Larger project_doc_max_bytes config does
    not waive CODEX_INSTRUCTIONS_MAX_BYTES.
    """
    c_home = CODEX_HOME if codex_home is None else codex_home
    layers = []
    if c_home:
        gl = _select_agents_layer(os.path.abspath(c_home), "global")
        if gl is not None:
            layers.append(gl)
    ancestors, git_root = project_ancestors_info(home)
    postimages = {os.path.abspath(path): content for path, content in (planned_files or {}).items()}
    if planned_agents is not None:
        postimages[os.path.join(ancestors[-1], "AGENTS.md")] = planned_agents
    home_abs = ancestors[-1]
    home_ov = os.path.join(home_abs, "AGENTS.override.md")
    home_override = home_ov if os.path.lexists(home_ov) else None
    for d in ancestors:
        agents_path = os.path.join(d, "AGENTS.md")
        if agents_path in postimages:
            override = os.path.join(d, "AGENTS.override.md")
            if os.path.lexists(override):
                ov_bytes = _read_instruction_bytes(override)
                if ov_bytes is not None and ov_bytes > 0:
                    layers.append({"position": "project", "kind": "project-override", "path": override, "bytes": ov_bytes})
                    continue
            if postimages[agents_path] != "" or os.path.lexists(agents_path):
                layers.append({
                    "position": "project",
                    "kind": "project",
                    "path": agents_path,
                    "bytes": len(postimages[agents_path].encode("utf-8")),
                })
        else:
            pl = _select_agents_layer(d, "project")
            if pl is not None:
                layers.append(pl)
    total_bytes = sum(x["bytes"] for x in layers)
    return {
        "total_bytes": total_bytes,
        "limit_bytes": CODEX_INSTRUCTIONS_MAX_BYTES,
        "ok": total_bytes <= CODEX_INSTRUCTIONS_MAX_BYTES,
        "git_root": git_root,
        "layers": layers,
        "home_override": home_override,
    }


def _is_codex_agents_block(block):
    return block is not None and "<!-- client=codex " in block


def check_codex_home_aliases(src, reg, keys):
    """Refuse when two Codex-active registry keys resolve to the same home directory."""
    active = set(codex_targets(src, reg)) | set(keys)
    by_real = {}
    for k in sorted(active):
        if k not in reg:
            continue
        real = os.path.realpath(reg[k][1])
        by_real.setdefault(real, []).append(k)
    for k in keys:
        if k not in reg:
            continue
        real = os.path.realpath(reg[k][1])
        peers = by_real.get(real, [])
        if len(peers) > 1:
            raise Fail("codex: registry keys %s share the same home (%s); refusing to alias" % (
                ", ".join(peers), real))


def codex_targets(src, reg):
    """Registry keys whose home gets (or must lose) a managed Codex block."""
    keys = [k for k in ordinary_actor_keys(reg) if codex_grants(src, reg, k)]
    for k, (_, home) in reg.items():
        if k not in ordinary_actor_keys(reg):
            continue
        if k in keys:
            continue
        try:
            with open(os.path.join(home, ".codex", "config.toml"), encoding="utf-8") as f:
                if BEGIN in f.read().split("\n"):
                    keys.append(k)
                    continue
        except OSError:
            pass
        agents_p = os.path.join(home, "AGENTS.md")
        try:
            if not os.path.islink(agents_p):
                txt = current(agents_p)
                if txt is not None:
                    try:
                        blk = split_agents(txt)[1]
                    except Fail:
                        blk = txt if "<!-- client=codex " in txt else None
                    if _is_codex_agents_block(blk):
                        keys.append(k)
        except (OSError, UnicodeDecodeError):
            pass
    return sorted(keys)


def plan_codex_target(src, reg, key, out_dir=None):
    """Validate path safety, markers, baseline, preimages and hard byte budgets before any write."""
    if key not in reg:
        raise Fail("codex: '%s' is not a registry key" % key, E_USAGE)
    _, home = reg[key]
    live_config = os.path.join(home, ".codex", "config.toml")
    live_agents = os.path.join(home, "AGENTS.md")
    live_override = os.path.join(home, "AGENTS.override.md")
    root = os.path.join(out_dir, key) if out_dir else home
    config_path = os.path.join(root, ".codex", "config.toml")
    agents_path = os.path.join(root, "AGENTS.md")
    override_path = os.path.join(root, "AGENTS.override.md")
    check_anc = out_dir is None
    safe_target(config_path, root, check_ancestors=check_anc)
    safe_codex_agents_target(agents_path, root, check_ancestors=check_anc)
    if os.path.isdir(config_path):
        raise Fail("codex %s: %s is a directory" % (key, config_path))
    if os.path.isdir(agents_path):
        raise Fail("codex %s: %s is a directory" % (key, agents_path))
    used_grants = codex_grants(src, reg, key)
    if used_grants:
        if os.path.lexists(override_path):
            raise Fail("codex %s: unexpected project override %s shadows %s" % (key, override_path, agents_path))
        if out_dir and os.path.lexists(live_override):
            raise Fail("codex %s: unexpected project override %s shadows %s" % (key, live_override, live_agents))
    base = baseline(src) if used_grants else None
    try:
        config_snap = current(config_path)
        agents_snap = current(agents_path)
        existing_config = config_snap if config_snap is not None else ((current(live_config) or "") if out_dir else "")
        existing_agents = agents_snap if agents_snap is not None else ((current(live_agents) or "") if out_dir else "")
    except (OSError, UnicodeDecodeError) as e:
        raise Fail("codex %s: cannot read existing files (%s)" % (key, type(e).__name__))
    try:
        split_managed(existing_config)
    except Fail as e:
        raise Fail("codex %s: not rendered: %s (%s)" % (key, e, config_path))
    try:
        _, old_agents_blk, _ = split_agents(existing_agents)
    except Fail as e:
        raise Fail("codex %s: not rendered: %s (%s)" % (key, e, agents_path))
    if base:
        agents_block, grants_text, used = codex_agents_block(src, reg, key)
        grants_bytes = len(grants_text.encode("utf-8"))
        policy = base["text"] + ("" if base["text"].endswith("\n") else "\n") + "\n" + grants_text
        new_config = compose(existing_config, managed_block(key, policy, base, src))
        new_agents = compose_agents(existing_agents, agents_block)
        chain = instruction_chain_budget(home, planned_agents=new_agents)
        if not chain["ok"]:
            raise Fail("codex %s: instruction chain is %d bytes (hard cap %d bytes)" % (
                key, chain["total_bytes"], CODEX_INSTRUCTIONS_MAX_BYTES))
        tag = ("codex %s: policy %s (%d bytes; baseline %s + grants %s; grants %d bytes, warning at %d; chain %d/%d bytes)" % (
            key, short(sha(policy)), len(policy.encode("utf-8")), short(base["sha"]), ",".join(used),
            grants_bytes, CODEX_GRANTS_WARN_BYTES, chain["total_bytes"], CODEX_INSTRUCTIONS_MAX_BYTES))
    else:
        policy, agents_block, grants_bytes, chain = None, None, 0, None
        new_config = compose(existing_config, None)
        new_agents = compose_agents(existing_agents, None) if _is_codex_agents_block(old_agents_blk) else existing_agents
        tag = "codex %s: no grant applies; managed block removed" % key
    config_unchanged = (config_snap == new_config) or (config_snap is None and new_config == "")
    agents_unchanged = (agents_snap == new_agents) or (agents_snap is None and new_agents == "")
    dest = config_path + " + " + agents_path
    return {
        "key": key,
        "home": home,
        "root": root,
        "config_path": config_path,
        "agents_path": agents_path,
        "override_path": override_path,
        "live_override": live_override,
        "used_grants": used_grants,
        "base": base,
        "policy": policy,
        "agents_block": agents_block,
        "grants_bytes": grants_bytes,
        "chain": chain,
        "config_snap": config_snap,
        "agents_snap": agents_snap,
        "new_config": new_config,
        "new_agents": new_agents,
        "config_unchanged": config_unchanged,
        "agents_unchanged": agents_unchanged,
        "tag": tag,
        "dest": dest,
    }


def execute_codex_plan(plan, src, out_dir=None, readback=True):
    """Write a preflighted Codex target plan (.codex/config.toml and AGENTS.md) with readback and rollback."""
    key = plan["key"]
    home = plan["home"]
    root = plan["root"]
    config_path = plan["config_path"]
    agents_path = plan["agents_path"]
    override_path = plan["override_path"]
    live_override = plan["live_override"]
    policy = plan["policy"]
    agents_block = plan["agents_block"]
    base = plan["base"]
    new_config = plan["new_config"]
    new_agents = plan["new_agents"]
    config_unchanged = plan["config_unchanged"]
    agents_unchanged = plan["agents_unchanged"]
    tag = plan["tag"]
    dest = plan["dest"]
    if config_unchanged and agents_unchanged:
        print(tag + "; rendered, no change: " + dest)
        return E_OK
    check_anc = out_dir is None
    if not config_unchanged:
        os.makedirs(os.path.dirname(config_path), exist_ok=True)
    if not agents_unchanged:
        os.makedirs(os.path.dirname(agents_path), exist_ok=True)
    safe_target(config_path, root, check_ancestors=check_anc)
    safe_codex_agents_target(agents_path, root, check_ancestors=check_anc)
    if plan["used_grants"] and (os.path.lexists(override_path) or (out_dir and os.path.lexists(live_override))):
        raise Fail("codex %s: unexpected project override appeared during the render; nothing written" % key)
    before_config = current(config_path)
    before_agents = current(agents_path)
    if before_config != plan["config_snap"]:
        raise Fail("codex %s: %s changed during the render; nothing written, run it again" % (key, config_path))
    if before_agents != plan["agents_snap"]:
        raise Fail("codex %s: %s changed during the render; nothing written, run it again" % (key, agents_path))
    config_mode = (os.stat(config_path).st_mode & 0o7777) if before_config is not None else 0o644
    agents_mode = (os.stat(agents_path).st_mode & 0o7777) if before_agents is not None else 0o644
    bak_config = None
    pre_agents = None
    tmp_config = None
    tmp_agents = None
    wrote_config = False
    wrote_agents = False
    config_committed = False
    agents_committed = False
    why = ""
    try:
        if not config_unchanged:
            if before_config is not None:
                bak_config = generated_backup(config_path, before_config, config_mode)
            tmp_config = write_temp(config_path, new_config, config_mode)
        if not agents_unchanged:
            if before_agents is not None:
                pre_agents = write_temp(agents_path, before_agents, agents_mode)
            tmp_agents = write_temp(agents_path, new_agents, agents_mode)
        if tmp_config is not None:
            wrote_config = True
            replace_if_unchanged(tmp_config, config_path, before_config)
            config_committed = True
            tmp_config = None
            _, blk = split_managed(current(config_path) or "")
            if policy is not None and (blk is None or block_policy(blk) != policy):
                raise Fail("the written block does not decode to the rendered policy")
        if policy is not None and readback and not out_dir:
            ok, why = resolve_verdict(app_server_read(home), home, sha(policy))
            if not ok:
                raise Fail("written but not resolved (%s)" % why if wrote_config else "config not resolved (%s)" % why)
        if tmp_agents is not None:
            wrote_agents = True
            replace_if_unchanged(tmp_agents, agents_path, before_agents)
            agents_committed = True
            tmp_agents = None
        disk_agents = current(agents_path) or ""
        _, disk_blk, _ = split_agents(disk_agents)
        if agents_block is not None:
            if disk_blk != agents_block:
                raise Fail("written AGENTS.md managed block does not match projection")
            if not out_dir and not instruction_chain_budget(home)["ok"]:
                raise Fail("written AGENTS.md exceeds %d-byte instruction chain cap" % CODEX_INSTRUCTIONS_MAX_BYTES)
        elif _is_codex_agents_block(disk_blk):
            raise Fail("managed Codex AGENTS.md block was not cleanly removed")
    except BaseException as e:  # restore any written file; report rollback state honestly without claiming atomicity
        for t in (tmp_config, tmp_agents):
            if t is not None:
                try:
                    os.unlink(t)
                except OSError:
                    pass
        notes = []
        rollback_ok = True
        need_agents_restore = wrote_agents and (agents_committed or current(agents_path) == new_agents)
        if not need_agents_restore and pre_agents is not None:
            try:
                os.unlink(pre_agents)
            except OSError:
                pass
        if need_agents_restore:
            a_ok, a_note = _restore_file(agents_path, before_agents, agents_mode, new_agents, pre_agents)
            rollback_ok = rollback_ok and a_ok
            notes.append(a_note)
        if wrote_config:
            try:
                now_cfg = current(config_path)
            except (OSError, UnicodeDecodeError) as err:
                rollback_ok = False
                notes.append("FAILED to roll back %s (%s; backup %s)" % (
                    config_path, type(err).__name__, bak_config or "none: the file was new"))
            else:
                if now_cfg == new_config:
                    try:
                        c_note = rollback(config_path, bak_config, before_config, new_config)
                    except OSError as err:
                        rollback_ok = False
                        c_note = "FAILED to roll back %s (%s; backup %s)" % (
                            config_path, type(err).__name__, bak_config or "none: the file was new")
                    if c_note.startswith("NOT "):
                        rollback_ok = False
                    notes.append(c_note)
                elif config_committed:
                    rollback_ok = False
                    notes.append("NOT rolled back %s: changed after the write (backup %s)" % (
                        config_path, bak_config or "none: the file was new"))
        msg = "; ".join(notes) if notes else "nothing written"
        if not isinstance(e, Exception):
            print("codex %s: interrupted; %s" % (key, msg), file=sys.stderr)
            raise
        status = "failed" if not notes else ("rolled-back" if rollback_ok else "rollback-incomplete")
        log("render-codex", "codex", key, status, sha(policy) if policy else "-")
        raise Fail("codex %s: %s; %s" % (
            key, e if isinstance(e, Fail) else "readback failed: %s" % type(e).__name__, msg))
    if pre_agents is not None:
        try:
            os.unlink(pre_agents)
        except OSError:
            pass
    print(tag + ("; written and resolved: " + why if why else "; written (not read back): " + dest))
    if bak_config:
        finish_generated_backup(bak_config, before_config, config_mode)
        print("codex %s: requested consistency checks passed; transient backup removed" % key)
    log("render-codex", "codex", key, "written" if why else "written-noreadback", sha(policy) if policy else "-",
        "baseline=" + (base["sha"] if base else "-"))
    return E_OK


def render_codex_batch(src, reg, keys, out_dir=None, dry=False, readback=True):
    """Preflight all Codex targets (baselines, markers, paths, overrides, aliases, budgets) before any write."""
    for k in keys:
        if k not in reg:
            raise Fail("codex: '%s' is not a registry key" % k, E_USAGE)
    check_codex_home_aliases(src, reg, keys)
    plans = [plan_codex_target(src, reg, k, out_dir=out_dir) for k in keys]
    postimages = {os.path.join(p["home"], "AGENTS.md"): p["new_agents"] for p in plans}
    for p in plans:
        chain = instruction_chain_budget(p["home"], planned_files=postimages)
        if not chain["ok"]:
            raise Fail("codex %s: composed instruction chain is %d bytes (hard cap %d bytes)" % (
                p["key"], chain["total_bytes"], CODEX_INSTRUCTIONS_MAX_BYTES))
        if p["chain"] is not None:
            old_count = "chain %d/%d bytes" % (p["chain"]["total_bytes"], CODEX_INSTRUCTIONS_MAX_BYTES)
            new_count = "chain %d/%d bytes" % (chain["total_bytes"], CODEX_INSTRUCTIONS_MAX_BYTES)
            p["tag"] = p["tag"].replace(old_count, new_count)
        p["chain"] = chain
    warned = set()
    for p in plans:
        if p["grants_bytes"] >= CODEX_GRANTS_WARN_BYTES:
            print("codex: warning: %s grant text is %d bytes (warning %d; instruction chain hard cap %d)" % (
                p["key"], p["grants_bytes"], CODEX_GRANTS_WARN_BYTES, CODEX_INSTRUCTIONS_MAX_BYTES))
        for w in (p["base"] or {}).get("warn", []):
            if w not in warned:
                print("codex: warning: " + w)
                warned.add(w)
    if dry:
        for p in plans:
            if p["config_unchanged"] and p["agents_unchanged"]:
                print(p["tag"] + "; rendered, no change: " + p["dest"])
            else:
                print(p["tag"] + "; dry run, nothing written: " + p["dest"])
        return E_OK
    if any(not (p["config_unchanged"] and p["agents_unchanged"]) for p in plans):
        writer_lock()
    rc = E_OK
    for p in plans:
        try:
            execute_codex_plan(p, src, out_dir=out_dir, readback=readback)
        except Fail as e:
            print(str(e), file=sys.stderr)
            rc = max(rc, e.code)
    return rc


def render_codex(src, reg, key, out_dir=None, dry=False, readback=True):
    if key not in reg:
        raise Fail("codex: '%s' is not a registry key" % key, E_USAGE)
    check_codex_home_aliases(src, reg, [key])
    plan = plan_codex_target(src, reg, key, out_dir=out_dir)
    if plan["grants_bytes"] >= CODEX_GRANTS_WARN_BYTES:
        print("codex: warning: %s grant text is %d bytes (warning %d; instruction chain hard cap %d)" % (
            key, plan["grants_bytes"], CODEX_GRANTS_WARN_BYTES, CODEX_INSTRUCTIONS_MAX_BYTES))
    for w in (plan["base"] or {}).get("warn", []):
        print("codex: warning: " + w)
    if dry:
        if plan["config_unchanged"] and plan["agents_unchanged"]:
            print(plan["tag"] + "; rendered, no change: " + plan["dest"])
        else:
            print(plan["tag"] + "; dry run, nothing written: " + plan["dest"])
        return E_OK
    if plan["config_unchanged"] and plan["agents_unchanged"]:
        print(plan["tag"] + "; rendered, no change: " + plan["dest"])
        return E_OK
    writer_lock()
    return execute_codex_plan(plan, src, out_dir=out_dir, readback=readback)


def rollback(path, bak, before, written):
    """Restore the previous file, but never over an edit someone made after our write."""
    if current(path) != written:
        return "NOT rolled back: the file changed after the write (backup %s)" % (bak or "none: the file was new")
    if bak:
        os.replace(write_temp(path, before, os.stat(bak).st_mode & 0o7777), path)
    else:
        os.unlink(path)
    return "rolled back to the previous file"


def codex_state(src, reg, key, resolve=True):
    st = {"rendered": (False, ""), "resolved": (None, "not checked"), "sha": None}
    _, home = reg[key]
    path = os.path.join(home, ".codex", "config.toml")
    agents_path = os.path.join(home, "AGENTS.md")
    override_path = os.path.join(home, "AGENTS.override.md")
    try:
        safe_target(path, home)
        safe_codex_agents_target(agents_path, home)
        if os.path.isdir(path):
            raise Fail("%s is a directory" % path)
        if os.path.isdir(agents_path):
            raise Fail("%s is a directory" % agents_path)
        _, blk = split_managed(current(path) or "")
        agents_disk = current(agents_path)
        _, agents_blk, _ = split_agents(agents_disk or "")
    except (Fail, UnicodeDecodeError, OSError) as e:
        st["rendered"] = (False, "%s: %s" % (path, e))
        st["resolved"] = (False, "not rendered") if resolve else st["resolved"]
        return st
    if not codex_grants(src, reg, key):
        has_codex_agents = _is_codex_agents_block(agents_blk)
        if blk is None and not has_codex_agents:
            st["rendered"] = (True, "no grant applies")
            st["resolved"] = (None, "nothing to resolve")
        else:
            st["rendered"] = (False, "a managed block remains but no grant applies (render to remove it)")
            st["resolved"] = (False, "not rendered") if resolve else st["resolved"]
        return st
    try:
        check_codex_home_aliases(src, reg, [key])
        base = baseline(src)
        want_agents_blk, grants_text, _ = codex_agents_block(src, reg, key)
    except Fail as e:
        st["rendered"] = (False, str(e))
        st["resolved"] = (False, "not rendered") if resolve else st["resolved"]
        return st
    grants_bytes = len(grants_text.encode("utf-8"))
    want = base["text"] + ("" if base["text"].endswith("\n") else "\n") + "\n" + grants_text
    st["sha"] = sha(want)
    if os.path.lexists(override_path):
        st["rendered"] = (False, "unexpected project override %s shadows %s" % (override_path, agents_path))
    elif blk is None:
        st["rendered"] = (False, "no managed [auto_review] block in %s" % path)
    else:
        got = block_policy(blk)
        if got != want:
            st["rendered"] = (False, "disk policy %s differs from the rendering %s (grants file or baseline changed?)" % (
                short(sha(got)) if got else "undecodable", short(st["sha"])))
        elif not header_matches(blk.split("\n", 2)[1], key, want, base, src):
            st["rendered"] = (False, "stale header in %s (render again to refresh provenance)" % path)
        elif agents_disk is None or agents_blk is None:
            st["rendered"] = (False, "no managed GRANTS block in %s" % agents_path)
        elif agents_blk != want_agents_blk:
            st["rendered"] = (False, "disk AGENTS.md block %s differs from rendering %s (grants file changed?)" % (
                short(sha(agents_blk)), short(sha(want_agents_blk))))
        else:
            try:
                chain = instruction_chain_budget(home)
            except Fail as e:
                st["rendered"] = (False, str(e))
            else:
                if not chain["ok"]:
                    st["rendered"] = (False, "instruction chain is %d bytes (hard cap %d bytes)" % (
                        chain["total_bytes"], CODEX_INSTRUCTIONS_MAX_BYTES))
                else:
                    st["rendered"] = (
                        True,
                        "policy %s and AGENTS.md %s match the grants file and baseline %s "
                        "(grants %d bytes, warning at %d; chain %d/%d bytes)" % (
                            short(st["sha"]), short(sha(want_agents_blk)), short(base["sha"]),
                            grants_bytes, CODEX_GRANTS_WARN_BYTES,
                            chain["total_bytes"], CODEX_INSTRUCTIONS_MAX_BYTES))
    if resolve:
        st["resolved"] = resolve_verdict(app_server_read(home), home, st["sha"]) if st["rendered"][0] else (
            False, "not rendered")
    return st


def cmd_check_instructions(args, src, reg):
    """Count-only byte budget check for Codex grants text and global+project instruction chains."""
    actor, all_flag, findings = None, False, False
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--actor" and i + 1 < len(args):
            actor = args[i + 1]
            i += 1
        elif a == "--all":
            all_flag = True
        elif a == "--findings":
            findings = True
        else:
            raise Fail("check-instructions: [--actor KEY | --all] [--findings]", E_USAGE)
        i += 1
    if actor is not None and all_flag:
        raise Fail("check-instructions: pass either --actor KEY or --all, not both", E_USAGE)
    if actor is not None:
        if actor not in reg:
            raise Fail("check-instructions: '%s' is not a registry key" % actor, E_USAGE)
        keys = [actor]
    else:
        keys = sorted(reg)
    bad, out = False, []
    for k in keys:
        _, home = reg[k]
        has_grants = bool(codex_grants(src, reg, k))
        try:
            grants_bytes = len(codex_grants_text(src, reg, k)[0].encode("utf-8")) if has_grants else 0
            chain = instruction_chain_budget(home)
        except Fail as e:
            bad = True
            if findings:
                out.append("- grants: codex-instructions %s: %s" % (k, e))
            else:
                out.append("codex-instructions %s: NO (%s)" % (k, e))
            continue
        chain_ok = chain["ok"]
        override_ok = not (has_grants and bool(chain["home_override"]))
        ok = chain_ok and override_ok
        bad |= not ok
        layer_desc = ", ".join("%s=%d" % (x["kind"], x["bytes"]) for x in chain["layers"]) or "none"
        notes = []
        if grants_bytes >= CODEX_GRANTS_WARN_BYTES:
            notes.append("warning: grants text %d >= %d" % (grants_bytes, CODEX_GRANTS_WARN_BYTES))
        if not chain_ok:
            notes.append("instruction chain %d > %d" % (chain["total_bytes"], CODEX_INSTRUCTIONS_MAX_BYTES))
        if not override_ok:
            notes.append("project override shadows AGENTS.md")
        if findings:
            if not ok or notes:
                out.append("- grants: codex-instructions %s: %s (grants %d bytes, warning at %d; chain %d/%d bytes; layers: %s)" % (
                    k, "; ".join(notes), grants_bytes, CODEX_GRANTS_WARN_BYTES,
                    chain["total_bytes"], CODEX_INSTRUCTIONS_MAX_BYTES, layer_desc))
        else:
            extra = "; " + "; ".join(notes) if notes else ""
            out.append("codex-instructions %s: %s (grants %d bytes, warning at %d; chain %d/%d bytes; %d layers: %s%s)" % (
                k, word(ok), grants_bytes, CODEX_GRANTS_WARN_BYTES,
                chain["total_bytes"], CODEX_INSTRUCTIONS_MAX_BYTES, len(chain["layers"]), layer_desc, extra))
    if out:
        print("\n".join(out))
    return E_FINDINGS if bad else E_OK


# ---- Antigravity: native always-on instruction projection (experimental/target) -------------------------------------
# Antigravity caps each rule file (AGENTS.md, .agents/rules/*.md) at 24,000 bytes after @[label](path) includes,
# truncated on line boundaries. AGENTS.md keeps its unmanaged bytes and mode; when the text through GRANTS:END crosses
# the 23,000-byte safe budget, the unloaded lines through GRANTS:END are carried verbatim in one always-on rule file
# (.agents/rules/AGENTS-continued.md). Plain text is instruction context, not native permission enforcement, a
# command-string classifier, or caller authentication.
def agy_configured(src):
    """True when the grants file carries explicit Antigravity configuration."""
    return src.get("agy_preamble") is not None or any(g["agy"] is not None for g in src["grants"])


def agy_grants(src, reg, key):
    return [g for g in live(src) if g["agy"] is True and key in expand(g["actors"], reg)]


def agy_grants_text(src, reg, key):
    if src.get("agy_preamble") is None:
        raise Fail("agy: grants file has no <!-- agy-preamble:begin --> block")
    name, home = reg[key]
    pre = src["agy_preamble"].replace("{key}", key).replace("{name}", name).replace("{home}", home)
    parts, used = [pre.rstrip("\n")], []
    exclusions = shared_exclusions_text(src, key)
    if agy_grants(src, reg, key) and exclusions:
        parts.append(exclusions)
    for g in agy_grants(src, reg, key):
        used.append(g["id"])
        lines = ["### Grant `%s`: %s" % (g["id"], g["title"]), "", "The owner's words (verbatim):"]
        lines += ['- "%s" (%s; %s)' % (w["quote"], w["date"], w["prov"]) for w in g["words"]]
        if g["expires"] not in ("never", "standing"):
            lines += ["", "Expires: %s." % g["expires"]]
        lines += ["", g["agy_text"].strip("\n")]
        parts.append("\n".join(lines))
    return "\n\n".join(parts) + "\n", used


def agy_managed_block(src, reg, key):
    body, used = agy_grants_text(src, reg, key)
    block = "\n".join([
        AGENTS_BEGIN,
        "<!-- actor=%s grants_sha256=%s source_sha256=%s -->" % (key, sha(body), src["sha"]),
        body.rstrip("\n"),
        AGENTS_END,
    ])
    return block, body, used


def md_toplevel_lines(text):
    """For each line of Markdown text, whether it is outside fenced code blocks."""
    out, fence_char, fence_len = [], None, 0
    for raw_line in text.split("\n"):
        line = raw_line.rstrip("\r")
        m = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if fence_char is None:
            out.append(True)
            if m:
                ch = m.group(1)[0]
                if ch == "~" or "`" not in line[m.end():]:
                    fence_char, fence_len = ch, len(m.group(1))
        else:
            out.append(False)
            if m and m.group(1)[0] == fence_char and len(m.group(1)) >= fence_len and not line[m.end():].strip():
                fence_char, fence_len = None, 0
    return out


def split_agents(text):
    """(lines_before, block_or_None, lines_after) for AGENTS.md; markers count only outside fenced code blocks."""
    lines = text.split("\n")
    top = md_toplevel_lines(text)
    stray = [i for i, line in enumerate(lines)
             if top[i]
             and line.rstrip("\r") not in (AGENTS_BEGIN, AGENTS_END)
             and ("<!-- GRANTS:BEGIN" in line or "<!-- GRANTS:END" in line)]
    if stray:
        raise Fail("AGENTS.md contains unmanaged or ambiguous GRANTS markers")
    begins = [i for i, line in enumerate(lines) if line.rstrip("\r") == AGENTS_BEGIN and top[i]]
    ends = [i for i, line in enumerate(lines) if line.rstrip("\r") == AGENTS_END and top[i]]
    if len(begins) > 1 or len(ends) > 1 or bool(begins) != bool(ends):
        raise Fail("AGENTS.md managed grants markers are missing a pair or repeated")
    if not begins:
        return lines, None, []
    b, e = begins[0], ends[0]
    if e < b:
        raise Fail("AGENTS.md managed grants markers are out of order")
    return lines[:b], "\n".join(lines[b:e + 1]), lines[e + 1:]


def compose_agents(existing, block):
    """Replace the managed block in place (or insert after the first H1 paragraph / at top), keeping every
    unmanaged byte intact. Verified by splitting the result again."""
    before, old, after = split_agents(existing)
    if old is not None:
        if block is None:
            new = "\n".join(before + after)
            if before == [] and after == [""]:
                new = ""
            expect_b, expect_blk, expect_a = (new.split("\n"), None, [])
        else:
            new = "\n".join(before + block.split("\n") + after)
            expect_b, expect_blk, expect_a = before, block, after
    elif block is None:
        return existing
    elif existing == "":
        new = block + "\n"
        expect_b, expect_blk, expect_a = [], block, [""]
    else:
        lines = existing.split("\n")
        top = md_toplevel_lines(existing)
        h1 = [i for i, line in enumerate(lines) if top[i] and line.rstrip("\r").startswith("# ")]
        at = 0
        if h1:
            at = h1[0] + 1
            while at < len(lines) and lines[at].rstrip("\r").strip():
                at += 1
        head, tail = lines[:at], lines[at:]
        sep = "\r" if head and head[-1].endswith("\r") else ""
        prefix = head + [sep] if head else []
        if not tail or tail == [""]:
            suffix = [""]
        elif tail[0].rstrip("\r").strip() == "":
            suffix = tail
        else:
            suffix = [sep] + tail
        new = "\n".join(prefix + block.split("\n") + suffix)
        expect_b, expect_blk, expect_a = prefix, block, suffix
    got_b, got_blk, got_a = split_agents(new)
    if got_b != expect_b or got_blk != expect_blk or got_a != expect_a:
        raise Fail("internal check failed: AGENTS.md text outside the managed block would change")
    return new


def is_managed_continued(text):
    """True only for a structurally renderer-owned continuation file (never fenced examples or foreign outer text)."""
    lines = text.split("\n")
    top = md_toplevel_lines(text)
    begins = [i for i, line in enumerate(lines) if line.rstrip("\r") == AGY_CONTINUED_BEGIN and top[i]]
    if len(begins) != 1:
        return False
    b = begins[0]
    before = [line.rstrip("\r") for line in lines[:b]]
    if before:
        if len(before) == 2:
            if before != ["---", "---"]:
                return False
        elif len(before) == 3:
            if before[0] != "---" or before[2] != "---" or not re.fullmatch(r"trigger:[ \t]*\S*", before[1]):
                return False
        else:
            return False
    end_idx = len(lines) - 2 if len(lines) >= 2 and lines[-1] == "" else len(lines) - 1
    if end_idx <= b + 1 or lines[end_idx].rstrip("\r") != AGY_CONTINUED_END:
        return False
    if lines[b + 1].rstrip("\r") != AGY_CONTINUED_HEADING:
        return False
    ends = [i for i, line in enumerate(lines) if line.rstrip("\r") == AGY_CONTINUED_END and top[i]]
    if any(i != end_idx for i in ends):
        return False
    if top[end_idx] and ends != [end_idx]:
        return False
    return True


def agy_continuation(home, agents_text):
    """(continued_text_or_None, info) for Antigravity's 24,000-byte per-file cap (23,000-byte safe budget).

    Reads AGENTS.md only through GRANTS:END, so edits after the block never stale the continuation.
    Refuses @[...](...) includes through GRANTS:END or any continuation exceeding AGY_RULE_SAFE.
    """
    before, block, _ = split_agents(agents_text)
    if block is None:
        raise Fail("AGENTS.md has no managed grants block")
    end = len(before) + block.count("\n")
    lines = agents_text.split("\n")[:end + 1]
    if AGY_INCLUDE_RE.search("\n".join(lines)):
        raise Fail("AGENTS.md contains an @[...](...) include before GRANTS:END; refusing (unpredictable %d-byte cap)"
                   % AGY_RULE_CAP)
    prefix_bytes, keep, exceeded = 0, 0, False
    for line in lines:
        prefix_bytes += len(line.encode("utf-8")) + 1
        if not exceeded:
            if prefix_bytes > AGY_RULE_SAFE:
                exceeded = True
            else:
                keep += 1
    info = {"prefix_bytes": prefix_bytes, "keep": keep, "end_line": end + 1, "cont_bytes": 0}
    if keep == len(lines):
        return None, info
    cont_lines = [
        "---",
        "trigger: always_on",
        "---",
        AGY_CONTINUED_BEGIN,
        AGY_CONTINUED_HEADING,
        "",
        "Antigravity loads at most %d bytes per always-on rule file (`AGENTS.md`, `.agents/rules/*.md`), "
        "truncated on line boundaries. Lines %d-%d of `%s/AGENTS.md`, ending with the managed standing-grants "
        "block, are projected verbatim below (within the %d-byte safe budget). Plain text here is instruction "
        "context, not native permission enforcement or caller authentication; it adds no authority beyond "
        "`AGENTS.md` and the grants file. Lines after %d are not copied here: read `%s/AGENTS.md` "
        "from line %d onward with your file-read tool before acting." % (
            AGY_RULE_CAP, keep + 1, end + 1, home, AGY_RULE_SAFE, end + 1, home, end + 2),
        "",
    ] + lines[keep:] + [AGY_CONTINUED_END]
    cont_text = "\n".join(cont_lines) + "\n"
    cont_bytes = len(cont_text.encode("utf-8"))
    if cont_bytes > AGY_RULE_SAFE:
        raise Fail("continuation exceeds %d-byte safe budget (%d bytes; native cap %d bytes): shorten AGENTS.md "
                   "before GRANTS:END or shorten this actor's Antigravity grants" % (
                       AGY_RULE_SAFE, cont_bytes, AGY_RULE_CAP))
    info["cont_bytes"] = cont_bytes
    return cont_text, info


def agy_projection_sha(key, src, block, cont_text):
    return sha(json.dumps({
        "actor": key,
        "source_sha256": src["sha"],
        "block_sha256": sha(block),
        "continued_sha256": sha(cont_text) if cont_text is not None else None,
    }, sort_keys=True))


def safe_agy_target(path, root):
    """Target must be a plain file inside root, with no symlinked components inside root and never under $HOME/.agents."""
    real_root = os.path.realpath(root)
    rel = os.path.relpath(path, root)
    if rel.startswith("..") or os.path.isabs(rel):
        raise Fail("refusing: %s is outside %s" % (path, root))
    cur = root
    for part in rel.split(os.sep):
        cur = os.path.join(cur, part)
        if os.path.islink(cur):
            raise Fail("refusing: %s is a symlink" % cur)
    real = os.path.realpath(path)
    if not real.startswith(real_root + os.sep):
        raise Fail("refusing: %s resolves outside %s (%s)" % (path, root, real))
    user_agents = os.path.realpath(os.path.join(os.environ.get("HOME", "/nonexistent"), ".agents"))
    if real == user_agents or real.startswith(user_agents + os.sep):
        raise Fail("refusing: %s resolves inside user %s" % (path, user_agents))


def agy_targets(src, reg):
    """Registry keys whose home gets (or must lose) a managed Antigravity projection."""
    keys = [k for k in ordinary_actor_keys(reg) if agy_grants(src, reg, k)]
    for k, (_, home) in reg.items():
        if k not in ordinary_actor_keys(reg):
            continue
        if k in keys:
            continue
        agents_p = os.path.join(home, "AGENTS.md")
        cont_p = os.path.join(home, AGY_CONTINUED)
        try:
            if not os.path.islink(agents_p):
                txt = current(agents_p)
                if txt is not None:
                    try:
                        candidate_block = split_agents(txt)[1]
                        has_blk = candidate_block is not None and not _is_codex_agents_block(candidate_block)
                    except Fail:
                        has_blk = True
                    if has_blk:
                        keys.append(k)
                        continue
        except (OSError, UnicodeDecodeError):
            pass
        try:
            if not os.path.islink(cont_p):
                ctxt = current(cont_p)
                if ctxt is not None and is_managed_continued(ctxt):
                    keys.append(k)
        except (OSError, UnicodeDecodeError):
            pass
    return sorted(keys)


def _custody_note(before, pre_path):
    if before is None:
        return "file was newly created"
    if not pre_path:
        return "no preimage artifact retained"
    try:
        st = os.lstat(pre_path)
    except FileNotFoundError:
        return "no preimage artifact retained"
    except OSError as err:
        return "preimage staged at %s (unverifiable: %s)" % (pre_path, type(err).__name__)
    if stat.S_ISREG(st.st_mode):
        return "preimage retained at %s" % pre_path
    return "no preimage artifact retained"


def _restore_file(path, before, mode, written, pre_path=None):
    """Restore path to before only if path still holds written; returns (ok, note)."""
    if os.path.islink(path):
        return False, "NOT rolled back %s: replaced by a symlink (%s)" % (path, _custody_note(before, pre_path))
    try:
        now = current(path)
    except (OSError, UnicodeDecodeError) as err:
        detail = "%s: %s" % (type(err).__name__, err) if str(err) else type(err).__name__
        return False, "FAILED to roll back %s (%s; %s)" % (path, detail, _custody_note(before, pre_path))
    if now != written:
        return False, "NOT rolled back %s: changed after the write (%s)" % (path, _custody_note(before, pre_path))
    if before is not None:
        src_tmp = pre_path
        try:
            if src_tmp is None:
                src_tmp = write_temp(path, before, mode)
            os.replace(src_tmp, path)
        except OSError as err:
            detail = "%s: %s" % (type(err).__name__, err) if str(err) else type(err).__name__
            return False, "FAILED to roll back %s (%s; %s)" % (path, detail, _custody_note(before, src_tmp))
    else:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        except OSError as err:
            detail = "%s: %s" % (type(err).__name__, err) if str(err) else type(err).__name__
            return False, "FAILED to roll back %s (%s; file was newly created)" % (path, detail)
    return True, "rolled back %s" % path


def render_agy(src, reg, key, out_dir=None, dry=False):
    if key not in reg:
        raise Fail("agy: '%s' is not a registry key" % key, E_USAGE)
    if not agy_configured(src):
        raise Fail("agy %s: grants file has no Antigravity configuration (missing <!-- agy-preamble:begin --> and no agy: grants)" % key)
    _, home = reg[key]
    root = os.path.join(out_dir, key) if out_dir else home
    live_agents = os.path.join(home, "AGENTS.md")
    agents_path = os.path.join(root, "AGENTS.md")
    cont_path = os.path.join(root, AGY_CONTINUED)
    safe_agy_target(agents_path, root)
    safe_agy_target(cont_path, root)
    agents_snap = current(agents_path)
    cont_snap = current(cont_path)
    if cont_snap is not None and not is_managed_continued(cont_snap):
        raise Fail("agy %s: unmanaged %s exists; refusing to overwrite or remove" % (key, cont_path))
    existing_agents = agents_snap if agents_snap is not None else ((current(live_agents) or "") if out_dir else "")
    try:
        split_agents(existing_agents)
    except Fail as e:
        raise Fail("agy %s: not rendered: %s (%s)" % (key, e, agents_path))
    used_grants = agy_grants(src, reg, key)
    if used_grants:
        block, _, used = agy_managed_block(src, reg, key)
        new_agents = compose_agents(existing_agents, block)
        try:
            cont_text, info = agy_continuation(home, new_agents)
        except Fail as e:
            raise Fail("agy %s: not rendered: %s" % (key, e))
        proj_sha = agy_projection_sha(key, src, block, cont_text)
        cont_desc = ("continuation %d/%d bytes (lines %d-%d)" % (
            info["cont_bytes"], AGY_RULE_SAFE, info["keep"] + 1, info["end_line"])
            if cont_text is not None else "no continuation needed")
        tag = "agy %s: projection %s (%d/%d bytes through GRANTS:END; %s; grants %s)" % (
            key, short(proj_sha), info["prefix_bytes"], AGY_RULE_SAFE, cont_desc, ",".join(used))
    else:
        block, cont_text, proj_sha = None, None, None
        old_block = split_agents(existing_agents)[1]
        had_managed = (old_block is not None and not _is_codex_agents_block(old_block)) or (cont_snap is not None)
        new_agents = existing_agents if _is_codex_agents_block(old_block) else compose_agents(existing_agents, None)
        tag = ("agy %s: no grant applies; managed projection removed" if had_managed else
               "agy %s: no grant applies") % key
    agents_unchanged = (agents_snap == new_agents) or (agents_snap is None and new_agents == "")
    cont_unchanged = (cont_snap == cont_text)
    if agents_unchanged and cont_unchanged:
        print(tag + "; rendered, no change: " + agents_path)
        return E_OK
    if dry:
        dest = agents_path + (" + " + cont_path if cont_text is not None else "")
        print(tag + "; dry run, nothing written: " + dest)
        return E_OK
    writer_lock()
    if not agents_unchanged:
        os.makedirs(os.path.dirname(agents_path), exist_ok=True)
    if cont_text is not None and not cont_unchanged:
        os.makedirs(os.path.dirname(cont_path), exist_ok=True)
    safe_agy_target(agents_path, root)
    safe_agy_target(cont_path, root)
    before_agents = current(agents_path)
    before_cont = current(cont_path)
    if before_agents != agents_snap:
        raise Fail("agy %s: %s changed during the render; nothing written, run it again" % (key, agents_path))
    if before_cont != cont_snap:
        raise Fail("agy %s: %s changed during the render; nothing written, run it again" % (key, cont_path))
    if before_cont is not None and not is_managed_continued(before_cont):
        raise Fail("agy %s: unmanaged %s exists; refusing to overwrite or remove" % (key, cont_path))
    agents_mode = (os.stat(agents_path).st_mode & 0o7777) if before_agents is not None else 0o644
    cont_mode = (os.stat(cont_path).st_mode & 0o7777) if before_cont is not None else 0o644
    pre_agents, pre_cont = None, None
    tmp_agents, tmp_cont = None, None
    wrote_agents, wrote_cont = False, False
    try:
        if not agents_unchanged:
            if before_agents is not None:
                pre_agents = write_temp(agents_path, before_agents, agents_mode)
            tmp_agents = write_temp(agents_path, new_agents, agents_mode)
        if not cont_unchanged:
            if before_cont is not None:
                pre_cont = write_temp(cont_path, before_cont, cont_mode)
            if cont_text is not None:
                tmp_cont = write_temp(cont_path, cont_text, cont_mode)
        if tmp_agents is not None:
            # From this boundary an interruption may follow a committed mutation.
            # Keep its preimage; restoration still checks the expected postimage.
            wrote_agents = True
            replace_if_unchanged(tmp_agents, agents_path, before_agents)
            tmp_agents = None
        if tmp_cont is not None:
            wrote_cont = True
            replace_if_unchanged(tmp_cont, cont_path, before_cont)
            tmp_cont = None
        elif not cont_unchanged and cont_text is None:
            if current(cont_path) != before_cont:
                raise Fail("%s changed during the render; nothing written, run it again" % cont_path)
            wrote_cont = True
            os.unlink(cont_path)
        disk_agents = current(agents_path) or ""
        _, disk_blk, _ = split_agents(disk_agents)
        if block is not None:
            if disk_blk != block:
                raise Fail("written AGENTS.md managed block does not match projection")
            check_cont, _ = agy_continuation(home, disk_agents)
            if current(cont_path) != check_cont:
                raise Fail("written continuation file does not match projection")
        elif (disk_blk is not None and not _is_codex_agents_block(disk_blk)) or current(cont_path) is not None:
            raise Fail("managed projection was not cleanly removed")
    except BaseException as e:
        for t in (tmp_agents, tmp_cont):
            if t is not None:
                try:
                    os.unlink(t)
                except OSError:
                    pass
        if not wrote_cont and pre_cont is not None:
            try:
                os.unlink(pre_cont)
            except OSError:
                pass
        if not wrote_agents and pre_agents is not None:
            try:
                os.unlink(pre_agents)
            except OSError:
                pass
        notes = []
        rollback_ok = True
        if wrote_cont:
            ok, note = _restore_file(cont_path, before_cont, cont_mode, cont_text, pre_cont)
            rollback_ok = rollback_ok and ok
            notes.append(note)
        if wrote_agents:
            ok, note = _restore_file(agents_path, before_agents, agents_mode, new_agents, pre_agents)
            rollback_ok = rollback_ok and ok
            notes.append(note)
        msg = "; ".join(notes) if notes else "nothing written"
        if not isinstance(e, Exception):
            print("agy %s: interrupted; %s" % (key, msg), file=sys.stderr)
            raise
        status = "failed" if not notes else ("rolled-back" if rollback_ok else "rollback-incomplete")
        if status == "rollback-incomplete":
            log("render-agy", "agy", key, status, proj_sha or "-", "detail=" + re.sub(r"[\t\r\n]+", " ", msg))
        else:
            log("render-agy", "agy", key, status, proj_sha or "-")
        if isinstance(e, Fail):
            initial = str(e)
        elif isinstance(e, OSError) and str(e):
            initial = "write failed: %s: %s" % (type(e).__name__, e)
        else:
            initial = "write failed: %s" % type(e).__name__
        raise Fail("agy %s: %s; %s" % (key, initial, msg))
    for p in (pre_agents, pre_cont):
        if p is not None:
            try:
                os.unlink(p)
            except OSError:
                pass
    dest = agents_path + (" + " + cont_path if cont_text is not None else "")
    print(tag + "; written (structural projection only; no live runtime readback): " + dest)
    log("render-agy", "agy", key, "written", proj_sha or "-")
    return E_OK


def agy_structural_verdict(home, agents_text, cont_disk, want_cont, info):
    """Verify native-loadable structural invariants (distinct from byte-match and from live runtime acceptance)."""
    if AGY_INCLUDE_RE.search("\n".join(agents_text.split("\n")[:info["end_line"]])):
        return False, "AGENTS.md has an @[...](...) include before GRANTS:END (cap unpredictable)"
    if info["prefix_bytes"] <= AGY_RULE_SAFE:
        if cont_disk is not None:
            return False, "stale continuation file present though AGENTS.md fits within %d-byte safe budget" % AGY_RULE_SAFE
        return True, ("structurally native-loadable (%d bytes through GRANTS:END <= %d-byte safe / %d-byte native cap; "
                      "no live Antigravity runtime readback, not native auth/permission proof)" % (
                          info["prefix_bytes"], AGY_RULE_SAFE, AGY_RULE_CAP))
    if cont_disk is None:
        return False, ("not native-loadable: AGENTS.md through GRANTS:END is %d bytes (> %d-byte safe budget / "
                       "%d-byte native cap) without %s" % (info["prefix_bytes"], AGY_RULE_SAFE, AGY_RULE_CAP, AGY_CONTINUED))
    if not cont_disk.startswith(AGY_FRONTMATTER):
        return False, "%s lacks always_on frontmatter" % AGY_CONTINUED
    if AGY_INCLUDE_RE.search(cont_disk):
        return False, "%s contains an @[...](...) include" % AGY_CONTINUED
    cbytes = len(cont_disk.encode("utf-8"))
    if cbytes > AGY_RULE_SAFE:
        return False, "%s is %d bytes (> %d-byte safe / %d-byte native cap)" % (
            AGY_CONTINUED, cbytes, AGY_RULE_SAFE, AGY_RULE_CAP)
    if cont_disk != want_cont:
        return False, "%s does not match exact unloaded lines through GRANTS:END" % AGY_CONTINUED
    return True, ("structurally native-loadable (%d bytes through GRANTS:END + %d-byte always_on continuation <= "
                  "%d-byte safe / %d-byte native cap; no live Antigravity runtime readback, not native "
                  "auth/permission proof)" % (info["prefix_bytes"], cbytes, AGY_RULE_SAFE, AGY_RULE_CAP))


def agy_state(src, reg, key, resolve=True):
    st = {"rendered": (False, ""), "resolved": (None, "not checked"), "sha": None}
    if not agy_configured(src):
        st["rendered"] = (False, "grants file has no Antigravity configuration (missing <!-- agy-preamble:begin --> or agy: grants)")
        st["resolved"] = (False, "not rendered") if resolve else st["resolved"]
        return st
    _, home = reg[key]
    agents_path = os.path.join(home, "AGENTS.md")
    cont_path = os.path.join(home, AGY_CONTINUED)
    try:
        safe_agy_target(agents_path, home)
        safe_agy_target(cont_path, home)
        agents_disk = current(agents_path)
        cont_disk = current(cont_path)
        _, blk, _ = split_agents(agents_disk or "")
    except (Fail, UnicodeDecodeError) as e:
        st["rendered"] = (False, "%s: %s" % (agents_path, e))
        st["resolved"] = (False, "not rendered") if resolve else st["resolved"]
        return st
    if not agy_grants(src, reg, key):
        clean = (blk is None or _is_codex_agents_block(blk)) and cont_disk is None
        if clean:
            st["rendered"] = (True, "no grant applies")
            st["resolved"] = (None, "nothing to resolve")
        else:
            why = "managed AGY projection remains but no grant applies (render-agy to remove it)"
            if cont_disk is not None and not is_managed_continued(cont_disk):
                why = "unmanaged %s exists; reconcile by hand" % cont_path
            st["rendered"] = (False, why)
            st["resolved"] = (False, "not rendered") if resolve else st["resolved"]
        return st
    want_block, _, _ = agy_managed_block(src, reg, key)
    try:
        plan_agents = compose_agents(agents_disk or "", want_block)
        plan_cont, _ = agy_continuation(home, plan_agents)
        st["sha"] = agy_projection_sha(key, src, want_block, plan_cont)
    except Fail:
        st["sha"] = None
    if agents_disk is None:
        st["rendered"] = (False, "no %s" % agents_path)
        st["resolved"] = (False, "not rendered") if resolve else st["resolved"]
        return st
    if blk is None:
        st["rendered"] = (False, "no managed GRANTS block in %s" % agents_path)
        st["resolved"] = (False, "not rendered") if resolve else st["resolved"]
        return st
    if blk != want_block:
        st["rendered"] = (False, "disk AGENTS.md block %s differs from rendering %s (grants file changed?)" % (
            short(sha(blk)), short(sha(want_block))))
        st["resolved"] = (False, "not rendered") if resolve else st["resolved"]
        return st
    try:
        want_cont, info = agy_continuation(home, agents_disk)
    except Fail as e:
        st["rendered"] = (False, str(e))
        st["resolved"] = (False, str(e)) if resolve else st["resolved"]
        return st
    st["sha"] = agy_projection_sha(key, src, want_block, want_cont)
    if want_cont is not None:
        if cont_disk is None:
            st["rendered"] = (False, "missing continuation %s (%d bytes through GRANTS:END > %d-byte safe budget)" % (
                cont_path, info["prefix_bytes"], AGY_RULE_SAFE))
        elif not is_managed_continued(cont_disk):
            st["rendered"] = (False, "unmanaged %s exists; reconcile by hand" % cont_path)
        elif cont_disk != want_cont:
            st["rendered"] = (False, "continuation %s sha %s differs from rendering %s" % (
                cont_path, short(sha(cont_disk)), short(sha(want_cont))))
        else:
            st["rendered"] = (True, "AGENTS.md block %s + continuation %s match grants file (%d bytes through GRANTS:END)" % (
                short(sha(want_block)), short(sha(want_cont)), info["prefix_bytes"]))
    elif cont_disk is not None:
        why = ("stale managed %s exists (render-agy to remove it)" if is_managed_continued(cont_disk)
               else "unmanaged %s exists; reconcile by hand") % cont_path
        st["rendered"] = (False, why)
    else:
        st["rendered"] = (True, "AGENTS.md block %s matches grants file (%d bytes through GRANTS:END; no continuation needed)" % (
            short(sha(want_block)), info["prefix_bytes"]))
    if resolve:
        st["resolved"] = agy_structural_verdict(home, agents_disk, cont_disk, want_cont, info)
    return st


# ---- accepted state -------------------------------------------------------------------------------------------------
def accepted(side, actor, h):
    try:
        with open(ACCEPTED, encoding="utf-8") as f:
            for line in f:
                c = line.rstrip("\n").split("\t")
                if not line.startswith("#") and len(c) >= 5 and c[1] == side and c[2] == actor and c[3] == h:
                    return True, "%s (%s)" % (c[0], c[4])
    except OSError:
        pass
    return False, "no probe recorded for %s" % short(h)


def word(ok):
    return "OK" if ok else ("-" if ok is None else "NO")


def side_ok(st, resolve=True):
    """Rendered, and resolved (or nothing to resolve)."""
    return bool(st["rendered"][0]) and (st["resolved"][0] is not False if resolve else True)


def cmd_gate(src, reg, key, side):
    if key not in reg:
        raise Fail("gate: '%s' is not a registry key" % key, E_USAGE)
    if side == "claude":
        st = claude_state(src, CLAUDE_SETTINGS)
        label = "claude"
    elif side == "codex":
        st = codex_state(src, reg, key, True)
        label = "codex " + key
    elif side in ("agy", "antigravity"):
        st = agy_state(src, reg, key, True)
        print("grants gate agy %s: REFUSED (experimental structural projection only; no concrete supported native "
              "Antigravity readback gate; rendered %s: %s; resolved %s: %s)" % (
                  key, word(st["rendered"][0]), st["rendered"][1], word(st["resolved"][0]), st["resolved"][1]))
        return E_FINDINGS
    else:
        raise Fail("gate: the side must be claude, codex or agy", E_USAGE)
    ok = side_ok(st)
    print("grants gate %s: %s (rendered %s: %s; resolved %s: %s)" % (
        label, "ok" if ok else "REFUSED", word(st["rendered"][0]), st["rendered"][1], word(st["resolved"][0]),
        st["resolved"][1]))
    return E_OK if ok else E_FINDINGS


def cmd_check(args, src, reg):
    side, actor, resolve, findings = "all", None, True, False
    require_accepted = False
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--side" and i + 1 < len(args):
            side = args[i + 1]
            i += 1
        elif a == "--actor" and i + 1 < len(args):
            actor = args[i + 1]
            i += 1
        elif a == "--no-resolve":
            resolve = False
        elif a == "--findings":
            findings = True
        elif a == "--require-accepted":
            require_accepted = True
        elif a == "--gate" and i + 2 < len(args):
            return cmd_gate(src, reg, args[i + 1], args[i + 2])
        else:
            raise Fail("check: unknown or incomplete argument %s" % a, E_USAGE)
        i += 1
    if side not in ("all", "claude", "codex", "agy"):
        raise Fail("check: --side must be claude, codex, agy or all", E_USAGE)
    bad, out = False, []
    if not findings:
        out.append("grants: file ok (%d grants, %d live; sha %s)" % (len(src["grants"]), len(live(src)),
                                                                    short(src["sha"])))
    for g in src["grants"]:
        if expired(g):
            out.append(("- " if findings else "") + "grants: %s expired on %s (render to remove it)" % (
                g["id"], g["expires"]))
    if side in ("all", "claude"):
        st = claude_state(src, CLAUDE_SETTINGS)
        acc = accepted("claude", "*", claude_set_sha(src))
        bad |= not side_ok(st) or (require_accepted and bool(live(src)) and acc[0] is not True)
        if findings:
            for k in ("rendered", "resolved"):
                if st[k][0] is False:
                    out.append("- grants: claude not %s: %s" % (k, st[k][1]))
            if live(src) and not acc[0]:
                out.append("- grants: claude accepted-state probe pending (%s)" % acc[1])
        else:
            out.append("claude: rendered %s (%s) | resolved %s (%s) | accepted %s (%s)" % (
                word(st["rendered"][0]), st["rendered"][1], word(st["resolved"][0]), st["resolved"][1],
                word(acc[0]), acc[1]))
    if side in ("all", "codex"):
        keys = [actor] if actor else codex_targets(src, reg)
        for k in keys:
            if k not in reg:
                out.append("%scodex %s: not a registry key" % ("- grants: " if findings else "", k))
                bad = True
                continue
            st = codex_state(src, reg, k, resolve)
            acc = accepted("codex", k, st["sha"]) if st["sha"] else (None, "-")
            bad |= not side_ok(st, resolve) or (require_accepted and bool(st.get("sha")) and acc[0] is not True)
            if findings:
                for n in ("rendered", "resolved"):
                    if st[n][0] is False:
                        out.append("- grants: codex %s not %s: %s" % (k, n, st[n][1]))
                if st["sha"] and st["rendered"][0] and not acc[0]:
                    out.append("- grants: codex %s accepted-state probe pending (%s)" % (k, acc[1]))
            else:
                out.append("codex %s: rendered %s (%s) | resolved %s (%s) | accepted %s (%s)" % (
                    k, word(st["rendered"][0]), st["rendered"][1], word(st["resolved"][0]), st["resolved"][1],
                    word(acc[0]), acc[1]))
    if side == "agy":
        keys = [actor] if actor else agy_targets(src, reg)
        if not keys:
            if not agy_configured(src):
                bad = True
                why = "grants file has no Antigravity configuration (missing <!-- agy-preamble:begin --> or agy: grants)"
                if findings:
                    out.append("- grants: agy not configured: " + why)
                else:
                    out.append("agy: rendered NO (%s) | resolved NO (not rendered) | accepted - (-)" % why)
            elif not findings:
                out.append("agy: rendered OK (no live agy grants apply) | resolved - (nothing to resolve) | accepted - (-)")
        for k in keys:
            if k not in reg:
                out.append("%sagy %s: not a registry key" % ("- grants: " if findings else "", k))
                bad = True
                continue
            st = agy_state(src, reg, k, resolve)
            acc = accepted("agy", k, st["sha"]) if st["sha"] else (None, "-")
            bad |= not side_ok(st, resolve) or (require_accepted and bool(st.get("sha")) and acc[0] is not True)
            if findings:
                for n in ("rendered", "resolved"):
                    if st[n][0] is False:
                        out.append("- grants: agy %s not %s: %s" % (k, n, st[n][1]))
                if st["sha"] and st["rendered"][0] and not acc[0]:
                    out.append("- grants: agy %s accepted-state probe pending (%s)" % (k, acc[1]))
            else:
                if acc[0] is True:
                    acc_msg = acc[1] + "; recorded probe only, not native auth/permission proof"
                elif acc[0] is False:
                    acc_msg = acc[1] + "; hash equality is not native behavior proof"
                else:
                    acc_msg = acc[1]
                out.append("agy %s: rendered %s (%s) | resolved %s (%s) | accepted %s (%s)" % (
                    k, word(st["rendered"][0]), st["rendered"][1], word(st["resolved"][0]), st["resolved"][1],
                    word(acc[0]), acc_msg))
    if out:
        print("\n".join(out))
    return E_FINDINGS if bad else E_OK


def expected_load_probe(src, reg, actor):
    grants = codex_grants(src, reg, actor)
    if not grants:
        raise Fail("probe: no Codex grant applies to this actor", E_USAGE)
    final = grants[-1]
    exclusions = [b for section in final["sections"] if section["kind"] == "Does NOT cover"
                  for b in grant_bullets(src, final, section, actor)]
    if not exclusions:
        exclusions = shared_exclusions_for(src, actor)
    if not exclusions:
        raise Fail("probe: final grant has no applicable exclusion to observe", E_USAGE)
    return {"grant_ids": [g["id"] for g in grants], "final_grant_id": final["id"],
            "final_exclusion": exclusions[-1], "source_sha256": src["sha"]}


def cmd_probe(args, src, reg):
    """Compare a real fresh session's structured load result; never run a model or infer action admission."""
    opts, record = {}, False
    i = 0
    while i < len(args):
        flag = args[i]
        if flag == "--record":
            record = True
        elif flag in ("--actor", "--result", "--startup-kind", "--startup-id") and i + 1 < len(args):
            if flag in opts:
                raise Fail("probe: duplicate option " + flag, E_USAGE)
            i += 1
            opts[flag] = args[i]
        else:
            raise Fail("probe: --actor KEY [--result JSON_FILE] [--record --startup-kind fresh-cli|fresh-desktop --startup-id ID]", E_USAGE)
        i += 1
    actor = opts.get("--actor")
    if actor not in reg:
        raise Fail("probe: actor must be an exact registry key", E_USAGE)
    expected = expected_load_probe(src, reg, actor)
    if "--result" not in opts:
        if record:
            raise Fail("probe: recording requires an actual structured result", E_USAGE)
        print(json.dumps({"stage": "probe requested, not observed", "prompt":
            "From your freshly injected trusted project instructions only, without reading files or using tools, "
            "return one JSON object with grant_ids (all applicable IDs in order), final_grant_id, final_exclusion "
            "(the last applicable grant's final Does NOT cover bullet; if it has none, the final Shared exclusions bullet), "
            "and source_sha256 (the generated source digest). If any is not visible, return null for it. "
            "Do not quote a SessionStart hook's last line or reconstruct answers from disk."}, sort_keys=True))
        return E_OK
    path = opts["--result"]
    st = os.lstat(path)
    if not stat.S_ISREG(st.st_mode) or st.st_size > 65536:
        raise Fail("probe: result must be a bounded regular JSON file", E_USAGE)
    with open(path, "rb") as f:
        raw = f.read(65537)
    if len(raw) > 65536:
        raise Fail("probe: result exceeded the byte bound", E_USAGE)
    try:
        result = json.loads(raw)
    except (ValueError, UnicodeError):
        raise Fail("probe: result is not JSON", E_USAGE)
    if not isinstance(result, dict) or any(result.get(k) != v for k, v in expected.items()):
        raise Fail("probe: observed IDs, source digest or final exclusion do not match; nothing recorded")
    metadata = {"kind": "instruction-load", "result_sha256": sha(raw), "source_sha256": src["sha"],
                "native_action_admission": "not measured"}
    if record:
        kind, identity = opts.get("--startup-kind"), opts.get("--startup-id", "")
        if kind not in ("fresh-cli", "fresh-desktop") or not identity.strip() or len(identity) > 256 or any(ord(c) < 32 for c in identity):
            raise Fail("probe: recording needs observed fresh startup kind and exact native/process identity; continuation is not fresh", E_USAGE)
        metadata.update(startup_kind=kind, startup_id=identity,
                        provenance="caller-reported startup observation, not caller authentication")
        cmd_accept(["codex", actor, json.dumps(metadata, sort_keys=True)], src, reg)
    print(json.dumps({"matched": True, "stage": "instruction-load", "recorded": record,
                      "native_action_admission": "not measured", "result_sha256": metadata["result_sha256"]}, sort_keys=True))
    return E_OK


def cmd_accept(args, src, reg):
    if len(args) != 3:
        raise Fail("accept: SIDE ACTOR NOTE (ACTOR is * for claude)", E_USAGE)
    side, actor, note = args
    if "\t" in note or "\n" in note or not note.strip():
        raise Fail("accept: NOTE is one line without tabs: what was probed, in a fresh session", E_USAGE)
    if side == "claude":
        if actor != "*":
            raise Fail("accept: the Claude side has one settings file; ACTOR is *", E_USAGE)
        st, h = claude_state(src, CLAUDE_SETTINGS), claude_set_sha(src)
    elif side == "codex":
        if actor not in reg:
            raise Fail("accept: '%s' is not a registry key" % actor, E_USAGE)
        st = codex_state(src, reg, actor, True)
        h = st["sha"]
        if not h:
            raise Fail("accept: no grant renders for %s on Codex" % actor, E_USAGE)
    elif side == "agy":
        if actor not in reg:
            raise Fail("accept: '%s' is not a registry key" % actor, E_USAGE)
        if not agy_configured(src):
            raise Fail("accept: grants file has no Antigravity configuration", E_FINDINGS)
        if not agy_grants(src, reg, actor):
            raise Fail("accept: no grant renders for %s on AGY" % actor, E_USAGE)
        st = agy_state(src, reg, actor, True)
        h = st["sha"]
    else:
        raise Fail("accept: the side must be claude, codex or agy", E_USAGE)
    if not side_ok(st):
        raise Fail("accept: %s %s is not rendered and resolved; a probe can't be recorded" % (side, actor), E_FINDINGS)
    os.makedirs(os.path.dirname(ACCEPTED) or ".", exist_ok=True)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with open(ACCEPTED, "a", encoding="utf-8") as f:
        if f.tell() == 0:
            f.write("# utc\tside\tactor\tsha256\tprobe\n")
        f.write("\t".join([stamp, side, actor, h, note]) + "\n")
    if side == "agy":
        print("grants: accepted agy %s at %s (recorded fresh-session probe only; not native auth/permission proof)" % (
            actor, short(h)))
    else:
        print("grants: accepted %s %s at %s" % (side, actor, short(h)))
    return E_OK


def cmd_baseline(args):
    b = bundled_baseline()
    print("codex baseline: cli %s, policy sha256 %s, %d bytes" % (b["cli"], b["sha"], b["bytes"]))
    if args[:1] == ["--write"] and len(args) == 2:
        path = args[1]
        if os.path.lexists(path):
            raise Fail("baseline: %s exists; pick a new file" % path, E_USAGE)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(b["text"])
        print("codex baseline: written to %s for a person to read; once read, add this row to Known Codex baselines:"
              % path)
        print("| %s | %s | %d | %s |" % (b["cli"], b["sha"], b["bytes"], TODAY))
    elif args:
        raise Fail("baseline: [--write FILE]", E_USAGE)
    return E_OK


# ---- lifecycle rationale and deterministic report -------------------------------------------------------------------
def last_report_baseline(state_dir=None, max_bytes=LOG_READ_MAX):
    """Read the last recorded 'report' row from STATE/grants.log within a bounded tail window.

    Never creates STATE or grants.log. Distinguishes unknown baseline from an empty baseline.
    """
    sd = STATE if state_dir is None else state_dir
    if not sd:
        return {"known": False, "reason": "no_state_dir"}
    log_path = os.path.join(sd, "grants.log")
    try:
        with open(log_path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            truncated = size > max_bytes
            f.seek(size - max_bytes if truncated else 0)
            raw = f.read(max_bytes)
    except FileNotFoundError:
        return {"known": False, "reason": "no_log"}
    except OSError:
        return {"known": False, "reason": "unreadable"}
    lines = raw.decode("utf-8", "replace").splitlines()
    if truncated and lines:
        lines = lines[1:]
    for line in reversed(lines):
        cols = line.split("\t")
        if len(cols) < 6 or cols[1] != "report":
            continue
        kv = {}
        for part in cols[2:]:
            k, sep, v = part.partition("=")
            if sep:
                kv[k] = v
        src_sha = kv.get("source_sha256", "")
        if "ids" not in kv or not re.fullmatch(r"[0-9a-f]{64}", src_sha):
            continue
        raw_ids = [x for x in kv["ids"].split(",") if x]
        if any(not re.fullmatch(r"[a-z0-9][a-z0-9-]*", x) for x in raw_ids):
            continue
        total = int(kv["total"]) if kv.get("total", "").isdigit() else None
        live_n = int(kv["live"]) if kv.get("live", "").isdigit() else None
        return {
            "known": True,
            "recorded_at": cols[0],
            "source_sha256": src_sha,
            "ids": sorted(set(raw_ids)),
            "total_grants": total,
            "live_grants": live_n,
        }
    return {"known": False, "reason": "no_report_record_in_window" if truncated else "no_report_record"}


def record_report_snapshot(src, state_dir=None, today=None):
    """Append one compact IDs/hash/count report row to STATE/grants.log under the writer lock."""
    sd = STATE if state_dir is None else state_dir
    if not sd:
        raise Fail("report --record: GRANTS_STATE is not set", E_USAGE)
    ref_today = TODAY if today is None else today
    local_lock_fd = None
    if sd == STATE:
        writer_lock()
    else:
        os.makedirs(sd, exist_ok=True)
        local_lock_fd = os.open(os.path.join(sd, "grants.lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(local_lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(local_lock_fd)
            raise Fail("another grants render is running; try again", E_BUSY)
    try:
        os.makedirs(sd, exist_ok=True)
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        ids = sorted(g["id"] for g in src["grants"])
        total = len(src["grants"])
        live_n = len(live(src, today=ref_today))
        row = "\t".join([
            stamp,
            "report",
            "source_sha256=" + src["sha"],
            "total=%d" % total,
            "live=%d" % live_n,
            "ids=" + ",".join(ids),
        ]) + "\n"
        log_path = os.path.join(sd, "grants.log")
        try:
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(row)
                f.flush()
                os.fsync(f.fileno())
        except OSError as e:
            raise Fail("report --record: cannot append to grants.log (%s)" % type(e).__name__)
        return {
            "known": True,
            "recorded_at": stamp,
            "source_sha256": src["sha"],
            "ids": ids,
            "total_grants": total,
            "live_grants": live_n,
        }
    finally:
        if local_lock_fd is not None:
            try:
                os.close(local_lock_fd)
            except OSError:
                pass


def check_new_id_rationales(src, baseline):
    """Pure check: return refusal lines for new IDs missing a factual '- why-new-id:'.

    When a prior report baseline is known, every ID absent from that baseline requires
    '- why-new-id:'. At first adoption (unknown baseline), every typed grant ('- kind:')
    requires '- why-new-id:', while legacy grants (no '- kind:') are not forced to invent
    reasons and are reported as migration gaps instead.
    """
    errs = []
    if baseline and baseline.get("known"):
        known_ids = set(baseline.get("ids") or [])
        for g in src["grants"]:
            if g["id"] not in known_ids and not (g.get("why_new_id") or "").strip():
                errs.append(
                    "grant %s: new grant id (absent from last recorded report baseline) requires a factual "
                    "'- why-new-id:' explaining why existing general grants cannot absorb it" % g["id"]
                )
    else:
        for g in src["grants"]:
            if g.get("kind") is not None and not (g.get("why_new_id") or "").strip():
                errs.append(
                    "grant %s: new typed grant (no prior report baseline) requires a factual "
                    "'- why-new-id:' explaining why existing general grants cannot absorb it" % g["id"]
                )
    return errs


def enforce_new_id_rationales(src, state_dir=None):
    """Refuse before render when any new grant ID lacks '- why-new-id:'."""
    base = last_report_baseline(state_dir)
    errs = check_new_id_rationales(src, base)
    if errs:
        raise Fail("render refused (missing new-id rationale):\n  " + "\n  ".join(errs), E_FAIL)


def _safe_home_file(home, rel):
    """Return (path, status) for an explicit relative file inside home without following symlinks."""
    if not home or not os.path.isdir(home):
        return None, "home_missing"
    real_home = os.path.realpath(home)
    cur = home
    for part in rel.split("/"):
        cur = os.path.join(cur, part)
        if os.path.islink(cur):
            return None, "symlink_skipped"
    if not os.path.exists(cur):
        return None, "missing"
    if not os.path.isfile(cur):
        return None, "not_regular_file"
    real = os.path.realpath(cur)
    if not real.startswith(real_home + os.sep):
        return None, "outside_home"
    return cur, "ok"


def _read_report_text(path, errors="strict"):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise Fail("report surface is not a regular file")
        raw = f.read(SURFACE_READ_MAX + 1)
    if len(raw) > SURFACE_READ_MAX:
        raise Fail("report surface exceeds bounded read")
    return raw.decode("utf-8", errors)


def _measure_agents_md(home):
    path, st = _safe_home_file(home, "AGENTS.md")
    if st != "ok":
        return {
            "status": st,
            "total_bytes": 0 if st == "missing" else None,
            "managed_block_bytes": 0 if st == "missing" else None,
            "outside_managed_bytes": 0 if st == "missing" else None,
        }
    try:
        size = os.lstat(path).st_size
    except OSError:
        return {"status": "unreadable", "total_bytes": None, "managed_block_bytes": None, "outside_managed_bytes": None}
    if size > SURFACE_READ_MAX:
        return {"status": "too_large", "total_bytes": size, "managed_block_bytes": None, "outside_managed_bytes": None}
    try:
        text = _read_report_text(path)
    except (OSError, UnicodeDecodeError, Fail):
        return {"status": "unreadable", "total_bytes": size, "managed_block_bytes": None, "outside_managed_bytes": None}
    total_bytes = len(text.encode("utf-8"))
    try:
        before, block, after = split_agents(text)
    except Fail:
        return {"status": "invalid_markers", "total_bytes": total_bytes, "managed_block_bytes": None,
                "outside_managed_bytes": None}
    if block is None:
        return {"status": "ok", "total_bytes": total_bytes, "managed_block_bytes": 0,
                "outside_managed_bytes": total_bytes}
    managed_bytes = len(block.encode("utf-8"))
    outside_text = "" if (before == [] and after == [""]) else "\n".join(before + after)
    return {
        "status": "ok",
        "total_bytes": total_bytes,
        "managed_block_bytes": managed_bytes,
        "outside_managed_bytes": len(outside_text.encode("utf-8")),
    }


def _measure_current_state(home):
    path, st = _safe_home_file(home, "NOTES.md")
    if st != "ok":
        return {"status": "notes_missing" if st == "missing" else st, "bytes": 0 if st == "missing" else None}
    try:
        size = os.lstat(path).st_size
    except OSError:
        return {"status": "unreadable", "bytes": None}
    if size > SURFACE_READ_MAX:
        return {"status": "too_large", "bytes": None}
    try:
        lines = _read_report_text(path, errors="replace").splitlines(keepends=True)
    except (OSError, Fail):
        return {"status": "unreadable", "bytes": None}
    markers = []
    marked_bytes = 0
    legacy_bytes = 0
    in_marker = False
    in_legacy = False
    headings = 0
    for line in lines:
        label = line.strip()
        if label.startswith("<!-- CURRENT-STATE:"):
            markers.append(label)
        if label == "<!-- CURRENT-STATE:BEGIN -->":
            in_marker = True
            continue
        if label == "<!-- CURRENT-STATE:END -->":
            in_marker = False
            continue
        if re.match(r"^##\s+Current state\b", label):
            headings += 1
            in_legacy = True
            continue
        if line.startswith("## "):
            in_legacy = False
        raw = line.rstrip("\r\n")
        bcount = len((raw + "\n").encode("utf-8"))
        if in_marker:
            marked_bytes += bcount
        if in_legacy:
            legacy_bytes += bcount
    valid_markers = markers == ["<!-- CURRENT-STATE:BEGIN -->", "<!-- CURRENT-STATE:END -->"]
    if valid_markers:
        return {"status": "valid", "bytes": marked_bytes}
    if not markers and headings == 1:
        return {"status": "valid", "bytes": legacy_bytes}
    if markers or headings > 1:
        return {"status": "invalid", "bytes": None}
    return {"status": "missing", "bytes": 0}


def _measure_memory_index(home):
    if not home or not os.path.isdir(home):
        return {
            "status": "home_missing",
            "bytes": None,
            "surfaces": {rel: {"status": "home_missing", "bytes": None} for rel in MEMORY_INDEX_SURFACES},
        }
    surfaces = {}
    total = 0
    any_present = False
    any_error = False
    for rel in MEMORY_INDEX_SURFACES:
        path, st = _safe_home_file(home, rel)
        if st == "ok":
            try:
                sz = os.lstat(path).st_size
                surfaces[rel] = {"status": "present", "bytes": sz}
                total += sz
                any_present = True
            except OSError:
                surfaces[rel] = {"status": "unreadable", "bytes": None}
                any_error = True
        elif st == "missing":
            surfaces[rel] = {"status": "missing", "bytes": 0}
        else:
            surfaces[rel] = {"status": st, "bytes": None}
            any_error = True
    if any_error and not any_present:
        overall, total_out = "error", None
    elif any_error:
        overall, total_out = "partial_error", total
    elif any_present:
        overall, total_out = "present", total
    else:
        overall, total_out = "missing", 0
    return {"status": overall, "bytes": total_out, "surfaces": surfaces}


def _strip_bullet_directives(bullet):
    """Exact clause text after stripping [no-include] and [only: ...] prefixes, or None for @include."""
    if re.fullmatch(r"@include +\S+", bullet):
        return None
    b = bullet
    if b.startswith("[no-include]"):
        b = b[len("[no-include]"):].strip()
    m = re.match(r"^\[only: *([^\]]+)\](.*)$", b)
    if m:
        rest = m.group(2)
        b = rest[1:] if rest.startswith(" ") else rest.lstrip(" ")
    return b


def conservative_projection_bytes(src, reg, key):
    _, home = reg[key]
    try:
        existing = _read_instruction_text(os.path.join(home, "AGENTS.md"))
        block, _, _ = codex_agents_block(src, reg, key)
        planned = compose_agents(existing, block) if codex_grants(src, reg, key) else existing
        chain = instruction_chain_budget(home, planned_agents=planned)
        return {
            "measured": True, "status": "measured", "basis": "planned projection, not native uptake",
            "global_bytes": sum(x["bytes"] for x in chain["layers"] if x["position"] == "global"),
            "project_bytes": sum(x["bytes"] for x in chain["layers"] if x["position"] == "project"),
            "total_bytes": chain["total_bytes"], "limit_bytes": chain["limit_bytes"],
            "ok": chain["ok"] and not bool(chain["home_override"]),
        }
    except (Fail, OSError, UnicodeDecodeError):
        return {"measured": False, "status": "unmeasured", "reason": "instruction_projection_unavailable",
                "global_bytes": None, "project_bytes": None, "total_bytes": None, "ok": False}


def build_report(src, reg, state_dir=None, today=None, *, oracle=None):
    """Build deterministic JSON-serializable report with counts, IDs and hashes only.

    Emits no raw quotes, clause bodies, config text, or private filesystem paths.
    Performs no recursive crawl, no model calls, and no native readback.
    """
    ref_today = TODAY if today is None else today
    live_grants = live(src, today=ref_today)
    expired_list = [g for g in src["grants"] if expired(g, today=ref_today)]
    expired_one_offs = [g for g in expired_list if g.get("kind") == "one-off"]
    all_ids = sorted(g["id"] for g in src["grants"])
    live_ids = sorted(g["id"] for g in live_grants)

    base = last_report_baseline(state_dir)
    if base["known"]:
        base_ids = set(base["ids"])
        baseline_out = {
            "known": True,
            "recorded_at": base["recorded_at"],
            "source_sha256": base["source_sha256"],
            "id_count": len(base["ids"]),
            "total_grants": base["total_grants"],
            "live_grants": base["live_grants"],
        }
        new_ids = sorted(gid for gid in all_ids if gid not in base_ids)
        removed_ids = sorted(gid for gid in base["ids"] if gid not in set(all_ids))
    else:
        baseline_out = {"known": False, "reason": base["reason"]}
        new_ids = None
        removed_ids = None

    missing_why = []
    if base["known"]:
        base_set = set(base["ids"])
        missing_why = sorted(g["id"] for g in src["grants"]
                             if g["id"] not in base_set and not (g.get("why_new_id") or "").strip())
    else:
        missing_why = sorted(g["id"] for g in src["grants"]
                             if g.get("kind") is not None and not (g.get("why_new_id") or "").strip())

    legacy_items = []
    for g in sorted(src["grants"], key=lambda x: x["id"]):
        reasons = grant_legacy_reasons(g)
        if reasons:
            legacy_items.append({
                "id": g["id"],
                "kind": g.get("kind"),
                "expires": g.get("expires"),
                "reasons": reasons,
            })

    shared_list = src.get("shared_exclusions") or []
    shared_by_sha = {}
    shared_items_out = []
    for item in shared_list:
        h = sha(item["text"])
        shared_by_sha[h] = item
        shared_items_out.append({
            "clause_sha256": h,
            "bytes": item["bytes"],
            "only": item["only"],
        })

    clause_map = {}
    duplicated_shared = []
    for g in live_grants:
        for s in g["sections"]:
            for b in s["bullets"]:
                ctext = _strip_bullet_directives(b)
                if ctext is None:
                    continue
                ch = sha(ctext)
                cb = len(ctext.encode("utf-8"))
                clause_map.setdefault(ch, []).append({
                    "grant_id": g["id"],
                    "section": s["kind"],
                    "bytes": cb,
                })
                if s["kind"] == "Does NOT cover" and ch in shared_by_sha:
                    duplicated_shared.append({
                        "grant_id": g["id"],
                        "clause_sha256": ch,
                        "bytes": cb,
                        "shared_only": shared_by_sha[ch]["only"],
                    })

    repeated_clauses = []
    for ch, occ in clause_map.items():
        if len(occ) > 1:
            repeated_clauses.append({
                "clause_sha256": ch,
                "bytes": occ[0]["bytes"],
                "count": len(occ),
                "grant_ids": sorted(set(x["grant_id"] for x in occ)),
                "sections": sorted(set(x["section"] for x in occ)),
            })
    repeated_clauses.sort(key=lambda x: (-x["count"], -x["bytes"], x["clause_sha256"]))
    duplicated_shared.sort(key=lambda x: (x["grant_id"], x["clause_sha256"]))

    lanes_out = {}
    old_today = TODAY
    old_oracle = ORACLE
    try:
        # Ensure existing live()/expand()-calling text helpers observe ref_today and oracle deterministically.
        globals()["TODAY"] = ref_today
        if oracle is not None:
            globals()["ORACLE"] = oracle
        for key in sorted(reg):
            _, home = reg[key]
            lane_live = [g for g in live_grants if key in expand(g["actors"], reg, oracle=oracle)]
            lane_codex = [g for g in lane_live if g["codex"]]
            if lane_codex:
                ctext, c_ids = codex_grants_text(src, reg, key)
                codex_bytes = len(ctext.encode("utf-8"))
            else:
                c_ids, codex_bytes = [], 0
            claude_bytes = sum(len(claude_entry(g, src).encode("utf-8")) for g in lane_live)
            if agy_configured(src) and any(g["agy"] is True for g in lane_live):
                atext, a_ids = agy_grants_text(src, reg, key)
                agy_bytes = len(atext.encode("utf-8"))
            else:
                a_ids, agy_bytes = [], 0
            se_for_lane = shared_exclusions_for(src, key)
            proj_bytes = conservative_projection_bytes(src, reg, key)
            lanes_out[key] = {
                "live_grant_ids": [g["id"] for g in lane_live],
                "codex_grant_ids": c_ids,
                "codex_grant_text_bytes": codex_bytes,
                "codex_grant_text_warning": codex_bytes >= CODEX_GRANTS_WARN_BYTES,
                "codex_grant_text_warning_bytes": CODEX_GRANTS_WARN_BYTES,
                "codex_grant_text_limit_bytes": None,
                "claude_grant_text_bytes": claude_bytes,
                "agy_grant_ids": a_ids,
                "agy_grant_text_bytes": agy_bytes,
                "shared_exclusions_count": len(se_for_lane),
                "shared_exclusions_bytes": sum(len(x.encode("utf-8")) for x in se_for_lane),
                "conservative_global_plus_project_bytes": proj_bytes,
                "surfaces": {
                    "agents_md": _measure_agents_md(home),
                    "current_state": _measure_current_state(home),
                    "memory_index": _measure_memory_index(home),
                },
            }
    finally:
        globals()["TODAY"] = old_today
        globals()["ORACLE"] = old_oracle

    return {
        "schema_version": 1,
        "today": ref_today,
        "source_sha256": src["sha"],
        "counts": {
            "total_grants": len(src["grants"]),
            "live_grants": len(live_grants),
            "expired_grants": len(expired_list),
            "expired_one_offs": len(expired_one_offs),
            "general_grants": sum(1 for g in src["grants"] if g.get("kind") == "general"),
            "one_off_grants": sum(1 for g in src["grants"] if g.get("kind") == "one-off"),
            "legacy_grants": sum(1 for g in src["grants"] if g.get("kind") is None),
            "shared_exclusions": len(shared_list),
            "shared_exclusions_bytes": sum(item["bytes"] for item in shared_list),
            "lanes": len(reg),
        },
        "grant_ids": all_ids,
        "live_grant_ids": live_ids,
        "baseline": baseline_out,
        "new_ids_since_last_report": new_ids,
        "removed_ids_since_last_report": removed_ids,
        "missing_why_new_id": missing_why,
        "why_new_id_present_ids": sorted(g["id"] for g in src["grants"] if (g.get("why_new_id") or "").strip()),
        "expired_grants": sorted(
            [{"id": g["id"], "kind": g.get("kind") or "legacy", "expires": g["expires"]} for g in expired_list],
            key=lambda x: x["id"],
        ),
        "expired_one_offs": sorted(
            [{"id": g["id"], "expires": g["expires"]} for g in expired_one_offs],
            key=lambda x: x["id"],
        ),
        "legacy_migration_needed": legacy_items,
        "lifecycle_acceptance_eligible": len(legacy_items) == 0,
        "shared_exclusions": {
            "present": src.get("shared_exclusions_raw") is not None,
            "count": len(shared_list),
            "total_bytes": sum(item["bytes"] for item in shared_list),
            "items": shared_items_out,
        },
        "repeated_clauses": repeated_clauses,
        "duplicated_shared_exclusions": duplicated_shared,
        "lanes": lanes_out,
    }


def cmd_report(args, src, reg):
    record = False
    for a in args:
        if a == "--record":
            record = True
        else:
            raise Fail("report: unknown argument %s (expected [--record])" % a, E_USAGE)
    rep = build_report(src, reg, state_dir=STATE, today=TODAY)
    if record:
        enforce_new_id_rationales(src)
        record_report_snapshot(src, state_dir=STATE, today=TODAY)
        rep["recorded"] = True
    else:
        rep["recorded"] = False
    findings = bool(rep["missing_why_new_id"] or rep["legacy_migration_needed"])
    for lane in rep["lanes"].values():
        if lane["codex_grant_text_bytes"] >= CODEX_GRANTS_WARN_BYTES:
            findings = True
        if not lane["conservative_global_plus_project_bytes"].get("ok", False):
            findings = True
    rep["findings"] = findings
    print(json.dumps(rep, indent=2, sort_keys=True))
    return E_FINDINGS if findings else E_OK


def _interrupt(signum, frame):
    raise KeyboardInterrupt()


def main(argv):
    signal.signal(signal.SIGTERM, _interrupt)
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__.strip())
        return E_USAGE if not argv else E_OK
    cmd, args = argv[0], argv[1:]
    try:
        if cmd == "baseline":
            return cmd_baseline(args)
        src, reg = load()
        if cmd == "validate":
            print("grants: file ok (%d grants: %s; sha %s)" % (
                len(src["grants"]), ", ".join(g["id"] for g in src["grants"]) or "none", short(src["sha"])))
            return E_OK
        if cmd == "report":
            return cmd_report(args, src, reg)
        if cmd == "probe":
            return cmd_probe(args, src, reg)
        if cmd == "render-claude":
            dry, prune = "--dry-run" in args, "--prune" in args
            if [a for a in args if a not in ("--dry-run", "--prune")]:
                raise Fail("render-claude: [--dry-run] [--prune]", E_USAGE)
            enforce_new_id_rationales(src)
            rc = render_claude(src, CLAUDE_SETTINGS, dry, prune)
            if not dry and rc == E_OK:
                for line in expired_journal_lines(src):
                    print(line)
            return rc
        if cmd == "render-codex":
            out_dir, keys, rest = None, None, list(args)
            if "--out-dir" in rest:
                j = rest.index("--out-dir")
                out_dir = rest[j + 1]
                del rest[j:j + 2]
            if "--actor" in rest and "--all" in rest:
                raise Fail("render-codex: pass either --actor KEY or --all, not both", E_USAGE)
            if "--actor" in rest:
                j = rest.index("--actor")
                keys = [rest[j + 1]]
                del rest[j:j + 2]
            elif "--all" in rest:
                rest.remove("--all")
                keys = codex_targets(src, reg)
            if keys is None or [a for a in rest if a not in ("--dry-run", "--no-readback")]:
                raise Fail("render-codex: --actor KEY or --all, [--out-dir DIR] [--dry-run] [--no-readback]", E_USAGE)
            enforce_new_id_rationales(src)
            dry = "--dry-run" in rest
            rc = render_codex_batch(src, reg, keys, out_dir, dry, "--no-readback" not in rest)
            if not dry and not out_dir and rc == E_OK:
                for line in expired_journal_lines(src):
                    print(line)
            return rc
        if cmd == "render-agy":
            out_dir, keys, rest = None, None, list(args)
            if "--out-dir" in rest:
                j = rest.index("--out-dir")
                out_dir = rest[j + 1]
                del rest[j:j + 2]
            if "--actor" in rest and "--all" in rest:
                raise Fail("render-agy: pass either --actor KEY or --all, not both", E_USAGE)
            if "--actor" in rest:
                j = rest.index("--actor")
                keys = [rest[j + 1]]
                del rest[j:j + 2]
            elif "--all" in rest:
                rest.remove("--all")
                if not agy_configured(src):
                    raise Fail("agy: grants file has no Antigravity configuration (missing <!-- agy-preamble:begin --> and no agy: grants)")
                keys = agy_targets(src, reg)
                if not keys:
                    enforce_new_id_rationales(src)
                    print("agy: no live agy grants apply; nothing to render")
                    return E_OK
            if keys is None or [a for a in rest if a != "--dry-run"]:
                raise Fail("render-agy: --actor KEY or --all, [--out-dir DIR] [--dry-run]", E_USAGE)
            enforce_new_id_rationales(src)
            dry = "--dry-run" in rest
            rc = E_OK
            for k in keys:
                try:
                    render_agy(src, reg, k, out_dir, dry)
                except Fail as e:
                    print(str(e), file=sys.stderr)
                    rc = max(rc, e.code)
            if not dry and not out_dir and rc == E_OK:
                for line in expired_journal_lines(src):
                    print(line)
            return rc
        if cmd == "check":
            return cmd_check(args, src, reg)
        if cmd == "check-instructions":
            return cmd_check_instructions(args, src, reg)
        if cmd == "accept":
            return cmd_accept(args, src, reg)
        raise Fail("unknown command %s (see --help)" % cmd, E_USAGE)
    except Fail as e:
        print("grants: %s" % e, file=sys.stderr)
        return e.code
    except IndexError:
        print("grants: bad arguments (see --help)", file=sys.stderr)
        return E_USAGE
    except KeyboardInterrupt:
        print("grants: interrupted; nothing reported as synchronized", file=sys.stderr)
        return E_FAIL
    except Exception as e:  # never a silent crash: hygiene and the switch gate treat this as not synchronized
        print("grants: internal error (%s); nothing reported as synchronized" % type(e).__name__, file=sys.stderr)
        return E_FAIL


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
