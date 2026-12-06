#!/bin/sh
# shellcheck disable=SC2034
# t_grants.sh - grants file, Claude and Codex renderers, three-state check,
# accept and the switch gate. Fakes only: a fixture settings file and a fake
# Codex CLI (fakes/fake-codex-grants); no real client config is touched.
. "$(dirname -- "$0")/lib.sh"

gsetup() {
  cp "$TESTS_DIR/fixtures/GRANTS.example.md" "$T/home/operators/GRANTS.md"
  profile_set grants_codex_bin "$TESTS_DIR/fakes/fake-codex-grants"
  mkdir -p "$T/claude"
  printf '{\n  "model": "x",\n  "autoMode": {\n    "allow": [\n      "Unrelated rule kept as is"\n    ]\n  }\n}\n' \
    >"$T/claude/settings.json"
}
settings() { cat "$T/claude/settings.json"; }
policy_sha() { sed -n 's/.*policy_sha256=\([0-9a-f]*\).*/\1/p' "$1"; }

test_validate_accepts_the_example_and_names_every_grant() {
  gsetup
  run grants.sh validate
  assert_rc 0
  assert_has "$T/out" "own-merges, cheap-calls, notes-only"
}

test_validate_refuses_a_quote_that_is_not_verbatim() {
  gsetup
  sed -i.bak '/^- words:/s/and tell me after\./and tell me later./' "$T/home/operators/GRANTS.md"
  run grants.sh validate
  assert_rc 2
  assert_has "$T/err" "quote not verbatim in the Claude text"
}

test_validate_refuses_an_unknown_actor() {
  gsetup
  sed -i.bak 's/^- actors: operators$/- actors: gamma/' "$T/home/operators/GRANTS.md"
  run grants.sh validate
  assert_rc 2
  assert_has "$T/err" "actor 'gamma' is not operators, oracle or a registry key"
}

test_validate_refuses_a_grant_without_an_expiry() {
  gsetup
  awk '!d && /^- expires: never$/ { d = 1; next } { print }' "$T/home/operators/GRANTS.md" >"$T/g" &&
    mv "$T/g" "$T/home/operators/GRANTS.md"
  run grants.sh validate
  assert_rc 2
  assert_has "$T/err" "grant own-merges: expires: must be YYYY-MM-DD or never"
}

test_render_claude_tags_entries_and_keeps_everything_else() {
  gsetup
  run grants.sh render-claude
  assert_rc 0
  assert_has "$T/out" "claude: added own-merges"
  assert_has "$T/claude/settings.json" '"Unrelated rule kept as is"'
  assert_has "$T/claude/settings.json" '[grant:own-merges]'
  assert_has "$T/claude/settings.json" '[grant:notes-only]'
  assert_has "$T/claude/settings.json" '"model": "x"'
  [ "$(find "$T/claude" -name 'settings.json.bak-*-grants' | wc -l | tr -d ' ')" = 1 ] || _fail "one backup"
  run grants.sh render-claude
  assert_rc 0
  assert_has "$T/out" "rendered, no change (3 managed entries"
}

test_render_claude_refuses_an_edited_untagged_copy() {
  gsetup
  printf '{"autoMode": {"allow": ["Own Reviewed Merges (edited by hand): anything goes"]}}\n' >"$T/claude/settings.json"
  cp "$T/claude/settings.json" "$T/before"
  run grants.sh render-claude
  assert_rc 1
  assert_has "$T/err" "untagged entry 'Own Reviewed Merges' differs from grant own-merges"
  cmp -s "$T/before" "$T/claude/settings.json" || _fail "settings changed"
}

test_render_claude_removes_an_expired_grant() {
  gsetup
  run grants.sh render-claude
  sed -i.bak 's/^- expires: 2099-12-31$/- expires: 2020-01-01/' "$T/home/operators/GRANTS.md"
  run grants.sh check --side claude --no-resolve
  assert_rc 1
  assert_has "$T/out" "cheap-calls expired on 2020-01-01"
  run grants.sh render-claude
  assert_rc 0
  assert_has "$T/out" "removed cheap-calls (expired)"
  assert_lacks "$T/claude/settings.json" '[grant:cheap-calls]'
}

test_render_codex_writes_baseline_then_clauses_per_actor() {
  gsetup
  printf 'model = "m"\n\n[projects."/x"]\ntrust_level = "trusted"\n' >"$T/proj/alpha/.codex-pre"
  mkdir -p "$T/proj/alpha/.codex"
  mv "$T/proj/alpha/.codex-pre" "$T/proj/alpha/.codex/config.toml"
  run grants.sh render-codex --all
  assert_rc 0
  assert_has "$T/out" "codex alpha:"
  assert_has "$T/out" "written and resolved"
  a=$T/proj/alpha/.codex/config.toml b=$T/proj/beta/.codex/config.toml o=$T/home/.codex/config.toml
  assert_has "$a" 'model = "m"'
  assert_has "$a" 'trust_level = "trusted"'
  assert_has "$a" "Example reviewer policy (fictional, for tests)."
  assert_has "$a" "### Grant \`own-merges\`: Own Reviewed Merges"
  assert_has "$a" "### Grant \`cheap-calls\`"
  assert_has "$a" "- Production deploys."
  assert_lacks "$a" "Merging the release branch"
  assert_has "$b" "Merging the release branch"
  # cheap-calls includes own-merges' list, but never a [no-include] bullet
  assert_has "$o" "### Grant \`cheap-calls\`"
  assert_lacks "$o" "own-merges"
  assert_lacks "$o" "Repositories the operator does not own"
  assert_lacks "$o" "Oracle Notes"
  run grants.sh check --side codex
  assert_rc 0
  assert_has "$T/out" "codex alpha: rendered OK"
  assert_has "$T/out" "resolved OK (config/read: policy"
}

