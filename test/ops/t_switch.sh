#!/bin/sh
# shellcheck disable=SC2016,SC2034
# (SC2016: single-quoted code is passed to other shells on purpose;
#  SC2034: rc and friends are read by the harness in lib.sh.)
# t_switch.sh - operator switches as a scripted checklist, holds, the Oracle lock,
# and the nightly hygiene check.
. "$(dirname -- "$0")/lib.sh"

# home_repo DIR  Make an operator home a git repository with one commit.
home_repo() {
  git -C "$1" init -q && git -C "$1" config user.email t@example.com && git -C "$1" config user.name T &&
    printf 'x\n' >"$1/NOTES.md" && git -C "$1" add NOTES.md && git -C "$1" commit -q -m init
}
commit_handoff() {
  printf 'handoff\n' >"$T/proj/alpha/HANDOFF.md"
  git -C "$T/proj/alpha" add HANDOFF.md && git -C "$T/proj/alpha" commit -q -m handoff
}
notes_named() {
  _c=0
  for _f in "$T/home/inbox/oracle"/*"$1"*; do [ -f "$_f" ] && _c=$((_c + 1)); done
  echo "$_c"
}
st() { sed -n "s/^$1=//p" "$T/state/switch/alpha" | tail -n 1; }

test_switch_walks_every_step_and_closes_only_when_all_pass() {
  home_repo "$T/proj/alpha"
  run switch.sh switch alpha --to codex --session thread-new
  assert_rc 0
  assert_file "$T/state/switch/alpha"
  assert_has "$(ls "$T/home/inbox/alpha"/*switch-out.md)" "write a warm HANDOFF.md"
  # Nothing moves before the handoff.
  run switch.sh verify alpha
  assert_rc 1
  assert_has "$T/out" "WAIT  handoff"
  assert_has "$T/out" "WAIT  routing"
  assert_has "$T/home/operators/REGISTRY.tsv" "alpha${TAB}Alpha Op${TAB}$T/proj/alpha${TAB}sid-alpha"
  # The outgoing session commits its handoff: routing follows, with a note.
  sleep 1
  commit_handoff
  run switch.sh verify alpha
  assert_rc 1
  assert_has "$T/out" "PASS  handoff"
  assert_has "$T/out" "PASS  routing      registry updated: codex thread-new"
  assert_has "$T/home/operators/REGISTRY.tsv" "alpha${TAB}Alpha Op${TAB}$T/proj/alpha${TAB}thread-new${TAB}codex"
  # The move to the other family is recorded at once: the audit is pending.
  assert_has "$T/state/audit/alpha" "from=claude"
  assert_has "$T/state/audit/alpha" "change=1"
  tok=$(st token)
  assert_has "$(ls "$T/home/inbox/alpha"/*switch-in.md)" "switch.sh ack alpha $tok"
  assert_has "$T/out" "TODO  labels"
  assert_has "$T/out" "TODO  pins-claude  unpin the Claude session; move it to \"Inactive Operators\""
  assert_has "$T/out" "TODO  pins-codex   pin the Codex thread"
  assert_has "$T/out" "WAIT  switch-in"
  assert_has "$T/out" "WAIT  ack"
  # In-app steps are marked; a wrong token or the wrong thread is refused.
  run switch.sh mark alpha labels
  assert_rc 2
  for s in labels pins-claude pins-codex models; do run switch.sh mark alpha "$s" --evidence "readback ok"; assert_rc 0; done
  run switch.sh ack alpha wrong
  assert_rc 5
  CODEX_THREAD_ID=thread-other run switch.sh ack alpha "$tok"
  assert_rc 5
  CODEX_THREAD_ID=thread-new run switch.sh ack alpha "$tok"
  assert_rc 0
  assert_has "$T/out" "acknowledged from Codex thread thread-new"
  # The switch-in audit is still pending: not done yet.
  run switch.sh verify alpha
  assert_rc 1
  assert_has "$T/out" "WAIT  switch-in"
  assert_has "$T/out" "PASS  ack"
  # Recorded audit: every step passes and the switch closes.
  mkdir -p "$T/state/audit"
  printf 'provider=codex\nfrom=claude\nto=codex\nchange=1\nsince=2026-11-19T00:00:00Z\n' >"$T/state/audit/alpha"
  printf 'change=1\nsince=2026-11-19T00:00:00Z\nreport=audits/x.md\ncommit=abc123\nat=2026-11-19T00:00:00Z\n' >"$T/state/audit/alpha.done"
  run switch.sh verify alpha
  assert_rc 0
  assert_has "$T/out" "switch of alpha complete."
  assert_no_file "$T/state/switch/alpha"
  assert_count "$T/state/switch/done" 1
  assert_has "$(ls "$T/home/inbox/oracle"/*switched.md)" "every step passed"
}

test_switch_refusals_cold_handoff_and_same_family() {
  run switch.sh switch oracle --to codex --session t
  assert_rc 5
  run switch.sh switch alpha --to other --session t
  assert_rc 2
  run switch.sh switch alpha --to claude --session sid-alpha
  assert_rc 5
  run switch.sh switch alpha --to claude --session sid-beta
  assert_rc 5
  assert_has "$T/err" "already leads 'beta'"
  run switch.sh switch alpha --to claude --session sid-new
  assert_rc 0
  run switch.sh switch alpha --to claude --session sid-newer
  assert_rc 5
  assert_has "$T/err" "is open since"
  # The outgoing session is gone: a cold handoff needs a reason.
  run switch.sh mark alpha handoff
  assert_rc 2
  run switch.sh mark alpha handoff --cold "session lost in a restart"
  assert_rc 0
  printf 'alpha\t2099-01-01\tbusy\n' >"$T/home/operators/WATCHDOG-QUIET.tsv"
  run switch.sh verify alpha
  assert_has "$T/out" "PASS  handoff      cold: session lost in a restart"
  assert_has "$T/out" "TODO  watchdog     a quiet-list entry silences alpha"
  assert_has "$T/out" "PASS  pins-codex   no Codex side"
  assert_has "$T/out" "PASS  switch-in    same model family"
  # A note to the Oracle that quotes the token is an ack too.
  tok=$(st token)
  printf 'got it %s\n' "$tok" | sh "$SCRIPTS/inbox-put.sh" oracle ack-note >/dev/null
  rm -f "$T/home/operators/WATCHDOG-QUIET.tsv"
  for s in labels pins-claude models; do run switch.sh mark alpha "$s" --evidence "gap: test"; done
  run switch.sh verify alpha
  assert_rc 0
  assert_has "$T/out" "PASS  ack          token quoted in"
}

# switch_to_ack_step  Open a same-family switch of alpha with a cold
# handoff and every in-app step marked, so only the ack is left; sets tok.
switch_to_ack_step() {
  run switch.sh switch alpha --to claude --session sid-new
  assert_rc 0
  run switch.sh mark alpha handoff --cold "session lost in a restart"
  for s in labels pins-claude models; do run switch.sh mark alpha "$s" --evidence "gap: test"; done
  run switch.sh verify alpha
  assert_rc 1
  assert_has "$T/out" "WAIT  ack"
  tok=$(st token)
  [ -n "$tok" ] || _fail "no switch token"
}

test_ack_quoted_in_a_canonical_note_the_relay_archived() {
  switch_to_ack_step
  # The token quoted to another key, or a canonical note to the Oracle
  # without it, is no ack, even once archived.
  printf 'got it %s\n' "$tok" | "$AO_TEST_SHELL" "$SCRIPTS/inbox-put.sh" alpha "Switch reply" --from example-watch >/dev/null
  printf 'no token here\n' | "$AO_TEST_SHELL" "$SCRIPTS/inbox-put.sh" oracle "Unrelated" --from example-watch >/dev/null
  FAKE_MODE=sent run relay.sh
  assert_rc 0
  assert_count "$T/home/inbox/sent/oracle" 1
  assert_count "$T/home/inbox/sent/alpha" 1
  run switch.sh verify alpha
  assert_rc 1
  assert_has "$T/out" "WAIT  ack"
  # The reply, published canonically and archived under sent/oracle/.
  printf 'got it %s\n' "$tok" | "$AO_TEST_SHELL" "$SCRIPTS/inbox-put.sh" oracle "Switch reply" --from example-watch >"$T/cn"
  cn=$(cat "$T/cn")
  FAKE_MODE=sent run relay.sh --key oracle
  assert_rc 0
  assert_no_file "$cn"
  assert_file "$T/home/inbox/sent/oracle/${cn##*/}"
  run switch.sh verify alpha
  assert_rc 0
  assert_has "$T/out" "PASS  ack          token quoted in ${cn##*/}"
}

