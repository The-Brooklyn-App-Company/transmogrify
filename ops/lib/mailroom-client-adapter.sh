# shellcheck shell=sh disable=SC2153,SC2034
# Transport-only shell adapters, sourced without effects. Role/profile and
# secret binding stay with vendor.sh; callers own routing, custody and retry.
# Codex exit 0 means queue acceptance only. Claude success requires its
# original structured SendMessage evidence, including the altered-send case.

client_codex_queue() {
  _vx_thread=$2 _vx_out=$4
  ao_codex_thread_addressable "$_vx_thread" || {
    echo "no addressable Codex thread" >"$_vx_out"; return 1
  }
  if ! [ "$R_TIMEOUT" -gt 0 ]; then
    echo "relay_codex_timeout must be positive" >"$_vx_out"
    return 1
  fi
  _vx_pointer=$(ao_prompt_text "$3") && [ -n "$_vx_pointer" ] &&
    [ "$(wc -c <"$3")" -le "$AO_ARG_MAX_BYTES" ] || {
    echo "invalid Codex pointer message" >"$_vx_out"
    return 1
  }
  ao_timeout "$R_TIMEOUT" "$R_CMD" queue --thread "$_vx_thread" --message "$_vx_pointer" --resume \
    >/dev/null 2>"$_vx_out.err"
  _vx_rc=$?
  if [ "$_vx_rc" -eq 0 ]; then
    # Preserve queue/resume diagnostics separately from the acceptance stage.
    tail -c 300 "$_vx_out.err" | tr '\n' ' ' >"$_vx_out"
    return 0
  fi
  printf 'queue acceptance unconfirmed (Codex exit %s)\n' "$_vx_rc" >"$_vx_out"
  tail -c 240 "$_vx_out.err" | tr '\n' ' ' >>"$_vx_out"
  return 1
}

client_claude_headless() {
  _vc_name=$1 _vc_msg=$3 _vc_out=$4
  case $_vc_name in *'"'* | *\\*)
    echo "session name contains a quote or backslash" >"$_vc_out"
    return 1 ;;
  esac
  if ! command -v jq >/dev/null 2>&1; then
    echo "jq is required to verify Claude deliveries; not delivering" >"$_vc_out"
    return 1
  fi
  _vc_prompt="Use the SendMessage tool exactly once, to \"$_vc_name\" (the session with that exact name in ListAgents), with this exact message text (do not add commentary, do not change it):

$(cat "$_vc_msg")

After sending, print SENT. If SendMessage fails, print FAILED and the error."
  set -- "$R_CMD" -p "$_vc_prompt" --output-format stream-json --verbose \
    --restricted --strict-mcp-config --settings "$_VC_SETTINGS"
  [ -z "$R_MODEL" ] || set -- "$@" --model "$R_MODEL"
  [ -z "$R_MAX_TURNS" ] || set -- "$@" --max-turns "$R_MAX_TURNS"
  _vc_tools=${R_TOOLS:-$_VC_RELAY_TOOLS}
  [ "$_vc_tools" = default ] || set -- "$@" --tools "$_vc_tools"
  [ -z "$R_DISALLOWED" ] || set -- "$@" --disallowedTools "$R_DISALLOWED"
  AO_RUN_DIR=$(ao_cfg_path relay_workdir "$AO_HOME")
  ao_timeout "$R_TIMEOUT" "$@" >"$_vc_out" 2>"$_vc_out.err"
  _vc_rc=$?
  AO_RUN_DIR=
  [ -z "${AO_KEEP_STREAM:-}" ] || cp "$_vc_out" "$AO_KEEP_STREAM" 2>/dev/null
  _vc_verdict=$(client_claude_receipt "$_vc_out" "$_vc_name" "$_vc_msg")
  case $_vc_verdict in
    ok) return 0 ;;
    altered)
      _vc_tail=$(cat "$_vc_out")
      printf 'warning: delivered, but the run changed the text or made other SendMessage calls (client exit %s)\n%s\n' "$_vc_rc" "$_vc_tail" >"$_vc_out"
      return 0 ;;
  esac
  echo "receipt: ${_vc_verdict:-unreadable event stream} (client exit $_vc_rc)" >>"$_vc_out"
  [ "$_vc_rc" -eq 0 ] || tail -n 5 "$_vc_out.err" >>"$_vc_out"
  return 1
}

# client_claude_receipt STREAM NAME MESSAGE_FILE  Print `ok` if the event
# stream proves exactly one successful SendMessage to NAME with the message
# text; `altered` if it proves a successful send to NAME but the text
# differs or other SendMessage calls were made too (delivered, with a
# warning: never re-sent); else the reason nothing was delivered. Lines
# that are not JSON are ignored; every tool_use block in every assistant
# event is counted. The tool result's text is JSON with "success": true in
# Claude Code 2.1.322 (see test/ops/fixtures/).
client_claude_receipt() {
  jq -nrR --arg to "$2" --rawfile msg "$3" '
    def norm: sub("^\\s+"; "") | sub("\\s+$"; "");
    def text: if type == "string" then .
      elif type == "array" then map(.text? // "") | join("")
      else tostring end;
    [inputs | fromjson? | objects] as $ev
    | [$ev[] | select(.type == "assistant") | .message.content[]?
        | select(.type? == "tool_use" and .name == "SendMessage")] as $sends
    | [$ev[] | select(.type == "user") | .message.content[]?
        | select(.type? == "tool_result")] as $results
    | def result($s): [$results[] | select(.tool_use_id == $s.id)] | first;
      def verdict($s): result($s) as $r
        | if $r == null then "no result for the SendMessage call"
          elif $r.is_error == true then "SendMessage returned an error"
          elif ($r.content | text | (fromjson? // {}) | .success?) != true then "SendMessage did not report success"
          else "sent" end;
    [$sends[] | select((.input.to // "") == $to)] as $mine
    | [$mine[] | select(verdict(.) == "sent")] as $landed
    | if ($sends | length) == 0 then "no SendMessage call"
      elif ($mine | length) == 0 then "SendMessage was addressed to \($sends[0].input.to // "nobody"), not \($to)"
      elif ($landed | length) == 0 then verdict($mine[0])
      elif ($sends | length) == 1 and ([$landed[0].input.message, $landed[0].input.content]
              | map(select(type == "string") | norm) | any(. == ($msg | norm))) then "ok"
      else "altered" end' <"$1" 2>/dev/null
}