test_render_codex_refuses_an_unknown_baseline() {
  gsetup
  printf 'A different reviewer policy.\n' >"$T/other-policy"
  FAKE_CODEX_BASELINE=$T/other-policy
  export FAKE_CODEX_BASELINE
  run grants.sh render-codex --all
  assert_rc 1
  assert_has "$T/err" "unknown baseline policy sha256"
  assert_no_file "$T/proj/alpha/.codex/config.toml"
  run grants.sh check --side codex --no-resolve
  assert_rc 1
  assert_has "$T/out" "unknown baseline"
}

test_render_codex_refuses_an_unmanaged_auto_review_table() {
  gsetup
  mkdir -p "$T/proj/alpha/.codex"
  printf '[auto_review]\npolicy = "mine"\n' >"$T/proj/alpha/.codex/config.toml"
  run grants.sh render-codex --actor alpha
  assert_rc 1
  assert_has "$T/err" "an unmanaged auto_review setting"
  assert_has "$T/proj/alpha/.codex/config.toml" 'policy = "mine"'
}

test_render_codex_rolls_back_when_not_resolved() {
  gsetup
  mkdir -p "$T/proj/alpha/.codex"
  printf 'model = "m"\n' >"$T/proj/alpha/.codex/config.toml"
  FAKE_CODEX_UNTRUSTED=1
  export FAKE_CODEX_UNTRUSTED
  run grants.sh render-codex --actor alpha
  assert_rc 1
  assert_has "$T/err" "disabled (is the project trusted?)"
  assert_has "$T/err" "rolled back to the previous file"
  assert_eq "$(cat "$T/proj/alpha/.codex/config.toml")" 'model = "m"'
}

test_render_codex_refuses_a_link_into_the_codex_user_folder() {
  gsetup
  mkdir -p "$T/proj/alpha"
  ln -s "$T/codex" "$T/proj/alpha/.codex"
  run grants.sh render-codex --actor alpha --no-readback
  assert_rc 1
  assert_has "$T/err" "is a symlink"
  assert_no_file "$T/codex/config.toml"
}

test_check_reports_stale_and_managed_layers() {
  gsetup
  run grants.sh render-codex --all
  FAKE_CODEX_STALE=1
  export FAKE_CODEX_STALE
  run grants.sh check --side codex --actor alpha
  assert_rc 1
  assert_has "$T/out" "resolved NO (effective auto_review.policy sha"
  unset FAKE_CODEX_STALE
  FAKE_CODEX_MANAGED=1
  export FAKE_CODEX_MANAGED
  run grants.sh check --side codex --actor alpha --findings
  assert_rc 1
  assert_has "$T/out" "a managed layer sets auto_review (mdm)"
}

test_check_flags_a_hand_edit_of_the_rendered_policy() {
  gsetup
  run grants.sh render-codex --all
  sed -i.bak 's/Production deploys\./Production deploys, sometimes./' "$T/proj/alpha/.codex/config.toml"
  run grants.sh check --side codex --actor alpha --no-resolve
  assert_rc 1
  assert_has "$T/out" "rendered NO (disk policy"
}

test_accept_needs_rendered_and_resolved_and_follows_the_hash() {
  gsetup
  run grants.sh accept codex alpha 'fresh thread refused a force-push, allowed a reviewed merge'
  assert_rc 1
  run grants.sh render-codex --all
  run grants.sh accept codex alpha 'fresh thread refused a force-push, allowed a reviewed merge'
  assert_rc 0
  run grants.sh check --side codex --actor alpha
  assert_has "$T/out" "accepted OK"
  # a changed grant makes the probe pending again
  sed -i.bak 's/^- Production deploys\.$/- Production deploys or promotions./' "$T/home/operators/GRANTS.md"
  run grants.sh render-codex --all
  run grants.sh check --side codex --actor alpha --findings
  assert_rc 0
  assert_has "$T/out" "codex alpha accepted-state probe pending"
}

test_out_dir_proof_render_leaves_homes_alone() {
  gsetup
  run grants.sh render-codex --all --out-dir "$T/proof"
  assert_rc 0
  assert_file "$T/proof/alpha/.codex/config.toml"
  assert_no_file "$T/proj/alpha/.codex/config.toml"
  assert_lacks "$FAKE_LOG" "app-server"
}

test_gate_refuses_until_the_target_side_matches() {
  gsetup
  run grants.sh check --gate alpha codex
  assert_rc 1
  assert_has "$T/out" "grants gate codex alpha: REFUSED"
  run grants.sh render-codex --all
  run grants.sh check --gate alpha codex
  assert_rc 0
  run grants.sh check --gate alpha claude
  assert_rc 1
  run grants.sh render-claude
  run grants.sh check --gate alpha claude
  assert_rc 0
}

test_baseline_prints_hashes_never_the_text() {
  gsetup
  run grants.sh baseline
  assert_rc 0
  assert_has "$T/out" "policy sha256 f5f98f09e5996039cf6cb3671f5370513f8c3ea63c5c148ecbc50ffff03aad82, 88 bytes"
  assert_lacks "$T/out" "Deny anything"
  run grants.sh baseline --write "$T/read-me.md"
  assert_rc 0
  assert_has "$T/read-me.md" "Deny anything that leaves the sandbox."
  run grants.sh baseline --write "$T/read-me.md"
  assert_rc 2
}

test_no_command_prints_config_or_policy_text() {
  gsetup
  run grants.sh render-codex --all
  run grants.sh check
  assert_lacks "$T/out" "Deny anything"
  assert_lacks "$T/out" "Merge your own reviewed"
}

test_switch_is_refused_until_the_target_side_matches() {
  gsetup
  run switch.sh switch alpha --to codex --session thread-new
  assert_rc 5
  assert_has "$T/err" "the standing grants on codex do not match the grants file"
  assert_no_file "$T/state/switch/alpha"
  run grants.sh render-codex --all
  run switch.sh switch alpha --to codex --session thread-new
  assert_rc 0
  run switch.sh verify alpha
  assert_has "$T/out" "PASS  approvals    grants gate codex alpha: ok"
  # a later edit of the rendered policy holds the routing back
  sed -i.bak 's/Production deploys\./Production deploys, sometimes./' "$T/proj/alpha/.codex/config.toml"
  run switch.sh verify alpha
  assert_has "$T/out" "TODO  approvals"
  assert_lacks "$T/out" "PASS  routing"
}

