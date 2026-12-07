#!/usr/bin/python3 -I
"""Shared local-session helpers for ops/for-owner, ops/for-owner-guard,
ops/clock-stamp.sh, and ops/journal-add.

Standard-library Python only (3.9+). Local files and observed system clock
only: no network, no daemon, no native provider probing, no authority grants.
"""
import datetime
import errno
import fcntl
import fnmatch
import json
import os
import re
import secrets
import shlex
import signal
import stat
import sys
import urllib.parse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

TAIL_BYTES = 2 * 1024 * 1024
MAX_PAYLOAD_BYTES = 2 * 1024 * 1024
MAX_HEADING_BYTES = 240
MAX_BODY_BYTES = 65536
COPY_CHUNK_BYTES = 65536

# Inherited filename-only heuristic; not content inspection or authorization.
SECRET_GLOBS = (
    ".env", ".env.*", "*.env", "*.pem", "*.key", "*.p12", "*.pfx",
    "*.keychain", "*.keychain-db", "id_rsa*", "id_ed25519*", "id_ecdsa*",
    "id_dsa*", ".netrc", ".npmrc", ".pypirc",
    "*credential*", "*keychain*", "*secret*", "*password*", "*passwd*",
)

TZ_NAME_RE = re.compile(r"^[A-Za-z0-9._+-]+(?:/[A-Za-z0-9._+-]+)*$")
HEADING_TIME_RE = re.compile(r"(?<!\d)\d{1,2}:\d{2}(?!\d)")
HEADING_PREFIX_RE = re.compile(r"^(#|\d{4}-\d{2}-\d{2})")

FENCE = re.compile(r"(?ms)^ {0,3}(`{3,}|~{3,})[^\n]*\n.*?(?:^ {0,3}\1[ \t]*$|\Z)")
INLINE_CODE = re.compile(r"(`+)(?:(?!\1).)+?\1", re.S)
INLINE_LINK = re.compile(
    r"\[(?:[^\[\]\n]|\[[^\[\]\n]*\])*\]"
    r"\(\s*(<[^<>\n]*>|[^\s()<>]*(?:\([^\s()]*\)[^\s()<>]*)*)"
    r"(?:\s+(?:\"[^\"\n]*\"|'[^'\n]*'|\([^()\n]*\)))?\s*\)"
)
REF_DEF = re.compile(r"(?m)^ {0,3}\[[^\]\n]+\]:[ \t]*(<[^<>\n]*>|\S+)")
SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*:")
LINE_SUFFIX = re.compile(r":\d+(?:[-:]\d+)*$")


def expand_user_strict(text):
    if not isinstance(text, str) or not text or "\x00" in text:
        raise ValueError("empty or invalid path")
    expanded = os.path.expanduser(text)
    if text.startswith("~") and expanded.startswith("~"):
        raise ValueError("cannot expand user path: %s" % text)
    return expanded


def resolve_tz(name, fail_closed=True):
    tz_name = (name or "").strip()
    if not tz_name:
        return ZoneInfo("UTC"), "UTC"
    if not TZ_NAME_RE.fullmatch(tz_name) or ".." in tz_name.split("/"):
        if fail_closed:
            raise ValueError("invalid timezone: %s" % tz_name)
        return ZoneInfo("UTC"), "UTC"
    try:
        return ZoneInfo(tz_name), tz_name
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        if fail_closed:
            raise ValueError("unknown timezone: %s" % tz_name)
        return ZoneInfo("UTC"), "UTC"


def is_within(child_real, root_real):
    try:
        return os.path.commonpath([child_real, root_real]) == root_real
    except ValueError:
        return False


def is_strictly_within(child_real, root_real):
    return child_real != root_real and is_within(child_real, root_real)


def validate_session_root(raw_root):
    expanded = expand_user_strict(raw_root)
    if not os.path.isabs(expanded):
        raise ValueError("session root must be an absolute path: %s" % raw_root)
    norm = os.path.normpath(expanded)
    if norm == os.sep:
        raise ValueError("session root cannot be filesystem root")
    try:
        st = os.lstat(norm)
    except OSError as exc:
        raise ValueError("session root is not accessible: %s (%s)" % (raw_root, exc.strerror or exc))
    if stat.S_ISLNK(st.st_mode):
        raise ValueError("session root must not be a symlink: %s" % raw_root)
    if not stat.S_ISDIR(st.st_mode):
        raise ValueError("session root is not a directory: %s" % raw_root)
    real = os.path.realpath(norm)
    if real == os.sep:
        raise ValueError("session root cannot resolve to filesystem root")
    return real


