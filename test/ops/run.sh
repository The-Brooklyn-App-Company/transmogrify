#!/bin/sh
# run.sh - run the test suite under every available POSIX shell.
#
# Usage: test/ops/run.sh [TEST_FILE...]
#
# Runs shell fixtures (or the files given) once per shell in
# AO_TEST_SHELLS (default: "sh dash"; shells that are not installed are
# skipped), then always runs canonical-mail and history Python suites.
# Python 3 is required even when shell files are explicitly selected.
# No network, no model calls: the agent CLIs are fakes.
#
# Exit codes: 0 all passed; 1 a test failed or Python unavailable; 2 no shell available.
set -u
here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
[ $# -gt 0 ] || set -- "$here"/t_*.sh
status=0
ran=0
for shell in ${AO_TEST_SHELLS:-sh dash}; do
  command -v "$shell" >/dev/null 2>&1 || { echo "skip shell: $shell (not installed)"; continue; }
  ran=1
  for t in "$@"; do
    AO_TEST_SHELL=$shell "$shell" "$t" || status=1
  done
done
[ "$ran" -eq 1 ] || { echo "no test shell available" >&2; exit 2; }
# Python checks use synthetic fixtures, never the caller's history.
# shellcheck source=../../ops/lib/core.sh
. "$here/../../ops/lib/core.sh"
ao_python
if [ -n "$AO_PYTHON" ]; then
  # Isolate each canonical-mail test file: module fakes must not leak between suites.
  for mail_test in "$here"/test_mail_*_v1.py "$here"/test_mail_interface.py \
    "$here"/test_grants_projection.py "$here"/test_grant_lifecycle.py; do
    ( unset AO_HOME AO_PROFILE AO_ORACLE_KEY AO_MAIL_CLAUDE_SOCKET AO_MAIL_CODEX_CLI AO_MAIL_CODEX_SERVER AO_MAIL_FIXTURE_MODE AO_MAIL_GRANT_READER AO_MAIL_INBOX AO_MAIL_KEEPER AO_MAIL_LANES AO_MAIL_LEGACY_BRIDGE AO_MAIL_LEGACY_HOOKS AO_MAIL_LEGACY_REGISTRY AO_MAIL_LEGACY_STATE AO_MAIL_NODE AO_MAIL_PRIMARY_DOCS AO_MAIL_PRIMARY_GATE AO_MAIL_PUSH AO_MAIL_SENT AO_MAIL_TASK_CLI AO_MAIL_TEST_ADAPTERS AO_MAIL_TIMEZONE AO_MAIL_VERSION
      "$AO_PYTHON" -I -B "$mail_test" ) || status=1
  done
  for history_test in test_history.py test_coverage.py test_query_revision.py; do
    ( unset CONTINUITY_CONFIG; cd "$here/../../modules/history" && "$AO_PYTHON" -I -B "tests/$history_test" ) || status=1
  done
else
  echo "mail/history checks unavailable: supported Python 3 required" >&2
  status=1
fi
[ "$status" -eq 0 ] && echo "ALL PASSED" || echo "FAILURES"
exit "$status"
