#!/usr/bin/env bash
# PreToolUse(Write|Edit): ask before changing a migration that is already on main.
# golang-migrate records only the version number, so a database that applied the file
# never sees the edit; the change belongs in a new NNN_ pair.
set -uo pipefail

f=$(jq -r '.tool_input.file_path // empty')
[ -n "$f" ] || exit 0
case "$f" in /*) abs=$f ;; *) abs=$PWD/$f ;; esac
root=$(git -C "$(dirname "$abs")" rev-parse --show-toplevel 2>/dev/null) || exit 0
rel=${abs#"$root"/}
case "$rel" in db/migrations/*.sql) ;; *) exit 0 ;; esac

ref=origin/main
git -C "$root" rev-parse -q --verify "$ref" >/dev/null || ref=main
git -C "$root" cat-file -e "$ref:$rel" 2>/dev/null || exit 0

jq -n --arg r "$rel is already on $ref, and databases that applied it will never see an edit. Add a new migration pair instead (/new-migration) unless the user asked to change this file." \
  '{hookSpecificOutput: {hookEventName: "PreToolUse", permissionDecision: "ask", permissionDecisionReason: $r}}'
