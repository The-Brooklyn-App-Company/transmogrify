#!/bin/sh
# grants.sh - approvals that follow an operator across Claude Code and Codex,
# with an experimental Antigravity native-instruction projection: one
# client-neutral grants file, rendered into each client's own layer, and a
# three-state check.
#
# Usage: grants.sh validate
#        grants.sh report [--record]
#        grants.sh probe --actor KEY [--result JSON_FILE] [--record --startup-kind fresh-cli|fresh-desktop --startup-id ID]
#        grants.sh render-claude [--dry-run] [--prune]
#        grants.sh render-codex (--actor KEY | --all) [--out-dir DIR] [--dry-run] [--no-readback]
#        grants.sh render-agy (--actor KEY | --all) [--out-dir DIR] [--dry-run]
#        grants.sh check-instructions [--actor KEY | --all] [--findings]
#        grants.sh check [--side claude|codex|agy|all] [--actor KEY] [--no-resolve] [--findings] [--require-accepted]
#        grants.sh check --gate KEY claude|codex|agy
#        grants.sh accept claude '*' NOTE | grants.sh accept codex KEY NOTE | grants.sh accept agy KEY NOTE
#        grants.sh baseline [--write FILE]
#
# validate      Parse the grants file and check every rule of its format
#               (docs/operations/grants.md), including typed lifecycle fields
#               (`kind`, `expires`, 14-day one-off window) and top-level
#               shared exclusions.
# report        Print deterministic JSON counts, grant IDs, hashes and
#               bounded per-lane surface sizes (no raw quotes, clause bodies,
#               config text or private paths; no crawl, model call or native
#               readback). Read-only by default (creates nothing). `--record`
#               appends a compact IDs/hash/count snapshot to STATE/grants.log
#               under the writer lock for new-ID baseline comparison.
# render-claude Write one autoMode.allow entry per live grant into the
#               Claude Code settings, each tagged ` [grant:<id>]`. Only
#               tagged entries change (and an untagged copy that is
#               byte-identical to a grant's text gains its tag); every other
#               key and entry stays as it was. Backup first; --prune removes
#               tagged entries no longer in the grants file.
# render-codex  Write a managed root [auto_review] table into each home's
#               own .codex/config.toml: policy = the bundled default reviewer
#               policy, verbatim, then the preamble and the clauses of the
#               grants that name that actor. A local policy replaces the
#               default, so the baseline is kept whole, and an unknown
#               baseline is refused. Read back through `codex app-server`
#               config/read; a failed readback restores the previous file.
#               --out-dir writes DIR/<key>/.codex/config.toml instead (a
#               proof render, never read back).
# render-agy    (Experimental/target) Write a canonical managed GRANTS block
#               into each configured actor home's AGENTS.md from explicit
#               owner-supplied Antigravity text (never reinterpreting Claude
#               or Codex clauses). When AGENTS.md through GRANTS:END crosses
#               the 23000-byte safe budget (24000-byte native always-on rule
#               cap), emit a bounded continuation in
#               .agents/rules/AGENTS-continued.md; refuse oversized data,
#               @[...](...) includes, symlinks, unmanaged continuation files,
#               or stale preimages before writing. --out-dir previews under
#               DIR/<key>/ without touching live homes.
# check         Three states per side: rendered (disk matches the grants
#               file), resolved (Claude: the settings parse; Codex:
#               config/read shows the rendered policy coming from the home's
#               own .codex layer, with no managed layer above it; AGY:
#               structurally native-loadable within the 24000-byte rule cap,
#               with no live runtime readback) and accepted (a fresh-session
#               probe recorded with `accept`; never native auth/permission
#               proof). `--side all` checks the two released clients (Claude
#               and Codex); pass `--side agy` explicitly for Antigravity.
#               --gate is what `switch.sh switch` and `verify` call: exit 0
#               only when the target side is rendered and resolved (`agy`
#               always refuses until a concrete supported native check exists).
# accept        Record that a fresh session or thread passed a harmless
#               probe of the rendered grants; refused unless the side is
#               rendered and resolved. The record names the projection hash,
#               so any later change makes the probe pending again.
# baseline      Print the Codex CLI's bundled reviewer policy hash, size and
#               CLI version (never the text); --write FILE saves the text
#               for a person to read before adding it to Known Codex
#               baselines.
#
# Profile keys: grants_file (default operators/GRANTS.md in the Oracle home),
# grants_source_format (canonical; explicit legacy-standing import only),
# grants_providers_source (optional existing provider reference file),
# grants_accepted (default operators/GRANTS-ACCEPTED.tsv),
# grants_claude_settings (default $CLAUDE_CONFIG_DIR or ~/.claude, then
# settings.json), grants_codex_bin (default: codex on PATH),
# grants_managed_requirements_ok (managed Codex requirement keys a person
# has checked and found to set no reviewer policy; any other managed
# requirement, or no answer, leaves Codex unresolved). Needs
# /usr/bin/python3 (the system Python; standard library only).
#
# Never prints a config file, a policy or the model catalog: hashes, lengths
# and origins only. No network, no Keychain, no Apple Events.
#
# Exit codes: 0 ok (check: every side rendered and resolved); 1 findings, a
# refusal or a failure (not synchronized); 2 usage or an invalid grants file;
# 3 busy (another render is writing).
set -u
AO_SCRIPTS=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
. "$AO_SCRIPTS/lib/core.sh"