test_ack_quoted_in_a_legacy_note_archived_flat_still_counts() {
  switch_to_ack_step
  printf 'got it %s\n' "$tok" | "$AO_TEST_SHELL" "$SCRIPTS/inbox-put.sh" oracle ack-note >/dev/null
  FAKE_MODE=sent run relay.sh --key oracle
  assert_rc 0
  assert_count "$T/home/inbox/oracle" 0
  assert_no_file "$T/home/inbox/sent/oracle"
  run switch.sh verify alpha
  assert_rc 0
  assert_has "$T/out" "PASS  ack          token quoted in "
  assert_has "$T/out" "-oracle-"
  assert_has "$T/out" "-ack-note.md"
}

test_side_check_holds_and_the_oracle_lock() {
  run switch.sh side alpha
  assert_rc 0
  assert_eq "$(cat "$T/out")" "claude sid-alpha Alpha Op" "side"
  run switch.sh check
  assert_rc 1
  assert_has "$T/out" "ok: alpha on claude (sid-alpha)"
  assert_has "$T/out" "no Oracle lock"
  run switch.sh oracle-lock take claude --session sid-oracle
  assert_rc 0
  assert_has "$T/home/operators/ORACLE-LOCK" "holder=claude"
  run switch.sh check
  assert_rc 0
  assert_has "$T/out" "oracle: claude (sid-oracle)"
  # A hold names its owner, expiry and reason, and stops the relay for the operator.
  run switch.sh hold alpha --until 2099-01-01 --reason x
  assert_rc 2
  run switch.sh hold alpha --owner ops --until 2099-01-01
  assert_rc 2
  run switch.sh hold alpha --owner ops --until 2000-01-01 --reason x
  assert_rc 2
  run switch.sh hold alpha --owner ops --until 2099-01-01 --reason "deploy freeze"
  assert_rc 0
  run switch.sh check
  assert_has "$T/out" "hold: alpha by ops until 2099-01-01 (deploy freeze)"
  note alpha a.md x
  FAKE_MODE=sent run relay.sh
  assert_no_file "$FAKE_LOG"
  assert_count "$T/home/inbox/alpha" 1
  # Expired: not obeyed, and reported.
  printf 'owner=ops\nuntil=2000-01-01\nreason=x\n' >"$T/state/holds/alpha"
  FAKE_MODE=sent run relay.sh
  assert_has "$FAKE_LOG" 'to "Alpha Op"'
  run switch.sh check
  assert_rc 1
  assert_has "$T/out" "hold not honoured"
  run hygiene.sh
  assert_rc 1
  assert_has "$T/out" "holds: alpha is expired or lacks an owner, expiry or reason"
  run switch.sh unhold alpha
  assert_rc 0
  assert_no_file "$T/state/holds/alpha"
}