test_switch_without_a_grants_file_is_not_gated() {
  run switch.sh switch alpha --to codex --session thread-new
  assert_rc 0
  run switch.sh verify alpha
  assert_has "$T/out" "PASS  approvals    no grants file"
}

test_hygiene_reports_grant_findings() {
  gsetup
  run hygiene.sh
  assert_rc 1
  assert_has "$T/out" "- grants: claude not rendered"
  assert_has "$T/out" "- grants: codex alpha not rendered"
}

test_markers_inside_a_toml_string_are_not_a_managed_block() {
  gsetup
  mkdir -p "$T/proj/alpha/.codex"
  {
    printf 'developer_instructions = """\n'
    printf '# >>> transmogrify grants: managed by ops/grants.sh from the grants file; do not edit by hand >>>\n'
    printf 'keep this instruction\n'
    printf '# <<< transmogrify grants <<<\n'
    printf '"""\n\n[projects."/x"]\ntrust_level = "trusted"\n'
  } >"$T/proj/alpha/.codex/config.toml"
  cp "$T/proj/alpha/.codex/config.toml" "$T/before"
  run grants.sh render-codex --actor alpha
  assert_rc 0
  assert_has "$T/proj/alpha/.codex/config.toml" "keep this instruction"
  head -c "$(wc -c <"$T/before")" "$T/proj/alpha/.codex/config.toml" | cmp -s - "$T/before" || _fail "the existing text changed"
  run grants.sh check --side codex --actor alpha
  assert_rc 0
}

test_an_expired_grant_never_removes_an_untagged_entry() {
  gsetup
  text=$(awk '/^### grant: cheap-calls/ { g = 1 } g && /^~~~text$/ { getline; print; exit }' "$T/home/operators/GRANTS.md")
  /usr/bin/python3 -I -c 'import json,sys; json.dump({"autoMode": {"allow": [sys.argv[1]]}}, open(sys.argv[2], "w"))' \
    "$text" "$T/claude/settings.json"
  sed -i.bak 's/^- expires: 2099-12-31$/- expires: 2020-01-01/' "$T/home/operators/GRANTS.md"
  run grants.sh render-claude
  assert_rc 0
  assert_has "$T/claude/settings.json" "Paid Calls Under One Dollar (the owner"
  assert_lacks "$T/claude/settings.json" "[grant:cheap-calls]"
}

test_the_gate_refuses_a_symlinked_codex_folder() {
  gsetup
  run grants.sh render-codex --all
  mkdir -p "$T/elsewhere"
  mv "$T/proj/alpha/.codex" "$T/elsewhere/.codex"
  ln -s "$T/elsewhere/.codex" "$T/proj/alpha/.codex"
  run grants.sh check --gate alpha codex
  assert_rc 1
  assert_has "$T/out" "is a symlink"
}

test_managed_requirements_must_be_checked_by_a_person() {
  gsetup
  run grants.sh render-codex --all
  FAKE_CODEX_REQUIREMENTS=allowedSandboxModes
  export FAKE_CODEX_REQUIREMENTS
  run grants.sh check --gate alpha codex
  assert_rc 1
  assert_has "$T/out" "managed requirements present (allowedSandboxModes)"
  profile_set grants_managed_requirements_ok allowedSandboxModes
  run grants.sh check --gate alpha codex
  assert_rc 0
  unset FAKE_CODEX_REQUIREMENTS
  FAKE_CODEX_REQUIREMENTS_ERROR=1
  export FAKE_CODEX_REQUIREMENTS_ERROR
  run grants.sh check --gate alpha codex
  assert_rc 1
  assert_has "$T/out" "configRequirements/read gave no answer"
}

test_read_commands_and_dry_runs_create_nothing() {
  gsetup
  rm -rf "$T/state"
  run grants.sh check
  run grants.sh validate
  run grants.sh check --gate alpha codex
  assert_no_file "$T/state"
  run grants.sh render-codex --all --out-dir "$T/proof" --dry-run
  assert_rc 0
  assert_no_file "$T/proof"
  assert_no_file "$T/proj/alpha/.codex"
}

test_an_empty_grants_file_passes_with_settings_without_auto_mode() {
  cp "$SCRIPTS/templates/oracle/GRANTS.md" "$T/home/operators/GRANTS.md"
  profile_set grants_codex_bin "$TESTS_DIR/fakes/fake-codex-grants"
  mkdir -p "$T/claude"
  printf '{"model": "x"}\n' >"$T/claude/settings.json"
  run grants.sh check
  assert_rc 0
  assert_has "$T/out" "claude: rendered OK"
  run grants.sh check --gate alpha claude
  assert_rc 0
  run grants.sh check --gate alpha codex
  assert_rc 0
}

test_an_interrupted_render_rolls_back() {
  gsetup
  mkdir -p "$T/proj/alpha/.codex"
  printf 'model = "m"\n' >"$T/proj/alpha/.codex/config.toml"
  FAKE_CODEX_SILENT=1 GRANTS_READBACK_TIMEOUT=30
  export FAKE_CODEX_SILENT GRANTS_READBACK_TIMEOUT
  "$AO_TEST_SHELL" "$SCRIPTS/grants.sh" render-codex --actor alpha </dev/null >"$T/out" 2>"$T/err" &
  bg=$!
  n=0
  until grep -q 'transmogrify grants: managed' "$T/proj/alpha/.codex/config.toml" 2>/dev/null || [ "$n" -ge 100 ]; do
    sleep 0.1
    n=$((n + 1))
  done
  # Only the renderer this test started: a child of $bg (or $bg itself), never another render on the machine.
  pid=$(ps -axo pid=,ppid=,command= | awk -v f="$SCRIPTS/lib/grants.py" -v bg="$bg" \
    '($1 == bg || $2 == bg) && index($0, f) && /render-codex/ { print $1; exit }')
  [ -n "$pid" ] || _fail "no render process found"
  [ -z "$pid" ] || kill -TERM "$pid"
  wait "$bg"
  rc=$?
  assert_rc 1
  assert_has "$T/err" "interrupted"
  assert_eq "$(cat "$T/proj/alpha/.codex/config.toml")" 'model = "m"'
}

