---
name: operator-setup
description: Use when setting up the Transmogrify operations layer (an Oracle home or a new operator) or re-checking an existing setup. Not for routine repository work.
---

# Operator setup

`<kit>`: two levels above this skill's real path
(`install.sh skills` links it there). Stop if it does not resolve.

1. Read `<kit>/docs/operations/README.md` and `<kit>/docs/operations/operators-and-repos.md#install-and-bootstrap`.
2. Inventory first, read-only: existing homes, the registry, the profile,
   timers, sessions and signed-in clients. Reuse what exists.
3. Run `<kit>/ops/install.sh --dry-run oracle <home>` (or `operator
   <key> ...`) and show the human the list.
4. On the human's yes, run it without `--dry-run`; it never overwrites.
5. Have the human fill in the profile and put any token in the OS secret
   store themselves (`<kit>/docs/operations/profiles-and-integrations.md`).
6. Fill in `MANDATE.md` from the human's own words (`<kit>/ops/templates/home/MANDATE.md`).
7. Read `<kit>/ops/templates/home/settings/README.md#local-commit-authority`,
   check recorded scope, client review path and effective-settings readiness
   per that section, and leave `settings/` for the human to apply.
8. Run `<kit>/ops/check.sh home <home>` and `<kit>/ops/status.sh`.
9. Give the human the printed timer command; do not load timers yourself.
10. Record what was created in the Oracle's journal.