def _rel_components(rel_path):
    parts = [p for p in rel_path.split(os.sep) if p and p != "."]
    if not parts or any(p == ".." for p in parts):
        raise ValueError("path escapes session root: %s" % rel_path)
    return parts


def check_existing_components_safe(root_real, rel_parts, final_must_be_dir=True):
    cur = root_real
    for idx, part in enumerate(rel_parts):
        cur = os.path.join(cur, part)
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            return
        if stat.S_ISLNK(st.st_mode):
            raise ValueError("symlink component refused inside session root: %s" % cur)
        is_last = idx == len(rel_parts) - 1
        if (not is_last or final_must_be_dir) and not stat.S_ISDIR(st.st_mode):
            raise ValueError("non-directory component inside session root: %s" % cur)


def resolve_delivery_dir(root_real, raw_delivery):
    raw = (raw_delivery or "").strip() or "for-owner"
    if "\x00" in raw or "\n" in raw or "\r" in raw:
        raise ValueError("invalid delivery directory")
    expanded = expand_user_strict(raw)
    if not os.path.isabs(expanded):
        parts = _rel_components(expanded)
        check_existing_components_safe(root_real, parts, final_must_be_dir=True)
        cand = os.path.join(root_real, *parts)
        if not is_strictly_within(cand, root_real):
            raise ValueError("delivery directory must stay inside session root: %s" % raw)
        return cand
    norm = os.path.normpath(expanded)
    try:
        st = os.lstat(norm)
        if stat.S_ISLNK(st.st_mode):
            raise ValueError("delivery directory must not be a symlink: %s" % raw)
    except FileNotFoundError:
        pass
    real = os.path.realpath(norm)
    if not is_strictly_within(real, root_real):
        raise ValueError("delivery directory is outside session root: %s" % raw)
    rel = os.path.relpath(real, root_real)
    parts = _rel_components(rel)
    check_existing_components_safe(root_real, parts, final_must_be_dir=True)
    return os.path.join(root_real, *parts)


def secret_like(name):
    low = name.lower()
    return any(fnmatch.fnmatchcase(low, g) for g in SECRET_GLOBS)


def md_link(path):
    posix_path = path.replace(os.sep, "/")
    name = posix_path.rsplit("/", 1)[-1]
    label = name.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")
    return "[%s](%s)" % (label, urllib.parse.quote(posix_path, safe="/-_.~"))


def _ensure_private_dir_tree(root_real, target_dir):
    rel = os.path.relpath(target_dir, root_real)
    parts = _rel_components(rel)
    cur = root_real
    for part in parts:
        cur = os.path.join(cur, part)
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            os.mkdir(cur, 0o700)
            os.chmod(cur, 0o700)
            continue
        if stat.S_ISLNK(st.st_mode):
            raise ValueError("refused symlink directory: %s" % cur)
        if not stat.S_ISDIR(st.st_mode):
            raise ValueError("refused non-directory path: %s" % cur)


def _files_identical(src_fd, dest_path):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        dst_fd = os.open(dest_path, flags)
    except OSError:
        return False
    try:
        src_st = os.fstat(src_fd)
        dst_st = os.fstat(dst_fd)
        if not stat.S_ISREG(dst_st.st_mode):
            return False
        if src_st.st_size != dst_st.st_size:
            return False
        os.lseek(src_fd, 0, os.SEEK_SET)
        while True:
            b1 = os.read(src_fd, COPY_CHUNK_BYTES)
            b2 = os.read(dst_fd, COPY_CHUNK_BYTES)
            if b1 != b2:
                return False
            if not b1:
                return True
    finally:
        os.close(dst_fd)