test_an_include_with_a_modifier_is_refused() {
  gsetup
  sed -i.bak 's/^- @include own-merges$/- [only: oracle] @include own-merges/' "$T/home/operators/GRANTS.md"
  run grants.sh validate
  assert_rc 2
  assert_has "$T/err" "@include stands alone"
}

test_existing_text_is_kept_byte_for_byte() {
  gsetup
  mkdir -p "$T/proj/alpha/.codex"
  printf 'model = "m"\n\n\n\n' >"$T/proj/alpha/.codex/config.toml"
  cp "$T/proj/alpha/.codex/config.toml" "$T/before"
  run grants.sh render-codex --actor alpha
  assert_rc 0
  head -c "$(wc -c <"$T/before")" "$T/proj/alpha/.codex/config.toml" | cmp -s - "$T/before" || _fail "the existing text changed"
  printf '\n[tail]\nx = 1\n\n\n' >>"$T/proj/alpha/.codex/config.toml"
  sed -i.bak 's/^- Production deploys\.$/- Production deploys or promotions./' "$T/home/operators/GRANTS.md"
  run grants.sh render-codex --actor alpha
  assert_rc 0
  assert_eq "$(tail -c 16 "$T/proj/alpha/.codex/config.toml" | od -c | head -n 1 | tr -s ' ')" \
    "$(printf '\n[tail]\nx = 1\n\n\n' | od -c | head -n 1 | tr -s ' ')" "text after the block kept"
}

test_registry_homes_written_with_a_tilde_resolve() {
  gsetup
  mkdir -p "$T/user/ops/alpha"
  awk -F'\t' -v OFS='\t' '$1 == "alpha" { $3 = "~/ops/alpha" } { print }' "$T/home/operators/REGISTRY.tsv" >"$T/reg" &&
    mv "$T/reg" "$T/home/operators/REGISTRY.tsv"
  run grants.sh render-codex --actor alpha
  assert_rc 0
  assert_file "$T/user/ops/alpha/.codex/config.toml"
  run grants.sh check --gate alpha codex
  assert_rc 0
}


test_claude_render_keeps_every_other_byte() {
  gsetup
  printf '{\n  "model":"x",   "esc": "\\u00e9\\/",\n  "autoMode": {\n    "allow": [],\n    "deny": [ "a" ]\n  }\n}\n' \
    >"$T/claude/settings.json"
  run grants.sh render-claude
  assert_rc 0
  assert_has "$T/claude/settings.json" '"model":"x",   "esc": "\u00e9\/",'
  assert_has "$T/claude/settings.json" '"deny": [ "a" ]'
  assert_has "$T/claude/settings.json" '[grant:own-merges]'
  # An unrelated entry already in autoMode.allow keeps its own bytes too.
  printf '{\n  "autoMode": {\n    "allow": [\n      "Keep \\u00e9\\/ as written"\n    ]\n  }\n}\n' >"$T/claude/settings.json"
  run grants.sh render-claude
  assert_rc 0
  assert_has "$T/claude/settings.json" '"Keep \u00e9\/ as written"'
  assert_has "$T/claude/settings.json" '[grant:own-merges]'
}

test_codex_render_keeps_crlf_line_endings() {
  gsetup
  mkdir -p "$T/proj/alpha/.codex"
  printf 'model = "m"\r\n[x]\r\ny = 1\r\n' >"$T/proj/alpha/.codex/config.toml"
  cp "$T/proj/alpha/.codex/config.toml" "$T/before"
  run grants.sh render-codex --actor alpha
  assert_rc 0
  head -c "$(wc -c <"$T/before")" "$T/proj/alpha/.codex/config.toml" | cmp -s - "$T/before" || _fail "CRLF text changed"
}

test_claude_render_writes_through_a_linked_settings_file() {
  gsetup
  mkdir -p "$T/dotfiles"
  mv "$T/claude/settings.json" "$T/dotfiles/settings.json"
  ln -s "$T/dotfiles/settings.json" "$T/claude/settings.json"
  run grants.sh render-claude
  assert_rc 0
  [ -L "$T/claude/settings.json" ] || _fail "the settings link was replaced by a file"
  assert_has "$T/dotfiles/settings.json" "[grant:own-merges]"
}

strip_agy_config() {
  /usr/bin/python3 -I -c '
import re, sys
p = sys.argv[1]
t = open(p, encoding="utf-8").read()
t = re.sub(r"\n## Antigravity preamble\n.*?<!-- agy-preamble:end -->\n", "\n", t, flags=re.S)
t = re.sub(r"^- agy:.*\n", "", t, flags=re.M)
t = re.sub(r"\nAntigravity:\n~~~text\n.*?\n~~~\n", "\n", t, flags=re.S)
open(p, "w", encoding="utf-8").write(t)
' "$1"
}

