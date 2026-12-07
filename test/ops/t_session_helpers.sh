#!/bin/sh
# shellcheck disable=SC2016,SC2034
# (SC2016: single-quoted code is passed to python3 on purpose;
#  SC2034: rc and friends are read by the harness in lib.sh.)
# t_session_helpers.sh - for-owner, for-owner-guard, clock-stamp.sh, journal-add.
. "$(dirname -- "$0")/lib.sh"

# Same safe Python chooser as the scripts (avoids macOS /usr/bin/python3 shim).
choose_python() {
  _u=$(uname -s 2>/dev/null) || return 1
  case $_u in
    Darwin)
      _dev=$(xcode-select -p 2>/dev/null) || return 1
      case $_dev in /*) [ -x "$_dev/usr/bin/python3" ] && printf '%s\n' "$_dev/usr/bin/python3" && return 0 ;; esac
      ;;
    Linux)
      [ -x /usr/bin/python3 ] && printf '%s\n' /usr/bin/python3 && return 0
      ;;
  esac
  return 1
}

test_for_owner_requires_explicit_root_and_help_has_no_effect() {
  mkdir -p "$T/ext" "$T/session"
  printf 'hello\n' >"$T/ext/doc.txt"

  run for-owner --help
  assert_rc 0
  assert_has "$T/out" "for-owner"
  assert_has "$T/out" "x_session_root"
  assert_no_file "$T/session/for-owner"

  run for-owner -h
  assert_rc 0
  assert_has "$T/out" "for-owner"

  # No x_session_root in profile and no --root: fail closed (exit 2).
  # Ambient AO_SH_SESSION_ROOT must not bypass profile config.
  AO_SH_SESSION_ROOT="$T/session" "$AO_TEST_SHELL" "$SCRIPTS/for-owner" "$T/ext/doc.txt" \
    </dev/null >"$T/out" 2>"$T/err"
  rc=$?
  assert_rc 2
  assert_has "$T/err" "no session root configured"
  assert_no_file "$T/session/for-owner"

  # Unknown option rejected with no writes.
  profile_set x_session_root "$T/session"
  run for-owner --bogus "$T/ext/doc.txt"
  assert_rc 2
  assert_has "$T/err" "unknown option"
  assert_no_file "$T/session/for-owner"

  # Symlinked session root is refused.
  ln -s "$T/session" "$T/session-link"
  run for-owner --root "$T/session-link" "$T/ext/doc.txt"
  assert_rc 2
  assert_has "$T/err" "symlink"

  # Foreign delivery_dir outside session root is refused.
  run for-owner --root "$T/session" --delivery-dir "$T/ext" "$T/ext/doc.txt"
  assert_rc 2
  assert_has "$T/err" "outside session root"

  run for-owner --root "$T/session" --delivery-dir "../ext" "$T/ext/doc.txt"
  assert_rc 2
  assert_has "$T/err" "escapes session root"
}

test_for_owner_stages_preserves_original_and_reuses_identical() {
  py=$(choose_python) || { _fail "system python3 unavailable"; return; }
  mkdir -p "$T/session/notes" "$T/ext"
  printf 'Original report bytes: café — 100%%\n' >"$T/ext/brief (v1).txt"
  cp "$T/ext/brief (v1).txt" "$T/orig-copy"
  printf 'Inside session note.\n' >"$T/session/notes/plan.md"

  profile_set x_session_root "$T/session"
  profile_set x_delivery_dir "staged/files"
  profile_set owner_tz "UTC"

  today_utc=$(TZ=UTC date '+%Y-%m-%d')
  run for-owner "$T/ext/brief (v1).txt" "$T/session/notes/plan.md"
  assert_rc 0

  staged="$T/session/staged/files/$today_utc/brief (v1).txt"
  assert_file "$staged"
  cmp -s "$T/orig-copy" "$T/ext/brief (v1).txt" || _fail "original file was altered"
  cmp -s "$T/orig-copy" "$staged" || _fail "staged copy differs from original"

  # Modes: date dir 0700, staged file 0600.
  modes=$("$py" -I -B -c 'import os,sys; print(oct(os.stat(sys.argv[1]).st_mode & 0o777), oct(os.stat(sys.argv[2]).st_mode & 0o777))' \
    "$T/session/staged/files/$today_utc" "$staged")
  assert_eq "$modes" "0o700 0o600" "staged permissions"

  # Output prints escaped absolute local markdown links and canonical send paths.
  printf 'Bracket note.\n' >"$T/ext/notes [draft].txt"
  run for-owner "$T/ext/brief (v1).txt" "$T/ext/notes [draft].txt" "$T/session/notes/plan.md"
  assert_rc 0
  staged_brackets="$T/session/staged/files/$today_utc/notes [draft].txt"
  assert_file "$staged_brackets"
  "$py" -I -B - "$T/out" "$staged" "$staged_brackets" "$T/session/notes/plan.md" <<'PY'
import sys, urllib.parse
out = open(sys.argv[1], encoding="utf-8").read().splitlines()
staged, staged_brackets, inside = sys.argv[2:5]
q = lambda p: urllib.parse.quote(p, safe="/-_.~")
assert ("link: [brief (v1).txt](%s)" % q(staged)) in out, out
assert ("send: %s" % staged) in out, out
assert ("link: [notes \\[draft\\].txt](%s)" % q(staged_brackets)) in out, out
assert ("send: %s" % staged_brackets) in out, out
assert ("link: [plan.md](%s) (already inside the session root; not copied)" % q(inside)) in out, out
assert ("send: %s" % inside) in out, out
PY
  assert_eq "$?" 0 "absolute escaped markdown links and send paths"
  assert_no_file "$T/session/staged/files/$today_utc/plan.md"

  # Printed absolute links inside the session root are accepted by for-owner-guard stop.
  "$py" -I -B - "$T/out" "$T/session" >"$T/guard-in" <<'PY'
import json, sys
links = [line[len("link: "):].split(" (already inside", 1)[0]
         for line in open(sys.argv[1], encoding="utf-8").read().splitlines()
         if line.startswith("link: ")]
assert len(links) == 3, links
print(json.dumps({"last_assistant_message": "Files: " + ", ".join(links), "cwd": sys.argv[2]}))
PY
  assert_eq "$?" 0 "build stop payload from printed absolute links"
  "$AO_TEST_SHELL" "$SCRIPTS/for-owner-guard" stop <"$T/guard-in" >"$T/guard-out" 2>"$T/guard-err"
  assert_eq "$?" 0 "guard stop on printed absolute links"
  assert_eq "$(cat "$T/guard-out")" "" "printed absolute links inside root must not be blocked"

  # Idempotent reuse on identical bytes; no stray temp files.
  run for-owner "$T/ext/brief (v1).txt"
  assert_rc 0
  assert_has "$T/out" "send: $staged"
  set -- "$T/session/staged/files/$today_utc"/.for-owner.tmp.*
  assert_no_file "$1"

  # Direct executable invocation and -- handling for dash-prefixed filename.
  printf 'dash file\n' >"$T/ext/-dash.txt"
  "$SCRIPTS/for-owner" -- "$T/ext/-dash.txt" </dev/null >"$T/out" 2>"$T/err"
  assert_eq "$?" 0 "direct exec for-owner with --"
  assert_file "$T/session/staged/files/$today_utc/-dash.txt"
}

test_for_owner_refuses_collisions_symlinks_foreign_paths_and_secrets() {
  mkdir -p "$T/session" "$T/ext/a" "$T/ext/b"
  profile_set x_session_root "$T/session"
  profile_set owner_tz "UTC"
  today_utc=$(TZ=UTC date '+%Y-%m-%d')

  printf 'version one\n' >"$T/ext/a/report.txt"
  printf 'version two\n' >"$T/ext/b/report.txt"
  run for-owner "$T/ext/a/report.txt"
  assert_rc 0
  staged="$T/session/for-owner/$today_utc/report.txt"
  assert_file "$staged"

  # Conflicting filename collision is refused; both existing and source preserved.
  run for-owner "$T/ext/b/report.txt"
  assert_rc 1
  assert_has "$T/err" "collision"
  assert_eq "$(cat "$staged")" "version one" "existing staged file preserved on collision"
  assert_eq "$(cat "$T/ext/b/report.txt")" "version two" "source file preserved on collision"

  # Source symlink (outside or inside session root) is refused.
  ln -s "$T/ext/a/report.txt" "$T/ext/sym-report.txt"
  run for-owner "$T/ext/sym-report.txt"
  assert_rc 1
  assert_has "$T/err" "symlink"
  assert_no_file "$T/session/for-owner/$today_utc/sym-report.txt"

  ln -s "$T/ext/a/report.txt" "$T/session/inside-sym.txt"
  run for-owner "$T/session/inside-sym.txt"
  assert_rc 1
  assert_has "$T/err" "symlink"

  # Symlinked directory inside session root escaping to outside path is refused.
  ln -s "$T/ext/a" "$T/session/escape-dir"
  run for-owner "$T/session/escape-dir/report.txt"
  assert_rc 1
  assert_has "$T/err" "symlink"

  # Dangling symlink at staging destination is refused and target is never created.
  printf 'trap payload\n' >"$T/ext/trap.txt"
  ln -s "$T/ext/must-not-exist.txt" "$T/session/for-owner/$today_utc/trap.txt"
  run for-owner "$T/ext/trap.txt"
  assert_rc 1
  assert_has "$T/err" "symlink"
  assert_no_file "$T/ext/must-not-exist.txt"

  # Non-regular files (directory, FIFO) are refused without hanging.
  run for-owner "$T/ext/a"
  assert_rc 1
  assert_has "$T/err" "not a regular file"
  mkfifo "$T/ext/pipe.txt"
  run for-owner "$T/ext/pipe.txt"
  assert_rc 1
  assert_has "$T/err" "not a regular file"

  # Secrets-looking filenames are refused (both outside and inside session root).
  for name in ".env" "prod.pem" "my_secret_notes.txt" "id_ed25519"; do
    printf 'dummy\n' >"$T/ext/$name"
    run for-owner "$T/ext/$name"
    assert_rc 1
    assert_has "$T/err" "secrets-looking"
    assert_no_file "$T/session/for-owner/$today_utc/$name"
  done
}

test_for_owner_interrupt_cleans_temp_and_preserves_original() {
  py=$(choose_python) || { _fail "system python3 unavailable"; return; }
  mkdir -p "$T/session" "$T/ext"
  # Deterministic mid-copy SIGTERM (143) and SIGHUP (129) in disposable
  # subprocesses against the real stage_file and signal handlers.
  "$py" -I -B - "$py" "$SCRIPTS/lib/session-helpers.py" "$T/session" "$T/ext/big.bin" <<'PY'
import os
import signal
import subprocess
import sys

py_bin, mod_path, root_arg, src = sys.argv[1:5]
root = os.path.realpath(root_arg)
payload = (b"0123456789abcdef" * 4096) * 4  # 256 KiB (4 chunks of 64 KiB)
with open(src, "wb") as f:
    f.write(payload)

child_code = """
import importlib.util, os, signal, sys
spec = importlib.util.spec_from_file_location("session_helpers", sys.argv[1])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
root, src, day_dir, sig_name = sys.argv[2:6]
sig = getattr(signal, sig_name)
mod._install_signal_handlers()
reads = {"n": 0}
def interrupt_after_first_chunk(fd, size):
    reads["n"] += 1
    if reads["n"] == 2:
        os.kill(os.getpid(), sig)
    return os.read(fd, size)
mod.stage_file(src, root, day_dir, read_fn=interrupt_after_first_chunk)
"""

for sig_name, expected_rc in (("SIGTERM", 128 + signal.SIGTERM), ("SIGHUP", 128 + signal.SIGHUP)):
    day_dir = os.path.join(root, "for-owner", "2026-12-06-" + sig_name.lower())
    proc = subprocess.run(
        [py_bin, "-I", "-B", "-c", child_code, mod_path, root, src, day_dir, sig_name],
        capture_output=True,
        timeout=5,
        check=False,
    )
    assert proc.returncode == expected_rc, "%s: expected exit %d, got %d (stderr=%r)" % (
        sig_name, expected_rc, proc.returncode, proc.stderr
    )
    assert not os.path.exists(os.path.join(day_dir, "big.bin")), "%s: partial target file left behind" % sig_name
    leftovers = [n for n in os.listdir(day_dir) if n.startswith(".for-owner.tmp.")]
    assert not leftovers, "%s: staging temp files left behind: %r" % (sig_name, leftovers)
    with open(src, "rb") as f:
        assert f.read() == payload, "%s: original source file modified" % sig_name
PY
  rc=$?
  assert_rc 0
}

test_for_owner_guard_pretool_and_stop_file_root_only() {
  py=$(choose_python) || { _fail "system python3 unavailable"; return; }
  mkdir -p "$T/session/sub" "$T/ext"
  printf 'inside\n' >"$T/session/sub/ok.pdf"
  printf 'outside\n' >"$T/ext/out.pdf"
  ln -s "$T/ext/out.pdf" "$T/session/escape-link.pdf"
  ln -s "$T/ext/dangling-out.pdf" "$T/session/dangling-escape.pdf"
  profile_set x_session_root "$T/session"

  run for-owner-guard --help
  assert_rc 0
  assert_has "$T/out" "for-owner-guard"

  # PreToolUse: inside SendUserFile -> emits NOTHING (never "allow").
  printf '{"tool_name":"SendUserFile","cwd":"%s","tool_input":{"files":["%s"]}}' \
    "$T/session" "$T/session/sub/ok.pdf" \
    | "$AO_TEST_SHELL" "$SCRIPTS/for-owner-guard" pretool >"$T/out" 2>"$T/err"
  assert_eq "$?" 0
  assert_eq "$(cat "$T/out")" "" "inside file must not emit allow or any decision"

  # PreToolUse: outside SendUserFile -> deny with ops/for-owner guidance.
  printf '{"tool_name":"SendUserFile","cwd":"%s","tool_input":{"files":["%s"]}}' \
    "$T/session" "$T/ext/out.pdf" \
    | "$AO_TEST_SHELL" "$SCRIPTS/for-owner-guard" pretool >"$T/out" 2>"$T/err"
  assert_eq "$?" 0
  "$py" -I -B - "$T/out" <<'PY'
import json, sys
d = json.loads(open(sys.argv[1], encoding="utf-8").read())
h = d["hookSpecificOutput"]
assert h["hookEventName"] == "PreToolUse"
assert h["permissionDecision"] == "deny"
assert "ops/for-owner" in h["permissionDecisionReason"]
PY
  assert_eq "$?" 0 "pretool deny JSON shape"

  # PreToolUse: live symlink and dangling symlink escaping session root -> deny.
  for bad in "$T/session/escape-link.pdf" "$T/session/dangling-escape.pdf" "../ext/out.pdf"; do
    printf '{"tool_name":"SendUserFile","cwd":"%s","tool_input":{"files":["%s"]}}' \
      "$T/session" "$bad" \
      | "$AO_TEST_SHELL" "$SCRIPTS/for-owner-guard" pretool >"$T/out" 2>"$T/err"
    assert_eq "$?" 0
    assert_has "$T/out" '"permissionDecision": "deny"'
  done

  # PreToolUse: unrelated tool (Bash / Read) with outside path -> emits NOTHING.
  for tool in Bash Read Write Edit; do
    printf '{"tool_name":"%s","cwd":"%s","tool_input":{"files":["%s"],"command":"cat %s"}}' \
      "$tool" "$T/session" "$T/ext/out.pdf" "$T/ext/out.pdf" \
      | "$AO_TEST_SHELL" "$SCRIPTS/for-owner-guard" pretool >"$T/out" 2>"$T/err"
    assert_eq "$?" 0
    assert_eq "$(cat "$T/out")" "" "unrelated tool $tool must pass through silently"
  done

  # Stop: inside links, web URLs, anchors, and code blocks -> emits NOTHING.
  "$py" -I -B -c '
import json, sys
msg = (
    "See [ok](sub/ok.pdf), [web](https://example.com/x), [anchor](#sec), "
    "`[inline](/etc/hosts)` and:\n```\n[fenced](/etc/hosts)\n```\n"
)
print(json.dumps({"last_assistant_message": msg, "cwd": sys.argv[1]}))
' "$T/session" | "$AO_TEST_SHELL" "$SCRIPTS/for-owner-guard" stop >"$T/out" 2>"$T/err"
  assert_eq "$?" 0
  assert_eq "$(cat "$T/out")" "" "clean reply must not emit approve or block"

  # Stop: outside inline link, file:// URI, symlink escape, and reference link -> block.
  "$py" -I -B -c '
import json, sys
msg = (
    "Check [out](" + sys.argv[2] + "), [uri](file://" + sys.argv[2] + "), "
    "[sym](escape-link.pdf), and [ref].\n\n[ref]: ../ext/out.pdf\n"
)
print(json.dumps({"last_assistant_message": msg, "cwd": sys.argv[1]}))
' "$T/session" "$T/ext/out.pdf" | "$AO_TEST_SHELL" "$SCRIPTS/for-owner-guard" stop >"$T/out" 2>"$T/err"
  assert_eq "$?" 0
  "$py" -I -B - "$T/out" <<'PY'
import json, sys
d = json.loads(open(sys.argv[1], encoding="utf-8").read())
assert d["decision"] == "block"
assert "ops/for-owner" in d["reason"]
assert "escape-link.pdf" in d["reason"]
assert "../ext/out.pdf" in d["reason"]
PY
  assert_eq "$?" 0 "stop block JSON shape"

  # Stop: stop_hook_active=true suppresses blocking.
  printf '{"stop_hook_active":true,"last_assistant_message":"[bad](%s)","cwd":"%s"}' \
    "$T/ext/out.pdf" "$T/session" \
    | "$AO_TEST_SHELL" "$SCRIPTS/for-owner-guard" stop >"$T/out" 2>"$T/err"
  assert_eq "$?" 0
  assert_eq "$(cat "$T/out")" "" "stop_hook_active must emit nothing"

  # Stop: transcript fallback reads only current assistant turn, ignores earlier turn.
  "$py" -I -B - "$T/session/tx.jsonl" "$T/ext/out.pdf" <<'PY'
import json, sys
rows = [
    {"type": "assistant", "message": {"content": [{"type": "text", "text": "[old](" + sys.argv[2] + ")"}]}},
    {"type": "user", "message": {"content": "next turn"}},
    {"type": "assistant", "message": {"content": [{"type": "text", "text": "See [bad](" + sys.argv[2] + ")"}]}},
]
with open(sys.argv[1], "w", encoding="utf-8") as f:
    for r in rows:
        f.write(json.dumps(r) + "\n")
PY
  printf '{"transcript_path":"%s","cwd":"%s"}' "$T/session/tx.jsonl" "$T/session" \
    | "$AO_TEST_SHELL" "$SCRIPTS/for-owner-guard" stop >"$T/out" 2>"$T/err"
  assert_eq "$?" 0
  assert_has "$T/out" '"decision": "block"'

  # Log contains only reason classes, never file paths or message text.
  assert_file "$T/state/for-owner-guard.log"
  assert_has "$T/state/for-owner-guard.log" "pretool deny n=1"
  assert_has "$T/state/for-owner-guard.log" "stop block n="
  assert_lacks "$T/state/for-owner-guard.log" "out.pdf"
}

test_for_owner_guard_unknown_and_malformed_payloads_fail_open() {
  mkdir -p "$T/session"
  profile_set x_session_root "$T/session"

  for payload in '' 'not json {' '[]' '"just a string"' '42' \
    '{"tool_name":"SendUserFile","tool_input":"bad"}' \
    '{"tool_name":"SendUserFile","tool_input":{"files":12345}}' \
    '{"unknown_event":true,"foo":"bar"}'; do
    printf '%s' "$payload" | "$AO_TEST_SHELL" "$SCRIPTS/for-owner-guard" pretool >"$T/out" 2>"$T/err"
    assert_eq "$?" 0 "fail-open exit 0 for malformed/unknown pretool payload"
    assert_eq "$(cat "$T/out")" "" "fail-open emits nothing"
  done

  # Unknown mode fails open with zero stdout.
  printf '{"tool_name":"SendUserFile"}' | "$AO_TEST_SHELL" "$SCRIPTS/for-owner-guard" bogus >"$T/out" 2>"$T/err"
  assert_eq "$?" 0
  assert_eq "$(cat "$T/out")" ""

  # Oversized payload (> 2 MiB) fails open with zero stdout.
  py=$(choose_python) || { _fail "system python3 unavailable"; return; }
  "$py" -I -B -c 'import sys; sys.stdout.buffer.write(b" " * (2 * 1024 * 1024 + 16))' \
    | "$AO_TEST_SHELL" "$SCRIPTS/for-owner-guard" pretool >"$T/out" 2>"$T/err"
  assert_eq "$?" 0
  assert_eq "$(cat "$T/out")" ""
}

test_for_owner_guard_nonregular_log_never_blocks() {
  py=$(choose_python) || { _fail "system python3 unavailable"; return; }
  mkdir -p "$T/session" "$T/ext"
  printf 'outside\n' >"$T/ext/out.pdf"
  profile_set x_session_root "$T/session"

  # FIFO at <state_dir>/for-owner-guard.log with NO reader must never block
  # stop or pretool hooks and must leave no runaway child processes.
  fifo="$T/state/for-owner-guard.log"
  mkfifo "$fifo"
  "$py" -I -B - "$AO_TEST_SHELL" "$SCRIPTS/for-owner-guard" "$T/session" "$T/ext/out.pdf" "$fifo" <<'PY'
import errno
import json
import os
import signal
import stat
import subprocess
import sys

shell, guard_script, session, outside, fifo = sys.argv[1:6]
cases = [
    ("stop", json.dumps({"last_assistant_message": "See [out](%s)" % outside, "cwd": session}),
     lambda d: d.get("decision") == "block"),
    ("pretool", json.dumps({"tool_name": "SendUserFile", "cwd": session, "tool_input": {"files": [outside]}}),
     lambda d: d.get("hookSpecificOutput", {}).get("permissionDecision") == "deny"),
]
for mode, payload, check in cases:
    proc = subprocess.Popen(
        [shell, guard_script, mode],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        out, err = proc.communicate(payload.encode("utf-8"), timeout=3)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        proc.communicate()
        raise AssertionError("for-owner-guard %s blocked on FIFO log" % mode)
    assert proc.returncode == 0, "%s exited %d (stderr=%r)" % (mode, proc.returncode, err)
    parsed = json.loads(out.decode("utf-8"))
    assert check(parsed), "%s unexpected output: %r" % (mode, parsed)
    # Confirm no leftover processes remain in the child's process group.
    try:
        os.killpg(proc.pid, 0)
        raise AssertionError("leftover process in guard %s process group" % mode)
    except ProcessLookupError:
        pass

assert stat.S_ISFIFO(os.lstat(fifo).st_mode), "FIFO log path was altered"

# Even if a FIFO is raced past lstat into os.open, O_NONBLOCK prevents blocking.
flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
try:
    fd = os.open(fifo, flags, 0o600)
except OSError as exc:
    assert exc.errno == errno.ENXIO, "unexpected errno opening readerless FIFO: %r" % (exc,)
else:
    os.close(fd)
    raise AssertionError("O_WRONLY|O_NONBLOCK unexpectedly opened readerless FIFO")
PY
  rc=$?
  assert_rc 0

  # Symlink and directory log targets are refused without following or failing hook output.
  rm -f "$fifo"
  ln -s "$T/ext/should-not-create.log" "$fifo"
  printf '{"last_assistant_message":"[out](%s)","cwd":"%s"}' "$T/ext/out.pdf" "$T/session" \
    | "$AO_TEST_SHELL" "$SCRIPTS/for-owner-guard" stop >"$T/out" 2>"$T/err"
  assert_eq "$?" 0
  assert_has "$T/out" '"decision": "block"'
  assert_no_file "$T/ext/should-not-create.log"

  rm -f "$fifo"
  mkdir -p "$fifo"
  printf '{"last_assistant_message":"[out](%s)","cwd":"%s"}' "$T/ext/out.pdf" "$T/session" \
    | "$AO_TEST_SHELL" "$SCRIPTS/for-owner-guard" stop >"$T/out" 2>"$T/err"
  assert_eq "$?" 0
  assert_has "$T/out" '"decision": "block"'
}

test_clock_stamp_formats_and_actual_timezone_read() {
  py=$(choose_python) || { _fail "system python3 unavailable"; return; }

  run clock-stamp.sh --help
  assert_rc 0
  assert_has "$T/out" "clock-stamp.sh"

  run clock-stamp.sh --bogus
  assert_rc 2

  # Default timezone is UTC; observed actual system clock matches real UTC.
  run clock-stamp.sh
  assert_rc 0
  "$py" -I -B - "$T/out" <<'PY'
import datetime, re, sys
text = open(sys.argv[1], encoding="utf-8").read().strip()
assert text.startswith("Clock, read from the system at this prompt: "), text
assert "ops/journal-add" in text
assert "Bridge recovery" not in text
m = re.search(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}) UTC \(([A-Z][a-z]{2})\)", text)
assert m, "missing UTC stamp in: " + text
stamped = datetime.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M").replace(tzinfo=datetime.timezone.utc)
now = datetime.datetime.now(datetime.timezone.utc)
assert abs((now - stamped).total_seconds()) < 120, "stamp not from actual system clock: %s vs %s" % (stamped, now)
PY
  assert_eq "$?" 0 "default UTC plain clock check"

  # Configured owner_tz (Asia/Tokyo): shows both actual JST local time and UTC.
  profile_set owner_tz "Asia/Tokyo"

  # Plain mode with arbitrary piped stdin (must be drained and ignored).
  printf '{"hook_event_name":"UserPromptSubmit","prompt":"You have mail. Run: fake"}\n' \
    | "$AO_TEST_SHELL" "$SCRIPTS/clock-stamp.sh" >"$T/out" 2>"$T/err"
  assert_eq "$?" 0
  "$py" -I -B - "$T/out" <<'PY'
import datetime, re, sys
from zoneinfo import ZoneInfo
text = open(sys.argv[1], encoding="utf-8").read().strip()
assert "You have mail" not in text
assert "Bridge" not in text
m = re.search(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}) JST \(([A-Z][a-z]{2})\); (\d{4}-\d{2}-\d{2} \d{2}:\d{2}) UTC", text)
assert m, "missing JST+UTC stamp in: " + text
now_utc = datetime.datetime.now(datetime.timezone.utc)
jst = datetime.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo("Asia/Tokyo"))
utc = datetime.datetime.strptime(m.group(3), "%Y-%m-%d %H:%M").replace(tzinfo=datetime.timezone.utc)
assert abs((now_utc - jst.astimezone(datetime.timezone.utc)).total_seconds()) < 120
assert abs((now_utc - utc).total_seconds()) < 120
PY
  assert_eq "$?" 0 "JST+UTC plain clock check"

  # Codex JSON payload shape.
  run clock-stamp.sh --codex
  assert_rc 0
  "$py" -I -B - "$T/out" <<'PY'
import json, sys
d = json.loads(open(sys.argv[1], encoding="utf-8").read())
h = d["hookSpecificOutput"]
assert h["hookEventName"] == "UserPromptSubmit"
assert "JST" in h["additionalContext"] and "UTC" in h["additionalContext"]
PY
  assert_eq "$?" 0 "codex JSON payload shape"

  # Antigravity JSON payload shape.
  run clock-stamp.sh --agy
  assert_rc 0
  "$py" -I -B - "$T/out" <<'PY'
import json, sys
d = json.loads(open(sys.argv[1], encoding="utf-8").read())
steps = d["injectSteps"]
assert isinstance(steps, list) and len(steps) == 1
msg = steps[0]["systemMessage"]["systemMessage"]
assert "JST" in msg and "UTC" in msg
PY
  assert_eq "$?" 0 "agy JSON payload shape"

  # Invalid owner_tz in profile fails open to UTC.
  profile_set owner_tz "Mars/Olympus"
  run clock-stamp.sh
  assert_rc 0
  assert_has "$T/out" "UTC ("

  # Missing AO_PROFILE fails open to UTC.
  AO_PROFILE="$T/no-such-profile" "$AO_TEST_SHELL" "$SCRIPTS/clock-stamp.sh" </dev/null >"$T/out" 2>"$T/err"
  assert_eq "$?" 0
  assert_has "$T/out" "UTC ("
}

test_journal_add_help_and_invalid_inputs_have_no_effect() {
  py=$(choose_python) || { _fail "system python3 unavailable"; return; }
  mkdir -p "$T/session"
  printf '# Journal\n\nExisting entry.\n' >"$T/session/JOURNAL.md"
  cp "$T/session/JOURNAL.md" "$T/expected-journal"

  # Unconfigured journal path (no x_journal_path, no --file): refuses with exit 2.
  run journal-add "No target configured"
  assert_rc 2
  assert_has "$T/err" "no journal path configured"

  profile_set x_session_root "$T/session"
  profile_set x_journal_path "$T/session/JOURNAL.md"

  # --help / -h must print help, exit 0, and NEVER append to JOURNAL.md.
  run journal-add --help
  assert_rc 0
  assert_has "$T/out" "journal-add"
  cmp -s "$T/expected-journal" "$T/session/JOURNAL.md" || _fail "--help mutated journal"

  run journal-add -h
  assert_rc 0
  cmp -s "$T/expected-journal" "$T/session/JOURNAL.md" || _fail "-h mutated journal"

  run journal-add --file "$T/session/JOURNAL.md" --help
  assert_rc 0
  cmp -s "$T/expected-journal" "$T/session/JOURNAL.md" || _fail "--file ... --help mutated journal"

  # Leading flags, bad headings, and invalid inputs must exit 2 with zero effect.
  for bad in "--unknown" "-x" "" "   " "Check at 14:30" "2026-12-05 note" "# Heading"; do
    run journal-add "$bad"
    assert_rc 2
    cmp -s "$T/expected-journal" "$T/session/JOURNAL.md" || _fail "invalid arg '$bad' mutated journal"
  done

  run journal-add -- --help
  assert_rc 2
  cmp -s "$T/expected-journal" "$T/session/JOURNAL.md" || _fail "-- --help mutated journal"

  run journal-add --help extra
  assert_rc 2
  run journal-add --file
  assert_rc 2
  nl='
'
  run journal-add "line1${nl}line2"
  assert_rc 2

  # Overlong heading (> 240 UTF-8 bytes) refused with no effect.
  long_h=$("$py" -I -B -c 'print("a" * 241)')
  run journal-add "$long_h"
  assert_rc 2
  assert_has "$T/err" "240"

  # Overlong body (> 65536 bytes) refused with no effect.
  "$py" -I -B -c 'import sys; sys.stdout.buffer.write(b"x" * 65537)' \
    | "$AO_TEST_SHELL" "$SCRIPTS/journal-add" "Oversized body" >"$T/out" 2>"$T/err"
  assert_eq "$?" 2
  assert_has "$T/err" "65536"

  # Invalid UTF-8 and NUL bytes in body refused with no effect.
  "$py" -I -B -c 'import sys; sys.stdout.buffer.write(b"bad \xff\xfe bytes\n")' \
    | "$AO_TEST_SHELL" "$SCRIPTS/journal-add" "Bad UTF-8 body" >"$T/out" 2>"$T/err"
  assert_eq "$?" 2
  assert_has "$T/err" "UTF-8"

  "$py" -I -B -c 'import sys; sys.stdout.buffer.write(b"has\x00nul\n")' \
    | "$AO_TEST_SHELL" "$SCRIPTS/journal-add" "NUL body" >"$T/out" 2>"$T/err"
  assert_eq "$?" 2
  assert_has "$T/err" "NUL"

  # Symlink, directory, FIFO, and missing target file refused with no effect.
  ln -s "$T/session/JOURNAL.md" "$T/session/journal-link.md"
  run journal-add --file "$T/session/journal-link.md" "Symlink target"
  assert_rc 2
  assert_has "$T/err" "symlink"

  ln -s "$T/session" "$T/session/symdir"
  run journal-add --file "$T/session/symdir/JOURNAL.md" "Symlink dir target"
  assert_rc 2
  assert_has "$T/err" "symlink"

  run journal-add --file "$T/session" "Dir target"
  assert_rc 2
  assert_has "$T/err" "not a regular file"

  mkfifo "$T/session/fifo.md"
  run journal-add --file "$T/session/fifo.md" "FIFO target"
  assert_rc 2
  assert_has "$T/err" "not a regular file"

  run journal-add --file "$T/session/missing.md" "Missing target"
  assert_rc 1
  assert_no_file "$T/session/missing.md"

  # Invalid owner_tz in profile refuses before writing.
  profile_set owner_tz "Invalid/Zone"
  run journal-add "Bad timezone"
  assert_rc 2
  assert_has "$T/err" "timezone"

  # Original journal file is completely untouched across every failure above.
  cmp -s "$T/expected-journal" "$T/session/JOURNAL.md" || _fail "journal was modified by refused calls"
}

test_journal_add_safe_append_and_configured_timezone() {
  py=$(choose_python) || { _fail "system python3 unavailable"; return; }
  mkdir -p "$T/session"
  printf '# Journal\n\nInitial line without trailing newline' >"$T/session/JOURNAL.md"

  # Relative x_journal_path without x_session_root is refused.
  profile_set x_journal_path "JOURNAL.md"
  run journal-add "Needs root"
  assert_rc 2
  assert_has "$T/err" "x_session_root"

  # Relative escape outside x_session_root is refused.
  profile_set x_session_root "$T/session"
  profile_set x_journal_path "../outside.md"
  run journal-add "Escape attempt"
  assert_rc 2
  assert_has "$T/err" "escapes session root"

  # Valid relative x_journal_path under x_session_root with default UTC.
  profile_set x_journal_path "JOURNAL.md"
  printf -- '- Quoted log time 14:30 in body (UTF-8: résumé).\n' \
    | "$AO_TEST_SHELL" "$SCRIPTS/journal-add" "First entry" >"$T/out" 2>"$T/err"
  assert_eq "$?" 0
  "$py" -I -B - "$T/out" "$T/session/JOURNAL.md" <<'PY'
import datetime, re, sys
out = open(sys.argv[1], encoding="utf-8").read().strip()
text = open(sys.argv[2], encoding="utf-8").read()
m = re.fullmatch(r"### (\d{4}-\d{2}-\d{2} \d{2}:\d{2}) UTC \u2014 First entry", out)
assert m, "unexpected heading line: " + out
stamped = datetime.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M").replace(tzinfo=datetime.timezone.utc)
now = datetime.datetime.now(datetime.timezone.utc)
assert abs((now - stamped).total_seconds()) < 120
assert text.startswith("# Journal\n\nInitial line without trailing newline\n\n" + out + "\n")
assert "- Quoted log time 14:30 in body (UTF-8: résumé).\n" in text
PY
  assert_eq "$?" 0 "UTC append check"

  # Configured owner_tz (Asia/Tokyo) stamps JST from actual system clock.
  profile_set owner_tz "Asia/Tokyo"
  printf -- '- Second body.\n' \
    | "$AO_TEST_SHELL" "$SCRIPTS/journal-add" "Second entry" >"$T/out" 2>"$T/err"
  assert_eq "$?" 0
  "$py" -I -B - "$T/out" <<'PY'
import datetime, re, sys
from zoneinfo import ZoneInfo
out = open(sys.argv[1], encoding="utf-8").read().strip()
m = re.fullmatch(r"### (\d{4}-\d{2}-\d{2} \d{2}:\d{2}) JST \u2014 Second entry", out)
assert m, "unexpected JST heading: " + out
stamped = datetime.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo("Asia/Tokyo"))
now = datetime.datetime.now(datetime.timezone.utc)
assert abs((now - stamped.astimezone(datetime.timezone.utc)).total_seconds()) < 120
PY
  assert_eq "$?" 0 "JST append check"

  # Concurrent appends preserve every entry intact.
  : >"$T/session/concurrent.md"
  for i in 1 2 3 4; do
    printf -- '- Body %s\n' "$i" \
      | "$AO_TEST_SHELL" "$SCRIPTS/journal-add" --file "$T/session/concurrent.md" "Concurrent $i" >"$T/cout.$i" 2>"$T/cerr.$i" &
  done
  wait
  for i in 1 2 3 4; do
    assert_has "$T/session/concurrent.md" "Concurrent $i"
    assert_has "$T/session/concurrent.md" "- Body $i"
  done
  assert_eq "$(grep -c '^### ' "$T/session/concurrent.md")" 4 "all four concurrent headings"
}

test_session_helper_entrypoints_executable_and_darwin_chooser_safe() {
  for name in for-owner for-owner-guard clock-stamp.sh journal-add; do
    f="$SCRIPTS/$name"
    [ -x "$f" ] || _fail "not executable: ops/$name"
    assert_has "$f" "ao_python"
    assert_lacks "$f" "sh_python"
    grep -v '^[[:space:]]*#' "$f" | grep -E '(^|[[:space:]=])/usr/bin/python3' >"$T/facade-pyrefs"
    assert_eq "$(wc -l <"$T/facade-pyrefs" | tr -d ' ')" 0 "ops/$name must delegate Python choice to ao_python"
  done

  # Shared ao_python in core.sh never references bare /usr/bin/python3 in Darwin.
  sed -n '/^ao_python()/,/^}/p' "$SCRIPTS/lib/core.sh" | grep -v '^[[:space:]]*#' \
    | grep -E '(^|[[:space:]=])/usr/bin/python3' >"$T/core-pyrefs"
  assert_eq "$(wc -l <"$T/core-pyrefs" | tr -d ' ')" 1 "ao_python has one non-comment bare /usr/bin/python3 line"
  assert_has "$T/core-pyrefs" '[ ! -x /usr/bin/python3 ] || AO_PYTHON=/usr/bin/python3'
  sed -n '/^ao_python()/,/^}/p' "$SCRIPTS/lib/core.sh" | sed -n '/Darwin)/,/Linux)/p' \
    | grep -v '^[[:space:]]*#' | grep -E '(^|[[:space:]=])/usr/bin/python3' >"$T/darwin-pyrefs"
  assert_eq "$(wc -l <"$T/darwin-pyrefs" | tr -d ' ')" 0 "Darwin branch in ao_python never references bare /usr/bin/python3"

  # Runtime check when ao_python finds no safe Python: preserve fail-closed vs fail-open.
  mkdir -p "$T/session" "$T/ext"
  printf 'hello\n' >"$T/ext/doc.txt"
  printf '# Journal\n' >"$T/session/JOURNAL.md"
  profile_set x_session_root "$T/session"
  profile_set x_journal_path "$T/session/JOURNAL.md"
  printf '#!/bin/sh\nprintf "Darwin\\n"\n' >"$T/bin/uname"
  printf '#!/bin/sh\nexit 1\n' >"$T/bin/xcode-select"
  chmod +x "$T/bin/uname" "$T/bin/xcode-select"

  run for-owner "$T/ext/doc.txt"
  assert_rc 1
  assert_has "$T/err" "python3 unavailable"

  run journal-add "No python"
  assert_rc 1
  assert_has "$T/err" "python3 unavailable"

  printf '{"tool_name":"SendUserFile","cwd":"%s","tool_input":{"files":["%s"]}}' "$T/session" "$T/ext/doc.txt" \
    | "$AO_TEST_SHELL" "$SCRIPTS/for-owner-guard" pretool >"$T/out" 2>"$T/err"
  assert_eq "$?" 0 "for-owner-guard fails open when python unavailable"
  assert_eq "$(cat "$T/out")" "" "for-owner-guard emits nothing when python unavailable"

  run clock-stamp.sh
  assert_rc 0
  assert_has "$T/out" "UTC ("
  run clock-stamp.sh --codex
  assert_rc 0
  assert_eq "$(cat "$T/out")" "" "clock-stamp --codex fails open silently without python"
  run clock-stamp.sh --agy
  assert_rc 0
  assert_eq "$(cat "$T/out")" "" "clock-stamp --agy fails open silently without python"
}

ao_test_main "$0"