def stage_file(src_abs, root_real, day_dir, read_fn=None):
    """Copy a validated regular non-symlink file into day_dir without clobber.

    Preserves the original file and any existing conflicting destination.
    Reuses an existing regular destination only when bytes are identical.
    Cleans up its temporary staging file on any error or signal interrupt.
    """
    if read_fn is None:
        read_fn = os.read
    base = os.path.basename(src_abs)
    dest = os.path.join(day_dir, base)
    open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    src_fd = os.open(src_abs, open_flags)
    tmp_path = None
    tmp_fd = None
    try:
        src_st = os.fstat(src_fd)
        if not stat.S_ISREG(src_st.st_mode):
            raise ValueError("not a regular file")
        _ensure_private_dir_tree(root_real, day_dir)
        try:
            dst_st = os.lstat(dest)
        except FileNotFoundError:
            dst_st = None
        if dst_st is not None:
            if stat.S_ISLNK(dst_st.st_mode):
                raise ValueError("destination is a symlink: %s" % dest)
            if not stat.S_ISREG(dst_st.st_mode):
                raise ValueError("destination is not a regular file: %s" % dest)
            if _files_identical(src_fd, dest):
                return dest
            raise ValueError("collision with existing file: %s" % dest)
        tmp_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        for _ in range(16):
            cand = os.path.join(day_dir, ".for-owner.tmp.%d.%s" % (os.getpid(), secrets.token_hex(6)))
            try:
                tmp_fd = os.open(cand, tmp_flags, 0o600)
                tmp_path = cand
                break
            except FileExistsError:
                continue
        if tmp_fd is None or tmp_path is None:
            raise OSError("cannot allocate staging temp file in %s" % day_dir)
        os.lseek(src_fd, 0, os.SEEK_SET)
        while True:
            chunk = read_fn(src_fd, COPY_CHUNK_BYTES)
            if not chunk:
                break
            view = memoryview(chunk)
            written = 0
            while written < len(view):
                n = os.write(tmp_fd, view[written:])
                if n <= 0:
                    raise OSError("short write while staging %s" % base)
                written += n
        os.fsync(tmp_fd)
        os.close(tmp_fd)
        tmp_fd = None
        try:
            os.link(tmp_path, dest)
        except FileExistsError:
            try:
                race_st = os.lstat(dest)
            except OSError:
                raise ValueError("collision at destination: %s" % dest)
            if stat.S_ISREG(race_st.st_mode) and not stat.S_ISLNK(race_st.st_mode) and _files_identical(src_fd, dest):
                return dest
            raise ValueError("collision with existing file: %s" % dest)
        return dest
    finally:
        if tmp_fd is not None:
            try:
                os.close(tmp_fd)
            except OSError:
                pass
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        try:
            os.close(src_fd)
        except OSError:
            pass


