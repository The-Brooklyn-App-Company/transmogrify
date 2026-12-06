#!/bin/sh
# shellcheck disable=SC2034
# (SC2034: rc and friends are read by the harness in lib.sh.)
# t_recover.sh - the compaction recovery digest stays under its size cap.
. "$(dirname -- "$0")/lib.sh"

CAP=8000

safe_python() {
  _os=$(uname -s 2>/dev/null) || { [ -x /usr/bin/uname ] && _os=$(/usr/bin/uname -s 2>/dev/null); } || { [ -x /bin/uname ] && _os=$(/bin/uname -s 2>/dev/null); } || return 1
  case $_os in
    Darwin)
      _dev=$(xcode-select -p 2>/dev/null) || return 1
      case $_dev in /*) [ -x "$_dev/usr/bin/python3" ] && printf '%s\n' "$_dev/usr/bin/python3" && return 0 ;; esac
      return 1
      ;;
    Linux)
      [ -x /usr/bin/python3 ] && printf '%s\n' /usr/bin/python3 && return 0
      return 1
      ;;
  esac
  return 1
}

# big_home  An Oracle home and an operator home with far more than the cap.
big_home() {
  {
    printf '# Backlog\n\n| Item | Owner | Next action | Due | Status |\n| --- | --- | --- | --- | --- |\n'
    i=0
    while [ "$i" -lt 400 ]; do
      printf '| **item %s** with a long description that goes on and on to fill the row | oracle | do the next thing carefully and report it | 2026-12-01 | open |\n' "$i"
      i=$((i + 1))
    done
  } >"$T/home/BACKLOG.md"
  {
    printf '# Journal\n'
    i=0
    while [ "$i" -lt 400 ]; do
      printf '\n## 2026-11-%02d entry %s with a heading long enough to matter\n\n- a decision, a grant and a delivery, written out in full detail\n' "$((i % 28 + 1))" "$i"
      i=$((i + 1))
    done
  } >"$T/home/JOURNAL.md"
  printf '# Local rules\n\n**P-01 Prefer quiet mornings.** Text.\n' >"$T/home/KIT.local.md"
  {
    printf '# Notes: Alpha Op\n\n## Current state\n\n- Goal: ship the widget\n- Next action: open the pull request\n\n'
    i=0
    while [ "$i" -lt 400 ]; do
      printf '## 2026-11-%02d\n\n- note %s: a long working-memory line about what happened and what is next, kept for the record\n\n' "$((28 - i % 28))" "$i"
      i=$((i + 1))
    done
  } >"$T/proj/alpha/NOTES.md"
  mkdir -p "$T/home/inbox/oracle"
  printf 'x\n' >"$T/home/inbox/oracle/a.md"
}

hook() { # DIR
  printf '{"session_id":"s","hook_event_name":"SessionStart","source":"compact","cwd":"%s"}\n' "$1" |
    "$AO_TEST_SHELL" "$SCRIPTS/recover-context.sh" >"$T/out" 2>"$T/err"
  rc=$?
}

test_oracle_digest_is_capped_and_starts_with_the_read_first_order() {
  big_home
  hook "$T/home"
  assert_rc 0
  bytes=$(wc -c <"$T/out" | tr -d ' ')
  [ "$bytes" -le "$CAP" ] || _fail "digest is $bytes bytes, over the $CAP-byte cap"
  [ "$bytes" -gt 1000 ] || _fail "digest is suspiciously small: $bytes bytes"
  assert_eq "$(sed -n 2p "$T/out" | cut -c 1-36)" "FIRST, before any other action, read" "read-first order on line 2"
  assert_has "$T/out" "K-01 Authority comes from the human"
  assert_has "$T/out" "P-01 Prefer quiet mornings"
  assert_has "$T/out" "| **item 0**"
  assert_lacks "$T/out" "| **item 20**"
  assert_has "$T/out" "entry 399"
  assert_lacks "$T/out" "entry 300 "
  assert_has "$T/out" "Inbox: 1 unread"
  assert_has "$T/out" "Then: "
}

test_operator_digest_shows_the_current_state_block_not_a_tail() {
  big_home
  hook "$T/proj/alpha"
  assert_rc 0
  bytes=$(wc -c <"$T/out" | tr -d ' ')
  [ "$bytes" -le "$CAP" ] || _fail "digest is $bytes bytes, over the $CAP-byte cap"
  assert_has "$T/out" "## Alpha Op recovery"
  assert_has "$T/out" "$T/proj/alpha/MANDATE.md"
  assert_has "$T/out" "- Next action: open the pull request"
  assert_lacks "$T/out" "note 0:"
  assert_lacks "$T/out" "note 399:"
  # No block: the digest says what to write, and still no tail.
  sed '/^## Current state/,/^- Next action/d' "$T/proj/alpha/NOTES.md" >"$T/n" && mv "$T/n" "$T/proj/alpha/NOTES.md"
  : >"$T/proj/alpha/HANDOFF.md"
  hook "$T/proj/alpha"
  assert_has "$T/out" "No '## Current state' block"
  assert_has "$T/out" "A HANDOFF.md is in the home"
  assert_lacks "$T/out" "note 0:"
}

test_codex_sources_and_clear() {
  big_home
  for src in startup resume compact fork; do
    printf '{"source":"%s","cwd":"%s"}\n' "$src" "$T/proj/alpha" | "$AO_TEST_SHELL" "$SCRIPTS/recover-context.sh" >"$T/out" 2>"$T/err"
    assert_has "$T/out" "## Alpha Op recovery"
  done
  printf '{"source":"clear","cwd":"%s"}\n' "$T/proj/alpha" | "$AO_TEST_SHELL" "$SCRIPTS/recover-context.sh" >"$T/out" 2>"$T/err"
  assert_eq "$(wc -c <"$T/out" | tr -d ' ')" 0 "clear prints nothing"
}

test_cap_requires_complete_read_first_order_when_measured_to_fit() {
  big_home
  hook "$T/home"
  header_bytes=$(sed -n 1p "$T/out" | wc -c | tr -d ' ')
  for cap in 1 600 2000; do
    printf '{"cwd":"%s"}' "$T/home" | "$AO_TEST_SHELL" "$SCRIPTS/recover-context.sh" --measure --cap "$cap" >"$T/measure" 2>"$T/err"
    printf '{"cwd":"%s"}' "$T/home" | "$AO_TEST_SHELL" "$SCRIPTS/recover-context.sh" --cap "$cap" >"$T/out" 2>"$T/err"
    bytes=$(wc -c <"$T/out" | tr -d ' ')
    [ "$bytes" -le "$cap" ] || _fail "digest is $bytes bytes, over the $cap-byte cap"
    assert_eq "$bytes" "$(jq -r .digest_bytes "$T/measure")"
    required_bytes=$(jq -r .required_instruction_bytes "$T/measure")
    if [ "$((header_bytes + required_bytes))" -le "$cap" ]; then
      jq -e .required_instructions_present "$T/measure" >/dev/null || _fail "fitting references reported missing"
      [ "$bytes" -gt 0 ] || _fail "fitting cap emitted nothing"
      assert_has "$T/out" "FIRST, before any other action"
      assert_has "$T/out" "$T/home/MANDATE.md"
      assert_has "$T/out" "$T/home/KIT.local.md"
    else
      assert_eq "$bytes" 0 "non-fitting cap emits nothing"
    fi
    case $cap in
      1) assert_eq "$bytes" 0 ;;
      2000) [ "$bytes" -gt 0 ] || _fail "explicit fitting cap emitted nothing" ;;
    esac
  done
  printf '{"cwd":"%s"}' "$T/home" | "$AO_TEST_SHELL" "$SCRIPTS/recover-context.sh" --cap 99999 >"$T/out" 2>"$T/err"
  rc=$?
  assert_rc 2
}

test_silent_elsewhere_and_without_a_profile() {
  big_home
  hook "$T/user"
  assert_rc 0
  assert_eq "$(wc -c <"$T/out" | tr -d ' ')" 0 "outside any home"
  AO_PROFILE=$T/missing
  export AO_PROFILE
  hook "$T/home"
  assert_rc 0
  assert_eq "$(wc -c <"$T/out" | tr -d ' ')" 0 "no profile"
}


measure() {
  printf '{"source":"compact","cwd":"%s"}\n' "$1" |
    "$AO_TEST_SHELL" "$SCRIPTS/recover-context.sh" --measure >"$T/measure" 2>"$T/err"
  rc=$?
}

test_measure_matches_emitted_bytes_and_only_stats_the_handoff() {
  big_home
  printf 'epoch: 1\n## On hold\n- unknown effect: do not retry\n' >"$T/proj/alpha/HANDOFF.md"
  hook "$T/proj/alpha"
  measure "$T/proj/alpha"
  assert_rc 0
  jq -e --argjson bytes "$(wc -c <"$T/out")" --argjson handoff "$(wc -c <"$T/proj/alpha/HANDOFF.md")" '
    .digest_bytes == $bytes and .handoff_bytes == $handoff and .required_instruction_bytes > 0
    and .required_instructions_present and .current_state_status == "valid"
    and .current_state_bytes <= 4096 and .digest_cap_bytes == 8000' "$T/measure" >/dev/null || _fail "measurement differs from actual bytes"
  assert_lacks "$T/out" 'unknown effect: do not retry'
  assert_has "$T/out" 'A HANDOFF.md is in the home: read it too.'
}

test_current_preview_budget_uses_utf8_bytes_and_keeps_required_references() {
  py=$(safe_python) || { printf '    skip: no safe python runtime\n'; return 0; }
  big_home
  "$py" -I -c 'import sys; open(sys.argv[1], "w").write("## Current state\n" + ("- status: " + "🌲" * 240 + "\n") * 40 + "## History\nsecret old history\n")' "$T/proj/alpha/NOTES.md"
  hook "$T/proj/alpha"
  measure "$T/proj/alpha"
  assert_rc 0
  jq -e '.generated_current_state_bytes > 4096 and .current_state_truncated
    and .current_state_preview_bytes <= 4096 and .current_state_bytes <= 4096
    and .digest_bytes <= 8000 and .required_instructions_present' "$T/measure" >/dev/null || _fail "UTF-8 budgets not enforced"
  "$py" -I -c 'import sys; open(sys.argv[1], "rb").read().decode("utf-8", "strict")' "$T/out" || _fail "split UTF-8 codepoint"
  assert_has "$T/out" "$T/proj/alpha/AGENTS.md"
  assert_has "$T/out" "$T/proj/alpha/MANDATE.md"
  assert_has "$T/out" 'read the complete block in NOTES.md before acting'
  assert_lacks "$T/out" 'secret old history'
}

test_marked_current_state_is_validated_without_history_fallback() {
  big_home
  printf '# Notes\n<!-- CURRENT-STATE:BEGIN -->\n- Goal: marked fixture\n<!-- CURRENT-STATE:END -->\n## History\nold private detail\n' >"$T/proj/alpha/NOTES.md"
  hook "$T/proj/alpha"
  measure "$T/proj/alpha"
  assert_has "$T/out" '- Goal: marked fixture'
  assert_lacks "$T/out" 'old private detail'
  assert_eq "$(jq -r .current_state_status "$T/measure")" valid
  printf '<!-- CURRENT-STATE:BEGIN -->\n- Goal: invalid marker fixture\n## History\nold private detail\n' >"$T/proj/alpha/NOTES.md"
  hook "$T/proj/alpha"
  measure "$T/proj/alpha"
  assert_has "$T/out" 'Invalid current-state block'
  assert_lacks "$T/out" 'invalid marker fixture'
  assert_lacks "$T/out" 'old private detail'
  assert_eq "$(jq -r .current_state_status "$T/measure")" invalid
}

test_too_small_cap_never_emits_partial_required_instructions() {
  big_home
  printf '{"cwd":"%s"}' "$T/home" | "$AO_TEST_SHELL" "$SCRIPTS/recover-context.sh" --cap 1 >"$T/out" 2>"$T/err"
  assert_eq "$(wc -c <"$T/out" | tr -d ' ')" 0
  printf '{"cwd":"%s"}' "$T/home" | "$AO_TEST_SHELL" "$SCRIPTS/recover-context.sh" --measure --cap 1 >"$T/measure" 2>"$T/err"
  jq -e '.digest_bytes == 0 and (.required_instructions_present | not)
    and .required_instruction_bytes > .digest_cap_bytes and .current_state_bytes == 0' "$T/measure" >/dev/null || _fail "partial mandatory instruction reported present"
}

test_legacy_heading_suffix_and_prose_marker_mentions() {
  big_home
  for suffix in '(2026-12-01)' '— today'; do
    printf '## Current state %s\n- Goal: retained suffix\n## History\nswitched to CURRENT-STATE: markers\nold detail\n' "$suffix" >"$T/proj/alpha/NOTES.md"
    hook "$T/proj/alpha"
    measure "$T/proj/alpha"
    assert_eq "$(jq -r .current_state_status "$T/measure")" valid
    assert_has "$T/out" '- Goal: retained suffix'
    assert_lacks "$T/out" 'old detail'
  done
}

test_duplicate_headings_and_marker_comments_fail_closed() {
  big_home
  for content in '## Current state (today)
first block
## Current state — other
second block' '<!-- CURRENT-STATE:BEGIN -->
first block
<!-- CURRENT-STATE:END -->
<!-- CURRENT-STATE:END -->' '<!-- CURRENT-STATE:BEGIN broken -->
first block
<!-- CURRENT-STATE:END -->'; do
    printf '%s\n## History\nold detail\n' "$content" >"$T/proj/alpha/NOTES.md"
    hook "$T/proj/alpha"
    measure "$T/proj/alpha"
    assert_eq "$(jq -r .current_state_status "$T/measure")" invalid
    assert_has "$T/out" 'Invalid current-state block'
    assert_lacks "$T/out" 'first block'
    assert_lacks "$T/out" 'second block'
    assert_lacks "$T/out" 'old detail'
  done
}

test_render_metadata_errors_preserve_complete_required_line() {
  py=$(safe_python) || { printf '    skip: no safe python runtime\n'; return 0; }
  printf '## Recovery\nFIRST, before any other action, read in full: rules, AGENTS.md and MANDATE.md.\n## Current state (%s/proj/alpha/NOTES.md)\n- Goal: ship the widget\n' "$T" >"$T/digest"
  for content in missing '' '{' '[]' 'null' '{"current_state_bytes":10,"current_state_status":"valid"}' '{"current_state_bytes":"wrong","handoff_bytes":[],"current_state_truncated":1,"current_state_status":false,"generated_current_state_bytes":-1}'; do
    rm -f "$T/meta"
    [ "$content" = missing ] || printf '%s' "$content" >"$T/meta"
    "$py" -I "$SCRIPTS/lib/recovery-context.py" render 8000 0 "$T/meta" <"$T/digest" >"$T/out" 2>"$T/err"
    rc=$?
    assert_rc 0
    assert_eq "$(cat "$T/out")" "$(cat "$T/digest")"
    assert_eq "$(wc -c <"$T/err" | tr -d ' ')" 0
    "$py" -I "$SCRIPTS/lib/recovery-context.py" render 8000 1 "$T/meta" <"$T/digest" >"$T/measure"
    jq -e '.required_instructions_present and .current_state_status == "metadata-unavailable"
      and .current_state_bytes == null and .current_state_preview_bytes == null
      and .generated_current_state_bytes == null and .current_state_truncated == null
      and .handoff_bytes == null' "$T/measure" >/dev/null || _fail "unavailable metadata must not claim zero or not-applicable"
  done
  "$py" -I "$SCRIPTS/lib/recovery-context.py" state "$T/missing" "$T/missing" "$T/no-directory/meta" >"$T/out" 2>"$T/err"
  rc=$?
  assert_rc 0
  assert_has "$T/out" "No '## Current state' block"
  # Stat failure (ENOTDIR) reports handoff_bytes as null, distinct from absent (0).
  printf '## Current state\n- Goal: ship the widget\n' >"$T/notes"
  printf 'not a directory\n' >"$T/not-a-dir"
  "$py" -I "$SCRIPTS/lib/recovery-context.py" state "$T/notes" "$T/not-a-dir/HANDOFF.md" "$T/stat-err.meta" >"$T/out" 2>"$T/err"
  rc=$?
  assert_rc 0
  assert_has "$T/out" '- Goal: ship the widget'
  jq -e '.current_state_status == "valid" and .handoff_bytes == null and .current_state_bytes > 0' "$T/stat-err.meta" >/dev/null || _fail "state stat failure claimed zero"
  "$py" -I "$SCRIPTS/lib/recovery-context.py" render 8000 1 "$T/stat-err.meta" <"$T/digest" >"$T/measure"
  jq -e '.required_instructions_present and .current_state_status == "valid"
    and .handoff_bytes == null and .current_state_bytes > 0' "$T/measure" >/dev/null || _fail "render did not preserve null handoff_bytes on stat failure"
  "$py" -I "$SCRIPTS/lib/recovery-context.py" state "$T/notes" "$T/missing-handoff" "$T/absent.meta" >"$T/out" 2>"$T/err"
  rc=$?
  assert_rc 0
  jq -e '.current_state_status == "valid" and .handoff_bytes == 0' "$T/absent.meta" >/dev/null || _fail "absent handoff should report 0"
}

test_no_developer_runtime_never_invokes_python_shim_and_keeps_read_first() {
  big_home
  # Static check on the shared chooser: only Linux uses bare /usr/bin/python3.
  # shellcheck disable=SC2016
  assert_has "$SCRIPTS/recover-context.sh" 'rc_python() { ao_python; RC_PYTHON=$AO_PYTHON; }'
  sed -n '/^ao_python()/,/^}/p' "$SCRIPTS/lib/core.sh" | grep -v '^[[:space:]]*#' | grep -E '(^|[[:space:]=])/usr/bin/python3' >"$T/pyrefs"
  assert_eq "$(wc -l <"$T/pyrefs" | tr -d ' ')" 1 "only one non-comment bare /usr/bin/python3 line"
  assert_has "$T/pyrefs" '[ ! -x /usr/bin/python3 ] || AO_PYTHON=/usr/bin/python3'
  sed -n '/^ao_python()/,/^}/p' "$SCRIPTS/lib/core.sh" | sed -n '/Darwin)/,/Linux)/p' | grep -v '^[[:space:]]*#' | grep -E '(^|[[:space:]=])/usr/bin/python3' >"$T/darwin-pyrefs"
  assert_eq "$(wc -l <"$T/darwin-pyrefs" | tr -d ' ')" 0 "Darwin branch never references bare /usr/bin/python3"
  printf '#!/bin/sh\nprintf "Darwin\\n"\n' >"$T/bin/uname"
  printf '#!/bin/sh\nexit 1\n' >"$T/bin/xcode-select"
  chmod +x "$T/bin/uname" "$T/bin/xcode-select"
  for dir in "$T/home" "$T/proj/alpha"; do
    hook "$dir"
    assert_rc 0
    assert_has "$T/out" 'NOT READY:'
    assert_has "$T/out" "$dir/MANDATE.md"
    assert_has "$T/out" 'FIRST, before any other action'
    assert_lacks "$T/out" 'ship the widget'
    measure "$dir"
    jq -e '.current_state_status == "dependency-unavailable" and .required_instructions_present
      and .handoff_bytes == null and .current_state_bytes == 0 and .digest_bytes <= 8000' "$T/measure" >/dev/null || _fail "fallback metadata wrong"
    printf '{"cwd":"%s"}' "$dir" | "$AO_TEST_SHELL" "$SCRIPTS/recover-context.sh" --cap 1 >"$T/out"
    assert_eq "$(wc -c <"$T/out" | tr -d ' ')" 0
  done
  # uname failure must fail closed rather than falling through to /usr/bin/python3.
  printf '#!/bin/sh\nexit 1\n' >"$T/bin/uname"
  hook "$T/proj/alpha"
  assert_rc 0
  assert_has "$T/out" 'NOT READY:'
  measure "$T/proj/alpha"
  jq -e '.current_state_status == "dependency-unavailable" and .handoff_bytes == null' "$T/measure" >/dev/null || _fail "uname failure did not fail closed"
}

test_measure_is_silent_when_hook_not_applicable() {
  big_home
  printf '{"source":"clear","cwd":"%s"}' "$T/home" | "$AO_TEST_SHELL" "$SCRIPTS/recover-context.sh" --measure >"$T/measure"
  assert_eq "$(wc -c <"$T/measure" | tr -d ' ')" 0 "clear not applicable"
  measure "$T/user"
  assert_eq "$(wc -c <"$T/measure" | tr -d ' ')" 0 "unrelated cwd not applicable"
  AO_PROFILE=$T/missing
  export AO_PROFILE
  measure "$T/home"
  assert_eq "$(wc -c <"$T/measure" | tr -d ' ')" 0 "no profile not applicable"
}

test_state_line_count_and_line_length_cuts_report_original_size() {
  py=$(safe_python) || { printf '    skip: no safe python runtime\n'; return 0; }
  big_home
  for mode in lines length; do
    "$py" -I -c 'import sys; body = "- short state\n" * 40 + "HOLD_LATE: owner decision pending\n" if sys.argv[2] == "lines" else "x" * 241 + "\n"; open(sys.argv[1], "w").write("<!-- CURRENT-STATE:BEGIN -->\n" + body + "<!-- CURRENT-STATE:END -->\n"); print(len(body.encode()))' "$T/proj/alpha/NOTES.md" "$mode" >"$T/expected-size"
    hook "$T/proj/alpha"
    measure "$T/proj/alpha"
    jq -e --argjson expected "$(cat "$T/expected-size")" '.current_state_status == "valid"
      and .current_state_truncated and .generated_current_state_bytes == $expected
      and (.current_state_preview_bytes | type == "number") and .current_state_preview_bytes <= 4096 and .required_instructions_present == true' "$T/measure" >/dev/null || _fail "line/length cuts must report truthful truncation and original size"
    assert_has "$T/out" 'Current state preview cut; read the complete block in NOTES.md before acting.'
    [ "$mode" != lines ] || assert_lacks "$T/out" 'HOLD_LATE'
  done
}

test_state_preview_boundaries_utf8_and_normalised_byte_accounting() {
  py=$(safe_python) || { printf '    skip: no safe python runtime\n'; return 0; }
  big_home
  for mode in boundary legacy utf8 malformed; do
    "$py" -I - "$T/proj/alpha/NOTES.md" "$mode" >"$T/expected-size" <<'PYFIXTURE'
import sys
path, mode = sys.argv[1:]
if mode == 'boundary':
    body = '- short state\n' * 40
elif mode == 'legacy':
    body = '- short state\n' * 40 + 'HOLD_LATE: owner decision pending\n'
elif mode == 'utf8':
    body = ('🌲' * 2401 + '\n') * 5
else:
    data = b'<!-- CURRENT-STATE:BEGIN -->\r\n- bad:\xff\r\n<!-- CURRENT-STATE:END -->'
    open(path, 'wb').write(data)
    print(len('- bad:�\n'.encode()))
    raise SystemExit
text = '## Current state (today)\n' + body + '## History\nHISTORY_SECRET\n' if mode == 'legacy' else '<!-- CURRENT-STATE:BEGIN -->\n' + body + '<!-- CURRENT-STATE:END -->\n'
open(path, 'w', encoding='utf-8').write(text)
print(len(body.encode()))
PYFIXTURE
    hook "$T/proj/alpha"
    measure "$T/proj/alpha"
    "$py" -I -c 'import sys; open(sys.argv[1], "rb").read().decode("utf-8", "strict")' "$T/out" || _fail "invalid UTF-8 output"
    jq -e --argjson expected "$(cat "$T/expected-size")" '.current_state_status == "valid"
      and .generated_current_state_bytes == $expected
      and (.current_state_preview_bytes | type == "number")
      and .current_state_preview_bytes <= 4096 and .required_instructions_present == true' "$T/measure" >/dev/null || _fail "normalised metadata must match fixture"
    case "$mode" in
      legacy | utf8)
        jq -e '.current_state_truncated == true' "$T/measure" >/dev/null || _fail "missing truncation marker"
        assert_has "$T/out" 'Current state preview cut; read the complete block in NOTES.md before acting.' ;;
      boundary | malformed)
        jq -e '.current_state_truncated == false' "$T/measure" >/dev/null || _fail "unexpected truncation" ;;
    esac
    assert_lacks "$T/out" 'HISTORY_SECRET'
  done
}

ao_test_main "$0"