test_mailroom_pause_is_a_hold_with_an_owner() {
  profile_set relay_bridge on
  run switch.sh hold mailroom --owner ops --until 2099-01-01 --reason maintenance
  assert_rc 0
  run mailroom.sh supervise
  assert_rc 0
  assert_has "$T/err" "paused by"
  printf 'until=2099-01-01\n' >"$T/state/mailroom-pause"
  run mailroom.sh supervise
  assert_lacks "$T/err" "paused by"
}

test_hygiene_diffs_grants_against_permission_rules() {
  home_repo "$T/proj/alpha"
  mkdir -p "$T/proj/alpha/.claude"
  cat >"$T/proj/alpha/MANDATE.md" <<'EOF'
# Mandate: Alpha

## Standing grants

| Date | Grant, in the human's words | Scope | Expires |
| --- | --- | --- | --- |
| 2026-11-01 | "run the tests" | `Bash(make test:*)` | - |
| 2026-11-01 | "deploy staging" | `Bash(make deploy:*)` | - |
| 2020-01-01 | "old" | none | 2020-02-01 |

## Reports to
EOF
  printf '{"permissions":{"allow":["Bash(make test:*)","Bash(rm:*)"]}}\n' >"$T/proj/alpha/.claude/settings.local.json"
  git -C "$T/proj/alpha" add -A && git -C "$T/proj/alpha" commit -q -m mandate
  run hygiene.sh
  assert_rc 1
  assert_has "$T/out" 'permission rule `Bash(rm:*)` has no standing grant'
  assert_has "$T/out" 'standing grant `Bash(make deploy:*)` is not in the Claude permission rules'
  assert_lacks "$T/out" 'Bash(make test:*)'
  assert_has "$T/out" "a standing grant is past its expiry"
  printf 'dirty\n' >"$T/proj/alpha/scratch.txt"
  run hygiene.sh --note
  assert_has "$T/out" "uncommitted or untracked path(s)"
  assert_eq "$(notes_named hygiene)" 1 "one note"
}