def _install_signal_handlers():
    def _handle(signum, _frame):
        raise SystemExit(128 + signum)
    for sig_name in ("SIGHUP", "SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            signal.signal(sig, _handle)


def cmd_stage(argv):
    opt_root = ""
    opt_delivery = ""
    files = []
    idx = 0
    while idx < len(argv):
        arg = argv[idx]
        if arg == "--":
            files.extend(argv[idx + 1:])
            break
        if arg in ("-h", "--help"):
            print("usage: for-owner [--root DIR] [--delivery-dir DIR] [--] FILE [FILE ...]")
            return 0
        if arg == "--root":
            if idx + 1 >= len(argv):
                print("for-owner: --root needs a directory", file=sys.stderr)
                return 2
            opt_root = argv[idx + 1]
            idx += 2
            continue
        if arg == "--delivery-dir":
            if idx + 1 >= len(argv):
                print("for-owner: --delivery-dir needs a directory", file=sys.stderr)
                return 2
            opt_delivery = argv[idx + 1]
            idx += 2
            continue
        if arg.startswith("-"):
            print("for-owner: unknown option: %s (use --help)" % arg, file=sys.stderr)
            return 2
        files.append(arg)
        idx += 1

    if not files:
        print("usage: for-owner [--root DIR] [--delivery-dir DIR] [--] FILE [FILE ...]", file=sys.stderr)
        return 2

    raw_root = opt_root or os.environ.get("AO_SH_SESSION_ROOT", "")
    if not raw_root:
        print("for-owner: no session root configured; set x_session_root in profile or pass --root DIR", file=sys.stderr)
        return 2
    try:
        root_real = validate_session_root(raw_root)
        delivery_dir = resolve_delivery_dir(root_real, opt_delivery or os.environ.get("AO_SH_DELIVERY_DIR", ""))
        tzinfo, _tz_name = resolve_tz(os.environ.get("AO_SH_TZ", ""), fail_closed=True)
    except ValueError as exc:
        print("for-owner: %s" % exc, file=sys.stderr)
        return 2

    _install_signal_handlers()
    day = datetime.datetime.now(datetime.timezone.utc).astimezone(tzinfo).date().isoformat()
    day_dir = os.path.join(delivery_dir, day)

    rc = 0
    for arg in files:
        try:
            arg.encode("utf-8")
        except UnicodeEncodeError:
            print("for-owner: invalid UTF-8 path argument", file=sys.stderr)
            rc = 1
            continue
        if not arg or "\x00" in arg or "\n" in arg or "\r" in arg:
            print("for-owner: invalid file argument", file=sys.stderr)
            rc = 1
            continue
        try:
            expanded = expand_user_strict(arg)
        except ValueError as exc:
            print("for-owner: %s" % exc, file=sys.stderr)
            rc = 1
            continue
        src_abs = os.path.abspath(expanded)
        try:
            st = os.lstat(src_abs)
        except OSError:
            print("for-owner: not accessible: %s" % arg, file=sys.stderr)
            rc = 1
            continue
        if stat.S_ISLNK(st.st_mode):
            print("for-owner: refused (symlink): %s" % arg, file=sys.stderr)
            rc = 1
            continue
        if not stat.S_ISREG(st.st_mode):
            print("for-owner: refused (not a regular file): %s" % arg, file=sys.stderr)
            rc = 1
            continue
        base = os.path.basename(src_abs)
        src_real = os.path.realpath(src_abs)
        if base in ("", ".", "..") or "\n" in base or "\r" in base:
            print("for-owner: refused (invalid file name): %s" % arg, file=sys.stderr)
            rc = 1
            continue
        if secret_like(base) or secret_like(os.path.basename(src_real)):
            print("for-owner: refused (secrets-looking name): %s" % arg, file=sys.stderr)
            rc = 1
            continue
        # Refuse paths lexically inside root_real that traverse a symlink.
        norm_abs = os.path.normpath(src_abs)
        if is_within(norm_abs, root_real):
            rel_lex = os.path.relpath(norm_abs, root_real)
            try:
                check_existing_components_safe(root_real, _rel_components(rel_lex), final_must_be_dir=False)
            except ValueError as exc:
                print("for-owner: refused (%s): %s" % (exc, arg), file=sys.stderr)
                rc = 1
                continue
            if not is_strictly_within(src_real, root_real):
                print("for-owner: refused (foreign path via symlink): %s" % arg, file=sys.stderr)
                rc = 1
                continue

        if is_strictly_within(src_real, root_real):
            rel_real = os.path.relpath(src_real, root_real)
            try:
                check_existing_components_safe(root_real, _rel_components(rel_real), final_must_be_dir=False)
                check_fd = os.open(src_real, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
                try:
                    if not stat.S_ISREG(os.fstat(check_fd).st_mode):
                        raise ValueError("not a regular file")
                finally:
                    os.close(check_fd)
            except (ValueError, OSError) as exc:
                print("for-owner: refused (%s): %s" % (exc, arg), file=sys.stderr)
                rc = 1
                continue
            dest = src_real
            note = " (already inside the session root; not copied)"
        else:
            try:
                dest = stage_file(src_abs, root_real, day_dir)
                note = ""
            except (ValueError, OSError) as exc:
                print("for-owner: refused (%s): %s" % (exc, arg), file=sys.stderr)
                rc = 1
                continue
        print("link: %s%s" % (md_link(dest), note))
        print("send: %s" % dest)
    return rc


def _guard_log(mode, cls):
    state_dir = (os.environ.get("AO_SH_STATE_DIR") or "").strip()
    if not state_dir:
        return
    try:
        expanded = expand_user_strict(state_dir)
        if not os.path.isabs(expanded):
            return
        try:
            st_dir = os.lstat(expanded)
            if stat.S_ISLNK(st_dir.st_mode) or not stat.S_ISDIR(st_dir.st_mode):
                return
        except FileNotFoundError:
            os.makedirs(expanded, mode=0o700, exist_ok=True)
        log_path = os.path.join(expanded, "for-owner-guard.log")
        try:
            st_log = os.lstat(log_path)
            if stat.S_ISLNK(st_log.st_mode) or not stat.S_ISREG(st_log.st_mode):
                return
        except FileNotFoundError:
            pass
        flags = (
            os.O_WRONLY
            | os.O_CREAT
            | os.O_APPEND
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0)
        )
        fd = os.open(log_path, flags, 0o600)
        try:
            fst = os.fstat(fd)
            if not stat.S_ISREG(fst.st_mode) or fst.st_uid != os.geteuid():
                return
            stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            os.write(fd, ("%s %s %s\n" % (stamp, mode, cls)).encode("utf-8"))
        finally:
            os.close(fd)
    except Exception:
        pass


def _resolve_guard_path(path_text, base):
    expanded = expand_user_strict(path_text)
    if not os.path.isabs(expanded):
        expanded = os.path.join(base, expanded)
    return os.path.realpath(expanded)


def _link_targets(text):
    text = FENCE.sub("", text)
    text = INLINE_CODE.sub("", text)
    for m in INLINE_LINK.finditer(text):
        yield m.group(1)
    for m in REF_DEF.finditer(text):
        yield m.group(1)


def _local_path(target):
    t = target.strip()
    if t.startswith("<") and t.endswith(">"):
        t = t[1:-1].strip()
    if not t or t.startswith("#") or t.startswith("//"):
        return None
    if SCHEME.match(t):
        if not t.lower().startswith("file:"):
            return None
        parts = urllib.parse.urlsplit(t)
        if parts.netloc and parts.netloc.lower() != "localhost":
            return None
        t = parts.path
    t = t.split("#", 1)[0].split("?", 1)[0]
    t = urllib.parse.unquote(t)
    t = LINE_SUFFIX.sub("", t)
    return t or None


def _outside_links(text, root_real):
    bad = []
    for target in _link_targets(text or ""):
        p = _local_path(target)
        if p is None:
            continue
        try:
            resolved = _resolve_guard_path(p, root_real)
            ok = is_within(resolved, root_real)
        except ValueError:
            ok = False
        if not ok and target not in bad:
            bad.append(target)
    return bad


def _transcript_reply(path):
    if not isinstance(path, str) or not path or "\x00" in path:
        return ""
    try:
        expanded = expand_user_strict(path)
        st = os.lstat(expanded)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            return ""
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(expanded, flags)
    except (ValueError, OSError):
        return ""
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            return ""
        size = fst.st_size
        os.lseek(fd, max(0, size - TAIL_BYTES), os.SEEK_SET)
        chunks = []
        remaining = TAIL_BYTES
        while remaining > 0:
            data = os.read(fd, min(COPY_CHUNK_BYTES, remaining))
            if not data:
                break
            chunks.append(data)
            remaining -= len(data)
        lines = b"".join(chunks).decode("utf-8", "replace").splitlines()
    finally:
        os.close(fd)
    parts = []
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict) or entry.get("isSidechain"):
            continue
        msg = entry.get("message")
        content = msg.get("content") if isinstance(msg, dict) else None
        if entry.get("type") == "assistant" and isinstance(content, list):
            parts.extend(
                b.get("text", "")
                for b in reversed(content)
                if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
            )
        elif entry.get("type") == "user":
            if isinstance(content, str) or (
                isinstance(content, list)
                and any(isinstance(b, dict) and b.get("type") == "text" for b in content)
            ):
                break
    return "\n".join(reversed(parts))


