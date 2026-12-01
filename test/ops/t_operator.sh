#!/bin/sh
# shellcheck disable=SC2016,SC2034
# (SC2016: single-quoted code is passed to other shells on purpose;
#  SC2034: rc and friends are read by the harness in lib.sh.)
# t_operator.sh - the pre-baked operator routines: create (models decided
# once, at creation), archive (worktrees to verified local bundles), the
# owner-only model change, session ids, and Codex thread recovery.
. "$(dirname -- "$0")/lib.sh"

reg() { cat "$T/home/operators/REGISTRY.tsv"; }

test_create_decides_models_once_and_walks_the_checklist() {
  run operator.sh --yes create web --name "Web Op" --client codex --embedded \
    --model-claude big-c --effort-claude high --model-codex big-x --effort-codex medium
  assert_rc 1
  conf=$T/home/operators/web/operator.conf
  assert_has "$conf" "model.codex=big-x"
  assert_has "$conf" "effort.codex=medium"
  assert_has "$conf" "model.claude=big-c"
  assert_has "$T/out" "PASS  home"
  assert_has "$T/out" "PASS  models        codex: big-x, effort medium"
  assert_has "$T/out" "TODO  session       create the codex session in $T/home/operators/web with model big-x and effort medium chosen at creation"
  assert_has "$T/out" "TODO  mandate"
  # One session per row; a free id is recorded.
  run operator.sh session web sid-alpha
  assert_rc 5
  run operator.sh session web thread-web
  assert_rc 0
  reg | grep -q "^web${TAB}Web Op${TAB}.*${TAB}thread-web${TAB}codex\$" || _fail "session not recorded"
  run operator.sh mark web title
  run operator.sh mark web pin
  sed 's/^What the human wants.*/Ship the web app./' "$T/home/operators/web/MANDATE.md" >"$T/m" && mv "$T/m" "$T/home/operators/web/MANDATE.md"
  run operator.sh verify web
  assert_rc 0
  assert_has "$T/out" "create of web complete."
  assert_no_file "$T/state/routine/web"
  # A second create of the same key does not open another routine.
  run operator.sh --yes create web --model-claude a --effort-claude b --model-codex c --effort-codex d
  assert_lacks "$T/out" "of web (opened"
}

test_create_without_a_model_decision_is_refused() {
  run operator.sh --yes create web --embedded --model-claude big-c --effort-claude high
  assert_rc 2
  assert_has "$T/err" "Codex model"
  assert_no_file "$T/home/operators/web"
}

test_model_change_needs_the_owners_words_and_never_the_operator_itself() {
  run operator.sh model alpha --client claude --model m2
  assert_rc 5
  assert_has "$T/err" "owner's decision"
  (cd "$T/proj/alpha" && CLAUDECODE=1 && export CLAUDECODE && run operator.sh model alpha --client claude --model m2 --words "use m2" && exit "$rc")
  rc=$?
  assert_rc 5
  run operator.sh model alpha --client claude --model m2 --effort high --words "use m2 for alpha from today"
  assert_rc 1
  assert_has "$T/proj/alpha/operator.conf" "model.claude=m2"
  assert_has "$T/home/JOURNAL.md" '"use m2 for alpha from today" (operator.sh model)'
  assert_has "$T/out" "TODO  apply"
  assert_has "$T/out" "never by a message to the thread"
  run operator.sh mark alpha apply
  run operator.sh verify alpha
  assert_rc 0
  # A change for the parked client passes by itself.
  run operator.sh model alpha --client codex --model x2 --words "codex side: x2"
  assert_rc 0
  assert_has "$T/out" "PASS  apply         codex is not the active side"
}