test_lane_sh_is_a_deprecated_alias_of_switch_sh() {
  run lane.sh check
  rc_alias=$rc
  assert_has "$T/err" "lane.sh is deprecated"
  run switch.sh check
  assert_eq "$rc_alias" "$rc" "same exit code as switch.sh"
}

test_family_switch_matrix_separates_client_and_family() {
  # Every case has a clean existing registry/audit state; model identities are
  # deliberately opaque and cannot determine their family.
  for tuple in 'claude claude same' 'codex codex same' 'claude gemini cross' 'codex gemini cross'; do
    # shellcheck disable=SC2086 # fixed synthetic tuple fields
    set -- $tuple
    old=$1 incoming=$2 expected=$3
    printf 'key=alpha\nfamily.agy=%s\nmodel.agy=opaque-model\neffort.agy=high\n' "$incoming" >"$T/proj/alpha/operator.conf"
    printf 'oracle\tOracle\t%s\tsid-oracle\tclaude\nalpha\tAlpha Op\t%s\tsid-alpha\t%s\n' "$T/home" "$T/proj/alpha" "$old" >"$T/home/operators/REGISTRY.tsv"
    rm -f "$T/state/switch/alpha" "$T/state/audit/alpha" "$T/state/audit/alpha.done"
    run switch.sh switch alpha --to agy --session conversation-new
    assert_rc 0
    run switch.sh mark alpha handoff --cold "synthetic outgoing unavailable"
    run switch.sh mark alpha models --evidence "owner observed opaque-model high family $incoming in conversation-new"
    assert_rc 0
    run switch.sh verify alpha
    assert_rc 1
    assert_has "$T/out" "PASS  family"
    assert_has "$T/out" "registry updated: agy conversation-new"
    if [ "$expected" = same ]; then
      assert_has "$T/out" "same model family: no new audit"
      assert_no_file "$T/state/audit/alpha"
    else
      assert_has "$T/state/audit/alpha" "from=$old"
      assert_has "$T/state/audit/alpha" "to=gemini"
      assert_has "$T/out" "WAIT  switch-in"
    fi
  done
}

