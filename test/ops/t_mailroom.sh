#!/bin/sh
# shellcheck disable=SC2016,SC2034,SC2129
# (SC2016: single-quoted code is passed to other shells on purpose;
#  SC2034: rc and friends are read by the harness in lib.sh;
#  SC2129: receipt fixtures append deliberately separated event shapes.)
# t_mailroom.sh - the mailroom: rings, the supervisor, bridges, watchers.
. "$(dirname -- "$0")/lib.sh"

MR=
mr_setup() {
  profile_set relay_bridge on
  MR=$T/home/inbox/.mailroom
  printf 'gamma\tGamma Op\t%s\tthread-gamma\tcodex\n' "$T/proj/beta" >>"$T/home/operators/REGISTRY.tsv"
}
# bridge_rows: register both bridges.
bridge_rows() {
  printf 'mailroom-claude\tMailroom\t%s\tsid-bridge\tclaude\n' "$T/user" >>"$T/home/operators/REGISTRY.tsv"
  printf 'mailroom-codex\tMailroom\t%s\t11111111-2222-4333-8444-555555555555\tcodex\n' "$T/user" >>"$T/home/operators/REGISTRY.tsv"
}
later() { AO_NOW=$(($(date +%s) + $1)); export AO_NOW; }
ring_count() { count_files "$MR/$1"; }
rings() { find "$MR/$1" -maxdepth 1 -name '*.md' -type f | sed 's|.*/||' | sort; }
# age_file FILE SECONDS  Set FILE's mtime SECONDS in the past.
age_file() {
  _t=$(($(date +%s) - $2))
  touch -t "$(date -r "$_t" +%Y%m%d%H%M.%S 2>/dev/null || date -d "@$_t" +%Y%m%d%H%M.%S)" "$1"
}
# live_pid: a process that lives for the test (killed by the harness exit).
live_pid() { sleep 300 >/dev/null 2>&1 & LIVE=$!; }
stop_live() { kill "$LIVE" 2>/dev/null; wait "$LIVE" 2>/dev/null; }
# notes_named PATTERN  Count Oracle inbox notes whose name contains PATTERN.
notes_named() {
  _c=0
  for _f in "$T/home/inbox/oracle"/*"$1"*; do [ -f "$_f" ] && _c=$((_c + 1)); done
  echo "$_c"
}

test_relay_rings_the_claude_bridge_instead_of_a_headless_run() {
  mr_setup
  note alpha 001-a.md "secret body"
  run relay.sh
  assert_rc 0
  assert_count "$T/home/inbox/alpha" 0
  assert_count "$T/home/inbox/sent" 1
  assert_no_file "$T/home/inbox/alpha/.relay-pending"
  r=$(rings claude)
  case $r in sid-alpha--alpha-*.md) ;; *) _fail "unexpected ring name: $r" ;; esac
  assert_has "$MR/claude/$r" "Relay (automated inbox, not from the human):"
  assert_has "$MR/claude/$r" "relay-id: alpha-"
  assert_lacks "$MR/claude/$r" "secret body"
  assert_no_file "$FAKE_LOG"
  assert_has "$T/state/relay.log" "via=mailroom-claude"
  assert_has "$T/state/mailroom.tsv" "${TAB}ring${TAB}claude${TAB}$r"
}

test_codex_rings_carry_steer_or_queue_from_the_note_name() {
  mr_setup
  note gamma 001-plain.md "x"
  run relay.sh
  assert_rc 0
  note gamma 002-URGENT-fix.md "y"
  later 2
  run relay.sh
  assert_rc 0
  assert_eq "$(rings codex | grep -c -- '--queue.md$')" 1 "queue rings"
  assert_eq "$(rings codex | grep -c -- '--steer.md$')" 1 "steer rings"
  assert_eq "$(rings codex | grep -c '^thread-gamma--gamma-')" 2 "target thread leads the name"
  assert_no_file "$FAKE_LOG"
}

test_rows_without_a_session_and_bridge_rows_are_not_rung() {
  mr_setup
  bridge_rows
  printf 'delta\tDelta Op\t%s\tpending\tclaude\n' "$T/proj/beta" >>"$T/home/operators/REGISTRY.tsv"
  note delta a.md "x"
  note mailroom-claude b.md "y"
  FAKE_MODE=sent run relay.sh
  assert_rc 0
  assert_eq "$(ring_count claude)" 0 "rings"
  assert_has "$FAKE_LOG" 'to "Delta Op"'
  assert_count "$T/home/inbox/mailroom-claude" 1
}

test_relay_bridge_off_delivers_directly() {
  note alpha a.md "x"
  FAKE_MODE=sent run relay.sh
  assert_rc 0
  assert_has "$FAKE_LOG" 'to "Alpha Op"'
  assert_no_file "$T/home/inbox/.mailroom"
}

test_supervisor_leaves_young_rings_and_falls_back_for_old_claude_rings() {
  mr_setup
  note alpha a.md "x"
  run relay.sh
  r=$(rings claude)
  later 60
  run mailroom.sh supervise
  assert_rc 0
  assert_no_file "$FAKE_LOG"
  later 200
  FAKE_MODE=sent run mailroom.sh supervise
  assert_rc 0
  assert_has "$FAKE_LOG" 'to "Alpha Op"'
  assert_has "$FAKE_LOG" 'relay-id: alpha-'
  assert_eq "$(ring_count claude)" 1 "only delivered/ left"
  assert_has "$MR/claude/delivered/log.tsv" "$r${TAB}t3-headless${TAB}send${TAB}ok"
  assert_has "$T/state/mailroom.tsv" "fallback-ok"
}

test_failed_fallbacks_are_spaced_capped_and_alarm_once() {
  mr_setup
  note alpha a.md "x"
  run relay.sh
  later 200
  FAKE_MODE=failed run mailroom.sh supervise
  assert_rc 1
  assert_eq "$(grep -c '^== claude' "$FAKE_LOG")" 1 "first attempt"
  later 260
  FAKE_MODE=failed run mailroom.sh supervise
  assert_eq "$(grep -c '^== claude' "$FAKE_LOG")" 1 "spaced: no second attempt yet"
  later 700
  FAKE_MODE=failed run mailroom.sh supervise
  assert_eq "$(grep -c '^== claude' "$FAKE_LOG")" 2 "second attempt"
  assert_eq "$(notes_named mailroom-ring-waiting)" 1 "one alarm"
  later 1100
  FAKE_MODE=failed run mailroom.sh supervise
  assert_eq "$(notes_named mailroom-ring-waiting)" 1 "still one alarm"
}

test_old_codex_rings_are_queued_to_the_target_unless_held() {
  mr_setup
  note gamma a.md "x"
  note gamma b-urgent.md "y"
  run relay.sh
  later 2
  note gamma c.md "z"
  run relay.sh
  unset AO_NOW
  for r in $(rings codex); do age_file "$MR/codex/$r" 200; done
  held=$(rings codex | head -n 1)
  mkdir -p "$MR/codex/.watcher/holding"
  live_pid
  printf '2026-11-19T00:00:00Z %s\n' "$LIVE" >"$MR/codex/.watcher/heartbeat"
  date +%s >"$MR/codex/.watcher/holding/$held"
  run mailroom.sh supervise
  assert_rc 0
  stop_live
  assert_eq "$(grep -c '^== codex' "$FAKE_LOG")" 1 "one direct queue: the other ring is held"
  assert_has "$FAKE_LOG" 'arg: thread-gamma'
  assert_has "$FAKE_LOG" '(mailroom fallback, queued)'
  assert_has "$FAKE_LOG" 'arg: --resume'
  assert_eq "$(rings codex)" "$held" "the held ring waits"
  assert_has "$MR/codex/delivered/log.tsv" "t3-cli-queue${TAB}queue${TAB}accepted"
}

test_a_down_bridge_gets_one_rearm_per_app_process_then_one_alarm() {
  mr_setup
  bridge_rows
  mkdir -p "$MR/codex/.watcher"
  : >"$MR/codex/.watcher/log"
  later 0
  FAKE_MODE=sent run mailroom.sh supervise
  assert_rc 0
  assert_has "$FAKE_LOG" 'arg: 11111111-2222-4333-8444-555555555555'
  assert_has "$FAKE_LOG" 'Re-arm doorbell watcher'
  assert_has "$FAKE_LOG" 'to "Mailroom"'
  assert_has "$FAKE_LOG" 'arg: codex://threads/11111111-2222-4333-8444-555555555555'
  _n=$(grep -c '^== ' "$FAKE_LOG")
  later 60
  run mailroom.sh supervise
  assert_eq "$(grep -c '^== ' "$FAKE_LOG")" "$_n" "no second re-arm for the same app process"
  assert_eq "$(notes_named mailroom-bridge-down)" 0 "no alarm inside the grace"
  later 200
  run mailroom.sh supervise
  assert_eq "$(notes_named mailroom-bridge-down)" 2 "one alarm per side"
  later 900
  run mailroom.sh supervise
  assert_eq "$(notes_named mailroom-bridge-down)" 2 "still one alarm per side"
  assert_eq "$(grep -c '^== ' "$FAKE_LOG")" "$_n" "still no second re-arm"
  # The Codex app restarted: a new process gets one re-arm.
  echo 4343 >"$T/apps/com.openai.codex"
  later 960
  run mailroom.sh supervise
  assert_eq "$(grep -c 'Re-arm doorbell watcher' "$FAKE_LOG")" 2 "re-armed for the new app process"
  assert_has "$T/state/mailroom.tsv" "${TAB}bridge-down${TAB}codex"
}

test_an_app_that_is_not_running_is_opened_not_messaged() {
  mr_setup
  bridge_rows
  echo none >"$T/apps/com.anthropic.claudefordesktop"
  later 0
  run mailroom.sh supervise
  assert_has "$FAKE_LOG" 'arg: com.anthropic.claudefordesktop'
  assert_lacks "$FAKE_LOG" 'to "Mailroom"'
  assert_lacks "$FAKE_LOG" 'Re-arm doorbell watcher'
  later 600
  run mailroom.sh supervise
  assert_eq "$(grep -c '^== open' "$FAKE_LOG")" 1 "opened at most once an hour"
  assert_has "$T/state/mailroom.tsv" "${TAB}relaunch${TAB}claude"
}

test_an_undeployed_codex_watcher_is_left_alone() {
  mr_setup
  printf 'mailroom-codex\tMailroom\t%s\t11111111-2222-4333-8444-555555555555\tcodex\n' "$T/user" >>"$T/home/operators/REGISTRY.tsv"
  run mailroom.sh supervise
  assert_rc 0
  assert_no_file "$FAKE_LOG"
}

test_an_armed_bridge_is_left_alone_and_never_probed() {
  mr_setup
  bridge_rows
  live_pid
  mkdir -p "$MR/claude/.watcher" "$MR/codex/.watcher" "$T/state/mailroom-probe"
  printf '%s\n' "$LIVE" >"$MR/claude/.watcher/pid"
  printf '2026-11-19T00:00:00Z %s\n' "$LIVE" >"$MR/codex/.watcher/heartbeat"
  run mailroom.sh supervise
  stop_live
  assert_rc 0
  assert_no_file "$FAKE_LOG"
  assert_eq "$(rings claude | grep -c probe)" 0 "no hourly probe"
  assert_no_file "$T/state/mailroom-probe"
}

test_file_moves_rings_and_rejects_bad_names() {
  mr_setup
  mkdir -p "$MR/claude"
  printf 'x\n' >"$MR/claude/sid-a--a-1.md"
  printf 'y\n' >"$MR/claude/sid-b--b-1.md"
  run mailroom.sh file claude sid-a--a-1.md "$MR/claude/sid-b--b-1.md" --mode sent
  assert_rc 0
  assert_eq "$(ring_count claude)" 1 "only delivered/ left"
  assert_eq "$(grep -c "${TAB}t2-bridge${TAB}sent${TAB}ok${TAB}" "$MR/claude/delivered/log.tsv")" 2 "logged"
  run mailroom.sh file claude sid-a--a-1.md --tier t9
  assert_rc 2
  run mailroom.sh file claude sid-a--a-1.md
  assert_rc 1
  run mailroom.sh file claude 'bad name.md'
  assert_rc 2
  run mailroom.sh file other x.md
  assert_rc 2
}

test_metrics_count_rings_deliveries_and_latency() {
  mr_setup
  note alpha a.md "x"
  later 0
  run relay.sh
  r=$(rings claude)
  touch -t "$(date -r "$AO_NOW" +%Y%m%d%H%M.%S 2>/dev/null || date -d "@$AO_NOW" +%Y%m%d%H%M.%S)" "$MR/claude/$r"
  AO_NOW=$((AO_NOW + 30))
  run mailroom.sh file claude "$r"
  assert_has "$MR/claude/delivered/log.tsv" "$r${TAB}t2-bridge${TAB}send${TAB}ok${TAB}30000${TAB}-"
  run mailroom.sh metrics 24
  assert_rc 0
  assert_has "$T/out" "Claude: rings 1; delivered 1: t2-bridge 100% (1; p50 30.0s, p90 30.0s), t3-headless 0; first tier t2-bridge: ok -"
  assert_has "$T/out" "Waiting now: Claude 0, Codex 0."
  run mailroom.sh metrics 0
  assert_rc 2
}

test_status_reports_each_side() {
  mr_setup
  bridge_rows
  run mailroom.sh status
  assert_rc 0
  assert_has "$T/out" "claude: watcher DOWN; first tier t2-bridge (ok -); waiting 0"
  assert_has "$T/out" "codex: watcher DOWN; first tier t1-native (ok -); waiting 0"
}

test_doorbells_ring_the_mailroom() {
  mr_setup
  run doorbell-claude.sh ring "Alpha Op" sid-alpha
  assert_rc 0
  assert_has "$T/out" "mailroom sid-alpha--.doorbell-"
  assert_has "$MR/claude/$(rings claude)" "doorbell-id: doorbell-"
  assert_no_file "$FAKE_LOG"
  profile_set doorbell_codex queue
  run doorbell-codex.sh ring "Gamma Op" thread-gamma
  assert_rc 0
  case $(rings codex) in thread-gamma--.doorbell-*--queue.md) ;; *) _fail "no Codex doorbell ring" ;; esac
  assert_no_file "$FAKE_LOG"
}

test_wait_blocks_until_a_ring_and_records_its_pid() {
  if ! [ -x /usr/bin/python3 ] || ! /usr/bin/python3 -c 'import select; select.kqueue' 2>/dev/null; then
    echo "    (skipped: no kqueue)"
    return 0
  fi
  mr_setup
  mkdir -p "$MR/claude"
  "$AO_TEST_SHELL" "$SCRIPTS/mailroom.sh" wait claude </dev/null >"$T/out" 2>"$T/err" &
  w=$!
  _n=0
  while [ ! -f "$MR/claude/.watcher/pid" ] && [ "$_n" -lt 50 ]; do sleep 0.1; _n=$((_n + 1)); done
  assert_eq "$(cat "$MR/claude/.watcher/pid")" "$w" "pid recorded (sh execs python)"
  kill -0 "$w" 2>/dev/null || _fail "wait returned with no ring"
  printf 'hello\n' >"$MR/claude/.t" && mv "$MR/claude/.t" "$MR/claude/sid-a--a-1.md"
  _n=0
  while kill -0 "$w" 2>/dev/null && [ "$_n" -lt 50 ]; do sleep 0.1; _n=$((_n + 1)); done
  kill -0 "$w" 2>/dev/null && { kill "$w"; _fail "wait did not return"; }
  wait "$w"
  assert_eq "$?" 0 "exit code"
  assert_has "$T/out" "=== sid-a--a-1.md"
  assert_has "$T/out" "hello"
  assert_file "$MR/claude/.watcher/handing/sid-a--a-1.md"
  run mailroom.sh file claude sid-a--a-1.md --mode sent
  assert_rc 0
  assert_has "$MR/claude/delivered/log.tsv" "sid-a--a-1.md${TAB}t2-bridge${TAB}sent${TAB}ok"
  # A probe ring is filed by the watcher itself and wakes nobody.
  "$AO_TEST_SHELL" "$SCRIPTS/mailroom.sh" wait claude </dev/null >"$T/out2" 2>&1 &
  w=$!
  wait_for '[ "$(cat "$MR/claude/.watcher/pid" 2>/dev/null)" = "$w" ]' 100
  # A second watcher is refused while this one holds the lock.
  run mailroom.sh wait claude
  assert_rc 3
  assert_has "$T/out" "armed: another watcher is running"
  printf 'p\n' >"$MR/claude/.t" && mv "$MR/claude/.t" "$MR/claude/echo--probe-1.md"
  wait_for 'grep -q "echo--probe-1.md" "$MR/claude/delivered/log.tsv"'
  kill -0 "$w" 2>/dev/null || _fail "a probe woke the bridge"
  kill "$w" 2>/dev/null
  wait "$w" 2>/dev/null
  assert_has "$MR/claude/delivered/log.tsv" "echo--probe-1.md${TAB}none${TAB}echo${TAB}ok"
}

# ---------------------------------------------------------------- Codex watcher

# watcher [VAR=VALUE...]  Start the watcher against the fake app server.
watcher() {
  env FAKE_APP_LOG="$T/app.log" FAKE_APP_BUSY_DIR="$T/busy" AO_MR_HEARTBEAT_MS=200 AO_MR_RECHECK_MS=150 "$@" \
    node "$SCRIPTS/mailroom-codex-watcher.cjs" --dir "$MR/codex" --server "$TESTS_DIR/fakes/fake-app-tools.cjs" \
    --self-thread 11111111-2222-4333-8444-555555555555 </dev/null >"$T/wout" 2>"$T/werr" &
  WPID=$!
  _n=0
  while ! grep -q armed "$T/wout" 2>/dev/null && kill -0 "$WPID" 2>/dev/null && [ "$_n" -lt 50 ]; do sleep 0.1; _n=$((_n + 1)); done
  if ! kill -0 "$WPID" 2>/dev/null; then
    cat "$T/werr" >&2
    cat "$MR/codex/.watcher/log" >&2
  fi
}
reg_codex() { printf '%s\t%s Op\t%s\t%s\tcodex\n' "$1" "$1" "$T/proj/beta" "$2" >>"$T/home/operators/REGISTRY.tsv"; }
put_ring() { printf '%s\n' "$2" >"$MR/codex/.t" && mv "$MR/codex/.t" "$MR/codex/$1"; }
wait_for() { _n=0; while ! eval "$1" 2>/dev/null && [ "$_n" -lt "${2:-50}" ]; do sleep 0.1; _n=$((_n + 1)); done; eval "$1" 2>/dev/null; }
has_node() { command -v node >/dev/null 2>&1 || { echo "    (skipped: node not installed)"; return 1; }; }
# rollout THREAD  A target's rollout file, as the Codex app writes it.
rollout() {
  mkdir -p "$T/codex/sessions/2026/11/19"
  ROLLOUT=$T/codex/sessions/2026/11/19/rollout-2026-11-19T00-00-00-$1.jsonl
  printf '{"type":"session_meta","payload":{"id":"%s"}}\n' "$1" >>"$ROLLOUT"
}
turn_complete() { printf '{"type":"event_msg","payload":{"type":"task_complete"}}\n' >>"$ROLLOUT"; }
# receipt_input FILE RING BODY [fallback|historical] emits the target's
# actual native delegation input, or CLI user.text input, and its terminal turn.
receipt_input() {
  _rt="Doorbell [$2]: $3"
  _turn="turn-$2"
  case ${4:-} in
    fallback) _rt="Doorbell [$2] (mailroom fallback, queued): $3" ;;
    historical) _rt="Doorbell [$2] (mailroom fallback): $3" ;;
  esac
  if [ "${4:-}" = fallback ]; then
    jq -cn --arg t "$_rt" --arg turn "$_turn" '
      {type:"response_item",payload:{type:"message",role:"user",content:[{type:"input_text",text:$t}],internal_chat_message_metadata_passthrough:{turn_id:$turn,content_item_kinds:["user.text"]}}},
      {type:"event_msg",payload:{type:"task_complete",turn_id:$turn,last_agent_message:""}}' >>"$1"
  else
    jq -cn --arg t "$_rt" --arg turn "$_turn" '
      {type:"response_item",payload:{type:"function_call_output",name:"send_message_to_thread",output:("<codex_delegation><input>"+$t+"</input></codex_delegation>"),internal_chat_message_metadata_passthrough:{turn_id:$turn}}},
      {type:"event_msg",payload:{type:"task_complete",turn_id:$turn,last_agent_message:""}}' >>"$1"
  fi
}
receipt_create_input() {
  _rt="Doorbell [$2]: $3"
  _turn="turn-$2"
  jq -cn --arg t "$_rt" --arg turn "$_turn" '
    {type:"response_item",payload:{type:"function_call_output",name:"create_thread",output:("<codex_delegation><input>"+$t+"</input></codex_delegation>"),internal_chat_message_metadata_passthrough:{turn_id:$turn}}},
    {type:"event_msg",payload:{type:"turn_aborted",turn_id:$turn}}' >>"$1"
}

test_codex_watcher_delivers_a_burst_once_in_order_and_holds_queue_rings() {
  has_node || return 0
  mr_setup
  reg_codex a thread-a
  reg_codex s thread-s
  reg_codex q thread-q
  mkdir -p "$MR/codex" "$T/busy"
  ra=thread-a--a-20261119T000000-000000--queue.md
  rq=thread-q--q-20261119T000001-000001--queue.md
  put_ring "$ra" "waiting at start"
  # A startup backlog has the catch-up tier even when Node starts slowly.
  age_file "$MR/codex/$ra" 5
  : >"$T/busy/thread-q"
  rollout thread-s
  RS=$ROLLOUT
  rollout thread-q
  RQ=$ROLLOUT
  watcher
  for i in 1 2 3 4 5; do put_ring "thread-s--s-20261119T00000$i-00000$i--steer.md" "burst $i"; done
  put_ring "$rq" "for a busy thread"
  put_ring echo--probe-1--queue.md "probe"
  # Urgent native steer never waits for the queued slot or input receipts.
  wait_for '[ "$(grep -c "${TAB}steer${TAB}ok" "$MR/codex/delivered/log.tsv" 2>/dev/null)" = 5 ]'
  wait_for '[ -f "$MR/codex/.watcher/holding/$rq" ]'
  assert_file "$MR/codex/$rq"
  # Idle now, but no turn-complete event yet: nothing polls, so it waits.
  rm "$T/busy/thread-q"
  sleep 0.6
  assert_file "$MR/codex/$rq"
  reads=$(grep -c '"read_thread"' "$T/app.log")
  printf '{"type":"event_msg","payload":{"type":"token_count"}}\n' >>"$RQ"
  sleep 0.4
  assert_eq "$(grep -c '"read_thread"' "$T/app.log")" "$reads" "unrelated appends trigger no read"
  ROLLOUT=$RQ turn_complete
  wait_for 'grep -q "$rq" "$MR/codex/delivered/log.tsv"'
  assert_file "$MR/codex/.watcher/heartbeat"
  kill "$WPID"
  wait "$WPID"
  assert_eq "$?" 0 "stopped by TERM"
  assert_has "$MR/codex/delivered/log.tsv" "$ra${TAB}t2-bridge${TAB}queue${TAB}ok"
  assert_has "$MR/codex/delivered/log.tsv" "$rq${TAB}t1-native${TAB}queue${TAB}ok"
  assert_has "$MR/codex/delivered/log.tsv" "echo--probe-1--queue.md${TAB}none${TAB}echo${TAB}ok"
  assert_has "$MR/codex/.watcher/fingerprint" "tools="
  assert_eq "$(grep -c send_message_to_thread "$T/app.log")" 7 "one send per ring, none for the probe"
  assert_eq "$(grep send_message_to_thread "$T/app.log" | grep -o 'burst [0-9]' | tr -d '\n')" "burst 1burst 2burst 3burst 4burst 5" "in order"
  assert_has "$T/app.log" '"prompt":"Doorbell [thread-s--s-20261119T000001-000001--steer.md]: burst 1"'
  assert_has "$T/app.log" '"hostId":"local"'
  assert_no_file "$MR/codex/.watcher/pid"
}

test_codex_watcher_releases_a_queue_ring_at_the_cap_and_marks_unknown_state() {
  has_node || return 0
  mr_setup
  reg_codex q thread-q
  reg_codex u thread-u
  reg_codex nrow thread-n
  mkdir -p "$MR/codex" "$T/busy"
  : >"$T/busy/thread-q"
  rollout thread-q
  rq=thread-q--q-20261119T000001-000001--queue.md
  ru=thread-u--u-20261119T000001-000001--queue.md
  watcher AO_MR_HOLD_CAP_MS=500
  put_ring "$rq" "never idle"
  wait_for 'grep -q queue-cap "$MR/codex/.watcher/log"'
  assert_file "$MR/codex/$rq"
  assert_no_file "$MR/codex/.watcher/holding/$rq"
  kill "$WPID"
  wait "$WPID"
  assert_eq "$(cat "$MR/codex/.watcher/released/$rq")" queue-cap "release step"
  # An unreadable thread state counts as busy: held, never sent at once.
  rollout thread-u
  watcher FAKE_APP_MODE=nostatus AO_MR_HOLD_CAP_MS=500
  put_ring "$ru" "unknown"
  wait_for 'grep -q "released $ru to tier 3: queue-cap" "$MR/codex/.watcher/log"'
  kill "$WPID"
  wait "$WPID"
  assert_file "$MR/codex/$ru"
  assert_eq "$(grep -c send_message_to_thread "$T/app.log")" 0 "never sent to an unreadable thread"
  # No rollout to tail: released to tier 3 at once, with the step.
  : >"$T/busy/thread-n"
  watcher
  n=thread-n--nrow-20261119T000000-abcdef--queue.md
  put_ring "$n" "no rollout"
  wait_for '[ -f "$MR/codex/.watcher/released/$n" ]'
  kill "$WPID"
  wait "$WPID"
  assert_eq "$(cat "$MR/codex/.watcher/released/$n")" no-rollout "release step"
  age_file "$MR/codex/$n" 200
  run mailroom.sh supervise
  assert_has "$MR/codex/delivered/log.tsv" "$n${TAB}t3-cli-queue${TAB}queue${TAB}accepted${TAB}"
  assert_has "$MR/codex/delivered/log.tsv" "${TAB}no-rollout"
}

test_codex_watcher_refuses_bad_preflight_a_second_copy_and_a_closed_pipe() {
  has_node || return 0
  mr_setup
  reg_codex s thread-s
  mkdir -p "$MR/codex"
  watcher FAKE_APP_MODE=nolist
  wait "$WPID"
  assert_eq "$?" 2 "preflight"
  assert_has "$T/werr" "send_message_to_thread missing"
  rs=thread-s--s-20261119T000001-000001--steer.md
  watcher FAKE_APP_MODE=die-on-send
  put_ring "$rs" "x"
  wait "$WPID"
  assert_eq "$?" 1 "pipe closed"
  assert_has "$MR/codex/.watcher/log" "connection lost"
  # The send may have landed: never left for a fallback to send again.
  assert_no_file "$MR/codex/$rs"
  if [ -f "$MR/codex/.watcher/sending/$rs" ]; then
    run mailroom.sh supervise
    assert_has "$T/state/mailroom.tsv" "${TAB}unknown${TAB}codex${TAB}$rs"
  fi
  # Either way it is fenced and marked for reconciliation against the target's rollout.
  assert_no_file "$MR/codex/.watcher/fence/thread-s.json"
  assert_file "$MR/codex/.watcher/unknown/$rs"
  assert_has "$MR/codex/delivered/log.tsv" "$rs${TAB}t1-native"
  assert_has "$MR/codex/delivered/log.tsv" "${TAB}unknown"
}

test_codex_watcher_never_resends_after_a_timeout() {
  has_node || return 0
  mr_setup
  reg_codex s thread-s
  reg_codex s2 thread-s2
  mkdir -p "$MR/codex"
  r1=thread-s--s-20261119T000001-000001--steer.md
  r2=thread-s--s-20261119T000002-000002--steer.md
  r3=thread-s2--s2-20261119T000003-000003--steer.md
  watcher FAKE_APP_MODE=hang-on-send AO_MR_CALL_TIMEOUT_MS=300
  put_ring "$r1" "x"
  wait_for 'grep -q "${TAB}steer${TAB}unknown" "$MR/codex/delivered/log.tsv" 2>/dev/null'
  sleep 0.5
  assert_eq "$(grep -c send_message_to_thread "$T/app.log")" 1 "sent once"
  kill "$WPID"
  wait "$WPID"
  assert_file "$MR/codex/.watcher/unknown/$r1"
  assert_no_file "$MR/codex/.watcher/fence/thread-s.json"
  # No receipt means alarm once after 5 minutes; native urgent custody
  # stays in its per-ring marker and is never resent.
  run mailroom.sh supervise
  assert_eq "$(notes_named mailroom-unknown-codex)" 0 "too early to alarm"
  later 400
  run mailroom.sh supervise
  unset AO_NOW
  assert_eq "$(notes_named mailroom-unknown-codex)" 1 "the supervisor alarms once"
  assert_file "$MR/codex/.watcher/unknown/$r1"
  assert_no_file "$MR/codex/.watcher/fence/thread-s.json"
  assert_lacks "$FAKE_LOG" "arg: queue"
  # Distinct urgent rings remain immediate: another send to thread-s and
  # a protocol error on thread-s2 each keep their own unknown custody.
  watcher FAKE_APP_MODE=rpcerror-on-send
  put_ring "$r2" "distinct urgent ring"
  put_ring "$r3" "y"
  wait_for 'grep -q "$r3${TAB}t1-native${TAB}steer${TAB}unknown" "$MR/codex/delivered/log.tsv"'
  sleep 0.3
  kill "$WPID"
  wait "$WPID"
  assert_no_file "$MR/codex/$r2"
  assert_no_file "$MR/codex/.watcher/fence/thread-s2.json"
  assert_eq "$(grep -c send_message_to_thread "$T/app.log")" 3 "distinct urgent rings each send once; no same-ring replay"
}

# unknown_ring NAME  A Codex ring the watcher filed `unknown`.
unknown_ring() {
  mkdir -p "$MR/codex/delivered" "$MR/codex/.watcher/unknown"
  printf 'relay-id: r-%s\nnotes: x\n' "$1" >"$MR/codex/delivered/$1"
  printf '2026-11-19T00:00:00Z\t%s\t%s\tt1-native\tsteer\tunknown\t5\t-\n' "$(date +%s)" "$1" >>"$MR/codex/delivered/log.tsv"
  : >"$MR/codex/.watcher/unknown/$1"
}

test_unknown_codex_sends_reconcile_against_the_targets_record() {
  mr_setup
  rollout thread-gamma
  RG=$ROLLOUT
  # Arrived after all: exact structured user-role receipt in the rollout. No resend.
  r1=thread-gamma--gamma-20261119T000001-aaaaa1--queue.md
  unknown_ring "$r1"
  receipt_input "$RG" "$r1" "$(cat "$MR/codex/delivered/$r1")"
  # Absent from a readable rollout: NEVER replayed via CLI queue; stays fenced and alarms once.
  r2=thread-gamma--gamma-20261119T000002-aaaaa2--queue.md
  unknown_ring "$r2"
  later 400
  run mailroom.sh supervise
  assert_has "$MR/codex/delivered/log.tsv" "$r1${TAB}t1-native${TAB}resolve${TAB}ok${TAB}-${TAB}late-receipt"
  assert_lacks "$MR/codex/delivered/log.tsv" "unknown-absent"
  assert_no_file "$FAKE_LOG"
  assert_file "$MR/codex/.watcher/fence/thread-gamma.json"
  assert_eq "$(notes_named mailroom-unknown-codex)" 1 "one alarm for absent unknown"
  # Subsequent passes (even much later) never replay and never alarm a second time.
  later 50000
  run mailroom.sh supervise
  assert_no_file "$FAKE_LOG"
  assert_eq "$(notes_named mailroom-unknown-codex)" 1 "still one alarm"
  assert_file "$MR/codex/.watcher/fence/thread-gamma.json"
  # A switched operator still never replays an ambiguous send to the new thread.
  sed "s/thread-gamma${TAB}codex/thread-new${TAB}codex/" "$T/home/operators/REGISTRY.tsv" >"$T/r" && mv "$T/r" "$T/home/operators/REGISTRY.tsv"
  later 51000
  run mailroom.sh supervise
  assert_no_file "$FAKE_LOG"
  assert_lacks "$MR/codex/delivered/log.tsv" "rerouted-absent"
  assert_file "$MR/codex/.watcher/fence/thread-gamma.json"
  # An unreadable rollout is no evidence of receipt: one alarm, fenced, no queue.
  rollout thread-locked
  RL=$ROLLOUT
  chmod 000 "$RL"
  r3=thread-locked--gamma-20261119T000005-aaaaa5--queue.md
  unknown_ring "$r3"
  later 52000
  run mailroom.sh supervise
  chmod 600 "$RL"
  assert_no_file "$FAKE_LOG"
  assert_file "$MR/codex/.watcher/fence/thread-locked.json"
  assert_has "$T/state/mailroom.tsv" "$r3${TAB}outcome unknown with no input/terminal evidence"
  # A legacy escalation cut off mid-call is settled unknown, kept fenced, never sent again.
  mkdir -p "$MR/codex/.watcher/escalating"
  r4=thread-esc--gamma-20261119T000006-aaaaa6--queue.md
  # The real old producer moved an EMPTY unknown marker to escalating/;
  # its exact message source stayed in delivered/. The marker is not a
  # conflicting empty message body.
  printf 'x\n' >"$MR/codex/delivered/$r4"
  : >"$MR/codex/.watcher/escalating/$r4"
  run mailroom.sh supervise
  assert_has "$MR/codex/delivered/log.tsv" "$r4${TAB}t3-cli-queue${TAB}resolve${TAB}unknown${TAB}-${TAB}escalation-interrupted"
  assert_file "$MR/codex/.watcher/fence/thread-esc.json"
  assert_no_file "$FAKE_LOG"
  assert_count "$MR/codex/.watcher/escalating" 0
  rollout thread-esc
  receipt_input "$ROLLOUT" "$r4" "x" fallback
  run mailroom.sh supervise
  assert_no_file "$MR/codex/.watcher/fence/thread-esc.json"
  # Late receipt arriving later still settles r2 and releases the fence!
  receipt_create_input "$RG" "$r2" "$(cat "$MR/codex/delivered/$r2")"
  run mailroom.sh supervise
  assert_has "$MR/codex/delivered/log.tsv" "$r2${TAB}t1-native${TAB}resolve${TAB}ok${TAB}-${TAB}late-receipt"
  assert_no_file "$MR/codex/.watcher/fence/thread-gamma.json"
  # Metrics count resolutions apart from deliveries.
  run mailroom.sh metrics 24
  assert_has "$T/out" "outcome unknown 3 (arrived late 3, other resolutions 1)"
}

test_legacy_receipt_does_not_invent_a_transport_tier() {
  has_node || return 0
  mr_setup
  mkdir -p "$MR/codex/delivered" "$MR/codex/.watcher/unknown"
  rollout thread-gamma
  RG=$ROLLOUT
  r1=thread-gamma--gamma-20261119T000001-000101--steer.md
  printf 'legacy shell body\n' >"$MR/codex/delivered/$r1"
  : >"$MR/codex/.watcher/unknown/$r1"
  receipt_input "$RG" "$r1" "legacy shell body"
  run mailroom.sh supervise
  assert_has "$MR/codex/delivered/log.tsv" "$r1${TAB}none${TAB}resolve${TAB}ok${TAB}-${TAB}late-receipt"
  assert_no_file "$MR/codex/.watcher/fence/thread-gamma.json"

  r2=thread-gamma--gamma-20261119T000002-000102--steer.md
  printf 'legacy watcher body\n' >"$MR/codex/delivered/$r2"
  : >"$MR/codex/.watcher/unknown/$r2"
  receipt_create_input "$RG" "$r2" "legacy watcher body"
  # A queued ring drives watcher reconciliation; the busy target keeps this
  # new ring pending so the test observes receipts without a new dispatch.
  mkdir -p "$T/busy"
  : >"$T/busy/thread-gamma"
  r3=thread-gamma--gamma-20261119T000003-000103--queue.md
  put_ring "$r3" "still queued"
  watcher
  if ! wait_for 'grep -q "$r2${TAB}none${TAB}resolve${TAB}ok${TAB}-${TAB}late-receipt" "$MR/codex/delivered/log.tsv" 2>/dev/null'; then
    _fail "watcher did not record the unattributed legacy receipt"
  fi
  kill "$WPID"
  wait "$WPID"
  assert_file "$MR/codex/$r3"
  assert_no_file "$MR/codex/.watcher/fence/thread-gamma.json"
  assert_eq "$(grep -c send_message_to_thread "$T/app.log" 2>/dev/null || true)" 0 "receipts never resend"
  run mailroom.sh metrics 24
  [ "$rc" -eq 0 ] || { cat "$T/err"; _fail "metrics exited $rc"; return 1; }
  case $(cat "$T/out") in
    *"arrived late 2, other resolutions 0"*) ;;
    *) _fail "unattributed receipt metrics: $(cat "$T/out")" ;;
  esac
}

test_a_held_queue_ring_follows_a_switched_operator() {
  mr_setup
  mkdir -p "$MR/codex/.watcher/holding"
  live_pid
  printf '2026-11-19T00:00:00Z %s\n' "$LIVE" >"$MR/codex/.watcher/heartbeat"
  r=thread-gamma--gamma-20261119T000001-aaaaa1--queue.md
  printf 'relay-id: r1\n' >"$MR/codex/$r"
  date +%s >"$MR/codex/.watcher/holding/$r"
  run mailroom.sh supervise
  assert_file "$MR/codex/$r"
  sed "s/thread-gamma${TAB}codex/thread-new${TAB}codex/" "$T/home/operators/REGISTRY.tsv" >"$T/r" && mv "$T/r" "$T/home/operators/REGISTRY.tsv"
  run mailroom.sh supervise
  stop_live
  assert_no_file "$MR/codex/$r"
  assert_has "$MR/codex/delivered/log.tsv" "$r${TAB}none${TAB}rerouted${TAB}ok"
  ls "$MR/codex"/thread-new--gamma-*--queue.md >/dev/null 2>&1 || _fail "no ring for the new owner"
}

test_arm_codex_needs_the_app_paths_and_reports_an_armed_watcher() {
  mr_setup
  run mailroom.sh arm-codex
  assert_rc 2
  assert_has "$T/err" "bridge_codex_node"
  live_pid
  mkdir -p "$MR/codex/.watcher"
  printf '2026-11-19T00:00:00Z %s\n' "$LIVE" >"$MR/codex/.watcher/heartbeat"
  run mailroom.sh arm-codex
  stop_live
  assert_rc 0
  assert_has "$T/out" "armed"
}

test_claimed_but_unfiled_claude_rings_fall_back_from_the_claim_time() {
  mr_setup
  note alpha a.md "x"
  run relay.sh
  r=$(rings claude)
  mkdir -p "$MR/claude/.watcher/handing"
  mv "$MR/claude/$r" "$MR/claude/.watcher/handing/$r"
  run mailroom.sh supervise
  assert_no_file "$FAKE_LOG"
  age_file "$MR/claude/.watcher/handing/$r" 200
  FAKE_MODE=sent run mailroom.sh supervise
  assert_rc 0
  assert_has "$FAKE_LOG" 'to "Alpha Op"'
  assert_has "$MR/claude/delivered/log.tsv" "$r${TAB}t3-headless${TAB}send${TAB}ok"
  assert_has "$MR/claude/delivered/log.tsv" "${TAB}bridge-stuck"
  assert_no_file "$MR/claude/.watcher/handing/$r"
}

test_a_fallback_follows_the_operator_to_its_current_owner() {
  mr_setup
  note alpha a.md "x"
  run relay.sh
  r=$(rings claude)
  age_file "$MR/claude/$r" 200
  # The operator moved to Codex meanwhile.
  sed "s/^alpha${TAB}Alpha Op${TAB}\([^${TAB}]*\)${TAB}sid-alpha/alpha${TAB}Alpha Op${TAB}\1${TAB}thread-alpha${TAB}codex/" \
    "$T/home/operators/REGISTRY.tsv" >"$T/reg" && mv "$T/reg" "$T/home/operators/REGISTRY.tsv"
  run mailroom.sh supervise
  assert_rc 0
  assert_no_file "$FAKE_LOG"
  assert_has "$MR/claude/delivered/log.tsv" "$r${TAB}none${TAB}rerouted"
  case $(rings codex) in thread-alpha--alpha-*--queue.md) ;; *) _fail "no ring for the new owner" ;; esac
}

test_only_the_original_note_name_sets_steer() {
  mr_setup
  printf 'steering\tSteering Op\t%s\tthread-steer\tcodex\n' "$T/proj/beta" >>"$T/home/operators/REGISTRY.tsv"
  note steering plain.md "x"
  run relay.sh
  case $(rings codex) in *--queue.md) ;; *) _fail "the key made it steer: $(rings codex)" ;; esac
}

test_metrics_report_tier_share_and_percentiles() {
  mr_setup
  mkdir -p "$MR/codex/delivered" "$T/state"
  AO_NOW=$(date +%s)
  export AO_NOW
  : >"$MR/codex/delivered/log.tsv"
  for l in 100 200 300 400 500 600 700 800 900 1000; do
    printf 'x\t%s\tr%s--queue.md\tt1-native\tqueue\tok\t%s\t-\n' "$AO_NOW" "$l" "$l" >>"$MR/codex/delivered/log.tsv"
  done
  printf 'x\t%s\tc--queue.md\tt3-cli-queue\tqueue\taccepted\t200000\tsend-error\n' "$AO_NOW" >>"$MR/codex/delivered/log.tsv"
  printf 'x\t%s\techo--canary-1--queue.md\tt1-native\tcanary\tok\t5\t-\n' "$AO_NOW" >>"$MR/codex/delivered/log.tsv"
  run mailroom.sh metrics 1
  assert_has "$T/out" "Codex: rings 0; delivered 11: t1-native 91% (10; p50 0.6s, p90 0.9s), t2-bridge 0, t3-cli-queue 9% (1; p50 200.0s, p90 200.0s)"
}

test_codex_watcher_keeps_releases_across_a_restart() {
  has_node || return 0
  mr_setup
  reg_codex q thread-q
  mkdir -p "$MR/codex" "$T/busy"
  : >"$T/busy/thread-q"
  rollout thread-q
  rq=thread-q--q-20261119T000001-000001--queue.md
  watcher AO_MR_HOLD_CAP_MS=300
  put_ring "$rq" "never idle"
  wait_for 'grep -q queue-cap "$MR/codex/.watcher/log"'
  kill "$WPID"
  wait "$WPID"
  rm "$T/busy/thread-q"
  turn_complete
  watcher
  sleep 0.5
  kill "$WPID"
  wait "$WPID"
  assert_file "$MR/codex/$rq"
  assert_eq "$(grep -c send_message_to_thread "$T/app.log" 2>/dev/null)" 0 "released ring not taken up again"
}

test_arm_codex_holds_one_watcher_lock() {
  has_node || return 0
  mr_setup
  profile_set bridge_codex_node "$(command -v node)"
  profile_set bridge_codex_server "$TESTS_DIR/fakes/fake-app-tools.cjs"
  mkdir -p "$MR/codex"
  CODEX_THREAD_ID=11111111-2222-4333-8444-555555555555 FAKE_APP_LOG=$T/app.log \
    "$AO_TEST_SHELL" "$SCRIPTS/mailroom.sh" arm-codex </dev/null >"$T/a1" 2>&1 &
  first=$!
  wait_for 'grep -q armed "$T/a1"'
  rm -f "$MR/codex/.watcher/heartbeat"
  CODEX_THREAD_ID=11111111-2222-4333-8444-555555555555 run mailroom.sh arm-codex
  assert_rc 0
  assert_has "$T/out" "another watcher holds the lock"
  kill "$first"
  wait "$first" 2>/dev/null
}

test_an_unconfirmed_direct_queue_is_filed_unknown_not_resent() {
  mr_setup
  note gamma a.md "x"
  run relay.sh
  r=$(rings codex)
  age_file "$MR/codex/$r" 200
  FAKE_MODE=queue-ambiguous run mailroom.sh supervise
  assert_rc 1
  later 900
  FAKE_MODE=queue-ambiguous run mailroom.sh supervise
  assert_eq "$(grep -c '^== codex' "$FAKE_LOG")" 1 "queued once"
  assert_has "$MR/codex/delivered/log.tsv" "$r${TAB}t3-cli-queue${TAB}queue${TAB}unknown"
  assert_eq "$(notes_named mailroom-unknown-codex)" 1 "alarm"
}

test_failed_fallbacks_for_claimed_rings_keep_their_spacing() {
  mr_setup
  note alpha a.md "x"
  run relay.sh
  r=$(rings claude)
  mkdir -p "$MR/claude/.watcher/handing"
  mv "$MR/claude/$r" "$MR/claude/.watcher/handing/$r"
  age_file "$MR/claude/.watcher/handing/$r" 700
  FAKE_MODE=failed run mailroom.sh supervise
  FAKE_MODE=failed run mailroom.sh supervise
  assert_eq "$(grep -c '^== claude' "$FAKE_LOG")" 1 "one attempt, spaced"
  assert_eq "$(notes_named mailroom-ring-waiting)" 1 "one alarm"
  assert_file "$MR/claude/.watcher/handing/$r"
}

test_a_doorbell_is_never_rerouted_to_an_operator_named_doorbell() {
  mr_setup
  printf 'doorbell\tDoorbell Op\t%s\tsid-db\tclaude\n' "$T/proj/beta" >>"$T/home/operators/REGISTRY.tsv"
  run doorbell-claude.sh ring "Alpha Op" sid-alpha
  r=$(rings claude)
  age_file "$MR/claude/$r" 200
  FAKE_MODE=sent run mailroom.sh supervise
  assert_has "$FAKE_LOG" 'to "Alpha Op"'
  assert_lacks "$FAKE_LOG" 'Doorbell Op'
}

test_a_ring_for_an_operator_no_longer_registered_is_held() {
  mr_setup
  note gamma a.md "x"
  run relay.sh
  r=$(rings codex)
  age_file "$MR/codex/$r" 200
  grep -v "^gamma${TAB}" "$T/home/operators/REGISTRY.tsv" >"$T/reg" && mv "$T/reg" "$T/home/operators/REGISTRY.tsv"
  run mailroom.sh supervise
  assert_no_file "$FAKE_LOG"
  assert_file "$MR/codex/$r"
}

# ---------------------------------------------------------------- tier 1 (Claude socket)

has_kq() {
  [ -x /usr/bin/python3 ] && /usr/bin/python3 -c 'import select; select.kqueue' 2>/dev/null && return 0
  echo "    (skipped: no kqueue)"
  return 1
}

# peer SID MODE  A warm fake Claude session for SID: a session record, a
# peer key, a transcript and a socket served by fakes/fake-peer.py.
peer() {
  SOCKD=$(mktemp -d /tmp/aopeer.XXXXXX)
  _sock=$SOCKD/p.sock
  _cwd=$T/proj/warm
  mkdir -p "$_cwd" "$T/claude/sessions"
  TX=$T/claude/projects/$(printf '%s' "$_cwd" | sed 's/[^A-Za-z0-9]/-/g')/00000000-0000-4000-8000-000000000001.jsonl
  mkdir -p "${TX%/*}"
  : >"$TX"
  /usr/bin/python3 -I "$TESTS_DIR/fakes/fake-peer.py" "$_sock" t0ken-secret "$TX" "$2" </dev/null >/dev/null 2>&1 &
  PEER=$!
  wait_for '[ -S "$_sock" ]'
  _h=$(/usr/bin/python3 -I -c 'import hashlib, os, sys; print(hashlib.sha256(os.path.abspath(sys.argv[1]).encode()).hexdigest())' "$_sock")
  printf '{"peerToken":"t0ken-secret"}\n' >"$T/claude/sessions/$PEER.$_h.key"
  printf '{"pid":%s,"hostSessionId":"%s","sessionId":"00000000-0000-4000-8000-000000000001","cwd":"%s","messagingSocketPath":"%s","peerProtocol":1,"version":"9.9.9"}\n' \
    "$PEER" "$1" "$_cwd" "$_sock" >"$T/claude/sessions/$PEER.json"
}
stop_peer() { kill "$PEER" 2>/dev/null; wait "$PEER" 2>/dev/null; rm -rf "$SOCKD"; }
t1_setup() {
  mr_setup
  bridge_rows
  profile_set bridge_claude_t1 socket
  printf 'warm\tWarm Op\t%s\tlocal_w1\tclaude\n' "$T/proj/warm" >>"$T/home/operators/REGISTRY.tsv"
  mkdir -p "$MR/claude"
}
start_wait() {
  env AO_MR_T1_CONFIRM_S="${1:-3}" AO_MR_T1_RATE=0,100 "$AO_TEST_SHELL" "$SCRIPTS/mailroom.sh" wait claude </dev/null >"$T/wout" 2>"$T/werr" &
  W=$!
  wait_for '[ "$(cat "$MR/claude/.watcher/pid" 2>/dev/null)" = "$W" ]' 100
}

test_claude_t1_delivers_to_a_warm_session_and_hands_misses_to_the_bridge() {
  has_kq || return 0
  t1_setup
  peer local_w1 ok
  start_wait
  note warm a.md "x"
  run relay.sh
  r=$(rings claude)
  wait_for 'grep -q "$r" "$MR/claude/delivered/log.tsv"' 100
  assert_has "$MR/claude/delivered/log.tsv" "$r${TAB}t1-socket${TAB}send${TAB}ok${TAB}"
  kill -0 "$W" 2>/dev/null || _fail "the watcher stopped after a tier-1 delivery"
  assert_has "$TX" '"operation": "enqueue"'
  assert_has "$TX" "Doorbell [$r]"
  assert_has "$TX.log" '"auth_ok": true'
  assert_lacks "$MR/claude/.watcher/log" "t0ken-secret"
  assert_lacks "$T/wout" "t0ken-secret"
  # A cold target (no live session record) goes to the bridge model, with the step.
  note alpha b.md "y"
  later 2
  run relay.sh
  r2=$(rings claude)
  wait_for '! kill -0 "$W" 2>/dev/null' 100
  wait "$W"
  assert_has "$T/wout" "=== $r2"
  assert_file "$MR/claude/.watcher/handing/$r2"
  run mailroom.sh file claude "$r2"
  assert_rc 0
  assert_has "$MR/claude/delivered/log.tsv" "$r2${TAB}t2-bridge${TAB}send${TAB}ok${TAB}"
  assert_has "$MR/claude/delivered/log.tsv" "${TAB}cold-target"
  # The kill switch sends everything to the bridge model.
  touch "$MR/claude/.watcher/t1-off"
  start_wait
  note warm c.md "z"
  later 4
  run relay.sh
  wait_for '! kill -0 "$W" 2>/dev/null' 100
  wait "$W"
  stop_peer
  r3=$(sed -n 's/^=== //p' "$T/wout")
  assert_eq "$(sed -n 1p "$MR/claude/.watcher/meta/$r3" | cut -f 2)" kill-switch "miss step"
  assert_eq "$(grep -c '"auth_ok"' "$TX.log")" 1 "no send with the kill switch on"
}

test_claude_t1_without_a_receipt_is_a_miss_and_never_counts_a_mention() {
  has_kq || return 0
  t1_setup
  peer local_w1 mention
  start_wait 1
  note warm a.md "x"
  run relay.sh
  r=$(rings claude)
  wait_for '! kill -0 "$W" 2>/dev/null' 100
  wait "$W"
  stop_peer
  assert_has "$T/wout" "=== $r"
  assert_eq "$(cut -f 2 "$MR/claude/.watcher/meta/$r")" no-receipt "miss step"
  assert_no_file "$MR/claude/.watcher/t1/$r.tx"
  run mailroom.sh file claude "$r"
  assert_has "$MR/claude/delivered/log.tsv" "${TAB}no-receipt"
}

test_a_tier1_claim_a_dead_watcher_left_is_filed_on_a_receipt_else_returned() {
  has_kq || return 0
  t1_setup
  mkdir -p "$MR/claude/.watcher/t1"
  tx=$T/tx.jsonl
  printf '{"type":"queue-operation","operation":"enqueue","content":"<cross-session-message>\\nDoorbell [local_w1--warm-1.md]: x\\n</cross-session-message>"}\n' >"$tx"
  printf 'x\n' >"$MR/claude/.watcher/t1/local_w1--warm-1.md"
  printf '%s\n' "$tx" >"$MR/claude/.watcher/t1/local_w1--warm-1.md.tx"
  printf 'y\n' >"$MR/claude/.watcher/t1/local_w1--warm-2.md"
  printf '%s\n' "$tx" >"$MR/claude/.watcher/t1/local_w1--warm-2.md.tx"
  run mailroom.sh supervise
  assert_has "$MR/claude/delivered/log.tsv" "local_w1--warm-1.md${TAB}t1-socket${TAB}send${TAB}ok"
  assert_file "$MR/claude/local_w1--warm-2.md"
  assert_no_file "$MR/claude/.watcher/t1/local_w1--warm-2.md.tx"
  assert_has "$T/state/mailroom.tsv" "${TAB}t1-returned${TAB}claude"
  # A transcript that cannot be read is no evidence of absence: kept, one
  # alarm, never back in the queue.
  printf 'z\n' >"$MR/claude/.watcher/t1/local_w1--warm-3.md"
  printf '%s\n' "$T/gone.jsonl" >"$MR/claude/.watcher/t1/local_w1--warm-3.md.tx"
  run mailroom.sh supervise
  assert_file "$MR/claude/.watcher/t1/local_w1--warm-3.md"
  assert_no_file "$MR/claude/local_w1--warm-3.md"
  assert_eq "$(notes_named mailroom-unknown-claude)" 1 "one alarm"
  run mailroom.sh supervise
  assert_eq "$(notes_named mailroom-unknown-claude)" 1 "still one alarm"
}

# ---------------------------------------------------------------- degradation reporting

# codex_up  A live Codex watcher (heartbeat, log, fingerprint FP).
codex_up() {
  mkdir -p "$MR/codex/.watcher"
  live_pid
  printf '2026-11-19T00:00:00Z %s\n' "$LIVE" >"$MR/codex/.watcher/heartbeat"
  : >"$MR/codex/.watcher/log"
  printf '%s\n' "$1" >"$MR/codex/.watcher/fingerprint"
}
codex_bridge_row() { printf 'mailroom-codex\tMailroom\t%s\t11111111-2222-4333-8444-555555555555\tcodex\n' "$T/user" >>"$T/home/operators/REGISTRY.tsv"; }

test_a_version_change_sends_one_canary_and_a_failed_canary_alarms_once() {
  mr_setup
  codex_bridge_row
  codex_up "tools=aaa server=x-1"
  run mailroom.sh supervise
  assert_rc 0
  c=$(rings codex)
  case $c in echo--canary-*--queue.md) ;; *) _fail "no canary: $c" ;; esac
  assert_has "$T/state/mailroom-versions.tsv" "${TAB}codex${TAB}none${TAB}tools=aaa server=x-1"
  run mailroom.sh supervise
  assert_eq "$(rings codex | grep -c canary)" 1 "one canary"
  # The watcher files it from tier 1: confirmed, no alarm.
  mkdir -p "$MR/codex/delivered"
  mv "$MR/codex/$c" "$MR/codex/delivered/$c"
  printf 'x\t%s\t%s\tt1-native\tcanary\tok\t5\t-\n' "$(date +%s)" "$c" >>"$MR/codex/delivered/log.tsv"
  run mailroom.sh supervise
  assert_has "$T/state/mailroom.tsv" "${TAB}canary-ok${TAB}codex"
  # A new version whose canary is never filed: one alarm, flagged as degraded.
  printf 'tools=bbb server=x-2\n' >"$MR/codex/.watcher/fingerprint"
  run mailroom.sh supervise
  assert_eq "$(rings codex | grep -c canary)" 1 "a canary for the new version"
  printf '2099-01-01T00:00:00Z %s\n' "$LIVE" >"$MR/codex/.watcher/heartbeat"
  later 700
  touch -t 209901010000 "$MR/codex/.watcher/heartbeat"
  run mailroom.sh supervise
  assert_eq "$(notes_named mailroom-degraded-codex)" 1 "canary alarm"
  assert_has "$(ls "$T/home/inbox/oracle"/*mailroom-degraded-codex*)" "slower tiers, with higher latency"
  later 1400
  run mailroom.sh supervise
  stop_live
  assert_eq "$(notes_named mailroom-degraded-codex)" 1 "once per cause"
}

test_two_first_tier_misses_alarm_once_and_a_first_tier_delivery_clears_it() {
  mr_setup
  mkdir -p "$MR/codex/delivered"
  now=$(date +%s)
  row() { printf 'x\t%s\t%s--queue.md\t%s\tqueue\t%s\t1000\t%s\n' "$1" "$2" "$3" "$4" "$5" >>"$MR/codex/delivered/log.tsv"; }
  row "$now" a t1-native ok -
  row "$now" b t3-cli-queue accepted queue-cap
  row "$now" c t3-cli-queue accepted queue-cap
  later 0
  run mailroom.sh supervise
  assert_eq "$(notes_named mailroom-degraded-codex)" 0 "a busy target is not a failure"
  row "$now" d t3-cli-queue accepted send-error
  row "$now" e t3-cli-queue accepted send-error
  run mailroom.sh supervise
  assert_eq "$(notes_named mailroom-degraded-codex)" 1 "degraded"
  assert_has "$(ls "$T/home/inbox/oracle"/*mailroom-degraded-codex*)" "at step send-error"
  run mailroom.sh status
  assert_has "$T/out" "first tier t1-native (degraded send-error)"
  later 60
  run mailroom.sh supervise
  assert_eq "$(notes_named mailroom-degraded-codex)" 1 "once"
  row $((now + 120)) f t1-native ok -
  later 120
  run mailroom.sh supervise
  assert_has "$T/state/mailroom.tsv" "${TAB}first-tier-ok${TAB}codex"
  row $((now + 180)) g t3-cli-queue accepted send-error
  row $((now + 180)) h t3-cli-queue accepted send-error
  later 200
  run mailroom.sh supervise
  assert_eq "$(notes_named mailroom-degraded-codex)" 2 "the same cause alarms again after a recovery"
}

test_tier4_pushes_the_owner_once_when_the_oracle_does_not_receive_an_alarm() {
  mr_setup
  mkdir -p "$T/home/hooks" "$T/state/mailroom/alarm-pending"
  printf '#!/bin/sh\nprintf "push: %%s\\n" "$1" >>"%s/push.log"\n' "$T" >"$T/home/hooks/push"
  chmod +x "$T/home/hooks/push"
  later 0
  printf '%s 20261119T000000-mailroom-bridge-down-claude.md\n' "$((AO_NOW - 1000))" >"$T/state/mailroom/alarm-pending/mailroom-bridge-down-claude"
  run mailroom.sh supervise
  assert_has "$T/push.log" "the Oracle has not received an alarm for 15+ minutes"
  later 60
  run mailroom.sh supervise
  assert_eq "$(grep -c push: "$T/push.log")" 1 "once per outage"
  # An unrelated ring to the Oracle, or one only accepted, settles nothing.
  mkdir -p "$MR/claude/delivered"
  printf -- '- 20261119T000001-oracle-20261119T000001-other-note.md\nrelay-id: oracle-1\n' >"$MR/claude/delivered/sid-oracle--oracle-20261119T000001-aaaaaa.md"
  printf 'x\t%s\tsid-oracle--oracle-20261119T000001-aaaaaa.md\tt2-bridge\tsend\tok\t1\t-\n' "$AO_NOW" >>"$MR/claude/delivered/log.tsv"
  printf -- '- 20261119T000002-oracle-20261119T000000-mailroom-bridge-down-claude.md\n' >"$MR/claude/delivered/sid-oracle--oracle-20261119T000002-bbbbbb.md"
  printf 'x\t%s\tsid-oracle--oracle-20261119T000002-bbbbbb.md\tt3-cli-queue\tqueue\taccepted\t1\t-\n' "$AO_NOW" >>"$MR/claude/delivered/log.tsv"
  later 90
  run mailroom.sh supervise
  assert_file "$T/state/mailroom/alarm-pending/mailroom-bridge-down-claude"
  # The ring that lists the alarm note is delivered: the outage closes.
  printf -- '- 20261119T000003-oracle-20261119T000000-mailroom-bridge-down-claude.md\nrelay-id: oracle-3\n' >"$MR/claude/delivered/sid-oracle--oracle-20261119T000003-abcdef.md"
  printf 'x\t%s\tsid-oracle--oracle-20261119T000003-abcdef.md\tt2-bridge\tsend\tok\t1\t-\n' "$AO_NOW" >>"$MR/claude/delivered/log.tsv"
  later 120
  run mailroom.sh supervise
  assert_no_file "$T/state/mailroom/alarm-pending/mailroom-bridge-down-claude"
  assert_has "$T/state/mailroom.tsv" "${TAB}outage-closed${TAB}"
}

test_a_claude_app_restart_wakes_the_bridge_then_returns_to_the_oracle() {
  mr_setup
  printf 'mailroom-claude\tMailroom\t%s\tsid-bridge\tclaude\n' "$T/user" >>"$T/home/operators/REGISTRY.tsv"
  profile_set wake_link 'exampleapp://session/{session}'
  later 0
  FAKE_MODE=sent run mailroom.sh supervise
  assert_rc 0
  b=$(grep -n 'arg: exampleapp://session/sid-bridge' "$FAKE_LOG" | cut -d: -f1)
  o=$(grep -n 'arg: exampleapp://session/sid-oracle' "$FAKE_LOG" | cut -d: -f1)
  [ -n "$b" ] && [ -n "$o" ] && [ "$b" -lt "$o" ] || _fail "expected the bridge link, then the Oracle's (bridge line ${b:-none}, oracle line ${o:-none})"
  assert_has "$FAKE_LOG" 'to "Mailroom"'
  assert_has "$FAKE_LOG" 'Re-arm'
}

# ---------------------------------------------------------------- per-recipient doorbell fence

test_fence_same_target_idle_blocks_second_ring_until_exact_receipt_while_other_target_progresses() {
  has_node || return 0
  mr_setup
  reg_codex other thread-other
  mkdir -p "$MR/codex" "$T/busy"
  rollout thread-gamma
  RG=$ROLLOUT
  rollout thread-other
  r1=thread-gamma--gamma-20261128T120001-000001--queue.md
  r2=thread-gamma--gamma-20261128T120002-000002--queue.md
  ro=thread-other--other-20261128T120003-000003--queue.md
  watcher
  # Fake stays idle throughout; drop two rings for thread-gamma and one for thread-other.
  put_ring "$r1" "first body"
  put_ring "$r2" "second body"
  put_ring "$ro" "other target body"
  wait_for 'grep -q "$r1${TAB}t1-native${TAB}queue${TAB}ok" "$MR/codex/delivered/log.tsv" 2>/dev/null'
  wait_for 'grep -q "$ro${TAB}t1-native${TAB}queue${TAB}ok" "$MR/codex/delivered/log.tsv" 2>/dev/null'
  # Even with fake idle and an unrelated turn_complete, second same-target ring stays queued.
  ROLLOUT=$RG turn_complete
  sleep 0.5
  assert_file "$MR/codex/$r2"
  assert_file "$MR/codex/.watcher/fence/thread-gamma.json"
  assert_eq "$(grep -c '"threadId":"thread-gamma"' "$T/app.log" | tr -d ' ')" "$(grep -c '"name":"read_thread".*"threadId":"thread-gamma"' "$T/app.log" | awk '{print $1 + 1}')" "only one send to thread-gamma"
  assert_eq "$(grep -c '"name":"send_message_to_thread".*"threadId":"thread-gamma"' "$T/app.log")" 1 "one send to thread-gamma before receipt"
  assert_eq "$(grep -c '"name":"send_message_to_thread".*"threadId":"thread-other"' "$T/app.log")" 1 "other target progressed independently"
  # Exact structured user-role input receipt for r1 releases the fence and dispatches r2.
  receipt_input "$RG" "$r1" "first body"
  wait_for 'grep -q "$r2${TAB}t1-native${TAB}queue${TAB}ok" "$MR/codex/delivered/log.tsv" 2>/dev/null'
  kill "$WPID"
  wait "$WPID"
  assert_no_file "$MR/codex/$r2"
  assert_eq "$(grep -c '"name":"send_message_to_thread".*"threadId":"thread-gamma"' "$T/app.log")" 2 "second ring sent only after exact receipt"
}

test_fence_blocks_queued_handoffs_but_preserves_urgent_native_steer() {
  has_node || return 0
  mr_setup
  mkdir -p "$MR/codex"
  rollout thread-gamma
  RG=$ROLLOUT
  q1=thread-gamma--gamma-20261128T120001-000001--queue.md
  q2=thread-gamma--gamma-20261128T120003-000003--queue.md
  urgent=thread-gamma--gamma-20261128T120002-000002--steer.md
  watcher
  put_ring "$q1" "first queued"
  wait_for 'grep -q "$q1" "$MR/codex/delivered/log.tsv" 2>/dev/null'
  put_ring "$q2" "second queued"
  put_ring "$urgent" "urgent steer"
  wait_for 'grep -q "$urgent" "$MR/codex/delivered/log.tsv" 2>/dev/null'
  assert_file "$MR/codex/$q2"
  assert_has "$MR/codex/.watcher/fence/thread-gamma.json" "$q1"
  assert_eq "$(grep -c send_message_to_thread "$T/app.log")" 2 "urgent steer bypasses only queue slot, once"
  # Steer's own terminal input cannot steal or clear the queued handoff.
  receipt_input "$RG" "$urgent" "urgent steer"
  sleep 0.4
  assert_file "$MR/codex/$q2"
  kill "$WPID"
  wait "$WPID"
  age_file "$MR/codex/$q2" 90000
  later 90000
  run mailroom.sh supervise
  assert_file "$MR/codex/$q2"
  assert_no_file "$FAKE_LOG"
  unset AO_NOW
  watcher
  sleep 0.4
  assert_file "$MR/codex/$q2"
  receipt_input "$RG" "$q1" "first queued"
  wait_for 'grep -q "$q2" "$MR/codex/delivered/log.tsv" 2>/dev/null'
  kill "$WPID"
  wait "$WPID"
  assert_eq "$(grep -c send_message_to_thread "$T/app.log")" 3 "only matching queued terminal turn frees queue"
}

test_fence_negative_receipts_never_release() {
  has_node || return 0
  mr_setup
  reg_codex other thread-other
  mkdir -p "$MR/codex" "$T/busy"
  rollout thread-gamma
  RG=$ROLLOUT
  rollout thread-other
  RO=$ROLLOUT
  r1=thread-gamma--gamma-20261128T120001-000001--queue.md
  r2=thread-gamma--gamma-20261128T120002-000002--queue.md
  watcher
  put_ring "$r1" "exact payload"
  wait_for 'grep -q "$r1${TAB}t1-native${TAB}queue${TAB}ok" "$MR/codex/delivered/log.tsv" 2>/dev/null'
  put_ring "$r2" "second payload"
  # 1. Flat substring shape (old schema without message/role=user)
  printf '{"type":"response_item","text":"Doorbell [%s]: exact payload"}\n' "$r1" >>"$RG"
  # 2. Assistant quotation
  jq -cn --arg t "Doorbell [$r1]: exact payload" '{type:"response_item",payload:{type:"message",role:"assistant",content:[{type:"output_text",text:$t}]}}' >>"$RG"
  jq -cn --arg t "Doorbell [$r1]: exact payload" '{type:"response_item",payload:{type:"message",role:"assistant",content:[{type:"input_text",text:$t}]}}' >>"$RG"
  # 3. Developer / tool role / function_call_output quotation
  jq -cn --arg t "Doorbell [$r1]: exact payload" '{type:"response_item",payload:{type:"message",role:"developer",content:[{type:"input_text",text:$t}]}}' >>"$RG"
  jq -cn --arg t "Doorbell [$r1]: exact payload" '{type:"response_item",payload:{type:"function_call_output",output:$t}}' >>"$RG"
  # 4. Wrong ring name
  receipt_input "$RG" "$r2" "exact payload"
  # 5. Wrong source body / digest (extra text)
  receipt_input "$RG" "$r1" "exact payload altered"
  jq -cn --arg t "quoted: Doorbell [$r1]: exact payload" '{type:"response_item",payload:{type:"message",role:"user",content:[{type:"input_text",text:$t}]}}' >>"$RG"
  # 6. Wrong thread_id on event
  jq -cn --arg t "Doorbell [$r1]: exact payload" '{type:"response_item",thread_id:"thread-other",payload:{type:"message",role:"user",content:[{type:"input_text",text:$t}]}}' >>"$RG"
  # 7. Exact user-role receipt on WRONG recipient's rollout
  receipt_input "$RO" "$r1" "exact payload"
  # 8. Malformed JSON line containing exact substring
  printf '{not-json "Doorbell [%s]: exact payload"\n' "$r1" >>"$RG"
  # 9. Partial / truncated line (NO trailing newline) containing valid receipt JSON
  printf '{"type":"response_item","payload":{"type":"message","role":"user","content":[{"type":"input_text","text":"Doorbell [%s]: exact payload"}]}}' "$r1" >>"$RG"
  sleep 0.5
  assert_file "$MR/codex/$r2"
  assert_eq "$(grep -c send_message_to_thread "$T/app.log")" 1 "no negative receipt released the fence"
  # Also verify fallback supervisor rejects all negative receipts.
  age_file "$MR/codex/$r2" 200
  run mailroom.sh supervise
  assert_file "$MR/codex/$r2"
  assert_no_file "$FAKE_LOG"
  # A complete but malformed earlier record invalidates the entire snapshot.
  printf '\n' >>"$RG"
  receipt_input "$RG" "$r1" "exact payload"
  sleep 0.4
  assert_file "$MR/codex/$r2"
  # Restore only the original anchor prefix in place, then append valid input
  # and terminal evidence. The file identity and anchored prefix are retained.
  /usr/bin/python3 -I -c 'from pathlib import Path; import sys; p=Path(sys.argv[1]); p.write_bytes(p.read_bytes().splitlines(keepends=True)[0])' "$RG"
  receipt_input "$RG" "$r1" "exact payload"
  wait_for 'grep -q "$r2${TAB}t1-native${TAB}queue${TAB}ok" "$MR/codex/delivered/log.tsv" 2>/dev/null'
  kill "$WPID"
  wait "$WPID"
  assert_eq "$(grep -c send_message_to_thread "$T/app.log")" 2 "complete exact user-role receipt released fence"
}

test_fence_concurrent_watcher_and_fallback_atomic_reservation() {
  has_node || return 0
  mr_setup
  mkdir -p "$MR/codex" "$T/busy"
  r1=thread-gamma--gamma-20261128T120001-000001--queue.md
  r2=thread-gamma--gamma-20261128T120002-000002--queue.md
  put_ring "$r1" "race one"
  put_ring "$r2" "race two"
  age_file "$MR/codex/$r1" 250
  age_file "$MR/codex/$r2" 250
  # Start watcher paused mid-send so supervisor races concurrently on the same target.
  watcher FAKE_APP_SEND_MARK="$T/send.mark" FAKE_APP_SEND_GO="$T/send.go"
  wait_for '[ -f "$T/send.mark" ]'
  run mailroom.sh supervise
  : >"$T/send.go"
  wait_for 'grep -q "$r1" "$MR/codex/delivered/log.tsv" 2>/dev/null'
  sleep 0.3
  kill "$WPID"
  wait "$WPID"
  w_sends=$(grep -c send_message_to_thread "$T/app.log" 2>/dev/null || true)
  f_sends=$(grep -c '^== codex' "$FAKE_LOG" 2>/dev/null || true)
  assert_eq "$((w_sends + f_sends))" 1 "atomic per-target reservation allows strictly one send across watcher and fallback"
  assert_file "$MR/codex/$r2"
}

test_fence_restart_and_crash_pre_mid_post_dispatch_never_replays() {
  has_node || return 0
  mr_setup
  reg_codex p1 thread-p1
  reg_codex p2 thread-p2
  reg_codex p3 thread-p3
  mkdir -p "$MR/codex" "$T/busy"
  # 1. Pre-dispatch crash: watcher killed before ring arrives; restart dispatches once.
  watcher
  kill -9 "$WPID"
  wait "$WPID" 2>/dev/null
  rpre=thread-p1--p1-20261128T120001-000001--queue.md
  put_ring "$rpre" "pre crash"
  watcher
  wait_for 'grep -q "$rpre${TAB}t1-native${TAB}queue${TAB}ok" "$MR/codex/delivered/log.tsv" 2>/dev/null'
  kill "$WPID"
  wait "$WPID"
  assert_eq "$(grep -c "$rpre" "$T/app.log")" 1 "pre-dispatch ring sent once after restart"

  # 2. Mid-dispatch SIGKILL: killed while send_message_to_thread is in flight.
  rmid1=thread-p2--p2-20261128T120002-000002--queue.md
  rmid2=thread-p2--p2-20261128T120003-000003--queue.md
  watcher FAKE_APP_SEND_MARK="$T/mid.mark" FAKE_APP_SEND_GO="$T/mid.go"
  put_ring "$rmid1" "mid crash"
  wait_for '[ -f "$T/mid.mark" ]'
  kill -9 "$WPID"
  wait "$WPID" 2>/dev/null
  assert_file "$MR/codex/.watcher/sending/$rmid1"
  assert_file "$MR/codex/.watcher/fence/thread-p2.json"
  # Restart watcher and queue a second ring: mid-crash ring becomes unknown, never replayed, blocks rmid2.
  put_ring "$rmid2" "blocked after mid crash"
  watcher
  wait_for 'grep -q "$rmid1${TAB}t1-native${TAB}interrupted${TAB}unknown" "$MR/codex/delivered/log.tsv" 2>/dev/null'
  sleep 0.4
  kill "$WPID"
  wait "$WPID"
  assert_eq "$(grep -c "$rmid1" "$T/app.log")" 1 "mid-dispatch crash never replayed"
  assert_file "$MR/codex/$rmid2"
  assert_file "$MR/codex/.watcher/fence/thread-p2.json"

  # 3. Post-dispatch crash: killed after transport accepted; fence persists across restart.
  rollout thread-p3
  RP3=$ROLLOUT
  rpost1=thread-p3--p3-20261128T120004-000004--queue.md
  rpost2=thread-p3--p3-20261128T120005-000005--queue.md
  watcher
  put_ring "$rpost1" "post crash"
  wait_for 'grep -q "$rpost1${TAB}t1-native${TAB}queue${TAB}ok" "$MR/codex/delivered/log.tsv" 2>/dev/null'
  kill -9 "$WPID"
  wait "$WPID" 2>/dev/null
  put_ring "$rpost2" "after post crash"
  watcher
  sleep 0.4
  assert_file "$MR/codex/$rpost2"
  receipt_input "$RP3" "$rpost1" "post crash"
  wait_for 'grep -q "$rpost2${TAB}t1-native${TAB}queue${TAB}ok" "$MR/codex/delivered/log.tsv" 2>/dev/null'
  kill "$WPID"
  wait "$WPID"
  assert_eq "$(grep -c "$rpost1" "$T/app.log")" 1 "post-dispatch ring never replayed"

  # 4. Stranded fallback .claimed ring settles unknown and stays fenced against new rings.
  mkdir -p "$MR/codex/.claimed"
  rc1=thread-gamma--gamma-20261128T120006-000006--queue.md
  rc2=thread-gamma--gamma-20261128T120007-000007--queue.md
  printf 'claimed body\n' >"$MR/codex/.claimed/$rc1"
  put_ring "$rc2" "after claimed crash"
  age_file "$MR/codex/$rc2" 250
  run mailroom.sh supervise
  assert_has "$MR/codex/delivered/log.tsv" "$rc1${TAB}t3-cli-queue${TAB}-${TAB}unknown"
  assert_file "$MR/codex/.watcher/fence/thread-gamma.json"
  assert_file "$MR/codex/$rc2"
  assert_no_file "$FAKE_LOG"
}

test_fence_route_or_hold_changed_before_send_blocks_stale_dispatch() {
  has_node || return 0
  mr_setup
  reg_codex g2 thread-g2
  mkdir -p "$MR/codex" "$T/busy" "$T/state/holds"
  # 1. Hold placed AFTER initial read_thread discovery blocks dispatch at send point.
  r1=thread-gamma--gamma-20261128T120001-000001--queue.md
  watcher FAKE_APP_READ_MARK="$T/read1.mark" FAKE_APP_READ_GO="$T/read1.go"
  put_ring "$r1" "hold mid flight"
  wait_for '[ -f "$T/read1.mark" ]'
  printf 'owner=ops\nuntil=2099-12-31\nreason=maintenance\n' >"$T/state/holds/gamma"
  : >"$T/read1.go"
  sleep 0.5
  kill "$WPID"
  wait "$WPID"
  assert_file "$MR/codex/$r1"
  assert_eq "$(grep -c send_message_to_thread "$T/app.log" 2>/dev/null || true)" 0 "hold added before send blocked stale dispatch"
  assert_no_file "$MR/codex/.watcher/fence/thread-gamma.json"
  # Fallback also respects the hold.
  age_file "$MR/codex/$r1" 250
  run mailroom.sh supervise
  assert_file "$MR/codex/$r1"
  assert_no_file "$FAKE_LOG"

  # 2. Route replaced AFTER initial read_thread discovery blocks stale dispatch to old thread.
  r2=thread-g2--g2-20261128T120002-000002--queue.md
  watcher FAKE_APP_READ_MARK="$T/read2.mark" FAKE_APP_READ_GO="$T/read2.go"
  put_ring "$r2" "route moved mid flight"
  wait_for '[ -f "$T/read2.mark" ]'
  sed "s/thread-g2${TAB}codex/thread-g2-new${TAB}codex/" "$T/home/operators/REGISTRY.tsv" >"$T/reg" && mv "$T/reg" "$T/home/operators/REGISTRY.tsv"
  : >"$T/read2.go"
  sleep 0.5
  kill "$WPID"
  wait "$WPID"
  assert_file "$MR/codex/$r2"
  assert_eq "$(grep -c '"threadId":"thread-g2"' "$T/app.log" | tr -d ' ')" 1 "only read_thread; no stale send to thread-g2"
  assert_eq "$(grep -c send_message_to_thread "$T/app.log" 2>/dev/null || true)" 0 "route change blocked stale send"
  assert_no_file "$MR/codex/.watcher/fence/thread-g2.json"

  # 3. mailroom-pause blocks watcher steer dispatch too.
  rm -f "$T/state/holds/gamma"
  printf 'owner=ops\nuntil=2099-12-31\nreason=pause\n' >"$T/state/mailroom-pause"
  r3=thread-gamma--gamma-20261128T120003-000003--steer.md
  put_ring "$r3" "paused steer"
  watcher
  sleep 0.4
  assert_file "$MR/codex/$r3"
  assert_eq "$(grep -c send_message_to_thread "$T/app.log" 2>/dev/null || true)" 0 "mailroom-pause blocked watcher"
  rm -f "$T/state/mailroom-pause"
  wait_for 'grep -q "$r3${TAB}t1-native${TAB}steer${TAB}ok" "$MR/codex/delivered/log.tsv" 2>/dev/null'
  kill "$WPID"
  wait "$WPID"
}

test_fence_legacy_adopts_active_queued_custody_not_settled_history() {
  mr_setup
  reg_codex active thread-active
  reg_codex missing thread-missing
  mkdir -p "$MR/codex/delivered" "$MR/codex/.watcher/unknown"
  # Closed historical success does not become a new hold after retention.
  old=thread-gamma--gamma-20261119T000001-111111--queue.md
  printf 'x\t1700000000\t%s\tt1-native\tqueue\tok\t10\t-\n' "$old" >"$MR/codex/delivered/log.tsv"
  fresh=thread-gamma--gamma-20261128T120001-222222--queue.md
  put_ring "$fresh" "fresh after closed history"
  age_file "$MR/codex/$fresh" 250
  run mailroom.sh supervise
  assert_no_file "$MR/codex/$fresh"
  assert_eq "$(grep -c '^== codex' "$FAKE_LOG")" 1 "closed history permits current queue handoff"
  # Multiple actual queued unknown markers remain outstanding until both
  # exact terminal input turns exist; none is discarded by age/history.
  rollout thread-active
  RA=$ROLLOUT
  a1=thread-active--active-20261119T000001-aaaaaa--queue.md
  a2=thread-active--active-20261119T000002-bbbbbb--queue.md
  printf 'active one\n' >"$MR/codex/delivered/$a1"
  printf 'active two\n' >"$MR/codex/delivered/$a2"
  : >"$MR/codex/.watcher/unknown/$a1"
  : >"$MR/codex/.watcher/unknown/$a2"
  new=thread-active--active-20261128T120001-cccccc--queue.md
  put_ring "$new" "after actual custody"
  age_file "$MR/codex/$new" 250
  run mailroom.sh supervise
  assert_file "$MR/codex/$new"
  assert_has "$MR/codex/.watcher/fence/thread-active.json" '"state":"ambiguous"'
  receipt_input "$RA" "$a1" "active one"
  run mailroom.sh supervise
  assert_file "$MR/codex/$new"
  receipt_input "$RA" "$a2" "active two"
  run mailroom.sh supervise
  assert_no_file "$MR/codex/$new"
  assert_has "$MR/codex/delivered/log.tsv" "$old"
  # Missing actual queued source is still blocked, not invented as received.
  lost=thread-missing--missing-20261119T000003-dddddd--queue.md
  : >"$MR/codex/.watcher/unknown/$lost"
  pending=thread-missing--missing-20261128T120003-eeeeee--queue.md
  put_ring "$pending" "missing source"
  age_file "$MR/codex/$pending" 250
  run mailroom.sh supervise
  assert_file "$MR/codex/$pending"
  assert_has "$MR/codex/.watcher/fence/thread-missing.json" 'legacy-missing-source'
  assert_no_file "$MR/codex/.watcher/fence/reconciled.tsv"
}

test_fence_canary_and_pre_dispatch_refusal_vs_uncertain_error() {
  has_node || return 0
  mr_setup
  reg_codex r1 thread-r1
  reg_codex r2 thread-r2
  mkdir -p "$MR/codex" "$T/busy"
  # Native isError is not proof of no dispatch: keep it unknown and fenced.
  rr1=thread-r1--r1-20261128T120001-000001--queue.md
  watcher FAKE_APP_MODE=senderror
  put_ring "$rr1" "refused ring"
  put_ring echo--canary-20261128T120001-aaaaaa--queue.md "canary"
  wait_for 'grep -q "$rr1${TAB}t1-native${TAB}queue${TAB}unknown" "$MR/codex/delivered/log.tsv" 2>/dev/null'
  wait_for 'grep -q "echo--canary-20261128T120001-aaaaaa--queue.md${TAB}t1-native${TAB}canary${TAB}ok" "$MR/codex/delivered/log.tsv" 2>/dev/null'
  kill "$WPID"
  wait "$WPID"
  assert_file "$MR/codex/.watcher/fence/thread-r1.json"

  # 2. Uncertain isError (timeout waiting for thread) stays fenced as unknown, never replays.
  rr2=thread-r2--r2-20261128T120002-000002--queue.md
  watcher FAKE_APP_MODE=uncertain-error
  put_ring "$rr2" "uncertain ring"
  wait_for 'grep -q "$rr2${TAB}t1-native${TAB}queue${TAB}unknown" "$MR/codex/delivered/log.tsv" 2>/dev/null'
  sleep 0.3
  kill "$WPID"
  wait "$WPID"
  assert_file "$MR/codex/.watcher/fence/thread-r2.json"
  assert_has "$MR/codex/.watcher/fence/thread-r2.json" '"state":"unknown"'
  assert_eq "$(grep -c "$rr2" "$T/app.log")" 1 "uncertain tool error never retried"

  # 3. Local fallback validation (timeout=0) refuses before invoking the CLI.
  reg_codex r3 thread-r3
  rr3=thread-r3--r3-20261128T120003-000003--queue.md
  put_ring "$rr3" "local refusal"
  profile_set relay_codex_timeout 0
  age_file "$MR/codex/$rr3" 250
  run mailroom.sh supervise
  assert_file "$MR/codex/$rr3"
  assert_no_file "$MR/codex/.watcher/fence/thread-r3.json"
  assert_has "$T/state/mailroom.tsv" "${TAB}queue-direct-failed${TAB}codex${TAB}$rr3"
}

test_fence_direct_fallback_requires_exact_receipt() {
  mr_setup
  mkdir -p "$MR/codex"
  # An explicitly direct session remains usable without registry enrollment.
  rollout thread-adhoc
  r1=thread-adhoc--.doorbell-20261128T120001-000001--queue.md
  r2=thread-adhoc--.doorbell-20261128T120002-000002--steer.md
  put_ring "$r1" "direct first"
  put_ring "$r2" "direct second"
  age_file "$MR/codex/$r1" 250
  age_file "$MR/codex/$r2" 250
  run mailroom.sh supervise
  assert_rc 0
  assert_eq "$(grep -c '^== codex' "$FAKE_LOG")" 1 "one fallback submission"
  assert_file "$MR/codex/$r2"
  # A receipt without recipient identity cannot release the fence.
  printf '{"type":"session_meta"}\n' >"$ROLLOUT"
  receipt_input "$ROLLOUT" "$r1" "direct first" fallback
  run mailroom.sh supervise
  assert_eq "$(grep -c '^== codex' "$FAKE_LOG")" 1 "missing recipient identity does not release"
  printf '{"type":"session_meta","payload":{"id":"thread-other"}}\n' >"$ROLLOUT"
  receipt_input "$ROLLOUT" "$r1" "direct first" fallback
  run mailroom.sh supervise
  assert_eq "$(grep -c '^== codex' "$FAKE_LOG")" 1 "wrong recipient identity does not release"
  printf '{"type":"session_meta","payload":{"session_id":"thread-adhoc","cwd":"/tmp/example"}}\n' >"$ROLLOUT"
  receipt_input "$ROLLOUT" "$r1" "direct first" fallback
  run mailroom.sh supervise
  assert_eq "$(grep -c '^== codex' "$FAKE_LOG")" 1 "wrong first metadata does not release"
  printf '{"type":"session_meta","payload":{"id":"thread-adhoc"}}\n' >"$ROLLOUT"
  receipt_input "$ROLLOUT" "$r1" "direct first" fallback
  run mailroom.sh supervise
  assert_eq "$(grep -c '^== codex' "$FAKE_LOG")" 2 "exact recipient receipt permits next fallback"
  assert_no_file "$MR/codex/$r2"
}

test_fence_malformed_record_blocks_only_its_recipient() {
  has_node || return 0
  mr_setup
  reg_codex other thread-other
  mkdir -p "$MR/codex/.watcher/fence"
  printf '{partial' >"$MR/codex/.watcher/fence/thread-gamma.json"
  rgamma=thread-gamma--gamma-20261128T120001-000001--queue.md
  rother=thread-other--other-20261128T120002-000002--queue.md
  watcher
  put_ring "$rgamma" "malformed target"
  put_ring "$rother" "other target"
  wait_for 'grep -q "$rother" "$MR/codex/delivered/log.tsv" 2>/dev/null'
  assert_file "$MR/codex/$rgamma"
  assert_eq "$(grep -c send_message_to_thread "$T/app.log")" 1 "only unaffected target dispatched"
  kill "$WPID"
  wait "$WPID"
  age_file "$MR/codex/$rgamma" 250
  run mailroom.sh supervise
  assert_file "$MR/codex/$rgamma"
  assert_no_file "$FAKE_LOG"
}

test_native_contract_requires_later_matching_terminal_turn() {
  has_node || return 0
  mr_setup
  mkdir -p "$MR/codex"
  rollout thread-gamma
  RG=$ROLLOUT
  r1=thread-gamma--gamma-20261128T120001-000001--queue.md
  r2=thread-gamma--gamma-20261128T120002-000002--queue.md
  r3=thread-gamma--gamma-20261128T120003-000003--queue.md
  r4=thread-gamma--gamma-20261128T120004-000004--queue.md
  watcher
  put_ring "$r1" "boundary one"
  put_ring "$r2" "boundary two"
  wait_for 'grep -q "$r1" "$MR/codex/delivered/log.tsv" 2>/dev/null'
  # Earlier same-turn completion, event user_message, arbitrary tool echo,
  # assistant quote, missing turn and CLI non-user context are not receipts.
  jq -cn --arg t "Doorbell [$r1]: boundary one" '
    {type:"event_msg",payload:{type:"task_complete",turn_id:"boundary",last_agent_message:""}},
    {type:"event_msg",payload:{type:"user_message",message:$t,turn_id:"event-only"}},
    {type:"response_item",payload:{type:"function_call_output",name:"exec",output:("<codex_delegation><input>"+$t+"</input></codex_delegation>"),internal_chat_message_metadata_passthrough:{turn_id:"echo"}}},
    {type:"response_item",payload:{type:"message",role:"assistant",content:[{type:"input_text",text:$t}],internal_chat_message_metadata_passthrough:{turn_id:"quote"}}},
    {type:"response_item",payload:{type:"function_call_output",name:"send_message_to_thread",output:("<codex_delegation><input>"+$t+"</input></codex_delegation>")}},
    {type:"response_item",payload:{type:"message",role:"user",content:[{type:"input_text",text:$t}],internal_chat_message_metadata_passthrough:{turn_id:"context",content_item_kinds:["agents_md.instructions"]}}},
    {type:"event_msg",payload:{type:"task_complete",turn_id:"event-only"}},
    {type:"event_msg",payload:{type:"task_complete",turn_id:"echo"}},
    {type:"event_msg",payload:{type:"task_complete",turn_id:"quote"}},
    {type:"event_msg",payload:{type:"task_complete",turn_id:"context"}},
    {type:"response_item",payload:{type:"function_call_output",name:"send_message_to_thread",output:("  <codex_delegation><source_thread_id>untrusted-example</source_thread_id><input>"+$t+"</input></codex_delegation>"),internal_chat_message_metadata_passthrough:{turn_id:"boundary"}}},
    {type:"event_msg",payload:{type:"task_complete",turn_id:"unrelated"}}' >>"$RG"
  sleep 0.5
  assert_file "$MR/codex/$r2"
  assert_eq "$(grep -c send_message_to_thread "$T/app.log")" 1 "input alone and unrelated/earlier terminals do not re-arm"
  jq -cn '{type:"event_msg",payload:{type:"turn_aborted",turn_id:"boundary"}}' >>"$RG"
  wait_for 'grep -q "$r2" "$MR/codex/delivered/log.tsv" 2>/dev/null'
  put_ring "$r3" "boundary three"
  # Historical native envelope and create_thread are recognized. Empty reply
  # is enough for this fence, without claiming a stronger recovery receipt.
  jq -cn --arg t "Doorbell [$r2] (mailroom fallback): boundary two" '
    {type:"response_item",payload:{type:"function_call_output",name:"create_thread",output:("<codex_delegation><input>"+$t+"</input></codex_delegation>"),internal_chat_message_metadata_passthrough:{turn_id:"empty-reply"}}},
    {type:"event_msg",payload:{type:"task_complete",turn_id:"empty-reply",last_agent_message:""}}' >>"$RG"
  wait_for 'grep -q "$r3" "$MR/codex/delivered/log.tsv" 2>/dev/null'
  put_ring "$r4" "boundary four"
  # Absent kinds metadata is allowed by the CLI input contract; an ARRAY
  # excluding user.text was rejected above. Turn identity is still required.
  jq -cn --arg t "Doorbell [$r3]: boundary three" '
    {type:"response_item",payload:{type:"message",role:"user",content:[{type:"input_text",text:$t}],internal_chat_message_metadata_passthrough:{turn_id:"plain-cli"}}},
    {type:"event_msg",payload:{type:"task_complete",turn_id:"plain-cli",last_agent_message:""}}' >>"$RG"
  wait_for 'grep -q "$r4" "$MR/codex/delivered/log.tsv" 2>/dev/null'
  kill "$WPID"
  wait "$WPID"
  assert_eq "$(grep -c send_message_to_thread "$T/app.log")" 4 "same-turn abort or empty completion releases exactly one fence"
}

test_native_contract_preserves_attempt_anchor_and_snapshot_identity() {
  has_node || return 0
  mr_setup
  mkdir -p "$MR/codex"
  rollout thread-gamma
  RG=$ROLLOUT
  r1=thread-gamma--gamma-20261128T120001-000001--queue.md
  r2=thread-gamma--gamma-20261128T120002-000002--queue.md
  receipt_input "$RG" "$r1" "anchored body"
  cp "$RG" "$T/anchor-copy"
  ln "$RG" "$T/original-rollout"
  watcher
  put_ring "$r1" "anchored body"
  wait_for 'grep -q "$r1" "$MR/codex/delivered/log.tsv" 2>/dev/null'
  put_ring "$r2" "later body"
  sleep 0.4
  assert_file "$MR/codex/$r2"
  # A replacement file with identical old bytes plus a fresh exact input and
  # terminal is not an extension of the recorded inode.
  cp "$RG" "$T/replacement"
  receipt_input "$T/replacement" "$r1" "anchored body"
  mv "$T/replacement" "$RG"
  sleep 0.4
  assert_file "$MR/codex/$r2"
  mv "$T/original-rollout" "$RG"
  # Same inode but a rewritten prefix is also not lineage.
  /usr/bin/python3 -I -c 'from pathlib import Path; import sys; p=Path(sys.argv[1]); p.write_text(p.read_text().replace("anchored body", "rewritten body"))' "$RG"
  receipt_input "$RG" "$r1" "anchored body"
  sleep 0.4
  assert_file "$MR/codex/$r2"
  # Restore the exact anchored prefix in the original inode, then append a
  # newly received completed turn. The old same-name input did not count.
  cat "$T/anchor-copy" >"$RG"
  receipt_input "$RG" "$r1" "anchored body"
  wait_for 'grep -q "$r2" "$MR/codex/delivered/log.tsv" 2>/dev/null'
  kill "$WPID"
  wait "$WPID"
  assert_eq "$(grep -c send_message_to_thread "$T/app.log")" 2 "only a fresh terminal input extending the anchor releases"
  # Deterministic OS-boundary fake: path metadata changes after FD read.
  /usr/bin/python3 -I -B - "$SCRIPTS/lib/mailroom-fence.py" "$RG" <<'PYTEST'
import importlib.util, os, sys
from pathlib import Path
from types import SimpleNamespace
spec = importlib.util.spec_from_file_location('fence', sys.argv[1])
fence = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fence)
# Snapshot contract failures, independent of any attempt's anchor checks.
probe = Path(sys.argv[2]).with_name('rollout-snapshot-thread-gamma.jsonl')
meta = '{"type":"session_meta","payload":{"id":"thread-gamma"}}\n'
for data in (
    '{"type":"event_msg","payload":{}}\n' + meta,
    '{"type":"session_meta","payload":{"session_id":"thread-gamma"}}\n',
    '{"type":"session_meta","payload":{"id":"thread-other","session_id":"thread-gamma"}}\n',
    meta + '{not-json}\n',
    meta + '{"type":"event_msg","payload":{}}',
):
    probe.write_text(data)
    assert fence.snapshot(probe, 'thread-gamma') is None
probe.unlink()
probe.symlink_to(Path(sys.argv[2]))
assert fence.snapshot(probe, 'thread-gamma') is None
probe.unlink()
real_lstat = fence.os.lstat
def changed(path):
    old = real_lstat(path)
    return SimpleNamespace(st_mode=old.st_mode, st_size=old.st_size + 1,
                           st_dev=old.st_dev, st_ino=old.st_ino,
                           st_mtime_ns=old.st_mtime_ns, st_ctime_ns=old.st_ctime_ns)
fence.os.lstat = changed
assert fence.snapshot(Path(sys.argv[2]), 'thread-gamma') is None
PYTEST
  assert_eq "$?" 0 "unstable FD/path evidence rejected"
}

# R1 regressions exercise the real helper/commands with provider fakes.
queue_attempt() {
  _qa=$(/usr/bin/python3 -I "$SCRIPTS/lib/mailroom-fence.py" reserve --dir "$MR/codex" \
    --target "$1" --ring "$2" --ring-file "$3" --transport t1-native --codex-home "$CODEX_HOME")
  QA_ID=$(printf '%s\n' "$_qa" | awk -F '\t' '$1 == "RESERVED" {print $2}')
  [ -n "$QA_ID" ] || _fail "fixture reservation failed: $_qa"
}
queue_accepted() {
  /usr/bin/python3 -I "$SCRIPTS/lib/mailroom-fence.py" record-outcome --dir "$MR/codex" \
    --target "$1" --attempt "$QA_ID" --outcome accepted >/dev/null
}

test_r1_native_steer_late_receipts_resolve_before_thread_health() {
  mr_setup
  rollout thread-gamma
  RG=$ROLLOUT
  r1=thread-gamma--gamma-20261128T120001-000001--steer.md
  r2=thread-gamma--gamma-20261128T120002-000002--steer.md
  unknown_ring "$r1"
  unknown_ring "$r2"
  receipt_input "$RG" "$r1" "$(cat "$MR/codex/delivered/$r1")"
  receipt_input "$RG" "$r2" "$(cat "$MR/codex/delivered/$r2")"
  # Another thread's successful delivery makes false sick-thread accounting visible.
  printf 'x\t%s\tthread-other--other-20261128T120003-000003--queue.md\tt1-native\tqueue\tok\t1\t-\n' "$(date +%s)" >>"$MR/codex/delivered/log.tsv"
  later 400
  run mailroom.sh supervise
  assert_has "$MR/codex/delivered/log.tsv" "$r1${TAB}t1-native${TAB}resolve${TAB}ok${TAB}-${TAB}late-receipt"
  assert_has "$MR/codex/delivered/log.tsv" "$r2${TAB}t1-native${TAB}resolve${TAB}ok${TAB}-${TAB}late-receipt"
  assert_eq "$(notes_named mailroom-unknown-codex)" 0 "proved urgent input does not alarm"
  assert_no_file "$T/state/mailroom/unhealthy/thread-gamma"
  assert_no_file "$MR/codex/.watcher/fence/thread-gamma.json"
  assert_lacks "$T/state/mailroom.tsv" thread-unhealthy
  assert_no_file "$FAKE_LOG"
}

test_native_steer_post_alarm_receipts_resolve_before_thread_health() {
  mr_setup
  rollout thread-gamma
  RG=$ROLLOUT
  r1=thread-gamma--gamma-20261128T120001-000001--steer.md
  r2=thread-gamma--gamma-20261128T120002-000002--steer.md
  unknown_ring "$r1"
  put_ring "$r2" "bridge urgent body"
  run mailroom.sh file codex "$r2" --tier t2-bridge --mode steer --status unknown
  assert_rc 0
  : >"$MR/codex/.watcher/unknown/$r2"
  # Cross the absence alarm before either native urgent receipt arrives.
  # Queued/CLI unknowns keep their separate fence; an unrelated target must
  # remain unresolved when these two exact urgent receipts eventually settle.
  r3=thread-other--other-20261128T120003-000003--queue.md
  unknown_ring "$r3"
  awk -F "$TAB" -v OFS="$TAB" -v r="$r3" '$3 == r { $4 = "t3-cli-queue"; $5 = "queue" } { print }' \
    "$MR/codex/delivered/log.tsv" >"$T/rows"
  mv "$T/rows" "$MR/codex/delivered/log.tsv"
  later 400
  run mailroom.sh supervise
  assert_rc 0
  assert_eq "$(notes_named mailroom-unknown-codex)" 3 "one alarm per absent ring"
  assert_file "$MR/codex/.watcher/unknown/$r1"
  assert_file "$MR/codex/.watcher/unknown/$r2"
  assert_no_file "$MR/codex/.watcher/fence/thread-gamma.json"
  assert_no_file "$MR/codex/.watcher/unknown/$r3"
  assert_file "$MR/codex/.watcher/fence/thread-other.json"
  later 500
  run mailroom.sh supervise
  assert_rc 0
  assert_eq "$(notes_named mailroom-unknown-codex)" 3 "later passes do not repeat alarms"
  assert_file "$MR/codex/.watcher/unknown/$r1"
  assert_file "$MR/codex/.watcher/unknown/$r2"
  # A wrong body is not a receipt. Exact input without its own later
  # terminal event is also insufficient, even with an unrelated completion.
  receipt_input "$RG" "$r1" "wrong body"
  receipt_input "$T/late-receipt" "$r1" "$(cat "$MR/codex/delivered/$r1")"
  head -n 1 "$T/late-receipt" | jq -c '.payload.internal_chat_message_metadata_passthrough.turn_id = "late-turn"' >>"$RG"
  printf '{"type":"event_msg","payload":{"type":"task_complete","turn_id":"other-turn"}}\n' >>"$RG"
  run mailroom.sh supervise
  assert_rc 0
  assert_file "$MR/codex/.watcher/unknown/$r1"
  assert_lacks "$MR/codex/delivered/log.tsv" "${TAB}resolve${TAB}ok${TAB}"
  tail -n 1 "$T/late-receipt" | jq -c '.payload.turn_id = "late-turn"' >>"$RG"
  receipt_input "$RG" "$r2" "$(cat "$MR/codex/delivered/$r2")"
  # Another thread's successful delivery makes false sick-thread accounting visible.
  printf 'x\t%s\tthread-healthy--healthy-20261128T120004-000004--queue.md\tt1-native\tqueue\tok\t1\t-\n' "$(date +%s)" >>"$MR/codex/delivered/log.tsv"
  later 600
  run mailroom.sh supervise
  assert_has "$MR/codex/delivered/log.tsv" "$r1${TAB}t1-native${TAB}resolve${TAB}ok${TAB}-${TAB}late-receipt"
  assert_has "$MR/codex/delivered/log.tsv" "$r2${TAB}t2-bridge${TAB}resolve${TAB}ok${TAB}-${TAB}late-receipt"
  assert_rc 0
  assert_eq "$(notes_named mailroom-unknown-codex)" 3 "late receipts do not repeat absence alarms"
  assert_no_file "$MR/codex/.watcher/unknown/$r1"
  assert_no_file "$MR/codex/.watcher/unknown/$r2"
  assert_has "$MR/codex/.watcher/fence/thread-other.json" "$r3"
  assert_lacks "$MR/codex/delivered/log.tsv" "$r3${TAB}t3-cli-queue${TAB}resolve${TAB}ok"
  run mailroom.sh supervise
  assert_rc 0
  assert_eq "$(grep -c "${TAB}resolve${TAB}ok${TAB}" "$MR/codex/delivered/log.tsv")" 2 "each urgent receipt resolves only once"
  assert_eq "$(notes_named mailroom-unknown-codex)" 3 "settled receipts never alarm again"
  assert_no_file "$T/state/mailroom/unhealthy/thread-gamma"
  assert_no_file "$MR/codex/.watcher/fence/thread-gamma.json"
  assert_lacks "$T/state/mailroom.tsv" thread-unhealthy
  assert_no_file "$FAKE_LOG"
}

test_unknown_custody_survives_unreadable_delivery_provenance() {
  mr_setup
  rollout thread-gamma
  RG=$ROLLOUT
  r=thread-gamma--gamma-20261128T120001-000001--steer.md
  unknown_ring "$r"
  later 400
  run mailroom.sh supervise
  assert_rc 0
  assert_eq "$(notes_named mailroom-unknown-codex)" 1 "native absence alarm precedes read failure"
  assert_file "$MR/codex/.watcher/unknown/$r"
  q=thread-queued--queued-20261128T120002-000002--queue.md
  unknown_ring "$q"
  chmod 000 "$MR/codex/delivered/log.tsv"
  run mailroom.sh supervise
  assert_rc 1
  assert_has "$T/err" "cannot read Codex delivery provenance"
  assert_file "$MR/codex/.watcher/unknown/$r"
  assert_file "$MR/codex/.watcher/unknown/$q"
  assert_file "$T/state/mailroom/alarmed/unknown-$r"
  assert_no_file "$MR/codex/.watcher/fence/thread-queued.json"
  chmod 600 "$MR/codex/delivered/log.tsv"
  receipt_input "$RG" "$r" "$(cat "$MR/codex/delivered/$r")"
  run mailroom.sh supervise
  assert_rc 0
  assert_has "$MR/codex/delivered/log.tsv" "$r${TAB}t1-native${TAB}resolve${TAB}ok${TAB}-${TAB}late-receipt"
  assert_no_file "$MR/codex/.watcher/unknown/$r"
  assert_no_file "$T/state/mailroom/alarmed/unknown-$r"
  assert_has "$MR/codex/.watcher/fence/thread-queued.json" "$q"
  assert_no_file "$MR/codex/.watcher/unknown/$q"
  assert_eq "$(notes_named mailroom-unknown-codex)" 2 "native alarm is not repeated after readability returns"
  assert_no_file "$FAKE_LOG"
}

test_unknown_missing_ring_row_does_not_borrow_another_rings_fence() {
  mr_setup
  rollout thread-gamma
  RG=$ROLLOUT
  mkdir -p "$MR/codex"
  q=thread-gamma--gamma-20261128T120001-000001--queue.md
  put_ring "$q" "unrelated queued custody"
  queue_attempt thread-gamma "$q" "$MR/codex/$q"
  queue_accepted thread-gamma
  run mailroom.sh file codex "$q" --tier t1-native --mode queue --status accepted
  assert_rc 0
  r=thread-gamma--gamma-20261128T120002-000002--steer.md
  unknown_ring "$r"
  cp "$MR/codex/delivered/log.tsv" "$T/full-log"
  awk -F "$TAB" -v r="$r" '$3 != r' "$T/full-log" >"$MR/codex/delivered/log.tsv"
  later 400
  run mailroom.sh supervise
  assert_rc 0
  assert_file "$MR/codex/.watcher/unknown/$r"
  assert_has "$MR/codex/.watcher/fence/thread-gamma.json" "$q"
  assert_lacks "$MR/codex/.watcher/fence/thread-gamma.json" "$r"
  assert_lacks "$MR/codex/delivered/log.tsv" "$r${TAB}t1-native${TAB}resolve${TAB}ok"
  cp "$T/full-log" "$MR/codex/delivered/log.tsv"
  receipt_input "$RG" "$r" "$(cat "$MR/codex/delivered/$r")"
  run mailroom.sh supervise
  assert_rc 0
  assert_has "$MR/codex/delivered/log.tsv" "$r${TAB}t1-native${TAB}resolve${TAB}ok${TAB}-${TAB}late-receipt"
  assert_no_file "$MR/codex/.watcher/unknown/$r"
  assert_has "$MR/codex/.watcher/fence/thread-gamma.json" "$q"
  assert_lacks "$MR/codex/.watcher/fence/thread-gamma.json" "$r"
  assert_eq "$(notes_named mailroom-unknown-codex)" 1 "missing-row alarm is not repeated after provenance returns"
  assert_no_file "$FAKE_LOG"
}

test_hygiene_preserves_pending_mailroom_provenance_before_log_rotation() {
  mr_setup
  mkdir -p "$MR/codex/.watcher/unknown"
  r=thread-gamma--gamma-20261128T120001-000001--steer.md
  put_ring "$r" "pending urgent body"
  run mailroom.sh file codex "$r" --tier t1-native --mode steer --status unknown
  assert_rc 0
  : >"$MR/codex/.watcher/unknown/$r"
  # Expand the real producer's row beyond the hygiene threshold.
  awk '{ for (i = 0; i < 5001; i++) print }' "$MR/codex/delivered/log.tsv" >"$T/rows"
  mv "$T/rows" "$MR/codex/delivered/log.tsv"
  cp "$MR/codex/delivered/log.tsv" "$T/before-log"
  cp "$MR/codex/delivered/$r" "$T/before-source"
  cp "$MR/codex/.watcher/unknown/$r" "$T/before-unknown"
  run hygiene.sh
  assert_rc 1
  assert_has "$T/out" "has over 5000 rows"
  assert_has "$T/out" "preserve delivery rows and ring sources while any native or queued custody is unconfirmed"
  assert_has "$T/out" "rotate only after that custody settles"
  assert_lacks "$T/out" "the supervisor reads the last 400"
  cmp -s "$T/before-log" "$MR/codex/delivered/log.tsv"
  assert_eq "$?" 0 "hygiene leaves delivery provenance unchanged"
  cmp -s "$T/before-source" "$MR/codex/delivered/$r"
  assert_eq "$?" 0 "hygiene leaves the exact ring source unchanged"
  cmp -s "$T/before-unknown" "$MR/codex/.watcher/unknown/$r"
  assert_eq "$?" 0 "hygiene leaves native unknown custody unchanged"
  assert_no_file "$MR/codex/.watcher/fence/thread-gamma.json"
  assert_no_file "$FAKE_LOG"
}

test_native_steer_alarm_marker_failure_returns_failure_and_keeps_custody() {
  mr_setup
  rollout thread-gamma
  r=thread-gamma--gamma-20261128T120001-000001--steer.md
  unknown_ring "$r"
  # A regular file blocks the marker directory; exercise the real write
  # failure and its existing warning without replacing a helper or command.
  mkdir -p "$T/state/mailroom"
  : >"$T/state/mailroom/alarmed"
  later 400
  run mailroom.sh supervise
  assert_rc 1
  assert_has "$T/err" "cannot record $T/state/mailroom/alarmed/unknown-$r"
  assert_eq "$(notes_named mailroom-unknown-codex)" 1 "alarm reached Oracle before marker write failure"
  assert_file "$MR/codex/.watcher/unknown/$r"
  assert_no_file "$MR/codex/.watcher/fence/thread-gamma.json"
  assert_no_file "$FAKE_LOG"
}


test_r1_interrupted_claim_does_not_borrow_another_rings_acceptance() {
  has_node || return 0
  mr_setup
  mkdir -p "$MR/codex/.watcher/sending"
  rollout thread-gamma
  q1=thread-gamma--gamma-20261128T120001-000001--queue.md
  q2=thread-gamma--gamma-20261128T120002-000002--queue.md
  put_ring "$q2" "accepted other ring"
  queue_attempt thread-gamma "$q2" "$MR/codex/$q2"
  queue_accepted thread-gamma
  Q2_ID=$QA_ID
  Q2_ANCHOR=$(jq -c .anchor "$MR/codex/.watcher/fence/thread-gamma.json")
  run mailroom.sh file codex "$q2" --tier t1-native --mode queue --status ok
  put_ring "$q1" "stranded unsent ring"
  mv "$MR/codex/$q1" "$MR/codex/.watcher/sending/$q1"
  watcher
  wait_for 'grep -q "$q1" "$MR/codex/delivered/log.tsv" 2>/dev/null'
  kill "$WPID"
  wait "$WPID"
  assert_has "$MR/codex/delivered/log.tsv" "$q1${TAB}t1-native${TAB}interrupted${TAB}unknown"
  assert_lacks "$MR/codex/delivered/log.tsv" "$q1${TAB}t1-native${TAB}interrupted${TAB}ok"
  assert_has "$MR/codex/.watcher/fence/thread-gamma.json" "$q1"
  assert_has "$MR/codex/.watcher/fence/thread-gamma.json" "$q2"
  assert_eq "$(jq -r --arg r "$q2" '.records[] | select(.ring==$r) | .state' "$MR/codex/.watcher/fence/thread-gamma.json")" accepted "other exact ring keeps accepted state"
  assert_eq "$(jq -r --arg r "$q2" '.records[] | select(.ring==$r) | .attempt_id' "$MR/codex/.watcher/fence/thread-gamma.json")" "$Q2_ID" "other attempt identity retained"
  assert_eq "$(jq -c --arg r "$q2" '.records[] | select(.ring==$r) | .anchor' "$MR/codex/.watcher/fence/thread-gamma.json")" "$Q2_ANCHOR" "other attempt anchor retained"
}

test_r1_trailing_and_duplicate_separator_profiles_dispatch_once() {
  mr_setup
  reg_codex paths thread-paths
  mkdir -p "$MR/codex"
  r1=thread-gamma--gamma-20261128T120001-000001--queue.md
  r2=thread-paths--paths-20261128T120002-000002--queue.md
  profile_set bridge_dir "$MR/"
  put_ring "$r1" "trailing slash"
  age_file "$MR/codex/$r1" 250
  run mailroom.sh supervise
  assert_no_file "$MR/codex/$r1"
  assert_has "$MR/codex/delivered/log.tsv" "$r1${TAB}t3-cli-queue${TAB}queue${TAB}accepted"
  profile_set bridge_dir "$MR//"
  put_ring "$r2" "duplicate separators"
  age_file "$MR/codex/$r2" 250
  run mailroom.sh supervise
  assert_no_file "$MR/codex/$r2"
  assert_eq "$(grep -c '^== codex' "$FAKE_LOG" 2>/dev/null || true)" 2 "each normalized target dispatches once"
}

test_r1_stranded_escalation_and_live_attempt_preserve_exact_custody() {
  mr_setup
  mkdir -p "$MR/codex/.watcher/escalating"
  rollout thread-gamma
  q0=thread-gamma--gamma-20261128T120000-000000--queue.md
  q2=thread-gamma--gamma-20261128T120002-000002--queue.md
  put_ring "$q2" "still owned live attempt"
  queue_attempt thread-gamma "$q2" "$MR/codex/$q2"
  Q2_ID=$QA_ID
  printf 'old stranded body\n' >"$MR/codex/delivered-body"
  mkdir -p "$MR/codex/delivered"
  mv "$MR/codex/delivered-body" "$MR/codex/delivered/$q0"
  : >"$MR/codex/.watcher/escalating/$q0"
  run mailroom.sh supervise
  assert_no_file "$MR/codex/.watcher/escalating/$q0"
  assert_has "$MR/codex/.watcher/fence/thread-gamma.json" "$q0"
  assert_has "$MR/codex/.watcher/fence/thread-gamma.json" "$q2"
  assert_eq "$(jq -r --arg r "$q2" '.records[] | select(.ring==$r) | .attempt_id' "$MR/codex/.watcher/fence/thread-gamma.json")" "$Q2_ID" "live attempt identity is preserved"
  # The original producer can still complete its own state inside the barrier.
  queue_accepted thread-gamma
  assert_eq "$?" 0 "own actor updates only its attempt"
  assert_eq "$(jq -r --arg r "$q2" '.records[] | select(.ring==$r) | .state' "$MR/codex/.watcher/fence/thread-gamma.json")" accepted "live attempt reaches accepted without losing stranded sibling"
}

test_r1_supervisor_files_exact_accepted_before_file_crash_truthfully() {
  mr_setup
  mkdir -p "$MR/codex/.watcher/sending"
  rollout thread-gamma
  RG=$ROLLOUT
  q1=thread-gamma--gamma-20261128T120001-000001--queue.md
  put_ring "$q1" "accepted before crash"
  queue_attempt thread-gamma "$q1" "$MR/codex/$q1"
  queue_accepted thread-gamma
  mv "$MR/codex/$q1" "$MR/codex/.watcher/sending/$q1"
  run mailroom.sh supervise
  assert_has "$MR/codex/delivered/log.tsv" "$q1${TAB}t1-native${TAB}-${TAB}ok"
  assert_lacks "$MR/codex/delivered/log.tsv" "$q1${TAB}t1-native${TAB}-${TAB}unknown"
  assert_no_file "$MR/codex/.watcher/unknown/$q1"
  receipt_input "$RG" "$q1" "accepted before crash"
  run mailroom.sh supervise
  assert_no_file "$MR/codex/.watcher/fence/thread-gamma.json"
  assert_eq "$(notes_named mailroom-unknown-codex)" 0 "no false unknown alarm after exact accepted custody"
}

test_r1_malformed_other_target_does_not_drop_healthy_resolution() {
  mr_setup
  reg_codex other thread-other
  mkdir -p "$MR/codex/.watcher/fence"
  printf '{partial' >"$MR/codex/.watcher/fence/thread-bad.json"
  rollout thread-other
  r=thread-other--other-20261128T120001-000001--queue.md
  unknown_ring "$r"
  receipt_input "$ROLLOUT" "$r" "$(cat "$MR/codex/delivered/$r")"
  later 400
  run mailroom.sh supervise
  assert_has "$MR/codex/delivered/log.tsv" "$r${TAB}t1-native${TAB}resolve${TAB}ok${TAB}-${TAB}late-receipt"
  assert_has "$T/state/mailroom.tsv" "${TAB}unknown-resolved${TAB}codex${TAB}$r"
  assert_no_file "$MR/codex/.watcher/unknown/$r"
  assert_no_file "$MR/codex/.watcher/fence/thread-other.json"
  assert_file "$MR/codex/.watcher/fence/thread-bad.json"
  assert_eq "$(notes_named mailroom-unknown-codex)" 0 "malformed unrelated target cannot create false healthy-target alarm"
}

test_r1_other_target_artifact_and_bad_provenance_do_not_block_dispatch() {
  mr_setup
  reg_codex other thread-other
  mkdir -p "$MR/codex/.watcher/unknown" "$MR/codex/delivered"
  : >"$MR/codex/.watcher/unknown/thread-other--other-20261128T120000-000000--queue.md"
  : >"$T/provenance-target"
  ln -s "$T/provenance-target" "$MR/codex/delivered/log.tsv"
  r=thread-gamma--gamma-20261128T120001-000001--queue.md
  put_ring "$r" "healthy recipient"
  age_file "$MR/codex/$r" 250
  run mailroom.sh supervise
  assert_no_file "$MR/codex/$r"
  assert_eq "$(grep -c '^== codex' "$FAKE_LOG" 2>/dev/null || true)" 1 "own target with no old custody dispatches despite unrelated bad provenance"
}

test_r1_rollout_watch_closes_on_own_and_external_terminal_without_waiting_ring() {
  has_node || return 0
  mr_setup
  mkdir -p "$MR/codex"
  rollout thread-gamma
  RG=$ROLLOUT
  q1=thread-gamma--gamma-20261128T120001-000001--queue.md
  q2=thread-gamma--gamma-20261128T120002-000002--queue.md
  watcher
  put_ring "$q1" "own terminal"
  wait_for 'grep -q "$q1" "$MR/codex/delivered/log.tsv" 2>/dev/null'
  receipt_input "$RG" "$q1" "own terminal"
  wait_for 'grep -q "closed queued rollout watch for thread-gamma" "$MR/codex/.watcher/log"'
  assert_no_file "$MR/codex/.watcher/fence/thread-gamma.json"
  put_ring "$q2" "external terminal"
  wait_for 'grep -q "$q2" "$MR/codex/delivered/log.tsv" 2>/dev/null'
  # Pause only our fake watcher so supervisor demonstrably owns this clearance.
  kill -STOP "$WPID"
  receipt_input "$RG" "$q2" "external terminal"
  run mailroom.sh supervise
  kill -CONT "$WPID"
  assert_no_file "$MR/codex/.watcher/fence/thread-gamma.json"
  wait_for '[ "$(grep -c "closed queued rollout watch for thread-gamma" "$MR/codex/.watcher/log")" -ge 2 ]'
  kill "$WPID"
  wait "$WPID"
}

test_r1_cli_size_refusal_is_local_and_whitespace_body_matches() {
  mr_setup
  reg_codex large thread-large
  mkdir -p "$MR/codex"
  big=thread-large--large-20261128T120000-000000--queue.md
  /usr/bin/python3 -I -c 'from pathlib import Path; import sys; Path(sys.argv[1]).write_text("x"*120050)' "$MR/codex/$big"
  age_file "$MR/codex/$big" 250
  run mailroom.sh supervise
  assert_file "$MR/codex/$big"
  assert_no_file "$MR/codex/.watcher/fence/thread-large.json"
  assert_no_file "$MR/codex/.watcher/unknown/$big"
  assert_no_file "$FAKE_LOG"
  rollout thread-gamma
  RG=$ROLLOUT
  q1=thread-gamma--gamma-20261128T120001-000001--queue.md
  q2=thread-gamma--gamma-20261128T120002-000002--queue.md
  printf ' \n  canonical body \t\n' >"$MR/codex/$q1"
  age_file "$MR/codex/$q1" 250
  run mailroom.sh supervise
  assert_has "$FAKE_LOG" "arg: Doorbell [$q1] (mailroom fallback, queued): canonical body"
  put_ring "$q2" "following body"
  age_file "$MR/codex/$q2" 250
  receipt_input "$RG" "$q1" "canonical body" fallback
  run mailroom.sh supervise
  assert_no_file "$MR/codex/$q2"
  assert_eq "$(grep -c '^== codex' "$FAKE_LOG")" 2 "only the two valid canonical messages reached the vendor"
}

test_r1_receipt_during_bridge_rearm_resolves_before_health() {
  mr_setup
  bridge_rows
  mkdir -p "$MR/codex/.watcher"
  : >"$MR/codex/.watcher/log"
  rollout thread-gamma
  RG=$ROLLOUT
  r1=thread-gamma--gamma-20261128T120001-000001--steer.md
  r2=thread-gamma--gamma-20261128T120002-000002--steer.md
  unknown_ring "$r1"
  unknown_ring "$r2"
  receipt_input "$T/late-receipts" "$r1" "$(cat "$MR/codex/delivered/$r1")"
  receipt_input "$T/late-receipts" "$r2" "$(cat "$MR/codex/delivered/$r2")"
  mv "$T/bin/codex" "$T/bin/base-codex"
  cat >"$T/bin/codex" <<EOF
#!/bin/sh
if [ "\${1-}" = queue ]; then
  cat "$T/late-receipts" >>"$RG"
fi
exec "$T/bin/base-codex" "\$@"
EOF
  chmod +x "$T/bin/codex"
  later 400
  run mailroom.sh supervise
  assert_has "$FAKE_LOG" 'Re-arm doorbell watcher'
  assert_has "$MR/codex/delivered/log.tsv" "$r1${TAB}t1-native${TAB}resolve${TAB}ok${TAB}-${TAB}late-receipt"
  assert_has "$MR/codex/delivered/log.tsv" "$r2${TAB}t1-native${TAB}resolve${TAB}ok${TAB}-${TAB}late-receipt"
  assert_eq "$(notes_named mailroom-unknown-codex)" 0 "bridge-late receipts are observed before unknown alarms"
  assert_lacks "$T/state/mailroom.tsv" thread-unhealthy
}

r2_helper() {
  /usr/bin/python3 -I "$SCRIPTS/lib/mailroom-fence.py" "$@" --dir "$MR/codex" \
    --codex-home "$CODEX_HOME" >"$T/r2-out" 2>"$T/r2-err"
  R2_RC=$?
}

test_r2_watcher_claim_does_not_persist_unknown_during_reconcile_all() {
  has_node || return 0
  mr_setup
  mkdir -p "$MR/codex/.watcher/sending"
  q1=thread-gamma--gamma-20261128T120001-000001--queue.md
  put_ring "$q1" "live watcher claim"
  mv "$MR/codex/$q1" "$MR/codex/.watcher/sending/$q1"
  r2_helper reconcile-all
  assert_no_file "$MR/codex/.watcher/fence/thread-gamma.json"
  assert_has "$T/r2-out" 'BLOCKED'
  assert_no_file "$FAKE_LOG"
  mv "$MR/codex/.watcher/sending/$q1" "$MR/codex/$q1"
  watcher
  wait_for 'grep -q "$q1" "$MR/codex/delivered/log.tsv" 2>/dev/null'
  kill "$WPID"
  wait "$WPID"
  assert_eq "$(grep -c send_message_to_thread "$T/app.log" 2>/dev/null || true)" 1 "returned live claim dispatches once"
  assert_lacks "$MR/codex/delivered/log.tsv" "${TAB}unknown${TAB}"
}

test_r2_cli_claim_temporarily_blocks_watcher_then_allows_its_owner() {
  has_node || return 0
  mr_setup
  mkdir -p "$MR/codex/.claimed"
  q1=thread-gamma--gamma-20261128T120001-000001--queue.md
  put_ring "$q1" "live fallback claim"
  mv "$MR/codex/$q1" "$MR/codex/.claimed/$q1"
  r2_helper reconcile --target thread-gamma
  assert_eq "$R2_RC" 10 "watcher observation temporarily blocks"
  assert_no_file "$MR/codex/.watcher/fence/thread-gamma.json"
  r2_helper reserve --target thread-gamma --ring "$q1" --ring-file "$MR/codex//.claimed/$q1" --transport t3-cli-queue
  assert_eq "$R2_RC" 0 "claim owner can reserve its canonical excluded file"
  ID=$(awk -F '\t' '$1=="RESERVED" { print $2 }' "$T/r2-out")
  mv "$MR/codex/.claimed/$q1" "$MR/codex/$q1"
  r2_helper release-refused --target thread-gamma --attempt "$ID"
  assert_eq "$R2_RC" 0 "local refusal releases only after claim return"
  watcher
  wait_for 'grep -q "$q1" "$MR/codex/delivered/log.tsv" 2>/dev/null'
  kill "$WPID"
  wait "$WPID"
  assert_eq "$(grep -c send_message_to_thread "$T/app.log" 2>/dev/null || true)" 1 "no invented unknown survives the returned fallback claim"
}

test_r2_two_live_claims_return_without_inventing_a_durable_unknown() {
  has_node || return 0
  mr_setup
  mkdir -p "$MR/codex/.claimed" "$MR/codex/.watcher/sending"
  rollout thread-gamma
  RG=$ROLLOUT
  q1=thread-gamma--gamma-20261128T120001-000001--queue.md
  q2=thread-gamma--gamma-20261128T120002-000002--queue.md
  put_ring "$q1" "watcher candidate"
  put_ring "$q2" "fallback candidate"
  mv "$MR/codex/$q1" "$MR/codex/.watcher/sending/$q1"
  mv "$MR/codex/$q2" "$MR/codex/.claimed/$q2"
  r2_helper reserve --target thread-gamma --ring "$q1" --ring-file "$MR/codex/.watcher/sending/$q1" --transport t1-native
  assert_eq "$R2_RC" 10 "first owner waits for competing live claim"
  assert_no_file "$MR/codex/.watcher/fence/thread-gamma.json"
  r2_helper reserve --target thread-gamma --ring "$q2" --ring-file "$MR/codex/.claimed/$q2" --transport t3-cli-queue
  assert_eq "$R2_RC" 10 "second owner also blocks without persistent adoption"
  assert_no_file "$MR/codex/.watcher/fence/thread-gamma.json"
  mv "$MR/codex/.watcher/sending/$q1" "$MR/codex/$q1"
  mv "$MR/codex/.claimed/$q2" "$MR/codex/$q2"
  watcher
  wait_for 'grep -q "$q1" "$MR/codex/delivered/log.tsv" 2>/dev/null'
  assert_file "$MR/codex/$q2"
  receipt_input "$RG" "$q1" "watcher candidate"
  wait_for 'grep -q "$q2" "$MR/codex/delivered/log.tsv" 2>/dev/null'
  kill "$WPID"
  wait "$WPID"
  assert_eq "$(grep -c send_message_to_thread "$T/app.log" 2>/dev/null || true)" 2 "both returned candidates eventually dispatch exactly once"
  assert_lacks "$MR/codex/delivered/log.tsv" "${TAB}unknown${TAB}"
}

test_r2_refusal_reclaim_window_stays_transient_and_stranded_claim_is_durable() {
  mr_setup
  mkdir -p "$MR/codex/.watcher/sending" "$MR/codex/.claimed"
  q1=thread-gamma--gamma-20261128T120001-000001--queue.md
  q2=thread-gamma--gamma-20261128T120002-000002--queue.md
  put_ring "$q1" "local refusal candidate"
  mv "$MR/codex/$q1" "$MR/codex/.watcher/sending/$q1"
  r2_helper reserve --target thread-gamma --ring "$q1" --ring-file "$MR/codex/.watcher/sending/$q1" --transport t1-native
  assert_eq "$R2_RC" 0 "owner reserves before local final gate"
  ID=$(awk -F '\t' '$1=="RESERVED" { print $2 }' "$T/r2-out")
  # A known refusal returns first. A new owner may reclaim the same ring
  # before that exact old reservation is released; this is not an old send.
  mv "$MR/codex/.watcher/sending/$q1" "$MR/codex/$q1"
  mv "$MR/codex/$q1" "$MR/codex/.claimed/$q1"
  r2_helper release-refused --target thread-gamma --attempt "$ID"
  assert_eq "$R2_RC" 0 "reclaim cannot strand the old refused reservation"
  assert_no_file "$MR/codex/.watcher/fence/thread-gamma.json"
  # This is also the old release-before-unclaim window: observation must
  # block transiently rather than persist an unknown with no possible input.
  r2_helper reconcile-all
  assert_no_file "$MR/codex/.watcher/fence/thread-gamma.json"
  assert_has "$T/r2-out" BLOCKED
  r2_helper reserve --target thread-gamma --ring "$q1" --ring-file "$MR/codex/.claimed/$q1" --transport t3-cli-queue
  assert_eq "$R2_RC" 0 "new owner can reserve after refusal cleanup"
  ID=$(awk -F '\t' '$1=="RESERVED" { print $2 }' "$T/r2-out")
  mv "$MR/codex/.claimed/$q1" "$MR/codex/$q1"
  r2_helper release-refused --target thread-gamma --attempt "$ID"
  assert_eq "$R2_RC" 0 "returned refusal releases exact reserved item"
  assert_no_file "$MR/codex/.watcher/fence/thread-gamma.json"
  # Explicit recovery durably adopts the exact crash, not an unrelated
  # live actor's claim. Ordinary receipt-less observation never clears it.
  mv "$MR/codex/$q1" "$MR/codex/.watcher/sending/$q1"
  put_ring "$q2" "another live actor"
  mv "$MR/codex/$q2" "$MR/codex/.claimed/$q2"
  r2_helper mark-interrupted --target thread-gamma --ring "$q1" --transport t1-native
  assert_eq "$R2_RC" 0 "explicit interrupted adoption protects real custody"
  assert_has "$MR/codex/.watcher/fence/thread-gamma.json" '"state":"unknown"'
  assert_lacks "$MR/codex/.watcher/fence/thread-gamma.json" "$q2"
  r2_helper reconcile --target thread-gamma
  assert_eq "$R2_RC" 10 "genuine unknown remains fenced without exact receipt"
  assert_file "$MR/codex/.watcher/fence/thread-gamma.json"
  assert_no_file "$FAKE_LOG"
}

agy_setup() {
  _k=${1:-delta} _cid=${2:-conv-delta} _pid=${3:-proj-synth-1}
  _ws=$T/proj/$_k
  _mb=$_ws/mailbox
  mkdir -p "$_mb/inbox" "$_mb/outbox"
  cat >"$_ws/operator.conf" <<EOF
key=$_k
agy.conversation=$_cid
agy.project=$_pid
agy.workspace=$_ws
agy.mailbox=$_mb
EOF
  printf '%s\t%s Op\t%s\t%s\tagy\n' "$_k" "$_k" "$_ws" "$_cid" >>"$T/home/operators/REGISTRY.tsv"
}

test_agy_ordinary_host_queue_fifo_and_terminal_settlement() {
  mr_setup
  agy_setup delta conv-delta proj-synth-1
  _ws=$T/proj/delta _mb=$T/proj/delta/mailbox
  # Same-second reverse-sorting suffix arrival must still preserve publication FIFO.
  mkdir -p "$MR/agy"
  r1=conv-delta--delta-20261130T120000-ffffff--queue.md
  r2=conv-delta--delta-20261130T120000-000001--queue.md
  printf 'first body\n' >"$MR/agy/$r1"
  sleep 0.05
  printf 'second body\n' >"$MR/agy/$r2"
  assert_eq "$(rings agy | wc -l | tr -d ' ')" 2 "two same-second rings waiting"
  run mailroom.sh supervise
  assert_rc 0
  assert_eq "$(rings agy | wc -l | tr -d ' ')" 1 "second ring waits for first attempt FIFO"
  assert_file "$MR/agy/$r2"
  assert_file "$MR/agy/.watcher/fence/conv-delta.json"
  assert_has "$MR/agy/delivered/log.tsv" "$r1${TAB}t1-agy-file${TAB}queue${TAB}accepted"
  run mailroom.sh fence status --side agy conv-delta
  assert_rc 0
  assert_has "$T/out" "conv-delta${TAB}accepted"
  _aid=$(awk -F '\t' '{ print $4 }' "$T/out")
  _in="input-$_aid.md"
  assert_file "$_mb/inbox/$_in"
  assert_has "$_mb/inbox/$_in" "first body"
  _dig=$(jq -r '.payloadSha256' "$_mb/inbox/$_in")
  # Receiver validates, creates exclusive started marker (second start refuses replay), then publishes terminal receipt.
  /usr/bin/python3 -I "$SCRIPTS/lib/mailroom-agy-adapter.py" receiver-start \
    --workspace "$_ws" --mailbox "$_mb" --conversation conv-delta --project proj-synth-1 --input "$_in" >"$T/rstart"
  assert_eq $? 0 "receiver-start succeeds once"
  assert_file "$_mb/inbox/$_in.started.json"
  /usr/bin/python3 -I "$SCRIPTS/lib/mailroom-agy-adapter.py" receiver-start \
    --workspace "$_ws" --mailbox "$_mb" --conversation conv-delta --project proj-synth-1 --input "$_in" >"$T/rstart2"
  assert_eq $? 11 "existing started marker blocks replay"
  /usr/bin/python3 -I "$SCRIPTS/lib/mailroom-agy-adapter.py" receiver-receipt \
    --workspace "$_ws" --mailbox "$_mb" --conversation conv-delta --project proj-synth-1 \
    --input "$_in" --attempt "$_aid" --digest "$_dig" --status completed --result "done-1" --model "synth-model" >"$T/rrec"
  assert_eq $? 0 "receiver-receipt publishes terminal receipt"
  assert_file "$_mb/outbox/$_in"
  # Seed a historical resolve row for a reused ring name with a DIFFERENT attempt ID (>24h old).
  _old_ep=$((AO_T_EPOCH - 90000))
  printf '2026-11-29T00:00:00Z\t%s\t%s\tt1-agy-file\tresolve\tok\t-\tterminal-receipt\tprior-attempt-id\n' \
    "$_old_ep" "$r1" >>"$MR/agy/delivered/log.tsv"
  # Simulate crash after durable resolve append before fence unlink: re-reconciling must not double-count.
  cp "$MR/agy/.watcher/fence/conv-delta.json" "$T/saved-fence.json"
  mv "$MR/agy/$r2" "$T/held-r2.md"
  run mailroom.sh supervise
  assert_rc 0
  assert_has "$MR/agy/delivered/log.tsv" "$r1${TAB}t1-agy-file${TAB}resolve${TAB}ok${TAB}-${TAB}terminal-receipt${TAB}$_aid"
  assert_no_file "$MR/agy/.watcher/fence/conv-delta.json"
  cp "$T/saved-fence.json" "$MR/agy/.watcher/fence/conv-delta.json"
  run mailroom.sh supervise
  assert_rc 0
  assert_no_file "$MR/agy/.watcher/fence/conv-delta.json"
  assert_eq "$(grep -c "$r1${TAB}t1-agy-file${TAB}resolve${TAB}ok${TAB}-${TAB}terminal-receipt${TAB}$_aid" "$MR/agy/delivered/log.tsv")" 1 "exact-attempt idempotence records new attempt and never double-counts retry"
  # Now restore r2 and verify FIFO advances cleanly to second ring.
  mv "$T/held-r2.md" "$MR/agy/$r2"
  run mailroom.sh supervise
  assert_rc 0
  assert_has "$T/state/mailroom.tsv" "agy-settled"
  assert_has "$T/state/mailroom.tsv" "nativeInputConfirmed=false"
  assert_eq "$(rings agy | wc -l | tr -d ' ')" 0 "second ring advanced after attempt 1 settled"
  assert_file "$MR/agy/.watcher/fence/conv-delta.json"
  run mailroom.sh status
  assert_rc 0
  assert_has "$T/out" "agy: receiver-owned waiter; first tier t1-agy-file"
  run mailroom.sh metrics 24
  assert_rc 0
  assert_has "$T/out" "AGY: rings 0; queued 2; settled 1 (failed 0); outcome unknown 0; waiting 0."
  assert_no_file "$FAKE_LOG"
  # Two same-second relay.sh calls also preserve publication order via sequence metadata.
  agy_setup eta conv-eta proj-synth-3
  AO_NOW=1764504000
  export AO_NOW
  note eta 001-first.md "alpha"
  run relay.sh
  assert_rc 0
  note eta 002-second.md "beta"
  run relay.sh
  assert_rc 0
  run mailroom.sh supervise
  assert_rc 0
  _ef=$(find "$T/proj/eta/mailbox/inbox" -maxdepth 1 -name 'input-*.md')
  assert_has "$_ef" "001-first.md"
  assert_lacks "$_ef" "002-second.md"
  # An older ring lacking publication meta must NEVER be overtaken by a newer sequenced ring.
  _ord_dir=$T/ord-mixed
  mkdir -p "$_ord_dir/.watcher/meta"
  _old_r=conv-mix--mix-20261130T120000-ffffff--queue.md
  _new_r=conv-mix--mix-20261130T120001-000001--queue.md
  printf 'older unsequenced\n' >"$_ord_dir/$_old_r"
  printf 'newer sequenced\n' >"$_ord_dir/$_new_r"
  printf '2000\t-\t1\n' >"$_ord_dir/.watcher/meta/$_new_r"
  /usr/bin/python3 -I -c 'import os, sys; os.utime(sys.argv[1], (1, 1)); os.utime(sys.argv[2], (2, 2))' \
    "$_ord_dir/$_old_r" "$_ord_dir/$_new_r"
  /usr/bin/python3 -I "$SCRIPTS/lib/mailroom-fence.py" order-rings --dir "$_ord_dir" >"$T/ord-mixed.out"
  assert_eq $? 0 "order-rings succeeds for older unsequenced + newer sequenced"
  assert_eq "$(sed -n '1p' "$T/ord-mixed.out")" "$_ord_dir/$_old_r" "older unsequenced ring precedes newer sequenced ring"
  assert_eq "$(sed -n '2p' "$T/ord-mixed.out")" "$_ord_dir/$_new_r" "newer sequenced ring follows older unsequenced ring"
}

test_agy_blocked_mismatch_and_unconfigured_refuse_without_advancing_fifo() {
  mr_setup
  agy_setup delta conv-delta proj-synth-1
  agy_setup zeta conv-zeta proj-synth-2
  _ws=$T/proj/delta _mb=$T/proj/delta/mailbox
  # Malformed/empty queue head bars later ring for the SAME target while OTHER target progresses.
  mkdir -p "$MR/agy"
  bad_head=conv-delta--delta-20261130T120000-000001--queue.md
  good_tail=conv-delta--delta-20261130T120001-000002--queue.md
  other_ring=conv-zeta--zeta-20261130T120001-000003--queue.md
  : >"$MR/agy/$bad_head"
  printf 'valid second body\n' >"$MR/agy/$good_tail"
  printf 'other target body\n' >"$MR/agy/$other_ring"
  run mailroom.sh supervise
  assert_rc 1
  assert_file "$MR/agy/$bad_head"
  assert_file "$MR/agy/$good_tail"
  assert_count "$_mb/inbox" 0
  assert_no_file "$MR/agy/$other_ring"
  assert_eq "$(find "$T/proj/zeta/mailbox/inbox" -maxdepth 1 -name 'input-*.md' | wc -l | tr -d ' ')" 1 "other target still progresses"
  rm -f "$MR/agy/$bad_head" "$MR/agy/$good_tail"
  # Receiver blocked observation never advances FIFO or duplicates submission.
  note delta 001-a.md "a"
  run relay.sh
  later 2
  note delta 002-b.md "b"
  run relay.sh
  run mailroom.sh supervise
  assert_rc 0
  run mailroom.sh fence status --side agy conv-delta
  _aid=$(awk -F '\t' '{ print $4 }' "$T/out")
  _in="input-$_aid.md"
  _dig=$(jq -r '.payloadSha256' "$_mb/inbox/$_in")
  /usr/bin/python3 -I "$SCRIPTS/lib/mailroom-agy-adapter.py" receiver-receipt \
    --workspace "$_ws" --mailbox "$_mb" --conversation conv-delta --project proj-synth-1 \
    --input "$_in" --attempt "$_aid" --digest "$_dig" --status blocked --reason "unmet-guard" >"$T/rblk"
  assert_eq $? 0 "blocked receipt published"
  run mailroom.sh supervise
  assert_rc 0
  assert_file "$MR/agy/.watcher/fence/conv-delta.json"
  assert_eq "$(rings agy | wc -l | tr -d ' ')" 1 "blocked receipt never advances FIFO"
  assert_eq "$(find "$_mb/inbox" -maxdepth 1 -name 'input-*.md' | wc -l | tr -d ' ')" 1 "no duplicate submission"
  # Directory replacement after queue must be rejected even by a NEW receiver adapter constructor.
  /usr/bin/python3 -I - "$SCRIPTS/lib/mailroom-agy-adapter.py" "$T" <<'PYEOF'
import hashlib, importlib.util, json, os, shutil, sys
from pathlib import Path

spec = importlib.util.spec_from_file_location("agy", sys.argv[1])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

base = Path(sys.argv[2]).resolve() / "swapcheck"
ws = base / "ws"
mb = ws / "mailbox"
alt = ws / "mailbox-alt"
for d in (mb / "inbox", mb / "outbox", alt / "inbox", alt / "outbox"):
    d.mkdir(parents=True)
adapter = mod.AGYFileClientAdapter(str(ws), str(mb), "conv-swap", "proj-swap")
text = "swap check"
dig = hashlib.sha256(text.encode()).hexdigest()
ev = adapter.queue("att-swap", text, dig)
assert ev["queued"] is True
orig_in = mb / "inbox" / "input-att-swap.md"
orig_env = json.loads(orig_in.read_text(encoding="utf-8"))
assert orig_env.get("directoryPins") == [[d, i] for d, i in adapter.pins], "input must carry host directoryPins"

# Swap mailbox and copy ONLY the original immutable input into the replacement mailbox.
os.rename(mb, ws / "mailbox-orig")
os.rename(alt, mb)
shutil.copyfile(ws / "mailbox-orig" / "inbox" / "input-att-swap.md", mb / "inbox" / "input-att-swap.md")

# Existing pinned adapter refuses swapped directory.
try:
    mod.receiver_start(str(ws), str(mb), "conv-swap", "proj-swap", "input-att-swap.md", adapter=adapter)
    raise AssertionError("pinned adapter must not start in swapped directory")
except ValueError as err:
    assert "mailbox identity changed" in str(err)

# A brand-new receiver adapter constructor MUST ALSO block on mismatched directoryPins (no marker written).
fresh_swapped = mod.AGYFileClientAdapter(str(ws), str(mb), "conv-swap", "proj-swap")
rc, res = fresh_swapped.receiver_start("input-att-swap.md")
assert rc == 12 and res.get("status") == "blocked" and res.get("reason") == "directory-pin-mismatch", (rc, res)
assert not (mb / "inbox" / "input-att-swap.md.started.json").exists()

# Restore original mailbox: a brand-new receiver adapter constructor starts ONCE and publishes pinned receipt.
os.rename(mb, alt)
os.rename(ws / "mailbox-orig", mb)
fresh_orig = mod.AGYFileClientAdapter(str(ws), str(mb), "conv-swap", "proj-swap")
rc, res = fresh_orig.receiver_start("input-att-swap.md")
assert rc == 0 and res.get("status") == "started", (rc, res)
assert (mb / "inbox" / "input-att-swap.md.started.json").exists()

# Missing directoryPins in an input must block, never silently rebind.
no_pin_env = dict(orig_env)
no_pin_env.pop("directoryPins", None)
no_pin_env["attemptId"] = "att-nopin"
(mb / "inbox" / "input-att-nopin.md").write_text(json.dumps(no_pin_env) + "\n", encoding="utf-8")
rc_np, res_np = fresh_orig.receiver_start("input-att-nopin.md")
assert rc_np == 12 and res_np.get("reason") == "directory-pin-mismatch", (rc_np, res_np)
assert not (mb / "inbox" / "input-att-nopin.md.started.json").exists()

# Receipt preserves directoryPins and observe rejects missing/mismatched directoryPins.
rc_pub, res_pub = fresh_orig.receiver_publish_receipt(
    "input-att-swap.md", "att-swap", dig, "completed", "ok-swap", model="synth"
)
assert rc_pub == 0 and res_pub["receipt"].get("directoryPins") == [[d, i] for d, i in adapter.pins], (rc_pub, res_pub)
obs = adapter.observe("att-swap", text, dig)
assert obs["reason"] == "terminal-receipt" and obs["handling"]["status"] == "completed", obs
bad_rec = dict(res_pub["receipt"])
bad_rec["directoryPins"] = [[0, 0], [0, 0], [0, 0], [0, 0]]
(mb / "outbox" / "input-att-swap.md").write_text(json.dumps(bad_rec) + "\n", encoding="utf-8")
obs_bad = adapter.observe("att-swap", text, dig)
assert obs_bad["reason"] == "receipt-mismatch" and obs_bad["handling"] is None, obs_bad

# P2: Terminal completed/failed receipt MUST require a valid matching started marker.
text_nm = "no started marker"
dig_nm = hashlib.sha256(text_nm.encode()).hexdigest()
ev_nm = adapter.queue("att-nomark", text_nm, dig_nm)
assert ev_nm["queued"] is True
for term_st in ("completed", "failed"):
    rc_nm, res_nm = fresh_orig.receiver_publish_receipt(
        "input-att-nomark.md", "att-nomark", dig_nm, term_st, "should-refuse", model="synth"
    )
    assert rc_nm == 3 and res_nm.get("status") == "receipt-publication-failed", (term_st, rc_nm, res_nm)
    assert not (mb / "outbox" / "input-att-nomark.md").exists()
# Marker-free blocked observation remains allowed and never settles/clears fence.
rc_blk, res_blk = fresh_orig.receiver_publish_receipt(
    "input-att-nomark.md", "att-nomark", dig_nm, "blocked", reason="guard-unmet", model="synth"
)
assert rc_blk == 0 and res_blk["receipt"]["status"] == "blocked", (rc_blk, res_blk)
obs_blk = adapter.observe("att-nomark", text_nm, dig_nm)
assert obs_blk["reason"] == "receiver-blocked" and obs_blk["handling"] is None, obs_blk

# P2: Mismatched started marker fields and mismatched supplied args MUST be refused for terminal receipts.
text_bm = "bad marker check"
dig_bm = hashlib.sha256(text_bm.encode()).hexdigest()
ev_bm = adapter.queue("att-badmark", text_bm, dig_bm)
assert ev_bm["queued"] is True
rc_bms, _ = fresh_orig.receiver_start("input-att-badmark.md")
assert rc_bms == 0
bm_path = mb / "inbox" / "input-att-badmark.md.started.json"
good_marker = json.loads(bm_path.read_text(encoding="utf-8"))
for key, bad_val in (
    ("schema", "wrong-schema"),
    ("inputBasename", "input-other.md"),
    ("attemptId", "att-other"),
    ("payloadSha256", "0" * 64),
    ("receiver", {"conversationId": "conv-other", "projectId": "proj-swap", "workspace": str(ws)}),
):
    mut = dict(good_marker)
    mut[key] = bad_val
    bm_path.write_text(json.dumps(mut) + "\n", encoding="utf-8")
    rc_m, res_m = fresh_orig.receiver_publish_receipt(
        "input-att-badmark.md", "att-badmark", dig_bm, "completed", "must-refuse", model="synth"
    )
    assert rc_m == 3 and res_m.get("status") == "receipt-publication-failed", (key, rc_m, res_m)
    assert not (mb / "outbox" / "input-att-badmark.md").exists()
bm_path.write_text(json.dumps(good_marker) + "\n", encoding="utf-8")
rc_wd, res_wd = fresh_orig.receiver_publish_receipt(
    "input-att-badmark.md", "att-badmark", "0" * 64, "completed", "wrong-digest", model="synth"
)
assert rc_wd == 3 and res_wd.get("status") == "receipt-publication-failed", (rc_wd, res_wd)
assert not (mb / "outbox" / "input-att-badmark.md").exists()
rc_okbm, _ = fresh_orig.receiver_publish_receipt(
    "input-att-badmark.md", "att-badmark", dig_bm, "failed", "bounded-err", model="synth"
)
assert rc_okbm == 0 and (mb / "outbox" / "input-att-badmark.md").exists()
PYEOF
  assert_eq $? 0 "receiver and observe enforce directoryPins and started-marker binding across queue, start, and receipt"
  # P1: Corrupt .watcher/seq fails closed BEFORE ring visibility even under a concurrent supervisor (no duplicate delivery on retry).
  agy_setup theta conv-theta proj-synth-4
  mkdir -p "$MR/agy/.watcher"
  printf 'corrupt-seq\n' >"$MR/agy/.watcher/seq"
  cat >"$T/bin/ln" <<EOF
#!/bin/sh
/bin/ln "\$@" || exit \$?
for _a in "\$@"; do
  case \$_a in
    "$MR/agy/conv-theta--"*.md)
      "$AO_TEST_SHELL" "$SCRIPTS/mailroom.sh" supervise >/dev/null 2>&1 || true ;;
  esac
done
EOF
  chmod +x "$T/bin/ln"
  note theta 001-seqfail.md "should not publish"
  run relay.sh
  rm -f "$T/bin/ln"
  assert_rc 1
  assert_eq "$(cat "$MR/agy/.watcher/seq")" "corrupt-seq" "corrupt seq file is not silently reset"
  assert_eq "$(find "$MR/agy" -maxdepth 1 -name 'conv-theta--*.md' | wc -l | tr -d ' ')" 0 "failed ring publication leaves no unsequenced ring"
  assert_count "$T/proj/theta/mailbox/inbox" 0
  assert_no_file "$MR/agy/.watcher/fence/conv-theta.json"
  # Metadata directory failure (non-directory .watcher/meta) also fails before ring exposure.
  rm -f "$MR/agy/.watcher/seq"
  rm -rf "$MR/agy/.watcher/meta"
  : >"$MR/agy/.watcher/meta"
  run relay.sh
  assert_rc 1
  assert_eq "$(find "$MR/agy" -maxdepth 1 -name 'conv-theta--*.md' | wc -l | tr -d ' ')" 0 "unwritable meta exposes no ring"
  assert_count "$T/proj/theta/mailbox/inbox" 0
  rm -f "$MR/agy/.watcher/meta"
  # After repairing metadata, retrying the retained pending note publishes and queues exactly once.
  run relay.sh
  assert_rc 0
  run mailroom.sh supervise
  assert_rc 0
  assert_eq "$(find "$T/proj/theta/mailbox/inbox" -maxdepth 1 -name 'input-*.md' | wc -l | tr -d ' ')" 1 "repaired retry queues exactly once with no duplicate"
  rm -f "$MR/agy/.watcher/fence/conv-theta.json" "$MR/agy/.watcher/seq"
  rm -rf "$T/proj/theta/mailbox/inbox" "$T/proj/theta/mailbox/outbox"
  mkdir -p "$T/proj/theta/mailbox/inbox" "$T/proj/theta/mailbox/outbox"
  # Ambiguous same-mtime unsequenced rings hold ONLY that target while another target still progresses.
  rm -f "$MR/agy/.watcher/fence/conv-zeta.json"
  rm -rf "$T/proj/zeta/mailbox/inbox" "$T/proj/zeta/mailbox/outbox"
  mkdir -p "$T/proj/zeta/mailbox/inbox" "$T/proj/zeta/mailbox/outbox"
  amb1=conv-theta--theta-20261130T120000-aaaaaa--queue.md
  amb2=conv-theta--theta-20261130T120000-bbbbbb--queue.md
  okz=conv-zeta--zeta-20261130T120001-cccccc--queue.md
  printf 'amb one\n' >"$MR/agy/$amb1"
  printf 'amb two\n' >"$MR/agy/$amb2"
  /usr/bin/python3 -I -c 'import os, sys; os.utime(sys.argv[1], (5, 5)); os.utime(sys.argv[2], (5, 5))' \
    "$MR/agy/$amb1" "$MR/agy/$amb2"
  printf 'healthy zeta\n' >"$MR/agy/$okz"
  run mailroom.sh supervise
  assert_rc 1
  assert_file "$MR/agy/$amb1"
  assert_file "$MR/agy/$amb2"
  assert_count "$T/proj/theta/mailbox/inbox" 0
  assert_has "$T/state/mailroom.tsv" "agy-order-ambiguous"
  assert_no_file "$MR/agy/$okz"
  assert_eq "$(find "$T/proj/zeta/mailbox/inbox" -maxdepth 1 -name 'input-*.md' | wc -l | tr -d ' ')" 1 "healthy target progresses despite ambiguous sibling target"
  # Unconfigured agy row (missing operator.conf) refuses before claiming notes.
  mkdir -p "$T/proj/epsilon"
  printf 'epsilon\tEpsilon Op\t%s\tconv-epsilon\tagy\n' "$T/proj/epsilon" >>"$T/home/operators/REGISTRY.tsv"
  note epsilon 001-unconf.md "x"
  run relay.sh
  assert_rc 0
  assert_count "$T/home/inbox/epsilon" 1
  assert_has "$T/state/relay.log" "to=epsilon held: agy recipient binding missing or mismatched"
}

test_agy_steer_is_explicitly_refused_and_never_silently_queued() {
  mr_setup
  agy_setup delta conv-delta proj-synth-1
  _mb=$T/proj/delta/mailbox
  note delta 001-urgent-stop.md "urgent body"
  run relay.sh
  assert_rc 1
  assert_has "$T/state/relay.log" "unsupported operation: agy does not support steer mode"
  assert_no_file "$MR/agy"
  assert_count "$_mb/inbox" 0
  # Direct steer ring in mailroom/agy is also refused without queueing and bars later same-target queue ring.
  mkdir -p "$MR/agy"
  sr=conv-delta--delta-20261130T120000-abcdef--steer.md
  qr=conv-delta--delta-20261130T120001-abcdef--queue.md
  printf 'pointer body\n' >"$MR/agy/$sr"
  printf 'later queue body\n' >"$MR/agy/$qr"
  # Explicit legacy order: equal mtimes are correctly held as ambiguous.
  /usr/bin/python3 -I -c 'import os, sys; os.utime(sys.argv[1], (1, 1)); os.utime(sys.argv[2], (2, 2))' \
    "$MR/agy/$sr" "$MR/agy/$qr"
  run mailroom.sh supervise
  assert_rc 1
  assert_has "$T/state/mailroom.tsv" "unsupported-steer"
  assert_file "$MR/agy/$sr"
  assert_file "$MR/agy/$qr"
  assert_count "$_mb/inbox" 0
}

test_agy_waiter_wakes_on_pending_dedups_outbox_and_stops_on_stop_or_expiry() {
  mr_setup
  agy_setup delta conv-delta proj-synth-1
  _mb=$T/proj/delta/mailbox
  "$AO_TEST_SHELL" "$SCRIPTS/mailroom.sh" wait agy --mailbox "$_mb" --no-budget --max-seconds 5 --settle-ms 20 </dev/null >"$T/w1.out" 2>"$T/w1.err" &
  _wp=$!
  sleep 0.3
  printf '{"test":1}\n' >"$_mb/inbox/input-w1.md"
  wait "$_wp"
  assert_eq $? 0 "waiter exits 0 on pending inbox file"
  assert_has "$T/w1.out" '"event": "pending_inbox"'
  assert_has "$T/w1.out" '"input-w1.md"'
  # Pending input MUST NOT preempt expired budget, nonzero spend, hard expiry, or STOP during settle.
  printf '{"valid_until":"2000-01-01T00:00:00Z","new_spend":0}\n' >"$_mb/budget.json"
  run mailroom.sh wait agy --mailbox "$_mb" --require-budget --max-seconds 5 --settle-ms 20
  assert_rc 0
  assert_has "$T/out" '"event": "budget_expired"'
  assert_lacks "$T/out" '"pending_inbox"'
  printf '{"valid_until":"2099-01-01T00:00:00Z","new_spend":1}\n' >"$_mb/budget.json"
  run mailroom.sh wait agy --mailbox "$_mb" --require-budget --max-seconds 5 --settle-ms 20
  assert_rc 0
  assert_has "$T/out" '"event": "budget_nonzero_spend"'
  assert_lacks "$T/out" '"pending_inbox"'
  rm -f "$_mb/budget.json"
  run mailroom.sh wait agy --mailbox "$_mb" --no-budget --max-seconds 0 --settle-ms 20
  assert_rc 0
  assert_has "$T/out" '"event": "waiter_expired"'
  assert_lacks "$T/out" '"pending_inbox"'
  # STOP arriving during settle sleep preempts pending_inbox.
  rm -f "$_mb/inbox/input-w1.md"
  "$AO_TEST_SHELL" "$SCRIPTS/mailroom.sh" wait agy --mailbox "$_mb" --no-budget --max-seconds 5 --settle-ms 400 </dev/null >"$T/ws.out" 2>"$T/ws.err" &
  _wp=$!
  sleep 0.2
  printf '{"test":2}\n' >"$_mb/inbox/input-w1.md"
  sleep 0.1
  printf 'stop\n' >"$_mb/STOP"
  wait "$_wp"
  assert_eq $? 0 "STOP during settle exits 0"
  assert_has "$T/ws.out" '"event": "stop"'
  assert_lacks "$T/ws.out" '"pending_inbox"'
  rm -f "$_mb/STOP"
  # Exact same basename in outbox deduplicates, and .started.json is ignored; STOP wakes cleanly.
  printf '{"done":1}\n' >"$_mb/outbox/input-w1.md"
  printf '{"started":1}\n' >"$_mb/inbox/input-w1.md.started.json"
  "$AO_TEST_SHELL" "$SCRIPTS/mailroom.sh" wait agy --mailbox "$_mb" --no-budget --max-seconds 5 --settle-ms 20 </dev/null >"$T/w2.out" 2>"$T/w2.err" &
  _wp=$!
  sleep 0.3
  printf 'stop\n' >"$_mb/STOP"
  wait "$_wp"
  assert_eq $? 0 "waiter exits 0 on STOP"
  assert_has "$T/w2.out" '"event": "stop"'
}


# Same-chat activation uses synthetic UUIDs and the existing OS/CLI fakes.
wake_lane() {
  mr_setup
  WID=aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee
  sed "s/thread-gamma/$WID/g" "$T/home/operators/REGISTRY.tsv" >"$T/reg"
  mv "$T/reg" "$T/home/operators/REGISTRY.tsv"
  note gamma a.md "x"
  run relay.sh
  later 200
}
wake_bridge() {
  mr_setup
  codex_bridge_row
  mkdir -p "$MR/codex/.watcher"
  : >"$MR/codex/.watcher/log"
}

test_codex_wake_accepted_queue_requests_same_chat_once_and_keeps_custody() {
  wake_lane
  r=$(rings codex)
  run mailroom.sh supervise
  assert_rc 0
  assert_has "$FAKE_LOG" "arg: codex://threads/$WID"
  assert_has "$FAKE_LOG" 'arg: -g'
  assert_has "$FAKE_LOG" 'arg: com.openai.codex'
  assert_has "$T/state/mailroom.tsv" 'activation-requested'
  assert_has "$T/state/mailroom.tsv" 'not turn confirmation'
  assert_has "$MR/codex/delivered/log.tsv" "${TAB}accepted${TAB}"
  assert_lacks "$MR/codex/delivered/log.tsv" "${TAB}resolve${TAB}ok${TAB}"
  assert_file "$MR/codex/.watcher/fence/$WID.json"
  later 500
  run mailroom.sh supervise
  assert_eq "$(grep -c '^== codex' "$FAKE_LOG")" 1 "no queue replay"
  assert_eq "$(grep -c '^== open' "$FAKE_LOG")" 1 "one activation request"
}

test_codex_wake_unknown_queue_never_requests_activation_or_replays() {
  wake_lane
  FAKE_MODE=queue-ambiguous run mailroom.sh supervise
  assert_rc 1
  assert_lacks "$FAKE_LOG" '== open'
  later 600
  run mailroom.sh supervise
  assert_eq "$(grep -c '^== codex' "$FAKE_LOG")" 1 "unknown queue retained"
  assert_lacks "$FAKE_LOG" '== open'
}

test_codex_wake_fence_busy_does_not_block_bridge_rearm() {
  wake_bridge
  hold_lock registry
  run mailroom.sh supervise
  release_lock
  assert_rc 0
  assert_has "$FAKE_LOG" 'Re-arm doorbell watcher'
  assert_has "$FAKE_LOG" 'not an operator or the Oracle'
  assert_has "$FAKE_LOG" 'arg: codex://threads/11111111-2222-4333-8444-555555555555'
}

test_codex_wake_lane_fence_busy_is_bounded_without_requeue() {
  wake_lane
  hold_lock registry
  run mailroom.sh supervise
  release_lock
  assert_has "$T/state/mailroom.tsv" 'registry-fence-busy'
  assert_lacks "$FAKE_LOG" '== open'
  assert_eq "$(notes_named mailroom-activation)" 1 "separate activation alarm"
  later 500
  run mailroom.sh supervise
  assert_eq "$(grep -c '^== codex' "$FAKE_LOG")" 1 "accepted queue not repeated"
}

test_codex_wake_rechecks_route_and_holds_after_queue_acceptance() {
  wake_lane
  mv "$T/bin/codex" "$T/bin/base-codex"
  cat >"$T/bin/codex" <<EOF
#!/bin/sh
"$T/bin/base-codex" "\$@" || exit 1
mkdir -p "$T/state/holds"
printf 'owner=test\nuntil=2099-01-01\nreason=synthetic hold\n' >"$T/state/holds/gamma"
EOF
  chmod +x "$T/bin/codex"
  run mailroom.sh supervise
  assert_lacks "$FAKE_LOG" '== open'
  assert_has "$T/state/mailroom.tsv" 'target-drift-or-hold'
  assert_file "$MR/codex/.watcher/fence/$WID.json"
}

test_codex_wake_duplicate_bridge_identity_refuses_queue_and_alarms_once() {
  wake_bridge
  codex_bridge_row
  run mailroom.sh supervise
  assert_rc 1
  assert_no_file "$FAKE_LOG"
  assert_eq "$(notes_named mailroom-bridge-identity)" 1 "identity refusal alarm"
  run mailroom.sh supervise
  assert_eq "$(notes_named mailroom-bridge-identity)" 1 "deduped refusal"
}

test_codex_wake_open_failure_is_isolated_and_alarms_separately() {
  wake_bridge
  # The activation helper lives in mailroom.sh, so there is no optional
  # sourced helper whose absence can prevent other supervision.
  printf '#!/bin/sh\nexit 7\n' >"$T/bin/open"
  run mailroom.sh supervise
  assert_rc 0
  assert_has "$T/state/mailroom.tsv" 'activation-failed'
  assert_eq "$(notes_named mailroom-activation)" 1 "activation alarm"
  later 200
  run mailroom.sh supervise
  assert_eq "$(notes_named mailroom-bridge-down)" 1 "independent watcher-down alarm"
  assert_eq "$(notes_named mailroom-activation)" 1 "one activation alarm"
  assert_eq "$(grep -c '^== codex' "$FAKE_LOG")" 1 "accepted rearm not replayed"
}

test_codex_wake_second_watcher_generation_gets_one_rearm() {
  wake_bridge
  printf '2099-01-01T00:00:00Z 99999991\n' >"$MR/codex/.watcher/heartbeat"
  run mailroom.sh supervise
  printf '2099-01-01T00:00:00Z 99999992\n' >"$MR/codex/.watcher/heartbeat"
  run mailroom.sh supervise
  run mailroom.sh supervise
  assert_eq "$(grep -c '^== codex' "$FAKE_LOG")" 2 "one rearm per dead watcher generation"
  assert_eq "$(grep -c '^== open' "$FAKE_LOG")" 2 "same chat activation for each accepted rearm"
}


test_codex_wake_route_drift_after_queue_does_not_open_old_chat() {
  wake_lane
  mv "$T/bin/codex" "$T/bin/base-codex"
  cat >"$T/bin/codex" <<EOF
#!/bin/sh
"$T/bin/base-codex" "\$@" || exit 1
sed 's/$WID/bbbbbbbb-cccc-4ddd-8eee-ffffffffffff/' "$T/home/operators/REGISTRY.tsv" >"$T/reg"
mv "$T/reg" "$T/home/operators/REGISTRY.tsv"
EOF
  chmod +x "$T/bin/codex"
  run mailroom.sh supervise
  assert_lacks "$FAKE_LOG" '== open'
  assert_has "$T/state/mailroom.tsv" 'target-drift-or-hold'
  assert_file "$MR/codex/.watcher/fence/$WID.json"
}

test_codex_wake_unwritable_rearm_marker_refuses_and_keeps_other_supervision() {
  wake_bridge
  printf 'mailroom-claude\tMailroom\t%s\tsid-bridge\tclaude\n' "$T/user" >>"$T/home/operators/REGISTRY.tsv"
  mkdir -p "$T/state/mailroom/rearm/codex"
  FAKE_MODE=sent run mailroom.sh supervise
  assert_rc 1
  assert_has "$FAKE_LOG" 'to "Mailroom"'
  assert_lacks "$FAKE_LOG" '== codex'
  assert_eq "$(notes_named mailroom-rearm-refused-codex)" 1 "refusal has its own alarm"
  assert_has "$T/state/mailroom.tsv" 'attempt-marker-unwritable'
  FAKE_MODE=sent run mailroom.sh supervise
  assert_rc 1
  assert_eq "$(notes_named mailroom-rearm-refused-codex)" 1 "ordinary second pass is deduped"
  assert_lacks "$FAKE_LOG" '== codex'
  # Restoring the admission record path ends this refusal episode.
  rmdir "$T/state/mailroom/rearm/codex"
  run mailroom.sh supervise
  assert_rc 0
  assert_no_file "$T/state/mailroom/alarmed/rearm-refused-codex"
  assert_eq "$(grep -c '^== codex' "$FAKE_LOG")" 1 "one recovered admission"
  # A later generation with the same local failure must alarm again.
  rm "$T/state/mailroom/rearm/codex"
  mkdir "$T/state/mailroom/rearm/codex"
  printf '2099-01-01T00:00:00Z 99999992\n' >"$MR/codex/.watcher/heartbeat"
  run mailroom.sh supervise
  run mailroom.sh supervise
  assert_eq "$(notes_named mailroom-rearm-refused-codex)" 2 "one alarm for each refusal episode"
  assert_eq "$(grep -c '^== codex' "$FAKE_LOG")" 1 "refused episode sends nothing"
}

test_codex_wake_identity_repair_clears_alarm_for_a_later_episode() {
  wake_bridge
  codex_bridge_row
  run mailroom.sh supervise
  run mailroom.sh supervise
  assert_eq "$(notes_named mailroom-bridge-identity)" 1 "two ordinary refusal passes"
  awk '!seen[$0]++' "$T/home/operators/REGISTRY.tsv" >"$T/reg"
  mv "$T/reg" "$T/home/operators/REGISTRY.tsv"
  codex_up synthetic
  run mailroom.sh supervise
  assert_rc 0
  assert_no_file "$T/state/mailroom/alarmed/bridge-identity-codex"
  assert_has "$T/state/mailroom.tsv" "${TAB}recovered${TAB}codex"
  stop_live
  codex_bridge_row
  run mailroom.sh supervise
  run mailroom.sh supervise
  assert_eq "$(notes_named mailroom-bridge-identity)" 2 "later identity episode alarms once"
  assert_no_file "$FAKE_LOG"
}

test_codex_wake_old_bridge_row_keeps_health_and_relaunch_diagnostics() {
  wake_bridge
  sed 's/11111111-2222-4333-8444-555555555555.codex/11111111-2222-4333-8444-555555555555/' "$T/home/operators/REGISTRY.tsv" >"$T/reg"
  mv "$T/reg" "$T/home/operators/REGISTRY.tsv"
  codex_up synthetic
  mkdir -p "$T/state/mailroom/down"
  echo 1 >"$T/state/mailroom/down/codex"
  run mailroom.sh supervise
  assert_rc 0
  assert_has "$T/state/mailroom.tsv" "${TAB}recovered${TAB}codex"
  assert_eq "$(notes_named mailroom-bridge-identity)" 0 "healthy watcher needs no input admission"
  stop_live
  echo none >"$T/apps/com.openai.codex"
  run mailroom.sh supervise
  assert_rc 0
  assert_has "$FAKE_LOG" 'arg: com.openai.codex'
  assert_lacks "$FAKE_LOG" '== codex'
  later 300
  run mailroom.sh supervise
  assert_eq "$(notes_named mailroom-bridge-down-codex)" 1 "app-down alarm still runs"
  assert_eq "$(notes_named mailroom-bridge-identity)" 0 "no queue attempted for absent app"
}

test_codex_wake_activation_alarm_follows_each_accepted_attempt() {
  wake_bridge
  printf '#!/bin/sh\nexit 7\n' >"$T/bin/open"
  printf '2099-01-01T00:00:00Z 99999991\n' >"$MR/codex/.watcher/heartbeat"
  run mailroom.sh supervise
  run mailroom.sh supervise
  assert_eq "$(notes_named mailroom-activation)" 1 "same admission does not repeat"
  assert_no_file "$T/state/mailroom/alarmed/activation-bridge"
  printf '2099-01-01T00:00:00Z 99999992\n' >"$MR/codex/.watcher/heartbeat"
  run mailroom.sh supervise
  run mailroom.sh supervise
  assert_eq "$(notes_named mailroom-activation)" 2 "new accepted attempt gets its own alarm"
  assert_eq "$(grep -c '^== codex' "$FAKE_LOG")" 2 "one queue per generation"
}

ao_test_main "$0"
