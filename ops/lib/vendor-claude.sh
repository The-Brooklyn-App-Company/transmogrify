# shellcheck shell=sh disable=SC2153,SC2034
# (SC2153: R_* globals come from ao_role_load in vendor.sh; SC2034:
# AO_RUN_DIR is read by ao_timeout in core.sh.)
# vendor-claude.sh - Claude Code behind the vendor interface (see vendor.sh).
#
# Every invocation is headless (`claude -p`) and --restricted (user,
# project and local settings ignored; code-running tools and WebFetch
# removed; file tools confined to the working directory), loads no tool
# servers (--strict-mcp-config without --mcp-config) and runs no hooks
# (disableAllHooks). Verified with Claude Code 2.1.322 on 2026-11-17.
#
# run:      no session persistence; built-in tools limited to <role>_tools,
#           which must be a subset of the read-only set Read,Grep,Glob
#           (anything else, `default` included, is refused).
# deliver:  a short run whose only job is one call of the built-in
#           SendMessage tool, addressed to the session's display name. The
#           message is the relay's fixed-shape pointer (never note text), the
#           run may use only <role>_tools (default ListAgents,SendMessage),
#           and success is never taken from the model's words: the JSON event
#           stream must show exactly one SendMessage call, addressed to this
#           name, and a successful, non-error result for that call. The
#           stream is checked even when the client exits non-zero or times
#           out, so a send that landed is never repeated. If the text differs,
#           or the run made other SendMessage calls as well, the delivery
#           still counts, with a warning.
#           Verifying needs jq; without it delivery fails closed. Delivered
#           is not read. AO_KEEP_STREAM=<file> keeps a copy of the event
#           stream, for diagnosis.
# activity: the registered session's transcript
#           ($CLAUDE_CONFIG_DIR/projects/<dir-slug>/<session>.jsonl). A
#           registered CLI session id (a UUID) must match exactly; other ids,
#           such as desktop-app ones, fall back to the newest transcript in
#           that project directory.
#
# The prompt is passed as the first argument after -p, before any option,
# because --tools and --disallowedTools take a variable number of values.

# shellcheck source=/dev/null
. "$AO_SCRIPTS/lib/mailroom-client-adapter.sh"

_VC_SETTINGS='{"disableAllHooks":true}'
_VC_RUN_TOOLS='Read,Grep,Glob'
_VC_RELAY_TOOLS='ListAgents,SendMessage'
_VC_UUID='[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'

vendor_claude_run() {
  _vc_dir=$1 _vc_out=$3 _vc_err=$4
  _vc_tools=${R_TOOLS:-$_VC_RUN_TOOLS}
  for _vc_t in $(printf '%s' "$_vc_tools" | tr ',' ' '); do
    case ",$_VC_RUN_TOOLS," in *",$_vc_t,"*) ;; *)
      echo "$R_PREFIX: tool '$_vc_t' is not read-only; runs may use only $_VC_RUN_TOOLS" >"$_vc_err"
      return "$AO_E_USAGE" ;;
    esac
  done
  set -- "$R_CMD" -p "$(ao_prompt_text "$2")" --no-session-persistence \
    --restricted --strict-mcp-config --settings "$_VC_SETTINGS"
  [ -z "$R_MODEL" ] || set -- "$@" --model "$R_MODEL"
  [ -z "$R_MAX_TURNS" ] || set -- "$@" --max-turns "$R_MAX_TURNS"
  set -- "$@" --tools "$_vc_tools"
  [ -z "$R_DISALLOWED" ] || set -- "$@" --disallowedTools "$R_DISALLOWED"
  AO_RUN_DIR=$_vc_dir
  ao_timeout "$R_TIMEOUT" "$@" >"$_vc_out" 2>"$_vc_err"
  _vc_rc=$?
  AO_RUN_DIR=
  return "$_vc_rc"
}

vendor_claude_deliver() {
  client_claude_headless "$@"
}

# Kept for callers that inspect the recorded stream directly.
_vendor_claude_receipt() {
  client_claude_receipt "$@"
}

vendor_claude_activity() {
  _vc_dir=${CLAUDE_CONFIG_DIR:-$HOME/.claude}/projects/$(printf '%s' "$1" | sed 's/[^A-Za-z0-9]/-/g')
  if [ -n "$2" ] && ao_is_name "$2" && [ -f "$_vc_dir/$2.jsonl" ]; then
    ao_mtime "$_vc_dir/$2.jsonl"
    return
  fi
  # A registered CLI session with no transcript is reported as such, never
  # masked by another session in the same project.
  if printf '%s\n' "$2" | grep -Eqx "$_VC_UUID"; then
    return 0
  fi
  # Transcript names are UUIDs, so parsing ls is safe here.
  # shellcheck disable=SC2012
  _vc_new=$(ls -t "$_vc_dir"/*.jsonl 2>/dev/null | head -n 1)
  [ -z "$_vc_new" ] || ao_mtime "$_vc_new"
}