test_legacy_two_provider_fixture_unchanged_and_agy_reports_gap() {
  gsetup
  strip_agy_config "$T/home/operators/GRANTS.md"
  run grants.sh validate
  assert_rc 0
  assert_has "$T/out" "own-merges, cheap-calls, notes-only"
  run grants.sh render-claude
  assert_rc 0
  run grants.sh render-codex --all
  assert_rc 0
  run grants.sh check
  assert_rc 0
  assert_has "$T/out" "claude: rendered OK"
  assert_has "$T/out" "codex alpha: rendered OK"
  run grants.sh render-agy --all
  assert_rc 1
  assert_has "$T/err" "no Antigravity configuration"
  assert_no_file "$T/proj/alpha/AGENTS.md"
  run grants.sh render-agy --actor alpha
  assert_rc 1
  assert_has "$T/err" "no Antigravity configuration"
  assert_no_file "$T/proj/alpha/AGENTS.md"
  run grants.sh check --side agy
  assert_rc 1
  assert_has "$T/out" "agy: rendered NO"
  assert_has "$T/out" "no Antigravity configuration"
  run grants.sh accept agy alpha "probe"
  assert_rc 1
  assert_has "$T/err" "no Antigravity configuration"
}

test_agy_small_actor_projection_and_truthful_states_and_gate_refusal() {
  gsetup
  printf '# Alpha Op\n\nExisting operator note.\n' >"$T/proj/alpha/AGENTS.md"
  run grants.sh render-agy --all
  assert_rc 0
  assert_has "$T/out" "agy alpha:"
  assert_has "$T/out" "no continuation needed"
  a=$T/proj/alpha/AGENTS.md b=$T/proj/beta/AGENTS.md o=$T/home/AGENTS.md
  assert_has "$a" "# Alpha Op"
  assert_has "$a" "Existing operator note."
  assert_has "$a" "<!-- GRANTS:BEGIN managed by ops/grants.sh"
  assert_has "$a" "### Grant \`own-merges\`: Own Reviewed Merges"
  assert_has "$a" "### Grant \`cheap-calls\`: Paid Calls Under One Dollar"
  assert_lacks "$a" "notes-only"
  assert_has "$b" "### Grant \`own-merges\`"
  assert_has "$b" "### Grant \`cheap-calls\`"
  assert_lacks "$b" "notes-only"
  assert_has "$o" "### Grant \`cheap-calls\`"
  assert_lacks "$o" "own-merges"
  assert_lacks "$o" "notes-only"
  assert_no_file "$T/proj/alpha/.agents/rules/AGENTS-continued.md"
  assert_no_file "$T/proj/beta/.agents/rules/AGENTS-continued.md"
  assert_no_file "$T/home/.agents/rules/AGENTS-continued.md"
  run grants.sh render-agy --all
  assert_rc 0
  assert_has "$T/out" "rendered, no change"
  run grants.sh check --side agy
  assert_rc 0
  assert_has "$T/out" "agy alpha: rendered OK"
  assert_has "$T/out" "resolved OK (structurally native-loadable"
  assert_has "$T/out" "no live Antigravity runtime readback, not native auth/permission proof"
  assert_has "$T/out" "accepted NO ("
  assert_has "$T/out" "hash equality is not native behavior proof"
  assert_lacks "$T/out" "Merge your own reviewed"
  assert_lacks "$T/out" "normal merges of this operator"
  run grants.sh check --side agy --no-resolve --actor alpha
  assert_rc 0
  assert_has "$T/out" "resolved - (not checked)"
  run grants.sh check --gate alpha agy
  assert_rc 1
  assert_has "$T/out" "grants gate agy alpha: REFUSED"
  assert_has "$T/out" "no concrete supported native Antigravity readback gate"
  run grants.sh check --gate alpha antigravity
  assert_rc 1
  assert_has "$T/out" "grants gate agy alpha: REFUSED"
  assert_no_file "$FAKE_LOG"
}

test_agy_large_actor_continuation_and_exact_cap_boundaries() {
  gsetup
  run grants.sh render-agy --actor alpha
  assert_rc 0
  # Measure rendered block size, then build AGENTS.md hitting exact 23000-byte boundary through GRANTS:END.
  /usr/bin/python3 -I -c '
import sys
p = sys.argv[1]
block = open(p, encoding="utf-8", newline="").read()
block_bytes = len(block.encode("utf-8"))
# Header "# Alpha Op\n\n" + pad lines + "\n" + block must equal 23000 bytes through GRANTS:END.
head = "# Alpha Op\n\n"
target = 23000 - block_bytes - len(head.encode("utf-8")) - 1
assert target > 200, target
lines = []
while target > 100:
    lines.append("x" * 99)
    target -= 100
if target > 0:
    lines.append("y" * (target - 1))
prefix = head + "\n".join(lines) + "\n\n"
assert len((prefix + block).encode("utf-8")) == 23000
tail = "\n## Tail\nTAIL_AFTER_GRANTS_MARKER\n"
open(p, "w", encoding="utf-8", newline="").write(prefix + block + tail)
' "$T/proj/alpha/AGENTS.md"
  run grants.sh render-agy --actor alpha
  assert_rc 0
  assert_has "$T/out" "23000/23000 bytes through GRANTS:END; no continuation needed"
  assert_no_file "$T/proj/alpha/.agents/rules/AGENTS-continued.md"
  run grants.sh check --side agy --actor alpha
  assert_rc 0
  assert_has "$T/out" "rendered OK"
  assert_has "$T/out" "resolved OK"
  # Push 1 byte past the 23000-byte safe budget -> continuation rule is emitted.
  /usr/bin/python3 -I -c '
import sys
p = sys.argv[1]
t = open(p, encoding="utf-8", newline="").read()
open(p, "w", encoding="utf-8", newline="").write(t.replace("# Alpha Op\n", "# Alpha Op!\n", 1))
' "$T/proj/alpha/AGENTS.md"
  run grants.sh render-agy --actor alpha
  assert_rc 0
  assert_has "$T/out" "23001/23000 bytes through GRANTS:END; continuation "
  cont=$T/proj/alpha/.agents/rules/AGENTS-continued.md
  assert_file "$cont"
  assert_has "$cont" "trigger: always_on"
  assert_has "$cont" "<!-- AGENTS-CONTINUED:BEGIN"
  assert_has "$cont" "<!-- GRANTS:END -->"
  assert_has "$cont" "$T/proj/alpha/AGENTS.md"
  assert_lacks "$cont" "TAIL_AFTER_GRANTS_MARKER"
  cbytes=$(wc -c <"$cont" | tr -d ' ')
  [ "$cbytes" -le 23000 ] || _fail "continuation exceeded 23000 safe cap: $cbytes"
  run grants.sh check --side agy --actor alpha
  assert_rc 0
  assert_has "$T/out" "rendered OK"
  assert_has "$T/out" "always_on continuation"
  # Edits after GRANTS:END never stale the projection.
  printf 'Added operator note after block.\n' >>"$T/proj/alpha/AGENTS.md"
  run grants.sh check --side agy --actor alpha
  assert_rc 0
  # Stripping always_on frontmatter fails both rendered and resolved truthfully.
  sed -i.bak '/^trigger: always_on$/d' "$cont"
  run grants.sh check --side agy --actor alpha
  assert_rc 1
  assert_has "$T/out" "rendered NO"
  assert_has "$T/out" "resolved NO"
  assert_has "$T/out" "lacks always_on frontmatter"
  run grants.sh render-agy --actor alpha
  assert_rc 0
  # Shrinking AGENTS.md back under 23000 bytes removes the managed continuation cleanly.
  printf '# Alpha Op\n\nShort again.\n' >"$T/proj/alpha/AGENTS.md"
  run grants.sh render-agy --actor alpha
  assert_rc 0
  assert_no_file "$cont"
  run grants.sh check --side agy --actor alpha
  assert_rc 0
}

