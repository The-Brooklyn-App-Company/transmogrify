#!/bin/sh
# recover-context.sh - the recovery digest, for a SessionStart hook on
# either client: one client-neutral renderer; each client registers it its
# own way (ops/templates/home/settings/README.md, docs/operations/client-capabilities.md).
#
# Usage: recover-context.sh [--cap BYTES] [--measure] [DIR]
#
# It reads the hook's JSON on stdin. A "source" other than startup, resume,
# compact or fork (for example clear) prints nothing. It uses the JSON's
# "cwd" (or DIR) to pick the home:
#   the Oracle home   the rule titles, an order to read the full rules,
#                     overlays, backlog and mandate first, the backlog's open
#                     rows, the latest journal headings, the inbox depth and
#                     the next checks
#   an operator home  (a registry row's home) the rule titles, an order to
#                     read the full rules and mandate first, then the
#                     bounded `## Current state` block of NOTES.md (goal,
#                     active side, heads, highest proven stage, holds,
#                     live jobs, next action, approvals), never a tail of
#                     the history, and the next checks
#   anywhere else     nothing
#
# Size cap: Claude Code replaces SessionStart hook output over about 10 KB
# with a 2 KB preview (observed in the desktop app, November 2026; the limit
# is not documented and may change), and Codex's hook guide asks for about
# 2,500 tokens at most (documented, not measured here). So this prints a
# digest, never whole files, and cuts it at BYTES (default 8000, about
# 2,000 tokens). The read-first order comes first, so a cut never loses it.
# BYTES may only lower the cap. If mandatory instructions do not fit, emit nothing.
# --measure emits byte counts as JSON instead of context, identically for all clients.
# No output means either the hook is not applicable (clear, unrelated cwd or no
# readable profile) or a configuration error (invalid profile or unresolvable
# cwd); --measure cannot distinguish those silent cases.
# Without a safe Python runtime, emit a complete read-first-only NOT READY
# fallback, or nothing if it cannot fit; --measure reports dependency-unavailable.
# Current-state previews are at most 4096 UTF-8 bytes; HANDOFF is measured, never injected.
#
# A hook is not proof that recovery happened: until it is verified on a
# client (docs/operations/testing.md), the read-first order is what the session follows.
#
# Environment: AO_PROFILE. Without a readable profile it prints nothing.
#
# Exit codes: 0 for normal runs and silent skips, 2 for a usage error, and 1 if
# temporary-file setup fails.
set -u
AO_SCRIPTS=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
. "$AO_SCRIPTS/lib/core.sh"

KIT_RULES=$AO_SCRIPTS/../kit/KIT.md

rc_cut() { cut -c "1-${1:-200}"; }

# rc_titles FILE PREFIX  Rule IDs and titles, `K-01 Title; K-02 ...`.
rc_titles() {
  [ -r "$1" ] || return 0
  sed -n "s/^\\*\\*\\($2-[0-9][0-9]*\\) \\([^*]*\\)\\*\\*.*/\\1 \\2/p" "$1" |
    sed 's/[.]$//' | tr '\n' ';' | sed 's/;$//; s/;/; /g' | rc_cut 2400
  echo
}