# grants_env  Export the paths grants.py reads from the profile.
grants_env() {
  GRANTS_SOURCE=$(ao_cfg_path grants_file operators/GRANTS.md)
  GRANTS_SOURCE_FORMAT=$(ao_cfg grants_source_format canonical)
  GRANTS_PROVIDERS_SOURCE=$(ao_cfg grants_providers_source '')
  [ -z "$GRANTS_PROVIDERS_SOURCE" ] || GRANTS_PROVIDERS_SOURCE=$(ao_cfg_path grants_providers_source '')
  GRANTS_ACCEPTED=$(ao_cfg_path grants_accepted operators/GRANTS-ACCEPTED.tsv)
  GRANTS_REGISTRY=$AO_REGISTRY
  GRANTS_ORACLE_KEY=$AO_ORACLE_KEY
  GRANTS_STATE=$AO_STATE/grants
  _gc=$(ao_cfg grants_claude_settings '')
  if [ -n "$_gc" ]; then GRANTS_CLAUDE_SETTINGS=$(ao_expand_path "$_gc")
  else GRANTS_CLAUDE_SETTINGS=${CLAUDE_CONFIG_DIR:-$HOME/.claude}/settings.json; fi
  GRANTS_CODEX_BIN=$(ao_cfg grants_codex_bin codex)
  GRANTS_MANAGED_REQUIREMENTS_OK=$(ao_cfg grants_managed_requirements_ok '')
  export GRANTS_SOURCE GRANTS_SOURCE_FORMAT GRANTS_PROVIDERS_SOURCE GRANTS_ACCEPTED GRANTS_REGISTRY GRANTS_ORACLE_KEY GRANTS_STATE \
    GRANTS_CLAUDE_SETTINGS GRANTS_CODEX_BIN GRANTS_MANAGED_REQUIREMENTS_OK
}

main() {
  case ${1-} in -h | --help) ao_usage; exit 0 ;; '') ao_die "$AO_E_USAGE" "usage: grants.sh COMMAND (see --help)" ;; esac
  [ -x /usr/bin/python3 ] || ao_die "$AO_E_FAIL" "grants.sh needs /usr/bin/python3 (the system Python)"
  # Read commands create nothing: the state dir is made only by a render.
  ao_load --no-state
  grants_env
  /usr/bin/python3 -I "$AO_SCRIPTS/lib/grants.py" "$@"
  exit $?
}

main "$@"