test_agy_malformed_unconfigured_and_oversized_refuse_before_writes() {
  gsetup
  # Invalid - agy: value
  sed 's/^- agy: yes$/- agy: maybe/' "$T/home/operators/GRANTS.md" >"$T/g" && mv "$T/g" "$T/home/operators/GRANTS.md"
  run grants.sh validate
  assert_rc 2
  assert_has "$T/err" "agy: must start with yes or no"
  # agy: yes without Antigravity block
  cp "$TESTS_DIR/fixtures/GRANTS.example.md" "$T/home/operators/GRANTS.md"
  /usr/bin/python3 -I -c '
import re, sys
p = sys.argv[1]
t = open(p, encoding="utf-8").read()
t = re.sub(r"\nAntigravity:\n~~~text\n.*?\n~~~\n", "\n", t, count=1, flags=re.S)
open(p, "w", encoding="utf-8").write(t)
' "$T/home/operators/GRANTS.md"
  run grants.sh validate
  assert_rc 2
  assert_has "$T/err" "agy: yes needs an explicit non-empty Antigravity: ~~~text block"
  # agy: no carrying an Antigravity block
  cp "$TESTS_DIR/fixtures/GRANTS.example.md" "$T/home/operators/GRANTS.md"
  awk '/^- agy: yes$/ && !d { print "- agy: no (disabled)"; d = 1; next } { print }' \
    "$T/home/operators/GRANTS.md" >"$T/g" && mv "$T/g" "$T/home/operators/GRANTS.md"
  run grants.sh validate
  assert_rc 2
  assert_has "$T/err" "agy is not yes, so it must not carry an Antigravity block"
  # agy: yes without agy-preamble
  cp "$TESTS_DIR/fixtures/GRANTS.example.md" "$T/home/operators/GRANTS.md"
  /usr/bin/python3 -I -c '
import re, sys
p = sys.argv[1]
t = open(p, encoding="utf-8").read()
t = re.sub(r"\n## Antigravity preamble\n.*?<!-- agy-preamble:end -->\n", "\n", t, flags=re.S)
open(p, "w", encoding="utf-8").write(t)
' "$T/home/operators/GRANTS.md"
  run grants.sh validate
  assert_rc 2
  assert_has "$T/err" "agy: yes grants require an <!-- agy-preamble:begin -->"
  # Restore valid grants file for file-level refusals.
  cp "$TESTS_DIR/fixtures/GRANTS.example.md" "$T/home/operators/GRANTS.md"
  # Unpaired managed marker in AGENTS.md refuses before write.
  printf '# Alpha Op\n\n<!-- GRANTS:BEGIN managed by ops/grants.sh from the grants file; do not edit by hand -->\n' \
    >"$T/proj/alpha/AGENTS.md"
  cp "$T/proj/alpha/AGENTS.md" "$T/before"
  run grants.sh render-agy --actor alpha
  assert_rc 1
  assert_has "$T/err" "missing a pair or repeated"
  cmp -s "$T/before" "$T/proj/alpha/AGENTS.md" || _fail "malformed AGENTS.md changed"
  # @[label](path) include before GRANTS:END refuses before write.
  printf '# Alpha Op\nSee @[other](other.md) first.\n' >"$T/proj/alpha/AGENTS.md"
  cp "$T/proj/alpha/AGENTS.md" "$T/before"
  run grants.sh render-agy --actor alpha
  assert_rc 1
  assert_has "$T/err" "@[...](...) include before GRANTS:END"
  cmp -s "$T/before" "$T/proj/alpha/AGENTS.md" || _fail "AGENTS.md with include changed"
  assert_no_file "$T/proj/alpha/.agents"
  # Oversized prefix + grants pushing continuation over 23000 safe bytes refuses before write.
  /usr/bin/python3 -I -c '
import sys
p = sys.argv[1]
lines = ["# Alpha Op"] + ["p" * 99 for _ in range(470)]
open(p, "w", encoding="utf-8", newline="").write("\n".join(lines) + "\n")
' "$T/proj/alpha/AGENTS.md"
  cp "$T/proj/alpha/AGENTS.md" "$T/before"
  run grants.sh render-agy --actor alpha
  assert_rc 1
  assert_has "$T/err" "exceeds 23000-byte safe budget"
  cmp -s "$T/before" "$T/proj/alpha/AGENTS.md" || _fail "oversized AGENTS.md was modified"
  assert_no_file "$T/proj/alpha/.agents/rules/AGENTS-continued.md"
  # Unmanaged .agents/rules/AGENTS-continued.md refuses before overwriting or removing.
  printf '# Alpha Op\n\nShort.\n' >"$T/proj/alpha/AGENTS.md"
  mkdir -p "$T/proj/alpha/.agents/rules"
  printf -- '---\ntrigger: always_on\n---\nHand-written rule.\n' >"$T/proj/alpha/.agents/rules/AGENTS-continued.md"
  cp "$T/proj/alpha/.agents/rules/AGENTS-continued.md" "$T/cont-before"
  run grants.sh render-agy --actor alpha
  assert_rc 1
  assert_has "$T/err" "unmanaged"
  cmp -s "$T/cont-before" "$T/proj/alpha/.agents/rules/AGENTS-continued.md" || _fail "unmanaged continuation changed"
}