test_family_switch_stale_context_and_pending_audit_stay_blocked() {
  printf 'key=alpha\nfamily.agy=claude\nmodel.agy=opaque\neffort.agy=high\n' >"$T/proj/alpha/operator.conf"
  run switch.sh switch alpha --to agy --session conversation-new
  run switch.sh mark alpha handoff --cold "old session gone"
  run switch.sh mark alpha models --evidence "gap: no readback"
  assert_rc 5
  assert_has "$T/err" "cannot confirm a family"
  run switch.sh mark alpha models --evidence "owner observed exact model family and session"
  assert_rc 0
  sed 's/family.agy=claude/family.agy=gemini/' "$T/proj/alpha/operator.conf" >"$T/conf" && mv "$T/conf" "$T/proj/alpha/operator.conf"
  run switch.sh verify alpha
  assert_rc 1
  assert_has "$T/out" "missing or stale"
  assert_has "$T/out" "WAIT  routing"
  run switch.sh mark alpha models --evidence "ACK"
  assert_rc 5
  assert_has "$T/err" "context changed since switch opened"
  # A completed model mark does not remove the independent grants refusal.
  printf '# real configured grants\n' >"$T/home/operators/GRANTS.md"
  run switch.sh verify alpha
  assert_has "$T/out" "Antigravity approval-policy verification is unavailable"
}

test_family_reverse_switches_and_same_agy_family_change() {
  mkdir -p "$T/state/routine/done"
  for tuple in 'claude claude same' 'codex codex same' 'gemini claude cross' 'gemini codex cross'; do
    # shellcheck disable=SC2086 # fixed synthetic tuple fields
    set -- $tuple
    outgoing=$1 target=$2 expected=$3
    printf 'key=alpha\nfamily.agy=%s\nmodel.agy=opaque\neffort.agy=high\n' "$outgoing" >"$T/proj/alpha/operator.conf"
    printf 'oracle\tOracle\t%s\tsid-oracle\tclaude\nalpha\tAlpha Op\t%s\tconversation-old\tagy\n' "$T/home" "$T/proj/alpha" >"$T/home/operators/REGISTRY.tsv"
    printf 'done_model-readback_context=agy conversation-old %s opaque high\ndone_model-readback=1 owner evidence: exact tuple\n' "$outgoing" >"$T/state/routine/done/alpha.fixture"
    rm -f "$T/state/switch/alpha" "$T/state/audit/alpha" "$T/state/audit/alpha.done"
    run switch.sh switch alpha --to "$target" --session session-new
    assert_rc 0
    run switch.sh mark alpha handoff --cold "fixture outgoing gone"
    run switch.sh verify alpha
    assert_has "$T/out" "registry updated: $target session-new"
    if [ "$expected" = same ]; then assert_no_file "$T/state/audit/alpha"
    else assert_has "$T/state/audit/alpha" "from=gemini"; assert_has "$T/state/audit/alpha" "to=$target"; fi
  done
  # Same client, different family still takes the existing new-session audit.
  rm -f "$T/state/switch/alpha" "$T/state/audit/alpha" "$T/state/audit/alpha.done"
  printf 'alpha\tAlpha Op\t%s\tconversation-old\tagy\n' "$T/proj/alpha" >"$T/home/operators/REGISTRY.tsv"
  printf 'key=alpha\nfamily.agy=claude\nmodel.agy=opaque\neffort.agy=high\n' >"$T/proj/alpha/operator.conf"
  printf 'done_model-readback_context=agy conversation-old claude opaque high\ndone_model-readback=1 owner evidence: exact tuple\n' >"$T/state/routine/done/alpha.fixture"
  run operator.sh model alpha --client agy --family gemini --model opaque-new --effort high --words "choose a different family in a new conversation"
  assert_rc 1
  run switch.sh switch alpha --to agy --session conversation-new
  assert_rc 0
  assert_has "$T/state/switch/alpha" "from_context=agy conversation-old claude opaque high"
  run switch.sh mark alpha handoff --cold "old conversation stopped"
  run switch.sh mark alpha models --evidence "owner observed gemini opaque-new high in conversation-new"
  run switch.sh verify alpha
  assert_has "$T/state/audit/alpha" "from=claude"
  assert_has "$T/state/audit/alpha" "to=gemini"
  assert_has "$T/out" "WAIT  switch-in"
}

