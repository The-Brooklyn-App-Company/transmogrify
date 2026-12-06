#!/bin/sh
# clock-stamp.sh - print the observed actual system clock in configured local
# time and UTC for prompt-start hooks.
#
# Usage: clock-stamp.sh [--plain | --codex | --agy]
#
# Output shapes (generic text only; no recovery calls or caller identity claims):
#   (no flag) / --plain  plain text stdout (Claude UserPromptSubmit)
#   --codex              Codex UserPromptSubmit JSON (hookSpecificOutput.additionalContext)
#   --agy                Antigravity PreInvocation JSON (injectSteps[].systemMessage)
#
# Reads owner_tz from AO_PROFILE via ops/lib/core.sh (default: UTC). Never
# reads, parses, or logs stdin payloads. Never invents or overrides timestamps.
#
# Fail-open for valid modes: exits 0 even if the profile or clock cannot be read
# so a hook never blocks a prompt. Unknown CLI options exit 2.
set -u
AO_SCRIPTS=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)

sh_usage() {
  sed -n '2,/^[^#]/{/^#/!d;s/^# \{0,1\}//;p;}' "$0"
}

main() {
  _mode='--plain'
  if [ $# -eq 1 ]; then
    case $1 in
      -h | --help)
        sh_usage
        exit 0 ;;
      --plain | --codex | --agy)
        _mode=$1 ;;
      *)
        printf 'clock-stamp.sh: unknown option: %s (see --help)\n' "$1" >&2
        exit 2 ;;
    esac
  elif [ $# -gt 1 ]; then
    printf 'usage: clock-stamp.sh [--plain | --codex | --agy]\n' >&2
    exit 2
  fi

  # Drain any piped hook payload without reading, storing, or inspecting it.
  if [ ! -t 0 ]; then
    cat >/dev/null 2>&1 || true
  fi

  AO_SH_TZ=''
  _py=''
  _cfg=$(
    (
      . "$AO_SCRIPTS/lib/core.sh"
      ao_python
      printf 'py=%s\n' "$AO_PYTHON"
      _pf=$(ao_profile_path)
      [ -r "$_pf" ] || exit 0
      ao_profile_parse "$_pf" 2>/dev/null || exit 0
      printf 'tz=%s\n' "$(ao_cfg owner_tz '')"
    ) </dev/null 2>/dev/null
  ) || true
  if [ -n "$_cfg" ]; then
    _py=$(printf '%s\n' "$_cfg" | sed -n '1s/^py=//p')
    AO_SH_TZ=$(printf '%s\n' "$_cfg" | sed -n '2s/^tz=//p')
  fi
  export AO_SH_TZ

  if [ -n "$_py" ]; then
    "$_py" -I -B "$AO_SCRIPTS/lib/session-helpers.py" clock "$_mode" </dev/null 2>/dev/null || true
    exit 0
  fi

  # Plain-mode fallback when Python is unavailable: observed system UTC only.
  if [ "$_mode" = --plain ]; then
    _utc=$(TZ=UTC date '+%Y-%m-%d %H:%M UTC (%a)' 2>/dev/null) || exit 0
    [ -n "$_utc" ] || exit 0
    printf 'Clock, read from the system at this prompt: %s. Any time you write must come from this stamp or a fresh date read, never an estimate. Journal entries go through ops/journal-add, which stamps its own time.\n' "$_utc"
  fi
  exit 0
}

main "$@"