rc_oracle() {
  [ -z "$RC_PYTHON" ] || "$RC_PYTHON" -I "$AO_SCRIPTS/lib/recovery-context.py" state "" "$AO_HOME/HANDOFF.md" "$state_meta" >/dev/null
  echo "## Oracle recovery ($AO_T_DATE). The files win over any summary; if they disagree, say so."
  echo "FIRST, before any other action, read in full: $KIT_RULES, $AO_HOME/KIT.local.md, $AO_HOME/BACKLOG.md (open items) and $AO_HOME/MANDATE.md. This digest is deliberately short."
  echo "Kit rules: $(rc_titles "$KIT_RULES" K)"
  _p=$(rc_titles "$AO_HOME/KIT.local.md" P)
  [ -z "$_p" ] || echo "Personal rules: $_p"
  echo "## Backlog, open rows (first 200 characters each)"
  grep '^|' "$AO_HOME/BACKLOG.md" 2>/dev/null | sed '1,2d' | head -n 15 | rc_cut 200
  echo "## Journal, latest headings"
  grep -E '^#{2,3} ' "$AO_HOME/JOURNAL.md" 2>/dev/null | tail -n 12 | rc_cut 120
  _n=0
  for _f in "$AO_INBOX/$AO_ORACLE_KEY"/*.md; do [ -f "$_f" ] && _n=$((_n + 1)); done
  echo "## Inbox: $_n unread note(s) in $AO_INBOX/$AO_ORACLE_KEY"
  echo "Then: $AO_SCRIPTS/status.sh, $AO_SCRIPTS/mailroom.sh status, SCHEDULES.md, and each operator's product progress (K-35)."
}

rc_operator() { # KEY NAME HOME
  echo "## $2 recovery ($AO_T_DATE). The files win over any summary."
  echo "FIRST, before any other action, read in full: $KIT_RULES, $3/AGENTS.md and $3/MANDATE.md, then the complete Current state in $3/NOTES.md (bounded preview below).$( [ -f "$3/HANDOFF.md" ] && printf ' A HANDOFF.md is in the home: read it too.') Read the rest of NOTES.md only as far as a task needs. Re-read after every compaction or resume; this digest is deliberately short."
  echo "Kit rules: $(rc_titles "$KIT_RULES" K)"
  echo "## Current state ($3/NOTES.md)"
  [ -z "$RC_PYTHON" ] || "$RC_PYTHON" -I "$AO_SCRIPTS/lib/recovery-context.py" state "$3/NOTES.md" "$3/HANDOFF.md" "$state_meta"
  echo "Then: your inbox, your open pull requests and tasks, and the next step toward your mandate's finish line."
}

# Never invoke macOS's /usr/bin/python3 shim: without selected developer tools
# it can open an installer. xcode-select -p only reads the selected path.
rc_python() {
  RC_PYTHON=
  _uname=$(command -v uname 2>/dev/null) || _uname=
  if [ -z "$_uname" ]; then
    if [ -x /usr/bin/uname ]; then _uname=/usr/bin/uname
    elif [ -x /bin/uname ]; then _uname=/bin/uname
    else return 0; fi
  fi
  _os=$("$_uname" -s 2>/dev/null) || return 0
  case $_os in
    Darwin)
      _dev=$(xcode-select -p 2>/dev/null) || return 0
      case $_dev in /*) [ ! -x "$_dev/usr/bin/python3" ] || RC_PYTHON=$_dev/usr/bin/python3 ;; esac
      ;;
    Linux)
      [ ! -x /usr/bin/python3 ] || RC_PYTHON=/usr/bin/python3
      ;;
  esac
}

# No UTF-8 truncation without Python: emit the complete mandatory line or
# nothing. This is a read-first pointer, explicitly not a ready state preview.
rc_fallback() {
  _fallback=$(ao_tmp recovery-fallback) || return "$AO_E_FAIL"
  sed -n '1p; /^FIRST, before any other action,/p' "$digest" >"$_fallback"
  [ -s "$_fallback" ] || return 0
  _required=$(grep '^FIRST, before any other action,' "$_fallback" | wc -c | tr -d ' ')
  [ "$_required" -gt 0 ] || return 0
  printf '%s\n' 'NOT READY: safe recovery renderer unavailable; read the complete required files before acting. No current-state preview or HANDOFF size is available.' >>"$_fallback"
  _generated=$(wc -c <"$_fallback" | tr -d ' ')
  _bytes=0 _present=false
  if [ "$_generated" -le "$cap" ]; then _bytes=$_generated _present=true; fi
  if [ "$measure" -eq 1 ]; then
    printf '{"current_state_bytes":0,"current_state_preview_bytes":0,"generated_current_state_bytes":0,"current_state_status":"dependency-unavailable","current_state_truncated":false,"handoff_bytes":null,"generated_digest_bytes":%s,"digest_bytes":%s,"required_instruction_bytes":%s,"required_instructions_present":%s,"digest_cap_bytes":%s,"current_state_cap_bytes":4096}\n' "$_generated" "$_bytes" "$_required" "$_present" "$cap"
  elif [ "$_present" = true ]; then cat "$_fallback"; fi
}

main() {
  cap=8000 dir='' _src='' measure=0
  while [ $# -gt 0 ]; do
    case $1 in
      --measure) measure=1 ;;
      --cap)
        if [ $# -lt 2 ] || ! ao_is_uint "$2" || [ "$2" -gt 8000 ]; then ao_die "$AO_E_USAGE" "--cap needs a number up to 8000"; fi
        cap=$2
        shift ;;
      -h | --help) ao_usage; exit 0 ;;
      -*) ao_die "$AO_E_USAGE" "unknown option '$1'" ;;
      *) dir=$1 ;;
    esac
    shift
  done
  if [ -z "$dir" ] && [ ! -t 0 ]; then
    _in=$(head -c 65536)
    if command -v jq >/dev/null 2>&1; then
      dir=$(printf '%s' "$_in" | jq -r '.cwd // empty' 2>/dev/null)
      _src=$(printf '%s' "$_in" | jq -r '.source // empty' 2>/dev/null)
    else
      dir=$(printf '%s' "$_in" | tr -d '\n' | sed -n 's/.*"cwd"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')
      _src=$(printf '%s' "$_in" | tr -d '\n' | sed -n 's/.*"source"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')
    fi
  fi
  case ${_src:-} in '' | startup | resume | compact | fork) ;; *) exit 0 ;; esac
  [ -n "$dir" ] || dir=$PWD
  [ -r "$(ao_profile_path)" ] || exit 0
  (ao_load --no-state) >/dev/null 2>&1 || exit 0
  ao_load --no-state 2>/dev/null
  dir=$(CDPATH='' cd -- "$dir" 2>/dev/null && pwd -P) || exit 0
  rc_python
  state_meta=$(ao_tmp recovery-state) || exit "$AO_E_FAIL"
  digest=$(ao_tmp recovery-digest) || exit "$AO_E_FAIL"
  _home=$(CDPATH='' cd -- "$AO_HOME" && pwd -P)
  {
    _hit=
    if [ -r "$AO_REGISTRY" ]; then
      while IFS="$AO_TAB" read -r _k _nm _d _rest <&3; do
        case ${_k:-#} in '#'*) continue ;; esac
        [ "$_k" != "$AO_ORACLE_KEY" ] || continue
        _h=$(CDPATH='' cd -- "$(ao_expand_path "${_d:--}" /)" 2>/dev/null && pwd -P) || continue
        [ "$_h" != "$_home" ] || continue
        case $dir/ in "$_h"/*) rc_operator "$_k" "$_nm" "$_h"; _hit=1; break ;; esac
      done 3<"$AO_REGISTRY"
    fi
    if [ -z "$_hit" ]; then
      case $dir/ in "$_home"/*) rc_oracle ;; esac
    fi
  } >"$digest" 2>/dev/null
  [ -s "$digest" ] || exit 0
  rendered=$(ao_tmp recovery-rendered) || exit "$AO_E_FAIL"
  if [ -n "$RC_PYTHON" ] && "$RC_PYTHON" -I "$AO_SCRIPTS/lib/recovery-context.py" render "$cap" "$measure" "$state_meta" <"$digest" >"$rendered" 2>/dev/null; then
    cat "$rendered"
  else
    rc_fallback || exit "$AO_E_FAIL"
  fi
  exit 0
}

main "$@"
