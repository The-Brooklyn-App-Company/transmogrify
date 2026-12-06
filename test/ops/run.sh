#!/bin/sh
# run.sh - run the test suite under every available POSIX shell.
#
# Usage: test/ops/run.sh [TEST_FILE...]
#
# Runs each test/ops/t_*.sh (or the files given) once per shell in
# AO_TEST_SHELLS (default: "sh dash"; shells that are not installed are
# skipped). No network, no model calls: the agent CLIs are fakes.
#
# Exit codes: 0 all passed; 1 a test failed; 2 no shell available.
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
# Opt-in module checks use synthetic fixtures, never the caller's history.
# shellcheck source=../../ops/lib/core.sh
. "$here/../../ops/lib/core.sh"
ao_python
if [ -n "$AO_PYTHON" ]; then
  # Isolate each canonical-mail test file: module fakes must not leak between suites.
  for mail_test in "$here"/test_mail_*_v1.py; do
    "$AO_PYTHON" -I -B "$mail_test" || status=1
  done
  for history_test in test_history.py test_coverage.py test_query_revision.py; do
    ( unset CONTINUITY_CONFIG; cd "$here/../../modules/history" && "$AO_PYTHON" -I -B "tests/$history_test" ) || status=1
  done
else
  echo "history module checks unavailable: supported Python 3 required" >&2
  status=1
fi
[ "$status" -eq 0 ] && echo "ALL PASSED" || echo "FAILURES"
exit "$status"
