#!/bin/sh
# inbox-put.sh - write a note into a session's inbox, atomically.
#
# Usage: inbox-put.sh KEY SLUG < note.md
#        inbox-put.sh KEY TOPIC --from SOURCE < note.md
#
# Reads the note from stdin and writes <inbox_dir>/KEY/<stamp>-SLUG.md via a
# temp file and rename, so the relay never sees a partial note. Prints the
# path written. This is the interface for hooks and adapters (a tracker
# `poll`, a watch, a CI check) that need to tell a session something.
#
# With --from, the note is canonical: <inbox_dir>/KEY/<id>--queue.md, where
# the note id is <UTC stamp>-<hex> (stamp YYYYMMDDTHHMMSSZ, hex 32 lowercase),
# holding
#   # TOPIC
#
#   From: SOURCE
#   Written: <RFC 3339 UTC time of this write>
#   Note-ID: <id, the same <UTC stamp>-<hex> as in the file name>
#
# and then the note's exact bytes. SOURCE is who the writer says it is: an
# attribution claim, never an approval. Publishing is not delivery; the relay
# archives a canonical note under its own name in <sent_dir>/KEY/.
#
# Arguments:
#   KEY     registry key of the recipient
#   SLUG    short description for the file name (sanitized)
#   TOPIC   heading of a canonical note (one line, no control characters)
#   SOURCE  attribution of a canonical note (one line, no control characters)
#
# Environment: AO_PROFILE.
#
# Exit codes: 0 written; 1 write failed; 2 usage, bad TOPIC or SOURCE,
# unknown key or empty note (nothing written).
set -u
AO_SCRIPTS=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
. "$AO_SCRIPTS/lib/core.sh"
. "$AO_SCRIPTS/lib/registry.sh"

main() {
  case ${1-} in -h | --help) ao_usage; exit 0 ;; esac
  canonical=
  if [ $# -eq 4 ] && [ "$3" = --from ]; then
    canonical=1
    ao_note_meta_ok "$2" || ao_die "$AO_E_USAGE" "TOPIC must be one non-blank line without control characters; nothing written"
    ao_note_meta_ok "$4" || ao_die "$AO_E_USAGE" "SOURCE must be one non-blank line without control characters; nothing written"
  elif [ $# -ne 2 ]; then
    ao_die "$AO_E_USAGE" "usage: inbox-put.sh KEY SLUG < note.md, or inbox-put.sh KEY TOPIC --from SOURCE < note.md"
  fi
  ao_load --no-state
  if [ "$AO_MAILROOM_VERSION" = 1 ]; then
    ao_registry_has "$1" || ao_die "$AO_E_USAGE" "'$1' is not in the lanes table ($AO_LANES)"
  else
    ao_registry_has "$1" || ao_die "$AO_E_USAGE" "'$1' is not in the registry ($AO_REGISTRY)"
  fi
  body=$(ao_tmp body)
  cat >"$body"
  [ -s "$body" ] || ao_die "$AO_E_USAGE" "empty note; nothing written"
  if [ -n "$canonical" ]; then
    ao_inbox_put_canonical "$1" "$2" "$4" <"$body"
  else
    ao_inbox_put "$1" "$2" <"$body"
  fi
}

main "$@"