def _guard_root(opt_root, data):
    explicit = opt_root or os.environ.get("AO_SH_SESSION_ROOT", "")
    if explicit:
        return validate_session_root(explicit)
    for cand in (os.environ.get("CLAUDE_PROJECT_DIR", ""), (data or {}).get("cwd", "")):
        if isinstance(cand, str) and cand.strip():
            return validate_session_root(cand)
    raise ValueError("no session root available")


def _emit_json(obj):
    sys.stdout.write(json.dumps(obj) + "\n")


def _guard_pretool(data, root_real):
    if data.get("tool_name") != "SendUserFile":
        return
    tool_input = data.get("tool_input")
    if not isinstance(tool_input, dict):
        return
    files = tool_input.get("files")
    if isinstance(files, str):
        files = [files]
    elif not isinstance(files, list):
        return
    base = root_real
    cwd = data.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        try:
            cwd_exp = expand_user_strict(cwd)
            if os.path.isabs(cwd_exp) and os.path.isdir(cwd_exp):
                base = os.path.realpath(cwd_exp)
        except ValueError:
            pass
    bad = []
    for item in files:
        if not isinstance(item, str) or not item.strip():
            continue
        try:
            resolved = _resolve_guard_path(item, base)
            ok = is_strictly_within(resolved, root_real)
        except ValueError:
            ok = False
        if not ok:
            bad.append(item)
    if not bad:
        return
    _guard_log("pretool", "deny n=%d" % len(bad))
    reason = (
        "Blocked by for-owner-guard: SendUserFile targets must stay inside the configured "
        "session root (%s). Outside: %s. Stage each file first with: ops/for-owner %s  "
        "then send the printed send: path."
        % (root_real, ", ".join(bad), " ".join(shlex.quote(f) for f in bad))
    )
    _emit_json({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    })


