#!/bin/sh
# shellcheck disable=SC2034
# history frontend only: sandbox HOME/profile, no live corpus or provider.
. "$(dirname -- "$0")/lib.sh"

test_history_install_is_explicit_frontend_only() {
  run install.sh --dry-run history --target "$T/history bin"
  assert_rc 0
  assert_no_file "$T/history bin"
  run install.sh history --target "$T/history bin"
  assert_rc 0
  [ -L "$T/history bin/hist" ] || _fail "frontend not linked"
  PYTHONDONTWRITEBYTECODE=1 "$T/history bin/hist" --help >"$T/help" 2>"$T/help.err"
  assert_has "$T/help" "recent"
  assert_has "$T/help" "human"
  assert_no_file "$HOME/.continuity"
  assert_no_file "$HOME/Library/LaunchAgents"
  assert_no_file "$FAKE_LOG"
  run install.sh history --target "$T/history bin"
  assert_rc 0
  assert_has "$T/out" "already linked"
}

test_history_installer_preserves_existing_frontend() {
  mkdir -p "$T/history bin"
  printf 'sentinel\n' >"$T/history bin/hist"
  run install.sh history --target "$T/history bin"
  assert_rc 1
  assert_has "$T/history bin/hist" "sentinel"
  assert_lacks "$T/out" "frontend is linked"
  assert_no_file "$HOME/.continuity"
}

test_history_adapter_bundled_default_and_explicit_override() {
  run hist --help
  assert_rc 0
  assert_has "$T/out" "search"
  assert_no_file "$HOME/.continuity"
  printf '#!/bin/sh\nprintf "override:%%s\\n" "$*"\n' >"$T/history-override"
  chmod +x "$T/history-override"
  profile_set hist_cli "$T/history-override"
  run hist search synthetic --limit 2
  assert_rc 0
  assert_has "$T/out" "override:search synthetic --limit 2"
  profile_set hist_cli "$T/missing-history"
  run hist --help
  assert_rc 4
  assert_has "$T/err" "backend unavailable"
  assert_no_file "$FAKE_LOG"
}

test_history_no_config_reads_refuse_without_creating_state() {
  unset CONTINUITY_CONFIG
  run hist stats
  assert_rc 1
  assert_has "$T/err" "no index at"
  assert_no_file "$HOME/.continuity"
  run hist search synthetic --json
  assert_rc 2
  assert_has "$T/out" "no index at"
  assert_no_file "$HOME/.continuity"
  assert_no_file "$FAKE_LOG"
}

test_history_frontend_refuses_no_clt_without_probing_python_stub() {
  printf '#!/bin/sh\nprintf "Darwin\\n"\n' >"$T/bin/uname"
  printf '#!/bin/sh\nexit 1\n' >"$T/bin/xcode-select"
  printf '#!/bin/sh\n: >"%s"\nexit 99\n' "$T/stub-probed" >"$T/bin/python3"
  chmod +x "$T/bin/uname" "$T/bin/xcode-select" "$T/bin/python3"
  run hist --help
  assert_rc 4
  assert_has "$T/err" "supported Python 3 required"
  assert_no_file "$T/stub-probed"
  assert_no_file "$HOME/.continuity"
}

test_history_frontend_link_is_idempotent_through_a_kit_alias() {
  run install.sh history --target "$T/history bin"
  assert_rc 0
  ln -s "$(CDPATH='' cd -- "$SCRIPTS/.." && pwd -P)" "$T/kit alias"
  "$AO_TEST_SHELL" "$T/kit alias/ops/install.sh" history --target "$T/history bin" >"$T/out" 2>"$T/err"
  rc=$?
  assert_rc 0
  assert_has "$T/out" "already linked"
}

ao_test_main "$0"