test_archive_bundles_worktrees_and_retires_the_row_last() {
  profile_set work_root "$T/src"
  mkdir -p "$T/src/app" && git -C "$T/src/app" init -q && git -C "$T/src/app" config user.email t@example.com &&
    git -C "$T/src/app" config user.name T && git -C "$T/src/app" commit -q --allow-empty -m init
  wt=$T/src/.worktrees/alpha/app
  git -C "$T/src/app" worktree add -q -b alpha/main "$wt" && git -C "$wt" commit -q --allow-empty -m "alpha work"
  head=$(git -C "$wt" rev-parse HEAD)
  run operator.sh --yes archive alpha
  assert_rc 1
  assert_has "$(ls "$T/home/inbox/alpha"/*archive.md)" "write a warm HANDOFF.md"
  assert_has "$T/out" "WAIT  handoff"
  assert_has "$T/out" "WAIT  registry"
  run operator.sh mark alpha handoff
  assert_rc 2
  run operator.sh mark alpha handoff --cold "session gone"
  # Uncommitted work stops it; nothing is removed.
  printf 'x\n' >"$wt/dirty.txt"
  run operator.sh verify alpha
  assert_rc 1
  assert_has "$T/out" "has uncommitted work"
  assert_file "$wt/dirty.txt"
  rm "$wt/dirty.txt"
  run operator.sh verify alpha
  assert_rc 1
  b=$(ls "$T/archive/alpha"/app-*.bundle)
  assert_file "$b"
  git bundle list-heads "$b" | grep -q "^$head refs/heads/alpha/main\$" || _fail "bundle lacks alpha/main at $head"
  assert_no_file "$wt"
  git -C "$T/src/app" show-ref --verify --quiet refs/heads/alpha/main && _fail "branch alpha/main not removed"
  assert_has "$T/out" "PASS  worktrees"
  assert_has "$T/out" "TODO  sidebar"
  assert_has "$T/out" "Inactive Operators"
  reg | grep -q "^alpha${TAB}" || _fail "row retired before the last step"
  run operator.sh mark alpha sidebar
  run operator.sh verify alpha
  assert_rc 0
  reg | grep -q "^#archived${TAB}.*${TAB}alpha${TAB}Alpha Op" || _fail "row not commented out"
  assert_has "$T/proj/alpha/operator.conf" "archived="
  run switch.sh check
  assert_lacks "$T/out" "alpha"
}

test_archive_keeps_a_detached_head_in_the_bundle() {
  profile_set work_root "$T/src"
  mkdir -p "$T/src/app" && git -C "$T/src/app" init -q && git -C "$T/src/app" config user.email t@example.com &&
    git -C "$T/src/app" config user.name T && git -C "$T/src/app" commit -q --allow-empty -m init
  wt=$T/src/.worktrees/alpha/app
  git -C "$T/src/app" worktree add -q -b alpha/main "$wt" && git -C "$wt" checkout -q --detach &&
    git -C "$wt" commit -q --allow-empty -m "unique detached work"
  head=$(git -C "$wt" rev-parse HEAD)
  run operator.sh --yes archive alpha
  run operator.sh mark alpha handoff --cold "gone"
  # Ignored files are in no bundle: the human decides, nothing is removed.
  printf 'build/\n' >>"$T/src/app/.git/info/exclude"
  mkdir -p "$wt/build" && printf 'unique\n' >"$wt/build/out.txt"
  run operator.sh verify alpha
  assert_rc 1
  assert_has "$T/out" "ignored path(s)"
  assert_file "$wt/build/out.txt"
  rm -rf "$wt/build"
  run operator.sh verify alpha
  assert_no_file "$wt"
  b=$(ls "$T/archive/alpha"/app-*.bundle)
  git bundle list-heads "$b" | grep -q "^$head refs/heads/alpha/archived-head-" || _fail "the detached HEAD is not in the bundle"
  git -C "$T/src/app" branch --list 'alpha/*' | grep -q . && _fail "archive branches left behind"
}

# ------------------------------------------------------------ thread recovery

rollout() {
  mkdir -p "$T/codex/sessions/2026/11/19"
  ROLLOUT=$T/codex/sessions/2026/11/19/rollout-2026-11-19T00-00-00-$1.jsonl
  printf '{"type":"session_meta"}\n' >>"$ROLLOUT"
}
turn_complete() { printf '{"type":"event_msg","payload":{"type":"task_complete"}}\n' >>"$ROLLOUT"; }
row() { # RING STATUS AGE
  mkdir -p "$MR/codex/delivered"
  _e=$(($(date +%s) - $3))
  printf '2026-11-19T00:00:00Z\t%s\t%s\tt1-native\tsteer\t%s\t10\t-\n' "$_e" "$1" "$2" >>"$MR/codex/delivered/log.tsv"
}
gamma() {
  profile_set relay_bridge on
  MR=$T/home/inbox/.mailroom
  printf 'gamma\tGamma Op\t%s\tthread-gamma\tcodex\n' "$T/proj/beta" >>"$T/home/operators/REGISTRY.tsv"
  printf 'model.codex=big-x\neffort.codex=high\n' >"$T/proj/beta/operator.conf"
  rollout thread-gamma
}