test_family_same_family_switch_preserves_existing_pending_audit() {
  mkdir -p "$T/state/audit"
  printf 'provider=claude\nfrom=codex\nto=claude\nchange=7\nsince=2026-11-19T00:00:00Z\n' >"$T/state/audit/alpha"
  cp "$T/state/audit/alpha" "$T/audit-before"
  printf 'key=alpha\nfamily.agy=claude\nmodel.agy=opaque\neffort.agy=high\n' >"$T/proj/alpha/operator.conf"
  run switch.sh switch alpha --to agy --session conversation-new
  assert_rc 0
  run switch.sh mark alpha handoff --cold "old conversation unavailable"
  run switch.sh mark alpha models --evidence "owner observed claude opaque high in conversation-new"
  run switch.sh verify alpha
  assert_rc 1
  assert_has "$T/out" "registry updated: agy conversation-new"
  assert_has "$T/out" "WAIT  switch-in"
  cmp -s "$T/audit-before" "$T/state/audit/alpha" || _fail "same-family move replaced pending audit"
}

test_family_switch_blocks_new_family_while_pending_audit_targets_other() {
  mkdir -p "$T/state/audit"
  # 1) Unfinished claude -> codex audit blocks Codex -> AGY/Claude.
  printf 'oracle\tOracle\t%s\tsid-oracle\tclaude\nalpha\tAlpha Op\t%s\tsid-codex\tcodex\n' "$T/home" "$T/proj/alpha" >"$T/home/operators/REGISTRY.tsv"
  printf 'provider=codex\nfrom=claude\nto=codex\nchange=7\nsince=2026-11-19T00:00:00Z\n' >"$T/state/audit/alpha"
  printf 'key=alpha\nfamily.agy=claude\nmodel.agy=opaque\neffort.agy=high\n' >"$T/proj/alpha/operator.conf"
  cp "$T/home/operators/REGISTRY.tsv" "$T/reg-before"
  cp "$T/state/audit/alpha" "$T/audit-before"
  run switch.sh switch alpha --to agy --session conversation-claude
  assert_rc 5
  assert_has "$T/err" "pending switch-in audit (claude -> codex) targets codex, not claude"
  assert_no_file "$T/state/switch/alpha"
  assert_no_file "$T/home/inbox/alpha"
  cmp -s "$T/reg-before" "$T/home/operators/REGISTRY.tsv" || _fail "refused switch changed registry"
  cmp -s "$T/audit-before" "$T/state/audit/alpha" || _fail "refused switch changed pending audit"
  # Same guard in verify when a switch was already open before the audit became pending.
  rm -f "$T/state/audit/alpha"
  run switch.sh switch alpha --to agy --session conversation-claude
  assert_rc 0
  run switch.sh mark alpha handoff --cold "synthetic outgoing unavailable"
  run switch.sh mark alpha models --evidence "owner observed claude opaque high in conversation-claude"
  assert_rc 0
  cp "$T/audit-before" "$T/state/audit/alpha"
  run switch.sh verify alpha
  assert_rc 1
  assert_has "$T/out" "WAIT  audit"
  assert_has "$T/out" "targets codex, not claude"
  assert_has "$T/out" "WAIT  routing"
  assert_lacks "$T/out" "registry updated"
  cmp -s "$T/reg-before" "$T/home/operators/REGISTRY.tsv" || _fail "verify published mismatched family route"
  cmp -s "$T/audit-before" "$T/state/audit/alpha" || _fail "verify altered pending audit"
  # Resolving the existing audit unblocks publishing the new family move.
  printf 'change=7\nsince=2026-11-19T00:00:00Z\nreport=audits/x.md\ncommit=abc123\nat=2026-11-19T00:00:00Z\n' >"$T/state/audit/alpha.done"
  run switch.sh verify alpha
  assert_rc 1
  assert_has "$T/out" "PASS  routing      registry updated: agy conversation-claude"
  assert_has "$T/state/audit/alpha" "from=codex"
  assert_has "$T/state/audit/alpha" "to=claude"
  assert_has "$T/state/audit/alpha" "change=8"
  assert_has "$T/out" "WAIT  switch-in"
  # 2) Symmetric: unfinished codex -> claude audit blocks Claude -> AGY/Codex (and legacy Codex).
  rm -rf "$T/state/switch/alpha" "$T/state/audit/alpha" "$T/state/audit/alpha.done" "$T/home/inbox/alpha"
  printf 'oracle\tOracle\t%s\tsid-oracle\tclaude\nalpha\tAlpha Op\t%s\tsid-claude\tclaude\n' "$T/home" "$T/proj/alpha" >"$T/home/operators/REGISTRY.tsv"
  printf 'provider=claude\nfrom=codex\nto=claude\nchange=7\nsince=2026-11-19T00:00:00Z\n' >"$T/state/audit/alpha"
  printf 'key=alpha\nfamily.agy=codex\nmodel.agy=opaque\neffort.agy=high\n' >"$T/proj/alpha/operator.conf"
  cp "$T/home/operators/REGISTRY.tsv" "$T/reg-before"
  cp "$T/state/audit/alpha" "$T/audit-before"
  run switch.sh switch alpha --to agy --session conversation-codex
  assert_rc 5
  assert_has "$T/err" "pending switch-in audit (codex -> claude) targets claude, not codex"
  assert_no_file "$T/state/switch/alpha"
  cmp -s "$T/reg-before" "$T/home/operators/REGISTRY.tsv" || _fail "symmetric refused switch changed registry"
  cmp -s "$T/audit-before" "$T/state/audit/alpha" || _fail "symmetric refused switch changed pending audit"
  run switch.sh switch alpha --to codex --session thread-codex
  assert_rc 5
  assert_has "$T/err" "targets claude, not codex"
  assert_no_file "$T/state/switch/alpha"
  rm -f "$T/state/audit/alpha"
  run switch.sh switch alpha --to agy --session conversation-codex
  assert_rc 0
  run switch.sh mark alpha handoff --cold "synthetic outgoing unavailable"
  run switch.sh mark alpha models --evidence "owner observed codex opaque high in conversation-codex"
  assert_rc 0
  cp "$T/audit-before" "$T/state/audit/alpha"
  run switch.sh verify alpha
  assert_rc 1
  assert_has "$T/out" "WAIT  audit"
  assert_has "$T/out" "targets claude, not codex"
  assert_has "$T/out" "WAIT  routing"
  assert_lacks "$T/out" "registry updated"
  cmp -s "$T/reg-before" "$T/home/operators/REGISTRY.tsv" || _fail "symmetric verify published mismatched family route"
  cmp -s "$T/audit-before" "$T/state/audit/alpha" || _fail "symmetric verify altered pending audit"
}

test_family_switch_respects_held_lease_and_refuses_unknown_client() {
  home_repo "$T/proj/alpha"
  printf 'key=alpha\nfamily.agy=gemini\nmodel.agy=opaque\neffort.agy=high\n' >"$T/proj/alpha/operator.conf"
  run lease.sh --home "$T/proj/alpha" init
  run lease.sh --home "$T/proj/alpha" acquire --provider claude --session "Alpha Op" --session-id sid-alpha
  assert_rc 0
  run switch.sh switch alpha --to gemini --session conversation-new
  assert_rc 2
  assert_no_file "$T/state/switch/alpha"
  run switch.sh switch alpha --to agy --session conversation-new
  assert_rc 0
  run switch.sh mark alpha handoff --cold "synthetic test"
  run switch.sh mark alpha models --evidence "owner observed gemini opaque high in conversation-new"
  run switch.sh verify alpha
  assert_rc 1
  assert_has "$T/out" "WAIT  holder"
  assert_has "$T/out" "WAIT  routing"
  assert_has "$T/home/operators/REGISTRY.tsv" "alpha${TAB}Alpha Op${TAB}$T/proj/alpha${TAB}sid-alpha"
}

ao_test_main "$0"