def _guard_stop(data, root_real):
    if data.get("stop_hook_active"):
        return
    text = data.get("last_assistant_message")
    if not isinstance(text, str) or not text.strip():
        text = _transcript_reply(data.get("transcript_path"))
    bad = _outside_links(text, root_real)
    if not bad:
        return
    _guard_log("stop", "block n=%d" % len(bad))
    reason = (
        "for-owner-guard: reply links point outside the configured session root (%s):\n%s\n"
        "Run ops/for-owner <path> for each file to stage it inside the session root, then post "
        "a short follow-up with the printed link."
        % (root_real, "\n".join("- " + b for b in bad))
    )
    _emit_json({"decision": "block", "reason": reason})


def cmd_guard(argv):
    opt_root = ""
    mode = ""
    idx = 0
    while idx < len(argv):
        arg = argv[idx]
        if arg in ("-h", "--help"):
            print("usage: for-owner-guard [--root DIR] pretool|stop")
            return 0
        if arg == "--root":
            if idx + 1 >= len(argv):
                _guard_log("-", "fail-open bad-args")
                return 0
            opt_root = argv[idx + 1]
            idx += 2
            continue
        if not mode:
            mode = arg
            idx += 1
            continue
        _guard_log(mode or "-", "fail-open bad-args")
        return 0

    try:
        raw = sys.stdin.buffer.read(MAX_PAYLOAD_BYTES + 1)
        if len(raw) > MAX_PAYLOAD_BYTES:
            _guard_log(mode or "-", "fail-open payload-too-large")
            return 0
        data = json.loads(raw.decode("utf-8") if raw else "{}")
        if not isinstance(data, dict):
            raise ValueError("input not an object")
        if mode not in ("pretool", "stop"):
            _guard_log(mode or "-", "fail-open bad-mode")
            return 0
        if mode == "pretool" and data.get("tool_name") != "SendUserFile":
            return 0
        if mode == "stop" and data.get("stop_hook_active"):
            return 0
        root_real = _guard_root(opt_root, data)
        if mode == "pretool":
            _guard_pretool(data, root_real)
        else:
            _guard_stop(data, root_real)
    except Exception as exc:
        _guard_log(mode or "-", "fail-open %s" % type(exc).__name__)
    return 0


def cmd_clock(argv):
    fmt = "plain"
    if len(argv) == 1:
        if argv[0] in ("-h", "--help"):
            print("usage: clock-stamp.sh [--plain | --codex | --agy]")
            return 0
        if argv[0] == "--plain":
            fmt = "plain"
        elif argv[0] == "--codex":
            fmt = "codex"
        elif argv[0] == "--agy":
            fmt = "agy"
        else:
            print("clock-stamp.sh: unknown option: %s (see --help)" % argv[0], file=sys.stderr)
            return 2
    elif len(argv) > 1:
        print("usage: clock-stamp.sh [--plain | --codex | --agy]", file=sys.stderr)
        return 2

    tzinfo, tz_name = resolve_tz(os.environ.get("AO_SH_TZ", ""), fail_closed=False)
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_local = now_utc.astimezone(tzinfo)
    utc_str = now_utc.strftime("%Y-%m-%d %H:%M UTC")
    abbr = now_local.strftime("%Z") or now_local.strftime("%z")
    local_str = "%s %s (%s)" % (now_local.strftime("%Y-%m-%d %H:%M"), abbr, now_local.strftime("%a"))
    if abbr == "UTC" and now_local.utcoffset() == datetime.timedelta(0):
        stamp = local_str
    else:
        stamp = "%s; %s" % (local_str, utc_str)
    msg = (
        "Clock, read from the system at this prompt: %s. "
        "Any time you write must come from this stamp or a fresh date read, never an estimate. "
        "Journal entries go through ops/journal-add, which stamps its own time."
        % stamp
    )
    if fmt == "codex":
        _emit_json({
            "hookSpecificOutput": {
                "hookEventName": "UserPromptSubmit",
                "additionalContext": msg,
            }
        })
    elif fmt == "agy":
        _emit_json({
            "injectSteps": [
                {"systemMessage": {"systemMessage": msg}}
            ]
        })
    else:
        sys.stdout.write(msg + "\n")
    return 0