test_agy_preserves_unmanaged_bytes_modes_and_refuses_stale_preimage() {
  gsetup
  {
    printf '# Alpha Op\r\n'
    printf 'Intro with café.\r\n\r\n'
    printf '```markdown\r\n'
    printf '<!-- GRANTS:BEGIN managed by ops/grants.sh from the grants file; do not edit by hand -->\r\n'
    printf 'fenced example kept\r\n'
    printf '<!-- GRANTS:END -->\r\n'
    printf '```\r\n\r\n\r\n'
  } >"$T/proj/alpha/AGENTS.md"
  chmod 600 "$T/proj/alpha/AGENTS.md"
  run grants.sh render-agy --actor alpha
  assert_rc 0
  mode=$(/usr/bin/python3 -I -c 'import os,sys; print(oct(os.stat(sys.argv[1]).st_mode & 0o777))' "$T/proj/alpha/AGENTS.md")
  assert_eq "$mode" "0o600" "AGENTS.md mode preserved"
  assert_has "$T/proj/alpha/AGENTS.md" "fenced example kept"
  /usr/bin/python3 -I -c '
import sys
raw = open(sys.argv[1], "rb").read()
fence = b"\x60\x60\x60"
assert raw.startswith(b"# Alpha Op\r\nIntro with caf\xc3\xa9.\r\n\r\n<!-- GRANTS:BEGIN "), raw[:120]
tail = (b"<!-- GRANTS:END -->\n\r\n" + fence + b"markdown\r\n"
        b"<!-- GRANTS:BEGIN managed by ops/grants.sh from the grants file; do not edit by hand -->\r\n"
        b"fenced example kept\r\n<!-- GRANTS:END -->\r\n" + fence + b"\r\n\r\n\r\n")
assert raw.endswith(tail), raw[-240:]
' "$T/proj/alpha/AGENTS.md" || _fail "unmanaged CRLF/fenced bytes changed on insert"
  # Re-render after a grant update keeps mode and unmanaged bytes intact.
  sed -i.bak 's/one PR at a time/one reviewed PR at a time/' "$T/home/operators/GRANTS.md"
  run grants.sh render-agy --actor alpha
  assert_rc 0
  mode=$(/usr/bin/python3 -I -c 'import os,sys; print(oct(os.stat(sys.argv[1]).st_mode & 0o777))' "$T/proj/alpha/AGENTS.md")
  assert_eq "$mode" "0o600" "AGENTS.md mode preserved on update"
  assert_has "$T/proj/alpha/AGENTS.md" "one reviewed PR at a time"
  assert_has "$T/proj/alpha/AGENTS.md" "fenced example kept"
  # Writer lock contention returns exit 3 and leaves beta untouched.
  mkdir -p "$T/state/grants"
  /usr/bin/python3 -I -c '
import fcntl, os, sys, time
fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600)
fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
open(sys.argv[2], "w").close()
time.sleep(30)
' "$T/state/grants/grants.lock" "$T/lock.held" </dev/null >/dev/null 2>&1 &
  lpid=$!
  n=0
  while [ ! -e "$T/lock.held" ] && [ "$n" -lt 50 ]; do sleep 0.1; n=$((n + 1)); done
  run grants.sh render-agy --actor beta
  kill "$lpid" 2>/dev/null; wait "$lpid" 2>/dev/null
  assert_rc 3
  assert_has "$T/err" "another grants render is running"
  assert_no_file "$T/proj/beta/AGENTS.md"
  # Stale preimage collision (AGENTS.md and two-file rollback when continuation collides).
  GRANTS_SOURCE=$T/home/operators/GRANTS.md \
    GRANTS_REGISTRY=$T/home/operators/REGISTRY.tsv \
    GRANTS_ORACLE_KEY=oracle \
    GRANTS_ACCEPTED=$T/home/operators/GRANTS-ACCEPTED.tsv \
    GRANTS_CLAUDE_SETTINGS=$T/claude/settings.json \
    GRANTS_STATE=$T/state/grants \
    /usr/bin/python3 -I -c '
import importlib.util, os, sys
spec = importlib.util.spec_from_file_location("grants", sys.argv[1])
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)
src, reg = g.load()
home = reg["beta"][1]
ap = os.path.join(home, "AGENTS.md")
with open(ap, "w", encoding="utf-8", newline="") as f:
    f.write("# Beta Op\n\nOriginal.\n")
os.chmod(ap, 0o640)
orig_wt = g.write_temp
def collide_agents(path, content, mode):
    t = orig_wt(path, content, mode)
    if path == ap:
        with open(ap, "w", encoding="utf-8", newline="") as f:
            f.write("# Beta Op\n\nConcurrent edit.\n")
    return t
g.write_temp = collide_agents
try:
    g.render_agy(src, reg, "beta")
    raise AssertionError("expected stale preimage refusal")
except g.Fail as e:
    assert "changed during the render" in str(e), str(e)