test_an_unresponsive_thread_is_detected_and_revived() {
  gamma
  row thread-gamma--gamma-1--steer.md unknown 300
  row thread-other--o-1--steer.md ok 250
  row thread-gamma--gamma-2--steer.md unknown 200
  run mailroom.sh supervise
  assert_file "$T/state/mailroom/unhealthy/thread-gamma"
  assert_file "$T/state/routine/gamma"
  ls "$T/home/inbox/oracle"/*mailroom-thread-gamma* >/dev/null 2>&1 || _fail "no thread alarm"
  assert_has "$FAKE_LOG" "arg: queue"
  assert_has "$FAKE_LOG" "arg: thread-gamma"
  assert_has "$FAKE_LOG" "Recovery check"
  # Once only: the next pass opens nothing new and sends no second no-op.
  n=$(grep -c 'arg: queue' "$FAKE_LOG")
  run mailroom.sh supervise
  assert_eq "$(grep -c 'arg: queue' "$FAKE_LOG")" "$n" "one queued no-op"
  # The thread answers: the routine closes and the mark clears.
  turn_complete
  run operator.sh verify gamma
  assert_rc 0
  assert_has "$T/out" "PASS  revive-queue  the thread answered"
  assert_has "$T/out" "recover of gamma complete."
  assert_no_file "$T/state/mailroom/unhealthy/thread-gamma"
  assert_has "$MR/codex/delivered/log.tsv" "${TAB}none${TAB}resolve${TAB}ok${TAB}0${TAB}revived"
  run mailroom.sh supervise
  assert_no_file "$T/state/mailroom/unhealthy/thread-gamma"
  assert_no_file "$T/state/routine/gamma"
}

test_a_dead_thread_is_replaced_and_the_operator_switched() {
  gamma
  run operator.sh recover gamma
  assert_rc 1
  assert_has "$T/out" "WAIT  revive-queue"
  # No answer within 3 minutes; the native path needs an armed watcher.
  AO_NOW=$(($(date +%s) + 200))
  export AO_NOW
  run operator.sh verify gamma
  assert_rc 1
  assert_has "$T/out" "FAIL  revive-queue  no turn-complete event"
  assert_has "$T/out" "FAIL  revive-native the Codex watcher is not armed"
  assert_has "$T/out" "TODO  replace       in the Codex app, create a new thread in $T/proj/beta titled \"Gamma Op\" with model big-x and effort high chosen at creation"
  ls "$T/home/inbox/oracle"/*recover-gamma* >/dev/null 2>&1 || _fail "no replace request to the Oracle"
  run operator.sh recover gamma --replaced thread-gamma
  assert_rc 2
  run operator.sh recover gamma --replaced thread-new
  assert_rc 1
  assert_has "$T/out" "PASS  replace       new thread thread-new"
  assert_has "$T/out" "WAIT  switch        finish the switch: switch.sh verify gamma"
  assert_has "$T/state/switch/gamma" "to_sid=thread-new"
  assert_has "$T/state/switch/gamma" "done_handoff="
  run operator.sh mark gamma archive-old
  # The switch finishes (its own tests walk every step).
  mv "$T/state/switch/gamma" "$T/state/gamma.closed"
  run operator.sh session gamma thread-new
  run operator.sh verify gamma
  assert_rc 0
  assert_has "$T/out" "PASS  switch        registry names thread-new"
}

test_agy_creation_records_only_explicit_model_choice_and_needs_owner_evidence() {
  run operator.sh --yes create studio --client agy --embedded \
    --model-agy chosen-model --effort-agy high --family-agy gemini
  assert_rc 1
  conf=$T/home/operators/studio/operator.conf
  assert_has "$conf" "model.agy=chosen-model"
  assert_lacks "$conf" "model.claude="
  assert_lacks "$conf" "model.codex="
  printf 'agy.project=example-project\nagy.conversation=conversation-studio\nagy.workspace=%s\nagy.mailbox=mailbox\n' "$T/workspace" >>"$conf"
  run check.sh home "$T/home/operators/studio"
  assert_rc 0
  run operator.sh verify studio
  assert_rc 1
  assert_has "$T/out" "native model readback unavailable"
  assert_has "$T/out" "TODO  model-readback"
  assert_has "$T/out" "TODO  agy-binding"
  run operator.sh mark studio model-readback
  assert_rc 2
  run operator.sh mark studio model-readback --evidence "owner observed chosen-model, high, exact conversation"
  assert_rc 5
  assert_has "$T/err" "record the exact Antigravity conversation"
  # The initial fixture is a recorded exact recipient; changing it invalidates
  # the old owner's model observation, even when the client is unchanged.
  sed "s/pending${TAB}agy/conversation-studio${TAB}agy/" "$T/home/operators/REGISTRY.tsv" >"$T/reg"
  mv "$T/reg" "$T/home/operators/REGISTRY.tsv"
  run operator.sh mark studio model-readback --evidence "owner observed chosen-model, high, conversation-studio"
  assert_rc 0
  run operator.sh verify studio
  assert_rc 1
  assert_has "$T/out" "PASS  model-readback"
  assert_has "$T/out" "TODO  agy-binding"
  sed 's/conversation-studio/conversation-other/' "$T/home/operators/REGISTRY.tsv" >"$T/reg"
  mv "$T/reg" "$T/home/operators/REGISTRY.tsv"
  run operator.sh verify studio
  assert_rc 1
  assert_has "$T/out" "TODO  model-readback"
}

test_agy_creation_without_known_model_creates_no_home() {
  run operator.sh --yes create studio --client agy --embedded
  assert_rc 2
  assert_has "$T/err" "Antigravity model"
  assert_no_file "$T/home/operators/studio"
}

test_agy_active_client_assignment_requires_switch_and_preserves_same_client() {
  run operator.sh session alpha sid-alpha-new --client claude
  assert_rc 0
  run operator.sh session alpha conversation-new --client agy
  assert_rc 5
  assert_has "$T/err" "use switch.sh switch for an active operator's client change"
  assert_has "$T/home/operators/REGISTRY.tsv" "sid-alpha-new${TAB}claude"
  # The outgoing AGY side cannot bypass the family audit by recording Codex.
  printf 'studio\tStudio\t%s\tconversation-studio\tagy\n' "$T/proj/beta" >>"$T/home/operators/REGISTRY.tsv"
  run operator.sh session studio thread-new --client codex
  assert_rc 5
  assert_has "$T/err" "use switch.sh switch for an active operator's client change"
  assert_has "$T/home/operators/REGISTRY.tsv" "conversation-studio${TAB}agy"
}

test_agy_create_cannot_change_a_previously_recorded_model() {
  printf 'key=alpha\nmodel.agy=original-model\neffort.agy=high\n' >"$T/proj/alpha/operator.conf"
  cp "$T/proj/alpha/operator.conf" "$T/conf-before"
  run operator.sh --yes create alpha --home "$T/proj/alpha" --client agy \
    --model-agy changed-model --effort-agy high --family-agy gemini
  assert_rc 5
  assert_has "$T/err" "recorded Antigravity model/effort differs"
  cmp -s "$T/conf-before" "$T/proj/alpha/operator.conf" || _fail "create rewrote an existing model"
  assert_no_file "$T/state/routine/alpha"
}

test_family_owner_model_choice_requires_family_and_new_session() {
  printf 'key=alpha\nfamily.agy=claude\nmodel.agy=opaque-a\neffort.agy=high\n' >"$T/proj/alpha/operator.conf"
  run operator.sh model alpha --client agy --model opaque-b --effort high --words "choose this model"
  assert_rc 2
  assert_has "$T/err" "requires --family"
  run operator.sh model alpha --client agy --model opaque-b --family agy --words "choose this model"
  assert_rc 2
  sed "s/sid-alpha$/conversation-alpha${TAB}agy/" "$T/home/operators/REGISTRY.tsv" >"$T/reg" && mv "$T/reg" "$T/home/operators/REGISTRY.tsv"
  run operator.sh model alpha --client agy --model opaque-b --effort high --family gemini --words "select opaque-b on the Google family"
  assert_rc 1
  assert_has "$T/proj/alpha/operator.conf" "family.agy=gemini"
  assert_has "$T/home/JOURNAL.md" "owner-confirmed family gemini"
  assert_has "$T/out" "a family change needs a new model-known conversation"
  run operator.sh mark alpha apply --evidence "model ACK"
  assert_rc 0
  run operator.sh verify alpha
  assert_rc 1
  assert_has "$T/out" "a family change needs a new model-known conversation"
  # A new registry id and matching model observation are insufficient when
  # the actual completed switch/audit receipt is missing.
  sed 's/conversation-alpha/conversation-new/' "$T/home/operators/REGISTRY.tsv" >"$T/reg" && mv "$T/reg" "$T/home/operators/REGISTRY.tsv"
  run operator.sh mark alpha model-readback --evidence "owner observed gemini opaque-b high in conversation-new"
  assert_rc 0
  run operator.sh verify alpha
  assert_rc 1
  assert_has "$T/out" "cannot replace its completed receipt"
  assert_file "$T/state/routine/alpha"
}

test_r1_old_conversation_cannot_mark_changed_family_readback() {
  printf 'key=alpha\nfamily.agy=claude\nmodel.agy=opaque-old\neffort.agy=high\n' >"$T/proj/alpha/operator.conf"
  sed "s/sid-alpha$/conversation-old${TAB}agy/" "$T/home/operators/REGISTRY.tsv" >"$T/reg" && mv "$T/reg" "$T/home/operators/REGISTRY.tsv"
  mkdir -p "$T/state/routine/done"
  printf 'done_model-readback_context=agy conversation-old claude opaque-old high\ndone_model-readback=1 owner evidence: old exact tuple\n' >"$T/state/routine/done/alpha.fixture"
  run operator.sh model alpha --client agy --family gemini --model opaque-new --effort high --words "choose the new family in a new conversation"
  assert_rc 1
  cp "$T/state/routine/alpha" "$T/routine-before"
  run operator.sh mark alpha model-readback --evidence "ACK from the old conversation"
  assert_rc 5
  assert_has "$T/err" "family change requires model evidence from a new conversation"
  cmp -s "$T/routine-before" "$T/state/routine/alpha" || _fail "refused old conversation wrote new model evidence"
  "$AO_TEST_SHELL" -c 'AO_SCRIPTS=$1; . "$1/lib/core.sh"; . "$1/lib/registry.sh"; ao_load; ao_operator_resolve alpha Alpha "$2" conversation-old agy; printf "%s\n" "$OP_FAMILY"' sh "$SCRIPTS" "$T/proj/alpha" >"$T/resolved"
  assert_lacks "$T/resolved" gemini
  run lease.sh --home "$T/proj/alpha" acquire --provider agy --session Alpha --session-id conversation-old
  assert_rc 5
  assert_no_file "$T/proj/alpha/.operator/lease"
}

r1_bind_home() {
  mkdir -p "$1/mailbox/inbox" "$1/mailbox/outbox"
  printf 'key=%s\nagy.project=fixture-project\nfamily.agy=gemini\nmodel.agy=opaque\neffort.agy=high\n' "$2" >"$1/operator.conf"
}

test_r1_session_grants_gate_covers_pending_oracle_and_bridge() {
  r1_bind_home "$T/proj/alpha" alpha
  r1_bind_home "$T/home" oracle
  r1_bind_home "$T/proj/beta" mailroom-agy
  printf 'mailroom-agy\tMailroom\t%s\tpending\tagy\n' "$T/proj/beta" >>"$T/home/operators/REGISTRY.tsv"
  profile_set grants_file "$T/configured-grants.md"
  printf '# configured owner grants\n' >"$T/configured-grants.md"
  mkdir -p "$T/state/routine/done"
  for tuple in 'alpha pending' 'alpha -' 'oracle pending' 'mailroom-agy pending'; do
    # shellcheck disable=SC2086 # fixed synthetic key/session fields
    set -- $tuple
    key=$1 old=$2
    awk -F'\t' -v OFS='\t' -v k="$key" -v s="$old" '$1 == k { $4 = s } { print }' "$T/home/operators/REGISTRY.tsv" >"$T/reg" && mv "$T/reg" "$T/home/operators/REGISTRY.tsv"
    cp "$T/home/operators/REGISTRY.tsv" "$T/registry-before"
    printf 'done_model-readback_context=agy conversation-%s gemini opaque high\ndone_model-readback=1 owner evidence: exact tuple\n' "$key" >"$T/state/routine/done/$key.fixture"
    run operator.sh session "$key" "conversation-$key" --client agy
    assert_rc 5
    assert_has "$T/err" "Antigravity approval-policy verification is unavailable"
    cmp -s "$T/registry-before" "$T/home/operators/REGISTRY.tsv" || _fail "grants refusal changed $key registry row"
  done
}

test_r1_grants_free_initial_sessions_remain_allowed() {
  r1_bind_home "$T/proj/alpha" alpha
  r1_bind_home "$T/home" oracle
  r1_bind_home "$T/proj/beta" mailroom-agy
  printf 'mailroom-agy\tMailroom\t%s\tpending\tagy\n' "$T/proj/beta" >>"$T/home/operators/REGISTRY.tsv"
  for key in alpha oracle mailroom-agy; do
    awk -F'\t' -v OFS='\t' -v k="$key" '$1 == k { $4 = "pending" } { print }' "$T/home/operators/REGISTRY.tsv" >"$T/reg" && mv "$T/reg" "$T/home/operators/REGISTRY.tsv"
    run operator.sh session "$key" "conversation-$key" --client agy
    assert_rc 0
    assert_has "$T/home/operators/REGISTRY.tsv" "conversation-$key${TAB}agy"
  done
}

ao_test_main "$0"