def _validate_heading(raw_heading):
    try:
        raw_heading.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("heading is not valid UTF-8")
    heading = raw_heading.strip()
    if not heading:
        raise ValueError("empty heading")
    if len(heading.encode("utf-8")) > MAX_HEADING_BYTES:
        raise ValueError("heading exceeds %d UTF-8 bytes" % MAX_HEADING_BYTES)
    for ch in heading:
        code = ord(ch)
        if code < 0x20 or code == 0x7F or (0x80 <= code <= 0x9F) or ch in ("\u2028", "\u2029"):
            raise ValueError("heading must be a single line with no control characters")
    if heading in ("-h", "--help"):
        raise ValueError("help flag is not a valid heading")
    if HEADING_TIME_RE.search(heading):
        raise ValueError(
            "heading contains a clock time (HH:MM); journal-add stamps the real time itself"
        )
    if HEADING_PREFIX_RE.match(heading):
        raise ValueError(
            "heading starts with '#' or a date; journal-add writes the heading prefix itself"
        )
    return heading


def _resolve_journal_target(opt_file):
    raw_root = (os.environ.get("AO_SH_SESSION_ROOT") or "").strip()
    root_real = validate_session_root(raw_root) if raw_root else None
    if opt_file:
        expanded = expand_user_strict(opt_file)
        target = os.path.abspath(expanded)
        if root_real is not None and is_within(target, root_real):
            rel = os.path.relpath(target, root_real)
            if rel != ".":
                check_existing_components_safe(root_real, _rel_components(rel), final_must_be_dir=False)
        return target, root_real
    raw_cfg = (os.environ.get("AO_SH_JOURNAL_PATH") or "").strip()
    if not raw_cfg:
        raise ValueError(
            "no journal path configured; set x_journal_path in profile or pass --file PATH"
        )
    expanded = expand_user_strict(raw_cfg)
    if not os.path.isabs(expanded):
        if root_real is None:
            raise ValueError(
                "relative x_journal_path requires x_session_root in profile: %s" % raw_cfg
            )
        parts = _rel_components(expanded)
        check_existing_components_safe(root_real, parts, final_must_be_dir=False)
        return os.path.join(root_real, *parts), root_real
    target = os.path.normpath(expanded)
    if root_real is not None and is_within(target, root_real):
        rel = os.path.relpath(target, root_real)
        if rel != ".":
            check_existing_components_safe(root_real, _rel_components(rel), final_must_be_dir=False)
    return target, root_real