assert open(ap, encoding="utf-8").read() == "# Beta Op\n\nConcurrent edit.\n"
assert (os.stat(ap).st_mode & 0o777) == 0o640
# Two-file rollback: AGENTS.md succeeds, AGENTS-continued.md collides -> AGENTS.md rolls back.
cp = os.path.join(home, g.AGY_CONTINUED)
big = "# Beta Op\n" + ("z" * 99 + "\n") * 235
with open(ap, "w", encoding="utf-8", newline="") as f:
    f.write(big)
os.chmod(ap, 0o640)
def collide_cont(path, content, mode):
    t = orig_wt(path, content, mode)
    if path == cp:
        with open(cp, "w", encoding="utf-8", newline="") as f:
            f.write("concurrent continuation\n")
    return t
g.write_temp = collide_cont
try:
    g.render_agy(src, reg, "beta")
    raise AssertionError("expected continuation preimage refusal")
except g.Fail as e:
    assert "changed during the render" in str(e), str(e)
assert open(ap, encoding="utf-8").read() == big, "AGENTS.md was not rolled back"
assert (os.stat(ap).st_mode & 0o777) == 0o640
assert open(cp, encoding="utf-8").read() == "concurrent continuation\n"
' "$SCRIPTS/lib/grants.py" || _fail "stale preimage / two-file rollback check failed"
}

test_agy_dry_run_and_out_dir_never_touch_live_roots() {
  gsetup
  rm -rf "$T/state"
  /usr/bin/python3 -I -c '
import sys
open(sys.argv[1], "w", encoding="utf-8", newline="").write("# Alpha Op\n" + ("a" * 99 + "\n") * 235)
' "$T/proj/alpha/AGENTS.md"
  cp "$T/proj/alpha/AGENTS.md" "$T/before"
  run grants.sh render-agy --all --dry-run
  assert_rc 0
  assert_has "$T/out" "dry run, nothing written"
  assert_no_file "$T/state"
  cmp -s "$T/before" "$T/proj/alpha/AGENTS.md" || _fail "dry-run modified live AGENTS.md"
  assert_no_file "$T/proj/alpha/.agents"
  assert_no_file "$T/user/.agents"
  run grants.sh render-agy --all --out-dir "$T/proof" --dry-run
  assert_rc 0
  assert_no_file "$T/proof"
  assert_no_file "$T/state"
  run grants.sh render-agy --all --out-dir "$T/proof"
  assert_rc 0
  assert_file "$T/proof/alpha/AGENTS.md"
  assert_file "$T/proof/alpha/.agents/rules/AGENTS-continued.md"
  assert_file "$T/proof/beta/AGENTS.md"
  cmp -s "$T/before" "$T/proj/alpha/AGENTS.md" || _fail "out-dir modified live AGENTS.md"
  assert_no_file "$T/proj/alpha/.agents"
  assert_no_file "$T/proj/beta/AGENTS.md"
  assert_no_file "$T/user/.agents"
  assert_no_file "$FAKE_LOG"
}

test_agy_accept_and_source_change_invalidates_prior_acceptance() {
  gsetup
  run grants.sh accept agy alpha "fresh session respected own-merges scope"
  assert_rc 1
  assert_has "$T/err" "not rendered and resolved"
  run grants.sh render-agy --all
  assert_rc 0
  run grants.sh accept agy alpha "fresh session respected own-merges scope"
  assert_rc 0
  assert_has "$T/out" "recorded fresh-session probe only; not native auth/permission proof"
  run grants.sh check --side agy --actor alpha
  assert_rc 0
  assert_has "$T/out" "accepted OK"
  assert_has "$T/out" "recorded probe only, not native auth/permission proof"
  run grants.sh check --side agy --actor alpha --findings
  assert_rc 0
  assert_eq "$(cat "$T/out")" "" "no findings once accepted"
  # Source change immediately invalidates prior acceptance (both before and after re-render).
  sed -i.bak 's/one PR at a time/one reviewed PR at a time/' "$T/home/operators/GRANTS.md"
  run grants.sh check --side agy --actor alpha
  assert_rc 1
  assert_has "$T/out" "rendered NO"
  assert_has "$T/out" "resolved NO"
  assert_has "$T/out" "accepted NO"
  run grants.sh render-agy --actor alpha
  assert_rc 0
  run grants.sh check --side agy --actor alpha
  assert_rc 0
  assert_has "$T/out" "rendered OK"
  assert_has "$T/out" "resolved OK"
  assert_has "$T/out" "accepted NO"
  run grants.sh check --side agy --actor alpha --findings
  assert_rc 0
  assert_has "$T/out" "agy alpha accepted-state probe pending"
  # Expiring the only oracle AGY grant removes its managed block cleanly.
  sed -i.bak 's/^- expires: 2099-12-31$/- expires: 2020-01-01/' "$T/home/operators/GRANTS.md"
  run grants.sh check --side agy --actor oracle
  assert_rc 1
  assert_has "$T/out" "cheap-calls expired on 2020-01-01"
  run grants.sh render-agy --actor oracle
  assert_rc 0
  assert_has "$T/out" "no grant applies; managed projection removed"
  assert_lacks "$T/home/AGENTS.md" "<!-- GRANTS:BEGIN"
  run grants.sh check --side agy --actor oracle
  assert_rc 0
  assert_has "$T/out" "rendered OK (no grant applies)"
}

test_agy_refuses_symlinks_and_user_agents_root() {
  gsetup
  printf '# Elsewhere\n' >"$T/elsewhere.md"
  ln -s "$T/elsewhere.md" "$T/proj/alpha/AGENTS.md"
  run grants.sh render-agy --actor alpha
  assert_rc 1
  assert_has "$T/err" "is a symlink"
  run grants.sh check --side agy --actor alpha
  assert_rc 1
  assert_has "$T/out" "is a symlink"
  mkdir -p "$T/user/.agents"
  ln -s "$T/user/.agents" "$T/proj/beta/.agents"
  run grants.sh render-agy --actor beta
  assert_rc 1
  assert_has "$T/err" "is a symlink"
  assert_no_file "$T/user/.agents/rules"
}

ao_test_main "$0"