def cmd_journal(argv):
    opt_file = ""
    positionals = []
    idx = 0
    saw_end_opts = False
    while idx < len(argv):
        arg = argv[idx]
        if not saw_end_opts:
            if arg == "--":
                saw_end_opts = True
                idx += 1
                continue
            if arg in ("-h", "--help"):
                if len(argv) == 1 or (len(argv) == 3 and argv[0] == "--file" and idx == 2):
                    print('usage: journal-add [--file PATH] [--] "Heading text" < body.md')
                    return 0
                print("journal-add: unexpected arguments with %s" % arg, file=sys.stderr)
                return 2
            if arg == "--file":
                if idx + 1 >= len(argv):
                    print("journal-add: --file needs a path", file=sys.stderr)
                    return 2
                opt_file = argv[idx + 1]
                idx += 2
                continue
            if arg.startswith("-"):
                print("journal-add: unknown option: %s (see --help)" % arg, file=sys.stderr)
                return 2
        positionals.append(arg)
        idx += 1

    if len(positionals) != 1:
        print('usage: journal-add [--file PATH] [--] "Heading text" < body.md', file=sys.stderr)
        return 2

    try:
        heading = _validate_heading(positionals[0])
        tzinfo, _tz_name = resolve_tz(os.environ.get("AO_SH_TZ", ""), fail_closed=True)
        target, root_real = _resolve_journal_target(opt_file)
    except ValueError as exc:
        print("journal-add: refused: %s" % exc, file=sys.stderr)
        return 2

    body = ""
    if sys.stdin is not None and not sys.stdin.isatty():
        raw_body = sys.stdin.buffer.read(MAX_BODY_BYTES + 1)
        if len(raw_body) > MAX_BODY_BYTES:
            print("journal-add: refused: body exceeds %d-byte limit" % MAX_BODY_BYTES, file=sys.stderr)
            return 2
        if b"\x00" in raw_body:
            print("journal-add: refused: body contains NUL byte", file=sys.stderr)
            return 2
        try:
            body = raw_body.decode("utf-8")
        except UnicodeDecodeError:
            print("journal-add: refused: body is not valid UTF-8", file=sys.stderr)
            return 2
        body = body.replace("\r\n", "\n").replace("\r", "\n").strip("\n")

    try:
        st = os.lstat(target)
    except FileNotFoundError:
        print("journal-add: no such file: %s" % target, file=sys.stderr)
        return 1
    except OSError as exc:
        print("journal-add: cannot access %s: %s" % (target, exc.strerror or exc), file=sys.stderr)
        return 1

    if stat.S_ISLNK(st.st_mode):
        print("journal-add: refused (symlink): %s" % target, file=sys.stderr)
        return 2
    if not stat.S_ISREG(st.st_mode):
        print("journal-add: refused (not a regular file): %s" % target, file=sys.stderr)
        return 2
    if st.st_uid != os.geteuid():
        print("journal-add: refused (file not owned by current user): %s" % target, file=sys.stderr)
        return 2
    if root_real is not None:
        target_real = os.path.realpath(target)
        if is_within(os.path.normpath(target), root_real) and not is_strictly_within(target_real, root_real):
            print("journal-add: refused (path escapes session root): %s" % target, file=sys.stderr)
            return 2

    flags = os.O_RDWR | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(target, flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            print("journal-add: refused (symlink): %s" % target, file=sys.stderr)
            return 2
        print("journal-add: cannot open %s: %s" % (target, exc.strerror or exc), file=sys.stderr)
        return 1

    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            print("journal-add: refused (not a regular file): %s" % target, file=sys.stderr)
            return 2
        if fst.st_uid != os.geteuid():
            print("journal-add: refused (file not owned by current user): %s" % target, file=sys.stderr)
            return 2
        fcntl.flock(fd, fcntl.LOCK_EX)
        now = datetime.datetime.now(datetime.timezone.utc).astimezone(tzinfo)
        tz_label = now.strftime("%Z") or now.strftime("%z")
        line = "### %s %s \u2014 %s" % (now.strftime("%Y-%m-%d %H:%M"), tz_label, heading)
        entry = line + "\n" + (body + "\n" if body else "")
        size = os.fstat(fd).st_size
        tail = b""
        if size:
            os.lseek(fd, max(0, size - 2), os.SEEK_SET)
            tail = os.read(fd, 2)
        if not size or tail == b"\n\n":
            prefix = ""
        elif tail.endswith(b"\n"):
            prefix = "\n"
        else:
            prefix = "\n\n"
        data = (prefix + entry).encode("utf-8")
        written = os.write(fd, data)
        if written != len(data):
            print("journal-add: short write (%d of %d bytes) to %s" % (written, len(data), target), file=sys.stderr)
            return 1
        os.fsync(fd)
    finally:
        os.close(fd)
    print(line)
    return 0


def main(argv):
    if not argv:
        print("usage: session-helpers.py <stage|guard|clock|journal> [ARGS...]", file=sys.stderr)
        return 2
    sub, rest = argv[0], argv[1:]
    if sub == "stage":
        return cmd_stage(rest)
    if sub == "guard":
        return cmd_guard(rest)
    if sub == "clock":
        return cmd_clock(rest)
    if sub == "journal":
        return cmd_journal(rest)
    print("session-helpers.py: unknown subcommand: %s" % sub, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
